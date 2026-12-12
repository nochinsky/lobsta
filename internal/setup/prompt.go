package setup

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

// prompt asks the user questions in the terminal.
type prompt struct {
	in       *bufio.Reader
	out, err io.Writer
	fd       int  // the input's file descriptor, for reading a secret without echo
	tty      bool // the input is a terminal
	defaults bool // setup --yes: every question takes its default answer (scripts, CI)
	exit     func(code int)
}

func newPrompt(in *os.File, out, errOut io.Writer) *prompt {
	_, err := getTermios(int(in.Fd()))
	return &prompt{in: bufio.NewReader(in), out: out, err: errOut, fd: int(in.Fd()), tty: err == nil, exit: os.Exit}
}

// line reads one line; the end of the input ends setup, like Ctrl+C.
func (p *prompt) line() string {
	s, err := p.in.ReadString('\n')
	if err != nil && s == "" {
		fmt.Fprintln(p.out)
		p.exit(130)
	}
	return strings.TrimSpace(s)
}

func (p *prompt) ask(question, def string) string {
	if p.defaults {
		fmt.Fprintf(p.out, "%s: %s\n", question, def)
		return def
	}
	if def != "" {
		fmt.Fprintf(p.out, "%s [%s]: ", question, def)
	} else {
		fmt.Fprintf(p.out, "%s: ", question)
	}
	if answer := p.line(); answer != "" {
		return answer
	}
	return def
}

func (p *prompt) yes(question string, def bool) bool {
	if p.defaults {
		return def
	}
	hint := "y/N"
	if def {
		hint = "Y/n"
	}
	fmt.Fprintf(p.out, "%s [%s]: ", question, hint)
	switch answer := strings.ToLower(p.line()); answer {
	case "":
		return def
	case "y", "yes":
		return true
	}
	return false
}

// choose lists options and returns the chosen one's index; def counts from 1.
func (p *prompt) choose(question string, options []string, def int) int {
	for i, o := range options {
		fmt.Fprintf(p.out, "    %d) %s\n", i+1, o)
	}
	if p.defaults {
		return def - 1
	}
	for {
		answer := p.ask(question, strconv.Itoa(def))
		if n, err := strconv.Atoi(answer); err == nil && n >= 1 && n <= len(options) {
			return n - 1
		}
	}
}

// secret reads a secret, echoing • per character: a paste is visible without being readable.
func (p *prompt) secret(question string) string {
	fmt.Fprint(p.out, question)
	old, err := getTermios(p.fd)
	if !p.tty || err != nil { // piped in: the end of the input is an empty answer
		s, _ := p.in.ReadString('\n')
		return strings.TrimSpace(s)
	}
	raw := *old
	raw.Lflag &^= syscall.ICANON | syscall.ECHO // one key at a time, no echo; Ctrl+C still works
	raw.Cc[syscall.VMIN], raw.Cc[syscall.VTIME] = 1, 0
	setTermios(p.fd, &raw)
	interrupt := make(chan os.Signal, 1)
	signal.Notify(interrupt, os.Interrupt)
	done := make(chan struct{})
	go func() {
		select {
		case <-interrupt: // leave the terminal as it was
			setTermios(p.fd, old)
			fmt.Fprintln(p.out)
			p.exit(130)
		case <-done:
		}
	}()
	defer func() {
		close(done)
		signal.Stop(interrupt)
		setTermios(p.fd, old)
		fmt.Fprintln(p.out)
	}()
	var chars []byte
	for {
		c, err := p.in.ReadByte()
		if err != nil || c == '\r' || c == '\n' {
			break
		}
		switch {
		case c == 0x7f || c == '\b':
			if len(chars) > 0 {
				chars = chars[:len(chars)-1]
				fmt.Fprint(p.out, "\b \b")
			}
		case c >= ' ':
			chars = append(chars, c)
			fmt.Fprint(p.out, "•")
		}
	}
	return strings.TrimSpace(strings.ToValidUTF8(string(chars), "�"))
}

func getTermios(fd int) (*syscall.Termios, error) {
	t := &syscall.Termios{}
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.TCGETS, uintptr(unsafe.Pointer(t))); errno != 0 {
		return nil, errno
	}
	return t, nil
}

func setTermios(fd int, t *syscall.Termios) {
	syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), syscall.TCSETS, uintptr(unsafe.Pointer(t)))
}
