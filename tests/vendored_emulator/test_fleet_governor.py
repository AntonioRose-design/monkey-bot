import unittest

from engine.fleet_governor import FleetGovernor


class FleetGovernorTests(unittest.TestCase):
    def test_missing_metrics_never_changes_guest_state(self):
        calls = []
        governor = FleetGovernor(
            metrics_provider=lambda: {"cpu_percent": None, "memory_percent": 95},
            instances_provider=lambda: [{"id": "a", "running": True, "qmp_port": 2200}],
            pause_guest=lambda *args: calls.append(args) or {},
        )
        result = governor.tick()
        self.assertEqual(result["action"], "no_change")
        self.assertEqual(calls, [])

    def test_high_pressure_suspends_one_low_priority_managed_guest(self):
        calls = []
        governor = FleetGovernor(
            metrics_provider=lambda: {"cpu_percent": 95, "memory_percent": 93},
            instances_provider=lambda: [
                {"id": "priority-1", "running": True, "qmp_port": 2201, "fleet_priority": 90},
                {"id": "priority-2", "running": True, "qmp_port": 2202, "fleet_priority": 10},
            ],
            pause_guest=lambda *args: calls.append(args) or {"paused": args[1]},
        )
        result = governor.tick()
        self.assertEqual(result["action"], "suspended")
        self.assertEqual(result["instance_id"], "priority-2")
        self.assertEqual(calls, [("priority-2", True)])

    def test_low_pressure_resumes_only_governor_suspended_guest(self):
        calls = []
        governor = FleetGovernor(
            metrics_provider=lambda: {"cpu_percent": 20, "memory_percent": 40},
            instances_provider=lambda: [
                {"id": "manual-pause", "running": True, "qmp_port": 2201, "suspended_by_governor": False},
                {"id": "auto-pause", "running": True, "qmp_port": 2202, "suspended_by_governor": True, "fleet_priority": 80},
            ],
            pause_guest=lambda *args: calls.append(args) or {"paused": args[1]},
        )
        result = governor.tick()
        self.assertEqual(result["action"], "resumed")
        self.assertEqual(result["instance_id"], "auto-pause")
        self.assertEqual(calls, [("auto-pause", False)])

    def test_hysteresis_band_does_not_thrash(self):
        calls = []
        governor = FleetGovernor(
            metrics_provider=lambda: {"cpu_percent": 78, "memory_percent": 86},
            instances_provider=lambda: [{"id": "auto-pause", "running": True, "qmp_port": 2202,
                                         "suspended_by_governor": True}],
            pause_guest=lambda *args: calls.append(args) or {},
        )
        result = governor.tick()
        self.assertEqual(result["action"], "no_change")
        self.assertEqual(calls, [])

    def test_invalid_thresholds_are_rejected(self):
        with self.assertRaises(ValueError):
            FleetGovernor(cpu_high=65, cpu_low=70)


if __name__ == "__main__":
    unittest.main()
