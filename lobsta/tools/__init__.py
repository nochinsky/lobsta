"""Tools the model can call. Each tool: a JSON schema for the model and a run() that returns text."""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MAX_RESULT = 6_000    # characters of tool output given back to the model (small models drown in more)


@dataclass
class Turn:
    """What a tool may use while handling one message."""
    chat_id: int
    workspace: Path
    sandbox_key: str
    send_file: Callable[[Path, str], None] = lambda path, caption: None
    cancelled: threading.Event = field(default_factory=threading.Event)
    on_cancel: list[Callable[[], None]] = field(default_factory=list)
    prompt_tokens: int = 0    # read by the model in this turn, as the server reports it
    cached_tokens: int = 0    # of those, reused from the server's cache instead of read again


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, Turn], str]

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def clip(text: str, limit: int = MAX_RESULT, hint: str = "") -> str:
    """Keep the head and tail of long output; hint says how to get the rest."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n[... {len(text) - limit} characters omitted{'; ' + hint if hint else ''} ...]\n\n{text[-half:]}"


def call(tools: dict[str, Tool], name: str, raw_args: str, turn: Turn) -> str:
    tool = tools.get(name)
    if not tool:
        return f"Error: unknown tool {name!r}. Available: {', '.join(tools)}"
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except (json.JSONDecodeError, ValueError) as e:
        return f"Error: invalid arguments for {name}: {e}"
    try:
        return clip(tool.run(args, turn))
    except Exception as e:  # a tool failure is information for the model, not a crash
        return f"Error: {type(e).__name__}: {e}"


def build(config, sandbox_ok: bool = True) -> dict[str, Tool]:
    """The tools enabled by the configuration. Deliberately few and non-overlapping: small models
    choose worse as the tool list grows. With the sandbox, python covers arithmetic; without it,
    calc does."""
    from lobsta.tools import calc, sandbox, web
    tools = web.tools(config) if config.search.provider != "none" else []
    tools += sandbox.tools(config) if config.sandbox.enabled and sandbox_ok else [calc.TOOL]
    return {t.name: t for t in tools}
