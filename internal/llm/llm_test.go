package llm

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
)

func TestUsageFromLlamaCppTimingsOrStandardUsage(t *testing.T) {
	for in, want := range map[string]Usage{
		`{"timings": {"cache_n": 90, "prompt_n": 10}}`:                                     {100, 90},
		`{"usage": {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 20}}}`: {50, 20},
		`{"usage": {"prompt_tokens": 50}}`:                                                 {50, 0},
	} {
		if got, ok := usageOf([]byte(in)); !ok || got != want {
			t.Errorf("%s: %v", in, got)
		}
	}
	if _, ok := usageOf([]byte(`{"usage": {"total_tokens": 9}}`)); ok {
		t.Error("no prompt tokens, no usage")
	}
}

func TestStreamAccumulatesAndReportsErrors(t *testing.T) {
	var seen []string
	s := &stream{onDelta: func(kind, text string) { seen = append(seen, kind+":"+text) }, calls: map[int]*ToolCall{}}
	for _, line := range []string{": keep-alive\n", "data: not json\n",
		`data: {"choices": [{"delta": {"reasoning": "hm"}}]}` + "\n",
		`data: {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "f", "arguments": {"x": 1}}}]}}]}` + "\n",
		`data: {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "g", "arguments": "{}"}}]}}]}` + "\n",
		"data: [DONE]\n"} {
		if err := s.line([]byte(line)); err != nil {
			t.Fatal(err)
		}
	}
	m := s.reply().Message
	if len(m.ToolCalls) != 2 || m.ToolCalls[0].ID != "a" || m.ToolCalls[1].ID != "b" {
		t.Errorf("calls %+v", m.ToolCalls)
	}
	if m.ToolCalls[1].Function.Arguments != `{"x": 1}` {
		t.Errorf("object arguments: %q", m.ToolCalls[1].Function.Arguments)
	}
	if m.Content.String() != "" || m.ReasoningContent != "hm" || len(seen) != 1 || seen[0] != "thinking:hm" {
		t.Errorf("%+v %q", m, seen)
	}
	if err := s.line([]byte(`data: {"error": {"message": "context full"}}` + "\n")); err == nil {
		t.Error("server error not reported")
	}
}

func TestMessagesKeepTheirFormat(t *testing.T) {
	in := `{"role":"user","content":[{"type":"text","text":"a < b"},{"type":"image_file","path":"workspace/p.jpg"}]}`
	var m Message
	if err := json.Unmarshal([]byte(in), &m); err != nil {
		t.Fatal(err)
	}
	if out, _ := Marshal(m); string(out) != in {
		t.Errorf("got %s", out)
	}
	var null Message
	json.Unmarshal([]byte(`{"role":"assistant","content":null,"tool_calls":[{"id":"c","type":"function","function":{"name":"calc","arguments":{"expression":"6*7"}}}]}`), &null)
	if null.Content.IsList() || null.Content.Text != "" || null.ToolCalls[0].Function.Arguments != `{"expression":"6*7"}` {
		t.Errorf("%+v", null)
	}
}

func model(url string) *config.Model {
	return &config.Model{Name: "m", BaseURL: url + "/v1", Model: "m", Timeout: 60}
}

func TestCancelInterruptsARequestWaitingForItsReply(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body) // then the server notices when the client hangs up
		select {                    // an unstreamed reply, as a summary is: nothing arrives until it's done
		case <-time.After(3 * time.Second):
		case <-r.Context().Done():
		}
	}))
	defer server.Close()
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(300*time.Millisecond, cancel)
	start := time.Now()
	_, err := Chat(ctx, model(server.URL), []Message{{Role: "user", Content: Text("x")}}, nil, nil)
	if !errors.Is(err, ErrCancelled) || time.Since(start) > 1500*time.Millisecond {
		t.Errorf("%v after %s", err, time.Since(start))
	}
}

func TestCancelStopsAStreamedReply(t *testing.T) {
	// A stream closed by a cancel just ends; that must not pass for a finished (empty) reply.
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		for i := 0; i < 50 && r.Context().Err() == nil; i++ {
			fmt.Fprintf(w, `data: {"choices": [{"delta": {"reasoning_content": "t%d "}}]}`+"\n\n", i)
			w.(http.Flusher).Flush()
			time.Sleep(100 * time.Millisecond)
		}
	}))
	defer server.Close()
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(300*time.Millisecond, cancel)
	start := time.Now()
	_, err := Chat(ctx, model(server.URL), []Message{{Role: "user", Content: Text("x")}}, nil, func(string, string) {})
	if !errors.Is(err, ErrCancelled) || time.Since(start) > 1500*time.Millisecond {
		t.Errorf("%v after %s", err, time.Since(start))
	}
}

func TestASilentServerTimesOutButAThinkingOneDoesNot(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.Copy(io.Discard, r.Body)
		if r.URL.Query().Has("silent") {
			select {
			case <-time.After(3 * time.Second):
			case <-r.Context().Done():
			}
			return
		}
		for i := 0; i < 15; i++ { // 1.5 s in all, longer than the timeout, but never silent for long
			fmt.Fprint(w, `data: {"choices": [{"delta": {"reasoning_content": "."}}]}`+"\n\n")
			w.(http.Flusher).Flush()
			time.Sleep(100 * time.Millisecond)
		}
		fmt.Fprint(w, `data: {"choices": [{"delta": {"content": "done"}}]}`+"\n\n")
	}))
	defer server.Close()
	headers := map[string]string{}
	if _, err := post(context.Background(), server.URL+"?silent", map[string]any{}, headers, time.Second, func([]byte) error { return nil }); !IsUnreachable(err) {
		t.Errorf("silent: %v", err)
	}
	m := model(server.URL)
	m.Timeout = 1
	reply, err := Chat(context.Background(), m, []Message{{Role: "user", Content: Text("x")}}, nil, func(string, string) {})
	if err != nil || reply.Message.Content.String() != "done" {
		t.Errorf("thinking: %q %v", reply.Message.Content.String(), err)
	}
}

func TestServerErrorsAreExplained(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, `{"error": "the request exceeds the available context size"}`, 400)
	}))
	defer server.Close()
	_, err := Chat(context.Background(), model(server.URL), nil, nil, nil)
	if err == nil || IsUnreachable(err) || err.Error() != `HTTP 400 from `+server.Listener.Addr().String()+`: {"error": "the request exceeds the available context size"}`+"\n" {
		t.Errorf("%v", err)
	}
	server.Close()
	if _, err := Chat(context.Background(), model(server.URL), nil, nil, nil); !IsUnreachable(err) {
		t.Errorf("down: %v", err)
	}
}
