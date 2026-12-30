#!/usr/bin/env bash
# Remove the per-user MonkeyBot Linux install. User data and the venv
# under ~/.local/share/monkeybot are kept unless --purge is given.
set -Eeuo pipefail
STATE="${XDG_DATA_HOME:-$HOME/.local/share}/monkeybot"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_THEME="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"
rm -rf "$STATE/app"
rm -f "$HOME/.local/bin/monkeybot" \
  "$APP_DIR/ant-legion-universe.desktop" \
  "$APP_DIR/ant-legion-multiverse.desktop" \
  "$APP_DIR/monkeybot-desktop.desktop" \
  "$APP_DIR/monkey-multiplayer.desktop" \
  "$ICON_THEME/512x512/apps/ant_legion_universe.png" \
  "$ICON_THEME/512x512/apps/ant_legion_multiverse.png" \
  "$ICON_THEME/512x512/apps/monkeybot_desktop.png" \
  "$ICON_THEME/512x512/apps/monkey_multiplayer.png"
if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$STATE"
  echo "MonkeyBot removed, including venv and data (--purge)."
else
  echo "MonkeyBot removed. Data/venv kept in $STATE (use --purge to delete)."
fi
