"""Exercise the built Studio and local API on a loopback server."""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import tomllib
import unittest
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from vibebaton import __version__, credentials
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus
from vibebaton.web_server import create_server

REPO = Path(__file__).resolve().parents[1]


@contextmanager
def _web_node_modules():
    modules = REPO / "web" / "node_modules"
    if modules.is_dir():
        yield
        return
    try:
        common = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        yield
        return
    source = Path(common).resolve().parent
    if source == REPO.resolve() or not (source / "web" / "node_modules").is_dir():
        yield
        return
    for name in ("package.json", "package-lock.json"):
        installed = source / "web" / name
        requested = REPO / "web" / name
        if requested.is_file() and (
            not installed.is_file()
            or requested.read_text(encoding="utf-8") != installed.read_text(encoding="utf-8")
        ):
            yield
            return
    from vibebaton.git_ops import _attach_shared_node_modules, _detach_shared_node_modules

    _attach_shared_node_modules(source, REPO)
    try:
        yield
    finally:
        _detach_shared_node_modules(REPO)


class WebFullStackTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = temp_dir / "repo"
        self.config_path = self.repo / ".baton" / "baton.toml"
        self.config_path.parent.mkdir(parents=True)
        shutil.copy2(REPO / "baton.example.toml", self.config_path)
        self.credentials_path = temp_dir / "credentials.json"
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)

    def start_server(self, static_dir: Path | None = None, daemon_spawner: Any = None) -> str:
        server = create_server(
            self.repo,
            host="127.0.0.1",
            port=0,
            static_dir=static_dir,
            daemon_spawner=daemon_spawner,
            credentials_path=self.credentials_path,
            provider_probe=partial(
                credentials.probe_role_or_provider,
                health_checker=Mock(return_value=(True, "CLI available")),
            ),
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/"

    def request_json(
        self, base: str, path: str, *, method: str = "GET", payload: dict[str, Any] | None = None,
        expected_status: int = 200,
    ) -> dict[str, Any]:
        request = Request(urljoin(base, path), method=method)
        if payload is not None:
            request.data = json.dumps(payload).encode("utf-8")
            request.add_header("Content-Type", "application/json")
        with urlopen(request, timeout=30) as response:
            self.assertEqual(response.status, expected_status)
            self.assertEqual(response.headers.get_content_type(), "application/json")
            body = json.load(response)
        self.assertIsInstance(body, dict)
        return body

    def test_serves_built_canvas_and_stage3_api(self) -> None:
        web_dir = REPO / "web"
        built_index = web_dir / "dist" / "index.html"
        if not built_index.is_file():
            with _web_node_modules():
                subprocess.run(
                    ["npm.cmd" if os.name == "nt" else "npm", "run", "build"],
                    cwd=web_dir,
                    check=True,
                    timeout=120,
                )

        base = self.start_server()
        with urlopen(base, timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/html")
            index = response.read()
        self.assertEqual(index, built_index.read_bytes())
        self.assertIn(b'id="root"', index)
        self.assertIn(b'href="./favicon.svg?v=', index)
        self.assertIn(b'href="./favicon.ico?v=', index)

        with urlopen(urljoin(base, "./favicon.svg"), timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/svg+xml")
            svg_bytes = response.read()
        self.assertIn(b"<svg", svg_bytes)

        with urlopen(urljoin(base, "./favicon.ico"), timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/x-icon")
            ico_bytes = response.read()
        self.assertEqual(ico_bytes, (web_dir / "public" / "favicon.ico").read_bytes())
        reserved, icon_type, count = struct.unpack("<HHH", ico_bytes[:6])
        self.assertEqual((reserved, icon_type), (0, 1))
        self.assertGreater(count, 0)

        script = re.search(r"""<script\b[^>]*\bsrc=["'](\./assets/[^"']+\.js)["']""", index.decode("utf-8"))
        if script is None:
            self.fail("Expected a relative JavaScript asset in the built index")
        asset_path = script.group(1)
        with urlopen(urljoin(base, asset_path), timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(response.headers.get_content_type(), {"text/javascript", "application/javascript"})
            asset = response.read()
        self.assertTrue(asset)
        self.assertEqual(asset, (built_index.parent / asset_path).read_bytes())
        self.assertEqual(self.request_json(base, "/api/health")["version"], __version__)

        presets = self.request_json(base, "/api/presets")["presets"]
        self.assertEqual(len(presets), 8)
        for preset in presets:
            with self.subTest(preset_id=preset["id"]):
                missing = preset["missing_providers"]
                self.assertIsInstance(missing, list)
                self.assertIs(preset["host_ready"], not missing)
        readiness = {preset["id"]: preset["missing_providers"] for preset in presets}
        self.assertEqual(readiness["codex_only_3tier"], [])
        self.assertEqual(readiness["deepseek_bulk_factory"], [])
        self.assertIn("opencode_cli", next(p["required_providers"] for p in presets if p["id"] == "deepseek_bulk_factory"))
        panel = [preset["id"] for preset in presets if preset["category"] == "panel"]
        self.assertEqual(panel, ["specialist_panel"])

        config = self.request_json(base, "/api/config/roles")
        self.assertEqual(config["budget_profile"], "balanced")
        catalog = config["model_catalog"]
        self.assertIsInstance(catalog, list)
        self.assertTrue(any(model["provider"] == "codex_sub" and model["ready"] is True for model in catalog))
        updated = self.request_json(
            base, "/api/config/budget", method="PUT", payload={"budget_profile": "eco"}
        )
        self.assertEqual(updated, {"budget_profile": "eco", "model_catalog": catalog})
        self.assertEqual(self.request_json(base, "/api/config/roles"), {**config, **updated})
        stored_config = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(stored_config["policies"]["budget_profile"], "eco")

        rfc = (
            "## Goal\nVerify the release integration gate.\n\n"
            "## Constraints\nUse a loopback server and temporary credentials.\n\n"
            "## Acceptance\n```sh\npython -m unittest discover -s tests -v\n```\n"
        )
        readiness = self.request_json(base, "/api/rfc/check", method="POST", payload={"rfc_markdown": rfc})
        self.assertIs(readiness["safe_for_overnight"], True)
        self.assertEqual(readiness["missing_sections"], [])
        self.assertEqual(readiness["detected_commands"], ["python -m unittest"])

    def test_built_studio_serves_session_and_lineage_loop(self) -> None:
        self.enterContext(all_ready_host())
        built_index = REPO / "web" / "dist" / "index.html"
        if not built_index.is_file():
            with _web_node_modules():
                subprocess.run(
                    ["npm.cmd" if os.name == "nt" else "npm", "run", "build", "--", "--configLoader", "runner"],
                    cwd=REPO / "web", check=True, timeout=120,
                )

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args], cwd=self.repo, check=True, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ).stdout.strip()

        os.environ.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})  # restored by setUp
        git("init", "-q", "-b", "main")
        git("config", "user.name", "Studio Test")
        git("config", "user.email", "studio-test@example.invalid")
        git("commit", "--allow-empty", "-q", "-m", "initial")
        a = git("rev-parse", "HEAD")
        spawns: list[str] = []
        def spawn(_repo: Path, _config: Path, run_id: str) -> int:
            spawns.append(run_id)
            return 12345

        base = self.start_server(daemon_spawner=spawn)
        with urlopen(base, timeout=30) as response:
            self.assertEqual(response.read(), built_index.read_bytes())
        saved = self.request_json(base, "/api/guided/session", method="PUT", payload={"session": {
            "active_stage": "blueprint", "brainstorm": {"latest_rfc_draft": "# Blueprint\n"},
            "workflow": {"mode": "overnight"},
        }})["session"]
        self.assertEqual(saved["brainstorm"]["latest_rfc_draft"], "# Blueprint\n")
        launch = {"rfc_markdown": "# Blueprint\n", "launch_request_id": "fullstack-one"}
        first = self.request_json(base, "/api/runs/start", method="POST", payload=launch, expected_status=201)["run_id"]
        replay = self.request_json(base, "/api/runs/start", method="POST", payload=launch)
        self.assertEqual((replay["run_id"], replay["reused"]), (first, True))
        self.assertEqual(spawns, [first])
        self.assertEqual(self.request_json(base, "/api/guided/session")["session"]["active_run_id"], first)

        store = StateStore(self.repo / ".baton" / "state.sqlite")
        def settle(run_id: str, contents: str) -> str:
            fx.legacy_sample(store, run_id)
            git("checkout", "-q", f"baton/runs/{run_id}")
            (self.repo / "feature.txt").write_text(contents, encoding="utf-8")
            git("add", "-f", "feature.txt")
            git("commit", "-q", "-m", contents)
            sha = git("rev-parse", "HEAD")
            git("checkout", "-q", "main")
            store.set_run_result_sha(run_id, sha)
            store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
            return sha

        b = settle(first, "first")
        stopped = self.request_json(base, f"/api/runs/{first}/stop-and-replan", method="POST", payload={})
        self.assertEqual((stopped["status"], stopped["current_sha"]), ("SUPERSEDED", b))
        self.assertEqual(self.request_json(base, "/api/guided/session")["session"]["active_stage"], "blueprint")
        child = self.request_json(base, f"/api/runs/{first}/request-changes", method="POST",
                                  payload={"note": "Revise the blueprint"})["revision_run_id"]
        self.assertEqual(self.request_json(base, "/api/guided/session")["session"]["active_run_id"], child)
        child_run = self.request_json(base, f"/api/runs/{child}")["run"]
        self.assertEqual((child_run["parent_run_id"], child_run["start_sha"]), (first, b))
        c = settle(child, "second")
        self.assertNotEqual(c, b)
        rolled = self.request_json(base, f"/api/runs/{child}/rollback", method="POST",
                                   payload={"mode": "revert_revision"})
        self.assertEqual(rolled["restored_to"], b)
        self.assertEqual(git("rev-parse", f"baton/runs/{child}"), b)
        self.assertEqual(git("rev-parse", "main"), a)
        restored = self.request_json(base, "/api/guided/session")["session"]
        self.assertEqual((restored["active_stage"], restored["active_run_id"]), ("signoff", child))
        store.update_run_status(child, RunStatus.READY_FOR_FINAL_GATE)
        approved = self.request_json(base, f"/api/runs/{child}/finalize", method="POST", payload={"action": "approve"})
        self.assertEqual((approved["status"], git("rev-parse", "main")), ("COMPLETED", b))
        undone = self.request_json(base, f"/api/runs/{child}/rollback", method="POST", payload={"mode": "undo"})
        self.assertEqual((undone["restored_to"], git("rev-parse", "main")), (a, a))

    def test_serves_multi_resolution_favicon(self) -> None:
        public_dir = REPO / "web" / "public"
        with urlopen(urljoin(self.start_server(static_dir=public_dir), "favicon.ico"), timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/x-icon")
            ico_bytes = response.read()
        self.assertEqual(ico_bytes, (public_dir / "favicon.ico").read_bytes())

        reserved, icon_type, count = struct.unpack_from("<HHH", ico_bytes)
        self.assertEqual((reserved, icon_type), (0, 1))
        required_sizes = {16, 24, 32, 40, 48, 64, 128, 256}
        self.assertGreaterEqual(count, len(required_sizes))
        directory_end = 6 + count * 16
        self.assertGreaterEqual(len(ico_bytes), directory_end)
        sizes = set()
        for index in range(count):
            width, height, _, _, _, _, length, offset = struct.unpack_from(
                "<BBBBHHII", ico_bytes, 6 + index * 16
            )
            size = (width or 256, height or 256)
            sizes.add(size)
            with self.subTest(frame=index, size=size):
                self.assertGreater(length, 0)
                self.assertGreaterEqual(offset, directory_end)
                self.assertLessEqual(offset + length, len(ico_bytes))
        self.assertTrue({(size, size) for size in required_sizes}.issubset(sizes))

    def test_live_snapshot_exposes_exact_billing_and_conflict_counts(self) -> None:
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        run_id = store.create_run(self.repo, self.repo / "rfc.md")
        store.log_event(
            run_id,
            "role_completed",
            actor="bulk_worker:flash",
            payload={
                "role": "bulk_worker",
                "provider": "deepseek_http",
                "model": "flash",
                "duration_sec": 2.0,
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "cached_tokens": 40,
                "cost_usd": 0.0125,
            },
        )
        store.log_event(run_id, "merge_conflict_detected", task_id="M1-T1")
        store.log_event(run_id, "merge_conflict_resolved", task_id="M1-T1")
        store.log_event(run_id, "merge_conflict_detected", task_id="M1-T2")
        store.log_event(run_id, "merge_conflict_failed", task_id="M1-T2")

        stream_url = urljoin(self.start_server(), "/api/runs/stream?once=1")
        with urlopen(stream_url, timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            self.assertEqual(response.readline(), b"event: snapshot\n")
            data = response.readline()
        self.assertTrue(data.startswith(b"data: "))
        snapshot = json.loads(data.removeprefix(b"data: "))
        self.assertEqual(snapshot["run"]["id"], run_id)
        telemetry = snapshot["telemetry"]
        self.assertIs(telemetry["billing"]["has_exact_billing"], True)
        self.assertEqual(
            telemetry["billing"],
            {
                "total_prompt_tokens": 120,
                "total_completion_tokens": 30,
                "total_cached_tokens": 40,
                "total_tokens": 150,
                "total_cost_usd": 0.0125,
                "has_exact_billing": True,
                "total_calls": 1,
                "reported_calls": 1,
            },
        )
        self.assertEqual(
            telemetry["conflicts"],
            {"conflicts_detected": 2, "conflicts_auto_resolved": 1, "conflicts_failed": 1},
        )

    def test_empty_static_directory_serves_build_notice(self) -> None:
        empty = self.repo / "empty"
        empty.mkdir()
        with urlopen(self.start_server(static_dir=empty), timeout=30) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"npm.cmd run build", response.read())


if __name__ == "__main__":
    unittest.main()
