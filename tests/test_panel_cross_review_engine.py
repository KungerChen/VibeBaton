"""Golden integration examples for confirmed cross-review dispatch and resume.

Work record 20261204-052712-m3-t3-cross-review-integration (2026-12-04 PST).
M3-T3 on baton/b2b3ff/m3-t3 at baseline a55da35 binds consent to the resolved
team, runs both expert rounds with isolated CLI access, and resumes from
per-round receipts. The Phase 8 fixture captures the pre-change prompts,
artifact bytes and events. Before integration the new pairing test observed
four calls for both teams. After integration it observes seven and six.

Windows verification completed 172 panel tests, 42 case-export tests and
five full-stack tests. Two existing skips cover Windows symlink privileges
and the absent live run database. The 24 limit and 21 recommendation tests
also passed. Tests used recording dispatchers and controlled CLI subprocesses.
Status is self-tested pending user acceptance. Review the whitelisted diff
against a55da35 for the implementation and rollback reference.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, FallbackTarget, PanelMemberConfig, PanelSettings, ProviderConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved
from vibebaton.panel import (
    PANEL_CROSS_REVIEW_COMPLETED, InvokeProvider, PanelPhaseError, PanelPhaseResult, panel_plan, run_panel_phase,
)
from vibebaton.panel_cross_review import build_confirmation_snapshot, canonical_model_key
from vibebaton.report import compute_run_limit_state, compute_run_telemetry
from vibebaton.schemas import RunStatus
from vibebaton.workflow_recommend import ReadinessSnapshot
from vibebaton.web_server import _catalog_models, _model_catalog_cache_path

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host, make_readiness_snapshot
from tests.test_panel_engine import PLAN, PanelEngineTestCase
from tests.test_panel_isolation import _COMMITTED, _FAKE_CLI, _TRACKED, _USER_EDIT, _snapshot
from tests.test_web_server import WebServerTestCase
from tests.lineage_fixtures import LineageFixture


FIXTURES = Path(__file__).with_name("fixtures") / "panel_cross_review"
RFC = "# RFC\n\nKeep drafts local.\n"
MASTER = "# Master Spec\n\nKeep drafts local.\n\n## Consultation Decisions\n[]\n"
RUN_ID = "run-example"


def _report(proposal: str) -> str:
    return f"## Findings\n- None\n\n## Recommendations\n- {proposal}\n\n## Risks & Open Questions\n- None\n"


def _result(text: str, *, status: str = "ok") -> CLIResult:
    return CLIResult(
        status=status, exit_code=0 if status == "ok" else 1, stdout=text, stderr="",
        duration_sec=0.25, command=["fake"], prompt_tokens=10, completion_tokens=5, cost_usd=0.01,
    )


def _fixture(path: str) -> str:
    return (FIXTURES / path).read_text(encoding="utf-8")


class RecordingDispatcher:
    def __init__(self, responses: dict[str, str | CLIResult]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> CLIResult:
        self.calls.append(kwargs)
        response = self.responses[kwargs["artifact_key"]]
        return response if isinstance(response, CLIResult) else _result(response)


def _settings(models: tuple[str, ...] = ("A", "B", "C")) -> PanelSettings:
    return PanelSettings(
        members=[
            PanelMemberConfig(f"seat_{index}", f"Perspective {index}", "http", model,
                              fallback=[FallbackTarget("alternate", model)])
            for index, model in enumerate(models, 1)
        ],
        synthesizer_provider="http", synthesizer_model="S",
    )


def _config() -> BatonConfig:
    return parse_config_dict({
        "providers": {"http": {"type": "http"}, "alternate": {"type": "http"}},
        "roles": {"tactical_planner": {"provider": "http", "model": "S",
                                       "fallback": [{"provider": "alternate", "model": "S"}]}},
    })


def _phase8_snapshot(root: Path, *, explicit_false: bool) -> dict[str, Any]:
    store = StateStore(root / "state.sqlite")
    store.create_run(root, root / "rfc.md", mode="panel", run_id=RUN_ID)
    run_dir = root / RUN_ID
    dispatch = RecordingDispatcher({
        "panel_seat_1": _report("Keep drafts local."),
        "panel_seat_2": _report("Record the offline decision — src/drafts.py"),
        "panel_synthesizer": MASTER,
    })
    settings = _settings(("A", "B"))
    if explicit_false:
        settings = replace(settings, cross_review=False)
    with patch("vibebaton.panel.time", SimpleNamespace(monotonic=lambda: 0.0)):
        asyncio.run(run_panel_phase(
            cfg=_config(), settings=settings, store=store, run_id=RUN_ID, repo_path=root,
            rfc_text=RFC, invoke_provider=dispatch, run_dir=run_dir,
        ))

    def portable(text: str) -> str:
        return text.replace(str(root), "<repo>").replace("\\", "/")

    calls = []
    for call in dispatch.calls:
        call = dict(call)
        call["cwd"] = portable(str(call["cwd"]))
        call["prompt"] = hashlib.sha256(portable(call["prompt"]).encode("utf-8")).hexdigest()
        call["fallback"] = [asdict(item) for item in call["fallback"]]
        calls.append(call)
    events = []
    for event in store.get_events(RUN_ID, limit=-1):
        if event["kind"].startswith("panel_"):
            payload = json.loads(event["payload_json"])
            for key in ("output_path", "master_spec_path", "trace_path"):
                if key in payload:
                    payload[key] = portable(payload[key])
            events.append({"kind": event["kind"], "actor": event["actor"],
                           "message": event["message"], "payload": payload})
    return {
        "calls": calls,
        "files": {path.relative_to(run_dir).as_posix(): path.read_bytes().decode("utf-8")
                  for path in run_dir.rglob("*") if path.is_file()},
        "events": events,
    }


class Phase8CompatibilityTest(unittest.TestCase):
    def test_cross_review_disabled_matches_phase8_calls_files_and_events(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        baseline = json.loads((FIXTURES / "phase8_baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(_phase8_snapshot(root, explicit_false=True), baseline)


class CrossReviewPhaseTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.root / "state.sqlite")
        self.cfg = _config()

    async def run_phase(
        self, settings: PanelSettings, rfc: str, dispatch: InvokeProvider, *, repo: Path | None = None,
    ) -> tuple[PanelPhaseResult, Path, dict[str, Any]]:
        repo = repo or self.root
        run_id = self.store.create_run(repo, repo / "rfc.md", mode="panel")
        run_dir = self.root / run_id
        phase = await run_panel_phase(
            cfg=self.cfg, settings=replace(settings, cross_review=True), store=self.store, run_id=run_id, repo_path=repo,
            rfc_text=rfc, invoke_provider=dispatch, run_dir=run_dir,
        )
        panel_dir = run_dir / "panel"
        trace = json.loads((panel_dir / "trace.json").read_text(encoding="utf-8"))
        return phase, panel_dir, trace

    async def test_confirmed_full_id_survives_different_default_catalog(self) -> None:
        custom = self.root / "custom" / "credentials.json"
        custom.parent.mkdir()
        base, full = "gemini-4-neon", "gemini-4-neon-high"
        _model_catalog_cache_path(custom).write_text(json.dumps({"models": [
            {"id": full, "label": full, "family": "gemini", "providers": ["gemini_http"], "rank": 50},
        ]}), encoding="utf-8")
        self.enterContext(patch("vibebaton.model_catalog.DEFAULT_CATALOG_CACHE_PATH", self.root / "empty.json"))
        self.cfg.providers["gemini_http"] = self.cfg.providers["http"]
        settings = _settings((base, full))
        settings.members = [replace(m, provider="gemini_http") for m in settings.members]
        models = _catalog_models(SimpleNamespace(credentials_path=custom))
        snapshot = build_confirmation_snapshot(settings, {"provider": "http", "model": "S"}, models)
        self.assertEqual(snapshot["planned_calls"], 5)
        dispatch = RecordingDispatcher({
            "panel_seat_1": _report("First."), "panel_seat_2": _report("Second."),
            "panel-cross-review-1": "[]", "panel-cross-review-2": "[]", "panel_synthesizer": MASTER,
        })
        await self.run_phase(replace(settings, cross_review_snapshot=snapshot), RFC, dispatch)
        self.assertEqual(len(dispatch.calls), snapshot["planned_calls"])
        self.assertCountEqual([c["model"] for c in dispatch.calls
                               if c["artifact_key"].startswith("panel-cross-review-")], [base, full])

    async def test_distinct_model_counts_and_parallel_reviewer_inputs(self) -> None:
        for models, expected_reviewers in ((('A', 'B', 'C'), ['A', 'B', 'C']), (('A', 'A@high', 'B'), ['A', 'B'])):
            with self.subTest(models=models):
                review_count = len(expected_reviewers)
                settings = _settings(models)
                responses = {f"panel_{m.id}": _report(f"Unique report from {m.id}.") for m in settings.members}
                responses.update({f"panel-cross-review-{i}": f"review-only-output-{i}" for i in range(1, review_count + 1)})
                responses["panel_synthesizer"] = MASTER
                dispatch = RecordingDispatcher(responses)
                all_reviewers_started = asyncio.Event()
                started: list[str] = []

                async def dispatch_in_parallel(**kwargs: Any) -> CLIResult:
                    key = kwargs["artifact_key"]
                    if key.startswith("panel-cross-review-"):
                        started.append(key)
                        if len(started) == review_count:
                            all_reviewers_started.set()
                        await asyncio.wait_for(all_reviewers_started.wait(), timeout=5)
                    return await dispatch(**kwargs)

                _, panel_dir, trace = await self.run_phase(settings, RFC, dispatch_in_parallel)
                run_id = panel_dir.parent.name
                self.store.update_run_status(run_id, RunStatus.COMPLETED)

                self.assertEqual(len(dispatch.calls), 4 + review_count)
                self.assertEqual([call["artifact_key"] for call in dispatch.calls[:3]], list(responses)[:3])
                reviews = sorted(dispatch.calls[3:-1], key=lambda call: call["artifact_key"])
                self.assertEqual([call["model"] for call in reviews], expected_reviewers)
                for call in reviews:
                    self.assertIn(RFC, call["prompt"])
                    self.assertNotIn("review-only-output-", call["prompt"])
                    for member in settings.members:
                        is_other_model = canonical_model_key(member.provider, member.model) != call["model"]
                        self.assertEqual(f"[{member.id}-R1]" in call["prompt"], is_other_model)
                self.assertTrue(all(call["fallback"] == [] for call in dispatch.calls[:-1]))
                self.assertEqual(dispatch.calls[-1]["artifact_key"], "panel_synthesizer")
                events = sorted(
                    (json.loads(e["payload_json"]) for e in self.store.get_events(run_id, limit=-1)
                     if e["kind"] == PANEL_CROSS_REVIEW_COMPLETED),
                    key=lambda event: event["index"],
                )
                self.assertEqual(len(events), review_count)
                for index, (event, call) in enumerate(zip(events, reviews), 1):
                    member = next(m for m in settings.members if m.model == call["model"])
                    self.assertEqual((event["run_id"], event["member_id"], event["model"], event["output_path"]),
                                     (run_id, member.id, member.model, str(panel_dir / "cross_reviews" / f"{index}.md")))
                self.assertEqual(trace["cross_review"], {"enabled": True})

    def sample(self, name: str, review: str, *, reviewer: str) -> tuple[PanelSettings, str, RecordingDispatcher]:
        report_files = sorted((FIXTURES / name / "reports").glob("*.md"))
        settings = _settings(tuple(chr(ord("A") + i) for i in range(len(report_files))))
        settings.members = [replace(member, id=path.stem) for member, path in zip(settings.members, report_files)]
        responses = {f"panel_{path.stem}": path.read_text(encoding="utf-8") for path in report_files}
        responses.update({f"panel-cross-review-{index}": review if member.id == reviewer else ""
                          for index, member in enumerate(settings.members, 1)})
        responses["panel_synthesizer"] = MASTER
        return settings, _fixture(f"{name}/rfc.md"), RecordingDispatcher(responses)

    async def test_mixed_reviews_only_supply_evidenced_items_to_the_single_synthesis(self) -> None:
        reason = "Zero disables the budget, so the proposal contradicts the RFC."
        valid = f'- CHALLENGE cache-R1: {reason}\n  RFC: "A zero invocation maximum disables the limit."\n'
        raw = "\n".join([valid, *(_fixture(f"invalid/{name}.md") for name in
                                   ("unknown_id", "self_review", "no_evidence", "malformed"))])
        settings, rfc, dispatch = self.sample("sample_3", raw, reviewer="store")
        _, _, trace = await self.run_phase(settings, rfc, dispatch)
        peer_reviews = [review for member in trace["members"] for proposal in member["proposals"]
                        for review in proposal.get("peer_reviews", [])]
        self.assertEqual(peer_reviews, [{
            "reviewer_member_id": "store", "reviewer_model": "B", "proposal_id": "cache-R1",
            "verdict": "challenge", "reason": reason,
            "evidence": [{"source": "rfc", "quote": "A zero invocation maximum disables the limit."}],
        }])
        diagnostics = trace["cross_review_diagnostics"]
        self.assertEqual([item["code"] for item in diagnostics],
                         ["unknown_proposal_id", "self_review", "missing_evidence", "malformed"])
        synthesis, = [call["prompt"] for call in dispatch.calls if call["artifact_key"] == "panel_synthesizer"]
        for member in trace["members"]:
            for proposal in member["proposals"]:
                self.assertIn(f"[{proposal['id']}]", synthesis)
                self.assertIn(proposal["text"], synthesis)
        self.assertIn('"proposal_id": "cache-R1"', synthesis)
        self.assertIn(reason, synthesis)
        for item in diagnostics:
            self.assertNotIn(item["text"].splitlines()[0], synthesis)
        for marker in ("missing-R1", "UNKNOWN_MARKER", "SELF_MARKER", "NO_EVIDENCE_MARKER", "MALFORMED_MARKER"):
            self.assertNotIn(marker, synthesis)

    async def test_http_evidence_samples_use_rfc_and_other_reports_only(self) -> None:
        (self.root / "src" / "vibebaton").mkdir(parents=True)
        (self.root / "src" / "vibebaton" / "config.py").write_text("repo-only sentinel", encoding="utf-8")
        for sample, reviewer, filename, source in (
            ("sample_1", "ops", "rfc_clause", "rfc"),
            ("sample_2", "worker", "report_conflict", "report"),
            ("sample_3", "store", "code_path_only", None),
        ):
            with self.subTest(sample=sample):
                raw = _fixture(f"http_evidence/{filename}.md")
                settings, rfc, dispatch = self.sample(sample, raw, reviewer=reviewer)
                _, panel_dir, trace = await self.run_phase(settings, rfc, dispatch)
                self.store.update_run_status(panel_dir.parent.name, RunStatus.COMPLETED)
                expected = json.loads(_fixture(f"{sample}/expected.json"))["contradictions"][0]
                reviews = [review for member in trace["members"] for proposal in member["proposals"]
                           for review in proposal.get("peer_reviews", [])]
                synthesis = dispatch.calls[-1]["prompt"]
                if source is not None:
                    review, = reviews
                    self.assertEqual((review["proposal_id"], review["verdict"]), (expected["proposal_id"], "challenge"))
                    self.assertEqual(review["evidence"], [{"source": source, "quote": q} for q in expected["contradicts"]])
                    self.assertIn(review["reason"], synthesis)
                    self.assertNotIn("cross_review_diagnostics", trace)
                else:
                    self.assertEqual(reviews, [])
                    diagnostic, = trace["cross_review_diagnostics"]
                    self.assertEqual((diagnostic["proposal_id"], diagnostic["code"]),
                                     (expected["proposal_id"], "code_content_unverified"))
                    self.assertNotIn("### Validated peer reviews", synthesis)
                    self.assertNotIn(raw.splitlines()[0].partition(": ")[2], synthesis)
                for call in dispatch.calls:
                    if call["artifact_key"].startswith("panel-cross-review-"):
                        self.assertNotIn("read_only_flags", call)
                        self.assertNotIn("repo-only sentinel", call["prompt"])

    async def test_isolation_setup_failure_skips_the_cli(self) -> None:
        self.cfg.providers["codex_sub"] = ProviderConfig("codex_sub", command=["codex", "exec"])
        settings = _settings(("A", "B"))
        settings.members[0] = replace(settings.members[0], provider="codex_sub")
        dispatch = RecordingDispatcher({"panel_seat_2": _report("Surviving report."), "panel_synthesizer": MASTER})
        phase, _, trace = await self.run_phase(settings, RFC, dispatch)
        self.assertEqual([call["artifact_key"] for call in dispatch.calls], ["panel_seat_2", "panel_synthesizer"])
        self.assertIn("Could not prepare panel worktree", phase.members[0].error)
        self.assertEqual(trace["cross_review"], {"enabled": True, "skipped_reason": "insufficient_models"})

    async def test_no_successful_specialists_records_the_skip_and_keeps_panel_failure(self) -> None:
        settings = replace(_settings(("A", "B")), cross_review=True)
        run_id = self.store.create_run(self.root, self.root / "rfc.md", mode="panel")
        run_dir = self.root / run_id
        dispatch = RecordingDispatcher({f"panel_{m.id}": _result("seat failed", status="error") for m in settings.members})
        with self.assertRaisesRegex(PanelPhaseError, "No panel specialist succeeded"):
            await run_panel_phase(
                cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
                rfc_text=RFC, invoke_provider=dispatch, run_dir=run_dir,
            )
        trace = json.loads((run_dir / "panel" / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["cross_review"], {"enabled": True, "skipped_reason": "insufficient_models"})
        self.assertEqual(len(dispatch.calls), 2)

    async def test_retry_after_all_specialists_failed_dispatches_fresh_instead_of_replaying_failures(self) -> None:
        settings = replace(_settings(("A", "B")), cross_review=True)
        run_id = self.store.create_run(self.root, self.root / "rfc.md", mode="panel")
        run_dir = self.root / run_id
        failing = RecordingDispatcher({f"panel_{m.id}": _result("seat failed", status="error") for m in settings.members})
        with self.assertRaisesRegex(PanelPhaseError, "No panel specialist succeeded"):
            await run_panel_phase(
                cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
                rfc_text=RFC, invoke_provider=failing, run_dir=run_dir,
            )
        self.assertEqual(len(failing.calls), 2)

        self.store.log_event(run_id, "failure_retried", actor="human", message="Retry after outage")
        recovered = RecordingDispatcher({
            "panel_seat_1": _report("Keep drafts local."),
            "panel_seat_2": _report("Validate offline cache."),
            "panel-cross-review-1": '- CHALLENGE seat_2-R1: Conflicts with RFC.\n  RFC: "Keep drafts local."\n',
            "panel-cross-review-2": "",
            "panel_synthesizer": MASTER,
        })
        phase = await run_panel_phase(
            cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
            rfc_text=RFC, invoke_provider=recovered, run_dir=run_dir,
        )
        self.assertEqual(phase.succeeded_count, 2)
        self.assertCountEqual(
            [c["artifact_key"] for c in recovered.calls],
            ["panel_seat_1", "panel_seat_2", "panel-cross-review-1", "panel-cross-review-2", "panel_synthesizer"],
        )
        self.assertIn("Keep drafts local.", phase.master_spec_text)
        self.assertTrue(Path(phase.master_spec_path).is_file())

    async def test_retry_after_partial_member_and_cross_review_failure_recovers_cleanly(self) -> None:
        settings = replace(_settings(("A", "B", "C")), cross_review=True)
        run_id = self.store.create_run(self.root, self.root / "rfc.md", mode="panel")
        run_dir = self.root / run_id
        first = RecordingDispatcher({
            "panel_seat_1": _report("Keep drafts local."),
            "panel_seat_2": _report("Validate offline cache."),
            "panel_seat_3": _result("seat 3 down", status="error"),
            "panel-cross-review-1": _result("review 1 down", status="error"),
            "panel-cross-review-2": "",
            "panel_synthesizer": _result("synth down", status="error"),
        })
        with self.assertRaisesRegex(PanelPhaseError, "Panel synthesizer"):
            await run_panel_phase(
                cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
                rfc_text=RFC, invoke_provider=first, run_dir=run_dir,
            )

        self.store.log_event(run_id, "failure_retried", actor="human", message="Retry after partial failure")
        review_reason = "Seat 3 proposal contradicts the local-only RFC clause."
        recovered = RecordingDispatcher({
            "panel_seat_1": _report("Keep drafts local."),
            "panel_seat_2": _report("Validate offline cache."),
            "panel_seat_3": _report("Sync drafts to remote cloud."),
            "panel-cross-review-1": f'- CHALLENGE seat_3-R1: {review_reason}\n  RFC: "Keep drafts local."\n',
            "panel-cross-review-2": "",
            "panel-cross-review-3": "",
            "panel_synthesizer": MASTER,
        })
        phase = await run_panel_phase(
            cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
            rfc_text=RFC, invoke_provider=recovered, run_dir=run_dir,
        )
        self.assertEqual(phase.succeeded_count, 3)
        self.assertCountEqual(
            [c["artifact_key"] for c in recovered.calls],
            [
                "panel_seat_1", "panel_seat_2", "panel_seat_3",
                "panel-cross-review-1", "panel-cross-review-2", "panel-cross-review-3",
                "panel_synthesizer",
            ],
        )
        synth_call = next(c for c in recovered.calls if c["artifact_key"] == "panel_synthesizer")
        self.assertIn(review_reason, synth_call["prompt"])

    async def test_same_round_resume_without_retry_reuses_settled_members_and_reviews(self) -> None:
        settings = replace(_settings(("A", "B", "C")), cross_review=True)
        run_id = self.store.create_run(self.root, self.root / "rfc.md", mode="panel")
        run_dir = self.root / run_id
        first = RecordingDispatcher({
            "panel_seat_1": _report("Keep drafts local."),
            "panel_seat_2": _report("Validate offline cache."),
            "panel_seat_3": _result("seat 3 down", status="error"),
            "panel-cross-review-1": _result("review 1 down", status="error"),
            "panel-cross-review-2": '- CHALLENGE seat_1-R1: Needs local check.\n  RFC: "Keep drafts local."\n',
            "panel_synthesizer": _result("synth paused", status="error"),
        })
        with self.assertRaisesRegex(PanelPhaseError, "Panel synthesizer"):
            await run_panel_phase(
                cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
                rfc_text=RFC, invoke_provider=first, run_dir=run_dir,
            )

        resumed = RecordingDispatcher({"panel_synthesizer": MASTER})
        phase = await run_panel_phase(
            cfg=self.cfg, settings=settings, store=self.store, run_id=run_id, repo_path=self.root,
            rfc_text=RFC, invoke_provider=resumed, run_dir=run_dir,
        )
        self.assertEqual(phase.succeeded_count, 2)
        self.assertEqual([c["artifact_key"] for c in resumed.calls], ["panel_synthesizer"])
        self.assertIn("Needs local check.", resumed.calls[0]["prompt"])

    async def test_cli_dirty_initial_and_review_outputs_are_discarded(self) -> None:
        fixture = self.enterContext(LineageFixture())
        fixture.git("config", "--local", "core.autocrlf", "false")
        fixture.add_commit(_TRACKED, _COMMITTED.decode(), "Add tracked source")
        (fixture.repo / _TRACKED).write_bytes(_USER_EDIT)
        (fixture.repo / "user-notes.txt").write_bytes(b"private user notes\n")
        script = fixture.root / "controlled_cli.py"
        script.write_text(_FAKE_CLI, encoding="utf-8")
        launches = fixture.root / "launches.txt"
        before = _snapshot(fixture.repo)
        self.cfg.providers["codex_sub"] = ProviderConfig("codex_sub", command=["codex", "exec", "-s", "workspace-write"])
        settings = _settings()
        for i in (0, 1):
            settings.members[i] = replace(settings.members[i], provider="codex_sub")
        statuses = {
            "panel_seat_1": "force",
            "panel_seat_2": "normal",
            "panel-cross-review-1": "untracked",
        }
        cwd_used: list[Path] = []

        async def controlled_cli(**kwargs: Any) -> CLIResult:
            key = kwargs["artifact_key"]
            if kwargs["provider"] == "http":
                return _result(MASTER if key == "panel_synthesizer" else _report("A clean HTTP report."))
            cwd = kwargs["cwd"]
            cwd_used.append(cwd)
            self.assertEqual(kwargs["read_only_flags"], ["--sandbox", "read-only"])
            self.assertEqual(kwargs["fallback"], [])
            self.assertEqual((cwd / _TRACKED).read_bytes(), _COMMITTED)
            self.assertFalse((cwd / _TRACKED).stat().st_mode & stat.S_IWUSR)
            action = statuses[key]
            if action != "normal" or getattr(os, "geteuid", lambda: -1)() != 0:
                result = subprocess.run(
                    [sys.executable, str(script), action, _TRACKED, str(launches)],
                    cwd=cwd, check=True, capture_output=True, text=True, timeout=10,
                )
                if action == "normal":
                    self.assertEqual(result.stdout.strip(), "overwrite refused")
            if action == "normal":
                self.assertIn(str(cwd), kwargs["prompt"])
                return _result(_report("A clean CLI report."))
            out = self.root / cwd.parent.name / "out" / f"{key}.json"
            out.parent.mkdir(exist_ok=True)
            out.write_text("dirty-cli-output", encoding="utf-8")
            return _result("dirty-cli-output")

        phase, panel_dir, trace = await self.run_phase(settings, RFC, controlled_cli, repo=fixture.repo)
        self.assertEqual(phase.members[0].error, "read_only_violation")
        self.assertFalse((panel_dir / "seat_1.md").exists())
        self.assertFalse((panel_dir / "cross_reviews" / "1.md").exists())
        self.assertEqual(list((panel_dir.parent / "out").iterdir()), [])
        self.assertTrue((panel_dir / "seat_2.md").is_file())
        events = [json.loads(e["payload_json"]) for e in self.store.get_events(panel_dir.parent.name, limit=-1)
                  if e["kind"] == PANEL_CROSS_REVIEW_COMPLETED]
        cli_event = next(event for event in events if event["member_id"] == "seat_2")
        self.assertEqual((cli_event["ok"], cli_event["error"], cli_event["output_path"]),
                         (False, "read_only_violation", ""))
        self.assertNotIn("dirty-cli-output", json.dumps(trace))
        self.assertEqual(len(cwd_used), 3)
        self.assertTrue(all(not cwd.exists() for cwd in cwd_used))
        self.assertEqual(_snapshot(fixture.repo), before)


class CrossReviewEngineTest(PanelEngineTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.config_path = self.engine.config_loader.path
        self.config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.config["providers"].update({
            "http": {"type": "http", "max_concurrency": 3},
            "alternate": {"type": "http"},
        })
        self.config["pricing"] = {"auto_sync": False}
        self.config["notifications"] = {"enabled": False}
        self.write_limits()
        self.dispatches: list[tuple[ProviderConfig, str, dict[str, Any]]] = []

    def write_limits(self, **limits: int | float) -> None:
        self.config["limits"] = limits
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.engine.config_loader.reload(force=True)

    def start(self, settings: PanelSettings) -> tuple[str, Path]:
        confirmed = build_confirmation_snapshot(settings, {"provider": "http", "model": "S"})
        settings = replace(settings, cross_review=True, cross_review_snapshot=confirmed)
        # Panel dispatch is real in this fixture, but its milestone completion is an AsyncMock.
        run_id = self.engine.create_run(self.rfc, mode="panel")
        fx.legacy_sample(self.store, run_id)
        self.store.log_event(run_id, "guided_launch_selection", payload={"panel": panel_plan(settings, "auto", None)})
        return run_id, self.repo / ".baton" / "runs" / run_id / "panel"

    def execute(
        self, run_id: str, responses: dict[str, str | CLIResult], *, resume: bool = False, pause_after: str | None = None,
    ) -> RunStatus:
        async def dispatch(provider: ProviderConfig, **kwargs: Any) -> CLIResult:
            key = kwargs["extra_env"]["VIBEBATON_ROLE"]
            self.dispatches.append((provider, key, kwargs))
            if key == pause_after:
                self.store.pause_run(run_id)
            response = responses.get(key, _report(f"Report from {key}."))
            return response if isinstance(response, CLIResult) else _result(response)

        with patch("vibebaton.engine.invoke_provider", side_effect=dispatch), \
                patch.object(OrchestrationEngine, "_execute_milestone", AsyncMock(return_value=True)):
            return asyncio.run(self.engine.resume_run(run_id) if resume else self.engine.execute_run(run_id))

    def test_rate_limited_seat_has_no_same_model_alternate_and_one_model_synthesizes(self) -> None:
        settings = _settings(("A", "A@high", "B"))
        settings.members[2] = replace(settings.members[2], provider="alternate", fallback=[FallbackTarget("http", "B")])
        run_id, panel_dir = self.start(settings)
        status = self.execute(run_id, {
            "panel_seat_3": _result("rejected seat output", status="rate_limited"),
            "panel_synthesizer": MASTER, "tactical_planner": json.dumps(PLAN),
        })
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual([(provider.name, key, call["model"]) for provider, key, call in self.dispatches[:4]], [
            ("http", "panel_seat_1", "A"), ("http", "panel_seat_2", "A"), ("alternate", "panel_seat_3", "B"),
            ("http", "panel_synthesizer", "S"),
        ])
        self.assertEqual(len(self.dispatches), 5)
        trace = json.loads((panel_dir / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual(trace["cross_review"], {"enabled": True, "skipped_reason": "insufficient_models"})
        self.assertFalse(trace["members"][2]["ok"])
        self.assertFalse((panel_dir / "cross_reviews").exists())
        self.assertNotIn("rejected seat output", self.dispatches[3][2]["prompt"])
        self.assertFalse((panel_dir / "seat_3.md").exists())
        self.assertEqual(compute_run_telemetry(self.store, run_id)["billing"]["total_calls"], 5)

    def test_cli_dispatch_uses_read_only_mode_and_resume_keeps_checkout_evidence(self) -> None:
        self.config["providers"]["codex_sub"]["command"] = [
            "codex", "exec", "-s", "workspace-write", "--full-auto",
            "--dangerously-bypass-approvals-and-sandbox", "--sandbox=danger-full-access", "-",
        ]
        self.write_limits(max_invocations=3)
        settings = _settings(("A", "B"))
        settings.members[0] = replace(settings.members[0], provider="codex_sub")
        (self.repo / "README.md").unlink()
        run_id, panel_dir = self.start(settings)
        reason = "The committed README uses another project name."
        responses = {
            "panel-cross-review-1": f'- CHALLENGE seat_2-R1: {reason}\n  REPO `README.md:1`: "# Demo"\n',
            "panel_synthesizer": MASTER, "tactical_planner": json.dumps(PLAN),
        }
        self.assertEqual(self.execute(run_id, responses), RunStatus.PAUSED)
        self.assertEqual(self.execute(run_id, responses, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        cli_calls = [(provider, role, call) for provider, role, call in self.dispatches if provider.name == "codex_sub"]
        self.assertEqual([role for _, role, _ in cli_calls], ["panel_seat_1", "panel-cross-review-1"])
        for (provider, _, call), round_name in zip(cli_calls, ("initial", "review")):
            self.assertEqual(provider.command, ["codex", "exec", "--sandbox", "read-only", "-"])
            self.assertEqual(call["cwd"], self.repo / ".baton" / "worktrees" / run_id / f"{round_name}-seat_1")
            self.assertFalse(call["cwd"].exists())
        self.assertEqual(self.engine.cfg.providers["codex_sub"].command, self.config["providers"]["codex_sub"]["command"])
        self.assertTrue((panel_dir / "seat_1.md").is_file())
        self.assertTrue((panel_dir / "cross_reviews" / "1.md").is_file())
        trace = json.loads((panel_dir / "trace.json").read_text(encoding="utf-8"))
        review, = trace["members"][1]["proposals"][0]["peer_reviews"]
        self.assertEqual(review["reason"], reason)
        self.assertIn(reason, self.dispatches[-2][2]["prompt"])
        self.assertFalse((self.repo / "README.md").exists())

    def test_manual_pause_reuses_completed_reviews_without_an_active_limit(self) -> None:
        run_id, _ = self.start(_settings())
        responses = {"panel_synthesizer": MASTER, "tactical_planner": json.dumps(PLAN)}
        self.assertEqual(self.execute(run_id, responses, pause_after="panel-cross-review-1"), RunStatus.PAUSED)
        self.assertEqual([key for _, key, _ in self.dispatches],
                         ["panel_seat_1", "panel_seat_2", "panel_seat_3", "panel-cross-review-1"])
        self.assertEqual(self.execute(run_id, responses, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual([key for _, key, _ in self.dispatches[4:]],
                         ["panel-cross-review-2", "panel-cross-review-3", "panel_synthesizer", "tactical_planner"])

    def test_limit_resume_reuses_both_rounds_and_meters_each_dispatch_once(self) -> None:
        self.write_limits(max_invocations=4)
        settings = _settings()
        settings.members[0] = replace(settings.members[0], id="cross_1")
        run_id, panel_dir = self.start(settings)
        initial_raw = _report("Keep drafts local.  ").replace("\n", "\r\n") + "\r\n"
        review_raw = ' \r\n- CHALLENGE seat_2-R1: Keep the drafts local.\r\n  RFC: "Build a calculator."\r\n\r\n'
        responses = {
            "panel_cross_1": initial_raw, "panel-cross-review-1": review_raw,
            "panel_synthesizer": MASTER, "tactical_planner": json.dumps(PLAN),
        }

        def saved_reports() -> dict[Path, tuple[bytes, int]]:
            return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in panel_dir.rglob("*.md")}

        self.assertEqual(self.execute(run_id, responses), RunStatus.PAUSED)
        self.assertEqual([key for _, key, _ in self.dispatches],
                         ["panel_cross_1", "panel_seat_2", "panel_seat_3", "panel-cross-review-1"])
        saved = saved_reports()
        self.assertEqual(saved[panel_dir / "cross_1.md"][0], initial_raw.encode("utf-8"))
        self.assertEqual(saved[panel_dir / "cross_reviews" / "1.md"][0], review_raw.encode("utf-8"))
        usage = compute_run_limit_state(self.store.get_events(run_id, limit=-1))["usage"]
        self.assertEqual((usage["invocations"], usage["model_duration_sec"], usage["reported_cost_usd"]), (4, 1.0, 0.04))

        self.write_limits(max_invocations=2)
        self.assertEqual(self.execute(run_id, responses, resume=True), RunStatus.PAUSED)
        self.assertEqual([key for _, key, _ in self.dispatches[4:]], ["panel-cross-review-2", "panel-cross-review-3"])
        reviews_finished = saved_reports()
        self.assertEqual({path: reviews_finished[path] for path in saved}, saved)
        self.assertEqual(len(reviews_finished), 6)

        self.assertEqual(self.execute(run_id, responses, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual([key for _, key, _ in self.dispatches[6:]], ["panel_synthesizer", "tactical_planner"])
        final_files = saved_reports()
        self.assertEqual({path: final_files[path] for path in reviews_finished}, reviews_finished)
        self.assertIn("Keep the drafts local.", self.dispatches[-2][2]["prompt"])

        events = self.store.get_events(run_id, limit=-1)
        kinds = Counter(event["kind"] for event in events)
        self.assertEqual(kinds["panel_started"], 1)
        self.assertEqual(kinds["panel_member_completed"], 3)
        self.assertEqual(kinds[PANEL_CROSS_REVIEW_COMPLETED], 3)
        self.assertEqual(kinds["panel_synthesized"], 1)
        roles = [key for _, key, _ in self.dispatches]
        self.assertEqual([json.loads(e["payload_json"])["artifact_key"] for e in events if e["kind"] == "role_invoked"],
                         [call["prompt_file"].stem for _, _, call in self.dispatches])
        completed = [json.loads(e["payload_json"]) for e in events if e["kind"] == "role_completed"]
        self.assertEqual([item["role"] for item in completed], roles)
        self.assertEqual(sum(item["duration_sec"] for item in completed), 2.0)
        billing = compute_run_telemetry(self.store, run_id)["billing"]
        self.assertEqual(billing["total_calls"], 8)
        self.assertEqual(billing["total_cost_usd"], 0.08)


class CrossReviewStartTest(WebServerTestCase):
    SYNTHESIZER = {"provider": "gemini_http", "model": "gemini-4-neon@medium"}
    PAYLOAD = {"mode": "panel", "rfc_markdown": RFC, "cross_review": True}

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def ready_team(self, *models: str) -> tuple[ReadinessSnapshot, PanelSettings]:
        settings = _settings(models)
        settings.members = [replace(member, provider="gemini_http") for member in settings.members]
        settings.synthesizer_provider = self.SYNTHESIZER["provider"]
        settings.synthesizer_model = self.SYNTHESIZER["model"]
        plan = panel_plan(settings, "auto", None)
        return ReadinessSnapshot(
            providers=make_readiness_snapshot(self.server.loader.current).providers,
            panelist_providers=("gemini_http",), synthesizer_provider="gemini_http",
            panel_members=tuple({key: member[key] for key in ("id", "perspective", "provider", "model")}
                                for member in plan["members"]),
            panel_plan=plan, catalog=tuple(ensure_resolved(list(BUNDLED_MODELS))),
        ), settings

    def test_invalid_lineups_and_missing_snapshot_cannot_spawn_the_daemon(self) -> None:
        for models, code in (
            (("A", "A@low", "A@high"), "ineligible"),
            (("A", "B", "C", "D"), "ineligible"),
            (("A", "B", "C"), "snapshot_missing"),
        ):
            with self.subTest(models=models):
                readiness, settings = self.ready_team(*models)
                with patch("vibebaton.web_server._CanvasRequestHandler._readiness", return_value=readiness):
                    status, _, body = self.send_json("/api/runs/start", self.PAYLOAD)
                self.assertEqual(status, 409, body)
                snapshot = build_confirmation_snapshot(settings, self.SYNTHESIZER) if code == "snapshot_missing" else None
                self.assertEqual(body, {"code": code, "snapshot": snapshot})
                self.assertEqual(self.spawn_calls, [])
        status, _, body = self.send_json("/api/runs/start", {**self.PAYLOAD, "mode": "overnight"})
        self.assertEqual((status, body), (409, {"code": "ineligible", "snapshot": None}))
        status, _, body = self.send_json("/api/runs/start", {**self.PAYLOAD, "cross_review": "true"})
        self.assertEqual((status, body["error"]), (400, "cross_review must be a boolean"))
        self.assertEqual(self.server.store.list_runs(), [])

    def test_auto_team_changes_require_new_confirmation_even_with_same_call_count(self) -> None:
        _, two = self.ready_team("A", "A", "B")
        abc, three = self.ready_team("A", "B", "C")
        abd, changed = self.ready_team("A", "B", "D")
        snapshots = [build_confirmation_snapshot(settings, self.SYNTHESIZER) for settings in (two, three, changed)]
        self.assertEqual([snapshot["planned_calls"] for snapshot in snapshots], [6, 7, 7])
        payload = {**self.PAYLOAD, "launch_request_id": "same-launch-after-reconfirmation"}
        calls: list[tuple[str, str, str, str | None]] = []

        async def provider_dispatch(provider: ProviderConfig, **kwargs: Any) -> CLIResult:
            key = kwargs["extra_env"]["VIBEBATON_ROLE"]
            calls.append((key, provider.name, kwargs["model"], kwargs["effort"]))
            return _result(MASTER if key == "panel_synthesizer" else _report(f"Report from {key}."))

        with patch("vibebaton.engine.invoke_provider", side_effect=provider_dispatch), \
                patch("vibebaton.web_server._CanvasRequestHandler._readiness", side_effect=[abc, abd, abd]):
            for prior, current in zip(snapshots, snapshots[1:]):
                status, _, body = self.send_json("/api/runs/start", {**payload, "cross_review_snapshot": prior})
                self.assertEqual((status, body), (409, {"code": "plan_changed", "snapshot": current}))
                self.assertEqual(self.spawn_calls, [])
                self.assertEqual(calls, [])
            self.assertEqual(self.server.store.list_runs(), [])
            status, _, body = self.send_json("/api/runs/start", {**payload, "cross_review_snapshot": snapshots[-1]})
            self.assertEqual(status, 201, body)
            run_id = body["run_id"]
            engine = OrchestrationEngine(self.repo, self.server.loader, self.server.store)
            asyncio.run(engine._ensure_panel_spec(run_id, RFC))

        self.assertEqual(len(self.spawn_calls), 1)
        panel = engine._guided_launch_selection(run_id)["panel"]
        self.assertTrue(panel["cross_review"])
        self.assertEqual(panel["cross_review_snapshot"], snapshots[-1])
        confirmed = [(seat["provider"], seat["model"], seat["effort"] or None) for seat in snapshots[-1]["seats"]]
        self.assertEqual([call[1:] for call in calls[:3]], confirmed)
        self.assertEqual([call[1:] for call in calls[3:6]], confirmed)
        self.assertEqual(calls[6:], [("panel_synthesizer", "gemini_http", "gemini-4-neon", "medium")])

    def test_custom_choices_are_validated_in_place_of_the_auto_team(self) -> None:
        readiness, auto = self.ready_team("gemini-4-carbon@high", "gemini-4-neon@medium", "gemini-4-carbon@low")
        custom = replace(auto, members=[replace(auto.members[0], model="gemini-4-neon@high"), *auto.members[1:]])
        expected = build_confirmation_snapshot(custom, self.SYNTHESIZER)
        handpicked = [{"id": member.id, "provider": member.provider, "model": member.model} for member in custom.members]
        same_model = [{**member, "model": "gemini-4-neon@high"} for member in handpicked]
        with patch("vibebaton.web_server._CanvasRequestHandler._readiness", return_value=readiness):
            status, _, body = self.send_json("/api/runs/start", {**self.PAYLOAD, "panelists": same_model})
            self.assertEqual((status, body), (409, {"code": "ineligible", "snapshot": None}))
            status, _, body = self.send_json("/api/runs/start", {**self.PAYLOAD, "panelists": handpicked})
            self.assertEqual((status, body), (409, {"code": "snapshot_missing", "snapshot": expected}))
            self.assertEqual(self.spawn_calls, [])
            status, _, body = self.send_json("/api/runs/start", {
                **self.PAYLOAD, "panelists": handpicked, "cross_review_snapshot": expected,
            })
        self.assertEqual(status, 201, body)
        events = self.server.store.get_events(body["run_id"], limit=-1)
        panel = next(json.loads(e["payload_json"])["panel"] for e in events if e["kind"] == "guided_launch_selection")
        self.assertEqual(panel["source"], "custom")
        self.assertEqual(panel["cross_review_snapshot"], expected)

    def test_both_blueprint_recommendations_publish_the_resolved_synthesizer(self) -> None:
        readiness, _ = self.ready_team("A", "B", "C")
        with patch("vibebaton.web_server._CanvasRequestHandler._readiness", return_value=readiness), \
                patch("vibebaton.web_server.brainstorm_turn", return_value={
                    "reply": "The blueprint is ready.", "rfc_markdown": RFC,
                    "blueprint": {"ready_to_launch": True}, "guide": {"checklist": [], "size": "large"},
                }):
            status, _, guided = self.send_json("/api/guided/recommend", {"rfc_markdown": RFC, "size": "large"})
            self.assertEqual(status, 200, guided)
            status, _, brainstorm = self.send_json("/api/brainstorm/chat", {"messages": [{"role": "user", "content": RFC}]})
            self.assertEqual(status, 200, brainstorm)
        for response in (guided, brainstorm):
            self.assertEqual(response["recommendation"]["mode"], "panel")
            self.assertEqual(response["recommendation"]["panel_synthesizer"], self.SYNTHESIZER)


if __name__ == "__main__":
    unittest.main()
