@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" ( echo Run install.bat first. & pause & exit /b 1 )
".venv\Scripts\python.exe" server.py --stop
timeout /t 2 /nobreak >nul
call status.bat
pause
