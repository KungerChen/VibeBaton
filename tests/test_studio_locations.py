"""Shared hash address cases and the Studio location registry contract."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from vibebaton.studio_locations import (
    LOCATIONS,
    LOCATION_TERM_IDS,
    assistant_locations,
    example_route,
    format_route,
    location,
    page_of,
    parent_chain,
    parse_route,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/studio_location_cases.json"
GENERATOR = ROOT / "scripts/gen_studio_locations.py"
GENERATED = ROOT / "web/src/lib/locations.gen.ts"
INVALID_ROUTE = r"^Invalid Studio route"


class StudioLocationTests(unittest.TestCase):
    def test_parse_shared_cases(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
        for case in cases:
            with self.subTest(case=case["id"], route=case["route"]):
                expected = case["py"]
                if "error" in expected:
                    with self.assertRaisesRegex(ValueError, "^" + re.escape(expected["error"])):
                        parse_route(case["route"])
                else:
                    page, params, subs, workspace = parse_route(case["route"])
                    self.assertEqual({
                        "page": page,
                        "params": params,
                        "subs": [[location_id, values] for location_id, values in subs],
                        "workspace": workspace,
                    }, expected)

    def test_removing_each_allowed_sub_location_rejects_its_example(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
        examples: dict[str, str] = {}
        for case in cases:
            subs = case["py"].get("subs", [])
            if len(subs) == 1:
                examples.setdefault(subs[0][0], case["route"])

        for entry in assistant_locations():
            if entry["kind"] == "page":
                continue
            location_id = entry["id"]
            with self.subTest(location=location_id):
                self.assertIn(location_id, examples, "Missing shared route example")
                address = examples[location_id]
                _, _, matched_subs, _ = parse_route(address)
                self.assertEqual([matched_id for matched_id, _ in matched_subs], [location_id])

                registry = tuple(candidate for candidate in LOCATIONS if candidate["id"] != location_id)
                with self.assertRaisesRegex(ValueError, INVALID_ROUTE):
                    parse_route(address, registry=registry)

    def test_rejects_illegal_addresses(self) -> None:
        for address in (
            "",
            "#/unknown",
            "#/settings/unknown",
            "#recipe=",
            "#/run//build",
            "#/run/%20/build",
            "#/run/id%zz/build",
            "#/run/%FF/build",
            "#/run/r1/build?workspace=",
            "#/run/r1/build?workspace=a&work%73pace=b",
            "#/blueprint?workspace=a",
            "#/run/r1/build?workspace=a&foo=1",
            "#/lab?dialog=guide&dialog=guide",
            "#/lab?dialog=wrong",
            "#/lab?dialog=guide&overlay=briefing",
            "#/run/r1/build?panel=setup&task=T1",
            "#/run/r1/build?task=T1&milestone=M1",
            "#/run/r1/build?dialog=stop-confirm",
            "#/run/r1/signoff?criterion=3",
            "#/run/r1/signoff?section=kpis&criterion=3",
            "#/run/r1/signoff?section=evidence&criterion=0",
            "#/run/r1/signoff?section=evidence&criterion=1000",
            "#/run/r1/signoff?section=evidence&criterion=1.5",
            "#/run/r1/signoff?section=evidence&criterion=١",
            "#/run/r1/build?dialog=export-case&overlay=glossary",
            "#/blueprint?dock=gates",
            "#/blueprint?overlay=tour",
            "#/blueprint?overlay=glossary&term=missing-term",
            "#/blueprint?overlay=memory&term=rfc",
            "#/settings/preferences?overlay=glossary",
            "#/settings/notifications?group=expression",
        ):
            with self.subTest(address=address), self.assertRaisesRegex(ValueError, INVALID_ROUTE):
                parse_route(address)

    def test_parse_orders_sub_locations_and_prefers_the_specific_child(self) -> None:
        result = parse_route("#/run/r1/build?term=rfc&dock=gates&overlay=glossary&task=T1&workspace=w")
        self.assertEqual(result, ("run.build", {"runId": "r1"}, [
            ("run.build.task", {"task": "T1"}),
            ("run.build.dock.gates", {}),
            ("overlay.glossary.term", {"term": "rfc"}),
        ], "w"))
        result = parse_route("#/run/r1/signoff?overlay=briefing&criterion=999&section=evidence&dock=timeline")
        self.assertEqual(result, ("run.signoff", {"runId": "r1"}, [
            ("run.signoff.dock.timeline", {}),
            ("run.signoff.criterion", {"criterion": "999"}),
            ("overlay.briefing", {}),
        ], None))

    def test_parse_decodes_form_query_but_preserves_the_opaque_recipe(self) -> None:
        self.assertEqual(
            parse_route("#/run/a+b%2Fc/build?%74ask=a%2Bb+%FF%25&workspace=dir/"),
            ("run.build", {"runId": "a+b/c"}, [("run.build.task", {"task": "a+b �%"})], "dir/"),
        )
        self.assertEqual(parse_route("#/run/r1/build?workspace=\ud800")[-1], "\ufffd")
        self.assertEqual(format_route("run.build", {"runId": "r1", "workspace": "\ud800"}),
                         "#/run/r1/build?workspace=%EF%BF%BD")
        recipe = "#recipe=opaque%zz+?workspace=&dialog=guide"
        self.assertEqual(parse_route(recipe), ("page.lab.recipe", {"recipeHash": recipe}, [], None))

    def test_format_round_trips_every_addressable_location(self) -> None:
        by_type = {"run_task": "M1-T2", "run_milestone": "M1", "term": "rfc", "int": "3"}
        example_values = {"runId": "r1", "taskId": "M1-T2", "milestoneId": "M1", "termId": "rfc", "n": "3"}
        for entry in LOCATIONS:
            if entry["assistant"] == "never":
                continue
            location_id = entry["id"]
            with self.subTest(location=location_id):
                page = page_of(location_id)
                page_params = {"runId": "r1"} if page in {"run.build", "run.signoff"} else {}
                if page == "page.lab.recipe":
                    page_params = {"recipeHash": "#recipe=eyJ2IjoxfQ"}
                sub_params = {
                    key: spec["values"][0] if spec["type"] == "enum" else by_type[spec["type"]]
                    for key, spec in entry["params"].items()
                }
                address = format_route(location_id, {**page_params, **sub_params})
                self.assertEqual(address, example_route(location_id).format_map(example_values))
                subs = [] if entry["kind"] == "page" else [(location_id, sub_params)]
                self.assertEqual(parse_route(address), (page, page_params, subs, None))

    def test_example_placeholders_are_unencoded(self) -> None:
        for location_id, expected in (
            ("run.build.task", "#/run/{runId}/build?task={taskId}"),
            ("run.build.milestone", "#/run/{runId}/build?milestone={milestoneId}"),
            ("run.signoff.criterion", "#/run/{runId}/signoff?section=evidence&criterion={n}"),
            ("overlay.glossary.term", "#/blueprint?overlay=glossary&term={termId}"),
            ("lab.tour", "#/lab?overlay=tour"),
        ):
            with self.subTest(location=location_id):
                self.assertEqual(example_route(location_id), expected)

    def test_format_matches_url_search_params_encoding_and_workspace_order(self) -> None:
        for value, encoded in (
            ("a b", "a+b"),
            (r"a\b", "a%5Cb"),
            ("a:b", "a%3Ab"),
            ("a~b", "a%7Eb"),
            ("中文", "%E4%B8%AD%E6%96%87"),
            ("a%b", "a%25b"),
            ("a*+&=b", "a*%2B%26%3Db"),
        ):
            with self.subTest(value=value):
                address = format_route("run.build.task", {"task": value, "runId": "r/a b", "workspace": value})
                self.assertEqual(address, f"#/run/r%2Fa%20b/build?workspace={encoded}&task={encoded}")
                self.assertEqual(
                    parse_route(address), ("run.build", {"runId": "r/a b"}, [("run.build.task", {"task": value})], value),
                )
        self.assertEqual(
            format_route("overlay.glossary.term", {"term": "rfc", "page": "run.signoff", "runId": "r1", "workspace": "w"}),
            "#/run/r1/signoff?workspace=w&overlay=glossary&term=rfc",
        )
        self.assertEqual(
            format_route("run.signoff.criterion", {"criterion": 1, "workspace": "w", "runId": "r1"}),
            "#/run/r1/signoff?workspace=w&section=evidence&criterion=1",
        )

    def test_format_rejects_illegal_params(self) -> None:
        for location_id, params in (
            ("unknown", {}),
            ("run.build", {}),
            ("run.build", {"runId": "r1", "workspace": ""}),
            ("page.blueprint", {"workspace": "w"}),
            ("page.lab.recipe", {"recipeHash": "#recipe="}),
            ("run.build.task", {"runId": "r1", "task": ""}),
            ("run.signoff.criterion", {"runId": "r1", "criterion": 1000}),
            ("settings.preferences.expression", {"group": "appearance"}),
            ("overlay.glossary.term", {"term": "missing-term"}),
            ("overlay.glossary", {"page": "settings.preferences"}),
            ("lab.tour", {"page": "page.blueprint"}),
        ):
            with self.subTest(location=location_id, params=params), self.assertRaisesRegex(ValueError, INVALID_ROUTE):
                format_route(location_id, params)

    def test_registry_integrity_labels_and_assistant_access(self) -> None:
        ids = {entry["id"] for entry in LOCATIONS}
        self.assertEqual(len(LOCATIONS), 83)
        self.assertEqual(len(ids), 83)
        self.assertEqual(list(location("settings.preferences.advanced")["requires"]), ["local"])
        self.assertEqual(sum(entry["kind"] == "page" for entry in LOCATIONS), 13)
        self.assertEqual(sum(entry["assistant"] == "never" for entry in LOCATIONS), 15)
        self.assertEqual([entry["id"] for entry in LOCATIONS if entry["assistant"] == "link_only"], ["page.lab.recipe"])
        self.assertEqual(len(assistant_locations()), 67)
        self.assertTrue(all(entry["assistant"] == "allowed" for entry in assistant_locations()))
        for entry in LOCATIONS:
            location_id = entry["id"]
            with self.subTest(location=location_id):
                self.assertEqual(location(location_id), entry)
                self.assertTrue(entry["label_zh"].strip())
                self.assertRegex(entry["label_en"], r"^[A-Z][\x20-\x7E]*\Z")
                if entry["parent"] is not None:
                    self.assertIn(entry["parent"], ids)
                self.assertLessEqual(set(entry["requires"]), {"local", "not_lab"})
                if entry["assistant"] == "never":
                    self.assertIsNone(entry["route"])
                    self.assertEqual(location(entry["parent"])["kind"], "page")
                    with self.assertRaisesRegex(ValueError, INVALID_ROUTE):
                        format_route(location_id, {})
                    with self.assertRaisesRegex(ValueError, INVALID_ROUTE):
                        example_route(location_id)
                else:
                    self.assertIsNotNone(entry["route"])

        self.assertEqual(parent_chain("run.signoff.criterion"), ("run.signoff.evidence", "run.signoff"))
        self.assertEqual(parent_chain("overlay.glossary.term"), ("overlay.glossary",))
        self.assertEqual(page_of("run.signoff.criterion"), "run.signoff")
        self.assertEqual(page_of("lab.tour"), "page.lab")

    def test_overlay_hosts_and_availability_match_the_registry_contract(self) -> None:
        global_hosts = ("page.blueprint", "page.lab", "run.build", "run.signoff")
        for location_id in ("overlay.glossary", "overlay.glossary.term", "overlay.briefing", "overlay.memory", "overlay.inbox"):
            with self.subTest(location=location_id):
                route = location(location_id)["route"]
                self.assertIsNone(route["path"])
                self.assertEqual(route["attach_to"], global_hosts)
        self.assertEqual(location("overlay.inbox")["requires"], ("local", "not_lab"))
        self.assertEqual(location("lab.tour")["route"]["attach_to"], ("page.lab",))
        self.assertEqual(parse_route("#/lab?overlay=inbox"), ("page.lab", {}, [("overlay.inbox", {})], None))

    def test_glossary_term_ids_are_unique(self) -> None:
        self.assertEqual(len(LOCATION_TERM_IDS), 229)
        self.assertEqual(len(set(LOCATION_TERM_IDS)), 229)

    def test_generated_typescript_is_current(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / GENERATED.name
            cmd = [sys.executable, str(GENERATOR), "--output", str(output)]
            subprocess.run(cmd, check=True, cwd=tmp)
            generated = output.read_bytes()
            self.assertNotIn(b"\r", generated)
            self.assertEqual(generated, GENERATED.read_bytes().replace(b"\r\n", b"\n"))
            output.write_bytes(generated.replace(b"\n", b"\r\n"))
            subprocess.run([*cmd, "--check"], check=True, cwd=tmp)
            output.write_bytes(generated + b"// stale\n")
            stale = subprocess.run([*cmd, "--check"], capture_output=True, cwd=tmp)
            self.assertEqual(stale.returncode, 1)
        self.assertEqual((ROOT / ".gitattributes").read_text(encoding="utf-8"), "web/src/lib/locations.gen.ts text eol=lf\n")


if __name__ == "__main__":
    unittest.main()
