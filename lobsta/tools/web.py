"""web_search and fetch.

Search providers: Exa's MCP endpoint (default; free, no key, a key raises the limits), the Brave
Search API (key), or your own SearXNG instance (JSON format enabled). With Exa, pages are also
read through Exa, so sites see Exa rather than this machine; otherwise, and whenever Exa cannot
read a page, fetch downloads it directly and converts it to plain text."""
from __future__ import annotations

import html.parser
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from lobsta import __version__
from lobsta.tools import Tool

EXA_MCP = "https://mcp.exa.ai/mcp"
BRAVE_SEARCH = "https://api.search.brave.com/res/v1/web/search"
UA = f"lobsta/{__version__}"


def exa(tool: str, arguments: dict, api_key: str = "", timeout: float = 60) -> str:
    url = f"{EXA_MCP}?tools={tool}" + (f"&exaApiKey={api_key}" if api_key else "")
    req = urllib.request.Request(url, method="POST", data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        hint = " (rate limit; add an Exa API key in config.toml)" if e.code == 429 else ""
        raise RuntimeError(f"Exa returned HTTP {e.code}{hint}") from None
    reply = None
    for line in body.splitlines():
        if line.startswith("data:") and line[5:].strip():
            reply = json.loads(line[5:])
            break
    reply = reply or json.loads(body)
    if "error" in reply:
        raise RuntimeError(f"Exa error: {reply['error'].get('message', reply['error'])}")
    result = reply.get("result", {})
    text = "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    if result.get("isError"):
        raise RuntimeError(text[:300] or "Exa tool error")
    return text


class _Text(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "form"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(page: str) -> str:
    p = _Text()
    p.feed(page)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def check_public(url: str):
    """fetch runs on this machine, so it only reads the public web: a page the model read must
    not be able to send it to services on this machine or the local network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only http(s) URLs")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 80)}
    except (socket.gaierror, UnicodeError):
        raise ValueError(f"cannot resolve {parts.hostname}") from None
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise ValueError(f"{parts.hostname} is a local or private address; fetch reads public web pages only")


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_PublicRedirects)


def direct_fetch(url: str, max_chars: int) -> str:
    check_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,text/plain,*/*;q=0.5"})
    with _opener.open(req, timeout=30) as r:
        kind = r.headers.get_content_type()
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    if not kind.startswith("text/") and kind not in ("application/json", "application/xml", "application/xhtml+xml"):
        raise ValueError(f"{kind} is not text; download it with python in the sandbox instead")
    text = raw.decode(charset, errors="replace")
    return (html_to_text(text) if "html" in kind else text)[:max_chars]


def get_json(url: str, headers: dict | None = None, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} from {urlsplit(url).hostname}") from None


def format_results(results: list[dict]) -> str:
    """Search results as text in the same shape for every provider."""
    blocks = []
    for r in results:
        lines = [f"Title: {r.get('title') or '(untitled)'}", f"URL: {r.get('url', '')}"]
        if r.get("date"):
            lines.append(f"Published: {r['date']}")
        if r.get("text"):
            lines.append(f"Highlights: {html_to_text(r['text'])}")
        blocks.append("\n".join(lines))
    return "\n\n---\n\n".join(blocks) or "No results."


def brave_search(query: str, n: int, key: str) -> str:
    data = get_json(f"{BRAVE_SEARCH}?{urlencode({'q': query, 'count': n})}",
                    {"X-Subscription-Token": key})
    return format_results([{"title": r.get("title"), "url": r.get("url"), "date": r.get("age"),
                            "text": " ".join([r.get("description", ""), *r.get("extra_snippets", [])])}
                           for r in (data.get("web") or {}).get("results", [])[:n]])


def searxng_search(query: str, n: int, base_url: str) -> str:
    data = get_json(f"{base_url}/search?{urlencode({'q': query, 'format': 'json'})}")
    return format_results([{"title": r.get("title"), "url": r.get("url"), "date": r.get("publishedDate"),
                            "text": r.get("content")} for r in data.get("results", [])[:n]])


def tools(config) -> list[Tool]:
    s = config.search
    providers = {
        "exa": lambda q, n: exa("web_search_exa", {"query": q, "numResults": n}, s.exa_api_key) or "No results.",
        "brave": lambda q, n: brave_search(q, n, s.brave_api_key),
        "searxng": lambda q, n: searxng_search(q, n, s.searxng_url),
    }

    def search(args, turn):
        query = str(args.get("query", "")).strip()
        if not query:
            return "Error: empty query"
        return providers[s.provider](query, max(1, min(int(args.get("num_results", 5)), 10)))

    def fetch(args, turn):
        urls = args.get("urls") or ([args["url"]] if args.get("url") else [])
        urls = [str(u) for u in urls][:5]
        if not urls:
            return "Error: give urls"
        max_chars = max(500, min(int(args.get("max_chars", 8000)), 30000))
        if s.provider == "exa":   # Exa reads pages for us (handles JS pages and PDFs; sites see Exa, not us)
            try:
                text = exa("web_fetch_exa", {"urls": urls, "maxCharacters": max_chars}, s.exa_api_key)
                if text.strip():
                    return text
            except Exception:
                pass
        out = []
        for u in urls:
            try:
                out.append(f"URL: {u}\n\n{direct_fetch(u, max_chars)}")
            except Exception as e:
                out.append(f"URL: {u}\nError: {e}")
        return "\n\n---\n\n".join(out)

    def host(u) -> str:
        return urlsplit(str(u)).hostname or str(u)

    return [
        Tool("web_search",
             "Search the web. Use for anything current or checkable (news, prices, releases, weather, people, "
             "events, facts you are unsure of). Returns titles, URLs, dates and highlights.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "A descriptive natural-language query"},
                 "num_results": {"type": "integer", "description": "1-10, default 5"}}, "required": ["query"]},
             search, lambda a: f"🔎 {str(a.get('query', ''))[:100]}"),
        Tool("fetch",
             "Read web pages as text (articles, docs, PDFs). Use after web_search when highlights are not enough.",
             {"type": "object", "properties": {
                 "urls": {"type": "array", "items": {"type": "string"}, "description": "1-5 URLs"},
                 "max_chars": {"type": "integer", "description": "Per page, default 8000"}}, "required": ["urls"]},
             fetch, lambda a: "📖 " + ", ".join(host(u) for u in (a.get("urls") or [a.get("url", "")]))[:100]),
    ]
