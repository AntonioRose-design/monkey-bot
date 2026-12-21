import threading
import unittest

from PIL import Image

from app.popup_interrupter import PopupBlockedError
from app.routines.base import BaseRoutineStateMachine
from app.runtime_worker import DirectADBExecutor, classify_failure
from app.wait_for_condition import (
    WaitStoppedError, WaitTimeoutError, wait_for_condition,
)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def scripted(frames):
    queue = list(frames)
    def capture():
        return queue.pop(0) if len(queue) > 1 else queue[0]
    return capture


class PrimitiveTests(unittest.TestCase):
    def test_condition_met_immediately_no_sleep_floor(self):
        clock = FakeClock()
        result = wait_for_condition(
            scripted([{"scene": "mail"}]),
            lambda i: i["scene"] == "mail",
            clock=clock, sleep=clock.sleep)
        self.assertEqual(result.polls, 1)
        self.assertEqual(result.elapsed_seconds, 0.0)
        self.assertEqual(clock.sleeps, [])

    def test_condition_met_after_polls_with_adaptive_interval(self):
        clock = FakeClock()
        frames = [{"scene": "nest"}, {"scene": "nest"},
                  {"scene": "nest"}, {"scene": "mail"}]
        result = wait_for_condition(
            scripted(frames), lambda i: i["scene"] == "mail",
            clock=clock, sleep=clock.sleep)
        self.assertEqual(result.polls, 4)
        self.assertEqual(len(clock.sleeps), 3)
        self.assertLess(clock.sleeps[0], clock.sleeps[1])
        self.assertLessEqual(max(clock.sleeps), 0.50)

    def test_timeout_is_transient_with_last_scene(self):
        clock = FakeClock()
        with self.assertRaises(WaitTimeoutError) as ctx:
            wait_for_condition(
                scripted([{"vision_intelligence_v4":
                           {"scene": "monetization_overlay"}}]),
                lambda i: False, timeout=1.0,
                clock=clock, sleep=clock.sleep,
                description="expected scene")
        self.assertEqual(ctx.exception.last_scene, "monetization_overlay")
        self.assertIsNotNone(ctx.exception.last_inspection)
        # Even naming a monetization scene, a wait timeout tapped
        # nothing and must retry transient, never safety-suppress.
        self.assertEqual(classify_failure(str(ctx.exception)), "transient")

    def test_stop_event_interrupts_wait(self):
        clock = FakeClock()
        stop = threading.Event()
        stop.set()
        with self.assertRaises(WaitStoppedError):
            wait_for_condition(
                scripted([{"scene": "nest"}]), lambda i: True,
                stop_event=stop, clock=clock, sleep=clock.sleep)

    def test_stop_set_during_wait_interrupts(self):
        clock = FakeClock()
        stop = threading.Event()
        def sleep_and_stop(seconds):
            clock.sleep(seconds)
            stop.set()
        with self.assertRaises(WaitStoppedError):
            wait_for_condition(
                scripted([{"scene": "nest"}]), lambda i: False,
                timeout=8.0, stop_event=stop,
                clock=clock, sleep=sleep_and_stop)

    def test_popup_park_during_wait_propagates_transient(self):
        clock = FakeClock()
        calls = {"n": 0}
        def capture():
            calls["n"] += 1
            if calls["n"] == 2:
                raise PopupBlockedError("offer_monetization", "no safe X")
            return {"scene": "nest"}
        with self.assertRaises(PopupBlockedError) as ctx:
            wait_for_condition(
                capture, lambda i: i["scene"] == "mail",
                clock=clock, sleep=clock.sleep)
        self.assertEqual(classify_failure(str(ctx.exception)), "transient")


