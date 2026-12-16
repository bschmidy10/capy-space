<#
.SYNOPSIS
  Update Capy Space's code from your update source, safely.

.DESCRIPTION
  The update source is a git URL or folder you trust (config.json "update_source", or -Source). Nothing is fetched
  from anywhere else. Steps:
    1. fetch the source's newest release tag (vMAJOR.MINOR.PATCH, the same tags the Mac app ships from) and show
       what's new (nothing changes yet). Set config.json "update_channel" to "main" to follow main instead.
    2. ask before applying (or -Yes)
    3. remember the current version (git tag capy-before-update-<time>)
    4. fast-forward to the new code; reinstall Python packages only if requirements.txt changed
    5. compile-check every app file; if anything fails, go straight back to the remembered version
    6. restart Capy Space
  Your data, settings, models and Python environment are never part of the code, so they're untouched.
  -Check only reports whether an update is available (used by Capy's daily check). -Rollback returns to the version
  before the last update.
#>
param([string]$Source, [switch]$Check, [switch]$Yes, [switch]$Rollback,
      [string]$AppRoot, [switch]$NoRestart)  # (the last two are for testing on a copy)
$ErrorActionPreference = 'Stop'
$Root = if ($AppRoot) { $AppRoot } else { Join-Path $env:LOCALAPPDATA 'MyRecall' }
$Ctl = Join-Path $env:LOCALAPPDATA 'MyRecall\myrecall.ps1'
function Restart-Capy([string]$what) { if (-not $NoRestart) { & $Ctl $what | Out-Null } }
$Git = Join-Path $env:ProgramFiles 'Git\cmd\git.exe'
if (-not (Test-Path $Git)) { $Git = (Get-Command git -ErrorAction SilentlyContinue).Source }
if (-not $Git) { throw "Git is needed for updates: winget install Git.Git" }
function G { & $Git -C $Root @args; if ($LASTEXITCODE) { throw "git $($args -join ' ') failed" } }

if ($Rollback) {
    $tag = (& $Git -C $Root tag --list 'capy-before-update-*' --sort=-creatordate | Select-Object -First 1)
    if (-not $tag) { "No earlier version to go back to."; exit 0 }
    Restart-Capy stop
    G reset --hard $tag
    "Back on the version from before the last update ($tag)."
    Restart-Capy start
    exit 0
}

$cfg = Get-Content (Join-Path $Root 'config.json') -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
if (-not $Source) {
    $cfg = Get-Content (Join-Path $Root 'config.json') -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
    $Source = $cfg.update_source
}
if (-not $Source) {  # a copy cloned from the public repository updates from it unless told otherwise
    $origin = (& $Git -C $Root remote get-url origin 2>$null)
    if (($origin -replace '\.git$', '') -eq 'https://github.com/bschmidy10/capy-space') { $Source = $origin }
}
if (-not $Source) { if ($Check) { '{"available": false, "reason": "no update source set"}' } else { "No update source set (config.json: update_source)." }; exit 0 }

$dirty = & $Git -C $Root status --porcelain --untracked-files=no
if ($dirty -and -not $Check) { throw "There are local code changes; commit or undo them before updating." }

$channel = if ($cfg -and $cfg.update_channel -eq 'main') { 'main' } else { 'release' }
if ($channel -eq 'main') {
    G fetch --quiet --tags $Source main
    $new = (& $Git -C $Root rev-parse FETCH_HEAD).Trim()
    $release = $null
} else {
    # Releases are tagged once their signed build passes; take the highest stable version tag.
    G fetch --quiet --tags $Source
    $release = @(& $Git -C $Root tag --list 'v*' --sort=-v:refname | Where-Object { $_ -match '^v\d+\.\d+\.\d+$' }) | Select-Object -First 1
    if (-not $release) { if ($Check) { '{"available": false, "reason": "no release tag yet"}' } else { "No release has been published yet." }; exit 0 }
    $new = (& $Git -C $Root rev-parse "$release^{commit}").Trim()
}
$cur = (& $Git -C $Root rev-parse HEAD).Trim()
$ahead = [int](& $Git -C $Root rev-list --count "$cur..$new")
$behind = [int](& $Git -C $Root rev-list --count "$new..$cur")
if ($Check) {
    $subj = @(& $Git -C $Root log --format=%s "$cur..$new" | Select-Object -First 5)
    @{available = ($ahead -gt 0 -and $behind -eq 0); new = $ahead; diverged = ($behind -gt 0); changes = $subj; version = $release} | ConvertTo-Json -Compress
    exit 0
}
if ($ahead -eq 0) { "Capy Space is up to date."; exit 0 }
if ($behind -gt 0) { throw "This copy has changes the update source doesn't have ($behind commit(s)); not overwriting them." }

"$ahead new change(s):"
& $Git -C $Root log --format="  - %s (%cr)" "$cur..$new"
if (-not $Yes) {
    $a = Read-Host "Apply this update now? Capy Space restarts for about half a minute. [y/N]"
    if ($a -notmatch '^(y|yes)$') { "Not updated."; exit 0 }
}

$tag = "capy-before-update-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
G tag $tag $cur
$reqChanged = [bool](& $Git -C $Root diff --name-only $cur $new -- requirements.txt)
Restart-Capy stop
try {
    G merge --ff-only --quiet $new
    $py = Join-Path $env:LOCALAPPDATA 'MyRecall\venv\Scripts\python.exe'
    if ($reqChanged) { "Python packages changed: installing…"; & $py -m pip install -q -r (Join-Path $Root 'requirements.txt') }
    "Checking the new code compiles…"
    & $py -m py_compile (Get-ChildItem (Join-Path $Root 'app') -Filter *.py).FullName
    if ($LASTEXITCODE) { throw "the new code doesn't compile" }
} catch {
    "Update failed ($($_.Exception.Message)): going back to the previous version."
    & $Git -C $Root reset --hard --quiet $tag
    & $Git -C $Root tag -d $tag | Out-Null  # -Rollback should mean "before the last update that worked"
    Restart-Capy start
    exit 1
}
Restart-Capy start
if ($release) { "Updated to Capy Space $release. (Undo with: update.ps1 -Rollback)" } else { "Updated to the latest version. (Undo with: update.ps1 -Rollback)" }
