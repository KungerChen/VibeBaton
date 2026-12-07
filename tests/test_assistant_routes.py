"""Check the assistant's route allowlist against Studio's hash router."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from vibebaton.assistant_routes import _PAGE_LABELS, _RECIPE_PREFIX, _RUN_LABELS, _SETTINGS_LABELS, validate_route


class AssistantRoutesTests(unittest.TestCase):
    def test_mirrored_names_match_hash_route_source(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "web/src/lib/hashRoute.ts").read_text(encoding="utf-8")
        sections = re.search(r"SETTINGS_SECTIONS\s*=\s*\[([^\]]+)\]", source)
        stages = re.search(r"stage:\s*((?:'[^']+'\s*\|\s*)*'[^']+')", source)
        assert sections is not None and stages is not None
        self.assertEqual(set(_SETTINGS_LABELS), set(re.findall(r"'([^']+)'", sections[1])))
        self.assertEqual(set(_RUN_LABELS), set(re.findall(r"'([^']+)'", stages[1])))
        self.assertEqual(set(_PAGE_LABELS) | {"#/settings", _RECIPE_PREFIX},
                         set(re.findall(r"'(#/[^']+|#recipe=)'", source)) - {"#/settings/"})

    def test_returns_canonical_route_and_labels(self) -> None:
        for route, expected in (
            ("#/blueprint", ("#/blueprint", "蓝图", "Blueprint")),
            ("/settings/", ("#/settings/preferences", "偏好设置", "Preferences")),
            ("#/settings/assistant", ("#/settings/assistant", "助手", "Assistant")),
            ("#/run/run%2fa b/build/", ("#/run/run%2Fa%20b/build", "施工", "Build")),
            ("#/run/run-a/signoff", ("#/run/run-a/signoff", "验收", "Sign-off")),
            ("#recipe=eyJ2IjoxfQ", ("#recipe=eyJ2IjoxfQ", "实验室", "Lab")),
        ):
            with self.subTest(route=route):
                self.assertEqual(validate_route(route), expected)

    def test_rejects_unknown_views_and_malformed_run_ids(self) -> None:
        for route in (None, {}, "", "#recipe=", "https://example.test/#/lab", "#/unknown",
                      "#/settings/unknown", "#/run//build", "#/run/id/invalid", "#/run/%20/build",
                      "#/run/id%zz/build", "#/run/%E0%A4%A/build", "#/run/%FF/signoff"):
            with self.subTest(route=route), self.assertRaisesRegex(ValueError, "Invalid Studio route"):
                validate_route(route)
