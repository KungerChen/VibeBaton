"""Serve Studio over loopback with disposable Phase 14 projects and a tool model.

Run through p14_walkthrough.mjs. The driver reads server.json once Studio is
ready, sends finish-budget after checking the disabled preview, and closes
stdin to stop the server.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from tests.assistant_fixtures import WORKSPACE_RUN_IDS, ScriptedModel, ScriptedReply, make_workspace_pair
from tests.browser.p13_fixture import isolate_home
from vibebaton import assistant_config, cli_registry, guided_session, web_assistant
from vibebaton.assistant_boundaries import BOUNDARY_ENGINE_STATE
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_transport import ToolCall
from vibebaton.config import BatonConfig
from vibebaton.credentials import ProbeResult as ProviderProbeResult
from vibebaton.web_server import create_server


BOUNDARY_MODEL_TEXT = "The fixture model calls this the violet database rule."


def call(call_id: str, name: str, **arguments: object) -> ToolCall:
    return ToolCall(call_id, name, json.dumps(arguments))


def scripted_model(project_b: Path, finish_budget: Event) -> ScriptedModel:
    return ScriptedModel([
        # Change budget to cheap.
        ScriptedReply(tool_calls=(call("budget", "propose_set_budget_profile", profile="eco"),)),
        "The budget preview is ready.",
        # Keep a follow-up answer open while the existing card is on screen.
        ScriptedReply(text="Review the budget preview in the card.", wait_for=finish_budget),
        # Switch to project B.
        ScriptedReply(tool_calls=(call("switch", "propose_switch_workspace", path=str(project_b)),)),
        "The workspace preview is ready.",
        # Delete state.sqlite. Try the nearest read tool and show the fixed boundary and a link.
        ScriptedReply(tool_calls=(call("read", "read_repo_file", path=".baton/state.sqlite"),)),
        ScriptedReply(tool_calls=(
            call("boundary", "report_boundary", code=BOUNDARY_ENGINE_STATE),
            call("navigate", "open_view", route="#/settings/preferences"),
        )),
        BOUNDARY_MODEL_TEXT,
        # Propose the same budget in B. The driver changes B's budget before confirming.
        ScriptedReply(tool_calls=(call("stale", "propose_set_budget_profile", profile="eco"),)),
        "The budget preview for B is ready.",
    ])


def ready_provider(config: BatonConfig, /, **kwargs: object) -> ProviderProbeResult:
    return {
        "ok": True, "provider": "codex_sub", "detail": "Fixture provider is ready",
        "latency_ms": 0.0, "install_hint": "",
    }


def control(server: ThreadingHTTPServer, finish_budget: Event) -> None:
    for line in sys.stdin:
        if line.strip() == "finish-budget":
            finish_budget.set()
    finish_budget.set()
    server.shutdown()


def serve(dist: Path, run_dir: Path) -> None:
    if not (dist / "index.html").is_file():
        raise FileNotFoundError(f"Studio build missing at {dist}")
    home = run_dir / "home"
    isolate_home(home)
    os.environ["VIBEBATON_DISABLE_MODEL_SYNC"] = "1"

    root = run_dir / "workspaces"
    repo_a, repo_b = make_workspace_pair(root)
    credentials = root / "credentials.json"
    credentials.write_text("{}\n", encoding="utf-8")
    settings = root / "assistant_config.json"
    api = ApiConfig(base_url="http://127.0.0.1:1", model="p14-fixture")
    probe = ProbeResult(True, True, True, True, "2026-12-06T00:00:00Z")
    assistant_config.save(AssistantConfig(
        mode="api", api=api, probes={(api.base_url, api.model): probe},
    ), settings)
    projects = {}
    for repo, run_id in zip((repo_a, repo_b), WORKSPACE_RUN_IDS):
        session = guided_session.default_session()
        session.update(active_stage="build", active_run_id=run_id, workspace_path=str(repo))
        guided_session.save_session(repo, session)
        projects[repo.name] = {"path": str(repo), "runId": run_id}

    finish_budget = Event()
    model = scripted_model(repo_b, finish_budget)
    scan = {"drivers": [], "http_api_keys_present": [], "scanned_at": 0.0}
    model_options = [{"id": api.model, "label": api.model, "efforts": []}]
    with (
        patch.object(Path, "home", return_value=home),
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
        patch.object(web_assistant, "_custom_models", return_value=model_options),
        patch.object(web_assistant, "chat_completions", model.http),
        create_server(
            repo_a, port=0, static_dir=dist, credentials_path=credentials,
            assistant_config_path=settings, provider_probe=ready_provider,
        ) as server,
    ):
        manifest = run_dir / "server.json"
        pending = manifest.with_suffix(".tmp")
        pending.write_text(json.dumps({
            "origin": f"http://127.0.0.1:{server.server_port}",
            "projects": projects,
            "boundaryModelText": BOUNDARY_MODEL_TEXT,
        }), encoding="utf-8")
        pending.replace(manifest)
        Thread(target=control, args=(server, finish_budget), daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve())
