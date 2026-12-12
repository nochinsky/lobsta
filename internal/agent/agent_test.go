package agent

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/fake"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/tools"
)

func newConv(t *testing.T) *store.Conversation {
	chat, err := store.OpenChat(t.TempDir(), 1)
	if err != nil {
		t.Fatal(err)
	}
	conv, err := chat.Conversation()
	if err != nil {
		t.Fatal(err)
	}
	return conv
}

func add(t *testing.T, conv *store.Conversation, msgs ...llm.Message) {
	for _, m := range msgs {
		if err := conv.Append(m); err != nil {
			t.Fatal(err)
		}
	}
}

func user(text string) llm.Message { return llm.Message{Role: "user", Content: llm.Text(text)} }
func assistant(text string) llm.Message {
	return llm.Message{Role: "assistant", Content: llm.Text(text)}
}
func callTo(id, name string) llm.Message {
	return llm.Message{Role: "assistant", ToolCalls: []llm.ToolCall{{ID: id, Type: "function",
		Function: llm.FunctionCall{Name: name, Arguments: "{}"}}}}
}
func result(id, text string) llm.Message {
	return llm.Message{Role: "tool", ToolCallID: id, Content: llm.Text(text)}
}

func testModel(url string, context int) *config.Model {
	return &config.Model{Name: "m", BaseURL: url, Model: "m", Context: context, Timeout: 60}
}

func testConfig(t *testing.T, m *config.Model) *config.Config {
	return &config.Config{Home: t.TempDir(), TelegramToken: "t", Models: []*config.Model{m},
		Sandbox: config.Sandbox{Enabled: false}, Search: config.Search{Provider: "none"}, MaxSteps: 20}
}

func sentLength(msgs []llm.Message) int {
	n := 0
	for _, m := range msgs {
		data, _ := llm.Marshal(m)
		n += len(data)
	}
	return n
}

func TestWindow(t *testing.T) {
	conv := newConv(t)
	for i := 0; i < 30; i++ {
		call := callTo(fmt.Sprintf("c%d", i), "calc")
		call.ReasoningContent = "thinking"
		add(t, conv, user(fmt.Sprintf("q%d ", i)+strings.Repeat("x", 3000)), call,
			result(fmt.Sprintf("c%d", i), strings.Repeat("y", 5000)), assistant(fmt.Sprintf("a%d", i)))
	}
	w, err := Window(conv, testModel("", 20000))
	if err != nil {
		t.Fatal(err)
	}
	if w[0].Role != "user" || w[len(w)-1].Content.Text != "a29" || float64(sentLength(w)) > 20000*0.6*3+9000 {
		t.Errorf("window of %d messages, %d characters", len(w), sentLength(w))
	}
	for _, m := range w[:len(w)-4] {
		if m.Role == "tool" && runes.Len(m.Content.Text) >= 2100 || m.ReasoningContent != "" {
			t.Errorf("an earlier turn sent whole: %+v", m.Role)
		}
	}
	if w[len(w)-3].ReasoningContent == "" {
		t.Error("the current turn's reasoning is dropped")
	}
}

func TestWindowKeepsHistoryWhenAPhotoIsSent(t *testing.T) {
	conv := newConv(t)
	for i := 0; i < 10; i++ {
		add(t, conv, user(fmt.Sprintf("q%d", i)), assistant(fmt.Sprintf("a%d", i)))
	}
	os.MkdirAll(conv.Workspace(), 0o755)
	os.WriteFile(filepath.Join(conv.Workspace(), "photo.jpg"), []byte(strings.Repeat("\xff", 400_000)), 0o600) // base64: ~530,000 characters
	add(t, conv, llm.Message{Role: "user", Content: llm.Parts(llm.Part{Type: "text", Text: "what is this?"},
		llm.Part{Type: "image_file", Path: "workspace/photo.jpg"})})
	m := testModel("", 32768)
	m.Vision = true
	w, err := Window(conv, m)
	if err != nil {
		t.Fatal(err)
	}
	if len(w) != 21 {
		t.Errorf("%d messages: earlier turns must survive", len(w))
	}
	if url := w[20].Content.Parts[1].ImageURL.URL; !strings.HasPrefix(url, "data:image/jpeg;base64,") {
		t.Errorf("image %q", url[:30])
	}
	m.Vision = false
	w, _ = Window(conv, m)
	if p := w[20].Content.Parts[1]; p.Type != "text" || !strings.Contains(p.Text, "[image: /workspace/photo.jpg] This model cannot see images") {
		t.Errorf("no vision: %+v", p)
	}
}

