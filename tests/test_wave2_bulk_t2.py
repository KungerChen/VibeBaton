"""Wave 2 bulk T2 regressions: effort ladders, lineup specs, and loop limits."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from vibebaton.allocation import compute_step_up_target
from vibebaton.config import ModelCapability, parse_config_dict
from vibebaton.graph_engine import GraphExecutionEngine, NodeExecutionResult
from vibebaton.graph_schema import (
    EdgeSpec,
    NodeSpec,
    NodeType,
    SchemaValidationError,
    WorkflowGraph,
    validate_graph,
)
from vibebaton.workflow_recommend import (
    LaunchSelectionError,
    ProviderReadiness,
    ReadinessSnapshot,
    validate_launch_selection,
)


class _FixedOutcomeHandler:
    async def handle(self, node: NodeSpec, context: dict[str, Any]) -> NodeExecutionResult:
        return NodeExecutionResult("out", {})


class TestEffortStepUpOrder(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = parse_config_dict({
            "providers": {"bulk": {}},
            "roles": {"bulk_worker": {"provider": "bulk", "model": "worker@medium"}},
        })
        self.catalog = [
            ModelCapability(
                "bulk", "worker@medium",
                ["minimal", "low", "medium", "high", "xhigh", "max", "ultra"], "eco", True,
            ),
        ]

    def test_every_effort_can_step_up_to_the_next_ready_effort(self) -> None:
        ladder = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
        for current, expected in zip(ladder, (*ladder[1:], None)):
            with self.subTest(current=current):
                target = compute_step_up_target("bulk", f"worker@{current}", self.cfg, self.catalog)
                self.assertEqual(target, ("bulk", f"worker@{expected}") if expected else None)

    def test_unready_higher_effort_is_skipped(self) -> None:
        catalog = [
            ModelCapability("bulk", "worker@medium", ["medium", "high"], "eco", True),
            ModelCapability("bulk", "worker@xhigh", ["xhigh"], "eco", False),
        ]

        self.assertEqual(
            compute_step_up_target("bulk", "worker@medium", self.cfg, catalog), ("bulk", "worker@high"),
        )
        self.assertIsNone(compute_step_up_target("bulk", "worker@medium", self.cfg, catalog, 2))


class TestLineupModelSpecs(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = ReadinessSnapshot(
            providers=(ProviderReadiness("claude_sub", "cli", True, True),),
            required_roles=("bulk_worker",),
        )

    def _lineup(self, spec: str) -> dict[str, dict[str, str]]:
        return {"roles": {"bulk_worker": "claude_sub"}, "model_overrides": {"bulk_worker": spec}}

    def test_model_spec_needs_a_model_name_and_effort_after_at(self) -> None:
        for spec in ("claude_sub:@high", "claude_sub:opus@"):
            with self.subTest(spec=spec):
                with self.assertRaises(LaunchSelectionError) as caught:
                    validate_launch_selection("overnight", self.snapshot, lineup=self._lineup(spec))
                self.assertEqual(caught.exception.codes, ("lineup_unavailable",))

    def test_valid_model_specs_still_pass_launch_preflight(self) -> None:
        for spec in ("claude_sub:opus@high", "claude_sub:opus"):
            with self.subTest(spec=spec):
                validate_launch_selection("overnight", self.snapshot, lineup=self._lineup(spec))


def _graph_with_edge_limit(max_loops: object) -> WorkflowGraph:
    return WorkflowGraph.from_dict({
        "schema_version": "1.0",
        "id": "edge_limits",
        "name": "Edge limits",
        "nodes": [
            {"id": "A", "type": "worker_node", "label": "A"},
            {"id": "B", "type": "gate_node", "label": "B"},
        ],
        "edges": [{"id": "ab", "source": "A", "target": "B", "max_loops": max_loops}],
    })


class TestEdgeLoopLimitParsing(unittest.TestCase):
    def test_non_positive_or_bool_edge_limits_are_rejected(self) -> None:
        for value in (True, False, 0, -1):
            with self.subTest(value=value):
                with self.assertRaises(SchemaValidationError):
                    _graph_with_edge_limit(value)

    def test_positive_integer_edge_limit_still_parses(self) -> None:
        self.assertEqual(_graph_with_edge_limit(1).edges[0].max_loops, 1)


def _cycle_with_node_limit(limit: object) -> WorkflowGraph:
    return WorkflowGraph(
        "1.0", "node_limits", "Node limits",
        [
            NodeSpec("A", NodeType.worker_node, "A", config={"max_loops": limit}),
            NodeSpec("B", NodeType.gate_node, "B"),
        ],
        [
            EdgeSpec("ab", "A", "B"),
            EdgeSpec("ba", "B", "A", target_handle="fix"),
        ],
    )


class TestNodeLoopLimitValidation(unittest.TestCase):
    def test_only_a_finite_number_of_at_least_one_bounds_a_cycle(self) -> None:
        for limit in (0, float("nan"), float("inf"), True, False):
            with self.subTest(limit=limit):
                result = validate_graph(_cycle_with_node_limit(limit))
                self.assertFalse(result.valid)
                self.assertTrue(any("Unbounded cycle" in error for error in result.errors))

    def test_valid_node_limit_still_bounds_the_cycle(self) -> None:
        for limit in (1, 2.0):
            with self.subTest(limit=limit):
                result = validate_graph(_cycle_with_node_limit(limit))
                self.assertTrue(result.valid, result.errors)


def _engine_cycle(invalid_limit: object) -> WorkflowGraph:
    return WorkflowGraph(
        "1.0", "engine_limits", "Engine limits",
        [
            NodeSpec("entry", NodeType.worker_node, "Entry"),
            NodeSpec("A", NodeType.worker_node, "A", config={"max_loops": 2}),
            NodeSpec("B", NodeType.worker_node, "B"),
            NodeSpec("C", NodeType.worker_node, "C", config={"max_loops": invalid_limit}),
        ],
        [
            EdgeSpec("start", "entry", "A"),
            EdgeSpec("ab", "A", "B"),
            EdgeSpec("bc", "B", "C"),
            EdgeSpec("ca", "C", "A"),
        ],
    )


class TestEngineLoopLimitValidation(unittest.TestCase):
    def test_invalid_node_limit_never_shadows_a_valid_limit(self) -> None:
        for limit in (0, float("nan"), float("inf"), True):
            with self.subTest(limit=limit):
                engine = GraphExecutionEngine(
                    _engine_cycle(limit), {NodeType.worker_node: _FixedOutcomeHandler()}, max_steps=20,
                )
                result = asyncio.run(engine.run())

                self.assertEqual(result.status, "halted")
                self.assertEqual(result.context["attempts"], {"entry": 1, "A": 3, "B": 3, "C": 3})
                self.assertEqual(
                    [event.edge_id for event in result.trace if event.kind == "loop_limit_reached"], ["ca"],
                )
                self.assertNotIn("max_steps", result.trace[-1].message)


if __name__ == "__main__":
    unittest.main()
