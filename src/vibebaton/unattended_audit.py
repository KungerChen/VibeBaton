"""Read-only evidence for one marked run's automatic retry (Phase 33 §4)."""

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypedDict

from . import review_separation as rs
from .db import _TEST_PATH
from .git_ops import _matches_any_glob, _run_git, repair_source, resolve_ref_sha
from .schemas import PlanDAG


def audit_review_separation(events: Sequence[dict[str, Any]]) -> bool:
    """按事件顺序核对人工授权，每条决策仅能证明一次派发。"""
    grants: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["kind"] not in ("human_decision", "review_separation_waived"):
            continue
        try:
            data = json.loads(event["payload_json"])
        except (TypeError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        key = data.get("decision_id")
        if event["kind"] == "human_decision":
            if (event.get("actor") == "human" and data.get("source") == "human"
                    and data.get("separation_action") == "waive_once" and data.get("status") == "consumed"
                    and data.get("decision") == "approve" and data.get("run_id") == event["run_id"]
                    and data.get("node_id") == (event["task_id"] or event["milestone_id"])
                    and isinstance(key, str) and key and data.get("review_id")):
                grants[key] = data
            continue
        grant = grants.pop(key, None) if isinstance(key, str) else None
        if (not grant or not rs.waiver_matches(grant, data) or grant["review_id"] != data.get("review_id")
                or data["run_id"] != event["run_id"] or data["node_id"] != (event["task_id"] or event["milestone_id"])
                or data.get("actor") != "human" or not data.get("model_key")):
            return False
    return True


class Change(TypedDict):
    base_sha: str
    commit_sha: str
    path: str
    status: str
    reasons: list[str]
    tags: list[str]


class RetryAudit(TypedDict):
    before_sha: str
    after_sha: str
    added_paths: list[str]
    changes: list[Change]
    plan_commands_changed: bool
    red: bool


def _commands(node: Any) -> list[tuple]:
    """Keep commands attached to their owners, ignoring descriptions and formatting."""
    if isinstance(node, list):
        return [item for child in node for item in _commands(child)]
    if not isinstance(node, dict):
        return []
    owner = node.get("id", node.get("criterion_index"))
    result = [(owner, key, node[key]) for key in ("verify_cmd", "gate_commands") if node.get(key)]
    for key in ("milestones", "tasks", "criterion_bindings"):
        result.extend(_commands(node.get(key)))
    return result


def plan_fingerprint(path: str) -> str:
    commands = _commands(json.loads(Path(path).read_text(encoding="utf-8")))
    return hashlib.sha256(json.dumps(commands, sort_keys=True).encode()).hexdigest()


def _stored_commands(repo: Path, sha: str, path: str) -> list[tuple]:
    try:
        return _commands(json.loads(repair_source(repo, sha, path)))
    except json.JSONDecodeError:
        return []


def _test_tags(repo: Path, base: str, commit: str, path: str) -> list[str]:
    patch = _run_git(repo, [
        "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--no-color",
        "--no-renames", "-U0", base, commit, "--", path,
    ]).stdout
    tags = []
    if re.search(r"^-(?!-- ).*\b(?:assert\w*|expect)\b", patch, re.M):
        tags.append("assertion_removed")
    if re.search(r"^\+(?!\+\+ ).*\bskip(?:If|Unless|Test|if)?\b", patch, re.M):
        tags.append("skip_added")
    return tags


def _changes(repo: Path, base: str, commit: str, allowed: list[str], added: Sequence[str]) -> list[Change]:
    # A rename is a deletion and an addition. Inspect both paths independently.
    raw = _run_git(repo, ["diff", "--name-status", "-z", "--no-renames", base, commit, "--"]).stdout
    fields = iter(raw.split("\0")[:-1])
    changes = []
    for status, path in zip(fields, fields, strict=True):
        reasons = []
        tags = []
        if _TEST_PATH.search(path):
            if status != "A":
                reasons.append("test_deleted" if status == "D" else "test_modified")
            tags = _test_tags(repo, base, commit, path)
        if path.lower().endswith(".json"):
            old = [] if status == "A" else _stored_commands(repo, base, path)
            new = [] if status == "D" else _stored_commands(repo, commit, path)
            if old != new:
                reasons.append("gate_commands_changed")
        if path.lower().startswith(".baton/") and path.lower().endswith(
            (".toml", ".json", ".yaml", ".yml", ".ini", ".cfg", ".conf")
        ):
            reasons.append("config_changed")
        if allowed and path not in added and not _matches_any_glob(path, allowed):
            reasons.append("out_of_scope")
        changes.append(Change(base_sha=base, commit_sha=commit, path=path, status=status,
                              reasons=reasons, tags=tags))
    return changes


def audit_retry(
    repo: Path, before_sha: str, after_sha: str, allowed_paths: Sequence[str], *,
    added_paths: Sequence[str] = (), plans: tuple[PlanDAG, PlanDAG] | None = None,
) -> RetryAudit:
    """Pass the pre-retry scope, this event's exact extensions and optional runtime plans.

    Empty scope is unrestricted. Git errors propagate so missing evidence cannot pass.
    """
    before = resolve_ref_sha(repo, before_sha)
    after = resolve_ref_sha(repo, after_sha)
    allowed = list(allowed_paths)
    fork = _run_git(repo, ["merge-base", before, after]).stdout.strip()
    history = _run_git(repo, [
        "rev-list", "--reverse", "--topo-order", "--parents", f"{before}..{after}", "--",
    ]).stdout
    changes: list[Change] = []
    for row in history.splitlines():
        commit, *parents = row.split()
        for parent in parents:
            changes.extend(_changes(repo, parent, commit, allowed, added_paths))
    # A fresh task branch can drop changes unique to the old candidate.
    if fork != before:
        changes.extend(_changes(repo, before, after, allowed, added_paths))
    changed = plans is not None and _commands(plans[0].to_dict()) != _commands(plans[1].to_dict())
    changed = changed or any("gate_commands_changed" in change["reasons"] for change in changes)
    return RetryAudit(
        before_sha=before, after_sha=after, added_paths=list(added_paths), changes=changes,
        plan_commands_changed=changed, red=changed or any(change["reasons"] for change in changes),
    )
