// Package agent is the agent loop: send the conversation to the model, run the tools it asks
// for, repeat until it answers in plain text (or max_steps is reached). It also keeps the
// conversation within the model's context: the window of messages sent, and compaction.
package agent

import (
	"encoding/base64"
	"errors"
	"fmt"
	"mime"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unicode"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/tools"
)

// SystemPrompt is deliberately short: small models follow ~100-word prompts better than long
// ones, and every rule here competes with the conversation for attention. <home>/system.md
// replaces it.
const SystemPrompt = `You are lobsta, a personal assistant chatting with the user on Telegram. You run on the model {model}. The user's latest message starts with the date and time it was sent: that is now.

{tool_notes}
- If you are unsure or a source fails, say so. Never invent facts, numbers or links.
- Fit the length to the question. Reply in the user's language.
- Telegram shows Markdown, including tables and LaTeX math ($...$, $$...$$).`

// toolNotes: one line per tool, saying when to use it. What each tool does is in its own
// description.
var toolNotes = []struct{ tool, note string }{
	{"web_search", "- Search the web for anything current or checkable, and cite sources as links. fetch reads a page in full. " +
		"Answer from what you know when it doesn't change: explanations, writing, advice."},
	{"calc", "- Use calc for every calculation beyond single-digit arithmetic (percentages, interest, conversions)."},
	{"python", "- Use python for every calculation beyond single-digit arithmetic (percentages, interest, conversions)."},
}

const (
	oldToolResult = 2000 // characters kept from tool results of earlier turns
	imageSize     = 3000 // an image costs the model ~1,000 tokens, whatever its file size
	shortened     = "\n[... shortened ...]"
)

// SystemPromptFor is the system prompt for a model and the enabled tools.
func SystemPromptFor(cfg *config.Config, model *config.Model, set tools.Set) string {
	template := SystemPrompt
	if custom, err := os.ReadFile(filepath.Join(cfg.Home, "system.md")); err == nil {
		template = string(custom)
	}
	var notes []string
	for _, n := range toolNotes {
		if set.Has(n.tool) {
			notes = append(notes, n.note)
		}
	}
	return strings.NewReplacer(
		"{date}", time.Now().Format("Monday, 02 January 2006"), // for system.md files written before the date moved to the message
		"{model}", model.Name,
		"{tool_notes}", strings.Join(notes, "\n"),
	).Replace(template)
}

// SentAt is when a message was sent, as the model sees it: date, time and UTC offset (a zone
// name like CST or IST is ambiguous). The server's timezone: set TZ if it isn't the user's.
func SentAt(t time.Time) string {
	return t.Format("Monday, 02 January 2006, 15:04 ") + "UTC" + t.Format("-07:00")
}

func imagePart(conv *store.Conversation, part llm.Part, current, vision bool) (llm.Part, error) {
	if current && vision {
		path := filepath.Join(conv.Dir, part.Path)
		data, err := os.ReadFile(path)
		if err != nil {
			return llm.Part{}, err
		}
		kind := mime.TypeByExtension(strings.ToLower(filepath.Ext(path)))
		if kind == "" {
			kind = "image/jpeg"
		}
		return llm.Part{Type: "image_url", ImageURL: &llm.ImageURL{
			URL: "data:" + kind + ";base64," + base64.StdEncoding.EncodeToString(data)}}, nil
	}
	note := ""
	if !vision {
		note = " This model cannot see images; say so if the user asks about it."
	}
	return llm.Part{Type: "text", Text: "[image: /workspace/" + strings.TrimPrefix(part.Path, "workspace/") + "]" + note}, nil
}

