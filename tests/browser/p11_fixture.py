"""Serve a built Studio with disposable Phase 11 run histories on loopback."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli_registry, guided_session
from vibebaton.db import StateStore
from vibebaton.plan_lint import lint_plan
from vibebaton.schemas import CriterionBinding, MilestoneSpec, PlanDAG, RunStatus, TaskSpec
from vibebaton.web_server import _briefing_cursors_path, _record_briefing_seen, create_server


EXPORT_TEST = "tests/test_csv_export_preserves_quoted_headers_and_non_ascii_file_names_in_downloads.py"
PREVIEW_TEST = "tests/test_export_preview.py"
CHECK_EXPORT = f"python -m unittest {EXPORT_TEST}"
CHECK_PREVIEW = f"python -m unittest {PREVIEW_TEST}"
PREVIEW_CRITERION = "The preview shows the selected columns."
EXPORT_CRITERION = "The download preserves the CSV headers."
RFC = (
    "# CSV export\n\n## Verification & Acceptance Criteria\n\n"
    f"1. {PREVIEW_CRITERION}\n2. {EXPORT_CRITERION}\n"
)


def export_plans() -> tuple[PlanDAG, PlanDAG, PlanDAG]:
    export = TaskSpec("M1-T01", "Export a CSV file", allowed_paths=["src/export.py", EXPORT_TEST, PREVIEW_TEST],
                      verify_cmd=CHECK_EXPORT)
    preview = TaskSpec("M1-T02", "Verify the preview", allowed_paths=["src/preview.py"],
                       depends_on=[export.id], verify_cmd="python -m unittest discover -s tests")
    milestone = MilestoneSpec("M1", "CSV export", tasks=[export], gate_commands=[CHECK_PREVIEW])
    bindings = [
        CriterionBinding("AC-1", 1, PREVIEW_CRITERION, [CHECK_PREVIEW], "model_proposed"),
        CriterionBinding("AC-2", 2, EXPORT_CRITERION, [CHECK_EXPORT], "model_proposed"),
    ]
    clean = PlanDAG("v1.0", "standard", [milestone], criterion_bindings=bindings)
    mixed = replace(clean, criterion_bindings=bindings[:1], milestones=[
        replace(milestone, gate_commands=[], tasks=[replace(export, allowed_paths=["src/export.py"]), preview]),
    ])
    updated = replace(clean, milestones=[replace(milestone, gate_commands=[CHECK_EXPORT], tasks=[
        replace(export, allowed_paths=["src/export.py", EXPORT_TEST], verify_cmd=CHECK_PREVIEW),
    ])])
    return mixed, clean, updated


def seed_runs(store: StateStore, repo: Path, credentials: Path) -> tuple[dict[str, str], int]:
    rfc = repo / ".baton" / "00_RFC.md"
    rfc.write_text(RFC, encoding="utf-8")
    for filename in (EXPORT_TEST, PREVIEW_TEST):
        file = repo / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()

    mixed, clean, updated = export_plans()
    cases = (
        ("historical", clean, ()),
        ("zero", clean, (clean,)),
        ("relinted", updated, (mixed, updated)),
        ("mixed", mixed, (mixed,)),
    )
    runs: dict[str, str] = {}
    for index, (case, plan, _reports) in enumerate(cases, 1):
        run_id = f"run-20261205-0800{index:02d}-cafe{index:02d}"
        runs[case] = store.create_run(repo, rfc, run_id=run_id)
        store.register_plan(run_id, plan)
        store.update_run_status(run_id, RunStatus.RUNNING if case == "mixed" else RunStatus.PAUSED)

    cursor = store.get_events_after(0)[-1]
    _record_briefing_seen(_briefing_cursors_path(credentials), str(repo), cursor["id"], time.time())
    for case, _plan, reports in cases:
        for report in reports:
            store.log_event(runs[case], "plan_lint_reported", payload=lint_plan(
                report, rfc_text=RFC, repo_path=repo, confirmed_bindings={}, lean=False,
            ))
    store.log_event(runs["historical"], "run_paused", message="Paused before the preview review")

    session = guided_session.default_session()
    session.update(active_stage="build", active_run_id=runs["mixed"], workspace_path=str(repo))
    guided_session.save_session(repo, session)

    report_event = store.get_events(runs["mixed"], limit=1)[-1]
    assert report_event["kind"] == "plan_lint_reported"
    return runs, report_event["id"]


def report_failure(store: StateStore, run_id: str) -> None:
    # The driver writes this after the report is visible in the open live timeline.
    if sys.stdin.readline().strip() == "fail-plan-check":
        store.log_event(run_id, "plan_lint_failed", message="Fixture could not read the RFC snapshot")


def serve(dist: Path, run_dir: Path) -> None:
    assert (dist / "index.html").is_file(), f"Studio build missing at {dist}"
    repo = run_dir / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "core.hooksPath=.git/hooks"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-qm", "Initialize fixture"], check=True)
    config = run_dir / "fixture.toml"
    config.write_text(
        '[notifications]\nenabled = false\n[pricing]\nauto_sync = false\n'
        '[providers.fixture]\ntype = "http"\nbase_url = "http://127.0.0.1:1"\napi_key_env = "P11_FIXTURE_KEY"\n'
        '[roles.bulk_worker]\nprovider = "fixture"\nmodel = "fixture"\n',
        encoding="utf-8",
    )
    credentials = run_dir / "credentials.json"
    scan = {"drivers": [], "http_api_keys_present": ["P11_FIXTURE_KEY"], "scanned_at": time.time()}
    with (
        create_server(repo, port=0, static_dir=dist, config_path=config, credentials_path=credentials) as server,
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
    ):
        runs, reported_id = seed_runs(server.store, repo, credentials)
        threading.Thread(target=report_failure, args=(server.store, runs["mixed"]), daemon=True).start()
        manifest = run_dir / "server.json"
        pending = manifest.with_suffix(".tmp")
        pending.write_text(json.dumps({
            "origin": f"http://127.0.0.1:{server.server_address[1]}",
            "runs": runs,
            "reportedEventId": reported_id,
        }), encoding="utf-8")
        pending.replace(manifest)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve())
