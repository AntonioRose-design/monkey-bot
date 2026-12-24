# ANT META Studios

ANT META Studios is the original-content division for ANT META's stories,
illustrations, characters and playable worlds. Its functional artwork browser
is available from **Comics Nook → Explore ANT META Studios**. It uses the real
registry, with search, role/review filters, eight-item pages, keyboard navigation,
source inspection and working links into Comics, Zombie, AI, Games and Guides.
It preserves existing reader progress, bookmarks and illustrations.

## Canonical artwork registry

`app/src/main/assets/ant-meta-studios-registry.json` registers 71 actual source records:
36 protected chapter sheets, five generated R33 covers/key-art sources, six
owner-supplied R34 sources, and 24 accepted curated WebP compositions. Two R34 UI screenshots are source-only references;
they are not functioning interfaces or runtime artwork. All sources have byte
counts, SHA-256, dimensions, format, provenance, review state and honest
resolution evidence. Decoded-pixel fingerprints catch re-encoded source copies.
Source files are referenced in place; they are not duplicated into a new library.

Roles include covers, illustrations, portraits, sprites, environments, concepts
and references. Chapter assignments use series/chapter/page IDs and must be
unique. Sprite-sheet metadata supports bounded frame rectangles and animation
sequences with frame rate/loop declarations. These are schema capabilities;
missing future artwork is not represented as finished production content.

The registry supports actual 4K/8K master files. A native-resolution claim
requires sufficient dimensions, explicit non-upscale evidence and approved
review status. Current sources are registered as supplied, without native
4K/8K claims. Large pixel dimensions alone do not prove a native production
origin. The JSON schema, browser core and local validator enforce this model.

The initial R34 pass added nine mobile WebPs totaling 637,220 bytes. The curated pass adds 24 mobile and 24 thumbnail variants; these never increase source counts. The browser selects responsive
variants with real `srcset`/`sizes`, defers off-screen images, loads registry data
only when opened, reuses validated metadata and provides bounded loading/retry.
Full sources and existing delivery files remain unchanged.

## Local production tools

```console
python scripts/studios_assets.py validate
python scripts/studios_assets.py inspect docs/assets/r34-creative-originals/earth-rainforest.png
python scripts/studios_assets.py optimize docs/assets/r34-creative-originals/earth-rainforest.png app/src/main/assets/assets/studios/my-new-mobile.webp --max-width 640 --max-height 640
```

Pillow is pinned in `scripts/requirements-studios.txt`. Optimization is local,
never upscales, refuses existing outputs, preserves source bytes and rejects
path/symlink escapes. Animated images are not flattened automatically. Review
the returned derivative metadata before registering it; the CLI does not silently
rewrite canonical metadata. Full validation reads and decodes actual files;
`--metadata-only` is explicitly not a release certification.

```console
node qa/test_ant_meta_studios.cjs
python qa/test_studios_assets.py
node qa/test_ant_meta_studios_browser.cjs
BROWSER_ENGINE=webkit node qa/test_ant_meta_studios_browser.cjs
```

New generated covers remain pending owner/studio review. Provenance and rights
notes are records, not an independent licensing certification. Future native
masters still need actual source evidence. The three motifs from Handoff 02 are now represented by accepted delivered WebPs ART-071 (leaf shelter), ART-063 (root combat pit) and ART-013 (root library); their original PNG bytes were not supplied.

## Fullscreen viewing and Originals development

The artwork inspector opens real registered delivery images in a viewport-sized dialog. It supports 100–400% viewing zoom, fit/reset, keyboard browsing, drag/pan, two-pointer pinch and swipe, Escape/Close, focus restoration and page-change cleanup. Viewing zoom never changes source-resolution claims. Source-only UI references have no fullscreen image action.

The **Stories & characters** section contains eight newly written, readable fictional treatments and character biographies from the supplied R34 Originals brief. Their working names remain creative candidates. The fictional Polar Pioneers and Island Conquest treatments remain separate from the existing science-led readers with the same titles. Sporeguard's outbreak treatment also remains separate from Sable and Flint's existing Zombie story. Existing chapters, artwork, narration, bookmarks and progress are preserved. The arena action opens real geometry blockouts with existing playable fighters; the eight named fighter candidates are not added to the playable roster.

