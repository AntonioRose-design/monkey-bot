# Universe Companion (animated pet)

The floating desktop pet in `app/static/companion.js`. Zero-dependency,
loaded by `index.html`. Characters are hand-built vector SVG — gradients,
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
thumbnails, accent color, scale (small/medium/large), speech bubbles
on/muted, and expression preview buttons. Choices persist in
`localStorage` (`universe-companion-v1`, same key as before — existing
settings carry over). Drag to move; `T` tucks/untucks; double-click or
Enter celebrates.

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
| `idle` | Anything else / endpoints unreachable | Breathing, blinking, eye-tracking, sparse chatter |

Speech bubbles speak real status first; idle chatter is occasional flavor.
Custom events also drive it: `monkeybot:vision:start`,
`monkeybot:routine:pass`, `monkeybot:routine:failed`,
`monkeybot:popup:dismissed`, and `postMessage`
`{type:'universe-companion-state', state}` (legacy names `happy`,
`sleepy`, `scanning` still accepted).

Programmatic: `window.MonkeyBotCompanion.setState(state, line)`,
`.previewState(state)`, `.show()/.hide()`, `.getState()`.

## Motion & accessibility

- Randomized blinking (with occasional double-blink), pupils drift toward
  the cursor, squash-stretch easing, shadow scaling.
- `prefers-reduced-motion`: animations/transitions disabled.
- Polling, blinking, and eye-tracking pause when the tab is hidden or the
  pet is tucked.
- State changes announced via a polite `aria-live` region; pet is
  keyboard-focusable with visible focus ring.

## Previewing expressions

Hover the pet → **Customize** → **Preview expression** buttons
(idle/working/success/concerned/surprised/sleeping/alert). Preview holds
~6s before live status resumes. Or in the console:
`MonkeyBotCompanion.previewState('success')`.
