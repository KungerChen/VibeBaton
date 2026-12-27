"""Phase 32 v1 task, milestone and review flows of ``OrchestrationEngine``, moved out of engine.py.

Project names are looked up on ``vibebaton.engine`` when called, so patches of
``vibebaton.engine.X`` still reach this code.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .review_parts import ReviewParts, SplitError, local_lineup
from .schemas import ReviewVerdict


@dataclass
class _Amendment(ReviewVerdict):
    changes_rfc: bool | None = None


class ReviewMixin:
    """Repair contract v1: task rounds, milestone integration and reviews."""

    @staticmethod
    def _task_regression(state: _engine.rr.NodeState) -> _engine.rr.RegressionProof | None:
        if not state.current_rounds or not state.current_reviews:
            return None
        review = state.current_reviews[-1].review
        explanations = {check.id: check.evidence for check in review.issue_checks}
        for issue in state.unresolved:
            proof = _engine.rr.RegressionProof(review.request.review_id, changed_path=issue.finding.file,
                                       violation=explanations.get(issue.id, review.escalate_reason))
            if proof.verified(state) and proof.causal_issue(state) == issue.id:
                return proof
        return None

    def _initial_candidate_review(
        self, state: _engine.rr.NodeState, spec: _engine.TaskSpec | _engine.MilestoneSpec, gates: _engine.evidence.GateEvidence,
        workdir: Path, max_chars: int, *, initial: bool = True,
    ) -> _engine.evidence.ReviewSample:
        candidate = state.candidate
        # The initial diff is delivery context, not a claimed repair delta.
        diff = _engine._run_git(workdir, ["diff", "--no-ext-diff", "--no-textconv", "--binary",
                                  candidate.base_sha, candidate.candidate_sha, "--"]).stdout
        artifacts = {"H1": diff or "No changes relative to " + candidate.base_sha}
        before = None
        if state.rounds and state.rounds[-1].output_candidate == candidate:
            before = state.rounds[-1].input_candidate
        elif state.cycle:  # within a cycle, only a merge with parallel work supersedes a candidate
            before = next((c for c in reversed(state.superseded_candidates) if c.cycle < state.cycle), None)
        if before and before.tree_sha != candidate.tree_sha:
            artifacts["H2"] = _engine._run_git(workdir, ["diff", "--no-ext-diff", "--no-textconv", "--binary",
                                                 before.candidate_sha, candidate.candidate_sha, "--"]).stdout
        tracked = set(_engine.git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", candidate.tree_sha]))
        milestone = isinstance(spec, _engine.MilestoneSpec)
        children = tuple(child for task in spec.tasks if
                         (child := self.store.get_repair_state(_engine.NodeKey(state.node.run_id, "task", task.id)))) if milestone else ()
        paths = set(_engine.git_ops.delivery_paths(workdir, candidate))
        for issue in _engine.rr._issue_index(state, children).values():
            paths.add(issue.finding.file)
            paths.update(p.path for p in issue.finding.related_paths)
        if not milestone and not paths:
            paths.update(spec.allowed_paths)
        for index, path in enumerate(sorted(paths & tracked), 1):
            artifacts[f"F{index}"] = json.dumps(dict(path=path, first_line=1, tree=candidate.tree_sha,
                code=_engine.git_ops.repair_source(workdir, candidate.tree_sha, path)), ensure_ascii=False)
        refs = []
        for key, content in artifacts.items():
            kind = "change" if key.startswith("H") else "file"
            digest = hashlib.sha256(content.encode()).hexdigest()
            refs.append(_engine.rr.EvidenceRef(key, kind, f"{candidate.tree_sha}/{kind}/{digest}"))
        material = _engine.rr.CandidateEvidence(candidate, (*refs, *gates.refs), gates.suite, {}, delta_present="H2" in artifacts)
        kind = "scene_core_review" if state.duty.scene_slot and not state.duty.original_role else "task"
        if milestone:
            selected = _engine.select_required_issues(state, material, {}, children)
            request = _engine.ReviewRequest(uuid.uuid4().hex, candidate, "milestone", selected.required_issue_ids,
                                    material.refs, no_commands=not spec.gate_commands)
        else:
            selected = _engine.select_required_issues(state, material, {})
            request = _engine.ReviewRequest(uuid.uuid4().hex, candidate, kind, selected.required_issue_ids,
                                    material.refs, selected.reused, no_commands=not spec.verify_cmd)
            if initial:
                started = replace(state, pending=_engine.Pending("review", request))
                _engine.git_ops.seal_candidate_ref(self.repo_path, candidate)
                self.store.commit_repair(state.node, started, operation_id="start/" + request.review_id,
                                         expected_revision=None, request_id=None)
        events = self.store.get_events(state.node.run_id, limit=-1)
        digest = next((_engine.evidence._payload(e).get("rfc_sha256") for e in events
                       if e["kind"] == "repair_started" and e["task_id"] == (None if milestone else spec.id)
                       and (not milestone or e["milestone_id"] == spec.id)), None)
        if not digest:
            raise _engine.SchemaValidationError("Missing review RFC snapshot")
        return _engine.evidence.ReviewSample(request, spec, digest, material, artifacts, max_chars, workdir=workdir)

    async def _recheck_merge(
        self, state: _engine.rr.NodeState, facts: _engine.rr.ProgressFacts, workdir: Path,
        candidate: _engine.rr.Candidate, mid: str, overrides: dict[str, str],
    ) -> tuple[_engine.rr.NodeState, _engine.rr.ProgressFacts, _engine.ReviewVerdict | None]:
        node, rid, spec = state.node, state.node.run_id, self._repair_plan(state.node)
        task = isinstance(spec, _engine.TaskSpec)
        self._check_repair_control(rid)
        gates = await self.validate_candidate(candidate, workdir)
        proposed, deferrals = replace(state, candidate=candidate, gate_suite=gates.suite), ([] if task else self.store.open_scope_deferrals(rid, mid))
        facts = replace(facts, candidate=candidate, gates=gates.suite)
        if not state.review_required:
            return proposed, facts, None
        sample = self._initial_candidate_review(proposed, spec, gates, workdir, 256_000, initial=False)
        request, role = sample.request, state.duty.reviewer(self.cfg.roles)
        if not self.store.commit_repair(node, _engine.rr.ReviewDispatch(request, gates.suite),
                                        expected_revision=state.revision, operation_id="queue/" + request.review_id, request_id=None):
            raise _engine.RepairStopped("merge_review_unavailable")
        if role is None or role in ("critical_executor", "bulk_worker", "tactical_planner"):
            queued = self.store.get_repair_state(node)
            self.store.commit_repair(node, _engine.ReviewFailure(request, "reviewer_unavailable", "", unavailable=True),
                                     expected_revision=queued.revision, request_id=request.review_id,
                                     operation_id="missing-seat/" + request.review_id)
            raise _engine._ReviewWaiting()
        manual = _engine.diagnosis.node_models(self.store.get_events(rid, limit=-1), node.node_kind, spec.id).review_model
        verdict = await self._run_review(
            run_id=rid, reviewer_role=role, target_id=spec.id, context_title=spec.title,
            acceptance_criteria=spec.acceptance_criteria if task else [], diff_text="", workdir=workdir,
            artifact_key="review_" + request.review_id, task_id=spec.id if task else None, milestone_id=mid,
            overrides={**overrides, role: manual} if manual else overrides,
            preferred=() if manual else state.duty.scene_slot, cfg=self.cfg, review_sample=sample,
            pending_scope_deferrals=deferrals)
        current = self.store.get_repair_state(node)
        if not current or not current.reviews or current.reviews[-1].review.request.review_id != request.review_id:
            raise _engine.RepairStopped("merge_recheck_failed")
        if verdict.verdict == _engine.VerdictKind.PLAN_AMENDMENT:
            self.effective_approval_policy(rid)
            self.store.open_decision(rid, "task_scope_amendment" if task else "milestone_amendment",
                                     mid, spec.id if task else None, candidate.candidate_sha,
                                     prompt=verdict.escalate_reason or verdict.summary)
            raise _engine._ReviewWaiting()
        if verdict.verdict != _engine.VerdictKind.PASS:
            raise _engine.RepairStopped("merge_candidate_rejected")
        sample.indexed_artifacts(self.store.get_events(rid, limit=-1), workdir=workdir)
        return current, facts, verdict

    async def _publish_candidate(
        self, state: _engine.rr.NodeState, facts: _engine.rr.ProgressFacts, path: _engine.rr.MergePath, workdir: Path,
        source: str, target: str, message: str, mid: str, overrides: dict[str, str],
        *, active: _engine.rr.NodeState | None = None,
    ) -> tuple[_engine.rr.NodeState, _engine.rr.ProgressFacts, _engine.git_ops.MergeFacts, _engine.ReviewVerdict | None]:
        """Called under the merge lock, held through the caller's completion transaction."""
        rid, original = state.node.run_id, state.candidate
        before = _engine.resolve_ref_sha(workdir, "refs/heads/" + target)
        if active and before != original.base_sha:
            raise _engine.RepairStopped("milestone_moved")
        rewrite, verdict, resolutions = None, None, []  # Only a resolver attempt represents a conflict.
        try:
            try:
                ready = _engine.prepare_candidate_merge(workdir, state, facts, path, source, target)
            except _engine.MergeConflictError:
                if active or not self.cfg.policies.auto_resolve_merge_conflicts:
                    raise
                await self._merge_with_conflict_resolution(
                    rid, source, target, message, gate_commands=None, scope_id=state.node.target_id,
                    source_sha=original.candidate_sha, isolate_at=before, on_resolution_attempt=resolutions.append)
                raise _engine.GitError("Resolution did not produce an isolated candidate")
        except _engine.git_ops.MergeRecheckRequired as exc:
            rewrite = exc

        checkout, original_source, merged = workdir, None, False
        try:
            if rewrite:
                # A scope deferral was accepted for this exact candidate. An approval lets the merged one be reviewed.
                if active or (state.current_reviews and state.current_reviews[-1].review.deferred_items
                              and not (state.approval and self.store.read_approval(state.approval))):
                    raise _engine.MergeConflictError(source, target, [], reason=str(rewrite))
                sha = rewrite.candidate_sha
                if sha == before:
                    raise _engine.MergeConflictError(source, target, [], reason="Resolution dropped the entire delivery")
                if _engine._run_git(workdir, ["show", "-s", "--format=%P", sha]).stdout.strip() != before:
                    raise _engine.GitError("Resolution base changed")
                candidate = replace(original, candidate_id=uuid.uuid4().hex, base_sha=before, candidate_sha=sha,
                                    tree_sha=_engine._run_git(workdir, ["rev-parse", sha + "^{tree}"]).stdout.strip())
                if not set(_engine.git_ops.delivery_paths(workdir, candidate)) <= set(_engine.git_ops.delivery_paths(workdir, original)):
                    raise _engine.MergeConflictError(source, target, [], reason="Resolution exceeded delivery paths")
                original_source, source = ("refs/heads/" + source, original.candidate_sha), rewrite.branch
                isolated = self._worktree_root() / ("recheck-" + candidate.candidate_id)
                _engine.git_ops.create_worktree(self.repo_path, isolated, None, sha)
                checkout = isolated
                _engine._run_git(checkout, ["switch", "--no-guess", source])
                _engine.git_ops.seal_candidate_ref(self.repo_path, candidate)
                try:
                    state, facts, verdict = await self._recheck_merge(state, facts, checkout, candidate, mid, overrides)
                except _engine.RepairGateFailed as exc:
                    if not resolutions or exc.suite.environment_error:
                        raise
                    conflict = _engine.MergeConflictError(original_source[0].removeprefix("refs/heads/"), target,
                                                  resolutions[0], reason="gate rejected resolution")
                    self.store.log_event(rid, "merge_conflict_failed", message=str(conflict),
                                         payload={"conflicted_files": conflict.conflicted_files, "reason": conflict.reason})
                    raise conflict from exc
                if _engine.git_ops.check_sealed_candidate(workdir, original) != original_source[0]:
                    raise _engine.GitError("Original checkout changed during recheck")
                ready = _engine.prepare_candidate_merge(checkout, state, facts, path, source, target)
            intent = ready.merge_intent
            if intent.target_before != before or (active and intent.expected_tree != original.tree_sha):
                raise _engine.RepairStopped("merge_target_moved")
            self._check_repair_control(rid, settling=path == _engine.rr.MergePath.INTERNAL and "merge")
            if path == _engine.rr.MergePath.TASK and not state.review_required:
                _engine.git_ops.seal_candidate_ref(self.repo_path, state.candidate)
            else:
                _engine.git_ops.check_candidate_ref(self.repo_path, state.candidate)
            recorded = self.store.record_merge_intent(state, facts, intent, active=active)
            proof = _engine.git_ops.merge_branch_into(checkout, source, target, message, self._worktree_root(),
                                                      source_sha=intent.source_sha, intent=intent, original_source=original_source)
            if not proof or _engine.git_ops.read_merge_facts(checkout, intent) != proof:
                raise _engine.GitError("Missing merge receipt")
            _engine.rr.require_completion(ready, facts, intent=intent, result_sha=proof.result_sha, target_sha=proof.target_sha, target_tree=proof.target_tree)
            if resolutions:
                self.store.log_event(rid, "merge_conflict_resolved", message=f"Resolved merge conflict in {state.node.target_id}",
                                     payload={"conflicted_files": resolutions[0], "attempts": len(resolutions)})
            merged = True
            return recorded, facts, proof, verdict
        finally:
            if rewrite:
                # Keep baton/recheck/<sha> until complete_task/complete_milestone verifies intent.source_ref, or while persisted state references it.
                drop = None
                if not merged:
                    ref = "refs/heads/" + rewrite.branch
                    states = (self.store.get_repair_state(state.node), self.store.pending_task_merge(state.node) if state.node.node_kind == "task" else None)
                    row = self.store.get_task(rid, state.node.target_id) if state.node.node_kind == "task" else None
                    if not (any(s and (s.candidate.candidate_sha == rewrite.candidate_sha or (s.merge_intent and s.merge_intent.source_ref == ref)) for s in states) or (row and row.get("branch_name") == rewrite.branch)):
                        drop = rewrite.branch
                if checkout != workdir:
                    _engine.git_ops.remove_worktree(self.repo_path, checkout, branch_name=drop, expected_branch=source, allow_detached=True, force=True, worktree_settings=self.cfg.worktree)
                elif drop:
                    _engine._run_git(self.repo_path, ["branch", "-D", drop], check=False)

    def _cleanup_recheck_branch(self, intent: _engine.rr.MergeIntent, *, keep: str = "") -> None:
        if intent.source_ref.startswith("refs/heads/baton/recheck/") and intent.source_ref != "refs/heads/" + keep:
            _engine._run_git(self.repo_path, ["branch", "-D", intent.source_ref.removeprefix("refs/heads/")], check=False)

    def _open_retry_cycle(self, state: _engine.rr.NodeState, cycle: int, *,
                          handback: _engine.rr.Candidate | None = None) -> _engine.rr.NodeState:
        """Only a stored, targeted retry may rebind an unchanged sealed candidate. It ends any unfinished call."""
        if cycle == state.cycle:
            return state
        node = state.node
        events = self.store.get_events(node.run_id, limit=-1)
        if _engine.rr.node_cycle(events, node) != cycle or cycle <= state.cycle or state.merge_intent:
            raise _engine.RepairStopped("unsettled_retry")
        state = self._settle_retried_repair(state)
        _engine.git_ops.check_candidate_ref(self.repo_path, state.candidate)
        scope = _engine.rr.RetryScope.from_event(next(e for e in events if e["id"] == cycle))
        current = handback or replace(state.candidate, cycle=cycle, candidate_id=uuid.uuid4().hex)
        _engine.git_ops.seal_candidate_ref(self.repo_path, current)
        if not state.review_required:  # such a task has no ledger
            return replace(state, cycle=cycle, candidate=current, gate_suite=None)
        opened = self.store.commit_repair(
            node, _engine.rr.CycleOpening(scope, current), operation_id="open-cycle/" + str(cycle),
            expected_revision=state.revision, request_id=state.pending.request.review_id if state.pending else None)
        if not opened or opened.cycle != cycle or opened.candidate != current:
            raise _engine.RepairStopped("stale_retry_cycle")
        return opened

    @staticmethod
    def _accepted_pass(state: _engine.rr.NodeState) -> bool:
        return bool(not state.pending and not state.unresolved and state.reviews
                    and state.reviews[-1].effective_verdict == _engine.VerdictKind.PASS
                    and state.reviews[-1].review.request.candidate == state.candidate
                    and state.reviews[-1].gate_suite == state.gate_suite)

    def _recovered_review(
        self, state: _engine.rr.NodeState, spec: _engine.TaskSpec | _engine.MilestoneSpec, workdir: Path,
        *, unavailable: str = "",
    ) -> tuple[_engine.evidence.ReviewSample, _engine.evidence.GateEvidence] | None:
        """Rebuild only an unclaimed review. The sealed input, receipts and evidence must all agree."""
        node, candidate = state.node, state.candidate
        events = self.store.get_events(node.run_id, limit=-1)
        accepted = self._accepted_pass(state)
        request = state.reviews[-1].review.request if accepted else state.pending.request if state.pending else None
        if request and not accepted:
            # Only a completed transport failure (or an explicitly approved login) can change seats.
            completed = {c["call_id"] for c in self._review_history(request)
                         if c.get("login_approved") or c.get("status") in ("error", "timeout", "stalled", "rate_limited")}
            if any(e["kind"] == "role_invoked" and (p := _engine.evidence._payload(e)).get("review_id") == request.review_id
                   and p.get("correction", 0) == request.correction and p.get("call_id") not in completed for e in events):
                if unavailable:
                    raise _engine.RepairStopped(unavailable)
                return None
        milestone = isinstance(spec, _engine.MilestoneSpec)
        commands = tuple(spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else [])
        if state.gate_suite:
            suite_id = state.gate_suite.gate_suite_id
        elif commands:
            # The repair and receipt are stored together, just before the review is queued.
            ids = set(_engine.evidence.live_gate_suites(candidate, events))
            if len(ids) != 1 or not all(ids) or request:
                raise _engine.RepairStopped("missing_or_ambiguous_gate_suite")
            suite_id = ids.pop()
        else:
            suite_id = uuid.uuid4().hex  # No commands, receipts or suite are created.
        gates = _engine.evidence.index_gate_suite(_engine.rr.ValidationRound(candidate, suite_id, commands), events, workdir=workdir)
        if request and gates.suite != state.gate_suite:
            raise _engine.RepairStopped("review_gate_changed")
        last = state.rounds[-1] if state.rounds else None
        if last and last.output_candidate == candidate and last.issue_ids:
            _engine.git_ops.check_candidate_ref(self.repo_path, last.input_candidate)
            baseline = _engine.rr.RepairBaseline(last.input_candidate, last.round)
            key = "repair/" + candidate.candidate_id
            sealed = [p for e in events if e["kind"] == "repair_scope_checked"
                      and (p := _engine.evidence._payload(e)).get("candidate") == asdict(candidate)
                      and p.get("result") == "pending_review"]
            if (len(sealed) != 1 or sealed[0].get("evidence_key") != key or last.receipt_key != key
                    or sealed[0].get("baseline") != asdict(baseline)):
                raise _engine.RepairStopped("missing_sealed_repair")
            receipt, _ = self._read_repair_receipt(sealed[0], baseline)
            delta = _engine.git_ops.collect_repair_delta(workdir, baseline, candidate)
            children = tuple(child for t in spec.tasks if
                             (child := self.store.get_repair_state(_engine.NodeKey(node.run_id, "task", t.id)))) if milestone else ()
            material, artifacts = self._repair_review_data(state, delta, receipt, gates, workdir, children)
            selection = _engine.select_required_issues(state, material, {}, children)
            rebuilt = _engine.ReviewRequest(uuid.uuid4().hex, candidate, node.node_kind, selection.required_issue_ids,
                                    material.refs, selection.reused, no_commands=not commands)
            hashes = {_engine.evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
            if len(hashes) != 1 or not all(hashes):
                raise _engine.RepairStopped("missing_review_snapshot")
            approvals, limitations = self._repair_review_notes(state, children, events, last.input_candidate)
            sample = _engine.evidence.ReviewSample(rebuilt, spec, hashes.pop(), material, artifacts, 256_000, workdir=workdir,
                                           approvals=approvals, known_limitations=limitations)
        else:
            sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000, initial=False)
        if request:
            kind = request.review_kind if request.review_kind == "task_scope_review" else sample.request.review_kind
            if request != replace(sample.request, review_id=request.review_id, correction=request.correction,
                                  review_kind=kind):
                raise _engine.RepairStopped("review_material_changed")
            sample = replace(sample, request=request)
        sample.indexed_artifacts(events)
        return sample, gates

    async def _restart_v1_task(
        self, node: _engine.NodeKey, spec: _engine.TaskSpec, milestone_id: str, branch: str, worktree_dir: Path,
        start_time: float, *, plan: _engine.PlanDAG, milestone_branch: str, overrides: dict[str, str], actor: str,
        allowed_paths: list[str],
    ) -> bool:
        """Continue a recorded task after a restart, a limit resume or an approval. Never dispatch twice.

        Reconcile a proven merge, resume a stored rejection or rebuild a sealed review.
        Uncertain or already dispatched calls retain their checkout, ledger and evidence.
        """
        view = self.store.read_recovery(node)
        state = view.state or self.store.pending_task_merge(node)
        if not state:
            raise _engine.RepairStopped("missing_task_recovery")
        state = self._drop_lost_merge(state, view.cycle)
        point = _engine.rr.recovery_point(state)
        facts = dict(recovery_point=point.value, cycle=state.cycle, candidate_id=state.candidate.candidate_id)

        def stop(reason: str, **extra: Any) -> bool:
            self.store.log_event(node.run_id, "repair_stopped", task_id=spec.id, milestone_id=milestone_id,
                                 payload=dict(reason=reason, **facts, **extra))
            task = self.store.get_task(node.run_id, spec.id)
            if (task["status"] in (_engine.TaskStatus.RUNNING, _engine.TaskStatus.REVIEWING, _engine.TaskStatus.GATE_CHECKING)
                    and self.store.get_run(node.run_id)["status"] != _engine.RunStatus.PAUSED
                    and not self.store.list_open_decisions(node.run_id)):
                self.store.update_task(node.run_id, spec.id, status=_engine.TaskStatus.FAILED, last_error=reason)
            return False

        try:
            ref = _engine.git_ops.check_candidate_ref(self.repo_path, state.candidate)
        except _engine.git_ops.CandidateRefError as exc:
            return stop("candidate_ref_" + exc.reason, candidate_ref=exc.ref)
        if intent := state.merge_intent:
            if worktree_dir.exists() and not _engine.git_ops.candidate_checkout_owned(
                    self.repo_path, worktree_dir, branch, _engine.registered_candidates(state)):
                return stop("unowned_checkout", candidate_ref=ref)
            async with self._merge_lock:
                try:
                    proof = _engine.git_ops.read_merge_facts(self.repo_path, intent)
                except _engine.GitError as exc:
                    return stop("merge_unknown", error=str(exc)[:300])
                # The same observations record_merge_intent accepted for this unchanged ledger.
                last = next((r for r in reversed(state.current_rounds) if r.billing_status == "charged"), None)
                progress = _engine.rr.ProgressFacts(state.candidate, (spec.verify_cmd,) if spec.verify_cmd else (),
                                            state.gate_suite, (), (),
                                            last.output_candidate if last and last.issue_ids else None)
                task = self.store.get_task(node.run_id, spec.id)
                try:
                    self.store.complete_task(
                        node.run_id, milestone_id, spec.id, actor=task["current_role"] or "engine",
                        message=f"Task {spec.id} merge reconciled after restart",
                        duration_sec=time.monotonic() - start_time, self_heals=task["self_heal_count"],
                        rejects=state.valid_rejects, escalated=_engine.rr.ReviewSource.TAKEOVER in state.duty.sources,
                        summary=state.reviews[-1].review.summary if state.reviews else "",
                        commit_sha=proof.result_sha, merge_base_sha=intent.target_before,
                        verified_state=state, facts=progress,
                    )
                except _engine.SchemaValidationError as exc:
                    return stop("merge_unverified", error=str(exc)[:300])
            self._cleanup_recheck_branch(intent, keep=branch)
            return True
        heal = None
        cooldown = []
        candidate = state.candidate
        if view.point == _engine.rr.RecoveryPoint.DISPATCH_REGISTERED and not view.cycle_pending:
            events = [e for e in self.store.get_events(node.run_id, limit=-1) if e["task_id"] == spec.id]
            history = [e for e in events if e["kind"] in ("role_invoked", "gate_receipt", "repair_scope_checked")]
            item = _engine.rr.registered_dispatch(state)
            cooldown = self._paused_repair_calls(state, item, events, history)
            row = _engine.evidence._payload(history[-1]) if history else {}
            if row.get("heal_revision") == state.revision:
                baseline = _engine.rr.RepairBaseline(item.input_candidate, item.round)
                gate = _engine.evidence._payload(history[-2]) if len(history) > 1 else {}
                if (row.get("result") != "gate_failed" or row.get("environment_error")
                        or row.get("baseline") != asdict(baseline) or row.get("issue_ids") != list(item.issue_ids)
                        or gate.get("candidate") != row.get("candidate") or gate.get("passed") is not False
                        or gate.get("command") != spec.verify_cmd or row["candidate"]["node"] != asdict(node)):
                    return stop("missing_failed_gate")
                candidate = _engine.rr.Candidate(**{**row["candidate"], "node": node})
                heal = row, baseline
        owned = (candidate,) if heal else _engine.registered_candidates(state)
        if not _engine.git_ops.candidate_checkout_owned(self.repo_path, worktree_dir, branch, owned):
            return stop("unowned_checkout", candidate_ref=ref)
        if view.point == _engine.rr.RecoveryPoint.DISPATCH_REGISTERED and not (heal or cooldown or view.cycle_pending):
            if not self.store.void_unstarted_task(state):
                return stop("dispatch_unconfirmed", candidate_ref=ref)
            view = self.store.read_recovery(node)
            state = view.state
        if any(d["task_id"] == spec.id for d in self.store.list_open_decisions(node.run_id)):
            return stop("pending_task_decision", candidate_ref=ref)
        holds = lambda folder: folder.exists() and _engine.resolve_ref_sha(folder, "HEAD") == candidate.candidate_sha
        if worktree_dir.exists() and not holds(worktree_dir):  # parallel work was merged in; its receipts name that checkout
            row = self.store.get_task(node.run_id, spec.id)  # the merged code may have been repaired since
            branch, worktree_dir = row["branch_name"], Path(row["worktree_path"])
            if not holds(worktree_dir):
                branch = "baton/recheck/" + candidate.candidate_sha
                worktree_dir = self._worktree_root() / ("recheck-" + candidate.candidate_id)
        if not worktree_dir.exists():
            _engine.git_ops.restore_candidate_checkout(self.repo_path, worktree_dir, branch, candidate, self.cfg.worktree)
        elif _engine.git_ops.check_sealed_candidate(worktree_dir, candidate) != "refs/heads/" + branch:
            return stop("existing_candidate", candidate_ref=ref)
        self.store.update_task(node.run_id, spec.id, branch_name=branch, worktree_path=str(worktree_dir))
        if view.cycle != state.cycle:
            state = self._open_retry_cycle(state, view.cycle)
            view = self.store.read_recovery(node)
        finish = dict(spec=spec, workdir=worktree_dir, branch=branch, milestone_id=milestone_id,
                      target=milestone_branch, overrides=overrides, actor=actor, summary="",
                      start_time=start_time, plan=plan, allowed_paths=allowed_paths)
        if heal or cooldown:
            origin = replace(state, rounds=state.rounds[:-1], repairs_used=state.repairs_used - 1)
            scope = self.repair_scope(origin, worktree_dir, grants=self.store.repair_grants(node))
            if (isinstance(scope, _engine.rr.ScopeRequest) or scope.allowed_files != item.allowed_files
                    or item.issue_ids != tuple(i.id for i in state.unresolved)):
                return stop("changed_repair_scope")
            attempts, reason = (), "verified_cooldown"
            if heal:
                row, baseline = heal
                receipt, raw = self._read_repair_receipt(row, baseline)
                delta = _engine.git_ops.collect_repair_delta(worktree_dir, baseline, candidate)
                if not _engine.rr.check_repair_delta(scope, delta, receipt).ok:
                    return stop("changed_repair_scope")
                attempts = tuple(_engine.rr.RepairAttempt(**a) for a in row["attempts"])
                reason = json.loads(raw)["reason"]
            attempts += tuple(cooldown)
            if [a.attempt for a in attempts] != list(range(1, len(attempts) + 1)):
                return stop("dispatch_unconfirmed")
            sample = await self._repair_v1_task_round(node, worktree_dir, milestone_id, 256_000,
                                                       resumed=(candidate, attempts, reason), quota=bool(cooldown))
            return bool(sample) and await self._finish_v1_task(state, None, **finish, resume=sample)
        if view.point == _engine.rr.RecoveryPoint.REJECT_STORED:
            # The rejection, its count and the tried targets are stored; only the repair is missing.
            return await self._finish_v1_task(state, None, **finish)
        if (self._accepted_pass(state)
                or view.point in (_engine.rr.RecoveryPoint.AWAITING_REVIEW, _engine.rr.RecoveryPoint.CANDIDATE_SEALED)):
            recovered = self._recovered_review(state, spec, worktree_dir)
            if recovered:
                sample, gates = recovered
                if not state.pending and not self._accepted_pass(state) and not self.store.commit_repair(
                    node, _engine.rr.ReviewDispatch(sample.request, gates.suite), operation_id="queue/" + sample.request.review_id,
                    expected_revision=state.revision, request_id=None,
                ):
                    return stop("stale_review_dispatch")
                return await self._finish_v1_task(state, gates, **finish, resume=sample)
        if (state.cycle or not state.review_required) and not (state.pending or state.current_rounds or state.current_reviews):
            return await self._review_retried_task(state, finish)
        return stop("existing_candidate", candidate_ref=ref)

    async def _verify_handoff_task(
        self, spec: _engine.TaskSpec, obligation: dict, candidate: _engine.rr.Candidate, workdir: Path,
    ) -> _engine.evidence.GateEvidence:
        """Use the normal candidate-bound gate path. It creates its own isolated checkout."""
        if candidate.candidate_sha != obligation["handoff_sha"]:
            raise _engine.RepairStopped("handoff_commit_missing")
        try:
            return await self.validate_candidate(candidate, workdir)
        except _engine.RepairGateFailed as exc:
            if exc.suite.environment_error:
                raise
            zero = any(_engine.evidence.receipt_payload("task", spec.id, r).get("zero_tests") for r in exc.suite.results)
            raise _engine.RepairStopped("zero_tests" if zero else "gate_failed") from exc
        except (_engine.SchemaValidationError, _engine.GitError) as exc:
            raise _engine.RepairStopped("gate_changed") from exc

    def _queue_returned_review(
        self, prior: _engine.rr.NodeState, candidate: _engine.rr.Candidate, spec: _engine.TaskSpec, workdir: Path,
        gates: _engine.evidence.GateEvidence,
    ) -> tuple[_engine.rr.NodeState, _engine.evidence.ReviewSample]:
        """Keep all earlier issues and review duty when accepting a verified replacement candidate."""
        state = self._open_retry_cycle(prior, candidate.cycle, handback=candidate)
        sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000, initial=False)
        updated = self.store.commit_repair(
            state.node, _engine.rr.ReviewDispatch(sample.request, gates.suite), operation_id="queue/" + sample.request.review_id,
            expected_revision=state.revision, request_id=None)
        if not updated:
            raise _engine.RepairStopped("stale_handoff_review")
        return updated, sample

    async def _repair_v1_task_round(
        self, node: _engine.NodeKey, workdir: Path, milestone_id: str, max_chars: int, *, resumed=None, quota=False,
    ) -> _engine.evidence.ReviewSample | None:
        """Repair the stored rejection and queue its review. None means a path request now waits."""
        rid = node.run_id
        self._check_repair_control(rid)
        state = self.store.get_repair_state(node)
        if not resumed and state.repairs_used >= state.repair_limit:
            await self._stop_repair_budget(state, node.target_id, milestone_id)
        self.store.update_task(rid, node.target_id, status=_engine.TaskStatus.RUNNING)
        repaired = await self.run_scoped_repair(node, workdir, max_chars=max_chars,
                                                regression=self._task_regression(state), _resumed_heal=resumed, _quota_resume=quota)
        if isinstance(repaired, _engine.rr.ScopeRequest):
            self.store.request_repair_paths(repaired, milestone_id)
            return None
        sealed = self.store.get_repair_state(node)
        if not self.store.commit_repair(
            node, _engine.rr.ReviewDispatch(repaired.request, repaired.evidence.gate_suite),
            operation_id="queue/" + repaired.request.review_id, expected_revision=sealed.revision, request_id=None,
        ):
            raise _engine.RepairStopped("stale_review_dispatch")
        return repaired

    async def _finish_v1_task(
        self, state: _engine.rr.NodeState, gates: _engine.evidence.GateEvidence, spec: _engine.TaskSpec, workdir: Path,
        branch: str, milestone_id: str, target: str, overrides: dict[str, str],
        actor: str, summary: str, start_time: float, plan: _engine.PlanDAG, allowed_paths: list[str],
        resume: _engine.evidence.ReviewSample | None = None,
    ) -> bool:
        """Review, repair and merge a task candidate.

        ``resume`` continues a stored ledger instead of starting one: the pending review's rebuilt
        sample, or ``state`` itself with ``gates=None`` when a stored rejection still awaits its repair.
        """
        node = state.node
        rid = node.run_id
        max_chars = 256_000
        scope_policy = None
        attempted_scope = False
        sample = resume
        if resume is None and gates is None:
            sample = await self._repair_v1_task_round(node, workdir, milestone_id, max_chars)
            if sample is None:
                return False
        elif resume is None and state.review_required:
            sample = self._initial_candidate_review(state, spec, gates, workdir, max_chars)
        accepted = resume is not None and self._accepted_pass(state)
        if resume and resume.request.review_kind == "task_scope_review" and not accepted:
            attempted_scope = True
            scope_policy = self.store.effective_approval_policy_snapshot(rid)
            if not scope_policy or not any(
                    e["kind"] == "task_scope_review_requested" and e["task_id"] == spec.id
                    and (p := _engine.evidence._payload(e)).get("policy_event_id") == scope_policy.event_id
                    and p.get("candidate") == asdict(state.candidate) for e in self.store.get_events(rid, limit=-1)):
                raise _engine.RepairStopped("stale_scope_review")
        while sample and not accepted:
            self._check_repair_control(rid)
            state = self.store.get_repair_state(node)
            duty = state.duty
            cfg = self.cfg
            role = duty.reviewer(cfg.roles)
            if role is None:
                self.store.commit_repair(node, _engine.ReviewFailure(sample.request, "reviewer_unavailable", "",
                                                             unavailable=True),
                                         expected_revision=state.revision, request_id=sample.request.review_id,
                                         operation_id="missing-seat/" + sample.request.review_id)
                return False
            self.store.update_task(rid, spec.id, status=_engine.TaskStatus.REVIEWING)
            manual = _engine.diagnosis.node_models(self.store.get_events(rid, limit=-1), "task", spec.id).review_model
            verdict = await self._run_review(
                run_id=rid, reviewer_role=role, target_id=spec.id, context_title=spec.title,
                acceptance_criteria=spec.acceptance_criteria, diff_text="", workdir=workdir,
                artifact_key="review_" + sample.request.review_id, task_id=spec.id, milestone_id=milestone_id,
                overrides={**overrides, role: manual} if manual else overrides,
                preferred=() if manual else duty.scene_slot, cfg=cfg, review_sample=sample,
                policy_scope_note=_engine.build_policy_scope_note(scope_policy) if scope_policy else None,
                human_approval=self._latest_approval(rid, task_id=spec.id) if state.approval else None,
                allowed_paths=allowed_paths,
            )
            state = self.store.get_repair_state(node)
            if not state.reviews or state.reviews[-1].review.request.review_id != sample.request.review_id:
                raise _engine.RepairStopped("missing_review_result")
            if verdict.verdict == _engine.VerdictKind.PLAN_AMENDMENT:
                self.effective_approval_policy(rid)
                policy = self.store.effective_approval_policy_snapshot(rid)
                if (not attempted_scope and policy and "task_scope_amendment" not in policy.policy.gates
                        and allowed_paths and _engine.is_leaf_task(plan, milestone_id, spec.id)
                        and any(m.id == milestone_id and any(c.strip() for c in m.gate_commands)
                                for m in plan.milestones)
                        and _engine._scope_candidate_unchanged(workdir, branch, state.candidate.candidate_sha, target,
                                                      allowed_paths)):
                    attempted_scope = True
                    scope_policy = policy
                    request = replace(sample.request, review_id=uuid.uuid4().hex,
                                      review_kind="task_scope_review", correction=0)
                    if not self.store.commit_repair(
                        node, _engine.rr.ReviewDispatch(request, state.gate_suite), expected_revision=state.revision,
                        request_id=sample.request.review_id, operation_id="scope/" + request.review_id,
                    ):
                        raise _engine.RepairStopped("stale_scope_review")
                    sample = replace(sample, request=request)
                    self.store.log_event(
                        rid, "task_scope_review_requested", task_id=spec.id, milestone_id=milestone_id,
                        payload=dict(source="policy", policy_event_id=policy.event_id, review_id=request.review_id,
                                     candidate=asdict(state.candidate)))
                    continue
                self.store.open_decision(rid, "task_scope_amendment", milestone_id, spec.id,
                                         state.candidate.candidate_sha, prompt=verdict.escalate_reason or verdict.summary)
                return False
            if verdict.verdict == _engine.VerdictKind.PASS:
                if scope_policy and (not state.reviews[-1].review.deferred_items
                                     or self.store.effective_approval_policy_snapshot(rid) != scope_policy):
                    self.store.open_decision(rid, "task_scope_amendment", milestone_id, spec.id,
                                             state.candidate.candidate_sha, prompt="Scope deferral needs confirmation")
                    return False
                break
            scope_policy = None
            sample = await self._repair_v1_task_round(node, workdir, milestone_id, max_chars)
            if sample is None:
                return False

        async with self._merge_lock:
            # A task without a review has no v1 review ledger to recover its writer from.
            if self._park_unreviewed_sibling(state, milestone_id):
                raise _engine.RunLimitPause()
            self._check_repair_control(rid)
            candidate = state.candidate
            commands = (spec.verify_cmd,) if spec.verify_cmd else ()
            events = self.store.get_events(rid, limit=-1)
            if any(d["task_id"] == spec.id for d in self.store.list_open_decisions(rid)):
                raise _engine.RepairStopped("pending_task_decision")
            verified_source = _engine.evidence.check_gate_candidate(candidate, workdir) if sample and state.gate_suite and sample.evidence.candidate == candidate else None
            if sample:
                sample.indexed_artifacts(events, workdir=workdir, _verified_source=verified_source)
            elif self.store.get_repair_state(node):
                raise _engine.RepairStopped("unexpected_task_state")
            if state.gate_suite:
                gates = _engine.evidence.index_gate_suite(_engine.rr.ValidationRound(
                    candidate, state.gate_suite.gate_suite_id, commands), events, workdir=workdir, _verified_source=verified_source)
            facts = _engine.rr.ProgressFacts(candidate, commands, gates.suite if gates is not None else None, (), (),
                                     candidate if sample and sample.evidence.delta_present else None)
            obligation = _engine.handoff_verification(events, spec.id)
            if obligation and candidate.candidate_sha == obligation["handoff_sha"]:
                _engine.git_ops.check_sealed_candidate(workdir, candidate)
                if not self.store.complete_handoff_verification(
                        rid, spec.id, handoff_sha=candidate.candidate_sha, verify_cmd=spec.verify_cmd,
                        duration_sec=time.monotonic() - start_time, verified_state=state):
                    raise _engine.RepairStopped("stale_handoff_verification")
                return True
            try:
                ready, facts, proof, _ = await self._publish_candidate(
                    state, facts, _engine.rr.MergePath.TASK, workdir, branch, target, f"feat({spec.id}): {spec.title}", milestone_id, overrides)
            except _engine.RunLimitPause:
                self._park_unreviewed_sibling(state, milestone_id)
                raise
            intent, task = ready.merge_intent, self.store.get_task(rid, spec.id)
            self.store.complete_task(
                rid, milestone_id, spec.id, actor=task["current_role"] or actor,
                message=f"Task {spec.id} merged into {target}", duration_sec=time.monotonic() - start_time,
                self_heals=task["self_heal_count"], rejects=state.valid_rejects,
                escalated=_engine.rr.ReviewSource.TAKEOVER in state.duty.sources,
                summary=state.reviews[-1].review.summary if state.reviews and (state.rounds or accepted) else summary,
                commit_sha=proof.result_sha, merge_base_sha=intent.target_before, verified_state=ready, facts=facts,
            )
            self._cleanup_recheck_branch(intent, keep=branch)
            return True

    def _retired_gate_checkout(self, candidate: _engine.rr.Candidate, start: dict, events: list[dict]) -> bool:
        """A live or ambiguous command is never replaced. Do not delete a crash survivor."""
        key = start["gate_suite_id"]
        old = self._worktree_root() / ("gate-" + key)
        if not os.path.lexists(old):
            return True
        owner = start.get("execution_owner")
        if (not isinstance(owner, str) or not re.fullmatch(r"pid:[1-9]\d*:\d+:" + key, owner)
                or _engine._is_lock_token_alive(owner) or old.absolute() != old.resolve()):
            return False
        _engine.git_ops.require_repair_worktree(self.repo_path, old)
        attachment, common, _ = _engine.git_ops._check_sealed_candidate_checkout(old, candidate)
        if attachment != "HEAD" or _engine.evidence._checkout_digest(common, old, attachment) != start.get("checkout"):
            return False
        claimed = finished = False
        for event in events:
            if event["kind"] not in ("gate_command_claimed", "gate_commands_finished"):
                continue
            data = _engine.evidence._payload(event)
            if data.get("gate_suite_id") != key:
                continue
            if (data.get("execution_owner") != owner or data.get("candidate") != asdict(candidate)
                    or event["milestone_id"] != candidate.node.target_id or event["task_id"] or finished):
                return False
            if event["kind"] == "gate_commands_finished":
                if not claimed or data.get("passed") is not True:
                    return False
                finished = True
            elif data.get("index") == start.get("index"):
                claimed = True
        return not claimed or finished

    async def _recover_milestone_merge(
        self, state: _engine.rr.NodeState, spec: _engine.MilestoneSpec, branch: str, dev: str,
    ) -> _engine.rr.NodeState | tuple[_engine.rr.Candidate, tuple[_engine.rr.RepairAttempt, ...], str, bool] | None:
        """Return the reconciled state, a verified heal to resume outside the lock, or None after delivery."""
        node = state.node
        rid = node.run_id
        intent = state.merge_intent
        events = self.store.get_events(rid, limit=-1)
        workdir, source = self._milestone_checkout(rid, spec.id, state.cycle, events)
        ids = tuple(d["deferral_id"] for d in self.store.open_scope_deferrals(rid, spec.id))
        item = _engine.rr.registered_dispatch(state)
        applied = None
        if intent is None:
            if not item:
                return state
            if self.store.void_unstarted_milestone(state):
                return self.store.get_repair_state(node)
            history = [e for e in events if e["milestone_id"] == spec.id and not e["task_id"]
                       and e["kind"] in ("role_invoked", "gate_receipt", "repair_scope_checked")]
            cooldown = self._paused_repair_calls(state, item, events, history)
            if cooldown and cooldown[0].attempt == 1:
                candidate = item.input_candidate
                if (state.candidate != candidate or state.cycle != _engine.rr.node_cycle(events, node)
                        or item.issue_ids and tuple(i.id for i in state.unresolved) != item.issue_ids
                        or _engine.resolve_ref_sha(self.repo_path, "refs/heads/" + branch) != candidate.candidate_sha
                        or _engine.resolve_ref_sha(self.repo_path, "refs/heads/" + dev) != candidate.base_sha
                        or [a.attempt for a in cooldown] != list(range(1, len(cooldown) + 1))):
                    raise _engine.RepairStopped("stale_milestone_dispatch")
                _engine.git_ops.restore_candidate_checkout(self.repo_path, workdir, source, candidate, self.cfg.worktree)
                return candidate, tuple(cooldown), "verified_cooldown", True
            # A scoped output stays registered between internal integration and gate sealing.
            last = next((e for e in reversed(events) if e["milestone_id"] == spec.id and not e["task_id"]
                         and e["kind"] == "milestone_fix_applied"), None)
            if not last or not item.issue_ids:
                raise _engine.RepairStopped("unconfirmed_milestone_dispatch")
            applied = _engine.evidence._payload(last)
            data = dict(applied.get("intent") or {})
            if not data or not applied.get("scoped"):
                raise _engine.RepairStopped("missing_internal_receipt")
            data["candidate"] = _engine.rr.Candidate(**{**data["candidate"], "node": node})
            intent = _engine.rr.MergeIntent(**{**data, "path": _engine.rr.MergePath.INTERNAL})
            if applied["intent"] != asdict(intent):
                raise _engine.RepairStopped("changed_internal_receipt")
        self._check_repair_control(rid)
        _engine.git_ops.check_candidate_ref(self.repo_path, intent.candidate)
        proof, _ = self.store.read_recorded_merge(self.repo_path, intent)
        if not proof:
            if not workdir.exists():
                _engine.git_ops.restore_candidate_checkout(self.repo_path, workdir, source, intent.candidate, self.cfg.worktree)
            proof = _engine.git_ops.merge_branch_into(workdir, source, branch, f"fix({spec.id}): integrate repair",
                                                      self._worktree_root(), source_sha=intent.source_sha, intent=intent)
        if intent.path == _engine.rr.MergePath.DELIVERY:
            if (intent.target_ref != "refs/heads/" + dev or not self._accepted_pass(state)
                    or intent.candidate != state.candidate):
                raise _engine.RepairStopped("stale_delivery")
            if workdir.exists() and not any(_engine.git_ops.candidate_checkout_owned(
                    self.repo_path, workdir, name, (state.candidate,)) for name in (source, branch)):
                raise _engine.RepairStopped("unowned_delivery_checkout")
            facts = _engine.rr.ProgressFacts(state.candidate, tuple(spec.gate_commands), state.gate_suite, (), ids,
                                     state.candidate)
            self.store.complete_milestone(
                rid, spec.id, review=_engine.compatibility_projection(state), reviewer=state.reviews[-1].review.reviewer,
                message=f"Reconciled Git delivery of {spec.id}", deferral_ids=ids,
                milestone_commit_sha=state.candidate.candidate_sha, verified_state=state, facts=facts)
            self._cleanup_recheck_branch(intent)
            return None
        if (intent.path != _engine.rr.MergePath.INTERNAL or intent.source_ref != "refs/heads/" + source
                or intent.target_ref != "refs/heads/" + branch or intent.expected_tree != intent.candidate.tree_sha):
            raise _engine.RepairStopped("wrong_internal_merge")
        integrated = self._integrated_candidate(state, intent, proof.result_sha)
        if applied and applied["integrated_candidate"] != asdict(integrated):
            raise _engine.RepairStopped("changed_internal_candidate")
        if applied:
            _engine.git_ops.check_candidate_ref(self.repo_path, integrated)
        else:
            _engine.git_ops.seal_candidate_ref(self.repo_path, integrated)
        if not _engine.git_ops.candidate_checkout_owned(self.repo_path, workdir, source, (intent.candidate, integrated)):
            raise _engine.RepairStopped("unowned_integration_checkout")
        if _engine.resolve_ref_sha(self.repo_path, intent.source_ref) == intent.source_sha:
            _engine._run_git(self.repo_path, ["update-ref", intent.source_ref, proof.result_sha, intent.source_sha])
        _engine.git_ops.restore_candidate_checkout(self.repo_path, workdir, source, integrated, self.cfg.worktree)
        scoped = bool(item and item.issue_ids)
        preview = replace(state, merge_intent=None)
        if scoped:
            rows = [p for e in events if e["kind"] == "repair_scope_checked" and e["milestone_id"] == spec.id
                    and (p := _engine.evidence._payload(e)).get("result") == "integration_ready"
                    and p.get("source_sha") == intent.source_sha and p.get("source_tree") == intent.expected_tree
                    and p.get("baseline") == asdict(_engine.rr.RepairBaseline(item.input_candidate, item.round))]
            if len(rows) != 1:
                raise _engine.RepairStopped("missing_integration_input")
            row = rows[0]
            receipt, raw = self._read_repair_receipt(row, _engine.rr.RepairBaseline(item.input_candidate, item.round))
            delta = _engine.git_ops.collect_repair_delta(workdir, receipt.baseline, integrated)
            staged = replace(item, attempts=tuple(_engine.rr.RepairAttempt(**a) for a in row["attempts"]),
                             output_candidate=intent.candidate, receipt_key=row["evidence_key"],
                             changed_paths=tuple(p for f in delta.files for p in f.paths))
        if not applied:
            if item:
                preview = _engine.rr.apply_round(preview, staged if scoped else replace(item, output_candidate=intent.candidate))
            else:
                preview = replace(preview, candidate=intent.candidate, gate_suite=None)
            facts = _engine.rr.ProgressFacts(intent.candidate, (), None, (), ids, intent.candidate if scoped else None)
            state = self.store.finish_internal_merge(state, integrated, scoped=scoped, facts=facts,
                                                     preview=_engine.rr.prepare_merge(preview, facts, intent))
        if not scoped or state.cycle != _engine.rr.node_cycle(events, node):
            return self._settle_retried_repair(state) if scoped else state
        if applied:
            subsequent = [e for e in events if e["id"] > last["id"] and e["milestone_id"] == spec.id and not e["task_id"]]
            dispatches = [_engine.evidence._payload(e) for e in subsequent if e["kind"] == "role_invoked"]
            failure = next((_engine.evidence._payload(e) for e in reversed(subsequent) if e["kind"] == "repair_scope_checked"
                            and _engine.evidence._payload(e).get("result") == "gate_failed"), None)
            if dispatches or failure:
                charge = next((p for p in reversed(dispatches) if p.get("self_heal")), None)
                if ((dispatches and not charge) or any(p.get("purpose") != "milestone_repair" or p.get("round") != item.round
                        or p.get("candidate_id") != item.input_candidate.candidate_id or p.get("cycle") != state.cycle
                        for p in dispatches)):
                    raise _engine.RepairStopped("unconfirmed_milestone_dispatch")
                receipts = [_engine.evidence._payload(e) for e in subsequent if e["kind"] == "gate_receipt"
                            and _engine.evidence._payload(e).get("candidate") == asdict(integrated)]
                if (not receipts or receipts[-1].get("passed") is not False or not failure
                        or failure.get("candidate") != asdict(integrated) or failure.get("environment_error")
                        or failure.get("baseline") != asdict(receipt.baseline)):
                    raise _engine.RepairStopped("missing_failed_gate")
                if not dispatches:
                    # The integrated write settled before the next heal could reserve an attempt.
                    suites = _engine.evidence.live_gate_suites(integrated, subsequent)
                    if (list(suites) != [receipts[-1].get("gate_suite_id")] or state.repairs_used >= state.repair_limit
                            or state.cycle != _engine.rr.node_cycle(events, node) or failure["issue_ids"] != list(item.issue_ids)
                            or self._read_repair_receipt(failure, receipt.baseline)[0] != receipt):
                        raise _engine.RepairStopped("unconfirmed_milestone_heal")
                    validation = _engine.rr.ValidationRound(integrated, next(iter(suites)), tuple(spec.gate_commands))
                    for index, result in enumerate(receipts, 1):
                        expected = _engine.evidence._gate_metadata(validation, index)
                        if result.get("receipt_id") != f"G{index}" or not expected.items() <= result.items():
                            raise _engine.RepairStopped("changed_failed_gate")
                    origin = replace(state, rounds=state.rounds[:-1], repairs_used=state.repairs_used - 1)
                    scope = self.repair_scope(origin, workdir, grants=self.store.repair_grants(node))
                    if (isinstance(scope, _engine.rr.ScopeRequest) or scope.allowed_files != item.allowed_files
                            or not _engine.rr.check_repair_delta(scope, delta, receipt).ok):
                        raise _engine.RepairStopped("changed_repair_scope")
                    return integrated, staged.attempts, json.dumps(receipts, ensure_ascii=False), False
                if cooldown and len(cooldown) == len(dispatches):
                    attempts = staged.attempts + tuple(cooldown)
                    if [a.attempt for a in attempts] != list(range(1, len(attempts) + 1)):
                        raise _engine.RepairStopped("unconfirmed_milestone_heal")
                    return integrated, attempts, json.dumps(receipts, ensure_ascii=False), True
                if (charge["call_id"] not in self._voided_heal_calls(events, node)
                        and not self.store.void_repair_heal(state, charge["call_id"])):
                    raise _engine.RepairStopped("unconfirmed_milestone_heal")
                attempts = staged.attempts + tuple(
                    _engine.rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                    for p in dispatches)
                return integrated, attempts, json.dumps(receipts, ensure_ascii=False), False
        suites = _engine.evidence.live_gate_suites(integrated, events)
        gates = None
        if suites:
            if len(suites) != 1:
                raise _engine.RepairStopped("ambiguous_integration_gate")
            key, start = next(iter(suites.items()))
            validation = _engine.rr.ValidationRound(integrated, key, tuple(spec.gate_commands))
            try:
                gates = _engine.evidence.index_gate_suite(validation, events, workdir=workdir, require_receipts=bool(ids))
            except _engine.evidence.IncompleteGateSuite:
                # Never append to an abandoned validation or combine receipts across rounds.
                if (not re.fullmatch(r"[0-9a-f]{32}", key)
                        or not self._retired_gate_checkout(integrated, start, events)
                        or start.get("source") != _engine.evidence.check_gate_candidate(integrated, workdir)
                        or self.store.get_repair_state(node) != state):
                    raise _engine.RepairStopped("unconfirmed_gate_interruption")
                self._check_repair_control(rid)
                self.store.log_event(rid, "gate_round_interrupted", milestone_id=spec.id,
                                     payload=dict(candidate=asdict(integrated), gate_suite_id=key))
        if gates is None:
            gates = await self.validate_candidate(integrated, workdir, require_receipts=bool(ids))
        children = tuple(child for t in spec.tasks if
                         (child := self.store.get_repair_state(_engine.NodeKey(rid, "task", t.id))))
        material, _ = self._repair_review_data(state, delta, receipt, gates, workdir, children)
        key = "repair/" + integrated.candidate_id
        path = self._runtime_dir(rid) / (key + ".json")
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(raw)
        if path.is_symlink() or path.read_bytes() != raw:
            raise _engine.RepairStopped("changed_recovery_file")
        completed = replace(staged, output_candidate=integrated, receipt_key=key)
        checked = dict(row, result="pending_review", candidate=asdict(integrated), operation_id=uuid.uuid4().hex,
                       evidence_key=key, evidence_digest=_engine.evidence.evidence_digest(material), file_count=len(delta.files),
                       block_count=sum(len(f.blocks) for f in delta.files))
        return self._seal_repair(state, completed, checked, spec.id)

    @staticmethod
    def _integrated_candidate(state: _engine.rr.NodeState, intent: _engine.rr.MergeIntent, result_sha: str) -> _engine.rr.Candidate:
        # The same durable merge has one identity even if the process stops after creating the ref.
        identity = hashlib.sha256((intent.candidate.candidate_id + "/" + result_sha).encode()).hexdigest()[:32]
        return replace(intent.candidate, candidate_id=identity, candidate_sha=result_sha,
                       base_sha=state.candidate.base_sha)

    async def _review_milestone_candidate(
        self, run_id: str, spec: _engine.MilestoneSpec, branch: str, dev: str, overrides: dict[str, str],
        workdir: Path, source: str, zero: bool,
    ) -> bool:
        node = _engine.NodeKey(run_id, "milestone", spec.id)
        if spec.gate_commands != self._repair_plan(node).gate_commands:
            raise _engine.RepairStopped("milestone_commands_changed")
        state = self.store.get_repair_state(node)
        base = _engine.resolve_ref_sha(self.repo_path, "refs/heads/" + dev)
        events = self.store.get_events(run_id, limit=-1)
        cycle = _engine.rr.node_cycle(events, node)
        resume_attempts = 0
        if state:
            _engine.git_ops.check_candidate_ref(self.repo_path, state.candidate)
            state = self._settle_retried_repair(self._drop_lost_merge(state, cycle))
            if state.merge_intent or _engine.rr.registered_dispatch(state):
                async with self._merge_lock:
                    restored = await self._recover_milestone_merge(state, spec, branch, dev)
                if restored is None:
                    return True
                if isinstance(restored, tuple) and not state.rounds[-1].issue_ids:
                    resume_attempts = len(restored[1])
                elif isinstance(restored, tuple):
                    output = await self.run_scoped_repair(node, workdir, max_chars=256_000,
                                                          integration=(source, branch), _resumed_heal=restored[:3],
                                                          _quota_resume=restored[3])
                    if isinstance(output, _engine.rr.ScopeRequest):
                        self.store.request_repair_paths(output, spec.id)
                        return False
                    state = self.store.get_repair_state(node)
                else:
                    state = restored
        else:
            if workdir.exists() or _engine.git_ops._branch_exists(self.repo_path, source):
                raise _engine.RepairStopped("unregistered_milestone_checkout")
            sha = _engine.resolve_ref_sha(self.repo_path, "refs/heads/" + branch)
            candidate = _engine.rr.Candidate(node, cycle, uuid.uuid4().hex, base, sha,
                                     _engine._run_git(self.repo_path, ["rev-parse", sha + "^{tree}"]).stdout.strip())
            state = _engine.rr.NodeState(node, cycle, self.cfg.policies.max_review_rejects, candidate)
            _engine.git_ops.seal_candidate_ref(self.repo_path, candidate)
            state = self.store.commit_repair(node, state, entry="milestone_repair", expected_revision=None,
                                             request_id=None, operation_id="start/" + candidate.candidate_id)
        if state.merge_intent or state.candidate.base_sha != base:
            raise _engine.RepairStopped("stale_milestone_base")
        if cycle != state.cycle:
            replacement = None
            sha = _engine.resolve_ref_sha(self.repo_path, "refs/heads/" + branch)
            if sha != state.candidate.candidate_sha:  # handed back now, or before an earlier retry that failed first
                if not any(e["kind"] == "manual_handoff_returned" and e["milestone_id"] == spec.id
                           and _engine.evidence._payload(e).get("handoff_sha") == sha for e in events):
                    raise _engine.RepairStopped("stale_milestone_handoff")
                replacement = _engine.rr.Candidate(node, cycle, uuid.uuid4().hex, base, sha,
                                           _engine._run_git(self.repo_path, ["rev-parse", sha + "^{tree}"]).stdout.strip())
            state = self._open_retry_cycle(state, cycle, handback=replacement)
        _engine.git_ops.restore_candidate_checkout(self.repo_path, workdir, source, state.candidate, self.cfg.worktree)
        verified = state.candidate
        deferrals = self.store.open_scope_deferrals(run_id, spec.id)
        ids = tuple(d["deferral_id"] for d in deferrals)
        zero = zero and bool(ids) and not state.current_rounds and not state.current_reviews
        while True:
            self._check_repair_control(run_id)
            state = self.store.get_repair_state(node)
            if _engine.rr.unwritten_amendment(state):
                state = self.store.reopen_amendment(state)
            if state.candidate != verified:
                _engine.git_ops.check_sealed_candidate(workdir, state.candidate)
            verified = None
            if _engine.resolve_ref_sha(workdir, "refs/heads/" + branch) != state.candidate.candidate_sha:
                raise _engine.RepairStopped("milestone_moved")
            pending, feedback = state.pending, ""
            amendment = bool(pending and pending.kind == "amendment")
            if self._accepted_pass(state):
                sample, _ = self._recovered_review(state, spec, workdir, unavailable="unverified_milestone_pass")
                candidate = state.candidate
                verdict = _engine.ReviewVerdict.from_dict(_engine.compatibility_projection(state))
                break
            if resume_attempts:
                approval, gate_feedback = self.store.resumed_milestone_feedback(state, events)
                amendment = bool(approval)
            elif amendment:
                approval = self._latest_approval(run_id, milestone_id=spec.id)
            if zero:
                feedback = "Integrate only the listed scope deferrals."
            elif amendment:
                if not approval:
                    if await self._ask_amendment(state):
                        continue
                    return False
                digest = next(_engine.evidence._payload(e)["rfc_sha256"] for e in self.store.get_events(run_id, limit=-1)
                              if e["kind"] == "repair_started" and e["milestone_id"] == spec.id and not e["task_id"])
                text = _engine.evidence.read_repair_rfc(self._runtime_dir(run_id), digest,
                                                self.store.get_run(run_id).get("rfc_snapshot_path"))
                feedback = self._milestone_review_feedback(dict(
                    verdict=_engine.VerdictKind.PLAN_AMENDMENT, summary=state.reviews[-1].review.summary, approval=approval,
                    blocking_issues=_engine.compatibility_projection(state)["blocking_issues"]), text)
            elif resume_attempts:
                feedback = gate_feedback
            elif _engine.rr.repair_trigger(state):
                if state.repairs_used >= self._milestone_limit(state):
                    await self._stop_repair_budget(state, None, spec.id)
                sample = await self._apply_milestone_fix(
                    run_id=run_id, milestone=spec, milestone_branch=branch, fix_branch=source,
                    workdir=workdir, fix_round=state.repairs_used + 1, feedback="", deferrals=deferrals,
                    overrides=overrides, amendment_remediation=False, active=state)
                if isinstance(sample, _engine.rr.ScopeRequest):
                    self.store.request_repair_paths(sample, spec.id)
                    return False
                state = self.store.get_repair_state(node)
            elif ((pending and pending.kind == "review")
                  or (_engine.rr.recovery_point(state) == _engine.rr.RecoveryPoint.CANDIDATE_SEALED and state.rounds[-1].issue_ids)):
                sample, _ = self._recovered_review(state, spec, workdir, unavailable="milestone_review_unconfirmed")
            elif pending or (state.unresolved and (state.current_rounds or state.current_reviews or not state.cycle)
                             and _engine.rr.recovery_point(state) != _engine.rr.RecoveryPoint.CANDIDATE_SEALED):
                if question := self.store.reopen_declined_wait(run_id, spec.id, verified_review=state):
                    await self._notify_decision(run_id, spec.id, question)
                    return False
                raise _engine.RepairStopped("pending_milestone_review")
            else:
                try:
                    gates = await self.validate_candidate(state.candidate, workdir, require_receipts=bool(ids))
                except _engine.RepairGateFailed as exc:
                    if exc.suite.environment_error:
                        last = state.rounds[-1] if state.rounds else None
                        if (last and last.billing_status == "charged" and not last.issue_ids
                                and last.output_candidate == state.candidate and not state.gate_suite):
                            self.store.commit_repair(
                                node, replace(last, billing_status="voided", void_reason="gate_environment"),
                                expected_revision=state.revision, request_id=None,
                                operation_id="void-gate/" + state.candidate.candidate_id)
                        raise
                    self.store.log_event(run_id, "milestone_gate_failed", milestone_id=spec.id, message=str(exc)[:500],
                                         payload=dict(cycle=state.cycle, candidate_id=state.candidate.candidate_id,
                                                      round=len(state.rounds) + 1)
                                         if self.store.unattended_snapshot(run_id) else None)
                    feedback = "Milestone mechanical gate FAILED:\n" + str(exc)
                else:
                    sample = self._initial_candidate_review(state, spec, gates, workdir, 256_000)
            if feedback:
                if not zero and not resume_attempts and state.repairs_used >= self._milestone_limit(state):
                    await self._stop_repair_budget(state, None, spec.id)
                if not await self._apply_milestone_fix(
                    run_id=run_id, milestone=spec, milestone_branch=branch, fix_branch=source,
                    workdir=workdir, fix_round=0 if zero else state.repairs_used + int(not resume_attempts),
                    feedback=feedback, deferrals=deferrals if zero else [], overrides=overrides,
                    amendment_remediation=amendment, active=state, resume_attempts=resume_attempts,
                ):
                    raise _engine.RepairStopped("milestone_fix_failed")
                zero = False
                resume_attempts = 0
                continue
            candidate = state.candidate
            if _engine.resolve_ref_sha(workdir, "refs/heads/" + branch) != candidate.candidate_sha:
                raise _engine.RepairStopped("milestone_moved")
            if not (state.pending and state.pending.kind == "review") and not self.store.commit_repair(
                node, _engine.rr.ReviewDispatch(sample.request, sample.evidence.gate_suite),
                operation_id="queue/" + sample.request.review_id, expected_revision=state.revision, request_id=None,
            ):
                raise _engine.RepairStopped("stale_review_dispatch")
            manual = _engine.diagnosis.node_models(self.store.get_events(run_id, limit=-1), "milestone", spec.id).review_model
            role = "milestone_reviewer"
            verdict = await self._run_review(
                run_id=run_id, reviewer_role=role, target_id=spec.id, context_title=spec.title,
                acceptance_criteria=[], diff_text="", workdir=workdir, artifact_key="review_" + sample.request.review_id,
                milestone_id=spec.id, overrides={**overrides, role: manual} if manual else overrides,
                review_sample=sample, pending_scope_deferrals=deferrals)
            state = self.store.get_repair_state(node)
            if not state.reviews or state.reviews[-1].review.request.review_id != sample.request.review_id:
                raise _engine.RepairStopped("missing_review_result")
            if verdict.verdict == _engine.VerdictKind.PLAN_AMENDMENT:
                if await self._ask_amendment(state, getattr(verdict, "changes_rfc", None)):
                    continue
                return False
            if verdict.verdict == _engine.VerdictKind.PASS:
                break

        async with self._merge_lock:
            self._check_repair_control(run_id)
            sample.indexed_artifacts(self.store.get_events(run_id, limit=-1), workdir=workdir)
            if (_engine.resolve_ref_sha(workdir, "refs/heads/" + source) != candidate.candidate_sha
                    or _engine.resolve_ref_sha(workdir, "refs/heads/" + branch) != candidate.candidate_sha):
                raise _engine.RepairStopped("changed_checkout")
            facts = _engine.rr.ProgressFacts(candidate, tuple(spec.gate_commands), sample.evidence.gate_suite, (), ids,
                                     candidate if sample.evidence.delta_present else None)
            # The integration branch owns the reviewed commit. Use a checkout attached to that exact ref.
            _engine._run_git(workdir, ["switch", "--no-guess", branch])
            try:
                message = f"milestone({spec.id}): {spec.title}"
                ready, facts, proof, revised = await self._publish_candidate(
                    state, facts, _engine.rr.MergePath.DELIVERY, workdir, branch, dev, message, spec.id, overrides)
                verdict = revised or verdict
                self.store.complete_milestone(run_id, spec.id, review=verdict.to_dict(), reviewer=verdict.reviewer,
                                              message=message, deferral_ids=ids, milestone_commit_sha=ready.candidate.candidate_sha,
                                              verified_state=ready, facts=facts)
                self._cleanup_recheck_branch(ready.merge_intent)
            finally:
                _engine._run_git(workdir, ["switch", "--no-guess", source])
            return True

    @staticmethod
    def _review_workspace(workdir: Path, tree_sha: str) -> str:
        fast = _engine.git_ops._read_verified_head_tree_fast(workdir, tree_sha)
        tree, branch = fast or _engine._run_git(workdir, ["rev-parse", "HEAD^{tree}", "--symbolic-full-name", "HEAD"]).stdout.partition("\n")[::2]
        try:
            dirty = _engine.git_ops.repair_checkout(workdir) and _engine.git_ops._repair_dirty(workdir) if tree.strip() == tree_sha else True
        except _engine.GitError as exc:
            raise _engine.SchemaValidationError("Review candidate changed in index or working tree") from exc
        if tree.strip() != tree_sha or dirty or _engine._run_git(workdir, ["write-tree"]).stdout.strip() != tree_sha:
            raise _engine.SchemaValidationError("Review candidate changed in index or working tree")
        return branch.strip()

    def _review_template(
        self, node: _engine.NodeKey, cfg: _engine.BatonConfig, reviewer_role: str, instructions: str | None = None,
    ) -> tuple[str, str]:
        role = cfg.roles.get(reviewer_role)
        if role is None or reviewer_role in ("critical_executor", "bulk_worker", "tactical_planner"):
            raise _engine._ReviewerUnavailable(reviewer_role, _engine.CLIResult("error", 2, "", "Invalid review role", 0, []), category="invalid_review_role")
        template = f"prompts/repair_v1_{node.node_kind}_review.md"
        if instructions is None:
            instructions = self._load_prompt_template(replace(role, prompt_file=template))
            if instructions.strip() and node.node_kind == "milestone" and self.store.unattended_snapshot(node.run_id):
                instructions += ("\nFor PLAN_AMENDMENT include changes_rfc: true if the RFC text would change, "
                                 "false only for a plan-only amendment, null if uncertain.")
        if not instructions.strip():
            raise ValueError(f"Missing or empty review template: {template}")
        return template, instructions

    def _review_history(self, request: _engine.ReviewRequest, *, include_skipped: bool = False) -> tuple[dict[str, Any], ...]:
        candidate = request.candidate
        node = candidate.node
        binding = dict(node_kind=node.node_kind, target_id=node.target_id, cycle=candidate.cycle,
                       candidate_id=candidate.candidate_id, review_id=request.review_id,
                       review_kind=request.review_kind)
        history = []
        logins = {}
        for event in self.store.get_events_by_kinds(node.run_id, ("role_completed", "review_target_skipped", "waiting_human_decision", "human_decision")):
            if event["kind"] == "role_completed" or (include_skipped and event["kind"] == "review_target_skipped"):
                payload = json.loads(event["payload_json"])
                if all(payload.get(k) == v for k, v in binding.items()):
                    if event["kind"] == "review_target_skipped":
                        payload.update(status="skipped", failure_kind=payload["reason"])
                    history.append(payload)
            elif event["kind"] in ("waiting_human_decision", "human_decision"):
                decision = json.loads(event["payload_json"])
                key = decision.get("decision_id")
                if (not key or decision.get("decision_kind") != "general"
                        or decision.get("candidate_sha") != candidate.candidate_sha
                        or event["task_id"] != (node.target_id if node.node_kind == "task" else None)
                        or (node.node_kind == "milestone" and event["milestone_id"] != node.target_id)):
                    continue
                if event["kind"] == "waiting_human_decision":
                    if decision.get("reason") == "auth_expired" and decision.get("review_id") == request.review_id:
                        for call in history:
                            if call["status"] == "auth_failed" and all(
                                    decision.get(k) == call[k] for k in ("call_id", "provider", "model")):
                                logins[key] = call
                elif key in logins and decision.get("decision") == "approve" and decision.get("source") == "human":
                    logins[key]["login_approved"] = True
        return tuple(history)

    def _saved_review_template(self, run_id: str, call: dict[str, Any]) -> str:
        key = call["artifact_key"]
        if re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            path = self._runtime_dir(run_id) / "prompts" / f"{key}.template"
            try:
                saved = path.read_bytes()
                if hashlib.sha256(saved).hexdigest() == call.get("template_sha256"):
                    return saved.decode("utf-8")
            except (FileNotFoundError, UnicodeDecodeError):
                pass
        raise _engine._ReviewerUnavailable(call["role"], _engine.CLIResult("error", 2, "", "Missing original instructions", 0, []), category="review_instructions_missing")

    async def _invoke_review_call(
        self, *, request: _engine.ReviewRequest, reviewer_role: str, prompt: str, workdir: Path,
        artifact_key: str, overrides: dict[str, str], milestone_id: str | None = None,
        preferred: Sequence[str] = (), max_rate_limit_waits: int = 4, cfg: _engine.BatonConfig | None = None,
        instructions: str | None = None,
        context_hash: str | None = None, parts: ReviewParts | None = None,
    ) -> tuple[_engine.CLIResult, str]:
        """Dispatch a persisted v1 request. Return raw output and the actual target for validation.

        Persist a correction with commit_repair(ReviewDispatch(...)) before calling again.
        Scene preferences come from the review seat, never the execution lineup.
        """
        node = request.candidate.node
        if self.store.repair_contract(node.run_id) != _engine.Contract.V1:
            raise _engine.SchemaValidationError("Expected a v1 review request")
        cfg = cfg or self.cfg
        if node.node_kind == "milestone":
            milestone_id = node.target_id
            purpose = "milestone_review"
        else:
            purpose = ("task_scope_review" if request.review_kind in ("scope", "scope_review", "task_scope_review")
                       else "task_review")
        state = self.store.get_repair_state(node)
        if not state or state.pending != _engine.Pending("review", request):
            raise _engine.SchemaValidationError("Stale review request")
        prior = self._review_history(request)
        if context_hash is None:
            context_hash = hashlib.sha256(prompt.encode()).hexdigest()
        if prior:
            original = prior[0]
            if (not original.get("lineup") or original.get("context_hash") != context_hash
                    or original["role"] != reviewer_role):
                raise _engine._ReviewerUnavailable(reviewer_role, _engine.CLIResult("error", 2, "", "Review context changed", 0, []), category="review_context_changed")
            lineup = tuple(original["lineup"])
            instructions = self._saved_review_template(node.run_id, prior[-1])
            if any(c["status"] == "ok" and c["correction"] == request.correction for c in prior):
                raise _engine.SchemaValidationError("Review already dispatched or awaiting result processing")
        else:
            try:
                role, _ = cfg.resolve_role(reviewer_role, model_overrides=overrides)
            except KeyError:
                role = cfg.roles[reviewer_role]
            seats = []
            for spec in preferred:
                if spec.partition(":")[0] in cfg.providers:
                    target, provider = cfg.resolve_role(reviewer_role, model_overrides={reviewer_role: spec})
                    if provider:
                        seats.append(f"{provider.name}:{target.model}")
            override = overrides.get(reviewer_role, "").strip()
            seats.append(override if ":" in override and override.partition(":")[0] not in cfg.providers
                         else f"{role.provider}:{role.model}")
            seats.extend(f"{fb.provider}:{fb.model}" for fb in role.fallback if fb.provider in cfg.providers)
            lineup = tuple(dict.fromkeys(seats))
        template, instructions = self._review_template(node, cfg, reviewer_role, instructions)
        if parts:
            lineup = local_lineup(cfg.providers, lineup)
            parts.verify()
        res, actor = await self._invoke_role(
            node.run_id, reviewer_role, prompt, workdir, artifact_key, overrides,
            task_id=node.target_id if node.node_kind == "task" else None, milestone_id=milestone_id,
            preferred=preferred, max_rate_limit_waits=max_rate_limit_waits, recover_lineup_cli_errors=True,
            cfg=cfg, review_call=_engine._ReviewCall(request, purpose, template, instructions, context_hash, lineup, prior, parts=parts),
        )
        if res.status == "rate_limited":
            raise _engine._ProviderQuotaExhausted(actor, res)
        if res.status != "ok":
            raise _engine._ReviewerUnavailable(actor, res)
        return res, actor

    async def _run_v1_review(
        self, sample: _engine.evidence.ReviewSample, *, reviewer_role: str, workdir: Path, artifact_key: str,
        overrides: dict[str, str], milestone_id: str | None, preferred: Sequence[str],
        max_rate_limit_waits: int | None, cfg: _engine.BatonConfig, approvals: tuple[str, ...],
        pending_scope_deferrals: list[dict[str, Any]] | None, allowed_paths: list[str] | None,
    ) -> _engine.ReviewVerdict:
        request, candidate = sample.request, sample.request.candidate
        node, run_id = candidate.node, candidate.node.run_id
        milestone = node.node_kind == "milestone"
        scope = request.review_kind in ("scope", "scope_review", "task_scope_review")
        state = self.store.get_repair_state(node)
        if (not state or state.pending != _engine.Pending("review", request)
                or sample.evidence.refs != request.evidence or sample.evidence.candidate != candidate):
            raise _engine.SchemaValidationError("Stale review sample")
        children = deferrals = ()
        if milestone:
            tasks = self.store.get_tasks(run_id, node.target_id)
            if not isinstance(sample.spec, _engine.MilestoneSpec) or {t["id"] for t in tasks} != {
                    task.id for task in sample.spec.tasks}:
                raise _engine.SchemaValidationError("Incomplete milestone plan")
            existing = []
            for task in tasks:
                child = self.store.get_repair_state(_engine.NodeKey(run_id, "task", task["id"]))
                if child is not None:
                    existing.append(child)
                elif (task["reviewer_role"] is not None or task["status"] != _engine.TaskStatus.PASSED
                      or task["last_review_json"]):
                    raise _engine.SchemaValidationError("Missing milestone child state")
            children = tuple(existing)
            deferrals = tuple(self.store.open_scope_deferrals(run_id, node.target_id))
        ids = tuple(item["deferral_id"] for item in deferrals)
        if pending_scope_deferrals is not None and tuple(pending_scope_deferrals) != deferrals:
            raise _engine.SchemaValidationError("Stale scope deferrals")
        if ids and not sample.evidence.receipts:
            raise _engine.SchemaValidationError("Scope deferrals require milestone receipts")
        if milestone:
            plan = next((m for m in self.store.get_milestones(run_id) if m["id"] == node.target_id), None)
            matches = plan and json.loads(plan["gate_commands_json"]) == sample.spec.gate_commands
        else:
            task = self.store.get_task(run_id, node.target_id)
            matches = (task and isinstance(sample.spec, _engine.TaskSpec)
                       and (json.loads(task["spec_json"]).get("verify_cmd") or None) == (sample.spec.verify_cmd or None))
        if not matches:
            raise _engine.SchemaValidationError("Review commands differ from registered plan")
        # A reviewer cannot add or omit criteria by supplying a modified sample.
        registered = {row["id"]: json.loads(row["spec_json"]) for row in (tasks if milestone else [task])}
        specs = sample.spec.tasks if milestone else [sample.spec]
        if len(specs) != len(registered) or any(
            spec.id not in registered
            or spec.acceptance_criteria != registered[spec.id].get("acceptance_criteria", [])
            for spec in specs
        ):
            raise _engine.SchemaValidationError("Review criteria differ from registered plan")
        events = self.store.get_events(run_id, limit=-1)
        frozen = self.store.get_run(run_id).get("rfc_snapshot_path")
        run_dir = self._runtime_dir(run_id)
        recorded = _engine.evidence.run_snapshot_path(run_dir, frozen)
        if recorded is None or (sample.recorded and _engine.evidence.run_snapshot_path(run_dir, sample.recorded) != recorded):
            raise _engine.SchemaValidationError("Review RFC differs from registered snapshot")
        digests = {_engine.evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
        if digests != {sample.expected_hash}:
            raise _engine.SchemaValidationError("RFC snapshot no longer matches the original review input")
        # The run owns the confirmed commands and the effective write scope.
        # An input sample can neither change a binding nor make an allowed file deferrable.
        bindings = tuple(
            _engine.CriterionBinding(f"AC-{index}", index, text, item["gate_commands"], item["source"], True)
            for (index, text), item in _engine.evidence._confirmed_bindings(events).items()
        )

        def registered_scope(spec: _engine.TaskSpec) -> _engine.TaskSpec:
            spec = _engine.TaskSpec.from_dict(registered[spec.id])
            paths = _engine.diagnosis.effective_allowed_paths(spec.allowed_paths, events, spec.id)
            if not milestone and allowed_paths is not None and paths:
                paths = list(dict.fromkeys([*paths, *allowed_paths]))
            return replace(spec, allowed_paths=paths)

        review_spec = (replace(sample.spec, title=plan["title"], tasks=[registered_scope(t) for t in specs])
                       if milestone else registered_scope(sample.spec))
        sample = replace(sample, recorded=str(recorded), bindings=bindings, spec=review_spec)
        selected = _engine.select_required_issues(state, sample.evidence, sample.impacts, children, sample.bindings)
        if (request.required_issue_ids, request.reused) != (selected.required_issue_ids, selected.reused):
            raise _engine.SchemaValidationError("Stale required issues or reuse evidence")
        verified_source = None
        if (state.rounds and state.rounds[-1].output_candidate == candidate
                and (key := state.rounds[-1].receipt_key) and key.startswith("repair/")):
            if not any(e["kind"] == "repair_scope_checked" and _engine.evidence._payload(e).get("evidence_key") == key
                       and _engine.evidence._payload(e).get("result") == "pending_review"
                       and _engine.evidence._payload(e).get("candidate") == asdict(candidate) for e in events):
                raise _engine.SchemaValidationError("Missing sealed repair evidence")
            att, common, _ = _engine.git_ops._check_sealed_candidate_checkout(workdir, candidate)
            verified_source = _engine.evidence._checkout_digest(common, workdir, att)
        approvals = tuple(dict.fromkeys((*sample.approvals, *approvals)))
        artifacts = sample.indexed_artifacts(events, workdir=workdir, _verified_source=verified_source)
        handoffs = _engine.handoff_reviews(events, node.target_id) if milestone else []
        for item in handoffs:
            if item["group"] == "integration":
                item["acceptance_criteria"] = [i.finding.criterion for i in state.issues if i.id in item["issue_ids"]]
                if not item["acceptance_criteria"]:
                    raise _engine.SchemaValidationError("Missing milestone integration obligation")
            else:
                if item["task_id"] not in registered:
                    raise _engine.SchemaValidationError("Unknown handoff task")
                item["acceptance_criteria"] = registered[item["task_id"]].get("acceptance_criteria", [])
            _engine._run_git(workdir, ["merge-base", "--is-ancestor", item["handoff_sha"], candidate.candidate_sha])
            item["manual_delta"] = _engine._run_git(workdir, [
                "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--binary",
                item["baseline_sha"], item["handoff_sha"], "--", *item["paths"]]).stdout
        instructions = None
        history = self._review_history(request)
        purpose = "milestone" if milestone else "rereview" if state.issues else "initial"
        for _ in range(request.correction, 2):
            self._check_dispatch_pause(run_id)
            parts = None
            try:
                if history:
                    instructions = self._saved_review_template(run_id, history[-1])
                if request.correction and instructions is None:
                    raise _engine._ReviewerUnavailable(reviewer_role, _engine.CLIResult("error", 2, "", "Missing original instructions", 0, []), category="review_instructions_missing")
                _, instructions = self._review_template(node, cfg, reviewer_role, instructions)
                limit = sample.max_chars - len(instructions.strip()) - len("\n\n---\n\n")
                material = _engine.evidence.build_repair_material(
                    "correction" if request.correction else purpose, run_dir=self._runtime_dir(run_id),
                    expected_hash=sample.expected_hash, recorded=sample.recorded, state=state, spec=sample.spec,
                    evidence=sample.evidence, artifacts=artifacts, tasks=children,
                    max_chars=None,
                    bindings=sample.bindings, impacts=sample.impacts, known_limitations=sample.known_limitations,
                    approvals=approvals, deferrals=deferrals, handoffs=tuple(handoffs),
                    correction_errors=(state.correction_error,) if request.correction else (),
                )
                if len(material.content) > limit:
                    parts = ReviewParts.create(run_dir, material.content, artifacts)
                result, actor = await self._invoke_review_call(
                    request=request, reviewer_role=reviewer_role, workdir=workdir, parts=parts,
                    prompt=parts.prompt(limit) if parts else material.content,
                    instructions=instructions, context_hash=material.context_hash,
                    artifact_key=artifact_key, overrides=overrides, milestone_id=milestone_id, preferred=preferred,
                    max_rate_limit_waits=4 if max_rate_limit_waits is None else max_rate_limit_waits, cfg=cfg,
                )
            except SplitError as exc:
                change = _engine.ReviewFailure(request, str(exc), "", unavailable=True)
                operation = uuid.uuid4().hex
            except _engine._ProviderAuthExpired:
                raise
            except _engine.evidence.MaterialNeedsSplit as exc:
                change = _engine.ReviewFailure(request, str(exc), "", unavailable=True, needs_split=True)
                operation = uuid.uuid4().hex
            except _engine._ProviderQuotaExhausted as exc:
                # Only report seat identifiers and engine categories, never provider output.
                attempts = []
                for call in self._review_history(request, include_skipped=True):
                    if call["correction"] != request.correction:
                        continue
                    seat = f"{call['provider']}:{call['model']}"
                    category = call["failure_kind"] or call["status"]
                    if re.fullmatch(r"[\w./:@+-]+", seat) and re.fullmatch(r"[a-z_]+", category):
                        attempts.append(f"{seat} ({category})")
                reason = exc.category if isinstance(exc, _engine._ReviewerUnavailable) else "quota_exhausted"
                if reason == "quota_exhausted" and self.store.unattended_snapshot(run_id):
                    reason = exc.parking_reason("评审")
                detail = ", ".join(attempts) if attempts else "no dispatch"
                change = _engine.ReviewFailure(request, f"{reason} [{detail}]", "", unavailable=True)
                operation = uuid.uuid4().hex
            else:
                context = _engine.ReviewContext(state, request, actor, result.artifact_key, material.criteria,
                                        sample.evidence, sample.impacts, children, scope, ids, bindings=sample.bindings,
                                        handoff_ids=tuple(item["id"] for item in handoffs))
                if result.invalid_utf8 or result.output_truncated:
                    detail = "Truncated review output" if result.output_truncated else "Malformed UTF-8 in review output"
                    checked = _engine.ReviewInvalid(detail, "wait" if request.correction else "correct")
                else:
                    checked = _engine.validate_review(result.text, context)
                if scope and not isinstance(checked, _engine.ReviewInvalid) and checked.deferred_items:
                    proposed = _engine.ReviewVerdict(node.target_id, actor, checked.verdict, checked.summary,
                                             escalate_reason=checked.escalate_reason or None,
                                             deferred_items=list(checked.deferred_items))
                    normalized = _engine._scope_deferral_items(proposed, workdir, sample.spec.allowed_paths,
                                                       v1_summary_items=True)
                    if normalized:
                        checked = replace(checked, deferred_items=tuple(normalized))
                    else:
                        checked = _engine.ReviewInvalid("Invalid cross-scope deferral", "wait" if request.correction else "correct")
                if isinstance(checked, _engine.ReviewInvalid):
                    if checked.action == "discard":
                        raise _engine.SchemaValidationError(checked.error)
                    error = checked.error
                    diagnostic = ""
                    if request.correction:
                        seat = actor if re.fullmatch(r"[\w./:@+-]{1,180}", actor) else reviewer_role
                        # Give the operator the seat and validation family, never the raw reply.
                        category = next((name for name in (
                            "candidate", "target", "issue", "deferral", "evidence", "verdict", "utf-8", "json",
                        ) if name in error.lower()), "protocol")
                        diagnostic = f"{seat} (review_invalid/{category})"
                    change = _engine.ReviewFailure(request, error, result.artifact_key, diagnostic=diagnostic)
                else:
                    change = checked
                operation = result.call_id
            if _engine.resolve_ref_sha(workdir, "HEAD") != candidate.candidate_sha:
                raise _engine.SchemaValidationError("Review candidate changed during review")
            _engine.evidence.read_repair_rfc(run_dir, sample.expected_hash, sample.recorded)
            current_events = self.store.get_events(run_id, limit=-1)
            if sample.indexed_artifacts(current_events, workdir=workdir) != artifacts:
                raise _engine.SchemaValidationError("Changed review artifacts")
            if _engine.evidence._confirmed_bindings(current_events) != _engine.evidence._confirmed_bindings(events):
                raise _engine.SchemaValidationError("Confirmed bindings changed during review")
            if parts and not (isinstance(change, _engine.ReviewFailure) and change.unavailable):
                try:
                    parts.verify(None if isinstance(change, _engine.ReviewFailure) else result.text)
                except SplitError as exc:
                    change = _engine.ReviewFailure(request, str(exc), change.artifact_key, unavailable=True)
            updated = self.store.commit_repair(
                node, change, expected_revision=state.revision, request_id=request.review_id,
                operation_id=f"review-result/{operation}", children=children, deferral_ids=ids if milestone else None,
            )
            if not updated:
                raise _engine.SchemaValidationError("Discarded stale review result")
            if isinstance(change, _engine.ReviewFailure):
                if updated.pending and updated.pending.kind == "review_wait":
                    if milestone and self.store.unattended_snapshot(run_id):
                        await self._emit_attention(run_id, "waiting_human", "warning", "评审未完成",
                                                   self.store.get_run(run_id)["human_prompt"],
                                                   "请恢复评审席位后批准重审。", milestone_id=milestone_id)
                    raise _engine._ReviewWaiting()
                if updated.pending != _engine.Pending("review", replace(request, correction=1)) or request.correction:
                    raise _engine.SchemaValidationError("Unexpected correction request")
                state, request = updated, updated.pending.request
                continue
            projection = _engine.compatibility_projection(updated)
            if (milestone and change.verdict == _engine.VerdictKind.PLAN_AMENDMENT
                    and self.store.unattended_snapshot(run_id)):
                flag = _engine.extract_json_object(result.text).get("changes_rfc")
                return _Amendment(node.target_id, change.reviewer, change.verdict, change.summary,
                                  escalate_reason=change.escalate_reason or None,
                                  changes_rfc=flag if isinstance(flag, bool) else None)
            return _engine.ReviewVerdict(
                node.target_id, change.reviewer, updated.reviews[-1].effective_verdict, change.summary,
                blocking_issues=[_engine.BlockingIssue.from_dict(i) for i in projection["blocking_issues"]],
                known_limitations=[_engine.BlockingIssue.from_dict(i) for i in projection["known_limitations"]],
                nitpicks=projection["nitpicks"], downgraded_from=projection["downgraded_from"],
                escalate_reason=change.escalate_reason or None, deferred_items=list(change.deferred_items),
            )
        raise _engine.SchemaValidationError("Review correction exhausted")


from . import engine as _engine  # noqa: E402  (engine imports this module first)
