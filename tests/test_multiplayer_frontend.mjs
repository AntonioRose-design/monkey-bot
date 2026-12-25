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
const { mpSectionsHtml, mpExternalCard, mpManagedCard } = runInNewContext(
  `${match[0]}\n({ mpSectionsHtml, mpExternalCard, mpManagedCard })`,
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

test("managed cards: Start/Open, Open+Stop, Clone and Delete; state_label wins", () => {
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
  assert.match(running, />In game</);
  assert.match(running, /checked/);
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
