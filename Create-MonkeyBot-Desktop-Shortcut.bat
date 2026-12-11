@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run MonkeyBot-Desktop.bat once to install desktop dependencies.
    exit /b 1
)
".venv\Scripts\python.exe" -c "from app.desktop_icon import ensure_desktop_icons; ensure_desktop_icons(__import__('pathlib').Path.cwd())"
if errorlevel 1 (
    echo Could not generate the custom MonkeyBot Desktop icon.
    exit /b 1
)
if not exist "%~dp0assets\monkeybot.ico" (
    echo Missing custom MonkeyBot icon: "%~dp0assets\monkeybot.ico"
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_desktop_shortcut.ps1" -IconPath "%~dp0assets\monkeybot.ico"
if errorlevel 1 (
    echo.
    echo Could not create the MonkeyBot Desktop shortcut.
    pause
    exit /b 1
)
exit /b 0
