<#
.SYNOPSIS
Build and verify Capy's native components with the pinned, locally cached crates.
#>
[CmdletBinding()]
param([switch]$VerifyBridges)
$ErrorActionPreference = 'Stop'

$cargo = Get-Command cargo.exe -ErrorAction SilentlyContinue
if ($cargo) {
    $cargoExe = $cargo.Source
} else {
    $cargoExe = Join-Path $env:USERPROFILE '.cargo\bin\cargo.exe'
}
if (-not (Test-Path -LiteralPath $cargoExe -PathType Leaf)) {
    throw 'Install the Rust build toolchain before building Capy.'
}
Push-Location $PSScriptRoot
try {
    & $cargoExe test --workspace --locked --offline
    if ($LASTEXITCODE -ne 0) { throw "Native verification failed ($LASTEXITCODE)." }
    & $cargoExe build --workspace --release --locked --offline
    if ($LASTEXITCODE -ne 0) { throw "Native release build failed ($LASTEXITCODE)." }
    if ($VerifyBridges) {
        $install = Split-Path -Parent $PSScriptRoot
        $python = Join-Path $install 'venv\Scripts\python.exe'
        $release = Join-Path $PSScriptRoot 'target\release'
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'The compatibility checks require the Capy development Python environment.' }
        function Invoke-Fixture([string]$Script, [string[]]$FixtureArgs) {
            & $python -B (Join-Path $install $Script) @FixtureArgs
            if ($LASTEXITCODE -ne 0) { throw "Release compatibility test failed ($LASTEXITCODE): $Script" }
        }
        Invoke-Fixture 'native\history\tests\interop.py' @((Join-Path $release 'capy_history.dll'))
        Invoke-Fixture 'native\history\tests\installed_history_http.py' @($release)
        Invoke-Fixture 'native\clipboard\tests\bridge.py' @('candidate')
        Invoke-Fixture 'native\clipboard\tests\installed_clips_http.py'
        Invoke-Fixture 'native\clipboard\tests\installed_clips_writes.py'
        Invoke-Fixture 'native\hub\tests\memory_interop.py' @((Join-Path $release 'capy-hub.exe'))
        Invoke-Fixture 'native\shield\tests\full_text_vectors.py' @('--check')
        Invoke-Fixture 'native\shield\tests\test_text_bridge.py'
        Invoke-Fixture 'native\session\tests\test_launcher.py'
        Invoke-Fixture 'qualification\native_vision\compare.py'
    }
    Write-Output "Verified release artifacts are in $(Join-Path $PSScriptRoot 'target\release')."
} finally {
    Pop-Location
}
