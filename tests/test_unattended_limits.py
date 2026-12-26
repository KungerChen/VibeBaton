"""第 5 节的合成事件，样本中的事件 ID 仅在各自运行内唯一。"""
import asyncio
import errno
import http.client
import io
import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from vibebaton import cli_runner, http_provider, panel
from vibebaton.config import ProviderConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunStatus
from vibebaton.unattended import launch_snapshot, project_history
from vibebaton.unattended_limits import (
    Coverage, Limit, Run, Sample, Usage, chain_usage, is_first_run, lineage_usage, recommend, recommend_limit,
)
from vibebaton.unattended_meter import phase_state


def event(i, kind, **payload):
    return dict(id=i, kind=kind, payload_json=json.dumps(payload))


def writer(i, purpose="task_execute", **options):
    payload = dict(call_id=f"c{i}", purpose=purpose, cycle=0, target_id="T", node_kind="task",
                   artifact_key="T_exec_1", role="worker", provider="p", model="m")
    if purpose.endswith("_repair"):
        payload.update(candidate_id="C", round=1, attempt=1)
    if purpose == "milestone_repair":
        payload.update(node_kind="milestone", target_id="M")
    return event(i, "role_invoked", **(payload | options))


def receipt(start, **result):
    return event(start["id"] + 1, "role_completed", **(json.loads(start["payload_json"]) | result))


def usage(events):
    return chain_usage({"r": Run(events)}, "r")


