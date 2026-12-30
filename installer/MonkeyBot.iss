; MonkeyBot Windows installer (Inno Setup 6).
;
; Build with scripts\build_installer.ps1, which reads APP_VERSION from
; app\version.py (the single source of truth) and passes it as
; /DMyAppVersion. The fallback below must match app\version.py; a test
; guards that. No code-signing certificate is configured: the installer
; is unsigned, so Windows SmartScreen may warn on first run. Signing is
; a deliberate release-time decision (see docs\INSTALL.md), not baked in.
;
; The payload is the source checkout minus user/runtime state (.git,
; .venv, data, .env, caches). Post-install runs install_windows.ps1,
; which creates the venv, installs dependencies, and creates the
; Desktop / Start Menu shortcuts. Python 3.11+ and Git must already be
; installed (install.ps1 is the path that bootstraps those via winget).

#ifndef MyAppVersion
  #define MyAppVersion "0.6.0"
#endif
#define MyAppName "MonkeyBot"
#define MyAppPublisher "Ant Legion Multiverse"
#define MyAppURL "https://github.com/AntonioRose-design/monkey-bot"
#define SourceRoot ".."

[Setup]
; Keep this AppId stable across versions so upgrades replace in place.
AppId={{8F3A2C41-6B7D-4E19-9A52-1D0C5E7B44A1}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={localappdata}\MonkeyBot\app
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=MonkeyBot-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; The generated monkeybot_desktop.ico only exists after
; scripts\generate_universe_icons.py runs; build_installer.ps1 runs it
; first when Pillow is available. No SetupIconFile here so a clean
; checkout still compiles.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create Desktop shortcuts (via MonkeyBot setup)"; GroupDescription: "Shortcuts:"
Name: "launchafter"; Description: "Launch Ant Legion Multiverse when setup finishes"; GroupDescription: "Finish:"

[Files]
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; \
  Excludes: ".git\*,.venv\*,venv\*,data\*,.env,__pycache__\*,*\__pycache__\*,dist\*,build\*,.mypy_cache\*,.ruff_cache\*,.pytest_cache\*,htmlcov\*,*.pyc,coverage.xml,coverage.txt"

[Run]
; Create venv + dependencies + shortcuts; -NoLaunch because the launch
; step below is a separate, user-visible task.
Filename: "powershell.exe"; \
  Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install_windows.ps1"" -NoLaunch"; \
  WorkingDir: "{app}"; StatusMsg: "Setting up MonkeyBot (Python environment and shortcuts)..."; \
  Flags: waituntilterminated
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m app.universe_desktop_launcher"; \
  WorkingDir: "{app}"; Description: "Launch Ant Legion Multiverse"; \
  Flags: nowait postinstall skipifsilent; Tasks: launchafter

[UninstallDelete]
; Remove only what setup generated. data\ and .env are the user's and
; are deliberately left behind; delete %LOCALAPPDATA%\MonkeyBot by hand
; for a full wipe (docs\INSTALL.md).
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\assets\icons"
