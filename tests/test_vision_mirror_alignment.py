from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class VisionMirrorAlignmentTests(unittest.TestCase):
    def test_xray_overlay_is_scoped_to_intrinsic_image_frame(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn(".screen-image-frame{position:relative;display:inline-block", html)
        self.assertIn(".screen-image-frame img{display:block;width:auto;height:auto", html)
        self.assertIn("inner.appendChild(svg)", html)
        self.assertIn("ensureScreenImageFrame(mirror)", html)
        self.assertIn("const placeholder=byId('screenFrame').querySelector('.screen-placeholder');if(placeholder)placeholder.remove();", html)

    def test_teach_coordinates_are_measured_from_rendered_game_image(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("const rect=image.getBoundingClientRect()", html)
        self.assertIn("(event.clientX-rect.left)/rect.width", html)
        self.assertIn("(event.clientY-rect.top)/rect.height", html)

    def test_live_vision_hud_is_refreshed_from_mirror(self):
        html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn("/api/vision-intelligence/live?instance_id=", html)
        self.assertIn("def get_live_vision_hud(instance_id: str)", main)
        self.assertIn("vision_v3.observe_frame(", main)
        self.assertIn("scene_confidence_pct", main)

    def test_commander_info_accepts_singular_and_plural_talent_labels(self):
        worker = (ROOT / "app" / "runtime_worker.py").read_text(encoding="utf-8")
        self.assertIn('talent_labels = ("Talent", "Talents")', worker)
        self.assertIn("self._best_region(inspection, talent_labels)", worker)


if __name__ == "__main__":
    unittest.main()