class ExecutorWaitTests(unittest.TestCase):
    def _executor(self, frames, clock):
        executor = object.__new__(DirectADBExecutor)
        executor._clock = clock
        executor._sleep = clock.sleep
        capture = scripted(frames)
        executor._capture_inspection = lambda *a, **k: capture()
        executor._capture_fast_inspection = lambda *a, **k: capture()

        class V4:
            @staticmethod
            def verify_transition(expected, actual, source, confidence):
                return {
                    "matched": expected == actual,
                    "interruption": actual in {"monetization_overlay",
                                               "modal_dialog"},
                    "unexpected": expected != actual,
                    "uncertain": actual == "unknown",
                }
        executor.vision_intelligence_v4 = V4()
        return executor

    def _frame(self, scene, fingerprint):
        return {"fingerprint": fingerprint,
                "vision_intelligence_v4": {"scene": scene,
                                           "confidence": 0.95}}

    def test_post_tap_waits_for_expected_scene(self):
        clock = FakeClock()
        executor = self._executor(
            [self._frame("nest_overview", "a"),
             self._frame("nest_overview", "a"),
             self._frame("mail", "b")], clock)
        after = executor._wait_post_tap(
            "i", "adb", "s", before=self._frame("nest_overview", "a"),
            expected_scene="mail", source_scene="nest_overview",
            require_transition=True, timeout=8.0, region_label="Mail")
        self.assertEqual(after["vision_intelligence_v4"]["scene"], "mail")
        self.assertGreater(clock.now, 0)

    def test_post_tap_fast_transition_no_sleep(self):
        clock = FakeClock()
        executor = self._executor([self._frame("mail", "b")], clock)
        executor._wait_post_tap(
            "i", "adb", "s", before=self._frame("nest_overview", "a"),
            expected_scene="mail", source_scene="nest_overview",
            require_transition=True, timeout=8.0, region_label="Mail")
        self.assertEqual(clock.sleeps, [])

    def test_post_tap_timeout_returns_freshest_frame(self):
        clock = FakeClock()
        executor = self._executor([self._frame("nest_overview", "a")], clock)
        after = executor._wait_post_tap(
            "i", "adb", "s", before=self._frame("nest_overview", "a"),
            expected_scene="mail", source_scene="nest_overview",
            require_transition=True, timeout=1.0, region_label="Mail")
        self.assertEqual(after["vision_intelligence_v4"]["scene"],
                         "nest_overview")

    def test_post_tap_interruption_settles_immediately(self):
        clock = FakeClock()
        executor = self._executor(
            [self._frame("monetization_overlay", "p")], clock)
        after = executor._wait_post_tap(
            "i", "adb", "s", before=self._frame("nest_overview", "a"),
            expected_scene="mail", source_scene="nest_overview",
            require_transition=True, timeout=8.0, region_label="Mail")
        self.assertEqual(after["vision_intelligence_v4"]["scene"],
                         "monetization_overlay")
        self.assertEqual(clock.sleeps, [])


class FlyerWaitTests(unittest.TestCase):
    def _machine(self, region_frames, clock, stop_event=None):
        queue = list(region_frames)
        def inspect():
            return queue.pop(0) if len(queue) > 1 else queue[0]
        return BaseRoutineStateMachine(
            "mail", capture=lambda: Image.new("RGB", (100, 200)),
            tap=lambda x, y, label: None, swipe=lambda *a, **k: None,
            inspect=inspect, clock=clock, sleeper=clock.sleep,
            stop_event=stop_event)

    def test_wait_for_text_ignores_pre_tap_bottom_nav_label(self):
        clock = FakeClock()
        machine = self._machine([
            [{"label": "Mail"}, {"label": "Bag"}],          # nest, pre-transition
            [{"label": "Mail"}, {"label": "System"}],       # mail screen
        ], clock)
        text, _ = machine.wait_for_text(
            ("mail",), description="Mail header",
            before_text="Mail Bag")
        self.assertIn("System", text)
        self.assertEqual(len(clock.sleeps), 1)

    def test_wait_for_text_timeout_transient(self):
        clock = FakeClock()
        machine = self._machine([[{"label": "Bag"}]], clock)
        with self.assertRaises(WaitTimeoutError) as ctx:
            machine.wait_for_text(("mail",), timeout=1.0)
        self.assertEqual(classify_failure(str(ctx.exception)), "transient")

    def test_wait_for_change_never_raises_on_timeout(self):
        clock = FakeClock()
        machine = self._machine([[{"label": "Same"}]], clock)
        text, _ = machine.wait_for_change("Same", timeout=1.0)
        self.assertEqual(text, "Same")

    def test_flyer_wait_respects_stop_event(self):
        clock = FakeClock()
        stop = threading.Event()
        stop.set()
        machine = self._machine([[{"label": "Mail"}]], clock, stop)
        with self.assertRaises(WaitStoppedError):
            machine.wait_for_text(("mail",))


if __name__ == "__main__":
    unittest.main()
