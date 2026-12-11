import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from app.network_guard import (
    direct_pc_policy,
    evaluate_network_guard,
    network_kill_switch_triggered,
)


class DirectPcNetworkGuardTests(unittest.TestCase):
    def setUp(self):
        self.old = {
            key: os.environ.get(key)
            for key in (
                "MONKEY_BOT_DIRECT_PC_ALLOWED",
                "MONKEY_BOT_STICKY_PROXY_URL",
                "MONKEY_BOT_STICKY_PROXY",
                "MONKEY_BOT_STICKY_PROXY_REQUIRED",
            )
        }
        for key in self.old:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_direct_pc_defaults_on_for_windows_and_detects_local_interface_ip(self):
        with patch("app.network_guard.os.name", "nt"), patch(
            "app.network_guard.detect_outbound_interface_ip", return_value="192.168.1.25"
        ):
            policy = direct_pc_policy()
        self.assertTrue(policy["direct_pc_allowed"])
        self.assertTrue(policy["direct_pc_active"])
        self.assertEqual(policy["host_outbound_interface_ip"], "192.168.1.25")
        self.assertEqual(policy["network_mode"], "direct_pc")

    def test_direct_pc_can_be_disabled_explicitly(self):
        os.environ["MONKEY_BOT_DIRECT_PC_ALLOWED"] = "0"
        with patch("app.network_guard.os.name", "nt"), patch(
            "app.network_guard.detect_outbound_interface_ip", return_value="192.168.1.25"
        ):
            policy = direct_pc_policy()
        self.assertFalse(policy["direct_pc_allowed"])
        self.assertFalse(policy["direct_pc_active"])

    def test_sticky_proxy_prevents_direct_pc_fallback(self):
        os.environ["MONKEY_BOT_STICKY_PROXY_URL"] = "http://proxy.internal:3128"
        with patch("app.network_guard.os.name", "nt"), patch(
            "app.network_guard.detect_outbound_interface_ip", return_value="192.168.1.25"
        ):
            policy = direct_pc_policy()
        self.assertTrue(policy["direct_pc_allowed"])
        self.assertFalse(policy["direct_pc_active"])
        self.assertTrue(policy["sticky_proxy_configured"])
        self.assertEqual(policy["network_mode"], "sticky_proxy")

    def test_direct_pc_is_healthy_only_for_a_running_online_ldplayer(self):
        policy = {
            "direct_pc_allowed": True,
            "direct_pc_active": True,
            "sticky_proxy_configured": False,
            "host_outbound_interface_ip": "192.168.1.25",
            "network_mode": "direct_pc",
        }
        current = datetime.now(timezone.utc)
        healthy = evaluate_network_guard(
            {"status": "online", "emulator_state": "running"},
            None, now=current, policy=policy,
        )
        self.assertEqual(healthy["guard_status"], "healthy")
        self.assertEqual(healthy["status_label"] if "status_label" in healthy else healthy["network_mode"], "direct_pc")

        offline = evaluate_network_guard(
            {"status": "offline", "emulator_state": "running"},
            None, now=current, policy=policy,
        )
        self.assertEqual(offline["guard_status"], "unknown")

    def test_fresh_agent_disconnect_triggers_direct_pc_kill_switch(self):
        policy = {
            "direct_pc_allowed": True,
            "direct_pc_active": True,
            "sticky_proxy_configured": False,
            "host_outbound_interface_ip": "192.168.1.25",
            "network_mode": "direct_pc",
        }
        current = datetime.now(timezone.utc)
        result = evaluate_network_guard(
            {"status": "online", "emulator_state": "running"},
            {"connected": False, "checked_at": current.isoformat()},
            now=current, policy=policy,
        )
        self.assertEqual(result["guard_status"], "paused")
        self.assertTrue(result["task_execution_paused"])

    def test_sticky_proxy_needs_fresh_positive_proxy_report(self):
        os.environ["MONKEY_BOT_STICKY_PROXY_URL"] = "http://proxy.internal:3128"
        with patch("app.network_guard.os.name", "nt"), patch(
            "app.network_guard.detect_outbound_interface_ip", return_value="192.168.1.25"
        ):
            policy = direct_pc_policy()
        current = datetime.now(timezone.utc)
        instance = {"status": "online", "emulator_state": "running"}
        missing = evaluate_network_guard(
            instance,
            {"connected": True, "proxy_connected": None, "checked_at": current.isoformat()},
            now=current, policy=policy,
        )
        good = evaluate_network_guard(
            instance,
            {"connected": True, "proxy_connected": True, "checked_at": current.isoformat()},
            now=current, policy=policy,
        )
        dropped = evaluate_network_guard(
            instance,
            {"connected": True, "proxy_connected": False, "checked_at": current.isoformat()},
            now=current, policy=policy,
        )
        self.assertEqual(missing["guard_status"], "unknown")
        self.assertEqual(good["guard_status"], "healthy")
        sqlite_good = evaluate_network_guard(
            instance,
            {"connected": 1, "proxy_connected": 1, "checked_at": current.isoformat()},
            now=current, policy=policy,
        )
        self.assertEqual(sqlite_good["guard_status"], "healthy")
        self.assertEqual(dropped["guard_status"], "paused")
        self.assertTrue(network_kill_switch_triggered({"connected": True, "proxy_connected": False}))
        self.assertTrue(network_kill_switch_triggered({"connected": True, "proxy_connected": None}))


if __name__ == "__main__":
    unittest.main()
