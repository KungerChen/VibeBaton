"""Studio projections of a confirmed offer and the current revision ledger."""
from __future__ import annotations

from dataclasses import asdict, replace

from . import web_server as web
from .approval_policy import resolve_launch_policy
from .report import _meter_usage, _parse_role_event_meta
from .unattended import SNAPSHOT_EVENT, WIRE, project_history, read_snapshot, studio_offer
from .unattended_limits import recommend
from .unattended_meter import phase_state


def budget(state: dict) -> dict:
    usage = state.get("usage", {})
    coverage = usage.get("coverage", {})
    amounts = {key: usage.get(metric) or 0 for key, metric in WIRE.items()}
    limits, remaining = {}, {}
    for key, metric in WIRE.items():
        stop = state["limits"]["max_" + metric] or None
        limits[key] = dict(warn=state["warning"]["max_" + metric], stop=stop)
        remaining[key] = max(0, stop - amounts[key]) if stop else None
    return dict(limits=limits, usage=amounts, remaining=remaining,
                coverage=dict(reported=coverage.get("reported", 0), total=coverage.get("completed", 0)))


def run_budget(store, rid: str) -> dict:
    return budget(phase_state(store.get_events(rid, limit=-1)))


def latest_payload(conn, rid: str, kind: str) -> dict:
    row = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                       (rid, kind)).fetchone()
    return web._json_object(row[0]) if row else {}


def confirm_target(store, rid, signed, base, source, integrate) -> str:
    """Reuse the exact commit reviewed by the user, including its original timestamp."""
    target = source
    with store._connect() as conn:
        previous = latest_payload(conn, rid, "unattended_integration")
    if previous.get("base") == base and previous.get("source") == source:
        target = previous["merged_commit"]
    elif integrate or previous:
        target = integrate() if integrate else source
        store.log_event(rid, "unattended_integration", payload=dict(base=base, source=source, merged_commit=target))
        signed = None
    if signed != target:
        raise web._LineageError("UNATTENDED_CHECKLIST_CHANGED", "Review the merge commit again",
                                unattended=web._run_snapshot(store, rid)["unattended"])
    return target


def preview(server, body: dict) -> dict:
    workspace, size = web._expected_workspace(body), body.get("size")
    parent, pause = body.get("parent_run_id"), body.get("pause_after_plan", False)
    if not workspace or size not in (None, "small", "medium", "large") or type(pause) is not bool:
        raise web._BadRequest("Invalid workspace, size or pause_after_plan")
    store, cfg = server.store, server.loader.current
    with store._connect() as conn:
        conn.execute("BEGIN")
        options = body.get("unattended", {})
        marker = None
        if parent is not None:
            row = store._find_run_row(conn, parent) if isinstance(parent, str) else None
            if not row or options:
                raise web._BadRequest("Expected a parent in this workspace without overrides")
            marker = read_snapshot(conn, parent)
            options = {"enabled": False}  # An unmarked parent always keeps the legacy path.
        if marker:
            marker, state, token = store._revision_offer(conn, row, marker, cfg, workspace)
            settings = replace(cfg.unattended, enabled=True, confirm_node_budget=marker.confirm_node_budget,
                               use_recommended_limits=marker.use_recommended_limits)
        else:
            selection = dict(workspace=workspace, lineup=dict(size=size), pause_after_plan=pause, unattended=options)
            try:
                policy = resolve_launch_policy("overnight", body.get("approval_policy"), cfg.policies.require_human_approval_at)
                marker, settings, token = studio_offer(conn, server.repo_path, "", cfg, policy, selection)
            except ValueError as exc:
                raise web._BadRequest(str(exc)) from exc
            state = marker.to_dict()
    history = marker.history_coverage
    return dict(budget(state), workspace=dict(path=workspace[0], generation=workspace[1]), settings=asdict(settings),
                approval_policy=marker.approval_policy.to_dict(), pause_after_plan=marker.pause_after_plan,
                history_coverage=dict(reported=history.reported, total=history.completed), confirmation=token)


