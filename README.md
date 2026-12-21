# MonkeyBot

**One game deep: a local Ant Legion control deck that runs on your own PC.**
MonkeyBot is one of the four Ant Legion Universes, alongside AccountMaster,
Ant META, and MultiPlayer. It drives your local emulator over ADB, reads the
screen before it taps, and blocks diamond-spend prompts instead of guessing.

## Start here: Simple Mode

New installs open in **Simple Mode** — pick a nest, pick a preset, press Start:

1. Launch your emulator (LDPlayer is the supported automation path) and use
   **Scan Host**.
2. Run **Scan Characters** to discover the characters on the nest.
3. Pick a preset — **Daily Farm** is the safe starting point. A preset turns
   on the recommended routines for you.
4. Press **Start** and watch the live mirror. Pause or stop any time.

The onboarding checklist in Simple Mode walks through exactly those steps.
Advanced Mode (toggle, top right) exposes the full fleet deck, routine
matrix, and script rules when you want them. Existing configured installs
keep the Advanced deck they already know.

**Shield protection is never gated.** Auto-shield runs for every user at
every level — it is not a paid or licensed feature, ever.

## Proof, not promises

MonkeyBot measures itself instead of claiming perfection:

- **Routine results & first-run health** (panel under Simple Mode) shows
  per-routine success rate, top failure codes, popups survived, and median /
  p95 durations from real runs on your PC, plus a first-run health check for
  the database, ADB, emulator, OCR, and memory headroom — each warning comes
  with the exact next step. Routines with no runs yet honestly say
  "Needs first runs".
- A routine that finds its work already done (for example, dailies already
  claimed) reports a verified no-op success, not a failure.
- Dev Verified badges are measured: a routine must earn them from telemetry
  thresholds, and provisional badges can be revoked by the data.

## When something breaks: diagnostics

MonkeyBot writes **no log files**, so there is nothing to dig up by hand.
Use **Download diagnostics** in the Routine results panel (or
`GET /api/diagnostics/export`): it produces one JSON bundle with recent
execution events, failure artifacts, per-routine telemetry, and the
first-run health check. Tokens, keys, passwords, license keys, and
home-directory usernames are scrubbed at export, and screenshot images are
never included — the file is safe to share when asking for help.

## Honest status

- Local-first: the desktop app serves on `127.0.0.1:8000` only; data APIs
  require authentication and only `/api/health` is public.
- Routine automation and rotation are LDPlayer-focused; other emulator
  providers are supported for discovery, launch, and game auto-start, and
  are not silently passed into the LDPlayer automation pipeline.
- Ambiguous controls, premium prompts, unverified tiles, and
  human-confirmation routines are blocked rather than guessed. Not every
  catalog routine runs fully autonomously yet — the telemetry panel shows
  which ones are actually proving themselves on your machine.
- Host and Android runtime heartbeat agents are enrolled only after
  verified Android and Ant Legion readiness; credentials stay in the host
  OS credential vault. See
  [MultiPlayer heartbeat operations](docs/MULTIPLAYER_HEARTBEAT_OPERATIONS.md).
- Still out of scope: provisioning remote Android VMs, per-instance VPN
  configuration, and cloud-hosted scheduling/notification workers.

The sections below are the operator and developer reference: desktop
launch, the direct ADB runtime, rotation capacity, running from source,
and the API surface.

## MonkeyBot Desktop (Windows, no tunnel)

The native desktop path runs the FastAPI service on **127.0.0.1:8000 only** and opens the bundled Control Deck in a frameless pywebview window. When pywebview is unavailable, the launcher uses Microsoft Edge or Google Chrome in app mode. It does not start Cloudflare Tunnel, LocalTunnel, a public URL, or expose the API on the LAN.

### First launch

From the repository folder, double-click `MonkeyBot-Desktop.bat`. It creates the local `.venv` when needed, installs `requirements-desktop.txt`, then launches the desktop window. Python 3.11+ is recommended. The API uses `data\monkey-bot.sqlite3`; the generated admin token is unique to the desktop session and is passed to the UI through a URL fragment, not an HTTP request.

To create the **MonkeyBot Desktop** icon on the Windows Desktop, run this single command from the repository folder:

