package tools

// web_search and fetch.
//
// Search goes through Exa's MCP endpoint: free without a key (rate-limited), a free key lifts
// the limits. Pages are read through Exa too, so sites see Exa rather than this machine;
// whenever Exa cannot read a page, fetch downloads it directly and converts it to plain text.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/runes"
	"github.com/nochinsky/lobsta/internal/ui"
	"github.com/nochinsky/lobsta/internal/version"
)

var (
	// ExaURL is Exa's MCP endpoint (tests use a fake one).
	ExaURL = "https://mcp.exa.ai/mcp"
	// ExaRetry is how long to wait after HTTP 429 before trying again.
	ExaRetry = []time.Duration{2 * time.Second, 5 * time.Second, 15 * time.Second}
	exaHTTP  = &http.Client{}
)

const (
	// NoCredits: the key is real, but its account can't pay for searches.
	NoCredits = "your Exa key has no credits left (dashboard.exa.ai); searching on the free tier, which is rate-limited"
	// searchPause: no Exa for a while after its rate limit: it lasts minutes, and each try costs the model a step.
	searchPause  = time.Minute
	rateLimitLog = "Exa's rate limit: searches pause for a minute; reading pages still works"
	// Unavailable is what the model gets instead: without it, it kept retrying and scraping
	// search pages until its step limit.
	Unavailable = "Search is unavailable for now (rate limit). Don't search again for this message: answer from what " +
		"you know and what you have read, and tell the user search was unavailable."
)

// exaMore is Exa's note at the end of a cut page, in the terms of its own tool.
var exaMore = regexp.MustCompile(`\[Showing characters (\d+) to (\d+)\. Call web_fetch_exa with this URL and offset=\d+ to read more\.\]`)

// Exa calls one of Exa's MCP tools and returns its text. A rate limit is retried a few times.
func Exa(ctx context.Context, tool string, arguments map[string]any, apiKey string, timeout time.Duration) (string, error) {
	payload, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
		"params": map[string]any{"name": tool, "arguments": arguments}})
	var body []byte
	for attempt := 0; ; attempt++ {
		status, data, err := exaPost(ctx, tool, payload, apiKey, timeout)
		if err != nil {
			return "", err
		}
		if status < 400 {
			body = data
			break
		}
		if status != 429 || attempt == len(ExaRetry) {
			hint := ""
			if status == 429 && apiKey == "" {
				hint = " (free tier's rate limit: add a free Exa key with  lobsta setup)"
			} else if status == 429 {
				hint = " (rate limit)"
			}
			return "", fmt.Errorf("Exa returned HTTP %d%s", status, hint)
		}
		if err := sleep(ctx, ExaRetry[attempt]); err != nil { // a rate limit is per moment
			return "", err
		}
	}
	var reply struct {
		Error *struct {
			Message string `json:"message"`
		} `json:"error"`
		Result struct {
			IsError bool `json:"isError"`
			Content []struct {
				Type string `json:"type"`
				Text string `json:"text"`
			} `json:"content"`
		} `json:"result"`
	}
	raw := body
	for _, line := range strings.Split(string(body), "\n") { // a server-sent event, or plain JSON
		if strings.HasPrefix(line, "data:") && strings.TrimSpace(line[5:]) != "" {
			raw = []byte(line[5:])
			break
		}
	}
	if err := json.Unmarshal(raw, &reply); err != nil {
		return "", fmt.Errorf("unreadable reply from Exa: %s", runes.Head(string(body), 200))
	}
	if reply.Error != nil {
		return "", fmt.Errorf("Exa error: %s", reply.Error.Message)
	}
	var texts []string
	for _, c := range reply.Result.Content {
		if c.Type == "text" {
			texts = append(texts, c.Text)
		}
	}
	text := strings.Join(texts, "\n")
	if reply.Result.IsError {
		if text == "" {
			return "", errors.New("Exa tool error")
		}
		return "", errors.New(runes.Head(text, 300))
	}
	return text, nil
}

func exaPost(ctx context.Context, tool string, payload []byte, apiKey string, timeout time.Duration) (int, []byte, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, ExaURL+"?tools="+tool, bytes.NewReader(payload))
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("User-Agent", version.UserAgent())
	if apiKey != "" {
		req.Header.Set("x-api-key", apiKey) // in a header, never in the URL
	}
	resp, err := exaHTTP.Do(req)
	if err != nil {
		return 0, nil, fmt.Errorf("cannot reach Exa: %w", unwrapURL(err))
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 10<<20))
	if err != nil {
		return 0, nil, fmt.Errorf("cannot reach Exa: %w", unwrapURL(err))
	}
	return resp.StatusCode, data, nil
}

