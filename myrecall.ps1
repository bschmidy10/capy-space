<#
.SYNOPSIS
  Control Capy Space - your private, on-device screen memory.

.EXAMPLE
  myrecall.ps1 start      # start recording in the background
  myrecall.ps1 open       # open the timeline / search / ask page in your browser
  myrecall.ps1 pause      # stop taking snapshots (keeps running)
  myrecall.ps1 resume
  myrecall.ps1 status
  myrecall.ps1 stop
  myrecall.ps1 autostart-on    # start Capy Space when you sign in to Windows
  myrecall.ps1 autostart-off
  myrecall.ps1 shortcuts-migrate  # refresh existing per-user Capy links without enabling autostart
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'open', 'pause', 'resume', 'shortcuts-migrate', 'autostart-on', 'autostart-off', 'startmenu-on', 'startmenu-off', 'upscale-menu-on', 'upscale-menu-off', 'file-menu-on', 'file-menu-off', 'link-on', 'link-off')]
    [string]$Command = 'status'
)
$ErrorActionPreference = 'Stop'
$Root    = Join-Path $env:LOCALAPPDATA 'MyRecall'
$Pyw     = Join-Path $Root 'venv\Scripts\pythonw.exe'
$App     = Join-Path $Root 'app\tray.py'   # tray + supervisor; it starts and watches myrecall.py
$TrayExe = Join-Path $Root 'bin\capy-tray.exe'
$RustTray = $env:CAPY_TRAY_HOST -ceq 'rust'
$Cfg     = Get-Content (Join-Path $Root 'config.json') -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
$Port    = if ($Cfg.web_port) { $Cfg.web_port } else { 18200 }
$Base    = "http://127.0.0.1:$Port"
$StartupFolder = [Environment]::GetFolderPath('Startup')
$ProgramsFolder = [Environment]::GetFolderPath('Programs')
$Launcher = Join-Path $Root 'app\launch.py'
$Service = Join-Path $Root 'app\myrecall.py'
$Ico     = Join-Path $Root 'app\assets\myrecall.ico'

function Get-Token { (Get-Content (Join-Path $Root 'data\token.txt') -Raw).Trim() }
function Get-Procs([switch]$StartupOwner) {
    $pattern = 'MyRecall\\app\\(tray|myrecall|clicktodo|livecaptions|fileindex|clippicker|snippets_win)\.py'
    if ($StartupOwner) {
        # Only a tray or service running from this installation owns startup.
        $scripts = [regex]::Escape($App) + '|' + [regex]::Escape($Service)
        $pattern = '^\s*(?:"[^"]+"|\S+)\s+(?:-[BEIOPsu]+\s+)*"?(?:' + $scripts + ')"?(?=\s|$)'
    }
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe' OR Name='capy-tray.exe'" |
        Where-Object {
            if ($_.Name -eq 'capy-tray.exe') { $_.ExecutablePath -eq $TrayExe }
            else { $_.CommandLine -match $pattern }
        }
}
function Invoke-Api($path, $method = 'GET', [int]$TimeoutSec = 0) {
    $h = @{ 'X-MyRecall-Token' = (Get-Token); 'X-MyRecall' = '1' }
    if ($method -eq 'POST') { Invoke-RestMethod "$Base$path" -Method Post -Headers $h -ContentType 'application/json' -Body '{}' }
    elseif ($TimeoutSec -gt 0) { Invoke-RestMethod "$Base$path" -Headers $h -TimeoutSec $TimeoutSec -MaximumRedirection 0 }
    else { Invoke-RestMethod "$Base$path" -Headers $h }
}

function Test-CapyReady {
    try {
        $status = Invoke-Api '/api/status' -TimeoutSec 2
        return ($status.paused -is [bool] -and ($status.frames -is [int] -or $status.frames -is [long]) -and $status.frames -ge 0)
    } catch { return $false }
}

# Only the installed interpreter running one of this app's launch scripts owns a link.
function Get-CapyLink($Path, [string[]]$Scripts) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if (!$item -or $item.PSIsContainer -or $item.Extension -ne '.lnk' -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($item.FullName)
    if ($link.TargetPath -eq $TrayExe -and $App -in $Scripts -and !$link.Arguments.Trim()) { return $link }
    if ($link.TargetPath -notin @($Pyw, (Join-Path $Root 'venv\Scripts\python.exe'))) { return }
    $argsText = $link.Arguments.Trim()
    if ($argsText -match '^(?:"([^"]+)"|([^"\s]+))(?=\s|$)') {
        $firstArg = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
        if ($firstArg -in $Scripts) { return $link }
    }
}

