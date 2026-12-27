"""Contract tests for the packaged .baton.json presets and their loader."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from vibebaton.graph_engine import SCENARIOS, simulate_graph
from vibebaton.graph_schema import NodeType, WorkflowGraph
from vibebaton.presets import _MAX_PRESET_BYTES, list_presets, load_preset, validate_all_presets
from vibebaton.report import display_provider_name

PRESET_IDS = (
    "claude_only_3tier",
    "codex_only_3tier",
    "deepseek_bulk_factory",
    "flagship_4tier",
    "review_only_audit",
    "solo_coder_3tier",
    "specialist_panel",
    "starter_2tier",
)

LEGACY_PRESET_NODE_COUNTS = {
    "claude_only_3tier": 6,
    "codex_only_3tier": 6,
    "deepseek_bulk_factory": 4,
    "flagship_4tier": 10,
    "review_only_audit": 4,
    "solo_coder_3tier": 6,
    "starter_2tier": 4,
}


class TestPresetsModule(unittest.TestCase):
    def test_list_presets_returns_eight_summaries(self) -> None:
        summaries = list_presets()
        self.assertEqual([summary.id for summary in summaries], list(PRESET_IDS))
        self.assertEqual(len(summaries), 8)
        for summary in summaries:
            with self.subTest(preset=summary.id):
                self.assertGreater(summary.node_count, 0)
                self.assertGreater(summary.edge_count, 0)
                self.assertTrue(summary.path.endswith(".baton.json"), summary.path)

    def test_validate_all_presets_are_valid(self) -> None:
        results = validate_all_presets()
        self.assertEqual(sorted(results), list(PRESET_IDS))
        for preset_id, result in results.items():
            with self.subTest(preset=preset_id):
                self.assertTrue(result.valid, result.errors)
                self.assertEqual(result.errors, [])
                self.assertEqual(result.warnings, [])

    def test_legacy_preset_node_counts_are_unchanged(self) -> None:
        summaries = {summary.id: summary for summary in list_presets()}
        self.assertEqual(
            [preset_id for preset_id in PRESET_IDS if preset_id != "specialist_panel"],
            list(LEGACY_PRESET_NODE_COUNTS),
        )
        for preset_id, node_count in LEGACY_PRESET_NODE_COUNTS.items():
            with self.subTest(preset=preset_id):
                self.assertEqual(summaries[preset_id].node_count, node_count)

    def test_original_presets_declare_metadata(self) -> None:
        expected = {
            "flagship_4tier": (
                "general", ["claude_sub", "codex_sub", "opencode_cli"], "high",
                "VibeBaton Stage 1 four-tier workflow",
            ),
            "review_only_audit": (
                "audit", ["codex_sub", "claude_sub"], "medium",
                "VibeBaton mechanical gate principle",
            ),
            "solo_coder_3tier": (
                "general", ["claude_sub", "opencode_cli", "codex_sub"], "medium",
                "VibeBaton Stage 1 Golden Example",
            ),
            "starter_2tier": (
                "small_project", ["opencode_cli"], "low",
                "VibeBaton Stage 1 single-provider workflow",
            ),
        }
        summaries = {summary.id: summary.to_dict() for summary in list_presets()}
        for preset_id, (category, providers, cost_tier, inspired_by) in expected.items():
            with self.subTest(preset=preset_id):
                graph = load_preset(preset_id).to_dict()
                summary = summaries[preset_id]
                metadata = {
                    "category": category,
                    "required_providers": providers,
                    "cost_tier": cost_tier,
                    "inspired_by": inspired_by,
                }
                for field, value in metadata.items():
                    self.assertEqual(graph[field], value)
                    self.assertEqual(summary[field], value)

    def test_legacy_presets_derive_summary_metadata(self) -> None:
        expected = {
            "flagship_4tier": ("general", ["claude_sub", "codex_sub", "opencode_cli"]),
            "review_only_audit": ("audit", ["codex_sub", "claude_sub"]),
            "solo_coder_3tier": ("general", ["claude_sub", "opencode_cli", "codex_sub"]),
            "starter_2tier": ("small_project", ["opencode_cli"]),
        }
        with TemporaryDirectory() as directory:
            for preset_id in expected:
                data = load_preset(preset_id).to_dict()
                for field in ("category", "required_providers", "cost_tier", "inspired_by"):
                    del data[field]
                path = Path(directory) / f"{preset_id}.baton.json"
                path.write_text(json.dumps(data), encoding="utf-8")
            summaries = {summary.id: summary.to_dict() for summary in list_presets(directory)}
        for preset_id, (category, providers) in expected.items():
            with self.subTest(preset=preset_id):
                summary = summaries[preset_id]
                self.assertEqual(summary["category"], category)
                self.assertEqual(summary["required_providers"], providers)
                self.assertEqual(summary["cost_tier"], "medium")
                self.assertIsNone(summary["inspired_by"])

    def test_new_presets_declare_metadata(self) -> None:
        expected = (
            ("claude_only_3tier", "same_family", "claude_sub", "high"),
            ("codex_only_3tier", "same_family", "codex_sub", "medium"),
            ("deepseek_bulk_factory", "bulk_batch", "opencode_cli", "low"),
        )
        summaries = {summary.id: summary.to_dict() for summary in list_presets()}
        for preset_id, category, provider, cost_tier in expected:
            with self.subTest(preset=preset_id):
                graph = load_preset(preset_id).to_dict()
                summary = summaries[preset_id]
                metadata = {"category": category, "required_providers": [provider], "cost_tier": cost_tier}
                for field, value in metadata.items():
                    self.assertEqual(graph[field], value)
                    self.assertEqual(summary[field], value)

    def test_specialist_panel_metadata_and_nodes(self) -> None:
        graph = load_preset("specialist_panel")
        summaries = {summary.id: summary.to_dict() for summary in list_presets()}

        self.assertEqual(graph.category, "panel")
        self.assertEqual(graph.cost_tier, "medium")
        self.assertEqual(graph.required_providers, ["claude_sub", "gemini_http", "codex_sub", "opencode_cli"])
        self.assertEqual(len(graph.nodes), 8)
        self.assertEqual(summaries["specialist_panel"]["category"], "panel")
        self.assertEqual(summaries["specialist_panel"]["cost_tier"], "medium")
        self.assertEqual(summaries["specialist_panel"]["node_count"], 8)

        self.assertEqual(
            [node.label for node in graph.nodes],
            [
                "UX & Copy Specialist",
                "Visual & Structure Specialist",
                "Source & Safety Specialist",
                "Synthesizer",
                "Isolated Workers",
                "Mechanical Gate",
                "AI Reviewer",
                "Human Sign-Off",
            ],
        )

        specialists = [node for node in graph.nodes if node.label.endswith("Specialist")]
        self.assertEqual(len(specialists), 3)
        for node in specialists:
            with self.subTest(specialist=node.id):
                self.assertEqual(node.type, NodeType.reviewer_node)
                self.assertTrue(node.config.get("read_only"))
        self.assertEqual(
            {node.config["model"] for node in specialists},
            {"opus@high", "gemini-4-neon@high", "gpt-6.2-sol@max"},
        )

        synthesizer = next(node for node in graph.nodes if node.label == "Synthesizer")
        self.assertEqual(synthesizer.type, NodeType.planner_node)
        self.assertEqual(synthesizer.config["model"], "sonnet@high")

        workers = next(node for node in graph.nodes if node.label == "Isolated Workers")
        self.assertEqual(workers.type, NodeType.worker_node)
        self.assertEqual(workers.config["provider"], "opencode_cli")
        self.assertIn(workers.config["model"], {"deepseek-v4.1-flash@max", "gemini-4-hydrogen-high"})

        gate = next(node for node in graph.nodes if node.label == "Mechanical Gate")
        self.assertEqual(gate.type, NodeType.gate_node)
        self.assertEqual(
            [edge.target for edge in graph.edges if edge.source == gate.id and edge.source_handle == "fail"],
            [workers.id],
        )

        reviewer = next(node for node in graph.nodes if node.label == "AI Reviewer")
        self.assertEqual(reviewer.type, NodeType.reviewer_node)
        self.assertTrue(
            any(edge.source == reviewer.id and edge.source_handle == "escalate" for edge in graph.edges)
        )

        human = next(node for node in graph.nodes if node.label == "Human Sign-Off")
        self.assertEqual(human.type, NodeType.human_gate_node)

    def test_explicit_empty_provider_list_and_attribution_are_preserved(self) -> None:
        data = load_preset("starter_2tier").to_dict()
        data.update(
            id="custom_starter",
            category="general",
            required_providers=[],
            cost_tier="low",
            inspired_by="starter_2tier",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "custom_starter.baton.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            (summary,) = list_presets(directory)

        self.assertEqual(summary.category, "general")
        self.assertEqual(summary.required_providers, [])
        self.assertEqual(summary.cost_tier, "low")
        self.assertEqual(summary.inspired_by, "starter_2tier")
        self.assertEqual(summary.to_dict()["inspired_by"], "starter_2tier")

    def test_same_family_presets_use_one_provider_for_each_tier(self) -> None:
        tier_types = {NodeType.planner_node, NodeType.worker_node, NodeType.reviewer_node}
        for preset_id, provider in (
            ("claude_only_3tier", "claude_sub"),
            ("codex_only_3tier", "codex_sub"),
        ):
            with self.subTest(preset=preset_id):
                graph = load_preset(preset_id)
                tiers = [node for node in graph.nodes if node.type in tier_types]
                self.assertCountEqual([node.type for node in tiers], tier_types)
                self.assertEqual([node.config.get("provider") for node in tiers], [provider] * 3)

    def test_deepseek_bulk_factory_uses_opencode_go_and_deepseek_model(self) -> None:
        graph = load_preset("deepseek_bulk_factory")
        display_strings = [graph.name, graph.description, *graph.recommended_for]
        display_strings.extend(node.label for node in graph.nodes)
        for display in display_strings:
            with self.subTest(display=display):
                self.assertIn("OpenCode Go", display)
                self.assertNotRegex(display, r"\b(?:DSH|DeepSeek\s+API)\b")

        workers = [node for node in graph.nodes if node.type is NodeType.worker_node]
        self.assertTrue(workers)
        for node in graph.nodes:
            if node.type in {NodeType.planner_node, NodeType.worker_node}:
                with self.subTest(node=node.id):
                    provider = node.config["provider"]
                    self.assertEqual(provider, "opencode_cli")
                    self.assertEqual(display_provider_name(provider), "OpenCode")
                    self.assertEqual(node.config.get("model"), "deepseek-v4.1-flash@max")

    def test_legacy_dsh_provider_still_uses_its_own_display_name(self) -> None:
        display = display_provider_name("dsh_opencode")
        self.assertEqual(display, "DSH")
        self.assertNotIn("opencode", display.casefold())

    def test_load_preset_by_id_and_path(self) -> None:
        presets_dir = Path(__file__).resolve().parents[1] / "presets"
        for preset_id in PRESET_IDS:
            with self.subTest(preset=preset_id):
                by_id = load_preset(preset_id)
                self.assertIsInstance(by_id, WorkflowGraph)
                self.assertEqual(by_id.id, preset_id)

                by_path = load_preset(presets_dir / f"{preset_id}.baton.json")
                self.assertIsInstance(by_path, WorkflowGraph)
                self.assertEqual(by_path, by_id)

    def test_load_preset_unknown_id_raises_file_not_found(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "does_not_exist"):
            load_preset("does_not_exist")

    def test_every_preset_round_trips_through_dict(self) -> None:
        for summary in list_presets():
            with self.subTest(preset=summary.id):
                path = Path(summary.path)
                source = json.loads(path.read_text(encoding="utf-8"))
                graph = load_preset(path)
                serialized = graph.to_dict()
                self.assertEqual(serialized, source)
                self.assertEqual(WorkflowGraph.from_dict(serialized), graph)
                self.assertEqual(WorkflowGraph.from_dict(serialized).to_dict(), serialized)

    def test_every_preset_simulates_all_scenarios(self) -> None:
        for preset_id in PRESET_IDS:
            graph = load_preset(preset_id)
            for scenario in SCENARIOS:
                with self.subTest(preset=preset_id, scenario=scenario):
                    result = simulate_graph(graph, scenario)
                    self.assertEqual(result.status, "completed", result.trace[-2:])

    def test_flagship_preset_uses_expected_models(self) -> None:
        graph = load_preset("flagship_4tier")
        models = {node.config["model"] for node in graph.nodes if node.config.get("model")}
        expected = {
            "fable@high",
            "opus@high",
            "gpt-6.2-astra@xhigh",
            "gpt-6.2-sol@max",
            "deepseek-v4.1-flash@max",
        }
        self.assertTrue(expected.issubset(models), sorted(models))

    def test_review_only_audit_has_no_worker_node(self) -> None:
        graph = load_preset("review_only_audit")
        self.assertNotIn(NodeType.worker_node, {node.type for node in graph.nodes})

    def test_load_preset_rejects_intermediate_directory_symlink(self) -> None:
        data = load_preset("starter_2tier").to_dict()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            real_sub = root / "real_sub"
            real_sub.mkdir()
            preset_file = real_sub / "sample.baton.json"
            preset_file.write_text(json.dumps(data), encoding="utf-8")

            link_sub = root / "link_sub"
            try:
                os.symlink(real_sub, link_sub, target_is_directory=True)
            except OSError:
                if sys.platform != "win32":
                    self.skipTest("directory symlinks are not permitted in this environment")
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_sub), str(real_sub)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode != 0:
                    self.skipTest(f"directory junctions unavailable: {proc.stderr.strip()}")

            loaded = load_preset(preset_file, directory=root)
            self.assertEqual(loaded.id, "starter_2tier")

            with self.assertRaisesRegex(ValueError, "symlink"):
                load_preset(link_sub / "sample.baton.json", directory=root)

    def test_load_preset_rejects_oversized_file(self) -> None:
        with TemporaryDirectory() as directory:
            oversized = Path(directory) / "huge.baton.json"
            oversized.write_bytes(b" " * (_MAX_PRESET_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "maximum size"):
                load_preset(oversized, directory=directory)
            with self.assertRaisesRegex(ValueError, "maximum size"):
                load_preset(oversized)

    def test_preset_cache_invalidates_on_file_change_and_isolates_mutations(self) -> None:
        from unittest.mock import patch

        data = load_preset("starter_2tier").to_dict()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cached.baton.json"
            data["id"] = "cached_v1"
            path.write_text(json.dumps(data), encoding="utf-8")

            first = load_preset(path, directory=directory)
            self.assertEqual(first.id, "cached_v1")
            first.nodes[0].config["model"] = "mutated-model"

            with patch("vibebaton.presets.json.loads", wraps=json.loads) as mock_loads:
                second = load_preset(path, directory=directory)
            self.assertEqual(mock_loads.call_count, 0)
            self.assertNotEqual(second.nodes[0].config.get("model"), "mutated-model")

            data["id"] = "cached_v2_longer"
            path.write_text(json.dumps(data), encoding="utf-8")
            third = load_preset(path, directory=directory)
            self.assertEqual(third.id, "cached_v2_longer")


if __name__ == "__main__":
    unittest.main()
