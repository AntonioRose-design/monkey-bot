#!/usr/bin/env bash
# Build MonkeyBot Linux release artifacts from a clean checkout:
#   dist/monkeybot-<version>-linux-x86_64.tar.gz   (always)
#   dist/monkeybot_<version>_amd64.deb             (when dpkg-deb exists)
#   dist/MonkeyBot-<version>-x86_64.AppImage       (when appimagetool exists)
#   dist/SHA256SUMS                                (always)
# Version comes from app/version.py only -- the single source of truth.
# Nothing is signed, uploaded, or published by this script.
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
DIST="$ROOT/dist"
mkdir -p "$DIST"

VERSION="$(sed -n 's/^APP_VERSION = "\([^"]*\)".*/\1/p' app/version.py | head -n1)"
[[ -n "$VERSION" ]] || { echo "APP_VERSION not found in app/version.py" >&2; exit 1; }
echo "[MonkeyBot] Building Linux artifacts for v$VERSION"

STAGE="$(mktemp -d)"
chmod 0755 "$STAGE"  # mktemp is 0700; dpkg-deb rejects that for DEBIAN/
trap 'rm -rf "$STAGE"' EXIT
PAYLOAD="$STAGE/monkeybot-$VERSION"
mkdir -p "$PAYLOAD"

# Stage tracked files only (no .venv, dist, local data, or secrets).
if git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git -C "$ROOT" ls-files -z | while IFS= read -r -d '' f; do
    mkdir -p "$PAYLOAD/$(dirname -- "$f")"
    cp -- "$ROOT/$f" "$PAYLOAD/$f"
  done
else
  tar --exclude='./.venv' --exclude='./dist' --exclude='./data/*.db' \
      --exclude='./.env' -cf - . | tar -xf - -C "$PAYLOAD"
fi
rm -f "$PAYLOAD/.env"

# Icons: generate the four universe icons when Pillow is available,
# otherwise fall back to the committed universe crest so a clean
# checkout still packages. Never ship a desktop entry without an icon.
ICON_DIR="$PAYLOAD/assets/icons"
mkdir -p "$ICON_DIR"
if python3 -c 'import PIL' >/dev/null 2>&1 && [[ -f "$PAYLOAD/scripts/generate_universe_icons.py" ]]; then
  python3 "$PAYLOAD/scripts/generate_universe_icons.py" >/dev/null || true
fi
for name in ant_legion_universe monkeybot_desktop monkey_multiplayer; do
  if [[ ! -s "$ICON_DIR/$name.png" && -s "$ICON_DIR/universe-icon-512.png" ]]; then
    cp "$ICON_DIR/universe-icon-512.png" "$ICON_DIR/$name.png"
  fi
  [[ -s "$ICON_DIR/$name.png" ]] || { echo "Missing icon: $name.png" >&2; exit 1; }
done

install -m 0755 packaging/linux/monkeybot-launcher.sh "$PAYLOAD/monkeybot"
install -m 0755 packaging/linux/install.sh "$PAYLOAD/install.sh"
install -m 0755 packaging/linux/uninstall.sh "$PAYLOAD/uninstall.sh"
printf '%s\n' "$VERSION" > "$PAYLOAD/VERSION"

write_desktop() { # file name comment module icon exec-prefix
  local file="$1" name="$2" comment="$3" module="$4" icon="$5" prefix="$6"
  cat > "$file" <<DESKTOP
[Desktop Entry]
Version=1.0
Type=Application
Name=$name
GenericName=$name
Comment=$comment
Exec=env MONKEYBOT_MODULE=$module $prefix
Icon=$icon
Terminal=false
Categories=Game;Utility;
StartupNotify=true
DESKTOP
}

# ---- tarball -------------------------------------------------------------
mkdir -p "$PAYLOAD/share/applications"
write_desktop "$PAYLOAD/share/applications/ant-legion-universe.desktop" \
  "Ant Legion Universe" "Four connected Ant Legion universes" \
  "app.universe_desktop_launcher" "ant_legion_universe" "monkeybot"
write_desktop "$PAYLOAD/share/applications/monkeybot-desktop.desktop" \
  "MonkeyBot Desktop" "Local Ant Legion automation control center" \
  "app.linux_desktop_launcher" "monkeybot_desktop" "monkeybot"
write_desktop "$PAYLOAD/share/applications/monkey-multiplayer.desktop" \
  "Monkey MultiPlayer" "Manage Ant Legion Android instances and farm queues" \
  "app.multiplayer_launcher" "monkey_multiplayer" "monkeybot"
tar -czf "$DIST/monkeybot-$VERSION-linux-x86_64.tar.gz" -C "$STAGE" "monkeybot-$VERSION"
echo "[MonkeyBot] tarball: dist/monkeybot-$VERSION-linux-x86_64.tar.gz"

# ---- .deb ----------------------------------------------------------------
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB="$STAGE/deb"
  mkdir -p "$DEB/DEBIAN" "$DEB/opt/monkeybot" "$DEB/usr/bin" \
    "$DEB/usr/share/applications" \
    "$DEB/usr/share/icons/hicolor/512x512/apps"
  chmod 0755 "$DEB" "$DEB/DEBIAN"
  cp -a "$PAYLOAD/." "$DEB/opt/monkeybot/"
  rm -rf "$DEB/opt/monkeybot/share"
  cat > "$DEB/usr/bin/monkeybot" <<'WRAPPER'
#!/bin/sh
exec env MONKEYBOT_PAYLOAD=/opt/monkeybot /opt/monkeybot/monkeybot "$@"
WRAPPER
  chmod 0755 "$DEB/usr/bin/monkeybot"
  for entry in ant-legion-universe monkeybot-desktop monkey-multiplayer; do
    install -m 0644 "$PAYLOAD/share/applications/$entry.desktop" \
      "$DEB/usr/share/applications/$entry.desktop"
  done
  for name in ant_legion_universe monkeybot_desktop monkey_multiplayer; do
    install -m 0644 "$ICON_DIR/$name.png" \
      "$DEB/usr/share/icons/hicolor/512x512/apps/$name.png"
  done
  cat > "$DEB/DEBIAN/control" <<CONTROL
Package: monkeybot
Version: $VERSION
Section: games
Priority: optional
Architecture: amd64
Depends: python3 (>= 3.11), python3-venv, adb, tesseract-ocr, hicolor-icon-theme
Maintainer: AntonioRose-design
Description: MonkeyBot Desktop for Ant Legion Swarm
 Local-first Ant Legion automation control center. First launch creates
 a per-user Python virtual environment under ~/.local/share/monkeybot.
CONTROL
  dpkg-deb --root-owner-group --build "$DEB" \
    "$DIST/monkeybot_${VERSION}_amd64.deb" >/dev/null
  echo "[MonkeyBot] deb: dist/monkeybot_${VERSION}_amd64.deb"
else
  echo "[MonkeyBot] dpkg-deb not found; skipping .deb" >&2
fi

# ---- AppImage --------------------------------------------------------------
APPDIR="$STAGE/MonkeyBot.AppDir"
mkdir -p "$APPDIR/usr/share/applications" \
  "$APPDIR/usr/share/icons/hicolor/512x512/apps"
cp -a "$PAYLOAD/." "$APPDIR/"
rm -rf "$APPDIR/share"
cat > "$APPDIR/AppRun" <<'APPRUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec env MONKEYBOT_PAYLOAD="$HERE" "$HERE/monkeybot" "$@"
APPRUN
chmod 0755 "$APPDIR/AppRun"
install -m 0644 "$PAYLOAD/share/applications/monkeybot-desktop.desktop" \
  "$APPDIR/monkeybot-desktop.desktop"
install -m 0644 "$ICON_DIR/monkeybot_desktop.png" "$APPDIR/monkeybot_desktop.png"
for name in ant_legion_universe monkeybot_desktop monkey_multiplayer; do
  install -m 0644 "$ICON_DIR/$name.png" \
    "$APPDIR/usr/share/icons/hicolor/512x512/apps/$name.png"
done
if command -v appimagetool >/dev/null 2>&1; then
  ARCH=x86_64 appimagetool "$APPDIR" \
    "$DIST/MonkeyBot-$VERSION-x86_64.AppImage" >/dev/null
  echo "[MonkeyBot] AppImage: dist/MonkeyBot-$VERSION-x86_64.AppImage"
else
  echo "[MonkeyBot] appimagetool not found; AppDir staged but AppImage skipped" >&2
  echo "[MonkeyBot] Install appimagetool and re-run to produce the AppImage." >&2
fi

( cd "$DIST" && sha256sum monkeybot-"$VERSION"-linux-x86_64.tar.gz \
    monkeybot_"$VERSION"_amd64.deb MonkeyBot-"$VERSION"-x86_64.AppImage \
    2>/dev/null > SHA256SUMS || true )
cat "$DIST/SHA256SUMS"
