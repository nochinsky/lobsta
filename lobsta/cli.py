"""lobsta command line. Linux (including WSL2) and macOS; the background service uses systemd."""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from lobsta import __version__, config as cfgmod
from lobsta.config import HOME, ConfigError

UNIT = "lobsta.service"
UNIT_FILE = Path.home() / ".config" / "systemd" / "user" / UNIT


def systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=check)


def service_installed() -> bool:
    return UNIT_FILE.exists()


# ---------- run (foreground; what the service executes) ----------
def cmd_run(args) -> int:
    import fcntl
    home = args.home
    home.mkdir(parents=True, exist_ok=True)
    lock = open(home / "lobsta.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("lobsta is already running (lobsta status).", file=sys.stderr)
        return 1
    config = cfgmod.load(home)
    setup_logging(config.secrets())
    log = logging.getLogger("lobsta")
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
    return 0


def setup_logging(secrets: list[str]):
    """Log to stderr; under systemd that is the journal (journalctl --user -u lobsta)."""
    class Redact(logging.Filter):
        def filter(self, record):
            msg = record.getMessage()
            for s in secrets:
                msg = msg.replace(s, "<redacted>")
            record.msg, record.args = msg, ()
            return True

    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s" if os.environ.get("INVOCATION_ID")
                                           else "%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    handler.addFilter(Redact())
    root = logging.getLogger("lobsta")
    root.setLevel(logging.INFO)
    root.addHandler(handler)


# ---------- service ----------
def cmd_service(args) -> int:
    if args.action == "uninstall":
        systemctl("disable", "--now", UNIT)
        UNIT_FILE.unlink(missing_ok=True)
        systemctl("daemon-reload")
        print("Service removed.")
        return 0
    if not shutil.which("systemctl"):
        print("systemd is not available; run lobsta in the foreground with: lobsta run", file=sys.stderr)
        return 1
    cfgmod.load(args.home)  # fail early on a broken config
    package_root = Path(__file__).resolve().parent.parent
    UNIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    UNIT_FILE.write_text(f"""[Unit]
Description=lobsta Telegram assistant
Wants=network-online.target
After=network-online.target

[Service]
Environment=LOBSTA_HOME={args.home}
Environment=PYTHONPATH={package_root}
Environment=PYTHONUNBUFFERED=1
ExecStart={sys.executable} -m lobsta run
Restart=on-failure
RestartSec=15

[Install]
WantedBy=default.target
""", encoding="utf-8")
    systemctl("daemon-reload", check=True)
    r = systemctl("enable", "--now", UNIT)
    if r.returncode:
        print(r.stderr.strip(), file=sys.stderr)
        return 1
    print(f"Installed and started {UNIT_FILE}")
    linger = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"],
                            capture_output=True, text=True).stdout.strip()
    if linger != "Linger=yes":
        print(f"To keep it running without a login session: sudo loginctl enable-linger {os.environ.get('USER', '$USER')}")
    show_pairing(args.home)
    return 0


def _service_cmd(action: str, args) -> int:
    if not service_installed():
        print("The service is not installed: lobsta service install   (or run in the foreground: lobsta run)",
              file=sys.stderr)
        return 1
    r = systemctl(action, UNIT)
    if r.returncode:
        print(r.stderr.strip(), file=sys.stderr)
        return 1
    print(f"lobsta: {systemctl('is-active', UNIT).stdout.strip()}")
    if action in ("start", "restart"):
        show_pairing(args.home)
    return 0


def show_pairing(home: Path):
    import time
    from lobsta.access import Access
    for _ in range(20):
        a = Access(home)
        if a.allowed():
            return
        if code := a.code():
            print(f"\nPair your Telegram account: send  /pair {code}  to your bot.")
            return
        time.sleep(0.5)


