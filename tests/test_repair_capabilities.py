"""M3-T04: local Studio evidence through preview and the dispatch decision."""
import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vibebaton import allocation, model_catalog, review_repair as rr
from vibebaton.config import parse_config_dict, BatonConfig, DaemonSettings, PolicySettings, ProviderConfig, RoleConfig
from vibebaton.panel_ranking import normalize_model_name
from vibebaton.schemas import SchemaValidationError, TaskSpec
from tests.test_repair_routing import EXPERT, HIGH, WORKER, entry, initial, repaired, reviewed


CORE = rr.RepairTarget("critical_executor", "agy_sub", "gemini-4-carbon", "medium")
BACKUP = rr.RepairTarget("bulk_worker", "dsh_deepseek", "deepseek-v4-pro", "high")
TARGETS = (WORKER, EXPERT, CORE, BACKUP)


class RepairCapabilitiesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "model_catalog_cache.json"
        self.cache.write_text(json.dumps({
            "cli_models": {"codex_sub": {t.model: ["medium", "high"] for t in (WORKER, EXPERT)},
                           "agy_sub": {CORE.model: ["medium", "max"]}},
            "cli_speeds": {"codex_sub": {WORKER.model: ["fast"]}},
        }))
        self.board = self.root / "scene_ranking_cache.json"
        self.board.write_text(json.dumps({"boards": {"Agentic Code": {"ranks": {
            normalize_model_name(t.model): n for n, t in enumerate((CORE, EXPERT, WORKER, BACKUP), 1)
        }}}}))
        self.cfg = BatonConfig(DaemonSettings(), PolicySettings(), {
            t.provider: ProviderConfig(t.provider, command=["worker", "{model_name}", "{effort}", "{speed}"])
            for t in TARGETS
        }, {t.role: RoleConfig(t.role, t.provider, t.spec) for t in (WORKER, EXPERT)})
        self.cfg.source_path = self.root / "config.toml"
        self.cfg.source_path.write_bytes(b"[policies]\nmax_review_rejects = 2\n")
        self.status = dict.fromkeys(self.cfg.providers, "ready")
        self.auth = rr.RepairAuthorization(str(self.root), (rr.RepairSeat(WORKER, "default"),))
        self.first = reviewed(initial())
        self.second = reviewed(repaired(self.first, rr.RepairDecision(
            "dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)))
        for name in ("vibebaton.cli_runner.invoke_provider", "vibebaton.model_catalog.probe_cli_models",
                     "vibebaton.model_catalog.probe_cli_declared_efforts", "vibebaton.config.build_model_catalog"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def route(self, **kwargs):
        return allocation.build_repair_routing(
            self.cfg, self.auth, credentials_path=self.root / "credentials.json",
            provider_states=self.status, **kwargs,
        )

    def test_workspace_directory_order_and_domain(self):
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        self.auth = replace(self.auth, seats=(
            rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(CORE, "scene", "core"),
            rr.RepairSeat(EXPERT, "lineup", "expert"), rr.RepairSeat(BACKUP, "lineup", fallback=True),
        ))
        preview = rr.preview_repair(self.route(domain="backend"))
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                if reverse:
                    self.cfg.roles = dict(reversed(self.cfg.roles.items()))
                route = self.route(domain="backend", confirmed=preview)
                self.assertEqual(rr.preview_repair(route), preview)
                self.assertEqual([(t.model, rr.repair_capability(t, route).tier) for t in TARGETS], [
                    ("gpt-6-luna", "eco"), ("gpt-6.1-terra", "eco"),
                    ("gemini-4-carbon", "flagship"), ("deepseek-v4-pro", "standard"),
                ])
                slot = next(s for s in preview.slots if s.start == WORKER)
                self.assertEqual(slot.upgrades[0].target, CORE)
                self.assertEqual(rr.choose_repair(self.second, route).option, slot.upgrades[0])
                no_board = rr.choose_repair(self.second, self.route())
                self.assertEqual(no_board.option, rr.RepairOption(EXPERT, role_takeover=True))
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)

    def test_same_role_needs_better_rank_and_current_evidence(self):
        core = replace(CORE, role=WORKER.role)
        self.auth = replace(self.auth, seats=(
            rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(core, "scene", "core"),
        ))
        snapshot = rr.preview_repair(self.route(domain="backend"))
        slot = next(s for s in snapshot.slots if s.start == WORKER)
        self.assertEqual(slot.upgrades, (rr.RepairOption(core, capability_upgrade=True),))
        for domain, action in (("backend", "dispatch"), ("frontend", "stop"), ("", "stop")):
            with self.subTest(domain=domain):
                route = self.route(domain=domain, confirmed=snapshot)
                decision = rr.choose_repair(self.second, route)
                self.assertEqual(decision.action, action)
                if action == "dispatch":
                    self.assertEqual(decision.option, slot.upgrades[0])
        self.status[core.provider] = "cooldown"
        self.assertEqual(rr.choose_repair(self.second, self.route(domain="backend", confirmed=snapshot)).action,
                         "wait")
        self.status[core.provider] = "ready"
        self.cache.write_text("{}")
        refreshed = self.route(domain="backend", confirmed=snapshot)
        self.assertEqual(rr.choose_repair(self.second, refreshed).action, "stop")

    def test_evidence_matrix_keeps_approved_minor_fix(self):
        for field, value, valid in (
            ("effort_sources", {"codex_sub": "cli_models"}, True),
            ("effort_sources", {"codex_sub": "cli_declared"}, True),
            ("effort_sources", {"codex_sub": "default"}, False),
            ("effort_sources", {"codex_sub": "feed"}, False),
            ("effort_sources", None, False), ("provider_listed", None, True),
            ("provider_listed", ["other"], True), ("provider_efforts", {}, False),
            ("provider_efforts", {"codex_sub": []}, False), ("provider_speeds", {}, False),
            ("id", "different", False),
        ):
            model = entry(WORKER, efforts=("medium", "high"))
            if value is None:
                model.pop(field)
            else:
                model[field] = value
            with self.subTest(field=field, value=value), patch.object(
                model_catalog, "get_model_catalog", return_value={"models": [model]}
            ):
                if value == {"codex_sub": "default"}:
                    normalized = model_catalog.normalize_spec_string("codex_sub:" + HIGH.spec, [model])
                    self.assertEqual(normalized["reason"], "ok")
                route = self.route()
                preview = rr.preview_repair(route)
                if value == {"codex_sub": []}:
                    self.assertEqual(rr.choose_repair(self.first, route).reason, "unavailable")
                    self.assertNotIn(WORKER, route.availability)
                else:
                    self.assertEqual(rr.choose_repair(self.first, route).option.target, WORKER)
                self.assertEqual([o.target for o in preview.slots[0].upgrades], [HIGH] if valid else [])
                decision = rr.choose_repair(self.second, replace(route, confirmed=preview))
                self.assertEqual(decision.action, "dispatch" if valid else "stop")
                if valid:
                    self.assertEqual(decision.option.target, HIGH)

    def test_configured_claude_model_newer_than_the_table_can_step_up_and_stand_in(self):
        """Claude Code 没有可读的型号清单。写进配置的新型号照样能提高强度，也能当返修备用。"""
        claude = rr.RepairTarget(EXPERT.role, "claude_sub", "claude-opus-99", "medium")
        self.cache.write_text(json.dumps({
            "models": [{"id": claude.model, "family": "claude", "providers": [claude.provider]}],
            "cli_declared": {claude.provider: ["medium", "high", "max"]},
        }))
        self.cfg.providers[claude.provider] = ProviderConfig(claude.provider, command=["worker", "{model_name}", "{effort}"])
        self.status[claude.provider] = "ready"
        self.auth = replace(self.auth, seats=(rr.RepairSeat(claude, "default", "expert"),))
        slot = rr.preview_repair(self.route(), milestone=True).slots[0]
        self.assertEqual((slot.restriction, [o.target.effort for o in slot.upgrades]), ("", ["high", "max"]))
        backup = replace(claude, role=WORKER.role)
        self.auth = replace(self.auth, seats=(rr.RepairSeat(WORKER, "default"), rr.RepairSeat(backup, "default", fallback=True)))
        self.assertEqual(rr.preview_repair(self.route()).slots[0].fallbacks, (backup,))

    def test_catalog_declares_no_effort_for_gemini_cli(self):
        target = replace(CORE, role=WORKER.role, provider="gemini_sub")
        self.cfg.providers[target.provider] = ProviderConfig(target.provider, command=["worker", "{model}"])
        self.status[target.provider] = "ready"
        self.auth = replace(self.auth, seats=(rr.RepairSeat(target, "node"),))
        models = model_catalog.resolve_catalog_efforts([entry(target)], dsh_efforts={})
        self.assertEqual(models[0]["effort_sources"][target.provider], "cli_declared")
        self.assertEqual(models[0]["provider_efforts"][target.provider], [])
        normalized = model_catalog.normalize_spec_string(target.provider + ":" + target.spec, models)
        self.assertEqual(normalized["reason"], "effort_removed")
        with patch.object(model_catalog, "get_model_catalog", return_value={"models": models}):
            route = self.route()
            self.assertEqual(route.unavailable_reasons[target], "unsupported_spec")
            self.assertEqual(rr.choose_repair(self.first, route).reason, "unavailable")
            self.auth = replace(self.auth, seats=(rr.RepairSeat(replace(target, effort=""), "node"),))
            self.assertEqual(rr.choose_repair(self.first, self.route()).action, "dispatch")

    def test_writable_templates_and_authorized_seats_only(self):
        provider = self.cfg.providers[WORKER.provider]
        for command in ([], ["worker", "{model_name}", "{speed}"], ["worker", "{model}"],
                        ["worker", "{model}", "{speed}", "--sandbox=read-only"],
                        ["worker", "{model}", "{speed}", "--permission-mode", "plan"]):
            with self.subTest(command=command):
                provider.command = command
                self.assertFalse(self.route().availability)
                self.assertEqual(rr.choose_repair(self.first, self.route()).action, "stop")
        provider.command = ["worker", "{model}", "{speed}"]
        self.cfg.providers["remote"] = ProviderConfig("remote", type="http", command=provider.command)
        self.status.update(remote="ready", host_native="ready")
        self.auth = replace(self.auth, seats=(
            rr.RepairSeat(WORKER, "default"), rr.RepairSeat(EXPERT, "lineup", "review"),
            rr.RepairSeat(replace(CORE, provider="host_native"), "scene"),
            rr.RepairSeat(replace(CORE, provider="remote"), "lineup"),
        ))
        self.assertEqual(set(self.route().availability), {WORKER, HIGH})
        del self.status[WORKER.provider]
        self.assertFalse(self.route().availability)

    def test_shipped_patch_and_unknown_default(self):
        provider = self.cfg.providers[BACKUP.provider]
        provider.command = ["dsh", "--patch", "{package_root}/presets/dsh-headless-deepseek.patch.yml"]
        for effort, expected in (("high", ["max"]), ("", []), ("ultra", [])):
            with self.subTest(effort=effort):
                target = replace(BACKUP, effort=effort)
                self.auth = replace(self.auth, seats=(rr.RepairSeat(target, "default"),))
                route = self.route()
                self.assertEqual([o.target.effort for o in rr.preview_repair(route).slots[0].upgrades], expected)
                self.assertEqual(target in route.availability, effort != "ultra")
        provider.command[-1] = "custom.patch.yml"
        self.auth = replace(self.auth, seats=(rr.RepairSeat(BACKUP, "default"),))
        self.assertFalse(self.route().availability)

    def test_wait_rechecks_lock_fallback_and_exhaustion(self):
        snapshot = rr.preview_repair(self.route())
        for status in ("busy", "cooldown"):
            self.status[WORKER.provider] = status
            decision = rr.choose_repair(self.second, self.route(confirmed=snapshot))
            self.assertEqual((decision.action, decision.planned), ("wait", HIGH))
            self.assertEqual((self.second.repairs_used, self.second.valid_rejects), (1, 2))
            del self.status[WORKER.provider]
            self.assertEqual(rr.choose_repair(self.second, self.route(confirmed=snapshot)).action, "stop")
            self.status[WORKER.provider] = "ready"
            self.assertEqual(rr.choose_repair(self.second, self.route(confirmed=snapshot)).option.target, HIGH)
            self.assertEqual(rr.choose_repair(self.second, self.route(confirmed=snapshot, tried=(HIGH,))).action,
                             "stop")
        self.auth = replace(self.auth, seats=(rr.RepairSeat(WORKER, "node"), rr.RepairSeat(BACKUP, "retry")))
        self.assertEqual(rr.choose_repair(self.first, self.route()).option.target, BACKUP)
        self.assertEqual(rr.choose_repair(self.second, self.route()).reason, "locked")
        self.auth = replace(self.auth, seats=(rr.RepairSeat(WORKER, "scene"), rr.RepairSeat(BACKUP, "lineup")))
        snapshot = rr.preview_repair(self.route())
        del self.cfg.providers[WORKER.provider]
        decision = rr.choose_repair(self.first, self.route(confirmed=snapshot))
        self.assertEqual(decision.option, rr.RepairOption(BACKUP, availability_fallback=True))

    def test_new_contract_freezes_limit_in_serialized_state(self):
        for kind, override, expected in (("task", 0, 0), ("task", None, 2), ("milestone", None, 2)):
            task = TaskSpec("T1", "Work", max_review_rejects=override) if kind == "task" else None
            candidate = initial(kind).candidate
            self.cfg.policies.max_review_rejects = 2
            state = allocation.initial_repair_state(self.cfg, candidate, task)
            self.cfg.policies.max_review_rejects = -1
            self.assertEqual(rr.decode_state(json.dumps(asdict(state))).repair_limit, expected)
            with self.assertRaises(SchemaValidationError):
                allocation.initial_repair_state(self.cfg, candidate, task)
            with self.assertRaises(SchemaValidationError):
                self.route()

    def test_project_limit_validated_before_lossy_legacy_conversion(self):
        for limit in (-1, -0.5, True, False, 1.5, 0, 1, 2, 3):
            with self.subTest(limit=limit):
                cfg = parse_config_dict({"policies": {"max_review_rejects": limit}})
                self.assertEqual(cfg.policies.max_review_rejects, int(limit))
                if type(limit) is int and limit >= 0:
                    self.assertEqual(allocation.repair_limit(cfg), limit)
                else:
                    with self.assertRaises(SchemaValidationError):
                        allocation.repair_limit(cfg, TaskSpec("T1", "test", max_review_rejects=3))

    def test_invalid_placeholder_is_never_a_writable_target(self):
        provider = self.cfg.providers[WORKER.provider]
        for token in ("{{effort}}", "{bad_flag}", "{effort", "{effort}}", "{bad{effort}}", "--sandbox={}"):
            with self.subTest(token=token):
                provider.command = ["worker", "{model_name}", "{effort}", "{speed}", token]
                route = self.route()
                self.assertFalse(route.availability)
                self.assertEqual(rr.preview_repair(route).slots[0].unavailable_reason, "invalid_command")
                self.assertEqual(rr.choose_repair(self.first, route).action, "stop")
        provider.command = ["worker", "{model_name}", "{effort}", "{speed}", "--sandbox", "workspace-write"]
        self.assertEqual(set(self.route().availability), {WORKER, HIGH})
