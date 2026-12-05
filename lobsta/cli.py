"""lobsta command line.

    lobsta            run the bot in this terminal (Ctrl+C stops); runs setup first if needed
    lobsta setup      configure Telegram, model servers, search and the sandbox
    lobsta doctor     check everything and explain how to fix problems
    lobsta eval       score a model on realistic messages
    lobsta config     open the configuration in your editor (--path: print its path)
    lobsta sandbox    build the sandbox image / remove sandbox containers
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from lobsta import __version__, config as cfgmod
from lobsta.config import HOME, ConfigError

OK, BAD, WARN = "✓", "✗", "!"


# ---------- environment helpers ----------
def in_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


def wsl_mirrored() -> bool | None:
    """True/False if WSL's networking mode is known, None if not."""
    try:
        out = subprocess.run(["wslinfo", "--networking-mode"], capture_output=True, text=True, timeout=5).stdout
        return out.strip().lower() == "mirrored" if out.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def windows_host_ip() -> str | None:
    """The Windows host as seen from WSL in NAT mode (the default gateway)."""
    try:
        out = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"default via (\S+)", out)
    return m[1] if m else None


def probe(base_url: str, api_key: str = "", timeout: float = 2) -> tuple[str, list[str]]:
    """('ok', model ids) | ('key', []) if the server wants an API key | ('', []) unreachable."""
    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers={
        "User-Agent": f"lobsta/{__version__}", **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        return "ok", [m.get("id") for m in data.get("data", []) if m.get("id")]
    except urllib.error.HTTPError as e:
        return ("key", []) if e.code in (401, 403) else ("", [])
    except (OSError, ValueError):
        return "", []


def network_hint(base_url: str) -> str:
    """Why a model server might be unreachable, and what to do."""
    if not in_wsl() or not re.search(r"//(127\.0\.0\.1|localhost)[:/]", base_url):
        return "is the model server running, at this address?"
    if wsl_mirrored() is False:
        host = windows_host_ip() or "<windows-ip>"
        return ("WSL can't reach Windows' 127.0.0.1 in its default network mode. Either add "
                "networkingMode=mirrored under [wsl2] in %UserProfile%\\.wslconfig and run `wsl --shutdown`, "
                f"or use http://{host}:<port>/v1 with the server listening on 0.0.0.0.")
    return "is the model server running on Windows? (WSL reaches it at 127.0.0.1 in mirrored mode)"


# ---------- run ----------
class Formatter(logging.Formatter):
    def format(self, record):
        prefix = "" if record.levelno == logging.INFO else f"{record.levelname.lower()}: "
        return f"{time.strftime('%H:%M:%S', time.localtime(record.created))}  {prefix}{record.getMessage()}" + \
            (f"\n{self.formatException(record.exc_info)}" if record.exc_info else "")


def setup_logging(secrets: list[str]):
    class Redact(logging.Filter):
        def filter(self, record):
            msg = record.getMessage()
            for s in secrets:
                msg = msg.replace(s, "<redacted>")
            record.msg, record.args = msg, ()
            return True

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(Formatter())
    handler.addFilter(Redact())
    root = logging.getLogger("lobsta")
    root.setLevel(logging.INFO)
    root.handlers[:] = [handler]


def cmd_run(args) -> int:
    import fcntl
    home = args.home
    if not (home / "config.toml").exists():
        print("No configuration yet — let's set lobsta up.\n")
        if cmd_setup(args):
            return 1
        print()
    config = cfgmod.load(home)
    lock = open(home / "lobsta.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("lobsta is already running in another terminal.", file=sys.stderr)
        return 1

    from lobsta.access import Access
    from lobsta.bot import Bot
    from lobsta.telegram import Telegram, TelegramError
    from lobsta.tools import sandbox

    print(f"🦞 lobsta {__version__}")
    try:
        bot_name = Telegram(config.telegram_token).call("getMe")["username"]
    except TelegramError as e:
        print(f"  telegram  {BAD} {e} — check your connection and the token (lobsta setup)", file=sys.stderr)
        return 1
    print(f"  telegram  {OK} @{bot_name}")
    for m in config.models.values():
        state, ids = probe(m.base_url, m.api_key, timeout=3)
        if state == "ok" and m.model in ids:
            print(f"  model     {OK} {m.name} ({m.model})")
        elif state == "ok":
            print(f"  model     {WARN} {m.name}: the server doesn't list {m.model!r} (has: {', '.join(ids[:5])})")
        else:
            reason = "wants an API key" if state == "key" else "not reachable yet — lobsta will use it once it's up"
            print(f"  model     {WARN} {m.name} ({m.base_url}): {reason}")
    print(f"  search    {config.search.provider}")
    sandbox_ok = False
    if config.sandbox.enabled:
        problem = sandbox.get(config.sandbox).check()
        sandbox_ok = not problem
        print(f"  sandbox   {OK} python" if sandbox_ok else f"  sandbox   {WARN} {problem} — using calc instead of python")
    if code := Access(home).ensure_code():
        print(f"  pairing   send  /pair {code}  to @{bot_name} in Telegram")
    print("Ready. Messages show up below; Ctrl+C stops.\n")

    setup_logging(config.secrets())
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        Bot(config, sandbox_ok).run()
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        if isinstance(e.code, str):
            print(f"\n{e.code}", file=sys.stderr)
            return 1
    finally:
        if sandbox_ok:
            try:
                sandbox.get(config.sandbox).remove_all()
            except Exception:
                pass
        print("\nlobsta stopped.")
    return 0


# ---------- doctor ----------
def cmd_doctor(args) -> int:
    from lobsta.access import Access
    from lobsta.telegram import Telegram
    from lobsta.tools import sandbox, web
    problems = 0

    def line(ok: bool | None, name: str, detail: str = ""):
        nonlocal problems
        problems += ok is False
        print(f"  {OK if ok else (BAD if ok is False else WARN)} {name}{' — ' + detail if detail else ''}")

    print(f"lobsta {__version__} · Python {sys.version.split()[0]} · {args.home}"
          f"{' · WSL' + (' (mirrored networking)' if wsl_mirrored() else '') if in_wsl() else ''}")
    try:
        config = cfgmod.load(args.home)
    except ConfigError as e:
        line(False, "config", str(e))
        return 1
    line(True, "config", str(args.home / "config.toml"))
    try:
        line(True, "telegram", "@" + Telegram(config.telegram_token).call("getMe")["username"])
    except Exception as e:
        line(False, "telegram", f"{e} — check the token (lobsta setup) and your connection")
    access = Access(args.home)
    n = len(access.allowed())
    line(True if n else None, "pairing", f"{n} account(s) paired" if n else
         f"nobody paired yet: start lobsta and send /pair {access.ensure_code()} to the bot")
    for m in config.models.values():
        state, ids = probe(m.base_url, m.api_key, timeout=5)
        if state == "ok" and m.model in ids:
            efforts = f"; effort: {', '.join(m.efforts)}" if m.efforts else "; no effort levels"
            line(True, f"model {m.name}", f"{m.model} @ {m.base_url}{efforts}")
        elif state == "ok":
            line(False, f"model {m.name}", f"the server doesn't list {m.model!r}; it has: {', '.join(ids[:8])}")
        elif state == "key":
            line(False, f"model {m.name}", "the server rejected the API key")
        else:
            line(False, f"model {m.name}", f"{m.base_url} not reachable: {network_hint(m.base_url)}")
    if config.search.provider != "none":
        try:
            sample = web.tools(config)[0].run({"query": "python.org", "num_results": 1}, None)
            line(True, f"search ({config.search.provider})", f"{len(sample)} characters for a test query")
        except Exception as e:
            line(False, f"search ({config.search.provider})", str(e))
    if config.sandbox.enabled:
        problem = sandbox.get(config.sandbox).check()
        line(not problem, "sandbox", problem or f"{config.sandbox.image} ready")
    print("\nAll good." if not problems else f"\n{problems} problem(s).")
    return 1 if problems else 0


# ---------- other commands ----------
def cmd_eval(args) -> int:
    from lobsta import evals
    config = cfgmod.load(args.home)
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    return evals.run(config, args.model, args.effort, only)


def cmd_config(args) -> int:
    path = args.home / "config.toml"
    if args.path or not sys.stdin.isatty():
        print(path)
        return 0
    if not path.exists():
        print("No configuration yet: lobsta setup", file=sys.stderr)
        return 1
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or next(
        (e for e in ("nano", "vim", "vi") if shutil.which(e)), None)
    if not editor:
        print(path)
        return 0
    code = subprocess.call([*editor.split(), str(path)])
    try:
        cfgmod.load(args.home)
        print("Config is valid. Restart lobsta to apply it.")
    except ConfigError as e:
        print(f"Config problem: {e}", file=sys.stderr)
        return 1
    return code


def cmd_sandbox(args) -> int:
    config = cfgmod.load(args.home)
    from lobsta.tools import sandbox
    box = sandbox.get(config.sandbox)
    if args.action == "build":
        return box.install_image()
    box.remove_all()
    print("Removed all lobsta sandbox containers (workspace files are kept).")
    return 0


# ---------- setup ----------
EFFORT_PRESETS = {
    "none": ({}, ""),
    "openai": ({"low": {"reasoning_effort": "low"}, "medium": {"reasoning_effort": "medium"},
                "high": {"reasoning_effort": "high"}}, "medium"),
    "on-off": ({"off": {"chat_template_kwargs": {"enable_thinking": False}},
                "on": {"chat_template_kwargs": {"enable_thinking": True}}}, "on"),
}
EFFORT_CHOICES = [
    ("none", "none — the model doesn't reason, or you don't want to switch it"),
    ("openai", "low / medium / high — OpenAI, OpenRouter, Ollama, LM Studio (reasoning_effort)"),
    ("on-off", "off / on — Qwen-style models on llama.cpp, vLLM or SGLang (enable_thinking)"),
]
SERVERS = [(8080, "llama.cpp"), (11434, "Ollama"), (1234, "LM Studio"), (8000, "vLLM"), (30000, "SGLang")]


ACCEPT_DEFAULTS = False   # setup --yes: answer every question with its default (scripts, CI)


def ask(question: str, default: str = "") -> str:
    if ACCEPT_DEFAULTS:
        print(f"{question}: {default}")
        return default
    answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    return answer or default


def yes(question: str, default: bool = True) -> bool:
    if ACCEPT_DEFAULTS:
        return default
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def choose(question: str, options: list[str], default: int = 1) -> int:
    for i, option in enumerate(options, 1):
        print(f"    {i}) {option}")
    if ACCEPT_DEFAULTS:
        return default - 1
    while True:
        answer = ask(question, str(default))
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer) - 1


def toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{toml_key(k)} = {toml_value(x)}" for k, x in v.items()) + " }"
    return json.dumps(str(v), ensure_ascii=False)


