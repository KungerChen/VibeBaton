"""Local credential storage and bounded provider preflight checks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import urlparse

from .allocation import parse_model_spec
from ._atomic_fs import atomic_replace, suppress_unlink
from .cli_runner import _is_bare_executable_name, resolve_cli_binary
from .config import BatonConfig, ProviderConfig

# A Studio, daemon or MCP process without a console would flash a terminal window for each child.
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


SUPPORTED_KEYS = (
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "OPENCODE_API_KEY",
    "ANTHROPIC_API_KEY",
    "VIBEBATON_ASSISTANT_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
)
PROVIDER_KEY_MAP: dict[str, tuple[str, ...]] = {
    "dsh_deepseek": ("DEEPSEEK_API_KEY",),
    "dsh_opencode": ("OPENCODE_API_KEY",),
}
# Providers whose DSH patch file enables DSH's own credential store (``~/.dsh/.credentials.yaml``):
# a required key registered under its ``refs`` reaches the provider without VibeBaton.
DSH_CREDENTIAL_PROVIDERS: frozenset[str] = frozenset({"dsh_opencode"})
# Keys a provider uses when present but does not need: the Claude Code long-lived token from
# `claude setup-token` (one year) outlives the browser sign-in that headless runs otherwise depend on.
PROVIDER_OPTIONAL_KEY_MAP: dict[str, tuple[str, ...]] = {
    "claude_sub": ("CLAUDE_CODE_OAUTH_TOKEN",),
}

_SUBSCRIPTION_CLI: dict[str, tuple[tuple[str, ...], str]] = {
    "codex_sub": (("login", "status"), "codex login"),
    "claude_sub": (("auth", "status"), "claude auth login"),
}
_SAVE_LOCK = threading.RLock()
_MASK = "••••"

CredentialSource = Literal["env", "local_file", "none"]
HealthChecker = Callable[[ProviderConfig, float], tuple[bool, str]]


class CredentialStatus(TypedDict):
    provider_key: str
    configured: bool
    source: CredentialSource
    masked: str


class ProbeResult(TypedDict):
    ok: bool
    provider: str
    detail: str
    latency_ms: float
    install_hint: str


def default_credentials_path(credentials_path: Path | None = None) -> Path:
    """Return the override or the user-local credentials file."""
    if credentials_path is not None:
        return credentials_path
    from .studio_storage import data_dir

    return data_dir() / "credentials.json"


def mask_secret(value: str | None, credentials_path: Path | None = None) -> str:
    """Mask a secret in memory. The path parameter is accepted for API consistency."""
    if not value:
        return ""
    masked = _MASK if len(value) <= 8 else f"{value[:4]}{_MASK}{value[-4:]}"
    return "****" if value in masked else masked


def authentication_header_values(headers: Mapping[str, str]) -> set[str]:
    values = set()
    for name, value in headers.items():
        if value and re.search(r"authorization|api[-_]?key|token|secret|password|cookie", name, re.I):
            values.add(value)
            if name.lower().endswith("authorization"):
                scheme, _, credential = value.partition(" ")
                if scheme.lower() in ("bearer", "basic") and credential.strip():
                    values.add(credential.strip())
    return values


def _read_credential_document(path: Path) -> dict[str, object]:
    with _SAVE_LOCK:
        raw_text: str | None = None
        max_attempts = 5 if os.name == "nt" else 1
        for attempt in range(max_attempts):
            try:
                raw_text = path.read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                return {}
            except PermissionError:
                if attempt + 1 >= max_attempts:
                    raise
                time.sleep(0.005 * (attempt + 1))
        try:
            data = json.loads(raw_text or "")
        except (ValueError, RecursionError):
            raise ValueError("Invalid local credentials JSON.") from None
        if not isinstance(data, dict):
            raise ValueError("Local credentials must be a JSON object.")
        return data


def _read_local_credentials(path: Path, keys: tuple[str, ...] = SUPPORTED_KEYS) -> dict[str, str]:
    data = _read_credential_document(path)
    return {
        key: value for key in keys
        if isinstance(value := data.get(key), str) and value and "\0" not in value
    }


def _credential_value(key: str, local: Mapping[str, object]) -> tuple[str, CredentialSource]:
    value = os.environ.get(key)
    if value is not None:
        return value, "env" if value else "none"
    stored = local.get(key)
    if isinstance(stored, str) and stored and "\0" not in stored:
        return stored, "local_file"
    return "", "none"


def _credential_statuses(local: Mapping[str, object]) -> list[CredentialStatus]:
    statuses: list[CredentialStatus] = []
    for key in SUPPORTED_KEYS:
        value, source = _credential_value(key, local)
        statuses.append({
            "provider_key": key,
            "configured": bool(value),
            "source": source,
            "masked": mask_secret(value),
        })
    return statuses


def list_credential_status(credentials_path: Path | None = None) -> list[CredentialStatus]:
    """Report masked status for each supported key. Existing environment entries take precedence."""
    return _credential_statuses(_read_local_credentials(default_credentials_path(credentials_path)))


def list_present_provider_keys(keys: tuple[str, ...], credentials_path: Path | None = None) -> list[str]:
    """Return the sorted subset of ``keys`` holding a non-empty value (environment first, then
    the local store). Read-only; never returns values. An unreadable store counts as empty."""
    try:
        local = _read_local_credentials(default_credentials_path(credentials_path), keys)
    except (OSError, ValueError):
        local = {}
    return sorted({key for key in keys if _credential_value(key, local)[0]})


def read_dsh_credential_refs(path: Path | None = None) -> frozenset[str]:
    """Key names listed under ``refs`` in DSH's credential file; never reads their values.

    The path is ``path``, else ``VIBEBATON_DSH_CREDENTIALS``, else ``~/.dsh/.credentials.yaml``.
    Lines are matched without a YAML parser: only a top-level (column 0) ``refs:`` block counts, and the
    flow form ``refs: {...}`` is not read. An unreadable or missing file counts as empty.
    """
    try:
        if path is None:
            override = os.environ.get("VIBEBATON_DSH_CREDENTIALS")
            path = Path(override) if override else Path.home() / ".dsh" / ".credentials.yaml"
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, RuntimeError):  # RuntimeError: no home directory can be determined
        return frozenset()
    names: set[str] = set()
    refs_indent: int | None = None
    child_indent: int | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if refs_indent is not None and indent <= refs_indent:
            refs_indent = child_indent = None
        if refs_indent is None:
            if indent == 0 and re.match(r"^refs\s*:\s*(#.*)?$", line):
                refs_indent = indent
            continue
        if child_indent is None:
            child_indent = indent
        if indent == child_indent and (match := re.match(r"^['\"]?([A-Za-z_][\w.\-]*)['\"]?\s*:", line)):
            names.add(match.group(1))
    return frozenset(names)


def provider_required_keys(provider: str) -> tuple[str, ...] | None:
    """Return required env key names for ``provider``, or ``None`` if none are required."""
    if provider in PROVIDER_KEY_MAP:
        return PROVIDER_KEY_MAP[provider]
    from . import dsh_profiles

    discovered = dsh_profiles.get_discovered_dsh_provider(provider)
    if discovered is not None and discovered.api_key_env:
        return (discovered.api_key_env,)
    return None


def is_dsh_credential_provider(provider: str) -> bool:
    """Whether ``provider`` loads keys from DSH's own ``~/.dsh/.credentials.yaml`` store."""
    if provider in DSH_CREDENTIAL_PROVIDERS:
        return True
    from . import dsh_profiles

    return dsh_profiles.get_discovered_dsh_provider(provider) is not None


