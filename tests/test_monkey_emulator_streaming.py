import io
import json
import unittest
from unittest.mock import patch

from app import monkey_emulator_manager


class _FakeProcess:
    def __init__(self):
        self.stdout = io.StringIO(
            '@@MONKEY_PROGRESS {"stage":"extract_kernel","progress":12,"message":"Extracting kernel"}\\n'
            + json.dumps({"success": True, "stage": "ready"}) + "\\n"
        )
        self.stderr = io.StringIO("")

    def wait(self, timeout=None):
        return 0


class MonkeyEmulatorStreamingTests(unittest.TestCase):
    def test_cli_progress_events_are_forwarded_and_removed_from_result_json(self):
        events = []
        with patch.object(monkey_emulator_manager, "popen_hidden", return_value=_FakeProcess()):
            result = monkey_emulator_manager._run_cli_streaming(
                ["fake-runner", "auto-provision-all"],
                timeout=15,
                progress_callback=lambda *event: events.append(event),
            )
        self.assertTrue(result["success"])
        self.assertEqual(events, [("extract_kernel", 12, "Extracting kernel")])


if __name__ == "__main__":
    unittest.main()
