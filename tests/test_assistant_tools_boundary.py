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
from vibebaton.assistant_tools import (
    REGISTRY,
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
        )
        for path in blocked:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("Excluded example", encoding="utf-8")

        with patch.object(Path, "open", side_effect=AssertionError("A denied path was opened")) as opened:
            for path in (
                "../x", str(self.directory / "x"), "/outside", r"C:\outside",
                r"C:drive-relative", r"\\host\share\README.md", r".GIT\config",
                ".baton./state.sqlite", ".env:stream", *blocked,
            ):
                with self.subTest(path=path):
                    with self.assertRaises(RepoPathError):
                        resolve_repo_path(self.repo, path)
            opened.assert_not_called()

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

    def test_redacted_keys_keep_both_values(self) -> None:
        result = finalize_result(ToolResult(ok=True, data={
            "sk-" + "firstExampleSecret": 1,
            "sk-" + "secondExampleSecret": 2,
        }))
        self.assertEqual(result.data, {"[REDACTED]": 1, "[REDACTED] (2)": 2})
        self.assertEqual(result.redacted, 2)


if __name__ == "__main__":
    unittest.main()
