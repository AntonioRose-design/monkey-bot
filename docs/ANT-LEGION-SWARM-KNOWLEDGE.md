# Ant Legion: For The Swarm — MonkeyBot Game Knowledge

Built 2026-12-21 from Antonio's live screenshots (media library), MonkeyBot
repo templates/docs, and web research. **Level-agnostic rule (Antonio):**
every nest differs — queen/building levels, VIP, power, resources, layout,
locked/unbuilt buildings. Detect by **label / icon / state**, never by level,
power, resource amount, or assumed building position. Coordinates below are
HUD anchors (fixed UI chrome) or screenshot examples only — building
positions in the nest body vary per nest and must be OCR/template located.

## Screen map

### Nest HUD (home)
- **Top resource strip:** Food, Leaf, Water, Fungi, Diamonds (+). Tapping a
  resource can open purchase/tally surfaces — spend hazard, guard it.
- **Top-left commander block (FORBIDDEN for building/routine taps):** avatar
  portrait + queen level badge + VIP banner + power + stamina bars.
  Tapping avatar (~6.5%, 6.5%) opens **Commander Info**. This is why Train
  Ants "kept clicking commander profile": talent/gear auto-switch prep taps
  the portrait by design, and failure paths stranded the routine there.
- **Left rail:** Build (queue n/n), Research (queue n/n), event icons.
- **Right rail:** event/pack icons, **Gift Center ladybug** (red ladybug,
  Daily Login entry), Hatchery area, anniversary/pack promos. Promo icons
  are monetization — never tap except the ladybug for Daily Login.
- **Nest body:** buildings with name labels + level badges + state icons
  (Zzz = idle, shield = protected, green arrow = upgradeable, red dot =
  claimable/action). Layout/levels vary per nest — OCR the label.
- **Bottom nav (fixed chrome):** Specialized Ant · Quests · **Bag** · Mail ·
  Alliance · More. Red badges = pending claims. Bag is bottom-center;
  Deep Scan must OCR-locate it, never blind-tap (Entrance guard top-right).
- **Chat ticker** above bottom nav: rally announcements, ignore.

### Commander Info (avatar tap)
Tabs Gear / Gene / Cell / Totem / Organ; gear presets Combat/Builder/
Researcher/Trainer; bottom Talent / Commander Info / Commander Boosts /
Alliance Info / Achievement. Only enter deliberately (talent/gear switch,
commander_info routine); always Back out; a failed prep must exit and let
the actual routine continue.

### Buildings (label-detected; levels 1–45, may be locked/unbuilt)
Queen, Entrance (defense, stationed specialized ants — never a routine
target except shield/defense), Research Lab, Evolution Cave, Odyssey,
Fortification, Scout Post, Vault, Healing Pool, Nursery (training batch
size/speed), Rally Ground, Alliance Hall, Hatchery, Daisy/Snail/Peanut/
Katydid/Mechanical Scorpion/Beast Den, Food Depot, Leaf Pile, Juicy Root,
Fungus Farm, Honey Jar, Stash, Merchant, Bazaar, Insect Farm, Dark Cavern,
Adventure, Arena, Soldier Habitat (trained soldiers gather), Mantis.

### Soldier habitats / training
Four soldier families, each trained in its own habitat; habitat level
unlocks higher tiers (T1…); nursery level sets batch size/speed:
- **Melee Soldier Habitat** — durable, high HP/DEF. Counter: Ranged.
- **Ranged Soldier Habitat** — high ATK, fragile. Counter: Haste.
- **Haste Soldier Habitat** — balanced, fast march. Counter: Melee.
- **Mover Habitat** — logistics, high carry, weak combat; gathering/meat wall.
Training flow: nest HUD → building drawer (Build) or OCR habitat label →
habitat panel → Train → tier selector (highest unlocked or chosen tier;
locked tiers greyed — never guess) → Train confirm → queue timer.
Premium speedups/instant = monetization, always blocked. If habitat is
locked/unbuilt or queue full, skip that barracks with a named reason —
do not tap elsewhere. Train Ants options: per-barracks enable + tier,
avoid premium speedups LOCKED on.

### Other routine surfaces
- **Quests:** Daily Quest tab, Go buttons per task, milestone chests.
- **Bag:** inventory, resource boxes, speedups, shields (shield use here /
  More). Resource tally via Bag, not resource strip blind taps.
