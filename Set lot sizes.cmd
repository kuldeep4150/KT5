@echo off
cd /d "%~dp0"
"backend\.venv\Scripts\python.exe" "scripts\set_lot_sizes.py"
echo.
pause
