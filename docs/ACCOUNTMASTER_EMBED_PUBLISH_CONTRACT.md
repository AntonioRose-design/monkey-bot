# AccountMaster embed publish contract — Ant META R36

Machine-readable twin: `docs/accountmaster-embed-contract.json`.
Gate: `node qa/test_accountmaster_embed_contract.cjs`.

## Canon (non-negotiable)

- Release **R36**, version **36.0.0**, single-sourced in
  `app/src/main/assets/ant-meta-release.js`. No surface may carry its own
  version label; the embed must not contain `38.0.0`.
- Comics: **240 of 240** reader chapters have finished first-sheet
  illustrations (36 protected legacy + 204 R30 sheets, sha256-registered
  in `ant-meta-r30-new-art-manifest.json`). Never claim facing-page sheets
  (240 outstanding) or zombie preview illustrations (20 text-only), in the
  embed, the lock file, or release notes.
- The legacy pre-Ant-META brand name is not public-facing. It may survive
  only as internal identifiers / storage keys whose renaming would orphan
  saved user progress.

## What the embed is

AccountMaster hosts a copy of the Ant META web app under
`public/ant-meta/`. At the last bounded regen (2026-12-21) that directory
held **149 files**; five of them were regenerated from R36 source and the
rest were left untouched. The full regen — every file re-derived from a
pinned Ant-META source SHA — is still pending. This contract defines how
that regen must be done so it cannot silently regress the embed.

Important: the source closure is larger than 149. `index.html` alone
references ~195 local files, and the AccountMaster embed consolidates some
CSS and carries its own overlay. **149 is an inventory count to recount and
diff, never a number to hard-code or force.** If a regen produces a
different count, the diff must be explained file by file in the PR.

## Source of truth and pinning

1. Pin an exact Ant-META `main` SHA. Record it in `embed.lock.json`
   (`sourceRepo`, `sourceSha`, `release`, `version`, `generatedAt`, `note`).
2. `ant-meta-release.js` is copied **verbatim** from that SHA. If its
   release/version do not match this contract, stop — the contract and the
   source must be updated together in Ant-META first.
3. Every other regenerated file is either copied verbatim or produced by a
   named, reviewable transform listed in the regen PR. No hand-edits that
   exist only in AccountMaster.

## The embed may be newer than the source

This has already happened: at the bounded regen, the embed copies of
`index.html`, `new-era-video.js`, and `ant-meta-r32-survival.js` contained
features (survival upgrades/boss names, Theater bridge events, AccountMaster
bridge wiring) that the Ant-META source did not. Therefore:

- **Never whole-file replace** a file that differs in both directions.
  Diff first; port hunks; preserve embed-only behavior or upstream it into
  Ant-META in the same effort.
- AccountMaster overlay files (bridge, prism, polish, pets, and the
  consolidated `source-*.css` set) are **not** Ant-META source files. A regen
  must not delete or overwrite them.
- Known gap carried from the bounded regen: the crossword base CSS
  (`ant-meta-r231-knowledge-community.css` rules) is absent from the embed's
  consolidated CSS. Map it explicitly or record why not; do not silently
  drop it again.

## Inventory closure (how to recount)

A regen PR must account for all of:

1. Every local `src`/`href` referenced by the embed `index.html`.
2. Runtime-fetched files not in `index.html`: comic asset manifest
   (`ant-meta-comic-asset-manifest.json`), illustrated chapter art under
   `assets/sequential/…`, hero/cover art, and any JSON the app fetches.
3. The AccountMaster overlay set (preserved, listed separately).
4. `embed.lock.json` itself.

Each file is classified in the PR as: verbatim-from-source, transformed
(name the transform), overlay-preserved, or removed (name the reason).
Unclassified files block the merge.

## Verification gates (all must pass before merge)

- No `38.0.0`, no private-development footer text, title/footer stamped R36.
- Comics copy states 240/240 first-sheet illustrated honestly wherever counts appear, and never claims facing sheets or zombie illustrations.
- Theater empty state and poster fallback (maxres → hq → hero, including
  the 120px placeholder case) execute against a fake DOM.
- Apocalypse idle frame draws and disabled controls explain themselves.
- Embed-only features that existed before the regen still exist after it
  (assert by name in the regen's QA, e.g. survival upgrades, Theater bridge
  events).
- `embed.lock.json` source SHA is the SHA actually copied from.

## What "done" means

Merged code is not live proof. After the AccountMaster deploy, Antonio
opens Ant META inside AccountMaster and confirms: R36 title/footer, Comics
Nook counts (240 written / 240 illustrated), Theater collections and search,
and that saved progress/bookmarks survived. Only then is the regen proven.
