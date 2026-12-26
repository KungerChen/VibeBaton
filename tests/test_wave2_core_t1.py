"""Regression coverage for report, schema, config, CLI, and Canvas fixes."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from vibebaton import cli, config, report, web_server
from vibebaton.case_export import build_case_meta
from vibebaton.db import StateStore
from vibebaton.schemas import (
    MilestoneSpec,
    PlanDAG,
    RunStatus,
    SchemaValidationError,
    TaskSpec,
    TaskStatus,
    extract_json_object,
    is_worktree_id,
)


class ReportRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.repo / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, self.repo / "rfc.md", mode="panel")

    def _event_at(self, stamp: float, kind: str, **fields: Any) -> None:
        with patch("vibebaton.db.time.time", return_value=stamp):
            self.store.log_event(self.run_id, kind, **fields)

    def _register_task(self, title: str = "Task one") -> None:
        self.store.register_plan(self.run_id, PlanDAG(
            rfc_version="1.0", complexity_tier="S",
            milestones=[MilestoneSpec(id="M1", title="Milestone", tasks=[TaskSpec(id="T1", title=title)])],
        ))

    def _case_billing(self) -> dict[str, Any]:
        return build_case_meta(
            self.store.get_run(self.run_id), [], [], self.store.get_events(self.run_id, limit=-1),
        )["billing"]

    def test_invalid_costs_and_durations_do_not_pollute_totals(self) -> None:
        for index, invalid in enumerate((-5.0, float("inf"), float("nan"), float("-inf"))):
            actor = f"worker:invalid-{index}"
            if index % 2 == 0:
                self._event_at(10.0, "role_invoked", actor=actor)
            self._event_at(11.0, "role_completed", actor=actor, payload={
                "duration_sec": invalid, "cost_usd": invalid,
            })
        self._event_at(12.0, "role_completed", actor="worker:valid", payload={
            "duration_sec": 3.0, "cost_usd": 0.0,
        })

        telemetry = report.compute_run_telemetry(self.store, self.run_id)
        self.assertEqual(telemetry["billing"]["reported_calls"], 1)
        self.assertEqual(telemetry["billing"]["total_cost_usd"], 0.0)
        self.assertEqual(self._case_billing()["total_cost_usd"], 0.0)
        for model in telemetry["models"]:
            with self.subTest(model=model["model"]):
                valid = model["model"] == "valid"
                self.assertEqual(model["duration_sec"], 3.0 if valid else 0.0)
                self.assertEqual(model["share_pct"], 100.0 if valid else 0.0)

    def test_clock_skew_pairs_by_event_order(self) -> None:
        actor = "worker:unpriced"
        self._event_at(100.0, "role_invoked", actor=actor)
        self._event_at(99.9, "role_completed", actor=actor, payload={"cost_usd": 0.01})
        self._event_at(102.0, "role_invoked", actor=actor)
        self._event_at(107.0, "role_completed", actor=actor, payload={"duration_sec": 4.0})

        telemetry = report.compute_run_telemetry(self.store, self.run_id)
        model, = telemetry["models"]
        self.assertEqual(model["calls"], 2)
        self.assertEqual(model["duration_sec"], 4.0)
        self.assertFalse(model["estimated"])
        self.assertIsNone(model["active_started_at"])
        self.assertEqual(telemetry["billing"]["total_calls"], 2)
        self.assertEqual(telemetry["billing"]["total_cost_usd"], 0.01)

    def test_historical_completion_does_not_close_a_later_invocation(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)
        actor = "worker:unpriced"
        self._event_at(101.0, "role_completed", actor=actor, payload={"duration_sec": 3.0})
        self._event_at(100.0, "role_invoked", actor=actor)

        model, = report.compute_run_telemetry(self.store, self.run_id, now_ts=109.0)["models"]
        self.assertEqual(model["calls"], 2)
        self.assertEqual(model["duration_sec"], 12.0)
        self.assertEqual(model["active_started_at"], 100.0)

    def test_active_retry_duration_can_exceed_the_previous_attempt(self) -> None:
        self._register_task()
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)
        self.store.update_task(self.run_id, "T1", status=TaskStatus.RUNNING, duration_sec=4.0)
        self._event_at(1.0, "role_invoked", actor="worker:unpriced", task_id="T1")
        self._event_at(5.0, "role_completed", actor="worker:unpriced", task_id="T1", payload={"duration_sec": 4.0})
        self._event_at(10.0, "role_invoked", actor="worker:unpriced", task_id="T1")

        timing = report.compute_run_telemetry(self.store, self.run_id, now_ts=101.0)["task_timings"]["T1"]
        self.assertEqual(timing, {"duration_sec": 95.0, "started_at": 10.0, "is_active": True})

    def test_report_handles_partial_and_malformed_allocation_events(self) -> None:
        self.store.log_event(self.run_id, "task_allocated", payload={
            "task_id": "T1", "budget_profile": "eco", "pinned": True,
            "provider": "host_native", "model": "test", "reason": "Valid allocation",
        })
        self.store.log_event(self.run_id, "task_allocated", payload={"task_id": "T1"})
        self.store.log_event(self.run_id, "task_allocated", payload={"task_id": [], "budget_profile": {}})
        self.store.log_event(self.run_id, "task_allocated", message="invalid JSON")
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json = '{' WHERE message = 'invalid JSON'")
        self.store.log_event(self.run_id, "task_step_up", payload={"task_id": "T1"})

        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                self.assertIn("Valid allocation", report.generate_battle_report(self.store, self.run_id, lang=lang))

    def test_report_escapes_task_titles_and_localizes_panel_mode(self) -> None:
        self._register_task("One | two\ncontinued")
        self.assertIn(r"One \| two continued", report.generate_battle_report(self.store, self.run_id))
        for mode, label in (("panel", "专家会诊"), ("overnight", "通宵无人值守"), ("interactive", "交互式")):
            with self.subTest(mode=mode):
                run_id = self.store.create_run(self.repo, self.repo / "rfc.md", mode=mode)
                self.assertIn(f"**执行模式**：`{label}`", report.generate_battle_report(self.store, run_id, lang="zh"))

    def test_report_escapes_dynamic_model_cells_and_avoids_pipe_escape_in_master_spec_path(self) -> None:
        self.store.log_event(self.run_id, "role_completed", actor="bulk_worker:org|model@high", payload={
            "duration_sec": 1.0, "prompt_tokens": 10, "completion_tokens": 5,
        })
        self.store.log_event(self.run_id, "panel_synthesized", actor="panel:synthesizer", payload={
            "provider": "codex_sub",
            "model": "gpt|x",
            "master_spec_path": ".baton/panel/master|spec.md",
        })
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                md = report.generate_battle_report(self.store, self.run_id, lang=lang)
                self.assertIn(r"org\|model@high", md)
                self.assertIn("`.baton/panel/master|spec.md`", md)
                self.assertNotIn(r"`.baton/panel/master\|spec.md`", md)

    def test_briefing_ignores_invalid_workspace_and_run_cursors(self) -> None:
        self.store.log_event(self.run_id, "task_passed", message="New work")
        baseline = {"event_id": 0, "at": 1.0}
        for bad in ({}, {"at": 1.0}, {"event_id": 1}, {"event_id": None, "at": 1.0},
                    {"event_id": float("inf"), "at": 1.0}, {"event_id": 1, "at": None},
                    {"event_id": 1, "at": float("nan")}, {"event_id": "invalid", "at": 1.0}):
            with self.subTest(cursor=bad):
                self.assertEqual(report.derive_briefing(self.store, bad, limit=5), {
                    "window": 5, "cursor": None, "has_attention": False, "runs": [],
                })
                digest = report.derive_briefing(self.store, {**baseline, "runs": {self.run_id: bad}})
                self.assertEqual(digest["runs"][0]["since"], baseline)

    def test_panel_pricing_rows_and_case_export_reconcile_to_billing_total(self) -> None:
        self.store.log_event(self.run_id, "role_completed", actor="bulk_worker:worker@high", payload={
            "duration_sec": 2.0, "prompt_tokens": 40, "completion_tokens": 10,
        })
        self.store.log_event(self.run_id, "panel_member_completed", actor="panel:member", payload={
            "provider": "provider", "model": "specialist", "tokens_in": 120, "tokens_out": 80, "cost_usd": None,
        })
        self.store.log_event(self.run_id, "panel_synthesized", actor="panel:synthesizer", payload={
            "provider": "provider", "model": "synthesizer", "tokens_in": 200, "tokens_out": 100, "cost_usd": None,
        })
        self.store.log_event(self.run_id, "panel_member_completed", payload={
            "metered_dispatch": True, "model": "specialist", "tokens_in": 600, "tokens_out": 500, "cost_usd": 1.0,
        })
        rates = {"worker@high": 0.0078, "specialist": 0.0123, "synthesizer": 0.0456}
        with patch.object(report.pricing, "compute_token_cost_usd", side_effect=lambda model, *args: rates[model]):
            md = report.generate_battle_report(self.store, self.run_id)
            replay = self._case_billing()

        self.assertEqual((replay["total_prompt_tokens"], replay["total_completion_tokens"]), (360, 190))
        self.assertAlmostEqual(replay["total_cost_usd"], 0.0657)
        self.assertIn("| `worker@high` | 40 | 10 | $0.0078 |", md)
        self.assertIn("| `specialist` | 120 | 80 | $0.0123 |", md)
        self.assertIn("| `synthesizer` | 200 | 100 | $0.0456 |", md)
        self.assertIn("| **Total** | **360** | **190** | **$0.0657** |", md)
        self.assertIn("3 of 3 calls reported usage.", md)


class SchemaRegressionTests(unittest.TestCase):
    def test_extract_picks_last_complete_object_without_picking_its_nested_dict(self) -> None:
        self.assertEqual(extract_json_object('Checked {foo} config.\n{"verdict": "PASS"}'), {"verdict": "PASS"})
        self.assertEqual(extract_json_object(
            'Ignored {foo} and {"old": true}. Result: {"verdict": {"kind": "PASS"}} trailing prose',
        ), {"verdict": {"kind": "PASS"}})
        with self.assertRaises(SchemaValidationError):
            extract_json_object("No JSON here {foo}")

    def test_task_retry_limits_require_nonnegative_integers_or_null(self) -> None:
        for field in ("max_self_heal", "max_review_rejects"):
            for value in (True, False, "two", "2", 1.5, -1, 0, 2, None):
                with self.subTest(field=field, value=value):
                    data = {"id": "T1", "title": "Test", field: value}
                    if value is None or type(value) is int and value >= 0:
                        self.assertEqual(getattr(TaskSpec.from_dict(data), field), value)
                    else:
                        with self.assertRaisesRegex(SchemaValidationError, field):
                            TaskSpec.from_dict(data)

    def test_worktree_ids_reject_option_like_names(self) -> None:
        self.assertFalse(is_worktree_id("-option"))
        self.assertTrue(is_worktree_id("task-option"))


class ConfigRegressionTests(unittest.TestCase):
    def test_explicit_top_level_sections_must_be_tables(self) -> None:
        for section in ("daemon", "policies", "providers", "roles", "pricing", "notifications", "panel", "limits"):
            for value in (None, []):
                with self.subTest(section=section, value=value), self.assertRaisesRegex(ValueError, section):
                    config.parse_config_dict({section: value})

    def test_invalid_provider_type_prompt_channel_and_regex_name_the_field(self) -> None:
        for field, value in (("type", "native"), ("prompt_via", "pipe"), ("rate_limit_regex", "[")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                config.parse_config_dict({"providers": {"example": {field: value}}})
        for prompt_via in ("stdin", "arg", "file"):
            providers = config.parse_config_dict({"providers": {"example": {
                "type": "http", "prompt_via": prompt_via, "rate_limit_regex": "",
            }}}).providers
            self.assertEqual(providers["example"].prompt_via, prompt_via)

    def test_current_waits_for_an_in_progress_reload(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "baton.json"
        path.write_text('{"policies":{"budget_profile":"eco"}}', encoding="utf-8")
        loader = config.HotReloadConfig(path)
        old_file = path.stat()
        original_read = config._load_raw_mapping
        first_read = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        second_read = threading.Event()

        def read(path: Path) -> dict[str, Any]:
            raw = original_read(path)
            if not first_read.is_set():
                first_read.set()
                if not release.wait(5):
                    raise TimeoutError("First reload was not released")
            else:
                second_read.set()
            return raw

        def read_current() -> config.BatonConfig:
            second_started.set()
            return loader.current

        with patch.object(config, "_load_raw_mapping", side_effect=read), ThreadPoolExecutor(2) as pool:
            first = pool.submit(loader.reload, True)
            try:
                self.assertTrue(first_read.wait(5))
                path.write_text('{"policies":{"budget_profile":"max_quality"}}', encoding="utf-8")
                os.utime(path, ns=(old_file.st_atime_ns, old_file.st_mtime_ns + 1_000_000_000))
                second = pool.submit(read_current)
                self.assertTrue(second_started.wait(5))
                entered_while_locked = second_read.wait(0.25)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5).policies.budget_profile, "eco")
            self.assertEqual(second.result(timeout=5).policies.budget_profile, "max_quality")
        self.assertFalse(entered_while_locked)
        self.assertEqual(loader.current.policies.budget_profile, "max_quality")

    def test_passive_hot_reload_keeps_previous_config_on_invalid_file_and_recovers(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "baton.toml"
        path.write_text('[policies]\nbudget_profile = "eco"\n', encoding="utf-8")
        loader = config.HotReloadConfig(path)
        t0 = path.stat().st_mtime_ns

        # Broken syntax or unknown key on passive .current keeps previous valid config and warns once per mtime.
        path.write_text('[policies]\nbudget_profile = "max_quality"\n[diagnosis]\nunknown_key = true\n', encoding="utf-8")
        os.utime(path, ns=(t0, t0 + 1_000_000_000))
        with self.assertLogs("vibebaton.config", level="WARNING") as logs:
            self.assertEqual(loader.current.policies.budget_profile, "eco")
            self.assertEqual(loader.current.policies.budget_profile, "eco")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("unknown_key", logs.output[0])

        # Explicit force reload still raises.
        with self.assertRaises(ValueError):
            loader.reload(force=True)

        # Fixing the config with a newer mtime recovers cleanly.
        path.write_text('[policies]\nbudget_profile = "max_quality"\n', encoding="utf-8")
        os.utime(path, ns=(t0, t0 + 2_000_000_000))
        self.assertEqual(loader.current.policies.budget_profile, "max_quality")

    def test_passive_hot_reload_keeps_previous_config_when_file_missing_and_recovers(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "baton.toml"
        path.write_text('[policies]\nbudget_profile = "eco"\n', encoding="utf-8")
        loader = config.HotReloadConfig(path)
        t0 = path.stat().st_mtime_ns

        path.unlink()
        with self.assertLogs("vibebaton.config", level="WARNING") as logs:
            self.assertEqual(loader.current.policies.budget_profile, "eco")
            self.assertEqual(loader.current.policies.budget_profile, "eco")
        self.assertEqual(len(logs.output), 1)

        with self.assertRaises(OSError):
            loader.reload(force=True)

        path.write_text('[policies]\nbudget_profile = "max_quality"\n', encoding="utf-8")
        os.utime(path, ns=(t0, t0 + 2_000_000_000))
        self.assertEqual(loader.current.policies.budget_profile, "max_quality")

    def test_initial_load_on_missing_or_invalid_config_raises(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with self.assertRaises(OSError):
            config.HotReloadConfig(tmp / "missing.toml")
        bad = tmp / "bad.toml"
        bad.write_text("[diagnosis]\nunknown_key = true\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            config.HotReloadConfig(bad)


class CliRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config_path = self.repo / "baton.toml"
        self.config_path.write_text("", encoding="utf-8")

    def test_promote_seed_normalizes_parent_segments_and_ignores_the_runner(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "sub").mkdir()
        dest = self.repo / ".bootstrap-runner"
        args = SimpleNamespace(dest=str(self.repo / "sub" / ".." / dest.name))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.cmd_promote_seed(args), 0)
        self.assertEqual((dest / ".gitignore").read_bytes(), b"*\n")
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, check=True, capture_output=True)
        self.assertNotIn(b".bootstrap-runner", status.stdout)

    def test_repromote_keeps_the_two_most_recent_backups(self) -> None:
        dest = self.repo / "runner"
        args = SimpleNamespace(dest=str(dest))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for revision in range(4):
                self.assertEqual(cli.cmd_promote_seed(args), 0)
                (dest / "src" / "revision.txt").write_text(str(revision), encoding="utf-8")
        backups = list(self.repo.glob("runner.previous-*"))
        self.assertEqual(len(backups), 2)
        self.assertEqual({(p / "runner" / "src" / "revision.txt").read_text() for p in backups}, {"1", "2"})

    def test_promote_seed_rejects_linked_destinations_and_parents(self) -> None:
        target = self.repo / "target"
        target.mkdir()
        link = self.repo / "link"
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)

        for dest in (link, link / "runner"):
            with self.subTest(dest=dest), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.cmd_promote_seed(SimpleNamespace(dest=str(dest))), 1)
        self.assertEqual(list(target.iterdir()), [])

    def test_detached_run_rejects_missing_or_nonfile_rfc_before_launching(self) -> None:
        (self.repo / "directory").mkdir()
        for rfc in ("missing.md", "directory"):
            args = SimpleNamespace(repo=str(self.repo), config=str(self.config_path), rfc=rfc,
                                   plan=None, override=[], mode="overnight", detach=True)
            with (self.subTest(rfc=rfc), patch.object(cli, "_spawn_detached_daemon", return_value=123) as spawn,
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err):
                self.assertEqual(cli.cmd_run(args), 2)
                spawn.assert_not_called()
                self.assertIn(rfc, err.getvalue())
                self.assertFalse((self.repo / ".baton" / "state.sqlite").exists())

    def test_default_export_rejects_unsafe_run_ids_before_writing(self) -> None:
        args = SimpleNamespace(repo=str(self.repo), config=str(self.config_path), run_id="../elsewhere",
                               out=None, title=None, no_reviews=False, anonymize=False)
        with (patch.object(cli.case_export, "export_sanitized_case", return_value={"redaction_report": {"clean": True}}),
              patch.object(cli.pricing, "_write_json_atomic") as write,
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err):
            self.assertEqual(cli.cmd_export_case(args), 2)
            write.assert_not_called()
            self.assertIn("run ID", err.getvalue())

    def test_status_and_report_replace_text_the_terminal_cannot_encode(self) -> None:
        _, store = cli._resolve_store(self.repo, self.config_path)
        run_id = store.create_run(self.repo, self.repo / "rfc.md")
        store.update_run_status(run_id, RunStatus.FAILED, summary="测试")
        args = SimpleNamespace(repo=str(self.repo), config=str(self.config_path), run_id=run_id, json=False, out=None)
        for command in (cli.cmd_status, cli.cmd_report):
            with self.subTest(command=command.__name__):
                output = io.BytesIO()
                with io.TextIOWrapper(output, encoding="ascii", errors="strict") as stdout, redirect_stdout(stdout):
                    self.assertEqual(command(args), 0)
                    stdout.flush()
                    self.assertIn(b"??", output.getvalue())


class WebRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.active_path = self.repo / "custom.toml"
        self.active_path.write_text("", encoding="utf-8")
        self.server = web_server.create_server(
            self.repo, port=0, config_path=self.active_path, credentials_path=self.repo / "credentials.json",
        )
        self.addCleanup(self.server.server_close)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.server.shutdown)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        try:
            body = json.dumps(payload) if payload is not None else None
            connection.request(method, path, body, {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_unexpected_handler_failure_returns_json_500(self) -> None:
        with patch.object(web_server._CanvasRequestHandler, "_get_health", side_effect=RuntimeError("private details")):
            self.assertEqual(self._request("GET", "/api/health"), (500, {"error": "Internal server error"}))

    def test_failure_after_sending_response_does_not_send_second_status(self) -> None:
        sent = Mock()
        send_json = web_server._CanvasRequestHandler._send_json

        def record_send(handler, status, body):
            sent(status)
            send_json(handler, status, body)

        def fail_after_send(handler):
            handler._send_json(200, {"started": True})
            raise RuntimeError("after reply")

        with (patch.object(web_server._CanvasRequestHandler, "_send_json", new=record_send),
              patch.object(web_server._CanvasRequestHandler, "_get_health", new=fail_after_send)):
            self.assertEqual(self._request("GET", "/api/health"), (200, {"started": True}))
        sent.assert_called_once_with(200)

    def test_health_uses_workspace_snapshot_taken_under_config_lock(self) -> None:
        @contextmanager
        def switch_workspace_at_unlock():
            yield
            self.server.repo_path = self.repo / "next"
            self.server.store = SimpleNamespace(get_all_quotas=lambda: [{"provider": "next"}])

        self.server.config_lock = switch_workspace_at_unlock()
        status, health = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["repo"], str(self.repo))
        self.assertEqual(health["config_path"], str(self.active_path))
        self.assertEqual(health["quotas"], [])

    def test_toml_role_edit_skips_multiline_values_and_preserves_quoted_headers(self) -> None:
        notes = ('notes = """\n[roles.bulk_worker]\nmodel = "decoy"\n"""\n'
                 "literal = '''\n[other]\nmodel = 'decoy'\n'''\n"
                 'fallback = [\n    ["unused"],  # brackets outside a quoted value\n]\n')
        for header, newline in (("[ roles.bulk_worker ]", "\n"), ('[roles."bulk_worker"]', "\r\n"),
                                ('[ "roles" . \'bulk_worker\' ]', "\n")):
            with self.subTest(header=header):
                original = ('preface = """\n[roles.bulk_worker]\n"""\n'
                            f"{header} # role section\n{notes}model = 'old'  # keep this\n"
                            '[roles.neighbor]\nmodel = "neighbor"\n').replace("\n", newline)
                updated = web_server._set_toml_role_keys(original, "bulk_worker", {"model": "new"})
                self.assertEqual(updated, original.replace("'old'", '"new"'))

    def test_config_puts_edit_the_active_custom_toml_even_with_a_repo_local_file(self) -> None:
        original = (b"[providers.local]\r\n[ roles.\"bulk_worker\" ]\r\n"
                    b"provider = 'local'\r\nmodel = 'previous-model'\r\n")
        self.active_path.write_bytes(original)
        local_path = self.repo / ".baton" / "baton.toml"
        local_contents = b"# A different configuration\n"
        local_path.write_bytes(local_contents)
        self.server.provider_probe = Mock(return_value={})
        for path, data in (
            ("roles/bulk_worker", {"model": "new-model"}),
            ("budget", {"budget_profile": "eco"}),
            ("limits", {"max_invocations": 2, "max_model_minutes": 0, "max_reported_cost_usd": 0}),
        ):
            with self.subTest(path=path):
                status, response = self._request("PUT", f"/api/config/{path}", data)
                self.assertEqual(status, 200, response)
        self.assertIn(b'model = "new-model"\r\n', self.active_path.read_bytes())
        self.assertEqual(self.server.loader.current.policies.budget_profile, "eco")
        self.assertEqual(self.server.loader.current.limits.max_invocations, 2)
        self.assertEqual(local_path.read_bytes(), local_contents)
