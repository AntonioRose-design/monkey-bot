import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import test from "node:test";

// Execution-path render test for the Monkey MultiPlayer redesign: extract the
// pure card-rendering block the page actually runs and render Antonio's
// screenshot shape (0 Monkey instances, 45 discovered LDPlayer nests stopped).
const html = readFileSync(new URL("../app/static/multiplayer.html", import.meta.url), "utf8");
const match = html.match(/\/\* MP-RENDER-BEGIN[\s\S]*?\/\* MP-RENDER-END \*\//);
assert.ok(match, "multiplayer.html must define the MP-RENDER block");
const { mpSectionsHtml, mpExternalCard, mpManagedCard, mpInGame, mpStatusLabel, mpInGameSummary } = runInNewContext(
  `${match[0]}\n({ mpSectionsHtml, mpExternalCard, mpManagedCard, mpInGame, mpStatusLabel, mpInGameSummary })`,
);

function antonioScreenshotShape() {
  return Array.from({ length: 45 }, (_, i) => ({
    id: `ld-${i}`,
    name: i === 0 ? "KingOfBeards" : `Nest ${i + 1}`,
    provider: "LDPlayer",
    emulator_engine: "LDPlayer",
    emulator_index: i,
    emulator_state: "stopped",
    status: "offline",
    adb_status: "unknown",
    endpoint: null,
    adb_port: 5555 + i * 2,
    bot_enabled: false,
    can_launch: true,
    _group: "External",
  }));
}

test("45 stopped discovered LDPlayer nests each get a Start / Open button", () => {
  const out = mpSectionsHtml([], antonioScreenshotShape(), {
    selected: new Set(),
    managedTotal: 0,
    externalTotal: 45,
  });
  assert.equal((out.match(/data-action="launch"/g) || []).length, 45);
  assert.equal((out.match(/▶ Start \/ Open/g) || []).length, 45);
  assert.match(out, /Discovered on this PC/);
  assert.match(out, /45 nest\(s\) found/);
  assert.match(out, /LDPlayer · Discovered/);
  assert.match(out, />Stopped</);
});

test("honest empty state for Your instances, and no View only anywhere", () => {
  const out = mpSectionsHtml([], antonioScreenshotShape(), { managedTotal: 0, externalTotal: 45 });
  assert.match(out, /No Monkey instances yet/);
  assert.match(out, /Create your first/);
  assert.doesNotMatch(out, /View only/i);
  assert.doesNotMatch(html, /View only/i);
  assert.doesNotMatch(html, /visionTag/);
});

test("running launchable external gets Open; non-launchable gets honest why-not", () => {
  const running = mpExternalCard({
    id: "ld-9", name: "Up", provider: "LDPlayer", emulator_state: "running",
    status: "online", can_launch: true, bot_enabled: false, _group: "External",
  });
  assert.match(running, /▶ Open</);
  assert.match(running, /data-action="launch"/);
  assert.match(running, /Start Farm/);

  const blocked = mpExternalCard({
    id: "adb-1", name: "Phone", provider: "ADB", emulator_state: "stopped",
    status: "offline", can_launch: false,
    launch_reason: "No manager window for this device.", _group: "External",
  });
  assert.match(blocked, /disabled/);
  assert.match(blocked, /No manager window for this device\./);
  assert.doesNotMatch(blocked, /data-action="launch"/);

  const fallback = mpExternalCard({
    id: "ld-2", name: "Lost", provider: "LDPlayer", emulator_state: "stopped",
    status: "offline", can_launch: false, _group: "External",
  });
  assert.match(fallback, /could not find the LDPlayer manager/);
});

test("managed cards: Start/Open, Open+Stop, Clone and Delete; labels need evidence", () => {
  const stopped = mpManagedCard(
    { id: "m1", name: "Mine", running: false, group: "Mains", adb_port: 5601 }, new Set());
  assert.match(stopped, /data-action="start"/);
  assert.match(stopped, /▶ Start \/ Open/);
  assert.match(stopped, /data-action="clone"/);
  assert.match(stopped, /data-action="delete"/);
  assert.match(stopped, /data-fleet-select="m1"/);
  assert.match(stopped, /Telemetry not reported/);

  const running = mpManagedCard(
    { id: "m2", name: "Live", running: true, state_label: "In game", group: "Mains" }, new Set(["m2"]));
  assert.match(running, /data-action="player"/);
  assert.match(running, /▶ Open</);
  assert.match(running, /data-action="stop"/);
  // A bare "In game" label is not foreground evidence: never faked.
  assert.match(running, />Running · game not verified</);
  assert.doesNotMatch(running, />In game</);
  assert.match(running, /checked/);
  const verified = mpManagedCard(
    { id: "m3", name: "Live", running: true, game_foreground_verified: true, group: "Mains" }, new Set());
  assert.match(verified, />In game · verified</);
});

test("page wires launch, delete refusal, and create preflight to the backend contract", () => {
  assert.match(html, /api\/instances\/'\+encodeURIComponent\(id\)\+'\/launch/);
  assert.match(html, /'DELETE'/);
  assert.match(html, /Stop it first/);
  assert.match(html, /Run 1-Click Auto-Setup first/);
  assert.match(html, /error\.status===409/);
  assert.match(html, /nextStep/);
  assert.match(html, /data-create-instance/);
  assert.match(html, /#0d0618/);
  assert.match(html, /data:image\/webp;base64,/);
});

test("canonical host fleet: 13 LDPlayer9 + 4 phantoms + duplicate running = 13", () => {
  const isRunning = html.match(/function mpIsRunning[\s\S]*?\n \}/);
  const canonical = html.match(/function canonicalHost[\s\S]*?\n \}\n/);
  assert.ok(isRunning && canonical, "canonicalHost must exist");
  const { canonicalHost } = runInNewContext(
    `${isRunning[0]}\n${canonical[0]}\n({ canonicalHost })`);
  const ld = Array.from({ length: 13 }, (_, i) => ({
    id: `ld-${i}`, name: `[LD9] Nest ${i}`, provider: "LDPlayer",
    emulator_engine: "LDPlayer", emulator_index: i,
    discovery_key: `ldplayer9-${i}`,
    ldconsole_path: "C:\\\\LDPlayer\\\\LDPlayer9\\\\ldconsole.exe",
    emulator_state: i === 0 ? "running" : "stopped",
    status: i === 0 ? "online" : "offline",
    endpoint: i === 0 ? "127.0.0.1:5555" : null,
    adb_port: i === 0 ? 5555 : null, bot_enabled: false,
  }));
  const phantoms = [
    { id: "nox-0", name: "[Nox]nox", provider: "Nox", emulator_engine: "Nox",
      emulator_index: 0, discovery_key: "nox:nox" },
    { id: "nox-1", name: "[Nox]Nox_1", provider: "Nox", emulator_engine: "Nox",
      emulator_index: 1, discovery_key: "nox:Nox_1" },
    { id: "adb-0", name: "[ADB] SM G973N", provider: "ADB",
      emulator_engine: "ADB", discovery_key: "adb:127.0.0.1:5555",
      endpoint: "127.0.0.1:5555", adb_port: 5555, emulator_state: "running" },
    { id: "adb-1", name: "[ADB] V2218A", provider: "ADB",
      emulator_engine: "ADB", discovery_key: "adb:emulator-5554",
      endpoint: "emulator-5554", adb_port: 5555, emulator_state: "running" },
  ];
  const dup = { ...ld[0], id: "ld-dup",
    discovery_key: "ldplayer:c:\\\\ldplayer\\\\ldplayer9\\\\ldconsole.exe:0" };
  const fleet = canonicalHost([...ld, ...phantoms, dup], new Set());
  assert.equal(fleet.length, 13);
  assert.ok(fleet.every((row) => row.provider === "LDPlayer"));
  const linked = canonicalHost(
    [...ld, { ...phantoms[0], explicitly_linked: true }], new Set());
  assert.equal(linked.length, 14);
});

