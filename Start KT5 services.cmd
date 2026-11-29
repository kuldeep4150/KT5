@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\run_local_services.py"
echo.
pause
