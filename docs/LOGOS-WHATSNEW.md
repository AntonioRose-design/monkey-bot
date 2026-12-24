# Realistic logos + What's New (MonkeyBot / Monkey Emulator)

Approved by Antonio on 2026-12-24. Each universe keeps its own look:
MonkeyBot is Solar Banana Gold on Deep Obsidian; Monkey Emulator is
violet/cyan. The Ant Legion Universe master mark sits in the universe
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
  the MultiPlayer page (Quick actions → Open What's New), defaulting to
  Monkey Emulator there.
- The companion pet stays off by default and shield protection is never
  gated; this change touches neither.

## Installer / shortcut icons (binary — Antonio's PowerShell step)

The Windows `.ico` files are binary and cannot ride the text-only push
path. `scripts/generate_universe_icons.py` now prefers approved source
PNGs in `assets\icons\approved\` and falls back to the drawn icons when
they are absent, so a clean checkout still builds. The generated outputs
are `assets\icons\monkeybot_desktop.ico` (desktop shortcut + installer),
`monkey_multiplayer.ico`, `monkey_emulator.ico`, and
`ant_legion_universe.ico`. `installer\MonkeyBot.iss` deliberately has no
`SetupIconFile` line, because the `.ico` only exists after generation
and a clean checkout must still compile.

Exact step, from the repo root on Antonio's PC, with the approved logo
package extracted (adjust `$pkg` to where it actually is):

```powershell
$pkg = "$env:USERPROFILE\Downloads\ant-legion-logos-whatsnew"
New-Item -ItemType Directory -Force assets\icons\approved | Out-Null
Copy-Item "$pkg\logos\monkeybot\icon-1024.png"          assets\icons\approved\monkeybot.png
Copy-Item "$pkg\logos\monkey-emulator\icon-1024.png"    assets\icons\approved\monkey-emulator.png
Copy-Item "$pkg\logos\ant-legion-universe\icon-1024.png" assets\icons\approved\ant-legion-universe.png
.\.venv\Scripts\python.exe scripts\generate_universe_icons.py
powershell -ExecutionPolicy Bypass -File .\scripts\build_installer.ps1
```

Then, to keep the approved art in the repo for every future build:

```powershell
git add assets/icons/approved assets/icons/*.ico assets/icons/*.png
git commit -m "Approved realistic universe icons"
git push
```

Verify: the MonkeyBot Desktop shortcut and the built
`dist\MonkeyBot-Setup-<version>.exe` show the crowned monkey-bot, and
the MultiPlayer shortcut shows the emulator portal mark. Until this step
runs, shortcuts/installer keep the previous drawn icons — the in-app
logos and favicon are already the approved art either way.
