import unittest
from pathlib import Path


class DesktopStreamingUiTests(unittest.TestCase):
    def test_logs_are_appended_without_polling_inner_html_replacement(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        start = source.index("async function refreshLogs()")
        end = source.index("async function updateHarvesterStatus()", start)
        renderer = source[start:end]
        self.assertIn("appendLogEntry(panel,item)", renderer)
        self.assertNotIn("byId('logs').innerHTML", renderer)
        self.assertIn("renderedLogKeys.has(logEntryKey(item))", renderer)

    def test_manual_scroll_pauses_auto_scroll_and_bottom_reenables_it(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("distance>32&&autoScrollEnabled", source)
        self.assertIn("distance<=32&&!autoScrollEnabled", source)
        self.assertIn("max-height:min(44vh,440px)", source)


if __name__ == "__main__":
    unittest.main()
