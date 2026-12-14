# B3 installer for Windows (PowerShell).
# After this one-time install, open a new terminal and type B3.
# Options: -Setup -SkipSetup -NoCompletions -Repair -Uninstall -Yes (-NonInteractive)
param(
    [switch]$Setup, [switch]$SkipSetup, [switch]$NoCompletions,
    [switch]$Repair, [switch]$Uninstall, [Alias("NonInteractive")][switch]$Yes
)
$ErrorActionPreference = "Stop"
$scriptPath = $MyInvocation.MyCommand.Path
$B3Dir = if ($scriptPath) { Split-Path -Parent $scriptPath } else { $null }
# Do not Set-Location: bootstrap calls this with &, and the caller's directory must not change.
if (-not $env:USERPROFILE) { throw "USERPROFILE is not set; cannot install B3 launchers." }
$BinDir = Join-Path $env:USERPROFILE ".local\bin"
$Marker = "# B3 completion (added by B3 installer)"
Write-Host "Detected device: Windows terminal ($env:PROCESSOR_ARCHITECTURE)"
if (-not $Uninstall -and (-not $B3Dir -or -not (Test-Path (Join-Path $B3Dir "b3.py")))) {
    # Piped (irm | iex) there is no clone here; a launcher would point
    # at a b3.py that does not exist. Use the bootstrap one-liner.
    Write-Host "No B3 clone found (b3.py is missing). Use the one-line installer:"
    Write-Host "  irm https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.ps1 | iex"
    throw "No B3 clone found; run the bootstrap one-liner instead."
}

if ($Uninstall) {
    foreach ($name in @("B3.cmd", "b3.cmd")) {
        $launcherPath = Join-Path $BinDir $name
        if ((Test-Path $launcherPath) -and ((Get-Content $launcherPath -Raw -ErrorAction SilentlyContinue) -match "b3\.py")) { Remove-Item $launcherPath -Force -ErrorAction SilentlyContinue }
        elseif (Test-Path $launcherPath) { Write-Host "Kept $launcherPath (not a B3 launcher)" }
    }
    if (Test-Path $PROFILE) {
        $kept = @(); $skipNext = $false
        foreach ($line in Get-Content $PROFILE) {
            if ($skipNext) { $skipNext = $false; continue }
            if ($line -eq $Marker) { $skipNext = $true; continue }
            $kept += $line
        }
        # UTF8, not the PS5.1 ASCII default: never mangle a profile
        # containing non-ASCII characters on uninstall.
        Set-Content -Path $PROFILE -Value $kept -Encoding UTF8
    }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User"); if ($userPath) { $keptPath = @($userPath -split ";" | Where-Object { $_ -and $_.TrimEnd("\") -ine $BinDir.TrimEnd("\") }); [Environment]::SetEnvironmentVariable("Path", ($keptPath -join ";"), "User") }; Write-Host "B3 launchers, PATH entry and PowerShell completion removed."
    Write-Host "Your clone ($B3Dir) and B3 data were kept; delete them manually if you want."
    return
}
if ($Repair) { Write-Host "Repairing B3 launchers, PATH and completion..." }

