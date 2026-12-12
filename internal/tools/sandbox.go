package tools

// python and send_file, run in a rootless Podman container per conversation (no daemon: code
// that escaped the container would have your user's rights, not root's).
//
// The container sees only the conversation's workspace folder (mounted at /workspace); files
// persist there, the container itself is disposable: it is removed after idle_minutes and
// recreated on the next call. Each python call is a fresh process (state lives in files), and
// whatever it leaves running is killed when it ends. Shell commands, when really needed, run
// from Python via subprocess.
//
// Limits: the internet is open (pip, downloads, APIs), but not this computer or the local
// network (a firewall in the container, set up as root before any code runs; the code itself
// runs without privileges, so it can't change it). The system is read-only and /tmp is in
// memory, so the only place on disk it can write is /workspace, which is capped at disk.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/nochinsky/lobsta/data"
	"github.com/nochinsky/lobsta/internal/config"
	"github.com/nochinsky/lobsta/internal/runes"
)

const (
	label = "lobsta.sandbox"
	// PublishedImage is built from data/Containerfile by .github/workflows/release.yml; its tag
	// moves with config.DefaultImage's.
	PublishedImage = "ghcr.io/nochinsky/lobsta-sandbox:2"
)

// checkEvery is how often the workspace's size is checked while code runs.
var checkEvery = time.Second

// Addresses the code may not reach: this computer, the local network, link-local (cloud
// metadata) and multicast. Everything else, the internet, is open.
var (
	blockedV4 = []string{"0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
		"192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3"}
	blockedV6 = []string{"::/127", "::ffff:0:0/96", "fc00::/7", "fe80::/10", "ff00::/8"}
)

// Firewall is the container's nftables rules: name lookups go to its own resolvers (often
// local addresses), and only on port 53; every other blocked address is refused at once.
func Firewall(resolvers []string) string {
	var v4, v6 []string
	for _, r := range resolvers {
		if strings.Contains(r, ":") {
			v6 = append(v6, r)
		} else {
			v4 = append(v4, r)
		}
	}
	var dns strings.Builder
	for _, fam := range []struct {
		name string
		addr []string
	}{{"ip", v4}, {"ip6", v6}} {
		if len(fam.addr) > 0 {
			fmt.Fprintf(&dns, "    %s daddr { %s } meta l4proto { udp, tcp } th dport 53 accept\n", fam.name, strings.Join(fam.addr, ", "))
		}
	}
	return "table inet lobsta {\n  chain out {\n    type filter hook output priority 0; policy accept;\n" +
		"    oif \"lo\" accept\n" + dns.String() +
		fmt.Sprintf("    ip daddr { %s } reject\n", strings.Join(blockedV4, ", ")) +
		fmt.Sprintf("    ip6 daddr { %s } reject\n  }\n}\n", strings.Join(blockedV6, ", "))
}

// Size reads "5g", "500m", "2048k" or a number of bytes.
func Size(text string) (int64, error) {
	t := strings.TrimSuffix(strings.ToLower(strings.TrimSpace(text)), "b")
	units := map[byte]float64{'k': 1 << 10, 'm': 1 << 20, 'g': 1 << 30, 't': 1 << 40}
	if t != "" {
		if unit, ok := units[t[len(t)-1]]; ok {
			n, err := strconv.ParseFloat(t[:len(t)-1], 64)
			return int64(n * unit), err
		}
	}
	return strconv.ParseInt(t, 10, 64)
}

// used is the size of the files under folder.
func used(folder string) int64 {
	var total int64
	filepath.WalkDir(folder, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if info, err := d.Info(); err == nil {
				total += info.Size()
			}
		}
		return nil
	})
	return total
}

// installHint says how to install Podman with this system's package manager.
func installHint() string {
	for _, pm := range []struct{ bin, cmd string }{
		{"pacman", "sudo pacman -S podman"}, {"dnf", "sudo dnf install podman"},
		{"zypper", "sudo zypper install podman"}, {"apt-get", "sudo apt install podman"},
	} {
		if _, err := exec.LookPath(pm.bin); err == nil {
			return pm.cmd
		}
	}
	return "install podman with your package manager"
}

// Sandbox runs code in Podman containers, one per conversation.
type Sandbox struct {
	Config  config.Sandbox
	command []string // podman, or a fake one in tests

	mu       sync.Mutex // one container start at a time
	usedMu   sync.Mutex
	lastUsed map[string]time.Time
}

