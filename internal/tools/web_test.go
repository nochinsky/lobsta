package tools

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/ui"
)

type exaCall struct {
	path, key string
	params    map[string]any
}

// fakeExa answers like Exa's MCP endpoint. Keys: "flaky" is refused twice (HTTP 429), "busy"
// always; "broke" is a real key without credits (an error in a 200 reply). Without a key,
// a tool named "busy" is refused.
type fakeExa struct {
	mu   sync.Mutex
	seen []exaCall
}

func (f *fakeExa) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var call struct {
		Params map[string]any `json:"params"`
	}
	json.NewDecoder(r.Body).Decode(&call)
	key := r.Header.Get("x-api-key")
	f.mu.Lock()
	f.seen = append(f.seen, exaCall{r.URL.RequestURI(), key, call.Params})
	flakyTries := 0
	for _, c := range f.seen {
		if c.key == "flaky" {
			flakyTries++
		}
	}
	f.mu.Unlock()
	reply := func(result any) {
		data, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": 1, "result": result})
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprintf(w, "data: %s\n\n", data)
	}
	switch {
	case key == "flaky" && flakyTries < 3, key == "busy", key == "" && strings.Contains(r.URL.RawQuery, "busy"):
		w.WriteHeader(429)
	case key == "broke":
		reply(map[string]any{"isError": true, "content": []any{map[string]any{"type": "text",
			"text": "web_search_exa error (402): You have exceeded your credits limit.\nTimestamp: x"}}})
	default:
		reply(map[string]any{"content": []any{map[string]any{"type": "text", "text": "Title: hit\nURL: https://e.example"}}})
	}
}

func (f *fakeExa) keys() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	var out []string
	for _, c := range f.seen {
		out = append(out, c.key)
	}
	return out
}

func withFakeExa(t *testing.T) *fakeExa {
	f := &fakeExa{}
	s := httptest.NewServer(f)
	t.Cleanup(s.Close)
	oldURL, oldRetry := ExaURL, ExaRetry
	ExaURL, ExaRetry = s.URL+"/mcp", []time.Duration{0, 0, 0}
	t.Cleanup(func() { ExaURL, ExaRetry = oldURL, oldRetry })
	return f
}

func captureLog(t *testing.T) *bytes.Buffer {
	var buf bytes.Buffer
	ui.SetLog(&buf, nil)
	t.Cleanup(func() { ui.SetLog(io.Discard, nil) })
	return &buf
}

func exa(t *testing.T, tool, key string) (string, error) {
	return Exa(context.Background(), tool, map[string]any{"query": "q", "numResults": 3}, key, 5*time.Second)
}

func TestExaKeyGoesInAHeaderNotTheURL(t *testing.T) {
	f := withFakeExa(t)
	if text, err := exa(t, "web_search_exa", "secret-key"); err != nil || !strings.Contains(text, "Title: hit") {
		t.Fatalf("%q %v", text, err)
	}
	first := f.seen[0]
	if first.path != "/mcp?tools=web_search_exa" || first.key != "secret-key" ||
		!reflect.DeepEqual(first.params, map[string]any{"name": "web_search_exa", "arguments": map[string]any{"query": "q", "numResults": 3.0}}) {
		t.Errorf("call %+v", first)
	}
	exa(t, "web_search_exa", "")
	if f.seen[1].key != "" {
		t.Error("a key was sent without one")
	}
}

func TestRateLimitIsRetried(t *testing.T) {
	f := withFakeExa(t)
	if text, err := exa(t, "web_search_exa", "flaky"); err != nil || !strings.Contains(text, "Title: hit") {
		t.Fatalf("%q %v", text, err)
	}
	if keys := f.keys(); len(keys) != 3 {
		t.Errorf("%d tries", len(keys))
	}
}

func TestRateLimitHintOnlyWithoutAKey(t *testing.T) {
	withFakeExa(t)
	if _, err := exa(t, "busy", ""); err == nil || !strings.Contains(err.Error(), "HTTP 429") || !strings.Contains(err.Error(), "lobsta setup") {
		t.Errorf("no key: %v", err)
	}
	if _, err := exa(t, "web_search_exa", "busy"); err == nil || !strings.HasSuffix(err.Error(), "HTTP 429 (rate limit)") {
		t.Errorf("key: %v", err)
	}
}

