; FASTBOT installer (Inno Setup 6) — wraps the PyInstaller one-dir build.
; Build the app first (build_windows.bat stages dist\fastbot), then compile
; this script with ISCC.exe. Requires no admin rights: installs per-user
; under %LOCALAPPDATA%\Programs\FASTBOT. User data (vault, caches) lives in
; %LOCALAPPDATA%\FASTBOT and is NOT removed by the uninstaller.

#define MyAppName "FASTBOT"
#define MyAppVersion "0.1.0"
#define MyAppExeName "fastbot.exe"
#define DistDir "..\dist\fastbot"

[Setup]
AppId={{8F3A5C21-7B44-4E2A-9D1C-2B6E5A0F1001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=FASTBOT
DefaultDirName={localappdata}\Programs\FASTBOT
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=FASTBOT-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch FASTBOT"; Flags: nowait postinstall skipifsilent
