"""python and send_file, run in a container per conversation: Podman (rootless, no daemon) if
it is installed, otherwise Docker; `docker` in the config picks one explicitly.

The container sees only the conversation's workspace folder (mounted at /workspace); files
persist there, the container itself is disposable: it is removed after `idle_minutes` and
recreated on the next call. Each python call is a fresh process (state lives in files).
Shell commands, when really needed, run from Python via subprocess.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

from lobsta.config import DATA, Sandbox as SandboxConfig
from lobsta.tools import Tool, Turn

LABEL = "lobsta.sandbox"
DEFAULT_IMAGE = "lobsta-sandbox:1"
# Built from lobsta/data/Dockerfile by .github/workflows/release.yml; bump both tags together.
PUBLISHED_IMAGE = "ghcr.io/nochinsky/lobsta-sandbox:1"


class SandboxError(Exception):
    pass


def runtime_command(configured: str = "") -> str:
    """How to run containers: as configured, else Podman when installed (rootless: the sandbox
    can't reach root through a daemon), else Docker."""
    return configured or ("podman" if shutil.which("podman") else "docker")


class Sandbox:
    def __init__(self, cfg: SandboxConfig):
        self.cfg = cfg
        self.prefix = shlex.split(runtime_command(cfg.docker))
        self.runtime = "Podman" if "podman" in self.prefix[-1] else "Docker"
        self.last_used: dict[str, float] = {}
        self.lock = threading.Lock()
        self._user: list[str] | None = None

    def docker(self, *args: str, timeout: float | None = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([*self.prefix, *args], capture_output=True, timeout=timeout)
        except FileNotFoundError:
            if not self.cfg.docker:
                raise SandboxError("neither Podman nor Docker is installed (Ubuntu: sudo apt install podman)") from None
            raise SandboxError(f"command not found: {self.cfg.docker!r} (sandbox.docker in config.toml)") from None

    def check(self) -> str:
        """'' if usable, otherwise what is wrong."""
        try:
            r = self.docker("version", "--format", "{{.Server.Version}}", timeout=60)
        except (SandboxError, subprocess.TimeoutExpired) as e:
            return str(e) or f"{self.runtime} did not answer"
        if r.returncode:
            err = r.stderr.decode(errors="replace").strip()
            if "permission denied" in err.lower():
                return ("your user may not use Docker: sudo usermod -aG docker $USER, then log out and in "
                        "(WSL: wsl --shutdown)")
            if "cannot connect" in err.lower() or "is the docker daemon running" in err.lower():
                return "the Docker daemon is not running: sudo systemctl start docker"
            return f"{self.runtime} is not usable: {err[:200]}"
        if not self.image_present():
            return f"sandbox image {self.cfg.image} is missing; run: lobsta sandbox build"
        return ""

    def image_present(self) -> bool:
        return self.docker("image", "inspect", self.cfg.image).returncode == 0

    def install_image(self) -> int:
        """Get the sandbox image: pull the published one if it matches, otherwise build locally
        from lobsta/data/Dockerfile (streams output). Returns an exit code."""
        if self.cfg.image == DEFAULT_IMAGE:
            if subprocess.call([*self.prefix, "pull", PUBLISHED_IMAGE], stderr=subprocess.DEVNULL) == 0:
                return self.docker("tag", PUBLISHED_IMAGE, self.cfg.image).returncode
        return subprocess.call([*self.prefix, "build", "-t", self.cfg.image, str(DATA)])

    def user_args(self) -> list[str]:
        """Run code as you, not root, so files it writes in the workspace stay yours. Rootless
        Docker already maps the container's root to you; Podman needs keep-id for the same."""
        if self._user is None:
            if self.runtime == "Podman":
                self._user = ["--userns=keep-id"]
            elif "rootless" in self.docker("info", "--format", "{{json .SecurityOptions}}").stdout.decode():
                self._user = []
            else:
                self._user = ["--user", f"{os.getuid()}:{os.getgid()}"]
        return self._user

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
            r = self.docker(
                "run", "-d", "--name", name, "--label", f"{LABEL}=1", "--init", *self.user_args(),
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", "HOME=/tmp",
                "--memory", c.memory, "--cpus", str(c.cpus), "--pids-limit", "512",
                "-v", f"{workspace.resolve()}:/workspace", "-w", "/workspace",
                c.image, "sleep", "infinity", timeout=120)
            if r.returncode:
                raise SandboxError(f"cannot start sandbox: {r.stderr.decode(errors='replace').strip()[:300]}")
            return name

    def run_python(self, key: str, workspace: Path, code: str, turn: Turn | None = None) -> str:
        name = self.ensure(key, workspace)
        self.last_used[key] = time.time()
        t = self.cfg.timeout
        proc = subprocess.Popen([*self.prefix, "exec", "-i", name, "timeout", "-k", "5", str(t), "python", "-"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if turn:
            turn.on_cancel.append(lambda: self.docker("exec", name, "pkill", "-f", "timeout -k 5"))
        try:
            out, _ = proc.communicate(code.encode(), timeout=t + 30)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        self.last_used[key] = time.time()
        text = out.decode("utf-8", errors="replace").rstrip()
        if proc.returncode == 124:
            text += f"\n[timed out after {t}s]"
        elif proc.returncode:
            text += f"\n[exit code {proc.returncode}]"
        return text or "(no output — print() what you want to see)"

    def remove(self, key: str):
        self.last_used.pop(key, None)
        self.docker("rm", "-f", self.name(key))

    def remove_idle(self):
        cutoff = time.time() - self.cfg.idle_minutes * 60
        for key, used in list(self.last_used.items()):
            if used < cutoff:
                self.remove(key)

    def remove_all(self):
        ids = self.docker("ps", "-aq", "--filter", f"label={LABEL}").stdout.decode().split()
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

    first = lambda s: str(s).strip().split("\n")[0][:90]
    return [
        Tool("python",
             "Run Python 3 code and get its printed output. Use it for arithmetic, data analysis, files and charts. "
             "Runs in a Linux sandbox, working directory /workspace (files the user sent are there; files you write "
             "persist). It has internet access; numpy, pandas, matplotlib, scipy, sympy, requests and openpyxl are "
             "installed (pip install more via subprocess). Each call "
             "is a fresh process: print() results and save anything needed later to files.",
             {"type": "object", "properties": {"code": {"type": "string", "description": "Python 3 source"}},
              "required": ["code"]},
             python, lambda a: f"🐍 {first(a.get('code', ''))}"),
        Tool("send_file",
             "Send a file from /workspace to the user (images appear as photos). Use it for charts and files you made.",
             {"type": "object", "properties": {
                 "path": {"type": "string", "description": "Path inside /workspace, e.g. chart.png"},
                 "caption": {"type": "string"}}, "required": ["path"]},
             send_file, lambda a: f"📎 {a.get('path', '')}"),
    ]
