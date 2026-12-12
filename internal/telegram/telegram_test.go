package telegram

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestToHTML(t *testing.T) {
	for _, c := range []struct{ in, want string }{
		{"a < b & `x<y>`", "a &lt; b &amp; <code>x&lt;y&gt;</code>"},
		{"```py\nif a<b: **x**\n```", "<pre>if a&lt;b: **x**</pre>"},
		{"**bold** and *it*", "<b>bold</b> and <i>it</i>"},
		{"[src](https://e.com/a?b=1&c=2)", `<a href="https://e.com/a?b=1&amp;c=2">src</a>`},
		{"## Title", "<b>Title</b>"},
		{"> one\n> two", "<blockquote>one\ntwo</blockquote>"},
		{"* item one\n* item two", "* item one\n* item two"},
		{"2*3*4 and a*b", "2*3*4 and a*b"},
		{"*καλημέρα* κόσμε", "<i>καλημέρα</i> κόσμε"},
		{"x *a*b *c*", "x *a*b <i>c</i>"},
	} {
		if got := ToHTML(c.in); got != c.want {
			t.Errorf("ToHTML(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}

func TestSplitMessage(t *testing.T) {
	para := strings.Repeat("x", 1500)
	parts := SplitMessage(strings.Join([]string{para, para, para, para}, "\n\n"), 3800)
	if len(parts) < 2 {
		t.Fatalf("got %d parts", len(parts))
	}
	total := 0
	for _, p := range parts {
		if len([]rune(p)) > 3800 {
			t.Errorf("part of %d characters", len(p))
		}
		total += len(strings.ReplaceAll(p, "\n", ""))
	}
	if total != 6000 {
		t.Errorf("lost text: %d characters", total)
	}
	greek := strings.Repeat("αβγ ", 2000) // 8,000 characters, 14,000 bytes
	for _, p := range SplitMessage(greek, 3800) {
		if n := len([]rune(p)); n > 3800 || !strings.HasPrefix(p, "αβγ") && !strings.HasPrefix(p, "βγ") && !strings.HasPrefix(p, "γ") && !strings.HasPrefix(p, " ") {
			t.Errorf("bad part: %d characters, starts %q", n, p[:6])
		}
	}
}

// flaky is a Bot API server that fails the first calls as told, then accepts.
type flaky struct {
	mu       sync.Mutex
	failures []func(w http.ResponseWriter)
	calls    []string // method and parse mode
}

func (f *flaky) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var params map[string]any
	json.NewDecoder(r.Body).Decode(&params)
	f.mu.Lock()
	mode, _ := params["parse_mode"].(string)
	f.calls = append(f.calls, r.URL.Path[strings.LastIndex(r.URL.Path, "/")+1:]+" "+mode)
	var fail func(w http.ResponseWriter)
	if len(f.failures) > 0 {
		fail, f.failures = f.failures[0], f.failures[1:]
	}
	f.mu.Unlock()
	if fail != nil {
		fail(w)
		return
	}
	w.Write([]byte(`{"ok": true, "result": {"message_id": 1}}`))
}

func (f *flaky) seen() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.calls...)
}

func refused(w http.ResponseWriter) {
	w.WriteHeader(400)
	w.Write([]byte(`{"ok": false, "description": "Bad Request: can't parse"}`))
}

func flood(w http.ResponseWriter) {
	w.WriteHeader(429)
	w.Write([]byte(`{"ok": false, "description": "Too Many Requests", "parameters": {"retry_after": 0}}`))
}

func down(w http.ResponseWriter) { // a connection that breaks
	conn, _, _ := w.(http.Hijacker).Hijack()
	conn.Close()
}

func client(t *testing.T, f *flaky) *Client {
	s := httptest.NewServer(f)
	t.Cleanup(s.Close)
	c := NewAt(s.URL, "t")
	c.Retry = []time.Duration{0, 0, 0, 0}
	return c
}

func TestAnswersRideOutNetworkBlips(t *testing.T) {
	f := &flaky{failures: []func(http.ResponseWriter){down, func(w http.ResponseWriter) { w.WriteHeader(502) }}}
	if err := client(t, f).SendRich(1, "**hi**"); err != nil {
		t.Fatal(err)
	}
	if want := []string{"sendRichMessage ", "sendRichMessage ", "sendRichMessage "}; !reflect.DeepEqual(f.seen(), want) {
		t.Errorf("calls %q: retried, never downgraded", f.seen())
	}
}

func TestFloodLimitIsWaitedOut(t *testing.T) {
	f := &flaky{failures: []func(http.ResponseWriter){flood}}
	if err := client(t, f).Send(1, "hi"); err != nil {
		t.Fatal(err)
	}
	if len(f.seen()) != 2 {
		t.Errorf("calls %q", f.seen())
	}
}

func TestRefusedMessageFallsBackAtOnce(t *testing.T) {
	f := &flaky{failures: []func(http.ResponseWriter){refused, refused}}
	if err := client(t, f).SendRich(1, "**hi**"); err != nil {
		t.Fatal(err)
	}
	if want := []string{"sendRichMessage ", "sendMessage HTML", "sendMessage "}; !reflect.DeepEqual(f.seen(), want) {
		t.Errorf("calls %q", f.seen())
	}
}

func TestLongOutageIsReturned(t *testing.T) {
	f := &flaky{failures: []func(http.ResponseWriter){down, down, down, down, down}}
	err := client(t, f).Send(1, "hi")
	if !IsNetwork(err) {
		t.Fatalf("got %v", err)
	}
	if len(f.seen()) != 5 {
		t.Errorf("%d calls", len(f.seen()))
	}
}

func TestErrorsDoNotShowTheToken(t *testing.T) {
	c := NewAt("http://127.0.0.1:1", "123:secret")
	_, err := c.Call("getMe", nil)
	if err == nil || strings.Contains(err.Error(), "secret") {
		t.Errorf("error %v", err)
	}
}
