"""`lobsta setup`: Telegram (token and pairing), a model, the sandbox. Asks only what it
can't find out itself: model servers are found on the usual ports, the context length and
vision are asked from the server, the owner pairs by messaging the bot.

Also the environment checks `lobsta` and `lobsta doctor` share (probe, network_hint).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import termios
import tomllib
import tty
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from lobsta import __version__, config as cfgmod
from lobsta.store import write_atomic

COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def paint(text: str, code: str) -> str:
    """ANSI style (1 bold, 2 dim, 31 red, 32 green, 33 yellow) in a terminal; NO_COLOR turns it off."""
    return f"\033[{code}m{text}\033[0m" if COLOR else text


OK, WARN, BAD, NONE = paint("ok  ", "32"), paint("warn", "33"), paint("fail", "31"), "    "


def row(mark: str, name: str, detail: str = "") -> str:
    """One line of a check list: status, what, details."""
    return f"  {mark}  {name:<9} {detail}".rstrip()


# ---------- environment ----------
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



SERVERS = [(8080, "llama.cpp"), (11434, "Ollama"), (1234, "LM Studio"), (8000, "vLLM"), (30000, "SGLang")]


TOKEN = re.compile(r"\d+:[A-Za-z0-9_-]{30,}")   # a Telegram bot token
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


def ask_secret(question: str) -> str:
    """Read a secret, echoing • per character: a paste is visible without being readable."""
    print(question, end="", flush=True)
    if not sys.stdin.isatty():
        return sys.stdin.readline().strip()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setcbreak(fd, termios.TCSANOW)   # no echo, one key at a time; Ctrl+C still works
    chars: list[bytes] = []
    try:
        while (c := os.read(fd, 1)) not in (b"\r", b"\n", b""):
            if c in (b"\x7f", b"\b"):
                if chars:
                    chars.pop()
                    print("\b \b", end="", flush=True)
            elif c >= b" ":
                chars.append(c)
                print("•", end="", flush=True)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        print()
    return b"".join(chars).decode(errors="replace").strip()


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


def model_section(name: str, base_url: str, model: str, context: int, vision: bool,
                  api_key: str = "", api_key_file: str = "") -> str:
    lines = [f"[models.{toml_key(name)}]", f"base_url = {toml_value(base_url)}", f"model = {toml_value(model)}"]
    if api_key_file:
        lines.append(f"api_key_file = {toml_value(api_key_file)}")
    elif api_key:
        lines.append(f"api_key = {toml_value(api_key)}")
    lines += [f"context = {context}", f"vision = {toml_value(vision)}"]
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


def server_facts(base_url: str, model: str, api_key: str = "") -> tuple[int | None, bool | None]:
    """(context length, reads images) as the server reports them; None where it doesn't say."""
    root = re.sub(r"/v1$", "", base_url.rstrip("/"))

    def get(url: str, body: dict | None = None) -> dict:
        headers = {"User-Agent": f"lobsta/{__version__}", **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
                   **({"Content-Type": "application/json"} if body is not None else {})}
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                data = json.load(r)
            return data if isinstance(data, dict) else {}
        except urllib.error.HTTPError as e:
            e.close()
            return {}
        except (OSError, ValueError):
            return {}

    context = vision = None
    props = get(f"{root}/props")                                        # llama.cpp
    if props:
        context = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
        if isinstance(props.get("modalities"), dict):
            vision = bool(props["modalities"].get("vision"))
    if context is None or vision is None:   # vLLM, SGLang; llama.cpp in router mode; OpenRouter-style lists
        entry = next((m for m in get(f"{root}/v1/models").get("data", []) if m.get("id") == model), {})
        args = [str(a) for a in (entry.get("status") or {}).get("args") or []]   # llama.cpp router: the model's flags
        flag = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("--ctx-size", "-c")), "")
        context = context or entry.get("max_model_len") or (int(flag) if flag.isdigit() else 0) \
            or entry.get("context_length")   # the model's maximum: only when nothing says what is served
        modalities = (entry.get("architecture") or {}).get("input_modalities")
        if vision is None and isinstance(modalities, list):
            vision = "image" in modalities
    if context is None or vision is None:                               # LM Studio
        lm = get(f"{root}/api/v0/models/{urllib.parse.quote(model, safe='')}")
        context = context or lm.get("loaded_context_length")
        if vision is None and "type" in lm:
            vision = lm["type"] == "vlm"
    if context is None or vision is None:                               # Ollama
        show = get(f"{root}/api/show", {"model": model})
        if m := re.search(r"num_ctx\s+(\d+)", str(show.get("parameters", ""))):
            context = context or int(m[1])
        if vision is None and isinstance(show.get("capabilities"), list):
            vision = "vision" in show["capabilities"]
    return (int(context) if context else None), vision


