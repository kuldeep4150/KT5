@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\kite_key.py"
echo.
pause
