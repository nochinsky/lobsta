"""web_search and fetch through Exa's MCP endpoint (free, no key; a key raises the limits).
Pages are fetched by Exa, so sites see Exa rather than this machine. If Exa cannot read a page,
fetch falls back to a direct download converted to plain text."""
from __future__ import annotations

import html.parser
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from lobsta import __version__
from lobsta.tools import Tool

EXA_MCP = "https://mcp.exa.ai/mcp"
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


def direct_fetch(url: str, max_chars: int) -> str:
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,text/plain,*/*;q=0.5"})
    with urllib.request.urlopen(req, timeout=30) as r:
        kind = r.headers.get_content_type()
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    if not kind.startswith("text/") and kind not in ("application/json", "application/xml", "application/xhtml+xml"):
        raise ValueError(f"{kind} is not text; download it with python in the sandbox instead")
    text = raw.decode(charset, errors="replace")
    return (html_to_text(text) if "html" in kind else text)[:max_chars]


def tools(config) -> list[Tool]:
    key = config.exa_api_key

    def search(args, turn):
        query = str(args.get("query", "")).strip()
        if not query:
            return "Error: empty query"
        n = max(1, min(int(args.get("num_results", 5)), 10))
        return exa("web_search_exa", {"query": query, "numResults": n}, key) or "No results."

    def fetch(args, turn):
        urls = args.get("urls") or ([args["url"]] if args.get("url") else [])
        urls = [str(u) for u in urls][:5]
        if not urls:
            return "Error: give urls"
        max_chars = max(500, min(int(args.get("max_chars", 8000)), 30000))
        try:
            text = exa("web_fetch_exa", {"urls": urls, "maxCharacters": max_chars}, key)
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

    host = lambda u: urlsplit(str(u)).hostname or str(u)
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
