# B3 developer check for Windows (PowerShell).
#
# Runs the same three steps a contributor should pass before committing:
#   1. compile every Python file
#   2. run the unit tests (network is mocked, no API key needed)
#   3. run B3's own self-check
#
# Usage, from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\check.ps1
#
# Exits non-zero at the first failing step.

$ErrorActionPreference = "Stop"

# Always run from the repository root, wherever this script was called from.
Set-Location (Split-Path -Parent $PSScriptRoot)

# Prefer the Python launcher (py -3), then python, then python3.
$Python = $null
$PythonArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $Python = "py"
    $PythonArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Python = "python"
} elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
    $Python = "python3"
} else {
    Write-Error "check.ps1: Python 3.10 or newer was not found on PATH."
    exit 1
}

function Invoke-Step {
    param([string]$Name, [string[]]$Arguments)
    Write-Host "== $Name =="
    & $Python @PythonArgs @Arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Error "check.ps1: step failed: $Name (exit code $LASTEXITCODE)"
        exit $LASTEXITCODE
    }
}

Invoke-Step "Python" @("--version")
Invoke-Step "Compile" @("-m", "compileall", "-q", "b3.py", "b3_agent", "tests")
Invoke-Step "Unit tests" @("-m", "unittest", "discover", "-s", "tests", "-v")
Invoke-Step "B3 self-check" @("b3.py", "--check")

Write-Host "All B3 checks passed."
