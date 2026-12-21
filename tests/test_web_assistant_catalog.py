import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vibebaton import dsh_profiles, model_catalog, web_assistant, web_server
from vibebaton.config import BatonConfig, DaemonSettings, PolicySettings, ProviderConfig
from vibebaton.workflow_recommend import ProviderReadiness


class WebAssistantCatalog(unittest.TestCase):
    def test_http_cache_adds_cli_choices_without_http_windows(self):
        cli = "opencode_cli"
        project = BatonConfig(daemon=DaemonSettings(), policies=PolicySettings(), roles={}, providers={
            cli: ProviderConfig(name=cli, type="cli", command=[
                "opencode", "run", "--auto", "--model", "{opencode_model}", "--format", "json",
            ], prompt_via="stdin"),
        })
        ready = ProviderReadiness(provider_id=cli, kind="cli", provider_ready=True, credential_ready=True)
        catalog = [
            dict(id=mid, label=mid, providers=[cli], efforts=[], provider_context_windows=windows)
            for mid, windows in (("shared", {cli: 64000}), ("unknown", {"opencode_http": 128000}))
        ]
        cached = [dict(id=mid, label=mid, efforts=[], context_window=128000) for mid in ("shared", "unknown", "new")]
        result = web_assistant._cli_options(project, catalog, [ready], opencode_models=cached)
        models = result[0]["models"]
        self.assertEqual([item["id"] for item in models], ["shared", "unknown", "new"])
        self.assertEqual([item.get("context_window") for item in models], [64000, None, None])
        self.assertEqual(cached[-1]["context_window"], 128000)

    def test_server_forwards_catalog_and_assistant_payloads(self):
        handler = Mock()
        handler.server.credentials_path = Path("credentials.json")
        payload = {"models": [{"id": "shared", "provider_context_windows": {"a": 64000, "b": 128000}}]}
        with (
            patch.object(model_catalog, "get_model_catalog", return_value=payload),
            patch.object(dsh_profiles, "discovered_dsh_display_names", return_value={}),
            patch.object(web_assistant, "get_models", return_value=(200, payload)),
        ):
            web_server._CanvasRequestHandler._get_models_catalog(handler)
            handler._send_json.assert_called_once_with(200, {**payload, "provider_display_names": {}})
            web_server._CanvasRequestHandler._get_assistant_models(handler)
            handler._send_json.assert_called_with(200, payload)
