# CI Gates — MonkeyBot

Ceiling Tranche A #4. CI lives in `.github/workflows/tests.yml` and runs on
every pull request and on pushes to `main` (Python 3.11, pip cache keyed on
`requirements.lock`, concurrency cancellation, per-job timeouts).

## Jobs (status check names)

| Job | Check name | What it gates |
| --- | --- | --- |
| `quality` | `Lint and typecheck` | Ruff + mypy (below) |
| `unittest` | `Unit tests (Ubuntu)` | Syntax/JS checks, full unittest suite, coverage floor |
| `windows-unittest` | `Unit tests (Windows)` | Full unittest suite on Windows |

## Lockfile

`requirements.lock` is the pinned, universal (Linux + Windows, Python 3.11)
resolution of `requirements-dev.txt` (which includes `requirements.txt`).
CI installs **only** from the lock, so every run gets identical versions.

Update process, whenever `requirements*.txt` changes or monthly:

```bash
pip install uv   # or: pipx install uv
uv pip compile requirements-dev.txt --python-version 3.11 --universal \
    --output-file requirements.lock
```

Commit the regenerated lock with the requirements change. Review version
bumps in the lock diff like code — that diff is the point.

Resolved wart: `rapidocr-onnxruntime` used to pull `opencv-python`
5.x alongside the pinned `opencv-python-headless` 4.x. The package
swap to `rapidocr==3.10.1` (which declares the headless build itself)
removed the GUI build from the closure; `constraints.txt` keeps it
pinned to the headless version as a guard.

## Lint (Ruff)

Config in `pyproject.toml`: `E9` (syntax) + `F` (pyflakes — undefined
names, unused imports/variables, redefinitions) over `app tests scripts`.
No style/formatting rules; no whole-repo reformat.

Legacy files carry a per-file baseline of their pre-existing `F` codes
(106 findings across 54 files at adoption, 2026-12-20), so **new files and
modules are gated immediately** while old debt is paid down file by file.
Rules for the baseline:

- Never add a new file to it. Fix the finding instead.
- When you clean a file, delete its baseline line in the same PR.
- `E9` is never baselined.

Heads-up: the baseline hides 13 undefined-name findings (`F821`/`F823`) in
legacy paths (e.g. `app/vision_verifier.py`, `app/character_switcher.py`,
`app/remote_gateway.py`). Those are latent runtime bugs on rarely-hit
branches, not style noise — fix them opportunistically when touching those
files, and remove the baseline entry.

## Typecheck (mypy)

Lenient config in `pyproject.toml` (`ignore_missing_imports`,
`follow_imports = "skip"`). CI checks the new typed modules only:

- `app/popup_interrupter.py`
- `app/wait_for_condition.py`
- `app/telemetry.py`
- `app/routine_deadlines.py`
- `app/queue_health.py`
- `app/perception.py`

Add a module to the workflow list when it gains annotations. Do not add
`# type: ignore` to make a real error pass — fix the type.

## Coverage

Ubuntu job runs the suite under coverage (`source = app`, vendor/static
omitted), prints the report, writes it to the job summary, and uploads
`coverage.txt`/`coverage.xml` as the `coverage-report` artifact.

Measured baseline (2026-12-20, full suite): **54%** (25,678 statements, 11,934 missed; floor raised to `fail_under = 52` on 2026-12-21 (Track E ratchet; re-measure from the coverage artifact and raise again at ≥56)).
`fail_under` in `pyproject.toml` is set a few points below that as a
ratchet: coverage may not regress, and the floor rises as tests are added.
Raise the floor when the measured number climbs; never lower it to make a
PR pass — add the missing test instead.

## Branch protection checklist (GitHub settings)

Apply on `main` after this lands (Settings → Branches → Add rule, or
Settings → Rules → Rulesets):

- [ ] Require a pull request before merging (0 approvals required is fine
      for solo work; the PR itself is the review surface)
- [ ] Require status checks to pass before merging, with exactly:
  - `Lint and typecheck`
  - `Unit tests (Ubuntu)`
  - `Unit tests (Windows)`
- [ ] Require branches to be up to date before merging
- [ ] Block force pushes
- [ ] Block deletions of `main`
- [ ] Settings → General → Pull Requests: **Automatically delete head
      branches** (merged PR branches clean themselves up)

## Local verification

```bash
pip install -r requirements.lock
python -m ruff check app tests scripts
python -m mypy app/popup_interrupter.py app/wait_for_condition.py \
    app/telemetry.py app/routine_deadlines.py app/queue_health.py
python -m coverage run -m unittest discover -s tests
python -m coverage report
```
