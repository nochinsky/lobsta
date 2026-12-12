// Package update tells whether a newer lobsta is out. It asks GitHub at most once a day and
// remembers the answer in <home>/update-check. It only tells: updating stays your choice
// (running the install command again).
package update

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/version"
)

// Command updates lobsta: the installer replaces the binary and keeps settings and chats.
const Command = "curl -fsSL https://raw.githubusercontent.com/nochinsky/lobsta/main/install.sh | sh"

// Day is how long an answer is kept.
const Day = 24 * time.Hour

// URL is GitHub's page for the latest release (tests use a fake one).
var URL = "https://api.github.com/repos/nochinsky/lobsta/releases/latest"

var plain = regexp.MustCompile(`^\d+(\.\d+)*$`)

// parse reads "0.4.0" as [0 4 0]; pre-releases and odd strings read as nothing.
func parse(text string) []int {
	if !plain.MatchString(text) {
		return nil
	}
	var out []int
	for _, n := range strings.Split(text, ".") {
		v, _ := strconv.Atoi(n)
		out = append(out, v)
	}
	return out
}

// newer tells whether version a is newer than b.
func newer(a, b string) bool {
	x, y := parse(a), parse(b)
	for i := 0; i < len(x) && i < len(y); i++ {
		if x[i] != y[i] {
			return x[i] > y[i]
		}
	}
	return len(x) > len(y)
}

// Latest is the newest released version ("" if unknown): from the cache when it's under a day
// old (or always, with cached).
func Latest(home string, timeout time.Duration, cached bool) string {
	cache := filepath.Join(home, "update-check")
	known := ""
	if data, err := os.ReadFile(cache); err == nil {
		if f := strings.Fields(string(data)); len(f) == 2 {
			checked, err := strconv.ParseFloat(f[0], 64)
			if err == nil {
				known = f[1]
				if cached || time.Since(time.Unix(int64(checked), 0)) < Day {
					return known
				}
			}
		}
	}
	if cached {
		return known
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, URL, nil)
	if err != nil {
		return known
	}
	req.Header.Set("User-Agent", version.UserAgent())
	req.Header.Set("Accept", "application/vnd.github+json")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return known // offline: the last answer, if any; asked again next time
	}
	defer resp.Body.Close()
	var release struct {
		TagName string `json:"tag_name"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(resp.Body).Decode(&release) != nil || release.TagName == "" {
		return known
	}
	latest := strings.TrimPrefix(release.TagName, "v")
	store.WriteAtomic(cache, []byte(fmt.Sprintf("%d %s\n", time.Now().Unix(), latest)), 0o644)
	return latest
}

// Available is the newer version if there is one, else "".
func Available(home string, timeout time.Duration, cached bool) string {
	if latest := Latest(home, timeout, cached); newer(latest, version.Version) {
		return latest
	}
	return ""
}
