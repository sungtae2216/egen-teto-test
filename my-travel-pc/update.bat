@echo off
title MY TRAVEL AI - Update
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Run install.bat first.
  pause
  exit /b 1
)

echo ============================================================
echo   MY TRAVEL AI PC Server - Update
echo ============================================================
echo.
echo [1/2] Checking GitHub for a newer version...
echo       (data, backups, logs and .env are never touched.)
".venv\Scripts\python.exe" update.py --apply --quiet
echo.
echo [2/2] Starting the server...
call start.bat
