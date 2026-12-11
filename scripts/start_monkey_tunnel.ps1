[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$python = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host 'Preparing the Monkey Bot Python environment...' -ForegroundColor Yellow
    $pythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonLauncher -and -not $pythonCommand) {
        $wingetPython = Get-Command winget -ErrorAction SilentlyContinue
        if (-not $wingetPython) {
            throw 'Python 3.11+ is required. Install Python from https://www.python.org/downloads/windows/ and rerun this launcher.'
        }
        Write-Host 'Installing Python 3.11 with winget...' -ForegroundColor Yellow
        & $wingetPython.Source install --id Python.Python.3.11 -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw "Python installation failed with exit code $LASTEXITCODE." }
        $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        $env:Path = @($machinePath, $userPath, $env:Path) -join ';'
        $pythonLauncher = Get-Command py -ErrorAction SilentlyContinue
        $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    }

    if ($pythonLauncher) {
        & $pythonLauncher.Source -3.11 -m venv (Join-Path $repoRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw "Python could not create .venv (exit code $LASTEXITCODE)." }
    } elseif ($pythonCommand) {
        & $pythonCommand.Source -m venv (Join-Path $repoRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw "Python could not create .venv (exit code $LASTEXITCODE)." }
    } else {
        $candidates = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
            (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.11\python.exe'),
            (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.11-64\python.exe'),
            (Join-Path $env:ProgramFiles 'Python311\python.exe')
        )
        $installedPython = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $installedPython) {
            $pythonRoot = Join-Path $env:LOCALAPPDATA 'Python'
            if (Test-Path $pythonRoot) {
                $installedPython = Get-ChildItem -Path $pythonRoot -Filter 'python.exe' -File -Recurse -ErrorAction SilentlyContinue |
                    Select-Object -First 1 -ExpandProperty FullName
            }
        }
        if (-not $installedPython) { throw 'Python was installed but is not visible yet. Close this window, then double-click Launch-Monkey-Bot.bat again.' }
        & $installedPython -m venv (Join-Path $repoRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw "Python could not create .venv (exit code $LASTEXITCODE)." }
    }
}
if (-not (Test-Path $python)) { throw "Python environment could not be created at $python." }

Write-Host 'Checking Monkey Bot Python dependencies...' -ForegroundColor Yellow
& $python -m pip install --disable-pip-version-check -r (Join-Path $repoRoot 'requirements-dev.txt')
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed with exit code $LASTEXITCODE." }

$listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    throw 'Port 8000 is already in use. Stop the existing Monkey Bot/Uvicorn window with Ctrl+C, then run this script again.'
}

$tokenPath = Join-Path $env:TEMP 'monkey-bot-api-token.txt'
if (-not $env:MONKEY_BOT_API_TOKEN) {
    if (Test-Path $tokenPath) {
        $env:MONKEY_BOT_API_TOKEN = (Get-Content $tokenPath -Raw).Trim()
    } else {
        $env:MONKEY_BOT_API_TOKEN = (& $python -c "import secrets; print(secrets.token_urlsafe(32))").Trim()
        Set-Content -Path $tokenPath -Value $env:MONKEY_BOT_API_TOKEN -NoNewline -Encoding ascii
    }
}
if (-not $env:MONKEY_BOT_API_TOKEN) { throw 'Could not load or create MONKEY_BOT_API_TOKEN.' }

try {
    Set-Clipboard -Value $env:MONKEY_BOT_API_TOKEN
    Write-Host 'Bearer API token copied to clipboard. Keep it private.' -ForegroundColor Green
} catch {
    Write-Warning "Clipboard copy failed. Token is stored at $tokenPath; do not share that file."
}

$dataDir = Join-Path $repoRoot 'data'
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$env:MONKEY_BOT_DB = Join-Path $dataDir 'monkey-bot.sqlite3'

$logDir = Join-Path $env:TEMP 'monkey-bot-tunnel'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$apiOut = Join-Path $logDir 'uvicorn.stdout.log'
$apiErr = Join-Path $logDir 'uvicorn.stderr.log'
$tunnelOut = Join-Path $logDir 'cloudflared.stdout.log'
$tunnelErr = Join-Path $logDir 'cloudflared.stderr.log'
$localTunnelOut = Join-Path $logDir 'localtunnel.stdout.log'
$localTunnelErr = Join-Path $logDir 'localtunnel.stderr.log'
Remove-Item $apiOut,$apiErr,$tunnelOut,$tunnelErr,$localTunnelOut,$localTunnelErr -Force -ErrorAction SilentlyContinue

