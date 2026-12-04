# Save or recover the configuration associated with a frozen application revision.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Save','Verify','Restore')][string]$Operation,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')][string]$Name,
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [string]$SourceRevision = 'refs/capy/baselines/pre-agent-m1'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security
$rootPath = (Resolve-Path -LiteralPath $Root).ProviderPath
$storePath = Join-Path $rootPath 'data/release-points'
$point = Join-Path $storePath ($Name + '.dpapi')
$members = @('config.json', 'data/sim/harness.json', 'data/sim/pending.json', 'data/sim/promotion.json')
$scope = [Security.Cryptography.DataProtectionScope]::CurrentUser
$entropy = [Text.Encoding]::UTF8.GetBytes('Capy Here release point v1')
function Save-Point([string]$destination, [string]$revision) {
    $files = [ordered]@{}
    foreach ($nameInPoint in $members) {
        $path = Join-Path $rootPath $nameInPoint
        $files[$nameInPoint] = if ([IO.File]::Exists($path)) {
            [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
        } else { $null }
    }
    $record = [ordered]@{ version = 1; source_revision = $revision; files = $files }
    $bytes = [Text.Encoding]::UTF8.GetBytes(($record | ConvertTo-Json -Depth 4 -Compress))
    $sealed = [Security.Cryptography.ProtectedData]::Protect($bytes, $entropy, $scope)
    [void][IO.Directory]::CreateDirectory($storePath)
    $tmp = Join-Path $storePath ([Guid]::NewGuid().ToString() + '.tmp')
    try {
        [IO.File]::WriteAllBytes($tmp, $sealed)
        [IO.File]::Move($tmp, $destination)
    } finally { if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) } }
}
if ($Operation -eq 'Save') {
    $gitCommand = (Get-Command git -ErrorAction Stop).Source
    $revision = & $gitCommand -C $rootPath rev-parse --verify ($SourceRevision + '^{commit}')
    if ($LASTEXITCODE -ne 0 -or $revision -notmatch '^[a-fA-F0-9]{40,64}$') { throw "Unknown source revision" }
    Save-Point $point $revision
    Write-Output "Saved encrypted configuration at $point for $revision"
    return
}
$plain = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($point), $entropy, $scope)
$record = [Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json
if ($record.version -ne 1 -or $record.source_revision -notmatch '^[a-fA-F0-9]{40,64}$') { throw 'Invalid release point' }
$decoded = @{}
foreach ($nameInPoint in $members) {
    $entry = $record.files.psobject.Properties[$nameInPoint]
    if ($null -eq $entry) { throw "Incomplete release point" }
    $decoded[$nameInPoint] = if ($null -ne $entry.Value) { ,([Convert]::FromBase64String($entry.Value)) } else { $null }
}
if ($Operation -eq 'Verify') {
    Write-Output "Verified protected configuration for $($record.source_revision)"
    return
}
# Restore on a stopped installation so readers never see mismatched harness and pending state.
$sourcePrefix = Join-Path $rootPath 'app'
$active = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($sourcePrefix,[StringComparison]::OrdinalIgnoreCase) -ge 0 }
if ($active) { throw "Stop this Capy installation and finish its in-flight work before restoring." }
$recoveryName = 'before-restore-' + [Guid]::NewGuid().ToString()
$gitCommand = (Get-Command git -ErrorAction Stop).Source
$current = & $gitCommand -C $rootPath rev-parse --verify ($SourceRevision + '^{commit}')
if ($LASTEXITCODE -ne 0 -or $current -notmatch '^[a-fA-F0-9]{40,64}$') { throw "Supply the source ref currently installed" }
Save-Point (Join-Path $storePath ($recoveryName + '.dpapi')) $current
foreach ($nameInPoint in $members) {
    $path = Join-Path $rootPath $nameInPoint
    $data = $decoded[$nameInPoint]
    if ($null -eq $data) {
        if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
        continue
    }
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    $tmp = $path + '.' + [Guid]::NewGuid().ToString() + '.tmp'
    try {
        [IO.File]::WriteAllBytes($tmp, $data)
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($tmp, $path, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($tmp, $path) }
    } finally { if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) } }
}
Write-Output "Restored configuration for $($record.source_revision). Pre-restore recovery point: $recoveryName"
