@echo off
setlocal enableextensions
cd /d "%~dp0"
title mining-bot

REM Find Python (launcher, PATH, or the per-user install dir).
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do set "PY=%%D\python.exe"
)
if not defined PY (
    echo Python not found. Run setup.bat first.
    pause
    exit /b 1
)

"%PY%" mining_bot.py
pause
