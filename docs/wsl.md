# Windows: lobsta in WSL2

lobsta runs on Linux. On Windows, run it inside WSL2 and keep your model server wherever it is —
for example llama.cpp or LM Studio on Windows using the GPU.

```
Windows: model server on 127.0.0.1:8080  ◄──  WSL2 (mirrored networking): lobsta + Docker
```

## 1. WSL with systemd and Docker

- WSL2 with a recent Ubuntu. systemd on: `/etc/wsl.conf` contains
  ```ini
  [boot]
  systemd=true
  ```
- Docker Engine inside WSL (`docker version` works without sudo — add yourself to the `docker`
  group). Docker Desktop also works.

## 2. Mirrored networking

So WSL can reach a server that listens on Windows' `127.0.0.1` (the server can stay
localhost-only), add to `%UserProfile%\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored
```

then `wsl --shutdown` from Windows. Check from WSL: `curl http://127.0.0.1:8080/v1/models`.
Mirrored mode also means WSL traffic uses the same network and VPN as Windows.

## 3. Install

Inside WSL, follow the README quick start. Secret files on Windows can be referenced through
`/mnt/c/...` (for example `api_key_file = "/mnt/c/Users/you/…/key.txt"`); Windows line
endings are fine. Keep `~/.lobsta` on the Linux side (fast, proper permissions).

## 4. Keep WSL running

WSL starts only when something uses it, and stops a distro about 20 seconds after the last
Windows program detaches — **even with systemd services running** (measured). So lobsta needs
something on the Windows side that keeps WSL attached. From the repository, in PowerShell (no
admin):

```powershell
powershell -ExecutionPolicy Bypass -File contrib\windows\Install-WslKeepAlive.ps1
```

It registers a logon task, `lobsta-wsl`, that runs a hidden `wsl.exe -d Ubuntu --exec sleep
infinity` (through `conhost --headless`, so no window), and starts it now. systemd then starts
the lobsta service whenever WSL boots. Remove it with `-Remove`.
