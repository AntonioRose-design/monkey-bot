"""Routine isolation: verified Nest HUD in, verified Nest HUD out.

Live failure 2026-12-25 (Beard): the Alliance routine opened the
alliance member-login screen, failed there, and every following routine
started on that stranded screen and failed in turn.  These tests drive
the real recovery loop and the real executor wrapper with scripted
frames: member-login recovers by Back through the alliance hub to the
HUD, exit prompts get exact Cancel only, unknown screens park named
with zero taps/Backs, and a routine body never runs on a stranded
screen.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.routine_isolation import (
    RoutineIsolationError,
    classify_recovery,
    recover_to_nest_hud,
)
from app.runtime_worker import DirectADBExecutor, classify_failure
from app.telemetry import failure_code_for


def region(label, left=100, top=200, confidence=92.0):
    return {"label": label, "confidence": confidence,
            "left": left, "top": top, "width": 220, "height": 64}


def frame(labels, scene="unknown", fingerprint=None):
    regions = [region(label, left=80 + i * 40, top=120 + i * 90)
               for i, label in enumerate(labels)]
    return {
        "text": " ".join(labels),
        "regions": regions,
        "scene": scene,
        "fingerprint": fingerprint or "|".join(labels),
    }


HUD = frame(["Quests", "Bag", "Mail", "Alliance", "More", "Queen"],
            scene="nest_overview", fingerprint="hud")
MEMBER_LOGIN = frame(
    ["Alliance", "Members", "Last Login", "Online", "Offline"],
    fingerprint="member-login")
# Log evidence 2026-12-25 22:40: stranded frame read Member Log /
# No Logs with a top-left back arrow; classifiers called it
# nest_overview / unknown and brain preflight could not return.
MEMBER_LOG = frame(
    ["Member Log", "No Logs", "Alliance Member"],
    scene="nest_overview", fingerprint="member-log")
ALLIANCE_HUB = frame(
    ["Alliance", "Alliance Help", "Alliance Tech", "Alliance Gifts"],
    fingerprint="alliance-hub")
EXIT_PROMPT = frame(
    ["Would you like to exit game?", "Cancel", "OK"],
    fingerprint="exit-prompt")
UNKNOWN = frame(["Zqxwv", "Blorp"], fingerprint="unknown")
DRAWER = frame(
    ["Manage Characters", "Settings", "Construction Queue",
     "Quests", "Bag", "Mail", "Alliance", "More"],
    scene="left_drawer_open", fingerprint="drawer")


class ScriptedScreen:
    """Capture queue + recorded taps/Backs, the recovery loop's I/O."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.taps = []
        self.backs = 0
        self.captures = 0

    def capture(self):
        self.captures += 1
        if len(self.frames) > 1:
            return self.frames.pop(0)
        return self.frames[0]

    def tap_control(self, control, label):
        self.taps.append(label)

    def press_back(self):
        self.backs += 1

    def recover(self, **kwargs):
        return recover_to_nest_hud(
            self.capture, self.tap_control, self.press_back, **kwargs)


