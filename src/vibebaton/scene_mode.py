"""Task domain classification and scene table contracts."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, TypedDict

from . import model_catalog, panel_ranking
from .model_catalog import ModelCatalogEntry, _FAMILY_LATEST_FLOOR, _is_usable_entry
from .schemas import TaskSpec, _TASK_DOMAINS
from .workflow_recommend import ReadinessSnapshot, _ready_providers


DOMAINS = _TASK_DOMAINS
SCENE_IDS = tuple(f"{domain}_{level}" for domain in DOMAINS for level in ("core", "bulk"))
SCENE_DEFAULTS: dict[str, dict[str, tuple[str, str]]] = {
    "backend_core": {
        "review": ("gpt-6.2-astra", "xhigh"),
        "execute": ("gpt-6.2-sol", "high+fast"),
    },
    "backend_bulk": {
        "review": ("gpt-6.2-sol", "max"),
        "execute": ("deepseek-v4.1-flash", "max"),
    },
    "frontend_core": {
        "review": ("claude-fable-5-2", "high"),
        "execute": ("claude-opus-5-5", "high"),
    },
    "frontend_bulk": {
        "review": ("claude-fable-5-2", "medium"),
        "execute": ("claude-opus-5-5", "medium"),
    },
    "copy_core": {
        "review": ("gemini-4-carbon", "medium"),
        "execute": ("gemini-4-neon", "medium"),
    },
    "copy_bulk": {
        "review": ("gemini-4-neon", "high"),
        "execute": ("gemini-4-hydrogen", "high"),
    },
}
SCENE_BOARDS = {"backend": "Agentic Code", "frontend": "Visual & Structure", "copy": "UX & Copy"}
SCENE_MIN_MODELS = 4
SCENE_MIN_FAMILIES = 2

_SCENE_SLOTS = ("review", "execute")
_MAX_SCENE_TARGETS = 4
_SLOT_COST_TIERS = {
    ("core", "review"): {"flagship"},
    ("core", "execute"): {"flagship", "standard"},
    ("bulk", "review"): {"flagship", "standard"},
    ("bulk", "execute"): {"standard", "eco"},
}
_COPY_EXTENSIONS = {"md", "mdx", "txt", "rst"}
_COPY_DIRECTORIES = {"docs", "i18n", "locales", "locale", "l10n"}
_FRONTEND_EXTENSIONS = {"tsx", "jsx", "vue", "svelte", "css", "scss", "less", "html"}
_FRONTEND_DIRECTORIES = {"web", "frontend"}
_BACKTICK_SPAN = re.compile(r"`([^`]*)`")
_PATH_TOKEN = re.compile(r"[A-Za-z0-9_.*\\/-]*[\\/][A-Za-z0-9_.*\\/-]*\.[A-Za-z0-9]{1,5}")

SceneTable = dict[str, dict[str, list[str]]]
SceneSource = Literal["default", "ranking", "catalog", "none"]
_Target = tuple[str, ModelCatalogEntry]


class SceneRecommendation(TypedDict):
    table: SceneTable
    sources: dict[str, dict[str, SceneSource]]
    ranking_as_of: str | None


class SceneOffer(TypedDict):
    eligible: bool
    usable_models: int
    families: int


class SceneTargetOption(TypedDict):
    provider: str
    model: str
    label: str
    family: str
    efforts: list[str]
    default_effort: str


class SceneAdjustment(TypedDict):
    scene: str
    slot: str
    before: str
    after: str
    reason: str


def classify_path(path: str) -> str:
    """Classify a path or glob with copy rules taking precedence over frontend."""
    segments = path.lower().replace("\\", "/").split("/")
    _, dot, suffix = segments[-1].rpartition(".")
    extension = suffix if dot else ""
    if extension in _COPY_EXTENSIONS or _COPY_DIRECTORIES.intersection(segments):
        return "copy"
    if extension in _FRONTEND_EXTENSIONS or _FRONTEND_DIRECTORIES.intersection(segments):
        return "frontend"
    return "backend"


def majority_domain(paths: Iterable[str]) -> str | None:
    """Return the most frequent domain, breaking ties in DOMAINS order."""
    counts = Counter(classify_path(path) for path in paths)
    return max(DOMAINS, key=counts.__getitem__) if counts else None


def paths_in_text(text: str) -> list[str]:
    """Return path tokens from single-line backtick spans in encounter order."""
    return [
        span for line in text.splitlines() for span in _BACKTICK_SPAN.findall(line)
        if _PATH_TOKEN.fullmatch(span)
    ]


def infer_domain(task: TaskSpec) -> tuple[str, str]:
    """Return the task domain and the source of the inference."""
    if task.domain is not None and task.domain in DOMAINS:
        return task.domain, "planner"
    domain = majority_domain(task.allowed_paths)
    if domain is not None:
        return domain, "paths"
    domain = majority_domain(paths_in_text(task.description))
    if domain is not None:
        return domain, "text"
    return "backend", "default"


def scene_for(domain: str, role_name: str) -> str | None:
    """Map the two execution roles to their domain-specific scenes."""
    if role_name == "critical_executor":
        return f"{domain}_core"
    if role_name == "bulk_worker":
        return f"{domain}_bulk"
    return None


def validate_scene_table(raw: object) -> SceneTable:
    """Complete and validate a scene table without consulting provider readiness."""
    if not isinstance(raw, dict):
        raise ValueError("Scene table must be a dict")

    table: SceneTable = {scene: {slot: [] for slot in _SCENE_SLOTS} for scene in SCENE_IDS}
    for scene, slots in raw.items():
        if scene not in table:
            raise ValueError(f"Unknown scene: {scene!r}")
        if not isinstance(slots, dict):
            raise ValueError(f"Scene {scene!r} must be a dict")
        for slot, specs in slots.items():
            if slot not in _SCENE_SLOTS:
                raise ValueError(f"Unknown slot in {scene!r}: {slot!r}")
            if not isinstance(specs, list) or not all(isinstance(spec, str) for spec in specs):
                raise ValueError(f"{scene}.{slot} must be a list of strings")
            unique_specs = list(dict.fromkeys(spec.strip() for spec in specs))
            if len(unique_specs) > _MAX_SCENE_TARGETS:
                raise ValueError(f"{scene}.{slot} may contain at most four targets")
            for spec in unique_specs:
                provider, model, _ = model_catalog.split_spec(spec)
                if not provider.strip() or not model.strip() or spec.endswith("@"):
                    raise ValueError(f"Invalid target in {scene}.{slot}: {spec!r}")
            table[scene][slot] = unique_specs
    return table


def _catalog(snapshot: ReadinessSnapshot) -> Sequence[ModelCatalogEntry]:
    if snapshot.catalog is not None:
        return snapshot.catalog
    return model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)


def _is_opencode_cli_channel_entry(entry: ModelCatalogEntry) -> bool:
    return "opencode_cli" in entry["providers"] and entry["id"].startswith(("opencode-go/", "opencode/"))


def _usable_targets(ready: Sequence[str], catalog: Sequence[ModelCatalogEntry]) -> list[_Target]:
    return [
        (provider, entry) for provider in ready for entry in catalog
        if provider in entry["providers"]
        and _is_usable_entry(entry)
        and not (provider == "opencode_cli" and _is_opencode_cli_channel_entry(entry))
    ]


def usable_targets(snapshot: ReadinessSnapshot) -> list[_Target]:
    """List the latest catalog entries in ready-provider order, then catalog order."""
    return _usable_targets(_ready_providers(snapshot), _catalog(snapshot))


def _with_cli_fallbacks(preferred: str, entry: ModelCatalogEntry, ready_cli: set[str]) -> list[str]:
    return [
        preferred,
        *(p for p in entry["providers"] if p != preferred and p in ready_cli and model_catalog.is_auto_adoptable(p, entry)),
    ]


def _default_effort(entry: ModelCatalogEntry, provider: str, allowed: list[str]) -> str:
    preferred = entry.get("provider_defaults", {}).get(provider) or entry["default_effort"]
    return model_catalog.legal_default_effort(preferred, allowed)


def _ranked_target(
    candidates: list[_Target],
    provider_order: Mapping[str, int],
    ranking: Mapping[str, Any] | None,
    board: str,
    review_model: str | None,
) -> tuple[str, ModelCatalogEntry, int | None] | None:
    ranked = ((provider, entry, panel_ranking.model_rank(ranking, board, entry))
              for provider, entry in candidates)

    def sort_key(target: tuple[str, ModelCatalogEntry, int | None]) -> tuple[bool, bool, int, int, int, str]:
        provider, entry, rank = target
        # Prefer an execution model different from the reviewer whenever one is available.
        return (
            entry["id"] == review_model, rank is None, rank if rank is not None else 0,
            provider_order[provider], entry["rank"], entry["id"],
        )

    return min(ranked, key=sort_key, default=None)


def recommend_scene_table(
    snapshot: ReadinessSnapshot, ranking: Mapping[str, Any] | None = None,
) -> SceneRecommendation:
    """Prefer usable defaults, then board picks, leaving empty slots to the lineup."""
    catalog = _catalog(snapshot)
    ready = _ready_providers(snapshot)
    provider_order = {provider: index for index, provider in enumerate(ready)}
    ready_cli = {r.provider_id for r in snapshot.providers if r.kind == "cli"} & provider_order.keys()
    entries_by_id = {entry["id"]: entry for entry in catalog}
    by_line: dict[tuple[str, tuple[str, str]], list[ModelCatalogEntry]] = {}
    for entry in catalog:
        listed = provider_order.keys() & entry.get("provider_listed", ())
        if listed and (line := model_catalog.model_line(entry["id"])) is not None:
            for provider in listed:
                by_line.setdefault((provider, line), []).append(entry)
    candidates = _usable_targets(ready, catalog)
    table: SceneTable = {}
    sources: dict[str, dict[str, SceneSource]] = {}
    used_ranking = False
    for scene in SCENE_IDS:
        domain, level = scene.split("_")
        cells = table[scene] = {}
        cell_sources = sources[scene] = {}
        review_model = None
        for slot in _SCENE_SLOTS:
            model, effort = SCENE_DEFAULTS[scene][slot]
            line = model_catalog.model_line(model)
            entry = entries_by_id.get(model)
            # Keep the representative's provider order, then consider successor-only providers.
            original = entry["providers"] if entry else []
            defaults: dict[str, str] = {}
            for provider in dict.fromkeys([*original, *ready]):
                if provider not in provider_order or (defaults and provider not in ready_cli):
                    continue
                matches = by_line.get((provider, line), ()) if line is not None else ()
                resolved = model_catalog.latest_in_line(provider, model, matches)
                target_entry = entries_by_id.get(resolved)
                if target_entry is not None and model_catalog.is_auto_adoptable(provider, target_entry):
                    defaults[provider] = resolved
            source: SceneSource
            if defaults:
                model = next(iter(defaults.values()))
                specs = [
                    model_catalog.normalize_spec(provider, resolved, effort, catalog)["spec"]
                    for provider, resolved in defaults.items()
                ]
                source = "default"
            else:
                tiers = _SLOT_COST_TIERS[level, slot]
                eligible = [
                    target for target in candidates
                    if target[1]["cost_tier"] in tiers and model_catalog.is_auto_adoptable(target[0], target[1])
                ]
                chosen = _ranked_target(eligible, provider_order, ranking, SCENE_BOARDS[domain], review_model)
                if chosen is None:
                    cells[slot], cell_sources[slot] = [], "none"
                    continue
                preferred, entry, rank = chosen
                model = entry["id"]
                specs = []
                for provider in _with_cli_fallbacks(preferred, entry, ready_cli):
                    allowed = model_catalog.allowed_efforts(entry, provider)
                    specs.append(model_catalog.join_spec(provider, model, _default_effort(entry, provider, allowed)))
                source = "ranking" if rank is not None else "catalog"
                used_ranking = used_ranking or rank is not None
            cells[slot] = list(dict.fromkeys(specs))[:_MAX_SCENE_TARGETS]
            cell_sources[slot] = source
            if slot == "review":
                review_model = model

    return {
        "table": table,
        "sources": sources,
        "ranking_as_of": ranking["as_of"] if ranking is not None and used_ranking else None,
    }


def scene_offer(snapshot: ReadinessSnapshot) -> SceneOffer:
    """Report eligibility from at least four usable models across two families."""
    targets = usable_targets(snapshot)
    usable_models = len({entry["id"] for _, entry in targets})
    families = len({entry["family"] for _, entry in targets})
    return {
        "eligible": usable_models >= SCENE_MIN_MODELS and families >= SCENE_MIN_FAMILIES,
        "usable_models": usable_models,
        "families": families,
    }


def target_options(snapshot: ReadinessSnapshot) -> list[SceneTargetOption]:
    """List usable provider/model choices and their supported effort options."""
    catalog = _catalog(snapshot)
    ready = _ready_providers(snapshot)
    opencode_cli_entries = [entry for entry in catalog if _is_opencode_cli_channel_entry(entry)]
    options: list[SceneTargetOption] = []
    for provider in ready:
        entries = (
            opencode_cli_entries
            if provider == "opencode_cli" and opencode_cli_entries
            else [entry for entry in catalog if provider in entry["providers"] and _is_usable_entry(entry)]
        )
        for entry in entries:
            efforts = model_catalog.allowed_efforts(entry, provider)
            options.append({
                "provider": provider,
                "model": entry["id"],
                "label": entry["label"],
                "family": entry["family"],
                "efforts": efforts,
                "default_effort": _default_effort(entry, provider, efforts),
            })
    return options


def normalize_scene_table(
    table: SceneTable, snapshot: ReadinessSnapshot,
) -> tuple[SceneTable, list[SceneAdjustment]]:
    """Drop unready targets and normalize the efforts of the remaining targets."""
    catalog = _catalog(snapshot)
    ready = set(_ready_providers(snapshot))
    normalized: SceneTable = {}
    adjustments: list[SceneAdjustment] = []
    for scene, slots in table.items():
        normalized[scene] = {}
        for slot, specs in slots.items():
            corrected = []
            for spec in specs:
                provider, _, _ = model_catalog.split_spec(spec)
                if provider not in ready:
                    adjustments.append({
                        "scene": scene, "slot": slot, "before": spec, "after": "", "reason": "provider_not_ready",
                    })
                    continue
                result = model_catalog.normalize_spec_string(spec, catalog)
                if result["changed"]:
                    adjustments.append({
                        "scene": scene, "slot": slot, "before": spec, "after": result["spec"], "reason": result["reason"],
                    })
                corrected.append(result["spec"] if result["changed"] else spec)
            normalized[scene][slot] = list(dict.fromkeys(corrected))
    return normalized, adjustments
