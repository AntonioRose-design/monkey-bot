#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

if [[ -z "${ANDROID_ROOT:-}" && -z "${ANDROID_DATA:-}" ]] && ! command -v getprop >/dev/null 2>&1; then
  echo "This installer must be run inside Android (for example, in Termux)." >&2
  exit 1
fi

command -v python >/dev/null 2>&1 || {
  echo "Python is missing. In Termux, run: pkg install python" >&2
  exit 1
}

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_AGENT="$SCRIPT_DIR/android_runtime_heartbeat.py"
if [[ ! -f "$SOURCE_AGENT" ]]; then
  echo "Could not find android_runtime_heartbeat.py beside this installer." >&2
  exit 1
fi

APP_DIR="$HOME/.local/share/monkey-bot"
CONFIG_FILE="$HOME/.config/monkey-bot/runtime.env"
BOOT_DIR="$HOME/.termux/boot"
BOOT_SCRIPT="$BOOT_DIR/20-monkey-bot-runtime"
mkdir -p "$APP_DIR" "$(dirname "$CONFIG_FILE")"
chmod 700 "$APP_DIR" "$(dirname "$CONFIG_FILE")"
install -m 700 "$SOURCE_AGENT" "$APP_DIR/android_runtime_heartbeat.py"

read -r -p "Monkey Bot HTTPS URL: " BOT_URL
read -r -p "Instance ID: " INSTANCE_ID
read -r -s -p "One-time instance token: " INSTANCE_TOKEN
printf '\n'
read -r -p "Check-in interval seconds [60]: " INTERVAL
INTERVAL="${INTERVAL:-60}"

case "$BOT_URL" in
  https://*) ;;
  *)
    echo "Remote runtime check-ins require an HTTPS URL." >&2
    exit 1
    ;;
esac
if [[ -z "$INSTANCE_ID" || -z "$INSTANCE_TOKEN" ]]; then
  echo "Instance ID and token cannot be empty." >&2
  exit 1
fi
if ! [[ "$INTERVAL" =~ ^[0-9]+$ ]] || (( INTERVAL < 15 || INTERVAL > 3600 )); then
  echo "Interval must be an integer between 15 and 3600." >&2
  exit 1
fi

{
  printf 'export MONKEY_BOT_URL=%q\n' "$BOT_URL"
  printf 'export MONKEY_BOT_INSTANCE_ID=%q\n' "$INSTANCE_ID"
  printf 'export MONKEY_BOT_HEARTBEAT_TOKEN=%q\n' "$INSTANCE_TOKEN"
  printf 'export MONKEY_BOT_RUNTIME_INTERVAL=%q\n' "$INTERVAL"
} > "$CONFIG_FILE"
chmod 600 "$CONFIG_FILE"
unset INSTANCE_TOKEN

mkdir -p "$BOOT_DIR"
chmod 700 "$BOOT_DIR"
cat > "$BOOT_SCRIPT" <<'BOOT'
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
APP_DIR="$HOME/.local/share/monkey-bot"
CONFIG_FILE="$HOME/.config/monkey-bot/runtime.env"
LOG_FILE="$HOME/.local/share/monkey-bot/runtime.log"
PID_FILE="$HOME/.local/share/monkey-bot/runtime.pid"

[[ -r "$CONFIG_FILE" ]] || exit 0
if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  exit 0
fi
source "$CONFIG_FILE"
if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock
fi
cd "$APP_DIR"
nohup python "$APP_DIR/android_runtime_heartbeat.py" >> "$LOG_FILE" 2>&1 &
echo "$!" > "$PID_FILE"
BOOT
chmod 700 "$BOOT_SCRIPT"

echo
echo "Installed Android runtime check-in client."
echo "Config saved with owner-only permissions: $CONFIG_FILE"
echo "Boot launcher installed: $BOOT_SCRIPT"
echo "To start now, run:"
echo "  bash '$BOOT_SCRIPT'"
echo "To view logs:"
echo "  tail -f '$APP_DIR/runtime.log'"
echo "To stop it:"
echo "  kill \"\$(cat '$APP_DIR/runtime.pid')\""
echo
echo "For automatic start after reboot, install and open the Termux:Boot app once."
echo "Android battery management may still stop background activity."
