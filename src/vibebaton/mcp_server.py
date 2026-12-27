"""Zero-dependency MCP stdio server exposing VibeBaton's async control plane to Antigravity."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import __version__, cli_registry, credentials, review_separation, workflow_recommend
from .approval_policy import resolve_launch_policy
from .cli_runner import check_provider_binary
from .config import BatonConfig, HotReloadConfig, find_config_path
from .db import ActiveRunError, StateStore, _RunRequest
from .engine import OrchestrationEngine, record_model_upgrades
from .git_ops import get_diff_against, is_git_repository, resolve_ref_sha
from .report import generate_battle_report
from .schemas import RunStatus, is_worktree_id

_EXECUTOR_EXIT_WAIT_SEC = 10.0
_DEFAULT_LOGS_LIMIT = 40
_MAX_LOGS_LIMIT = 500
_DETACHED_DAEMONS: list[subprocess.Popen[Any]] = []
_DETACHED_DAEMONS_LOCK = threading.Lock()


class _LaunchReadinessError(ValueError):
    def __init__(self, not_ready: list[workflow_recommend.RoleReadinessIssue]) -> None:
        super().__init__("One or more roles have no ready provider.")
        self.not_ready = not_ready


def _has_symlink_or_reparse(path: Path, stop_at: Path | None = None) -> bool:
    stop_norm = os.path.normcase(str(stop_at.resolve())) if stop_at is not None else None
    cur = path.absolute()
    while True:
        cur_norm = os.path.normcase(str(cur))
        if stop_norm is not None and cur_norm == stop_norm:
            return False
        if cur.is_symlink():
            return True
        if cur.exists() and os.path.normcase(str(cur.resolve())) != cur_norm:
            return True
        if cur.parent == cur:
            return False
        cur = cur.parent


def _phase_budget(store: StateStore, run_id: str) -> dict[str, dict[str, int | float]] | None:
    """Read the committed thresholds. Zero means warning only."""
    snapshot = store.unattended_snapshot(run_id)
    if snapshot is None:
        return None
    return {"warning": asdict(snapshot.warning), "limits": asdict(snapshot.limits)}


def _await_executor_exit(store: StateStore, run_id: str) -> None:
    """Wait for an executor that is leaving a paused or waiting run; refuse while it stays."""
    deadline = time.monotonic() + _EXECUTOR_EXIT_WAIT_SEC
    while store.has_run_executor(run_id):
        if store.is_stop_requested(run_id) or time.monotonic() >= deadline:
            raise ActiveRunError(f"Run {run_id} still has an executor")
        time.sleep(0.1)


def _spawn_detached_daemon(repo_path: Path, config_path: Path, run_id: str) -> int:
    """Launch `vibebaton daemon` completely detached from the MCP server lifecycle."""
    cmd = [
        sys.executable,
        "-P",
        "-m",
        "vibebaton",
        "daemon",
        "--repo",
        str(repo_path),
        "--config",
        str(config_path),
        "--run-id",
        run_id,
    ]
    if not is_worktree_id(run_id):
        raise ValueError("Invalid run ID for daemon launch")
    log_dir = repo_path.resolve() / ".baton" / "logs"
    log_path = log_dir / f"{run_id}.daemon.log"
    if log_path.resolve() != log_path:
        raise OSError("Daemon log path is redirected outside its designated location")
    log_dir.mkdir(parents=True, exist_ok=True)

    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    env = os.environ.copy()
    runtime_root = str(Path(__file__).resolve().parents[1])
    roots = [runtime_root]
    roots.extend(str(Path(entry).resolve()) for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(roots))
    with log_path.open("a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd,
            cwd=str(repo_path),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            creationflags=creationflags,
            start_new_session=(sys.platform != "win32"),
        )
    with _DETACHED_DAEMONS_LOCK:
        _DETACHED_DAEMONS[:] = [p for p in _DETACHED_DAEMONS if p.poll() is None]
        _DETACHED_DAEMONS.append(proc)
    return proc.pid


class VibeBatonMCPServer:
    """Thin MCP control plane backed by SQLite WAL + detached background daemon."""

    TOOLS: list[dict[str, Any]] = [
        {
            "name": "baton_health",
            "description": "Check local CLI providers (claude, codex, opencode), config validity, and provider cooldown status.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string", "description": "Target git repository path (defaults to cwd)."}
                },
            },
        },
        {
            "name": "baton_start",
            "description": "Start a VibeBaton pipeline asynchronously from a Master RFC markdown file. Returns run_id immediately while background daemon executes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string", "description": "Target git repository path."},
                    "rfc_path": {"type": "string", "description": "Path to 00_RFC.md."},
                    "plan_path": {"type": "string", "description": "Optional pre-built 01_PLAN.dag.json path."},
                    "mode": {"type": "string", "enum": ["interactive", "overnight", "panel"], "default": "overnight"},
                    "model_overrides": {
                        "type": "object",
                        "description": "Optional per-role model overrides, e.g. {'bulk_worker': 'deepseek-flash-v5'}.",
                    },
                    "approval_preset": {
                        "type": ["string", "array"],
                        "items": {"type": "string"},
                        "description": (
                            "Optional approval policy: an enabled preset name "
                            "(step_by_step, smart_guard, final_gate_only) or an explicit list of "
                            "gate strings. Defaults to the project policy."
                        ),
                    },
                },
                "required": ["repo_path", "rfc_path"],
            },
        },
        {
            "name": "baton_status",
            "description": "Query current DAG status, milestones, tasks, and provider subscription cooldown windows.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string"},
                    "run_id": {"type": "string", "description": "Optional run_id (defaults to latest run)."},
                },
            },
        },
        {
            "name": "baton_logs",
            "description": "Fetch recent audit events, mechanical gate errors, and review verdicts for a run or task.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string"},
                    "run_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "limit": {
                        "type": "integer",
                        "default": _DEFAULT_LOGS_LIMIT,
                        "minimum": 1,
                        "maximum": _MAX_LOGS_LIMIT,
                    },
                },
            },
        },
        {
            "name": "baton_resolve",
            "description": "Submit a human decision (approve/reject) for a WAITING_HUMAN run and resume background execution.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string"},
                    "run_id": {"type": "string"},
                    "decision": {"type": "string", "enum": ["approve", "reject"]},
                    "note": {"type": "string", "default": ""},
                    "decision_id": {
                        "type": "string",
                        "description": "The one open decision to answer. Required when several are open; "
                                       "omitting it then returns the list and settles nothing.",
                    },
                    "expected_policy_version": {"type": "integer"},
                    "idempotency_key": {"type": "string"},
                    "repair_paths_digest": {"type": "string"},
                },
                "required": ["run_id", "decision"],
            },
        },
        {
            "name": "baton_control",
            "description": "Pause, resume, archive, unarchive a run, or manually escalate a task to the specialist tier.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string"},
                    "run_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["pause", "resume", "escalate_task", "archive", "unarchive"]},
                    "task_id": {"type": "string"},
                    "reason": {"type": "string", "description": "Optional reason when archiving a run."},
                },
                "required": ["run_id", "action"],
            },
        },
        {
            "name": "baton_final_package",
            "description": "Assemble the final gate review package (battle report, milestone reviews, and git diff against base branch) for L0 sign-off.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string"},
                    "run_id": {"type": "string"},
                },
            },
        },
        {
            "name": "baton_list_presets",
            "description": "List workflow presets with their validation results.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "directory": {"type": "string", "description": "Override the default presets directory."},
                },
            },
        },
        {
            "name": "baton_validate_graph",
            "description": "Validate a workflow graph and optionally simulate it with mock handlers.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "graph_path": {
                        "type": "string",
                        "description": "Preset ID or graph file path. Used when both graph inputs are supplied.",
                    },
                    "graph_json": {"type": ["string", "object"], "description": "Graph as a JSON string or object."},
                    "simulate_scenario": {"type": "string", "enum": ["happy_path", "gate_retry", "escalate"]},
                },
                "anyOf": [{"required": ["graph_path"]}, {"required": ["graph_json"]}],
            },
        },
    ]

    def __init__(self, default_repo: Path | None = None, explicit_config: Path | None = None) -> None:
        self.default_repo = (default_repo or Path.cwd()).resolve()
        self.explicit_config = explicit_config.resolve() if explicit_config else None

    def _context(self, args: dict[str, Any]) -> tuple[Path, Path, HotReloadConfig]:
        repo = Path(args["repo_path"]).resolve() if args.get("repo_path") else self.default_repo
        cfg_path = find_config_path(repo, explicit=self.explicit_config)
        return repo, cfg_path, HotReloadConfig(cfg_path)

    @staticmethod
    def _open_store(repo: Path, cfg: BatonConfig, *, request: _RunRequest | None = None) -> StateStore:
        db_rel = Path(cfg.daemon.db_path)
        db_path = db_rel if db_rel.is_absolute() else (repo / db_rel)
        return StateStore(db_path, workspace=repo, _request=request)

    def _resolve_allowed_preset_path(self, raw_path: Path, default_presets: Path, label: str) -> tuple[Path, Path]:
        resolved = raw_path.resolve()
        if resolved.is_relative_to(self.default_repo):
            allowed_root = self.default_repo
        elif resolved.is_relative_to(default_presets):
            allowed_root = default_presets
        else:
            raise ValueError(f"{label} must resolve inside repository or default presets directory")
        if _has_symlink_or_reparse(raw_path, allowed_root):
            raise ValueError(f"{label} must resolve inside repository or default presets directory without symlinks")
        return resolved, allowed_root

    def _load_graph_path(self, graph_path: Any) -> Any:
        from .presets import PRESET_SUFFIX, load_preset, presets_dir

        if not isinstance(graph_path, str) or not graph_path.strip() or "\0" in graph_path:
            raise ValueError("Invalid graph path")

        source = Path(graph_path)
        default_presets = presets_dir().resolve()
        is_explicit = source.is_absolute() or len(source.parts) > 1

        if not is_explicit:
            if source.name.endswith(PRESET_SUFFIX):
                repo_candidate = self.default_repo / source
                if repo_candidate.is_symlink() or repo_candidate.exists():
                    resolved_graph, allowed_root = self._resolve_allowed_preset_path(
                        repo_candidate, default_presets, "Graph path"
                    )
                    return load_preset(resolved_graph, directory=allowed_root)
            return load_preset(graph_path, directory=default_presets)

        raw_graph = source if source.is_absolute() else (self.default_repo / source)
        if not raw_graph.name.endswith(PRESET_SUFFIX):
            raise ValueError(f"Graph path must end with {PRESET_SUFFIX}: {graph_path}")
        resolved_graph, allowed_root = self._resolve_allowed_preset_path(
            raw_graph, default_presets, "Graph path"
        )
        return load_preset(resolved_graph, directory=allowed_root)

    def dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "baton_list_presets":
            from .graph_schema import validate_graph
            from .presets import _load_graph, _preset_paths, presets_dir, summarize_preset

            directory = args.get("directory")
            target_dir: Path | None = None
            if directory is not None:
                if not isinstance(directory, str) or not directory.strip() or "\0" in directory:
                    raise ValueError("Invalid presets directory")
                raw_dir = Path(directory)
                if not raw_dir.is_absolute():
                    raw_dir = self.default_repo / raw_dir
                default_presets = presets_dir().resolve()
                target_dir, _ = self._resolve_allowed_preset_path(raw_dir, default_presets, "Preset directory")
            presets: list[dict[str, Any]] = []
            for path in _preset_paths(target_dir):
                try:
                    graph = _load_graph(path)
                except FileNotFoundError:
                    continue
                summary = summarize_preset(graph, path)
                validation = validate_graph(graph)
                presets.append(
                    {
                        **summary.to_dict(),
                        "valid": validation.valid,
                        "errors": validation.errors,
                        "warnings": validation.warnings,
                    }
                )
            return {"presets": presets, "count": len(presets)}

        if name == "baton_validate_graph":
            from .graph_engine import simulate_graph
            from .graph_schema import WorkflowGraph, validate_graph

            try:
                if "graph_path" in args:
                    graph = self._load_graph_path(args["graph_path"])
                elif "graph_json" in args:
                    graph_json = args["graph_json"]
                    graph = WorkflowGraph.from_dict(
                        json.loads(graph_json) if isinstance(graph_json, str) else graph_json
                    )
                else:
                    raise ValueError("Provide graph_path or graph_json.")
            except (OSError, RecursionError, TypeError, ValueError) as exc:
                return {
                    "valid": False,
                    "errors": [str(exc)],
                    "warnings": [],
                    "entry_nodes": [],
                    "has_cycles": False,
                }

            validation = validate_graph(graph)
            result: dict[str, Any] = {
                "valid": validation.valid,
                "errors": validation.errors,
                "warnings": validation.warnings,
                "entry_nodes": validation.entry_nodes,
                "has_cycles": validation.has_cycles,
            }
            if validation.valid and "simulate_scenario" in args:
                simulation = simulate_graph(graph, args["simulate_scenario"])
                result["simulation"] = {
                    "status": simulation.status,
                    "visited_nodes": simulation.visited_nodes,
                    "trace": [event.to_dict() for event in simulation.trace],
                }
            return result

        repo, cfg_path, loader = self._context(args)
        cfg = loader.current

        if name == "baton_start":
            raw_rfc_arg = args.get("rfc_path")
            if not isinstance(raw_rfc_arg, str) or not raw_rfc_arg.strip() or "\0" in raw_rfc_arg:
                raise ValueError("rfc_path must be a non-empty string")

            raw_plan_arg = args.get("plan_path")
            plan: Path | None = None
            if raw_plan_arg is not None and raw_plan_arg != "":
                if not isinstance(raw_plan_arg, str) or "\0" in raw_plan_arg:
                    raise ValueError("plan_path must be a string")
                raw_plan = Path(raw_plan_arg)
                if not raw_plan.is_absolute():
                    raw_plan = repo / raw_plan
                resolved_plan = raw_plan.resolve()
                if not resolved_plan.is_relative_to(repo) or _has_symlink_or_reparse(raw_plan, repo):
                    raise ValueError(f"Plan path must resolve inside repository without symlinks: {raw_plan_arg}")
                if not resolved_plan.is_file():
                    raise ValueError(f"Plan file missing: {resolved_plan}")
                plan = resolved_plan

            mode = args.get("mode", "overnight")
            if not isinstance(mode, str) or mode not in ("interactive", "overnight", "panel"):
                raise ValueError(f"Unsupported run mode: {mode!r}")

            raw_overrides = args.get("model_overrides")
            if raw_overrides is None:
                model_overrides: dict[str, str] = {}
            elif not isinstance(raw_overrides, dict) or any(
                not isinstance(k, str) or not isinstance(v, str)
                for k, v in raw_overrides.items()
            ):
                raise ValueError("model_overrides must be a dict[str, str]")
            else:
                model_overrides = dict(raw_overrides)

            # Resolve even when omitted so the run baseline is snapshotted before dispatch.
            raw_preset = args.get("approval_preset")
            if "approval_preset" in args and not isinstance(raw_preset, (str, list)):
                raise ValueError("Invalid approval_preset (must be a preset name or a list of gate strings)")
            try:
                approval_policy = resolve_launch_policy(
                    mode, raw_preset, cfg.policies.require_human_approval_at,
                )
            except ValueError as exc:
                raise ValueError(f"Invalid approval_preset ({exc})") from exc

            raw_rfc = Path(raw_rfc_arg)
            if not raw_rfc.is_absolute():
                raw_rfc = repo / raw_rfc
            rfc = raw_rfc.resolve()
            if not rfc.is_relative_to(repo) or _has_symlink_or_reparse(raw_rfc, repo):
                raise ValueError(f"RFC path must resolve inside repository without symlinks: {raw_rfc_arg}")
            if not rfc.exists():
                raise FileNotFoundError(f"RFC file not found: {rfc}")
            if not rfc.is_file():
                raise ValueError(f"RFC path is not a regular file: {rfc}")

            credentials_path = credentials.default_credentials_path()
            scan = cli_registry.scan_host_clis(repo, cfg, credentials_path, max_age_sec=0)
            snapshot = workflow_recommend.build_readiness_snapshot(repo, cfg, credentials_path, scan_result=scan)
            hints = workflow_recommend.provider_hints(snapshot, scan, cfg)
            readiness = workflow_recommend.evaluate_role_readiness(
                cfg, snapshot, hints, model_overrides=model_overrides,
            )
            if readiness.not_ready:
                raise _LaunchReadinessError(readiness.not_ready)

            store = self._open_store(repo, cfg)
            if is_git_repository(repo):
                engine = OrchestrationEngine(repo, loader, store)
                run_id = engine.create_run(
                    rfc,
                    mode=mode,
                    plan_path=plan,
                    model_overrides=model_overrides,
                    approval_policy=approval_policy,
                    ready_providers=workflow_recommend._ready_providers(snapshot),
                )
            else:
                run_id = store.create_run(
                    repo_path=repo,
                    cfg=cfg,
                    rfc_path=rfc,
                    plan_path=plan,
                    mode=mode,
                    model_overrides=model_overrides,
                    approval_policy=approval_policy,
                )
                record_model_upgrades(store, run_id, cfg, mode, model_overrides or {})
            with store.daemon_launch(run_id, RunStatus.FAILED):
                notice = review_separation.inactive_notice(*store.load_review_separation_snapshot(run_id))
                budget = _phase_budget(store, run_id)
                pid = _spawn_detached_daemon(repo, cfg_path, run_id)
            store.log_event(run_id, "daemon_spawned", message=f"Detached daemon started (pid={pid})")
            response: dict[str, Any] = {
                "run_id": run_id,
                "daemon_pid": pid,
                "status": "STARTED",
                "message": f"Pipeline '{run_id}' dispatched to detached background daemon (pid={pid}).",
            }
            if budget is not None:
                response["phase_budget"] = budget
            warnings: list[Any] = list(readiness.warnings)
            if notice:
                warnings.append({"code": "review_separation_inactive", "message": notice})
            if warnings:
                response["warnings"] = warnings
            return response

        request = None
        if ((name == "baton_resolve" and args.get("decision_id") is None)
                or (name == "baton_control" and args.get("action") == "resume")):
            request = _RunRequest(str(args["run_id"]))
        store = self._open_store(repo, cfg, request=request)
        observed = request.event_id if request else None

        if name == "baton_health":
            from .http_provider import probe_http_provider

            checks: list[dict[str, Any]] = []
            for p in cfg.providers.values():
                if p.type == "http":
                    ok, detail = probe_http_provider(p)
                    checks.append(
                        {
                            "provider": p.name,
                            "type": "http",
                            "ok": ok,
                            "binary": "",
                            "resolved": "",
                            "detail": detail,
                        }
                    )
                else:
                    checks.append(check_provider_binary(p))
            return {
                "version": __version__,
                "repo": str(repo),
                "config_path": str(cfg_path),
                "providers": checks,
                "quotas": store.get_all_quotas(),
                "roles": {
                    r.name: {"provider": r.provider, "model": r.model}
                    for r in cfg.roles.values()
                },
            }

        if name == "baton_status":
            run = store.get_run(args["run_id"]) if args.get("run_id") else store.get_latest_run()
            if not run:
                return {"error": "No runs found in state store."}
            rid = run["id"]
            return {
                "run": run,
                "milestones": store.get_milestones(rid),
                "tasks": store.get_tasks(rid),
                "quotas": store.get_all_quotas(),
            }

        if name == "baton_logs":
            raw_limit = args.get("limit")
            if raw_limit is None:
                limit = _DEFAULT_LOGS_LIMIT
            elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 1:
                raise ValueError("limit must be a positive integer")
            else:
                limit = min(raw_limit, _MAX_LOGS_LIMIT)
            run = store.get_run(args["run_id"]) if args.get("run_id") else store.get_latest_run()
            if not run:
                return {"error": "No runs found."}
            events = store.get_events(
                run["id"],
                task_id=args.get("task_id"),
                limit=limit,
            )
            return {"run_id": run["id"], "events": events}

        if name == "baton_resolve":
            rid = str(args["run_id"])
            decision = str(args["decision"])
            note = str(args.get("note", ""))
            named = args.get("decision_id")
            key = args.get("idempotency_key")
            receipt = store._resolution_receipt(rid, key)
            run = None if receipt else store.get_run(rid)
            if decision == "approve" and run:
                if run["status"] == RunStatus.WAITING_HUMAN.value:
                    _await_executor_exit(store, rid)
                issue = workflow_recommend.rescan_open_auth_decision(
                    store, rid, repo, cfg, None if named is None else str(named))
                if issue is not None:
                    raise ValueError(workflow_recommend.format_provider_readiness_hint(issue))
            if named is None and args.get("repair_paths_digest") is not None:
                raise ValueError("repair_paths_digest requires decision_id")
            if named is not None or (key is not None and (receipt or store.list_open_decisions(rid))):
                result = store.resolve_decision(
                    rid, decision, note, decision_id=None if named is None else str(named),
                    expected_policy_version=args.get("expected_policy_version"), idempotency_key=key,
                    repair_paths_digest=args.get("repair_paths_digest"), observed_event_id=observed,
                    require_idle_executor=named is None,
                )
            else:
                result = store.record_human_decision(
                    rid, decision, note, preserve_pause=True, require_single=True, observed_event_id=observed,
                    idempotency_key=key, expected_policy_version=args.get("expected_policy_version"),
                )
            pid = None
            if result["should_start_daemon"]:
                pid, _, error = store.launch_after_resolution(
                    rid, lambda: _spawn_detached_daemon(repo, cfg_path, rid),
                    idempotency_key=key, decision_id=named, event_id=result.get("launch_event_id"))
                if error is not None:
                    raise ValueError(error)
            return {"run_id": rid, "decision": decision, "resumed_daemon_pid": pid}

        if name == "baton_control":
            rid = str(args["run_id"])
            action = str(args["action"])
            if action == "pause":
                store.pause_run(rid, summary="Paused by user/host", manual_request="Run pause requested via MCP")
                return {"run_id": rid, "status": "PAUSED"}
            if action == "resume":
                run = store.get_run(rid)
                if run and run["status"] == RunStatus.PAUSED.value:
                    _await_executor_exit(store, rid)
                event_id = store.resume_run(rid, manual_request="Run resume requested via MCP",
                                            observed_event_id=observed)
                launch = store.launch_after_resolution(
                    rid, lambda: _spawn_detached_daemon(repo, cfg_path, rid),
                    idempotency_key=None, event_id=event_id, manual_resume=True)
                return {"run_id": rid, "status": "RESUMED", "daemon_pid": launch.pid}
            if action == "escalate_task":
                tid = str(args.get("task_id", ""))
                target_role = store.escalate_task(rid, tid)
                return {"run_id": rid, "task_id": tid, "escalated_to": target_role}
            if action == "archive":
                raw_reason = args.get("reason")
                if raw_reason is not None and (not isinstance(raw_reason, str) or len(raw_reason) > 500):
                    raise ValueError("reason must be a string of at most 500 characters")
                run = store.archive_run(rid, reason=raw_reason, actor="mcp")
                return {
                    "run_id": rid,
                    "status": run["status"],
                    "archived_at": run.get("archived_at"),
                    "archive_reason": run.get("archive_reason"),
                }
            if action == "unarchive":
                run = store.unarchive_run(rid, actor="mcp")
                return {"run_id": rid, "status": run["status"], "archived_at": None}
            raise ValueError(f"Unsupported control action: {action}")

        if name == "baton_final_package":
            run = store.get_run(args["run_id"]) if args.get("run_id") else store.get_latest_run()
            if not run:
                return {"error": "No runs found."}
            rid = run["id"]
            report_md = generate_battle_report(store, rid)
            if Path(run["repo_path"]).resolve() != repo:
                raise ValueError(f"Run '{rid}' is not in this repository")
            if run["start_sha"]:
                base = store.get_run_lineage_chain(rid)[0]["start_sha"]
                head = run["result_sha"] or f"refs/heads/{OrchestrationEngine.run_branch(rid)}"
            else:
                base = f"refs/heads/{cfg.daemon.base_branch}"
                head = f"refs/heads/{cfg.daemon.dev_branch}"
            diff_text = get_diff_against(
                repo,
                base_ref=resolve_ref_sha(repo, base),
                head_ref=resolve_ref_sha(repo, head),
                max_chars=30000,
            )
            return {
                "run_id": rid,
                "status": run["status"],
                "battle_report_markdown": report_md,
                "milestones": store.get_milestones(rid),
                "diff_dev_vs_base": diff_text,
            }

        raise ValueError(f"Unknown tool: {name}")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(req, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        has_id = "id" in req
        req_id = req.get("id")
        method = req.get("method")
        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        # JSON-RPC notifications omit "id" and expect no reply; explicit "id": None is a request.
        if not has_id:
            return None

        raw_params = req.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif not isinstance(raw_params, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: expected object"},
            }
        else:
            params = raw_params

        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "vibebaton", "version": __version__},
                    },
                }
            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.TOOLS}}
            if method == "tools/call":
                raw_name = params.get("name")
                raw_args = params.get("arguments")
                if not isinstance(raw_name, str) or not raw_name or (
                    raw_args is not None and not isinstance(raw_args, dict)
                ):
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": "Invalid params for tools/call"},
                    }
                tool_args = raw_args if raw_args is not None else {}
                payload = self.dispatch_tool(raw_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}
                        ],
                        "isError": False,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            if method == "tools/call":
                if isinstance(exc, _LaunchReadinessError):
                    message = json.dumps({
                        "error": str(exc), "code": "role_provider_not_ready", "not_ready": exc.not_ready,
                    }, indent=2, ensure_ascii=False)
                else:
                    message = f"Error: {exc}"
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": message}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_stdio(self) -> None:
        """Serve newline-delimited JSON-RPC 2.0 MCP messages on stdin/stdout."""
        # MCP is UTF-8, while Windows pipes default to the system code page. With backslashreplace an
        # invalid byte is a parse error and a lone surrogate a valid JSON escape. Neither ends the server.
        for stream in (sys.stdin, sys.stdout):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
