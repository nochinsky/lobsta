# Windows: lobsta in WSL2

lobsta runs on Linux. On Windows, run it in WSL2 and keep your model server wherever it is — for
example llama.cpp or LM Studio on Windows, using the GPU.

```
Windows: model server (e.g. 127.0.0.1:8080)  ◄──  WSL2 terminal: lobsta + Docker
```

## 1. WSL, Python and Docker

- WSL2 with a recent Ubuntu: `wsl --install -d Ubuntu`. Python 3.11+ comes with it.
- For the Python sandbox: Docker Engine inside WSL ([install](https://docs.docker.com/engine/install/ubuntu/)),
  then `sudo usermod -aG docker $USER` and `wsl --shutdown` once. Docker Desktop also works.
- `pipx`: `sudo apt install pipx && pipx ensurepath`.

## 2. Reaching a model server on Windows

By default WSL has its own network, so `127.0.0.1` inside WSL is not Windows. Easiest fix —
mirrored networking, which lets WSL use Windows' `127.0.0.1` (the server can stay
localhost-only). In `%UserProfile%\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored
```

then run `wsl --shutdown` in Windows and open WSL again. Check from WSL:
`curl http://127.0.0.1:8080/v1/models`. WSL traffic then also uses Windows' VPN, if any.

Alternative without mirrored mode: make the server listen on all addresses (e.g. llama.cpp
`--host 0.0.0.0`) and use the Windows host's address from `ip route show default` — `lobsta
setup` finds servers there too. `lobsta doctor` explains which case you're in.

## 3. Install and run

Inside WSL, follow the README: `pipx install …`, `lobsta setup`, `lobsta`. Files on Windows are
reachable under `/mnt/c/…` (for example an API key file: `api_key_file = "/mnt/c/Users/you/key.txt"`;
Windows line endings are fine). Keep `~/.lobsta` on the Linux side.

lobsta runs as long as its terminal is open; an open WSL terminal also keeps WSL itself running.
To close the window and keep it going, use `tmux`.