func TestAKeyWithoutCreditsFallsBackToTheFreeTier(t *testing.T) {
	f := withFakeExa(t)
	log := captureLog(t)
	w := NewWeb("broke")
	for i := 0; i < 2; i++ {
		if out, err := w.search(map[string]any{"query": "q"}, nil); err != nil || !strings.Contains(out, "Title: hit") {
			t.Fatalf("%q %v", out, err)
		}
	}
	if keys := f.keys(); !reflect.DeepEqual(keys, []string{"broke", "", "broke", ""}) {
		t.Errorf("keys %q", keys)
	}
	lines := strings.Split(strings.TrimSpace(log.String()), "\n")
	if len(lines) != 1 || !strings.Contains(lines[0], "no credits left") || strings.Contains(lines[0], "broke") {
		t.Errorf("log %q: said once, without the key", lines)
	}
}

func TestDoctorTellsAKeyWithoutCreditsFromAWorkingOne(t *testing.T) {
	withFakeExa(t)
	if ok, detail, err := Check(config.Search{ExaAPIKey: "good-key"}); !ok || detail != "Exa (your key)" || err != nil {
		t.Errorf("good key: %v %q %v", ok, detail, err)
	}
	if ok, detail, err := Check(config.Search{ExaAPIKey: "broke"}); ok || !strings.Contains(detail, "no credits left") || err != nil {
		t.Errorf("broke key: %v %q %v", ok, detail, err)
	}
	if ok, _, err := Check(config.Search{}); !ok || err != nil {
		t.Errorf("free tier: %v %v", ok, err)
	}
}

// webWith is the web tools with a fake Exa function and page reader.
func webWith(exa func(tool string, args map[string]any) (string, error), page func(string) (string, error)) *Web {
	w := NewWeb("")
	w.exa = func(_ context.Context, tool string, args map[string]any, _ string) (string, error) {
		return exa(tool, args)
	}
	if page != nil {
		w.fetchPage = func(_ context.Context, u string) (string, error) { return page(u) }
	}
	return w
}

func TestFetchSharesTheResultBetweenPagesAndReadsOn(t *testing.T) {
	var asked []map[string]any
	body := map[string]string{"https://a/": strings.Repeat("a", 5000), "https://b/": "short"}
	w := webWith(func(_ string, args map[string]any) (string, error) { // Exa's format, and its note on a cut page
		asked = append(asked, args)
		var out []string
		for _, u := range args["urls"].([]string) {
			start, _ := args["offset"].(int)
			n := args["maxCharacters"].(int)
			part := body[u][min(start, len(body[u])):min(start+n, len(body[u]))]
			note := ""
			if end := start + len(part); end < len(body[u]) {
				note = fmt.Sprintf("\n\n[Showing characters %d to %d. Call web_fetch_exa with this URL and offset=%d to read more.]", start, end, end)
			}
			out = append(out, fmt.Sprintf("# %s\nURL: %s\n\n%s%s", u, u, part, note))
		}
		return strings.Join(out, "\n\n"), nil
	}, nil)
	two, _ := w.fetch(map[string]any{"urls": []any{"https://a/", "https://b/"}}, nil)
	share := MaxResult/2 - 300
	if !reflect.DeepEqual(asked[0], map[string]any{"urls": []string{"https://a/", "https://b/"}, "maxCharacters": share}) {
		t.Errorf("asked %v", asked[0])
	}
	if len(two) > MaxResult || !strings.Contains(two, "short") || strings.Contains(two, "web_fetch_exa") ||
		!strings.Contains(two, fmt.Sprintf("[Showing characters 0 to %d: fetch this URL with offset=%d to read more.]", share, share)) {
		t.Errorf("two pages: %q", two[len(two)-200:])
	}
	rest, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}, "offset": float64(share)}, nil)
	if asked[1]["offset"] != share || !strings.HasSuffix(rest, strings.Repeat("a", 5000-share)) {
		t.Errorf("read on: %v %q", asked[1], rest[len(rest)-50:])
	}
	if out, _ := w.fetch(map[string]any{"urls": []any{"https://b/"}}, nil); strings.Contains(out, "Showing") {
		t.Errorf("short page cut: %q", out)
	}
	if out, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}, "offset": "x"}, nil); !strings.HasPrefix(out, "Error") {
		t.Errorf("bad offset: %q", out)
	}
	if !strings.Contains(Clip(strings.Repeat("x", 7000), MaxResult, "print less"), "characters omitted; print less ...]") {
		t.Error("clip hint")
	}
}

