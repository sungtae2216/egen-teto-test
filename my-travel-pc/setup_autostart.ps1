# MY TRAVEL AI PC Server - register auto start on Windows
# Usage (PowerShell, no admin rights needed):
#   powershell -ExecutionPolicy Bypass -File setup_autostart.ps1
#   powershell -ExecutionPolicy Bypass -File setup_autostart.ps1 -KeepAwake
#   powershell -ExecutionPolicy Bypass -File setup_autostart.ps1 -NoKeepAwake
#
# What it does
#   - Registers a task that runs run_server.bat in a hidden window at logon
#   - Restarts the server every 1 minute if it stops (up to 999 times)
#   - No execution time limit, keeps running on battery
# Windows security features (firewall / Defender) are not touched.

param(
  [string]$TaskName = "MY TRAVEL AI PC Server",
  [switch]$KeepAwake,
  [switch]$NoKeepAwake
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

if (-not (Test-Path ".venv\Scripts\python.exe")) {
  Write-Host "[ERROR] .venv not found. Run install.bat first." -ForegroundColor Red
  exit 1
}

Write-Host "Task name : $TaskName"
Write-Host "Runner    : $here\run_server.bat"

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$here\run_server.bat`"" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "[OK] Auto start registered: $TaskName" -ForegroundColor Green

if ($KeepAwake -and -not $NoKeepAwake) {
  try {
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    Write-Host "[OK] Sleep/hibernate while plugged in: disabled"
  } catch {
    Write-Host "[NOTICE] Could not change power settings. You can do it in Windows settings."
  }
}

Write-Host ""
Write-Host "Next steps"
Write-Host "  1) Start now : start.bat  (or reboot and it starts by itself)"
Write-Host "  2) Remove    : powershell -ExecutionPolicy Bypass -File remove_autostart.ps1"
