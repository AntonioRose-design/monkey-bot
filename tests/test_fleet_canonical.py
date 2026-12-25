"""Canonical fleet: 13 LDPlayer9 + 4 phantoms + duplicate running == 13.

Phantoms are the exact rows seen live: [Nox]nox, [Nox]Nox_1, SM G973N and
V2218A (ADB aliases of an LDPlayer slot), plus a duplicate-running copy of
one LDPlayer slot.  Default counts/cards are LDPlayer + managed only;
external Nox/generic ADB appear only when explicitly linked or opted in.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.fleet_canonical import canonical_fleet, is_canonical

CONSOLE = r"C:\LDPlayer\LDPlayer9\ldconsole.exe"


def ld_records(count=13):
    records = []
    for index in range(count):
        running = index == 0
        records.append({
            "discovery_key": f"ldplayer9-{index}",
            "name": f"[LD9] Nest {index}",
            "provider": "LDPlayer",
            "emulator_engine": "LDPlayer",
            "emulator_index": index,
            "adb_port": 5555 if running else None,
            "emulator_state": "running" if running else "stopped",
            "status": "online" if running else "offline",
            "endpoint": "127.0.0.1:5555" if running else None,
            "console_path": CONSOLE,
            "adb_status": "enabled",
            "adb_message": "",
        })
    return records


def phantom_records():
    return [
        {"discovery_key": "nox:nox", "name": "[Nox]nox", "provider": "Nox",
         "emulator_engine": "Nox", "emulator_index": 0, "adb_port": None,
         "emulator_state": "stopped", "status": "offline", "endpoint": None,
         "console_path": r"C:\Program Files (x86)\Nox\bin\NoxConsole.exe",
         "adb_status": "native", "adb_message": ""},
        {"discovery_key": "nox:Nox_1", "name": "[Nox]Nox_1", "provider": "Nox",
         "emulator_engine": "Nox", "emulator_index": 1, "adb_port": None,
         "emulator_state": "stopped", "status": "offline", "endpoint": None,
         "console_path": r"C:\Program Files (x86)\Nox\bin\NoxConsole.exe",
         "adb_status": "native", "adb_message": ""},
        {"discovery_key": "adb:127.0.0.1:5555", "name": "[ADB] SM G973N",
         "provider": "ADB", "emulator_engine": "ADB", "emulator_index": None,
         "adb_port": 5555, "emulator_state": "running", "status": "online",
         "endpoint": "127.0.0.1:5555", "console_path": None,
         "adb_status": "device", "adb_message": ""},
        {"discovery_key": "adb:emulator-5554", "name": "[ADB] V2218A",
         "provider": "ADB", "emulator_engine": "ADB", "emulator_index": None,
         "adb_port": 5555, "emulator_state": "running", "status": "online",
         "endpoint": "emulator-5554", "console_path": None,
         "adb_status": "device", "adb_message": ""},
    ]


def duplicate_running():
    dup = dict(ld_records(1)[0])
    dup["discovery_key"] = f"ldplayer:{CONSOLE.lower()}:0"
    return dup


class CanonicalFleetHelperTests(unittest.TestCase):
    def test_13_ld_plus_4_phantoms_plus_duplicate_running_is_13(self):
        rows = ld_records() + phantom_records() + [duplicate_running()]
        fleet = canonical_fleet(rows)
        self.assertEqual(len(fleet), 13)
        self.assertEqual(
            [row["discovery_key"] for row in fleet],
            [f"ldplayer9-{i}" for i in range(13)])
        self.assertEqual(
            sum(1 for row in fleet if row["emulator_state"] == "running"), 1)

    def test_explicitly_linked_external_and_opt_in(self):
        rows = ld_records(1) + phantom_records()
        linked = canonical_fleet(rows, linked_keys={"nox:nox"})
        self.assertEqual(len(linked), 2)
        flagged = [dict(r, explicitly_linked=True) if r["name"] == "[Nox]nox"
                   else r for r in rows]
        self.assertEqual(len(canonical_fleet(flagged)), 2)
        # Opt-in still dedupes: both ADB aliases are the running LD slot's
        # transport, so only the two Nox rows join the one LD row.
        self.assertEqual(
            len(canonical_fleet(rows, include_external=True)), 3)
        self.assertFalse(is_canonical(phantom_records()[0]))
        self.assertTrue(is_canonical(ld_records(1)[0]))

    def test_managed_guest_counts_and_ld9_ld14_same_port_stay_separate(self):
        managed = {"discovery_key": "monkeyemu:nest-01", "name": "Nest 01",
                   "provider": "MonkeyEmu", "emulator_engine": "MonkeyEmu",
                   "emulator_index": None, "adb_port": 16555,
                   "emulator_state": "stopped", "status": "offline",
                   "endpoint": None, "console_path": "runner.py"}
        ld14 = dict(ld_records(1)[0], discovery_key="ldplayer14-0",
                    name="[LD14] Nest 0",
                    console_path=r"C:\LDPlayer\LDPlayer14\ldconsole.exe",
                    emulator_state="stopped", status="offline",
                    endpoint=None, adb_port=5555)
        ld9 = dict(ld_records(1)[0], emulator_state="stopped",
                   status="offline", endpoint=None)
        self.assertEqual(len(canonical_fleet([managed, ld9, ld14])), 3)


class CanonicalFleetApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.main import app
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def _discover(self, records, scanned=None, query=""):
        with patch("app.main.WINDOWS_ONLY", True), patch(
                "app.main.scan_host_emulators_with_status",
                return_value=(records, scanned or set())):
            return self.client.post(f"/api/instances/discover{query}")

    def test_discovery_counts_cards_and_prunes_stale_phantoms(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True)
        console.write_text("placeholder", encoding="utf-8")
        (console.parent / "vms").mkdir()
        for index in range(13):
            (console.parent / "vms" / f"leidian{index}").mkdir()
        records = ld_records() + phantom_records() + [duplicate_running()]
        for record in records:
            if record["provider"] == "LDPlayer":
                record["console_path"] = str(console)
        # Seed phantoms first via explicit opt-in (the old 17/19-slot DB),
        # then a default discovery must prune them back to 13.
        seeded = self._discover(records, query="?include_external=true")
        self.assertEqual(seeded.status_code, 200, seeded.text)
        self.assertEqual(len(self.client.get("/api/instances").json()), 13)

        result = self._discover(
            records, scanned={str(console.resolve()).casefold()})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["discovered"], 13)
        self.assertEqual(result.json()["counts"]["total"], 13)
        self.assertEqual(result.json()["running"], 1)
        listed = self.client.get("/api/instances").json()
        self.assertEqual(len(listed), 13)
        self.assertTrue(all(r["provider"] == "LDPlayer" for r in listed))
        state = self.client.get("/api/state").json()
        self.assertEqual(state["counts"]["total"], 13)
        self.assertEqual(len(state["instances"]), 13)
        # Pruned, not merely hidden: opt-in view is also 13 now.
        self.assertEqual(len(self.client.get(
            "/api/instances?include_external=true").json()), 13)

    def test_explicitly_linked_nox_survives_default_discovery(self):
        records = ld_records(1) + phantom_records()[:1]
        seeded = self._discover(records, query="?include_external=true")
        self.assertEqual(seeded.status_code, 200, seeded.text)
        external = self.client.get(
            "/api/instances?include_external=true").json()
        nox = next(r for r in external if r["provider"] == "Nox")
        # Linking an account is the explicit link.  Nox row is stopped, so
        # mark it online directly to satisfy the assignment rule.
        from app.database import connect
        with connect() as db:
            db.execute("UPDATE android_instances SET status='online' "
                       "WHERE id=?", (nox["id"],))
        account = self.client.post(
            "/api/accounts", json={"label": "Linked Nox"}).json()
        assigned = self.client.post("/api/assignments", json={
            "account_id": account["id"], "instance_id": nox["id"]})
        self.assertEqual(assigned.status_code, 201, assigned.text)
        result = self._discover(records)
        self.assertEqual(result.json()["discovered"], 2)
        self.assertEqual(
            {r["provider"] for r in self.client.get("/api/instances").json()},
            {"LDPlayer", "Nox"})


class CanonicalFleetCommandTests(unittest.TestCase):
    def test_fleet_status_13_plus_phantoms_plus_duplicate_is_13(self):
        from app.database import connect, initialize_database
        from app.fleet_command import fleet_status
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fleet.sqlite3"
            with patch.dict(os.environ, {"MONKEY_BOT_DB": str(db_path)}):
                initialize_database()
                now = "2026-12-25T11:00:00+00:00"
                rows = ld_records() + phantom_records() + [duplicate_running()]
                with connect() as db:
                    for i, record in enumerate(rows):
                        db.execute(
                            """INSERT INTO android_instances
                               (id,name,provider,emulator_engine,emulator_index,
                                adb_port,endpoint,status,emulator_state,
                                discovery_key,console_path,bot_enabled,
                                created_at,updated_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (f"row-{i}", record["name"], record["provider"],
                             record["emulator_engine"],
                             record["emulator_index"], record["adb_port"],
                             record["endpoint"], record["status"],
                             record["emulator_state"],
                             record["discovery_key"],
                             record["console_path"], 0, now, now))
                with patch(
                        "app.rotation_scheduler.rotation_scheduler.status",
                        return_value={"active": False, "slots": []}), \
                        patch("app.runtime_worker.direct_runtime_manager."
                              "active_instances", return_value=[]):
                    result = fleet_status()
            self.assertEqual(result["counts"]["total"], 13)
            self.assertEqual(len(result["instances"]), 13)
            self.assertTrue(all(
                item["provider"] == "LDPlayer"
                for item in result["instances"]))


if __name__ == "__main__":
    unittest.main()
