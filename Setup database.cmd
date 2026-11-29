@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\setup_database.py"
echo.
pause
