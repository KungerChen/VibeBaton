"""Phase 35a M1-T3: four-tier assistant quota cascade and local ledger fallback."""
from __future__ import annotations
import io, json, threading, time, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tests.test_assistant_chat_integration import AssistantChatCase
from vibebaton import agy_quota, opencode_api as oc, pty_quota_probe, quota_parser, studio_settings, web_assistant
from vibebaton.assistant_telemetry import summarize_provider_usage
QUOTA = "/api/assistant/quota?provider="
FIXTURES = Path(__file__).resolve().parent / "fixtures"
def _agy_fixture(name: str) -> bytes: return (FIXTURES / "agy_quota" / name).read_bytes()
def _passive_fixture(name: str) -> str: return (FIXTURES / "quota_parser" / name).read_text(encoding="utf-8")
class _FakeProcess:
    def __init__(self, output: bytes) -> None:
        self.stdout, self.pid, self.returncode = io.BytesIO(output), 4242, 0
    def wait(self, timeout: float | None = None) -> int: return self.returncode
    def kill(self) -> None: self.returncode = -9
class AssistantQuotaTiersTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        quota_parser.clear_passive_quota_snapshots(); self.addCleanup(quota_parser.clear_passive_quota_snapshots)
        self.studio.assistant_agy_quota = agy_quota.AgyQuotaCache()
        self.studio.assistant_pty_quota = pty_quota_probe.PtyQuotaCache()
    def _enable_pty_probe(self, *, auto_probe: bool = False, interval_minutes: int = 15) -> None:
        studio_settings.save_pty_quota_probe_settings(
            self.studio.credentials_path, enabled=True, auto_probe=auto_probe, interval_minutes=interval_minutes,
        )
    def _pty_snapshot(self, provider: str, *, percent: float = 42.0, reset_at: int = 1797070920,
                      fetched_at: int | None = None, source: str = "pty_probe",
                      probe_timeout: bool = False) -> dict[str, object]:
        windows = [] if source != "pty_probe" else [
            {"window": "5h", "remaining_percent": percent, "reset_at": reset_at},
            {"window": "weekly", "remaining_percent": min(100.0, percent + 25.0), "reset_at": reset_at + 345600},
        ]
        return {
            "provider": provider, "source": source,
            "remaining_percent": percent if source == "pty_probe" else None,
            "reset_at": reset_at if source == "pty_probe" else None,
            "cooldown_until": None, "requests": None, "monthly_cost_usd": None, "unlimited": False,
            "fetched_at": (int(time.time()) if fetched_at is None else fetched_at) if source == "pty_probe" else None,
            "sync_failed": source != "pty_probe", "probe_timeout": probe_timeout,
            "groups": [] if not windows else [{"id": "default", "windows": windows}],
        }
    def _append_row(self, provider: str, *, prompt_tokens: int = 0, completion_tokens: int = 0,
                    reported: float | None = None, estimated: float | None = None,
                    when: datetime | None = None, backup: bool = False) -> None:
        path = self.ledger.with_name("assistant_usage.jsonl.1") if backup else self.ledger
        path.parent.mkdir(parents=True, exist_ok=True)
        row: dict[str, object] = {
            "time": (when or datetime.now(timezone.utc)).isoformat(), "channel": "cli", "provider": provider,
            "model": "fixture-model", "tokens": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            "reported_cost_usd": reported,
        }
        if estimated is not None: row["api_estimated_cost_usd"] = estimated
        with path.open("a", encoding="utf-8") as stream: stream.write(json.dumps(row) + "\n")
    def test_agy_sub_cache_remote_boundary_and_failure_fallback(self) -> None:
        spawned: list[list[str]] = []
        def fake_popen(cmd, **kwargs): spawned.append(list(cmd)); return _FakeProcess(_agy_fixture("usage_multi_group.json"))
        with patch.object(agy_quota, "resolve_agy_executable", side_effect=AssertionError("must not resolve")), \
             patch.object(agy_quota.subprocess, "Popen", side_effect=AssertionError("must not spawn")):
            cold = web_assistant.get_quota(self.studio, {"provider": ["agy_sub"]}, local_desktop=False)
        self.assertEqual(cold[0], 200)
        self.assertEqual((cold[1]["provider"], cold[1]["source"], cold[1]["groups"]), ("agy_sub", "none", []))
        self.assertEqual(cold[1]["local_ledger"], {"calls": 0, "tokens": 0, "estimated_cost_usd": 0.0, "period": "7d"})
        with patch.object(agy_quota, "resolve_agy_executable", return_value="/trusted/agy"), \
             patch.object(agy_quota.subprocess, "Popen", new=fake_popen):
            status, body = self.get(QUOTA + "agy_sub"); again_status, again = self.get(QUOTA + "agy_sub")
        self.assertEqual((status, again_status), (200, 200))
        self.assertEqual((body["provider"], body["source"], body["cooldown_until"], body["local_ledger"]), ("agy_sub", "official_cli", None, None))
        self.assertEqual([g["id"] for g in body["groups"]], ["Gemini Models", "Claude and GPT models"])
        self.assertEqual(round(body["remaining_percent"], 4), 79.3924)
        self.assertEqual(body["reset_at"], int(datetime(2026, 12, 21, 18, 34, 19, tzinfo=timezone.utc).timestamp()))
        self.assertIsInstance(body["fetched_at"], int); self.assertFalse(body["sync_failed"])
        self.assertEqual((again, len(spawned), spawned[0][1:]), (body, 1, ["usage", "--output-format", "json"]))
        with patch.object(agy_quota, "resolve_agy_executable", side_effect=AssertionError("must not resolve")), \
             patch.object(agy_quota.subprocess, "Popen", side_effect=AssertionError("must not spawn")):
            remote_status, remote = web_assistant.get_quota(
                self.studio, {"provider": ["agy_sub"], "refresh": ["1"]}, local_desktop=False)
        self.assertEqual((remote_status, remote["source"], remote["groups"]), (200, "official_cli", body["groups"]))
        self.studio.assistant_agy_quota = agy_quota.AgyQuotaCache()
        with patch.object(agy_quota, "resolve_agy_executable", return_value=None): failed_status, failed = self.get(QUOTA + "agy_sub")
        self.assertEqual((failed_status, failed["source"], failed["sync_failed"], failed["groups"], failed["local_ledger"]["calls"]), (200, "none", True, [], 0))
    def test_opencode_cli_and_dsh_opencode_reuse_server_quota_snapshot(self) -> None:
        reset = time.time() + 3600
        snapshot = {"remaining_percent": 55.0, "reset_at": reset, "cooldown_until": None, "provider_label": "OpenCode Go"}
        with patch.object(oc, "resolve_opencode_api_key", return_value="fixture-key"), \
             patch.object(studio_settings, "load_opencode_use_go", return_value=True), \
             patch.object(oc, "fetch_go_quota", return_value=dict(snapshot)) as fetch:
            bodies = {name: self.get(QUOTA + name) for name in (oc.OPENCODE_PROVIDER_ID, "opencode", "opencode_cli", "dsh_opencode")}
            self.assertEqual(fetch.call_count, 1)
        for name, (status, body) in bodies.items():
            self.assertEqual((status, body["provider"], body["source"]), (200, name, "official_api"))
            self.assertEqual((body["remaining_percent"], body["reset_at"], body["cooldown_until"]), (55.0, reset, None))
            self.assertEqual((body["provider_label"], body["local_ledger"]), ("OpenCode Go", None))
            self.assertIsInstance(body["fetched_at"], int)
    def test_claude_and_codex_passive_windows_return_groups_with_stream_event_source(self) -> None:
        quota_parser.record_passive_quota_windows("claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"))
        status, claude = self.get(QUOTA + "claude_sub")
        self.assertEqual((status, claude["provider"], claude["source"], claude["remaining_percent"], claude["reset_at"]), (200, "claude_sub", "stream_event", 60.0, 1797657600))
        self.assertEqual(claude["groups"], [{"id": "default", "windows": [{"window": "5h", "remaining_percent": 72.0, "reset_at": 1797063000}, {"window": "weekly", "remaining_percent": 60.0, "reset_at": 1797657600}]}])
        self.assertIsInstance(claude["fetched_at"], int); self.assertIsNone(claude["cooldown_until"]); self.assertIsNone(claude["local_ledger"])
        quota_parser.record_passive_quota_windows("codex_sub", _passive_fixture("codex_rate_limit_windows.jsonl"))
        status, codex = self.get(QUOTA + "codex_sub")
        self.assertEqual((status, codex["source"], codex["remaining_percent"], codex["reset_at"]), (200, "stream_event", 75.0, 1797653459))
        self.assertEqual(codex["groups"], [{"id": "default", "windows": [{"window": "5h", "remaining_percent": 75.0, "reset_at": 1797653459}, {"window": "weekly", "remaining_percent": 90.0, "reset_at": 1798258259}]}])
    def test_other_cli_cold_start_ledger_fallback_and_window_only_cli(self) -> None:
        status, empty = self.get(QUOTA + "gemini_sub")
        self.assertEqual((status, empty["source"], empty["groups"], empty["cooldown_until"]), (200, "none", [], None))
        self.assertEqual(empty["local_ledger"], {"calls": 0, "tokens": 0, "estimated_cost_usd": 0.0, "period": "7d"})
        now = datetime.now(timezone.utc)
        self._append_row("gemini_sub", prompt_tokens=10, completion_tokens=5, estimated=0.25, when=now)
        self._append_row("gemini_sub", prompt_tokens=3, completion_tokens=2, reported=0.5, estimated=9.0, when=now)
        self._append_row("gemini_sub", prompt_tokens=1, completion_tokens=1, reported=0.05, when=now, backup=True)
        self._append_row("gemini_sub", prompt_tokens=99, completion_tokens=99, reported=5.0, when=now - timedelta(days=8))
        self._append_row("other_cli", prompt_tokens=50, completion_tokens=50, reported=1.0, when=now)
        self._append_row("claude_sub", prompt_tokens=4, completion_tokens=2, reported=0.2)
        status, body = self.get(QUOTA + "gemini_sub")
        self.assertEqual((status, body["source"], body["remaining_percent"], body["groups"]), (200, "local_ledger", None, []))
        self.assertEqual(body["local_ledger"], {"calls": 3, "tokens": 22, "estimated_cost_usd": 0.8, "period": "7d"})
        status, claude = self.get(QUOTA + "claude_sub")
        self.assertEqual((status, claude["source"], claude["local_ledger"]),
                         (200, "local_ledger", {"calls": 1, "tokens": 6, "estimated_cost_usd": 0.2, "period": "7d"}))
    def test_ledger_summary_window_excludes_missing_invalid_future_and_old_rows(self) -> None:
        fixed = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc); cutoff = fixed - timedelta(days=7)
        future = datetime.now(timezone.utc) + timedelta(days=1)
        def row(provider: str, when: datetime | str | None, prompt: int = 99, completion: int = 99, cost: float = 10.0):
            data: dict[str, object] = {"channel": "cli", "provider": provider,
                "tokens": {"prompt_tokens": prompt, "completion_tokens": completion}, "reported_cost_usd": cost}
            if when is not None: data["time"] = when.isoformat() if isinstance(when, datetime) else when
            return data
        rows = [
            row("gemini_sub", None), row("gemini_sub", "invalid"), row("gemini_sub", fixed + timedelta(seconds=1)),
            row("gemini_sub", cutoff - timedelta(seconds=1)), row("gemini_sub", cutoff, 2, 3, 0.25),
            row("gemini_sub", fixed - timedelta(seconds=1), 4, 1, 0.5),
            row("bad_cli", None), row("bad_cli", "invalid"), row("bad_cli", future),
        ]
        paths = (self.ledger.with_name(self.ledger.name + ".1"), self.ledger)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        for path in paths: path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
        self.assertEqual(summarize_provider_usage(self.ledger, "gemini_sub", now=fixed.timestamp()), {"calls": 4, "tokens": 20, "estimated_cost_usd": 1.5, "period": "7d"})
        status, empty = self.get(QUOTA + "bad_cli")
        self.assertEqual((status, empty["source"], empty["local_ledger"]["calls"]), (200, "none", 0))
    def test_cooldown_until_comes_only_from_rate_limit_events_not_window_reset(self) -> None:
        quota_parser.record_passive_quota_windows("claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"))
        status, body = self.get(QUOTA + "claude_sub")
        self.assertEqual((status, body["source"], body["cooldown_until"], body["reset_at"]), (200, "stream_event", None, 1797657600))
        self.studio.store.trigger_provider_cooldown("claude_sub", [45], "fixture-private-limit")
        expected = self.studio.store.get_provider_quota("claude_sub"); assert expected is not None
        status, body = self.get(QUOTA + "claude_sub")
        self.assertEqual((status, body["reset_at"], body["cooldown_until"]), (200, 1797657600, expected["cooldown_until"]))
        self.assertGreater(body["cooldown_until"], time.time()); self.assertNotIn("fixture-private-limit", json.dumps(body))
        self.studio.store.trigger_provider_cooldown("gemini_sub", [45], "fixture-limit")
        status, limited = self.get(QUOTA + "gemini_sub")
        self.assertEqual((status, limited["source"], limited["local_ledger"]["calls"]), (200, "local_ledger", 0))
        self.assertGreater(limited["cooldown_until"], time.time())
    def test_get_quota_releases_server_config_lock_while_agy_subprocess_runs(self) -> None:
        started, release = threading.Event(), threading.Event()
        class _BlockingProcess(_FakeProcess):
            def wait(self, timeout: float | None = None) -> int:
                started.set(); release.wait(5.0); return 0
        result: list[tuple[int, dict[str, object]]] = []
        errors: list[BaseException] = []
        def call_quota() -> None:
            try:
                result.append(web_assistant.get_quota(self.studio, {"provider": ["agy_sub"]}, local_desktop=True))
            except BaseException as exc:
                errors.append(exc)
        with patch.object(agy_quota, "resolve_agy_executable", return_value="/trusted/agy"), \
             patch.object(agy_quota.subprocess, "Popen", side_effect=lambda *a, **kw: _BlockingProcess(_agy_fixture("usage_multi_group.json"))):
            worker = threading.Thread(target=call_quota, daemon=True)
            worker.start()
            try:
                self.assertTrue(started.wait(5.0), "agy subprocess did not start")
                acquired = self.studio.config_lock.acquire(timeout=0.5)
                if acquired:
                    self.studio.config_lock.release()
                self.assertTrue(acquired, "server.config_lock stayed held during agy subprocess execution")
            finally:
                release.set()
                worker.join(timeout=5.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0][0], result[0][1]["source"]), (200, "official_cli"))
    def test_pty_probe_default_off_and_remote_session_never_spawn(self) -> None:
        with patch.object(pty_quota_probe, "resolve_executable", side_effect=AssertionError("must not resolve")) as mock_resolve, \
             patch.object(pty_quota_probe, "_run_pty_command", side_effect=AssertionError("must not spawn")) as mock_run, \
             patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=AssertionError("must not fetch")) as mock_fetch:
            status, local_disabled = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
            self.assertEqual((status, local_disabled["source"], local_disabled["probe_timeout"]),
                             (200, "none", False))
            self.assertEqual(local_disabled["local_ledger"]["calls"], 0)
            mock_resolve.assert_not_called()
            mock_run.assert_not_called()
            mock_fetch.assert_not_called()
        self._enable_pty_probe(auto_probe=True)
        for provider in ("claude_sub", "codex_sub"):
            with self.subTest(provider=provider), \
                 patch.object(pty_quota_probe, "resolve_executable", side_effect=AssertionError("must not resolve")) as mock_resolve, \
                 patch.object(pty_quota_probe, "_run_pty_command", side_effect=AssertionError("must not spawn")) as mock_run, \
                 patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=AssertionError("must not fetch")) as mock_fetch:
                status, remote = web_assistant.get_quota(
                    self.studio, {"provider": [provider], "refresh": ["1"]}, local_desktop=False)
                self.assertEqual((status, remote["source"], remote["probe_timeout"], remote["groups"]),
                                 (200, "none", False, []))
                self.assertEqual(remote["local_ledger"]["calls"], 0)
                mock_resolve.assert_not_called()
                mock_run.assert_not_called()
                mock_fetch.assert_not_called()

    def test_pty_probe_local_cache_refresh_and_newer_stream_event_precedence(self) -> None:
        self._enable_pty_probe(auto_probe=False)
        calls: list[str] = []
        def fake_fetch(provider: str):
            calls.append(provider)
            return self._pty_snapshot(provider, percent=42.0, reset_at=1797070920, fetched_at=int(time.time()))
        with patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
            status, first = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
            self.assertEqual((status, first["source"], first["remaining_percent"], first["reset_at"], first["probe_timeout"]),
                             (200, "pty_probe", 42.0, 1797070920, False))
            self.assertEqual(first["groups"], [{"id": "default", "windows": [
                {"window": "5h", "remaining_percent": 42.0, "reset_at": 1797070920},
                {"window": "weekly", "remaining_percent": 67.0, "reset_at": 1797416520},
            ]}])
            self.assertIsNone(first["local_ledger"])
            status, cached = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((status, cached["source"], cached["remaining_percent"], len(calls)),
                             (200, "pty_probe", 42.0, 1))
            status, remote_cached = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=False)
            self.assertEqual((status, remote_cached["source"], remote_cached["remaining_percent"], len(calls)),
                             (200, "pty_probe", 42.0, 1))
            quota_parser.record_passive_quota_windows(
                "claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"), now=int(time.time()) + 100)
            status, stream_newer = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((status, stream_newer["source"], stream_newer["remaining_percent"], stream_newer["probe_timeout"]),
                             (200, "stream_event", 60.0, False))
            self.assertEqual(stream_newer["groups"], [{"id": "default", "windows": [
                {"window": "5h", "remaining_percent": 72.0, "reset_at": 1797063000},
                {"window": "weekly", "remaining_percent": 60.0, "reset_at": 1797657600},
            ]}])
            quota_parser.clear_passive_quota_snapshots()
            quota_parser.record_passive_quota_windows(
                "claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"), now=1)
            status, refreshed = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
            self.assertEqual((status, refreshed["source"], refreshed["remaining_percent"], len(calls)),
                             (200, "pty_probe", 42.0, 2))

    def test_pty_auto_probe_interval_and_manual_refresh(self) -> None:
        self._enable_pty_probe(auto_probe=True, interval_minutes=2)
        self.studio.assistant_pty_quota = pty_quota_probe.PtyQuotaCache()
        clock = SimpleNamespace(monotonic_now=100.0, wall_now=1_700_000_000.0)
        spawns: list[str] = []
        def fake_fetch(provider: str):
            spawns.append(provider)
            return self._pty_snapshot(provider, fetched_at=int(clock.wall_now))
        with patch.object(pty_quota_probe, "time", SimpleNamespace(
                monotonic=lambda: clock.monotonic_now, time=lambda: clock.wall_now)), \
             patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
            first = web_assistant.get_quota(self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((first[1]["source"], len(spawns)), ("pty_probe", 1))
            second = web_assistant.get_quota(self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((second[1]["source"], len(spawns)), ("pty_probe", 1))
            clock.monotonic_now += 120.0
            third = web_assistant.get_quota(self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((third[1]["source"], len(spawns)), ("pty_probe", 1))
            clock.monotonic_now += 1.0
            fourth = web_assistant.get_quota(self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((fourth[1]["source"], len(spawns)), ("pty_probe", 2))
            studio_settings.save_pty_quota_probe_settings(self.studio.credentials_path, auto_probe=False)
            clock.monotonic_now += 1000.0
            fifth = web_assistant.get_quota(self.studio, {"provider": ["claude_sub"]}, local_desktop=True)
            self.assertEqual((fifth[1]["source"], len(spawns)), ("pty_probe", 2))
            sixth = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
            self.assertEqual((sixth[1]["source"], len(spawns)), ("pty_probe", 3))

    def test_pty_timeout_falls_back_to_stream_event_or_local_ledger(self) -> None:
        self._enable_pty_probe(auto_probe=False)
        quota_parser.record_passive_quota_windows(
            "claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"))
        with patch.object(pty_quota_probe, "_fetch_snapshot",
                          return_value=self._pty_snapshot("claude_sub", source="none", probe_timeout=True)):
            status, stream = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
        self.assertEqual((status, stream["source"], stream["probe_timeout"], stream["remaining_percent"]),
                         (200, "stream_event", True, 60.0))
        self.assertEqual(stream["groups"], [{"id": "default", "windows": [
            {"window": "5h", "remaining_percent": 72.0, "reset_at": 1797063000},
            {"window": "weekly", "remaining_percent": 60.0, "reset_at": 1797657600},
        ]}])
        self.assertIsNone(stream["local_ledger"])
        quota_parser.clear_passive_quota_snapshots()
        self.studio.assistant_pty_quota = pty_quota_probe.PtyQuotaCache()
        self._append_row("claude_sub", prompt_tokens=10, completion_tokens=5, reported=0.5)
        with patch.object(pty_quota_probe, "_fetch_snapshot",
                          return_value=self._pty_snapshot("claude_sub", source="none", probe_timeout=True)):
            status, ledger = web_assistant.get_quota(
                self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True)
        self.assertEqual((status, ledger["source"], ledger["probe_timeout"], ledger["groups"]),
                         (200, "local_ledger", True, []))
        self.assertEqual(ledger["local_ledger"],
                         {"calls": 1, "tokens": 15, "estimated_cost_usd": 0.5, "period": "7d"})

    def test_pty_get_quota_singleflights_and_releases_server_config_lock(self) -> None:
        self._enable_pty_probe(auto_probe=False)
        started, release = threading.Event(), threading.Event()
        spawns: list[str] = []
        def fake_fetch(provider: str):
            spawns.append(provider)
            started.set()
            release.wait(5.0)
            return self._pty_snapshot(provider, fetched_at=int(time.time()))
        results: list[tuple[int, dict[str, object]]] = []
        errors: list[BaseException] = []
        barrier = threading.Barrier(2)
        def worker() -> None:
            try:
                barrier.wait(timeout=5)
                results.append(web_assistant.get_quota(
                    self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True))
            except BaseException as exc:
                errors.append(exc)
        with patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
            threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
            for thread in threads:
                thread.start()
            try:
                self.assertTrue(started.wait(5.0), "PTY probe did not start")
                time.sleep(0.05)
                acquired = self.studio.config_lock.acquire(timeout=0.5)
                if acquired:
                    self.studio.config_lock.release()
                self.assertTrue(acquired, "server.config_lock stayed held during PTY probe")
            finally:
                release.set()
                for thread in threads:
                    thread.join(timeout=5.0)
                    self.assertFalse(thread.is_alive(), "get_quota waiter did not finish")
        self.assertEqual((errors, spawns), ([], ["claude_sub"]))
        self.assertEqual(len(results), 2)
        for status, body in results:
            self.assertEqual((status, body["source"], body["remaining_percent"], body["probe_timeout"]),
                             (200, "pty_probe", 42.0, False))

    def test_newer_stream_event_arriving_during_pty_probe_wins_on_success_and_timeout(self) -> None:
        studio_settings.save_pty_quota_probe_settings(
            self.studio.credentials_path, enabled=True, auto_probe=False, interval_minutes=15,
        )
        for timed_out in (False, True):
            with self.subTest(timed_out=timed_out):
                quota_parser.clear_passive_quota_snapshots()
                cache = pty_quota_probe.PtyQuotaCache()
                self.studio.assistant_pty_quota = cache
                started, release = threading.Event(), threading.Event()

                def fake_fetch(provider: str):
                    started.set()
                    release.wait(5.0)
                    if timed_out:
                        return {
                            "provider": provider, "source": "none", "remaining_percent": None,
                            "reset_at": None, "cooldown_until": None, "requests": None,
                            "monthly_cost_usd": None, "unlimited": False, "fetched_at": None,
                            "sync_failed": True, "probe_timeout": True, "groups": [],
                        }
                    return {
                        "provider": provider, "source": "pty_probe", "remaining_percent": 40.0,
                        "reset_at": 1798356133, "cooldown_until": None, "requests": None,
                        "monthly_cost_usd": None, "unlimited": False, "fetched_at": 1797861000,
                        "sync_failed": False, "probe_timeout": False,
                        "groups": [{"id": "default", "windows": [
                            {"window": "5h", "remaining_percent": 40.0, "reset_at": 1798356133},
                        ]}],
                    }

                holder: list[tuple[int, dict[str, object]]] = []

                def worker() -> None:
                    holder.append(web_assistant.get_quota(
                        self.studio, {"provider": ["claude_sub"], "refresh": ["1"]}, local_desktop=True,
                    ))

                with patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
                    thread = threading.Thread(target=worker)
                    thread.start()
                    try:
                        self.assertTrue(started.wait(5.0))
                        quota_parser.record_passive_quota_windows(
                            "claude_sub",
                            _passive_fixture("claude_rate_limit_windows.jsonl"),
                            now=1797862000,
                        )
                    finally:
                        release.set()
                        thread.join(timeout=5.0)
                self.assertEqual(len(holder), 1)
                status, body = holder[0]
                self.assertEqual((status, body["source"], body["fetched_at"]), (200, "stream_event", 1797862000))
                self.assertEqual(bool(body.get("probe_timeout")), timed_out)


if __name__ == "__main__":
    unittest.main()
