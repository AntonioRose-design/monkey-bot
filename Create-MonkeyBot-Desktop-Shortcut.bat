@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\create_desktop_shortcut.ps1"
if errorlevel 1 (
    echo.
    echo Could not create the MonkeyBot Desktop shortcut.
    pause
    exit /b 1
)
exit /b 0
