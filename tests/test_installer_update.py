"""Installer + auto-update: safe prompt, ff-only, dirty/diverged refusal."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import update_check
from app.update_check import apply_update, check_for_update, is_newer, parse_version
from app.version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://github.com/AntonioRose-design/monkey-bot.git"


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(["git"], returncode, stdout, stderr)


class FakeGit:
    """Scripted git runner keyed by the first argument."""

    def __init__(self, *, dirty=False, ahead=0, behind=0, origin=ORIGIN,
                 fetch_rc=0, pull_rc=0):
        self.dirty = dirty
        self.ahead = ahead
        self.behind = behind
        self.origin = origin
        self.fetch_rc = fetch_rc
        self.pull_rc = pull_rc
        self.calls = []
        self.pulled = False

    def __call__(self, root, *args, timeout=10.0):
        self.calls.append(args)
        cmd = args[0]
        if cmd == "rev-parse":
            return completed("def5678\n" if "HEAD" in args and self.pulled else "abc1234\n")
        if cmd == "remote":
            return completed(self.origin + "\n")
        if cmd == "status":
            return completed(" M app/main.py\n" if self.dirty else "")
        if cmd == "fetch":
            return completed("", self.fetch_rc, "network down" if self.fetch_rc else "")
        if cmd == "rev-list":
            return completed(f"{self.ahead}\t{self.behind}\n")
        if cmd == "pull":
            self.pulled = True
            return completed("Fast-forward\n", self.pull_rc, "conflict" if self.pull_rc else "")
        raise AssertionError(f"unexpected git call: {args}")



def no_release(request, timeout=5.0):
    raise OSError("no releases / offline")


def release_opener(tag, url="https://github.com/AntonioRose-design/monkey-bot/releases/tag/x"):
    def opener(request, timeout=5.0):
        payload = json.dumps({"tag_name": tag, "html_url": url}).encode()
        return _Response(payload)
    return opener


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._payload


class CheckoutCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".git").mkdir()

    def tearDown(self):
        self._tmp.cleanup()


class VersionParsingTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("1.2"), (1, 2, 0))
        self.assertIsNone(parse_version("nightly"))
        self.assertIsNone(parse_version(None))
        self.assertTrue(is_newer("v99.0.0"))
        self.assertFalse(is_newer(f"v{APP_VERSION}"))
        self.assertFalse(is_newer("v0.0.1"))


class CheckForUpdateTests(CheckoutCase):
    def test_up_to_date_when_behind_zero_and_no_newer_release(self):
        git = FakeGit(behind=0)
        status = check_for_update(self.root, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "up_to_date")
        self.assertFalse(status.update_available)
        self.assertNotIn(("pull", "--ff-only", "origin", "main"), git.calls)

    def test_behind_main_is_update_available_without_pulling(self):
        git = FakeGit(behind=3)
        status = check_for_update(self.root, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "update_available")
        self.assertEqual(status.source, "main")
        self.assertEqual(status.behind, 3)
        self.assertFalse(any(call[0] == "pull" for call in git.calls))

    def test_newer_release_wins_even_when_main_is_current(self):
        git = FakeGit(behind=0)
        status = check_for_update(self.root, git_runner=git, opener=release_opener("v99.0.0"))
        self.assertEqual(status.state, "update_available")
        self.assertEqual(status.source, "release")
        self.assertEqual(status.latest_version, "99.0.0")
        self.assertIn("/releases/", status.release_url)

    def test_dirty_tree_blocks_update(self):
        status = check_for_update(
            self.root, git_runner=FakeGit(behind=2, dirty=True), opener=no_release)
        self.assertEqual(status.state, "blocked_dirty")
        self.assertTrue(status.update_available)

    def test_diverged_history_blocks_update(self):
        status = check_for_update(
            self.root, git_runner=FakeGit(behind=2, ahead=1), opener=no_release)
        self.assertEqual(status.state, "blocked_diverged")

    def test_fetch_failure_is_offline_not_error(self):
        status = check_for_update(
            self.root, git_runner=FakeGit(fetch_rc=1), opener=no_release)
        self.assertEqual(status.state, "offline")
        self.assertEqual(status.current_commit, "abc1234")

    def test_wrong_origin_is_refused_before_fetch(self):
        git = FakeGit(origin="https://github.com/someone-else/monkey-bot.git")
        status = check_for_update(self.root, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "not_a_checkout")
        self.assertFalse(any(call[0] in ("fetch", "pull") for call in git.calls))

    def test_ssh_origin_form_is_accepted(self):
        git = FakeGit(origin="git@github.com:AntonioRose-design/monkey-bot.git", behind=1)
        status = check_for_update(self.root, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "update_available")

    def test_non_checkout_reports_newer_release(self):
        with tempfile.TemporaryDirectory() as folder:
            status = check_for_update(
                Path(folder), git_runner=FakeGit(), opener=release_opener("v99.0.0"))
            self.assertEqual(status.state, "update_available")
            self.assertEqual(status.source, "release")


class ApplyUpdateTests(CheckoutCase):
    def test_unconfirmed_apply_changes_nothing(self):
        git = FakeGit(behind=2)
        status = apply_update(self.root, confirmed=False, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "declined")
        self.assertEqual(git.calls, [])

    def test_confirmed_apply_fast_forwards(self):
        git = FakeGit(behind=2)
        status = apply_update(self.root, confirmed=True, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "applied")
        self.assertIn(("pull", "--ff-only", "origin", "main"), git.calls)

    def test_confirmed_apply_still_refuses_dirty_tree(self):
        git = FakeGit(behind=2, dirty=True)
        status = apply_update(self.root, confirmed=True, git_runner=git, opener=no_release)
        self.assertEqual(status.state, "blocked_dirty")
        self.assertFalse(any(call[0] == "pull" for call in git.calls))

    def test_cli_apply_prompts_and_declining_is_safe(self):
        available = update_check.UpdateStatus(
            state="update_available", behind=1, source="main", message="1 new commit")
        with patch.object(update_check, "check_for_update", return_value=available), \
                patch.object(update_check, "apply_update") as apply_mock, \
                patch("builtins.input", return_value="n"), \
                patch("builtins.print"):
            # main() re-checks inside apply_update only when confirmed;
            # declining at the prompt must route through confirmed=False.
            apply_mock.return_value = update_check.UpdateStatus(state="declined")
            code = update_check.main(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        apply_mock.assert_called_once_with(self.root, confirmed=False)


class DesktopPromptTests(unittest.TestCase):
    """Auto by default (2026-12-25); prompt mode still asks first."""

    def _run_background(self, mode, dialog_result):
        import app.desktop_launcher as launcher
        available = update_check.UpdateStatus(
            state="update_available", behind=1, source="main", message="1 new commit")
        applied = update_check.UpdateStatus(state="applied", current_commit="def5678")
        window = unittest.mock.MagicMock()
        window.create_confirmation_dialog.return_value = dialog_result
        env = {} if mode is None else {"MONKEYBOT_UPDATE_MODE": mode}
        with patch.dict("os.environ", env, clear=False), \
                patch("app.auto_update.check_for_update", return_value=available), \
                patch("app.auto_update.apply_update", return_value=applied) as apply_mock, \
                patch.object(launcher.threading, "Thread") as thread, \
                patch.object(launcher, "_show_update_toast"), \
                patch.object(launcher, "_restart_engine_prompt"):
            if mode is None:
                import os
                os.environ.pop("MONKEYBOT_UPDATE_MODE", None)
            launcher._start_background_auto_update(Path("repo"), window, "windows")
            thread.call_args_list[0].kwargs["target"]()  # first = immediate check; second = periodic loop
        return window, apply_mock

    def test_background_auto_update_applies_without_prompt_by_default(self):
        window, apply_mock = self._run_background(None, False)
        apply_mock.assert_called_once_with(Path("repo"), confirmed=True)

    def test_background_prompt_mode_asks_before_pulling(self):
        window, apply_mock = self._run_background("prompt", False)
        window.create_confirmation_dialog.assert_called_once()
        apply_mock.assert_not_called()

    def test_background_prompt_mode_applies_after_confirmation(self):
        window, apply_mock = self._run_background("prompt", True)
        apply_mock.assert_called_once_with(Path("repo"), confirmed=True)

class InstallerArtifactTests(unittest.TestCase):
    def test_inno_fallback_version_matches_single_source(self):
        iss = (ROOT / "installer" / "MonkeyBot.iss").read_text(encoding="utf-8")
        self.assertIn(f'#define MyAppVersion "{APP_VERSION}"', iss)
        # User state must never be packaged or deleted by the installer.
        self.assertIn('".git\\*,.venv\\*', iss)
        self.assertIn("data\\*", iss)
        self.assertNotIn("SignTool", iss)

    def test_build_script_reads_version_and_never_publishes(self):
        script = (ROOT / "scripts" / "build_installer.ps1").read_text(encoding="utf-8")
        self.assertIn("app\\version.py", script)
        self.assertIn("/DMyAppVersion=$version", script)
        for forbidden in ("gh release", "Invoke-RestMethod", "git push", "signtool"):
            self.assertNotIn(forbidden, script.lower())

    def test_one_click_installer_refuses_dirty_checkout(self):
        script = (ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("status --porcelain --untracked-files=no", script)
        self.assertIn("pull --ff-only origin main", script)
        self.assertIn("install_windows.ps1", script)
        self.assertNotIn("reset --hard", script)
        self.assertNotIn("Remove-Item -Recurse", script)

    def test_install_windows_supports_no_launch(self):
        script = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("param([switch]$NoLaunch)", script)
        self.assertIn("if (-not $NoLaunch)", script)

    def test_install_docs_cover_release_steps(self):
        docs = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
        for needle in ("install.ps1", "build_installer.ps1", "APP_VERSION",
                       "MONKEYBOT_UPDATE_MODE", "SmartScreen"):
            self.assertIn(needle, docs)


if __name__ == "__main__":
    unittest.main()
