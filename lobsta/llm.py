"""Minimal client for OpenAI-compatible /chat/completions (llama.cpp, Ollama, LM Studio, vLLM,
OpenRouter, OpenAI, ...). Non-streaming; a request can be cancelled from another thread."""
from __future__ import annotations

import http.client
import json
import threading
import urllib.parse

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
            if self._conn:
                try:
                    self._conn.sock and self._conn.sock.close()
                except OSError:
                    pass

    def post_json(self, url: str, body: dict, headers: dict, timeout: float) -> dict:
        u = urllib.parse.urlsplit(url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=timeout)
        with self._lock:
            if self.cancelled:
                raise Cancelled()
            self._conn = conn
        try:
            path = u.path + (f"?{u.query}" if u.query else "")
            conn.request("POST", path, json.dumps(body).encode(), {
                "Content-Type": "application/json", "User-Agent": f"lobsta/{__version__}", **headers})
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            if self.cancelled:
                raise Cancelled() from None
            raise Unreachable(f"cannot reach {u.netloc}: {e}") from None
        finally:
            with self._lock:
                self._conn = None
            conn.close()
        if resp.status >= 400:
            raise LLMError(f"HTTP {resp.status} from {u.netloc}: {data[:400].decode(errors='replace')}")
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            raise LLMError(f"invalid JSON from {u.netloc}: {data[:200]!r}") from None


def chat(model: Model, messages: list[dict], tools: list[dict], request: Request) -> dict:
    """Returns the assistant message: {content, tool_calls?, reasoning_content?}. Thinking and
    sampling are left to the server; model.extra adds request fields where that's not possible."""
    body = {"model": model.model, "messages": messages, **model.extra}
    if tools:
        body["tools"] = tools
    headers = {"Authorization": f"Bearer {model.api_key}"} if model.api_key else {}
    data = request.post_json(f"{model.base_url}/chat/completions", body, headers, model.timeout)
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected response: {json.dumps(data)[:300]}") from None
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
