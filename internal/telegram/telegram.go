// Package telegram is a Bot API client over HTTPS: long polling, so nothing listens for
// incoming connections.
package telegram

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"mime/multipart"
	"net/http"
	"net/textproto"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/nochinsky/lobsta/internal/version"
)

// RichLimit: rich messages hold 32,768 characters; leave room for Telegram's own counting.
const RichLimit = 30000

// Error is a failed Bot API call. RetryAfter: Telegram's flood limit, in seconds. Network: the
// call didn't get through (or Telegram itself failed), so trying again may work.
type Error struct {
	Msg        string
	RetryAfter int
	Network    bool
}

func (e *Error) Error() string { return e.Msg }

// IsNetwork tells whether err is a Telegram error worth trying again.
func IsNetwork(err error) bool {
	var e *Error
	return errors.As(err, &e) && e.Network
}

// P are a method's parameters.
type P = map[string]any

// Client calls the Bot API with one bot's token.
type Client struct {
	api, files string
	http       *http.Client
	// Retry is how long Deliver waits between tries of a message through network trouble.
	Retry []time.Duration
}

// New is a client for the real Bot API.
func New(token string) *Client { return NewAt("https://api.telegram.org", token) }

// NewAt is a client for a Bot API server at base (tests use a fake one).
func NewAt(base, token string) *Client {
	base = strings.TrimRight(base, "/")
	return &Client{
		api:   base + "/bot" + token + "/",
		files: base + "/file/bot" + token + "/",
		http:  &http.Client{},
		Retry: []time.Duration{2 * time.Second, 5 * time.Second, 15 * time.Second, 30 * time.Second},
	}
}

// Call calls a Bot API method and returns its result.
func (c *Client) Call(method string, params P) (json.RawMessage, error) {
	return c.CallContext(context.Background(), method, params, 30*time.Second)
}

// CallContext is Call with a context and an HTTP timeout (Telegram has its own "timeout"
// parameter, for long polling).
func (c *Client) CallContext(ctx context.Context, method string, params P, timeout time.Duration) (json.RawMessage, error) {
	if params == nil {
		params = P{}
	}
	body, err := json.Marshal(params)
	if err != nil {
		return nil, err
	}
	return c.send(ctx, method, "application/json", body, timeout)
}

func (c *Client) send(ctx context.Context, method, contentType string, body []byte, timeout time.Duration) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.api+method, bytes.NewReader(body))
	if err != nil {
		return nil, &Error{Msg: "bad request: " + err.Error()}
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("User-Agent", version.UserAgent())
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, networkError(err)
	}
	defer resp.Body.Close()
	var data struct {
		OK          bool            `json:"ok"`
		Result      json.RawMessage `json:"result"`
		Description string          `json:"description"`
		Parameters  struct {
			RetryAfter int `json:"retry_after"`
		} `json:"parameters"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
		if resp.StatusCode >= 500 { // Telegram's own trouble: passes, like a network error
			return nil, &Error{Msg: fmt.Sprintf("HTTP %d", resp.StatusCode), Network: true}
		}
		if resp.StatusCode >= 400 {
			return nil, &Error{Msg: fmt.Sprintf("HTTP %d", resp.StatusCode)}
		}
		return nil, networkError(err)
	}
	if !data.OK {
		description := data.Description
		if description == "" {
			description = "Telegram error"
		}
		return nil, &Error{Msg: description, RetryAfter: data.Parameters.RetryAfter}
	}
	return data.Result, nil
}

// networkError explains a failed connection without its URL, which holds the bot's token.
func networkError(err error) error {
	var uerr *url.Error
	if errors.As(err, &uerr) {
		err = uerr.Err
	}
	return &Error{Msg: "network: " + err.Error(), Network: true}
}

// Upload sends a file with a multipart method (sendPhoto, sendDocument).
func (c *Client) Upload(method, field, path string, params P) (json.RawMessage, error) {
	file, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var body bytes.Buffer
	w := multipart.NewWriter(&body)
	for k, v := range params {
		w.WriteField(k, fmt.Sprint(v))
	}
	kind := mime.TypeByExtension(strings.ToLower(filepath.Ext(path)))
	if kind == "" {
		kind = "application/octet-stream"
	}
	safe := strings.NewReplacer(`"`, "_", "\r", "_", "\n", "_", `\`, "_").Replace(filepath.Base(path))
	h := textproto.MIMEHeader{}
	h.Set("Content-Disposition", fmt.Sprintf(`form-data; name="%s"; filename="%s"`, field, safe))
	h.Set("Content-Type", kind)
	part, err := w.CreatePart(h)
	if err != nil {
		return nil, err
	}
	part.Write(file)
	if err := w.Close(); err != nil {
		return nil, err
	}
	return c.send(context.Background(), method, w.FormDataContentType(), body.Bytes(), 300*time.Second)
}

