"""Phase 33 AC09、AC14：诊断与追问的真实入口接入整期预占和结算，使用离线提供方。"""
import asyncio
import errno
import json
import sqlite3
import sys
import time
import unittest
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.lineage_fixtures import LineageFixture
from tests.test_failure_diagnosis import LINEUP, ready_probe, verdict
from vibebaton import diagnosis, web_diagnosis
from vibebaton.cli_runner import CLIResult, run_provider_cli
from vibebaton.config import HotReloadConfig
from vibebaton.db import ActiveRunError, RunTerminalError, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.notifier import AttentionNotifier, NotificationResult, should_notify
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunStatus
from vibebaton.unattended import PhaseLimits
from vibebaton.web_server import _LineageError


HTTP_REFUSALS = ("absent", "invalid", "ambiguous", "zero", "refusal")
RESPONSES_MODEL = "gpt-6.1-sol"
HTTP_TEXT = ("text", "split_json", "split_report")
HTTP_LOCAL_ERRORS = ("key", "path", "header")


def cancelled_cli(stdout, **settings):
    """Cancel the caller only once its real CLI pipe delivered the supplied bytes."""
    output = stdout.encode()
    script = (f"import sys,time; sys.stdin.read(); sys.stdout.buffer.write({output!r}); "
              "sys.stdout.flush(); time.sleep(5)")

    async def execute(provider, **kwargs):
        task = asyncio.current_task()
        received = bytearray()

        def cancel(chunk):
            received.extend(chunk)
            if received == output:
                task.cancel("after stdout")

        cli = replace(provider, command=[sys.executable, "-I", "-c", script], **settings)
        return await run_provider_cli(cli, **kwargs, on_stdout_chunk=cancel)

    return execute


async def unreadable_cli_output(provider, **kwargs):
    from tests.test_cli_usage_billing import _python_cli

    command = _python_cli(
        '{"type":"result","subtype":"success","result":"done","usage":{"input_tokens":12},"total_cost_usd":2.5}',
        str(kwargs["output_file"]), "--output-format", "json", setup="Path(sys.argv[1]).mkdir()",
    )
    return await run_provider_cli(replace(provider, command=command), **kwargs)


@contextmanager
def rejected_http(case, store, rid, provider, purpose, scenario):
    """Exercise request construction without permitting a connection, including via a proxy."""
    import http.client as client
    import urllib.request as request

    base = "https://example.invalid/" + ("路径" if scenario == "path" else "v1")
    key = "offline-key\n" if scenario == "key" else "offline-key"
    headers = {"X-Offline": "bad\nvalue"} if scenario == "header" else {}
    events = store.get_events(rid, limit=-1)
    with (
        patch.multiple(provider, type="http", base_url=base, headers=headers, api_key_env="VB_TEST_HTTP_KEY"),
        patch.dict("os.environ", VB_TEST_HTTP_KEY=key),
        patch.object(request, "_opener", request.build_opener(request.ProxyHandler({}))),
        patch.object(client.HTTPConnection, "send", side_effect=AssertionError("unexpected send")) as send,
        patch.object(client.HTTPConnection, "connect", side_effect=AssertionError("unexpected HTTP")) as http,
        patch.object(client.HTTPSConnection, "connect", side_effect=AssertionError("unexpected HTTPS")) as https,
    ):
        yield
    send.assert_not_called()
    http.assert_not_called()
    https.assert_not_called()
    after = store.get_events(rid, limit=-1)
    delta = after[len(events):]
    case.assertFalse(any(e["kind"] == "limit_reached" for e in delta))
    case.assertNotEqual(store.get_run(rid)["status"], "PAUSED")
    call, result = [json.loads(e["payload_json"]) for e in delta if e["kind"] in ("role_invoked", "role_completed")]
    case.assertEqual(result["status"], "error")
    if not purpose:
        case.assertNotIn("call_id", call)
        case.assertFalse({"call_id", "failure_kind"}.intersection(result))
        return
    case.assertEqual((call["purpose"], call["call_id"]), (purpose, result["call_id"]))
    case.assertEqual(result["failure_kind"], "template_error")
    state = compute_run_limit_state(after)
    case.assertEqual((state["pending"], state["hits"]), (0, []))
    case.assertEqual(state["usage"], compute_run_limit_state(events)["usage"])


def response_parts(scenario):
    text = verdict()
    if scenario == "text":
        return [text]
    boundary = text.index('"category"') + 4 if scenario == "split_json" else text.index("```json")
    return [text[:boundary], text[boundary:]]


def _responses_body(scenario):
    if scenario == "missing":
        return {"output": []}
    if scenario == "refusal":
        parts = [{"type": "refusal", "refusal": "Request declined"}]
    else:
        parts = [{"type": "output_text", "text": text} for text in response_parts(scenario)]
    return {"status": "completed", "output": [
        {"type": "message", "role": "assistant", "status": "completed", "content": [part]}
        for part in parts
    ]}


@contextmanager
def http_transport(case, provider, scenario, protocol):
    """Exercise the real parser and pricing, replacing only the network hop."""
    from vibebaton import http_provider

    base, model = "https://example.invalid/v1", "test"
    if protocol == "chat/completions":
        message = {"role": "assistant"}
        choice = {"message": message}
        if scenario == "text":
            message["content"] = verdict()
        elif scenario != "missing":
            message.update(content=None, refusal="Request declined")
            choice["finish_reason"] = "content_filter"
        body = {"choices": [choice]}
        usage = {"prompt_tokens": 400000, "completion_tokens": 50000}
    else:
        usage = {"input_tokens": 400000, "output_tokens": 50000}
        if protocol == "messages":
            base, body = "https://api.anthropic.com/v1", {"content": []}
        else:
            base, model = "https://opencode.ai/inference/go", RESPONSES_MODEL
            body = _responses_body(scenario)
    if scenario == "invalid":
        usage["prompt_tokens"] = -1
    elif scenario == "zero":
        usage = dict.fromkeys(usage, 0)
    if scenario != "absent":
        body["usage"] = usage
    raw = json.dumps(body).encode()
    if scenario == "ambiguous":
        raw = b'{"usage": {},' + raw[1:]
    rates = {"input_per_1m": 5, "output_per_1m": 10}
    with (
        patch.multiple(provider, type="http", base_url=base, api_key_env="VB_TEST_HTTP_KEY",
                       model_pricing={model: rates}),
        patch.dict("os.environ", VB_TEST_HTTP_KEY="offline-key"),
        patch.object(http_provider, "_post_chat_completions_with_headers", return_value=(200, {}, raw)) as send,
    ):
        yield model
    send.assert_called_once()
    case.assertTrue(send.call_args.args[0].endswith("/" + protocol))
    if protocol == "responses":
        case.assertEqual(send.call_args.args[0], "https://opencode.ai/inference/go/openai/v1/responses")
        case.assertEqual(json.loads(send.call_args.args[1])["model"], RESPONSES_MODEL)


