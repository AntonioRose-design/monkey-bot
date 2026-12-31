param(
    [string]$IconPath,
    [string]$PythonwPath
)

# Repairs ALL THREE Ant Legion desktop shortcuts (Ant Legion Multiverse,
# MonkeyBot Desktop, Monkey MultiPlayer) so they launch THIS checkout's
# venv and show the approved realistic icons.
#
# Why all three, every launch: Antonio reported the old cartoon icons
# 5-6 times on 2026-12-24. The .ico files regenerated fine, but repair
# only ever touched MonkeyBot Desktop on the Desktop folder. The
# Universe shortcut repair never set IconLocation at all, MultiPlayer
# was never repaired, and Start Menu / taskbar-pin copies kept pointing
# at stale icon files in stale clones. Explorer then cached the old art.
# This script repoints every copy and busts the Explorer icon cache.
#
# $IconPath is accepted for backward compatibility with
# Create-MonkeyBot-Desktop-Shortcut.bat and app/desktop_launcher.py;
# each app's icon is resolved from assets\icons by name instead.
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$iconRoot = Join-Path $repoRoot 'assets\icons'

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

$apps = @(
    @{ Name = 'Ant Legion Multiverse'; Args = '-m app.universe_desktop_launcher'; Icon = (Join-Path $iconRoot 'ant_legion_multiverse.ico'); Description = 'Ant Legion Multiverse - nine universes, one Legion' },
    @{ Name = 'MonkeyBot Desktop';   Args = '-m app.desktop_launcher';          Icon = (Join-Path $iconRoot 'monkeybot_desktop.ico');   Description = 'MonkeyBot Desktop - local LDPlayer and Ant Legion control deck' },
    @{ Name = 'Monkey MultiPlayer';  Args = '-m app.multiplayer_launcher --icon monkey_multiplayer'; Icon = (Join-Path $iconRoot 'monkey_multiplayer.ico'); Description = 'Monkey MultiPlayer - Ant Legion Android instance manager' }
)
foreach ($app in $apps) {
    if (-not (Test-Path -LiteralPath $app.Icon)) {
        throw "The $($app.Name) icon was not found at $($app.Icon). Run scripts\generate_universe_icons.py first."
    }
}

$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop) {
    throw 'Windows did not return a Desktop folder path.'
}
$programs = [Environment]::GetFolderPath('Programs')
# Desktop + Start Menu copies are (re)created; every other location is
# repaired only when a shortcut already exists there (never invent a
# taskbar pin or a Public Desktop shortcut the user did not ask for).
$createFolders = @($desktop, $programs) | Select-Object -Unique
$taskbarFolder = "$env:APPDATA\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"
$duplicateFolders = @(
    (Join-Path $programs 'Ant Legion Multiverse'),
    "$env:PUBLIC\Desktop",
    "$env:ProgramData\Microsoft\Windows\Start Menu\Programs",
    "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Multiverse"
) | Select-Object -Unique
$oldTaskbarPin = Test-Path -LiteralPath (Join-Path $taskbarFolder 'Ant Legion Universe.lnk')

# Clean-replace the pre-rename shortcut/folder so old and new never coexist.
$legacyFolder = Join-Path $programs 'Ant Legion Universe'
foreach ($legacyPath in @(
    (Join-Path $desktop 'Ant Legion Universe.lnk'),
    (Join-Path $programs 'Ant Legion Universe.lnk'),
    (Join-Path $legacyFolder 'Ant Legion Universe.lnk'),
    (Join-Path $legacyFolder 'MonkeyBot Desktop.lnk'),
    (Join-Path $legacyFolder 'Monkey MultiPlayer.lnk'),
    "$env:PUBLIC\Desktop\Ant Legion Universe.lnk",
    "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Universe.lnk",
    "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Universe\Ant Legion Universe.lnk",
    "$env:APPDATA\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar\Ant Legion Universe.lnk"
)) {
    if (Test-Path -LiteralPath $legacyPath) { Remove-Item -LiteralPath $legacyPath -Force }
}
foreach ($oldFolder in @($legacyFolder, "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Universe")) {
    if (Test-Path -LiteralPath $oldFolder) { Remove-Item -LiteralPath $oldFolder -Recurse -Force }
}
# Clean-replace pre-rename icon files.
foreach ($staleIcon in @('ant_legion_universe.ico','ant_legion_universe.png','ant-legion-universe.ico','ant-legion-universe.png')) {
    $stalePath = Join-Path $iconRoot $staleIcon
    if (Test-Path -LiteralPath $stalePath) { Remove-Item -LiteralPath $stalePath -Force }
}

$shell = New-Object -ComObject WScript.Shell
$failures = @()
foreach ($app in $apps) {
    $targets = @()
    foreach ($folder in $createFolders) {
        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        $targets += Join-Path $folder "$($app.Name).lnk"
    }
    foreach ($folder in $duplicateFolders) {
        $duplicate = Join-Path $folder "$($app.Name).lnk"
        if (Test-Path -LiteralPath $duplicate) { Remove-Item -LiteralPath $duplicate -Force }
    }
    $taskbarPin = Join-Path $taskbarFolder "$($app.Name).lnk"
    if ((Test-Path -LiteralPath $taskbarPin) -or ($app.Name -eq 'Ant Legion Multiverse' -and $oldTaskbarPin)) {
        $targets += $taskbarPin
    }
    foreach ($shortcutPath in ($targets | Select-Object -Unique)) {
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $PythonwPath
        $shortcut.Arguments = $app.Args
        $shortcut.WorkingDirectory = $repoRoot
        $shortcut.Description = $app.Description
        $shortcut.IconLocation = "$($app.Icon),0"
        $shortcut.WindowStyle = 1
        $shortcut.Save()
        # Read it back: a save that did not stick must not report success.
        $check = $shell.CreateShortcut($shortcutPath)
        if ($check.IconLocation -like "$($app.Icon)*" -and $check.TargetPath -eq $PythonwPath) {
            Write-Host "Repaired: $shortcutPath -> $($app.Icon)"
        } else {
            $failures += "$shortcutPath still points at target=$($check.TargetPath) icon=$($check.IconLocation)"
        }
    }
}
if ($failures.Count -gt 0) {
    throw ("Shortcut repair did not stick: " + ($failures -join '; '))
}

# Bust the Explorer icon cache, otherwise Windows keeps drawing the old
# cartoon art for a shortcut whose .ico already changed underneath it.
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
} catch { Write-Warning "Explorer shell notification unavailable: $($_.Exception.Message)" }
$ie4uinit = Join-Path $env:WINDIR 'System32\ie4uinit.exe'
if (Test-Path $ie4uinit) {
    Start-Process -FilePath $ie4uinit -ArgumentList '-show' -WindowStyle Hidden -Wait
}
Write-Host 'Desktop icons repaired: Ant Legion Multiverse, MonkeyBot Desktop, Monkey MultiPlayer.'
Write-Host 'If an icon still looks old, right-click the Desktop and choose Refresh, or sign out and back in once.'
