# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The first software foundation is now in place:

- FastAPI service with a health endpoint.
- SQLite database for account and Android-instance records.
- Account-to-instance assignments with database-enforced one-active-assignment limits.
- Environment-based database path configuration.
- Basic API tests for health, creation, assignment, and duplicate-assignment protection.

The Android runtime, web dashboard, VPN integration, and scheduling workers are not implemented yet. Hosting is not assumed to be provisioned.

## Run locally

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the interactive API documentation and `http://127.0.0.1:8000/health` for the health check.

Run tests with:

```bash
python -m unittest discover -s tests -v
```

## Initial API

- `GET /health`
- `POST /api/accounts` and `GET /api/accounts`
- `POST /api/instances` and `GET /api/instances`
- `POST /api/assignments` and `GET /api/assignments`

The registry stores account labels and optional reference text only. Do not put game passwords, email passwords, VPN credentials, or access tokens in account records or notes. A dedicated encrypted secret-management design must be implemented before credentials are supported.

## Planned stages

1. Core registry and configuration (current).
2. Dashboard and account activity tracking.
3. Android runtime provisioning and remote access.
4. Per-instance VPN configuration and health monitoring.
5. Scheduling, notifications, and additional permitted task workflows.

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## License

GNU General Public License v3.0 (GPL-3.0).
