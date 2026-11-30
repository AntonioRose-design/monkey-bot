# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The foundation includes:

- FastAPI service with a health endpoint and interactive API documentation.
- SQLite database for account and Android-instance records, including additive migration support for instance check-in timestamps.
- Account-to-instance assignments with database-enforced one-active-assignment limits, release controls, retained assignment history, active-account-only checks, and online-instance-only assignment checks.
- Browser dashboard for registering accounts and instances, viewing records, creating assignments, changing lifecycle statuses, and viewing each instance's last check-in. The connection diagnostics panel supports manual refresh and automatically polls every 60 seconds while the dashboard tab is visible and unlocked.
- Account activity log for stamina, rallies, event points, upgrades, and notes, with timezone-aware ISO 8601 timestamps.
- Activity summary endpoint with grouped counts, summed amounts, and latest activity timestamps.
- API tests covering registry operations and activity logging.

A host-agent heartbeat API lets the Linux-side agent check in, mark its instance online, and record its last-seen time. A separate Android runtime heartbeat endpoint records check-ins from a component running inside Android; host-agent check-ins alone never mark the Android runtime verified. A manual reconciliation endpoint and dashboard control mark heartbeat-managed instances offline after 300 seconds without a check-in. The reconciliation logic is also available as a command-line maintenance runner that can be scheduled with cron or a hosting provider's scheduler. The app does not schedule reconciliation automatically. A prototype Termux-compatible Android-side runtime check-in client is included; it must be installed and run manually inside the Android environment. It is not a native APK, Android background service, or automatic boot integration. VPN integration and scheduling workers are not implemented. API bearer-token authentication now protects data endpoints and interactive API documentation. Hosting is not assumed to be provisioned. Tests are present but should be run in a clean local environment before deployment.

## Run locally

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Generate a strong token and export it in your shell before starting the app:
export MONKEY_BOT_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/docs` for interactive API documentation, and `http://127.0.0.1:8000/health` for the health check.

Install the development dependencies and run tests with:

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

GitHub Actions runs the same test command on pushes and pull requests.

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
- `POST /api/assignments` (requires an active account and online instance), `GET /api/assignments`, `POST /api/assignments/{assignment_id}/release`, and `GET /api/assignments/history` (optional `limit`, 1–500)
- `POST /api/activity` and `GET /api/activity` (optional `account_id`, `limit` query parameters)
- `GET /api/activity/summary` (optional `account_id` query parameter)

Activity types: `stamina`, `rally`, `event_points`, `upgrade`, and `note`.

Set `MONKEY_BOT_API_TOKEN` to a long, random secret before starting the service. The dashboard asks for this token and keeps it only in the current browser tab's session storage. Requests to `/api/*`, `/docs`, `/redoc`, and `/openapi.json` require an `Authorization: Bearer <token>` header. If the token is unset, protected endpoints fail closed with HTTP 503. `/health` remains public for uptime checks. Use HTTPS before any remote access, and do not commit the token.

The registry stores account labels and optional reference text only. Do not put game passwords, email passwords, VPN credentials, or access tokens in account records or notes. A dedicated encrypted secret-management design must be implemented before credentials are supported.

## Instance heartbeat agent (prototype)

A small Python check-in client is available at `scripts/instance_heartbeat.py`. It reports only instance health; it does not automate or interact with the game. It requires Python 3.10+ and the standard library.

Generate a per-instance token from that instance's dashboard control, then configure the agent using environment variables (never commit the token):

```bash
export MONKEY_BOT_URL="https://your-secure-monkey-bot-host"
export MONKEY_BOT_INSTANCE_ID="your-instance-id"
export MONKEY_BOT_HEARTBEAT_TOKEN="the-one-time-token-from-the-dashboard"
export MONKEY_BOT_HEARTBEAT_INTERVAL="60"
python scripts/instance_heartbeat.py
```

The agent checks in every 60 seconds by default and retries on the next interval after failures. Remote URLs must use HTTPS; plain HTTP is accepted only for localhost/loopback development. Keep the token private. Rotating it in the dashboard invalidates the previous token. The agent is a prototype and has not been installed on a provisioned Android runtime. Its heartbeat proves only that the host-side agent can reach the API. Android runtime verification requires a separate component running inside the Android environment to call `/api/instances/{instance_id}/runtime-heartbeat` with that instance's bearer token; that Android-side component is not implemented or installed yet.

### Android-side runtime check-in (Termux prototype)

The separate `scripts/android_runtime_heartbeat.py` client can run inside an Android environment that has Python available (for example, Termux). This is distinct from the Linux host heartbeat: it verifies that this Python process inside Android can reach the API. It does not prove the game app is open, automate gameplay, or provide a native Android service.

In the Android environment, place the script on the device and configure it with the instance ID and the per-instance token generated in the dashboard:

```bash
export MONKEY_BOT_URL="https://your-secure-monkey-bot-host"
export MONKEY_BOT_INSTANCE_ID="your-instance-id"
export MONKEY_BOT_HEARTBEAT_TOKEN="the-one-time-token-from-the-dashboard"
export MONKEY_BOT_RUNTIME_INTERVAL="60"
python android_runtime_heartbeat.py
```

For a guided Termux setup, put `install_termux_runtime.sh` and `android_runtime_heartbeat.py` in the same directory on the Android device, then run `bash install_termux_runtime.sh`. The installer asks for the HTTPS URL, instance ID, and token (hidden input), saves the config with owner-only file permissions, and creates a launcher under `~/.termux/boot/`. Run the generated launcher once to start check-ins immediately. To start automatically after device reboot, install and open the separate Termux:Boot app once; the installer cannot install that app for you. The launcher uses `termux-wake-lock` when available and writes logs under `~/.local/share/monkey-bot/runtime.log`. Android battery management may still stop background activity; configure the device's battery settings as needed.

Use HTTPS for remote connections. Keep the token private; do not paste it into shared logs or commit it to source control. The client retries at the next interval after a failed check-in. The same per-instance token authorizes the host and runtime check-in endpoints; rotating it invalidates both clients' old token.

### Run the agent as a Linux service (systemd)

For a Linux host that uses systemd, run the included guided installer from
the root of a checked-out Monkey Bot repository:

```bash
sudo bash scripts/install_heartbeat_service.sh
```

It checks for systemd and Python 3.10+, creates the restricted `monkeybot`
system user if needed, installs the standard-library agent, and prompts for
the HTTPS endpoint, instance ID, and one-time instance token (the token prompt
does not echo). It writes the credential to
`/etc/monkey-bot/heartbeat.env` with root-only permissions, installs the
hardened unit, and enables the service. Check it with:

```bash
sudo systemctl status monkey-bot-heartbeat
sudo journalctl -u monkey-bot-heartbeat -f
```

The installer does not provision a VM, install Android, or deploy the Monkey Bot
API. Run it only on the intended Linux host after the API endpoint is deployed
behind HTTPS. The environment file contains the instance credential and must
remain readable only by root.

## Security status

Bearer-token authentication is now implemented for API data routes and API documentation. This is a single shared admin token, not multi-user or role-based authorization. Keep the service local until HTTPS, firewall restrictions, secure secret handling, and deployment hardening are configured. Never expose it directly to the public internet.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard (initial local version implemented; needs authentication before remote use).
3. Account activity and event tracking (initial logging implemented).
4. Account and instance lifecycle management (account statuses, instance status controls, and assignment release/history implemented).
5. Android runtime provisioning and remote access.
6. Per-instance VPN configuration and health monitoring.
7. Scheduling, notifications, and additional permitted task workflows.

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## License

GNU General Public License v3.0 (GPL-3.0).