func TestWindowCountsNonLatinTextAsWritten(t *testing.T) {
	conv := newConv(t)
	for i := 0; i < 20; i++ { // ~50,000 characters: fits 60% of 32k tokens, but not when JSON-escaped
		add(t, conv, user(strings.Repeat("καλημέρα ", 220)), assistant(strings.Repeat("γεια σου ", 55)))
	}
	if w, _ := Window(conv, testModel("", 32768)); len(w) != 40 {
		t.Errorf("%d messages", len(w))
	}
}

func TestLongResearchTurnFitsTheContext(t *testing.T) {
	conv := newConv(t)
	add(t, conv, user("research this"))
	for i := 0; i < 20; i++ { // 20 page reads of 6,000 characters: twice the budget
		id := fmt.Sprintf("c%d", i)
		add(t, conv, callTo(id, "fetch"), result(id, fmt.Sprintf("page%d ", i)+strings.Repeat("x", 6000)))
	}
	w, _ := Window(conv, testModel("", 32768))
	total := 0
	for _, m := range w {
		total += size(m)
	}
	if len(w) != 41 || float64(total) >= 32768*0.6*3 {
		t.Errorf("%d messages, %d characters", len(w), total)
	}
	if !strings.Contains(w[2].Content.Text, "[... shortened ...]") || runes.Len(w[40].Content.Text) <= 6000 {
		t.Error("the oldest results are shortened, the newest kept whole")
	}
	if runes.Len(conv.Messages()[2].Content.Text) != 6006 {
		t.Error("the stored history is changed")
	}
}

func TestInterruptedToolCallsAreClosed(t *testing.T) {
	out := closeInterrupted([]llm.Message{user("a"), callTo("x", "calc"), user("b")})
	var roles []string
	for _, m := range out {
		roles = append(roles, m.Role)
	}
	if strings.Join(roles, " ") != "user assistant tool user" || out[2].ToolCallID != "x" {
		t.Errorf("%v", out)
	}
}

func TestSaveUpload(t *testing.T) {
	conv := newConv(t)
	os.MkdirAll(conv.Workspace(), 0o755)
	p1, err1 := SaveUpload(conv, "../../evil name.txt", []byte("1"))
	p2, err2 := SaveUpload(conv, "../../evil name.txt", []byte("2"))
	if err1 != nil || err2 != nil || filepath.Dir(p1) != conv.Workspace() || p1 == p2 {
		t.Fatalf("%s %s %v %v", p1, p2, err1, err2)
	}
	if data, _ := os.ReadFile(p2); string(data) != "2" || filepath.Base(p2) != "evil name-1.txt" {
		t.Errorf("%s: %q", p2, data)
	}
	if p, _ := SaveUpload(conv, "", nil); filepath.Base(p) != "file" {
		t.Errorf("no name: %s", p)
	}
}

