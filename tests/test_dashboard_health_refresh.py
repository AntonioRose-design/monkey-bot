import unittest
from pathlib import Path


class DashboardHealthRefreshTests(unittest.TestCase):
    def test_desktop_screen_and_log_refresh_are_manual_and_periodic(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="refreshAll"', html)
        self.assertIn("async function refreshScreen()", html)
        self.assertIn("setInterval(function(){refreshScreen()},400)", html)
        self.assertIn("/screen?mode=fast", html)
        self.assertIn("setInterval(function(){refreshLogs();updateHarvesterStatus()},2000)", html)
        self.assertIn("fleetTimer=setInterval(function(){refreshFleet().catch(function(){});refreshFleetCommand();refreshEventIntelligence();refreshCommanderPlan();refreshRotationStatus()},6000)", html)
        self.assertIn("async function refreshFleetCommand()", html)
        self.assertIn("async function refreshEventIntelligence()", html)
        self.assertIn("async function refreshCommanderPlan()", html)
        self.assertIn('data-event-intelligence-inline', html)
        self.assertIn('Regular &amp; Holiday Event Objectives', html)
        self.assertIn('intent-plan-blocker', html)
        self.assertIn("rotationTimer=setInterval(function(){refreshRotationStatus()},2000)", html)
        self.assertIn("async function refreshVisionV3Hud()", html)
        self.assertIn("/api/vision-intelligence-v3/status?instance_id=", html)
        self.assertIn('id="visionV3Confidence"', html)
        self.assertIn('id="visionV3Screen"', html)
        self.assertIn('id="visionV3Temporal"', html)
        self.assertIn('id="visionV3Action"', html)
        self.assertIn('id="visionXrayToggle"', html)
        self.assertIn("VISION X-RAY: ON", html)  # Vision defaults ON, never blind (Beard)
        self.assertIn("let visionXrayEnabled=true", html)
        self.assertIn("/api/vision-intelligence-v4/xray?instance_id=", html)
        self.assertIn("visionXrayTimer=setInterval(refreshVisionXray,1500)", html)
        self.assertIn("vision-xray-layer", html)
        self.assertIn("VISION_XRAY_COLORS", html)
        self.assertIn("visionHudTimer=setInterval(refreshVisionV3Hud,1500)", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)

    def test_universal_emulator_fleet_shows_provider_badges_and_read_only_adb_notes(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Universal Emulator Fleet", html)
        self.assertIn("item.provider_badge", html)
        self.assertIn("fleet-note", html)
        self.assertIn("item.adb_message", html)
        self.assertIn("emulator_engine==='LDPlayer'", html)
        self.assertIn("Direct routine automation remains available for LDPlayer slots only", html)
        self.assertIn("Auto-Capture & Learn is currently supported for LDPlayer slots only", html)

    def test_expanded_character_drawer_stays_inside_fleet_card(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("overflow:visible;height:auto;box-sizing:border-box;min-width:0", html)
        self.assertIn(
            ".character-roster-content{position:relative;right:auto;top:auto;z-index:12;width:100%;height:auto;box-sizing:border-box;padding:10px;",
            html,
        )
        self.assertIn("data-character-select-all", html)
        self.assertIn("data-character-select-none", html)
        self.assertIn("data-scan-characters", html)

    def test_desktop_polling_requires_session_token_and_visible_window(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("async function unlock(value,expiresAt)", html)
        self.assertIn("localStorage.setItem('monkeyBotSessionToken',token)", html)
        self.assertIn("if(document.hidden)return;", html)
        self.assertIn("/api/auth/verify", html)
        self.assertIn("monkeyBotSessionExpiresAt", html)
        self.assertIn("if(logBusy||!token||document.hidden)return;", html)
        self.assertIn("if(galleryBusy||document.hidden)return;", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)


if __name__ == "__main__":
    unittest.main()
