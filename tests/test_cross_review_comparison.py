"""Comparison record for cross-review on the three contradiction samples.

Work record 20261204-055247-m3-t4-cross-review-comparison (2026-12-04 PST).
M3-T4 on baton/b2b3ff/m3-t4 at baseline b321700 covers RFC 15's comparison.
The previous handoff timed out, and its drafts passed the baseline gate locally.
This revision keeps scripted challenges independent of the answer keys and
derives the reading from the same measurements as the table. The budget sample
cites the RFC for HTTP review.

The comparison gate passed with VIBEBATON_UPDATE_DOCS=1 and with the variable
unset. Cross-review contract and engine discovery passed 30 tests. An in-memory
change to one challenge and the fake token counts triggered the expected document
diff. Self-tested with fake dispatch, awaiting user acceptance. The task diff
against b321700 contains this test and docs/cross_review_comparison.md.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TypedDict

from vibebaton.cli_runner import CLIResult
from vibebaton.db import StateStore
from vibebaton.panel import run_panel_phase
from vibebaton.panel_cross_review import PeerReview

from tests.test_panel_cross_review_engine import (
    FIXTURES,
    MASTER,
    RecordingDispatcher,
    _config,
    _fixture,
    _settings,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = REPO_ROOT / "docs" / "cross_review_comparison.md"
DATE = "2026-12-04"
SAMPLE_3_HTTP_REVIEW = (
    "- CHALLENGE cache-R1: A zero limit leaves invocations available.\n"
    '  RFC: "A zero invocation maximum disables the limit."\n'
)
Mode = Literal["off", "on"]


class _Contradiction(TypedDict):
    proposal_id: str
    contradicts: list[str]


@dataclass(frozen=True)
class _Row:
    sample: str
    mode: Mode
    calls: int
    detected: int
    false_positives: int
    tokens: int


def _score(reviews: list[PeerReview], answers: list[_Contradiction]) -> tuple[int, int]:
    detected: set[int] = set()
    false_positives = 0
    for review in reviews:
        if review["verdict"] != "challenge":
            continue
        quotes = {evidence["quote"] for evidence in review["evidence"]}
        matched = {
            index
            for index, answer in enumerate(answers)
            if review["proposal_id"] == answer["proposal_id"]
            and quotes.issuperset(answer["contradicts"])
        }
        detected.update(matched)
        if not matched:
            false_positives += 1
    return len(detected), false_positives


def _render(rows: list[_Row], expected_count: int) -> str:
    table = [
        "| Sample | Mode | Calls | Detected | False positives | Tokens |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        table.append(
            f"| {row.sample} | {row.mode} | {row.calls} | {row.detected} | "
            f"{row.false_positives} | {row.tokens} |"
        )

    reading = []
    for mode in ("off", "on"):
        group = [row for row in rows if row.mode == mode]
        reading.append(
            f"With cross-review {mode}, the replay surfaced "
            f"{sum(row.detected for row in group)} of {expected_count} planted contradictions "
            f"and {sum(row.false_positives for row in group)} false positives "
            f"across {sum(row.calls for row in group)} calls and {sum(row.tokens for row in group)} tokens."
        )

    return "\n".join([
        "# Cross-review comparison",
        "",
        f"Recorded {DATE}.",
        "",
        "## Method",
        "",
        "`run_panel_phase` replays `sample_1` through `sample_3` from",
        "`tests/fixtures/panel_cross_review/` with the fake HTTP dispatcher from",
        "`tests/test_panel_cross_review_engine.py`. Both modes replay the same RFC,",
        "first-round reports and synthesis response. The enabled runs also replay",
        "one scripted challenge per sample. The budget sample cites its RFC's zero-limit clause.",
        "",
        "A contradiction counts once when a validated challenge in `panel/trace.json`",
        "matches the proposal ID and includes every evidence quote in an `expected.json`",
        "entry. Each validated challenge with no match counts as a false positive.",
        "Calls count dispatcher invocations. Tokens sum the fake prompt and completion",
        "counts across all calls, including synthesis.",
        "",
        *table,
        "",
        "## Reading",
        "",
        " ".join(reading),
        "",
    ])


class _UsageDispatcher(RecordingDispatcher):
    """Keep each fake result so the test can sum its usage record."""

    def __init__(self, responses: dict[str, str | CLIResult]) -> None:
        super().__init__(responses)
        self.results: list[CLIResult] = []

    async def __call__(self, **kwargs: Any) -> CLIResult:
        result = await super().__call__(**kwargs)
        self.results.append(result)
        return result


class CrossReviewComparisonTest(unittest.IsolatedAsyncioTestCase):
    async def _measure(
        self, sample: str, reviewer: str, review_text: str, answers: list[_Contradiction], *, mode: Mode,
    ) -> _Row:
        reports = sorted((FIXTURES / sample / "reports").glob("*.md"))
        settings = _settings(tuple(path.stem for path in reports))
        settings.members = [
            replace(member, id=path.stem) for member, path in zip(settings.members, reports, strict=True)
        ]
        responses: dict[str, str | CLIResult] = {
            f"panel_{path.stem}": path.read_text(encoding="utf-8") for path in reports
        }
        responses.update({
            f"panel-cross-review-{index}": review_text if member.id == reviewer else ""
            for index, member in enumerate(settings.members, 1)
        })
        responses["panel_synthesizer"] = MASTER
        dispatcher = _UsageDispatcher(responses)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            store = StateStore(root / "state.sqlite")
            run_id = store.create_run(root, root / "rfc.md", mode="panel")
            run_dir = root / run_id
            phase = await run_panel_phase(
                cfg=_config(), settings=replace(settings, cross_review=mode == "on"), store=store,
                run_id=run_id, repo_path=root, rfc_text=_fixture(f"{sample}/rfc.md"),
                invoke_provider=dispatcher, run_dir=run_dir,
            )
            self.assertEqual(phase.succeeded_count, len(reports), f"{sample} ({mode}) lost a first-round report")
            trace = json.loads((run_dir / "panel" / "trace.json").read_text(encoding="utf-8"))

        reviews: list[PeerReview] = [
            review
            for member in trace["members"]
            for proposal in member["proposals"]
            for review in proposal.get("peer_reviews", [])
        ]
        detected, false_positives = _score(reviews, answers)
        return _Row(
            sample=sample,
            mode=mode,
            calls=len(dispatcher.calls),
            detected=detected,
            false_positives=false_positives,
            tokens=sum(result.prompt_tokens + result.completion_tokens for result in dispatcher.results),
        )

    async def test_committed_document_matches_three_sample_comparison(self) -> None:
        rows: list[_Row] = []
        expected_count = 0
        for sample, reviewer, review_text in (
            ("sample_1", "ops", _fixture("http_evidence/rfc_clause.md")),
            ("sample_2", "worker", _fixture("http_evidence/report_conflict.md")),
            ("sample_3", "store", SAMPLE_3_HTTP_REVIEW),
        ):
            answers: list[_Contradiction] = json.loads(_fixture(f"{sample}/expected.json"))["contradictions"]
            expected_count += len(answers)
            for mode in ("off", "on"):
                rows.append(await self._measure(sample, reviewer, review_text, answers, mode=mode))

        rendered = _render(rows, expected_count)
        if os.environ.get("VIBEBATON_UPDATE_DOCS") == "1":
            DOC_PATH.write_text(rendered, encoding="utf-8", newline="\n")
            return

        self.maxDiff = None
        self.assertTrue(DOC_PATH.is_file(), f"Missing {DOC_PATH}. Run with VIBEBATON_UPDATE_DOCS=1.")
        self.assertMultiLineEqual(
            DOC_PATH.read_text(encoding="utf-8"), rendered,
            "docs/cross_review_comparison.md diverged. Rerun with VIBEBATON_UPDATE_DOCS=1 after review.",
        )


if __name__ == "__main__":
    unittest.main()
