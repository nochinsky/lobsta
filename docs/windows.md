# Windows (WSL2)

lobsta runs on Linux. On Windows, run it in WSL2 and keep your model server on Windows, where it
uses the GPU:

```
Windows: model server (127.0.0.1:8080)  ◄──  WSL2: lobsta and Podman
```

## 1. Install WSL

In PowerShell: `wsl --install -d Ubuntu`, then open Ubuntu. Ubuntu comes with Python; the
installer in the [README](../README.md#install) adds pipx and Podman. (Docker Engine or Docker
Desktop work too; lobsta uses Podman when both are installed.)

## 2. Let WSL reach the model server

Start your model server on Windows as usual ([Models and servers](models.md#1-start-a-server)).

By default, `127.0.0.1` inside WSL is not Windows' `127.0.0.1`. The simplest fix is mirrored
networking. Create or edit `%UserProfile%\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored
```

Then run `wsl --shutdown` in PowerShell and open Ubuntu again. Check it from Ubuntu:
`curl http://127.0.0.1:8080/v1/models` should list your models (use your server's port).

Without mirrored networking, start the server on all addresses (llama.cpp: `--host 0.0.0.0`) and
use the address shown by `ip route show default` in Ubuntu. `lobsta setup` finds servers there
too, and `lobsta doctor` tells you which case applies.

## 3. Install and run lobsta

In Ubuntu, follow the [README](../README.md#install). Keep `~/.lobsta` in Ubuntu, not on the
Windows drive. Windows files are under `/mnt/c/…` if you need them, for example
`api_key_file = "/mnt/c/Users/you/key.txt"`.

## Keep it running

- lobsta runs while its Ubuntu window is open, and the open window also keeps WSL running.
  Minimize it; don't close it.
- Set Windows not to sleep while plugged in (Settings → System → Power). A sleeping PC can't
  answer.
- After Windows restarts (updates do this), open Ubuntu and run `lobsta` again.
