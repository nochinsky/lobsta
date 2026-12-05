"""lobsta command line: setup, start, stop, status, run, doctor, sandbox build."""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import logging.handlers
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from lobsta import __version__, config as cfgmod
from lobsta.config import HOME, ConfigError

IS_WIN = os.name == "nt"


# ---------- single-instance lock: the running bot holds it; its pid is in lobsta.pid ----------
def _try_lock(f) -> bool:
    try:
        f.seek(0)
        if IS_WIN:
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f):
    try:
        f.seek(0)
        if IS_WIN:
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def running_pid(home: Path) -> int | None:
    """PID of the running bot, or None. The lock proves the PID file belongs to a live bot."""
    lock = home / "lobsta.lock"
    if not lock.exists():
        return None
    with open(lock, "a+") as f:
        if _try_lock(f):
            _unlock(f)
            return None
    try:
        return int((home / "lobsta.pid").read_text().strip())
    except (FileNotFoundError, ValueError):
        return -1


# ---------- commands ----------
def cmd_run(args) -> int:
    home = args.home
    home.mkdir(parents=True, exist_ok=True)
    lock = open(home / "lobsta.lock", "a+")
    if not _try_lock(lock):
        print("lobsta is already running (lobsta stop).", file=sys.stderr)
        return 1
    (home / "lobsta.pid").write_text(str(os.getpid()))
    config = cfgmod.load(home)
    setup_logging(home, config.secrets(), console=not args.background)
    log = logging.getLogger("lobsta")
    if not IS_WIN:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    from lobsta.bot import Bot
    try:
        Bot(config).run()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("stopping")
        if config.sandbox.enabled:
            from lobsta.tools import sandbox
            try:
                sandbox.get(config.sandbox).remove_all()
            except Exception:
                pass
        _unlock(lock)
    return 0


