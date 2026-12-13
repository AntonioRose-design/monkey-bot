import unittest

from app.fleet_command import instance_screen_lock


class FleetCommandTests(unittest.TestCase):
    def test_same_nest_reuses_one_exclusive_input_lock(self):
        first = instance_screen_lock("emulator-1")
        second = instance_screen_lock("emulator-1")
        other = instance_screen_lock("emulator-2")
        self.assertIs(first, second)
        self.assertIsNot(first, other)
        self.assertTrue(first.acquire(blocking=False))
        try:
            self.assertFalse(second.acquire(blocking=False))
            self.assertTrue(other.acquire(blocking=False))
            other.release()
        finally:
            first.release()


if __name__ == "__main__":
    unittest.main()
