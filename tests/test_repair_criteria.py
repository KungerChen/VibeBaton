"""Golden v1 material assembly using only a temporary run directory and scripted evidence."""
import hashlib
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.repair_fixtures import TASK, awaiting_review, initial_review
from vibebaton.evidence import acceptance_criteria, build_repair_material, freeze_repair_rfc, read_repair_rfc
from vibebaton.review_repair import (
    CandidateEvidence, Coverage, IssueStatus, RepairRound, NodeKey, apply_review,
)
from vibebaton.schemas import CriterionBinding, MilestoneSpec, SchemaValidationError, TaskSpec


CLAUSE = "外部预设不得覆盖。\r\n  保留原始文件。"
ACCEPTANCE = (
    "## Verification & Acceptance Criteria\r\n### Concurrency\r\n10. Ordered\r\n### Rate limits\r\n"
    f"11. {CLAUSE}\r\n12. 内置预设可以升级。\r\n\r\n"
    "```sh\r\n11. example only\r\npython check.py\r\n```\r\n"
)
BOUNDARIES = "## Concurrency & Boundaries\n" + "保证顺序\n" * 1500 + "### Locks\n最后释放。\n"
LIMITATIONS = "## Known limitations\n### Legacy\n只报告冲突。\n"
RFC = ("## Goals\n" + ("前言" * 100 + "\n") * 350 +
       "## Constraints\n### Concurrency\n禁止并发写入。\n### Testing\nCheck\n### Storage\n保留副本。\n"
       + BOUNDARIES + LIMITATIONS + ACCEPTANCE)
SPEC = TaskSpec(TASK.target_id, "预设升级", "按来源区分", allowed_paths=["src/presets.py"],
                acceptance_criteria=["升级内置预设", "保留外部预设"])
BINDING = CriterionBinding("AC-11", 11, "外部预设不得覆盖。 保留原始文件。",
                           ["python check.py"], "human_confirmed", True)


def rejected(node=TASK):
    state = awaiting_review(node=node)
    review = initial_review(state)
    findings = tuple(replace(f, criterion=f"AC-{i}") for i, f in enumerate(review.blocking_issues, 11))
    return apply_review(state, replace(review, blocking_issues=findings))


def candidate_evidence(state):
    return CandidateEvidence(state.candidate, state.pending.request.evidence, state.gate_suite, {},
                             delta_present=True, suspicious_ids=("H1",))


class RepairCriteriaTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "live.md"
        self.source.write_bytes(RFC.encode())
        self.run = Path(temp.name) / "run"
        self.digest = freeze_repair_rfc(self.run, self.source)
        self.snapshot = self.run / "00_RFC.md"
        self.state = awaiting_review(2, rejected())

    def material(self, purpose="rereview", **changes):
        state = changes.get("state", self.state)
        args = dict(run_dir=self.run, expected_hash=self.digest, state=state, spec=SPEC,
                    evidence=candidate_evidence(state), max_chars=100000,
                    artifacts={"H1": "完整增量", state.gate_suite.receipt_ids[0]: "python check.py passed"},
                    constraints=("只读外部副本",), approvals=("批准修改预设解析",),
                    known_limitations=("旧格式只读",))
        return build_repair_material(purpose, **(args | changes))

    def test_golden_same_frozen_requirement_for_every_role(self):
        self.source.write_text("new version", encoding="utf-8")
        self.assertEqual(self.digest, hashlib.sha256(RFC.encode()).hexdigest())
        milestone = awaiting_review(node=NodeKey("v1", "milestone", "M1"))
        for purpose, options in (
            ("initial", dict(state=awaiting_review())), ("rereview", {}), ("repair", {}),
            ("correction", dict(correction_errors=("missing issue_checks",))),
            ("milestone", dict(state=milestone, spec=MilestoneSpec("M1", "升级", tasks=[SPEC]),
                               tasks=(self.state,))),
        ):
            with self.subTest(purpose=purpose):
                material = self.material(purpose, **options)
                data = json.loads(material.content)
                refs = {c.id: c for c in material.criteria}
                ref = refs["AC-11"]
                self.assertEqual((ref.document_hash, ref.index, ref.text), (self.digest, 11, CLAUSE))
                self.assertEqual(data["acceptance_sections"], [ACCEPTANCE])
                self.assertEqual(refs["AC-10"].text, "Ordered")
                self.assertIn("保留副本。", refs["constraint/1"].text)
                self.assertEqual(refs["constraint/2"].text, BOUNDARIES)
                self.assertEqual(refs["constraint/3"].text, LIMITATIONS)
                self.assertEqual(refs["constraint/4"].text, "只读外部副本")
                self.assertEqual(refs["task/M1-T05/2"].text, SPEC.acceptance_criteria[1])
                self.assertEqual(data["known_limitations"], ["旧格式只读"])
                self.assertEqual(data["approvals"], ["批准修改预设解析"])
                self.assertEqual(data["artifacts"]["H1"], "完整增量")
                if purpose == "correction":
                    self.assertEqual(data["correction_errors"], ["missing issue_checks"])
                    self.assertNotIn("must_fix", data)
                if purpose == "repair":
                    self.assertEqual(data["must_fix"], ["B001", "B002"])
                    self.assertEqual(data["tasks"][0]["allowed_paths"], SPEC.allowed_paths)

    def test_bold_and_mixed_headings_keep_bound_clause_and_original_section(self):
        for heading in ("**Acceptance criteria:** ", "## Acceptance criteria\r\n"):
            section = f"{heading}11. {CLAUSE}\r\n12. Next\r\n"
            source = "**Constraints**\r\nKeep data\r\n" + section
            self.snapshot.write_bytes(source.encode())
            digest = hashlib.sha256(source.encode()).hexdigest()
            milestone = awaiting_review(node=NodeKey("v1", "milestone", "M1"))
            for purpose, options in (
                ("initial", dict(state=awaiting_review())),
                ("correction", dict(correction_errors=("missing issue_checks",))),
                ("milestone", dict(state=milestone, spec=MilestoneSpec("M1", "Review", tasks=[SPEC]),
                                   tasks=(self.state,))),
            ):
                with self.subTest(heading=heading, purpose=purpose):
                    material = self.material(purpose, expected_hash=digest, bindings=[BINDING], **options)
                    self.assertEqual(json.loads(material.content)["acceptance_sections"], [section])
                    self.assertEqual({c.id: c.text for c in material.criteria}["AC-11"], CLAUSE)

    def test_bold_root_keeps_subsections_and_nested_constraints_keep_their_own_numbers(self):
        from vibebaton.evidence import _repair_sections
        for heading in ("**Constraints**", "## Constraints"):
            text = (heading + "\n### Storage\nNEVER DELETE DATA\n## Acceptance\n1. Keep backups\n"
                    "### Constraints\n1. Safety\n### Rollback\n2. Verify restore\n")
            with self.subTest(heading=heading):
                sections, clauses = _repair_sections(text)
                self.assertEqual(clauses, {1: "Keep backups", 2: "Verify restore"})
                constraints = "".join(sections["constraints"])
                self.assertIn("NEVER DELETE DATA", constraints)
                self.assertIn("1. Safety", constraints)
                self.assertNotIn("1. Safety", "".join(sections["acceptance"]))

    def test_bold_boundaries_keep_their_text_and_own_numbering(self):
        from vibebaton.evidence import _repair_sections
        for heading in ("**Known limitations**", "__并发与边界__", "**Concurrency & Boundaries:**"):
            for prefix in ("## Goals", "## Acceptance\n1. Required"):
                with self.subTest(heading=heading, prefix=prefix):
                    text = f"{prefix}\n{heading}\n1. Report only\n## Acceptance\n2. Other\n"
                    sections, criteria = _repair_sections(text)
                    self.assertIn("Report only", "".join(sections["constraints"]))
                    self.assertNotIn("Report only", str(criteria))
                    self.assertEqual(criteria[2], "Other")

    def test_legacy_commands_under_bold_labels_remain_scheduled(self):
        from vibebaton.rfc_checker import extract_verification_commands
        for label in ("**Concurrency tests**", "**Guarantee**: preserve inputs", "**Known limitations**"):
            text = ("## Acceptance\n1. Smoke\n```bash\npython smoke.py\n```\n" + label +
                    "\n2. Race\n```bash\npython race.py\n```\n")
            with self.subTest(label=label):
                self.assertEqual(extract_verification_commands(text), ["python smoke.py", "python race.py"])

    def test_legacy_binding_preserved_under_bold_heading(self):
        for label in ("Concurrency tests", "Guarantee"):
            text = f"## Acceptance\n1. Smoke\n\n**{label}**\n2. Race\n"
            self.assertEqual([x["index"] for x in acceptance_criteria(text)], [1, 2])

    def test_confirmation_and_repair_use_identical_boundaries(self):
        text = "## Acceptance\n11. Preserve A\n**Known limitations**\n- offline\n## Verification\n- Audit every import\n"
        self.snapshot.write_bytes(text.encode())
        binding = replace(BINDING, criterion_text=acceptance_criteria(text, repair=True)[0]["text"])
        material = self.material(expected_hash=hashlib.sha256(text.encode()).hexdigest(),
                                 state=awaiting_review(), bindings=[binding])
        refs = {r.id: r.text for r in material.criteria}
        self.assertEqual(refs["AC-11"], "Preserve A")
        self.assertIn("Audit every import", refs["acceptance/2"])
        self.assertIn("offline", refs["constraint/1"])

    def test_registered_criteria_under_test_group_labels(self):
        for label in ("Concurrency tests", "Guarantee", "并发测试"):
            text = f"## Acceptance\n1. Smoke\n\n**{label}**\n2. Race\n"
            with self.subTest(label=label):
                self.assertEqual(acceptance_criteria(text, repair=True), acceptance_criteria(text))

    def test_group_after_limitations_restores_acceptance(self):
        text = "## Acceptance\n11. Preserve A\n\n**Known limitations**\n- offline\n\n**Concurrency tests**\n12. Test lock\n"
        self.snapshot.write_bytes(text.encode())
        bound = replace(BINDING,criterion_id="AC-12",criterion_index=12,criterion_text="Test lock")
        material = self.material(expected_hash=hashlib.sha256(text.encode()).hexdigest(),
                                 state=awaiting_review(), bindings=[bound])
        self.assertEqual({c.id:c.text for c in material.criteria}["AC-12"],"Test lock")

    def test_group_names_do_not_erase_launch_bindings(self):
        for name in ("Boundary tests", "Boundary testing", "边界测试", "Concurrency tests"):
            text=f"## Acceptance\n1. First\n\n**{name}**\n11. Check locking\n"
            with self.subTest(name=name):
                self.snapshot.write_bytes(text.encode())
                clause=acceptance_criteria(text)[1]
                binding=replace(BINDING, criterion_text=clause["text"])
                material=self.material(state=awaiting_review(),expected_hash=hashlib.sha256(text.encode()).hexdigest(),
                                       bindings=[binding])
                self.assertEqual({c.id:c.text for c in material.criteria}["AC-11"],"Check locking")

    def test_acceptance_subject_does_not_change_its_section(self):
        from vibebaton.evidence import _repair_sections
        for label in ("Acceptance criteria for reporting known limitations", "验收标准：展示已知限制",
                      "Verification of known limitations"):
            for heading in (f"## {label}", f"**{label}**"):
                with self.subTest(heading=heading):
                    text = f"{heading}\n11. Show limitations in the report\n"
                    self.snapshot.write_bytes(text.encode())
                    self.assertEqual(_repair_sections(text)[1], {11: "Show limitations in the report"})
                    binding = replace(BINDING, criterion_text="Show limitations in the report")
                    material = self.material(state=awaiting_review(), expected_hash=hashlib.sha256(text.encode()).hexdigest(),
                                             bindings=[binding])
                    self.assertEqual({c.id:c.text for c in material.criteria}["AC-11"], binding.criterion_text)

    def test_explicit_limitations_win_over_test_group_words(self):
        from vibebaton.evidence import _repair_sections
        for label in ("Known limitations for boundary tests", "测试的已知限制"):
            for group in ("Boundary tests", "边界测试"):
                with self.subTest(label=label, group=group):
                    text = (f"## Acceptance\n1. First\n\n**{label}**\n1. Report only\n\n"
                            f"**{group}**\n11. Check locking\n")
                    sections, criteria = _repair_sections(text)
                    self.assertEqual(criteria, {1: "First", 11: "Check locking"})
                    self.assertIn("Report only", "".join(sections["constraints"]))
                    self.snapshot.write_bytes(text.encode())
                    binding = replace(BINDING, criterion_text="Check locking")
                    material = self.material(state=awaiting_review(), expected_hash=hashlib.sha256(text.encode()).hexdigest(),
                                             bindings=[binding])
                    self.assertEqual({c.id: c.text for c in material.criteria}["AC-11"], "Check locking")

    def test_nested_known_limitations_do_not_become_criteria(self):
        from vibebaton.evidence import _repair_sections
        for heading in ("Known limitations", "已知限制", "Concurrency & Boundaries"):
            with self.subTest(heading=heading):
                text = f"## Acceptance\n1. Preserve A\n### {heading}\n1. Report only\n"
                sections, clauses = _repair_sections(text)
                self.assertEqual(clauses, {1: "Preserve A"})
                self.assertIn("Report only", "".join(sections["constraints"]))

    def test_bold_labels_do_not_end_markdown_sections(self):
        source = ("## Constraints\n**Testing**\nCheck\n### Storage\nKeep backups\n"
                  "## Acceptance\n**Verification**\n11. First\n### Rollback\n12. Second\n")
        self.snapshot.write_bytes(source.encode())
        for purpose, options in (
            ("initial", dict(state=awaiting_review())),
            ("correction", dict(correction_errors=("missing checks",))),
            ("milestone", dict(state=awaiting_review(node=NodeKey("v1", "milestone", "M1")),
                               spec=MilestoneSpec("M1", "Review", tasks=[SPEC]), tasks=(self.state,))),
        ):
            material = self.material(purpose, expected_hash=hashlib.sha256(source.encode()).hexdigest(), **options)
            self.assertIn("Keep backups", material.content)
            self.assertEqual({c.id: c.text for c in material.criteria}["AC-12"], "Second")

    def test_sealed_changes_require_delta(self):
        from vibebaton.evidence import MaterialNeedsSplit
        repair = RepairRound(1, "R1", rejected().candidate, ("B001",), (), "main:model", "charged",
                             output_candidate=self.state.candidate, changed_paths=("src/a.py",))
        evidence = replace(candidate_evidence(self.state), delta_present=False, suspicious_ids=())
        with self.assertRaises(MaterialNeedsSplit):
            self.material(state=replace(self.state, rounds=(repair,)), evidence=evidence)

    def test_confirmed_command_supersedes_old_coverage(self):
        ref = next(c for c in self.material().criteria if c.id == "AC-11")
        evidence = replace(candidate_evidence(self.state), bindings={"G2": Coverage(ref, "python check.py")})
        with self.assertRaisesRegex(SchemaValidationError, "binding"):
            self.material(evidence=evidence, bindings=[replace(BINDING, gate_commands=["python new.py"])])

    def test_explicit_nested_acceptance_heading(self):
        section = "### Acceptance Criteria\n11. " + CLAUSE + "\n12. Next\n"
        source = "## Constraints\nKeep data\n" + section + "### Storage\nKeep backups\n"
        self.snapshot.write_bytes(source.encode())
        digest = hashlib.sha256(source.encode()).hexdigest()
        material = self.material(expected_hash=digest, bindings=[BINDING])
        self.assertEqual(json.loads(material.content)["acceptance_sections"], [section])
        self.assertEqual({c.id: c.text for c in material.criteria}["AC-11"], CLAUSE)
        self.assertIn("Keep data", material.content)
        self.assertIn("Keep backups", material.content)

    def test_gate_binding_does_not_assign_ownership(self):
        data = json.loads(self.material(bindings=[BINDING]).content)
        self.assertEqual(data["criterion_bindings"], [BINDING.to_dict()])
        self.assertEqual(data["acceptance_sections"], [ACCEPTANCE])
        self.assertIn("AC-12", {ref["id"] for ref in data["criteria"]})
        for field in (dict(criterion_text="wrong"), dict(criterion_index=12), dict(criterion_id="AC-13")):
            with self.assertRaisesRegex(SchemaValidationError, "binding"):
                self.material(bindings=[replace(BINDING, **field)])

    def test_resume_does_not_refreeze_or_use_preview(self):
        self.assertGreater(self.snapshot.stat().st_size, 200000)
        self.assertEqual(read_repair_rfc(self.run, self.digest, str(self.snapshot)), RFC)
        with self.assertRaisesRegex(SchemaValidationError, "Unsafe"):
            self.material(recorded=str(self.source))
        with self.assertRaisesRegex(SchemaValidationError, "freeze"):
            freeze_repair_rfc(self.run, self.source)
        self.snapshot.write_bytes(RFC.replace("\r\n", "\n").encode())
        with self.assertRaisesRegex(SchemaValidationError, "hash mismatch"):
            self.material()
        self.snapshot.unlink()
        with self.assertRaisesRegex(SchemaValidationError, "read RFC snapshot"):
            self.material()
        self.assertFalse(self.snapshot.exists())

    def test_full_budget_and_evidence_references(self):
        artifacts = {"H1": "x" * 41000 + "regression", "G2": "passed"}
        material = self.material(artifacts=artifacts)
        self.assertIn("regression", material.content)
        with self.assertRaisesRegex(SchemaValidationError, "manual split"):
            self.material(artifacts=artifacts, max_chars=len(material.content) - 1)
        evidence = candidate_evidence(self.state)
        ref = replace(material.criteria[0], document_hash="0" * 64)
        with self.assertRaisesRegex(SchemaValidationError, "receipt criterion"):
            self.material(evidence=replace(evidence, bindings={"G2": Coverage(ref, "python check.py")}))
        with self.assertRaisesRegex(SchemaValidationError, "manual split"):
            self.material(evidence=replace(evidence, delta_complete=False))
        with self.assertRaisesRegex(SchemaValidationError, "evidence reference"):
            self.material(artifacts={"H1": "diff", "G1": "wrong round"})

    def test_ambiguous_and_oversized_clauses_stop_before_dispatch(self):
        for suffix, error in (("11. 重复编号", "Ambiguous"), ("13. " + "长" * 100001, "manual split")):
            content = (RFC + suffix).encode()
            self.snapshot.write_bytes(content)
            with self.assertRaisesRegex(SchemaValidationError, error):
                self.material(expected_hash=hashlib.sha256(content).hexdigest())

    def test_final_includes_resolved_children_and_linked_regression(self):
        a, b = self.state.issues
        child = replace(self.state, issues=(replace(a, status=IssueStatus.RESOLVED), b))
        repair = json.loads(self.material("repair", state=child).content)
        self.assertEqual(repair["protect"], ["B001"])
        self.assertEqual(repair["must_fix"], ["B002"])
        other = awaiting_review(node=NodeKey("v1", "task", "T2"))
        spec = MilestoneSpec("M1", "升级", tasks=[SPEC, TaskSpec("T2", "导入", acceptance_criteria=["保留"])])
        source = "task/M1-T05/B001"
        linked = replace(a, source_id=source)
        state = replace(awaiting_review(node=NodeKey("v1", "milestone", "M1")), issues=(linked,))
        args = dict(state=state, spec=spec, tasks=(child, other))
        data = json.loads(self.material("milestone", **args).content)
        self.assertCountEqual(data["required_issue_ids"], ["milestone/M1/B001", source, "task/M1-T05/B002"])
        self.assertEqual(data["issues"]["milestone/M1/B001"]["source_id"], source)
        self.assertEqual(data["issues"][source]["finding"]["criterion"], "AC-11")
        self.assertIn("task/T2/1", {ref["id"] for ref in data["criteria"]})
        with self.assertRaisesRegex(SchemaValidationError, "children"):
            self.material("milestone", **(args | dict(tasks=(child,))))
        for bad in (replace(linked, source_id="task/T2/B999"),
                    replace(linked, finding=replace(a.finding, criterion="AC-99"))):
            with self.assertRaisesRegex(SchemaValidationError, "issue reference"):
                self.material("milestone", **(args | dict(state=replace(state, issues=(bad,)))))

    def test_numbered_testing_and_fence_continuation(self):
        for heading in ("## Constraints\n### Testing", "## Acceptance"):
            with self.subTest(heading=heading):
                text = heading + "\n11. first\n```sh\npytest\n```\n  continued\n12. second\n"
                self.snapshot.write_bytes(text.encode())
                binding = replace(BINDING, criterion_text=acceptance_criteria(text)[0]["text"])
                material = self.material(expected_hash=hashlib.sha256(text.encode()).hexdigest(), bindings=[binding])
                self.assertEqual(material.criteria[0].text, "first\n  continued")

    def test_repair_round_bound_to_context(self):
        before = rejected().candidate
        repair = RepairRound(1, "R1", before, ("B001",), (), "main:model", "charged",
                             output_candidate=self.state.candidate)
        def material(number):
            return self.material(state=replace(self.state, rounds=(replace(repair, round=number),)))
        first = material(1)
        self.assertNotEqual(first.context_hash, material(2).context_hash)
        data = json.loads(first.content)
        self.assertEqual(data["repair_round"], 1)
        self.assertEqual(data["input_candidate"]["candidate_id"], before.candidate_id)