func TestFetchReadsOnWhenItDownloadsAPageItself(t *testing.T) {
	share := MaxResult - 300
	w := webWith(func(string, map[string]any) (string, error) { return "", errors.New("Exa can't read it") },
		func(string) (string, error) { return strings.Repeat("x", share) + strings.Repeat("y", 100), nil })
	first, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}}, nil)
	if want := fmt.Sprintf("[Showing characters 0 to %d of %d: fetch this URL with offset=%d to read more.]", share, share+100, share); !strings.HasSuffix(first, want) {
		t.Errorf("first: %q", first[len(first)-150:])
	}
	if rest, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}, "offset": float64(share)}, nil); rest != "URL: https://a/\n\n"+strings.Repeat("y", 100) {
		t.Errorf("rest: %q", rest)
	}
	if past, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}, "offset": 1e6}, nil); !strings.Contains(past, "past the end of the page") {
		t.Errorf("past: %q", past)
	}
	if one, _ := w.fetch(map[string]any{"urls": "https://a/"}, nil); !strings.HasPrefix(one, "URL: https://a/") {
		t.Errorf("one URL as text: %q", one[:40])
	}
}

func TestRateLimitPausesSearchAndTellsTheModel(t *testing.T) {
	log := captureLog(t)
	var calls []string
	w := webWith(func(tool string, _ map[string]any) (string, error) {
		calls = append(calls, tool)
		return "", errors.New("Exa returned HTTP 429 (free tier's rate limit: add a free Exa key with  lobsta setup)")
	}, func(string) (string, error) { return "page text", nil })
	if out, _ := w.search(map[string]any{"query": "q"}, nil); out != Unavailable {
		t.Errorf("first: %q", out)
	}
	if !strings.Contains(log.String(), "rate limit") || strings.Contains(Unavailable, "lobsta setup") {
		t.Errorf("log %q: the hint is for the user, not the model", log.String())
	}
	if out, _ := w.search(map[string]any{"query": "q"}, nil); out != Unavailable {
		t.Errorf("second: %q", out)
	}
	if out, _ := w.fetch(map[string]any{"urls": []any{"https://a/"}}, nil); out != "URL: https://a/\n\npage text" {
		t.Errorf("fetch: %q", out)
	}
	if !reflect.DeepEqual(calls, []string{"web_search_exa"}) {
		t.Errorf("calls %q: paused, Exa isn't asked again", calls)
	}
	w.now = func() time.Time { return time.Now().Add(2 * searchPause) } // after the pause
	w.search(map[string]any{"query": "q"}, nil)
	if len(calls) != 2 {
		t.Errorf("calls %q", calls)
	}
	if !RateLimited(errors.New("You've hit Exa's free MCP rate limit. Create a free account")) || RateLimited(errors.New("Exa returned HTTP 500")) {
		t.Error("RateLimited")
	}
}

func TestResultsShareTheRoom(t *testing.T) {
	long := "Title: long\nURL: https://l\nPublished: N/A\nAuthor: N/A\nHighlights:\n" + strings.Repeat("l", 9000)
	short := "Title: short\nURL: https://s\nHighlights:\nbrief"
	out := results(long+"\n\n"+short, MaxResult)
	if len([]rune(out)) > MaxResult || !strings.Contains(out, "brief") || strings.Contains(out, "N/A") ||
		!strings.Contains(out, "[... fetch the URL to read more]") {
		t.Errorf("results %d: %q", len(out), out[:120])
	}
}

