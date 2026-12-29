<#
.SYNOPSIS
  Install, repair or check Capy Space on this PC (Snapdragon/ARM64 or Intel/AMD x64).

.DESCRIPTION
  Recreates the Python environment from requirements.txt, makes sure Capy's model engine and models are present,
  then turns on autostart, Start menu entries, Explorer menus and capy: links and starts Capy Space.
  Nothing is downloaded without asking first (each download shows its source and size), and your data and settings
  are never touched.
    -Check    only report what's installed and what's missing; change nothing
    -Clean    rebuild the Python environment from scratch
    -Yes      answer yes to the download questions (for unattended setups you trust)
    -NativeZip  install the native components from this zip (path or URL) instead of the GitHub release
    -NoRegister skip autostart, Start menu, Explorer menu and capy: link registration (portable or test installs)
    -NoOptional skip the optional photo search model
    -InstallPrerequisites use WinGet to install missing Python 3.11 and .NET 9 Desktop after explicit opt-in
#>
param([switch]$Clean, [switch]$Check, [switch]$Yes, [string]$NativeZip, [switch]$NoRegister, [switch]$NoOptional, [switch]$InstallPrerequisites)
$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:LOCALAPPDATA 'MyRecall'
$Venv = Join-Path $Root 'venv'
$Py   = Join-Path $Venv 'Scripts\python.exe'
$Bin  = Join-Path $Root 'bin'
$Models = Join-Path $Root 'models'
$Arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'x64' }
$Snapdragon = [bool](Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPClass -eq 'ComputeAccelerator' -and $_.Name -match 'Hexagon|Snapdragon' })
$Report = [ordered]@{}

function Ask([string]$what) {
    if ($Yes) { return $true }
    return (Read-Host "$what [y/N]") -match '^(y|yes)$'
}
function Get-Size([string]$url) {
    try { $r = Invoke-WebRequest $url -Method Head -MaximumRedirection 5 -UseBasicParsing -Headers @{ 'User-Agent' = 'capy-installer' }
          return [math]::Round([int64]$r.Headers['Content-Length'][0] / 1MB) } catch { return '?' }
}
function Get-File([string]$url, [string]$dest, [string]$label) {
    $mb = Get-Size $url
    if (-not (Ask "Download $label ($mb MB) from $url ?")) { Write-Host "  skipped $label"; return $false }  # (not output: it would make the answer true)
    Write-Host "  downloading $label ($mb MB)…"
    curl.exe -L --fail -s -S -A 'capy-installer' -o "$dest.part" $url
    if ($LASTEXITCODE) { throw "download failed: $url" }
    Move-Item "$dest.part" $dest -Force
    return $true
}

# An installer build records the release it came from (a git install finds it from its origin instead).
$ReleaseInfo = $null
$ReleasePath = Join-Path $Root 'capy-release.json'
if (Test-Path $ReleasePath) { $ReleaseInfo = Get-Content $ReleasePath -Raw | ConvertFrom-Json }

"Capy Space installer · $Arch · " + $(if ($Snapdragon) { 'Snapdragon NPU found' } else { 'no Snapdragon NPU' })

