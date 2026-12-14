# B3 one-line installer for Windows PowerShell:
#   irm https://raw.githubusercontent.com/DoDevo/B3/main/scripts/bootstrap.ps1 | iex
# Clones (or updates) B3 into $HOME\B3, then runs install.ps1.
# Overrides: $env:B3_DIR, $env:B3_BRANCH, $env:B3_REPO, $env:B3_SKIP_SETUP=1
param([switch]$Setup, [switch]$SkipSetup, [switch]$NoCompletions, [switch]$Repair, [switch]$Uninstall, [Alias("NonInteractive")][switch]$Yes, [string]$Branch, [string]$Dir, [string]$Commit)
$ErrorActionPreference = "Stop"
$Repo = if ($env:B3_REPO) { $env:B3_REPO } else { "https://github.com/DoDevo/B3.git" }
$Branch = if ($Branch) { $Branch } elseif ($env:B3_BRANCH) { $env:B3_BRANCH } else { "main" }; if (-not $Commit -and $env:B3_COMMIT) { $Commit = $env:B3_COMMIT }
$Dest = if ($Dir) { $Dir } elseif ($env:B3_DIR) { $env:B3_DIR } else { Join-Path $HOME "B3" }
if ($env:B3_SKIP_SETUP -eq "1") { $SkipSetup = $true }

Write-Host "B3 one-line installer"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "Git not found. Installing Git with winget..."
        winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
    }
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Git still not found. Install Git from https://git-scm.com, open a new PowerShell, then run the one-liner again."
    throw "B3 bootstrap failed (see message above)"
}

if (Test-Path (Join-Path $Dest ".git")) {
    Write-Host "Updating existing B3 clone in $Dest..."
    git -C $Dest fetch origin $Branch
    git -C $Dest checkout $Branch
    git -C $Dest pull --ff-only origin $Branch
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not fast-forward; installing from the existing clone as-is." }
} elseif (Test-Path $Dest) {
    Write-Host "$Dest already exists but is not a B3 clone. Move it aside, or set `$env:B3_DIR to another folder, then re-run."
    throw "B3 bootstrap failed (see message above)"
} else {
    Write-Host "Cloning B3 into $Dest..."
    git clone --branch $Branch $Repo $Dest
    if ($LASTEXITCODE -ne 0) { Write-Host "Clone failed. Check your connection and try again."; throw "B3 bootstrap failed (see message above)" }
}

if ($Commit) { git -C $Dest fetch origin $Commit; git -C $Dest checkout --detach $Commit }
& (Join-Path $Dest "install.ps1") -Setup:$Setup -SkipSetup:$SkipSetup -NoCompletions:$NoCompletions -Repair:$Repair -Uninstall:$Uninstall -Yes:$Yes
