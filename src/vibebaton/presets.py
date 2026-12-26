"""Load and validate workflow presets from the repository ``presets/`` folder.

Every preset is a ``*.baton.json`` document accepted by
``WorkflowGraph.from_dict``. ``presets_dir`` finds the repository ``presets/``
folder beside the package and falls back to ``presets/`` under the current
working directory. ``list_presets`` summarizes the matching files sorted by
filename, ``load_preset`` resolves a preset by id, filename, or existing path
and can upgrade node models from an optional catalog, and
``validate_all_presets`` validates every preset keyed by its id. Files are read
as UTF-8; non-matching files such as ``.patch.yml`` are ignored.

    >>> from vibebaton.presets import list_presets
    >>> summaries = list_presets()
    >>> len(summaries) >= 3 and all(summary.node_count > 0 for summary in summaries)
    True
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NoReturn

from vibebaton import RESOURCE_ROOT
from vibebaton.graph_schema import GraphValidationResult, WorkflowGraph, validate_graph
from vibebaton.model_catalog import (
    ModelCatalogEntry, find_catalog_model, join_spec, latest_in_line, normalize_spec, split_spec,
)

PRESET_SUFFIX = ".baton.json"


@dataclass
class PresetSummary:
    """Preset metadata with defaults for graphs that omit it.

    The default category is ``audit`` for ``review_only_audit``, ``panel`` for
    ``specialist_panel``, ``small_project``
    for other beginner graphs, and ``general`` otherwise. Provider requirements
    default to distinct nonempty provider IDs in node order, excluding
    ``host_native``. The default cost tier is ``medium`` and the default
    attribution is ``None``. Explicit metadata takes precedence, including an
    empty provider list.
    """

    id: str
    name: str
    difficulty: str
    description: str
    recommended_for: list[str]
    path: str
    node_count: int
    edge_count: int
    category: str
    required_providers: list[str]
    cost_tier: str
    inspired_by: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def presets_dir() -> Path:
    """Return the repository ``presets/`` directory, falling back to the working directory."""
    package_presets = RESOURCE_ROOT / "presets"
    if package_presets.is_dir():
        return package_presets
    return Path.cwd() / "presets"


def list_presets(directory: str | Path | None = None) -> list[PresetSummary]:
    """Summarize every ``*.baton.json`` preset, sorted by filename."""
    summaries: list[PresetSummary] = []
    for path in _preset_paths(directory):
        graph = _load_graph(path)
        summaries.append(
            PresetSummary(
                id=graph.id,
                name=graph.name,
                difficulty=graph.difficulty,
                description=graph.description,
                recommended_for=graph.recommended_for,
                path=str(path),
                node_count=len(graph.nodes),
                edge_count=len(graph.edges),
                category=graph.category if graph.category is not None else _default_category(graph),
                required_providers=(
                    graph.required_providers
                    if graph.required_providers is not None
                    else _providers_from_nodes(graph)
                ),
                cost_tier=graph.cost_tier if graph.cost_tier is not None else "medium",
                inspired_by=graph.inspired_by,
            )
        )
    return summaries


def _validate_preset_in_directory(candidate: Path, directory: str | Path) -> Path:
    resolved_dir = Path(directory).resolve()
    if candidate.is_symlink():
        raise ValueError(f"Preset path must not be a symlink: {candidate}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(resolved_dir):
        raise ValueError(f"Preset path {candidate} resolves outside {resolved_dir}")
    # Also ensure no intermediate component under resolved_dir is a symlink/junction.
    rel = resolved.relative_to(resolved_dir)
    step = resolved_dir
    for part in rel.parts:
        step = step / part
        if step.is_symlink() or os.path.normcase(str(step.resolve())) != os.path.normcase(str(step)):
            raise ValueError(f"Preset path must not traverse symlinks: {candidate}")
    return resolved


def load_preset(
    id_or_path: str | Path,
    directory: str | Path | None = None,
    models: Sequence[ModelCatalogEntry] | None = None,
) -> WorkflowGraph:
    """Load a preset by id, filename, or an existing path to a ``.baton.json`` file.

    ``models`` is an optional catalog used to upgrade each node's representative model: a node
    changes only when ``latest_in_line`` finds a newer one for its provider, in which case the
    effort is normalized for that successor. Aliases, unrecognized specs, and nodes whose model is
    already the latest keep their config exactly as written. The representative does not have to
    remain in the catalog: a shipped default that was retired still resolves within its product line.
    """
    path = _resolve_preset_path(id_or_path, directory)
    graph = _load_graph(path)
    if models is not None:
        shipped = path.resolve().parent == (RESOURCE_ROOT / "presets").resolve()
        _resolve_preset_models(graph, models, shipped=shipped)
    return graph


def _resolve_preset_path(id_or_path: str | Path, directory: str | Path | None) -> Path:
    """Locate the file so catalog resolution can distinguish shipped and external presets."""
    source = Path(id_or_path)
    target = Path(directory) if directory is not None else presets_dir()

    if _is_explicit_path(source):
        if not source.name.endswith(PRESET_SUFFIX):
            raise ValueError(f"Preset path must end with {PRESET_SUFFIX}: {id_or_path}")
        if directory is not None:
            checked = _validate_preset_in_directory(source, directory)
            if checked.is_file():
                return checked
            _raise_preset_not_found(id_or_path, target)
        if source.is_file():
            return source
        _raise_preset_not_found(id_or_path, target)

    filename = source.name
    if not filename.endswith(PRESET_SUFFIX):
        filename += PRESET_SUFFIX
    candidate = target / filename
    if directory is not None:
        candidate = _validate_preset_in_directory(candidate, directory)
    if candidate.is_file():
        return candidate

    # Only a bare *.baton.json filename may fall back to the working directory when no directory was specified.
    if directory is None and source.name.endswith(PRESET_SUFFIX) and source.is_file():
        return source

    presets = list_presets(target)
    for summary in presets:
        if summary.id == source.name:
            return Path(summary.path)

    _raise_preset_not_found(id_or_path, target, presets)


def validate_all_presets(
    directory: str | Path | None = None,
) -> dict[str, GraphValidationResult]:
    """Validate every preset in the directory, keyed by preset id."""
    results: dict[str, GraphValidationResult] = {}
    for path in _preset_paths(directory):
        graph = _load_graph(path)
        results[graph.id] = validate_graph(graph)
    return results


def _default_category(graph: WorkflowGraph) -> str:
    if graph.id == "review_only_audit":
        return "audit"
    if graph.id == "specialist_panel":
        return "panel"
    return "small_project" if graph.difficulty == "beginner" else "general"


def _providers_from_nodes(graph: WorkflowGraph) -> list[str]:
    providers = (node.config.get("provider") for node in graph.nodes)
    return list(dict.fromkeys(
        provider for provider in providers
        if isinstance(provider, str) and provider and provider != "host_native"
    ))


def _preset_paths(directory: str | Path | None = None) -> list[Path]:
    target = Path(directory) if directory is not None else presets_dir()
    resolved_target = target.resolve()
    return sorted(
        (
            path
            for path in target.glob(f"*{PRESET_SUFFIX}")
            if not path.is_symlink() and path.resolve().is_relative_to(resolved_target) and path.is_file()
        ),
        key=lambda path: path.name,
    )


def _is_explicit_path(source: Path) -> bool:
    """Return True when the caller supplied a directory component, not a bare name."""
    return source.is_absolute() or len(source.parts) > 1


def _raise_preset_not_found(
    id_or_path: str | Path,
    target: Path,
    presets: list[PresetSummary] | None = None,
) -> NoReturn:
    if presets is None:
        presets = list_presets(target)
    known_ids = ", ".join(summary.id for summary in presets) or "none"
    raise FileNotFoundError(
        f"Preset {str(id_or_path)!r} not found in {target}. Known preset ids: {known_ids}"
    )


def _load_graph(path: Path) -> WorkflowGraph:
    return WorkflowGraph.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _resolve_preset_models(graph: WorkflowGraph, models: Sequence[ModelCatalogEntry], *, shipped: bool) -> None:
    """Upgrade the nodes whose model has a newer listed model in its product line.

    Resolution delegates directly to ``latest_in_line`` for models present in ``models`` and for
    shipped representatives even after they leave ``models``. Out-of-catalog custom models,
    provider-prefixed specs, aliases (``opus@high``), and free-form values (``any``) are kept
    verbatim. A node already on its latest model keeps its config, including an effort the
    successor would normalize.
    """
    for node in graph.nodes:
        provider = node.config.get("provider")
        spec = node.config.get("model")
        if not isinstance(provider, str) or not isinstance(spec, str):
            continue
        spec_provider, model, effort = split_spec(spec)
        if spec_provider or not provider or not model:
            continue
        if not shipped and find_catalog_model(provider, model, models) is None:
            continue
        successor = latest_in_line(provider, model, models)
        if successor == model:
            continue
        normalized = normalize_spec(provider, successor, effort, models)
        node.config["model"] = join_spec("", normalized["model"], normalized["effort"], normalized["speed"])
