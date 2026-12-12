package setup

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"github.com/BurntSushi/toml"
	"github.com/nochinsky/lobsta/internal/access"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/fake"
	"github.com/nochinsky/lobsta/internal/telegram"
	"github.com/nochinsky/lobsta/internal/tools"
)

// piped is a prompt reading answers from text, as when setup's input is not a terminal.
func piped(answers string) (*prompt, *bytes.Buffer) {
	var out bytes.Buffer
	return &prompt{in: bufio.NewReader(strings.NewReader(answers)), out: &out, err: &out, fd: -1,
		exit: func(code int) { panic(fmt.Sprintf("exit %d", code)) }}, &out
}

func TestSetupPairsTheConfirmedSender(t *testing.T) {
	tg := fake.NewTelegram(t)
	tg.QueueUpdates(
		map[string]any{"update_id": 5, "message": map[string]any{"chat": map[string]any{"id": -9, "type": "group"}, "from": map[string]any{"id": 8}}},
		map[string]any{"update_id": 6, "message": map[string]any{"chat": map[string]any{"id": 7, "type": "private"},
			"from": map[string]any{"id": 7, "first_name": "Eve"}}})
	tg.QueueUpdates(map[string]any{"update_id": 9, "message": map[string]any{"chat": map[string]any{"id": 42, "type": "private"},
		"from": map[string]any{"id": 42, "first_name": "Me", "username": "me"}}})
	acc := access.New(t.TempDir())
	acc.EnsureCode()
	p, out := piped("n\ny\n") // not Eve; yes, me
	s := &session{p: p}
	if !s.pairNow(telegram.NewAt(tg.Server.URL, tg.Token), acc, "mybot") {
		t.Fatalf("not paired: %s", out)
	}
	if !reflect.DeepEqual(acc.Allowed(), map[string]bool{"42": true}) || acc.Code() != "" {
		t.Errorf("allowed %v, code %q", acc.Allowed(), acc.Code())
	}
	var offsets []float64
	calls := tg.Calls()
	for _, c := range calls {
		if c.Method == "getUpdates" {
			offsets = append(offsets, c.Params["offset"].(float64))
		}
	}
	if !reflect.DeepEqual(offsets, []float64{0, 7, 10}) { // the last call marks the pairing message read
		t.Errorf("offsets %v", offsets)
	}
	if last := calls[len(calls)-1]; last.Method != "sendMessage" || last.Params["chat_id"] != 42.0 {
		t.Errorf("last call %+v", last)
	}
	if !strings.Contains(out.String(), "Message from Me (@me). Is this you?") {
		t.Errorf("output %q", out)
	}
}

func TestSetupWritesLoadableSections(t *testing.T) {
	if tomlKey("qwen4") != "qwen4" || tomlKey("llama3.1:8b") != `"llama3.1:8b"` {
		t.Error("tomlKey")
	}
	section := ModelSection("llama3.1:8b", "http://127.0.0.1:11434/v1", "llama3.1:8b", 8192, true, `k"ey`, "")
	home := t.TempDir()
	os.WriteFile(filepath.Join(home, "config.toml"), []byte(section), 0o600)
	os.WriteFile(filepath.Join(home, "telegram-token"), []byte("t"), 0o600)
	cfg, err := config.Load(home)
	if err != nil {
		t.Fatal(err)
	}
	m := cfg.DefaultModel()
	if m.Name != "llama3.1:8b" || m.Model != "llama3.1:8b" || m.APIKey != `k"ey` || m.Context != 8192 || !m.Vision || len(m.Extra) != 0 {
		t.Errorf("%+v", m)
	}
	var any map[string]any
	if _, err := toml.Decode(ModelSection("a", "http://x/v1", "m", 1, false, "", "~/.keys/a"), &any); err != nil {
		t.Error(err)
	}
}

