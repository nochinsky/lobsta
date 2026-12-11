"""Conversations on disk. Plain files, one folder per conversation:

    chats/<chat>/state.json                       current conversation and model
    chats/<chat>/<YYYYmmdd-HHMMSS>/history.jsonl  one message per line (OpenAI format)
    chats/<chat>/<YYYYmmdd-HHMMSS>/workspace/     the sandbox's /workspace
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

CONVERSATION_ID = re.compile(r"^\d{8}-\d{6}$")


def write_atomic(path: Path, text: str, mode: int = 0o644):
    """Replace a file's content all at once: after a crash it holds the old text or the new,
    never half of it. The file gets `mode` from the start (secrets are never readable by others)."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)   # os.open's mode is reduced by the umask
    os.replace(tmp, path)


@dataclass
class Summary:
    """A conversation as listed by /sessions."""
    id: str
    title: str
    messages: int
    updated: float


@dataclass
class Conversation:
    dir: Path
    messages: list[dict] = field(default_factory=list)
    torn: bool = False   # history.jsonl ends in a half-written line (a crash while saving)

    @property
    def id(self) -> str:
        return self.dir.name

    @property
    def workspace(self) -> Path:
        return self.dir / "workspace"

    @property
    def history_file(self) -> Path:
        return self.dir / "history.jsonl"

    @classmethod
    def open(cls, path: Path) -> "Conversation":
        (path / "workspace").mkdir(parents=True, exist_ok=True)
        conv = cls(path)
        if conv.history_file.exists():
            text = conv.history_file.read_text(encoding="utf-8")
            conv.torn = bool(text) and not text.endswith("\n")
            for line in text.splitlines():
                if line.strip():
                    try:
                        conv.messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # a torn last line after a crash
        return conv

    def append(self, message: dict):
        self.messages.append(message)
        with self.history_file.open("a", encoding="utf-8") as f:
            # after a torn line, start a new one: otherwise this message would be lost with it
            f.write(("\n" if self.torn else "") + json.dumps(message, ensure_ascii=False) + "\n")
        self.torn = False


class Chat:
    def __init__(self, root: Path, chat_id: int):
        self.dir = root / str(chat_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        try:
            self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            self.state = {}
        self._conversation: Conversation | None = None

    def save(self):
        write_atomic(self.state_file, json.dumps(self.state, indent=2))

    def conversation(self) -> Conversation:
        if self._conversation is None:
            current = self.state.get("conversation")
            if not current or not (self.dir / current).is_dir():
                return self.new_conversation()
            self._conversation = Conversation.open(self.dir / current)
        return self._conversation

    def conversations(self, limit: int = 8) -> list[Summary]:
        """Most recently used conversations that have messages, newest first."""
        found = []
        for d in self.dir.iterdir():
            history = d / "history.jsonl"
            if not (d.is_dir() and CONVERSATION_ID.match(d.name) and history.exists()):
                continue
            title, count = "", 0
            with history.open(encoding="utf-8") as f:
                for line in f:
                    count += 1
                    if not title:
                        title = _title(line)
            if count:
                found.append(Summary(d.name, title or "(no text)", count, history.stat().st_mtime))
        return sorted(found, key=lambda s: s.updated, reverse=True)[:limit]

    def switch(self, conversation_id: str) -> Conversation | None:
        if not CONVERSATION_ID.match(conversation_id) or not (self.dir / conversation_id).is_dir():
            return None
        self._conversation = Conversation.open(self.dir / conversation_id)
        self.state["conversation"] = conversation_id
        self.save()
        return self._conversation

    def conversation_ids(self) -> list[str]:
        """Every conversation's id, empty ones included."""
        return sorted(d.name for d in self.dir.iterdir() if d.is_dir() and CONVERSATION_ID.match(d.name))

    def delete(self, conversation_id: str) -> bool:
        """Remove a conversation with its files. If it was the current one, the next message
        starts a new conversation."""
        path = self.dir / conversation_id
        if not CONVERSATION_ID.match(conversation_id) or not path.is_dir():
            return False
        shutil.rmtree(path)
        if self.state.get("conversation") == conversation_id:
            self.state.pop("conversation")
            self.save()
            self._conversation = None
        return True

    def new_conversation(self) -> Conversation:
        name = time.strftime("%Y%m%d-%H%M%S")
        while (self.dir / name).exists():
            time.sleep(1)
            name = time.strftime("%Y%m%d-%H%M%S")
        self._conversation = Conversation.open(self.dir / name)
        self.state["conversation"] = name
        self.save()
        return self._conversation


def _title(line: str) -> str:
    """The text of a user message line, for listing."""
    try:
        m = json.loads(line)
    except json.JSONDecodeError:
        return ""
    if m.get("role") != "user":
        return ""
    content = m.get("content")
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
    return " ".join(str(content or "").split())
