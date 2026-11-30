# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The foundation includes:

- FastAPI service with a health endpoint and interactive API documentation.
- SQLite database for account and Android-instance records, including additive migration support for instance check-in timestamps.
- Account-to-instance assignments with database-enforced one-active-assignment limits, release controls, retained assignment history, active-account-only checks, and online-instance-only assignment checks.
- Browser dashboard for registering accounts and instances, viewing records, creating assignments, changing lifecycle statuses, and viewing each instance's last check-in.
- Account activity log for stamina, rallies, event points, upgrades, and notes, with timezone-aware ISO 8601 timestamps.
- Activity summary endpoint with grouped counts, summed amounts, and latest activity timestamps.
- API tests covering registry operations and activity logging.

A heartbeat API lets an instance agent check in, mark itself online, and record its last-seen time. A manual reconciliation endpoint and dashboard control mark heartbeat-managed instances offline after 300 seconds without a check-in. The reconciliation logic is also available as a command-line maintenance runner that can be scheduled with cron or a hosting provider's scheduler. The app does not schedule it automatically, and an actual Android runtime/agent is not implemented yet. VPN integration and scheduling workers are also not implemented. API bearer-token authentication now protects data endpoints and interactive API documentation. Hosting is not assumed to be provisioned. Tests are present but should be run in a clean local environment before deployment.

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
- `POST /api/instances`, `GET /api/instances`, `PATCH /api/instances/{instance_id}/status` (`planned`, `provisioning`, `online`, `offline`, or `error`), and `POST /api/instances/{instance_id}/heartbeat`; `POST /api/instances/health/reconcile` (optional `stale_after_seconds`, 30–86400; defaults to 300)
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

The agent checks in every 60 seconds by default and retries on the next interval after failures. Remote URLs must use HTTPS; plain HTTP is accepted only for localhost/loopback development. Keep the token private. Rotating it in the dashboard invalidates the previous token. The agent is a prototype and has not been installed on a provisioned Android runtime.

### Run the agent as a Linux service (systemd)

For a Linux Android-hosting VM that uses systemd, the repository includes
`services/monkey-bot-heartbeat.service`. After placing the project at
`/opt/monkey-bot`, creating a dedicated `monkeybot` system user, and creating
its virtual environment, create the private environment file:

```bash
sudo install -d -m 700 -o root -g root /etc/monkey-bot
sudo sh -c 'umask 077; cat > /etc/monkey-bot/heartbeat.env' <<'EOF'
MONKEY_BOT_URL=https://your-secure-monkey-bot-host
MONKEY_BOT_INSTANCE_ID=your-instance-id
MONKEY_BOT_HEARTBEAT_TOKEN=your-one-time-instance-token
MONKEY_BOT_HEARTBEAT_INTERVAL=60
MONKEY_BOT_HEARTBEAT_TIMEOUT=10
EOF
sudo chmod 600 /etc/monkey-bot/heartbeat.env
sudo install -m 644 services/monkey-bot-heartbeat.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now monkey-bot-heartbeat
sudo systemctl status monkey-bot-heartbeat
```

The environment file contains the instance credential and must remain readable
only by root. The service runs as the dedicated `monkeybot` user, restarts
after failures, and applies systemd filesystem/kernel hardening. Adapt paths and
ownership if your installation differs. This unit is for Linux hosts with
systemd; it is not an Android APK or an Android-runtime installer. Do not install
it until the remote Monkey Bot endpoint is deployed behind HTTPS.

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
