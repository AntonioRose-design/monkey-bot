"""Execution-path tests for rotating structured log files.

Drives the real configure/write/rotate path the app uses, then reads the
files back: JSON structure, secret redaction before disk, rotation
bounds, idempotent configuration, execution-event mirroring, and the
diagnostics bundle section.  Synthetic credential shapes only.
"""
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import log_files
from app.diagnostics import build_diagnostics_bundle
from app.log_files import (
    configure_file_logging, flush_file_logging, log_file_status,
    tail_log_records, write_execution_log,
)

SECRET = "supersecrettokenvalue123"
LICENSE = "MB1.ELITE.abcdef1234567890payload"


class LogFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name) / "logs"
        self.root = logging.getLogger()
        self.saved_handlers = list(self.root.handlers)
        self.saved_level = self.root.level
        self.saved_env = {key: os.environ.get(key) for key in (
            "MONKEY_BOT_LOG_DIR", "MONKEY_BOT_LOG_FILES",
            "MONKEY_BOT_LOG_MAX_BYTES", "MONKEY_BOT_LOG_BACKUPS",
            "MONKEY_BOT_LOG_LEVEL", "MONKEY_BOT_DB",
        )}
        for key in self.saved_env:
            os.environ.pop(key, None)
        log_files._configured_path = None
        log_files._last_error = None

    def tearDown(self):
        for handler in list(self.root.handlers):
            if getattr(handler, "_monkeybot_log_file", False):
                self.root.removeHandler(handler)
                handler.close()
        self.root.handlers = self.saved_handlers
        self.root.setLevel(self.saved_level)
        log_files._configured_path = None
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def _records(self):
        flush_file_logging()
        path = self.dir / "monkeybot.log"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_structured_json_and_secrets_never_reach_disk(self):
        path = configure_file_logging(self.dir)
        self.assertEqual(path, self.dir / "monkeybot.log")
        logging.getLogger("monkey_bot.test").warning(
            "failed token=%s license_key=%s path C:\\Users\\bearduser\\x",
            SECRET, LICENSE)
        try:
            raise RuntimeError(f"boom password=hunter2hunter2 Bearer {SECRET}")
        except RuntimeError:
            logging.getLogger("monkey_bot.test").exception("routine crashed")
        records = self._records()
        self.assertEqual(len(records), 2)
        first = records[0]
        self.assertEqual(first["level"], "WARNING")
        self.assertEqual(first["logger"], "monkey_bot.test")
        self.assertIn("timestamp", first)
        self.assertIn("source", first)
        raw = (self.dir / "monkeybot.log").read_text(encoding="utf-8")
        for secret in (SECRET, LICENSE, "hunter2hunter2", "bearduser"):
            self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED]", raw)
        self.assertIn("exception", records[1])

    def test_rotation_is_bounded(self):
        configure_file_logging(self.dir, max_bytes=64 * 1024, backup_count=2)
        logger = logging.getLogger("monkey_bot.rotation")
        for number in range(3000):
            logger.info("rotation filler %d %s", number, "x" * 80)
        flush_file_logging()
        files = sorted(self.dir.glob("monkeybot.log*"))
        self.assertGreaterEqual(len(files), 2)  # rotation actually happened
        self.assertLessEqual(len(files), 3)     # current + 2 backups, no more
        for file in files:
            # One record may straddle the cap; never unbounded growth.
            self.assertLess(file.stat().st_size, 64 * 1024 + 4096)

    def test_configure_is_idempotent_no_duplicate_lines(self):
        configure_file_logging(self.dir)
        configure_file_logging(self.dir)
        configure_file_logging()  # API-startup default keeps launcher file
        ours = [h for h in self.root.handlers
                if getattr(h, "_monkeybot_log_file", False)]
        self.assertEqual(len(ours), 1)
        logging.getLogger("monkey_bot.test").info("only once")
        messages = [r["message"] for r in self._records()]
        self.assertEqual(messages.count("only once"), 1)

    def test_disabled_by_env_and_status_has_no_local_path(self):
        os.environ["MONKEY_BOT_LOG_FILES"] = "0"
        self.assertIsNone(configure_file_logging(self.dir))
        status = log_file_status(self.dir)
        self.assertFalse(status["enabled"])
        self.assertNotIn(str(self.dir), json.dumps(status))

    def test_execution_event_mirrored_with_structured_fields(self):
        configure_file_logging(self.dir)
        write_execution_log({
            "id": 7, "timestamp": "2026-12-26T02:40:00+00:00",
            "instance_id": "inst-1", "instance_name": "[LD9] Beard of Oz",
            "routine": "Daily Quest", "level": "ERROR",
            "message": f"entry not found token={SECRET}",
        })
        records = self._records()
        self.assertEqual(len(records), 1)
        execution = records[0]["execution"]
        self.assertEqual(execution["routine"], "Daily Quest")
        self.assertEqual(execution["instance_name"], "[LD9] Beard of Oz")
        self.assertEqual(records[0]["level"], "ERROR")
        self.assertNotIn(SECRET, json.dumps(records))

    def test_record_execution_log_writes_db_and_file(self):
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "t.sqlite3")
        os.environ["MONKEY_BOT_LOG_DIR"] = str(self.dir)
        from app import execution_logs
        execution_logs._ring.clear()
        execution_logs._loaded_path = None
        entry = execution_logs.record_execution_log(
            None, "Train Ants", "WARN",
            f"queue tap blocked password=hunter2hunter2 Bearer {SECRET}")
        self.assertNotIn(SECRET, entry["message"])
        self.assertNotIn("hunter2hunter2", entry["message"])
        records = self._records()
        self.assertEqual(records[-1]["execution"]["routine"], "Train Ants")
        self.assertNotIn(SECRET, json.dumps(records))

    def test_diagnostics_bundle_includes_log_status_and_tail(self):
        configure_file_logging(self.dir)
        logging.getLogger("monkey_bot.test").info(
            "startup token=%s", SECRET)
        flush_file_logging()
        bundle = build_diagnostics_bundle(
            version="0.6.0", instance_id=None, events=[],
            failure_artifacts=[],
            log_files={**log_file_status(self.dir),
                       "recent_records": tail_log_records(10, self.dir)})
        dumped = json.dumps(bundle)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn(str(self.dir), dumped)
        self.assertEqual(bundle["log_files"]["file"], "monkeybot.log")
        self.assertTrue(bundle["log_files"]["files"])
        self.assertEqual(
            bundle["log_files"]["recent_records"][-1]["logger"],
            "monkey_bot.test")

    def test_unwritable_dir_never_raises(self):
        blocker = Path(self.temp.name) / "blocker"
        blocker.write_text("file, not a directory", encoding="utf-8")
        with patch.dict(os.environ, {"MONKEY_BOT_LOG_DIR": str(blocker / "logs")}):
            self.assertIsNone(configure_file_logging())
        self.assertTrue(log_file_status()["error"])


if __name__ == "__main__":
    unittest.main()
