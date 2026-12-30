<#
.SYNOPSIS
  One-click MonkeyBot installer / updater for Windows.

.DESCRIPTION
  Run from PowerShell:

    irm https://raw.githubusercontent.com/AntonioRose-design/monkey-bot/main/install.ps1 | iex

  or download this file and run:

    powershell -ExecutionPolicy Bypass -File .\install.ps1

  What it does, in order:
    1. Makes sure Git and Python 3.11+ exist (offers winget installs;
       nothing is installed without the winget prompts you accept).
    2. Clones MonkeyBot into %LOCALAPPDATA%\MonkeyBot\app, or
       fast-forwards an existing clean checkout there. A checkout with
       local changes is never overwritten - the script stops and says so.
    3. Hands off to install_windows.ps1 in the checkout, which creates
       the .venv, installs the pinned runtime dependencies
       (requirements-runtime.lock; no dev tools), optionally installs
       the Tesseract OCR executable via winget (UB-Mannheim.TesseractOCR,
       non-fatal if unavailable), creates the Desktop / Start Menu
       shortcuts, and launches Ant Legion Multiverse.

  Re-running this script is the update path: it fast-forwards and
  re-runs the setup. It never deletes your data folder, .env, or venv.

.PARAMETER InstallDir
  Where the checkout lives. Default: %LOCALAPPDATA%\MonkeyBot\app
.PARAMETER NoLaunch
  Install/update only; do not launch the app at the end.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'MonkeyBot\app'),
    [switch]$NoLaunch
)

$ErrorActionPreference = 'Stop'
$RepoUrl = 'https://github.com/AntonioRose-design/monkey-bot.git'

function Write-Step([string]$Message) {
    Write-Host "[MonkeyBot] $Message" -ForegroundColor Cyan
}

function Ensure-Command([string]$Name, [string]$WingetId, [string]$Hint) {
    if (Get-Command $Name -ErrorAction SilentlyContinue) { return }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Step "$Name not found; installing $WingetId with winget..."
        winget install --id $WingetId -e --accept-package-agreements --accept-source-agreements
        # Refresh PATH for this session so the new tool is visible.
        $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                    [Environment]::GetEnvironmentVariable('Path', 'User')
    }
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "$Name is required. $Hint Then re-run this installer."
    }
}

Ensure-Command 'git' 'Git.Git' 'Install Git from https://git-scm.com/download/win.'
if (-not (Get-Command py -ErrorAction SilentlyContinue) -and
    -not (Get-Command python -ErrorAction SilentlyContinue)) {
    Ensure-Command 'python' 'Python.Python.3.11' 'Install Python 3.11+ from https://www.python.org/downloads/ (tick "Add python.exe to PATH").'
}

if (Test-Path (Join-Path $InstallDir '.git')) {
    $dirty = git -C $InstallDir status --porcelain --untracked-files=no
    if ($LASTEXITCODE -ne 0) { throw "Could not inspect the existing checkout at $InstallDir." }
    if ($dirty) {
        throw "The checkout at $InstallDir has local changes; refusing to overwrite them. Commit/stash them, or pick another -InstallDir."
    }
    Write-Step "Updating existing MonkeyBot checkout at $InstallDir (fast-forward only)..."
    git -C $InstallDir pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) {
        throw 'Fast-forward update failed (offline, or local history diverged). Your installed copy is unchanged.'
    }
} elseif (Test-Path $InstallDir) {
    if (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1) {
        throw "$InstallDir already exists and is not a MonkeyBot checkout. Move it aside or pick another -InstallDir; nothing was overwritten."
    }
    Write-Step "Cloning MonkeyBot into $InstallDir..."
    git clone $RepoUrl $InstallDir
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed. Check your network connection and try again.' }
} else {
    Write-Step "Cloning MonkeyBot into $InstallDir..."
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $InstallDir) | Out-Null
    git clone $RepoUrl $InstallDir
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed. Check your network connection and try again.' }
}

$setup = Join-Path $InstallDir 'install_windows.ps1'
if (-not (Test-Path $setup)) { throw "install_windows.ps1 missing from $InstallDir; the checkout looks incomplete." }

Write-Step 'Running MonkeyBot setup (venv, dependencies, shortcuts)...'
$setupArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $setup)
if ($NoLaunch) { $setupArgs += '-NoLaunch' }
& powershell.exe @setupArgs
if ($LASTEXITCODE -ne 0) { throw 'MonkeyBot setup failed; see the output above.' }

$versionFile = Join-Path $InstallDir 'app\version.py'
if (Test-Path $versionFile) {
    $match = Select-String -Path $versionFile -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($match) { Write-Step "MonkeyBot v$($match.Matches[0].Groups[1].Value) installed at $InstallDir." }
}
Write-Step 'Done. Launch "Ant Legion Multiverse" or "MonkeyBot Desktop" from your Desktop / Start Menu.'
Write-Step 'Updates: re-run this installer, or use the in-app update prompt (python -m app.update_check --apply).'