```powershell
.\Create-MonkeyBot-Desktop-Shortcut.bat
```

The shortcut runs `MonkeyBot-Desktop.bat` with the repository as its working directory. The older `Launch-Monkey-Bot.bat` remains available for the legacy tunnel-based Swarm Command workflow, but is not used by MonkeyBot Desktop.

### Desktop launch refresh, logs and branding

Every Windows Desktop launch silently runs `git pull --ff-only origin main` with a five-second timeout before starting the local API/UI. When GitHub or Git is unavailable, the cached checkout is used and the top bar reports the cached commit and update status rather than blocking startup. The top bar displays the short commit hash and reports **Up to Date** only after a successful fast-forward check.

Windows emulator child processes use the shared hidden-process launcher (`CREATE_NO_WINDOW` plus `STARTF_USESHOWWINDOW` / `SW_HIDE`) to avoid console flashes. Auto-Capture pauses quietly when its selected LDPlayer ADB serial is not attached and resumes after the device returns online. Streaming Bot Logs only follows new entries when the viewer is already within 48 pixels of the bottom and Auto-Scroll is enabled.

The Solar Banana Gold & Obsidian app icon is stored at `assets/monkeybot.ico` and `assets/monkeybot.png`; the dashboard favicon is `app/static/favicon.png`. Run `Create-MonkeyBot-Desktop-Shortcut.bat` to create or refresh the Windows Desktop shortcut with the custom ICO.

### Auto-Capture & Learn Screens

The right-side capture panel records changed LDPlayer screens and OCR-detected button crops under `data\harvested_templates\screens` and `data\harvested_templates\buttons`. The Windows Desktop direct executor also starts harvesting automatically for a slot while its local runtime is active. Saved button crops are used as a visual cross-check alongside live Tesseract OCR.

The Harvest Library runs a startup deduplication and cleanup pass. It keeps one screen per 64-bit dHash layout (Hamming distance at most 10), merges unique button labels found across duplicate captures, then keeps one crop per normalized label and screen bucket. The dashboard's **Clean Duplicates / Reset Library** control runs the same cleanup manually; it does not erase unique learned layouts. Storage is bounded to 500 screen layouts, 1,500 button templates, and 256 MiB of screens, crops, and sidecar metadata. Authenticated thumbnails are served from `GET /api/harvest/image?path=screens/<filename>.png` or `buttons/<filename>.png`; paths are confined to those two library folders and cannot traverse outside the Harvest Library.

The Python OCR wrapper is installed with `requirements-desktop.txt`. The executable is detected from `TESSERACT_CMD`, the current PATH, and the standard `C:\Program Files\Tesseract-OCR\tesseract.exe` / `C:\Program Files (x86)\Tesseract-OCR\tesseract.exe` locations. The dashboard reports **TESSERACT READY** when the executable responds successfully. A separate Tesseract installation is still required; installing the Python wrapper alone does not install the OCR engine.

### Universal emulator discovery and read-only settings

The Windows fleet scanner discovers named **LDPlayer 9 / 14 / 4**, **BlueStacks 5**, **MEmu**, and **Nox** instances, plus otherwise-unmanaged connected ADB devices. Provider badges distinguish `LD9`, `LD14`, `LD4`, `BS5`, `MEmu`, `Nox`, and `ADB`. The launch action uses each manager's own CLI: LDPlayer `list2 / launch / runapp`, BlueStacks `HD-Player.exe --instance` plus `HD-Adb.exe`, MEmu `memuc listvms / start / startapp`, and Nox `NoxConsole.exe list / launch / runapp`.

**Emulator configuration files are strictly read-only.** Discovery only reads LDPlayer `vms\config\leidian*.config` and BlueStacks `bluestacks.conf`. If local ADB access is disabled or cannot be verified, the fleet shows a setup note; MonkeyBot never changes a provider config file to enable it. BlueStacks needs ADB enabled to use the ADB-based Ant Legion launcher. LDPlayer, MEmu, and Nox can use their native game-launch commands when ADB is unavailable.

Routine automation, screen mirroring, and rotation remain LDPlayer-only in this release. Other emulator providers are supported for inventory, native emulator launch, and Ant Legion auto-start; they are not silently passed into the LDPlayer-specific direct ADB automation pipeline.

