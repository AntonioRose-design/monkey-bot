"""Auto-Capture / Auto-Explore stop toggle + frame dedupe (Beard).

Live defect 2026-12-25: Auto Capture Learn Screens said Running every
2 seconds with no working stop, likely re-saving the same HUD, and
Auto-Explore was disabled while running with no stop at all.
"""
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.auto_harvester import AutoHarvester, _ExplorationWorker, _Worker


def png_bytes(color=(30, 40, 55)):
    buffer = BytesIO()
    Image.new("RGB", (960, 540), color).save(buffer, format="PNG")
    return buffer.getvalue()


def region(label):
    return {
        "label": label, "left": 300, "top": 180,
        "width": 70, "height": 30, "confidence": 95.0,
    }


@contextmanager
def no_active_routine():
    class _Db:
        def execute(self, *_args):
            return self

        def fetchone(self):
            return None

    @contextmanager
    def connect():
        yield _Db()

    with patch("app.database.connect", connect):
        yield


class CaptureDedupeTests(unittest.TestCase):
    def test_force_ocr_never_resaves_same_layout_and_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("slot-1", "adb.exe", 5555, 2.0)
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: ([region("Claim")], "available")

            first = harvester._process_frame(
                worker.instance_id, png_bytes(), force_ocr=True,
            )
            self.assertIsNotNone(first)
            # The old bug: force_ocr bypassed every dedupe check, so the
            # same HUD was saved again and again while work was active.
            for _ in range(5):
                self.assertIsNone(harvester._process_frame(
                    worker.instance_id, png_bytes(), force_ocr=True,
                ))

            status = harvester.status(worker.instance_id)
            self.assertEqual(status["frames_captured"], 6)
            self.assertEqual(status["unique_screens"], 1)
            self.assertEqual(status["duplicates_skipped"], 5)
            self.assertEqual(len(list(harvester.screens_dir.glob("*.png"))), 1)

    def test_new_label_on_known_layout_still_learns(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("slot-1", "adb.exe", 5555, 2.0)
            harvester._workers[worker.instance_id] = worker
            labels = ["Claim"]
            harvester._ocr_regions = lambda _image: (
                [region(labels[0])], "available",
            )
            self.assertIsNotNone(harvester._process_frame(
                worker.instance_id, png_bytes(), force_ocr=True,
            ))
            labels[0] = "Close X"
            second = harvester._process_frame(
                worker.instance_id, png_bytes(), force_ocr=True,
            )
            self.assertIsNotNone(second)
            self.assertEqual(second["buttons"][0]["label"], "Close X")
            self.assertEqual(harvester.status(worker.instance_id)["unique_screens"], 2)


class CaptureStopTests(unittest.TestCase):
    def test_start_then_stop_loop_promptly_and_counts_duplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("slot-1", "adb.exe", 5555, 0.05)
            worker.adb_serial = "127.0.0.1:5555"
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: ([region("Claim")], "available")
            thread = threading.Thread(
                target=harvester._run, args=(worker,), daemon=True,
            )
            worker.thread = thread
            with patch.object(
                harvester, "_device_is_running", return_value=True,
            ), patch.object(
                harvester, "_capture_png", return_value=png_bytes(),
            ), patch(
                "app.auto_harvester.record_execution_log",
            ), no_active_routine():
                thread.start()
                deadline = time.time() + 5
                while worker.frames_captured < 4 and time.time() < deadline:
                    time.sleep(0.02)
                self.assertGreaterEqual(worker.frames_captured, 4)
                status = harvester.stop(worker.instance_id)

            self.assertFalse(thread.is_alive())
            self.assertFalse(status["active"])
            self.assertEqual(status["state"], "stopped")
            self.assertEqual(status["unique_screens"], 1)
            self.assertGreaterEqual(status["duplicates_skipped"], 3)
            self.assertEqual(
                status["frames_captured"],
                status["unique_screens"] + status["duplicates_skipped"],
            )
            self.assertEqual(len(list(harvester.screens_dir.glob("*.png"))), 1)


class ExploreStopTests(unittest.TestCase):
    def test_stop_explore_halts_before_next_target(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _ExplorationWorker("slot-1", "adb.exe", "127.0.0.1:5555")
            harvester._explorers[worker.instance_id] = worker

            def capture_then_stop(_worker):
                _worker.stop_event.set()
                return Image.new("RGB", (960, 540)), [], None

            with patch.object(
                harvester, "_capture_exploration_frame",
                side_effect=capture_then_stop,
            ), patch("app.auto_harvester.record_execution_log"):
                harvester._run_exploration(worker)

            self.assertEqual(worker.state, "stopped")
            self.assertEqual(worker.targets_visited, 0)
            self.assertIsNone(worker.current_target)
            status = harvester.explore_status(worker.instance_id)
            self.assertFalse(status["active"])
            self.assertEqual(status["state"], "stopped")

    def test_stop_exploration_sets_event_and_reports_stopped(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _ExplorationWorker("slot-1", "adb.exe", "127.0.0.1:5555")
            harvester._explorers[worker.instance_id] = worker
            thread = threading.Thread(
                target=lambda: worker.stop_event.wait(5), daemon=True,
            )
            worker.thread = thread
            worker.state = "running"
            thread.start()
            status = harvester.stop_exploration(worker.instance_id)
            self.assertTrue(worker.stop_event.is_set())
            self.assertFalse(thread.is_alive())
            self.assertFalse(status["active"])


class StopToggleUiTests(unittest.TestCase):
    def test_running_controls_become_enabled_stop_buttons(self):
        html = (
            Path(__file__).resolve().parents[1]
            / "app" / "static" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn("Stop Auto-Capture", html)
        self.assertIn("Stop Auto-Explore", html)
        self.assertIn("/stop-explore", html)
        self.assertIn("Duplicates skipped", html)
        # Clean replacement: the old checkbox and disabled-while-running
        # explore button are gone, not layered over.
        self.assertNotIn('type="checkbox" id="harvestToggle"', html)
        self.assertNotIn("startAutoExplore", html)


if __name__ == "__main__":
    unittest.main()
