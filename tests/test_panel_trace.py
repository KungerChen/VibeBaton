"""Phase 8 Milestone 1 contract tests: structured panel trace, citations, decisions, resume, and readers."""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

_TESTS_DIR = Path(__file__).resolve().parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

import vibebaton.panel as panel
from vibebaton.case_export import export_sanitized_case
from vibebaton.config import PanelSettings, parse_config_dict
from vibebaton.report import compute_run_telemetry, generate_battle_report
from vibebaton.schemas import RunStatus

from tests.test_panel import (
    _E2E_MASTER_SPEC,
    _panel_raw,
    _panel_settings,
    _payloads,
    make_fake_invoke_provider,
    make_panel_store,
)
from tests.test_panel_case_export import _seed_panel_run
from tests.test_panel_engine import MASTER_SPEC, PanelEngineTestCase


_REPO_ROOT = Path(__file__).resolve().parents[1]

GOOD_UX = """\
## Findings
- Greeting is hard-coded — src/app.py:1
- See `src/missing.py#L10` and `../outside/secret.txt`

## Recommendations
- Document it — README.md
  with a second line

## Risks & Open Questions
- None
"""


def _member_entry(
    member_id: str,
    text: str,
    *,
    perspective: str | None = None,
    provider: str = "claude_sub",
    model: str = "sonnet@high",
    ok: bool = True,
    error: str = "",
) -> dict[str, Any]:
    return {
        "member_id": member_id,
        "perspective": perspective or f"{member_id} perspective",
        "provider": provider,
        "model": model,
        "ok": ok,
        "error": error,
        "text": text if ok else "",
    }


def _known_paths(path: str) -> bool:
    return path in {"src/app.py", "README.md"}