### Deterministic ADB self-healing

The authenticated local API exposes `POST /api/self-healing/adb` for a
single target. It checks ADB state and can reconnect an offline loopback-only
TCP guest before verifying it returns to `device`. Unauthorized devices
require someone to approve the Android debugging prompt. Offline USB or
non-loopback targets receive a manual-recovery result; there is no global
ADB server restart, automatic host-key replacement, shell execution or
arbitrary process termination. Recent repair records are available through
`GET /api/self-healing/audit` and stored in
`data/self_heal_audit.json` (override with
`MONKEY_BOT_SELF_HEAL_AUDIT`). AI-generated source changes remain
operator-reviewed proposals, not unattended hot patches.

## Direct Windows ADB runtime

In MonkeyBot Desktop on Windows, **Start Bot** uses the local host runtime to capture screens, inspect OCR/template matches, and issue taps through the selected LDPlayer installation's ADB executable. Each tap and detected screen transition is recorded in the existing `GET /api/logs` stream. The runtime is local-only; it does not require a separate Android agent for supported LDPlayer workflows. API-only / non-Windows modes can continue to use the existing external-agent task queue.

The runtime is deliberately fail-closed. It hard-blocks diamond/gem purchase prompts, requires an explicit empty/unoccupied marker before gathering, uses free-only evidence for Hatch and Healing, applies randomized `±4px` tap offsets and `0.8–2.2s` pacing, and dismisses verified X/Back popup controls. It does not guess coordinates. The current catalog does **not** mean all 27 routines run fully autonomously: Dark Cavern, quiz submission, rallies, arena, and other unsupported or human-confirmation paths are blocked until a specific safe screen flow is available. The 100% OCR Quiz remains human-confirmed.

### Unattended LDPlayer rotation

Select the fleet slots (up to 5,000 in one queue), set **Requested Concurrent Slots** from 1 to 500 (default 3), then choose **Start Rotation Queue**. The scheduler continuously admits new LDPlayer workers against current host resources: by default it reserves 2 GiB for Windows, budgets 1.5 GiB per guest, and allows one active guest per two logical CPUs. Actual admitted concurrency is shown separately from the requested value and is recalculated while the queue runs; when memory pressure rises, already-running slots finish safely while new slots remain queued. Tune the estimates with `MONKEY_BOT_ROTATION_RESERVED_MEMORY_MB`, `MONKEY_BOT_ROTATION_SLOT_MEMORY_MB`, and `MONKEY_BOT_ROTATION_CPU_DIVISOR`. These are admission estimates rather than hardware guarantees. Rotation still runs only in MonkeyBot Desktop on Windows and only for discovered LDPlayer instances. It waits for ADB/Android readiness and the existing 5-second stabilization period, opens Ant Legion, and runs routines that are both enabled and due. When a slot's ready work completes or it reaches cooldown, the scheduler stops its local runtime and capture worker, then closes that exact VM through its owning `ldconsole.exe quit --index X` command. The next queued slot uses released capacity. Slots with Auto-Bubble enabled and a verified shield timer nearing the configured threshold are prioritized.

**Pause Rotation** lets the active action unwind and closes the active rotation slots; Resume continues the queue. Stop ends the queue. Live fleet badges show running slot, queue position, cooldown, or error. Rotation is an in-process desktop scheduler, not a cloud service: it runs while MonkeyBot Desktop is open. A slot that cannot safely stop its active ADB worker is not force-closed.

## Run locally

Requires Python 3.10 or newer.

### Windows PowerShell

These commands use the repository's virtual environment directly, so PowerShell script activation policy does not need to be changed.

