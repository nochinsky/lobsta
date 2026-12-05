"""The agent loop: send the conversation to the model, run the tools it asks for, repeat
until it answers in plain text (or max_steps is reached)."""
from __future__ import annotations

import base64
import json
import mimetypes
import time
from pathlib import Path
from typing import Callable

from lobsta import llm, tools as toolbox
from lobsta.config import Config, Model
from lobsta.store import Conversation

# Deliberately short: small models follow ~100-word prompts better than long ones, and every
# rule here competes with the conversation for attention. Override with <home>/system.md.
SYSTEM_PROMPT = """You are lobsta, a personal assistant chatting with the user on Telegram. Today is {date}. You run on the model {model}.

{tool_notes}
- If you are unsure or a source fails, say so. Never invent facts, numbers or links.
- Be helpful, direct and concise; go into depth when asked. Reply in the user's language.
- Formatting: Telegram shows **bold**, *italic*, `code`, code blocks and [links](https://example.com). No tables or # headings."""

TOOL_NOTES = {
    "web_search": "- Search the web for anything current or checkable, and cite sources as links. fetch reads a page in full.",
    "calc": "- Calculate with calc, never in your head: percentages, interest, conversions, anything beyond single-digit arithmetic.",
    "python": "- Calculate with python, never in your head: percentages, interest, conversions, anything beyond "
              "single-digit arithmetic. Also use it "
              "for data, files and charts: /workspace keeps this conversation's files, including ones the user sends. "
              "send_file shares a file with the user.",
}

OLD_TOOL_RESULT = 2000   # characters kept from tool results of earlier turns
IMAGE_SIZE = 3000        # an image costs the model ~1,000 tokens, whatever its file size


def system_prompt(config: Config, model: Model, tools: dict) -> str:
    custom = config.home / "system.md"
    template = custom.read_text(encoding="utf-8") if custom.exists() else SYSTEM_PROMPT
    notes = "\n".join(note for name, note in TOOL_NOTES.items() if name in tools)
    return template.replace("{date}", time.strftime("%A, %d %B %Y")).replace("{model}", model.name).replace("{tool_notes}", notes)


def _image_part(conv: Conversation, part: dict, current: bool, vision: bool):
    rel = part["path"]
    if current and vision:
        path = conv.dir / rel
        kind = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        data = base64.b64encode(path.read_bytes()).decode()
        return {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}}
    where = rel.removeprefix("workspace/")
    note = "" if vision else " This model cannot see images; say so if the user asks about it."
    return {"type": "text", "text": f"[image: /workspace/{where}]{note}"}


def _close_interrupted(msgs: list[dict]) -> list[dict]:
    """Every tool call needs a result before the next non-tool message (a /stop or crash can
    leave calls unanswered; servers reject such histories)."""
    out, pending = [], []
    for m in msgs:
        if m["role"] == "tool":
            pending = [p for p in pending if p != m.get("tool_call_id")]
        elif pending:
            out += [{"role": "tool", "tool_call_id": p, "content": "[interrupted]"} for p in pending]
            pending = []
        out.append(m)
        if m["role"] == "assistant":
            pending = [c["id"] for c in m.get("tool_calls") or []]
    return out


def _size(m: dict) -> int:
    """Roughly how much of the context a message takes, in characters (~3 per token). Text is
    counted as written (not JSON-escaped, which inflates non-Latin scripts) and an image at a
    fixed cost (its base64 data says nothing about its token count)."""
    content = m.get("content") or ""
    if isinstance(content, list):
        n = sum(len(p.get("text", "")) if p.get("type") == "text" else IMAGE_SIZE for p in content)
    else:
        n = len(str(content))
    n += len(m.get("reasoning_content") or "")
    for call in m.get("tool_calls") or []:
        fn = call.get("function") or {}
        n += len(fn.get("name") or "") + len(fn.get("arguments") or "")
    return n + 20


