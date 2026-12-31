# Realistic logos + What's New (MonkeyBot / Monkey Emulator)

Approved by Antonio on 2026-12-24. Each universe keeps its own look:
MonkeyBot is Solar Banana Gold on Deep Obsidian; Monkey Emulator is
violet/cyan. The Ant Legion Multiverse master mark sits in the universe
orbit bar. No legacy branding, no internal version stamps in the UI.

## What ships in code (no binary push needed)

- `app/static/logos-whatsnew.js` — the three approved 256px logos as
  inline WebP data URIs, installed into the desktop header, login mark,
  favicon, universe orbit bar, and the MultiPlayer header/favicon.
- `app/static/whats-new.json` — What's New entries for `monkeybot` and
  `monkey-emulator` only. The module embeds the same data so it works
  offline; a test pins the two copies together. Entries are
  auto-generated from merged PRs by `scripts/generate_whats_new.py`
  (see `docs/WHATS-NEW-AUTOUPDATE.md`); curated human entries
  (`"curated": true`, optional `"pr": NNN`) win over generated copy.
  Human copy only in visible fields — no PR numbers or SHAs. `Coming`
  means not merged yet and renders with a "Not live yet" note; merged
  entries render "Merged · not live-proven yet" until a human promotes
  them with proof.
- What's New surface: a per-universe tabbed panel at the top of the
  existing What's New modal on the desktop page, and its own dialog on
  the MultiPlayer page (Quick actions → What's New, its single entry;
  MonkeyBot's single entry is the top-bar What's New pill), defaulting to
  Monkey Emulator there.
- The companion pet stays off by default and shield protection is never
  gated; this change touches neither.

## Installer / shortcut icons (automatic on pull + launch)

No hand-drop step anymore. Three approved realistic logos are embedded as WebP text in
`scripts/generate_universe_icons.py` (`EMBEDDED_APPROVED`);
`ant_legion_multiverse` single source is the committed bar-less
`assets/icons/ant_legion_multiverse.png` nine-planet art. Clean
replacement: the old wide banner crest, the drawn/cartoon icon
generators, and the hand-dropped approved-PNG override were deleted,
not layered underneath — approved art is the only source,
and missing art fails closed instead of drawing a substitute.

Regeneration happens on every launch of any of the three apps
(Ant Legion Multiverse, MonkeyBot Desktop, Monkey MultiPlayer) and in
`install_windows.ps1` / `scripts\build_installer.ps1`. It writes
multi-size `.ico` files (16/24/32/48/64/128/256) under both the
underscore names (`ant_legion_multiverse.ico`, `monkeybot_desktop.ico`,
`monkey_multiplayer.ico`, `monkey_emulator.ico`) and the hyphen
aliases the standalone desktop-icons package uses
(`ant-legion-multiverse.ico`, `monkeybot-desktop.ico`,
`monkey-multiplayer.ico`), so no shortcut keeps stale art.

After regenerating, `scripts/create_desktop_shortcut.ps1` repairs
all three shortcuts on the Desktop and in the Start Menu
`Ant Legion Multiverse` folder, repoints existing copies in the other
Start Menu / Public Desktop / taskbar-pin locations, verifies each
save by reading `IconLocation` back, then busts the Explorer icon
cache (`SHChangeNotify` + `ie4uinit.exe -show`).

Antonio's pull moment: pull, then launch any one of the three apps
once. All three desktop icons should switch to the realistic logos.
If one still looks old, right-click the Desktop and choose Refresh,
or sign out and back in once — that is Explorer's cache, not the
icon file. Not live-proven until Antonio sees his actual desktop.
