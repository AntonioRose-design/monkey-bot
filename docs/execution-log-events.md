# Live execution log events

Monkey Bot stores the newest 2,000 execution events in SQLite and mirrors the current process's newest events in a bounded in-memory ring buffer. The AccountMaster console polls the admin read endpoint every two seconds.

## Admin read and clear API

- `GET /api/logs?limit=100`
- `GET /api/logs?instance_id=<instance-id>&level=ERROR&limit=100`
- `DELETE /api/logs`

These routes require `Authorization: Bearer <MONKEY_BOT_API_TOKEN>`. The level filter accepts `INFO`, `SUCCESS`, `WARN`, or `ERROR`; limit is bounded to 1–500.

## Per-instance event ingestion

An Android/host agent reports a step using `POST /api/logs` with the instance's one-time heartbeat token. It does not use or need the administrator API token.

```http
POST /api/logs
Authorization: Bearer <INSTANCE_HEARTBEAT_TOKEN>
Content-Type: application/json
```

```json
{
  "instance_id": "registered-instance-id",
  "routine": "Popup Dismissal",
  "level": "SUCCESS",
  "message": "Daily reward popup dismissed."
}
```

Recommended event names include:

- `Popup Dismissal` — `SUCCESS` when an approved popup is dismissed; `WARN` when it cannot be handled.
- `Template Matching` — `INFO` for a match attempt; `WARN` for low confidence; `ERROR` when a required template is missing.
- `OCR Preflight` — `SUCCESS` when required text is verified; `WARN` for low confidence; `ERROR` for OCR failures.
- The active routine name — `INFO` for a step, `SUCCESS` for a completed step, and `ERROR` for an execution failure.

Messages are limited to 1,000 characters and bearer-token text is redacted before storage. Never include passwords, API keys, or account credentials in event messages.

## Current instrumentation boundary

The backend automatically records LDPlayer launch, ADB readiness, the five-second Android stabilization cooldown, Ant Legion package detection and launch, routine queue/claim/completion/failure, and Start Bot / Stop Bot events.

This repository does not currently include an Android game-input executor. Popup dismissal, template-matching, and OCR details are displayed when an installed authenticated agent posts them to `POST /api/logs`; the console does not fabricate these events or claim actions that were not reported.
