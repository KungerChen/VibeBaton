"""Universal AI coding CLI driver registry: catalog loading, install allowlist, host scan contracts.

The bundled catalog lives in ``presets/cli_registry.json``. Its ``claude`` entry is the
canonical driver shape; every other driver copies it field for field.

Security invariant: every command in the registry is an argv list (never a shell string),
and install recipes must start with one of ``ALLOWED_INSTALL_PREFIXES``. Commands are only
ever taken from the trusted registry, never from client requests.
"""

from __future__ import annotations

import copy
import itertools
import json
import os
import re
import subprocess  # contract: scan/install/login run argv lists via subprocess (tests patch it here)
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, NotRequired, TypedDict

from vibebaton import RESOURCE_ROOT
from . import credentials, dsh_profiles
from .cli_runner import _is_bare_executable_name, resolve_cli_binary  # contract: binary discovery (tests patch it here)
from .config import BatonConfig, ProviderConfig

# A Studio, daemon or MCP process without a console would flash a terminal window for each child.
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}

REGISTRY_PATH = RESOURCE_ROOT / "presets" / "cli_registry.json"
SCHEMA_VERSION = 1

REQUIRED_DRIVER_IDS = ("claude", "codex", "dsh", "gemini", "opencode", "aider", "qwen", "copilot")
ALLOWED_INSTALL_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("npm",), ("npm.cmd",), ("pip",), ("pipx",), ("uv",), ("brew",), ("winget",), ("gh",),
)
DRIVER_TIERS = ("official", "community")
# Runtime prerequisite id -> candidate binaries probed with ``resolve_cli_binary`` (first hit wins).
PREREQ_BINARIES: dict[str, tuple[str, ...]] = {
    "node": ("node",),
    "python": ("python", "python3"),
    "git": ("git",),
}
# Characters that only mean something to a shell; argv tokens must never contain them.
_SHELL_METACHARS = frozenset(";&|`$<>\n\r")
_PROBE_TIMEOUT_SEC = 10.0
_ScanCacheKey = tuple[str, tuple[tuple[str, str | None], ...], frozenset[str], frozenset[str]]
# The last full scan: when it was taken, its result, and the ticket of the probe behind each driver's entry.
_SCAN_CACHE: dict[_ScanCacheKey, tuple[float, CliScanResult, dict[str, int]]] = {}
# Tickets number probes in start order. A running full scan may be cached only while it is listed here
# and if it saw the paths in its key; its Future is None when it was forced and must not be shared.
_SCAN_TICKETS = itertools.count(1)
_SCAN_FLIGHTS: dict[int, tuple[_ScanCacheKey, Future[CliScanResult] | None]] = {}
_SCAN_CACHE_LOCK = threading.Lock()  # Guards the three above; never held while probing or waiting.
_OUTPUT_TAIL_CHARS = 4000
# Output of a failed probe that looks like a sign-in problem (vs. a broken install).
_AUTH_ERROR_RE = re.compile(
    r"auth|log ?in|sign ?in|unauthori[sz]ed|credential|api[ _-]?key|token|\b40[13]\b", re.IGNORECASE
)

DriverTier = Literal["official", "community"]
ScanStatus = Literal["ready", "installed_unauthenticated", "missing", "prereq_missing"]
LineupSource = Literal["cli", "http", "mixed"]


class CliDriver(TypedDict):
    id: str
    name: str
    tier: DriverTier
    binary: str
    summary_en: str
    summary_zh: str
    prereq: list[str]
    install_cmd: list[str]
    login_cmd: list[str]
    official_url: str
    command_template: list[str]
    version_cmd: list[str]
    provider_ids: list[str]
    env_keys: list[str]
    # Optional argv whose exit code 0 means "authenticated". Absent/None: a successful
    # ``version_cmd`` is enough (local-config CLIs such as ``dsh`` need no env key).
    auth_check_cmd: NotRequired[list[str] | None]


class CliTag(TypedDict):
    id: str
    label_en: str
    label_zh: str
    summary_en: str
    summary_zh: str


class CliPrereq(TypedDict):
    id: str
    name: str
    url_en: str
    url_zh: str
    # Install argv per platform (``win32``, ``darwin``); a platform without one only gets the download link.
    install: NotRequired[dict[str, list[str]]]


class CliPrereqStatus(TypedDict):
    id: str
    present: bool
    install_cmd: list[str] | None
    can_install: bool


class CliRegistry(TypedDict):
    schema_version: int
    drivers: list[CliDriver]
    tags: list[CliTag]
    prereqs: list[CliPrereq]


class CliScanEntry(TypedDict):
    id: str
    status: ScanStatus
    binary_path: str | None
    version: str | None
    prereq_missing: list[str]
    reason_en: str
    reason_zh: str
    auth_verified: NotRequired[bool]  # Present on new scans. Older entries default to False.


class CliScanResult(TypedDict):
    drivers: list[CliScanEntry]
    http_api_keys_present: list[str]
    scanned_at: float


class RecommendedLineup(TypedDict):
    ready: bool
    roles: dict[str, str]
    source: LineupSource
    notes_en: str
    notes_zh: str


class CliInstallResult(TypedDict):
    id: str
    ok: bool
    command: list[str]
    returncode: int
    output: str


class CliLoginResult(TypedDict):
    id: str
    launched: bool
    command: list[str]
    message_en: str
    message_zh: str


