// Package setup is `lobsta setup`: Telegram (token and pairing), a model, web search, the
// sandbox. It asks only what it can't find out itself: model servers are found on the usual
// ports, the context length and vision are asked from the server, the owner pairs by
// messaging the bot.
//
// It also has the environment checks `lobsta` and `lobsta doctor` share (NetworkHint, InWSL).
package setup

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/BurntSushi/toml"

	"github.com/nochinsky/lobsta/internal/access"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/telegram"
	"github.com/nochinsky/lobsta/internal/tools"
	"github.com/nochinsky/lobsta/internal/ui"
	"github.com/nochinsky/lobsta/internal/version"
)

// Options are `lobsta setup`'s flags (all but --yes are for scripts and tests).
type Options struct {
	Home       string
	TokenFile  string
	BaseURL    string
	Model      string
	Name       string
	APIKeyFile string
	Context    int
	Vision     *bool
	Search     string // exa | none
	Yes        bool   // answer every question with its default
	Starting   bool   // run by `lobsta` before it starts: no "start lobsta with" at the end
}

// ---------- environment ----------

// InWSL tells whether lobsta runs in Windows' WSL.
func InWSL() bool {
	data, err := os.ReadFile("/proc/sys/kernel/osrelease")
	return err == nil && strings.Contains(strings.ToLower(string(data)), "microsoft")
}

// WSLMirrored is WSL's networking mode: "mirrored" (1), NAT (0), or unknown (-1).
func WSLMirrored() int {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "wslinfo", "--networking-mode").Output()
	mode := strings.ToLower(strings.TrimSpace(string(out)))
	switch {
	case err != nil || mode == "":
		return -1
	case mode == "mirrored":
		return 1
	}
	return 0
}

// windowsHostIP is the Windows host as seen from WSL in NAT mode (the default gateway).
func windowsHostIP() string {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, _ := exec.CommandContext(ctx, "ip", "route", "show", "default").Output()
	if m := regexp.MustCompile(`default via (\S+)`).FindSubmatch(out); m != nil {
		return string(m[1])
	}
	return ""
}

var localURL = regexp.MustCompile(`//(127\.0\.0\.1|localhost)[:/]`)

// NetworkHint says why a model server might be unreachable, and what to do.
func NetworkHint(baseURL string) string {
	if !InWSL() || !localURL.MatchString(baseURL) {
		return "is the model server running, at this address?"
	}
	if WSLMirrored() == 0 {
		host := windowsHostIP()
		if host == "" {
			host = "<windows-ip>"
		}
		return "WSL can't reach Windows' 127.0.0.1 in its default network mode. Either add " +
			"networkingMode=mirrored under [wsl2] in %UserProfile%\\.wslconfig and run `wsl --shutdown`, " +
			fmt.Sprintf("or use http://%s:<port>/v1 with the server listening on 0.0.0.0.", host)
	}
	return "is the model server running on Windows? (WSL reaches it at 127.0.0.1 in mirrored mode)"
}

// ---------- config.toml ----------

var bareKey = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

func tomlKey(key string) string {
	if bareKey.MatchString(key) {
		return key
	}
	return tomlString(key)
}

func tomlString(s string) string {
	data, _ := llm.Marshal(s) // a JSON string is a TOML basic string
	return string(data)
}

// ModelSection is a [models.NAME] table for config.toml.
func ModelSection(name, baseURL, model string, context int, vision bool, apiKey, apiKeyFile string) string {
	lines := []string{"[models." + tomlKey(name) + "]", "base_url = " + tomlString(baseURL), "model = " + tomlString(model)}
	if apiKeyFile != "" {
		lines = append(lines, "api_key_file = "+tomlString(apiKeyFile))
	} else if apiKey != "" {
		lines = append(lines, "api_key = "+tomlString(apiKey))
	}
	lines = append(lines, "context = "+strconv.Itoa(context), "vision = "+strconv.FormatBool(vision))
	return strings.Join(lines, "\n") + "\n"
}

var servers = []struct {
	port  int
	label string
}{{8080, "llama.cpp"}, {11434, "Ollama"}, {1234, "LM Studio"}, {8000, "vLLM"}, {30000, "SGLang"}}

type server struct {
	label, url, state string
	ids               []string
}

