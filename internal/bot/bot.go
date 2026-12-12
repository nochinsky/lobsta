// Package bot is the Telegram bot: one long-polling loop, one goroutine per chat.
//
// Only paired users in private chats are answered; other senders are ignored. Commands and
// button taps are handled at once (so /stop works mid-answer); messages are queued per chat,
// in order.
package bot

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/nochinsky/lobsta/internal/access"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/telegram"
	"github.com/nochinsky/lobsta/internal/tools"
	"github.com/nochinsky/lobsta/internal/ui"
	"github.com/nochinsky/lobsta/internal/update"
	"github.com/nochinsky/lobsta/internal/version"
)

var commands = []struct{ command, description string }{
	{"new", "New conversation"}, {"sessions", "Earlier conversations"}, {"model", "Switch model"},
	{"stop", "Stop the answer"}, {"status", "Status"}, {"deleteall", "Delete all conversations"}, {"help", "Help"},
}

const helpText = `lobsta %s

Send text, photos or files.%s

/new – new conversation
/sessions – continue an earlier one
/model – switch model
/stop – stop the current answer
/status – what's going on
/deleteall – delete all conversations and their files`

// ErrConflict: another program polls the same bot token (Telegram allows one).
var ErrConflict = errors.New("Another program is using this bot token right now (another lobsta?). " +
	"Stop it, then start lobsta again.")

// Bot answers Telegram messages.
type Bot struct {
	cfg    *config.Config
	tg     *telegram.Client
	tools  tools.Set
	box    *tools.Sandbox // nil without a usable sandbox
	access *access.Access

	mu      sync.Mutex
	workers map[int64]*Worker
}

// New makes a bot; box is the sandbox, or nil if it can't be used.
func New(cfg *config.Config, tg *telegram.Client, box *tools.Sandbox) *Bot {
	return &Bot{cfg: cfg, tg: tg, tools: tools.Build(cfg, box), box: box, access: access.New(cfg.Home),
		workers: map[int64]*Worker{}}
}

// redact hides every secret in text meant for a reply.
func (b *Bot) redact(text string) string {
	for _, s := range b.cfg.Secrets() {
		text = strings.ReplaceAll(text, s, "<redacted>")
	}
	return text
}

func (b *Bot) worker(chatID int64, name string) (*Worker, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if w := b.workers[chatID]; w != nil {
		return w, nil
	}
	chat, err := store.OpenChat(filepath.Join(b.cfg.Home, "chats"), chatID)
	if err != nil {
		return nil, err
	}
	if name == "" {
		name = strconv.FormatInt(chatID, 10)
	}
	w := &Worker{bot: b, chatID: chatID, name: name, chat: chat, inbox: newQueue()}
	b.workers[chatID] = w
	go w.run()
	return w, nil
}

func (b *Bot) existingWorker(chatID int64) *Worker {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.workers[chatID]
}

func (b *Bot) help() string {
	var can []string
	if b.tools.Has("web_search") {
		can = append(can, "search the web")
	}
	if b.tools.Has("python") {
		can = append(can, "run Python for exact maths, files and charts")
	}
	extra := ""
	if len(can) > 0 {
		extra = " I can " + strings.Join(can, " and ") + "."
	}
	return fmt.Sprintf(helpText, version.Version, extra)
}

type button struct{ label, data string }

func (b *Bot) buttons(chatID int64, text string, rows [][]button) error {
	keyboard := make([][]telegram.Button, len(rows))
	for i, row := range rows {
		for _, bt := range row {
			keyboard[i] = append(keyboard[i], telegram.Button{Text: runes.Head(bt.label, 64), CallbackData: bt.data})
		}
	}
	_, err := b.tg.Call("sendMessage", telegram.P{"chat_id": chatID, "text": text,
		"reply_markup": map[string]any{"inline_keyboard": keyboard}})
	return err
}

func plural(n int, word string) string {
	if n == 1 {
		return fmt.Sprintf("%d %s", n, word)
	}
	return fmt.Sprintf("%d %ss", n, word)
}

// when is "Dec 5, 14:02" for a conversation id (YYYYmmdd-HHMMSS).
func when(id string) string {
	t, err := time.ParseInLocation("20060102-150405", id, time.Local)
	if err != nil {
		return id
	}
	return t.Format("Jan 2, 15:04")
}

