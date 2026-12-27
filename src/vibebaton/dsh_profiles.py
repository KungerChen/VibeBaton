"""Discover locally configured DeepSeek Harness (DSH) API providers and models."""

from __future__ import annotations

from collections import OrderedDict
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ._atomic_fs import atomic_replace, suppress_unlink

if TYPE_CHECKING:
    from .config import ProviderConfig

_EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORT_RANK = {name: idx for idx, name in enumerate(_EFFORT_ORDER)}

_DEFAULT_DISPLAY_NAMES: dict[str, str] = {
    "opencode-go": "OpenCode Go",
    "opencode": "OpenCode",
    "openai": "OpenAI",
    "deepseek-official": "DeepSeek",
}

_BUILTIN_DISPLAY_NAMES: dict[str, str] = {
    "dsh_account": "DeepSeek Harness · DeepSeek Account",
    "dsh_deepseek": "DeepSeek Harness · DeepSeek Official API",
    "dsh_opencode": "DeepSeek Harness · OpenCode Go",
}

_BUILTIN_DSH_ACCOUNT_MODELS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("deepseek-flash", "DeepSeek Flash", ("low", "high", "max")),
    ("deepseek-v4-pro", "DeepSeek V4 Pro", ("low", "high", "max")),
)

_BUILTIN_DSH_DEEPSEEK_MODELS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("deepseek-v4-pro", "DeepSeek V4 Pro", ("low", "high", "max")),
    ("deepseek-flash", "DeepSeek Flash", ("low", "high", "max")),
)

_PROFILE_PRIORITY = ("headless", "desktop", "web")
_BUILTIN_DSH_PATCH_BASENAME = "dsh-headless-opencode-go.patch.yml"
_BUILTIN_DSH_DEEPSEEK_PATCH_BASENAME = "dsh-headless-deepseek.patch.yml"

_DISCOVERY_LOCK = threading.Lock()
_DISCOVERY_CACHE_MAX = 32
_DISCOVERY_CACHE: OrderedDict[
    tuple[str, str, bool, tuple[tuple[str, int, int], ...]],
    list[DshLocalProvider],
] = OrderedDict()

_SECRET_KEY_RE = re.compile(r"^['\"]?(?:apiKey|api_key)['\"]?\s*:", re.IGNORECASE)
_HEADERS_KEY_RE = re.compile(r"^['\"]?headers['\"]?\s*:\s*(?:#.*)?$")
_AUTH_HEADER_KEY_RE = re.compile(
    r"^['\"]?(?:authorization|x-api-key|x-goog-api-key)['\"]?\s*:", re.IGNORECASE,
)


@dataclass(frozen=True)
class DshLocalModel:
    id: str
    name: str
    efforts: tuple[str, ...] = ()
    context_window: int | None = None


@dataclass(frozen=True)
class DshLocalProvider:
    dsh_provider_id: str
    vibe_provider_id: str
    display_name: str
    api_key_env: str | None
    models: tuple[DshLocalModel, ...]
    source_profile: str
    raw_provider_yaml: str
    is_builtin_dsh: bool = False


def resolve_dsh_home(dsh_home: Path | None = None) -> Path | None:
    """Resolve the DSH home directory, respecting test isolation env vars."""
    if dsh_home is not None:
        return dsh_home
    if "VIBEBATON_DSH_HOME" in os.environ:
        raw = os.environ["VIBEBATON_DSH_HOME"].strip()
        return Path(raw) if raw else None
    if "VIBEBATON_DSH_CREDENTIALS" in os.environ:
        cred = os.environ["VIBEBATON_DSH_CREDENTIALS"].strip()
        return Path(cred).parent if cred else None
    env_home = os.environ.get("DSH_HOME", "").strip()
    if env_home:
        return Path(env_home)
    try:
        return Path.home() / ".dsh"
    except RuntimeError:
        return None


def _credentials_file_path(dsh_home: Path | None = None) -> Path | None:
    if dsh_home is None:
        if "VIBEBATON_DSH_HOME" in os.environ:
            home = resolve_dsh_home()
            return (home / ".credentials.yaml") if home is not None else None
        override = os.environ.get("VIBEBATON_DSH_CREDENTIALS", "").strip()
        if override:
            return Path(override)
    home = resolve_dsh_home(dsh_home)
    return (home / ".credentials.yaml") if home is not None else None