@contextmanager
def http_reply(case, store, rid, provider, purpose, scenario, protocol="chat/completions"):
    events = store.get_events(rid, limit=-1)
    with http_transport(case, provider, scenario, protocol) as model:
        yield model
    after = store.get_events(rid, limit=-1)
    call, receipt = [json.loads(e["payload_json"]) for e in after[len(events):]
                     if e["kind"] in ("role_invoked", "role_completed")]
    case.assertEqual(receipt["status"], "ok" if scenario in HTTP_TEXT else "error")
    if not purpose:
        case.assertNotIn("call_id", call)
        case.assertFalse({"call_id", "cost_usd", "prompt_tokens", "completion_tokens"}.intersection(receipt))
        case.assertNotEqual(store.get_run(rid)["status"], "PAUSED")
        return
    case.assertEqual(call["purpose"], purpose)
    case.assertEqual(receipt["call_id"], call["call_id"])
    case.assertEqual(receipt["exit_code"], 0 if scenario in HTTP_TEXT else 200)
    cost = 2.5 if scenario in (*HTTP_TEXT, "missing", "refusal") else {"zero": 0}.get(scenario)
    case.assertEqual(receipt.get("cost_usd"), cost)
    case.assertEqual((receipt.get("prompt_tokens", 0), receipt.get("completion_tokens", 0)),
                     (400000, 50000) if cost else (0, 0))
    before = compute_run_limit_state(events)["usage"]
    state = compute_run_limit_state(after)
    usage = state["usage"]
    case.assertEqual((state["pending"], usage["invocations"]), (0, before["invocations"] + 1))
    case.assertEqual(usage["reported_cost_usd"], cost)
    case.assertEqual(usage["coverage"]["completed"], before["coverage"]["completed"] + 1)
    case.assertEqual(usage["coverage"]["reported"], before["coverage"]["reported"] + int(cost is not None))
    case.assertEqual(state["hits"], ["max_reported_cost_usd"] if cost else [])
    case.assertEqual(store.get_run(rid)["status"] == "PAUSED", cost == 2.5)


@contextmanager
def http_output_failure(case, store, rid, provider, purpose, operation, cost):
    """Only the offline HTTP hop and the local output operation are replaced."""
    from vibebaton import http_provider

    def state():
        return compute_run_limit_state(store.get_events(rid, limit=-1))

    def respond(*args):
        time.sleep(0.01)  # Make the real transport duration measurable after millisecond rounding.
        return 200, {}, json.dumps({
            "choices": [{"message": {"content": verdict()}}],
            "usage": {"prompt_tokens": 400000, "completion_tokens": 50000},
        }).encode()

    original = getattr(Path, operation)
    denied = []

    def deny_output(path, *args, **kwargs):
        output = (path.name == "out" or path.name.startswith("vibebaton-chat-")) if operation == "mkdir" else (
            path.name == "out.json" or path.parent.name == "out")
        if send.called and output:
            denied.append(path)
            raise PermissionError("read-only output")
        return original(path, *args, **kwargs)

    # An incomplete explicit rate disables fallback to any user price table.
    rates = {} if cost is None else dict(input_per_1m=5 if cost else 0, output_per_1m=10 if cost else 0)
    before = state()["usage"] if purpose else None
    offset = len(store.get_events(rid, limit=-1))
    with (
        patch.multiple(provider, type="http", base_url="https://example.invalid/v1",
                       api_key_env="VB_TEST_HTTP_KEY", model_pricing={"test": rates}),
        patch.dict("os.environ", VB_TEST_HTTP_KEY="offline-key"),
        patch.object(http_provider, "_post_chat_completions_with_headers", side_effect=respond) as send,
        patch.object(Path, operation, deny_output),
    ):
        yield
    send.assert_called_once()
    case.assertEqual(len(denied), 1)
    events = store.get_events(rid, limit=-1)[offset:]
    call, receipt = [json.loads(e["payload_json"]) for e in events if e["kind"] in ("role_invoked", "role_completed")]
    case.assertEqual((receipt["status"], receipt["exit_code"]), ("error", 200))
    if not purpose:
        case.assertNotIn("call_id", call)
        case.assertFalse({"cost_usd", "prompt_tokens", "completion_tokens"}.intersection(receipt))
        return
    case.assertEqual(call["purpose"], purpose)
    case.assertEqual(receipt["call_id"], call["call_id"])
    case.assertEqual((receipt["prompt_tokens"], receipt["completion_tokens"]), (400000, 50000))
    case.assertEqual(receipt.get("cost_usd"), cost)
    case.assertGreater(receipt["duration_sec"], 0)
    after = state()
    usage = after["usage"]
    case.assertEqual((after["pending"], usage["invocations"]), (0, before["invocations"] + 1))
    case.assertAlmostEqual(usage["model_duration_sec"], before["model_duration_sec"] + receipt["duration_sec"])
    case.assertEqual(usage["reported_cost_usd"], cost)
    case.assertEqual(usage["coverage"]["completed"], before["coverage"]["completed"] + 1)
    case.assertEqual(usage["coverage"]["reported"], before["coverage"]["reported"] + int(cost is not None))
    case.assertEqual(after["hits"], ["max_reported_cost_usd"] if cost else [])
    case.assertEqual(store.get_run(rid)["status"] == "PAUSED", cost == 2.5)


class _DiagnosisCase(unittest.TestCase):
    def setUp(self):
        fixture = self.enterContext(LineageFixture())
        self.fixture = fixture
        self.repo = fixture.repo.resolve()
        self.store = fixture.open_db()
        config = fixture.root / "config.json"
        config.write_text(json.dumps({
            **LINEUP, "unattended": {"enabled": True}, "diagnosis": {"model": "codex_sub:test"},
        }), encoding="utf-8")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(config), self.store)
        self.enterContext(patch("vibebaton.engine.should_notify", return_value=False))
        self.cfg = self.engine.cfg
        self.cli = AsyncMock(return_value=CLIResult("ok", 0, verdict(), "", 2, []))
        self.enterContext(patch("vibebaton.credentials.probe_role_or_provider", ready_probe))
        self.enterContext(patch("vibebaton.engine.run_provider_cli", self.cli))
        self.enterContext(patch("vibebaton.cli_runner.run_provider_cli", self.cli))

    def diagnose(self, calls=5, cost=0):
        self.run_id = self.engine.create_run(self.repo / "README.md")
        self.store.update_phase_limits(self.run_id, PhaseLimits(calls, 0, cost, 0))
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        asyncio.run(self.engine._after_run_failed(self.run_id))

    def payloads(self, kind):
        return [json.loads(e["payload_json"]) for e in self.store.get_events(self.run_id, limit=-1)
                if e["kind"] == kind]

    def usage(self):
        return compute_run_limit_state(self.store.get_events(self.run_id, limit=-1))["usage"]

    def status(self):
        return self.store.get_run(self.run_id)["status"]

    def chat(self, diagnosis_id="diagnosis_1"):
        return web_diagnosis.post_diagnosis_chat(
            self.store, self.cfg, self.run_id, dict(diagnosis_id=diagnosis_id, message="Why?", locale="en"),
            credentials_path=self.repo / "missing",
        )

    def manual(self):
        return asyncio.run(diagnosis.run_failure_diagnosis(
            self.store, self.cfg, self.repo, self.run_id, trigger="manual", target=None,
            locale="en", expression_style=None,
        ))

    def _approve(self, token, guard=None):
        from vibebaton.web_server import _continue_lineage_approval

        run = self.store.get_run(self.run_id)
        return _continue_lineage_approval(
            self.repo, self.store, [run], run, [], self.repo / ".baton/worktrees", 0, None, token,
            note="Approved", base_head=run["start_sha"], result_sha=run["result_sha"],
            commit_guard=guard if guard is not None else nullcontext(),
        )


