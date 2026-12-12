package bot

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/fake"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/telegram"
	"github.com/nochinsky/lobsta/internal/tools"
	"github.com/nochinsky/lobsta/internal/ui"
)

const user, stranger = 111, 222

func closedPort(t *testing.T) int {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port
}

type flow struct {
	t   *testing.T
	bot *Bot
	tg  *fake.Telegram
}

func newFlow(t *testing.T) *flow {
	model := fake.NewModel(t)
	tg := fake.NewTelegram(t)
	home := t.TempDir()
	cfg := &config.Config{Home: home, TelegramToken: tg.Token, MaxSteps: 20,
		Models: []*config.Model{
			{Name: "fake", BaseURL: model.URL(), Model: "fake-1", Timeout: 60},
			{Name: "down", BaseURL: fmt.Sprintf("http://127.0.0.1:%d/v1", closedPort(t)), Model: "x", Timeout: 5},
		},
		Sandbox: config.Sandbox{Enabled: false}, Search: config.Search{Provider: "none"}}
	client := telegram.NewAt(tg.Server.URL, tg.Token)
	client.Retry = []time.Duration{0}
	return &flow{t, New(cfg, client, nil), tg}
}

func message(from int64, text string, extra map[string]any) telegram.Update {
	msg := map[string]any{"message_id": 5, "from": map[string]any{"id": from, "first_name": "Ana"},
		"chat": map[string]any{"id": from, "type": "private"}}
	if text != "" {
		msg["text"] = text
	}
	for k, v := range extra {
		msg[k] = v
	}
	return decode(map[string]any{"update_id": 1, "message": msg})
}

func tap(from int64, data string) telegram.Update {
	return decode(map[string]any{"update_id": 2, "callback_query": map[string]any{"id": "cb", "data": data,
		"from": map[string]any{"id": from}, "message": map[string]any{"message_id": 9, "chat": map[string]any{"id": from, "type": "private"}}}})
}

func decode(update map[string]any) telegram.Update {
	data, _ := json.Marshal(update)
	var u telegram.Update
	json.Unmarshal(data, &u)
	return u
}

func (f *flow) deliver(u telegram.Update) {
	if err := f.bot.Update(u, f.bot.access.Allowed()); err != nil {
		f.t.Fatal(err)
	}
}

func (f *flow) pair() {
	code, _ := f.bot.access.EnsureCode()
	f.deliver(message(user, "/pair "+code, nil))
}

func (f *flow) last() string {
	texts := f.tg.Texts()
	if len(texts) == 0 {
		return ""
	}
	return texts[len(texts)-1]
}

// waitFor waits until a text sent so far satisfies ok.
func (f *flow) waitFor(ok func(text string) bool) {
	f.t.Helper()
	for end := time.Now().Add(10 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		for _, text := range f.tg.Texts() {
			if ok(text) {
				return
			}
		}
	}
	f.t.Fatalf("not sent; sent: %q", f.tg.Texts())
}

func (f *flow) count(text string) int {
	n := 0
	for _, t := range f.tg.Texts() {
		if t == text {
			n++
		}
	}
	return n
}

func (f *flow) waitForCount(text string, n int) {
	f.t.Helper()
	f.waitFor(func(string) bool { return f.count(text) >= n })
}

func (f *flow) ask(text string) {
	f.t.Helper()
	before := f.count("The answer is 42.")
	f.deliver(message(user, text, nil))
	f.waitForCount("The answer is 42.", before+1)
}

// keyboards are the callback data of every button message sent, in order.
func (f *flow) keyboards() [][]string {
	var out [][]string
	for _, c := range f.tg.Calls() {
		markup, ok := c.Params["reply_markup"].(map[string]any)
		if c.Method != "sendMessage" || !ok {
			continue
		}
		var data []string
		for _, row := range markup["inline_keyboard"].([]any) {
			for _, b := range row.([]any) {
				data = append(data, b.(map[string]any)["callback_data"].(string))
			}
		}
		out = append(out, data)
	}
	return out
}

func (f *flow) worker() *Worker { return f.bot.existingWorker(user) }

type lockedBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func TestStrangersAreIgnoredAndPairingWorks(t *testing.T) {
	f := newFlow(t)
	code, _ := f.bot.access.EnsureCode()
	f.deliver(message(stranger, "hello", nil))
	f.deliver(message(stranger, "/pair WRONGCOD", nil))
	f.deliver(tap(stranger, "m:1"))
	if calls := f.tg.Calls(); len(calls) != 0 {
		t.Errorf("a stranger got %v", calls)
	}
	f.deliver(message(user, "/pair "+code, nil))
	if !strings.HasPrefix(f.last(), "Paired.") || !reflect.DeepEqual(f.bot.access.Allowed(), map[string]bool{"111": true}) {
		t.Errorf("%q %v", f.last(), f.bot.access.Allowed())
	}
}

func TestGroupsAreIgnored(t *testing.T) {
	f := newFlow(t)
	f.pair()
	before := len(f.tg.Calls())
	u := message(user, "hi", nil)
	u.Message.Chat.Type = "group"
	f.deliver(u)
	if len(f.tg.Calls()) != before {
		t.Error("answered in a group")
	}
}

func TestQuestionIsAnsweredWithATool(t *testing.T) {
	f := newFlow(t)
	log := &lockedBuffer{}
	ui.SetLog(log, nil)
	defer ui.SetLog(io.Discard, nil)
	f.pair()
	f.ask("what is 6*7?")
	for end := time.Now().Add(10 * time.Second); !strings.Contains(log.String(), " › ") && time.Now().Before(end); { // logged just after the answer is sent
		time.Sleep(20 * time.Millisecond)
	}
	if !strings.Contains(log.String(), "Ana › calc · answered in") || strings.Contains(log.String(), "6*7") {
		t.Errorf("log %q: the turn, never the message", log.String())
	}
	conv, _ := f.worker().chat.Conversation()
	var roles []string
	for _, m := range conv.Messages() {
		roles = append(roles, m.Role)
	}
	if strings.Join(roles, " ") != "user assistant tool assistant" {
		t.Errorf("roles %v", roles)
	}
	var rich []string
	var drafts []map[string]any
	for _, c := range f.tg.Calls() {
		switch c.Method {
		case "sendRichMessage": // Telegram renders its Markdown
			rich = append(rich, c.Params["rich_message"].(map[string]any)["markdown"].(string))
		case "sendRichMessageDraft":
			drafts = append(drafts, c.Params)
		}
	}
	if !reflect.DeepEqual(rich, []string{"The answer is 42."}) {
		t.Errorf("rich %q", rich)
	}
	if len(drafts) == 0 || !strings.Contains(drafts[0]["rich_message"].(map[string]any)["markdown"].(string), "Thinking") {
		t.Fatalf("drafts %v", drafts)
	}
	for _, d := range drafts {
		if d["can_stop"] != true {
			t.Error("a draft without its Stop button")
		}
	}
}

func TestMessagesThatHaveToWaitAreAnsweredInTurn(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "first", nil))
	f.deliver(message(user, "second", nil))
	f.waitForCount("The answer is 42.", 2)
	for _, m := range f.tg.Methods() {
		if m == "setMessageReaction" {
			t.Error("an emoji reaction")
		}
	}
	conv, _ := f.worker().chat.Conversation()
	if msgs := conv.Messages(); msgs[0].Content.Text != "first" || msgs[4].Content.Text != "second" {
		t.Errorf("order: %q, %q", msgs[0].Content.Text, msgs[4].Content.Text)
	}
}

func TestStopButtonOnTheDraft(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "/help", nil))
	w := f.worker()
	turn := tools.NewTurn(user, t.TempDir(), "k", nil)
	w.setTurn(turn)
	defer w.setTurn(nil)
	stopped := func(chat int64) telegram.Update {
		return decode(map[string]any{"update_id": 3, "stopped_message_generation": map[string]any{"chat": map[string]any{"id": chat}, "draft_id": 1}})
	}
	f.deliver(stopped(stranger))
	if turn.Stopped() {
		t.Error("a stranger stopped it")
	}
	f.deliver(stopped(user))
	if !turn.Stopped() {
		t.Error("not stopped")
	}
	f.deliver(message(user, "/stop", nil))
	if f.last() != "Stopping…" {
		t.Errorf("/stop: %q", f.last())
	}
}

