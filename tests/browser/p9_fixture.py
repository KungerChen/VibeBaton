"""Serve the built Studio against an isolated, deterministic Phase 9 workspace."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.test_cross_review_fullstack import A, B, C, PROVIDER, expected_snapshot, ready_panel
from tests.test_rfc_format_api import RecordingDispatcher
from vibebaton import cli_registry, model_catalog, rfc_format
from vibebaton.cli_runner import CLIResult
from vibebaton.engine import OrchestrationEngine
from vibebaton.rfc_checker import check_rfc_readiness
from vibebaton.web_server import _CanvasRequestHandler, create_server

MODELS = (A, B, C)
ROLES = (
    "brainstorm_and_final_gate", "tactical_planner", "milestone_reviewer",
    "micro_orchestrator", "critical_executor", "bulk_worker",
)
COMMAND = "python -m unittest"


@dataclass(frozen=True)
class Scenario:
    title: str
    goal: str
    clause: str
    excluded: str
    deliverables: tuple[str, ...]
    criterion: str
    retain: str
    conflicting: str
    reason: str
    verdict: str

    @property
    def draft(self) -> str:
        return (
            f"# {self.title}\n\n## Goals\n{self.goal}\n\n## Constraints\n{self.clause}\n\n"
            f"## Non-Goals\n{self.excluded}\n"
        )

    @property
    def ready(self) -> str:
        deliverables = "\n".join(f"- {text}" for text in self.deliverables)
        return (
            f"{self.draft}\n## Architecture & Deliverables\n{deliverables}\n\n"
            f"## Verification & Acceptance Criteria\n1. {self.criterion}\n\n"
            f"```bash\n{COMMAND}\n```\n"
        )

    def panel_outputs(self) -> dict[str, str]:
        decision = {
            "topic": self.title,
            "decision": self.verdict,
            "rule": "non_goal",
            "rule_text": self.clause,
            "adopted": ["seat_2-R1"],
            "turned_down": [{"proposal_id": "seat_2-R2", "reason": self.reason}],
        }
        return {
            "panel_seat_1": panel_report(findings=(self.clause,)),
            "panel_seat_2": panel_report(recommendations=(self.retain, self.conflicting)),
            "panel_seat_3": panel_report(findings=(self.deliverables[0],)),
            "panel-cross-review-1": f'- CHALLENGE seat_2-R2: {self.reason}\n  RFC: "{self.clause}"\n',
            "panel-cross-review-2": f'- ENDORSE seat_1-F1: {self.retain}\n  RFC: "{self.clause}"\n',
            "panel-cross-review-3": f"- CHALLENGE seat_2-R1: {self.conflicting}\n  REPO `README.md`\n",
            "panel_synthesizer": (
                f"# {self.title}\n\n{self.verdict}\n\n## Consultation Decisions\n```json\n"
                f"{json.dumps([decision], ensure_ascii=False)}\n```\n"
            ),
        }


SCENARIOS = {
    "en": Scenario(
        "Local draft export",
        "Let reviewers save a draft as Markdown. The acceptance check uses `python -m unittest`.",
        "Drafts leave the application only as local Markdown downloads.",
        "Cloud sync is outside this release.",
        (
            "Keep the Markdown editor.",
            "Show a read-only preview.",
            "Save the preview as UTF-8 Markdown.",
            "Restore the draft before adoption.",
            "Keep the mode labels bilingual.",
            "Verify downloads byte for byte.",
        ),
        "Export a draft and compare the saved bytes against the preview.",
        "Keep the Markdown download on the device.",
        "Upload the draft to a shared workspace after export.",
        "Uploading the draft conflicts with the RFC's local export scope.",
        "Keep Markdown export local.",
    ),
    "zh": Scenario(
        "草稿本地导出",
        "审阅者可以将草稿保存为 Markdown。验收命令为 `python -m unittest`。",
        "草稿仅通过本地 Markdown 下载导出。",
        "本期排除云端同步。",
        (
            "保留 Markdown 编辑器。",
            "展示只读预览。",
            "将预览保存为 UTF-8 Markdown。",
            "恢复采用前的草稿。",
            "保留双语模式标签。",
            "逐字节校验下载文件。",
        ),
        "导出草稿并逐字节核对下载文件与预览。",
        "保留设备本地的 Markdown 下载。",
        "导出后将草稿上传到共享工作区。",
        "上传草稿超出了 RFC 约定的本地导出范围。",
        "保留 Markdown 本地导出。",
    ),
}


def panel_report(*, findings: tuple[str, ...] = (), recommendations: tuple[str, ...] = ()) -> str:
    sections = (
        ("Findings", findings),
        ("Recommendations", recommendations),
        ("Risks & Open Questions", ()),
    )
    return "\n\n".join(f"## {heading}" + "".join(f"\n- {item}" for item in items)
                       for heading, items in sections) + "\n"


def write_json(path: Path, payload: dict[str, Any]) -> None:
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


def make_repo(root: Path) -> Path:
    root.mkdir()
    (root / "README.md").write_text("# Draft export fixture\n", encoding="utf-8")
    git = ["git", "-c", "core.hooksPath=.git/hooks", "-C", str(root)]
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "README.md"],
        ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Add fixture"],
    ):
        subprocess.run([*git, *args], check=True)

    baton = root / ".baton"
    baton.mkdir()
    config = baton / "baton.toml"
    config.write_text(
        f'[providers.{PROVIDER}]\ntype = "http"\nbase_url = "http://127.0.0.1:1"\n'
        'api_key_env = "GEMINI_API_KEY"\nmax_concurrency = 3\n'
        + "".join(f'\n[roles.{role}]\nprovider = "{PROVIDER}"\nmodel = "{B}@medium"\n' for role in ROLES),
        encoding="utf-8",
    )
    return config


def serve(dist: Path, run_dir: Path, scenario: Scenario) -> None:
    assert (dist / "index.html").is_file(), f"Studio build missing at {dist}"
    assert not check_rfc_readiness(scenario.draft)["safe_for_overnight"]
    assert check_rfc_readiness(scenario.ready)["safe_for_overnight"]
    config = make_repo(run_dir / "repo")
    lineup = {
        "roles": {role: PROVIDER for role in ROLES},
        "model_overrides": {role: f"{PROVIDER}:{B}@medium" for role in ROLES},
    }
    readiness = replace(ready_panel(MODELS), default_lineup=lineup, required_roles=ROLES)
    scan = {"drivers": [], "http_api_keys_present": ["GEMINI_API_KEY"], "scanned_at": time.time()}
    setup_lineup = {**lineup, "ready": True, "source": "http", "notes_en": "", "notes_zh": ""}

    format_dispatch = RecordingDispatcher(scenario.ready)

    def slow_format(*args: Any, **kwargs: Any) -> tuple[str, str]:
        time.sleep(2)
        return format_dispatch(*args, **kwargs)

    outputs = scenario.panel_outputs()
    dispatches: list[str] = []

    async def panel_dispatch(*_args: Any, **kwargs: Any) -> CLIResult:
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        dispatches.append(role)
        return CLIResult(
            status="ok", exit_code=0, stdout=outputs[role], stderr="", duration_sec=0.1, command=["fixture"],
        )

    def run_panel(run_id: str) -> None:
        try:
            engine = OrchestrationEngine(server.repo_path, server.loader, server.store,
                                         credentials_path=server.credentials_path)
            run = server.store.get_run(run_id)
            assert run is not None
            markdown = (server.repo_path / run["rfc_path"]).read_text(encoding="utf-8")
            # These private engine hooks stop the fixture at synthesis and read the persisted launch snapshot.
            asyncio.run(engine._ensure_panel_spec(run_id, markdown))
            selection = engine._guided_launch_selection(run_id)["panel"]
            write_json(run_dir / "panel.json", {
                "runId": run_id,
                "snapshot": selection["cross_review_snapshot"],
                "enabled": selection["cross_review"],
                "dispatches": dispatches,
                "formatCalls": len(format_dispatch.calls),
            })
        except Exception as exc:
            write_json(run_dir / "panel.json", {"error": repr(exc)})
            raise

    def spawn_panel(_repo: Path, _config: Path, run_id: str) -> int:
        threading.Thread(target=run_panel, args=(run_id,), daemon=True).start()
        return os.getpid()

    with (
        create_server(
            config.parent.parent, port=0, static_dir=dist, config_path=config,
            credentials_path=run_dir / "credentials.json", daemon_spawner=spawn_panel,
        ) as server,
        # These private handler hooks pin readiness and L0 output while the real HTTP handlers run.
        patch.object(_CanvasRequestHandler, "_readiness", return_value=readiness),
        patch.object(_CanvasRequestHandler, "_l0_dispatch", return_value=lambda _prompt: None),
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
        patch.object(cli_registry, "build_recommended_lineup", return_value=setup_lineup),
        patch.object(rfc_format, "dispatch_read_only", side_effect=slow_format),
        patch("vibebaton.engine.invoke_provider", side_effect=panel_dispatch),
    ):
        catalog = model_catalog.get_model_catalog(cache_path=run_dir / "models.json")
        catalog["models"] = list(readiness.catalog or ())
        catalog["cache"]["stale"] = False
        with patch.object(model_catalog, "get_model_catalog", return_value=catalog):
            write_json(run_dir / "server.json", {
                "origin": f"http://127.0.0.1:{server.server_address[1]}",
                "draft": scenario.draft,
                "expectedSnapshot": expected_snapshot(MODELS, 7),
                "clause": scenario.clause,
                "reason": scenario.reason,
                "verdict": scenario.verdict,
            })
            server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("locale", choices=SCENARIOS)
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve(), SCENARIOS[args.locale])
