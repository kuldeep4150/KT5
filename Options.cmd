@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\add_options.py"
echo.
pause
