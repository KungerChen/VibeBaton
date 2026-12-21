"""Trusted, cached access to Antigravity CLI (``agy usage``) quota snapshots."""
from __future__ import annotations
import copy, json, math, os, subprocess, sys, tempfile, threading, time, unicodedata
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, TypedDict, cast
from . import cli_runner, quota_parser

PROVIDER_ID, SOURCE_OFFICIAL_CLI, SOURCE_NONE = "agy_sub", "official_cli", "none"
AGY_COMMAND = ("usage", "--output-format", "json")
FETCH_TIMEOUT_SEC, SUCCESS_TTL_SEC, REFRESH_MIN_INTERVAL_SEC, FAILURE_TTL_SEC = 8.0, 60.0, 5.0, 30.0
MAX_STDOUT_BYTES = 64 * 1024
WindowName = Literal["5h", "weekly"]
_VALID_WINDOWS: tuple[WindowName, ...] = ("5h", "weekly")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
QuotaWindowSnapshot = TypedDict("QuotaWindowSnapshot", {
    "window": WindowName, "remaining_percent": float, "reset_at": int | float | None})
QuotaGroupSnapshot = TypedDict("QuotaGroupSnapshot", {"id": str, "windows": list[QuotaWindowSnapshot]})
ParsedAgyQuota = TypedDict("ParsedAgyQuota", {
    "remaining_percent": float | None, "reset_at": int | float | None, "groups": list[QuotaGroupSnapshot]})
AgyQuotaSnapshot = TypedDict("AgyQuotaSnapshot", {
    "provider": str, "source": Literal["official_cli", "none"], "remaining_percent": float | None,
    "reset_at": int | float | None, "cooldown_until": None, "requests": None, "monthly_cost_usd": None,
    "unlimited": bool, "fetched_at": int | None, "sync_failed": bool, "groups": list[QuotaGroupSnapshot]})

def _is_windows() -> bool: return sys.platform == "win32"

def _fallback_candidates(env: Mapping[str, str]) -> list[Path]:
    if _is_windows():
        paths = [Path(env["LOCALAPPDATA"]) / "agy" / "bin" / "agy.exe"] if env.get("LOCALAPPDATA") else []
        return paths + [Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"]
    return [Path.home() / ".local" / "bin" / "agy"]

def resolve_agy_executable(env: Mapping[str, str] | None = None) -> str | None:
    """Resolve ``agy`` via cli_runner's CWD-free PATH lookup and Windows LOCALAPPDATA fallback."""
    env_map = os.environ if env is None else env
    if _is_windows():
        if found := cli_runner._which_without_curdir("agy.exe", env=env_map): return found
        fallback = next((str(p) for p in _fallback_candidates(env_map) if p.is_file()), None)
        return fallback or cli_runner._which_without_curdir("agy", env=env_map)
    found = cli_runner._which_without_curdir("agy", env=env_map)
    return found or next((str(p) for p in _fallback_candidates(env_map) if p.is_file()), None)

def _process_creation_options(platform: str | None = None) -> dict[str, int | bool]:
    return {"creationflags": _CREATE_NO_WINDOW} if (sys.platform if platform is None else platform) == "win32" else {"start_new_session": True}

def _safe_cwd() -> str:
    try:
        if (home := Path.home()).is_dir(): return str(home)
    except (OSError, RuntimeError): pass
    return tempfile.gettempdir()

def _finite_fraction(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)): return None
    try: number = float(value)
    except (OverflowError, ValueError): return None
    return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None

def _parse_buckets(raw_buckets: object) -> list[QuotaWindowSnapshot]:
    if not isinstance(raw_buckets, list): return []
    parsed: dict[WindowName, QuotaWindowSnapshot] = {}
    for raw in raw_buckets:
        if not isinstance(raw, dict): continue
        window = raw.get("window")
        if window not in _VALID_WINDOWS or window in parsed: continue
        window_name = cast(WindowName, window)
        fraction = _finite_fraction(raw.get("remaining_fraction"))
        if fraction is None: continue
        raw_reset, reset_at = raw.get("reset_time"), None
        if raw_reset is not None:
            stamp = quota_parser.parse_iso_or_epoch_timestamp(raw_reset)
            if stamp is None: continue
            reset_at = int(stamp) if stamp.is_integer() else stamp
        if reset_at is None and fraction != 1.0: continue
        parsed[window_name] = {"window": window_name, "remaining_percent": round(fraction * 100.0, 4), "reset_at": reset_at}
    return [parsed[name] for name in _VALID_WINDOWS if name in parsed]

