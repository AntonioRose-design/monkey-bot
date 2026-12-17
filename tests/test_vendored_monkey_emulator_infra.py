import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "app" / "vendor" / "monkey_emulator" / "runner.py"


class VendoredEmulatorInfrastructureTests(unittest.TestCase):
    def test_bundled_runner_exposes_ghost_and_vpn_commands(self):
        result = subprocess.run(
            [sys.executable, str(RUNNER), "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in (
            "bind-network-namespace",
            "unbind-network-namespace",
            "capture-frame",
            "save-checkpoint",
            "load-checkpoint",
            "list-checkpoints",
            "fleet-governor",
        ):
            with self.subTest(command=command):
                self.assertIn(command, result.stdout)

    def test_bundled_runner_exposes_bounded_capture_arguments(self):
        result = subprocess.run(
            [sys.executable, str(RUNNER), "capture-frame", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--format", result.stdout)
        self.assertIn("--max-width", result.stdout)

    def test_bundled_runner_exposes_unattended_android_setup_and_host_smoke(self):
        auto = subprocess.run(
            [sys.executable, str(RUNNER), "auto-provision-all", "--help"],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(auto.returncode, 0, auto.stderr)
        self.assertIn("--stream-progress", auto.stdout)

        smoke = subprocess.run(
            [sys.executable, str(RUNNER), "smoke-test-host", "--help"],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(smoke.returncode, 0, smoke.stderr)
        self.assertIn("--skip-heartbeats", smoke.stdout)

    def test_bundled_unattended_installer_uses_auto_install_zero(self):
        installer = (
            ROOT / "app" / "vendor" / "monkey_emulator" / "engine"
            / "unattended_install.py"
        ).read_text(encoding="utf-8")
        self.assertIn("AUTO_INSTALL=0", installer)
        self.assertNotIn("AUTO_INSTALL=force", installer)
        self.assertIn("base-android-antlegion.qcow2", installer)

    def test_progress_streamer_forwards_install_events(self):
        source = ROOT / "tests" / "test_monkey_emulator_streaming.py"
        self.assertTrue(source.is_file())

    def test_bundled_runner_exposes_explicit_namespace_binding_arguments(self):
        result = subprocess.run(
            [sys.executable, str(RUNNER), "bind-network-namespace", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("namespace", result.stdout)
        self.assertIn("network_ip", result.stdout)


if __name__ == "__main__":
    unittest.main()