// Download fetches a file someone sent, up to maxBytes.
func (c *Client) Download(fileID string, maxBytes int64) ([]byte, error) {
	raw, err := c.Call("getFile", P{"file_id": fileID})
	if err != nil {
		return nil, err
	}
	var info struct {
		FilePath string `json:"file_path"`
		FileSize int64  `json:"file_size"`
	}
	if err := json.Unmarshal(raw, &info); err != nil {
		return nil, &Error{Msg: "unexpected getFile reply"}
	}
	if info.FileSize > maxBytes {
		return nil, &Error{Msg: "file too large"}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.files+info.FilePath, nil)
	if err != nil {
		return nil, &Error{Msg: "bad file path"}
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, networkError(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return nil, &Error{Msg: fmt.Sprintf("HTTP %d", resp.StatusCode), Network: resp.StatusCode >= 500}
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxBytes))
	if err != nil {
		return nil, networkError(err)
	}
	return data, nil
}

// Deliver is Call for a message someone is waiting for: it rides out network blips and flood
// limits (about a minute). Telegram refusing the message itself is returned at once.
func (c *Client) Deliver(method string, params P) (json.RawMessage, error) {
	for i := 0; ; i++ {
		result, err := c.Call(method, params)
		var e *Error
		if err == nil || i == len(c.Retry) || !errors.As(err, &e) || !(e.Network || e.RetryAfter > 0) {
			return result, err
		}
		wait := c.Retry[i]
		if e.RetryAfter > 0 {
			wait = time.Duration(e.RetryAfter) * time.Second
		}
		time.Sleep(wait)
	}
}

// Send sends Markdown-ish text as Telegram HTML, falling back to plain text per part.
func (c *Client) Send(chatID int64, text string) error {
	noPreview := map[string]bool{"is_disabled": true}
	for _, part := range SplitMessage(text, 3800) {
		_, err := c.Deliver("sendMessage", P{"chat_id": chatID, "text": ToHTML(part), "parse_mode": "HTML",
			"link_preview_options": noPreview})
		if err != nil && !IsNetwork(err) {
			_, err = c.Deliver("sendMessage", P{"chat_id": chatID, "text": part, "link_preview_options": noPreview})
		}
		if err != nil {
			return err
		}
	}
	return nil
}

// SendRich sends a model's answer as a rich message: Telegram shows its Markdown, tables and
// math included. Any part Telegram refuses is sent with Send instead.
func (c *Client) SendRich(chatID int64, markdown string) error {
	for _, part := range SplitMessage(markdown, RichLimit) {
		_, err := c.Deliver("sendRichMessage", P{"chat_id": chatID, "rich_message": P{"markdown": part}})
		if err != nil && !IsNetwork(err) {
			err = c.Send(chatID, part)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

// SendFile sends a file; pictures as photos where Telegram takes them.
func (c *Client) SendFile(chatID int64, path, caption string) error {
	params := P{"chat_id": chatID}
	if caption != "" {
		params["caption"] = caption
	}
	switch strings.ToLower(filepath.Ext(path)) {
	case ".png", ".jpg", ".jpeg", ".webp":
		if info, err := os.Stat(path); err == nil && info.Size() < 10<<20 {
			if _, err := c.Upload("sendPhoto", "photo", path, params); err == nil {
				return nil
			} // e.g. dimensions Telegram rejects for photos: send it as a document
		}
	}
	_, err := c.Upload("sendDocument", "document", path, params)
	return err
}

// Quiet is a best-effort call (status lines, typing…): errors are ignored.
func (c *Client) Quiet(method string, params P) {
	c.Call(method, params)
}

// Username is the bot's @name (getMe), which also checks the token.
func (c *Client) Username() (string, error) {
	raw, err := c.Call("getMe", nil)
	if err != nil {
		return "", err
	}
	var me struct {
		Username string `json:"username"`
	}
	if err := json.Unmarshal(raw, &me); err != nil {
		return "", &Error{Msg: "unexpected getMe reply"}
	}
	return me.Username, nil
}
