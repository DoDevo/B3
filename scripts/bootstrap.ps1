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
# A leading dash would be parsed as a git option (checkout -f would
# discard local work), never as a branch/commit/repo name.
foreach ($pair in @(@("branch", $Branch), @("commit", $Commit), @("repo", $Repo))) {
    if ($pair[1] -and $pair[1].StartsWith("-")) { throw "Invalid B3 $($pair[0]) '$($pair[1])'" }
}
if (-not $Branch -or -not $Repo -or -not $Dest) { throw "B3 branch, repo and destination must not be empty." }

Write-Host "B3 one-line installer"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "Git not found. Installing Git with winget..."
        winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
        # Machine before User (Windows order); keep session-only entries.
        $entries = @()
        foreach ($scope in @("Machine", "User")) { $entries += @([Environment]::GetEnvironmentVariable("Path", $scope) -split ";" | Where-Object { $_ }) }
        foreach ($entry in @($env:Path -split ";" | Where-Object { $_ })) { if (-not ($entries | Where-Object { $_.TrimEnd("\") -ieq $entry.TrimEnd("\") })) { $entries += $entry } }
        $env:Path = $entries -join ";"
    }
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Git still not found. Install Git from https://git-scm.com, open a new PowerShell, then run the one-liner again."
    throw "B3 bootstrap failed (see message above)"
}

if (Test-Path (Join-Path $Dest ".git")) {
    if (-not (Test-Path (Join-Path $Dest "b3.py")) -or -not (Test-Path (Join-Path $Dest "install.ps1"))) {
        Write-Host "$Dest is a git repository but not a B3 clone; refusing to update it. Move it aside, or set B3_DIR to another folder, then re-run."
        throw "B3 bootstrap failed (see message above)"
    }
    Write-Host "Updating existing B3 clone in $Dest..."
    if ($Uninstall) { Write-Host "Not updating the clone before uninstall." }
    elseif ($Commit) { git -C $Dest fetch origin $Commit; if ($LASTEXITCODE -ne 0) { git -C $Dest fetch origin } }
    else {
        git -C $Dest fetch origin $Branch
        if ($LASTEXITCODE -ne 0) { Write-Host "Could not fetch (offline?); installing from the existing clone as-is." }
        elseif (git -C $Dest status --porcelain --untracked-files=no) { Write-Host "Local changes in $Dest; skipping update so nothing is overwritten." }
        else {
            git -C $Dest checkout $Branch
            # Never pull after a failed checkout: that would fast-forward
            # whatever branch happens to be checked out instead.
            if ($LASTEXITCODE -ne 0) { Write-Host "Could not switch to $Branch; skipping update, installing as-is." }
            else { git -C $Dest pull --ff-only origin $Branch; if ($LASTEXITCODE -ne 0) { Write-Host "Could not fast-forward; installing from the existing clone as-is." } }
        }
    }
} elseif ((Test-Path $Dest) -and -not (Get-ChildItem $Dest -Force -ErrorAction SilentlyContinue)) {
    Write-Host "Cloning B3 into $Dest..."
    git clone --branch $Branch -- $Repo $Dest
    if ($LASTEXITCODE -ne 0) { Write-Host "Clone failed. Check your connection and try again."; throw "B3 bootstrap failed (see message above)" }
} elseif (Test-Path $Dest) {
    Write-Host "$Dest already exists but is not a B3 clone. Move it aside, or set `$env:B3_DIR to another folder, then re-run."
    throw "B3 bootstrap failed (see message above)"
} else {
    Write-Host "Cloning B3 into $Dest..."
    git clone --branch $Branch -- $Repo $Dest
    if ($LASTEXITCODE -ne 0) { Write-Host "Clone failed. Check your connection and try again."; throw "B3 bootstrap failed (see message above)" }
}

if ($Commit -and -not $Uninstall) {
    git -C $Dest fetch origin $Commit; if ($LASTEXITCODE -ne 0) { git -C $Dest fetch origin }
    git -C $Dest checkout --detach $Commit
    if ($LASTEXITCODE -ne 0) { throw "Could not check out commit $Commit in $Dest; nothing was installed." }
}
& (Join-Path $Dest "install.ps1") -Setup:$Setup -SkipSetup:$SkipSetup -NoCompletions:$NoCompletions -Repair:$Repair -Uninstall:$Uninstall -Yes:$Yes
