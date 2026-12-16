# MonkeyBot Heartbeat Agents and Zero-Touch Emulator Setup

## Host heartbeat agent

`scripts/instance_heartbeat.py` is the cross-platform host telemetry agent. It discovers a stable opaque machine identity, asks the local MonkeyBot API for a host credential, stores that credential in an OS-backed store, and reports a bounded telemetry snapshot.

The snapshot includes CPU/RAM usage, QEMU / LDPlayer / BlueStacks process counts, local ADB port status, platform/architecture, hostname and host uptime. The API persists the current telemetry with the compute-host heartbeat.

Credential storage preference:

1. Native platform keyring (Windows Credential Locker, macOS Keychain, or Linux Secret Service / KWallet).
2. Windows DPAPI-encrypted per-user file if the keyring backend is unavailable.
3. Linux machine/user-bound AES-GCM encrypted file if Secret Service is absent or unavailable.

The Linux encrypted fallback is encrypted at rest and restricted to the current user, but it is not hardware-backed. If the Linux machine identity is unavailable or the encrypted file cannot be decrypted, the agent fails closed. No heartbeat token is written to an environment file.

Install the current-user background service from MonkeyBot Desktop's **Host Heartbeat Service** action, or by calling the local API:

- `POST /api/heartbeat/agent/install-service`

The service uses Windows Task Scheduler, Linux `systemd --user`, or macOS `launchd`. It starts at the user's next login and the installer also starts it immediately.

## Android runtime health

`scripts/android_runtime_heartbeat.py` probes an Android guest over ADB when run on the desktop host. It can also run its probes in Termux when the Android environment itself has a compatible Python runtime.

The agent checks:

- `getprop sys.boot_completed`
- `com.global.antgame` installation and package versionName/versionCode
- process liveness and resumed foreground activity
- battery summary
- Termux presence and `dumpsys deviceidle whitelist` status
- optional watchdog relaunch, using `monkey -p com.global.antgame 1`, only when the game process has exited

The supported zero-touch deployment path is host-managed ADB monitoring:

- `POST /api/monkey-emulator/deploy-android-agent`

The endpoint prefers a running Monkey Emulator guest and can select a discovered local emulator or an explicit loopback/private-network ADB target. Public ADB endpoints are rejected. It creates/reuses a MonkeyBot instance record, issues a short-lived bootstrap credential on loopback, performs an initial check-in, and registers a per-user heartbeat service.

**Important:** The standard Android-x86, LDPlayer and BlueStacks guest images do not necessarily include Python or a secure credential store. The production deployment therefore runs the persistent agent on the desktop host and reads guest state over ADB. It does not pretend to push or execute Python inside a stock Android guest. A Termux-resident run is optional and requires Termux/Termux API permissions.

## One-click emulator setup

The **1-Click Auto-Setup & Launch Monkey Emulator** action drives the staged bootstrap:

1. Detect or install QEMU and qemu-img (Windows winget / Debian-family Linux apt).
2. Resolve the official Android-x86 9.0-r2 installer, verify its pinned release digest, and create a new isolated QCOW2 installation target.
3. Finalize the Android guest disk, discover connected local ADB sources, extract the installed Ant Legion split APKs/OBBs, and install the package into MonkeyEmu-01.
4. Start the guest, verify Android boot and Ant Legion foreground readiness, connect ADB, and deploy the host-side Android watchdog when the host's secure credential backend is available.

The Android-x86 artifact is an installer ISO, not a preinstalled QCOW2. **On first use, complete the Android installation in the QEMU window using the newly created isolated virtual disk, close the installer, then press the same Auto-Setup button again.** The flow never selects a physical host disk. Manual URL, checksum and file-import controls live under **Advanced / Custom Image Options**.

The Ant Legion source must be installed on a connected local ADB target before the final extraction stage can run. Connected LDPlayer, BlueStacks, Waydroid and generic ADB devices are discovered through the local ADB/emulator inventory. If no source is connected, setup reports `android_base_ready` rather than inventing or downloading an APK from an unverified third-party source.

Game auto-update remains enabled by default. Before a verified newer game package is applied, the runtime creates a QCOW2 snapshot so the guest can be restored if the update fails.

## Security model

- Heartbeat bootstrap endpoints are exempted from the normal bearer middleware only for the two exact registration routes. Their handlers independently require a loopback peer and a trusted local AccountMaster/localhost origin.
- Host and Android heartbeat data endpoints still require the generated per-agent Bearer token; only a SHA-256 token hash is stored server-side.
- ADB deployment only accepts loopback, private/link-local network addresses, or local emulator serials.
- Telemetry is schema-bounded before persistence.
- Browser Local Network Access / Private Network Access permissions remain under the user's browser controls. AccountMaster can request the local guest session automatically, but it cannot silently override a browser permission prompt.
