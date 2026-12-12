package update

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

func TestAsksOnceADayAndOnlyTells(t *testing.T) {
	var hits atomic.Int32
	var latest atomic.Value
	latest.Store("v99.0.0")
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		fmt.Fprintf(w, `{"tag_name": %q, "name": "lobsta"}`, latest.Load())
	}))
	defer server.Close()
	old := URL
	URL = server.URL
	defer func() { URL = old }()
	home := t.TempDir()
	cache := filepath.Join(home, "update-check")
	stale := func() { os.WriteFile(cache, []byte(fmt.Sprintf("%d 99.0.0\n", time.Now().Add(-2*Day).Unix())), 0o644) }

	if got := Available(home, time.Second, true); got != "" || hits.Load() != 0 {
		t.Errorf("nothing asked yet, no network: %q", got)
	}
	for i, cached := range []bool{false, false, true} { // then from the cache
		if got := Available(home, time.Second, cached); got != "99.0.0" {
			t.Errorf("%d: %q", i, got)
		}
	}
	if hits.Load() != 1 {
		t.Errorf("%d requests", hits.Load())
	}
	stale()
	latest.Store("v0.0.1") // older than this one
	if got := Available(home, time.Second, false); got != "" || hits.Load() != 2 {
		t.Errorf("older: %q, %d requests", got, hits.Load())
	}
	server.Close()
	stale()
	if got := Available(home, 500*time.Millisecond, false); got != "99.0.0" {
		t.Errorf("offline: %q: the last answer", got)
	}
	// the Python version's cache format is read as it is
	os.WriteFile(cache, []byte(fmt.Sprintf("%d.123456 1.2.0\n", time.Now().Unix())), 0o644)
	if got := Latest(home, time.Second, false); got != "1.2.0" {
		t.Errorf("python cache: %q", got)
	}
}

func TestNewer(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want bool
	}{{"0.7.1", "0.7.0", true}, {"0.10.0", "0.9.9", true}, {"0.7.0", "0.7.0", false}, {"0.7", "0.7.0", false},
		{"0.7.0.1", "0.7.0", true}, {"1.0.0rc1", "0.7.0", false}, {"", "0.7.0", false}} {
		if got := newer(c.a, c.b); got != c.want {
			t.Errorf("newer(%q, %q) = %v", c.a, c.b, got)
		}
	}
}