class LegacyPendingApprovalTests(_DiagnosisCase):
    """A pre-epoch diagnostic reservation may outlive the executor that started it."""

    def test_pending_diagnosis_then_low_cost(self):
        self._pending_approval("diagnosis", 0.5, during_commit=False)

    def test_pending_diagnosis_then_stop(self):
        self._pending_approval("diagnosis", 2.5, during_commit=True)

    def test_pending_chat_then_low_cost(self):
        self._pending_approval("diagnosis_chat", 0.5, during_commit=True)

    def test_pending_chat_then_stop(self):
        self._pending_approval("diagnosis_chat", 2.5, during_commit=False)

    def _pending_approval(self, purpose, cost, *, during_commit):
        self.run_id = rid = self.engine.create_run(self.repo / "README.md")
        self.store.update_phase_limits(rid, PhaseLimits(20, 1, 1, 0))
        base = self.fixture.initial_sha
        self.fixture.git("checkout", self.engine.run_branch(rid))
        candidate = self.fixture.add_commit("candidate.txt", "approved only after settlement\n", "Candidate")
        self.fixture.git("checkout", "main")
        self.assertNotEqual(base, candidate)
        # No milestone ledger in this fixture. Keep the actual locks, Git refs and approval transaction.
        self.enterContext(patch.object(self.store, "_require_final_delivery"))
        self.assertTrue(self.store.mark_run_ready(rid, candidate, "Review this candidate"))
        other = StateStore(self.store.db_path, workspace=self.repo)
        call = dict(call_id="legacy", purpose=purpose, role=diagnosis.ROLE, provider="codex_sub",
                    model="test", artifact_key="legacy")

        def reserve():
            # Older versions did not record failure_epoch, but already held a separate dispatch lock.
            other.log_event(rid, "role_invoked", actor=f"{diagnosis.ROLE}:test", payload=call)

        @contextmanager
        def before_commit():
            if during_commit:
                reserve()
            yield

        def not_merged():
            self.assertEqual(self.fixture.git("rev-parse", "refs/heads/main"), base)
            self.assertFalse(self.payloads("final_gate_approved"))

        token = self.store.claim_run_execution(rid)
        try:
            if not during_commit:
                reserve()
            with self.assertRaises((ActiveRunError, _LineageError)):
                self._approve(token, before_commit())
        finally:
            self.store.release_run_execution(rid, token)
        not_merged()
        self.assertEqual(self.status(), RunStatus.READY_FOR_FINAL_GATE)
        state = compute_run_limit_state(self.store.get_events(rid, limit=-1))
        self.assertEqual((state["pending"], state["hits"]), (1, []))
        self.assertFalse(self.payloads("role_completed"))
        self.assertFalse(self.store.has_run_executor(rid))
        with other._connect() as conn:
            locks = conn.execute("SELECT call_id FROM diagnosis_dispatch_locks WHERE run_id=?", (rid,))
            self.assertEqual([r[0] for r in locks], ["legacy"])

        over = cost > 1
        long_call = over and purpose == "diagnosis_chat"
        receipt = CLIResult("ok", 0, "reply", "", 120 if long_call else 2, [], cost_usd=cost)
        diagnosis._settle(other, rid, self.cfg.providers["codex_sub"], "test", call, receipt)
        state = compute_run_limit_state(self.store.get_events(rid, limit=-1))
        self.assertEqual((state["pending"], state["usage"]["reported_cost_usd"]), (0, cost))
        self.assertEqual([p["call_id"] for p in self.payloads("role_completed")], ["legacy"])
        self.assertEqual(len(self.payloads("limit_reached")), int(over))
        with other._connect() as conn:
            self.assertIsNone(conn.execute(
                "SELECT call_id FROM diagnosis_dispatch_locks WHERE run_id=?", (rid,),
            ).fetchone())
        if over:
            self.assertEqual(self.status(), RunStatus.PAUSED)
            self.assertEqual(state["limit_pause"]["previous_status"], RunStatus.READY_FOR_FINAL_GATE)
            expected = ["max_reported_cost_usd"]
            partials = [PhaseLimits(20, 3, 1, 0)]
            if long_call:
                expected.append("max_model_minutes")
                partials.append(PhaseLimits(20, 1, 3, 0))
            self.assertCountEqual(state["hits"], expected)
            for partial in partials:
                with self.assertRaises(ValueError):
                    self.store.update_phase_limits(rid, partial)
                self.assertEqual(self.status(), RunStatus.PAUSED)
            not_merged()
            self.store.update_phase_limits(rid, PhaseLimits(20, 3, 3, 0))
        self.assertEqual(self.status(), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.store.get_run(rid)["result_sha"], candidate)
        self.assertEqual(self.store.get_run(rid)["summary"], "Review this candidate")
        self.assertFalse(self.store.has_run_executor(rid))
        not_merged()
        token = self.store.claim_run_execution(rid)
        try:
            self.assertEqual(self._approve(token)["merged_commit"], candidate)
        finally:
            self.store.release_run_execution(rid, token)
        self.assertEqual(self.status(), RunStatus.COMPLETED)
        self.assertEqual(self.fixture.git("rev-parse", "refs/heads/main"), candidate)
        self.assertEqual([p["merged_commit"] for p in self.payloads("final_gate_approved")], [candidate])