class RecoveryLoopTests(unittest.TestCase):
    def test_hud_proven_zero_taps_zero_backs(self):
        screen = ScriptedScreen([HUD])
        verdict = screen.recover()
        self.assertTrue(verdict["recovered"])
        self.assertEqual(verdict["code"], "nest_hud_verified")
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)

    def test_member_login_cascade_recovers_through_hub_to_hud(self):
        # The 2026-12-25 cascade: stranded on member-login, Back lands
        # on the alliance hub, Back again lands on the verified HUD.
        screen = ScriptedScreen([MEMBER_LOGIN, ALLIANCE_HUB, HUD])
        verdict = screen.recover()
        self.assertEqual(verdict["code"], "recovered_to_nest_hud")
        self.assertEqual(
            [a["screen"] for a in verdict["actions"]],
            ["alliance_member_login", "known_alliance"])
        self.assertEqual(screen.backs, 2)
        self.assertEqual(screen.taps, [])

    def test_exit_prompt_exact_cancel_only_never_ok_never_back(self):
        screen = ScriptedScreen([EXIT_PROMPT, HUD])
        verdict = screen.recover()
        self.assertTrue(verdict["recovered"])
        self.assertEqual(screen.taps, ["cancel"])
        self.assertEqual(screen.backs, 0)

    def test_exit_prompt_ambiguous_cancel_parks_zero_taps(self):
        ambiguous = frame(
            ["Would you like to exit game?", "Cancel", "Cancel", "OK"],
            fingerprint="exit-ambiguous")
        screen = ScriptedScreen([ambiguous])
        with self.assertRaises(RoutineIsolationError) as caught:
            screen.recover()
        self.assertEqual(
            caught.exception.code,
            "routine_isolation_exit_prompt_cancel_unproven")
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)

    def test_confirm_dialog_exact_cancel_only(self):
        confirm = frame(["Are you sure?", "Cancel", "Confirm"],
                        scene="modal_dialog", fingerprint="confirm")
        screen = ScriptedScreen([confirm, HUD])
        screen.recover()
        self.assertEqual(screen.taps, ["cancel"])
        self.assertEqual(screen.backs, 0)

    def test_unknown_screen_parks_named_zero_taps_zero_backs(self):
        screen = ScriptedScreen([UNKNOWN])
        with self.assertRaises(RoutineIsolationError) as caught:
            screen.recover()
        self.assertEqual(caught.exception.code,
                         "routine_isolation_unknown_screen")
        self.assertIn("routine_isolation_unknown_screen",
                      str(caught.exception))
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)
        self.assertGreater(screen.captures, 1)  # recaptured, not tapped

    def test_empty_ocr_recaptures_then_hud(self):
        empty = {"text": "", "regions": [], "scene": "unknown",
                 "fingerprint": "empty"}
        screen = ScriptedScreen([empty, HUD])
        verdict = screen.recover()
        self.assertTrue(verdict["recovered"])
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)

    def test_drawer_over_hud_is_not_hud_and_backs_once(self):
        screen = ScriptedScreen([DRAWER, HUD])
        verdict = screen.recover()
        self.assertEqual(verdict["actions"][0]["screen"], "drawer")
        self.assertEqual(screen.backs, 1)
        self.assertEqual(screen.taps, [])

    def test_offer_modal_backs_never_taps_buy(self):
        offer = frame(["Special Offer", "Buy Now", "$4.99"],
                      scene="monetization_overlay", fingerprint="offer")
        screen = ScriptedScreen([offer, HUD])
        screen.recover()
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 1)

    def test_reward_modal_taps_exact_continue_only(self):
        reward = frame(["Congratulations", "Tap to Continue"],
                       scene="reward_popup", fingerprint="reward")
        screen = ScriptedScreen([reward, HUD])
        screen.recover()
        self.assertEqual(screen.taps, ["tap to continue"])
        self.assertEqual(screen.backs, 0)

    def test_system_dialog_parks_zero_taps(self):
        system = frame(["System Dialog"], scene="system_dialog",
                       fingerprint="system")
        screen = ScriptedScreen([system])
        with self.assertRaises(RoutineIsolationError) as caught:
            screen.recover()
        self.assertEqual(caught.exception.code,
                         "routine_isolation_system_dialog")
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)

    def test_loading_waits_without_taps_then_hud(self):
        loading = frame(["Loading", "Please Wait"],
                        scene="reconnect_or_loading", fingerprint="loading")
        screen = ScriptedScreen([loading, HUD])
        verdict = screen.recover()
        self.assertTrue(verdict["recovered"])
        self.assertEqual(screen.taps, [])
        self.assertEqual(screen.backs, 0)

    def test_no_progress_parks_instead_of_back_loop(self):
        # Back lands on the identical member-login frame again: one
        # Back total, then a named park -- never a Back loop that
        # could raise the exit prompt.
        screen = ScriptedScreen([MEMBER_LOGIN])
        with self.assertRaises(RoutineIsolationError) as caught:
            screen.recover()
        self.assertEqual(caught.exception.code,
                         "routine_isolation_no_progress")
        self.assertEqual(screen.backs, 1)
        self.assertEqual(screen.taps, [])

    def test_operator_stop_parks_zero_taps(self):
        screen = ScriptedScreen([MEMBER_LOGIN, HUD])
        with self.assertRaises(RoutineIsolationError) as caught:
            screen.recover(should_stop=lambda: True)
        self.assertEqual(caught.exception.code,
                         "routine_isolation_stopped")
        self.assertEqual(screen.backs, 0)
        self.assertEqual(screen.taps, [])

    def test_member_login_classification_needs_all_evidence(self):
        # Alliance hub and Daily Login gift flow are not member-login.
        self.assertNotEqual(
            classify_recovery(ALLIANCE_HUB)["screen"],
            "alliance_member_login")
        daily_login = frame(["Login Gift", "Claim", "Day 3"],
                            fingerprint="daily-login")
        self.assertNotEqual(
            classify_recovery(daily_login)["screen"],
            "alliance_member_login")
        self.assertEqual(
            classify_recovery(MEMBER_LOGIN)["screen"],
            "alliance_member_login")

    def test_isolation_failure_is_named_and_transient(self):
        message = ("[routine_isolation_unknown_screen] Nest HUD was "
                   "not verified")
        self.assertEqual(failure_code_for(message), "routine_isolation")
        self.assertEqual(classify_failure(message), "transient")


