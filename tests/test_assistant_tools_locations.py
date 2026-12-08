"""Read-only Studio location directory tool for the Studio assistant (Phase 16 M3-T2)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from vibebaton.assistant_tools import REGISTRY, ToolContext, ToolResult, call_tool
from vibebaton.assistant_tools_locations import (
    LIST_LOCATIONS_TOOL,
    _list_locations,
    _param_description,
)
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore
from vibebaton.studio_locations import LOCATIONS, assistant_locations, example_route, parse_route

PLACEHOLDER_VALUES = {
    "runId": "r1", "taskId": "M1-T2", "milestoneId": "M1", "termId": "rfc", "n": "3",
}


def make_context(locale: str | None = None) -> ToolContext:
    return ToolContext(
        store=Mock(spec_set=StateStore),
        repo_root=Path("."),
        config=parse_config_dict({}),
        view={} if locale is None else {"locale": locale},
    )


class LocationToolTests(unittest.TestCase):
    def locations(self, locale: str | None = "en") -> list[dict[str, object]]:
        result = call_tool("list_locations", make_context(locale), {})
        self.assertTrue(result.ok, result.data)
        return result.data["locations"]

    def test_tool_contract_is_registered(self) -> None:
        self.assertEqual(LIST_LOCATIONS_TOOL.name, "list_locations")
        self.assertEqual(LIST_LOCATIONS_TOOL.parameters, {
            "type": "object", "properties": {}, "additionalProperties": False,
        })
        self.assertIs(LIST_LOCATIONS_TOOL.handler, _list_locations)
        self.assertTrue(LIST_LOCATIONS_TOOL.description)
        self.assertTrue(LIST_LOCATIONS_TOOL.description.isascii())
        self.assertIs(REGISTRY["list_locations"], LIST_LOCATIONS_TOOL)

    def test_rejects_arguments(self) -> None:
        result = call_tool("list_locations", make_context(), {"unexpected": True})
        self.assertEqual(result, ToolResult(
            ok=False, data={"tool": "list_locations", "reason": "This tool takes no arguments."},
        ))

    def test_lists_every_allowed_location_with_five_fields(self) -> None:
        entries = self.locations()
        allowed = [entry for entry in LOCATIONS if entry["assistant"] == "allowed"]
        self.assertEqual([entry["id"] for entry in entries], [entry["id"] for entry in allowed])
        self.assertEqual(len(entries), len(assistant_locations()))
        for entry, source in zip(entries, allowed):
            with self.subTest(location=entry["id"]):
                self.assertEqual(set(entry), {"id", "kind", "label", "example_route", "params"})
                self.assertEqual(entry["kind"], source["kind"])
                self.assertEqual(entry["label"], source["label_en"])
                self.assertEqual(entry["example_route"], example_route(entry["id"]))
                self.assertEqual(set(entry["params"]), set(source["params"]))

    def test_never_and_link_only_locations_are_absent(self) -> None:
        ids = {entry["id"] for entry in self.locations()}
        never = {entry["id"] for entry in LOCATIONS if entry["assistant"] == "never"}
        self.assertEqual(len(never), 12)
        self.assertFalse(ids & never)
        self.assertNotIn("page.lab.recipe", ids)

    def test_example_routes_parse_after_substituting_placeholders(self) -> None:
        for entry in self.locations():
            route = entry["example_route"].format_map(PLACEHOLDER_VALUES)
            with self.subTest(location=entry["id"], route=route):
                self.assertTrue(route.startswith("#"))
                page, _, _, _ = parse_route(route)
                self.assertTrue(page)

    def test_result_is_json_serialisable(self) -> None:
        result = call_tool("list_locations", make_context(), {})
        payload = json.dumps(result.data, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(json.loads(payload), result.data)

    def test_labels_follow_the_context_locale_and_fall_back_to_english(self) -> None:
        zh = {entry["id"]: entry["label"] for entry in self.locations("zh")}
        en = {entry["id"]: entry["label"] for entry in self.locations("en")}
        default = {entry["id"]: entry["label"] for entry in self.locations(None)}
        for entry in assistant_locations():
            with self.subTest(location=entry["id"]):
                self.assertEqual(zh[entry["id"]], entry["label_zh"])
                self.assertEqual(en[entry["id"]], entry["label_en"])
                self.assertEqual(default[entry["id"]], entry["label_en"])

    def test_parameter_descriptions_name_the_expected_value(self) -> None:
        params = {entry["id"]: entry["params"] for entry in self.locations()}
        self.assertEqual(params["run.build.task"], {"task": "task ID of the run"})
        self.assertEqual(params["run.build.milestone"], {"milestone": "milestone ID of the run"})
        self.assertEqual(params["run.signoff.criterion"], {"criterion": "integer 1-999"})
        self.assertEqual(params["overlay.glossary.term"], {"term": "glossary term ID"})
        self.assertEqual(
            _param_description({"type": "enum", "values": ("overlay", "dialog")}),
            "one of: overlay, dialog",
        )


if __name__ == "__main__":
    unittest.main()


class GlossaryTermToolTests(unittest.TestCase):
    def test_lists_every_registered_term_id_and_takes_no_arguments(self) -> None:
        from vibebaton.assistant_tools import REGISTRY
        from vibebaton.assistant_tools_locations import LIST_GLOSSARY_TERMS_TOOL
        from vibebaton.studio_locations import LOCATION_TERM_IDS

        self.assertIs(REGISTRY["list_glossary_terms"], LIST_GLOSSARY_TERMS_TOOL)
        self.assertTrue(LIST_GLOSSARY_TERMS_TOOL.description.isascii())
        context = Mock(view={})
        result = LIST_GLOSSARY_TERMS_TOOL.handler(context, {})
        self.assertTrue(result.ok)
        self.assertEqual(result.data["term_ids"], list(LOCATION_TERM_IDS))
        self.assertIn("gate", result.data["term_ids"])
        self.assertFalse(LIST_GLOSSARY_TERMS_TOOL.handler(context, {"q": "x"}).ok)
