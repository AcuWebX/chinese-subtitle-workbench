@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Subtitle Service - Keep This Window Open
if exist settings.cmd call settings.cmd
if not exist "work\.venv\Scripts\python.exe" goto setup
"work\.venv\Scripts\python.exe" -X utf8 open_browser.py
if errorlevel 1 goto setup
exit /b 0
:setup
echo Please run DEPLOY.cmd to install or update components.
pause
exit /b 1