func TestDraftFallsBackToTyping(t *testing.T) {
	f := newFlow(t)
	f.tg.Refuse("sendRichMessageDraft", "Not Found: method not found")
	d := startDraft(f.bot.tg, user)
	for end := time.Now().Add(5 * time.Second); d.works.Load() && time.Now().Before(end); {
		time.Sleep(20 * time.Millisecond)
	}
	if d.works.Load() {
		t.Fatal("still trying drafts")
	}
	for end := time.Now().Add(5 * time.Second); !strings.Contains(strings.Join(f.tg.Methods(), " "), "sendChatAction") && time.Now().Before(end); {
		time.Sleep(20 * time.Millisecond)
	}
	d.finish()
	methods := strings.Join(f.tg.Methods(), " ")
	if !strings.Contains(methods, "sendChatAction") || strings.Contains(methods, "sendMessage") {
		t.Errorf("methods %s", methods)
	}
}

func TestDraftShowsOnlyThinking(t *testing.T) {
	d := newDraft(nil, user)
	if got := d.markdown(d.started); got != "<tg-thinking>Thinking · 0s</tg-thinking>" {
		t.Errorf("%q", got)
	}
	if got := d.markdown(d.started.Add(75 * time.Second)); got != "<tg-thinking>Thinking · 1m 15s</tg-thinking>" {
		t.Errorf("%q", got)
	}
}

func TestModelButtons(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "/model", nil))
	if k := f.keyboards(); !reflect.DeepEqual(k, [][]string{{"m:0", "m:1"}}) {
		t.Errorf("keyboards %v", k)
	}
	f.deliver(tap(user, "m:9"))
	if f.worker().model().Name != "fake" {
		t.Error("m:9 switched")
	}
	f.deliver(tap(user, "m:1"))
	if f.worker().model().Name != "down" {
		t.Error("m:1 did not switch")
	}
}

func TestUnreachableModelIsExplained(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(tap(user, "m:1"))
	f.deliver(message(user, "hello?", nil))
	f.waitFor(func(text string) bool { return strings.HasPrefix(text, "Can't reach the model server for down") })
}

func TestSessions(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "/sessions", nil))
	if f.last() != "No earlier conversations yet." {
		t.Errorf("%q", f.last())
	}
	f.ask("first topic")
	conv, _ := f.worker().chat.Conversation()
	first := conv.ID()
	f.deliver(message(user, "/new", nil))
	f.waitFor(func(text string) bool { return text == "New conversation." })
	f.deliver(message(user, "/new", nil))
	f.waitFor(func(text string) bool { return strings.HasPrefix(text, "This conversation is still empty") })
	f.deliver(message(user, "/sessions", nil))
	if k := f.keyboards(); !reflect.DeepEqual(k[len(k)-1], []string{"s:" + first}) {
		t.Errorf("keyboards %v", k)
	}
	f.deliver(tap(user, "s:"+first))
	f.waitFor(func(text string) bool { return strings.HasPrefix(text, "Back in “first topic”") })
	if conv, _ := f.worker().chat.Conversation(); conv.ID() != first || !strings.Contains(f.last(), "The answer is 42.") {
		t.Errorf("%s %q", conv.ID(), f.last())
	}
}

