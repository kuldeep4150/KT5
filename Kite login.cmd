@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "backend\scripts\kite_login.py"
echo.
pause
