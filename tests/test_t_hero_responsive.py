"""T hero responsive contract (Antonio-approved preview, fits any device)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class THeroResponsiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.css = (STATIC / "t-hero.css").read_text(encoding="utf-8")

    def test_hero_is_front_door_with_real_controls(self):
        self.assertIn('class="t-hero"', self.html)
        self.assertIn("Proof,<br>Not Promises.", self.html)
        for bid in ("ghostRuntimeButton", "launchNestButton",
                    "remoteRelayButton", "selfHealingButton"):
            self.assertEqual(self.html.count(f'id="{bid}"'), 1, bid)
        body = self.html.split("<body>", 1)[1]
        self.assertLess(body.index('class="t-hero"'),
                        body.index('id="telemetryPanel"'))
        self.assertLess(body.index('id="telemetryPanel"'),
                        body.index('id="simpleModePanel"'))

    def test_restored_art_embedded_no_external_ref(self):
        self.assertIn("data:image/webp;base64,", self.css)
        self.assertNotIn("http://", self.css)
        self.assertNotIn("https://", self.css)
        self.assertIn("/static/t-hero.css", self.html)
        self.assertGreater(self.html.find("/static/t-hero.css"),
                           self.html.find("</style>"))

    def test_fits_desktop_tablet_mobile(self):
        for bp in ("@media(max-width:1024px)", "@media(max-width:768px)",
                   "@media(max-width:480px)"):
            self.assertIn(bp, self.css)
        self.assertIn("background", self.css)
        self.assertIn("center/contain", self.css)  # whole scene, no zoom crop
        self.assertIn("aspect-ratio:16/9", self.css)  # box = art ratio, no crop
        self.assertNotIn("/cover", self.css)  # cover was the zoom crop
        self.assertIn("width:min(100vw,1920px,92dvh)", self.css)  # hero height <=51.75dvh, routines above fold
        self.assertNotIn("156dvh", self.css)  # old cap pushed routines below fold
        self.assertIn("clamp(34px,4.5vw,54px)", self.css)  # fluid headline fits capped hero
        self.assertIn("min-height:44px", self.css)  # touch targets
        self.assertNotIn("86dvh", self.css)  # dead superseded mobile hero height removed
        self.assertIn("grid-template-columns:repeat(2,1fr)", self.css)
        self.assertIn("prefers-reduced-motion", self.css)

    def test_kpi_collapsed_by_default_pet_removed(self):
        # Antonio 2026-12-24 screenshots: the 8% telemetry wall must not
        # be the front door. Collapsed chip by default, tap to expand.
        self.assertIn('<details id="telemetryPanel" class="panel" aria-label',
                      self.html)
        self.assertNotIn('<details id="telemetryPanel" class="panel" open',
                         self.html)
        self.assertIn("Show results", self.html)
        self.assertIn('<details id="telemetryDetails">', self.html)
        self.assertNotIn('<details id="telemetryDetails" open', self.html)
        self.assertNotIn("Companion Pet", self.html)
        self.assertNotIn("data-companion-toggle", self.html)
        self.assertNotIn("companion.js", self.html)
        self.assertIn("Shield protection is never gated", self.html)

    def test_engine_offline_is_not_routines_zero(self):
        # Browser with no local engine: catalog truth, enabled unknown.
        self.assertIn("50 runnable routines · checking engine", self.html)
        self.assertIn("50 runnable routines · engine offline", self.html)
        self.assertIn("50 RUNNABLE · ENGINE OFFLINE", self.html)
        self.assertNotIn("Routines loading", self.html)
        self.assertNotIn("MATRIX PROFILES LOADING", self.html)

if __name__ == "__main__":
    unittest.main()
