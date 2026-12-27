"""Pure-stdlib remote access authentication, one-time pairing, and session store."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final, Literal

from ._atomic_fs import atomic_unlink, suppress_unlink
from .qr_svg import encode_qr_svg

COOKIE_NAME: Final[str] = "vb_remote_session"
PAIR_TTL_SEC: Final[int] = 300
DESKTOP_CODE_TTL_SEC: Final[int] = 120
SESSION_TTL_SEC: Final[int] = 30 * 86400
_PAIR_ALPHABET: Final[str] = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_TAILSCALE_IPV4_NET: Final[ipaddress.IPv4Network] = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_IPV6_NET: Final[ipaddress.IPv6Network] = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_SESSION_TOUCH_INTERVAL_SEC: Final[float] = 60.0
# Pauses between startup reads of remote_auth.json while, for example, a virus scanner holds it.
_STARTUP_READ_RETRY_SEC: Final[tuple[float, ...]] = (0.05, 0.1, 0.2)
_REPLACE_RETRY_SEC: Final[tuple[float, ...]] = (0.01, 0.02, 0.04, 0.08, 0.16)


class InvalidPairingCodeError(ValueError):
    """Raised when a pairing code is missing, malformed, expired, or already used."""


class InvalidDesktopCodeError(ValueError):
    """Raised when a desktop login code is missing, invalid, expired, or already used."""


class CannotRevokeCurrentSessionError(ValueError):
    """Raised when a targeted revocation would remove the caller's desktop session."""


class RemoteAuthDisabledError(RuntimeError):
    """Raised when a pairing operation is requested while remote access is disabled."""


class UnreadableRemoteAuthError(RuntimeError):
    """Raised at startup when remote_auth.json exists but cannot be read as a JSON object."""

    def __init__(self, path: Path, reason: object) -> None:
        super().__init__(
            f"Cannot read the remote access settings in {path} ({reason}). Studio will not start with "
            "unreadable remote access settings: starting with remote access off would treat every local "
            "request as this computer. Wait a moment and start Studio again. If the file stays unreadable, "
            "deleting it turns remote access off and unpairs all devices."
        )


class AuthRateLimitedError(RuntimeError):
    """Raised when too many failed pairing attempts arrive from one client IP."""

    def __init__(self, retry_after_sec: float, *, code_rejected: bool = False) -> None:
        self.retry_after_sec = max(1, int(round(retry_after_sec)))
        self.code_rejected = code_rejected
        super().__init__(f"Too many failed pairing attempts; retry after {self.retry_after_sec}s")


@dataclass
class _PendingPairing:
    code_sha256: str
    expires_at: float
    pair_url: str


def resolve_remote_auth_path(credentials_path: Path) -> Path:
    """Place per-device remote_auth.json beside credentials.json."""
    return credentials_path.resolve().parent / "remote_auth.json"


def resolve_desktop_code_path(credentials_path: Path) -> Path:
    """Place desktop_login.json beside credentials.json."""
    return credentials_path.resolve().parent / "desktop_login.json"


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates a private file even when replacing a less restrictive file.
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".json", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass  # File systems without POSIX modes refuse chmod; refusing to save would lock the user out.
        # On Windows another open handle (a scanner, the launcher reading it) refuses the replace for a moment.
        for delay in (*_REPLACE_RETRY_SEC, None):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
    except BaseException:
        # Only a temp file that never replaced the target is cleaned up, and failing to remove it changes nothing.
        suppress_unlink(tmp_path)
        raise


