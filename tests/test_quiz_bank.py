import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app


class QuizBankStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bank_path = Path(self.temp.name) / "quiz_answers.json"
        os.environ["MONKEY_BOT_API_TOKEN"] = "quiz-test-token"
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "test.sqlite3")
        self.context = TestClient(app, headers={"Authorization": "Bearer quiz-test-token"})
        self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        os.environ.pop("MONKEY_BOT_DB", None)
        self.temp.cleanup()

    def test_status_counts_only_explicitly_verified_entries(self):
        self.bank_path.write_text(json.dumps({
            "bank_status": "test-bank",
            "source": "fixture",
            "source_revision": "test",
            "entries": [
                {"question": "Question A", "answer": "Answer A", "verified": True},
                {"question": "Question B", "answer": "Answer B", "verified": False},
            ],
        }), encoding="utf-8")
        with patch("app.automation.QUIZ_ANSWER_BANK", self.bank_path):
            status = self.context.get("/api/quiz/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["verified_count"], 1)
        self.assertEqual(status.json()["entry_count"], 2)

    def test_katydid_ant_aphid_question_matches_the_verified_bank_answer(self):
        import app.automation as automation
        lookup = getattr(automation, 'lookup_verified_quiz_entry', None)
        self.assertTrue(callable(lookup))
        result = lookup("What is the relationship between the Ant and the Aphid?")
        self.assertIsNotNone(result)
        self.assertTrue(result["verified"])
        self.assertEqual(result["answer"], "Symbiotic")
        self.assertEqual(result["options"], ["Hostile", "Irrelevant", "Symbiotic"])
        self.assertEqual(result["correct_index"], 2)

    def test_lookup_returns_only_the_exact_verified_answer(self):
        self.bank_path.write_text(json.dumps({
            "bank_status": "test-bank",
            "entries": [
                {"question": "Who leads the alliance?", "answer": "The alliance leader",
                 "source": "https://example.test/source", "verified": True},
                {"question": "Who leads the alliance?", "answer": "Unreviewed",
                 "source": "https://example.test/other", "verified": False},
            ],
        }), encoding="utf-8")
        with patch("app.automation.QUIZ_ANSWER_BANK", self.bank_path):
            response = self.context.post("/api/quiz/lookup", json={"question": "Who leads the alliance?"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["matched"])
        self.assertEqual(response.json()["answer"], "The alliance leader")
        self.assertEqual(response.json()["verified"], True)
        self.assertFalse(response.json()["require_human_confirmation"])


if __name__ == "__main__":
    unittest.main()
