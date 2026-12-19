"""Actual POSIX signal/exit codes with only in-process fake transports and a SQLite ledger."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


class GracefulShutdown(unittest.TestCase):
    def scenario(self, case, role="trader", code=0):
        child = Path(__file__).with_name("shutdown_child.py")
        proc = subprocess.run([sys.executable, "-I", "-S", str(child), case, role],
                              env={}, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertTrue(proc.stdout, proc.stderr)
        self.assertNotIn("was never awaited", proc.stderr)
        self.assertNotIn("exception was never retrieved", proc.stderr)
        if case.startswith("native-"):
            self.assertIn("unresolved drain", proc.stderr)
        if case in ("hang-write", "ambiguous-write", "hang-heartbeat", "hang-contract", "hang-periodic"):
            self.assertIn("refusing replay", proc.stderr)
        trace, ledger, values = json.loads(proc.stdout)
        self.assertEqual(trace[-1], "redis-closed")
        self.assertNotIn("mismatch", trace)
        if case in ("lost", "stream-lost", "replace-on-stop", "after-renew", "quote-race", "bar-race",
                    "between-batches", "between-phases", "contract-race"):
            self.assertIn("successor", values)
            self.assertNotIn("released", trace)
        elif case in ("hang-acquire", "hang-read", "hang-release"):
            self.assertNotIn("released", trace)
        elif case != "startup":
            self.assertEqual(trace[-2], "released")
            self.assertEqual(trace.count("released"), 1)
        return trace, ledger

    def test_daemon_transport_overrides_unbounded_options(self):
        trace, _ = self.scenario("transport", "streamer")
        self.assertIn("limits-applied", trace)

    def test_renewal_timeout_does_not_abandon_exchange_writer(self):
        trace, ledger = self.scenario("hang-renew-flight", code=1)
        self.assertEqual(ledger, [["original-id", "FILLED"]])
        self.assertEqual(trace.count("original-id"), 1)
        self.assertLess(trace.index("renew-start"), trace.index("writer-returned"))
        self.assertLess(trace.index("FILLED"), trace.index("released"))

    def test_hung_renewal_unblocks_admission_and_fences(self):
        trace, _ = self.scenario("hang-renew", code=1)
        self.assertEqual(trace.count("renew-start"), 1)
        self.assertLess(trace.index("mutex-free-fenced"), trace.index("released"))

    def test_hung_redis_lifecycle_and_exchange_close(self):
        for role, cases in (
            ("trader", ["hang-read", "hang-acquire", "hang-heartbeat", "hang-exchange-close"]),
            ("streamer", ["hang-acquire", "hang-close", "hang-release"]),
        ):
            for case in cases:
                with self.subTest(role=role, case=case):
                    trace, _ = self.scenario(case, role, 1)
                    if case == "hang-release":
                        self.assertEqual(trace.count("release-start"), 1)

    def test_unanswered_exec_is_not_replayed(self):
        for case in ("hang-write", "ambiguous-write", "hang-contract", "hang-batch", "hang-periodic"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, "streamer", 1)
                marker = {"hang-batch": "quote-10", "hang-contract": "contract-write"}.get(case, "quote-committed")
                self.assertEqual(trace.count(marker), 1)
                self.assertLess(trace.index("sdk-closed"), trace.index("released"))

    def test_own_renewal_retries_only_a_confirmed_abort(self):
        trace, _ = self.scenario("own-renewal", "streamer")
        self.assertEqual(trace.count("watch-conflict"), 1)
        self.assertEqual(trace.count("quote-committed"), 1)

    def test_redis_token_change_after_renew_and_during_exec(self):
        for case in ("after-renew", "quote-race", "bar-race", "between-phases", "between-batches", "contract-race"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, "streamer", 1)
                self.assertIn("taken-over", trace)
                if case == "after-renew":
                    self.assertEqual(trace.count("drain-renewal"), 2)
                    self.assertLess(trace.index("taken-over"), trace.index("quote-10"))
                if case == "between-phases":
                    self.assertNotIn("quote-10", trace)
                self.assertEqual(trace.count("exec-aborted"), int(case.endswith("-race")))
                self.assertEqual(trace.count("quote-committed"), int(case in ("bar-race", "between-batches")))
                self.assertNotIn("bar-written", trace)
                self.assertNotIn("contract-write", trace)
                self.assertEqual(trace.count("sdk-closed"), 1)

    def test_provider_and_queued_waits(self):
        for case in ("hang-unsubscribe", "hang-sdk-close", "hang-connect"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, "streamer", 1)
                self.assertEqual(trace.count("sdk-closed"), 1)
                if case == "hang-connect":
                    self.assertLess(trace.index("queue-resolved"), trace.index("connect-cancelled"))
                    self.assertNotIn("subscribe", trace)

    def test_subscription_start_outcomes_while_running(self):
        failed, _ = self.scenario("startup-error", "streamer", 1)  # no external stop
        self.assertLess(failed.index("startup-error"), failed.index("stop"))
        normal, _ = self.scenario("normal-start", "streamer")
        self.assertLess(normal.index("still-serving"), normal.index("stop"))

    def test_unresolved_native_work_never_releases_early(self):
        for role, case in (("trader", "native-db"), ("streamer", "native-sdk"), ("streamer", "native-reader")):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, role, int(case == "native-sdk"))
                finished = "thread-finished" if role == "trader" else "native-returned"
                self.assertLess(trace.index("renewed"), trace.index(finished))
                self.assertLess(trace.index(finished), trace.index("released"))
                if case == "native-sdk":
                    self.assertLess(trace.index(finished), trace.index("sdk-closed"))

    def test_signal_during_bootstrap(self):
        for role in ("trader", "streamer"):
            with self.subTest(role=role):
                trace, _ = self.scenario("startup", role)
                self.assertIn("boot-finished", trace)
                self.assertNotIn("released", trace)
                self.assertNotIn("connect", trace)

    def test_idle_and_rate_limit_backoff(self):
        for case in ("idle", "backoff"):
            trace, _ = self.scenario(case)
            self.assertIn("exchange-closed", trace)
            if case == "idle":
                self.assertEqual(trace.count("recv"), 1)
                self.assertLess(trace.index("ws-closed"), trace.index("exchange-closed"))
            self.assertNotIn("claim", trace)

    def test_repeated_signals_preserve_one_exchange_id_and_receipt(self):
        for case, state in (("flight", "FILLED"), ("unknown", "UNKNOWN")):
            trace, ledger = self.scenario(case)
            self.assertEqual(ledger, [["original-id", state]])
            self.assertEqual(trace.count("original-id"), 1)
            self.assertGreaterEqual(trace.count("stop"), 3)  # two signals plus service finalizer
            self.assertLess(trace.index(state), trace.index("exchange-closed"))
            self.assertNotIn("listen", trace[trace.index("stop"):])

    def test_existing_unknown_id_is_queried_without_resubmission(self):
        trace, ledger = self.scenario("reconcile")
        self.assertEqual(trace.count("lookup-original-id"), 1)
        self.assertNotIn("claim", trace)
        self.assertNotIn("original-id", trace)
        self.assertEqual(ledger, [["original-id", "FILLED"]])

    def test_failed_receipt_keeps_claim_and_fails_shutdown(self):
        trace, ledger = self.scenario("receipt-error", code=1)
        self.assertEqual(trace.count("original-id"), 1)
        self.assertIn("receipt-error", trace)
        self.assertEqual(ledger, [["original-id", "SENDING"]])

    def test_stop_or_lost_token_during_claim(self):
        for case, code in (("claim", 0), ("lost", 1)):
            trace, ledger = self.scenario(case, code=code)
            self.assertEqual(ledger, [] if case == "claim" else [["original-id", "SENDING"]])
            self.assertEqual(trace.count("unsent"), int(case == "claim"))
            self.assertNotIn("original-id", trace)

    def test_stop_during_leverage_protection_or_cancel_claim(self):
        for case in ("leverage", "cancel", "protect", "market"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case)
                self.assertEqual(trace.count("claimed"), 1)
                self.assertEqual(trace.count("unsent"), 1)
                self.assertNotIn("unexpected-write", trace)
                self.assertIn("boundary-finished", trace)

    def test_option_and_simulation_notifications_finish_before_release(self):
        for case in ("options", "simulation"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case)
                self.assertLess(trace.index("renewed"), trace.index("delivery-finished"))
                self.assertLess(trace.index("delivery-finished"), trace.index("released"))

    def test_draining_thread_keeps_lease(self):
        trace, _ = self.scenario("thread")
        self.assertLess(trace.index("renewed"), trace.index("thread-finished"))
        self.assertLess(trace.index("thread-finished"), trace.index("released"))

    def test_exchange_close_failure(self):
        for case in ("client-error", "redis-error"):
            trace, _ = self.scenario(case, code=1)
            self.assertIn("exchange-closed", trace)

    def test_failed_thread_during_background_cancellation(self):
        trace, _ = self.scenario("background-error", "streamer", 1)
        self.assertLess(trace.index("write-failed"), trace.index("released"))

    def test_stop_during_connect_or_retry(self):
        for case in ("connecting", "reconnect"):
            trace, _ = self.scenario(case, "streamer")
            self.assertEqual(trace.count("connect"), 1)
            self.assertNotIn("subscribe", trace)
            self.assertEqual(trace.count("sdk-closed"), 1)

    def test_streamer_drains_valid_events_closes_even_on_error(self):
        for case in ("flush", "sdk-error", "unsubscribe-error", "flush-error"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, "streamer", int(case != "flush"))
                self.assertEqual(trace.count("quote-10"), 1)
                self.assertNotIn("quote-99", trace)
                self.assertLess(trace.index("quote-10"), trace.index("unsubscribe"))
                self.assertEqual(trace.count("sdk-closed"), 1)

    def test_renewal_continues_while_unsubscribing(self):
        trace, _ = self.scenario("slow-sdk", "streamer")
        self.assertLess(trace.index("renewed"), trace.index("unsubscribe-finished"))
        self.assertLess(trace.index("unsubscribe-finished"), trace.index("released"))

    def test_streamer_lost_token_skips_final_publish(self):
        for case in ("stream-lost", "replace-on-stop"):
            trace, _ = self.scenario(case, "streamer", 1)
            self.assertNotIn("quote-10", trace)

    def test_warming_candle_keeps_confirmed_version(self):
        trace, _ = self.scenario("candles", "streamer")
        self.assertEqual(trace.count("bar-written"), 1)
        self.assertEqual(trace.count("confirmed-current"), 1)

    def test_contract_periodic_and_final_flush(self):
        for case in ("periodic", "contract", "contract-error"):
            with self.subTest(case=case):
                trace, _ = self.scenario(case, "streamer", int(case == "contract-error"))
                self.assertEqual(trace.count("contract-write"), 1)
                if case == "periodic":
                    self.assertLess(trace.index("exec-finished"), trace.index("released"))


if __name__ == "__main__":
    unittest.main()