function Update-CapyLinkIcon($Link) {
    $description = $Link.Description -replace '\b(Capy Here|MyRecall)\b', 'Capy Space'
    if (!$description) { $description = 'Capy Space - your on-device assistant' }
    if (($Link.IconLocation -replace ',\s*0$', ',0') -ne "$Ico,0" -or $Link.Description -cne $description) {
        $Link.IconLocation = "$Ico,0"
        $Link.Description = $description
        $Link.Save()
    }
}

function Move-CapyLinks($Folder, [string[]]$Scripts, [switch]$Pinned) {
    if (!$Folder -or !(Test-Path -LiteralPath $Folder -PathType Container)) { return }
    foreach ($file in Get-ChildItem -LiteralPath $Folder -File -Filter '*.lnk') {
        if ($file.BaseName -notmatch '^(Capy Here|Capy Space|MyRecall)(?=$|[ -])') { continue }
        $link = Get-CapyLink $file.FullName $Scripts
        if (!$link) { continue }
        $name = $file.Name -replace '^(Capy Here|MyRecall)(?=\.lnk$|[ -])', 'Capy Space'
        if ($name -eq $file.Name -or $Pinned) {
            # Explorer owns pinned filenames. Keep its reference valid until the user re-pins.
            Update-CapyLinkIcon $link
            if ($Pinned -and $name -ne $file.Name) { Write-Warning "Re-pin $name from Start to refresh its taskbar label." }
            continue
        }
        $destination = Join-Path $Folder $name
        if (Test-Path -LiteralPath $destination) {
            $other = Get-CapyLink $destination $Scripts
            if (!$other -or $other.TargetPath -ne $link.TargetPath -or $other.Arguments -cne $link.Arguments -or
                $other.WorkingDirectory -ne $link.WorkingDirectory -or $other.WindowStyle -ne $link.WindowStyle -or
                $other.Hotkey -ne $link.Hotkey) {
                Write-Warning "Kept $($file.Name): another shortcut already uses $name."
                continue
            }
            Update-CapyLinkIcon $other
            Remove-Item -LiteralPath $file.FullName
        } else {
            Update-CapyLinkIcon $link
            Rename-Item -LiteralPath $file.FullName -NewName $name
        }
    }
}

function Set-CapyEntry($Folder, [string]$ScriptPath, [bool]$Enable) {
    $path = Join-Path $Folder 'Capy Space.lnk'
    $accepted = if ($ScriptPath -eq $App) { @($App, $Service) } else { @($ScriptPath) }
    if (!$Enable) {
        foreach ($name in 'Capy Space.lnk', 'Capy Here.lnk', 'MyRecall.lnk') {
            $candidate = Join-Path $Folder $name
            if (Get-CapyLink $candidate $accepted) { Remove-Item -LiteralPath $candidate }
        }
        return
    }
    Move-CapyLinks $Folder $accepted
    $native = $ScriptPath -eq $App -and $RustTray
    if ($native -and !(Test-Path -LiteralPath $TrayExe -PathType Leaf)) { throw "Optional Rust tray is not staged." }
    if (Test-Path -LiteralPath $path) {
        $link = Get-CapyLink $path $accepted
        if (!$link) { throw "Another shortcut already uses $path." }
        if ($ScriptPath -ne $App -or (($link.TargetPath -eq $TrayExe) -eq $native)) { return }
    } else {
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    }
    $link.TargetPath = if ($native) { $TrayExe } else { $Pyw }
    $link.Arguments = if ($native) { '' } else { '"' + $ScriptPath + '"' }
    $link.WorkingDirectory = $Root
    if ($ScriptPath -eq $App) { $link.WindowStyle = 7 }
    $link.Description = 'Capy Space - your on-device assistant'
    $link.IconLocation = "$Ico,0"
    $link.Save()
}

function Test-CapyAutostart {
    foreach ($name in 'Capy Space.lnk', 'Capy Here.lnk', 'MyRecall.lnk') {
        if (Get-CapyLink (Join-Path $StartupFolder $name) @($App, $Service)) { return $true }
    }
    return $false
}

