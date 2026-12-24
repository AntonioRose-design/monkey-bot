"""Routine startup speed: startup-frame reuse, wake-on-Run-Now, OCR warm."""
import threading
import time
import unittest
from unittest.mock import patch

from app.runtime_worker import DirectADBExecutor, DirectRuntimeManager


def _executor():
    ex = DirectADBExecutor.__new__(DirectADBExecutor)
    ex._startup_frames = {}
    ex._popup_capture_guard = set()
    ex._clock = time.monotonic
    ex._check_deadline = lambda *a, **k: None
    return ex


class StartupFrameReuseTests(unittest.TestCase):
    def test_fresh_startup_frame_reused_without_capture(self):
        ex = _executor()
        frame = {"image": object(), "regions": [], "text": "Alliance"}
        ex._startup_frames["slot1"] = (time.monotonic(), frame)
        with patch.object(ex, "_capture_inspection_raw",
                          side_effect=AssertionError("must not capture")):
            got = ex._capture_inspection("slot1", "adb", "serial")
        self.assertIs(got, frame)
        self.assertNotIn("slot1", ex._startup_frames)  # consumed once

    def test_stale_startup_frame_not_reused(self):
        ex = _executor()
        ex._startup_frames["slot1"] = (time.monotonic() - 30, {"stale": True})
        fresh = {"image": object(), "regions": [], "text": ""}
        with patch.object(ex, "_capture_inspection_raw", return_value=fresh), \
             patch.object(ex, "_apply_popup_interrupter", side_effect=lambda *a, **k: a[3]):
            got = ex._capture_inspection("slot1", "adb", "serial")
        self.assertIs(got, fresh)

    def test_tap_clears_startup_frame(self):
        ex = _executor()
        ex._startup_frames["slot1"] = (time.monotonic(), {"x": 1})
        with patch("app.adb_transport.run_adb_command") as run:
            run.return_value.returncode = 0
            ex._tap("adb", "127.0.0.1:5555", 10, 10)
        self.assertEqual(ex._startup_frames, {})


class WakeOnRunNowTests(unittest.TestCase):
    def test_run_once_wakes_active_worker(self):
        manager = DirectRuntimeManager.__new__(DirectRuntimeManager)
        manager._workers = {}
        manager._wake_events = {}
        manager._lock = threading.RLock()
        stop = threading.Event()
        worker = threading.Thread(target=stop.wait, args=(5,), daemon=True)
        worker.start()
        manager._workers["slot1"] = (stop, worker)
        slot = {"emulator_engine": "LDPlayer", "emulator_index": 0,
                "console_path": "C:/LDPlayer/ldconsole.exe",
                "adb_port": None, "endpoint": None, "status": "online"}
        import app.runtime_worker as rw
        with patch.object(DirectRuntimeManager, "enabled", return_value=True), \
             patch.object(rw, "connect") as connect:
            connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = slot
            result = manager.run_once("slot1", "task1")
        stop.set()
        self.assertTrue(result["queued"])
        self.assertTrue(manager._wake_events["slot1"].is_set())


class OcrWarmTests(unittest.TestCase):
    def test_warm_rapidocr_is_best_effort(self):
        from app.screen_inspector import warm_rapidocr
        warm_rapidocr()  # must never raise, model may be absent here


if __name__ == "__main__":
    unittest.main()
