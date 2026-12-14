"""Pure planning and evidence checks for the panel's second round."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from typing import Literal, NamedTuple, NotRequired, TypedDict

from . import model_catalog
from .config import PanelMemberConfig, PanelSettings

EligibilityReason = Literal["single_model", "too_many_models"]
SnapshotCode = Literal["snapshot_missing", "ineligible", "plan_changed"]
Verdict = Literal["endorse", "challenge"]
DiagnosticCode = Literal[
    "malformed", "unknown_proposal_id", "self_review", "missing_evidence",
    "evidence_not_in_sources", "code_content_unverified",
]
ProposalOwner = tuple[str, str]  # member ID, canonical model ID


class CrossReviewEligibility(TypedDict):
    eligible: bool
    reason: EligibilityReason | None


class ConfirmationSeat(TypedDict):
    id: str
    provider: str
    model: str
    effort: str


class SynthesizerSpec(TypedDict):
    provider: str
    model: str


class ConfirmationSnapshot(TypedDict):
    seats: list[ConfirmationSeat]
    synthesizer: SynthesizerSpec
    planned_calls: int


class ReviewAssignment(NamedTuple):
    reviewer_member_id: str
    reviewer_model: str
    target_member_ids: list[str]


class ReviewAssignments(list[ReviewAssignment]):
    """Ordered assignments with a skip reason when no reviewers can be paired."""

    @property
    def skipped_reason(self) -> Literal["insufficient_models"] | None:
        return None if self else "insufficient_models"


class ReviewSources(TypedDict):
    rfc: str
    reports: Sequence[str]


class ReviewEvidence(TypedDict):
    source: Literal["repo", "rfc", "report"]
    quote: str
    location: NotRequired[str]


class PeerReview(TypedDict):
    reviewer_member_id: str
    reviewer_model: str
    proposal_id: str
    verdict: Verdict
    reason: str
    evidence: list[ReviewEvidence]


class ReviewDiagnostic(TypedDict):
    reviewer_member_id: str
    reviewer_model: str
    proposal_id: str | None
    code: DiagnosticCode
    text: str


_BUNDLED_IDS = frozenset(entry["id"] for entry in model_catalog.BUNDLED_MODELS)
_EFFORT_IDS = frozenset(level["id"] for level in model_catalog.EFFORT_LEVELS)


def _split_identity(provider: str, model: str) -> tuple[str, str, str]:
    channel, model_id, effort = model_catalog.split_spec(model, provider)
    if channel == "claude_sub":
        # An alias keeps its identity even after the channel retires its target.
        model_id = model_catalog.CLAUDE_MODEL_ALIASES.get(model_id, model_id)
    return channel, model_id, effort


def _model_and_effort(
    provider: str, model: str,
    models: Sequence[model_catalog.ModelCatalogEntry] = model_catalog.BUNDLED_MODELS,
) -> tuple[str, str]:
    channel, model_id, effort = _split_identity(provider, model)
    entry = model_catalog.find_catalog_model(channel, model_id, models)
    if entry is not None:
        return entry["id"], effort

    # Older settings also use catalog slugs such as gemini-4-neon-high.
    base, _, suffix = model_id.rpartition("-")
    if model_id not in _BUNDLED_IDS and base in _BUNDLED_IDS and suffix in _EFFORT_IDS:
        return base, effort or suffix
    return model_id, effort


def canonical_model_key(
    provider: str, model: str,
    models: Sequence[model_catalog.ModelCatalogEntry] = model_catalog.BUNDLED_MODELS,
) -> str:
    """Return the catalog identity across channels, aliases and effort variants.

    A model outside the given catalog (the bundled one by default) keeps its
    base ID. Callers resolve model readiness against the active catalog before
    planning a dispatch.
    """
    return _model_and_effort(provider, model, models)[0]


def reviewer_model_key(
    member_id: str, provider: str, model: str,
    snapshot: Mapping[str, object] | None, models: Sequence[model_catalog.ModelCatalogEntry],
) -> str:
    """Keep the confirmed interpretation of an ambiguous effort suffix on dispatch and resume."""
    seats = snapshot.get("seats") if snapshot else None
    if isinstance(seats, list):
        _, raw_id, effort = _split_identity(provider, model)
        for seat in seats:
            if not isinstance(seat, Mapping) or seat.get("id") != member_id or seat.get("provider") != provider:
                continue
            confirmed = seat.get("model"), seat.get("effort")
            if confirmed == (raw_id, effort):
                return raw_id
            legacy = _model_and_effort(provider, model, ())
            if confirmed == legacy:
                return legacy[0]
    return canonical_model_key(provider, model, models)


def distinct_models(
    members: Sequence[PanelMemberConfig],
    models: Sequence[model_catalog.ModelCatalogEntry] = model_catalog.BUNDLED_MODELS,
) -> list[str]:
    """List the specialists' canonical models in first-seat order."""
    canonical = (canonical_model_key(member.provider, member.model, models) for member in members)
    return list(dict.fromkeys(model for model in canonical if model))


