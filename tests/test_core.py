"""Unit tests for config hot-reload, schemas, SQLite WAL state/quotas, and Git worktree whitelist guard."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vibebaton.config import HotReloadConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.git_ops import (
    GitError,
    _attach_shared_node_modules,
    _detach_shared_node_modules,
    check_path_whitelist,
    commit_worktree_changes,
    create_worktree,
    ensure_git_ready,
    merge_branch_into,
    remove_worktree,
    revert_disallowed_files,
)
from vibebaton.schemas import (
    PlanDAG,
    ReviewVerdict,
    RunStatus,
    SchemaValidationError,
    TaskStatus,
    VerdictKind,
    extract_json_object,
)


def _init_temp_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@vibebaton.local"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "VibeBaton Test"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, capture_output=True)


class TestConfigAndSchemas(unittest.TestCase):
    def test_reviewer_result_must_belong_to_the_requested_target_and_serialize_as_json(self) -> None:
        for invalid in (
            {"target_id": "another-task"}, {"confidence": "NaN"}, {"confidence": "unknown"},
            {"confidence": True}, {"blocking_issues": "missing details"}, {"blocking_issues": [None]},
            {"blocking_issues": [{"line": "unknown"}]}, {"nitpicks": "one note"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(SchemaValidationError):
                ReviewVerdict.from_dict({"verdict": "PASS", **invalid}, default_target="T1")
        verdict = ReviewVerdict.from_dict({"verdict": "PASS"}, default_target="T1")
        self.assertEqual(verdict.target_id, "T1")
        json.dumps(verdict.to_dict(), allow_nan=False)

    def test_plan_list_fields_reject_a_single_string_or_mixed_items(self) -> None:
        for field in ("allowed_paths", "depends_on", "acceptance_criteria", "gate_commands"):
            for invalid in ("one entry", ["valid", False], None):
                task = {"id": "T1", "title": "Task"}
                phase = {"id": "M1", "title": "Phase", "tasks": [task]}
                (phase if field == "gate_commands" else task)[field] = invalid
                with self.subTest(field=field, value=invalid), self.assertRaisesRegex(SchemaValidationError, field):
                    PlanDAG.from_dict({"milestones": [phase]})

    def test_deep_plan_dependencies_are_checked_without_recursion(self) -> None:
        tasks = [{"id": f"T{i}", "title": "Task", "depends_on": [f"T{i + 1}"]} for i in range(1800)]
        tasks[-1]["depends_on"] = []
        plan = {"milestones": [{"id": "phase", "title": "Phase", "tasks": tasks}]}
        self.assertEqual(len(PlanDAG.from_dict(plan).milestones[0].tasks), len(tasks))
        tasks[-1]["depends_on"] = ["T0"]
        with self.assertRaisesRegex(SchemaValidationError, "cycle"):
            PlanDAG.from_dict(plan)

    def test_plan_ids_are_distinct_worktree_and_branch_components(self) -> None:
        def milestone(mid, *tasks):
            return {"id": mid, "title": mid, "tasks": [{"id": tid, "title": tid} for tid in tasks]}

        for milestones in (
            [milestone("M1", "T1", "t1")],
            [milestone("M1", "T1"), milestone("m1", "T2")],
            [milestone("M1", "T1"), milestone("M1", "T2")],
            [milestone("M1", "feature/notes")],
            [milestone("phase 1", "T1")],
            [milestone("M1", "CON")],
            [milestone("M1", "work.lock")],
        ):
            with self.subTest(milestones=milestones), self.assertRaises(SchemaValidationError):
                PlanDAG.from_dict({"milestones": milestones})
        plan = PlanDAG.from_dict({"milestones": [milestone("第一期", "修复-1.2", "T2")]})
        self.assertEqual(plan.milestones[0].tasks[0].id, "修复-1.2")

    def test_legacy_claude_model_ids_in_overrides_are_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "baton.toml"
            cfg_file.write_text(
                '[providers.claude_sub]\ncommand = ["echo"]\n'
                '[providers.p2]\ncommand = ["echo"]\n'
                '[roles.worker]\nprovider = "claude_sub"\nmodel = "opus@high"\n',
                encoding="utf-8",
            )
            cfg = HotReloadConfig(cfg_file).current
            cases = {
                "claude_sub:opus-5.5@medium": "claude-opus-5-5@medium",
                "claude_sub:fable-5.2": "claude-fable-5-2",
                "sonnet-5.5@max": "claude-sonnet-5-5@max",
                "haiku-5.5": "claude-haiku-5-5",
                "claude_sub:claude-opus-5-5@high": "claude-opus-5-5@high",
                "opus@high": "opus@high",
            }
            for override, expected in cases.items():
                role, _ = cfg.resolve_role("worker", model_overrides={"worker": override})
                self.assertEqual(role.model, expected, override)
            # Other providers keep whatever id they were given.
            role, prov = cfg.resolve_role("worker", model_overrides={"worker": "p2:opus-5.5@high"})
            self.assertEqual((prov.name, role.model), ("p2", "opus-5.5@high"))

    def test_hot_reload_and_role_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "baton.toml"
            cfg_file.write_text(
                '[providers.p1]\ncommand = ["echo"]\n'
                '[providers.p2]\ncommand = ["echo"]\n'
                '[roles.worker]\nprovider = "p1"\nmodel = "m-v1"\n',
                encoding="utf-8",
            )
            loader = HotReloadConfig(cfg_file)
            role, prov = loader.current.resolve_role("worker")
            self.assertEqual(role.model, "m-v1")
            self.assertEqual(prov.name, "p1")

            # Override model & provider dynamically
            role_ov, prov_ov = loader.current.resolve_role("worker", model_overrides={"worker": "p2:m-v2"})
            self.assertEqual(role_ov.model, "m-v2")
            self.assertEqual(prov_ov.name, "p2")

            # Modify file on disk -> hot reload picks up new model
            time.sleep(0.05)
            cfg_file.write_text(
                '[providers.p1]\ncommand = ["echo"]\n'
                '[roles.worker]\nprovider = "p1"\nmodel = "m-v3"\n',
                encoding="utf-8",
            )
            os.utime(cfg_file, (time.time() + 2, time.time() + 2))
            self.assertEqual(loader.current.roles["worker"].model, "m-v3")

    def test_hot_reload_survives_schema_key_type_attr_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "baton.toml"
            valid_v1 = (
                '[providers.p1]\ncommand = ["echo"]\n'
                '[roles.worker]\nprovider = "p1"\nmodel = "m-v1"\n'
            )
            cfg_file.write_text(valid_v1, encoding="utf-8")
            loader = HotReloadConfig(cfg_file)
            self.assertEqual(loader.current.roles["worker"].model, "m-v1")

            base_ts = time.time() + 10
            broken_cases = [
                ("missing_key", '[providers.codex_sub]\ncommand = ["echo"]\n[roles.tmp]\nprovider = "codex_sub"\n'),
                ("non_table_provider", 'providers.bad = "str"\n'),
                ("wrong_type_numeric", '[daemon]\ndefault_stall_timeout_sec = []\n'),
            ]
            for idx, (label, content) in enumerate(broken_cases, start=1):
                with self.subTest(case=label):
                    cfg_file.write_text(content, encoding="utf-8")
                    ts = base_ts + idx * 2
                    os.utime(cfg_file, (ts, ts))
                    with self.assertLogs("vibebaton.config", level="WARNING") as logs:
                        self.assertEqual(loader.current.roles["worker"].model, "m-v1")
                        # Same failed mtime should not re-parse or spam warning logs.
                        self.assertEqual(loader.current.roles["worker"].model, "m-v1")
                    self.assertEqual(len(logs.output), 1)

            # Force reload still raises on broken config.
            with self.assertRaises(TypeError):
                loader.reload(force=True)

            # Subsequent valid edit hot-reloads normally.
            cfg_file.write_text(
                '[providers.p1]\ncommand = ["echo"]\n'
                '[roles.worker]\nprovider = "p1"\nmodel = "m-v2"\n',
                encoding="utf-8",
            )
            valid_ts = base_ts + 20
            os.utime(cfg_file, (valid_ts, valid_ts))
            self.assertEqual(loader.current.roles["worker"].model, "m-v2")

            # Initial load still raises on broken config.
            bad_file = Path(tmp) / "bad.toml"
            bad_file.write_text('[roles.tmp]\nprovider = "codex_sub"\n', encoding="utf-8")
            with self.assertRaises(KeyError):
                HotReloadConfig(bad_file)

    def test_parse_config_rejects_non_mapping_provider_and_role_entries(self) -> None:
        cases = (
            ({"providers": {"bad": "str"}}, r"providers\.bad"),
            ({"providers": ["bad"]}, r"Invalid providers"),
            ({"roles": {"bad": "str"}}, r"roles\.bad"),
            ({"roles": ["bad"]}, r"Invalid roles"),
        )
        for raw, pattern in cases:
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, pattern):
                parse_config_dict(raw)

    def test_opencode_http_provider_is_copied_per_config(self) -> None:
        from vibebaton import opencode_api

        with mock.patch.object(opencode_api, "resolve_opencode_api_key", return_value="test-key"):
            cfg1 = parse_config_dict({})
            cfg2 = parse_config_dict({})
        p1 = cfg1.providers["opencode_http"]
        p2 = cfg2.providers["opencode_http"]
        self.assertIsNot(p1, opencode_api.OPENCODE_HTTP_PROVIDER)
        self.assertIsNot(p1, p2)
        p1.cooldown_backoff_sec.append(999)
        self.assertNotIn(999, opencode_api.OPENCODE_HTTP_PROVIDER.cooldown_backoff_sec)
        self.assertNotIn(999, p2.cooldown_backoff_sec)

    def test_plan_dag_cycle_detection(self) -> None:
        cyclic = {
            "rfc_version": "v1",
            "complexity_tier": "M",
            "milestones": [
                {
                    "id": "M1",
                    "title": "Cyclic",
                    "tasks": [
                        {"id": "T1", "title": "A", "depends_on": ["T2"]},
                        {"id": "T2", "title": "B", "depends_on": ["T1"]},
                    ],
                }
            ],
        }
        with self.assertRaises(SchemaValidationError):
            PlanDAG.from_dict(cyclic)

    def test_extract_json_from_fenced_markdown(self) -> None:
        noisy = 'Sure, here is your review:\n```json\n{"verdict": "PASS", "summary": "clean"}\n```\nDone!'
        obj = extract_json_object(noisy)
        verdict = ReviewVerdict.from_dict(obj, default_target="T1", default_reviewer="astra")
        self.assertEqual(verdict.verdict, VerdictKind.PASS)
        self.assertEqual(verdict.target_id, "T1")

    def test_extract_json_deeply_nested_raises_schema_error(self) -> None:
        deep = '{"a":' + "[" * 12000 + "]" * 12000 + "}"
        for sample in (deep, f"```json\n{deep}\n```"):
            with self.assertRaises(SchemaValidationError):
                extract_json_object(sample)


class TestDBAndQuotas(unittest.TestCase):
    def test_late_success_and_window_limit_do_not_clear_billing_exhaustion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            store.trigger_provider_cooldown("p", [60], "balance", quota_kind="billing_exhausted")
            store.reset_provider_backoff("p", only_if_expired=True)
            self.assertEqual(store.get_provider_quota("p")["quota_kind"], "billing_exhausted")
            self.assertEqual(store.trigger_provider_cooldown("p", [30], "window"), 0)
            row = store.get_provider_quota("p")
            self.assertEqual((row["quota_kind"], row["rate_limit_summary"], row["cooldown_hits"]),
                             ("billing_exhausted", "balance", 2))
            store.reset_provider_backoff("p")
            self.assertEqual(store.trigger_provider_cooldown("p", [30], "window"), 30)
            store.trigger_provider_cooldown("p", [60], "new balance", quota_kind="billing_exhausted")
            store.reset_provider_backoff("p", only_if_expired=True, observed_billing_hits=row["cooldown_hits"])
            self.assertEqual(store.get_provider_quota("p")["rate_limit_summary"], "new balance")
            current = store.get_provider_quota("p")["cooldown_hits"]
            store.reset_provider_backoff("p", only_if_expired=True, observed_billing_hits=current)
            self.assertEqual(store.get_provider_quota("p")["quota_kind"], "")

    def test_later_short_retry_does_not_shorten_an_active_provider_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            store.trigger_provider_cooldown("p", [60], "first window")
            wait = store.trigger_provider_cooldown("p", [1], "second response", explicit_wait_sec=1)
            self.assertGreater(wait, 50)
            store.reset_provider_backoff("p", only_if_expired=True)
            self.assertGreater(store.get_provider_cooldown("p"), 50)
            self.assertEqual(store.get_all_quotas()[0]["cooldown_hits"], 2)

    def test_quota_cooldown_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            self.assertEqual(store.get_provider_cooldown("claude_sub"), 0.0)
            wait = store.trigger_provider_cooldown("claude_sub", [2, 5], reason="429 rate limit")
            self.assertEqual(wait, 2.0)
            self.assertGreater(store.get_provider_cooldown("claude_sub"), 0.5)
            store.reset_provider_backoff("claude_sub")
            self.assertEqual(store.get_provider_cooldown("claude_sub"), 0.0)

    def test_read_paths_reap_dead_executor_locks_and_keep_synthetic_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            rfc = repo / "00_RFC.md"
            rfc.write_text("# Demo\n", encoding="utf-8")
            store = StateStore(root / "state.sqlite", workspace=repo)
            plan = PlanDAG.from_dict({
                "milestones": [{"id": "M1", "title": "M1", "tasks": [{"id": "M1-T1", "title": "Task"}]}]
            })

            def seed_stranded(run_id: str, token: str) -> None:
                store.create_run(repo_path=repo, rfc_path=rfc, run_id=run_id)
                store.register_plan(run_id, plan)
                store.update_run_status(run_id, RunStatus.RUNNING)
                store.update_task(run_id, "M1-T1", status=TaskStatus.RUNNING)
                with store._connect() as conn:
                    conn.execute(
                        "INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)",
                        (run_id, token),
                    )

            with mock.patch("vibebaton.db._pid_is_alive", return_value=False):
                # get_run, get_active_run, and list_runs/get_latest_run all recover dead pid locks.
                for idx, reader in enumerate((
                    lambda rid: store.get_run(rid),
                    lambda _rid: store.get_active_run(),
                    lambda _rid: store.get_latest_run(),
                ), start=1):
                    rid = f"run-dead-{idx}"
                    seed_stranded(rid, f"pid:999999:1:dead-{idx}")
                    row = reader(rid)
                    self.assertIsNotNone(row)
                    assert row is not None
                    self.assertEqual(row["id"], rid)
                    self.assertEqual(row["status"], RunStatus.PAUSED.value)
                    self.assertEqual(row["summary"], "Recovered after unexpected executor exit")
                    task = store.get_task(rid, "M1-T1")
                    self.assertIsNotNone(task)
                    assert task is not None
                    self.assertEqual(task["status"], TaskStatus.PENDING.value)
                    with store._connect() as conn:
                        self.assertIsNone(
                            conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (rid,)).fetchone()
                        )
                    self.assertIn("executor_recovered", [ev["kind"] for ev in store.get_events(rid)])
                    store.update_run_status(rid, RunStatus.COMPLETED)

                # Synthetic non-pid tokens are preserved by read paths.
                synth_rid = "run-synthetic-lock"
                seed_stranded(synth_rid, "test-token")
                synth_row = store.get_run(synth_rid)
                self.assertIsNotNone(synth_row)
                assert synth_row is not None
                self.assertEqual(synth_row["status"], RunStatus.RUNNING.value)
                with store._connect() as conn:
                    self.assertIsNotNone(
                        conn.execute("SELECT 1 FROM run_execution_locks WHERE run_id = ?", (synth_rid,)).fetchone()
                    )


class TestGitWorktreeAndWhitelist(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))

    def test_shared_mount_skips_a_redirected_web_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo, wt, other = root / "repo", root / "worktree", root / "other-project"
            modules = repo / "web" / "node_modules"
            modules.mkdir(parents=True)
            wt.mkdir()
            other.mkdir()
            if os.name == "nt":
                from _winapi import CreateJunction
                CreateJunction(str(other), str(wt / "web"))
            else:
                (wt / "web").symlink_to(other, target_is_directory=True)
            _attach_shared_node_modules(repo, wt)
            self.assertFalse(os.path.lexists(other / "node_modules"))
            if os.name == "nt":
                CreateJunction(str(modules), str(other / "node_modules"))
            else:
                (other / "node_modules").symlink_to(modules, target_is_directory=True)
            _detach_shared_node_modules(wt)
            self.assertTrue((other / "node_modules").is_dir())

    def test_tags_do_not_substitute_for_local_work_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            subprocess.run(["git", "branch", "-m", "trunk"], cwd=repo, check=True)
            for tag in ("main", "dev", "baton/t1"):
                subprocess.run(["git", "tag", tag], cwd=repo, check=True)
            self.assertEqual(ensure_git_ready(repo, "main", "dev"), "trunk")
            subprocess.run(["git", "show-ref", "--verify", "--quiet", "refs/heads/dev"], cwd=repo, check=True)
            wt = create_worktree(repo, repo / "scratch", "baton/t1", "dev")
            head = subprocess.check_output(["git", "symbolic-ref", "HEAD"], cwd=wt, text=True)
            self.assertEqual(head.strip(), "refs/heads/baton/t1")
            remove_worktree(repo, wt, "baton/t1")

    def test_renamed_and_committed_files_are_checked_against_final_contents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            subprocess.run(["git", "switch", "-qc", "task"], cwd=repo, check=True)
            dest = "src/说明 [1].md"
            subprocess.run(["git", "mv", "README.md", dest], cwd=repo, check=True)
            for committed in (False, True):
                if committed:
                    subprocess.run(["git", "commit", "-qm", "move"], cwd=repo, check=True)
                result = check_path_whitelist(repo, ["src/**"], "main")
                self.assertEqual(result.changed_files, ["README.md", dest])
                self.assertEqual(result.violations, ["README.md"])
            revert_disallowed_files(repo, result.violations, "main")
            self.assertTrue(check_path_whitelist(repo, ["src/**"], "main").ok)
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "# Demo\n")

    def test_dotfiles_and_runtime_files_keep_their_git_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            (repo / ".settings").write_text("local", encoding="utf-8")
            (repo / ".baton").mkdir()
            (repo / ".baton" / "本地.txt").write_text("local", encoding="utf-8")
            result = check_path_whitelist(repo, ["settings"])
            self.assertEqual(result.changed_files, [".settings"])
            self.assertEqual(result.violations, [".settings"])
            self.assertTrue(commit_worktree_changes(repo, "settings"))
            tree = subprocess.check_output(["git", "ls-tree", "-z", "--name-only", "HEAD"], cwd=repo)
            self.assertNotIn(b".baton", tree.split(b"\0"))

    def test_worker_commit_cannot_carry_runtime_state_into_the_squash_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            subprocess.run(["git", "switch", "-qc", "task"], cwd=repo, check=True)
            (repo / ".baton").mkdir()
            (repo / ".baton" / "panel.txt").write_text("local", encoding="utf-8")
            (repo / "src" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "worker changes"], cwd=repo, check=True)
            self.assertTrue(commit_worktree_changes(repo, "prepare result", base_ref="main"))
            changed = subprocess.check_output(["git", "diff", "--name-only", "main", "HEAD"], cwd=repo, text=True)
            self.assertEqual(changed.splitlines(), ["src/core.py"])
            self.assertTrue((repo / ".baton" / "panel.txt").is_file())

    def test_worktree_creation_preserves_an_occupied_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            target = repo / "scratch"
            target.mkdir()
            note = target / "notes.txt"
            note.write_text("draft", encoding="utf-8")
            with self.assertRaises(GitError):
                create_worktree(repo, target, "baton/t1", "main")
            self.assertEqual(note.read_text(encoding="utf-8"), "draft")

    def test_worktree_creation_preserves_a_different_checked_out_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_temp_git_repo(repo)
            target = create_worktree(repo, repo / "scratch", "local-edits", "main")
            note = target / "notes.txt"
            note.write_text("draft", encoding="utf-8")
            with self.assertRaises(GitError):
                create_worktree(repo, target, "baton/t1", "main")
            self.assertEqual(note.read_text(encoding="utf-8"), "draft")
            remove_worktree(repo, target, "local-edits")

    def test_whitelist_guard_and_squash_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_temp_git_repo(repo)
            ensure_git_ready(repo, "main", "dev")

            wt_root = repo / ".baton" / "worktrees"
            wt = create_worktree(repo, wt_root / "t1", "baton/t1", "dev")
            try:
                # Write an allowed file + a forbidden file
                (wt / "src" / "feature.py").write_text("OK = True\n", encoding="utf-8")
                (wt / "README.md").write_text("ILLEGAL EDIT\n", encoding="utf-8")

                wl = check_path_whitelist(wt, ["src/feature.py"], base_ref="dev")
                self.assertFalse(wl.ok)
                self.assertEqual(wl.violations, ["README.md"])

                revert_disallowed_files(wt, wl.violations, base_ref="dev")
                wl2 = check_path_whitelist(wt, ["src/feature.py"], base_ref="dev")
                self.assertTrue(wl2.ok)

                committed = commit_worktree_changes(wt, "feat: add feature")
                self.assertTrue(committed)
                merge_branch_into(repo, "baton/t1", "dev", "feat(t1): add feature", wt_root)
            finally:
                remove_worktree(repo, wt, branch_name="baton/t1")

            # Verify dev branch has src/feature.py while main working tree remained untouched
            self.assertFalse((repo / "src" / "feature.py").exists())
            show = subprocess.run(
                ["git", "show", "dev:src/feature.py"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("OK = True", show.stdout)

    def test_ensure_git_ready_unborn_repo_creates_empty_root_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "unborn"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
            (repo / "notes.txt").write_text("keep untracked\n", encoding="utf-8")
            (repo / "draft.txt").write_text("user-staged version\n", encoding="utf-8")
            subprocess.run(["git", "add", "draft.txt"], cwd=repo, check=True, capture_output=True)
            staged_draft = subprocess.check_output(["git", "show", ":draft.txt"], cwd=repo)
            (repo / "draft.txt").write_text("newer working version\n", encoding="utf-8")

            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith("GIT_") and k not in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME")
            }
            env["HOME"] = tmp
            env["USERPROFILE"] = tmp
            old_env = os.environ.copy()
            os.environ.clear()
            os.environ.update(env)
            try:
                base = ensure_git_ready(repo, "main", "dev")
            finally:
                os.environ.clear()
                os.environ.update(old_env)

            self.assertEqual(base, "main")
            main_sha = subprocess.run(
                ["git", "rev-parse", "--verify", "main^{commit}"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            dev_sha = subprocess.run(
                ["git", "rev-parse", "--verify", "dev^{commit}"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(main_sha, dev_sha)
            ls_files = subprocess.run(
                ["git", "ls-files"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(ls_files, "draft.txt")
            self.assertEqual(subprocess.check_output(["git", "ls-tree", "-r", "HEAD"], cwd=repo), b"")
            self.assertEqual(subprocess.check_output(["git", "show", ":draft.txt"], cwd=repo), staged_draft)
            self.assertEqual((repo / "draft.txt").read_text(encoding="utf-8"), "newer working version\n")

    def test_whitelist_allows_files_inside_newly_created_untracked_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "skeleton"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
            (repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "root"],
                cwd=repo,
                check=True,
                capture_output=True,
            )

            for rel in (
                "tools/build.ps1",
                "src/00_Header.ps1",
                "src/selftest/Core.Contracts.Tests.ps1",
                "docs/ARCHITECTURE.md",
            ):
                target = repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("# skeleton\n", encoding="utf-8")

            allowed = [
                "tools/build.ps1",
                "src/00_Header.ps1",
                "src/selftest/Core.*.Tests.ps1",
                "docs/ARCHITECTURE.md",
                ".gitignore",
            ]
            wl = check_path_whitelist(repo, allowed, base_ref="main")
            self.assertTrue(wl.ok, f"Unexpected violations: {wl.violations}")
            self.assertEqual(wl.violations, [])

            # An empty untracked nested Git repository is still detected and reverted.
            nested = repo / "rogue_repo"
            nested.mkdir()
            subprocess.run(["git", "init", "-q", str(nested)], check=True, capture_output=True)
            wl_nested = check_path_whitelist(repo, allowed, base_ref="main")
            self.assertFalse(wl_nested.ok)
            self.assertEqual(wl_nested.violations, ["rogue_repo"])
            revert_disallowed_files(repo, wl_nested.violations, base_ref="main")
            self.assertFalse(nested.exists())
            self.assertTrue((repo / "docs" / "ARCHITECTURE.md").is_file())
            self.assertTrue(check_path_whitelist(repo, allowed, base_ref="main").ok)


if __name__ == "__main__":
    unittest.main()