def read_dsh_credential_records(dsh_home: Path | None = None) -> frozenset[str]:
    """Key names listed under ``records`` in DSH's credential file; never reads their values."""
    path = _credentials_file_path(dsh_home)
    if path is None:
        return frozenset()
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, RuntimeError):
        return frozenset()
    names: set[str] = set()
    records_indent: int | None = None
    child_indent: int | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if records_indent is not None and indent <= records_indent:
            records_indent = child_indent = None
        if records_indent is None:
            if indent == 0 and re.match(r"^records\s*:\s*(#.*)?$", line):
                records_indent = indent
            continue
        if child_indent is None:
            child_indent = indent
        if indent == child_indent and (match := re.match(r"^['\"]?([A-Za-z0-9_./\-]+)['\"]?\s*:", line)):
            names.add(match.group(1))
    return frozenset(names)


def dsh_profiles_revision(dsh_home: Path | None = None) -> tuple[tuple[str, int, int], ...]:
    """Return ``((profile_name, mtime_ns, size), ...)`` for ``profiles/*/cordis.patch.yml`` and ``.credentials.yaml``."""
    home = resolve_dsh_home(dsh_home)
    if home is None:
        return ()
    revision: list[tuple[str, int, int]] = []
    profiles_dir = home / "profiles"
    try:
        if profiles_dir.is_dir():
            for child in sorted(profiles_dir.iterdir(), key=lambda entry: entry.name):
                patch_path = child / "cordis.patch.yml"
                try:
                    if not child.is_dir() or not patch_path.is_file():
                        continue
                    stat = patch_path.stat()
                except OSError:
                    continue
                revision.append((child.name, stat.st_mtime_ns, stat.st_size))
    except OSError:
        pass
    cred_path = _credentials_file_path(dsh_home)
    if cred_path is not None:
        try:
            if cred_path.is_file():
                stat = cred_path.stat()
                revision.append(("__credentials__", stat.st_mtime_ns, stat.st_size))
        except OSError:
            pass
    return tuple(sorted(revision))


