#!/usr/bin/env bash
# Register the cross-platform host heartbeat agent with the current user's OS service manager.
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$(command -v python3 || command -v python || true)"
if [[ -z "$PYTHON" ]]; then
  echo "Python 3.10 or newer is required." >&2
  exit 1
fi
"$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'
"$PYTHON" "$ROOT/scripts/instance_heartbeat.py" --install-service
