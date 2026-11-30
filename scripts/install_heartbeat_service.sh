#!/usr/bin/env bash
# Install the per-instance heartbeat agent on a Linux systemd host.
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash scripts/install_heartbeat_service.sh" >&2
  exit 1
fi
if [[ ! -d /run/systemd/system ]]; then
  echo "systemd is required; this installer does not support Android or non-systemd hosts." >&2
  exit 1
fi
if [[ ! -f scripts/instance_heartbeat.py || ! -f services/monkey-bot-heartbeat.service ]]; then
  echo "Run this script from the root of a Monkey Bot checkout." >&2
  exit 1
fi

PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]] || ! "$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
  echo "Python 3.10 or newer is required." >&2
  exit 1
fi

read -r -p "Secure Monkey Bot HTTPS base URL: " BOT_URL
read -r -p "Instance ID: " INSTANCE_ID
read -r -s -p "One-time instance heartbeat token: " HEARTBEAT_TOKEN
printf '\n'

if [[ "$BOT_URL" != https://* || "$BOT_URL" =~ [[:space:]] ]]; then
  echo "The remote base URL must start with https:// and contain no whitespace." >&2
  exit 1
fi
if [[ ! "$INSTANCE_ID" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "Instance ID may contain only letters, numbers, underscores, and hyphens." >&2
  exit 1
fi
if [[ -z "$HEARTBEAT_TOKEN" || "$HEARTBEAT_TOKEN" =~ [[:space:]] || "$HEARTBEAT_TOKEN" == *"="* ]]; then
  echo "Token must be non-empty and contain no whitespace or '=' characters." >&2
  exit 1
fi

if ! id monkeybot >/dev/null 2>&1; then
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin monkeybot
fi

install -d -o root -g root -m 755 /opt/monkey-bot/scripts
install -o root -g root -m 644 scripts/instance_heartbeat.py /opt/monkey-bot/scripts/instance_heartbeat.py
install -d -o root -g root -m 700 /etc/monkey-bot
ENV_TMP="$(mktemp /etc/monkey-bot/heartbeat.env.XXXXXX)"
trap 'rm -f "$ENV_TMP"' EXIT
{
  printf 'MONKEY_BOT_URL=%s\n' "$BOT_URL"
  printf 'MONKEY_BOT_INSTANCE_ID=%s\n' "$INSTANCE_ID"
  printf 'MONKEY_BOT_HEARTBEAT_TOKEN=%s\n' "$HEARTBEAT_TOKEN"
  printf 'MONKEY_BOT_HEARTBEAT_INTERVAL=60\n'
  printf 'MONKEY_BOT_HEARTBEAT_TIMEOUT=10\n'
} > "$ENV_TMP"
chown root:root "$ENV_TMP"
chmod 600 "$ENV_TMP"
mv -f "$ENV_TMP" /etc/monkey-bot/heartbeat.env
unset HEARTBEAT_TOKEN

install -o root -g root -m 644 services/monkey-bot-heartbeat.service /etc/systemd/system/monkey-bot-heartbeat.service
systemctl daemon-reload
systemctl enable --now monkey-bot-heartbeat.service
echo "Installed. Check status with: systemctl status monkey-bot-heartbeat"
