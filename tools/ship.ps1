<#
.SYNOPSIS
  Ship Capy Space: test, export the scrubbed public copy, push it, and publish a release when the native components
  changed. Runs in Windows PowerShell 5.1 and PowerShell 7.

.DESCRIPTION
  1. Refuses if this repository has uncommitted changes (only committed work ships).
  2. Runs the Python test suite (and the Rust tests with -Rust).
  3. Exports the public copy with tools\export_public.py (it refuses on any personal identifier or real-looking key)
     and commits it there, with a message listing the private commits since the last ship.
  4. Pushes the public copy.
  5. If native\release-manifest.json differs from what the latest public release was built with (or -Release is
     given): bumps the patch version, packages the native components, tags, pushes, and creates the GitHub release
     with the zip (needs the GitHub CLI signed in; otherwise prints what's left to do).
    -DryRun   do steps 1-3 and show what would be pushed/released, without pushing or releasing
    -Rust     also run the native (Rust) tests
    -Release  force a new release even if the native components didn't change
#>
param([switch]$DryRun, [switch]$Rust, [switch]$Release, [string]$Public = (Join-Path $env:LOCALAPPDATA 'CapySpace-public'))
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$git = if (Get-Command git -ErrorAction SilentlyContinue) { 'git' } else { Join-Path $env:ProgramFiles 'Git\cmd\git.exe' }
$gh = if (Get-Command gh -ErrorAction SilentlyContinue) { 'gh' } else { Join-Path $env:ProgramFiles 'GitHub CLI\gh.exe' }
$py = Join-Path $Root 'venv\Scripts\python.exe'
$State = Join-Path $Root 'data\ship-state.json'
function Step($m) { "== $m" }

if (& $git -C $Root status --porcelain --untracked-files=normal) { throw 'Uncommitted changes in the project: commit them first (only committed work ships).' }
if (-not (Test-Path (Join-Path $Public '.git'))) { throw "The public working copy ($Public) isn't set up." }
$head = (& $git -C $Root rev-parse --short HEAD).Trim()
$state = if (Test-Path $State) { Get-Content $State -Raw | ConvertFrom-Json } else { $null }
$since = if ($state -and $state.shipped_from) { $state.shipped_from } else { $null }
if ($since -eq $head -and -not $Release) { "Nothing new since the last ship ($head)."; exit 0 }

Step 'Python tests'
$env:PYTHONIOENCODING = 'utf-8'
& $py -m unittest discover -s (Join-Path $Root 'tests') -p 'test_*.py' 2>&1 | Select-Object -Last 3
if ($LASTEXITCODE) { throw 'Python tests failed: not shipping.' }
if ($Rust) {
    Step 'Rust tests'
    Push-Location (Join-Path $Root 'native'); try { & cargo test --workspace --locked --offline -q 2>&1 | Select-Object -Last 3; if ($LASTEXITCODE) { throw 'Rust tests failed: not shipping.' } } finally { Pop-Location }
}

Step 'Export (privacy-checked)'
$range = if ($since) { "$since..$head" } else { '-15' }
$subjects = @(& $git -C $Root log --format='- %s' $range | Where-Object { $_ -notmatch 'Co-Authored-By' } | Select-Object -First 30)
$message = "Update from $(Get-Date -Format 'yyyy-MM-dd')`n`n" + ($subjects -join "`n")
& $py (Join-Path $Root 'tools\export_public.py') $Public --commit $message
if ($LASTEXITCODE) { throw 'Export refused (see above): nothing shipped.' }

$manifest = Get-Content (Join-Path $Root 'native\release-manifest.json') -Raw | ConvertFrom-Json
$latestTag = (& $git -C $Public tag --list 'v*' --sort=-v:refname | Select-Object -First 1)
$releasedManifest = if ($latestTag) { (& $git -C $Public show "${latestTag}:native/release-manifest.json" 2>$null) -join "`n" } else { '' }
$nativeChanged = $false
if ($releasedManifest) {  # any architecture added or changed since the last release
    $was = $releasedManifest | ConvertFrom-Json
    foreach ($a in 'arm64', 'x64') { if (($was.$a.files | ConvertTo-Json -Compress) -ne ($manifest.$a.files | ConvertTo-Json -Compress)) { $nativeChanged = $true } }
}
$doRelease = $Release -or $nativeChanged -or -not $latestTag

if ($DryRun) {
    Step 'Dry run: would push'
    & $git -C $Public log --oneline -3
    "release: $(if ($doRelease) { "yes (native components $(if ($nativeChanged) { 'changed' } else { 'unchanged' }))" } else { 'no (native components unchanged)' })"
    "Undo the local export commit with: git -C `"$Public`" reset --hard HEAD~1"
    exit 0
}

Step 'Push'
& $git -C $Public push -q origin main
if ($LASTEXITCODE) { throw 'Push failed.' }

if ($doRelease) {
    Step 'Release'
    $v = [version]$manifest.version
    if ($latestTag) {
        $released = [version]$latestTag.TrimStart('v')
        if ($v -le $released) { $v = [version]::new($released.Major, $released.Minor, $released.Build + 1) }
    }
    $zips = @()
    foreach ($a in 'arm64', 'x64') {  # every architecture that has a build; arm64 (this PC) is required
        $triple = @{ arm64 = 'aarch64-pc-windows-gnullvm'; x64 = 'x86_64-pc-windows-gnullvm' }[$a]
        $built = (Test-Path (Join-Path $Root "native\target\$triple\release\capy_model.dll")) -or
                 ($a -eq 'arm64' -and (Test-Path (Join-Path $Root 'native\target\release\capy_model.dll')))
        if (-not $built) { if ($a -eq 'arm64') { throw 'No ARM64 native build.' } else { "  (no $a native build: releasing without it)"; continue } }
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'tools\package_native.ps1') -Version "$v" -Arch $a
        if ($LASTEXITCODE) { throw "Packaging $a failed." }
        $zips += Join-Path $Root "dist\capy-native-$a.zip"
    }
    "The manifest changed with the new version: committing it, then shipping that commit."
    & $git -C $Root commit -q -m "Release v$v native manifest" -- native/release-manifest.json
    & $py (Join-Path $Root 'tools\export_public.py') $Public --commit "Capy Space v$v"
    & $git -C $Public tag -a "v$v" -m "Capy Space v$v"
    & $git -C $Public push -q origin main "v$v"
    $repo = ((& $git -C $Public remote get-url origin) -replace '^https://github\.com/', '' -replace '\.git$', '')
    $names = ($zips | ForEach-Object { Split-Path $_ -Leaf }) -join ', '
    if ((Test-Path $gh) -or (Get-Command gh -ErrorAction SilentlyContinue)) {
        & $gh release create "v$v" @zips --repo $repo --title "Capy Space v$v" --notes ("Changes:`n" + ($subjects -join "`n") + "`n`nInstall: see the README. Native components: $names (verified against native/release-manifest.json).")
        if ($LASTEXITCODE) { throw 'Creating the GitHub release failed.' }
    } else {
        "GitHub CLI not found: create release v$v on github.com and attach $names"
    }
}
$head = (& $git -C $Root rev-parse --short HEAD).Trim()
[IO.File]::WriteAllText($State, (@{ shipped_from = $head; at = (Get-Date).ToString('s') } | ConvertTo-Json -Compress))
"Shipped $head to github.com/bschmidy10/capy-space."
