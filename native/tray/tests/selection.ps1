# In-memory registry, links, network and process boundary; no live launch or shell writes.
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\..\..\myrecall.ps1'))
foreach ($folder in 'Startup','Programs','DesktopDirectory') {
    $source = $source.Replace("[Environment]::GetFolderPath('$folder')", "(Join-Path " + '$fixture' + " '$folder')")
}
if ($source -match 'GetFolderPath') { throw 'Unexpected folder lookup' }
$controller = [scriptblock]::Create($source)
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('capy-tray-select-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($fixture)
$env:LOCALAPPDATA = $fixture
$env:APPDATA = $fixture
$env:CAPY_TRAY_HOST = 'rust'
$install = Join-Path $fixture 'MyRecall'
$exe = Join-Path $install 'bin\capy-tray.exe'
[void][IO.Directory]::CreateDirectory((Join-Path $install 'data'))
[IO.File]::WriteAllText((Join-Path $install 'config.json'),'{"web_port":48883}')
[IO.File]::WriteAllText((Join-Path $install 'data\token.txt'),'fixture-token')
function Get-CimInstance($ClassName,$Filter) {
    if ($ClassName -ne 'Win32_Process' -or $Filter -notmatch 'capy-tray\.exe') { throw 'Unexpected process query' }
    [pscustomobject]@{Name='capy-tray.exe';ExecutablePath=$script:running;CommandLine='';ProcessId=123}
}
function Start-Process($FilePath,$WorkingDirectory,$WindowStyle) {
    if ($FilePath -ne $exe -or $WorkingDirectory -ne $install -or $WindowStyle -ne 'Hidden') { throw 'Unexpected launch' }
    $script:launches++
}
function Invoke-RestMethod($Uri,$Headers,$TimeoutSec,$MaximumRedirection) {
    if ($Uri -ne 'http://127.0.0.1:48883/api/status' -or $Headers['X-MyRecall-Token'] -ne 'fixture-token') {throw 'Unexpected HTTP call'}
    [pscustomobject]@{paused=$false;frames=0}
}
$script:links = @{}
function New-Object($ComObject) {
    if ($ComObject -ne 'WScript.Shell') { throw 'Unexpected COM object' }
    $mockShell = [pscustomobject]@{}
    $mockShell | Add-Member ScriptMethod CreateShortcut {
        param($path)
        if (!$script:links.ContainsKey($path)) {
            $link = [pscustomobject]@{Path=$path;TargetPath='';Arguments='';IconLocation='';WorkingDirectory='';
                                      WindowStyle=0;Description='';Hotkey=''}
            $link | Add-Member ScriptMethod Save { [IO.File]::WriteAllText($this.Path, 'fixture link') }
            $script:links[$path]=$link
        }
        $script:links[$path]
    }
    $mockShell
}
function Start-Sleep {throw 'No real delay expected'}
function Stop-Process {throw 'No termination expected'}
try {
    $script:launches = 0
    $script:running = Join-Path $fixture 'elsewhere\capy-tray.exe'
    if ((& $controller start) -notmatch 'started' -or $script:launches -ne 1) {throw 'Wrong path suppressed startup'}
    $script:running = $exe
    if ((& $controller start) -notmatch 'already running' -or $script:launches -ne 1) {throw 'Duplicated native startup'}
    [void][IO.Directory]::CreateDirectory((Split-Path $exe))
    [IO.File]::WriteAllText($exe,'fixture image only')
    $folder=Join-Path $fixture 'Startup'
    [void][IO.Directory]::CreateDirectory($folder)
    $path=Join-Path $folder 'Capy Space.lnk'
    & $controller autostart-on | Out-Null
    if ($script:links[$path].TargetPath -ne $exe -or $script:links[$path].Arguments) {throw 'Wrong native startup link'}
    $env:CAPY_TRAY_HOST=''
    & $controller autostart-on | Out-Null
    if ($script:links[$path].TargetPath -ne (Join-Path $install 'venv\Scripts\pythonw.exe')) {throw 'Python startup not restored'}
    $env:CAPY_TRAY_HOST='rust'
    & $controller autostart-on | Out-Null
    & $controller autostart-off | Out-Null
    if (Test-Path -LiteralPath $path) {throw 'Owned native startup link not removed'}
    'PASS: opt-in start, exact image identity, healthy existing instance, explicit startup link selection and removal'
} finally {
    if ([IO.Path]::GetDirectoryName($fixture) -eq [IO.Path]::GetTempPath().TrimEnd('\') -and
        [IO.Path]::GetFileName($fixture).StartsWith('capy-tray-select-')) {Remove-Item -LiteralPath $fixture -Recurse -Force}
}
