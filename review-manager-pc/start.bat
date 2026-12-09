@echo off
title Review Hunter PRO PC Server
pushd "%~dp0"
set RH_SERVER_WRAPPER=1

echo ============================================
echo   Review Hunter PRO PC Server
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python is not installed or not in PATH.
  echo         Please install Python from https://www.python.org/downloads/
  echo         Check "Add Python to PATH" during installation.
  echo.
  pause
  exit /b 1
)

echo [1/2] Checking for updates...
echo       (If GitHub is unreachable, the local version starts right away.)
python update.py --startup --quiet
echo.
echo [2/2] Starting server. Keep this window open!
echo       PC URL    : http://127.0.0.1:8787/app/
echo       Phone URL : http://PC-IP:8787/app/  (the phone: line below)
echo.

:loop
python server.py --port 8787
set "CODE=%ERRORLEVEL%"
if "%CODE%"=="42" (
  echo.
  echo Update applied. Restarting server in 2 seconds...
  timeout /t 2 /nobreak >nul
  goto loop
)
echo.
echo Server stopped.
pause
