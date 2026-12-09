# MY TRAVEL AI PC Server - remove auto start
# Usage: powershell -ExecutionPolicy Bypass -File remove_autostart.ps1
param([string]$TaskName = "MY TRAVEL AI PC Server")
$ErrorActionPreference = "Continue"
try {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
  Write-Host "[OK] Removed the auto start task: $TaskName" -ForegroundColor Green
} catch {
  Write-Host "[NOTICE] Task not found: $TaskName"
}
Write-Host "To stop the server run stop.bat. (Power settings are not reverted automatically.)"
