"""python and send_file, run in a rootless Podman container per conversation (no daemon:
code that escaped the container would have your user's rights, not root's).

The container sees only the conversation's workspace folder (mounted at /workspace); files
persist there, the container itself is disposable: it is removed after `idle_minutes` and
recreated on the next call. Each python call is a fresh process (state lives in files), and
whatever it leaves running is killed when it ends.
Shell commands, when really needed, run from Python via subprocess.

Limits: the internet is open (pip, downloads, APIs), but not this computer or the local network
(a firewall in the container, set up as root before any code runs; the code itself runs without
privileges, so it can't change it). The system is read-only and /tmp is in memory, so the only
place on disk it can write is /workspace, which is capped at `disk`.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

from lobsta.config import DATA, Sandbox as SandboxConfig
from lobsta.tools import Tool, Turn, clip

LABEL = "lobsta.sandbox"
DEFAULT_IMAGE = "lobsta-sandbox:2"
# Built from lobsta/data/Containerfile by .github/workflows/release.yml; bump both tags together.
PUBLISHED_IMAGE = "ghcr.io/nochinsky/lobsta-sandbox:2"
INSTALL = "sudo apt install podman"
CHECK_EVERY = 1   # seconds between checks of the workspace's size while code runs

# Addresses the code may not reach: this computer, the local network, link-local (cloud
# metadata) and multicast. Everything else, the internet, is open.
BLOCKED_V4 = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
              "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3")
BLOCKED_V6 = ("::/127", "::ffff:0:0/96", "fc00::/7", "fe80::/10", "ff00::/8")


def firewall(resolvers: list[str]) -> str:
    """nftables rules for the container: name lookups go to its own resolvers (often local
    addresses), and only on port 53; every other blocked address is refused at once."""
    v4 = [r for r in resolvers if ":" not in r]
    v6 = [r for r in resolvers if ":" in r]
    dns = "".join(f"    {fam} daddr {{ {', '.join(rs)} }} meta l4proto {{ udp, tcp }} th dport 53 accept\n"
                  for fam, rs in (("ip", v4), ("ip6", v6)) if rs)
    return ("table inet lobsta {\n  chain out {\n    type filter hook output priority 0; policy accept;\n"
            '    oif "lo" accept\n' + dns +
            f"    ip daddr {{ {', '.join(BLOCKED_V4)} }} reject\n"
            f"    ip6 daddr {{ {', '.join(BLOCKED_V6)} }} reject\n  }}\n}}\n")


def size(text: str) -> int:
    """'5g', '500m', '2048k' or a number of bytes."""
    text = str(text).strip().lower().removesuffix("b")
    units = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}
    return int(float(text[:-1]) * units[text[-1]]) if text[-1:] in units else int(text)


def used(folder: Path) -> int:
    """Bytes in the files under folder."""
    total = 0
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


class SandboxError(Exception):
    pass


class Sandbox:
    def __init__(self, cfg: SandboxConfig, command: str = "podman"):
        self.cfg = cfg
        self.prefix = shlex.split(command)   # tests pass a fake podman
        self.last_used: dict[str, float] = {}
        self.lock = threading.Lock()

    def podman(self, *args: str, timeout: float | None = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([*self.prefix, *args], capture_output=True, timeout=timeout)
        except FileNotFoundError:
            raise SandboxError(f"Podman is not installed: {INSTALL}") from None

    def check(self) -> str:
        """'' if usable, otherwise what is wrong."""
        try:
            r = self.podman("version", "--format", "{{.Client.Version}}", timeout=60)
        except (SandboxError, subprocess.TimeoutExpired) as e:
            return str(e) or "Podman did not answer"
        if r.returncode:
            return f"Podman is not usable: {r.stderr.decode(errors='replace').strip()[:200]}"
        if not self.image_present():
            return f"sandbox image {self.cfg.image} is missing; run: lobsta sandbox build"
        return ""

    def image_present(self) -> bool:
        return self.podman("image", "inspect", self.cfg.image).returncode == 0

    def install_image(self) -> int:
        """Get the sandbox image: pull the published one if it matches, otherwise build locally
        from lobsta/data/Containerfile (streams output). Returns an exit code."""
        if self.cfg.image == DEFAULT_IMAGE:
            if subprocess.call([*self.prefix, "pull", PUBLISHED_IMAGE], stderr=subprocess.DEVNULL) == 0:
                return self.podman("tag", PUBLISHED_IMAGE, self.cfg.image).returncode
        return subprocess.call([*self.prefix, "build", "-t", self.cfg.image, str(DATA)])

    @staticmethod
    def name(key: str) -> str:
        return "lobsta-" + re.sub(r"[^a-zA-Z0-9_.-]", "-", key)

    def ensure(self, key: str, workspace: Path) -> str:
        name = self.name(key)
        workspace.mkdir(parents=True, exist_ok=True)
        with self.lock:
            r = self.podman("inspect", "-f", "{{.State.Running}}", name)
            if r.returncode == 0 and r.stdout.strip() == b"true":
                return name
            self.podman("rm", "-f", name)
            c = self.cfg
            r = self.podman(
                "run", "-d", "--name", name, "--label", f"{LABEL}=1", "--init",
                "--userns=keep-id",   # code runs as you, so files it writes in the workspace stay yours
                "--user", "0:0",      # only the idle main process: code runs as you, and can't stop it
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", "HOME=/tmp",
                "--read-only",        # with /tmp, /var/tmp and /run in memory (counted in --memory)
                "--memory", c.memory, "--cpus", str(c.cpus), "--pids-limit", "512",
                "--ulimit", f"fsize={size(c.disk)}",   # no single file larger than the workspace may be
                "-v", f"{workspace.resolve()}:/workspace", "-w", "/workspace",
                c.image, "sleep", "infinity", timeout=120)
            if r.returncode:
                raise SandboxError(f"cannot start sandbox: {r.stderr.decode(errors='replace').strip()[:300]}")
            resolvers = re.findall(r"(?m)^nameserver\s+(\S+)", self.podman("exec", name, "cat", "/etc/resolv.conf").stdout.decode())
            r = subprocess.run([*self.prefix, "exec", "-i", "--user", "0:0", "--privileged", name, "nft", "-f", "-"],
                               input=firewall(resolvers).encode(), capture_output=True, timeout=60)
            if r.returncode:   # never run code without it
                self.podman("rm", "-f", name)
                problem = r.stderr.decode(errors="replace").strip()[:200]
                raise SandboxError(f"cannot set up the sandbox's firewall ({problem}); "
                                   "if the image is older than lobsta 0.6, run: lobsta sandbox build")
            return name

    def stop_leftovers(self, name: str):
        """Kill every process the code started (the idle main process runs as root and stays)."""
        self.podman("exec", "--user", self.user, name, "sh", "-c", "kill -9 -1")

    @property
    def user(self) -> str:
        return f"{os.getuid()}:{os.getgid()}"

    def run_python(self, key: str, workspace: Path, code: str, turn: Turn | None = None) -> str:
        name = self.ensure(key, workspace)
        self.last_used[key] = time.time()
        t, limit = self.cfg.timeout, size(self.cfg.disk)
        proc = subprocess.Popen([*self.prefix, "exec", "-i", "--user", self.user, name,
                                 "timeout", "-k", "5", str(t), "python", "-"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if turn:
            turn.on_cancel.append(lambda: self.stop_leftovers(name))
        before, full = used(workspace), False
        deadline, data = time.time() + t + 30, code.encode()
        while True:
            try:
                out, _ = proc.communicate(data, timeout=CHECK_EVERY)
                break
            except subprocess.TimeoutExpired:
                data = None   # sent with the first call
                now = used(workspace)
                full = now > limit and now > before   # deleting files to get under it is fine
                if full or time.time() > deadline:
                    self.stop_leftovers(name)
                    proc.kill()
                    out, _ = proc.communicate()
                    break
        self.stop_leftovers(name)
        self.last_used[key] = time.time()
        text = out.decode("utf-8", errors="replace").rstrip()
        if full:
            text += (f"\n[stopped: /workspace grew past its {self.cfg.disk} limit; "
                     "delete files that aren't needed, or write less]")
        elif proc.returncode == 124:
            text += f"\n[timed out after {t}s]"
        elif proc.returncode:
            text += f"\n[exit code {proc.returncode}]"
        return clip(text, hint="print less, or save the output to a file and print the part you need") \
            or "(no output — print() what you want to see)"

    def remove(self, key: str):
        self.last_used.pop(key, None)
        self.podman("rm", "-f", self.name(key))

    def remove_idle(self):
        cutoff = time.time() - self.cfg.idle_minutes * 60
        for key, used in list(self.last_used.items()):
            if used < cutoff:
                self.remove(key)

    def remove_all(self):
        ids = self.podman("ps", "-aq", "--filter", f"label={LABEL}").stdout.decode().split()
        if ids:
            self.podman("rm", "-f", *ids)
        self.last_used.clear()


_instance: Sandbox | None = None


def get(cfg: SandboxConfig) -> Sandbox:
    global _instance
    if _instance is None or _instance.cfg is not cfg:
        _instance = Sandbox(cfg)
    return _instance


def tools(config) -> list[Tool]:
    box = get(config.sandbox)

    def python(args, turn: Turn):
        return box.run_python(turn.sandbox_key, turn.workspace, str(args.get("code", "")), turn)

    def send_file(args, turn: Turn):
        rel = str(args.get("path", "")).removeprefix("/workspace/").lstrip("/")
        path = (turn.workspace / rel).resolve()
        if not path.is_relative_to(turn.workspace.resolve()) or not path.is_file():
            return f"Error: no file {rel!r} in /workspace"
        if path.stat().st_size > 50 * 1024 * 1024:
            return "Error: file is larger than Telegram's 50 MB limit"
        turn.send_file(path, str(args.get("caption", ""))[:1000])
        return f"Sent {path.name} to the user."

    return [
        Tool("python",
             "Run Python 3 code and get its printed output. Use it for arithmetic, data analysis, files and charts. "
             "Runs in a Linux sandbox, working directory /workspace (files the user sent are there; files you write "
             "persist). It has internet access; numpy, pandas, matplotlib, scipy, sympy, requests and openpyxl are "
             "installed (pip install more via subprocess). Each call "
             "is a fresh process: print() results and save anything needed later to files.",
             {"type": "object", "properties": {"code": {"type": "string", "description": "Python 3 source"}},
              "required": ["code"]},
             python),
        Tool("send_file",
             "Send a file from /workspace to the user (images appear as photos). Use it for charts and files you made.",
             {"type": "object", "properties": {
                 "path": {"type": "string", "description": "Path inside /workspace, e.g. chart.png"},
                 "caption": {"type": "string"}}, "required": ["path"]},
             send_file),
    ]
