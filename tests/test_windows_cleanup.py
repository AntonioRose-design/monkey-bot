"""Windows cleanup regression tests (Beard).

Root cause of the intermittent Windows CI failure: RegistryTests created a
TestClient per test with the automation scheduler enabled. Startup spawned
``scheduler_loop``, whose first cycle ran ``enqueue_due_tasks`` in a worker
thread holding ``test.sqlite3`` open. Shutdown cancelled the asyncio task
but abandoned the thread, so ``TemporaryDirectory.cleanup()`` raced the
still-open SQLite handle and raised WinError 32 on Windows (POSIX unlinks
open files, so Ubuntu stayed green and the victim test varied by timing).

These tests prove the deterministic close: cancelling the scheduler waits
for the in-flight cycle -- and its DB handle -- to finish, and a full
TestClient lifecycle leaves the temp DB deletable with no background task
left running. No ignore_cleanup_errors masking anywhere.
"""

import asyncio
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app.main as main
import app.runtime_worker as runtime_worker
from app.main import app


class SchedulerShutdownTests(unittest.TestCase):
    def test_cancel_waits_for_inflight_cycle_and_closes_db_handle(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = Path(temp.name) / "test.sqlite3"
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def blocking_cycle():
            connection = sqlite3.connect(db_path)
            try:
                connection.execute("CREATE TABLE t (id INTEGER)")
                connection.commit()
                started.set()
                # Hold the handle open until the test releases us, exactly
                # like a slow enqueue cycle during app shutdown.
                release.wait(timeout=10)
            finally:
                connection.close()
                finished.set()
            return 0

        async def run():
            with patch.object(runtime_worker, "enqueue_due_tasks", blocking_cycle):
                task = asyncio.create_task(runtime_worker.scheduler_loop())
                await asyncio.to_thread(started.wait, 10)
                task.cancel()
                # Give cancellation every chance to abandon the thread.
                await asyncio.sleep(0.2)
                self.assertFalse(
                    task.done(),
                    "scheduler task finished while its worker thread still "
                    "held the SQLite file open (WinError 32 on Windows)",
                )
                self.assertFalse(finished.is_set())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertTrue(finished.is_set())

        asyncio.run(run())
        # Handle is closed: the file can be renamed and deleted, which is
        # precisely what Windows forbids while a handle is open.
        renamed = db_path.with_name("renamed.sqlite3")
        db_path.rename(renamed)
        renamed.unlink()


class TestClientLifecycleCleanupTests(unittest.TestCase):
    _ENV_KEYS = (
        "MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN",
        "MONKEY_BOT_AUTOMATION_SCHEDULER", "ANT_LEGION_UPDATE_MONITOR",
        "MONKEY_BOT_SELF_HEAL_AUTO",
    )

    def test_client_exit_leaves_no_background_task_and_temp_dir_deletable(self):
        saved = {key: os.environ.get(key) for key in self._ENV_KEYS}
        temp = tempfile.TemporaryDirectory()
        try:
            os.environ["MONKEY_BOT_DB"] = str(Path(temp.name) / "test.sqlite3")
            os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
            os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
            os.environ["ANT_LEGION_UPDATE_MONITOR"] = "0"
            os.environ["MONKEY_BOT_SELF_HEAL_AUTO"] = "0"
            with TestClient(
                app, headers={"Authorization": "Bearer test-only-token"}
            ) as client:
                response = client.get("/api/instances")
                self.assertEqual(response.status_code, 200, response.text)
                scheduler_task = getattr(
                    app.state, "automation_scheduler_task", None)
                self.assertTrue(
                    scheduler_task is None or scheduler_task.done(),
                    "scheduler must not run during RegistryTests-style "
                    "lifecycles",
                )
            self.assertFalse(main.auto_healer.running)
            # Raises on Windows if any handle survived shutdown.
            temp.cleanup()
            self.assertFalse(Path(temp.name).exists())
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
