package config

import (
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
)

func write(t *testing.T, home, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(home, "telegram-token"), []byte("# c\n123:abc\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(home, "config.toml"), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func load(t *testing.T, home string) *Config {
	t.Helper()
	c, err := Load(home)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func TestLoad(t *testing.T) {
	home := t.TempDir()
	os.WriteFile(filepath.Join(home, "key"), []byte("secret-key\r\n"), 0o600)
	write(t, home, `[models.a]
base_url = "http://x/v1/"
model = "m"
api_key_file = "key"
default_effort = "high"
[models.a.effort]
off = { reasoning_effort = "none" }
high = { reasoning_effort = "high" }
[models.b]
base_url = "http://y"
model = "n"
[sandbox]
enabled = false
network = false
`)
	c := load(t, home)
	if c.TelegramToken != "123:abc" {
		t.Errorf("token %q", c.TelegramToken)
	}
	a := c.DefaultModel()
	if a.Name != "a" || a.BaseURL != "http://x/v1" || a.APIKey != "secret-key" {
		t.Errorf("model %+v", a)
	}
	// 0.2 effort levels: the default level's fields are sent every time
	if !reflect.DeepEqual(a.Extra, map[string]any{"reasoning_effort": "high"}) {
		t.Errorf("extra %v", a.Extra)
	}
	if len(c.ModelNamed("b").Extra) != 0 {
		t.Errorf("b extra %v", c.ModelNamed("b").Extra)
	}
	if !slices.Contains(c.Secrets(), "secret-key") || c.Sandbox.Enabled || c.Search.Provider != "exa" {
		t.Errorf("config %+v", c)
	}
	if c.MaxSteps != 20 || c.Sandbox.Image != DefaultImage || a.Context != 32768 || a.Timeout != 900 {
		t.Errorf("defaults %+v %+v", c, a)
	}
}

func TestModelsKeepTheFilesOrder(t *testing.T) {
	home := t.TempDir()
	write(t, home, "[models.zeta]\nbase_url = \"http://x\"\nmodel = \"z\"\n[models.alpha]\nbase_url = \"http://x\"\nmodel = \"a\"\n"+
		"[models.mid]\nbase_url = \"http://x\"\nmodel = \"m\"\n")
	if names := load(t, home).ModelNames(); !reflect.DeepEqual(names, []string{"zeta", "alpha", "mid"}) {
		t.Errorf("order %v: the first is the default", names)
	}
}

func TestOldThinkingFormatStillLoads(t *testing.T) {
	home := t.TempDir()
	write(t, home, "[models.q]\nbase_url = \"http://x\"\nmodel = \"q\"\n[models.q.thinking]\n"+
		"on = { chat_template_kwargs = { enable_thinking = true } }\n"+
		"off = { chat_template_kwargs = { enable_thinking = false } }\n")
	want := map[string]any{"chat_template_kwargs": map[string]any{"enable_thinking": true}}
	if got := load(t, home).DefaultModel().Extra; !reflect.DeepEqual(got, want) {
		t.Errorf("extra %v", got)
	}
}

func TestEffortLevelsWithoutDefaultAndExtraWins(t *testing.T) {
	home := t.TempDir()
	write(t, home, "[models.q]\nbase_url = \"http://x\"\nmodel = \"q\"\nextra = { temperature = 0.5 }\n"+
		"[models.q.effort]\nlow = { reasoning_effort = \"low\", temperature = 1.0 }\nhigh = { reasoning_effort = \"high\" }\n")
	want := map[string]any{"reasoning_effort": "low", "temperature": 0.5}
	if got := load(t, home).DefaultModel().Extra; !reflect.DeepEqual(got, want) {
		t.Errorf("extra %v", got)
	}
}

func TestErrors(t *testing.T) {
	home := t.TempDir()
	var cerr *Error
	if _, err := Load(home); !errors.As(err, &cerr) {
		t.Errorf("no config: %v", err)
	}
	write(t, home, "[models.a]\nbase_url = \"http://x\"\nmodel = \"m\"\n[search]\nprovider = \"bing\"\n")
	if _, err := Load(home); err == nil || !strings.Contains(err.Error(), "exa or none") {
		t.Errorf("bad provider: %v", err)
	}
	write(t, home, "[models.a]\nmodel = \"m\"\n")
	if _, err := Load(home); err == nil || !strings.Contains(err.Error(), "needs base_url") {
		t.Errorf("no base_url: %v", err)
	}
	write(t, home, "[telegram]\n")
	if _, err := Load(home); err == nil || !strings.Contains(err.Error(), "no [models.*]") {
		t.Errorf("no models: %v", err)
	}
}

func TestSearchOldProvidersAndKeyFile(t *testing.T) {
	home := t.TempDir()
	// before 0.5: brave and searxng; they now load as Exa, their settings ignored
	write(t, home, "[models.a]\nbase_url = \"http://x\"\nmodel = \"m\"\n"+
		"[search]\nprovider = \"brave\"\nbrave_api_key = \"bk\"\nsearxng_url = \"http://s\"\n")
	c := load(t, home)
	if c.Search.Provider != "exa" || c.Search.ExaAPIKey != "" || slices.Contains(c.Secrets(), "bk") {
		t.Errorf("search %+v", c.Search)
	}
	os.WriteFile(filepath.Join(home, "exa-key"), []byte("# Exa\nek-123\n"), 0o600) // written by lobsta setup
	if c := load(t, home); c.Search.ExaAPIKey != "ek-123" || !slices.Contains(c.Secrets(), "ek-123") {
		t.Errorf("search %+v", c.Search)
	}
	write(t, home, "[models.a]\nbase_url = \"http://x\"\nmodel = \"m\"\n[search]\nexa_api_key = \"inline\"\n")
	if c := load(t, home); c.Search.ExaAPIKey != "inline" {
		t.Errorf("search %+v", c.Search)
	}
	t.Setenv("MY_KEY", "from-env")
	write(t, home, "[models.a]\nbase_url = \"http://x\"\nmodel = \"m\"\napi_key_env = \"MY_KEY\"\n")
	if c := load(t, home); c.DefaultModel().APIKey != "from-env" {
		t.Errorf("model %+v", c.DefaultModel())
	}
}

func TestTheOldDefaultImageMovesToTheNewOne(t *testing.T) {
	home := t.TempDir()
	write(t, home, "[models.m]\nbase_url = \"http://x/v1\"\nmodel = \"m\"\n[sandbox]\nimage = \"lobsta-sandbox:1\"\ncpus = 3\nmemory = \"4g\"\n")
	c := load(t, home)
	if c.Sandbox.Image != "lobsta-sandbox:2" || c.Sandbox.CPUs != 3 || c.Sandbox.Memory != "4g" || !c.Sandbox.Enabled {
		t.Errorf("sandbox %+v", c.Sandbox)
	}
}
