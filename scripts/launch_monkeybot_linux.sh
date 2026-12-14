#!/usr/bin/env bash
set -Eeuo pipefail
# Disable WebKitGTK GPU paths that can swallow pointer events in Crostini.
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "MonkeyBot virtual environment is missing. Run ./install_linux.sh first." >&2
  exit 1
fi
cd "$ROOT"
exec "$PYTHON" -m app.linux_desktop_launcher
