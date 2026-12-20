import unittest
from PIL import Image
from app.screen_inspector import classify_nest_hud_fast

class FastNestHudTests(unittest.TestCase):
    def test_two_bottom_bar_anchors_promote_nest_hud_to_point_95(self):
        image=Image.new("RGB",(900,1600))
        regions=[
            {"label":"Queen","left":20,"top":1480,"width":60,"height":40,"confidence":90},
            {"label":"Bag","left":450,"top":1480,"width":60,"height":40,"confidence":92},
        ]
        result=classify_nest_hud_fast(image,regions)
        self.assertEqual(result["screen_state"],"nest_hud")
        self.assertEqual(result["screen_confidence"],.95)

    def test_top_bar_or_single_bottom_anchor_is_not_enough(self):
        image=Image.new("RGB",(900,1600))
        regions=[{"label":"Bag","left":450,"top":1480,"width":60,"height":40,"confidence":95}]
        self.assertIsNone(classify_nest_hud_fast(image,regions))

if __name__=="__main__": unittest.main()
