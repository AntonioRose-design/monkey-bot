param(
    [string]$IconPath,
    [string]$PythonwPath
)

# Creates a per-user Windows Desktop shortcut pinned to the repository venv.
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($IconPath)) {
    $IconPath = Join-Path $repoRoot 'assets\icons\monkeybot_desktop.ico'
}
if (-not (Test-Path -LiteralPath $IconPath)) {
    throw "The MonkeyBot Desktop icon was not found at $IconPath"
}

if ([string]::IsNullOrWhiteSpace($PythonwPath)) {
    $candidates = @(
        (Join-Path $repoRoot '.venv\Scripts\pythonw.exe'),
        (Join-Path $repoRoot 'venv\Scripts\pythonw.exe')
    )
    $PythonwPath = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if ([string]::IsNullOrWhiteSpace($PythonwPath) -or -not (Test-Path -LiteralPath $PythonwPath)) {
    throw 'A venv pythonw.exe was not found. Run MonkeyBot-Desktop.bat to prepare the desktop runtime.'
}

$desktopLauncher = Join-Path $repoRoot 'app\desktop_launcher.py'
if (-not (Test-Path -LiteralPath $desktopLauncher)) {
    throw "The desktop launcher was not found at $desktopLauncher"
}
$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop) {
    throw 'Windows did not return a Desktop folder path.'
}

$shortcutPath = Join-Path $desktop 'MonkeyBot Desktop.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $PythonwPath
$shortcut.Arguments = '-m app.desktop_launcher'
$shortcut.WorkingDirectory = $repoRoot
$shortcut.Description = 'MonkeyBot Desktop — local LDPlayer and Ant Legion control deck'
$shortcut.IconLocation = "$IconPath,0"
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Host "Created: $shortcutPath" -ForegroundColor Yellow
