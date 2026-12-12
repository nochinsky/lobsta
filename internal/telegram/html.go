package telegram

import (
	"regexp"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/nochinsky/lobsta/internal/runes"
)

var (
	codeBlock  = regexp.MustCompile("(?s)```[^\n]*\n(.*?)```")
	inlineCode = regexp.MustCompile("`([^`\n]+)`")
	link       = regexp.MustCompile(`\[([^\]\n]+)\]\((https?://[^)\s]+)\)`)
	bold       = regexp.MustCompile(`\*\*([^*\n]+)\*\*`)
	heading    = regexp.MustCompile(`(?m)^#{1,6}\s+(.+)$`)
	quote      = regexp.MustCompile(`(?m)^&gt; ?(.*)$`)
	kept       = regexp.MustCompile("\x00(\\d+)\x00")
	escaper    = strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;")
)

// ToHTML converts the Markdown subset models write to Telegram's HTML parse mode.
func ToHTML(md string) string {
	var saved []string
	keep := func(html string) string {
		saved = append(saved, html)
		return "\x00" + strconv.Itoa(len(saved)-1) + "\x00"
	}
	s := codeBlock.ReplaceAllStringFunc(md, func(m string) string {
		body := codeBlock.FindStringSubmatch(m)[1]
		return keep("<pre>" + escaper.Replace(strings.TrimSuffix(body, "\n")) + "</pre>")
	})
	s = inlineCode.ReplaceAllStringFunc(s, func(m string) string {
		return keep("<code>" + escaper.Replace(inlineCode.FindStringSubmatch(m)[1]) + "</code>")
	})
	s = escaper.Replace(s)
	s = link.ReplaceAllStringFunc(s, func(m string) string {
		g := link.FindStringSubmatch(m)
		return `<a href="` + strings.ReplaceAll(g[2], `"`, "&quot;") + `">` + g[1] + "</a>"
	})
	s = bold.ReplaceAllString(s, "<b>$1</b>")
	s = italics(s)
	s = heading.ReplaceAllString(s, "<b>$1</b>")
	s = quote.ReplaceAllString(s, "<blockquote>$1</blockquote>")
	s = strings.ReplaceAll(s, "</blockquote>\n<blockquote>", "\n")
	return kept.ReplaceAllStringFunc(s, func(m string) string {
		i, _ := strconv.Atoi(kept.FindStringSubmatch(m)[1])
		return saved[i]
	})
}

func isWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// italics turns *text* into <i>text</i>: a star at the start of a line or after a character
// that is neither a star nor a letter or digit, text without stars or line breaks, and a
// closing star not followed by a letter or digit (so 2*3*4 and **bold** stay as they are).
func italics(s string) string {
	var out strings.Builder
	done := 0 // s[:done] is written; a match can't use a character before it
	for i := 0; i < len(s); i++ {
		if s[i] != '*' {
			continue
		}
		lineStart := i == 0 || s[i-1] == '\n'
		if !lineStart {
			prev, size := utf8.DecodeLastRuneInString(s[:i])
			if i-size < done || prev == '*' || isWord(prev) {
				continue
			}
		}
		end := strings.IndexAny(s[i+1:], "*\n")
		if end <= 0 || s[i+1+end] != '*' { // no text, or a line break before the closing star
			continue
		}
		closing := i + 1 + end
		if next, _ := utf8.DecodeRuneInString(s[closing+1:]); closing+1 < len(s) && isWord(next) {
			continue
		}
		out.WriteString(s[done:i])
		out.WriteString("<i>" + s[i+1:closing] + "</i>")
		done = closing + 1
		i = closing
	}
	out.WriteString(s[done:])
	return out.String()
}

// SplitMessage splits text into parts of at most limit characters, at paragraph or line
// boundaries where it can.
func SplitMessage(text string, limit int) []string {
	var parts []string
	rest := text
	for runes.Len(rest) > limit {
		head := runes.Head(rest, limit)
		cut := runes.Len(head[:max(strings.LastIndex(head, "\n\n"), 0)])
		if !strings.Contains(head, "\n\n") || cut < limit/2 {
			cut = runes.Len(head[:max(strings.LastIndex(head, "\n"), 0)])
			if !strings.Contains(head, "\n") || cut < limit/2 {
				cut = limit
			}
		}
		parts = append(parts, runes.Head(rest, cut))
		rest = strings.TrimLeft(runes.From(rest, cut), "\n")
	}
	if strings.TrimSpace(rest) != "" {
		parts = append(parts, rest)
	}
	return parts
}
