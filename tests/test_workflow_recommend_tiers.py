"""Size-based team tiers, kept custom teams, strict panel recommendation, and size estimation."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from vibebaton import RESOURCE_ROOT, model_catalog
from vibebaton.config import load_config
from vibebaton.workflow_recommend import (
    SHIPPED_ROLE_SPECS,
    _tiered_lineup,
    build_readiness_snapshot,
    chosen_role_specs,
    estimate_project_size,
    recommend_workflow,
    validate_launch_selection,
)

from tests.test_workflow_recommend import example_config, example_scan

ALL_READY = ("agy", "gemini", "claude", "codex", "dsh")
PLANNING_ROLES = ("brainstorm_and_final_gate", "tactical_planner")
EXECUTION_ROLES = ("micro_orchestrator", "bulk_worker", "visual", "research")


class SizeTierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = example_config()
        self.snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(ALL_READY, http_key=True, keys=("OPENCODE_API_KEY",)))
        # The team confirmed in step 1 without manual changes.
        self.confirmed = {k: deepcopy(v) for k, v in self.snapshot.default_lineup.items()}

    def test_small_medium_and_large_get_different_teams(self) -> None:
        small = recommend_workflow("small", self.snapshot, previous_lineup=self.confirmed)
        medium = recommend_workflow("medium", self.snapshot, previous_lineup=self.confirmed)
        large = recommend_workflow("large", self.snapshot, previous_lineup=self.confirmed)
        self.assertNotEqual(small.lineup["model_overrides"], medium.lineup["model_overrides"])
        self.assertEqual(medium.lineup["roles"], self.confirmed["roles"])
        self.assertEqual(medium.lineup["model_overrides"], self.confirmed["model_overrides"])
        self.assertEqual(large.lineup["model_overrides"], medium.lineup["model_overrides"])
        self.assertEqual((small.mode, medium.mode, large.mode), ("overnight", "overnight", "panel"))
        self.assertEqual((small.reason_code, medium.reason_code, large.reason_code),
                         ("small_eco", "medium_relay", "large_panel"))
        for result in (small, medium, large):
            self.assertNotIn("previous_lineup_preserved", result.explanation_codes)
            self.assertIsNone(result.preset)  # presets only ever reached the run log
            validate_launch_selection(result.mode, self.snapshot, lineup=result.lineup)

    def test_small_is_two_models_planning_shared_and_one_standard_worker(self) -> None:
        small = recommend_workflow("small", self.snapshot).lineup["model_overrides"]
        planning = {small[role] for role in PLANNING_ROLES}
        execution = {small[role] for role in EXECUTION_ROLES}
        self.assertEqual(len(planning), 1)
        self.assertEqual(len(execution), 1)
        self.assertNotEqual(planning, execution)
        worker = next(iter(execution))
        provider, model, effort = worker.partition(":")[0], *worker.partition(":")[2].rpartition("@")[::2]
        entry = next(m for m in self.snapshot.catalog if m["id"] == model)
        self.assertEqual(entry["cost_tier"], "standard")  # one worker carries more, so not the cheapest model
        self.assertIn(effort, ("", "minimal", "low", "medium", "high"))

    def test_default_team_matches_the_setup_step_recommendation(self) -> None:
        ready = [p.provider_id for p in self.snapshot.providers if p.provider_ready and p.credential_ready]
        lineup = recommend_workflow("medium", self.snapshot).lineup
        for role in ("brainstorm_and_final_gate", "tactical_planner", "micro_orchestrator", "bulk_worker"):
            pick = model_catalog.recommend_role_assignment(role, ready)
            self.assertEqual(lineup["model_overrides"][role], f"{pick['provider']}:{pick['model']}@{pick['effort']}", role)

    def test_a_customized_team_is_always_kept(self) -> None:
        custom = deepcopy(self.confirmed)
        custom["roles"]["bulk_worker"] = "claude_sub"
        custom["model_overrides"]["bulk_worker"] = "claude_sub:claude-opus-5-5@high"
        custom["customized"] = True
        for size in ("small", "medium", "large"):
            with self.subTest(size=size):
                result = recommend_workflow(size, self.snapshot, previous_lineup=custom)
                self.assertEqual(result.lineup, custom)
                self.assertEqual(result.reason_code, "custom_lineup_kept")
                self.assertEqual(result.explanation_codes[:2], ("size_from_model", "custom_lineup_kept"))

    def test_a_kept_custom_team_has_impossible_efforts_corrected_and_explained(self) -> None:
        custom = deepcopy(self.confirmed)
        custom["roles"]["bulk_worker"] = "dsh_opencode"
        custom["model_overrides"]["bulk_worker"] = "dsh_opencode:deepseek-v4.1-flash@medium"
        custom["customized"] = True
        result = recommend_workflow("medium", self.snapshot, previous_lineup=custom)
        self.assertEqual(result.reason_code, "custom_lineup_kept")
        # medium is not offered; low and high are equally near, so the cheaper low wins.
        self.assertEqual(result.lineup["model_overrides"]["bulk_worker"], "dsh_opencode:deepseek-v4.1-flash@low")
        self.assertIn("effort_adjusted", result.explanation_codes)
        self.assertEqual(result.effort_changes, ({
            "role": "bulk_worker", "before": "dsh_opencode:deepseek-v4.1-flash@medium",
            "after": "dsh_opencode:deepseek-v4.1-flash@low", "reason": "effort_adjusted",
        },))
        self.assertEqual(custom["model_overrides"]["bulk_worker"], "dsh_opencode:deepseek-v4.1-flash@medium")  # input untouched

    def test_panel_needs_every_panelist_but_launch_tolerates_missing_members(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",), http_key=True))
        result = recommend_workflow("large", snapshot)
        self.assertEqual(result.mode, "overnight")
        self.assertEqual(result.reason_code, "large_relay")
        self.assertIn("panelist_not_ready", result.explanation_codes)
        self.assertEqual(result.missing_panelists, ("codex_sub",))
        # The engine skips a failed specialist, so an explicit panel launch is still allowed.
        validate_launch_selection("panel", snapshot)

    def test_reasons_are_size_then_arrangement_then_notes(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",), http_key=False))
        result = recommend_workflow("large", snapshot, size_basis="estimated")
        self.assertEqual(result.explanation_codes[0], "size_estimated")
        self.assertEqual(result.explanation_codes[1], "large_relay")
        self.assertIn("synthesizer_credentials_missing", result.explanation_codes[2:])
        self.assertNotIn("size_defaulted_to_medium", result.explanation_codes)
        model = recommend_workflow("medium", self.snapshot, size_basis="model")
        self.assertEqual(model.explanation_codes, ("size_from_model", "medium_relay"))


class ProjectRoleTests(unittest.TestCase):
    """设置里改过的角色用项目的模型，没改过的照旧推荐。"""
    CHOSEN = {"critical_executor": "claude_sub:claude-opus-5-5@medium", "milestone_reviewer": "claude_sub:claude-opus-5-5@high"}

    def snapshot(self, chosen={}, ready=ALL_READY):
        cfg = load_config(RESOURCE_ROOT / "baton.example.toml")
        for name, spec in chosen.items():
            provider, _, model = spec.partition(":")
            cfg.roles[name] = replace(cfg.roles[name], provider=provider, model=model)
        return build_readiness_snapshot(Path("."), cfg, scan_result=example_scan(ready, http_key=True, keys=("OPENCODE_API_KEY",)))

    def test_a_new_project_has_chosen_no_role(self) -> None:
        """出厂值换过几轮，旧项目里还留着的也不算用户改过。清单只增不减。"""
        cfg = load_config(RESOURCE_ROOT / "baton.example.toml")
        self.assertEqual(chosen_role_specs(cfg, [*cfg.providers, "host_native"], ()), {})
        shipped = {name: spec for name, specs in SHIPPED_ROLE_SPECS.items() for spec in specs}
        self.assertEqual((set(shipped), sum(map(len, SHIPPED_ROLE_SPECS.values()))), (set(cfg.roles), 16))
        self.assertEqual({name: specs[0] for name, specs in SHIPPED_ROLE_SPECS.items()},
                         {name: f"{role.provider}:{role.model}" for name, role in cfg.roles.items()})

    def test_changed_roles_win_over_every_team_not_edited_for_this_run(self) -> None:
        plain, chosen = self.snapshot(), self.snapshot(self.CHOSEN)
        remembered = {**deepcopy(plain.default_lineup), "customized": True, "remembered": True}  # edited for an earlier run
        remembered["roles"]["micro_orchestrator"] = "claude_sub"
        remembered["model_overrides"]["micro_orchestrator"] = "claude_sub:claude-fable-5-2@high"
        for size in ("small", "medium", "large"):
            for name, previous in (("none", None), ("automatic", plain.default_lineup), ("remembered", remembered)):
                with self.subTest(size=size, previous=name):
                    before = recommend_workflow(size, plain, previous_lineup=deepcopy(previous))
                    after = recommend_workflow(size, chosen, previous_lineup=deepcopy(previous))
                    self.assertEqual(after.lineup["model_overrides"], before.lineup["model_overrides"] | self.CHOSEN)
                    self.assertEqual(after.lineup["roles"], before.lineup["roles"] | dict.fromkeys(self.CHOSEN, "claude_sub"))
                    self.assertIn("project_roles_kept", after.explanation_codes)
                    self.assertNotIn("project_roles_kept", before.explanation_codes)
                    validate_launch_selection(after.mode, chosen, lineup=after.lineup)

    def test_the_recommended_reviewer_gives_way_to_a_writer_chosen_in_settings(self) -> None:
        writer = {"critical_executor": self.CHOSEN["critical_executor"]}
        overrides = recommend_workflow("medium", self.snapshot(writer)).lineup["model_overrides"]
        self.assertEqual(overrides["critical_executor"], writer["critical_executor"])
        self.assertNotIn("claude-opus-5-5", overrides["milestone_reviewer"])

    def test_a_team_edited_for_this_run_and_a_tool_that_is_not_ready_come_first(self) -> None:
        custom = {**deepcopy(self.snapshot().default_lineup), "customized": True}
        self.assertEqual(recommend_workflow("medium", self.snapshot(self.CHOSEN), previous_lineup=custom).lineup, custom)
        without = ("codex",)
        self.assertEqual(recommend_workflow("medium", self.snapshot(self.CHOSEN, without)).lineup,
                         recommend_workflow("medium", self.snapshot({}, without)).lineup)

    def test_a_changed_role_needs_a_tool_that_can_do_its_work(self) -> None:
        """API 渠道不能改文件，OpenCode 接不了评审：这样的设置不盖掉推荐的型号。"""
        http, opencode = "gemini_http:gemini-4-neon@high", "opencode_cli:deepseek-v4.1-flash@high"
        for role, spec, used in (("critical_executor", http, False), ("bulk_worker", http, False),
                                 ("critical_executor", opencode, True), ("tactical_planner", http, True),
                                 ("milestone_reviewer", opencode, False), ("micro_orchestrator", opencode, False),
                                 ("milestone_reviewer", http, True), ("tactical_planner", opencode, True)):
            with self.subTest(role=role, spec=spec):
                plain, changed = (recommend_workflow("medium", self.snapshot(chosen, (*ALL_READY, "opencode")))
                                  for chosen in ({}, {role: spec}))
                self.assertEqual(changed.lineup["model_overrides"][role],
                                 spec if used else plain.lineup["model_overrides"][role])
                self.assertEqual("project_roles_kept" in changed.explanation_codes, used)

    def test_a_changed_role_is_offered_as_its_tool_takes_it(self) -> None:
        """设置里可以不写思考强度，推荐的阵容仍要过得了发车检查。"""
        for spec, expected in (("opus", "claude_sub:opus@medium"), ("opus@", "claude_sub:opus@medium"),
                               ("claude-opus-5-5@ultra", "claude_sub:claude-opus-5-5@high"), ("", None)):
            with self.subTest(spec):
                snapshot = self.snapshot({"critical_executor": f"claude_sub:{spec}"})
                result = recommend_workflow("medium", snapshot)
                self.assertEqual(snapshot.chosen_roles.get("critical_executor"), expected)
                validate_launch_selection(result.mode, snapshot, lineup=result.lineup)


class BudgetTierTests(unittest.TestCase):
    BASELINE_OVERRIDES = {
        "brainstorm_and_final_gate": "agy_sub:gemini-4-carbon@medium",
        "tactical_planner": "claude_sub:claude-opus-5-5@medium",
        "micro_orchestrator": "codex_sub:gpt-6.2-sol@high",
        "bulk_worker": "dsh_opencode:deepseek-v4.1-flash@max",
        "visual": "codex_sub:gpt-6.2-sol@high",
        "research": "codex_sub:gpt-6.2-sol@high",
    }

    def setUp(self) -> None:
        self.cfg = example_config()
        self.scan = example_scan(ALL_READY, http_key=True, keys=("OPENCODE_API_KEY",))

    def snapshot(self, budget: str):
        cfg = replace(self.cfg, policies=replace(self.cfg.policies, budget_profile=budget))
        return build_readiness_snapshot(Path("."), cfg, scan_result=self.scan)

    def test_budget_moves_every_role_one_tier_with_l0_and_l3_bounds(self) -> None:
        picks = {
            "L0": self.BASELINE_OVERRIDES["brainstorm_and_final_gate"],
            "L1": self.BASELINE_OVERRIDES["tactical_planner"],
            "L2": self.BASELINE_OVERRIDES["micro_orchestrator"],
            "L3": self.BASELINE_OVERRIDES["bulk_worker"],
        }
        for budget, tiers in {
            "balanced": ("L0", "L1", "L2", "L3", "L2", "L2"),
            "eco": ("L1", "L2", "L3", "L3", "L3", "L3"),
            "max_quality": ("L0", "L0", "L1", "L2", "L1", "L1"),
        }.items():
            with self.subTest(budget=budget):
                snapshot = self.snapshot(budget)
                expected = {role: picks[tier] for role, tier in zip(self.cfg.roles, tiers, strict=True)}
                self.assertEqual(snapshot.budget_profile, budget)
                self.assertEqual(snapshot.default_lineup, {
                    "roles": {role: spec.split(":")[0] for role, spec in expected.items()},
                    "model_overrides": expected,
                    "budget": budget,
                })

    def test_balanced_and_unknown_budgets_preserve_the_serialized_baseline(self) -> None:
        baseline = json.dumps({
            "roles": {role: spec.split(":")[0] for role, spec in self.BASELINE_OVERRIDES.items()},
            "model_overrides": self.BASELINE_OVERRIDES,
        })
        for budget in ("balanced", "unknown"):
            with self.subTest(budget=budget):
                snapshot = self.snapshot(budget)
                lineup = dict(snapshot.default_lineup)
                self.assertEqual(lineup.pop("budget", None), "balanced")
                self.assertEqual(json.dumps(lineup), baseline)

    def test_lean_snapshot_team_is_independent_of_budget(self) -> None:
        snapshot = self.snapshot("balanced")
        baseline = {
            "roles": {**{role: "claude_sub" for role in PLANNING_ROLES}, **dict.fromkeys(EXECUTION_ROLES, "codex_sub")},
            "model_overrides": {
                **dict.fromkeys(PLANNING_ROLES, "claude_sub:claude-opus-5-5@medium"),
                **dict.fromkeys(EXECUTION_ROLES, "codex_sub:gpt-6.2-sol@high"),
            },
        }
        self.assertEqual(snapshot.eco_lineup, baseline)
        for budget in ("eco", "balanced", "max_quality"):
            with self.subTest(budget=budget):
                self.assertEqual(_tiered_lineup(self.cfg, snapshot.providers, snapshot.catalog, lean=True, budget=budget), baseline)
                self.assertEqual(recommend_workflow("small", self.snapshot(budget)).lineup, {
                    **baseline, "size": "small", "budget": budget,
                })

    def test_automatic_team_is_reused_only_when_its_budget_matches(self) -> None:
        balanced = self.snapshot("balanced")
        eco = self.snapshot("eco")
        previous = deepcopy(balanced.default_lineup)
        previous["budget"] = "balanced"
        # A distinctive valid pick proves that the same-budget team is reused, not regenerated.
        previous["model_overrides"]["bulk_worker"] = "dsh_opencode:local-worker@custom"
        self.assertEqual(recommend_workflow("medium", balanced, previous_lineup=previous).lineup, {
            **previous, "size": "medium",
        })
        self.assertEqual(recommend_workflow("medium", eco, previous_lineup=previous).lineup, {
            **eco.default_lineup, "size": "medium", "budget": "eco",
        })
        previous.pop("budget")
        self.assertEqual(recommend_workflow("medium", balanced, previous_lineup=previous).lineup, {
            **previous, "size": "medium", "budget": "balanced",
        })
        self.assertEqual(recommend_workflow("medium", eco, previous_lineup=previous).lineup, {
            **eco.default_lineup, "size": "medium", "budget": "eco",
        })

    def test_customized_team_is_kept_across_budgets(self) -> None:
        previous = {**self.snapshot("balanced").default_lineup, "budget": "balanced", "customized": True, "size": "medium"}
        previous["model_overrides"]["bulk_worker"] = "dsh_opencode:local-worker@custom"
        for budget in ("eco", "balanced", "max_quality"):
            with self.subTest(budget=budget):
                result = recommend_workflow("medium", self.snapshot(budget), previous_lineup=previous)
                self.assertEqual(result.lineup, previous)
                self.assertEqual(result.reason_code, "custom_lineup_kept")


class SizeEstimateTests(unittest.TestCase):
    @staticmethod
    def _rfc(goals: int, areas: int) -> str:
        goal_lines = "\n".join(f"- Goal {n}" for n in range(goals))
        area_lines = "\n".join(f"- `src/part{n}.py`" for n in range(areas)) or "- Implementation areas are chosen during planning."
        return (f"# T\n\n## Goals\n\nSummary.\n\n{goal_lines}\n\n## Constraints\n\n- Keep it.\n\n## Non-Goals\n\n- Later.\n\n"
                f"## Architecture & Deliverables\n\n{area_lines}\n\n## Verification & Acceptance Criteria\n\n1. Works.\n")

    def test_estimate_from_blueprint_content(self) -> None:
        self.assertEqual(estimate_project_size(self._rfc(2, 1), repo_is_empty=False), "small")
        self.assertEqual(estimate_project_size(self._rfc(4, 3), repo_is_empty=False), "medium")
        self.assertEqual(estimate_project_size(self._rfc(7, 2), repo_is_empty=False), "large")
        self.assertEqual(estimate_project_size(self._rfc(2, 7), repo_is_empty=False), "large")
        # Starting from an empty folder is never a small change.
        self.assertEqual(estimate_project_size(self._rfc(2, 1), repo_is_empty=True), "medium")
        # The placeholder area line is not a real deliverable; fenced code is ignored.
        fenced = self._rfc(1, 0).replace("1. Works.", "1. Works.\n\n```bash\n- not a bullet\n```")
        self.assertEqual(estimate_project_size(fenced, repo_is_empty=False), "small")
        self.assertEqual(estimate_project_size("", repo_is_empty=False), "medium")


if __name__ == "__main__":
    unittest.main()
