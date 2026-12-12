// Package evals is `lobsta eval`: it checks that a model works with lobsta, with realistic
// messages: whether it uses the right tool (or none) and gets the answer.
//
// Each case runs in a fresh throwaway conversation with the real tools (search, sandbox), but
// nothing is sent to Telegram and your chats are not touched. Cases: data/evals.toml. A model's
// answers vary from run to run: --runs 3 tells a solid pass from a lucky one.
package evals

import (
	"bytes"
	"errors"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/BurntSushi/toml"

	"github.com/nochinsky/lobsta/data"
	"github.com/nochinsky/lobsta/internal/agent"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/llm"
	"github.com/nochinsky/lobsta/internal/store"
	"github.com/nochinsky/lobsta/internal/tools"
)

// Case is one [[case]] of evals.toml (its header documents the fields).
type Case struct {
	Name      string    `toml:"name"`
	Prompt    string    `toml:"prompt"`
	Turns     []string  `toml:"turns"`
	Tools     *[]string `toml:"tools"` // nil: not checked; empty: no tool may be used
	Answer    string    `toml:"answer"`
	NotAnswer string    `toml:"not_answer"`
	Files     []string  `toml:"files"`
	Sent      bool      `toml:"sent"`
	Uses      []string  `toml:"uses"`
	MinCalls  int       `toml:"min_calls"`
	Image     []uint8   `toml:"image"`
	Context   int       `toml:"context"`
	Summary   bool      `toml:"summary"`
}

// Cases reads the eval cases.
func Cases() ([]Case, error) {
	var file struct {
		Case []Case `toml:"case"`
	}
	if _, err := toml.Decode(data.Evals, &file); err != nil {
		return nil, err
	}
	return file.Case, nil
}

// PNG is a square of one colour.
func PNG(rgb []uint8, size int) []byte {
	img := image.NewRGBA(image.Rect(0, 0, size, size))
	c := color.RGBA{rgb[0], rgb[1], rgb[2], 255}
	for y := 0; y < size; y++ {
		for x := 0; x < size; x++ {
			img.Set(x, y, c)
		}
	}
	var buf bytes.Buffer
	png.Encode(&buf, img)
	return buf.Bytes()
}

// judge lists the problems with one result (of the case's last message); none means a pass.
func judge(c Case, available tools.Set, used []string, answer, workspace string, sent []string, summarized bool) []string {
	var problems []string
	var expected []string
	if c.Tools != nil {
		for _, t := range *c.Tools {
			if available.Has(t) {
				expected = append(expected, t)
			}
		}
	}
	switch {
	case c.Tools != nil && len(*c.Tools) == 0:
		if len(used) > 0 {
			problems = append(problems, "used tools for a no-tool message ("+strings.Join(used, ", ")+")")
		}
	case c.Tools != nil && len(expected) == 0:
		return []string{"skipped: none of its tools are enabled"}
	case c.Tools != nil && !slices.ContainsFunc(expected, func(t string) bool { return slices.Contains(used, t) }):
		did := strings.Join(used, ", ")
		if did == "" {
			did = "nothing"
		}
		problems = append(problems, fmt.Sprintf("expected %s, used %s", strings.Join(expected, " or "), did))
	}
	var missing []string
	for _, t := range c.Uses {
		if available.Has(t) && !slices.Contains(used, t) {
			missing = append(missing, t)
		}
	}
	if len(missing) > 0 {
		problems = append(problems, "did not use "+strings.Join(missing, ", "))
	}
	if len(used) < c.MinCalls {
		problems = append(problems, fmt.Sprintf("expected at least %d tool calls, made %d", c.MinCalls, len(used)))
	}
	if c.Answer != "" && !regexp.MustCompile("(?i)"+c.Answer).MatchString(answer) {
		problems = append(problems, fmt.Sprintf("answer does not match /%s/", c.Answer))
	}
	if c.NotAnswer != "" {
		if found := regexp.MustCompile("(?i)" + c.NotAnswer).FindString(answer); found != "" {
			problems = append(problems, fmt.Sprintf("answer contains '%s'", found))
		}
	}
	for _, name := range c.Files {
		if _, err := os.Stat(filepath.Join(workspace, name)); err != nil {
			problems = append(problems, name+" was not created")
		}
	}
	if c.Sent && len(sent) == 0 {
		problems = append(problems, "nothing was sent with send_file")
	}
	if c.Summary && !summarized {
		problems = append(problems, "the conversation was never summarized")
	}
	if strings.TrimSpace(answer) == "" {
		problems = append(problems, "empty answer")
	}
	return problems
}

type result struct {
	problems []string
	seconds  float64
	steps    int
	used     []string
}

