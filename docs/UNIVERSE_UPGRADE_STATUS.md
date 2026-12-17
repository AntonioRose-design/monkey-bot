# Ant Legion Universe — Upgrade Status & Delivery Boundaries

This page is the implementation ledger for the cross-repository enterprise
upgrade. A feature is marked **available** only when code and automated tests
support that statement. A roadmap item is not a production capability.

## Delivery status

| Pillar | Current verified foundation | Remaining work / boundary |
| --- | --- | --- |
| Stored emulator profiles | Monkey Emulator keeps profiles in a local SQLite catalog; the existing suite exercises 501 saved entries. | Account/instance storage is still subject to database, disk and operator capacity. |
| Active fleet scaling | MonkeyBot accepts uncapped requested queue counts and selected IDs, validates selections in batches of 500, and admits active slots using fresh CPU/RAM capacity estimates. | Direct rotation remains Windows Desktop + LDPlayer only. Queue payload, process memory, database, CPU, RAM and I/O are finite; there is no promise of unlimited simultaneous guests. |
| Subscription tiers | No production entitlement issuer, payment processor, signed public-key license distribution or billing UI is currently connected. | Add a server-issued entitlement contract, secure issuer/webhook, revocation and renewal tests before selling tiers. |
| Per-nest VPN | MonkeyBot has a host-level direct/sticky-proxy network guard. | Per-instance WireGuard namespaces/WFP routing, DNS controls and a real gateway are not yet integrated. Do not treat host proxy verification as per-nest isolation. |
| Remote access | MonkeyBot's local API is bound to loopback by its desktop launch path and uses authenticated sessions. AccountMaster is an installable PWA. | No production remote relay, iOS/Android live-stream channel or 2FA-backed remote action gateway is included. Keep the host API private. |
| Recovery | Existing watchdogs, heartbeat agents and maintenance reconciliation monitor parts of the runtime. | A unified QEMU/ADB/network recovery coordinator and resumable job ledger need dedicated integration tests. |
| Self-repair | Authenticated deterministic ADB recovery is available: offline loopback guests can be reconnected and verified, while unauthorized/non-loopback targets fail closed; repair actions are audited. | Autonomous source-code mutation, AI AST hot-patching and automatic module reload are intentionally not enabled. Candidate code changes require review and sandbox validation. |
| Swarm coordination | Existing fleet and routine systems coordinate local work. | A shared world map, collision-free resource dispatch and synchronized multi-host coordinator are not complete. |
| Headless / CoW runtime | Monkey Emulator already supports headless display, QCOW2 backing overlays and snapshot/restore operations. | A supported guest touch-socket driver, portable live-RAM snapshots and measured sub-5ms input are not verified. |
| Identity / location | No identity spoofing claim is made. | IMEI/serial/MAC spoofing and deceptive location changes are not part of this upgrade. |
| Docs and install guides | Each repository carries platform-specific setup and operational documentation. | A published site requires its own Pages/Cloudflare deployment configuration and post-deploy verification. |

## Fleet admission model

MonkeyBot distinguishes **queued** instances from **active** instances. The API and scheduler no longer impose fixed 500-slot request or
5,000-entry selection ceilings. The selected queue is validated in SQLite
batches of 500, while active concurrency is recomputed from the host's
available memory and logical CPU count. Defaults reserve 2 GiB for the host,
budget 1.5 GiB per guest and one slot per two logical CPUs. Operators can tune
the estimates with:

- `MONKEY_BOT_ROTATION_RESERVED_MEMORY_MB`
- `MONKEY_BOT_ROTATION_SLOT_MEMORY_MB`
- `MONKEY_BOT_ROTATION_CPU_DIVISOR`

These are conservative admission estimates, not hardware guarantees. The
scheduler does not terminate already-running guests solely because a later
telemetry sample lowers the admission budget; it stops admitting new guests
until capacity becomes available. The API and UI report requested and resource-admitted concurrency separately.
Queue size remains constrained by available process memory, request size,
database storage and operator capacity; removing a fixed product ceiling does
not create unlimited physical resources.

## Security and release gates

- Keep host QEMU disks allowlisted; never expose host raw disks to an installer.
- Keep the desktop API on loopback unless a separately deployed authenticated
  relay has been reviewed and tested.
- VPN controls must fail closed on tunnel loss and must never silently fall
  back to the host's public route.
- Remote controls must be an allowlist of actions, not an arbitrary shell.
- License secrets belong only in the issuing service. Never ship a signing
  secret in AccountMaster JavaScript or MonkeyBot Desktop.
- AI-generated code patches must remain proposals until an operator approves
  them; no automatic execution of untrusted patches.
- Keep Supabase Auth and Row Level Security authoritative for AccountMaster.
- Every feature promotion requires unit tests, API integration tests and a
  real-host smoke test where physical host behavior is involved.

## Related projects

- [MonkeyBot](https://github.com/AntonioRose-design/monkey-bot)
- [Monkey Emulator](https://github.com/monkey1923/monkey-emulator)
- [AccountMaster / Ant Legion Universe](https://github.com/AntonioRose-design/AccountMaster)