def model_name(model: str, taken) -> str:
    """A short, unique name for /model in Telegram, from the model id."""
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", model.split("/")[-1].split(":")[0]).strip("-") or "model"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def setup_model(args, home: Path, taken=()) -> str | None:
    """Ask about one model; returns its TOML section, or None."""
    servers = [] if args.base_url else find_servers()
    base_url = args.base_url
    if not servers and not base_url:
        print("  No model server found on this computer. How to start one: "
              "https://github.com/nochinsky/lobsta/blob/main/docs/models.md")
    while not base_url:
        if servers:
            options = [f"{label} at {url}  " + (f"({len(ids)} models)" if state == "ok" else "(needs an API key)")
                       for label, url, state, ids in servers]
            i = choose("  Server", options + ["another address (a cloud API or another server)"])
            if i < len(servers):
                base_url = servers[i][1]
                break
        base_url = ask("  Server URL (OpenAI-compatible, ends in /v1)", "" if servers else "http://127.0.0.1:8080/v1")
    api_key, key_file = "", ""
    if args.api_key_file:
        key_file = str(Path(args.api_key_file).expanduser().resolve())
        api_key = cfgmod.read_secret(key_file, home)
    state, ids = probe(base_url, api_key, timeout=5)
    if state == "key" and not args.api_key_file:
        answer = ask_secret("  The server needs an API key. Paste it, or the path of a file containing it: ")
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
    else:
        model = ask("  Model id (as the server calls it)")
    if not model:
        return None
    found_context, found_vision = server_facts(base_url, model, api_key) if state == "ok" else (None, None)
    ollama = ":11434" in base_url   # Ollama's own default context is small: guess low, not high
    context = args.context or found_context or int(ask(
        "  Context length in tokens (" + ("Ollama: OLLAMA_CONTEXT_LENGTH or the app's settings" if ollama
                                         else "see the server's settings") + ")", "4096" if ollama else "32768"))
    vision = args.vision if args.vision is not None else found_vision
    if vision is None:
        vision = yes("  Can it read images?", False)
    name = args.name or model_name(model, taken)
    print(f"  {OK} {model}: {context} tokens of context{', reads images' if vision else ''}"
          f"{' (from the server)' if found_context and not args.context else ''}; "
          f"called {name!r} in Telegram")
    return model_section(name, base_url, model, context, vision, api_key, key_file)


def pair_now(tg, access, bot_name: str) -> bool:
    """Wait for the owner's first message to the bot and allow that account. False if skipped."""
    from lobsta.telegram import TelegramError
    print(f"  Now open https://t.me/{bot_name} and press Start, to connect your account (Ctrl+C skips)…")
    offset = 0
    try:
        while True:
            for update in tg.call("getUpdates", _timeout=70, timeout=50, offset=offset, allowed_updates=["message"]):
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                user = message.get("from") or {}
                if (message.get("chat") or {}).get("type") != "private" or not user.get("id"):
                    continue
                who = user.get("first_name", "") + (f" (@{user['username']})" if user.get("username") else "")
                if yes(f"  Message from {who.strip()}. Is this you?"):
                    access.add(user["id"])
                    tg.call("getUpdates", offset=offset, timeout=0)   # mark it read, so lobsta doesn't answer it later
                    tg.call("sendMessage", chat_id=message["chat"]["id"],
                            text="Connected ✓ I'll answer once lobsta is running on your computer.")
                    print(f"  {OK} connected: only you can use @{bot_name}")
                    return True
    except KeyboardInterrupt:
        print()
    except TelegramError as e:
        print(f"  {WARN} couldn't read the bot's messages: {e}")
    return False


def setup_exa(home: Path) -> bool:
    """Ask for an optional Exa key, check it with one search and save it as LOBSTA_HOME/exa-key."""
    from lobsta.tools.web import exa, no_credits
    print("  lobsta searches the web with Exa. Without a key it uses Exa's free tier, which is rate-limited")
    print("  (searches fail with HTTP 429 at busy times). A free key avoids that: https://dashboard.exa.ai/api-keys")
    while True:
        key = ask_secret("  Exa API key (Enter to skip): ")
        if not key:
            print("  Skipped: searching with the free tier.")
            return False
        try:
            exa("web_search_exa", {"query": "python.org", "numResults": 1}, key, timeout=20)
            note = f"  {OK} key works"
        except Exception as e:
            if no_credits(e):   # a real key; the account has no credits (yet)
                note = (f"  {WARN} the key is valid, but your Exa account has no credits (see Billing at\n"
                        "    https://dashboard.exa.ai). Until it has some, lobsta searches with the free tier.")
            else:
                print(f"  {BAD} that key didn't work: {str(e).splitlines()[0]}", file=sys.stderr)
                if not sys.stdin.isatty():
                    return False
                continue
        write_atomic(home / cfgmod.EXA_KEY, f"# Exa API key for lobsta's web search. Private.\n{key}\n", 0o600)
        print(note)
        return True


