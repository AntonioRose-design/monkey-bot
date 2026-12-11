import unittest
from unittest.mock import patch

from app.local_vlm_advisor import advise_screen, ollama_status


class LocalVLMAdvisorTests(unittest.TestCase):
    def test_missing_ollama_fails_gracefully(self):
        with patch("app.local_vlm_advisor.ollama_status", return_value={"available": False, "model": None, "models": []}):
            result = advise_screen(b"some image")
        self.assertFalse(result["available"])
        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "ollama_unavailable")

    def test_invalid_image_is_rejected_before_network_probe(self):
        with patch("app.local_vlm_advisor.ollama_status") as status:
            result = advise_screen(b"")
        status.assert_not_called()
        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "invalid_image")

    def test_vlm_safe_hints_are_advisory_and_monetization_hints_are_rejected(self):
        payload = {
            "model": "llama3.2-vision",
            "node_name": "nest_hud",
            "visible_safe_labels": [
                {"label": "Close X", "x": 0.9, "y": 0.1},
                {"label": "Buy Diamonds", "x": 0.5, "y": 0.5},
                {"label": "Free Claim", "x": 0.7, "y": 0.8},
                {"label": "$", "x": 0.5, "y": 0.5},
            ],
            "blocked_labels": ["Diamond pack"],
        }
        with patch("app.local_vlm_advisor.ollama_status", return_value={"available": True, "model": "llama3.2-vision"}):
            with patch("app.local_vlm_advisor._local_json", return_value={"response": __import__("json").dumps(payload)}):
                result = advise_screen(b"png-data")
        self.assertFalse(result["approved"])
        self.assertEqual([item["label"] for item in result["safe_label_hints"]], ["Close X", "Free Claim"])
        self.assertEqual(result["node_name"], "nest_hud")


if __name__ == "__main__":
    unittest.main()