// command handles a /command at once, in the polling goroutine.
func (b *Bot) command(chatID int64, text string, w *Worker) error {
	cmd, arg, _ := strings.Cut(text, " ")
	cmd, _, _ = strings.Cut(cmd, "@")
	cmd, arg = strings.ToLower(cmd), strings.TrimSpace(arg)
	switch cmd {
	case "/start", "/help":
		return b.tg.Send(chatID, b.help())
	case "/new":
		w.stop()
		w.inbox.push(job{action: "new"})
		return nil
	case "/stop":
		if w.stop() {
			return b.tg.Send(chatID, "Stopping…")
		}
		return b.tg.Send(chatID, "Nothing is running.")
	case "/sessions":
		conv, err := w.chat.Conversation()
		if err != nil {
			return err
		}
		items := w.chat.Conversations(8)
		if len(items) == 0 {
			return b.tg.Send(chatID, "No earlier conversations yet.")
		}
		var rows [][]button
		for _, s := range items {
			label := when(s.ID) + " · " + runes.Head(s.Title, 40)
			if s.ID == conv.ID() {
				label += " (current)"
			}
			rows = append(rows, []button{{label, "s:" + s.ID}})
		}
		return b.buttons(chatID, "Your conversations (newest first). Tap one to continue it:", rows)
	case "/deleteall":
		n := len(w.chat.Conversations(1 << 30))
		if n == 0 {
			return b.tg.Send(chatID, "There are no conversations to delete.")
		}
		return b.buttons(chatID, fmt.Sprintf("Delete all %s and their files? This can't be undone.", plural(n, "conversation")),
			[][]button{{{"Delete all", "D"}, {"Keep", "k"}}})
	case "/model":
		current := w.model().Name
		var rows [][]button
		for i, name := range b.cfg.ModelNames() {
			if name == current {
				name += " (current)"
			}
			rows = append(rows, []button{{name, "m:" + strconv.Itoa(i)}})
		}
		return b.buttons(chatID, "Model: "+current+". Switch to:", rows)
	case "/status":
		status, err := b.status(w)
		if err != nil {
			return err
		}
		return b.tg.Send(chatID, status)
	case "/pair":
		if strings.EqualFold(arg, "new") {
			code, err := b.access.NewCode()
			if err != nil {
				return err
			}
			return b.tg.Send(chatID, fmt.Sprintf("One-time code for another account: `%s`\nSend `/pair %s` from that account.", code, code))
		}
		return b.tg.Send(chatID, "This account is already paired.")
	}
	return b.tg.Send(chatID, b.help())
}

func (b *Bot) status(w *Worker) (string, error) {
	model := w.model()
	conv, err := w.chat.Conversation()
	if err != nil {
		return "", err
	}
	server := "not reachable"
	if state, ids := llm.Probe(model.BaseURL, model.APIKey, 4*time.Second); state == "ok" {
		server = "reachable, but it doesn't list this model"
		for _, id := range ids {
			if id == model.Model {
				server = "reachable"
			}
		}
	}
	files := 0
	filepath.WalkDir(conv.Workspace(), func(_ string, d os.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() {
			files++
		}
		return nil
	})
	title := "new"
	if conv.Len() > 0 {
		title = runes.Head(w.chat.Title(conv.ID()), 60)
	}
	state := "Idle."
	if w.busy() {
		state = "Working on a reply."
	}
	lines := []string{
		"lobsta " + version.Version,
		"Model: **" + model.Name + "**",
		fmt.Sprintf("Server: %s (%s)", server, model.BaseURL),
		fmt.Sprintf("Conversation: %s · %d messages · %d files", title, conv.Len(), files),
		"Tools: " + strings.Join(b.tools.Names(), ", "),
		state,
	}
	if newer := update.Available(b.cfg.Home, 0, true); newer != "" {
		lines = append(lines, fmt.Sprintf("Update: lobsta %s is out. On your computer: stop lobsta, run `%s`, start it again.",
			newer, update.Command))
	}
	return strings.Join(lines, "\n"), nil
}

// callback handles a button tap.
func (b *Bot) callback(cb *telegram.CallbackQuery, w *Worker) error {
	chatID := cb.Message.Chat.ID
	kind, value, _ := strings.Cut(cb.Data, ":")
	note := ""
	switch kind {
	case "s":
		w.stop()
		w.inbox.push(job{action: "switch", id: value})
	case "D":
		w.stop()
		w.inbox.push(job{action: "delete all"})
	case "m":
		names := b.cfg.ModelNames()
		if i, err := strconv.Atoi(value); err == nil && i >= 0 && i < len(names) {
			if err := w.chat.SetModel(names[i]); err != nil {
				return err
			}
			note = "Model: " + names[i]
		}
	}
	answer := telegram.P{"callback_query_id": cb.ID}
	if note != "" {
		answer["text"] = note
	}
	b.tg.Quiet("answerCallbackQuery", answer)
	if note != "" { // replace the buttons with the choice
		b.tg.Quiet("editMessageText", telegram.P{"chat_id": chatID, "message_id": cb.Message.MessageID, "text": note})
	} else if kind == "s" || kind == "D" || kind == "k" {
		b.tg.Quiet("deleteMessage", telegram.P{"chat_id": chatID, "message_id": cb.Message.MessageID})
	}
	return nil
}

