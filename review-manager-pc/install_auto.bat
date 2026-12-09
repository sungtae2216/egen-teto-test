@echo off
title Review Hunter PRO - Auto Login Setup
pushd "%~dp0"

echo ============================================
echo   Review Hunter PRO - Auto Login Setup
echo ============================================
echo.
echo This installs Playwright + Chromium for:
echo   - PC login session saving (one-time login per site)
echo   - Application form auto-fill
echo.
echo Needs internet once. Takes about 2-3 minutes.
echo Collection, sync and draft generation work fine without this.
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python is not installed or not in PATH.
  echo         Install Python from https://www.python.org/downloads/
  echo         Check "Add Python to PATH" during installation.
  echo.
  pause
  exit /b 1
)

echo [1/2] Installing playwright package...
python -m pip install --upgrade pip
python -m pip install playwright
if errorlevel 1 (
  echo [ERROR] pip install failed. Check your internet connection.
  pause
  exit /b 1
)

echo.
echo [2/2] Installing Chromium browser (about 100 MB)...
python -m playwright install chromium
if errorlevel 1 (
  echo [ERROR] Chromium install failed. Run this file again.
  pause
  exit /b 1
)

echo.
echo ============================================
echo   DONE. Close this window, then run start.bat
echo ============================================
pause
