# ANT META — Release & Development Status

**Current release: R36 · Version 36.0.0** (single source: `ant-meta-release.js`). R35 and earlier labels in this document are historical checkpoints, not the current release.

**Last documentation review:** December 24, 2026. This is a source/project-status document, not a release announcement.

Comics first-sheet art is complete: 240 of 240 chapter illustrations are installed (36 protected legacy + 204 R30). Facing sheets (240) and zombie preview chapters (20) remain unillustrated.

## Project identity

- **ANT META** — Explore the Ant Universe
- **Ant META AI** — integrated AI assistant
- **Ant Domination** — game experience
- **Comics Nook** — original stories and illustration reader
- **Concept 4** — approved visual design direction
- **Repository:** [AntonioRose-design/Ant-META](https://github.com/AntonioRose-design/Ant-META)
- **Current branch:** `main` (R36)

## Real availability — do not confuse the branches

| Environment | Availability | Notes |
| --- | --- | --- |
| Windows local private preview | Source + build scripts | Requires own checkout and test on the user's PC; not a public production release |
| Android Ant META APK | Development source | No newer public, fully accepted, signed Ant META build verified |
| iPhone Ant META | Web/PWA development source | No new Concept 4 production PWA, native IPA or TestFlight release verified |

## Concept 4 development snapshot

The branch contains a source-level implementation of the emerald/gold visual theme, top-navigation with a More menu for existing sections, a comics collection sidebar, central reader stage, and chapter-navigation rail. These are real HTML/CSS/JS elements rather than a static screenshot of the design.

**Known design gap:** the approved Comics Nook preview shows a fully illustrated **two-facing-page physical comic book**. The R15 reader now creates a genuine two-sided **same-chapter** layout with a chapter-specific text/science-facing side wherever a second original illustrated sheet is not yet available. Unique second illustrated sheets still need to be created and integrated. Appearance on actual Windows, Android and iPhone devices has not been certified.

R15 also replaces the cartoonish Home banner with the exact approved Ant META photorealistic hero, upgrades the top navigation to metallic SVG icons, and adds comic zoom, reset, mute and narration volume. Source and synthetic-DOM checks pass; real-device visual certification remains required.

### Original comics

- **12 original series**, **20 authored chapters each** = **240 chapter positions with text**, including 4 new science-informed and fictional series.
- **240** distinct first-sheet chapter illustrations are tracked: the 36 protected legacy sheets plus 204 R30 sheets registered with sha256 checksums in `ant-meta-r30-new-art-manifest.json`.
- For **two different illustrated pages per chapter** across 240 chapters, **480 distinct page images** are required; **240 facing sheets** are now illustrated and packaged (480 sheets total; live after merge/deploy). The 20 zombie preview chapters also remain text-only.
- Chapter narration, bookmarks, progress, text-only fallback, and source checks exist; polished multi-page art and visual acceptance are still work in progress.

### Other features in development

- **Ant META AI**: provider-backed answering was confirmed in a private owner test, but general availability, authentication and app release are not yet certified. Provider keys stay in the backend, never GitHub.
- **Video Theater**: catalog and in-app media controls; creator restrictions may block certain YouTube embeds.
- **Ant Domination**: interactive browser prototype and separate game-development starter; not a shipped high-end native combat game.
- **Ant science, guides and community**: source-backed prototypes, not a claim that all future ideas are already completed.

## Run the Windows private source preview

From Command Prompt:

```bat
git switch new-era-11k-feature-lab
git pull --ff-only origin new-era-11k-feature-lab
node qa\test_ant_meta_concept4.cjs
node qa\test_ant_meta_reader_runtime.cjs
scripts\TRY_ANT_META_WINDOWS_PREVIEW.cmd
```

The existing local directory may retain its historical name for compatibility. Do not rename it during an update.

**Realistic art setup:** The original, owner-approved hero image and PNG app icon are physically bundled in source for both Windows and Android; no old icon ZIP is required. Four new Weaver Chapter 3–6 illustrations are in the separately downloadable `ANT_META_R15_WEAVER_ART_CHAPTERS_3_TO_6.zip`, which adds only missing original comic images after checksum checks. Existing R7 art remains untouched.

## Expanded Originals and new story writing

The 12-series, 240-chapter development collection now includes **Jungle Predators**, **Polar Pioneers**, **Island Conquest**, and **Ant Legends** (the last is explicitly fictional). These four series have 20 written chapters each with individual scenes, dialogue, and explanatory notes. They are available from the Comics Nook on the development branch; their individual illustrations are *not* completed or shipped.

A generated 20-chapter visual concept poster is **not** a substitute for 20 independent chapter illustration sheets. No unreviewed art is silently assigned to a different chapter.

## QA and release gates

- [x] Source and manual testing pathways for the private Windows preview.
- [x] Source-level regression tests for existing reader chapter positions and main Concept 4 navigation.
- [ ] Match Concept 4 precisely at desktop/mobile viewport widths and certify no overlap.
- [ ] Create two distinct, correct cinematic facing pages per chapter and validate all mappings.
- [ ] Finish 444 outstanding images required for the 480-page, two-facing-page target.
- [ ] Run and capture physical Windows/Android/iPhone acceptance evidence.
- [ ] Confirm packaging, privacy, auth, updates, backup and store/distribution policies.
- [ ] Explicitly approve and publish a new platform release.

Historical logs, old file names and legacy scripts may retain earlier identifiers to protect compatibility. **A feature-count roadmap, draft PR or source-test pass is not a certified release.**

Ant META is an independent companion; it is not affiliated with the Ant Legion game's publisher.