// --- Account select prompt (startup, LD MultiPlayer-style) ---
const acct = runInNewContext(
  `${match[0]}\n({ mpAccountFleet, mpAccountRowsHtml, mpSelectedAccounts, mpStartSelectedAccounts, mpAccountName })`,
);

function fleet13PlusNoise() {
  const named = Array.from({ length: 13 }, (_, i) => ({
    id: `ld-${i + 1}`, name: `[LD9] Nest ${i + 1}`, provider: "LDPlayer",
    emulator_engine: "LDPlayer", emulator_index: i + 1,
    discovery_key: `ldplayer9-${i + 1}`,
    ldconsole_path: "C:\\LDPlayer\\LDPlayer9\\ldconsole.exe",
    emulator_state: i === 0 ? "running" : "stopped",
    status: i === 0 ? "online" : "offline", bot_enabled: i === 0,
  }));
  const noise = [
    { id: "base", name: "[LD9] LDPlayer", provider: "LDPlayer",
      emulator_engine: "LDPlayer", emulator_index: 0,
      discovery_key: "ldplayer9-0",
      ldconsole_path: "C:\\LDPlayer\\LDPlayer9\\ldconsole.exe",
      emulator_state: "stopped", status: "offline" },
    { id: "nox-0", name: "[Nox]nox", provider: "Nox", emulator_engine: "Nox",
      emulator_index: 0, discovery_key: "nox:nox" },
    { id: "nox-1", name: "[Nox]Nox_1", provider: "Nox", emulator_engine: "Nox",
      emulator_index: 1, discovery_key: "nox:Nox_1" },
    { id: "adb-0", name: "[ADB] SM G973N", provider: "ADB",
      emulator_engine: "ADB", discovery_key: "adb:127.0.0.1:5555",
      endpoint: "127.0.0.1:5555", emulator_state: "running" },
    { id: "adb-1", name: "[ADB] V2218A", provider: "ADB",
      emulator_engine: "ADB", discovery_key: "adb:emulator-5554",
      emulator_state: "running" },
    { id: "emu-1", name: "MonkeyEmu-01", provider: "MonkeyEmu",
      emulator_engine: "MonkeyEmu", discovery_key: "monkeyemu:nest-01",
      emulator_state: "stopped", status: "offline" },
    { id: "ld14", name: "[LD14] Farm", provider: "LDPlayer",
      emulator_engine: "LDPlayer", emulator_index: 3,
      discovery_key: "ldplayer14-3",
      ldconsole_path: "C:\\LDPlayer\\LDPlayer14\\ldconsole.exe" },
  ];
  return [...noise, ...named, { ...named[2], id: "ld-dup" }];
}