class ReworkTests(unittest.TestCase):
    def test_logical_writes_and_fallbacks(self):
        events = [
            writer(1), writer(2, artifact_key="T_exec_1_call_2", model="other"),
            event(3, "quota_rate_limited"), writer(4, artifact_key="T_exec_1_call_3"),
            writer(5, "task_review"), event(6, "role_completed", status="auth_failed"),
            event(7, "role_invoked", artifact_key="diagnosis"), writer(8, target_id="U"),
            writer(9, artifact_key="T_exec_2"), event(10, "task_step_up", attempt=2),
            writer(11, "task_repair"), event(12, "repair_routing", capability_upgrade=True),
            writer(13, "task_repair", attempt=2, model="fallback"),
            writer(14, "task_repair", attempt=3, self_heal=True),
            writer(15, "task_repair", attempt=4),
            event(16, "repair_heal_voided", call_id="c14", call_ids=["c14", "c15"]),
            event(17, "repair_round_voided", target_id="T", node_kind="task", cycle=0, round=1),
        ]
        for end, expected in ((8, 0), (10, 1), (13, 2), (15, 3), (16, 2), (17, 1)):
            with self.subTest(end=end):
                self.assertEqual(usage(events[:end]).reworks, expected)

    def test_refund_needs_bound_proof_and_keeps_heal_boundary(self):
        start = writer(2, "task_repair")
        error = dict(status="error", failure_kind="startup_error")
        refunded = [writer(1), start, receipt(start, **error)]
        self.assertEqual(usage(refunded), Usage(1, 0, None, 0, Coverage(0, 0)))
        self.assertEqual(usage([writer(1), start, receipt(start, model="other", **error)]).reworks, 1)
        heal = writer(5, "task_repair", attempt=2, self_heal=True)
        retry = writer(7, "task_repair", attempt=3)
        self.assertEqual(usage([writer(1), start, heal, receipt(heal, **error), retry]).reworks, 2)

    def test_retry_is_per_explicit_target_and_cycle(self):
        events = [
            writer(1), event(2, "failure_retried", task_ids=["T"], reopened_milestone_ids=["M"]),
            writer(3, cycle=2), writer(4, cycle=2), writer(5, "task_repair", cycle=2),
            event(6, "failure_retried", source="auto_apply", task_ids=["T"]),
            writer(7, cycle=6), writer(8, "task_repair", cycle=6),
            event(9, "failure_retried", source="human", milestone_ids=["M"]),
            writer(10, "milestone_repair", cycle=9),
        ]
        for end, expected in ((2, 0), (4, 1), (5, 2), (7, 2), (8, 3), (10, 4)):
            with self.subTest(end=end):
                self.assertEqual(usage(events[:end]).reworks, expected)

    def test_manual_cycle_counts_only_a_real_write(self):
        retry = event(2, "failure_retried", source="human", task_ids=["T"])
        start = writer(3, cycle=2)
        refund = receipt(start, status="error", failure_kind="startup_error")
        events = [writer(1), retry, start, refund]
        self.assertEqual(usage(events), Usage(1, 0, None, 0, Coverage(0, 0)))
        events.extend([writer(5, cycle=2, artifact_key="T_exec_1_call_2"),
                       writer(6, cycle=2, purpose="task_review"),
                       event(7, "role_completed", status="auth_failed")])
        self.assertEqual(usage(events).reworks, 1)
        self.assertEqual(usage([writer(1), event(2, "failure_retry_interrupted", task_ids=["T"]),
                                writer(3, artifact_key="T_exec_1_call_2")]).reworks, 0)

    def test_round_zero_is_scope_deferral_only(self):
        first = writer(1, "milestone_repair", round=0, decision_kind="deferral")
        repair = writer(2, "milestone_repair")
        self.assertEqual(usage([first, repair]).reworks, 1)
        self.assertEqual(usage([writer(1, "milestone_repair", round=0), repair]).reworks, 1)
        self.assertEqual(usage([repair, writer(3, "milestone_repair", round=2)]).reworks, 2)
        self.assertEqual(usage([writer(1), writer(2, "task_repair", round=0)]).reworks, 0)

    def test_voided_milestone_write_keeps_charges_and_counts_only_the_human_retry(self):
        draft = writer(1, "milestone_repair")
        retry = writer(5, "milestone_repair", cycle=4, round=2)
        events = [draft, receipt(draft, status="rate_limited", duration_sec=12, cost_usd=0.25),
                  event(3, "milestone_fix_round_voided", round=1, call_id="c1"),
                  event(4, "failure_retried", source="human", milestone_ids=["M"]),
                  retry, receipt(retry, status="ok", duration_sec=48, cost_usd=0.75)]
        self.assertEqual(usage(events[:2]).reworks, 1)
        self.assertEqual(usage(events[:4]), Usage(1, Decimal("0.2"), Decimal("0.25"), 0, Coverage(1, 1)))
        self.assertEqual(usage(events), Usage(2, 1, 1, 1, Coverage(2, 2)))
        self.assertEqual(lineage_usage([Run(events)], version=1).reworks, 1)

    def test_milestone_void_follows_the_logical_write_across_a_refunded_primary(self):
        prior = writer(1, "milestone_repair")
        heal = writer(3, "milestone_repair", attempt=2, self_heal=True)
        backup = writer(5, "milestone_repair", attempt=3, provider="backup")
        events = [prior, receipt(prior, status="ok"), heal, receipt(heal, status="error", failure_kind="startup_error"),
                  backup, receipt(backup, status="ok")]
        self.assertEqual(usage(events).reworks, 2)
        self.assertEqual(usage(events + [event(7, "milestone_fix_round_voided", round=2)]).reworks, 2)
        events[-1] = receipt(backup, status="rate_limited")
        events.append(event(7, "milestone_fix_round_voided", round=2, call_id="c3"))
        self.assertEqual(usage(events), Usage(2, 0, None, 1, Coverage(0, 2)))

    def test_runs_launched_before_keep_the_count_behind_their_stop_line(self):
        """v1.4.0 发车的运行，停车线按旧算法定，升级后不能突然超线。"""
        marker = launch_snapshot(parse_config_dict({"unattended": {"enabled": True}})).to_dict()
        repair = writer(3, "milestone_repair")
        for created, expected in (({"rework_metering": 2}, 1), ({}, 0)):
            events = [event(1, "run_created", repair_contract=1, **created), event(2, "unattended_snapshot", **marker),
                      repair, receipt(repair, status="ok")]
            for end in (3, 4):
                with self.subTest(created=created, end=end):
                    self.assertEqual(phase_state(events[:end])["usage"]["reworks"], expected)


