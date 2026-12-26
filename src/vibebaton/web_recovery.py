"""统一恢复窗口。GET 只读，变更在原有运行事务中核验。"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import db, diagnosis, handoff, milestone_recovery, web_diagnosis, web_server as web
from .approval_policy import resolve_launch_policy
from .evidence import _payload
from .git_ops import _file_sha256
from .report import compute_repair_usage, compute_run_limit_state

_ACCEPTED = "recovery_accepted"
_ADMISSIONS = {_ACCEPTED, milestone_recovery.ACCEPTED, "run_resumed"}
_PROGRESS = {"role_invoked", "gate_started", "task_allocated", "plan_registered", "milestone_passed"}
_INTERRUPTED = {"executor_recovered", "daemon_spawn_failed"}


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class _Plan:
    view: dict[str, Any]
    context: str
    options: dict[str, Any] = field(default_factory=dict)

    def check(self, key: str) -> None:
        if not self.view["can_execute"] or key != self.view["plan_id"]:
            raise web._LineageError("RECOVERY_STALE", "现场已变化或需要人工处理，请刷新恢复方案。")


@dataclass(frozen=True)
class _Workspace(web._RunReadWorkspace):
    generation: int

    @classmethod
    def capture(cls, server: web._CanvasHTTPServer) -> _Workspace:
        return cls(server.store, server.repo_path, server.loader, server.workspace_generation)


def _plan(workspace: _Workspace, rid: str) -> _Plan:
    store = web._HandoffReadStore(workspace.store)
    run = web._require_run(store, rid)
    repo, cfg = workspace.repo, workspace.loader.current
    if Path(run["repo_path"]).resolve() != repo.resolve():
        raise web._UnknownRun(rid)
    tasks, milestones = store.get_tasks(rid), store.get_milestones(rid)
    events = store.get_events(rid, limit=-1)
    decisions = store.list_open_decisions(rid)
    limits = compute_run_limit_state(events)
    status = run["status"]
    with store._connect() as conn:
        lock = conn.execute("SELECT token FROM run_execution_locks WHERE run_id=?", (rid,)).fetchone()
        signoff = store._pending_milestone_signoff(conn, rid)
    quotas = store.get_all_quotas()
    unavailable = {q["provider"] for q in quotas
                   if q.pop("remaining_sec") > 0 or q["quota_kind"] == "billing_exhausted"}
    dead = bool(lock and not db._is_lock_token_alive(lock[0]))
    policy = store.effective_approval_policy(rid) or resolve_launch_policy(
        run["mode"], None, cfg.policies.require_human_approval_at,
    )
    inputs = [_file_sha256(Path(path)) for path in (run["plan_path"], run["rfc_path"], workspace.loader.path) if path]
    # 写入诊断事件也会更新 runs.updated_at。只允许本次诊断引起的变化。
    updated = run.pop("updated_at")
    boundary = next((e["id"] for e in reversed(events)
                     if e["kind"] not in (diagnosis.STARTED, diagnosis.COMPLETED, _ACCEPTED, "limit_warning")
                     and not (e["actor"] or "").startswith(diagnosis.ROLE + ":")), 0)
    context = _digest(repo, workspace.generation, store.db_path, run, tasks, milestones, inputs,
                      asdict(cfg), policy, decisions, quotas, sorted(unavailable), boundary, diagnosis.failure_epoch(events))
    passed = sum(t["status"] == "PASSED" for t in tasks)
    view = dict(run_id=rid, problem=run["summary"] or status, preserved=f"保留 {passed} 个已通过任务和原提交。",
                authorization="沿用原运行授权、额度和验收要求。", paths=[], evidence=[], cost=None)
    usage = compute_repair_usage(events)["cumulative"] if limits.get("baseline_event_id") else limits["usage"]
    reported = usage["reported_cost_usd"]
    if reported:
        view["cost"] = f"已报告累计 USD {reported:g}"

    def show(step: str, action: str = "manual", state: str = "blocked", **options: Any) -> _Plan:
        view.update(next_step=step, action=action, state=state, can_execute=state == "ready")
        view["plan_id"] = _digest(context, updated, events[-1]["id"] if events else 0, view, options)
        return _Plan(view, context, options)

    if status == "COMPLETED":
        return show("运行已完成。", state="completed")
    if workspace.loader._last_error:
        return show("配置无法重新加载，请修复项目配置后刷新。")
    if run["archived_at"] or status == "SUPERSEDED" or store.is_stop_requested(rid):
        return show("运行已归档、替代或正在停止，请查看原记录。")
    if decisions or status in ("WAITING_HUMAN", "READY_FOR_FINAL_GATE") or signoff or any(
        t["status"] == "WAITING_HUMAN" for t in tasks
    ):
        view["evidence"] = [d["decision_id"] for d in decisions]
        return show("请先处理待办中的认证、授权或验收请求。")
    if limits["reached"] or limits["limit_pause"] or limits.get("hits"):
        return show("请核对累计用量并明确调整额度后再继续。")

    last = next((e for e in reversed(events) if e["kind"] in _INTERRUPTED | _ADMISSIONS | {
        "run_paused", "daemon_spawned", "recovery_dispatched",
    }), None)
    interrupted = False
    if status in ("RUNNING", "PLANNING", "PENDING") and not dead:
        admitted = next((e for e in reversed(events) if e["kind"] in _ADMISSIONS), None)
        if admitted and any(e["id"] > admitted["id"] and e["kind"] in _PROGRESS
               and not (e["actor"] or "").startswith(diagnosis.ROLE) for e in events):
            return show("已重新派发，请查看运行进度。", "resume", "resumed")
        if lock or not last or last["kind"] not in _ADMISSIONS | {"daemon_spawned", "recovery_dispatched"}:
            return show("等待执行事件。", "resume", "waiting")
        owner = _payload(last).get("owner")
        if time.time() - last["created_at"] < 30 or owner and db._is_lock_token_alive(owner):
            return show("等待守护进程接管。", "resume", "waiting")
        interrupted = True
    if status == "PAUSED" and (not last or last["kind"] not in _INTERRUPTED):
        return show("运行已暂停，请核对原因后手动继续。")
    try:
        if run["start_sha"]:
            web._validate_run_branch(repo, run)
            context = _digest(context, web.resolve_ref_sha(repo, f"refs/heads/baton/runs/{rid}"))
        handoff.assert_takeover_worktrees_clean(store, repo, cfg, rid)
        info = handoff.inspect_handoff(store, repo, cfg, rid)
    except (web.GitError, web._LineageError, handoff.HandoffConflictError, OSError) as exc:
        view["evidence"] = [str(exc)]
        return show("请保留现场，检查基准并提交接管目录中的修改后再交还。")
    context = _digest(context, info)
    pending = milestone_recovery.pending_event(events)
    if interrupted or status == "PAUSED" or dead and status in ("RUNNING", "PLANNING"):
        if pending and pending["kind"] == milestone_recovery.STARTED:
            return show("请核实已开始的隔离修复和接管目录，再受控交还。")
        return show("派发中断，继续已登记的工作。", "resume", "ready")
    if status != "FAILED":
        return show("请检查当前运行状态。")
    if info and info["can_return"]:
        view["paths"] = list(handoff.changed_files_between(repo, info["baseline_sha"], info["head_sha"]))
        return show("交还已提交的修改，按原归属和门禁验证。", "handoff", "ready")
    if info and (info["dirty"] or not info["valid_base"] or info["head_sha"] != info["baseline_sha"]):
        return show("请核对接管分支与基准，保留现场并完成提交后交还。")
    failed = [t for t in tasks if t["status"] == "FAILED"]
    if not failed and any(m["status"] == "FAILED" for m in milestones):
        if pending and pending["kind"] == milestone_recovery.STARTED:
            return show("请核实已开始的隔离修复和接管目录，再受控交还。")
        preview = milestone_recovery.preview(store, repo, cfg, rid)
        if preview:
            view.update({k: preview[k] for k in ("problem", "preserved", "authorization", "paths", "evidence")})
            context = _digest(context, preview["fingerprint"])
            return show(preview["next_step"], preview["action"], preview["state"], milestone_plan_id=preview["plan_id"])
        return show("请核实集成提交，在隔离副本中接续并重新验收。")
    if not info and not run["start_sha"]:
        return show("缺少可信基准，请保留原目录，核实提交后在副本中接续并重新验证。")
    epoch_start = diagnosis._epoch_start_id(events)
    calls = [_payload(e) for e in events if e["id"] > epoch_start and e["kind"] == "role_completed" and e["task_id"]]
    role = cfg.roles.get(failed[0]["assignee_role"]) if len(failed) == 1 else None
    fallback = role and role.provider in unavailable and any(
        target.provider in cfg.providers and target.provider not in unavailable for target in role.fallback
    )
    if calls and calls[-1].get("status") == "auth_failed":
        return show("请完成服务商认证，再从进阶操作重试。")
    if not fallback and ((role and role.provider in unavailable) or (calls and calls[-1].get("status") == "rate_limited")):
        return show("请核对服务商额度及备用阵容，再从进阶操作重试。")
    entries = [e for e in diagnosis.diagnosis_entries(events, status == "FAILED") if not e["superseded"]]
    if any(e["status"] == "running" for e in entries):
        return show("只读诊断进行中。", "diagnose", "waiting")
    result = entries[-1] if entries and entries[-1]["status"] == "completed" else None
    if result:
        result = diagnosis.completed_retry_diagnosis(events, result["diagnosis_id"])
        view["evidence"] = [result["diagnosis_id"], result["root_cause"]]
    options, reason = diagnosis.auto_apply_plan(store, rid, result, policy=policy)
    if reason == "no_diagnosis" and not entries:
        # 使用引擎的冷却绕行和原备用顺序，不注入模型覆盖，不代替整期自动重试计量。
        if not store.unattended_snapshot(rid) and (fallback or (
            len(failed) == 1 and calls and calls[-1].get("status") == "timeout"
        )):
            return show("按原阵容及备用顺序重试失败任务并验证。", "retry", "ready",
                        idempotency_key=context)
        return show("只读诊断，按已有授权重试失败任务并验证。", "diagnose", "ready")
    if not options:
        view["evidence"].append(reason or "diagnosis_failed")
        return show("请核对诊断和修复记录，选择人工重试、调整授权或接管。")
    if scope := options.get("scope_extension"):
        view["paths"] = scope["add_paths"]
        if not (info and len(failed) == 1 and failed[0]["milestone_id"] == info["milestone_id"]
                and (cfg.diagnosis.auto_apply or store.unattended_snapshot(rid))
                and set(view["paths"]) <= diagnosis._tracked_paths(repo, info["head_sha"])):
            return show("请核对测试文件的归属和授权，确认后再扩展范围。")
    if options.get("gate_timeout_sec"):
        return show("请在进阶操作中确认新的门禁时限。")
    if cfg.diagnosis.auto_apply or store.unattended_snapshot(rid):
        options.update(actor="engine", source="auto_apply", setting=diagnosis.AUTO_APPLY_SETTING)
    else:
        options = dict(diagnosis_id=result["diagnosis_id"], idempotency_key=context)
    return show("重试失败任务并执行原验证命令。", "retry", "ready", **options)

class _Admission(web._HandoffReadStore):
    """在重试、交还、续跑或诊断开始的同一写事务中核验并登记。"""

    def __init__(self, workspace: _Workspace, plan: _Plan):
        super().__init__(workspace.store)
        self.origin, self.view = workspace, plan.view
        self.launch_event_id: int | None = None

    @contextmanager
    def _write_transaction(self, *, reap=False):
        rid = self.view["run_id"]
        with super()._write_transaction(reap=reap) as conn:
            # BEGIN IMMEDIATE 排除其他写入者，独立只读连接看到提交前的现场。
            _plan(self.origin, rid).check(self.view["plan_id"])
            self._ensure_resume_admission(conn, self._require_decision_run(conn, rid))
            yield conn
            if self.view["action"] == "resume":
                self._log_event_in_conn(conn, rid, "run_resumed", actor="human")
            self.launch_event_id = self._log_event_in_conn(conn, rid, _ACCEPTED, actor="human", payload={
                "plan_id": self.view["plan_id"], "action": self.view["action"],
            })

    def record_diagnosis_request(self, run_id, kind, **fields):
        # Only starting a diagnosis accepts the recovery plan. A skipped check records its own reason.
        if kind == diagnosis.STARTED:
            return super().record_diagnosis_request(run_id, kind, **fields)
        return self.origin.store.record_diagnosis_request(run_id, kind, **fields)


def _execute_server(
    server: web._CanvasHTTPServer, origin: _Workspace, plan: _Plan, *, locale: str = "zh",
) -> dict[str, Any]:
    view = plan.view
    rid, key, action = view["run_id"], view["plan_id"], view["action"]
    store, repo, cfg = origin.store, origin.repo, origin.loader.current
    admission = _Admission(origin, plan)
    server._ensure_no_local_background_approval(rid, repo_path=repo)
    result = dict(view, state="accepted", can_execute=False, next_step="已受理，等待运行事件。")
    if milestone_key := plan.options.get("milestone_plan_id"):
        try:
            response = milestone_recovery.execute(store, repo, cfg, rid, milestone_key,
                                                  check=lambda: _plan(origin, rid).check(key))
        except diagnosis.DiagnosisError as exc:
            raise web._LineageError("RECOVERY_STALE", str(exc)) from exc
        result.update(state=response["state"], next_step=response["next_step"])
        if not response["should_start_daemon"]:
            return result
        admission.launch_event_id = response["launch_event_id"]
    elif action == "diagnose":
        credentials = server.credentials_path

        def finish(start: diagnosis.DiagnosisStart) -> None:
            web_diagnosis._finish_in_background(store, cfg, repo, start, credentials)
            try:
                with server._launch_lock, server.config_lock:
                    current = _plan(origin, rid)
                    if (current.context == plan.context and current.view["action"] == "retry"
                            and current.options.get("diagnosis_id") == start.diagnosis_id):
                        _execute_server(server, origin, current, locale=locale)
            except Exception:
                logging.exception("恢复未能自动接续 %s", rid)

        web_diagnosis.post_run_diagnosis(
            admission, cfg, rid, {"locale": locale}, credentials_path=credentials,
            provider_ready=lambda name: server.provider_checks(cfg, (name,))[name]["ok"],
            dispatch=lambda start: threading.Thread(target=finish, args=(start,), daemon=True,
                                                     name=f"recovery-{rid}").start(),
        )
        return dict(result, next_step="已受理，正在只读诊断。")
    elif action == "resume":
        admission.resume_run(rid)
    elif action == "handoff":
        web._return_handoff_for_server(server, admission, rid, key)
    elif action == "retry":
        web._retry_failed_for_server(server, admission, web._require_run(admission, rid), plan.options, workspace=origin)
    else:
        raise web._LineageError("RECOVERY_STALE", "需要人工处理。")
    if admission.launch_event_id is None:
        raise web._LineageError("RECOVERY_STALE", "未登记恢复操作，请刷新。")
    pid, status, error = web._launch_resolved(server, rid, workspace=origin, event_id=admission.launch_event_id)
    if error or status != "RUNNING" or pid is None:
        return dict(result, state="blocked", next_step="启动受阻，请刷新并核对待办。")
    owner = f"pid:{pid}:{db._get_process_creation_marker(pid)}:recovery"
    store.log_event(rid, "recovery_dispatched", payload=dict(plan_id=key, owner=owner))
    return result


def _execute(handler: web._CanvasRequestHandler, origin: _Workspace, plan: _Plan) -> dict[str, Any]:
    locale = "en" if handler.headers.get("X-Baton-Locale") == "en" else "zh"
    return _execute_server(handler.server, origin, plan, locale=locale)


def execute_recovery_locked(
    server: web._CanvasHTTPServer, rid: str, plan_id: str, *, locale: str = "zh",
) -> tuple[int, dict[str, Any]]:
    """Execute one verified recovery plan with server._launch_lock and config_lock already held."""
    try:
        origin = _Workspace.capture(server)
        plan = _plan(origin, rid)
        plan.check(plan_id)
        if plan.view["action"] != "resume" and server.store.has_run_executor(rid):
            web._await_executor_exit(server.store, rid)
            if server.store.has_run_executor(rid):
                raise db.ActiveRunError("请等待旧执行者交锁后再试。")
            plan = _plan(origin, rid)
            plan.check(plan_id)
        result = _execute_server(server, origin, plan, locale=locale)
        return (409, result) if result.get("state") == "blocked" else (200, result)
    except web._UnknownRun as exc:
        return 404, {"error": str(exc)}
    except (web._LineageError, db.ActiveRunError) as exc:
        return 409, {"code": getattr(exc, "code", "RUN_BUSY"), "error": str(exc)}


def recovery(handler: web._CanvasRequestHandler, rid: str) -> dict[str, Any]:
    server = handler.server
    if handler.command == "GET":
        if not handler._run_expected:
            raise web._BadRequest("expected_workspace is required")
        with server.config_lock:
            handler._check_run_workspace(handler._run_expected)
            return _plan(_Workspace.capture(server), rid).view
    body = handler._read_json_body()
    expected = web._expected_workspace(body)
    if (body.keys() != {"expected_workspace", "plan_id"} or not isinstance(body["plan_id"], str)
            or set(body["expected_workspace"]) != {"path", "generation"} or urlsplit(handler.path).query):
        raise web._BadRequest("Send only plan_id and expected_workspace")
    with server._launch_lock, server.config_lock:
        handler._check_run_workspace(expected)
        origin = _Workspace.capture(server)
        plan = _plan(origin, rid)
        plan.check(body["plan_id"])
        if plan.view["action"] != "resume" and server.store.has_run_executor(rid):
            web._await_executor_exit(server.store, rid)
            if server.store.has_run_executor(rid):
                raise db.ActiveRunError("请等待旧执行者交锁后再试。")
            plan = _plan(origin, rid)
            plan.check(body["plan_id"])
        return _execute(handler, origin, plan)