```powershell
# Check which Python runtimes are installed. Monkey Bot requires Python 3.10 or newer.
py --list

# If Python 3.11 is not listed, install it with the Windows Python Install Manager:
# py install 3.11

# Create the environment after a supported runtime is available:
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# Create a new local admin token for this server process and copy it for the Swarm Command UI.
$env:MONKEY_BOT_API_TOKEN = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
Set-Clipboard -Value $env:MONKEY_BOT_API_TOKEN
$env:MONKEY_BOT_DB = (Join-Path $PWD "data\monkey-bot.sqlite3")

# Keep this PowerShell window open while testing; the token is scoped to this session.
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second PowerShell window, verify the service and protected read endpoints. The token is copied to the clipboard by the command above:

```powershell
$base = "http://127.0.0.1:8000"
$headers = @{ Authorization = "Bearer $(Get-Clipboard)" }
Invoke-RestMethod "$base/health"
"/api/instances", "/api/assignments", "/api/hosts", "/api/activity" |
  ForEach-Object { Invoke-RestMethod -Uri ($base + $_) -Headers $headers }
```

To run the full test suite on Windows:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Linux / macOS

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
# Generate a strong token and export it in your shell before starting the app:
export MONKEY_BOT_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/docs` for interactive API documentation, and `http://127.0.0.1:8000/health` for the health check.

Install the development dependencies and run tests with:

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

GitHub Actions runs the same test command on pushes and pull requests.

## Swarm Command CORS and browser connection

The FastAPI service allows these exact browser origins by default:

- `https://accountmaster.pages.dev` (the Swarm Command production origin)
- `https://pages.dev` (included as requested; this is a different origin from the project subdomain)
- `http://localhost:5173` (local Vite development)

CORS allows the API methods used by the dashboard and the `Authorization` / `Content-Type` headers. The API remains protected by `MONKEY_BOT_API_TOKEN`; `/health` remains public. Bearer-token authorization does not require cookie credentials.

To replace the default allowlist for a custom deployment, set `MONKEY_BOT_CORS_ORIGINS` to a comma-separated list of exact origins (scheme + hostname + optional port, with no path). Do not use wildcard origins.

To connect the local development frontend:

```powershell
# From your AccountMaster / Swarm Command checkout:
npm.cmd install
npm.cmd run dev -- --host localhost --port 5173
```

Open `http://localhost:5173`, sign in, and open the **Monkey Bot** tab. Set **Server URL** to `http://127.0.0.1:8000`, paste the token copied to the clipboard into the API token field, then select **Connect & Refresh**. Keep the API server terminal open. The token is an admin credential; do not commit it or paste it into shared channels.

