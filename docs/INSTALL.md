# Installing and updating MonkeyBot

MonkeyBot's version lives in exactly one place: `APP_VERSION` in
[`app/version.py`](../app/version.py). The API, health endpoint, desktop
UI, installer, and update checker all read it from there.

## Windows — one-click install (recommended)

Open PowerShell and run:

```powershell
irm https://raw.githubusercontent.com/AntonioRose-design/monkey-bot/main/install.ps1 | iex
```

[`install.ps1`](../install.ps1) then:

1. Installs Git / Python 3.11+ via winget if they are missing (you see
   and accept the winget prompts).
2. Clones MonkeyBot into `%LOCALAPPDATA%\MonkeyBot\app` — or, if a clean
   checkout already exists there, fast-forwards it. **A checkout with
   local changes is never overwritten**; the script stops and tells you.
3. Runs [`install_windows.ps1`](../install_windows.ps1), which creates
   the `.venv`, installs dependencies, generates icons, creates the
   Desktop / Start Menu shortcuts (Ant Legion Universe, MonkeyBot
   Desktop, Monkey MultiPlayer), and launches the app.

Options: `-InstallDir <path>` for a different location, `-NoLaunch` to
install without opening the app. If you already cloned the repo by hand,
just run `install_windows.ps1` inside the clone — same setup.

**Updating:** re-run the one-click command above, or accept the in-app
update prompt (below). Your `data\` folder, `.env`, and `.venv` are
preserved across updates.

## Windows — installer .exe (for handing to other people)

[`installer/MonkeyBot.iss`](../installer/MonkeyBot.iss) is an Inno
Setup 6 script. It installs the source into
`%LOCALAPPDATA%\MonkeyBot\app` (per-user, no admin), then runs
`install_windows.ps1 -NoLaunch` to build the venv and shortcuts. Git
and Python 3.11+ must already be on the machine — the one-click
`install.ps1` above is the path that bootstraps those.

Build it (Windows, Inno Setup 6 installed):

```powershell
winget install --id JRSoftware.InnoSetup -e   # once
powershell -ExecutionPolicy Bypass -File .\scripts\build_installer.ps1
# -> dist\MonkeyBot-Setup-<version>.exe
```

The build script reads the version from `app/version.py`; nothing is
signed, uploaded, or published automatically.

> **Unsigned installer:** there is no code-signing certificate yet, so
> Windows SmartScreen may show "Windows protected your PC" on first
> run. Users click **More info → Run anyway**. Adding signing later is
> a release-time decision: buy/obtain a certificate, sign
> `dist\MonkeyBot-Setup-*.exe` (and ideally the Inno uninstaller via
> `SignTool` in the .iss), and keep the certificate out of the repo.

Uninstalling removes the app and its `.venv` but deliberately leaves
`data\` and `.env` behind. For a full wipe, delete
`%LOCALAPPDATA%\MonkeyBot` after uninstalling.

## Auto-update: check, prompt, fast-forward

[`app/update_check.py`](../app/update_check.py) is the one update path
for git-checkout installs:

- **Check** — compares `APP_VERSION` against the latest GitHub release
  (`AntonioRose-design/monkey-bot`) and the checkout against
  `origin/main` (`git fetch` only; the working tree is untouched). The
  `origin` URL must actually point at that repo, or the check refuses.
- **Prompt** — the desktop app checks in the background after the
  window opens and asks before applying anything. Nothing is ever
  pulled silently. `MONKEYBOT_UPDATE_MODE` controls this: `prompt`
  (default), `check` (log/notify only), `off`.
- **Apply** — fast-forward only (`git pull --ff-only origin main`),
  re-checked immediately before pulling. A dirty tracked tree or a
  diverged history blocks the update with an explanation; the updater
  never stashes, resets, or force-checks-out your work. Offline is a
  normal state: the installed checkout just keeps running.

Manual use:

```powershell
.venv\Scripts\python -m app.update_check            # check only
.venv\Scripts\python -m app.update_check --json     # machine-readable
.venv\Scripts\python -m app.update_check --apply    # prompt, then update
```

Exit codes: `0` up to date / applied / declined, `10` update
available, `2` blocked or offline. After an update, restart MonkeyBot
to run the new code. Installs that are not git checkouts (the .exe
installer payload) update by running the newer installer; the checker
still reports when a newer release exists.

## Cutting a release (maintainer checklist)

Nothing here is automated on purpose — publishing is a human decision.

1. Bump `APP_VERSION` in `app/version.py` (only place).
2. Merge to `main` with green CI; smoke-test a fresh
   `install.ps1` run and one launch on a real Windows machine.
3. Build the installer: `scripts\build_installer.ps1` →
   `dist\MonkeyBot-Setup-<version>.exe`. Test it under a clean Windows
   user profile.
4. Tag `v<version>` on the release commit and create the GitHub
   release with that tag, attaching the installer .exe. The tag must
   match `APP_VERSION` — that is what installed copies compare against.
5. Optional, when a certificate exists: sign the installer before
   attaching it. Never commit certificates or keys to the repo.
