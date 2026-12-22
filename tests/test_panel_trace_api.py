"""Red-first HTTP API contract tests for Studio Workbench Phase 8 — Milestone 2 (Panel Trace in Studio).

Implements P1–P15 from the frozen Milestone 2 Contract Specification using stdlib ``unittest`` only.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.client import HTTPMessage
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from vibebaton import case_export, credentials, evidence, panel, report, web_server
from vibebaton.config import BatonConfig
from vibebaton.db import StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec
from vibebaton.web_server import ROUTES, create_server

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "baton.example.toml"
DEV_ORIGIN = "http://localhost:5173"


def _fake_provider_probe(
    config: BatonConfig,
    *,
    provider: str | None = None,
    role: str | None = None,
    model: str | None = None,
    credentials_path: Path | None = None,
) -> credentials.ProbeResult:
    role_config = config.roles.get(role) if role is not None else None
    target = provider or (role_config.provider if role_config else "")
    ok = target in {"codex_sub", "dsh_opencode", "host_native"}
    return {
        "ok": ok,
        "provider": target,
        "detail": "CLI available" if ok else "CLI unavailable",
        "latency_ms": 0.25,
        "install_hint": "" if ok else "Check PATH",
    }


class _PanelTraceApiTestCase(unittest.TestCase):
    """Isolated loopback VibeBatonWebServer fixture for panel-trace API tests."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.repo = Path(temp_dir.name).resolve()
        self.config_path = self.repo / ".baton" / "baton.toml"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(EXAMPLE_CONFIG, self.config_path)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")

        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        os.environ["VIBEBATON_DEV_ORIGINS"] = DEV_ORIGIN
        self.provider_probe = Mock(side_effect=_fake_provider_probe)
        self.spawn_calls: list[tuple[Path, Path, str]] = []

        self.server = create_server(
            self.repo,
            port=0,
            daemon_spawner=self._fake_spawner,
            credentials_path=self.credentials_path,
            provider_probe=self.provider_probe,
        )
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def _fake_spawner(self, repo_path: Path, config_path: Path, run_id: str) -> int:
        self.spawn_calls.append((repo_path, config_path, run_id))
        return 4242

    def _request_raw(self, path: str, method: str = "GET") -> tuple[int, HTTPMessage, bytes]:
        request = Request(self.base + path, headers={"Origin": DEV_ORIGIN}, method=method)
        try:
            response = urlopen(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def get(self, path: str) -> tuple[int, HTTPMessage, Any]:
        status, headers, raw = self._request_raw(path, method="GET")
        content_type = headers.get_content_type()
        if raw and content_type == "application/json":
            body: Any = json.loads(raw)
        elif raw and content_type.startswith("text/"):
            body = raw.decode(headers.get_content_charset() or "utf-8")
        else:
            body = raw
        return status, headers, body

    def _create_run(self, *, mode: str = "overnight") -> tuple[str, Path]:
        rfc = self.repo / "00_RFC.md"
        rfc.write_text("# Demo RFC\n\n## Goals\n\nShip panel trace.\n", encoding="utf-8")
        run_id = self.store.create_run(self.repo, rfc, mode=mode)
        run_dir = self.repo / ".baton" / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_id, run_dir

    def _seed_panel_run(
        self,
        *,
        with_trace: bool = True,
        ux_text: str | None = None,
        safety_text: str | None = None,
        master_spec_text: str | None = None,
    ) -> tuple[str, Path, dict[str, Any]]:
        run_id, run_dir = self._create_run(mode="overnight")
        panel_dir = run_dir / "panel"
        panel_dir.mkdir(parents=True, exist_ok=True)

        ux_report = ux_text if ux_text is not None else (
            "## Findings\n"
            "- Button copy lacks context — src/app.py:1\n\n"
            "## Recommendations\n"
            "- Clarify error banner — README.md\n\n"
            "## Risks & Open Questions\n"
            "- None\n"
        )
        safety_report = safety_text if safety_text is not None else (
            "## Findings\n"
            "- Path check uses resolve — src/app.py:1\n\n"
            "## Recommendations\n"
            "- None\n\n"
            "## Risks & Open Questions\n"
            "- Symlink edge case — src/missing.py\n"
        )
        spec_text = master_spec_text if master_spec_text is not None else "# Master Spec\n\nSynthesized guidance.\n"

        (panel_dir / "ux_copy.md").write_text(ux_report, encoding="utf-8")
        (panel_dir / "safety.md").write_text(safety_report, encoding="utf-8")
        (panel_dir / "broken.md").write_text("stale partial output", encoding="utf-8")
        (panel_dir / "master_spec.md").write_text(spec_text, encoding="utf-8")

        self.store.log_event(run_id, "panel_started", message="Starting panel", payload={"member_count": 3})
        self.store.log_event(
            run_id,
            "panel_member_completed",
            actor="panel_ux_copy:sonnet",
            payload={
                "member_id": "ux_copy",
                "perspective": "UX & Copy",
                "provider": "claude_sub",
                "model": "sonnet@high",
                "ok": True,
                "duration_sec": 1.2,
                "cost_usd": 0.01,
            },
        )
        self.store.log_event(
            run_id,
            "panel_member_completed",
            actor="panel_safety:gpt-6.2-sol",
            payload={
                "member_id": "safety",
                "perspective": "Source & Safety",
                "provider": "codex_sub",
                "model": "gpt-6.2-sol@high",
                "ok": True,
                "duration_sec": 1.5,
                "cost_usd": 0.02,
            },
        )
        self.store.log_event(
            run_id,
            "panel_member_completed",
            actor="panel_broken:haiku",
            payload={
                "member_id": "broken",
                "perspective": "Broken Member",
                "provider": "claude_sub",
                "model": "haiku",
                "ok": False,
                "error": "CLI exited with status 2",
                "duration_sec": 0.3,
            },
        )
        self.store.log_event(
            run_id,
            "panel_synthesized",
            actor="panel_synthesizer:sonnet",
            payload={"provider": "claude_sub", "model": "sonnet@high", "duration_sec": 0.9},
        )

        trace = panel.build_panel_trace(
            members=[
                {
                    "member_id": "ux_copy",
                    "perspective": "UX & Copy",
                    "provider": "claude_sub",
                    "model": "sonnet@high",
                    "ok": True,
                    "error": "",
                    "text": ux_report,
                },
                {
                    "member_id": "safety",
                    "perspective": "Source & Safety",
                    "provider": "codex_sub",
                    "model": "gpt-6.2-sol@high",
                    "ok": True,
                    "error": "",
                    "text": safety_report,
                },
                {
                    "member_id": "broken",
                    "perspective": "Broken Member",
                    "provider": "claude_sub",
                    "model": "haiku",
                    "ok": False,
                    "error": "CLI exited with status 2",
                    "text": "",
                },
            ],
            raw_decisions=json.dumps([
                {
                    "topic": "Error banner wording",
                    "decision": "Use concise error banner from UX.",
                    "rule": "ux_refinement",
                    "rule_text": "Keep inline errors concise",
                    "adopted": ["ux_copy-R1"],
                    "turned_down": [{"proposal_id": "safety-Q1", "reason": "Handled at server boundary"}],
                }
            ]),
            path_exists=lambda rel: (self.repo / rel).is_file(),
        )

        if with_trace:
            (panel_dir / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
            self.store.log_event(
                run_id,
                "panel_trace_recorded",
                payload={
                    "decisions_status": trace["decisions_status"],
                    "proposal_count": trace["proposal_count"],
                    "decision_count": trace["decision_count"],
                    "disagreement_count": trace["disagreement_count"],
                },
            )
        return run_id, run_dir, trace


class TestPanelTraceApi(_PanelTraceApiTestCase):
    def test_p01_unknown_run_returns_404(self) -> None:
        for unknown_id in ("missing-run", ".."):
            with self.subTest(unknown_id=unknown_id):
                status, _, body = self.get(f"/api/runs/{unknown_id}/panel-trace")
                self.assertEqual(status, 404)
                self.assertEqual(body, {"error": f"Unknown run {unknown_id!r}"})

    def test_p02_non_panel_run_ignores_stray_trace_on_disk(self) -> None:
        run_id, run_dir = self._create_run(mode="panel")
        panel_dir = run_dir / "panel"
        panel_dir.mkdir(parents=True, exist_ok=True)
        (panel_dir / "trace.json").write_text(
            json.dumps({
                "version": 1,
                "decisions_status": "valid",
                "decisions_valid": True,
                "decisions_error": "",
                "members": [],
                "decisions": [],
                "proposal_count": 0,
                "decision_count": 0,
                "disagreement_count": 0,
            }),
            encoding="utf-8",
        )
        (panel_dir / "ux_copy.md").write_text("should not be read", encoding="utf-8")
        (panel_dir / "master_spec.md").write_text("should not be read", encoding="utf-8")
        self.store.log_event(run_id, "run_created", message="Created without panel events")

        status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "run_id": run_id,
                "has_panel": False,
                "has_trace": False,
                "trace": None,
                "reports": {},
                "master_spec": None,
            },
        )

    def test_p03_panel_run_valid_trace_returns_ok_reports_and_master_spec(self) -> None:
        run_id, run_dir, trace = self._seed_panel_run(with_trace=True)
        panel_dir = run_dir / "panel"
        ux_bytes = (panel_dir / "ux_copy.md").stat().st_size
        safety_bytes = (panel_dir / "safety.md").stat().st_size
        spec_bytes = (panel_dir / "master_spec.md").stat().st_size

        status, headers, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], DEV_ORIGIN)
        self.assertEqual(
            set(body),
            {"run_id", "has_panel", "has_trace", "trace", "reports", "master_spec"},
        )
        self.assertEqual(body["run_id"], run_id)
        self.assertIs(body["has_panel"], True)
        self.assertIs(body["has_trace"], True)
        self.assertEqual(body["trace"], trace)
        self.assertEqual(set(body["reports"]), {"ux_copy", "safety"})
        self.assertNotIn("broken", body["reports"])
        self.assertEqual(
            body["reports"]["ux_copy"],
            {
                "text": (panel_dir / "ux_copy.md").read_text(encoding="utf-8"),
                "truncated": False,
                "bytes": ux_bytes,
            },
        )
        self.assertEqual(
            body["reports"]["safety"],
            {
                "text": (panel_dir / "safety.md").read_text(encoding="utf-8"),
                "truncated": False,
                "bytes": safety_bytes,
            },
        )
        self.assertEqual(
            body["master_spec"],
            {
                "text": (panel_dir / "master_spec.md").read_text(encoding="utf-8"),
                "truncated": False,
                "bytes": spec_bytes,
            },
        )

    def test_optional_cross_review_fields_round_trip_with_the_version_one_trace(self) -> None:
        run_id, run_dir, trace = self._seed_panel_run(with_trace=True)
        route = f"/api/runs/{run_id}/panel-trace"
        status, _, historical = self.get(route)
        self.assertEqual(status, 200)
        self.assertEqual(historical["trace"], trace)
        self.assertNotIn("cross_review", historical["trace"])

        target = next(p for p in trace["members"][0]["proposals"] if p["id"] == "ux_copy-R1")
        target["peer_reviews"] = [{
            "reviewer_member_id": "safety", "reviewer_model": "gpt-6.2-sol", "proposal_id": "ux_copy-R1",
            "verdict": "challenge", "reason": "The RFC keeps sensitive detail local.",
            "evidence": [{"source": "rfc", "quote": "Keep sensitive detail local."}],
        }]
        trace["cross_review"] = {"enabled": True}
        trace["cross_review_diagnostics"] = [{
            "reviewer_member_id": "safety", "reviewer_model": "gpt-6.2-sol", "proposal_id": "ux_copy-R1",
            "code": "code_content_unverified", "text": "Path-only claim about src/app.py",
        }]
        panel_dir = run_dir / "panel"
        (panel_dir / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
        review_path = panel_dir / "cross_reviews" / "1.md"
        review_path.parent.mkdir()
        review_path.write_text("Raw second-round response", encoding="utf-8")
        self.store.log_event(run_id, panel.PANEL_CROSS_REVIEW_COMPLETED, payload={
            "run_id": run_id, "index": 1, "member_id": "safety", "model": "gpt-6.2-sol@high",
            "ok": True, "output_path": str(review_path),
        })

        status, _, current = self.get(route)
        self.assertEqual(status, 200)
        self.assertEqual(current, {**historical, "trace": trace})

    def test_p04_pre_phase8_panel_run_without_trace_returns_shape_b(self) -> None:
        run_id, _, _ = self._seed_panel_run(with_trace=False)

        status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "run_id": run_id,
                "has_panel": True,
                "has_trace": False,
                "trace": None,
                "reports": {},
                "master_spec": None,
            },
        )

    def test_p05_corrupt_trace_returns_shape_b(self) -> None:
        run_id, run_dir, valid_trace = self._seed_panel_run(with_trace=True)
        trace_path = run_dir / "panel" / "trace.json"

        cases: list[tuple[str, str]] = [
            ("invalid json", "{not valid json"),
            ("wrong version", json.dumps({**valid_trace, "version": 2})),
            ("members not a list", json.dumps({**valid_trace, "members": {}})),
            ("decisions not a list", json.dumps({**valid_trace, "decisions": {}})),
            ("unknown decisions_status", json.dumps({**valid_trace, "decisions_status": "unknown_status"})),
            ("oversized trace", " " * (evidence.ARTIFACT_MAX_BYTES + 16) + json.dumps(valid_trace)),
        ]
        for label, raw_trace in cases:
            with self.subTest(case=label):
                trace_path.write_text(raw_trace, encoding="utf-8")
                status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
                self.assertEqual(status, 200)
                self.assertEqual(
                    body,
                    {
                        "run_id": run_id,
                        "has_panel": True,
                        "has_trace": False,
                        "trace": None,
                        "reports": {},
                        "master_spec": None,
                    },
                )

    def test_p06_oversized_report_is_bounded_and_marked_truncated(self) -> None:
        oversized = "A" * (evidence.ARTIFACT_MAX_BYTES + 512)
        run_id, run_dir, _ = self._seed_panel_run(with_trace=True, ux_text=oversized)
        expected_size = (run_dir / "panel" / "ux_copy.md").stat().st_size

        status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        ux_report = body["reports"]["ux_copy"]
        self.assertIs(ux_report["truncated"], True)
        self.assertEqual(ux_report["bytes"], expected_size)
        self.assertLessEqual(len(ux_report["text"].encode("utf-8")), evidence.ARTIFACT_MAX_BYTES)
        self.assertEqual(ux_report["text"], oversized[: evidence.ARTIFACT_MAX_BYTES])

    def test_p07_oversized_master_spec_is_bounded_and_marked_truncated(self) -> None:
        oversized = "M" * (evidence.ARTIFACT_MAX_BYTES + 1024)
        run_id, run_dir, _ = self._seed_panel_run(with_trace=True, master_spec_text=oversized)
        expected_size = (run_dir / "panel" / "master_spec.md").stat().st_size

        status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        spec = body["master_spec"]
        self.assertIs(spec["truncated"], True)
        self.assertEqual(spec["bytes"], expected_size)
        self.assertLessEqual(len(spec["text"].encode("utf-8")), evidence.ARTIFACT_MAX_BYTES)
        self.assertEqual(spec["text"], oversized[: evidence.ARTIFACT_MAX_BYTES])

    def test_p08_query_injection_is_ignored(self) -> None:
        secret = self.repo / "secret.txt"
        secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")
        run_id, _, _ = self._seed_panel_run(with_trace=True)

        status_plain, _, raw_plain = self._request_raw(f"/api/runs/{run_id}/panel-trace")
        status_query, _, raw_query = self._request_raw(
            f"/api/runs/{run_id}/panel-trace?path=../../secret.txt&file=/etc/passwd"
        )
        self.assertEqual(status_plain, 200)
        self.assertEqual(status_query, 200)
        self.assertEqual(raw_query, raw_plain)
        self.assertEqual(json.loads(raw_query), json.loads(raw_plain))
        self.assertNotIn(b"TOP_SECRET_VALUE", raw_query)

    def test_p09_path_traversal_and_extra_segments_return_404(self) -> None:
        secret = self.repo / ".baton" / "runs" / "secret.txt"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("FOREIGN_SECRET", encoding="utf-8")
        run_id, _, _ = self._seed_panel_run(with_trace=True)

        for path in (
            f"/api/runs/{run_id}/panel-trace/../../x",
            "/api/runs/..%2F..%2Fsecret/panel-trace",
            f"/api/runs/{run_id}/panel-trace/extra",
        ):
            with self.subTest(path=path):
                status, _, raw = self._request_raw(path)
                self.assertEqual(status, 404)
                self.assertNotIn(b"FOREIGN_SECRET", raw)

    def test_p10_tampered_member_id_and_report_file_cannot_read_outside_panel(self) -> None:
        secret = self.repo / "secret.txt"
        secret.write_text("OUTSIDE_SECRET_PAYLOAD", encoding="utf-8")
        run_id, run_dir, trace = self._seed_panel_run(with_trace=True)

        tampered_id = "../../secret"
        self.store.log_event(
            run_id,
            "panel_member_completed",
            actor="panel_tampered:sonnet",
            payload={
                "member_id": tampered_id,
                "perspective": "Tampered",
                "provider": "claude_sub",
                "model": "sonnet",
                "ok": True,
            },
        )
        trace["members"].append({
            "member_id": tampered_id,
            "perspective": "Tampered",
            "provider": "claude_sub",
            "model": "sonnet",
            "ok": True,
            "error": "",
            "structured": False,
            "report_file": "../../../secret.txt",
            "proposals": [],
        })
        # Also verify report_file on a valid member is ignored in favor of <member_id>.md.
        trace["members"][0]["report_file"] = "../../../secret.txt"
        (run_dir / "panel" / "trace.json").write_text(json.dumps(trace), encoding="utf-8")

        status, _, raw = self._request_raw(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertNotIn(tampered_id, body["reports"])
        self.assertEqual(set(body["reports"]), {"ux_copy", "safety"})
        self.assertNotIn(b"OUTSIDE_SECRET_PAYLOAD", raw)

    def test_p11_ok_member_without_completed_ok_event_is_excluded(self) -> None:
        run_id, run_dir, trace = self._seed_panel_run(with_trace=True)
        (run_dir / "panel" / "ghost.md").write_text("ghost report", encoding="utf-8")
        trace["members"].append({
            "member_id": "ghost",
            "perspective": "Ghost",
            "provider": "claude_sub",
            "model": "sonnet",
            "ok": True,
            "error": "",
            "structured": False,
            "report_file": "ghost.md",
            "proposals": [],
        })
        (run_dir / "panel" / "trace.json").write_text(json.dumps(trace), encoding="utf-8")

        status, _, body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        self.assertNotIn("ghost", body["reports"])
        self.assertEqual(set(body["reports"]), {"ux_copy", "safety"})

    def test_p12_symlink_report_escaping_panel_dir_is_excluded(self) -> None:
        run_id, run_dir, _ = self._seed_panel_run(with_trace=True)
        outside = self.repo / "outside_secret.md"
        outside.write_text("SYMLINK_ESCAPE_SECRET", encoding="utf-8")
        ux_path = run_dir / "panel" / "ux_copy.md"
        ux_path.unlink()
        try:
            ux_path.symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symlinks unsupported on host: {exc}")

        status, _, raw = self._request_raw(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertNotIn("ux_copy", body["reports"])
        self.assertEqual(set(body["reports"]), {"safety"})
        self.assertNotIn(b"SYMLINK_ESCAPE_SECRET", raw)

    def test_p13_route_registered_and_handler_never_calls_parse_qs(self) -> None:
        matching = [
            (method, pattern, handler)
            for method, pattern, handler in ROUTES
            if method == "GET" and handler == "_get_run_panel_trace"
        ]
        self.assertEqual(len(matching), 1)
        _, pattern, _ = matching[0]
        self.assertIsNotNone(pattern.fullmatch("/api/runs/run-123/panel-trace"))
        self.assertIsNone(pattern.fullmatch("/api/runs/run-123/panel-trace/extra"))

        handler_fn = getattr(web_server._BatonRequestHandler, "_get_run_panel_trace", None)
        self.assertIsNotNone(handler_fn)
        source = inspect.getsource(handler_fn)
        tree = ast.parse(source.lstrip())
        called_names = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        called_attrs = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertNotIn("parse_qs", called_names)
        self.assertNotIn("parse_qs", called_attrs)

    def test_p14_endpoint_is_read_only_and_invokes_no_provider(self) -> None:
        run_id, run_dir, _ = self._seed_panel_run(with_trace=True)

        def snapshot_tree(root: Path) -> dict[Path, tuple[int, int]]:
            entries: dict[Path, tuple[int, int]] = {}
            for item in sorted([root, *root.rglob("*")]):
                st = item.stat()
                entries[item] = (st.st_mtime_ns, st.st_size)
            return entries

        events_before = self.store.get_events(run_id, limit=-1)
        tree_before = snapshot_tree(run_dir)
        probes_before = self.provider_probe.call_count
        spawns_before = len(self.spawn_calls)

        status, _, _ = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)

        self.assertEqual(len(self.store.get_events(run_id, limit=-1)), len(events_before))
        self.assertEqual(snapshot_tree(run_dir), tree_before)
        self.assertEqual(self.provider_probe.call_count, probes_before)
        self.assertEqual(len(self.spawn_calls), spawns_before)

    def test_p15_regression_stdlib_telemetry_report_and_case_export_stay_green(self) -> None:
        run_id, run_dir, _ = self._seed_panel_run(with_trace=True)
        self.store.register_plan(
            run_id,
            PlanDAG(
                rfc_version="v1",
                complexity_tier="S",
                milestones=[
                    MilestoneSpec(
                        id="M1",
                        title="Core",
                        tasks=[TaskSpec(id="T1", title="Implement", description="Implement")],
                    )
                ],
            ),
        )
        self.store.update_run_status(run_id, RunStatus.COMPLETED)

        status, _, panel_body = self.get(f"/api/runs/{run_id}/panel-trace")
        self.assertEqual(status, 200)
        self.assertIs(panel_body["has_trace"], True)

        # Stdlib-only package invariant remains intact.
        pkg_dir = Path(__file__).resolve().parents[1] / "src" / "vibebaton"
        std = set(sys.stdlib_module_names)
        for py_path in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    self.assertIn(top, std | {"vibebaton"}, f"{py_path.name}:{node.lineno} imports {name}")

        events = self.store.get_events(run_id, limit=-1)
        telemetry = report.compute_run_telemetry(
            self.store,
            run_id,
            run=self.store.get_run(run_id),
            milestones=self.store.get_milestones(run_id),
            tasks=self.store.get_tasks(run_id),
            events=events,
        )
        self.assertIn("stages", telemetry)
        battle_report = report.generate_battle_report(self.store, run_id, lang="en")
        self.assertIn(run_id, battle_report)

        exported = case_export.export_sanitized_case(self.store, run_id)
        self.assertEqual(exported["schema_version"], "baton-case/v1")
        self.assertTrue((run_dir / "panel" / "trace.json").is_file())


if __name__ == "__main__":
    unittest.main()
