#!/usr/bin/env bash
# MonkeyBot Linux (Debian/Ubuntu, incl. ChromeOS Crostini) source install.
# For a packaged install use the tarball/.deb from
# packaging/linux/build_linux_release.sh instead.
rm -f "$HOME/.local/share/applications/ant-legion-universe.desktop" "$HOME/.local/share/icons/hicolor/512x512/apps/ant_legion_universe.png"
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Debian/Ubuntu Linux, including ChromeOS Crostini." >&2
  echo "On other distros install python3>=3.11, adb and tesseract, then see docs/LINUX.md." >&2
  exit 1
fi
if [[ "${EUID}" -eq 0 ]]; then SUDO=(); else SUDO=(sudo); fi

echo "[Ant Legion Multiverse] Installing Linux system dependencies…"
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y adb psmisc python3 python3-venv python3-tk hicolor-icon-theme desktop-file-utils
# Tesseract is optional (RapidOCR is primary): never fail the install
# over it; the app detects the executable and degrades gracefully.
"${SUDO[@]}" apt-get install -y tesseract-ocr || \
  echo "[Ant Legion Multiverse] WARNING: tesseract-ocr not installed; Tesseract OCR paths will report unavailable (RapidOCR still works)." >&2

python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit(
        f"MonkeyBot needs Python >= 3.11, found {sys.version.split()[0]}. "
        "Install a newer python3 (e.g. deadsnakes PPA on Ubuntu) and re-run."
    )
print(f"[Ant Legion Multiverse] Python {sys.version.split()[0]} OK")
PY

echo "[Ant Legion Multiverse] Creating/updating the Python virtual environment…"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip wheel
# Pinned runtime dependencies only. The dev toolchain
# (ruff/mypy/playwright/coverage) is for CI/contributors and must not
# land on a user machine. requirements-runtime.lock is the complete
# exact-version closure; --no-deps keeps the installed set exactly
# that closure (single pinned opencv-python-headless build, never a
# GUI opencv-python), and requirements.lock +
# constraints.txt keep user and CI versions from drifting. The
# declarations below are listed too so a lock/declaration mismatch
# fails loudly instead of silently installing the wrong set.
# Remove the GUI OpenCV build from older installs first (it shares
# cv2 files with the headless build), plus the legacy
# rapidocr-onnxruntime package replaced by rapidocr 3.x; absent is fine.
.venv/bin/python -m pip uninstall -y opencv-python rapidocr-onnxruntime >/dev/null 2>&1 || true
.venv/bin/python -m pip install --no-deps -r requirements-runtime.lock \
  -r requirements.txt -c requirements.lock -c constraints.txt \
  "pytesseract>=0.3.13,<1" "PyQt6-WebEngine>=6.7,<7"

echo "[Ant Legion Multiverse] Generating the universe desktop icons…"
.venv/bin/python "$ROOT/scripts/generate_universe_icons.py"
PYTHONPATH="$ROOT" .venv/bin/python -c "import app.main; print('MonkeyBot FastAPI import: OK')"

ICON_ROOT="$ROOT/assets/icons"
for name in ant_legion_multiverse monkeybot_desktop monkey_multiplayer; do
  test -s "$ICON_ROOT/$name.png"
done

APP_DIR="$HOME/.local/share/applications"
ICON_THEME="$HOME/.local/share/icons/hicolor"
DESKTOP_DIR="$HOME/Desktop"
if command -v xdg-user-dir >/dev/null 2>&1; then
  configured_desktop="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  if [[ -n "$configured_desktop" ]]; then DESKTOP_DIR="$configured_desktop"; fi
fi
mkdir -p "$APP_DIR" "$DESKTOP_DIR" "$ICON_THEME/512x512/apps"

for name in ant_legion_multiverse monkeybot_desktop monkey_multiplayer; do
  install -m 0644 "$ICON_ROOT/$name.png" "$ICON_THEME/512x512/apps/$name.png"
done
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f "$ICON_THEME" >/dev/null 2>&1 || true
fi

# Remove the legacy duplicate desktop launcher from menus and Desktop.
rm -f "$APP_DIR/monkey-emulator.desktop" \
  "$APP_DIR/Monkey Emulator.desktop" \
  "$DESKTOP_DIR/Monkey Emulator.desktop" \
  "$DESKTOP_DIR/monkey-emulator.desktop" \
  "$DESKTOP_DIR/Ant Legion Universe.desktop"

write_desktop_entry() {
  local file="$1" name="$2" comment="$3" module="$4" icon="$5" extra_args="${6:-}"
  local target="$APP_DIR/$file"
  rm -f "$target" "$DESKTOP_DIR/$name.desktop"
  # Icon is a theme name (installed above), not an absolute path, so the
  # entry keeps working if the checkout moves. Path is never quoted.
  cat > "$target" <<DESKTOP
[Desktop Entry]
Version=1.0
Type=Application
Name=$name
GenericName=$name
Comment=$comment
Exec="$ROOT/.venv/bin/python" -m $module $extra_args
Path=$ROOT
Icon=$icon
Terminal=false
Categories=Game;Utility;
StartupNotify=true
DESKTOP
  chmod 0644 "$target"
  cp "$target" "$DESKTOP_DIR/$name.desktop"
  chmod 0755 "$DESKTOP_DIR/$name.desktop"
  if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_DIR/$name.desktop" metadata::trusted true 2>/dev/null || true
  fi
}

write_desktop_entry "ant-legion-multiverse.desktop" "Ant Legion Multiverse" "Nine universes, one Legion" \
  "app.universe_desktop_launcher" "ant_legion_multiverse"
write_desktop_entry "monkeybot-desktop.desktop" "MonkeyBot Desktop" "Local Ant Legion automation control center" \
  "app.linux_desktop_launcher" "monkeybot_desktop"
write_desktop_entry "monkey-multiplayer.desktop" "Monkey MultiPlayer" "Manage Ant Legion Android instances and farm queues" \
  "app.multiplayer_launcher" "monkey_multiplayer" "--icon monkey_multiplayer"

if command -v desktop-file-validate >/dev/null 2>&1; then
  for file in "$APP_DIR/ant-legion-multiverse.desktop" "$APP_DIR/monkeybot-desktop.desktop" "$APP_DIR/monkey-multiplayer.desktop"; do
    desktop-file-validate "$file"
  done
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

echo
echo "Ant Legion Multiverse desktop setup complete."
echo "Desktop and Applications shortcuts regenerated: Ant Legion Multiverse, MonkeyBot Desktop and Monkey MultiPlayer. Legacy Monkey Emulator duplicates removed."
echo "ADB: $(command -v adb || true)"
echo "Tesseract: $(command -v tesseract || true)"
