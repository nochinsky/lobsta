# Keeps WSL running while you are logged in to Windows, so the lobsta systemd service inside it
# stays up. WSL otherwise stops a distro ~20 s after the last Windows program detaches, even with
# systemd services running. Registers a per-user logon task (no admin) that runs a hidden
# `wsl.exe ... sleep infinity` through a headless console host, and starts it now.
#   powershell -ExecutionPolicy Bypass -File Install-WslKeepAlive.ps1 [-Distro Ubuntu] [-Remove]
param([string]$Distro = 'Ubuntu', [switch]$Remove)
$ErrorActionPreference = 'Stop'
$name = 'lobsta-wsl'
if ($Remove) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed $name."
    exit 0
}
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument "--headless wsl.exe -d $Distro --exec sleep infinity"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Description 'Keeps WSL (and the lobsta service inside it) running while logged in.' `
    -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $name
Write-Host "Registered and started ${name}: WSL ($Distro) now stays running while you are logged in."
