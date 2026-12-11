"""Sign-off diff of one run (Phase 24 M1): parsing, ranking and size limits of ``signoff_diff``.

The HTTP route over this module is covered by ``tests/test_signoff_diff_api.py``.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.lineage_fixtures import LineageFixture
from vibebaton import signoff_diff
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec, TaskStatus, TaskTier


def numbered(count: int, label: str = "line") -> bytes:
    return "".join(f"{label} {index}\n" for index in range(1, count + 1)).encode("utf-8")


def commit(fixture: LineageFixture, message: str, files: dict[str, bytes | None]) -> str:
    """Write (or delete, for ``None``) files, commit everything and return the SHA."""
    for name, data in files.items():
        path = fixture.repo / name
        if data is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    fixture.git("add", "-A")
    fixture.git("commit", "-q", "--allow-empty", "-m", message)
    return fixture.git("rev-parse", "HEAD")


class ParseTests(unittest.TestCase):
    def test_numstat_and_name_status_split_on_nul_only(self) -> None:
        self.assertEqual(
            signoff_diff.parse_numstat("3\t1\tsrc/a b.py\x00-\t-\tlogo.png\x000\t0\ttab\there.sh\x00"),
            {"src/a b.py": (3, 1), "logo.png": None, "tab\there.sh": (0, 0)},
        )
        self.assertEqual(
            signoff_diff.parse_name_status("A\x00new.py\x00D\x00gone.py\x00M\x00x.py\x00T\x00link\x00"),
            {"new.py": "added", "gone.py": "deleted", "x.py": "modified", "link": "modified"},
        )
        self.assertEqual((signoff_diff.parse_numstat(""), signoff_diff.parse_name_status("")), ({}, {}))

    def test_patch_lines_carry_old_and_new_numbers(self) -> None:
        text = (
            "diff --git a/f.py b/f.py\nindex 1111111..2222222 100644\n--- a/f.py\n+++ b/f.py\n"
            "@@ -1 +1 @@\n-old\r\n+new\r\n\\ No newline at end of file\n"
            "@@ -10,2 +10,3 @@ def f():\n ctx\x0cfeed\n+add\u2028sep\n ctx2\n"
        )
        hunks, truncated = signoff_diff.parse_patch(text, "f.py")
        self.assertFalse(truncated)
        self.assertEqual(hunks, [
            {"old_start": 1, "old_lines": 1, "new_start": 1, "new_lines": 1, "header": "@@ -1 +1 @@", "lines": [
                {"type": "del", "old": 1, "new": None, "text": "old"},
                {"type": "add", "old": None, "new": 1, "text": "new"},
            ]},
            {"old_start": 10, "old_lines": 2, "new_start": 10, "new_lines": 3, "header": "@@ -10,2 +10,3 @@ def f():",
             "lines": [
                 {"type": "context", "old": 10, "new": 10, "text": "ctx\x0cfeed"},
                 {"type": "add", "old": None, "new": 11, "text": "add\u2028sep"},
                 {"type": "context", "old": 11, "new": 12, "text": "ctx2"},
             ]},
        ])

    def test_a_change_without_hunks_has_an_empty_list(self) -> None:
        text = "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"
        self.assertEqual(signoff_diff.parse_patch(text, "run.sh"), ([], False))

    def test_long_lines_are_clipped_and_many_lines_truncated(self) -> None:
        long = "x" * (signoff_diff.MAX_LINE_CHARS + 500)
        text = f"@@ -0,0 +1,4 @@\n+{long}\n+b\n+c\n+d\n"
        hunks, truncated = signoff_diff.parse_patch(text, "f.txt", limit=3)
        self.assertTrue(truncated)
        lines = hunks[0]["lines"]
        self.assertEqual(len(lines), 3)
        self.assertEqual((len(lines[0]["text"]), lines[0]["clipped"]), (signoff_diff.MAX_LINE_CHARS, True))
        self.assertNotIn("clipped", lines[1])
        # A cut that falls on a hunk boundary still reports the lines it dropped.
        text = "@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n-c\n+d\n"
        hunks, truncated = signoff_diff.parse_patch(text, "f.txt", limit=2)
        self.assertEqual((len(hunks), truncated), (1, True))
        self.assertEqual(signoff_diff.parse_patch(text, "f.txt", limit=4)[1], False)

    def test_only_the_section_of_the_requested_path_is_read(self) -> None:
        # A path with glob characters is also a pathspec that matches other files.
        text = (
            "diff --git a/[ab].txt b/[ab].txt\n--- a/[ab].txt\n+++ b/[ab].txt\n@@ -1 +1 @@\n-x\n+y\n"
            "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-p\n+q\n"
        )
        self.assertEqual([line["text"] for line in signoff_diff.parse_patch(text, "a.txt")[0][0]["lines"]], ["p", "q"])
        self.assertEqual([line["text"] for line in signoff_diff.parse_patch(text, "[ab].txt")[0][0]["lines"]], ["x", "y"])

    def test_log_records_split_into_subject_and_paths(self) -> None:
        sha = ["a" * 40, "b" * 40, "c" * 40]
        text = (
            f"{sha[0]}\x00fix(M1): remediation (round 2)\x00\nsrc/a.py\x00{sha[1]}\x00empty\x00"
            f"{sha[2]}\x00other\x00\nb c.py\x00中文.py\x00"
        )
        self.assertEqual(signoff_diff.parse_log(text), [
            ("fix(M1): remediation (round 2)", ["src/a.py"]), ("empty", []), ("other", ["b c.py", "中文.py"]),
        ])
        self.assertEqual(signoff_diff.parse_log(""), [])


class CategoryAndPathTests(unittest.TestCase):
    def test_categories(self) -> None:
        cases = {
            "docs/guide.txt": "docs", "README.md": "docs", "web/package-lock.json": "docs", "poetry.lock": "docs",
            "web/src/api.gen.ts": "docs", "web/public/logo.svg": "docs", "a.png": "docs", "b.ico": "docs",
            "tests/helpers.py": "test", "src/test_x.py": "test", "web/src/a.test.ts": "test",
            "web/src/b.test.tsx": "test", "docs/test_x.py": "docs",
            "src/vibebaton/x.py": "production", "web/src/a.ts": "production", "src/testing.py": "production",
        }
        self.assertEqual({path: signoff_diff.file_category(path) for path in cases}, cases)

    def test_review_paths_are_normalized_before_matching(self) -> None:
        repo = Path("C:/work/repo") if sys.platform == "win32" else Path("/work/repo")
        root = str(repo)
        for value in ("./src/x.py", "src\\x.py", "src/x.py:12", f"{root}/src/x.py", f"{root}\\src\\x.py:7", "src/x.py"):
            self.assertEqual(signoff_diff.normalize_review_path(value, repo), "src/x.py", value)
        self.assertEqual(signoff_diff.normalize_review_path("src/x.py:12:3", repo), "src/x.py:12")


class RunDiffTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = self.enterContext(LineageFixture())
        self.start = commit(self.fx, "Ignore Baton state", {".gitignore": b".baton/\n"})
        self.store = self.fx.open_db()
        self.run_id = self.store.create_run(self.fx.repo, self.fx.repo / "RFC.md")
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=self.start)

    def plan(self, **milestones: list[TaskSpec]) -> None:
        self.store.register_plan(self.run_id, PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id=milestone_id, title=milestone_id, tasks=tasks) for milestone_id, tasks in milestones.items()
        ]))

    def changes(self, task_id: str, *paths: str) -> None:
        self.store.log_event(self.run_id, "task_changes", task_id=task_id, milestone_id=task_id.split("-")[0],
                             payload={"changed_files": list(paths)})

    def finish(self, files: dict[str, bytes | None]) -> str:
        head = commit(self.fx, "Run result", files)
        self.store.set_run_result_sha(self.run_id, head)
        return head

    def diff(self, file: str | None = None) -> dict:
        return signoff_diff.run_diff(self.store, self.store.get_run(self.run_id), file=file)

    def by_path(self, body: dict) -> dict[str, dict]:
        return {entry["path"]: entry for entry in body["files"]}

    def out_dir(self) -> Path:
        path = self.fx.repo / ".baton" / "runs" / self.run_id / "out"
        path.mkdir(parents=True, exist_ok=True)
        return path


class RankingTests(RunDiffTestCase):
    def test_five_priority_levels_come_in_order_with_their_reasons(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="Core", tier=TaskTier.CRITICAL), TaskSpec(id="M1-T2", title="Fix")])
        self.changes("M1-T1", "src/core.py", "tests/test_core.py", "docs/guide.md", "docs/notes.md")
        self.changes("M1-T2", "src/rework.py")
        self.store.log_event(self.run_id, "task_review_rejected", task_id="M1-T2", milestone_id="M1")
        self.store.update_milestone(self.run_id, "M1", TaskStatus.PASSED, review_json={
            "verdict": "APPROVE", "blocking_issues": [{"file": "docs/guide.md", "message": "Stale"}],
        })
        # Line counts run against the priority order, so only the priority can explain it.
        self.finish({"docs/guide.md": numbered(10), "src/rework.py": numbered(20), "src/core.py": numbered(30),
                     "tests/test_core.py": numbered(40), "docs/notes.md": numbered(50)})
        body = self.diff()
        self.assertEqual([(entry["path"], entry["priority"], entry["reasons"]) for entry in body["files"]], [
            ("docs/guide.md", 1, [{"kind": "review_flagged", "source": "milestone", "id": "M1"}, {"kind": "docs"}]),
            ("src/rework.py", 2, [{"kind": "reworked", "task_id": "M1-T2"}]),
            ("src/core.py", 3, [{"kind": "core_task", "task_id": "M1-T1"}]),
            ("tests/test_core.py", 4, [{"kind": "test"}]),
            ("docs/notes.md", 5, [{"kind": "docs"}]),
        ])
        self.assertEqual(body["totals"], {"files": 5, "additions": 150, "deletions": 0})

    def test_same_priority_sorts_by_changed_lines_then_path(self) -> None:
        self.finish({"src/b.py": numbered(10), "src/a.py": numbered(10), "src/c.py": numbered(30)})
        body = self.diff()
        self.assertEqual([entry["path"] for entry in body["files"]], ["src/c.py", "src/a.py", "src/b.py"])
        self.assertEqual({entry["priority"] for entry in body["files"]}, {4})
        self.assertTrue(all(entry["reasons"] == [{"kind": "routine"}] for entry in body["files"]))
        self.assertTrue(all((entry["task_ids"], entry["milestone_ids"]) == ([], []) for entry in body["files"]))

    def test_tasks_in_first_seen_order_and_milestones_in_plan_order(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")], M2=[TaskSpec(id="M2-T1", title="Two")])
        self.changes("M2-T1", "src/shared.py")
        self.changes("M1-T1", "src/shared.py", "src/own.py")
        self.finish({"src/shared.py": numbered(3), "src/own.py": numbered(2), "src/loose.py": numbered(1)})
        files = self.by_path(self.diff())
        self.assertEqual((files["src/shared.py"]["task_ids"], files["src/shared.py"]["milestone_ids"]),
                         (["M2-T1", "M1-T1"], ["M1", "M2"]))
        self.assertEqual((files["src/own.py"]["task_ids"], files["src/own.py"]["milestone_ids"]), (["M1-T1"], ["M1"]))
        self.assertEqual((files["src/loose.py"]["task_ids"], files["src/loose.py"]["milestone_ids"]), ([], []))


class ReviewFlagTests(RunDiffTestCase):
    def test_review_records_and_raw_review_artifacts_flag_changed_files(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One"), TaskSpec(id="M1-T2", title="Two")])
        files = {f"src/{name}.py": numbered(1) for name in ("v", "w", "x", "y", "z")}
        self.finish(files)
        self.store.update_task(self.run_id, "M1-T2", last_review_json={
            "blocking_issues": [{"file": "src/v.py", "message": "From the stored task review"}],
            "nitpicks": ["src/w.py"],
        })
        out = self.out_dir()
        root = str(self.fx.repo.resolve())
        (out / "M1-T1_review_1.json").write_text(json.dumps({"blocking_issues": [
            {"file": "./src/x.py", "message": "a"}, {"file": "src/missing.py", "message": "not changed"},
            {"file": 7}, "not an object",
        ]}), encoding="utf-8")
        # A retried call keeps its suffix; a strict verdict parser would drop this item for its line.
        (out / "M1-T1_review_1_call_2.json").write_text(
            "Here is my verdict:\n```json\n" + json.dumps({"verdict": "BOGUS", "blocking_issues": [
                {"file": "src\\y.py", "line": "not a number", "message": "b"}]}) + "\n```\n", encoding="utf-8")
        (out / "M1-T2_scope_review_1.json").write_text(
            json.dumps({"blocking_issues": [{"file": "src/z.py:12", "message": "c"}]}), encoding="utf-8")
        (out / "milestone_M1_review_r1.json").write_text("{ not json at all", encoding="utf-8")
        (out / "milestone_M1_review_r2_call_3.json").write_text(
            json.dumps({"blocking_issues": [{"file": f"{root}/src/x.py", "message": "d"}]}), encoding="utf-8")
        (out / "milestone_M1_review_r3.json").write_bytes(b"\xff\xfe broken bytes")
        # Not review artifacts of this run's tasks or milestones.
        for name in ("M1-T1_exec_1.json", "M9-T1_review_1.json", "M1-T1_review_1.json.bak", "milestone_M1_fix_r1.json"):
            (out / name).write_text(json.dumps({"blocking_issues": [{"file": "src/w.py", "message": "no"}]}),
                                    encoding="utf-8")

        files = self.by_path(self.diff())
        flagged = {path: [reason for reason in entry["reasons"] if reason["kind"] == "review_flagged"]
                   for path, entry in files.items()}
        self.assertEqual(flagged, {
            "src/v.py": [{"kind": "review_flagged", "source": "task", "id": "M1-T2"}],
            "src/w.py": [],
            "src/x.py": [{"kind": "review_flagged", "source": "task", "id": "M1-T1"},
                         {"kind": "review_flagged", "source": "milestone", "id": "M1"}],
            "src/y.py": [{"kind": "review_flagged", "source": "task", "id": "M1-T1"}],
            "src/z.py": [{"kind": "review_flagged", "source": "task", "id": "M1-T2"}],
        })
        self.assertEqual([files[path]["priority"] for path in sorted(files)], [1, 4, 1, 1, 1])

    def test_the_same_reviewer_naming_a_file_twice_counts_once(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        self.finish({"src/x.py": numbered(1)})
        out = self.out_dir()
        for name in ("M1-T1_review_1.json", "M1-T1_review_2.json", "M1-T1_scene_review_1.json"):
            (out / name).write_text(json.dumps({"blocking_issues": [{"file": "src/x.py"}, {"file": "src/x.py:3"}]}),
                                    encoding="utf-8")
        self.assertEqual(self.diff()["files"][0]["reasons"],
                         [{"kind": "review_flagged", "source": "task", "id": "M1-T1"}])


class ReworkTests(RunDiffTestCase):
    def test_task_rework_comes_from_events_not_counters(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="Twice"), TaskSpec(id="M1-T2", title="Rejected"),
                      TaskSpec(id="M1-T3", title="Counted")])
        self.changes("M1-T1", "src/a.py")
        self.changes("M1-T1", "src/a.py")
        self.changes("M1-T2", "src/b.py")
        self.store.log_event(self.run_id, "task_review_rejected", task_id="M1-T2", milestone_id="M1")
        self.changes("M1-T3", "src/c.py")
        self.store.update_task(self.run_id, "M1-T3", review_reject_count=3, attempts=4, self_heal_count=2)
        self.finish({"src/a.py": numbered(1), "src/b.py": numbered(1), "src/c.py": numbered(1)})
        files = self.by_path(self.diff())
        self.assertEqual(files["src/a.py"]["reasons"], [{"kind": "reworked", "task_id": "M1-T1"}])
        self.assertEqual(files["src/b.py"]["reasons"], [{"kind": "reworked", "task_id": "M1-T2"}])
        self.assertEqual((files["src/c.py"]["priority"], files["src/c.py"]["reasons"]), (4, [{"kind": "routine"}]))

    def test_milestone_rework_comes_from_remediation_commits_on_its_branch(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")], M2=[TaskSpec(id="M2-T1", title="Two")])
        branch = {row["id"]: row["branch_name"] for row in self.store.get_milestones(self.run_id)}
        self.fx.git("checkout", "-q", "-b", branch["M1"], self.start)
        commit(self.fx, "fix(M1): scope deferral integration (round 0)", {"src/deferred.py": b"0\n"})
        commit(self.fx, "fix(M1): remediation (round 1)", {"src/a.py": b"1\n", "docs/a.md": b"1\n"})
        commit(self.fx, "fix(M1): remediation (round 2)", {"src/a.py": b"2\n", "src/b.py": b"2\n"})
        commit(self.fx, "Manual fix after takeover", {"src/manual.py": b"m\n"})
        commit(self.fx, "fix(M2): remediation (round 1)", {"src/other.py": b"x\n"})
        self.fx.git("checkout", "-q", "main")
        self.finish({name: b"final\n" for name in (
            "src/a.py", "src/b.py", "docs/a.md", "src/deferred.py", "src/manual.py", "src/other.py")})

        files = self.by_path(self.diff())
        self.assertEqual(files["src/a.py"]["reasons"], [
            {"kind": "reworked", "milestone_id": "M1", "round": 1}, {"kind": "reworked", "milestone_id": "M1", "round": 2},
        ])
        self.assertEqual((files["src/a.py"]["task_ids"], files["src/a.py"]["milestone_ids"]), ([], ["M1"]))
        self.assertEqual(files["src/b.py"]["reasons"], [{"kind": "reworked", "milestone_id": "M1", "round": 2}])
        self.assertEqual((files["docs/a.md"]["priority"], files["docs/a.md"]["reasons"]),
                         (2, [{"kind": "reworked", "milestone_id": "M1", "round": 1}, {"kind": "docs"}]))
        # Integration, manual and other milestones' commits are not this milestone's rework.
        for path in ("src/deferred.py", "src/manual.py", "src/other.py"):
            self.assertEqual((files[path]["reasons"], files[path]["milestone_ids"]), ([{"kind": "routine"}], []), path)

        self.fx.git("branch", "-D", branch["M1"])
        files = self.by_path(self.diff())
        self.assertEqual((files["src/a.py"]["reasons"], files["src/a.py"]["milestone_ids"]), ([{"kind": "routine"}], []))


class SizeLimitTests(RunDiffTestCase):
    def test_a_large_file_is_deferred_and_loads_on_its_own(self) -> None:
        self.finish({"src/big.py": numbered(900), "src/small.py": numbered(2)})
        files = self.by_path(self.diff())
        big = files["src/big.py"]
        self.assertEqual((big["deferred"], big["hunks"], big["additions"]), (True, None, 900))
        self.assertEqual((files["src/small.py"]["deferred"], len(files["src/small.py"]["hunks"])), (False, 1))

        body = self.diff("src/big.py")
        self.assertEqual(body["totals"], {"files": 2, "additions": 902, "deletions": 0})
        [entry] = body["files"]
        self.assertEqual((entry["path"], entry["deferred"], entry["truncated"]), ("src/big.py", False, False))
        lines = [line for hunk in entry["hunks"] for line in hunk["lines"]]
        self.assertEqual([line["new"] for line in lines], list(range(1, 901)))

    def test_files_from_the_one_that_would_pass_the_total_on_are_deferred(self) -> None:
        files = {f"src/f{index}.py": numbered(790) for index in range(1, 9)}
        self.finish({**files, "src/big.py": numbered(900), "src/small.py": numbered(5), "logo.png": b"\x00\x01binary"})
        body = self.diff()
        order = [entry["path"] for entry in body["files"]]
        self.assertEqual(order, ["src/big.py", *(f"src/f{index}.py" for index in range(1, 9)), "src/small.py",
                                 "logo.png"])
        deferred = [entry["path"] for entry in body["files"] if entry["deferred"]]
        self.assertEqual(deferred, ["src/big.py", "src/f8.py", "src/small.py", "logo.png"])
        inline = [entry for entry in body["files"] if entry["hunks"]]
        self.assertEqual(len(inline), 7)
        self.assertLessEqual(sum(entry["additions"] + entry["deletions"] for entry in inline),
                             signoff_diff.MAX_INLINE_LINES)

    def test_long_lines_are_clipped_and_a_huge_file_is_truncated_when_loaded(self) -> None:
        self.finish({"src/wide.py": b"short\n" + b"y" * 2500 + b"\n", "src/huge.txt": numbered(20_100)})
        wide = self.by_path(self.diff())["src/wide.py"]
        short, long = wide["hunks"][0]["lines"]
        self.assertNotIn("clipped", short)
        self.assertEqual((len(long["text"]), long["clipped"]), (2000, True))

        [huge] = self.diff("src/huge.txt")["files"]
        self.assertTrue(huge["truncated"])
        self.assertEqual(sum(len(hunk["lines"]) for hunk in huge["hunks"]), 20_000)
        self.assertEqual(huge["hunks"][0]["header"], "@@ -0,0 +1,20100 @@")

    def test_binary_files_have_no_hunks_or_counts(self) -> None:
        self.finish({"assets/logo.png": b"\x89PNG\r\n\x1a\n\x00\x00binary"})
        for body in (self.diff(), self.diff("assets/logo.png")):
            [entry] = body["files"]
            self.assertEqual((entry["binary"], entry["hunks"], entry["additions"], entry["deletions"], entry["deferred"]),
                             (True, None, 0, 0, False))

    def test_a_requested_file_must_be_a_changed_path(self) -> None:
        self.finish({"src/a.py": numbered(1)})
        for file in ("README.md", "../README.md", str(self.fx.repo / "src" / "a.py"), "src/a.py ", ""):
            with self.assertRaises(signoff_diff.UnknownDiffFile, msg=file):
                self.diff(file)


class AvailabilityTests(RunDiffTestCase):
    def test_reasons_in_order(self) -> None:
        run = dict(self.store.get_run(self.run_id))
        for start, result, reason in (
            (None, None, "legacy_run"), (None, self.start, "legacy_run"), (self.start, None, "no_result"),
            (self.start, "f" * 40, "commits_missing"), ("e" * 40, self.start, "commits_missing"),
        ):
            with self.assertRaises(signoff_diff.DiffUnavailable, msg=reason) as caught:
                signoff_diff.run_diff(self.store, {**run, "start_sha": start, "result_sha": result})
            self.assertEqual(caught.exception.reason, reason)

    def test_the_same_tree_is_an_empty_diff(self) -> None:
        self.finish({})
        self.assertEqual(self.diff(), {
            "run_id": self.run_id, "base_sha": self.start, "head_sha": self.store.get_run(self.run_id)["result_sha"],
            "totals": {"files": 0, "additions": 0, "deletions": 0}, "files": [],
        })


class ModuleBoundaryTests(unittest.TestCase):
    def test_no_subprocess_and_no_web_server_import(self) -> None:
        source = Path(signoff_diff.__file__).read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("web_server", source)


if __name__ == "__main__":
    unittest.main()