**Important browser limitation:** CORS is only one part of the production connection. Current Chrome-based browsers gate requests from a public HTTPS site to a local `127.0.0.1` companion server behind Loopback Network Access permission. The HTTPS frontend must initiate the request from a user gesture, request the browser permission, and mark the fetch target as `loopback`. The current Swarm Command API client still needs that frontend-side change before a production Pages tab can reliably reach a local server. For immediate end-to-end testing, run the Vite frontend at `http://localhost:5173`, which is already in the CORS allowlist. See the [Chrome Local Network Access guide](https://developer.chrome.com/docs/modern-web-guidance/guides/security/local-network-access).

Keep the API bound to `127.0.0.1` for local testing. Do not expose the development server directly to the public internet.

## Scheduled maintenance

Run the stale-instance check manually:

```bash
python scripts/reconcile_instance_health.py --stale-after-seconds 300
```

To run it every five minutes with cron, add an entry using the absolute path to the project and its virtual-environment Python executable:

```cron
*/5 * * * * /absolute/path/to/monkey-bot/.venv/bin/python /absolute/path/to/monkey-bot/scripts/reconcile_instance_health.py --stale-after-seconds 300
```

The command prints a JSON summary. Configure the scheduler only after the database path and runtime environment are set correctly.

## API

- `GET /health`
- `POST /api/accounts`, `GET /api/accounts`, and `PATCH /api/accounts/{account_id}/status` (`active`, `paused`, or `archived`)
- `POST /api/instances`, `GET /api/instances`, `PATCH /api/instances/{instance_id}/status` (`planned`, `provisioning`, `online`, `offline`, or `error`), `POST /api/instances/{instance_id}/heartbeat` (host agent), and `POST /api/instances/{instance_id}/runtime-heartbeat` (Android-side component); `POST /api/instances/health/reconcile` (optional `stale_after_seconds`, 30–86400; defaults to 300)
- `POST /api/hosts`, `GET /api/hosts`, `PATCH /api/hosts/{host_id}/status`, `POST /api/hosts/{host_id}/heartbeat-token`, `POST /api/hosts/{host_id}/heartbeat`, and host guest attach/detach/list routes under `/api/hosts/{host_id}/instances`
- `POST /api/assignments` (requires an active account and online instance), `GET /api/assignments`, `POST /api/assignments/{assignment_id}/release`, and `GET /api/assignments/history` (optional `limit`, 1–500)
- `POST /api/activity` and `GET /api/activity` (optional `account_id`, `limit` query parameters)
- `GET /api/activity/summary` (optional `account_id` query parameter)

Activity types: `stamina`, `rally`, `event_points`, `upgrade`, and `note`.

Set `MONKEY_BOT_API_TOKEN` to a long, random secret before starting the service. The dashboard asks for this token and keeps it only in the current browser tab's session storage. Requests to `/api/*`, `/docs`, `/redoc`, and `/openapi.json` require an `Authorization: Bearer <token>` header. If the token is unset, protected endpoints fail closed with HTTP 503. `/health` remains public for uptime checks. Use HTTPS before any remote access, and do not commit the token.

The registry stores account labels and optional reference text only. Do not put game passwords, email passwords, recovery codes, verification codes, VPN credentials, or access tokens in account records or notes.

## Cross-platform host heartbeat & Android runtime watchdog

MonkeyBot enrolls two independent agents only after Auto-Setup verifies Android boot, authorized local ADB, and the `com.global.antgame` package:

- **Host Heartbeat** reports host platform, CPU/RAM when available, uptime, QEMU/LDPlayer process inventory and ADB health.
- **Android Runtime Heartbeat** runs on the host and monitors the selected guest over its authorized ADB serial. It checks Android boot completion, Ant Legion package/version, process state and the resumed foreground activity. With watchdog mode enabled, it relaunches Ant Legion only when Android is booted, the package is installed, and Ant Legion is not the foreground activity.

The Android monitor does **not** install Python or a credential inside Android-x86, LDPlayer or BlueStacks. Auto-Setup registers the host heartbeat and starts the Android ADB monitor as independent services after game readiness is verified. The watchdog is a foreground-restoration check; it is not a gameplay automation routine.

### Encrypted credentials and OS service lifecycle

Both services use the same per-instance token stored and verified through Python Keyring in the operating-system credential vault:

- Windows: Credential Manager + a current-user Task Scheduler task.
- macOS: Keychain + a current-user LaunchAgent.
- Linux: Secret Service/libsecret + a `systemd --user` unit.

No bearer token is placed in a service command line, a service environment file, a guest shell command or the Android guest filesystem. Plaintext/null keyring backends are rejected. Linux hosts need an active Secret Service vault for the logged-in service user; a headless machine without that vault will report an enrollment warning instead of falling back to plaintext. Run the Linux installer as the normal logged-in user, **not with sudo**:

```bash
bash scripts/install_heartbeat_service.sh
```

The guided installer prompts for the HTTPS API URL, instance ID and one-time enrollment credential, then hands the credential to the Python process for OS-vault storage. The generated `systemd --user` unit contains only the interpreter, script path, API URL and instance ID. For long-running Linux services after logout, configure the machine's normal systemd user-linger policy as appropriate for that host.

For manual service registration from Windows or macOS, install the project requirements (including `keyring`), supply the local API URL, instance ID and one-time credential to the current process environment, then run:

```powershell
.\\.venv\\Scripts\\python.exe scripts\\instance_heartbeat.py --install-service
```

```bash
python scripts/instance_heartbeat.py --install-service
```

The Android ADB service is normally enrolled automatically by verified Auto-Setup. It uses the guest's local ADB serial, for example `127.0.0.1:5555`, and stores its service credential in the same host OS vault. Do not copy the host token into Android or Termux. To inspect the guest manually, run `python scripts/android_runtime_heartbeat.py --help`; the service's `--adb-serial` and `--watchdog` arguments are generated by the supported manager flow.

The old Termux boot installer wrote a token to an owner-only environment file, which is not an encrypted OS credential vault. That legacy installer is retired and is no longer part of the supported production setup. Remove any old `~/.config/monkey-bot/runtime.env` created by it and rotate its instance token from the MonkeyBot dashboard before using the new vault-backed host agent.

## Security status

Bearer-token authentication protects API data routes and API documentation. This is a single shared admin token, not multi-user or role-based authorization. Per-instance tokens are stored as hashes on the server; host agents store the bearer values only in OS-backed credential vaults and fail closed when an encrypted backend is unavailable. Keep the API local unless HTTPS, firewall restrictions, secure secret handling and deployment hardening are configured. Never expose it directly to the public internet.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard and Windows Desktop Control Deck (implemented).
3. Account activity and event tracking (implemented).
4. Account and instance lifecycle management (implemented).
5. Direct Windows ADB execution for supported, verified LDPlayer screen flows (implemented; remaining catalog flows are intentionally fail-closed).
6. Bounded 1–6 slot LDPlayer rotation with pause/stop, shield-threshold prioritization, and owning-console shutdown (implemented as a local in-process Desktop scheduler).
7. Remote Android provisioning, per-instance VPN configuration, persistent cloud recovery, and background notifications (future work).

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## Keep the fork sync-friendly

The fork keeps `origin` pointed at `AntonioRose-design/monkey-bot` and uses the original project as a separate `upstream` remote. Add the upstream remote once:

```bash
git remote add upstream https://github.com/monkey1923/monkey-bot.git
git fetch upstream
```

When you are ready to sync upstream changes, update the fork's `main` branch first, then rebase feature work on the updated fork main:

```bash
git switch main
git fetch upstream
git merge --ff-only upstream/main
git push origin main
git switch feature/cors-and-launch-readiness
git rebase main
```

Keep Swarm Command integration changes on focused feature branches; do not commit local database files, generated tokens, or machine-specific configuration.

## License

GNU General Public License v3.0 (GPL-3.0).


## Routine profiles, queue and telemetry (0.6.x)

Additive SQLite tables now support per-nest routine profiles, queued tasks, host metrics, the latest instance screen thumbnail and per-instance network guard state. The 27 routine keys are returned by GET /api/nests/{nest_id}/routines. A nest must first be mirrored into accounts.account_reference. PUT /api/nests/{nest_id}/routines updates enabled state, task-specific sub-options and cooldown hours (0–720). The in-process scheduler queues enabled routines only when cooldowns have elapsed, an active assignment points to an online instance, and the instance has reported a healthy network state.

This describes the original API/agent queue model. In the Windows Desktop mode, the local Direct ADB Runtime now consumes queued tasks directly using live OCR and harvested button templates, with randomized pacing, popup handling, hard diamond blocks, and strict collection-tile checks. Only supported screen flows are executed; unknown, paid, or human-confirmation flows remain blocked. Outside Windows Desktop, the existing task-claim API remains available for a compatible external runtime agent. Instance-specific routine profiles can be used without linking an AccountMaster nest via GET/PUT /api/instances/{instance_id}/routines.

GET /api/host/capacity reports agent-supplied CPU/RAM and LDPlayer/AVD slot telemetry. Values remain null until a host agent posts to POST /api/hosts/{host_id}/metrics using its one-time host credential. Screen relay uses POST /api/instances/{instance_id}/screen with the instance heartbeat credential and a JPEG/WebP thumbnail up to 512 KiB. GET /api/instances/{instance_id}/screen returns the latest stored frame and agent-reported screen label; no readings or frames are fabricated.

### Windows PowerShell launch

Run from the cloned monkey-bot directory:

    py -3.11 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    $token = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))").Trim()
    if ([string]::IsNullOrWhiteSpace($token)) { throw "Token generation failed." }
    $env:MONKEY_BOT_API_TOKEN = $token
    [System.IO.File]::WriteAllText((Join-Path $env:TEMP "monkey-bot-api-token.txt"), $token)
    $env:MONKEY_BOT_CORS_ORIGINS = "https://pages.dev,https://accountmaster.pages.dev,http://localhost:5173"
    $env:MONKEY_BOT_AUTOMATION_SCHEDULER = "1"
    $env:MONKEY_BOT_DB = (Join-Path $PWD "data\monkey-bot.sqlite3")
    .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

