# First Android device check-in (Termux)

This is the quickest supported way to verify that a physical Android phone can
reach a running Monkey Bot API. It is a device-side presence check only: it
does not create an Android emulator, host virtual guests, automate Ant Legion,
or prove multi-instance capacity.

## Requirements

- A physical Android device with Termux installed from a trusted distribution.
- Python available inside Termux (`pkg install python`).
- A publicly reachable Monkey Bot API deployment with HTTPS enabled.
- An administrator API bearer token for creating the instance and issuing its
  one-time heartbeat credential.

## 1. Create an instance record

Use the authenticated API to create a planned instance. Keep the admin token
private and do not paste it into shared logs or screenshots.

```bash
curl --fail --silent --show-error \\
  -H "Authorization: Bearer $MONKEY_BOT_API_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{"name":"android-phone-01","provider":"termux","region":"user-device"}' \\
  "$MONKEY_BOT_URL/api/instances"
```

Copy the returned instance `id`. Issue its dedicated heartbeat credential:

```bash
curl --fail --silent --show-error -X POST \\
  -H "Authorization: Bearer $MONKEY_BOT_API_TOKEN" \\
  "$MONKEY_BOT_URL/api/instances/INSTANCE_ID/heartbeat-token"
```

Copy the returned `heartbeat_token` directly into the Termux installer when
prompted. It is shown only at issuance; store it as a secret. If it is lost,
issue a replacement and reinstall/update the device configuration.

## 2. Install the check-in client

On the Android device, install Termux and its Python package. Then clone the
repository or download the matching release and run the installer from the
repository checkout:

```bash
pkg update
pkg install python git
 git clone https://github.com/monkey1923/monkey-bot.git
cd monkey-bot
bash scripts/install_termux_runtime.sh
```

Enter the HTTPS API URL, instance ID, one-time instance token, and desired
interval (15–3600 seconds; default 60). The installer stores the token in a
user-only configuration file and creates a Termux:Boot launcher. It does not
print the token in its normal output.

## 3. Verify one check-in before enabling background startup

Start the installed launcher once and inspect its log:

```bash
bash "$HOME/.termux/boot/20-monkey-bot-runtime"
tail -n 30 "$HOME/.local/share/monkey-bot/runtime.log"
```

The client can also be run directly in one-shot mode after sourcing its
configuration:

```bash
source "$HOME/.config/monkey-bot/runtime.env"
python "$HOME/.local/share/monkey-bot/android_runtime_heartbeat.py" --once
```

A successful response means the API accepted a runtime heartbeat for that
instance. In the dashboard/API health response, this is reported separately
from the host-agent heartbeat. It is not evidence that an emulator or game is
running.

## 4. Optional start after reboot

Install the Termux:Boot companion app from the same trusted Termux source,
open it once, and reboot the device. Android battery optimization and vendor
background limits may still delay or stop the process. Check the runtime log
and Android battery settings if check-ins stop.

## Security and limitations

- Use HTTPS for remote API endpoints; plain HTTP is accepted only for local
  loopback development.
- The device receives a dedicated per-instance token, not the administrator
  API token.
- The token is stored with owner-only file permissions in Termux's private
  app storage. Anyone with access to the unlocked Termux user can still read
  it; protect the device accordingly.
- Revoke/rotate the instance token if the phone is lost or the token may have
  been exposed.
- The check-in client reports only that a Python process is running inside an
  Android environment. It is not a native Android service or APK and Android
  may stop it in the background.
- This is a physical-device check-in prototype. It is separate from the Linux
  x86_64/KVM emulator-host runtime and does not validate emulator boot,
  coordinator scheduling, VPN isolation, or 160-active instance capacity.
