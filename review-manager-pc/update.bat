@echo off
title Review Hunter PRO - Update
pushd "%~dp0"

echo ============================================
echo   Review Hunter PRO PC Server - Update
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python is not installed or not in PATH.
  echo         Please install Python from https://www.python.org/downloads/
  pause
  exit /b 1
)

echo [1/2] Checking GitHub for a newer version...
python update.py --apply --quiet
echo.
echo [2/2] Starting the server (the updated version)...
echo       Keep this window open. Press Ctrl+C to stop.
echo.
python server.py --port 8787
echo.
echo Server stopped.
pause
