"""Cross-platform gate invariants. These tests never launch a full suite."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from run_wsl_regression import COMMAND, NATIVE, check_attempts, combine, run_native, selection
    from wsl_trial import current_review, validate_group
finally:
    sys.path.remove(str(SCRIPTS))

SHA = "4" * 40
NAME = "test_conflict_resolver_engine.py"


class PlatformPlanTests(unittest.TestCase):
    def test_exact_plan(self):
        native = {"test_desktop_app.py", "test_win32_no_window.py", "test_web_fullstack.py",
                  "test_repair_distribution.py"}
        self.assertEqual(set(NATIVE), native)
        inventory = native | {NAME, "test_new.py"}
        self.assertEqual(selection(COMMAND, inventory), (inventory, {NAME, "test_new.py"}, native))
        self.assertEqual(selection(COMMAND, inventory, True), (inventory, inventory, native))
        self.assertEqual(selection(COMMAND + " test_new test_web_fullstack", inventory),
                         ({"test_new.py", "test_web_fullstack.py"}, {"test_new.py"}, {"test_web_fullstack.py"}))

    def test_invalid_command_or_names(self):
        for suffix in (" test_unknown", " test_x test_x", "  test_x", " test_x && dir", " --help"):
            with self.subTest(suffix=suffix), self.assertRaises(RuntimeError):
                selection(COMMAND + suffix, {"test_x.py"})

    def test_scoped_group(self):
        validate_group(COMMAND + " test_x test_y", ["test_x"])
        validate_group(COMMAND, ["test_y"])
        for command, group in [(COMMAND, []), (COMMAND, ["test_a", "test_a"]),
                               (COMMAND + " test_y", ["test_x"]), ("npm test", ["test_y"])]:
            with self.assertRaises(ValueError):
                validate_group(command, group)
        with self.assertRaises(RuntimeError):
            run_native(SHA, None, set())

    def test_one_platform_cannot_cancel_failure(self):
        for left, right in (("error", "ok"), ("ok", "fail"), ("xpass", "skip")):
            matrix = combine({NAME}, {NAME: {"x": [left]}}, {NAME: {"x": [right]}}, {NAME})
            self.assertEqual(matrix[NAME + "::x"]["result"], "failed")

    def test_skipped_requires_same_id_and_is_never_assumed_passed(self):
        skipped = {NAME: {"x": ["skip", "requires Windows"]}}
        for bad in ({}, {NAME: {}}, {NAME: {"other": ["ok"]}}):
            with self.assertRaises(RuntimeError):
                combine({NAME}, skipped, bad, {NAME})
        matrix = combine({NAME}, skipped, skipped, {NAME})
        self.assertEqual(matrix[NAME + "::x"]["result"], "skipped")
        self.assertEqual(combine({NAME}, skipped, {NAME: {"x": ["ok"]}}, {NAME})[NAME + "::x"]["result"],
                         "passed")

    def test_check_attempts_rejects_partial_stale_and_inconsistent_evidence(self):
        header = dict(commit=SHA, run_id="unit")
        rows = [dict(header, event="start", modules=1, keep_going=True, no_retry=False),
                dict(header, event="attempt", module=NAME, pid=1, attempt=1, tests=1, ok=True, exit_code=0,
                     skipped=0, failed_ids=[]),
                dict(header, event="summary", tests=1, skipped=0, exit_code=0, failed=[], not_run=[],
                     missing_metrics=[])]
        data = [dict(module=NAME, pid=1, cases=[["x", "ok"]], tests=1, skipped=0)]
        self.assertEqual(check_attempts({NAME}, SHA, rows, data, 0)[0], {NAME: {"x": ["ok"]}})
        for key, bad, index in (("commit", "5"*40, 1), ("pid", 2, 1), ("modules", 2, 0),
                                ("attempt", 2, 1), ("not_run", [NAME], 2), ("tests", 0, 2),
                                ("failed_ids", ["x"], 1), ("exit_code", 1, 2)):
            other = [r.copy() for r in rows]
            other[index][key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check_attempts({NAME}, SHA, other, data, 0)

    def test_live_gate_bound_to_candidate_review_command_and_open_event(self):
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td)
            (stage/"evidence").mkdir()
            (stage/"evidence/run-id.txt").write_text("run", encoding="utf-8")
            db = stage/"VibeBaton/.baton/state.sqlite"
            db.parent.mkdir(parents=True)
            gate = dict(scope="milestone", target_id="M7", log_key="log", command=COMMAND,
                        gate_index=0, candidate=SHA, revision=3)
            state = dict(phase="final", revision=3, candidate=SHA, last_reviewed=SHA, review_event=11,
                         reviewer="reviewer", review=dict(target_id="M7", reviewer="reviewer",
                                                         verdict="PASS", blocking_issues=[]))
            with closing(sqlite3.connect(db)) as con:
                con.executescript("""
                    CREATE TABLE runs(id, status);
                    CREATE TABLE milestones(run_id, id, gate_commands_json);
                    CREATE TABLE bootstrap_runs(run_id, states);
                    CREATE TABLE events(id, run_id, milestone_id, kind, payload_json);
                    INSERT INTO runs VALUES ('run','RUNNING');
                """)
                con.execute("INSERT INTO milestones VALUES ('run','M7',?)", [json.dumps([COMMAND])])
                con.execute("INSERT INTO bootstrap_runs VALUES ('run',?)", [json.dumps({"M7": state})])
                con.execute("INSERT INTO events VALUES (12,'run','M7','gate_started',?)", [json.dumps(gate)])
                con.commit()
                self.assertEqual(current_review(stage, SHA)["gate"], 12)
                with self.assertRaises(RuntimeError):
                    current_review(stage, "6"*40)
                for bad in (dict(phase="decide"), dict(revision=2), dict(review_event=13),
                            dict(review=dict(state["review"], verdict="MINOR_FIX")), dict(last_reviewed="old")):
                    con.execute("UPDATE bootstrap_runs SET states=?", [json.dumps({"M7": dict(state, **bad)})])
                    con.commit()
                    with self.assertRaises(RuntimeError):
                        current_review(stage, SHA)
                con.execute("UPDATE bootstrap_runs SET states=?", [json.dumps({"M7": state})])
                con.execute("INSERT INTO events VALUES (13,'run','M7','bootstrap_gate_finished',?)",
                            [json.dumps({"log_key": "log"})])
                con.commit()
                with self.assertRaises(RuntimeError):
                    current_review(stage, SHA)