// NewSandbox makes a sandbox with the podman command (tests pass a fake one).
func NewSandbox(cfg config.Sandbox, command ...string) *Sandbox {
	if len(command) == 0 {
		command = []string{"podman"}
	}
	return &Sandbox{Config: cfg, command: command, lastUsed: map[string]time.Time{}}
}

type result struct {
	out, err []byte
	code     int
}

// podman runs a podman command and waits for it (up to timeout).
func (b *Sandbox) podman(timeout time.Duration, stdin []byte, args ...string) (result, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, b.command[0], append(b.command[1:], args...)...)
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	err := cmd.Run()
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit):
		return result{out.Bytes(), errOut.Bytes(), exit.ExitCode()}, nil
	case errors.Is(err, exec.ErrNotFound):
		return result{}, fmt.Errorf("Podman is not installed: %s", installHint())
	case ctx.Err() != nil:
		return result{}, errors.New("Podman did not answer")
	case err != nil:
		return result{}, err
	}
	return result{out.Bytes(), errOut.Bytes(), 0}, nil
}

func short(b []byte, n int) string { return runes.Head(strings.TrimSpace(string(b)), n) }

// Check is "" if the sandbox can be used, otherwise what is wrong.
func (b *Sandbox) Check() string {
	r, err := b.podman(time.Minute, nil, "version", "--format", "{{.Client.Version}}")
	if err != nil {
		return err.Error()
	}
	if r.code != 0 {
		return "Podman is not usable: " + short(r.err, 200)
	}
	if !b.ImagePresent() {
		return fmt.Sprintf("sandbox image %s is missing; run: lobsta sandbox build", b.Config.Image)
	}
	return ""
}

// ImagePresent tells whether the sandbox image is there.
func (b *Sandbox) ImagePresent() bool {
	r, err := b.podman(time.Minute, nil, "image", "inspect", b.Config.Image)
	return err == nil && r.code == 0
}

// InstallImage gets the sandbox image: pulls the published one if it's this version's,
// otherwise builds it from data/Containerfile. Podman's output goes to the terminal.
func (b *Sandbox) InstallImage() error {
	stream := func(quiet bool, args ...string) error {
		cmd := exec.Command(b.command[0], append(b.command[1:], args...)...)
		cmd.Stdout = os.Stdout
		if !quiet {
			cmd.Stderr = os.Stderr
		}
		return cmd.Run()
	}
	if b.Config.Image == config.DefaultImage {
		if stream(true, "pull", PublishedImage) == nil {
			return stream(false, "tag", PublishedImage, b.Config.Image)
		}
	}
	dir, err := os.MkdirTemp("", "lobsta-sandbox-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	if err := os.WriteFile(filepath.Join(dir, "Containerfile"), data.Containerfile, 0o644); err != nil {
		return err
	}
	return stream(false, "build", "-t", b.Config.Image, dir)
}

var unsafeName = regexp.MustCompile(`[^a-zA-Z0-9_.-]`)

// Name is the container's name for a conversation's key.
func Name(key string) string { return "lobsta-" + unsafeName.ReplaceAllString(key, "-") }

var nameserver = regexp.MustCompile(`(?m)^nameserver\s+(\S+)`)

func user() string { return fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()) }

