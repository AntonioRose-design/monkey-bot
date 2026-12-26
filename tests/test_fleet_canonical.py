"""Canonical fleet: 13 named LDPlayer9 + phantoms/stale/duplicates == 13.

Named-slot truth on Antonio's PC is exactly the LDPlayer9 leidian folders
1, 2, 3, 4, 5, 6, 12, 14, 15, 16, 17, 19, 20.  The 16-count came from
stale rows for deleted slots/installs (3 deleted LDPlayer14 slots) plus
the unnamed base slot and duplicate twins surviving weaker filters.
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

from app.fleet_canonical import (
    canonical_fleet, is_canonical, is_disk_backed, is_named_ldplayer9,
)

TRUTH_INDICES = [1, 2, 3, 4, 5, 6, 12, 14, 15, 16, 17, 19, 20]

CONSOLE = r"C:\LDPlayer\LDPlayer9\ldconsole.exe"


def ld_records(count=13, indices=None):
    records = []
    for index in (indices if indices is not None else range(count)):
        running = index == (indices[0] if indices else 0)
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


    def test_named_slots_truth_16_rows_is_13(self):
        # Exact live shape: 13 named LD9 leidian folders on disk, 3 stale
        # rows for the deleted LDPlayer14 install (whole install gone, so
        # no vms store either), the unnamed base slot, and a renamed
        # duplicate twin of leidian12 under another console path.
        with tempfile.TemporaryDirectory() as folder:
            console = Path(folder) / "LDPlayer9" / "ldconsole.exe"
            console.parent.mkdir(parents=True)
            console.touch()
            for index in TRUTH_INDICES + [0]:
                (console.parent / "vms" / f"leidian{index}").mkdir(parents=True)
            truth = ld_records(indices=TRUTH_INDICES)
            for record in truth:
                record["console_path"] = str(console)
                record["name"] = f"[LD9] Farm {record['emulator_index']}"
            deleted_ld14 = []
            for index in range(3):
                row = dict(truth[index])
                row.update(
                    discovery_key=f"ldplayer14-{index}",
                    name=f"[LD14] Farm {index}",
                    emulator_index=index,
                    console_path=str(Path(folder) / "LDPlayer14"
                                     / "ldconsole.exe"),
                    emulator_state="stopped", status="offline",
                    endpoint=None, adb_port=None)
                deleted_ld14.append(row)
            base = dict(truth[0], discovery_key="ldplayer9-0",
                        name="[LD9] LDPlayer", emulator_index=0,
                        emulator_state="stopped", status="offline",
                        endpoint=None, adb_port=None)
            twin = dict(truth[6], discovery_key="ldplayer:legacy:12",
                        name="[LD9] Renamed Farm",
                        console_path=str(Path(folder) / "moved" / "LDPlayer9"
                                         / "dnconsole.exe"),
                        emulator_state="stopped", status="offline",
                        endpoint=None, adb_port=None)
            (Path(twin["console_path"]).parent / "vms"
             / "leidian12").mkdir(parents=True)
            rows = truth + deleted_ld14 + [base, twin]
            self.assertEqual(len(rows), 18)
            fleet = canonical_fleet(rows, disk_truth=True)
            self.assertEqual(len(fleet), 13)
            self.assertEqual([r["emulator_index"] for r in fleet],
                             TRUTH_INDICES)
            self.assertTrue(all(is_named_ldplayer9(r) for r in fleet))
            self.assertFalse(any(is_disk_backed(r) for r in deleted_ld14))
            self.assertFalse(is_named_ldplayer9(base))
            self.assertFalse(is_named_ldplayer9(deleted_ld14[0]))
            # The renamed twin collapses even without disk truth.
            self.assertEqual(len(canonical_fleet(truth + [twin])), 13)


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
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True)
        console.touch()
        (console.parent / "vms" / "leidian0").mkdir(parents=True)
        records = ld_records(1) + phantom_records()[:1]
        records[0]["console_path"] = str(console)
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


    def test_named_slots_16_seeded_rows_is_13_on_every_surface(self):
        from app.database import connect
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True)
        console.touch()
        for index in TRUTH_INDICES:
            (console.parent / "vms" / f"leidian{index}").mkdir(parents=True)
        truth = ld_records(indices=TRUTH_INDICES)
        for record in truth:
            record["console_path"] = str(console)
            record["name"] = f"[LD9] Farm {record['emulator_index']}"
        stale = []
        for index in range(3):  # deleted LDPlayer14 install: no folders
            row = dict(truth[index])
            row.update(discovery_key=f"ldplayer14-{index}",
                       name=f"[LD14] Farm {index}", emulator_index=index,
                       console_path=str(self.root / "LDPlayer14"
                                        / "ldconsole.exe"),
                       emulator_state="stopped", status="offline",
                       endpoint=None, adb_port=None)
            stale.append(row)
        now = "2026-12-25T22:36:00+00:00"
        with connect() as db:
            for i, record in enumerate(truth + stale):
                db.execute(
                    """INSERT INTO android_instances
                       (id,name,provider,emulator_engine,emulator_index,
                        adb_port,endpoint,status,emulator_state,
                        discovery_key,console_path,bot_enabled,
                        created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (f"row-{i}", record["name"], record["provider"],
                     record["emulator_engine"], record["emulator_index"],
                     record["adb_port"], record["endpoint"],
                     record["status"], record["emulator_state"],
                     record["discovery_key"], record["console_path"],
                     0, now, now))
        listed = self.client.get("/api/instances").json()
        self.assertEqual(len(listed), 13)
        self.assertEqual([r["emulator_index"] for r in listed],
                         TRUTH_INDICES)
        self.assertTrue(all(r["named_ldplayer9"] for r in listed))
        state = self.client.get("/api/state").json()
        self.assertEqual(state["counts"]["total"], 13)
        self.assertEqual(state["counts"]["named_ldplayer9"], 13)
        self.assertEqual(len(state["instances"]), 13)
        with patch("app.rotation_scheduler.rotation_scheduler.status",
                   return_value={"active": False, "slots": []}), \
                patch("app.runtime_worker.direct_runtime_manager."
                      "active_instances", return_value=[]):
            fleet = self.client.get("/api/fleet/status").json()
        self.assertEqual(fleet["counts"]["total"], 13)
        self.assertEqual(fleet["counts"]["named_ldplayer9"], 13)
        self.assertEqual(len(fleet["instances"]), 13)

    def test_discovery_deletes_duplicate_twin_row_from_db(self):
        from app.database import connect
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True)
        console.touch()
        for index in TRUTH_INDICES:
            (console.parent / "vms" / f"leidian{index}").mkdir(parents=True)
        records = ld_records(indices=TRUTH_INDICES)
        for record in records:
            record["console_path"] = str(console)
            record["name"] = f"[LD9] Farm {record['emulator_index']}"
        result = self._discover(
            records, scanned={str(console.resolve()).casefold()})
        self.assertEqual(result.json()["discovered"], 13, result.text)
        # A renamed legacy-key twin of leidian12 lands in the DB (old build).
        now = "2026-12-25T22:36:00+00:00"
        with connect() as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,provider,emulator_engine,emulator_index,status,
                    emulator_state,discovery_key,console_path,bot_enabled,
                    created_at,updated_at)
                   VALUES('twin','[LD9] Renamed Farm','LDPlayer','LDPlayer',
                          12,'offline','stopped','ldplayer:legacy:12',?,
                          0,?,?)""", (str(console), now, now))
        result = self._discover(
            records, scanned={str(console.resolve()).casefold()})
        self.assertEqual(result.json()["discovered"], 13, result.text)
        with connect() as db:
            remaining = db.execute(
                "SELECT COUNT(*) FROM android_instances "
                "WHERE discovery_key IS NOT NULL").fetchone()[0]
        self.assertEqual(remaining, 13)


class CanonicalFleetCommandTests(unittest.TestCase):
    def test_fleet_status_13_plus_phantoms_plus_duplicate_is_13(self):
        from app.database import connect, initialize_database
        from app.fleet_command import fleet_status
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fleet.sqlite3"
            console = Path(tmp) / "LDPlayer9" / "ldconsole.exe"
            console.parent.mkdir(parents=True)
            console.touch()
            for index in range(13):
                (console.parent / "vms" / f"leidian{index}").mkdir(
                    parents=True)
            with patch.dict(os.environ, {"MONKEY_BOT_DB": str(db_path)}):
                initialize_database()
                now = "2026-12-25T11:00:00+00:00"
                rows = ld_records() + phantom_records() + [duplicate_running()]
                for record in rows:
                    if record["provider"] == "LDPlayer":
                        record["console_path"] = str(console)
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
            self.assertEqual(result["counts"]["named_ldplayer9"], 13)
            self.assertEqual(len(result["instances"]), 13)
            self.assertTrue(all(
                item["provider"] == "LDPlayer"
                for item in result["instances"]))


if __name__ == "__main__":
    unittest.main()
