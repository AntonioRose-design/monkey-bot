# Automation agent contract

The FastAPI scheduler creates durable queue records only. It does not issue input events to LDPlayer or Android and this repository does not ship a game-control adapter.

1. Poll GET /api/tasks?status=queued using the admin bearer token.
2. Claim with POST /api/tasks/{task_id}/claim, providing agent_id and the assigned instance_id.
3. Gather Resources must report target_tile_id and target_tile_occupied=false. Missing occupancy proof is rejected; occupied tiles are blocked.
4. Showdown Sweep must provide preflight.quest_visible=true, preflight.sweep_available=true and OCR confidence at or above the saved threshold.
5. Complete or fail the task using the same agent_id. Extend a long-running task's five-minute lease through POST /api/tasks/{task_id}/heartbeat.

Host metrics are posted to POST /api/hosts/{host_id}/metrics using the host's dedicated token. Screen frames are posted to POST /api/instances/{instance_id}/screen using the instance's dedicated heartbeat token. Values and screen labels are host-agent-reported.

No anti-detection tap jitter, game UI OCR engine, automatic popup recovery or emulator reconnect controller is provided. Those capabilities require a separately reviewed and explicitly installed host agent.

## Final routine extensions

The routine catalog now includes Snail, Peanut, Pheromone and Dark Cavern with free-only / confirmation guardrails. In-Game Quiz is intentionally lookup-only: POST /api/quiz/lookup returns only exact normalized matches from app/quiz_answers.json where verified=true, and every result requires human confirmation. This build does not OCR a live game screen or tap an answer. The shipped bank is empty until a verified Knowledge Arena export is supplied.

## Network guard

On Windows local-host runs, Direct PC mode is enabled by default (override with MONKEY_BOT_DIRECT_PC_ALLOWED=0|1). The host checks its active outbound IP through a small HTTPS probe and shares that host-level result with local emulator slots. GET /api/network/status reports the mode, outbound IP, freshness and per-slot eligibility. If Direct PC mode is disabled and no sticky proxy is configured, slots still require their normal instance-agent network-health reports.

Set MONKEY_BOT_STICKY_PROXY_URL to configure a sticky proxy. A configured proxy always takes precedence over Direct PC mode; the host probes through that proxy and never falls back to direct egress. Optionally pin MONKEY_BOT_STICKY_PROXY_EXPECTED_IP. A proxy connection failure or expected-IP mismatch marks slots paused and revokes claimed/running task leases. Proxy URL credentials are never returned by the API.

The network state must be fresh (90-second maximum age, timestamped by the server). Missing, stale or disconnected reports fail closed. A reported disconnect blocks already-claimed queue rows and task lease heartbeats are refused when the report is stale or unhealthy; no task is queued for an unverified slot.

## Critical alerts

Set DISCORD_WEBHOOK_URL only in the local host environment. Host agents may POST /api/hosts/{host_id}/alerts with their dedicated host token for shield_auto_bubble_failed or emulator_slot_crash. The admin-only POST /api/alerts/test sends a test embed. Missing webhook configuration is a non-fatal delivery result and no browser token or webhook URL is returned.

## Per-nest execution policy profile

GET and PUT /api/nests/{nest_id}/routines also read/write an additive `execution_rules` object. It persists a daily sleep window, periodic rest-break preferences, the always-wake-for-shield override, bounded action pacing, popup/reconnect preferences, and two enforced safety locks (diamond prompts blocked; strict occupied-tile guard enabled). Invalid times, out-of-range durations, reversed pacing ranges, unknown keys, or attempts to disable either safety lock are rejected.

These values are profile preferences only in this release. The current queue worker / host agent does not consume sleep windows, rest breaks, popup dismissal, or reconnect preferences. Action pacing is a future host-agent pacing contract, not a human-mimicry or anti-detection feature. No randomized tap offsets or anti-detection input variation are part of this API. An agent implementation must be separately reviewed before these settings control execution.


## LDPlayer launch and bot sessions

POST /api/instances/{instance_id}/launch starts a discovered LDPlayer instance when needed, waits until ADB reports Android boot completion, waits a five-second stabilization cooldown, detects the installed Ant Legion package (preferring com.global.antgame), and requests its launcher activity. The API returns while the host-side launch sequence continues; inspect app_state and last_app_error in GET /api/instances.

POST /api/instances/{instance_id}/start-bot arms queue scheduling for that emulator and immediately enqueues currently due enabled routines assigned to it. POST /api/instances/{instance_id}/stop-bot disarms scheduling and cancels queued or leased tasks for the slot. Stop Bot does not close Ant Legion. Queue rows are not game actions: this repository still does not include a game-input adapter, so a separately installed and reviewed host agent is required to claim and execute routine tasks inside Android. The API reports this explicitly.
