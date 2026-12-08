"""Check the assistant's route allowlist against Studio's location registry."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from vibebaton.assistant_routes import validate_route
from vibebaton.studio_locations import LOCATIONS


GENERATED = Path(__file__).resolve().parents[1] / "web/src/lib/locations.gen.ts"


class AssistantRoutesTests(unittest.TestCase):
    def test_registry_ids_and_labels_match_generated_typescript(self) -> None:
        source = GENERATED.read_text(encoding="utf-8").replace("\r\n", "\n")
        literal = re.search(
            r"export const STUDIO_LOCATIONS: readonly StudioLocation\[\] = (\[.*?\]);\n\n"
            r"export const LOCATION_TERM_IDS",
            source,
            re.DOTALL,
        )
        assert literal is not None
        generated = json.loads(literal[1])
        self.assertEqual(
            [(entry["id"], entry["label_zh"], entry["label_en"]) for entry in LOCATIONS],
            [(entry["id"], entry["label_zh"], entry["label_en"]) for entry in generated],
        )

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

    def test_parameterised_address_uses_last_sub_location_labels(self) -> None:
        self.assertEqual(validate_route("#/run/r1/build?dock=gates"),
                         ("#/run/r1/build?dock=gates", "门禁", "Gates"))

    def test_canonical_order_places_workspace_first(self) -> None:
        self.assertEqual(validate_route("#/run/r1/build?dock=gates&workspace=w"),
                         ("#/run/r1/build?workspace=w&dock=gates", "门禁", "Gates"))


if __name__ == "__main__":
    unittest.main()
