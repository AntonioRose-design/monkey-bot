"""Execution tests for automatic self-healing with a mocked ADB binary.

Every branch runs the real detector + real repair playbook; only the
subprocess runner is faked, dispatching on the exact argument arrays.
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.self_healing_auto import AutoAdbHealer, parse_adb_devices
from app.self_healing_repair import read_self_heal_audit, record_self_heal_event


class FakeAdb:
    """Stateful fake: serial -> state; connect fixes loopback unless told not to."""

    def __init__(self, states, *, connect_works=True):
        self.states = dict(states)
        self.connect_works = connect_works
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        rest = list(args[1:])
        if rest == ["devices"]:
            lines = ["List of devices attached"] + [
                f"{serial}\t{state}" for serial, state in self.states.items()
            ]
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(lines) + "\n", stderr="")
        if rest[:1] == ["connect"]:
            serial = rest[1]
            if self.connect_works:
                self.states[serial] = "device"
                return subprocess.CompletedProcess(args, 0, stdout=f"connected to {serial}", stderr="")
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=f"failed to connect to {serial}")
        if rest[:1] == ["-s"] and rest[2:] == ["get-state"]:
            state = self.states.get(rest[1])
            if state is None:
                return subprocess.CompletedProcess(
                    args, 1, stdout="", stderr=f"error: device '{rest[1]}' not found")
            if state == "device":
                return subprocess.CompletedProcess(args, 0, stdout="device\n", stderr="")
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=f"error: device {state}")
        if rest[:1] == ["-s"] and rest[2:] == ["wait-for-device"]:
            ok = self.states.get(rest[1]) == "device"
            return subprocess.CompletedProcess(args, 0 if ok else 1, stdout="", stderr="")
        raise AssertionError(f"unexpected ADB invocation: {args}")

    def connects(self):
        return [c for c in self.calls if c[1:2] == ["connect"]]


class AutoHealerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.audit = Path(self.temp.name) / "audit.json"
        self.now = 1000.0

    def tearDown(self):
        self.temp.cleanup()

    def healer(self, fake, targets, **overrides):
        kwargs = dict(
            adb_binary="adb", audit_file=self.audit, runner=fake,
            clock=lambda: self.now,
            backoff_base_seconds=60.0, backoff_cap_seconds=900.0,
        )
        kwargs.update(overrides)
        # repair uses the real playbook but a short verify wait in tests
        from app.self_healing_repair import repair_adb_target
        kwargs.setdefault("repair", lambda serial: repair_adb_target(
            serial, adb_binary="adb", audit_file=self.audit, runner=fake,
            sleep=lambda _s: None, wait_seconds=0.2, source="auto"))
        return AutoAdbHealer(lambda: targets, **kwargs)

    def records(self):
        return read_self_heal_audit(50, audit_file=self.audit)

    def test_parse_adb_devices(self):
        out = "List of devices attached\n127.0.0.1:5555\tdevice\nUSB1\tunauthorized\n\n"
        self.assertEqual(parse_adb_devices(out),
                         {"127.0.0.1:5555": "device", "USB1": "unauthorized"})

    def test_healthy_target_is_noop_and_writes_no_audit(self):
        fake = FakeAdb({"127.0.0.1:5555": "device"})
        summary = self.healer(fake, ["127.0.0.1:5555"]).run_once()
        self.assertEqual(summary["healthy"], 1)
        self.assertEqual(fake.connects(), [])
        self.assertEqual(self.records(), [])
        # exactly one cheap probe for the whole cycle
        self.assertEqual(len(fake.calls), 1)

    def test_offline_loopback_auto_heals_and_audits_as_auto(self):
        fake = FakeAdb({"127.0.0.1:5555": "offline"})
        summary = self.healer(fake, ["127.0.0.1:5555"]).run_once()
        self.assertEqual(summary["healed"], ["127.0.0.1:5555"])
        record = self.records()[0]
        self.assertEqual(record["source"], "auto")
        self.assertEqual(record["action"], "reconnect_loopback")
        self.assertTrue(record["success"])

    def test_missing_loopback_target_auto_heals(self):
        fake = FakeAdb({})  # dropped from adb devices entirely
        summary = self.healer(fake, ["127.0.0.1:5557"]).run_once()
        self.assertEqual(summary["healed"], ["127.0.0.1:5557"])
        self.assertEqual(len(fake.connects()), 1)

    def test_failed_connect_backs_off_without_storm_and_caps_attempts(self):
        fake = FakeAdb({"127.0.0.1:5555": "offline"}, connect_works=False)
        healer = self.healer(fake, ["127.0.0.1:5555"], max_attempts_per_window=3)
        first = healer.run_once()
        self.assertEqual(first["failed"], ["127.0.0.1:5555"])
        # immediate re-cycle: backoff, no new connect attempt
        second = healer.run_once()
        self.assertEqual(second["backoff"], ["127.0.0.1:5555"])
        self.assertEqual(len(fake.connects()), 1)
        # after backoff expires it retries, exponentially spaced
        self.now += 61
        healer.run_once()
        self.assertEqual(len(fake.connects()), 2)
        self.now += 61  # second backoff is 120s: still backing off
        self.assertEqual(healer.run_once()["backoff"], ["127.0.0.1:5555"])
        self.now += 61
        healer.run_once()
        self.assertEqual(len(fake.connects()), 3)
        # attempt cap for the window reached: no more tries even after backoff
        self.now += 1000
        capped = healer.run_once()
        self.assertEqual(capped["capped"], ["127.0.0.1:5555"])
        self.assertEqual(len(fake.connects()), 3)
        self.assertTrue(all(r["source"] == "auto" and not r["success"]
                            for r in self.records()))

    def test_unauthorized_stops_fail_closed_and_is_not_retried(self):
        fake = FakeAdb({"USBABC123": "unauthorized"})
        healer = self.healer(fake, ["USBABC123"])
        first = healer.run_once()
        self.assertEqual(first["failed"], ["USBABC123"])
        self.assertEqual(fake.connects(), [])
        record = self.records()[0]
        self.assertEqual(record["action"], "manual_authorization_required")
        self.assertEqual(record["source"], "auto")
        # later cycles: suppressed, no new probe-repair, no audit spam
        self.now += 3600
        second = healer.run_once()
        self.assertEqual(second["suppressed_manual"], ["USBABC123"])
        self.assertEqual(len(self.records()), 1)
        # once the human authorizes, the episode clears as healthy
        fake.states["USBABC123"] = "device"
        self.assertEqual(healer.run_once()["healthy"], 1)

    def test_offline_non_loopback_makes_no_connect_attempt(self):
        fake = FakeAdb({"USBABC123": "offline"})
        healer = self.healer(fake, ["USBABC123"])
        summary = healer.run_once()
        self.assertEqual(summary["failed"], ["USBABC123"])
        self.assertEqual(fake.connects(), [])
        self.assertEqual(self.records()[0]["action"], "manual_recovery_required")
        self.now += 3600
        self.assertEqual(healer.run_once()["suppressed_manual"], ["USBABC123"])
        self.assertEqual(len(self.records()), 1)

    def test_leased_serial_is_deferred_until_lease_releases(self):
        fake = FakeAdb({"127.0.0.1:5555": "offline"})
        targets = [{"serial": "127.0.0.1:5555", "instance_id": "i1", "leased": True}]
        healer = self.healer(fake, targets)
        summary = healer.run_once()
        self.assertEqual(summary["deferred_leased"], ["127.0.0.1:5555"])
        self.assertEqual(fake.connects(), [])
        self.assertEqual(self.records(), [])
        targets[0]["leased"] = False
        self.assertEqual(healer.run_once()["healed"], ["127.0.0.1:5555"])

    def test_heals_per_cycle_are_bounded(self):
        states = {f"127.0.0.1:{5555 + i * 2}": "offline" for i in range(6)}
        fake = FakeAdb(states)
        healer = self.healer(fake, list(states), max_heals_per_cycle=2)
        summary = healer.run_once()
        self.assertEqual(len(summary["healed"]), 2)
        self.assertEqual(len(summary["deferred_cycle_cap"]), 4)
        self.assertEqual(len(fake.connects()), 2)

    def test_adb_unavailable_is_status_not_crash_or_audit_spam(self):
        def broken(args, **kwargs):
            raise FileNotFoundError("no adb")
        healer = AutoAdbHealer(lambda: ["127.0.0.1:5555"], adb_binary="adb",
                               audit_file=self.audit, runner=broken,
                               clock=lambda: self.now)
        summary = healer.run_once()
        self.assertIn("adb probe failed", summary["error"])
        self.assertEqual(self.records(), [])
        self.assertIn("adb probe failed", healer.status()["last_error"])

    def test_status_reports_episode_and_last_summary(self):
        fake = FakeAdb({"127.0.0.1:5555": "offline"})
        healer = self.healer(fake, ["127.0.0.1:5555"])
        healer.run_once()
        status = healer.status()
        self.assertEqual(status["watched_targets"], 1)
        self.assertEqual(status["episodes"]["127.0.0.1:5555"]["last_action"],
                         "reconnect_loopback")
        self.assertTrue(status["episodes"]["127.0.0.1:5555"]["last_success"])


class UnifiedAuditTests(unittest.TestCase):
    def test_watchdog_heal_writes_shared_audit_with_source(self):
        with tempfile.TemporaryDirectory() as folder:
            audit = Path(folder) / "audit.json"
            db_path = Path(folder) / "test.sqlite3"
            with patch.dict(os.environ, {
                "MONKEY_BOT_DB": str(db_path),
                "MONKEY_BOT_SELF_HEAL_AUDIT": str(audit),
            }):
                from app.database import connect, initialize_database
                initialize_database()
                with connect() as db:
                    db.execute(
                        "INSERT INTO android_instances(id,name,status,endpoint,"
                        "created_at,updated_at,bot_enabled) VALUES(?,?,?,?,?,?,1)",
                        ("inst-1", "Nest 1", "online", "127.0.0.1:5555",
                         "2026-12-24T00:00:00+00:00", "2026-12-24T00:00:00+00:00"))
                from app.watchdog import EmulatorWatchdog
                watchdog = EmulatorWatchdog()
                watchdog._record_event(
                    "inst-1", "frozen_screen",
                    "Frozen screen detected. Ant Legion relaunch was verified.",
                    True, serial="127.0.0.1:5555",
                )
            records = read_self_heal_audit(audit_file=audit)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["source"], "watchdog")
            self.assertEqual(records[0]["serial"], "127.0.0.1:5555")
            self.assertEqual(records[0]["action"], "frozen_screen")
            self.assertTrue(records[0]["success"])
            self.assertEqual(records[0]["instance_id"], "inst-1")

    def test_audit_cap_and_atomic_shape_preserved_across_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            audit = Path(folder) / "audit.json"
            for index in range(505):
                record_self_heal_event(
                    source=["auto", "watchdog", "manual"][index % 3],
                    serial="127.0.0.1:5555", action="reconnect_loopback",
                    success=True, message="ok", audit_file=audit,
                )
            data = json.loads(audit.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], 1)
            self.assertEqual(len(data["records"]), 500)
            self.assertFalse(Path(str(audit) + ".tmp").exists())

    def test_unknown_source_is_rejected(self):
        with self.assertRaises(ValueError):
            record_self_heal_event(source="bogus", serial="x", action="y",
                                   success=False, message="z")


class SelfHealingStatusApiTests(unittest.TestCase):
    def test_status_endpoint_reports_auto_and_last_heal(self):
        from fastapi.testclient import TestClient
        from app.main import app
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(folder) / "test.sqlite3"),
            "MONKEY_BOT_API_TOKEN": "self-heal-test-token",
            "MONKEY_BOT_SELF_HEAL_AUTO": "0",
        }):
            last = {"source": "auto", "serial": "127.0.0.1:5555",
                    "action": "reconnect_loopback", "success": True,
                    "timestamp": "2026-12-24T00:00:00+00:00"}
            with patch("app.main.read_self_heal_audit", return_value=[last]):
                with TestClient(app, headers={
                        "Authorization": "Bearer self-heal-test-token"}) as client:
                    response = client.get("/api/self-healing/status")
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["last_heal"], last)
            self.assertFalse(payload["auto"]["enabled"])
            self.assertIn("watched_targets", payload["auto"])


class SelfHealTargetsProviderTests(unittest.TestCase):
    def test_provider_watches_running_bot_enabled_and_flags_leases(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(folder) / "test.sqlite3"),
        }):
            from app.database import connect, initialize_database
            initialize_database()
            now = "2026-12-24T00:00:00+00:00"
            with connect() as db:
                db.executemany(
                    "INSERT INTO android_instances(id,name,status,endpoint,adb_port,"
                    "emulator_state,created_at,updated_at,bot_enabled)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    [
                        ("a", "A", "online", "127.0.0.1:5555", 5555, "running", now, now, 1),
                        ("b", "B", "online", None, 5557, "running", now, now, 1),
                        ("c", "C", "offline", "127.0.0.1:5559", 5559, "stopped", now, now, 1),
                        ("d", "D", "online", "127.0.0.1:5561", 5561, "running", now, now, 0),
                    ],
                )
                db.execute(
                    "INSERT INTO automation_tasks(id,nest_id,routine_key,instance_id,status,"
                    "created_at,updated_at,available_at,claimed_by,lease_expires_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("t1", "nest-a", "daily_quest", "a", "running", now, now, now, "agent-1",
                     "2999-01-01T00:00:00+00:00"),
                )
            from app.main import _self_heal_targets
            targets = {t["serial"]: t for t in _self_heal_targets()}
            self.assertEqual(set(targets), {"127.0.0.1:5555", "127.0.0.1:5557"})
            self.assertTrue(targets["127.0.0.1:5555"]["leased"])
            self.assertFalse(targets["127.0.0.1:5557"]["leased"])


if __name__ == "__main__":
    unittest.main()
