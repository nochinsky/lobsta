package tools

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nochinsky/lobsta/internal/config"
)

// The test binary doubles as a fake podman: with LOBSTA_FAKE_PODMAN set to a folder, it logs
// its arguments there and acts like podman would.
func TestMain(m *testing.M) {
	if dir := os.Getenv("LOBSTA_FAKE_PODMAN"); dir != "" {
		os.Exit(fakePodman(dir, os.Args[1:]))
	}
	os.Exit(m.Run())
}

func fakePodman(dir string, args []string) int {
	f, _ := os.OpenFile(filepath.Join(dir, "podman.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	line, _ := json.Marshal(args)
	f.Write(append(line, '\n'))
	f.Close()
	state := filepath.Join(dir, "podman.workspace")
	switch {
	case args[0] == "run": // remember the workspace, as a real container would mount it
		v := args[slices.Index(args, "-v")+1]
		os.WriteFile(state, []byte(strings.Split(v, ":")[0]), 0o600)
	case args[0] == "exec" && slices.Contains(args, "cat"):
		fmt.Println("nameserver 169.254.1.1\nnameserver 10.255.255.254\nnameserver fd00::1")
	case args[0] == "exec" && slices.Contains(args, "nft"):
		rules, _ := io.ReadAll(os.Stdin)
		os.WriteFile(filepath.Join(dir, "podman.nft"), rules, 0o600)
		if os.Getenv("FAKE_NFT_FAILS") != "" {
			return 1
		}
	case args[0] == "exec" && slices.Contains(args, "python"): // the code: write 2 KB, then keep running
		io.ReadAll(os.Stdin)
		workspace, _ := os.ReadFile(state)
		os.WriteFile(filepath.Join(string(workspace), "big"), make([]byte, 2048), 0o600)
		fmt.Println("writing")
		time.Sleep(10 * time.Second)
	case args[0] == "inspect": // running once started
		if _, err := os.Stat(state); err != nil {
			return 1
		}
		fmt.Println("true")
	}
	return 0
}

func fakeBox(t *testing.T, cfg config.Sandbox) (*Sandbox, string, func() [][]string) {
	dir := t.TempDir()
	t.Setenv("LOBSTA_FAKE_PODMAN", dir)
	calls := func() [][]string {
		data, _ := os.ReadFile(filepath.Join(dir, "podman.log"))
		var out [][]string
		for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
			var call []string
			json.Unmarshal([]byte(line), &call)
			out = append(out, call)
		}
		return out
	}
	return NewSandbox(cfg, os.Args[0]), dir, calls
}

func find(calls [][]string, match func([]string) bool) []string {
	for _, c := range calls {
		if match(c) {
			return c
		}
	}
	return nil
}

func after(call []string, flag string) string { return call[slices.Index(call, flag)+1] }

func TestContainerIsLockedDownAndRunsAsTheUser(t *testing.T) {
	box, dir, calls := fakeBox(t, config.DefaultSandbox())
	if _, err := box.Ensure("1-x", filepath.Join(dir, "ws")); err != nil {
		t.Fatal(err)
	}
	run := find(calls(), func(c []string) bool { return c[0] == "run" })
	for _, flag := range []string{"--userns=keep-id", "--init", "HOME=/tmp", "no-new-privileges", "--read-only"} {
		if !slices.Contains(run, flag) {
			t.Errorf("no %s", flag)
		}
	}
	if after(run, "--cap-drop") != "ALL" || after(run, "--ulimit") != fmt.Sprintf("fsize=%d", 5<<30) ||
		after(run, "-v") != filepath.Join(dir, "ws")+":/workspace" {
		t.Errorf("run %q", run)
	}
	nft := find(calls(), func(c []string) bool { return slices.Contains(c, "nft") })
	if !reflect.DeepEqual(nft[:5], []string{"exec", "-i", "--user", "0:0", "--privileged"}) {
		t.Errorf("nft %q: set up as root, before any code", nft)
	}
	rules, _ := os.ReadFile(filepath.Join(dir, "podman.nft"))
	for _, want := range []string{"ip daddr { 169.254.1.1, 10.255.255.254 } meta l4proto { udp, tcp } th dport 53 accept",
		"ip6 daddr { fd00::1 } meta l4proto", "192.168.0.0/16", "fc00::/7"} {
		if !strings.Contains(string(rules), want) {
			t.Errorf("rules lack %q", want)
		}
	}
}

func TestNoContainerIsLeftWithoutItsFirewall(t *testing.T) {
	box, dir, calls := fakeBox(t, config.DefaultSandbox())
	t.Setenv("FAKE_NFT_FAILS", "1")
	_, err := box.Ensure("1-x", filepath.Join(dir, "ws"))
	if err == nil || !strings.Contains(err.Error(), "firewall") || !strings.Contains(err.Error(), "lobsta sandbox build") {
		t.Errorf("error %v", err)
	}
	if all := calls(); !reflect.DeepEqual(all[len(all)-1], []string{"rm", "-f", "lobsta-1-x"}) {
		t.Errorf("last call %q", all[len(all)-1])
	}
}

func TestCodeIsStoppedWhenTheWorkspaceOutgrowsItsLimit(t *testing.T) {
	cfg := config.DefaultSandbox()
	cfg.Disk = "1k"
	box, dir, calls := fakeBox(t, cfg)
	old := checkEvery
	checkEvery = 200 * time.Millisecond
	defer func() { checkEvery = old }()
	start := time.Now()
	out, err := box.RunPython("1-x", filepath.Join(dir, "ws"), "write a lot", nil)
	if err != nil || time.Since(start) > 8*time.Second || !strings.Contains(out, "[stopped: /workspace grew past its 1k limit") {
		t.Fatalf("%q %v after %s", out, err, time.Since(start))
	}
	me := fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid())
	code := find(calls(), func(c []string) bool { return slices.Contains(c, "python") })
	if !reflect.DeepEqual(code[:4], []string{"exec", "-i", "--user", me}) {
		t.Errorf("code %q: runs as the user", code)
	}
	if find(calls(), func(c []string) bool {
		return reflect.DeepEqual(c, []string{"exec", "--user", me, "lobsta-1-x", "sh", "-c", "kill -9 -1"})
	}) == nil {
		t.Error("what it left running is not stopped")
	}
}