class ExecutorIsolationTests(unittest.TestCase):
    """The real _execute_inner wrapper with scripted frames."""

    def _executor(self, frames, body):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._popup_budgets = {}
        executor._sleep = lambda _seconds: None
        executor._last_inspections = {}
        screen = ScriptedScreen(frames)
        executor._capture_fast_inspection_raw = (
            lambda instance_id, adb_path, adb_serial: screen.capture())
        executor._tap = lambda adb_path, adb_serial, x, y: \
            screen.taps.append((x, y))
        executor._invalidate_perception = lambda instance_id=None: None
        executor._execute_inner_body = body
        return executor, screen

    def _run(self, executor, routine_key="alliance_support"):
        with patch("app.runtime_worker._resolve_direct_adb_target",
                   return_value=("adb", "127.0.0.1:5555")), \
                patch("app.licensing.require_routine_entitlement"), \
                patch("app.runtime_worker.record_execution_log"), \
                patch("app.adb_transport.run_adb_command",
                      return_value=SimpleNamespace(returncode=0)) as back:
            result = executor._execute_inner(
                {"id": "task-1", "routine_key": routine_key},
                {"id": "slot-1"}, {}, None, None)
        return result, back

    def test_failed_routine_recovers_member_login_for_next_routine(self):
        body_calls = []

        def body(task, instance, options, stop_event, rules,
                 adb_path, adb_serial):
            body_calls.append(task["routine_key"])
            raise RuntimeError(
                "[alliance_tech_entry_not_found] Alliance Tech tile "
                "was not OCR-confirmed")

        # Pre: HUD.  Body strands on member-login and fails; post
        # isolation Backs member-login -> hub -> HUD.  The original
        # failure propagates unmasked.
        executor, screen = self._executor(
            [HUD, MEMBER_LOGIN, ALLIANCE_HUB, HUD], body)
        with patch("app.runtime_worker._resolve_direct_adb_target",
                   return_value=("adb", "127.0.0.1:5555")), \
                patch("app.licensing.require_routine_entitlement"), \
                patch("app.runtime_worker.record_execution_log"), \
                patch("app.adb_transport.run_adb_command",
                      return_value=SimpleNamespace(returncode=0)) as back:
            with self.assertRaisesRegex(
                    RuntimeError, "alliance_tech_entry_not_found"):
                executor._execute_inner(
                    {"id": "task-1", "routine_key": "alliance_support"},
                    {"id": "slot-1"}, {}, None, None)
        self.assertEqual(body_calls, ["alliance_support"])
        self.assertEqual(back.call_count, 2)
        self.assertEqual(screen.taps, [])

    def test_routine_body_never_runs_on_stranded_unknown_screen(self):
        body_calls = []

        def body(*args):
            body_calls.append(args)
            return {"success": True}

        # Pre: member-login -> Back -> unknown forever.  Isolation
        # parks named; the routine body never runs, zero routine taps.
        executor, screen = self._executor(
            [MEMBER_LOGIN, UNKNOWN], body)
        with patch("app.runtime_worker._resolve_direct_adb_target",
                   return_value=("adb", "127.0.0.1:5555")), \
                patch("app.licensing.require_routine_entitlement"), \
                patch("app.runtime_worker.record_execution_log"), \
                patch("app.adb_transport.run_adb_command",
                      return_value=SimpleNamespace(returncode=0)) as back:
            with self.assertRaises(RoutineIsolationError) as caught:
                executor._execute_inner(
                    {"id": "task-2", "routine_key": "mail"},
                    {"id": "slot-1"}, {}, None, None)
        self.assertEqual(caught.exception.code,
                         "routine_isolation_unknown_screen")
        self.assertEqual(body_calls, [])
        self.assertEqual(back.call_count, 1)  # member-login Back only
        self.assertEqual(screen.taps, [])

    def test_success_that_strands_screen_is_not_reported_success(self):
        def body(*args):
            return {"success": True, "executor": "fake"}

        executor, screen = self._executor([HUD, UNKNOWN], body)
        result, back = self._run(executor, routine_key="mail")
        self.assertFalse(result["success"])
        self.assertIn("routine_isolation_unknown_screen",
                      result["reason"])
        self.assertFalse(result["routine_isolation"]["recovered"])
        self.assertEqual(back.call_count, 0)  # never Back unknown
        self.assertEqual(screen.taps, [])

    def test_clean_routine_starts_and_ends_on_verified_hud(self):
        def body(*args):
            return {"success": True, "executor": "fake"}

        executor, screen = self._executor([HUD, HUD], body)
        result, back = self._run(executor, routine_key="mail")
        self.assertTrue(result["success"])
        self.assertTrue(result["routine_isolation"]["recovered"])
        self.assertEqual(result["routine_isolation"]["actions"], [])
        self.assertEqual(back.call_count, 0)
        self.assertEqual(screen.taps, [])