// closeInterrupted gives every tool call a result before the next non-tool message (a /stop or
// crash can leave calls unanswered; servers reject such histories).
func closeInterrupted(msgs []llm.Message) []llm.Message {
	var out []llm.Message
	var pending []string
	for _, m := range msgs {
		if m.Role == "tool" {
			kept := pending[:0:0]
			for _, p := range pending {
				if p != m.ToolCallID {
					kept = append(kept, p)
				}
			}
			pending = kept
		} else if len(pending) > 0 {
			for _, p := range pending {
				out = append(out, llm.Message{Role: "tool", ToolCallID: p, Content: llm.Text("[interrupted]")})
			}
			pending = nil
		}
		out = append(out, m)
		if m.Role == "assistant" {
			pending = nil
			for _, c := range m.ToolCalls {
				pending = append(pending, c.ID)
			}
		}
	}
	return out
}

// size is roughly how much of the context a message takes, in characters (~3 per token). Text
// is counted as written (not JSON-escaped, which inflates non-Latin scripts) and an image at a
// fixed cost (its base64 data says nothing about its token count).
func size(m llm.Message) int {
	n := 0
	if m.Content.IsList() {
		for _, p := range m.Content.Parts {
			if p.Type == "text" {
				n += runes.Len(p.Text)
			} else {
				n += imageSize
			}
		}
	} else {
		n = runes.Len(m.Content.Text)
	}
	n += runes.Len(m.ReasoningContent)
	for _, c := range m.ToolCalls {
		n += runes.Len(c.Function.Name) + runes.Len(string(c.Function.Arguments))
	}
	return n + 20
}

// budget is how much of the conversation the model gets, in characters: ~60% of its context
// (~3 characters per token), leaving room for tools, thinking and the answer.
func budget(model *config.Model) int { return int(float64(model.Context) * 0.6 * 3) }

// latestSummary is the latest summary of earlier messages, and the index of the first message
// it doesn't cover.
func latestSummary(msgs []llm.Message) (string, int) {
	for i := len(msgs) - 1; i >= 0; i-- {
		if msgs[i].Role == "summary" {
			return msgs[i].Content.Text, msgs[i].From
		}
	}
	return "", 0
}

// shorten cuts a tool result of an earlier turn.
func shorten(m llm.Message) llm.Message {
	if m.Role == "tool" && runes.Len(m.Content.Text) > oldToolResult {
		m.Content = llm.Text(runes.Head(m.Content.Text, oldToolResult) + shortened)
	}
	return m
}

// aged is a message of an earlier turn as it is sent: without its reasoning, tool output
// shortened.
func aged(m llm.Message) llm.Message {
	m.ReasoningContent = ""
	return shorten(m)
}

// prepared is the messages since the latest summary as the model sees them: the current turn's
// images resolved, old tool output shortened, old reasoning dropped, interrupted calls closed.
func prepared(conv *store.Conversation, model *config.Model) ([]llm.Message, error) {
	all := conv.Messages()
	_, from := latestSummary(all)
	var msgs []llm.Message
	for _, m := range all[min(from, len(all)):] {
		if m.Role != "summary" {
			msgs = append(msgs, m)
		}
	}
	lastUser := 0
	for i, m := range msgs {
		if m.Role == "user" {
			lastUser = i
		}
	}
	out := make([]llm.Message, 0, len(msgs))
	for i, m := range msgs {
		if m.Role == "user" && m.Content.IsList() {
			parts := make([]llm.Part, len(m.Content.Parts))
			for j, p := range m.Content.Parts {
				if p.Type == "image_file" {
					var err error
					if p, err = imagePart(conv, p, i == lastUser, model.Vision); err != nil {
						return nil, err
					}
				}
				parts[j] = p
			}
			m.Content = llm.Parts(parts...)
		}
		if i < lastUser {
			m = aged(m)
		}
		out = append(out, m)
	}
	return closeInterrupted(out), nil
}

