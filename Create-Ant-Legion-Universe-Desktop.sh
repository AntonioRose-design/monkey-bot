#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then PYTHON="$(command -v python3)"; fi
"$PYTHON" "$ROOT/scripts/generate_universe_icon.py"
ICON="$ROOT/assets/universe_icon.png"
mkdir -p "$HOME/.local/share/applications" "$HOME/Desktop"
cat > "$HOME/.local/share/applications/ant-legion-universe.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Ant Legion Universe
Comment=All Universes • One Legion
Exec="$PYTHON" -m app.universe_desktop_launcher
Path="$ROOT"
Icon="$ICON"
Terminal=false
Categories=Game;Utility;
StartupNotify=true
EOF
chmod 0644 "$HOME/.local/share/applications/ant-legion-universe.desktop"
if [[ -d "$HOME/Desktop" ]]; then
  cp "$HOME/.local/share/applications/ant-legion-universe.desktop" "$HOME/Desktop/Ant Legion Universe.desktop"
  chmod +x "$HOME/Desktop/Ant Legion Universe.desktop"
  if command -v gio >/dev/null 2>&1; then gio set "$HOME/Desktop/Ant Legion Universe.desktop" metadata::trusted true 2>/dev/null || true; fi
fi
echo "Installed Ant Legion Universe in Applications and Desktop."
