# B3 installer for Windows (PowerShell).
# Detects Python, installs it with winget if missing, creates a `b3`
# command, adds it to your user PATH, and runs the self-check.
# B3 itself needs no dependencies: Python standard library only.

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

$Launcher = Join-Path $BinDir "b3.cmd"
@"
@echo off
"$Python" "$B3Dir\b3.py" %*
"@ | Set-Content -Path $Launcher -Encoding ASCII
Write-Host "Launcher installed: $Launcher"

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($UserPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable(
        "Path", "$UserPath;$BinDir", "User")
    $env:Path = "$env:Path;$BinDir"
    Write-Host "Added $BinDir to your user PATH (new terminals will see it)."
}

Write-Host "Running B3 self-check..."
& $Python (Join-Path $B3Dir "b3.py") --check

Write-Host ""
Write-Host "B3 is installed. Next steps:"
Write-Host "  1. Get a free API key: https://openrouter.ai/keys"
Write-Host "     (or use any custom OpenAI-compatible API base URL)"
Write-Host "  2. Open a new terminal and run: b3"
Write-Host "     First run asks for your API base URL, key, and model."