// Ensure starts the conversation's container if it isn't running, firewall included.
func (b *Sandbox) Ensure(key, workspace string) (string, error) {
	name := Name(key)
	if err := os.MkdirAll(workspace, 0o755); err != nil {
		return "", err
	}
	abs, err := filepath.Abs(workspace)
	if err != nil {
		return "", err
	}
	if real, err := filepath.EvalSymlinks(abs); err == nil {
		abs = real
	}
	limit, err := Size(b.Config.Disk)
	if err != nil {
		return "", fmt.Errorf("[sandbox] disk is not a size: %s", b.Config.Disk)
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if r, err := b.podman(time.Minute, nil, "inspect", "-f", "{{.State.Running}}", name); err != nil {
		return "", err
	} else if r.code == 0 && strings.TrimSpace(string(r.out)) == "true" {
		return name, nil
	}
	b.podman(time.Minute, nil, "rm", "-f", name)
	c := b.Config
	r, err := b.podman(2*time.Minute, nil,
		"run", "-d", "--name", name, "--label", label+"=1", "--init",
		"--userns=keep-id", // code runs as you, so files it writes in the workspace stay yours
		"--user", "0:0",    // only the idle main process: code runs as you, and can't stop it
		"--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", "HOME=/tmp",
		"--read-only", // with /tmp, /var/tmp and /run in memory (counted in --memory)
		"--memory", c.Memory, "--cpus", strconv.FormatFloat(c.CPUs, 'f', -1, 64), "--pids-limit", "512",
		"--ulimit", fmt.Sprintf("fsize=%d", limit), // no single file larger than the workspace may be
		"-v", abs+":/workspace", "-w", "/workspace",
		c.Image, "sleep", "infinity")
	if err != nil {
		return "", err
	}
	if r.code != 0 {
		return "", fmt.Errorf("cannot start sandbox: %s", short(r.err, 300))
	}
	conf, _ := b.podman(time.Minute, nil, "exec", name, "cat", "/etc/resolv.conf")
	var resolvers []string
	for _, m := range nameserver.FindAllStringSubmatch(string(conf.out), -1) {
		resolvers = append(resolvers, m[1])
	}
	r, err = b.podman(time.Minute, []byte(Firewall(resolvers)),
		"exec", "-i", "--user", "0:0", "--privileged", name, "nft", "-f", "-")
	if err != nil || r.code != 0 { // never run code without it
		b.podman(time.Minute, nil, "rm", "-f", name)
		problem := short(r.err, 200)
		if err != nil {
			problem = err.Error()
		}
		return "", fmt.Errorf("cannot set up the sandbox's firewall (%s); "+
			"if the image is older than lobsta 0.6, run: lobsta sandbox build", problem)
	}
	return name, nil
}

// stopLeftovers kills every process the code started (the idle main process runs as root
// and stays).
func (b *Sandbox) stopLeftovers(name string) {
	b.podman(time.Minute, nil, "exec", "--user", user(), name, "sh", "-c", "kill -9 -1")
}

func (b *Sandbox) touch(key string) {
	b.usedMu.Lock()
	b.lastUsed[key] = time.Now()
	b.usedMu.Unlock()
}

// output keeps the first and last part of what code prints: a program printing in a loop
// must not fill the memory.
type output struct {
	mu         sync.Mutex
	head, tail []byte
	dropped    int
}

const keepOutput = 1 << 20

func (o *output) Write(p []byte) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	n := len(p)
	if room := keepOutput - len(o.head); room > 0 {
		take := min(room, len(p))
		o.head = append(o.head, p[:take]...)
		p = p[take:]
	}
	o.tail = append(o.tail, p...)
	if extra := len(o.tail) - keepOutput; extra > 0 {
		o.dropped += extra
		o.tail = append(o.tail[:0], o.tail[extra:]...)
	}
	return n, nil
}

func (o *output) text() string {
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.dropped == 0 {
		return strings.ToValidUTF8(string(o.head)+string(o.tail), "�")
	}
	return strings.ToValidUTF8(string(o.head), "�") +
		fmt.Sprintf("\n[... %d bytes of output not kept ...]\n", o.dropped) + strings.ToValidUTF8(string(o.tail), "�")
}

