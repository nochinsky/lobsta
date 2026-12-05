# Windows (WSL2)

lobsta runs on Linux. On Windows, run it in WSL2 and keep your model server on Windows, where it
uses the GPU:

```
Windows: model server (127.0.0.1:8080)  ◄──  WSL2: lobsta and Docker
```

## 1. Install WSL, Python and Docker

1. In PowerShell: `wsl --install -d Ubuntu`. Ubuntu comes with Python.
2. In Ubuntu, install [Docker Engine](https://docs.docker.com/engine/install/ubuntu/), then
   `sudo usermod -aG docker $USER`. Docker Desktop also works.
3. Install pipx: `sudo apt install pipx && pipx ensurepath`.
4. In PowerShell: `wsl --shutdown`, then open Ubuntu again.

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