class ProjectTests(unittest.TestCase):
    def test_first_eligibility_is_consumed_on_creation(self):
        self.assertTrue(is_first_run({}))
        self.assertFalse(is_first_run({}, parent_run_id="root"))
        for status in ("RUNNING", "FAILED", "ARCHIVED", "COMPLETED"):
            with self.subTest(status=status):
                old = {"root": Run([], status=status)}
                self.assertFalse(is_first_run(old))
                self.assertFalse(is_first_run(old, parent_run_id="root"))
        for size, refs in (("small", (15, 90, 20, 6)), (None, (80, 700, 45, 18)),
                           ("medium", (80, 700, 45, 18)), ("large", (230, 2300, 250, 80))):
            self.assertEqual(list(recommend({}, size).limits.values()), [Limit(v, None) for v in refs])

    def test_chain_replay_supersession_and_final_usage(self):
        root = [event(1, "run_created", start_sha="same", repair_contract=1), event(2, "unattended_snapshot"),
                writer(3), event(4, "role_completed", cost_usd=2), event(5, "limit_reached"),
                event(6, "limits_in_force"), event(7, "run_resumed"),
                writer(8, "task_repair"), event(9, "role_completed", duration_sec=120)]
        child = [writer(1), event(2, "role_completed", cost_usd=1.75, duration_sec=30)]
        runs = {
            "a": Run(root, status="SUPERSEDED"),
            "b": Run(child, "a", "SUPERSEDED"),
            "c": Run(child, "b", "COMPLETED", 9),
            "independent": Run([event(1, "run_created", start_sha="same"), writer(2)]),
        }
        self.assertEqual(chain_usage(runs, "a"), Usage(2, 2, 2, 1, Coverage(1, 2)))
        self.assertEqual(chain_usage(runs, "b").invocations, 3)
        total = Usage(4, 3, Decimal("5.5"), 1, Coverage(3, 4))
        self.assertEqual(chain_usage(runs, "c"), total)
        self.assertEqual(lineage_usage([runs["a"], runs["b"], runs["c"]]), total)
        runs["c"] = replace(runs["c"], events=child[::-1] + child)
        self.assertEqual(chain_usage(runs, "c"), total)
        result = recommend(runs)
        self.assertEqual(result.coverage.rate, 0.75)
        self.assertEqual(result.limits, {"invocations": (5, 8), "model_minutes": (4, 6),
                                         "reported_cost_usd": (7, 11), "reworks": (4, 6)})
        runs["a"] = replace(runs["a"], abnormal=True)
        self.assertEqual(recommend(runs), recommend({}))

    def test_invalid_lineage_cannot_silently_drop_usage(self):
        for parent in ("missing", "r"):
            with self.subTest(parent=parent), self.assertRaises(ValueError):
                chain_usage({"r": Run([], parent)}, "r")

    def test_legacy_samples_missing_cost_and_reported_zero(self):
        old = [event(1, "role_invoked"), event(2, "role_completed", duration_sec=300)]
        history = {"old": Run(old, status="COMPLETED", finished_at=10)}
        self.assertIsNone(usage(old).reworks)
        self.assertEqual(recommend(history).limits, {
            "invocations": (1, 2), "model_minutes": (6, 10), "reported_cost_usd": (45, None),
            "reworks": (18, None)})
        history["new"] = Run([writer(1), event(2, "role_completed", cost_usd=0),
                              event(3, "panel_synthesized", metered_dispatch=True, cost_usd=999)],
                             status="COMPLETED", finished_at=12)
        result = recommend(history)
        self.assertEqual(result.coverage, Coverage(1, 2))
        self.assertEqual(result.limits["reported_cost_usd"], (1, 2))
        self.assertEqual(result.limits["reworks"], (4, 6))
        history["failed"] = replace(history["new"], status="FAILED")
        history["pending"] = Run([], "old")
        self.assertEqual(recommend(history).coverage, Coverage(1, 1))

    def test_legacy_panel_counts_only_in_phase_history(self):
        panel = dict(provider="p", model="m", tokens_in=0, tokens_out=0, cost_usd=None, elapsed_sec=12)
        events = [event(1, "panel_started", member_count=3)]
        for i, member in enumerate(("design", "security", "tests"), 2):
            events.append(event(i, "panel_member_completed", member_id=member, perspective=member,
                                ok=True, output_path=f"panel/{member}.md", preview="ok", error="", **panel))
        events.extend([
            event(5, "panel_synthesized", member_count=3, succeeded_count=3, preview="ok",
                  master_spec_path="panel/master_spec.md", **panel),
            event(6, "role_invoked", role="planner"),
            event(7, "role_completed", role="planner", duration_sec=60, cost_usd=1),
        ])
        expected = Usage(5, 1, 1, None, Coverage(1, 5))
        self.assertEqual(usage(events), expected)
        self.assertEqual(usage(events + events), expected)
        history = {"old": Run(events, status="COMPLETED", finished_at=10)}
        self.assertEqual(recommend(history).limits["invocations"], Limit(6, 10))
        self.assertEqual(compute_run_limit_state(events)["usage"], {
            "invocations": 1, "model_duration_sec": 60, "model_minutes": 1,
            "reported_cost_usd": 1, "unreported_cost_invocations": 4,
        })

    def test_sent_panel_failure_is_a_call_even_without_usage(self):
        for error in ("auth_failed (exit 401): HTTP 401: unauthorized", "rate_limited (exit 429): HTTP 429",
                      "auth_failed (exit 1): 401 unauthorized", "rate_limited (exit 1): 429 rate limit",
                      "error (exit 127): command failed", "error (exit -9): killed",
                      "error (exit 503): HTTP 503: unavailable", "error (exit 200): Malformed Messages response: bad",
                      "error (exit 200): Could not write output file: readonly",
                      "error (exit 201): Could not write output file: readonly",
                      "error (exit 1): HTTP request failed: HTTP response exceeded 16777216 bytes.",
                      "error (exit 1): HTTP request failed: HTTP provider redirected to an unsupported URL.",
                      "error (exit 1): HTTP request failed: IncompleteRead(3 bytes read)",
                      "error (exit 1): HTTP request failed: IncompleteRead(3 bytes read, 7 more expected)",
                      "error (exit 1): HTTP request failed: got more than 100 headers",
                      "error (exit 1): HTTP request failed: got more than 65536 bytes when reading status line",
                      "error (exit 1): HTTP request failed: got more than 65536 bytes when reading header line",
                      "error (exit 1): HTTP request failed: got more than 65536 bytes when reading trailer line",
                      "error (exit 1): HTTP request failed: HTTP/2.0",
                      "error (exit 1): HTTP request failed: HTTP/1.1 NaN Invalid",
                      "error (exit 200): Invalid review token counts"):
            with self.subTest(error=error):
                events = [event(1, "panel_member_completed", ok=True, cost_usd=1),
                          event(2, "panel_member_completed", ok=True, cost_usd=1),
                          event(3, "panel_member_completed", ok=False, error=error),
                          event(4, "panel_synthesized", succeeded_count=2, cost_usd=1),
                          event(5, "role_invoked", role="planner"), event(6, "role_completed", cost_usd=1)]
                self.assertEqual(usage(events), Usage(5, 0, 4, None, Coverage(4, 5)))
                metered = event(7, "panel_member_completed", ok=False, error=error, metered_dispatch=True)
                self.assertEqual(usage([*events, metered]), usage(events))
                self.assertEqual(compute_run_limit_state(events)["usage"]["invocations"], 1)
                history = {"latest": Run(events, status="COMPLETED", finished_at=12)}
                self.assertEqual(recommend(history).limits["invocations"], Limit(6, 10))
                for i, count in enumerate([6, 6, 6, 9, 6, 6, 6, 6, 6, 5, 10]):
                    calls = [event(n + 1, "role_invoked", role="worker") for n in range(count)]
                    history[str(i)] = Run(calls, status="COMPLETED", finished_at=11 - i)
                self.assertEqual(recommend(history).limits["invocations"], Limit(8, 12))
        for unknown in ("error (exit 1): HTTP 503", "error (exit 401): HTTP 503", "other: HTTP 401",
                        "error (exit 1): HTTP request failed: connection reset",
                        "error (exit 1): HTTP request failed: Remote end closed connection without response",
                        "error (exit 1): HTTP request failed: IncompleteRead(unknown)",
                        "error (exit 1): Could not write output file: readonly"):
            sample = usage([event(1, "panel_member_completed", ok=False, error=unknown)])
            self.assertEqual((sample.invocations, sample.coverage), (0, Coverage(0, 1)))

    def test_panel_dispatch_is_not_counted_twice_or_left_pending(self):
        events = []
        for i, kind in enumerate(("panel_member_completed", "panel_synthesized")):
            start = event(3 * i + 1, "role_invoked", call_id=str(i), role="panel")
            events.extend([start, receipt(start, cost_usd=1, status="ok"),
                           event(3 * i + 3, kind, metered_dispatch=True, ok=True, succeeded_count=1, cost_usd=1)])
        events.append(event(7, "panel_member_completed", ok=False, tokens_in=0, cost_usd=None, error="missing template"))
        events.append(event(8, "panel_member_completed", ok=False, tokens_in=20, cost_usd=1, error="timeout"))
        settled = []
        total = lineage_usage([Run(events)], settled=settled)
        self.assertEqual(total.invocations, 3)
        self.assertEqual(len(settled), total.invocations)
        self.assertEqual(total.reported_cost_usd, 3)
        self.assertEqual(total.coverage, Coverage(3, 3))

    def test_legacy_panel_coverage_excludes_only_proven_non_starts(self):
        events = [
            event(1, "panel_member_completed", ok=True, cost_usd=1),
            event(2, "panel_member_completed", ok=True, cost_usd=0),
            event(3, "panel_member_completed", ok=False, tokens_in=0, tokens_out=0, cost_usd=None,
                  error="FileNotFoundError: Panel prompt template not found: absent.md"),
            event(4, "panel_synthesized", succeeded_count=2, cost_usd=1),
            event(5, "role_invoked", role="planner"),
            event(6, "role_completed", role="planner", cost_usd=1),
        ]
        self.assertEqual(usage(events), Usage(4, 0, 3, None, Coverage(4, 4)))
        history = {"old": Run(events, status="COMPLETED", finished_at=10)}
        self.assertEqual(recommend(history).coverage, Coverage(4, 4))
        self.assertEqual(compute_run_limit_state(events)["usage"], {
            "invocations": 1, "model_duration_sec": 0, "model_minutes": 0,
            "reported_cost_usd": 3, "unreported_cost_invocations": 1,
        })
        events.append(event(7, "panel_member_completed", ok=False, tokens_in=5, cost_usd=None, error="timeout"))
        self.assertEqual(usage(events), Usage(5, 0, 3, None, Coverage(4, 5)))
        events.append(event(8, "panel_member_completed", ok=False, cost_usd=0, error="read_only_violation"))
        self.assertEqual(usage(events), Usage(6, 0, 3, None, Coverage(5, 6)))
        events.append(event(9, "panel_member_completed", ok=False, error="unknown"))
        self.assertEqual(usage(events), Usage(6, 0, 3, None, Coverage(5, 7)))

    def test_legacy_missing_panel_provider_is_not_a_call_in_launch_snapshot(self):
        for error in ("RuntimeError: No configured provider for panel call panel_c (missing/model)",
                      "error (exit 127): CLI executable not found: demo (absent)",
                      "error (exit 2): Refusing to pass unsafe batch metacharacter or newline to 'demo.cmd'",
                      "error (exit -1): Provider 'demo' has an empty command template",
                      "error (exit 1): API key not configured (provider api_key_env is empty)",
                      "error (exit 1): API key not configured (env OPENAI_API_KEY or ~/.vibebaton/credentials.json)",
                      "error (exit 1): API key not configured (env CUSTOM_KEY or ~/.vibebaton/credentials.json)",
                      "error (exit 1): Provider base_url must be an http(s) URL"):
            with self.subTest(error=error):
                self._check_unstarted_panel_snapshot(error)

    def _check_unstarted_panel_snapshot(self, error):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = StateStore(root / "state.sqlite")
        rfc = root / "rfc.md"
        old = store.create_run(root, rfc, mode="panel", cfg=parse_config_dict({}))
        for member in ("a", "b"):
            store.log_event(old, "panel_member_completed", payload=dict(member_id=member, ok=True, cost_usd=1))
        store.log_event(old, "panel_member_completed", payload=dict(
            member_id="c", ok=False, tokens_in=0, tokens_out=0, cost_usd=None, error=error))
        store.log_event(old, "panel_synthesized", payload=dict(succeeded_count=2, cost_usd=1))
        store.log_event(old, "role_invoked", payload=dict(role="planner"))
        store.log_event(old, "role_completed", payload=dict(role="planner", cost_usd=1))
        store.update_run_status(old, RunStatus.COMPLETED)
        new = store.create_run(root, rfc, cfg=parse_config_dict({"unattended": {"enabled": True}}))
        snapshot = store.unattended_snapshot(new)
        self.assertEqual(snapshot.history_coverage, Coverage(4, 4))
        self.assertEqual(snapshot.warning.max_invocations, 5)
        self.assertEqual(snapshot.limits.max_invocations, 8)

    def test_cost_window_filters_before_selection(self):
        history = {}
        for i in range(20):
            payload = {} if i < 9 else {"cost_usd": i + 1}
            events = [event(1, "role_invoked"), event(2, "role_completed", **payload)]
            history[str(i)] = Run(events, status="COMPLETED", finished_at=100 - i)
        result = recommend(history)
        self.assertEqual(result.coverage, Coverage(11, 20))
        self.assertEqual(result.limits["reported_cost_usd"], (21, 34))
        self.assertEqual(result.limits["reworks"], (18, None))

    def test_only_settled_calls_enter_coverage(self):
        self.assertIsNone(usage([writer(1)]).coverage.rate)
        events = [writer(1), event(2, "panel_member_completed", cost_usd=1.25),
                  event(3, "panel_synthesized"), event(4, "panel_member_completed", metered_dispatch=True)]
        self.assertEqual(usage(events), Usage(1, 0, Decimal("1.25"), 0, Coverage(1, 2)))

    def test_duration_at_exact_minute_and_one_millisecond_over(self):
        events = []
        for i in range(1, 101, 2):
            events.extend([event(i, "role_invoked"), event(i + 1, "role_completed", duration_sec=1.2)])
        history = {"r": Run(events, status="COMPLETED", finished_at=1)}
        self.assertEqual(usage(events).model_minutes, 1)
        self.assertEqual(recommend(history).limits["model_minutes"], (1, 2))
        events.extend([event(101, "role_invoked"), event(102, "role_completed", duration_sec=0.001)])
        self.assertEqual(recommend(history).limits["model_minutes"], (2, 3))


