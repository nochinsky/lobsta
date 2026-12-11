"""web_search and fetch.

Search goes through Exa's MCP endpoint: free without a key (rate-limited), a free key lifts the
limits. Pages are read through Exa too, so sites see Exa rather than this machine; whenever Exa
cannot read a page, fetch downloads it directly and converts it to plain text."""
from __future__ import annotations

import html.parser
import ipaddress
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from lobsta import __version__
from lobsta.tools import MAX_RESULT, Tool

EXA_MCP = "https://mcp.exa.ai/mcp"
UA = f"lobsta/{__version__}"
RETRY = (2, 5, 15)   # seconds to wait after HTTP 429 before trying again
NO_CREDITS = "your Exa key has no credits left (dashboard.exa.ai); searching on the free tier, which is rate-limited"
PAUSE = 60   # seconds without Exa after its rate limit: it lasts minutes, and each try costs the model a step
RATE_LIMITED = "Exa's rate limit: searches pause for a minute; reading pages still works"
# what the model gets instead: without it, it kept retrying and scraping search pages until its step limit
UNAVAILABLE = ("Search is unavailable for now (rate limit). Don't search again for this message: answer from what "
               "you know and what you have read, and tell the user search was unavailable.")
# Exa ends a cut page with how to read on, in the terms of its own tool
EXA_MORE = re.compile(r"\[Showing characters (\d+) to (\d+)\. Call web_fetch_exa with this URL and offset=\d+ to read more\.\]")
log = logging.getLogger("lobsta.web")


def exa(tool: str, arguments: dict, api_key: str = "", timeout: float = 60) -> str:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": UA}
    if api_key:
        headers["x-api-key"] = api_key
    req = urllib.request.Request(f"{EXA_MCP}?tools={tool}", method="POST", headers=headers, data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).encode())
    for wait in (*RETRY, None):   # a rate limit is per moment: wait a little and try again
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as e:
            e.close()
            if e.code != 429 or wait is None:
                hint = " (free tier's rate limit: add a free Exa key with  lobsta setup)" if e.code == 429 and \
                    not api_key else " (rate limit)" if e.code == 429 else ""
                raise RuntimeError(f"Exa returned HTTP {e.code}{hint}") from None
            time.sleep(wait)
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


