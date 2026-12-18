@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHON_EXE="
set "PYTHONW_EXE="
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not defined PYTHON_EXE if exist "venv\Scripts\python.exe" set "PYTHON_EXE=%~dp0venv\Scripts\python.exe"
if not defined PYTHON_EXE (
    echo Run MonkeyBot-Desktop.bat once to install desktop dependencies.
    exit /b 1
)

if exist ".venv\Scripts\pythonw.exe" set "PYTHONW_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not defined PYTHONW_EXE if exist "venv\Scripts\pythonw.exe" set "PYTHONW_EXE=%~dp0venv\Scripts\pythonw.exe"
if not defined PYTHONW_EXE (
    echo No virtual-environment pythonw.exe was found.
    echo Run MonkeyBot-Desktop.bat once to prepare the desktop runtime.
    exit /b 1
)

"%PYTHON_EXE%" -c "from app.desktop_icon import ensure_desktop_icons; ensure_desktop_icons(__import__('pathlib').Path.cwd())"
if errorlevel 1 (
    echo Could not generate the custom MonkeyBot Desktop icon.
    exit /b 1
)
if not exist "%~dp0assets\icons\monkeybot_desktop.ico" (
    echo Missing custom MonkeyBot icon: "%~dp0assets\icons\monkeybot_desktop.ico"
    exit /b 1
)

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0scripts\create_desktop_shortcut.ps1" -IconPath "%~dp0assets\icons\monkeybot_desktop.ico" -PythonwPath "%PYTHONW_EXE%"
if errorlevel 1 (
    echo.
    echo Could not create the MonkeyBot Desktop shortcut.
    pause
    exit /b 1
)
exit /b 0