def model_section(name: str, base_url: str, model: str, context: int, vision: bool, effort_preset: str,
                  api_key: str = "", api_key_file: str = "") -> str:
    efforts, default = EFFORT_PRESETS[effort_preset]
    lines = [f"[models.{toml_key(name)}]", f"base_url = {toml_value(base_url)}", f"model = {toml_value(model)}"]
    if api_key_file:
        lines.append(f"api_key_file = {toml_value(api_key_file)}")
    elif api_key:
        lines.append(f"api_key = {toml_value(api_key)}")
    lines += [f"context = {context}", f"vision = {toml_value(vision)}"]
    if efforts:
        lines += [f"default_effort = {toml_value(default)}", f"[models.{toml_key(name)}.effort]"]
        lines += [f"{toml_key(level)} = {toml_value(fields)}" for level, fields in efforts.items()]
    return "\n".join(lines) + "\n"


def find_servers() -> list[tuple[str, str, str, list[str]]]:
    """(label, base_url, state, ids) for OpenAI-compatible servers on the usual local ports."""
    hosts = ["127.0.0.1"]
    if in_wsl() and wsl_mirrored() is False and (ip := windows_host_ip()):
        hosts.append(ip)
    found = []
    for host in hosts:
        for port, label in SERVERS:
            url = f"http://{host}:{port}/v1"
            state, ids = probe(url, timeout=1)
            if state:
                where = " on Windows" if host != "127.0.0.1" else ""
                found.append((f"{label}{where}", url, state, ids))
    return found


