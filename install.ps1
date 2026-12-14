# B3 installer for Windows (PowerShell).
# After this one-time install, open a new terminal and type B3.
# Options: -Setup -SkipSetup -NoCompletions -Repair -Uninstall -Yes (-NonInteractive)
param(
    [switch]$Setup, [switch]$SkipSetup, [switch]$NoCompletions,
    [switch]$Repair, [switch]$Uninstall, [Alias("NonInteractive")][switch]$Yes
)
$ErrorActionPreference = "Stop"
$B3Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
# Do not Set-Location: bootstrap calls this with &, and the caller's directory must not change.
$BinDir = Join-Path $env:USERPROFILE ".local\bin"
$Marker = "# B3 completion (added by B3 installer)"
Write-Host "Detected device: Windows terminal ($env:PROCESSOR_ARCHITECTURE)"

if ($Uninstall) {
    Remove-Item (Join-Path $BinDir "B3.cmd"), (Join-Path $BinDir "b3.cmd") -Force -ErrorAction SilentlyContinue
    if (Test-Path $PROFILE) {
        $kept = @(); $skipNext = $false
        foreach ($line in Get-Content $PROFILE) {
            if ($skipNext) { $skipNext = $false; continue }
            if ($line -eq $Marker) { $skipNext = $true; continue }
            $kept += $line
        }
        Set-Content -Path $PROFILE -Value $kept
    }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User"); if ($userPath) { $keptPath = @($userPath -split ";" | Where-Object { $_ -and $_.TrimEnd("\") -ine $BinDir.TrimEnd("\") }); [Environment]::SetEnvironmentVariable("Path", ($keptPath -join ";"), "User") }; Write-Host "B3 launchers, PATH entry and PowerShell completion removed."
    Write-Host "Your clone ($B3Dir) and B3 data were kept; delete them manually if you want."
    return
}
if ($Repair) { Write-Host "Repairing B3 launchers, PATH and completion..." }

function Find-Python {
    foreach ($candidate in @("py", "python", "python3")) {
        $found = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($found) {
            try {
                $version = & $candidate --version 2>$null
                if ($version -match "Python 3\.(1[0-9]|[2-9][0-9])") { $exe = & $candidate -c "import sys; print(sys.executable)" 2>$null; if ($exe) { return $exe.Trim() }; return $candidate }
                Write-Host "$candidate is too old ($version); B3 needs Python 3.10+."
            } catch { continue }
        }
    }
    return $null
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" +
        [Environment]::GetEnvironmentVariable("Path", "Machine")
}
function Install-WithWinget($Id, $Label) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "$Label not found. Installing $Label with winget ($Id)..."
        winget install -e --id $Id --accept-source-agreements --accept-package-agreements; if ($LASTEXITCODE -ne 0) { Write-Host "winget failed to install $Label (exit $LASTEXITCODE)."; return $false }
        Refresh-Path
        return $true
    }
    Write-Host "winget is not available, so $Label cannot be installed automatically."
    return $false
}

$Python = Find-Python
if (-not $Python) {
    Install-WithWinget "Python.Python.3.12" "Python 3.10+" | Out-Null
    $Python = Find-Python
    if (-not $Python) {
        Write-Host "Python 3.10+ still not found. Install it from https://www.python.org/downloads/"
        Write-Host "(tick 'Add python.exe to PATH'), open a new terminal, then run this installer again."
        throw "Python 3.10+ not found"
    }
}
Write-Host "Python: $(& $Python --version)"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Install-WithWinget "Git.Git" "Git" | Out-Null
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host "Note: Git still not found. B3 runs, but auto-upgrade needs Git (https://git-scm.com)."
    }
}

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$launcher = "@echo off`r`n`"$Python`" `"$B3Dir\b3.py`" %*`r`n"
Set-Content -Path (Join-Path $BinDir "B3.cmd") -Value $launcher -Encoding ASCII -NoNewline
Set-Content -Path (Join-Path $BinDir "b3.cmd") -Value $launcher -Encoding ASCII -NoNewline
Write-Host "Launchers installed: $BinDir\B3.cmd and $BinDir\b3.cmd"

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $BinDir) {
    $newPath = if ($userPath) { "$userPath;$BinDir" } else { $BinDir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host "Added $BinDir to your user PATH."
} else { Write-Host "$BinDir is already on your user PATH." }
if (($env:Path -split ";") -notcontains $BinDir) { $env:Path = "$env:Path;$BinDir" }

if (-not $NoCompletions) {
    $compFile = Join-Path $B3Dir "scripts\completions\b3.ps1"
    if (Test-Path $compFile) {
        $profileDir = Split-Path -Parent $PROFILE
        if (-not (Test-Path $profileDir)) { New-Item -ItemType Directory -Force -Path $profileDir | Out-Null }
        if (-not (Test-Path $PROFILE)) { New-Item -ItemType File -Force -Path $PROFILE | Out-Null }
        if ((Get-Content $PROFILE -Raw -ErrorAction SilentlyContinue) -notmatch [regex]::Escape($Marker)) {
            Add-Content -Path $PROFILE -Value "`n$Marker`n. `"$compFile`""
            Write-Host "PowerShell completion enabled in $PROFILE"
        } else { Write-Host "PowerShell completion already enabled." }
        . $compFile
    }
}

Write-Host "Verifying installation..."
& (Join-Path $BinDir "B3.cmd") --no-upgrade --check
if ($LASTEXITCODE -eq 0) { Write-Host "B3 self-check passed." }
else { Write-Host "Warning: B3 --check reported a problem; run 'B3 doctor' for details." }

$runSetup = $false
if ($Setup) { $runSetup = $true }
elif (-not $SkipSetup -and -not $Yes -and [Environment]::UserInteractive) {
    $reply = Read-Host "Run B3 setup now? [Y/n]"
    if ($reply -notin @("n", "N", "no", "NO")) { $runSetup = $true }
}
if ($runSetup) {
    & (Join-Path $BinDir "B3.cmd") --no-upgrade setup
    if ($LASTEXITCODE -ne 0) { Write-Host "Setup did not finish; run 'B3 setup' any time." }
}

Write-Host ""
Write-Host "Done. Open a NEW terminal and just type:  B3"
Write-Host "(Lowercase b3 works too. Repair: .\install.ps1 -Repair  Uninstall: .\install.ps1 -Uninstall)"