func TestStopEndsTheCode(t *testing.T) {
	box, dir, _ := fakeBox(t, config.DefaultSandbox())
	turn := NewTurn(1, filepath.Join(dir, "ws"), "1-x", nil)
	if _, err := box.Ensure("1-x", turn.Workspace); err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(300*time.Millisecond, turn.Stop)
	start := time.Now()
	if _, err := box.RunPython("1-x", turn.Workspace, "loop", turn); err != nil || time.Since(start) > 5*time.Second {
		t.Errorf("%v after %s", err, time.Since(start))
	}
}

func TestMissingPodmanIsExplained(t *testing.T) {
	box := NewSandbox(config.DefaultSandbox(), "lobsta-test-no-podman")
	if problem := box.Check(); !strings.Contains(problem, "Podman is not installed") {
		t.Errorf("check: %q", problem)
	}
}

func TestSizes(t *testing.T) {
	for in, want := range map[string]int64{"5g": 5 << 30, "500M": 500 << 20, "2kb": 2048, "1024": 1024, "1.5g": 3 << 29} {
		if got, err := Size(in); got != want || err != nil {
			t.Errorf("%s: %d %v", in, got, err)
		}
	}
	if _, err := Size("lots"); err == nil {
		t.Error("lots is a size")
	}
}

func TestSendFileStaysInTheWorkspace(t *testing.T) {
	ws, outside := t.TempDir(), t.TempDir()
	os.WriteFile(filepath.Join(ws, "chart.png"), []byte("png"), 0o600)
	os.WriteFile(filepath.Join(outside, "secret"), []byte("s"), 0o600)
	os.Symlink(filepath.Join(outside, "secret"), filepath.Join(ws, "link"))
	var sent []string
	turn := NewTurn(1, ws, "1-x", func(path, caption string) error { sent = append(sent, filepath.Base(path)+"|"+caption); return nil })
	for path, want := range map[string]string{
		"/workspace/chart.png": "Sent chart.png to the user.", "chart.png": "Sent chart.png to the user.",
		"../" + filepath.Base(outside) + "/secret": "Error: no file", "link": "Error: no file",
		"/etc/passwd": "Error: no file", "missing.txt": "Error: no file", ".": "Error: no file",
	} {
		if got, _ := sendFile(map[string]any{"path": path, "caption": "c"}, turn); !strings.HasPrefix(got, want) {
			t.Errorf("%s: %q", path, got)
		}
	}
	if !reflect.DeepEqual(sent, []string{"chart.png|c", "chart.png|c"}) {
		t.Errorf("sent %q", sent)
	}
}
