@echo off
setlocal
cd /d "%~dp0"
if exist settings.cmd call settings.cmd
if not exist "work\.venv\Scripts\pythonw.exe" exit /b 1
start "" "%~dp0work\.venv\Scripts\pythonw.exe" -X utf8 "%~dp0subtitle_web.py"
