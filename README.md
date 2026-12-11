# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The current core includes:

- FastAPI service with a public health endpoint and authenticated data APIs.
- SQLite account and Android-instance registry, including additive schema migrations.
- Account-to-instance assignments with database-enforced one-active-assignment limits, release controls, retained assignment history, active-account-only checks, and online-instance-only assignment checks.
- Browser dashboard for registering accounts and instances, viewing records, managing lifecycle statuses, and viewing connection diagnostics. The dashboard refreshes diagnostics manually or every 60 seconds while visible.
- Account activity log for stamina, rallies, event points, upgrades, and notes, with timezone-aware ISO 8601 timestamps.
- Activity summary endpoint with grouped counts, summed amounts, and latest activity timestamps.
- Host heartbeat API and Linux-side heartbeat client.
- Separate Android runtime heartbeat API and a Python client intended for Termux. The client checks for Android environment markers and refuses to start on an ordinary Linux/ChromeOS environment. This is a best-effort platform check, not proof that the game is running.
- Guided Termux installer that can create a Termux:Boot launcher. Automatic startup requires the separate Termux:Boot app to be installed and opened once.

The host heartbeat and Android runtime heartbeat are intentionally separate: a host check-in does not verify that Android itself is running. Neither heartbeat client controls the game.

**Not implemented yet:** Android VM provisioning, automatic instance lifecycle control, persistent rotation queues/workers, per-instance VPN integration, and scheduling/notification workers. Hosting is not assumed to be provisioned. No live VPS or Android instance has been verified.

## MonkeyBot Desktop (Windows, no tunnel)

The native desktop path runs the FastAPI service on **127.0.0.1:8000 only** and opens the bundled Control Deck in a frameless pywebview window. When pywebview is unavailable, the launcher uses Microsoft Edge or Google Chrome in app mode. It does not start Cloudflare Tunnel, LocalTunnel, a public URL, or expose the API on the LAN.

### First launch

From the repository folder, double-click `MonkeyBot-Desktop.bat`. It creates the local `.venv` when needed, installs `requirements-desktop.txt`, then launches the desktop window. Python 3.11+ is recommended. The API uses `data\monkey-bot.sqlite3`; the generated admin token is unique to the desktop session and is passed to the UI through a URL fragment, not an HTTP request.

To create the **MonkeyBot Desktop** icon on the Windows Desktop, run this single command from the repository folder:

```powershell
.\Create-MonkeyBot-Desktop-Shortcut.bat
```

The shortcut runs `MonkeyBot-Desktop.bat` with the repository as its working directory. The older `Launch-Monkey-Bot.bat` remains available for the legacy tunnel-based Swarm Command workflow, but is not used by MonkeyBot Desktop.

### Auto-Capture & Learn Screens

The right-side Auto-Capture & Learn toggle captures a selected running LDPlayer screen over its own ADB TCP port. Changed screens are fingerprinted and saved under `data\harvested_templates\screens`; OCR matches are cropped to `data\harvested_templates\buttons`, with JSON metadata alongside each screen. The gallery is served by the local authenticated API.

The Python OCR wrapper is installed with `requirements-desktop.txt`. **The Tesseract OCR executable is a separate Windows installation** and must also be available on PATH, or pointed to by the `TESSERACT_CMD` environment variable. Without it, screen capture and fingerprinting still work, while OCR status reports that the engine is unavailable.

### Automation boundary

MonkeyBot Desktop provides fleet control, per-nest configuration for all 27 catalog routines, safety settings, live screen mirroring, log streaming, and queue controls. The current automation architecture dispatches queued routine work to a compatible Android runtime agent. It does **not** yet perform its own in-game taps or guarantee game actions from OCR labels alone. Launch & Run opens Ant Legion and attempts to queue enabled, due routines; queue start is blocked until the nest assignment and fresh Network Guard checks pass. The 100% OCR Quiz setting remains human-confirmed and does not auto-submit answers.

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

## Host heartbeat agent (Linux prototype)

A small Python check-in client is available at `scripts/instance_heartbeat.py`. It reports host-side instance health only; it does not automate or interact with the game. It requires Python 3.10+ and the standard library.

Generate a per-instance token from that instance's dashboard control, then configure the agent using environment variables:

```bash
export MONKEY_BOT_URL="https://your-secure-monkey-bot-host"
export MONKEY_BOT_INSTANCE_ID="your-instance-id"
export MONKEY_BOT_HEARTBEAT_TOKEN="the-one-time-token-from-the-dashboard"
export MONKEY_BOT_HEARTBEAT_INTERVAL="60"
python scripts/instance_heartbeat.py
```

The agent checks in every 60 seconds by default and retries on the next interval after failures. Remote URLs must use HTTPS; plain HTTP is accepted only for localhost/loopback development. Rotating the token in the dashboard invalidates the previous token.

