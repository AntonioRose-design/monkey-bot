#!/usr/bin/env bash
# Compatibility entry point for the vault-backed per-user heartbeat service.
# Secrets are passed to the Python process once and stored in the OS credential vault;
# no credential is written to a service unit or environment file.
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run as your normal logged-in user (do not use sudo)." >&2
  exit 1
fi
if [[ ! -d /run/systemd/system ]]; then
  echo "A logged-in systemd user session is required for this Linux installer." >&2
  exit 1
fi
if [[ ! -f scripts/instance_heartbeat.py ]]; then
  echo "Run this script from the root of a MonkeyBot checkout." >&2
  exit 1
fi

PYTHON="${PYTHON:-$(command -v python3 || true)}"
if [[ -z "$PYTHON" ]] || ! "$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
  echo "Python 3.10 or newer is required." >&2
  exit 1
fi

read -r -p "MonkeyBot HTTPS base URL (or local loopback URL): " BOT_URL
read -r -p "Registered instance ID: " INSTANCE_ID
read -r -s -p "One-time heartbeat token or local desktop API token: " BOOTSTRAP_TOKEN
printf '\n'

if [[ "$BOT_URL" != https://* && "$BOT_URL" != http://127.0.0.1:* && "$BOT_URL" != http://localhost:* && "$BOT_URL" != http://\[::1\]:* ]]; then
  echo "Remote base URLs must use HTTPS; HTTP is allowed only for loopback." >&2
  exit 1
fi
if [[ "$BOT_URL" =~ [[:space:]] || "$BOT_URL" == *"?"* || "$BOT_URL" == *"#"* ]]; then
  echo "The base URL must not contain whitespace, query strings or fragments." >&2
  exit 1
fi
if [[ ! "$INSTANCE_ID" =~ ^[A-Za-z0-9_-]{1,100}$ ]]; then
  echo "Instance ID may contain only letters, numbers, underscores and hyphens." >&2
  exit 1
fi
if [[ -z "$BOOTSTRAP_TOKEN" || "$BOOTSTRAP_TOKEN" =~ [[:space:]] ]]; then
  echo "A non-empty token without whitespace is required." >&2
  exit 1
fi

export MONKEY_BOT_URL="$BOT_URL"
export MONKEY_BOT_INSTANCE_ID="$INSTANCE_ID"
export MONKEY_BOT_HEARTBEAT_TOKEN="$BOOTSTRAP_TOKEN"
export MONKEY_BOT_HEARTBEAT_INTERVAL="${MONKEY_BOT_HEARTBEAT_INTERVAL:-60}"
export MONKEY_BOT_HEARTBEAT_TIMEOUT="${MONKEY_BOT_HEARTBEAT_TIMEOUT:-10}"
unset BOOTSTRAP_TOKEN BOT_URL INSTANCE_ID

# Python verifies Secret Service/keyring storage and generates a per-user
# systemd unit whose ExecStart contains only the URL and instance ID.
exec "$PYTHON" scripts/instance_heartbeat.py --install-service
