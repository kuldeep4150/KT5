@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\render_database_url.py"
echo.
pause
