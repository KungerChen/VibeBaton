"""Phase 35a M1-T3: four-tier assistant quota cascade and local ledger fallback."""
from __future__ import annotations
import io, json, threading, time, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from tests.test_assistant_chat_integration import AssistantChatCase
from vibebaton import agy_quota, opencode_api as oc, quota_parser, studio_settings, web_assistant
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
if __name__ == "__main__":
    unittest.main()
