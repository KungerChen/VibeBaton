"""Golden example and HTTP contract for formatting a pasted RFC draft."""

from __future__ import annotations

import json
import re
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.test_web_server import WebServerTestCase
from vibebaton import model_catalog, rfc_format
from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, FallbackTarget, ProviderConfig
from vibebaton.rfc_checker import check_rfc_readiness, extract_verification_commands
from vibebaton.web_server import _CanvasRequestHandler
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot

FIXTURES = Path(__file__).parent / "fixtures" / "rfc_format"
MODEL_SPEC = "codex_sub:gpt-6.2-sol@ultra"
NORMALIZED_MODEL = "gpt-6.2-sol@high"


@dataclass(frozen=True)
class DispatchCall:
    provider: str
    model: str
    prompt: str
    fallback: list[FallbackTarget]
    allow_workspace_write: bool


class RecordingDispatcher:
    def __init__(self, response: str, error: Exception | None = None, *, responding_model: str | None = None) -> None:
        self.response = response
        self.error = error
        self.responding_model = responding_model
        self.calls: list[DispatchCall] = []

    def __call__(
        self,
        cfg: BatonConfig,
        *,
        provider: ProviderConfig,
        model: str,
        prompt: str,
        fallback: list[FallbackTarget],
        allow_workspace_write: bool,
        credentials_path: Path | None,
    ) -> tuple[str, str]:
        self.calls.append(DispatchCall(provider.name, model, prompt, fallback[:], allow_workspace_write))
        if self.error is not None:
            raise self.error
        return self.responding_model or model, self.response


def _snapshot(*, installed: bool = True, authenticated: bool = True) -> ReadinessSnapshot:
    return ReadinessSnapshot(
        providers=(ProviderReadiness("codex_sub", "cli", installed, authenticated),),
        catalog=model_catalog.BUNDLED_MODELS,
    )


