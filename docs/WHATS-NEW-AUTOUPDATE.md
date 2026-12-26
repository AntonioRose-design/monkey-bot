# What's New auto-update (MonkeyBot + Monkey Emulator)

What's New no longer depends on hand-curating every merge. Merged PRs on
`main` generate their own entries; human copy still wins where it exists.

## How it works

`scripts/generate_whats_new.py` reads the squash-merge subjects on `main`
(the trailing `(#NNN)` is the PR number), then:

- categorizes each PR honestly: **Fixed** for fix/repair subjects,
  **New** only when the subject says something was added, **Improved**
  otherwise (ambiguous never claims "New");
- routes MultiPlayer / Emulator / LDPlayer subjects to the
  `monkey-emulator` universe and everything else to `monkeybot`
  (a subject naming both is announced in both, never mixed);
- skips docs/CI/chore/test/revert subjects and direct-to-main commits
  with no PR number;
- merges with curated entries instead of overwriting them (see below);
- writes all three copies in parity: `app/static/whats-new.json`, the
  `WHATS_NEW` literal in `app/static/logos-whatsnew.js`, and
  `auto_entries` in `data/release_notes.json` (curated `cards` there are
  preserved verbatim).

Generation is deterministic and idempotent: re-running with the same
history changes nothing. `--check` exits 1 when the files are stale.

## The honesty rule

Merged is not live, and live is not live-proven. Every generated entry is
`status: merged-not-live-proven` and renders as
"Merged · not live-proven yet". The generator **never** upgrades an entry
to live-proven. That promotion is a human act: after a real run on a real
setup confirms the work, edit the entry to add
`"status": "live-proven"` plus a `"proof"` note saying what ran, where,
and when. A test fails any live-proven entry without proof.

A curated `Coming` entry whose PR has merged is converted to its real
badge automatically — stale "Coming" for shipped work is exactly what
this removes. `Coming` now only survives for work with no merged PR.

## Curated human copy

Hand-written entries carry `"curated": true` and, when they describe a
specific PR, `"pr": NNN`. For that PR the curated title/body always win
over generated copy; only badge/date/status are reconciled with the
merge. To write a human summary for a new PR, add a curated entry with
its `pr` number at the top of the right universe array in
`app/static/whats-new.json`, then run the generator.

Visible copy carries no PR numbers or SHAs; `pr`/`sha`/`status` are
metadata (see `docs/LOGOS-WHATSNEW.md`).

## Running it

```powershell
.\.venv\Scripts\python.exe scripts\generate_whats_new.py
git add app/static/whats-new.json app/static/logos-whatsnew.js data/release_notes.json
```

## Making it fully automatic (one paste, Antonio)

The GitHub connector cannot write `.github/workflows/`, so the workflow
is staged at `docs/ci-staging/whats-new-autoupdate.yml`. To activate:
create `.github/workflows/whats-new-autoupdate.yml` in the GitHub web UI
(Add file → Create new file) and paste that file's contents. From then
on, every merge to `main` regenerates What's New and commits the data
files automatically. Until that paste happens, run the script manually
after merges (or ask Muse to).

Shield protection is never gated and the companion pet stays off by
default; this system touches neither — it only reports what merged.