// runCase runs a case once in a fresh conversation: each of its messages in turn, as in a chat.
func runCase(cfg *config.Config, model *config.Model, set tools.Set, box *tools.Sandbox, c Case, folder string, n int) result {
	if len(c.Image) > 0 && !model.Vision {
		return result{problems: []string{"skipped: the model doesn't read images"}}
	}
	if c.Context > 0 { // a small budget, so a short conversation is summarized
		copy := *model
		copy.Context = c.Context
		model = &copy
	}
	fail := func(err error) result { return result{problems: []string{"error: " + err.Error()}} }
	chat, err := store.OpenChat(folder, int64(n))
	if err != nil {
		return fail(err)
	}
	conv, err := chat.Conversation()
	if err != nil {
		return fail(err)
	}
	var sent []string
	key := fmt.Sprintf("eval-%d-%s", n, conv.ID())
	turn := tools.NewTurn(int64(n), conv.Workspace(), key, func(path, _ string) error {
		sent = append(sent, filepath.Base(path))
		return nil
	})
	if box != nil {
		defer box.Remove(key)
	}
	messages := c.Turns
	if len(messages) == 0 {
		messages = []string{c.Prompt}
	}
	start, answer, last := time.Now(), "", 0
	var runErr error
	for i, text := range messages {
		last = conv.Len()
		message := llm.Message{Role: "user", Content: llm.Text(text)}
		if i == 0 && len(c.Image) == 3 {
			path, err := agent.SaveUpload(conv, "photo.png", PNG(c.Image, 64))
			if err != nil {
				return fail(err)
			}
			message.Content = llm.Parts(llm.Part{Type: "text", Text: text},
				llm.Part{Type: "image_file", Path: "workspace/" + filepath.Base(path)})
		}
		if err := conv.Append(message); err != nil {
			return fail(err)
		}
		if answer, runErr = agent.Run(cfg, model, conv, set, turn, nil); runErr != nil {
			break
		}
	}
	r := result{seconds: time.Since(start).Seconds()}
	all := conv.Messages()
	for _, m := range all[last:] {
		for _, call := range m.ToolCalls {
			r.used = append(r.used, call.Function.Name)
		}
		if m.Role == "assistant" {
			r.steps++
		}
	}
	summarized := slices.ContainsFunc(all, func(m llm.Message) bool { return m.Role == "summary" })
	var llmErr *llm.Error
	switch {
	case errors.As(runErr, &llmErr):
		r.problems = []string{"model error: " + truncate(runErr.Error(), 120)}
	case runErr != nil:
		r.problems = []string{"error: " + runErr.Error()}
	default:
		r.problems = judge(c, set, r.used, answer, conv.Workspace(), sent, summarized)
	}
	return r
}

func truncate(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n])
	}
	return s
}

// Run runs the cases (only the named ones, if any) runs times each against a model (the
// default if modelName is ""), printing the results; it returns the exit code.
func Run(cfg *config.Config, modelName string, only []string, runs int) int {
	model := cfg.DefaultModel()
	if modelName != "" {
		if model = cfg.ModelNamed(modelName); model == nil {
			fmt.Printf("No model '%s'; configured: %s\n", modelName, strings.Join(cfg.ModelNames(), ", "))
			return 1
		}
	}
	var box *tools.Sandbox
	if cfg.Sandbox.Enabled {
		if b := tools.NewSandbox(cfg.Sandbox); b.Check() == "" {
			box = b
		}
	}
	set := tools.Build(cfg, box)
	all, err := Cases()
	if err != nil {
		fmt.Fprintln(os.Stderr, "lobsta: evals.toml:", err)
		return 1
	}
	var cases []Case
	for _, c := range all {
		if len(only) == 0 || slices.Contains(only, c.Name) {
			cases = append(cases, c)
		}
	}
	runs = max(runs, 1)
	fmt.Printf("model %s (%s) · tools: %s\n", model.Name, model.Model, strings.Join(set.Names(), ", "))
	if runs > 1 {
		fmt.Printf("%d cases, %d runs each\n\n", len(cases), runs)
	} else {
		fmt.Printf("%d cases\n\n", len(cases))
	}
	tmp, err := os.MkdirTemp("", "lobsta-eval-")
	if err != nil {
		fmt.Fprintln(os.Stderr, "lobsta:", err)
		return 1
	}
	defer os.RemoveAll(tmp)

	solid, scored, passes := 0, 0, 0
	totalSteps, totalTime := 0.0, 0.0
	for i, c := range cases {
		var results []result
		for r := 0; r < runs; r++ {
			results = append(results, runCase(cfg, model, set, box, c, tmp, i*runs+r))
		}
		if p := results[0].problems; len(p) > 0 && strings.HasPrefix(p[0], "skipped") {
			fmt.Printf("SKIP  %-20s %s\n", c.Name, strings.TrimPrefix(p[0], "skipped: "))
			continue
		}
		ok, seconds, steps := 0, 0.0, 0.0
		usedSet := map[string]bool{}
		for _, r := range results {
			if len(r.problems) == 0 {
				ok++
			}
			seconds += r.seconds / float64(runs)
			steps += float64(r.steps) / float64(runs)
			for _, t := range r.used {
				usedSet[t] = true
			}
		}
		scored++
		passes += ok
		if ok == runs {
			solid++
		}
		totalSteps += steps
		totalTime += seconds
		var used []string
		for t := range usedSet {
			used = append(used, t)
		}
		slices.Sort(used)
		usedText := strings.Join(used, ", ")
		if usedText == "" {
			usedText = "-"
		}
		mark, count := "FAIL", ""
		if ok == runs {
			mark = "PASS"
		}
		if runs > 1 {
			count = fmt.Sprintf("%d/%d  ", ok, runs)
		}
		fmt.Printf("%s  %s%-20s %5.0fs  %4.1f steps  tools: %s\n", mark, count, c.Name, seconds, steps, usedText)
		seen := map[string]bool{}
		for _, r := range results {
			for _, p := range r.problems {
				if !seen[p] {
					seen[p] = true
					fmt.Printf("      %s\n", p)
				}
			}
		}
	}
	if runs > 1 {
		fmt.Printf("\n%d/%d passed every run · %d/%d runs passed", solid, scored, passes, scored*runs)
	} else {
		fmt.Printf("\n%d/%d passed", solid, scored)
	}
	n := float64(max(scored, 1))
	fmt.Printf(" · %.1f steps and %.0fs per case on average\n", totalSteps/n, totalTime/n)
	if solid == scored {
		return 0
	}
	return 1
}
