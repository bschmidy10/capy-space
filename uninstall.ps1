<#
.SYNOPSIS
  Remove Capy Space from this PC.

.DESCRIPTION
  Stops Capy Space, removes the sign-in autostart and the Explorer menu entries (including the old "Upscale with AI" ones), then deletes:
    - always: the app, its Python environment and the hub's browser profile
    - unless -KeepData: your screen history, search indexes and settings (MyRecall\data, config.json)
    - unless -KeepModels: the downloaded AI models (~9 GB)
  Images you created in Pictures\MyRecall Creations are never deleted.
  Separate apps installed along the way (GenieX, Jan, Open WebUI, LM Studio) are not touched.
#>
param([switch]$KeepData, [switch]$KeepModels, [switch]$Yes)
$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:LOCALAPPDATA 'MyRecall'
if (-not (Test-Path $Root)) { "Capy Space is not installed."; return }

$what = @('the app and its Python environment')
if (-not $KeepData)   { $what += 'your screen history, search indexes and Capy Space settings' }
if (-not $KeepModels) { $what += 'the downloaded AI models (~9 GB)' }
"This will permanently delete: " + ($what -join '; ') + "."
if (-not $Yes) {
    $a = Read-Host "Type UNINSTALL to continue"
    if ($a -ne 'UNINSTALL') { "Cancelled."; return }
}

& (Join-Path $Root 'myrecall.ps1') stop 2>$null | Out-Null
& (Join-Path $Root 'myrecall.ps1') autostart-off 2>$null | Out-Null
& (Join-Path $Root 'myrecall.ps1') startmenu-off 2>$null | Out-Null
& (Join-Path $Root 'myrecall.ps1') file-menu-off 2>$null | Out-Null
& (Join-Path $Root 'myrecall.ps1') link-off 2>$null | Out-Null
& (Join-Path $Root 'myrecall.ps1') upscale-menu-off 2>$null | Out-Null

foreach ($p in 'app', 'venv', 'bin', 'requirements.txt', 'install.ps1', 'setup.log', 'myrecall.ps1', 'data\hub-edge') {
    Remove-Item (Join-Path $Root $p) -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not $KeepData)   { Remove-Item (Join-Path $Root 'data'), (Join-Path $Root 'config.json') -Recurse -Force -ErrorAction SilentlyContinue }
if (-not $KeepModels) { Remove-Item (Join-Path $Root 'models') -Recurse -Force -ErrorAction SilentlyContinue }
Remove-Item (Join-Path $env:USERPROFILE '.MyRecall') -Recurse -Force -ErrorAction SilentlyContinue   # speech model cache
if (-not (Get-ChildItem $Root -Force | Where-Object Name -ne 'uninstall.ps1')) {
    Start-Process powershell -ArgumentList "-NoProfile -Command Start-Sleep 2; Remove-Item '$Root' -Recurse -Force" -WindowStyle Hidden
}
"Capy Space removed." + $(if ($KeepData -or $KeepModels) { " Kept: " + (@($(if ($KeepData) {'data'}), $(if ($KeepModels) {'models'})) -join ', ') + " in $Root" } else { "" })
