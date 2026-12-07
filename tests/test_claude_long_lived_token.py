"""Claude Code long-lived token (`claude setup-token`): stored like other keys, injected only into claude_sub calls."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import credentials
from vibebaton.cli_runner import CLIResult, invoke_provider
from vibebaton.config import ProviderConfig
from vibebaton.credentials import SUPPORTED_KEYS, list_credential_status, save_credentials

KEY = "CLAUDE_CODE_OAUTH_TOKEN"
TOKEN = "sk-ant-oat01-" + "x" * 40


class ClaudeTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials_path = self.directory / ".vibebaton" / "credentials.json"
        self.enterContext(patch.dict(os.environ))
        for key in SUPPORTED_KEYS:
            os.environ.pop(key, None)

    def _invoke(self, provider_name: str) -> dict[str, object]:
        seen: dict[str, object] = {}

        async def executor(provider, **kwargs):
            seen.update(kwargs)
            return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0.0, command=[])

        provider = ProviderConfig(name=provider_name, command=["claude", "-p"])
        asyncio.run(invoke_provider(
            provider, prompt="hi", model="sonnet", effort=None, output_file=self.directory / "o.json",
            cwd=self.directory, credentials_path=self.credentials_path, cli_executor=executor,
            prompt_file=self.directory / "p.md", extra_env={"VIBEBATON_ROLE": "x"},
        ))
        return seen

    def test_the_token_is_a_supported_masked_key(self) -> None:
        self.assertIn(KEY, SUPPORTED_KEYS)
        status = {s["provider_key"]: s for s in save_credentials({KEY: TOKEN}, self.credentials_path)}
        self.assertTrue(status[KEY]["configured"])
        self.assertNotIn(TOKEN, status[KEY]["masked"])
        listed = {s["provider_key"] for s in list_credential_status(self.credentials_path)}
        self.assertIn(KEY, listed)

    def test_claude_calls_get_the_stored_token_and_others_do_not(self) -> None:
        save_credentials({KEY: TOKEN}, self.credentials_path)
        env = self._invoke("claude_sub")["extra_env"]
        self.assertEqual(env[KEY], TOKEN)
        self.assertEqual(env["VIBEBATON_ROLE"], "x")
        self.assertNotIn(KEY, self._invoke("codex_sub")["extra_env"])

    def test_without_a_token_nothing_is_added(self) -> None:
        self.assertEqual(self._invoke("claude_sub")["extra_env"], {"VIBEBATON_ROLE": "x"})

    def test_an_environment_token_wins_and_is_not_overridden(self) -> None:
        save_credentials({KEY: TOKEN}, self.credentials_path)
        os.environ[KEY] = "from-env"
        self.assertNotIn(KEY, self._invoke("claude_sub")["extra_env"])

    def test_the_token_is_optional_for_readiness_and_used_by_the_auth_check(self) -> None:
        calls: list[dict[str, str]] = []

        def fake_run(args, **kwargs):
            calls.append(dict(kwargs["env"]))
            return subprocess.CompletedProcess(args, 0)

        provider = ProviderConfig(name="claude_sub", command=[sys.executable])
        with patch.object(credentials.subprocess, "run", side_effect=fake_run):
            ok, _ = credentials._check_cli(provider, 5.0)
            self.assertTrue(ok)
            self.assertNotIn(KEY, calls[-1])
            ok, _ = credentials._check_cli(provider, 5.0, extra_env={KEY: TOKEN})
            self.assertTrue(ok)
            self.assertEqual(calls[-1][KEY], TOKEN)
        self.assertEqual(credentials.PROVIDER_KEY_MAP.get("claude_sub", ()), ())


if __name__ == "__main__":
    unittest.main()
