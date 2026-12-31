@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title Subtitle Tool Setup
echo Subtitle Tool setup started.
echo Log file: %~dp0install.log
echo [%date% %time%] started>install.log

set "PYTHONUTF8=1"
where py >nul 2>&1
if not errorlevel 1 goto python_ready
echo Downloading and installing Python. Please wait...
winget install --id Python.Python.3.11 -e --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto failed
:python_ready
set "PY=py -3"
py -3.12 -V >nul 2>&1
if not errorlevel 1 set "PY=py -3.12"
if exist settings.cmd goto settings_ready
echo A folder picker will open. Select a location for models and cache.
set "DATA_DIR="
for /f "delims=" %%A in ('%PY% choose_folder.py') do set "DATA_DIR=%%A"
if not defined DATA_DIR set "DATA_DIR=%~dp0data"
if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"
>settings.cmd echo set "HF_HOME=%DATA_DIR%\huggingface"
>>settings.cmd echo set "PIP_CACHE_DIR=%DATA_DIR%\pip-cache"
:settings_ready
call settings.cmd

where ffmpeg >nul 2>&1
if errorlevel 1 goto install_ffmpeg
where ffprobe >nul 2>&1
if not errorlevel 1 goto ffmpeg_ready
:install_ffmpeg
echo Downloading and installing FFmpeg. Please wait...
winget install --id Gyan.FFmpeg.Shared -e --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto failed
:ffmpeg_ready

if exist work\.venv\Scripts\python.exe goto env_ready
%PY% -m venv work\.venv
if errorlevel 1 goto failed
:env_ready
echo Checking and updating components. Please keep this window open...
work\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
work\.venv\Scripts\python.exe -c "import av, faster_whisper, sentencepiece, deep_translator; from multipart import PushMultipartParser"
if errorlevel 1 goto failed

echo Setup complete. Model cache: "%HF_HOME%"
echo Double-click START.cmd to open the web tool.
echo [%date% %time%] finished>>install.log
pause
exit /b 0
:failed
echo Setup failed. Check Python, WinGet and your network, then run DEPLOY.cmd again.
echo [%date% %time%] failed>>install.log
pause
exit /b 1
