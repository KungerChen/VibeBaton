"""Red-first HTTP API contract tests for Studio Workbench Phase 7 — Milestone 2 (Limits in the Studio).

Covers:
1. ``GET /api/config/roles`` exposes ``limits`` with default zeros.
2. ``PUT /api/config/limits`` updates ``[limits]`` numerically, preserves comments/sections/line endings,
   reloads via ``HotReloadConfig``, resets cleanly to zeros, and leaves ``PUT /api/config/budget`` unchanged.
3. ``PUT /api/config/limits`` rejects invalid payloads and non-finite JSON with 400 without modifying disk.
4. ``GET /api/runs/{id}`` and ``GET /api/runs/latest`` expose the approval policy and open decisions
   alongside ``telemetry.limit_state == compute_run_limit_state(snapshot["events"])``.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.request import Request

from tests.readiness_fixtures import all_ready_host
from tests.test_web_server import WebServerTestCase
from vibebaton.config import HotReloadConfig, LimitSettings
from vibebaton.db import StateStore
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunStatus


class _LimitsApiTestCase(WebServerTestCase):
    """The shared web server fixture on a host where every tool is ready."""

    def setUp(self) -> None:
        self.enterContext(all_ready_host())
        super().setUp()


class TestLimitsConfigApi(_LimitsApiTestCase):
    def test_get_config_roles_includes_default_zero_limits(self) -> None:
        status, headers, body = self.get("/api/config/roles")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(
            set(body),
            {"config_path", "providers", "roles", "role_defaults", "role_providers", "budget_profile", "model_catalog",
             "limits", "policies", "workspace"},
        )
        self.assertEqual(body["policies"], {
            "approval_policy": {"gates": ["milestone_amendment", "final_merge"], "preset": "smart_guard"},
            "review_separation": "default",
            "review_separation_defaulted": False,
        })
        self.assertEqual(
            body["limits"],
            {"max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0},
        )
        self.assertIs(type(body["limits"]["max_invocations"]), int)
        self.assertIsInstance(body["limits"]["max_model_minutes"], float)
        self.assertIsInstance(body["limits"]["max_reported_cost_usd"], float)

    def test_providers_query_reads_only_names_without_any_provider_check(self) -> None:
        names = {"claude_sub": "Fixture Claude", "not_configured": "Unused"}
        with patch("vibebaton.dsh_profiles.discovered_dsh_display_names", return_value=names):
            full = self.get("/api/config/roles")[2]
            self.assertEqual(self.get("/api/config/roles?providers=0")[2], full)
            self.provider_probe.assert_called()
            self.provider_probe.reset_mock()
            with (
                patch.object(self.server, "provider_checks", side_effect=AssertionError("probed providers")),
                patch("vibebaton.web_server._budget_config_payload", side_effect=AssertionError("built the catalog")),
                patch("vibebaton.case_export._literal_secret_patterns", side_effect=AssertionError("read secrets")),
            ):
                status, _, light = self.get("/api/config/roles?providers=1")
        self.assertEqual(status, 200, light)
        self.provider_probe.assert_not_called()
        # Providers that are not ready stay listed, in the configured order, with nothing but their name.
        self.assertEqual(light, {"workspace": full["workspace"], "providers": {
            name: {"display_name": names[name]} if name in names else {} for name in full["providers"]
        }})
        self.assertEqual(list(light["providers"]), list(self.server.loader.current.providers))
        self.assertEqual(full["providers"]["claude_sub"]["display_name"], "Fixture Claude")

    def test_put_config_limits_round_trip_and_budget_response_unchanged(self) -> None:
        payload = {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5}
        status, headers, body = self.send_json("/api/config/limits", payload, method="PUT")

        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(set(body), {"limits", "config_path"})
        self.assertEqual(body["config_path"], str(self.config_path))
        self.assertEqual(
            body["limits"],
            {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5.0},
        )
        self.assertIs(type(body["limits"]["max_invocations"]), int)

        _, _, roles_body = self.get("/api/config/roles")
        self.assertEqual(roles_body["limits"], body["limits"])
        self.assertEqual(
            HotReloadConfig(self.config_path).current.limits,
            LimitSettings(max_invocations=50, max_model_minutes=10.5, max_reported_cost_usd=5.0),
        )

        parsed = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(
            parsed["limits"],
            {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5.0},
        )
        self.assertIs(type(parsed["limits"]["max_invocations"]), int)
        self.assertIs(type(parsed["limits"]["max_model_minutes"]), float)
        self.assertIs(type(parsed["limits"]["max_reported_cost_usd"]), float)

        budget_status, _, budget_body = self.send_json(
            "/api/config/budget", {"budget_profile": "eco"}, method="PUT"
        )
        self.assertEqual(budget_status, 200)
        self.assertEqual(set(budget_body), {"budget_profile", "model_catalog"})

    def test_put_config_limits_preserves_comments_sections_line_endings_and_resets_to_zero(self) -> None:
        for newline in ("\r\n", "\n"):
            with self.subTest(newline=repr(newline)):
                source = (
                    "# Header comment" + newline
                    + "[daemon]" + newline
                    + "poll_interval_sec = 0.5  # daemon comment" + newline
                    + newline
                    + "[limits]  # limits header comment" + newline
                    + "\tmax_invocations\t= 10  # invocation comment" + newline
                    + "\t'max_model_minutes'\t= 2.5  # minutes comment" + newline
                    + 'max_reported_cost_usd = 1.25  # cost comment' + newline
                    + newline
                    + "[unrelated]" + newline
                    + "max_invocations = 999  # unrelated subsection" + newline
                )
                self.config_path.write_bytes(source.encode("utf-8"))

                status, _, body = self.send_json(
                    "/api/config/limits",
                    {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["limits"],
                    {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5.0},
                )

                updated_bytes = self.config_path.read_bytes()
                updated_text = updated_bytes.decode("utf-8")
                expected_text = (
                    "# Header comment" + newline
                    + "[daemon]" + newline
                    + "poll_interval_sec = 0.5  # daemon comment" + newline
                    + newline
                    + "[limits]  # limits header comment" + newline
                    + "\tmax_invocations\t= 50  # invocation comment" + newline
                    + "\t'max_model_minutes'\t= 10.5  # minutes comment" + newline
                    + "max_reported_cost_usd = 5.0  # cost comment" + newline
                    + newline
                    + "[unrelated]" + newline
                    + "max_invocations = 999  # unrelated subsection" + newline
                )
                self.assertEqual(updated_text, expected_text)
                if newline == "\n":
                    self.assertNotIn("\r\n", updated_text)

                reset_status, _, reset_body = self.send_json(
                    "/api/config/limits",
                    {"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": 0},
                    method="PUT",
                )
                self.assertEqual(reset_status, 200)
                self.assertEqual(
                    reset_body["limits"],
                    {"max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0},
                )
                self.assertEqual(
                    HotReloadConfig(self.config_path).current.limits,
                    LimitSettings(max_invocations=0, max_model_minutes=0.0, max_reported_cost_usd=0.0),
                )
                parsed_zero = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    parsed_zero["limits"],
                    {"max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0},
                )
                self.assertIs(type(parsed_zero["limits"]["max_invocations"]), int)
                self.assertIs(type(parsed_zero["limits"]["max_model_minutes"]), float)
                self.assertIs(type(parsed_zero["limits"]["max_reported_cost_usd"]), float)

    def test_put_config_limits_appends_missing_table_preserving_line_endings(self) -> None:
        source = b"# existing config\r\n[daemon]\r\npoll_interval_sec = 0.5 # keep this"
        self.config_path.write_bytes(source)

        status, _, body = self.send_json(
            "/api/config/limits",
            {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5},
            method="PUT",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["limits"],
            {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5.0},
        )
        written = self.config_path.read_bytes()
        self.assertTrue(written.startswith(source + b"\r\n\r\n[limits]\r\n"))
        parsed = tomllib.loads(written.decode("utf-8"))
        self.assertEqual(
            parsed["limits"],
            {"max_invocations": 50, "max_model_minutes": 10.5, "max_reported_cost_usd": 5.0},
        )

    def test_put_config_limits_validation_rejections_leave_file_unchanged(self) -> None:
        original = self.config_path.read_bytes()

        bad_payloads: list[tuple[dict[str, Any], str]] = [
            # Missing required keys
            ({}, "limits.max_invocations"),
            ({"max_model_minutes": 1, "max_reported_cost_usd": 1}, "limits.max_invocations"),
            ({"max_invocations": 1, "max_reported_cost_usd": 1}, "limits.max_model_minutes"),
            ({"max_invocations": 1, "max_model_minutes": 1}, "limits.max_reported_cost_usd"),
            # Unknown key
            (
                {"max_invocations": 1, "max_model_minutes": 1, "max_reported_cost_usd": 1, "max_tokens": 100},
                "limits.max_tokens",
            ),
            # Invalid max_invocations values
            ({"max_invocations": True, "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            ({"max_invocations": "5", "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            ({"max_invocations": None, "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            ({"max_invocations": -1, "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            ({"max_invocations": 1.5, "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            ({"max_invocations": 50.0, "max_model_minutes": 0, "max_reported_cost_usd": 0}, "limits.max_invocations"),
            # Invalid max_model_minutes values
            ({"max_invocations": 0, "max_model_minutes": True, "max_reported_cost_usd": 0}, "limits.max_model_minutes"),
            ({"max_invocations": 0, "max_model_minutes": "5", "max_reported_cost_usd": 0}, "limits.max_model_minutes"),
            ({"max_invocations": 0, "max_model_minutes": None, "max_reported_cost_usd": 0}, "limits.max_model_minutes"),
            ({"max_invocations": 0, "max_model_minutes": -0.5, "max_reported_cost_usd": 0}, "limits.max_model_minutes"),
            # Invalid max_reported_cost_usd values
            ({"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": True}, "limits.max_reported_cost_usd"),
            ({"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": "5"}, "limits.max_reported_cost_usd"),
            ({"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": None}, "limits.max_reported_cost_usd"),
            ({"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": -0.5}, "limits.max_reported_cost_usd"),
        ]

        for payload, expected_key in bad_payloads:
            with self.subTest(payload=payload, expected_key=expected_key):
                status, _, body = self.send_json("/api/config/limits", payload, method="PUT")
                self.assertEqual(status, 400)
                self.assertIn(expected_key, body["error"])

        raw_non_finite = (
            b'{"max_invocations": 0, "max_model_minutes": NaN, "max_reported_cost_usd": 0}',
            b'{"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": Infinity}',
            b'{"max_invocations": 0, "max_model_minutes": 0, "max_reported_cost_usd": -Infinity}',
        )
        for raw_payload in raw_non_finite:
            with self.subTest(raw_payload=raw_payload):
                status, _, body = self._send_raw_json("/api/config/limits", raw_payload, method="PUT")
                self.assertEqual(status, 400)
                self.assertIn("error", body)

        self.assertEqual(self.config_path.read_bytes(), original)

    def test_patch_config_limits_rejects_empty_or_invalid_changes(self) -> None:
        original = self.config_path.read_bytes()
        for changes in ({}, {"max_reported_cost_usd": -1}, {"max_tokens": 100}):
            with self.subTest(changes=changes):
                status, _, result = self.send_json("/api/config/limits", changes, method="PATCH")
                self.assertEqual(status, 400, result)
                self.assertEqual(self.config_path.read_bytes(), original)


    def test_patch_from_an_untrusted_origin_is_refused(self) -> None:
        original = self.config_path.read_bytes()
        request = Request(
            self.base + "/api/config/limits", data=json.dumps({"max_invocations": 47}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"}, method="PATCH",
        )
        status, _, _ = self._request(request)
        self.assertEqual(status, 403)
        self.assertEqual(self.config_path.read_bytes(), original)
        status, _, result = self.send_json("/api/config/limits", {"max_invocations": 47}, method="PATCH")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["limits"]["max_invocations"], 47)

    def test_a_form_read_from_one_project_cannot_save_into_another(self) -> None:
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        other_config = other / ".baton" / "baton.toml"
        other_config.parent.mkdir(parents=True)
        shutil.copy2(self.example_path, other_config)
        status, _, roles = self.get("/api/config/roles")
        self.assertEqual(status, 200)
        workspace = roles["workspace"]
        self.assertEqual(workspace["path"], str(self.repo))
        before_a, before_b = self.config_path.read_bytes(), other_config.read_bytes()

        status, _, _ = self.send_json("/api/workspace/select", {"path": str(other)})
        self.assertEqual(status, 200)
        status, _, result = self.send_json(
            "/api/config/limits", {"max_invocations": 47, "expected_workspace": workspace}, method="PATCH")
        self.assertEqual(status, 409, result)
        self.assertEqual(result["code"], "WORKSPACE_CHANGED")
        self.assertEqual(self.config_path.read_bytes(), before_a)
        self.assertEqual(other_config.read_bytes(), before_b)

        status, _, current = self.get("/api/config/roles")
        status, _, result = self.send_json(
            "/api/config/limits", {"max_invocations": 47, "expected_workspace": current["workspace"]}, method="PATCH")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["limits"]["max_invocations"], 47)
        self.assertEqual(self.config_path.read_bytes(), before_a)

class TestLimitsRunSnapshotApi(_LimitsApiTestCase):
    def test_run_snapshots_include_limit_and_approval_state_for_running_and_paused_runs(self) -> None:
        status, _, started = self.send_json("/api/runs/start", {
            "rfc_markdown": "# Limit Run\n\nTest limits.\n",
            "approval_policy": "final_gate_only",
        })
        self.assertEqual(status, 201)
        run_id = started["run_id"]
        snapshot_keys = {
            "run", "milestones", "tasks", "events", "quotas", "telemetry", "approval_policy", "open_decisions",
            "human_interventions", "decision_blocking",
        }
        approval_policy = {"preset": "final_gate_only", "gates": ["final_merge"], "version": 1}

        store = StateStore(self.repo / ".baton" / "state.sqlite")
        store.update_run_status(run_id, RunStatus.RUNNING)
        limits = {"max_invocations": 50, "max_model_minutes": 10.0, "max_reported_cost_usd": 5.0}
        store.log_event(run_id, "limits_in_force", message="Run limits in force", payload=limits)
        store.log_event(
            run_id,
            "role_invoked",
            actor="critical_executor:gpt-6.2-sol",
            task_id="T1",
            message="Invoking critical_executor (codex_sub/gpt-6.2-sol)",
            payload={"role": "critical_executor", "provider": "codex_sub", "model": "gpt-6.2-sol"},
        )
        store.log_event(
            run_id,
            "role_completed",
            actor="critical_executor:gpt-6.2-sol",
            task_id="T1",
            message="Completed critical_executor (codex_sub/gpt-6.2-sol)",
            payload={
                "role": "critical_executor",
                "provider": "codex_sub",
                "model": "gpt-6.2-sol",
                "duration_sec": 90.0,
                "cost_usd": 1.25,
            },
        )

        for path in (f"/api/runs/{run_id}", "/api/runs/latest"):
            with self.subTest(stage="running", path=path):
                get_status, _, snapshot = self.get(path)
                self.assertEqual(get_status, 200)
                self.assertEqual(set(snapshot), snapshot_keys)
                self.assertEqual(snapshot["run"]["status"], RunStatus.RUNNING)
                self.assertEqual(snapshot["approval_policy"], approval_policy)
                self.assertEqual(snapshot["open_decisions"], [])
                self.assertEqual(
                    snapshot["telemetry"]["limit_state"],
                    compute_run_limit_state(snapshot["events"]),
                )
                self.assertEqual(snapshot["telemetry"]["limit_state"]["limits"], limits)
                self.assertIsNone(snapshot["telemetry"]["limit_state"]["limit_pause"])

        store.log_event(
            run_id,
            "limit_reached",
            message="Run limit reached: max_invocations (50/50 invocations)",
            payload={
                "limit": "max_invocations",
                "limit_value": 50,
                "measured_value": 50,
                "unit": "invocations",
                "limits": limits,
                "usage": compute_run_limit_state(store.get_events(run_id, limit=-1))["usage"],
                "baseline_event_id": 0,
            },
        )
        store.update_run_status(
            run_id, RunStatus.PAUSED, summary="Run limit reached: max_invocations (50/50 invocations)"
        )
        decision_id = store.open_decision(run_id, "general", None, None, None, prompt="Review required")

        for path in (f"/api/runs/{run_id}", "/api/runs/latest"):
            with self.subTest(stage="paused", path=path):
                get_status, _, snapshot = self.get(path)
                self.assertEqual(get_status, 200)
                self.assertEqual(set(snapshot), snapshot_keys)
                self.assertEqual(snapshot["run"]["status"], RunStatus.PAUSED)
                self.assertEqual(snapshot["approval_policy"], approval_policy)
                self.assertEqual(snapshot["open_decisions"], [{
                    "decision_id": decision_id, "decision_kind": "general",
                    "task_id": None, "milestone_id": None, "candidate_sha": None, "prompt": "Review required",
                }])
                expected_limit_state = compute_run_limit_state(snapshot["events"])
                self.assertEqual(snapshot["telemetry"]["limit_state"], expected_limit_state)
                self.assertIsNotNone(snapshot["telemetry"]["limit_state"]["limit_pause"])
                self.assertEqual(snapshot["telemetry"]["limit_state"]["limit_pause"]["limit"], "max_invocations")

    def test_put_config_limits_enforces_expected_workspace(self) -> None:
        limits_payload = {
            "max_invocations": 25,
            "max_model_minutes": 15.0,
            "max_reported_cost_usd": 3.5,
        }
        stale = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation + 99}
        status, _, body = self.send_json(
            "/api/config/limits",
            {**limits_payload, "expected_workspace": stale},
            method="PUT",
        )
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "WORKSPACE_CHANGED")
        self.assertEqual(self.server.loader.current.limits.max_invocations, 0)

        current = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
        status_ok, _, body_ok = self.send_json(
            "/api/config/limits",
            {**limits_payload, "expected_workspace": current},
            method="PUT",
        )
        self.assertEqual(status_ok, 200, body_ok)
        self.assertEqual(self.server.loader.current.limits.max_invocations, 25)


if __name__ == "__main__":
    unittest.main()
