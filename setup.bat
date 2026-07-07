@echo off
setlocal enableextensions
cd /d "%~dp0"
title mining-bot setup

echo ============================================
echo   mining-bot setup
echo ============================================
echo This installs everything needed, then calibrates for your screen.
echo.

REM --- 1. Find Python ---------------------------------------------------
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if defined PY goto haspy

REM --- 2. Not found: install it ----------------------------------------
echo Python is not installed. Installing it now ^(this can take a few minutes^)...
echo.
where winget >nul 2>nul
if %errorlevel%==0 (
    echo Installing Python via winget...
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-source-agreements --accept-package-agreements
) else (
    echo winget not available - downloading the official Python installer...
    powershell -NoProfile -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe' -OutFile \"$env:TEMP\python-setup.exe\""
    echo Running the installer silently...
    "%TEMP%\python-setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1
)

REM --- 3. Re-detect (PATH often isn't refreshed in this window) --------
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do set "PY=%%D\python.exe"
)
if not defined PY (
    echo.
    echo Python is installed, but this window needs to reopen to see it.
    echo Please CLOSE this window and double-click setup.bat again.
    echo.
    pause
    exit /b 0
)

:haspy
echo Using Python: %PY%
echo.
REM Fast path: everything already installed? Skip pip entirely (instant re-runs).
"%PY%" -c "import mss, numpy, cv2, pydirectinput" >nul 2>nul
if not errorlevel 1 (
    echo Packages already installed - skipping install.
    goto launch
)
echo Installing required packages...
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Package install failed. Check your internet connection and try again.
    pause
    exit /b 1
)

:launch
echo.
echo ============================================
echo   Opening the control panel
echo ============================================
echo In the window: get the minigame RING on screen, click AUTO-SETUP, then START.
echo Have FiveM running in FULLSCREEN-BORDERLESS.
echo.
"%PY%" mining_bot.py --gui
echo.
echo You can reopen the control panel any time by double-clicking MiningBot.bat
pause
