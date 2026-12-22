"""The honest final-gate summary: no gate receipt means no claim that mechanical gates passed.

    _final_gate_summary(count, dev, base, has_gate_receipts=...)
    generate_battle_report(..., lang="en"|"zh") shows the matching statement in both languages.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine, _final_gate_summary
from vibebaton.report import generate_battle_report
from vibebaton.schemas import RunStatus

NO_GATE_EN = (
    "All 3 milestone(s) passed AI reviews and are merged into 'dev'. "
    "No mechanical gate ran in this run. Ready for L0 final gate review before merging to 'main'."
)
NO_GATE_ZH = "全部 3 个里程碑已通过 AI 评审并合并到 'dev'。本次运行没有运行任何机械门禁。等待你验收并合并到 'main'"
WITH_GATES_EN = (
    "All 3 milestone(s) passed mechanical gates and AI reviews and are merged into 'dev'. "
    "Ready for L0 final gate review before merging to 'main'."
)


class FinalGateSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = StateStore(self.repo / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, self.repo / "rfc.md", run_id="run-summary")

    def report(self, summary: str, lang: str) -> str:
        self.store.update_run_status(self.run_id, RunStatus.COMPLETED, summary=summary)
        return generate_battle_report(self.store, self.run_id, lang=lang)

    def test_summary_without_gate_receipt_says_no_mechanical_gate_ran(self) -> None:
        self.assertEqual(_final_gate_summary(3, "dev", "main", has_gate_receipts=False), NO_GATE_EN)

    def test_summary_with_gate_receipts_keeps_the_passed_wording(self) -> None:
        self.assertEqual(_final_gate_summary(3, "dev", "main", has_gate_receipts=True), WITH_GATES_EN)

    def test_battle_report_shows_the_no_gate_statement_in_en_and_zh(self) -> None:
        self.assertIn(NO_GATE_EN, self.report(NO_GATE_EN, "en"))
        self.assertIn(NO_GATE_ZH, self.report(NO_GATE_EN, "zh"))

    def test_battle_report_shows_a_pre_phase_3_summary_as_written(self) -> None:
        historical = "Milestone M1 failed: the check command exited with code 2."
        self.assertIn(historical, self.report(historical, "en"))
        self.assertIn(historical, self.report(historical, "zh"))
        self.assertEqual(self.store.get_run(self.run_id)["summary"], historical)


class FinalGateSummaryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_without_gate_commands_reaches_final_gate_with_explicit_summary(self) -> None:
        fixture = self.enterContext(LineageFixture())
        rfc = fixture.root / "rfc.md"
        rfc.write_text("# Greeting\n\n## Acceptance Criteria\n\n1. Write a greeting.\n", encoding="utf-8")
        plan = fixture.root / "plan.json"
        plan.write_text(json.dumps({
            "rfc_version": "v1", "complexity_tier": "S",
            "milestones": [{"id": "M1", "title": "Greeting", "gate_commands": [], "tasks": [{
                "id": "T1", "title": "Write a greeting", "tier": "critical", "assignee_role": "critical_executor",
                "reviewer_role": None, "allowed_paths": ["greeting.txt"], "verify_cmd": None,
            }]}],
        }), encoding="utf-8")
        config = fixture.root / "config.json"
        config.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"fake": {"command": [sys.executable, "-c", "pass", "{model}"]}},
            "roles": {role: {"provider": "fake", "model": "fake-model"}
                      for role in ("critical_executor", "milestone_reviewer")},
        }), encoding="utf-8")
        store = fixture.open_db()
        engine = OrchestrationEngine(fixture.repo, HotReloadConfig(config), store)

        async def invoke(
            provider: object, *, extra_env: dict[str, str], workdir: Path, prompt: str, **_kwargs: object,
        ) -> CLIResult:
            role_name = extra_env["VIBEBATON_ROLE"]
            if role_name == "critical_executor":
                (workdir / "greeting.txt").write_text("Hello!\n", encoding="utf-8")
                output = "Greeting written."
            else:
                self.assertEqual(role_name, "milestone_reviewer")
                output = fx.pass_review(prompt, "Reviewed the greeting.")
            return CLIResult(status="ok", exit_code=0, stdout=output, stderr="", duration_sec=0,
                             command=["fake"])

        run_id = engine.create_run(rfc, plan_path=plan)
        with patch("vibebaton.engine.run_provider_cli", side_effect=invoke):
            status = await engine.execute_run(run_id)
        run = store.get_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, run["summary"])
        self.assertEqual(run["status"], RunStatus.READY_FOR_FINAL_GATE.value)
        self.assertFalse(any(event["kind"] == "gate_receipt" for event in store.get_events(run_id, limit=-1)))
        self.assertIn("No mechanical gate ran in this run.", run["summary"])


if __name__ == "__main__":
    unittest.main()
