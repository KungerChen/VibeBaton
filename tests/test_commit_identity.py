"""Unit and engine tests for ``vibebaton.git_ops.ensure_commit_identity`` and ``ensure_git_ready``."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import repair_fixtures as fx
from tests.no_identity_env import init_repo_without_identity, no_identity_env, run_git
from vibebaton import engine as engine_module
from vibebaton import git_ops
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


_DEFAULT_IDENTITY_EVENT_MSG = (
    "Set a default commit identity (VibeBaton <vibebaton@localhost>) "
    "in this repository's local git config; change it with git config."
)


def _local_config(repo: Path, key: str) -> str | None:
    proc = run_git(repo, "config", "--local", key, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


class CommitIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_non_git_directory_returns_false_without_calling_git_config(self) -> None:
        plain_dir = self.root / "not-a-repo"
        plain_dir.mkdir()
        missing_dir = self.root / "does-not-exist"

        with no_identity_env():
            with mock.patch.object(git_ops, "_run_git", wraps=git_ops._run_git) as run_git_spy:
                self.assertFalse(git_ops.ensure_commit_identity(plain_dir))
                self.assertFalse(git_ops.ensure_commit_identity(missing_dir))
                run_git_spy.assert_not_called()

    def test_both_keys_missing_writes_local_defaults_and_returns_true(self) -> None:
        repo = init_repo_without_identity(self.root / "both-missing")
        with no_identity_env():
            self.assertTrue(git_ops.ensure_commit_identity(repo))
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            # Idempotent once defaults are present.
            self.assertFalse(git_ops.ensure_commit_identity(repo))

            (repo / "change.txt").write_text("hello\n", encoding="utf-8")
            run_git(repo, "add", "change.txt")
            run_git(repo, "commit", "-q", "-m", "follow-up")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%an <%ae>").stdout.strip(),
                "VibeBaton <vibebaton@localhost>",
            )

    def test_only_missing_key_is_written_when_other_is_present(self) -> None:
        repo_name_only = init_repo_without_identity(self.root / "name-only")
        run_git(repo_name_only, "config", "--local", "user.name", "Ada Lovelace")

        repo_email_only = init_repo_without_identity(self.root / "email-only")
        run_git(repo_email_only, "config", "--local", "user.email", "ada@example.invalid")

        with no_identity_env():
            self.assertTrue(git_ops.ensure_commit_identity(repo_name_only))
            self.assertEqual(_local_config(repo_name_only, "user.name"), "Ada Lovelace")
            self.assertEqual(_local_config(repo_name_only, "user.email"), "vibebaton@localhost")

            self.assertTrue(git_ops.ensure_commit_identity(repo_email_only))
            self.assertEqual(_local_config(repo_email_only, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo_email_only, "user.email"), "ada@example.invalid")

    def test_existing_local_and_global_identities_are_untouched_and_return_false(self) -> None:
        local_repo = init_repo_without_identity(self.root / "local-id")
        run_git(local_repo, "config", "--local", "user.name", "Grace Hopper")
        run_git(local_repo, "config", "--local", "user.email", "grace@example.invalid")

        with no_identity_env():
            self.assertFalse(git_ops.ensure_commit_identity(local_repo))
            self.assertEqual(_local_config(local_repo, "user.name"), "Grace Hopper")
            self.assertEqual(_local_config(local_repo, "user.email"), "grace@example.invalid")

        global_repo = init_repo_without_identity(self.root / "global-id")
        global_cfg = self.root / "gitconfig"
        global_cfg.write_text("[user]\n\tname = Global User\n\temail = global@example.invalid\n", encoding="utf-8")

        with no_identity_env(extra_env={"GIT_CONFIG_GLOBAL": str(global_cfg)}):
            self.assertFalse(git_ops.ensure_commit_identity(global_repo))
            self.assertIsNone(_local_config(global_repo, "user.name"))
            self.assertIsNone(_local_config(global_repo, "user.email"))

    def test_env_var_identity_still_writes_local_defaults_while_commit_uses_env_vars(self) -> None:
        repo = init_repo_without_identity(self.root / "env-var-id")
        env_identity = {
            "GIT_AUTHOR_NAME": "Env Author",
            "GIT_AUTHOR_EMAIL": "env-author@example.invalid",
            "GIT_COMMITTER_NAME": "Env Committer",
            "GIT_COMMITTER_EMAIL": "env-committer@example.invalid",
        }

        with no_identity_env(extra_env=env_identity):
            self.assertTrue(git_ops.ensure_commit_identity(repo))
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")

            (repo / "work.txt").write_text("data\n", encoding="utf-8")
            run_git(repo, "add", "work.txt")
            run_git(repo, "commit", "-q", "-m", "env commit")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%an <%ae> | %cn <%ce>").stdout.strip(),
                "Env Author <env-author@example.invalid> | Env Committer <env-committer@example.invalid>",
            )

    def test_ensure_git_ready_delegates_unborn_identity_to_ensure_commit_identity(self) -> None:
        repo = self.root / "unborn"
        repo.mkdir()
        run_git(repo, "init", "-q", "-b", "main")
        run_git(repo, "config", "--local", "user.useConfigOnly", "true")

        with no_identity_env():
            with mock.patch.object(
                git_ops, "ensure_commit_identity", wraps=git_ops.ensure_commit_identity
            ) as spy:
                base = git_ops.ensure_git_ready(repo, "main", "dev")
                spy.assert_called_once_with(repo)
            self.assertEqual(base, "main")
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%s").stdout.strip(),
                "chore: initialize repository",
            )


class EngineCommitIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config_path = self.root / "baton.json"
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False},
            "notifications": {"enabled": False},
            "pricing": {"auto_sync": False},
            "diagnosis": {"auto_apply": False},
            "policies": {"auto_resolve_merge_conflicts": False},
            "providers": {"worker": {"command": ["worker", "--model", "{model}"]}},
            "roles": {
                "bulk_worker": {"provider": "worker", "model": "flash@low"},
                "critical_executor": {"provider": "worker", "model": "flash@low"},
                "milestone_reviewer": {"provider": "worker", "model": "flash@low"},
            },
        }), encoding="utf-8")
        self.rfc_path = self.root / "rfc.md"
        self.rfc_path.write_text("# Identity test\n\n## Verification & Acceptance Criteria\n1. Write work.txt with the configured identity.\n", encoding="utf-8")
        self.plan_path = self.root / "plan.json"
        plan = PlanDAG(
            "v1",
            "Identity",
            [
                MilestoneSpec(
                    "M1",
                    "Commit identity",
                    tasks=[
                        TaskSpec(
                            "T1",
                            "Write output file",
                            reviewer_role=None,
                            max_self_heal=0,
                            pinned=True,
                            assigned_model="flash@low",
                        )
                    ],
                )
            ],
        )
        self.plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        self.enterContext(mock.patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        self.enterContext(mock.patch(
            "vibebaton.engine.diagnosis.auto_diagnose_failed_run",
            new=mock.AsyncMock(return_value=None),
        ))

    def _make_engine(self, repo: Path) -> tuple[StateStore, OrchestrationEngine]:
        store = StateStore(repo / ".baton" / "state.sqlite")
        engine = OrchestrationEngine(repo, HotReloadConfig(self.config_path), store)
        return store, engine

    def _stub_cli(self, *, fail: bool = False) -> Any:
        state = {"fail": fail}

        async def _runner(provider: Any, **kwargs: Any) -> CLIResult:
            role = kwargs["extra_env"]["VIBEBATON_ROLE"]
            if role == "milestone_reviewer":
                return CLIResult("ok", 0, fx.pass_review(kwargs["prompt"], "OK"), "", 0.0, [])
            if state["fail"]:
                return CLIResult("failed", 1, "", "simulated failure", 0.0, [])
            workdir = Path(kwargs["workdir"])
            (workdir / "work.txt").write_text("done\n", encoding="utf-8")
            return CLIResult("ok", 0, "done", "", 0.0, [])

        return state, _runner

    def _identity_events(self, store: StateStore, run_id: str) -> list[dict[str, Any]]:
        return [e for e in store.get_events(run_id, limit=-1) if e["kind"] == "git_identity_defaulted"]

    async def test_repo_without_identity_defaults_local_config_logs_event_and_commits(self) -> None:
        repo = init_repo_without_identity(self.root / "no-id-repo")
        store, engine = self._make_engine(repo)
        _, cli_stub = self._stub_cli()
        self.enterContext(mock.patch("vibebaton.engine.run_provider_cli", side_effect=cli_stub))

        call_order: list[str] = []
        orig_identity = engine_module.ensure_commit_identity
        orig_ready = engine_module.ensure_git_ready

        def _spy_identity(target: Path) -> bool:
            call_order.append("ensure_commit_identity")
            return orig_identity(target)

        def _spy_ready(target: Path, *args: Any, **kwargs: Any) -> str:
            call_order.append("ensure_git_ready")
            return orig_ready(target, *args, **kwargs)

        with (
            no_identity_env(),
            mock.patch.object(engine_module, "ensure_commit_identity", side_effect=_spy_identity),
            mock.patch.object(engine_module, "ensure_git_ready", side_effect=_spy_ready),
        ):
            run_id = engine.create_run(self.rfc_path, plan_path=self.plan_path)
            status = await engine.execute_run(run_id)

            self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
            self.assertEqual(call_order, ["ensure_commit_identity", "ensure_git_ready"])
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            events = self._identity_events(store, run_id)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["actor"], "engine")
            self.assertEqual(events[0]["message"], _DEFAULT_IDENTITY_EVENT_MSG)
            self.assertEqual(
                json.loads(events[0]["payload_json"]),
                {"name": "VibeBaton", "email": "vibebaton@localhost"},
            )
            self.assertEqual(run_git(repo, "show", f"baton/runs/{run_id}:work.txt").stdout, "done\n")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%an <%ae>", f"baton/runs/{run_id}").stdout.strip(),
                "VibeBaton <vibebaton@localhost>",
            )

    async def test_global_identity_skips_local_write_and_event(self) -> None:
        repo = init_repo_without_identity(self.root / "global-id-repo")
        global_cfg = self.root / "gitconfig"
        global_cfg.write_text("[user]\n\tname = Global User\n\temail = global@example.invalid\n", encoding="utf-8")
        store, engine = self._make_engine(repo)
        _, cli_stub = self._stub_cli()
        self.enterContext(mock.patch("vibebaton.engine.run_provider_cli", side_effect=cli_stub))

        with no_identity_env(extra_env={"GIT_CONFIG_GLOBAL": str(global_cfg)}):
            run_id = engine.create_run(self.rfc_path, plan_path=self.plan_path)
            status = await engine.execute_run(run_id)

            self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
            self.assertIsNone(_local_config(repo, "user.name"))
            self.assertIsNone(_local_config(repo, "user.email"))
            self.assertEqual(self._identity_events(store, run_id), [])
            self.assertEqual(run_git(repo, "show", f"baton/runs/{run_id}:work.txt").stdout, "done\n")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%an <%ae>", f"baton/runs/{run_id}").stdout.strip(),
                "Global User <global@example.invalid>",
            )

    async def test_retry_re_adds_deleted_local_identity_and_logs_event_again(self) -> None:
        repo = init_repo_without_identity(self.root / "retry-id-repo")
        store, engine = self._make_engine(repo)
        cli_state, cli_stub = self._stub_cli(fail=True)
        self.enterContext(mock.patch("vibebaton.engine.run_provider_cli", side_effect=cli_stub))

        with no_identity_env():
            run_id = engine.create_run(self.rfc_path, plan_path=self.plan_path)
            first_status = await engine.execute_run(run_id)

            self.assertEqual(first_status, RunStatus.FAILED)
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            self.assertEqual(len(self._identity_events(store, run_id)), 1)

            run_git(repo, "config", "--local", "--unset", "user.name")
            run_git(repo, "config", "--local", "--unset", "user.email")
            self.assertIsNone(_local_config(repo, "user.name"))
            self.assertIsNone(_local_config(repo, "user.email"))

            store.retry_failed_run(run_id)
            cli_state["fail"] = False
            retry_status = await engine.resume_run(run_id)

            self.assertEqual(retry_status, RunStatus.READY_FOR_FINAL_GATE)
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            events = self._identity_events(store, run_id)
            self.assertEqual(len(events), 2)
            for event in events:
                self.assertEqual(event["actor"], "engine")
                self.assertEqual(event["message"], _DEFAULT_IDENTITY_EVENT_MSG)
                self.assertEqual(
                    json.loads(event["payload_json"]),
                    {"name": "VibeBaton", "email": "vibebaton@localhost"},
                )
            self.assertEqual(run_git(repo, "show", f"baton/runs/{run_id}:work.txt").stdout, "done\n")

    async def test_env_var_identity_logs_event_while_commit_uses_env_author(self) -> None:
        repo = init_repo_without_identity(self.root / "env-id-repo")
        store, engine = self._make_engine(repo)
        _, cli_stub = self._stub_cli()
        self.enterContext(mock.patch("vibebaton.engine.run_provider_cli", side_effect=cli_stub))
        env_identity = {
            "GIT_AUTHOR_NAME": "Env Author",
            "GIT_AUTHOR_EMAIL": "env-author@example.invalid",
            "GIT_COMMITTER_NAME": "Env Committer",
            "GIT_COMMITTER_EMAIL": "env-committer@example.invalid",
        }

        with no_identity_env(extra_env=env_identity):
            run_id = engine.create_run(self.rfc_path, plan_path=self.plan_path)
            status = await engine.execute_run(run_id)

            self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
            self.assertEqual(_local_config(repo, "user.name"), "VibeBaton")
            self.assertEqual(_local_config(repo, "user.email"), "vibebaton@localhost")
            events = self._identity_events(store, run_id)
            self.assertEqual(len(events), 1)
            self.assertEqual(run_git(repo, "show", f"baton/runs/{run_id}:work.txt").stdout, "done\n")
            self.assertEqual(
                run_git(repo, "log", "-1", "--format=%an <%ae> | %cn <%ce>", f"baton/runs/{run_id}").stdout.strip(),
                "Env Author <env-author@example.invalid> | Env Committer <env-committer@example.invalid>",
            )

    async def test_non_git_workspace_does_not_write_git_config_or_log_event(self) -> None:
        non_git = self.root / "plain-dir"
        non_git.mkdir()
        store, engine = self._make_engine(non_git)
        # This non-Git case stubs the entire milestone, including delivery.
        run_id = store.create_run(non_git, self.rfc_path, plan_path=self.plan_path)
        fx.legacy_sample(store, run_id)

        with (
            no_identity_env(),
            mock.patch.object(git_ops, "_run_git", wraps=git_ops._run_git) as run_git_spy,
            mock.patch.object(engine_module, "ensure_git_ready", return_value="main"),
            mock.patch.object(engine_module, "create_backup_tag"),
            mock.patch.object(engine_module, "ensure_branch"),
            mock.patch.object(engine, "_execute_milestone", new=mock.AsyncMock(return_value=True)),
            mock.patch.object(engine_module, "resolve_ref_sha", side_effect=git_ops.GitError("not a git repository")),
            mock.patch.object(
                engine_module, "_run_git", return_value=mock.Mock(returncode=128, stderr="not a git repository")
            ),
        ):
            status = await engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        run_git_spy.assert_not_called()
        self.assertEqual(self._identity_events(store, run_id), [])

    def test_create_run_calls_ensure_runtime_excluded_and_ignores_failures(self) -> None:
        repo = init_repo_without_identity(self.root / "exclude-repo")
        _, engine = self._make_engine(repo)

        with (
            no_identity_env(),
            mock.patch.object(
                engine_module, "ensure_runtime_excluded", wraps=git_ops.ensure_runtime_excluded
            ) as spy,
        ):
            run_id = engine.create_run(self.rfc_path, plan_path=self.plan_path, run_id="run-exclude-ok")
            self.assertEqual(run_id, "run-exclude-ok")
            spy.assert_called_once_with(repo, engine.cfg)

        exclude_file = repo / ".git" / "info" / "exclude"
        self.assertTrue(exclude_file.exists())
        self.assertIn(".baton/runs/", exclude_file.read_text(encoding="utf-8"))

        repo_err = init_repo_without_identity(self.root / "exclude-err-repo")
        _, engine_err = self._make_engine(repo_err)
        with (
            no_identity_env(),
            mock.patch.object(engine_module, "ensure_runtime_excluded", side_effect=OSError("disk full")) as spy_err,
        ):
            run_id_err = engine_err.create_run(self.rfc_path, plan_path=self.plan_path, run_id="run-exclude-err")
            self.assertEqual(run_id_err, "run-exclude-err")
            spy_err.assert_called_once_with(repo_err, engine_err.cfg)


if __name__ == "__main__":
    unittest.main()
