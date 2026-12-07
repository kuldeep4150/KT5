@echo off
cd /d "%~dp0"
py -3 "scripts\local_db.py" admin
echo.
pause
