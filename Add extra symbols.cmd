@echo off
cd /d "%~dp0"
py -3 "scripts\local_db.py" symbols
echo.
pause
