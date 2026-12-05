"""Configuration: everything lives in one folder, LOBSTA_HOME (default ~/.lobsta).

    ~/.lobsta/
      config.toml          models, sandbox, search (see lobsta/data/config.example.toml)
      telegram-token       bot token (private)
      allowed-users        Telegram user IDs allowed to talk to the bot (written by /pair)
      pairing-code         one-time code while nobody is paired
      system.md            optional: replaces the built-in system prompt
      chats/<chat>/        per-chat state and one folder per conversation
      logs/                lobsta.log
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path(os.environ.get("LOBSTA_HOME") or Path.home() / ".lobsta")
DATA = Path(__file__).parent / "data"


class ConfigError(Exception):
    pass


@dataclass
class Model:
    name: str
    base_url: str
    model: str
    api_key: str = ""
    context: int = 32768
    vision: bool = False
    thinking_on: dict = field(default_factory=dict)
    thinking_off: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)   # sent with every request (temperature, ...)
    timeout: int = 900                          # seconds per request (includes model loading)


@dataclass
class Sandbox:
    enabled: bool = True
    docker: str = "docker"     # command prefix, e.g. "wsl -d Ubuntu docker"
    image: str = "lobsta-sandbox:1"
    network: bool = True
    memory: str = "2g"
    cpus: float = 2
    timeout: int = 120
    idle_minutes: int = 15


@dataclass
class Config:
    home: Path
    telegram_token: str
    models: dict[str, Model]
    sandbox: Sandbox
    search: str = "exa"
    exa_api_key: str = ""
    max_steps: int = 25
    default_thinking: bool = True

    @property
    def default_model(self) -> Model:
        return next(iter(self.models.values()))

    def secrets(self) -> list[str]:
        return [s for s in [self.telegram_token, self.exa_api_key, *(m.api_key for m in self.models.values())] if s]


def read_secret(value: str | None, base: Path) -> str:
    """First non-comment line of a file (relative to base), or ''."""
    if not value:
        return ""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise ConfigError(f"secret file not found: {path}") from None
    return next((line.strip() for line in lines if line.strip() and not line.startswith("#")), "")


def _key(table: dict, base: Path, what: str) -> str:
    if table.get("api_key"):
        return str(table["api_key"])
    if table.get("api_key_env"):
        value = os.environ.get(table["api_key_env"], "")
        if not value:
            raise ConfigError(f"{what}: environment variable {table['api_key_env']} is empty")
        return value
    return read_secret(table.get("api_key_file"), base)


def load(home: Path = HOME) -> Config:
    path = home / "config.toml"
    if not path.exists():
        raise ConfigError(f"no configuration at {path}; run: lobsta setup")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None

    tg = raw.get("telegram", {})
    token = read_secret(tg.get("token_file", "telegram-token"), home)
    if not token:
        raise ConfigError("Telegram token is empty; run: lobsta setup")

    models = {}
    for name, t in raw.get("models", {}).items():
        for required in ("base_url", "model"):
            if required not in t:
                raise ConfigError(f"[models.{name}] needs {required}")
        thinking = t.get("thinking", {})
        models[name] = Model(
            name=name, base_url=t["base_url"].rstrip("/"), model=t["model"], api_key=_key(t, home, f"[models.{name}]"),
            context=int(t.get("context", 32768)), vision=bool(t.get("vision", False)),
            thinking_on=thinking.get("on", {}), thinking_off=thinking.get("off", {}),
            extra=t.get("extra", {}), timeout=int(t.get("timeout", 900)),
        )
    if not models:
        raise ConfigError("no [models.*] in config.toml")

    sb = raw.get("sandbox", {})
    known = Sandbox.__dataclass_fields__
    sandbox = Sandbox(**{k: v for k, v in sb.items() if k in known})

    search = raw.get("search", {})
    agent = raw.get("agent", {})
    return Config(
        home=home, telegram_token=token, models=models, sandbox=sandbox,
        search=search.get("provider", "exa"), exa_api_key=read_secret(search.get("exa_api_key_file"), home),
        max_steps=int(agent.get("max_steps", 25)), default_thinking=bool(agent.get("default_thinking", True)),
    )
