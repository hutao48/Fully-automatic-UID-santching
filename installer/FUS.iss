; FUS Inno Setup 安装脚本
#define MyAppName "FUS"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "hutao48"
#define MyAppExeName "FUS.exe"
#define MyAppURL "https://github.com/hutao48/Fully-automatic-UID-santching"

[Setup]
AppId={{C03E6EB4-1705-4456-8FBF-A9C1B0E2E037}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
OutputDir=..\dist\installer
OutputBaseFilename=FUS-Setup-{#MyAppVersion}
SetupIconFile=..\assets\fus.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
UninstallDisplayIcon={app}\{#MyAppExeName}
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoCompany={#MyAppPublisher}

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "..\dist\app\FUS.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\app\FUS-CLI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\app\config.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\app\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\app\templates\*"; DestDir: "{app}\templates"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\app\tools\ocr_windows.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "..\dist\app\FUS_runtime\*"; DestDir: "{app}\FUS_runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\app\FUS_CLI_runtime\*"; DestDir: "{app}\FUS_CLI_runtime"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\FUS"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\FUS 命令行"; Filename: "{app}\FUS-CLI.exe"
Name: "{group}\卸载 FUS"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FUS"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 FUS"; Flags: nowait postinstall skipifsilent