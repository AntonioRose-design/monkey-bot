$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$python = Join-Path $root '.venv\Scripts\python.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3.11 -m venv (Join-Path $root '.venv') }
    else { python -m venv (Join-Path $root '.venv') }
}
if (-not (Test-Path $pythonw)) { throw 'Python 3.11+ with pythonw.exe is required.' }
& $python -m pip install --disable-pip-version-check -r (Join-Path $root 'requirements-desktop.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not install desktop dependencies.' }
& $python -m pip install Pillow
if ($LASTEXITCODE -ne 0) { throw 'Could not install Pillow for icon generation.' }
& $python (Join-Path $root 'scripts\generate_universe_icon.py')
& $python -m app.multiplayer_icon
if ($LASTEXITCODE -ne 0) { throw 'Could not generate the Cyber Violet / Neon Cyan MultiPlayer icon.' }
if ($LASTEXITCODE -ne 0) { throw 'Could not generate the Universe crest icon.' }
$icon = Join-Path $root 'assets\universe_icon.ico'
$multiIcon = Join-Path $root 'assets\monkey_multiplayer_icon.ico'
$desktop = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktop 'Ant Legion Universe.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '-m app.universe_desktop_launcher'
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'Ant Legion Universe — all Universes, one Legion'
$shortcut.IconLocation = "$icon,0"
$shortcut.WindowStyle = 7
$shortcut.Save()

# Standalone Monkey MultiPlayer shortcut on Desktop and Start Menu.
$multiPath = Join-Path $desktop 'Monkey MultiPlayer.lnk'
$multiShortcut = $shell.CreateShortcut($multiPath)
$multiShortcut.TargetPath = $pythonw
$multiShortcut.Arguments = '-m app.multiplayer_launcher'
$multiShortcut.WorkingDirectory = $root
$multiShortcut.Description = 'Monkey MultiPlayer — Ant Legion Android instance manager'
$multiShortcut.IconLocation = "$multiIcon,0"
$multiShortcut.WindowStyle = 1
$multiShortcut.Save()

$programs = [Environment]::GetFolderPath('Programs')
$monkeyFolder = Join-Path $programs 'Monkey Tools'
New-Item -ItemType Directory -Force -Path $monkeyFolder | Out-Null
$startShortcut = Join-Path $monkeyFolder 'Monkey MultiPlayer.lnk'
$startMenu = $shell.CreateShortcut($startShortcut)
$startMenu.TargetPath = $pythonw
$startMenu.Arguments = '-m app.multiplayer_launcher'
$startMenu.WorkingDirectory = $root
$startMenu.Description = 'Monkey MultiPlayer — Ant Legion Android instance manager'
$startMenu.IconLocation = "$multiIcon,0"
$startMenu.Save()

Write-Host "Installed: $shortcutPath" -ForegroundColor Yellow
Write-Host "Installed: $multiPath" -ForegroundColor Cyan
Write-Host "Installed: $startShortcut" -ForegroundColor Cyan
Start-Process -FilePath $pythonw -ArgumentList '-m app.universe_desktop_launcher' -WorkingDirectory $root