// Update handles one update from Telegram; allowed is the set of paired user IDs.
func (b *Bot) Update(u telegram.Update, allowed map[string]bool) error {
	if stopped := u.StoppedMessageGeneration; stopped != nil { // the Stop button on a streaming answer
		if stopped.Chat != nil && allowed[strconv.FormatInt(stopped.Chat.ID, 10)] { // private chats: chat id = user id
			if w := b.existingWorker(stopped.Chat.ID); w != nil {
				w.stop()
			}
		}
		return nil
	}
	cb := u.CallbackQuery
	msg, sender := u.Message, (*telegram.User)(nil)
	if cb != nil {
		msg, sender = cb.Message, cb.From
	} else if msg != nil {
		sender = msg.From
	}
	if msg == nil || sender == nil || msg.Chat == nil || msg.Chat.Type != "private" {
		return nil
	}
	chatID, userID := msg.Chat.ID, strconv.FormatInt(sender.ID, 10)
	text := ""
	if cb == nil {
		text = strings.TrimSpace(msg.Text)
	}
	if !allowed[userID] {
		if strings.HasPrefix(strings.ToLower(text), "/pair") {
			_, attempt, _ := strings.Cut(text, " ")
			result, err := b.access.Pair(userID, attempt)
			if err != nil {
				return err
			}
			ui.Info("pairing attempt by Telegram user %s: %s", userID, result)
			if result == access.Paired {
				return b.tg.Send(chatID, "Paired.\n\n"+b.help())
			}
		} else {
			ui.Info("ignored a message from unpaired Telegram user %s", userID)
		}
		return nil
	}
	name := sender.FirstName
	if name == "" {
		name = sender.Username
	}
	if name == "" {
		name = userID
	}
	w, err := b.worker(chatID, name)
	if err != nil {
		return err
	}
	switch {
	case cb != nil:
		return b.callback(cb, w)
	case strings.HasPrefix(text, "/"):
		return b.command(chatID, text, w)
	}
	w.inbox.push(job{msg: msg})
	return nil
}

// Run polls Telegram until ctx is cancelled (nil) or another program takes over the token
// (ErrConflict).
func (b *Bot) Run(ctx context.Context) error {
	var list []map[string]string
	for _, c := range commands {
		list = append(list, map[string]string{"command": c.command, "description": c.description})
	}
	b.tg.Quiet("setMyCommands", telegram.P{"commands": list})
	go b.checkForUpdates(ctx)
	if b.box != nil && b.tools.Has("python") {
		go b.janitor(ctx)
	}
	offset, backoff := int64(0), time.Second
	for {
		raw, err := b.tg.CallContext(ctx, "getUpdates", telegram.P{"timeout": 50, "offset": offset,
			"allowed_updates": []string{"message", "callback_query", "stopped_message_generation"}}, 70*time.Second)
		if ctx.Err() != nil {
			return nil
		}
		if err != nil {
			if strings.Contains(strings.ToLower(err.Error()), "conflict") {
				return ErrConflict
			}
			ui.Warning("Telegram: %s (retrying)", b.redact(err.Error()))
			wait := backoff
			var te *telegram.Error
			if errors.As(err, &te) && te.RetryAfter > 0 {
				wait = time.Duration(te.RetryAfter) * time.Second
			}
			select {
			case <-ctx.Done():
				return nil
			case <-time.After(wait):
			}
			backoff = min(backoff*2, time.Minute)
			continue
		}
		backoff = time.Second
		var updates []telegram.Update
		if err := json.Unmarshal(raw, &updates); err != nil {
			ui.Warning("Telegram sent updates lobsta can't read: %v", err)
			continue
		}
		allowed := b.access.Allowed()
		for _, u := range updates {
			offset = u.UpdateID + 1
			b.safely("update failed", func() error { return b.Update(u, allowed) })
		}
	}
}

// safely runs f, logging its error or panic instead of stopping the bot.
func (b *Bot) safely(what string, f func() error) (failed bool) {
	defer func() {
		if r := recover(); r != nil {
			ui.Error("%s: %v", what, r)
			failed = true
		}
	}()
	if err := f(); err != nil {
		ui.Error("%s: %s", what, b.redact(err.Error()))
		return true
	}
	return false
}

// janitor removes idle sandbox containers.
func (b *Bot) janitor(ctx context.Context) {
	tick := time.NewTicker(time.Minute)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
			b.safely("sandbox cleanup failed", func() error { b.box.RemoveIdle(); return nil })
		}
	}
}

// checkForUpdates looks once a day, for /status and the log (lobsta can run for weeks).
func (b *Bot) checkForUpdates(ctx context.Context) {
	for {
		if newer := update.Available(b.cfg.Home, 3*time.Second, false); newer != "" {
			ui.Info("lobsta %s is out: stop lobsta, run  %s, start it again", newer, update.Command)
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(update.Day):
		}
	}
}