func TestModelNameIsShortAndUnique(t *testing.T) {
	for _, c := range []struct {
		model string
		taken []string
		want  string
	}{
		{"Qwen/Qwen3-30B-A3B", nil, "Qwen3-30B-A3B"},
		{"llama3.1:8b", []string{"llama3-1"}, "llama3-1-2"},
		{"llama3.1:8b", []string{"llama3-1", "llama3-1-2"}, "llama3-1-3"},
		{"///", nil, "model"},
	} {
		taken := map[string]bool{}
		for _, n := range c.taken {
			taken[n] = true
		}
		if got := ModelName(c.model, taken); got != c.want {
			t.Errorf("%s: %q", c.model, got)
		}
	}
}

func TestServerFacts(t *testing.T) {
	replies := map[string]map[string]any{ // what each kind of server answers; anything else is a 404
		"llama":    {"/props": map[string]any{"default_generation_settings": map[string]any{"n_ctx": 65536}, "modalities": map[string]any{"vision": true}}},
		"vllm":     {"/v1/models": map[string]any{"data": []any{map[string]any{"id": "other", "max_model_len": 1}, map[string]any{"id": "m", "max_model_len": 32000}}}},
		"lmstudio": {"/api/v0/models/org%2Fm": map[string]any{"type": "vlm", "loaded_context_length": 16384}},
		"ollama":   {"/api/show": map[string]any{"capabilities": []any{"completion", "vision"}, "parameters": "num_ctx 8192\ntemperature 1"}},
		// llama.cpp in router mode: /props is the router's; the model's flags and modalities are in the list
		"router": {"/props": map[string]any{"role": "router", "default_generation_settings": map[string]any{"n_ctx": 0}},
			"/v1/models": map[string]any{"data": []any{map[string]any{"id": "m", "context_length": 1048576,
				"architecture": map[string]any{"input_modalities": []any{"text", "image"}},
				"status":       map[string]any{"value": "loaded", "args": []any{"--ctx-size", "262144"}}}}}},
		"openrouter": {"/v1/models": map[string]any{"data": []any{map[string]any{"id": "m", "context_length": 131072,
			"architecture": map[string]any{"input_modalities": []any{"text"}}}}}},
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		kind, path, _ := strings.Cut(strings.TrimPrefix(r.URL.EscapedPath(), "/"), "/")
		body, ok := replies[kind]["/"+path]
		if !ok {
			http.NotFound(w, r)
			return
		}
		json.NewEncoder(w).Encode(body)
	}))
	defer server.Close()
	yes, no := true, false
	for _, c := range []struct {
		url, model string
		tokens     int
		vision     *bool
	}{
		{"/llama/v1", "m", 65536, &yes}, {"/vllm/v1/", "m", 32000, nil}, {"/lmstudio/v1", "org/m", 16384, &yes},
		{"/ollama/v1", "m", 8192, &yes}, {"/router/v1", "m", 262144, &yes}, {"/openrouter/v1", "m", 131072, &no},
		{"/unknown/v1", "m", 0, nil},
	} {
		tokens, vision := ServerFacts(server.URL+c.url, c.model, "")
		if tokens != c.tokens || (vision == nil) != (c.vision == nil) || vision != nil && *vision != *c.vision {
			t.Errorf("%s: %d %v", c.url, tokens, vision)
		}
	}
}

func ioctl(fd uintptr, request uintptr, arg unsafe.Pointer) error {
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, request, uintptr(arg)); errno != 0 {
		return errno
	}
	return nil
}

