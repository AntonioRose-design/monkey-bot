# Ant Legion Multiverse — Upgrade Status & Delivery Boundaries

This page is the implementation ledger for the cross-repository enterprise
upgrade. A feature is marked **available** only when code and automated tests
support that statement. A roadmap item is not a production capability.

## Delivery status

| Pillar | Current verified foundation | Remaining work / boundary |
| --- | --- | --- |
| Stored emulator profiles | Monkey Emulator keeps profiles in a local SQLite catalog; the existing suite exercises 501 saved entries. | Account/instance storage is still subject to database, disk and operator capacity. |
| Active fleet scaling | MonkeyBot accepts uncapped requested queue counts and selected IDs, validates selections in batches of 500, and admits active slots using fresh CPU/RAM capacity estimates. | Direct rotation remains Windows Desktop + LDPlayer only. Queue payload, process memory, database, CPU, RAM and I/O are finite; there is no promise of unlimited simultaneous guests. |
| Subscription tiers | No production entitlement issuer, payment processor, signed public-key license distribution or billing UI is currently connected. | Add a server-issued entitlement contract, secure issuer/webhook, revocation and renewal tests before selling tiers. |
| Per-nest VPN | Review branch adds validated WireGuard .conf generate/import/export, Linux per-nest namespaces, wg0 default routing, tunnel DNS, IPv4/IPv6 default-drop policies, reconnect monitoring and stopped-guest QEMU binding over a private veth. | Not merged or enabled on production hosts. Live binding requires Linux root/CAP_NET_ADMIN, iproute2, WireGuard tools, iptables/ip6tables, an operator-provisioned peer and host IPv4 forwarding. The namespace backend is not a Windows WFP implementation. |
| Remote access | Review branches add a token + PIN authenticated relay API, 15-minute signed operator sessions, rate-limited allowlisted commands, outbound WSS host agent, bounded fleet snapshots and JPEG/WebP thumbnails; AccountMaster adds the responsive Remote Fleet PWA. | No public relay domain/cloud deployment, enrolled production host token, operator secret or PIN is provisioned. The relay hub is single-process/sticky-session and needs a shared broker before horizontal scaling. Keep the local host API private. |
| Recovery | Review branch adds explicit Tier-1 ADB reconnect, Vision-anchor rescan callback, stale QEMU lock cleanup and validated JSON-backup restore, with audit records. | Tier-1 playbooks require host-specific integration tests and must be configured for each recovery source; no unbounded automatic restart loop is enabled. |
| Self-repair | Review branch adds @auto_heal with one retry after a successful named Tier-1 playbook; Tier-2 candidates are AST-parsed and unit-tested in a disposable repository copy, require explicit approval to apply, and restore a backup if module reload fails. | No unattended live-source mutation is enabled. Temporary-copy tests are process isolation, not a hardened OS sandbox; a dedicated OS sandbox and separate integration tests are required before broader autonomous repair. |
| Swarm coordination | Existing fleet and routine systems coordinate local work. | A shared world map, collision-free resource dispatch and synchronized multi-host coordinator are not complete. |
| Unattended Android-x86 first install | Emulator PR #20 now extracts the verified kernel/initrd and uses AUTO_INSTALL=0 with one managed writable QCOW2 and a read-only ISO. | Not merged; requires private CI completion and a real install + Android/ADB boot smoke test before release. |
| Headless / CoW runtime | Emulator review branch adds loopback/private-veth QMP, bounded headless framebuffer captures, internal QCOW2 savevm/loadvm checkpoints, linked backing-file clones and an opt-in CPU/RAM hysteresis governor using QMP stop/cont. | Not merged or production enabled. Governor requires host telemetry and explicit opt-in; no unlimited fleet or sub-5ms performance claim is made. |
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
- [AccountMaster / Ant Legion Multiverse](https://github.com/AntonioRose-design/Ant-Legion-Multiverse)
