import unittest
from unittest.mock import Mock
from app.routines.flyer_common import exit_nest

class FlyerRoutineSafetyTests(unittest.TestCase):
    def test_exit_nest_requires_two_bottom_navigation_anchors(self):
        machine=Mock()
        machine.last_frame.height=1600
        machine.inspect_callback.return_value=[
            {"label":"Bag","top":1500,"height":30},
            {"label":"Quests","top":1500,"height":30},
        ]
        self.assertTrue(exit_nest(machine))

    def test_exit_nest_does_not_accept_commander_profile(self):
        machine=Mock()
        machine.last_frame.height=1600
        machine.inspect_callback.return_value=[
            {"label":"Queen","top":1500,"height":30},
            {"label":"Bag","top":1500,"height":30},
            {"label":"Commander","top":100,"height":40},
        ]
        machine.press_back_callback=None
        self.assertFalse(exit_nest(machine))

if __name__=="__main__": unittest.main()
