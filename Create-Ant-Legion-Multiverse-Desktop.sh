#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then PYTHON="$(command -v python3)"; fi
"$PYTHON" "$ROOT/scripts/generate_universe_icons.py"
# Install the icon into the hicolor theme and reference it by theme name.
# Path= and Icon= values must not be quoted in a desktop entry.
ICON_THEME="$HOME/.local/share/icons/hicolor"
mkdir -p "$ICON_THEME/512x512/apps" "$HOME/.local/share/applications"
# Clean-replace pre-rename entry/icon.
rm -f "$HOME/.local/share/applications/ant-legion-universe.desktop" \
  "$ICON_THEME/512x512/apps/ant_legion_universe.png"
install -m 0644 "$ROOT/assets/icons/ant_legion_multiverse.png" \
  "$ICON_THEME/512x512/apps/ant_legion_multiverse.png"
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f "$ICON_THEME" >/dev/null 2>&1 || true
fi
DESKTOP_DIR="$HOME/Desktop"
if command -v xdg-user-dir >/dev/null 2>&1; then
  configured_desktop="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  if [[ -n "$configured_desktop" ]]; then DESKTOP_DIR="$configured_desktop"; fi
fi
cat > "$HOME/.local/share/applications/ant-legion-multiverse.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Ant Legion Multiverse
Comment=All Universes • One Legion
Exec="$PYTHON" -m app.universe_desktop_launcher
Path=$ROOT
Icon=ant_legion_multiverse
Terminal=false
Categories=Game;Utility;
StartupNotify=true
EOF
chmod 0644 "$HOME/.local/share/applications/ant-legion-multiverse.desktop"
if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$HOME/.local/share/applications/ant-legion-multiverse.desktop"
fi
if [[ -d "$DESKTOP_DIR" ]]; then
  rm -f "$DESKTOP_DIR/Ant Legion Universe.desktop"
  cp "$HOME/.local/share/applications/ant-legion-multiverse.desktop" "$DESKTOP_DIR/Ant Legion Multiverse.desktop"
  chmod +x "$DESKTOP_DIR/Ant Legion Multiverse.desktop"
  if command -v gio >/dev/null 2>&1; then gio set "$DESKTOP_DIR/Ant Legion Multiverse.desktop" metadata::trusted true 2>/dev/null || true; fi
fi
echo "Installed Ant Legion Multiverse in Applications and Desktop."
