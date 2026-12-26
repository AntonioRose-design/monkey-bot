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
  installed; it provides the `cv2` module. The old
  `rapidocr-onnxruntime` declared the GUI `opencv-python` build
  transitively, which used to float to 5.1.0.95 next to headless 4.14
  — two builds overwriting the same package. `rapidocr` 3.x declares
  the headless build itself, so nothing pulls the GUI build now;
  `constraints.txt` still pins it to the headless version as a guard
  for any resolving install path, and the installers uninstall a
  leftover GUI build (and the legacy `rapidocr-onnxruntime` package)
  from older installs before installing. OpenCV 5.x is **not** adopted
  blind: routine vision must be tested against it first.
- **Explicit `onnxruntime==1.32.0`** in `requirements.txt`: `rapidocr`
  3.x does not declare it (onnxruntime is its default engine backend,
  chosen at runtime), so the pin is what guarantees an inference
  engine in a fresh install.
- **RapidOCR 3.x.** `rapidocr==3.10.1` (Apache-2.0) is pinned exactly;
  `app/ocr_second_pass.py` is the adapter and
  `app/screen_inspector.py` delegates to it. The legacy
  `rapidocr-onnxruntime==1.4.4` is no longer installed (the adapter
  only falls back to it if it happens to be present).
  Full free-stack audit state: `docs/TECH_FREE_STACK.md`.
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
`requirements-runtime.lock`; keep the two locks' shared versions
identical (the runtime compile is constrained by
`requirements.lock`).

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

## Auto-update: every platform, by default

Standing rule (2026-12-25): every commit/update/add-on/review/audit
auto-updates all four universes on desktop, Linux, iPhone, Android and
web — no platform left behind the browser. Native store builds do not
exist; iPhone/Android update through the PWA, desktop/Linux through
the launchers below. Nothing here claims a store release.

- **Shared build identity** — `app/build_info.py` emits one schema
  (`universe`, `version`, full `commit`, `buildId`, `platform`,
  `updateChannel`) at `GET /api/build-info` (public, secret-free).
  AccountMaster serves the same shape at `/build-info.json`; the Ant
  META embed marker carries `universe`/`commit`/`buildId`. The build
  chip in the UI and `?v=<build>` URLs make any screenshot prove its
  build. `unknown` means unproven, never "current".
- **Desktop (Windows) + MultiPlayer + Universe shell** — auto-update
  runs *before* the engine starts or is attached to, so the launch
  already runs the latest build. While open, a periodic check (15 min)
  pulls a clean fast-forward and offers one restart click; the engine
  relaunches via the authenticated loopback-only
  `POST /api/system/restart-engine`. If another shell owns port 8000
  on an older build, parity is checked against `/api/build-info` and
  reported instead of silently attaching to stale code. The Universe
  shell keys the hosted AccountMaster URL by the live prod build.
- **Linux** — same pre-start auto-pull, then the Uvicorn subprocess and
  Qt window start on the new code at a build-keyed URL.
- **iPhone/Android PWA + web** — `app/static/pwa.js` polls
  `/api/build-info` every minute and on visibility/online, updates the
  service worker, purges shell caches and reloads exactly once per new
  build. The visible build chip opens What's New.
- **Modes** — `MONKEYBOT_UPDATE_MODE`: `auto` (default), `prompt`
  (ask first), `check` (report only), `off`.
- **Safety unchanged** — fast-forward only (`git pull --ff-only origin
  main`), re-checked immediately before pulling; a dirty tracked tree
  or diverged history blocks with an explanation; never stashes,
  resets, or force-checks-out work; the origin must name
  the expected monkey-bot repository; offline keeps the installed build.
  Auto removes the "nobody pressed update" lag, never the guards.

Manual use:

```powershell
.venv\Scripts\python -m app.update_check            # check only
.venv\Scripts\python -m app.update_check --json     # machine-readable
.venv\Scripts\python -m app.update_check --apply    # prompt, then update
```

Exit codes: `0` up to date / applied / declined, `10` update
available, `2` blocked or offline. Installs that are not git checkouts
(the .exe installer payload) update by running the newer installer;
the checker still reports when a newer release exists.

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
