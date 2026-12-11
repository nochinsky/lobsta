"""The agent loop: send the conversation to the model, run the tools it asks for, repeat
until it answers in plain text (or max_steps is reached)."""
from __future__ import annotations

import base64
import mimetypes
import time
from pathlib import Path
from typing import Callable

from lobsta import llm, tools as toolbox
from lobsta.config import Config, Model
from lobsta.store import Conversation

# Deliberately short: small models follow ~100-word prompts better than long ones, and every
# rule here competes with the conversation for attention. Override with <home>/system.md.
SYSTEM_PROMPT = """You are lobsta, a personal assistant chatting with the user on Telegram. You run on the model {model}. The user's latest message starts with the date and time it was sent: that is now.

{tool_notes}
- If you are unsure or a source fails, say so. Never invent facts, numbers or links.
- Fit the length to the question. Reply in the user's language.
- Telegram shows Markdown, including tables and LaTeX math ($...$, $$...$$)."""

# One line per tool: when to use it. What each tool does is in its own description.
TOOL_NOTES = {
    "web_search": "- Search the web for anything current or checkable, and cite sources as links. fetch reads a page in full. "
                  "Answer from what you know when it doesn't change: explanations, writing, advice.",
    "calc": "- Use calc for every calculation beyond single-digit arithmetic (percentages, interest, conversions).",
    "python": "- Use python for every calculation beyond single-digit arithmetic (percentages, interest, conversions).",
}

OLD_TOOL_RESULT = 2000   # characters kept from tool results of earlier turns
IMAGE_SIZE = 3000        # an image costs the model ~1,000 tokens, whatever its file size


def system_prompt(config: Config, model: Model, tools: dict) -> str:
    custom = config.home / "system.md"
    template = custom.read_text(encoding="utf-8") if custom.exists() else SYSTEM_PROMPT
    notes = "\n".join(note for name, note in TOOL_NOTES.items() if name in tools)
    # {date}: for system.md files written before the date moved to the message
    return template.replace("{date}", time.strftime("%A, %d %B %Y")).replace("{model}", model.name).replace("{tool_notes}", notes)


def sent_at() -> str:
    """When a message was sent, as the model sees it: date, time and UTC offset (a zone name
    like CST or IST is ambiguous). The server's timezone: set TZ if it isn't the user's."""
    offset = time.strftime("%z")
    return time.strftime("%A, %d %B %Y, %H:%M ") + f"UTC{offset[:3]}:{offset[3:]}"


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


def _budget(model: Model) -> int:
    """How much of the conversation the model gets, in characters: ~60% of its context (~3
    characters per token), leaving room for tools, thinking and the answer."""
    return int(model.context * 0.6 * 3)


def _summary(conv: Conversation) -> tuple[str, int]:
    """The latest summary of earlier messages, and the index of the first message it doesn't cover."""
    for m in reversed(conv.messages):
        if m["role"] == "summary":
            return m["content"], m["from"]
    return "", 0


def _aged(m: dict) -> dict:
    """A message of an earlier turn as it is sent: without its reasoning, tool output shortened."""
    m = dict(m)
    m.pop("reasoning_content", None)
    if m["role"] == "tool" and len(m.get("content", "")) > OLD_TOOL_RESULT:
        m["content"] = m["content"][:OLD_TOOL_RESULT] + "\n[... shortened ...]"
    return m


def _prepared(conv: Conversation, model: Model) -> list[dict]:
    """The messages since the latest summary as the model sees them: the current turn's images
    resolved, old tool output shortened, old reasoning dropped, interrupted tool calls closed."""
    msgs = [m for m in conv.messages[_summary(conv)[1]:] if m["role"] != "summary"]
    last_user = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=0)
    out = []
    for i, m in enumerate(msgs):
        m = dict(m)
        if m["role"] == "user" and isinstance(m.get("content"), list):
            m["content"] = [_image_part(conv, p, i == last_user, model.vision) if p.get("type") == "image_file" else p
                            for p in m["content"]]
        out.append(_aged(m) if i < last_user else m)
    return _close_interrupted(out)


def window(conv: Conversation, model: Model) -> list[dict]:
    """The conversation as sent to the model. Compaction normally keeps it within the budget;
    if it doesn't (a failed summary, one very long turn), the oldest turns are dropped and then
    the current turn's oldest tool results shortened."""
    out = _prepared(conv, model)
    budget = _budget(model)
    sizes = [_size(m) for m in out]
    total, start = sum(sizes), 0
    while total > budget:
        nxt = next((j for j in range(start + 1, len(out)) if out[j]["role"] == "user"), None)
        if nxt is None:
            break
        total -= sum(sizes[start:nxt])
        start = nxt
    out = out[start:]
    for m in out:
        if total <= budget:
            break
        if m["role"] == "tool" and len(m.get("content", "")) > OLD_TOOL_RESULT:
            total -= len(m["content"]) - OLD_TOOL_RESULT
            m["content"] = m["content"][:OLD_TOOL_RESULT] + "\n[... shortened ...]"
    return out


def messages(config: Config, model: Model, conv: Conversation, tools: dict, sent: str = "") -> list[dict]:
    """The request's messages: system prompt (with the summary of earlier messages, if any) and
    the conversation window, its latest user message marked with the time it was sent."""
    system = system_prompt(config, model, tools)
    summary = _summary(conv)[0]
    if summary:
        system += f"\n\nSummary of the earlier part of this conversation:\n{summary}"
    return [{"role": "system", "content": system}, *_timed(window(conv, model), sent)]


