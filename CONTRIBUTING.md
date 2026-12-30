# Contributing to MonkeyBot

MonkeyBot is one of the four universes in the Ant Legion Multiverse and is deliberately
**one game deep**: Ant Legion swarm play, done better/smarter/faster.
Changes that widen scope to other games will be declined; changes that make
Ant Legion routines more reliable, faster, or safer are welcome.

## Setup

```bash
git clone https://github.com/AntonioRose-design/monkey-bot.git
cd monkey-bot
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.lock               # exact CI versions
cp .env.example .env                           # fill in only what you use
```

Python 3.11 is the CI baseline. Never commit `.env` or any real credential,
token, webhook URL, or beta key — see `SECURITY.md`.

## Before you open a PR

CI (`.github/workflows/tests.yml`) gates every PR on Ubuntu + Windows:

```bash
python -m ruff check app tests scripts
python -m mypy app/popup_interrupter.py app/wait_for_condition.py \
    app/telemetry.py app/routine_deadlines.py app/queue_health.py
python -m coverage run -m unittest discover -s tests
python -m coverage report
```

Rules that keep the gates meaningful (detail in `docs/CI_GATES.md`):

- **Test the execution path, not the presence of code.** A test that only
  asserts a string/function exists does not count; load the module/route/
  routine the way the app does and assert the behavior fires. Cover the
  already-done and empty states — already-complete work is a verified
  no-op success, not a retry loop.
- **Coverage floor only ratchets up.** Never lower `fail_under` in
  `pyproject.toml` to make a PR pass; add the missing test.
- **Ruff baseline only shrinks.** Legacy files carry per-file `F` ignores in
  `pyproject.toml`. Never add a new file to that list; when you clean a
  file, delete its line in the same PR. `E9` is never baselined.
- **Dependencies:** edit `requirements*.txt`, then regenerate the lock and
  commit both:
  `uv pip compile requirements-dev.txt --python-version 3.11 --universal --constraint constraints.txt --output-file requirements.lock`
  (then regenerate `requirements-runtime.lock` per its header)
- **Version strings** come from `app/version.py` only. Do not hardcode a
  version anywhere else (see `docs/RELEASING.md`).
- Safety/shield features are never gated behind a license or payment state.

## PRs

Small, single-purpose PRs against `main`. Describe what changed, how you
verified it (exact commands + result), and what only a live emulator run
can prove. Green CI is the merge gate, not live proof — say so plainly.

## License

MonkeyBot is GPL-3.0 (see `LICENSE`). By contributing you agree your
contribution is licensed under GPL-3.0.
