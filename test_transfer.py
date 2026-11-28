"""Regression checks for upload scheduling on the shared wireless link."""
import unittest
from unittest.mock import patch

import transfer


class UploadSchedulingTest(unittest.TestCase):
    def block(self, state):
        self.now = 10.0
        def advance(seconds):
            self.now += seconds

        with patch.object(transfer.time, "monotonic", lambda: self.now), \
             patch.object(transfer.time, "sleep", advance):
            return transfer._next_block_size(state, last_ack=10.0)

    def test_continuous_input_uses_control_round_trip(self):
        for rtt, size, delay in [(0.010, 4096, 0.04), (0.080, 2048, 0.25)]:
            with self.subTest(rtt=rtt):
                self.assertEqual(self.block(lambda: (self.now, (self.now - rtt, rtt))), size)
                self.assertAlmostEqual(self.now, 10 + delay)

    def test_missing_fresh_ack_yields_to_input(self):
        self.assertEqual(self.block(lambda: (self.now, (9.0, 0.01))), 2048)
        self.assertAlmostEqual(self.now, 10.25)

    def test_stopping_input_resumes_after_idle_window(self):
        self.assertEqual(self.block(lambda: (10.0, (9.0, 0.01))), 8192)
        self.assertAlmostEqual(self.now, 10.18)

    def test_leaving_tablet_restores_laptop_budget(self):
        def state():
            if self.now >= 10.01:
                return None
            return self.now, (9.0, 0.01)
        self.assertEqual(self.block(state), 65536)
        self.assertAlmostEqual(self.now, 10.02)