class MemberLogEvidenceTests(unittest.TestCase):
    def test_member_log_recovers_back_to_hud_despite_nest_scene(self):
        screen = ScriptedScreen([MEMBER_LOG, ALLIANCE_HUB, HUD])
        verdict = screen.recover()
        self.assertEqual(verdict["actions"][0]["screen"],
                         "alliance_member_login")
        self.assertEqual(screen.backs, 2)
        self.assertEqual(screen.taps, [])

    def test_member_log_is_not_hud_not_alliance_hub_in_arbiter(self):
        from app.destination_proof import prove_exit
        from app.scene_arbiter import arbitrate_scene
        obs = {"regions": MEMBER_LOG["regions"],
               "text": MEMBER_LOG["text"], "width": 900, "height": 1600}
        self.assertEqual(arbitrate_scene(obs)["scene"],
                         "alliance_member_log")
        self.assertFalse(prove_exit(obs)["proven"])
        hub = {"regions": ALLIANCE_HUB["regions"],
               "text": ALLIANCE_HUB["text"], "width": 900, "height": 1600}
        self.assertEqual(arbitrate_scene(hub)["scene"], "alliance")

    def test_fast_hud_vetoes_member_log_bottom_nav(self):
        from PIL import Image
        from app.screen_inspector import classify_nest_hud_fast
        image = Image.new("RGB", (900, 1600))
        regions = [
            {"label": label, "confidence": 92.0, "left": 80 + i * 150,
             "top": 1480, "width": 120, "height": 50}
            for i, label in enumerate(
                ["Quests", "Bag", "Mail", "Alliance", "More"])
        ] + [region("Member Log", top=80), region("No Logs", top=300)]
        self.assertIsNone(classify_nest_hud_fast(image, regions))

    def test_ui_brain_classifies_member_log_node(self):
        from PIL import Image
        from app.ui_brain import NODE_ANCHORS, SEEDED_EDGES, brain
        self.assertIn("alliance_member_log", NODE_ANCHORS)
        self.assertIn(("alliance_member_log", "alliance_hub", "Back"),
                      SEEDED_EDGES)
        with patch.object(brain, "record_node", return_value=None):
            result = brain.classify(
                Image.new("RGB", (900, 1600)),
                MEMBER_LOG["regions"] + HUD["regions"])
        self.assertEqual(result["node_id"], "alliance_member_log")
        self.assertGreaterEqual(result["confidence"], 55)

    def test_watchdog_recovery_limit_isolates_bot_off(self):
        from contextlib import contextmanager
        from app.watchdog import EmulatorWatchdog
        executed = []

        class FakeDB:
            def execute(self, sql, params):
                executed.append((sql, params))

        @contextmanager
        def fake_connect():
            yield FakeDB()

        with patch("app.watchdog.connect", fake_connect):
            self.assertTrue(
                EmulatorWatchdog._isolate_slot_for_operator_review(
                    "slot-1"))
        self.assertEqual(len(executed), 1)
        self.assertIn("bot_enabled=0", executed[0][0])
        self.assertEqual(executed[0][1][1], "slot-1")


if __name__ == "__main__":
    unittest.main()


class StrandedQuestScreenTests(unittest.TestCase):
    QUEST_NO_TABS = frame(
        ["Daily Quest", "Daily Quest Pts", "Milestone", "Reset in"],
        fingerprint="quest-no-tabs")

    def test_quest_page_without_tabs_recovers_by_back(self):
        decision = classify_recovery(self.QUEST_NO_TABS)
        self.assertEqual(decision["screen"], "known_quest_menu")
        self.assertEqual(decision["action"], "back")
        self.assertEqual(decision["code"], "stranded_quest_screen")
        screen = ScriptedScreen([self.QUEST_NO_TABS, HUD])
        verdict = screen.recover()
        self.assertTrue(verdict["recovered"])
        self.assertEqual(screen.backs, 1)
        self.assertEqual(screen.taps, [])

    def test_daily_quest_copy_alone_never_backs(self):
        decision = classify_recovery(frame(["Daily Quest"]))
        self.assertNotEqual(decision["action"], "back")

    def test_quest_back_no_progress_parks_stranded_label(self):
        screen = ScriptedScreen([self.QUEST_NO_TABS])
        with self.assertRaises(RoutineIsolationError) as ctx:
            screen.recover()
        self.assertEqual(ctx.exception.code, "stranded_quest_screen")
        self.assertEqual(screen.backs, 1)
        self.assertEqual(screen.taps, [])