$apiProcess = $null
$tunnelProcess = $null
try {
    $apiProcess = Start-Process -FilePath $python -ArgumentList @('-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000') -WorkingDirectory $repoRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $apiOut -RedirectStandardError $apiErr

    $apiReady = $false
    for ($i = 0; $i -lt 30; $i++) {
        if ($apiProcess.HasExited) { break }
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 2
            if ($health.status -eq 'ok') { $apiReady = $true; break }
        } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $apiReady) {
        $details = if (Test-Path $apiErr) { Get-Content $apiErr -Raw } else { 'No Uvicorn log was produced.' }
        throw "FastAPI did not become healthy. $details"
    }

    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machinePath, $userPath, $env:Path) -join ';'

    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machinePath, $userPath, $env:Path) -join ';'

    $programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    $cloudflaredCandidates = @(
        (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\cloudflared.exe'),
        (Join-Path $programFilesX86 'cloudflared\cloudflared.exe'),
        (Join-Path $env:ProgramFiles 'cloudflared\cloudflared.exe')
    )
    $cloudflaredCommand = Get-Command cloudflared -ErrorAction SilentlyContinue
    $cloudflaredPath = if ($cloudflaredCommand) { $cloudflaredCommand.Source } else { $null }
    if (-not $cloudflaredPath) {
        $cloudflaredPath = $cloudflaredCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    }

    if (-not $cloudflaredPath) {
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if (-not $winget) { throw 'cloudflared is missing and winget is unavailable. Install Cloudflare cloudflared, then rerun this script.' }
        Write-Host 'Installing Cloudflare cloudflared with winget...' -ForegroundColor Yellow
        & $winget.Source install --id Cloudflare.cloudflared -e --accept-package-agreements --accept-source-agreements
        $wingetExitCode = $LASTEXITCODE
        if (($wingetExitCode -ne 0) -and ($wingetExitCode -ne -1978335189)) {
            throw "winget installation failed with exit code $wingetExitCode."
        }

        # winget may have installed cloudflared or reported that no upgrade applies.
        # Refresh PATH and check the known install locations again before failing.
        $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        $env:Path = @($machinePath, $userPath, $env:Path) -join ';'
        $cloudflaredCommand = Get-Command cloudflared -ErrorAction SilentlyContinue
        $cloudflaredPath = if ($cloudflaredCommand) { $cloudflaredCommand.Source } else { $null }
        if (-not $cloudflaredPath) {
            $cloudflaredPath = $cloudflaredCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        }
    }
    if (-not $cloudflaredPath) {
        throw 'cloudflared installation or detection completed, but cloudflared.exe was not found. Verify the installation, then rerun this script.'
    }

    $tunnelProcess = Start-Process -FilePath $cloudflaredPath -ArgumentList @('tunnel','--url','http://127.0.0.1:8000') -WorkingDirectory $repoRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $tunnelOut -RedirectStandardError $tunnelErr

    $tunnelUrl = $null
    $cloudflareRateLimited = $false
    $rateLimitPattern = '(?i)(HTTP(?:\s+status)?\s*[:=]?\s*429|status(?:\s+code)?\s*[:=]?\s*429|429\s+Too Many Requests|rate[- ]?limit)'
    for ($i = 0; $i -lt 60; $i++) {
        $logText = ''
        foreach ($log in @($tunnelOut,$tunnelErr)) {
            if (Test-Path $log) { $logText += [Environment]::NewLine + (Get-Content $log -Raw -ErrorAction SilentlyContinue) }
        }
        if ($logText -match $rateLimitPattern) {
            $cloudflareRateLimited = $true
            Write-Warning 'Cloudflare Quick Tunnel returned HTTP 429/rate-limit. Switching to LocalTunnel.'
            break
        }
        $match = [regex]::Match($logText, 'https://[a-zA-Z0-9-]+\.trycloudflare\.com')
        if ($match.Success) { $tunnelUrl = $match.Value; break }
        if ($tunnelProcess.HasExited) { break }
        Start-Sleep -Seconds 1
    }

    if ($cloudflareRateLimited) {
        if ($tunnelProcess -and -not $tunnelProcess.HasExited) {
            Stop-Process -Id $tunnelProcess.Id -Force -ErrorAction SilentlyContinue
        }
        $tunnelProcess = $null

        $npxCommand = Get-Command npx.cmd -ErrorAction SilentlyContinue
        if (-not $npxCommand) { $npxCommand = Get-Command npx -ErrorAction SilentlyContinue }
        if (-not $npxCommand) {
            throw 'Cloudflare is rate-limited and npx is unavailable. Install Node.js LTS (which includes npx), then run Launch-Monkey-Bot.bat again.'
        }

        Write-Host 'Starting LocalTunnel fallback with npx...' -ForegroundColor Yellow
        $tunnelProcess = Start-Process -FilePath $npxCommand.Source -ArgumentList @('--yes','localtunnel','--port','8000') -WorkingDirectory $repoRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $localTunnelOut -RedirectStandardError $localTunnelErr
        $tunnelUrl = $null
        for ($i = 0; $i -lt 60; $i++) {
            $logText = ''
            foreach ($log in @($localTunnelOut,$localTunnelErr)) {
                if (Test-Path $log) { $logText += [Environment]::NewLine + (Get-Content $log -Raw -ErrorAction SilentlyContinue) }
            }
            $match = [regex]::Match($logText, 'https://[a-zA-Z0-9-]+\.loca\.lt')
            if ($match.Success) { $tunnelUrl = $match.Value; break }
            if ($tunnelProcess.HasExited) { break }
            Start-Sleep -Seconds 1
        }
        if (-not $tunnelUrl) {
            $details = ''
            foreach ($log in @($localTunnelOut,$localTunnelErr)) {
                if (Test-Path $log) { $details += [Environment]::NewLine + (Get-Content $log -Raw -ErrorAction SilentlyContinue) }
            }
            throw "LocalTunnel fallback did not return a URL. $details"
        }
    } elseif (-not $tunnelUrl) {
        $details = ''
        foreach ($log in @($tunnelOut,$tunnelErr)) {
            if (Test-Path $log) { $details += [Environment]::NewLine + (Get-Content $log -Raw -ErrorAction SilentlyContinue) }
        }
        throw "Cloudflare Quick Tunnel did not return a URL. $details"
    }

    # Build an auto-connect deep link. The token is only ever placed in the
    # launch URL so AccountMaster can capture it into sessionStorage and remove
    # it from the address bar immediately. It is shown only in this interactive
    # terminal for reuse; do not write it to persistent logs or public channels.
    $autoConnectUrl = 'https://accountmaster.pages.dev/?monkey_url=' +
        [Uri]::EscapeDataString($tunnelUrl) + '&monkey_token=' +
        [Uri]::EscapeDataString($env:MONKEY_BOT_API_TOKEN) + '#monkeybot'
    $autoConnectOpened = $false
    try {
        Start-Process -FilePath $autoConnectUrl
        $autoConnectOpened = $true
    } catch {
        Write-Warning 'Could not open Swarm Command automatically. Open https://accountmaster.pages.dev/#monkeybot manually.'
    }

    Write-Host ''
    Write-Host 'MONKEY BOT IS ONLINE' -ForegroundColor Green
    Write-Host "Server URL: $tunnelUrl" -ForegroundColor Cyan
    if ($autoConnectOpened) {
        Write-Host 'Swarm Command auto-connect page opened.' -ForegroundColor Green
    } else {
        Write-Host 'Open Swarm Command > Monkey Bot and paste the Server URL and clipboard token.'
    }
    Write-Host "One-click auto-connect URL (contains your Bearer token): $autoConnectUrl" -ForegroundColor Cyan
    Write-Host 'The Bearer API token is on your clipboard as a manual fallback; keep it private.'
    Write-Host 'Keep this PowerShell window open. Closing it stops the tunnel and API.'
    Write-Host "Logs: $logDir"
    Write-Host ''

    while (-not $tunnelProcess.HasExited) { Start-Sleep -Seconds 1 }
    throw 'The Cloudflare tunnel process exited.'
}
finally {
    if ($tunnelProcess -and -not $tunnelProcess.HasExited) { Stop-Process -Id $tunnelProcess.Id -Force -ErrorAction SilentlyContinue }
    if ($apiProcess -and -not $apiProcess.HasExited) { Stop-Process -Id $apiProcess.Id -Force -ErrorAction SilentlyContinue }
}
