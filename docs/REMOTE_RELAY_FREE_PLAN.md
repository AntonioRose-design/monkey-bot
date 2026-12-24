# Remote Relay — free provisioning plan (no spend)

Status: relay code is real (`app/remote_gateway.py`, token + PIN, allowlist
`start_all` / `stop_all` / `restart_frozen_nests` only, thumbnails), but **no
hosted relay is provisioned**. It does nothing until MonkeyBot runs somewhere
reachable over HTTPS/WSS. Everything below is free; nothing here requires a
paid plan, and no secret ever goes in code or git.

## ⚠️ Before any hosted exposure: DISCORD_OWNER_USER_ID

Set `DISCORD_OWNER_USER_ID` (and/or `DISCORD_ALLOWED_USER_IDS`) in the hosted
instance's environment **before** it is reachable. Sign-in is fail-closed
except for the very first Discord account, which claims the install as owner
(`data/discord_owner.json`). Exposing a hosted instance without the owner ID
lets whoever signs in first race that claim. Never set `DISCORD_OPEN_BETA=1`
on a relay you care about.

## Option A (recommended): Cloudflare Tunnel, free

The relay app runs on Antonio's own PC (or a spare machine); Cloudflare
Tunnel publishes it over HTTPS/WSS with no port forwarding and no public IP.

1. Install `cloudflared` on the PC that will host the relay
   (developers.cloudflare.com → Tunnel → downloads; free Cloudflare account).
2. Quick test (ephemeral URL, no account config):
   `cloudflared tunnel --url http://127.0.0.1:<monkeybot-port>`
   gives a `https://*.trycloudflare.com` address. Good for proving the
   pipeline; the URL changes every restart, so do not enroll long-term hosts
   against it.
3. Stable free setup: in the Cloudflare dashboard create a named tunnel,
   add a public hostname on a domain already on the free Cloudflare plan,
   point it at `http://127.0.0.1:<monkeybot-port>`, install the connector
   service with the token the dashboard shows (token stays on that PC only).
4. In MonkeyBot Desktop → Remote Relay → **Generate my setup**. Paste the
   shown-once environment block into the relay instance's environment
   (not into git, not into AccountMaster `VITE_*` variables), restart it.
5. Paste the tunnel HTTPS address in the panel, press **Connect** (passcode
   pre-filled for first enrollment). Checklist should reach "Connected now".
6. Build AccountMaster with `VITE_REMOTE_GATEWAY_URL=https://<tunnel-host>`
   (URL only — never operator/host secrets in Vite variables).

Caveat: the relay hub keeps sockets in memory — one relay process per host
group, no horizontal scaling. A tunnel to a home PC also means the relay is
down when that PC sleeps; that is the free tradeoff, stated plainly.

## Option B: Tailscale (private, free personal plan)

Best when only Antonio's own devices need access — no public exposure at all.

1. Install Tailscale on the relay PC and on the phone/laptop (free personal
   plan), sign in to the same tailnet.
2. Run MonkeyBot on the relay PC; reach it at its tailnet name/IP.
3. For HTTPS/WSS (required for non-loopback relay addresses), use
   `tailscale serve` to publish the local port with a tailnet-only HTTPS
   certificate, then use that `https://<machine>.<tailnet>.ts.net` address
   as the relay address in the Generate-setup / Connect flow above.
4. Keep `DISCORD_OWNER_USER_ID` set anyway; tailnet membership is not
   MonkeyBot authorization.

## Option C: spare machine / always-on mini PC

Same as A without the tunnel if the machine already has HTTPS (reverse proxy
+ free Let's Encrypt cert). No router port-forwarding of ADB/QMP ever; the
host agent dials out over WSS and reconnects with bounded backoff.

## Incident-evidence channel (P6 design)

Goal: when a routine fails on a host, the operator gets proof, not a claim.

- Payload: `GET /api/ui-brain/failure-labels/export` already returns a
  secret-scrubbed zip (manifest + labeled screenshots + `incident.json`;
  token/secret/password/PIN/authorization keys are stripped recursively).
- Transport: reuse the existing operator WSS channel
  (`/ws/remote/operator/{host_id}`) with one new allowlisted message type,
  `incident_evidence`, carrying `{routine, failure_code, scene, bundle_sha256,
  bundle_bytes}` capped at 2 MiB, operator-session authenticated, rate
  limited to 1/minute/host. No new command authority: evidence flows
  host → operator only and can never trigger a tap or shell action.
- Retention: operator side stores bundles by sha256; identical failures
  dedupe. Verified labels from a bundle enter the golden regression set
  (`FailureDataset.golden_cases()`), closing the loop with P3.
- Not implemented yet: the WSS message type itself (needs the provisioned
  relay to prove against). The export payload it will carry exists and is
  tested now.

## YOLO note

HUD YOLO stays **shadow/eval only**. Ultralytics YOLO26 code and weights are
AGPL-3.0; MonkeyBot's commercial licensing is undecided, so no model ships in
a closed/paid product and the model gets no tap authority. Recall was below
the 0.80 live gate in the audit. Revisit only after (1) a labeled failure
dataset exists (P3, this change) and (2) Antonio makes the licensing call:
AGPL-compliant distribution, Ultralytics enterprise license, or a
permissively-licensed architecture. See `docs/HUD_YOLO.md`.