def _eligibility_reason(model_count: int) -> EligibilityReason | None:
    if model_count < 2:
        return "single_model"
    if model_count > 3:
        return "too_many_models"
    return None


def eligibility(
    members: Sequence[PanelMemberConfig],
    models: Sequence[model_catalog.ModelCatalogEntry] = model_catalog.BUNDLED_MODELS,
) -> CrossReviewEligibility:
    """Require two or three distinct models among resolved specialist seats."""
    reason = _eligibility_reason(len(distinct_models(members, models)))
    return {"eligible": reason is None, "reason": reason}


def planned_calls(member_count: int, distinct_model_count: int, cross_review: bool) -> int:
    """Count all specialist seats, one synthesis, and one review per model when enabled."""
    return member_count + 1 + (distinct_model_count if cross_review else 0)


def pair_reviewers(first_round_success: Sequence[tuple[str, str]]) -> ReviewAssignments:
    """Assign each model's first successful seat every other model's successful reports.

    Both reviewers and targets follow first-round seat order. An empty list
    exposes ``skipped_reason == "insufficient_models"``.
    """
    representatives: dict[str, str] = {}
    for member_id, model in first_round_success:
        representatives.setdefault(model, member_id)
    if len(representatives) < 2:
        return ReviewAssignments()
    return ReviewAssignments(
        ReviewAssignment(
            member_id, model,
            [target_id for target_id, target_model in first_round_success if target_model != model],
        )
        for model, member_id in representatives.items()
    )


def build_confirmation_snapshot(
    settings: PanelSettings,
    synthesizer: Mapping[str, str],
    models: Sequence[model_catalog.ModelCatalogEntry] = model_catalog.BUNDLED_MODELS,
) -> ConfirmationSnapshot:
    """Describe the enabled cross-review plan for consent before changing settings.

    ``synthesizer`` is the resolved ``{provider, model}`` selection, with its
    full model spec. Each specialist's effort is explicit (empty if unset).
    ``models`` is the active catalog used to recognize full model IDs.
    """
    seats: list[ConfirmationSeat] = []
    for member in settings.members:
        model, effort = _model_and_effort(member.provider, member.model, models)
        seats.append({"id": member.id, "provider": member.provider, "model": model, "effort": effort})
    model_count = len({seat["model"] for seat in seats if seat["model"]})
    return {
        "seats": seats,
        "synthesizer": {"provider": synthesizer["provider"], "model": synthesizer["model"]},
        "planned_calls": planned_calls(len(seats), model_count, True),
    }


def validate_snapshot(
    submitted: object, resolved: ConfirmationSnapshot,
) -> tuple[bool, SnapshotCode | None, ConfirmationSnapshot | None]:
    """Compare the submitted JSON to a fresh snapshot of the resolved plan.

    Use the validated snapshot on success. Eligible rejections return the
    current plan for another confirmation. Ineligible lineups have no offer.
    """
    seats = resolved["seats"]
    models = {seat["model"] for seat in seats}
    model_count = len(models)
    if "" in models or _eligibility_reason(model_count) is not None:
        return False, "ineligible", None
    current: ConfirmationSnapshot = {
        "seats": [seat.copy() for seat in seats],
        "synthesizer": resolved["synthesizer"].copy(),
        "planned_calls": planned_calls(len(seats), model_count, True),
    }
    if submitted is None:
        return False, "snapshot_missing", current
    if not isinstance(submitted, Mapping) or type(submitted.get("planned_calls")) is not int or submitted != current:
        return False, "plan_changed", current
    return True, None, current


_REVIEW_BULLET = re.compile(r"[-*][ \t]+(ENDORSE|CHALLENGE)[ \t]+([^:\s]+):[ \t]+(\S.*)")
_TEXT_EVIDENCE = re.compile(r'(RFC|REPORT):[ \t]*"(.*)"')
_REPO_EVIDENCE = re.compile(r'REPO[ \t]+`([^`]+)`(?::[ \t]*"(.*)")?')
_LOCATION_SUFFIX = re.compile(r"(?::\d+(?:-\d+)?(?::\d+)?|#L\d+(?:-L?\d+)?)$")
_REPO_MENTION = re.compile(
    r"`[\w.-]+\.[A-Za-z]\w*(?::\d+)?`|\b[\w.-]+\.[A-Za-z]\w*:\d+\b"
    r"|(?<![\w:/\\])(?:[\w.-]+[/\\])+[\w.-]+"
)


