"""已通过任务保留原交付。守护进程在清理接管目录前消费一次受理。"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from contextlib import suppress
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, TypedDict

from . import diagnosis, evidence, gates, git_ops, handoff, review_repair as rr
from .config import BatonConfig, RoleConfig
from .db import StateStore
from .repair_recovery import milestone_budget
from .regression_commands import classify_regression
from .schemas import RunLimitPause, RunStatus, TaskStatus

if TYPE_CHECKING:
    from .engine import OrchestrationEngine

ACCEPTED = "milestone_recovery_accepted"
STARTED = "milestone_recovery_started"
DEFERRED = "milestone_recovery_deferred"


class Admission(TypedDict):
    state: Literal["accepted", "waiting"]
    next_step: str
    should_start_daemon: bool
    launch_event_id: int | None


def pending_event(events: list[dict]) -> dict | None:
    event = next((e for e in reversed(events) if e["kind"] in (ACCEPTED, STARTED, DEFERRED, "failure_retried")), None)
    return event if event and event["kind"] in (ACCEPTED, STARTED) else None


def _digest(*values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def _require(condition, message: str) -> None:
    if not condition:
        raise diagnosis.DiagnosisError("milestone_recovery_conflict", message)


def _require_running_control(conn, run_id: str) -> None:
    row = conn.execute("SELECT status, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
    if (not row or row["status"] != RunStatus.RUNNING.value or row["archived_at"] is not None
            or conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()):
        raise RunLimitPause()


def _authority(store: StateStore, repo: Path, cfg: BatonConfig, state: rr.NodeState,
               milestone: dict, tasks: list[dict], events: list[dict]) -> dict:
    from . import scene_mode
    from .engine_repair import _retained_repair_seat

    node = state.node
    _require(state.unresolved and rr.repair_trigger(state) and not state.merge_intent
             and not rr.registered_dispatch(state) and rr.node_cycle(events, node) == state.cycle,
             "请先核实本轮未解决的问题、修复范围及在途派发。")
    limit, _ = milestone_budget(events, state, allow_direct_retry=False)
    remaining = limit - state.repairs_used
    _require(remaining > 0, "普通返工次数已用完，请由获授权的接管者处理。")
    git_ops.check_candidate_ref(repo, state.candidate)
    frozen = next((evidence._payload(e) for e in events if e["kind"] == "merge_branches"), {})
    _require(frozen.get("result") and git_ops.resolve_ref_sha(repo, "refs/heads/" + frozen["result"])
             == state.candidate.base_sha, "集成基准已变动，请核实交付记录。")
    domains = {scene_mode.classify_path(i.finding.file) for i in state.unresolved}
    key = "milestone:" + (domains.pop() if len(domains) == 1 else "")
    plans = next((evidence._payload(e) for e in events if e["kind"] == "repair_authorization"), {})
    seat = rr._primary_seat(rr.decode_repair_snapshot(plans[key]).authorization, True) if key in plans else None
    _require(seat and seat.target.provider in cfg.providers and _retained_repair_seat(cfg, seat),
             "请先确认可用的里程碑修复执行者。")
    specs = [json.loads(t["spec_json"]) for t in tasks]
    commands = json.loads(milestone["gate_commands_json"]) + [s.get("verify_cmd") for s in specs]
    targeted = {c for c in commands if c and classify_regression(c, repo) == "targeted"}
    patterns = [p for task, spec in zip(tasks, specs)
                for p in diagnosis.effective_allowed_paths(spec.get("allowed_paths") or [], events, task["id"])]
    grants = store.repair_grants(node)
    shared, copies = git_ops.effective_worktree_presets(cfg.worktree)
    outer = rr.OuterScope(tuple(patterns), (), grants, tuple(shared + copies))
    tracked = set(git_ops._git_paths(repo, ["ls-tree", "-r", "--name-only", "-z", state.candidate.tree_sha]))
    bindings = []
    for issue in state.unresolved:
        finding = issue.finding
        command = next((c for c in targeted if c == finding.verification), None)
        _require(command, f"请为 {issue.id} 确认计划内的定向测试命令。")
        for path in (finding.file, *(p.path for p in finding.related_paths)):
            op = "modify" if path in tracked else "create"
            grant = next((g for g in reversed(grants) if g.issue_id == issue.id and g.path == path), None)
            if grant and (grant.operation == "rename" or grant.operation == "delete" and path in tracked):
                op = grant.operation
            _require(outer.permits(state.candidate, path, op, issue.id),
                     f"请为 {issue.id} 单独授权 {op} {path}。")
            bindings.append(dict(issue_id=issue.id, path=path, operation=op, command=command))
    policy = store.effective_approval_policy_snapshot(node.run_id)
    plan_path = handoff._read_run(store, node.run_id)["plan_path"]
    plan_hash = git_ops._file_sha256(Path(plan_path)) if plan_path else None
    _require(not plan_path or plan_hash, "计划文件无法核实。")
    return dict(bindings=bindings, remaining=remaining, policy_event_id=policy.event_id if policy else None,
                context=_digest(repo.resolve(), asdict(cfg), asdict(state), plan_hash, grants, tasks, milestone,
                                plans[key], diagnosis.node_models(events, "milestone", node.target_id)))


def preview(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str) -> dict | None:
    run = handoff._read_run(store, run_id)
    if not run or run["status"] != RunStatus.FAILED or Path(run["repo_path"]).resolve() != repo.resolve():
        return None
    milestone = next((m for m in store.get_milestones(run_id) if m["status"] == TaskStatus.FAILED), None)
    if not milestone:
        return None
    mid = milestone["id"]
    tasks = store.get_tasks(run_id, mid)
    if not tasks or any(t["status"] != TaskStatus.PASSED for t in tasks):
        return None
    events = store.get_events(run_id, limit=-1)
    result = dict(run_id=run_id, state="blocked", action="milestone", can_execute=False,
                  problem=f"{mid} 验收未通过", preserved=f"保留 {len(tasks)} 项已通过任务及原提交",
                  authorization="仅限已授权的问题、文件和操作", paths=[], evidence=[], cost=None)
    try:
        info = handoff.inspect_handoff(store, repo, cfg, run_id)
        if info and info["can_return"]:
            return None
        _require(info and info["valid_base"] and not info["dirty"], "请先检查接管目录和分支，保留现场修改。")
        state = store.get_repair_state(rr.NodeKey(run_id, "milestone", mid))
        result["evidence"] = [e["message"] for e in events if e["milestone_id"] == mid
                              and e["kind"] in ("milestone_gate_failed", "milestone_fix_error") and e["message"]]
        _require(state and store.repair_contract(run_id) == rr.Contract.V1
                 and info["baseline_sha"] == info["head_sha"] == state.candidate.candidate_sha,
                 "缺少可信集成提交，请核实原交付并受控接续。")
        result["paths"] = list(dict.fromkeys(p for i in state.unresolved
                               for p in (i.finding.file, *(r.path for r in i.finding.related_paths))))
        result["evidence"].extend([state.candidate.candidate_sha,
                                   *(f"{i.id} {i.finding.message}" for i in state.unresolved),
                                   *(f"第 {r.round} 次修复 · {r.output_candidate.candidate_sha if r.output_candidate else r.billing_status}"
                                     for r in state.rounds)])
        with store._connect() as conn:
            _require(not run["archived_at"] and not store._list_open_decisions_in_conn(conn, run_id),
                     "请先处理待办或归档状态。")
        handoff.assert_takeover_worktrees_clean(store, repo, cfg, run_id)
        authority = _authority(store, repo, cfg, state, milestone, tasks, events)
        result.update(state="ready", can_execute=True, next_step=f"在隔离副本复现、修复并定向验证，再回到 {mid} 验收。")
        result["evidence"].extend(f"{b['issue_id']} {b['operation']} {b['path']} · {b['command']}"
                                  for b in authority["bindings"])
        result["fingerprint"] = _digest(run_id, events[-1]["id"], info, authority)
    except (diagnosis.DiagnosisError, git_ops.GitError, handoff.HandoffConflictError, ValueError, OSError) as exc:
        result["next_step"] = str(exc)
        result["fingerprint"] = _digest(run_id, events[-1]["id"], result)
    return dict(result, plan_id=result["fingerprint"])


def _current(store, repo, cfg, run_id, mid):
    events = store.get_events(run_id, limit=-1)
    milestone = next(m for m in store.get_milestones(run_id) if m["id"] == mid)
    state = store.get_repair_state(rr.NodeKey(run_id, "milestone", mid))
    tasks = store.get_tasks(run_id, mid)
    return state, _authority(store, repo, cfg, state, milestone, tasks, events)


def execute(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, plan_id: str,
            *, check: Callable[[], None] | None = None) -> Admission:
    with store._write_transaction() as conn:
        if check is not None:
            check()
        run = store._require_decision_run(conn, run_id)
        _require(Path(run["repo_path"]).resolve() == repo.resolve(), "工作区已变动。")
        events = store.get_events(run_id, limit=-1)
        for e in reversed(events):
            if e["kind"] == ACCEPTED and evidence._payload(e)["plan_id"] == plan_id:
                return dict(state="waiting", next_step="已登记，请刷新查看进度。",
                            should_start_daemon=False, launch_event_id=None)
        plan = preview(store, repo, cfg, run_id)
        _require(plan and plan["can_execute"] and plan_id == plan["plan_id"], "计划已变动，请刷新。")
        store._ensure_resume_admission(conn, run)
        info = handoff.prepare_takeover_worktree(store, repo, cfg, run_id, _conn=conn)
        mid = info["milestone_id"]
        state, authority = _current(store, repo, cfg, run_id, mid)
        _require(not info["dirty"] and info["valid_base"] and
                 info["head_sha"] == info["baseline_sha"] == state.candidate.candidate_sha, "接管基准已变动。")
        event_id = store._log_event_in_conn(
            conn, run_id, ACCEPTED, milestone_id=mid, actor="human",
            payload=dict(plan_id=plan_id, **authority, baseline_sha=info["head_sha"],
                         branch=info["branch_name"], worktree=info["worktree_path"]))
        conn.execute("UPDATE runs SET status=?,finished_at=NULL,updated_at=? WHERE id=?",
                     (RunStatus.RUNNING, time.time(), run_id))
    return dict(state="accepted", next_step=plan["next_step"], should_start_daemon=True, launch_event_id=event_id)


async def run_pending(engine: OrchestrationEngine, run_id: str) -> None:
    """在 _execute_run_claimed 取得运行锁后、清理接管目录前调用，异常沿用原引擎暂停和失败路径。"""
    from .engine import _ProviderAuthExpired, _RepairersLimited
    from .engine_repair import _ReviewWaiting

    store = engine.store
    events = store.get_events(run_id, limit=-1)
    event = pending_event(events)
    if not event:
        return
    mid, job = event["milestone_id"], evidence._payload(event)
    engine._check_repair_control(run_id)
    with store._write_transaction() as conn:
        _require_running_control(conn, run_id)
        _require(event["kind"] == ACCEPTED and conn.execute(
            "SELECT 1 FROM run_execution_locks WHERE run_id=? AND token LIKE ?",
            (run_id, f"pid:{os.getpid()}:%")).fetchone() and not conn.execute(
            "SELECT 1 FROM events WHERE run_id=? AND id>? AND kind IN (?, 'failure_retried')",
            (run_id, event["id"], STARTED)).fetchone(), "请核实已开始的隔离修复和接管目录，禁止重复派发。")
        state, current = _current(store, engine.repo_path, engine.cfg, run_id, mid)
        _require(all(job.get(k) == v for k, v in current.items()), "修复授权或计划已变动，请重新核实。")
        store._log_event_in_conn(conn, run_id, STARTED, milestone_id=mid,
                                 payload=dict(plan_id=job["plan_id"]))
    try:
        await _repair(engine, state, job, events)
    except _RepairersLimited as exc:
        # 批准后按普通重试重新返修这个里程碑，不再用接管目录。
        await engine._request_human_decision(
            run_id, mid, str(exc).removesuffix("未写完的修改留在原目录。"),
            candidate_sha=state.candidate.candidate_sha, reason="unfinished_write")
        _leave_takeover(engine, run_id, mid, job)
        store.log_event(run_id, DEFERRED, milestone_id=mid,
                        payload=dict(plan_id=job["plan_id"], reason="unfinished_write"))
        raise _ReviewWaiting from exc
    except _ProviderAuthExpired as exc:
        await engine._request_auth_decision(
            run_id, exc, milestone_id=mid, candidate_sha=state.candidate.candidate_sha)
        _leave_takeover(engine, run_id, mid, job)
        store.log_event(run_id, DEFERRED, milestone_id=mid,
                        payload=dict(plan_id=job["plan_id"], reason="auth_expired"))
        raise _ReviewWaiting from exc


def _leave_takeover(engine: OrchestrationEngine, run_id: str, mid: str, job: dict) -> None:
    """目录里只有模型没写完的内容就删除。有模型无权改的文件，或目录正被占用，就原样留下，只让出里程碑分支。"""
    repo, root = engine.repo_path, Path(job["worktree"])
    try:
        others = set(git_ops.list_uncommitted_files(root)) - {b["path"] for b in job["bindings"]}
        if not others:
            return git_ops.remove_worktree(repo, root, force=True, worktree_settings=engine.cfg.worktree)
        reason = "it also holds " + ", ".join(sorted(others))
    except (git_ops.GitError, OSError) as exc:
        reason = (str(exc).strip().splitlines() or [""])[0]
    engine.store.log_event(run_id, "worktree_cleanup_warning", milestone_id=mid,
                           message=f"Left takeover worktree {root} in place: {reason}")
    with suppress(git_ops.GitError, OSError):
        handoff.release_takeover(repo, root)


async def _check(engine, state, job, root, candidate, *, reproduce=False):
    rid, mid = state.node.run_id, state.node.target_id
    results = []
    for command in dict.fromkeys(b["command"] for b in job["bindings"]):
        engine._check_repair_control(rid)
        _require(classify_regression(command, root) == "targeted", "仅可运行已登记的定向测试。")
        result = await gates.run_gate_command(command, root, diagnosis.effective_gate_timeout(
            engine.store.get_events(rid, limit=-1)))
        payload = evidence.receipt_payload("milestone", mid, result)
        engine.store.log_event(rid, "milestone_recovery_check", milestone_id=mid, payload=dict(
            payload, plan_id=job["plan_id"], sha=candidate.candidate_sha, reproduce=reproduce, worktree=str(root)))
        _require(not result.environment_error and not payload.get("zero_tests") and
                 (result.exit_code == 1 and not payload["passed"] if reproduce else payload["passed"]), "未复现问题或修复后定向验证未通过。")
        results.append(payload)
    return results


async def _repair(engine, state, job, events):
    store, repo = engine.store, engine.repo_path
    node, before = state.node, state.candidate
    rid, mid = node.run_id, node.target_id
    root = Path(job["worktree"])
    git_ops.require_repair_worktree(repo, root)
    _require(handoff._read_worktree_owner(root, None) == rid, "接管目录归属已变动。")
    branch = "refs/heads/" + job["branch"]
    _require(git_ops.check_sealed_candidate(root, before) == branch, "接管目录变动。")
    grants = store.repair_grants(node)
    scope = engine.repair_scope(state, root, grants=grants)
    _require(isinstance(scope, rr.RepairScope) and
             [(p.issue_id, p.path, p.operation) for p in scope.paths] ==
             [(b["issue_id"], b["path"], b["operation"]) for b in job["bindings"]], "精确授权已变动。")
    # 复现可能污染数据库。只保留回执，派发使用干净副本。
    probe = root.with_name("repro-" + job["plan_id"][:16])
    git_ops.create_worktree(repo, probe, None, before.candidate_sha)
    try:
        git_ops.apply_worktree_presets(repo, probe, engine.cfg.worktree)
        failures = await _check(engine, state, job, probe, before, reproduce=True)
    finally:
        git_ops.remove_worktree(repo, probe, allow_detached=True, force=True, worktree_settings=engine.cfg.worktree)
    spec = engine._repair_plan(node)
    digest, = {evidence._payload(e)["rfc_sha256"] for e in events if e["kind"] == "repair_started"}
    text = evidence.read_repair_rfc(engine._runtime_dir(rid), digest, store.get_run(rid)["rfc_snapshot_path"])
    sections, clauses = evidence._repair_sections(text)
    criteria = evidence.repair_criteria(digest, sections, clauses, spec.tasks)
    children = tuple(child for t in spec.tasks if (child := store.get_repair_state(rr.NodeKey(rid, "task", t.id))))
    approvals, limitations = engine._repair_review_notes(state, children, events, before)
    data = rr.repair_worker_input(state, scope, tuple(criteria.values()), goal=spec.title, children=children,
                                  approvals=approvals, known_limitations=limitations,
                                  acceptance_sections=tuple(sections["acceptance"]),
                                  gate_result=json.dumps(failures), commands=tuple(r["command"] for r in failures))
    template = engine._load_prompt_template(RoleConfig("repair", "", "", "prompts/repair_v1_worker.md")).strip()
    prompt = json.dumps(data, ensure_ascii=False)
    _require(template and len(template) + len(prompt) + 7 <= 256000, "修复模板缺失或证据超出容量。")

    def unchanged():
        policy = store.effective_approval_policy_snapshot(rid)
        return (git_ops.check_sealed_candidate(root, before) == branch and store.repair_grants(node) == grants
                and job.get("policy_event_id") == (policy.event_id if policy else None)
                and engine.repair_scope(state, root, grants=grants) == scope)

    result, actor = await engine.invoke_repair(
        node, prompt=prompt, workdir=root, artifact_key="repair_" + uuid.uuid4().hex,
        allowed_files=scope.allowed_files, unchanged=unchanged, regression=engine._task_regression(state),
        _origin=state, _template=template)
    engine._check_repair_control(rid)
    _require(result.status == "ok" and result.exit_code == 0 and not result.invalid_utf8 and not result.output_truncated
             and git_ops._run_git(root, ["symbolic-ref", "HEAD"]).stdout.strip() == branch, "无法核实修复输出。")
    receipt = rr.validate_repair_receipt(result.text, scope)
    _require(all(r.action != "blocked" for r in receipt.repairs), "修复执行者报告阻塞，请检查回执。")
    delta = git_ops.commit_repair_changes(root, f"Repair {mid} ({job['plan_id'][:12]})", scope, receipt,
                                          candidate_id=uuid.uuid4().hex)
    _require(delta.files, "没有可交还的修改。")
    await _check(engine, state, job, root, delta.candidate)
    engine._check_repair_control(rid)
    _require(git_ops.check_sealed_candidate(root, delta.candidate) == branch, "验证后候选已变动。")
    _return(engine, job, delta, receipt, actor, grants)


def _return(engine, job, delta, receipt, actor, grants):
    """同一事务封存已计费轮次、交还归属和下一轮验收，不额外发放修复额度。"""
    store, candidate = engine.store, delta.candidate
    node = candidate.node
    rid, mid = node.run_id, node.target_id
    git_ops.seal_candidate_ref(engine.repo_path, candidate)
    with store._write_transaction() as conn:
        _require_running_control(conn, rid)
        events, limit = store._dispatch_limits(conn, rid)
        policy = store._latest_approval_policy_in_conn(conn, rid)
        _require(not limit and not store._list_open_decisions_in_conn(conn, rid)
                 and job.get("policy_event_id") == (policy.event_id if policy else None)
                 and grants == store._grants_in_conn(conn, node), "交还前授权或额度已变化。")
        state = store._repair_state(conn, node)
        item = rr.registered_dispatch(state)
        _require(item and item.input_candidate == delta.baseline.candidate, "派发轮次已变动。")
        calls = [evidence._payload(e) for e in events if e["kind"] == "role_invoked"]
        attempts = tuple(rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                         for p in calls if p.get("purpose") == "milestone_repair" and p.get("target_id") == mid
                         and p.get("cycle") == state.cycle and p.get("round") == item.round
                         and p.get("candidate_id") == state.candidate.candidate_id)
        _require(attempts, "缺少派发记录。")
        key = "repair/" + candidate.candidate_id
        changed = tuple(p for f in delta.files for p in f.paths)
        completed = replace(item, attempts=attempts, output_candidate=candidate, receipt_key=key, changed_paths=changed)
        sealed = store.commit_repair(node, completed, expected_revision=state.revision, operation_id=key,
                                     request_id=item.trigger_review_id, _conn=conn)
        _require(sealed and sealed.candidate == candidate, "无法封存修复提交。")
        store._integrate_writer(conn, rid, None, mid, candidate.candidate_sha)
        store._log_event_in_conn(conn, rid, "milestone_recovery_verified", actor=actor, milestone_id=mid,
                                 payload=dict(plan_id=job["plan_id"], sha=candidate.candidate_sha,
                                              receipt=asdict(receipt), bindings=job["bindings"], evidence_key=key))
        store._return_handoff_v1(conn, rid, milestone_id=mid, branch_name=job["branch"],
                                 baseline_sha=job["baseline_sha"], handoff_sha=candidate.candidate_sha,
                                 note=None, idempotency_key=job["plan_id"], rerun_failed_tasks=False,
                                 changed_files=changed, before_return=None, resume_message=f"继续 {mid} 验收")
        retry = conn.execute("SELECT * FROM events WHERE run_id=? AND kind='failure_retried' ORDER BY id DESC LIMIT 1",
                             (rid,)).fetchone()
        scope = rr.RetryScope.from_event(dict(retry))
        bound = replace(candidate, cycle=scope.event_id, candidate_id=uuid.uuid4().hex)
        git_ops.seal_candidate_ref(engine.repo_path, bound)
        opened = store.commit_repair(node, rr.CycleOpening(scope, bound, job["remaining"] - 1),
                                     operation_id="open-cycle/" + str(bound.cycle), expected_revision=sealed.revision,
                                     request_id=None, _conn=conn)
        _require(opened and opened.candidate == bound, "无法恢复原里程碑验收。")