def setup_logging(home: Path, secrets: list[str], console: bool):
    (home / "logs").mkdir(exist_ok=True)

    class Redact(logging.Filter):
        def filter(self, record):
            msg = record.getMessage()
            for s in secrets:
                msg = msg.replace(s, "<redacted>")
            record.msg, record.args = msg, ()
            return True

    handlers = [logging.handlers.RotatingFileHandler(home / "logs" / "lobsta.log", maxBytes=5_000_000, backupCount=3,
                                                     encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler())
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger("lobsta")
    root.setLevel(logging.INFO)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(Redact())
        root.addHandler(h)


def cmd_start(args) -> int:
    home = args.home
    if pid := running_pid(home):
        print(f"lobsta is already running (pid {pid}).")
        return 0
    try:
        cfgmod.load(home)
    except ConfigError as e:
        print(f"Cannot start: {e}", file=sys.stderr)
        return 1
    (home / "logs").mkdir(parents=True, exist_ok=True)
    out = open(home / "logs" / "lobsta.out", "ab")
    env = {**os.environ, "LOBSTA_HOME": str(home),
           "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parent.parent), os.environ.get("PYTHONPATH")]))}
    argv = [sys.executable, "-m", "lobsta", "run", "--background"]
    if IS_WIN:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(argv, stdout=out, stderr=out, stdin=subprocess.DEVNULL, env=env,
                             creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except OSError:
            subprocess.Popen(argv, stdout=out, stderr=out, stdin=subprocess.DEVNULL, env=env, creationflags=flags)
    else:
        subprocess.Popen(argv, stdout=out, stderr=out, stdin=subprocess.DEVNULL, env=env, start_new_session=True)
    for _ in range(40):
        time.sleep(0.25)
        if running_pid(home):
            break
    time.sleep(2)
    if not running_pid(home):
        print(f"lobsta exited at startup; see {home / 'logs'}", file=sys.stderr)
        return 1
    print(f"lobsta is running (pid {running_pid(home)}). Log: {home / 'logs' / 'lobsta.log'}")
    show_pairing(home)
    return 0


def show_pairing(home: Path):
    from lobsta.access import Access
    for _ in range(20):
        a = Access(home)
        if a.allowed():
            return
        if code := a.code():
            print(f"\nPair your Telegram account: send  /pair {code}  to your bot.")
            return
        time.sleep(0.5)


def cmd_stop(args) -> int:
    home = args.home
    pid = running_pid(home)
    if not pid:
        print("lobsta is not running.")
    elif pid < 0:
        print("lobsta holds its lock but has no pid file; stop it manually.", file=sys.stderr)
        return 1
    else:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
        for _ in range(40):
            if not running_pid(home):
                break
            time.sleep(0.25)
        else:
            if not IS_WIN:
                os.kill(pid, signal.SIGKILL)
        print("lobsta stopped.")
    try:
        config = cfgmod.load(home)
        if config.sandbox.enabled:
            from lobsta.tools import sandbox
            sandbox.get(config.sandbox).remove_all()
    except Exception:
        pass
    return 0


def cmd_status(args) -> int:
    home = args.home
    pid = running_pid(home)
    print(f"lobsta {__version__} — {'running (pid %s)' % pid if pid else 'not running'}")
    print(f"home: {home}")
    try:
        config = cfgmod.load(home)
        print(f"models: {', '.join(f'{n} ({m.model} @ {m.base_url})' for n, m in config.models.items())}")
        print(f"sandbox: {'on (' + config.sandbox.docker + ', ' + config.sandbox.image + ')' if config.sandbox.enabled else 'off'}")
        print(f"search: {config.search}")
    except ConfigError as e:
        print(f"config: {e}")
    if pid:
        show_pairing(home)
    log = home / "logs" / "lobsta.log"
    if log.exists():
        print("\nlast log lines:")
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]:
            print("  " + line[:200])
    return 0


def cmd_doctor(args) -> int:
    home, ok = args.home, True

    def check(name, fn):
        nonlocal ok
        try:
            detail = fn()
            print(f"  ✔ {name}{' — ' + detail if detail else ''}")
        except Exception as e:
            ok = False
            print(f"  ✘ {name} — {e}")

    print(f"lobsta {__version__}, Python {sys.version.split()[0]}, home {home}")
    try:
        config = cfgmod.load(home)
    except ConfigError as e:
        print(f"  ✘ config — {e}")
        return 1
    print("  ✔ config")
    from lobsta import llm
    from lobsta.telegram import Telegram
    from lobsta.tools import sandbox, web

    for m in config.models.values():
        def model_check(m=m):
            ids = llm.list_models(m.base_url, m.api_key)
            if m.model not in ids:
                raise RuntimeError(f"server does not list {m.model!r} (has: {', '.join(ids[:8])})")
            return f"{m.model} @ {m.base_url}"
        check(f"model {m.name}", model_check)
    check("telegram", lambda: "@" + Telegram(config.telegram_token).call("getMe")["username"])
    if config.search == "exa":
        check("web search (Exa)", lambda: f"{len(web.exa('web_search_exa', {'query': 'python.org', 'numResults': 1}, config.exa_api_key))} chars")
    if config.sandbox.enabled:
        def sandbox_check():
            problem = sandbox.get(config.sandbox).check()
            if problem:
                raise RuntimeError(problem)
            return config.sandbox.image
        check("sandbox", sandbox_check)
    return 0 if ok else 1


def cmd_sandbox(args) -> int:
    config = cfgmod.load(args.home)
    from lobsta.tools import sandbox
    box = sandbox.get(config.sandbox)
    if args.action == "build":
        return box.build()
    if args.action == "clean":
        box.remove_all()
        print("Removed all lobsta sandbox containers (workspace files are kept).")
        return 0
    return 1


# ---------- setup ----------
def ask(question: str, default: str = "") -> str:
    answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    return answer or default


def yes(question: str, default: bool = True) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


THINKING = {
    "qwen": ('{ chat_template_kwargs = { enable_thinking = true } }', '{ chat_template_kwargs = { enable_thinking = false } }'),
    "openai": ('{ reasoning_effort = "high" }', '{ reasoning_effort = "minimal" }'),
    "none": None,
}


def find_docker() -> str | None:
    candidates = ["docker"] + (["wsl docker"] if IS_WIN and shutil.which("wsl") else [])
    for prefix in candidates:
        if prefix == "docker" and not shutil.which("docker"):
            continue
        try:
            r = subprocess.run([*prefix.split(), "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=90)
            if r.returncode == 0:
                return prefix
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def cmd_setup(args) -> int:
    from lobsta import llm
    from lobsta.telegram import Telegram, TelegramError
    home: Path = args.home
    home.mkdir(parents=True, exist_ok=True)
    print(f"lobsta setup — everything is stored in {home}\n")

    # Telegram
    token_file = home / "telegram-token"
    if token_file.exists():
        print("Telegram: token already saved.")
    else:
        if args.token_file:
            token = cfgmod.read_secret(str(Path(args.token_file).resolve()), home)
        else:
            print("Create a bot with @BotFather in Telegram (/newbot) and paste its token (input hidden).")
            token = getpass.getpass("Bot token: ").strip()
        try:
            name = Telegram(token).call("getMe")["username"]
        except TelegramError as e:
            print(f"That token does not work: {e}", file=sys.stderr)
            return 1
        token_file.write_text(f"# Telegram bot token for @{name}. Private.\n{token}\n", encoding="utf-8")
        if not IS_WIN:
            token_file.chmod(0o600)
        print(f"Telegram: @{name} saved.")

    config_file = home / "config.toml"
    if config_file.exists():
        print(f"Config: keeping {config_file} (edit it to change models or tools).")
    else:
        # Model
        base_url = args.base_url or ask("Model server URL (OpenAI-compatible; llama.cpp :8080/v1, Ollama :11434/v1, LM Studio :1234/v1)",
                                        "http://127.0.0.1:8080/v1")
        key_line = ""
        api_key = ""
        if args.api_key_file:
            key_line = f"api_key_file = {toml_str(str(Path(args.api_key_file).resolve()))}"
            api_key = cfgmod.read_secret(str(Path(args.api_key_file).resolve()), home)
        try:
            ids = llm.list_models(base_url, api_key)
        except Exception as e:
            if not args.api_key_file and "401" in str(e):
                path = ask("The server needs an API key. Path to a file containing it")
                key_line = f"api_key_file = {toml_str(str(Path(path).resolve()))}"
                api_key = cfgmod.read_secret(str(Path(path).resolve()), home)
                ids = llm.list_models(base_url, api_key)
            else:
                print(f"Cannot list models at {base_url}: {e}", file=sys.stderr)
                ids = []
        if ids:
            print("Models on the server: " + ", ".join(ids))
        model_id = args.model or ask("Model id", ids[0] if ids else "")
        name = args.name or ask("Short name for it in Telegram", model_id.split("/")[-1].split(":")[0])
        context = args.context or int(ask("Context length (tokens)", "32768"))
        vision = args.vision if args.vision is not None else yes("Does it accept images?", False)
        thinking = args.thinking or ask("Reasoning switch: qwen, openai or none", "none")
        # Sandbox
        docker = args.docker if args.docker is not None else find_docker()
        sandbox_on = bool(docker) and (args.yes or yes(f"Docker found ({docker}). Enable the sandbox (python/bash tools)?"))
        lines = [
            "# lobsta configuration. Reference: lobsta/data/config.example.toml in the lobsta repository.",
            "", "[telegram]", 'token_file = "telegram-token"', "",
            f"[models.{name}]", f"base_url = {toml_str(base_url)}", f"model = {toml_str(model_id)}",
            *([key_line] if key_line else []), f"context = {context}", f"vision = {'true' if vision else 'false'}",
        ]
        if THINKING.get(thinking):
            on, off = THINKING[thinking]
            lines += [f"[models.{name}.thinking]", f"on = {on}", f"off = {off}"]
        lines += ["", "[sandbox]", f"enabled = {'true' if sandbox_on else 'false'}",
                  f"docker = {toml_str(docker or 'docker')}", 'image = "lobsta-sandbox:1"', "network = true", "",
                  "[search]", 'provider = "exa"', "", "[agent]", "max_steps = 25",
                  f"default_thinking = {'true' if THINKING.get(thinking) else 'false'}", ""]
        config_file.write_text("\n".join(lines), encoding="utf-8")
        print(f"Config: written to {config_file}")

    config = cfgmod.load(home)
    if config.sandbox.enabled:
        from lobsta.tools import sandbox
        box = sandbox.get(config.sandbox)
        if box.docker("image", "inspect", config.sandbox.image).returncode:
            if args.yes or yes(f"Build the sandbox image {config.sandbox.image} now (downloads ~1 GB)?"):
                if box.build():
                    print("Sandbox build failed; retry with: lobsta sandbox build", file=sys.stderr)
            else:
                print("Later: lobsta sandbox build")

    from lobsta.access import Access
    code = Access(home).ensure_code()
    print("\nDone. Start with:  lobsta start")
    if code:
        print(f"Then send  /pair {code}  to your bot in Telegram.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lobsta", description="Self-hosted Telegram assistant for OpenAI-compatible models.")
    parser.add_argument("--home", type=Path, default=HOME, help=f"data folder (default {HOME}; env LOBSTA_HOME)")
    parser.add_argument("--version", action="version", version=f"lobsta {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup", help="interactive setup (safe to re-run)")
    s.add_argument("--token-file", help="read the Telegram token from this file")
    s.add_argument("--base-url"), s.add_argument("--model"), s.add_argument("--name"), s.add_argument("--api-key-file")
    s.add_argument("--context", type=int), s.add_argument("--thinking", choices=list(THINKING))
    s.add_argument("--vision", action=argparse.BooleanOptionalAction, default=None)
    s.add_argument("--docker", help='docker command prefix, e.g. "wsl docker"; "" disables the sandbox')
    s.add_argument("--yes", action="store_true", help="accept defaults for yes/no questions")
    sub.add_parser("start", help="start in the background")
    sub.add_parser("stop", help="stop (and remove sandbox containers)")
    sub.add_parser("status", help="show state, models, pairing code, recent log")
    r = sub.add_parser("run", help="run in the foreground (Ctrl+C to stop)")
    r.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("doctor", help="check models, Telegram, search and sandbox")
    b = sub.add_parser("sandbox", help="manage the sandbox")
    b.add_argument("action", choices=["build", "clean"])
    args = parser.parse_args(argv)
    args.home = args.home.expanduser().resolve()
    try:
        return {"setup": cmd_setup, "start": cmd_start, "stop": cmd_stop, "status": cmd_status, "run": cmd_run,
                "doctor": cmd_doctor, "sandbox": cmd_sandbox}[args.command](args)
    except ConfigError as e:
        print(f"lobsta: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
