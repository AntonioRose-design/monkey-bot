<# MonkeyBot Windows setup: venv + dependencies + shortcuts.
   Called by install.ps1 (one-click) and the Inno Setup installer;
   safe to re-run. -NoLaunch skips opening the app at the end. #>
param([switch]$NoLaunch)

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

# Regenerate the exact shared icon set before touching any existing shortcuts.
& $python (Join-Path $root 'scripts\generate_universe_icons.py')
if ($LASTEXITCODE -ne 0) { throw 'The four-Universe icon generator failed.' }
$iconRoot = Join-Path $root 'assets\icons'
# Keep the four generated universe icon assets available to each app surface,
# but only the three supported desktop launchers are materialized below.
foreach ($iconName in @('ant_legion_universe', 'monkeybot_desktop', 'monkey_multiplayer', 'monkey_emulator')) {
    # The legacy emulator icon remains an asset for the in-app Universe selector only.
    $legacyEmulatorIcon = Join-Path $iconRoot 'monkey_emulator.ico'
    $legacyEmulatorPng = Join-Path $iconRoot 'monkey_emulator.png'
    foreach ($extension in @('.png', '.ico')) {
        $iconPath = Join-Path $iconRoot ($iconName + $extension)
        if (-not (Test-Path $iconPath)) { throw "Missing generated icon: $iconPath" }
    }
}
$apps = @(
    @{ Name = 'Ant Legion Universe'; Args = '-m app.universe_desktop_launcher'; Icon = (Join-Path $iconRoot 'ant_legion_universe.ico'); Description = 'Ant Legion Universe — all four Universes, one Legion' },
    @{ Name = 'MonkeyBot Desktop'; Args = '-m app.desktop_launcher'; Icon = (Join-Path $iconRoot 'monkeybot_desktop.ico'); Description = 'MonkeyBot Desktop — local automation and Vision Intelligence 6.0' },
    @{ Name = 'Monkey MultiPlayer'; Args = '-m app.multiplayer_launcher --icon monkey_multiplayer'; Icon = (Join-Path $iconRoot 'monkey_multiplayer.ico'); Description = 'Monkey MultiPlayer — Ant Legion Android instance manager' }
)
foreach ($app in $apps) {
    if (-not (Test-Path $app.Icon)) { throw "Missing generated icon: $($app.Icon)" }
}
$desktop = [Environment]::GetFolderPath('Desktop')
$programs = [Environment]::GetFolderPath('Programs')
$startFolder = Join-Path $programs 'Ant Legion Universe'
New-Item -ItemType Directory -Force -Path $desktop,$startFolder | Out-Null
# Remove the retired duplicate launcher from previous installs before creating the three supported shortcuts.
$legacyShortcuts = @(
    (Join-Path $desktop 'Monkey Emulator.lnk'),
    (Join-Path $startFolder 'Monkey Emulator.lnk')
)
foreach ($legacyPath in $legacyShortcuts) {
    if (Test-Path -LiteralPath $legacyPath) {
        Remove-Item -LiteralPath $legacyPath -Force
    }
}
$shell = New-Object -ComObject WScript.Shell

function New-ProductShortcut([string]$directory, [hashtable]$app) {
    $path = Join-Path $directory ($app.Name + '.lnk')
    if (Test-Path $path) { Remove-Item -LiteralPath $path -Force }
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = $app.Args
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = $app.Description
    $shortcut.IconLocation = "$($app.Icon),0"
    $shortcut.WindowStyle = 1
    $shortcut.Save()
    return $path
}

$installed = @()
foreach ($app in $apps) {
    $installed += New-ProductShortcut $desktop $app
    $installed += New-ProductShortcut $startFolder $app
}

# Notify Explorer and the shell that icon associations and .lnk targets changed.
try {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class MonkeyShellNotify {
    [DllImport("shell32.dll")]
    public static extern void SHChangeNotify(uint eventId, uint flags, IntPtr item1, IntPtr item2);
}
'@ -ErrorAction SilentlyContinue
    [MonkeyShellNotify]::SHChangeNotify(0x08000000, 0x0000, [IntPtr]::Zero, [IntPtr]::Zero)
} catch { Write-Warning "Explorer shell notification was unavailable: $($_.Exception.Message)" }
$ie4uinit = Join-Path $env:WINDIR 'System32\ie4uinit.exe'
if (Test-Path $ie4uinit) {
    Start-Process -FilePath $ie4uinit -ArgumentList '-show' -WindowStyle Hidden -Wait
}
Write-Host 'Refreshed Desktop and Start Menu shortcuts:' -ForegroundColor Yellow
$installed | ForEach-Object { Write-Host "  $_" -ForegroundColor Cyan }
$versionMatch = Select-String -Path (Join-Path $root 'app\version.py') -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($versionMatch) { Write-Host "MonkeyBot v$($versionMatch.Matches[0].Groups[1].Value) ready." -ForegroundColor Green }
if (-not $NoLaunch) {
    Start-Process -FilePath $pythonw -ArgumentList '-m app.universe_desktop_launcher' -WorkingDirectory $root
}
