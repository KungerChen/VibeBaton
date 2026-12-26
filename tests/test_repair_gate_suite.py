"""Offline golden path: sealed checkout -> starts -> receipts -> review and recovery."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from vibebaton.db import StateStore
from vibebaton.evidence import (
    ReviewSample, check_gate_candidate, derive_evidence, gate_receipts, index_gate_suite, receipt_payload,
    record_gate_receipts, record_gate_started,
)
from vibebaton.gates import GateCommandResult
from vibebaton.review_repair import (
    Candidate, CandidateEvidence, EvidenceRef, NodeKey, ReviewRequest, ValidationRound,
)
from vibebaton.schemas import MilestoneSpec, SchemaValidationError

OK = GateCommandResult("test", True, 0, "Ran 1 test", "", 1)
RFC = "## Verification & Acceptance Criteria\n1. Run `test` successfully.\n"


class GateSuiteTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "checkout"
        self.repo.mkdir()
        self.git("init", "-q")
        self.file = self.repo / "[id].py"
        self.file.write_text("original")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "seal")
        sha = self.git("rev-parse", "HEAD")
        self.candidate = Candidate(NodeKey("run", "milestone", "M1"), 0, "C1", sha, sha,
                                   self.git("rev-parse", "HEAD^{tree}"))
        self.round = ValidationRound(self.candidate, "S1", ("test", "test"))
        self.store = StateStore(root / "events.db")
        rfc = root / "rfc.md"
        rfc.write_text("test")
        self.store.create_run(root, rfc, run_id="run")

    def events(self):
        return [e for e in self.store.get_events("run", limit=-1) if e["kind"].startswith("gate_")]

    def start(self, index, validation=None):
        v = validation or self.round
        return record_gate_started(self.store, v, index, len(v.commands), v.commands[index - 1],
                                   timeout_sec=60, workdir=self.repo)

    def finish(self, *results, validation=None):
        v = validation or self.round
        node = v.candidate.node
        record_gate_receipts(self.store, node.run_id, node.node_kind, node.target_id, results,
                             validation=v, workdir=self.repo)

    def test_repeat_and_recover(self):
        logs = [self.start(i) for i in (1, 2)]
        self.finish(OK, OK)
        events = self.events()
        self.assertEqual(derive_evidence(RFC, events)["summary"]["passed"], 1)
        self.assertEqual(derive_evidence(RFC, events[:-1])["summary"]["passed"], 0)
        index = index_gate_suite(self.round, events, workdir=self.repo, require_receipts=True)
        self.assertEqual(index.suite.receipt_ids, ("G1", "G2"))
        self.assertEqual(len(set(logs)), 2)
        for i, (ref, receipt) in enumerate(zip(index.refs, gate_receipts(events)), 1):
            self.assertEqual(ref, EvidenceRef(f"G{i}", "gate", f"event/{receipt['event_id']}"))
            self.assertEqual(receipt["commands_digest"], self.round.commands_digest)
            self.assertEqual((receipt["index"], receipt["total"], receipt["log_key"]), (i, 2, logs[i - 1]))
        digest = hashlib.sha256(b"original").hexdigest()
        refs = (EvidenceRef("F1", "file", f"{self.candidate.tree_sha}/file/{digest}"), *index.refs)
        request = ReviewRequest("R", self.candidate, "milestone", (), refs)
        evidence = CandidateEvidence(self.candidate, refs, index.suite, {})
        spec = MilestoneSpec("M1", "review", gate_commands=list(self.round.commands))
        sample = ReviewSample(request, spec, "hash", evidence, {"F1": "original"}, 50000, workdir=self.repo)
        forged = []
        for event in events[2:]:
            payload = dict(json.loads(event["payload_json"]), preindexed=True)
            payload.pop("log_key")
            forged.append(dict(event, payload_json=json.dumps(payload)))
        for correction in (0, 1):
            review = replace(sample, request=replace(request, correction=correction))
            with self.assertRaises(SchemaValidationError):
                review.indexed_artifacts(forged)
            with self.assertRaises(SchemaValidationError):
                replace(review, workdir=None).indexed_artifacts(events)
            self.assertEqual(review.indexed_artifacts(events), {"F1": "original", **index.artifacts})
        self.assertEqual(index, index_gate_suite(self.round, self.events(), workdir=self.repo))
        self.assertEqual(events, self.events())
        for bad in (events[1:], events[:-1], events + events[-1:], events[::-1]):
            with self.assertRaises(SchemaValidationError):
                sample.indexed_artifacts(bad)
        for field, value in (("index", 1), ("total", 2.0), ("command", "other"), ("receipt_id", "G1"),
                             ("commands", ["test"]), ("commands_digest", ""), ("log_key", logs[0]),
                             ("gate_suite_id", "S2"), ("passed", 1), ("environment_error", "timeout"),
                             ("exit_code", False), ("exit_code", 0.0), ("exit_code", "0"),
                             ("candidate", dict(json.loads(events[-1]["payload_json"])["candidate"], cycle=False))):
            payload = dict(json.loads(events[-1]["payload_json"]), **{field: value})
            bad = events[:-1] + [dict(events[-1], payload_json=json.dumps(payload))]
            with self.subTest(field=field, value=value), self.assertRaises(SchemaValidationError):
                sample.indexed_artifacts(bad)
        for change in (dict(cycle=1), dict(candidate_id="C2"), dict(base_sha="new"),
                       dict(node=NodeKey("run", "task", "M1")), dict(tree_sha="new"), dict(candidate_sha="new")):
            v = replace(self.round, candidate=replace(self.candidate, **change))
            with self.subTest(change=change), self.assertRaises(SchemaValidationError):
                index_gate_suite(v, events, workdir=self.repo)
        for commands in (("test",), ("test", "other"), ("other", "test")):
            with self.assertRaises(SchemaValidationError):
                index_gate_suite(replace(self.round, commands=commands), events, workdir=self.repo)

    def test_no_shortcut_or_wrong_checkout(self):
        from vibebaton.review_repair import GateSuite

        with self.assertRaises(SchemaValidationError):
            record_gate_receipts(self.store, "run", "milestone", "M1", [OK],
                                 suite=GateSuite("fake", self.candidate, True, ("G17",)))
        self.assertFalse(self.events())
        self.start(1)
        self.start(2)
        self.finish(OK, OK)
        events = self.events()
        sub = self.repo / "sub"
        sub.mkdir()
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(self.round, events, workdir=sub)
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", "--" + flag, self.file.name)
            self.file.write_text("hidden")
            with self.assertRaises(SchemaValidationError):
                index_gate_suite(self.round, events, workdir=self.repo)
            self.file.write_text("original")
            self.git("update-index", "--no-" + flag, self.file.name)
        self.git("switch", "-qc", "same-tree")
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(self.round, events, workdir=self.repo)

    def test_real_empty_node_directory(self):
        if shutil.which("node"):
            result = subprocess.run(["node", "--test"], cwd=self.repo, capture_output=True,
                                    encoding="utf8", check=True)
            receipt = receipt_payload("task", "T", replace(OK, command="node --test", stdout=result.stdout,
                                                           stderr=result.stderr))
            self.assertFalse(receipt["passed"], result.stdout)

    def test_zero_tests(self):
        for line in ("ℹ tests 0\nℹ pass 0", "# tests 0", "No test files found, exiting with code 0",
                     "\033[32mℹ tests 0\033[0m", "TAP version 13\n1..0", "1..0 # SKIP",
                     "Tests:       0 total"):
            self.assertFalse(receipt_payload("task", "T", replace(OK, stdout=line))["passed"])
        for line in ("# tests 10", "ℹ tests 2\nℹ pass 0", "build complete", "", "1..10",
                     "    1..0 # SKIP\n1..1", "Tests: 0 failed, 4 total"):
            self.assertTrue(receipt_payload("task", "T", replace(OK, stdout=line))["passed"])

    def test_failure_and_no_splicing(self):
        for i, change in enumerate((dict(exit_code=False), dict(exit_code=0.0), dict(exit_code=1),
                                    dict(environment_error="host"), dict(passed=False),
                                    dict(stdout="Ran 0 tests in 0.01s\n" + "x" * 5000),
                                    dict(stderr="=== no tests ran in 0.1s ==="))):
            v = replace(self.round, gate_suite_id=f"failed-{i}")
            self.start(1, v)
            result = replace(OK, **change)
            self.assertFalse(receipt_payload("milestone", "M1", result)["passed"])
            self.finish(result, validation=v)
            self.assertFalse(json.loads(self.events()[-1]["payload_json"])["passed"])
            with self.assertRaises(SchemaValidationError):
                index_gate_suite(v, self.events(), workdir=self.repo)
        self.start(1)
        self.start(2)
        self.finish(OK)
        other = replace(self.round, gate_suite_id="other")
        self.start(1, other)
        self.start(2, other)
        self.finish(OK, OK, validation=other)
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(self.round, self.events(), workdir=self.repo)
        self.assertTrue(index_gate_suite(other, self.events(), workdir=self.repo).suite.passed)

    def test_task_owner_and_failure_display(self):
        task = replace(self.candidate, node=NodeKey("run", "task", "T1"))
        v = replace(self.round, candidate=task)
        for args in ((True, 2, "test"), (1, 1, "test"), (1, 2, "wrong")):
            with self.assertRaises(SchemaValidationError):
                record_gate_started(self.store, v, *args, workdir=self.repo, timeout_sec=1)
        self.assertFalse(self.events())
        self.start(1, v)
        self.start(2, v)
        self.finish(OK, replace(OK, passed=False), validation=v)
        events = self.events()
        self.assertTrue(all(e["task_id"] == "T1" for e in events))
        self.assertEqual([r["passed"] for r in gate_receipts(events)], [True, False])
        self.assertEqual(derive_evidence(RFC, events)["summary"]["failed"], 1)
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(v, events, workdir=self.repo)

    def test_empty_and_legacy(self):
        record_gate_receipts(self.store, "run", "milestone", "M1", [OK])
        events = self.events()
        self.assertTrue(gate_receipts(events)[0]["passed"])
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(self.round, events, workdir=self.repo)
        empty = replace(self.round, commands=())
        index = index_gate_suite(empty, events, workdir=self.repo)
        self.assertEqual((index.summary, index.refs, index.suite), ("无机械验证", (), None))
        with self.assertRaises(SchemaValidationError):
            index_gate_suite(empty, events, workdir=self.repo, require_receipts=True)
        self.assertEqual(events, self.events())

    def test_final_receipts_supersede_an_earlier_suite_and_a_new_round_needs_all_receipts(self):
        self.start(1)
        self.start(2)
        self.finish(OK, OK)
        for count, (receipt, expected) in enumerate((
            (replace(OK, passed=False, exit_code=1), "failed"),
            (replace(OK, passed=False, exit_code=127, environment_error="host"), "environment_error"),
            (OK, "passed"),
        ), 3):
            with self.subTest(expected=expected):
                record_gate_receipts(self.store, "run", "final", "run", [receipt])
                table = derive_evidence(RFC, self.events())
                self.assertEqual(table["criteria"][0]["result"], expected)
                self.assertEqual(table["summary"][expected], 1)
                self.assertEqual(len(table["criteria"][0]["receipts"]), count)
        retry = replace(self.round, gate_suite_id="S2")
        self.start(1, retry)
        self.start(2, retry)
        self.finish(OK, OK, validation=retry)
        events = self.events()
        for length in (-2, -1):
            self.assertEqual(derive_evidence(RFC, events[:length])["criteria"][0]["state"], "bound_not_run")
        self.assertEqual(derive_evidence(RFC, events)["summary"]["passed"], 1)

    def test_overlapping_suites_for_one_command_follow_the_latest_receipt(self):
        def task(name):
            candidate = replace(self.candidate, node=NodeKey("run", "task", name))
            return ValidationRound(candidate, "suite-" + name, ("test",))

        first, second = task("A"), task("B")
        self.start(1, first)
        self.start(1, second)
        self.finish(replace(OK, passed=False, exit_code=1), validation=second)
        self.assertEqual(derive_evidence(RFC, self.events())["summary"]["failed"], 1)
        self.finish(OK, validation=first)
        row = derive_evidence(RFC, self.events())["criteria"][0]
        self.assertEqual([r["target_id"] for r in row["receipts"]], ["B", "A"])
        self.assertEqual(row["result"], "passed")

    def test_dirty_before_after_and_reuse(self):
        self.start(1)
        self.start(2)
        with self.assertRaises(SchemaValidationError):
            self.finish(OK, replace(OK, command="wrong"))
        self.assertEqual(len(self.events()), 2)
        self.finish(OK, OK)
        events = self.events()
        self.file.write_text("gate edit")
        for mode in ("unstaged", "staged", "committed"):
            if mode == "staged":
                self.git("add", ".")
            if mode == "committed":
                self.git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "move")
            for action in (lambda: check_gate_candidate(self.candidate, self.repo), lambda: self.start(1),
                           lambda: self.finish(OK, OK), lambda: index_gate_suite(self.round, events, workdir=self.repo)):
                with self.subTest(mode=mode), self.assertRaises(SchemaValidationError):
                    action()
            self.assertEqual(events, self.events())
