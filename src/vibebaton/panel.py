"""00_PANEL: concurrent read-only specialist consultation followed by synthesis.

Contract (M1-T1), implemented in M1-T3. The types, names and payload keys
below are frozen so the engine, report, case export and tests can build on them.

Artifacts
    ``<run_dir>/panel/<member_id>.md``  one transcript per specialist
    ``<run_dir>/panel/cross_reviews/<index>.md``  one transcript per successful peer review
    ``<run_dir>/panel/trace.json``      structured proposals and decisions
    ``<run_dir>/panel/master_spec.md``  synthesizer output handed to 01_PLAN
    where ``run_dir`` is ``.baton/runs/<run_id>``.

Provider invocation
    ``invoke_provider`` is awaited with keyword arguments only::

        await invoke_provider(
            provider="claude_sub",          # ProviderConfig name or "host_native"
            model="opus@high",
            prompt="...",                   # full prompt text, template already applied
            artifact_key="panel_<member_id>",  # "panel_synthesizer" for synthesis
            fallback=[FallbackTarget(...)],
            cwd=repo_path,                  # opt-in CLI experts get a detached checkout
        ) -> CLIResult

    The caller owns quota cooldowns, concurrency slots and fallback walking.
    Raising an exception, or returning a CLIResult whose ``status`` is not
    ``"ok"``, marks that call failed.

Events (``store.log_event(run_id, kind, payload=...)``)
    PANEL_STARTED          member_count, run_id
    PANEL_MEMBER_COMPLETED member_id, perspective, provider, model, ok,
                           tokens_in, tokens_out, cost_usd, elapsed_sec,
                           preview, output_path, error
    PANEL_CROSS_REVIEW_COMPLETED run_id, index, member_id, provider, model,
                                 ok, output_path, error, usage fields
    PANEL_SYNTHESIZED      member_count, succeeded_count, provider, model,
                           tokens_in, tokens_out, cost_usd, elapsed_sec,
                           preview, master_spec_path
    PANEL_TRACE_RECORDED   trace_path, proposal_count, decision_count,
                           disagreement_count, decisions_valid

    ``preview`` is a truncated, display-safe excerpt; full text lives only in
    the artifact files. ``output_path`` and ``master_spec_path`` are strings
    (empty when nothing was written). ``error`` is an empty string on success.
    ``tokens_in`` / ``tokens_out`` / ``cost_usd`` come from the provider result's
    ``prompt_tokens`` / ``completion_tokens`` / ``cost_usd``.

Failure policy
    A failed member is recorded and skipped. ``PanelPhaseError`` is raised when
    zero members succeed or the synthesizer fails.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from vibebaton import RESOURCE_ROOT
from . import model_catalog
from .cli_runner import CLIResult
from .config import BatonConfig, FallbackTarget, PanelMemberConfig, PanelSettings, build_model_catalog
from .db import StateStore
from .model_catalog import (
    EFFORT_LEVELS, TIER_RECOMMENDATIONS, ModelCatalogEntry, allowed_efforts, get_model_catalog, normalize_spec_string,
)
from .panel_cross_review import (
    PeerReview, ProposalOwner, ReviewAssignment, ReviewDiagnostic, pair_reviewers,
    parse_cross_review, reviewer_model_key,
)
from .model_speed import split_speed
from .panel_isolation import IsolationError, prepare_isolated_worktree, read_only_cli_flags, reset_and_remove, tree_is_dirty
from .panel_ranking import model_rank, read_panel_ranking, resolve_ranking_cache_path
from .schemas import RunLimitPause
from .unattended import SNAPSHOT_EVENT


PANEL_STARTED = "panel_started"
PANEL_MEMBER_COMPLETED = "panel_member_completed"
PANEL_CROSS_REVIEW_COMPLETED = "panel_cross_review_completed"
PANEL_CROSS_REVIEW_FAILED = "panel_cross_review_failed"
PANEL_SYNTHESIZED = "panel_synthesized"
PANEL_TRACE_RECORDED = "panel_trace_recorded"
STAGE_PANEL = "00_PANEL"

TRACE_VERSION = 1
TRACE_FILENAME = "trace.json"
CROSS_REVIEW_PROMPT = "prompts/panel_cross_reviewer.md"
DECISIONS_HEADING = "## Consultation Decisions"
REPORT_SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("Findings", "F", "finding"),
    ("Recommendations", "R", "recommendation"),
    ("Risks & Open Questions", "Q", "risk"),
)
DECISION_RULES = ("code_truth_and_security", "simplicity", "ux_refinement", "project_rule")
RULE_UNSPECIFIED = "unspecified"

InvokeProvider = Callable[..., Awaitable[CLIResult]]

PREVIEW_LIMIT = 600
DEFAULT_PERSPECTIVES: tuple[tuple[str, str], ...] = (
    ("ux", "UX & Copy"),
    ("visual", "Visual & Structure"),
    ("safety", "Source & Safety"),
)
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_REPORT_FENCE_OPEN_RE = re.compile(r"```[A-Za-z]*\s*$")
_REPORT_FENCE_CLOSE_RE = re.compile(r"```\s*$")
_REPORT_HEADING_RE = re.compile(r"##(?!#)[ \t]+(.+?)[ \t]*$")
_REPORT_BULLET_RE = re.compile(r"[-*][ \t]+(\S.*)$")
_BACKTICK_CITATION_RE = re.compile(r"`([^`\n]+)`")
_BARE_FILENAME_RE = re.compile(r"[\w.\-]+\.[A-Za-z][A-Za-z0-9]{0,7}$")
_CITATION_LINE_SUFFIX_RE = re.compile(r":(\d+)(-\d+)?(:\d+)?$|#L\d+(-L?\d+)?$")
_CITATION_PATH_RE = re.compile(r"[A-Za-z0-9_.\-/~@+:]+$")
_DECISIONS_MARKER_RE = re.compile(r"^##[ \t]+Consultation Decisions[ \t]*\r?$", re.MULTILINE)
_DECISIONS_FENCE_RE = re.compile(r"\s*(?:`{3,}|~{3,})[A-Za-z0-9_.-]*\s*$")
_PACKAGE_ROOT = RESOURCE_ROOT


@dataclass
class PanelMemberResult:
    member_id: str
    perspective: str
    provider: str
    model: str
    ok: bool
    output_path: str = ""
    preview: str = ""
    error: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float | None = None
    elapsed_sec: float = 0.0


@dataclass
class PanelPhaseResult:
    member_count: int
    succeeded_count: int
    elapsed_sec: float
    master_spec_path: str
    master_spec_text: str
    members: list[PanelMemberResult] = field(default_factory=list)


class PanelPhaseError(RuntimeError):
    """Raised when no specialist succeeds or synthesis fails."""


class CrossReviewTrace(TypedDict):
    enabled: bool
    skipped_reason: NotRequired[Literal["insufficient_models"]]


@dataclass
class _ExpertDispatch:
    response: CLIResult | None = None
    error: str = ""
    dispatched: bool = False


def _preview(text: str, limit: int = PREVIEW_LIMIT) -> str:
    """Collapse whitespace and cap at ``limit`` characters (ellipsis included)."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _render(template: str, values: dict[str, str]) -> str:
    """Replace ``{{name}}`` placeholders in one pass; unknown names are left as-is."""
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def extract_citations(bullet_text: str) -> list[dict[str, str]]:
    """Extract deterministic repository-path candidates from one proposal bullet."""
    candidates = [
        match.group(1)
        for match in _BACKTICK_CITATION_RE.finditer(bullet_text)
        if "/" in match.group(1) or "\\" in match.group(1)
    ]
    if "—" in bullet_text:
        tail = bullet_text.rsplit("—", 1)[1].replace("`", "")
        for candidate in re.split(r"[\s,]+", tail):
            if not candidate:
                continue
            cleaned = candidate.strip("`'\"()[]<>,;").rstrip(".:")
            base = _CITATION_LINE_SUFFIX_RE.sub("", cleaned, count=1)
            if "/" in cleaned or "\\" in cleaned or _BARE_FILENAME_RE.fullmatch(base):
                candidates.append(candidate)

    citations: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in candidates:
        raw = candidate.strip("`'\"()[]<>,;").rstrip(".:")
        path = _CITATION_LINE_SUFFIX_RE.sub("", raw, count=1).replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        if not path or any(char.isspace() for char in path) or not _CITATION_PATH_RE.fullmatch(path):
            continue
        if raw in seen:
            continue
        seen.add(raw)
        citations.append({"raw": raw, "path": path})
    return citations


