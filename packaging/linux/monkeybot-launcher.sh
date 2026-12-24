#!/usr/bin/env bash
# MonkeyBot Linux launcher shipped in the tarball / .deb / AppImage.
# First run creates a per-user virtual environment and installs the
# runtime dependencies; later runs reuse it. The application payload is
# read-only in the .deb/AppImage layouts, so all mutable state (venv,
# data) lives under ~/.local/share/monkeybot.
set -Eeuo pipefail

PAYLOAD="${MONKEYBOT_PAYLOAD:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)}"
STATE="${XDG_DATA_HOME:-$HOME/.local/share}/monkeybot"
VENV="$STATE/venv"
MODULE="${MONKEYBOT_MODULE:-app.linux_desktop_launcher}"

if [[ ! -f "$PAYLOAD/app/version.py" ]]; then
  echo "MonkeyBot payload not found at $PAYLOAD" >&2
  exit 1
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  command -v python3 >/dev/null 2>&1 || { echo "python3 (>=3.11) is required" >&2; exit 1; }
  python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit(f"MonkeyBot needs Python >= 3.11, found {sys.version.split()[0]}")
PY
  echo "[MonkeyBot] First run: creating virtual environment in $VENV"
  mkdir -p "$STATE"
  python3 -m venv "$VENV"
  "$VENV/bin/python" -m pip install --upgrade pip wheel
  # Runtime only: never the dev toolchain (ruff/mypy/playwright) on a user box.
  "$VENV/bin/python" -m pip install -r "$PAYLOAD/requirements.txt" \
    "pytesseract>=0.3.13,<1" "PyQt6-WebEngine>=6.7,<7"
fi

mkdir -p "$STATE/data"
cd "$PAYLOAD"
PYTHONPATH="$PAYLOAD" exec "$VENV/bin/python" -m "$MODULE" "$@"