class LegacyPanelCliTests(unittest.IsolatedAsyncioTestCase):
    async def test_ordinary_panel_serializes_startup_refusals_and_response_failures(self):
        self.enterContext(patch.object(cli_runner, "resolve_cli_binary", return_value=None))
        start = self.enterContext(patch.object(cli_runner, "_start_cli_process"))
        self.enterContext(patch.object(http_provider, "resolve_http_api_key", return_value="offline-key"))
        send = self.enterContext(patch("urllib.request.urlopen"))
        cfg = parse_config_dict({})

        async def invoke(*, artifact_key, prompt, cwd, **kwargs):
            if artifact_key != "panel_c":
                return cli_runner.CLIResult("ok", 0, "offline", "", 0, [], cost_usd=1)
            if isinstance(failure, (ValueError, OSError)) and not isinstance(failure, ConnectionResetError):
                start.side_effect = failure
                return await cli_runner.run_provider_cli(
                    ProviderConfig("demo", command=["demo"]), model="demo/model", prompt=prompt, workdir=cwd,
                    prompt_file=cwd / "prompt", output_file=cwd / "out")
            send.side_effect = failure if isinstance(failure, OSError) else None
            send.return_value = failure
            return await http_provider.run_http_provider(
                ProviderConfig("demo", type="http"), model="demo", prompt=prompt, effort=None, cwd=cwd,
                output_file=None, credentials_path=cwd / "offline.json")

        def chunked(body):
            wire = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + body
            response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda mode: io.BytesIO(wire)))
            response.url = "http://127.0.0.1/offline"
            response.begin()
            return response

        oversized = io.BytesIO(b"x" * (http_provider._MAX_RESPONSE_BYTES + 1))
        oversized.headers = {}
        redirected = io.BytesIO()
        redirected.geturl = lambda: "file:///unsupported"
        for failure, count, completed in (
            (ValueError("embedded null byte"), 4, 4), (ValueError("embedded null character"), 4, 4),
            (ValueError("illegal environment variable name"), 4, 4), (ValueError("unknown"), 4, 5),
            (OSError(errno.ENOEXEC, "Exec format error", "demo"), 4, 4),
            (OSError("[WinError 193] %1 is not a valid Win32 application."), 4, 4),
            (OSError("[WinError 216] Image machine type mismatch."), 4, 4),
            (OSError("[WinError 740] The requested operation requires elevation."), 4, 4),
            (OSError(errno.EIO, "Input/output error", "demo"), 4, 5),
            (chunked(b"3\r\nabc\r\n5\r\nxx"), 5, 5), (chunked(b""), 5, 5),
            (chunked(b"f" * (http.client._MAXLINE + 1)), 5, 5),
            (oversized, 5, 5), (redirected, 5, 5), (ConnectionResetError("connection reset"), 4, 5),
        ):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                store = StateStore(root / "state.sqlite")
                old = store.create_run(root, root / "rfc.md", mode="panel", cfg=cfg)
                team = panel.PanelSettings(enabled=True, members=[
                    panel.PanelMemberConfig(name, "p", "demo", "model") for name in "abc"])
                await panel.run_panel_phase(cfg=cfg, settings=team, store=store, run_id=old,
                                            repo_path=root, rfc_text="offline", invoke_provider=invoke, run_dir=root)
                store.log_event(old, "role_invoked", payload=dict(role="planner"))
                store.log_event(old, "role_completed", payload=dict(role="planner", cost_usd=1))
                store.update_run_status(old, RunStatus.COMPLETED)
                sample = usage(store.get_events(old, limit=-1))
                self.assertEqual((sample.invocations, sample.reported_cost_usd, sample.coverage),
                                 (count, 4, Coverage(4, completed)))
                new = store.create_run(root, root / "rfc.md", cfg=parse_config_dict({"unattended": {"enabled": True}}))
                marker = store.unattended_snapshot(new)
                self.assertEqual(marker.history_coverage, Coverage(4, completed))
                self.assertEqual((marker.warning.max_invocations, marker.limits.max_invocations),
                                 (6, 10) if count == 5 else (5, 8))
        self.assertEqual((start.await_count, send.call_count), (9, 6))

    async def test_cli_receipts_before_and_after_launch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cli_runner, "resolve_cli_binary", return_value=None))
        start = self.enterContext(patch.object(cli_runner, "_start_cli_process"))

        async def invoke(command, model="demo/model"):
            result = await cli_runner.run_provider_cli(
                ProviderConfig("demo", command=command), model=model, prompt="offline", workdir=root,
                prompt_file=root / "prompt", output_file=root / "out", recover_startup_errors=True)
            error = panel._failure_reason(result)
            return usage([event(1, "panel_member_completed", ok=False, error=error, **panel._usage(result))])

        skipped = Usage(0, 0, None, None, Coverage(0, 0))
        with patch.object(cli_runner, "sys", SimpleNamespace(platform="win32")):
            for arg in ("x&y", 'x"y', "x(y)"):
                self.assertEqual(await invoke(["demo.cmd", arg]), skipped)
        self.assertEqual(await invoke([]), skipped)
        for model in ("demo/bad name", "demo/m@", "demo/m@high+!", "demo/m@high+fast"):
            self.assertEqual(await invoke(["demo"], model), skipped)
        with patch("vibebaton.model_catalog.dsh_patch_efforts_for_command", return_value={"demo/m": ["high"]}):
            self.assertEqual(await invoke(["demo"], "demo/m@other"), skipped)
        start.assert_not_awaited()
        for exc in (FileNotFoundError(), PermissionError(), ValueError("embedded null byte"), OSError(errno.E2BIG, "long")):
            start.side_effect = exc
            self.assertEqual(await invoke(["demo"]), skipped)
        start.side_effect = None
        for message in (b"401 unauthorized", b"429 rate limit", b"generic failure"):
            stream = asyncio.StreamReader()
            stream.feed_data(message)
            stream.feed_eof()
            start.return_value = (SimpleNamespace(stdin=None, stdout=None, stderr=stream, returncode=1,
                                                  wait=AsyncMock(return_value=1)), None)
            self.assertEqual(await invoke(["demo"]), Usage(1, 0, None, None, Coverage(0, 1)))


