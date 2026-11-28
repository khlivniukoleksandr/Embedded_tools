; Інсталятор Windows (Inno Setup 6). Збирається в CI:
;   iscc /DAppVersion=1.0.0 /DSourceDir=..\..\dist\dev-toolkit /DOutDir=..\..\release packaging\windows\installer.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\dev-toolkit"
#endif
#ifndef OutDir
  #define OutDir "..\..\release"
#endif

[Setup]
AppId={{6E3C2B7A-5D1F-4C1E-9B7A-2F0D5E8C4A11}
AppName=Embedded Dev Toolkit
AppVersion={#AppVersion}
AppPublisher=Embedded Dev Toolkit
AppPublisherURL=https://github.com/khlivniukoleksandr/Embedded_tools
DefaultDirName={autopf}\Embedded Dev Toolkit
DefaultGroupName=Embedded Dev Toolkit
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutDir}
OutputBaseFilename=Dev_Toolkit-{#AppVersion}-windows-x64-setup
SetupIconFile=..\icons\app.ico
UninstallDisplayIcon={app}\dev-toolkit.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Embedded Dev Toolkit"; Filename: "{app}\dev-toolkit.exe"
Name: "{autodesktop}\Embedded Dev Toolkit"; Filename: "{app}\dev-toolkit.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\dev-toolkit.exe"; Description: "{cm:LaunchProgram,Embedded Dev Toolkit}"; Flags: nowait postinstall skipifsilent
