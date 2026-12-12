package bot

import (
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/nochinsky/lobsta/internal/agent"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/telegram"
	"github.com/nochinsky/lobsta/internal/tools"
	"github.com/nochinsky/lobsta/internal/ui"
)

const maxDownload = 20 << 20 // bots get files up to 20 MB

// job is a message to answer, or a conversation change ("new", "switch" to id, "delete all"):
// both go through the chat's queue, so they happen in order.
type job struct {
	msg    *telegram.Message
	action string
	id     string
}

// queue is a chat's jobs, waiting their turn. Pushing never blocks the polling loop.
type queue struct {
	mu    sync.Mutex
	items []job
	ready chan struct{}
}

func newQueue() *queue { return &queue{ready: make(chan struct{}, 1)} }

func (q *queue) push(j job) {
	q.mu.Lock()
	q.items = append(q.items, j)
	q.mu.Unlock()
	select {
	case q.ready <- struct{}{}:
	default:
	}
}

func (q *queue) pop() job {
	for {
		q.mu.Lock()
		if len(q.items) > 0 {
			j := q.items[0]
			q.items = q.items[1:]
			q.mu.Unlock()
			return j
		}
		q.mu.Unlock()
		<-q.ready
	}
}

// Worker processes one chat's jobs in order.
type Worker struct {
	bot    *Bot
	chatID int64
	name   string
	chat   *store.Chat
	inbox  *queue

	mu   sync.Mutex
	turn *tools.Turn // the message being answered, if any
}

func (w *Worker) model() *config.Model {
	if m := w.bot.cfg.ModelNamed(w.chat.Model()); m != nil {
		return m
	}
	return w.bot.cfg.DefaultModel()
}

func (w *Worker) busy() bool {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.turn != nil
}

func (w *Worker) setTurn(t *tools.Turn) {
	w.mu.Lock()
	w.turn = t
	w.mu.Unlock()
}

// stop stops the answer being written; false if there is none.
func (w *Worker) stop() bool {
	w.mu.Lock()
	t := w.turn
	w.mu.Unlock()
	if t == nil {
		return false
	}
	t.Stop()
	return true
}

func (w *Worker) run() {
	for {
		j := w.inbox.pop()
		failed := w.bot.safely(fmt.Sprintf("chat %d", w.chatID), func() error {
			if j.msg != nil {
				return w.handle(j.msg)
			}
			return w.changeConversation(j.action, j.id)
		})
		if failed {
			w.bot.tg.Quiet("sendMessage", telegram.P{"chat_id": w.chatID, "text": "Internal error; see the terminal."})
		}
	}
}

func (w *Worker) sandboxKey(conversationID string) string {
	return strconv.FormatInt(w.chatID, 10) + "-" + conversationID
}

func (w *Worker) changeConversation(action, id string) error {
	tg := w.bot.tg
	if action == "delete all" {
		return w.deleteAll()
	}
	old, err := w.chat.Conversation()
	if err != nil {
		return err
	}
	switch action {
	case "new":
		if old.Len() == 0 {
			return tg.Send(w.chatID, "This conversation is still empty — just write.")
		}
		if _, err := w.chat.NewConversation(); err != nil {
			return err
		}
		if err := tg.Send(w.chatID, "New conversation."); err != nil {
			return err
		}
	case "switch":
		conv, err := w.chat.Switch(id)
		if err != nil {
			return err
		}
		if conv == nil {
			return tg.Send(w.chatID, "That conversation no longer exists.")
		}
		preview := ""
		msgs := conv.Messages()
		for i := len(msgs) - 1; i >= 0; i-- {
			m := msgs[i]
			if last := m.Content.Text; m.Role == "assistant" && !m.Content.IsList() && strings.TrimSpace(last) != "" {
				preview = "\n\nLast reply:\n" + runes.Head(last, 300)
				if runes.Len(last) > 300 {
					preview += "…"
				}
				break
			}
		}
		if err := tg.Send(w.chatID, fmt.Sprintf("Back in “%s”.%s", runes.Head(w.chat.Title(conv.ID()), 60), preview)); err != nil {
			return err
		}
	}
	if current, err := w.chat.Conversation(); err == nil && w.bot.box != nil && current.ID() != old.ID() {
		go w.bot.box.Remove(w.sandboxKey(old.ID())) // a conversation you leave loses its container, not its files
	}
	return nil
}

// deleteAll deletes every conversation of this chat, with its files and container. It runs in
// the worker, so an answer that was being written has stopped first.
func (w *Worker) deleteAll() error {
	if box := w.bot.box; box != nil { // before the files: the containers have them mounted
		for _, key := range box.Keys(strconv.FormatInt(w.chatID, 10) + "-") {
			box.Remove(key)
		}
	}
	n := len(w.chat.Conversations(1 << 30))
	for _, id := range w.chat.ConversationIDs() {
		if _, err := w.chat.Delete(id); err != nil {
			return err
		}
	}
	return w.bot.tg.Send(w.chatID, fmt.Sprintf("Deleted %s. Your next message starts a new one.", plural(n, "conversation")))
}