// findServers looks for OpenAI-compatible servers on the usual local ports, all at once.
func findServers() []server {
	hosts := []string{"127.0.0.1"}
	if InWSL() && WSLMirrored() == 0 {
		if ip := windowsHostIP(); ip != "" {
			hosts = append(hosts, ip)
		}
	}
	found := make([]server, len(hosts)*len(servers))
	var wg sync.WaitGroup
	for h, host := range hosts {
		for s, srv := range servers {
			wg.Add(1)
			go func(i int, host string, port int, label string) {
				defer wg.Done()
				address := fmt.Sprintf("http://%s:%d/v1", host, port)
				if state, ids := llm.Probe(address, "", time.Second); state != "" {
					if host != "127.0.0.1" {
						label += " on Windows"
					}
					found[i] = server{label, address, state, ids}
				}
			}(h*len(servers)+s, host, srv.port, srv.label)
		}
	}
	wg.Wait()
	var out []server
	for _, s := range found {
		if s.url != "" {
			out = append(out, s)
		}
	}
	return out
}

// ServerFacts is the context length and whether the model reads images, as the server reports
// them; 0 and nil where it doesn't say.
func ServerFacts(baseURL, model, apiKey string) (int, *bool) {
	root := strings.TrimSuffix(strings.TrimRight(baseURL, "/"), "/v1")
	get := func(address string, body any) map[string]any {
		var payload io.Reader
		method := http.MethodGet
		if body != nil {
			data, _ := json.Marshal(body)
			payload, method = bytes.NewReader(data), http.MethodPost
		}
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		req, err := http.NewRequestWithContext(ctx, method, address, payload)
		if err != nil {
			return nil
		}
		req.Header.Set("User-Agent", version.UserAgent())
		if apiKey != "" {
			req.Header.Set("Authorization", "Bearer "+apiKey)
		}
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			return nil
		}
		defer resp.Body.Close()
		var data map[string]any
		if resp.StatusCode >= 400 || json.NewDecoder(resp.Body).Decode(&data) != nil {
			return nil
		}
		return data
	}
	num := func(v any) int {
		switch n := v.(type) {
		case float64:
			return int(n)
		case string:
			i, _ := strconv.Atoi(n)
			return i
		}
		return 0
	}
	obj := func(v any) map[string]any { m, _ := v.(map[string]any); return m }
	boolean := func(b bool) *bool { return &b }

	tokens := 0
	var vision *bool
	if props := get(root+"/props", nil); props != nil { // llama.cpp
		if tokens = num(obj(props["default_generation_settings"])["n_ctx"]); tokens == 0 {
			tokens = num(props["n_ctx"])
		}
		if modalities := obj(props["modalities"]); modalities != nil {
			v, _ := modalities["vision"].(bool)
			vision = boolean(v)
		}
	}
	if tokens == 0 || vision == nil { // vLLM, SGLang; llama.cpp in router mode; OpenRouter-style lists
		var entry map[string]any
		list, _ := get(root+"/v1/models", nil)["data"].([]any)
		for _, item := range list {
			if m := obj(item); m != nil && m["id"] == model {
				entry = m
				break
			}
		}
		var args []string // llama.cpp router: the model's flags
		if a, ok := obj(entry["status"])["args"].([]any); ok {
			for _, x := range a {
				args = append(args, fmt.Sprint(x))
			}
		}
		flag := 0
		for i := 0; i+1 < len(args); i++ {
			if args[i] == "--ctx-size" || args[i] == "-c" {
				flag, _ = strconv.Atoi(args[i+1])
				break
			}
		}
		if tokens == 0 {
			tokens = num(entry["max_model_len"])
		}
		if tokens == 0 {
			tokens = flag
		}
		if tokens == 0 {
			tokens = num(entry["context_length"]) // the model's maximum: only when nothing says what is served
		}
		if m, ok := obj(entry["architecture"])["input_modalities"].([]any); ok && vision == nil {
			image := false
			for _, x := range m {
				image = image || x == "image"
			}
			vision = boolean(image)
		}
	}
	if tokens == 0 || vision == nil { // LM Studio
		lm := get(root+"/api/v0/models/"+url.PathEscape(model), nil)
		if tokens == 0 {
			tokens = num(lm["loaded_context_length"])
		}
		if t, ok := lm["type"]; ok && vision == nil {
			vision = boolean(t == "vlm")
		}
	}
	if tokens == 0 || vision == nil { // Ollama
		show := get(root+"/api/show", map[string]any{"model": model})
		if m := regexp.MustCompile(`num_ctx\s+(\d+)`).FindStringSubmatch(fmt.Sprint(show["parameters"])); m != nil && tokens == 0 {
			tokens, _ = strconv.Atoi(m[1])
		}
		if caps, ok := show["capabilities"].([]any); ok && vision == nil {
			v := false
			for _, c := range caps {
				v = v || c == "vision"
			}
			vision = boolean(v)
		}
	}
	return tokens, vision
}

