# Universe Companion (animated pet)

The floating desktop pet in `app/static/companion.js`. Zero-dependency,
loaded by `index.html` and `multiplayer.html`.

**Default OFF (2026-12-21).** The pet floated over the Visual Routine
Recorder and confidence panel in the bottom-right corner and clipped
against the right edge, so it no longer renders by default — including
on existing installs (legacy saved settings have no `enabled` field and
migrate to off; only an explicit opt-in writes `enabled: true`). When
off, the pet element is not in the DOM at all: no pet, hover controls,
speech bubble, or status polling.

- **Turn it on:** **Companion Pet: Off** button in the top bar (deck or
  MultiPlayer) or in Quick actions (Ctrl K). It becomes
  **Companion Pet: On**; click again to remove the pet completely.
- **Turn it off from the pet:** hover → **Turn off**, the × on the pet,
  Customize → **Companion pet: Off — remove pet**, or `T` while the pet
  is focused. Turning it off in one window turns it off in the other.
- **Remove it permanently:** leave it off (the choice persists in
  `localStorage`), or delete the two `<script src="/static/companion.js">`
  tags (`index.html`, `multiplayer.html`) and the
  `data-companion-toggle` buttons.
- Opting in means accepting the overlap: a 128×160px (medium) fixed
  overlay in the bottom-right corner will sit over whatever panel is
  underneath. Drag it somewhere emptier, or pick the small scale. Characters are hand-built vector SVG — gradients,
rim light in the accent color, detailed faces (iris/pupil/highlight eyes,
brows, cheeks, state-shaped mouths) — in the gold/obsidian brand family.
No pixel/block rendering.

## Skins

| Skin | Character |
|---|---|
| Cyber-Primate | Hero monkey, gold visor, antenna orb, chest emblem, tail |
| Royal Ant | Crowned emerald ant, antennae orbs, cape collar, segmented abdomen |
| Ghost Emulator Bot | Sleek ghost-rocket, cyan rim light, heartbeat core |
| Cloud Terminal Buddy | Fluffy cloud, terminal face screen (`>_`), tie |
| Shellback Tortoise | Patterned shell dome, gold bandana |

Customize (hover pet → Customize): skin picker with live preview
thumbnails, accent color, scale (small 80px / medium 128px / large
168px), speech bubbles on/muted, and expression preview buttons.
Choices persist in `localStorage` (`universe-companion-v1`, same key as
before — existing settings carry over).

## Placement & interaction (polish v2)

- **Home corner:** bottom-right with a 36px margin from the *visible*
  viewport (`clientWidth`/`clientHeight`, which exclude the classic
  scrollbar that `innerWidth`/`100vw` include — using those placed the
  pet's halo under the desktop webview scrollbar, the right-edge
  clipping). It is **not** clear of the deck panels; that overlap is
  why the pet is opt-in. `z-index: 60` keeps it below toasts, What's
  New, and every modal/dialog. A pet that has never been moved
  stays anchored there across window resizes. Migration: v1 auto-saved
  its top-left default (22,25) on any settings change, so a saved spot
  equal to that default is treated as "never moved" and adopts the home
  corner; any other saved spot could only come from dragging and is
  kept (clamped into the current viewport).
- **Drag** (mouse or touch) to reposition: a 6px threshold keeps plain
  clicks from nudging it, the pet lifts while dragging, clamps inside
  the viewport, snaps to edges on release, and the spot persists.
  **Reset spot** (hover pill), `R` while focused, or
  `MonkeyBotCompanion.resetPosition()` returns it home.
- **Click** to say hi: happy bounce, floating hearts, and a speech
  line. Rapid pokes escalate (hello → happy → excited → dizzy);
  poking a sleeping pet wakes it. Double-click still celebrates.
  `Enter`/`Space` pokes from the keyboard; `T` while focused turns
  the pet off. No global key turns it back on — only the Companion
  Pet toggle does, so a stray keypress cannot resurrect it.
- **Grounding:** soft accent halo, blurred ground shadow that scales
  with a gentle float/bob, and a drop shadow — the pet sits in the
  scene instead of floating flat on it.

## Expressions and triggers

State is driven by real bot status, polled every 12s from
`/api/fleet/status` and `/api/telemetry/runs?limit=5`, mapped by the pure
`mapStatusToExpression()` function (unit-tested in
`tests/test_companion_pet.py`). Priority order:

| State | Trigger | Look |
|---|---|---|
| `alert` | Fleet health Attention with threat/freeze reason | Wide eyes, red `!` badge pulse, shake |
| `working` | Routine run `running`, or instance Running/claimed | Focused brows, tapping arms, progress ring, antenna pulse; bubble names the routine |
| `success` | Latest run succeeded <2 min ago | Squash-stretch bounce ×3, sparkles, cheeks, grin; bubble "〈Routine〉 complete ✓" |
| `surprised` | Success with popup dismissals, or `popup_blocked` | Startle hop, wide eyes, raised brows, "Popup dismissed!" |
| `concerned` | Recent transient/timeout/safety/permanent failure | Worried brows, sweat drop, shiver; bubble explains retry/safe block |
| `sleeping` | Fleet exists but nothing online/enabled | Closed eyes, slow breathing, floating zZ |
| `idle` | Anything else / endpoints unreachable | Breathing + float, blinking, eye-tracking, sparse idle life (below) |

Speech bubbles speak real status first; idle chatter is occasional flavor.
Custom events also drive it: `monkeybot:vision:start`,
`monkeybot:routine:pass`, `monkeybot:routine:failed`,
`monkeybot:popup:dismissed`, and `postMessage`
`{type:'universe-companion-state', state}` (legacy names `happy`,
`sleepy`, `scanning` still accepted).

Programmatic: `window.MonkeyBotCompanion.setState(state, line)`,
`.previewState(state)`, `.poke()`, `.resetPosition()`,
`.show()/.hide()`, `.setEnabled(bool)`, `.toggle()`, `.isEnabled()`,
`.getState()`.

## Motion & accessibility

- Randomized blinking (with occasional double-blink), pupils drift toward
  the cursor, squash-stretch easing, shadow scaling.
- Idle life: every ~9–23s while idle, one sparse gentle action —
  look around, stretch (arms up), yawn, wave, or rarely (≥90s apart)
  a chatter line. Never while working/alerting/previewing/dragging.
- Expression changes morph: the mouth path interpolates between shapes
  (all shapes share one path structure) while brows/eyes/cheeks/effects
  crossfade — no hard swaps.
- `prefers-reduced-motion`: animations/transitions disabled.
- Polling, blinking, and eye-tracking pause when the tab is hidden, the
  pet is tucked, or the pet is off (the default).
- State changes announced via a polite `aria-live` region; pet is
  keyboard-focusable with visible focus ring.

## Previewing expressions

Hover the pet → **Customize** → **Preview expression** buttons
(idle/working/success/concerned/surprised/sleeping/alert). Preview holds
~6s before live status resumes. Or in the console:
`MonkeyBotCompanion.previewState('success')`.
