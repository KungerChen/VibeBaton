import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vibebaton.config import ProviderConfig
from vibebaton.credential_verify import _SafeRedirectHandler, _open, verify_credential

SECRET = "sk-test-verify-0123456789abcdef"


class CredentialVerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds = Path(self.tmp.name) / "credentials.json"
        self.creds.write_text(json.dumps({"OPENAI_API_KEY": SECRET, "ANTHROPIC_API_KEY": SECRET,
                                          "GEMINI_API_KEY": SECRET}), encoding="utf-8")
        # Keys in the environment would win over the local file; keep this test on the file.
        environ = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_OAUTH_TOKEN"))}
        patcher = mock.patch.dict("os.environ", environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.requests: list = []

    def opener(self, code: int, body: str = ""):
        def open_(request, timeout):
            self.requests.append(request)
            return code, body
        return open_

    def verify(self, key: str, code: int = 200, cfg=None, body: str = ""):
        return verify_credential(key, cfg=cfg, credentials_path=self.creds,
                                 assistant_path=Path(self.tmp.name) / "assistant.json", opener=self.opener(code, body))

    def test_status_follows_the_http_code_and_never_carries_the_key(self) -> None:
        cases = {200: ("valid", ""), 401: ("invalid", "rejected"), 403: ("invalid", "rejected"),
                 429: ("unknown", "rate_limited"), 500: ("unknown", "unexpected_status")}
        for code, (status, reason) in cases.items():
            result = self.verify("OPENAI_API_KEY", code)
            self.assertEqual((result["status"], result["http_status"], result["reason"]), (status, code, reason))
            self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(self.requests[0].full_url, "https://api.openai.com/v1/models")
        self.assertEqual(self.requests[0].get_method(), "GET")
        self.assertTrue(self.requests[0].get_header("User-agent").startswith("VibeBaton/"))

    def test_an_unscoped_anthropic_key_is_reported_as_needing_a_workspace(self) -> None:
        body = '{"error":{"type":"invalid_request_error","message":"...must include the anthropic-workspace-id header"}}'
        result = self.verify("ANTHROPIC_API_KEY", 400, body=body)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "workspace_required"))
        self.assertNotIn("anthropic-workspace-id", json.dumps(result))

    def test_each_service_gets_its_own_header(self) -> None:
        self.verify("ANTHROPIC_API_KEY")
        self.verify("GEMINI_API_KEY")
        anthropic, google = self.requests
        self.assertEqual(anthropic.get_header("X-api-key"), SECRET)
        self.assertEqual(anthropic.get_header("Anthropic-version"), "2023-06-01")
        self.assertEqual(google.get_header("X-goog-api-key"), SECRET)
        self.assertIsNone(google.get_header("Authorization"))

    def test_an_http_provider_in_baton_toml_wins_over_the_known_service(self) -> None:
        cfg = SimpleNamespace(providers={"gemini_http": ProviderConfig(
            name="gemini_http", type="http", base_url="https://example.invalid/v1beta/openai/",
            api_key_env="GEMINI_API_KEY")})
        self.verify("GEMINI_API_KEY", cfg=cfg)
        self.assertEqual(self.requests[0].full_url, "https://example.invalid/v1beta/openai/models")
        self.assertEqual(self.requests[0].get_header("Authorization"), f"Bearer {SECRET}")

    def test_a_bearer_provider_on_the_claude_api_also_sends_the_version_header(self) -> None:
        cfg = SimpleNamespace(providers={"anthropic_http": ProviderConfig(
            name="anthropic_http", type="http", base_url="https://api.anthropic.com/v1",
            api_key_env="ANTHROPIC_API_KEY")})
        self.verify("ANTHROPIC_API_KEY", cfg=cfg)
        self.verify("OPENAI_API_KEY")
        anthropic, openai = self.requests
        self.assertEqual(anthropic.get_header("Authorization"), f"Bearer {SECRET}")
        self.assertEqual(anthropic.get_header("Anthropic-version"), "2023-06-01")
        self.assertIsNone(openai.get_header("Anthropic-version"))

    def test_a_baton_toml_provider_sends_its_own_headers_with_the_check(self) -> None:
        cfg = SimpleNamespace(providers={"anthropic_http": ProviderConfig(
            name="anthropic_http", type="http", base_url="https://api.anthropic.com/v1",
            api_key_env="ANTHROPIC_API_KEY", headers={"anthropic-workspace-id": "wrkspc_01TEST"})})
        self.assertEqual(self.verify("ANTHROPIC_API_KEY", cfg=cfg)["status"], "valid")
        self.assertEqual(self.requests[0].get_header("Anthropic-workspace-id"), "wrkspc_01TEST")
        self.assertEqual(self.requests[0].get_header("Authorization"), f"Bearer {SECRET}")

    def test_missing_key_unknown_key_and_network_failure(self) -> None:
        self.assertEqual(self.verify("DEEPSEEK_API_KEY")["status"], "not_set")
        self.assertEqual(self.verify("NOT_A_KEY")["status"], "unsupported")
        self.assertEqual(self.verify("VIBEBATON_ASSISTANT_API_KEY")["status"], "not_set")
        self.assertEqual(self.requests, [])

        def offline(request, timeout):
            raise urllib.error.URLError("offline")
        result = verify_credential("OPENAI_API_KEY", cfg=None, credentials_path=self.creds, opener=offline)
        self.assertEqual((result["status"], result["reason"]), ("unknown", "network"))

    def test_open_closes_http_error_response(self) -> None:
        fp = io.BytesIO(b'{"error":"unauthorized"}')
        exc = urllib.error.HTTPError("https://api.openai.com/v1/models", 401, "Unauthorized", None, fp)
        request = urllib.request.Request("https://api.openai.com/v1/models")
        with (
            mock.patch.object(exc, "close", wraps=exc.close) as close_spy,
            mock.patch("vibebaton.credential_verify.urllib.request.urlopen", side_effect=exc),
        ):
            code, body = _open(request, 5.0)
        self.assertEqual((code, body), (401, '{"error":"unauthorized"}'))
        close_spy.assert_called_once()
        self.assertTrue(fp.closed)

    def test_auth_headers_are_unredirected_and_ftp_redirect_rejected(self) -> None:
        self.verify("OPENAI_API_KEY")
        req = self.requests[0]
        self.assertEqual(req.headers, {})
        self.assertEqual(req.unredirected_hdrs.get("Authorization"), f"Bearer {SECRET}")

        fp = io.BytesIO(b"")
        with self.assertRaises(ValueError):
            _SafeRedirectHandler().redirect_request(req, fp, 302, "Found", {}, "ftp://evil.invalid/steal")
        self.assertTrue(fp.closed)

    def test_http_exception_and_value_error_reported_as_network_unknown(self) -> None:
        for exc in (http.client.BadStatusLine("HTTP/1.1"), ValueError("bad redirect")):
            def failing(_request, _timeout, err=exc):
                raise err
            result = verify_credential("OPENAI_API_KEY", cfg=None, credentials_path=self.creds, opener=failing)
            self.assertEqual((result["status"], result["reason"]), ("unknown", "network"))


if __name__ == "__main__":
    unittest.main()
