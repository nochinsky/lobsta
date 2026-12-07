"""lobsta command line.

    lobsta            run the bot in this terminal (Ctrl+C stops); runs setup first if needed
    lobsta setup      configure Telegram, a model and the sandbox (lobsta/setup.py)
    lobsta doctor     check everything and explain how to fix problems
    lobsta eval       check that a model works with lobsta (realistic messages)
    lobsta config     open the configuration in your editor (--path: print its path)
    lobsta sandbox    build the sandbox image / remove sandbox containers
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from lobsta import __version__, config as cfgmod, setup, update
from lobsta.config import HOME, ConfigError
from lobsta.setup import BAD, NONE, OK, WARN, in_wsl, network_hint, paint, probe, row, wsl_mirrored


# ---------- run ----------
class Formatter(logging.Formatter):
    def format(self, record):
        prefix = "" if record.levelno == logging.INFO else f"{record.levelname.lower()}: "
        clock = paint(time.strftime('%H:%M:%S', time.localtime(record.created)), "2")
        return f"{clock}  {prefix}{record.getMessage()}" + \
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
        args.starting = True
        if setup.run(args):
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

    print(paint(f"lobsta {__version__}", "1") + "\n")
    try:
        bot_name = Telegram(config.telegram_token).call("getMe")["username"]
    except TelegramError as e:
        print(row(BAD, "telegram", f"{e}: check your connection and the token (lobsta setup)"), file=sys.stderr)
        return 1
    print(row(OK, "telegram", f"@{bot_name}"))
    for m in config.models.values():
        state, ids = probe(m.base_url, m.api_key, timeout=3)
        if state == "ok" and m.model in ids:
            print(row(OK, "model", m.name + (f" ({m.model})" if m.model != m.name else "")))
        elif state == "ok":
            print(row(WARN, "model", f"{m.name}: the server doesn't list {m.model!r} (has: {', '.join(ids[:5])})"))
        else:
            reason = "wants an API key" if state == "key" else "not reachable yet; lobsta will use it once it's up"
            print(row(WARN, "model", f"{m.name} ({m.base_url}): {reason}"))
    s = config.search
    print(row(NONE, "search", "off") if s.provider == "none" else row(OK, "search", "Exa (your key)") if s.exa_api_key
          else row(WARN, "search", "Exa free tier, rate-limited; a free key avoids that: lobsta setup"))
    sandbox_ok = False
    if config.sandbox.enabled:
        problem = sandbox.get(config.sandbox).check()
        sandbox_ok = not problem
        print(row(OK, "sandbox", "Python in Podman") if sandbox_ok
              else row(WARN, "sandbox", f"{problem}; using calc instead of Python"))
    if code := Access(home).ensure_code():
        print(row(NONE, "pairing", f"send /pair {code} to @{bot_name} in Telegram"))
    if newer := update.available(home, timeout=2):
        print(row(WARN, "update", f"lobsta {newer} is out: stop lobsta, run {update.COMMAND}, start it again"))
    print("\nReady. Messages appear below; Ctrl+C stops.\n")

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
        print(row(OK if ok else (BAD if ok is False else WARN), name, detail))

    print(paint(f"lobsta {__version__}", "1") + "  " + paint(
        f"Python {sys.version.split()[0]} · {args.home}"
        f"{' · WSL' + (' (mirrored networking)' if wsl_mirrored() else '') if in_wsl() else ''}", "2") + "\n")
    try:
        config = cfgmod.load(args.home)
    except ConfigError as e:
        line(False, "config", str(e))
        return 1
    line(True, "config", str(args.home / "config.toml"))
    try:
        line(True, "telegram", "@" + Telegram(config.telegram_token).call("getMe")["username"])
    except Exception as e:
        line(False, "telegram", f"{e}: check the token (lobsta setup) and your connection")
    access = Access(args.home)
    n = len(access.allowed())
    line(True if n else None, "pairing", f"{n} account(s) paired" if n else
         f"nobody paired yet: start lobsta and send /pair {access.ensure_code()} to the bot")
    for m in config.models.values():
        state, ids = probe(m.base_url, m.api_key, timeout=5)
        if state == "ok" and m.model in ids:
            line(True, "model", m.name + (f" ({m.model})" if m.model != m.name else "") + f" at {m.base_url}")
        elif state == "ok":
            line(False, "model", f"{m.name}: the server doesn't list {m.model!r}; it has: {', '.join(ids[:8])}")
        elif state == "key":
            line(False, "model", f"{m.name}: the server rejected the API key")
        else:
            line(False, "model", f"{m.name}: {m.base_url} not reachable: {network_hint(m.base_url)}")
    if config.search.provider != "none":
        try:
            sample = web.tools(config)[0].run({"query": "python.org", "num_results": 1}, None)
            line(True, "search", f"Exa {'(your key)' if config.search.exa_api_key else 'free tier'}: "
                 f"{len(sample)} characters for a test query")
        except Exception as e:
            line(False, "search", str(e))
    if config.sandbox.enabled:
        problem = sandbox.get(config.sandbox).check()
        line(not problem, "sandbox", problem or f"{config.sandbox.image} ready (Podman)")
    newer = update.available(args.home)
    line(None if newer else True, "version", f"lobsta {newer} is out: {update.COMMAND}" if newer
         else f"{__version__} (newest)" if update.latest(args.home) else f"{__version__} (couldn't check for updates)")
    print("\nAll good." if not problems else f"\n{problems} problem(s).")
    return 1 if problems else 0


# ---------- other commands ----------
def cmd_eval(args) -> int:
    from lobsta import evals
    config = cfgmod.load(args.home)
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    return evals.run(config, args.model, only, args.runs)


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


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        print("lobsta runs on Linux. On Windows, run it inside WSL2: see docs/windows.md.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(prog="lobsta", description="Your own AI assistant on Telegram, with any "
                                     "OpenAI-compatible model. Run without a command to start it.")
    parser.add_argument("--home", type=Path, default=HOME, help=f"data folder (default {HOME}; env LOBSTA_HOME)")
    parser.add_argument("--version", action="version", version=f"lobsta {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")
    s = sub.add_parser("setup", help="configure Telegram, a model, web search and the sandbox")
    s.add_argument("--token-file", help=argparse.SUPPRESS)
    for flag in ("--base-url", "--model", "--name", "--api-key-file"):
        s.add_argument(flag, help=argparse.SUPPRESS)
    s.add_argument("--context", type=int, help=argparse.SUPPRESS)
    s.add_argument("--vision", action=argparse.BooleanOptionalAction, default=None, help=argparse.SUPPRESS)
    s.add_argument("--search", choices=["exa", "none"], help=argparse.SUPPRESS)
    s.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("doctor", help="check everything and explain how to fix problems")
    e = sub.add_parser("eval", help="check that a model works with lobsta")
    e.add_argument("--model", help="model name from config.toml (default: the first)")
    e.add_argument("--only", help="comma-separated case names")
    e.add_argument("--runs", type=int, default=1, help="runs per case (3 tells a solid pass from a lucky one)")
    c = sub.add_parser("config", help="open config.toml in your editor")
    c.add_argument("--path", action="store_true", help="only print its path")
    b = sub.add_parser("sandbox", help="build the sandbox image, or remove its containers")
    b.add_argument("action", choices=["build", "clean"])
    args = parser.parse_args(argv)
    args.home = args.home.expanduser().resolve()
    for attr in ("token_file", "base_url", "model", "name", "api_key_file", "context", "vision",
                 "search", "yes", "starting"):
        if not hasattr(args, attr):
            setattr(args, attr, None)
    handlers = {None: cmd_run, "setup": setup.run, "doctor": cmd_doctor, "eval": cmd_eval, "config": cmd_config,
                "sandbox": cmd_sandbox}
    try:
        return handlers[args.command](args)
    except ConfigError as e:
        print(f"lobsta: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 130