func TestAskSecretEchoesDotsAndHandlesPasteAndBackspace(t *testing.T) {
	master, err := os.OpenFile("/dev/ptmx", os.O_RDWR, 0)
	if err != nil {
		t.Skip("no pseudo-terminals here")
	}
	defer master.Close()
	var unlock int32
	var n uint32
	if ioctl(master.Fd(), syscall.TIOCSPTLCK, unsafe.Pointer(&unlock)) != nil || ioctl(master.Fd(), syscall.TIOCGPTN, unsafe.Pointer(&n)) != nil {
		t.Skip("no pseudo-terminals here")
	}
	tty, err := os.OpenFile(fmt.Sprintf("/dev/pts/%d", n), os.O_RDWR|syscall.O_NOCTTY, 0)
	if err != nil {
		t.Skip("no pseudo-terminals here")
	}
	defer tty.Close()
	go io.Copy(io.Discard, master)
	// once the prompt is up: a paste, a typo erased, a stray Escape
	time.AfterFunc(200*time.Millisecond, func() { master.Write([]byte("123:abcX\x7f\x1bdef\r")) })
	var out bytes.Buffer
	p := newPrompt(tty, &out, &out)
	if !p.tty {
		t.Fatal("the pty is not a terminal")
	}
	if got := p.secret("Token: "); got != "123:abcdef" {
		t.Errorf("secret %q", got)
	}
	if !strings.Contains(out.String(), "Token: •••••••") || strings.Contains(out.String(), "abc") {
		t.Errorf("echo %q", out.String())
	}
	if !tokenPattern.MatchString("123456789:AAH"+strings.Repeat("x", 32)) || tokenPattern.MatchString("123456789:AAHxx 123456789:AAHxx") {
		t.Error("tokenPattern")
	}
}

func TestSetupSavesAWorkingKey(t *testing.T) {
	// a fake Exa: "busy" is refused, "broke" is a real key without credits
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		key := r.Header.Get("x-api-key")
		if key == "busy" {
			w.WriteHeader(429)
			return
		}
		result := map[string]any{"content": []any{map[string]any{"type": "text", "text": "Title: hit"}}}
		if key == "broke" {
			result = map[string]any{"isError": true, "content": []any{map[string]any{"type": "text",
				"text": "web_search_exa error (402): You have exceeded your credits limit."}}}
		}
		data, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": 1, "result": result})
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprintf(w, "data: %s\n\n", data)
	}))
	defer server.Close()
	oldURL, oldRetry := tools.ExaURL, tools.ExaRetry
	tools.ExaURL, tools.ExaRetry = server.URL, []time.Duration{0}
	defer func() { tools.ExaURL, tools.ExaRetry = oldURL, oldRetry }()

	home := t.TempDir()
	key := func() string {
		data, _ := os.ReadFile(filepath.Join(home, config.ExaKey))
		return string(data)
	}
	exa := func(answer string) bool {
		p, _ := piped(answer)
		return (&session{o: Options{Home: home}, p: p}).setupExa()
	}
	if exa("busy\n") || key() != "" { // rejected: nothing saved
		t.Error("busy saved")
	}
	if exa("\n") { // skipped
		t.Error("skip saved")
	}
	if !exa("broke\n") || !strings.HasSuffix(key(), "\nbroke\n") { // valid, no credits: kept for later
		t.Errorf("broke: %q", key())
	}
	if !exa("good-key\n") || !strings.HasSuffix(key(), "\ngood-key\n") {
		t.Errorf("good: %q", key())
	}
	if info, _ := os.Stat(filepath.Join(home, config.ExaKey)); info.Mode().Perm() != 0o600 {
		t.Errorf("mode %v", info.Mode())
	}
	os.WriteFile(filepath.Join(home, "config.toml"), []byte("[models.a]\nbase_url = \"http://x\"\nmodel = \"m\"\n"), 0o600)
	os.WriteFile(filepath.Join(home, "telegram-token"), []byte("t"), 0o600)
	if cfg, err := config.Load(home); err != nil || cfg.Search.ExaAPIKey != "good-key" {
		t.Errorf("%v %+v", err, cfg)
	}
}

func TestNetworkHint(t *testing.T) {
	if InWSL() {
		t.Skip("in WSL the hint depends on its networking mode")
	}
	if hint := NetworkHint("http://127.0.0.1:8080/v1"); hint != "is the model server running, at this address?" {
		t.Errorf("hint outside WSL: %q", hint)
	}
}
