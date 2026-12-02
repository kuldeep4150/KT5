@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\add_nifty100.py"
echo.
pause
