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
# Pinned user install: requirements-runtime.lock is the complete,
# exact-version runtime closure (no dev tools -- playwright/mypy/ruff/
# coverage stay in the CI lock, requirements.lock, which is passed as
# a constraint so user and CI versions cannot drift). --no-deps keeps
# the installed set exactly the pinned closure: only the pinned
# opencv-python-headless build (the cv2 module) may land on a user PC,
# never a GUI opencv-python. The desktop
# declarations are listed too so a lock/declaration mismatch fails
# loudly instead of silently installing the wrong set.
# Remove the GUI OpenCV build from older installs FIRST: it shares
# cv2 files with the headless build, so uninstalling it afterwards
# would delete the headless install. Also remove the legacy
# rapidocr-onnxruntime package (replaced by rapidocr 3.x) so a stale
# copy cannot shadow the new engine. Absent is fine.
& $python -m pip uninstall -y opencv-python rapidocr-onnxruntime 2>$null | Out-Null
& $python -m pip install --disable-pip-version-check --no-deps `
    -r (Join-Path $root 'requirements-runtime.lock') `
    -r (Join-Path $root 'requirements-desktop.txt') `
    -c (Join-Path $root 'requirements.lock') `
    -c (Join-Path $root 'constraints.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not install desktop dependencies.' }

# Verify cv2 actually exposes the APIs routines call (bundle
# 2026-12-24: AttributeError connectedComponentsWithStats mid-routine
# from a broken/shadowed OpenCV install). Repair once by force-
# reinstalling the pinned headless build; if still broken, warn --
# vision detectors degrade to the Pillow fallback, never crash.
& $python -m app.opencv_health
if ($LASTEXITCODE -ne 0) {
    Write-Warning 'OpenCV verification failed; repairing opencv-python-headless...'
    & $python -m pip install --disable-pip-version-check --force-reinstall --no-deps `
        -r (Join-Path $root 'requirements-runtime.lock') `
        -c (Join-Path $root 'requirements.lock')
    & $python -m app.opencv_health
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'OpenCV still not usable; MonkeyBot will run OCR/Pillow-only until opencv-python-headless is repaired.'
    }
}

# Tesseract OCR executable (optional, non-fatal): pytesseract is only
# a wrapper. RapidOCR is the primary engine; without tesseract.exe the
# Tesseract-backed paths degrade gracefully, so a winget failure here
# must never fail the whole install. Set MONKEYBOT_SKIP_TESSERACT=1
# to opt out.
function Test-Tesseract {
    if ($env:TESSERACT_CMD -and (Test-Path $env:TESSERACT_CMD)) { return $true }
    if (Get-Command tesseract -ErrorAction SilentlyContinue) { return $true }
    foreach ($candidate in @(
        (Join-Path $env:ProgramFiles 'Tesseract-OCR\tesseract.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Tesseract-OCR\tesseract.exe'))) {
        if ($candidate -and (Test-Path $candidate)) { return $true }
    }
    return $false
}
if ($env:MONKEYBOT_SKIP_TESSERACT -ne '1' -and -not (Test-Tesseract)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host 'Tesseract OCR not found; installing UB-Mannheim.TesseractOCR with winget (optional)...' -ForegroundColor Cyan
        winget install --id UB-Mannheim.TesseractOCR -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'Tesseract install via winget did not complete; continuing without it (RapidOCR still works).'
        }
    } else {
        Write-Warning 'Tesseract OCR not found and winget is unavailable; continuing without it (RapidOCR still works). Install Tesseract manually or set TESSERACT_CMD to enable it.'
    }
}
if (Test-Tesseract) {
    Write-Host 'Tesseract OCR: ready.' -ForegroundColor Green
} else {
    Write-Warning 'Tesseract OCR: not installed (optional). Character/Tesseract OCR paths will report unavailable until it is installed.'
}

# Regenerate the exact shared icon set before touching any existing shortcuts.
& $python (Join-Path $root 'scripts\generate_universe_icons.py')
if ($LASTEXITCODE -ne 0) { throw 'The four-Universe icon generator failed.' }
$iconRoot = Join-Path $root 'assets\icons'
# Keep the four generated universe icon assets available to each app surface,
# but only the three supported desktop launchers are materialized below.
foreach ($iconName in @('ant_legion_multiverse', 'monkeybot_desktop', 'monkey_multiplayer', 'monkey_emulator')) {
    # The legacy emulator icon remains an asset for the in-app Universe selector only.
    $legacyEmulatorIcon = Join-Path $iconRoot 'monkey_emulator.ico'
    $legacyEmulatorPng = Join-Path $iconRoot 'monkey_emulator.png'
    foreach ($extension in @('.png', '.ico')) {
        $iconPath = Join-Path $iconRoot ($iconName + $extension)
        if (-not (Test-Path $iconPath)) { throw "Missing generated icon: $iconPath" }
    }
}
$apps = @(
    @{ Name = 'Ant Legion Multiverse'; Args = '-m app.universe_desktop_launcher'; Icon = (Join-Path $iconRoot 'ant_legion_multiverse.ico'); Description = 'Ant Legion Multiverse — nine universes, one Legion' },
    @{ Name = 'MonkeyBot Desktop'; Args = '-m app.desktop_launcher'; Icon = (Join-Path $iconRoot 'monkeybot_desktop.ico'); Description = 'MonkeyBot Desktop — local automation and Vision Intelligence 6.0' },
    @{ Name = 'Monkey MultiPlayer'; Args = '-m app.multiplayer_launcher --icon monkey_multiplayer'; Icon = (Join-Path $iconRoot 'monkey_multiplayer.ico'); Description = 'Monkey MultiPlayer — Ant Legion Android instance manager' }
)
foreach ($app in $apps) {
    if (-not (Test-Path $app.Icon)) { throw "Missing generated icon: $($app.Icon)" }
}
$desktop = [Environment]::GetFolderPath('Desktop')
$programs = [Environment]::GetFolderPath('Programs')
$startFolder = $programs
New-Item -ItemType Directory -Force -Path $desktop,$startFolder | Out-Null
# Remove the retired duplicate launcher from previous installs before creating the three supported shortcuts.
$legacyFolder = Join-Path $programs 'Ant Legion Universe'
$legacyShortcuts = @(
    (Join-Path $desktop 'Monkey Emulator.lnk'),
    (Join-Path $startFolder 'Monkey Emulator.lnk'),
    (Join-Path $desktop 'Ant Legion Universe.lnk'),
    (Join-Path $legacyFolder 'Ant Legion Universe.lnk'),
    (Join-Path $legacyFolder 'MonkeyBot Desktop.lnk'),
    (Join-Path $legacyFolder 'Monkey MultiPlayer.lnk')
)
foreach ($legacyPath in $legacyShortcuts) {
    if (Test-Path -LiteralPath $legacyPath) {
        Remove-Item -LiteralPath $legacyPath -Force
    }
}
foreach ($oldFolder in @($legacyFolder, (Join-Path $programs 'Ant Legion Multiverse'), "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Universe", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Multiverse")) {
    if (Test-Path -LiteralPath $oldFolder) { Remove-Item -LiteralPath $oldFolder -Recurse -Force }
}
foreach ($duplicate in @("$env:PUBLIC\Desktop\Ant Legion Universe.lnk", "$env:PUBLIC\Desktop\Ant Legion Multiverse.lnk", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Universe.lnk", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Ant Legion Multiverse.lnk")) {
    if (Test-Path -LiteralPath $duplicate) { Remove-Item -LiteralPath $duplicate -Force }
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
