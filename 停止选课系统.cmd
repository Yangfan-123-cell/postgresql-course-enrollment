@echo off
setlocal
cd /d "%~dp0" || exit /b 1
"backend\.venv\Scripts\python.exe" -X utf8 "scripts\launch.py" stop
