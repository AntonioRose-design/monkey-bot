"""Regression tests for Linux API boot resilience and native Qt Chromium."""
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LinuxApiBootGuardTests(unittest.TestCase):
    def test_fastapi_app_imports_when_pillow_is_unavailable(self):
        script = r"""
import importlib.abc
import sys
class BlockPillow(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL."):
            raise ModuleNotFoundError("Pillow intentionally blocked by Linux boot test")
        return None
sys.meta_path.insert(0, BlockPillow())
import app.main
assert app.main.app is not None
assert any(getattr(route, "path", None) == "/api/health" for route in app.main.app.routes)
print("FastAPI import succeeded without Pillow")
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FastAPI import succeeded without Pillow", result.stdout)

    def test_optional_image_imports_are_guarded(self):
        paths = (
            "app/auto_harvester.py",
            "app/event_center_suite.py",
            "app/ui_brain.py",
            "app/watchdog.py",
            "app/vision_detectors.py",
            "app/vision_intelligence.py",
            "app/vision_intelligence_v3.py",
            "app/vision_intelligence_v4.py",
            "app/vision_intelligence_v5.py",
        )
        for relative in paths:
            with self.subTest(path=relative):
                source = (ROOT / relative).read_text(encoding="utf-8")
                self.assertIn("except ImportError", source)
                self.assertIn("from PIL import", source)

    def test_linux_launcher_logs_uvicorn_and_loads_http_origin(self):
        source = (ROOT / "app" / "linux_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('.local" / "share" / "MonkeyBot" / "linux-launcher.log', source)
        self.assertIn('stderr=subprocess.STDOUT', source)
        self.assertIn('stdout=server_log', source)
        self.assertIn('"-k"', source)
        self.assertIn('"-TERM"', source)
        self.assertIn('fuser = shutil.which("fuser")', source)
        self.assertIn('from PyQt6.QtWebEngineWidgets import QWebEngineView', source)
        self.assertIn("persistent_qt_view(QWebEngineView, QWebEnginePage, QWebEngineProfile, 'monkeybot', window)", source)
        self.assertIn('return app.exec()', source)
        self.assertIn('_launch_qt_window(f"{BASE_URL}/?v={commit}")', source)
        self.assertNotIn("file://", source)
        self.assertLess(source.index('_wait_for_api(timeout=STARTUP_TIMEOUT_SECONDS, server=server)'), source.index('_launch_qt_window(f"{BASE_URL}/?v={commit}")'))
        self.assertIn('except ImportError as exc:', source)
        self.assertIn('PyQt6-WebEngine is required for the native MonkeyBot Linux desktop window', source)
        self.assertNotIn('xdg-open', source)
        self.assertNotIn('http://localhost:8000', source)
        self.assertIn("response.status == 200", source)
        self.assertIn("STARTUP_TIMEOUT_SECONDS = 5.0", source)
        script = (ROOT / "scripts" / "launch_monkeybot_linux.sh").read_text(encoding="utf-8")
        self.assertIn("-m app.linux_desktop_launcher", script)

    def test_linux_installer_installs_required_wheels_and_verifies_app_import(self):
        installer = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        # Runtime deps come from requirements.txt (single source of truth);
        # the dev toolchain (requirements-dev: ruff/mypy/playwright/httpx)
        # must not land on a user machine.
        self.assertIn("-r requirements.txt", installer)
        self.assertNotIn("requirements-dev", installer)
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        for package in ("fastapi", "uvicorn[standard]", "pillow"):
            with self.subTest(package=package):
                self.assertIn(package, requirements)
        for package in ("pytesseract", "PyQt6-WebEngine"):
            with self.subTest(package=package):
                self.assertIn(package, installer)
        self.assertIn('import app.main; print(\'MonkeyBot FastAPI import: OK\')', installer)


if __name__ == "__main__":
    unittest.main()
