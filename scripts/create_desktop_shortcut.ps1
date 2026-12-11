param([string]$IconPath)

# Creates a per-user Windows Desktop shortcut for MonkeyBot Desktop.
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($IconPath)) {
    $IconPath = Join-Path $repoRoot 'assets\monkeybot.ico'
}
if (-not (Test-Path -LiteralPath $IconPath)) {
    throw "The MonkeyBot Desktop icon was not found at $IconPath"
}
$launcher = Join-Path $repoRoot 'MonkeyBot-Desktop.bat'
if (-not (Test-Path -LiteralPath $launcher)) {
    throw "MonkeyBot-Desktop.bat was not found at $launcher"
}
$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop) {
    throw 'Windows did not return a Desktop folder path.'
}
$shortcutPath = Join-Path $desktop 'MonkeyBot Desktop.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $launcher
$shortcut.WorkingDirectory = $repoRoot
$shortcut.Description = 'MonkeyBot Desktop — local LDPlayer and Ant Legion control deck'
$shortcut.IconLocation = "$IconPath,0"
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Host "Created: $shortcutPath" -ForegroundColor Yellow
