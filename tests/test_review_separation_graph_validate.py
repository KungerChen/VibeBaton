"""graph/validate 的审核隔离附加字段：8 预设零改动、逆向穿透与未评估。"""

from __future__ import annotations

import json

from tests.loopback_http import LoopbackHTTPConnection
from tests.test_web_server import WebServerTestCase
from vibebaton import review_separation as rs
from vibebaton.graph_schema import WorkflowGraph
from vibebaton.presets import list_presets, load_preset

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

EXPECTED_UPSTREAM_WRITERS = {
    "claude_only_3tier": {"review": ["worker"]},
    "codex_only_3tier": {"review": ["worker"]},
    "deepseek_bulk_factory": {},
    "flagship_4tier": {
        "l2_review": ["l3_bulk"],
        "l1_milestone_review": ["l2_specialist", "l3_bulk"],
    },
    "review_only_audit": {
        "micro_security_review": [],
        "architecture_review": [],
    },
    "solo_coder_3tier": {"review": ["worker"]},
    "specialist_panel": {
        "ux_copy_specialist": [],
        "visual_structure_specialist": [],
        "source_safety_specialist": [],
        "ai_reviewer": ["isolated_workers"],
    },
    "starter_2tier": {},
}


class GraphValidateReviewSeparationTests(WebServerTestCase):
    def raw_validate(self, payload):
        body = json.dumps(payload).encode("utf-8")
        connection = LoopbackHTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        try:
            connection.request(
                "POST",
                "/api/graph/validate",
                body,
                {"Content-Type": "application/json", "Origin": self.DEV_ORIGIN},
            )
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def validate(self, graph, **options):
        status, _, body = self.send_json("/api/graph/validate", {"graph": graph, **options})
        self.assertEqual(status, 200, body)
        return body

    def test_presets_default_response_is_byte_identical_to_false(self):
        summaries = list_presets()
        self.assertEqual([summary.id for summary in summaries], list(PRESET_IDS))
        self.assertEqual(len(summaries), 8)
        for preset_id in PRESET_IDS:
            with self.subTest(preset=preset_id):
                graph = load_preset(preset_id).to_dict()
                status, baseline = self.raw_validate({"graph": graph})
                self.assertEqual(status, 200)
                baseline_body = json.loads(baseline)
                self.assertIs(baseline_body["valid"], True)
                self.assertNotIn("review_separation", baseline_body)
                status, explicit_false = self.raw_validate(
                    {"graph": graph, "include_review_separation": False}
                )
                self.assertEqual(status, 200)
                self.assertEqual(baseline, explicit_false)

    def test_presets_reviewer_upstream_writers_trace_to_workers(self):
        for preset_id in PRESET_IDS:
            with self.subTest(preset=preset_id):
                graph = load_preset(preset_id)
                body = self.validate(graph.to_dict(), include_review_separation=True)
                self.assertEqual(
                    set(body),
                    {"valid", "errors", "warnings", "entry_nodes", "has_cycles", "review_separation"},
                )
                review = body["review_separation"]
                self.assertEqual(set(review), {"policy", "evaluated", "nodes"})
                self.assertIn(review["policy"], ("relaxed", "default", "strict"))
                self.assertIs(review["evaluated"], True)
                actual = {node["node_id"]: node["upstream_writers"] for node in review["nodes"]}
                self.assertEqual(actual, EXPECTED_UPSTREAM_WRITERS[preset_id])
                worker_ids = {node.id for node in graph.nodes if node.type.value == "worker_node"}
                for writers in actual.values():
                    self.assertTrue(set(writers).issubset(worker_ids))

    def test_custom_chain_traces_through_router_merge_gate_to_gate(self):
        graph = {
            "schema_version": "1.0",
            "id": "custom_chain",
            "name": "Worker to gate chain",
            "nodes": [
                {"id": "worker", "type": "worker_node", "label": "Worker"},
                {"id": "router", "type": "router_node", "label": "Router"},
                {"id": "merge", "type": "merge_node", "label": "Merge"},
                {"id": "gate", "type": "gate_node", "label": "Gate"},
                {"id": "review", "type": "reviewer_node", "label": "Review"},
            ],
            "edges": [
                {"id": "e1", "source": "worker", "target": "router"},
                {"id": "e2", "source": "router", "target": "merge"},
                {"id": "e3", "source": "merge", "target": "gate"},
                {"id": "e4", "source": "gate", "sourceHandle": "pass", "target": "review"},
            ],
        }
        workflow = WorkflowGraph.from_dict(graph)
        self.assertEqual(rs.trace_upstream_writers(workflow, "gate"), ["worker"])
        body = self.validate(graph, include_review_separation=True)
        review = body["review_separation"]
        self.assertIs(review["evaluated"], True)
        self.assertEqual(
            [(node["node_id"], node["upstream_writers"]) for node in review["nodes"]],
            [("review", ["worker"])],
        )

    def test_escalate_edge_counts_as_writer_source(self):
        graph = {
            "schema_version": "1.0",
            "id": "custom_escalate",
            "name": "Escalate edge chain",
            "nodes": [
                {"id": "worker", "type": "worker_node", "label": "Worker"},
                {"id": "router", "type": "router_node", "label": "Router"},
                {"id": "expert", "type": "worker_node", "label": "Expert"},
                {"id": "merge", "type": "merge_node", "label": "Merge"},
                {"id": "review", "type": "reviewer_node", "label": "Review"},
            ],
            "edges": [
                {"id": "e1", "source": "worker", "target": "router"},
                {
                    "id": "e2",
                    "source": "router",
                    "sourceHandle": "escalate",
                    "target": "expert",
                    "max_loops": 2,
                },
                {"id": "e3", "source": "expert", "target": "merge"},
                {"id": "e4", "source": "merge", "target": "review"},
            ],
        }
        body = self.validate(graph, include_review_separation=True)
        self.assertIs(body["valid"], True)
        review = body["review_separation"]
        self.assertIs(review["evaluated"], True)
        self.assertEqual(
            [(node["node_id"], node["upstream_writers"]) for node in review["nodes"]],
            [("review", ["expert", "worker"])],
        )

    def test_demo_graph_without_nodes_is_not_evaluated(self):
        graph = {
            "schema_version": "1.0",
            "id": "demo",
            "name": "Demo",
            "nodes": [],
            "edges": [],
        }
        body = self.validate(graph, include_review_separation=True)
        self.assertIs(body["valid"], False)
        self.assertIs(body["review_separation"]["evaluated"], False)
        self.assertEqual(body["review_separation"]["nodes"], [])

    def test_valid_demo_graph_without_model_nodes_is_not_evaluated(self):
        graph = {
            "schema_version": "1.0",
            "id": "demo_model_free",
            "name": "Demo Model-Free",
            "nodes": [
                {"id": "gate", "type": "gate_node", "label": "Gate"},
                {"id": "human", "type": "human_gate_node", "label": "Signoff"},
            ],
            "edges": [
                {"id": "e1", "source": "gate", "sourceHandle": "pass", "target": "human"},
            ],
        }
        body = self.validate(graph, include_review_separation=True)
        self.assertIs(body["valid"], True)
        self.assertIs(body["review_separation"]["evaluated"], False)
        self.assertEqual(body["review_separation"]["nodes"], [])
