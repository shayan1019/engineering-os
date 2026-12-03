#!/usr/bin/env python3
"""The prompt hook routes each request on its own words and keeps method depth out of the task skills."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eos_host_hooks as hooks  # noqa: E402


class AdaptiveRouting(unittest.TestCase):
    def test_a_new_request_is_routed_on_its_own_words_not_the_previous_task(self):
        text = hooks.routing_text("Audit the login flow for secret leakage", "Redesign the settings page layout", "", {})
        self.assertEqual(text, "Audit the login flow for secret leakage")

    def test_a_short_follow_up_borrows_the_request_it_refers_to(self):
        text = hooks.routing_text("do it", "Add an index on orders.customer_id", "", {})
        self.assertIn("orders.customer_id", text)
        self.assertIn("do it", text)

    def test_a_short_follow_up_without_history_is_just_itself(self):
        self.assertEqual(hooks.routing_text("ok", "", "", {}), "ok")

    def test_simple_work_gets_fewer_skills_and_specialists_than_complex_work(self):
        self.assertEqual(hooks.caps("rename variable x to count in utils.py", "low"), (3, 2))
        self.assertEqual(hooks.caps("rename variable x", "high"), (5, 4))
        long_task = "migrate the billing service to the new queue and update every consumer and its tests " * 2
        self.assertEqual(hooks.caps(long_task, "medium"), (5, 4))


if __name__ == "__main__":
    unittest.main()
