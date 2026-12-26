# Visual-diff CI — MonkeyBot (free)

Playwright screenshot-diff gate. No paid service, no API key: GitHub Actions
+ Chromium + committed PNG baselines only.

## What it screenshots
dashboard (`app/static/index.html`) + MultiPlayer (`app/static/multiplayer.html`), at 1280x800 (desktop) and 390x844 (mobile), animations frozen,
reduced-motion on, external network blocked/mocked so shots are deterministic.

## The bootstrap step (one time, required)
Baselines are PNG binaries, so the first CI run **creates** them instead of
failing: the log prints `BOOTSTRAP ...` and the run uploads artifact
`visual-diff-monkey-bot`. That first green run is **not** proof of no visual change —
nothing was compared yet.

To turn it into a real gate:
1. Open the PR / Actions run -> Artifacts -> download `visual-diff-monkey-bot`.
2. Put the PNGs from the baselines folder in the artifact into `tests/visual-baselines/`
   in this repo and commit them (or run `python scripts/visual_diff.py --update` locally and commit).
3. From then on, any run where >1% of pixels change fails CI and uploads
   actual + diff screenshots in the same artifact.

## Intentional redesign
Run `python scripts/visual_diff.py --update`, eyeball the new PNGs, commit them with the UI change.
Never update baselines just to make a red run green without looking.

## Run locally
`python scripts/visual_diff.py`

## Cost
$0. Chromium-only, path-filtered to UI files, 7-day artifact retention.
Private repos draw on the free GitHub Actions minute allowance; this job is
short and only runs when UI paths change.

## Workflow file staging (connector cannot write .github/workflows)
The Muse GitHub integration gets `403 Resource not accessible by integration`
when pushing `.github/workflows/*` (no workflows permission), so the workflow
is staged at `docs/ci-staging/visual-diff.yml` in this PR. Antonio, one-time:
1. Open this PR's branch on github.com -> `docs/ci-staging/visual-diff.yml` -> copy all.
2. Add file -> Create new file -> name it `.github/workflows/visual-diff.yml` -> paste -> commit to this PR branch (or main after merge).
3. Delete `docs/ci-staging/visual-diff.yml` in the same commit if committing to the PR branch.
Until that paste lands, the tests/scripts in this PR run locally but no CI job fires.
