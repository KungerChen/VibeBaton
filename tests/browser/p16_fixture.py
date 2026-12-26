"""Serve a disposable Phase 16 workspace and scripted Studio assistant.

Run with DIST RUN_DIR to publish server.json and serve until stdin closes.
Run with --check to seed and validate a disposable workspace offline.
Both modes print the fixture manifest as one JSON line.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import TypedDict
from unittest.mock import patch

from tests.assistant_fixtures import _fixture_git
from tests.browser.p13_fixture import isolate_home
from tests.browser.p14_fixture import ready_provider
from tests.browser.p15_fixture import (
    CLI_CONVERSATION_HEADER, MODEL, TIERS, Tier, fixture_config,
)
from vibebaton import assistant, assistant_config, cli_registry, diagnosis, evidence, guided_session, web_assistant
from vibebaton.assistant_action_fence import ACTION_FENCE_INFO
from vibebaton.assistant_cli import CancellationSignal, ReadOnlyCliResult
from vibebaton.assistant_transport import ChatMessage, ToolCall, ToolSpec, TransportResult
from vibebaton.config import ProviderConfig
from vibebaton.db import StateStore, run_directory
from vibebaton.gates import GateCommandResult, read_gate_live_log
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import create_server

TASK_ID = "M2-T3"
MILESTONE_ID = "M2"
GATE_LOG_KEY = f"task-{TASK_ID}-p16-1"
INVALID_QUESTION = "看终端"
COMMANDS = ("python -m unittest test_schema", "python -m unittest test_export", "python -m unittest test_roundtrip")
RFC = f"""# Invoice export fixture

## Verification & Acceptance Criteria