# --- Python -------------------------------------------------------------------------------------------------------
function Find-CapyPython {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')
        (Join-Path $env:ProgramFiles 'Python311\python.exe')
        (Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
    )
    foreach ($candidate in $candidates) {
        if (-not $candidate -or $candidate -like '*\WindowsApps\*' -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $version = & $candidate -c "import sys,struct; print('%d.%d-%d' % (*sys.version_info[:2], struct.calcsize('P')*8))" 2>$null
        if ($LASTEXITCODE -eq 0 -and $version -eq '3.11-64') { return $candidate }
    }
}
function Test-CapyDesktopRuntime {
    $exe = Join-Path $env:ProgramFiles 'dotnet\dotnet.exe'
    if (-not (Test-Path -LiteralPath $exe)) { $exe = (Get-Command dotnet.exe -ErrorAction SilentlyContinue).Source }
    if ($exe) { return [bool]((& $exe --list-runtimes) -match '^Microsoft\.WindowsDesktop\.App 9\.') }
    return $false
}
function Install-CapyPrerequisite([string]$Package) {
    if (-not (Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        throw "Install App Installer or install $Package manually, then rerun setup."
    }
    & winget.exe install --id $Package --exact --source winget --interactive | Out-Host
    if ($LASTEXITCODE) { throw "WinGet could not install $Package. Install it manually, then rerun setup." }
}
$sysPy = Find-CapyPython
if ($InstallPrerequisites -and -not $Check -and -not $sysPy) {
    Install-CapyPrerequisite 'Python.Python.3.11'
    $sysPy = Find-CapyPython
}
$pyInfo = if ($sysPy) { & $sysPy -c "import platform,sys;print(platform.machine(), '%d.%d' % sys.version_info[:2])" } else { $null }
$Report['python'] = if ($pyInfo) { "$pyInfo ($sysPy)" } else { "missing: winget install Python.Python.3.11" }
$Report['environment'] = if (Test-Path $Py) { "ok ($Venv)" } else { 'missing (created by the installer)' }

# --- model engine ---------------------------------------------------------------------------------------------------
$geniex = Join-Path $env:LOCALAPPDATA 'GenieX CLI\geniex.exe'
# --- native components (prebuilt per release; every file must match native\release-manifest.json) ------------
$ManifestPath = Join-Path $Root 'native\release-manifest.json'
$Manifest = if (Test-Path $ManifestPath) { Get-Content $ManifestPath -Raw | ConvertFrom-Json } else { $null }   # (no -AsHashtable: Windows PowerShell 5.1 lacks it)
$NativeSet = if ($Manifest) { $Manifest.$Arch } else { $null }
$NativeFiles = [ordered]@{}
if ($NativeSet) { foreach ($p in $NativeSet.files.PSObject.Properties) { $NativeFiles[$p.Name] = [string]$p.Value } }
function Test-Native {
    if (-not $NativeSet) { return $false }
    foreach ($rel in $NativeFiles.Keys) {
        $f = Join-Path $Root $rel
        if (-not (Test-Path $f) -or (Get-FileHash $f -Algorithm SHA256).Hash.ToLower() -ne $NativeFiles[$rel]) { return $false }
    }
    return $true
}
$Report['native components'] = if (-not $NativeSet) { "no prebuilt set for $Arch yet (build with native\build.ps1)" } elseif (Test-Native) { "ok (v$($Manifest.version))" } else { "missing or out of date (v$($Manifest.version), $($NativeFiles.Count) files)" }
$dotnet = Test-CapyDesktopRuntime
if ($InstallPrerequisites -and -not $Check -and -not $dotnet) {
    Install-CapyPrerequisite 'Microsoft.DotNet.DesktopRuntime.9'
    $dotnet = Test-CapyDesktopRuntime
    if (-not $dotnet) { throw 'Restart setup after .NET 9 Desktop Runtime finishes installing.' }
}
$Report['.NET 9 Desktop Runtime'] = if ($dotnet) { 'ok' } else { 'missing (needed for the full-screen overlay): winget install Microsoft.DotNet.DesktopRuntime.9' }
$Report['NPU engine (GenieX)'] = if (-not $Snapdragon) { 'not needed on this PC' } elseif (Test-Path $geniex) { 'ok' } else { 'missing: install GenieX CLI from Qualcomm AI Hub (geniex.aihub.qualcomm.com)' }
$Report['llama.cpp (CPU)'] = if (Test-Path (Join-Path $Bin 'llama-server.exe')) { 'ok' } else { 'missing' }
$Report['llama.cpp (GPU, Vulkan)'] = if ($Snapdragon) { 'not used on Snapdragon' } elseif (Test-Path (Join-Path $Bin 'llama-vulkan\llama-server.exe')) { 'ok' } else { 'missing (optional, faster on a GPU)' }

# --- models -------------------------------------------------------------------------------------------------------
$cfg = if (Test-Path (Join-Path $Root 'config.json')) { Get-Content (Join-Path $Root 'config.json') -Raw | ConvertFrom-Json } else { $null }
$embed = if ($cfg.embed_model) { Join-Path $Root $cfg.embed_model } else { Join-Path $Models 'embeddinggemma-300M-Q8_0.gguf' }
$Report['search model'] = if (Test-Path $embed) { "ok ($(Split-Path $embed -Leaf))" } else { 'missing' }
# Capy's chat model always lives under one neutral alias, in GenieX's model layout (both engines read it from there)
$ChatDir = Join-Path $env:USERPROFILE '.cache\geniex\models\local\capy-chat-vl'
$chatGguf = if ($cfg.llm_gguf) { $cfg.llm_gguf } else { Join-Path $ChatDir 'capy-chat-Q4_0.gguf' }
$Report['chat model'] = if (Test-Path $chatGguf) { "ok ($(Split-Path $chatGguf -Leaf))" } else { 'missing (Gemma 4 E4B, ~4.9 GB, downloaded by the installer)' }
$PhotoModel = Join-Path $Models 'embeddinggemma-2-Q8_0.gguf'
$PhotoProj = Join-Path $Models 'mmproj-embeddinggemma-2-Q8_0.gguf'
$Report['photo search (optional)'] = if ((Test-Path $PhotoModel) -and (Test-Path $PhotoProj)) { 'ok (EmbeddingGemma 2)' } else { 'not installed (825 MB, optional)' }

if ($Check) {
    $Report.GetEnumerator() | ForEach-Object { "{0,-26} {1}" -f $_.Key, $_.Value }
    exit 0
}

if (-not $sysPy) { throw "Python 3.11 is required: winget install Python.Python.3.11" }
& (Join-Path $Root 'myrecall.ps1') stop 2>$null | Out-Null
if ($Clean -and (Test-Path $Venv)) { "Removing old environment…"; Remove-Item $Venv -Recurse -Force }
if (-not (Test-Path $Py)) { "Creating environment…"; & $sysPy -m venv $Venv }
if (-not (Test-Path $Py)) { throw "Python couldn't create the environment in $Venv." }
"Installing packages (this can take a few minutes)…"
& $Py -m pip install -q --upgrade pip
& $Py -m pip install -q -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE) { throw "Python packages didn't install. Check your connection." }
if ($Arch -eq 'arm64') { & $Py -m pip install -q --no-deps tokenizers  # its optional dependency (pyyaml) has no ARM64 wheel
    if ($LASTEXITCODE) { throw "Python packages didn't install. Check your connection." }
}

New-Item -ItemType Directory -Force $Bin, $Models | Out-Null
if (-not (Test-Path (Join-Path $Bin 'llama-server.exe')) -or (-not $Snapdragon -and -not (Test-Path (Join-Path $Bin 'llama-vulkan\llama-server.exe')))) {
    # Windows builds ship with the numbered (b#####) releases; take the newest one that has them
    $rels = Invoke-RestMethod 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15' -Headers @{ 'User-Agent' = 'capy-installer' }
    $rel = $rels | Where-Object { $_.assets.name -like "*bin-win-cpu-$Arch.zip" } | Select-Object -First 1
    if (-not $rel) { throw "couldn't find a llama.cpp Windows build for $Arch" }
    $want = @(@{ pat = "bin-win-cpu-$Arch.zip"; dir = $Bin; label = "llama.cpp $($rel.tag_name) (CPU, $Arch)" })
    if (-not $Snapdragon) { $want += @{ pat = "bin-win-vulkan-$Arch.zip"; dir = (Join-Path $Bin 'llama-vulkan'); label = "llama.cpp $($rel.tag_name) (Vulkan GPU, $Arch)" } }
    foreach ($w in $want) {
        if (Test-Path (Join-Path $w.dir 'llama-server.exe')) { continue }
        $asset = $rel.assets | Where-Object { $_.name -like "*$($w.pat)" } | Select-Object -First 1
        if (-not $asset) { "  no $($w.pat) in llama.cpp $($rel.tag_name)"; continue }
        $zip = Join-Path $env:TEMP $asset.name
        if (Get-File $asset.browser_download_url $zip $w.label) {
            New-Item -ItemType Directory -Force $w.dir | Out-Null
            Expand-Archive $zip -DestinationPath $w.dir -Force
            Remove-Item $zip
        }
    }
}

if ($NativeSet -and -not (Test-Native)) {
    $src = $NativeZip
    if (-not $src) {  # the GitHub release of the repository this copy was cloned from
        # An installer copy has no .git: asking Git there prints an error, which stops Windows PowerShell 5.1.
        $git = if (Get-Command git -ErrorAction SilentlyContinue) { 'git' } else { Join-Path $env:ProgramFiles 'Git\cmd\git.exe' }   # Git is often not on PATH
        $origin = if ((Test-Path (Join-Path $Root '.git')) -and ($git -eq 'git' -or (Test-Path $git -PathType Leaf))) { (& $git -C $Root remote get-url origin 2>$null) -replace '\.git$', '' } else { $null }
        if ($origin -match '^https://github\.com/[^/]+/[^/]+$') { $src = "$origin/releases/download/v$($Manifest.version)/$($NativeSet.asset)" }
        elseif ($ReleaseInfo -and [string]$ReleaseInfo.repo -match '^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$') {
            $src = "https://github.com/$($ReleaseInfo.repo)/releases/download/v$($Manifest.version)/$($NativeSet.asset)"
        }
    }
    if (-not $src) {
        "  native components: no release to download from; build them with native\build.ps1 and native\stage.ps1"
    } else {
        $zip = if ($src -match '^https://') { Join-Path $env:TEMP $NativeSet.asset } else { $src }
        $got = if ($src -match '^https://') { Get-File $src $zip "native components v$($Manifest.version) ($Arch)" } else { Test-Path $zip }
        if ($got) {
            $unpack = Join-Path $env:TEMP "capy-native-$([guid]::NewGuid().ToString('N'))"
            Expand-Archive $zip -DestinationPath $unpack -Force
            try {
                foreach ($rel in $NativeFiles.Keys) {  # verify everything before installing anything
                    $f = Join-Path $unpack $rel
                    if (-not (Test-Path $f) -or (Get-FileHash $f -Algorithm SHA256).Hash.ToLower() -ne $NativeFiles[$rel]) {
                        throw "Native component $rel doesn't match the release manifest - not installing."
                    }
                }
                foreach ($rel in $NativeFiles.Keys) {
                    $dst = Join-Path $Root $rel
                    New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
                    Copy-Item (Join-Path $unpack $rel) $dst -Force
                }
                "  native components v$($Manifest.version): $($NativeFiles.Count) files verified and installed"
            } finally { Remove-Item $unpack -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }
}
if (-not (Test-Path $embed)) {
    "The search model EmbeddingGemma 300M is provided under Google's Gemma Terms of Use: https://ai.google.dev/gemma/terms"
    if ($Yes -or (Ask 'Do you accept the Gemma Terms of Use for this model?')) {
        Get-File 'https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF/resolve/main/embeddinggemma-300M-Q8_0.gguf' $embed 'search model EmbeddingGemma 300M' | Out-Null
    } else { "  skipped: search by meaning stays off until the model is installed" }
}
if (-not (Test-Path $chatGguf)) {
    # Gemma 4 E4B (Apache-2.0) + its vision projector, saved under Capy's neutral alias with a GenieX manifest
    New-Item -ItemType Directory -Force $ChatDir | Out-Null
    $hf = 'https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/resolve/main'
    $ok = Get-File "$hf/gemma-4-E4B-it-Q4_0.gguf" (Join-Path $ChatDir 'capy-chat-Q4_0.gguf') 'chat model Gemma 4 E4B (Apache-2.0)'
    if ($ok) {
        $ok = Get-File "$hf/mmproj-gemma-4-E4B-it-Q8_0.gguf" (Join-Path $ChatDir 'capy-chat-mmproj-Q8_0.gguf') 'Gemma 4 E4B vision projector'
    }
    if ($ok) {
        $m = Get-Item (Join-Path $ChatDir 'capy-chat-Q4_0.gguf'); $p = Get-Item (Join-Path $ChatDir 'capy-chat-mmproj-Q8_0.gguf')
        $manifest = [ordered]@{ Name = 'local/capy-chat-vl'; ModelName = 'capy-chat-vl'; ModelType = 'vlm'; PluginId = 'llama_cpp'
            ModelFile = @{ Q4_0 = @{ Name = $m.Name; Downloaded = $true; Size = $m.Length } }
            MMProjFile = @{ Name = $p.Name; Downloaded = $true; Size = $p.Length }
            TokenizerFile = @{ Name = ''; Downloaded = $false; Size = 0 }; ExtraFiles = @() }
        [IO.File]::WriteAllText((Join-Path $ChatDir 'geniex.json'), ($manifest | ConvertTo-Json -Compress -Depth 5))
    }
}
# Voice labels in meeting notes: CAM++ speaker embeddings (3D-Speaker, Apache-2.0), ONNX export by sherpa-onnx.
$VoiceModel = Join-Path $Models 'speaker-campplus\campplus_sv_en_voxceleb_16k.onnx'
if (-not (Test-Path $VoiceModel)) {
    New-Item -ItemType Directory -Force (Split-Path $VoiceModel) | Out-Null
    $voiceUrl = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx'
    if (Get-File $voiceUrl $VoiceModel 'meeting voice labels CAM++ (Apache-2.0, 28 MB)') {
        if ((Get-FileHash $VoiceModel -Algorithm SHA256).Hash.ToLower() -ne '98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5') {
            Remove-Item $VoiceModel -Force
            "  REFUSED meeting voice labels: the download did not match its pinned checksum."
        }
    }
}
if (-not $NoOptional -and -not ((Test-Path $PhotoModel) -and (Test-Path $PhotoProj))) {
    $hf = 'https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/main'
    if (Get-File "$hf/embeddinggemma-2-Q8_0.gguf" $PhotoModel 'optional photo search model EmbeddingGemma 2 (Apache-2.0)') {
        Get-File "$hf/mmproj-embeddinggemma-2-Q8_0.gguf" $PhotoProj 'EmbeddingGemma 2 image projector' | Out-Null
    }
}

"Checking the app compiles…"
& $Py -m py_compile (Get-ChildItem (Join-Path $Root 'app') -Filter *.py).FullName
if ($LASTEXITCODE) { throw "Capy's code doesn't run with this Python. Run setup again with -Clean." }
if (-not $NoRegister) {
    & (Join-Path $Root 'myrecall.ps1') shortcuts-migrate
    & (Join-Path $Root 'myrecall.ps1') autostart-on
    & (Join-Path $Root 'myrecall.ps1') startmenu-on
    & (Join-Path $Root 'myrecall.ps1') file-menu-on
    & (Join-Path $Root 'myrecall.ps1') link-on
}
& (Join-Path $Root 'myrecall.ps1') start
"Done. Press the Copilot key (or use the Start menu) to open Capy Space."