_STR_FIELDS = ("id", "name", "tier", "binary", "summary_en", "summary_zh", "official_url")
_ARGV_FIELDS = ("install_cmd", "login_cmd", "command_template", "version_cmd")
_STR_LIST_FIELDS = ("prereq", "provider_ids", "env_keys")
_TAG_FIELDS = ("id", "label_en", "label_zh", "summary_en", "summary_zh")


def _is_argv(value: object) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(token, str) and token and not (_SHELL_METACHARS & set(token)) for token in value)
    )


def validate_install_recipe(argv: object) -> bool:
    """Return True only for a non-shell argv list starting with an allowlisted installer prefix."""
    if not _is_argv(argv):
        return False
    tokens = tuple(argv)  # type: ignore[arg-type]
    return any(
        len(tokens) > len(prefix) and tokens[: len(prefix)] == prefix
        for prefix in ALLOWED_INSTALL_PREFIXES
    )


def _validate_driver(raw: object, index: int) -> CliDriver:
    if not isinstance(raw, dict):
        raise ValueError(f"drivers[{index}] must be a JSON object")
    where = f"driver {raw.get('id', index)!r}"
    for name in _STR_FIELDS:
        if not isinstance(raw.get(name), str) or not raw[name].strip():
            raise ValueError(f"{where}: '{name}' must be a non-empty string")
    if raw["tier"] not in DRIVER_TIERS:
        raise ValueError(f"{where}: 'tier' must be one of {DRIVER_TIERS}")
    for name in _ARGV_FIELDS:
        if not _is_argv(raw.get(name)):
            raise ValueError(f"{where}: '{name}' must be a non-empty argv list of strings without shell syntax")
    for name in _STR_LIST_FIELDS:
        value = raw.get(name)
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            raise ValueError(f"{where}: '{name}' must be a list of non-empty strings")
    unknown_prereq = sorted(set(raw["prereq"]) - set(PREREQ_BINARIES))
    if unknown_prereq:
        raise ValueError(f"{where}: unknown prereq runtime(s) {unknown_prereq}")
    if not validate_install_recipe(raw["install_cmd"]):
        raise ValueError(f"{where}: 'install_cmd' must start with an allowlisted installer {ALLOWED_INSTALL_PREFIXES}")
    auth_check = raw.get("auth_check_cmd")
    if auth_check is not None and not _is_argv(auth_check):
        raise ValueError(f"{where}: 'auth_check_cmd' must be null or an argv list")
    return raw  # type: ignore[return-value]


_PREREQ_STR_FIELDS = ("id", "name", "url_en", "url_zh")
_PREREQ_PLATFORMS = ("win32", "darwin")


def _validate_prereq(raw: object, index: int) -> CliPrereq:
    if not isinstance(raw, dict):
        raise ValueError(f"prereqs[{index}] must be a JSON object")
    where = f"prereq {raw.get('id', index)!r}"
    for name in _PREREQ_STR_FIELDS:
        if not isinstance(raw.get(name), str) or not raw[name].strip():
            raise ValueError(f"{where}: '{name}' must be a non-empty string")
    if raw["id"] not in PREREQ_BINARIES:
        raise ValueError(f"{where}: unknown prereq runtime; expected one of {sorted(PREREQ_BINARIES)}")
    for name in ("url_en", "url_zh"):
        if not raw[name].startswith("https://"):
            raise ValueError(f"{where}: '{name}' must start with https://")
    install = raw.get("install", {})
    if not isinstance(install, dict):
        raise ValueError(f"{where}: 'install' must map platforms to argv lists")
    for platform, argv in install.items():
        if platform not in _PREREQ_PLATFORMS:
            raise ValueError(f"{where}: 'install' platform must be one of {_PREREQ_PLATFORMS}")
        if not validate_install_recipe(argv):
            raise ValueError(
                f"{where}: 'install.{platform}' must start with an allowlisted installer {ALLOWED_INSTALL_PREFIXES}"
            )
    return raw  # type: ignore[return-value]


def _validate_tag(raw: object, index: int) -> CliTag:
    if not isinstance(raw, dict) or not all(
        isinstance(raw.get(name), str) and raw[name].strip() for name in _TAG_FIELDS
    ):
        raise ValueError(f"tags[{index}] must be an object with non-empty string fields {_TAG_FIELDS}")
    return raw  # type: ignore[return-value]


