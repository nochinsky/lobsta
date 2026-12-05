"""Configuration: everything lives in one folder, LOBSTA_HOME (default ~/.lobsta).

    ~/.lobsta/
      config.toml          models, search, sandbox (all options: lobsta/data/config.example.toml)
      telegram-token       bot token (private)
      allowed-users        Telegram user IDs allowed to talk to the bot (written by /pair)
      pairing-code         one-time code while nobody is paired
      system.md            optional: replaces the built-in system prompt
      chats/<chat>/        per-chat state and one folder per conversation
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
    extra: dict = field(default_factory=dict)                # request fields sent every time
    timeout: int = 900                                       # seconds per request (includes loading)


@dataclass
class Sandbox:
    enabled: bool = True
    docker: str = ""           # how to run containers, e.g. "podman" or "sudo docker"; "": Podman if installed, else Docker
    image: str = "lobsta-sandbox:1"
    memory: str = "2g"
    cpus: float = 2
    timeout: int = 120
    idle_minutes: int = 15


@dataclass
class Search:
    provider: str = "exa"      # exa | brave | searxng | none
    exa_api_key: str = ""      # optional for exa (higher limits)
    brave_api_key: str = ""
    searxng_url: str = ""


@dataclass
class Config:
    home: Path
    telegram_token: str
    models: dict[str, Model]
    sandbox: Sandbox = field(default_factory=Sandbox)
    search: Search = field(default_factory=Search)
    max_steps: int = 20

    @property
    def default_model(self) -> Model:
        return next(iter(self.models.values()))

    def secrets(self) -> list[str]:
        s = self.search
        return [x for x in [self.telegram_token, s.exa_api_key, s.brave_api_key,
                            *(m.api_key for m in self.models.values())] if x]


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


def _secret(table: dict, name: str, base: Path, what: str) -> str:
    """name = "...", name_env = "VAR" or name_file = "path"."""
    if table.get(name):
        return str(table[name])
    if table.get(f"{name}_env"):
        value = os.environ.get(table[f"{name}_env"], "")
        if not value:
            raise ConfigError(f"{what}: environment variable {table[f'{name}_env']} is empty")
        return value
    return read_secret(table.get(f"{name}_file"), base)


def _model(name: str, t: dict, home: Path) -> Model:
    for required in ("base_url", "model"):
        if required not in t:
            raise ConfigError(f"[models.{name}] needs {required}")
    # Thinking and sampling are the server's settings. Older configs listed effort levels
    # (0.2: [models.x.effort] + default_effort; 0.1: [models.x.thinking] on/off): the default
    # level's fields keep being sent, so they behave as before.
    levels = dict(t.get("effort") or {}) or {k: v for k, v in (t.get("thinking") or {}).items() if k in ("on", "off")}
    default = str(t.get("default_effort") or ("on" if "thinking" in t and "effort" not in t else ""))
    level = levels[default] if default in levels else next(iter(levels.values()), {})
    return Model(
        name=name, base_url=t["base_url"].rstrip("/"), model=t["model"],
        api_key=_secret(t, "api_key", home, f"[models.{name}]"),
        context=int(t.get("context", 32768)), vision=bool(t.get("vision", False)),
        extra={**level, **t.get("extra", {})}, timeout=int(t.get("timeout", 900)),
    )


def load(home: Path = HOME) -> Config:
    path = home / "config.toml"
    if not path.exists():
        raise ConfigError(f"no configuration at {path}; run: lobsta setup")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None

    token = read_secret(raw.get("telegram", {}).get("token_file", "telegram-token"), home)
    if not token:
        raise ConfigError("Telegram token is empty; run: lobsta setup")
    models = {name: _model(name, t, home) for name, t in raw.get("models", {}).items()}
    if not models:
        raise ConfigError("no [models.*] in config.toml; run: lobsta setup")

    sb = raw.get("sandbox", {})
    sandbox = Sandbox(**{k: v for k, v in sb.items() if k in Sandbox.__dataclass_fields__})
    s = raw.get("search", {})
    search = Search(provider=s.get("provider", "exa"),
                    exa_api_key=_secret(s, "exa_api_key", home, "[search]"),
                    brave_api_key=_secret(s, "brave_api_key", home, "[search]"),
                    searxng_url=str(s.get("searxng_url", "")).rstrip("/"))
    if search.provider not in ("exa", "brave", "searxng", "none"):
        raise ConfigError(f"[search] provider must be exa, brave, searxng or none (got {search.provider!r})")
    if search.provider == "brave" and not search.brave_api_key:
        raise ConfigError("[search] provider brave needs brave_api_key (or brave_api_key_file)")
    if search.provider == "searxng" and not search.searxng_url:
        raise ConfigError("[search] provider searxng needs searxng_url")
    return Config(home=home, telegram_token=token, models=models, sandbox=sandbox, search=search,
                  max_steps=int(raw.get("agent", {}).get("max_steps", 20)))
