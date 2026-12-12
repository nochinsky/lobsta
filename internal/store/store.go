// Package store keeps conversations on disk. Plain files, one folder per conversation:
//
//	chats/<chat>/state.json                       current conversation and model
//	chats/<chat>/<YYYYmmdd-HHMMSS>/history.jsonl  one message per line (OpenAI format)
//	chats/<chat>/<YYYYmmdd-HHMMSS>/workspace/     the sandbox's /workspace
package store

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/nochinsky/lobsta/internal/llm"
)

var conversationID = regexp.MustCompile(`^\d{8}-\d{6}$`)

// idLayout names a conversation after the time it was started.
const idLayout = "20060102-150405"

// WriteAtomic replaces a file's content all at once: after a crash it holds the old content or
// the new, never half of it. The file has mode from the start (secrets are never readable by
// others).
func WriteAtomic(path string, data []byte, mode fs.FileMode) error {
	tmp := filepath.Join(filepath.Dir(path), "."+filepath.Base(path)+".tmp")
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	_, err = f.Write(data)
	if err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Chmod(tmp, mode) // the mode given to OpenFile is reduced by the umask
	}
	if err == nil {
		err = os.Rename(tmp, path)
	}
	if err != nil {
		os.Remove(tmp)
	}
	return err
}

// Conversation is one conversation's folder and its messages. Safe for concurrent use.
type Conversation struct {
	Dir string

	mu       sync.Mutex
	messages []llm.Message
	torn     bool // history.jsonl ends in a half-written line (a crash while saving)
}

// ID is the conversation's folder name (YYYYmmdd-HHMMSS).
func (c *Conversation) ID() string { return filepath.Base(c.Dir) }

// Workspace is the folder the sandbox sees as /workspace.
func (c *Conversation) Workspace() string { return filepath.Join(c.Dir, "workspace") }

func (c *Conversation) historyFile() string { return filepath.Join(c.Dir, "history.jsonl") }

// OpenConversation reads a conversation's folder, creating it if needed.
func OpenConversation(dir string) (*Conversation, error) {
	c := &Conversation{Dir: dir}
	if err := os.MkdirAll(c.Workspace(), 0o755); err != nil {
		return nil, err
	}
	data, err := os.ReadFile(c.historyFile())
	if errors.Is(err, fs.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return nil, err
	}
	c.torn = len(data) > 0 && data[len(data)-1] != '\n'
	for _, line := range bytes.Split(data, []byte("\n")) {
		if len(bytes.TrimSpace(line)) == 0 {
			continue
		}
		var m llm.Message
		if json.Unmarshal(line, &m) == nil { // a torn last line after a crash is skipped
			c.messages = append(c.messages, m)
		}
	}
	return c, nil
}

// Messages are the conversation's messages so far. Stored messages are never changed, so the
// slice may be read while others are appended.
func (c *Conversation) Messages() []llm.Message {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.messages[:len(c.messages):len(c.messages)]
}

// Len is the number of messages.
func (c *Conversation) Len() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.messages)
}

// Append adds a message and saves it.
func (c *Conversation) Append(m llm.Message) error {
	line, err := llm.Marshal(m)
	if err != nil {
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	f, err := os.OpenFile(c.historyFile(), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o644)
	if err != nil {
		return err
	}
	if c.torn { // start a new line: otherwise this message would be lost with the torn one
		line = append([]byte("\n"), line...)
	}
	_, err = f.Write(append(line, '\n'))
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	c.messages = append(c.messages, m)
	c.torn = false
	return nil
}

// Summary is a conversation as /sessions lists it.
type Summary struct {
	ID       string
	Title    string
	Messages int
	Updated  time.Time
}

// State is state.json: the chat's current conversation and model.
type State struct {
	Conversation string `json:"conversation,omitempty"`
	Model        string `json:"model,omitempty"`
}

// Chat is one Telegram chat's folder. Safe for concurrent use.
type Chat struct {
	Dir string

	mu    sync.Mutex
	state State
	conv  *Conversation
}

// OpenChat opens (or creates) a chat's folder under root.
func OpenChat(root string, chatID int64) (*Chat, error) {
	c := &Chat{Dir: filepath.Join(root, strconv.FormatInt(chatID, 10))}
	if err := os.MkdirAll(c.Dir, 0o755); err != nil {
		return nil, err
	}
	if data, err := os.ReadFile(c.stateFile()); err == nil {
		json.Unmarshal(data, &c.state) // an unreadable state is a fresh one
	}
	return c, nil
}

func (c *Chat) stateFile() string { return filepath.Join(c.Dir, "state.json") }

func (c *Chat) save() error {
	data, err := json.MarshalIndent(c.state, "", "  ")
	if err != nil {
		return err
	}
	return WriteAtomic(c.stateFile(), data, 0o644)
}

// Model is the name of the model chosen for this chat ("" for the default).
func (c *Chat) Model() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.state.Model
}

