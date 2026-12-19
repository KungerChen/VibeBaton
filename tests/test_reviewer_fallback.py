"""A review call that fails (not a rate limit) tries the role's fallbacks, then stops for a person."""
from __future__ import annotations

import json
from pathlib import Path

from tests import repair_fixtures as fx
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton.cli_runner import CLIResult
from vibebaton.engine import _ReviewerUnavailable

REVIEW_FAILED = CLIResult("error", 1, "", "Review command failed", 1.8, [])
VERDICT = json.dumps({"target_id": "M1", "reviewer": "backup", "verdict": "PASS", "summary": "ok", "confidence": 0.9,
                      "blocking_issues": [], "nitpicks": [], "escalate_reason": None})


class ReviewerFallbackTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"main": {}, "backup": {}, "worker": {}},
            "roles": {
                "bulk_worker": {"provider": "worker", "model": "flash@low"},
                "milestone_reviewer": {"provider": "main", "model": "opus@high",
                                       "fallback": [{"provider": "backup", "model": "astra"}]},
            },
        }), encoding="utf-8")

    def run_id(self) -> str:
        return self.store.create_run(self.repo, self.rfc_path)

    def providers_called(self) -> list[str]:
        return [call.args[0].name for call in self.cli.call_args_list]

    async def test_an_error_moves_to_the_fallback_when_asked(self) -> None:
        run_id = self.run_id()
        self.cli.side_effect = [REVIEW_FAILED, CLIResult("ok", 0, VERDICT, "", 3.0, [])]
        res, actor = await self.engine._invoke_role(
            run_id, "milestone_reviewer", "review", self.repo, "M1_review", {}, fallback_on_error=True,
        )
        self.assertEqual((res.status, actor), ("ok", "backup:astra"))
        self.assertEqual(self.providers_called(), ["main", "backup"])
        switched = [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "role_fallback"]
        self.assertEqual(len(switched), 1)
        self.assertIn("failed (error)", switched[0]["message"])

    async def test_without_the_option_an_error_is_returned_as_before(self) -> None:
        self.cli.side_effect = [REVIEW_FAILED]
        res, actor = await self.engine._invoke_role(self.run_id(), "milestone_reviewer", "review", self.repo, "k", {})
        self.assertEqual((res.status, actor), ("error", "main:opus@high"))
        self.assertEqual(self.providers_called(), ["main"])

    async def test_a_review_no_reviewer_could_run_stops_instead_of_rejecting(self) -> None:
        run_id = fx.legacy_sample(self.store, self.run_id())
        self.cli.side_effect = [REVIEW_FAILED, REVIEW_FAILED]
        with self.assertRaises(_ReviewerUnavailable) as raised:
            await self.engine._run_review(
                run_id=run_id, reviewer_role="milestone_reviewer", target_id="M1", context_title="M1",
                acceptance_criteria=["works"], diff_text="", workdir=Path(self.repo), artifact_key="M1_review",
                overrides={}, milestone_id="M1",
            )
        self.assertIn("could not run (error)", str(raised.exception))
        self.assertEqual(self.providers_called(), ["main", "backup"])

    async def test_a_rate_limit_skips_a_fallback_whose_provider_is_not_configured(self) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["roles"]["milestone_reviewer"]["fallback"].insert(0, {"provider": "removed", "model": "gone"})
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.engine.config_loader.reload(force=True)
        self.cli.side_effect = [
            CLIResult("rate_limited", 1, "", "429", 0.1, []), CLIResult("ok", 0, VERDICT, "", 3.0, []),
        ]
        res, actor = await self.engine._invoke_role(
            self.run_id(), "milestone_reviewer", "review", self.repo, "k", {}, max_rate_limit_waits=0,
        )
        self.assertEqual((res.status, actor), ("ok", "backup:astra"))
        self.assertEqual(self.providers_called(), ["main", "backup"])