class RecommendationTests(unittest.TestCase):
    def test_fixed_sample_counts(self):
        samples = [Sample(100 - i, str(i), 10 + i) for i in range(20)]
        for n, expected in ((0, (80, None)), (1, (12, 20)), (4, (16, 26)), (5, (17, 28)),
                            (10, (21, 34)), (11, (21, 34)), (12, (22, 36)), (20, (22, 36))):
            with self.subTest(n=n):
                self.assertEqual(recommend_limit(samples[:n][::-1], 80), expected)

    def test_cap_floor_and_ties(self):
        for values, expected in (
            ([50, 3, 3, 3], (60, 100)), ([50, 3, 3, 3, 3], (8, 12)),
            ([50, 2, 3, 4, 5, 6], (11, 18)),
            ([0], (1, 2)), ([7] * 12, (9, 14)),
            ([100, 1, 60, 60, 60, 60, 60, 60, 60, 100, 1, 60], (120, 200)),
            ([1, 60, 60, 60, 90, 60, 60, 60, 60, 60, 1, 100], (72, 120)),
            ([Decimal("2.500001")], (4, 6)),
        ):
            with self.subTest(values=values):
                samples = [Sample(-i, str(i), v) for i, v in enumerate(values)]
                self.assertEqual(recommend_limit(samples, 80), expected)
        tied = [Sample(1, f"r{i:02}", v) for i, v in enumerate([100] + [60] * 10 + [100])]
        self.assertEqual(recommend_limit(tied[::-1], 80), (72, 120))

    def test_both_extremes_tied_at_same_finish_time(self):
        # 先删 r00、再删 r01，90 重排到 i=5。误删 r10 会得到 60，误删 r11 会得到 100。
        values = [100, 1, 60, 60, 60, 60, 60, 90, 60, 60, 1, 100]
        samples = [Sample(1, f"r{i:02}", value) for i, value in enumerate(values)]
        for order in (samples, samples[::-1], samples[::2] + samples[1::2]):
            self.assertEqual(recommend_limit(order, 80), Limit(108, 180))


