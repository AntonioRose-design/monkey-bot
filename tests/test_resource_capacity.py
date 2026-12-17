import unittest
from unittest.mock import patch

from app.resource_capacity import (
    MAX_REQUESTED_CONCURRENCY,
    plan_rotation_capacity,
)


class RotationCapacityTests(unittest.TestCase):
    def test_capacity_is_limited_by_the_tighter_cpu_or_memory_budget(self):
        plan = plan_rotation_capacity(100, {
            "logical_cpus": 16,
            "available_memory_mb": 12_000,
        })
        self.assertEqual(plan["cpu_capacity"], 8)
        self.assertEqual(plan["memory_capacity"], 6)
        self.assertEqual(plan["effective_concurrency"], 6)
        self.assertEqual(plan["limited_by"], ["memory", "cpu"] if False else ["cpu", "memory"])

    def test_requested_limit_is_respected_when_host_has_more_capacity(self):
        plan = plan_rotation_capacity(4, {
            "logical_cpus": 64,
            "available_memory_mb": 128_000,
        })
        self.assertEqual(plan["effective_concurrency"], 4)
        self.assertEqual(plan["limited_by"], [])

    def test_insufficient_free_memory_admits_no_new_guest(self):
        plan = plan_rotation_capacity(8, {
            "logical_cpus": 32,
            "available_memory_mb": 2500,
        })
        self.assertEqual(plan["effective_concurrency"], 0)
        self.assertFalse(plan["admitted"])
        self.assertIn("memory", plan["limited_by"])

    def test_memory_and_cpu_budgets_recalculate_from_fresh_snapshots(self):
        first = plan_rotation_capacity(20, {
            "logical_cpus": 32,
            "available_memory_mb": 20_000,
        })
        second = plan_rotation_capacity(20, {
            "logical_cpus": 8,
            "available_memory_mb": 5_000,
        })
        self.assertGreater(first["effective_concurrency"], second["effective_concurrency"])

    def test_requested_concurrency_has_a_guardrail(self):
        for invalid in (0, -1, MAX_REQUESTED_CONCURRENCY + 1, True, "12"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    plan_rotation_capacity(invalid, {
                        "logical_cpus": 16,
                        "available_memory_mb": 16_000,
                    })

    def test_operator_budgets_are_validated(self):
        with patch.dict("os.environ", {"MONKEY_BOT_ROTATION_SLOT_MEMORY_MB": "0"}):
            with self.assertRaisesRegex(ValueError, "MONKEY_BOT_ROTATION_SLOT_MEMORY_MB"):
                plan_rotation_capacity(2, {
                    "logical_cpus": 16,
                    "available_memory_mb": 16_000,
                })


if __name__ == "__main__":
    unittest.main()