def _safe_group_label(value: object) -> str | None:
    if not isinstance(value, str): return None
    label = value.strip()
    if not label or len(label) > 64 or label in (".", "..") or any(ch in "/\\:" or unicodedata.category(ch).startswith("C") for ch in label): return None
    return label

def parse_usage_payload(payload: object) -> ParsedAgyQuota | None:
    """Validate an ``agy usage --output-format json`` object against the whitelist."""
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS": return None
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage": return None
    data = command.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list): return None
    groups: list[QuotaGroupSnapshot] = []
    minimum_percent: float | None = None
    minimum_reset_at: int | float | None = None
    for index, raw_group in enumerate(data["groups"]):
        if not isinstance(raw_group, dict): continue
        group_id = _safe_group_label(raw_group.get("id")) or _safe_group_label(raw_group.get("name")) or f"group-{index + 1}"
        windows = _parse_buckets(raw_group.get("buckets"))
        if not windows: continue
        groups.append({"id": group_id, "windows": windows})
        for window in windows:
            if minimum_percent is None or window["remaining_percent"] < minimum_percent:
                minimum_percent, minimum_reset_at = window["remaining_percent"], window["reset_at"]
    return {"remaining_percent": minimum_percent, "reset_at": minimum_reset_at, "groups": groups}