class ProjectHistoryTests(unittest.TestCase):
    def test_project_history_uses_join_query_and_preserves_exclude_and_order(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        other_repo = root / "other_repo"
        empty_repo = root / "empty_repo"
        for d in (repo, other_repo, empty_repo):
            d.mkdir()
        rfc = root / "rfc.md"
        rfc.write_text("# Test", encoding="utf-8")
        store = StateStore(root / "state.sqlite")

        run_ids = [f"run-{i:02d}" for i in range(12)]
        for i, rid in enumerate(run_ids):
            store.create_run(repo, rfc, run_id=rid)
            if i > 0:
                store.log_event(rid, "role_invoked", payload={"call_id": f"c{i}", "seq": 1})
                store.log_event(rid, "quota_rate_limited", payload={"ignored": True})
                store.log_event(rid, "role_completed", payload={"call_id": f"c{i}", "seq": 2, "status": "ok"})
            if i == 3:
                store.log_event(rid, "unattended_abnormal", payload={"abnormal": True})
            elif i == 4:
                store.log_event(rid, "unattended_abnormal", payload={"abnormal": True})
                store.log_event(rid, "unattended_abnormal", payload={"abnormal": False})
            if i % 2 == 0:
                store.update_run_status(rid, RunStatus.COMPLETED)
        # Other repo runs must not leak into repo history.
        for j in range(2):
            other_id = f"other-{j}"
            store.create_run(other_repo, rfc, run_id=other_id)
            store.log_event(other_id, "role_invoked", payload={"call_id": f"o{j}"})

        with store._connect() as conn:
            queries: list[str] = []
            conn.set_trace_callback(queries.append)

            all_default = project_history(conn, repo)
            self.assertEqual(len(queries), 2, f"Expected 2 SQL queries, got {len(queries)}: {queries}")

            queries.clear()
            all_none = project_history(conn, repo, exclude=None)
            self.assertEqual(len(queries), 2)
            self.assertEqual(all_none, all_default)

            queries.clear()
            excluded = project_history(conn, repo, exclude="run-05")
            self.assertEqual(len(queries), 2)

            queries.clear()
            empty = project_history(conn, empty_repo)
            self.assertEqual(empty, {})
            self.assertEqual(len(queries), 1)
            conn.set_trace_callback(None)

        self.assertEqual(list(all_default.keys()), run_ids)
        self.assertEqual(list(excluded.keys()), [rid for rid in run_ids if rid != "run-05"])
        for rid, rec in excluded.items():
            self.assertEqual(rec, all_default[rid])

        self.assertTrue(all_default["run-03"].abnormal)
        self.assertFalse(all_default["run-04"].abnormal)
        self.assertFalse(all_default["run-00"].abnormal)
        for i, rid in enumerate(run_ids):
            events = all_default[rid].events
            self.assertEqual([e["id"] for e in events], sorted(e["id"] for e in events))
            self.assertTrue(all(set(e.keys()) == {"id", "kind", "payload_json"} for e in events))
            kinds = [e["kind"] for e in events]
            self.assertNotIn("quota_rate_limited", kinds)
            if i == 0:
                self.assertEqual(kinds, ["run_created"])
            elif i == 3:
                self.assertEqual(kinds, ["run_created", "role_invoked", "role_completed", "unattended_abnormal"])
            elif i == 4:
                self.assertEqual(
                    kinds,
                    ["run_created", "role_invoked", "role_completed", "unattended_abnormal", "unattended_abnormal"],
                )
            else:
                self.assertEqual(kinds, ["run_created", "role_invoked", "role_completed"])
