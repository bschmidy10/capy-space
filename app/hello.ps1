# Windows Hello check for MyRecall (Windows PowerShell 5.1 has the WinRT projection built in, no extra packages).
#   hello.ps1 check            -> Available | DeviceNotPresent | NotConfiguredForUser | DisabledByPolicy | DeviceBusy
#   hello.ps1 verify "message" -> Verified | Canceled | RetriesExhausted | DeviceNotPresent | NotConfiguredForUser | ...
param([string]$Action = 'check', [string]$Message = 'Unlock Capy Space')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Security.Credentials.UI.UserConsentVerifier, Windows.Security.Credentials.UI, ContentType = WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select-Object -First 1
function Wait-Op($op, [Type]$type) {
    $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $null = $t.Wait(120000)
    $t.Result
}
$V = [Windows.Security.Credentials.UI.UserConsentVerifier]
if ($Action -eq 'check') {
    Wait-Op ($V::CheckAvailabilityAsync()) ([Windows.Security.Credentials.UI.UserConsentVerifierAvailability])
} else {
    Wait-Op ($V::RequestVerificationAsync($Message)) ([Windows.Security.Credentials.UI.UserConsentVerificationResult])
}
