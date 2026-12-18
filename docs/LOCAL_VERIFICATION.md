# Local Verification — MonkeyBot Desktop

These checks run from a local checkout and do not claim that a remote relay or a real Android guest is available until those endpoints actually respond.

## Unit and packaging checks

On Windows PowerShell, from the repository root:

```powershell
py -3.12 -m pip install -r requirements-dev.txt
py -3.12 -m unittest discover -s tests -v
py -3.12 -m compileall -q app scripts tests
```

## Verify the first managed Android guest

Start the local API/desktop first, or let the script start the guest itself:

```powershell
py -3.12 scripts/verify_android_boot.py --instance-name MonkeyEmu-01 --start-if-stopped
```

The verifier checks Android boot completion, an online/authorized ADB serial, package `com.global.antgame`, and Ant Legion foreground readiness. To check installation without launching the game, add `--no-launch-game`.

## Verify a configured remote relay

Set the relay URL and supply the operator token/PIN without putting the literal values in shell history:

```powershell
$env:MONKEY_BOT_REMOTE_GATEWAY_URL = Read-Host "Remote relay HTTPS URL"
$token = Read-Host "Remote operator token" -AsSecureString
$pin = Read-Host "Remote operator PIN" -AsSecureString
$env:MONKEY_BOT_REMOTE_OPERATOR_TOKEN = [System.Net.NetworkCredential]::new("", $token).Password
$env:MONKEY_BOT_REMOTE_OPERATOR_PIN = [System.Net.NetworkCredential]::new("", $pin).Password
py -3.12 scripts/verify_relay.py
Remove-Item Env:MONKEY_BOT_REMOTE_OPERATOR_TOKEN, Env:MONKEY_BOT_REMOTE_OPERATOR_PIN
Remove-Variable token, pin
```

The relay verifier performs a login-session check and reports the number of enrolled host IDs. It never prints the access token and does not claim any host is online. A relay service must be separately deployed and configured; the source-code router is not a public relay deployment.

## One-click setup progress

Monkey MultiPlayer's Auto-Setup job now streams Android-x86 install stages into the progress panel. The unattended installer writes only to the managed `base-android-antlegion.qcow2`; the Android-x86 ISO is read-only and no host physical disks are passed through.