// userMessage is the message to store; photos and files are saved into the workspace. ok is
// false for a message with nothing lobsta can read.
func (w *Worker) userMessage(msg *telegram.Message, conv *store.Conversation) (m llm.Message, ok bool, err error) {
	tg := w.bot.tg
	text := strings.TrimSpace(msg.Text)
	if text == "" {
		text = strings.TrimSpace(msg.Caption)
	}
	var parts []llm.Part
	var notes []string
	image := func(path string) llm.Part {
		return llm.Part{Type: "image_file", Path: "workspace/" + filepath.Base(path)}
	}
	if len(msg.Photo) > 0 {
		data, err := tg.Download(msg.Photo[len(msg.Photo)-1].FileID, maxDownload)
		if err != nil {
			return m, false, err
		}
		path, err := agent.SaveUpload(conv, fmt.Sprintf("photo-%d.jpg", msg.MessageID), data)
		if err != nil {
			return m, false, err
		}
		parts = append(parts, image(path))
	}
	doc := msg.Document
	if doc == nil {
		doc = msg.Audio
	}
	if doc == nil {
		doc = msg.Video
	}
	if doc != nil {
		name := doc.FileName
		if name == "" {
			name = fmt.Sprintf("file-%d", msg.MessageID)
		}
		data, err := tg.Download(doc.FileID, maxDownload)
		var te *telegram.Error
		switch {
		case errors.As(err, &te):
			notes = append(notes, fmt.Sprintf("[The user sent a file that could not be downloaded: %v (bots get files up to 20 MB).]", te))
		case err != nil:
			return m, false, err
		default:
			path, err := agent.SaveUpload(conv, name, data)
			if err != nil {
				return m, false, err
			}
			if strings.HasPrefix(doc.MimeType, "image/") {
				parts = append(parts, image(path))
			} else {
				size := int64(len(data))
				if info, err := os.Stat(path); err == nil {
					size = info.Size()
				}
				notes = append(notes, fmt.Sprintf("[The user sent a file, saved as /workspace/%s (%d bytes).]", filepath.Base(path), size))
			}
		}
	}
	if msg.Voice != nil {
		notes = append(notes, "[The user sent a voice message; voice is not supported yet. Ask them to type.]")
	}
	if text == "" && len(parts) == 0 && len(notes) == 0 {
		return m, false, nil
	}
	var lines []string
	for _, l := range append([]string{text}, notes...) {
		if l != "" {
			lines = append(lines, l)
		}
	}
	body := strings.Join(lines, "\n")
	if body == "" {
		body = "(see attachment)"
	}
	if len(parts) > 0 {
		return llm.Message{Role: "user", Content: llm.Parts(append([]llm.Part{{Type: "text", Text: body}}, parts...)...)}, true, nil
	}
	return llm.Message{Role: "user", Content: llm.Text(body)}, true, nil
}

// handle answers one message.
func (w *Worker) handle(msg *telegram.Message) error {
	tg, cfg := w.bot.tg, w.bot.cfg
	conv, err := w.chat.Conversation()
	if err != nil {
		return err
	}
	user, ok, err := w.userMessage(msg, conv)
	if err != nil {
		return err
	}
	if !ok {
		return tg.Send(w.chatID, "I can read text, photos and files.")
	}
	if err := conv.Append(user); err != nil {
		return err
	}
	model := w.model()
	firstNew := conv.Len()
	turn := tools.NewTurn(w.chatID, conv.Workspace(), w.sandboxKey(conv.ID()), func(path, caption string) error {
		return tg.SendFile(w.chatID, path, caption)
	})
	w.setTurn(turn)
	d := startDraft(tg, w.chatID)
	begin := time.Now()
	answer, err := agent.Run(cfg, model, conv, w.bot.tools, turn, nil)
	d.finish()
	w.setTurn(nil)

	reply, outcome, rich := answer, "answered", true
	var llmErr *llm.Error
	switch {
	case err == nil:
		if reply == "" {
			reply = "(empty answer — try again, or /new)"
		}
	case errors.Is(err, llm.ErrCancelled):
		reply, outcome = "Stopped.", "stopped"
	case llm.IsUnreachable(err):
		reply = fmt.Sprintf("Can't reach the model server for %s (%s). Is it running? Send your message again when it is.",
			model.Name, model.BaseURL)
		outcome, rich = "model server unreachable", false
	case errors.As(err, &llmErr):
		reply = fmt.Sprintf("Model error (%s): %s", model.Name, runes.Head(w.bot.redact(err.Error()), 500))
		outcome, rich = "model error", false
		ui.Warning("model error: %v", err)
	default:
		return err
	}
	if rich {
		err = tg.SendRich(w.chatID, reply)
	} else {
		err = tg.Send(w.chatID, reply)
	}
	if err != nil {
		ui.Warning("could not send the answer to %s: %v", w.name, err)
	}
	ui.Info("%s › %s%s in %.0fs (%s%s)", w.name, toolsUsed(conv.Messages()[firstNew:]), outcome,
		time.Since(begin).Seconds(), model.Name, cacheNote(turn))
	return nil
}

