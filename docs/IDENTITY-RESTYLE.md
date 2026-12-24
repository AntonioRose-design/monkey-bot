# MonkeyBot + Monkey Emulator identity restyle

Antonio, 2026-12-24: each universe is a unique enhanced experience — no
same theme color or style, super super modern.

| Surface | Identity | Language |
|---|---|---|
| MonkeyBot Desktop (`index.html`) | Amber/gold fleet engine | Warm charcoal `#14100a`, engine amber `#F59E0B`, flame `#F97316`, brass `#D4A94E`; riveted beveled plates, heavy industrial uppercase, chunky pressable buttons, engine-light lamps |
| Monkey MultiPlayer / Emulator (`multiplayer.html`) | Violet/cyan runtime | Violet-black `#0D0618`, violet `#8B5CF6`, ultraviolet `#C4B5FD`, cyan `#22D3EE` as rim light only; rounded device frames, scanline screens, terminal mono, pill controls |

Neither borrows AccountMaster ice cyan (dominant) or Ant META emerald.
Cyan in the Emulator is an edge/focus rim, roughly 85/15 violet-to-cyan,
so it never takes AccountMaster's chair.

## How it lands

One new module, `app/static/identity-restyle.js`, wired with exactly one
`<script>` line in the `<head>` of each page. It detects the surface,
adds the universe scope class (`universe-monkeybot` /
`universe-monkey-emulator`), injects the identity CSS, and retints the
theme-color meta. Head placement means no flash of the old theme and no
overlap with the top-page, Remote Relay, or logos work in flight.

Surfaces covered: top bar / fascia, panels and routine deck, top-page
KPI cards, donut bars and health chips, Remote Relay and self-healing
dialogs, membership and What's New dialogs, MultiPlayer hero, instance
device tiles, meters, quick actions, and the setup/boot dialog.

Presentation only. No routine, spend, membership, or backend behavior
changes. The companion pet stays off by default and shield protection
is never gated. No version stamps are shown to users.
`prefers-reduced-motion` is respected.

## Proof still needed

Not live-proven until Antonio pulls, restarts, hard-refreshes, and sees
amber plates on MonkeyBot and violet device frames on MultiPlayer.
Tests: `tests/test_identity_restyle.py` (module executed in Node).
