# "Hey Capy" wake word for Capy Space ("Hey Recall" still works): Windows' built-in offline speech recognizer (System.Speech, en-US).
# Prints "WAKE <confidence> <phrase>" when the phrase is heard. A dictation grammar runs alongside to absorb ordinary
# speech, so only a confident match on the wake grammar counts. No audio is stored or sent anywhere.
param([double]$Threshold = 0.80)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine ([Globalization.CultureInfo]'en-US')
$c = New-Object System.Speech.Recognition.Choices
# "cappy" spells the sound of "Capy" (KAP-ee) for the recognizer's pronunciation guess
$c.Add([string[]]@('hey cappy', 'hey capy', 'hey cappy space', 'hey capy space', 'hi cappy', 'okay cappy', 'hey recall', 'hey my recall', 'okay recall', 'hi recall'))
$gb = New-Object System.Speech.Recognition.GrammarBuilder $c
$wake = New-Object System.Speech.Recognition.Grammar $gb
$wake.Name = 'wake'
$r.LoadGrammar($wake)
$dict = New-Object System.Speech.Recognition.DictationGrammar
$dict.Name = 'other'
$dict.Weight = 0.3
$r.LoadGrammar($dict)
$r.SetInputToDefaultAudioDevice()
[Console]::Out.WriteLine('READY'); [Console]::Out.Flush()
while ($true) {
    $res = $r.Recognize([TimeSpan]::FromSeconds(30))
    if ($res -and $res.Grammar.Name -eq 'wake' -and $res.Confidence -ge $Threshold) {
        [Console]::Out.WriteLine(('WAKE {0:N2} {1}' -f $res.Confidence, $res.Text)); [Console]::Out.Flush()
    }
}
