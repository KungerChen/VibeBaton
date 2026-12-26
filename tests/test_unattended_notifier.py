"""Phase 33 §2 / §6: marked-run stop notices and offline channel payloads."""

from __future__ import annotations

import io
import unittest
from typing import Any
from unittest.mock import patch

from vibebaton.config import NotificationSettings
from vibebaton.notifier import AttentionEvent, AttentionNotifier, format_webhook_payload
from vibebaton.unattended import unattended_message


_WEBHOOK_URL = "https://alerts.example.invalid/private-path?token=private-query"
_REVIEW_HINT = "Review and resolve the blocker in Studio."
_VENDOR_URLS = {
    "feishu": "https://open.feishu.cn/open-apis/bot/v2/hook/placeholder",
    "wecom": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=placeholder",
    "dingtalk": "https://oapi.dingtalk.com/robot/send?access_token=placeholder",
    "slack": "https://hooks.slack.com/services/placeholder",
    "discord": "https://discord.com/api/webhooks/placeholder",
}


class FakeHttpSender:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], float]] = []

    def __call__(self, url: str, payload: dict[str, Any], timeout: float) -> None:
        self.calls.append((url, payload, timeout))


class FakeToastRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, title: str, message: str) -> None:
        self.calls.append((title, message))


class FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _event(
    category: str,
    reason: str,
    action_hint: str = _REVIEW_HINT,
    *,
    severity: str = "warning",
    title: str = "Human decision required",
) -> AttentionEvent:
    message, hint = unattended_message(category, reason, action_hint)
    return AttentionEvent(
        run_id="run-unattended",
        category=category,
        severity=severity,
        title=title,
        message=message,
        action_hint=hint,
        milestone_id="M1",
        task_id="T1",
        created_at=1_700_000_000.0,
    )


def _vendor_text(event: AttentionEvent) -> str:
    return "\n".join(part for part in (event.title, event.message, event.action_hint) if part)


def _vendor_payload(fmt: str, event: AttentionEvent) -> dict[str, Any]:
    text = _vendor_text(event)
    if fmt == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if fmt in ("wecom", "dingtalk"):
        return {"msgtype": "text", "text": {"content": text}}
    if fmt == "slack":
        return {"text": text}
    if fmt == "discord":
        return {"content": text}
    raise AssertionError(fmt)


def _payload_text(payload: dict[str, Any]) -> str:
    if "content" in payload and isinstance(payload["content"], dict):
        return payload["content"]["text"]
    if "text" in payload and isinstance(payload["text"], dict):
        return payload["text"]["content"]
    return payload.get("text", payload.get("content", ""))


class UnattendedMessageTests(unittest.TestCase):
    def test_quota_parking_keeps_seat_and_cause(self) -> None:
        for reason in (
            "执行席位冷却超时，没有可用的已授权备用。请恢复额度或调整席位后继续。",
            "审核席位余额耗尽，没有可用的已授权备用。请恢复额度或调整席位后继续。",
        ):
            message, hint = unattended_message("waiting_human", reason, "Review and resolve the blocker in Studio.")
            self.assertEqual(message, f"无人值守运行已停下：{reason}")
            self.assertIn("处理前不会自动派发", hint)
            self.assertTrue(hint.endswith("Review and resolve the blocker in Studio."))

    def test_limit_pause_requires_raising_every_reached_limit(self) -> None:
        message, hint = unattended_message("paused", "Run limit reached: 5 of 5 model invocations used.", "")
        self.assertIn("5 of 5", message)
        self.assertIn("任何自动机制都不会恢复", hint)
        self.assertIn("高于实际用量", hint)

    def test_failed_states_no_automatic_retry(self) -> None:
        message, hint = unattended_message("failed", "诊断结论不确定", "Inspect the failure.")
        self.assertEqual(message, "无人值守运行已停下：诊断结论不确定")
        self.assertIn("不会自动重试", hint)
        self.assertIn("Inspect the failure.", hint)

    def test_final_gate_stays_human(self) -> None:
        _, hint = unattended_message("ready_for_final_gate", "All milestones passed.", "")
        self.assertIn("由人确认", hint)
        self.assertNotIn("  ", hint)

    def test_blank_reason_is_explicit(self) -> None:
        message, _ = unattended_message("waiting_human", "  ", "")
        self.assertEqual(message, "无人值守运行已停下：未记录具体原因")

    def test_other_categories_unchanged(self) -> None:
        for category in ("long_cooldown", "limit_warning", "test", "unknown"):
            self.assertEqual(unattended_message(category, "msg", "hint"), ("msg", "hint"))