def setup_model(args, home: Path) -> str | None:
    """Ask about one model; returns its TOML section, or None."""
    servers = [] if args.base_url else find_servers()
    if servers:
        print("  Found:")
        for label, url, state, ids in servers:
            print(f"    • {label}: {url}  ({len(ids)} models)" if state == "ok" else f"    • {label}: {url}  (needs an API key)")
    base_url = args.base_url or ask("  Server URL (OpenAI-compatible, ends in /v1)", servers[0][1] if servers else "http://127.0.0.1:8080/v1")
    api_key, key_file = "", ""
    if args.api_key_file:
        key_file = str(Path(args.api_key_file).expanduser().resolve())
        api_key = cfgmod.read_secret(key_file, home)
    state, ids = probe(base_url, api_key, timeout=5)
    if state == "key" and not args.api_key_file:
        answer = getpass.getpass("  The server needs an API key. Paste it, or the path of a file containing it (hidden): ").strip()
        if answer and Path(answer).expanduser().is_file():
            key_file = str(Path(answer).expanduser().resolve())
            api_key = cfgmod.read_secret(key_file, home)
        else:
            api_key = answer
        state, ids = probe(base_url, api_key, timeout=5)
    if state == "key":
        print("  The server rejected that key.", file=sys.stderr)
        return None
    if not state:
        print(f"  {WARN} Can't reach {base_url} right now: {network_hint(base_url)}")
        if args.yes or not yes("  Add it anyway?", False):
            return None
    if args.model:
        model = args.model
    elif ids:
        model = ids[choose("  Which model", ids)] if len(ids) > 1 else ids[0]
        print(f"  Model: {model}")
    else:
        model = ask("  Model id (as the server calls it)")
    name = args.name or ask("  Short name for Telegram", re.sub(r"[^A-Za-z0-9_-]+", "-", model.split("/")[-1].split(":")[0]).strip("-") or "model")
    context = args.context or int(ask("  Context length in tokens (see the server's settings)", "32768"))
    vision = args.vision if args.vision is not None else yes("  Can it read images?", False)
    preset = args.effort_preset or EFFORT_CHOICES[choose("  Reasoning effort control", [d for _, d in EFFORT_CHOICES])][0]
    return model_section(name, base_url, model, context, vision, preset, api_key, key_file)