Leave the server window open. Run .\.venv\Scripts\python.exe -m unittest discover -s tests -v from a second PowerShell window in the same checkout. Use Ctrl+C to stop the server before changing code.

### New routes

- GET/PUT /api/nests/{nest_id}/routines (shared nest profiles)
- GET/PUT /api/instances/{instance_id}/routines (auto-created per-LDPlayer profiles; nest link optional)
- POST /api/rotation/start, POST /api/rotation/pause, POST /api/rotation/stop, GET /api/rotation/status
- GET /api/tasks and POST /api/tasks/{task_id}/claim, /heartbeat, /complete and /fail
- GET /api/host/capacity and host-token-protected POST /api/hosts/{host_id}/metrics
- Instance-token-protected POST /api/instances/{instance_id}/screen and admin-token-protected GET of the same route

All admin APIs require Authorization: Bearer token. Host metrics and screen-frame ingestion use their own one-time host/instance credentials.


The final five catalog entries are Snail, Peanut, Pheromone, Dark Cavern and In-Game Quiz. Dark Cavern tasks require explicit operator confirmation. In-Game Quiz is lookup-only and requires a verified exact match from `app/quiz_answers.json`; it is not OCR or an answer-tapping agent. The current bank is intentionally empty until an Ant META Knowledge Arena export with traceable verified answers is added.