class DelayedDiagnosisTests(_DiagnosisCase):
    """Exercise retry and archive races between the initial failure check and the actual reservation."""

    @contextmanager
    def _during_selection(self, intervene):
        self.run_id = rid = self.engine.create_run(self.repo / "README.md")
        self.store.update_run_status(rid, RunStatus.FAILED)
        other, pick = self.fixture.open_db(), diagnosis.pick_diagnosis_target

        def delayed(*args, **kwargs):
            target = pick(*args, **kwargs)
            intervene(other, rid, target)
            return target

        with patch.object(diagnosis, "pick_diagnosis_target", delayed):
            yield rid

    def _post_diagnosis(self, queued, **choices):
        return web_diagnosis.post_run_diagnosis(
            self.store, self.cfg, self.run_id, {"locale": "en", **choices}, credentials_path=self.repo / "missing",
            provider_ready=lambda _: True, dispatch=queued.append,
        )

    def _start_auto(self, store, rid, target):
        return diagnosis.start_failure_diagnosis(store, self.cfg, self.repo, rid, trigger="auto",
                                                 target=target, locale="en")

    def test_manual_refused_if_auto_started_during_selection(self):
        queued = []
        with self._during_selection(self._start_auto), self.assertRaises(_LineageError) as caught:
            self._post_diagnosis(queued)
        self.assertEqual(caught.exception.code, "DIAGNOSIS_IN_PROGRESS")
        self.assertFalse(queued)
        self.assertEqual([e["trigger"] for e in self.payloads(diagnosis.STARTED)], ["auto"])

    def test_manual_gets_fresh_id_if_auto_finished_during_selection(self):
        def complete(store, rid, target):
            start = self._start_auto(store, rid, target)
            self.assertIsNotNone(asyncio.run(diagnosis.finish_failure_diagnosis(store, self.cfg, self.repo, start)))

        queued = []
        with self._during_selection(complete) as rid:
            self.assertEqual(self._post_diagnosis(queued)[0], 202)
        self.assertEqual((queued[0].diagnosis_id, queued[0].number), ("diagnosis_2", 2))
        self.assertEqual([d["status"] for d in diagnosis.list_diagnoses(self.store, rid)], ["completed", "running"])

    def _auto(self):
        return asyncio.run(diagnosis.auto_diagnose_failed_run(self.store, self.cfg, self.repo, self.run_id))

    def test_auto_losing_to_manual_does_not_consume_the_automatic_attempt(self):
        manual = []

        def start(store, rid, target):
            manual.append(diagnosis.start_failure_diagnosis(store, self.cfg, self.repo, rid, trigger="manual",
                                                             target=target, locale="en"))

        with self._during_selection(start):
            self.assertIsNone(self._auto())
        self.cli.assert_not_awaited()
        self.assertFalse(self.payloads(diagnosis.SKIPPED))
        self.assertIsNotNone(asyncio.run(diagnosis.finish_failure_diagnosis(self.store, self.cfg, self.repo, manual[0])))
        self.assertEqual(self._auto()["diagnosis_id"], "diagnosis_2")
        self.assertIsNone(self._auto())
        self.assertEqual(self.cli.await_count, 2)

    def test_concurrent_auto_already_finished_is_not_repeated(self):
        def finish(store, rid, target):
            first = self._start_auto(store, rid, target)
            store.log_event(rid, diagnosis.FAILED, payload={"diagnosis_id": first.diagnosis_id, "reason": "provider_error"})

        with self._during_selection(finish):
            self.assertIsNone(self._auto())
        self.cli.assert_not_awaited()
        self.assertEqual(len(self.payloads(diagnosis.STARTED)), 1)

    def test_auto_waiting_for_rfc_language_cannot_consume_the_next_failure(self):
        def retry(*_):
            self.store.retry_failed_run(self.run_id, resume_message="Human retry")
            if failed_again:
                self.store.update_run_status(self.run_id, RunStatus.FAILED)
            return "en"

        for failed_again in (False, True):
            with self.subTest(failed_again=failed_again):
                self.cli.reset_mock()
                self.run_id = self.engine.create_run(self.repo / "README.md")
                self.store.update_run_status(self.run_id, RunStatus.FAILED)
                with patch.object(diagnosis, "rfc_locale", retry):
                    self.assertIsNone(self._auto())
                self.cli.assert_not_awaited()
                self.assertFalse(self.payloads(diagnosis.STARTED) or self.payloads(diagnosis.SKIPPED))
                if not failed_again:
                    self.store.update_run_status(self.run_id, RunStatus.FAILED)
                self.assertEqual(self._auto()["failure_epoch"], 1)
                self.assertIsNone(self._auto())
                self.cli.assert_awaited_once()

    def test_manual_does_not_use_facts_from_a_previous_failure(self):
        for options in ({}, {"model": "codex_sub:test"}):
            with self.subTest(options=options), self._during_selection(lambda *_: self._finish_retry(RunStatus.FAILED)):
                self._assert_stale(**options)

    def test_retry_while_waiting_to_begin_manual_diagnosis(self):
        start = diagnosis.start_failure_diagnosis

        def delayed(*args, **kwargs):
            self._finish_retry(RunStatus.FAILED)
            return start(*args, **kwargs)

        with self._during_selection(lambda *_: None), patch.object(diagnosis, "start_failure_diagnosis", delayed):
            self._assert_stale()

    def _assert_stale(self, **options):
        queued = []
        with self.assertRaises(_LineageError) as caught:
            self._post_diagnosis(queued, **options)
        self.assertEqual(caught.exception.code, "DIAGNOSIS_STALE")
        self.assertFalse(self.payloads(diagnosis.STARTED))
        self.assertFalse(queued)

    def test_manual_rechecks_failed_status_after_selection(self):
        with self._during_selection(lambda store, rid, _: store.update_run_status(rid, RunStatus.PAUSED)):
            with self.assertRaises(_LineageError) as caught:
                self._post_diagnosis([])
        self.assertEqual(caught.exception.code, "RUN_NOT_FAILED")
        self.assertFalse(self.payloads(diagnosis.STARTED))

    def test_archive_during_auto_selection_prevents_start(self):
        with self._during_selection(lambda store, rid, _: store.archive_run(rid)) as rid:
            self.assertIsNone(self._auto())
        self.assertEqual(self.store.get_events(rid, limit=-1)[-1]["kind"], "run_archived")
        self.cli.assert_not_awaited()

    def _legacy_diagnosis(self):
        self.run_id = rid = self.store.create_run(self.repo, self.repo / "README.md")
        self.store.update_run_status(rid, RunStatus.FAILED)
        self.assertIsNotNone(self.manual())
        return rid

    def test_archive_before_legacy_diagnosis_and_chat_reservation(self):
        rid = self._legacy_diagnosis()
        other, reserve = self.fixture.open_db(), diagnosis._reserve
        prompt = diagnosis.run_directory(self.repo, rid) / "prompts" / "diagnosis_1_chat_1.md"
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text("Prior failed turn", encoding="utf-8")

        def delayed(*args, **kwargs):
            other.archive_run(rid)
            return reserve(*args, **kwargs)

        with patch.object(diagnosis, "_reserve", delayed):
            self.assertIsNone(self.manual())
            self.assertEqual(self.payloads(diagnosis.FAILED)[-1]["reason"], "diagnosis_stale")
            other.unarchive_run(rid)
            with self.assertRaisesRegex(RunTerminalError, "ARCHIVED"):
                self.chat()
        self.cli.assert_awaited_once()
        self.assertEqual(len(self.payloads("role_invoked")), 1)
        self.assertFalse(diagnosis.read_chat(self.repo, rid, "diagnosis_1"))
        self.assertEqual(prompt.read_text(encoding="utf-8"), "Prior failed turn")

    def test_chat_prompt_write_error_consumes_no_call(self):
        rid = self._legacy_diagnosis()
        events = self.store.get_events(rid, limit=-1)
        with patch.object(Path, "write_text", side_effect=PermissionError("local refusal")):
            with self.assertRaisesRegex(PermissionError, "local refusal"):
                self.chat()
        self.cli.assert_awaited_once()
        self.assertEqual(self.store.get_events(rid, limit=-1), events)

    def test_phase_reservations_still_block_archive_until_both_receipts_settle(self):
        other = self.fixture.open_db()

        def respond(*args, **kwargs):
            with self.assertRaises(ActiveRunError):
                other.archive_run(self.run_id)
            return replace(self.cli.return_value, cost_usd=0.25)

        self.cli.side_effect = respond
        self.diagnose()
        self.assertEqual(self.chat()[0], 200)
        other.archive_run(self.run_id)
        self.assertIsNone(self.manual())
        self.assertEqual(self.usage()["reported_cost_usd"], 0.5)
        self.assertEqual(self.cli.await_count, 2)
        self.assertEqual(self.store.get_events(self.run_id, limit=-1)[-1]["kind"], "run_archived")

    def test_auto_after_new_failure(self):
        self._late_call("auto", RunStatus.FAILED)

    def test_manual_after_new_failure(self):
        self._late_call("manual", RunStatus.FAILED)

    def test_chat_after_new_failure(self):
        self._late_call("chat", RunStatus.FAILED)

    def test_auto_after_final_approval(self):
        self._late_call("auto", RunStatus.COMPLETED)

    def test_manual_after_final_approval(self):
        self._late_call("manual", RunStatus.COMPLETED)

    def test_chat_after_final_approval(self):
        self._late_call("chat", RunStatus.COMPLETED)

    def test_manual_after_ready_for_final_gate(self):
        self._late_call("manual", RunStatus.READY_FOR_FINAL_GATE)

    def test_unmarked_auto_keeps_legacy_dispatch(self):
        self._late_call("auto", RunStatus.FAILED, marked=False)

    def test_unmarked_manual_keeps_legacy_dispatch(self):
        self._late_call("manual", RunStatus.FAILED, marked=False)

    def test_unmarked_chat_keeps_legacy_dispatch(self):
        self._late_call("chat", RunStatus.FAILED, marked=False)

    def _finish_retry(self, target):
        rid = self.run_id
        self.store.retry_failed_run(rid, resume_message="Human retry")
        if target == RunStatus.FAILED:
            self.store.update_run_status(rid, target, "Second failure")
            return
        sha = self.store.get_run(rid)["start_sha"]
        token = self.store.claim_run_execution(rid)
        try:
            # The isolated Git run has no milestones. Only the delivery proof is substituted.
            with patch.object(self.store, "_require_final_delivery"):
                self.assertTrue(self.store.mark_run_ready(rid, sha, "ready"))
            if target == RunStatus.COMPLETED:
                self._approve(token)
        finally:
            self.store.release_run_execution(rid, token)

    def _late_call(self, trigger, target, *, marked=True):
        if marked:
            self.run_id = self.engine.create_run(self.repo / "README.md")
            self.store.update_phase_limits(self.run_id, PhaseLimits(20, 0, 1, 0))
        else:
            self.run_id = self.store.create_run(self.repo, self.repo / "README.md")
        rid = self.run_id
        self.store.update_run_status(rid, RunStatus.FAILED)
        if trigger == "chat":
            asyncio.run(self.engine._after_run_failed(rid))
            self.cli.assert_awaited_once()
            self.cli.reset_mock()
        self.cli.return_value = replace(self.cli.return_value, cost_usd=2.5)
        events = self.store.get_events(rid, limit=-1)
        reserve = diagnosis._reserve
        reached = []

        def delayed(*args, **kwargs):
            self._finish_retry(target)
            reached.append(self.status())
            return reserve(*args, **kwargs)

        with patch.object(diagnosis, "_reserve", delayed):
            if trigger == "auto":
                asyncio.run(self.engine._after_run_failed(rid))
            elif trigger == "manual":
                result = self.manual()
                self.assertEqual(result is None, marked)
            elif marked:
                with self.assertRaises(_LineageError) as stale:
                    self.chat()
                self.assertEqual(stale.exception.code, "DIAGNOSIS_STALE")
            else:
                self.assertEqual(self.chat()[0], 200)

        self.assertEqual(reached, [target])
        self.assertEqual(self.status(), target)
        self.assertEqual(len(self.payloads("failure_retried")), 1)
        self.assertEqual(len(self.payloads("final_gate_approved")), int(target == RunStatus.COMPLETED))
        after = self.store.get_events(rid, limit=-1)
        calls = [e for e in after[len(events):] if e["kind"] in ("role_invoked", "role_completed")]
        if marked:
            self.cli.assert_not_awaited()
            self.assertEqual(calls, [])
            self.assertEqual(self.usage(), compute_run_limit_state(events)["usage"])
            self.assertEqual(compute_run_limit_state(after)["pending"], 0)
            self.assertFalse(self.payloads("limit_reached"))
            if trigger == "chat":
                self.assertFalse(diagnosis.read_chat(self.repo, rid, "diagnosis_1"))
                self.assertFalse(diagnosis._chat_lock(self.repo, rid, "diagnosis_1").locked())
            else:
                self.assertEqual(diagnosis.list_diagnoses(self.store, rid)[-1]["status"], "failed")
        else:
            self.cli.assert_awaited_once()
            self.assertEqual([e["kind"] for e in calls], ["role_invoked", "role_completed"])
            self.assertTrue(all("call_id" not in json.loads(e["payload_json"]) for e in calls))
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute(
                "SELECT call_id FROM diagnosis_dispatch_locks WHERE run_id=?", (rid,),
            ).fetchone())


