@echo off
setlocal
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
