# Monkey MultiPlayer Heartbeat Operations

MonkeyBot keeps host and Android runtime monitoring separate so a healthy PC does not imply that an Android guest or Ant Legion is healthy.

## Automatic enrollment

After Auto-Setup reaches a verified runtime (stage=ready and runtime_verified=true), the manager enrolls two independent OS services:

1. **Host Heartbeat** collects host telemetry and host-side process/ADB health.
2. **Android Runtime Heartbeat** monitors the verified guest through its authorized local ADB serial. It checks Android boot state, the com.global.antgame package and version, game process/foreground state, and watchdog signals.

The ADB monitor runs on the host. Android-x86, LDPlayer and BlueStacks do not need a Python runtime installed inside the guest. The heartbeat credential is not sent to guest shell history or stored on the guest filesystem.

## Credential handling

Both agents use the same per-instance token stored in the operating-system credential vault through Python Keyring. Supported vaults include Windows Credential Manager, macOS Keychain and Linux Secret Service. The code rejects plaintext/null keyring backends and fails closed if the OS vault cannot store and verify a credential. It does not write a token fallback to JSON, .env, SQLite, or the Android guest.

A headless Linux host must have an operational Secret Service/libsecret-compatible vault available to the service account before heartbeat enrollment can succeed. In that case the emulator itself can still be ready, but Auto-Setup returns a visible heartbeat enrollment/service warning instead of pretending the service is installed.

## Service lifecycle and verification

- Windows installs a Scheduled Task for the current user.
- Linux installs a systemd --user service.
- macOS installs a LaunchAgent.
- Host and Android services can be independently stopped/restarted and each sends a dedicated, authenticated heartbeat.
- Android monitoring begins only after ADB reports the guest as authorized, Android boot completed, and com.global.antgame installed.
- When provisioning has not reached verified-ready, neither agent is enrolled.

The installation response reports the service registration result and credential storage mode. Operators should verify a recent host heartbeat and a recent Android runtime heartbeat separately in the local diagnostics.

## Troubleshooting

- **Vault unavailable:** configure Windows Credential Manager, macOS Keychain, or a working Linux Secret Service vault for the logged-in service user. Do not enable plaintext keyring backends.
- **ADB unauthorized/offline:** authorize the local guest and rerun discovery/Auto-Setup.
- **Game not installed:** use the local trusted ADB extraction flow or configured trusted HTTPS update manifest; the monitor does not download APKs from third-party mirrors.
- **Service registered but no recent check-in:** inspect the OS task/service logs and confirm the local MonkeyBot API is running at http://127.0.0.1:8000.
