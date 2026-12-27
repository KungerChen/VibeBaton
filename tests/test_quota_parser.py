"""Multi-vendor quota reset, billing exhaustion, DSH haystack, and DB migration tests."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from vibebaton.cli_runner import (
    CLIResult,
    _rate_limit_haystack,
    run_provider_cli,
)
from vibebaton.config import ProviderConfig
from vibebaton.db import StateStore
from vibebaton.http_provider import run_http_provider
from vibebaton.quota_parser import (
    _walk_dicts,
    clear_passive_quota_snapshots,
    get_passive_quota_snapshot,
    parse_claude_quota_windows,
    parse_codex_quota_windows,
    parse_go_duration_seconds,
    parse_iso_or_epoch_timestamp,
    parse_passive_quota_windows,
    parse_quota_signal,
    record_passive_quota_windows,
    service_diagnostics,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "quota_parser"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class QuotaParserTests(unittest.TestCase):
    def test_go_duration_and_timestamp_helpers(self) -> None:
        self.assertEqual(parse_go_duration_seconds("6m0s"), 360.0)
        self.assertAlmostEqual(parse_go_duration_seconds("1h2m3.5s") or 0.0, 3723.5)
        self.assertAlmostEqual(parse_go_duration_seconds("250ms") or 0.0, 0.25)
        self.assertIsNone(parse_go_duration_seconds("-5s"))
        self.assertIsNone(parse_go_duration_seconds("6 minutes"))

        self.assertEqual(parse_iso_or_epoch_timestamp(1797063000), 1797063000.0)
        self.assertEqual(parse_iso_or_epoch_timestamp(1797063000000), 1797063000.0)
        self.assertIsNotNone(parse_iso_or_epoch_timestamp("2026-12-12T18:00:00Z"))
        self.assertIsNone(parse_iso_or_epoch_timestamp("2026-12-12T18:00:00"))
        self.assertIsNone(parse_iso_or_epoch_timestamp("4:12 PM"))
        self.assertIsNone(parse_iso_or_epoch_timestamp("0001-01-01T00:00:00Z"))
        self.assertIsNone(parse_iso_or_epoch_timestamp("1970-01-01T00:00:00Z"))
        self.assertIsNone(parse_iso_or_epoch_timestamp("2001-09-09T01:46:39Z"))

    def test_zero_past_timestamps_and_codex_secondary_exhausted_window(self) -> None:
        now = 1797650000.0

        # Go zero-value ISO timestamp must not yield reliable_reset=True or reset_at=0.0.
        go_zero_event = json.dumps({
            "type": "error",
            "error": {
                "code": "usage_limit_exceeded",
                "retry_after_timestamp": "0001-01-01T00:00:00Z",
                "message": "Usage limit reached",
            },
        })
        go_zero_info = parse_quota_signal("codex_sub", stdout=go_zero_event, now=now)
        self.assertIsNone(go_zero_info.reset_at)
        self.assertFalse(go_zero_info.reliable_reset)

        # Past retry_after_timestamp (both JSON and text fallback) must be rejected.
        past_retry_event = json.dumps({
            "type": "error",
            "error": {
                "code": "usage_limit_exceeded",
                "retry_after_timestamp": "2026-12-18T00:00:00Z",
                "message": "Usage limit reached",
            },
        })
        past_retry_info = parse_quota_signal("codex_sub", stdout=past_retry_event, now=now)
        self.assertIsNone(past_retry_info.reset_at)
        self.assertFalse(past_retry_info.reliable_reset)

        past_retry_text = parse_quota_signal(
            "codex_sub", stderr='codex error: "retry_after_timestamp": "2026-12-18T00:00:00Z"', now=now,
        )
        self.assertIsNone(past_retry_text.reset_at)
        self.assertFalse(past_retry_text.reliable_reset)

        # Past Codex primary resets_at must be rejected.
        past_codex_limit = json.dumps({
            "type": "event_msg",
            "payload": {"rate_limits": {"primary": {"used_percent": 100, "resets_at": int(now) - 60}}},
        })
        past_codex_info = parse_quota_signal("codex_sub", stdout=past_codex_limit, now=now)
        self.assertIsNone(past_codex_info.reset_at)
        self.assertFalse(past_codex_info.reliable_reset)

        # Codex weekly (secondary) exhausted must not be masked by non-exhausted primary (5h).
        primary_reset = int(now) + 1800
        secondary_reset = int(now) + 4 * 86400
        weekly_exhausted = json.dumps({
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "rate_limits": {
                    "primary": {"used_percent": 10, "window_minutes": 300, "resets_at": primary_reset},
                    "secondary": {"used_percent": 100, "window_minutes": 10080, "resets_at": secondary_reset},
                },
            },
        })
        weekly_info = parse_quota_signal("codex_sub", stdout=weekly_exhausted, now=now)
        self.assertEqual(weekly_info.reset_at, float(secondary_reset))
        self.assertTrue(weekly_info.reliable_reset)

        # Both exhausted -> pick the latest future resets_at.
        both_exhausted = json.dumps({
            "type": "event_msg",
            "payload": {
                "rate_limits": {
                    "primary": {"used_percent": 100, "window_minutes": 300, "resets_at": primary_reset},
                    "secondary": {"used_percent": 100, "window_minutes": 10080, "resets_at": secondary_reset},
                },
            },
        })
        both_info = parse_quota_signal("codex_sub", stdout=both_exhausted, now=now)
        self.assertEqual(both_info.reset_at, float(secondary_reset))
        self.assertTrue(both_info.reliable_reset)

        # Secondary exhausted with past resets_at must not fall back to non-exhausted primary.
        exhausted_past_secondary = json.dumps({
            "type": "event_msg",
            "payload": {
                "rate_limits": {
                    "primary": {"used_percent": 10, "window_minutes": 300, "resets_at": primary_reset},
                    "secondary": {"used_percent": 100, "window_minutes": 10080, "resets_at": int(now) - 60},
                },
            },
        })
        exhausted_past_info = parse_quota_signal("codex_sub", stdout=exhausted_past_secondary, now=now)
        self.assertIsNone(exhausted_past_info.reset_at)
        self.assertFalse(exhausted_past_info.reliable_reset)

        # Legacy Codex primary without used_percent keeps backward compatibility for future resets_at.
        legacy_primary = json.dumps({
            "type": "event_msg",
            "payload": {"rate_limits": {"primary": {"resets_at": primary_reset, "window_minutes": 300}}},
        })
        legacy_info = parse_quota_signal("codex_sub", stdout=legacy_primary, now=now)
        self.assertEqual(legacy_info.reset_at, float(primary_reset))
        self.assertTrue(legacy_info.reliable_reset)

        # Claude rate_limit_event with past resetsAt must be rejected; future resetsAt accepted.
        claude_past = json.dumps({
            "type": "rate_limit_event",
            "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": int(now) - 120},
        })
        claude_past_info = parse_quota_signal("claude_sub", stdout=claude_past, now=now)
        self.assertIsNone(claude_past_info.reset_at)
        self.assertFalse(claude_past_info.reliable_reset)

        claude_future = json.dumps({
            "type": "rate_limit_event",
            "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": primary_reset},
        })
        claude_future_info = parse_quota_signal("claude_sub", stdout=claude_future, now=now)
        self.assertEqual(claude_future_info.reset_at, float(primary_reset))
        self.assertTrue(claude_future_info.reliable_reset)

    def test_claude_rate_limit_event_resets_at_and_wall_clock_rejection(self) -> None:
        now = 1797059400.0
        stream = "\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({
                "type": "rate_limit_event",
                "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1797063000},
            }),
            json.dumps({"type": "result", "is_error": True, "result": "You've hit your limit · resets 5pm"}),
        ])
        info = parse_quota_signal("claude_sub", stdout=stream, now=now)
        self.assertEqual(info.quota_kind, "window_cooldown")
        self.assertEqual(info.reset_at, 1797063000.0)
        self.assertTrue(info.reliable_reset)
        self.assertIn("five_hour", info.summary)

        wall_only = parse_quota_signal("claude_sub", stderr="You've hit your session limit · resets 5pm", now=now)
        self.assertEqual(wall_only.quota_kind, "window_cooldown")
        self.assertIsNone(wall_only.reset_at)
        self.assertFalse(wall_only.reliable_reset)
        self.assertIn("resets 5pm", wall_only.summary)

        billing = parse_quota_signal("claude_sub", stderr="API Error: Your credit balance is too low to access Anthropic", now=now)
        self.assertEqual(billing.quota_kind, "billing_exhausted")
        self.assertIsNone(billing.reset_at)
        self.assertFalse(billing.reliable_reset)

    def test_codex_timestamps_relative_wall_clock_and_spend_control(self) -> None:
        now = 1797650000.0
        iso_event = json.dumps({
            "type": "error",
            "error": {"code": "usage_limit_exceeded", "retry_after_timestamp": "2026-12-19T12:00:00Z", "message": "Usage limit reached"},
        })
        iso_info = parse_quota_signal("codex_sub", stdout=iso_event, now=now)
        self.assertEqual(iso_info.quota_kind, "window_cooldown")
        self.assertIsNotNone(iso_info.reset_at)
        self.assertTrue(iso_info.reliable_reset)

        epoch_event = json.dumps({
            "type": "event_msg",
            "payload": {"type": "token_count", "rate_limits": {"primary": {"resets_at": 1797653459, "window_minutes": 10080}}},
        })
        epoch_info = parse_quota_signal("codex_sub", stdout=epoch_event, now=now)
        self.assertEqual(epoch_info.reset_at, 1797653459.0)
        self.assertTrue(epoch_info.reliable_reset)

        rel_info = parse_quota_signal("codex_sub", stderr="Rate limit reached. Please try again in 6.514s.", now=now)
        self.assertEqual(rel_info.quota_kind, "window_cooldown")
        self.assertAlmostEqual(rel_info.retry_after_sec or 0.0, 6.514)
        self.assertAlmostEqual(rel_info.reset_at or 0.0, now + 6.514)
        self.assertTrue(rel_info.reliable_reset)

        wall_only = parse_quota_signal("codex_sub", stderr="You have hit your usage limit; try again at 4:12 PM.", now=now)
        self.assertIsNone(wall_only.reset_at)
        self.assertFalse(wall_only.reliable_reset)

        spend_ctrl = parse_quota_signal("codex_sub", stdout=json.dumps({"spend_control_reached": True}), now=now)
        self.assertEqual(spend_ctrl.quota_kind, "billing_exhausted")
        self.assertFalse(spend_ctrl.reliable_reset)

    def test_agy_gemini_and_dsh_stay_countdown_only_and_detect_402_billing(self) -> None:
        now = 1797059400.0
        gemini_err = json.dumps({
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "16s"}],
            },
        })
        gem_info = parse_quota_signal("agy_sub", stderr=gemini_err, now=now)
        self.assertEqual(gem_info.quota_kind, "window_cooldown")
        self.assertEqual(gem_info.retry_after_sec, 16.0)
        self.assertIsNone(gem_info.reset_at)
        self.assertFalse(gem_info.reliable_reset)

        dsh_402 = parse_quota_signal(
            "dsh_opencode",
            stdout=json.dumps({"type": "error", "error": {"data": {"statusCode": 402, "message": "Insufficient Balance"}}}),
            http_status=402,
            now=now,
        )
        self.assertEqual(dsh_402.quota_kind, "billing_exhausted")
        self.assertFalse(dsh_402.reliable_reset)

    def test_anthropic_and_openai_http_headers(self) -> None:
        now = 1700000000.0
        anthropic = parse_quota_signal(
            "anthropic_http",
            provider_type="http",
            base_url="https://api.anthropic.com/v1",
            headers={
                "retry-after": "30",
                "anthropic-ratelimit-requests-reset": "2026-12-12T18:00:00Z",
                "anthropic-ratelimit-tokens-reset": "2026-12-12T18:05:00Z",
            },
            http_status=429,
            now=now,
        )
        self.assertEqual(anthropic.quota_kind, "window_cooldown")
        self.assertTrue(anthropic.reliable_reset)
        self.assertEqual(anthropic.retry_after_sec, 30.0)
        self.assertEqual(anthropic.reset_at, parse_iso_or_epoch_timestamp("2026-12-12T18:05:00Z"))

        openai_tokens = parse_quota_signal(
            "openai_http",
            provider_type="http",
            base_url="https://api.openai.com/v1",
            stderr=json.dumps({"error": {"message": "Rate limit reached for tokens per min"}}),
            headers={"x-ratelimit-reset-requests": "6m0s", "x-ratelimit-reset-tokens": "1h2m3.5s"},
            http_status=429,
            now=now,
        )
        self.assertEqual(openai_tokens.quota_kind, "window_cooldown")
        self.assertTrue(openai_tokens.reliable_reset)
        self.assertAlmostEqual(openai_tokens.retry_after_sec or 0.0, 3723.5)
        self.assertAlmostEqual(openai_tokens.reset_at or 0.0, now + 3723.5)

        openai_billing = parse_quota_signal(
            "openai_http",
            provider_type="http",
            base_url="https://api.openai.com/v1",
            stderr=json.dumps({"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}),
            http_status=429,
            now=now,
        )
        self.assertEqual(openai_billing.quota_kind, "billing_exhausted")
        self.assertIsNone(openai_billing.reset_at)
        self.assertFalse(openai_billing.reliable_reset)

    def test_deeply_nested_json_does_not_raise_recursion_error(self) -> None:
        ordered_tree = {"id": "root", "a": [{"id": "a1"}, {"id": "a2"}], "b": {"id": "b1"}}
        self.assertEqual([node["id"] for node in _walk_dicts(ordered_tree)], ["root", "a1", "a2", "b1"])

        deep: dict[str, object] = {"leaf": "ok"}
        for _ in range(1500):
            deep = {"nested": deep}

        walked = list(_walk_dicts(deep))
        self.assertEqual(len(walked), 1501)
        self.assertEqual(walked[-1], {"leaf": "ok"})

        diag = service_diagnostics(deep)
        self.assertIsInstance(diag, list)
        self.assertTrue(diag)

        deep_json_str = '{"a":' * 1500 + '1' + '}' * 1500
        info = parse_quota_signal("codex_sub", stdout=deep_json_str, now=1797650000.0)
        self.assertEqual(info.quota_kind, "window_cooldown")


def _w(window: str, remaining_percent: float, reset_at: int | None) -> dict[str, object]:
    return {"window": window, "remaining_percent": remaining_percent, "reset_at": reset_at}

class PassiveQuotaWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_passive_quota_snapshots(); self.addCleanup(clear_passive_quota_snapshots)

    def test_claude_and_codex_dual_window_fixtures(self) -> None:
        claude, codex = _fixture("claude_rate_limit_windows.jsonl"), _fixture("codex_rate_limit_windows.jsonl")
        expected_claude = [_w("5h", 72.0, 1797063000), _w("weekly", 60.0, 1797657600)]
        expected_codex = [_w("5h", 75.0, 1797653459), _w("weekly", 90.0, 1798258259)]
        self.assertEqual((parse_claude_quota_windows(claude), parse_codex_quota_windows(codex),
                          parse_passive_quota_windows("claude_sub", claude), parse_passive_quota_windows("codex_sub", codex)),
                         (expected_claude, expected_codex, expected_claude, expected_codex))
        self.assertEqual((parse_passive_quota_windows("agy_sub", claude), parse_passive_quota_windows("claude_sub", "")), ([], []))
        for value in (None, 123, b"{}"):
            self.assertEqual((parse_claude_quota_windows(value), parse_codex_quota_windows(value)), ([], []))

    def test_missing_and_invalid_fields_are_dropped_and_valid_windows_kept(self) -> None:
        self.assertEqual(parse_claude_quota_windows(_fixture("claude_malformed_windows.jsonl")), [_w("5h", 90.0, 1797063000)])
        self.assertEqual(parse_codex_quota_windows(_fixture("codex_malformed_windows.jsonl")), [_w("5h", 80.0, 1797653459)])
        def claude(info): return json.dumps({"type": "rate_limit_event", "rate_limit_info": info})
        def codex(limits): return json.dumps({"rate_limits": limits})
        self.assertEqual(parse_claude_quota_windows(claude({"rateLimitType": "weekly", "utilization": 0.0})),
                         [_w("weekly", 100.0, None)])
        self.assertEqual(parse_codex_quota_windows(codex({"primary": {"used_percent": 0, "window_minutes": 300}})),
                         [_w("5h", 100.0, None)])
        for bad in ("invalid", True, False, ""):
            self.assertEqual(parse_claude_quota_windows(claude({"rateLimitType": "weekly", "utilization": 0, "resetsAt": bad})), [])
            self.assertEqual(parse_codex_quota_windows(codex({
                "primary": {"used_percent": 0, "window_minutes": 300, "resets_at": bad},
            })), [])
        self.assertEqual(parse_claude_quota_windows("\n".join([
            claude({"rateLimitType": "five_hour", "resetsAt": 1797000000, "utilization": 0.3}),
            claude({"rateLimitType": "five_hour", "utilization": 0, "resetsAt": "invalid"}),
        ])), [_w("5h", 70.0, 1797000000)])
        self.assertEqual(parse_codex_quota_windows("\n".join([
            codex({"primary": {"used_percent": 30, "window_minutes": 300, "resets_at": 1797000100}}),
            codex({"primary": {"used_percent": 0, "window_minutes": 300, "resets_at": True}}),
        ])), [_w("5h", 70.0, 1797000100)])
        self.assertEqual(parse_codex_quota_windows("\n".join([
            codex({"primary": {"used_percent": 10, "window_minutes": 300, "resets_at": 1797000000}}),
            codex({"primary": {"used_percent": 30, "window_minutes": 300, "resets_at": 1797000100}}),
            codex({"primary": {"used_percent": 999, "window_minutes": 300, "resets_at": 1797000200}}),
        ])), [_w("5h", 70.0, 1797000100)])

    def test_passive_snapshot_store_is_provider_keyed_numeric_and_detached(self) -> None:
        claude, codex = _fixture("claude_rate_limit_windows.jsonl"), _fixture("codex_rate_limit_windows.jsonl")
        self.assertEqual([w["window"] for w in record_passive_quota_windows("claude_sub", claude, now=1797063000.9)], ["5h", "weekly"])
        record_passive_quota_windows("codex_sub", codex, now=1797063005)
        claude_snap, codex_snap = get_passive_quota_snapshot("claude_sub"), get_passive_quota_snapshot("codex_sub")
        assert claude_snap is not None and codex_snap is not None
        self.assertEqual((set(claude_snap), claude_snap["provider"], claude_snap["fetched_at"],
                          claude_snap["windows"][0], codex_snap["fetched_at"], codex_snap["windows"][1]["remaining_percent"]),
                         ({"provider", "windows", "fetched_at"}, "claude_sub", 1797063000, _w("5h", 72.0, 1797063000), 1797063005, 90.0))
        serialized = json.dumps({"claude": claude_snap, "codex": codex_snap})
        self.assertNotIn("SECRET_", serialized); self.assertNotIn("description", serialized)
        claude_snap["windows"][0]["remaining_percent"] = 1.0
        fresh = get_passive_quota_snapshot("claude_sub"); assert fresh is not None
        self.assertEqual(fresh["windows"][0]["remaining_percent"], 72.0)
        self.assertEqual(record_passive_quota_windows("claude_sub", "not json", now=1797999999), [])
        kept = get_passive_quota_snapshot("claude_sub"); assert kept is not None
        self.assertEqual((kept["fetched_at"], get_passive_quota_snapshot("agy_sub"), record_passive_quota_windows("", claude)),
                         (1797063000, None, []))
        errors: list[BaseException] = []
        def worker(index: int) -> None:
            try:
                for i in range(20):
                    provider, text = ("claude_sub", claude) if index % 2 else ("codex_sub", codex)
                    record_passive_quota_windows(provider, text, now=1797063000 + i)
                    snap = get_passive_quota_snapshot(provider); assert snap is not None and len(snap["windows"]) == 2
            except BaseException as exc: errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=5)
        self.assertEqual((errors, any(thread.is_alive() for thread in threads)), ([], False))

    def test_zero_percent_window_never_derives_cooldown_and_existing_rules_hold(self) -> None:
        now = 1797063000.0
        zero_claude = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed", "rateLimitType": "five_hour", "resetsAt": int(now), "utilization": 1.0}})
        zero_codex = json.dumps({"type": "event_msg", "payload": {"rate_limits": {"secondary": {
            "used_percent": 100, "window_minutes": 10080, "resets_at": int(now)}}}})
        record_passive_quota_windows("claude_sub", zero_claude, now=now)
        record_passive_quota_windows("codex_sub", zero_codex, now=now)
        claude_snap, codex_snap = get_passive_quota_snapshot("claude_sub"), get_passive_quota_snapshot("codex_sub")
        assert claude_snap is not None and codex_snap is not None
        self.assertEqual((claude_snap["windows"], codex_snap["windows"]),
                         ([_w("5h", 0.0, 1797063000)], [_w("weekly", 0.0, 1797063000)]))
        serialized = json.dumps([claude_snap, codex_snap])
        self.assertNotIn("cooldown_until", serialized); self.assertNotIn("billing_exhausted", serialized)
        claude_wall = parse_quota_signal("claude_sub", stderr="You've hit your session limit · resets 5pm", now=now)
        self.assertEqual((claude_wall.quota_kind, claude_wall.reset_at, claude_wall.reliable_reset), ("window_cooldown", None, False))
        dsh_text = parse_quota_signal("dsh_opencode", stderr="Rate limit reached. Please try again in 6.514s.", now=now)
        self.assertEqual((dsh_text.quota_kind, dsh_text.reset_at, dsh_text.reliable_reset),
                         ("window_cooldown", None, False))
        self.assertAlmostEqual(dsh_text.retry_after_sec, 6.514)
        agy_text = parse_quota_signal("agy_sub", stderr="Please try again in 30s", now=now)
        self.assertEqual((agy_text.retry_after_sec, agy_text.reset_at, agy_text.reliable_reset), (30.0, None, False))
        billing = parse_quota_signal("claude_sub", stderr="Your credit balance is too low", now=now)
        self.assertEqual((billing.quota_kind, billing.reset_at, billing.reliable_reset), ("billing_exhausted", None, False))

class DshHaystackAndCliRunnerTests(unittest.TestCase):
    def test_rate_limit_haystack_ignores_benign_dsh_events_and_keeps_errors(self) -> None:
        benign_dsh = "\n".join([
            json.dumps({"type": "session", "sessionId": "session-0fec4ca6"}),
            json.dumps({"type": "tool_call", "name": "read", "arguments": {"path": "src/quota.py"}}),
            json.dumps({"type": "tool_result", "content": "HTTP 429 test rate_limit quota fixture string"}),
            json.dumps({"type": "text", "text": "Edited rate_limit test assertions; Win32 5 ACL failed."}),
            json.dumps({"type": "step_finish", "reason": "stop"}),
        ])
        filtered = _rate_limit_haystack(benign_dsh, "")
        self.assertEqual(filtered.strip(), "")

        error_dsh = "\n".join([
            benign_dsh,
            json.dumps({"type": "error", "error": {"message": "Insufficient Balance", "statusCode": 402}}),
        ])
        haystack = _rate_limit_haystack(error_dsh, "")
        self.assertIn("Insufficient Balance", haystack)


class DshCliRunnerSubprocessTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_provider_cli_does_not_misclassify_benign_dsh_stream(self) -> None:
        script = (
            "import json, sys; "
            "print(json.dumps({'type': 'session', 'sessionId': 's1'})); "
            "print(json.dumps({'type': 'tool_result', 'content': 'tests check 429 quota rate_limit'})); "
            "sys.exit(1)"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = ProviderConfig(
                "dsh_opencode",
                command=[__import__("sys").executable, "-c", script],
                prompt_via="stdin",
            )
            result = await run_provider_cli(
                provider,
                prompt="hi",
                model="deepseek",
                output_file=root / "out.json",
                workdir=root,
                prompt_file=root / "prompt.md",
            )
        self.assertEqual(result.status, "error")

    async def test_run_provider_cli_extracts_claude_resets_at(self) -> None:
        future_ts = 1897063000
        script = (
            "import json, sys; "
            f"print(json.dumps({{'type': 'rate_limit_event', 'rate_limit_info': {{'status': 'rejected', 'rateLimitType': 'five_hour', 'resetsAt': {future_ts}}}}})); "
            "print(json.dumps({'type': 'result', 'is_error': True, 'result': 'Rate limit reached'})); "
            "sys.exit(1)"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = ProviderConfig(
                "claude_sub",
                command=[__import__("sys").executable, "-c", script],
                prompt_via="stdin",
            )
            result = await run_provider_cli(
                provider,
                prompt="hi",
                model="claude-opus-5-5",
                output_file=root / "out.json",
                workdir=root,
                prompt_file=root / "prompt.md",
            )
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(result.quota_kind, "window_cooldown")
        self.assertEqual(result.reset_at, float(future_ts))
        self.assertTrue(result.reliable_reset)


class HttpProviderHeaderForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_anthropic_and_openai_headers_propagate_to_cli_result(self) -> None:
        responses = [
            MockResponse(
                status=429,
                body=b'{"error":{"message":"rate limit"}}',
                headers={"anthropic-ratelimit-requests-reset": "2029-12-12T18:00:00Z", "retry-after": "15"},
            ),
            MockResponse(
                status=402,
                body=b'{"error":{"message":"Insufficient Balance"}}',
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp, MockChatCompletionsServer(responses) as server:
            creds = Path(tmp) / "creds.json"
            creds.write_text(json.dumps({"TEST_KEY": "sk-test-1234567890"}), encoding="utf-8")
            ant_provider = ProviderConfig(
                "anthropic_http", type="http", base_url=server.base_url, api_key_env="TEST_KEY",
            )
            res1 = await run_http_provider(
                ant_provider, prompt="hi", model="claude", effort=None, output_file=None,
                cwd=Path(tmp), credentials_path=creds,
            )
            res2 = await run_http_provider(
                ant_provider, prompt="hi", model="claude", effort=None, output_file=None,
                cwd=Path(tmp), credentials_path=creds,
            )
        self.assertEqual(res1.status, "rate_limited")
        self.assertEqual(res1.quota_kind, "window_cooldown")
        self.assertTrue(res1.reliable_reset)
        self.assertEqual(res1.reset_at, parse_iso_or_epoch_timestamp("2029-12-12T18:00:00Z"))
        self.assertEqual(res1.retry_after_sec, 15.0)

        self.assertEqual((res2.status, res2.exit_code, res2.quota_kind), ("rate_limited", 402, "billing_exhausted"))
        self.assertIsNone(res2.reset_at)
        self.assertFalse(res2.reliable_reset)


class ProviderQuotasMigrationTests(unittest.TestCase):
    def test_legacy_six_column_provider_quotas_migrates_and_tracks_reset_and_billing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE provider_quotas (
                    provider TEXT PRIMARY KEY,
                    cooldown_until REAL NOT NULL DEFAULT 0.0,
                    backoff_step INTEGER NOT NULL DEFAULT 0,
                    cooldown_hits INTEGER NOT NULL DEFAULT 0,
                    last_reason TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO provider_quotas VALUES ('codex_sub', 0.0, 0, 4, 'legacy', 1700000000.0)"
            )
            conn.commit()
            conn.close()

            store = StateStore(db_path)
            quotas = {q["provider"]: q for q in store.get_all_quotas()}
            self.assertEqual(quotas["codex_sub"]["cooldown_hits"], 4)
            self.assertEqual(quotas["codex_sub"]["reset_at"], 0.0)
            self.assertEqual(quotas["codex_sub"]["quota_kind"], "")
            self.assertEqual(quotas["codex_sub"]["rate_limit_summary"], "")

            future_reset = 1997063000.0
            wait = store.trigger_provider_cooldown(
                "claude_sub", [60], "five_hour limit", reset_at=future_reset, rate_limit_summary="five_hour limit",
            )
            self.assertGreater(wait, 1000.0)
            claude_q = store.get_provider_quota("claude_sub")
            assert claude_q is not None
            self.assertEqual(claude_q["reset_at"], future_reset)
            self.assertEqual(claude_q["quota_kind"], "window_cooldown")
            self.assertEqual(claude_q["rate_limit_summary"], "five_hour limit")

            billing_wait = store.trigger_provider_cooldown(
                "openai_http", [60], "insufficient_quota", quota_kind="billing_exhausted",
            )
            self.assertEqual(billing_wait, 0.0)
            self.assertEqual(store.get_provider_cooldown("openai_http"), 0.0)
            openai_q = store.get_provider_quota("openai_http")
            assert openai_q is not None
            self.assertEqual(openai_q["quota_kind"], "billing_exhausted")

            store.reset_provider_backoff("claude_sub")
            cleared = store.get_provider_quota("claude_sub")
            assert cleared is not None
            self.assertEqual((cleared["cooldown_until"], cleared["reset_at"], cleared["quota_kind"]), (0.0, 0.0, ""))


class PolicyQuotaConfigTests(unittest.TestCase):
    def test_max_quota_sleep_sec_defaults_and_validation(self) -> None:
        from vibebaton.config import PolicySettings, parse_config_dict

        default_cfg = parse_config_dict({})
        self.assertEqual(default_cfg.policies.max_quota_sleep_sec, PolicySettings.max_quota_sleep_sec)
        self.assertEqual(default_cfg.policies.max_quota_sleep_sec, 21600)

        zero_cfg = parse_config_dict({"policies": {"max_quota_sleep_sec": 0}})
        self.assertEqual(zero_cfg.policies.max_quota_sleep_sec, 0)

        for bad in (-1, True, "60"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_config_dict({"policies": {"max_quota_sleep_sec": bad}})


class EngineQuotaSleepAndEscalationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        import subprocess
        from vibebaton.config import HotReloadConfig
        from vibebaton.engine import OrchestrationEngine
        from vibebaton.schemas import PlanDAG

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@local"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.repo, check=True, capture_output=True)
        # Match dispatch in production: only the manager checkout contains the run's .baton files.
        self.worker = self.root / "worker"
        subprocess.run(["git", "worktree", "add", "--detach", str(self.worker), "HEAD"],
                       cwd=self.repo, check=True, capture_output=True)
        self.rfc = self.repo / ".baton" / "00_RFC.md"
        self.rfc.parent.mkdir(parents=True, exist_ok=True)
        self.rfc.write_text("# Demo RFC\nImplement feature.\n", encoding="utf-8")
        self.cfg_path = self.root / "baton.json"
        self.db_path = self.root / "state.sqlite"
        self._HotReloadConfig = HotReloadConfig
        self._OrchestrationEngine = OrchestrationEngine
        self._PlanDAG = PlanDAG

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_engine(self, *, max_quota_sleep_sec: int = 21600, with_fallback: bool = True):
        roles = {
            role: {
                "provider": "claude_sub",
                "model": "claude-opus-5-5@medium",
                **(
                    {"fallback": [{"provider": "codex_sub", "model": "gpt-6.2-sol@max"}]}
                    if with_fallback and role == "critical_executor"
                    else {}
                ),
            }
            for role in (
                "tactical_planner",
                "critical_executor",
                "bulk_worker",
                "micro_orchestrator",
                "milestone_reviewer",
                "conflict_resolver",
                "brainstorm_and_final_gate",
            )
        }
        self.cfg_path.write_text(
            json.dumps({
                "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": 0.05},
                "notifications": {"enabled": False},
                "pricing": {"auto_sync": False},
                "policies": {"max_quota_sleep_sec": max_quota_sleep_sec},
                "providers": {
                    "claude_sub": {"command": ["claude", "--model", "{model}"], "max_concurrency": 1, "cooldown_backoff_sec": [300]},
                    "codex_sub": {"command": ["codex", "--model", "{model}"], "max_concurrency": 1, "cooldown_backoff_sec": [300]},
                },
                "roles": roles,
            }),
            encoding="utf-8",
        )
        store = StateStore(self.db_path, workspace=self.repo)
        return self._OrchestrationEngine(self.repo, self._HotReloadConfig(self.cfg_path), store)

    async def test_ready_fallback_switches_zero_wait_on_reliable_window_cooldown(self) -> None:
        import time as time_mod

        engine = self._make_engine(with_fallback=True)
        overrides = {"critical_executor": "claude_sub:claude-opus-5-5@medium"}
        run_id = engine.store.create_run(self.repo, self.rfc, model_overrides=overrides)
        engine.store.register_plan(run_id, self._PlanDAG.from_dict({
            "milestones": [{"id": "M1", "title": "M1", "tasks": [
                {"id": "T1", "title": "Task", "assignee_role": "critical_executor"},
            ]}],
        }))
        calls: list[str] = []

        async def fake_invoke(provider, **kwargs):
            calls.append(provider.name)
            if provider.name == "claude_sub":
                return CLIResult(
                    "rate_limited",
                    1,
                    "",
                    "five_hour limit",
                    0.1,
                    [],
                    retry_after_sec=600.0,
                    quota_kind="window_cooldown",
                    reset_at=time_mod.time() + 600.0,
                    quota_summary="five_hour limit",
                    reliable_reset=True,
                )
            return CLIResult("ok", 0, "done on codex", "", 0.2, [])

        with patch("vibebaton.engine.invoke_provider", side_effect=fake_invoke):
            res, actor = await engine._invoke_role(
                run_id, "critical_executor", "Do work", self.worker, "T1_exec_1", overrides, task_id="T1", milestone_id="M1",
            )

        self.assertEqual((res.status, actor), ("ok", "codex_sub:gpt-6.2-sol@max"))
        self.assertEqual(calls, ["claude_sub", "codex_sub"])
        kinds = [e["kind"] for e in engine.store.get_events(run_id, limit=-1)]
        self.assertNotIn("quota_waiting_until_reset", kinds)
        self.assertIn("role_fallback", kinds)

    async def test_sleep_until_reset_within_limit_logs_event_and_zero_interventions(self) -> None:
        import asyncio
        import time as time_mod
        from vibebaton.interventions import count_human_interventions
        from vibebaton.schemas import RunStatus, TaskStatus

        engine = self._make_engine(max_quota_sleep_sec=21600, with_fallback=False)
        overrides = {"critical_executor": "claude_sub:claude-opus-5-5@medium"}
        run_id = engine.store.create_run(self.repo, self.rfc, model_overrides=overrides)
        plan = self._PlanDAG.from_dict({
            "milestones": [{
                "id": "M1",
                "title": "M1",
                "tasks": [{"id": "T1", "title": "Task", "assignee_role": "critical_executor"}],
            }]
        })
        engine.store.register_plan(run_id, plan)
        engine.store.update_run_status(run_id, RunStatus.RUNNING)
        engine.store.update_task(run_id, "T1", status=TaskStatus.RUNNING)

        seen_statuses: list[str] = []
        attempt = 0

        async def fake_invoke(provider, **kwargs):
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                return CLIResult(
                    "rate_limited",
                    1,
                    "",
                    "five_hour limit",
                    0.1,
                    [],
                    quota_kind="window_cooldown",
                    reset_at=time_mod.time() + 1800.0,
                    quota_summary="five_hour limit",
                    reliable_reset=True,
                )
            return CLIResult("ok", 0, "resumed after reset", "", 0.2, [])

        async def fake_sleep(_sec: float) -> None:
            task_row = engine.store.get_task(run_id, "T1")
            if task_row:
                seen_statuses.append(task_row["status"])
            engine.store.reset_provider_backoff("claude_sub")

        with patch("vibebaton.engine.invoke_provider", side_effect=fake_invoke), patch(
            "vibebaton.engine.asyncio.sleep", side_effect=fake_sleep,
        ):
            res, actor = await asyncio.wait_for(
                engine._invoke_role(
                    run_id, "critical_executor", "Work", self.worker, "T1_exec_1", overrides, task_id="T1", milestone_id="M1",
                ),
                timeout=5,
            )

        self.assertEqual((res.status, actor), ("ok", "claude_sub:claude-opus-5-5@medium"))
        self.assertIn(TaskStatus.COOLDOWN.value, seen_statuses)
        events = engine.store.get_events(run_id, limit=-1)
        wait_events = [e for e in events if e["kind"] == "quota_waiting_until_reset"]
        self.assertEqual(len(wait_events), 1)
        self.assertEqual(count_human_interventions(events)["total"], 0)

    async def test_manual_node_model_update_wakes_cooldown_immediately(self) -> None:
        import asyncio
        import time as time_mod
        from vibebaton.schemas import RunStatus, TaskStatus

        engine = self._make_engine(max_quota_sleep_sec=21600, with_fallback=False)
        overrides = {"critical_executor": "claude_sub:claude-opus-5-5@medium"}
        run_id = engine.store.create_run(self.repo, self.rfc, model_overrides=overrides)
        plan = self._PlanDAG.from_dict({
            "milestones": [{
                "id": "M1",
                "title": "M1",
                "tasks": [{"id": "T1", "title": "Task", "assignee_role": "critical_executor"}],
            }]
        })
        engine.store.register_plan(run_id, plan)
        engine.store.update_run_status(run_id, RunStatus.RUNNING)
        engine.store.update_task(run_id, "T1", status=TaskStatus.RUNNING)
        engine.store.trigger_provider_cooldown(
            "claude_sub", [300], "five_hour limit", reset_at=time_mod.time() + 3600.0,
        )

        called: list[str] = []

        async def fake_invoke(provider, **kwargs):
            called.append(provider.name)
            return CLIResult("ok", 0, "ok via codex", "", 0.1, [])

        async def reassign_soon() -> None:
            while not [e for e in engine.store.get_events(run_id, limit=-1) if e["kind"] == "quota_waiting_until_reset"]:
                await asyncio.sleep(0.02)
            result = engine.store.record_node_models(
                run_id, "task", "T1", {"execute_model": "codex_sub:gpt-6.2-sol@max"}, message="switch to codex",
            )
            self.assertEqual(result, "recorded")

        with patch("vibebaton.engine.invoke_provider", side_effect=fake_invoke):
            reassigned_task = asyncio.create_task(reassign_soon())
            res, actor = await asyncio.wait_for(
                engine._invoke_role(
                    run_id, "critical_executor", "Work", self.worker, "T1_exec_1", overrides, task_id="T1", milestone_id="M1",
                ),
                timeout=5,
            )
            await reassigned_task

        self.assertEqual((res.status, actor), ("ok", "codex_sub:gpt-6.2-sol@max"))
        self.assertEqual(called, ["codex_sub"])

    async def test_billing_exhausted_and_over_limit_wait_go_straight_to_waiting_human(self) -> None:
        import time as time_mod
        from vibebaton.engine import _ProviderQuotaExhausted

        engine = self._make_engine(max_quota_sleep_sec=600, with_fallback=False)
        run_id = engine.store.create_run(self.repo, self.rfc)

        with patch(
            "vibebaton.engine.invoke_provider",
            return_value=CLIResult(
                "rate_limited",
                402,
                "",
                "Insufficient Balance",
                0.1,
                [],
                quota_kind="billing_exhausted",
                quota_summary="Insufficient Balance",
            ),
        ):
            res, _ = await engine._invoke_role(
                run_id, "critical_executor", "Work", self.repo, "T1_billing", {}, task_id="T1", milestone_id="M1",
            )
            self.assertEqual(res.quota_kind, "billing_exhausted")
            q_events = [e for e in engine.store.get_events(run_id, limit=-1) if e["kind"] == "quota_waiting_until_reset"]
            self.assertEqual(q_events, [])

        over_limit_result = CLIResult(
            "rate_limited",
            1,
            "",
            "weekly limit",
            0.1,
            [],
            quota_kind="window_cooldown",
            reset_at=time_mod.time() + 86400.0,
            quota_summary="weekly limit",
            reliable_reset=True,
        )
        with patch("vibebaton.engine.invoke_provider", return_value=over_limit_result):
            with self.assertRaises(_ProviderQuotaExhausted) as exc_info:
                await engine._invoke_role(
                    run_id, "milestone_reviewer", "Review", self.repo, "M1_review", {}, milestone_id="M1",
                )
            self.assertIn("max_quota_sleep_sec", str(exc_info.exception))


if __name__ == "__main__":
    unittest.main()