func TestPromptIsShortAndToolAware(t *testing.T) {
	cfg := &config.Config{Home: "/nonexistent"}
	m := &config.Model{Name: "qwen4"}
	prompt := SystemPromptFor(cfg, m, tools.Set{{Name: "web_search"}, {Name: "python"}})
	if len(strings.Fields(prompt)) >= 170 || !strings.Contains(prompt, "qwen4") || !strings.Contains(prompt, "python") {
		t.Errorf("prompt: %q", prompt)
	}
	if strings.Contains(SystemPromptFor(cfg, m, tools.Set{{Name: "python"}}), "use calc") {
		t.Error("calc's note without calc")
	}
	if strings.Contains(prompt, time.Now().Format("2006")) {
		t.Error("the date is on the message: the prompt never changes")
	}
	home := t.TempDir()
	os.WriteFile(filepath.Join(home, "system.md"), []byte("Mine. {model} {tool_notes}"), 0o600)
	if got := SystemPromptFor(&config.Config{Home: home}, m, tools.Set{{Name: "calc"}}); !strings.HasPrefix(got, "Mine. qwen4 - Use calc") {
		t.Errorf("system.md: %q", got)
	}
}

func TestSentAtHasAnUnambiguousOffset(t *testing.T) {
	for zone, offset := range map[string]string{"Asia/Kolkata": `UTC\+05:30`, "America/Chicago": "UTC-0[56]:00", "UTC": `UTC\+00:00`} {
		loc, err := time.LoadLocation(zone)
		if err != nil {
			t.Skip("no time zone data")
		}
		got := SentAt(time.Now().In(loc))
		if !regexp.MustCompile(`^\w+day, \d\d \w+ \d{4}, \d\d:\d\d ` + offset + `$`).MatchString(got) {
			t.Errorf("%s: %q", zone, got)
		}
	}
}

// summarizer answers requests without tools (summary requests) with SUMMARY-<n> (or HTTP 500
// when fail is set), and chat requests with "fine". Every request body is recorded.
type summarizer struct {
	mu     sync.Mutex
	bodies []map[string]any
	fail   bool
}

func (s *summarizer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var body map[string]any
	json.NewDecoder(r.Body).Decode(&body)
	s.mu.Lock()
	s.bodies = append(s.bodies, body)
	n, fail := len(s.bodies), s.fail
	s.mu.Unlock()
	_, chat := body["tools"]
	if !chat && fail {
		w.WriteHeader(500)
		return
	}
	text := "fine"
	if !chat {
		text = fmt.Sprintf("SUMMARY-%d", n)
	}
	reply := map[string]any{"role": "assistant", "content": text}
	if body["stream"] == true {
		w.Header().Set("Content-Type", "text/event-stream")
		data, _ := json.Marshal(map[string]any{"choices": []any{map[string]any{"delta": reply}}})
		fmt.Fprintf(w, "data: %s\n\ndata: [DONE]\n\n", data)
		return
	}
	json.NewEncoder(w).Encode(map[string]any{"choices": []any{map[string]any{"message": reply}}})
}

func (s *summarizer) requests() []map[string]any {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]map[string]any(nil), s.bodies...)
}

func (s *summarizer) reset() {
	s.mu.Lock()
	s.bodies = nil
	s.mu.Unlock()
}

type compaction struct {
	t     *testing.T
	s     *summarizer
	model *config.Model
	cfg   *config.Config
	conv  *store.Conversation
}

func newCompaction(t *testing.T) *compaction {
	s := &summarizer{}
	server := httptest.NewServer(s)
	t.Cleanup(server.Close)
	m := testModel(server.URL+"/v1", 2000) // the budget is ~3,600 characters
	cfg := testConfig(t, m)
	return &compaction{t, s, m, cfg, newConv(t)}
}

func (c *compaction) turns(first, n int, reasoning string) {
	for i := first; i < first+n; i++ {
		a := assistant(fmt.Sprintf("a%d ", i) + strings.Repeat("y", 200))
		a.ReasoningContent = reasoning
		add(c.t, c.conv, user(fmt.Sprintf("q%d ", i)+strings.Repeat("x", 400)), a)
	}
}

func (c *compaction) ask(text string) string {
	add(c.t, c.conv, user(text))
	set := tools.Build(c.cfg, nil)
	answer, err := Run(c.cfg, c.model, c.conv, set, tools.NewTurn(1, c.conv.Workspace(), "1", nil), nil)
	if err != nil {
		c.t.Fatal(err)
	}
	return answer
}

func content(m any) string { s, _ := m.(map[string]any)["content"].(string); return s }

