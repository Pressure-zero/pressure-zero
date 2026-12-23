; Inno Setup script for Pressure Zero — compiled by pz_build/build.py:
;   ISCC /DAppVersion=<x> /DSourceDir=<build\dist\Pressure Zero> /O<out> installer.iss
; Per-user install (no admin, no UAC) to %LOCALAPPDATA%\Programs\Pressure Zero. Unsigned.
#define AppName "Pressure Zero"
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E0C2C7B-3F64-4C1E-9A7D-5B2F8E1D4A90}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Pressure Zero (free software, AGPL)
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputBaseFilename=PressureZero-Setup-{#AppVersion}
SetupIconFile=pressure_zero.ico
UninstallDisplayIcon={app}\Pressure Zero.exe
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
InfoBeforeFile=release\before_install.txt
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
AppMutex=Local\PressureZeroApp
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Pressure Zero.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Pressure Zero.exe"; Tasks: desktopicon
Name: "{autoprograms}\{#AppName} — Read me"; Filename: "{app}\README.txt"

[Run]
Filename: "{app}\Pressure Zero.exe"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
    MsgBox('Pressure Zero has been removed. Your documents, index, history and settings were NOT removed: they are in '
      + ExpandConstant('{localappdata}\Pressure Zero') + ' (or the data folder you chose in the app). '
      + 'Delete that folder yourself if you no longer need it. API keys stay in Windows Credential Manager '
      + '(entries named "Pressure Zero") until you remove them in the app or in Credential Manager.',
      mbInformation, MB_OK);
end;
