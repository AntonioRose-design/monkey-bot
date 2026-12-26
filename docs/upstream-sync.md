# Upstream sync to monkey1923 (Beard)

Goal: every fix merged to this fork's `main` is contributed to
`monkey1923/monkey-bot` so that repository always has the same updated
version. Never by force-push, never by transferring ownership, and never by
closing or rewriting anything in `monkey1923/monkey-bot`.

## Status

The one-time catch-up sync (this fork's `main` to `monkey1923:main`) was
opened as monkey1923/monkey-bot PR #44 and merged on 2026-12-25, so both
`main` branches share the same tree. From here each sync PR is small: it
carries only the fixes merged since the last sync.

## Mechanism

`.github/workflows/upstream-sync.yml` ensures exactly one open sync PR
exists from this fork's `main` to `monkey1923:main`:

- If a sync PR is already open, it updates itself on every push, so the
  workflow does nothing.
- If none is open and this fork is ahead, the workflow opens one.
- If `monkey1923:main` already has every commit, the workflow does nothing.
- A human merges the PR in `monkey1923/monkey-bot`. The workflow never
  pushes to, merges into, or force-pushes upstream.

Two trigger paths run the same check:

1. **Push to `main` in this fork** (immediate, needs a secret): the built-in
   `GITHUB_TOKEN` is scoped to the repository running the workflow only, so
   from the fork it cannot open a PR in another repository, and no
   `permissions:` block changes that. With a `MONKEY_SYNC_TOKEN` Actions
   secret set, the push run opens the sync PR right away. Without the
   secret, the push run is a green no-op with a notice.
2. **Schedule (every 15 minutes) and manual dispatch in
   `monkey1923/monkey-bot`** (no secret): this workflow file arrives
   upstream through a sync merge, and there the built-in `GITHUB_TOKEN` is
   scoped to `monkey1923/monkey-bot` itself, so it can open the sync PR
   (head `AntonioRose-design:main`) with only `pull-requests: write`. This
   requires the upstream repository setting **Settings > Actions > General
   > Workflow permissions > Allow GitHub Actions to create and approve pull
   requests**, which is off by default for personal repositories. Scheduled
   runs can be delayed by GitHub, so this path is near-real-time, not
   instant.

## Token options for the immediate fork-side path, safest first

1. **No stored token (scheduled upstream path above).** Safest; needs the
   one upstream Actions setting and accepts schedule delay.
2. **Agent-opened PRs (no stored token).** Muse opens the sync PR after
   each merge using the connected GitHub account. This needs the Muse
   GitHub App installed on `monkey1923/monkey-bot`; without that
   installation, connector writes upstream return
   `403 Resource not accessible by integration`. Depends on the agent
   running.
3. **GitHub App (hands-off, least privilege).** A dedicated GitHub App with
   only `pull_requests: write` (and metadata read) on
   `monkey1923/monkey-bot`, installed by the upstream owner on that one
   repository, with its private key stored as an Actions secret here and a
   short-lived installation token minted per run. Most setup, best scope.
4. **Classic personal access token (hands-off, broad).** A classic PAT with
   the `public_repo` scope, created by the fork owner (who is a write
   collaborator upstream), stored as the `MONKEY_SYNC_TOKEN` Actions secret
   in this fork. This works with no upstream setup, but the token is not
   limited to one repository: it can write to every public repository its
   owner can write to, including pushing upstream `main` directly, even
   though this workflow only ever opens a PR. If this option is used, set a
   short expiry (90 days or less), rotate it, and never paste it into chat,
   issues, or commits. Actions secrets are not exposed to pull requests from
   forks, but anyone who can merge a workflow change to this fork's `main`
   could misuse the secret, so protect `main` accordingly.

A fine-grained personal access token created by the fork owner cannot do
this job: fine-grained tokens cannot contribute to a repository where their
owner is only a collaborator, and they can only select repositories owned
by their resource owner. A fine-grained token created by the upstream owner
and handed over would work, but sharing a personal credential is not
recommended.

## If the sync PR conflicts

That means upstream `main` gained commits this fork does not have. Merge
`monkey1923:main` into this fork first (a normal merge, never a force-push
in either direction), resolve there, and the open sync PR updates itself.
