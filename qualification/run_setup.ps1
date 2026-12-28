<#
.SYNOPSIS
  Run CapySpace-Setup.exe silently on a test machine and give up after -Minutes, saving what was on screen.
  Returns setup's exit code, or 'timeout'. Throws on either kind of failure unless -AllowFailure.
#>
param([Parameter(Mandatory)][string]$Setup, [Parameter(Mandatory)][int]$Minutes, [Parameter(Mandatory)][string]$Out,
      [string[]]$Extra = @(), [switch]$AllowFailure)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Out | Out-Null
$log = Join-Path $Out 'setup.log'
$started = Get-Date
$p = Start-Process $Setup -PassThru -ArgumentList (@('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$log`"") + $Extra)
$null = $p.Handle  # keeps ExitCode readable after it exits
# Not -Wait, which would also wait for Capy itself.
$result = if ($p.WaitForExit($Minutes * 60000)) { $p.ExitCode } else { 'timeout' }
Write-Host "Setup result after $([int]((Get-Date) - $started).TotalSeconds) s: $result"
if ($result -ne 0) {
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $area = [Windows.Forms.SystemInformation]::VirtualScreen
    $image = New-Object Drawing.Bitmap $area.Width, $area.Height
    [Drawing.Graphics]::FromImage($image).CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
    $image.Save((Join-Path $Out 'screen.png'))
    Get-Process | Where-Object MainWindowTitle | ForEach-Object { Write-Host "Open window: $($_.ProcessName): $($_.MainWindowTitle)" }
    if (Test-Path $log) { Get-Content $log -Tail 40 | Write-Host }
    if ($result -eq 'timeout') { & taskkill.exe /f /t /pid $p.Id 2>&1 | Out-Null; $global:LASTEXITCODE = 0 }
    if (-not $AllowFailure) { throw "Setup didn't finish cleanly: $result" }
}
$result
