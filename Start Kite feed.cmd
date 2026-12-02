@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "backend\scripts\kite_feed.py"
echo.
pause
