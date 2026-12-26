# Upstream sync to monkey1923 (Beard)

Goal: every fix merged to this fork's `main` is contributed to
`monkey1923/monkey-bot` so that repository always has the same updated
version. Never by force-push, never by transferring ownership, and never by
closing or rewriting anything in `monkey1923/monkey-bot`.

## Mechanism

`.github/workflows/upstream-sync.yml` runs on every push to `main` in this
fork and makes sure exactly one open sync PR exists from this fork's `main`
to `monkey1923:main`:

- If a sync PR is already open, it updates itself on every push, so the
  workflow does nothing.
- If none is open and this fork is ahead, the workflow opens one.
- If `monkey1923:main` already has every commit, the workflow does nothing.
- A human merges the PR in `monkey1923/monkey-bot`. The workflow never
  pushes to, merges into, or force-pushes upstream.

Because the PR head is this fork's `main`, each sync PR contains exactly the
merged fixes upstream does not have yet — no more, no less. After upstream
merges a sync PR, the next fix merged here opens a fresh, small sync PR.

## Why a secret is needed

The built-in `GITHUB_TOKEN` is scoped to the repository running the workflow
only. It cannot open a pull request in another repository, and no
`permissions:` block changes that.

Without the `MONKEY_SYNC_TOKEN` Actions secret, the workflow is a green
no-op. It does not fail CI and it does not guess at credentials.

## Token options, safest first

1. **Agent-opened PRs (no stored token).** Muse opens or updates the sync
   PR after each merge, using the connected GitHub account. This needs the
   Muse GitHub App installed on `monkey1923/monkey-bot` (repository
   selection includes that repo); without that installation, writes to
   upstream through the connector return `403 Resource not accessible by
   integration`. No long-lived token is stored anywhere.
2. **GitHub App (hands-off, least privilege).** A dedicated GitHub App with
   only `pull_requests: write` (and metadata read) on
   `monkey1923/monkey-bot`, installed by the upstream owner on that one
   repository, with its private key stored as an Actions secret here and a
   short-lived installation token minted per run. Most setup, best scope.
3. **Classic personal access token (hands-off, broad).** A classic PAT with
   the `public_repo` scope, created by the fork owner (who is a write
   collaborator upstream), stored as the `MONKEY_SYNC_TOKEN` Actions secret
   in this fork. This works today with no upstream setup, but the token is
   not limited to one repository: it can write to every public repository
   its owner can write to, including pushing upstream `main` directly, even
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

## One-time catch-up

Scoped per-fix cherry-picks only apply cleanly once both `main` branches
share the same tree. While upstream is far behind, individual fixes depend
on intervening work and cherry-picking them conflicts. The fix is one
catch-up sync PR (this fork's `main` to `monkey1923:main`) that upstream
reviews and merges once; after that, every sync PR is small and scoped to
the fixes merged since the last sync.

## If the sync PR conflicts

That means upstream `main` gained commits this fork does not have. Merge
`monkey1923:main` into this fork first (a normal merge, never a force-push
in either direction), resolve there, and the open sync PR updates itself.
