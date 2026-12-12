package tools

// Reading a page directly, when Exa can't: from public addresses only.

import (
	"context"
	"errors"
	"fmt"
	"html"
	"io"
	"mime"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"regexp"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/nochinsky/lobsta/internal/version"
)

// Addresses that are not the public internet: this computer, the local network, link-local
// (cloud metadata), multicast, and ranges reserved for documentation, benchmarks and the future.
var nonPublic = func() []netip.Prefix {
	var out []netip.Prefix
	for _, p := range []string{
		"0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
		"192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
		"224.0.0.0/3",
		"::/127", "64:ff9b:1::/48", "100::/64", "2001::/23", "2001:db8::/32", "2002::/16", "fc00::/7", "fe80::/10",
		"ff00::/8",
	} {
		out = append(out, netip.MustParsePrefix(p))
	}
	return out
}()

// IsPublic tells whether an address is on the public internet.
func IsPublic(addr netip.Addr) bool {
	addr = addr.Unmap() // ::ffff:127.0.0.1 is 127.0.0.1
	if !addr.IsValid() {
		return false
	}
	for _, p := range nonPublic {
		if p.Contains(addr) {
			return false
		}
	}
	return true
}

var errLocal = errors.New("a local or private address; fetch reads public web pages only")

// pageClient only connects to public addresses. The check is made on the address actually
// connected to, so neither a redirect nor a name that resolves differently the second time
// can reach this machine or the local network.
var pageClient = &http.Client{
	Transport: &http.Transport{
		Proxy: nil,
		DialContext: (&net.Dialer{
			Timeout: 30 * time.Second,
			Control: func(network, address string, _ syscall.RawConn) error {
				ap, err := netip.ParseAddrPort(address)
				if err != nil || !IsPublic(ap.Addr()) {
					return errLocal
				}
				return nil
			},
		}).DialContext,
		TLSHandshakeTimeout:   15 * time.Second,
		ResponseHeaderTimeout: 30 * time.Second,
	},
	CheckRedirect: func(req *http.Request, via []*http.Request) error {
		if len(via) >= 10 {
			return errors.New("too many redirects")
		}
		return checkURL(req.URL)
	},
}

// checkURL refuses what fetch doesn't read: other schemes, and hosts that are local or
// private by name or address (said here with the host's name; the dialer checks again).
func checkURL(u *url.URL) error {
	if (u.Scheme != "http" && u.Scheme != "https") || u.Hostname() == "" {
		return errors.New("only http(s) URLs")
	}
	host := u.Hostname()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil || len(addrs) == 0 {
		return fmt.Errorf("cannot resolve %s", host)
	}
	for _, a := range addrs {
		if !IsPublic(a) {
			return fmt.Errorf("%s is %w", host, errLocal)
		}
	}
	return nil
}

// DirectFetch downloads a page from here and returns it as text (at most 3 MB of it).
func DirectFetch(ctx context.Context, address string) (string, error) {
	u, err := url.Parse(address)
	if err != nil {
		return "", errors.New("not a URL")
	}
	if err := checkURL(u); err != nil {
		return "", err
	}
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("User-Agent", version.UserAgent())
	req.Header.Set("Accept", "text/html,text/plain,*/*;q=0.5")
	resp, err := pageClient.Do(req)
	if err != nil {
		return "", unwrapURL(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return "", fmt.Errorf("HTTP Error %d: %s", resp.StatusCode, http.StatusText(resp.StatusCode))
	}
	kind, params, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if kind == "" {
		kind = "text/plain"
	}
	if !strings.HasPrefix(kind, "text/") && kind != "application/json" && kind != "application/xml" &&
		kind != "application/xhtml+xml" {
		return "", fmt.Errorf("%s is not text; download it with python in the sandbox instead", kind)
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 3_000_000))
	if err != nil {
		return "", unwrapURL(err)
	}
	text := decode(raw, params["charset"])
	if strings.Contains(kind, "html") {
		return HTMLToText(text), nil
	}
	return text, nil
}

func unwrapURL(err error) error {
	var uerr *url.Error
	if errors.As(err, &uerr) {
		return uerr.Err
	}
	return err
}

// windows1252 are the characters of bytes 0x80-0x9f in Windows-1252 (the rest is Latin-1).
var windows1252 = []rune("€\u0081‚ƒ„…†‡ˆ‰Š‹Œ\u008dŽ\u008f\u0090‘’“”•–—˜™š›œ\u009džŸ")

