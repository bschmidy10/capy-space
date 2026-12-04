# Run through test_launcher_start.py. All controller reads use disposable files.
param([Parameter(Mandatory)][string]$FixtureRoot)
$ErrorActionPreference = 'Stop'
$env:LOCALAPPDATA = Join-Path $FixtureRoot 'Local'
$env:APPDATA = Join-Path $FixtureRoot 'Roaming'
$install = Join-Path $env:LOCALAPPDATA 'MyRecall'
$pywPath = Join-Path $install 'venv\Scripts\pythonw.exe'
$trayPath = Join-Path $install 'app\tray.py'
$servicePath = Join-Path $install 'app\myrecall.py'
$helperPath = Join-Path $install 'app\clicktodo.py'
$tokenPath = Join-Path $install 'data\token.txt'
[void][IO.Directory]::CreateDirectory((Split-Path $tokenPath))
[IO.File]::WriteAllText($tokenPath, 'fixture-token')
[IO.File]::WriteAllText((Join-Path $install 'config.json'), '{"web_port":48289}')

function Check($ok, $message) { if (!$ok) { throw $message } }
function Set-Scenario([string[]]$scripts = @(), [int]$healthyOn = 1) {
    $script:owners = @($scripts)
    $script:healthyOn = $healthyOn
    $script:launches = $script:polls = $script:sleeps = $script:queries = 0
    $script:reply = [pscustomobject]@{paused=$false; frames=0}
    $script:runningDisappears = $script:rejectLaunch = $script:issueTokenOnSleep = $false
    $script:timeouts = @()
}
function Get-CimInstance($ClassName, $Filter) {
    Check ($ClassName -eq 'Win32_Process' -and $Filter -match 'pythonw\.exe') 'Unexpected process query'
    $script:queries++
    if ($script:runningDisappears -and $script:queries -eq 2) { $script:owners = @($helperPath) }
    foreach ($path in $script:owners) {
        [pscustomobject]@{CommandLine=('"{0}" "{1}"' -f $pywPath, $path); ProcessId=321}
    }
}
function Start-Process($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle) {
    Check ($FilePath -eq $pywPath -and $ArgumentList -ceq ('"' + $trayPath + '"') -and
           $WorkingDirectory -eq $install -and $WindowStyle -eq 'Hidden') 'Unexpected launch'
    $script:launches++
    if ($script:rejectLaunch) { throw 'Fixture launch denied' }
    $script:owners += $trayPath
}
function Invoke-RestMethod($Uri, $Headers, $Method='GET', $TimeoutSec, $MaximumRedirection) {
    Check ($Method -eq 'GET' -and $Uri -eq 'http://127.0.0.1:48289/api/status' -and
           $Headers['X-MyRecall'] -eq '1' -and $Headers['X-MyRecall-Token'] -ceq 'fixture-token') 'Unexpected HTTP call'
    $script:polls++
    $script:timeouts += [int]$TimeoutSec
    if ($script:polls -lt $script:healthyOn) { throw 'Fixture status unavailable' }
    return $script:reply
}
function Start-Sleep($Seconds) {
    Check ($Seconds -eq 1) 'Unexpected poll delay'
    $script:sleeps++
    if ($script:issueTokenOnSleep) { [IO.File]::WriteAllText($tokenPath, 'fixture-token') }
}
function Stop-Process { throw 'Unexpected process stop' }
function Get-Process { throw 'Unexpected process query' }
function Invoke-WebRequest { throw 'Unexpected HTTP client' }

