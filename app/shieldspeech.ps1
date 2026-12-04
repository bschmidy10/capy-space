# One utterance per process. stdin is raw 16 kHz mono PCM16; stdout is UTF-8 text.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Version 3
$recognizer = $null
$stream = $null
try {
    $reader = [IO.BinaryReader]::new([Console]::OpenStandardInput())
    $pcm = $reader.ReadBytes(1920001)
    if (!$pcm.Length -or $pcm.Length -gt 1920000 -or ($pcm.Length % 2)) { exit 1 }

    try {
        $null = [Reflection.Assembly]::Load('System.Speech, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35')
        $recognizer = [System.Speech.Recognition.SpeechRecognitionEngine]::new('MS-1033-80-DESK')
        if ($recognizer.RecognizerInfo.Id -ne 'MS-1033-80-DESK') { exit 2 }
        # This is an instance setting. Do not change the persisted system speech profile.
        $recognizer.UpdateRecognizerSetting('AdaptationOn', 0)
        $recognizer.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
    } catch { exit 2 }

    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 'Sixteen', 'Mono')
    $stream = [IO.MemoryStream]::new($pcm, $false)
    $recognizer.SetInputToAudioStream($stream, $format)
    $text = [Text.StringBuilder]::new()
    # Consume continuous recognition through the end of the supplied stream, including pauses.
    Register-ObjectEvent $recognizer SpeechRecognized -SourceIdentifier utterance
    Register-ObjectEvent $recognizer RecognizeCompleted -SourceIdentifier finished
    $recognizer.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
    do {
        $eventItem = Wait-Event
        Remove-Event -EventIdentifier $eventItem.EventIdentifier
        if ($eventItem.SourceIdentifier -eq 'utterance') {
            if ($text.Length) { $null = $text.Append(' ') }
            $null = $text.Append($eventItem.SourceEventArgs.Result.Text)
            if ($text.Length -gt 16384) { exit 1 }
        }
    } until ($eventItem.SourceIdentifier -eq 'finished')
    if ($eventItem.SourceEventArgs.Error -or $eventItem.SourceEventArgs.Cancelled) { exit 1 }
    $reply = [Text.Encoding]::UTF8.GetBytes($text.ToString())
    if ($reply.Length -gt 16384) { exit 1 }
    [Console]::OpenStandardOutput().Write($reply, 0, $reply.Length)
} catch {
    exit 1
} finally {
    if ($null -ne $recognizer) { $recognizer.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
exit 0
