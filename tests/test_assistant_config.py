"""Golden example of isolated assistant configuration and credential storage."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import assistant_config
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, CliConfig, ProbeResult
from vibebaton.credentials import SUPPORTED_KEYS, list_credential_status, mask_secret, save_credentials


class TestAssistantConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config_path = self.directory / "settings" / "assistant_config.json"
        self.enterContext(patch.object(Path, "home", side_effect=AssertionError("Use an isolated path")))

    def test_round_trip_replaces_complete_json_from_the_same_directory(self) -> None:
        api = ApiConfig(source="team_http", base_url="https://gateway.example.test/v1", model="assistant",
                        effort="low", headers={"X-Client": "studio"})
        probe = ProbeResult(plain=True, sse_text=True, tools=True, stream_tools=False,
                            timestamp="2026-12-06T12:00:00Z", reason="No streamed tool round trip")
        config = AssistantConfig(
            mode="api",
            cli=CliConfig(provider="codex_sub", model="architect", effort="high"),
            api=api,
            probes={
                (api.base_url, api.model): probe,
                (api.base_url, "assistant-mini"): probe,
                ("https://other.example.test/v1", api.model): probe,
            },
            advanced=AdvancedConfig(context_window_tokens=32_000, compact_ratio=0.7, tool_call_cap=25,
                                    max_message_chars=60_000, session_idle_hours=12),
        )
        assistant_config.save(AssistantConfig(mode="cli"), self.config_path)
        previous = self.config_path.read_bytes()
        real_replace = os.replace

        def check_and_replace(temporary: Path, destination: Path) -> None:
            self.assertEqual(destination, self.config_path)
            self.assertNotEqual(temporary, destination)
            self.assertEqual(temporary.parent, destination.parent)
            self.assertEqual(destination.read_bytes(), previous)
            self.assertEqual(json.loads(temporary.read_text(encoding="utf-8")), config.to_dict())
            real_replace(temporary, destination)

        with patch.object(assistant_config.os, "replace", side_effect=check_and_replace) as replace:
            assistant_config.save(config, self.config_path)

        replace.assert_called_once()
        self.assertEqual(assistant_config.load(str(self.config_path)), config)
        stored = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["probes"][api.base_url][api.model], {
            "plain": True, "sse_text": True, "tools": True, "stream_tools": False,
            "timestamp": "2026-12-06T12:00:00Z", "reason": "No streamed tool round trip",
        })
        self.assertEqual(list(self.config_path.parent.iterdir()), [self.config_path])

    def test_the_custom_provider_survives_choosing_another_one_and_reads_older_files(self) -> None:
        address = {"base_url": "https://gateway.example.test/v1", "headers": {"X-Client": "studio"}}
        old = AssistantConfig.from_dict({"mode": "api", "api": {"source": "custom", "model": "a", **address}})
        self.assertEqual(old.to_dict()["custom"], {**address, "models": []})
        document = old.to_dict()
        document["api"] = {"source": "openai_http", "model": "b"}
        other = AssistantConfig.from_dict(document)
        self.assertEqual((other.api.source, other.api.base_url), ("openai_http", ""))
        document = other.to_dict()
        document["api"]["source"] = "custom"
        back = AssistantConfig.from_dict(document)
        self.assertEqual((back.api.base_url, back.api.headers), tuple(address.values()))
        self.assertNotIn("custom", AssistantConfig().to_dict())

    def test_replace_failure_preserves_previous_file_and_removes_temporary_file(self) -> None:
        assistant_config.save(AssistantConfig(mode="cli"), self.config_path)
        previous = self.config_path.read_bytes()

        with patch.object(assistant_config.os, "replace", side_effect=PermissionError("replace failed")):
            with self.assertRaisesRegex(PermissionError, "replace failed"):
                assistant_config.save(AssistantConfig(mode="api"), self.config_path)

        self.assertEqual(self.config_path.read_bytes(), previous)
        self.assertEqual(list(self.config_path.parent.iterdir()), [self.config_path])

    def test_default_path_uses_the_injected_home(self) -> None:
        default_path = self.directory / ".vibebaton" / "assistant_config.json"
        with patch.object(Path, "home", return_value=self.directory):
            self.assertEqual(assistant_config.load(), AssistantConfig())
            self.assertFalse(default_path.parent.exists())
            assistant_config.save(AssistantConfig(mode="cli"))
            self.assertEqual(assistant_config.load(), AssistantConfig(mode="cli"))
        self.assertTrue(default_path.is_file())

    def test_advanced_values_fall_back_individually_for_invalid_input(self) -> None:
        self.config_path.parent.mkdir()
        defaults = AdvancedConfig(context_window_tokens=128_000, compact_ratio=0.8, tool_call_cap=50,
                                  max_message_chars=100_000, session_idle_hours=24)
        cases = {
            "below bounds": (0, 0, -1, 0, 0),
            "above bounds": (10_000_001, 1, 1_001, 1_000_001, 721),
            "invalid types or non-finite": (True, float("nan"), 2.5, "1000", None),
        }
        fields = ("context_window_tokens", "compact_ratio", "tool_call_cap", "max_message_chars", "session_idle_hours")
        for label, values in cases.items():
            with self.subTest(case=label):
                self.config_path.write_text(json.dumps({
                    "mode": "api", "advanced": dict(zip(fields, values)),
                }), encoding="utf-8")

                loaded = assistant_config.load(self.config_path)
                self.assertEqual(loaded.mode, "api")
                self.assertEqual(loaded.advanced, defaults)

        config = AssistantConfig(advanced=AdvancedConfig(context_window_tokens=128, compact_ratio=0.7,
                                                         tool_call_cap=1, max_message_chars=0, session_idle_hours=720))
        assistant_config.save(config, self.config_path)
        self.assertEqual(assistant_config.load(self.config_path).advanced, AdvancedConfig(
            context_window_tokens=128, compact_ratio=0.7, tool_call_cap=1, max_message_chars=100_000,
            session_idle_hours=720,
        ))

    def test_wrong_section_types_and_malformed_json_use_defaults(self) -> None:
        self.config_path.parent.mkdir()
        for raw in ('{"advanced":', '[]', '{"mode": "bad", "api": [], "advanced": null, "probes": "bad"}'):
            with self.subTest(raw=raw):
                self.config_path.write_text(raw, encoding="utf-8")
                self.assertEqual(assistant_config.load(self.config_path), AssistantConfig())

    def test_memory_injection_settings_read_legacy_files_and_accept_zero(self) -> None:
        self.config_path.parent.mkdir()
        legacy = '{"advanced":{"tool_call_cap":7}}'
        self.config_path.write_text(legacy, encoding="utf-8")
        config = assistant_config.load(self.config_path)
        self.assertEqual(config.advanced.tool_call_cap, 7)
        self.assertEqual(config.advanced.memory_inject_chars, 3_000)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), legacy)

        for value, expected in ((0, 0), (20_000, 20_000), (-1, 3_000), (20_001, 3_000), (True, 3_000), ("0", 3_000)):
            with self.subTest(value=value):
                self.config_path.write_text(json.dumps({"advanced": {"memory_inject_chars": value}}), encoding="utf-8")
                self.assertEqual(assistant_config.load(self.config_path).advanced.memory_inject_chars, expected)

        config.advanced.memory_inject_chars = 0
        assistant_config.save(config, self.config_path)
        self.assertEqual(assistant_config.load(self.config_path), config)
        self.assertEqual(list(self.config_path.parent.iterdir()), [self.config_path])

    def test_stored_configuration_redacts_probe_reasons_and_excludes_auth_fields(self) -> None:
        url = "https://gateway.example.test/v1?api-version=example"
        token = "sk-example-credential-1234"
        credentialed_url = "https://user:url-password@gateway.example.test/v1"
        probe = ProbeResult(plain=False, sse_text=False, tools=False, stream_tools=False,
                            timestamp="2026-12-06T12:00:00Z", reason=f"Rejected {token}")
        config = AssistantConfig(
            mode="api",
            api=ApiConfig(base_url=url, headers={"Authorization": f"Bearer {token}", "X-Client": "studio"}),
            probes={(url, "assistant"): probe, (credentialed_url, "assistant"): probe},
        )

        assistant_config.save(config, self.config_path)

        raw = self.config_path.read_text(encoding="utf-8")
        self.assertNotIn(token, raw)
        self.assertNotIn("url-password", raw)
        loaded = assistant_config.load(self.config_path)
        self.assertEqual(loaded.api.base_url, url)
        self.assertEqual(loaded.api.headers, {"X-Client": "studio"})
        self.assertEqual(set(loaded.probes), {(url, "assistant")})
        self.assertEqual(loaded.probes[url, "assistant"].reason, "Rejected [REDACTED]")

    def test_assistant_api_key_uses_the_existing_masked_credential_store(self) -> None:
        key = "VIBEBATON_ASSISTANT_API_KEY"
        secret = "sk-example-credential-5678"
        credentials_path = self.directory / "credentials.json"
        self.assertIn(key, SUPPORTED_KEYS)
        with patch.dict(os.environ):
            os.environ.pop(key, None)
            saved = save_credentials({key: secret}, credentials_path)
            self.assertEqual(saved, list_credential_status(credentials_path))

        self.assertIn({
            "provider_key": key, "configured": True, "source": "local_file", "masked": mask_secret(secret),
        }, saved)
        self.assertNotIn(secret, json.dumps(saved))
        self.assertEqual(json.loads(credentials_path.read_text(encoding="utf-8")), {key: secret})

    def test_show_thinking_defaults_false_round_trips_and_validates(self) -> None:
        self.assertFalse(AssistantConfig().show_thinking)
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        for bad in ("true", 1, None, []):
            self.config_path.write_text(json.dumps({"show_thinking": bad}), encoding="utf-8")
            self.assertFalse(assistant_config.load(self.config_path).show_thinking)

        config = AssistantConfig(mode="cli", show_thinking=True)
        assistant_config.save(config, self.config_path)
        loaded = assistant_config.load(self.config_path)
        self.assertTrue(loaded.show_thinking)
        self.assertTrue(json.loads(self.config_path.read_text(encoding="utf-8"))["show_thinking"])
