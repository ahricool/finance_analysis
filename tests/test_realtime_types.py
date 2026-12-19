# -*- coding: utf-8 -*-
"""Concurrency regression tests for realtime circuit-breaker state."""

import threading
import unittest
from unittest.mock import patch

from finance_analysis.integrations.market_data.realtime_types import CircuitBreaker


class CircuitBreakerConcurrencyTestCase(unittest.TestCase):
    def setUp(self):
        # Advancing the cooldown must be independent of scheduling the two probe threads.
        self.now = 100.0
        self.enterContext(patch("finance_analysis.integrations.market_data.realtime_types.monotonic", lambda: self.now))

    def test_half_open_allows_only_one_concurrent_probe(self):
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=10,
            half_open_max_calls=1,
        )
        breaker.record_failure("fuyao", "boom")
        self.assertFalse(breaker.is_available("fuyao"))
        self.now += breaker.cooldown_seconds

        barrier = threading.Barrier(2)
        allowed = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=1)
                allowed.append(breaker.is_available("fuyao"))
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertEqual(errors, [])
        self.assertCountEqual(allowed, [True, False])
        self.assertEqual(breaker.get_status()["fuyao"], CircuitBreaker.HALF_OPEN)

    def test_concurrent_record_updates_keep_state_consistent(self):
        breaker = CircuitBreaker(
            failure_threshold=3,
            cooldown_seconds=60.0,
            half_open_max_calls=1,
        )
        barrier = threading.Barrier(4)
        errors = []

        def record_success():
            try:
                barrier.wait(timeout=1)
                for _ in range(100):
                    breaker.record_success("fuyao")
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        def record_failure():
            try:
                barrier.wait(timeout=1)
                for _ in range(100):
                    breaker.record_failure("fuyao", "network")
            except Exception as exc:  # pragma: no cover - thread collection
                errors.append(exc)

        threads = [
            threading.Thread(target=record_success),
            threading.Thread(target=record_success),
            threading.Thread(target=record_failure),
            threading.Thread(target=record_failure),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertEqual(errors, [])
        state = breaker._states["fuyao"]
        self.assertIn(state["state"], {CircuitBreaker.CLOSED, CircuitBreaker.OPEN, CircuitBreaker.HALF_OPEN})
        self.assertGreaterEqual(state["failures"], 0)
        self.assertGreaterEqual(state["half_open_calls"], 0)

    def test_half_open_not_stuck_after_inconclusive_probe(self):
        """Regression: a probe that returns None (no record_success/record_failure)
        must not permanently block the source in HALF_OPEN."""
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=10,
            half_open_max_calls=1,
        )
        # Trip the breaker
        breaker.record_failure("src", "boom")
        self.now += breaker.cooldown_seconds

        # Probe goes through (OPEN -> HALF_OPEN -> slot consumed)
        self.assertTrue(breaker.is_available("src"))
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.HALF_OPEN)

        # The probe takes three seconds. A new cooldown starts at the inconclusive result.
        self.now += 3
        breaker.record_inconclusive("src")
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.OPEN)

        self.now += breaker.cooldown_seconds - 3
        self.assertFalse(breaker.is_available("src"))
        self.now += 3
        self.assertTrue(breaker.is_available("src"))

    def test_half_open_self_heals_without_callback(self):
        """If neither record_success/record_failure/record_inconclusive is called,
        the HALF_OPEN state self-heals after another cooldown period."""
        breaker = CircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=10,
            half_open_max_calls=1,
        )
        breaker.record_failure("src", "boom")
        self.now += breaker.cooldown_seconds

        # First probe consumes the slot
        self.assertTrue(breaker.is_available("src"))
        # Slot exhausted, blocked
        self.assertFalse(breaker.is_available("src"))

        # After cooldown, self-healing allows another probe
        self.now += breaker.cooldown_seconds
        self.assertTrue(breaker.is_available("src"))

    def test_record_inconclusive_noop_in_closed(self):
        """record_inconclusive must be a no-op when the breaker is CLOSED."""
        breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=60.0)
        breaker.record_success("src")
        breaker.record_inconclusive("src")
        self.assertEqual(breaker.get_status()["src"], CircuitBreaker.CLOSED)


if __name__ == "__main__":
    unittest.main()