def _timed(msgs: list[dict], sent: str) -> list[dict]:
    """The latest user message gets the date and time it was sent. Not in the system prompt: a clock there
    would change the start of every request, and the server would read the whole conversation
    again each time. Taken once per turn, so the turn's requests share their start too."""
    for i in range(len(msgs) - 1, -1, -1):
        if sent and msgs[i]["role"] == "user" and not str(msgs[i]["content"]).startswith("[system:"):
            stamp = f"[Sent {sent}]"
            m = msgs[i] = dict(msgs[i])
            if isinstance(m["content"], list):
                m["content"] = [{"type": "text", "text": stamp}, *m["content"]]
            else:
                m["content"] = f"{stamp} {m['content']}"
            break
    return msgs


SUMMARY_PROMPT = """Below is the earlier part of your conversation with the user. Write the summary you will continue the conversation from: who the user is and what they prefer, what they asked, what you found or decided (with the numbers, names and source links that matter), files in /workspace, and anything still open. Long messages are abbreviated in this transcript, marked "[rest omitted here]"; they were complete, so don't note them as cut off. Plain text, at most 400 words, in the conversation's language."""
KEEP_RECENT = 0.25   # share of the budget kept word for word when compacting: the latest turns


def _transcript(msgs: list[dict], limit: int) -> str:
    """Messages as plain text for the summary request. If that is longer than limit, the
    assistant's answers and tool results are shortened, never dropped: the user's own messages
    carry what must be remembered."""
    def short(s: str, n: int) -> str:
        return s if len(s) <= n else s[:n] + " [rest omitted here]"

    def text(m: dict, cap: int) -> str:
        content = m.get("content") or ""
        if isinstance(content, list):
            content = " ".join(p.get("text", "") if p.get("type") == "text" else f"[image {p.get('path', '')}]"
                               for p in content)
        if m["role"] == "user":
            return f"User: {short(content, 4000)}"
        if m["role"] == "tool":
            return f"[tool result] {short(content, cap // 4)}"
        calls = ", ".join(f"{c['function']['name']} {c['function'].get('arguments') or ''}"[:200]
                          for c in m.get("tool_calls") or [])
        return f"Assistant: {short(content, cap)}" + (f" [used {calls}]" if calls else "")

    for cap in (4000, 1500, 600, 200):
        out = "\n\n".join(t for m in msgs if (t := text(m, cap)).strip() not in ("User:", "Assistant:", "[tool result]"))
        if len(out) <= limit:
            break
    return out[-limit:]   # only if the user's messages alone don't fit


def compact(model: Model, conv: Conversation, request_box: list) -> bool:
    """When the conversation since the latest summary no longer fits the budget, summarize all
    but its latest turns with the model; the summary is stored in the history (nothing is
    deleted). A small context keeps a local model accurate and fast, and since this happens
    once per budget's worth of conversation, the server can reuse its cache in between.
    The request is put in request_box, where it can be cancelled."""
    budget = _budget(model)
    if sum(_size(m) for m in _prepared(conv, model)) <= budget:
        return False
    old_summary, start = _summary(conv)
    msgs = conv.messages
    users = [i for i in range(start, len(msgs)) if msgs[i]["role"] == "user"]
    if len(users) < 2:
        return False   # only the current turn: nothing earlier to summarize
    keep, tail = users[-1], sum(_size(m) for m in msgs[users[-1]:] if m["role"] != "summary")
    for a, b in zip(reversed(users[:-1]), reversed(users[1:])):
        tail += sum(_size(_aged(m)) for m in msgs[a:b] if m["role"] != "summary")   # as sent
        if tail > budget * KEEP_RECENT:
            break
        keep = a
    older = [m for m in msgs[start:keep] if m["role"] != "summary"]
    if not older:
        return False
    prompt = SUMMARY_PROMPT + (f"\n\nSummary of what came before:\n{old_summary}" if old_summary else "")
    # no tools and a short answer: this request may use ~75% of the context (the rest: thinking)
    prompt += "\n\nConversation:\n" + _transcript(older, int(model.context * 0.75 * 3))
    request = llm.Request()
    request_box[:] = [request]
    try:
        reply = llm.chat(model, [{"role": "user", "content": prompt}], [], request)
    except llm.Cancelled:
        raise
    except llm.LLMError:
        return False   # the window's trimming still keeps the request within the context
    text = (reply.get("content") or "").strip()
    if not text:
        return False
    conv.append({"role": "summary", "content": text, "from": keep})
    return True


def run(config: Config, model: Model, conv: Conversation, tools: dict, turn: toolbox.Turn,
        request_box: list, stream: Callable[[str, str], None] | None = None) -> str:
    """Process the conversation's latest user message; returns the final answer text. Replies
    are always streamed (no read timeout while the model thinks); stream gets them as they're
    written (see llm.Stream)."""
    stream = stream or (lambda kind, text: None)
    schemas = [t.schema() for t in tools.values()]
    sent = sent_at()
    compact(model, conv, request_box)
    seen: dict[str, int] = {}   # identical calls in this turn: small models can loop on them
    for step in range(config.max_steps):
        if turn.cancelled.is_set():
            raise llm.Cancelled()
        request = llm.Request()
        request_box[:] = [request]
        reply = llm.chat(model, messages(config, model, conv, tools, sent), schemas, request, stream)
        turn.prompt_tokens += (reply.get("usage") or {}).get("prompt", 0)
        turn.cached_tokens += (reply.get("usage") or {}).get("cached", 0)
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
            key = f"{name}:{raw}"
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                result = "Error: you already made this exact call in this turn; use its result, try something different, or answer."
            else:
                result = toolbox.call(tools, name, raw, turn)
            conv.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    conv.append({"role": "user", "content": "[system: step limit reached; summarize what you found so far]"})
    request = llm.Request()
    request_box[:] = [request]
    reply = llm.chat(model, messages(config, model, conv, tools, sent), [], request, stream)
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
