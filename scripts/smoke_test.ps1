[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$SmokeTestArgs
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot
try {
    $Python = Get-Command python -ErrorAction SilentlyContinue
    if ($Python) {
        & $Python.Source (Join-Path $PSScriptRoot "smoke_test_host.py") @SmokeTestArgs
        exit $LASTEXITCODE
    }

    $PythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($PythonLauncher) {
        & $PythonLauncher.Source -3 (Join-Path $PSScriptRoot "smoke_test_host.py") @SmokeTestArgs
        exit $LASTEXITCODE
    }

    Write-Error "Python 3 was not found. Install Python 3.10+ and add it to PATH."
    exit 2
}
finally {
    Pop-Location
}
