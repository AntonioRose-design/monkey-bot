"""Train Ants must go to Soldier Habitats, never the commander portrait.

Live evidence (Antonio screenshots 2026-12-21): nest HUD top-left avatar
opens Commander Info (Gear/Gene/Cell/Totem/Organ); habitats are labeled
Melee/Ranged/Haste Soldier Habitat + Mover Habitat in the nest body;
bottom nav Specialized Ant/Quests/Bag/Mail/Alliance/More.
"""
import inspect
import unittest
from types import SimpleNamespace

from app.runtime_worker import DirectADBExecutor


def inspection(width=900, height=1600, text="", regions=None):
    return {"image": SimpleNamespace(width=width, height=height),
            "text": text, "regions": regions or []}


class AvatarZoneTests(unittest.TestCase):
    def test_commander_avatar_top_left_is_forbidden_zone(self):
        region = {"left": 20, "top": 40, "width": 90, "height": 90}  # avatar
        self.assertTrue(DirectADBExecutor._in_commander_avatar_zone(inspection(), region))

    def test_habitat_labels_are_outside_avatar_zone(self):
        # Screenshot proportions: Melee ~(.27,.27) Ranged ~(.27,.48)
        # Haste ~(.47,.38) Mover ~(.66,.48) Bag ~(.42,.97)
        for cx, cy in [(0.27, 0.27), (0.27, 0.48), (0.47, 0.38), (0.66, 0.48), (0.42, 0.97)]:
            region = {"left": int(900*cx)-40, "top": int(1600*cy)-15, "width": 80, "height": 30}
            self.assertFalse(DirectADBExecutor._in_commander_avatar_zone(inspection(), region), (cx, cy))


class TrainAntsPrepTests(unittest.TestCase):
    def test_train_ants_skips_commander_prep_in_dispatch(self):
        src = inspect.getsource(DirectADBExecutor._execute_unwrapped)
        self.assertIn('if routine_key == "train_ants":', src)
        train_block = src.split('if routine_key == "train_ants":')[1].split("else:")[0]
        self.assertNotIn("_prepare_task_talent_tree(", train_block)
        self.assertNotIn("_prepare_task_commander_gear(", train_block)

    def test_gear_prep_failure_is_nonfatal_and_exits_commander_info(self):
        src = inspect.getsource(DirectADBExecutor._prepare_task_commander_gear)
        self.assertIn("_exit_commander_info", src)
        self.assertIn("continuing", src)

    def test_building_drawer_exits_commander_info_and_rejects_avatar(self):
        src = inspect.getsource(DirectADBExecutor._open_building_drawer)
        self.assertIn("_exit_commander_info", src)
        self.assertIn("_in_commander_avatar_zone", src)
        self.assertIn('"Build"', src)


if __name__ == "__main__":
    unittest.main()


