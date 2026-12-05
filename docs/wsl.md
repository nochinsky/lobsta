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

WSL starts only when something uses it, and may stop when no Windows program is attached. To
have lobsta available whenever you are logged in to Windows, register a logon task that keeps a
hidden WSL process alive (PowerShell, no admin needed):

```powershell
$a = New-ScheduledTaskAction -Execute 'wsl.exe' -Argument '-d Ubuntu --exec sleep infinity'
$t = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden
Register-ScheduledTask -TaskName 'lobsta-wsl' -Action $a -Trigger $t -Settings $s -Force
```

systemd then starts the lobsta service. Remove with
`Unregister-ScheduledTask lobsta-wsl -Confirm:$false`.
