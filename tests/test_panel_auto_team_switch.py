"""Tests for the panel auto-team switch (config, CLI flags, and lineup profile persistence)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from tests.readiness_fixtures import all_ready_host
from vibebaton import cli, web_server, workflow_recommend
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved
from vibebaton.panel import PanelPhaseError, PanelPhaseResult, build_default_panel_settings, resolve_cli_panel_settings

_CATALOG_MODELS = ensure_resolved(BUNDLED_MODELS)
_SAVED_PANELISTS = [
    {"id": "ux", "perspective": "UX & Copy", "provider": "claude_sub", "model": "claude-opus-5-5@invalid"},
    {"id": "visual", "perspective": "Visual & Structure", "provider": "codex_sub", "model": "gpt-6.2-sol@high"},
    {"id": "safety", "perspective": "Source & Safety", "provider": "codex_sub", "model": "gpt-6.2-astra@high"},
]


def _load_cfg(path: Path):
    return HotReloadConfig(path).reload()


def _write_config(path: Path, panel_block: str) -> Path:
    path.write_text(
        "[daemon]\nmax_parallel_tasks = 1\n\n"
        "[policies]\nbudget_profile = \"balanced\"\n\n"
        "[providers.claude_sub]\ntype = \"cli\"\ncommand = \"claude\"\n\n"
        "[providers.codex_sub]\ntype = \"cli\"\ncommand = \"codex\"\n\n"
        "[roles.tactical_planner]\nprovider = \"claude_sub\"\nmodel = \"claude-opus-5-5\"\n\n"
        + panel_block,
        encoding="utf-8",
    )
    return path


class PanelAutoTeamSwitchTests(unittest.TestCase):
    def test_panel_settings_auto_team_defaults_true_and_parses_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            default_cfg = _load_cfg(_write_config(Path(tmp) / "default.toml", ""))
            self.assertTrue(default_cfg.panel.auto_team)

            off_cfg = _load_cfg(_write_config(
                Path(tmp) / "off.toml",
                "[panel]\nauto_team = false\n\n"
                "[[panel.members]]\nid = \"ux\"\nperspective = \"UX & Copy\"\n"
                "provider = \"claude_sub\"\nmodel = \"claude-opus-5-5\"\n",
            ))
            self.assertFalse(off_cfg.panel.auto_team)
            self.assertEqual(len(off_cfg.panel.members), 1)

    def test_resolve_cli_panel_settings_respects_config_and_cli_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _load_cfg(_write_config(
                Path(tmp) / "baton.toml",
                "[panel]\nauto_team = true\n\n"
                "[[panel.members]]\nid = \"ux\"\nperspective = \"UX & Copy\"\n"
                "provider = \"claude_sub\"\nmodel = \"claude-opus-5-5\"\n",
            ))
            # Default auto_team=True auto-assembles from ready providers.
            auto_settings, auto_plan = resolve_cli_panel_settings(
                cfg,
                ready_providers=["claude_sub", "codex_sub"],
                models=_CATALOG_MODELS,
                ranking={},
            )
            self.assertEqual(auto_plan["source"], "auto")
            self.assertGreaterEqual(len(auto_settings.members), 1)

            # --no-auto-panel overrides to use configured [[panel.members]].
            manual_settings, manual_plan = resolve_cli_panel_settings(
                cfg,
                auto_team_override=False,
                ready_providers=["claude_sub", "codex_sub"],
                models=_CATALOG_MODELS,
                ranking={},
            )
            self.assertEqual(manual_plan["source"], "config")
            self.assertEqual(
                [(m.id, m.provider, m.model) for m in manual_settings.members],
                [("ux", "claude_sub", "claude-opus-5-5")],
            )

            # Explicit --auto-panel with fewer than 2 distinct ready models raises PanelPhaseError.
            with self.assertRaises(PanelPhaseError):
                resolve_cli_panel_settings(
                    cfg,
                    auto_team_override=True,
                    ready_providers=["unknown_provider"],
                    models=_CATALOG_MODELS,
                    ranking={},
                )

    def test_cli_parser_accepts_auto_panel_and_no_auto_panel(self) -> None:
        parser = cli.build_parser()
        ns_default = parser.parse_args(["run", "--rfc", "00_RFC.md", "--mode", "panel"])
        self.assertIsNone(ns_default.auto_panel)
        ns_on = parser.parse_args(["run", "--rfc", "00_RFC.md", "--mode", "panel", "--auto-panel"])
        self.assertIs(ns_on.auto_panel, True)
        ns_off = parser.parse_args(["run", "--rfc", "00_RFC.md", "--mode", "panel", "--no-auto-panel"])
        self.assertIs(ns_off.auto_panel, False)

    def test_cli_auto_team_off_uses_normalized_last_used_specialists(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = _load_cfg(_write_config(repo / "baton.toml", "[panel]\nauto_team = false\n"))
        self.assertFalse(cfg.panel.members)

        settings, plan = resolve_cli_panel_settings(
            cfg, ready_providers=["claude_sub", "codex_sub"], models=_CATALOG_MODELS,
            last_used_panelists=_SAVED_PANELISTS,
        )

        self.assertEqual(plan["source"], "last_used")
        self.assertEqual([(m.id, m.provider, m.model) for m in settings.members], [
            ("ux", "claude_sub", "claude-opus-5-5@medium"),
            ("visual", "codex_sub", "gpt-6.2-sol@high"),
            ("safety", "codex_sub", "gpt-6.2-astra@high"),
        ])
        self.assertEqual(plan["members"][0]["model"], settings.members[0].model)

    def test_cli_auto_team_off_falls_back_when_last_used_cannot_run(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = _load_cfg(_write_config(repo / "baton.toml", "[panel]\nauto_team = false\n"))
        for label, saved, ready in (
            ("missing", None, ["claude_sub", "codex_sub"]),
            ("wrong member IDs", _SAVED_PANELISTS[:2], ["claude_sub", "codex_sub"]),
            ("unready provider", _SAVED_PANELISTS, ["claude_sub"]),
        ):
            with self.subTest(label=label):
                settings, plan = resolve_cli_panel_settings(
                    cfg, ready_providers=ready, models=_CATALOG_MODELS, last_used_panelists=saved,
                )
                self.assertEqual(plan["source"], "config")
                self.assertEqual(settings, build_default_panel_settings(cfg))

    def test_cli_run_uses_readiness_snapshot_and_saved_lineup(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        config = _write_config(repo / "baton.toml", "[panel]\nauto_team = false\n")
        (repo / "00_RFC.md").write_text("# RFC\n\nReview the project.\n", encoding="utf-8")
        credentials_path = repo / "credentials.json"
        lineup_path = credentials_path.with_name("lineup_profiles.json")
        snapshot = workflow_recommend.ReadinessSnapshot(providers=(
            workflow_recommend.ProviderReadiness("claude_sub", "cli", True, True),
            workflow_recommend.ProviderReadiness("codex_sub", "cli", True, True),
            workflow_recommend.ProviderReadiness("agy_sub", "cli", False, True),
            workflow_recommend.ProviderReadiness("gemini_sub", "cli", True, False),
        ), catalog=tuple(_CATALOG_MODELS))
        resolver = self.enterContext(patch("vibebaton.panel.resolve_cli_panel_settings", side_effect=PanelPhaseError("test")))
        self.enterContext(all_ready_host())
        readiness = self.enterContext(patch.object(workflow_recommend, "build_readiness_snapshot", return_value=snapshot))
        self.enterContext(patch.object(cli, "default_credentials_path", return_value=credentials_path))
        self.enterContext(redirect_stdout(StringIO()))
        args = cli.build_parser().parse_args([
            "run", "--repo", str(repo), "--config", str(config), "--rfc", "00_RFC.md", "--mode", "panel",
        ])

        for label, stored, expected in (
            ("missing", None, None),
            ("corrupt", "{", None),
            ("saved", json.dumps({"last_used": {"panelists": _SAVED_PANELISTS}}), _SAVED_PANELISTS),
        ):
            with self.subTest(label=label):
                if stored is not None:
                    lineup_path.write_text(stored, encoding="utf-8")
                readiness.reset_mock()
                resolver.reset_mock()
                self.assertEqual(cli.cmd_run(args), 1)
                readiness.assert_called_once()
                self.assertEqual(resolver.call_args.kwargs, {
                    "auto_team_override": None, "ready_providers": ["claude_sub", "codex_sub"],
                    "models": snapshot.catalog, "last_used_panelists": expected,
                })

    def test_engine_uses_panel_team_recorded_by_cli(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        loader = HotReloadConfig(_write_config(repo / "baton.toml", ""))
        store = StateStore(repo / "state.sqlite")
        run_id = store.create_run(repo_path=repo, rfc_path=repo / "00_RFC.md", mode="panel")
        store.log_event(run_id, "panel_team_selected", actor="cli", payload={
            "source": "last_used", "synthesizer_provider": "codex_sub", "synthesizer_model": "gpt-6.2-sol@low",
            "members": [{
                "id": "recorded", "perspective": "Source & Safety", "provider": "codex_sub", "model": "gpt-6.2-astra@high",
            }],
        })
        engine = OrchestrationEngine(repo, loader, store)
        run_panel = AsyncMock(return_value=PanelPhaseResult(1, 1, 0.0, "", "# Recorded master spec"))
        with patch("vibebaton.engine.run_panel_phase", run_panel):
            self.assertEqual(asyncio.run(engine._ensure_panel_spec(run_id, "# RFC")), "# Recorded master spec")
        run_panel.assert_awaited_once()
        settings = run_panel.await_args.kwargs["settings"]
        self.assertEqual((settings.synthesizer_provider, settings.synthesizer_model), ("codex_sub", "gpt-6.2-sol@low"))
        self.assertEqual([(m.id, m.provider, m.model) for m in settings.members], [
            ("recorded", "codex_sub", "gpt-6.2-astra@high"),
        ])

    def test_lineup_write_locks_the_read_and_releases_after_a_failed_replace(self) -> None:
        from vibebaton.regression_lock import _try_lock

        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "device" / "lineup_profiles.json"
        web_server._correct_lineup_store(path, _CATALOG_MODELS, persist=False)
        self.assertFalse(path.parent.exists())
        web_server._save_lineup_profile(path, "Original", {"planner": "claude_sub"}, {})
        original = path.read_bytes()
        lock = path.with_name(".lineup_profiles.json.lock")
        read = web_server._read_lineup_store

        def inspect_read(target):
            with lock.open("r+b") as other:
                self.assertFalse(_try_lock(other))
            return read(target)

        with (patch.object(web_server, "_read_lineup_store", inspect_read),
              patch("vibebaton.web_server.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError)):
            web_server._save_lineup_profile(path, "Other", {"planner": "codex_sub"}, {})
        self.assertEqual(path.read_bytes(), original)
        with lock.open("r+b") as released:
            self.assertTrue(_try_lock(released))

    def test_lineup_store_persists_panelists_and_panel_auto_team(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "lineup_profiles.json"
            panelists = [
                {"id": "ux", "perspective": "UX & Copy", "provider": "claude_sub", "model": "claude-opus-5-5"},
                {"id": "safety", "perspective": "Source & Safety", "provider": "codex_sub", "model": "gpt-6.2-sol"},
            ]
            saved = web_server._save_lineup_profile(
                store_path, "My Panel", {"planner": "claude_sub"}, {}, panelists=panelists,
            )
            self.assertEqual(saved["profile"]["panelists"], panelists)

            last = web_server._save_last_used_lineup(
                store_path, {"planner": "claude_sub"}, {}, panelists=panelists, panel_auto_team=False,
            )
            self.assertEqual(last["last_used"]["panelists"], panelists)
            self.assertIs(last["last_used"]["panel_auto_team"], False)

            reloaded = web_server._read_lineup_store(store_path)
            self.assertEqual(reloaded["profiles"][0]["panelists"], panelists)
            self.assertEqual(reloaded["last_used"]["panelists"], panelists)
            self.assertIs(reloaded["last_used"]["panel_auto_team"], False)

    def test_lineup_store_corrects_saved_specialists_and_reports_where(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "lineup_profiles.json"
        entry = {"roles": {"planner": "claude_sub"}, "panelists": _SAVED_PANELISTS}
        path.write_text(json.dumps({
            "profiles": [{"id": "my-panel", "name": "My Panel", **entry}], "last_used": entry,
        }), encoding="utf-8")

        result = web_server._correct_lineup_store(path, _CATALOG_MODELS)

        for saved in (result["profiles"][0], result["last_used"]):
            self.assertEqual(saved["panelists"][0], {**_SAVED_PANELISTS[0], "model": "claude-opus-5-5@medium"})
            self.assertEqual(saved["panelists"][1:], _SAVED_PANELISTS[1:])
        self.assertEqual(result["corrections"], [{
            "where": where, "role": "ux", "before": "claude_sub:claude-opus-5-5@invalid",
            "after": "claude_sub:claude-opus-5-5@medium", "reason": "effort_adjusted",
        } for where in ("My Panel", "last_used")])
        self.assertEqual(web_server._correct_lineup_store(path, _CATALOG_MODELS)["corrections"], [])

    def test_resaving_a_profile_without_panelists_keeps_existing_specialists(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "lineup_profiles.json"
        roles = {"planner": "claude_sub"}
        panelists = _SAVED_PANELISTS[1:]
        existing = web_server._save_lineup_profile(path, "My Panel", roles, {}, panelists=panelists)["profile"]

        result = web_server._save_lineup_profile(path, "Renamed", roles, {}, existing["id"], panelists=None)
        self.assertEqual(result["profile"]["panelists"], panelists)
        self.assertEqual(web_server._read_lineup_store(path)["profiles"][0]["panelists"], panelists)

        cleared = web_server._save_lineup_profile(path, "Renamed", roles, {}, existing["id"], panelists=[])
        self.assertNotIn("panelists", cleared["profile"])

    def test_lineup_post_handlers_save_normalized_specialists(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for method, entry_key in (
            ("_post_lineup_profile", "profile"), ("_post_lineup_last_used", "last_used"),
        ):
            with self.subTest(method=method):
                handler = MagicMock()
                handler._send_lineup_update = web_server._CanvasRequestHandler._send_lineup_update.__get__(handler)
                store = directory / "lineup_profiles.json"
                handler.server._shown_lineup_corrections = {store.resolve(): {(1, 1, ())}}
                handler.server.credentials_path = directory / "credentials.json"
                handler.server.repo_path = directory
                handler._catalog_models.return_value = _CATALOG_MODELS
                handler._read_json_body.return_value = {
                    "name": "My Panel", "roles": {"planner": "claude_sub"}, "panelists": _SAVED_PANELISTS,
                }
                getattr(web_server._CanvasRequestHandler, method)(handler)
                handler._send_json.assert_called_once()
                self.assertNotIn(store.resolve(), handler.server._shown_lineup_corrections)
                status, response = handler._send_json.call_args.args
                self.assertEqual(status, 200)
                self.assertEqual(response[entry_key]["panelists"][0]["model"], "claude-opus-5-5@medium")
                self.assertEqual(web_server._correct_lineup_store(store, _CATALOG_MODELS)["corrections"], [])


if __name__ == "__main__":
    unittest.main()
