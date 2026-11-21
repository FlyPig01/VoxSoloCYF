#ifndef SourceRoot
  #error SourceRoot must point to a verified VoxSoloCYF bundle
#endif
#ifndef OutputRoot
  #error OutputRoot must be supplied by the installer builder
#endif
#ifndef ProductVersion
  #error ProductVersion must match the verified bundle
#endif
#ifndef LanguageFile
  #define LanguageFile "compiler:Languages\ChineseSimplified.isl"
#endif

[Setup]
AppId=VoxSoloCYF
AppName=VoxSoloCYF
AppVersion={#ProductVersion}
DefaultDirName={localappdata}\Programs\VoxSoloCYF
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
DisableProgramGroupPage=yes
DisableStartupPrompt=yes
AllowRootDirectory=no
AllowUNCPath=no
AllowNetworkDrive=no
CloseApplications=yes
CloseApplicationsFilter=VoxSoloCYF.exe,VoxSoloWorker.exe
RestartApplications=no
UninstallDisplayIcon={app}\VoxSoloCYF.exe
SetupIconFile={#SourceRoot}\ui\assets\app-icon.ico
OutputDir={#OutputRoot}
OutputBaseFilename=VoxSoloCYF-Setup
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=yes
DiskSliceSize=max
SlicesPerDisk=1

[Languages]
Name: "chinesesimp"; MessagesFile: "{#LanguageFile}"

[Files]
Source: "{#SourceRoot}\VoxSoloCYF.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\manifest.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\ui\*"; DestDir: "{app}\ui"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\ui-runtime\*"; DestDir: "{app}\ui-runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\worker\*"; DestDir: "{app}\worker"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\models\*"; DestDir: "{app}\models"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\VoxSoloCYF"; Filename: "{app}\VoxSoloCYF.exe"

[Run]
Filename: "{app}\VoxSoloCYF.exe"; Description: "打开 VoxSoloCYF"; Flags: postinstall skipifsilent nowait

[Code]
function CloseVoxSolo(): Boolean;
var
  Exe, AppDir: String;
  Code: Integer;
begin
  AppDir := ExpandConstant('{app}');
  Exe := AppDir + '\VoxSoloCYF.exe';
  Result := not FileExists(Exe);
  if not Result then
    Result := Exec(Exe, '--request-quit', AppDir, SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  AppDir, RegisteredDir: String;
begin
  Result := '';
  AppDir := ExpandConstant('{app}');
  if FileExists(AppDir + '\VoxSoloCYF.exe') then begin
    if not RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\VoxSoloCYF_is1',
                               'InstallLocation', RegisteredDir) or
       (CompareText(RemoveBackslashUnlessRoot(RegisteredDir), RemoveBackslashUnlessRoot(AppDir)) <> 0) then begin
      Result := '这个目录已有便携版 VoxSoloCYF。请选择新的安装目录，原目录里的音色和设置可继续使用。';
      Exit;
    end;
  end;
  if not CloseVoxSolo() then
    Result := '请先完全退出当前目录中的 VoxSoloCYF，再继续安装。';
end;

function InitializeUninstall(): Boolean;
var
  AppDir, Worker: String;
  Code, Choice, SettingsCode: Integer;
begin
  Result := True;
  AppDir := ExpandConstant('{app}');
  Worker := AppDir + '\worker\VoxSoloWorker.exe';
  if not Exec(Worker, '--root "' + AppDir + '" --check-default-input', AppDir, SW_HIDE,
              ewWaitUntilTerminated, Code) then
    Code := 13;

  if Code = 12 then begin
    Log('A Windows default capture role still uses VB-CABLE');
    if not UninstallSilent then begin
      Choice := TaskDialogMsgBox('Windows 默认麦克风仍使用 VB-CABLE',
        '卸载会停止 VoxSoloCYF 输出。你可以打开录制设备设置，切回实体麦克风后再卸载，也可以继续卸载。',
        mbInformation, MB_YESNOCANCEL, ['打开录制设备设置', '继续卸载', '取消卸载'], 0);
      Result := Choice = IDNO;
      if Choice = IDYES then
        Exec(ExpandConstant('{sys}\control.exe'), 'mmsys.cpl,,1', '', SW_SHOWNORMAL, ewNoWait, SettingsCode);
    end;
  end else if Code <> 0 then begin
    Log('Could not verify Windows default capture roles');
    if not UninstallSilent then
      Result := MsgBox('暂时无法检查 Windows 默认麦克风。卸载会停止 VoxSolo 的声音，VB-CABLE 驱动将保留。是否继续？',
                       mbConfirmation, MB_YESNO) = IDYES;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) and not CloseVoxSolo() then begin
    if not UninstallSilent then
      MsgBox('请先完全退出当前目录中的 VoxSoloCYF，再重新卸载。', mbError, MB_OK);
    Abort;
  end;
end;
