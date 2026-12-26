import hashlib
import json
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from vibebaton.config import NotificationSettings, parse_config_dict
from vibebaton.notifier import (
    AttentionEvent, build_deep_link, format_webhook_payload, is_quiet_hours, should_notify, workspace_key,
)


def cases(name):
    return json.loads((Path(__file__).parent / "fixtures" / f"{name}_cases.json").read_text(encoding="utf-8"))


class TestNotificationContract(unittest.TestCase):
    def test_quiet_hours_cases(self):
        examples = cases("quiet_hours")
        try:
            for name in sorted({case["timezone"] for case in examples}):
                ZoneInfo(name)
        except ZoneInfoNotFoundError:
            self.skipTest(f"本机缺少共享样例所需的时区数据 {name}")
        for case in examples:
            with self.subTest(name=case["name"]):
                settings = NotificationSettings(
                    quiet_hours_enabled=case["enabled"], quiet_hours_timezone=case["timezone"],
                    quiet_hours_start=case["start"], quiet_hours_end=case["end"],
                )
                now = datetime.fromisoformat(case["now_utc"])
                self.assertEqual(should_notify(case["category"], settings, 300, now=now),
                                 not case["expect_silenced"])

    def test_local_midnight_without_zone_database(self):
        settings = NotificationSettings(quiet_hours_enabled=True)
        for hour, expected in ((21, False), (22, True), (0, True), (7, True), (8, False)):
            now = datetime(2026, 1, 15, hour).astimezone()
            self.assertEqual(is_quiet_hours(settings, now), expected)
            for category in ("ready_for_final_gate", "long_cooldown"):
                self.assertEqual(should_notify(category, settings, 300, now=now), not expected)
            for category in ("waiting_human", "failed", "paused", "limit_warning", "test"):
                self.assertTrue(should_notify(category, settings, now=now))
        midnight = datetime(2026, 1, 15).astimezone()
        settings.quiet_hours_timezone = "Missing/Invalid"
        self.assertFalse(is_quiet_hours(settings, midnight))
        settings.quiet_hours_timezone = ""
        settings.quiet_hours_end = settings.quiet_hours_start
        self.assertFalse(is_quiet_hours(settings, midnight))

    def test_legacy_and_invalid_config(self):
        old = parse_config_dict({"notifications": {"on_paused": False}}).notifications
        self.assertEqual(old, NotificationSettings(on_paused=False))
        self.assertFalse(old.quiet_hours_enabled)
        for field in ("quiet_hours_start", "quiet_hours_end"):
            for value in ("9:00", "24:00", "12:60", "00:00:00", 0):
                with self.assertRaisesRegex(ValueError, field):
                    parse_config_dict({"notifications": {field: value}})

    def test_deep_link_cases(self):
        key = workspace_key(Path(__file__).parent / "..")
        self.assertEqual(key, hashlib.sha256(str(Path(__file__).resolve().parents[1]).encode()).hexdigest()[:16])
        for case in cases("deep_link"):
            with self.subTest(name=case["name"]):
                link = build_deep_link(**case["args"])
                self.assertEqual(link, case["expected"])
                self.assertNotRegex(link, r"\b[A-Za-z]:/|\\")
        for base in (r"C:\repo", "https://user:secret@studio", "https://studio/?pair=secret", "https://a/hook/key"):
            self.assertEqual(build_deep_link("r", base_url=base, workspace_key=key), "#/run/r/build")

    def test_webhook_links(self):
        link = build_deep_link("r", base_url="https://studio.example")
        event = AttentionEvent("r", "failed", "error", "title", "message", "hint", deep_link=link)
        self.assertEqual(format_webhook_payload(event, "", "generic")["deep_link"], link)
        for fmt in ("feishu", "wecom", "dingtalk", "slack", "discord"):
            self.assertIn(link, json.dumps(format_webhook_payload(event, "", fmt)))