// decode turns a page's bytes into text: UTF-8, or the legacy Western encodings; anything
// unreadable becomes �.
func decode(raw []byte, charset string) string {
	switch strings.ToLower(strings.TrimSpace(charset)) {
	case "iso-8859-1", "latin1", "latin-1", "windows-1252", "cp1252", "us-ascii", "ascii":
		if utf8.Valid(raw) && strings.EqualFold(charset, "us-ascii") {
			return string(raw)
		}
		out := make([]rune, len(raw))
		for i, b := range raw {
			if b >= 0x80 && b <= 0x9f {
				out[i] = windows1252[b-0x80]
			} else {
				out[i] = rune(b)
			}
		}
		return string(out)
	}
	return strings.ToValidUTF8(string(raw), "�")
}

var (
	skipTags  = map[string]bool{"script": true, "style": true, "noscript": true, "svg": true, "head": true, "nav": true, "footer": true, "form": true}
	blockTags = map[string]bool{"p": true, "div": true, "br": true, "li": true, "tr": true, "h1": true, "h2": true, "h3": true,
		"h4": true, "h5": true, "h6": true, "section": true, "article": true, "pre": true}
	spaces     = regexp.MustCompile(`[ \t\r\f\v]+`)
	blankLines = regexp.MustCompile(`\n\s*\n+`)
)

// HTMLToText is a page's readable text: scripts, styles, navigation and forms left out, a
// line break per block.
func HTMLToText(page string) string {
	var out strings.Builder
	skip := 0
	lower := asciiLower(page) // same length as page, so its indexes are page's
	for i := 0; i < len(page); {
		if page[i] != '<' {
			j := strings.IndexByte(page[i:], '<')
			if j < 0 {
				j = len(page) - i
			}
			if skip == 0 {
				out.WriteString(html.UnescapeString(page[i : i+j]))
			}
			i += j
			continue
		}
		switch {
		case strings.HasPrefix(page[i:], "<!--"):
			end := strings.Index(page[i+4:], "-->")
			if end < 0 {
				return finish(out.String())
			}
			i += 4 + end + 3
			continue
		case strings.HasPrefix(page[i:], "<!") || strings.HasPrefix(page[i:], "<?"):
			end := strings.IndexByte(page[i:], '>')
			if end < 0 {
				return finish(out.String())
			}
			i += end + 1
			continue
		}
		closing := i+1 < len(page) && page[i+1] == '/'
		start := i + 1
		if closing {
			start++
		}
		j := start
		for j < len(page) && (isASCIILetter(page[j]) || j > start && (page[j] >= '0' && page[j] <= '9' || page[j] == '-' || page[j] == ':')) {
			j++
		}
		if j == start { // not a tag: a lone <
			if skip == 0 {
				out.WriteByte('<')
			}
			i++
			continue
		}
		name := lower[start:j]
		end := tagEnd(page, j)
		if end < 0 {
			return finish(out.String())
		}
		i = end
		if closing {
			if skipTags[name] && skip > 0 {
				skip--
			}
			continue
		}
		selfClosing := page[end-2] == '/'
		if skipTags[name] {
			if !selfClosing {
				skip++
			}
		} else if blockTags[name] {
			out.WriteByte('\n')
		}
		if name == "script" || name == "style" { // their content is not markup: skip to its end
			k := strings.Index(lower[i:], "</"+name)
			if k < 0 {
				return finish(out.String())
			}
			i += k
		}
	}
	return finish(out.String())
}

func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if c >= 'A' && c <= 'Z' {
			b[i] = c + 'a' - 'A'
		}
	}
	return string(b)
}

func isASCIILetter(b byte) bool { return b >= 'a' && b <= 'z' || b >= 'A' && b <= 'Z' }

// tagEnd is the index after a tag's closing >, skipping quoted attribute values; -1 if none.
func tagEnd(page string, i int) int {
	var quote byte
	for ; i < len(page); i++ {
		switch c := page[i]; {
		case quote != 0:
			if c == quote {
				quote = 0
			}
		case c == '"' || c == '\'':
			quote = c
		case c == '>':
			return i + 1
		}
	}
	return -1
}

func finish(text string) string {
	text = spaces.ReplaceAllString(text, " ")
	return strings.TrimSpace(blankLines.ReplaceAllString(text, "\n\n"))
}
