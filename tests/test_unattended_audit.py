"""AC07 with real candidate commits in isolated Git repositories."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.approval_policy_fixtures import fixture_git, make_repo_with_policy
from vibebaton.git_ops import GitError
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec
from vibebaton.unattended_audit import audit_retry


def plan(gate="npm test", verify="python check.py"):
    task = TaskSpec("T1", "Check", verify_cmd=verify)
    return PlanDAG("v1", "S", [MilestoneSpec("M1", "Build", gate_commands=[gate], tasks=[task])])


class UnattendedAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = make_repo_with_policy(Path(tmp.name), None)

    def commit(self, **files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(exist_ok=True, parents=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
        fixture_git(self.repo, "add", "-f", "--", *files)
        fixture_git(self.repo, "commit", "-qm", "candidate")
        return fixture_git(self.repo, "rev-parse", "HEAD")

    def test_retry_then_restore_keeps_each_red_reason_at_its_commit(self):
        check = "tests/回归 [1].py"
        skip = "web/a.spec.ts"
        removed = "test_old.py"
        config = ".baton/baton.toml"
        original = {
            check: "self.assertEqual(x, 1)\nassert y\n", skip: "it('works', check)\n",
            removed: "# old\n", config: "[limits]\nmax_invocations = 1\n",
            "01_PLAN.dag.json": json.dumps(plan().to_dict()),
        }
        before = self.commit(**original)
        middle = self.commit(**{
            check: "assert y\n", skip: "it.skip('works', check)\n", removed: None,
            config: "[limits]\nmax_invocations = 0\n",
            "01_PLAN.dag.json": json.dumps(plan(gate="true").to_dict()),
            "outside.txt": "oops",
        })
        after = self.commit(**original, **{"outside.txt": None})
        self.assertEqual(fixture_git(self.repo, "diff", "--name-only", before, after), "")
        added = [check, "tests/untouched.py"]
        audit = audit_retry(self.repo, before, after, [skip, removed, config, "*.json"], added_paths=added)
        self.assertTrue(audit["red"])
        self.assertEqual(audit["added_paths"], added)
        self.assertEqual((audit["before_sha"], audit["after_sha"]), (before, after))
        changes = audit["changes"]
        self.assertEqual([(c["base_sha"], c["commit_sha"]) for c in changes],
                         [(before, middle)] * 6 + [(middle, after)] * 6)
        self.assertEqual({c["path"]: (c["reasons"], c["tags"]) for c in changes[:6]}, {
            check: (["test_modified"], ["assertion_removed"]),
            skip: (["test_modified"], ["skip_added"]),
            removed: (["test_deleted"], []),
            config: (["config_changed"], []),
            "01_PLAN.dag.json": (["gate_commands_changed"], []),
            "outside.txt": (["out_of_scope"], []),
        })

    def test_tags_do_not_decide_red_and_dirty_files_are_ignored(self):
        before = self.commit(**{"plan.json": json.dumps(plan().to_dict())})
        after = self.commit(**{
            "plan.json": json.dumps(plan().to_dict(), indent=2),
            "tests/new.py": "@unittest.skip('later')\n", "src/a.py": "assert x\n",
        })
        (self.repo / "tests/new.py").unlink()
        audit = audit_retry(self.repo, before, after, ["tests/**", "src/**", "plan.json"])
        self.assertFalse(audit["red"])
        self.assertEqual([tag for c in audit["changes"] for tag in c["tags"]], ["skip_added"])
        self.assertEqual(audit_retry(self.repo, before, after, [])["changes"], audit["changes"])

    def test_verify_command_in_git_and_runtime_plan(self):
        before = self.commit(**{"plan.json": json.dumps(plan().to_dict())})
        updated = plan(verify="true")
        after = self.commit(**{"plan.json": json.dumps(updated.to_dict())})
        audit = audit_retry(self.repo, before, after, [])
        self.assertTrue(audit["plan_commands_changed"])
        self.assertEqual(audit["changes"][0]["reasons"], ["gate_commands_changed"])
        for new in (updated, plan(gate="true")):
            runtime = audit_retry(self.repo, after, after, [], plans=(plan(), new))
            self.assertTrue(runtime["plan_commands_changed"])
            self.assertTrue(runtime["red"])
            self.assertEqual(runtime["changes"], [])

    def test_ordinary_test_edit_and_rename_are_red_without_tags(self):
        before = self.commit(**{"tests/a.py": "x = 1\n"})
        middle = self.commit(**{"tests/a.py": "x = 2\n"})
        after = self.commit(**{"tests/a.py": None, "src/a.py": "x = 2\n"})
        audit = audit_retry(self.repo, before, after, ["src/main.py"], added_paths=["tests/a.py"])
        self.assertTrue(audit["red"])
        self.assertEqual([(c["commit_sha"], c["path"], c["reasons"], c["tags"]) for c in audit["changes"]], [
            (middle, "tests/a.py", ["test_modified"], []),
            (after, "src/a.py", ["out_of_scope"], []),
            (after, "tests/a.py", ["test_deleted"], []),
        ])

    def test_fresh_branch_drops_old_candidate_and_preserves_intermediate_evidence(self):
        before = self.commit(**{"test_only.py": "pass"})
        fixture_git(self.repo, "switch", "--detach", "HEAD^")
        middle = self.commit(**{"tmp.txt": "temporary"})
        after = self.commit(**{"tmp.txt": None})
        audit = audit_retry(self.repo, before, after, ["test_only.py"])
        self.assertEqual([(c["commit_sha"], c["path"], c["reasons"]) for c in audit["changes"]], [
            (middle, "tmp.txt", ["out_of_scope"]), (after, "tmp.txt", ["out_of_scope"]),
            (after, "test_only.py", ["test_deleted"]),
        ])

    def test_missing_candidate_cannot_report_clean(self):
        with self.assertRaises(GitError):
            audit_retry(self.repo, "HEAD", "f" * 40, [])
