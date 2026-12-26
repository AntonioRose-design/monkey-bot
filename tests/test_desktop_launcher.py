import hashlib
import json
import os
import socket
from pathlib import Path
import sys
import tempfile
import unittest
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class DesktopLauncherTemplateTests(unittest.TestCase):
    def test_bat_launcher_updates_or_clones_main_and_runs_powershell(self):
        launcher = (ROOT / "Launch-Monkey-Bot.bat").read_text(encoding="utf-8")
        self.assertIn("https://github.com/AntonioRose-design/monkey-bot.git", launcher)
        self.assertIn("%USERPROFILE%\\monkey-bot", launcher)
        self.assertIn('git -C "%BOT_DIR%" pull --ff-only origin main', launcher)
        self.assertIn('git clone "%REPO_URL%" "%BOT_DIR%"', launcher)
        self.assertIn(
            'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%START_SCRIPT%"',
            launcher,
        )
        self.assertIn("start_monkey_tunnel.ps1", launcher)
        self.assertNotIn("monkey_token=", launcher)
        self.assertNotIn("Bearer ", launcher)

    def test_tunnel_script_bootstraps_venv_dependencies_and_cloudflared(self):
        script = (ROOT / "scripts" / "start_monkey_tunnel.ps1").read_text(encoding="utf-8")
        self.assertIn("requirements-dev.txt", script)
        self.assertIn("-m venv", script)
        self.assertIn("Python.Python.3.11", script)
        self.assertIn("Cloudflare.cloudflared", script)
        self.assertIn("$env:Path = @($machinePath, $userPath, $env:Path) -join ';'", script)
        self.assertLess(script.index("$env:Path = @($machinePath, $userPath, $env:Path) -join ';'"),
                        script.index("$cloudflaredCommand = Get-Command cloudflared"))
        self.assertIn("-1978335189", script)
        self.assertIn(r"\b429\b", script)
        self.assertIn("npx.cmd", script)
        self.assertIn("'localtunnel','--port','8000'", script)
        self.assertIn(".loca\\.lt", script)
        self.assertIn("ExecutionPolicy Bypass", (ROOT / "Launch-Monkey-Bot.bat").read_text(encoding="utf-8"))

    def test_native_desktop_launcher_opens_local_loopback_and_requires_beta_sign_in(self):
        from app.desktop_launcher import BASE_URL, HOST, PORT, desktop_url

        self.assertEqual(HOST, "localhost")
        self.assertEqual(PORT, 8000)
        self.assertEqual(BASE_URL, "http://localhost:8000")
        self.assertTrue(BASE_URL.startswith("http://localhost:"))
        self.assertEqual(HOST, "localhost")
        self.assertNotIn("127.0.0.1", BASE_URL)
        url = desktop_url("test-token+/", commit_hash="abc123def456")
        self.assertEqual(url, BASE_URL + "/?v=abc123def456")
        self.assertNotIn("test-token", url)

    def test_desktop_url_uses_post_pull_commit_hash_from_startup_environment(self):
        import app.desktop_launcher as launcher
        with patch.dict(os.environ, {"MONKEY_BOT_DESKTOP_COMMIT": "def5678"}, clear=False):
            self.assertEqual(
                launcher.desktop_url(),
                launcher.BASE_URL + "/?v=def5678",
            )

    def test_desktop_url_encodes_commit_hash_as_a_query_value(self):
        from app.desktop_launcher import BASE_URL, desktop_url
        self.assertEqual(
            desktop_url(commit_hash="abc 123"),
            BASE_URL + "/?v=abc%20123",
        )


    def test_desktop_url_never_unknown_version(self):
        import app.desktop_launcher as launcher
        with patch.dict(os.environ, {"MONKEY_BOT_DESKTOP_COMMIT": "unknown"}, clear=False):
            url = launcher.desktop_url()
        self.assertNotIn("v=unknown", url)
        self.assertTrue(url.startswith(launcher.BASE_URL + "/?v="))
        self.assertNotIn("🐒", launcher._SPLASH_HTML)

    def test_windows_launcher_attaches_to_existing_local_engine_without_rebinding(self):
        source = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('BASE_URL = "http://localhost:8000"', source)
        self.assertIn("_wait_for_api(timeout_seconds=0.45)", source)
        self.assertIn("api_already_running = True", source)
        self.assertIn("if listener is not None:", source)
        self.assertNotIn("_terminate_stale_monkeybot_pythonw(root, 8000)", source)
        self.assertIn("use app.linux_desktop_launcher on Linux", source)
        self.assertNotIn("from .linux_desktop_launcher import run_desktop", source)

    def test_guest_mode_is_always_visible_and_initial_session_error_is_suppressed(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("byId('guestMode').classList.remove('hidden')", html)
        self.assertNotIn("classList.toggle('hidden',!authOptions.guest_mode_enabled)", html)
        self.assertIn("authInteractionStarted=false", html)
        self.assertIn("authInteractionStarted||!/(missing, invalid, or expired monkeybot session)/i.test(message)", html)
        for button in ("discordLogin", "showBetaLogin", "guestMode"):
            self.assertIn('id="' + button + '"', html)

    def test_local_desktop_bootstrap_automatically_uses_guest_session_when_enabled(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("ensureLocalApiReady().then(async function(ready)", html)
        self.assertIn("const options=await ensureAuthOptions()", html)
        self.assertIn("if(options.guest_mode_enabled){await continueAsGuest();return}", html)
        self.assertIn("location.replace(\"/multiplayer.html\")", html)

    def test_launcher_port_binder_skips_occupied_ports_without_reusing_them(self):
        import app.desktop_launcher as launcher

        attempts = []

        class FakeSocket:
            def __init__(self, should_bind):
                self.should_bind = should_bind
                self.closed = False
                self.listen_called = False
                self.blocking = None

            def bind(self, address):
                attempts.append(address[1])
                if not self.should_bind:
                    raise OSError("address already in use")

            def listen(self, backlog):
                self.listen_called = backlog == 128

            def setblocking(self, value):
                self.blocking = value

            def close(self):
                self.closed = True

        candidates = [FakeSocket(False), FakeSocket(False), FakeSocket(True)]
        with patch("app.desktop_launcher.socket.socket", side_effect=candidates):
            port, listener = launcher._bind_available_local_port(8000, 8002)

        self.assertEqual(attempts, [8000, 8001, 8002])
        self.assertEqual(port, 8002)
        self.assertTrue(listener.listen_called)
        self.assertFalse(listener.blocking)
        self.assertFalse(listener.closed)
        listener.close()
        self.assertTrue(listener.closed)

    def test_login_hero_is_crisp_and_login_card_is_opaque_with_no_background_blur(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<img src="/static/login-hero.png?v=100"', html)
        self.assertNotIn("login-hero.avif", html)
        self.assertIn('class="login-gate login-card"', html)
        self.assertIn(
            "width:100%;height:100%;box-sizing:border-box;padding:min(4vh,44px) min(4vw,72px);"
            "object-fit:contain;background:transparent;image-rendering:auto;filter:none;",
            html,
        )
        hero_rule = html.split(".login-hero-media img{", 1)[1].split("}", 1)[0]
        topbar_rule = html.split("body.login-mode .topbar{", 1)[1].split("}", 1)[0]
        card_rule = html.split("body.login-mode .login-card{", 1)[1].split("}", 1)[0]
        self.assertIn("object-fit:contain", hero_rule)
        self.assertIn("background:transparent", hero_rule)
        self.assertIn("padding:min(4vh,44px)", hero_rule)  # inset, not zoomed
        self.assertIn("image-rendering:auto", hero_rule)
        self.assertIn("filter:none", hero_rule)
        self.assertNotIn("contrast(", hero_rule)
        self.assertNotIn("saturate(", hero_rule)
        self.assertNotIn("blur(", hero_rule)
        self.assertIn("backdrop-filter: none", topbar_rule)
        self.assertIn("right:1.5%", card_rule)
        self.assertIn("bottom:3.5%", card_rule)
        self.assertIn("width:28%", card_rule)
        self.assertIn("min-width:380px", card_rule)
        self.assertIn("min-height:415px", card_rule)
        self.assertIn("background:#0a0e17", card_rule)
        self.assertIn("border:1px solid rgba(245,197,66,.35)", card_rule)
        self.assertIn("box-shadow:0 24px 60px rgba(0,0,0,.85)", card_rule)
        self.assertIn("backdrop-filter:none", card_rule)
        self.assertIn("-webkit-backdrop-filter:none", card_rule)
        self.assertNotIn("blur(", card_rule)

    def test_whats_new_modal_text_is_clean_utf8_with_unicode_punctuation(self):
        raw = (ROOT / "app" / "static" / "index.html").read_bytes()
        html = raw.decode("utf-8")
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        for character in ("What’s New", "•", "—", "→", "✕"):
            self.assertIn(character, html)
        for mojibake in ("â€™", "â€¢", "â€”", "â†’", "âœ•", "Ã¢", "ï¿½"):
            self.assertNotIn(mojibake, html)

    def test_whats_new_modal_loads_curated_cards_and_commits_from_dynamic_feed(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        notes = json.loads((ROOT / "data" / "release_notes.json").read_text(encoding="utf-8"))
        self.assertIn('id="whatsNewButton"', html)
        self.assertIn('id="whatsNewModal"', html)
        self.assertIn('id="whatsNewGrid"', html)
        self.assertIn('id="whatsNewCommits"', html)
        self.assertIn("function openWhatsNew()", html)
        self.assertIn("function closeWhatsNew()", html)
        self.assertIn("function renderWhatsNew(feed)", html)
        self.assertIn("api('/api/release-notes'", html)
        self.assertIn("refreshWhatsNew();", html)
        self.assertNotIn("33-Building Interactive Priority Grid", html)
        titles = {card["title"] for card in notes["cards"]}
        expected = {
            "36-Building Interactive Priority Grid",
            "Regular & Holiday Event Center Suite",
            "Bazaar Supply Caravan & Commander Gear Auto-Switcher",
            "Four Barracks • T1–T14",
            "Manage Char. Multi-Nest Switcher",
            "Smart UI Brain & Zero-Diamond Protection",
        }
        self.assertTrue(expected.issubset(titles))
        event_card = next(card for card in notes["cards"] if card["title"] == "Regular & Holiday Event Center Suite")
        for event in (
            "Bug Flipper", "Dream Manor", "Lucky Gold Egg", "Aggression",
            "Food Tussle", "Specialized Ant Operation", "Strike First",
        ):
            self.assertIn(event, event_card["description"])
        for card in notes["cards"]:
            self.assertTrue(card["category"])
            self.assertTrue(card["title"])
            self.assertTrue(card["description"])

    def test_startup_auto_update_pulls_clean_fast_forward_by_default(self):
        # Beard standing rule 2026-12-25: auto by default, no platform
        # left behind the browser. Clean ff pulls pre-start; guards in
        # update_check still refuse dirty/diverged trees.
        import app.desktop_launcher as launcher
        from app.update_check import UpdateStatus

        available = UpdateStatus(
            state="update_available", current_commit="abc1234", behind=2, source="main")
        applied = UpdateStatus(state="applied", current_commit="def5678")
        with patch.dict("os.environ", {}, clear=False), \
                patch("app.auto_update.check_for_update", return_value=available), \
                patch("app.auto_update.apply_update", return_value=applied) as apply:
            commit_hash, update_status = launcher._auto_update_repository(Path("repo"))
        self.assertEqual(update_status, "Update Installed")
        apply.assert_called_once_with(Path("repo"), confirmed=True)

    def test_startup_update_check_falls_back_to_cached_commit_when_offline(self):
        import app.desktop_launcher as launcher
        from app.update_check import UpdateStatus

        offline = UpdateStatus(state="offline", current_commit="abc1234")
        with patch("app.auto_update.check_for_update", return_value=offline):
            commit_hash, update_status = launcher._auto_update_repository(Path("repo"))
        self.assertEqual(commit_hash, "abc1234")
        self.assertEqual(update_status, "Offline \u2022 Cached")

    def test_startup_repairs_desktop_shortcut_through_hidden_powershell(self):
        import app.desktop_launcher as launcher

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
            pythonw.parent.mkdir(parents=True)
            pythonw.touch()
            script = root / "scripts" / "create_desktop_shortcut.ps1"
            script.parent.mkdir(parents=True)
            script.write_text("$shortcut.TargetPath = $PythonwPath", encoding="utf-8")
            icon = root / "assets" / "icons" / "monkeybot_desktop.ico"
            icon.parent.mkdir(parents=True)
            icon.touch()

            completed = CompletedProcess(["powershell.exe"], 0, "", "")
            with patch("app.desktop_launcher.run_hidden", return_value=completed) as run:
                self.assertTrue(launcher._ensure_desktop_shortcut(root))

            command = run.call_args.args[0]
            self.assertEqual(command[0], "powershell.exe")
            self.assertIn("-WindowStyle", command)
            self.assertEqual(command[command.index("-WindowStyle") + 1], "Hidden")
            self.assertEqual(command[command.index("-PythonwPath") + 1], str(pythonw))
            self.assertEqual(command[command.index("-File") + 1], str(script))
            self.assertEqual(run.call_args.kwargs["cwd"], str(root))

    def test_browser_fallback_uses_fresh_resizable_window_profile(self):
        import os
        import app.desktop_launcher as launcher

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            edge = root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            edge.parent.mkdir(parents=True)
            edge.touch()
            env = {
                "LOCALAPPDATA": str(root),
                "ProgramFiles": str(root / "ProgramFiles"),
                "ProgramFiles(x86)": str(root / "ProgramFilesX86"),
            }
            with patch.dict(os.environ, env, clear=False), patch(
                "app.desktop_launcher.shutil.which", return_value=None,
            ):
                commands = launcher._browser_commands("http://127.0.0.1:8000/")

            self.assertEqual(len(commands), 1)
            command = commands[0]
            self.assertIn("--window-size=1360,840", command)
            self.assertIn("--window-position=100,60", command)
            profile_arg = next(value for value in command if value.startswith("--user-data-dir="))
            self.assertEqual(
                Path(profile_arg.split("=", 1)[1]),
                root / "monkeybot" / "app_profile",
            )

    def test_launcher_repairs_shortcut_after_generating_desktop_icons(self):
        source = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("_ensure_desktop_shortcut(root)", source)
        self.assertLess(source.index("ensure_desktop_icons(root)"),
                        source.index("_ensure_desktop_shortcut(root)"))

    def test_pythonw_missing_stdio_redirects_to_line_buffered_log_before_logging(self):
        import app.desktop_launcher as launcher

        source = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertLess(
            source.index("_redirect_windowless_stdio(_LOG_PATH)"),
            source.index("import logging"),
        )
        self.assertIn("log_config=None", source)

        original_log_stream = launcher._WINDOWLESS_STDIO_LOG
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "desktop-launcher.log"
            redirected_stream = None
            try:
                with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
                    launcher._WINDOWLESS_STDIO_LOG = None
                    launcher._redirect_windowless_stdio(log_path)
                    redirected_stream = launcher._WINDOWLESS_STDIO_LOG
                    self.assertIs(sys.stdout, redirected_stream)
                    self.assertIs(sys.stderr, redirected_stream)
                    self.assertTrue(redirected_stream.line_buffering)
                    sys.stdout.write("pythonw-safe startup\n")

                self.assertEqual(
                    log_path.read_text(encoding="utf-8"),
                    "pythonw-safe startup\n",
                )
            finally:
                if redirected_stream is not None:
                    redirected_stream.close()
                launcher._WINDOWLESS_STDIO_LOG = original_log_stream

    def test_desktop_installers_and_three_column_solar_banana_ui_are_present(self):
        desktop = (ROOT / "MonkeyBot-Desktop.bat").read_text(encoding="utf-8")
        shortcut = (ROOT / "Create-MonkeyBot-Desktop-Shortcut.bat").read_text(encoding="utf-8")
        shortcut_script = (ROOT / "scripts" / "create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        requirements = (ROOT / "requirements-desktop.txt").read_text(encoding="utf-8")
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        launcher = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("requirements-desktop.txt", desktop)
        self.assertIn("pythonw.exe", desktop)
        self.assertIn("create_desktop_shortcut.ps1", shortcut)
        self.assertIn("-WindowStyle Hidden", shortcut)
        self.assertIn("'MonkeyBot Desktop'", shortcut_script)
        self.assertIn("$($app.Name).lnk", shortcut_script)
        self.assertIn("pywebview", requirements)
        self.assertIn("pytesseract", requirements)
        self.assertIn("frameless=False", launcher)
        self.assertNotIn("frameless=True", launcher)
        self.assertNotIn("windowControls", html)
        self.assertNotIn("data-window=", html)
        self.assertNotIn("pywebviewready", html)
        self.assertNotIn("dragRegion", html)
        self.assertIn("maximized=False", launcher)
        self.assertIn('if(selectedNestId){', html)
        # Selector prefers Beard of Oz and never auto-selects protected Frosty.
        self.assertIn("function preferredSlot(){return instances.find(isOzSlot)", html)
        self.assertIn("const preferred=preferredSlot();", html)
        self.assertIn("Routine profiles can be edited for every discovered slot.", html)
        self.assertNotIn("if(supportsAutomation&&selectedNestId)", html)
        self.assertNotIn("Select an LDPlayer slot to load its 27 routine profiles.", html)
        self.assertIn(' / "monkeybot" / "app_profile"', launcher)
        self.assertIn("--window-size=1360,840", launcher)
        self.assertIn("--window-position=100,60", launcher)
        self.assertIn("resizable=True", launcher)
        self.assertIn("fullscreen=False", launcher)
        self.assertIn("width=1360", launcher)
        self.assertIn("height=840", launcher)
        self.assertIn("min_size=(960, 640)", launcher)
        self.assertIn("TargetPath = $PythonwPath", shortcut_script)
        self.assertIn("Args = '-m app.desktop_launcher'", shortcut_script)
        self.assertIn(".venv\\Scripts\\pythonw.exe", shortcut_script)
        self.assertIn("venv\\Scripts\\pythonw.exe", shortcut_script)
        self.assertIn("PYTHONW_EXE", shortcut)
        self.assertIn("_apply_windows_window_icon", launcher)
        self.assertIn("monkeybot_desktop.ico", launcher)
        self.assertIn("ensure_desktop_icons", launcher)
        icon_generator = (ROOT / "app" / "desktop_icon.py").read_text(encoding="utf-8")
        self.assertIn("PIL", icon_generator)
        self.assertIn("monkeybot_desktop.ico", shortcut)
        self.assertIn("Up to Date", html)

    def test_harvest_gallery_renders_only_when_full_screen_or_template_signature_changes(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        launcher = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("function buildGallerySignature(gallery,screens,buttons)", html)
        self.assertIn("gallerySignature!==lastGalleryRenderSignature", html)
        self.assertIn("screenGallery.scrollTop=screenScrollTop", html)
        self.assertIn("buttonGallery.scrollTop=buttonScrollTop", html)
        self.assertIn("pageScroller.scrollTop=pageScrollTop", html)
        self.assertIn("0 screens • 0 button templates", html)
        self.assertIn("LIVE • ", html)
        self.assertIn("Update Skipped • Cached", launcher)
        self.assertNotIn("Â·", html)
        self.assertNotIn("Â·", launcher)

    def test_desktop_shortcut_prefers_dot_venv_pythonw_then_falls_back_to_venv(self):
        from app.desktop_launcher import _preferred_pythonw

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / "venv" / "Scripts" / "pythonw.exe"
            preferred = root / ".venv" / "Scripts" / "pythonw.exe"
            legacy.parent.mkdir(parents=True)
            preferred.parent.mkdir(parents=True)
            legacy.touch()
            preferred.touch()

            self.assertEqual(_preferred_pythonw(root), preferred)
            preferred.unlink()
            self.assertEqual(_preferred_pythonw(root), legacy)
            legacy.unlink()
            self.assertIsNone(_preferred_pythonw(root))

    def test_pillow_icon_generator_creates_multisize_ico_and_page_favicon(self):
        from app.desktop_icon import ensure_desktop_icons
        from PIL import Image

        with tempfile.TemporaryDirectory() as folder:
            ico_path, png_path, favicon_path = ensure_desktop_icons(Path(folder))
            self.assertTrue(ico_path.is_file())
            self.assertTrue(png_path.is_file())
            self.assertTrue(favicon_path.is_file())
            with Image.open(ico_path) as icon:
                self.assertEqual(icon.format, "ICO")
                self.assertTrue({(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)}.issubset(icon.ico.sizes()))
            with Image.open(png_path) as image:
                self.assertEqual(image.size, (512, 512))
            with Image.open(favicon_path) as image:
                self.assertEqual(image.size, (256, 256))

    def test_log_api_and_event_contract_are_documented(self):
        docs = (ROOT / "docs" / "execution-log-events.md").read_text(encoding="utf-8")
        self.assertIn("GET /api/logs", docs)
        self.assertIn("DELETE /api/logs", docs)
        self.assertIn("POST /api/logs", docs)
        self.assertIn("Popup Dismissal", docs)
        self.assertIn("Template Matching", docs)
        self.assertIn("OCR Preflight", docs)


    def test_local_discord_callback_selects_its_exact_registered_port(self):
        import app.desktop_launcher as launcher

        self.assertEqual(
            launcher._desktop_discord_callback_port("http://127.0.0.1:8123/api/auth/discord/callback"),
            8123,
        )
        self.assertIsNone(
            launcher._desktop_discord_callback_port("https://bot.example.test/api/auth/discord/callback"),
        )
        with self.assertRaises(ValueError):
            launcher._desktop_discord_callback_port("http://127.0.0.1:8123/api/auth/discord/start")

    def test_configure_environment_creates_and_reuses_persistent_local_auth(self):
        import app.desktop_launcher as launcher

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, {}, clear=True):
                launcher._configure_environment(root)
                auth_path = root / "data" / "desktop_auth.json"
                self.assertTrue(auth_path.is_file())
                stored = json.loads(auth_path.read_text(encoding="utf-8"))
                session_secret = stored["MONKEY_BOT_SESSION_SECRET"]
                beta_key = stored["MONKEY_BOT_BETA_ACCESS_KEY"]
                api_token = stored["MONKEY_BOT_API_TOKEN"]
                self.assertGreaterEqual(len(session_secret), 32)
                self.assertGreaterEqual(len(api_token), 40)
                self.assertGreaterEqual(len(beta_key), 40)
                self.assertEqual(
                    os.environ["DISCORD_REDIRECT_URI"],
                    "http://localhost:8000/api/auth/discord/callback",
                )
                os.environ.pop("MONKEY_BOT_SESSION_SECRET")
                os.environ.pop("MONKEY_BOT_BETA_ACCESS_KEY")
                os.environ.pop("MONKEY_BOT_API_TOKEN")
                launcher._configure_environment(root)
                self.assertEqual(os.environ["MONKEY_BOT_SESSION_SECRET"], session_secret)
                self.assertEqual(os.environ["MONKEY_BOT_BETA_ACCESS_KEY"], beta_key)
                self.assertEqual(os.environ["MONKEY_BOT_API_TOKEN"], api_token)

    def test_ensure_local_desktop_auth_rotates_compromised_stored_beta_key(self):
        import app.beta_auth as beta_auth_module
        import app.desktop_launcher as launcher

        compromised = "compromised-test-beta-key"
        digest = hashlib.sha256(compromised.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            auth_path = root / "data" / "desktop_auth.json"
            auth_path.parent.mkdir(parents=True)
            auth_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "MONKEY_BOT_SESSION_SECRET": "stored-session-secret-at-least-32-bytes",
                        "MONKEY_BOT_BETA_ACCESS_KEY": compromised,
                        "MONKEY_BOT_API_TOKEN": "stored-api-token-at-least-40-characters-long",
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True), patch.object(
                beta_auth_module, "_COMPROMISED_BETA_ACCESS_KEY_SHA256", digest
            ):
                credentials = launcher._ensure_local_desktop_auth(root)
                self.assertNotEqual(credentials["MONKEY_BOT_BETA_ACCESS_KEY"], compromised)
                self.assertGreaterEqual(len(credentials["MONKEY_BOT_BETA_ACCESS_KEY"]), 40)
                persisted = json.loads(auth_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    persisted["MONKEY_BOT_BETA_ACCESS_KEY"],
                    credentials["MONKEY_BOT_BETA_ACCESS_KEY"],
                )
                for name in (
                    "MONKEY_BOT_SESSION_SECRET",
                    "MONKEY_BOT_BETA_ACCESS_KEY",
                    "MONKEY_BOT_API_TOKEN",
                ):
                    os.environ.pop(name, None)
                second = launcher._ensure_local_desktop_auth(root)
                self.assertEqual(second, credentials)

    def test_configure_environment_loads_dotenv_and_preserves_process_environment(self):
        import app.desktop_launcher as launcher

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".env").write_text(
                'MONKEY_BOT_SESSION_SECRET="file-session-secret"\n'
                'MONKEY_BOT_BETA_ACCESS_KEY=file-beta-key\n'
                'DISCORD_CLIENT_ID=file-client-id\n'
                'DISCORD_CLIENT_SECRET="file-client-secret"\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"MONKEY_BOT_SESSION_SECRET": "process-session-secret", "DISCORD_CLIENT_ID": "process-client-id"}, clear=True):
                launcher._configure_environment(root)
                self.assertEqual(os.environ["MONKEY_BOT_SESSION_SECRET"], "process-session-secret")
                self.assertEqual(os.environ["DISCORD_CLIENT_ID"], "process-client-id")
                self.assertEqual(os.environ["MONKEY_BOT_BETA_ACCESS_KEY"], "file-beta-key")
                self.assertEqual(os.environ["DISCORD_CLIENT_SECRET"], "file-client-secret")

if __name__ == "__main__":
    unittest.main()