func TestFetchRefusesLocalAndPrivateAddresses(t *testing.T) {
	for _, u := range []string{"http://127.0.0.1:8080/v1/models", "http://localhost/", "http://192.168.1.1/admin",
		"http://10.0.0.5/", "http://169.254.169.254/latest/meta-data/", "http://[::1]:8080/",
		"http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "file:///etc/passwd"} {
		if _, err := DirectFetch(context.Background(), u); err == nil {
			t.Errorf("%s: fetched", u)
		}
	}
	if !IsPublic(netip.MustParseAddr("93.184.215.14")) || IsPublic(netip.MustParseAddr("100.64.1.1")) {
		t.Error("IsPublic")
	}
	// a public page redirecting to a local one: refused on the redirect, and by the dialer
	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.Write([]byte("secret")) }))
	defer local.Close()
	req, _ := http.NewRequest("GET", local.URL, nil)
	if err := pageClient.CheckRedirect(req, nil); err == nil {
		t.Error("redirect to a local address allowed")
	}
	if _, err := pageClient.Get(local.URL); err == nil || !strings.Contains(err.Error(), "local or private") {
		t.Errorf("dialer: %v", err)
	}
}

func TestHTMLToText(t *testing.T) {
	page := `<html><head><title>T</title><style>p{color:red}</style></head><body>
<nav><a href="/">Home</a></nav><script>var x = "<p>not text</p>";</script>
<h1>Hello &amp; welcome</h1><p>First <b>para</b>.</p><!-- a comment --><div>Second<br/>line</div>
<form><input value="x"></form><p>1 &lt; 2 · café</p><footer>foot</footer></body></html>`
	want := "Hello & welcome\nFirst para.\nSecond\nline\n\n1 < 2 · café" // what Python gives
	if got := HTMLToText(page); got != want {
		t.Errorf("got %q\nwant %q", got, want)
	}
	if got := decode([]byte("caf\xe9 \x80"), "ISO-8859-1"); got != "café €" {
		t.Errorf("latin-1: %q", got)
	}
}

func TestToolSetIsMinimalAndNonOverlapping(t *testing.T) {
	cfg := func(sandbox bool, search string) *config.Config {
		return &config.Config{Sandbox: config.Sandbox{Enabled: sandbox}, Search: config.Search{Provider: search}}
	}
	box := NewSandbox(config.DefaultSandbox())
	for _, c := range []struct {
		cfg  *config.Config
		box  *Sandbox
		want []string
	}{
		{cfg(true, "exa"), box, []string{"web_search", "fetch", "python", "send_file"}},
		{cfg(true, "exa"), nil, []string{"web_search", "fetch", "calc"}},
		{cfg(false, "exa"), box, []string{"web_search", "fetch", "calc"}},
		{cfg(false, "none"), nil, []string{"calc"}},
	} {
		if got := Build(c.cfg, c.box).Names(); !reflect.DeepEqual(got, c.want) {
			t.Errorf("got %v, want %v", got, c.want)
		}
	}
	for _, tool := range Build(cfg(true, "exa"), box) { // every schema is valid JSON
		if !json.Valid([]byte(tool.Parameters)) {
			t.Errorf("%s: invalid schema", tool.Name)
		}
	}
}

func TestCallExplainsMistakesToTheModel(t *testing.T) {
	set := Set{Calc()}
	if got := Call(set, "nope", "{}", nil); got != "Error: unknown tool 'nope'. Available: calc" {
		t.Errorf("unknown: %q", got)
	}
	if got := Call(set, "calc", "[1]", nil); !strings.HasPrefix(got, "Error: invalid arguments for calc") {
		t.Errorf("not an object: %q", got)
	}
	panicky := Tool{Name: "p", Run: func(map[string]any, *Turn) (string, error) { panic("boom") }}
	if got := Call(Set{panicky}, "p", "", nil); got != "Error: boom" {
		t.Errorf("panic: %q", got)
	}
}
