"""Serve the built Studio and a disposable DeskPilot run for Phase 10 criterion 15."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests.approval_policy_fixtures import (
    DESKPILOT_ADAPTER, DESKPILOT_CASE, DESKPILOT_WORKBOOK, deskpilot_plan, make_deskpilot_repo,
    stub_executor, stub_reviewer,
)
from tests.browser.p9_fixture import B, MODELS, PROVIDER, ROLES, ready_panel, write_json
from vibebaton import cli_registry, model_catalog
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus, TaskSpec
from vibebaton.web_server import _CanvasRequestHandler, create_server


WORKBOOK_GATE = f'"{sys.executable}" -m scripts.verify_workbook {DESKPILOT_WORKBOOK} {DESKPILOT_CASE}'
CASE = json.dumps({"worksheet_names": ["Summary"], "calculation_mode": "auto"}) + "\n"
DEFERRED_ITEM = {
    "criterion_ref": "2",
    "missing_behavior": "Reject a workbook with an unexpected calculation mode.",
    "suggested_paths": [DESKPILOT_ADAPTER],
    "verification_hint": "Verify a manual calculation workbook against a case expecting auto mode.",
}
SAMPLE_TASKS = ("M1-T01", "M1-T02")
PASS = {"verdict": "PASS", "summary": "The checked requirements are satisfied."}


def serve(dist: Path, run_dir: Path, locale: str) -> None:
    assert (dist / "index.html").is_file(), f"Studio build missing at {dist}"
    repo = make_deskpilot_repo(run_dir)
    config = repo / ".baton" / "baton.toml"
    config.write_text(
        config.read_text(encoding="utf-8").split("[providers.stub]", 1)[0]
        + f'[providers.{PROVIDER}]\ntype = "http"\nbase_url = "http://127.0.0.1:1"\n'
          'api_key_env = "GEMINI_API_KEY"\nmax_concurrency = 3\n'
        + "".join(f'\n[roles.{role}]\nprovider = "{PROVIDER}"\nmodel = "{B}@medium"\n' for role in ROLES),
        encoding="utf-8",
    )
    if locale == "en":
        rfc = (
            "# DeskPilot workbook checks\n\n## Goals\nCheck worksheet names and calculation modes.\n\n"
            "## Constraints\nHonor each task's file scope.\n\n## Non-Goals\nCloud synchronization.\n\n"
            "## Architecture & Deliverables\nMaintain the local workbook case and shared adapter.\n\n"
            "## Verification & Acceptance Criteria\n1. The case lists worksheet names and a calculation mode.\n"
            "2. The adapter rejects workbooks with an unexpected calculation mode.\n\n"
            f"```bash\n{WORKBOOK_GATE}\n```\n"
        )
    else:
        # The RFC headings keep the application's canonical import format.
        rfc = (
            "# DeskPilot 工作簿校验\n\n## Goals\n校验工作表名称与计算模式。\n\n"
            "## Constraints\n保留任务文件范围。\n\n## Non-Goals\n不做云端同步。\n\n"
            "## Architecture & Deliverables\n维护本地工作簿用例与适配器。\n\n"
            "## Verification & Acceptance Criteria\n1. 用例包含工作表名称与计算模式。\n"
            "2. 适配器拒绝计算模式与预期不符的工作簿。\n\n"
            f"```bash\n{WORKBOOK_GATE}\n```\n"
        )
    lineup = {
        "roles": {role: PROVIDER for role in ROLES},
        "model_overrides": {role: f"{PROVIDER}:{B}@medium" for role in ROLES},
    }
    readiness = replace(ready_panel(MODELS), default_lineup=lineup, required_roles=ROLES)
    setup_lineup = {**lineup, "ready": True, "source": "http", "notes_en": "", "notes_zh": ""}
    plan = deskpilot_plan()
    milestone, = plan.milestones
    milestone.gate_commands = [WORKBOOK_GATE]
    workbook, = milestone.tasks
    workbook.depends_on = list(SAMPLE_TASKS)
    samples = {task_id: f"tests/cases/{task_id.lower()}.md" for task_id in SAMPLE_TASKS}
    milestone.tasks[:0] = [TaskSpec(task_id, f"Document sample {task_id}", allowed_paths=[path])
                           for task_id, path in samples.items()]
    plan_path = config.parent / "browser-plan.json"
    plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")

    def open_decisions(run_id: str) -> None:
        store = server.store
        run = store.get_run(run_id)
        store.register_plan(run_id, plan)
        store.update_run_status(run_id, RunStatus.RUNNING, plan_path=str(plan_path))
        for task_id in SAMPLE_TASKS:
            store.open_decision(run_id, "task_scope_amendment", "M1", task_id, run["start_sha"],
                                prompt=f"Approve the scope of workbook sample {task_id}?")
        store.open_decision(run_id, "milestone_amendment", "M1", None, run["start_sha"],
                            prompt="Check the milestone review scope.")

    def execute_workbook(run_id: str) -> None:
        engine = OrchestrationEngine(repo, server.loader, server.store, credentials_path=server.credentials_path)
        build_workbook = stub_executor({DESKPILOT_CASE: CASE})
        build_samples = {task_id: stub_executor({path: "Workbook sample\n"}) for task_id, path in samples.items()}
        review_workbook = stub_reviewer(
            {"verdict": "PLAN_AMENDMENT", "summary": "The shared adapter must check the calculation mode."},
            {**PASS, "deferred_items": [DEFERRED_ITEM]},
        )
        adapter = Path(__file__).resolve().parents[1] / "fixtures/approval_policy/deskpilot/integration/ooxml_adapter.py"
        integrate = stub_executor({DESKPILOT_ADAPTER: adapter.read_text(encoding="utf-8")})
        review_pass = stub_reviewer(PASS, PASS)

        async def invoke(*, role_name, task_id=None, **kwargs):
            if role_name == "bulk_worker":
                return await build_samples.get(task_id, build_workbook)(**kwargs)
            if role_name == "critical_executor":
                return await integrate(**kwargs)
            if role_name == "micro_orchestrator" and task_id == workbook.id:
                return await review_workbook(**kwargs)
            if role_name == "micro_orchestrator":
                return await review_pass(**kwargs)
            if role_name == "milestone_reviewer":
                deferrals = server.store.open_scope_deferrals(run_id, milestone.id)
                assert len(deferrals) == 1, deferrals
                return await stub_reviewer({**PASS, "resolved_deferral_ids": [deferrals[0]["deferral_id"]]})(**kwargs)
            raise AssertionError(f"Unexpected fixture role {role_name!r}")

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            status = asyncio.run(engine.execute_run(run_id))
        run = server.store.get_run(run_id)
        assert status == RunStatus.READY_FOR_FINAL_GATE, (status, run["summary"])
        write_json(run_dir / "engine.json", {"runId": run_id, "status": status.value})

    def spawn(_repo: Path, _config: Path, run_id: str) -> int:
        def execute() -> None:
            try:
                if server.store.get_milestones(run_id):
                    execute_workbook(run_id)
                else:
                    open_decisions(run_id)
            except Exception as exc:
                write_json(run_dir / "engine.json", {"error": repr(exc)})
                raise

        threading.Thread(target=execute, daemon=True).start()
        return os.getpid()

    scan = {"drivers": [], "http_api_keys_present": ["GEMINI_API_KEY"], "scanned_at": time.time()}
    with (
        create_server(repo, port=0, static_dir=dist, config_path=config,
                      credentials_path=run_dir / "credentials.json", daemon_spawner=spawn) as server,
        patch.object(_CanvasRequestHandler, "_readiness", return_value=readiness),
        patch.object(_CanvasRequestHandler, "_l0_dispatch", return_value=lambda _prompt: None),
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
        patch.object(cli_registry, "build_recommended_lineup", return_value=setup_lineup),
    ):
        catalog = model_catalog.get_model_catalog(cache_path=run_dir / "models.json")
        catalog["models"] = list(readiness.catalog or ())
        catalog["cache"]["stale"] = False
        with patch.object(model_catalog, "get_model_catalog", return_value=catalog):
            write_json(run_dir / "server.json", {
                "origin": f"http://127.0.0.1:{server.server_address[1]}",
                "rfc": rfc,
                "workbookGate": WORKBOOK_GATE,
                "workbookTask": workbook.id,
                "sampleTasks": list(SAMPLE_TASKS),
            })
            server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("locale", choices=("en", "zh"))
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve(), args.locale)