def outlier(server, rid: str) -> dict:
    store = server.store
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = store.get_run_lineage_chain(rid, conn=conn)
        if not chain or not read_snapshot(conn, rid):
            raise web._BadRequest("Expected an unattended run")
        root = chain[0]["id"]
        previous = latest_payload(conn, root, "unattended_abnormal")
        if previous.get("abnormal") and "outlier" in previous:
            return previous["outlier"]
        if chain[-1]["archived_at"] is not None:
            raise web.RunTerminalError(rid, "ARCHIVED")
        runs = project_history(conn, server.repo_path)
        if rid not in runs or root not in runs:
            raise web._BadRequest("Run does not belong to this workspace")
        # Compare both outcomes at sign-off without making the pending run a completed sample.
        if runs[rid].status == "READY_FOR_FINAL_GATE":
            runs[rid] = replace(runs[rid], status="COMPLETED", finished_at=web.time.time())
        lineup = latest_payload(conn, root, "guided_launch_selection").get("lineup")
        size = lineup.get("size") if isinstance(lineup, dict) else None

        def lines():
            limits = recommend(runs, size).limits
            return {key: limits[metric]._asdict() for key, metric in WIRE.items()}

        before = lines()
        runs[root] = replace(runs[root], abnormal=True)
        result = dict(before=before, after=lines())
        store._log_event_in_conn(conn, root, "unattended_abnormal", actor="human",
                                 payload=dict(abnormal=True, outlier=result, run_id=rid))
        return result


_CHECKLIST_ANCESTOR_KINDS = (
    "unattended_abnormal",
    "task_scope_extended",
    "failure_retried",
    "auto_approved",
    "auto_retry_audit",
    "role_invoked",
    "role_completed",
)


def checklist(store, run, events, decisions, telemetry) -> dict:
    if not any(e["kind"] == SNAPSHOT_EVENT for e in events):
        return {}
    result = budget(telemetry.get("limit_state") or phase_state(events))
    result.update(merge_sha=run["result_sha"], actions=[],
                  unresolved=[d.get("reason") or d["decision_kind"] for d in decisions])
    for row in store.get_run_lineage_chain(run["id"]):
        current = row["id"] == run["id"]
        history = events if current else store.get_events_by_kinds(row["id"], _CHECKLIST_ANCESTOR_KINDS)
        scopes, active, models = {}, {}, {}
        for event in history:
            kind, p = event["kind"], web._json_object(event["payload_json"])
            node = ("task", event["task_id"]) if event["task_id"] else ("milestone", event["milestone_id"])
            if current and (kind == "final_gate_approved" or kind == "unattended_integration"
                            and (not row["start_sha"] or p["source"] == row["result_sha"])):
                result["merge_sha"] = p["merged_commit"]
            elif kind == "unattended_abnormal" and p.get("outlier"):
                result["outlier"] = p["outlier"]
            elif kind == "task_scope_extended":
                scopes[event["id"]] = p
            elif kind == "failure_retried":
                applied = p.get("applied") or {}
                scope = scopes.get(applied.get("scope_extension_event_id"), {})
                targets = [(k, t) for k in ("task", "milestone") for t in p.get(f"{k}_ids", [])]
                for key in targets:
                    active.pop(key, None)
                    if p.get("source") == "auto_apply":
                        paths = scope.get("added_paths", []) if key == ("task", scope.get("task_id")) else []
                        action = "retry_with_gate_timeout" if applied.get("gate_timeout_event_id") else "retry"
                        active[key] = _action(row["id"], key[1], "retry_with_scope" if paths else action, p, paths)
                        result["actions"].append(active[key])
            elif kind == "auto_approved" and p.get("decision_kind") == "milestone_amendment":
                result["actions"].append(_action(row["id"], node[1], "milestone_amendment", p, []))
            elif kind == "auto_retry_audit" and node in active:
                action = active[node]
                action["added_paths"] = list(dict.fromkeys(action["added_paths"] + p["added_paths"]))
                kinds = {"gate_commands_changed": "verify_cmd", "config_changed": "config"}
                for change in p["changes"]:
                    for reason in change["reasons"]:
                        action["flags"].append(dict(sha=change["commit_sha"], path=change["path"],
                                                    kind=kinds.get(reason, reason), tags=change["tags"]))
                if p["plan_commands_changed"] and not any(f["kind"] == "verify_cmd" for f in action["flags"]):
                    action["flags"].append(dict(sha=p["after_sha"], path="verify_cmd", kind="verify_cmd"))
            elif kind in ("role_invoked", "role_completed"):
                node = (p.get("node_kind") or node[0], p.get("target_id") or node[1])
                role, provider, model = _parse_role_event_meta(event)
                spec = f"{provider}:{model}"
                prior = models.get((node, role), spec)
                models[node, role] = spec
                if node in active:
                    active[node]["calls"].append(event)
                    if spec != prior:
                        active[node]["model_changes"].append({"from": prior, "to": spec})
    for action in result["actions"]:
        calls = action.pop("calls")
        usage, _, cost, _ = _meter_usage(calls, 0, settled=[])
        if usage["completed"] and not usage["unreported_cost_invocations"]:
            action["cost_usd"] = float(cost)
    return {"unattended": result}


def _action(rid, node, kind, payload, paths):
    return dict(run_id=rid, node_id=node, kind=kind, reason=payload.get("reason") or payload.get("note") or "",
                added_paths=paths, model_changes=[], flags=[], cost_usd=None, calls=[])