// toolsUsed is "calc · " or "web_search ×2, fetch · " for the log line.
func toolsUsed(msgs []llm.Message) string {
	var order []string
	count := map[string]int{}
	for _, m := range msgs {
		for _, c := range m.ToolCalls {
			if count[c.Function.Name] == 0 {
				order = append(order, c.Function.Name)
			}
			count[c.Function.Name]++
		}
	}
	if len(order) == 0 {
		return ""
	}
	for i, name := range order {
		if n := count[name]; n > 1 {
			order[i] = fmt.Sprintf("%s ×%d", name, n)
		}
	}
	return strings.Join(order, ", ") + " · "
}

// cacheNote says how much of what the model read the server took from its cache.
func cacheNote(turn *tools.Turn) string {
	if turn.PromptTokens == 0 {
		return ""
	}
	return fmt.Sprintf(", %d%% of %s tokens cached", turn.CachedTokens*100/turn.PromptTokens, thousands(turn.PromptTokens))
}

// thousands writes 48210 as 48,210.
func thousands(n int) string {
	s := strconv.Itoa(n)
	for i := len(s) - 3; i > 0 && s[i-1] != '-'; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	return s
}

// draft shows, while lobsta works, Telegram's animated thinking block with a timer, as a
// streaming preview (sendRichMessageDraft) with a Stop button. Nothing of the answer is shown
// until it is finished: text the model writes before a tool call can't be told from the
// answer until the step ends. A draft lasts 30 s, so it is resent as the clock moves. If
// Telegram refuses drafts, "typing…" stands in.
type draft struct {
	tg      *telegram.Client
	chatID  int64
	id      int64
	started time.Time
	works   atomic.Bool
	done    chan struct{}
	ended   chan struct{}
}

const draftTick = 2 * time.Second

func newDraft(tg *telegram.Client, chatID int64) *draft {
	d := &draft{tg: tg, chatID: chatID, id: 1 + rand.Int64N(1<<31-1), started: time.Now(),
		done: make(chan struct{}), ended: make(chan struct{})}
	d.works.Store(true)
	return d
}

func startDraft(tg *telegram.Client, chatID int64) *draft {
	d := newDraft(tg, chatID)
	go d.run()
	return d
}

func (d *draft) markdown(now time.Time) string {
	seconds := int(now.Sub(d.started).Seconds())
	clock := fmt.Sprintf("%ds", seconds)
	if seconds >= 60 {
		clock = fmt.Sprintf("%dm %ds", seconds/60, seconds%60)
	}
	return "<tg-thinking>Thinking · " + clock + "</tg-thinking>"
}

// wait waits for d, or until the draft is finished (false).
func (d *draft) wait(t time.Duration) bool {
	timer := time.NewTimer(t)
	defer timer.Stop()
	select {
	case <-d.done:
		return false
	case <-timer.C:
		return true
	}
}

func (d *draft) run() {
	defer close(d.ended)
	shown := false
	for {
		select {
		case <-d.done:
			return
		default:
		}
		if !d.works.Load() {
			d.tg.Quiet("sendChatAction", telegram.P{"chat_id": d.chatID, "action": "typing"})
			if !d.wait(4500 * time.Millisecond) {
				return
			}
			continue
		}
		_, err := d.tg.Call("sendRichMessageDraft", telegram.P{"chat_id": d.chatID, "draft_id": d.id,
			"rich_message": telegram.P{"markdown": d.markdown(time.Now())}, "can_stop": true})
		var te *telegram.Error
		switch {
		case err == nil:
			shown = true
		case errors.As(err, &te) && te.RetryAfter > 0:
			if !d.wait(time.Duration(te.RetryAfter) * time.Second) {
				return
			}
		case !shown: // a later failure passes: the next tick tries again
			ui.Info("Telegram refused a streaming preview (%v); showing typing… instead", err)
			d.works.Store(false)
			continue
		}
		if !d.wait(draftTick) {
			return
		}
	}
}

// finish ends the draft before the answer is sent: no draft may arrive after it (it would
// linger for 30 s).
func (d *draft) finish() {
	close(d.done)
	select {
	case <-d.ended:
	case <-time.After(10 * time.Second):
	}
}