@contextmanager
def _desktop_code_lock(path: Path) -> Iterator[None]:
    # The launcher replaces the code file, so lock a stable sibling across processes.
    with path.with_name(f".{path.name}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def issue_desktop_code(credentials_path: Path) -> str:
    """Replace any previous desktop login code and return the new secret once."""
    path = resolve_desktop_code_path(credentials_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _desktop_code_lock(path):
        code = secrets.token_urlsafe(24)
        _write_private_json(
            path, {"code_sha256": _hash_secret(code), "expires_at": time.time() + DESKTOP_CODE_TTL_SEC}
        )
        return code


def _consume_desktop_code(path: Path, code: str, clock: Callable[[], float]) -> bool:
    # A missing file or directory means no code; any other I/O error propagates, so the
    # caller answers 500 without counting a failure and the code stays usable.
    try:
        with _desktop_code_lock(path):
            return _consume_locked_desktop_code(path, code, clock())
    except FileNotFoundError:
        return False


def _consume_locked_desktop_code(path: Path, code: str, now: float) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        data = None

    digest = data.get("code_sha256") if isinstance(data, dict) else None
    expires_at = data.get("expires_at") if isinstance(data, dict) else None
    if (
        not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or not isinstance(expires_at, (int, float))
        or (isinstance(expires_at, float) and not math.isfinite(expires_at))
        or expires_at <= now
    ):
        # Cleanup only: the file is rejected whether or not it could be removed.
        suppress_unlink(path)
        return False
    # Codes are URL-safe ASCII; anything else, even a lone surrogate that cannot be hashed, is wrong.
    if not code or not code.isascii() or not hmac.compare_digest(_hash_secret(code), digest):
        return False

    # Spend the code before any session exists; if it cannot be deleted, nothing is issued.
    atomic_unlink(path)
    return True


def normalize_ip_address(raw: str | None) -> str:
    """Strip IPv6 brackets/zone IDs and IPv4-mapped IPv6 prefixes cleanly."""
    if not raw:
        return ""
    value = raw.strip()
    if value.startswith("[") and "]" in value:
        value = value[1 : value.index("]")]
    if "%" in value:
        value = value.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return value.lower().rstrip(".")
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


def is_loopback_ip(raw: str | None) -> bool:
    """True when the parsed IP address is loopback (127.0.0.0/8 or ::1)."""
    normalized = normalize_ip_address(raw)
    if not normalized:
        return False
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def is_tailscale_host_or_ip(raw: str | None) -> bool:
    """True for Tailscale CGNAT IPs (100.64.0.0/10), Tailscale ULA v6, or *.ts.net hostnames."""
    normalized = normalize_ip_address(raw)
    if not normalized:
        return False
    if normalized == "ts.net" or normalized.endswith(".ts.net"):
        return True
    try:
        addr = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in _TAILSCALE_IPV4_NET
    return addr in _TAILSCALE_IPV6_NET


def is_private_lan_ip(raw: str | None) -> bool:
    """True for non-loopback, non-Tailscale private/link-local addresses."""
    normalized = normalize_ip_address(raw)
    if not normalized:
        return False
    try:
        addr = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if addr.is_loopback or is_tailscale_host_or_ip(normalized):
        return False
    return bool(addr.is_private or addr.is_link_local)


def detect_candidate_urls(port: int, bound_host: str = "127.0.0.1") -> list[dict[str, str]]:
    """Discover local Tailscale and LAN interface URLs without external calls."""
    seen_ips: set[str] = set()
    tailscale: list[dict[str, str]] = []
    lan: list[dict[str, str]] = []

    def add_ip(raw_ip: str) -> None:
        ip_str = normalize_ip_address(raw_ip)
        if not ip_str or ip_str in seen_ips:
            return
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            return
        if addr.is_loopback or addr.is_unspecified or addr.is_multicast:
            return
        seen_ips.add(ip_str)
        host_fmt = f"[{ip_str}]" if isinstance(addr, ipaddress.IPv6Address) else ip_str
        url = f"http://{host_fmt}:{port}"
        if is_tailscale_host_or_ip(ip_str):
            tailscale.append({"url": url, "kind": "tailscale"})
        elif isinstance(addr, ipaddress.IPv4Address):
            lan.append({"url": url, "kind": "lan"})

    if bound_host not in ("", "0.0.0.0", "::", "127.0.0.1", "localhost", "::1"):
        add_ip(bound_host)

    for probe_target in ("100.100.100.100", "192.0.2.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((probe_target, 80))
                add_ip(sock.getsockname()[0])
        except OSError:
            pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, proto=socket.IPPROTO_TCP):
            sockaddr = info[4]
            if sockaddr:
                add_ip(str(sockaddr[0]))
    except OSError:
        pass

    return tailscale + lan


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def hash_session_token(raw_token: str) -> str:
    """Return the digest used to identify the caller during revocation."""
    return _hash_secret(raw_token.strip())


def _normalize_pairing_code(raw: str) -> str:
    return "".join(ch for ch in raw.strip().upper() if ch.isalnum())


def _format_pairing_code(raw_chars: str) -> str:
    return f"{raw_chars[0:4]}-{raw_chars[4:8]}-{raw_chars[8:12]}"


class RemoteAuthManager:
    """Thread-safe per-device remote authentication config, pairing, and session registry."""

    def __init__(self, path: Path, *, clock: Callable[[], float] | None = None) -> None:
        self.path = path
        self._clock = clock if clock is not None else time.time
        self._lock = threading.RLock()
        self._pending_pairing: _PendingPairing | None = None
        self._ip_failures: dict[str, tuple[int, float]] = {}

        self._enabled = False
        self._allow_plaintext_lan = False
        self._allow_remote_finalize = False
        self._allow_remote_launch = False
        self._sessions: list[dict[str, Any]] = []
        self._disk_state: tuple[int, int, int] | None = None
        self._load()

    def _disk_stamp(self) -> tuple[int, int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        # Every save replaces the file, so its ID changes even when mtime and size do not.
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def _read_bytes(self, *, retry: bool) -> bytes:
        for delay in _STARTUP_READ_RETRY_SEC if retry else ():
            try:
                return self.path.read_bytes()
            except FileNotFoundError:
                raise
            except OSError:
                time.sleep(delay)
        return self.path.read_bytes()

    def _load(self, *, reload: bool = False) -> None:
        with self._lock:
            # Stat before reading, so a write that lands in between is noticed next time.
            stamp = self._disk_stamp()
            try:
                data = self._read_bytes(retry=not reload)
            except FileNotFoundError:
                self._disk_state = stamp
                return
            except OSError as exc:
                if reload:
                    return  # Keep the old stamp, so the next unknown token tries again.
                raise UnreadableRemoteAuthError(self.path, exc) from exc
            self._disk_state = stamp
            try:
                raw = json.loads(data.decode("utf-8"))
            except (ValueError, RecursionError):
                raw = None
            if not isinstance(raw, dict):
                if reload:
                    return
                # Defaults would mean remote access off, and the next save would erase every paired device.
                raise UnreadableRemoteAuthError(self.path, "not a JSON object")
            if not reload:
                self._enabled = bool(raw.get("enabled", False))
                self._allow_plaintext_lan = bool(raw.get("allow_plaintext_lan", False))
                self._allow_remote_finalize = bool(raw.get("allow_remote_finalize", False))
                self._allow_remote_launch = bool(raw.get("allow_remote_launch", False))
            raw_sessions = raw.get("sessions", [])
            sessions: list[dict[str, Any]] = []
            if isinstance(raw_sessions, list):
                for item in raw_sessions:
                    if not isinstance(item, dict):
                        continue
                    sid = item.get("session_id")
                    digest = item.get("token_sha256")
                    expires_at = item.get("expires_at")
                    created_at = _finite_float(item.get("created_at") or 0.0)
                    last_seen_at = _finite_float(item.get("last_seen_at") or 0.0)
                    # Skip an entry that would break digest comparison or time arithmetic later.
                    if (
                        isinstance(sid, str)
                        and isinstance(digest, str)
                        and re.fullmatch(r"[0-9a-f]{64}", digest)
                        and isinstance(expires_at, (int, float))
                        and _finite_float(expires_at) is not None
                        and created_at is not None
                        and last_seen_at is not None
                    ):
                        sessions.append(
                            {
                                "session_id": sid,
                                "kind": "desktop" if item.get("kind") == "desktop" else "remote",
                                "token_sha256": digest,
                                "label": str(item.get("label") or "Mobile device")[:120],
                                "created_at": created_at,
                                "last_seen_at": last_seen_at,
                                "expires_at": float(expires_at),
                            }
                        )
            if reload:
                # Only add sessions this instance does not know; a reload never drops or alters its own.
                known = {s["session_id"] for s in self._sessions}
                self._sessions = self._sessions + [s for s in sessions if s["session_id"] not in known]
            else:
                self._sessions = sessions

    def _save(self, *, sessions: list[dict[str, Any]] | None = None) -> None:
        # Publish a replacement session list only after the file has been replaced.
        if sessions is None:
            sessions = self._sessions
        payload = {
            "version": 1,
            "enabled": self._enabled,
            "allow_plaintext_lan": self._allow_plaintext_lan,
            "allow_remote_finalize": self._allow_remote_finalize,
            "allow_remote_launch": self._allow_remote_launch,
            "sessions": sessions,
        }
        _write_private_json(self.path, payload)
        self._sessions = sessions
        self._disk_state = self._disk_stamp()

    def _active_sessions(self, now: float) -> list[dict[str, Any]]:
        return [s for s in self._sessions if float(s.get("expires_at", 0.0)) > now]

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def allow_plaintext_lan(self) -> bool:
        with self._lock:
            return self._allow_plaintext_lan

    @property
    def allow_remote_finalize(self) -> bool:
        with self._lock:
            return self._allow_remote_finalize

    @property
    def allow_remote_launch(self) -> bool:
        with self._lock:
            return self._allow_remote_launch

    def get_config_snapshot(self, *, port: int = 7860, bound_host: str = "127.0.0.1") -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            # A response may follow a committed write. Never start another write to build it.
            sessions = [
                {
                    "session_id": s["session_id"],
                    "kind": s["kind"],
                    "label": s["label"],
                    "created_at": s["created_at"],
                    "last_seen_at": s["last_seen_at"],
                    "expires_at": s["expires_at"],
                }
                for s in self._active_sessions(now)
            ]
            return {
                "enabled": self._enabled,
                "allow_plaintext_lan": self._allow_plaintext_lan,
                "allow_remote_finalize": self._allow_remote_finalize,
                "allow_remote_launch": self._allow_remote_launch,
                "bound_host": bound_host,
                "port": port,
                "is_loopback_bound": is_loopback_ip(bound_host) or bound_host.lower() in ("localhost", ""),
                "candidate_urls": detect_candidate_urls(port, bound_host),
                "sessions": sessions,
                "pairing_active": self._pending_pairing is not None and self._pending_pairing.expires_at > now,
                "pairing_expires_at": self._pending_pairing.expires_at
                if self._pending_pairing is not None and self._pending_pairing.expires_at > now
                else None,
            }

    def update_config(
        self,
        *,
        enabled: bool | None = None,
        allow_plaintext_lan: bool | None = None,
        allow_remote_finalize: bool | None = None,
        allow_remote_launch: bool | None = None,
        port: int = 7860,
        bound_host: str = "127.0.0.1",
        issue_desktop_on_enable: bool = False,
        replace_token: str | None = None,
    ) -> tuple[dict[str, Any], tuple[str, dict[str, Any]] | None]:
        """Return the snapshot and, when this call turned remote access on, the issued desktop session.

        The issued session replaces the desktop session of ``replace_token``, the caller's cookie, if any.
        """
        with self._lock:
            previous = (
                self._enabled,
                self._allow_plaintext_lan,
                self._allow_remote_finalize,
                self._allow_remote_launch,
                self._pending_pairing,
            )
            turned_on = enabled is True and not self._enabled
            if enabled is not None:
                self._enabled = bool(enabled)
                if not self._enabled:
                    self._pending_pairing = None
            if allow_plaintext_lan is not None:
                self._allow_plaintext_lan = bool(allow_plaintext_lan)
            if allow_remote_finalize is not None:
                self._allow_remote_finalize = bool(allow_remote_finalize)
            if allow_remote_launch is not None:
                self._allow_remote_launch = bool(allow_remote_launch)
            issued = None
            try:
                # One write commits the flags together with the new desktop session.
                if turned_on and issue_desktop_on_enable:
                    issued = self._issue_session("desktop", "", self._clock(), replace_token=replace_token)
                else:
                    self._save(sessions=self._active_sessions(self._clock()))
            except BaseException:
                # Leave memory matching the untouched file so the same request can be retried.
                (
                    self._enabled,
                    self._allow_plaintext_lan,
                    self._allow_remote_finalize,
                    self._allow_remote_launch,
                    self._pending_pairing,
                ) = previous
                raise
            return self.get_config_snapshot(port=port, bound_host=bound_host), issued

    def create_pairing_code(self, base_url: str) -> dict[str, Any]:
        clean_base = base_url.strip().rstrip("/")
        if not clean_base.startswith(("http://", "https://")):
            raise ValueError("base_url must begin with http:// or https://")
        raw_chars = "".join(secrets.choice(_PAIR_ALPHABET) for _ in range(12))
        formatted = _format_pairing_code(raw_chars)
        pair_url = f"{clean_base}/?pair={formatted}"
        qr_svg = encode_qr_svg(pair_url)
        with self._lock:
            if not self._enabled:
                raise RemoteAuthDisabledError("Remote access is disabled.")
            now = self._clock()
            expires_at = now + PAIR_TTL_SEC
            self._pending_pairing = _PendingPairing(
                code_sha256=_hash_secret(raw_chars),
                expires_at=expires_at,
                pair_url=pair_url,
            )
            return {
                "pairing_code": formatted,
                "pair_url": pair_url,
                "qr_svg": qr_svg,
                "expires_at": expires_at,
                "ttl_sec": PAIR_TTL_SEC,
            }

    def _check_rate_limit(self, client_ip: str, now: float) -> str:
        ip_key = normalize_ip_address(client_ip) or "unknown"
        _, blocked_until = self._ip_failures.get(ip_key, (0, 0.0))
        if blocked_until > now:
            raise AuthRateLimitedError(blocked_until - now)
        return ip_key

    def _record_failure(self, ip_key: str, now: float) -> None:
        fails, _ = self._ip_failures.get(ip_key, (0, 0.0))
        fails += 1
        delay = min(300, 2 ** min(fails - 3, 9)) if fails >= 3 else 0
        self._ip_failures[ip_key] = (fails, now + delay)
        if delay:
            raise AuthRateLimitedError(delay, code_rejected=True)

    def exchange_pairing_code(
        self,
        code: str,
        *,
        client_ip: str,
        device_label: str = "",
    ) -> tuple[str, dict[str, Any]]:
        with self._lock:
            now = self._clock()
            ip_key = self._check_rate_limit(client_ip, now)

            normalized = _normalize_pairing_code(code)
            pending = self._pending_pairing
            digest_ok = (
                self._enabled
                and bool(normalized)
                and pending is not None
                and pending.expires_at > now
                and hmac.compare_digest(_hash_secret(normalized), pending.code_sha256)
            )
            if not digest_ok:
                self._record_failure(ip_key, now)
                raise InvalidPairingCodeError("Invalid or expired pairing code")

            # The one-time code is spent only together with the session it buys.
            issued = self._issue_session("remote", device_label, now)
            self._pending_pairing = None
            self._ip_failures.pop(ip_key, None)
            return issued

    def exchange_desktop_code(
        self,
        code: str,
        *,
        client_ip: str,
        desktop_code_path: Path,
        device_label: str = "",
        replace_token: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        # The code file lock can wait on another process, so take it before, not inside, the manager lock.
        consumed = _consume_desktop_code(desktop_code_path, code, self._clock)
        with self._lock:
            now = self._clock()
            # A correct code carries 192 random bits, so the back-off only refuses wrong ones.
            if consumed:
                issued = self.issue_desktop_session(device_label, replace_token=replace_token)
                self._ip_failures.pop(normalize_ip_address(client_ip) or "unknown", None)
                return issued
            ip_key = self._check_rate_limit(client_ip, now)
            self._record_failure(ip_key, now)
            raise InvalidDesktopCodeError("Invalid or expired desktop code")

    def issue_desktop_session(
        self, device_label: str = "", *, replace_token: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        with self._lock:
            return self._issue_session("desktop", device_label, self._clock(), replace_token=replace_token)

    def _issue_session(
        self, kind: Literal["desktop", "remote"], device_label: str, now: float, *, replace_token: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        sessions = self._active_sessions(now)
        if kind == "desktop" and replace_token:
            # Each launch would otherwise add a desktop session; the one this browser presents is replaced in the
            # same write. A phone, unknown or expired token matches nothing.
            presented = _hash_secret(replace_token.strip())
            sessions = [
                s for s in sessions
                if not (s["kind"] == "desktop" and hmac.compare_digest(presented, s["token_sha256"]))
            ]
        raw_token = secrets.token_urlsafe(32)
        prefix, default_label = ("dsk", "This computer") if kind == "desktop" else ("rem", "Mobile browser")
        meta: dict[str, Any] = {
            "session_id": f"{prefix}-{secrets.token_hex(6)}",
            "label": (device_label or "").strip()[:120] or default_label,
            "created_at": now,
            "expires_at": now + SESSION_TTL_SEC,
        }
        sessions.append({
            **meta,
            "kind": kind,
            "token_sha256": _hash_secret(raw_token),
            "last_seen_at": now,
        })
        self._save(sessions=sessions)
        # Preserve the existing pairing response shape for mobile clients.
        if kind == "desktop":
            meta["kind"] = kind
        return raw_token, meta

    def _find_session(self, token_sha256: str) -> dict[str, Any] | None:
        for session in self._sessions:
            if hmac.compare_digest(token_sha256, str(session.get("token_sha256", ""))):
                return session
        return None

    def session_id_for_snapshot(self, raw_token: str | None) -> str | None:
        """Identify the caller for display without updating last_seen_at or pruning the store."""
        if not raw_token:
            return None
        with self._lock:
            session = self._find_session(hash_session_token(raw_token))
            if session is None or session["expires_at"] <= self._clock():
                return None
            return session["session_id"]

    def verify_session_token(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token:
            return None
        candidate_digest = _hash_secret(raw_token.strip())
        with self._lock:
            now = self._clock()
            matched = self._find_session(candidate_digest)
            if matched is None and self._disk_stamp() != self._disk_state:
                # Another Studio sharing this credentials directory may have issued it.
                self._load(reload=True)
                matched = self._find_session(candidate_digest)
            if matched is not None and float(matched["expires_at"]) <= now:
                matched = None
            sessions = self._active_sessions(now)
            touched = (
                matched is not None and now - float(matched.get("last_seen_at", 0.0)) >= _SESSION_TOUCH_INTERVAL_SEC
            )
            if touched:
                fresh = {**matched, "last_seen_at": now}
                sessions = [fresh if s is matched else s for s in sessions]
                matched = fresh
            if touched or len(sessions) != len(self._sessions):
                try:
                    self._save(sessions=sessions)
                except OSError:
                    pass  # Bookkeeping only: memory stays as it was and the answer is the same.
            if matched is None:
                return None
            return {
                "session_id": matched["session_id"],
                "kind": matched["kind"],
                "label": matched["label"],
                "created_at": matched["created_at"],
                "last_seen_at": matched["last_seen_at"],
                "expires_at": matched["expires_at"],
            }

    def revoke_session_token(self, raw_token: str | None) -> bool:
        if not raw_token:
            return False
        candidate_digest = _hash_secret(raw_token.strip())
        with self._lock:
            for idx, session in enumerate(self._sessions):
                if hmac.compare_digest(candidate_digest, str(session.get("token_sha256", ""))):
                    if session["kind"] == "desktop":
                        # Logging out would lock this computer out; desktop sessions end by expiry or revocation.
                        raise CannotRevokeCurrentSessionError("The desktop session cannot log itself out")
                    sessions = self._sessions.copy()
                    sessions.pop(idx)
                    self._save(sessions=sessions)
                    return True
            return False

    def revoke_sessions(self, session_id: str | None = None, *, keep_token_sha256: str | None = None) -> int:
        with self._lock:
            sessions = self._active_sessions(self._clock())
            active_count = len(sessions)
            if session_id is not None:
                for idx, session in enumerate(sessions):
                    if session["session_id"] != session_id:
                        continue
                    if (
                        session["kind"] == "desktop"
                        and keep_token_sha256 is not None
                        and hmac.compare_digest(session["token_sha256"], keep_token_sha256)
                    ):
                        raise CannotRevokeCurrentSessionError("Cannot revoke the current session")
                    sessions.pop(idx)
                    break
            else:
                sessions = [s for s in sessions if s["kind"] != "remote"]

            removed = active_count - len(sessions)
            if len(sessions) != len(self._sessions) or session_id is None:
                self._save(sessions=sessions)
            self._pending_pairing = None
            return removed

    @staticmethod
    def format_session_cookie(raw_token: str, *, secure: bool, clear: bool = False) -> str:
        max_age = 0 if clear else SESSION_TTL_SEC
        val = "" if clear else raw_token
        parts = [f"{COOKIE_NAME}={val}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)
