"""Shared readiness and executable-command cases for Python and Studio."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import TypedDict

from vibebaton.rfc_checker import check_rfc_readiness, extract_verification_commands


class ExpectedReadiness(TypedDict):
    safe_for_overnight: bool
    score: int
    commands: list[str]


class ReadinessCase(TypedDict):
    id: str
    markdown: str
    expected: ExpectedReadiness


class TestRFCReadinessParity(unittest.TestCase):
    def test_shared_readiness_cases(self) -> None:
        path = Path(__file__).parent / "fixtures" / "rfc_readiness" / "cases.json"
        cases: list[ReadinessCase] = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case=case["id"]):
                markdown = case["markdown"]
                readiness = check_rfc_readiness(markdown)
                self.assertEqual({
                    "safe_for_overnight": readiness["safe_for_overnight"],
                    "score": readiness["score"],
                    "commands": extract_verification_commands(markdown),
                }, case["expected"])
