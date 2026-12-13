import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibebaton import studio_settings
from vibebaton.credential_verify import verify_credential

WORKSPACE = "wrkspc_01AbCdEfGhJkLmNp"


class AnthropicWorkspaceSettingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds = Path(self.tmp.name) / "credentials.json"

    def test_saves_validates_clears_and_keeps_the_scan_cache_setting(self) -> None:
        studio_settings.save(self.creds, 30)
        self.assertEqual(studio_settings.save_anthropic_workspace_id(self.creds, f"  {WORKSPACE} "), WORKSPACE)
        self.assertEqual(studio_settings.load_anthropic_workspace_id(self.creds), WORKSPACE)
        self.assertEqual(
            studio_settings.load(self.creds),
            {"cli_scan_cache_minutes": 30, "show_console_on_launch": False},
        )
        # Saving the scan cache later keeps the workspace ID in the same file.
        studio_settings.save(self.creds, 5)
        self.assertEqual(studio_settings.load_anthropic_workspace_id(self.creds), WORKSPACE)
        for bad in ("wrkspc_", "workspace_123456789", "wrkspc_bad id 1234", 42, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                studio_settings.save_anthropic_workspace_id(self.creds, bad)
        self.assertEqual(studio_settings.save_anthropic_workspace_id(self.creds, ""), "")
        self.assertEqual(studio_settings.load_anthropic_workspace_id(self.creds), "")
        self.assertEqual(json.loads(studio_settings.settings_path(self.creds).read_text(encoding="utf-8")),
                         {"cli_scan_cache_minutes": 5})

    def test_header_goes_only_to_the_claude_api_and_never_overrides_the_caller(self) -> None:
        studio_settings.save_anthropic_workspace_id(self.creds, WORKSPACE)
        header = {"anthropic-workspace-id": WORKSPACE}
        self.assertEqual(studio_settings.anthropic_workspace_headers(
            "https://api.anthropic.com/v1/chat/completions", self.creds), header)
        self.assertEqual(studio_settings.anthropic_workspace_headers(
            "https://API.Anthropic.com/v1/models", self.creds, {"Content-Type": "x"}), header)
        for url in ("https://api.openai.com/v1/models", "https://api.anthropic.com.evil.test/v1", "not a url"):
            with self.subTest(url=url):
                self.assertEqual(studio_settings.anthropic_workspace_headers(url, self.creds), {})
        self.assertEqual(studio_settings.anthropic_workspace_headers(
            "https://api.anthropic.com/v1/models", self.creds, {"Anthropic-Workspace-Id": "wrkspc_other12345"}), {})

    def test_the_key_check_sends_the_workspace_for_api_keys_but_not_for_the_oauth_token(self) -> None:
        self.creds.write_text(json.dumps({"ANTHROPIC_API_KEY": "sk-ant-test-0123456789",
                                          "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat-test-0123456789"}), encoding="utf-8")
        studio_settings.save_anthropic_workspace_id(self.creds, WORKSPACE)
        requests = []

        def opener(request, timeout):
            requests.append(request)
            return 200, ""

        environ = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_OAUTH_TOKEN"))}
        with mock.patch.dict("os.environ", environ, clear=True):
            for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
                self.assertEqual(verify_credential(key, cfg=None, credentials_path=self.creds,
                                                   opener=opener)["status"], "valid")
        api_key, oauth = requests
        self.assertEqual(api_key.get_header("Anthropic-workspace-id"), WORKSPACE)
        self.assertIsNone(oauth.get_header("Anthropic-workspace-id"))


if __name__ == "__main__":
    unittest.main()