class TestParseSpecialistReport(unittest.TestCase):
    def test_well_formed_report_yields_ids_kinds_and_text(self) -> None:
        parsed = panel.parse_specialist_report("ux", GOOD_UX)

        self.assertIs(parsed["structured"], True)
        proposals = parsed["proposals"]
        self.assertEqual([p["id"] for p in proposals], ["ux-F1", "ux-F2", "ux-R1"])
        self.assertEqual([p["kind"] for p in proposals], ["finding", "finding", "recommendation"])
        self.assertEqual(proposals[2]["text"], "Document it — README.md\nwith a second line")

    def test_same_report_same_ids(self) -> None:
        first = panel.parse_specialist_report("ux", GOOD_UX)
        second = panel.parse_specialist_report("ux", GOOD_UX)
        crlf = panel.parse_specialist_report("ux", GOOD_UX.replace("\n", "\r\n"))

        self.assertEqual(first, second)
        self.assertEqual(first, crlf)

    def test_placeholder_and_empty_sections(self) -> None:
        report = (
            "## Findings\n"
            "- None\n"
            "- N/A.\n"
            "- Valid finding — src/app.py:1\n\n"
            "## Recommendations\n\n"
            "## Risks & Open Questions\n"
            "- n/a\n"
            "- Actual risk — README.md\n"
        )
        parsed = panel.parse_specialist_report("ux", report)

        self.assertIs(parsed["structured"], True)
        self.assertEqual([p["id"] for p in parsed["proposals"]], ["ux-F1", "ux-Q1"])
        self.assertEqual([p["kind"] for p in parsed["proposals"]], ["finding", "risk"])

    def test_fenced_report_is_unwrapped(self) -> None:
        fenced = f"```markdown\n{GOOD_UX}```\n"
        self.assertEqual(panel.parse_specialist_report("ux", fenced), panel.parse_specialist_report("ux", GOOD_UX))

    def test_unstructured_inputs(self) -> None:
        cases = {
            "short heading": "# ux report",
            "two lines": "a\r\nb",
            "empty": "",
            "cli mock fixture": "# panel_ux report\n\nCLI specialist findings.",
            "missing heading": "## Findings\n- One — src/app.py\n\n## Recommendations\n- Two — README.md\n",
            "swapped order": (
                "## Recommendations\n- One — README.md\n\n"
                "## Findings\n- Two — src/app.py\n\n"
                "## Risks & Open Questions\n- None\n"
            ),
            "duplicated heading": (
                "## Findings\n- One — src/app.py\n\n"
                "## Findings\n- Two — src/app.py\n\n"
                "## Recommendations\n- None\n\n"
                "## Risks & Open Questions\n- None\n"
            ),
            "extra heading": f"{GOOD_UX}\n## Notes\n- Extra\n",
            "preamble line": f"Here is my report:\n\n{GOOD_UX}",
            "stray prose between bullets": (
                "## Findings\n- One — src/app.py\nUnindented prose\n- Two — README.md\n\n"
                "## Recommendations\n\n## Risks & Open Questions\n"
            ),
            "continuation under heading": (
                "## Findings\n  indented directly under heading\n\n"
                "## Recommendations\n- One — README.md\n\n## Risks & Open Questions\n"
            ),
            "numbered list": (
                "## Findings\n1. One — src/app.py\n\n"
                "## Recommendations\n- Two — README.md\n\n## Risks & Open Questions\n"
            ),
            "all sections empty": "## Findings\n\n## Recommendations\n\n## Risks & Open Questions\n",
            "all sections placeholder": (
                "## Findings\n- None\n\n## Recommendations\n- None\n\n## Risks & Open Questions\n- N/A.\n"
            ),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.assertEqual(panel.parse_specialist_report("ux", text), {"structured": False, "proposals": []})

    def test_member_id_used_verbatim(self) -> None:
        report = "## Findings\n\n## Recommendations\n\n## Risks & Open Questions\n- Check auth — src/app.py:2\n"
        parsed = panel.parse_specialist_report("source_safety", report)

        self.assertIs(parsed["structured"], True)
        self.assertEqual([p["id"] for p in parsed["proposals"]], ["source_safety-Q1"])


class TestExtractCitations(unittest.TestCase):
    def test_tail_and_backtick_forms(self) -> None:
        cases = [
            ("tail with line", "Fix bug — src/a.py:10", [{"raw": "src/a.py:10", "path": "src/a.py"}]),
            ("backtick backslash range", "Check `src\\a.py#L10-L12`", [{"raw": "src\\a.py#L10-L12", "path": "src/a.py"}]),
            (
                "tail multiple with line and col",
                "Update docs — README.md, docs/x.md:3:7.",
                [{"raw": "README.md", "path": "README.md"}, {"raw": "docs/x.md:3:7", "path": "docs/x.md"}],
            ),
            ("leading dot slash", "Look — ./src/a.py", [{"raw": "./src/a.py", "path": "src/a.py"}]),
            (
                "root-level filename with line suffix in tail",
                "Check root docs — README.md:1, pyproject.toml:4-9",
                [
                    {"raw": "README.md:1", "path": "README.md"},
                    {"raw": "pyproject.toml:4-9", "path": "pyproject.toml"},
                ],
            ),
            ("body slashless backticks ignored", "Use `res.text` and `foo()`", []),
            ("duplicate raw collapses", "Check `src/a.py:10` — src/a.py:10", [{"raw": "src/a.py:10", "path": "src/a.py"}]),
        ]
        for label, bullet, expected in cases:
            with self.subTest(label=label):
                self.assertEqual(panel.extract_citations(bullet), expected)

    def test_bullet_without_citation(self) -> None:
        self.assertEqual(panel.extract_citations("Just a plain observation with no file references"), [])


class TestSeparateMasterSpec(unittest.TestCase):
    def test_no_section_returns_input_unchanged(self) -> None:
        for text in ("# Spec\r\n\r\nok", _E2E_MASTER_SPEC):
            with self.subTest(text=text):
                spec, decisions = panel.separate_master_spec_and_decisions(text)
                self.assertIsNone(decisions)
                self.assertEqual(spec, text)
                self.assertEqual(spec.encode("utf-8"), text.encode("utf-8"))

    def test_section_is_split(self) -> None:
        body = "# Master Spec\n\n## Goals\n- Ship"
        block = '```json\n[{"topic": "T", "decision": "D"}]\n```'
        raw = f"{body}\n\n{panel.DECISIONS_HEADING}\n{block}\n"

        spec, decisions = panel.separate_master_spec_and_decisions(raw)

        self.assertEqual(spec, body)
        self.assertIsNotNone(decisions)
        self.assertIn('"topic": "T"', decisions or "")

    def test_heading_only_and_inline_mention(self) -> None:
        body = "# Master Spec\n\n## Goals\n- Ship"
        spec, decisions = panel.separate_master_spec_and_decisions(f"{body}\n\n{panel.DECISIONS_HEADING}")
        self.assertEqual((spec, decisions), (body, ""))

        inline = "# Master Spec\n\nDo not confuse ## Consultation Decisions inside prose.\n"
        self.assertEqual(panel.separate_master_spec_and_decisions(inline), (inline, None))

        h3 = "# Master Spec\n\n### Consultation Decisions\n[]\n"
        self.assertEqual(panel.separate_master_spec_and_decisions(h3), (h3, None))


class TestBuildPanelTrace(unittest.TestCase):
    def test_schema_and_counts(self) -> None:
        raw_decisions = json.dumps([
            {
                "topic": "Greeting",
                "decision": "Fix it and wait on docs",
                "rule": "simplicity",
                "rule_text": "",
                "adopted": ["ux-F1"],
                "turned_down": [{"proposal_id": "ux-R1", "reason": "Later"}],
            }
        ])
        trace = panel.build_panel_trace(
            members=[_member_entry("ux", GOOD_UX, perspective="UX & Copy", model="opus@high")],
            raw_decisions=raw_decisions,
            path_exists=_known_paths,
        )

        self.assertEqual(set(trace), {
            "version", "decisions_status", "decisions_valid", "decisions_error",
            "members", "decisions", "proposal_count", "decision_count", "disagreement_count",
        })
        self.assertEqual(trace["version"], 1)
        self.assertEqual(len(trace["members"]), 1)
        self.assertEqual(set(trace["members"][0]), {
            "member_id", "perspective", "provider", "model",
            "ok", "error", "structured", "report_file", "proposals",
        })
        self.assertEqual(trace["proposal_count"], 3)
        self.assertEqual(trace["decision_count"], 1)
        self.assertEqual(trace["disagreement_count"], 1)
        self.assertEqual(set(trace["members"][0]["proposals"][0]), {"id", "kind", "text", "citations"})
        self.assertEqual(set(trace["members"][0]["proposals"][0]["citations"][0]), {"raw", "path", "found"})
        self.assertEqual(set(trace["decisions"][0]), {
            "id", "topic", "decision", "rule", "rule_text",
            "adopted", "turned_down", "invalid_references", "disagreement",
        })

    def test_paths_found_not_found_and_traversal_never_probed(self) -> None:
        probed: list[str] = []

        def recording_exists(path: str) -> bool:
            probed.append(path)
            return _known_paths(path)

        report_a = (
            "## Findings\n"
            "- App — src/app.py:1\n"
            "- Missing `src/missing.py#L10`\n"
            "- Traversal `../outside/secret.txt`\n"
            "- Absolute `/etc/passwd`\n"
            "- Windows `C:\\x\\y.txt`\n"
            "- Home `~/x.md`\n\n"
            "## Recommendations\n\n## Risks & Open Questions\n"
        )
        report_b = "## Findings\n- Same app — src/app.py:2\n- Same missing — src/missing.py\n\n## Recommendations\n\n## Risks & Open Questions\n"

        trace = panel.build_panel_trace(
            members=[_member_entry("ux", report_a), _member_entry("safety", report_b)],
            raw_decisions="[]",
            path_exists=recording_exists,
        )

        citations = {
            c["path"]: c["found"]
            for m in trace["members"]
            for p in m["proposals"]
            for c in p["citations"]
        }
        self.assertIs(citations["src/app.py"], True)
        self.assertIs(citations["src/missing.py"], False)
        for unsafe in ("../outside/secret.txt", "/etc/passwd", "C:/x/y.txt", "~/x.md"):
            self.assertIs(citations[unsafe], False)
            self.assertNotIn(unsafe, probed)
        self.assertEqual(probed.count("src/app.py"), 1)
        self.assertEqual(probed.count("src/missing.py"), 1)
        self.assertEqual(set(probed), {"src/app.py", "src/missing.py"})

        def raising_exists(_path: str) -> bool:
            raise OSError("disk error")

        raised_trace = panel.build_panel_trace(
            members=[_member_entry("ux", GOOD_UX)],
            raw_decisions="[]",
            path_exists=raising_exists,
        )
        all_found = [c["found"] for p in raised_trace["members"][0]["proposals"] for c in p["citations"]]
        self.assertTrue(all_found)
        self.assertTrue(all(f is False for f in all_found))

    def test_failed_and_unstructured_members_are_recorded(self) -> None:
        trace = panel.build_panel_trace(
            members=[
                _member_entry("safety", "", ok=False, error="timeout"),
                _member_entry("ux", "# ux report", ok=True, error=""),
            ],
            raw_decisions=None,
            path_exists=_known_paths,
        )
        safety, ux = trace["members"]
        self.assertEqual((safety["ok"], safety["error"], safety["structured"], safety["report_file"], safety["proposals"]),
                         (False, "timeout", False, "", []))
        self.assertEqual((ux["ok"], ux["error"], ux["structured"], ux["report_file"], ux["proposals"]),
                         (True, "", False, "ux.md", []))

    def test_valid_decision_list(self) -> None:
        items = [
            {
                "topic": "Greeting",
                "decision": "Use config",
                "rule": "simplicity",
                "rule_text": "",
                "adopted": ["ux-F1"],
                "turned_down": [{"proposal_id": "ux-R1", "reason": "Scope"}],
            },
            {
                "topic": "Missing check",
                "decision": "Keep check",
                "rule": "code_truth_and_security",
                "rule_text": "",
                "adopted": ["ux-F2"],
                "turned_down": [],
            },
        ]
        unfenced = json.dumps(items)
        fenced = f"```json\n{unfenced}\n```"

        trace = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions=unfenced, path_exists=_known_paths)
        trace_fenced = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions=fenced, path_exists=_known_paths)

        self.assertEqual(trace, trace_fenced)
        self.assertEqual((trace["decisions_status"], trace["decisions_valid"], trace["decisions_error"]), ("valid", True, ""))
        self.assertEqual((trace["decision_count"], trace["disagreement_count"]), (2, 1))
        d1, d2 = trace["decisions"]
        self.assertEqual((d1["id"], d1["disagreement"]), ("D1", True))
        self.assertEqual((d2["id"], d2["disagreement"]), ("D2", False))
        self.assertEqual(d1["adopted"], ["ux-F1"])
        self.assertEqual(d1["turned_down"], [{"proposal_id": "ux-R1", "reason": "Scope"}])

    def test_unknown_reference_is_invalid_and_never_adopted(self) -> None:
        raw = json.dumps([
            {"topic": "Adopted ghost", "decision": "Pick", "adopted": ["ux-F1", "ghost-R9"], "turned_down": []},
            {"topic": "Rejected ghost", "decision": "Skip", "adopted": ["ux-F1"], "turned_down": [{"proposal_id": "ghost-R9", "reason": "Unknown"}]},
        ])
        trace = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions=raw, path_exists=_known_paths)

        self.assertEqual(trace["decisions_status"], "invalid_references")
        self.assertIs(trace["decisions_valid"], False)
        d1, d2 = trace["decisions"]
        self.assertEqual(d1["adopted"], ["ux-F1"])
        self.assertEqual(d1["invalid_references"], [{"proposal_id": "ghost-R9", "role": "adopted"}])
        self.assertEqual(d2["turned_down"], [])
        self.assertEqual(d2["invalid_references"], [{"proposal_id": "ghost-R9", "role": "turned_down"}])
        self.assertIs(d2["disagreement"], False)
        self.assertEqual(trace["disagreement_count"], 0)

    def test_conflicting_reference(self) -> None:
        raw = json.dumps([{
            "topic": "Conflict",
            "decision": "Mixed",
            "adopted": ["ux-F1", "ux-R1"],
            "turned_down": [{"proposal_id": "ux-R1", "reason": "Conflict"}],
        }])
        trace = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions=raw, path_exists=_known_paths)

        self.assertEqual(trace["decisions_status"], "invalid_references")
        self.assertIs(trace["decisions_valid"], False)
        d1 = trace["decisions"][0]
        self.assertEqual(d1["adopted"], ["ux-F1"])
        self.assertEqual(d1["turned_down"], [])
        self.assertEqual(d1["invalid_references"], [{"proposal_id": "ux-R1", "role": "conflict"}])

    def test_rule_normalization(self) -> None:
        raw = json.dumps([
            *[{"topic": f"T-{r}", "decision": "D", "rule": r, "rule_text": "q" if r == "project_rule" else ""} for r in panel.DECISION_RULES],
            {"topic": "T-vibes", "decision": "D", "rule": "vibes", "rule_text": ""},
        ])
        trace = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions=raw, path_exists=_known_paths)

        self.assertEqual([d["rule"] for d in trace["decisions"][:4]], list(panel.DECISION_RULES))
        last = trace["decisions"][4]
        self.assertEqual(last["rule"], panel.RULE_UNSPECIFIED)
        self.assertEqual(last["rule_text"], "vibes")

    def test_missing_and_malformed_lists(self) -> None:
        cases = [
            ("none", None, "missing", ""),
            ("empty string", "", "malformed", "not_json"),
            ("not json", "not json", "malformed", "not_json"),
            ("object", "{}", "malformed", "not_a_list"),
            ("scalar", '"x"', "malformed", "not_a_list"),
            ("missing topic", json.dumps([{"decision": "x"}]), "malformed", "bad_entry:0"),
            ("adopted string", json.dumps([{"topic": "T", "decision": "D", "adopted": "ux-R1"}]), "malformed", "bad_entry:0"),
            ("turned_down strings", json.dumps([{"topic": "T", "decision": "D", "turned_down": ["ux-R1"]}]), "malformed", "bad_entry:0"),
        ]
        members = [_member_entry("ux", GOOD_UX)]
        for label, raw, status, err in cases:
            with self.subTest(label=label):
                trace = panel.build_panel_trace(members=members, raw_decisions=raw, path_exists=_known_paths)
                self.assertEqual(trace["decisions_status"], status)
                self.assertEqual(trace["decisions_error"], err)
                self.assertIs(trace["decisions_valid"], False)
                self.assertEqual(trace["decisions"], [])
                self.assertEqual(trace["proposal_count"], 3)
                self.assertEqual(len(trace["members"][0]["proposals"]), 3)

    def test_empty_list_is_valid(self) -> None:
        trace = panel.build_panel_trace(members=[_member_entry("ux", GOOD_UX)], raw_decisions="[]", path_exists=_known_paths)

        self.assertEqual((trace["decisions_status"], trace["decisions_valid"], trace["decisions_error"]), ("valid", True, ""))
        self.assertEqual((trace["decision_count"], trace["disagreement_count"], trace["decisions"]), (0, 0, []))

    def test_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "secret-repo-path"
            (repo / "src").mkdir(parents=True)
            (repo / "README.md").write_text("# demo\n", encoding="utf-8")
            (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")

            members = [_member_entry("ux", GOOD_UX)]
            raw_decisions = json.dumps([
                {
                    "topic": "T",
                    "decision": "D",
                    "rule": "simplicity",
                    "rule_text": "",
                    "adopted": ["ux-F1"],
                    "turned_down": [{"proposal_id": "ux-R1", "reason": "Wait"}],
                }
            ])
            members_snapshot = copy.deepcopy(members)
            checker = panel.repo_path_checker(repo)

            first = panel.build_panel_trace(members=members, raw_decisions=raw_decisions, path_exists=checker)
            second = panel.build_panel_trace(members=copy.deepcopy(members), raw_decisions=raw_decisions, path_exists=checker)

            self.assertEqual(first, second)
            serialized = json.dumps(first, sort_keys=True)
            self.assertEqual(serialized, json.dumps(second, sort_keys=True))
            self.assertEqual(members, members_snapshot)
            self.assertNotIn(str(repo), serialized)


class TestRunPanelPhaseTrace(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store, self.run_id, self.run_dir = make_panel_store(self._tmp.name)
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "README.md").write_text("# demo\n", encoding="utf-8")
        (self.repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        self.cfg = parse_config_dict(_panel_raw())

    def _run(self, invoke: Any, settings: PanelSettings | None = None) -> panel.PanelPhaseResult:
        return asyncio.run(panel.run_panel_phase(
            cfg=self.cfg, settings=settings or _panel_settings(), store=self.store, run_id=self.run_id,
            repo_path=self.repo, rfc_text="# RFC\nBuild the thing.", invoke_provider=invoke, run_dir=self.run_dir,
        ))

    def test_trace_written_with_one_event_after_synthesized(self) -> None:
        decisions = [
            {
                "topic": "Greeting",
                "decision": "Use config",
                "rule": "simplicity",
                "rule_text": "",
                "adopted": ["ux-F1"],
                "turned_down": [{"proposal_id": "ux-R1", "reason": "Later"}],
            }
        ]
        raw_decisions = json.dumps(decisions)
        synth_out = f"# Master Spec\n\n## Goals\n- Ship\n\n{panel.DECISIONS_HEADING}\n```json\n{raw_decisions}\n```\n"
        self._run(make_fake_invoke_provider({"ux": GOOD_UX, "synthesizer": synth_out}))

        trace_path = self.run_dir / "panel" / panel.TRACE_FILENAME
        self.assertTrue(trace_path.is_file())
        trace_data = json.loads(trace_path.read_text(encoding="utf-8"))
        expected = panel.build_panel_trace(
            members=[
                _member_entry("ux", GOOD_UX, perspective="ux perspective"),
                _member_entry("visual", "# visual report", perspective="visual perspective"),
                _member_entry("safety", "# safety report", perspective="safety perspective"),
            ],
            raw_decisions=f"\n```json\n{raw_decisions}\n```\n",
            path_exists=panel.repo_path_checker(self.repo),
        )
        self.assertEqual(trace_data, expected)

        kinds = [e["kind"] for e in self.store.get_events(self.run_id, limit=-1)]
        self.assertEqual(kinds[-2:], [panel.PANEL_SYNTHESIZED, panel.PANEL_TRACE_RECORDED])

        trace_events = _payloads(self.store, self.run_id, panel.PANEL_TRACE_RECORDED)
        self.assertEqual(len(trace_events), 1)
        payload = trace_events[0]
        self.assertEqual(set(payload), {"trace_path", "proposal_count", "decision_count", "disagreement_count", "decisions_valid"})
        self.assertEqual(payload["trace_path"], str(trace_path))
        self.assertEqual(payload["proposal_count"], trace_data["proposal_count"])
        self.assertEqual(payload["decision_count"], trace_data["decision_count"])
        self.assertEqual(payload["disagreement_count"], trace_data["disagreement_count"])
        self.assertEqual(payload["decisions_valid"], trace_data["decisions_valid"])

    def test_synthesizer_prompt_carries_ids_for_structured_reports(self) -> None:
        invoke = make_fake_invoke_provider({"ux": GOOD_UX, "synthesizer": "# Master Spec\n\n## Goals\n- Ok"})
        self._run(invoke)

        synth_prompt = invoke.calls[-1]["prompt"]
        self.assertIn("- [ux-F1] ", synth_prompt)
        self.assertIn("# visual report", synth_prompt)

    def test_decisions_are_separated_from_master_spec(self) -> None:
        spec = "# Master Spec\n\n## Goals\n- Ship"
        marker = "UNIQUE_DECISION_TOPIC_MARKER"
        synth_out = (
            f"{spec}\n\n{panel.DECISIONS_HEADING}\n```json\n"
            + json.dumps([{"topic": marker, "decision": "Do it", "rule": "simplicity", "rule_text": "", "adopted": ["ux-F1"], "turned_down": []}])
            + "\n```\n"
        )
        result = self._run(make_fake_invoke_provider({"ux": GOOD_UX, "synthesizer": synth_out}))

        master_file = (self.run_dir / "panel" / "master_spec.md").read_text(encoding="utf-8")
        (synth_payload,) = _payloads(self.store, self.run_id, panel.PANEL_SYNTHESIZED)
        for text in (master_file, result.master_spec_text, synth_payload["preview"]):
            self.assertNotIn("Consultation Decisions", text)
            self.assertNotIn(marker, text)
        self.assertEqual(result.master_spec_text, master_file)

    def test_missing_list_leaves_master_spec_bytes_unchanged(self) -> None:
        self._run(make_fake_invoke_provider({"synthesizer": "# Spec\r\n\r\nok"}))

        self.assertEqual((self.run_dir / "panel" / "master_spec.md").read_bytes(), b"# Spec\r\n\r\nok")
        trace = json.loads((self.run_dir / "panel" / panel.TRACE_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(trace["decisions_status"], "missing")

    def test_malformed_list_does_not_fail_run(self) -> None:
        spec = "# Master Spec\n\n## Goals\n- Keep going"
        result = self._run(make_fake_invoke_provider({"synthesizer": f"{spec}\n\n{panel.DECISIONS_HEADING}\n{{broken json"}))

        self.assertEqual(result.master_spec_text, spec)
        self.assertEqual((self.run_dir / "panel" / "master_spec.md").read_text(encoding="utf-8"), spec)
        trace = json.loads((self.run_dir / "panel" / panel.TRACE_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(trace["decisions_status"], "malformed")
        self.assertIs(trace["decisions_valid"], False)
        (event_payload,) = _payloads(self.store, self.run_id, panel.PANEL_TRACE_RECORDED)
        self.assertIs(event_payload["decisions_valid"], False)

    def test_invocation_count_unchanged(self) -> None:
        for label, synth_out in (
            ("without decisions", "# Master Spec\n\nDone."),
            ("with decisions", f"# Master Spec\n\nDone.\n\n{panel.DECISIONS_HEADING}\n[]"),
        ):
            with self.subTest(label=label):
                case_dir = self.repo.parent / f"case-{label.replace(' ', '-')}"
                case_dir.mkdir(parents=True, exist_ok=True)
                case_store, run_id, run_dir = make_panel_store(case_dir)
                invoke = make_fake_invoke_provider({"ux": GOOD_UX, "synthesizer": synth_out})
                settings = _panel_settings()
                asyncio.run(panel.run_panel_phase(
                    cfg=self.cfg, settings=settings, store=case_store, run_id=run_id,
                    repo_path=self.repo, rfc_text="# RFC\nTest.", invoke_provider=invoke, run_dir=run_dir,
                ))
                self.assertEqual(len(invoke.calls), len(settings.members) + 1)

    def test_existing_events_and_files_unchanged(self) -> None:
        self._run(make_fake_invoke_provider({
            "ux": GOOD_UX,
            "visual": "a\r\nb",
            "synthesizer": f"# Spec\n\n{panel.DECISIONS_HEADING}\n[]",
        }))

        started = _payloads(self.store, self.run_id, panel.PANEL_STARTED)
        self.assertEqual(started, [{"member_count": 3, "run_id": self.run_id}])
        completed = _payloads(self.store, self.run_id, panel.PANEL_MEMBER_COMPLETED)
        self.assertEqual(len(completed), 3)
        member_keys = {
            "member_id", "perspective", "provider", "model", "ok", "tokens_in", "tokens_out",
            "cost_usd", "elapsed_sec", "preview", "output_path", "error",
        }
        for payload in completed:
            self.assertEqual(set(payload), member_keys)
        (synth,) = _payloads(self.store, self.run_id, panel.PANEL_SYNTHESIZED)
        self.assertEqual(set(synth), {
            "member_count", "succeeded_count", "provider", "model", "tokens_in", "tokens_out",
            "cost_usd", "elapsed_sec", "preview", "master_spec_path",
        })
        self.assertEqual((self.run_dir / "panel" / "ux.md").read_bytes(), GOOD_UX.encode("utf-8"))
        self.assertEqual((self.run_dir / "panel" / "visual.md").read_bytes(), b"a\r\nb")

    def test_trace_failure_never_fails_the_run(self) -> None:
        with patch.object(panel, "build_panel_trace", side_effect=RuntimeError("trace boom")):
            result = self._run(make_fake_invoke_provider({"ux": GOOD_UX, "synthesizer": "# Master Spec\n\nOk."}))

        self.assertEqual(result.master_spec_text, "# Master Spec\n\nOk.")
        self.assertTrue((self.run_dir / "panel" / "master_spec.md").is_file())
        self.assertEqual(len(_payloads(self.store, self.run_id, panel.PANEL_SYNTHESIZED)), 1)
        self.assertFalse((self.run_dir / "panel" / panel.TRACE_FILENAME).exists())
        self.assertEqual(_payloads(self.store, self.run_id, panel.PANEL_TRACE_RECORDED), [])

    def test_failed_specialist_in_trace(self) -> None:
        self._run(make_fake_invoke_provider({"ux": GOOD_UX, "visual": RuntimeError("down")}))
        trace = json.loads((self.run_dir / "panel" / panel.TRACE_FILENAME).read_text(encoding="utf-8"))
        by_id = {m["member_id"]: m for m in trace["members"]}

        self.assertIs(by_id["visual"]["ok"], False)
        self.assertIn("down", by_id["visual"]["error"])
        self.assertIs(by_id["visual"]["structured"], False)
        self.assertEqual(by_id["visual"]["report_file"], "")
        self.assertEqual(by_id["visual"]["proposals"], [])

        self.assertIs(by_id["ux"]["ok"], True)
        self.assertIs(by_id["ux"]["structured"], True)
        self.assertEqual(len(by_id["ux"]["proposals"]), 3)


class TestTraceResume(PanelEngineTestCase):
    def test_resume_reuses_trace_and_does_not_consult_again(self) -> None:
        run_id, status = self._execute("panel")
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)

        trace_path = self.repo / ".baton" / "runs" / run_id / "panel" / panel.TRACE_FILENAME
        self.assertTrue(trace_path.is_file())
        before_bytes = trace_path.read_bytes()
        before_mtime = trace_path.stat().st_mtime_ns
        self.assertEqual(self._kinds(run_id).count(panel.PANEL_TRACE_RECORDED), 1)

        self.calls.clear()
        self._resume(run_id)

        self.assertEqual(trace_path.read_bytes(), before_bytes)
        self.assertEqual(trace_path.stat().st_mtime_ns, before_mtime)
        self.assertEqual(self._kinds(run_id).count(panel.PANEL_TRACE_RECORDED), 1)
        self.assertFalse([role for role, _ in self.calls if role.startswith("panel_")])

    def test_resume_with_master_spec_only_writes_no_trace(self) -> None:
        run_id = self.store.create_run(repo_path=self.repo, rfc_path=self.rfc, mode="panel")
        panel_dir = self.repo / ".baton" / "runs" / run_id / "panel"
        panel_dir.mkdir(parents=True)
        (panel_dir / "master_spec.md").write_text("SAVED-SPEC from an earlier attempt", encoding="utf-8")

        self.assertEqual(self._resume(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertFalse((panel_dir / panel.TRACE_FILENAME).exists())
        self.assertEqual(self._kinds(run_id).count(panel.PANEL_TRACE_RECORDED), 0)

    def test_planner_input_form_unchanged(self) -> None:
        orig_invoke = self._fake_invoke

        async def synth_with_decisions(provider: Any, **kwargs: Any) -> Any:
            res = await orig_invoke(provider, **kwargs)
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "panel_synthesizer":
                res.stdout = f"{MASTER_SPEC}\n\n## Consultation Decisions\n[]"
            return res

        self._fake_invoke = synth_with_decisions  # type: ignore[method-assign]
        _, status = self._execute("panel")
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)

        planner_prompt = self._planner_prompts()[0]
        self.assertIn(f"# Panel Master Spec\n\n{MASTER_SPEC}", planner_prompt)
        self.assertNotIn("Consultation Decisions", planner_prompt)


class TestExistingReadersUnchanged(unittest.TestCase):
    def test_report_export_and_telemetry_ignore_trace_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch("vibebaton.credentials.default_credentials_path", return_value=tmp_path / "credentials.json"):
                with patch("vibebaton.db.time.time", side_effect=itertools.count(1000.0, 1.0)):
                    store, run_id, repo_path = _seed_panel_run(tmp_path)

                events = store.get_events(run_id, limit=-1)
                synth_idx = next(i for i, e in enumerate(events) if e["kind"] == "panel_synthesized")
                t_synth = float(events[synth_idx]["created_at"])
                t_next = float(events[synth_idx + 1]["created_at"])

                before_telemetry = compute_run_telemetry(store, run_id, now_ts=2000.0)
                before_en = generate_battle_report(store, run_id, lang="en")
                before_zh = generate_battle_report(store, run_id, lang="zh")
                before_case = export_sanitized_case(store, run_id)

                with patch("vibebaton.db.time.time", return_value=(t_synth + t_next) / 2.0):
                    store.log_event(
                        run_id,
                        panel.PANEL_TRACE_RECORDED,
                        actor="panel",
                        message="Panel trace recorded: 1 proposals, 0 decisions, 0 disagreements",
                        payload={
                            "trace_path": str(repo_path / ".baton" / "runs" / run_id / "panel" / panel.TRACE_FILENAME),
                            "proposal_count": 1,
                            "decision_count": 0,
                            "disagreement_count": 0,
                            "decisions_valid": True,
                        },
                    )

                after_telemetry = compute_run_telemetry(store, run_id, now_ts=2000.0)
                after_en = generate_battle_report(store, run_id, lang="en")
                after_zh = generate_battle_report(store, run_id, lang="zh")
                after_case = export_sanitized_case(store, run_id)

                self.assertEqual(after_telemetry, before_telemetry)
                self.assertEqual(after_en, before_en)
                self.assertEqual(after_zh, before_zh)
                self.assertEqual(after_case["trace"], before_case["trace"])
                self.assertEqual(after_case["meta"], before_case["meta"])
                self.assertEqual(after_case["graph"], before_case["graph"])

    def test_prompts_state_the_contract(self) -> None:
        spec_prompt = (_REPO_ROOT / "prompts" / "panel_specialist.md").read_text(encoding="utf-8")
        synth_prompt = (_REPO_ROOT / "prompts" / "panel_synthesizer.md").read_text(encoding="utf-8")

        for heading, _, _ in panel.REPORT_SECTIONS:
            self.assertIn(f"## {heading}", spec_prompt)
        for placeholder in ("{{repo_path}}", "{{perspective}}", "{{rfc}}"):
            self.assertIn(placeholder, spec_prompt)

        self.assertIn(panel.DECISIONS_HEADING, synth_prompt)
        for rule in panel.DECISION_RULES:
            self.assertIn(rule, synth_prompt)
        for placeholder in ("{{rfc}}", "{{reports}}", "{{arbitration_rules}}"):
            self.assertIn(placeholder, synth_prompt)

        self.assertNotIn("{{", panel._render(spec_prompt, {"repo_path": "/r", "perspective": "UX", "rfc": "RFC"}))
        self.assertNotIn("{{", panel._render(synth_prompt, {"rfc": "RFC", "reports": "R", "arbitration_rules": "- rule"}))


if __name__ == "__main__":
    unittest.main()
