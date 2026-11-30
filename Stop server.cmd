@echo off
cd /d "%~dp0"
py -3 "scripts\server_setup.py" stop
echo.
pause
