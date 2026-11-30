@echo off
cd /d "%~dp0"
py -3 "scripts\server_setup.py" status
echo.
pause
