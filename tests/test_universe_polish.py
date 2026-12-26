"""Universe polish guards: one version source, calm MultiPlayer, relay checklist."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
MULTI = (ROOT / "app/static/multiplayer.html").read_text(encoding="utf-8")


class VersionSingleSourceTests(unittest.TestCase):
    def test_version_module_is_only_label_source(self):
        from app.version import APP_VERSION, VISION_LABEL, VISION_VERSION

        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(VISION_LABEL, f"Vision {VISION_VERSION}")
        main = (ROOT / "app/main.py").read_text(encoding="utf-8")
        self.assertIn("version=APP_VERSION", main)
        self.assertIn("'vision_label': VISION_LABEL", main)
        self.assertNotIn("version='0.6.0'", main)

    def test_ui_reads_version_not_hardcoded(self):
        self.assertIn('id="visionPill"', INDEX)
        self.assertIn("build.vision_label", INDEX)
        # MultiPlayer carries no version stamp user-facing (Antonio, 2026-12-24).
        self.assertNotIn('id="visionTag"', MULTI)
        self.assertNotIn("Vision", MULTI)
        # Commit hash is tooltip detail, never the headline.
        self.assertNotIn("'COMMIT '+", INDEX)
        self.assertIn("build.commit_hash!=='unknown'?'Build '+build.commit_hash", INDEX)


class MultiPlayerCalmTests(unittest.TestCase):
    def test_no_repeated_shouting_status(self):
        self.assertNotIn("READ-ONLY HOST", MULTI)
        self.assertNotIn("BOT IDLE", MULTI)
        # Every launchable instance gets Start/Open; "View only" is gone.
        self.assertNotIn("View only", MULTI)
        self.assertIn("Start / Open", MULTI)
        self.assertIn('class="chip', MULTI)

    def test_ids_are_tooltip_only(self):
        self.assertIn('title="ID ', MULTI)
        self.assertNotIn("· '+escapeHtml(item.id)+' · ADB", MULTI)

    def test_readiness_kpi_language(self):
        self.assertIn("VERIFIED IN GAME", MULTI)
        self.assertIn("No nests running yet", MULTI)
        self.assertNotIn("<small>ANT LEGION ACTIVE</small>", MULTI)


class RelayAndLanguageTests(unittest.TestCase):
    def test_relay_is_checklist_not_incomplete_wall(self):
        self.assertIn("renderRemoteRelayChecklist", INDEX)
        self.assertIn("steps done", INDEX)
        self.assertIn("works fully without it", INDEX)
        self.assertIn("Remote Relay setup:", MULTI)
        self.assertNotIn("'Incomplete'", MULTI)

    def test_relay_one_button_and_modal_not_clipped(self):
        # One-button flow: generate everything, paste relay address, Connect.
        for marker in ("generateRemoteSetup", "copyRemoteBundle",
                       "disconnectRemoteRelay", "/api/remote/provision",
                       "/api/remote/connect", "The hosted relay is deployed",
                       "pollRemoteRelayStatus"):
            self.assertIn(marker, INDEX)
        self.assertIn('id="saveTestRemoteRelay">Connect</button>', INDEX)
        # Clipping regression: dialog bounded to viewport, body padded,
        # grid tracks cannot force min-content overflow.
        self.assertIn("width:min(720px,calc(100vw - 36px))", INDEX)
        self.assertIn(".remote-relay-body{padding:14px 18px", INDEX)
        self.assertIn("grid-template-columns:minmax(0,1fr) minmax(0,1fr)", INDEX)
        # MultiPlayer "Connected now" is the outbound agent, not relay-side hosts.
        self.assertIn("['Connected now',!!status.agent_connected]", MULTI)

    def test_plain_language_disk_and_no_beardai(self):
        self.assertIn("Import / Fetch Android Disk Image", INDEX)
        self.assertNotIn("Android QCOW2 Disk", INDEX)
        for text in (INDEX, MULTI):
            self.assertNotIn("beardai", text.lower())
        quiz = (ROOT / "app/quiz_answers.json").read_text(encoding="utf-8")
        self.assertIn("ant-meta-knowledge-arena-v1", quiz)
        self.assertNotIn("beardai", quiz.lower())


if __name__ == "__main__":
    unittest.main()