def parse_specialist_report(member_id: str, text: str) -> dict[str, Any]:
    """Parse the strict three-section specialist format into stable proposals."""
    lines = text.splitlines()
    nonblank = [index for index, line in enumerate(lines) if line.strip()]
    if nonblank:
        first, last = nonblank[0], nonblank[-1]
        if (
            first < last
            and _REPORT_FENCE_OPEN_RE.fullmatch(lines[first])
            and _REPORT_FENCE_CLOSE_RE.fullmatch(lines[last])
        ):
            lines = [*lines[:first], *lines[first + 1:last], *lines[last + 1:]]

    section_bullets: list[list[list[str]]] = [[] for _ in REPORT_SECTIONS]
    section_index = -1
    heading_index = 0
    current_bullet: list[str] | None = None
    for line in lines:
        if not line.strip():
            continue
        heading = _REPORT_HEADING_RE.fullmatch(line)
        if heading is not None:
            title = " ".join(heading.group(1).split())
            if heading_index >= len(REPORT_SECTIONS) or title != REPORT_SECTIONS[heading_index][0]:
                return {"structured": False, "proposals": []}
            section_index = heading_index
            heading_index += 1
            current_bullet = None
            continue
        bullet = _REPORT_BULLET_RE.fullmatch(line)
        if bullet is not None:
            if section_index < 0:
                return {"structured": False, "proposals": []}
            current_bullet = [bullet.group(1).strip()]
            section_bullets[section_index].append(current_bullet)
            continue
        if line[0] in " \t":
            if section_index < 0 or current_bullet is None:
                return {"structured": False, "proposals": []}
            current_bullet.append(line.strip())
            continue
        return {"structured": False, "proposals": []}

    if heading_index != len(REPORT_SECTIONS):
        return {"structured": False, "proposals": []}

    proposals: list[dict[str, Any]] = []
    for (_, code, kind), bullets in zip(REPORT_SECTIONS, section_bullets):
        number = 0
        for parts in bullets:
            bullet_text = "\n".join(parts)
            if bullet_text.rstrip(".").strip().casefold() in {"none", "n/a"}:
                continue
            number += 1
            proposals.append({
                "id": f"{member_id}-{code}{number}",
                "kind": kind,
                "text": bullet_text,
                "citations": extract_citations(bullet_text),
            })
    if not proposals:
        return {"structured": False, "proposals": []}
    return {"structured": True, "proposals": proposals}


def format_report_for_synthesizer(member_id: str, text: str) -> str:
    """Add stable proposal identifiers to structured reports for synthesis."""
    parsed = parse_specialist_report(member_id, text)
    if not parsed["structured"]:
        return text.strip()

    rendered: list[str] = []
    for heading, _, kind in REPORT_SECTIONS:
        lines = [f"## {heading}"]
        for proposal in parsed["proposals"]:
            if proposal["kind"] != kind:
                continue
            first, *continuations = proposal["text"].split("\n")
            lines.append(f"- [{proposal['id']}] {first}")
            lines.extend(f"  {continuation}" for continuation in continuations)
        rendered.append("\n".join(lines))
    return "\n\n".join(rendered)


def separate_master_spec_and_decisions(raw_text: str) -> tuple[str, str | None]:
    """Split the first consultation-decision block from the planner-facing spec."""
    match = _DECISIONS_MARKER_RE.search(raw_text)
    if match is None:
        return raw_text, None
    decisions = "\n".join(
        line for line in raw_text[match.end():].splitlines() if not _DECISIONS_FENCE_RE.fullmatch(line)
    )
    return raw_text[:match.start()].rstrip(), decisions


def repo_path_checker(repo_path: Path) -> Callable[[str], bool]:
    """Return a repository-contained existence check that rejects symlink escapes."""
    def check(rel: str) -> bool:
        try:
            root = repo_path.resolve()
            target = (root / rel).resolve()
            return target.is_relative_to(root) and target.exists()
        except (OSError, ValueError):
            return False

    return check


def _decision_entry_is_valid(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("topic"), str) or not entry["topic"].strip():
        return False
    if not isinstance(entry.get("decision"), str) or not entry["decision"].strip():
        return False
    if "rule" in entry and not isinstance(entry["rule"], str):
        return False
    if "rule_text" in entry and not isinstance(entry["rule_text"], str):
        return False
    adopted = entry.get("adopted", [])
    if not isinstance(adopted, list) or not all(isinstance(item, str) for item in adopted):
        return False
    turned_down = entry.get("turned_down", [])
    if not isinstance(turned_down, list):
        return False
    return all(
        isinstance(item, dict)
        and isinstance(item.get("proposal_id"), str)
        and ("reason" not in item or isinstance(item["reason"], str))
        for item in turned_down
    )


