#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "MonkeyBot virtual environment is missing. Run ./install_linux.sh first." >&2
  exit 1
fi
LAUNCHER="$ROOT/scripts/launch_monkeybot_linux.sh"
mkdir -p "$ROOT/scripts"
cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
set -Eeuo pipefail
cd "$ROOT"
exec "$PYTHON" -m app.linux_desktop_launcher
EOF
chmod +x "$LAUNCHER"
"$PYTHON" "$ROOT/scripts/generate_monkeybot_icon.py"
ICON="monkeybot"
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
Icon=$ICON
StartupWMClass=MonkeyBot Desktop
Terminal=false
Categories=Game;Utility;
StartupNotify=true
EOF
  chmod 755 "$destination"
}
mkdir -p "$HOME/Desktop"
write_desktop_entry "$HOME/Desktop/MonkeyBot Desktop.desktop"
if command -v gio >/dev/null 2>&1; then gio set "$HOME/Desktop/MonkeyBot Desktop.desktop" metadata::trusted true 2>/dev/null || true; fi
write_desktop_entry "$HOME/.local/share/applications/monkeybot-desktop.desktop"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
echo "Created MonkeyBot Desktop launcher on Desktop (when available) and Applications menu."
