// Package config reads lobsta's configuration. Everything lives in one folder, LOBSTA_HOME
// (default ~/.lobsta):
//
//	~/.lobsta/
//	  config.toml          models, search, sandbox (all options: data/config.example.toml)
//	  telegram-token       bot token (private)
//	  allowed-users        Telegram user IDs allowed to talk to the bot (written by /pair)
//	  pairing-code         one-time code while nobody is paired
//	  exa-key              optional Exa API key (written by lobsta setup)
//	  system.md            optional: replaces the built-in system prompt
//	  chats/<chat>/        per-chat state and one folder per conversation
package config

import (
	"bufio"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/BurntSushi/toml"
)

// ExaKey is the file in the home folder that holds the Exa API key; lobsta setup writes it.
const ExaKey = "exa-key"

// DefaultImage is the sandbox image this version of lobsta runs.
const DefaultImage = "lobsta-sandbox:2"

// Error is a problem with the configuration, explained for the user.
type Error struct{ Msg string }

func (e *Error) Error() string { return e.Msg }

func errorf(format string, args ...any) error { return &Error{fmt.Sprintf(format, args...)} }

// Model is one [models.NAME] table.
type Model struct {
	Name    string
	BaseURL string
	Model   string // the id the server uses
	APIKey  string
	Context int            // tokens
	Vision  bool           // the model reads images
	Extra   map[string]any // request fields sent every time
	Timeout int            // seconds per request (includes loading a sleeping model)
}

// Sandbox is the [sandbox] table: the python tool's Podman container.
type Sandbox struct {
	Enabled     bool
	Image       string
	Memory      string
	Disk        string // /workspace's limit
	CPUs        float64
	Timeout     int // seconds per python call
	IdleMinutes int
}

// DefaultSandbox is the [sandbox] table when config.toml leaves it out.
func DefaultSandbox() Sandbox {
	return Sandbox{Enabled: true, Image: DefaultImage, Memory: "2g", Disk: "5g", CPUs: 2, Timeout: 120, IdleMinutes: 15}
}

// Search is the [search] table.
type Search struct {
	Provider  string // exa | none
	ExaAPIKey string // optional: without it Exa's free tier is rate-limited
}

// Config is the whole configuration.
type Config struct {
	Home          string
	TelegramToken string
	Models        []*Model // in the file's order; the first is the default
	Sandbox       Sandbox
	Search        Search
	MaxSteps      int
}

// DefaultModel is the first model in config.toml.
func (c *Config) DefaultModel() *Model { return c.Models[0] }

// ModelNamed is the model called name, or nil.
func (c *Config) ModelNamed(name string) *Model {
	for _, m := range c.Models {
		if m.Name == name {
			return m
		}
	}
	return nil
}

// ModelNames lists the models in the file's order.
func (c *Config) ModelNames() []string {
	names := make([]string, len(c.Models))
	for i, m := range c.Models {
		names[i] = m.Name
	}
	return names
}

// Secrets are the values that must never appear in a log line or a reply.
func (c *Config) Secrets() []string {
	var out []string
	for _, s := range append([]string{c.TelegramToken, c.Search.ExaAPIKey}, c.modelKeys()...) {
		if s != "" {
			out = append(out, s)
		}
	}
	return out
}

func (c *Config) modelKeys() []string {
	var keys []string
	for _, m := range c.Models {
		keys = append(keys, m.APIKey)
	}
	return keys
}

// Home is the data folder: $LOBSTA_HOME, or ~/.lobsta.
func Home() string {
	if h := os.Getenv("LOBSTA_HOME"); h != "" {
		return ExpandUser(h)
	}
	home, err := os.UserHomeDir()
	if err != nil {
		home = "."
	}
	return filepath.Join(home, ".lobsta")
}

// ExpandUser replaces a leading ~ with the home folder.
func ExpandUser(path string) string {
	if path == "~" || strings.HasPrefix(path, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, path[1:])
		}
	}
	return path
}

// ReadSecret is the first line of a file (relative to base) that is not empty or a comment,
// or "" for an empty value.
func ReadSecret(value, base string) (string, error) {
	if value == "" {
		return "", nil
	}
	path := ExpandUser(value)
	if !filepath.IsAbs(path) {
		path = filepath.Join(base, path)
	}
	f, err := os.Open(path)
	if errors.Is(err, fs.ErrNotExist) {
		return "", errorf("secret file not found: %s", path)
	}
	if err != nil {
		return "", errorf("cannot read %s: %v", path, err)
	}
	defer f.Close()
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSuffix(scanner.Text(), "\r")
		if strings.TrimSpace(line) != "" && !strings.HasPrefix(line, "#") {
			return strings.TrimSpace(line), nil
		}
	}
	return "", scanner.Err()
}

