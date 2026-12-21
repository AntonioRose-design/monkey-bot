# Releasing MonkeyBot

Single source of truth: `app/version.py` (`APP_VERSION`). Every user-visible
version string reads from it. If a version appears anywhere else as a
literal, that is a bug.

## Versioning

- Pre-1.0 SemVer: `0.MINOR.PATCH`. Minor = new routines/features or
  behavior changes users must know about; patch = fixes only.
- `VISION_VERSION` in the same file versions the vision stack separately;
  bump it only when perception behavior changes materially.

## Release checklist

1. `main` is green (Lint and typecheck / Unit tests (Ubuntu) /
   Unit tests (Windows)) and the release candidate has a live run on a
   real emulator — green CI alone is not a release.
2. Bump `APP_VERSION` in `app/version.py` in its own PR; update any
   user-facing notes (membership flyer claims must match measured
   telemetry — no badge or success claim without the numbers behind it).
3. Tag the merge commit: `git tag v<APP_VERSION>` and push the tag.
4. Create the GitHub Release from the tag with: what changed, what was
   verified live vs only in CI, known issues, and upgrade notes
   (`.env`/`data/` are preserved by the installer/update path).
5. Attach the Windows installer build if shipping one. Signing is a
   deliberate manual decision at release time — never publish an unsigned
   build without the SmartScreen note in the release text.
6. Announce in Discord only after the release asset downloads and installs
   cleanly on a machine that is not the build machine.

## What a release is not

- Merging to `main` is not a release. Users on the prompted-update path
  move when a release/tag exists, not on every merge.
- No pricing, tier, or entitlement change ships in a patch release, and
  shield/protection features are never gated by license state.
