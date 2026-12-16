#!/data/data/com.termux/files/usr/bin/bash
# Legacy compatibility wrapper. Credentials are no longer written to runtime.env.
# Production Android guest health is deployed from MonkeyBot Desktop over ADB.
set -euo pipefail
if [[ -z "${ANDROID_ROOT:-}" && -z "${ANDROID_DATA:-}" ]] && ! command -v getprop >/dev/null 2>&1; then
  echo "This compatibility wrapper must run inside Android/Termux." >&2
  exit 2
fi
echo "The legacy Termux installer no longer stores bearer tokens in plaintext files."
echo "Use MonkeyBot Desktop → Monkey Emulator → Deploy Android Runtime Agent."
echo "The desktop agent probes Android over ADB and keeps credentials in the host OS keyring."
echo "No runtime.env file has been created or changed."
