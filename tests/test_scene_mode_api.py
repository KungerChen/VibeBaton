"""HTTP contract tests for /api/scene-mode, POST /api/runs/start scenes, and revision inheritance."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import studio_settings, workflow_recommend
from vibebaton.schemas import RunStatus


class SceneModeApiTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())
        self.enterContext(patch("vibebaton.web_server._spawn_detached_daemon", return_value=43210))

    def _put(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        status, _, body = self.send_json(path, payload, method="PUT")
        return status, body

    def _recommended_lineup(self) -> dict[str, Any]:
        status, body = self._post("/api/guided/recommend", {"rfc_markdown": "# Build feature\n\n## Goals\n- A\n- B\n- C\n"})
        self.assertEqual(status, 200, body)
        return body["recommendation"]["lineup"]

    def _selection_event(self, run_id: str) -> dict[str, Any]:
        events = [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "guided_launch_selection"]
        self.assertTrue(events, f"No guided_launch_selection event on {run_id}")
        return json.loads(events[-1]["payload_json"])

    def test_scene_mode_endpoints_and_settings_preservation(self) -> None:
        creds = self.server.credentials_path
        assert creds is not None
        studio_settings.save(creds, 35)
        studio_settings.save_anthropic_workspace_id(creds, "wrkspc_SceneTest1234")

        self.enterContext(patch.object(workflow_recommend, "resolve_panel", side_effect=AssertionError("panel")))
        status, initial = self._get("/api/scene-mode")
        self.assertEqual(status, 200, initial)
        self.assertEqual(initial["state"], "unset")
        self.assertFalse(initial["customized"])
        self.assertEqual(initial["table"], initial["recommended"]["table"])
        self.assertTrue(initial["options"])
        self.assertEqual((initial["min_models"], initial["min_families"]), (4, 2))

        # PUT {"state": "on"} -> GET returns on, not customized
        status, turned_on = self._put("/api/scene-mode", {"state": "on"})
        self.assertEqual(status, 200, turned_on)
        self.assertEqual(turned_on["state"], "on")
        self.assertFalse(turned_on["customized"])
        _, after_on = self._get("/api/scene-mode")
        self.assertEqual(after_on["state"], "on")

        # PUT custom table with one unready provider -> customized true, unready dropped & recorded in adjustments
        first_opt = initial["options"][0]
        valid_spec = f"{first_opt['provider']}:{first_opt['model']}"
        if first_opt["default_effort"]:
            valid_spec += f"@{first_opt['default_effort']}"
        custom_table = {
            "backend_core": {
                "review": ["unconfigured_provider:some-model@high", valid_spec],
                "execute": [valid_spec],
            },
        }
        status, customized = self._put("/api/scene-mode", {"state": "on", "table": custom_table})
        self.assertEqual(status, 200, customized)
        self.assertTrue(customized["customized"])
        self.assertEqual(customized["saved_table"]["backend_core"], custom_table["backend_core"])
        self.assertEqual(customized["table"]["backend_core"]["review"], [valid_spec])
        self.assertTrue(
            any(
                adj["scene"] == "backend_core"
                and adj["slot"] == "review"
                and adj["before"] == "unconfigured_provider:some-model@high"
                and adj["after"] == ""
                and adj["reason"] == "provider_not_ready"
                for adj in customized["adjustments"]
            ),
            customized["adjustments"],
        )

        # PUT {"state": "off"} without table keeps saved custom table
        status, turned_off = self._put("/api/scene-mode", {"state": "off"})
        self.assertEqual(status, 200, turned_off)
        self.assertEqual(turned_off["state"], "off")
        self.assertTrue(turned_off["customized"])
        for key in ("recommended", "options", "saved_table", "table", "adjustments"):
            self.assertEqual(turned_off[key], customized[key])

        # PUT {"state": "on", "table": null} clears custom table -> customized false
        status, restored = self._put("/api/scene-mode", {"state": "on", "table": None})
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["state"], "on")
        self.assertFalse(restored["customized"])
        self.assertEqual(restored["table"], restored["recommended"]["table"])

        # Invalid state or table -> 400 and file unchanged
        settings_path = studio_settings.settings_path(creds)
        before_bytes = settings_path.read_bytes()
        for bad_body in (
            {"state": "unset"},
            {"state": "on", "table": {"not_a_scene": {}}},
            {"state": "on", "table": {"backend_core": {"review": ["bad-spec"]}}},
        ):
            status, err = self._put("/api/scene-mode", bad_body)
            self.assert_error((status, err), 400)
            self.assertEqual(settings_path.read_bytes(), before_bytes)

        expected = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}

        def switch_workspace(*args: Any, **kwargs: Any) -> workflow_recommend.ReadinessSnapshot:
            self.server.workspace_generation += 1
            return workflow_recommend.build_readiness_snapshot(*args, **kwargs)

        with patch("vibebaton.web_server.build_readiness_snapshot", side_effect=switch_workspace) as read:
            for _ in range(2):  # Changed during the first read, already stale on retry.
                response = self._put("/api/scene-mode", {"state": "off", "expected_workspace": expected})
                self.assert_error(response, 409)
                self.assertEqual(settings_path.read_bytes(), before_bytes)
            read.assert_called_once()

        # Existing studio_settings keys preserved
        self.assertEqual(studio_settings.load(creds), {"cli_scan_cache_minutes": 35, "show_console_on_launch": False})
        self.assertEqual(studio_settings.load_anthropic_workspace_id(creds), "wrkspc_SceneTest1234")

    def test_launch_and_revision_scenes_contract(self) -> None:
        lineup = self._recommended_lineup()
        _, info = self._get("/api/scene-mode")
        opt = info["options"][0]
        valid_spec = f"{opt['provider']}:{opt['model']}" + (f"@{opt['default_effort']}" if opt["default_effort"] else "")

        # 1. scenes without lineup or malformed -> 400, no run created
        for bad_launch in (
            {"rfc_markdown": "# RFC\n", "scenes": {"backend_core": {"execute": [valid_spec]}}},
            {"rfc_markdown": "# RFC\n", "lineup": lineup, "scenes": {"bad_scene": {}}},
            {"rfc_markdown": "# RFC\n", "lineup": lineup, "scenes": {"backend_core": {"execute": ["no_colon"]}}},
        ):
            status, err = self._post("/api/runs/start", bad_launch)
            self.assert_error((status, err), 400)
        self.assertEqual(self.store.list_runs(), [])

        # 2. Launch without scenes -> payload keys unchanged (no 'scenes' key)
        status, plain = self._post("/api/runs/start", {
            "rfc_markdown": "# Plain RFC\n",
            "lineup": lineup,
            "launch_request_id": "plain-launch",
        })
        self.assertEqual(status, 201, plain)
        plain_sel = self._selection_event(plain["run_id"])
        self.assertNotIn("scenes", plain_sel)
        self.store.update_run_status(plain["run_id"], RunStatus.FAILED)

        # 3. Launch where scenes normalize to all-empty -> succeeds, no 'scenes' key
        status, empty_norm = self._post("/api/runs/start", {
            "rfc_markdown": "# Empty scenes RFC\n",
            "lineup": lineup,
            "scenes": {"backend_core": {"execute": ["missing_provider:model@high"]}},
            "launch_request_id": "empty-scenes-launch",
        })
        self.assertEqual(status, 201, empty_norm)
        empty_sel = self._selection_event(empty_norm["run_id"])
        self.assertNotIn("scenes", empty_sel)
        self.store.update_run_status(empty_norm["run_id"], RunStatus.FAILED)

        # 4. Launch with valid + unready provider in scenes -> unready dropped, version == 1 saved
        status, routed = self._post("/api/runs/start", {
            "rfc_markdown": "# Routed RFC\n",
            "lineup": lineup,
            "scenes": {
                "frontend_core": {
                    "review": ["missing_provider:model@high", valid_spec],
                    "execute": [valid_spec],
                },
            },
            "launch_request_id": "routed-launch",
        })
        self.assertEqual(status, 201, routed)
        parent_id = routed["run_id"]
        routed_sel = self._selection_event(parent_id)
        self.assertIn("scenes", routed_sel)
        self.assertEqual(routed_sel["scenes"]["version"], 1)
        self.assertEqual(routed_sel["scenes"]["table"]["frontend_core"]["review"], [valid_spec])
        self.assertEqual(routed_sel["scenes"]["table"]["frontend_core"]["execute"], [valid_spec])

        # 5. Request changes (revision) on scene run -> child inherits identical scenes table
        fx.legacy_sample(self.store, parent_id)
        _git(self.repo, "checkout", "-q", f"baton/runs/{parent_id}")
        (self.repo / "feature.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "-f", "--", "feature.txt")
        _git(self.repo, "commit", "-q", "-m", "feature v1")
        sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self.store.set_run_result_sha(parent_id, sha)
        self.store.update_run_status(parent_id, RunStatus.READY_FOR_FINAL_GATE)

        status, rev = self._post(f"/api/runs/{parent_id}/finalize", {
            "action": "revise",
            "note": "Refine the feature.",
        })
        self.assertEqual(status, 200, rev)
        child_sel = self._selection_event(rev["revision_run_id"])
        self.assertEqual(child_sel.get("scenes"), routed_sel["scenes"])


if __name__ == "__main__":
    unittest.main()
