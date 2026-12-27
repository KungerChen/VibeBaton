"""Concurrency and Windows rotation retry tests for UsageLedger and usage summaries."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from vibebaton import assistant_telemetry
from vibebaton.assistant_telemetry import UsageLedger, summarize_provider_usage
from vibebaton.assistant_transport import TokenUsage
from vibebaton.web_assistant import summarize_usage


def _win_permission_error(winerror: int | None, message: str = "sharing violation") -> PermissionError:
    exc = PermissionError(13, message)
    if winerror is not None:
        exc.winerror = winerror  # type: ignore[attr-defined]
    return exc


class TestUsageLedgerConcurrencyAndRotation(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "local" / "assistant_usage.jsonl"
        self.workspace = self.directory / "workspace"
        self.ledger = UsageLedger(self.path)

    def _append_row(
        self,
        model: str,
        *,
        provider: str = "example",
        prompt_tokens: int = 100,
        completion_tokens: int = 20,
        reported_cost_usd: float = 0.25,
    ) -> None:
        tokens: TokenUsage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }
        self.ledger.append(
            channel="api",
            provider=provider,
            model=model,
            workspace_path=self.workspace,
            tokens=tokens,
            reported_cost_usd=reported_cost_usd,
        )

    def test_normal_aggregation_across_backup_and_current(self) -> None:
        """Baseline: normal accumulation and summary across .1 and current file."""
        for idx in range(3):
            self._append_row(f"m-{idx}", prompt_tokens=100, completion_tokens=50, reported_cost_usd=0.5)

        current_size = self.path.stat().st_size
        with patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10):
            self._append_row("m-3", prompt_tokens=200, completion_tokens=50, reported_cost_usd=1.0)

        backup = self.path.with_name(self.path.name + ".1")
        self.assertTrue(backup.exists())
        self.assertEqual(len(backup.read_text(encoding="utf-8").splitlines()), 3)
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 1)

        provider_summary = summarize_provider_usage(self.path, "example")
        self.assertEqual(provider_summary["calls"], 4)
        self.assertEqual(provider_summary["tokens"], 700)
        self.assertEqual(provider_summary["estimated_cost_usd"], 2.5)

        web_summary = summarize_usage(self.path)
        self.assertEqual(web_summary["calls"], 4)
        self.assertEqual(web_summary["tokens"], 700)
        self.assertEqual(web_summary["reported_cost_usd"], 2.5)

        total = self.ledger.total_cost()
        self.assertAlmostEqual(total.amount or 0.0, 2.5)

    def _assert_reader_does_not_miss_rotated_file(self, reader_fn) -> None:
        for idx in range(5):
            self._append_row(f"pre-{idx}", prompt_tokens=10, completion_tokens=5, reported_cost_usd=0.1)

        backup = self.path.with_name(self.path.name + ".1")
        current_size = self.path.stat().st_size
        backup_checked = threading.Event()
        rotation_done = threading.Event()
        reader_tid: list[int] = []
        orig_open = Path.open

        def intercepted_open(path_self: Path, *args, **kwargs):
            if threading.get_ident() in reader_tid and path_self == backup:
                try:
                    return orig_open(path_self, *args, **kwargs)
                finally:
                    backup_checked.set()
                    rotation_done.wait(timeout=0.15)
            return orig_open(path_self, *args, **kwargs)

        def run_writer() -> None:
            self.assertTrue(backup_checked.wait(timeout=2.0))
            with patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10):
                self._append_row("after-rotate", prompt_tokens=10, completion_tokens=5, reported_cost_usd=0.1)
            rotation_done.set()

        reader_result: dict[str, object] = {}

        def run_reader() -> None:
            reader_tid.append(threading.get_ident())
            reader_result.update(reader_fn())

        with patch.object(Path, "open", intercepted_open):
            writer = threading.Thread(target=run_writer)
            reader = threading.Thread(target=run_reader)
            writer.start()
            reader.start()
            reader.join(timeout=5.0)
            writer.join(timeout=5.0)

        self.assertFalse(reader.is_alive())
        self.assertFalse(writer.is_alive())
        # Reader must see either the pre-rotation 5 calls or post-rotation 6 calls, never just 1.
        self.assertIn(reader_result["calls"], (5, 6))
        after = reader_fn()
        self.assertEqual(after["calls"], 6)

    def test_summarize_provider_usage_synchronized_with_rotation(self) -> None:
        now = datetime.now(timezone.utc).timestamp() + 60.0
        self._assert_reader_does_not_miss_rotated_file(
            lambda: summarize_provider_usage(self.path, "example", now=now),
        )

    def test_web_summarize_usage_synchronized_with_rotation(self) -> None:
        self._assert_reader_does_not_miss_rotated_file(
            lambda: summarize_usage(self.path),
        )

    def test_replace_retries_transient_windows_sharing_error(self) -> None:
        self._append_row("before")
        current_size = self.path.stat().st_size
        orig_replace = Path.replace
        attempts = 0

        def flaky_replace(path_self: Path, target: Path):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _win_permission_error(32)
            if attempts == 2:
                raise _win_permission_error(5, "access denied")
            return orig_replace(path_self, target)

        with (
            patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10),
            patch.object(Path, "replace", flaky_replace),
        ):
            self._append_row("after")

        self.assertEqual(attempts, 3)
        backup = self.path.with_name(self.path.name + ".1")
        self.assertTrue(backup.exists())
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["model"], "before")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["model"], "after")
        self.assertEqual(summarize_usage(self.path)["calls"], 2)

    def test_replace_persistent_windows_lock_degrades_without_losing_record(self) -> None:
        self._append_row("before")
        current_size = self.path.stat().st_size
        attempts = 0

        def always_locked_replace(path_self: Path, target: Path):
            nonlocal attempts
            attempts += 1
            raise _win_permission_error(32)

        with (
            patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10),
            patch.object(assistant_telemetry, "_ROTATE_RETRY_TIMEOUT_SEC", 0.03),
            patch.object(assistant_telemetry, "_ROTATE_RETRY_INTERVAL_SEC", 0.005),
            patch.object(Path, "replace", always_locked_replace),
        ):
            self._append_row("after-degraded")

        self.assertGreaterEqual(attempts, 2)
        rows = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["model"] for r in rows], ["before", "after-degraded"])
        self.assertEqual(summarize_usage(self.path)["calls"], 2)

    def test_replace_non_sharing_permission_error_is_not_swallowed(self) -> None:
        self._append_row("before")
        current_size = self.path.stat().st_size

        def access_error_replace(path_self: Path, target: Path):
            raise _win_permission_error(None, "permission denied")

        with (
            patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10),
            patch.object(Path, "replace", access_error_replace),
        ):
            with self.assertRaises(PermissionError):
                self._append_row("should-fail")

    def test_concurrent_readers_and_rotations_never_fail(self) -> None:
        self._append_row("seed")
        seed_size = self.path.stat().st_size
        stop = threading.Event()
        errors: list[BaseException] = []

        def reader_loop() -> None:
            try:
                while not stop.is_set():
                    p = summarize_provider_usage(self.path, "example")
                    w = summarize_usage(self.path)
                    self.assertGreaterEqual(p["calls"], 1)
                    self.assertGreaterEqual(w["calls"], 1)
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        with patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", seed_size * 2 + 10):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(reader_loop), pool.submit(reader_loop)]
                for idx in range(20):
                    self._append_row(f"burst-{idx}")
                stop.set()
                for fut in futures:
                    fut.result()

        self.assertEqual(errors, [])

    def test_summarize_usage_skips_out_of_range_iso_timestamps(self) -> None:
        rows = [
            {"time": "0001-01-01T00:00:00", "provider": "example", "model": "old", "tokens": {"prompt_tokens": 10}},
            {"time": "2026-12-07T08:00:00+00:00", "provider": "example", "model": "ok", "tokens": {"prompt_tokens": 5}},
        ]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        summary = summarize_usage(self.path, since=1_700_000_000.0, until=2_000_000_000.0)
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["tokens"], 5)

    def test_total_cost_caches_until_append_rotate_replace_or_delete(self) -> None:
        self._append_row("m-0", reported_cost_usd=0.5)
        self._append_row("m-1", reported_cost_usd=0.75)

        backup = self.path.with_name(self.path.name + ".1")
        orig_open = Path.open
        read_opens = 0

        def counting_open(path_self: Path, mode: str = "r", *args, **kwargs):
            nonlocal read_opens
            if path_self in (self.path, backup) and "r" in mode:
                read_opens += 1
            return orig_open(path_self, mode, *args, **kwargs)

        with patch.object(Path, "open", counting_open):
            first = self.ledger.total_cost()
            self.assertAlmostEqual(first.amount or 0.0, 1.25)
            self.assertEqual(first.source, "billed")
            self.assertEqual(read_opens, 1)

            # Mutating caller's CostTotal must not corrupt the cached value.
            first.add(99.0, "api_estimate")

            second = self.ledger.total_cost()
            self.assertAlmostEqual(second.amount or 0.0, 1.25)
            self.assertEqual(second.source, "billed")
            self.assertEqual(read_opens, 1)

            # Appending invalidates the cache immediately.
            self._append_row("m-2", reported_cost_usd=0.25)
            third = self.ledger.total_cost()
            self.assertAlmostEqual(third.amount or 0.0, 1.5)
            self.assertEqual(read_opens, 2)
            self.assertAlmostEqual(self.ledger.total_cost().amount or 0.0, 1.5)
            self.assertEqual(read_opens, 2)

            # Rotation invalidates the cache and reads both .1 and current once.
            current_size = self.path.stat().st_size
            with patch.object(assistant_telemetry, "USAGE_ROTATE_BYTES", current_size + 10):
                self._append_row("m-3", reported_cost_usd=1.0)
            fourth = self.ledger.total_cost()
            self.assertAlmostEqual(fourth.amount or 0.0, 2.5)
            self.assertEqual(read_opens, 4)
            self.assertAlmostEqual(self.ledger.total_cost().amount or 0.0, 2.5)
            self.assertEqual(read_opens, 4)

            # External replacement is detected via stat signature mismatch.
            replacement = self.path.with_name("replacement.jsonl")
            replacement.write_text(
                json.dumps({"channel": "api", "reported_cost_usd": 4.0}) + "\n",
                encoding="utf-8",
            )
            replacement.replace(self.path)
            fifth = self.ledger.total_cost()
            self.assertAlmostEqual(fifth.amount or 0.0, 5.5)
            self.assertEqual(read_opens, 6)

            # Deleting backup and current returns an empty CostTotal.
            backup.unlink()
            self.path.unlink()
            sixth = self.ledger.total_cost()
            self.assertIsNone(sixth.amount)
            self.assertIsNone(sixth.source)
            self.assertEqual(read_opens, 6)

    def test_total_cost_cache_is_bounded(self) -> None:
        with patch.object(assistant_telemetry, "_TOTAL_COST_CACHE_MAX", 4):
            for idx in range(6):
                ledger = UsageLedger(self.directory / f"ledger_{idx}.jsonl")
                ledger.append(
                    channel="api",
                    provider="example",
                    model="m",
                    workspace_path=self.workspace,
                    reported_cost_usd=float(idx + 1),
                )
                self.assertAlmostEqual(ledger.total_cost().amount or 0.0, float(idx + 1))
            self.assertLessEqual(len(assistant_telemetry._total_cost_cache), 4)

    def test_cost_total_add_rejects_non_finite_and_overflow(self) -> None:
        total = assistant_telemetry.CostTotal()
        total.add(float("nan"), "billed")
        total.add(float("inf"), "billed")
        total.add(float("-inf"), "api_estimate")
        self.assertIsNone(total.amount)
        self.assertIsNone(total.source)

        total.add(1e308, "billed")
        self.assertEqual(total.amount, 1e308)
        self.assertEqual(total.source, "billed")

        # Summing 1e308 + 1e308 overflows float to inf; amount and source must remain finite/unchanged.
        total.add(1e308, "api_estimate")
        self.assertEqual(total.amount, 1e308)
        self.assertEqual(total.source, "billed")
        json.dumps({"total_cost_usd": total.amount}, allow_nan=False)

        # Ledger total_cost() with overflowing rows stays finite and does not poison cache.
        self._append_row("m-big-1", reported_cost_usd=1e308)
        self._append_row("m-big-2", reported_cost_usd=1e308)
        ledger_total = self.ledger.total_cost()
        self.assertEqual(ledger_total.amount, 1e308)
        json.dumps({"total_cost_usd": ledger_total.amount}, allow_nan=False)

    def test_summarize_usage_treats_naive_iso_timestamps_as_utc(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "time": "2026-06-15T12:00:00",
                "channel": "api",
                "provider": "example",
                "model": "m-naive",
                "tokens": {"prompt_tokens": 100, "completion_tokens": 50},
                "reported_cost_usd": 0.25,
            },
            {
                "time": "2026-06-15T12:00:30Z",
                "channel": "api",
                "provider": "example",
                "model": "m-utc",
                "tokens": {"prompt_tokens": 40, "completion_tokens": 10},
                "reported_cost_usd": 0.1,
            },
        ]
        self.path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        utc_ts = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()

        def assert_utc_bucketing() -> None:
            in_window = summarize_usage(self.path, since=utc_ts, until=utc_ts + 60)
            self.assertEqual(in_window["calls"], 2)
            self.assertEqual(in_window["tokens"], 200)
            self.assertEqual(summarize_usage(self.path, since=utc_ts - 60, until=utc_ts)["calls"], 0)
            self.assertEqual(summarize_usage(self.path, since=utc_ts + 60, until=utc_ts + 120)["calls"], 0)

        assert_utc_bucketing()

        if hasattr(time, "tzset"):
            old_tz = os.environ.get("TZ")
            try:
                os.environ["TZ"] = "Etc/GMT-8"
                time.tzset()
                assert_utc_bucketing()
            finally:
                if old_tz is None:
                    os.environ.pop("TZ", None)
                else:
                    os.environ["TZ"] = old_tz
                time.tzset()


if __name__ == "__main__":
    unittest.main()