def window(conv: Conversation, model: Model) -> list[dict]:
    """The conversation as sent to the model: images resolved, old tool output shortened, and
    trimmed from the start (at user-message boundaries) to fit ~60% of the context."""
    msgs = conv.messages
    last_user = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=0)
    out = []
    for i, m in enumerate(msgs):
        m = dict(m)
        if m["role"] == "user" and isinstance(m.get("content"), list):
            m["content"] = [_image_part(conv, p, i == last_user, model.vision) if p.get("type") == "image_file" else p
                            for p in m["content"]]
        if i < last_user:
            m.pop("reasoning_content", None)
            if m["role"] == "tool" and len(m.get("content", "")) > OLD_TOOL_RESULT:
                m["content"] = m["content"][:OLD_TOOL_RESULT] + "\n[... shortened ...]"
        out.append(m)
    out = _close_interrupted(out)
    budget = int(model.context * 0.6 * 3)   # ~3 characters per token
    sizes = [_size(m) for m in out]
    total, start = sum(sizes), 0
    while total > budget:
        nxt = next((j for j in range(start + 1, len(out)) if out[j]["role"] == "user"), None)
        if nxt is None:
            break
        total -= sum(sizes[start:nxt])
        start = nxt
    out = out[start:]
    # A long research turn (many searches and pages) can outgrow the budget on its own:
    # shorten its oldest tool results first.
    for m in out:
        if total <= budget:
            break
        if m["role"] == "tool" and len(m.get("content", "")) > OLD_TOOL_RESULT:
            total -= len(m["content"]) - OLD_TOOL_RESULT
            m["content"] = m["content"][:OLD_TOOL_RESULT] + "\n[... shortened ...]"
    return out


def run(config: Config, model: Model, conv: Conversation, tools: dict, turn: toolbox.Turn, effort: str,
        request_box: list, status: Callable[[str], None]) -> str:
    """Process the conversation's latest user message; returns the final answer text."""
    schemas = [t.schema() for t in tools.values()]
    fields = model.efforts.get(effort, {})
    seen: dict[str, int] = {}   # identical calls in this turn: small models can loop on them
    for step in range(config.max_steps):
        if turn.cancelled.is_set():
            raise llm.Cancelled()
        request = llm.Request()
        request_box[:] = [request]
        messages = [{"role": "system", "content": system_prompt(config, model, tools)}, *window(conv, model)]
        reply = llm.chat(model, messages, schemas, fields, request)
        calls = reply.get("tool_calls") or []
        message = {"role": "assistant", "content": reply.get("content") or ""}
        if reply.get("reasoning_content"):
            message["reasoning_content"] = reply["reasoning_content"]
        if calls:
            message["tool_calls"] = [{"id": c.get("id") or f"call_{step}_{n}", "type": "function",
                                      "function": {"name": c["function"]["name"], "arguments": c["function"].get("arguments") or "{}"}}
                                     for n, c in enumerate(calls)]
        conv.append(message)
        if not calls:
            return message["content"].strip()
        for call in message["tool_calls"]:
            if turn.cancelled.is_set():
                raise llm.Cancelled()
            name, raw = call["function"]["name"], call["function"]["arguments"]
            tool = tools.get(name)
            try:
                label = tool.label(json.loads(raw)) if tool else ""
            except Exception:
                label = ""
            key = f"{name}:{raw}"
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                result = "Error: you already made this exact call in this turn; use its result, try something different, or answer."
            else:
                status(label or f"🔧 {name}")
                result = toolbox.call(tools, name, raw, turn)
            conv.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    conv.append({"role": "user", "content": "[system: step limit reached; summarize what you found so far]"})
    request = llm.Request()
    request_box[:] = [request]
    reply = llm.chat(model, [{"role": "system", "content": system_prompt(config, model, tools)}, *window(conv, model)],
                     [], fields, request)
    conv.append({"role": "assistant", "content": reply.get("content") or ""})
    return (reply.get("content") or "").strip()


def save_upload(conv: Conversation, name: str, data: bytes) -> Path:
    """Store a file the user sent in the workspace without overwriting; returns the path."""
    safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in Path(name).name).strip() or "file"
    path = conv.workspace / safe
    n = 1
    while path.exists():
        path = conv.workspace / f"{Path(safe).stem}-{n}{Path(safe).suffix}"
        n += 1
    path.write_bytes(data)
    return path