`POST /api/instances/{instance_id}/network-health` accepts an instance-token-authenticated connectivity report. Missing or disconnected network reports keep tasks paused. `GET /api/network/status` exposes healthy / paused / unverified state only; this release does not configure proxies or expose exit IP or region. Set `DISCORD_WEBHOOK_URL` in the host environment to enable critical Discord embeds for shield failures, emulator crashes, and network-guard pauses. The webhook is never returned to the browser.

## Full Ant Legion gameplay suite and beta sign-in

The gameplay Matrix includes OCR-first routines for Peace Shield inventory use, Adventure daily rewards and stage challenge, Basic/Regal/Superior free Hatchery attempts, Mechanical Workshop dispatch tasks, Insect Farm egg and visit help, and Mantis Cave gathering. Live actions are executed by the local Windows ADB runtime only after an exact visible control and a screen transition are verified. Unknown UI states stop safely. The shield selector accepts only the six verified Peace Shield durations and only taps a same-row **Use** action for an explicitly counted owned item; missing inventory logs `NO INVENTORY SHIELD AVAILABLE — DIAMOND PURCHASE BLOCKED`.

March-related routines read the HUD queue as `X/Y` and reject unknown or full queues. The supported unlocked capacity is 1–5 marches. Hunt and rally actions keep their existing confirmation boundary; configured formation presets are saved per routine, but an emulator-specific formation selection is not claimed unless the live screen exposes the selected preset.

### Beta authentication configuration

Set these server environment variables before using the sign-in screen:

- `MONKEY_BOT_SESSION_SECRET`: long, private signing secret used for 48-hour signed beta sessions. Required for session signing; local desktop/server startup generates and persists one in `data/desktop_auth.json` when unset. It is never derived from the beta key or Discord secret.
- `MONKEY_BOT_BETA_ACCESS_KEY`: optional shared Beta Access Key. Store it as a secret; never commit it. There is no default key: when unset, local startup generates a fresh per-install key and persists it in `data/desktop_auth.json`. A previously shipped hardcoded default was compromised by being public; stored or configured copies of it are detected and automatically rotated on startup, and it no longer authenticates. If you set it in the environment, update that value to the rotated key.
- Discord OAuth2 is optional: set `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, and `DISCORD_REDIRECT_URI`. Configure the same callback URL in the Discord Developer Portal.
- `DISCORD_ALLOWED_USER_IDS` is a comma-separated allowlist of Discord user IDs admitted to a full beta session. `DISCORD_OWNER_USER_ID` admits one explicit owner. When neither is set, sign-in fails closed for everyone except the first Discord account to sign in, which claims this install as its owner (recorded in `data/discord_owner.json`); later, different accounts are denied until you set the allowlist. Set the allowlist or owner ID before exposing a hosted instance so the claim cannot be raced. `DISCORD_OPEN_BETA=1` deliberately restores admit-any-Discord-account behavior for a public beta and logs a warning on every sign-in.
- `MONKEY_BOT_AUTH_SUCCESS_REDIRECT` is an optional absolute HTTP(S) URL for handing the Discord sign-in result to a front end such as AccountMaster. Leave it blank to return to the current MonkeyBot origin.

The browser caches a signed session locally until its 48-hour expiry. Authentication unlocks the full beta feature set; it does not apply feature tiers. The generated desktop API token stays on the local server and is no longer passed to the browser in a URL fragment.

Live LDPlayer gameplay was not available to CI. Unit tests cover parser, configuration, session, and API guards; verify the new screen state machines against current emulator screenshots before enabling unattended routines on production nests.


## Ant Legion local extraction and automatic updates

The Monkey Emulator controls include **Extract From Local Emulator**, a live
Ant Legion version/versionCode status, **Check / Update Now**, and the
**Auto-Update Game** toggle. Local extraction reuses MonkeyBot's discovered ADB
binary—including supported LDPlayer, BlueStacks HD-Adb, Waydroid, and other
connected ADB transports—and pulls the installed package's base and split APKs
into `~/.monkey-emulator/cache/antlegion/`.

The authenticated localhost API exposes:

- `GET /api/monkey-emulator/game-update` to compare the shared base, saved
  guests, and connected local ADB sources.
- `POST /api/monkey-emulator/extract-local-apk` to pull all package paths from
  a selected or automatically selected connected source. The default is to
  install only when the source is newer than the highest installed target.
- `POST /api/monkey-emulator/sync-game-update` to persist update settings or
  apply a newer verified package.

The opt-in monitor polls every 15 minutes by default
(`ANT_LEGION_UPDATE_POLL_SECONDS=900`). The UI's **Auto-Update Game** toggle
must be enabled; a monitor process alone does not opt the user in. It checks
connected local ADB sources and any configured trusted HTTPS feed. In-game
Vision 7.0 detection can recognize explicit update-required prompts, but it
does not bypass the version check or package verification.

A developer patch announcement is not itself an APK download source. For
unattended remote patches, configure `APK_UPDATE_URL` to a trusted HTTPS JSON
manifest, for example:

```json
{
  "package": "com.global.antgame",
  "versionCode": 12345,
  "versionName": "8.2.0",
  "url": "https://updates.example.com/ant-legion-8.2.0.xapk",
  "sha256": "published-64-character-sha256"
}
```

A direct `.apk` or `.xapk` URL requires `APK_UPDATE_SHA256` and
`APK_UPDATE_VERSION_CODE`. The engine verifies HTTPS, SHA-256, package ID,
version metadata, and that the candidate is newer than the highest installed
version. It supports split APKs and XAPK OBB payloads with archive safety
checks.

Updates are applied using a temporary isolated guest against a copied base
image, then atomically replace the shared base only after image validation.
The previous image is retained as a rollback backup. Running guests are
stopped cleanly and restored; package upgrades use `adb install-multiple -r`.
No uninstall, `pm clear`, or factory reset is issued, preserving game login
data stored in the guest. A cross-process lock serializes shared-image updates.


## Ant Legion Universe documentation

- [MonkeyBot documentation hub](docs/index.html)
- [Cross-repository upgrade status](docs/UNIVERSE_UPGRADE_STATUS.md)
- [AccountMaster documentation hub](https://github.com/AntonioRose-design/AccountMaster/blob/main/docs/index.html)
- [Monkey Emulator runtime status](https://github.com/monkey1923/monkey-emulator/blob/main/docs/UNIVERSE_UPGRADE_STATUS.md)

Status labels describe code and tests that exist today. Per-nest VPN, public mobile relay and subscription entitlement services remain unconnected until their infrastructure and security gates are implemented.

## Standard remote infrastructure

- [VPN, Remote Fleet relay, tiered recovery and Ghost runtime deployment boundaries](docs/STANDARD_REMOTE_INFRASTRUCTURE.md)
- [Monkey Emulator Ghost/QMP and fleet governor review](https://github.com/monkey1923/monkey-emulator/pull/25)
- [AccountMaster Remote Fleet PWA review](https://github.com/AntonioRose-design/AccountMaster/pull/145)
