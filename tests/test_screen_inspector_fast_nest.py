import unittest
from PIL import Image
from app.screen_inspector import classify_nest_hud_fast

class FastNestHudTests(unittest.TestCase):
    def test_two_bottom_bar_anchors_promote_nest_hud_with_derived_confidence(self):
        image=Image.new("RGB",(900,1600))
        regions=[
            {"label":"Queen","left":20,"top":1480,"width":60,"height":40,"confidence":90},
            {"label":"Bag","left":450,"top":1480,"width":60,"height":40,"confidence":92},
        ]
        result=classify_nest_hud_fast(image,regions)
        self.assertEqual(result["screen_state"],"nest_hud")
        self.assertEqual(result["screen_confidence"],.94)  # derived: 0.86+0.04*2, not flat .95

    def test_entrance_launcher_with_bottom_anchors_is_still_nest_hud(self):
        # Live nest HUD carries the clipped "Entra..." launcher top-right;
        # it must not veto the bottom-anchor classification (that veto left
        # Deep Tally on an unknown/confidence-0 frame).
        image=Image.new("RGB",(900,1600))
        regions=[
            {"label":"Queen","left":60,"top":1520,"width":60,"height":40,"confidence":90},
            {"label":"Quests","left":240,"top":1520,"width":60,"height":40,"confidence":90},
            {"label":"Bag","left":470,"top":1520,"width":60,"height":40,"confidence":92},
            {"label":"Mail","left":650,"top":1520,"width":60,"height":40,"confidence":90},
            {"label":"Entra...","left":620,"top":140,"width":80,"height":40,"confidence":88},
            {"label":"Commander","left":20,"top":40,"width":90,"height":40,"confidence":90},
            {"label":"Power","left":130,"top":40,"width":70,"height":40,"confidence":90},
        ]
        result=classify_nest_hud_fast(image,regions)
        self.assertIsNotNone(result)
        self.assertEqual(result["screen_state"],"nest_hud")
        self.assertEqual(result["matched_anchors"],["bag","mail","queen","quests"])

    def test_entrance_without_bottom_anchors_is_not_nest_hud(self):
        image=Image.new("RGB",(900,1600))
        regions=[
            {"label":"Entrance","left":400,"top":120,"width":100,"height":40,"confidence":95},
            {"label":"Bag","left":470,"top":1520,"width":60,"height":40,"confidence":92},
        ]
        self.assertIsNone(classify_nest_hud_fast(image,regions))

    def test_modal_with_bottom_anchors_is_not_nest_hud(self):
        image=Image.new("RGB",(900,1600))
        regions=[
            {"label":"Queen","left":60,"top":1520,"width":60,"height":40,"confidence":90},
            {"label":"Bag","left":470,"top":1520,"width":60,"height":40,"confidence":92},
            {"label":"Gift Center","left":400,"top":120,"width":100,"height":40,"confidence":95},
        ]
        self.assertIsNone(classify_nest_hud_fast(image,regions))

    def test_top_bar_or_single_bottom_anchor_is_not_enough(self):
        image=Image.new("RGB",(900,1600))
        regions=[{"label":"Bag","left":450,"top":1480,"width":60,"height":40,"confidence":95}]
        self.assertIsNone(classify_nest_hud_fast(image,regions))

if __name__=="__main__": unittest.main()
