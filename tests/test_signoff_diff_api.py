"""HTTP contract of the sign-off diff (Phase 24 M1).

    GET /api/runs/<id>/diff[?file=<path>]  -> 200 {run_id, base_sha, head_sha, totals, milestones, files};
                                              404 unknown run; 400 a file that is not a changed path;
                                              409 {code: "DIFF_UNAVAILABLE", reason: legacy_run | no_result |
                                                   commits_missing}

The route only reads: Git objects between the run's start and result commits, the state store and
the run's review artifacts. Ranking and size limits are covered by ``tests/test_signoff_diff.py``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import db
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec


def numbered(count: int) -> bytes:
    return "".join(f"line {index}\n" for index in range(1, count + 1)).encode("utf-8")


class SignoffDiffApiTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.start = _git(self.repo, "rev-parse", "HEAD")

    def git_bytes(self, *args: str) -> bytes:
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, check=True).stdout

    def commit(self, message: str, files: dict[str, bytes | None]) -> str:
        for name, data in files.items():
            path = self.repo / name
            if data is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", message)
        return _git(self.repo, "rev-parse", "HEAD")

    def new_run(self) -> str:
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# RFC\n", encoding="utf-8")
        return self.store.create_run(self.repo, rfc)

    def lineage(self, run_id: str, start: str | None, result: str | None) -> None:
        self.store.set_run_lineage(run_id, parent_run_id=None, base_ref="main", start_sha=start)
        if result is not None:
            self.store.set_run_result_sha(run_id, result)

    def get_diff(self, run_id: str, file: str | None = None) -> tuple[int, Any]:
        query = "" if file is None else "?file=" + quote(file, safe="")
        return self._get(f"/api/runs/{run_id}/diff{query}")

    def test_diff_matches_git_for_each_kind_of_change(self) -> None:
        app = numbered(10)
        base = self.commit("Base", {
            "src/app.py": app, "old.txt": b"a\nb\nc\n", "crlf.txt": b"one\r\ntwo\r\nthree\r\n",
        })
        changed_app = app.replace(b"line 5\n", b"line five\n").replace(b"line 9\n", b"line 9\ninserted\n")
        head = self.commit("Change", {
            "src/new.py": b"print('hi')\n",
            "src/app.py": changed_app,
            "old.txt": None,
            "crlf.txt": b"one\r\nTWO\r\nthree\r\n",
            "assets/logo.png": b"\x89PNG\r\n\x1a\n\x00\x00binary",
            "notes/中文 笔记.txt": "第一行\n第二行\n".encode("utf-8"),
        })
        run_id = self.new_run()
        self.lineage(run_id, base, head)

        status, body = self.get_diff(run_id)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["run_id"], body["base_sha"], body["head_sha"]), (run_id, base, head))
        files = {entry["path"]: entry for entry in body["files"]}

        # Status and counts agree with Git's own line-based output (quotePath off, so paths are raw).
        expected: dict[str, tuple[str, int, int, bool]] = {}
        status_words = {"A": "added", "D": "deleted", "M": "modified"}
        names = self.git_bytes("-c", "core.quotePath=false", "diff", "--name-status", "--no-renames", base, head)
        stats = self.git_bytes("-c", "core.quotePath=false", "diff", "--numstat", "--no-renames", base, head)
        statuses = {path: code for code, path in (line.split("\t", 1) for line in names.decode("utf-8").splitlines())}
        for line in stats.decode("utf-8").splitlines():
            added, deleted, path = line.split("\t", 2)
            binary = added == "-"
            expected[path] = (status_words[statuses[path]], 0 if binary else int(added), 0 if binary else int(deleted),
                              binary)
        self.assertEqual({path: (entry["status"], entry["additions"], entry["deletions"], entry["binary"])
                          for path, entry in files.items()}, expected)
        self.assertEqual(expected["src/app.py"], ("modified", 2, 1, False))
        self.assertEqual(expected["old.txt"], ("deleted", 0, 3, False))
        self.assertEqual(expected["assets/logo.png"], ("added", 0, 0, True))
        self.assertIn("notes/中文 笔记.txt", files)
        self.assertEqual(body["totals"], {"files": 6, "additions": sum(e[1] for e in expected.values()),
                                          "deletions": sum(e[2] for e in expected.values())})
        self.assertIsNone(files["assets/logo.png"]["hunks"])

        def file_lines(sha: str, path: str) -> list[str]:
            raw = self.git_bytes("show", f"{sha}:{path}").decode("utf-8").split("\n")
            return [line[:-1] if line.endswith("\r") else line for line in raw]

        for path, entry in files.items():
            if entry["binary"]:
                continue
            raw_diff = self.git_bytes("diff", base, head, "--", path).decode("utf-8")
            self.assertEqual([hunk["header"] for hunk in entry["hunks"]],
                             [line.rstrip("\r") for line in raw_diff.split("\n") if line.startswith("@@")], path)
            lines = [line for hunk in entry["hunks"] for line in hunk["lines"]]
            self.assertEqual(sum(line["type"] == "add" for line in lines), entry["additions"], path)
            self.assertEqual(sum(line["type"] == "del" for line in lines), entry["deletions"], path)
            old = file_lines(base, path) if entry["status"] != "added" else []
            new = file_lines(head, path) if entry["status"] != "deleted" else []
            for line in lines:
                self.assertFalse(line["text"].endswith("\r"), (path, line))
                if line["old"] is not None:
                    self.assertEqual(line["text"], old[line["old"] - 1], (path, line))
                if line["new"] is not None:
                    self.assertEqual(line["text"], new[line["new"] - 1], (path, line))
                self.assertEqual((line["old"] is None, line["new"] is None),
                                 {"context": (False, False), "add": (True, False), "del": (False, True)}[line["type"]])
        self.assertEqual([(line["type"], line["old"], line["new"], line["text"])
                          for line in files["crlf.txt"]["hunks"][0]["lines"]],
                         [("context", 1, 1, "one"), ("del", 2, None, "two"), ("add", None, 2, "TWO"),
                          ("context", 3, 3, "three")])

        status, single = self.get_diff(run_id, "notes/中文 笔记.txt")
        self.assertEqual(status, 200, single)
        self.assertEqual([entry["path"] for entry in single["files"]], ["notes/中文 笔记.txt"])
        self.assertEqual(single["totals"], body["totals"])

    def test_reading_the_diff_changes_no_ref_worktree_event_or_row(self) -> None:
        # A hand-written history with an unregistered pre-contract review file: a legacy run.
        run_id = fx.legacy_sample(self.store, self.new_run())
        self.store.register_plan(run_id, PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id="M1", title="One", tasks=[TaskSpec(id="M1-T1", title="Task")]),
        ]))
        self.store.log_event(run_id, "task_changes", task_id="M1-T1", milestone_id="M1",
                             payload={"changed_files": ["src/a.py"]})
        branch = self.store.get_milestones(run_id)[0]["branch_name"]
        _git(self.repo, "checkout", "-q", "-b", branch)
        self.commit("fix(M1): remediation (round 1)", {"src/a.py": b"fix\n"})
        _git(self.repo, "checkout", "-q", "main")
        head = self.commit("Result", {"src/a.py": numbered(900), "src/b.py": b"b\n"})
        self.lineage(run_id, self.start, head)
        out = self.repo / ".baton" / "runs" / run_id / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "M1-T1_review_1.json").write_text('{"blocking_issues": [{"file": "src/b.py"}]}', encoding="utf-8")

        def snapshot() -> tuple[Any, ...]:
            run_dir = self.repo / ".baton" / "runs" / run_id
            return (
                self.git_bytes("for-each-ref"), self.git_bytes("worktree", "list"),
                len(self.store.get_events(run_id, limit=-1)), self.store.get_run(run_id),
                self.store.get_tasks(run_id), self.store.get_milestones(run_id),
                sorted((str(path), path.stat().st_size) for path in run_dir.rglob("*")),
            )

        before = snapshot()
        status, body = self.get_diff(run_id)
        self.assertEqual(status, 200, body)
        files = {entry["path"]: entry for entry in body["files"]}
        self.assertEqual(files["src/a.py"]["reasons"][0], {"kind": "reworked", "milestone_id": "M1", "round": 1})
        self.assertEqual(files["src/b.py"]["reasons"][0], {"kind": "review_flagged", "source": "task", "id": "M1-T1"})
        status, body = self.get_diff(run_id, "src/a.py")
        self.assertEqual(status, 200, body)
        self.assertEqual(snapshot(), before)

    def test_reading_the_diff_leaves_a_dead_executor_lock_to_its_owner(self) -> None:
        run_id = self.new_run()
        self.store.register_plan(run_id, PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id="M1", title="One", tasks=[TaskSpec(id="M1-T1", title="Task")]),
        ]))
        head = self.commit("Result", {"src/a.py": b"a\n"})
        self.lineage(run_id, self.start, head)
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        self.assertEqual(process.wait(timeout=30), 0)
        token = f"pid:{process.pid}:0:x"
        self.assertFalse(db._is_lock_token_alive(token))
        # Reaping this lock would pause the run, reset the task and write an executor_recovered event.
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status = 'RUNNING' WHERE id = ?", (run_id,))
            conn.execute("UPDATE tasks SET status = 'RUNNING' WHERE run_id = ?", (run_id,))
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)", (run_id, token))

        def tables() -> tuple[list[tuple[Any, ...]], ...]:
            with self.store._connect() as conn:
                return tuple([tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                             for table in ("runs", "tasks", "milestones", "events", "run_execution_locks"))

        before = tables()
        for file in (None, "src/a.py"):
            status, body = self.get_diff(run_id, file)
            self.assertEqual(status, 200, body)
        self.assertEqual(tables(), before)

    def test_unavailable_runs_return_409_with_a_reason(self) -> None:
        head = self.commit("Result", {"src/a.py": b"a\n"})
        runs = {reason: self.new_run() for reason in ("legacy_run", "legacy_no_result", "no_result",
                                                       "result_missing", "start_missing")}
        self.lineage(runs["no_result"], self.start, None)
        self.lineage(runs["result_missing"], self.start, "f" * 40)
        self.lineage(runs["start_missing"], "e" * 40, head)
        self.lineage(runs["legacy_no_result"], None, head)
        for name, reason in (("legacy_run", "legacy_run"), ("legacy_no_result", "legacy_run"),
                             ("no_result", "no_result"), ("result_missing", "commits_missing"),
                             ("start_missing", "commits_missing")):
            for file in (None, "src/a.py"):
                status, body = self.get_diff(runs[name], file)
                self.assertEqual(status, 409, (name, body))
                self.assertEqual((body["code"], body["reason"]), ("DIFF_UNAVAILABLE", reason), name)
                self.assertIsInstance(body["error"], str)

        status, body = self._get("/api/runs/run-missing/diff")
        self.assertEqual(status, 404, body)

    def test_a_result_with_the_same_tree_is_an_empty_200(self) -> None:
        run_id = self.new_run()
        head = self.commit("Rolled back", {})
        self.lineage(run_id, self.start, head)
        status, body = self.get_diff(run_id)
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "base_sha": self.start, "head_sha": head,
                                "totals": {"files": 0, "additions": 0, "deletions": 0}, "milestones": [],
                                "files": []})

    def test_a_deferred_file_loads_by_name_and_other_paths_are_400(self) -> None:
        run_id = self.new_run()
        head = self.commit("Result", {"src/big.py": numbered(900), "src/small.py": b"s\n"})
        self.lineage(run_id, self.start, head)
        status, body = self.get_diff(run_id)
        self.assertEqual(status, 200, body)
        big = next(entry for entry in body["files"] if entry["path"] == "src/big.py")
        self.assertEqual((big["deferred"], big["hunks"]), (True, None))

        status, single = self.get_diff(run_id, "src/big.py")
        self.assertEqual(status, 200, single)
        self.assertEqual(single["totals"], body["totals"])
        [entry] = single["files"]
        self.assertEqual((entry["deferred"], entry["truncated"]), (False, False))
        self.assertEqual(sum(len(hunk["lines"]) for hunk in entry["hunks"]), 900)

        secret = "Guided test repo"
        for file in ("README.md", "../README.md", "src/../README.md", str(self.repo / "README.md"),
                     str(self.repo / "src" / "big.py"), "/src/big.py", ".baton/state.sqlite", "src\\big.py",
                     "SRC/BIG.PY", "src/Big.py", "src/[b]ig.py", "src/*.py", ""):
            status, body = self.get_diff(run_id, file)
            self.assertEqual(status, 400, (file, body))
            self.assertIsInstance(body["error"], str)
            self.assertNotIn(secret, str(body))
        for query in ("file=src/big.py&file=src/small.py", "file=&file=src/big.py", "file=", "file"):
            status, body = self._get(f"/api/runs/{run_id}/diff?{query}")
            self.assertEqual(status, 400, (query, body))

    def test_both_responses_carry_the_milestones_and_their_tasks(self) -> None:
        run_id = self.new_run()
        self.store.register_plan(run_id, PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id="M1", title="后端差异模块", tasks=[TaskSpec(id="M1-T1", title="解析补丁")]),
            MilestoneSpec(id="M2", title="Viewer", tasks=[]),
        ]))
        head = self.commit("Result", {"src/a.py": b"a\n"})
        self.lineage(run_id, self.start, head)
        expected = [{"id": "M1", "title": "后端差异模块", "tasks": [{"id": "M1-T1", "title": "解析补丁"}]},
                    {"id": "M2", "title": "Viewer", "tasks": []}]
        for file in (None, "src/a.py"):
            status, body = self.get_diff(run_id, file)
            self.assertEqual((status, body["milestones"]), (200, expected), body)


if __name__ == "__main__":
    import unittest

    unittest.main()
