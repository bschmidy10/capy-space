# Exercise the real controller entry points using temporary known folders and real shell links.
param([Parameter(Mandatory)][string]$FixtureRoot)
$ErrorActionPreference = 'Stop'
$env:LOCALAPPDATA = Join-Path $FixtureRoot 'Local'
$env:APPDATA = Join-Path $FixtureRoot 'Roaming'
$root = Join-Path $env:LOCALAPPDATA 'MyRecall'
$programs = Join-Path $FixtureRoot 'Programs'
$startup = Join-Path $FixtureRoot 'Startup'
$desktop = Join-Path $FixtureRoot 'Desktop'
$pins = Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
$exe = Join-Path $root 'venv\Scripts\pythonw.exe'
$launcher = Join-Path $root 'app\launch.py'
$service = Join-Path $root 'app\myrecall.py'
$icon = Join-Path $root 'app\assets\myrecall.ico'
foreach ($folder in $programs, $startup, $desktop, $pins, (Split-Path $exe), (Split-Path $icon)) {
    [IO.Directory]::CreateDirectory($folder) | Out-Null
}
foreach ($file in $exe, $launcher, $service, $icon) { [IO.File]::WriteAllText($file, '') }
[IO.File]::WriteAllText((Join-Path $root 'config.json'), '{}')
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\myrecall.ps1'))
$source = $source.Replace("[Environment]::GetFolderPath('Programs')", '$programs')
$source = $source.Replace("[Environment]::GetFolderPath('Startup')", '$startup')
$source = $source.Replace("[Environment]::GetFolderPath('DesktopDirectory')", '$desktop')
if ($source -match '(?i)GetFolderPath') { throw 'A known folder needs redirecting into the fixture.' }
$controller = [scriptblock]::Create($source)
$shell = New-Object -ComObject WScript.Shell
function Link($folder, $name, $target, $arguments) {
    $path = Join-Path $folder ($name + '.lnk')
    $item = $shell.CreateShortcut($path)
    $item.TargetPath = $target
    $item.Arguments = $arguments
    $item.WorkingDirectory = $root
    $item.WindowStyle = 7
    $item.Description = 'Capy Here fixture'
    $item.Save()
    return $path
}
function Check($condition, [string]$message) { if (!$condition) { throw $message } }

& $controller shortcuts-migrate
Check (!(Get-ChildItem $programs, $startup, $desktop, $pins -File)) 'Migration installed an absent shortcut'

$open = '"' + $launcher + '"'
$old = Link $programs 'Capy Here' $exe $open
$oldService = Link $startup 'MyRecall' $exe ('"' + $service + '"')
$custom = Link $desktop 'Capy Here - Work' $exe ($open + ' files')
$pin = Link $pins 'Capy Here' $exe $open
$foreignExe = Join-Path $FixtureRoot 'foreign.exe'
[IO.File]::WriteAllText($foreignExe, '')
$foreign = Link $desktop 'Capy Here - Elsewhere' $foreignExe $open
$foreignArgs = Link $desktop 'MyRecall - Other' $exe ('-c ' + $open)
$collision = Link $desktop 'Capy Space' $foreignExe $open
$collides = Link $desktop 'Capy Here' $exe $open
$foreignFiles = @($foreign, $foreignArgs, $collision, $collides)
$before = @{}
foreach ($path in $foreignFiles) { $before[$path] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($path)) }

& $controller shortcuts-migrate
$new = Join-Path $programs 'Capy Space.lnk'
$newService = Join-Path $startup 'Capy Space.lnk'
$newCustom = Join-Path $desktop 'Capy Space - Work.lnk'
foreach ($path in $new, $newService, $newCustom, $pin) {
    Check (Test-Path -LiteralPath $path) "Missing migrated link $path"
    $item = $shell.CreateShortcut($path)
    Check ($item.IconLocation -replace ',\s*0$', ',0' -eq "$icon,0") "Icon on $path"
    Check ($item.Description -eq 'Capy Space fixture') "Description on $path"
    Check ($item.TargetPath -eq $exe -and $item.WorkingDirectory -eq $root -and $item.WindowStyle -eq 7) "Properties on $path"
}
Check ($shell.CreateShortcut($newCustom).Arguments -ceq ($open + ' files')) 'Lost custom arguments'
Check ($shell.CreateShortcut($newService).Arguments -ceq ('"' + $service + '"')) 'Lost legacy service target'
foreach ($path in $old, $oldService, $custom) { Check (!(Test-Path -LiteralPath $path)) "Left $path behind" }
foreach ($path in $foreignFiles) { Check ([Convert]::ToBase64String([IO.File]::ReadAllBytes($path)) -eq $before[$path]) "Modified $path" }

$timestamp = (Get-Item -LiteralPath $new).LastWriteTimeUtc
$duplicate = Link $programs 'MyRecall' $exe $open
& $controller shortcuts-migrate
Check (!(Test-Path -LiteralPath $duplicate)) 'A duplicate Capy link survived'
Check ((Get-Item -LiteralPath $new).LastWriteTimeUtc -eq $timestamp) 'Rewrote an already migrated link'
& $controller autostart-on
Check (@(Get-ChildItem $startup -File).Count -eq 1) 'Duplicated the pre-tray startup link'
& $controller autostart-off
Check (!(Test-Path -LiteralPath $newService)) 'Owned legacy autostart survived disable'
& $controller autostart-on
Check ($shell.CreateShortcut($newService).Arguments -eq ('"' + (Join-Path $root 'app\tray.py') + '"')) 'New startup target is incorrect'
& $controller startmenu-off
Check (!(Test-Path -LiteralPath $new)) 'Owned Start menu link survived disable'
$occupied = Link $programs 'Capy Space' $foreignExe $open
$savedLinkBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($occupied))
& $controller startmenu-off
$refused = $false
try { & $controller startmenu-on } catch { $refused = $_.Exception.Message -like 'Another shortcut already uses*' }
Check ($refused -and [Convert]::ToBase64String([IO.File]::ReadAllBytes($occupied)) -eq $savedLinkBytes) 'Overwrote or deleted an unrelated Start menu link'
