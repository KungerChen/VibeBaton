"""Host notifications for run states that need human attention."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, TextIO, TypedDict
from zoneinfo import ZoneInfo

from .cli_runner import windows_system_binary
from .config import NotificationSettings


ATTENTION_CATEGORIES = (
    "waiting_human", "ready_for_final_gate", "failed", "paused", "long_cooldown", "limit_warning", "test",
)
QUIET_HOURS_SILENCED = frozenset({"ready_for_final_gate", "long_cooldown"})
ATTENTION_SEVERITIES = ("warning", "error", "info")

_LOGGER = logging.getLogger(__name__)
_WEBHOOK_HOST_FORMATS = {
    "open.feishu.cn": "feishu",
    "qyapi.weixin.qq.com": "wecom",
    "oapi.dingtalk.com": "dingtalk",
    "hooks.slack.com": "slack",
    "discordapp.com": "discord",
}
# PowerShell treats smart single quotes as string delimiters too.
_POWERSHELL_SINGLE_QUOTES = str.maketrans({quote: quote * 2 for quote in "'\u2018\u2019\u201a\u201b"})


@dataclass
class AttentionEvent:
    run_id: str
    category: str
    severity: str
    title: str
    message: str
    action_hint: str
    milestone_id: str | None = None
    task_id: str | None = None
    created_at: float = field(default_factory=time.time)
    deep_link: str = ""


class ChannelResult(TypedDict):
    channel: str
    ok: bool
    detail: str


@dataclass
class NotificationResult:
    """Delivery outcomes. Dispatched indicates at least one channel attempt."""

    dispatched: bool
    skipped_reason: str | None
    channels: list[ChannelResult]


def resolve_webhook_url(settings: NotificationSettings, credentials_path: Path | None = None) -> str:
    """Look up a webhook in the configuration, environment, then local credential store."""
    url = settings.webhook_url.strip()
    if url:
        return url
    key = settings.webhook_url_env.strip()
    if not key:
        return ""
    url = os.environ.get(key, "").strip()
    if url:
        return url

    from .credentials import _read_local_credentials, default_credentials_path

    try:
        local = _read_local_credentials(default_credentials_path(credentials_path), keys=(key,))
        return local.get(key, "").strip()
    except Exception:
        raise ValueError("Could not read the local webhook credential.") from None


def _webhook_parts(url: str) -> urllib.parse.SplitResult | None:
    try:
        parts = urllib.parse.urlsplit(url)
        if (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.port != 0
            and not any(char.isspace() or char == "\\" for char in parts.netloc)
        ):
            return parts
    except ValueError:
        pass
    return None


def workspace_key(repo_path: str | Path) -> str:
    return hashlib.sha256(str(Path(repo_path).resolve()).encode("utf-8")).hexdigest()[:16]


def build_deep_link(
    run_id: str, *, base_url: str | None = None, workspace_key: str | None = None,
    decision_id: str | None = None, policy_version: str | int | None = None,
) -> str:
    """仅接受 Studio 根地址，缺少可信地址时省略所有定位参数。"""
    route = f"#/run/{urllib.parse.quote(run_id, safe='')}/build"
    parts = _webhook_parts(base_url) if base_url else None
    if (not parts or parts.username is not None or parts.path not in ("", "/")
            or parts.query or parts.fragment):
        return route
    pairs = (("ws", workspace_key), ("decision", decision_id), ("pv", policy_version))
    query = urllib.parse.urlencode([(k, v) for k, v in pairs if v not in (None, "")],
                                   quote_via=urllib.parse.quote)
    return f"{parts.scheme}://{parts.netloc}/{route}" + (f"?{query}" if query else "")


def mask_webhook_url(url: str) -> str:
    """Keep the HTTP(S) scheme and host, with only a placeholder path."""
    parts = _webhook_parts(url)
    if parts is None or not (host := parts.hostname):
        return "***"
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}/***"


def detect_webhook_format(url: str, configured: str = "auto") -> str:
    if configured != "auto":
        return configured

    parts = _webhook_parts(url)
    if parts is None or not (host := parts.hostname):
        return "generic"
    host = host.rstrip(".")
    if host == "larksuite.com" or host.endswith(".larksuite.com"):
        return "feishu"
    if host == "discord.com" and (
        parts.path == "/api/webhooks" or parts.path.startswith("/api/webhooks/")
    ):
        return "discord"
    return _WEBHOOK_HOST_FORMATS.get(host, "generic")


def format_webhook_payload(
    event: AttentionEvent, webhook_url: str, fmt: str = "auto",
) -> dict[str, Any]:
    fmt = detect_webhook_format(webhook_url, fmt)
    if fmt == "generic":
        return {
            "event": "human_attention_required",
            "run_id": event.run_id,
            "category": event.category,
            "severity": event.severity,
            "title": event.title,
            "message": event.message,
            "action_hint": event.action_hint,
            "milestone_id": event.milestone_id,
            "task_id": event.task_id,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.created_at)),
            **({"deep_link": event.deep_link} if event.deep_link else {}),
        }

    text = "\n".join(part for part in (event.title, event.message, event.action_hint, event.deep_link) if part)
    if fmt == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if fmt in ("wecom", "dingtalk"):
        return {"msgtype": "text", "text": {"content": text}}
    if fmt == "slack":
        return {"text": text}
    if fmt == "discord":
        return {"content": text}
    raise ValueError("Unsupported webhook format.")


def _category_enabled(category: str, settings: NotificationSettings) -> bool:
    if category == "limit_warning":
        return settings.on_paused
    if category == "test":
        return True
    if category == "long_cooldown":
        return settings.on_long_cooldown_sec > 0
    return category in ATTENTION_CATEGORIES and bool(getattr(settings, f"on_{category}"))


_FIXED_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?([+-])(\d{2}):(\d{2})$")
_WIN_TZ_MAP = {
    "Asia/Shanghai": "China Standard Time",
    "Asia/Hong_Kong": "China Standard Time",
    "Asia/Singapore": "Singapore Standard Time",
    "Asia/Tokyo": "Tokyo Standard Time",
    "Asia/Seoul": "Korea Standard Time",
    "Asia/Kolkata": "India Standard Time",
    "Australia/Sydney": "AUS Eastern Standard Time",
    "Pacific/Auckland": "New Zealand Standard Time",
    "Europe/London": "GMT Standard Time",
    "Europe/Berlin": "W. Europe Standard Time",
    "Europe/Paris": "Romance Standard Time",
    "America/New_York": "Eastern Standard Time",
    "America/Chicago": "Central Standard Time",
    "America/Denver": "Mountain Standard Time",
    "America/Los_Angeles": "Pacific Standard Time",
}


def _nth_weekday(year: int, month: int, dow_sun0: int, nth: int) -> datetime:
    """Resolve Windows SYSTEMTIME transition rule (dow: 0=Sun..6=Sat, nth: 1..5 where 5=last)."""
    py_wd = (dow_sun0 - 1) % 7
    if nth == 5:
        last = (datetime(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1))
        return last - timedelta(days=(last.weekday() - py_wd) % 7)
    first = datetime(year, month, 1)
    return first + timedelta(days=(py_wd - first.weekday()) % 7 + (nth - 1) * 7)


class _WinRegistryTz(tzinfo):
    def __init__(self, name: str, tzi: bytes) -> None:
        bias, std_bias, dst_bias = struct.unpack_from("<iii", tzi, 0)
        std_date = struct.unpack_from("<8H", tzi, 12)
        dst_date = struct.unpack_from("<8H", tzi, 28)
        self._name = name
        self._std_off = timedelta(minutes=-(bias + std_bias))
        self._dst_off = timedelta(minutes=-(bias + dst_bias))
        self._std_rule = std_date if std_date[1] else None
        self._dst_rule = dst_date if dst_date[1] else None

    def _is_dst(self, dt: datetime | None) -> bool:
        if dt is None or not self._std_rule or not self._dst_rule:
            return False
        sm, sdow, snth, sh, smin = self._std_rule[1], self._std_rule[2], self._std_rule[3], self._std_rule[4], self._std_rule[5]
        dm, ddow, dnth, dh, dmin = self._dst_rule[1], self._dst_rule[2], self._dst_rule[3], self._dst_rule[4], self._dst_rule[5]
        std_t = _nth_weekday(dt.year, sm, sdow, snth).replace(hour=sh, minute=smin)
        dst_t = _nth_weekday(dt.year, dm, ddow, dnth).replace(hour=dh, minute=dmin)
        naive = dt.replace(tzinfo=None)
        return dst_t <= naive < std_t if dst_t < std_t else (naive >= dst_t or naive < std_t)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self._dst_off if self._is_dst(dt) else self._std_off

    def dst(self, dt: datetime | None) -> timedelta:
        return (self._dst_off - self._std_off) if self._is_dst(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return self._name


def resolve_timezone(name: str) -> tzinfo | None:
    """Resolve empty -> local, IANA via ZoneInfo, UTC/GMT/±HH:MM, or Windows registry fallback."""
    if name == "":
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        pass
    if name in ("UTC", "Etc/UTC", "GMT", "Etc/GMT"):
        return timezone.utc
    if match := _FIXED_OFFSET_RE.match(name):
        sign = 1 if match.group(1) == "+" else -1
        hours, mins = int(match.group(2)), int(match.group(3))
        if hours <= 23 and mins <= 59:
            return timezone(timedelta(hours=hours, minutes=mins) * sign)
    if sys.platform == "win32" and (win_name := _WIN_TZ_MAP.get(name)):
        try:
            import winreg

            key_path = rf"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Time Zones\{win_name}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                tzi, _ = winreg.QueryValueEx(key, "TZI")
            if isinstance(tzi, (bytes, bytearray)) and len(tzi) >= 44:
                return _WinRegistryTz(name, bytes(tzi))
        except OSError:
            pass
    raise ValueError(f"Invalid or unsupported timezone: {name}")


def is_quiet_hours(settings: NotificationSettings, now: datetime | None = None) -> bool:
    """按本地或指定时区判断左闭右开区间，时区不可用时照常提醒。"""
    try:
        start, end = settings.quiet_hours_start, settings.quiet_hours_end
        if settings.quiet_hours_enabled is not True or start == end:
            return False
        zone = resolve_timezone(settings.quiet_hours_timezone)
        instant = now if now is not None else datetime.now(timezone.utc)
        minute = instant.astimezone(zone).strftime("%H:%M")
        if start < end:
            return start <= minute < end
        return minute >= start or minute < end
    except Exception:
        return False


def should_notify(
    category: str, settings: NotificationSettings, wait_sec: float | None = None, *, now: datetime | None = None,
) -> bool:
    """Check category preferences and the duration of a pending cooldown."""
    if not settings.enabled or not _category_enabled(category, settings):
        return False
    if category == "long_cooldown" and not (wait_sec is not None and wait_sec >= settings.on_long_cooldown_sec):
        return False
    return category not in QUIET_HOURS_SILENCED or not is_quiet_hours(settings, now)


def build_toast_script(title: str, message: str) -> str:
    """Embed notification text as literal PowerShell strings."""
    title = title.translate(_POWERSHELL_SINGLE_QUOTES)
    message = message.translate(_POWERSHELL_SINGLE_QUOTES)
    return f"""Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$icon = New-Object System.Windows.Forms.NotifyIcon