// table is a TOML table as decoded.
type table = map[string]any

// secret reads name = "...", name_env = "VAR" or name_file = "path" from t.
func secret(t table, name, base, what string) (string, error) {
	if v, ok := t[name]; ok && v != "" {
		return fmt.Sprint(v), nil
	}
	if v, ok := t[name+"_env"].(string); ok && v != "" {
		value := os.Getenv(v)
		if value == "" {
			return "", errorf("%s: environment variable %s is empty", what, v)
		}
		return value, nil
	}
	file, _ := t[name+"_file"].(string)
	return ReadSecret(file, base)
}

// Load reads <home>/config.toml.
func Load(home string) (*Config, error) {
	path := filepath.Join(home, "config.toml")
	text, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, errorf("no configuration at %s; run: lobsta setup", path)
	}
	if err != nil {
		return nil, errorf("cannot read %s: %v", path, err)
	}
	var raw table
	meta, err := toml.Decode(string(text), &raw)
	if err != nil {
		return nil, errorf("%s: %v", path, err)
	}
	order := keyOrder(meta)

	tg, _ := raw["telegram"].(table)
	tokenFile := "telegram-token"
	if v, ok := tg["token_file"].(string); ok {
		tokenFile = v
	}
	token, err := ReadSecret(tokenFile, home)
	if err != nil {
		return nil, err
	}
	if token == "" {
		return nil, errorf("Telegram token is empty; run: lobsta setup")
	}

	cfg := &Config{Home: home, TelegramToken: token, MaxSteps: 20}
	models, _ := raw["models"].(table)
	for _, name := range order.children("models") {
		t, ok := models[name].(table)
		if !ok {
			return nil, errorf("[models.%s] must be a table", name)
		}
		m, err := model(name, t, home, order)
		if err != nil {
			return nil, err
		}
		cfg.Models = append(cfg.Models, m)
	}
	if len(cfg.Models) == 0 {
		return nil, errorf("no [models.*] in config.toml; run: lobsta setup")
	}

	if cfg.Sandbox, err = sandbox(raw); err != nil {
		return nil, err
	}
	if cfg.Search, err = search(raw, home); err != nil {
		return nil, err
	}
	if agent, ok := raw["agent"].(table); ok {
		if cfg.MaxSteps, err = intOf(agent, "max_steps", 20, "[agent]"); err != nil {
			return nil, err
		}
	}
	return cfg, nil
}

func model(name string, t table, home string, order keys) (*Model, error) {
	what := fmt.Sprintf("[models.%s]", name)
	for _, required := range []string{"base_url", "model"} {
		if _, ok := t[required]; !ok {
			return nil, errorf("%s needs %s", what, required)
		}
	}
	baseURL, ok1 := t["base_url"].(string)
	id, ok2 := t["model"].(string)
	if !ok1 || !ok2 {
		return nil, errorf("%s: base_url and model must be text", what)
	}
	apiKey, err := secret(t, "api_key", home, what)
	if err != nil {
		return nil, err
	}
	m := &Model{Name: name, BaseURL: strings.TrimRight(baseURL, "/"), Model: id, APIKey: apiKey}
	if m.Context, err = intOf(t, "context", 32768, what); err != nil {
		return nil, err
	}
	if m.Timeout, err = intOf(t, "timeout", 900, what); err != nil {
		return nil, err
	}
	if v, ok := t["vision"]; ok {
		if m.Vision, ok = v.(bool); !ok {
			return nil, errorf("%s: vision must be true or false", what)
		}
	}
	// Thinking and sampling are the server's settings. Older configs listed effort levels
	// (0.2: [models.x.effort] + default_effort; 0.1: [models.x.thinking] on/off): the default
	// level's fields keep being sent, so they behave as before.
	m.Extra = map[string]any{}
	for k, v := range oldLevel(name, t, order) {
		m.Extra[k] = v
	}
	if extra, ok := t["extra"].(table); ok {
		for k, v := range extra {
			m.Extra[k] = v
		}
	}
	return m, nil
}

