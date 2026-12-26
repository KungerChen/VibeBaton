"""Golden example for a registered Studio tool and its outbound boundary."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch

from vibebaton.approval_policy import APPROVAL_PRESETS
from vibebaton.assistant import TurnState
from vibebaton.assistant_boundaries import (
    BOUNDARY_CREDENTIALS,
    BOUNDARY_ENGINE_STATE,
    BOUNDARY_OUTSIDE_WORKSPACE,
)
from vibebaton.assistant_tools import (
    REGISTRY,
    REPO_READ_TOOLS,
    RepoPathError,
    ToolContext,
    ToolResult,
    call_tool,
    finalize_result,
    resolve_repo_path,
)
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot


class TestRepositoryReadBoundary(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.directory / "repo"
        self.repo.mkdir()

    def test_denied_paths_are_never_opened(self) -> None:
        (self.directory / "x").write_text("Outside the repository", encoding="utf-8")
        blocked = (
            ".git/config",
            ".baton/state.sqlite",
            "web/node_modules/package/index.js",
            ".env",
            "config/.env.local",
            "keys/id_rsa",
            "keys/id_rsa.pub",
            "keys/server.PEM",
            "keys/server.key",
            "credentials.json",
            "config/credentials.json",
        )
        for path in blocked:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("Excluded example", encoding="utf-8")

        with patch.object(Path, "open", side_effect=AssertionError("A denied path was opened")) as opened:
            for path in (
                "../x", str(self.directory / "x"), "/outside", r"C:\outside",
                r"C:drive-relative", r"\\host\share\README.md", r".GIT\config",
                ".baton./state.sqlite", ".env:stream", "README.md:stream",
                ".git/config:stream", ".baton/state.sqlite:stream",
                str(self.directory / "x") + ":stream", *blocked,
            ):
                with self.subTest(path=path):
                    with self.assertRaises(RepoPathError):
                        resolve_repo_path(self.repo, path)
            opened.assert_not_called()

    def test_denied_paths_carry_the_boundary_code_for_their_category(self) -> None:
        for path, code in (
            (".baton/state.sqlite", BOUNDARY_ENGINE_STATE),
            (".baton./state.sqlite", BOUNDARY_ENGINE_STATE),
            (".baton/id_ed25519", BOUNDARY_ENGINE_STATE),
            (".env", BOUNDARY_CREDENTIALS),
            ("config/.env.local", BOUNDARY_CREDENTIALS),
            ("keys/id_rsa", BOUNDARY_CREDENTIALS),
            ("keys/id_rsa.pub", BOUNDARY_CREDENTIALS),
            ("keys/id_ed25519", BOUNDARY_CREDENTIALS),
            ("keys/id_ecdsa", BOUNDARY_CREDENTIALS),
            ("keys/server.PEM", BOUNDARY_CREDENTIALS),
            ("keys/server.key", BOUNDARY_CREDENTIALS),
            ("credentials.json", BOUNDARY_CREDENTIALS),
            ("config/credentials.json", BOUNDARY_CREDENTIALS),
            ("docs/deep/credentials.json", BOUNDARY_CREDENTIALS),
            ("..", BOUNDARY_OUTSIDE_WORKSPACE),
            ("../x", BOUNDARY_OUTSIDE_WORKSPACE),
            ("../id_rsa", BOUNDARY_OUTSIDE_WORKSPACE),
            ("/outside", BOUNDARY_OUTSIDE_WORKSPACE),
            (r"C:\outside", BOUNDARY_OUTSIDE_WORKSPACE),
            (r"C:drive-relative", BOUNDARY_OUTSIDE_WORKSPACE),
            (r"\\host\share\README.md", BOUNDARY_OUTSIDE_WORKSPACE),
            (str(self.directory / "x"), BOUNDARY_OUTSIDE_WORKSPACE),
            (".env:stream", BOUNDARY_CREDENTIALS),
            (".baton/state.sqlite:stream", BOUNDARY_ENGINE_STATE),
            ("README.md:stream", None),
            (".git/config:stream", None),
            (r"C:\outside:stream", BOUNDARY_OUTSIDE_WORKSPACE),
            (str(self.directory / "x") + ":stream", BOUNDARY_OUTSIDE_WORKSPACE),
        ):
            with self.subTest(path=path):
                with self.assertRaises(RepoPathError) as caught:
                    resolve_repo_path(self.repo, path)
                self.assertEqual(caught.exception.code, code)

    def test_git_and_node_modules_rejections_carry_no_code(self) -> None:
        for path in (
            ".git/config", "web/node_modules/package/index.js",
            ".git/id_ed25519", "node_modules/pkg/id_rsa",
        ):
            with self.subTest(path=path):
                with self.assertRaisesRegex(RepoPathError, "excluded") as caught:
                    resolve_repo_path(self.repo, path)
                self.assertIsNone(caught.exception.code)

    def test_directory_links_cannot_escape_or_alias_an_excluded_path(self) -> None:
        outside = self.directory / "repo-sibling"
        git_dir = self.repo / ".git"
        for name, target in (("external", outside), ("internal", git_dir)):
            target.mkdir()
            (target / "config").write_text("Excluded example", encoding="utf-8")
            link = self.repo / name
            if os.name == "nt":
                from _winapi import CreateJunction

                CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)

        with patch.object(Path, "open", side_effect=AssertionError("A denied path was opened")) as opened:
            with self.assertRaisesRegex(RepoPathError, "escapes"):
                resolve_repo_path(self.repo, "external/config")
            with self.assertRaisesRegex(RepoPathError, "excluded"):
                resolve_repo_path(self.repo, "internal/config")
            opened.assert_not_called()

    def test_normalizes_an_allowed_relative_file_and_directory(self) -> None:
        (self.repo / "src").mkdir()
        readme = self.repo / "README.md"
        readme.write_text("Studio guide", encoding="utf-8")
        self.assertEqual(resolve_repo_path(self.repo, r"src\..\README.md"), readme.resolve())
        self.assertEqual(resolve_repo_path(self.repo, "."), self.repo.resolve())

    def test_binary_sniff_uses_only_the_first_eight_kibibytes(self) -> None:
        binary = self.repo / "sample.dat"
        binary.write_bytes(b"a" * 8191 + b"\0" + b"body")
        with self.assertRaisesRegex(RepoPathError, "Binary"):
            resolve_repo_path(self.repo, "sample.dat")

        binary.write_bytes(b"a" * 8192 + b"\0" + b"body")
        self.assertEqual(resolve_repo_path(self.repo, "sample.dat"), binary.resolve())


class TestStudioContextGoldenExample(unittest.TestCase):
    def setUp(self) -> None:
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=home))
        repo = home / "studio-project"
        repo.mkdir()
        self.config_secret = "sk-" + "exampleConfigSecret1234"
        self.store = Mock(spec_set=StateStore)
        self.context = ToolContext(
            store=self.store,
            repo_root=repo,
            config=parse_config_dict({
                "policies": {
                    "require_human_approval_at": list(APPROVAL_PRESETS["step_by_step"]),
                    "budget_profile": "eco",
                    "gate_timeout_sec": 720,
                },
                "limits": {"max_invocations": 5, "max_model_minutes": 2.5, "max_reported_cost_usd": 1.25},
                "providers": {"example": {"type": "http", "headers": {"Authorization": self.config_secret}}},
            }),
            view={"route": "#/blueprint", "locale": "en"},
            readiness=ReadinessSnapshot(providers=(
                ProviderReadiness("example", "http", provider_ready=True, credential_ready=False),
            )),
        )

    def test_registered_tool_returns_only_readiness_and_public_project_defaults(self) -> None:
        tool = REGISTRY["get_studio_context"]
        self.assertEqual(tool.parameters, {"type": "object", "properties": {}, "additionalProperties": False})

        result = call_tool(tool.name, self.context, {})

        self.assertEqual(result, ToolResult(ok=True, data={
            "workspace_path": f"~{os.sep}studio-project",
            "readiness": {
                "workspace_ready": True,
                "providers": [{
                    "provider_id": "example", "kind": "http", "provider_ready": True, "credential_ready": False,
                }],
            },
            "config": {
                "approval_preset": "step_by_step",
                "budget_profile": "eco",
                "limits": {"max_invocations": 5, "max_model_minutes": 2.5, "max_reported_cost_usd": 1.25},
                "gate_timeout_sec": 720,
            },
        }))
        self.assertNotIn(self.config_secret, json.dumps(asdict(result)))
        self.assertEqual(self.store.mock_calls, [])

    def test_missing_snapshot_is_reported_as_unknown(self) -> None:
        result = call_tool("get_studio_context", replace(self.context, readiness=None), {})
        self.assertTrue(result.ok)
        self.assertEqual(result.data["readiness"], {"workspace_ready": True, "providers": None})

    def test_location_directory_does_not_read_repository_or_queue_events(self) -> None:
        turn = TurnState(workspace_path=self.context.repo_root, workspace_generation=1)
        context = replace(self.context, turn=turn)
        with patch.object(Path, "open", autospec=True, side_effect=Path.open) as opened:
            result = call_tool("list_locations", context, {})

        self.assertTrue(result.ok, result.data)
        self.assertTrue(result.data["locations"])
        self.assertNotIn("list_locations", REPO_READ_TOOLS)
        self.assertFalse(turn.after_repo_read)
        self.assertFalse(turn.events)
        self.assertFalse(any(call.args[0].is_relative_to(context.repo_root) for call in opened.call_args_list))
        self.assertEqual(self.store.mock_calls, [])

    def test_unknown_tools_and_invalid_arguments_return_structured_refusals(self) -> None:
        for name, arguments, reason in (
            ("write_config", {}, "Unknown tool."),
            ("get_studio_context", [], "Tool arguments must be a JSON object."),
            ("get_studio_context", {"path": "."}, "This tool takes no arguments."),
        ):
            with self.subTest(name=name, arguments=arguments):
                result = call_tool(name, self.context, arguments)
                self.assertEqual(result, ToolResult(ok=False, data={"tool": name, "reason": reason}))

    def test_finalization_redacts_nested_data_keys_and_notes(self) -> None:
        secret = "sk-" + "constructedSecret1234"
        repo = self.context.repo_root
        raw = ToolResult(
            ok=True,
            data={"entries": [{secret: f"{repo} uses {secret}", "path": repo.as_posix(), "count": 7}]},
            truncated=f"See {Path.home()}. {secret}",
            redacted=2,
        )

        result = finalize_result(raw)

        self.assertEqual(result.redacted, 5)
        self.assertEqual(result.data["entries"], [{
            "[REDACTED]": f"~{os.sep}studio-project uses [REDACTED]",
            "path": "~/studio-project",
            "count": 7,
        }])
        self.assertEqual(result.truncated, "See ~. [REDACTED]")
        self.assertNotIn(secret, json.dumps(asdict(result)))
        self.assertIn(secret, json.dumps(asdict(raw)))

    def test_tool_results_redact_project_and_server_credential_literals(self) -> None:
        header_secret = "abcd1234" + "efgh5678"
        env_secret = "corp" + "GatewayValue987"
        stored_secret = "stored" + "CredentialValue654"
        credentials_path = self.context.repo_root.parent / "server-credentials.json"
        credentials_path.write_text(json.dumps({"CORP_GATEWAY_KEY": stored_secret}), encoding="utf-8")
        config = parse_config_dict({"providers": {"gw": {
            "type": "http", "api_key_env": "CORP_GATEWAY_KEY", "headers": {"x-api-key": header_secret},
        }}})
        (self.context.repo_root / "baton.toml").write_text(
            f'x-api-key = "{header_secret}"\nkey = "{env_secret}"\nstored = "{stored_secret}"\n', encoding="utf-8",
        )
        context = replace(self.context, config=config, credentials_path=credentials_path)

        with patch.dict(os.environ, {"CORP_GATEWAY_KEY": env_secret}):
            result = call_tool("read_repo_file", context, {"path": "baton.toml"})

        self.assertTrue(result.ok, result.data)
        text = json.dumps(asdict(result))
        for secret in (header_secret, env_secret, stored_secret):
            self.assertNotIn(secret, text)
        self.assertGreaterEqual(result.redacted, 3)

    def test_redacted_keys_keep_both_values(self) -> None:
        result = finalize_result(ToolResult(ok=True, data={
            "sk-" + "firstExampleSecret": 1,
            "sk-" + "secondExampleSecret": 2,
        }))
        self.assertEqual(result.data, {"[REDACTED]": 1, "[REDACTED] (2)": 2})
        self.assertEqual(result.redacted, 2)


if __name__ == "__main__":
    unittest.main()
