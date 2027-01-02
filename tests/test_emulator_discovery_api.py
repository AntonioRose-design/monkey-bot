import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app


class EmulatorDiscoveryApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def _ld_record(self, console):
        # Scanner invariant: a discovered LDPlayer slot has its
        # vms/leidian<N> folder on disk (disk truth).
        (Path(console).parent / "vms" / "leidian0").mkdir(
            parents=True, exist_ok=True)
        return {
            "discovery_key": "ldplayer:test:0",
            "name": "Main Nest",
            "provider": "LDPlayer",
            "emulator_engine": "LDPlayer",
            "emulator_index": 0,
            "adb_port": 5555,
            "emulator_state": "stopped",
            "status": "offline",
            "endpoint": None,
            "console_path": str(console),
            "adb_status": "enabled",
            "adb_message": "LDPlayer local ADB connection is enabled.",
        }

    def test_discover_registers_idempotently_and_hides_console_path(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([record], {str(console.resolve()).lower()}),
        ):
            first = self.client.post("/api/instances/discover")
            second = self.client.post("/api/instances/discover")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["discovered"], 1)
        self.assertEqual(second.json()["discovered"], 1)
        self.assertEqual(len(self.client.get("/api/instances").json()), 1)
        listed = self.client.get("/api/instances").json()[0]
        self.assertEqual(listed["emulator_index"], 0)
        self.assertEqual(listed["adb_port"], 5555)
        self.assertEqual(listed["emulator_state"], "stopped")
        self.assertTrue(listed["can_launch"])
        self.assertNotIn("console_path", listed)
        self.assertEqual(listed["ldconsole_path"], str(console))

    def test_discovery_removes_persisted_adb_aliases_for_managed_ldplayer_ports(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        managed = {
            **self._ld_record(console),
            "discovery_key": "ldplayer9-0",
            "name": "[LD9] Main Nest",
            "emulator_index": 0,
        }
        adb_aliases = [
            {
                "discovery_key": "adb:127.0.0.1:5555", "name": "[ADB] SM G973N",
                "provider": "ADB", "emulator_engine": "ADB", "emulator_index": None,
                "adb_port": 5555, "emulator_state": "running", "status": "online",
                "endpoint": "127.0.0.1:5555", "console_path": None,
                "adb_status": "device", "adb_message": "Unmanaged ADB row",
            },
            {
                "discovery_key": "adb:emulator-5554", "name": "[ADB] V2218A",
                "provider": "ADB", "emulator_engine": "ADB", "emulator_index": None,
                "adb_port": 5555, "emulator_state": "running", "status": "online",
                "endpoint": "emulator-5554", "console_path": None,
                "adb_status": "device", "adb_message": "Unmanaged ADB alias",
            },
        ]
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=(adb_aliases, set()),
        ):
            seeded = self.client.post(
                "/api/instances/discover?include_external=true")
        self.assertEqual(seeded.status_code, 200)
        self.assertEqual(seeded.json()["discovered"], 1)  # aliases dedupe to one transport
        self.assertEqual(len(self.client.get("/api/instances").json()), 0)
        self.assertEqual(len(self.client.get(
            "/api/instances?include_external=true").json()), 1)
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([managed], {str(console.resolve()).casefold()}),
        ):
            refreshed = self.client.post("/api/instances/discover")
        self.assertEqual(refreshed.status_code, 200)
        visible = self.client.get("/api/instances").json()
        self.assertEqual([row["name"] for row in visible], ["[LD9] Main Nest"])

    def test_launch_calls_only_the_discovered_ldplayer_console(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([record], {str(console.resolve()).lower()}),
        ):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        with patch("app.main.launch_emulator_instance") as launch, \
             patch("app.main.launch_ant_legion_for_emulator", return_value={
                 "serial": "127.0.0.1:5555", "package": "com.global.antgame", "launched": True,
             }) as open_game:
            response = self.client.post(f"/api/instances/{instance_id}/launch")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["launch_requested"])
        self.assertTrue(response.json()["game_launch_requested"])
        self.assertEqual(response.json()["stabilization_seconds"], 5)
        launch.assert_called_once_with(
            provider="LDPlayer", launcher_path=str(console), emulator_index=0,
            discovery_key="ldplayer:test:0",
        )
        open_game.assert_called_once()
        updated = self.client.get("/api/instances").json()[0]
        self.assertEqual(updated["status"], "online")
        self.assertEqual(updated["emulator_state"], "running")
        logs = self.client.get("/api/logs?instance_id="+instance_id).json()
        self.assertTrue(any(entry["routine"]=="Emulator Launch" for entry in logs))
        self.assertTrue(any(entry["routine"]=="Ant Legion Launch" for entry in logs))

    def test_discovery_migrates_legacy_path_key_without_duplicate_row(self):
        console = self.root / "LDPlayer14" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        legacy = self._ld_record(console)
        legacy["discovery_key"] = f"ldplayer:{str(console).lower()}:0"
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([legacy], {str(console.resolve()).lower()}),
        ):
            first = self.client.post("/api/instances/discover")
        self.assertEqual(first.status_code, 200)
        migrated = {**legacy, "discovery_key": "ldplayer14-0", "name": "[LD14] Main Nest"}
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([migrated], {str(console.resolve()).lower()}),
        ):
            second = self.client.post("/api/instances/discover")
        self.assertEqual(second.status_code, 200)
        instances = self.client.get("/api/instances").json()
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0]["name"], "[LD14] Main Nest")
        self.assertEqual(instances[0]["ldconsole_path"], str(console))

    def test_launch_routes_to_the_exact_owning_installation_console(self):
        console14 = self.root / "LDPlayer14" / "ldconsole.exe"
        console9 = self.root / "LDPlayer9" / "ldconsole.exe"
        console14.parent.mkdir()
        console9.parent.mkdir()
        console14.write_text("LD14", encoding="utf-8")
        console9.write_text("LD9", encoding="utf-8")
        records = [
            {
                **self._ld_record(console14),
                "discovery_key": "ldplayer14-0",
                "name": "[LD14] Beardous",
                "emulator_index": 0,
            },
            {
                **self._ld_record(console9),
                "discovery_key": "ldplayer9-0",
                "name": "[LD9] Farm",
                "emulator_index": 0,
            },
        ]
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=(records, {str(console14.resolve()).lower(), str(console9.resolve()).lower()}),
        ):
            discovered = self.client.post("/api/instances/discover").json()
        self.assertEqual(discovered["discovered"], 2)
        instances = self.client.get("/api/instances").json()
        second = next(item for item in instances if item["name"] == "[LD9] Farm")
        self.assertEqual(second["ldconsole_path"], str(console9))
        with patch("app.main.launch_emulator_instance") as launch, \
             patch("app.main.launch_ant_legion_for_emulator", return_value={
                 "serial": "127.0.0.1:5557", "package": "com.global.antgame", "launched": True,
             }):
            response = self.client.post(f"/api/instances/{second['id']}/launch")
        self.assertEqual(response.status_code, 200)
        launch.assert_called_once_with(
            provider="LDPlayer", launcher_path=str(console9), emulator_index=0,
            discovery_key="ldplayer9-0",
        )

    def test_universal_managed_emulator_rows_launch_through_their_matching_provider(self):
        providers = [
            ("BlueStacks", "bluestacks5:Pie64", "[BS5] Main Blue", "HD-Player.exe", 0, "waiting", 5555),
            ("MEmu", "memu:2", "[MEmu] Main MEmu", "memuc.exe", 2, "native", None),
            ("Nox", "nox:Nox_2", "[Nox] Main Nox", "NoxConsole.exe", 1, "native", None),
        ]
        records = []
        for provider, key, name, exe, index, adb_status, port in providers:
            launcher = self.root / provider / exe
            launcher.parent.mkdir(parents=True, exist_ok=True)
            launcher.write_text("fixture", encoding="utf-8")
            records.append({
                "discovery_key": key,
                "name": name,
                "provider": provider,
                "emulator_engine": provider,
                "emulator_index": index,
                "adb_port": port,
                "emulator_state": "stopped",
                "status": "offline",
                "endpoint": None,
                "console_path": str(launcher),
                "adb_status": adb_status,
                "adb_message": "Provider-specific ADB status.",
            })

        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=(records, {str(Path(row["console_path"]).resolve()).casefold() for row in records}),
        ):
            discovered = self.client.post(
                "/api/instances/discover?include_external=true")
        self.assertEqual(discovered.status_code, 200, discovered.text)
        self.assertEqual(discovered.json()["discovered"], 3)
        # Default fleet excludes the external Nox row.
        self.assertEqual(
            {row["provider"] for row in self.client.get("/api/instances").json()},
            {"BlueStacks", "MEmu"})
        instances = self.client.get(
            "/api/instances?include_external=true").json()
        self.assertEqual({row["provider"] for row in instances}, {"BlueStacks", "MEmu", "Nox"})
        for record in records:
            row = next(item for item in instances if item["discovery_key"] == record["discovery_key"])
            self.assertTrue(row["can_launch"])
            self.assertEqual(row["adb_status"], record["adb_status"])
            with patch("app.main.launch_emulator_instance") as launch, \
                 patch("app.main.launch_ant_legion_for_emulator", return_value={
                     "package": "com.global.antgame", "launched": True, "launcher": record["provider"],
                 }) as open_game:
                response = self.client.post(f"/api/instances/{row['id']}/launch")
            self.assertEqual(response.status_code, 200, response.text)
            launch.assert_called_once_with(
                provider=record["provider"],
                launcher_path=record["console_path"],
                emulator_index=record["emulator_index"],
                discovery_key=record["discovery_key"],
            )
            open_game.assert_called_once()

    def test_non_ldplayer_managed_instances_cannot_enter_ldplayer_bot_automation(self):
        launcher = self.root / "MEmu" / "memuc.exe"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("fixture", encoding="utf-8")
        record = {
            "discovery_key": "memu:0",
            "name": "[MEmu] Main",
            "provider": "MEmu",
            "emulator_engine": "MEmu",
            "emulator_index": 0,
            "adb_port": None,
            "emulator_state": "running",
            "status": "online",
            "endpoint": None,
            "console_path": str(launcher),
            "adb_status": "native",
            "adb_message": "Native MEmu launch is available.",
        }
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([record], set())
        ):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        with patch("app.runtime_worker.start_direct_runtime") as runtime:
            response = self.client.post(f"/api/instances/{instance_id}/start-bot")
        self.assertEqual(response.status_code, 409)
        self.assertIn("verified LDPlayer and Monkey Emulator guests", response.json()["detail"])
        runtime.assert_not_called()

    def test_bluestacks_launch_is_blocked_with_a_read_only_adb_setup_note(self):
        launcher = self.root / "BlueStacks_nxt" / "HD-Player.exe"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("fixture", encoding="utf-8")
        record = {
            "discovery_key": "bluestacks5:Pie64",
            "name": "[BS5] Main Blue",
            "provider": "BlueStacks",
            "emulator_engine": "BlueStacks",
            "emulator_index": 0,
            "adb_port": 5555,
            "emulator_state": "stopped",
            "status": "offline",
            "endpoint": None,
            "console_path": str(launcher),
            "adb_status": "disabled",
            "adb_message": "Enable ADB in BlueStacks settings; config is read-only.",
        }
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([record], set())
        ):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        with patch("app.main.launch_emulator_instance") as launch:
            response = self.client.post(f"/api/instances/{instance_id}/launch")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Enable ADB", response.json()["detail"])
        launch.assert_not_called()

    def test_discovery_purges_saved_ldplayer_ghosts_missing_from_successful_list2_scan(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        vm_root = console.parent / "vms"
        (vm_root / "leidian0").mkdir(parents=True)
        (vm_root / "leidian1").mkdir()
        real = self._ld_record(console)
        real.update({"discovery_key": "ldplayer9-0", "name": "[LD9] Main Nest", "emulator_state": "running", "status": "online"})
        ghost = {**self._ld_record(console), "discovery_key": "ldplayer9-1", "name": "[LD9] Ghost Farm", "emulator_index": 1}
        scanned = {str(console.resolve()).lower()}

        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([real, ghost], scanned)
        ):
            first = self.client.post("/api/instances/discover")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["discovered"], 2)

        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([real], scanned)
        ):
            second = self.client.post("/api/instances/discover")
        self.assertEqual(second.status_code, 200)
        instances = self.client.get("/api/instances").json()
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0]["name"], "[LD9] Main Nest")

    def test_retiring_assigned_ghost_preserves_assignment_history_and_hides_it(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        vm_root = console.parent / "vms"
        (vm_root / "leidian0").mkdir(parents=True)
        (vm_root / "leidian1").mkdir()
        real = self._ld_record(console)
        real.update({"discovery_key": "ldplayer9-0", "name": "[LD9] Main Nest"})
        ghost = {**self._ld_record(console), "discovery_key": "ldplayer9-1",
                 "name": "[LD9] Ghost Farm", "emulator_index": 1,
                 "emulator_state": "running", "status": "online"}
        scanned = {str(console.resolve()).lower()}
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([real, ghost], scanned)
        ):
            discovered = self.client.post("/api/instances/discover").json()
        ghost_id = next(row["id"] for row in discovered["instances"] if row["name"] == "[LD9] Ghost Farm")
        account = self.client.post("/api/accounts", json={"label": "History Test"}).json()
        assigned = self.client.post("/api/assignments", json={
            "account_id": account["id"], "instance_id": ghost_id
        })
        self.assertEqual(assigned.status_code, 201)

        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status", return_value=([real], scanned)
        ):
            result = self.client.post("/api/instances/discover")
        self.assertEqual(result.status_code, 200)
        visible = self.client.get("/api/instances").json()
        self.assertEqual([row["name"] for row in visible], ["[LD9] Main Nest"])
        self.assertEqual(self.client.get("/api/assignments").json(), [])
        history = self.client.get("/api/assignments/history").json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["instance_id"], ghost_id)
        self.assertTrue(history[0]["instance_name"].startswith("[Retired]"))
        self.assertIsNotNone(history[0]["released_at"])

    def test_screen_endpoint_captures_running_ldplayer_as_jpeg(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        record = self._ld_record(console)
        record.update({"discovery_key": "ldplayer9-0", "name": "[LD9] Main Nest",
                       "emulator_state": "running", "status": "online"})
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([record], {str(console.resolve()).lower()}),
        ):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        listed_ids = {item["id"] for item in self.client.get("/api/instances").json()}
        self.assertIn(instance_id, listed_ids, "Discovered screen-test instance must remain in the inventory.")
        self.assertIn("/api/instances/{instance_id}/screen", self.client.get("/openapi.json").json()["paths"])
        with patch("app.automation.find_adb_for_console", return_value=str(self.root / "adb.exe")) as adb, \
             patch("app.automation.resolve_ldplayer_adb_serial", return_value="127.0.0.1:5555") as serial, \
             patch("app.automation.capture_ldplayer_screen", return_value=(b"jpeg-frame", 480, 270)) as capture:
            response = self.client.get(f"/api/instances/{instance_id}/screen")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["mime_type"], "image/jpeg")
        self.assertEqual(payload["frame_base64"], "anBlZy1mcmFtZQ==")
        self.assertEqual((payload["width"], payload["height"]), (480, 270))
        self.assertEqual(payload["screen_state"], "running")
        adb.assert_called_once_with(str(console))
        serial.assert_called_once_with(
            str(console), 0, adb_path=str(self.root / "adb.exe"),
            known_serial=None, timeout=2,
        )
        capture.assert_called_once_with(str(self.root / "adb.exe"), "127.0.0.1:5555", priority="preview")

    def test_screen_endpoint_rejects_stopped_emulator(self):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir()
        console.write_text("placeholder", encoding="utf-8")
        record = self._ld_record(console)
        record.update({"discovery_key": "ldplayer9-0", "name": "[LD9] Main Nest"})
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.scan_host_emulators_with_status",
            return_value=([record], {str(console.resolve()).lower()}),
        ):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        response = self.client.get(f"/api/instances/{instance_id}/screen")
        self.assertEqual(response.status_code, 409, response.text)

    def test_startup_discovery_runs_once_per_process(self):
        with patch("app.main.WINDOWS_ONLY", True), \
             patch("app.main._STARTUP_DISCOVERY_ATTEMPTED", False), \
             patch("app.main.discover_and_register_instances") as discover:
            with TestClient(app):
                pass
            with TestClient(app):
                pass
        discover.assert_called_once_with()

    def test_discovery_requires_bearer_authentication(self):
        response = TestClient(app).post("/api/instances/discover")
        self.assertEqual(response.status_code, 401)


    def test_monkeyemu_start_bot_endpoint_routes_to_discovered_qemu_database_row(self):
        class FakeDatabase:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, _query, params):
                self.params = params
                return self

            def fetchone(self):
                return {
                    "id": "database-row-42",
                    "emulator_engine": "MonkeyEmu",
                    "status": "online",
                    "adb_port": 5561,
                    "endpoint": "127.0.0.1:5561",
                }

        with patch("app.main.connect", return_value=FakeDatabase()), \
             patch("app.main.start_instance_bot", return_value={
                 "instance_id": "database-row-42", "execution_started": True,
                 "execution_mode": "monkeyemu_adb", "status": "running",
             }) as start:
            response = self.client.post(
                "/api/monkey-emulator/instance/qemu-main/start-bot"
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["execution_started"])
        self.assertEqual(response.json()["execution_mode"], "monkeyemu_adb")
        start.assert_called_once_with("database-row-42")

if __name__ == "__main__":
    unittest.main()

    def test_adb_connect_endpoint_is_validated_and_refreshes_discovery(self):
        with patch("app.main.connect_adb_device", return_value="connected to 192.168.1.10:5555") as connect, \
             patch("app.main.discover_and_register_instances", return_value={"supported": True, "discovered": 1, "instances": []}):
            response = self.client.post("/api/adb/connect", json={"endpoint": "192.168.1.10:5555"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["connected"])
        self.assertEqual(response.json()["endpoint"], "192.168.1.10:5555")
        connect.assert_called_once_with("192.168.1.10:5555")

    def test_adb_connect_rejects_invalid_endpoint(self):
        with patch("app.main.connect_adb_device", side_effect=ValueError("Invalid endpoint.")):
            response = self.client.post("/api/adb/connect", json={"endpoint": "bad"})
        self.assertEqual(response.status_code, 400)