test("account fleet: 13 named LDPlayer9 only, base/phantoms/MonkeyEmu excluded", () => {
  const fleet = acct.mpAccountFleet(fleet13PlusNoise());
  assert.equal(fleet.length, 13);
  assert.deepEqual(
    [...fleet.map((row) => row.discovery_key)],
    Array.from({ length: 13 }, (_, i) => `ldplayer9-${i + 1}`));
  assert.ok(fleet.every((row) => !/Nox|SM G973N|V2218A|MonkeyEmu|LD14/.test(row.name)));
});

test("account rows: checkbox state and running state are shown", () => {
  const out = acct.mpAccountRowsHtml(fleet13PlusNoise(), new Set(["ld-2", "ld-3"]));
  assert.equal((out.match(/data-account-select=/g) || []).length, 13);
  assert.equal((out.match(/ checked>/g) || []).length, 2);
  assert.match(out, /data-account-select="ld-2"[^>]* checked>/);
  assert.doesNotMatch(out, /data-account-select="ld-4"[^>]* checked>/);
  assert.match(out, /Nest 1/);
  assert.match(out, /acct-pill on[^>]*><i class="dot"><\/i>Running · game not verified/);
  assert.match(out, />Stopped</);
  assert.doesNotMatch(out, /SM G973N|MonkeyEmu-01|\[LD9\] LDPlayer/);
  const empty = acct.mpAccountRowsHtml([], new Set());
  assert.match(empty, /No named LDPlayer9 nests found yet/);
});