class HabitatPanelFlowTests(unittest.TestCase):
    """Antonio Mover Habitat screenshots 2026-12-21: T1-T6 carousel (T5/T6
    greyed), slider 22/415 -> 415/415, red costs, gold Train Now diamond
    FORBIDDEN, green Train timer, Auto Use modal OK/Cancel + checkbox."""

    def _panel(self, qty_label="415 /415", train_green=True):
        from PIL import Image
        image = Image.new("RGB", (900, 1600), (20, 20, 20))
        # gold Train Now bottom-left, green Train bottom-right
        for x in range(90, 410):
            for y in range(1460, 1560):
                image.putpixel((x, y), (210, 160, 60))
        for x in range(490, 810):
            for y in range(1460, 1560):
                image.putpixel((x, y), (40, 170, 70) if train_green else (210, 160, 60))
        regions = [
            {"label": "T1", "left": 380, "top": 1140, "width": 50, "height": 30, "confidence": 99},
            {"label": "T2", "left": 540, "top": 1140, "width": 50, "height": 30, "confidence": 99},
            {"label": "Train Now", "left": 170, "top": 1500, "width": 160, "height": 40, "confidence": 99},
            {"label": "Train", "left": 600, "top": 1500, "width": 100, "height": 40, "confidence": 99},
            {"label": qty_label, "left": 690, "top": 1260, "width": 130, "height": 35, "confidence": 99},
            {"label": "11/45", "left": 200, "top": 380, "width": 80, "height": 30, "confidence": 99},
        ]
        return {"image": image, "text": "Mover Habitat T1 Mover Train Now Train " + qty_label,
                "regions": regions, "fingerprint": "panel"}

    def test_green_train_never_train_now(self):
        region = DirectADBExecutor._green_train_region(self._panel())
        self.assertIsNotNone(region)
        self.assertEqual(region["label"], "Train")
        self.assertGreater(region["left"], 450)

    def test_no_green_train_means_no_tap(self):
        self.assertIsNone(DirectADBExecutor._green_train_region(self._panel(train_green=False)))

    def test_quantity_from_slider_row_not_habitat_level(self):
        self.assertEqual(DirectADBExecutor._training_quantity(self._panel("22 /415")), (22, 415))

    def test_affordable_qty_from_red_costs(self):
        panel = self._panel()
        panel["regions"].append(
            {"label": "2,482/12.4K", "left": 60, "top": 1380, "width": 180, "height": 30, "confidence": 99})
        # 415 * 2482/12400 ~= 83
        self.assertEqual(DirectADBExecutor._training_affordable_qty(panel, 415, 415), 83)

    def test_auto_use_modal_detection(self):
        modal = {"text": "Auto Use You will get the required resources after using these! "
                         "Resource Boxes are automatically used during Auto Use. Cancel OK",
                 "regions": []}
        self.assertTrue(DirectADBExecutor._is_auto_use_modal(modal))
        self.assertFalse(DirectADBExecutor._is_auto_use_modal(self._panel()))

    def test_training_started_requires_queue_evidence(self):
        before = self._panel()
        after = {"text": "Mover Habitat Training 03:22:50 Help", "regions": [], "fingerprint": "queue"}
        self.assertTrue(DirectADBExecutor._training_started(before, after))
        self.assertFalse(DirectADBExecutor._training_started(before, self._panel()))

    def test_configured_t1_selected_from_carousel(self):
        tier, region = DirectADBExecutor(harvester=object())._training_tier_region(self._panel(), "T1")
        self.assertEqual(tier, "T1")

    def test_building_queue_is_never_a_tap_target(self):
        # Antonio 2026-12-25: Train Ants clicked the building queue, then
        # the application closed. Queue indicators must be refused by the
        # central tap filter; exact green "Train" and drawer "Build" pass.
        from app.destination_proof import filter_tap_targets
        cands = [{"label": label} for label in (
            "Queue", "Building Queue", "Construction Queue",
            "Train Now", "Train", "Build")]
        kept = [c["label"] for c in filter_tap_targets(cands)]
        self.assertEqual(kept, ["Train", "Build"])

    def test_drawer_openers_exclude_queue_labels(self):
        import app.auto_explorer as explorer
        import app.gameplay_suite as suite
        self.assertNotIn("Queue", explorer.DRAWER_OPENERS)
        self.assertFalse(any("queue" in label.casefold()
                             for label in explorer.DRAWER_OPENERS))
        src = inspect.getsource(DirectADBExecutor._open_building_drawer)
        self.assertNotIn('"Building Queue"', src)
        self.assertNotIn('"Construction Queue"', src)
        self.assertNotIn('"Queue"', src)
        self.assertNotIn('"Queue"', inspect.getsource(suite._open_colony_drawer))

    def test_train_now_is_monetization_blocked(self):
        from app.auto_explorer import is_monetization_blocked
        self.assertTrue(is_monetization_blocked("Train Now"))
        self.assertFalse(is_monetization_blocked("Train"))

    def test_auto_use_option_in_catalog(self):
        from app.automation import safe_options
        self.assertTrue(safe_options("train_ants", {})["auto_use_bag_resource_boxes"])
        self.assertFalse(safe_options(
            "train_ants", {"auto_use_bag_resource_boxes": False})["auto_use_bag_resource_boxes"])