def provider_keys_ready(
    provider: str, present_keys: Collection[str], dsh_refs: Collection[str] = (),
    provider_env: Mapping[str, str] | None = None,
) -> bool:
    """Whether ``provider``'s required keys are in place: each in ``present_keys`` or set (non-empty) in the
    provider's configured ``provider_env``, or, for a provider that uses DSH's credential store, all in
    ``dsh_refs``. Providers without required keys are ready."""
    required = provider_required_keys(provider)
    if required is None:
        return True
    provider_env = provider_env or {}
    if all(key in present_keys or provider_env.get(key) for key in required):
        return True
    return is_dsh_credential_provider(provider) and all(key in dsh_refs for key in required)


def _replace_credentials(path: Path, local: dict[str, object]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(temp_file.name)
    try:
        with temp_file:
            if os.name == "posix":
                os.fchmod(temp_file.fileno(), 0o600)
            json.dump(local, temp_file, indent=2)
            temp_file.write("\n")
            temp_file.flush()
            os.fsync(temp_file.fileno())
        atomic_replace(temp_path, path)
    finally:
        suppress_unlink(temp_path)


def save_credentials(
    updates: dict[str, str], credentials_path: Path | None = None,
) -> list[CredentialStatus]:
    """Merge updates into the local store and return masked statuses. Empty values clear keys."""
    for key, value in updates.items():
        if key not in SUPPORTED_KEYS:
            raise ValueError("Unsupported credential key.")
        if not isinstance(value, str) or "\0" in value:
            raise ValueError("Credential values must be strings without NUL characters.")

    path = default_credentials_path(credentials_path).resolve()
    # The .git marker covers both regular checkouts and linked worktrees.
    if any((parent / ".git").exists() for parent in path.parents):
        raise ValueError("Credentials must be stored outside the repository.")

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Replacing the credentials file changes its inode. A stable, empty lock
    # file serializes read/merge/replace across Studio and CLI processes.
    lock_path = path.with_name(f".{path.name}.lock")
    with _SAVE_LOCK, lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        local = _read_credential_document(path)
        for key, value in updates.items():
            if value:
                local[key] = value
            else:
                local.pop(key, None)
        _replace_credentials(path, local)
        return _credential_statuses(local)


def resolve_env_for_provider(
    provider: ProviderConfig | str, credentials_path: Path | None = None,
) -> dict[str, str]:
    """Return local credentials for provider key names absent from the environment."""
    if isinstance(provider, ProviderConfig) and provider.type == "http":
        keys = (provider.api_key_env,) if provider.api_key_env else ()
    else:
        name = provider.name if isinstance(provider, ProviderConfig) else provider
        keys = provider_required_keys(name) or ()
    keys = tuple(key for key in keys if key not in os.environ)
    if not keys:
        return {}
    return _read_local_credentials(default_credentials_path(credentials_path), keys)


def optional_env_for_provider(provider_name: str, credentials_path: Path | None = None) -> dict[str, str]:
    """Locally stored optional keys for ``provider_name`` that the environment does not already set."""
    keys = tuple(key for key in PROVIDER_OPTIONAL_KEY_MAP.get(provider_name, ()) if key not in os.environ)
    if not keys:
        return {}
    return _read_local_credentials(default_credentials_path(credentials_path), keys)


def _check_cli(
    provider: ProviderConfig, timeout_sec: float, extra_env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    if not provider.command or not provider.command[0]:
        return False, "Provider command is empty."
    subscription = _SUBSCRIPTION_CLI.get(provider.name)
    args = subscription[0] if subscription else ("--version",)
    try:
        exe = provider.command[0]
        resolved = resolve_cli_binary(exe)
        if resolved is None and os.name == "nt" and _is_bare_executable_name(exe):
            raise FileNotFoundError(exe)
        binary = resolved or exe
        env = os.environ.copy()
        for key in SUPPORTED_KEYS:
            env.pop(key, None)
        env.update(extra_env or {})
        result = subprocess.run(
            [binary, *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout_sec,
            check=False,
            **_NO_WINDOW,
        )
    except FileNotFoundError:
        return False, "Provider CLI was not found."
    except subprocess.TimeoutExpired:
        return False, "Provider check timed out."
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, "Provider CLI could not start."
    if result.returncode != 0:
        check = "authentication" if subscription else "version"
        return False, f"Provider {check} check exited with code {result.returncode}."
    if subscription:
        return True, "Provider CLI is authenticated."
    return True, "Provider CLI is available."


def http_endpoint_detail(base_url: str) -> tuple[str, str]:
    """Return a display endpoint stripped of user info, query, and fragment, or an error."""
    base_url = base_url.strip()
    invalid_url = "Provider base_url must be an HTTP(S) URL with a host."
    try:
        parsed = urlparse(base_url)
    except ValueError:
        return "", invalid_url
    if parsed.scheme not in ("http", "https") or not parsed.hostname or any(char.isspace() for char in base_url):
        return "", invalid_url
    invalid_port = "Provider base_url has an invalid port."
    try:
        port = parsed.port
    except ValueError:
        return "", invalid_port
    if port == 0:
        return "", invalid_port
    host = parsed.netloc.rpartition("@")[2]
    return f"{parsed.scheme}://{host}{parsed.path}", ""


def _check_http(
    provider: ProviderConfig, credentials_path: Path | None, local: dict[str, str],
) -> tuple[bool, str]:
    """Preflight an HTTP provider locally, without subprocesses or network I/O."""
    from . import http_provider

    key_name = provider.api_key_env
    api_key, key_source = _credential_value(key_name, local)
    try:
        ok, detail = http_provider.probe_http_provider(provider, credentials_path)
    except NotImplementedError:
        # M1-T1 provides a stub until the M1-T2 transport is merged.
        ok = bool(api_key)
        detail = f"Set {key_name} in the environment or local credentials store."

    endpoint, error = http_endpoint_detail(provider.base_url)
    if error:
        return False, error
    if not key_name:
        return False, "Provider api_key_env must name its API key variable."
    if ok:
        source = "env" if key_source == "env" else "local credentials"
        detail = f"{endpoint} key {mask_secret(api_key)} via {source}."
    else:
        detail = detail.replace(provider.base_url, endpoint)
    return ok, detail


def probe_role_or_provider(
    cfg: BatonConfig,
    provider: str | None = None,
    role: str | None = None,
    model: str | None = None,
    health_checker: HealthChecker | None = None,
    timeout_sec: float = 5.0,
    credentials_path: Path | None = None,
) -> ProbeResult:
    """Check provider readiness and any required API keys within a shared time budget.

    An explicit provider takes priority, followed by a configured model prefix
    and the role's default provider. Injected checkers run on a daemon thread,
    should honor their timeout, and supply user-facing detail. CLI providers use
    the injected checker when supplied; HTTP providers always use the local HTTP
    preflight. The result masks known credential values in that detail.
    """
    started = time.monotonic()
    target = provider or ""

    def reply(ok: bool, detail: str, install_hint: str = "") -> ProbeResult:
        return {
            "ok": ok,
            "provider": target,
            "detail": detail,
            "latency_ms": round((time.monotonic() - started) * 1000, 3),
            "install_hint": install_hint,
        }

    if provider is None:
        role_cfg = cfg.roles.get(role) if role is not None else None
        if role is not None and role_cfg is None:
            return reply(False, "Role is not configured.")
        target, _ = parse_model_spec(model or "", role_cfg.provider if role_cfg else "", cfg.providers)
    if target == "host_native":
        return reply(True, "Host-native role uses the host session.")
    provider_cfg = cfg.providers.get(target)
    if provider_cfg is None:
        target = ""
        return reply(False, "Select a configured provider or role.")
    if not 0 < timeout_sec <= threading.TIMEOUT_MAX:
        return reply(False, "Probe timeout must be positive and finite.")

    is_http = provider_cfg.type == "http"
    extra_required = () if is_http else (provider_required_keys(target) or ())
    credential_keys = SUPPORTED_KEYS + tuple(k for k in extra_required if k not in SUPPORTED_KEYS)
    if is_http and provider_cfg.api_key_env:
        credential_keys += (provider_cfg.api_key_env,)
    subscription = None if is_http else _SUBSCRIPTION_CLI.get(target)
    timed_out = (False, "Provider check timed out.", "")
    failed = (False, "Provider check failed.", "")
    outcome = failed

    def remaining() -> float:
        return max(0.0, timeout_sec - (time.monotonic() - started))

    def run_check() -> None:
        nonlocal outcome
        try:
            local = _read_local_credentials(default_credentials_path(credentials_path), credential_keys)
        except (OSError, ValueError, RuntimeError):
            if subscription is None and not is_http:
                outcome = (False, "Local credentials could not be read.", "")
                return
            local = {}

        keys = () if is_http else (provider_required_keys(target) or ())
        missing = [key for key in keys if not _credential_value(key, local)[0]]
        # The same rule as the lineup scan and the readiness snapshot: the provider's configured env and,
        # for a provider that reads it, DSH's own credential store also supply a key.
        if missing and not provider_keys_ready(
            target, set(keys) - set(missing), read_dsh_credential_refs(), provider_cfg.env,
        ):
            hint = f"Set {', '.join(missing)} in the environment or local credentials store."
            outcome = (False, "Required credentials are missing.", hint)
            return

        secrets = {*local.values(), *provider_cfg.env.values()}
        secrets.update(os.environ.get(key, "") for key in credential_keys)
        if is_http:
            secrets.update(provider_cfg.headers.values())
        secrets.discard("")
        budget = remaining()
        if not budget:
            outcome = timed_out
            return
        try:
            if is_http:
                ok, detail = _check_http(provider_cfg, credentials_path, local)
            elif health_checker is not None:
                ok, detail = health_checker(provider_cfg, timeout_sec)
            else:
                optional = {key: value for key in PROVIDER_OPTIONAL_KEY_MAP.get(target, ())
                            if (value := _credential_value(key, local)[0])}
                ok, detail = _check_cli(provider_cfg, budget, extra_env=optional)
            if not isinstance(ok, bool) or not isinstance(detail, str):
                return
            if secrets and detail:
                ordered_secrets = sorted(secrets, key=lambda value: (-len(value), value))
                replacements = {
                    secret: (mask_secret(secret) if is_http else _MASK)
                    for secret in ordered_secrets
                }
                pattern = re.compile("|".join(re.escape(secret) for secret in ordered_secrets))
                detail = pattern.sub(lambda match: replacements[match.group(0)], detail)
        except (TimeoutError, subprocess.TimeoutExpired):
            outcome = timed_out
        except Exception:
            outcome = failed
        else:
            if ok:
                hint = ""
            elif is_http:
                hint = "Check the provider base_url and api_key_env configuration."
            else:
                hint = "Check the provider CLI installation and PATH."
            if not ok and subscription:
                hint += f" For subscription sign-in, run `{subscription[1]}` manually."
            outcome = (ok, detail, hint)

    worker = threading.Thread(target=run_check, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        return reply(*failed)
    worker.join(remaining())
    return reply(*(timed_out if worker.is_alive() else outcome))