var unsafeName = regexp.MustCompile(`[^A-Za-z0-9_-]+`)

// ModelName is a short, unique name for /model in Telegram, from the model id.
func ModelName(model string, taken map[string]bool) string {
	parts := strings.Split(model, "/")
	last, _, _ := strings.Cut(parts[len(parts)-1], ":")
	base := strings.Trim(unsafeName.ReplaceAllString(last, "-"), "-")
	if base == "" {
		base = "model"
	}
	name := base
	for n := 2; taken[name]; n++ {
		name = fmt.Sprintf("%s-%d", base, n)
	}
	return name
}

// ---------- the questions ----------

type session struct {
	o Options
	p *prompt
}

// setupModel asks about one model; it returns its TOML section, or "".
func (s *session) setupModel(taken map[string]bool) string {
	p, o := s.p, s.o
	var found []server
	if o.BaseURL == "" {
		found = findServers()
	}
	baseURL := o.BaseURL
	if len(found) == 0 && baseURL == "" {
		fmt.Fprintln(p.out, "  No model server found on this computer. How to start one: "+
			"https://github.com/nochinsky/lobsta/blob/main/docs/models.md")
	}
	for baseURL == "" {
		if len(found) > 0 {
			var options []string
			for _, srv := range found {
				note := fmt.Sprintf("(%d models)", len(srv.ids))
				if srv.state != "ok" {
					note = "(needs an API key)"
				}
				options = append(options, fmt.Sprintf("%s at %s  %s", srv.label, srv.url, note))
			}
			i := p.choose("  Server", append(options, "another address (a cloud API or another server)"), 1)
			if i < len(found) {
				baseURL = found[i].url
				break
			}
		}
		def := "http://127.0.0.1:8080/v1"
		if len(found) > 0 {
			def = ""
		}
		baseURL = p.ask("  Server URL (OpenAI-compatible, ends in /v1)", def)
	}
	apiKey, keyFile := "", ""
	if o.APIKeyFile != "" {
		keyFile = absolute(o.APIKeyFile)
		apiKey, _ = config.ReadSecret(keyFile, o.Home)
	}
	state, ids := llm.Probe(baseURL, apiKey, 5*time.Second)
	if state == "key" && o.APIKeyFile == "" {
		answer := p.secret("  The server needs an API key. Paste it, or the path of a file containing it: ")
		if info, err := os.Stat(config.ExpandUser(answer)); answer != "" && err == nil && info.Mode().IsRegular() {
			keyFile = absolute(answer)
			apiKey, _ = config.ReadSecret(keyFile, o.Home)
		} else {
			apiKey = answer
		}
		state, ids = llm.Probe(baseURL, apiKey, 5*time.Second)
	}
	if state == "key" {
		fmt.Fprintln(p.err, "  The server rejected that key.")
		return ""
	}
	if state == "" {
		fmt.Fprintf(p.out, "  %s Can't reach %s right now: %s\n", ui.Warn(), baseURL, NetworkHint(baseURL))
		if o.Yes || !p.yes("  Add it anyway?", false) {
			return ""
		}
	}
	model := o.Model
	switch {
	case model != "":
	case len(ids) > 1:
		model = ids[p.choose("  Which model", ids, 1)]
	case len(ids) == 1:
		model = ids[0]
	default:
		model = p.ask("  Model id (as the server calls it)", "")
	}
	if model == "" {
		return ""
	}
	foundContext, foundVision := 0, (*bool)(nil)
	if state == "ok" {
		foundContext, foundVision = ServerFacts(baseURL, model, apiKey)
	}
	tokens := o.Context
	if tokens == 0 {
		tokens = foundContext
	}
	for tokens <= 0 {
		ollama := strings.Contains(baseURL, ":11434") // Ollama's own default context is small: guess low, not high
		where, def := "see the server's settings", "32768"
		if ollama {
			where, def = "Ollama: OLLAMA_CONTEXT_LENGTH or the app's settings", "4096"
		}
		tokens, _ = strconv.Atoi(p.ask("  Context length in tokens ("+where+")", def))
	}
	vision := false
	switch {
	case o.Vision != nil:
		vision = *o.Vision
	case foundVision != nil:
		vision = *foundVision
	default:
		vision = p.yes("  Can it read images?", false)
	}
	name := o.Name
	if name == "" {
		name = ModelName(model, taken)
	}
	reads, source := "", ""
	if vision {
		reads = ", reads images"
	}
	if foundContext > 0 && o.Context == 0 {
		source = " (from the server)"
	}
	fmt.Fprintf(p.out, "  %s %s: %d tokens of context%s%s; called '%s' in Telegram\n", ui.OK(), model, tokens, reads, source, name)
	return ModelSection(name, baseURL, model, tokens, vision, apiKey, keyFile)
}

