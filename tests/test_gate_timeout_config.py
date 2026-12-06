"""Configurable gate command timeout: policies.gate_timeout_sec."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton.config import HotReloadConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateSuiteResult


class GateTimeoutConfigTests(unittest.TestCase):
    def test_default_keeps_previous_1800_seconds(self) -> None:
        self.assertEqual(parse_config_dict({}).policies.gate_timeout_sec, 1800)

    def test_custom_value_is_read(self) -> None:
        cfg = parse_config_dict({"policies": {"gate_timeout_sec": 3600}})
        self.assertEqual(cfg.policies.gate_timeout_sec, 3600)

    def test_non_positive_value_is_rejected(self) -> None:
        for bad in (0, -5):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "gate_timeout_sec"):
                parse_config_dict({"policies": {"gate_timeout_sec": bad}})


class EngineGateTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_engine_passes_configured_timeout_to_gate_suite(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config_path = repo / "baton.json"
        config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"gate_timeout_sec": 4200},
        }), encoding="utf-8")
        engine = OrchestrationEngine(repo, HotReloadConfig(config_path), StateStore(repo / "state.sqlite"))
        with patch("vibebaton.engine.run_gate_suite", return_value=GateSuiteResult(True, [])) as suite:
            await engine._run_gates("run-x", "task", "T1", ["echo ok"], repo, defer_pass_receipts=True)
        self.assertEqual(suite.call_args.kwargs["timeout_sec"], 4200)


if __name__ == "__main__":
    unittest.main()
