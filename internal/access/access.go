// Package access decides who may use the bot: Telegram user IDs in <home>/allowed-users,
// added by pairing.
//
// While nobody is allowed, a one-time code is kept in <home>/pairing-code (shown when lobsta
// starts and by `lobsta doctor`). Sending "/pair CODE" from Telegram adds that account and
// deletes the code. A paired user can create a new code with "/pair new". Five wrong attempts
// replace the code.
package access

import (
	"crypto/rand"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/nochinsky/lobsta/internal/store"
)

const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" // no 0/O, 1/I; 32 letters, so byte%32 is fair

// Result of a pairing attempt.
const (
	Paired  = "paired"
	Already = "already"
	Wrong   = "wrong"
	NoCode  = "none"
)

// Access is the allowed-users and pairing-code files. Safe for concurrent use.
type Access struct {
	allowedFile, codeFile string

	mu       sync.Mutex
	failures int
}

func New(home string) *Access {
	return &Access{allowedFile: filepath.Join(home, "allowed-users"), codeFile: filepath.Join(home, "pairing-code")}
}

func lines(path string) []string {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var out []string
	for _, line := range strings.Split(string(data), "\n") {
		if s := strings.TrimSpace(line); s != "" && !strings.HasPrefix(line, "#") {
			out = append(out, s)
		}
	}
	return out
}

// Allowed is the set of paired Telegram user IDs.
func (a *Access) Allowed() map[string]bool {
	set := map[string]bool{}
	for _, id := range lines(a.allowedFile) {
		set[id] = true
	}
	return set
}

// Code is the current pairing code, or "".
func (a *Access) Code() string {
	if l := lines(a.codeFile); len(l) > 0 {
		return l[0]
	}
	return ""
}

// NewCode makes and saves a new one-time code.
func (a *Access) NewCode() (string, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.newCode()
}

func (a *Access) newCode() (string, error) {
	b := make([]byte, 8)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	for i := range b {
		b[i] = alphabet[int(b[i])%len(alphabet)]
	}
	code := string(b)
	text := fmt.Sprintf("# One-time pairing code: send \"/pair %s\" to the bot. Deleted after use.\n%s\n", code, code)
	if err := store.WriteAtomic(a.codeFile, []byte(text), 0o600); err != nil {
		return "", err
	}
	a.failures = 0
	return code, nil
}

// EnsureCode is a pairing code if nobody is allowed yet, else "".
func (a *Access) EnsureCode() (string, error) {
	if len(a.Allowed()) > 0 {
		return "", nil
	}
	if code := a.Code(); code != "" {
		return code, nil
	}
	return a.NewCode()
}

// Pair checks an attempt to pair userID with a code: Paired, Already, Wrong or NoCode.
func (a *Access) Pair(userID, attempt string) (string, error) {
	if a.Allowed()[userID] {
		return Already, nil
	}
	code := a.Code()
	if code == "" {
		return NoCode, nil
	}
	if strings.ToUpper(strings.TrimSpace(attempt)) != code {
		a.mu.Lock()
		defer a.mu.Unlock()
		a.failures++
		if a.failures >= 5 {
			if _, err := a.newCode(); err != nil {
				return Wrong, err
			}
		}
		return Wrong, nil
	}
	return Paired, a.Add(userID)
}

// Add allows an account (paired by code, or confirmed during setup) and drops the code.
func (a *Access) Add(userID string) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	existing, err := os.ReadFile(a.allowedFile)
	if errors.Is(err, fs.ErrNotExist) {
		existing, err = []byte("# Telegram user IDs allowed to use the bot, one per line (added by pairing).\n"), nil
	}
	if err != nil {
		return err
	}
	text := strings.TrimRight(string(existing), "\n") + "\n" + userID + "\n"
	if err := store.WriteAtomic(a.allowedFile, []byte(text), 0o600); err != nil {
		return err
	}
	a.failures = 0
	if err := os.Remove(a.codeFile); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}
