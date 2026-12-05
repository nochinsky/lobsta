"""Who may use the bot: Telegram user IDs in <home>/allowed-users, added by pairing.

While nobody is allowed, a one-time code is kept in <home>/pairing-code (shown when lobsta
starts and by `lobsta doctor`). Sending "/pair CODE" from Telegram adds that account and
deletes the code. A paired user can create a new code with "/pair new". Five wrong attempts
replace the code.
"""
from __future__ import annotations

import secrets
from pathlib import Path

from lobsta.store import write_atomic

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I


class Access:
    def __init__(self, home: Path):
        self.allowed_file = home / "allowed-users"
        self.code_file = home / "pairing-code"
        self.failures = 0

    @staticmethod
    def _lines(path: Path) -> list[str]:
        try:
            return [s.strip() for s in path.read_text(encoding="utf-8").splitlines() if s.strip() and not s.startswith("#")]
        except FileNotFoundError:
            return []

    def allowed(self) -> set[str]:
        return set(self._lines(self.allowed_file))

    def code(self) -> str | None:
        return next(iter(self._lines(self.code_file)), None)

    def new_code(self) -> str:
        code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        write_atomic(self.code_file, f'# One-time pairing code: send "/pair {code}" to the bot. Deleted after use.\n{code}\n',
                     0o600)
        self.failures = 0
        return code

    def ensure_code(self) -> str | None:
        """A pairing code if nobody is allowed yet."""
        if self.allowed():
            return None
        return self.code() or self.new_code()

    def pair(self, user_id: int | str, attempt: str | None) -> str:
        """'paired' | 'already' | 'wrong' | 'none'"""
        uid = str(user_id)
        if uid in self.allowed():
            return "already"
        code = self.code()
        if not code:
            return "none"
        if (attempt or "").strip().upper() != code:
            self.failures += 1
            if self.failures >= 5:
                self.new_code()
            return "wrong"
        self.add(uid)
        return "paired"

    def add(self, user_id: int | str):
        """Allow this account (pairing by code, or confirmed during setup) and drop the code."""
        existing = self.allowed_file.read_text(encoding="utf-8") if self.allowed_file.exists() else \
            "# Telegram user IDs allowed to use the bot, one per line (added by pairing).\n"
        write_atomic(self.allowed_file, existing.rstrip("\n") + f"\n{user_id}\n", 0o600)
        self.code_file.unlink(missing_ok=True)
        self.failures = 0