def setup_search(args, home: Path) -> str:
    provider = args.search or ["exa", "brave", "searxng", "none"][choose("  Provider", [
        "Exa — free, no key (default)", "Brave Search API — needs a key", "SearXNG — your own instance", "off"])]
    lines = ["[search]", f"provider = {toml_value(provider)}"]
    if provider == "brave":
        lines.append(f"brave_api_key = {toml_value(getpass.getpass('  Brave API key (hidden): ').strip())}")
    elif provider == "searxng":
        lines.append(f"searxng_url = {toml_value(ask('  SearXNG URL (JSON output enabled)', 'http://127.0.0.1:8888'))}")
    return "\n".join(lines) + "\n"


def cmd_setup(args) -> int:
    from lobsta.access import Access
    from lobsta.telegram import Telegram, TelegramError
    global ACCEPT_DEFAULTS
    ACCEPT_DEFAULTS = bool(args.yes)
    home: Path = args.home
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    config_file = home / "config.toml"
    print(f"🦞 lobsta setup — everything is saved in {home}\n")

    if config_file.exists() and not args.yes:
        what = choose("Already configured. What now", ["add a model", "start over (keeps the token, pairing and chats)",
                                                       "nothing"], 3)
        if what == 0:
            section = setup_model(args, home)
            if section:
                with config_file.open("a", encoding="utf-8") as f:
                    f.write("\n" + section)
                cfgmod.load(home)
                print("Added. Restart lobsta to use it (/model in Telegram).")
            return 0
        if what == 2:
            return 0
        config_file.replace(home / "config.toml.bak")
        print(f"(old config saved as {home / 'config.toml.bak'})\n")

    print("1/4 Telegram")
    token_file = home / "telegram-token"
    if token_file.exists():
        print(f"  {OK} token already saved")
    else:
        if args.token_file:
            token = cfgmod.read_secret(str(Path(args.token_file).expanduser().resolve()), home)
        else:
            print("  In Telegram, open @BotFather, send /newbot, and paste the token it gives you.")
            token = getpass.getpass("  Bot token (hidden): ").strip()
        try:
            bot_name = Telegram(token).call("getMe")["username"]
        except TelegramError as e:
            print(f"  {BAD} that token doesn't work: {e}", file=sys.stderr)
            return 1
        token_file.write_text(f"# Telegram bot token for @{bot_name}. Private.\n{token}\n", encoding="utf-8")
        token_file.chmod(0o600)
        print(f"  {OK} @{bot_name}")

    if config_file.exists():
        config_text = None
    else:
        print("\n2/4 Model server")
        sections = []
        while True:
            section = setup_model(args, home)
            if section:
                sections.append(section)
            if args.yes or not yes("  Add another model?", False):
                break
        if not sections:
            print("No model configured; run lobsta setup again when your model server is ready.", file=sys.stderr)
            return 1
        print("\n3/4 Web search")
        search = setup_search(args, home)
        print("\n4/4 Python sandbox (Docker)")
        from lobsta.config import Sandbox
        from lobsta.tools import sandbox
        box = sandbox.get(Sandbox())
        problem = box.check()
        enabled = True
        if problem and "image" not in problem:
            print(f"  {WARN} {problem}\n  Without Docker, lobsta uses a simple calculator instead of Python.")
            enabled = False
        elif problem:
            print("  Getting the sandbox image (one time, ~1 GB)…")
            if box.install_image():
                print(f"  {WARN} couldn't get the image; retry later with: lobsta sandbox build")
            else:
                print(f"  {OK} sandbox ready")
        else:
            print(f"  {OK} sandbox ready")
        config_text = "\n".join([
            "# lobsta configuration. All options: https://github.com/nochinsky/lobsta/blob/main/lobsta/data/config.example.toml",
            "", "[telegram]", 'token_file = "telegram-token"', "", *sections, search,
            "[sandbox]", f"enabled = {toml_value(enabled)}", ""])
        config_file.write_text(config_text, encoding="utf-8")
        config_file.chmod(0o600)
        cfgmod.load(home)

    code = Access(home).ensure_code()
    print("\nDone. Start lobsta with:  lobsta")
    if code:
        print(f"Then send  /pair {code}  to your bot in Telegram.")
    return 0


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        print("lobsta runs on Linux. On Windows, run it inside WSL2: see docs/windows.md.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(prog="lobsta", description="🦞 Your own AI assistant on Telegram, with any "
                                     "OpenAI-compatible model. Run without a command to start it.")
    parser.add_argument("--home", type=Path, default=HOME, help=f"data folder (default {HOME}; env LOBSTA_HOME)")
    parser.add_argument("--version", action="version", version=f"lobsta {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")
    s = sub.add_parser("setup", help="configure Telegram, models, search and the sandbox")
    s.add_argument("--token-file", help=argparse.SUPPRESS)
    for flag in ("--base-url", "--model", "--name", "--api-key-file"):
        s.add_argument(flag, help=argparse.SUPPRESS)
    s.add_argument("--context", type=int, help=argparse.SUPPRESS)
    s.add_argument("--vision", action=argparse.BooleanOptionalAction, default=None, help=argparse.SUPPRESS)
    s.add_argument("--effort-preset", choices=list(EFFORT_PRESETS), help=argparse.SUPPRESS)
    s.add_argument("--search", choices=["exa", "none"], help=argparse.SUPPRESS)
    s.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("doctor", help="check everything and explain how to fix problems")
    e = sub.add_parser("eval", help="score a model on realistic messages")
    e.add_argument("--model", help="model name from config.toml (default: the first)")
    e.add_argument("--effort", help="effort level (default: the model's default)")
    e.add_argument("--only", help="comma-separated case names")
    c = sub.add_parser("config", help="open config.toml in your editor")
    c.add_argument("--path", action="store_true", help="only print its path")
    b = sub.add_parser("sandbox", help="build the sandbox image, or remove its containers")
    b.add_argument("action", choices=["build", "clean"])
    args = parser.parse_args(argv)
    args.home = args.home.expanduser().resolve()
    for attr in ("token_file", "base_url", "model", "name", "api_key_file", "context", "vision", "effort_preset",
                 "search", "yes"):
        if not hasattr(args, attr):
            setattr(args, attr, None)
    handlers = {None: cmd_run, "setup": cmd_setup, "doctor": cmd_doctor, "eval": cmd_eval, "config": cmd_config,
                "sandbox": cmd_sandbox}
    try:
        return handlers[args.command](args)
    except ConfigError as e:
        print(f"lobsta: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 130