class UnattendedChannelPayloadTests(unittest.TestCase):
    SCENARIOS = (
        (
            "waiting_human",
            "执行席位冷却超时，没有可用的已授权备用。请恢复额度或调整席位后继续。",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("执行席位", "冷却超时", "已授权备用", "请恢复额度或调整席位后继续", "处理前不会自动派发"),
        ),
        (
            "waiting_human",
            "审核席位余额耗尽，没有可用的已授权备用。请恢复额度或调整席位后继续。",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("审核席位", "余额耗尽", "已授权备用", "请恢复额度或调整席位后继续", "处理前不会自动派发"),
        ),
        (
            "waiting_human",
            "认证过期。Provider authentication expired for codex_sub. Run `codex login`, then approve to continue.",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("认证过期", "codex login", "处理前不会自动派发"),
        ),
        (
            "waiting_human",
            "修复额度已用完",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("修复额度已用完", "处理前不会自动派发"),
        ),
        (
            "waiting_human",
            "Could not start gate `check`: missing binary",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("missing binary", "处理前不会自动派发"),
        ),
        (
            "waiting_human",
            "Merge conflict attempts exhausted",
            _REVIEW_HINT,
            "warning",
            "Human decision required",
            ("attempts exhausted", "处理前不会自动派发"),
        ),
        (
            "paused",
            "Run limit reached: 5 of 5 model invocations used.",
            "Raise all reached limits above cumulative usage and resume manually.",
            "warning",
            "Phase limit reached",
            ("5 of 5", "任何自动机制都不会恢复", "高于实际用量"),
        ),
        (
            "paused",
            "整期用量已触顶（max_invocations, max_reworks），请调高所有已触顶的上限后手动继续。",
            "调高所有已触顶的上限后手动继续。",
            "warning",
            "Run limit reached",
            ("整期用量已触顶", "max_invocations", "max_reworks", "任何自动机制都不会恢复", "高于实际用量"),
        ),
        (
            "failed",
            "诊断结论不确定。执行失败。",
            "",
            "error",
            "运行失败",
            ("诊断结论不确定", "不会自动重试", "保留的诊断"),
        ),
        (
            "failed",
            "本期剩余自动处理次数不足，未重试本批节点。",
            "",
            "error",
            "运行失败",
            ("剩余自动处理次数不足", "不会自动重试"),
        ),
        (
            "failed",
            "修复已停止，请核对回执和节点状态。",
            "",
            "error",
            "运行失败",
            ("修复已停止", "核对回执和节点状态", "不会自动重试"),
        ),
        (
            "ready_for_final_gate",
            "All milestones passed.",
            "",
            "info",
            "Ready for final gate",
            ("All milestones passed.", "由人确认", "中途发生了什么"),
        ),
    )

    def test_generic_and_vendor_webhook_payloads_carry_reason_and_recovery(self) -> None:
        for category, reason, hint, severity, title, needles in self.SCENARIOS:
            with self.subTest(category=category, reason=reason):
                event = _event(category, reason, hint, severity=severity, title=title)
                generic = format_webhook_payload(event, _WEBHOOK_URL, "generic")
                self.assertEqual(generic, {
                    "event": "human_attention_required",
                    "run_id": "run-unattended",
                    "category": category,
                    "severity": severity,
                    "title": event.title,
                    "message": event.message,
                    "action_hint": event.action_hint,
                    "milestone_id": "M1",
                    "task_id": "T1",
                    "timestamp": "2023-11-14T22:13:20Z",
                })
                fields = "\n".join((generic["message"], generic["action_hint"]))
                for needle in (*needles, hint):
                    if needle:
                        self.assertIn(needle, fields)
                for fmt, url in _VENDOR_URLS.items():
                    payload = format_webhook_payload(event, url)
                    self.assertEqual(payload, _vendor_payload(fmt, event))
                    text = _payload_text(payload)
                    for needle in (*needles, hint):
                        if needle:
                            self.assertIn(needle, text)

    def test_offline_channels_deliver_reason_and_recovery(self) -> None:
        http_sender, toast_runner, bell_stream = FakeHttpSender(), FakeToastRunner(), FakeTty()
        notifier = AttentionNotifier(
            http_sender=http_sender,
            toast_runner=toast_runner,
            bell_stream=bell_stream,
            platform="win32",
        )
        settings = NotificationSettings(webhook_url=_WEBHOOK_URL, webhook_timeout_sec=2.5)
        event = _event(
            "waiting_human",
            "审核席位余额耗尽，没有可用的已授权备用。请恢复额度或调整席位后继续。",
        )
        with patch("vibebaton.notifier.subprocess.Popen") as popen:
            result = notifier.notify(event, settings)
        popen.assert_not_called()
        self.assertTrue(result.dispatched)
        self.assertEqual(result.channels, [
            {"channel": "webhook", "ok": True, "detail": "sent to https://alerts.example.invalid/***"},
            {"channel": "desktop_toast", "ok": True, "detail": "started"},
            {"channel": "terminal_bell", "ok": True, "detail": "rang"},
        ])
        self.assertEqual(http_sender.calls, [(_WEBHOOK_URL, format_webhook_payload(event, _WEBHOOK_URL), 2.5)])
        sent = http_sender.calls[0][1]
        self.assertIn("审核席位余额耗尽", sent["message"])
        self.assertIn("处理前不会自动派发", sent["action_hint"])
        self.assertIn(_REVIEW_HINT, sent["action_hint"])
        self.assertEqual(toast_runner.calls, [(event.title, event.message)])
        self.assertIn("无人值守运行已停下", toast_runner.calls[0][1])
        self.assertEqual(bell_stream.getvalue(), "\a")

    def test_offline_webhook_delivery_uses_each_detected_vendor_format(self) -> None:
        event = _event(
            "waiting_human",
            "执行席位冷却超时，没有可用的已授权备用。请恢复额度或调整席位后继续。",
        )
        for fmt, url in _VENDOR_URLS.items():
            with self.subTest(fmt=fmt):
                sender = FakeHttpSender()
                notifier = AttentionNotifier(http_sender=sender, platform="linux")
                settings = NotificationSettings(
                    webhook_url=url, desktop_toast=False, terminal_bell=False,
                )
                result = notifier.notify(event, settings)
                self.assertTrue(result.dispatched)
                (sent_url, payload, _), = sender.calls
                self.assertEqual(sent_url, url)
                self.assertEqual(payload, _vendor_payload(fmt, event))
                text = _payload_text(payload)
                self.assertIn("执行席位冷却超时", text)
                self.assertIn("没有可用的已授权备用", text)
                self.assertIn("处理前不会自动派发", text)
                self.assertIn(_REVIEW_HINT, text)

    def test_unmarked_notification_payload_stays_verbatim(self) -> None:
        event = AttentionEvent(
            run_id="run-legacy",
            category="waiting_human",
            severity="warning",
            title="Human decision required",
            message="The run is waiting for your review.",
            action_hint=_REVIEW_HINT,
            created_at=1_700_000_000.0,
        )
        for fmt, url in (("generic", _WEBHOOK_URL), *_VENDOR_URLS.items()):
            with self.subTest(fmt=fmt):
                payload = format_webhook_payload(event, url)
                if fmt == "generic":
                    self.assertEqual(payload["message"], event.message)
                    self.assertEqual(payload["action_hint"], event.action_hint)
                else:
                    self.assertEqual(_payload_text(payload), _vendor_text(event))
                self.assertNotIn("无人值守运行已停下", repr(payload))


if __name__ == "__main__":
    unittest.main()