def parse_usage_json(raw: bytes | str) -> ParsedAgyQuota | None:
    """Decode and whitelist-parse raw stdout from the fixed usage command."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw if isinstance(raw, str) else None
        if text is None: return None
        payload = json.loads(text)
    except (UnicodeDecodeError, ValueError, RecursionError): return None
    return parse_usage_payload(payload)

def _snapshot(parsed: ParsedAgyQuota | None, *, sync_failed: bool) -> AgyQuotaSnapshot:
    return {
        "provider": PROVIDER_ID, "source": SOURCE_NONE if parsed is None else SOURCE_OFFICIAL_CLI,
        "remaining_percent": None if parsed is None else parsed["remaining_percent"],
        "reset_at": None if parsed is None else parsed["reset_at"],
        "cooldown_until": None, "requests": None, "monthly_cost_usd": None, "unlimited": False,
        "fetched_at": None if parsed is None else int(time.time()), "sync_failed": sync_failed,
        "groups": [] if parsed is None else copy.deepcopy(parsed["groups"]),
    }

def _close_stream(stream: object) -> None:
    close = getattr(stream, "close", None)
    if close is not None:
        with suppress(OSError, ValueError): close()

def _read_stdout_capped(stream: object, bucket: list[bytes]) -> None:
    if stream is None: return
    chunks: list[bytes] = []; total = 0
    try:
        while total < MAX_STDOUT_BYTES:
            reader = getattr(stream, "read1", None) or getattr(stream, "read", None)
            if reader is None: break
            chunk = reader(min(4096, MAX_STDOUT_BYTES - total))
            if not isinstance(chunk, bytes) or not chunk: break
            chunks.append(chunk); total += len(chunk)
    except (OSError, ValueError): pass
    finally:
        bucket.append(b"".join(chunks))
        if total >= MAX_STDOUT_BYTES: _close_stream(stream)

def _terminate_and_reap(proc: Any) -> None:
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and pid > 0:
        with suppress(Exception): cli_runner.kill_process_tree(pid)
    try:
        proc.wait(timeout=cli_runner.POST_KILL_WAIT_SEC); return
    except Exception: pass
    with suppress(Exception): proc.kill()
    with suppress(Exception): proc.wait(timeout=0.5)

def _execute_usage_command(executable: str) -> bytes | None:
    try:
        proc = subprocess.Popen([executable, *AGY_COMMAND], shell=False, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=_safe_cwd(), **_process_creation_options())
    except (OSError, ValueError): return None
    chunks: list[bytes] = []; stream = getattr(proc, "stdout", None)
    reader = threading.Thread(target=_read_stdout_capped, args=(stream, chunks), daemon=True)
    try:
        reader.start()
        try: returncode = proc.wait(timeout=FETCH_TIMEOUT_SEC)
        except Exception:
            _terminate_and_reap(proc); _close_stream(stream); reader.join(timeout=0.5); return None
        reader.join(timeout=cli_runner.POST_KILL_WAIT_SEC)
        if reader.is_alive():
            with suppress(Exception): cli_runner.kill_process_tree(proc.pid)
            _close_stream(stream); reader.join(timeout=0.5)
        return b"".join(chunks) if returncode == 0 else None
    except RuntimeError:
        _terminate_and_reap(proc); _close_stream(stream); return None
    finally: _close_stream(stream)

def _fetch_usage_snapshot() -> AgyQuotaSnapshot | None:
    try:
        executable = resolve_agy_executable()
        raw = _execute_usage_command(executable) if executable is not None else None
        if raw is None: return None
        parsed = parse_usage_json(raw)
        return _snapshot(parsed, sync_failed=False) if parsed is not None else None
    except Exception: return None

class AgyQuotaCache:
    """Process-wide, account-level singleflight cache for ``agy usage`` snapshots."""
    def __init__(self) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._snapshot: AgyQuotaSnapshot | None = None
        self._last_success_at: float | None = None
        self._last_spawn_at: float | None = None
        self._negative_until: float | None = None
        self._last_failed = self._inflight = False
        self._inflight_round: dict[str, Any] | None = None

    def _snapshot_locked(self, *, failed: bool | None = None) -> AgyQuotaSnapshot:
        sync_failed = self._last_failed if failed is None else failed
        if self._snapshot is None: return _snapshot(None, sync_failed=sync_failed)
        snapshot = copy.deepcopy(self._snapshot); snapshot["sync_failed"] = sync_failed
        return snapshot

    def read(self, refresh: bool = False, allow_spawn: bool = True) -> AgyQuotaSnapshot:
        """Return the cached snapshot; ``allow_spawn=False`` (remote) only reads cache."""
        if not allow_spawn:
            with self._condition: return self._snapshot_locked()
        wait_round: dict[str, Any] | None = None
        with self._condition:
            while True:
                now = time.monotonic()
                if self._inflight:
                    wait_round = self._inflight_round; break
                if self._negative_until is not None and now < self._negative_until: return self._snapshot_locked(failed=True)
                fresh = self._snapshot is not None and self._last_success_at is not None and now - self._last_success_at < SUCCESS_TTL_SEC
                if not refresh and fresh: return self._snapshot_locked()
                if refresh and self._last_spawn_at is not None and now - self._last_spawn_at < REFRESH_MIN_INTERVAL_SEC:
                    return self._snapshot_locked()
                self._inflight, self._last_spawn_at = True, now
                state: dict[str, Any] = {"done": threading.Event(), "result": None}
                self._inflight_round = state; break
        if wait_round is not None:
            wait_round["done"].wait()
            return cast(AgyQuotaSnapshot, copy.deepcopy(wait_round["result"]))
        try: fetched = _fetch_usage_snapshot()
        except Exception: fetched = None
        except BaseException:
            with self._condition:
                self._last_failed, self._inflight = True, False
                self._negative_until = time.monotonic() + FAILURE_TTL_SEC
                state["result"] = self._snapshot_locked(failed=True); state["done"].set()
                self._inflight_round = None; self._condition.notify_all()
            raise
        with self._condition:
            finished = time.monotonic()
            if fetched is not None:
                self._snapshot, self._last_success_at = fetched, finished
                self._last_failed, self._negative_until = False, None
            else:
                self._last_failed = True; self._negative_until = finished + FAILURE_TTL_SEC
            self._inflight = False; result = self._snapshot_locked(failed=fetched is None)
            state["result"] = result; state["done"].set(); self._inflight_round = None
            self._condition.notify_all(); return result

AGY_QUOTA_CACHE = AgyQuotaCache()
def read_agy_quota(refresh: bool = False, allow_spawn: bool = True) -> AgyQuotaSnapshot:
    return AGY_QUOTA_CACHE.read(refresh=refresh, allow_spawn=allow_spawn)
