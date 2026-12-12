package llm

import (
	"bytes"
	"encoding/json"
	"strings"
)

// Message is one message of a conversation, in the OpenAI chat format (as history.jsonl
// stores it). Role "summary" is lobsta's own: a summary of the messages before From.
type Message struct {
	Role             string     `json:"role"`
	Content          Content    `json:"content"`
	ReasoningContent string     `json:"reasoning_content,omitempty"`
	ToolCalls        []ToolCall `json:"tool_calls,omitempty"`
	ToolCallID       string     `json:"tool_call_id,omitempty"`
	From             int        `json:"from,omitempty"`
}

// Content is a message's text, or a list of parts (text and images).
type Content struct {
	Text  string
	Parts []Part // not nil: the content is a list
}

// Text is content of plain text.
func Text(s string) Content { return Content{Text: s} }

// Parts is content made of parts.
func Parts(parts ...Part) Content {
	if parts == nil {
		parts = []Part{}
	}
	return Content{Parts: parts}
}

// IsList tells whether the content is a list of parts.
func (c Content) IsList() bool { return c.Parts != nil }

// String is the content's text: the text itself, or its text parts joined by spaces.
func (c Content) String() string {
	if !c.IsList() {
		return c.Text
	}
	var texts []string
	for _, p := range c.Parts {
		if p.Type == "text" {
			texts = append(texts, p.Text)
		}
	}
	return strings.Join(texts, " ")
}

func (c Content) MarshalJSON() ([]byte, error) {
	if c.IsList() {
		return Marshal(c.Parts)
	}
	return Marshal(c.Text)
}

func (c *Content) UnmarshalJSON(data []byte) error {
	*c = Content{}
	switch data = bytes.TrimSpace(data); {
	case bytes.Equal(data, []byte("null")):
		return nil
	case len(data) > 0 && data[0] == '[':
		c.Parts = []Part{}
		return json.Unmarshal(data, &c.Parts)
	default:
		return json.Unmarshal(data, &c.Text)
	}
}

// Part is one part of a message's content.
//
//	{"type": "text", "text": ...}
//	{"type": "image_file", "path": "workspace/photo.jpg"}   (lobsta's: a file in the conversation)
//	{"type": "image_url", "image_url": {"url": "data:..."}}  (as sent to the model)
type Part struct {
	Type     string    `json:"type"`
	Text     string    `json:"text,omitempty"`
	Path     string    `json:"path,omitempty"`
	ImageURL *ImageURL `json:"image_url,omitempty"`
}

type ImageURL struct {
	URL string `json:"url"`
}

// ToolCall is a call the model asked for.
type ToolCall struct {
	ID       string       `json:"id"`
	Type     string       `json:"type"`
	Function FunctionCall `json:"function"`
}

type FunctionCall struct {
	Name      string    `json:"name"`
	Arguments Arguments `json:"arguments"`
}

// Arguments are a tool call's arguments as JSON text. Some servers send them as an object
// instead of a string; they are kept as that object's JSON.
type Arguments string

func (a *Arguments) UnmarshalJSON(data []byte) error {
	data = bytes.TrimSpace(data)
	switch {
	case bytes.Equal(data, []byte("null")):
		*a = ""
	case len(data) > 0 && data[0] == '"':
		var s string
		if err := json.Unmarshal(data, &s); err != nil {
			return err
		}
		*a = Arguments(s)
	default:
		*a = Arguments(data)
	}
	return nil
}

// ToolSchema describes a tool to the model.
type ToolSchema struct {
	Type     string         `json:"type"`
	Function FunctionSchema `json:"function"`
}

type FunctionSchema struct {
	Name        string          `json:"name"`
	Description string          `json:"description"`
	Parameters  json.RawMessage `json:"parameters"`
}

// Marshal is json.Marshal without escaping <, > and & (the text is not HTML).
func Marshal(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n")), nil
}