## Android-side runtime check-in (Termux prototype)

The separate `scripts/android_runtime_heartbeat.py` client can run inside an Android environment that has Python available (for example, Termux). Its entry point checks for Android environment markers before starting. It verifies only that this Python process can reach the API from an Android-marked environment; it does not prove the game app is open, automate gameplay, or provide a native Android service.

For a guided Termux setup, put `install_termux_runtime.sh` and `android_runtime_heartbeat.py` in the same directory on the Android device, then run:

```bash
bash install_termux_runtime.sh
```

The installer creates a launcher under `~/.termux/boot/`. Run the generated launcher once to start check-ins immediately. To start automatically after device reboot, install and open the separate Termux:Boot app once. The launcher uses `termux-wake-lock` when available and writes logs under `~/.local/share/monkey-bot/runtime.log`. Android battery management may still stop background activity; configure the device's battery settings as needed.

**Credential-storage limitation:** the current guided Linux and Termux installers save the per-instance heartbeat token in owner-restricted environment files (root-only on Linux; mode 0600 in Termux), but those files are not application-level encrypted. Treat these installers as development prototypes only. Do not use them for a sensitive or public deployment until OS-backed encrypted secret storage is implemented. The server stores only a SHA-256 hash of each instance token. Never commit tokens or paste them into shared logs.

## Run the host agent as a Linux service (systemd)

For a Linux host that uses systemd, run the included guided installer from the root of a checked-out Monkey Bot repository:

```bash
sudo bash scripts/install_heartbeat_service.sh
```

It checks for systemd and Python 3.10+, creates the restricted `monkeybot` system user if needed, installs the standard-library agent, and prompts for the HTTPS endpoint, instance ID, and one-time instance token (the token prompt does not echo). Check it with:

```bash
sudo systemctl status monkey-bot-heartbeat
sudo journalctl -u monkey-bot-heartbeat -f
```

The installer does not provision a VM, install Android, or deploy the Monkey Bot API. Run it only on the intended Linux host after the API endpoint is deployed behind HTTPS. Its current environment-file credential handling is a prototype and is not encrypted at application level; see the credential-storage limitation above.

## Security status

Bearer-token authentication protects API data routes and API documentation. This is a single shared admin token, not multi-user or role-based authorization. Per-instance tokens are stored as hashes on the server. Local client installers still need encrypted OS-backed secret storage before production use. Keep the service local until HTTPS, firewall restrictions, secure secret handling, and deployment hardening are configured. Never expose it directly to the public internet.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard (initial local version implemented; syntax fix merged).
3. Account activity and event tracking (initial logging implemented).
4. Account and instance lifecycle management (statuses, assignment release/history, and connection diagnostics implemented).
5. Android runtime provisioning and safe remote access.
6. Bounded instance rotation with persistent queue/recovery and verified lifecycle control.
7. Per-instance VPN configuration and health monitoring.
8. Scheduling, notifications, and additional permitted task workflows.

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

The scheduler is a queue producer, not an Android controller. This repository does not include a game UI driver: it does not generate taps, use human-mimic jitter, dismiss pop-ups, reconnect emulators or perform OCR. A separately installed agent must claim and execute work. Gather Resources requires a verified tile ID and occupancy result, and occupied tiles are blocked. Showdown Sweep requires agent-supplied OCR preflight confirming a visible quest, available sweep and sufficient confidence. Hatch and healing settings enforce free-only / no-diamond safeguards.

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

- GET/PUT /api/nests/{nest_id}/routines
- GET /api/tasks and POST /api/tasks/{task_id}/claim, /heartbeat, /complete and /fail
- GET /api/host/capacity and host-token-protected POST /api/hosts/{host_id}/metrics
- Instance-token-protected POST /api/instances/{instance_id}/screen and admin-token-protected GET of the same route

All admin APIs require Authorization: Bearer token. Host metrics and screen-frame ingestion use their own one-time host/instance credentials.


The final five catalog entries are Snail, Peanut, Pheromone, Dark Cavern and In-Game Quiz. Dark Cavern tasks require explicit operator confirmation. In-Game Quiz is lookup-only and requires a verified exact match from `app/quiz_answers.json`; it is not OCR or an answer-tapping agent. The current bank is intentionally empty until an Ant META Knowledge Arena export with traceable verified answers is added.

`POST /api/instances/{instance_id}/network-health` accepts an instance-token-authenticated connectivity report. Missing or disconnected network reports keep tasks paused. `GET /api/network/status` exposes healthy / paused / unverified state only; this release does not configure proxies or expose exit IP or region. Set `DISCORD_WEBHOOK_URL` in the host environment to enable critical Discord embeds for shield failures, emulator crashes, and network-guard pauses. The webhook is never returned to the browser.
