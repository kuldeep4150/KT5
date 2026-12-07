@echo off
cd /d "%~dp0"
py -3 "scripts\host_web.py" status
echo.
pause