1. Invoices match the schema (`{COMMANDS[0]}`).
2. The export includes the invoice totals (`{COMMANDS[1]}`).
3. An exported invoice can be read back (`{COMMANDS[2]}`).
"""
PROJECT_CONFIG = """
[notifications]
enabled = false
[pricing]
auto_sync = false
[providers.codex_sub]
type = "cli"
command = ["codex", "exec", "--model", "{model}"]
[roles.L0]
provider = "codex_sub"
model = "gpt-6.2-sol@high"
"""


class Runs(TypedDict):
    running: str
    waiting: str
    failed: str
    completed: str


class Manifest(TypedDict):
    workspace: str
    runs: Runs
    task_id: str
    milestone_id: str


def make_workspace(workspace: Path) -> StateStore:
    workspace.mkdir(parents=True)
    (workspace / ".baton").mkdir()
    (workspace / ".baton/00_RFC.md").write_text(RFC, encoding="utf-8")
    (workspace / "baton.toml").write_text(PROJECT_CONFIG, encoding="utf-8")
    (workspace / ".gitignore").write_text("/.baton/\n", encoding="utf-8")
    _fixture_git(workspace, "init", "-q", "-b", "main")
    _fixture_git(workspace, "add", ".gitignore", "baton.toml")
    _fixture_git(workspace, "commit", "-qm", "Initialize Phase 16 fixture")
    return StateStore(workspace / ".baton/state.sqlite", workspace=workspace)


def record_gate(
    store: StateStore, workspace: Path, run_id: str, task_id: str,
    milestone_id: str, command: str, exit_code: int,
) -> None:
    key = f"task-{task_id}-p16-1"
    store.log_event(run_id, "gate_started", task_id=task_id, milestone_id=milestone_id, payload={
        "scope": "task", "target_id": task_id, "index": 1, "total": 1,
        "command": command, "timeout_sec": 30, "log_key": key,
    })
    output = "Fixture invoice check passed\n" if exit_code == 0 else "Fixture invoice total differs\n"
    log = run_directory(workspace, run_id) / "gates" / f"{key}.log"
    log.parent.mkdir(exist_ok=True)
    log.write_bytes(f"{output}\n[vibebaton] gate exit {exit_code} after 0.1s\n".encode("utf-8"))
    result = GateCommandResult(command, exit_code == 0, exit_code, output, "", 0.1)
    evidence.record_gate_receipts(store, run_id, "task", task_id, [result],
                                  task_id=task_id, milestone_id=milestone_id)


def record_diagnosis(store: StateStore, workspace: Path, run_id: str) -> None:
    diagnosis_id = "diagnosis_1"
    facts = diagnosis.failure_facts(store, run_id)
    action, reason = diagnosis.validate_recommended_action(
        {"kind": "retry", "task_id": TASK_ID}, facts=facts, tracked_paths=(),
    )
    assert action is not None and reason is None
    entry = {
        "diagnosis_id": diagnosis_id, "trigger": "manual",
        "target": "codex_sub:gpt-6.2-sol@high", "failure_epoch": facts["failure_epoch"],
    }
    root_cause = "The round-trip check found a different invoice total."
    verdict = {
        **entry, "category": "deterministic", "recommended_action": action, "root_cause": root_cause,
        "superseded": False, "heterogeneous": False,
    }
    directory = run_directory(workspace, run_id) / "diagnosis" / diagnosis_id
    directory.mkdir(parents=True)
    (directory / "report.md").write_text(root_cause + "\n", encoding="utf-8")
    (directory / "result.json").write_text(json.dumps({
        **verdict, "facts": facts, "signals": diagnosis.failure_signals(facts),
    }), encoding="utf-8")
    store.log_event(run_id, diagnosis.STARTED, actor="human", payload=entry)
    store.log_event(run_id, diagnosis.COMPLETED, actor="human", payload={
        **verdict, "report_path": f"diagnosis/{diagnosis_id}/report.md",
    })


def seed_runs(store: StateStore, workspace: Path) -> Manifest:
    plan = PlanDAG("v1.0", "standard", [
        MilestoneSpec("M1", "Invoice format", tasks=[
            TaskSpec("M1-T1", "Check the schema", verify_cmd=COMMANDS[0]),
        ]),
        MilestoneSpec(MILESTONE_ID, "Invoice export", tasks=[
            TaskSpec("M2-T2", "Write the export", depends_on=["M1-T1"], verify_cmd=COMMANDS[1]),
            TaskSpec(TASK_ID, "Check the round trip", depends_on=["M2-T2"], verify_cmd=COMMANDS[2]),
        ]),
    ])
    # The latest recorded run must be FAILED for the failure drawer to be decidable.
    # The two in-progress snapshots use the supported pre-lineage store format.
    runs = Runs(
        completed="run-20261207-160001-c0ffee", waiting="run-20261207-160002-a115ed",
        running="run-20261207-160003-b011d0", failed="run-20261207-160004-fa11ed",
    )
    for run_id in runs.values():
        store.create_run(workspace, workspace / ".baton/00_RFC.md", run_id=run_id)
        store.register_plan(run_id, plan)

    completed = runs["completed"]
    sha = _fixture_git(workspace, "rev-parse", "HEAD").decode("ascii").strip()
    for milestone in plan.milestones:
        decision = store.open_decision(completed, "milestone_signoff", milestone.id, None, sha)
        store.resolve_decision(completed, "approve", "Fixture milestone accepted", decision_id=decision)
        with store._connect() as conn:
            conn.execute("UPDATE milestones SET status = ? WHERE run_id = ? AND id = ?",
                         (TaskStatus.PASSED.value, completed, milestone.id))
        for task in milestone.tasks:
            assert task.verify_cmd is not None
            record_gate(store, workspace, completed, task.id, milestone.id, task.verify_cmd, 0)
            store.update_task(completed, task.id, status=TaskStatus.PASSED)
    store.set_run_lineage(completed, parent_run_id=None, base_ref="main", start_sha=sha)
    store.set_run_result_sha(completed, sha)
    store.log_event(completed, "task_changes", task_id=TASK_ID, milestone_id=MILESTONE_ID,
                    payload={"changed_files": ["baton.toml"]})
    store.log_event(completed, "final_gate_approved", actor="human", message="Fixture final gate accepted", payload={
        "base_branch": "main", "pre_merge_head": sha, "merged_commit": sha,
    })
    store.update_run_status(completed, RunStatus.COMPLETED, summary="Invoice export accepted")

    running, waiting, failed = runs["running"], runs["waiting"], runs["failed"]
    store.update_run_status(running, RunStatus.RUNNING, summary="Checking the invoice export")
    store.update_milestone(running, MILESTONE_ID, TaskStatus.RUNNING)
    store.update_task(running, TASK_ID, status=TaskStatus.REVIEWING, attempts=1)
    record_gate(store, workspace, running, TASK_ID, MILESTONE_ID, COMMANDS[2], 0)
    store.open_decision(waiting, "task_scope_amendment", MILESTONE_ID, TASK_ID, None,
                        prompt="Allow the task to update the invoice sample?")
    record_gate(store, workspace, failed, TASK_ID, MILESTONE_ID, COMMANDS[2], 17)
    store.update_task(failed, TASK_ID, status=TaskStatus.FAILED, attempts=1, last_error="Verification gate failed")
    store.update_milestone(failed, MILESTONE_ID, TaskStatus.FAILED)
    store.update_run_status(failed, RunStatus.FAILED, summary="Invoice round-trip verification failed")
    record_diagnosis(store, workspace, failed)

    # Restore the latest failed run so its decision is available as soon as its
    # snapshot loads, even before the recent-runs list arrives.
    session = guided_session.default_session()
    session.update(active_stage="build", active_run_id=failed, workspace_path=str(workspace))
    guided_session.save_session(workspace, session)
    return Manifest(workspace=str(workspace), runs=runs, task_id=TASK_ID, milestone_id=MILESTONE_ID)


class AssistantStub:
    """Look up the current RFC question independently of request order and session history."""

    def __init__(self, runs: Runs) -> None:
        self.build_route = f"#/run/{runs['running']}/build"
        self.routes = {
            "跳到正在跑的施工": self.build_route,
            "打开失败诊断": f"#/run/{runs['failed']}/build?panel=failure",
            "看 M2-T3 的门禁日志": f"{self.build_route}?task={TASK_ID}&dock=gates",
            "打开术语表的门禁词条": "#/blueprint?overlay=glossary&term=gate",
            "去设置里改角色模型": "#/settings/project?group=roles",
            "打开验收页的证据矩阵第 3 条": f"#/run/{runs['completed']}/signoff?section=evidence&criterion=3",
            "打开记忆抽屉": "#/blueprint?overlay=memory",
            INVALID_QUESTION: f"{self.build_route}?dock=terminall",
            "打开模型单价": "#/settings/data?dialog=pricing",
            "打开实验室导入": "#/lab?dialog=import",
        }

    def reply(self, user: str, *, tools: bool, tool_result: str | None = None) -> TransportResult:
        question = json.loads(user)["question"] if user.startswith('{"question":') else user
        route = self.routes[question]
        text = "The Studio view is ready."
        if tool_result is not None:
            result = json.loads(tool_result)
            if not result["ok"]:
                text = f"The view request was rejected. Parent address: {result['data']['fallback_route']}"
        elif tools:
            call = ToolCall("p16-open", "open_view", json.dumps({"route": route, "navigate_now": True}))
            return TransportResult(tool_calls=[call], finish_reason="tool_calls")
        else:
            block = json.dumps({"open_view": route})
            text = f"```{ACTION_FENCE_INFO}\n{block}\n```\n{text}"
        return TransportResult(text=text, finish_reason="stop")

    def http(
        self, *, messages: Sequence[ChatMessage], tools: Sequence[ToolSpec] = (),
        on_delta: Callable[[str], None] | None = None, cancel_token: CancellationSignal | None = None,
        **options: object,
    ) -> TransportResult:
        if cancel_token is not None and cancel_token.cancelled:
            return TransportResult(cancelled=True)
        user_index = next(i for i in reversed(range(len(messages))) if messages[i].role == "user")
        tool_result = next((msg.content for msg in messages[user_index + 1:] if msg.role == "tool"), None)
        reply = self.reply(messages[user_index].content or "", tools=bool(tools), tool_result=tool_result)
        if on_delta is not None and reply.text:
            on_delta(reply.text)
        return reply

    def cli(
        self, provider: ProviderConfig, model: str, effort: str | None, prompt: str,
        cancel: CancellationSignal | None,
    ) -> ReadOnlyCliResult:
        if cancel is not None and cancel.cancelled:
            return ReadOnlyCliResult(model, "", None, True)
        _, conversation = prompt.split(CLI_CONVERSATION_HEADER, 1)
        user = next(msg["content"] for msg in reversed(json.loads(conversation)) if msg["role"] == "user")
        return ReadOnlyCliResult(model, self.reply(user, tools=False).text, None, False)


@contextmanager
def isolated_home(home: Path) -> Iterator[Path]:
    with patch.dict(os.environ, {
        "VIBEBATON_DISABLE_MODEL_SYNC": "1",
        "VIBEBATON_OFFLINE_BRAINSTORM": "1",
    }):
        isolate_home(home)
        local = home / ".vibebaton"
        local.mkdir()
        credentials = local / "credentials.json"
        credentials.write_text("{}\n", encoding="utf-8")
        scan: cli_registry.CliScanResult = {"drivers": [{
            "id": "codex", "status": "ready", "binary_path": str(local / "codex"), "version": MODEL,
            "prereq_missing": [], "reason_en": "Fixture provider is ready", "reason_zh": "替身已就绪",
        }], "http_api_keys_present": [], "scanned_at": 0.0}
        with patch.object(Path, "home", return_value=home), patch.object(cli_registry, "scan_host_clis", return_value=scan):
            yield credentials


def serve(dist: Path, run_dir: Path, tier: Tier) -> None:
    if not (dist / "index.html").is_file():
        raise FileNotFoundError(f"Studio build missing at {dist}")
    with isolated_home(run_dir / "home") as credentials:
        workspace = run_dir / "workspace"
        store = make_workspace(workspace)
        manifest = seed_runs(store, workspace)
        model = AssistantStub(manifest["runs"])
        settings = credentials.with_name("assistant_config.json")
        assistant_config.save(fixture_config(tier), settings)
        with (
            patch.object(web_assistant, "_custom_models", return_value=[{"id": MODEL, "label": MODEL, "efforts": []}]),
            patch.object(web_assistant, "chat_completions", model.http),
            patch.object(assistant, "run_read_only_cli", model.cli),
            create_server(workspace, port=0, static_dir=dist, credentials_path=credentials,
                          assistant_config_path=settings, provider_probe=ready_provider) as server,
        ):
            def stop_on_eof() -> None:
                for _ in sys.stdin:
                    pass
                server.shutdown()

            pending = run_dir / "server.tmp"
            pending.write_text(json.dumps({
                **manifest, "origin": f"http://127.0.0.1:{server.server_port}",
                "assistant_stub": tier, "assistant_routes": model.routes,
            }), encoding="utf-8")
            pending.replace(run_dir / "server.json")
            print(json.dumps(manifest), flush=True)
            Thread(target=stop_on_eof, daemon=True).start()
            server.serve_forever()


def check(run_dir: Path) -> Manifest:
    with isolated_home(run_dir / "home") as credentials:
        workspace = run_dir / "workspace"
        store = make_workspace(workspace)
        manifest = seed_runs(store, workspace)
        runs = manifest["runs"]
        assert [(run["id"], run["status"]) for run in store.list_runs()] == [
            (runs["failed"], RunStatus.FAILED),
            (runs["running"], RunStatus.RUNNING),
            (runs["waiting"], RunStatus.WAITING_HUMAN),
            (runs["completed"], RunStatus.COMPLETED),
        ]
        assert guided_session.load_session(workspace)["active_run_id"] == runs["failed"]
        assert TASK_ID in {row["id"] for row in store.get_tasks(runs["running"])}
        assert MILESTONE_ID in {row["id"] for row in store.get_milestones(runs["running"])}
        gate_log = run_directory(workspace, runs["running"]) / "gates" / f"{GATE_LOG_KEY}.log"
        assert read_gate_live_log(gate_log)["exit_code"] == 0
        decision = store.get_decision_state(runs["waiting"])
        assert decision and decision["open_decisions"]
        diagnosed = diagnosis.diagnosis_overview(store, workspace, runs["failed"])
        assert diagnosed["report_markdown"]
        [entry] = diagnosed["diagnoses"]
        assert not entry["superseded"] and entry["recommended_action"]["kind"] == "retry"
        events = store.get_events(runs["completed"], limit=-1)
        assert evidence.derive_evidence(RFC, events)["summary"]["passed"] == 3
        assert {"human_decision", "final_gate_approved"} <= {event["kind"] for event in events}

        model = AssistantStub(runs)
        assert len(model.routes) == 10
        ledger = assistant.UsageLedger(credentials.with_name("usage.jsonl"))
        with patch.object(assistant, "run_read_only_cli", model.cli):
            for tier in TIERS:
                config = fixture_config(tier)
                for question, route in model.routes.items():
                    stream: list[tuple[str, dict[str, object]]] = []
                    assistant.answer(
                        assistant.AssistantSession(mode="temporary"), question, {"locale": "zh"}, config,
                        model.http, store, workspace, ledger, lambda name, data: stream.append((name, data)),
                        credentials_path=credentials,
                    )
                    assert stream[-1][0] == "done", (tier, question, stream)
                    links = [data for name, data in stream if name == "navigate"]
                    if question == INVALID_QUESTION:
                        if tier == "tools":
                            assert not links and str(stream[-1][1]["text"]).endswith(model.build_route), stream
                            assert [data["ok"] for name, data in stream if name == "tool"] == [False], stream
                            continue
                        route = model.build_route
                    [link] = links
                    assert link["route"] == route, (tier, question, link)
                    auto_open = tier == "tools" and "dialog=" not in route
                    assert (link.get("navigate_now") is True) == auto_open, (tier, question, link)
        return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", nargs="?", type=Path)
    parser.add_argument("run_dir", nargs="?", type=Path)
    parser.add_argument("--assistant-stub", choices=TIERS, default="tools")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        with TemporaryDirectory(prefix="vibebaton-p16-") as temporary:
            print(json.dumps(check(Path(temporary).resolve())))
    elif args.dist is None or args.run_dir is None:
        parser.error("DIST and RUN_DIR are required when serving")
    else:
        serve(args.dist.resolve(), args.run_dir.resolve(), args.assistant_stub)
