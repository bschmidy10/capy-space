<#
.SYNOPSIS
Install named, already built native components beside the existing application.
Stop Capy before updating loaded DLLs. The caller controls application lifecycle.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('audio','pixels','runtime','storage','platform','shield','find','model','send','clipboard','find-db','vision','faces','history','speech','session-broker','hub')]
    [string[]]$Component,
    [hashtable]$ExpectedSha256
)
$ErrorActionPreference = 'Stop'
function Get-ComponentHash([string]$Path) {
    $reader = [IO.File]::OpenRead($Path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($reader)) }
    finally { $sha.Dispose(); $reader.Dispose() }
}
function Get-PeMachine([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    $reader = [IO.BinaryReader]::new($stream)
    try {
        if ($stream.Length -lt 70 -or $reader.ReadUInt16() -ne 0x5a4d) { throw "Invalid executable header in $Path" }
        $stream.Position = 0x3c
        $offset = $reader.ReadUInt32()
        if ($offset -lt 64 -or $offset -gt $stream.Length - 6) { throw "Invalid PE offset in $Path" }
        $stream.Position = $offset
        if ($reader.ReadUInt32() -ne 0x4550) { throw "Invalid PE signature in $Path" }
        return $reader.ReadUInt16()
    } finally { $reader.Dispose() }
}
$names = @{
    audio='capy_audio.dll'; pixels='capy_pixels.dll'; runtime='capy_runtime.dll'; storage='capy_storage.dll'
    platform='capy_platform.dll'; shield='capy_shield.dll'; find='capy-find.exe'
    model='capy_model.dll'; send='capy_send.dll'; clipboard='capy_clipboard.dll'
    'find-db'='capy_find.dll'; vision='capy_vision.dll'; faces='capy-faces.exe'
    history='capy_history.dll'; speech='capy-speech.exe'; 'session-broker'='capy-session-broker.exe'; hub='capy-hub.exe'
}
$release = Join-Path $PSScriptRoot 'target\release'
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root 'myrecall.ps1') -PathType Leaf)) { throw 'Expected a Capy installation.' }
$bin = Get-Item -LiteralPath (Join-Path $root 'bin')
if ($bin.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Expected a local bin directory.' }
$interpreter = Join-Path $root 'venv\Scripts\python.exe'
if (Test-Path -LiteralPath $interpreter -PathType Leaf) {
    $targetMachine = Get-PeMachine $interpreter
} else {
    $osArchitecture = [Environment]::GetEnvironmentVariable('PROCESSOR_ARCHITECTURE', 'Machine')
    $targetMachine = switch ($osArchitecture) {
        'ARM64' { 0xaa64 }
        'AMD64' { 0x8664 }
        default { throw "Unsupported native Windows architecture: $osArchitecture" }
    }
}
$revision = [guid]::NewGuid().ToString('N')
$staged = @()
$applied = @()
try {
    foreach ($id in ($Component | Select-Object -Unique)) {
        $name = $names[$id]
        $source = Join-Path $release $name
        $dest = Join-Path $bin.FullName $name
        if ((Get-PeMachine $source) -ne $targetMachine) { throw "Wrong architecture for $name" }
        $sha = (Get-ComponentHash $source)
        if ($ExpectedSha256 -and (-not $ExpectedSha256.ContainsKey($id) -or $sha.Replace('-','') -ne [string]$ExpectedSha256[$id])) {
            throw "Release changed since qualification: $name"
        }
        if (Test-Path -LiteralPath $dest) {
            if ((Get-Item -LiteralPath $dest).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link at $name" }
            if ((Get-ComponentHash $dest) -eq $sha) { continue }
        }
        $entry = [PSCustomObject]@{ Name=$name; Dest=$dest; New="$dest.$revision.new"; Old="$dest.$revision.old"; Changed=(Test-Path -LiteralPath $dest) }
        $staged += $entry
        [IO.File]::Copy($source, $entry.New, $false)
        if ((Get-ComponentHash $entry.New) -ne $sha) { throw "Copy mismatch for $name" }
    }
    foreach ($entry in $staged) {
        if ($entry.Changed) {
            [IO.File]::Replace($entry.New, $entry.Dest, $entry.Old)
        } else {
            [IO.File]::Move($entry.New, $entry.Dest)
        }
        $applied += $entry
    }
} catch {
    for ($i = $applied.Count - 1; $i -ge 0; $i--) {
        $entry = $applied[$i]
        if ($entry.Changed) {
            [IO.File]::Replace($entry.Old, $entry.Dest, $entry.New)
        } else {
            [IO.File]::Delete($entry.Dest)
        }
    }
    throw
} finally {
    foreach ($entry in $staged) {
        if ([IO.File]::Exists($entry.New)) { [IO.File]::Delete($entry.New) }
    }
}
foreach ($entry in $applied) {
    if ([IO.File]::Exists($entry.Old)) { [IO.File]::Delete($entry.Old) }
}
Write-Output ("Native components staged: " + (($Component | Select-Object -Unique) -join ', '))