// oldLevel is the request fields of an old config's default thinking or effort level.
func oldLevel(name string, t table, order keys) table {
	effort, hasEffort := t["effort"].(table)
	thinking, hasThinking := t["thinking"].(table)
	levels, kind := effort, "effort"
	if len(effort) == 0 {
		levels, kind = table{}, "thinking"
		for _, k := range []string{"on", "off"} {
			if v, ok := thinking[k]; ok {
				levels[k] = v
			}
		}
	}
	if len(levels) == 0 {
		return nil
	}
	def, _ := t["default_effort"].(string)
	if def == "" && hasThinking && !hasEffort {
		def = "on"
	}
	if level, ok := levels[def].(table); ok {
		return level
	}
	for _, k := range order.children("models", name, kind) { // the first one in the file
		if level, ok := levels[k].(table); ok {
			return level
		}
	}
	return nil
}

func sandbox(raw table) (Sandbox, error) {
	sb := DefaultSandbox()
	t, _ := raw["sandbox"].(table)
	if t == nil {
		return sb, nil
	}
	var err error
	if v, ok := t["enabled"]; ok {
		if sb.Enabled, ok = v.(bool); !ok {
			return sb, errorf("[sandbox] enabled must be true or false")
		}
	}
	// the old default image has no firewall: move to the current one
	if image, ok := t["image"].(string); ok && image != "lobsta-sandbox:1" {
		sb.Image = image
	}
	for key, dest := range map[string]*string{"memory": &sb.Memory, "disk": &sb.Disk} {
		if v, ok := t[key]; ok {
			*dest = fmt.Sprint(v)
		}
	}
	if v, ok := t["cpus"]; ok {
		if sb.CPUs, err = number(v); err != nil {
			return sb, errorf("[sandbox] cpus must be a number")
		}
	}
	if sb.Timeout, err = intOf(t, "timeout", sb.Timeout, "[sandbox]"); err != nil {
		return sb, err
	}
	if sb.IdleMinutes, err = intOf(t, "idle_minutes", sb.IdleMinutes, "[sandbox]"); err != nil {
		return sb, err
	}
	return sb, nil
}

func search(raw table, home string) (Search, error) {
	t, _ := raw["search"].(table)
	provider := "exa"
	if v, ok := t["provider"].(string); ok {
		provider = v
	}
	// Before 0.5 there were also brave and searxng; such configs now use Exa (their keys are ignored).
	if provider == "brave" || provider == "searxng" {
		provider = "exa"
	}
	if provider != "exa" && provider != "none" {
		return Search{}, errorf("[search] provider must be exa or none (got %q)", provider)
	}
	key, err := secret(t, "exa_api_key", home, "[search]")
	if err != nil {
		return Search{}, err
	}
	if key == "" {
		if _, statErr := os.Stat(filepath.Join(home, ExaKey)); statErr == nil {
			if key, err = ReadSecret(ExaKey, home); err != nil {
				return Search{}, err
			}
		}
	}
	return Search{Provider: provider, ExaAPIKey: key}, nil
}

func number(v any) (float64, error) {
	switch n := v.(type) {
	case int64:
		return float64(n), nil
	case float64:
		return n, nil
	case string:
		return strconv.ParseFloat(strings.TrimSpace(n), 64)
	}
	return 0, fmt.Errorf("not a number: %v", v)
}

// intOf reads a whole number (also written as 8192.0 or "8192"), or def if it's absent.
func intOf(t table, key string, def int, what string) (int, error) {
	v, ok := t[key]
	if !ok {
		return def, nil
	}
	n, err := number(v)
	if err != nil {
		return 0, errorf("%s %s must be a number", what, key)
	}
	return int(n), nil
}

// keys is the order in which config.toml lists its keys (Go maps don't keep it).
type keys []toml.Key

func keyOrder(meta toml.MetaData) keys { return meta.Keys() }

// children lists the keys directly under a path, in the file's order.
func (ks keys) children(path ...string) []string {
	var out []string
	seen := map[string]bool{}
next:
	for _, k := range ks {
		if len(k) != len(path)+1 {
			continue
		}
		for i, p := range path {
			if k[i] != p {
				continue next
			}
		}
		if name := k[len(path)]; !seen[name] {
			seen[name] = true
			out = append(out, name)
		}
	}
	return out
}
