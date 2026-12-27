"""Phase 32 scoped repair flow of ``OrchestrationEngine``, moved out of engine.py.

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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from . import review_repair as rr
from .repair_recovery import milestone_budget
from .unattended_meter import unchanged_attempts
from .review_repair import ReviewRequest
from .schemas import RunLimitPause, TaskTier


def _active_pin(seats: tuple[_engine.rr.RepairSeat, ...], events: list[dict[str, Any]],
                task_id: str) -> _engine.rr.RepairSeat | None:
    """Resolve the lock from the first successful task writer, not a tentative scene."""
    pin = next((seat for seat in seats if seat.source == "pinned" or seat.shadowed_pin), None)
    if not pin or not pin.shadowed_pin:
        return pin
    for event in events:
        if event.get("task_id") != task_id or event["kind"] != "role_completed":
            continue
        data = json.loads(event["payload_json"])
        if data.get("purpose") != "task_execute" or data.get("status") != "ok":
            continue
        if data.get("selection_source") == "scene":
            return None
        writer = _engine.rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"])
        return pin if writer == pin.target else None
    return None


def _retained_repair_seat(cfg: _engine.BatonConfig, seat: _engine.rr.RepairSeat) -> bool:
    # Resolving an override alone would resurrect removed configuration seats.
    t = seat.target
    role = cfg.roles.get(t.role)
    if not role:
        return False
    if seat.source not in ("default", "lineup"):
        return True

    def matches(provider: str, model: str) -> bool:
        try:
            current = _engine.rr.RepairTarget.from_spec(t.role, provider, model)
            if seat.allocated:
                return (current.provider, current.model) == (t.provider, t.model)
            return current == t
        except _engine.SchemaValidationError:
            return False

    if seat.fallback or seat.allocation_source == "fallback":
        return any(matches(f.provider, f.model) for f in role.fallback if f.model)
    return seat.allocation_source == "plan" or seat.source == "lineup" or matches(role.provider, role.model)


_REPAIR_NOT_STARTED = ("startup_error", "template_error")


def task_review_duty(spec: _engine.TaskSpec, *, manual_model: str | None = None,
                     scene_domain: str | None = None, scene_slot: Sequence[str] = (),
                     takeover: _engine.rr.TakeoverReason | None = None, upgraded: bool = False) -> _engine.rr.ReviewDuty:
    """Capture the original enabled review seat before replacing an executor."""
    return _engine.rr.ReviewDuty(spec.reviewer_role, scene_domain, tuple(scene_slot), manual_model,
                         takeover_reason=takeover).triggered(upgraded=upgraded)


def prepare_candidate_merge(workdir: Path, state: _engine.rr.NodeState, facts: _engine.rr.ProgressFacts,
                            path: _engine.rr.MergePath, source_branch: str, target_branch: str) -> _engine.rr.NodeState:
    """Under _merge_lock, preview the exact result without advancing either ref."""
    _engine.rr.require_progress(state, path, facts)
    intent = _engine.git_ops.prepare_merge_intent(workdir, state.candidate, path, source_branch, target_branch)
    return _engine.rr.prepare_merge(state, facts, intent)


class _ReviewWaiting(RunLimitPause):
    """A durable review decision already owns the node and its resume action."""


class RepairStopped(RuntimeError):
    """A v1 repair has no safe automatic dispatch left."""


class _WriterChanged(RepairStopped):
    """A failed worker left modifications or an unverifiable checkout."""


@dataclass(frozen=True)
class _RepairCall:
    state: rr.NodeState
    snapshot: rr.RepairSnapshot
    domain: str
    tier: TaskTier
    allowed_files: tuple[str, ...]
    regression: rr.RegressionProof | None
    unchanged: Callable[[], bool] | None
    template: str = ""
    active: rr.NodeState | None = None
    heal_limit: int = 0
    offset: int = 0
    quota_resume: bool = False


class RepairGateFailed(RepairStopped):
    def __init__(self, suite: _engine.GateSuiteResult):
        super().__init__(suite.summary_text())
        self.suite = suite


@dataclass(frozen=True)
class _ReviewCall:
    request: ReviewRequest
    purpose: str
    template: str
    instructions: str
    context_hash: str
    lineup: tuple[str, ...]
    prior: tuple[dict[str, Any], ...]
    parts: Any = None

    def skipped(self, provider: str, model: str, reason: str) -> dict[str, Any]:
        candidate = self.request.candidate
        return dict(provider=provider, model=model, purpose=self.purpose, reason=reason,
                    node_kind=candidate.node.node_kind, target_id=candidate.node.target_id,
                    cycle=candidate.cycle, candidate_id=candidate.candidate_id,
                    review_id=self.request.review_id, review_kind=self.request.review_kind,
                    correction=self.request.correction)


def _within_launch(
    snapshot: _engine.rr.RepairSnapshot, shown: dict[str, _engine.rr.RepairSnapshot] | None, plan_key: str,
) -> _engine.rr.RepairSnapshot:
    """Intersect each live route with its own confirmed starting seat, purpose and order."""
    if shown is None:
        return snapshot
    plan = shown.get(plan_key)
    original = {s.start: s for s in plan.slots} if plan else {}
    permitted = plan.authorization.seats if plan else ()
    seats = tuple(s for s in snapshot.authorization.seats if s in permitted or s.source == "pinned")
    slots = []
    for slot in snapshot.slots:
        prior = original.get(slot.start)
        if prior is None:
            continue
        upgrades = tuple(o for o in prior.upgrades if o in slot.upgrades)
        highest = slot.start.effort
        for option in upgrades:
            if replace(option.target, effort=slot.start.effort) == slot.start:
                highest = option.target.effort
        slots.append(replace(
            slot, upgrades=upgrades, highest_effort=highest,
            takeovers=tuple(o for o in prior.takeovers if o in slot.takeovers),
            fallbacks=tuple(t for t in prior.fallbacks if t in slot.fallbacks),
            verified_capability=prior.verified_capability and slot.verified_capability,
            unavailable_reason=slot.unavailable_reason or prior.unavailable_reason,
        ))
    return replace(snapshot, authorization=replace(snapshot.authorization, seats=seats), slots=tuple(slots))


class RepairMixin:
    """Scoped repair: preview, authorization, dispatch and sealing."""

    def _task_target_allowed(self, rid: str, task_id: str, role: str, provider: _engine.ProviderConfig,
                             model: str, cfg: _engine.BatonConfig) -> bool:
        """Guard the actual v1 worker inside its provider slot, including fallbacks."""
        if cfg is not self.cfg:
            return False
        target = _engine.rr.RepairTarget.from_spec(role, provider.name, model)
        snapshot = _engine.rr.decode_repair_snapshot(self._repair_snapshots(rid)["task:" + task_id])
        auth = snapshot.authorization
        if not _engine.rr._same_workspace_path(auth.workspace, self.repo_path):
            return False
        events = self.store.get_events(rid, limit=-1)
        node = _engine.diagnosis.node_models(events, "task", task_id)
        retry = _engine.diagnosis.task_overlay(events, task_id, []).retry_model
        seats = _engine.rr._execution_seats(auth)
        pin = _engine._active_pin(seats, events, task_id)
        lock = node.execute_model
        if retry:
            p, _, spec = retry.partition(":")
            if lock or pin or target == _engine.rr.RepairTarget.from_spec(role, p, spec):
                lock = retry
        if lock:
            p, _, spec = lock.partition(":")
            if target != _engine.rr.RepairTarget.from_spec(role, p, spec):
                return False
            active = (_engine.rr.RepairSeat(target, "node"),)
        elif pin:
            if replace(pin.target, role=role) != target:
                return False
            active = (replace(pin, target=target),)
        else:
            active = tuple(s for s in seats if _engine._retained_repair_seat(cfg, s))
            if not any(s.target == target for s in active):
                # Only a confirmed step of the same execution role can be derived.
                if not any(slot.start.role == role and any(o.target == target for o in slot.upgrades)
                           and any(replace(s.target, effort=slot.start.effort) == slot.start for s in active)
                           for slot in snapshot.slots):
                    return False
        route = _engine.allocation.build_repair_routing(
            cfg, replace(auth, seats=active), credentials_path=self.credentials_path,
            provider_states=self._repair_provider_states(cfg, active), confirmed=snapshot,
        )
        return route.availability.get(target) == "ready"

    def _repair_provider_states(
        self, cfg: _engine.BatonConfig, seats: tuple[_engine.rr.RepairSeat, ...],
    ) -> dict[str, _engine.allocation.RepairAvailability]:
        statuses: dict[str, _engine.allocation.RepairAvailability] = {}
        for provider in {s.target.provider for s in seats if s.target.provider in cfg.providers}:
            required = _engine.credentials.provider_required_keys(provider) or ()
            keys = _engine.credentials.list_present_provider_keys(required, self.credentials_path) if required else ()
            refs = _engine.credentials.read_dsh_credential_refs() if _engine.credentials.is_dsh_credential_provider(provider) else ()
            ready = _engine.credentials.provider_keys_ready(provider, keys, refs, cfg.providers[provider].env)
            statuses[provider] = ("unavailable" if not ready or self._provider_is_billing_exhausted(provider) else
                                  "cooldown" if self.store.get_provider_cooldown(provider) > 0 else "ready")
        return statuses

    @staticmethod
    def _repair_domain(task: _engine.TaskSpec) -> str:
        return _engine.scene_mode.infer_domain(task)[0]

    def preview_repair(
        self, *, task: _engine.TaskSpec | None, overrides: dict[str, str],
        scenes: _engine.scene_mode.SceneTable | None = None, domain: str = "",
        allow_repair_effort_step_up: bool = False, catalog: list[_engine.ModelCapability] | None = None,
    ) -> _engine.rr.RepairSnapshot:
        """Read-only launch preview. Legacy allocation only identifies the effective task seat."""
        cfg = self.cfg
        expert = task.escalate_role if task else "critical_executor"
        primary = task.assignee_role if task else expert
        domain = self._repair_domain(task) if task else domain
        seats: list[_engine.rr.RepairSeat] = []
        exclusions = []

        def add(name: str, provider: str, model: str, source: _engine.rr.SeatSource, purpose: _engine.rr.SeatPurpose,
                fallback: bool = False, allocated: bool = False, allocation_source: _engine.rr.AllocationSource = "primary") -> None:
            try:
                target = _engine.rr.RepairTarget.from_spec(name, provider, model)
            except _engine.SchemaValidationError:
                exclusions.append(f"{name}:{source}:invalid_target")
                return
            seats.append(_engine.rr.RepairSeat(target, source, purpose, fallback, allocated, allocation_source))

        for name in dict.fromkeys((primary, expert)):
            if name not in cfg.roles:
                continue
            purpose = "execute" if name == primary else "expert"
            scene = _engine.scene_mode.scene_for(domain or "backend", name) if task else None
            preferred = scenes[scene]["execute"] if scenes and scene in scenes else ()
            scene_start = len(seats)
            for spec in preferred:
                provider, _, model = spec.partition(":")
                add(name, provider, model, "scene", "core" if name != primary else purpose, len(seats) > scene_start)
            role = cfg.roles[name]
            source = "lineup" if name in overrides else "default"
            provider, model = role.provider, role.model
            allocated = False
            origin = "primary"
            if name in overrides:
                spec = overrides[name].strip()
                if ":" in spec and spec.partition(":")[0] not in cfg.providers:
                    provider, _, model = spec.partition(":")
                elif ":" not in spec and provider not in cfg.providers:
                    model = spec
                else:
                    resolved, _ = cfg.resolve_role(name, overrides)
                    provider, model = resolved.provider, resolved.model
            elif task and name == primary:
                try:
                    provider, model, _, pinned = self._resolve_task_worker_model(
                        task, cfg, catalog if catalog is not None else _engine.build_model_catalog(cfg, None), name, {}, None,
                        repair_v1=True,
                    )
                except (ValueError, KeyError):
                    exclusions.append(f"{name}:allocation:unavailable")
                else:
                    if pinned:
                        source = "pinned"
                    allocated = (provider, model) != (role.provider, role.model)
                    if allocated:
                        identity = (provider, _engine.rr.canonical_repair_model(provider, model.partition("@")[0]))
                        for index, (channel, spec) in enumerate(_engine.allocation._role_targets(role)):
                            if identity == (channel, _engine.rr.canonical_repair_model(channel, spec.partition("@")[0])):
                                origin = "fallback" if index else "primary"
                                break
                        else:
                            origin = "plan"
            add(name, provider, model, source, purpose, allocated=allocated, allocation_source=origin)
            for fb in role.fallback:
                if fb.model:
                    add(name, fb.provider, fb.model, "default" if source == "pinned" else source, purpose, True)

        def digest(value: object) -> str:
            return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        def canonical(spec: str) -> str:
            provider, _, model = spec.strip().partition(":")
            if provider == "claude_sub":
                try:
                    return provider + ":" + _engine.rr.RepairTarget.from_spec("seat", provider, model).spec
                except _engine.SchemaValidationError:
                    pass
            return spec.strip()

        lineup = {name: canonical(spec if ":" in spec or name not in cfg.roles
                                  else cfg.roles[name].provider + ":" + spec)
                  for name, spec in overrides.items()}
        table = {scene: {key: [canonical(v) for v in values] for key, values in slots.items()}
                 for scene, slots in (scenes or {}).items()}
        auth = _engine.rr.RepairAuthorization(str(self.repo_path), tuple(seats), allow_repair_effort_step_up, expert,
                                      digest(lineup), digest(table), tuple(exclusions))
        route = _engine.allocation.build_repair_routing(
            cfg, auth, credentials_path=self.credentials_path,
            provider_states=self._repair_provider_states(cfg, auth.seats),
            domain=domain, tier=task.tier if task else _engine.TaskTier.CRITICAL,
        )
        # A static single-provider preference cannot manufacture an effort
        # missing from the authoritative workspace catalog.
        for i, seat in enumerate(seats):
            if (seat.source == "default" and seat.allocated and seat.allocation_source != "plan"
                    and route.unavailable_reasons.get(seat.target) == "unsupported_spec"):
                role = cfg.roles[seat.target.role]
                for channel, spec in _engine.allocation._role_targets(role):
                    if channel != seat.target.provider:
                        continue
                    try:
                        configured = _engine.rr.RepairTarget.from_spec(seat.target.role, channel, spec)
                    except _engine.SchemaValidationError:
                        continue
                    if configured.model == seat.target.model:
                        seats[i] = replace(seat, target=configured, allocated=False)
                        break
        if tuple(seats) != auth.seats:
            auth = replace(auth, seats=tuple(seats))
            route = _engine.allocation.build_repair_routing(
                cfg, auth, credentials_path=self.credentials_path,
                provider_states=self._repair_provider_states(cfg, auth.seats),
                domain=domain, tier=task.tier if task else _engine.TaskTier.CRITICAL)
        if any(s.source == "pinned" for s in seats):
            # Only an executable scene can supersede a pin. Preserve the pin
            # as a lock if the actual first writer falls back to it.
            usable = any(s.source == "scene" and s.purpose == "execute"
                         and s.target in route.availability for s in seats)
            if usable:
                seats = [replace(s, source="default", shadowed_pin=True) if s.source == "pinned" else s
                         for s in seats]
            else:
                seats = [s for s in seats if s.source != "scene" or s.purpose != "execute"]
            route = replace(route, authorization=replace(auth, seats=tuple(seats)))
        return _engine.rr.preview_repair(route, milestone=task is None)

    def _repair_snapshots(self, run_id: str, catalog: list[_engine.ModelCapability] | None = None) -> dict[str, Any]:
        """Freeze before execution, including other nodes that might start after a reload."""
        for event in self.store.get_events(run_id, limit=-1):
            if event["kind"] == "repair_authorization":
                return json.loads(event["payload_json"])
        run = self.store.get_run(run_id)
        overrides = json.loads(run["model_overrides_json"] or "{}")
        table = self._run_scene_table(run_id)
        allow, shown = self._launch_repair_authorization(run_id)
        plans = {}
        def confirmed(key: str, domain: str) -> str:
            # Each node is held to the plan of its own domain; snapshots without one fall back to the bare key.
            return key + ":" + domain if shown is not None and key + ":" + domain in shown else key

        for row in self.store.get_tasks(run_id):
            task = _engine.TaskSpec.from_dict(json.loads(row["spec_json"]))
            plans["task:" + task.id] = asdict(_engine._within_launch(self.preview_repair(
                task=task, overrides=overrides, scenes=table, catalog=catalog, allow_repair_effort_step_up=allow,
            ), shown, confirmed("task:" + task.assignee_role, self._repair_domain(task))))
        for domain in ("", *_engine.scene_mode.DOMAINS):
            plans["milestone:" + domain] = asdict(_engine._within_launch(self.preview_repair(
                task=None, overrides=overrides, scenes=table, domain=domain, allow_repair_effort_step_up=allow,
            ), shown, "milestone:" + domain if shown is not None and "milestone:" + domain in shown else "milestone:"))
        return self.store.freeze_repair_authorization(run_id, plans)

    def _launch_repair_authorization(self, run_id: str) -> tuple[bool, dict[str, _engine.rr.RepairSnapshot] | None]:
        """The step-up switch and the targets the launch confirmed, from this run's own creation record.

        CLI, MCP, older clients and revisions have no confirmation: the switch stays off and the
        freeze uses the configuration in force now. A confirmed launch can only narrow from here.
        """
        selection = self._guided_launch_selection(run_id)
        confirmed = selection.get("repair_snapshot")
        if not isinstance(confirmed, dict):
            return False, None
        try:
            if not isinstance(confirmed["workspace"]["path"], str) or not _engine.rr._same_workspace_path(confirmed["workspace"]["path"], self.repo_path):
                return False, {}
            shown = {key: _engine.rr.decode_repair_snapshot(plan) for key, plan in confirmed["plans"].items()}
        except (AttributeError, KeyError, TypeError, _engine.SchemaValidationError):
            return False, {}  # an unreadable confirmation authorizes no repair path
        allow = (selection.get("allow_repair_effort_step_up") is True
                 and confirmed.get("allow_repair_effort_step_up") is True)
        return allow, shown

    def _check_repair_control(self, run_id: str, *, settling: bool | str = False) -> None:
        if (settling and self.store.get_run(run_id)["status"] == _engine.RunStatus.PAUSED
                and not self.store.is_stop_requested(run_id) and (settling == "merge" or self._phase_stopped(run_id))):
            return
        self._check_dispatch_pause(run_id)
        if self.store.get_run(run_id)["status"] not in (_engine.RunStatus.PENDING, _engine.RunStatus.PLANNING, _engine.RunStatus.RUNNING):
            raise _engine.RunLimitPause()

    def _repair_plan(self, node: _engine.NodeKey) -> _engine.TaskSpec | _engine.MilestoneSpec:
        if (self.store.repair_contract(node.run_id) != _engine.Contract.V1
                or Path(self.store.get_run(node.run_id)["repo_path"]).resolve() != self.repo_path):
            raise _engine.SchemaValidationError("Wrong repair contract or workspace")
        if node.node_kind == "task":
            return _engine.TaskSpec.from_dict(json.loads(self.store.get_task(node.run_id, node.target_id)["spec_json"]))
        plan = next(m for m in self.store.get_milestones(node.run_id) if m["id"] == node.target_id)
        tasks = [_engine.TaskSpec.from_dict(json.loads(t["spec_json"]))
                 for t in self.store.get_tasks(node.run_id, node.target_id)]
        return _engine.MilestoneSpec(node.target_id, plan["title"], gate_commands=json.loads(plan["gate_commands_json"]),
                             tasks=tasks)

    def repair_scope(
        self, state: _engine.rr.NodeState, workdir: Path, *, grants: tuple[_engine.rr.ExactGrant, ...] = (),
        operations: Mapping[str, _engine.rr.RepairOperation] | None = None,
    ) -> _engine.rr.RepairScope | _engine.rr.ScopeRequest:
        """Only the host supplies approved grants. Operations never add paths to a finding."""
        node = state.node
        spec = self._repair_plan(node)
        events = self.store.get_events(node.run_id, limit=-1)
        milestone = isinstance(spec, _engine.MilestoneSpec)
        patterns, fallback = [], []
        before = state.candidate
        delivered = set(_engine.git_ops.delivery_paths(workdir, before))
        for task in spec.tasks if milestone else [spec]:
            paths = _engine.diagnosis.task_overlay(events, task.id, task.allowed_paths).allowed_paths
            patterns.extend(paths)
            if not paths:
                child = self.store.get_repair_state(_engine.NodeKey(node.run_id, "task", task.id)) if milestone else state
                eligible = delivered
                if child:
                    # No grant can expand a later scope. Intersect the initial
                    # task contribution, its final delta, and the parent delta.
                    initial = child.rounds[0].input_candidate if child.rounds else child.candidate
                    eligible = eligible.intersection(_engine.git_ops.delivery_paths(workdir, initial))
                    if initial != child.candidate:
                        eligible.intersection_update(_engine.git_ops.delivery_paths(workdir, child.candidate))
                    if not milestone or not eligible:
                        fallback.extend(sorted(eligible))
                        continue
                deliveries = [e for e in events if e["kind"] == "task_passed" and e["milestone_id"] == spec.id]
                record = next((e for e in reversed(deliveries) if e["task_id"] == task.id), None)
                receipt = _engine.evidence._payload(record) if record else {}
                sha = receipt.get("commit_sha")
                if not sha and child:
                    fallback.extend(sorted(eligible))
                elif not sha and len(spec.tasks) == 1:
                    initial = state.rounds[0].input_candidate if state.rounds else before
                    fallback.extend(p for p in _engine.git_ops.delivery_paths(workdir, initial) if p in delivered)
                elif sha and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha) and sha != before.base_sha:
                    # Old receipts have only a tip. An earlier task at the same
                    # tip already owns that squash, so this delivery was empty.
                    if (receipt.get("merge_base_sha") == sha or any(
                            e["id"] < record["id"] and _engine.evidence._payload(e).get("commit_sha") == sha
                            for e in deliveries)):
                        continue
                    _engine._run_git(workdir, ["merge-base", "--is-ancestor", before.base_sha, sha])
                    _engine._run_git(workdir, ["merge-base", "--is-ancestor", sha, before.candidate_sha])
                    history = _engine.git_ops._run_git(workdir, ["rev-list", "--parents", "-n", "1", sha, "--"])
                    commits = history.stdout.split()
                    if len(commits) != 2 or commits[0] != sha:
                        raise _engine.SchemaValidationError("Expected a single-parent squash delivery")
                    parent = commits[1]
                    if receipt.get("merge_base_sha", parent) != parent:
                        raise _engine.SchemaValidationError("Delivery parent differs from registered integration")
                    changed = _engine.git_ops._git_paths(workdir, ["diff", "--no-renames", "--name-only", "-z",
                                                           parent, sha, "--"])
                    fallback.extend(p for p in changed if p in eligible)
        shared, copies = _engine.git_ops.effective_worktree_presets(self.cfg.worktree)
        outer = _engine.rr.OuterScope(tuple(patterns), tuple(dict.fromkeys(fallback)),
                              tuple(g for g in grants if g.node == node and g.cycle == state.cycle),
                              tuple(shared + copies))
        baseline = _engine.rr.RepairBaseline(before, len(state.rounds) + 1)
        tracked = set(_engine.git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", before.tree_sha]))
        entries = []
        approved = {(g.issue_id, g.path): g.operation for g in outer.grants}
        for issue in state.unresolved:
            finding = issue.finding
            if finding.tier != "blocking":
                raise _engine.SchemaValidationError("Unexpected nonblocking repair")
            related = (_engine.rr.RelatedPath(finding.file, finding.message), *finding.related_paths)
            renamed = {p.path for p in related if approved.get((issue.id, p.path)) == "rename"}
            for path in related:
                default = "modify" if path.path in tracked else "create"
                prior = approved.get((issue.id, path.path))
                if prior == "rename" and (len(renamed & tracked) != 1 or len(renamed - tracked) != 1):
                    prior = None
                if prior == "delete" and path.path not in tracked or prior in ("modify", "create") and prior != default:
                    prior = None
                op = (operations or {}).get(path.path, prior or default)
                entries.append(_engine.rr.RepairPath(issue.id, path.path, op, path.reason))
        _engine.git_ops._guard_repair_paths(workdir, (p.path for p in entries), before.tree_sha)
        missing = tuple(p for p in entries if not outer.permits(before, p.path, p.operation, p.issue_id))
        if missing:
            # A rename must survive approval as a pair even when one end is in the original scope.
            renames = {p.issue_id for p in missing if p.operation == "rename"}
            if renames:
                missing = tuple(p for p in entries if p in missing or p.operation == "rename" and p.issue_id in renames)
            # A grant cannot make a protected path or malformed operation safe.
            proposed = tuple(_engine.rr.ExactGrant(node, state.cycle, p.path, p.operation, p.issue_id) for p in missing)
            _engine.rr.RepairScope(baseline, replace(outer, grants=outer.grants + proposed),
                           tuple(i.id for i in state.unresolved), tuple(entries))
            return _engine.rr.ScopeRequest(baseline, missing)
        scope = _engine.rr.RepairScope(baseline, outer, tuple(i.id for i in state.unresolved), tuple(entries))
        _engine.git_ops.validate_repair_paths(workdir, scope)
        return scope

    def _audit_retry_candidate(self, candidate: _engine.rr.Candidate, spec: _engine.TaskSpec | _engine.MilestoneSpec,
                               task_id: str | None, mid: str) -> None:
        from .unattended_audit import audit_retry, plan_fingerprint

        node = candidate.node
        events = self.store.get_events(node.run_id, limit=-1)
        cycle, retry = _engine.diagnosis.node_retry(events, node.node_kind, node.target_id)
        if cycle != candidate.cycle or retry.get("source") != "auto_apply":
            return
        before = candidate.base_sha
        prior_cycle, _ = _engine.diagnosis.node_retry(
            (e for e in events if e["id"] < cycle), node.node_kind, node.target_id)
        scope_id = retry["applied"]["scope_extension_event_id"]
        added = []
        for event in reversed(events):
            if event["id"] == scope_id and event["task_id"] == task_id:
                added = _engine.evidence._payload(event)["added_paths"]
            if event["task_id"] != task_id or event["milestone_id"] != mid:
                continue
            if event["kind"] == "auto_retry_audit" and event["id"] > cycle:
                if _engine.evidence._payload(event)["after_sha"] == candidate.candidate_sha:
                    return
            if event["kind"] == "gate_commands_finished" and prior_cycle < event["id"] < cycle:
                before = _engine.evidence._payload(event)["candidate"]["candidate_sha"]
                break
        tasks = [spec] if task_id else spec.tasks
        paths = []
        if all(t.allowed_paths for t in tasks):
            paths = [p for t in tasks for p in _engine.diagnosis.effective_allowed_paths(
                t.allowed_paths, (e for e in events if e["id"] < (scope_id or cycle)), t.id)]
        audit = audit_retry(self.repo_path, before, candidate.candidate_sha, paths, added_paths=added)
        if digest := retry.get("plan_commands_sha256"):
            if plan_fingerprint(self.store.get_run(node.run_id)["plan_path"]) != digest:
                audit.update(plan_commands_changed=True, red=True)
        self.store.log_event(node.run_id, "auto_retry_audit", task_id=task_id, milestone_id=mid,
                             payload={**audit, "retry_event_id": cycle, "candidate_id": candidate.candidate_id})

    async def validate_candidate(
        self, candidate: _engine.rr.Candidate, workdir: Path, *, require_receipts: bool = False,
    ) -> _engine.evidence.GateEvidence:
        """M5 entry for sealed normal and conflict commits. Never advance a target ref."""
        node = candidate.node
        spec = self._repair_plan(node)
        milestone = isinstance(spec, _engine.MilestoneSpec)
        commands = spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else []
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(node.run_id, node.target_id)["milestone_id"]
        validation = _engine.rr.ValidationRound(candidate, uuid.uuid4().hex, tuple(commands))
        attachment, common, _ = _engine.git_ops._check_sealed_candidate_checkout(workdir, candidate)
        if common != _engine.git_ops.repair_checkout(self.repo_path)[0]:
            raise _engine.GitError("Wrong candidate repository")
        if candidate.cycle and self.store.unattended_snapshot(node.run_id):
            self._audit_retry_candidate(candidate, spec, task_id, mid)
        verified_source: str | None = None
        if commands:
            timeout = max(self.cfg.policies.gate_timeout_sec,
                          _engine.diagnosis.extended_gate_timeout(self.store.get_events(node.run_id, limit=-1)) or 0)
            isolated = self._worktree_root() / ("gate-" + validation.gate_suite_id)
            owner = f"pid:{os.getpid()}:{_engine._get_process_creation_marker(os.getpid())}:{validation.gate_suite_id}"
            gate_owner = dict(candidate=asdict(candidate), gate_suite_id=validation.gate_suite_id, execution_owner=owner)
            _engine.git_ops.create_worktree(self.repo_path, isolated, None, candidate.candidate_sha)
            try:
                _engine.git_ops.apply_worktree_presets(self.repo_path, isolated, self.cfg.worktree)

                def check() -> str:
                    isolated_attachment, isolated_common, _ = _engine.git_ops._check_sealed_candidate_checkout(
                        isolated, candidate
                    )
                    if (isolated_attachment != "HEAD"
                            or _engine.git_ops.check_sealed_candidate(workdir, candidate) != attachment):
                        raise _engine.GitError("Gate checkout or source branch changed")
                    return _engine.evidence._checkout_digest(isolated_common, isolated, isolated_attachment)

                def start(index: int, total: int, command: str) -> Path:
                    # record_gate_started checks both sealed trees and HEAD attachments before writing the start event.
                    key = _engine.evidence.record_gate_started(
                        self.store, validation, index, total, command,
                        workdir=isolated, timeout_sec=timeout, milestone_id=mid,
                        source=workdir, owner=owner,
                        expected_attachment="HEAD", expected_source_attachment=attachment,
                    )
                    # A start notice precedes dispatch. After this claim, require the
                    # process completion record before recovering an abandoned checkout.
                    self.store.log_event(node.run_id, "gate_command_claimed", task_id=task_id, milestone_id=mid,
                                         payload=dict(gate_owner, index=index))
                    return self._runtime_dir(node.run_id) / "gates" / (key + ".log")

                with _engine.regression_source(gate_db=self.store.db_path, project=self.repo_path,
                                               scope=node.node_kind, credentials_path=self.credentials_path):
                    suite = await _engine.run_gate_suite(commands, workdir=isolated, timeout_sec=timeout,
                                                       on_command_start=start, capture_command_errors=True)
                isolated_checkout = check()
                verified_source = _engine.evidence._checkout_digest(common, workdir, attachment)
                self.store.log_event(node.run_id, "gate_commands_finished", task_id=task_id, milestone_id=mid,
                                     payload=dict(gate_owner, passed=bool(suite.passed and len(suite.results) == len(commands)
                                         and all(_engine.evidence.receipt_payload(node.node_kind, node.target_id, r)["passed"]
                                                 for r in suite.results))))
                _engine.record_gate_receipts(self.store, node.run_id, node.node_kind, node.target_id, suite.results,
                                     milestone_id=mid, validation=validation, workdir=isolated,
                                     _verified_checkout=isolated_checkout)
                results = [replace(r, passed=False) if not _engine.evidence.receipt_payload(
                    node.node_kind, node.target_id, r)["passed"] else r for r in suite.results]
                if not suite.passed or any(not r.passed for r in results):
                    raise _engine.RepairGateFailed(_engine.GateSuiteResult(False, results))
            finally:
                _engine.git_ops.remove_worktree(self.repo_path, isolated, allow_detached=True, force=True,
                                        worktree_settings=self.cfg.worktree)
        return _engine.evidence.index_gate_suite(
            validation, self.store.get_events(node.run_id, limit=-1),
            workdir=workdir, require_receipts=require_receipts,
            expected_attachment=attachment, _verified_source=verified_source,
        )

    def _read_repair_receipt(self, row: dict, baseline: _engine.rr.RepairBaseline) -> tuple[_engine.rr.RepairReceipt, bytes]:
        key = row.get("evidence_key", "")
        if not re.fullmatch(r"repair/[0-9a-f]{32}", key):
            raise _engine.RepairStopped("invalid_receipt_key")
        root = self._runtime_dir(baseline.candidate.node.run_id)
        path = root / (key + ".json")
        try:
            if path.resolve().parent != root.resolve() / "repair" or path.is_symlink():
                raise _engine.RepairStopped("wrong_receipt_path")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != row.get("details_digest"):
                raise _engine.RepairStopped("changed_repair_receipt")
            raw = json.loads(data)["receipt"]
            receipt = _engine.rr.RepairReceipt(baseline, tuple(_engine.rr.RepairItem(**{**r, "files": tuple(r["files"])})
                                                       for r in raw["repairs"]))
            if raw["baseline"] != asdict(baseline):
                raise _engine.RepairStopped("changed_repair_baseline")
        except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
            raise _engine.RepairStopped("unreadable_repair_receipt") from exc
        return receipt, data

    def _verify_milestone_attempt(self, rid, mid, result, workdir):
        state = self.store.get_repair_state(_engine.NodeKey(rid, "milestone", mid))
        if state and _engine.rr.registered_dispatch(state):
            _engine.git_ops.check_sealed_candidate(workdir, state.candidate)
            self.store.log_event(rid, "phase_repair_unchanged", milestone_id=mid,
                                 payload=dict(call_id=result.call_id, status=result.status))

    def _paused_repair_calls(self, state, item, events, history) -> list:
        """Take only the settled, proven unchanged suffix of a registered repair."""
        if not item:
            return []
        calls = unchanged_attempts(events, history, state, item, _engine._REPAIR_NOT_STARTED)
        return [_engine.rr.RepairAttempt(c["attempt"], c["provider"] + ":" + c["model"], c["artifact_key"])
                for c in calls]

    async def _integrate_milestone(
        self, active: _engine.rr.NodeState, workdir: Path, source: str, target: str, before: str,
        output: _engine.rr.Candidate, staged: _engine.rr.RepairRound | None = None,
    ) -> tuple[_engine.rr.NodeState, _engine.rr.Candidate]:
        """Preview just the current increment. Preserve the delivery base for full re-review."""
        node = active.node
        async with self._merge_lock:
            self._check_repair_control(node.run_id, settling="merge")  # a finished write outlives any pause
            local = (output if output.base_sha == before else
                     replace(output, candidate_id=uuid.uuid4().hex, base_sha=before))
            if active.current_rounds:
                item = replace(staged or active.current_rounds[-1], output_candidate=local)
                preview = _engine.rr.apply_round(active, item)
            else:
                preview = replace(active, candidate=local, gate_suite=None)
            ids = tuple(d["deferral_id"] for d in self.store.open_scope_deferrals(node.run_id, node.target_id))
            facts = _engine.rr.ProgressFacts(local, (), None, (), ids, local if staged else None)
            _engine.git_ops.seal_candidate_ref(self.repo_path, local)
            recorded, facts, proof, _ = await self._publish_candidate(
                preview, facts, _engine.rr.MergePath.INTERNAL, workdir, source, target,
                f"fix({node.target_id}): integrate repair", node.target_id, {}, active=active)
            intent = recorded.merge_intent
            ready = _engine.rr.prepare_merge(preview, facts, intent)
            # Squash integration changes the commit identity, never the checked tree.
            _engine._run_git(workdir, ["update-ref", intent.source_ref, proof.result_sha, intent.source_sha])
            integrated = self._integrated_candidate(active, intent, proof.result_sha)
            _engine.git_ops.check_sealed_candidate(workdir, integrated)
            _engine.git_ops.seal_candidate_ref(self.repo_path, integrated)
            return self.store.finish_internal_merge(recorded, integrated, scoped=bool(staged),
                                                    preview=ready, facts=facts), integrated

    def _milestone_targets(
        self, state: _engine.rr.NodeState, events: list[dict[str, Any]], *, offset: int = 0, everyone: bool = False,
    ) -> tuple[_engine.rr.RepairTarget, ...]:
        """Ordinary fixes and round zero use the same authority as scoped milestone writers."""
        snapshot = _engine.rr.decode_repair_snapshot(self._repair_snapshots(state.node.run_id)["milestone:"])
        if not _engine.rr._same_workspace_path(snapshot.authorization.workspace, self.repo_path):
            raise _engine.RepairStopped("wrong_milestone_workspace")
        call = _engine._RepairCall(state, snapshot, "", _engine.TaskTier.CRITICAL, (), None, None,
                                   active=state if offset else None, offset=offset, quota_resume=bool(offset))
        route = self._repair_route(call, events, set())
        auth = route.authorization
        primary = _engine.rr._primary_seat(auth, True)
        if not primary or route.control:
            raise _engine.RepairStopped("milestone_authority_unavailable")
        seats = (primary,) if _engine.rr._locked(primary, auth.seats, True) else _engine.rr._execution_seats(auth)
        authorized = tuple(dict.fromkeys(
            seat.target for seat in seats
            if seat.target.role == "critical_executor" and _engine._retained_repair_seat(self.cfg, seat)
        ))
        targets = authorized if everyone else tuple(t for t in authorized if route.availability.get(t) == "ready")
        if not targets:
            maximum = self.cfg.policies.max_quota_sleep_sec
            cooling = [(self.store.get_provider_cooldown(t.provider), t) for t in authorized
                       if route.availability.get(t) == "cooldown"]
            targets = tuple(t for seconds, t in sorted(cooling, key=lambda p: p[0]) if 0 <= seconds <= maximum)
        if not targets:
            raise self._quota_stop(authorized) or _engine.RepairStopped("milestone_writer_unavailable")
        return targets

    @staticmethod
    def _repair_review_data(
        state: _engine.rr.NodeState, delta: _engine.rr.DeltaManifest, receipt: _engine.rr.RepairReceipt,
        gates: _engine.evidence.GateEvidence, workdir: Path, children: tuple[_engine.rr.NodeState, ...],
    ) -> tuple[_engine.rr.CandidateEvidence, dict[str, str]]:
        current = delta.candidate
        delivery = _engine.git_ops.delivery_paths(workdir, current)
        paths = set(delivery)
        for issue in _engine.rr._issue_index(state, children).values():
            paths.add(issue.finding.file)
            paths.update(p.path for p in issue.finding.related_paths)
        tracked = set(_engine.git_ops._git_paths(workdir, ["ls-tree", "-r", "--name-only", "-z", current.tree_sha]))
        sources = {p: _engine.git_ops.repair_source(workdir, current.tree_sha, p)
                   for p in paths & tracked if p not in {f.path for f in delta.files}}
        material, artifacts = _engine.rr.repair_artifacts(state, delta, receipt, gates.suite, gates.refs,
                                                 candidate_files=sources, delivery=delivery)
        return material, artifacts

    def _repair_review_notes(
        self, origin: _engine.rr.NodeState, children: tuple[_engine.rr.NodeState, ...], events: list[dict[str, Any]],
        current: _engine.rr.Candidate,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        node = origin.node
        milestone = node.node_kind == "milestone"
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(node.run_id, task_id)["milestone_id"]
        limitations = tuple(dict.fromkeys(f.message for s in (origin, *children) for a in s.reviews
                                          for f in a.review.blocking_issues if f.tier == "known_limitation"))
        approvals = tuple(p["note"] for e in events if e["kind"] == "human_decision"
                          and e["task_id"] == task_id and e["milestone_id"] == mid
                          and (p := _engine.evidence._payload(e)).get("decision") == "approve"
                          and p.get("decision_kind") == ("milestone_amendment" if milestone else "task_scope_amendment")
                          and p.get("candidate_sha") == current.candidate_sha and p.get("note"))
        return approvals, limitations

    async def run_scoped_repair(
        self, node: _engine.NodeKey, workdir: Path, *, max_chars: int,
        grants: tuple[_engine.rr.ExactGrant, ...] = (), operations: Mapping[str, _engine.rr.RepairOperation] | None = None,
        regression: _engine.rr.RegressionProof | None = None,
        integration: tuple[str, str] | None = None,
        gate_failure: str = "", _quota_resume: bool = False,
        _resumed_heal: tuple[_engine.rr.Candidate, tuple[_engine.rr.RepairAttempt, ...], str] | None = None,
    ) -> _engine.evidence.ReviewSample | _engine.rr.ScopeRequest:
        """Execute one v1 rejection through mechanical validation. M5 owns review dispatch and merge."""
        rid = node.run_id
        origin = self.store.get_repair_state(node)
        if not origin or not _engine.rr.repair_trigger(origin) or not origin.unresolved:
            raise _engine.RepairStopped("no_pending_rejection")
        # Human-confirmed exact paths for this node and cycle, re-verified from the stored request.
        grants = tuple(dict.fromkeys((*grants, *self.store.repair_grants(node))))
        spec = self._repair_plan(node)
        milestone = isinstance(spec, _engine.MilestoneSpec)
        task_id = None if milestone else node.target_id
        mid = node.target_id if milestone else self.store.get_task(rid, task_id)["milestone_id"]
        current = origin.candidate
        if _resumed_heal:
            item = _engine.rr.registered_dispatch(origin)
            current, prior_attempts, failure = _resumed_heal
            if (milestone != bool(integration) or not item or not item.issue_ids or not prior_attempts
                    or current.node != node or current.cycle != origin.cycle or not failure):
                raise _engine.RepairStopped("unconfirmed_gate_heal")
            # Recreate the original scope and routing input. The persisted state still
            # holds the first charge and will reserve only the missing mechanical attempt.
            origin = replace(origin, rounds=origin.rounds[:-1], repairs_used=origin.repairs_used - 1)
        try:
            _engine.git_ops.require_repair_worktree(self.repo_path, workdir)
        except (_engine.GitError, OSError, ValueError) as exc:
            raise _engine.RepairStopped("repair_requires_isolated_checkout") from exc
        attachment = _engine.git_ops.check_sealed_candidate(workdir, current)
        if task_id:
            registered = self.store.get_task(rid, task_id)
            if ((registered["worktree_path"] and Path(registered["worktree_path"]).resolve() != workdir.resolve())
                    or (registered["branch_name"] and attachment != "refs/heads/" + registered["branch_name"])):
                raise _engine.RepairStopped("wrong_repair_worktree")
        scope = self.repair_scope(origin, workdir, grants=grants, operations=operations)

        def report(result: str, **fields: Any) -> dict[str, Any]:
            operation = uuid.uuid4().hex
            details = {k: fields.pop(k) for k in ("receipt", "missing", "reason") if k in fields}
            if details:
                directory = self._runtime_dir(rid) / "repair"
                directory.mkdir(exist_ok=True)
                if directory.resolve().parent != self._runtime_dir(rid).resolve():
                    raise _engine.SchemaValidationError("Unsafe repair evidence directory")
                key = fields.setdefault("evidence_key", "repair/" + operation)
                data = json.dumps(details, ensure_ascii=False).encode()
                with (directory / (key.split("/")[1] + ".json")).open("xb") as stream:
                    stream.write(data)
                fields["details_digest"] = hashlib.sha256(data).hexdigest()
            return dict(node_kind=node.node_kind, target_id=node.target_id, baseline=asdict(scope.baseline),
                        candidate=asdict(current), cycle=origin.cycle, operation_id=operation,
                        issue_ids=[i.id for i in origin.unresolved],
                        repairs_used=self.store.get_repair_state(node).repairs_used, result=result, **fields)

        def log(result: str, *, terminal: bool = False, **fields: Any) -> None:
            checked = report(result, **fields)
            if terminal and self.store.finish_failed_repair(self.store.get_repair_state(node), mid, checked):
                return
            self.store.log_event(rid, "repair_scope_checked", task_id=task_id, milestone_id=mid, payload=checked)

        if isinstance(scope, _engine.rr.ScopeRequest):
            log("authorization_required", file_count=len(scope.missing), missing=[asdict(p) for p in scope.missing])
            return scope
        events = self.store.get_events(rid, limit=-1)
        hashes = {_engine.evidence._payload(e).get("rfc_sha256") for e in events if e["kind"] == "repair_started"}
        if len(hashes) != 1 or not all(hashes):
            raise _engine.SchemaValidationError("Missing or inconsistent repair snapshot")
        digest = hashes.pop()
        recorded = self.store.get_run(rid).get("rfc_snapshot_path")
        text = _engine.evidence.read_repair_rfc(self._runtime_dir(rid), digest, recorded)
        sections, clauses = _engine.evidence._repair_sections(text)
        specs = spec.tasks if milestone else [spec]
        criteria = _engine.evidence.repair_criteria(digest, sections, clauses, specs)
        children = tuple(child for t in spec.tasks if
                         (child := self.store.get_repair_state(_engine.NodeKey(rid, "task", t.id)))) if milestone else ()
        goal = "\n".join([spec.title, *(f"{t.id} {t.title}\n{t.description}" for t in specs)])
        bindings = tuple(_engine.CriterionBinding(f"AC-{i}", i, text, item["gate_commands"], item["source"], True)
                         for (i, text), item in _engine.evidence._confirmed_bindings(events).items())
        approvals, limitations = self._repair_review_notes(origin, children, events, current)
        commands = tuple(spec.gate_commands if milestone else [spec.verify_cmd] if spec.verify_cmd else [])
        template = self._load_prompt_template(_engine.RoleConfig("repair", "", "", "prompts/repair_v1_worker.md")).strip()
        if not template:
            raise _engine.RepairStopped("missing_repair_template")
        limit = (self._milestone_limit(self.store.get_repair_state(node)) if milestone else
                 spec.max_self_heal if spec.max_self_heal is not None
                 else self.cfg.policies.max_self_heal_attempts)
        gate_result = gate_failure or json.dumps([_engine.evidence._payload(e) for e in events if e["kind"] == "gate_receipt"
                                  and origin.gate_suite and _engine.evidence._payload(e).get("gate_suite_id")
                                  == origin.gate_suite.gate_suite_id], ensure_ascii=False)
        attempts = ()
        if _resumed_heal:
            attempts = prior_attempts
            if not _quota_resume or current != origin.candidate:
                gate_result = failure
        try:
            while True:
                state = self.store.get_repair_state(node)
                data = _engine.rr.repair_worker_input(state, scope, tuple(criteria.values()), goal=goal,
                                              gate_result=gate_result, children=children, bindings=bindings,
                                              approvals=approvals, known_limitations=limitations, commands=commands,
                                              acceptance_sections=tuple(sections["acceptance"]))
                prompt = json.dumps(data, ensure_ascii=False)
                if len(template) + len(prompt) + 7 > max_chars:
                    raise _engine.evidence.MaterialTooLarge("Repair prompt requires manual split")

                def unchanged() -> bool:
                    return (_engine.git_ops.check_sealed_candidate(workdir, current) == attachment
                            and self.repair_scope(origin, workdir, grants=grants, operations=operations) == scope)

                result, _ = await self.invoke_repair(
                    node, prompt=prompt, workdir=workdir, artifact_key="repair_" + uuid.uuid4().hex,
                    allowed_files=scope.allowed_files, unchanged=unchanged, regression=regression,
                    _origin=origin, _template=template, _offset=len(attempts), _heal_limit=limit,
                    _quota_resume=_quota_resume)
                _quota_resume = False
                state = self.store.get_repair_state(node)
                item = state.rounds[-1]
                events = self.store.get_events(rid, limit=-1)
                calls = [_engine.evidence._payload(e) for e in events if e["kind"] == "role_invoked"]
                attempts = tuple(_engine.rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                                 for p in calls if p.get("purpose") == node.node_kind + "_repair"
                                 and p.get("target_id") == node.target_id and p.get("cycle") == origin.cycle
                                 and p.get("round") == item.round and p.get("candidate_id") == origin.candidate.candidate_id)
                if (not attempts or result.invalid_utf8 or result.output_truncated or result.exit_code != 0
                        or _engine._run_git(workdir, ["rev-parse", "--symbolic-full-name", "HEAD"]).stdout.strip() != attachment):
                    raise _engine.RepairStopped("untrusted_repair_output")
                receipt = _engine.rr.validate_repair_receipt(result.text, scope)
                if any(row.action == "blocked" for row in receipt.repairs):
                    log("blocked", terminal=True, receipt=asdict(receipt))
                    raise _engine.RepairStopped("blocked")
                _engine._run_git(workdir, ["merge-base", "--is-ancestor", current.candidate_sha, "HEAD"])
                delta = _engine.git_ops.commit_repair_changes(workdir, "Repair " + node.target_id, scope, receipt,
                                                      candidate_id=uuid.uuid4().hex)
                if delta.candidate.tree_sha == current.tree_sha:
                    raise _engine.RepairStopped("no_effective_increment")
                if integration:
                    # Seal the worker's receipt before the internal Git transaction. A crash
                    # after its CAS must not authorize another writer for this same round.
                    log("integration_ready", receipt=asdict(receipt), source_sha=delta.candidate.candidate_sha,
                        source_tree=delta.candidate.tree_sha, attempts=[asdict(a) for a in attempts])
                    staged = replace(item, attempts=attempts, output_candidate=delta.candidate,
                                     receipt_key="repair/" + delta.candidate.candidate_id,
                                     changed_paths=tuple(p for f in delta.files for p in f.paths))
                    state, integrated = await self._integrate_milestone(
                        state, workdir, *integration, current.candidate_sha, delta.candidate, staged)
                    delta = replace(delta, candidate=integrated)
                    if _engine.git_ops.collect_repair_delta(workdir, scope.baseline, integrated) != delta:
                        raise _engine.RepairStopped("changed_integration")
                    self._check_repair_control(rid, settling=True)
                current = delta.candidate
                try:
                    gates = await self.validate_candidate(current, workdir, require_receipts=bool(
                        milestone and self.store.open_scope_deferrals(rid, mid)))
                except _engine.RepairGateFailed as exc:
                    charge = next(p for p in reversed(calls) if p.get("artifact_key") in
                                  {a.artifact_key for a in attempts} and (p["attempt"] == 1 or p.get("self_heal")))
                    used = state.repairs_used if milestone else self.store.get_task(rid, task_id)["self_heal_count"]
                    parked = {}
                    # Another call may settle the last slot during any wait before the next dispatch.
                    if task_id and not exc.suite.environment_error and used < limit:
                        _engine.git_ops.seal_candidate_ref(self.repo_path, current)
                        parked = dict(heal_revision=state.revision, attempts=[asdict(a) for a in attempts],
                                      reason=str(exc))
                    log("gate_failed", terminal=not exc.suite.environment_error and used >= limit,
                        receipt=asdict(receipt), charge_id=charge["call_id"],
                        environment_error=bool(exc.suite.environment_error), **parked)
                    if parked:
                        await _engine.wait_for_settlement(self.store, rid, self._phase_calls)
                        self._check_repair_control(rid)
                    if milestone and exc.suite.environment_error:
                        if charge.get("self_heal"):
                            if not self.store.void_repair_heal(state, charge["call_id"], "gate_environment"):
                                raise _engine.RepairStopped("stale_heal_charge") from exc
                        else:
                            self.store.commit_repair(
                                node, replace(item, billing_status="voided", void_reason="gate_environment"),
                                expected_revision=state.revision, request_id=item.trigger_review_id,
                                operation_id="void-" + charge["call_id"])
                    if not exc.suite.environment_error and used >= limit and (milestone or self.store.unattended_snapshot(rid)):
                        closed = self.store.get_repair_state(node)
                        if not _engine.rr.registered_dispatch(closed):
                            await self._stop_repair_budget(closed, task_id, mid)
                    if exc.suite.environment_error or used >= limit:
                        raise
                    gate_result = str(exc)
                    continue
                if (not unchanged() or _engine.git_ops.collect_repair_delta(workdir, scope.baseline, current) != delta):
                    raise _engine.RepairStopped("changed_candidate")
                material, artifacts = self._repair_review_data(state, delta, receipt, gates, workdir, children)
                selection = _engine.select_required_issues(state, material, {}, children)
                request = _engine.ReviewRequest(uuid.uuid4().hex, current, node.node_kind, selection.required_issue_ids,
                                        material.refs, selection.reused, no_commands=not commands)
                sample = _engine.evidence.ReviewSample(request, spec, digest, material, artifacts, max_chars, recorded=recorded,
                                               workdir=workdir, bindings=bindings, approvals=approvals,
                                               known_limitations=limitations)
                sample.indexed_artifacts(self.store.get_events(rid, limit=-1))
                key = "repair/" + current.candidate_id
                completed = replace(item, attempts=attempts, output_candidate=current, receipt_key=key,
                                    changed_paths=tuple(p for f in delta.files for p in f.paths))
                checked = report("pending_review", receipt=asdict(receipt), evidence_key=key,
                                 evidence_digest=_engine.evidence.evidence_digest(material), file_count=len(delta.files),
                                 block_count=sum(len(f.blocks) for f in delta.files))
                self._seal_repair(state, completed, checked, mid)
                return sample
        except (_engine.SchemaValidationError, _engine.GitError, _engine.RepairStopped) as exc:
            if str(exc) != "blocked" and not isinstance(exc, _engine.RepairGateFailed):
                log("rejected", terminal=True, violation=type(exc).__name__, reason=str(exc))
            raise

    def _seal_repair(self, state: _engine.rr.NodeState, completed: _engine.rr.RepairRound, checked: dict, mid: str) -> _engine.rr.NodeState:
        node = state.node
        _engine.git_ops.seal_candidate_ref(self.repo_path, completed.output_candidate)
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sealed = self.store.commit_repair(
                node, completed, operation_id=completed.receipt_key, expected_revision=state.revision,
                request_id=completed.trigger_review_id, _conn=conn)
            if not sealed:
                raise _engine.RepairStopped("stale_repair")
            self.store._log_event_in_conn(conn, node.run_id, "repair_scope_checked", milestone_id=mid,
                                          task_id=node.target_id if node.node_kind == "task" else None,
                                          payload=checked)
        return sealed

    def _milestone_limit(self, state: _engine.rr.NodeState) -> int:
        return milestone_budget(self.store.get_events(state.node.run_id, limit=-1), state)[0]

    async def _budget_decision(self, node: _engine.NodeKey, mid: str, candidate_sha: str | None, *, capped: bool = False) -> bool:
        marker = self.store.unattended_snapshot(node.run_id)
        if not marker:
            return False
        task = node.target_id if node.node_kind == "task" else None
        if marker.confirm_node_budget:
            await self._request_human_decision(
                node.run_id, mid, ("自动返工已达两次。请获授权的接管者核对原始证据并交还。批准仅重试验收，拒绝后暂停。"
                                   if capped else "修复额度已用完。批准后重试该节点，拒绝后暂停。"),
                task_id=task, candidate_sha=candidate_sha, reason="budget_exhausted")
            raise _engine._ReviewWaiting()
        await self._emit_attention(node.run_id, "failed", "error", "修复额度已用完",
                                   f"{node.target_id} 修复额度已用完。",
                                   "请获授权的接管者核对原始证据和两次返工记录后交还。" if capped else "请检查失败记录后手动重试或放弃。",
                                   milestone_id=mid, task_id=task)
        return True

    async def _stop_repair_budget(self, state: _engine.rr.NodeState, task_id: str | None, milestone_id: str) -> None:
        node = state.node
        transfer = {} if task_id else milestone_budget(self.store.get_events(node.run_id, limit=-1), state)[1]
        if not transfer:
            await self._budget_decision(node, milestone_id, state.candidate.candidate_sha)
        self.store.log_event(node.run_id, "repair_stopped", task_id=task_id, milestone_id=milestone_id,
                             payload=dict(reason="budget_exhausted", cycle=state.cycle, target_id=node.target_id,
                                          node_kind=node.node_kind, repairs_used=state.repairs_used,
                                          repair_limit=state.repair_limit, valid_rejects=state.valid_rejects,
                                          unresolved=[i.id for i in state.unresolved], **transfer))
        if transfer:
            await self._budget_decision(node, milestone_id, state.candidate.candidate_sha, capped=True)
        raise _engine.RepairStopped("budget_exhausted")

    async def invoke_repair(
        self, node: _engine.NodeKey, *, prompt: str, workdir: Path, artifact_key: str, allowed_files: tuple[str, ...],
        regression: _engine.rr.RegressionProof | None = None, unchanged: Callable[[], bool] | None = None,
        _origin: _engine.rr.NodeState | None = None, _template: str = "", _offset: int = 0, _heal_limit: int = 0,
        _quota_resume: bool = False,
    ) -> tuple[_engine.CLIResult, str]:
        """Dispatch a pending v1 rejection. The caller seals the round after checking the output.

        unchanged must prove the original candidate and workspace still match before a second call.
        """
        if self.store.repair_contract(node.run_id) != _engine.Contract.V1:
            raise _engine.SchemaValidationError("Repair dispatch requires repair_contract=1")
        state = self.store.get_repair_state(node)
        if not state or Path(self.store.get_run(node.run_id)["repo_path"]).resolve() != self.repo_path:
            raise _engine.SchemaValidationError("Invalid repair node or workspace")
        if not workdir.is_dir():
            raise NotADirectoryError(workdir)
        task_id = None
        milestone_id = node.target_id
        if node.node_kind == "task":
            row = self.store.get_task(node.run_id, node.target_id)
            spec = _engine.TaskSpec.from_dict(json.loads(row["spec_json"]))
            domain, tier = self._repair_domain(spec), spec.tier
            task_id, milestone_id = node.target_id, row["milestone_id"]
        else:
            domains = {_engine.scene_mode.classify_path(i.finding.file) if i.finding.file else "" for i in state.unresolved}
            domain, tier = (domains.pop() if len(domains) == 1 else ""), _engine.TaskTier.CRITICAL
        artifact_key = re.sub(r"[^a-zA-Z0-9_-]", "_", artifact_key)[:48] or "repair"
        self._check_repair_control(node.run_id)
        limits = _engine.compute_run_limit_state(self.store.get_events(node.run_id, limit=-1))
        if limits["reached"] is not None:
            await self._pause_for_limit(node.run_id, limits, role_name=spec.assignee_role if task_id else "critical_executor",
                                        task_id=task_id, milestone_id=milestone_id)
            raise _engine.RunLimitPause()
        if not allowed_files:
            raise _engine.RepairStopped("empty_scope")
        if _offset and (not _origin or not state.rounds or state.pending != _origin.pending
                        or state.rounds[-1].input_candidate != _origin.candidate
                        or state.rounds[-1].output_candidate or state.rounds[-1].billing_status != "charged"
                        or state.rounds[-1].allowed_files != allowed_files):
            raise _engine.RepairStopped("stale_self_heal")
        if _origin and not _offset and state != _origin:
            raise _engine.RepairStopped("stale_repair")
        limit = state.repair_limit if task_id else self._milestone_limit(state)
        if state.repairs_used >= limit and not (_offset and (task_id or _quota_resume)):
            await self._stop_repair_budget(state, task_id, milestone_id)
        plans = self._repair_snapshots(node.run_id)
        snapshot = _engine.rr.decode_repair_snapshot(plans[node.node_kind + ":" + (task_id or domain)])
        call = _engine._RepairCall(_origin or state, snapshot, domain, tier, allowed_files, regression, unchanged,
                           _template, state if _offset else None, _heal_limit, _offset, _quota_resume)
        return await self._invoke_role(
            node.run_id, snapshot.authorization.escalate_role, prompt, workdir, artifact_key, {},
            task_id=task_id, milestone_id=milestone_id, repair_call=call,
        )

    def _repair_route(
        self, call: _engine._RepairCall, events: list[dict[str, Any]], failed: set[_engine.rr.RepairTarget],
    ) -> _engine.rr.RepairRouting:
        state = call.state
        node = state.node
        milestone = node.node_kind == "milestone"
        frozen = call.snapshot
        auth = frozen.authorization
        primary = _engine.rr._primary_seat(auth, milestone)
        name = primary.target.role if primary else auth.escalate_role
        models = _engine.diagnosis.node_models(events, node.node_kind, node.target_id)
        manual = models.fix_model if milestone else models.execute_model
        retry = (_engine.diagnosis.milestone_retry_model(events, node.target_id) if milestone else
                 _engine.diagnosis.task_overlay(events, node.target_id, []).retry_model)
        # An explicit choice authorizes that exact target only, never a new automatic ladder.
        choices = []
        for source, spec in (("retry", retry), ("node", manual)):
            if spec:
                provider, _, model = spec.partition(":")
                try:
                    choices.append(_engine.rr.RepairSeat(_engine.rr.RepairTarget.from_spec(name, provider, model), source))
                except _engine.SchemaValidationError:
                    return _engine.rr.RepairRouting(auth, (), {}, control="permission", confirmed=frozen)
        if choices:
            auth = replace(auth, seats=(*choices, *auth.seats))
            slots = list(frozen.slots)
            for seat in choices:
                if not any(s.start == seat.target for s in slots):
                    slots.append(_engine.rr.RepairSlot(seat.target, (), (), (), seat.target.effort))
            frozen = replace(frozen, authorization=auth, slots=tuple(slots))
            if choices[0] not in _engine.rr._execution_seats(auth):
                # A non-executable override must not silently unlock the default.
                return _engine.rr.RepairRouting(auth, (), {}, control="permission", confirmed=frozen)

        writer = None
        tried = []
        voided = self._voided_heal_calls(events, node)
        completed = {(r.round, r.input_candidate.candidate_id) for r in state.current_rounds
                     if r.billing_status == "charged" and r.output_candidate}
        for event in events:
            if event["kind"] != "role_completed" or event["task_id" if not milestone else "milestone_id"] != node.target_id:
                continue
            data = json.loads(event["payload_json"])
            if data.get("purpose") == "task_execute" and not milestone:
                if data.get("cycle", 0) != state.cycle:
                    continue
            elif (call.active and data.get("purpose") == node.node_kind + "_repair"
                  and data.get("cycle") == state.cycle and data.get("round") == call.active.rounds[-1].round
                  and data.get("candidate_id") == state.candidate.candidate_id
                  and data.get("attempt", 0) <= call.offset):
                if data.get("call_id") in voided:
                    continue
                if call.quota_resume and (data["status"] == "rate_limited" or data.get("failure_kind") == "interrupted"):
                    continue
                if data["status"] != "ok":
                    failed.add(_engine.rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"]))
                    continue
            elif (data.get("purpose") != node.node_kind + "_repair" or data.get("cycle") != state.cycle
                  or (data.get("round"), data.get("candidate_id")) not in completed):
                continue
            if data.get("failure_kind") in _engine._REPAIR_NOT_STARTED or data["status"] in ("auth_failed", "rate_limited"):
                continue
            target = _engine.rr.RepairTarget.from_spec(data["role"], data["provider"], data["model"])
            tried.append(target)
            if data["status"] == "ok":
                writer = target

        if retry and not milestone and any(seat.shadowed_pin for seat in auth.seats):
            pin = _engine._active_pin(auth.seats, events, node.target_id)
            auth = replace(auth, seats=tuple(
                replace(seat, shadowed_pin=False) if seat.shadowed_pin and seat != pin else seat
                for seat in auth.seats))
            frozen = replace(frozen, authorization=auth)
        cfg = self.cfg
        statuses = self._repair_provider_states(cfg, auth.seats)

        active = replace(auth, seats=tuple(s for s in auth.seats if _engine._retained_repair_seat(cfg, s)))
        route = _engine.allocation.build_repair_routing(
            cfg, active, credentials_path=self.credentials_path, provider_states=statuses,
            domain=call.domain, tier=call.tier, writer=writer, tried=tuple(tried), confirmed=frozen,
        )
        available = {t: "unavailable" if t in failed else status for t, status in route.availability.items()}
        receipts = []
        if call.regression:
            for event in events:
                if event[node.node_kind + "_id"] != node.target_id:
                    continue
                if event["kind"] == "review_issues_updated":
                    accepted = json.loads(event["payload_json"])
                    if (accepted.get("node_kind") == node.node_kind and accepted.get("cycle") == state.cycle
                            and accepted.get("review_id") == call.regression.review_id):
                        break
                elif event["kind"] == "gate_receipt":
                    receipts.append(json.loads(event["payload_json"]))
        route = replace(route, authorization=auth, availability=available, regression=call.regression,
                        receipts=tuple(receipts))
        if retry and not _engine.rr._locked(choices[0], auth.seats, milestone):
            # A new retry origin may reach confirmed expert seats, never a new automatic rung.
            start = choices[0].target
            live = _engine.rr.preview_repair(route)
            current = next(s for s in live.slots if s.start == start)
            confirmed = {s.start for s in call.snapshot.slots if s.verified_capability and not s.unavailable_reason}
            experts = tuple(o for o in current.takeovers if o.target in confirmed)
            slots = tuple(replace(s, takeovers=experts,
                                  upgrades=tuple(dict.fromkeys((*s.upgrades, *experts))))
                          if s.start == start else s for s in frozen.slots)
            route = replace(route, confirmed=replace(frozen, slots=slots))
        return route

    @staticmethod
    def _voided_heal_calls(events: list[dict], node: _engine.NodeKey) -> set[str]:
        return {call_id for e in events if e["kind"] == "repair_heal_voided"
                and (p := _engine.evidence._payload(e)).get("target_id") == node.target_id and p.get("node_kind") == node.node_kind
                for call_id in p.get("call_ids", [p["call_id"]])}

    async def _invoke_repair_targets(
        self, call: _engine._RepairCall, prompt: str, workdir: Path, artifact_key: str, milestone_id: str | None,
        max_rate_limit_waits: int,
    ) -> tuple[_engine.CLIResult, str]:
        state = call.state
        node = state.node
        rid = node.run_id
        task_id = node.target_id if node.node_kind == "task" else None
        failed: set[_engine.rr.RepairTarget] = set()
        last_blocker = None
        active = call.active
        item = active.rounds[-1] if active else None
        wait_started = None
        waits = 0
        attempt = 1 + call.offset
        refundable = True
        heal_charge = None
        void_reason = ""
        stepped_up = took_over = False
        healing = bool(active) and (not call.quota_resume or any(
            p.get("self_heal") and p.get("cycle") == state.cycle and p.get("round") == item.round
            and p.get("target_id") == node.target_id for e in self.store.get_events(rid, limit=-1)
            if e["kind"] == "role_invoked" and (p := _engine.evidence._payload(e))))
        if active:
            prior_events = self.store.get_events(rid, limit=-1)
            voided = self._voided_heal_calls(prior_events, node)
            for event in prior_events:
                if event["kind"] != "repair_routing":
                    continue
                data = _engine.evidence._payload(event)
                if (data.get("phase") == "result"
                        and data.get("node_kind") == node.node_kind and data.get("target_id") == node.target_id
                        and data.get("cycle") == state.cycle and data.get("round") == item.round):
                    stepped_up |= bool(data.get("capability_upgrade"))
                    took_over |= bool(data.get("role_takeover"))
                    if (data.get("call_id") not in voided and data.get("status") in _engine._REPAIR_NOT_STARTED
                            and data.get("candidate_target")):
                        failed.add(_engine.rr.RepairTarget(**data["candidate_target"]))

        def choose(route: _engine.rr.RepairRouting) -> _engine.rr.RepairDecision:
            decision = _engine.rr.choose_repair(state, route, self_heal=healing)
            planned = decision.planned
            while decision.action == "wait":
                waiting = decision.wait_target or decision.planned
                remaining = self.store.get_provider_cooldown(waiting.provider)
                elapsed = time.monotonic() - wait_started if wait_started is not None else 0
                if waits < max_rate_limit_waits and elapsed + remaining <= self.cfg.policies.max_quota_sleep_sec + 0.01:
                    return replace(decision, planned=planned, wait_target=waiting)
                available = {t: "unavailable" if t.provider == waiting.provider else value
                             for t, value in route.availability.items()}
                route = replace(route, availability=available)
                decision = _engine.rr.choose_repair(state, route, self_heal=healing)
                if decision.action == "stop":
                    return replace(decision, reason="cooldown_exceeded", planned=planned)
            return decision

        def refund() -> None:
            nonlocal item
            if item and refundable and void_reason:
                if active:
                    if heal_charge and not self.store.void_repair_heal(active, heal_charge, void_reason):
                        raise _engine.RepairStopped("stale_heal_charge")
                    return
                if task_id:
                    current = self.store.get_repair_state(node)
                    if _engine.rr.registered_dispatch(current) != item or not self.store.void_unstarted_task(current):
                        raise _engine.RepairStopped("unverified_task_refund")
                    item = None
                    return
                self.store.commit_repair(
                    node, replace(item, billing_status="voided", void_reason=void_reason),
                    expected_revision=state.revision + 1, request_id=item.trigger_review_id,
                    operation_id=f"void-{state.cycle}-{item.round}-{state.revision}",
                )
                item = None

        while True:
            try:
                self._check_repair_control(rid)
            except _engine.RunLimitPause:
                refund()
                raise
            events = self.store.get_events(rid, limit=-1)
            limits = _engine.compute_run_limit_state(events)
            if limits["reached"] is not None:
                refund()
                await self._pause_for_limit(rid, limits, role_name=call.snapshot.authorization.escalate_role,
                                            task_id=task_id, milestone_id=milestone_id)
                raise _engine.RunLimitPause()
            route = self._repair_route(call, events, failed)
            decision = choose(route)
            option = decision.option
            target = option.target if option else decision.wait_target or decision.planned
            plan_id = uuid.uuid4().hex
            start = _engine.rr.repair_start(state, route, self_heal=healing)
            details = dict(
                routing_id=plan_id, node_kind=node.node_kind, target_id=node.target_id,
                candidate_id=state.candidate.candidate_id, cycle=state.cycle, round=len(state.rounds) + 1,
                valid_rejects=state.valid_rejects, repairs_used=state.repairs_used, repair_limit=state.repair_limit,
                reason=decision.reason, original_target=asdict(start) if start else None,
                writer=asdict(route.writer) if route.writer else None,
                planned_target=asdict(decision.planned) if decision.planned else None,
                candidate_target=asdict(target) if target else None, attempt=attempt,
            )
            if decision.reason == "regression":
                proof = call.regression
                details["regression"] = dict(review_id=proof.review_id, kind="change" if proof.changed_path else "check")
                if proof.changed_path:
                    details["regression"]["issue_id"] = proof.causal_issue(state)
                else:
                    details["regression"].update(previous_pass=proof.previous_pass, current_failure=proof.current_failure)

            def record(**fields: Any) -> None:
                self.store.log_event(rid, "repair_routing", task_id=task_id, milestone_id=milestone_id,
                                     payload={**details, **fields})

            record(phase="plan", status=decision.action)
            status = "cancelled"
            reason = decision.reason
            dispatched = False
            cfg = self.cfg
            try:
                writers = [s.target for s in _engine.rr._execution_seats(route.authorization)
                           if target and s.target.role == target.role]
                if not target or decision.action == "stop":
                    refund()
                    status = "stopped"
                    if reason in ("unavailable", "cooldown_exceeded"):
                        blocked, cause = last_blocker or (target.provider, "")
                        if cause == "auth_failed" and self.store.unattended_snapshot(rid):
                            self._raise_review_auth(cfg, blocked)
                        limited = cause == "rate_limited" or not cause and reason == "cooldown_exceeded"
                        raise self._quota_stop(writers, last=blocked if limited else "") or _engine.RepairStopped(reason)
                    raise _engine.RepairStopped(reason)
                if decision.action == "wait":
                    remaining = self.store.get_provider_cooldown(target.provider)
                    if wait_started is None:
                        wait_started = time.monotonic()
                    if remaining <= 0:
                        reason = "route_changed"
                        continue

                    def wake() -> bool:
                        self._check_repair_control(rid)
                        latest = self.store.get_events(rid, limit=-1)
                        return (_engine.compute_run_limit_state(latest)["reached"] is not None
                                or choose(self._repair_route(call, latest, failed)) != decision
                                or time.monotonic() - wait_started >= cfg.policies.max_quota_sleep_sec)

                    await self._wait_provider_cooldown(rid, target.provider, remaining, wake_check=wake)
                    waits += 1
                    status = "waited"
                    continue

                if target.provider not in cfg.providers or target.role not in cfg.roles:
                    reason = "route_changed"
                    continue
                provider = cfg.providers[target.provider]
                prefix = call.template or self._load_prompt_template(cfg.roles[target.role]).strip()
                full_prompt = f"{prefix}\n\n---\n\n{prompt}" if prefix else prompt

                def reserve(key: str) -> dict[str, Any] | None:
                    nonlocal dispatched, reason, item, active, heal_charge
                    self._check_repair_control(rid)
                    latest = self.store.get_events(rid, limit=-1)
                    if _engine.compute_run_limit_state(latest)["reached"] is not None:
                        raise _engine.RunLimitPause()
                    current = self._repair_route(call, latest, failed)
                    if (choose(current) != decision or cfg is not self.cfg
                            or current.authorization != route.authorization):
                        reason = "route_changed"
                        return None
                    if (attempt > 1 or call.template) and (not call.unchanged or call.unchanged() is not True):
                        reason = "unknown_write"
                        raise _engine.RepairStopped(reason)
                    if item is None:
                        item = _engine.rr.RepairRound(
                            len(state.rounds) + 1, _engine.rr.repair_trigger(state).review_id, state.candidate,
                            tuple(i.id for i in state.unresolved), call.allowed_files,
                            f"{decision.planned.provider}:{decision.planned.spec}", "charged",
                        )
                    payload = dict(
                        purpose=node.node_kind + "_repair", call_id=plan_id, artifact_key=key,
                        role=target.role, provider=target.provider, model=target.spec, attempt=attempt,
                        cycle=state.cycle, round=item.round, candidate_id=state.candidate.candidate_id,
                        review_id=item.trigger_review_id, node_kind=node.node_kind, target_id=node.target_id,
                    )
                    if call.template:
                        payload.update(template="prompts/repair_v1_worker.md", template_version=1,
                                       template_sha256=hashlib.sha256(call.template.encode()).hexdigest())
                    if active and not call.quota_resume and attempt == call.offset + 1:
                        payload.update(self_heal=True, heal_limit=call.heal_limit)
                    expected = active or (_engine.rr.apply_round(state, item) if attempt > 1 else state)
                    dispatched = self.store.register_repair_call(
                        expected, item, last_event=latest[-1]["id"], payload=payload,
                        task_id=task_id, milestone_id=milestone_id,
                    )
                    if not dispatched:
                        reason = "route_changed"
                        if attempt == 1:
                            item = None
                        return None
                    if payload.get("self_heal"):
                        heal_charge = plan_id
                    if active and payload.get("self_heal") and not task_id:
                        active = replace(active, revision=active.revision + 1, repairs_used=active.repairs_used + 1)
                    return payload

                res = await self._dispatch_provider(
                    rid, cfg, target.role, provider, target.spec, full_prompt, workdir, artifact_key,
                    record_role=True, task_id=task_id, milestone_id=milestone_id, preserve_artifacts=True,
                    recover_cli_startup_errors=True, skip_on_cooldown=True, reserve_repair=reserve,
                )
                if res is None or (not dispatched and res.failure_kind == "billing_skipped"):
                    reason = "route_changed"
                    continue
                status = res.failure_kind if res.failure_kind in _engine._REPAIR_NOT_STARTED else res.status
                if not dispatched and status in _engine._REPAIR_NOT_STARTED:
                    reason = status
                    failed.add(target)
                    continue
                if status == "ok":
                    self.store.reset_provider_backoff(target.provider, only_if_expired=True)
                    return res, f"{target.provider}:{target.spec}"
                if status == "rate_limited":
                    self.store.trigger_provider_cooldown(
                        target.provider, backoff_schedule=provider.cooldown_backoff_sec,
                        reason=res.failure_excerpt(240), explicit_wait_sec=res.retry_after_sec,
                        reset_at=res.reset_at if res.reliable_reset else None,
                        quota_kind=res.quota_kind or "window_cooldown", rate_limit_summary=res.quota_summary,
                    )
                    if not self._unchanged(call.unchanged) and choose(self._repair_route(
                            call, self.store.get_events(rid, limit=-1), failed | {target})).action != "dispatch":
                        reason = "unknown_write"
                        raise self._quota_stop(writers, unfinished=True, last=target.provider) or _engine.RepairStopped(reason)
                if not call.unchanged or call.unchanged() is not True:
                    if status in _engine._REPAIR_NOT_STARTED:
                        void_reason = status
                        refund()
                    reason = status if status in _engine._REPAIR_NOT_STARTED and not call.unchanged else "unknown_write"
                    raise _engine.RepairStopped(reason)
                details["unchanged"] = True
                if self.store.unattended_snapshot(rid):
                    reason = "verified_unchanged"
                if status in ("auth_failed", "rate_limited"):
                    last_blocker = target.provider, status
                refundable = refundable and status in (*_engine._REPAIR_NOT_STARTED, "auth_failed")
                void_reason = status
                if (status != "rate_limited" or res.quota_kind == "billing_exhausted"
                        or self.store.get_provider_cooldown(target.provider) <= 0):
                    failed.add(target)
                attempt += 1
            except _engine._NodeModelReassigned:
                if dispatched:
                    raise
                reason = "node_model_updated"
            except _engine.RunLimitPause:
                if not dispatched:
                    refund()
                reason = "pause_or_limit"
                limits = _engine.compute_run_limit_state(self.store.get_events(rid, limit=-1))
                if limits["reached"] is not None:
                    await self._pause_for_limit(rid, limits, role_name=target.role,
                                                task_id=task_id, milestone_id=milestone_id)
                raise
            finally:
                if dispatched and status == "cancelled":
                    status, reason = "interrupted", "unknown_write"
                executed = dispatched and status not in (
                    *_engine._REPAIR_NOT_STARTED, "auth_failed", "interrupted", "rate_limited")
                step = executed and option.capability_upgrade and not stepped_up
                takeover = executed and option.role_takeover and not took_over
                stepped_up |= step
                took_over |= takeover
                record(phase="result", status=status, reason=reason, call_id=plan_id if dispatched else None,
                       repairs_used=active.repairs_used if active else state.repairs_used + int(item is not None),
                       actual_target=asdict(target) if executed else None,
                       role_takeover=takeover,
                       capability_upgrade=step,
                       availability_fallback=dispatched and (option.availability_fallback or target != decision.planned))
                if task_id and (step or takeover):
                    transition = {"call_id": plan_id, "task_id": task_id, "attempt": details["attempt"],
                                  "from": f"{start.provider}:{start.spec}", "to": f"{target.provider}:{target.spec}"}
                    if takeover:
                        self.store.log_event(rid, "task_escalated", task_id=task_id, milestone_id=milestone_id,
                                             payload=transition)
                    if step:
                        self.store.log_event(rid, "task_step_up", task_id=task_id, milestone_id=milestone_id,
                                             payload=transition)

    @staticmethod
    def _raise_review_auth(cfg: _engine.BatonConfig, provider: str, review: _engine._ReviewCall | None = None) -> None:
        hint = _engine.provider_hints(
            _engine.ReadinessSnapshot(()), {"drivers": [], "http_api_keys_present": [], "scanned_at": 0.0}, cfg,
        )[provider]
        error = _engine._ProviderAuthExpired(provider, login_cmd=hint.login_cmd, api_key_env=hint.api_key_env)
        if review:
            failed = next(c for c in reversed(review.prior) if c["provider"] == provider
                          and c["status"] == "auth_failed" and not c.get("login_approved")
                          and c["correction"] == review.request.correction)
            error.review_details = dict(review_id=review.request.review_id, call_id=failed["call_id"],
                                        model=failed["model"])
        raise error


from . import engine as _engine  # noqa: E402  (engine imports this module first)
