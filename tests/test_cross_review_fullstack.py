"""Golden HTTP example for confirming a fresh cross-review plan before dispatch."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

from tests.readiness_fixtures import all_ready_host, make_readiness_snapshot
from tests.test_web_server import WebServerTestCase
from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, PanelMemberConfig, PanelSettings, ProviderConfig
from vibebaton.engine import OrchestrationEngine
from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved
from vibebaton.panel import panel_plan
from vibebaton.web_server import _CanvasRequestHandler
from vibebaton.workflow_recommend import ReadinessSnapshot

RFC = "# Service status\n\nKeep the existing health API.\n"
PROVIDER = "gemini_http"
A, B, C, D = "gemini-4-carbon", "gemini-4-neon", "gemini-2.5-pro", "gemini-4-hydrogen"
SYNTHESIZER = {"provider": PROVIDER, "model": f"{B}@medium"}


def ready_panel(cfg: BatonConfig, models: tuple[str, ...]) -> ReadinessSnapshot:
    panel = PanelSettings(
        enabled=True, synthesizer_provider=SYNTHESIZER["provider"], synthesizer_model=SYNTHESIZER["model"],
        members=[
            PanelMemberConfig(f"seat_{index}", f"Perspective {index}", PROVIDER, f"{model}@high")
            for index, model in enumerate(models, 1)
        ],
    )
    plan = panel_plan(panel, "auto", None)
    return ReadinessSnapshot(
        providers=make_readiness_snapshot(cfg).providers,
        panelist_providers=(PROVIDER,), synthesizer_provider=PROVIDER,
        panel_members=tuple({key: member[key] for key in ("id", "perspective", "provider", "model")}
                            for member in plan["members"]),
        panel_plan=plan, catalog=tuple(ensure_resolved([row for row in BUNDLED_MODELS if row["id"] in (A, B, C, D)])),
    )


def expected_snapshot(models: tuple[str, ...], calls: int) -> dict[str, Any]:
    return {
        "seats": [
            {"id": f"seat_{index}", "provider": PROVIDER, "model": model, "effort": "high"}
            for index, model in enumerate(models, 1)
        ],
        "synthesizer": SYNTHESIZER,
        "planned_calls": calls,
    }


async def fake_provider(_: ProviderConfig, **kwargs: Any) -> CLIResult:
    role = kwargs["extra_env"]["VIBEBATON_ROLE"]
    text = (
        "# Master Spec\n\nKeep the existing health API.\n\n## Consultation Decisions\n[]\n"
        if role == "panel_synthesizer"
        else "## Findings\n- None\n\n## Recommendations\n- Keep the health API.\n\n## Risks & Open Questions\n- None\n"
    )
    return CLIResult(status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0.1, command=["fake"])


class CrossReviewFullstackTest(WebServerTestCase):
    def test_latest_confirmed_snapshot_is_required_before_consultation(self) -> None:
        teams = [(A, A, B), (A, B, C), (A, B, D)]
        two, three, changed = [expected_snapshot(team, calls) for team, calls in zip(teams, (6, 7, 7), strict=True)]
        readiness = [ready_panel(self.server.loader.current, team) for team in teams]
        request = {"mode": "panel", "rfc_markdown": RFC, "cross_review": True, "launch_request_id": "cross-review-consent"}
        dispatcher = AsyncMock(side_effect=fake_provider)

        with (
            all_ready_host(),
            patch.object(_CanvasRequestHandler, "_readiness", side_effect=[*readiness, readiness[-1]]),
            patch("vibebaton.engine.invoke_provider", dispatcher),
        ):
            for snapshot, code, offered in (
                (None, "snapshot_missing", two),
                (two, "plan_changed", three),
                (three, "plan_changed", changed),
            ):
                with self.subTest(code=code, offered=offered):
                    payload = request if snapshot is None else {**request, "cross_review_snapshot": snapshot}
                    status, _, body = self.send_json("/api/runs/start", payload)
                    self.assertEqual((status, body), (409, {"code": code, "snapshot": offered}))
                    self.assertEqual(self.server.store.list_runs(), [])
                    self.assertEqual(self.spawn_calls, [])
                    dispatcher.assert_not_awaited()

            status, _, body = self.send_json("/api/runs/start", {**request, "cross_review_snapshot": changed})
            self.assertEqual(status, 201, body)
            run_id = body["run_id"]
            self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
            engine = OrchestrationEngine(self.repo, self.server.loader, self.server.store)
            asyncio.run(engine._ensure_panel_spec(run_id, RFC))

        panel = engine._guided_launch_selection(run_id)["panel"]
        self.assertEqual(panel["cross_review_snapshot"], changed)
        self.assertIs(panel["cross_review"], True)
        self.assertEqual(dispatcher.await_count, changed["planned_calls"])
        seat_specs = [(PROVIDER, seat["model"], seat["effort"]) for seat in changed["seats"]]
        dispatches = [(call.args[0].name, call.kwargs["model"], call.kwargs["effort"]) for call in dispatcher.await_args_list]
        self.assertCountEqual(dispatches[:3], seat_specs)
        self.assertCountEqual(dispatches[3:6], seat_specs)
        self.assertEqual(dispatches[-1], (PROVIDER, B, "medium"))