function Find-Python {
    foreach ($candidate in @("py", "python", "python3")) {
        # py without -3 can default to Python 2; the Microsoft Store
        # stub in WindowsApps only opens the Store, so skip it.
        $extra = if ($candidate -eq "py") { @("-3") } else { @() }
        $found = Get-Command $candidate -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found -and $found.Source -notlike "*\Microsoft\WindowsApps\*") {
            try {
                $version = (& $candidate @extra --version 2>$null) -join " "
                if ($version -match "Python 3\.(1[0-9]|[2-9][0-9])") { $exe = & $candidate @extra -c "import sys; print(sys.executable)" 2>$null; if ($exe) { return ($exe | Select-Object -First 1).Trim() }; return $found.Source }
                Write-Host "$candidate is too old ($version); B3 needs Python 3.10+."
            } catch { continue }
        }
    }
    return $null
}
function Refresh-Path {
    # Machine before User (Windows order), and keep session-only
    # entries (venv, tools added by hand) instead of wiping them.
    $entries = @()
    foreach ($scope in @("Machine", "User")) { $entries += @([Environment]::GetEnvironmentVariable("Path", $scope) -split ";" | Where-Object { $_ }) }
    foreach ($entry in @($env:Path -split ";" | Where-Object { $_ })) {
        if (-not ($entries | Where-Object { $_.TrimEnd("\") -ieq $entry.TrimEnd("\") })) { $entries += $entry }
    }
    $env:Path = $entries -join ";"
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
# In a .cmd file %VAR% expands even inside quotes, so double every %
# in the paths. Default encoding, not ASCII, so a non-ASCII user
# name is not mangled into ? characters.
$launcher = "@echo off`r`n`"$( $Python -replace "%", "%%")`" `"$( $B3Dir -replace "%", "%%")\b3.py`" %*`r`n"
foreach ($name in @("B3.cmd", "b3.cmd")) {
    $launcherPath = Join-Path $BinDir $name
    if ((Test-Path $launcherPath) -and ((Get-Content $launcherPath -Raw -ErrorAction SilentlyContinue) -notmatch "b3\.py")) {
        Move-Item $launcherPath "$launcherPath.pre-b3-backup" -Force
        Write-Host "Existing $launcherPath was not B3; backed up to $name.pre-b3-backup"
    }
    Set-Content -Path $launcherPath -Value $launcher -Encoding Default -NoNewline
}
Write-Host "Launchers installed: $BinDir\B3.cmd and $BinDir\b3.cmd"

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
# Trailing-slash and %USERPROFILE% spellings of BinDir already count:
# do not add a duplicate PATH entry for them.
$alreadyOnPath = @($userPath -split ";" | Where-Object { $_ -and ([Environment]::ExpandEnvironmentVariables($_).TrimEnd("\") -ieq $BinDir.TrimEnd("\")) }).Count -gt 0
if (-not $alreadyOnPath) {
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
        $compLine = ". `"$compFile`""
        $profileRaw = Get-Content $PROFILE -Raw -ErrorAction SilentlyContinue
        if ($profileRaw -match [regex]::Escape($Marker) -and $profileRaw -match [regex]::Escape($compLine)) {
            Write-Host "PowerShell completion already enabled."
        } else {
            # Marker with a different line is stale (clone moved): repair.
            $kept = @(); $skipNext = $false
            foreach ($line in Get-Content $PROFILE) {
                if ($skipNext) { $skipNext = $false; continue }
                if ($line -eq $Marker) { $skipNext = $true; continue }
                $kept += $line
            }
            Set-Content -Path $PROFILE -Value $kept -Encoding UTF8
            Add-Content -Path $PROFILE -Value "`n$Marker`n$compLine" -Encoding UTF8
            Write-Host "PowerShell completion enabled in $PROFILE"
        }
        try { . $compFile } catch { Write-Host "Completion will load in new terminals (could not load it now: $($_.Exception.Message))" }
    }
}

Write-Host "Verifying installation..."
& (Join-Path $BinDir "B3.cmd") --no-upgrade --check
$checkFailed = $LASTEXITCODE -ne 0
if (-not $checkFailed) { Write-Host "B3 self-check passed." }
else { Write-Host "Warning: B3 --check reported a problem; run 'B3 doctor' for details." }

$runSetup = $false
if ($Setup) { $runSetup = $true }
elif (-not $SkipSetup -and -not $Yes -and [Environment]::UserInteractive) {
    # Read-Host throws in a -NonInteractive host even though
    # UserInteractive is true; that must not abort the install.
    try { $reply = Read-Host "Run B3 setup now? [Y/n]" } catch { $reply = "n" }
    if ($reply -notin @("n", "N", "no", "NO")) { $runSetup = $true }
}
if ($runSetup) {
    & (Join-Path $BinDir "B3.cmd") --no-upgrade setup
    if ($LASTEXITCODE -ne 0) { Write-Host "Setup did not finish; run 'B3 setup' any time." }
    elseif ($checkFailed) { & (Join-Path $BinDir "B3.cmd") --no-upgrade --check; $checkFailed = $LASTEXITCODE -ne 0 }
}

Write-Host ""
if ($checkFailed) { throw "Launchers/PATH are installed, but the B3 self-check failed; fix the problem above, then run: .\install.ps1 -Repair" }
Write-Host "Done. Open a NEW terminal and just type:  B3"
Write-Host "(Lowercase b3 works too. Repair: .\install.ps1 -Repair  Uninstall: .\install.ps1 -Uninstall)"
