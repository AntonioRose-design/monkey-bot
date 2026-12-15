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
if ($LASTEXITCODE -ne 0) { throw 'Could not generate the Universe crest icon.' }
$icon = Join-Path $root 'assets\universe_icon.ico'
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
Write-Host "Installed: $shortcutPath" -ForegroundColor Yellow
Start-Process -FilePath $pythonw -ArgumentList '-m app.universe_desktop_launcher' -WorkingDirectory $root