func absolute(path string) string {
	abs, err := filepath.Abs(config.ExpandUser(path))
	if err != nil {
		return path
	}
	return abs
}

// pairNow waits for the owner's first message to the bot and allows that account; false if
// skipped (Ctrl+C).
func (s *session) pairNow(tg *telegram.Client, acc *access.Access, botName string) bool {
	p := s.p
	fmt.Fprintf(p.out, "  Now open https://t.me/%s and press Start, to connect your account (Ctrl+C skips)…\n", botName)
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	offset := int64(0)
	for {
		raw, err := tg.CallContext(ctx, "getUpdates", telegram.P{"timeout": 50, "offset": offset,
			"allowed_updates": []string{"message"}}, 70*time.Second)
		if ctx.Err() != nil {
			fmt.Fprintln(p.out)
			return false
		}
		if err != nil {
			fmt.Fprintf(p.out, "  %s couldn't read the bot's messages: %v\n", ui.Warn(), err)
			return false
		}
		var updates []telegram.Update
		json.Unmarshal(raw, &updates)
		for _, u := range updates {
			offset = u.UpdateID + 1
			m := u.Message
			if m == nil || m.Chat == nil || m.Chat.Type != "private" || m.From == nil || m.From.ID == 0 {
				continue
			}
			who := m.From.FirstName
			if m.From.Username != "" {
				who += " (@" + m.From.Username + ")"
			}
			if !p.yes(fmt.Sprintf("  Message from %s. Is this you?", strings.TrimSpace(who)), true) {
				continue
			}
			if err := acc.Add(strconv.FormatInt(m.From.ID, 10)); err != nil {
				fmt.Fprintf(p.out, "  %s couldn't save it: %v\n", ui.Bad(), err)
				return false
			}
			tg.Call("getUpdates", telegram.P{"offset": offset, "timeout": 0}) // mark it read, so lobsta doesn't answer it later
			tg.Call("sendMessage", telegram.P{"chat_id": m.Chat.ID,
				"text": "Connected. I'll answer once lobsta is running on your computer."})
			fmt.Fprintf(p.out, "  %s connected: only you can use @%s\n", ui.OK(), botName)
			return true
		}
	}
}

// setupExa asks for an optional Exa key, checks it with one search and saves it as
// <home>/exa-key.
func (s *session) setupExa() bool {
	p := s.p
	fmt.Fprintln(p.out, "  lobsta searches the web with Exa. Without a key it uses Exa's free tier, which is rate-limited")
	fmt.Fprintln(p.out, "  (searches fail with HTTP 429 at busy times). A free key avoids that: https://dashboard.exa.ai/api-keys")
	for {
		key := p.secret("  Exa API key (Enter to skip): ")
		if key == "" {
			fmt.Fprintln(p.out, "  Skipped: searching with the free tier.")
			return false
		}
		note := fmt.Sprintf("  %s key works", ui.OK())
		_, err := tools.Exa(context.Background(), "web_search_exa", map[string]any{"query": "python.org", "numResults": 1}, key, 20*time.Second)
		if err != nil {
			if !tools.NoCreditsLeft(err) {
				fmt.Fprintf(p.err, "  %s that key didn't work: %s\n", ui.Bad(), strings.SplitN(err.Error(), "\n", 2)[0])
				if !p.tty {
					return false
				}
				continue
			}
			// a real key; the account has no credits (yet)
			note = fmt.Sprintf("  %s the key is valid, but your Exa account has no credits (see Billing at\n"+
				"    https://dashboard.exa.ai). Until it has some, lobsta searches with the free tier.", ui.Warn())
		}
		text := "# Exa API key for lobsta's web search. Private.\n" + key + "\n"
		if err := store.WriteAtomic(filepath.Join(s.o.Home, config.ExaKey), []byte(text), 0o600); err != nil {
			fmt.Fprintf(p.err, "  %s couldn't save it: %v\n", ui.Bad(), err)
			return false
		}
		fmt.Fprintln(p.out, note)
		return true
	}
}

