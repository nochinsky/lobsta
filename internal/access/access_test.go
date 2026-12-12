package access

import (
	"regexp"
	"testing"
)

func TestPairingFlow(t *testing.T) {
	a := New(t.TempDir())
	code, err := a.EnsureCode()
	if err != nil || !regexp.MustCompile(`^[A-HJ-NP-Z2-9]{8}$`).MatchString(code) {
		t.Fatalf("code %q, %v", code, err)
	}
	check := func(user, attempt, want string) {
		t.Helper()
		if got, err := a.Pair(user, attempt); got != want || err != nil {
			t.Errorf("Pair(%s, %s) = %s, %v; want %s", user, attempt, got, err, want)
		}
	}
	check("1", "WRONG123", Wrong)
	check("1", " "+lower(code)+" ", Paired)
	if allowed := a.Allowed(); len(allowed) != 1 || !allowed["1"] {
		t.Errorf("allowed %v", allowed)
	}
	if a.Code() != "" {
		t.Error("the code must be deleted after use")
	}
	check("1", "x", Already)
	check("2", "x", NoCode)
	fresh, _ := a.NewCode()
	for i := 0; i < 5; i++ {
		a.Pair("3", "XXXXXXXX")
	}
	if a.Code() == fresh {
		t.Error("five wrong attempts must replace the code")
	}
}

func lower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if c >= 'A' && c <= 'Z' {
			b[i] = c + 32
		}
	}
	return string(b)
}
