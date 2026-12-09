@echo off
title MY TRAVEL AI PC Server
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] First run: installing required packages...
  call install.bat
)
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo [ERROR] Setup did not finish. Run install.bat and check the messages.
  pause
  exit /b 1
)

echo [2/3] Checking for updates...
echo       (If GitHub is unreachable, the local version starts right away.)
".venv\Scripts\python.exe" update.py --startup --quiet

echo [3/3] Starting the server in a background window...
start "" /min cmd /c "run_server.bat"
timeout /t 4 /nobreak >nul
call status.bat
echo.
echo The server window is minimized in the taskbar. Run stop.bat to stop it.
pause
