// Package llm is a minimal client for OpenAI-compatible /chat/completions (llama.cpp, Ollama,
// LM Studio, vLLM, SGLang, OpenRouter, OpenAI, ...). Replies are streamed when asked for; a
// request ends at once when its context is cancelled (/stop).
package llm

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sort"
	"strings"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/version"
)

// ErrCancelled: the request was stopped (/stop, or a conversation change).
var ErrCancelled = errors.New("cancelled")

// Error is a failed request. Unreachable: the server did not answer (not running, wrong
// address, network, or silent for longer than the model's timeout).
type Error struct {
	Msg         string
	Unreachable bool
}

func (e *Error) Error() string { return e.Msg }

// IsUnreachable tells whether err is an Error with Unreachable set.
func IsUnreachable(err error) bool {
	var e *Error
	return errors.As(err, &e) && e.Unreachable
}

// Usage is how much the model read for a request, as the server reports it: Prompt tokens,
// of which Cached were reused from the server's cache.
type Usage struct{ Prompt, Cached int }

// Reply is the model's answer to one request.
type Reply struct {
	Message Message
	Usage   Usage
}

var client = &http.Client{Transport: http.DefaultTransport.(*http.Transport).Clone()}

var errIdle = errors.New("no answer within the timeout")

// Chat sends messages (and tool schemas) to the model. With onDelta the reply is streamed and
// onDelta is told the text and the thinking so far as they arrive ("text" / "thinking").
// Thinking and sampling are left to the server; model.Extra adds request fields where that's
// not possible.
func Chat(ctx context.Context, model *config.Model, messages []Message, tools []ToolSchema,
	onDelta func(kind, text string)) (Reply, error) {
	body := map[string]any{"model": model.Model, "messages": messages}
	for k, v := range model.Extra {
		body[k] = v
	}
	if len(tools) > 0 {
		body["tools"] = tools
	}
	var s *stream
	var onLine func([]byte) error
	if onDelta != nil {
		s = &stream{onDelta: onDelta, calls: map[int]*ToolCall{}}
		onLine = s.line
		body["stream"] = true
	}
	headers := map[string]string{}
	if model.APIKey != "" {
		headers["Authorization"] = "Bearer " + model.APIKey
	}
	timeout := time.Duration(model.Timeout) * time.Second
	data, err := post(ctx, model.BaseURL+"/chat/completions", body, headers, timeout, onLine)
	if err != nil {
		return Reply{}, err
	}
	if data == nil {
		return s.reply(), nil
	}
	var reply struct {
		Choices []struct {
			Message *Message `json:"message"`
		} `json:"choices"`
	}
	if err := json.Unmarshal(data, &reply); err != nil || len(reply.Choices) == 0 || reply.Choices[0].Message == nil {
		return Reply{}, &Error{Msg: "unexpected response: " + runes.Head(string(data), 300)}
	}
	usage, _ := usageOf(data)
	return Reply{Message: *reply.Choices[0].Message, Usage: usage}, nil
}

// post sends body as JSON. It returns the reply's body; or, for a server-sent event stream when
// onLine is given, passes each line to onLine and returns nil. timeout is how long the server
// may stay silent (before its first byte, or between two pieces of a stream).
func post(ctx context.Context, address string, body any, headers map[string]string, timeout time.Duration,
	onLine func([]byte) error) ([]byte, error) {
	host := address
	if u, err := url.Parse(address); err == nil {
		host = u.Host
	}
	payload, err := Marshal(body)
	if err != nil {
		return nil, err
	}
	reqCtx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	idle := time.AfterFunc(timeout, func() { cancel(errIdle) })
	defer idle.Stop()

	failed := func(err error) error {
		if ctx.Err() != nil {
			return ErrCancelled
		}
		if errors.Is(context.Cause(reqCtx), errIdle) {
			return &Error{Msg: fmt.Sprintf("cannot reach %s: no answer for %s", host, timeout), Unreachable: true}
		}
		var uerr *url.Error
		if errors.As(err, &uerr) {
			err = uerr.Err
		}
		return &Error{Msg: fmt.Sprintf("cannot reach %s: %v", host, err), Unreachable: true}
	}

	req, err := http.NewRequestWithContext(reqCtx, http.MethodPost, address, bytes.NewReader(payload))
	if err != nil {
		return nil, &Error{Msg: fmt.Sprintf("bad server address %q: %v", address, err)}
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", version.UserAgent())
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, failed(err)
	}
	defer resp.Body.Close()
	idle.Reset(timeout)
	r := bufio.NewReader(&resetReader{resp.Body, idle, timeout})

	if onLine != nil && resp.StatusCode < 400 && strings.Contains(resp.Header.Get("Content-Type"), "event-stream") {
		for {
			line, err := r.ReadBytes('\n')
			if len(line) > 0 {
				if lineErr := onLine(line); lineErr != nil {
					return nil, lineErr
				}
			}
			if errors.Is(err, io.EOF) {
				break
			}
			if err != nil {
				return nil, failed(err)
			}
		}
		if ctx.Err() != nil { // a closed stream just ends: it must not pass for a finished reply
			return nil, ErrCancelled
		}
		return nil, nil
	}
	data, err := io.ReadAll(r)
	if err != nil {
		return nil, failed(err)
	}
	if ctx.Err() != nil {
		return nil, ErrCancelled
	}
	if resp.StatusCode >= 400 {
		return nil, &Error{Msg: fmt.Sprintf("HTTP %d from %s: %s", resp.StatusCode, host,
			runes.Head(strings.ToValidUTF8(string(data), "�"), 400))}
	}
	if !json.Valid(data) {
		return nil, &Error{Msg: fmt.Sprintf("invalid JSON from %s: %q", host, runes.Head(string(data), 200))}
	}
	return data, nil
}

