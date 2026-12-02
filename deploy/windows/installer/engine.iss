; DeviceHub Agent - file engine.
;
; Built by deploy/windows/build-agent-installer.ps1 and embedded in the WPF
; setup app (DeviceHubSetup.exe), which runs it silently. People never see
; this installer's own pages: the setup app shows the screens, checks the
; server and token, writes agent.env and creates the scheduled task.
;
; This engine only:
;   - copies the PyInstaller build to {autopf}\DeviceHub Agent
;   - copies the setup app there too (it is the uninstall screen), with the
;     licence texts of the fonts it embeds
;   - registers DeviceHub Agent under Windows "Apps" and provides the
;     silent uninstaller the setup app calls when uninstalling
;   - removes the folders of the old PowerShell-based install
;
; It never creates {commonappdata}\DeviceHub (settings and logs): the setup app
; does, with a locked-down access list.
;
; Defines passed by the build script: AppVersion, AgentDir, SetupExe, OutputDir, IconFile.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: Windows uses it to recognise updates of the same app.
AppId={{6B3C1E52-7F4A-4C3B-9A1E-2D8F0C5B7A41}
AppName=DeviceHub Agent
AppVersion={#AppVersion}
AppVerName=DeviceHub Agent {#AppVersion}
AppPublisher=DeviceHub
DefaultDirName={autopf}\DeviceHub Agent
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=DeviceHubAgentEngine
Compression=lzma2/max
SolidCompression=yes
; The setup app stops the agent first; never ask about files in use.
CloseApplications=no
RestartApplications=no
UninstallDisplayName=DeviceHub Agent
UninstallDisplayIcon={app}\DeviceHubSetup.exe
SetupLogging=yes
SetupIconFile={#IconFile}

[Files]
Source: "{#AgentDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SetupExe}"; DestDir: "{app}"; DestName: "DeviceHubSetup.exe"; Flags: ignoreversion
; The setup app embeds Inter, Noto Sans TC and JetBrains Mono (SIL OFL 1.1, see
; deploy/windows/setup/make_fonts.py); the licence has to go with them. Relative
; sources resolve against this script's folder.
Source: "..\..\..\server\app\static\fonts\inter-LICENSE.txt"; DestDir: "{app}\licenses"; DestName: "Inter-OFL.txt"; Flags: ignoreversion
Source: "..\..\..\server\app\static\fonts\noto-sans-tc-5.3.1\LICENSE.txt"; DestDir: "{app}\licenses"; DestName: "NotoSansTC-OFL.txt"; Flags: ignoreversion
Source: "..\..\..\server\app\static\fonts\jetbrains-mono-LICENSE.txt"; DestDir: "{app}\licenses"; DestName: "JetBrainsMono-OFL.txt"; Flags: ignoreversion

[InstallDelete]
; Leftovers of a previous version's bundled files.
Type: filesandordirs; Name: "{app}\_internal"
; The old PowerShell install kept Python and a venv here. agent.env and logs\ stay.
Type: filesandordirs; Name: "{commonappdata}\DeviceHub\python"
Type: filesandordirs; Name: "{commonappdata}\DeviceHub\agent"

[UninstallRun]
; Normally the setup app has already removed the task before it runs this
; uninstaller (then these do nothing). They are for an uninstall that bypasses it
; (unins000.exe run directly, or a silent uninstall through QuietUninstallString,
; e.g. winget): without them the SYSTEM task stays behind and the running agent
; keeps its files locked. Like the setup app's 「保留設定」, agent.env and logs\
; are kept and the token is not revoked; see docs/agent-windows.md.
; Full paths: this runs elevated. Exit codes are not checked by Inno here.
Filename: "{sys}\schtasks.exe"; Parameters: "/Change /TN ""\DeviceHub\DeviceHub Agent"" /Disable"; Flags: runhidden; RunOnceId: "DisableAgentTask"
Filename: "{sys}\schtasks.exe"; Parameters: "/End /TN ""\DeviceHub\DeviceHub Agent"""; Flags: runhidden; RunOnceId: "EndAgentTask"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""\DeviceHub\DeviceHub Agent"" /F"; Flags: runhidden; RunOnceId: "DeleteAgentTask"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM devicehub-agent.exe"; Flags: runhidden; RunOnceId: "StopAgent"

; No [Dirs] entry for {commonappdata}\DeviceHub: Inno's Permissions can only add
; access, not turn off the inherited "Users may create files" from ProgramData.
; The setup app creates and locks that folder (SYSTEM + Administrators only,
; inheritance off, owner Administrators) before running this engine, and creates
; logs\ inside it; see DataFolder in deploy/windows/setup/Core.cs.
