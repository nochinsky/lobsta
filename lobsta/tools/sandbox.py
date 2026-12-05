"""python, bash and send_file, run in a Docker container per conversation.

The container sees only the conversation's workspace folder (mounted at /workspace); files
persist there, the container itself is disposable: it is removed after `idle_minutes` and
recreated on the next command. Each python/bash call is a fresh process (state lives in files).
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path, PureWindowsPath

from lobsta.config import DATA, Sandbox as SandboxConfig
from lobsta.tools import Tool, Turn

LABEL = "lobsta.sandbox"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SandboxError(Exception):
    pass


class Sandbox:
    def __init__(self, cfg: SandboxConfig):
        self.cfg = cfg
        self.prefix = shlex.split(cfg.docker, posix=os.name != "nt")
        self.via_wsl = Path(self.prefix[0]).stem.lower() == "wsl"
        self.last_used: dict[str, float] = {}
        self.lock = threading.Lock()

    # ---- docker plumbing ----
    def docker(self, *args: str, stdin: str | None = None, timeout: float | None = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([*self.prefix, *args], input=stdin.encode() if stdin is not None else None,
                                  capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        except FileNotFoundError:
            raise SandboxError(f"docker command not found: {self.cfg.docker!r}") from None

    def host_path(self, path: Path) -> str:
        """Path as the Docker daemon sees it (C:\\x -> /mnt/c/x when Docker runs inside WSL)."""
        p = str(path.resolve())
        if self.via_wsl and re.match(r"^[A-Za-z]:\\", p):
            w = PureWindowsPath(p)
            return f"/mnt/{w.drive[0].lower()}/" + "/".join(w.parts[1:])
        return p

    def check(self) -> str:
        """'' if usable, otherwise what is wrong."""
        try:
            r = self.docker("version", "--format", "{{.Server.Version}}", timeout=90)
        except (SandboxError, subprocess.TimeoutExpired) as e:
            return str(e) or "docker did not answer"
        if r.returncode:
            return f"Docker is not running ({r.stderr.decode(errors='replace').strip()[:200]})"
        if self.docker("image", "inspect", self.cfg.image).returncode:
            return f"sandbox image {self.cfg.image} is missing; run: lobsta sandbox build"
        return ""

    def build(self) -> int:
        """Build the sandbox image from lobsta/data/Dockerfile (streams output)."""
        context = self.host_path(DATA)
        return subprocess.call([*self.prefix, "build", "-t", self.cfg.image, "-f", f"{context}/Dockerfile", context])

    # ---- containers ----
    @staticmethod
    def name(key: str) -> str:
        return "lobsta-" + re.sub(r"[^a-zA-Z0-9_.-]", "-", key)

    def ensure(self, key: str, workspace: Path) -> str:
        name = self.name(key)
        workspace.mkdir(parents=True, exist_ok=True)
        with self.lock:
            r = self.docker("inspect", "-f", "{{.State.Running}}", name)
            if r.returncode == 0 and r.stdout.strip() == b"true":
                return name
            self.docker("rm", "-f", name)
            c = self.cfg
            args = ["run", "-d", "--name", name, "--label", f"{LABEL}=1", "--init",
                    "--memory", c.memory, "--cpus", str(c.cpus), "--pids-limit", "512",
                    "--security-opt", "no-new-privileges", "-v", f"{self.host_path(workspace)}:/workspace",
                    "-w", "/workspace", *([] if c.network else ["--network", "none"]), c.image, "sleep", "infinity"]
            r = self.docker(*args, timeout=120)
            if r.returncode:
                raise SandboxError(f"cannot start sandbox: {r.stderr.decode(errors='replace').strip()[:300]}")
            return name

    def exec(self, key: str, workspace: Path, argv: list[str], stdin: str | None, turn: Turn | None = None) -> str:
        name = self.ensure(key, workspace)
        self.last_used[key] = time.time()
        t = self.cfg.timeout
        cmd = [*self.prefix, "exec", "-i", name, "timeout", "-k", "5", str(t), *argv]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=NO_WINDOW)
        if turn:
            turn.on_cancel.append(lambda: self.docker("exec", name, "pkill", "-f", "timeout -k 5"))
        try:
            out, _ = proc.communicate(stdin.encode() if stdin is not None else None, timeout=t + 30)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        self.last_used[key] = time.time()
        text = out.decode("utf-8", errors="replace").rstrip()
        code = proc.returncode
        if code == 124:
            text += f"\n[timed out after {t}s]"
        elif code:
            text += f"\n[exit code {code}]"
        return text or "(no output)"

    def remove(self, key: str):
        self.last_used.pop(key, None)
        self.docker("rm", "-f", self.name(key))

    def remove_idle(self):
        cutoff = time.time() - self.cfg.idle_minutes * 60
        for key, used in list(self.last_used.items()):
            if used < cutoff:
                self.remove(key)

    def remove_all(self):
        r = self.docker("ps", "-aq", "--filter", f"label={LABEL}")
        ids = r.stdout.decode().split()
        if ids:
            self.docker("rm", "-f", *ids)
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
        return box.exec(turn.sandbox_key, turn.workspace, ["python", "-"], str(args.get("code", "")), turn)

    def bash(args, turn: Turn):
        return box.exec(turn.sandbox_key, turn.workspace, ["bash", "-lc", str(args.get("command", ""))], None, turn)

    def send_file(args, turn: Turn):
        rel = str(args.get("path", "")).removeprefix("/workspace/").lstrip("/")
        path = (turn.workspace / rel).resolve()
        if not path.is_relative_to(turn.workspace.resolve()) or not path.is_file():
            return f"Error: no file {rel!r} in /workspace"
        if path.stat().st_size > 50 * 1024 * 1024:
            return "Error: file is larger than Telegram's 50 MB limit"
        turn.send_file(path, str(args.get("caption", ""))[:1000])
        return f"Sent {path.name} to the user."

    net = "has internet access" if config.sandbox.network else "has no internet access"
    first = lambda s: str(s).strip().split("\n")[0][:90]
    return [
        Tool("python",
             f"Run a Python 3 script in this conversation's Linux sandbox (cwd /workspace, {net}). numpy, pandas, "
             "matplotlib, sympy, scipy, requests and openpyxl are installed. Print results; each call is a fresh "
             "process, so save anything you need later to files in /workspace. Save charts as PNG and send them "
             "with send_file.",
             {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
             python, lambda a: f"🐍 {first(a.get('code', ''))}"),
        Tool("bash",
             f"Run a shell command in this conversation's Linux sandbox (Debian, cwd /workspace, {net}). "
             "Files the user sends are saved in /workspace.",
             {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
             bash, lambda a: f"💻 {first(a.get('command', ''))}"),
        Tool("send_file",
             "Send a file from /workspace to the user in Telegram (images are shown as photos).",
             {"type": "object", "properties": {
                 "path": {"type": "string", "description": "Path relative to /workspace"},
                 "caption": {"type": "string"}}, "required": ["path"]},
             send_file, lambda a: f"📎 {a.get('path', '')}"),
    ]
