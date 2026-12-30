# MonkeyBot

**One game deep: a local Ant Legion control deck that runs on your own PC.**
MonkeyBot is one of the four universes in the Ant Legion Multiverse, alongside AccountMaster,
Ant META, and MultiPlayer. It drives your local emulator over ADB, reads the
screen before it taps, and blocks diamond-spend prompts instead of guessing.

## Start here: Simple Mode

New installs open in **Simple Mode** — pick a nest, pick a preset, press Start:

1. Launch your emulator (LDPlayer is the supported automation path) and use
   **Scan Host**.
2. Run **Scan Characters** to discover the characters on the nest.
3. Pick a preset — **Daily Farm** is the safe starting point. A preset turns
   on the recommended routines for you.
4. Press **Start** and watch the live mirror. Pause or stop any time.

The onboarding checklist in Simple Mode walks through exactly those steps.
Advanced Mode (toggle, top right) exposes the full fleet deck, routine
matrix, and script rules when you want them. Existing configured installs
keep the Advanced deck they already know.

**Shield protection is never gated.** Auto-shield runs for every user at
every level — it is not a paid or licensed feature, ever.

## Proof, not promises

MonkeyBot measures itself instead of claiming perfection:

- **Routine results & first-run health** (panel under Simple Mode) shows
  per-routine success rate, top failure codes, popups survived, and median /
  p95 durations from real runs on your PC, plus a first-run health check for
  the database, ADB, emulator, OCR, and memory headroom — each warning comes
  with the exact next step. Routines with no runs yet honestly say
  "Needs first runs".
- A routine that finds its work already done (for example, dailies already
  claimed) reports a verified no-op success, not a failure.
- Dev Verified badges are measured: a routine must earn them from telemetry
  thresholds, and provisional badges can be revoked by the data.

## When something breaks: diagnostics

MonkeyBot writes **rotating structured log files** (`logs/monkeybot.log`,
one JSON record per line, 5 MiB × 5 backups by default) covering startup,
routine execution events, and errors — useful even when the app will not
open. Secrets are scrubbed *before* anything is written to disk. Tune or
disable with `MONKEY_BOT_LOG_DIR`, `MONKEY_BOT_LOG_MAX_BYTES`,
`MONKEY_BOT_LOG_BACKUPS`, `MONKEY_BOT_LOG_LEVEL`, or
`MONKEY_BOT_LOG_FILES=0`.

For help, still prefer **Download diagnostics** in the Routine results
panel (or `GET /api/diagnostics/export`): one JSON bundle with recent
execution events, failure artifacts, per-routine telemetry, first-run
health, and log-file status/recent records. Tokens, keys, passwords,
license keys, and home-directory usernames are scrubbed, and screenshot
images are never included — the file is safe to share.

## Honest status

- Local-first: the desktop app serves on `127.0.0.1:8000` only; data APIs
  require authentication and only `/api/health` is public.
- Routine automation and rotation are LDPlayer-focused; other emulator
  providers are supported for discovery, launch, and game auto-start, and
  are not silently passed into the LDPlayer automation pipeline.
- Ambiguous controls, premium prompts, unverified tiles, and
  human-confirmation routines are blocked rather than guessed. Not every
  catalog routine runs fully autonomously yet — the telemetry panel shows
  which ones are actually proving themselves on your machine.
- Host and Android runtime heartbeat agents are enrolled only after
  verified Android and Ant Legion readiness; credentials stay in the host
  OS credential vault. See
  [MultiPlayer heartbeat operations](docs/MULTIPLAYER_HEARTBEAT_OPERATIONS.md).
- Still out of scope: provisioning remote Android VMs, per-instance VPN
  configuration, and cloud-hosted scheduling/notification workers.

## Install

Windows one-click install, the installer `.exe`, auto-update and uninstall
are documented in [docs/INSTALL.md](docs/INSTALL.md). MonkeyBot requires
**Python 3.11 or newer**.

## Operator & developer reference

Desktop launch details, the direct ADB runtime, rotation capacity, running
from source, the API surface, heartbeat services, security status and
update mechanics live in
[docs/OPERATOR_REFERENCE.md](docs/OPERATOR_REFERENCE.md).

## Documentation

- [MonkeyBot documentation hub](docs/index.html)
- [Install & update](docs/INSTALL.md)
- [Operator & developer reference](docs/OPERATOR_REFERENCE.md)
- [Cross-repository upgrade status](docs/UNIVERSE_UPGRADE_STATUS.md)
- [AccountMaster documentation hub](https://github.com/AntonioRose-design/Ant-Legion-Multiverse/blob/main/docs/index.html)

Status labels describe code and tests that exist today. Per-nest VPN, public
mobile relay and subscription entitlement services remain unconnected until
their infrastructure and security gates are implemented.

## License

GNU General Public License v3.0 (GPL-3.0).
