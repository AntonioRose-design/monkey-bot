import unittest

from app.watchdog import EmulatorWatchdog


class EmulatorWatchdogPolicyTests(unittest.TestCase):
    def test_restart_budget_is_bounded_per_instance(self):
        watchdog=EmulatorWatchdog(max_restarts=2,restart_window_seconds=600)
        self.assertTrue(watchdog._allow_restart("slot-a"))
        self.assertTrue(watchdog._allow_restart("slot-a"))
        self.assertFalse(watchdog._allow_restart("slot-a"))
        self.assertTrue(watchdog._allow_restart("slot-b"))

    def test_stopping_an_unstarted_watchdog_is_idempotent(self):
        watchdog=EmulatorWatchdog()
        self.assertTrue(watchdog.stop("not-running"))
        watchdog.stop_all()


if __name__=="__main__":
    unittest.main()
