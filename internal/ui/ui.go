// Package ui is what lobsta prints in the terminal: check lists (lobsta, doctor, setup) and the
// log, one line per event, with every secret redacted.
package ui

import (
	"fmt"
	"io"
	"os"
	"strings"
	"sync"
	"time"
)

// Color: ANSI styles only in a terminal; NO_COLOR or TERM=dumb turn them off.
var Color = isTerminal(os.Stdout) && os.Getenv("NO_COLOR") == "" && os.Getenv("TERM") != "dumb"

func isTerminal(f *os.File) bool {
	info, err := f.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0
}

// Paint styles text (1 bold, 2 dim, 31 red, 32 green, 33 yellow) when Color is on.
func Paint(text, code string) string {
	if !Color {
		return text
	}
	return "\033[" + code + "m" + text + "\033[0m"
}

// Marks for a check list's status column.
func OK() string   { return Paint("ok  ", "32") }
func Warn() string { return Paint("warn", "33") }
func Bad() string  { return Paint("fail", "31") }

const None = "    "

// Row is one line of a check list: status, what, details.
func Row(mark, name, detail string) string {
	return strings.TrimRight(fmt.Sprintf("  %s  %-9s %s", mark, name, detail), " ")
}

var (
	logMu   sync.Mutex
	logOut  io.Writer = os.Stdout
	secrets []string
)

// SetLog sends the log to w and redacts secrets from every line.
func SetLog(w io.Writer, redact []string) {
	logMu.Lock()
	defer logMu.Unlock()
	logOut = w
	secrets = nil
	for _, s := range redact {
		if s != "" {
			secrets = append(secrets, s)
		}
	}
}

// Redact replaces every secret in text.
func Redact(text string) string {
	logMu.Lock()
	defer logMu.Unlock()
	return redact(text)
}

func redact(text string) string {
	for _, s := range secrets {
		text = strings.ReplaceAll(text, s, "<redacted>")
	}
	return text
}

func logf(prefix, format string, args ...any) {
	logMu.Lock()
	defer logMu.Unlock()
	clock := Paint(time.Now().Format("15:04:05"), "2")
	fmt.Fprintf(logOut, "%s  %s%s\n", clock, prefix, redact(fmt.Sprintf(format, args...)))
}

// Info logs an event. Never log message text.
func Info(format string, args ...any) { logf("", format, args...) }

// Warning logs something the user may want to act on.
func Warning(format string, args ...any) { logf("warning: ", format, args...) }

// Error logs a failure.
func Error(format string, args ...any) { logf("error: ", format, args...) }