class DiagnosisAttentionTests(_DiagnosisCase):
    def test_manual_warning_then_chat_stop_follow_preferences_and_do_not_repeat(self):
        self.run_id = self.engine.create_run(self.repo / "README.md")
        self.store.update_phase_limits(self.run_id, PhaseLimits(2, 0, 0, 0))
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        warning = self.store.unattended_snapshot(self.run_id).warning.max_reported_cost_usd
        self.cli.return_value = replace(self.cli.return_value, cost_usd=warning)
        self.enterContext(patch("vibebaton.engine.should_notify", should_notify))

        def overlapping_delivery(event, settings):
            # The daemon sees the same receipt before the manual sender has recorded its outcome.
            asyncio.run(self.engine._phase_attention(self.run_id, stopping=True))
            return NotificationResult(True, None, [])

        send = self.enterContext(patch.object(AttentionNotifier, "notify", side_effect=overlapping_delivery))
        self.assertIsNotNone(self.manual())
        self.assertEqual(send.call_count, 1)
        self.assertEqual(self.payloads("human_attention_required")[0]["category"], "limit_warning")
        self.cli.return_value = CLIResult("ok", 0, "Answer", "", 1, [])
        send.side_effect = OSError("offline")
        with self.assertLogs("vibebaton.engine", level="WARNING"):
            self.assertEqual(self.chat()[1]["reply"], "Answer")
        self.assertEqual(self.status(), "PAUSED")
        self.assertEqual(self.usage()["invocations"], 2)
        stop = send.call_args.args[0]
        self.assertIn("max_invocations", stop.message)
        self.assertTrue(stop.action_hint)
        asyncio.run(self.engine._phase_attention(self.run_id, stopping=True))
        self.assertEqual(send.call_count, 2)
        events = self.store.get_events(self.run_id, limit=-1)
        ids = [e["id"] for e in events if e["kind"] in ("limit_warning", "limit_reached")]
        self.assertEqual([p["limit_event_id"] for p in self.payloads("human_attention_required")], ids)
        self.assertEqual([p["limit_event_id"] for p in self.payloads("phase_attention_claimed")], ids)
        self.store.update_phase_limits(self.run_id, PhaseLimits(3, 0, 0, 0))
        self.cfg.notifications.on_paused = False
        self.chat()
        self.assertEqual(self.status(), "PAUSED")
        self.assertEqual(len(self.payloads("human_attention_required")), 3)
        self.assertEqual(send.call_count, 2)