class TestRfcFormatApi(WebServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.draft = (FIXTURES / "golden_draft.md").read_text(encoding="utf-8")
        self.model_response = (FIXTURES / "golden_model_response.md").read_text(encoding="utf-8")
        self.active_rfc = self.repo / ".baton" / "00_RFC.md"
        self.readiness = self.enterContext(patch.object(_CanvasRequestHandler, "_readiness", return_value=_snapshot()))

    def test_golden_preview_keeps_draft_scope_and_quarantines_workspace_hint(self) -> None:
        (self.repo / "package.json").write_text('{"scripts": {"test": "vitest run"}}', encoding="utf-8")
        dispatch = RecordingDispatcher(self.model_response, responding_model="gpt-6.2-sol")
        expected = (FIXTURES / "golden_preview.md").read_text(encoding="utf-8")
        payload = {"markdown": self.draft, "model_spec": MODEL_SPEC, "locale": "en"}
        self.assertFalse(self.active_rfc.exists())
        self.assertEqual(extract_verification_commands(self.model_response), ["npm run test"])

        with patch.object(rfc_format, "dispatch_read_only", dispatch):
            status, _, body = self.send_json("/api/rfc/format", payload)
            self.assertEqual(status, 200, body)
            self.assertEqual(body, {
                "rfc_markdown": expected,
                "readiness": check_rfc_readiness(expected),
                "responding_model": "gpt-6.2-sol",
            })
            self.assertIs(body["readiness"]["safe_for_overnight"], False)
            self.assertEqual(extract_verification_commands(body["rfc_markdown"]), [])
            self.assertEqual(len(dispatch.calls), 1)
            call = dispatch.calls[0]
            self.assertEqual((call.provider, call.model, call.fallback, call.allow_workspace_write),
                             ("codex_sub", NORMALIZED_MODEL, [], False))
            self.assertIn("- npm run test (Source: package.json: vitest run)", call.prompt)
            self.assertTrue(call.prompt.endswith(self.draft))
            self.assertFalse(self.active_rfc.exists())

            self.active_rfc.write_bytes(b"# Active RFC\r\n")
            previous_mtime = self.active_rfc.stat().st_mtime_ns
            status, _, second = self.send_json("/api/rfc/format", payload)

        self.assertEqual((status, second), (200, body))
        self.assertEqual(dispatch.calls, [call, call])
        self.assertEqual(self.active_rfc.read_bytes(), b"# Active RFC\r\n")
        self.assertEqual(self.active_rfc.stat().st_mtime_ns, previous_mtime)

    def test_invalid_specs_return_400_without_dispatching(self) -> None:
        dispatch = RecordingDispatcher(self.model_response)
        with patch.object(rfc_format, "dispatch_read_only", dispatch):
            for spec in (None, {}, "", "gpt-6.2-sol", "codex_sub:", "codex_sub:gpt-6.2-sol@",
                         "codex_sub:gpt-6.2-sol@high@low", "codex_sub:non-catalog-model",
                         "bogus:gpt-6.2-sol"):
                with self.subTest(spec=spec):
                    status, _, body = self.send_json("/api/rfc/format", {
                        "markdown": self.draft, "model_spec": spec, "locale": "en",
                    })
                    self.assertEqual(status, 400, body)
                    self.assertEqual(body["code"], "invalid_model_spec")
        self.assertEqual(dispatch.calls, [])
        self.assertFalse(self.active_rfc.exists())

    def test_unready_provider_returns_400_without_dispatching(self) -> None:
        dispatch = RecordingDispatcher(self.model_response)
        with patch.object(rfc_format, "dispatch_read_only", dispatch):
            for snapshot in (_snapshot(installed=False), _snapshot(authenticated=False)):
                with self.subTest(providers=snapshot.providers):
                    self.readiness.return_value = snapshot
                    status, _, body = self.send_json("/api/rfc/format", {
                        "markdown": self.draft, "model_spec": MODEL_SPEC, "locale": "en",
                    })
                    self.assertEqual(status, 400, body)
                    self.assertEqual(body["code"], "model_not_ready")
        self.assertEqual(dispatch.calls, [])
        self.assertFalse(self.active_rfc.exists())

    def test_dispatch_failure_returns_502_without_retrying_or_leaking_details(self) -> None:
        dispatch = RecordingDispatcher(self.model_response, error=ValueError("model transport detail"))
        with patch.object(rfc_format, "dispatch_read_only", dispatch):
            status, _, body = self.send_json("/api/rfc/format", {
                "markdown": self.draft, "model_spec": MODEL_SPEC, "locale": "en",
            })
        self.assertEqual(status, 502, body)
        self.assertEqual(body["code"], "rfc_format_failed")
        self.assertNotIn("model transport detail", body["error"])
        self.assertEqual(len(dispatch.calls), 1)
        self.assertFalse(self.active_rfc.exists())

    def test_blank_draft_gets_localized_acceptance_slots(self) -> None:
        dispatch = RecordingDispatcher("## Goals\n\n【这里填：谁要完成什么操作】\n")
        with patch.object(rfc_format, "dispatch_read_only", dispatch):
            status, _, body = self.send_json("/api/rfc/format", {
                "markdown": "", "model_spec": MODEL_SPEC, "locale": "zh",
            })
        self.assertEqual(status, 200, body)
        self.assertIn("## Verification & Acceptance Criteria", body["rfc_markdown"])
        self.assertIn("【这里填：验收命令及运行目录", body["rfc_markdown"])
        self.assertIs(body["readiness"]["safe_for_overnight"], False)
        self.assertEqual(len(dispatch.calls), 1)

    def test_real_adapter_passes_the_normalized_model_in_a_read_only_cli_sandbox(self) -> None:
        result = CLIResult("ok", 0, self.model_response, "", 0, [])
        with patch("vibebaton.cli_runner.invoke_provider", new_callable=AsyncMock, return_value=result) as invoke:
            status, _, body = self.send_json("/api/rfc/format", {
                "markdown": self.draft, "model_spec": MODEL_SPEC, "locale": "en",
            })
        self.assertEqual(status, 200, body)
        invoke.assert_awaited_once()
        provider = invoke.await_args.args[0]
        self.assertEqual(provider.name, "codex_sub")
        sandbox_index = provider.command.index("-s")
        self.assertEqual(provider.command[sandbox_index + 1], "read-only")
        self.assertNotIn("workspace-write", provider.command)
        self.assertEqual(invoke.await_args.kwargs["model"], NORMALIZED_MODEL)
        self.assertEqual(invoke.await_args.kwargs["credentials_path"], self.credentials_path.resolve())
        self.assertFalse(invoke.await_args.kwargs["cwd"].is_relative_to(self.repo))
        self.assertFalse(self.active_rfc.exists())

    def test_antigravity_reads_one_markdown_result_from_its_stream(self) -> None:
        self.readiness.return_value = ReadinessSnapshot(
            providers=(ProviderReadiness("agy_sub", "cli", True, True),),
            catalog=model_catalog.BUNDLED_MODELS,
        )
        stream = "\n".join(json.dumps(event) for event in (
            {"event": "init"},
            {"event": "result", "result": {"status": "SUCCESS", "response": f"````markdown\n{self.model_response}````"}},
        ))
        result = CLIResult("ok", 0, stream, "", 0, [])
        with patch("vibebaton.cli_runner.invoke_provider", new_callable=AsyncMock, return_value=result) as invoke:
            status, _, body = self.send_json("/api/rfc/format", {
                "markdown": self.draft, "model_spec": "agy_sub:gemini-4-neon@medium", "locale": "en",
            })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["rfc_markdown"].startswith("# Spreadsheet import\n"))
        self.assertEqual(body["responding_model"], "gemini-4-neon@medium")
        invoke.assert_awaited_once()
        provider = invoke.await_args.args[0]
        self.assertIn("--sandbox", provider.command)
        self.assertEqual(provider.command[provider.command.index("--mode") + 1], "plan")
        options = json.loads(provider.command[provider.command.index("--settings") + 1])
        self.assertEqual(options["permissions"]["deny"], ["write_file(*)", "command(*)", "mcp(*)"])
        # Strict tool permission auto-denies reads in headless mode, so read-only rests on the deny rules.
        self.assertNotIn("toolPermission", options)
        message = json.loads(invoke.await_args.kwargs["prompt"])
        self.assertEqual(message["event"], "user")
        self.assertTrue(message["message"]["content"].endswith(self.draft))