func sleep(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

func firstLine(err error) string { return strings.SplitN(err.Error(), "\n", 2)[0] }

var (
	status429 = regexp.MustCompile(`\b429\b`)
	status402 = regexp.MustCompile(`\b402\b`)
)

// RateLimited: HTTP 429, or the same said in a tool error (Exa's MCP does both).
func RateLimited(err error) bool {
	first := strings.ToLower(firstLine(err))
	return status429.MatchString(first) || strings.Contains(first, "rate limit")
}

// NoCreditsLeft: Exa's HTTP 402, a real key whose account has no credits (or none yet).
func NoCreditsLeft(err error) bool { return status402.MatchString(firstLine(err)) }

// more is the note at the end of a cut page.
func more(start, end, total int) string {
	of := ""
	if total > 0 {
		of = fmt.Sprintf(" of %d", total)
	}
	return fmt.Sprintf("[Showing characters %d to %d%s: fetch this URL with offset=%d to read more.]", start, end, of, end)
}

var emptyField = regexp.MustCompile(`(?m)^(Published|Author): N/A\n?`)

// results fits search results within limit, empty fields dropped. Exa's highlights vary from a
// line to 11,000 characters per result; clipped as one block, the results in the middle lost
// most of their text. Each result gets an equal share, and the room short ones leave goes to
// the rest.
func results(text string, limit int) string {
	var blocks []string
	start := 0
	for i := 0; i <= len(text); i++ {
		if i == len(text) || i > start && (text[i-1] == '\n') && strings.HasPrefix(text[i:], "Title: ") {
			if b := strings.TrimSpace(emptyField.ReplaceAllString(text[start:i], "")); b != "" {
				blocks = append(blocks, b)
			}
			start = i
		}
	}
	if len(blocks) == 0 {
		return ""
	}
	const tail = " [... fetch the URL to read more]"
	order := make([]int, len(blocks))
	for i := range order {
		order[i] = i
	}
	sort.SliceStable(order, func(a, b int) bool { return runes.Len(blocks[order[a]]) < runes.Len(blocks[order[b]]) })
	left, caps := limit-2*len(blocks), make([]int, len(blocks))
	for k, i := range order {
		caps[i] = min(runes.Len(blocks[i]), left/(len(blocks)-k))
		left -= caps[i]
	}
	for i, b := range blocks {
		if runes.Len(b) > caps[i] {
			blocks[i] = strings.TrimRight(runes.Head(b, caps[i]-runes.Len(tail)), " \t\r\n") + tail
		}
	}
	return strings.Join(blocks, "\n\n")
}

// Check tests search for lobsta doctor: (true, detail) works as set up; (false, detail) works,
// but not as set up; an error if search doesn't work at all. The key is tried on its own:
// lobsta falls back to the free tier when it has no credits, which would hide that.
func Check(search config.Search) (bool, string, error) {
	ctx := context.Background()
	query := map[string]any{"query": "python.org", "numResults": 1}
	if search.ExaAPIKey != "" {
		_, err := Exa(ctx, "web_search_exa", query, search.ExaAPIKey, time.Minute)
		if err == nil {
			return true, "Exa (your key)", nil
		}
		if !NoCreditsLeft(err) {
			return false, "", err
		}
		if _, err := Exa(ctx, "web_search_exa", query, "", time.Minute); err != nil {
			return false, "", err
		}
		return false, strings.ToUpper(NoCredits[:1]) + NoCredits[1:], nil
	}
	if _, err := Exa(ctx, "web_search_exa", query, "", time.Minute); err != nil {
		return false, "", err
	}
	return true, "Exa free tier (rate-limited; a free key lifts that: lobsta setup)", nil
}

// Web is the web_search and fetch tools, with what they remember between calls.
type Web struct {
	key       string
	exa       func(ctx context.Context, tool string, args map[string]any, key string) (string, error)
	fetchPage func(ctx context.Context, url string) (string, error)
	now       func() time.Time

	mu     sync.Mutex
	paused time.Time // until when Exa is skipped, after its rate limit
	told   bool      // the user was told the key has no credits
}

// NewWeb makes the web tools; key is the optional Exa API key.
func NewWeb(key string) *Web {
	return &Web{
		key: key,
		exa: func(ctx context.Context, tool string, args map[string]any, key string) (string, error) {
			return Exa(ctx, tool, args, key, time.Minute)
		},
		fetchPage: DirectFetch,
		now:       time.Now,
	}
}

// call asks Exa, falling back to the free tier when the key has no credits, and pausing after
// a rate limit.
func (w *Web) call(ctx context.Context, tool string, args map[string]any) (string, error) {
	w.mu.Lock()
	paused := w.now().Before(w.paused)
	w.mu.Unlock()
	if paused {
		return "", errors.New("Exa rate limit (paused)")
	}
	text, err := w.exa(ctx, tool, args, w.key)
	if err != nil && w.key != "" && NoCreditsLeft(err) { // the free tier still works
		w.mu.Lock()
		if !w.told {
			ui.Warning("%s", NoCredits)
			w.told = true
		}
		w.mu.Unlock()
		text, err = w.exa(ctx, tool, args, "")
	}
	if err != nil && RateLimited(err) {
		ui.Warning("%s", rateLimitLog)
		w.mu.Lock()
		w.paused = w.now().Add(searchPause)
		w.mu.Unlock()
	}
	return text, err
}

func contextOf(turn *Turn) context.Context {
	if turn == nil {
		return context.Background()
	}
	return turn.Context()
}

func (w *Web) search(args map[string]any, turn *Turn) (string, error) {
	query := strings.TrimSpace(str(args, "query"))
	if query == "" {
		return "Error: empty query", nil
	}
	n, err := integer(args, "num_results", 5)
	if err != nil {
		return "", err
	}
	found, err := w.call(contextOf(turn), "web_search_exa", map[string]any{"query": query, "numResults": max(1, min(n, 10))})
	if err != nil {
		if RateLimited(err) {
			return Unavailable, nil
		}
		return "", err
	}
	if out := results(found, MaxResult); out != "" {
		return out, nil
	}
	return "No results.", nil
}

func (w *Web) fetch(args map[string]any, turn *Turn) (string, error) {
	var urls []string
	switch v := args["urls"].(type) {
	case []any:
		for _, u := range v {
			if s, ok := u.(string); ok && s != "" {
				urls = append(urls, s)
			}
		}
	case string: // one URL given as text
		urls = []string{v}
	}
	if len(urls) == 0 && str(args, "url") != "" {
		urls = []string{str(args, "url")}
	}
	if len(urls) > 5 {
		urls = urls[:5]
	}
	if len(urls) == 0 {
		return "Error: give urls", nil
	}
	offset, err := integer(args, "offset", 0)
	if err != nil {
		return "Error: offset must be a whole number", nil
	}
	offset = max(offset, 0)
	share := MaxResult/len(urls) - 300 // the pages share one result; room for titles and notes
	ctx := contextOf(turn)

	exaArgs := map[string]any{"urls": urls, "maxCharacters": share}
	if offset > 0 {
		exaArgs["offset"] = offset
	}
	// Exa reads pages for us (handles JavaScript pages and PDFs; sites see Exa, not us)
	if text, err := w.call(ctx, "web_fetch_exa", exaArgs); err == nil && strings.TrimSpace(text) != "" {
		text = exaMore.ReplaceAllStringFunc(text, func(m string) string {
			g := exaMore.FindStringSubmatch(m)
			start, _ := strconv.Atoi(g[1])
			end, _ := strconv.Atoi(g[2])
			return more(start, end, 0)
		})
		return strings.ReplaceAll(text, "web_fetch_exa", "fetch"), nil
	}
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	var out []string
	for _, u := range urls {
		page, err := w.fetchPage(ctx, u)
		if err != nil {
			out = append(out, fmt.Sprintf("URL: %s\nError: %v", u, err))
			continue
		}
		part := runes.Slice(page, offset, offset+share)
		if part == "" {
			out = append(out, fmt.Sprintf("URL: %s\nError: offset %d is past the end of the page (%d characters)",
				u, offset, runes.Len(page)))
			continue
		}
		end, total := offset+runes.Len(part), runes.Len(page)
		note := ""
		if end < total {
			note = "\n\n" + more(offset, end, total)
		}
		out = append(out, fmt.Sprintf("URL: %s\n\n%s%s", u, part, note))
	}
	return strings.Join(out, "\n\n---\n\n"), nil
}

// Tools are web_search and fetch.
func (w *Web) Tools() []Tool {
	return []Tool{
		{
			Name: "web_search",
			Description: "Search the web. Use for anything current or checkable (news, prices, releases, weather, people, " +
				"events, facts you are unsure of). Returns titles, URLs, dates and highlights.",
			Parameters: `{"type": "object", "properties": {` +
				`"query": {"type": "string", "description": "A descriptive natural-language query"}, ` +
				`"num_results": {"type": "integer", "description": "1-10, default 5"}}, "required": ["query"]}`,
			Run: w.search,
		},
		{
			Name: "fetch",
			Description: "Read web pages as text (articles, docs, PDFs). Use after web_search when highlights are not enough. " +
				"The pages share about 6,000 characters: fetch fewer pages at once to read more of each. A page that " +
				"was cut ends with the offset to read on from.",
			Parameters: `{"type": "object", "properties": {` +
				`"urls": {"type": "array", "items": {"type": "string"}, "description": "1-5 URLs"}, ` +
				`"offset": {"type": "integer", "description": "Where to start reading, from the note at the end ` +
				`of a cut page (default 0)"}}, "required": ["urls"]}`,
			Run: w.fetch,
		},
	}
}
