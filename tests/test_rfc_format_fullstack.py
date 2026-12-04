"""Exercise the same ready-model choices in the Studio catalog and formatting routes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from tests.test_rfc_format_api import RecordingDispatcher
from tests.test_web_server import WebServerTestCase
from vibebaton import model_catalog, rfc_format
from vibebaton.rfc_checker import check_rfc_readiness, extract_verification_commands
from vibebaton.web_server import _CanvasRequestHandler
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot


class TestRfcFormatFullstack(WebServerTestCase):
    def test_zh_template_formats_with_exactly_the_ready_choice(self) -> None:
        cases_path = Path(__file__).parent / "fixtures" / "rfc_readiness" / "cases.json"
        cases = json.loads(cases_path.read_text(encoding="utf-8"))
        template = next(case["markdown"] for case in cases if case["id"] == "zh-five-section-template")
        goal = "在状态页展示服务的运行状态与最近一次健康检查时间，供运维人员快速判断服务是否需要处理。"
        constraint = "保留现有的只读状态接口。"
        non_goal = "本期不新增登录流程。"
        deliverable = "交付运维状态页。"
        draft = (
            template.replace("【这里填：谁要完成什么操作，完成后能观察到什么变化】", goal)
            .replace("【这里填：必须保留的行为、兼容条件或资源上限】", constraint)
            .replace("【这里填：本次明确排除的工作】", non_goal)
            .replace("【这里填：要交付的文件、界面或接口，以及分期依赖】", deliverable)
        )
        self.assertIs(check_rfc_readiness(draft)["safe_for_overnight"], False)
        (self.repo / "package.json").write_text('{"scripts":{"test":"vitest run"}}', encoding="utf-8")

        ready_spec = "codex_sub:gpt-6.2-sol@medium"
        unready_spec = "claude_sub:claude-sonnet-5-5@high"
        catalog = [
            row for row in model_catalog.BUNDLED_MODELS
            if row["id"] in {"gpt-6.2-sol", "claude-sonnet-5-5"}
        ]
        snapshot = ReadinessSnapshot(
            providers=(
                ProviderReadiness("codex_sub", "cli", True, True),
                ProviderReadiness("claude_sub", "cli", True, False),
            ),
            catalog=catalog,
        )
        dispatch = RecordingDispatcher(
            f"## Goals\n\n{goal}\n\n"
            "## Constraints\n\n生成稿误改了约束。\n\n"
            "## Non-Goals\n\n生成稿误改了排除项。\n\n"
            f"## Architecture & Deliverables\n\n{deliverable}\n\n"
            "## Verification & Acceptance Criteria\n\n```bash\nnpm run test\n```\n",
            responding_model="gpt-6.2-sol",
        )
        with (
            patch.object(model_catalog, "get_model_catalog", return_value={"models": catalog}),
            patch.object(_CanvasRequestHandler, "_readiness", return_value=snapshot),
            patch.object(rfc_format, "dispatch_read_only", dispatch),
        ):
            status, _, options = self.get("/api/guided/l0-models")
            self.assertEqual(status, 200, options)
            self.assertEqual([option["spec"] for option in options["models"]], [ready_spec])
            self.assertEqual(dispatch.calls, [])

            payload = {"markdown": draft, "model_spec": options["models"][0]["spec"], "locale": "zh"}
            status, _, result = self.send_json("/api/rfc/format", payload)
            self.assertEqual(status, 200, result)
            self.assertEqual(len(dispatch.calls), 1)

            status, _, rejection = self.send_json("/api/rfc/format", {**payload, "model_spec": unready_spec})
            self.assertEqual(status, 400, rejection)
            self.assertEqual(rejection["code"], "model_not_ready")
            self.assertEqual(len(dispatch.calls), 1)

        preview = result["rfc_markdown"]
        self.assertIn(f"## Constraints\n{constraint}\n", preview)
        self.assertIn(f"## Non-Goals\n{non_goal}\n", preview)
        self.assertNotIn("生成稿误改了", preview)
        self.assertIn("【这里填：验收命令及运行目录", preview)
        self.assertIn("- npm run test (Source: package.json: vitest run)", preview)
        self.assertEqual(extract_verification_commands(preview), [])
        self.assertEqual(result["readiness"], check_rfc_readiness(preview))
        self.assertIs(result["readiness"]["safe_for_overnight"], False)
        self.assertEqual(result["responding_model"], "gpt-6.2-sol")

        call = dispatch.calls[0]
        self.assertEqual((call.provider, call.model), ("codex_sub", "gpt-6.2-sol@medium"))
        self.assertEqual(call.fallback, [])
        self.assertIs(call.allow_workspace_write, False)
        self.assertTrue(call.prompt.endswith(draft))
        self.assertFalse((self.repo / ".baton" / "00_RFC.md").exists())