func TestDeleteAllConversations(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "/deleteall", nil))
	if f.last() != "There are no conversations to delete." {
		t.Errorf("%q", f.last())
	}
	f.ask("first topic")
	chat := f.worker().chat
	first, _ := chat.Conversation()
	os.MkdirAll(first.Workspace(), 0o755)
	os.WriteFile(filepath.Join(first.Workspace(), "notes.txt"), []byte("x"), 0o600)
	f.deliver(message(user, "/new", nil))
	f.ask("second topic")
	if n := len(chat.ConversationIDs()); n != 2 {
		t.Fatalf("%d conversations", n)
	}

	f.deliver(message(user, "/deleteall", nil)) // asks first
	if !strings.Contains(f.last(), "Delete all 2 conversations and their files?") {
		t.Errorf("%q", f.last())
	}
	if k := f.keyboards(); !reflect.DeepEqual(k[len(k)-1], []string{"D", "k"}) {
		t.Errorf("keyboards %v", k)
	}
	f.deliver(tap(user, "k"))
	if m := f.tg.Methods(); m[len(m)-1] != "deleteMessage" || len(chat.ConversationIDs()) != 2 {
		t.Errorf("keep: %v", m[len(m)-1])
	}

	f.deliver(tap(user, "D"))
	f.waitFor(func(text string) bool { return text == "Deleted 2 conversations. Your next message starts a new one." })
	if _, err := os.Stat(first.Dir); !os.IsNotExist(err) || len(chat.ConversationIDs()) != 0 {
		t.Errorf("not deleted: %v %v", err, chat.ConversationIDs())
	}
	f.deliver(message(user, "/sessions", nil))
	if f.last() != "No earlier conversations yet." {
		t.Errorf("%q", f.last())
	}
	f.ask("third topic") // carries on in a new conversation
	if conv, _ := chat.Conversation(); conv.Messages()[0].Content.Text != "third topic" {
		t.Errorf("%q", conv.Messages()[0].Content.Text)
	}
}

func TestStatusAndHelp(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "/status", nil))
	if s := f.last(); !strings.Contains(s, "Model: <b>fake</b>") || !strings.Contains(s, "Server: reachable") {
		t.Errorf("status %q", s)
	}
	f.deliver(message(user, "/help", nil))
	for _, cmd := range []string{"/new", "/sessions", "/model", "/stop", "/status", "/deleteall"} {
		if !strings.Contains(f.last(), cmd) {
			t.Errorf("help lacks %s", cmd)
		}
	}
}

func TestPhotoIsSavedAndPassedOn(t *testing.T) {
	f := newFlow(t)
	f.pair()
	f.deliver(message(user, "", map[string]any{"caption": "what is 6*7?",
		"photo": []any{map[string]any{"file_id": "a"}, map[string]any{"file_id": "b"}}}))
	f.waitForCount("The answer is 42.", 1)
	conv, _ := f.worker().chat.Conversation()
	parts := conv.Messages()[0].Content.Parts
	want := []llm.Part{{Type: "text", Text: "what is 6*7?"}, {Type: "image_file", Path: "workspace/photo-5.jpg"}}
	if !reflect.DeepEqual(parts, want) {
		t.Errorf("parts %+v", parts)
	}
	if data, err := os.ReadFile(filepath.Join(conv.Workspace(), "photo-5.jpg")); err != nil || string(data) != "\xff\xd8fake-jpeg" {
		t.Errorf("photo %q %v", data, err)
	}
	for _, c := range f.tg.Calls() {
		if c.Method == "getFile" && c.Params["file_id"] != "b" {
			t.Error("not the largest size")
		}
	}
}

func TestHelpers(t *testing.T) {
	if got := when("20261205-140205"); got != "Dec 5, 14:02" {
		t.Errorf("when %q", got)
	}
	f := newFlow(t)
	if got := f.bot.redact("token 123:secret here"); got != "token <redacted> here" {
		t.Errorf("redact %q", got)
	}
	if got := thousands(48210); got != "48,210" {
		t.Errorf("thousands %q", got)
	}
	if got := toolsUsed([]llm.Message{{ToolCalls: []llm.ToolCall{{Function: llm.FunctionCall{Name: "web_search"}},
		{Function: llm.FunctionCall{Name: "fetch"}}}}, {ToolCalls: []llm.ToolCall{{Function: llm.FunctionCall{Name: "web_search"}}}}}); got != "web_search ×2, fetch · " {
		t.Errorf("toolsUsed %q", got)
	}
}

func init() { ui.SetLog(io.Discard, nil) }