def load_cli_registry(path: str | Path | None = None) -> CliRegistry:
    """Load and strictly validate the CLI driver registry; raise ``ValueError`` on malformed data."""
    source = Path(path) if path is not None else REGISTRY_PATH
    try:
        data: Any = json.loads(source.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid CLI registry JSON in {source}: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("CLI registry root must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"CLI registry 'schema_version' must be {SCHEMA_VERSION}")
    drivers, tags = data.get("drivers"), data.get("tags")
    if not isinstance(drivers, list) or not drivers:
        raise ValueError("CLI registry 'drivers' must be a non-empty list")
    if not isinstance(tags, list):
        raise ValueError("CLI registry 'tags' must be a list")
    validated = [_validate_driver(raw, index) for index, raw in enumerate(drivers)]
    ids = [driver["id"] for driver in validated]
    duplicates = sorted({driver_id for driver_id in ids if ids.count(driver_id) > 1})
    if duplicates:
        raise ValueError(f"Duplicate CLI driver id(s): {duplicates}")
    prereqs = data.get("prereqs", [])
    if not isinstance(prereqs, list):
        raise ValueError("CLI registry 'prereqs' must be a list")
    validated_prereqs = [_validate_prereq(raw, index) for index, raw in enumerate(prereqs)]
    prereq_ids = [prereq["id"] for prereq in validated_prereqs]
    if len(set(prereq_ids)) != len(prereq_ids):
        raise ValueError("Duplicate CLI prereq id(s)")
    return {
        "schema_version": SCHEMA_VERSION,
        "drivers": validated,
        "tags": [_validate_tag(raw, index) for index, raw in enumerate(tags)],
        "prereqs": validated_prereqs,
    }


def _find_driver(cli_id: str, registry: CliRegistry | None) -> CliDriver:
    """Return the trusted registry entry for ``cli_id`` or raise ``KeyError``."""
    for driver in (registry or load_cli_registry())["drivers"]:
        if driver["id"] == cli_id:
            return driver
    raise KeyError(f"Unknown CLI driver: {cli_id!r}")


def _probe(
    binary_path: str, argv: list[str], *, extra_env: Mapping[str, str] | None = None,
) -> tuple[int | None, str]:
    """Run ``[binary_path, *argv[1:]]``; return (returncode or None if it could not run, stdout+stderr)."""
    try:
        result = subprocess.run(
            [binary_path, *argv[1:]],
            env={**os.environ, **extra_env} if extra_env else None,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT_SEC,
            check=False,
            **_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return None, "timed out"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    return result.returncode, f"{result.stdout or ''}\n{result.stderr or ''}"


def _scan_entry(
    driver: CliDriver, keys_present: set[str], prereq_cache: Mapping[str, bool], credentials_path: Path | None,
) -> CliScanEntry:
    def entry(status: ScanStatus, reason_en: str, reason_zh: str, **extra: Any) -> CliScanEntry:
        return {  # type: ignore[typeddict-item]
            "id": driver["id"], "status": status, "binary_path": None, "version": None,
            "prereq_missing": [], "reason_en": reason_en, "reason_zh": reason_zh,
            "auth_verified": False, **extra,
        }

    name = driver["name"]
    prereq_missing = [prereq for prereq in driver["prereq"] if not prereq_cache[prereq]]

    binary_path = resolve_cli_binary(driver["binary"])
    if binary_path is None:
        if prereq_missing:
            needed = ", ".join(prereq_missing)
            return entry(
                "prereq_missing",
                f"{name} needs {needed} installed first.",
                f"{name} 需要先安装 {needed}。",
                prereq_missing=prereq_missing,
            )
        return entry("missing", f"{name} is not installed.", f"{name} 尚未安装。")

    extra_env = {}
    if driver["id"] == "claude":
        try:
            extra_env = credentials.optional_env_for_provider("claude_sub", credentials_path)
        except (OSError, ValueError):
            # Account sign-in can still work when the optional local token cannot be read.
            pass
    code, output = _probe(binary_path, driver["version_cmd"], extra_env=extra_env)
    version_ok = code == 0
    version = next((line.strip() for line in output.splitlines() if line.strip()), None) if version_ok else None
    found = {"binary_path": binary_path, "version": version, "prereq_missing": prereq_missing}

    auth_check = driver.get("auth_check_cmd")
    if auth_check:
        # An explicit auth check is authoritative: an env key alone does not log the CLI in.
        auth_code, auth_output = _probe(binary_path, auth_check, extra_env=extra_env)
        authenticated, failure_output = auth_code == 0, auth_output
    else:
        # Local-config CLIs (e.g. dsh): a clean version run means usable even without env keys.
        authenticated = version_ok or bool(keys_present & set(driver["env_keys"]))
        failure_output = output
    if authenticated:
        return entry(
            "ready", f"{name} is installed and ready.", f"{name} 已安装并可用。",
            auth_verified=bool(auth_check), **found,
        )
    login = " ".join(driver["login_cmd"])
    why_en, why_zh = f"its check failed. Try `{login}` or reinstall it.", f"自检失败，请尝试 `{login}` 或重新安装。"
    if _AUTH_ERROR_RE.search(failure_output):
        why_en, why_zh = f"not signed in. Run `{login}`.", f"未登录，请运行 `{login}`。"
    return entry("installed_unauthenticated", f"{name} is installed but {why_en}", f"{name} 已安装但{why_zh}", **found)


def invalidate_scan_cache() -> None:
    """Forget the last scan and any still running, e.g. after installing a CLI or starting a sign-in."""
    with _SCAN_CACHE_LOCK:
        _SCAN_CACHE.clear()
        _SCAN_FLIGHTS.clear()


def _scan_keys(
    drivers: list[CliDriver], cfg: BatonConfig | None, credentials_path: Path | None,
) -> tuple[set[str], set[str]]:
    http_keys = {
        provider.api_key_env
        for provider in (cfg.providers.values() if cfg is not None else ())
        if provider.type == "http" and provider.api_key_env
    } | set(credentials.SUPPORTED_KEYS)
    all_keys = tuple(sorted(http_keys | {key for driver in drivers for key in driver["env_keys"]}))
    return http_keys, set(credentials.list_present_provider_keys(all_keys, credentials_path))


def _probe_drivers(
    drivers: list[CliDriver], http_keys: set[str], keys_present: set[str], credentials_path: Path | None,
) -> CliScanResult:
    prereqs = dict.fromkeys(prereq for driver in drivers for prereq in driver["prereq"])
    prereq_cache = {
        prereq: any(resolve_cli_binary(binary) for binary in PREREQ_BINARIES[prereq]) for prereq in prereqs
    }
    # Each probe waits on its own subprocess, so the drivers are checked in parallel.
    with ThreadPoolExecutor(max_workers=max(1, len(drivers))) as pool:
        entries = list(pool.map(lambda driver: _scan_entry(driver, keys_present, prereq_cache, credentials_path),
                                drivers))
    return {
        "drivers": entries,
        "http_api_keys_present": sorted(keys_present & http_keys),
        "scanned_at": time.time(),
    }


def _strip_windows_extended_prefix(text: str) -> str:
    if text[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _normalize_credentials_path(path: Path | str | None) -> str:
    if path is None:
        return ""
    text = _strip_windows_extended_prefix(str(path))
    if not text:
        return ""
    try:
        resolved = str(Path(text).resolve())
    except OSError:
        resolved = text
    return os.path.normcase(_strip_windows_extended_prefix(resolved))


def scan_host_clis(
    repo_path: Path,
    cfg: BatonConfig | None = None,
    credentials_path: Path | None = None,
    *,
    registry: CliRegistry | None = None,
    max_age_sec: float = 0.0,
) -> CliScanResult:
    """Scan this host for every registry driver (one ``CliScanEntry`` per driver, registry order).

    ``max_age_sec`` > 0 returns the last scan when it is that recent and was taken with the same
    drivers and present keys (``scanned_at`` then reports when it was taken); 0 always rescans.
    Concurrent callers that miss the cache with the same key share one probe, including its exception.

    Contract (all subprocess calls are argv lists with ``shell=False`` and a short timeout):
    - Binary discovery uses ``resolve_cli_binary(driver["binary"])``.
    - Binary missing: ``"prereq_missing"`` when any ``prereq`` id has no binary in
      ``PREREQ_BINARIES`` resolvable (listed in ``prereq_missing``), else ``"missing"``.
    - Binary found: run ``version_cmd`` via ``subprocess.run``; ``version`` is the first
      non-empty stdout line (None on failure). Then authentication:
      ``auth_check_cmd`` present -> exit code 0 means authenticated; otherwise any
      ``env_keys`` set counts; with no ``auth_check_cmd`` a successful ``version_cmd`` is
      enough (fixes the ``dsh`` false negative when its local profile works without
      ``OPENCODE_API_KEY``). Authenticated -> ``"ready"``, else ``"installed_unauthenticated"``.
      ``auth_verified`` records a successful explicit authentication check.
    - ``http_api_keys_present``: sorted names of API-key env vars that are set (environment or
      ``credentials_path`` local file) among ``credentials.SUPPORTED_KEYS`` and the
      ``api_key_env`` of ``cfg``'s HTTP providers. Values are never returned.
    - ``reason_en`` is pure English, ``reason_zh`` contains Chinese; ``scanned_at`` is ``time.time()``.
    """
    drivers = (registry or load_cli_registry())["drivers"]
    http_keys, keys_present = _scan_keys(drivers, cfg, credentials_path)
    # Reuse a recent scan only for the same credentials file, the same resolved binaries and the same
    # present keys: installing, removing or moving a CLI, or saving a key, changes the key.
    cache_key = (
        _normalize_credentials_path(credentials_path),
        tuple((driver["id"], resolve_cli_binary(driver["binary"])) for driver in drivers),
        frozenset(keys_present), frozenset(http_keys),
    )
    future: Future[CliScanResult] = Future()
    joined = None
    with _SCAN_CACHE_LOCK:
        running = {ticket: shared for ticket, (key, shared) in _SCAN_FLIGHTS.items() if key == cache_key}
        if max_age_sec > 0:
            cached = _SCAN_CACHE.get(cache_key)
            if cached is not None and time.monotonic() - cached[0] <= max_age_sec:
                return copy.deepcopy(cached[1])
            joined = next((shared for shared in running.values() if shared is not None), None)
        else:
            for superseded in running:
                del _SCAN_FLIGHTS[superseded]
        if joined is None:
            ticket = next(_SCAN_TICKETS)
            _SCAN_FLIGHTS[ticket] = (cache_key, future if max_age_sec > 0 else None)
    if joined is not None:
        return copy.deepcopy(joined.result())
    try:
        snapshot = _probe_drivers(drivers, http_keys, keys_present, credentials_path)
        observed = tuple((entry["id"], entry["binary_path"]) for entry in snapshot["drivers"])
        with _SCAN_CACHE_LOCK:
            newest = max((started for entry in _SCAN_CACHE.values() for started in entry[2].values()), default=0)
            if _SCAN_FLIGHTS.pop(ticket, None) and ticket > newest and observed == cache_key[1]:
                _SCAN_CACHE.clear()
                _SCAN_CACHE[cache_key] = (time.monotonic(), snapshot, {driver["id"]: ticket for driver in drivers})
    except BaseException as exc:
        with _SCAN_CACHE_LOCK:
            _SCAN_FLIGHTS.pop(ticket, None)  # Before waking the waiters, so that a retry probes again.
        future.set_exception(exc)
        raise
    future.set_result(snapshot)
    return copy.deepcopy(snapshot)


def rescan_drivers(
    driver_ids: Iterable[str],
    repo_path: Path | None = None,
    cfg: BatonConfig | None = None,
    credentials_path: Path | None = None,
    *,
    registry: CliRegistry | None = None,
) -> CliScanResult:
    """Return fresh entries for the requested drivers, in registry order.

    Probes bypass cache reads (the equivalent of ``max_age_sec=0``). Refresh
    matching entries in the full host cache for the same credentials and key
    set. The cache age still describes the unprobed drivers. Full scans already
    running for them are no longer cached or shared. Unknown IDs are ignored.
    ``repo_path`` follows the full-scan signature for launch callers.
    """
    requested = set(driver_ids)
    drivers = (registry or load_cli_registry())["drivers"]
    http_keys, keys_present = _scan_keys(drivers, cfg, credentials_path)
    selected = [driver for driver in drivers if driver["id"] in requested]
    scope = (_normalize_credentials_path(credentials_path), keys_present, http_keys)
    with _SCAN_CACHE_LOCK:
        ticket = next(_SCAN_TICKETS)
        for started, (key, _) in list(_SCAN_FLIGHTS.items()):
            if selected and (key[0], *key[2:]) == scope:
                del _SCAN_FLIGHTS[started]
    result = _probe_drivers(selected, http_keys, keys_present, credentials_path)
    with _SCAN_CACHE_LOCK:
        key = next((key for key in _SCAN_CACHE if (key[0], *key[2:]) == scope), None)
        if key is None:
            return result
        cached_at, cached, tickets = _SCAN_CACHE.pop(key)
        # An entry whose probe started after ours is newer, so it stays.
        refreshed = {entry["id"]: entry for entry in result["drivers"] if ticket > tickets.get(entry["id"], ticket)}
        entries = [refreshed.get(entry["id"], entry) for entry in cached["drivers"]]
        binaries = {**dict(key[1]), **{driver_id: entry["binary_path"] for driver_id, entry in refreshed.items()}}
        _SCAN_CACHE[(key[0], tuple(binaries.items()), *key[2:])] = (
            cached_at, copy.deepcopy({**cached, "drivers": entries}), {**tickets, **dict.fromkeys(refreshed, ticket)},
        )
    return result


def run_cli_install(
    cli_id: str,
    confirmed: bool = False,
    *,
    registry: CliRegistry | None = None,
    timeout_sec: float = 900.0,
) -> CliInstallResult:
    """Run the registry's ``install_cmd`` for ``cli_id`` after explicit user confirmation.

    Contract:
    - ``confirmed`` false -> ``PermissionError``; unknown ``cli_id`` -> ``KeyError``.
    - The argv comes ONLY from the trusted registry and must pass ``validate_install_recipe``
      (else ``ValueError``). ``argv[0]`` is replaced by ``resolve_cli_binary(argv[0])`` when it
      resolves (e.g. ``npm`` -> ``npm.cmd`` on Windows); ``argv[1:]`` is passed unchanged to
      ``subprocess.run(..., shell=False, capture_output=True, text=True, timeout=timeout_sec)``.
    - Returns ``command`` = the registry ``install_cmd``, ``ok`` = returncode == 0, and
      ``output`` = combined stdout/stderr tail (at most 4000 characters).
    """
    if confirmed is not True:
        raise PermissionError("Installing a CLI requires explicit user confirmation.")
    invalidate_scan_cache()  # The host is about to change; the next scan must look again.
    driver = _find_driver(cli_id, registry)
    recipe = driver["install_cmd"]
    if not validate_install_recipe(recipe):
        raise ValueError(f"Install recipe for {cli_id!r} is not on the installer allowlist.")
    return _run_install_recipe(cli_id, recipe, timeout_sec)


def _run_install_recipe(item_id: str, recipe: list[str], timeout_sec: float) -> CliInstallResult:
    """Run a validated registry install argv (no shell, no window) and report its output tail."""
    try:
        installer = resolve_cli_binary(recipe[0])
        if installer is None:
            if os.name == "nt" and _is_bare_executable_name(recipe[0]):
                raise FileNotFoundError(f"Installer executable not found on PATH: {recipe[0]}")
            installer = "npm.cmd" if sys.platform == "win32" and recipe[0] == "npm" else recipe[0]
        argv = [installer, *recipe[1:]]
        result = subprocess.run(
            argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_sec, check=False, **_NO_WINDOW,
        )
        returncode, output = result.returncode, f"{result.stdout or ''}{result.stderr or ''}"
    except subprocess.TimeoutExpired:
        returncode, output = -1, f"Install timed out after {timeout_sec:g}s."
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        returncode, output = -1, f"Installer could not start: {exc}"
    if returncode == 0:
        # A new runtime or CLI may have added a PATH directory this process has not seen yet.
        refresh_windows_path()
        invalidate_scan_cache()
    return {
        "id": item_id,
        "ok": returncode == 0,
        "command": list(recipe),
        "returncode": returncode,
        "output": output[-_OUTPUT_TAIL_CHARS:],
    }


class PrereqInstallUnavailable(Exception):
    """The registered prerequisite has no install command for this platform."""


def _find_prereq(prereq_id: str, registry: CliRegistry | None) -> CliPrereq:
    """Return the trusted registry prerequisite for ``prereq_id`` or raise ``KeyError``."""
    for prereq in (registry or load_cli_registry())["prereqs"]:
        if prereq["id"] == prereq_id:
            return prereq
    raise KeyError(f"Unknown CLI prereq: {prereq_id!r}")


def prereq_install_cmd(prereq: CliPrereq) -> list[str] | None:
    """The registry install argv for this server's platform, or None."""
    recipe = prereq.get("install", {}).get(sys.platform)
    return list(recipe) if recipe else None


def prereq_status(registry: CliRegistry | None = None) -> list[CliPrereqStatus]:
    """Each registered prerequisite: present on this host, its install argv here, and whether its installer exists."""
    statuses: list[CliPrereqStatus] = []
    for prereq in (registry or load_cli_registry())["prereqs"]:
        install_cmd = prereq_install_cmd(prereq)
        statuses.append({
            "id": prereq["id"],
            "present": any(resolve_cli_binary(binary) for binary in PREREQ_BINARIES[prereq["id"]]),
            "install_cmd": install_cmd,
            "can_install": bool(install_cmd) and resolve_cli_binary(install_cmd[0]) is not None,
        })
    return statuses


def run_prereq_install(
    prereq_id: str,
    confirmed: bool = False,
    *,
    registry: CliRegistry | None = None,
    timeout_sec: float = 900.0,
) -> CliInstallResult:
    """Run the registry's install argv for a prerequisite on this platform, like ``run_cli_install``.

    ``confirmed`` false -> ``PermissionError``; unknown ``prereq_id`` -> ``KeyError``; no install
    command for this platform -> ``PrereqInstallUnavailable`` (nothing runs).
    """
    if confirmed is not True:
        raise PermissionError("Installing a prerequisite requires explicit user confirmation.")
    recipe = prereq_install_cmd(_find_prereq(prereq_id, registry))
    if recipe is None:
        raise PrereqInstallUnavailable(f"No install command for {prereq_id!r} on this platform.")
    if not validate_install_recipe(recipe):
        raise ValueError(f"Install recipe for {prereq_id!r} is not on the installer allowlist.")
    invalidate_scan_cache()
    return _run_install_recipe(prereq_id, recipe, timeout_sec)


def _path_key(directory: str) -> str:
    return directory.rstrip("\\/").casefold()


def refresh_windows_path() -> list[str]:
    """On Windows, append the registry's system and user ``Path`` directories this process lacks.

    Variables are expanded with ``winreg.ExpandEnvironmentStrings``; existing entries and their order
    never change, and entries compare case-insensitively without trailing slashes. Returns the added
    directories. Other platforms do nothing.
    """
    if sys.platform != "win32":
        return []
    import winreg

    sources = (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    )
    current = os.environ.get("PATH", "")
    seen = {_path_key(entry) for entry in current.split(";") if entry.strip()}
    added: list[str] = []
    for root, subkey in sources:
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        if not isinstance(value, str):
            continue
        for entry in winreg.ExpandEnvironmentStrings(value).split(";"):
            entry = entry.strip()
            if entry and _path_key(entry) not in seen:
                seen.add(_path_key(entry))
                added.append(entry)
    if added:
        os.environ["PATH"] = ";".join([current.rstrip(";"), *added] if current.strip(";") else added)
    return added


def launch_cli_login(cli_id: str, *, registry: CliRegistry | None = None) -> CliLoginResult:
    """Launch the driver's official interactive ``login_cmd`` without waiting for it.

    Contract:
    - Unknown ``cli_id`` -> ``KeyError``; binary not resolvable -> ``FileNotFoundError``.
    - Starts ``subprocess.Popen`` with ``[resolved_binary, *login_cmd[1:]]``, ``shell=False``
      (a new console window on Windows). Never types passwords or solves CAPTCHAs.
    - Returns ``launched=True``, ``command`` = the registry ``login_cmd`` and bilingual guidance.
    """
    driver = _find_driver(cli_id, registry)
    invalidate_scan_cache()  # A sign-in changes readiness; the next scan must look again.
    login = driver["login_cmd"]
    binary_path = resolve_cli_binary(login[0])
    if binary_path is None:
        raise FileNotFoundError(f"{driver['name']} is not installed; install it before logging in.")
    if sys.platform == "win32":
        options: dict[str, Any] = {"creationflags": subprocess.CREATE_NEW_CONSOLE}
    else:
        options = {"start_new_session": True}
    # Fire and forget: the user completes the official sign-in themselves; we never wait or type.
    subprocess.Popen([binary_path, *login[1:]], shell=False, **options)
    url = driver["official_url"]
    return {
        "id": cli_id,
        "launched": True,
        "command": list(login),
        "message_en": f"Started `{' '.join(login)}`. Finish signing in to {driver['name']} in the new window, then rescan. Help: {url}",
        "message_zh": f"已启动 `{' '.join(login)}`。请在新窗口中完成 {driver['name']} 登录，然后重新扫描。帮助：{url}",
    }


def drivers_by_id(registry: CliRegistry | None = None) -> dict[str, CliDriver]:
    source = load_cli_registry() if registry is None else registry
    return {driver["id"]: driver for driver in source["drivers"]}


def _driver_provider_ids(driver: CliDriver, discovered: dsh_profiles.DshProviders | None = None) -> list[str]:
    ids = list(driver["provider_ids"])
    if driver["id"] == "dsh":
        extra = (p.vibe_provider_id for p in dsh_profiles.discover_dsh_providers()) if discovered is None else discovered
        ids.extend(pid for pid in extra if pid not in ids)
    return ids


def lineup_ready_providers(
    scan_result: CliScanResult, cfg: BatonConfig, dsh_refs: Iterable[str] | None = None, *,
    drivers: Mapping[str, CliDriver] | None = None, discovered: dsh_profiles.DshProviders | None = None,
) -> list[str]:
    """Providers a lineup may use: ready CLIs that really run (registry/scan order), then HTTP providers
    whose key is present. ``dsh_refs`` defaults to the key names in DSH's credential file.

    Only None triggers a lookup. Empty driver and DSH mappings are valid snapshots."""
    snapshot = () if discovered is None else (discovered,)
    refs = frozenset(credentials.read_dsh_credential_refs() if dsh_refs is None else dsh_refs)
    drivers = drivers_by_id() if drivers is None else drivers
    keys = set(scan_result["http_api_keys_present"])
    ready: list[str] = []
    for entry in scan_result["drivers"]:
        if entry["id"] in drivers and entry["status"] == "ready":
            driver = drivers[entry["id"]]
            ready += [
                pid for pid in _driver_provider_ids(driver, *snapshot)
                if pid in cfg.providers and _provider_runnable(cfg.providers[pid], driver, keys, refs, discovered)
            ]
    ready += [
        name for name, provider in cfg.providers.items()
        if provider.type == "http" and provider.api_key_env in keys
    ]
    return list(dict.fromkeys(ready))


def driver_keys_needed(
    scan_result: CliScanResult, cfg: BatonConfig, dsh_refs: Iterable[str] | None = None, *,
    drivers: Mapping[str, CliDriver] | None = None, discovered: dsh_profiles.DshProviders | None = None,
) -> dict[str, list[str]]:
    """``{driver id: key names}`` for each ready tool whose configured providers all lack their keys.

    Only providers listed for the tool and matching its binary count; the keys follow the tool's
    ``provider_ids`` order and any one of them is enough. Every other tool maps to ``[]``.
    """
    refs = frozenset(credentials.read_dsh_credential_refs() if dsh_refs is None else dsh_refs)
    drivers = drivers_by_id() if drivers is None else drivers
    keys = set(scan_result["http_api_keys_present"])
    snapshot = () if discovered is None else (discovered,)
    needed: dict[str, list[str]] = {entry["id"]: [] for entry in scan_result["drivers"]}
    for entry in scan_result["drivers"]:
        driver = drivers.get(entry["id"])
        matched = [
            pid for pid in (_driver_provider_ids(driver, *snapshot) if driver else ())
            if pid in cfg.providers and _matches_driver(cfg.providers[pid], driver)
        ] if entry["status"] == "ready" else []
        if matched and not any(
            credentials.provider_keys_ready(pid, keys, refs, cfg.providers[pid].env, discovered) for pid in matched
        ):
            needed[entry["id"]] = list(dict.fromkeys(
                key for pid in matched for key in (credentials.provider_required_keys(pid, discovered) or ())
            ))
    return needed


def build_recommended_lineup(
    scan_result: CliScanResult, cfg: BatonConfig, dsh_refs: Iterable[str] | None = None, *,
    drivers: Mapping[str, CliDriver] | None = None, discovered: dsh_profiles.DshProviders | None = None,
    ready: list[str] | None = None, keys_needed: Mapping[str, list[str]] | None = None,
) -> RecommendedLineup:
    """Synthesize a runnable role->provider_id lineup from what is ready on this host.

    Contract:
    - ``roles`` covers every role name in ``cfg.roles``; each value is a provider id present in
      ``cfg.providers``. Keep a role's configured provider when it is backed by a ``"ready"``
      driver (via ``provider_ids``) or a present HTTP key; otherwise substitute the best ready one.
    - A ready driver only backs a provider that can really run: an ``http`` provider needs its
      ``api_key_env`` present, a CLI provider's command must invoke that driver's own binary.
    - A single ready CLI (or a single HTTP provider whose ``api_key_env`` is present) is enough:
      ``ready=True`` and every role maps to that provider.
    - ``source`` is ``"cli"`` / ``"http"`` / ``"mixed"`` depending on the chosen providers.
    - Nothing ready: ``ready=False``, ``roles={}``, ``source="cli"`` and notes explaining the
      next step (install or log in to one CLI, or add one API key).
    - Supply ready and keys_needed to reuse the results from the same scan.
    """
    drivers = drivers_by_id() if drivers is None else drivers
    entries = [entry for entry in scan_result["drivers"] if entry["id"] in drivers]
    refs = frozenset(credentials.read_dsh_credential_refs() if dsh_refs is None else dsh_refs)

    # Ready providers in preference order: ready CLIs (registry/scan order) first, then HTTP keys.
    if ready is None:
        ready = lineup_ready_providers(scan_result, cfg, refs, drivers=drivers, discovered=discovered)

    if not ready:
        if keys_needed is None:
            keys_needed = driver_keys_needed(scan_result, cfg, refs, drivers=drivers, discovered=discovered)
        notes_en, notes_zh = _next_step_notes(
            entries, drivers, cfg, keys_needed, scan_result["http_api_keys_present"], discovered,
        )
        return {"ready": False, "roles": {}, "source": "cli", "notes_en": notes_en, "notes_zh": notes_zh}

    roles = {
        name: next(
            (p for p in (role.provider, *(fb.provider for fb in role.fallback)) if p in ready),
            ready[0],
        )
        for name, role in cfg.roles.items()
    }
    kinds = {"http" if cfg.providers[pid].type == "http" else "cli" for pid in roles.values()}
    source: LineupSource = kinds.pop() if len(kinds) == 1 else "mixed"  # type: ignore[assignment]
    chosen = ", ".join(sorted(set(roles.values())))
    return {
        "ready": True,
        "roles": roles,
        "source": source,
        "notes_en": f"Every role is covered by ready providers: {chosen}.",
        "notes_zh": f"所有角色均已分配到可用的服务商：{chosen}。",
    }


def lineup_model_overrides(role_providers: Mapping[str, str], cfg: BatonConfig) -> dict[str, str]:
    """Turn a lineup's role->provider map into ``resolve_role`` overrides of the form ``provider:model``.

    Roles that keep their configured provider need no override. A role moved to another provider
    takes a model already configured for that provider: the role's own fallback first, then any
    other role's primary or fallback target. Raises ``ValueError`` for an unknown role/provider or
    a provider with no configured model.
    """
    overrides: dict[str, str] = {}
    for role_name, provider_id in role_providers.items():
        role = cfg.roles.get(role_name)
        if role is None:
            raise ValueError(f"role_providers names unknown role {role_name!r}")
        if provider_id not in cfg.providers:
            raise ValueError(f"role_providers names unknown provider {provider_id!r} for role {role_name!r}")
        if provider_id == role.provider:
            continue
        candidates = [
            *role.fallback,
            *cfg.roles.values(),
            *(target for other in cfg.roles.values() for target in other.fallback),
            *(cfg.panel.members if cfg.panel else ()),
        ]
        model = next((c.model for c in candidates if c.provider == provider_id and c.model.strip()), None)
        if model is None:
            raise ValueError(
                f"No model is configured for provider {provider_id!r}; set one in baton.toml for role {role_name!r}"
            )
        overrides[role_name] = f"{provider_id}:{model}"
    return overrides


def _provider_runnable(
    provider: ProviderConfig, driver: CliDriver, keys: set[str], dsh_refs: Iterable[str] = (),
    discovered: dsh_profiles.DshProviders | None = None,
) -> bool:
    """A ready driver backs a provider only if that provider really runs: HTTP needs its key, CLI needs this
    binary and its required keys in place (``credentials.provider_keys_ready``)."""
    if provider.type == "http":
        return provider.api_key_env in keys
    return _matches_driver(provider, driver) and credentials.provider_keys_ready(
        provider.name, keys, frozenset(dsh_refs), provider.env, discovered,
    )


def _matches_driver(provider: ProviderConfig, driver: CliDriver) -> bool:
    if not provider.command:
        return False
    executable = provider.command[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        executable = executable.removesuffix(suffix)
    return executable == driver["binary"].lower()


def _next_step_notes(
    entries: list[CliScanEntry], drivers: Mapping[str, CliDriver], cfg: BatonConfig,
    keys_needed: Mapping[str, list[str]] | None = None, keys_present: Iterable[str] = (),
    discovered: dsh_profiles.DshProviders | None = None,
) -> tuple[str, str]:
    """Name the single cheapest next step when nothing is ready: log in > add a tool's missing key >
    install > add a key > prereq. Among tools not installed, one whose provider key is already in place
    comes first."""
    def next_step(en: str, zh: str) -> tuple[str, str]:
        return f"Nothing is ready yet. Next step: {en}.", f"尚无可用的服务商。下一步：{zh}。"

    by_status = {entry["status"]: drivers[entry["id"]] for entry in reversed(entries)}  # The first entry wins.
    if driver := by_status.get("installed_unauthenticated"):
        login = " ".join(driver["login_cmd"])
        return next_step(f"sign in to {driver['name']} by running `{login}`", f"运行 `{login}` 登录 {driver['name']}")
    if needed := next((keys for entry in entries if (keys := (keys_needed or {}).get(entry["id"]))), None):
        return f"Nothing is ready yet. Add {' or '.join(needed)}", f"尚无可用的服务商，需填写 {' 或 '.join(needed)}"
    present = set(keys_present)
    snapshot = () if discovered is None else (discovered,)
    keyed = next((
        entry for status in ("missing", "prereq_missing") for entry in entries
        if entry["status"] == status and any(
            key in present
            for pid in _driver_provider_ids(drivers[entry["id"]], *snapshot)
            for key in (credentials.provider_required_keys(pid, discovered) or ())
        )
    ), None)
    if keyed is not None and keyed["status"] == "missing":
        name = drivers[keyed["id"]]["name"]
        return next_step(f"install {name} (one click)", f"一键安装 {name}")
    if keyed is None and (driver := by_status.get("missing")):
        return next_step(f"install {driver['name']} (one click, then sign in)", f"一键安装 {driver['name']}，然后登录")
    key = next(
        (provider.api_key_env for provider in cfg.providers.values() if provider.type == "http" and provider.api_key_env),
        None,
    )
    if key and keyed is None:
        return next_step(f"add {key}", f"填写 {key}")
    prereq = next((p for entry in ([keyed] if keyed else entries) for p in entry["prereq_missing"]), "node")
    return next_step(f"install {prereq}, then install one AI coding CLI", f"先安装 {prereq}，再安装一个 AI 编程 CLI")
