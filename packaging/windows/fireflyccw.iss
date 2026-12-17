; Inno Setup 6 installer script for FireFlyCCW (Windows)
; Built via scripts/build_windows_release.py

#ifndef MyAppVersion
  #define MyAppVersion "0.4.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\staging\installer"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist\release"
#endif
#ifndef OutputBaseFilename
  #define OutputBaseFilename "FireFlyCCW-v0.4.0-windows-setup"
#endif

[Setup]
AppId={{8D6B2A1E-5B7C-4F1D-9E6A-2A3B4C5D6E7F}
AppName=FireFlyCCW
AppVersion={#MyAppVersion}
AppPublisher=FireFlyCCW
AppPublisherURL=https://github.com/whereareme/FireFlyCCW
AppSupportURL=https://github.com/whereareme/FireFlyCCW/issues
AppUpdatesURL=https://github.com/whereareme/FireFlyCCW/releases
DefaultDirName={autopf}\FireFlyCCW
DefaultGroupName=FireFlyCCW
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
LicenseFile={#SourceDir}\LICENSE
InfoBeforeFile={#SourceDir}\INSTALL-NOTICE.txt
SetupIconFile={#SourceDir}\app\firefly_avatar.ico
UninstallDisplayIcon={app}\app\firefly_avatar.ico
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut (FireFlyCCW)"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\FireFlyCCW"; Filename: "{app}\FireFlyCCW.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\firefly_avatar.ico"
Name: "{group}\Repair FireFlyCCW Environment"; Filename: "{app}\FireFlyCCW.exe"; Parameters: "--repair"; WorkingDir: "{app}"; IconFilename: "{app}\app\firefly_avatar.ico"
Name: "{group}\Open FireFlyCCW Logs"; Filename: "{app}\open-logs.cmd"; WorkingDir: "{app}"
Name: "{group}\Quick Start Guide"; Filename: "{app}\README-Windows.txt"; WorkingDir: "{app}"
Name: "{group}\Uninstall FireFlyCCW"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FireFlyCCW"; Filename: "{app}\FireFlyCCW.exe"; WorkingDir: "{app}"; IconFilename: "{app}\app\firefly_avatar.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\FireFlyCCW.exe"; Description: "Launch FireFlyCCW now (first run shows a progress bar while preparing dependencies)"; Flags: nowait postinstall skipifsilent shellexec

[UninstallDelete]
; Remove managed runtime environment while preserving user data under %APPDATA%\FireFlyCCW\.fireflycw
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\app\qt"
