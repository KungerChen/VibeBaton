"""Phase 35a M1-T3: four-tier assistant quota cascade and local ledger fallback."""

from __future__ import annotations

import io
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests.test_assistant_chat_integration import AssistantChatCase
from vibebaton import agy_quota, opencode_api as oc, quota_parser, studio_settings, web_assistant

QUOTA = "/api/assistant/quota?provider="
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _agy_fixture(name: str) -> bytes:
    return (FIXTURES / "agy_quota" / name).read_bytes()


def _passive_fixture(name: str) -> str:
    return (FIXTURES / "quota_parser" / name).read_text(encoding="utf-8")


class _FakeProcess:
    def __init__(self, output: bytes) -> None:
        self.stdout = io.BytesIO(output)
        self.pid = 4242
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


class AssistantQuotaTiersTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        quota_parser.clear_passive_quota_snapshots()
        self.addCleanup(quota_parser.clear_passive_quota_snapshots)
        self.studio.assistant_agy_quota = agy_quota.AgyQuotaCache()

    def _append_row(
        self, provider: str, *, prompt_tokens: int, completion_tokens: int,
        reported: float | None = None, estimated: float | None = None,
        when: datetime | None = None, backup: bool = False,
    ) -> None:
        path = self.ledger.with_name("assistant_usage.jsonl.1") if backup else self.ledger
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = when or datetime.now(timezone.utc)
        row: dict[str, object] = {
            "time": stamp.isoformat(),
            "channel": "cli",
            "provider": provider,
            "model": "fixture-model",
            "tokens": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            "reported_cost_usd": reported,
        }
        if estimated is not None:
            row["api_estimated_cost_usd"] = estimated
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    def test_agy_sub_reads_official_cli_cache_and_restart_keeps_snapshot(self) -> None:
        spawned: list[list[str]] = []

        def fake_popen(cmd, **kwargs):
            spawned.append(list(cmd))
            return _FakeProcess(_agy_fixture("usage_multi_group.json"))

        with patch.object(agy_quota, "resolve_agy_executable", return_value="/trusted/agy"), \
             patch.object(agy_quota.subprocess, "Popen", new=fake_popen):
            status, body = self.get(QUOTA + "agy_sub")
            again_status, again = self.get(QUOTA + "agy_sub")
        self.assertEqual((status, again_status), (200, 200))
        self.assertEqual((body["provider"], body["source"]), ("agy_sub", "official_cli"))
        self.assertEqual([g["id"] for g in body["groups"]], ["Gemini Models", "Claude and GPT models"])
        self.assertEqual(round(body["remaining_percent"], 4), 79.3924)
        self.assertEqual(body["reset_at"], int(datetime(2026, 12, 21, 18, 34, 19, tzinfo=timezone.utc).timestamp()))
        self.assertIsNone(body["cooldown_until"])
        self.assertIsNone(body["local_ledger"])
        self.assertIsInstance(body["fetched_at"], int)
        self.assertFalse(body["sync_failed"])
        self.assertEqual(again, body)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][1:], ["usage", "--output-format", "json"])

    def test_remote_agy_sub_request_only_reads_cache_without_spawning(self) -> None:
        with patch.object(agy_quota, "resolve_agy_executable", side_effect=AssertionError("must not resolve")), \
             patch.object(agy_quota.subprocess, "Popen", side_effect=AssertionError("must not spawn")):
            status, body = web_assistant.get_quota(
                self.studio, {"provider": ["agy_sub"]}, local_desktop=False,
            )
        self.assertEqual(status, 200)
        self.assertEqual((body["provider"], body["source"]), ("agy_sub", "none"))
        self.assertEqual(body["local_ledger"], {
            "calls": 0, "tokens": 0, "estimated_cost_usd": 0.0, "period": "7d",
        })
        self.assertEqual(body["groups"], [])

        with patch.object(agy_quota, "resolve_agy_executable", return_value="/trusted/agy"), \
             patch.object(agy_quota.subprocess, "Popen", return_value=_FakeProcess(
                 _agy_fixture("usage_multi_group.json"),
             )) as popen:
            local_status, local = web_assistant.get_quota(
                self.studio, {"provider": ["agy_sub"]}, local_desktop=True,
            )
        self.assertEqual((local_status, local["source"]), (200, "official_cli"))
        self.assertEqual(popen.call_count, 1)

        with patch.object(agy_quota, "resolve_agy_executable", side_effect=AssertionError("must not resolve")), \
             patch.object(agy_quota.subprocess, "Popen", side_effect=AssertionError("must not spawn")):
            remote_status, remote = web_assistant.get_quota(
                self.studio, {"provider": ["agy_sub"], "refresh": ["1"]}, local_desktop=False,
            )
        self.assertEqual(remote_status, 200)
        self.assertEqual(remote["source"], "official_cli")
        self.assertEqual(remote["groups"], local["groups"])

    def test_agy_failure_falls_back_to_local_ledger_and_marks_sync_failed(self) -> None:
        with patch.object(agy_quota, "resolve_agy_executable", return_value=None):
            status, body = self.get(QUOTA + "agy_sub")
        self.assertEqual(status, 200)
        self.assertEqual((body["source"], body["sync_failed"], body["groups"]), ("none", True, []))
        self.assertEqual(body["local_ledger"]["calls"], 0)

    def test_opencode_cli_and_dsh_opencode_reuse_server_quota_snapshot(self) -> None:
        reset = time.time() + 3600
        snapshot = {"remaining_percent": 55.0, "reset_at": reset, "cooldown_until": None,
                    "provider_label": "OpenCode Go"}
        with patch.object(oc, "resolve_opencode_api_key", return_value="fixture-key"), \
             patch.object(studio_settings, "load_opencode_use_go", return_value=True), \
             patch.object(oc, "fetch_go_quota", return_value=dict(snapshot)) as fetch:
            bodies = {name: self.get(QUOTA + name) for name in (
                oc.OPENCODE_PROVIDER_ID, "opencode", "opencode_cli", "dsh_opencode",
            )}
            self.assertEqual(fetch.call_count, 1)
        for name, (status, body) in bodies.items():
            self.assertEqual(status, 200)
            self.assertEqual((body["provider"], body["source"]), (name, "official_api"))
            self.assertEqual(
                (body["remaining_percent"], body["reset_at"], body["cooldown_until"]),
                (55.0, reset, None),
            )
            self.assertEqual(body["provider_label"], "OpenCode Go")
            self.assertIsInstance(body["fetched_at"], int)
            self.assertIsNone(body["local_ledger"])

    def test_claude_and_codex_passive_windows_return_groups_with_stream_event_source(self) -> None:
        quota_parser.record_passive_quota_windows("claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"))
        status, claude = self.get(QUOTA + "claude_sub")
        self.assertEqual(status, 200)
        self.assertEqual((claude["provider"], claude["source"]), ("claude_sub", "stream_event"))
        self.assertEqual(claude["groups"], [{"id": "default", "windows": [
            {"window": "5h", "remaining_percent": 72.0, "reset_at": 1797063000},
            {"window": "weekly", "remaining_percent": 60.0, "reset_at": 1797657600},
        ]}])
        self.assertEqual((claude["remaining_percent"], claude["reset_at"]), (60.0, 1797657600))
        self.assertIsInstance(claude["fetched_at"], int)
        self.assertIsNone(claude["cooldown_until"])
        self.assertIsNone(claude["local_ledger"])

        quota_parser.record_passive_quota_windows("codex_sub", _passive_fixture("codex_rate_limit_windows.jsonl"))
        status, codex = self.get(QUOTA + "codex_sub")
        self.assertEqual((status, codex["source"]), (200, "stream_event"))
        self.assertEqual(codex["groups"], [{"id": "default", "windows": [
            {"window": "5h", "remaining_percent": 75.0, "reset_at": 1797653459},
            {"window": "weekly", "remaining_percent": 90.0, "reset_at": 1798258259},
        ]}])
        self.assertEqual((codex["remaining_percent"], codex["reset_at"]), (75.0, 1797653459))

    def test_other_cli_cold_start_and_ledger_fallback_report_seven_day_totals(self) -> None:
        status, empty = self.get(QUOTA + "gemini_sub")
        self.assertEqual(status, 200)
        self.assertEqual((empty["source"], empty["groups"], empty["cooldown_until"]), ("none", [], None))
        self.assertEqual(empty["local_ledger"], {
            "calls": 0, "tokens": 0, "estimated_cost_usd": 0.0, "period": "7d",
        })

        now = datetime.now(timezone.utc)
        self._append_row("gemini_sub", prompt_tokens=10, completion_tokens=5, estimated=0.25, when=now)
        self._append_row("gemini_sub", prompt_tokens=3, completion_tokens=2, reported=0.5, estimated=9.0, when=now)
        self._append_row("gemini_sub", prompt_tokens=1, completion_tokens=1, reported=0.05, when=now, backup=True)
        self._append_row("gemini_sub", prompt_tokens=99, completion_tokens=99, reported=5.0,
                         when=now - timedelta(days=8))
        self._append_row("other_cli", prompt_tokens=50, completion_tokens=50, reported=1.0, when=now)

        status, body = self.get(QUOTA + "gemini_sub")
        self.assertEqual(status, 200)
        self.assertEqual(body["source"], "local_ledger")
        self.assertEqual(body["local_ledger"], {
            "calls": 3, "tokens": 22, "estimated_cost_usd": 0.8, "period": "7d",
        })
        self.assertIsNone(body["remaining_percent"])
        self.assertEqual(body["groups"], [])

    def test_window_only_cli_without_passive_windows_uses_ledger(self) -> None:
        self._append_row("claude_sub", prompt_tokens=4, completion_tokens=2, reported=0.2)
        status, body = self.get(QUOTA + "claude_sub")
        self.assertEqual(status, 200)
        self.assertEqual(body["source"], "local_ledger")
        self.assertEqual(body["local_ledger"], {
            "calls": 1, "tokens": 6, "estimated_cost_usd": 0.2, "period": "7d",
        })

    def test_cooldown_until_comes_only_from_rate_limit_events_not_window_reset(self) -> None:
        quota_parser.record_passive_quota_windows("claude_sub", _passive_fixture("claude_rate_limit_windows.jsonl"))
        status, body = self.get(QUOTA + "claude_sub")
        self.assertEqual((status, body["source"]), (200, "stream_event"))
        self.assertIsNone(body["cooldown_until"])
        self.assertEqual(body["reset_at"], 1797657600)

        self.studio.store.trigger_provider_cooldown("claude_sub", [45], "fixture-private-limit")
        expected = self.studio.store.get_provider_quota("claude_sub")
        assert expected is not None
        status, body = self.get(QUOTA + "claude_sub")
        self.assertEqual(status, 200)
        self.assertGreater(body["cooldown_until"], time.time())
        self.assertEqual(body["cooldown_until"], expected["cooldown_until"])
        self.assertEqual(body["reset_at"], 1797657600)
        self.assertNotIn("fixture-private-limit", json.dumps(body))

        self.studio.store.trigger_provider_cooldown("gemini_sub", [45], "fixture-limit")
        status, limited = self.get(QUOTA + "gemini_sub")
        self.assertEqual(status, 200)
        self.assertEqual(limited["source"], "local_ledger")
        self.assertEqual(limited["local_ledger"]["calls"], 0)
        self.assertGreater(limited["cooldown_until"], time.time())


if __name__ == "__main__":
    unittest.main()
