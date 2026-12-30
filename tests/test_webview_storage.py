"""Remember-me regression: desktop shells must not run pywebview private.

pywebview defaults private_mode=True, wiping localStorage (where the
AccountMaster Supabase session lives) on every close, so Antonio had to
retype email/password on every Ant Legion Multiverse desktop launch despite
"Remember me" being checked.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.webview_storage import (
    configure_qt_profile,
    persistent_qt_view,
    start_webview,
    webview_storage_path,
)

ROOT = Path(__file__).resolve().parents[1]
LAUNCHERS = (
    "app/universe_desktop_launcher.py",
    "app/desktop_launcher.py",
    "app/multiplayer_launcher.py",
    "app/linux_desktop_launcher.py",
)


class FakeWebview:
    def __init__(self):
        self.calls = []

    def start(self, **kwargs):
        self.calls.append(kwargs)
        return "started"


class WebviewStorageTests(unittest.TestCase):
    def test_start_webview_disables_private_mode_with_stable_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"LOCALAPPDATA": tmp}
            with mock.patch.dict(os.environ, env, clear=False):
                fake = FakeWebview()
                self.assertEqual(start_webview(fake, "universe", debug=False), "started")
                # Close + reopen: same profile path, still not private.
                start_webview(fake, "universe", debug=False)
            first, second = fake.calls
            self.assertIs(first["private_mode"], False)
            self.assertEqual(first["storage_path"], second["storage_path"])
            self.assertTrue(Path(first["storage_path"]).is_dir())
            self.assertIn("universe", first["storage_path"])

    def test_remembered_session_survives_close_reopen(self):
        # Simulate the web app writing its Supabase session to localStorage
        # inside the profile, closing, and reopening the shell.
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                fake = FakeWebview()
                start_webview(fake, "universe")
                profile = Path(fake.calls[0]["storage_path"])
                (profile / "localstorage.json").write_text(
                    json.dumps({"sb-auth-token": "refresh-token"}), encoding="utf-8")
                start_webview(fake, "universe")  # reopen
                reopened = Path(fake.calls[1]["storage_path"])
            saved = json.loads((reopened / "localstorage.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["sb-auth-token"], "refresh-token")

    def test_each_shell_gets_its_own_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"LOCALAPPDATA": tmp}
            paths = {webview_storage_path(name, environ=env)
                     for name in ("universe", "monkeybot", "multiplayer")}
            self.assertEqual(len(paths), 3)

    def test_linux_path_uses_xdg_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = webview_storage_path("universe", environ={"XDG_DATA_HOME": tmp})
            self.assertEqual(path, Path(tmp) / "AntLegionUniverse" / "webview" / "universe")
            self.assertTrue(path.is_dir())

    def test_qt_profile_is_persistent(self):
        calls = {}

        class Profile:
            class PersistentCookiesPolicy:
                ForcePersistentCookies = "force"

            def setPersistentStoragePath(self, value):
                calls["storage"] = value

            def setCachePath(self, value):
                calls["cache"] = value

            def setPersistentCookiesPolicy(self, value):
                calls["cookies"] = value

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                path = configure_qt_profile(Profile(), "universe")
            self.assertEqual(calls["storage"], str(path))
            self.assertEqual(calls["cookies"], "force")

    def test_persistent_qt_view_uses_named_profile(self):
        made = {}

        class Profile:
            class PersistentCookiesPolicy:
                ForcePersistentCookies = "force"

            def __init__(self, name, parent=None):
                made["profile_name"] = name

            def setPersistentStoragePath(self, value):
                made["storage"] = value

            def setCachePath(self, value):
                pass

            def setPersistentCookiesPolicy(self, value):
                pass

        class Page:
            def __init__(self, profile, parent=None):
                made["page_profile"] = profile

        class View:
            def __init__(self, parent=None):
                pass

            def setPage(self, page):
                made["view_page"] = page

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                view = persistent_qt_view(View, Page, Profile, "universe", parent=object())
            self.assertEqual(made["profile_name"], "universe")
            self.assertIs(view._alu_page, made["view_page"])

    def test_no_launcher_starts_pywebview_in_private_mode(self):
        for rel in LAUNCHERS:
            source = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("webview.start(", source, rel)
            self.assertNotIn("private_mode=True", source, rel)
        for rel in LAUNCHERS[:3]:
            source = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("start_webview(", source, rel)
        for rel in ("app/universe_desktop_launcher.py", "app/multiplayer_launcher.py",
                    "app/linux_desktop_launcher.py"):
            source = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("persistent_qt_view(", source, rel)


if __name__ == "__main__":
    unittest.main()

class ShortcutRepairTests(unittest.TestCase):
    def test_universe_launcher_repairs_shortcuts_to_own_checkout(self):
        source = (ROOT / "app/universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("_repair_desktop_shortcuts", source)
        self.assertIn("ensure_desktop_icons(ROOT)", source)
        self.assertIn("create_desktop_shortcut.ps1", source)
        script = (ROOT / "scripts/create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        self.assertIn("app.universe_desktop_launcher", script)
        self.assertIn("WorkingDirectory", script)
