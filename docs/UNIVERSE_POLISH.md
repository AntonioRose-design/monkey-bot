# Universe Polish

Screenshot-review fixes (2026-12-20): calm front doors, one version voice.

## Version single source

`app/version.py` is the only place version labels live:
`APP_VERSION`, `VISION_VERSION`, `VISION_LABEL`, `APP_LABEL`.
FastAPI metadata, `/api/health`, and `/api/desktop/build` read it; both
UIs fetch `/api/desktop/build` and render the label. The commit hash is
tooltip detail on the version tag, never the headline. Bump versions in
`app/version.py` only.

## MultiPlayer calm

- Instance IDs/endpoints move to tooltips; rows show name + provider.
- `READ-ONLY HOST` / `BOT IDLE` repetition replaced by compact chips
  (group, status, Bot on/off) and a "View only" chip whose tooltip
  explains external emulators are never started/stopped here.
- KPI "ANT LEGION ACTIVE 0" becomes "NESTS IN GAME" with a readiness
  sub-line (guests running, known nests, next step when zero).

## Remote Relay checklist

Both surfaces show a 4-step checklist with progress
(address → identity → operator sign-in → connected) and state plainly
that MonkeyBot works fully without remote access. Settings live behind
a disclosure in the desktop panel; no more wall of "Incomplete".

## Plain language

Visible "QCOW2 Disk" → "Android Disk Image"; tool file paths sit behind
"Technical details"; relay copy drops WSS/handshake jargon.

## BeardAI scrub

BeardAI was renamed Ant META and is not public-facing. The only
in-repo reference was the quiz bank `source_schema`, now
`ant-meta-knowledge-arena-v1`. Founder name "Beard" (co-founder
branding, character names) is Antonio's identity and stays.

## Merge note

Touches `app/static/index.html` (version pill, relay panel, emulator
drawer labels) — rebase against PR #155 (Simple Mode) if it lands
first; regions are disjoint from the Simple Mode panel but share the
file. No overlap with PR #156 (`companion.js`).