var tokenPattern = regexp.MustCompile(`^\d+:[A-Za-z0-9_-]{30,}$`) // a Telegram bot token

// Run is `lobsta setup`; it returns the exit code.
func Run(o Options) int {
	s := &session{o: o, p: newPrompt(os.Stdin, os.Stdout, os.Stderr)}
	s.p.defaults = o.Yes
	return s.run()
}

func (s *session) run() int {
	p, o := s.p, s.o
	home := o.Home
	if err := os.MkdirAll(home, 0o700); err != nil {
		fmt.Fprintf(p.err, "lobsta: cannot create %s: %v\n", home, err)
		return 1
	}
	os.Chmod(home, 0o700)
	configFile := filepath.Join(home, "config.toml")
	fmt.Fprintf(p.out, "%s  %s\n\n", ui.Paint("lobsta setup", "1"), ui.Paint("everything is saved in "+home, "2"))

	if _, err := os.Stat(configFile); err == nil && !o.Yes {
		what := p.choose("Already configured. What now", []string{"add a model", "add an Exa key (web search without rate limits)",
			"start over (keeps the token, pairing and chats)", "nothing"}, 4)
		switch what {
		case 0:
			var existing struct {
				Models map[string]any `toml:"models"`
			}
			toml.DecodeFile(configFile, &existing)
			taken := map[string]bool{}
			for name := range existing.Models {
				taken[name] = true
			}
			section := s.setupModel(taken)
			if section == "" {
				return 0
			}
			f, err := os.OpenFile(configFile, os.O_WRONLY|os.O_APPEND, 0)
			if err == nil {
				_, err = f.WriteString("\n" + section)
				f.Close()
			}
			if err == nil {
				_, err = config.Load(home)
			}
			if err != nil {
				fmt.Fprintf(p.err, "lobsta: %v\n", err)
				return 1
			}
			fmt.Fprintln(p.out, "Added. Restart lobsta to use it (/model in Telegram).")
			return 0
		case 1:
			if s.setupExa() {
				fmt.Fprintln(p.out, "Saved. Restart lobsta to use it.")
			}
			return 0
		case 3:
			return 0
		}
		backup := filepath.Join(home, "config.toml.bak")
		if err := os.Rename(configFile, backup); err != nil {
			fmt.Fprintf(p.err, "lobsta: %v\n", err)
			return 1
		}
		fmt.Fprintf(p.out, "(old config saved as %s)\n\n", backup)
	}

	fmt.Fprintln(p.out, ui.Paint("1/4 Telegram", "1"))
	tokenFile := filepath.Join(home, "telegram-token")
	var token, name string
	if _, err := os.Stat(tokenFile); err == nil {
		token, _ = config.ReadSecret("telegram-token", home)
		if name, err = telegram.New(token).Username(); err == nil {
			fmt.Fprintf(p.out, "  %s @%s (token already saved)\n", ui.OK(), name)
		} else {
			fmt.Fprintf(p.out, "  %s token already saved, but Telegram says: %v\n", ui.Warn(), err)
		}
	} else {
		if o.TokenFile == "" {
			fmt.Fprintln(p.out, "  In Telegram, open @BotFather, send /newbot, and paste the token it gives you.")
		}
		for {
			if o.TokenFile != "" {
				token, _ = config.ReadSecret(absolute(o.TokenFile), home)
			} else {
				token = p.secret("  Bot token: ")
			}
			var err error
			if !tokenPattern.MatchString(token) {
				err = errors.New("it should look like 123456789:AAH… (digits, a colon, then letters)")
			} else {
				name, err = telegram.New(token).Username()
			}
			if err == nil {
				break
			}
			fmt.Fprintf(p.err, "  %s that token doesn't work: %v\n", ui.Bad(), err)
			if o.TokenFile != "" || !p.tty {
				return 1
			}
		}
		text := fmt.Sprintf("# Telegram bot token for @%s. Private.\n%s\n", name, token)
		if err := store.WriteAtomic(tokenFile, []byte(text), 0o600); err != nil {
			fmt.Fprintf(p.err, "lobsta: %v\n", err)
			return 1
		}
		fmt.Fprintf(p.out, "  %s @%s\n", ui.OK(), name)
	}
	acc := access.New(home)
	if name != "" && len(acc.Allowed()) == 0 && !o.Yes && p.tty {
		s.pairNow(telegram.New(token), acc, name)
	}

	search := o.Search
	if search == "" {
		search = "exa"
	}
	if _, err := os.Stat(configFile); err != nil {
		fmt.Fprintln(p.out, "\n"+ui.Paint("2/4 Model", "1"))
		section := s.setupModel(nil)
		if section == "" {
			fmt.Fprintln(p.err, "No model configured; run lobsta setup again when your model server is ready.")
			return 1
		}
		if search == "exa" {
			fmt.Fprintln(p.out, "\n"+ui.Paint("3/4 Web search (Exa)", "1"))
			if _, err := os.Stat(filepath.Join(home, config.ExaKey)); err == nil {
				fmt.Fprintf(p.out, "  %s key already saved\n", ui.OK())
			} else if o.Yes || !p.tty {
				fmt.Fprintln(p.out, "  free tier (add a free key later with: lobsta setup)")
			} else {
				s.setupExa()
			}
		}
		box := tools.NewSandbox(config.DefaultSandbox())
		problem := box.Check()
		usable := problem == "" || strings.Contains(problem, "image")
		text := strings.Join([]string{
			"# lobsta configuration. All options: https://github.com/nochinsky/lobsta/blob/main/data/config.example.toml",
			"", "[telegram]", `token_file = "telegram-token"`, "", section,
			"[search]", "provider = " + tomlString(search), "",
			"[sandbox]", "enabled = " + strconv.FormatBool(usable), ""}, "\n")
		if err := store.WriteAtomic(configFile, []byte(text), 0o600); err != nil {
			fmt.Fprintf(p.err, "lobsta: %v\n", err)
			return 1
		}
		if _, err := config.Load(home); err != nil {
			fmt.Fprintf(p.err, "lobsta: %v\n", err)
			return 1
		}

		fmt.Fprintln(p.out, "\n"+ui.Paint("4/4 Python sandbox (Podman)", "1"))
		switch {
		case !usable:
			fmt.Fprintf(p.out, "  %s %s\n  Without a sandbox, lobsta uses a simple calculator instead of Python.\n", ui.Warn(), problem)
		case problem != "":
			fmt.Fprintln(p.out, "  Getting the sandbox image (one time, ~1 GB; Ctrl+C skips)…")
			interrupt := make(chan os.Signal, 1)
			signal.Notify(interrupt, os.Interrupt) // Ctrl+C stops podman, not setup
			err := box.InstallImage()
			signal.Stop(interrupt)
			if err != nil {
				fmt.Fprintf(p.out, "  %s no sandbox image yet; get it later with: lobsta sandbox build\n", ui.Warn())
			} else {
				fmt.Fprintf(p.out, "  %s sandbox ready\n", ui.OK())
			}
		default:
			fmt.Fprintf(p.out, "  %s sandbox ready\n", ui.OK())
		}
	}

	fmt.Fprintln(p.out, "\nDone. Change settings with `lobsta config`; add models or an Exa key with `lobsta setup`.")
	if o.Starting {
		return 0
	}
	fmt.Fprintln(p.out, "Start lobsta with:  lobsta")
	if code, _ := acc.EnsureCode(); code != "" {
		if name == "" {
			name = "your bot"
		}
		fmt.Fprintf(p.out, "Then send  /pair %s  to @%s in Telegram.\n", code, name)
	}
	return 0
}