def _unique_ids(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def build_panel_trace(
    *,
    members: Sequence[Mapping[str, Any]],
    raw_decisions: str | None,
    path_exists: Callable[[str], bool],
    peer_reviews: Sequence[PeerReview] = (),
    cross_review_diagnostics: Sequence[ReviewDiagnostic] = (),
    cross_review: CrossReviewTrace | None = None,
) -> dict[str, Any]:
    """Build the deterministic version-1 panel trace record."""
    found_by_path: dict[str, bool] = {}
    reviews_by_proposal: dict[str, list[PeerReview]] = defaultdict(list)
    for review in peer_reviews:
        reviews_by_proposal[review["proposal_id"]].append(review)

    def citation_found(path: str) -> bool:
        if path not in found_by_path:
            unsafe = (
                path.startswith(("/", "~"))
                or re.match(r"^[A-Za-z]:", path) is not None
                or ":" in path
                or any(part == ".." for part in path.split("/"))
            )
            if unsafe:
                found_by_path[path] = False
            else:
                try:
                    found_by_path[path] = bool(path_exists(path))
                except Exception:  # noqa: BLE001 - path probes are non-fatal evidence
                    found_by_path[path] = False
        return found_by_path[path]

    recorded_members: list[dict[str, Any]] = []
    known_proposals: set[str] = set()
    proposal_count = 0
    for member in members:
        member_id = member["member_id"]
        ok = bool(member["ok"])
        parsed = parse_specialist_report(member_id, member["text"]) if ok else {
            "structured": False,
            "proposals": [],
        }
        proposals: list[dict[str, Any]] = []
        for proposal in parsed["proposals"]:
            citations = [
                {**citation, "found": citation_found(citation["path"])}
                for citation in proposal["citations"]
            ]
            entry = {
                "id": proposal["id"],
                "kind": proposal["kind"],
                "text": proposal["text"],
                "citations": citations,
            }
            if proposal["id"] in reviews_by_proposal:
                entry["peer_reviews"] = reviews_by_proposal[proposal["id"]]
            proposals.append(entry)
            known_proposals.add(proposal["id"])
        proposal_count += len(proposals)
        recorded_members.append({
            "member_id": member_id,
            "perspective": member["perspective"],
            "provider": member["provider"],
            "model": member["model"],
            "ok": ok,
            "error": member["error"],
            "structured": bool(parsed["structured"]),
            "report_file": f"{member_id}.md" if ok else "",
            "proposals": proposals,
        })

    decisions_status = "missing"
    decisions_error = ""
    decisions: list[dict[str, Any]] = []
    parsed_decisions: Any = None
    if raw_decisions is not None:
        cleaned = "\n".join(
            line for line in raw_decisions.splitlines() if not _DECISIONS_FENCE_RE.fullmatch(line)
        ).strip()
        try:
            parsed_decisions = json.loads(cleaned)
        except Exception:  # noqa: BLE001 - malformed model output is recorded, not raised
            decisions_status = "malformed"
            decisions_error = "not_json"
        else:
            if not isinstance(parsed_decisions, list):
                decisions_status = "malformed"
                decisions_error = "not_a_list"
            else:
                bad_index = next(
                    (index for index, entry in enumerate(parsed_decisions) if not _decision_entry_is_valid(entry)),
                    None,
                )
                if bad_index is not None:
                    decisions_status = "malformed"
                    decisions_error = f"bad_entry:{bad_index}"
                else:
                    decisions_status = "valid"

    if decisions_status == "valid":
        has_invalid_references = False
        for number, entry in enumerate(parsed_decisions, 1):
            adopted_ids = _unique_ids(entry.get("adopted", []))
            turned_down: list[dict[str, str]] = []
            turned_seen: set[str] = set()
            for item in entry.get("turned_down", []):
                proposal_id = item["proposal_id"].strip()
                if proposal_id in turned_seen:
                    continue
                turned_seen.add(proposal_id)
                turned_down.append({
                    "proposal_id": proposal_id,
                    "reason": item.get("reason", "").strip(),
                })

            turned_ids = {item["proposal_id"] for item in turned_down}
            conflicts = [proposal_id for proposal_id in adopted_ids if proposal_id in turned_ids]
            conflict_set = set(conflicts)
            invalid_references = [
                {"proposal_id": proposal_id, "role": "conflict"}
                for proposal_id in conflicts
            ]
            invalid_references.extend(
                {"proposal_id": proposal_id, "role": "adopted"}
                for proposal_id in adopted_ids
                if proposal_id not in conflict_set and proposal_id not in known_proposals
            )
            invalid_references.extend(
                {"proposal_id": item["proposal_id"], "role": "turned_down"}
                for item in turned_down
                if item["proposal_id"] not in conflict_set and item["proposal_id"] not in known_proposals
            )
            if invalid_references:
                has_invalid_references = True

            adopted = [
                proposal_id for proposal_id in adopted_ids
                if proposal_id not in conflict_set and proposal_id in known_proposals
            ]
            filtered_turned_down = [
                item for item in turned_down
                if item["proposal_id"] not in conflict_set and item["proposal_id"] in known_proposals
            ]
            raw_rule = entry.get("rule", "").strip()
            rule_text = entry.get("rule_text", "").strip()
            rule = raw_rule if raw_rule in DECISION_RULES else RULE_UNSPECIFIED
            if rule == RULE_UNSPECIFIED and not rule_text:
                rule_text = raw_rule
            decisions.append({
                "id": f"D{number}",
                "topic": entry["topic"].strip(),
                "decision": entry["decision"].strip(),
                "rule": rule,
                "rule_text": rule_text,
                "adopted": adopted,
                "turned_down": filtered_turned_down,
                "invalid_references": invalid_references,
                "disagreement": len(filtered_turned_down) >= 1,
            })
        if has_invalid_references:
            decisions_status = "invalid_references"

    disagreement_count = sum(1 for decision in decisions if decision["disagreement"])
    trace = {
        "version": TRACE_VERSION,
        "decisions_status": decisions_status,
        "decisions_valid": decisions_status == "valid",
        "decisions_error": decisions_error,
        "members": recorded_members,
        "decisions": decisions,
        "proposal_count": proposal_count,
        "decision_count": len(decisions),
        "disagreement_count": disagreement_count,
    }
    if cross_review is not None:
        trace["cross_review"] = cross_review
    if cross_review_diagnostics:
        trace["cross_review_diagnostics"] = list(cross_review_diagnostics)
    return trace


def _load_template(prompt_file: str, repo_path: Path) -> str:
    if not isinstance(prompt_file, str) or not prompt_file.strip() or "\0" in prompt_file:
        raise ValueError(f"Invalid panel prompt template path: {prompt_file!r}")
    rel = Path(prompt_file)
    if (
        rel.is_absolute()
        or rel.drive
        or prompt_file.startswith(("/", "\\", "~"))
        or any(part == ".." for part in rel.parts)
    ):
        raise ValueError(f"Unsafe panel prompt template path: {prompt_file!r}")
    for base in (repo_path, _PACKAGE_ROOT):
        root = Path(base).resolve()
        current = root
        for part in rel.parts:
            current = current / part
            resolved_step = current.resolve()
            if (
                current.is_symlink()
                or os.path.normcase(str(resolved_step)) != os.path.normcase(str(current))
                or not resolved_step.is_relative_to(root)
            ):
                raise ValueError(f"Panel prompt template escapes allowed root or traverses symlinks: {prompt_file!r}")
        if current.is_file():
            return current.read_text(encoding="utf-8")
    raise FileNotFoundError(f"Panel prompt template not found: {prompt_file}")


def _role_fallback(cfg: BatonConfig, provider: str, model: str) -> list[FallbackTarget]:
    """Reuse the fallback chain of the first role configured with the same target."""
    for role in cfg.roles.values():
        if (role.provider, role.model) == (provider, model):
            return list(role.fallback)
    return []


def build_default_panel_settings(cfg: BatonConfig) -> PanelSettings:
    """Return ``cfg.panel`` when it has members, else derive a panel from configured providers.

    Used when ``--mode panel`` runs without an explicit ``[panel]`` section.
    Deterministic: the same config always yields the same members in the same order.
    Each provider (config order) contributes one model: its first standard-tier
    role model, else its first role model. Perspectives are assigned round-robin
    over those picks; the synthesizer is the first eco, else standard, model.
    """
    if cfg.panel.members:
        return cfg.panel

    catalog = build_model_catalog(cfg)
    picks: list[tuple[str, str]] = []
    for provider in cfg.providers:
        models = [cap for cap in catalog if cap.provider == provider]
        chosen = next((cap for cap in models if cap.cost_tier == "standard"), models[0] if models else None)
        if chosen is not None:
            picks.append((chosen.provider, chosen.model))
    if not picks and cfg.providers:
        # Providers exist but no role references them: use the default synthesizer model name.
        picks.append((next(iter(cfg.providers)), PanelSettings().synthesizer_model))
    if not picks:
        return cfg.panel

    members = []
    for index, (member_id, perspective) in enumerate(DEFAULT_PERSPECTIVES):
        provider, model = picks[index % len(picks)]
        fallback = [FallbackTarget(p, m) for p, m in picks if (p, m) != (provider, model)]
        members.append(PanelMemberConfig(member_id, perspective, provider, model, fallback=fallback))

    synth = next(
        ((cap.provider, cap.model) for tier in ("eco", "standard") for cap in catalog if cap.cost_tier == tier),
        picks[0],
    )
    return replace(
        cfg.panel, enabled=True, synthesizer_provider=synth[0], synthesizer_model=synth[1], members=members
    )


def _usage(res: CLIResult | None) -> dict[str, Any]:
    if res is None:
        return {"tokens_in": 0, "tokens_out": 0, "cost_usd": None}
    return {"tokens_in": int(res.prompt_tokens), "tokens_out": int(res.completion_tokens), "cost_usd": res.cost_usd}


def _failure_reason(res: CLIResult) -> str:
    return _preview(f"{res.status} (exit {res.exit_code}): {res.failure_excerpt(300) or res.text}", 300)


def _strip_windows_extended_prefix(text: str) -> str:
    if text[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _normalize_path(path: str | Path) -> str:
    text = _strip_windows_extended_prefix(str(path))
    if not text:
        return ""
    try:
        resolved = str(Path(text).resolve())
    except OSError:
        resolved = text
    return os.path.normcase(_strip_windows_extended_prefix(resolved))


def _is_recorded_file(path: Path, recorded_path: object) -> bool:
    if not isinstance(recorded_path, str) or not recorded_path:
        return False
    return (
        _normalize_path(recorded_path) == _normalize_path(path)
        and os.path.normcase(_strip_windows_extended_prefix(str(path.resolve())))
        == os.path.normcase(_strip_windows_extended_prefix(str(path.absolute())))
        and path.is_file()
    )


def _report_digest(member: PanelMemberConfig, prompt: str, report: bytes) -> str:
    """Bind a completed report to its seat, fallback choices and rendered request."""
    digest = hashlib.sha256(json.dumps([asdict(member), prompt], ensure_ascii=False).encode("utf-8"))
    digest.update(report)
    return digest.hexdigest()


async def run_panel_phase(
    *,
    cfg: BatonConfig,
    settings: PanelSettings,
    store: StateStore,
    run_id: str,
    repo_path: Path,
    rfc_text: str,
    invoke_provider: InvokeProvider,
    run_dir: Path,
    log: Callable[[str], Any] | None = None,
    metered_dispatch: bool = False,
) -> PanelPhaseResult:
    """Consult every panel member concurrently, then synthesize ``master_spec.md``.

    Members run under ``asyncio.Semaphore(settings.max_concurrency)`` and must
    never modify ``repo_path``. Emits PANEL_STARTED, one PANEL_MEMBER_COMPLETED
    per member, then PANEL_SYNTHESIZED. Raises PanelPhaseError when zero members
    succeed or synthesis fails.
    """

    def _log(message: str) -> None:
        if log is not None:
            log(message)

    started = time.monotonic()
    panel_dir = run_dir / "panel"
    panel_dir.mkdir(parents=True, exist_ok=True)
    members = list(settings.members)
    recorded: dict[str, tuple[PanelMemberResult, str | None]] = {}
    recorded_reviews: dict[int, dict[str, Any]] = {}
    recorded_synthesis: dict[str, Any] = {}
    events = store.get_events(run_id, limit=-1)
    # Resuming a pause continues the same panel. Retrying a failed run starts fresh.
    retry = max((i for i, event in enumerate(events) if event["kind"] == "failure_retried"), default=-1)
    current = events[retry + 1:] if retry >= 0 else events
    tracked = metered_dispatch and not settings.cross_review and any(e["kind"] == SNAPSHOT_EVENT for e in events)
    limited = any(event["kind"] == "limit_reached" for event in current)
    if settings.cross_review or limited or tracked:
        for event in current:
            kind = event["kind"]
            try:
                if kind == PANEL_MEMBER_COMPLETED:
                    data = json.loads(event.get("payload_json") or "{}")
                    metered = data.pop("metered_dispatch", False)
                    digest = data.pop("report_sha256", None)
                    if (settings.cross_review or metered) and isinstance(data.get("ok"), bool):
                        member = PanelMemberResult(**data)
                        recorded[member.member_id] = member, digest
                elif settings.cross_review and kind in (PANEL_CROSS_REVIEW_COMPLETED, PANEL_CROSS_REVIEW_FAILED):
                    data = json.loads(event.get("payload_json") or "{}")
                    if data.get("run_id") == run_id and type(data.get("index")) is int and type(data.get("ok")) is bool:
                        recorded_reviews[data["index"]] = data
                elif settings.cross_review and kind == PANEL_SYNTHESIZED:
                    data = json.loads(event.get("payload_json") or "{}")
                    if isinstance(data, dict):
                        recorded_synthesis = data
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    if not any(event["kind"] == PANEL_STARTED for event in events):
        store.log_event(
            run_id, PANEL_STARTED, actor="panel", message=f"Panel started with {len(members)} specialists",
            payload={"member_count": len(members), "run_id": run_id},
        )
    semaphore = asyncio.Semaphore(max(1, settings.max_concurrency))

    def read_only_flags(name: str) -> list[str]:
        """Panel calls only return text, so they never get the execution role's write access."""
        provider = cfg.providers.get(name)
        return read_only_cli_flags(provider) if provider is not None else []

    metering = {"metered_dispatch": True} if metered_dispatch else {}

    async def dispatch_expert(
        member: PanelMemberConfig, *, round_name: str, artifact_key: str, prompt_for: Callable[[Path], str],
        check_cli_evidence: Callable[[Path, str], None] | None = None,
    ) -> _ExpertDispatch:
        provider = cfg.providers.get(member.provider)
        if provider is None:
            return _ExpertDispatch(error=f"No configured provider for panel call {artifact_key} ({member.provider})")
        async with semaphore:
            tree = (prepare_isolated_worktree(repo_path, run_id, member.id, round_name)
                    if provider.type == "cli" else None)
            if isinstance(tree, IsolationError):
                return _ExpertDispatch(error=tree.reason)
            dispatch = _ExpertDispatch()
            cwd = tree.path if tree is not None else repo_path
            try:
                prompt = prompt_for(cwd)
                cli_options = {"read_only_flags": read_only_cli_flags(provider)} if tree is not None else {}
                dispatch.dispatched = True
                dispatch.response = await invoke_provider(
                    provider=member.provider, model=member.model, prompt=prompt,
                    artifact_key=artifact_key, fallback=[], cwd=cwd, **cli_options,
                )
                if tree is not None:
                    if tree_is_dirty(tree):
                        dispatch.error = "read_only_violation"
                    elif check_cli_evidence is not None and dispatch.response.status == "ok":
                        check_cli_evidence(cwd, dispatch.response.text)
            except RunLimitPause:
                raise
            except IsolationError as exc:
                dispatch.error = exc.reason
            except Exception as exc:  # noqa: BLE001 - a specialist failure must not sink the panel
                dispatch.error = _preview(f"{type(exc).__name__}: {exc}", 300)
            finally:
                if tree is not None:
                    try:
                        reset_and_remove(tree)
                    except IsolationError as exc:
                        dispatch.error = dispatch.error or exc.reason
                        _log(f"[panel] {exc.reason}")
            if tree is not None and dispatch.error and dispatch.dispatched:
                # The transport can also have written a copy outside the disposable checkout.
                try:
                    (run_dir / "out" / f"{artifact_key}.json").unlink(missing_ok=True)
                except OSError as exc:
                    _log(f"[panel] Could not discard transport output for {artifact_key}: {exc}")
            return dispatch

    async def consult(member: PanelMemberConfig) -> PanelMemberResult:
        output = panel_dir / f"{member.id}.md"
        previous, digest = recorded.get(member.id, (None, None))
        if previous and (previous.perspective, previous.provider, previous.model) != (
            member.perspective, member.provider, member.model,
        ):
            previous = None
        if previous and (settings.cross_review or (limited and digest is None)):
            if not previous.ok or _is_recorded_file(output, previous.output_path):
                return previous
            if settings.cross_review:
                raise PanelPhaseError(f"Completed panel report unavailable for {member.id}")
        result = PanelMemberResult(member.id, member.perspective, member.provider, member.model, ok=False)
        receipt = {}
        t0 = time.monotonic()
        res: CLIResult | None = None
        try:
            template = _load_template(member.prompt_file, repo_path)

            def make_prompt(cwd: Path) -> str:
                return _render(template, {"repo_path": str(cwd), "perspective": member.perspective, "rfc": rfc_text})

            artifact_key = f"panel_{member.id}"
            if settings.cross_review:
                dispatch = await dispatch_expert(
                    member, round_name="initial", artifact_key=artifact_key, prompt_for=make_prompt,
                )
                res, result.error = dispatch.response, dispatch.error
            else:
                prompt = make_prompt(repo_path)
                if (tracked and previous and previous.ok and digest
                        and _is_recorded_file(output, previous.output_path)
                        and digest == _report_digest(member, prompt, output.read_bytes())):
                    return previous
                async with semaphore:
                    res = await invoke_provider(
                        provider=member.provider, model=member.model, prompt=prompt,
                        artifact_key=artifact_key, fallback=list(member.fallback), cwd=repo_path,
                        read_only_flags=read_only_flags(member.provider),
                    )
            if not result.error and res is not None:
                if res.status != "ok":
                    result.error = _failure_reason(res)
                else:
                    output.write_text(res.text, encoding="utf-8", newline="")
                    result.ok = True
                    result.output_path = str(output)
                    result.preview = _preview(res.text)
                    if tracked:
                        receipt["report_sha256"] = _report_digest(member, prompt, res.text.encode("utf-8"))
        except RunLimitPause:
            raise
        except Exception as exc:  # noqa: BLE001 - one specialist must not sink the panel
            result.error = _preview(f"{type(exc).__name__}: {exc}", 300)
        result.elapsed_sec = round(time.monotonic() - t0, 3)
        usage = _usage(res)
        result.tokens_in, result.tokens_out, result.cost_usd = usage["tokens_in"], usage["tokens_out"], usage["cost_usd"]
        _log(f"[panel] {member.id} ({member.provider}/{member.model}) {'ok' if result.ok else 'failed: ' + result.error}")
        store.log_event(
            run_id, PANEL_MEMBER_COMPLETED, actor=f"panel:{member.id}",
            message=f"Panel specialist {member.id} {'completed' if result.ok else 'failed'}",
            payload={
                "member_id": member.id, "perspective": member.perspective, "provider": member.provider,
                "model": member.model, "ok": result.ok, **usage, "elapsed_sec": result.elapsed_sec,
                "preview": result.preview, "output_path": result.output_path, "error": result.error, **metering, **receipt,
            },
        )
        return result

    gathered = await asyncio.gather(*(consult(m) for m in members), return_exceptions=True)
    results: list[PanelMemberResult] = []
    for member, item in zip(members, gathered):
        if isinstance(item, (RunLimitPause, PanelPhaseError)) or (
            isinstance(item, BaseException) and not isinstance(item, Exception)
        ):
            raise item
        if isinstance(item, BaseException):  # consult() records Exceptions itself; this covers the rest
            item = PanelMemberResult(
                member.id, member.perspective, member.provider, member.model, ok=False, error=_preview(repr(item), 300)
            )
        results.append(item)
    succeeded = [r for r in results if r.ok]
    peer_reviews: list[PeerReview] = []
    diagnostics: list[ReviewDiagnostic] = []
    cross_review: CrossReviewTrace | None = None
    trace_path = panel_dir / TRACE_FILENAME

    def save_trace(raw_decisions: str | None) -> dict[str, Any] | None:
        try:
            trace_data = build_panel_trace(
                members=[
                    {
                        "member_id": result.member_id,
                        "perspective": result.perspective,
                        "provider": result.provider,
                        "model": result.model,
                        "ok": result.ok,
                        "error": result.error,
                        "text": Path(result.output_path).read_text(encoding="utf-8") if result.ok else "",
                    }
                    for result in results
                ],
                raw_decisions=raw_decisions,
                path_exists=repo_path_checker(repo_path),
                peer_reviews=peer_reviews,
                cross_review_diagnostics=diagnostics,
                cross_review=cross_review,
            )
            trace_path.write_text(
                json.dumps(trace_data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8", newline="\n",
            )
            return trace_data
        except Exception as exc:  # noqa: BLE001 - the optional trace must not fail the panel
            _log(f"[panel] trace recording failed: {type(exc).__name__}: {exc}")
            return None

    def emit_trace_recorded(trace_data: dict[str, Any] | None) -> None:
        if trace_data is None:
            return
        proposal_count = trace_data["proposal_count"]
        decision_count = trace_data["decision_count"]
        disagreement_count = trace_data["disagreement_count"]
        store.log_event(
            run_id, PANEL_TRACE_RECORDED, actor="panel",
            message=(
                f"Panel trace recorded: {proposal_count} proposals, {decision_count} decisions, "
                f"{disagreement_count} disagreements"
            ),
            payload={
                "trace_path": str(trace_path),
                "proposal_count": proposal_count,
                "decision_count": decision_count,
                "disagreement_count": disagreement_count,
                "decisions_valid": bool(trace_data["decisions_valid"]),
            },
        )

    if not succeeded:
        if settings.cross_review:
            cross_review = {"enabled": True, "skipped_reason": "insufficient_models"}
            emit_trace_recorded(save_trace(None))
        raise PanelPhaseError(f"No panel specialist succeeded ({len(members)} attempted)")

    def _safe_synthesizer_report(member_id: str, path_str: str) -> str:
        raw_report = Path(path_str).read_text(encoding="utf-8")
        try:
            return format_report_for_synthesizer(member_id, raw_report)
        except Exception:  # noqa: BLE001 - trace formatting must never fail synthesis
            return raw_report.strip()

    numbered_reports = {r.member_id: _safe_synthesizer_report(r.member_id, r.output_path) for r in succeeded}
    reports = "\n\n".join(
        f"### {r.perspective} ({r.member_id}, {r.provider}/{r.model})\n\n"
        + numbered_reports[r.member_id]
        for r in succeeded
    )
    if settings.cross_review:
        master_spec = panel_dir / "master_spec.md"
        if recorded_synthesis:
            if not _is_recorded_file(master_spec, recorded_synthesis.get("master_spec_path")):
                raise PanelPhaseError("Completed panel master spec unavailable")
            return PanelPhaseResult(
                len(members), len(succeeded), round(time.monotonic() - started, 3), str(master_spec),
                master_spec.read_bytes().decode("utf-8"), results,
            )

        cross_review = {"enabled": True}
        models = get_model_catalog()["models"]
        successful_models = [
            (r.member_id, reviewer_model_key(r.member_id, r.provider, r.model, settings.cross_review_snapshot, models))
            for r in succeeded
        ]
        assignments = pair_reviewers(successful_models)
        if assignments.skipped_reason is not None:
            cross_review["skipped_reason"] = assignments.skipped_reason
        else:
            member_by_id = {m.id: m for m in members}
            owners: dict[str, ProposalOwner] = {}
            for result, (_, model_key) in zip(succeeded, successful_models):
                raw_report = Path(result.output_path).read_text(encoding="utf-8")
                for proposal in parse_specialist_report(result.member_id, raw_report)["proposals"]:
                    owners[proposal["id"]] = (result.member_id, model_key)
            review_dir = panel_dir / "cross_reviews"
            review_dir.mkdir(exist_ok=True)
            review_template = _load_template(CROSS_REVIEW_PROMPT, repo_path)

            async def review(index: int, assignment: ReviewAssignment) -> tuple[list[PeerReview], list[ReviewDiagnostic]]:
                member = member_by_id[assignment.reviewer_member_id]
                output = review_dir / f"{index}.md"
                assigned_reports = [numbered_reports[member_id] for member_id in assignment.target_member_ids]

                def parse(raw: str, path_exists: Callable[[str], bool] | None) -> tuple[list[PeerReview], list[ReviewDiagnostic]]:
                    return parse_cross_review(
                        member.id, assignment.reviewer_model, raw, owners.keys(), owners, path_exists,
                        {"rfc": rfc_text, "reports": assigned_reports},
                    )

                previous = recorded_reviews.get(index)
                if previous and (previous.get("member_id"), previous.get("provider"), previous.get("model")) == (
                    member.id, member.provider, member.model,
                ):
                    if not previous["ok"]:
                        return [], []
                    if not _is_recorded_file(output, previous.get("output_path")):
                        raise PanelPhaseError(f"Completed panel cross-review {index} unavailable")
                    paths = previous.get("repo_evidence_paths")
                    path_exists = set(path for path in paths if isinstance(path, str)).__contains__ if isinstance(paths, list) else None
                    return parse(output.read_bytes().decode("utf-8"), path_exists)

                cli_review: tuple[list[PeerReview], list[ReviewDiagnostic]] | None = None
                repo_evidence_paths: set[str] = set()

                def check_cli_evidence(checkout: Path, raw: str) -> None:
                    nonlocal cli_review
                    exists = repo_path_checker(checkout)

                    def record_path(path: str) -> bool:
                        if exists(path):
                            repo_evidence_paths.add(path)
                            return True
                        return False

                    cli_review = parse(raw, record_path)

                prompt = _render(review_template, {"rfc": rfc_text, "reports": "\n\n".join(assigned_reports)})
                t0 = time.monotonic()
                dispatch = await dispatch_expert(
                    member, round_name="review", artifact_key=f"panel-cross-review-{index}",
                    prompt_for=lambda _cwd: prompt, check_cli_evidence=check_cli_evidence,
                )
                response, error = dispatch.response, dispatch.error
                if response is not None and not error:
                    if response.status != "ok":
                        error = _failure_reason(response)
                    else:
                        try:
                            output.write_text(response.text, encoding="utf-8", newline="")
                        except (OSError, UnicodeError) as exc:
                            error = _preview(f"{type(exc).__name__}: {exc}", 300)
                ok = not error and response is not None
                payload = {
                    "run_id": run_id, "index": index, "member_id": member.id, "provider": member.provider,
                    "model": member.model, "ok": ok, "error": error, "output_path": str(output) if ok else "",
                    "elapsed_sec": round(time.monotonic() - t0, 3), **_usage(response), **metering,
                }
                if ok and cli_review is not None:
                    # Preserve the paths evidenced in this checkout for re-parsing on resume.
                    payload["repo_evidence_paths"] = sorted(repo_evidence_paths)
                kind = PANEL_CROSS_REVIEW_COMPLETED if dispatch.dispatched else PANEL_CROSS_REVIEW_FAILED
                store.log_event(
                    run_id, kind, actor=f"panel:{member.id}",
                    message=f"Panel cross-review {index} {'completed' if ok else 'failed'}", payload=payload,
                )
                if not ok or response is None:
                    return [], []
                return cli_review if cli_review is not None else parse(response.text, None)

            # A rejected allowance leaves already-dispatched peers time to write their receipts.
            reviewed = await asyncio.gather(
                *(review(index, assignment) for index, assignment in enumerate(assignments, 1)), return_exceptions=True,
            )
            for item in reviewed:
                if isinstance(item, BaseException):
                    raise item
                valid, invalid = item
                peer_reviews.extend(valid)
                diagnostics.extend(invalid)
            if peer_reviews:
                reports += "\n\n### Validated peer reviews\n\n" + json.dumps(peer_reviews, ensure_ascii=False, indent=2)
    rules = "\n".join(f"- {rule}" for rule in settings.arbitration_rules)
    provider, model = settings.synthesizer_provider, settings.synthesizer_model
    try:
        prompt = _render(
            _load_template(settings.synthesizer_prompt_file, repo_path),
            {"rfc": rfc_text, "reports": reports, "arbitration_rules": rules},
        )
        res = await invoke_provider(
            provider=provider,
            model=model,
            prompt=prompt,
            artifact_key="panel_synthesizer",
            fallback=[] if settings.cross_review else _role_fallback(cfg, provider, model),
            cwd=repo_path,
            read_only_flags=read_only_flags(provider),
        )
    except RunLimitPause:
        raise
    except Exception as exc:
        raise PanelPhaseError(f"Panel synthesizer {provider}/{model} failed: {exc}") from exc
    if res.status != "ok":
        raise PanelPhaseError(f"Panel synthesizer {provider}/{model} failed: {_failure_reason(res)}")

    try:
        master_text, raw_decisions = separate_master_spec_and_decisions(res.text)
    except Exception:  # noqa: BLE001 - trace separation must never fail synthesis
        master_text, raw_decisions = res.text, None
    trace_data = save_trace(raw_decisions)

    master_spec = panel_dir / "master_spec.md"
    master_spec.write_text(master_text, encoding="utf-8", newline="")
    elapsed = round(time.monotonic() - started, 3)
    _log(f"[panel] synthesized master spec from {len(succeeded)}/{len(members)} reports")
    store.log_event(
        run_id, PANEL_SYNTHESIZED, actor="panel:synthesizer",
        message=f"Panel synthesized master spec from {len(succeeded)}/{len(members)} reports",
        payload={
            "member_count": len(members), "succeeded_count": len(succeeded), "provider": provider, "model": model,
            **_usage(res), "elapsed_sec": elapsed, "preview": _preview(master_text),
            "master_spec_path": str(master_spec), **metering,
        },
    )
    emit_trace_recorded(trace_data)
    return PanelPhaseResult(
        member_count=len(members), succeeded_count=len(succeeded), elapsed_sec=elapsed,
        master_spec_path=str(master_spec), master_spec_text=master_text, members=results,
    )


# ---- Panel picked from the providers that are ready (Studio launches) ---------------------------------

# The members ``baton.example.toml`` ships. A config that still lists exactly these was not written
# by the user, so the panel is picked from the ready providers instead.
SHIPPED_DEFAULT_MEMBERS: tuple[tuple[str, str, str, str], ...] = (
    ("ux_copy", "UX & Copy", "claude_sub", "opus@high"),
    ("visual_structure", "Visual & Structure", "gemini_http", "gemini-4-neon@high"),
    ("source_safety", "Source & Safety", "codex_sub", "gpt-6.2-sol@max"),
)
PANEL_NEEDS_TWO_MODELS = "panel_needs_two_models"
PANEL_CUSTOM_UNAVAILABLE = "panel_custom_unavailable"
PANEL_CUSTOM_SAME_MODEL = "panel_custom_same_model"
_UNRANKED = 10**6


def panel_is_customized(cfg: BatonConfig) -> bool:
    """True when ``[panel]`` lists members other than the shipped defaults."""
    members = tuple((m.id, m.perspective, m.provider, m.model) for m in cfg.panel.members)
    return bool(members) and members != SHIPPED_DEFAULT_MEMBERS


def panel_effort(allowed: Sequence[str]) -> str:
    """Medium when the tool offers it, else the nearest level above it, else the nearest below ("" when none)."""
    order = [level["id"] for level in EFFORT_LEVELS]
    known = sorted((effort for effort in allowed if effort in order), key=order.index)
    if not known:
        return ""
    middle = order.index("medium")
    return next((effort for effort in known if order.index(effort) >= middle), known[-1])


def _spec(entry: ModelCatalogEntry, provider: str) -> str:
    effort = panel_effort(allowed_efforts(entry, provider))
    return f"{entry['id']}@{effort}" if effort else entry["id"]


def build_auto_panel_settings(
    cfg: BatonConfig,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
    ranking: Mapping[str, Any] | None = None,
) -> PanelSettings | None:
    """A panel from the ready providers; None when they offer fewer than two different models.

    Each perspective takes the best model on its Arena board (``panel_ranking``) from a model family no
    earlier perspective used; once every family is used, the best model not picked yet; with only two
    models, the best one again. A model without a rank comes after the ranked ones, in catalog order
    (providers as the L1 recommendations list them, then each family's own rank). Deterministic for the
    same inputs. The configured synthesizer is kept while its provider is ready; otherwise the cheapest
    tier a ready provider offers is used.
    """
    ready = list(dict.fromkeys(ready_providers))
    preferred = [pid for rec in TIER_RECOMMENDATIONS["L1"] for pid in rec["providers"]]
    provider_order = {pid: index for index, pid in enumerate(dict.fromkeys([*preferred, *ready]))}
    candidates = [
        (provider, entry) for provider in ready for entry in models
        if provider in entry["providers"] and entry["status"] == "latest"
    ]
    if len({entry["id"] for _, entry in candidates}) < 2:
        return None

    def catalog_order(candidate: tuple[str, ModelCatalogEntry]) -> tuple[int, int, str]:
        provider, entry = candidate
        return provider_order[provider], entry["rank"], entry["id"]

    perspectives = [(m.id, m.perspective, m.prompt_file) for m in cfg.panel.members] or [
        (member_id, perspective, PanelMemberConfig.prompt_file) for member_id, perspective in DEFAULT_PERSPECTIVES
    ]
    picks: list[tuple[str, ModelCatalogEntry]] = []
    for _, perspective, _ in perspectives:
        def rank_key(candidate: tuple[str, ModelCatalogEntry]) -> tuple[int, tuple[int, int, str]]:
            rank = model_rank(ranking, perspective, candidate[1])
            return (rank if rank is not None else _UNRANKED, catalog_order(candidate))

        pool = sorted(candidates, key=rank_key)
        families = {entry["family"] for _, entry in picks}
        chosen = {entry["id"] for _, entry in picks}
        picks.append(
            next((c for c in pool if c[1]["family"] not in families), None)
            or next((c for c in pool if c[1]["id"] not in chosen), None)
            or pool[0]
        )
    targets = list(dict.fromkeys((provider, _spec(entry, provider)) for provider, entry in picks))
    members = [
        PanelMemberConfig(
            member_id, perspective, provider, _spec(entry, provider), prompt_file,
            # A specialist that fails falls back to the other picks.
            fallback=[FallbackTarget(*target) for target in targets if target != (provider, _spec(entry, provider))],
        )
        for (member_id, perspective, prompt_file), (provider, entry) in zip(perspectives, picks)
    ]

    synth_provider, synth_model = cfg.panel.synthesizer_provider, cfg.panel.synthesizer_model
    if synth_provider not in ready or not synth_model.strip():
        cost = {"eco": 0, "standard": 1, "flagship": 2}
        provider, entry = min(candidates, key=lambda c: (cost[c[1]["cost_tier"]], catalog_order(c)))
        synth_provider, synth_model = provider, _spec(entry, provider)
    return replace(
        cfg.panel, enabled=True, synthesizer_provider=synth_provider, synthesizer_model=synth_model, members=members,
    )


def resolve_panel(
    cfg: BatonConfig,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
    ranking: Mapping[str, Any] | None = None,
) -> tuple[PanelSettings, str | None, dict[str, Any] | None]:
    """``(settings, error, plan)`` for a Studio launch.

    Members the user wrote in ``[panel]`` are used as written. Otherwise the panel is picked from the
    ready providers; with fewer than two models to pick from, ``error`` is ``PANEL_NEEDS_TWO_MODELS``
    and there is no plan. ``plan`` is what the launch records and the engine then runs.
    """
    if panel_is_customized(cfg):
        return cfg.panel, None, panel_plan(cfg.panel, "config", None)
    auto = build_auto_panel_settings(cfg, ready_providers, models, ranking)
    if auto is None:
        return (cfg.panel if cfg.panel.members else build_default_panel_settings(cfg)), PANEL_NEEDS_TWO_MODELS, None
    ranked = bool(ranking) and any(
        model_rank(ranking, member.perspective, entry) is not None
        for member in auto.members for entry in models if entry["id"] == member.model.partition("@")[0]
    )
    return auto, None, panel_plan(auto, "auto", str(ranking.get("as_of") or "") if ranked and ranking else None)


def resolve_cli_panel_settings(
    cfg: BatonConfig,
    *,
    auto_team_override: bool | None = None,
    ready_providers: Sequence[str] | None = None,
    models: Sequence[ModelCatalogEntry] | None = None,
    ranking: Mapping[str, Any] | None = None,
    last_used_panelists: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[PanelSettings, dict[str, Any]]:
    """Resolve panel specialists for a CLI ``--mode panel`` run.

    Priority: ``auto_team_override`` (--auto-panel / --no-auto-panel) > ``cfg.panel.auto_team`` (default True).
    When auto-team is off, prefer configured members, then a valid saved lineup, then provider-derived defaults.
    """
    use_auto = cfg.panel.auto_team if auto_team_override is None else auto_team_override
    if not use_auto and cfg.panel.members:
        return cfg.panel, panel_plan(cfg.panel, "config", None)

    providers = list(ready_providers) if ready_providers is not None else list(cfg.providers.keys())
    catalog_models = list(models) if models is not None else list(get_model_catalog()["models"])
    if not use_auto:
        settings = build_default_panel_settings(cfg)
        if last_used_panelists:
            restored = _restore_cli_panel(settings, last_used_panelists, providers, catalog_models)
            if restored is not None:
                return restored
        return settings, panel_plan(settings, "config", None)

    board = ranking if ranking is not None else read_panel_ranking(resolve_ranking_cache_path())
    auto = build_auto_panel_settings(cfg, providers, catalog_models, board)
    if auto is None:
        if auto_team_override is True or not cfg.panel.members:
            raise PanelPhaseError(
                "Panel auto-team requires at least two distinct ready models. "
                "Configure [[panel.members]] with auto_team = false (or pass --no-auto-panel), "
                "or run without --mode panel."
            )
        return cfg.panel, panel_plan(cfg.panel, "config", None)

    ranked = bool(board) and any(
        model_rank(board, member.perspective, entry) is not None
        for member in auto.members for entry in catalog_models if entry["id"] == member.model.partition("@")[0]
    )
    as_of = str(board.get("as_of") or "") if ranked and board else None
    return auto, panel_plan(auto, "auto", as_of)


def _restore_cli_panel(
    base: PanelSettings,
    saved: Sequence[Mapping[str, Any]],
    providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
) -> tuple[PanelSettings, dict[str, Any]] | None:
    choices = []
    for member in saved:
        norm = normalize_spec_string(str(member.get("model", "")), models, str(member.get("provider", "")))
        choices.append({"id": member.get("id"), "provider": norm["provider"], "model": norm["spec"]})
    try:
        plan, error = customize_panel_plan(panel_plan(base, "last_used", None), choices, providers, models)
    except ValueError:
        # A saved lineup may belong to a different set of perspectives.
        return None
    if error is not None or plan is None:
        return None
    settings = panel_settings_from_plan(base, plan)
    return (settings, {**plan, "source": "last_used"}) if settings is not None else None


def panel_plan(settings: PanelSettings, source: str, ranking_as_of: str | None) -> dict[str, Any]:
    """The panel as a launch records it (JSON-safe)."""
    plan = {
        "source": source,
        "ranking_as_of": ranking_as_of or None,
        "synthesizer_provider": settings.synthesizer_provider,
        "synthesizer_model": settings.synthesizer_model,
        "members": [
            {
                "id": m.id, "perspective": m.perspective, "provider": m.provider, "model": m.model,
                "prompt_file": m.prompt_file,
                "fallback": [{"provider": t.provider, "model": t.model} for t in m.fallback],
            }
            for m in settings.members if m.provider and m.model.strip()
        ],
    }
    if settings.cross_review:
        plan.update(cross_review=True, cross_review_snapshot=settings.cross_review_snapshot)
    return plan


def panel_settings_from_plan(base: PanelSettings, plan: Any) -> PanelSettings | None:
    """The settings a recorded plan describes; None when the record is missing or malformed."""
    try:
        members = [
            PanelMemberConfig(
                str(m["id"]), str(m["perspective"]), str(m["provider"]), str(m["model"]),
                str(m.get("prompt_file") or PanelMemberConfig.prompt_file),
                fallback=[FallbackTarget(str(t["provider"]), str(t["model"])) for t in m.get("fallback") or []],
            )
            for m in plan["members"]
        ]
        synthesizer = str(plan["synthesizer_provider"]), str(plan["synthesizer_model"])
        if not members or not all(synthesizer):
            return None
        cross_review = plan.get("cross_review") is True
        snapshot = plan.get("cross_review_snapshot")
        return replace(base, enabled=True, synthesizer_provider=synthesizer[0], synthesizer_model=synthesizer[1],
                       members=members, cross_review=cross_review,
                       cross_review_snapshot=snapshot if cross_review and isinstance(snapshot, dict) else None)
    except (KeyError, TypeError, AttributeError, ValueError):
        return None


def customize_panel_plan(
    plan: Mapping[str, Any],
    choices: Any,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry],
) -> tuple[dict[str, Any] | None, str | None]:
    """``plan`` with the specialists the user chose for this run: ``(plan, error)``.

    ``choices`` names every specialist of ``plan`` once as ``{"id", "provider", "model"}``; the perspectives,
    prompts and synthesizer stay as planned. A choice must be a ready provider with a catalog model it
    offers (and an effort that tool takes), else ``PANEL_CUSTOM_UNAVAILABLE``; the specialists must not all
    be the same model, else ``PANEL_CUSTOM_SAME_MODEL``. A malformed ``choices`` raises ``ValueError``.
    """
    if not isinstance(choices, list) or not all(
        isinstance(choice, dict) and all(isinstance(choice.get(key), str) for key in ("id", "provider", "model"))
        for choice in choices
    ):
        raise ValueError("panelists must be a list of {id, provider, model}")
    chosen = {choice["id"]: (choice["provider"], choice["model"].strip()) for choice in choices}
    members = plan["members"]
    if len(chosen) != len(choices) or set(chosen) != {member["id"] for member in members}:
        raise ValueError("panelists must name each specialist of this panel once")
    resolved_models = model_catalog.ensure_resolved(list(models))
    is_config = plan.get("source") == "config"
    canonical_ids: list[str] = []
    for member in members:
        provider, spec = chosen[member["id"]]
        unchanged = is_config and provider == member["provider"] and spec == member["model"]
        model_id, _, effort = split_speed(spec)[0].partition("@")
        entry = model_catalog.find_catalog_model(provider, model_id, resolved_models)
        if unchanged:
            canonical_ids.append(entry["id"] if entry is not None else model_id)
            continue
        if (provider not in ready_providers or entry is None
                or (effort and effort not in allowed_efforts(entry, provider))):
            return None, PANEL_CUSTOM_UNAVAILABLE
        canonical_ids.append(entry["id"])
    if len(members) > 1 and len(set(canonical_ids)) < 2:
        return None, PANEL_CUSTOM_SAME_MODEL
    targets = list(dict.fromkeys(chosen[member["id"]] for member in members))
    return {
        **plan, "source": "custom", "ranking_as_of": None,
        "members": [
            {
                **member, "provider": chosen[member["id"]][0], "model": chosen[member["id"]][1],
                # Preserve explicit config-panel fallbacks; custom auto/manual panels fall back to peer choices.
                "fallback": (
                    list(member.get("fallback") or [])
                    if is_config
                    else [{"provider": provider, "model": spec} for provider, spec in targets
                          if (provider, spec) != chosen[member["id"]]]
                ),
            }
            for member in members
        ],
    }, None