class DiagnosisReceiptTests(_DiagnosisCase):
    def test_http_preflight_manual_diagnosis_refunds_only_slot(self):
        self.run_id = self.engine.create_run(self.repo / "README.md")
        self.store.update_phase_limits(self.run_id, PhaseLimits(1, 0, 0, 0))
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        self._rejected_http_then_retry("diagnosis")

    def test_http_preflight_chat_refunds_last_slot(self):
        self.diagnose(calls=2)  # The initial report already consumed one slot.
        self._rejected_http_then_retry("diagnosis_chat")

    def _rejected_http_then_retry(self, purpose):
        provider = self.cfg.providers["codex_sub"]
        manual = purpose == "diagnosis"
        for scenario in HTTP_LOCAL_ERRORS:
            with self.subTest(scenario=scenario), rejected_http(
                self, self.store, self.run_id, provider, purpose, scenario,
            ):
                if manual:
                    self.assertIsNone(self.manual())
                else:
                    self.assertEqual(self.chat()[0], 502)
        self.assertEqual(self.usage()["invocations"], 0 if manual else 1)
        self.assertEqual(self.usage()["coverage"]["completed"], 0 if manual else 1)
        with http_transport(self, provider, "text", "chat/completions"):
            if manual:
                self.assertIsNotNone(self.manual())
            else:
                self.assertEqual(self.chat()[0], 200)
        self.assertEqual(self.status(), "PAUSED")
        self.assertEqual(self.usage()["invocations"], 1 if manual else 2)

    def test_unmarked_http_preflight_diagnosis_and_chat_keep_legacy_receipts(self):
        self.run_id = self.store.create_run(self.repo, self.repo / "README.md")
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        asyncio.run(self.engine._after_run_failed(self.run_id))
        provider = self.cfg.providers["codex_sub"]
        with rejected_http(self, self.store, self.run_id, provider, None, "key"):
            self.assertEqual(self.chat()[0], 502)
        with rejected_http(self, self.store, self.run_id, provider, None, "path"):
            self.assertIsNone(self.manual())

    def test_http_diagnosis_refusals(self):
        self._http_replies("diagnosis", HTTP_REFUSALS)

    def test_http_diagnosis_missing_text(self):
        self._http_replies("diagnosis", ("missing",))

    def test_http_diagnosis_text(self):
        self._http_replies("diagnosis", ("text",))

    def test_http_chat_refusals(self):
        self._http_replies("diagnosis_chat", HTTP_REFUSALS)

    def test_http_chat_missing_text(self):
        self._http_replies("diagnosis_chat", ("missing",))

    def test_http_chat_text(self):
        self._http_replies("diagnosis_chat", ("text",))

    def test_http_diagnosis_responses_text(self):
        self._http_replies("diagnosis", ("text",), "responses")

    def test_http_diagnosis_responses_split_json(self):
        self._http_replies("diagnosis", ("split_json",), "responses")

    def test_http_diagnosis_responses_split_report(self):
        self._http_replies("diagnosis", ("split_report",), "responses")

    def test_http_diagnosis_responses_refusal(self):
        self._http_replies("diagnosis", ("refusal",), "responses")

    def test_http_diagnosis_responses_missing_text(self):
        self._http_replies("diagnosis", ("missing",), "responses")

    def test_http_chat_responses_text(self):
        self._http_replies("diagnosis_chat", ("text",), "responses")

    def test_http_chat_responses_split_json(self):
        self._http_replies("diagnosis_chat", ("split_json",), "responses")

    def test_http_chat_responses_refusal(self):
        self._http_replies("diagnosis_chat", ("refusal",), "responses")

    def test_http_chat_responses_missing_text(self):
        self._http_replies("diagnosis_chat", ("missing",), "responses")

    def _http_replies(self, purpose, scenarios, protocol="chat/completions"):
        if protocol == "responses":
            # Follow-ups use the target recorded in the initial report.
            self.cfg.diagnosis.model = f"codex_sub:{RESPONSES_MODEL}"
        self.diagnose(calls=0, cost=1)
        provider = self.cfg.providers["codex_sub"]
        for scenario in scenarios:
            with self.subTest(scenario=scenario), http_reply(
                self, self.store, self.run_id, provider, purpose, scenario, protocol,
            ):
                if purpose == "diagnosis":
                    result = self.manual()
                    self.assertEqual(result is not None, scenario in HTTP_TEXT)
                    if scenario in HTTP_TEXT:
                        self.assertIsNone(result["parse_error"])
                        self.assertEqual(result["category"], "deterministic")
                        self.assertEqual(result["root_cause"], "A pinned test outside allowed_paths.")
                        report = diagnosis.read_report(self.repo, self.run_id, result["diagnosis_id"])
                        self.assertEqual(report.replace("\r\n", "\n").strip(), verdict().partition("```json")[0].strip())
                else:
                    status, payload = self.chat()
                    self.assertEqual(status, 200 if scenario in HTTP_TEXT else 502)
                    if scenario in HTTP_TEXT:
                        self.assertEqual(payload["reply"], verdict())

    def test_unmarked_http_chat_and_diagnosis_refusals(self):
        self.run_id = self.store.create_run(self.repo, self.repo / "README.md")
        self.assertIsNone(self.store.unattended_snapshot(self.run_id))
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        asyncio.run(self.engine._after_run_failed(self.run_id))
        provider = self.cfg.providers["codex_sub"]
        with http_reply(self, self.store, self.run_id, provider, None, "refusal"):
            self.assertEqual(self.chat()[0], 502)
        with http_reply(self, self.store, self.run_id, provider, None, "refusal"):
            self.assertIsNone(self.manual())

    def test_http_diagnosis_output_directory_failure(self):
        self._failed_http_output("diagnosis", "mkdir")

    def test_http_diagnosis_output_write_failure(self):
        self._failed_http_output("diagnosis", "write_bytes")

    def test_http_chat_output_directory_failure(self):
        self._failed_http_output("diagnosis_chat", "mkdir")

    def test_http_chat_output_write_failure(self):
        self._failed_http_output("diagnosis_chat", "write_bytes")

    def _failed_http_output(self, purpose, operation):
        self.diagnose(cost=1)
        provider = self.cfg.providers["codex_sub"]
        for cost in (None, 0, 2.5):
            with self.subTest(cost=cost), http_output_failure(self, self.store, self.run_id, provider,
                                                              purpose, operation, cost):
                if purpose == "diagnosis":
                    self.assertIsNone(self.manual())
                else:
                    self.assertEqual(self.chat()[0], 502)

    def test_manual_diagnosis_replays_rolled_back_receipt(self):
        self._rollback_independent_receipt(self.manual, "role_completed", 2)

    def test_manual_diagnosis_replays_rolled_back_pause(self):
        self._rollback_independent_receipt(self.manual, "limit_reached", 3)

    def test_chat_replays_rolled_back_receipt(self):
        self._rollback_independent_receipt(self.chat, "role_completed", 3)

    def test_chat_replays_rolled_back_pause(self):
        self._rollback_independent_receipt(self.chat, "limit_reached", 2)

    def _rollback_independent_receipt(self, invoke, fail_at, failures):
        # Prepare a completed report for chat. Only the next call has billable usage.
        self.cli.return_value = replace(self.cli.return_value, duration_sec=0, cost_usd=0)
        self.diagnose(calls=0, cost=1)
        rid = self.run_id
        live = diagnosis._reserve(self.store, rid, "codex_sub", "test", "sibling", "diagnosis")
        self.cli.reset_mock()
        self.cli.return_value = CLIResult("ok", 0, verdict(), "", 30, ["codex"], cost_usd=2.5)
        record = self.store._log_event_in_conn
        injected = 0

        def rollback(conn, run_id, kind, **fields):
            nonlocal injected
            event = record(conn, run_id, kind, **fields)
            if kind == fail_at and injected < failures:
                injected += 1
                raise sqlite3.OperationalError("temporary failure before commit")
            return event

        def assert_pending(expected):
            state = compute_run_limit_state(self.store.get_events(rid, limit=-1))
            self.assertEqual(state["pending"], len(expected))
            with self.store._connect() as conn:
                locks = conn.execute("SELECT call_id FROM diagnosis_dispatch_locks WHERE run_id=?", (rid,))
                self.assertCountEqual([row[0] for row in locks], expected)

        with patch.object(self.store, "_log_event_in_conn", rollback):
            invoke()
        self.assertEqual(injected, failures)
        self.cli.assert_awaited_once()
        self.assertEqual(self.status(), "PAUSED")
        assert_pending([live["call_id"]])
        initial, sibling, call = self.payloads("role_invoked")
        self.assertEqual(sibling, live)
        first, receipt = self.payloads("role_completed")
        self.assertEqual(first["call_id"], initial["call_id"])
        self.assertTrue(call.items() <= receipt.items())
        self.assertEqual((receipt["status"], receipt["cost_usd"], receipt["duration_sec"]), ("ok", 2.5, 30))
        raised = PhaseLimits(0, 0, 3, 0)
        with self.assertRaises(ActiveRunError):
            self.store.update_phase_limits(rid, raised)
        self.store.log_event(rid, "role_completed", payload=dict(live, status="ok", cost_usd=0, duration_sec=0))
        assert_pending([])
        self.store.update_phase_limits(rid, raised)
        self.assertEqual(self.status(), "FAILED")
        usage = self.usage()
        self.assertEqual((usage["invocations"], usage["reported_cost_usd"], usage["model_duration_sec"]), (3, 2.5, 30))
        self.assertEqual(usage["coverage"], dict(reported=3, completed=3, rate=1))
        self.assertEqual(len(self.payloads("limit_reached")), 1)
        self.store.request_run_stop(rid)
        self.assertTrue(self.store.run_stop_settled(rid))

    def test_auto_diagnosis_refunds_permission_error_before_cli_start(self):
        from vibebaton.engine import _default_cli_executor

        with (
            patch("vibebaton.engine.run_provider_cli", _default_cli_executor),
            patch("vibebaton.cli_runner.run_provider_cli", _default_cli_executor),
            patch("vibebaton.cli_runner._start_cli_process", side_effect=PermissionError("denied")) as launch,
        ):
            self.diagnose(calls=1)
        launch.assert_awaited_once()
        self.assertEqual(self.payloads("role_completed")[-1]["failure_kind"], "startup_error")
        self.assertEqual(self.usage()["invocations"], 0)
        self.assertEqual(self.status(), "FAILED")
        self.assertFalse(self.payloads("limit_reached"))

    def test_prelaunch_os_errors_refund_but_the_same_error_after_launch_counts(self):
        from pathlib import Path
        from vibebaton.engine import _default_cli_executor

        self.diagnose(calls=2)
        write = Path.write_text

        def deny_prompt(path, *args, **kwargs):
            if path.name in ("diagnosis_2.md", "prompt.md"):
                raise PermissionError("read only")
            return write(path, *args, **kwargs)

        self.enterContext(patch("vibebaton.cli_runner.run_provider_cli", _default_cli_executor))
        launch = self.enterContext(patch(
            "vibebaton.cli_runner._start_cli_process", side_effect=OSError(errno.EMFILE, "full"),
        ))
        with patch.object(Path, "write_text", deny_prompt):
            self.assertIsNone(self.manual())
            self.assertEqual(self.chat()[0], 502)
        launch.assert_not_called()
        self.assertEqual(self.chat()[0], 502)
        launch.assert_awaited_once()
        self.assertEqual([p["failure_kind"] for p in self.payloads("role_completed")[1:]], ["startup_error"] * 3)
        self.assertEqual(self.usage()["invocations"], 1)
        self.assertEqual(self.usage()["coverage"]["completed"], 1)
        self.assertEqual(self.status(), "FAILED")

        launch.side_effect = None
        launch.return_value = (object(), None)
        with patch("vibebaton.cli_runner._TailBuffer", side_effect=OSError(errno.EMFILE, "full")):
            self.assertEqual(self.chat()[0], 502)
        self.assertEqual(self.payloads("role_completed")[-1]["failure_kind"], "interrupted")
        self.assertEqual(self.usage()["invocations"], 2)
        self.assertEqual(self.status(), "PAUSED")

    def test_resume_job_error_does_not_refund_an_existing_child(self):
        from vibebaton.engine import _default_cli_executor

        self.diagnose(calls=2)
        with (
            patch("vibebaton.cli_runner.run_provider_cli", _default_cli_executor),
            patch("vibebaton.cli_runner.sys", platform="win32"),
            patch("vibebaton.cli_runner._WindowsJob"),
            patch("vibebaton.cli_runner.subprocess_tree_options", return_value={"creationflags": 0}),
            patch("asyncio.create_subprocess_exec", return_value=object()) as spawn,
            patch("vibebaton.cli_runner._resume_job_child", side_effect=OSError(errno.EMFILE, "full")) as resume,
        ):
            self.assertEqual(self.chat()[0], 502)
        spawn.assert_awaited_once()
        resume.assert_awaited_once()
        self.assertEqual(self.payloads("role_completed")[-1]["failure_kind"], "interrupted")
        self.assertEqual(self.usage()["invocations"], 2)
        self.assertEqual(self.status(), "PAUSED")

    def test_read_only_chat_reports_provider_cost_duration_and_tokens(self):
        self.diagnose(cost=1)
        for cost, reported, status in [(None, 0, "FAILED"), (0, 1, "FAILED"), (2.5, 2, "PAUSED")]:
            with self.subTest(cost=cost):
                self.cli.return_value = CLIResult("ok", 0, "Answer", "", 20, ["codex"], cost_usd=cost,
                                                  prompt_tokens=4, completion_tokens=2, cached_tokens=1)
                self.assertEqual(self.chat()[1]["reply"], "Answer")
                call = self.cli.await_args
                self.assertIn("read-only", call.args[0].command)
                self.assertFalse(call.kwargs["workdir"].resolve().is_relative_to(self.repo))
                receipt = self.payloads("role_completed")[-1]
                self.assertEqual(receipt.get("cost_usd"), cost)
                self.assertEqual(receipt["duration_sec"], 20)
                self.assertEqual([receipt[k] for k in ("prompt_tokens", "completion_tokens", "cached_tokens")], [4, 2, 1])
                self.assertEqual(self.usage()["reported_cost_usd"], cost)
                self.assertEqual(self.usage()["coverage"]["reported"], reported)
                self.assertEqual(self.status(), status)
        self.assertEqual(self.cli.await_count, 4)
        self.assertEqual(self.usage()["model_duration_sec"], 62)
        self.assertEqual(self.usage()["coverage"]["completed"], 4)
        self.assertEqual(self.payloads("limit_reached")[-1]["limit"], "max_reported_cost_usd")

    def test_marked_chat_keeps_the_same_read_only_launchers_and_charges_unparseable_output(self):
        from vibebaton import rfc_format

        self.diagnose()
        provider = self.cfg.providers["codex_sub"]
        stream = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Answer"}})
        for command in (r"C:\Tools\Claude.CMD", "agy.exe"):
            with patch.object(provider, "command", [command, "--dangerously-skip-permissions"]):
                self.cli.return_value = CLIResult("ok", 0, stream if command == "agy.exe" else "Answer", "", 3, [])
                self.assertEqual(self.chat()[1]["reply"], "Answer")
                call = self.cli.await_args
                prompt = call.kwargs["prompt"]
                if command == "agy.exe":
                    prompt = json.loads(prompt)["message"]["content"]
                with patch.object(rfc_format, "_invoke", return_value=("test", stream)) as reference:
                    rfc_format.dispatch_read_only(self.cfg, provider=provider, model="test", prompt=prompt,
                                                  fallback=[], allow_workspace_write=False)
                self.assertEqual(call.args[0], reference.call_args.args[1])
                self.assertEqual(call.kwargs["prompt"], reference.call_args.args[3])
        with patch.object(provider, "command", ["agy"]):
            self.cli.return_value = CLIResult("ok", 0, "bad stream", "", 4, ["agy"], cost_usd=0.25)
            self.assertEqual(self.chat()[0], 502)
        self.assertEqual(self.usage()["reported_cost_usd"], 0.25)
        self.assertEqual(self.payloads("role_completed")[-1]["status"], "error")

    def test_proven_launch_rejections_refund_but_started_failures_settle(self):
        self.diagnose(calls=2)
        provider = self.cfg.providers["codex_sub"]
        with patch.object(provider, "command", ["unsupported"]):
            self.assertEqual(self.chat()[0], 502)
        self.cli.assert_awaited_once()
        self.assertEqual(self.usage()["invocations"], 1)
        for result in (CLIResult("error", 2, "", "template", 0, []),
                       CLIResult("error", 127, "", "missing", 0.1, [], failure_kind="startup_error")):
            self.cli.return_value = result
            self.assertEqual(self.chat()[0], 502)
            self.assertIsNone(self.manual())
            self.assertEqual(self.usage()["invocations"], 1)
            self.assertEqual(self.usage()["coverage"]["completed"], 1)
            self.assertEqual(self.status(), "FAILED")
        self.cli.return_value = CLIResult("error", 2, "", "started", 2, ["codex"], cost_usd=1.5)
        self.assertEqual(self.chat()[0], 502)
        self.assertEqual(self.status(), "PAUSED")
        self.assertEqual(self.usage()["reported_cost_usd"], 1.5)
        self.assertEqual(self.usage()["invocations"], 2)

    def test_cancellation_settles_pending_diagnosis_and_chat_without_refund(self):
        self.diagnose(calls=3)
        self.cli.side_effect = asyncio.CancelledError()
        for index, invoke in enumerate((self.manual, self.chat), start=2):
            with self.assertRaises(asyncio.CancelledError):
                invoke()
            self.assertEqual(self.usage()["invocations"], index)
            self.assertEqual(self.usage()["coverage"]["completed"], index)
            self.assertEqual(compute_run_limit_state(self.store.get_events(self.run_id, limit=-1))["pending"], 0)
            self.assertEqual(diagnosis.list_diagnoses(self.store, self.run_id)[-1]["reason"], "interrupted")
            self.assertEqual(self.payloads("role_completed")[-1]["call_id"], self.payloads("role_invoked")[-1]["call_id"])
        self.assertEqual(self.status(), "PAUSED")

    def test_cancelled_diagnosis_and_chat_keep_streamed_usage(self):
        self.diagnose(calls=6, cost=3)
        self.cli.side_effect = cancelled_cli(
            '{"type":"turn.completed","usage":{"input_tokens":400000,"cached_input_tokens":20000,"output_tokens":300000}}\n',
            model_pricing={"test": {"input_per_1m": 2, "cached_input_per_1m": 1, "output_per_1m": 4}},
        )
        for index, invoke in enumerate((self.manual, self.chat), start=1):
            with self.assertRaisesRegex(asyncio.CancelledError, "after stdout"):
                invoke()
            receipt = self.payloads("role_completed")[-1]
            self.assertEqual(receipt["failure_kind"], "interrupted")
            self.assertEqual(receipt.get("cached_tokens"), 20000)
            self.assertEqual(self.usage()["reported_cost_usd"], 1.98 * index)
            self.assertEqual(self.usage()["coverage"]["completed"], index + 1)
        self.assertEqual(self.status(), "PAUSED")

    def test_unreadable_cli_output_keeps_diagnosis_and_chat_usage(self):
        self.diagnose(calls=6, cost=4)
        self.cli.side_effect = unreadable_cli_output
        self.assertIsNone(self.manual())
        self.assertEqual(self.chat()[0], 502)
        self.assertEqual([p.get("cost_usd") for p in self.payloads("role_completed")[1:]], [2.5, 2.5])
        self.assertEqual(self.usage()["reported_cost_usd"], 5)
        self.assertEqual(self.status(), "PAUSED")


