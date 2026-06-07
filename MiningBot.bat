@echo off
REM Opens the Mining Bot control panel (GUI). Run setup.bat once first.
setlocal enableextensions
cd /d "%~dp0"

set "PY="
where pyw >nul 2>nul && set "PY=pyw"
if not defined PY ( where pythonw >nul 2>nul && set "PY=pythonw" )
if not defined PY ( where py >nul 2>nul && set "PY=py" )
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do set "PY=%%D\pythonw.exe"
)
if not defined PY (
    echo Python not found. Run setup.bat first.
    pause
    exit /b 1
)

start "" "%PY%" mining_bot.py --gui
