// Package tools holds the tools the model can call: web_search and fetch (Exa), python and
// send_file (a Podman sandbox), or calc without a sandbox. Each tool is a JSON schema for the
// model and a function that returns text.
package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"strconv"
	"strings"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/runes"
)

// MaxResult is how many characters of a tool's output the model gets (small models drown in more).
const MaxResult = 6000

// Turn is what a tool may use while lobsta handles one message.
type Turn struct {
	ChatID     int64
	Workspace  string // the conversation's workspace folder (/workspace in the sandbox)
	SandboxKey string // names the conversation's container
	SendFile   func(path, caption string) error

	PromptTokens int // read by the model in this turn, as the server reports it
	CachedTokens int // of those, reused from the server's cache instead of read again

	ctx    context.Context
	cancel context.CancelFunc
}

// NewTurn starts a turn; Stop ends whatever it is doing.
func NewTurn(chatID int64, workspace, sandboxKey string, sendFile func(path, caption string) error) *Turn {
	if sendFile == nil {
		sendFile = func(string, string) error { return nil }
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &Turn{ChatID: chatID, Workspace: workspace, SandboxKey: sandboxKey, SendFile: sendFile, ctx: ctx, cancel: cancel}
}

// Context is cancelled when the turn is stopped.
func (t *Turn) Context() context.Context { return t.ctx }

// Stopped tells whether Stop was called.
func (t *Turn) Stopped() bool { return t.ctx.Err() != nil }

// Stop cancels the turn: its model request, and code running in the sandbox.
func (t *Turn) Stop() { t.cancel() }

// Tool is one tool: its schema for the model and what it does.
type Tool struct {
	Name        string
	Description string
	Parameters  string // JSON schema; written out by hand to keep its key order
	Run         func(args map[string]any, turn *Turn) (string, error)
}

// Schema is how the tool is described to the model.
func (t Tool) Schema() llm.ToolSchema {
	return llm.ToolSchema{Type: "function", Function: llm.FunctionSchema{
		Name: t.Name, Description: t.Description, Parameters: json.RawMessage(t.Parameters)}}
}

// Set is the enabled tools, in order.
type Set []Tool

// Get is the tool called name.
func (s Set) Get(name string) (Tool, bool) {
	for _, t := range s {
		if t.Name == name {
			return t, true
		}
	}
	return Tool{}, false
}

// Has tells whether a tool called name is enabled.
func (s Set) Has(name string) bool {
	_, ok := s.Get(name)
	return ok
}

// Names lists the tools' names.
func (s Set) Names() []string {
	names := make([]string, len(s))
	for i, t := range s {
		names[i] = t.Name
	}
	return names
}

// Schemas describes every tool to the model.
func (s Set) Schemas() []llm.ToolSchema {
	out := make([]llm.ToolSchema, len(s))
	for i, t := range s {
		out[i] = t.Schema()
	}
	return out
}

// Build is the tools the configuration enables, deliberately few and non-overlapping: small
// models choose worse as the tool list grows. With the sandbox (box, nil if it can't be used),
// python covers arithmetic; without it, calc does.
func Build(cfg *config.Config, box *Sandbox) Set {
	var set Set
	if cfg.Search.Provider != "none" {
		set = append(set, NewWeb(cfg.Search.ExaAPIKey).Tools()...)
	}
	if cfg.Sandbox.Enabled && box != nil {
		set = append(set, box.Tools()...)
	} else {
		set = append(set, Calc())
	}
	return set
}

// Clip keeps the head and tail of long output; hint says how to get the rest.
func Clip(text string, limit int, hint string) string {
	n := runes.Len(text)
	if n <= limit {
		return text
	}
	if hint != "" {
		hint = "; " + hint
	}
	half := limit / 2
	return fmt.Sprintf("%s\n\n[... %d characters omitted%s ...]\n\n%s", runes.Head(text, half), n-limit, hint,
		runes.Tail(text, half))
}

// Call runs a tool call. Whatever goes wrong is told to the model as text: a tool failure is
// information for it, not a crash.
func Call(set Set, name, rawArgs string, turn *Turn) (result string) {
	tool, ok := set.Get(name)
	if !ok {
		return fmt.Sprintf("Error: unknown tool '%s'. Available: %s", name, strings.Join(set.Names(), ", "))
	}
	if strings.TrimSpace(rawArgs) == "" {
		rawArgs = "{}"
	}
	var args map[string]any
	if err := json.Unmarshal([]byte(rawArgs), &args); err != nil || args == nil {
		problem := "arguments must be a JSON object"
		if err != nil {
			problem = err.Error()
		}
		return fmt.Sprintf("Error: invalid arguments for %s: %s", name, problem)
	}
	defer func() {
		if r := recover(); r != nil {
			result = fmt.Sprintf("Error: %v", r)
		}
	}()
	out, err := tool.Run(args, turn)
	if err != nil {
		return "Error: " + err.Error()
	}
	return Clip(out, MaxResult, "")
}

// str is a text argument ("" if absent).
func str(args map[string]any, key string) string {
	switch v := args[key].(type) {
	case nil:
		return ""
	case string:
		return v
	case float64:
		return strconv.FormatFloat(v, 'f', -1, 64)
	default:
		data, _ := json.Marshal(v)
		return string(data)
	}
}

// integer is a whole-number argument, or def if it's absent.
func integer(args map[string]any, key string, def int) (int, error) {
	switch v := args[key].(type) {
	case nil:
		return def, nil
	case float64:
		if math.IsNaN(v) || math.IsInf(v, 0) {
			return 0, fmt.Errorf("%s must be a whole number", key)
		}
		return int(v), nil
	case string:
		n, err := strconv.Atoi(strings.TrimSpace(v))
		if err != nil {
			return 0, fmt.Errorf("%s must be a whole number", key)
		}
		return n, nil
	}
	return 0, fmt.Errorf("%s must be a whole number", key)
}
