@echo off
setlocal EnableExtensions
title MonkeyBot Desktop Setup

set "BOT_DIR=%~dp0"
cd /d "%BOT_DIR%"

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [MonkeyBot Desktop] Preparing Python 3.11 environment...
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3.11 -m venv ".venv"
        if errorlevel 1 goto :PythonFailed
    ) else (
        where python >nul 2>&1
        if errorlevel 1 goto :PythonMissing
        python -m venv ".venv"
        if errorlevel 1 goto :PythonFailed
    )
)

if not exist ".venv\Scripts\python.exe" goto :PythonFailed

echo.
echo [MonkeyBot Desktop] Checking desktop dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r "requirements-desktop.txt"
if errorlevel 1 goto :DependencyFailed

if not exist ".venv\Scripts\pythonw.exe" goto :PythonWindowMissing

echo.
echo [MonkeyBot Desktop] Opening the local desktop control deck...
start "" ".venv\Scripts\pythonw.exe" "app\desktop_launcher.py"
exit /b 0

:PythonMissing
echo.
echo ERROR: Python 3.11+ was not found. Install Python 3.11 or newer, then run this file again.
pause
exit /b 1

:PythonFailed
echo.
echo ERROR: Could not create the .venv Python environment.
pause
exit /b 1

:DependencyFailed
echo.
echo ERROR: Desktop dependencies could not be installed.
pause
exit /b 1

:PythonWindowMissing
echo.
echo ERROR: pythonw.exe is missing from the virtual environment.
pause
exit /b 1
