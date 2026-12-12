// Package runes measures and cuts text in characters (Unicode code points), as the limits in
// lobsta are counted: Telegram's message sizes, the model's budgets, tool output. Cutting by
// bytes would split a character in two.
package runes

import "unicode/utf8"

// Len is the number of characters in s.
func Len(s string) int { return utf8.RuneCountInString(s) }

// offset is the byte offset of the n-th character of s (len(s) if s is shorter).
func offset(s string, n int) int {
	if n <= 0 {
		return 0
	}
	for i := range s {
		if n == 0 {
			return i
		}
		n--
	}
	return len(s)
}

// Head is the first n characters of s.
func Head(s string, n int) string { return s[:offset(s, n)] }

// From is s without its first n characters.
func From(s string, n int) string { return s[offset(s, n):] }

// Tail is the last n characters of s.
func Tail(s string, n int) string {
	if n <= 0 {
		return ""
	}
	i := len(s)
	for ; i > 0 && n > 0; n-- {
		_, size := utf8.DecodeLastRuneInString(s[:i])
		i -= size
	}
	return s[i:]
}

// Slice is the characters of s from start up to end (as s[start:end] counts characters).
func Slice(s string, start, end int) string {
	if end <= start {
		return ""
	}
	s = From(s, start)
	return Head(s, end-start)
}
