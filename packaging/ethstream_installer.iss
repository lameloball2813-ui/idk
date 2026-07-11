; ==========================================================================
;  EthStream Server - Inno Setup installer script
;
;  Build with:  ISCC packaging\ethstream_installer.iss
;  (or let packaging\build_windows.bat call it automatically)
;
;  Produces: Output\EthStreamServer-Setup.exe
;
;  Installs the PyInstaller one-folder build from dist\EthStreamServer\ into
;  Program Files, creates Start-menu + desktop shortcuts, and adds a Windows
;  Firewall rule so the Mac can reach the streaming ports.
; ==========================================================================

#define AppName "EthStream Server"
#define AppVersion "0.1.0"
#define AppPublisher "EthStream"
#define AppExeName "EthStreamServer.exe"
#define AppURL "https://github.com/lameloball2813-ui/idk"

[Setup]
AppId={{B7E4B1B2-2A3C-4E5F-9A1D-EE11EE22EE33}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
DefaultDirName={autopf}\EthStream
DefaultGroupName=EthStream
DisableProgramGroupPage=yes
OutputBaseFilename=EthStreamServer-Setup
OutputDir=Output
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
; A logged-in desktop session is required for screen capture; install per-user
; is fine, but Program Files needs admin.
PrivilegesRequired=admin
UninstallDisplayIcon={app}\{#AppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "firewall"; Description: "Add Windows Firewall rules (recommended)"; GroupDescription: "Networking:"

[Files]
; The entire PyInstaller one-folder output.
Source: "..\dist\EthStreamServer\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\EthStream Server"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Uninstall EthStream Server"; Filename: "{uninstallexe}"
Name: "{autodesktop}\EthStream Server"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
; Open firewall for the control (TCP) and video/audio (UDP) ports.
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""EthStream TCP"" dir=in action=allow protocol=TCP localport=9000"; \
  Flags: runhidden; Tasks: firewall
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""EthStream UDP"" dir=in action=allow protocol=UDP localport=9001-9002"; \
  Flags: runhidden; Tasks: firewall
; Offer to launch after install.
Filename: "{app}\{#AppExeName}"; Description: "Launch EthStream Server"; \
  Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""EthStream TCP"""; Flags: runhidden
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""EthStream UDP"""; Flags: runhidden
