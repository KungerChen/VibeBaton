"""Pure-stdlib remote access authentication, one-time pairing, and session store."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final

from .qr_svg import encode_qr_svg

COOKIE_NAME: Final[str] = "vb_remote_session"
PAIR_TTL_SEC: Final[int] = 300
SESSION_TTL_SEC: Final[int] = 30 * 86400
_PAIR_ALPHABET: Final[str] = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_TAILSCALE_IPV4_NET: Final[ipaddress.IPv4Network] = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_IPV6_NET: Final[ipaddress.IPv6Network] = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_SESSION_TOUCH_INTERVAL_SEC: Final[float] = 60.0


class InvalidPairingCodeError(ValueError):
    """Raised when a pairing code is missing, malformed, expired, or already used."""


class AuthRateLimitedError(RuntimeError):
    """Raised when too many failed pairing attempts arrive from one client IP."""

    def __init__(self, retry_after_sec: float) -> None:
        self.retry_after_sec = max(1, int(round(retry_after_sec)))
        super().__init__(f"Too many failed pairing attempts; retry after {self.retry_after_sec}s")


@dataclass
class _PendingPairing:
    code_sha256: str
    expires_at: float
    pair_url: str


def resolve_remote_auth_path(credentials_path: Path) -> Path:
    """Place per-device remote_auth.json beside credentials.json."""
    return credentials_path.resolve().parent / "remote_auth.json"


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


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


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
        self._sessions: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if not isinstance(raw, dict):
                return
            self._enabled = bool(raw.get("enabled", False))
            self._allow_plaintext_lan = bool(raw.get("allow_plaintext_lan", False))
            self._allow_remote_finalize = bool(raw.get("allow_remote_finalize", False))
            raw_sessions = raw.get("sessions", [])
            sessions: list[dict[str, Any]] = []
            if isinstance(raw_sessions, list):
                for item in raw_sessions:
                    if not isinstance(item, dict):
                        continue
                    sid = item.get("session_id")
                    digest = item.get("token_sha256")
                    expires_at = item.get("expires_at")
                    if isinstance(sid, str) and isinstance(digest, str) and isinstance(expires_at, (int, float)):
                        sessions.append(
                            {
                                "session_id": sid,
                                "token_sha256": digest,
                                "label": str(item.get("label") or "Mobile device")[:120],
                                "created_at": float(item.get("created_at") or 0.0),
                                "last_seen_at": float(item.get("last_seen_at") or 0.0),
                                "expires_at": float(expires_at),
                            }
                        )
            self._sessions = sessions

    def _save(self) -> None:
        payload = {
            "version": 1,
            "enabled": self._enabled,
            "allow_plaintext_lan": self._allow_plaintext_lan,
            "allow_remote_finalize": self._allow_remote_finalize,
            "sessions": self._sessions,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".remote_auth_", suffix=".json", dir=str(self.path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def _prune_expired_sessions(self, now: float) -> bool:
        before = len(self._sessions)
        self._sessions = [s for s in self._sessions if float(s.get("expires_at", 0.0)) > now]
        return len(self._sessions) != before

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

    def get_config_snapshot(self, *, port: int = 7860, bound_host: str = "127.0.0.1") -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            if self._prune_expired_sessions(now):
                self._save()
            sessions = [
                {
                    "session_id": s["session_id"],
                    "label": s["label"],
                    "created_at": s["created_at"],
                    "last_seen_at": s["last_seen_at"],
                    "expires_at": s["expires_at"],
                }
                for s in self._sessions
            ]
            return {
                "enabled": self._enabled,
                "allow_plaintext_lan": self._allow_plaintext_lan,
                "allow_remote_finalize": self._allow_remote_finalize,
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
        port: int = 7860,
        bound_host: str = "127.0.0.1",
    ) -> dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
                if not self._enabled:
                    self._pending_pairing = None
            if allow_plaintext_lan is not None:
                self._allow_plaintext_lan = bool(allow_plaintext_lan)
            if allow_remote_finalize is not None:
                self._allow_remote_finalize = bool(allow_remote_finalize)
            self._save()
            return self.get_config_snapshot(port=port, bound_host=bound_host)

    def create_pairing_code(self, base_url: str) -> dict[str, Any]:
        clean_base = base_url.strip().rstrip("/")
        if not clean_base.startswith(("http://", "https://")):
            raise ValueError("base_url must begin with http:// or https://")
        raw_chars = "".join(secrets.choice(_PAIR_ALPHABET) for _ in range(12))
        formatted = _format_pairing_code(raw_chars)
        pair_url = f"{clean_base}/?pair={formatted}"
        qr_svg = encode_qr_svg(pair_url)
        with self._lock:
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

    def exchange_pairing_code(
        self,
        code: str,
        *,
        client_ip: str,
        device_label: str = "",
    ) -> tuple[str, dict[str, Any]]:
        ip_key = normalize_ip_address(client_ip) or "unknown"
        with self._lock:
            now = self._clock()
            fails, blocked_until = self._ip_failures.get(ip_key, (0, 0.0))
            if blocked_until > now:
                raise AuthRateLimitedError(blocked_until - now)

            normalized = _normalize_pairing_code(code)
            pending = self._pending_pairing
            digest_ok = (
                bool(normalized)
                and pending is not None
                and pending.expires_at > now
                and hmac.compare_digest(_hash_secret(normalized), pending.code_sha256)
            )
            if not digest_ok:
                next_fails = fails + 1
                next_blocked = now + min(300.0, float(2 ** (next_fails - 3))) if next_fails >= 3 else 0.0
                self._ip_failures[ip_key] = (next_fails, next_blocked)
                if next_blocked > now:
                    raise AuthRateLimitedError(next_blocked - now)
                raise InvalidPairingCodeError("Invalid or expired pairing code")

            # One-time code consumed immediately on match
            self._pending_pairing = None
            self._ip_failures.pop(ip_key, None)
            self._prune_expired_sessions(now)

            raw_token = secrets.token_urlsafe(32)
            label = (device_label or "").strip()[:120] or "Mobile browser"
            session_id = f"rem-{secrets.token_hex(6)}"
            entry = {
                "session_id": session_id,
                "token_sha256": _hash_secret(raw_token),
                "label": label,
                "created_at": now,
                "last_seen_at": now,
                "expires_at": now + SESSION_TTL_SEC,
            }
            self._sessions.append(entry)
            self._save()
            return raw_token, {
                "session_id": session_id,
                "label": label,
                "created_at": now,
                "expires_at": entry["expires_at"],
            }

    def verify_session_token(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token:
            return None
        candidate_digest = _hash_secret(raw_token.strip())
        with self._lock:
            now = self._clock()
            pruned = self._prune_expired_sessions(now)
            matched: dict[str, Any] | None = None
            for session in self._sessions:
                if hmac.compare_digest(candidate_digest, str(session.get("token_sha256", ""))):
                    matched = session
                    break
            if matched is None:
                if pruned:
                    self._save()
                return None
            if now - float(matched.get("last_seen_at", 0.0)) >= _SESSION_TOUCH_INTERVAL_SEC:
                matched["last_seen_at"] = now
                self._save()
            elif pruned:
                self._save()
            return {
                "session_id": matched["session_id"],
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
                    self._sessions.pop(idx)
                    self._save()
                    return True
            return False

    def revoke_sessions(self, session_id: str | None = None) -> int:
        with self._lock:
            self._pending_pairing = None
            if session_id:
                before = len(self._sessions)
                self._sessions = [s for s in self._sessions if s.get("session_id") != session_id]
                removed = before - len(self._sessions)
            else:
                removed = len(self._sessions)
                self._sessions = []
            if removed > 0 or session_id is None:
                self._save()
            return removed

    @staticmethod
    def format_session_cookie(raw_token: str, *, secure: bool, clear: bool = False) -> str:
        max_age = 0 if clear else SESSION_TTL_SEC
        val = "" if clear else raw_token
        parts = [f"{COOKIE_NAME}={val}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)