$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\myrecall.ps1'))
foreach ($folder in 'Startup','Programs','DesktopDirectory') {
    $source = $source.Replace("[Environment]::GetFolderPath('$folder')", "(Join-Path " + '$FixtureRoot' + " '$folder')")
}
Check ($source -notmatch 'GetFolderPath') 'Unexpected known-folder lookup'
$controller = [scriptblock]::Create($source)
function Start-Result {
    $messages = @()
    $failure = $null
    try { & $controller start | ForEach-Object { $messages += $_ } }
    catch { $failure = $_.Exception.Message }
    [pscustomobject]@{Text=($messages -join ' '); Failure=$failure}
}
function Expect-Ready($result, $message) {
    Check (!$result.Failure -and $result.Text -match $message) "Unexpected result: '$($result.Text)' '$($result.Failure)'"
}
$cases = [ordered]@{
    'exhausted polls fail with retry guidance' = {
        Set-Scenario @() 99
        $r = Start-Result
        Check ($r.Failure -match 'ready' -and $r.Failure -match 'myrecall.ps1 start' -and $r.Text -notmatch 'started') "Timeout was reported as '$($r.Text)' '$($r.Failure)'"
        Check ($script:launches -eq 1 -and $script:polls -eq 20) 'Timeout must bound probes and launches'
    }
    'surviving helper starts supervisor' = {
        Set-Scenario @($helperPath) 2
        $r = Start-Result
        Expect-Ready $r 'Capy Space started'
        Check ($script:launches -eq 1 -and $script:polls -eq 2) 'Helper suppressed the launch or status probe'
    }
    'fresh start waits for status' = {
        Set-Scenario @() 3
        Expect-Ready (Start-Result) 'Capy Space started'
        Check ($script:launches -eq 1 -and $script:polls -eq 3) 'Did not wait for a successful status'
    }
    'healthy tray or standalone service returns immediately' = {
        foreach ($owner in $trayPath, $servicePath) {
            Set-Scenario @($owner)
            $script:reply.paused = $true
            Expect-Ready (Start-Result) 'already running'
            Check ($script:launches -eq 0 -and $script:polls -eq 1 -and $script:sleeps -eq 0) 'Existing paused service was not verified immediately'
        }
    }
    'retry rechecks existing supervisor without duplicating it' = {
        Set-Scenario @() 99
        Check ((Start-Result).Failure) 'Expected initial timeout'
        $script:healthyOn = $script:polls + 2
        Expect-Ready (Start-Result) 'already running'
        Check ($script:launches -eq 1 -and $script:polls -eq 22) 'Retry duplicated the launch or skipped health'
    }
    'exited startup owner is replaced once' = {
        Set-Scenario @($trayPath) 3
        $script:runningDisappears = $true
        Expect-Ready (Start-Result) 'Capy Space started'
        Check ($script:launches -eq 1 -and $script:polls -eq 3) 'Did not recover when warming process exited'
    }
    'another installation cannot suppress startup' = {
        Set-Scenario @((Join-Path $FixtureRoot 'Other\MyRecall\app\tray.py')) 2
        Expect-Ready (Start-Result) 'Capy Space started'
        Check ($script:launches -eq 1) 'Other installation suppressed the launch'
    }
    'unrelated success body is not ready' = {
        Set-Scenario @($servicePath)
        $script:reply = '<html>other listener</html>'
        Check ((Start-Result).Failure -match 'ready') 'Unexpected HTTP body counted as Capy'
        Check ($script:launches -eq 0 -and $script:polls -eq 20) 'Unresponsive core spawned a duplicate'
        Check (@($script:timeouts | Where-Object { $_ -le 0 -or $_ -gt 5 }).Count -eq 0) 'Status probe had no short timeout'
    }
    'fresh install waits for its token' = {
        Set-Scenario
        [IO.File]::Delete($tokenPath)
        $script:issueTokenOnSleep = $true
        try {
            Expect-Ready (Start-Result) 'Capy Space started'
            Check ($script:launches -eq 1 -and $script:polls -eq 1 -and $script:sleeps -eq 1) 'Did not retry when the token appeared'
        } finally { [IO.File]::WriteAllText($tokenPath, 'fixture-token') }
    }
    'retry relaunches after a failed instance has exited' = {
        Set-Scenario @() 99
        Check ((Start-Result).Failure) 'Expected initial timeout'
        $script:owners = @($helperPath)
        $script:healthyOn = $script:polls + 1
        Expect-Ready (Start-Result) 'Capy Space started'
        Check ($script:launches -eq 2) 'A leftover helper stopped the retry'
    }
    'launch failure propagates' = {
        Set-Scenario
        $script:rejectLaunch = $true
        $r = Start-Result
        Check ($r.Failure -eq 'Fixture launch denied' -and !$r.Text -and $script:polls -eq 0) 'Launch failure was swallowed'
    }
}
$failed = @()
foreach ($name in $cases.Keys) {
    try { & $cases[$name]; "PASS $name" }
    catch { $failed += $name; "FAIL $name - $($_.Exception.Message)" }
}
if ($failed.Count) { throw "$($failed.Count) launcher cases failed." }
