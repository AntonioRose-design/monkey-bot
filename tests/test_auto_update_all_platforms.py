"""Auto-update every platform (Beard standing rule, 2026-12-25).

Execution-path tests: the shared build schema, mode resolution, the
auto-apply decision (clean ff only), engine parity, and the PWA
watcher contract. No platform may silently lag the browser build.
"""
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class BuildInfoTests(unittest.TestCase):
    def test_shared_schema_and_build_id(self):
        from app.build_info import resolve_build_info
        sha = "a" * 40
        info = resolve_build_info(Path("/nonexistent"), env={"GITHUB_SHA": sha}, platform="pwa")
        self.assertEqual(info["universe"], "monkeybot")
        self.assertEqual(info["commit"], sha)
        self.assertEqual(info["commitShort"], "aaaaaaaa")
        self.assertEqual(info["buildId"], f"{info['version']}+aaaaaaaa")
        self.assertEqual(info["platform"], "pwa")
        self.assertEqual(info["updateChannel"], "auto")


    @unittest.skipUnless((ROOT / ".git").exists(), "needs a git checkout")
    def test_checkout_head_wins_over_stale_env_sha(self):
        # CI sets GITHUB_SHA to the merge commit; a desktop checkout
        # must still report its own HEAD, never the env label.
        from app.build_info import resolve_build_info
        info = resolve_build_info(ROOT, env={"GITHUB_SHA": "a" * 40})
        self.assertNotEqual(info["commit"], "a" * 40)

    def test_unknown_commit_is_never_invented(self):
        from app.build_info import builds_match, resolve_build_info
        info = resolve_build_info(Path("/nonexistent"), env={})
        self.assertEqual(info["commit"], "unknown")
        self.assertIsNone(builds_match(info, "b" * 40))
        self.assertIsNone(builds_match(None, "b" * 40))

    def test_builds_match_full_and_short(self):
        from app.build_info import builds_match
        sha = "0123456789abcdef" * 2 + "01234567"
        self.assertTrue(builds_match({"commit": sha}, sha))
        self.assertTrue(builds_match({"commit": sha}, sha[:8]))
        self.assertFalse(builds_match({"commit": sha}, "f" * 40))


class AutoUpdateModeTests(unittest.TestCase):
    def test_auto_is_default(self):
        from app.auto_update import resolve_mode
        self.assertEqual(resolve_mode({}), "auto")
        self.assertEqual(resolve_mode({"MONKEYBOT_UPDATE_MODE": "prompt"}), "prompt")
        self.assertEqual(resolve_mode({"MONKEYBOT_UPDATE_MODE": "bogus"}), "auto")

    def _available(self):
        from app.update_check import UpdateStatus
        return UpdateStatus(state="update_available", current_commit="abc12345",
                            remote_commit="def67890", behind=3, source="main",
                            message="3 new commit(s)")

    def test_auto_applies_clean_fast_forward_without_prompt(self):
        from app.auto_update import run_auto_update
        from app.update_check import UpdateStatus
        applied = UpdateStatus(state="applied", current_commit="def67890")
        with patch("app.auto_update.check_for_update", return_value=self._available()), \
             patch("app.auto_update.apply_update", return_value=applied) as apply:
            result = run_auto_update(ROOT, mode="auto", platform="test")
        self.assertEqual(result.state, "applied")
        apply.assert_called_once()

    def test_prompt_mode_asks_first_and_check_mode_never_applies(self):
        from app.auto_update import run_auto_update
        with patch("app.auto_update.check_for_update", return_value=self._available()), \
             patch("app.auto_update.apply_update") as apply:
            declined = run_auto_update(ROOT, mode="prompt", confirm=lambda st: False)
            checked = run_auto_update(ROOT, mode="check")
        self.assertEqual(declined.state, "update_available")
        self.assertEqual(checked.state, "update_available")
        apply.assert_not_called()

    def test_blocked_tree_is_never_forced(self):
        from app.auto_update import run_auto_update
        from app.update_check import UpdateStatus
        blocked = UpdateStatus(state="blocked_dirty", behind=2, dirty=True,
                               message="local changes")
        with patch("app.auto_update.check_for_update", return_value=blocked), \
             patch("app.auto_update.apply_update") as apply:
            result = run_auto_update(ROOT, mode="auto")
        self.assertEqual(result.state, "blocked_dirty")
        apply.assert_not_called()


class LauncherWiringTests(unittest.TestCase):
    def test_every_launcher_auto_updates_before_engine(self):
        for name in ("desktop_launcher.py", "linux_desktop_launcher.py",
                     "universe_desktop_launcher.py", "multiplayer_launcher.py"):
            source = (ROOT / "app" / name).read_text(encoding="utf-8")
            self.assertIn("run_auto_update", source, name)

    def test_universe_shell_keys_url_by_prod_build(self):
        source = (ROOT / "app/universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("/build-info.json", source)
        self.assertIn("_prod_universe_url()", source)

    def test_build_info_endpoint_public_and_restart_loopback(self):
        source = (ROOT / "app/main.py").read_text(encoding="utf-8")
        self.assertIn("'/api/build-info'", source)
        self.assertIn("@app.get('/api/build-info')", source)
        self.assertIn("restartPending", source)
        self.assertIn("Engine restart is loopback-only", source)


class PwaWatcherTests(unittest.TestCase):
    def test_watcher_polls_purges_reloads_once_and_shows_build(self):
        js = (ROOT / "app/static/pwa.js").read_text(encoding="utf-8")
        for marker in ("/api/build-info", "monkeybot-build-chip", "CLEAR_CACHES",
                       "registration.update()", "visibilitychange",
                       "monkeybot-reloaded-for-build"):
            self.assertIn(marker, js)
        # The floating Build label is passive, never a second What's
        # New button (Beard 2026-12-25), and MonkeyBot surfaces that
        # already show #buildHash get no duplicate label at all.
        self.assertNotIn("whatsNewButton", js)
        self.assertNotIn("createElement('button')", js)
        self.assertIn("createElement('span')", js)
        self.assertIn("getElementById('buildHash')", js)
        sw = (ROOT / "app/static/sw.js").read_text(encoding="utf-8")
        self.assertIn("monkeybot-shell-v4", sw)
        self.assertIn("CLEAR_CACHES", sw)


if __name__ == "__main__":
    unittest.main()