// RunPython runs code in the conversation's container and returns what it printed.
func (b *Sandbox) RunPython(key, workspace, code string, turn *Turn) (string, error) {
	name, err := b.Ensure(key, workspace)
	if err != nil {
		return "", err
	}
	b.touch(key)
	t := b.Config.Timeout
	limit, _ := Size(b.Config.Disk)
	cmd := exec.Command(b.command[0], append(b.command[1:], "exec", "-i", "--user", user(), name,
		"timeout", "-k", "5", strconv.Itoa(t), "python", "-")...)
	cmd.Stdin = strings.NewReader(code)
	out := &output{}
	cmd.Stdout, cmd.Stderr = out, out
	if err := cmd.Start(); err != nil {
		return "", fmt.Errorf("cannot run podman: %v", err)
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	ctx := contextOf(turn)

	before, full := used(workspace), false
	deadline := time.NewTimer(time.Duration(t+30) * time.Second)
	defer deadline.Stop()
	tick := time.NewTicker(checkEvery)
	defer tick.Stop()
	var waitErr error
wait:
	for {
		select {
		case waitErr = <-done:
			break wait
		case <-tick.C:
			now := used(workspace)
			if full = now > limit && now > before; !full { // deleting files to get under it is fine
				continue
			}
		case <-deadline.C:
		case <-ctx.Done():
		}
		cmd.Process.Kill() // the workspace is full, the time is up, or the user stopped it
		waitErr = <-done
		break
	}
	b.stopLeftovers(name) // whatever the code left running, or is still running after a stop
	b.touch(key)

	text := strings.TrimRightFunc(out.text(), func(r rune) bool { return r == ' ' || r == '\n' || r == '\t' || r == '\r' })
	exitCode := 0
	var exit *exec.ExitError
	if errors.As(waitErr, &exit) {
		exitCode = exit.ExitCode()
	}
	switch {
	case full:
		text += fmt.Sprintf("\n[stopped: /workspace grew past its %s limit; delete files that aren't needed, or write less]",
			b.Config.Disk)
	case exitCode == 124:
		text += fmt.Sprintf("\n[timed out after %ds]", t)
	case exitCode != 0:
		text += fmt.Sprintf("\n[exit code %d]", exitCode)
	}
	if text = Clip(text, MaxResult, "print less, or save the output to a file and print the part you need"); text == "" {
		return "(no output — print() what you want to see)", nil
	}
	return text, nil
}

// Remove removes a conversation's container (its files stay).
func (b *Sandbox) Remove(key string) {
	b.usedMu.Lock()
	delete(b.lastUsed, key)
	b.usedMu.Unlock()
	b.podman(time.Minute, nil, "rm", "-f", Name(key))
}

// Keys lists the conversations with a container, whose key starts with prefix.
func (b *Sandbox) Keys(prefix string) []string {
	b.usedMu.Lock()
	defer b.usedMu.Unlock()
	var keys []string
	for k := range b.lastUsed {
		if strings.HasPrefix(k, prefix) {
			keys = append(keys, k)
		}
	}
	return keys
}

// RemoveIdle removes the containers unused for idle_minutes.
func (b *Sandbox) RemoveIdle() {
	cutoff := time.Now().Add(-time.Duration(b.Config.IdleMinutes) * time.Minute)
	b.usedMu.Lock()
	var idle []string
	for k, t := range b.lastUsed {
		if t.Before(cutoff) {
			idle = append(idle, k)
		}
	}
	b.usedMu.Unlock()
	for _, k := range idle {
		b.Remove(k)
	}
}

// RemoveAll removes every lobsta container.
func (b *Sandbox) RemoveAll() {
	r, err := b.podman(time.Minute, nil, "ps", "-aq", "--filter", "label="+label)
	if ids := strings.Fields(string(r.out)); err == nil && len(ids) > 0 {
		b.podman(2*time.Minute, nil, append([]string{"rm", "-f"}, ids...)...)
	}
	b.usedMu.Lock()
	clear(b.lastUsed)
	b.usedMu.Unlock()
}

// Tools are python and send_file.
func (b *Sandbox) Tools() []Tool {
	return []Tool{
		{
			Name: "python",
			Description: "Run Python 3 code and get its printed output. Use it for arithmetic, data analysis, files and charts. " +
				"Runs in a Linux sandbox, working directory /workspace (files the user sent are there; files you write " +
				"persist). It has internet access; numpy, pandas, matplotlib, scipy, sympy, requests and openpyxl are " +
				"installed (pip install more via subprocess). Each call " +
				"is a fresh process: print() results and save anything needed later to files.",
			Parameters: `{"type": "object", "properties": {"code": {"type": "string", "description": "Python 3 source"}}, ` +
				`"required": ["code"]}`,
			Run: func(args map[string]any, turn *Turn) (string, error) {
				return b.RunPython(turn.SandboxKey, turn.Workspace, str(args, "code"), turn)
			},
		},
		{
			Name:        "send_file",
			Description: "Send a file from /workspace to the user (images appear as photos). Use it for charts and files you made.",
			Parameters: `{"type": "object", "properties": {` +
				`"path": {"type": "string", "description": "Path inside /workspace, e.g. chart.png"}, ` +
				`"caption": {"type": "string"}}, "required": ["path"]}`,
			Run: sendFile,
		},
	}
}

// sendFile sends a file from the workspace, and nothing outside it.
func sendFile(args map[string]any, turn *Turn) (string, error) {
	rel := strings.TrimLeft(strings.TrimPrefix(str(args, "path"), "/workspace/"), "/")
	root, err := filepath.EvalSymlinks(turn.Workspace)
	if err != nil {
		return "", err
	}
	path, err := filepath.EvalSymlinks(filepath.Join(root, rel))
	inside := err == nil && strings.HasPrefix(path, root+string(filepath.Separator))
	info, statErr := os.Stat(path)
	if !inside || statErr != nil || !info.Mode().IsRegular() {
		return fmt.Sprintf("Error: no file '%s' in /workspace", rel), nil
	}
	if info.Size() > 50<<20 {
		return "Error: file is larger than Telegram's 50 MB limit", nil
	}
	if err := turn.SendFile(path, runes.Head(str(args, "caption"), 1000)); err != nil {
		return "", fmt.Errorf("could not send it: %v", err)
	}
	return "Sent " + filepath.Base(path) + " to the user.", nil
}