func messagesOf(body map[string]any) []any { return body["messages"].([]any) }

var stamped = regexp.MustCompile(`^\[Sent \w+day, \d\d \w+ \d{4}, \d\d:\d\d UTC[+-]\d\d:\d\d\] `)

func TestLongConversationIsSummarizedAndRecentTurnsKept(t *testing.T) {
	c := newCompaction(t)
	c.turns(0, 7, "") // ~4,300 characters: over the budget
	if answer := c.ask("latest question"); answer != "fine" {
		t.Fatalf("answer %q", answer)
	}
	bodies := c.s.requests()
	if len(bodies) != 2 {
		t.Fatalf("%d requests", len(bodies))
	}
	summary, chat := bodies[0], bodies[1]
	if _, ok := summary["tools"]; ok || !strings.Contains(content(messagesOf(summary)[0]), "q0 ") {
		t.Error("summary request")
	}
	msgs := messagesOf(chat)
	if !strings.Contains(content(msgs[0]), "Summary of the earlier part of this conversation:\nSUMMARY-1") {
		t.Errorf("system: %q", content(msgs[0]))
	}
	var texts []string
	for _, m := range msgs[1:] {
		texts = append(texts, content(m))
	}
	joined := strings.Join(texts, "\n")
	if strings.Contains(joined, "q0 ") || !strings.Contains(joined, "q6 ") {
		t.Error("summarized turns are sent again, or the latest dropped")
	}
	if last := texts[len(texts)-1]; !stamped.MatchString(last) || !strings.HasSuffix(last, "] latest question") {
		t.Errorf("last: %q", last)
	}
	all := c.conv.Messages()
	users := 0
	for _, m := range all {
		if m.Role == "user" {
			users++
		}
	}
	if users != 8 || all[len(all)-2].Role != "summary" {
		t.Errorf("%d user messages; %s", users, all[len(all)-2].Role)
	}

	// The next compaction builds on the previous summary.
	c.s.reset()
	c.turns(10, 6, "")
	c.ask("another question")
	bodies = c.s.requests()
	first := content(messagesOf(bodies[0])[0])
	if !strings.Contains(first, "Summary of what came before:\nSUMMARY-1") || strings.Contains(first, "q0 ") {
		t.Errorf("second summary request: %q", runes.Head(first, 300))
	}
	if !strings.Contains(content(messagesOf(bodies[len(bodies)-1])[0]), "SUMMARY-1") {
		t.Error("the newest summary is not used")
	}
	var summaries []llm.Message
	for _, m := range c.conv.Messages() {
		if m.Role == "summary" {
			summaries = append(summaries, m)
		}
	}
	if len(summaries) != 2 || summaries[1].From <= summaries[0].From {
		t.Errorf("summaries %+v", summaries)
	}
}

func TestRecentTurnsAreMeasuredAsSent(t *testing.T) {
	// Old reasoning is never sent again, so it must not crowd the latest turns out of the window.
	c := newCompaction(t)
	c.turns(0, 7, strings.Repeat("r", 3000))
	c.ask("latest question")
	bodies := c.s.requests()
	found := false
	for _, m := range messagesOf(bodies[len(bodies)-1])[1:] {
		found = found || strings.HasPrefix(content(m), "q6 ")
	}
	if !found {
		t.Error("the previous turn is not kept word for word")
	}
}

func TestTranscriptShortensAnswersNotTheUsersFacts(t *testing.T) {
	msgs := []llm.Message{user("remember: my favourite colour is teal")}
	for i := 0; i < 5; i++ {
		msgs = append(msgs, user(fmt.Sprintf("question %d", i)), assistant(strings.Repeat("long answer ", 400)))
	}
	text := transcript(msgs, 6000)
	if runes.Len(text) > 6000 || !strings.Contains(text, "User: remember: my favourite colour is teal") ||
		!strings.Contains(text, "User: question 4") {
		t.Errorf("transcript: %q", runes.Head(text, 200))
	}
	if got := transcript(msgs[:1], 6000); got != "User: remember: my favourite colour is teal" {
		t.Errorf("one message: %q", got)
	}
}

