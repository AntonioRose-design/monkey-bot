<#
.SYNOPSIS
  Build dist\MonkeyBot-Setup-<version>.exe with Inno Setup 6.

.DESCRIPTION
  Reads APP_VERSION from app\version.py (single source of truth) and
  passes it to installer\MonkeyBot.iss. This script only builds the
  installer locally; it does not publish a release, sign anything, or
  upload anywhere. Publishing is a manual step (docs\INSTALL.md).

  Requires Inno Setup 6 (https://jrsoftware.org/isinfo.php), e.g.:
    winget install --id JRSoftware.InnoSetup -e
#>
[CmdletBinding()]
param([string]$IsccPath)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$match = Select-String -Path (Join-Path $root 'app\version.py') `
    -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $match) { throw 'APP_VERSION not found in app\version.py.' }
$version = $match.Matches[0].Groups[1].Value
Write-Host "[MonkeyBot] Building installer for v$version (from app\version.py)" -ForegroundColor Cyan

if (-not $IsccPath) {
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    $IsccPath = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $IsccPath) {
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) { $IsccPath = $cmd.Source }
    }
}
if (-not $IsccPath -or -not (Test-Path $IsccPath)) {
    throw 'Inno Setup 6 (ISCC.exe) not found. Install it with: winget install --id JRSoftware.InnoSetup -e  (or pass -IsccPath).'
}

# Refresh generated icons when a venv with Pillow is available; the
# installer still compiles without them (setup regenerates on install).
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    & $venvPython (Join-Path $root 'scripts\generate_universe_icons.py')
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Icon generation failed; continuing without fresh icons.' }
}

New-Item -ItemType Directory -Force -Path (Join-Path $root 'dist') | Out-Null
& $IsccPath "/DMyAppVersion=$version" (Join-Path $root 'installer\MonkeyBot.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE." }

$installer = Join-Path $root "dist\MonkeyBot-Setup-$version.exe"
if (-not (Test-Path $installer)) { throw "Expected installer not produced: $installer" }
Write-Host "[MonkeyBot] Built $installer" -ForegroundColor Green
Write-Host '[MonkeyBot] Unsigned build. Test it on a clean Windows user, then publish manually per docs\INSTALL.md.'
