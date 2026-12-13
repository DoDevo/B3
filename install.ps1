# B3 installer for Windows (PowerShell).
# After this one-time install, open a new terminal and type B3.
# No need to write py or python3 ever again.

$ErrorActionPreference = "Stop"
$B3Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $B3Dir

Write-Host "Detected device: Windows terminal"

function Find-Python {
    foreach ($candidate in @("py", "python", "python3")) {
        $found = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($found) {
            try {
                $version = & $candidate --version 2>$null
                if ($version -match "Python 3\.(1[0-9]|[2-9][0-9])") {
                    return $candidate
                }
            } catch {
                continue
            }
        }
    }
    return $null
}

$Python = Find-Python
if (-not $Python) {
    Write-Host "Python 3.10+ not found. Installing with winget..."
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" +
        [Environment]::GetEnvironmentVariable("Path", "Machine")
    $Python = Find-Python
    if (-not $Python) {
        Write-Host "Python was installed. Open a new terminal and run this installer again."
        exit 1
    }
}

Write-Host "Python: $(& $Python --version)"

$BinDir = Join-Path $env:USERPROFILE ".local\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

foreach ($Name in @("b3", "B3")) {
    $Launcher = Join-Path $BinDir "$Name.cmd"
    @"
@echo off
"$Python" "$B3Dir\b3.py" %*
"@ | Set-Content -Path $Launcher -Encoding ASCII
    Write-Host "Launcher installed: $Launcher"
}

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($UserPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$UserPath;$BinDir", "User")
    $env:Path = "$env:Path;$BinDir"
    Write-Host "Added $BinDir to your user PATH."
}

Write-Host "Running B3 self-check..."
& $Python (Join-Path $B3Dir "b3.py") --check

Write-Host ""
Write-Host "B3 is installed."
Write-Host "Open a new terminal and type B3."
Write-Host "First run goes straight into setup, then the chat screen."
