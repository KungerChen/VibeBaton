"""Sign-off diff of one run (Phase 24 M1): parsing, ranking and size limits of ``signoff_diff``.

The HTTP route over this module is covered by ``tests/test_signoff_diff_api.py``.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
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


def plumb(fixture: LineageFixture, parent: str, files: dict[str, tuple[str, bytes]]) -> str:
    """Commit ``files`` (mode and content per path) over ``parent`` with Git plumbing and return the SHA.

    Windows cannot check out a symbolic link without extra rights, so this never touches the worktree.
    """
    fixture.git("read-tree", parent)
    blob_file = fixture.root / "blob"
    for path, (mode, data) in files.items():
        blob_file.write_bytes(data)
        blob = fixture.git("hash-object", "-w", "--no-filters", str(blob_file))
        fixture.git("update-index", "--add", "--cacheinfo", mode, blob, path)
    return fixture.git("commit-tree", fixture.git("write-tree"), "-p", parent, "-m", "Plumbing commit")


def rows(lines: list[dict]) -> list[tuple]:
    return [(line["type"], line["old"], line["new"], line["text"]) for line in lines]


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
        hunks, truncated = signoff_diff.parse_patch(text)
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
        self.assertEqual(signoff_diff.parse_patch(text), ([], False))

    def test_long_lines_are_clipped_and_many_lines_truncated(self) -> None:
        long = "x" * (signoff_diff.MAX_LINE_CHARS + 500)
        text = f"@@ -0,0 +1,4 @@\n+{long}\n+b\n+c\n+d\n"
        hunks, truncated = signoff_diff.parse_patch(text, limit=3)
        self.assertTrue(truncated)
        lines = hunks[0]["lines"]
        self.assertEqual(len(lines), 3)
        self.assertEqual((len(lines[0]["text"]), lines[0]["clipped"]), (signoff_diff.MAX_LINE_CHARS, True))
        self.assertNotIn("clipped", lines[1])
        # A cut that falls on a hunk boundary still reports the lines it dropped.
        text = "@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n-c\n+d\n"
        hunks, truncated = signoff_diff.parse_patch(text, limit=2)
        self.assertEqual((len(hunks), truncated), (1, True))
        self.assertEqual(signoff_diff.parse_patch(text, limit=4)[1], False)

    def test_every_section_is_read_and_its_headers_stay_out_of_hunks(self) -> None:
        # A type change prints a deletion and an addition of the same path.
        text = (
            "diff --git a/x b/x\ndeleted file mode 100644\nindex 1111111..0000000\n--- a/x\n+++ /dev/null\n"
            "@@ -1 +0,0 @@\n-old\n"
            "diff --git a/x b/x\nnew file mode 120000\nindex 0000000..2222222\n--- /dev/null\n+++ b/x\n"
            "@@ -0,0 +1 @@\n+target\n\\ No newline at end of file\n"
        )
        hunks, truncated = signoff_diff.parse_patch(text)
        self.assertFalse(truncated)
        self.assertEqual([rows(hunk["lines"]) for hunk in hunks],
                         [[("del", 1, None, "old")], [("add", None, 1, "target")]])

    def test_log_records_split_into_subject_and_paths(self) -> None:
        sha = ["a" * 40, "b" * 40, "c" * 40, "d" * 40]
        # Each commit starts with an empty record; a path can look like a commit ID or start with a newline.
        text = (
            f"\x00{sha[0]}\x00fix(M1): remediation (round 2)\x00\nsrc/a.py\x00{sha[1]}\x00"
            f"\x00{sha[1]}\x00empty\x00"
            f"\x00{sha[2]}\x00\x00\n\nnewline.py\x00"
            f"\x00{sha[3]}\x00other\x00\nb c.py\x00中文.py\x00"
        )
        self.assertEqual(signoff_diff.parse_log(text), [
            ("fix(M1): remediation (round 2)", ["src/a.py", sha[1]]), ("empty", []), ("", ["\nnewline.py"]),
            ("other", ["b c.py", "中文.py"]),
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
        root = str(Path("C:/work/repo") if sys.platform == "win32" else Path("/work/repo"))
        worktree = str(Path("C:/wt/abc123/m1-t1") if sys.platform == "win32" else Path("/wt/abc123/m1-t1"))
        roots = [worktree, root]
        for value in ("./src/x.py", "src\\x.py", "src/x.py:12", f"{root}/src/x.py", f"{root}\\src\\x.py:7", "src/x.py",
                      f"{worktree}/src/x.py", f"{worktree}\\src\\x.py:3"):
            self.assertEqual(signoff_diff.normalize_review_path(value, roots), "src/x.py", value)
        self.assertEqual(signoff_diff.normalize_review_path("src/x.py:12:3", roots), "src/x.py:12")
        # An absolute path under none of the roots is ignored, however it ends.
        for value in ("/elsewhere/src/x.py", "D:/elsewhere/src/x.py", f"{root}-old/src/x.py"):
            self.assertIsNone(signoff_diff.normalize_review_path(value, roots), value)
        self.assertIsNone(signoff_diff.normalize_review_path(f"{root}/src/x.py", [worktree]))
        if sys.platform == "win32":
            self.assertEqual(signoff_diff.normalize_review_path("c:/WORK/repo/src/x.py", roots), "src/x.py")


class RunDiffTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = self.enterContext(LineageFixture())
        self.start = commit(self.fx, "Ignore Baton state", {".gitignore": b".baton/\n"})
        self.store = self.fx.open_db()
        # These ranking inputs are historical review logs without binding to calls or sealed candidates.
        self.run_id = self.store.create_run(self.fx.repo, self.fx.repo / "RFC.md")
        fx.legacy_sample(self.store, self.run_id)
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

    def test_both_responses_list_milestones_with_their_tasks(self) -> None:
        self.store.register_plan(self.run_id, PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id="M1", title="后端差异模块", tasks=[
                TaskSpec(id="M1-T2", title="Rank"), TaskSpec(id="M1-T1", title="解析补丁"),
            ]),
            MilestoneSpec(id="M2", title="Viewer", tasks=[]),
            MilestoneSpec(id="M3", title="Wiring", tasks=[TaskSpec(id="M3-T1", title="Panel")]),
        ]))
        self.finish({"src/a.py": numbered(1)})
        expected = [
            {"id": "M1", "title": "后端差异模块", "tasks": [
                {"id": "M1-T1", "title": "解析补丁"}, {"id": "M1-T2", "title": "Rank"},
            ]},
            {"id": "M2", "title": "Viewer", "tasks": []},
            {"id": "M3", "title": "Wiring", "tasks": [{"id": "M3-T1", "title": "Panel"}]},
        ]
        self.assertEqual(self.diff()["milestones"], expected)
        self.assertEqual(self.diff("src/a.py")["milestones"], expected)


class GitOutputTests(RunDiffTestCase):
    def test_a_path_with_glob_characters_reads_only_its_own_patch(self) -> None:
        self.finish({"src/[id].tsx": b"bracket\n", "src/i.tsx": b"i\n", "src/d.tsx": b"d\n",
                     "notes/空 格 [1].txt": "中文\n".encode("utf-8")})
        expected = {"src/[id].tsx": "bracket", "src/i.tsx": "i", "src/d.tsx": "d", "notes/空 格 [1].txt": "中文"}
        for body in (self.diff(), *(self.diff(path) for path in expected)):
            for entry in body["files"]:
                self.assertEqual([rows(hunk["lines"]) for hunk in entry["hunks"]],
                                 [[("add", None, 1, expected[entry["path"]])]], entry["path"])

    def test_a_type_change_keeps_the_deleted_and_the_added_lines(self) -> None:
        base = commit(self.fx, "Base", {"src/link.py": b"one\ntwo\n"})
        link = plumb(self.fx, base, {"src/link.py": ("120000", b"target.py")})
        back = plumb(self.fx, link, {"src/link.py": ("100644", "三\n".encode("utf-8"))})
        for start, head, expected in (
            (base, link, [("del", 1, None, "one"), ("del", 2, None, "two"), ("add", None, 1, "target.py")]),
            (link, back, [("del", 1, None, "target.py"), ("add", None, 1, "三")]),
        ):
            self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=start)
            self.store.set_run_result_sha(self.run_id, head)
            for body in (self.diff(), self.diff("src/link.py")):
                [entry] = body["files"]
                lines = [line for hunk in entry["hunks"] for line in hunk["lines"]]
                self.assertEqual(rows(lines), expected)
                self.assertEqual((entry["status"], entry["additions"], entry["deletions"]),
                                 ("modified", sum(row[0] == "add" for row in expected),
                                  sum(row[0] == "del" for row in expected)))

    def test_batched_hunks_match_single_files_including_type_changes_and_multiple_sections(self) -> None:
        original = numbered(24)
        base = commit(self.fx, "Base", {"a.py": original, "link": b"old\n", "z.md": b"previous\n"})
        head = plumb(self.fx, base, {
            "a.py": ("100644", original.replace(b"line 1\n", b"first\n").replace(b"line 24\n", b"last\n")),
            "link": ("120000", b"a.py"),
            "z.md": ("100644", b"diff --git a/foo b/foo\n"),
            "--[1] b/name.txt": ("100644", b"x" * 3000),
        })
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=base)
        self.store.set_run_result_sha(self.run_id, head)
        with patch.object(signoff_diff, "_patch", wraps=signoff_diff._patch) as individual:
            entries = self.by_path(self.diff())
        individual.assert_not_called()
        self.assertEqual(len(entries["a.py"]["hunks"]), 2)
        self.assertEqual(len(entries["link"]["hunks"]), 2)
        self.assertTrue(entries["--[1] b/name.txt"]["hunks"][0]["lines"][0]["clipped"])
        for path, entry in entries.items():
            self.assertEqual(entry, self.diff(path)["files"][0], path)

    def test_blank_context_lines_keep_their_numbers_when_git_suppresses_them(self) -> None:
        self.fx.git("config", "--local", "diff.suppressBlankEmpty", "true")
        base = commit(self.fx, "Base", {"src/gaps.py": b"a\n\nb\n\nc\n"})
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=base)
        self.finish({"src/gaps.py": b"a\n\nB\n\nc\n"})
        expected = [("context", 1, 1, "a"), ("context", 2, 2, ""), ("del", 3, None, "b"), ("add", None, 3, "B"),
                    ("context", 4, 4, ""), ("context", 5, 5, "c")]
        for body in (self.diff(), self.diff("src/gaps.py")):
            self.assertEqual(rows(body["files"][0]["hunks"][0]["lines"]), expected)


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

    def flagged(self) -> dict[str, list[dict]]:
        return {path: [reason for reason in entry["reasons"] if reason["kind"] == "review_flagged"]
                for path, entry in self.by_path(self.diff()).items()}

    def test_only_regular_artifacts_up_to_one_mebibyte_are_read(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        self.finish({"src/a.py": numbered(1), "src/b.py": numbered(1)})
        out = self.out_dir()
        for name, path, size in (("M1-T1_review_1.json", "src/a.py", 1_048_576),
                                 ("M1-T1_review_2.json", "src/b.py", 1_048_577)):
            text = json.dumps({"blocking_issues": [{"file": path}]})
            (out / name).write_text(text + " " * (size - len(text)), encoding="utf-8")
            self.assertEqual((out / name).stat().st_size, size)
        (out / "M1-T1_review_3.json").mkdir()
        self.assertEqual(self.flagged(), {
            "src/a.py": [{"kind": "review_flagged", "source": "task", "id": "M1-T1"}], "src/b.py": [],
        })

    def test_absolute_paths_match_through_the_worktree_the_reviewer_ran_in(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One"), TaskSpec(id="M1-T2", title="Two")])
        # The engine puts task worktrees and the milestone review worktree side by side.
        root = self.fx.root / "worktrees" / self.run_id[-6:]
        task_worktree = str(root / "m1-t1")
        self.store.update_task(self.run_id, "M1-T1", worktree_path=task_worktree)
        self.finish({f"src/{name}.py": numbered(1) for name in "abcd"})
        # On Windows the drive letter changes case; a POSIX path starts with "/" and stays as it is.
        other_drive_case = task_worktree[0].swapcase() + task_worktree[1:]
        elsewhere = str(self.fx.root / "elsewhere" / "src" / "d.py")
        out = self.out_dir()
        (out / "M1-T1_review_1.json").write_text(json.dumps({"blocking_issues": [
            {"file": str(Path(task_worktree) / "src" / "a.py")},
            {"file": other_drive_case.replace("\\", "/") + "/src/b.py:3"},
            {"file": elsewhere},
        ]}), encoding="utf-8")
        (out / "milestone_M1_review_r1.json").write_text(json.dumps({"blocking_issues": [
            {"file": str(root / "_ms_m1" / "src" / "c.py")}, {"file": elsewhere},
        ]}), encoding="utf-8")
        task, milestone = ({"kind": "review_flagged", "source": "task", "id": "M1-T1"},
                           {"kind": "review_flagged", "source": "milestone", "id": "M1"})
        self.assertEqual(self.flagged(), {
            "src/a.py": [task], "src/b.py": [task], "src/c.py": [milestone], "src/d.py": [],
        })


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

    def test_a_path_named_like_a_commit_id_stays_with_its_commit(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        branch = self.store.get_milestones(self.run_id)[0]["branch_name"]
        commit_like = "0123456789abcdef" * 2 + "01234567"
        # Git lists paths in byte order, so the commit-like name is neither the first path nor the last.
        names = ["0000_first.py", commit_like, "src/after.py"]
        self.fx.git("checkout", "-q", "-b", branch, self.start)
        commit(self.fx, "fix(M1): remediation (round 1)", {name: b"1\n" for name in names})
        commit(self.fx, "fix(M1): remediation (round 2)", {"src/later.py": b"2\n"})
        self.fx.git("checkout", "-q", "main")
        self.finish({name: b"final\n" for name in (*names, "src/later.py")})
        files = self.by_path(self.diff())
        for path, number in ((names[0], 1), (names[1], 1), (names[2], 1), ("src/later.py", 2)):
            self.assertEqual(files[path]["reasons"], [{"kind": "reworked", "milestone_id": "M1", "round": number}], path)

    def test_task_rework_comes_before_milestone_rework(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        branch = self.store.get_milestones(self.run_id)[0]["branch_name"]
        self.changes("M1-T1", "src/a.py")
        self.changes("M1-T1", "src/a.py")
        self.fx.git("checkout", "-q", "-b", branch, self.start)
        commit(self.fx, "fix(M1): remediation (round 1)", {"src/a.py": b"1\n"})
        self.fx.git("checkout", "-q", "main")
        self.finish({"src/a.py": b"final\n"})
        self.assertEqual(self.by_path(self.diff())["src/a.py"]["reasons"], [
            {"kind": "reworked", "task_id": "M1-T1"}, {"kind": "reworked", "milestone_id": "M1", "round": 1},
        ])

    def test_task_changes_events_with_an_unreadable_payload_are_skipped(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        with self.store._connect() as conn:
            for payload in ("", "not json", "[]", '"src/a.py"', "null"):
                conn.execute(
                    "INSERT INTO events (run_id, task_id, milestone_id, kind, payload_json, created_at) "
                    "VALUES (?, 'M1-T1', 'M1', 'task_changes', ?, 0)", (self.run_id, payload),
                )
        self.changes("M1-T1", "src/a.py")
        self.finish({"src/a.py": numbered(1)})
        [entry] = self.diff()["files"]
        # Only the readable event counts, so the task changed the file once and was not reworked.
        self.assertEqual((entry["task_ids"], entry["reasons"]), (["M1-T1"], [{"kind": "routine"}]))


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

    def test_line_limits_at_their_boundaries(self) -> None:
        # 801 lines is deferred on its own; 800 lines and a running total of exactly 6,000 are inlined.
        files = {**{f"src/f{index}.py": numbered(800) for index in range(1, 8)}, "src/g.py": numbered(400),
                 "src/over.py": numbered(801)}
        self.finish(files)
        body = self.diff()
        self.assertEqual([(entry["path"], entry["deferred"]) for entry in body["files"]], [
            ("src/over.py", True), *((f"src/f{index}.py", False) for index in range(1, 8)), ("src/g.py", False),
        ])
        inline = [entry for entry in body["files"] if entry["hunks"] is not None]
        self.assertEqual(sum(entry["additions"] for entry in inline), 6000)
        self.assertTrue(all(len(entry["hunks"][0]["lines"]) == entry["additions"] for entry in inline))

        # One more line passes the total: that file and every later one are deferred, even one that would fit.
        self.finish({"src/g.py": numbered(401), "src/z.py": numbered(1)})
        body = self.diff()
        self.assertEqual([entry["path"] for entry in body["files"] if entry["deferred"]],
                         ["src/over.py", "src/g.py", "src/z.py"])
        self.assertEqual(sum(entry["additions"] for entry in body["files"] if entry["hunks"] is not None), 5600)

    def test_a_line_of_exactly_two_thousand_characters_is_kept_whole(self) -> None:
        self.finish({"src/wide.py": ("中" * 2000 + "\n" + "中" * 2001 + "\n").encode("utf-8")})
        for body in (self.diff(), self.diff("src/wide.py")):
            exact, over = body["files"][0]["hunks"][0]["lines"]
            self.assertEqual((exact["text"], "clipped" in exact), ("中" * 2000, False))
            self.assertEqual((over["text"], over["clipped"]), ("中" * 2000, True))

    def test_patches_after_the_two_hundredth_are_deferred_and_empty_changes_start_no_git(self) -> None:
        self.plan(M1=[TaskSpec(id="M1-T1", title="One")])
        # A review flag ranks the empty file first, so it would use up a slot if it counted.
        self.store.update_task(self.run_id, "M1-T1", last_review_json={"blocking_issues": [{"file": "src/empty.py"}]})
        names = [f"src/f{index:03}.py" for index in range(1, 202)]
        self.finish({**{name: b"x\n" for name in names}, "src/empty.py": b""})
        calls: list[list[str]] = []
        run_git_bytes = signoff_diff.git_ops._run_git_bytes

        def spy(repo: Path, args: list[str], check: bool = True, **kwargs: Any) -> Any:
            calls.append(list(args))
            return run_git_bytes(repo, args, check, **kwargs)

        with patch.object(signoff_diff.git_ops, "_run_git_bytes", spy):
            body = self.diff()
            single = self.diff("src/empty.py")
        batches = [args[args.index("--") + 1:] for args in calls if "--" in args]
        self.assertEqual([path for batch in batches for path in batch], names[:200])
        self.assertEqual(len(batches), 1)
        self.assertEqual(body["files"][0]["path"], "src/empty.py")
        for entry in (body["files"][0], single["files"][0]):
            self.assertEqual((entry["additions"], entry["deletions"], entry["hunks"], entry["deferred"]),
                             (0, 0, [], False))
        self.assertEqual([entry["path"] for entry in body["files"] if entry["deferred"]], [names[200]])
        self.assertTrue(all(entry["hunks"] for entry in body["files"][1:201]))

    def test_batch_limits_count_old_and_new_sizes_and_argument_bytes(self) -> None:
        base = commit(self.fx, "Base", {"a": b"old bytes\n"})
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=base)
        head = self.finish({"a": b"A\n", "b": b"B\n", "c": b"C\n", "d": b"D\n"})
        entries = self.diff()["files"]
        with patch.object(signoff_diff, "_MAX_BATCH_BYTES", 12), \
                patch.object(signoff_diff, "_MAX_BATCH_PATH_BYTES", 8):
            batches = list(signoff_diff._patch_batches(self.fx.repo, base, head, entries))
            self.assertEqual([[e["path"] for e in batch] for batch in batches], [["a"], ["b", "c"], ["d"]])
            self.assertEqual(self.diff()["files"], entries)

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

    def test_a_missing_repository_directory_means_commits_missing(self) -> None:
        run = {**self.store.get_run(self.run_id), "result_sha": self.start, "repo_path": str(self.fx.root / "gone")}
        with self.assertRaises(signoff_diff.DiffUnavailable) as caught:
            signoff_diff.run_diff(self.store, run)
        self.assertEqual(caught.exception.reason, "commits_missing")

    def test_the_same_tree_is_an_empty_diff(self) -> None:
        self.finish({})
        self.assertEqual(self.diff(), {
            "run_id": self.run_id, "base_sha": self.start, "head_sha": self.store.get_run(self.run_id)["result_sha"],
            "totals": {"files": 0, "additions": 0, "deletions": 0}, "milestones": [], "files": [],
        })

    def test_combined_diff_and_batch_check_handle_renames_binary_non_ascii_and_invalid_refs(self) -> None:
        base = commit(self.fx, "Base", {
            "src/old_name.py": b"alpha\nbeta\n",
            "docs/中文.txt": "旧内容\n".encode("utf-8"),
        })
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=base)
        head = self.finish({
            "src/old_name.py": None,
            "src/new_name.py": b"alpha\nbeta\n",
            "docs/中文.txt": "新内容\n第二行\n".encode("utf-8"),
            "assets/图标.png": b"\x89PNG\r\n\x1a\n\x00\x00bin",
            "src/colon.py": b"x = 1\n",
        })

        calls: list[list[str]] = []
        orig_run = signoff_diff.git_ops._run_git_bytes

        def spy(repo: Path, args: list[str], check: bool = True, **kwargs: Any) -> Any:
            calls.append(list(args))
            return orig_run(repo, args, check, **kwargs)

        with patch.object(signoff_diff.git_ops, "_run_git_bytes", spy):
            body = self.diff()

        cat_calls = [a for a in calls if "cat-file" in a and "--batch-check=%(objecttype)" in a]
        summary_diff_calls = [a for a in calls if "diff" in a and "--raw" in a and "--numstat" in a]
        self.assertEqual(len(cat_calls), 1)
        self.assertEqual(len(summary_diff_calls), 1)

        by_path = self.by_path(body)
        # With --no-renames, a rename is reported as deleted old path + added new path.
        self.assertEqual(by_path["src/old_name.py"]["status"], "deleted")
        self.assertEqual((by_path["src/old_name.py"]["additions"], by_path["src/old_name.py"]["deletions"]), (0, 2))
        self.assertEqual(by_path["src/new_name.py"]["status"], "added")
        self.assertEqual((by_path["src/new_name.py"]["additions"], by_path["src/new_name.py"]["deletions"]), (2, 0))
        self.assertEqual(by_path["docs/中文.txt"]["status"], "modified")
        self.assertEqual((by_path["docs/中文.txt"]["additions"], by_path["docs/中文.txt"]["deletions"]), (2, 1))
        self.assertEqual(by_path["assets/图标.png"]["status"], "added")
        self.assertTrue(by_path["assets/图标.png"]["binary"])
        self.assertEqual((by_path["assets/图标.png"]["additions"], by_path["assets/图标.png"]["deletions"]), (0, 0))

        # Whitespace or non-commit object SHAs raise commits_missing.
        blob_sha = self.fx.git("rev-parse", f"{head}:src/new_name.py")
        run = dict(self.store.get_run(self.run_id))
        for bad_sha in (f"{base} extra", f"{base}\n{head}", blob_sha):
            with self.assertRaises(signoff_diff.DiffUnavailable) as caught:
                signoff_diff.run_diff(self.store, {**run, "start_sha": bad_sha})
            self.assertEqual(caught.exception.reason, "commits_missing")

        # parse_raw_numstat handles a path starting with ":" cleanly.
        raw_numstat = ":000000 100644 0000000 1111111 A\x00:leading.py\x002\t0\t:leading.py\x00"
        counts, statuses = signoff_diff.parse_raw_numstat(raw_numstat)
        self.assertEqual(counts, {":leading.py": (2, 0)})
        self.assertEqual(statuses, {":leading.py": "added"})


class ModuleBoundaryTests(unittest.TestCase):
    def test_no_subprocess_and_no_web_server_import(self) -> None:
        source = Path(signoff_diff.__file__).read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("web_server", source)


if __name__ == "__main__":
    unittest.main()