`ant-meta-originals-worlds.json` is shared, read-only world metadata for Stories and Games. `ant-meta-studios-production.json` holds **100 written standalone illustration plans**, in a separate production queue. They are not artwork inventory: every entry starts `planned`, with no source asset or canonical chapter assignment. The new-source campaign records **24 accepted private-integration compositions, with 76 remaining toward 100**. All **100 planned scene briefs remain planned, with zero completed scene plans**; accepted world art does not automatically complete a scene. Existing protected chapters, previews, UI references, derivatives, contact sheets and rejected work do not satisfy the new-source target. No new image generation was used for this expansion.

Production validation rejects duplicate plans, invented scene mappings, premature chapter assignments and fake approvals. Any future canonical chapter assignment requires editorial reconciliation and a number/title match against the existing storyboards. Review instructions require both duplicate detection and visual review under `R34_ARTWORK_QUALITY_GATE.md`; hashes alone cannot prove visual originality. A missing incoming archive is never represented as received or integrated artwork.

```console
node qa/test_ant_meta_studios_production.cjs
node qa/test_ant_meta_studios_browser.cjs
BROWSER_ENGINE=webkit node qa/test_ant_meta_studios_browser.cjs
```

The production unit check compares candidate crosswalk titles with the existing reader catalog and Zombie storyboards. Browser acceptance also exercises the viewer, all eight readable worlds, planned-source filters/paging, real module navigation and saved reading data. Browser emulation does not certify a physical iPhone or Android device.


## Curated artwork in the fictional worlds

The accepted handoff supplies actual WebP files. Those delivered bytes, dimensions and hashes are verified; source PNG filenames/hashes in the CSV remain claims because the PNG files were not supplied. Every curated master is registered as supplied with unknown upscale history, without a native 4K claim. Acceptance applies to private integration and does not certify public distribution rights.

Twelve world associations use accepted registered sources: underwater Tidewarden; containment-hall, Glassjaw and Experiment Zero title art; desert ruins and portrait cover; outbreak title art and Sporeguard; the imagined Forgotten Queen archive; a fictional aurora crossing; Island title art; and Rivet. Four character compositions appear beside their biographies as static concepts, not playable sprites. Other accepted images remain discoverable in the actual Studios gallery. Environments do not replace collision geometry. No image is forced into an existing chapter or marked as a completed scene illustration.

World figures use real responsive variants, full-art viewing and record-inspection actions. All eight treatments remain fictional and separate from science-led Earth/readers. The 24 accepted-source count is independent from the 100 scene-plan count and excludes all mobile/thumbnail variants, references and protected legacy pages.


## Source-derived chapter coverage

`docs/artwork/chapter-coverage-r35.json` is generated from the actual runtime catalog, current artwork selector, protected manifest and canonical source hashes. The 13 books contain 260 written chapters: 240 verified illustrated first sheets, 20 text-only chapters (the zombie preview) and no registered facing-page sheets. Verified first-sheet coverage is 20/20 for all 12 reader series and Zombie 0/20. Covers and the 24 curated world/gallery compositions do not change those chapter counts.

`docs/artwork/four-book-80-chapter-source-report-r35.json` records all 80 exact current chapter titles, scenes, dialogue and science notes for Jungle, Polar, Island and Legends. This repository-derived report does not claim the separate final archive or its 85 candidate references were received or reconciled. Polar remains boreal woodland seasonal ecology; the new fictional ice-world art is not assigned to its documentary chapters.

```console
node scripts/build_chapter_coverage.cjs
node scripts/build_chapter_coverage.cjs --check
node qa/test_chapter_coverage.cjs
```

The coverage check rejects stale reports, mismatched source hashes and unwired or title-mismatched chapter artwork. It never promotes a cover, production brief, world gallery or unavailable incoming reference into an illustrated chapter.