switch ($Command) {
    'start' {
        $launched = $false
        for ($attempt = 1; $attempt -le 20; $attempt++) {
            if (!$launched -and !(Get-Procs -StartupOwner)) {
                if ($RustTray) {
                    Start-Process $TrayExe -WorkingDirectory $Root -WindowStyle Hidden
                } else {
                    Start-Process $Pyw -ArgumentList "`"$App`"" -WorkingDirectory $Root -WindowStyle Hidden
                }
                $launched = $true
            }
            if (Test-CapyReady) {
                if ($launched) { "Capy Space started. Open it with: myrecall.ps1 open" }
                else { "Capy Space is already running." }
                return
            }
            if ($attempt -lt 20) { Start-Sleep -Seconds 1 }
        }
        throw ("Capy Space did not become ready after 20 status checks at $Base. " +
               "Check $Root\data\tray.log and $Root\data\myrecall.log, then retry myrecall.ps1 start. " +
               "If the tray reports repeated crashes, choose 'Restart Capy Space' from its menu.")
    }
    'stop' {
        $p = Get-Procs
        if (-not $p) { "Capy Space is not running."; break }
        try { Invoke-Api '/api/shutdown' 'POST' | Out-Null } catch {}   # clean stop: helpers + tray exit on their own
        for ($i = 0; $i -lt 15 -and (Get-Procs); $i++) { Start-Sleep 1 }
        Get-Procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false -ErrorAction SilentlyContinue }
        Get-Process llama-server, MyRecallOverlay -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Root\*" } | Stop-Process -Force -Confirm:$false
        "Capy Space stopped."
    }
    'status' {
        if (-not (Get-Procs)) { "Capy Space is not running. Start it with: myrecall.ps1 start"; break }
        $s = Invoke-Api '/api/status'
        $state = if ($s.paused) { 'PAUSED' } elseif ($s.skip_reason -and $s.skip_reason -notlike 'no * change') { "skipping ($($s.skip_reason))" } else { 'recording' }
        $last = if ($s.last_capture) { (Get-Date '1970-01-01').AddSeconds($s.last_capture).ToLocalTime().ToString('g') } else { 'none yet' }
        "Capy Space: $state"
        "  snapshots: $($s.frames)   encrypted storage: $($s.disk_mb) MB   last snapshot: $last"
        "  waiting for meaning index: $($s.pending_embeddings)   retention: $($s.retention_days) days"
        "  autostart at sign-in: $(Test-CapyAutostart)"
    }
    'open'   { Start-Process "$Base/?t=$(Get-Token)" }
    'pause'  { Invoke-Api '/api/pause' 'POST' | Out-Null; "Paused - no snapshots until you run: myrecall.ps1 resume" }
    'resume' { Invoke-Api '/api/resume' 'POST' | Out-Null; "Recording resumed." }
    'shortcuts-migrate' {
        # Existing links only; a disabled autostart or an absent Desktop entry stays absent.
        $scripts = @($Launcher, $App, $Service)
        Move-CapyLinks $ProgramsFolder $scripts
        Move-CapyLinks $StartupFolder $scripts
        Move-CapyLinks ([Environment]::GetFolderPath('DesktopDirectory')) $scripts
        Move-CapyLinks (Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar') $scripts -Pinned
    }
    'autostart-on' {
        Set-CapyEntry $StartupFolder $App $true
        "Capy Space will start when you sign in."
    }
    'startmenu-on' {
        Set-CapyEntry $ProgramsFolder $Launcher $true
        "Added Capy Space to the Start menu."
    }
    'startmenu-off' { Set-CapyEntry $ProgramsFolder $Launcher $false }
    'autostart-off' { Set-CapyEntry $StartupFolder $App $false }
    'upscale-menu-on' {
        # per-user Explorer right-click entries for image files (no admin rights needed)
        $base = 'HKCU:\Software\Classes\SystemFileAssociations\image\shell'
        $up = Join-Path $Root 'app\upscale.py'
        foreach ($e in @(@{ Key = 'MyRecallUpscale4x'; Label = 'Upscale 4x with AI (NPU)'; Args = '' },
                         @{ Key = 'MyRecallUpscale2x'; Label = 'Upscale 2x with AI (NPU)'; Args = ' --scale 2' })) {
            $k = Join-Path $base $e.Key
            New-Item -Path "$k\command" -Force | Out-Null
            Set-ItemProperty -Path $k -Name '(default)' -Value $e.Label
            Set-ItemProperty -Path $k -Name 'Icon' -Value 'imageres.dll,-5205'
            Set-ItemProperty -Path "$k\command" -Name '(default)' -Value "`"$Pyw`" `"$up`" `"%1`"$($e.Args) --reveal"
        }
        "Added 'Upscale 4x/2x with AI (NPU)' to the right-click menu for images (Windows 11: under 'Show more options')."
    }
    'upscale-menu-off' {
        Remove-Item 'HKCU:\Software\Classes\SystemFileAssociations\image\shell\MyRecallUpscale4x','HKCU:\Software\Classes\SystemFileAssociations\image\shell\MyRecallUpscale2x' -Recurse -ErrorAction SilentlyContinue
        "Removed the upscale entries from the right-click menu."
    }
    'file-menu-on' {
        # per-user "MyRecall" submenu on every file (Windows 11: under "Show more options"), no admin rights needed
        # .NET registry API: the "*" key is literal here (PowerShell's registry provider would treat it as a wildcard)
        $k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Software\Classes\*\shell\MyRecall')
        $k.SetValue('MUIVerb', 'Capy Space'); $k.SetValue('Icon', "$Ico,0"); $k.SetValue('SubCommands', '')
        $mb = Join-Path $Root 'app\minibar.py'
        foreach ($e in @(@{ Key = '01summarize'; Label = 'Summarize'; Act = 'summarize' },
                         @{ Key = '02ask'; Label = 'Ask about this file…'; Act = 'ask' },
                         @{ Key = '03similar'; Label = 'Find similar files'; Act = 'similar' })) {
            $s = $k.CreateSubKey("shell\$($e.Key)"); $s.SetValue('MUIVerb', $e.Label)
            $c = $s.CreateSubKey('command'); $c.SetValue('', "`"$Pyw`" `"$mb`" $($e.Act) `"%1`"")
            $c.Close(); $s.Close()
        }
        # Quick file fixes (app/filefix.py): "stage" gathers every selected file into one panel; "shrink" saves
        # smaller copies beside the originals straight away.
        $ff = Join-Path $Root 'app\filefix.py'
        foreach ($e in @(@{ Key = '04fix'; Label = 'Quick fix (shrink, convert, rename)…'; Args = 'stage' },
                         @{ Key = '05shrink'; Label = 'Shrink (save smaller copies)'; Args = 'shrink' })) {
            $s = $k.CreateSubKey("shell\$($e.Key)"); $s.SetValue('MUIVerb', $e.Label)
            $c = $s.CreateSubKey('command'); $c.SetValue('', "`"$Pyw`" `"$ff`" $($e.Args) `"%1`"")
            $c.Close(); $s.Close()
        }
        $k.Close()
        "Added Capy Space > Summarize / Ask about this file / Find similar files / Quick fix / Shrink to the right-click menu (Windows 11: Show more options)."
    }
    'file-menu-off' { [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree('Software\Classes\*\shell\MyRecall', $false); "Removed the Capy Space file menu." }
    'link-on' {
        # capy:<question> (and the older myrecall:<question>) links: Win+R, Command Palette bookmarks, any app that opens links
        foreach ($scheme in 'capy', 'myrecall') {
            $k = "HKCU:\Software\Classes\$scheme"
            New-Item -Path "$k\shell\open\command" -Force | Out-Null
            Set-ItemProperty -Path $k -Name '(default)' -Value 'URL:Capy Space'
            Set-ItemProperty -Path $k -Name 'URL Protocol' -Value ''
            New-Item -Path "$k\DefaultIcon" -Force | Out-Null
            Set-ItemProperty -Path "$k\DefaultIcon" -Name '(default)' -Value "$Ico,0"
            Set-ItemProperty -Path "$k\shell\open\command" -Name '(default)' -Value "`"$Pyw`" `"$(Join-Path $Root 'app\launch.py')`" `"%1`""
        }
        "capy: links now open Capy Space (try Win+R: capy:what did I work on today). myrecall: links still work."
    }
    'link-off' { Remove-Item 'HKCU:\Software\Classes\capy', 'HKCU:\Software\Classes\myrecall' -Recurse -ErrorAction SilentlyContinue; "Removed capy: and myrecall: links." }
}
