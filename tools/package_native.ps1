<#
.SYNOPSIS
  Package Capy Space's native components (built by native\build.ps1) and the overlay host for a release.

.DESCRIPTION
  Writes dist\capy-native-<arch>.zip and native\release-manifest.json (commit this file: install.ps1 accepts a
  downloaded zip only if every file matches the SHA-256 recorded here). Build first with native\build.ps1, and build
  the overlay with: dotnet build overlay\MyRecallOverlay -c Release -o overlay\bin
#>
param([string]$Version = '0.1.0', [ValidateSet('', 'arm64', 'x64')][string]$Arch = '')
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$HostArch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'x64' }
if (-not $Arch) { $Arch = $HostArch }
# A build for the machine's own architecture lands in target\release; a cross build in target\<triple>\release
# (cargo build --release --target x86_64-pc-windows-gnullvm). The overlay: overlay\bin (native) or overlay\bin-<arch>.
$Triple = @{ arm64 = 'aarch64-pc-windows-gnullvm'; x64 = 'x86_64-pc-windows-gnullvm' }[$Arch]
$Release = if ($Arch -eq $HostArch) { Join-Path $Root 'native\target\release' } else { Join-Path $Root "native\target\$Triple\release" }
$OverlayDir = if ($Arch -eq $HostArch) { Join-Path $Root 'overlay\bin' } else { Join-Path $Root "overlay\bin-$Arch" }
$Machine = @{ arm64 = 0xAA64; x64 = 0x8664 }[$Arch]
function Get-PeMachine([string]$Path) {
    $b = [IO.File]::ReadAllBytes($Path)
    return [BitConverter]::ToUInt16($b, [BitConverter]::ToInt32($b, 0x3c) + 4)
}
$Components = @('capy_audio.dll', 'capy_clipboard.dll', 'capy_find.dll', 'capy_history.dll', 'capy_model.dll', 'capy_pixels.dll',
                'capy_platform.dll', 'capy_runtime.dll', 'capy_send.dll', 'capy_shield.dll', 'capy_storage.dll', 'capy_vision.dll',
                'capy-faces.exe', 'capy-find.exe', 'capy-session-broker.exe', 'capy-speech.exe')
$Stage = Join-Path $env:TEMP "capy-native-$Arch-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Force (Join-Path $Stage 'bin'), (Join-Path $Stage 'overlay\bin') | Out-Null
try {
    foreach ($c in $Components) {
        $src = Join-Path $Release $c
        if (-not (Test-Path $src)) { throw "Missing $c for $Arch in $Release - build it first." }
        if ((Get-PeMachine $src) -ne $Machine) { throw "$c in $Release isn't an $Arch binary." }
        Copy-Item $src (Join-Path $Stage "bin\$c")
    }
    $overlay = $OverlayDir
    if (-not (Test-Path (Join-Path $overlay 'MyRecallOverlay.exe'))) { throw "Missing the $Arch overlay build ($overlay\MyRecallOverlay.exe)." }
    if ((Get-PeMachine (Join-Path $overlay 'MyRecallOverlay.exe')) -ne $Machine) { throw "The overlay in $overlay isn't an $Arch build." }
    Get-ChildItem $overlay -Recurse -File | Where-Object { $_.Extension -notin '.pdb', '.xml' } | ForEach-Object {
        $rel = $_.FullName.Substring($overlay.Length + 1)
        $dst = Join-Path $Stage "overlay\bin\$rel"
        New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
        Copy-Item $_.FullName $dst
    }
    $files = [ordered]@{}
    Get-ChildItem $Stage -Recurse -File | Sort-Object FullName | ForEach-Object {
        $files[$_.FullName.Substring($Stage.Length + 1).Replace('\', '/')] = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    }
    $git = if (Get-Command git -ErrorAction SilentlyContinue) { 'git' } else { Join-Path $env:ProgramFiles 'Git\cmd\git.exe' }   # Git is often not on PATH
    $commit = (& $git -C $Root rev-parse --short HEAD)
    $manifestPath = Join-Path $Root 'native\release-manifest.json'
    $manifest = [ordered]@{}   # (no -AsHashtable: Windows PowerShell 5.1 lacks it)
    if (Test-Path $manifestPath) { (Get-Content $manifestPath -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $manifest[$_.Name] = $_.Value } }
    $manifest['version'] = $Version
    $manifest[$Arch] = [ordered]@{ built_from = $commit; asset = "capy-native-$Arch.zip"; files = $files }
    [IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 5))
    $dist = Join-Path $Root 'dist'
    New-Item -ItemType Directory -Force $dist | Out-Null
    $zip = Join-Path $dist "capy-native-$Arch.zip"
    Remove-Item $zip -ErrorAction SilentlyContinue
    Compress-Archive -Path (Join-Path $Stage '*') -DestinationPath $zip
    "Packaged $($files.Count) files for $Arch (from $commit): $zip ($([math]::Round((Get-Item $zip).Length / 1MB, 1)) MB)"
    "Manifest: $manifestPath - commit it so installers can verify the download."
} finally {
    Remove-Item $Stage -Recurse -Force -ErrorAction SilentlyContinue
}