func TestShortConversationIsNotSummarized(t *testing.T) {
	c := newCompaction(t)
	c.turns(0, 2, "")
	if answer := c.ask("hi"); answer != "fine" || len(c.s.requests()) != 1 {
		t.Errorf("%q, %d requests", answer, len(c.s.requests()))
	}
	for _, m := range c.conv.Messages() {
		if m.Role == "summary" {
			t.Error("summarized")
		}
	}
}

func TestFailedSummaryFallsBackToTrimming(t *testing.T) {
	c := newCompaction(t)
	c.s.fail = true
	c.turns(0, 10, "")
	if answer := c.ask("latest question"); answer != "fine" {
		t.Fatalf("answer %q", answer)
	}
	bodies := c.s.requests()
	msgs := messagesOf(bodies[len(bodies)-1])
	total := 0
	for _, m := range msgs[1:] {
		total += runes.Len(content(m))
	}
	if total >= 3600+700 || !strings.HasSuffix(content(msgs[len(msgs)-1]), "] latest question") {
		t.Errorf("%d characters sent", total)
	}
	for _, m := range c.conv.Messages() {
		if m.Role == "summary" {
			t.Error("summarized")
		}
	}
}

func TestRepeatedCallIsNotRerun(t *testing.T) {
	// The model repeats the same tool call until told it is a duplicate, then answers.
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		var results int
		msg := `{"role": "assistant", "content": "done"}`
		var body struct{ Messages []llm.Message }
		json.Unmarshal(data, &body)
		duplicate := false
		for _, m := range body.Messages {
			if m.Role == "tool" {
				results++
				duplicate = duplicate || strings.Contains(m.Content.Text, "already made this exact call")
			}
		}
		if !duplicate {
			msg = fmt.Sprintf(`{"role": "assistant", "content": null, "tool_calls": [{"id": "c%d", "type": "function", `+
				`"function": {"name": "calc", "arguments": "{\"expression\": \"1+1\"}"}}]}`, results)
		}
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprintf(w, `data: {"choices": [{"delta": %s}]}`+"\n\n", strings.Replace(msg, `"content": null, `, "", 1))
	}))
	defer server.Close()
	m := testModel(server.URL+"/v1", 32768)
	cfg := testConfig(t, m)
	conv := newConv(t)
	add(t, conv, user("loop"))
	answer, err := Run(cfg, m, conv, tools.Build(cfg, nil), tools.NewTurn(1, conv.Workspace(), "1", nil), nil)
	var results []string
	for _, msg := range conv.Messages() {
		if msg.Role == "tool" {
			results = append(results, msg.Content.Text)
		}
	}
	if err != nil || answer != "done" || len(results) != 2 || results[0] != "2" ||
		!strings.HasPrefix(results[1], "Error: you already made this exact call") {
		t.Errorf("%q %v %q", answer, err, results)
	}
}

