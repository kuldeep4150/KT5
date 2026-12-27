@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\zero_commission.py"
echo.
pause
