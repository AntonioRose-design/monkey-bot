#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "MonkeyBot virtual environment is missing. Run ./install_linux.sh first." >&2
  exit 1
fi
LAUNCHER="$ROOT/scripts/launch_monkeybot_linux.sh"
if [[ ! -f "$LAUNCHER" ]]; then
  echo "Linux launcher script is missing: $LAUNCHER" >&2
  exit 1
fi
chmod +x "$LAUNCHER"
"$PYTHON" "$ROOT/scripts/generate_universe_icons.py"
# Icon=monkeybot is a theme name: it only resolves if the PNG is actually
# installed into the hicolor theme (previously it never was, so the
# shortcut showed a generic icon).
ICON_THEME="$HOME/.local/share/icons/hicolor"
mkdir -p "$ICON_THEME/512x512/apps"
install -m 0644 "$ROOT/assets/icons/monkeybot_desktop.png" \
  "$ICON_THEME/512x512/apps/monkeybot.png"
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f "$ICON_THEME" >/dev/null 2>&1 || true
fi
DESKTOP_DIR="$HOME/Desktop"
if command -v xdg-user-dir >/dev/null 2>&1; then
  configured_desktop="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  if [[ -n "$configured_desktop" ]]; then DESKTOP_DIR="$configured_desktop"; fi
fi
write_desktop_entry() {
  local destination="$1"
  mkdir -p "$(dirname "$destination")"
  cat > "$destination" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=MonkeyBot Desktop
Comment=Launch MonkeyBot Desktop control center
Exec="$LAUNCHER"
Path=$ROOT
Icon=monkeybot
StartupWMClass=MonkeyBot Desktop
Terminal=false
Categories=Game;Utility;
StartupNotify=true
EOF
  chmod 755 "$destination"
}
mkdir -p "$DESKTOP_DIR"
write_desktop_entry "$DESKTOP_DIR/MonkeyBot Desktop.desktop"
if command -v gio >/dev/null 2>&1; then gio set "$DESKTOP_DIR/MonkeyBot Desktop.desktop" metadata::trusted true 2>/dev/null || true; fi
write_desktop_entry "$HOME/.local/share/applications/monkeybot-desktop.desktop"
chmod 644 "$HOME/.local/share/applications/monkeybot-desktop.desktop"
if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$HOME/.local/share/applications/monkeybot-desktop.desktop"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
echo "Created MonkeyBot Desktop launcher on Desktop (when available) and Applications menu."