def _review_items(text: str) -> Iterator[list[str]]:
    item: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if item and line.startswith((" ", "\t")):
            item.append(line.strip())
            continue
        if item:
            yield item
        item = [] if line.startswith("## ") else [line.rstrip()]
    if item:
        yield item


def _fold_space(text: str) -> str:
    return " ".join(text.split())


def _validated_evidence(
    lines: Sequence[str],
    verdict: Verdict,
    reason: str,
    repo_checker: Callable[[str], bool] | None,
    sources: Mapping[str, Sequence[str]],
) -> tuple[list[ReviewEvidence], DiagnosticCode | None]:
    evidence: list[ReviewEvidence] = []
    for line in lines:
        if repo_match := _REPO_EVIDENCE.fullmatch(line):
            location, quote = repo_match.groups()
            evidence.append({"source": "repo", "location": location.strip(), "quote": (quote or "").strip()})
        elif text_match := _TEXT_EVIDENCE.fullmatch(line):
            label, quote = text_match.groups()
            evidence.append({"source": "rfc" if label == "RFC" else "report", "quote": quote.strip()})
        else:
            return [], "malformed"

    if repo_checker is not None:
        located: list[ReviewEvidence] = []
        for entry in evidence:
            if entry["source"] == "repo" and entry["quote"]:
                path = _LOCATION_SUFFIX.sub("", entry["location"]).replace("\\", "/").removeprefix("./")
                if path and repo_checker(path):
                    located.append(entry)
        return (located, None) if located else ([], "missing_evidence")

    textual = [entry for entry in evidence if entry["source"] != "repo" and entry["quote"]]
    report_quotes: set[str] = set()
    has_rfc_quote = False
    for entry in textual:
        quote = _fold_space(entry["quote"])
        if not any(quote in material for material in sources[entry["source"]]):
            return [], "evidence_not_in_sources"
        if entry["source"] == "rfc":
            has_rfc_quote = True
        else:
            report_quotes.add(quote)
    if has_rfc_quote or len(report_quotes) >= 2:
        return textual, None
    if verdict == "challenge" and (any(entry["source"] == "repo" for entry in evidence) or _REPO_MENTION.search(reason)):
        return [], "code_content_unverified"
    return [], "missing_evidence"


def parse_cross_review(
    reviewer_member_id: str,
    reviewer_model: str,
    text: str,
    known_proposal_ids: Collection[str],
    owner_by_proposal: Mapping[str, ProposalOwner],
    repo_checker: Callable[[str], bool] | None,
    allowed_sources: ReviewSources,
) -> tuple[list[PeerReview], list[ReviewDiagnostic]]:
    """Parse the bullets in ``prompts/panel_cross_reviewer.md`` independently.

    Each proposal owner is ``(member_id, canonical_model)``. Use the canonical
    model for the reviewer too. Pass a repository location checker for CLI
    reviews and ``None`` for HTTP. HTTP quote checks use the RFC and numbered
    reports supplied to this reviewer, with whitespace folded for matching.
    """
    sources = {} if repo_checker is not None else {
        "rfc": (_fold_space(allowed_sources["rfc"]),),
        "report": tuple(_fold_space(report) for report in allowed_sources["reports"]),
    }
    peer_reviews: list[PeerReview] = []
    diagnostics: list[ReviewDiagnostic] = []
    for item in _review_items(text):
        proposal_id = None
        code: DiagnosticCode | None = "malformed"
        if bullet := _REVIEW_BULLET.fullmatch(item[0]):
            label, proposal_id, reason = bullet.groups()
            verdict: Verdict = "endorse" if label == "ENDORSE" else "challenge"
            owner = owner_by_proposal.get(proposal_id)
            if proposal_id not in known_proposal_ids or owner is None:
                code = "unknown_proposal_id"
            elif owner[0] == reviewer_member_id or owner[1] == reviewer_model:
                code = "self_review"
            else:
                evidence, code = _validated_evidence(item[1:], verdict, reason, repo_checker, sources)
                if code is None:
                    peer_reviews.append({
                        "reviewer_member_id": reviewer_member_id, "reviewer_model": reviewer_model,
                        "proposal_id": proposal_id, "verdict": verdict, "reason": reason, "evidence": evidence,
                    })
                    continue
        diagnostics.append({
            "reviewer_member_id": reviewer_member_id, "reviewer_model": reviewer_model,
            "proposal_id": proposal_id, "code": code, "text": "\n".join(item),
        })
    return peer_reviews, diagnostics
