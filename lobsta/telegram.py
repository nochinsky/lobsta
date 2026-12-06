"""Telegram Bot API over HTTPS (long polling; nothing listens for incoming connections)."""
from __future__ import annotations

import json
import mimetypes
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from lobsta import __version__


RICH_LIMIT = 30000   # rich messages hold 32,768 characters; leave room for Telegram's own counting


class TelegramError(Exception):
    def __init__(self, message: str, retry_after: int = 0, network: bool = False):
        super().__init__(message)
        self.retry_after, self.network = retry_after, network


class Telegram:
    def __init__(self, token: str):
        self.api = f"https://api.telegram.org/bot{token}/"
        self.files = f"https://api.telegram.org/file/bot{token}/"

    def _send(self, req: urllib.request.Request, timeout: float):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            try:
                data = json.load(e)
            except Exception:
                raise TelegramError(f"HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TelegramError(f"network: {getattr(e, 'reason', e)}", network=True) from None
        if not data.get("ok"):
            retry = (data.get("parameters") or {}).get("retry_after", 0)
            raise TelegramError(data.get("description", "Telegram error"), retry)
        return data["result"]

    def call(self, method: str, _timeout: float = 30, **params):
        """Bot API method; _timeout is the HTTP timeout (Telegram has its own "timeout" parameter)."""
        req = urllib.request.Request(self.api + method, data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": f"lobsta/{__version__}"})
        return self._send(req, _timeout)

    def upload(self, method: str, field: str, path: Path, **params):
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in params.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        safe = re.sub(r'["\r\n]', "_", path.name)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{safe}"\r\n'
                     f"Content-Type: {kind}\r\n\r\n".encode() + path.read_bytes() + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(self.api + method, data=b"".join(parts), headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": f"lobsta/{__version__}"})
        return self._send(req, 300)

    def download(self, file_id: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
        info = self.call("getFile", file_id=file_id)
        if info.get("file_size", 0) > max_bytes:
            raise TelegramError("file too large")
        with urllib.request.urlopen(self.files + info["file_path"], timeout=120) as r:
            return r.read(max_bytes + 1)[:max_bytes]

    # ---- conveniences ----
    RETRY = (2, 5, 15, 30)   # seconds between tries of a message through network trouble

    def deliver(self, method: str, **params):
        """call() for a message someone is waiting for: rides out network blips and flood limits
        (about a minute). Telegram refusing the message itself is raised at once."""
        for wait in (*self.RETRY, None):
            try:
                return self.call(method, **params)
            except TelegramError as e:
                if wait is None or not (e.network or e.retry_after):
                    raise
                time.sleep(e.retry_after or wait)

    def send(self, chat_id: int, text: str):
        """Markdown-ish text, as Telegram HTML; falls back to plain text per part."""
        last = None
        for part in split_message(text):
            try:
                last = self.deliver("sendMessage", chat_id=chat_id, text=to_html(part), parse_mode="HTML",
                                    link_preview_options={"is_disabled": True})
            except TelegramError as e:
                if e.network:
                    raise
                last = self.deliver("sendMessage", chat_id=chat_id, text=part, link_preview_options={"is_disabled": True})
        return last

    def send_rich(self, chat_id: int, markdown: str):
        """A model's answer as a rich message: Telegram shows its Markdown, tables and math
        included. Falls back to send() for any part Telegram refuses."""
        last = None
        for part in split_message(markdown, RICH_LIMIT):
            try:
                last = self.deliver("sendRichMessage", chat_id=chat_id, rich_message={"markdown": part})
            except TelegramError as e:
                if e.network:
                    raise
                last = self.send(chat_id, part)
        return last

    def send_file(self, chat_id: int, path: Path, caption: str = ""):
        photo = path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and path.stat().st_size < 10 * 1024 * 1024
        extra = {"caption": caption} if caption else {}
        if photo:
            try:
                return self.upload("sendPhoto", "photo", path, chat_id=chat_id, **extra)
            except TelegramError:
                pass  # e.g. dimensions Telegram rejects for photos: send as a document
        return self.upload("sendDocument", "document", path, chat_id=chat_id, **extra)

    def quiet(self, method: str, **params):
        """Best-effort call (status lines, typing): errors are ignored."""
        try:
            return self.call(method, **params)
        except TelegramError:
            return None


def _escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_html(md: str) -> str:
    """The Markdown subset models produce, converted to Telegram's HTML parse mode."""
    kept: list[str] = []

    def keep(html: str) -> str:
        kept.append(html)
        return f"\x00{len(kept) - 1}\x00"

    s = re.sub(r"```[^\n]*\n(.*?)```", lambda m: keep(f"<pre>{_escape(m[1].removesuffix(chr(10)))}</pre>"), md, flags=re.S)
    s = re.sub(r"`([^`\n]+)`", lambda m: keep(f"<code>{_escape(m[1])}</code>"), s)
    s = _escape(s)
    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", lambda m: f'<a href="{m[2].replace(chr(34), "&quot;")}">{m[1]}</a>', s)
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(^|[^*\w])\*([^*\n]+)\*(?!\w)", r"\1<i>\2</i>", s, flags=re.M)
    s = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", s, flags=re.M)
    s = re.sub(r"^&gt; ?(.*)$", r"<blockquote>\1</blockquote>", s, flags=re.M)
    s = s.replace("</blockquote>\n<blockquote>", "\n")
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m[1])], s)


def split_message(text: str, limit: int = 3800) -> list[str]:
    """Split at paragraph or line boundaries under Telegram's 4096-character limit."""
    parts, rest = [], text
    while len(rest) > limit:
        cut = rest.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest.strip():
        parts.append(rest)
    return parts
