# Simple Mode + Onboarding

Simple Mode is MonkeyBot's front door: fleet status summary, preset picker,
big Start/Pause/Stop, simplified routine list (badge + on/off + last outcome),
and the live mirror. Advanced Mode is the full operations deck, unchanged.

- Toggle: **Simple Mode / Advanced Mode** button, top right. Choice persists
  in `localStorage` (`monkeybot.uiMode`).
- Default: new installs (no scanned characters and no routines enabled)
  start in Simple Mode. Existing configured users keep Advanced until they
  toggle. Once a user toggles, their choice always wins.
- Onboarding checklist detects real state: emulator running, characters
  scanned, preset chosen, routines enabled, bot running. Each incomplete
  step is an action button. **Skip setup** dismisses it permanently
  (`monkeybot.onboardingSkipped`); it also disappears when all steps pass.
- Presets use the existing backend farm presets (Daily Farm, Troop Training,
  Hatch & Evolution, Kill Event Lockdown) applied to the selected nest.
- Simple Mode hides developer detail (commit hash, harvest library, Smart UI
  Brain, event detail, routine sub-options) and uses plain status language
  ("Needs first run" instead of "Not tested").
- Success rate comes from `/api/telemetry/routines` (7-day window); before
  any runs it reads "Needs first runs" rather than a fake number.
