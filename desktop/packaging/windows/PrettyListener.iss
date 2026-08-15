#ifndef MyAppVersion
  #error MyAppVersion is required
#endif
#ifndef PayloadDir
  #error PayloadDir is required
#endif
#ifndef ReleaseDir
  #error ReleaseDir is required
#endif
#ifndef AppIcon
  #error AppIcon is required
#endif
#ifndef ArtifactFlavor
  #define ArtifactFlavor ""
#endif

[Setup]
AppId={{E0951D62-69B7-4B89-B25C-4CA90AC97C17}
AppName=Pretty Listener
AppVersion={#MyAppVersion}
AppPublisher=Pretty Listener
DefaultDirName={localappdata}\Programs\Pretty Listener
DefaultGroupName=Pretty Listener
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#ReleaseDir}
OutputBaseFilename=PrettyListener-{#MyAppVersion}{#ArtifactFlavor}-windows-x64-setup
SetupIconFile={#AppIcon}
UninstallDisplayIcon={app}\PrettyListener.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SignTool=prettylistenersign
SignedUninstaller=yes

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Pretty Listener"; Filename: "{app}\PrettyListener.exe"
Name: "{autodesktop}\Pretty Listener"; Filename: "{app}\PrettyListener.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Run]
Filename: "{app}\PrettyListener.exe"; Description: "Launch Pretty Listener"; Flags: nowait postinstall skipifsilent

; User data lives under %LOCALAPPDATA%\Pretty Listener and is intentionally
; outside {app}, so upgrade and uninstall never remove conversations or models.