def cmd_status(args) -> int:
    home = args.home
    state = systemctl("is-active", UNIT).stdout.strip() if service_installed() else "service not installed"
    print(f"lobsta {__version__} — {state}")
    print(f"home: {home}")
    try:
        config = cfgmod.load(home)
        print(f"models: {', '.join(f'{n} ({m.model} @ {m.base_url})' for n, m in config.models.items())}")
        print(f"sandbox: {'on (' + config.sandbox.image + ')' if config.sandbox.enabled else 'off'} · search: {config.search}")
    except ConfigError as e:
        print(f"config: {e}")
    from lobsta.access import Access
    if code := Access(home).code():
        print(f"\nNot paired yet: send  /pair {code}  to your bot.")
    if service_installed():
        log = subprocess.run(["journalctl", "--user", "-u", UNIT, "-n", "8", "--no-pager", "-o", "short-iso"],
                             capture_output=True, text=True).stdout.strip()
        if log:
            print("\n" + log)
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
            if problem := sandbox.get(config.sandbox).check():
                raise RuntimeError(problem)
            return config.sandbox.image
        check("sandbox", sandbox_check)
    return 0 if ok else 1


def cmd_eval(args) -> int:
    from lobsta import evals
    config = cfgmod.load(args.home)
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    return evals.run(config, args.model, args.thinking, only)


def cmd_sandbox(args) -> int:
    config = cfgmod.load(args.home)
    from lobsta.tools import sandbox
    box = sandbox.get(config.sandbox)
    if args.action == "build":
        return box.build()
    box.remove_all()
    print("Removed all lobsta sandbox containers (workspace files are kept).")
    return 0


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