class DiagnosisReservationTests(_DiagnosisCase):
    def setUp(self):
        super().setUp()
        self.dispatch = self.enterContext(patch("vibebaton.cli_runner.invoke_provider",
                                                return_value=CLIResult("ok", 0, "Answer", "", 1, [])))

    def test_last_call_parks_run_and_blocks_auto_apply_and_both_entries(self):
        self.cli.return_value = CLIResult("ok", 0, verdict("transient", {"kind": "retry"}), "", 3, [])
        self.diagnose(calls=1)
        self.assertEqual(self.status(), "PAUSED")
        self.assertEqual(self.payloads(diagnosis.AUTO_APPLY_SKIPPED)[-1]["reason"], "limit_reached")
        self.assertFalse(self.payloads("failure_retried"))
        with self.assertRaises(_LineageError) as manual:
            web_diagnosis.post_run_diagnosis(
                self.store, self.cfg, self.run_id, {"locale": "en"},
                credentials_path=self.repo / "missing", provider_ready=lambda _: True,
            )
        self.assertEqual(manual.exception.code, "RUN_LIMIT_REACHED")
        with self.assertRaises(_LineageError) as followup:
            self.chat()
        self.assertEqual(followup.exception.code, "RUN_LIMIT_REACHED")
        self.assertEqual(self.status(), "PAUSED")
        self.cli.assert_awaited_once()
        self.dispatch.assert_not_called()

    def test_reentering_parked_failure_keeps_one_skip_for_the_completed_diagnosis(self):
        self.diagnose(calls=1)
        self.assertEqual(asyncio.run(self.engine._after_run_failed(self.run_id)), RunStatus.PAUSED)
        self.assertEqual(self.payloads(diagnosis.AUTO_APPLY_SKIPPED), [
            {"diagnosis_id": "diagnosis_1", "reason": "limit_reached"},
        ])
        self.cli.assert_awaited_once()
        self.assertFalse(self.payloads("failure_retried"))

    def test_chat_settles_with_identity_and_partial_cost_coverage(self):
        self.cli.return_value = CLIResult("ok", 0, verdict(), "", 2, [], cost_usd=0.5)
        self.diagnose(calls=2)
        self.assertEqual(self.status(), "FAILED")
        self.assertEqual(self.chat()[1]["reply"], "Answer")
        self.assertEqual(self.status(), "PAUSED")
        invoked = self.payloads("role_invoked")
        self.assertEqual([p["purpose"] for p in invoked], ["diagnosis", "diagnosis_chat"])
        self.assertEqual([p["call_id"] for p in self.payloads("role_completed")], [p["call_id"] for p in invoked])
        usage = self.usage()
        self.assertEqual(usage["invocations"], 2)
        self.assertEqual(usage["reported_cost_usd"], 0.5)
        self.assertEqual(usage["coverage"], dict(reported=1, completed=2, rate=0.5))
        # 停车后人工调高上限，运行回到 FAILED，用量不清零，追问可以继续。
        self.store.update_phase_limits(self.run_id, PhaseLimits(3, 0, 0, 0))
        self.assertEqual(self.status(), "FAILED")
        self.assertEqual(self.chat()[1]["turn"], 2)
        self.assertEqual(self.usage()["invocations"], 3)

    def test_startup_failure_refunds_last_call_and_failed_chat_still_counts(self):
        aborted = CLIResult("error", 127, "", "missing", 0.1, [], failure_kind="startup_error")
        self.cli.side_effect = [aborted, aborted]
        self.diagnose(calls=1)
        self.assertEqual(self.usage()["invocations"], 0)
        self.assertEqual(self.status(), "FAILED")
        self.assertEqual(self.payloads(diagnosis.FAILED)[-1]["reason"], "provider_error")
        self.manual()
        self.assertEqual(self.usage()["invocations"], 0)
        self.cli.side_effect = None
        self.assertIsNotNone(self.manual())
        self.assertEqual(self.status(), "PAUSED")
        # 回执与发起记录的身份一致，退回只认这一对。
        last = self.payloads("role_completed")[-1]
        self.assertEqual(last["call_id"], self.payloads("role_invoked")[-1]["call_id"])
        self.assertEqual(self.cli.await_count, 3)

    def test_failed_chat_is_not_refunded(self):
        self.diagnose(calls=2)
        self.dispatch.side_effect = RuntimeError("no launcher")
        with self.assertRaises(diagnosis.DiagnosisError):
            diagnosis.run_diagnosis_chat(self.store, self.cfg, self.repo, self.run_id, "diagnosis_1", "Why?",
                                         locale="en")
        self.assertEqual(self.usage()["invocations"], 2)
        self.assertEqual(self.status(), "PAUSED")

    def test_pending_diagnosis_denies_chat_the_last_slot(self):
        self.diagnose(calls=2)
        seen = []

        async def compete(*args, **kwargs):
            with self.assertRaises(_LineageError) as cm:
                self.chat()
            seen.append(cm.exception.code)
            return CLIResult("ok", 0, verdict(), "", 2, [])

        self.cli.side_effect = compete
        self.manual()
        self.assertEqual(seen, ["RUN_LIMIT_REACHED"])
        self.assertEqual(self.payloads(diagnosis.SKIPPED)[-1]["trigger"], "chat")
        self.dispatch.assert_not_called()
        self.assertFalse(diagnosis.read_chat(self.repo, self.run_id, "diagnosis_1"))
        self.assertEqual(self.usage()["invocations"], 2)
        self.assertEqual(self.status(), "PAUSED")

    def test_pending_chat_denies_diagnosis_the_last_slot(self):
        self.diagnose(calls=2)

        async def compete(*args, **kwargs):
            self.assertIsNone(await asyncio.to_thread(self.manual))
            return CLIResult("ok", 0, "Answer", "", 1, [])

        self.dispatch.side_effect = compete
        self.assertEqual(self.chat()[0], 200)
        self.assertEqual(self.payloads(diagnosis.FAILED)[-1]["reason"], "limit_reached")
        self.assertEqual(self.cli.await_count, 1)
        self.assertEqual(self.usage()["invocations"], 2)
        self.assertEqual(self.status(), "PAUSED")

    def test_unmarked_run_keeps_legacy_payloads(self):
        self.run_id = self.store.create_run(self.repo, self.repo / "README.md")
        self.assertIsNone(self.store.unattended_snapshot(self.run_id))
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        asyncio.run(self.engine._after_run_failed(self.run_id))
        self.assertEqual(self.chat()[1]["reply"], "Answer")
        self.assertEqual(self.payloads("role_invoked"), [
            {"artifact_key": "diagnosis_1"}, {"artifact_key": "diagnosis_1_chat_1"},
        ])
        self.assertTrue(all("call_id" not in p for p in self.payloads("role_completed")))
        self.assertNotIn("recover_startup_errors", self.cli.await_args.kwargs)
        self.assertEqual(self.status(), "FAILED")


if __name__ == "__main__":
    unittest.main()
