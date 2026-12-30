"""Launcher execution-path tests (Beard).

The desktop launcher module uses relative imports, so every launcher
must start it as a module (``python -m app.desktop_launcher``) from the
repo root. Starting it by file path (``app/desktop_launcher.py``) dies
with ``ImportError: attempted relative import with no known parent
package`` -- PC-verified 2026-12-27. These tests pin the module form on
every Windows/Linux/browser-adjacent launcher surface and prove the
module spec resolves the way ``-m`` resolves it.
"""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Launcher surfaces that start a desktop module, with the module each
# must launch via -m (never by executed .py path).
MODULE_LAUNCHERS = {
    "MonkeyBot-Desktop.bat": "-m app.desktop_launcher",
    "scripts/create_desktop_shortcut.ps1": "-m app.desktop_launcher",
    "install_windows.ps1": "-m app.desktop_launcher",
    "installer/MonkeyBot.iss": "-m app.universe_desktop_launcher",
    "scripts/launch_monkeybot_linux.sh": "-m app.linux_desktop_launcher",
    "Create-Ant-Legion-Multiverse-Desktop.sh": "-m app.universe_desktop_launcher",
    # install_linux.sh passes the module to its entry writer, which
    # emits Exec=... -m $module; pin both halves.
    "install_linux.sh": "-m $module",
    # packaging launcher defaults MODULE and execs -m "$MODULE".
    "packaging/linux/monkeybot-launcher.sh": '-m "$MODULE"',
}

EXECUTED_PATH_FORMS = (
    "app\\desktop_launcher.py",
    "app/desktop_launcher.py",
    "app\\universe_desktop_launcher.py",
    "app/universe_desktop_launcher.py",
    "app\\linux_desktop_launcher.py",
    "app/linux_desktop_launcher.py",
    "app\\multiplayer_launcher.py",
    "app/multiplayer_launcher.py",
)


def _executable_text(text):
    """Launcher text with comment lines removed.

    A comment may name a launcher file (create_desktop_shortcut.ps1
    documents its callers, including app/desktop_launcher.py) without
    executing it; only executable lines can launch by file path.
    Comment markers: # (ps1/sh), ; (iss), :: and REM (bat).
    """
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("#", ";", "::")):
            continue
        if stripped.upper() == "REM" or stripped.upper().startswith("REM "):
            continue
        kept.append(line)
    return "\n".join(kept)


class LauncherModuleFormTests(unittest.TestCase):
    def test_every_launcher_starts_its_module_with_dash_m(self):
        for relative, launch_form in MODULE_LAUNCHERS.items():
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn(launch_form, text, relative)
        # The two indirect launchers must still name the real module.
        self.assertIn(
            '"app.linux_desktop_launcher"',
            (ROOT / "install_linux.sh").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "app.linux_desktop_launcher",
            (ROOT / "packaging/linux/monkeybot-launcher.sh").read_text(encoding="utf-8"),
        )

    def test_no_launcher_executes_a_launcher_by_file_path(self):
        for relative in MODULE_LAUNCHERS:
            text = _executable_text((ROOT / relative).read_text(encoding="utf-8"))
            for form in EXECUTED_PATH_FORMS:
                self.assertNotIn(form, text, f"{relative} executes {form}")

    def test_comment_naming_a_launcher_file_is_not_execution(self):
        # Regression: the ps1 header comment naming its caller
        # app/desktop_launcher.py failed this suite on Ubuntu+Windows.
        sample = '# callers: app/desktop_launcher.py\nArgs = "-m app.desktop_launcher"\n'
        self.assertNotIn("app/desktop_launcher.py", _executable_text(sample))
        # An executable file-path launch must still be caught.
        bad = 'start "" ".venv\\Scripts\\pythonw.exe" "app\\desktop_launcher.py"\n'
        self.assertIn("app\\desktop_launcher.py", _executable_text(bad))

    def test_desktop_bat_runs_from_repo_root_before_module_launch(self):
        bat = (ROOT / "MonkeyBot-Desktop.bat").read_text(encoding="utf-8")
        self.assertLess(bat.index('cd /d "%BOT_DIR%"'), bat.index("-m app.desktop_launcher"))
        self.assertIn('start "" ".venv\\Scripts\\pythonw.exe" -m app.desktop_launcher', bat)

    def test_module_spec_resolves_the_way_dash_m_resolves_it(self):
        # find_spec mirrors `python -m app.desktop_launcher` resolution
        # (package context present) without executing the launcher.
        spec = importlib.util.find_spec("app.desktop_launcher")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.name, "app.desktop_launcher")
        self.assertTrue(Path(spec.origin).is_file())


if __name__ == "__main__":
    unittest.main()