def run(args) -> int:
    """`lobsta setup`."""
    from lobsta.access import Access
    from lobsta.telegram import Telegram, TelegramError
    global ACCEPT_DEFAULTS
    ACCEPT_DEFAULTS = bool(args.yes)
    home: Path = args.home
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    config_file = home / "config.toml"
    print(f"{paint('lobsta setup', '1')}  {paint(f'everything is saved in {home}', '2')}\n")

    if config_file.exists() and not args.yes:
        what = choose("Already configured. What now", ["add a model", "add an Exa key (web search without rate limits)",
                                                       "start over (keeps the token, pairing and chats)", "nothing"], 4)
        if what == 0:
            taken = tomllib.loads(config_file.read_text(encoding="utf-8")).get("models", {})
            section = setup_model(args, home, taken)
            if section:
                with config_file.open("a", encoding="utf-8") as f:
                    f.write("\n" + section)
                cfgmod.load(home)
                print("Added. Restart lobsta to use it (/model in Telegram).")
            return 0
        if what == 1:
            if setup_exa(home):
                print("Saved. Restart lobsta to use it.")
            return 0
        if what == 3:
            return 0
        config_file.replace(home / "config.toml.bak")
        print(f"(old config saved as {home / 'config.toml.bak'})\n")

    print(paint("1/4 Telegram", "1"))
    token_file = home / "telegram-token"
    bot_name = None
    if token_file.exists():
        token = cfgmod.read_secret("telegram-token", home)
        try:
            bot_name = Telegram(token).call("getMe")["username"]
            print(f"  {OK} @{bot_name} (token already saved)")
        except TelegramError as e:
            print(f"  {WARN} token already saved, but Telegram says: {e}")
    else:
        if not args.token_file:
            print("  In Telegram, open @BotFather, send /newbot, and paste the token it gives you.")
        while True:
            if args.token_file:
                token = cfgmod.read_secret(str(Path(args.token_file).expanduser().resolve()), home)
            else:
                token = ask_secret("  Bot token: ")
            try:
                if not TOKEN.fullmatch(token):
                    raise TelegramError("it should look like 123456789:AAH… (digits, a colon, then letters)")
                bot_name = Telegram(token).call("getMe")["username"]
                break
            except TelegramError as e:
                print(f"  {BAD} that token doesn't work: {e}", file=sys.stderr)
                if args.token_file or not sys.stdin.isatty():
                    return 1
        write_atomic(token_file, f"# Telegram bot token for @{bot_name}. Private.\n{token}\n", 0o600)
        print(f"  {OK} @{bot_name}")
    access = Access(home)
    if bot_name and not access.allowed() and not args.yes and sys.stdin.isatty():
        pair_now(Telegram(token), access, bot_name)

    search = args.search or "exa"
    if not config_file.exists():
        print("\n" + paint("2/4 Model", "1"))
        section = setup_model(args, home)
        if not section:
            print("No model configured; run lobsta setup again when your model server is ready.", file=sys.stderr)
            return 1
        if search == "exa":
            print("\n" + paint("3/4 Web search (Exa)", "1"))
            if (home / cfgmod.EXA_KEY).exists():
                print(f"  {OK} key already saved")
            elif args.yes or not sys.stdin.isatty():
                print("  free tier (add a free key later with: lobsta setup)")
            else:
                setup_exa(home)
        from lobsta.config import Sandbox
        from lobsta.tools import sandbox
        box = sandbox.get(Sandbox())
        problem = box.check()
        usable = not problem or "image" in problem
        write_atomic(config_file, "\n".join([
            "# lobsta configuration. All options: https://github.com/nochinsky/lobsta/blob/main/lobsta/data/config.example.toml",
            "", "[telegram]", 'token_file = "telegram-token"', "", section,
            "[search]", f"provider = {toml_value(search)}", "",
            "[sandbox]", f"enabled = {toml_value(usable)}", ""]), 0o600)
        cfgmod.load(home)

        print("\n" + paint("4/4 Python sandbox (Podman)", "1"))
        if not usable:
            print(f"  {WARN} {problem}\n  Without a sandbox, lobsta uses a simple calculator instead of Python.")
        elif problem:
            print("  Getting the sandbox image (one time, ~1 GB; Ctrl+C skips)…")
            try:
                failed = box.install_image()
            except KeyboardInterrupt:
                failed = True
                print()
            print(f"  {WARN} no sandbox image yet; get it later with: lobsta sandbox build" if failed
                  else f"  {OK} sandbox ready")
        else:
            print(f"  {OK} sandbox ready")

    print("\nDone. Change settings with `lobsta config`; add models or an Exa key with `lobsta setup`.")
    if args.starting:
        return 0
    print("Start lobsta with:  lobsta")
    if code := access.ensure_code():
        print(f"Then send  /pair {code}  to @{bot_name or 'your bot'} in Telegram.")
    return 0
