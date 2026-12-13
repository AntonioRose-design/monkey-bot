#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "\${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Debian/Ubuntu Linux, including ChromeOS Crostini." >&2
  exit 1
fi
if [[ "\${EUID}" -eq 0 ]]; then SUDO=(); else SUDO=(sudo); fi
echo "[MonkeyBot] Installing Linux system dependencies…"
"\${SUDO[@]}" apt-get update
"\${SUDO[@]}" apt-get install -y tesseract-ocr adb python3-venv python3-tk libwebkit2gtk-4.1-0 python3-dev python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 libgirepository1.0-dev libcairo2-dev build-essential pkg-config
echo "[MonkeyBot] Creating/updating the Python virtual environment…"
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install --upgrade pip wheel
.venv/bin/python -m pip install -r requirements.txt pytesseract pywebview
chmod +x Create-MonkeyBot-Desktop.sh
./Create-MonkeyBot-Desktop.sh
echo
echo "MonkeyBot Desktop setup complete. Launch it from Desktop or Applications."
echo "ADB: $(command -v adb || true)"
echo "Tesseract: $(command -v tesseract || true)"