- **Mail:** System/Alliance/Reports tabs, claim gold only.
- **Alliance:** help, tech donations (free only), tasks, shop, gifts.
- **Gift Center (ladybug):** Login Gift / Login Box claim; already-claimed
  is a verified no-op. Drawer scene can OCR as left_drawer/nest — gift
  evidence outranks resource strip.
- **Specialized Ant:** hatchery/evolution; free hatch only, diamond blocked.
- **More:** settings, commander, shield, events overflow.

## Forbidden taps (all routines)
Commander avatar block (x<20%, y<20%) unless deliberately opening Commander
Info · Entrance launcher (top-right) unless defense routine · pack/promo/
top-up icons · diamond/instant/premium speedup controls · resource-strip
purchase surfaces · any confirm on a monetization prompt (park, don't accept).

## Detection rules
1. Label/icon/state first; level/power/VIP/resources are never identity.
2. Locked/unbuilt/low-level variants: skip with named reason, never guess-tap.
3. Per-nest layout variance: OCR-locate every building; screenshot
   coordinates are examples, not anchors (HUD chrome excepted).
4. Verify destination scene after each tap; misclassification tolerance for
   known variants (gift drawer, quest menu) without weakening spend guards.
5. Failure codes must name the cause — never bare `unknown`.

## Sources
Antonio screenshots 2026-12-20/21 (nest HUD, Commander Info, Train Ants
options); repo `app/automation.py` catalog/building targets;
https://worldwiki.games/games/ant-legion/building/ ·
https://boostroom.com/blog/ant-legion-for-the-swarm-combat-guide-formations-troops-and-battle-tips ·
https://www.levelwinner.com/ant-legion-beginners-guide-tips-tricks-strategies/

---

# Exhaustive mechanics (2026-12-21 research + Antonio screenshots)

Trust tags: **[Verified]** multiple sources · **[Community]** guide/wiki ·
**[Uncertain]** do not encode without live confirmation. Version drift:
older wikis cap Queen/buildings at 40; current data caps at **45**, adds
T13, Mutant soldiers, Divine ants, Formation, Beast Den/Pets. UI text is
source of truth; log unknown items instead of failing.

Terminology: soldier classes are **Melee / Ranged / Haste / Mover** (not
Shooter/Carrier/Guardian/Cultivator — that's a different game). Core
resources **Food, Leaves, Water, Fungi**; Honeydew is a specialized-ant
material, Honey Jar a 1-level financing building.

## Habitat training panel (Antonio screenshots, Mover Habitat 11/45)
The habitat panel IS the training screen:
- Header: habitat name, Unit Counters, "Upgrade X Habitat to unlock higher
  tier", Honor Level, Upgrade, habitat level n/45, CP gain.
- Family icons row (shield/Melee, Ranged, Haste, lightning/Mover) switches
  habitat family in-panel.
- Selected unit: "T4 Mover" + owned count; tier **carousel** below
  (window e.g. T2–T6 or T1–T3; scrolls; **locked tiers greyed with lock
  badge**; selected tier gold-ringed). Configured tier may be off-window —
  swipe carousel, never guess. Antonio config: **T1 all barracks**.
- Quantity **slider** with − / + and `qty /max` (e.g. 22/415 → 415/415;
  max = Nursery batch cap, varies per nest). Resource costs below slider;
  **red cost = insufficient** (have/need, e.g. 2,482/12.4K).
- **Gold "Train Now" + diamond price (bottom-left) = FORBIDDEN, never tap.**
- **Green "Train" + timer (bottom-right) = the only training start.**
- **Auto Use modal** (when shortfall): resource-box grid, Auto Use Total,
  Total Held Resources, checkbox "Resource Boxes are automatically used
  during Auto Use", **Cancel (green, left) / OK (gold, right)**. Handle per
  Train Ants setting `auto_use_bag_resource_boxes`: on = verify checkbox +
  OK; off = Cancel, then affordable quantity or skip with named reason.
- Verify start: training queue/timer/Help surface or panel closed — never
  claim success on tap alone. Queue busy/full, locked/unbuilt habitat,
  insufficient resources = skip that barracks with named reason, continue
  others.
- Quantity policy: max batch when Auto Use on; affordable batch
  (qty × min have/need) when off. Costs scale with quantity and tier.

## Soldier tiers T1–T14 / Mutant
- 4 classes × 14 tiers in current data; top entry labeled **Mutant**
  [Verified]. Guides say T1–T13 + Mutant system [Community] —
  **[Conflicting]** whether Mutant = T14: label what UI shows, never
  synthesize T14 unless displayed. MonkeyBot config accepts T1–T14.
- Unlock gated by **corresponding habitat level**, capped by Queen level.
  **T13 at habitat Lv.40** [Verified patch note]. No reliable public table
  for T1–T12 habitat levels — **[Uncertain] do not hard-code**; read
  highest unlocked + next-tier requirement live per nest.
- Habitats level independently — one class may lag a tier. Nursery level
  is prerequisite for some upgrades; Nursery count/level = batch size/speed.
- Counters: **Melee > Ranged > Haste > Melee**; Mover logistics, weak
  combat. Fortification traps mirror: Cobwebs vs Haste, Acid vs Ranged,
  Brushwood vs Melee.
- Army Scale (Queen + specialized ants + research + Snail) caps march
  size; higher tier > mass low tier for marches; T1 = reserves/gathering.
- Formation system from Queen Lv.28 (Melee default; Ranged/Haste via
  research) [Community].

## Queen
- Core building; **all buildings ≤ Queen level**; Queen up unlocks
  buildings/raises cap. Max 40 old → **45 current** [Verified drift].
- Each Queen upgrade needs named supporting buildings + escalating core
  resources; exact table unpublished — read requirement panel live.
- **Newbie shield expires at Queen Lv.10** [Community] — safety gate:
  warn before Queen 9→10 unshielded/unallied.
- Queen drives specialized-ant max level, Army Scale base, Healing Pool
  cap (shape: Q10 Army 1,000; Q20 20,000; Q30 60,000; Q40 140,000 —
  old-wiki values, verify 41–45 live).
- Gates cited: Alliance Hall Q5, Merchant Q6, Gear & Gene Q8, Daisy Q9,
  Snail Q10/Q12 **[Conflicting]**, 2nd research queue pack after Q12,
  Cell Q16, Beast Den Nest Lv.24, Formation Q28.

## Specialized ants (hatch / evolution / genes)
- **War ants** deploy max 5/march, buff troop type + Army Scale; **Civil
  ants** passive economy bonuses on ownership [Community].
- Rarity Rare/Epic/Mythic/**Divine**; max levels cited 130/210/350/400.
  65 ants in data, stars 2–6 (star ≠ rarity — store both as displayed).
- Personality counter: **Brave > Calm > Rash > Brave** (2×/0.5×); second
  pair Prudent/Crazy **[Uncertain wording]** — separate from soldier
  triangle. Rash ≈ Insane/Crazy in some translations; map OCR synonyms,
  display in-game term.
- Hatchery: Basic/Regal/Superior eggs; free daily hatches; shards from
  Arena Shop/events/pheromone/packs/Omni exchange. 10-roll discount
  **[Uncertain, old guide]** — verify live.
- Level/breakthrough/evolution materials: **Honeydew, Breakthrough Fruit,
  ant-specific Shards**; skills unlock on evolution/star-up. Aid system:
  5 standards, aided copy 5th's level. Cost curves unpublished — read
  cost panel, never assume affordability.
- Evolution Cave: commander **Gear sets Soldier/Builder/Researcher**
  (upgrade material + evolvers), **Genes** 4 slots/part (material, same-
  type genes, Gene Herbs). Later: Cell, Totem, Swarm, Organ, Legacy,
  Guardian Deity, Snail shell/genes, Flora — detect-and-report, don't
  automate blindly. Rally gear stats only when hosting [low trust].

## Research
- Research Lab (45 lv). Branches [Community]: **Economy** (production/
  gathering/storage), **Military** (troop stats, Army Scale, rally,
  healing), **Development** (build/research/train speed+cost, queues).
- Separate trees: Formation, Mutant Soldier Upgrades, Alliance Tech.
  Commander Talents (War/Economy/Balance) ≠ Research Lab.
- 1 queue baseline; 2nd via pack after Q12. No public node table — OCR
  node/level/cost/timer/prereq; priority is user policy, not mechanic.

## Buildings (33 in current data: 22 leveled to 45, 11 single-level)
Leveled: Queen, Entrance (defense station), Nursery (batch/speed,
multiple), Healing Pool (cap; overflow dies, Alliance Pool overflow),
Vault (loot protection cap), Scout Post (attack/scout warnings,
pheromone quests), Research Lab, Evolution Cave, Bazaar (member
transport, cap↑ tax↓), Alliance Hall (help/reinforce, Q5), Rally Ground
(rally cap), Fungus Farm, Food Depot, Leaf Pile, Juicy Root (production,
multiple, halts at storage cap), Melee/Haste/Ranged/Mover Habitats,
Daisy (daily free resources, Q9), Fortification (traps), Snail (interact
EXP/buffs).
Single-level: Honey Jar (financing), Dark Cavern (exploration), Merchant
(ladybug trade/speedups, Q6), Katydid (quiz), Soldier Habitat (trained
soldiers gather — not a class habitat), Stash (info/coords), Hatchery,
Mantis Cave (meat→exchange), Arena, Peanut (visitor watering), Insect
Farm. Newer: Beast Den (Nest 24). Alliance buildings in territory:
Base, depots, Alliance Pool/Post/Vault, Lure Trap.
Rules: cannot demolish; keep one Nursery/resource copy maxed for prereqs;
collect production bubbles regularly.

## Resources & currencies
Food/Leaves/Water/Fungi (produce + gather + bag boxes; sinks buildings/
training/research/healing; Fungi scarcest late). Honeydew (predators/
Arena/events → specialized ants). Diamonds (events/Arena/packs/mines →
speedups/shields/eggs/shop — **MonkeyBot never spends**). Mantis Meat,
Breakthrough Fruit, Shards, Eggs, Gear/Gene materials, Diligent Will,
Mark of Honor, Pollen, Stamina (rally predators), AP (solo predators/
gathering) — caps/regen vary by research/talents, read live.
**Vault:** only above-cap resources lootable; **bag items unlootable until
opened** — never auto-open boxes except immediately before planned spend
(Auto Use modal is that moment).

## Alliance
Help (Alliance Hall) shortens building/healing/research — request
immediately on queue start, speedups after help. Reinforcements cap by
Hall level. Alliance Tech: resource donations → alliance boosts +
Expansion (member cap) + gift growth; contribution points. Alliance Shop
spends contribution, leadership restocks; prices read live. Alliance
Gifts: gift level = chest quality. Territory buildings, alliance tiles
gather faster [Community], Bazaar transport tax (farm→main loses %).
72h membership rule for Lure Trap rewards — may apply elsewhere.

## Events (read panel; calendar rotates, state age matters; reset 00:00 UTC cited)
Global Ace Ant weekly themes: Mon gather, Tue build+research CP, Wed
hunting stamina/AP, Thu Training Master, Fri Improve CP, Sat hatch/
evolution, Sun Ultimate (build/research/train). Pollen Battle (signup/
endorse/battle), Global Stump + Conquest (cross-state PvP, diamond mines,
War Frenzy blocks shield), Predator/Bug Invasion (**shields bypassed**),
Lure Trap (leader, 30min, no stamina loss), Territory War, Food Tussle,
Strike First, Ant Quiz, Divination/Lucky Draw, development/swarm/totem/
legacy events, Ant Kingdom (new-player), Garden Mayhem.
Implication: hold speedups/eggs/boxes for matching scoring day; finishing
queues during event day scores. Thresholds change — encode categories,
read numbers live.

## Shield
Newbie shield to Queen Lv.10. **24h shield item confirmed**; other
durations/prices in search were other games — **[Uncertain] read bag/shop
live, never encode**. War Frenzy after attack/scout blocks shielding up
to 15min. Shields don't protect gathering marches, reinforcements, or
Predator Invasion. **MonkeyBot policy: shielding never paywalled/gated.**

## Gathering / Rally / Arena / Quests
Gathering: world tiles level-scaled; Movers carry most; march queues
start ~2 [Community], ≤5 specialized ants + Army Scale troops; marches
attackable. Rally: Rally Ground cap; predator nests (stamina by level),
enemy nests, Lure Trap, stump; timer 5min–1h cited; rewards Honeydew/
Fruit/materials/gifts. Arena: specialized-led PvP; attempts 10/day old
vs 5 free/day newer **[Conflicting]** — read live; badges→Arena Shop
shards; rank diamonds. Quests: chapter (one-time), daily (points→
milestone chests; tasks span build/research/train/gather/hunt/arena/
hatch/help/donate/quiz/Daisy/Snail/Peanut/Merchant; list varies by Queen
level), pheromone (Scout Post). Daily Must-Dos clover = checklist source.

## Bag items & speedups
Distinguish by OCR/icon, never position: resource boxes (open only for
planned spend, smallest sufficient), speedups building/research/training/
healing/general (save for event day unless rush policy; after alliance
help), % boosts (activate before queue/march; +30% replaces +10%),
shields, eggs (hatch day), specialized/evolution materials, stamina/AP
refills, relocate/recall, VIP points, EXP items. Merchant sells speedups
for resources — check preview before buying; diamond offers blocked.

## Per-nest variance table (detect every session, never assume)
| Dimension | Varies by | MonkeyBot rule |
|---|---|---|
| Queen level / building cap | progression, version (40→45) | read Queen + each building level |
| Habitat levels ×4 | independent upgrades | highest unlocked tier per class live |
| Tier unlocked T1–T14/Mutant | habitat level | carousel labels + greyed-locked; configured tier or skip |
| Batch max (e.g. 415) | Nursery count/level | slider qty/max parse |
| Training cost/time | tier, research, gear, buffs, event | cost row have/need; red = shortfall |
| Resources / Vault cap | production, gathering, loot risk | above-cap = exposed; bag safe |
| Army Scale / march queues | Queen, ants, research, Snail, VIP | read march panel |
| Specialized ants | hatch luck, shards, aid | rarity/star/level as displayed |
| Research / Talents / Gear set | policy choices | OCR node/preset; prep failure non-fatal |
| Shield state/expiry | items, War Frenzy, Queen<10 | read timer; never gate shielding |
| Alliance | membership, tech, shop stock, gifts | read panels; empty shop = report |
| Events | state age, calendar, version | read event panel; category timing |
| Layout | building placement, promos, badges | OCR label/icon/state; HUD chrome anchors only |
| Stamina/AP caps | research/talents/VIP | read bars; reserve floors |

## Detection rules (additions)
6. Train Now / Heal Now / any diamond instant button: exact-label
   forbidden, monetization-blocked; strip its line from screen guard text
   only so it cannot block the adjacent green free button.
7. Greyed/desaturated carousel icon + lock badge = locked tier; coloured
   = unlocked. Selected = gold ring + title "T# Family".
8. Auto Use OK is gold (right), Cancel green (left) — position + exact
   label, not colour alone. Checkbox state verified before OK.
9. Unknown/new UI (Beast Den, Mutant, Divine, Formation): log + report,
   never guess-tap.

## Sources (exhaustive pass)
worldwiki.games Ant Legion buildings/ants/overview (v7.1.203) ·
ant-legion-for-the-swarm.fandom.com Queen/Buildings/Alliance Hall/Nursery ·
ant-legion.fandom.com Global Ace Ant · levelwinner.com beginner guide ·
boostroom.com beginner/combat/progression/resources/best-ants ·
bluestacks.com beginner/economy/tier-list · appgamer.com events/schedule/
ace-ant/conquest/lure-trap/specialized-skills/quiz · community event
guide webador · apkbog 7.1.113 patch notes · Google Play listing.
Low-trust SEO guides mixing other games' terms excluded unless corroborated.

## MonkeyBot encoded mechanics vs gaps (repo audit 2026-12-21)
Encoded: 49 catalog routines + Deep Tally on-demand (50 runnable; duplicate Daily Quest card consolidated 2026-12-25); 36 upgrade targets /
37 building catalog (Mantis Cave catalog-only); T1–T14 per-barracks;
OCR-label/state-first fail-closed free/owned-only guards; shield durations
8h Charged/2h/8h/10h/24h/3d priority (inventory-only, timer-verified);
resource-box cap 3/run; stamina/AP reserves; Bag tally (resources +
Generic/Building/Research/Training/Heal speedups); Auto Use in Heal/Train.
Only Scan Characters + Daily Login provisional Dev Verified — catalog
presence ≠ live proof.
Gaps (labels/options, not mechanics): hunt/rally dispatch blocked; gather
one march; no formation/troop-count/lineup/counter model (counter triangle
above is community guidance — quiz bank asserts no universal triangle, do
not use for decisions until live-verified); research = first visible row,
no tree/prereq/cost model; building sweep no level/prereq/queue model;
specialized ants hatch + red-dot upgrade only; alliance war/territory/
treasury/tech-tree not executed; Bag tally read-only, no box/speedup item
management or vault-exposure model; daily-quest Go = navigation only;
arena fixed 3 free attempts, no opponent/multiplier choice; hard-coded
constants (Odyssey 26/20, hatch 5/1/1, milestones, shop prices, shield
durations) need versioned game-data file. Duplicate quest/login/gift/
shield routines risk divergent guards.
