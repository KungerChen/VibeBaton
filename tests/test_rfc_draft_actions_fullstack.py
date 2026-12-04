"""Exercise the RFC draft actions' API calls against a temporary workspace."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from tests.test_web_server import WebServerTestCase
from vibebaton import brainstorm
from vibebaton.rfc_checker import extract_verification_commands


class TestRfcDraftActionsFullstack(WebServerTestCase):
    def test_template_check_hints_and_draft_persistence_are_model_free(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "rfc_readiness" / "cases.json"
        cases = json.loads(fixtures.read_text(encoding="utf-8"))
        template = next(case["markdown"] for case in cases if case["id"] == "zh-five-section-template")
        (self.repo / "package.json").write_text(
            json.dumps({"scripts": {"test": "vitest run", "build": "vite build"}}), encoding="utf-8",
        )

        with (
            patch.object(brainstorm, "_provider_dispatch", side_effect=AssertionError("Model dispatch")) as dispatch,
            patch("subprocess.run", side_effect=AssertionError("subprocess.run")) as run,
            patch("subprocess.Popen", side_effect=AssertionError("subprocess.Popen")) as popen,
        ):
            status, _, readiness = self.send_json("/api/rfc/check", {"rfc_markdown": template})
            self.assertEqual(status, 200, readiness)
            self.assertIs(readiness["safe_for_overnight"], False)
            self.assertEqual(readiness["detected_commands"], [])
            self.assertEqual(extract_verification_commands(template), [])

            status, _, hints = self.get("/api/rfc/check-hints")
            self.assertEqual(status, 200, hints)
            self.assertEqual(hints, {"commands": [
                {"command": "npm run test", "source": "package.json: vitest run"},
                {"command": "npm run build", "source": "package.json: vite build"},
            ]})

            # Template edits and carry use ordinary session writes. View and copy are local to Studio.
            status, _, saved = self.send_json("/api/guided/session", {"session": {
                "brainstorm": {"guided_entry": "paste", "guided_pasted_rfc": template},
            }}, method="PUT")
            self.assertEqual(status, 200, saved)
            status, _, saved = self.send_json("/api/guided/session", {"session": {
                "brainstorm": {"guided_entry": "chat", "guided_input": template},
            }}, method="PUT")
            self.assertEqual(status, 200, saved)
            draft = saved["session"]["brainstorm"]
            self.assertEqual(draft["guided_pasted_rfc"], template)
            self.assertEqual(draft["guided_input"], template)

        dispatch.assert_not_called()
        run.assert_not_called()
        popen.assert_not_called()
        self.provider_probe.assert_not_called()
        self.assertEqual(self.spawn_calls, [])