def _unquote_yaml_scalar(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        inner = text[1:-1]
        if text[0] == '"':
            return inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner.replace("''", "'")
    # Strip trailing inline comment only for unquoted values.
    text = re.sub(r"\s+#.*$", "", text).strip()
    if text.lower() in ("null", "~"):
        return ""
    return text


def _sort_efforts(values: list[str]) -> tuple[str, ...]:
    seen = dict.fromkeys(v.strip().lower() for v in values if isinstance(v, str))
    ordered = sorted((v for v in seen if v in _EFFORT_RANK), key=_EFFORT_RANK.__getitem__)
    return tuple(ordered)


def vibe_provider_id_for(dsh_provider_id: str, used: set[str] | None = None) -> str:
    """Map a DSH ``llm-pi-ai`` provider ID to a unique VibeBaton provider ID."""
    taken = used if used is not None else set()
    if dsh_provider_id == "opencode-go":
        base = "dsh_opencode"
    elif dsh_provider_id == "deepseek-official":
        base = "dsh_deepseek"
    elif dsh_provider_id == "opencode":
        base = "dsh_opencode_api"
    else:
        slug = re.sub(r"[^a-z0-9]+", "_", dsh_provider_id.lower()).strip("_") or "custom"
        base = f"dsh_{slug}"
        if base in ("dsh_opencode", "dsh_deepseek"):
            base = f"{base}_local"
    candidate = base
    suffix = 2
    while candidate in taken:
        candidate = f"{base}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


def format_dsh_provider_display_name(provider: DshLocalProvider) -> str:
    return f"DeepSeek Harness · {provider.display_name}"


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_ignored_line(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _parse_models_block(lines: list[str], models_indent: int) -> tuple[DshLocalModel, ...]:
    models: list[DshLocalModel] = []
    current_id: str | None = None
    current_name: str = ""
    current_efforts: list[str] = []
    current_context_window: int | None = None
    item_indent = -1
    efforts_indent: int | None = None
    pending_empty_item_indent: int | None = None

    def flush() -> None:
        nonlocal current_id, current_name, current_efforts, current_context_window
        if current_id:
            models.append(DshLocalModel(
                id=current_id,
                name=current_name or current_id,
                efforts=_sort_efforts(current_efforts),
                context_window=current_context_window,
            ))
        current_id = None
        current_name = ""
        current_efforts = []
        current_context_window = None

    for raw in lines:
        if _is_ignored_line(raw):
            continue
        indent = _indent_of(raw)
        stripped = raw.strip()
        if indent <= models_indent and not stripped.startswith("-"):
            break

        if efforts_indent is not None:
            if indent > efforts_indent and not stripped.startswith("-"):
                key = stripped.split(":", 1)[0].strip().strip("'\"")
                if key.lower() in _EFFORT_RANK:
                    current_efforts.append(key.lower())
                continue
            efforts_indent = None

        if pending_empty_item_indent is not None and indent > pending_empty_item_indent:
            id_match = re.match(r"^id\s*:\s*(.+?)\s*$", stripped)
            if id_match:
                current_id = _unquote_yaml_scalar(id_match.group(1))
                item_indent = pending_empty_item_indent
                pending_empty_item_indent = None
                continue
        pending_empty_item_indent = None

        dash_id = re.match(r"^-\s+id\s*:\s*(.+?)\s*$", stripped)
        if dash_id and indent >= models_indent:
            flush()
            current_id = _unquote_yaml_scalar(dash_id.group(1))
            item_indent = indent
            continue

        if stripped == "-" and indent >= models_indent:
            flush()
            pending_empty_item_indent = indent
            continue

        if current_id is None:
            continue

        if indent <= item_indent:
            flush()
            continue

        name_match = re.match(r"^name\s*:\s*(.+?)\s*$", stripped)
        if name_match and not current_name:
            current_name = _unquote_yaml_scalar(name_match.group(1))
            continue

        cw_match = re.match(r"^contextWindow\s*:\s*(\d+)\s*(?:#.*)?$", stripped)
        if cw_match and current_context_window is None:
            cw_val = int(cw_match.group(1))
            if cw_val > 0:
                current_context_window = cw_val
            continue

        if re.match(r"^reasoningEfforts\s*:\s*(?:#.*)?$", stripped):
            efforts_indent = indent

    flush()
    return tuple(models)


def _extract_provider_fields(
    dsh_provider_id: str, body_lines: list[str], *, source_profile: str, used_ids: set[str],
) -> DshLocalProvider:
    display_name = ""
    api_key_env: str | None = None
    models: tuple[DshLocalModel, ...] = ()

    non_empty = [line for line in body_lines if not _is_ignored_line(line)]
    base_indent = min((_indent_of(line) for line in non_empty), default=8)

    sanitized_lines: list[str] = []
    skip_until_indent: int | None = None
    headers_indent: int | None = None
    idx = 0
    while idx < len(body_lines):
        raw = body_lines[idx]
        if _is_ignored_line(raw):
            if skip_until_indent is None:
                sanitized_lines.append("")
            idx += 1
            continue
        indent = _indent_of(raw)
        stripped = raw.strip()
        if skip_until_indent is not None:
            if indent > skip_until_indent:
                idx += 1
                continue
            skip_until_indent = None
        if headers_indent is not None and indent <= headers_indent:
            headers_indent = None

        # Strip any literal apiKey/api_key (at any indent) and auth headers so overlays stay zero-secret.
        if _SECRET_KEY_RE.match(stripped) or (
            headers_indent is not None and indent > headers_indent and _AUTH_HEADER_KEY_RE.match(stripped)
        ):
            skip_until_indent = indent
            idx += 1
            continue

        if _HEADERS_KEY_RE.match(stripped):
            headers_indent = indent

        if indent == base_indent:
            dn_match = re.match(r"^displayName\s*:\s*(.+?)\s*$", stripped)
            if dn_match:
                display_name = _unquote_yaml_scalar(dn_match.group(1))
            ake_match = re.match(r"^apiKeyEnv\s*:\s*(.+?)\s*$", stripped)
            if ake_match:
                parsed_env = _unquote_yaml_scalar(ake_match.group(1))
                api_key_env = parsed_env or None
            if re.match(r"^models\s*:\s*(?:#.*)?$", stripped):
                models = _parse_models_block(body_lines[idx + 1:], indent)

        rel = raw[base_indent:] if len(raw) >= base_indent else raw.lstrip(" ")
        sanitized_lines.append(("        " + rel).rstrip())
        idx += 1

    while sanitized_lines and not sanitized_lines[0]:
        sanitized_lines.pop(0)
    while sanitized_lines and not sanitized_lines[-1]:
        sanitized_lines.pop()

    resolved_name = display_name or _DEFAULT_DISPLAY_NAMES.get(dsh_provider_id, dsh_provider_id)
    vibe_id = vibe_provider_id_for(dsh_provider_id, used_ids)
    return DshLocalProvider(
        dsh_provider_id=dsh_provider_id,
        vibe_provider_id=vibe_id,
        display_name=resolved_name,
        api_key_env=api_key_env,
        models=models,
        source_profile=source_profile,
        raw_provider_yaml="\n".join(sanitized_lines),
    )


def parse_dsh_cordis_patch(text: str, *, source_profile: str = "") -> list[DshLocalProvider]:
    """Parse ``llm-pi-ai`` provider blocks from a ``cordis.patch.yml`` string without PyYAML or JS eval."""
    lines = text.splitlines()
    results_by_id: dict[str, DshLocalProvider] = {}
    order: list[str] = []
    used_ids: set[str] = set()

    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        if _is_ignored_line(line):
            i += 1
            continue
        llm_match = re.match(r"^(\s*)-\s+id\s*:\s*['\"]?llm-pi-ai['\"]?\s*(?:#.*)?$", line)
        if not llm_match:
            i += 1
            continue

        entry_indent = len(llm_match.group(1))
        i += 1
        config_indent: int | None = None
        providers_indent: int | None = None
        provider_indent: int | None = None

        while i < n:
            cur = lines[i]
            if _is_ignored_line(cur):
                i += 1
                continue
            indent = _indent_of(cur)
            stripped = cur.strip()
            if indent <= entry_indent:
                break

            if config_indent is None:
                if indent > entry_indent and re.match(r"^config\s*:\s*(?:#.*)?$", stripped):
                    config_indent = indent
                i += 1
                continue

            if indent <= config_indent:
                config_indent = None
                providers_indent = None
                provider_indent = None
                continue

            if providers_indent is None:
                if indent > config_indent and re.match(r"^providers\s*:\s*(?:#.*)?$", stripped):
                    providers_indent = indent
                i += 1
                continue

            if indent <= providers_indent:
                providers_indent = None
                provider_indent = None
                continue

            if provider_indent is None:
                provider_indent = indent

            if indent == provider_indent:
                key_match = re.match(r"^['\"]?([A-Za-z0-9._-]+)['\"]?\s*:\s*(?:#.*)?$", stripped)
                if key_match:
                    prov_id = key_match.group(1)
                    body_start = i + 1
                    j = body_start
                    while j < n:
                        bline = lines[j]
                        if _is_ignored_line(bline):
                            j += 1
                            continue
                        if _indent_of(bline) <= provider_indent:
                            break
                        j += 1
                    parsed = _extract_provider_fields(
                        prov_id, lines[body_start:j], source_profile=source_profile, used_ids=used_ids,
                    )
                    if prov_id not in results_by_id:
                        order.append(prov_id)
                    results_by_id[prov_id] = parsed
                    i = j
                    continue
            i += 1

    return [results_by_id[pid] for pid in order]


def _builtin_account_provider() -> DshLocalProvider:
    return DshLocalProvider(
        dsh_provider_id="deepseek-account",
        vibe_provider_id="dsh_account",
        display_name="DeepSeek Account",
        api_key_env=None,
        models=tuple(
            DshLocalModel(id=mid, name=label, efforts=efforts)
            for mid, label, efforts in _BUILTIN_DSH_ACCOUNT_MODELS
        ),
        source_profile="builtin",
        raw_provider_yaml="",
        is_builtin_dsh=True,
    )


def _builtin_deepseek_provider() -> DshLocalProvider:
    return DshLocalProvider(
        dsh_provider_id="deepseek-official",
        vibe_provider_id="dsh_deepseek",
        display_name="DeepSeek Official API",
        api_key_env="DEEPSEEK_API_KEY",
        models=tuple(
            DshLocalModel(id=mid, name=label, efforts=efforts)
            for mid, label, efforts in _BUILTIN_DSH_DEEPSEEK_MODELS
        ),
        source_profile="builtin",
        raw_provider_yaml="",
        is_builtin_dsh=True,
    )


def discover_dsh_providers(dsh_home: Path | None = None) -> list[DshLocalProvider]:
    """Discover configured DSH ``llm-pi-ai`` and built-in DeepSeek providers across local profiles."""
    home = resolve_dsh_home(dsh_home)
    if home is None:
        return []
    rev = dsh_profiles_revision(dsh_home)
    profiles_dir = home / "profiles"
    try:
        has_profiles_dir = profiles_dir.is_dir()
    except OSError:
        has_profiles_dir = False
    if not rev and not has_profiles_dir:
        return []

    cache_key = (str(home), str(_credentials_file_path(dsh_home) or ""), has_profiles_dir, rev)
    with _DISCOVERY_LOCK:
        cached = _DISCOVERY_CACHE.get(cache_key)
        if cached is not None:
            _DISCOVERY_CACHE.move_to_end(cache_key)
            return list(cached)

    records = read_dsh_credential_records(dsh_home)
    has_account = "deepseek-account-platform/default" in records

    available_profiles = {name for name, _, _ in rev if name != "__credentials__"}
    ordered_profiles = [name for name in _PROFILE_PRIORITY if name in available_profiles]
    ordered_profiles.extend(
        name for name, _, _ in rev if name != "__credentials__" and name not in _PROFILE_PRIORITY
    )

    merged: dict[str, DshLocalProvider] = {}
    order: list[str] = []
    for profile_name in ordered_profiles:
        patch_path = profiles_dir / profile_name / "cordis.patch.yml"
        try:
            text = patch_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for prov in parse_dsh_cordis_patch(text, source_profile=profile_name):
            existing = merged.get(prov.dsh_provider_id)
            if existing is None:
                order.append(prov.dsh_provider_id)
                merged[prov.dsh_provider_id] = prov
            elif not existing.models and prov.models:
                merged[prov.dsh_provider_id] = prov

    final: list[DshLocalProvider] = []
    used_ids: set[str] = set()
    if has_account:
        used_ids.add("dsh_account")
        final.append(_builtin_account_provider())
    if has_profiles_dir and "deepseek-official" not in merged:
        used_ids.add("dsh_deepseek")
        final.append(_builtin_deepseek_provider())

    for pid in order:
        prov = merged[pid]
        if not prov.models:
            continue
        vibe_id = vibe_provider_id_for(prov.dsh_provider_id, used_ids)
        final.append(replace(prov, vibe_provider_id=vibe_id))

    with _DISCOVERY_LOCK:
        _DISCOVERY_CACHE[cache_key] = list(final)
        _DISCOVERY_CACHE.move_to_end(cache_key)
        while len(_DISCOVERY_CACHE) > _DISCOVERY_CACHE_MAX:
            _DISCOVERY_CACHE.popitem(last=False)
    return final


def get_discovered_dsh_provider(
    vibe_provider_id: str, dsh_home: Path | None = None,
) -> DshLocalProvider | None:
    for prov in discover_dsh_providers(dsh_home):
        if prov.vibe_provider_id == vibe_provider_id:
            return prov
    return None


def discovered_dsh_display_names(dsh_home: Path | None = None) -> dict[str, str]:
    names = dict(_BUILTIN_DISPLAY_NAMES)
    for prov in discover_dsh_providers(dsh_home):
        names[prov.vibe_provider_id] = format_dsh_provider_display_name(prov)
    return names


def _default_overlay_dir() -> Path:
    env_dir = os.environ.get("VIBEBATON_DSH_OVERLAY_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    from .studio_storage import data_dir

    return data_dir() / "cache" / "dsh-overlays"


def is_generated_overlay(path: str) -> bool:
    """Whether ``ensure_dsh_overlay_patch`` wrote ``path``. Such a patch reads VIBEBATON_MODEL, like the shipped ones."""
    return Path(path).parent == _default_overlay_dir()


def ensure_dsh_overlay_patch(
    provider: DshLocalProvider, cache_dir: Path | None = None,
) -> Path:
    """Write a zero-secret headless overlay patch for ``provider`` if changed and return its path."""
    target_dir = cache_dir if cache_dir is not None else _default_overlay_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    patch_path = target_dir / f"{provider.vibe_provider_id}.patch.yml"

    first_model_literal = json.dumps(provider.models[0].id)
    lines = [
        f"# Auto-generated zero-secret VibeBaton overlay for DeepSeek Harness ({provider.display_name}).",
        "# Re-enables local DSH credential lookup (`~/.dsh/.credentials.yaml`).",
        "- id: credentials",
        "  disabled: false",
    ]
    if provider.is_builtin_dsh:
        if provider.dsh_provider_id == "deepseek-account":
            lines.extend([
                "",
                "- id: authorization",
                "  disabled: false",
                "",
                "- id: deepseek-account",
                "  disabled: false",
            ])
    else:
        lines.extend([
            "",
            "- id: llm-pi-ai",
            "  config:",
            "    providers:",
            f"      {provider.dsh_provider_id}:",
        ])
        if provider.raw_provider_yaml:
            lines.append(provider.raw_provider_yaml)
    lines.extend([
        "",
        "- id: agent-default-model",
        "  config:",
        f"    provider: {provider.dsh_provider_id}",
        f"    model: !!js (process.env.VIBEBATON_MODEL || {first_model_literal}).split('@')[0]",
        "    reasoningEffort: !!js (process.env.VIBEBATON_MODEL || '').split('@')[1] || undefined",
        "",
    ])
    content = "\n".join(lines)
    try:
        existing = patch_path.read_text(encoding="utf-8")
    except OSError:
        existing = None
    if existing != content:
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=target_dir,
                prefix=f".{provider.vibe_provider_id}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(content)
                tmp.flush()
            atomic_replace(tmp_path, patch_path)
        finally:
            suppress_unlink(tmp_path)
    return patch_path


def merge_discovered_dsh_providers(
    providers: dict[str, ProviderConfig],
    *,
    dsh_home: Path | None = None,
    overlay_dir: Path | None = None,
) -> None:
    """Inject locally discovered DSH providers into ``providers`` and upgrade built-in ``dsh_opencode``."""
    from .config import ProviderConfig

    discovered = discover_dsh_providers(dsh_home)
    if not discovered:
        return

    for prov in discovered:
        overlay_path = ensure_dsh_overlay_patch(prov, cache_dir=overlay_dir)
        pid = prov.vibe_provider_id
        if pid in providers:
            if pid == "dsh_opencode":
                existing = providers[pid]
                if any(_BUILTIN_DSH_PATCH_BASENAME in token for token in existing.command):
                    providers[pid] = replace(
                        existing,
                        command=[
                            str(overlay_path) if _BUILTIN_DSH_PATCH_BASENAME in token else token
                            for token in existing.command
                        ],
                    )
            elif pid == "dsh_deepseek":
                existing = providers[pid]
                if any(_BUILTIN_DSH_DEEPSEEK_PATCH_BASENAME in token for token in existing.command):
                    providers[pid] = replace(
                        existing,
                        command=[
                            str(overlay_path) if _BUILTIN_DSH_DEEPSEEK_PATCH_BASENAME in token else token
                            for token in existing.command
                        ],
                    )
            continue

        providers[pid] = ProviderConfig(
            name=pid,
            type="cli",
            max_concurrency=4,
            cooldown_backoff_sec=[30, 120, 300],
            rate_limit_regex=r"(rate.?limit|429|quota|temporarily unavailable|overloaded)",
            command=[
                "dsh", "--profile", "headless", "--patch", str(overlay_path),
                "--json", "--permission-mode", "workspace-write", "--approval-policy", "never", "-",
            ],
            prompt_via="stdin",
            stall_timeout_sec=240,
            hard_timeout_sec=1200,
        )