class TestRfcFormatPrompt(unittest.TestCase):
    def test_bilingual_prompt_contract_matches_studio(self) -> None:
        fixture = json.loads((FIXTURES / "prompt_sections.json").read_text(encoding="utf-8"))
        frontend = (
            FIXTURES.parents[2] / "web/src/components/inspector/wizard/rfcDraftTools.ts"
        ).read_text(encoding="utf-8")
        frontend_headings = frontend.split("export const SECTION_HEADINGS = {", 1)[1].split("} as const", 1)[0]
        self.assertEqual(
            [quoted or plain for quoted, plain in re.findall(r"^  (?:'([^']+)'|(\w+)): \{$", frontend_headings, re.M)],
            fixture["headings"],
        )
        frontend_copy = frontend.split("const FORMAT_PROMPT_COPY = {", 1)[1].split("export interface", 1)[0]
        headings = "\n".join(f"## {heading}" for heading in fixture["headings"])
        draft = "  # Draft\r\n\r\nOriginal wording.  "
        hints = [{"command": "cd web && npm run test", "source": "web/package.json"}]
        for locale in ("en", "zh"):
            with self.subTest(locale=locale):
                required = fixture[locale]
                prompt = rfc_format.build_format_prompt(draft, locale, hints)
                copy = frontend_copy.split(f"  {locale}: {{", 1)[1].split("\n  },", 1)[0]
                phrases = [*required["rules"], required["hints_title"], required["hints_rule"],
                           required["source"], required["draft_title"]]
                for phrase in phrases:
                    self.assertIn(phrase, prompt)
                    self.assertIn(phrase, copy)
                self.assertIn(headings, prompt)
                self.assertIn(f"- cd web && npm run test ({required['source']}: web/package.json)", prompt)
                self.assertTrue(prompt.endswith(f"## {required['draft_title']}\n\n{draft}"))
                self.assertNotIn(required["hints_title"], rfc_format.build_format_prompt(draft, locale, []))


class TestHintQuarantine(unittest.TestCase):
    def test_keeps_commands_stated_in_the_original_and_ignores_non_acceptance_fences(self) -> None:
        hints = [
            {"command": "npm run test", "source": "package.json: vitest run"},
            {"command": "python -m pytest", "source": "pyproject.toml"},
        ]
        original = (
            "Run `python -m pytest` for acceptance. The target `npm run test:ci` is separate.\n\n"
            "```bash\nnpm run test -- --watch\n```"
        )
        formatted = (
            "## Constraints\r\n````markdown\r\n## Verification\r\n```\r\nnpm run test\r\n"
            "````\r\n## **Acceptance Criteria**\r\n~~~bash\r\n"
            "  npm  run test\r\npython -m pytest\r\n~~~\r\n"
        )
        preview = rfc_format.quarantine_new_hints(original, formatted, hints)
        self.assertIn("## Verification\r\n```\r\nnpm run test\r\n````", preview)
        self.assertIn("~~~bash\r\npython -m pytest\r\n~~~", preview)
        self.assertEqual(extract_verification_commands(preview), ["python -m pytest"])
        self.assertTrue(preview.endswith("- npm run test (Source: package.json: vitest run)\r\n"))

    def test_deduplicates_reference_rows_and_keeps_them_outside_unclosed_fences(self) -> None:
        hints = [{"command": "npm run test", "source": "package.json: vitest\nrun"}]
        formatted = "## 验收标准\n```bash\nnpm run test\n```\n\n~~~bash\nnpm run test"
        preview = rfc_format.quarantine_new_hints("", formatted, hints)
        row = "- npm run test (Source: package.json: vitest run)"
        self.assertEqual(preview.count(row), 1)
        self.assertLess(preview.index(row), preview.index("~~~bash"))
        self.assertEqual(extract_verification_commands(preview), [])
        self.assertEqual(rfc_format.quarantine_new_hints("", preview, hints), preview)

    def test_quarantines_shell_continuations_quotes_and_trailing_comments(self) -> None:
        hints = [{"command": "cd web && npm run test", "source": "web/package.json"}]
        formatted = (
            "## Acceptance Criteria\n\n```bash\n"
            'cd "web"&& npm run \\' "\n"
            "'test' # Run the unit tests\n"
            "```\n"
        )
        preview = rfc_format.quarantine_new_hints("", formatted, hints)
        self.assertEqual(extract_verification_commands(preview), [])
        self.assertTrue(preview.endswith("- cd web && npm run test (Source: web/package.json)\n"))