try {{
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.BalloonTipTitle = '{title}'
    $icon.BalloonTipText = '{message}'
    $icon.Visible = $true
    $icon.ShowBalloonTip(5000)
    Start-Sleep -Milliseconds 5000
}} finally {{
    $icon.Dispose()
}}
"""


def _start_windows_toast(title: str, message: str) -> bool:
    encoded_script = base64.b64encode(build_toast_script(title, message).encode("utf-16le"))
    try:
        subprocess.Popen(
            [windows_system_binary("powershell.exe"), "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand",
             encoded_script.decode("ascii")],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        return False
    return True


_DEFAULT_URLOPEN = urllib.request.urlopen


class _WebhookRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if (
            urllib.parse.urlsplit(newurl).scheme.lower() not in ("http", "https")
            or _webhook_parts(newurl) is None
        ):
            if fp is not None and hasattr(fp, "close"):
                fp.close()
            raise ValueError("Webhook redirected to an unsupported URL.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _post_webhook(url: str, payload: dict[str, Any], timeout: float) -> None:
    if _webhook_parts(url) is None:
        raise ValueError("Invalid HTTP(S) webhook URL.")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    open_url = (
        urllib.request.build_opener(_WebhookRedirectHandler()).open
        if urllib.request.urlopen is _DEFAULT_URLOPEN
        else urllib.request.urlopen
    )
    try:
        with open_url(request, timeout=timeout) as response:
            final_url = getattr(response, "geturl", lambda: None)()
            if isinstance(final_url, str) and final_url and _webhook_parts(final_url) is None:
                raise ValueError("Webhook redirected to an unsupported URL.")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise


def _failed_channel(channel: str, detail: str) -> ChannelResult:
    try:
        _LOGGER.warning("%s notification failed (%s)", channel, detail)
    except Exception:
        # Keep delivery outcomes available if a logging handler fails.
        pass
    return {"channel": channel, "ok": False, "detail": detail}


class AttentionNotifier:
    def __init__(
        self,
        credentials_path: Path | None = None,
        http_sender: Callable[[str, dict[str, Any], float], None] | None = None,
        toast_runner: Callable[[str, str], None] | None = None,
        bell_stream: TextIO | None = None,
        platform: str | None = None,
    ) -> None:
        self._credentials_path = credentials_path
        self._http_sender = http_sender if http_sender is not None else _post_webhook
        self._toast_runner = toast_runner
        self._bell_stream = bell_stream if bell_stream is not None else sys.stdout
        self._platform = platform if platform is not None else sys.platform

    def notify(self, event: AttentionEvent, settings: NotificationSettings) -> NotificationResult:
        """Deliver an event. Callers qualify cooldown duration with should_notify first."""
        if not settings.enabled:
            return NotificationResult(False, "disabled", [])
        if not _category_enabled(event.category, settings):
            return NotificationResult(False, "category_disabled", [])

        channels: list[ChannelResult] = []
        if settings.webhook_url or settings.webhook_url_env:
            channels.append(self._notify_webhook(event, settings))
        if settings.desktop_toast:
            channels.append(self._notify_toast(event))
        if settings.terminal_bell:
            channels.append(self._notify_bell())

        dispatched = any(not channel["detail"].startswith("skipped:") for channel in channels)
        return NotificationResult(dispatched, None if dispatched else "no_channels", channels)

    def _notify_webhook(self, event: AttentionEvent, settings: NotificationSettings) -> ChannelResult:
        masked_url = ""
        try:
            url = resolve_webhook_url(settings, self._credentials_path)
            if not url:
                return {"channel": "webhook", "ok": True, "detail": "skipped: URL not configured"}
            if _webhook_parts(url) is None:
                return _failed_channel("webhook", "invalid HTTP(S) webhook URL")
            masked_url = mask_webhook_url(url)
            payload = format_webhook_payload(event, url, settings.webhook_format)
            self._http_sender(url, payload, settings.webhook_timeout_sec)
        except Exception:
            detail = f"delivery failed to {masked_url}" if masked_url else "could not resolve webhook URL"
            return _failed_channel("webhook", detail)
        return {"channel": "webhook", "ok": True, "detail": f"sent to {masked_url}"}

    def _notify_toast(self, event: AttentionEvent) -> ChannelResult:
        if self._platform != "win32":
            return {"channel": "desktop_toast", "ok": True, "detail": "skipped: not windows"}
        try:
            if self._toast_runner is None:
                started = _start_windows_toast(event.title, event.message)
            else:
                self._toast_runner(event.title, event.message)
                started = True
        except Exception:
            return _failed_channel("desktop_toast", "could not start toast")
        detail = "started" if started else "skipped: powershell unavailable"
        return {"channel": "desktop_toast", "ok": True, "detail": detail}

    def _notify_bell(self) -> ChannelResult:
        try:
            if not self._bell_stream.isatty():
                return {"channel": "terminal_bell", "ok": True, "detail": "skipped: not a TTY"}
            self._bell_stream.write("\a")
            self._bell_stream.flush()
        except Exception:
            return _failed_channel("terminal_bell", "could not write terminal bell")
        return {"channel": "terminal_bell", "ok": True, "detail": "rang"}
