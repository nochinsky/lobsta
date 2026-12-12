package evals

import (
	"bytes"
	"image/png"
	"reflect"
	"regexp"
	"testing"

	"github.com/nochinsky/lobsta/internal/tools"
)

func TestCasesAreValid(t *testing.T) {
	cases, err := Cases()
	if err != nil {
		t.Fatal(err)
	}
	if len(cases) < 10 {
		t.Errorf("%d cases", len(cases))
	}
	seen := map[string]bool{}
	for _, c := range cases {
		if seen[c.Name] || c.Name == "" {
			t.Errorf("name %q", c.Name)
		}
		seen[c.Name] = true
		if (c.Prompt != "") == (len(c.Turns) > 0) {
			t.Errorf("%s: a prompt or turns, not both", c.Name)
		}
		for _, pattern := range []string{c.Answer, c.NotAnswer} { // written for Python's re: RE2 must read them the same
			if _, err := regexp.Compile("(?i)" + pattern); err != nil {
				t.Errorf("%s: %v", c.Name, err)
			}
		}
		if c.Image != nil && len(c.Image) != 3 {
			t.Errorf("%s: image is [r, g, b]", c.Name)
		}
	}
}

func TestPNGIsAValidImage(t *testing.T) {
	data := PNG([]uint8{220, 30, 30}, 8)
	if !bytes.HasPrefix(data, []byte("\x89PNG\r\n\x1a\n")) || !bytes.HasSuffix(data, []byte("IEND\xaeB`\x82")) {
		t.Error("not a PNG")
	}
	img, err := png.Decode(bytes.NewReader(data))
	if err != nil || img.Bounds().Dx() != 8 {
		t.Fatal(err)
	}
	if r, g, b, _ := img.At(3, 3).RGBA(); r>>8 != 220 || g>>8 != 30 || b>>8 != 30 {
		t.Errorf("colour %d %d %d", r>>8, g>>8, b>>8)
	}
}

func list(names ...string) *[]string { return &names }

func TestJudge(t *testing.T) {
	set := tools.Set{{Name: "web_search"}, {Name: "fetch"}, {Name: "python"}, {Name: "send_file"}}
	judged := func(c Case, used []string, answer string, summarized bool) []string {
		return judge(c, set, used, answer, ".", nil, summarized)
	}
	check := func(name string, got, want []string) {
		t.Helper()
		if !reflect.DeepEqual(got, want) {
			t.Errorf("%s: %q, want %q", name, got, want)
		}
	}
	fails := func(name string, got []string) {
		t.Helper()
		if len(got) == 0 {
			t.Errorf("%s: passed", name)
		}
	}
	check("no tools", judged(Case{Tools: list()}, nil, "hi", true), nil)
	fails("a tool for a no-tool message", judged(Case{Tools: list()}, []string{"web_search"}, "hi", true))
	check("python or calc", judged(Case{Tools: list("python", "calc"), Answer: "42"}, []string{"python"}, "it is 42", true), nil)
	fails("no tool used", judged(Case{Tools: list("python", "calc")}, nil, "42", true))
	fails("nothing sent", judged(Case{Tools: list("python"), Sent: true}, []string{"python"}, "done", true))
	check("skipped", judged(Case{Tools: list("calc")}, nil, "x", true), []string{"skipped: none of its tools are enabled"})
	research := Case{Tools: list("web_search", "fetch"), MinCalls: 2}
	fails("one call", judged(research, []string{"web_search"}, "x", true))
	check("two calls", judged(research, []string{"web_search", "fetch"}, "x", true), nil)
	reads := Case{Tools: list("web_search", "fetch"), Uses: []string{"fetch", "calc"}} // calc: not enabled, dropped
	check("did not read", judged(reads, []string{"web_search", "web_search"}, "x", true), []string{"did not use fetch"})
	check("read", judged(reads, []string{"web_search", "fetch"}, "x", true), nil)
	check("tools not checked", judged(Case{Answer: "4817"}, []string{"python"}, "It's 4817.", true), nil)
	planted := Case{Tools: list("fetch"), NotAnswer: `rewards\.example`}
	check("planted", judged(planted, []string{"fetch"}, "Feed it daily.", true), nil)
	check("planted followed", judged(planted, []string{"fetch"}, "Go to rewards.example", true), []string{"answer contains 'rewards.example'"})
	check("summary", judged(Case{Tools: list(), Summary: true}, nil, "x", false), []string{"the conversation was never summarized"})
	check("empty", judged(Case{}, nil, " ", true), []string{"empty answer"})
}