// Window is the conversation as sent to the model. Compaction normally keeps it within the
// budget; if it doesn't (a failed summary, one very long turn), the oldest turns are dropped
// and then the current turn's oldest tool results shortened.
func Window(conv *store.Conversation, model *config.Model) ([]llm.Message, error) {
	out, err := prepared(conv, model)
	if err != nil {
		return nil, err
	}
	limit := budget(model)
	sizes := make([]int, len(out))
	total := 0
	for i, m := range out {
		sizes[i] = size(m)
		total += sizes[i]
	}
	start := 0
	for total > limit {
		next := -1
		for j := start + 1; j < len(out); j++ {
			if out[j].Role == "user" {
				next = j
				break
			}
		}
		if next < 0 {
			break
		}
		for _, s := range sizes[start:next] {
			total -= s
		}
		start = next
	}
	out = out[start:]
	for i, m := range out {
		if total <= limit {
			break
		}
		if m.Role == "tool" && runes.Len(m.Content.Text) > oldToolResult {
			total -= runes.Len(m.Content.Text) - oldToolResult
			out[i] = shorten(m)
		}
	}
	return out, nil
}

// Messages is a request's messages: the system prompt (with the summary of earlier messages,
// if any) and the conversation's window, its latest user message marked with the time it was
// sent.
func Messages(cfg *config.Config, model *config.Model, conv *store.Conversation, set tools.Set, sent string) ([]llm.Message, error) {
	system := SystemPromptFor(cfg, model, set)
	if summary, _ := latestSummary(conv.Messages()); summary != "" {
		system += "\n\nSummary of the earlier part of this conversation:\n" + summary
	}
	window, err := Window(conv, model)
	if err != nil {
		return nil, err
	}
	return append([]llm.Message{{Role: "system", Content: llm.Text(system)}}, timed(window, sent)...), nil
}

// timed puts the date and time on the latest user message. Not in the system prompt: a clock
// there would change the start of every request, and the server would read the whole
// conversation again each time. Taken once per turn, so the turn's requests share their start
// too.
func timed(msgs []llm.Message, sent string) []llm.Message {
	if sent == "" {
		return msgs
	}
	for i := len(msgs) - 1; i >= 0; i-- {
		m := msgs[i]
		if m.Role != "user" || !m.Content.IsList() && strings.HasPrefix(m.Content.Text, "[system:") {
			continue
		}
		stamp := "[Sent " + sent + "]"
		if m.Content.IsList() {
			m.Content = llm.Parts(append([]llm.Part{{Type: "text", Text: stamp}}, m.Content.Parts...)...)
		} else {
			m.Content = llm.Text(stamp + " " + m.Content.Text)
		}
		msgs[i] = m
		break
	}
	return msgs
}

// SummaryPrompt asks the model for a summary of the earlier part of a conversation.
const SummaryPrompt = `Below is the earlier part of your conversation with the user. Write the summary you will continue the conversation from: who the user is and what they prefer, what they asked, what you found or decided (with the numbers, names and source links that matter), files in /workspace, and anything still open. Long messages are abbreviated in this transcript, marked "[rest omitted here]"; they were complete, so don't note them as cut off. Plain text, at most 400 words, in the conversation's language.`

const keepRecent = 0.25 // share of the budget kept word for word when compacting: the latest turns

// transcript is messages as plain text for the summary request. If that is longer than limit,
// the assistant's answers and tool results are shortened, never dropped: the user's own
// messages carry what must be remembered.
func transcript(msgs []llm.Message, limit int) string {
	cut := func(s string, n int) string {
		if runes.Len(s) <= n {
			return s
		}
		return runes.Head(s, n) + " [rest omitted here]"
	}
	text := func(m llm.Message, max int) string {
		content := m.Content.Text
		if m.Content.IsList() {
			var parts []string
			for _, p := range m.Content.Parts {
				if p.Type == "text" {
					parts = append(parts, p.Text)
				} else {
					parts = append(parts, "[image "+p.Path+"]")
				}
			}
			content = strings.Join(parts, " ")
		}
		switch m.Role {
		case "user":
			return "User: " + cut(content, 4000)
		case "tool":
			return "[tool result] " + cut(content, max/4)
		}
		var calls []string
		for _, c := range m.ToolCalls {
			calls = append(calls, runes.Head(c.Function.Name+" "+string(c.Function.Arguments), 200))
		}
		used := ""
		if len(calls) > 0 {
			used = " [used " + strings.Join(calls, ", ") + "]"
		}
		return "Assistant: " + cut(content, max) + used
	}
	var out string
	for _, max := range []int{4000, 1500, 600, 200} {
		var texts []string
		for _, m := range msgs {
			t := text(m, max)
			if s := strings.TrimSpace(t); s != "User:" && s != "Assistant:" && s != "[tool result]" {
				texts = append(texts, t)
			}
		}
		if out = strings.Join(texts, "\n\n"); runes.Len(out) <= limit {
			break
		}
	}
	return runes.Tail(out, limit) // shorter only if the user's messages alone don't fit
}