func TestToolRoundTrip(t *testing.T) {
	server := fake.NewModel(t)
	m := &config.Model{Name: "fake", BaseURL: server.URL(), Model: "fake-1", APIKey: "k", Timeout: 60,
		Extra: map[string]any{"chat_template_kwargs": map[string]any{"enable_thinking": true}}}
	cfg := testConfig(t, m)
	set := tools.Build(cfg, nil)
	if names := set.Names(); len(names) != 1 || names[0] != "calc" {
		t.Fatalf("tools %v", names)
	}
	conv := newConv(t)
	add(t, conv, user("what is 6*7?"))
	answer, err := Run(cfg, m, conv, set, tools.NewTurn(1, conv.Workspace(), "1", nil), nil)
	if err != nil || answer != "The answer is 42." {
		t.Fatalf("%q %v", answer, err)
	}
	var roles []string
	for _, msg := range conv.Messages() {
		roles = append(roles, msg.Role)
	}
	stored := conv.Messages()
	if strings.Join(roles, " ") != "user assistant tool assistant" || stored[2].Content.Text != "42" {
		t.Errorf("history %v", roles)
	}
	requests := server.Requests()
	first := requests[0]
	if first.Auth != "Bearer k" || first.Body["model"] != "fake-1" || first.Path != "/v1/chat/completions" ||
		first.Body["chat_template_kwargs"].(map[string]any)["enable_thinking"] != true {
		t.Errorf("request %+v", first)
	}
	if content(messagesOf(first.Body)[0]) == "" || messagesOf(first.Body)[0].(map[string]any)["role"] != "system" {
		t.Error("no system prompt")
	}
	// the time it was sent, the same in every request of the turn; not stored
	asked := []string{content(messagesOf(requests[0].Body)[1]), content(messagesOf(requests[1].Body)[1])}
	if !stamped.MatchString(asked[0]) || !strings.HasSuffix(asked[0], "] what is 6*7?") || asked[0] != asked[1] {
		t.Errorf("asked %q", asked)
	}
	if stored[0].Content.Text != "what is 6*7?" {
		t.Errorf("stored %q", stored[0].Content.Text)
	}
}

func TestStreamedRoundTrip(t *testing.T) {
	server := fake.NewModel(t)
	m := testModel(server.URL(), 32768)
	cfg := testConfig(t, m)
	conv := newConv(t)
	add(t, conv, user("what is 6*7?"))
	turn := tools.NewTurn(1, conv.Workspace(), "k", nil)
	var seen []string
	answer, err := Run(cfg, m, conv, tools.Build(cfg, nil), turn, func(kind, text string) { seen = append(seen, kind+":"+text) })
	if err != nil || answer != "The answer is 42." {
		t.Fatalf("%q %v", answer, err)
	}
	call := conv.Messages()[1]
	var args map[string]any
	json.Unmarshal([]byte(call.ToolCalls[0].Function.Arguments), &args)
	if args["expression"] != "6*7" || call.ReasoningContent != "Let me think." {
		t.Errorf("stored call %+v", call)
	}
	if !strings.Contains(strings.Join(seen, "|"), "text:The answer is 42.") || !strings.Contains(strings.Join(seen, "|"), "thinking:Let me think.") {
		t.Errorf("seen %q", seen)
	}
	if turn.PromptTokens != 80 || turn.CachedTokens != 60 {
		t.Errorf("usage %d/%d: two requests, from timings", turn.PromptTokens, turn.CachedTokens)
	}
	history, _ := os.ReadFile(filepath.Join(conv.Dir, "history.jsonl"))
	if strings.Contains(string(history), "usage") || strings.Contains(string(history), "timings") {
		t.Error("usage stored in the history")
	}
}

func TestAStoppedTurnIsCancelled(t *testing.T) {
	m := testModel("http://127.0.0.1:9", 32768)
	cfg := testConfig(t, m)
	conv := newConv(t)
	turn := tools.NewTurn(1, conv.Workspace(), "1", nil)
	turn.Stop()
	if _, err := Run(cfg, m, conv, nil, turn, nil); !errors.Is(err, llm.ErrCancelled) {
		t.Errorf("%v", err)
	}
}

func TestStepLimitAsksForWhatWasFound(t *testing.T) {
	server := fake.NewModel(t)
	m := testModel(server.URL(), 32768)
	cfg := testConfig(t, m)
	cfg.MaxSteps = 1
	conv := newConv(t)
	add(t, conv, user("what is 6*7?"))
	answer, err := Run(cfg, m, conv, tools.Build(cfg, nil), tools.NewTurn(1, conv.Workspace(), "1", nil), nil)
	msgs := conv.Messages()
	if err != nil || answer != "The answer is 42." || msgs[3].Content.Text != "[system: step limit reached; summarize what you found so far]" {
		t.Errorf("%q %v %+v", answer, err, msgs)
	}
	if requests := server.Requests(); requests[1].Body["tools"] != nil {
		t.Error("tools offered after the step limit")
	}
}
