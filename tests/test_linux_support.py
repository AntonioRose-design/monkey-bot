import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.auto_harvester import AutoHarvester
from app.vision_intelligence import _tesseract_command as vision_tesseract_command
from app.emulator_scanner import (
    _scan_linux_emulators_with_status,
    connect_adb_device,
)


class LinuxEmulatorScannerTests(unittest.TestCase):
    def test_discovers_waydroid_genymotion_avd_and_generic_adb(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            avd = root / ".android" / "avd"
            avd.mkdir(parents=True)
            (avd / "Pixel_8.ini").write_text("avd.ini.displayname=Pixel 8 API 35\n", encoding="utf-8")
            adb_output = (
                "List of devices attached\n"
                "192.168.240.112:5555 device product:waydroid model:Waydroid\n"
                "127.0.0.1:5555 device product:geny model:Pixel_Geny\n"
                "emulator-5554 device product:sdk model:Pixel_8\n"
                "192.168.1.44:5555 device product:phone model:Galaxy_S24\n"
            )

            def which(command):
                return {
                    "adb": "/usr/bin/adb",
                    "waydroid": "/usr/bin/waydroid",
                    "gmtool": "/opt/genymobile/genymotion/gmtool",
                }.get(command)

            def run_with_status(argv, timeout=12):
                if argv[0] == "/usr/bin/waydroid" and argv[1] == "status":
                    return "Session: RUNNING\nContainer: RUNNING\nIP address: 192.168.240.112\n", True
                if argv[0] == "/usr/bin/waydroid":
                    return "Session is running", True
                if argv[0].endswith("gmtool"):
                    return "Pixel Geny (12345678-1234-1234-1234-123456789abc)\n", True
                return "", False

            with patch("app.emulator_scanner.Path.home", return_value=root), \
                 patch("app.emulator_scanner.shutil.which", side_effect=which), \
                 patch("app.emulator_scanner._run", return_value=adb_output), \
                 patch("app.emulator_scanner._run_with_status", side_effect=run_with_status):
                records, _ = _scan_linux_emulators_with_status()

        names = [record["name"] for record in records]
        self.assertTrue(any(name.startswith("[Waydroid]") for name in names), names)
        self.assertTrue(any(name.startswith("[Geny]") for name in names), names)
        self.assertTrue(any(name == "[AVD] Pixel 8 API 35" or name == "[AVD] Pixel 8" for name in names), names)
        self.assertTrue(any(name.startswith("[ADB] Galaxy S24") for name in names), names)
        self.assertEqual(len({record["discovery_key"] for record in records}), len(records))

    def test_connect_adb_device_validates_endpoint_and_uses_argument_vector(self):
        # Canonical binary first: the old Linux/PATH-only resolution
        # could pick a second adb client that kills the shared-port
        # server, so connect must go through find_monkeybot_adb.
        with patch("app.emulator_scanner.LINUX_HOST", True), \
             patch("app.emulator_scanner.find_monkeybot_adb", return_value="/usr/bin/adb"), \
             patch("app.emulator_scanner._run_with_status", return_value=("connected to 192.168.1.10:5555", True)) as run:
            output = connect_adb_device("192.168.1.10:5555")
        self.assertIn("connected", output)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/adb", "connect", "192.168.1.10:5555"])

    def test_connect_adb_device_rejects_invalid_host_port(self):
        with self.assertRaises(ValueError):
            connect_adb_device("192.168.1.10;rm -rf /:5555")
        with self.assertRaises(ValueError):
            connect_adb_device("192.168.1.10:70000")

    def test_harvester_and_vision_resolve_linux_tesseract_paths(self):
        def is_file(path):
            return str(path).replace("\\", "/").endswith("/usr/local/bin/tesseract")

        with patch("app.auto_harvester.sys.platform", "linux"), \
             patch("app.auto_harvester.shutil.which", return_value=None), \
             patch("app.auto_harvester.Path.is_file", is_file):
            self.assertTrue(AutoHarvester._tesseract_command().replace("\\", "/").endswith("/usr/local/bin/tesseract"))
        with patch("app.vision_intelligence.sys.platform", "linux"), \
             patch("app.vision_intelligence.shutil.which", return_value=None), \
             patch("app.vision_intelligence.Path.is_file", is_file):
            self.assertTrue(vision_tesseract_command().replace("\\", "/").endswith("/usr/local/bin/tesseract"))


if __name__ == "__main__":
    unittest.main()