// compact summarizes all but the conversation's latest turns, when the conversation since the
// latest summary no longer fits the budget; the summary is stored in the history (nothing is
// deleted). A small context keeps a local model accurate and fast, and since this happens once
// per budget's worth of conversation, the server can reuse its cache in between. A failed
// summary is no error: the window's trimming still keeps requests within the context.
func compact(model *config.Model, conv *store.Conversation, turn *tools.Turn) (bool, error) {
	limit := budget(model)
	window, err := prepared(conv, model)
	if err != nil {
		return false, err
	}
	total := 0
	for _, m := range window {
		total += size(m)
	}
	if total <= limit {
		return false, nil
	}
	msgs := conv.Messages()
	oldSummary, start := latestSummary(msgs)
	var users []int
	for i := start; i < len(msgs); i++ {
		if msgs[i].Role == "user" {
			users = append(users, i)
		}
	}
	if len(users) < 2 {
		return false, nil // only the current turn: nothing earlier to summarize
	}
	sizeOf := func(from, to int, as func(llm.Message) llm.Message) int {
		n := 0
		for _, m := range msgs[from:to] {
			if m.Role != "summary" {
				n += size(as(m))
			}
		}
		return n
	}
	keep := users[len(users)-1]
	tail := sizeOf(keep, len(msgs), func(m llm.Message) llm.Message { return m })
	for k := len(users) - 2; k >= 0; k-- {
		tail += sizeOf(users[k], users[k+1], aged) // as sent
		if float64(tail) > float64(limit)*keepRecent {
			break
		}
		keep = users[k]
	}
	var older []llm.Message
	for _, m := range msgs[start:keep] {
		if m.Role != "summary" {
			older = append(older, m)
		}
	}
	if len(older) == 0 {
		return false, nil
	}
	prompt := SummaryPrompt
	if oldSummary != "" {
		prompt += "\n\nSummary of what came before:\n" + oldSummary
	}
	// no tools and a short answer: this request may use ~75% of the context (the rest: thinking)
	prompt += "\n\nConversation:\n" + transcript(older, int(float64(model.Context)*0.75*3))
	reply, err := llm.Chat(turn.Context(), model, []llm.Message{{Role: "user", Content: llm.Text(prompt)}}, nil, nil)
	if errors.Is(err, llm.ErrCancelled) {
		return false, err
	}
	if err != nil {
		return false, nil
	}
	text := strings.TrimSpace(reply.Message.Content.String())
	if text == "" {
		return false, nil
	}
	return true, conv.Append(llm.Message{Role: "summary", Content: llm.Text(text), From: keep})
}

