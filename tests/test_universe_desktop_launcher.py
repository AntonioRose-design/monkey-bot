import unittest
from pathlib import Path

from app.universe_desktop_launcher import (
    TITLE, UNIVERSE_URL, HOST, PORT, HEALTH_URL, SPLASH_HTML, ICON_PNG,
)


ROOT = Path(__file__).resolve().parents[1]


class UniverseDesktopLauncherTests(unittest.TestCase):
    def test_launcher_targets_the_multiverse_portal_and_local_bridge(self):
        self.assertEqual(TITLE, "Ant Legion Multiverse")
        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(PORT, 8000)
        self.assertEqual(HEALTH_URL, "http://127.0.0.1:8000/api/health")
        launcher_src = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('or "https://ant-legion-multiverse.pages.dev")', launcher_src)
        self.assertTrue(UNIVERSE_URL.startswith("https://"))

    def test_splash_contains_all_requested_branding_and_live_startup_steps(self):
        for phrase in (
            "ANT LEGION MULTIVERSE",
            "ALL UNIVERSES • ONE LEGION",
            "CO-FOUNDERS BEARD / MONKEY PRESENT",
            "CO-FOUNDERS BEARD / MONKEY PRESENT",
            "Initializing Local Execution Engine...",
            "Connecting Multiverse Bridge...",
            "Loading Ant Legion Multiverse...",
            "window.setProgress",
            "0%",
        ):
            self.assertIn(phrase, SPLASH_HTML)
        # Approved nine-planet art, whole scene, no localhost jargon.
        self.assertIn("object-fit:contain", SPLASH_HTML)
        self.assertNotIn("localhost", SPLASH_HTML)
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("multiverse-loading.webp", launcher)
        self.assertTrue((ROOT / "assets" / "multiverse-loading.webp").is_file())
        self.assertIn("data:image/webp;base64,", SPLASH_HTML)

    def test_splash_has_no_crown_and_uses_founder_credit_above_title(self):
        self.assertNotIn("♛", SPLASH_HTML)
        self.assertNotIn('class="crest"', SPLASH_HTML)
        self.assertIn("CO-FOUNDERS BEARD / MONKEY PRESENT", SPLASH_HTML)
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("PORTAL AVAILABLE — LOCAL ENGINE STARTING", launcher)
        self.assertIn("2.4 - (time.monotonic() - start)", launcher)
        self.assertIn("elapsed >= 2.4", launcher)

    def test_icon_is_generated_by_installer_and_native_window_uses_it(self):
        self.assertEqual(ICON_PNG, ROOT / "assets" / "icons" / "ant_legion_multiverse.png")
        generator = (ROOT / "scripts" / "generate_universe_icons.py").read_text(encoding="utf-8")
        # Clean replacement: embedded approved art only, no drawn
        # fallback functions layered underneath.
        self.assertIn("embedded_approved_icon(name) for name in EMBEDDED_APPROVED", generator)
        self.assertNotIn("fallback()", generator)
        self.assertNotIn("_draw_icon", generator)
        self.assertIn('png = OUT / f"{stem}.png"', generator)
        self.assertIn('ico = OUT / f"{stem}.ico"', generator)
        self.assertIn('(24, 24)', generator)
        self.assertIn('(128, 128)', generator)
        self.assertIn('"ant_legion_multiverse":', generator)
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("_apply_windows_window_icon(ROOT / \"assets\" / \"icons\" / \"ant_legion_multiverse.ico\")", launcher)
        self.assertIn("QIcon(str(ICON_PNG))", launcher)

    def test_universe_local_engine_process_does_not_flash_a_windows_console(self):
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)', launcher)
        vendor = (ROOT / "app" / "vendor" / "monkey_emulator" / "engine" / "bootstrap.py").read_text(encoding="utf-8")
        self.assertIn("def _run_hidden(", vendor)
        self.assertIn("def _popen_hidden(", vendor)
        self.assertIn('"CREATE_NO_WINDOW"', vendor)

    def test_windows_and_linux_native_backends_are_explicit(self):
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("import webview", launcher)
        self.assertIn("from PyQt6.QtWebEngineWidgets import QWebEngineView", launcher)
        self.assertIn("return _run_windows() if os.name == \"nt\" else _run_linux()", launcher)

    def test_all_universe_windows_keep_native_os_title_bar_controls(self):
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("frameless=False", launcher)
        self.assertNotIn("FramelessWindowHint", launcher)
        self.assertNotIn("easy_drag=True", launcher)

    def test_existing_local_execution_engine_is_reused_instead_of_double_binding_port(self):
        launcher = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("engine_already_running = _health_ready(timeout=0.15)", launcher)
        self.assertIn("if not engine_already_running:", launcher)
        self.assertIn("Reuse that engine rather than binding port 8000 twice", launcher)

    def test_linux_and_windows_installers_register_the_universe_app(self):
        linux = (ROOT / "Create-Ant-Legion-Multiverse-Desktop.sh").read_text(encoding="utf-8")
        windows = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("ant-legion-multiverse.desktop", linux)
        self.assertIn("ant-legion-multiverse.desktop", linux)
        self.assertIn("@{ Name = 'Ant Legion Multiverse'", windows)
        # Clean-replace: pre-rename shortcut is removed, not duplicated.
        self.assertIn("'Ant Legion Universe.lnk'", windows)
        self.assertIn("$app.Name + '.lnk'", windows)
        self.assertIn("$shortcut.IconLocation", windows)
        self.assertIn("app.universe_desktop_launcher", linux + windows)

    def test_api_route_is_present_and_origin_limited(self):
        api = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("@app.post('/api/universe/launch-desktop')", api)
        self.assertIn("trusted HTTPS Pages portal", api)
        self.assertIn("'/api/universe/launch-desktop'", api)

    def test_no_old_accountmaster_domain_user_facing(self):
        # Gate: the old Pages domain must not survive on any user-facing
        # surface (desktop, static UI, installers, scripts, docs, whats-new),
        # in literal, escaped-regex, or URL-encoded form, any case.
        needles = ["accountmaster" + ".pages.dev",
                   "accountmaster" + r"\.pages\.dev",
                   "accountmaster" + "%2epages%2edev"]
        suffixes = {".py", ".html", ".js", ".json", ".md", ".ps1", ".sh",
                    ".bat", ".txt", ".iss", ".yml", ".yaml", ".css",
                    ".webmanifest", ".svg", ".toml", ".example", ".xml", ".ini",
                    ".cfg", ".desktop", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ""}
        surfaces = [".github", "app", "docs", "scripts", "installer", "packaging",
                    "data", "qa", "tools", "assets", "tests"]
        offenders = []
        paths = []
        for surface in surfaces:
            paths += [q for q in (ROOT / surface).rglob("*") if q.is_file()]
        paths += [q for q in ROOT.iterdir() if q.is_file()]
        for path in paths:
            if path.suffix.lower() not in suffixes:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            if any(n in text for n in needles):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()

