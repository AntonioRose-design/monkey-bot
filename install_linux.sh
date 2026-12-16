#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Debian/Ubuntu Linux, including ChromeOS Crostini." >&2
  exit 1
fi
if [[ "${EUID}" -eq 0 ]]; then SUDO=(); else SUDO=(sudo); fi
echo "[MonkeyBot] Installing Linux system dependencies…"
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y tesseract-ocr adb psmisc python3-venv python3-tk python3-dev python3-pil hicolor-icon-theme build-essential pkg-config
echo "[MonkeyBot] Creating/updating the Python virtual environment…"
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install --upgrade pip wheel
.venv/bin/python -m pip install -r requirements-dev.txt fastapi "uvicorn[standard]" httpx pillow pytesseract PyQt6-WebEngine
echo "[MonkeyBot] Verifying the complete FastAPI application imports cleanly…"
PYTHONPATH="$ROOT" .venv/bin/python -c "import app.main; print('MonkeyBot FastAPI import: OK')"
python3 "$ROOT/scripts/generate_monkeybot_icon.py"
.venv/bin/python -m app.multiplayer_icon
ICON_SOURCE="$ROOT/assets/monkeybot_icon.png"
ICON_HICOLOR="$HOME/.local/share/icons/hicolor/256x256/apps/monkeybot.png"
ICON_LOCAL="$HOME/.local/share/icons/monkeybot.png"
if [[ -f "$ICON_SOURCE" ]]; then
  mkdir -p "$(dirname "$ICON_HICOLOR")" "$(dirname "$ICON_LOCAL")"
  if [[ ! -f "$HOME/.local/share/icons/hicolor/index.theme" ]]; then
    cat > "$HOME/.local/share/icons/hicolor/index.theme" <<'THEME'
[Icon Theme]
Name=Hicolor
Comment=Fallback icon theme
Directories=256x256/apps
[256x256/apps]
Size=256
Context=Applications
Type=Fixed
THEME
  fi
  install -m 0644 "$ICON_SOURCE" "$ICON_HICOLOR"
  install -m 0644 "$ICON_SOURCE" "$ICON_LOCAL"
  if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
  fi
else
  echo "[MonkeyBot] Warning: assets/monkeybot_icon.png is missing." >&2
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
chmod +x Create-MonkeyBot-Desktop.sh
./Create-MonkeyBot-Desktop.sh

# Install the separate four-Universe native desktop application.
chmod +x Create-Ant-Legion-Universe-Desktop.sh
./Create-Ant-Legion-Universe-Desktop.sh

# Register Monkey MultiPlayer as its own application in the desktop launcher.
APP_DIR="$HOME/.local/share/applications"
mkdir -p "$APP_DIR"
cat > "$APP_DIR/monkey-multiplayer.desktop" <<DESKTOP
[Desktop Entry]
Version=1.0
Type=Application
Name=Monkey MultiPlayer
GenericName=Android Instance Manager
Comment=Manage Ant Legion Android nests with Monkey Emulator
Exec="$ROOT/.venv/bin/python" -m app.multiplayer_launcher
Path=$ROOT
Icon=$ROOT/assets/monkey_multiplayer_icon.png
Terminal=false
Categories=Game;Utility;
StartupNotify=true
DESKTOP
chmod 0644 "$APP_DIR/monkey-multiplayer.desktop"

# Also place a direct desktop shortcut when a desktop folder is available.
DESKTOP_DIR="$HOME/Desktop"
if command -v xdg-user-dir >/dev/null 2>&1; then
  configured_desktop="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  if [ -n "$configured_desktop" ]; then
    DESKTOP_DIR="$configured_desktop"
  fi
fi
mkdir -p "$DESKTOP_DIR"
cp "$APP_DIR/monkey-multiplayer.desktop" "$DESKTOP_DIR/Monkey MultiPlayer.desktop"
chmod 0755 "$DESKTOP_DIR/Monkey MultiPlayer.desktop"

if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$APP_DIR/monkey-multiplayer.desktop"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

echo
echo "MonkeyBot Desktop setup complete. Launch it from Desktop or Applications."
echo "Monkey MultiPlayer shortcut: $APP_DIR/monkey-multiplayer.desktop"
echo "ADB: $(command -v adb || true)"
echo "Tesseract: $(command -v tesseract || true)"