def results(text: str, limit: int) -> str:
    """Search results within limit, empty fields dropped. Exa's highlights vary from a line to
    11,000 characters per result; clipped as one block, the results in the middle lost most of
    their text. Each result gets an equal share, and the room short ones leave goes to the rest."""
    more = " [... fetch the URL to read more]"
    blocks = [re.sub(r"(?m)^(Published|Author): N/A\n?", "", b).strip()
              for b in re.split(r"(?m)^(?=Title: )", text) if b.strip()]
    left, caps = limit - 2 * len(blocks), {}
    for k, i in enumerate(sorted(range(len(blocks)), key=lambda i: len(blocks[i]))):
        caps[i] = min(len(blocks[i]), left // (len(blocks) - k))
        left -= caps[i]
    return "\n\n".join(b if len(b) <= caps[i] else b[:caps[i] - len(more)].rstrip() + more
                        for i, b in enumerate(blocks))


def rate_limited(error: Exception) -> bool:
    """HTTP 429, or the same said in a tool error (Exa's MCP does both)."""
    first = str(error).split("\n", 1)[0].lower()
    return bool(re.search(r"\b429\b", first)) or "rate limit" in first


def more(start: int, end: int, total: int = 0) -> str:
    """The note at the end of a cut page."""
    return f"[Showing characters {start} to {end}{f' of {total}' if total else ''}: fetch this URL with offset={end} to read more.]"


def no_credits(error: Exception) -> bool:
    """Exa's HTTP 402: the key is real, but its account has no credits left (or none yet)."""
    return bool(re.search(r"\b402\b", str(error).split("\n", 1)[0]))


def check(search) -> tuple[bool | None, str]:
    """For lobsta doctor: (True ok / None works, but not as set up, detail). Raises if search
    doesn't work at all. The key is tried on its own: lobsta falls back to the free tier when
    it has no credits, which would hide that."""
    query = {"query": "python.org", "numResults": 1}
    if search.exa_api_key:
        try:
            exa("web_search_exa", query, search.exa_api_key)
            return True, "Exa (your key)"
        except RuntimeError as e:
            if not no_credits(e):
                raise
        exa("web_search_exa", query)
        return None, NO_CREDITS[0].upper() + NO_CREDITS[1:]
    exa("web_search_exa", query)
    return True, "Exa free tier (rate-limited; a free key lifts that: lobsta setup)"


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


def direct_fetch(url: str) -> str:
    """A page as text, downloaded from here (at most 3 MB of it)."""
    check_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,text/plain,*/*;q=0.5"})
    with _opener.open(req, timeout=30) as r:
        kind = r.headers.get_content_type()
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    if not kind.startswith("text/") and kind not in ("application/json", "application/xml", "application/xhtml+xml"):
        raise ValueError(f"{kind} is not text; download it with python in the sandbox instead")
    text = raw.decode(charset, errors="replace")
    return html_to_text(text) if "html" in kind else text


def tools(config) -> list[Tool]:
    s = config.search
    told = []

    paused = [0.0]   # until when Exa is skipped, after its rate limit

    def exa_or_free_tier(tool: str, arguments: dict) -> str:
        try:
            return exa(tool, arguments, s.exa_api_key)
        except RuntimeError as e:   # the key's account ran out of credits: the free tier still works
            if s.exa_api_key and no_credits(e):
                if not told:
                    log.warning(NO_CREDITS)
                    told.append(True)
                return exa(tool, arguments)
            raise

    def call(tool: str, arguments: dict) -> str:
        if time.time() < paused[0]:
            raise RuntimeError("Exa rate limit (paused)")
        try:
            return exa_or_free_tier(tool, arguments)
        except RuntimeError as e:
            if rate_limited(e):
                log.warning(RATE_LIMITED)
                paused[0] = time.time() + PAUSE
            raise

    def search(args, turn):
        query = str(args.get("query", "")).strip()
        if not query:
            return "Error: empty query"
        n = max(1, min(int(args.get("num_results", 5)), 10))
        try:
            found = call("web_search_exa", {"query": query, "numResults": n})
        except RuntimeError as e:
            if rate_limited(e):
                return UNAVAILABLE
            raise
        return results(found, MAX_RESULT) or "No results."

    def fetch(args, turn):
        urls = args.get("urls") or ([args["url"]] if args.get("url") else [])
        urls = [str(u) for u in urls][:5]
        if not urls:
            return "Error: give urls"
        try:
            offset = max(0, int(args.get("offset") or 0))
        except (TypeError, ValueError):
            return "Error: offset must be a whole number"
        share = MAX_RESULT // len(urls) - 300   # the pages share one result; room for titles and notes
        text = ""
        try:   # Exa reads pages for us (handles JS pages and PDFs; sites see Exa, not us)
            text = call("web_fetch_exa", {"urls": urls, "maxCharacters": share, **({"offset": offset} if offset else {})})
        except Exception:
            pass
        if text.strip():
            return EXA_MORE.sub(lambda m: more(int(m[1]), int(m[2])), text).replace("web_fetch_exa", "fetch")
        out = []
        for u in urls:
            try:
                page = direct_fetch(u)
            except Exception as e:
                out.append(f"URL: {u}\nError: {e}")
                continue
            part = page[offset:offset + share]
            if not part:
                out.append(f"URL: {u}\nError: offset {offset} is past the end of the page ({len(page)} characters)")
            else:
                end = offset + len(part)
                out.append(f"URL: {u}\n\n{part}" + (f"\n\n{more(offset, end, len(page))}" if end < len(page) else ""))
        return "\n\n---\n\n".join(out)

    return [
        Tool("web_search",
             "Search the web. Use for anything current or checkable (news, prices, releases, weather, people, "
             "events, facts you are unsure of). Returns titles, URLs, dates and highlights.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "A descriptive natural-language query"},
                 "num_results": {"type": "integer", "description": "1-10, default 5"}}, "required": ["query"]},
             search),
        Tool("fetch",
             "Read web pages as text (articles, docs, PDFs). Use after web_search when highlights are not enough. "
             "The pages share about 6,000 characters: fetch fewer pages at once to read more of each. A page that "
             "was cut ends with the offset to read on from.",
             {"type": "object", "properties": {
                 "urls": {"type": "array", "items": {"type": "string"}, "description": "1-5 URLs"},
                 "offset": {"type": "integer", "description": "Where to start reading, from the note at the end "
                                                              "of a cut page (default 0)"}},
              "required": ["urls"]},
             fetch),
    ]
