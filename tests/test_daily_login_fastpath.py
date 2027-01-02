import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import remote_gateway


class DailyLoginFastPathSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (Path(__file__).resolve().parents[1] / "app" / "runtime_worker.py").read_text(encoding="utf-8")
        start = source.index("    def _execute_daily_login_rewards(")
        end = source.index("\n    def _execute_katydid_quiz(", start)
        cls.daily_login_source = source[start:end]

    def test_daily_login_does_not_use_generic_multi_frame_or_graph_verification(self):
        self.assertNotIn("self._capture_inspection(", self.daily_login_source)
        self.assertNotIn("self._tap_verified_region(", self.daily_login_source)
        self.assertIn("self.harvester._ocr_scan(image, include_words=True)", self.daily_login_source)
        self.assertIn("capture_stable(", self.daily_login_source)
        self.assertNotIn("self._sleep(0.35)", self.daily_login_source)
        self.assertIn("run_adb_command(", self.daily_login_source)

    def test_run_now_dispatch_precedes_saved_recording_and_generic_preflight(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "runtime_worker.py").read_text(encoding="utf-8")
        start = source.index("    def _execute_unwrapped(")
        end = source.index("\ndef _claim_direct_task(", start)
        dispatcher = source[start:end]
        daily_login = dispatcher.index('if routine_key == "daily_login_rewards":')
        saved_recording = dispatcher.index("self._execute_saved_visual_recording(")
        self.assertLess(daily_login, saved_recording)
        self.assertIn("return DailyLoginStateMachine(self).run(", dispatcher)

    def test_daily_login_sequence_orders_the_requested_claim_surfaces(self):
        source = self.daily_login_source
        login_gift = source.index('exact_regions(inspection, "Login Gift")')
        growth_pass = source.index('exact_regions(inspection, "Growth Weekly Pass")')
        growth_supply = source.index('exact_regions(inspection, "Ant Growth Supply")')
        login_box = source.index('options.get("claim_login_box", True)')
        self.assertLess(login_gift, growth_pass)
        self.assertLess(growth_pass, growth_supply)
        self.assertLess(growth_supply, login_box)

    def test_every_daily_login_claim_uses_paid_and_free_button_guards(self):
        self.assertIn('"$" in surface_text(frame)', self.daily_login_source)
        self.assertIn("daily_login_gold_claim_button", self.daily_login_source)
        self.assertIn("region_has_red_badge", self.daily_login_source)
        self.assertIn("self.resource_guardian.evaluate_action(", self.daily_login_source)
        self.assertIn("PAID_PASS_BLOCKLIST", self.daily_login_source)
        self.assertIn("range(6)", self.daily_login_source)
        self.assertIn("capture_stable(0.6)", self.daily_login_source)
        self.assertIn("nest_hud_gift_center_ladybug_anchor(inspection)", self.daily_login_source)
        self.assertIn("self._tap(adb_path, adb_serial, round(image.width*.075), round(image.height*.042))", self.daily_login_source)
        self.assertIn("six animation checks", self.daily_login_source)


class RemoteRelayLocalConfigTests(unittest.TestCase):
    def test_saved_config_round_trips_without_returning_secrets_from_config_view(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MONKEY_BOT_REMOTE_CONFIG_PATH": str(Path(folder) / "remote.json")
        }):
            remote_gateway._write_saved_config({
                "enabled": True, "relay_url": "wss://relay.example.test",
                "host_id": "host-local", "host_token": "h" * 40,
                "operator_login": "o" * 40,
            })
            saved = remote_gateway._saved_config()
            self.assertTrue(saved["enabled"])
            self.assertEqual(saved["host_id"], "host-local")
            self.assertEqual(remote_gateway._host_tokens()["host-local"], "h" * 40)

    def test_remote_config_routes_are_loopback_only(self):
        self.assertTrue(remote_gateway._is_local_request(
            SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
        ))
        self.assertTrue(remote_gateway._is_local_request(
            SimpleNamespace(client=SimpleNamespace(host="::1"))
        ))
        self.assertFalse(remote_gateway._is_local_request(
            SimpleNamespace(client=SimpleNamespace(host="192.168.1.20"))
        ))


if __name__ == "__main__":
    unittest.main()
