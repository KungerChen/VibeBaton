"""Serve a built Studio with disposable Phase 13 assistant fixtures on loopback.

This fixture is manual acceptance evidence, not part of the automated gate.
Build Studio first, then run the driver with a fresh output directory:

    node tests/browser/p13_walkthrough.mjs DIST OUTPUT [en-light-1280x860]

The fixture owns a temporary repository, a temporary ``~/.vibebaton`` directory
(credentials and assistant settings) and a loopback Chat Completions stand-in.
It points ``HOME``, ``USERPROFILE``, ``XDG_CONFIG_HOME`` and ``GIT_CONFIG_GLOBAL``
at that temporary home before seeding, so the Git child processes of
``seed_runs`` never read the caller's user configuration.
It publishes ``server.json`` beside the run directory with the origin, run IDs,
failed task, receipt facts, model ID, readiness provider IDs and the stop-test
prompt. The driver writes ``offline`` to stdin to replace the assistant settings
with the empty defaults and then reloads the page for the offline guide.

Run records come from ``tests.assistant_fixtures.seed_runs``. The mock model
answers from the task receipt, so the driver can check the cited run, task,
command and exit code. The stop-test prompt receives one immediate SSE delta
followed by a delay, which keeps Stop available while the answer streams.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import assistant_mock_model, seed_runs
from tests.http_mock_server import MockResponse, RecordedRequest
from vibebaton import assistant_config, cli_registry, guided_session
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.web_server import create_server

STOP_PROMPT = "Wait for the stop test: keep reading the gate log until I stop."
STOP_MARKER = b"Wait for the stop test"
READY_PROVIDER = "p13_ready"
MISSING_PROVIDER = "p13_missing"
READY_KEY = "P13_READY_KEY"
MISSING_KEY = "P13_MISSING_KEY"

PROJECT_CONFIG = (
    "[notifications]\nenabled = false\n"
    "[pricing]\nauto_sync = false\n"
    f'[providers.{READY_PROVIDER}]\ntype = "http"\n'
    'base_url = "https://assistant-fixture.invalid/v1"\n'
    f'api_key_env = "{READY_KEY}"\n'
    f'[providers.{MISSING_PROVIDER}]\ntype = "http"\n'
    'base_url = "https://assistant-fixture.invalid/v1"\n'
    f'api_key_env = "{MISSING_KEY}"\n'
    "[roles.bulk_worker]\n"
    f'provider = "{READY_PROVIDER}"\nmodel = "fixture"\n'
)


def server_script(request: RecordedRequest, reply: MockResponse) -> MockResponse:
    """Delay the stop-test prompt after one visible delta; answer everything else normally."""
    if STOP_MARKER not in request.body:
        return reply
    return MockResponse(
        sse_chunks=[
            {"choices": [{"delta": {"content": "Reading the recorded gate receipt"}}]},
            {"choices": [{"delta": {"content": " before answering."}, "finish_reason": "stop"}]},
        ],
        chunk_delay_sec=4.0,
    )


def isolate_home(home: Path) -> None:
    """Point child processes at the fixture home so Git never reads the caller's config."""
    config = home / ".config"
    git_config = config / "git" / "config"
    git_config.parent.mkdir(parents=True, exist_ok=True)
    git_config.write_text("", encoding="utf-8")
    os.environ.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(config),
        "GIT_CONFIG_GLOBAL": str(git_config),
    })


def control(settings: Path, repo: Path) -> None:
    """Switch to the offline guide when the driver writes ``offline`` to stdin."""
    for line in sys.stdin:
        if line.strip() != "offline":
            continue
        # Reset the workbench first; the driver only polls the settings file before reloading.
        guided_session.save_session(repo, guided_session.default_session())
        assistant_config.save(AssistantConfig(), settings)
        print("assistant settings switched offline", flush=True)


def serve(dist: Path, run_dir: Path) -> None:
    assert (dist / "index.html").is_file(), f"Studio build missing at {dist}"
    run_dir.mkdir(parents=True, exist_ok=True)
    home = run_dir / "home"
    local = home / ".vibebaton"
    local.mkdir(parents=True, exist_ok=True)
    isolate_home(home)
    credentials = local / "credentials.json"
    credentials.write_text("{}\n", encoding="utf-8")
    settings = local / "assistant_config.json"
    repo = run_dir / "repo"
    repo.mkdir()
    config = run_dir / "fixture.toml"
    config.write_text(PROJECT_CONFIG, encoding="utf-8")
    scan = {"drivers": [], "http_api_keys_present": [READY_KEY], "scanned_at": time.time()}
    # No catalog refresh or host CLI scan may reach the real home or the network.
    os.environ["VIBEBATON_DISABLE_MODEL_SYNC"] = "1"
    with (
        patch.object(Path, "home", return_value=home),
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
        assistant_mock_model(server_script) as model,
        create_server(
            repo, port=0, static_dir=dist, config_path=config,
            credentials_path=credentials, assistant_config_path=settings,
        ) as server,
    ):
        runs = seed_runs(server.store, repo, credentials)
        session = guided_session.default_session()
        session.update(active_stage="build", active_run_id=runs.run_a, workspace_path=str(repo))
        guided_session.save_session(repo, session)
        api = ApiConfig(base_url=model.base_url, model="fixture")
        probe = ProbeResult(True, True, True, True, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(
            mode="api", api=api, probes={(api.base_url, api.model): probe},
        ), settings)
        threading.Thread(target=control, args=(settings, repo), daemon=True).start()
        manifest = run_dir / "server.json"
        pending = manifest.with_suffix(".tmp")
        pending.write_text(json.dumps({
            "origin": f"http://127.0.0.1:{server.server_address[1]}",
            "runs": {"a": runs.run_a, "b": runs.run_b},
            "failedTaskId": runs.failed_task_id,
            "verifyCommand": runs.verify_cmd,
            "exitCode": runs.exit_code,
            "stopPrompt": STOP_PROMPT,
            "assistantModel": "fixture",
            "readyProvider": READY_PROVIDER,
            "missingProvider": MISSING_PROVIDER,
        }), encoding="utf-8")
        pending.replace(manifest)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve())
