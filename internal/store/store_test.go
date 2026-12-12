package store

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"github.com/nochinsky/lobsta/internal/llm"
)

func open(t *testing.T, root string, id int64) *Chat {
	t.Helper()
	c, err := OpenChat(root, id)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func current(t *testing.T, c *Chat) *Conversation {
	t.Helper()
	conv, err := c.Conversation()
	if err != nil {
		t.Fatal(err)
	}
	return conv
}

func texts(c *Conversation) []string {
	var out []string
	for _, m := range c.Messages() {
		out = append(out, m.Content.String())
	}
	return out
}

func TestACrashMidSaveLosesOnlyThatMessage(t *testing.T) {
	root := t.TempDir()
	conv := current(t, open(t, root, 42))
	conv.Append(llm.Message{Role: "user", Content: llm.Text("first")})
	f, _ := os.OpenFile(conv.historyFile(), os.O_APPEND|os.O_WRONLY, 0)
	f.WriteString(`{"role": "assistant", "content": "half`) // the crash
	f.Close()
	again := current(t, open(t, root, 42))
	if !again.torn {
		t.Error("not seen as torn")
	}
	again.Append(llm.Message{Role: "user", Content: llm.Text("after")})
	if got := texts(current(t, open(t, root, 42))); !reflect.DeepEqual(got, []string{"first", "after"}) {
		t.Errorf("messages %q", got)
	}
}

func TestFilesAreReplacedWholeAndSecretsStayPrivate(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "allowed-users")
	os.WriteFile(path, []byte("old\n"), 0o644)
	if err := WriteAtomic(path, []byte("new\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	data, _ := os.ReadFile(path)
	info, _ := os.Stat(path)
	entries, _ := os.ReadDir(dir)
	if string(data) != "new\n" || info.Mode().Perm() != 0o600 || len(entries) != 1 {
		t.Errorf("%q %v %d files", data, info.Mode(), len(entries))
	}
}

func TestPersistAndNew(t *testing.T) {
	root := t.TempDir()
	conv := current(t, open(t, root, 42))
	conv.Append(llm.Message{Role: "user", Content: llm.Text("hi")})
	again := current(t, open(t, root, 42))
	if again.ID() != conv.ID() || !reflect.DeepEqual(texts(again), []string{"hi"}) {
		t.Errorf("reopened %s %q", again.ID(), texts(again))
	}
	if info, err := os.Stat(again.Workspace()); err != nil || !info.IsDir() {
		t.Error("no workspace")
	}
	fresh, err := open(t, root, 42).NewConversation()
	if err != nil || fresh.ID() == conv.ID() {
		t.Fatalf("new %v %v", fresh, err)
	}
	if n := current(t, open(t, root, 42)).Len(); n != 0 {
		t.Errorf("new conversation has %d messages", n)
	}
}

func TestHistoryFormatIsBackwardCompatible(t *testing.T) {
	// a line as the Python version wrote it, with the parts and fields it used
	root := t.TempDir()
	conv := current(t, open(t, root, 1))
	line := `{"role": "user", "content": [{"type": "text", "text": "what is this?"}, {"type": "image_file", "path": "workspace/p.jpg"}]}` + "\n" +
		`{"role": "assistant", "content": "", "reasoning_content": "hm", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "calc", "arguments": "{\"expression\": \"1+1\"}"}}]}` + "\n" +
		`{"role": "tool", "tool_call_id": "c1", "content": "2"}` + "\n" +
		`{"role": "summary", "content": "S", "from": 2}` + "\n"
	os.WriteFile(conv.historyFile(), []byte(line), 0o644)
	msgs := current(t, open(t, root, 1)).Messages()
	if len(msgs) != 4 || msgs[0].Content.Parts[1].Path != "workspace/p.jpg" || msgs[1].ToolCalls[0].Function.Arguments != `{"expression": "1+1"}` ||
		msgs[2].ToolCallID != "c1" || msgs[3].From != 2 || msgs[1].ReasoningContent != "hm" {
		t.Errorf("read %+v", msgs)
	}
}

func TestListAndSwitch(t *testing.T) {
	root := t.TempDir()
	chat := open(t, root, 1)
	first := current(t, chat)
	first.Append(llm.Message{Role: "user", Content: llm.Parts(llm.Part{Type: "text", Text: "plan  my\ntrip"}, llm.Part{Type: "image_file", Path: "x"})})
	first.Append(llm.Message{Role: "assistant", Content: llm.Text("ok")})
	os.Mkdir(filepath.Join(root, "1", "20990101-000000"), 0o755)    // empty: not listed
	os.Mkdir(filepath.Join(root, "1", "not-a-conversation"), 0o755) // ignored
	listed := chat.Conversations(8)
	if len(listed) != 1 || listed[0].ID != first.ID() || listed[0].Title != "plan my trip" || listed[0].Messages != 2 {
		t.Errorf("listed %+v", listed)
	}
	for _, bad := range []string{"../../etc", "20000101-000000"} {
		if conv, _ := chat.Switch(bad); conv != nil {
			t.Errorf("switched to %s", bad)
		}
	}
	back, err := open(t, root, 1).Switch(first.ID())
	if err != nil || back.Len() != 2 {
		t.Errorf("switch back %v %v", back, err)
	}
}

func TestDelete(t *testing.T) {
	root := t.TempDir()
	chat := open(t, root, 1)
	conv := current(t, chat)
	conv.Append(llm.Message{Role: "user", Content: llm.Text("hi")})
	os.Mkdir(filepath.Join(root, "1", "20990101-000000"), 0o755)
	os.Mkdir(filepath.Join(root, "1", "not-a-conversation"), 0o755)
	outside := filepath.Join(root, "keep")
	os.Mkdir(outside, 0o755)
	if ids := chat.ConversationIDs(); !reflect.DeepEqual(ids, []string{conv.ID(), "20990101-000000"}) {
		t.Errorf("ids %v", ids)
	}
	for _, bad := range []string{"../keep", "20000101-000000"} {
		if ok, _ := chat.Delete(bad); ok {
			t.Errorf("deleted %s", bad)
		}
	}
	if _, err := os.Stat(outside); err != nil {
		t.Error("deleted outside the chat")
	}
	if ok, _ := chat.Delete("20990101-000000"); !ok {
		t.Error("not deleted")
	}
	if ok, _ := chat.Delete(conv.ID()); !ok {
		t.Error("current not deleted")
	}
	if _, err := os.Stat(conv.Dir); err == nil {
		t.Error("folder still there")
	}
	if open(t, root, 1).state.Conversation != "" {
		t.Error("saved: a restart doesn't look for it")
	}
	if current(t, chat).Len() != 0 {
		t.Error("the next message starts a new conversation")
	}
	if _, err := os.Stat(filepath.Join(root, "1", "not-a-conversation")); err != nil {
		t.Error("deleted something that isn't a conversation")
	}
}
