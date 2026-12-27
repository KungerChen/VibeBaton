"""CLI scan reuse and the host-level Studio setting that bounds it."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli_registry, studio_settings

from tests.test_cli_registry import HTTP_KEY_ENVS, HostScanTestCase, fake_cli_env

WAIT_SEC = 10.0  # Only bounds a broken run; every step below is ordered by events.


class CliScanCacheTests(HostScanTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_mock = self.enterContext(
            fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}))["run"]

    def probes(self, max_age_sec: float) -> int:
        """Scan once and return how many tool commands that ran."""
        before = self.run_mock.call_count
        self.scan(max_age_sec)
        return self.run_mock.call_count - before

    def test_recent_scan_is_reused_and_zero_always_rescans(self) -> None:
        first = self.scan(600)
        self.assertGreater(self.run_mock.call_count, 0)
        self.assertEqual(self.probes(600), 0, "a fresh cached scan must not probe again")
        self.assertEqual(self.scan(600), first)
        self.assertGreater(self.probes(0), 0, "max_age 0 must rescan")

    def test_cached_result_expires_and_is_not_shared_by_reference(self) -> None:
        self.scan(600)["drivers"].clear()
        self.assertTrue(self.scan(600)["drivers"], "callers must not be able to mutate the cache")
        with patch.object(cli_registry.time, "monotonic", return_value=cli_registry.time.monotonic() + 601):
            self.assertGreater(self.probes(600), 0, "an expired scan must probe again")

    def test_a_newly_present_key_bypasses_the_cache(self) -> None:
        self.scan(600)
        os.environ[HTTP_KEY_ENVS[0]] = "set"
        self.assertGreater(self.probes(600), 0)

    def test_install_and_login_forget_the_last_scan(self) -> None:
        self.scan(600)
        for action in (lambda: cli_registry.run_cli_install("claude", confirmed=False),
                       lambda: cli_registry.launch_cli_login("no-such-cli")):
            with self.subTest(action=action):
                with self.assertRaises((PermissionError, KeyError)):
                    action()
                self.assertEqual(self.probes(600), 0, "a refused action must keep the cache")
        for action in (lambda: cli_registry.run_cli_install("claude", confirmed=True),
                       lambda: cli_registry.launch_cli_login("claude")):
            with self.subTest(action=action):
                action()
                self.assertGreater(self.probes(600), 0, "an install or sign-in must force the next scan to probe")


class HeldProbe:
    """One call running in a worker whose probe has started and stays blocked until ``finish``."""

    def __init__(self, outcome: str | BaseException) -> None:
        self.outcome = outcome  # The version every probed driver reports, or the error to raise.
        self.started, self.release = threading.Event(), threading.Event()

    def finish(self) -> dict:
        self.release.set()
        return self.call.result(WAIT_SEC)


class ConcurrentScanTests(HostScanTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.waiting = threading.Semaphore(0)

        def result(future: Future) -> dict:
            self.waiting.release()
            return Future.result(future, WAIT_SEC)

        self.installed = {"node", "claude", "codex"}
        self.enterContext(fake_cli_env(installed=self.installed))
        self.enterContext(patch.object(cli_registry, "Future", type("SharedFuture", (Future,), {"result": result})))
        self.enterContext(patch.object(cli_registry, "_probe_drivers", side_effect=self.probe))
        self.pool = self.enterContext(ThreadPoolExecutor(16))

    def probe(self, drivers: list, *_: object) -> dict:
        held = self.held
        self.assertFalse(held.started.is_set(), "unexpected extra probe")
        held.started.set()
        self.assertTrue(held.release.wait(WAIT_SEC))
        if isinstance(held.outcome, BaseException):
            raise held.outcome
        return {"drivers": [{"id": driver["id"], "version": held.outcome,
                             "binary_path": cli_registry.resolve_cli_binary(driver["binary"])} for driver in drivers]}

    def toggle_claude(self) -> None:
        self.installed ^= {"claude"}  # In place: the faked host reads this very set.

    def rescan(self, driver_id: str) -> dict:
        return cli_registry.rescan_drivers([driver_id], self.repo, self.cfg, self.credentials_path)

    def hold(self, outcome: str | BaseException, call, *args: object) -> HeldProbe:
        self.held = held = HeldProbe(outcome)
        held.call = self.pool.submit(call, *args)
        self.assertTrue(held.started.wait(WAIT_SEC), "the call must start its own probe")
        return held

    def join(self) -> Future:
        call = self.pool.submit(self.scan, 600)
        self.assertTrue(self.waiting.acquire(timeout=WAIT_SEC), "the call must wait for the running probe")
        return call

    def assert_versions(self, result: dict, claude: str, codex: str) -> None:
        self.assertEqual([self.entry(result, name)["version"] for name in ("claude", "codex")], [claude, codex])

    def test_same_key_shares_one_probe_and_other_keys_are_not_blocked(self) -> None:
        other = self.repo / "other.json"
        first = self.hold("A", self.scan, 600)
        calls = [first.call, *(self.join() for _ in range(3))]
        self.assert_versions(self.hold("B", self.scan, 600, other).finish(), "B", "B")
        calls.append(self.join())
        first.release.set()
        for result in [call.result(WAIT_SEC) for call in calls]:
            self.assert_versions(result, "A", "A")
            for entry in result["drivers"]:
                entry["version"] = "changed by one caller"
        self.assert_versions(self.scan(600, other), "B", "B")  # The older scan must not evict it.

    def test_failure_reaches_every_waiter_and_the_next_call_probes_again(self) -> None:
        for error in (TimeoutError("slow"), SystemExit(3)):
            with self.subTest(error=error):
                cli_registry.invalidate_scan_cache()
                first = self.hold(error, self.scan, 600)
                calls = [first.call, self.join(), self.join()]
                first.release.set()
                for call in calls:
                    self.assertIs(call.exception(WAIT_SEC), error)
                self.assertEqual(cli_registry._SCAN_FLIGHTS, {})
                self.assert_versions(self.hold("B", self.scan, 600).finish(), "B", "B")

    def test_superseded_scan_is_neither_cached_nor_shared_nor_removes_its_successor(self) -> None:
        for name, supersede in {
            "invalidate": cli_registry.invalidate_scan_cache,
            "force": lambda: self.hold("forced", self.scan, 0),
            "rescan": lambda: self.hold("partial", self.rescan, "claude"),
            "path change": self.toggle_claude,
        }.items():
            for old_age in (600, 0):
                with self.subTest(name=name, old_age=old_age):
                    cli_registry.invalidate_scan_cache()
                    old = self.hold("old", self.scan, old_age)
                    superseding = supersede()
                    new = self.hold("new", self.scan, 600)
                    self.assert_versions(old.finish(), "old", "old")
                    self.assertEqual(cli_registry._SCAN_CACHE, {})
                    waiter = self.join()
                    for result in (new.finish(), waiter.result(WAIT_SEC)):
                        self.assert_versions(result, "new", "new")
                    if superseding is not None:
                        superseding.finish()
                    self.assert_versions(self.scan(600), "new", "new")  # A late finish must not win.

    def test_scan_whose_path_changed_after_keying_is_delivered_but_not_cached(self) -> None:
        other = self.repo / "other.json"
        for change, old_age in (("remove", 600), ("install", 600), ("remove", 0), ("install", 0)):
            with self.subTest(change=change, old_age=old_age):
                cli_registry.invalidate_scan_cache()
                self.hold("other", self.scan, 600, other).finish()
                old = self.hold("old", self.scan, old_age)
                waiters = [self.join()] if old_age else []
                self.toggle_claude()
                for result in (old.finish(), *(waiter.result(WAIT_SEC) for waiter in waiters)):
                    self.assert_versions(result, "old", "old")
                self.toggle_claude()  # Back to the path the old scan was keyed by.
                self.assertEqual(cli_registry._SCAN_FLIGHTS, {})
                self.assert_versions(self.scan(600, other), "other", "other")
                self.assert_versions(self.hold("new", self.scan, 600).finish(), "new", "new")
                self.assert_versions(self.scan(600), "new", "new")
            self.toggle_claude()  # The next case starts from the opposite state.

    def test_overlapping_rescans_keep_the_newest_entry_of_each_driver_and_the_scan_time(self) -> None:
        self.hold("full", self.scan, 600).finish()
        cached_at = next(iter(cli_registry._SCAN_CACHE.values()))[0]
        older, codex = self.hold("older", self.rescan, "claude"), self.hold("codex", self.rescan, "codex")
        self.hold("newer", self.rescan, "claude").finish()
        self.assertEqual(older.finish()["drivers"][0]["version"], "older")
        codex.finish()
        self.assert_versions(self.scan(600), "newer", "codex")
        self.assertEqual(next(iter(cli_registry._SCAN_CACHE.values()))[0], cached_at)


class StudioSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"

    def test_default_is_ten_minutes(self) -> None:
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 10, "show_console_on_launch": False},
        )
        self.assertEqual(studio_settings.cli_scan_max_age_sec(self.credentials_path), 600.0)
        self.assertEqual(studio_settings.cli_scan_max_age_sec(None), 0.0)

    def test_save_validates_and_round_trips(self) -> None:
        self.assertEqual(
            studio_settings.save(self.credentials_path, 0),
            {"cli_scan_cache_minutes": 0, "show_console_on_launch": False},
        )
        self.assertEqual(studio_settings.cli_scan_max_age_sec(self.credentials_path), 0.0)
        for bad in (-1, 1441, 2.5, True, "10", None):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                studio_settings.save(self.credentials_path, bad)
        self.assertEqual(studio_settings.load(self.credentials_path)["cli_scan_cache_minutes"], 0)
        self.assertEqual(list(self.credentials_path.parent.glob("*.tmp")), [])

    def test_malformed_file_falls_back_to_default(self) -> None:
        for text in (json.dumps({"cli_scan_cache_minutes": "x"}), "not json"):
            with self.subTest(text=text):
                studio_settings.settings_path(self.credentials_path).write_text(text, encoding="utf-8")
                self.assertEqual(studio_settings.load(self.credentials_path)["cli_scan_cache_minutes"], 10)


if __name__ == "__main__":
    unittest.main()
