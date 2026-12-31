; Capy Space for Windows: a per-user installer (no administrator rights) built from a release tag.
;
; It copies Capy's code to %LOCALAPPDATA%\MyRecall, the same place a git install uses, then runs install.ps1. That
; script sets up the Python environment and downloads the verified native components and the AI models. The wizard
; shows each download and the model terms first, and nothing is fetched until you agree.
;
; Built by .github/workflows/windows-installer.yml:
;   iscc /DAppVersion=0.1.11 /DSourceDir=<staged tree> /DReleaseRepo=bschmidy10/capy-space installer\CapySpace.iss

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\installer-stage"
#endif
#ifndef ReleaseRepo
  #define ReleaseRepo "bschmidy10/capy-space"
#endif

[Setup]
AppId={{6F0F3B8A-2B7E-4C1E-9C0D-CA9A5BACE001}
AppName=Capy Space
AppVersion={#AppVersion}
AppVerName=Capy Space {#AppVersion}
AppPublisher=Capy Space
AppPublisherURL=https://github.com/{#ReleaseRepo}
AppSupportURL=https://github.com/{#ReleaseRepo}/issues
AppUpdatesURL=https://github.com/{#ReleaseRepo}/releases
DefaultDirName={localappdata}\MyRecall
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible arm64
ArchitecturesInstallIn64BitMode=x64compatible arm64
OutputBaseFilename=CapySpace-Setup
OutputDir=..\build
SetupIconFile={#SourceDir}\app\assets\myrecall.ico
UninstallDisplayIcon={app}\app\assets\myrecall.ico
UninstallDisplayName=Capy Space
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
RestartApplications=no
; A git install in the same folder keeps working; the installer only replaces the files it ships.
DirExistsWarning=no

[Messages]
WelcomeLabel2=This sets up Capy Space, your private, on-device assistant, for your Windows account.%n%nYour screen history and settings stay on this PC. Capy searches the web for some questions, and you can turn automatic searches off in Ask Capy.

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[UninstallRun]
; Keeps your screen history, settings and downloaded models unless you remove them with uninstall.ps1.
Filename: "powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\uninstall.ps1"" -Yes -KeepData -KeepModels"; \
  Flags: runhidden waituntilterminated; RunOnceId: "CapyUninstall"

[UninstallDelete]
Type: files; Name: "{app}\setup.log"

[Code]
var
  DownloadsPage: TInputOptionWizardPage;
  SetupFailed: Boolean;

function SkipSetupScript(): Boolean;
begin
  // /NOSETUP installs the files only (used by CI's smoke test and for repairs run by hand).
  Result := ExpandConstant('{param:NOSETUP|0}') = '1';
end;

function InstallFlags(): String;
begin
  Result := '';
  if (DownloadsPage <> nil) and (not DownloadsPage.Values[1]) then
    Result := Result + ' -NoOptional';
  if (DownloadsPage <> nil) and DownloadsPage.Values[2] then
    Result := Result + ' -InstallPrerequisites';
end;

procedure RunSetupScript();
var
  Script, SetupLog, Pause, Command: String;
  ResultCode: Integer;
begin
  // The paths go inside single-quoted PowerShell strings, where an apostrophe (C:\Users\O'Brien) is written twice.
  Script := ExpandConstant('{app}\install.ps1');
  StringChangeEx(Script, #39, #39#39, True);
  SetupLog := ExpandConstant('{app}\setup.log');
  StringChangeEx(SetupLog, #39, #39#39, True);
  // Nobody is there to press Enter during a silent install or update.
  Pause := '';
  if not WizardSilent then
    Pause := 'Read-Host ''Press Enter to close'' | Out-Null; ';
  // install.ps1 shows its own progress. -Yes answers the download questions the wizard already asked.
  // Started from PowerShell 7 (an update can be), setup inherits its module path, and Windows PowerShell then loads the
  // wrong modules and loses commands such as Get-FileHash. Go back to the PC's own path.
  Command := '$env:PSModulePath = [Environment]::GetEnvironmentVariable(''PSModulePath'', ''Machine''); ' +
    'try { Start-Transcript -Path ''' + SetupLog + ''' -Force | Out-Null } catch { }; ' +
    'try { & ''' + Script + ''' -Yes' + InstallFlags() + '; exit 0 } catch { ' +
    'Write-Host (''Setup stopped: '' + $_.Exception.Message + '' (line '' + $_.InvocationInfo.ScriptLineNumber + '')''); ' +
    'Write-Host ''Fix the problem above, then run Capy Space setup again.''; ' + Pause + 'exit 1 }';
  WizardForm.StatusLabel.Caption := 'Setting up Python, the search engine and the AI models...';
  if Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -ExecutionPolicy Bypass -Command "' + Command + '"', '', SW_SHOWNORMAL, ewWaitUntilTerminated,
      ResultCode) then
    SetupFailed := ResultCode <> 0
  else
    SetupFailed := True;
  Log(Format('install.ps1 finished with code %d', [ResultCode]));
end;

function GetCustomSetupExitCode(): Integer;
begin
  // The files are in place but Capy can't run yet: tell whoever started setup (update.ps1, CI).
  Result := 0;
  if SetupFailed then
    Result := 20;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and SetupFailed then
    WizardForm.FinishedLabel.Caption := 'Capy Space isn''t ready yet: setting up Python, the engine or the AI models ' +
      'stopped early. Run this setup again to continue. Details are in ' + ExpandConstant('{app}\setup.log') + '.';
end;

function SilentDownloadsAccepted(): Boolean;
begin
  // A silent update (update.ps1) covers downloads this PC's owner agreed to at first install. A first silent install
  // has to say so itself with /ACCEPTDOWNLOADS=1.
  Result := (ExpandConstant('{param:ACCEPTDOWNLOADS|0}') = '1') or
    FileExists(ExpandConstant('{localappdata}\MyRecall\capy-release.json'));
  if not Result then
    Log('Stopped: a first silent install needs /ACCEPTDOWNLOADS=1 to agree to the downloads.');
end;

procedure InitializeWizard();
begin
  DownloadsPage := CreateInputOptionPage(wpReady,
    'Downloads', 'Capy Space downloads its engine and AI models once.',
    'Capy needs Python 3.11 and the .NET 9 Desktop Runtime. Install them yourself or choose WinGet below. ' +
    'Windows may ask for administrator permission or license acceptance.' + #13#10 + #13#10 +
    'Capy Space will download: llama.cpp from GitHub (about 30 MB), its native components from this release, the ' +
    'search model EmbeddingGemma 300M (about 330 MB, Gemma Terms of Use: ai.google.dev/gemma/terms) and the chat ' +
    'model Gemma 4 E4B (about 5 GB, Apache-2.0).',
    False, False);
  DownloadsPage.Add('I agree to these downloads and the Gemma Terms of Use for the search model');
  DownloadsPage.Add('Also download optional photo search (EmbeddingGemma 2, about 825 MB)');
  DownloadsPage.Add('Use WinGet for missing Python 3.11 and .NET 9 Desktop Runtime');
  DownloadsPage.Values[2] := False;
  DownloadsPage.Values[0] := False;
  DownloadsPage.Values[1] := False;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = DownloadsPage.ID) and SkipSetupScript();
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = DownloadsPage.ID) and (not DownloadsPage.Values[0]) then
  begin
    // Setup also "clicks" through this page when silent, where a message box would wait for someone to close it.
    if WizardSilent then
    begin
      Result := SilentDownloadsAccepted();
      Exit;
    end;
    MsgBox('Capy Space needs these downloads to work. Agree to continue, or cancel to install later.', mbInformation, MB_OK);
    Result := False;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // Record which release this is, so install.ps1 fetches matching native components and update.ps1 can compare.
  if CurStep = ssPostInstall then
  begin
    SaveStringToFile(ExpandConstant('{app}\capy-release.json'),
      '{"repo": "{#ReleaseRepo}", "version": "{#AppVersion}", "tag": "v{#AppVersion}", "source": "installer"}', False);
    if not SkipSetupScript() then
      RunSetupScript();
  end;
end;
