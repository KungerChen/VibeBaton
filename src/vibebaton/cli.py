"""VibeBaton CLI (`baton`): doctor, init, run, daemon, status, resolve, report, mcp, promote-seed."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import webbrowser
from dataclasses import replace
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from vibebaton import RESOURCE_ROOT
from . import (
    __version__, case_export, cli_registry, model_catalog, pricing, review_separation, web_auth, workflow_recommend,
)
from .approval_policy import APPROVAL_PRESETS, KNOWN_DISABLED_PRESETS, resolve_launch_policy
from .cli_runner import check_provider_binary, invoke_provider, run_provider_cli
from .config import BatonConfig, HotReloadConfig, find_config_path, parse_config_dict
from .credentials import default_credentials_path
from .db import (
    ActiveRunError, DecisionConflictError, RunTerminalError, StateStore, _RunRequest, _validate_policy_version,
    resolve_plan_file,
)
from .engine import OrchestrationEngine, record_model_upgrades
from .git_ops import GitError, _is_link_or_reparse, is_git_repository
from .mcp_server import VibeBatonMCPServer, _await_executor_exit, _phase_budget, _spawn_detached_daemon
from .notifier import AttentionEvent, AttentionNotifier, mask_webhook_url
from .report import generate_battle_report
from .scene_mode import target_options
from .schemas import RunStatus, TaskStatus, is_worktree_id


def _rmtree_readonly_retry(path: Path) -> None:
    """Remove a directory tree, clearing read-only attributes and retrying transient Windows locks."""
    def _handle_exc(func: Callable[..., Any], target: str, exc: BaseException) -> None:
        if not isinstance(exc, OSError):
            raise exc
        winerror = getattr(exc, "winerror", None)
        if not (isinstance(exc, PermissionError) or winerror in (5, 32)):
            raise exc
        chmod_mode = stat.S_IWRITE if sys.platform == "win32" else (stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        for delay in (0.0, 0.05, 0.15):
            if delay:
                time.sleep(delay)
            try:
                os.chmod(target, chmod_mode)
            except OSError:
                pass
            try:
                func(target)
                return
            except OSError as retry_exc:
                retry_winerror = getattr(retry_exc, "winerror", None)
                if not (isinstance(retry_exc, PermissionError) or retry_winerror in (5, 32)):
                    raise retry_exc
                exc = retry_exc
        raise exc

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_exc)
    else:
        shutil.rmtree(path, onerror=lambda func, target, exc_info: _handle_exc(func, target, exc_info[1]))


def _package_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _resolve_store(
    repo: Path, config_path: Path, *, request: _RunRequest | None = None,
) -> tuple[HotReloadConfig, StateStore]:
    loader = HotReloadConfig(config_path)
    db_rel = Path(loader.current.daemon.db_path)
    db_path = db_rel if db_rel.is_absolute() else (repo / db_rel)
    return loader, StateStore(db_path, workspace=repo, _request=request)


def _load_store_or_report(
    repo_arg: str,
    config_arg: str | None,
    *,
    request: _RunRequest | None = None,
) -> tuple[Path, Path, HotReloadConfig, StateStore] | None:
    try:
        repo = Path(repo_arg).resolve()
        cfg_path = find_config_path(repo, explicit=Path(config_arg) if config_arg else None)
        loader, store = _resolve_store(repo, cfg_path, request=request)
        return repo, cfg_path, loader, store
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return None


def _print_model_upgrades(cfg: BatonConfig) -> None:
    """List every configured role primary and fallback whose model has a successor in the cache."""
    uses = []
    for name, role in cfg.roles.items():
        uses.append(model_catalog.UpgradeUse("role", name, role.model, role.provider))
        for index, target in enumerate(role.fallback):
            uses.append(model_catalog.UpgradeUse("fallback", f"{name}:{index}", target.model, target.provider))
    upgrades = model_catalog.model_upgrades(uses, model_catalog.get_model_catalog()["models"])
    if not upgrades:
        print("  (none)")
    for upgrade in upgrades:
        status = "provider confirmed" if upgrade["availability"] == "provider_list" else "public feed only"
        for slot in upgrade["slots"]:
            location = f"{slot['id']} (primary)"
            if slot["kind"] == "fallback":
                role_name, index_text = slot["id"].rsplit(":", 1)
                location = f"{role_name} (fallback {int(index_text) + 1})"
            spec = slot["from_spec"]
            if ":" not in spec:
                spec = f"{upgrade['provider']}:{spec}"
            print(f"  - {location:<40} {spec} -> {upgrade['to_model']}  [{status}]")


def cmd_init(args: argparse.Namespace) -> int:
    try:
        repo = Path(args.repo).resolve()
        baton_dir = repo / ".baton"
        baton_dir.mkdir(parents=True, exist_ok=True)
        target_cfg = baton_dir / "baton.toml"
        example_cfg = RESOURCE_ROOT / "baton.example.toml"

        if target_cfg.exists() and not args.force:
            print(f"[skip] Config already exists: {target_cfg} (use --force to overwrite)")
        else:
            shutil.copy2(example_cfg, target_cfg)
            print(f"[ok] Created config: {target_cfg}")

        rfc_template = baton_dir / "00_RFC.md"
        if not rfc_template.exists():
            rfc_template.write_text(
                "# Master RFC (00_RFC.md)\n\n"
                "## 1. Goal\nDescribe what you want VibeBaton to build.\n\n"
                "## 2. Constraints & Non-Goals\n- Tech stack:\n- Out of scope:\n\n"
                "## 3. Acceptance Criteria\n- [ ] All tests pass\n",
                encoding="utf-8",
            )
            print(f"[ok] Created starter RFC: {rfc_template}")
    except OSError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    print("\nNext steps:")
    print(f"  1. Review/edit {target_cfg}")
    print(f"  2. Run: baton doctor --repo \"{repo}\"")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    loaded = _load_store_or_report(args.repo, args.config)
    if loaded is None:
        return 1
    repo, cfg_path, loader, store = loaded
    cfg = loader.current

    print(f"VibeBaton Doctor v{__version__}")
    print(f"  Repo   : {repo}")
    print(f"  Config : {cfg_path}")
    print(f"  Python : {sys.version.split()[0]}")

    git_ok = shutil.which("git") is not None
    print(f"  Git    : {'OK' if git_ok else 'MISSING'}")

    print("\nProviders:")
    all_ok = git_ok
    for pname, pcfg in cfg.providers.items():
        if pcfg.type == "http":
            from .http_provider import probe_http_provider

            ok, detail = probe_http_provider(pcfg)
            badge = "OK  " if ok else "MISS"
            print(f"  [{badge}] {pname:<14} type=http       concurrency={pcfg.max_concurrency}  ({detail})")
            if not ok:
                all_ok = False
        else:
            res = check_provider_binary(pcfg)
            badge = "OK  " if res["ok"] else "MISS"
            print(f"  [{badge}] {pname:<14} cmd={res['binary']:<10} concurrency={pcfg.max_concurrency}  ({res['detail']})")
            if not res["ok"]:
                all_ok = False

    print("\nRole Routing:")
    for rname, rcfg in cfg.roles.items():
        fb = ", ".join(f"{f.provider}:{f.model}" for f in rcfg.fallback) or "-"
        print(f"  - {rname:<26} -> {rcfg.provider}:{rcfg.model}  (fallback: {fb})")

    print("\nModel Upgrades:")
    _print_model_upgrades(cfg)

    smoke_role = getattr(args, "role", None)
    if smoke_role:
        try:
            role_cfg, prov_cfg = cfg.resolve_role(smoke_role)
        except KeyError as exc:
            print(f"[error] {exc.args[0] if exc.args else exc}", file=sys.stderr)
            return 1
        if prov_cfg is None:
            print(f"\n[info] Role '{smoke_role}' is host_native (no CLI smoke test needed).")
            return 0
        print(f"\nRunning live smoke test for role '{smoke_role}' ({prov_cfg.name}/{role_cfg.model})...")
        smoke_dir = repo / ".baton" / "doctor_smoke"
        smoke_model = role_cfg.model
        smoke_effort: str | None = None
        if prov_cfg.type == "http" and "@" in smoke_model:
            smoke_model, smoke_effort = smoke_model.split("@", 1)
        res = asyncio.run(
            invoke_provider(
                prov_cfg,
                prompt='Respond ONLY with this exact JSON object: {"status": "ok"}',
                model=smoke_model,
                effort=smoke_effort,
                cwd=repo,
                prompt_file=smoke_dir / f"{smoke_role}.prompt.md",
                output_file=smoke_dir / f"{smoke_role}.out.json",
                default_stall_timeout=60,
                default_hard_timeout=90,
                cli_executor=run_provider_cli,
                pricing_settings=cfg.pricing,
            )
        )
        print(f"  Smoke Result: status={res.status} exit={res.exit_code} duration={res.duration_sec:.2f}s")
        if res.prompt_tokens + res.completion_tokens > 0:
            cost_note = f" cost=${res.cost_usd:.4f}" if res.cost_usd is not None else ""
            print(
                f"  Usage: prompt={res.prompt_tokens:,} completion={res.completion_tokens:,} "
                f"cached={res.cached_tokens:,}{cost_note}"
            )
        preview = (res.parsed_text or res.output_file_text or res.stdout).strip()
        if res.status == "ok" and preview:
            print(f"  OUTPUT: {preview[:200]}")
        if res.status != "ok":
            print(f"  STDERR: {res.stderr.strip()[-600:]}")
            return 1

    quotas = store.get_all_quotas()
    if quotas:
        print("\nQuota Cooldowns:")
        for q in quotas:
            print(f"  - {q['provider']}: remaining={q['remaining_sec']:.0f}s hits={q['cooldown_hits']}")

    return 0 if all_ok else 1


def _parse_overrides(pairs: list[str] | None) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"Invalid --override '{item}'; expected role=model or role=provider:model")
        k, v = item.split("=", 1)
        overrides[k.strip()] = v.strip()
    return overrides


def _parse_approval_preset(raw: str | None) -> str | list[str] | None:
    """Map CLI input to the preset name or gate list accepted by the resolver."""
    if raw is None:
        return None
    value = raw.strip()
    if value in APPROVAL_PRESETS or value in KNOWN_DISABLED_PRESETS:
        return value
    return [gate.strip() for gate in value.split(",")]


def _read_last_used_panelists(path: Path) -> list[dict[str, Any]] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    last_used = data.get("last_used") if isinstance(data, dict) else None
    panelists = last_used.get("panelists") if isinstance(last_used, dict) else None
    return panelists if isinstance(panelists, list) and all(isinstance(m, dict) for m in panelists) else None


def cmd_run(args: argparse.Namespace) -> int:
    try:
        repo = Path(args.repo).resolve()
        rfc_path = Path(args.rfc)
        if not rfc_path.is_absolute():
            rfc_path = (repo / rfc_path).resolve()

        cfg_path = find_config_path(repo, explicit=Path(args.config) if args.config else None)
        loader = HotReloadConfig(cfg_path)
        cfg = loader.current
        plan_path = resolve_plan_file(repo, Path(args.plan)) if args.plan else None
        overrides = _parse_overrides(args.override)
        approval_policy = resolve_launch_policy(
            args.mode,
            _parse_approval_preset(getattr(args, "approval_preset", None)),
            cfg.policies.require_human_approval_at,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not rfc_path.is_file():
        print(f"RFC file missing or not a file: {rfc_path}", file=sys.stderr)
        return 2

    try:
        credentials_path = default_credentials_path()
        scan = cli_registry.scan_host_clis(repo, cfg, credentials_path, max_age_sec=0)
        models = model_catalog.get_model_catalog()["models"] if args.mode == "panel" else None
        snapshot = workflow_recommend.build_readiness_snapshot(
            repo, cfg, credentials_path, scan_result=scan, models=models,
        )
        hints = workflow_recommend.provider_hints(snapshot, scan, cfg)
        readiness = workflow_recommend.evaluate_role_readiness(cfg, snapshot, hints, model_overrides=overrides)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if readiness.not_ready:
        for issue in readiness.not_ready:
            hint = workflow_recommend.format_role_readiness_hint(issue)
            print(f"[error] role_provider_not_ready {hint}", file=sys.stderr)
        return 1

    cli_panel_plan: dict[str, Any] | None = None
    if args.mode == "panel":
        from .panel import PanelPhaseError, resolve_cli_panel_settings

        last_used_panelists = _read_last_used_panelists(credentials_path.with_name("lineup_profiles.json"))
        try:
            panel_settings, cli_panel_plan = resolve_cli_panel_settings(
                cfg,
                auto_team_override=getattr(args, "auto_panel", None),
                ready_providers=[p.provider_id for p in snapshot.providers if p.provider_ready and p.credential_ready],
                models=snapshot.catalog,
                last_used_panelists=last_used_panelists,
            )
        except PanelPhaseError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        members_desc = ", ".join(f"{m.perspective}={m.provider}:{m.model}" for m in panel_settings.members)
        print(f"[panel] source={cli_panel_plan.get('source')} {members_desc}")

    for warning in readiness.warnings:
        hint = workflow_recommend.format_role_readiness_hint(warning)
        print(f"[warn] {warning['code']} {hint} Ready fallback is {warning['fallback']}.", file=sys.stderr)

    engine: OrchestrationEngine | None = None
    try:
        _, store = _resolve_store(repo, cfg_path)
        if is_git_repository(repo):
            engine = OrchestrationEngine(repo_path=repo, config_loader=loader, store=store)
            run_id = engine.create_run(
                rfc_path,
                mode=args.mode,
                plan_path=plan_path,
                model_overrides=overrides,
                approval_policy=approval_policy,
                cli_panel_plan=cli_panel_plan,
                ready_providers=workflow_recommend._ready_providers(snapshot),
            )
        else:
            run_id = store.create_run(
                repo_path=repo,
                cfg=cfg,
                rfc_path=rfc_path,
                plan_path=plan_path,
                mode=args.mode,
                model_overrides=overrides,
                approval_policy=approval_policy,
            )
            record_model_upgrades(store, run_id, cfg, args.mode, overrides, panel_plan=cli_panel_plan)
        with store.daemon_launch(run_id, RunStatus.FAILED):
            notice = review_separation.inactive_notice(*store.load_review_separation_snapshot(run_id))
            if notice:
                print(f"[warn] review_separation_inactive {notice}", file=sys.stderr)
            budget = _phase_budget(store, run_id)
            if budget is not None:
                print(f"[phase_budget] {json.dumps(budget)}", flush=True)
    except (ActiveRunError, GitError, ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if cli_panel_plan is not None:
        store.log_event(
            run_id,
            "panel_team_selected",
            actor="cli",
            message=f"Panel team selected ({cli_panel_plan.get('source')})",
            payload=cli_panel_plan,
        )

    if args.detach:
        with store.daemon_launch(run_id, RunStatus.FAILED):
            pid = _spawn_detached_daemon(repo, cfg_path, run_id)
        print(f"[ok] Detached background run started: run_id={run_id} pid={pid}")
        return 0

    if engine is None:
        engine = OrchestrationEngine(repo_path=repo, config_loader=loader, store=store)
    status = asyncio.run(engine.execute_run(run_id))
    print(f"[done] run_id={run_id} final_status={status.value}")
    _print_open_decisions(store, run_id)
    return 0 if status.value in ("READY_FOR_FINAL_GATE", "COMPLETED") else 1


def cmd_daemon(args: argparse.Namespace) -> int:
    loaded = _load_store_or_report(args.repo, args.config)
    if loaded is None:
        return 1
    repo, _, loader, store = loaded
    engine = OrchestrationEngine(repo_path=repo, config_loader=loader, store=store)
    status = asyncio.run(engine.execute_run(args.run_id))
    return 0 if status.value in ("READY_FOR_FINAL_GATE", "COMPLETED", "WAITING_HUMAN", "PAUSED") else 1


def _reconfigure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")


def cmd_status(args: argparse.Namespace) -> int:
    _reconfigure_stdio()
    loaded = _load_store_or_report(args.repo, args.config)
    if loaded is None:
        return 1
    _, _, _, store = loaded
    run = store.get_run(args.run_id) if args.run_id else store.get_latest_run()
    if not run:
        if args.run_id:
            print(f"[error] Run not found: {args.run_id}", file=sys.stderr)
            return 1
        if args.json:
            print(
                json.dumps(
                    {
                        "run": None,
                        "milestones": [],
                        "tasks": [],
                        "quotas": store.get_all_quotas(),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        print("No runs recorded yet.")
        return 0
    rid = run["id"]
    if args.json:
        print(
            json.dumps(
                {
                    "run": run,
                    "milestones": store.get_milestones(rid),
                    "tasks": store.get_tasks(rid),
                    "quotas": store.get_all_quotas(),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(f"Run: {rid}  status={run['status']}  mode={run['mode']}")
    if run.get("summary"):
        print(f"Summary: {run['summary']}")
    _print_open_decisions(store, rid)
    for m in store.get_milestones(rid):
        print(f"\n  Milestone {m['id']} [{m['status']}] — {m['title']} ({m['branch_name']})")
        for t in store.get_tasks(rid, milestone_id=m["id"]):
            esc = " [ESCALATED]" if t["escalated"] else ""
            print(
                f"    - {t['id']} [{t['status']:<13}] ({t['tier']}/{t['current_role']}){esc} {t['title']}"
            )
    return 0


_SEPARATION_CHOICES = {
    "reassign_reviewer": "review with another model, named by --review-model provider:model[@effort]",
    "waive_once": "let the same model review this once; asks you to confirm in the terminal",
    "redo": "run this step again; with the same models it usually stops here again",
    "abort": "end the run; it cannot be continued",
}


def _open_decisions(store: StateStore, run_id: str):
    """Each open decision and its opening event; one without an eligible model adds the choices and the blocked models."""
    openings = store.waiting_decision_payloads(run_id)
    for row in store.list_open_decisions(run_id):
        opening = openings.get(row["decision_id"], {})
        stuck = opening.get("reason") == review_separation.ERROR_UNSATISFIABLE
        yield row, opening, *(review_separation.decision_choices(store, row, opening) if stuck else ([], []))


def _print_open_decisions(store: StateStore, run_id: str) -> None:
    _reconfigure_stdio()
    for row, opening, choices, blocked in _open_decisions(store, run_id):
        print(f"\n  Waiting for your decision on {row['task_id'] or row['milestone_id'] or 'the run'} "
              f"(decision {row['decision_id']})")
        if not choices:
            print(f"    {opening.get('prompt') or row['decision_kind']}")
            continue
        if blocked:
            why = f"No review model is available. These write the code and may not review it: {', '.join(blocked)}"
        elif row["task_id"] or row["milestone_id"]:
            why = "No model is available to change it: each has already reviewed the code."
            if not row["task_id"]:
                why += " Choose another fix model for this milestone in Studio first, then redo."
        else:  # v1.4.0 named no node when the plan check stopped a run
            why = "No model may do one of the planned reviews. Choose redo first; then you can choose another model."
        print(f"    {why}")
        print(f"    baton resolve --run-id {run_id} --decision-id {row['decision_id']} --resume --decision CHOICE")
        for choice in choices:
            print(f"      {choice:<18} {_SEPARATION_CHOICES[choice]}")


def _typed_yes(prompt: str) -> bool:
    """Whether a person at a terminal typed yes. On Windows a redirected NUL counts as a terminal but is empty."""
    try:
        return sys.stdin.isatty() and input(prompt).strip().lower() == "yes"
    except EOFError:
        return False


def cmd_resolve(args: argparse.Namespace) -> int:
    request = _RunRequest(args.run_id) if args.decision_id is None else None
    loaded = _load_store_or_report(args.repo, args.config, request=request)
    if loaded is None:
        return 1
    repo, cfg_path, loader, store = loaded
    manual = args.resume and args.decision == "approve" and args.decision_id is None
    observed = request.event_id if request else None
    key = args.idempotency_key
    try:
        _validate_policy_version(args.expected_policy_version)
        receipt = store._resolution_receipt(args.run_id, key)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    run = None if receipt else store.get_run(args.run_id)
    separation = args.decision in review_separation.OPTIONS
    waiting = [] if receipt else list(_open_decisions(store, args.run_id))
    # Resolving a review-separation wait with a generic decision would bypass the explicit choice.
    stuck = len(waiting) == 1 and waiting[0][2]
    if (args.decision == "approve" or separation) and run and run["status"] == RunStatus.WAITING_HUMAN.value:
        try:
            _await_executor_exit(store, args.run_id)
        except ActiveRunError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
    if args.decision == "approve" and run:
        issue = workflow_recommend.rescan_open_auth_decision(store, args.run_id, repo, loader.current, args.decision_id)
        if issue is not None:
            print(f"[error] {workflow_recommend.format_provider_readiness_hint(issue)}", file=sys.stderr)
            return 1
    if not receipt and args.decision == "waive_once" and not _typed_yes(
            "The model that wrote this code will also review it, this once. Type yes to allow: "):
        print("[error] Only a person at a terminal can allow a one-time waiver. Nothing was recorded.", file=sys.stderr)
        return 1

    def launch(key: str | None = None, decision_id: str | None = None, *,
               event_id: int | None = None, deferred: bool = False) -> int:
        pid, status, error = store.launch_after_resolution(
            args.run_id, lambda: _spawn_detached_daemon(repo, cfg_path, args.run_id),
            idempotency_key=key, decision_id=decision_id, event_id=event_id, deferred=deferred,
        )
        if error or (deferred and pid is None):
            message = error or f"No pending approval to resume ({status})."
            print(f"[error] {message}", file=sys.stderr)
            return 1
        if pid is not None:
            print(f"[ok] Resumed detached daemon (pid={pid})")
        return 0

    if args.decision_id is not None or separation or stuck or (key is not None and (receipt or waiting)):
        # Purpose-bound decisions, including exact path requests, are settled by ID only.
        readiness = None
        try:
            if not receipt and args.decision == "reassign_reviewer":
                credentials_path = default_credentials_path()
                readiness = workflow_recommend.build_readiness_snapshot(
                    repo, loader.current, credentials_path, models=model_catalog.get_model_catalog()["models"],
                    scan_result=cli_registry.scan_host_clis(repo, loader.current, credentials_path, max_age_sec=0))
                if args.review_model:
                    review_separation.check_new_reviewer(store, args.run_id, args.review_model, loader.current, readiness)
            result = store.resolve_decision(
                args.run_id, args.decision, args.note, decision_id=args.decision_id,
                expected_policy_version=args.expected_policy_version, idempotency_key=key,
                repair_paths_digest=args.repair_paths_digest, review_model=args.review_model, source="human",
                observed_event_id=observed, require_idle_executor=key is not None and args.decision_id is None,
            )
        except ValueError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            if readiness is not None:
                blocked = {model for *_, models in waiting for model in models}
                print("Available for --review-model: " + (", ".join(
                    review_separation.option_spec(option) for option in review_separation.review_options(
                        store, args.run_id, loader.current, target_options(readiness))
                    if option["model"].lower() not in blocked) or "none"), file=sys.stderr)
            return 1
        if key is not None:
            receipt = receipt or store._resolution_receipt(args.run_id, key)
            settled = receipt.get("decision_id") if receipt else None
            target = f"decision {settled} of " if settled else ""
            print(f"[ok] Recorded response for {target}run {args.run_id} ({result['run_status']})")
        else:
            settled = args.decision_id or waiting[0][0]["decision_id"]
            print(f"[ok] Recorded '{args.decision}' for decision {settled} of run {args.run_id}")
        if result["should_start_daemon"] and args.resume:
            return launch(key, args.decision_id or settled, event_id=result.get("launch_event_id"))
        return 0
    if args.repair_paths_digest is not None:
        print("[error] --repair-paths-digest requires --decision-id", file=sys.stderr)
        return 1
    if (manual and run and not waiting
            and run["status"] in (RunStatus.RUNNING, RunStatus.PAUSED)
            and not any(t["status"] == TaskStatus.WAITING_HUMAN for t in store.get_tasks(args.run_id))):
        deferred_id = store.latest_launch_event_id(args.run_id)
        if observed is not None and deferred_id is not None and deferred_id > observed:
            print("[error] The run changed while opening it. Refresh before resuming.", file=sys.stderr)
            return 1
        if run["status"] == RunStatus.RUNNING:
            return launch(event_id=deferred_id, deferred=True)
        try:
            _await_executor_exit(store, args.run_id)
            event_id = store.resume_run(args.run_id, manual_request="Run resume requested via CLI",
                                        observed_event_id=observed)
        except ValueError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        return launch(event_id=event_id)
    if not receipt and run is None:
        print(f"[error] Run '{args.run_id}' not found", file=sys.stderr)
        return 1
    if not receipt and run and run["status"] == RunStatus.READY_FOR_FINAL_GATE:
        print(f"[error] Run {args.run_id} is READY_FOR_FINAL_GATE; use finalize instead of resolve", file=sys.stderr)
        return 1
    try:
        result = store.record_human_decision(
            args.run_id, args.decision, args.note, preserve_pause=True, require_single=True,
            observed_event_id=observed, idempotency_key=key, expected_policy_version=args.expected_policy_version,
        )
    except (DecisionConflictError, RunTerminalError, ActiveRunError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    if args.decision == "approve" and result["run_status"] == RunStatus.PAUSED:
        print(f"Run {args.run_id} remains PAUSED.")
    else:
        print(f"[ok] Recorded '{args.decision}' for run {args.run_id}")
    if args.decision == "approve" and args.resume:
        if store.unattended_snapshot(args.run_id) and result["run_status"] != RunStatus.RUNNING:
            print(f"Run remains {result['run_status']}. Check pending decisions and phase limits.", file=sys.stderr)
            return 1
        if result["should_start_daemon"]:
            # A concurrent keyed caller can already have answered a card by ID.
            return launch(key, event_id=result.get("launch_event_id"))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    _reconfigure_stdio()
    loaded = _load_store_or_report(args.repo, args.config)
    if loaded is None:
        return 1
    _, _, _, store = loaded
    run = store.get_run(args.run_id) if args.run_id else store.get_latest_run()
    if not run:
        print("No runs found.")
        return 1
    md = generate_battle_report(store, run["id"])
    if args.out:
        try:
            out_path = Path(args.out).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(md, encoding="utf-8")
        except OSError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        print(f"[ok] Wrote battle report to {out_path}")
    else:
        print(md)
    return 0


def cmd_export_case(args: argparse.Namespace) -> int:
    if args.out is None and not is_worktree_id(args.run_id):
        print(f"Invalid run ID for the default export filename: {args.run_id!r}", file=sys.stderr)
        return 2

    loaded = _load_store_or_report(args.repo, args.config)
    if loaded is None:
        return 1
    _, _, loader, store = loaded
    try:
        bundle = case_export.export_sanitized_case(
            store,
            args.run_id,
            title=args.title,
            include_review_summaries=not args.no_reviews,
            anonymize_run_id=args.anonymize,
            config=loader.current,
        )
    except LookupError:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1

    report = bundle["redaction_report"]
    clean = report["clean"]
    print("Redaction summary")
    for counter, count in report.items():
        if counter != "clean":
            print(f"{counter}: {count}")
    print(f"clean: {'yes' if clean else 'no'}")
    if not clean:
        print("Case export blocked by the redaction audit.", file=sys.stderr)
        return 2

    out_path = Path(args.out if args.out is not None else f"{args.run_id}.baton-case.json")
    try:
        pricing._write_json_atomic(out_path, bundle)
    except OSError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    print(f"[ok] Wrote case bundle to {out_path}")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve() if args.repo else Path.cwd().resolve()
    cfg = Path(args.config).resolve() if args.config else None
    server = VibeBatonMCPServer(default_repo=repo, explicit_config=cfg)
    server.serve_stdio()
    return 0


def cmd_promote_seed(args: argparse.Namespace) -> int:
    """Export an immutable snapshot of VibeBaton into a separate runner dir for safe self-hosting."""
    src_root = _package_root().resolve()
    requested = Path(os.path.abspath(args.dest))
    linked = any(_is_link_or_reparse(path) for path in (requested, *requested.parents))
    dest = requested if linked else requested.resolve()
    items = ("src", "prompts", "presets", "pyproject.toml", "baton.example.toml", "LICENSE")
    if (
        linked
        or dest == src_root
        or requested != dest
        or dest in src_root.parents
        or any(dest.is_relative_to(src_root / item) for item in items)
        or ".git" in (part.lower() for part in dest.parts)
        or dest == Path(dest.anchor)
        or dest == Path.home().resolve()
        or (dest / ".git").exists()
    ):
        print(
            f"Refusing to overwrite unsafe promote-seed destination: {dest}. "
            "Pass a dedicated subdirectory (e.g. .bootstrap-runner).",
            file=sys.stderr,
        )
        return 1
    backup = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".baton-promote-", dir=dest.parent) as tmp:
            fresh = Path(tmp) / "new"
            fresh.mkdir()
            for item in items:
                src_path = src_root / item
                if src_path.is_dir():
                    shutil.copytree(src_path, fresh / item, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                else:
                    shutil.copy2(src_path, fresh / item)
            (fresh / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
            if dest.exists():
                if not dest.is_dir():
                    raise ValueError("Destination is not a directory")
                if any(dest.iterdir()):
                    if not ((dest / "src/vibebaton/cli.py").is_file() and (dest / "baton.example.toml").is_file()
                            and all(child.name in (*items, ".gitignore") for child in dest.iterdir())):
                        raise ValueError("Destination contains files outside a bootstrap runner")
                    # Keep the previous runner, including any local edits, outside the staging directory.
                    backup = Path(tempfile.mkdtemp(prefix=f"{dest.name}.previous-", dir=dest.parent))
                    try:
                        (backup / ".gitignore").write_text("*\n", encoding="utf-8")
                        dest.rename(backup / "runner")
                    except OSError:
                        (backup / ".gitignore").unlink(missing_ok=True)
                        backup.rmdir()
                        raise
                else:
                    dest.rmdir()
            try:
                fresh.rename(dest)
            except OSError:
                if backup is not None and not dest.exists():
                    (backup / "runner").rename(dest)
                    (backup / ".gitignore").unlink()
                    backup.rmdir()
                raise
    except (OSError, ValueError) as exc:
        print(f"Could not promote bootstrap runner to {dest}: {exc}", file=sys.stderr)
        if backup is not None and (backup / "runner").is_dir():
            print(f"Previous runner preserved at {backup / 'runner'}", file=sys.stderr)
        return 1

    try:
        backups = sorted(
            (path for path in dest.parent.iterdir()
             if path.name.startswith(f"{dest.name}.previous-") and not _is_link_or_reparse(path) and path.is_dir()),
            key=lambda path: (path.stat().st_mtime_ns, path == backup, path.name),
            reverse=True,
        )
        for old_backup in backups[2:]:
            if old_backup.resolve() == old_backup and not _is_link_or_reparse(old_backup):
                _rmtree_readonly_retry(old_backup)
    except OSError as exc:
        print(f"[warning] Bootstrap runner promoted but older backups could not be pruned: {exc}", file=sys.stderr)

    print(f"[ok] Immutable bootstrap runner promoted to: {dest}")
    if backup is not None:
        print(f"     Previous runner preserved at: {backup / 'runner'}")
    print(f"     Invoke safely via: PYTHONPATH=\"{dest / 'src'}\" python -m vibebaton ...")
    return 0


def cmd_presets(args: argparse.Namespace) -> int:
    """List workflow presets and optionally report validation for each one."""
    from .presets import list_presets, validate_all_presets

    try:
        summaries = list_presets()
        validations = validate_all_presets() if args.validate else {}
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        rows = []
        for summary in summaries:
            row = summary.to_dict()
            if args.validate:
                validation = validations[summary.id]
                row.update(
                    valid=validation.valid, errors=validation.errors, warnings=validation.warnings
                )
            rows.append(row)
        print(json.dumps(rows, indent=2))
    else:
        id_width = max([len("ID"), *(len(summary.id) for summary in summaries)])
        difficulty_width = max([len("Difficulty"), *(len(summary.difficulty) for summary in summaries)])
        print(
            f"{'ID':<{id_width}}  {'Difficulty':<{difficulty_width}}  "
            f"{'Nodes':>5}  {'Edges':>5}  Name"
        )
        for summary in summaries:
            print(
                f"{summary.id:<{id_width}}  {summary.difficulty:<{difficulty_width}}  "
                f"{summary.node_count:>5}  {summary.edge_count:>5}  {summary.name}"
            )
            if args.validate:
                validation = validations[summary.id]
                print(
                    f"  valid={validation.valid}  errors={len(validation.errors)}  "
                    f"warnings={len(validation.warnings)}"
                )
                for error in validation.errors:
                    print(f"  Error: {error}")
                for warning in validation.warnings:
                    print(f"  Warning: {warning}")

    return 1 if any(not validation.valid for validation in validations.values()) else 0


def cmd_graph(args: argparse.Namespace) -> int:
    """Validate a workflow graph or simulate it after validation succeeds."""
    from dataclasses import asdict

    from .graph_engine import simulate_graph
    from .graph_schema import GraphValidationResult, validate_graph
    from .presets import load_preset

    try:
        graph = load_preset(args.graph)
    except (OSError, ValueError) as exc:
        graph = None
        validation = GraphValidationResult(
            valid=False, errors=[str(exc)], warnings=[], entry_nodes=[], has_cycles=False
        )
    else:
        validation = validate_graph(graph)

    if args.graph_command == "validate" or graph is None or not validation.valid:
        if args.json:
            print(json.dumps(asdict(validation), indent=2))
        else:
            print(f"Valid: {validation.valid}")
            print(f"Entry nodes: {', '.join(validation.entry_nodes) or '-'}")
            print(f"Has cycles: {validation.has_cycles}")
            for error in validation.errors:
                print(f"Error: {error}")
            for warning in validation.warnings:
                print(f"Warning: {warning}")
        return 0 if validation.valid else 1

    result = simulate_graph(graph, args.scenario)
    if args.json:
        print(
            json.dumps(
                {
                    "status": result.status,
                    "visited_nodes": result.visited_nodes,
                    "trace": [event.to_dict() for event in result.trace],
                },
                indent=2,
            )
        )
    else:
        for event in result.trace:
            line = (
                f"[{event.seq}] {event.kind} {event.node_id or '-'} "
                f"{event.edge_id or '-'} {event.outcome or '-'} {event.message}"
            )
            print(line.replace("\r", "\\r").replace("\n", "\\n").rstrip())
    return 0 if result.status == "completed" else 1


def _print_pricing_table(catalog: pricing.PricingCatalog) -> None:
    rows = [("Model", "Source", "Input/1M", "Cached/1M", "Output/1M")]
    rows.extend(
        (
            row["model"],
            row["source"],
            str(row["input_per_1m"]),
            str(row["cached_input_per_1m"]),
            str(row["output_per_1m"]),
        )
        for row in catalog["models"]
    )
    model_width, source_width, input_width, cached_width, output_width = (
        max(map(len, column)) for column in zip(*rows)
    )
    for model, source, input_rate, cached_rate, output_rate in rows:
        print(
            f"{model:<{model_width}}  {source:<{source_width}}  "
            f"{input_rate:>{input_width}}  {cached_rate:>{cached_width}}  {output_rate:>{output_width}}"
        )


def cmd_pricing(args: argparse.Namespace) -> int:
    """Refresh the official pricing cache or show the resolved catalog."""
    from dataclasses import asdict

    try:
        repo = Path(args.repo).resolve()
        cfg_path = find_config_path(repo, explicit=Path(args.config) if args.config else None)
        settings = HotReloadConfig(cfg_path).current.pricing
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.pricing_command == "sync":
        result = pricing.sync_official_pricing(settings, force=args.force)
        if args.json:
            print(json.dumps(asdict(result), indent=2))
        else:
            print(f"ok: {result.ok}")
            print(f"skipped_fresh: {result.skipped_fresh}")
            print(f"model_count: {result.model_count}")
            print(f"cache_path: {result.cache_path}")
            if result.error:
                print(f"error: {result.error}")
        return 0

    catalog = pricing.build_pricing_catalog(settings)
    if args.json:
        print(json.dumps(catalog, indent=2))
    else:
        _print_pricing_table(catalog)
    return 0


_DEFAULT_STUDIO_PORT = 7860
# Printed by baton ui and baton open when --app found no Edge/Chrome; the tests keep both identical.
_APP_FALLBACK_NOTICE = "[info] No Edge/Chrome app-mode browser found; opened in default browser."


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_STUDIO_HEALTH_OPENER = build_opener(ProxyHandler({}), _NoRedirectHandler())
_STUDIO_HEALTH_MAX_BYTES = 65536


def _is_valid_port(port: Any) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def _parse_studio_health(status: int, raw: bytes) -> str | bool:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    if not isinstance(payload, dict):
        return False
    if status == 200:
        if (
            payload.get("status") == "ok"
            and payload.get("mode") == "local"
            and isinstance(payload.get("version"), str)
            and isinstance(payload.get("repo"), str)
            and isinstance(payload.get("quotas"), list)
        ):
            return "local"
        return False
    if status == 401:
        if (
            payload.get("status") == "auth_required"
            and payload.get("auth_required") is True
            and payload.get("authenticated") is False
            and isinstance(payload.get("transport_allowed"), bool)
        ):
            return "auth_required"
        return False
    return False


def _studio_listening(port: int) -> str | bool:
    """Verify a local VibeBaton Studio is serving /api/health on loopback."""
    if not _is_valid_port(port):
        return False
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with _STUDIO_HEALTH_OPENER.open(url, timeout=1.0) as resp:
            status = getattr(resp, "status", 0)
            raw = resp.read(_STUDIO_HEALTH_MAX_BYTES)
    except HTTPError as exc:
        with exc:
            status = exc.code
            raw = exc.read(_STUDIO_HEALTH_MAX_BYTES)
    except (OSError, URLError, HTTPException, OverflowError, ValueError):
        return False
    return _parse_studio_health(status, raw)


def _desktop_login_target(url: str) -> SplitResult | None:
    from .web_server import _is_loopback_hostname

    # The server maps wildcard binds to loopback in the URL it advertises.
    target = urlsplit(url)
    if _is_loopback_hostname(target.hostname):
        return target
    print(
        "[warning] Desktop login requires a loopback address. Restart Studio with "
        "'--host 127.0.0.1' for local access or '--host 0.0.0.0' to listen on all IPv4 interfaces.",
        file=sys.stderr, flush=True,
    )
    return None


def _studio_window_url(server: Any) -> str:
    # VibeBatonWebServer holds the URL, its underlying HTTP server holds auth.
    http_server = getattr(server, "server", server)
    if not http_server.remote_auth.is_enabled():
        return server.url
    target = _desktop_login_target(server.url)
    if target is None:
        return server.url
    code = web_auth.issue_desktop_code(http_server.credentials_path)
    return target._replace(path="/", query=f"desktop={code}", fragment="").geturl()


def _print_no_open_hint(server: Any) -> None:
    http_server = getattr(server, "server", server)
    if not http_server.remote_auth.is_enabled():
        return
    target = _desktop_login_target(server.url)
    if target is None:
        return
    command = "baton open"
    if target.port != _DEFAULT_STUDIO_PORT:
        command += f" --port {target.port}"
    print(f"[info] Remote access is enabled; run '{command}' on this computer to open Studio.", flush=True)


def cmd_ui(args: argparse.Namespace) -> int:
    """Serve the local canvas and open it in the default browser or desktop app window."""
    from .desktop_app import launch_studio_window
    from .web_server import VibeBatonWebServer
    from .windows_icon import start_windows_taskbar_icon_guard

    if not (isinstance(args.port, int) and not isinstance(args.port, bool) and 0 <= args.port <= 65535):
        print(
            f"[error] Invalid port {args.port}: expected an integer between 0 and 65535.",
            file=sys.stderr,
        )
        return 1

    disconnect_grace = float(getattr(args, "disconnect_grace_sec", 8.0))
    try:
        server = VibeBatonWebServer(
            Path(args.repo), host=args.host, port=args.port,
            assistant_profile_path=getattr(args, "assistant_profile_path", None),
            exit_on_disconnect_sec=disconnect_grace if getattr(args, "exit_on_disconnect", False) else None,
        )
    except (ValueError, OSError, OverflowError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    icon_guard = None
    try:
        print(f"Listening on {server.url}", flush=True)
        if not args.no_open:
            mode = launch_studio_window(
                _studio_window_url(server),
                app_mode=bool(getattr(args, "app", False)),
                open_browser=webbrowser.open,
            )
            if mode == "app":
                icon_guard = start_windows_taskbar_icon_guard()
            elif mode == "browser_fallback":
                print(
                    "[info] No Edge/Chrome app-mode browser found; opened in default browser.",
                    flush=True,
                )
        else:
            _print_no_open_hint(server)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if icon_guard is not None:
            icon_guard.stop()
        server.shutdown()
    return 0


def cmd_open(args: argparse.Namespace, *, launch: Callable[..., object] | None = None) -> int:
    """Open a desktop session on the already running local Studio."""
    if launch is None:
        from .desktop_app import launch_studio_window

        launch = launch_studio_window
    if not _is_valid_port(args.port):
        print(
            f"[error] Invalid port {args.port}: expected an integer between 1 and 65535.",
            file=sys.stderr,
        )
        return 1
    studio_state = _studio_listening(args.port)
    if not studio_state:
        start = "baton ui" if args.port == _DEFAULT_STUDIO_PORT else f"baton ui --port {args.port}"
        print(f"Error: no VibeBaton Studio is listening on port {args.port}. Start it with: {start}", file=sys.stderr)
        return 1
    if studio_state == "local":
        url = f"http://127.0.0.1:{args.port}/"
    else:
        try:
            code = web_auth.issue_desktop_code(default_credentials_path().resolve())
        except OSError as exc:
            print(f"Error: could not write the desktop sign-in code: {exc}", file=sys.stderr)
            return 2
        url = f"http://127.0.0.1:{args.port}/?desktop={code}"
    mode = launch(
        url,
        app_mode=bool(args.app),
        open_browser=webbrowser.open,
    )
    if mode == "browser_fallback":
        print(_APP_FALLBACK_NOTICE, flush=True)
    return 0


def cmd_sandbox(args: argparse.Namespace) -> int:
    """Write Docker Compose and Dev Container sandbox scaffolding into a repository."""
    from .sandbox import init_sandbox_files

    try:
        repo = Path(args.repo).resolve()
        written = init_sandbox_files(repo, force=args.force)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if not written:
        print(f"[skip] Sandbox files already exist in {repo} (use --force to overwrite)")
        return 0

    for path in written:
        print(f"[ok] Created sandbox file: {path}")
    return 0


_NOTIFY_TEST_DEFAULT_MESSAGE = "This is a test notification from VibeBaton."
_NOTIFY_CHANNEL_LABELS = {
    "webhook": "webhook",
    "desktop_toast": "toast",
    "terminal_bell": "bell",
}
# Only explicitly enabled channels can fail the command. Default toast/bell
# failures stay visible in their FAIL rows but do not change the exit code.
_FATAL_NOTIFY_CHANNELS = frozenset({"webhook"})
_WEBHOOK_URL_RE = re.compile(r"https?://[^\s]+", re.IGNORECASE)


def _masked_detail(detail: str) -> str:
    """Keep channel details free of webhook URL paths and query strings."""
    return _WEBHOOK_URL_RE.sub(lambda match: mask_webhook_url(match.group(0)), detail)


def run_notify_test(args: argparse.Namespace, notifier: AttentionNotifier | None = None) -> int:
    """Send a test attention event and print one row per notification channel."""
    if args.webhook_url is not None and mask_webhook_url(args.webhook_url) == "***":
        print("Error: --webhook-url must be a valid HTTP(S) URL.", file=sys.stderr)
        return 1

    repo = Path(args.repo).resolve()
    try:
        cfg_path = find_config_path(repo, explicit=Path(args.config) if args.config else None)
        settings = HotReloadConfig(cfg_path).current.notifications
    except FileNotFoundError as exc:
        if args.config is not None:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        settings = parse_config_dict({}).notifications
    except (OSError, ValueError, KeyError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    if args.webhook_url is not None:
        settings = replace(settings, webhook_url=args.webhook_url)

    event = AttentionEvent(
        run_id="notify-test",
        category="test",
        severity="info",
        title="VibeBaton notification test",
        message=args.message or _NOTIFY_TEST_DEFAULT_MESSAGE,
        action_hint="No action required",
    )

    notifier = (
        notifier
        if notifier is not None
        else AttentionNotifier(credentials_path=default_credentials_path())
    )
    result = notifier.notify(event, settings)

    channels = list(result.channels)
    if args.webhook_url is not None and not any(
        channel["channel"] == "webhook" for channel in channels
    ):
        reason = result.skipped_reason or "not attempted"
        if not reason.startswith("skipped:"):
            reason = f"skipped: {reason}"
        channels.append({"channel": "webhook", "ok": True, "detail": reason})

    failed = False
    for channel in channels:
        label = _NOTIFY_CHANNEL_LABELS.get(channel["channel"], channel["channel"])
        detail = _masked_detail(channel["detail"])
        if not channel["ok"]:
            status = "FAIL"
            failed = failed or channel["channel"] in _FATAL_NOTIFY_CHANNELS
        elif detail.startswith("skipped:"):
            status = "SKIP"
        else:
            status = "OK"
        print(f"{status:<4} {label}  {detail}")

    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="baton",
        description="VibeBaton — Multi-agent coding workflow orchestrator",
    )
    parser.add_argument("--version", action="version", version=f"vibebaton {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize .baton/ config and starter RFC in a repo")
    p_init.add_argument("--repo", default=".", help="Target repository path")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config")
    p_init.set_defaults(func=cmd_init)

    p_doc = sub.add_parser("doctor", help="Check Git, Python, local CLIs, and optional live role smoke test")
    p_doc.add_argument("--repo", default=".")
    p_doc.add_argument("--config", default=None)
    p_doc.add_argument("--role", default=None, help="Run a live 5s smoke test on a specific logical role")
    p_doc.set_defaults(func=cmd_doctor)

    # Keep the RFC's `baton start` spelling as an alias for the existing `run` command.
    p_run = sub.add_parser("run", help="Start a multi-agent orchestration run", aliases=["start"])
    p_run.add_argument("--repo", default=".")
    p_run.add_argument("--config", default=None)
    p_run.add_argument("--rfc", required=True, help="Path to Master RFC markdown file")
    p_run.add_argument("--plan", default=None, help="Pre-generated plan file (relative to --repo, then the current directory)")
    p_run.add_argument("--mode", choices=["interactive", "overnight", "panel"], default="overnight")
    p_run.add_argument(
        "--approval-preset",
        default=None,
        help="Approval preset (step_by_step, smart_guard, final_gate_only) or comma-separated gates",
    )
    panel_auto_group = p_run.add_mutually_exclusive_group()
    panel_auto_group.add_argument("--auto-panel", dest="auto_panel", action="store_true", default=None,
                                  help="Auto-assemble panel specialists from ready providers for this run")
    panel_auto_group.add_argument("--no-auto-panel", dest="auto_panel", action="store_false",
                                  help="Use configured panel members, the last saved team, or provider defaults")
    p_run.add_argument("--override", action="append", help="Override role model: role=model or role=provider:model")
    p_run.add_argument("--detach", action="store_true", help="Run asynchronously in a detached background daemon")
    p_run.set_defaults(func=cmd_run)

    p_daemon = sub.add_parser("daemon", help="Internal detached background daemon worker")
    p_daemon.add_argument("--repo", required=True)
    p_daemon.add_argument("--config", default=None)
    p_daemon.add_argument("--run-id", required=True)
    p_daemon.set_defaults(func=cmd_daemon)

    p_status = sub.add_parser("status", help="Show status of latest or specified run")
    p_status.add_argument("--repo", default=".")
    p_status.add_argument("--config", default=None)
    p_status.add_argument("--run-id", default=None)
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_res = sub.add_parser("resolve", help="Answer a WAITING_HUMAN run")
    p_res.add_argument("--repo", default=".")
    p_res.add_argument("--config", default=None)
    p_res.add_argument("--run-id", required=True)
    p_res.add_argument("--decision", choices=["approve", "reject", *review_separation.OPTIONS], required=True,
                       help="approve or reject. The others answer a run that has no eligible model (see baton status)")
    p_res.add_argument("--review-model", default=None, help="New reviewer for reassign_reviewer: provider:model[@effort]")
    p_res.add_argument("--note", default="")
    p_res.add_argument("--resume", action="store_true", help="Automatically spawn daemon on approve")
    p_res.add_argument("--decision-id", default=None, help="Resolve exactly this open decision. Required when several are open")
    p_res.add_argument("--expected-policy-version", type=int, default=None)
    p_res.add_argument("--idempotency-key", default=None)
    p_res.add_argument("--repair-paths-digest", default=None,
                       help="Digest of the exact path request being approved")
    p_res.set_defaults(func=cmd_resolve)

    p_rep = sub.add_parser("report", help="Generate Build-in-Public Markdown battle report")
    p_rep.add_argument("--repo", default=".")
    p_rep.add_argument("--config", default=None)
    p_rep.add_argument("--run-id", default=None)
    p_rep.add_argument("--out", default=None, help="Optional output markdown path")
    p_rep.set_defaults(func=cmd_report)

    # Keep the top-level help summary stable while documenting the subcommand.
    p_export = sub.add_parser("export-case", description="Export a sanitized run case bundle")
    p_export.add_argument("--repo", default=".", help="Target repository path")
    p_export.add_argument("--config", default=None, help="Explicit configuration file path")
    p_export.add_argument("--run-id", required=True, help="Run to export")
    p_export.add_argument("--out", default=None, help="Output path (default: <run-id>.baton-case.json)")
    p_export.add_argument("--title", help="Case title")
    p_export.add_argument("--no-reviews", action="store_true", help="Omit review summaries")
    p_export.add_argument("--anonymize", action="store_true", help="Anonymize the source run ID")
    p_export.set_defaults(func=cmd_export_case)

    p_mcp = sub.add_parser("mcp", help="Run zero-dependency MCP stdio server for Antigravity")
    p_mcp.add_argument("--repo", default=None)
    p_mcp.add_argument("--config", default=None)
    p_mcp.set_defaults(func=cmd_mcp)

    p_seed = sub.add_parser("promote-seed", help="Export immutable bootstrap runner snapshot for safe self-hosting")
    p_seed.add_argument("--dest", required=True, help="Destination directory for immutable runner copy")
    p_seed.set_defaults(func=cmd_promote_seed)

    p_presets = sub.add_parser("presets", help="List workflow presets")
    p_presets.add_argument("--validate", action="store_true", help="Validate all presets")
    p_presets.add_argument("--json", action="store_true", help="Output JSON")
    p_presets.set_defaults(func=cmd_presets)

    from .graph_engine import SCENARIOS

    p_graph = sub.add_parser("graph", help="Validate or simulate a workflow graph")
    graph_sub = p_graph.add_subparsers(dest="graph_command", required=True)

    p_validate = graph_sub.add_parser("validate", help="Validate a workflow graph")
    p_validate.add_argument("graph", help="Preset ID or path to a .baton.json file")
    p_validate.add_argument("--json", action="store_true", help="Output JSON")
    p_validate.set_defaults(func=cmd_graph)

    p_simulate = graph_sub.add_parser("simulate", help="Simulate a workflow graph")
    p_simulate.add_argument("graph", help="Preset ID or path to a .baton.json file")
    p_simulate.add_argument("--scenario", choices=SCENARIOS, default="happy_path")
    p_simulate.add_argument("--json", action="store_true", help="Output JSON")
    p_simulate.set_defaults(func=cmd_graph)

    # No help= summary: the top-level command listing is a tested CLI contract.
    p_pricing = sub.add_parser("pricing")
    pricing_sub = p_pricing.add_subparsers(dest="pricing_command", required=True)

    p_pricing_sync = pricing_sub.add_parser("sync", help="Refresh the official pricing cache")
    p_pricing_sync.add_argument("--repo", default=".", help="Target repository path")
    p_pricing_sync.add_argument("--config", default=None, help="Explicit configuration file path")
    p_pricing_sync.add_argument(
        "--force", action="store_true", help="Refresh even when the cache is fresh"
    )
    p_pricing_sync.add_argument("--json", action="store_true", help="Output JSON")
    p_pricing_sync.set_defaults(func=cmd_pricing)

    p_pricing_show = pricing_sub.add_parser("show", help="Show resolved token pricing")
    p_pricing_show.add_argument("--repo", default=".", help="Target repository path")
    p_pricing_show.add_argument("--config", default=None, help="Explicit configuration file path")
    p_pricing_show.add_argument("--json", action="store_true", help="Output JSON")
    p_pricing_show.set_defaults(func=cmd_pricing)

    p_ui = sub.add_parser("ui", help="Serve the local workflow canvas")
    p_ui.add_argument("--repo", default=".")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=_DEFAULT_STUDIO_PORT)
    p_ui.add_argument("--assistant-profile-path", type=Path, help="Path to the local assistant persona file")
    p_ui.add_argument("--no-open", action="store_true", help="Skip opening the default browser")
    p_ui.add_argument(
        "--app",
        action="store_true",
        help="Open Studio in a standalone desktop window (Edge/Chrome --app mode)",
    )
    p_ui.add_argument(
        "--exit-on-disconnect",
        action="store_true",
        help="Stop the Studio server shortly after all browser windows disconnect",
    )
    p_ui.add_argument(
        "--disconnect-grace-sec",
        type=float,
        default=8.0,
        help="Grace period in seconds before exiting after the last Studio window closes",
    )
    p_ui.set_defaults(func=cmd_ui)

    p_open = sub.add_parser("open", help="Open the running local Studio in a new window on this computer")
    p_open.add_argument("--port", type=int, default=_DEFAULT_STUDIO_PORT)
    p_open.add_argument(
        "--app",
        action="store_true",
        help="Open Studio in a standalone desktop window (Edge/Chrome --app mode)",
    )
    p_open.set_defaults(func=cmd_open)

    p_sandbox = sub.add_parser("sandbox", help="Generate sandbox scaffolding for isolated runs")
    sandbox_sub = p_sandbox.add_subparsers(dest="sandbox_command", required=True)

    p_sandbox_init = sandbox_sub.add_parser(
        "init", help="Write Docker Compose and Dev Container templates"
    )
    p_sandbox_init.add_argument("--repo", default=".", help="Target repository path")
    p_sandbox_init.add_argument(
        "--force", action="store_true", help="Overwrite existing sandbox files"
    )
    p_sandbox_init.set_defaults(func=cmd_sandbox)

    # No help= summary: the top-level command listing is a tested CLI contract.
    p_notify = sub.add_parser("notify-test")
    p_notify.add_argument("--repo", default=".", help="Target repository path")
    p_notify.add_argument("--config", default=None, help="Explicit configuration file path")
    p_notify.add_argument(
        "--webhook-url", default=None, help="Test this webhook URL instead of the configured one"
    )
    p_notify.add_argument("--message", default=None, help="Message body for the test notification")
    p_notify.set_defaults(func=run_notify_test)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "mcp":
        _reconfigure_stdio()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
