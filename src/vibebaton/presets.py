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

import copy
import json
import os
import stat
import threading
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
_MAX_PRESET_BYTES = 2 * 1024 * 1024
_PRESET_CACHE_LOCK = threading.Lock()
_PRESET_RAW_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_PRESET_CACHE_MAX = 64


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


def summarize_preset(graph: WorkflowGraph, path: Path) -> PresetSummary:
    """Build a ``PresetSummary`` from an already-loaded ``WorkflowGraph``."""
    return PresetSummary(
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


def list_preset_paths(directory: str | Path | None = None) -> list[Path]:
    """Return every safe ``*.baton.json`` preset path, sorted by filename."""
    return _preset_paths(directory)


def list_presets(directory: str | Path | None = None) -> list[PresetSummary]:
    """Summarize every ``*.baton.json`` preset, sorted by filename."""
    return [summarize_preset(_load_graph(path), path) for path in _preset_paths(directory)]


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True when ``path`` itself is a symlink, junction, or Windows reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_reparse_tag", 0))


def _relative_parts_under_directory(
    candidate_abs: Path, raw_dir: Path, resolved_dir: Path
) -> tuple[str, ...] | None:
    """Return unresolved path components of ``candidate_abs`` below ``directory``."""
    for base in (resolved_dir, raw_dir):
        if candidate_abs.is_relative_to(base):
            return candidate_abs.relative_to(base).parts

    resolved_norm = os.path.normcase(str(resolved_dir))
    raw_norm = os.path.normcase(str(raw_dir))
    parts: list[str] = []
    cur = candidate_abs
    while True:
        cur_norm = os.path.normcase(str(cur))
        if cur_norm in (resolved_norm, raw_norm):
            return tuple(reversed(parts))
        if (
            not _is_reparse_or_symlink(cur)
            and cur.exists()
            and os.path.normcase(str(cur.resolve())) == resolved_norm
        ):
            return tuple(reversed(parts))
        if cur.parent == cur:
            return None
        parts.append(cur.name)
        cur = cur.parent


def _validate_preset_in_directory(candidate: Path, directory: str | Path) -> Path:
    raw_dir = Path(directory).absolute()
    resolved_dir = Path(directory).resolve()
    if _is_reparse_or_symlink(candidate):
        raise ValueError(f"Preset path must not be a symlink: {candidate}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(resolved_dir):
        raise ValueError(f"Preset path {candidate} resolves outside {resolved_dir}")
    # Walk unresolved components below directory so intermediate symlinks/junctions are caught,
    # without false positives from symlinks or 8.3 short paths above resolved_dir.
    rel_parts = _relative_parts_under_directory(candidate.absolute(), raw_dir, resolved_dir)
    if rel_parts is None:
        raise ValueError(f"Preset path must not traverse symlinks: {candidate}")
    step = resolved_dir
    for part in rel_parts:
        if part == ".":
            continue
        if part == "..":
            step = step.parent
            if not step.is_relative_to(resolved_dir):
                raise ValueError(f"Preset path {candidate} traverses outside {resolved_dir}")
            continue
        step = step / part
        if _is_reparse_or_symlink(step) or (
            step.exists() and os.path.normcase(str(step.resolve())) != os.path.normcase(str(step))
        ):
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
        shipped_dir = RESOURCE_ROOT / "presets"
        if path.parent == shipped_dir and not _is_reparse_or_symlink(path):
            shipped = True
        else:
            shipped = path.resolve().parent == shipped_dir.resolve()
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
    paths: list[Path] = []
    try:
        with os.scandir(target) as entries:
            for entry in entries:
                if not entry.name.endswith(PRESET_SUFFIX):
                    continue
                path = Path(entry.path)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0):
                    continue
                if stat.S_ISREG(st.st_mode):
                    paths.append(path)
    except OSError:
        return []
    paths.sort(key=lambda path: path.name)
    return paths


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
    path_key = str(path)
    try:
        st = os.stat(path)
    except OSError:
        st = None
    if st is not None:
        if st.st_size > _MAX_PRESET_BYTES:
            raise ValueError(
                f"Preset file {path} exceeds maximum size of {_MAX_PRESET_BYTES} bytes ({st.st_size} bytes)"
            )
        cache_key = (path_key, st.st_mtime_ns, st.st_size)
        with _PRESET_CACHE_LOCK:
            cached = _PRESET_RAW_CACHE.get(cache_key)
        if cached is not None:
            return WorkflowGraph.from_dict(copy.deepcopy(cached))
    with path.open("rb") as handle:
        fst = os.fstat(handle.fileno())
        size = fst.st_size
        if size > _MAX_PRESET_BYTES:
            raise ValueError(
                f"Preset file {path} exceeds maximum size of {_MAX_PRESET_BYTES} bytes ({size} bytes)"
            )
        raw = handle.read(_MAX_PRESET_BYTES + 1)
    if len(raw) > _MAX_PRESET_BYTES:
        raise ValueError(
            f"Preset file {path} exceeds maximum size of {_MAX_PRESET_BYTES} bytes"
        )
    parsed = json.loads(raw.decode("utf-8"))
    if isinstance(parsed, dict):
        with _PRESET_CACHE_LOCK:
            if len(_PRESET_RAW_CACHE) >= _PRESET_CACHE_MAX:
                _PRESET_RAW_CACHE.pop(next(iter(_PRESET_RAW_CACHE)))
            _PRESET_RAW_CACHE[(path_key, fst.st_mtime_ns, size)] = parsed
        return WorkflowGraph.from_dict(copy.deepcopy(parsed))
    return WorkflowGraph.from_dict(parsed)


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
