# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The initial foundation now includes:

- FastAPI service with a health endpoint and interactive API documentation.
- SQLite database for account and Android-instance records.
- Account-to-instance assignments with database-enforced one-active-assignment limits.
- Environment-based database path configuration.
- Browser dashboard for registering accounts and instances, viewing records, and creating assignments.
- Basic API tests for health, creation, assignment, and duplicate-assignment protection.

The Android runtime, VPN integration, authentication, and scheduling workers are not implemented yet. Hosting is not assumed to be provisioned.

## Run locally

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/docs` for interactive API documentation, and `http://127.0.0.1:8000/health` for the health check.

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

## Security status

The current dashboard and API have no login or role-based authorization. They are for local development only and must not be exposed to the public internet or bound to a public interface until authentication, authorization, and secure deployment settings are implemented.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard (initial version implemented; needs authentication before remote use).
3. Account activity and event tracking.
4. Android runtime provisioning and remote access.
5. Per-instance VPN configuration and health monitoring.
6. Scheduling, notifications, and additional permitted task workflows.

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## License

GNU General Public License v3.0 (GPL-3.0).