def docker_works(prefix: str) -> bool:
    try:
        return subprocess.run([*prefix.split(), "version"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def cmd_setup(args) -> int:
    from lobsta import llm
    from lobsta.telegram import Telegram, TelegramError
    home: Path = args.home
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    print(f"lobsta setup — everything is stored in {home}\n")

    token_file = home / "telegram-token"
    if token_file.exists():
        print("Telegram: token already saved.")
    else:
        if args.token_file:
            token = cfgmod.read_secret(str(Path(args.token_file).expanduser().resolve()), home)
        else:
            print("Create a bot with @BotFather in Telegram (/newbot) and paste its token (input hidden).")
            token = getpass.getpass("Bot token: ").strip()
        try:
            name = Telegram(token).call("getMe")["username"]
        except TelegramError as e:
            print(f"That token does not work: {e}", file=sys.stderr)
            return 1
        token_file.write_text(f"# Telegram bot token for @{name}. Private.\n{token}\n", encoding="utf-8")
        token_file.chmod(0o600)
        print(f"Telegram: @{name} saved.")

    config_file = home / "config.toml"
    if config_file.exists():
        print(f"Config: keeping {config_file} (edit it to change models or tools).")
    else:
        base_url = args.base_url or ask("Model server URL (OpenAI-compatible; llama.cpp :8080/v1, Ollama :11434/v1, "
                                        "LM Studio :1234/v1)", "http://127.0.0.1:8080/v1")
        key_line, api_key = "", ""
        key_path = args.api_key_file
        try:
            if key_path:
                api_key = cfgmod.read_secret(str(Path(key_path).expanduser().resolve()), home)
            ids = llm.list_models(base_url, api_key)
        except Exception as e:
            if not key_path and "401" in str(e):
                key_path = ask("The server needs an API key. Path to a file containing it")
                api_key = cfgmod.read_secret(str(Path(key_path).expanduser().resolve()), home)
                ids = llm.list_models(base_url, api_key)
            else:
                print(f"Cannot list models at {base_url}: {e}", file=sys.stderr)
                ids = []
        if key_path:
            key_line = f"api_key_file = {toml_str(str(Path(key_path).expanduser().resolve()))}"
        if ids:
            print("Models on the server: " + ", ".join(ids))
        model_id = args.model or ask("Model id", ids[0] if ids else "")
        name = args.name or ask("Short name for it in Telegram", model_id.split("/")[-1].split(":")[0])
        context = args.context or int(ask("Context length (tokens)", "32768"))
        vision = args.vision if args.vision is not None else yes("Does it accept images?", False)
        thinking = args.thinking or ask("Reasoning switch: qwen, openai or none", "none")
        docker = args.docker if args.docker is not None else ("docker" if docker_works("docker") else "")
        sandbox_on = bool(docker) and (args.yes or yes("Docker works. Enable the Python sandbox?"))
        lines = [
            "# lobsta configuration. Every option: lobsta/data/config.example.toml in the lobsta repository.",
            "", "[telegram]", 'token_file = "telegram-token"', "",
            f"[models.{name}]", f"base_url = {toml_str(base_url)}", f"model = {toml_str(model_id)}",
            *([key_line] if key_line else []), f"context = {context}", f"vision = {'true' if vision else 'false'}",
        ]
        if THINKING.get(thinking):
            on, off = THINKING[thinking]
            lines += [f"[models.{name}.thinking]", f"on = {on}", f"off = {off}"]
        lines += ["", "[sandbox]", f"enabled = {'true' if sandbox_on else 'false'}",
                  f"docker = {toml_str(docker or 'docker')}", 'image = "lobsta-sandbox:1"', "network = true", "",
                  "[search]", 'provider = "exa"', "", "[agent]", "max_steps = 8",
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
    print("\nDone. Run it as a background service:  lobsta service install")
    print("      or in this terminal:              lobsta run")
    if code:
        print(f"Then send  /pair {code}  to your bot in Telegram.")
    return 0


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        print("lobsta runs on Linux and macOS. On Windows, install it inside WSL2 (see README).", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(prog="lobsta", description="Self-hosted Telegram assistant for OpenAI-compatible models.")
    parser.add_argument("--home", type=Path, default=HOME, help=f"data folder (default {HOME}; env LOBSTA_HOME)")
    parser.add_argument("--version", action="version", version=f"lobsta {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup", help="interactive setup (safe to re-run)")
    s.add_argument("--token-file", help="read the Telegram token from this file")
    s.add_argument("--base-url"), s.add_argument("--model"), s.add_argument("--name"), s.add_argument("--api-key-file")
    s.add_argument("--context", type=int), s.add_argument("--thinking", choices=list(THINKING))
    s.add_argument("--vision", action=argparse.BooleanOptionalAction, default=None)
    s.add_argument("--docker", help='docker command, e.g. "docker" or "sudo docker"; "" disables the sandbox')
    s.add_argument("--yes", action="store_true", help="accept defaults for yes/no questions")
    sub.add_parser("run", help="run in the foreground (Ctrl+C stops)")
    v = sub.add_parser("service", help="install or remove the systemd user service")
    v.add_argument("action", choices=["install", "uninstall"])
    for name, text in [("start", "start the service"), ("stop", "stop the service (removes sandbox containers)"),
                       ("restart", "restart the service (after config changes)")]:
        sub.add_parser(name, help=text)
    sub.add_parser("status", help="state, models, pairing code, recent log")
    sub.add_parser("doctor", help="check models, Telegram, search and sandbox")
    e = sub.add_parser("eval", help="score a model on realistic messages (lobsta/data/evals.toml)")
    e.add_argument("--model"), e.add_argument("--thinking", action="store_true")
    e.add_argument("--only", help="comma-separated case names")
    b = sub.add_parser("sandbox", help="build the sandbox image or remove its containers")
    b.add_argument("action", choices=["build", "clean"])
    args = parser.parse_args(argv)
    args.home = args.home.expanduser().resolve()
    handlers = {"setup": cmd_setup, "run": cmd_run, "service": cmd_service, "status": cmd_status,
                "doctor": cmd_doctor, "eval": cmd_eval, "sandbox": cmd_sandbox,
                "start": lambda a: _service_cmd("start", a), "stop": lambda a: _service_cmd("stop", a),
                "restart": lambda a: _service_cmd("restart", a)}
    try:
        return handlers[args.command](args)
    except ConfigError as e:
        print(f"lobsta: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
