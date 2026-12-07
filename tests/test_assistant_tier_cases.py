"""Shared probe-result and tier cases for the Python decision and the Studio display."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import TypedDict

from vibebaton.assistant_config import AssistantMode
from vibebaton.assistant_probe import TierDecision, decide_tier


class DisplayLabel(TypedDict):
    tier: str
    en: str
    zh: str


class TierCase(TypedDict):
    id: str
    probe: dict[str, bool] | None
    mode: AssistantMode
    cli_ready: bool
    tier: TierDecision
    display: DisplayLabel


class TestAssistantTierCases(unittest.TestCase):
    def test_shared_probe_cases_match_decide_tier(self) -> None:
        path = Path(__file__).parent / "fixtures" / "assistant_tier_cases.json"
        cases: list[TierCase] = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertEqual(
                    decide_tier(case["probe"], case["mode"], case["cli_ready"]),
                    case["tier"],
                )


if __name__ == "__main__":
    unittest.main()
