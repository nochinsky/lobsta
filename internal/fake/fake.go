// Package fake has network-free stand-ins for tests: an OpenAI-compatible model server and a
// Telegram Bot API server.
package fake

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

// Request is a request a fake server received.
type Request struct {
	Path string
	Body map[string]any
	Auth string
}

// Model is a model server that first asks for calc("6*7"), then answers with the tool's
// result: "The answer is 42." It streams when asked, in pieces, as servers do.
type Model struct {
	Server *httptest.Server

	mu       sync.Mutex
	requests []Request
}

// NewModel starts a fake model server; it stops when the test ends.
func NewModel(t testing.TB) *Model {
	m := &Model{}
	m.Server = httptest.NewServer(http.HandlerFunc(m.serve))
	t.Cleanup(m.Server.Close)
	return m
}

// URL is the server's base URL (…/v1).
func (m *Model) URL() string { return m.Server.URL + "/v1" }

// Requests are the chat requests received so far.
func (m *Model) Requests() []Request {
	m.mu.Lock()
	defer m.mu.Unlock()
	return append([]Request(nil), m.requests...)
}

func (m *Model) serve(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodGet { // GET /v1/models
		fmt.Fprint(w, `{"data": [{"id": "fake-1"}]}`)
		return
	}
	var body map[string]any
	json.NewDecoder(r.Body).Decode(&body)
	m.mu.Lock()
	m.requests = append(m.requests, Request{Path: r.URL.Path, Body: body, Auth: r.Header.Get("Authorization")})
	m.mu.Unlock()
	var toolResults []string
	for _, msg := range body["messages"].([]any) {
		if mm := msg.(map[string]any); mm["role"] == "tool" {
			toolResults = append(toolResults, mm["content"].(string))
		}
	}
	msg := map[string]any{"role": "assistant", "content": nil, "tool_calls": []any{map[string]any{
		"id": "c1", "type": "function", "function": map[string]any{"name": "calc", "arguments": map[string]any{"expression": "6*7"}}}}}
	if len(toolResults) > 0 {
		msg = map[string]any{"role": "assistant", "content": "The answer is " + toolResults[len(toolResults)-1] + "."}
	}
	if body["stream"] == true {
		stream(w, msg)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]any{"choices": []any{map[string]any{"message": msg}}})
}

// stream sends a reply as server-sent events, in pieces.
func stream(w http.ResponseWriter, msg map[string]any) {
	deltas := []map[string]any{{"reasoning_content": "Let me think."}}
	if content, _ := msg["content"].(string); content != "" {
		half := len(content) / 2
		deltas = append(deltas, map[string]any{"content": content[:half]}, map[string]any{"content": content[half:]})
	}
	if calls, ok := msg["tool_calls"].([]any); ok {
		for _, c := range calls {
			call := c.(map[string]any)
			fn := call["function"].(map[string]any)
			args, _ := json.Marshal(fn["arguments"])
			deltas = append(deltas,
				map[string]any{"tool_calls": []any{map[string]any{"index": 0, "id": call["id"], "type": "function",
					"function": map[string]any{"name": fn["name"], "arguments": string(args[:5])}}}},
				map[string]any{"tool_calls": []any{map[string]any{"index": 0, "function": map[string]any{"arguments": string(args[5:])}}}})
		}
	}
	w.Header().Set("Content-Type", "text/event-stream")
	for _, d := range deltas {
		data, _ := json.Marshal(map[string]any{"choices": []any{map[string]any{"delta": d}}})
		fmt.Fprintf(w, "data: %s\n\n", data)
	}
	io.WriteString(w, `data: {"choices": [], "usage": {"total_tokens": 9}, "timings": {"cache_n": 30, "prompt_n": 10}}`+"\n\ndata: [DONE]\n\n")
}

// Telegram is a Bot API server. Every call is recorded; sendRichMessageDraft can be refused.
type Telegram struct {
	Server *httptest.Server
	Token  string

	mu      sync.Mutex
	calls   []Call
	refuse  map[string]string // method → error description
	nextID  int
	updates [][]any // batches for getUpdates calls that wait (timeout > 0)
}

// Call is a Bot API call the fake received.
type Call struct {
	Method string
	Params map[string]any
}

// NewTelegram starts a fake Bot API server; it stops when the test ends.
func NewTelegram(t testing.TB) *Telegram {
	tg := &Telegram{Token: "123:secret", refuse: map[string]string{}}
	tg.Server = httptest.NewServer(http.HandlerFunc(tg.serve))
	t.Cleanup(tg.Server.Close)
	return tg
}

// Refuse makes method fail with a Telegram error.
func (tg *Telegram) Refuse(method, description string) {
	tg.mu.Lock()
	defer tg.mu.Unlock()
	tg.refuse[method] = description
}

// QueueUpdates adds a batch of updates, for the next getUpdates call that waits for some.
func (tg *Telegram) QueueUpdates(batch ...any) {
	tg.mu.Lock()
	defer tg.mu.Unlock()
	tg.updates = append(tg.updates, batch)
}

// Calls are the calls received so far.
func (tg *Telegram) Calls() []Call {
	tg.mu.Lock()
	defer tg.mu.Unlock()
	return append([]Call(nil), tg.calls...)
}

// Methods are the names of the calls received so far.
func (tg *Telegram) Methods() []string {
	var out []string
	for _, c := range tg.Calls() {
		out = append(out, c.Method)
	}
	return out
}

// Texts are the texts (and rich messages' Markdown) sent so far, in order.
func (tg *Telegram) Texts() []string {
	var out []string
	for _, c := range tg.Calls() {
		switch c.Method {
		case "sendMessage":
			out = append(out, fmt.Sprint(c.Params["text"]))
		case "sendRichMessage":
			out = append(out, fmt.Sprint(c.Params["rich_message"].(map[string]any)["markdown"]))
		case "sendPhoto", "sendDocument":
			out = append(out, "[file]")
		}
	}
	return out
}

func (tg *Telegram) serve(w http.ResponseWriter, r *http.Request) {
	if strings.HasPrefix(r.URL.Path, "/file/") {
		io.WriteString(w, "\xff\xd8fake-jpeg")
		return
	}
	method := r.URL.Path[strings.LastIndex(r.URL.Path, "/")+1:]
	params := map[string]any{}
	if strings.HasPrefix(r.Header.Get("Content-Type"), "multipart/") {
		r.ParseMultipartForm(1 << 20)
		for k, v := range r.MultipartForm.Value {
			params[k] = v[0]
		}
	} else {
		json.NewDecoder(r.Body).Decode(&params)
	}
	tg.mu.Lock()
	tg.calls = append(tg.calls, Call{method, params})
	refused, isRefused := tg.refuse[method]
	tg.nextID++
	id := tg.nextID
	var batch []any
	if timeout, _ := params["timeout"].(float64); method == "getUpdates" && timeout > 0 && len(tg.updates) > 0 {
		batch, tg.updates = tg.updates[0], tg.updates[1:]
	}
	tg.mu.Unlock()
	if isRefused {
		w.WriteHeader(http.StatusBadRequest)
		json.NewEncoder(w).Encode(map[string]any{"ok": false, "description": refused})
		return
	}
	var result any = map[string]any{"message_id": id, "username": "testbot"}
	switch method {
	case "getFile":
		result = map[string]any{"file_id": params["file_id"], "file_path": "photos/a.jpg", "file_size": 10}
	case "getUpdates":
		result = append([]any{}, batch...)
	}
	json.NewEncoder(w).Encode(map[string]any{"ok": true, "result": result})
}
