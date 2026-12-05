"""Conversations on disk. Plain files, one folder per conversation:

    chats/<chat>/state.json                       current conversation, model, thinking
    chats/<chat>/<YYYYmmdd-HHMMSS>/history.jsonl  one message per line (OpenAI format)
    chats/<chat>/<YYYYmmdd-HHMMSS>/workspace/     the sandbox's /workspace
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Conversation:
    dir: Path
    messages: list[dict] = field(default_factory=list)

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
            for line in conv.history_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        conv.messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # a torn last line after a crash
        return conv

    def append(self, message: dict):
        self.messages.append(message)
        with self.history_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")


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
        self.state_file.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def conversation(self) -> Conversation:
        if self._conversation is None:
            current = self.state.get("conversation")
            if not current or not (self.dir / current).is_dir():
                return self.new_conversation()
            self._conversation = Conversation.open(self.dir / current)
        return self._conversation

    def new_conversation(self) -> Conversation:
        name = time.strftime("%Y%m%d-%H%M%S")
        while (self.dir / name).exists():
            time.sleep(1)
            name = time.strftime("%Y%m%d-%H%M%S")
        self._conversation = Conversation.open(self.dir / name)
        self.state["conversation"] = name
        self.save()
        return self._conversation