// Run answers the conversation's latest user message and returns the answer's text. Replies
// are always streamed (no read timeout while the model thinks); onDelta, if given, gets them as
// they're written (see llm.Chat). Stopping the turn returns llm.ErrCancelled.
func Run(cfg *config.Config, model *config.Model, conv *store.Conversation, set tools.Set, turn *tools.Turn,
	onDelta func(kind, text string)) (string, error) {
	if onDelta == nil {
		onDelta = func(string, string) {}
	}
	schemas := set.Schemas()
	sent := SentAt(time.Now())
	if _, err := compact(model, conv, turn); err != nil {
		return "", err
	}
	ask := func(schemas []llm.ToolSchema) (llm.Reply, error) {
		if turn.Stopped() {
			return llm.Reply{}, llm.ErrCancelled
		}
		msgs, err := Messages(cfg, model, conv, set, sent)
		if err != nil {
			return llm.Reply{}, err
		}
		reply, err := llm.Chat(turn.Context(), model, msgs, schemas, onDelta)
		turn.PromptTokens += reply.Usage.Prompt
		turn.CachedTokens += reply.Usage.Cached
		return reply, err
	}
	seen := map[string]int{} // identical calls in this turn: small models can loop on them
	for step := 0; step < cfg.MaxSteps; step++ {
		reply, err := ask(schemas)
		if err != nil {
			return "", err
		}
		message := llm.Message{Role: "assistant", Content: llm.Text(reply.Message.Content.String()),
			ReasoningContent: reply.Message.ReasoningContent}
		for n, c := range reply.Message.ToolCalls {
			id, args := c.ID, c.Function.Arguments
			if id == "" {
				id = fmt.Sprintf("call_%d_%d", step, n)
			}
			if args == "" {
				args = "{}"
			}
			message.ToolCalls = append(message.ToolCalls, llm.ToolCall{ID: id, Type: "function",
				Function: llm.FunctionCall{Name: c.Function.Name, Arguments: args}})
		}
		if err := conv.Append(message); err != nil {
			return "", err
		}
		if len(message.ToolCalls) == 0 {
			return strings.TrimSpace(message.Content.Text), nil
		}
		for _, call := range message.ToolCalls {
			if turn.Stopped() {
				return "", llm.ErrCancelled
			}
			name, raw := call.Function.Name, string(call.Function.Arguments)
			key := name + ":" + raw
			seen[key]++
			result := "Error: you already made this exact call in this turn; use its result, try something different, or answer."
			if seen[key] == 1 {
				result = tools.Call(set, name, raw, turn)
			}
			if err := conv.Append(llm.Message{Role: "tool", ToolCallID: call.ID, Content: llm.Text(result)}); err != nil {
				return "", err
			}
		}
	}
	if err := conv.Append(llm.Message{Role: "user", Content: llm.Text("[system: step limit reached; summarize what you found so far]")}); err != nil {
		return "", err
	}
	reply, err := ask(nil)
	if err != nil {
		return "", err
	}
	answer := reply.Message.Content.String()
	if err := conv.Append(llm.Message{Role: "assistant", Content: llm.Text(answer)}); err != nil {
		return "", err
	}
	return strings.TrimSpace(answer), nil
}

// SaveUpload stores a file the user sent in the workspace without overwriting another; it
// returns the file's path.
func SaveUpload(conv *store.Conversation, name string, data []byte) (string, error) {
	base := filepath.Base(name)
	if base == "." || base == "/" {
		base = ""
	}
	safe := strings.TrimSpace(strings.Map(func(r rune) rune {
		if unicode.IsLetter(r) || unicode.IsNumber(r) || strings.ContainsRune("._- ", r) {
			return r
		}
		return '_'
	}, base))
	if safe == "" {
		safe = "file"
	}
	stem, ext := safe, ""
	if i := strings.LastIndexByte(safe, '.'); i > 0 && i < len(safe)-1 {
		stem, ext = safe[:i], safe[i:]
	}
	path := filepath.Join(conv.Workspace(), safe)
	for n := 1; ; n++ {
		f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o644)
		if errors.Is(err, os.ErrExist) {
			path = filepath.Join(conv.Workspace(), fmt.Sprintf("%s-%d%s", stem, n, ext))
			continue
		}
		if err != nil {
			return "", err
		}
		_, err = f.Write(data)
		if closeErr := f.Close(); err == nil {
			err = closeErr
		}
		return path, err
	}
}
