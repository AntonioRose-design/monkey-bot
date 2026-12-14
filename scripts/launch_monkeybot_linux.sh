#!/usr/bin/env bash
set -Eeuo pipefail
# Launch the dashboard in a native Qt Chromium window.
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "MonkeyBot virtual environment is missing. Run ./install_linux.sh first." >&2
  exit 1
fi
cd "$ROOT"
exec "$PYTHON" -m app.linux_desktop_launcher
