@echo off
rem Auto restart runner. Windows Task Scheduler calls this file (setup_autostart.ps1).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Run install.bat first.
  exit /b 1
)
if exist stop.flag del /q stop.flag >nul 2>&1
:loop
".venv\Scripts\python.exe" server.py
set "CODE=%ERRORLEVEL%"
if exist stop.flag (
  del /q stop.flag >nul 2>&1
  echo Server stopped by request. Run start.bat to start it again.
  exit /b 0
)
if "%CODE%"=="42" (
  echo Restart requested after update. Restarting in 3 seconds...
  timeout /t 3 /nobreak >nul
  goto loop
)
echo Server exited unexpectedly ^(code %CODE%^). Restarting in 5 seconds...
timeout /t 5 /nobreak >nul
goto loop
