# Standard Remote Infrastructure — Deployment and Safety

This document covers the standard networking, remote fleet and runtime-recovery foundations under review. Source code on a feature branch is not a deployed service. Production use requires the explicit host and relay configuration below.

## Per-nest WireGuard

The `app.universe_vpn` router supports validated WireGuard configuration generation, import and export at the per-nest API. Imported configuration accepts standard interface and peer keys but rejects shell hooks, arbitrary routing directives and unsupported sections. Private profiles are stored with mode 0600.

Live namespace setup is Linux-only. Install `wireguard-tools`, `iproute2`, `iptables`, and `ip6tables`; run the host service with root/CAP_NET_ADMIN; and enable IPv4 forwarding through normal host administration before attempting a connection. The module deliberately does not elevate privileges or change global sysctls itself.

Provision an operator-owned peer with a private tunnel address and tunnel DNS. Use a full-tunnel AllowedIPs route (0.0.0.0/0 and/or ::/0). The namespace routes ordinary guest traffic through wg0, writes the tunnel DNS to `/etc/netns/<namespace>/resolv.conf`, and keeps IPv4/IPv6 INPUT and OUTPUT default-drop policies. Only the WireGuard peer UDP handshake and explicit host-side ADB/QMP control ports on the private veth are permitted outside wg0.

Typical API sequence:

1. POST `/api/nests/{nest_id}/vpn/config/generate` with addresses, DNS, peer_public_key and endpoint, or POST `/api/nests/{nest_id}/vpn/config` with a complete validated .conf.
2. POST `/api/nests/{nest_id}/vpn/connect`.
3. Wait for a fresh WireGuard handshake using GET `/api/nests/{nest_id}/vpn/status`.
4. POST `/api/nests/{nest_id}/vpn/bind` with the stopped, managed Monkey Emulator instance_id. The host and namespace control ports are then narrowly allowed over the veth.
5. Start the managed guest. QEMU is launched with `ip netns exec`; its default traffic uses wg0, while ADB and QMP bind to the private namespace address.
6. Stop the guest, POST `/api/nests/{nest_id}/vpn/unbind`, then POST `/api/nests/{nest_id}/vpn/disconnect`.

Disconnect is refused while an emulator remains bound. The optional reconnect monitor is enabled with `MONKEY_BOT_VPN_AUTO_RECONNECT=1`; on handshake failure the namespace kill-switch remains default DROP.

## Remote Fleet relay

The relay code is mounted under `/api/remote/session`, `/ws/remote/host` and `/ws/remote/operator/{host_id}`. It uses an operator token plus a six-to-twelve digit PIN, PBKDF2-HMAC-SHA256 PIN verification, a signed 15-minute session, login rate limiting and a per-session command rate limit. The PWA holds its signed session in memory only.

Provision these secrets in a dedicated relay deployment, not in AccountMaster browser variables:

- `MONKEY_BOT_REMOTE_OPERATOR_TOKEN`: a cryptographically random token of at least 32 characters.
- `MONKEY_BOT_REMOTE_PIN_SALT`: base64 of at least 16 random bytes.
- `MONKEY_BOT_REMOTE_PIN_HASH`: the result of `make_pin_hash(pin, salt)` from `app.remote_gateway`; store only the derived value, never the plaintext PIN.
- `MONKEY_BOT_REMOTE_SESSION_SECRET`: an independent random signing secret of at least 32 characters.
- `MONKEY_BOT_REMOTE_HOST_TOKENS`: JSON mapping each enrolled host ID to its own random token of at least 32 characters.

On the host, set `MONKEY_BOT_REMOTE_AGENT_ENABLED=1`, `MONKEY_BOT_REMOTE_GATEWAY_URL=wss://<relay-host>`, `MONKEY_BOT_REMOTE_HOST_ID`, and `MONKEY_BOT_REMOTE_HOST_TOKEN`. The host initiates outbound WSS and reconnects with bounded backoff; no router port forwarding is required.

Build AccountMaster with `VITE_REMOTE_GATEWAY_URL=https://<relay-host>`. Do not place operator or host secrets in Vite variables. Keep CORS origins exact or use the narrow approved Pages preview pattern.

The current relay hub stores active sockets in memory and therefore requires one sticky relay process per host group. Add a shared broker and distributed session state before running multiple workers or scaling horizontally. No relay cloud service, DNS name, certificate or production host enrollment is included in the source branch.

Allowed commands are `start_all`, `stop_all` and `restart_frozen_nests`. The host validates them again. Stop All pauses automation/revokes task leases and gracefully stops managed Monkey Emulator guests; external emulator processes are not killed. Restart Frozen Nests restarts only managed guests matched to a verified Vision freeze; external slots receive their normal targeted recovery path.

Live thumbnails are compressed JPEG/WebP frames captured from the managed guest QMP framebuffer when available, capped at 96 KiB per image and 24 images per snapshot. Stored screen frames are a fallback for guests not yet started with QMP.

## Tiered recovery

`app.self_healing_repair` exposes deterministic Tier-1 playbooks: authenticated ADB reconnect, an injected Vision-anchor rescanner, safe removal of a QEMU lock only when the PID is positively absent, and JSON restore from a bounded valid backup while preserving the corrupt file.

Tier-2 accepts a candidate Python file under a configured managed root, parses/compiles its AST, copies the repository into a temporary tree, and executes the supplied test argv with shell execution disabled and a bounded timeout. Candidate changes are not applied unless the operator explicitly passes approval. If atomic replacement or importlib reload fails, the original source is restored from a timestamped backup. Tier-3 rollback also requires explicit approval and a recorded repair backup.

This temporary-copy test runner is not a hardened OS sandbox: it does not provide filesystem namespaces, syscall filtering or network isolation. Do not configure untrusted test commands. The implementation intentionally does not mutate running source code automatically.

## Ghost Framebuffer and fleet governor

Managed guests are launched with QMP bound to loopback, or to the private link-local veth when attached to a WireGuard namespace. Only the approved QMP methods and HMP subcommands (screendump, info snapshots, named savevm/loadvm) are allowed. Frame captures are written beneath the managed runtime captures directory and compressed before relay.

Stopped-source clones use QCOW2 backing-file overlays. Internal `savevm`/`loadvm` checkpoints are stored inside the managed QCOW2. Restoring a checkpoint clears boot/runtime verification flags; rerun Android/ADB and game foreground verification.

The CPU/RAM governor uses high/low hysteresis and pauses/resumes only through QMP stop/cont. It never kills the QEMU process or changes disk state. Automatic watch mode requires `MONKEY_EMULATOR_AUTO_GOVERNOR=1`; without host telemetry or QMP, the governor safely makes no change. These mechanisms do not make physical fleet capacity unlimited.

## Explicit non-goals

No device identity spoofing, deceptive GPS, proxy rotation, human-like input jitter, anti-abuse evasion, arbitrary remote shell, public QMP, or automatic unreviewed code patching is included.
