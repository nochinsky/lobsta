"""Minimal client for OpenAI-compatible /chat/completions (llama.cpp, Ollama, LM Studio, vLLM,
OpenRouter, OpenAI, ...). Streams when asked to (the answer shows as it's written); a request
can be cancelled from another thread."""
from __future__ import annotations

import http.client
import json
import socket
import threading
import urllib.parse
from typing import Callable

from lobsta import __version__
from lobsta.config import Model


class LLMError(Exception):
    pass


class Unreachable(LLMError):
    """The model server did not answer (not running, wrong address, network)."""


class Cancelled(Exception):
    pass


class Request:
    """One HTTP request whose connection can be closed by cancel() from another thread."""

    def __init__(self):
        self._conn: http.client.HTTPConnection | None = None
        self._lock = threading.Lock()
        self.cancelled = False

    def cancel(self):
        with self._lock:
            self.cancelled = True
            sock = self._conn and self._conn.sock
            if sock:
                try:   # shutdown wakes a thread blocked reading it; close alone doesn't (Linux)
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()

    def post_json(self, url: str, body: dict, headers: dict, timeout: float,
                  on_line: Callable[[bytes], None] | None = None) -> dict | None:
        """The JSON reply; or, for a server-sent event stream when on_line is given, each line
        passed to on_line and None returned."""
        u = urllib.parse.urlsplit(url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=timeout)
        with self._lock:
            if self.cancelled:
                raise Cancelled()
            self._conn = conn
        data = None
        try:
            path = u.path + (f"?{u.query}" if u.query else "")
            conn.request("POST", path, json.dumps(body).encode(), {
                "Content-Type": "application/json", "User-Agent": f"lobsta/{__version__}", **headers})
            resp = conn.getresponse()
            if on_line and resp.status < 400 and "event-stream" in (resp.getheader("Content-Type") or ""):
                for line in resp:
                    on_line(line)
            else:
                data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            if self.cancelled:
                raise Cancelled() from None
            raise Unreachable(f"cannot reach {u.netloc}: {e}") from None
        finally:
            with self._lock:
                self._conn = None
            conn.close()
        if self.cancelled:   # a closed stream just ends: it must not pass for a finished reply
            raise Cancelled()
        if data is None:
            return None
        if resp.status >= 400:
            raise LLMError(f"HTTP {resp.status} from {u.netloc}: {data[:400].decode(errors='replace')}")
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            raise LLMError(f"invalid JSON from {u.netloc}: {data[:200]!r}") from None


class Stream:
    """Builds the assistant message from streamed chunks; tells on_delta("text", answer so far)
    and on_delta("thinking", thinking so far) as they arrive."""

    def __init__(self, on_delta: Callable[[str, str], None]):
        self.on_delta = on_delta
        self.content, self.reasoning = "", ""
        self.calls: dict[int, dict] = {}
        self.usage: dict = {}

    def line(self, raw: bytes):
        text = raw.decode("utf-8", errors="replace").strip()
        if not text.startswith("data:") or text[5:].strip() == "[DONE]":
            return
        try:
            chunk = json.loads(text[5:])
        except json.JSONDecodeError:
            return
        if chunk.get("error"):
            raise LLMError(f"server error: {json.dumps(chunk['error'])[:400]}")
        self.usage = usage(chunk) or self.usage
        delta = ((chunk.get("choices") or [{}])[0] or {}).get("delta") or {}
        if reasoning := delta.get("reasoning_content") or delta.get("reasoning"):
            self.reasoning += reasoning
            self.on_delta("thinking", self.reasoning)
        if delta.get("content"):
            self.content += delta["content"]
            self.on_delta("text", self.content)
        for call in delta.get("tool_calls") or []:
            slot = self.calls.setdefault(call.get("index", len(self.calls)),
                                         {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            fn = call.get("function") or {}
            slot["id"] = slot["id"] or call.get("id") or ""
            slot["function"]["name"] = slot["function"]["name"] or fn.get("name") or ""
            args = fn.get("arguments")
            slot["function"]["arguments"] += json.dumps(args) if isinstance(args, dict) else (args or "")

    def message(self) -> dict:
        message = {"role": "assistant", "content": self.content or None}
        if self.calls:
            message["tool_calls"] = [self.calls[i] for i in sorted(self.calls)]
        if self.reasoning:
            message["reasoning_content"] = self.reasoning
        if self.usage:
            message["usage"] = self.usage
        return message


def usage(data: dict) -> dict:
    """{"prompt": tokens read, "cached": of those, reused from the server's cache}, if the server
    says: llama.cpp's timings, or the standard usage (sent by vLLM and others, by OpenAI only
    when asked)."""
    if t := data.get("timings"):
        if "cache_n" in t and "prompt_n" in t:
            return {"prompt": t["cache_n"] + t["prompt_n"], "cached": t["cache_n"]}
    u = data.get("usage") or {}
    if u.get("prompt_tokens"):
        return {"prompt": u["prompt_tokens"], "cached": (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0}
    return {}


def chat(model: Model, messages: list[dict], tools: list[dict], request: Request,
         on_delta: Callable[[str, str], None] | None = None) -> dict:
    """Returns the assistant message: {content, tool_calls?, reasoning_content?}. With on_delta,
    the reply is streamed (see Stream). Thinking and sampling are left to the server;
    model.extra adds request fields where that's not possible."""
    body = {"model": model.model, "messages": messages, **model.extra}
    if tools:
        body["tools"] = tools
    stream = Stream(on_delta) if on_delta else None
    if stream:
        body["stream"] = True
    headers = {"Authorization": f"Bearer {model.api_key}"} if model.api_key else {}
    data = request.post_json(f"{model.base_url}/chat/completions", body, headers, model.timeout,
                             stream.line if stream else None)
    if data is None:
        return stream.message()
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected response: {json.dumps(data)[:300]}") from None
    if found := usage(data):
        message["usage"] = found
    for call in message.get("tool_calls") or []:
        args = call.get("function", {}).get("arguments")
        if isinstance(args, dict):  # some servers return objects instead of JSON strings
            call["function"]["arguments"] = json.dumps(args)
    return message


def list_models(base_url: str, api_key: str = "", timeout: float = 15) -> list[str]:
    """Model ids from GET /models (used by setup and doctor)."""
    import urllib.request
    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers={
        "User-Agent": f"lobsta/{__version__}", **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    return [m.get("id") for m in data.get("data", []) if m.get("id")]
