import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from app.self_healing_repair import (
    RecoverySupervisor, auto_heal, cleanup_orphan_qemu_lock, restore_corrupt_json,
)


class TierOneRecoveryTests(unittest.TestCase):
    def test_orphan_qemu_lock_is_removed_only_when_process_is_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lock = root / "qemu.pid"
            lock.write_text("1234", encoding="ascii")
            alive = cleanup_orphan_qemu_lock(lock, managed_root=root, pid_probe=lambda _pid: True)
            self.assertFalse(alive["success"])
            self.assertTrue(lock.is_file())
            removed = cleanup_orphan_qemu_lock(lock, managed_root=root, pid_probe=lambda _pid: False)
            self.assertTrue(removed["success"])
            self.assertFalse(lock.exists())

    def test_qemu_lock_cleanup_rejects_paths_outside_managed_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "managed"
            root.mkdir()
            outside = Path(folder) / "outside.pid"
            outside.write_text("9999", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "managed root"):
                cleanup_orphan_qemu_lock(outside, managed_root=root, pid_probe=lambda _pid: False)

    def test_corrupt_json_is_restored_only_from_valid_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "state.json"
            backup = root / "state.json.bak"
            target.write_text("{corrupt", encoding="utf-8")
            backup.write_text(json.dumps({"schema": 1, "value": "restored"}), encoding="utf-8")
            result = restore_corrupt_json(target, managed_root=root, backup_path=backup)
            self.assertTrue(result["success"])
            self.assertEqual(json.loads(target.read_text())["value"], "restored")
            self.assertTrue(Path(result["preserved_corrupt_copy"]).is_file())

    def test_corrupt_json_does_not_restore_from_invalid_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "state.json"
            backup = root / "state.json.bak"
            target.write_text("{corrupt", encoding="utf-8")
            backup.write_text("not-json", encoding="utf-8")
            result = restore_corrupt_json(target, managed_root=root, backup_path=backup)
            self.assertFalse(result["success"])
            self.assertEqual(target.read_text(), "{corrupt")


class TierTwoPatchTests(unittest.TestCase):
    def test_candidate_ast_error_is_rejected_without_touching_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app" / "mod.py"
            target.parent.mkdir()
            target.write_text("VALUE = 1\n", encoding="utf-8")
            supervisor = RecoverySupervisor(managed_root=root)
            result = supervisor.stage_patch(
                target, "def broken(:\n", test_command=[sys.executable, "-c", "raise SystemExit(0)"],
            )
            self.assertEqual(result["stage"], "ast_rejected")
            self.assertEqual(target.read_text(), "VALUE = 1\n")

    def test_failed_candidate_tests_leave_original_source_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app" / "mod.py"
            target.parent.mkdir()
            target.write_text("VALUE = 'old'\n", encoding="utf-8")
            supervisor = RecoverySupervisor(managed_root=root)
            command = [
                sys.executable, "-c",
                "from pathlib import Path; assert 'new' in Path('app/mod.py').read_text()",
            ]
            result = supervisor.stage_patch(
                target, "VALUE = 'candidate'\n", test_command=command,
            )
            self.assertEqual(result["stage"], "tests_failed")
            self.assertEqual(target.read_text(), "VALUE = 'old'\n")

    def test_passing_candidate_requires_approval_before_apply(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app" / "mod.py"
            target.parent.mkdir()
            target.write_text("VALUE = 'old'\n", encoding="utf-8")
            supervisor = RecoverySupervisor(managed_root=root)
            command = [
                sys.executable, "-c",
                "from pathlib import Path; assert 'candidate' in Path('app/mod.py').read_text()",
            ]
            result = supervisor.stage_patch(
                target, "VALUE = 'candidate'\n", test_command=command,
            )
            self.assertEqual(result["stage"], "approval_required")
            self.assertEqual(target.read_text(), "VALUE = 'old'\n")

    def test_approved_candidate_can_be_rolled_back(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app" / "mod.py"
            target.parent.mkdir()
            target.write_text("VALUE = 'old'\n", encoding="utf-8")
            supervisor = RecoverySupervisor(managed_root=root)
            command = [
                sys.executable, "-c",
                "from pathlib import Path; assert 'candidate' in Path('app/mod.py').read_text()",
            ]
            applied = supervisor.stage_patch(
                target, "VALUE = 'candidate'\n", test_command=command, approved=True,
            )
            self.assertEqual(applied["stage"], "applied")
            self.assertEqual(target.read_text(), "VALUE = 'candidate'\n")
            rolled_back = supervisor.rollback_patch(target, applied["backup"], approved=True)
            self.assertTrue(rolled_back["success"])
            self.assertEqual(target.read_text(), "VALUE = 'old'\n")

    def test_auto_heal_retries_once_only_after_successful_tier_one_playbook(self):
        class FakeSupervisor:
            def __init__(self):
                self.calls = 0
            def recover(self, context):
                self.calls += 1
                return {"success": True, "playbook": context["playbook"]}

        supervisor = FakeSupervisor()
        calls = {"count": 0}
        @auto_heal(
            supervisor=supervisor,
            context_factory=lambda: {"playbook": "vision_anchor_rescan"},
        )
        def flaky():
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("temporary UI anchor miss")
            return "recovered"

        self.assertEqual(flaky(), "recovered")
        self.assertEqual(calls["count"], 2)
        self.assertEqual(supervisor.calls, 1)


if __name__ == "__main__":
    unittest.main()
