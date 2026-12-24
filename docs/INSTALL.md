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

## Pinned dependencies (what the installer actually installs)

User installs are pinned, never floating. `install_windows.ps1` and
`install_linux.sh` install `requirements-runtime.lock` — the complete
exact-version runtime closure of `requirements-desktop.txt` (plus the
Linux PyQt6-WebEngine stack) — with `pip install --no-deps`, constrained
by `requirements.lock` and `constraints.txt`. Consequences, all
deliberate:

- **No dev tools on a user PC.** playwright/mypy/ruff/coverage/httpx
  live only in `requirements-dev.txt` / the CI lock
  (`requirements.lock`, compiled from the dev file). The desktop file
  no longer includes the dev file.
- **One OpenCV build.** Only `opencv-python-headless` (4.14.0.94) is
  installed; it provides the `cv2` module. `rapidocr-onnxruntime`
  declares the GUI `opencv-python` build transitively, which used to
  float to 5.1.0.95 next to headless 4.14 — two builds overwriting the
  same package. The runtime lock omits the GUI build and `--no-deps`
  stops pip pulling it back; `constraints.txt` pins it to the headless
  version for any resolving install path. The installers also uninstall
  a leftover GUI build from older installs before installing. OpenCV
  5.x is **not** adopted blind: routine vision must be tested against
  it first. (Known cosmetic consequence: `pip check` reports
  `rapidocr-onnxruntime requires opencv-python, which is not
  installed` — that is this deliberate omission; `import cv2` is
  served by the headless build.)
- **Explicit `onnxruntime==1.32.0`** in `requirements.txt` (was
  transitive-only via RapidOCR, so it could drift unnoticed).
- **RapidOCR migration: code adapter done, package pin staged.** All OCR
  paths (UI brain and the fast screen inspector) load through
  `app/ocr_second_pass.py`, which prefers the successor `rapidocr` 3.x
  package and falls back to `rapidocr-onnxruntime==1.4.4`. The installer
  still pins 1.4.4 exactly: bumping the lock to `rapidocr==3.10.1`
  (Apache-2.0, headless OpenCV) happens only with a regenerated lock
  plus OCR model re-test on a real PC frame set — declaring it earlier
  would silently disable RapidOCR at runtime. See
  `docs/TECH_FREE_STACK.md`.
- **Tesseract is optional and non-fatal.** `pytesseract` is only a
  wrapper. On Windows the installer checks for `tesseract.exe`
  (`TESSERACT_CMD`, PATH, standard Program Files locations) and, if
  missing, tries `winget install --id UB-Mannheim.TesseractOCR -e`
  (`MONKEYBOT_SKIP_TESSERACT=1` opts out); on Linux it
  tries the `tesseract-ocr` apt package. Failure only warns: RapidOCR
  is the primary engine and Tesseract-backed paths report unavailable
  until the executable exists.
- **YOLO/Ultralytics is training-only, AGPL-3.0, shadow/eval only**
  (`requirements-optional.txt`, never installed by the installer; see
  `docs/HUD_YOLO.md`). No YOLO model is shipped in the installer or
  release payload, and detection must not depend on one until the
  licensing call for closed paid use is made.

Regenerating the locks after a declaration bump: the exact commands
are in the headers of `requirements.lock` and
`requirements-runtime.lock`; delete any `opencv-python` entry the
resolver re-adds, and keep the two locks' shared versions identical
(the runtime compile is constrained by `requirements.lock`).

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