// SetModel chooses the chat's model.
func (c *Chat) SetModel(name string) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.state.Model = name
	return c.save()
}

// Conversation is the current conversation; a new one if there is none.
func (c *Chat) Conversation() (*Conversation, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.conv != nil {
		return c.conv, nil
	}
	current := c.state.Conversation
	if current != "" && isDir(filepath.Join(c.Dir, current)) {
		conv, err := OpenConversation(filepath.Join(c.Dir, current))
		if err != nil {
			return nil, err
		}
		c.conv = conv
		return conv, nil
	}
	return c.newConversation()
}

// NewConversation starts a conversation and makes it the current one.
func (c *Chat) NewConversation() (*Conversation, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.newConversation()
}

func (c *Chat) newConversation() (*Conversation, error) {
	name := time.Now().Format(idLayout)
	for exists(filepath.Join(c.Dir, name)) { // two in the same second: wait for the next
		time.Sleep(time.Until(time.Now().Truncate(time.Second).Add(time.Second)))
		name = time.Now().Format(idLayout)
	}
	conv, err := OpenConversation(filepath.Join(c.Dir, name))
	if err != nil {
		return nil, err
	}
	c.conv = conv
	c.state.Conversation = name
	return conv, c.save()
}

// Conversations lists the most recently used conversations that have messages, newest first.
func (c *Chat) Conversations(limit int) []Summary {
	var found []Summary
	for _, id := range c.ConversationIDs() {
		history := filepath.Join(c.Dir, id, "history.jsonl")
		info, err := os.Stat(history)
		if err != nil {
			continue
		}
		title, count := summarize(history)
		if count > 0 {
			if title == "" {
				title = "(no text)"
			}
			found = append(found, Summary{ID: id, Title: title, Messages: count, Updated: info.ModTime()})
		}
	}
	sort.SliceStable(found, func(i, j int) bool { return found[i].Updated.After(found[j].Updated) })
	if len(found) > limit {
		found = found[:limit]
	}
	return found
}

// summarize reads a history file's title (its first user message) and number of lines.
func summarize(history string) (title string, count int) {
	f, err := os.Open(history)
	if err != nil {
		return "", 0
	}
	defer f.Close()
	r := bufio.NewReader(f)
	for {
		line, err := r.ReadBytes('\n')
		if len(line) > 0 {
			count++
			if title == "" {
				title = lineTitle(line)
			}
		}
		if err != nil {
			return title, count
		}
	}
}

// lineTitle is the text of a user message line, for listing.
func lineTitle(line []byte) string {
	var m llm.Message
	if json.Unmarshal(line, &m) != nil || m.Role != "user" {
		return ""
	}
	return strings.Join(strings.Fields(m.Content.String()), " ")
}

// Title is a conversation's title as /sessions shows it, or its id.
func (c *Chat) Title(id string) string {
	for _, s := range c.Conversations(1 << 30) {
		if s.ID == id {
			return s.Title
		}
	}
	return id
}

// Switch makes another conversation the current one; nil if there is no such conversation.
func (c *Chat) Switch(id string) (*Conversation, error) {
	if !conversationID.MatchString(id) || !isDir(filepath.Join(c.Dir, id)) {
		return nil, nil
	}
	conv, err := OpenConversation(filepath.Join(c.Dir, id))
	if err != nil {
		return nil, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.conv = conv
	c.state.Conversation = id
	return conv, c.save()
}

// ConversationIDs lists every conversation, empty ones included, oldest first.
func (c *Chat) ConversationIDs() []string {
	entries, _ := os.ReadDir(c.Dir)
	var ids []string
	for _, e := range entries {
		if e.IsDir() && conversationID.MatchString(e.Name()) {
			ids = append(ids, e.Name())
		}
	}
	return ids
}

// Delete removes a conversation with its files. If it was the current one, the next message
// starts a new conversation.
func (c *Chat) Delete(id string) (bool, error) {
	path := filepath.Join(c.Dir, id)
	if !conversationID.MatchString(id) || !isDir(path) {
		return false, nil
	}
	if err := os.RemoveAll(path); err != nil {
		return false, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.state.Conversation == id {
		c.state.Conversation = ""
		c.conv = nil
		return true, c.save()
	}
	return true, nil
}

func isDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}
