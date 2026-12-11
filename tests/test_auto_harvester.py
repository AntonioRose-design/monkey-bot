import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from PIL import Image

from app.auto_harvester import AutoHarvester, _Worker, canonical_button_label


def png_bytes(size=(960, 540), color=(30, 40, 55)):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class AutoHarvesterTests(unittest.TestCase):
    def test_canonical_button_labels_match_only_supported_game_actions(self):
        expected = {
            "Free": "Free",
            "CLAIM!": "Claim",
            "Hatch": "Hatch",
            "Train": "Train",
            "Gather": "Gather",
            "Search": "Search",
            "March": "March",
            "Shield": "Shield",
            "Heal": "Heal",
            "Help": "Help",
            "Close X": "Close X",
            "X": "Close X",
        }
        for raw, label in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(canonical_button_label(raw), label)
        self.assertIsNone(canonical_button_label("Building"))

    def test_changed_screen_is_saved_and_ocr_button_is_cropped_once(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker(
                instance_id="instance-123",
                adb_path="adb.exe",
                adb_port=5555,
                interval_seconds=2.0,
            )
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: (
                [{
                    "label": "Claim",
                    "left": 400,
                    "top": 200,
                    "width": 70,
                    "height": 32,
                    "confidence": 96.5,
                }],
                "available",
            )

            metadata = harvester._process_frame(worker.instance_id, png_bytes())

            self.assertIsNotNone(metadata)
            self.assertEqual(metadata["button_count"], 1)
            self.assertEqual(metadata["ocr_status"], "available")
            self.assertTrue((harvester.screens_dir / metadata["screen_file"]).is_file())
            button_file = metadata["buttons"][0]["file"]
            button_path = harvester.buttons_dir / button_file
            self.assertTrue(button_path.is_file())
            self.assertEqual(worker.screens_harvested, 1)
            self.assertEqual(worker.buttons_harvested, 1)

            duplicate = harvester._process_frame(worker.instance_id, png_bytes())
            self.assertIsNone(duplicate)
            self.assertEqual(worker.screens_harvested, 1)

            gallery = harvester.gallery()
            self.assertEqual(gallery["screen_count"], 1)
            self.assertEqual(gallery["button_count"], 1)
            self.assertEqual(gallery["buttons"][0]["label"], "Claim")
            self.assertIsNotNone(harvester.media_path("screens", metadata["screen_file"]))
            self.assertIsNotNone(harvester.media_path("buttons", button_file))
            self.assertIsNone(harvester.media_path("screens", "../outside.png"))

    def test_changed_frame_fingerprint_detects_different_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("instance-abc", "adb.exe", 5555, 2.0)
            harvester._workers[worker.instance_id] = worker
            harvester._ocr_regions = lambda _image: ([], "pytesseract_not_installed")
            first = harvester._process_frame(worker.instance_id, png_bytes(color=(0, 0, 0)))
            second = harvester._process_frame(worker.instance_id, png_bytes(color=(230, 230, 230)))
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertNotEqual(first["fingerprint"], second["fingerprint"])
            self.assertEqual(worker.screens_harvested, 2)


    def test_worker_pauses_without_emulator_and_does_not_spam_adb_offline_warnings(self):
        class StopAfterOneWait:
            def __init__(self):
                self.stopped = False
            def is_set(self):
                return self.stopped
            def wait(self, _seconds):
                self.stopped = True
                return True

        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            worker = _Worker("instance-offline", "adb.exe", 5620, 2.0)
            worker.stop_event = StopAfterOneWait()
            harvester._workers[worker.instance_id] = worker
            with patch.object(harvester, "_device_is_running", return_value=False), patch.object(harvester, "_capture_png") as capture, patch("app.auto_harvester.record_execution_log") as log:
                harvester._run(worker)

        capture.assert_not_called()
        self.assertEqual(worker.state, "stopped")
        messages = [call.args[3] for call in log.call_args_list if len(call.args) > 3]
        self.assertTrue(any("paused" in message.lower() for message in messages))
        self.assertFalse(any(call.args[2] == "WARN" for call in log.call_args_list if len(call.args) > 2))

    def test_capture_uses_resolved_adb_serial_without_connecting_to_a_guessed_port(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            capture = CompletedProcess(
                ["adb", "-s", "emulator-5554", "exec-out", "screencap", "-p"],
                0, stdout=png_bytes(), stderr=b"",
            )
            with patch("app.auto_harvester.subprocess.run", return_value=capture) as run:
                data = harvester._capture_png("adb.exe", "emulator-5554")
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[0],
                ["adb.exe", "-s", "emulator-5554", "exec-out", "screencap", "-p"],
            )

    def test_device_probe_checks_the_resolved_serial_without_a_connect_guess(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            result = CompletedProcess(
                ["adb.exe", "devices", "-l"], 0,
                stdout="List of devices attached\nemulator-5554 device product:test\n",
                stderr="",
            )
            with patch("app.auto_harvester.subprocess.run", return_value=result) as run:
                self.assertTrue(harvester._device_is_running("adb.exe", "emulator-5554"))
            run.assert_called_once_with(
                ["adb.exe", "devices", "-l"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=3, check=False,
            )

    def test_invalid_adb_image_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            harvester = AutoHarvester(Path(folder))
            capture = CompletedProcess(["adb"], 1, stdout=b"not a png", stderr=b"offline")
            with patch("app.auto_harvester.subprocess.run", return_value=capture):
                with self.assertRaisesRegex(RuntimeError, "offline"):
                    harvester._capture_png("adb.exe", "127.0.0.1:5555")


if __name__ == "__main__":
    unittest.main()