test("select all / none drive the selected set the page renders", () => {
  const rows = fleet13PlusNoise();
  const all = new Set(acct.mpAccountFleet(rows).map((row) => String(row.id)));
  assert.equal(acct.mpSelectedAccounts(rows, all).length, 13);
  assert.equal((acct.mpAccountRowsHtml(rows, all).match(/ checked>/g) || []).length, 13);
  const none = new Set();
  assert.equal(acct.mpSelectedAccounts(rows, none).length, 0);
  assert.equal((acct.mpAccountRowsHtml(rows, none).match(/ checked>/g) || []).length, 0);
});

test("start selected launches only checked stopped nests, reports running/failed", async () => {
  const rows = fleet13PlusNoise();
  const launched = [];
  const progress = [];
  const result = await acct.mpStartSelectedAccounts(
    rows, new Set(["ld-1", "ld-2", "ld-3", "base", "emu-1"]),
    async (item) => {
      launched.push(item.id);
      if (item.id === "ld-3") throw new Error("manager not found");
    },
    { onProgress: (item, state) => progress.push(`${item.id}:${state}`) });
  // ld-1 already running: never relaunched. base/MonkeyEmu not in fleet.
  assert.deepEqual(launched, ["ld-2", "ld-3"]);
  assert.deepEqual([...result.started.map((row) => row.id)], ["ld-2"]);
  assert.deepEqual([...result.alreadyRunning.map((row) => row.id)], ["ld-1"]);
  assert.equal(result.failed.length, 1);
  assert.equal(result.failed[0].item.id, "ld-3");
  assert.match(result.failed[0].message, /manager not found/);
  assert.deepEqual(progress, [
    "ld-1:running", "ld-2:starting", "ld-2:started",
    "ld-3:starting", "ld-3:failed",
  ]);
  const none = await acct.mpStartSelectedAccounts(rows, new Set(), async () => {
    throw new Error("must not launch");
  });
  assert.equal(none.targets.length, 0);
});

