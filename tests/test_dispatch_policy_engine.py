"""运行快照、场景与角色备用链共用派发策略。"""

import json
from unittest.mock import patch

from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton.cli_runner import CLIResult


class DispatchPolicyEngineTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"codex_sub": {}, "openai_http": {}, "dsh_deepseek": {}, "agy_sub": {}},
            "roles": {"bulk_worker": {
                "provider": "codex_sub", "model": "main",
                "fallback": [{"provider": "openai_http", "model": "backup"}],
            }},
        }), encoding="utf-8")

    def blocked(self, rid):
        return [json.loads(e["payload_json"]) for e in self.store.get_events(rid, limit=-1)
                if e["kind"] == "dispatch_candidates_blocked"]

    async def invoke(self, rid, **kwargs):
        return await self.engine._invoke_role(rid, "bulk_worker", "work", self.repo, "task", {}, **kwargs)

    async def exhaust_primary(self, selection, *, project_lock=False):
        rid = self.store.create_run(self.repo, self.rfc_path, guided_launch_selection=selection)
        self.engine.cfg.policies.subscription_only = project_lock
        self.cli.side_effect = [
            CLIResult("rate_limited", 1, "", "empty", 0, [], quota_kind="billing_exhausted"),
            CLIResult("ok", 0, "done", "", 0, []),
        ]
        result, actor = await self.invoke(rid)
        return result.status, actor, [c.args[0].name for c in self.cli.await_args_list], self.blocked(rid)

    async def test_locked_billing_exhaustion_preserves_primary_failure(self):
        status, actor, calls, events = await self.exhaust_primary({"subscription_only": True})
        self.assertEqual((status, actor, calls), ("rate_limited", "codex_sub:main", ["codex_sub"]))
        self.assertEqual(events, [{
            "subscription_only": True, "kept": ["codex_sub:main"],
            "blocked_by_subscription_lock": ["openai_http:backup"], "blocked_by_predicate": [],
        }])

    async def test_explicit_false_wins_over_project_lock(self):
        self.assertEqual(await self.exhaust_primary({"subscription_only": False}, project_lock=True),
                         ("ok", "openai_http:backup", ["codex_sub", "openai_http"], []))

    async def test_old_snapshot_defaults_to_unlocked(self):
        self.assertEqual(await self.exhaust_primary({"locale": "en"}),
                         ("ok", "openai_http:backup", ["codex_sub", "openai_http"], []))

    async def test_old_snapshot_inherits_explicit_project_lock(self):
        self.assertEqual((await self.exhaust_primary({}, project_lock=True))[2], ["codex_sub"])

    async def test_predicate_skips_primary_preserving_scene_and_fallback_order(self):
        rid = self.store.create_run(self.repo, self.rfc_path)
        self.cli.side_effect = [CLIResult("error", 1, "", "failed", 0, []), CLIResult("ok", 0, "", "", 0, [])]
        _, actor = await self.invoke(
            rid, preferred=("agy_sub:first", "codex_sub:main"),
            candidate_predicate=lambda p, m: (p, m) != ("codex_sub", "main"),
        )
        self.assertEqual(actor, "openai_http:backup")
        self.assertEqual([c.args[0].name for c in self.cli.await_args_list], ["agy_sub", "openai_http"])
        self.assertEqual(self.blocked(rid)[0]["blocked_by_predicate"], ["codex_sub:main"])

    def test_unlocked_cli_keeps_legacy_selection_events(self):
        from vibebaton.schemas import RunStatus

        with patch("vibebaton.engine.resolve_launch_base_sha", return_value="0" * 40), \
                patch("vibebaton.engine.create_fresh_branch"):
            for selection in (None, {"pause_after_plan": True}):
                rid = self.engine.create_run(self.rfc_path, guided_launch_selection=selection)
                self.assertEqual(list(self.engine._launch_selections(rid)), [selection] if selection else [])
                self.store.update_run_status(rid, RunStatus.COMPLETED)

    async def test_launch_freezes_project_default_and_blocks_entire_chain_once(self):
        self.engine.cfg.policies.subscription_only = True
        with patch("vibebaton.engine.resolve_launch_base_sha", return_value="0" * 40), \
                patch("vibebaton.engine.create_fresh_branch"):
            rid = self.engine.create_run(self.rfc_path)
        self.engine.cfg.policies.subscription_only = False
        result, _ = await self.invoke(rid, preferred=("dsh_deepseek:first",), candidate_predicate=lambda p, m: False)
        self.assertEqual(result.status, "error")
        self.cli.assert_not_awaited()
        self.assertEqual(self.blocked(rid), [{
            "subscription_only": True, "kept": [], "blocked_by_predicate": ["codex_sub:main"],
            "blocked_by_subscription_lock": ["dsh_deepseek:first", "openai_http:backup"],
        }])
