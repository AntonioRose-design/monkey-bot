@echo off
setlocal EnableExtensions
title Monkey Bot - Swarm Command Launcher

set "REPO_URL=https://github.com/AntonioRose-design/monkey-bot.git"
set "BOT_DIR=%USERPROFILE%\monkey-bot"
set "START_SCRIPT=%BOT_DIR%\scripts\start_monkey_tunnel.ps1"

echo.
echo  MONKEY BOT ^| SWARM COMMAND DESKTOP LAUNCHER
echo  --------------------------------------------
echo.

where git >nul 2>&1
if errorlevel 1 (
    echo Git for Windows was not found. Attempting installation with Windows Package Manager...
    where winget >nul 2>&1
    if errorlevel 1 goto :GitMissing
    winget install --id Git.Git -e --accept-package-agreements --accept-source-agreements
    if errorlevel 1 goto :GitMissing
    if exist "%ProgramFiles%\Git\cmd\git.exe" set "PATH=%ProgramFiles%\Git\cmd;%PATH%"
    if exist "%LOCALAPPDATA%\Programs\Git\cmd\git.exe" set "PATH=%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
)

where git >nul 2>&1
if errorlevel 1 goto :GitMissing

if exist "%BOT_DIR%\.git" (
    echo Updating existing Monkey Bot checkout...
    git -C "%BOT_DIR%" pull --ff-only origin main
    if errorlevel 1 goto :GitUpdateFailed
) else (
    if exist "%BOT_DIR%" (
        echo ERROR: "%BOT_DIR%" already exists but is not a Git repository.
        echo Move or rename that folder to preserve its contents, then rerun this launcher.
        goto :Failed
    )
    echo Cloning Monkey Bot into "%BOT_DIR%"...
    git clone "%REPO_URL%" "%BOT_DIR%"
    if errorlevel 1 goto :GitCloneFailed
)

if not exist "%START_SCRIPT%" (
    echo ERROR: The Monkey Bot PowerShell tunnel launcher was not found:
    echo "%START_SCRIPT%"
    goto :Failed
)

echo.
echo Starting PowerShell with ExecutionPolicy Bypass...
echo First launch can install Python dependencies and Cloudflare cloudflared.
echo Keep the PowerShell window open while Swarm Command is connected.
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%START_SCRIPT%"
set "RESULT=%ERRORLEVEL%"

if not "%RESULT%"=="0" (
    echo.
    echo Monkey Bot launcher exited with code %RESULT%.
    echo Review the PowerShell error above, then rerun this file after fixing it.
)
echo.
pause
exit /b %RESULT%

:GitMissing
echo.
echo ERROR: Git for Windows could not be installed or found.
echo Install Git from https://git-scm.com/download/win, then double-click this file again.
goto :Failed

:GitUpdateFailed
echo.
echo ERROR: Git could not fast-forward "%BOT_DIR%" from origin/main.
echo Check your network connection and local changes, then rerun this launcher.
goto :Failed

:GitCloneFailed
echo.
echo ERROR: Could not clone the Monkey Bot repository.
echo Check your network connection and GitHub access, then rerun this launcher.
goto :Failed

:Failed
echo.
pause
exit /b 1