test("startup prompt is wired: open on load, Start Selected, skip, reopen", () => {
  assert.match(html, /id="accountSelect" class="acct-select is-open"/);
  assert.match(html, /Choose <em>accounts<\/em> to start/);
  assert.match(html, /id="acctSelectAll" disabled>Select all</);
  assert.match(html, /id="acctSelectNone" disabled>Select none</);
  assert.match(html, /id="acctStart" disabled>▶ Start Selected</);
  assert.match(html, /id="acctSkip">Open deck without starting</);
  assert.match(html, /id="openAccountSelect"/);
  assert.match(html, /mpStartSelectedAccounts\(hostInstances,selectedAccounts/);
  assert.match(html, /api\/instances\/'\+encodeURIComponent\(item\.id\)\+'\/launch/);
  assert.doesNotMatch(html, /pro-instance/);
});

test("offline selector: retry inside prompt, no dev jargon", () => {
  assert.match(html, /id="acctRetry"/);
  assert.match(html, /MonkeyBot is not running on this PC yet/);
  assert.doesNotMatch(html, /ENGINE ERROR|LOCAL ENGINE|health check|local MonkeyBot engine/);
});

test("in-game truth: running alone never counts, foreground proof does", () => {
  const ozShape = { id: "ld-oz", name: "[LD9] Beard of Oz", provider: "LDPlayer",
    emulator_engine: "LDPlayer", emulator_index: 1, discovery_key: "ldplayer9-1",
    ldconsole_path: "C:\\LDPlayer\\LDPlayer9\\ldconsole.exe",
    emulator_state: "running", status: "online", state_label: "Running" };
  assert.equal(mpInGame(ozShape, "external"), false);
  assert.equal(mpStatusLabel(ozShape, "external"), "Running · game not verified");
  assert.equal(mpInGameSummary(1, 0),
    "1 running — game not verified; running alone is not counted as in game");
  // Labels and truthy strings are not evidence either.
  assert.equal(mpInGame({ ...ozShape, state_label: "In game" }, "external"), false);
  assert.equal(mpInGame({ ...ozShape, game_foreground_verified: "yes" }, "external"), false);
  assert.equal(mpInGame({ ...ozShape, in_game: 1 }, "external"), false);
  // Real foreground proof counts, and only while running.
  assert.equal(mpInGame({ ...ozShape, game_foreground_verified: true }, "external"), true);
  assert.equal(mpStatusLabel({ ...ozShape, game_foreground_verified: true }, "external"),
    "In game · verified");
  assert.equal(mpInGame({ ...ozShape, emulator_state: "stopped", status: "offline",
    game_foreground_verified: true }, "external"), false);
  assert.equal(mpStatusLabel({ ...ozShape, emulator_state: "stopped", status: "offline",
    state_label: "In game", game_foreground_verified: true }, "external"), "Stopped");
  assert.equal(mpInGameSummary(2, 1),
    "1 nest(s) with Ant Legion verified open · 1 running, game not verified");
  assert.equal(mpInGameSummary(0, 0), "No nests running yet — start a nest to begin");
  assert.match(html, /VERIFIED IN GAME/);
  assert.match(html, /id="acctInGame"/);
  assert.match(html, /running alone does not count/);
  assert.doesNotMatch(html, /Ant Legion not verified open yet/);
});

test("account names stay fully readable: wrap, never ellipsis-truncate", () => {
  // Exact identity must be readable character by character (near-identical
  // names are different accounts), so name/meta surfaces wrap instead of
  // clipping to "TheGreatB…" / "Beard'sFro…".
  for (const cls of ["mp-name", "acct-name", "acct-meta"]) {
    const rule = html.match(new RegExp(`\\.${cls}\\{[^}]*\\}`));
    assert.ok(rule, `.${cls} rule must exist`);
    assert.match(rule[0], /overflow-wrap:anywhere/);
    assert.doesNotMatch(rule[0], /white-space:nowrap|text-overflow:ellipsis|overflow:hidden/);
  }
  assert.doesNotMatch(html, /text-overflow:ellipsis/);
  // Wrapped rows grow instead of clipping: auto row sizing, not fixed 1fr.
  assert.match(html, /\.acct-list\{[^}]*grid-auto-rows:minmax\(72px,auto\)/);
  const base = {
    provider: "LDPlayer", emulator_engine: "LDPlayer",
    ldconsole_path: "C:\\LDPlayer\\LDPlayer9\\ldconsole.exe",
    emulator_state: "running", status: "online",
  };
  const rows = acct.mpAccountRowsHtml([
    { ...base, id: "ld-1", name: "[LD9] TheGreatBeardOfOz", emulator_index: 1, discovery_key: "ldplayer9-1" },
    { ...base, id: "ld-2", name: "[LD9] Beard'sFrostyNutSack", emulator_index: 2, discovery_key: "ldplayer9-2" },
    { ...base, id: "ld-3", name: "[LD9] Beard'sFrostyNutSackk", emulator_index: 3, discovery_key: "ldplayer9-3" },
  ], new Set());
  // Full exact names render as text; the extra-letter twin stays distinct.
  assert.match(rows, /class="acct-name" title="\[LD9\] TheGreatBeardOfOz">TheGreatBeardOfOz<\/span>/);
  assert.match(rows, />Beard&#39;sFrostyNutSack<\/span>/);
  assert.match(rows, />Beard&#39;sFrostyNutSackk<\/span>/);
  assert.doesNotMatch(rows, /…<\/span>/);
  // Cards carry the full name too, not a clipped label.
  const card = mpExternalCard({
    id: "ld-9", name: "Beard'sFrostyNutSack", provider: "LDPlayer",
    emulator_state: "stopped", status: "offline", can_launch: true, _group: "External",
  });
  assert.match(card, /class="mp-name"[^>]*>Beard&#39;sFrostyNutSack<\/div>/);
});
