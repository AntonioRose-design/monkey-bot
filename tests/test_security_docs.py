"""Guard rails for the security/docs/CI-ratchet surface (Track E audit).

These read the real files the way GitHub/CI consume them, so deleting or
gutting a policy file, dropping Dependabot, or lowering the coverage
floor fails the suite instead of passing silently.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), f"missing required file: {rel}"
    return path.read_text(encoding="utf-8")


class SecurityDocsTest(unittest.TestCase):
    def test_security_policy_covers_reporting_and_allowlist(self):
        text = read("SECURITY.md")
        self.assertIn("Report a vulnerability", text)
        # Empty allowlist = any Discord account gets beta access; the
        # policy must keep warning operators about it.
        self.assertIn("DISCORD_ALLOWED_USER_IDS", text)
        self.assertIn(".env", text)

    def test_contributing_covers_gates_and_license(self):
        text = read("CONTRIBUTING.md")
        for needle in ("requirements.lock", "coverage", "GPL-3.0", "app/version.py"):
            self.assertIn(needle, text)

    def test_dependabot_watches_pip_and_actions(self):
        text = read(".github/dependabot.yml")
        self.assertIn('package-ecosystem: "pip"', text)
        self.assertIn('package-ecosystem: "github-actions"', text)

    def test_releasing_doc_names_single_version_source(self):
        text = read("docs/RELEASING.md")
        self.assertIn("app/version.py", text)
        self.assertIn("APP_VERSION", text)

    def test_coverage_floor_not_lowered(self):
        match = re.search(r"fail_under\s*=\s*(\d+)", read("pyproject.toml"))
        self.assertIsNotNone(match, "coverage fail_under missing from pyproject.toml")
        self.assertGreaterEqual(int(match.group(1)), 52)

    def test_gitignore_blocks_secret_material(self):
        text = read(".gitignore")
        for pattern in (".env", "*.pem", "*.key"):
            self.assertIn(pattern, text)


if __name__ == "__main__":
    unittest.main()