// resetReader restarts the idle timer whenever data arrives.
type resetReader struct {
	r       io.Reader
	idle    *time.Timer
	timeout time.Duration
}

func (rr *resetReader) Read(p []byte) (int, error) {
	n, err := rr.r.Read(p)
	if n > 0 {
		rr.idle.Reset(rr.timeout)
	}
	return n, err
}

// stream rebuilds the assistant message from streamed chunks.
type stream struct {
	onDelta            func(kind, text string)
	content, reasoning strings.Builder
	calls              map[int]*ToolCall
	usage              Usage
}

type chunk struct {
	Error   json.RawMessage `json:"error"`
	Choices []struct {
		Delta struct {
			Content          string `json:"content"`
			ReasoningContent string `json:"reasoning_content"`
			Reasoning        string `json:"reasoning"`
			ToolCalls        []struct {
				Index    *int   `json:"index"`
				ID       string `json:"id"`
				Function struct {
					Name      string    `json:"name"`
					Arguments Arguments `json:"arguments"`
				} `json:"function"`
			} `json:"tool_calls"`
		} `json:"delta"`
	} `json:"choices"`
}

func (s *stream) line(raw []byte) error {
	text := strings.TrimSpace(string(raw))
	if !strings.HasPrefix(text, "data:") {
		return nil
	}
	payload := strings.TrimSpace(text[5:])
	if payload == "[DONE]" {
		return nil
	}
	var c chunk
	if json.Unmarshal([]byte(payload), &c) != nil {
		return nil
	}
	if e := string(bytes.TrimSpace(c.Error)); e != "" && e != "null" && e != "{}" && e != `""` && e != "false" {
		return &Error{Msg: "server error: " + runes.Head(e, 400)}
	}
	if u, ok := usageOf([]byte(payload)); ok {
		s.usage = u
	}
	if len(c.Choices) == 0 {
		return nil
	}
	delta := c.Choices[0].Delta
	r := delta.ReasoningContent
	if r == "" {
		r = delta.Reasoning
	}
	if r != "" {
		s.reasoning.WriteString(r)
		s.onDelta("thinking", s.reasoning.String())
	}
	if delta.Content != "" {
		s.content.WriteString(delta.Content)
		s.onDelta("text", s.content.String())
	}
	for _, call := range delta.ToolCalls {
		index := len(s.calls)
		if call.Index != nil {
			index = *call.Index
		}
		slot := s.calls[index]
		if slot == nil {
			slot = &ToolCall{Type: "function"}
			s.calls[index] = slot
		}
		if slot.ID == "" {
			slot.ID = call.ID
		}
		if slot.Function.Name == "" {
			slot.Function.Name = call.Function.Name
		}
		slot.Function.Arguments += call.Function.Arguments
	}
	return nil
}

func (s *stream) reply() Reply {
	m := Message{Role: "assistant", Content: Text(s.content.String()), ReasoningContent: s.reasoning.String()}
	indexes := make([]int, 0, len(s.calls))
	for i := range s.calls {
		indexes = append(indexes, i)
	}
	sort.Ints(indexes)
	for _, i := range indexes {
		m.ToolCalls = append(m.ToolCalls, *s.calls[i])
	}
	return Reply{Message: m, Usage: s.usage}
}

// usageOf reads how much the model read, if the server says: llama.cpp's timings, or the
// standard usage (sent by vLLM and others; by OpenAI only when asked).
func usageOf(data []byte) (Usage, bool) {
	var d struct {
		Timings *struct {
			CacheN  *int `json:"cache_n"`
			PromptN *int `json:"prompt_n"`
		} `json:"timings"`
		Usage *struct {
			PromptTokens        int `json:"prompt_tokens"`
			PromptTokensDetails *struct {
				CachedTokens int `json:"cached_tokens"`
			} `json:"prompt_tokens_details"`
		} `json:"usage"`
	}
	if json.Unmarshal(data, &d) != nil {
		return Usage{}, false
	}
	if t := d.Timings; t != nil && t.CacheN != nil && t.PromptN != nil {
		return Usage{Prompt: *t.CacheN + *t.PromptN, Cached: *t.CacheN}, true
	}
	if u := d.Usage; u != nil && u.PromptTokens > 0 {
		cached := 0
		if u.PromptTokensDetails != nil {
			cached = u.PromptTokensDetails.CachedTokens
		}
		return Usage{Prompt: u.PromptTokens, Cached: cached}, true
	}
	return Usage{}, false
}

// Probe asks a server for its models (GET /models). State: "ok" with the model ids, "key" if
// the server wants an API key, "" if it can't be reached.
func Probe(baseURL, apiKey string, timeout time.Duration) (state string, ids []string) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(baseURL, "/")+"/models", nil)
	if err != nil {
		return "", nil
	}
	req.Header.Set("User-Agent", version.UserAgent())
	if apiKey != "" {
		req.Header.Set("Authorization", "Bearer "+apiKey)
	}
	resp, err := client.Do(req)
	if err != nil {
		return "", nil
	}
	defer resp.Body.Close()
	if resp.StatusCode == 401 || resp.StatusCode == 403 {
		return "key", nil
	}
	if resp.StatusCode >= 400 {
		return "", nil
	}
	var list struct {
		Data []struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if json.NewDecoder(resp.Body).Decode(&list) != nil {
		return "", nil
	}
	ids = []string{}
	for _, m := range list.Data {
		if m.ID != "" {
			ids = append(ids, m.ID)
		}
	}
	return "ok", ids
}
