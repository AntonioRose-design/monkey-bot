from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class MonkeyMultiPlayerNativeWindowTests(unittest.TestCase):
    def test_native_manager_url_and_decorated_platform_backends_are_configured(self):
        source = (ROOT / "app" / "multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertIn('DEFAULT_MANAGER_URL = "http://localhost:8000/?view=multiplayer"', source)
        self.assertIn('frameless=False', source)
        self.assertIn('start_webview(webview, "multiplayer", gui="edgechromium", debug=False)', source)
        self.assertIn('from PyQt6.QtWebEngineWidgets import QWebEngineView', source)
        self.assertIn('window.show()', source)
        self.assertNotIn("FramelessWindowHint", source)

    def test_portrait_player_launch_path_is_preserved(self):
        source = (ROOT / "app" / "multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertIn('parser.add_argument("--instance-id"', source)
        self.assertIn("app.start_instance(args.instance_id)", source)
        self.assertIn('window.protocol("WM_DELETE_WINDOW", self.close)', source)

    def test_auto_setup_opens_the_portrait_player_only_after_runtime_verification(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        ready = page.index("if(result.stage==='ready'&&result.runtime_verified&&result.instance_id)")
        launch = page.index("api/monkey-emulator/open-player", ready)
        self.assertLess(ready, launch)
        self.assertIn("Native 540 × 960 portrait player launched.", page)

    def test_auto_setup_has_live_stage_log_modal_and_1500ms_job_poll(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        for value in ('id="setupLive"', 'id="setupLiveConsole"', 'api/monkey-emulator/jobs/',
                      'setTimeout(resolve,1500)', 'snapshot.error||snapshot.message',
                      'Step 3 / 4 · Extracting / installing com.global.antgame'):
            self.assertIn(value, page)

    def test_open_desktop_manager_endpoint_targets_the_native_web_view(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("@app.post('/api/monkey-emulator/open-multiplayer')", source)
        route = source.split("@app.post('/api/monkey-emulator/open-multiplayer')", 1)[1].split("@app.post", 1)[0]
        self.assertIn('[sys.executable, "-m", "app.multiplayer_launcher", "--url", "http://localhost:8000/?view=multiplayer"]', route)
        self.assertIn("CREATE_NO_WINDOW", route)

    def test_multiplayer_route_serves_the_styled_dedicated_html_document(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('@app.get("/", include_in_schema=False)', source)
        route = source.split('@app.get("/", include_in_schema=False)', 1)[1].split("# Make packaged assets", 1)[0]
        self.assertIn('request.query_params.get("view"', route)
        self.assertIn('static_root / "multiplayer.html"', route)
        self.assertIn("--shadow:0 24px 70px rgba(0,0,0,.38)", page)
        self.assertIn("<style>", page)
        self.assertIn("#8b5cf6", page)
        self.assertIn("#06b6d4", page)

    def test_multiplayer_page_uses_guest_auth_and_cyber_violet_cyan_theme(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        for value in ("#8b5cf6", "#06b6d4", "api/auth/guest", "api/monkey-emulator/instances",
                      "api/monkey-emulator/open-player", "api/monkey-emulator/auto-provision-all"):
            self.assertIn(value, page)

    def test_multi_player_deck_supports_host_discovery_safe_batching_and_auto_manage(self):
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        for value in (
            "Discover &amp; Link Host Emulators",
            "Start All Farms",
            "Stop All",
            "Eco Mode (15 FPS)",
            "Auto-Arrange Windows",
            "Auto-Manage Nests",
            "api/instances/discover",
            "api/instances",
            "api/monkey-emulator/instance/'+encodeURIComponent(item.id)+'/settings",
            "auto_update_enabled:enabled",
        ):
            self.assertIn(value, page)
        self.assertIn("Math.min(2,targets.length)", page)
        self.assertIn("showGlassDialog({title:'Stop all managed farms'", page)
        self.assertIn("showGlassDialog({title:'Start all eligible farms'", page)
        self.assertIn('id="glassDialog"', page)
        self.assertNotIn("window.confirm(", page)
        self.assertNotIn("window.prompt(", page)
        self.assertIn("external emulators are never batch-started or stopped here", page)
        self.assertIn("api/monkey-emulator/start", page)
        self.assertIn("api/monkey-emulator/stop", page)

    def test_auto_arrange_targets_only_native_monkey_emulator_portrait_windows(self):
        source = (ROOT / "app" / "window_arranger.py").read_text(encoding="utf-8")
        self.assertIn('WINDOW_TITLE_PREFIX = "Monkey Emulator"', source)
        self.assertIn("SetWindowPos", source)
        self.assertIn("wmctrl", source)
        self.assertIn("xdotool", source)
        api = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("@app.post('/api/monkey-emulator/arrange-windows')", api)
        self.assertIn("return arrange_windows()", api)
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        self.assertIn("Auto-Arrange Windows", page)
        self.assertIn("api/monkey-emulator/arrange-windows", page)

    def test_windows_and_linux_installers_already_register_the_manager_shortcut(self):
        windows = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        linux = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        self.assertIn("@{ Name = 'Monkey MultiPlayer'", windows)
        self.assertIn("$app.Name + '.lnk'", windows)
        self.assertIn("$shortcut.IconLocation", windows)
        self.assertIn("app.multiplayer_launcher", windows)
        self.assertIn("monkey-multiplayer.desktop", linux)
        self.assertIn("app.multiplayer_launcher", linux)

    def test_boot_never_hangs_on_connecting(self):
        """Live bug: no fetch timeouts + blocking host discovery left the
        page on CONNECTING forever. Boot must time out, surface an error
        state with retry, and paint the fleet before discovery finishes."""
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        self.assertIn("AbortController", page)
        self.assertIn("timeoutMs:6000", page)          # health/auth
        self.assertIn("timeoutMs:15000", page)         # guest list
        self.assertIn("timeoutMs:45000", page)         # host discovery
        self.assertIn('id="retryConnect"', page)
        self.assertIn("NOT CONNECTED", page)
        self.assertIn("GUEST LIST DEGRADED", page)
        boot = page.split("async function boot()", 1)[1]
        self.assertLess(boot.index("await refresh()"),
                        boot.index("discoverHost().then"))
        # Polling must not fire unauthenticated before connect finishes.
        self.assertIn("if(token&&!document.hidden&&!busy)refresh()", page)

    def test_page_script_parses(self):
        import re, shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        page = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        self.assertTrue(scripts)
        for script in scripts:
            # Pipe via stdin as raw UTF-8 bytes: the script exceeds
            # Windows' 32,767-char command-line limit as an argument,
            # and text mode would encode stdin with the Windows locale
            # codec (cp1252), which cannot represent the script's
            # emoji/symbol characters.
            subprocess.run(
                [node, "-e",
                 "const c=[];process.stdin.on('data',d=>c.push(d))"
                 ".on('end',()=>new Function("
                 "Buffer.concat(c).toString('utf8')))"],
                input=script.encode("utf-8"), check=True,
                capture_output=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
