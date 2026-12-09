@echo off
setlocal EnableExtensions
title MY TRAVEL AI PC Server - Install
cd /d "%~dp0"

echo ============================================================
echo   MY TRAVEL AI V3.4.1 - Personal PC Server Setup
echo   Free software only. (Python / FastAPI / SQLite)
echo ============================================================
echo.

rem ---------- 1. Python ----------
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY ( where python >nul 2>&1 && set "PY=python" )
if not defined PY (
  echo [ERROR] Python 3.11 or newer is required.
  echo         Download: https://www.python.org/downloads/windows/
  echo         Check "Add python.exe to PATH" during installation.
  pause
  exit /b 1
)
for /f "tokens=2" %%v in ('%PY% --version 2^>^&1') do set "PYVER=%%v"
echo [1/6] Python %PYVER% found

rem ---------- 2. venv ----------
if not exist ".venv\Scripts\python.exe" (
  echo [2/6] Creating virtual environment (.venv)...
  %PY% -m venv .venv
  if errorlevel 1 ( echo [ERROR] Could not create .venv & pause & exit /b 1 )
) else (
  echo [2/6] Using the existing virtual environment.
)

rem ---------- 3. packages ----------
echo [3/6] Installing required packages (internet needed, 1-3 min)...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo [ERROR] Package installation failed. Check your network or proxy.
  pause
  exit /b 1
)

rem ---------- 4. .env ----------
if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo [4/6] Created .env (settings file).
) else (
  echo [4/6] Keeping the existing .env.
)

rem ---------- 5. database ----------
echo [5/6] Preparing the database...
".venv\Scripts\python.exe" server.py --init-db
if errorlevel 1 ( echo [ERROR] DB init failed & pause & exit /b 1 )

rem ---------- 6. Playwright (optional) ----------
echo [6/6] Playwright browser automation is optional.
echo       (Used only for dynamic pages on allowed sites. About 130 MB)
set /p PW="      Install it now? (y/N): "
if /i "%PW%"=="y" (
  ".venv\Scripts\python.exe" -m pip install -r requirements-optional.txt
  ".venv\Scripts\python.exe" -m playwright install chromium
  if errorlevel 1 echo [NOTICE] Playwright install failed. You can run install.bat again later.
) else (
  echo      Skipped. You can run install.bat again later.
)

echo.
echo ============================================================
echo   Setup complete
echo ============================================================
echo   1) Start server : start.bat
echo   2) Status       : status.bat
echo   3) Stop         : stop.bat
echo   4) Update       : update.bat
echo   5) Auto start on boot (recommended):
echo        In PowerShell (not admin):
echo        powershell -ExecutionPolicy Bypass -File setup_autostart.ps1
echo   6) To use your iPhone from outside your home, see the README (Tailscale).
echo.
pause
