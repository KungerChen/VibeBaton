"""Concurrency and Windows rotation retry tests for UsageLedger and usage summaries."""

from __future__ import annotations

import json
import tempfile
import threading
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


if __name__ == "__main__":
    unittest.main()
