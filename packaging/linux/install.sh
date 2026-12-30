#!/usr/bin/env bash
# Per-user install from an extracted MonkeyBot Linux tarball.
# Installs to ~/.local/share/monkeybot/app, links ~/.local/bin/monkeybot,
# and registers desktop entries + theme icons. No sudo, no apt.
set -Eeuo pipefail
SRC="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/monkeybot/app"
BIN_DIR="$HOME/.local/bin"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_THEME="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"

rm -f "$APP_DIR/ant-legion-universe.desktop" "$ICON_THEME/512x512/apps/ant_legion_universe.png"
mkdir -p "$DEST" "$BIN_DIR" "$APP_DIR" "$ICON_THEME/512x512/apps"
# Preserve user data across upgrades: never overwrite an existing data/.
tar --exclude='./data' -cf - -C "$SRC" . | tar -xf - -C "$DEST"
ln -sf "$DEST/monkeybot" "$BIN_DIR/monkeybot"
for name in ant_legion_multiverse monkeybot_desktop monkey_multiplayer; do
  install -m 0644 "$DEST/assets/icons/$name.png" \
    "$ICON_THEME/512x512/apps/$name.png"
done
for entry in ant-legion-multiverse monkeybot-desktop monkey-multiplayer; do
  install -m 0644 "$DEST/share/applications/$entry.desktop" "$APP_DIR/$entry.desktop"
done
command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && \
  gtk-update-icon-cache -f "$ICON_THEME" >/dev/null 2>&1 || true
echo "MonkeyBot installed. Launch: monkeybot  (or from your Applications menu)"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *)
  echo "Note: $BIN_DIR is not on your PATH; add it or use the menu entry." ;;
esac
