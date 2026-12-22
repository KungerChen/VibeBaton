"""审核隔离的 HTTP 契约，使用临时工作区和真实 SQLite。"""

from unittest.mock import patch

from tests.readiness_fixtures import all_ready_host
from tests.test_node_models_api import AGY, CODEX, NodeModelsApiCase
from tests.test_web_server import WebServerTestCase, _graph_payload
from vibebaton import review_separation as rs


class NodeReviewTests(NodeModelsApiCase):
    def tables(self):
        with self.store._connect() as conn:
            return list(conn.iterdump())

    def freeze(self):
        keys = frozenset({"gpt-6.2-sol", "gemini-4-carbon"})
        self.store.save_review_separation_snapshot(self.run_id, "strict", rs.ActivationSnapshot(True, keys, keys, {}))

    def test_history_and_explicit_self_review(self):
        policy, snapshot = self.store.load_review_separation_snapshot(self.run_id)
        self.assertEqual((policy, snapshot.active), ("relaxed", False))
        self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        self.freeze()
        before = self.tables()
        status, body = self.put_task(execute=CODEX, review=CODEX)
        self.assert_rejected((status, body), 409, "REVIEW_SEPARATION_CONFLICT")
        self.assertEqual(body["conflicts"][0]["kind"], "self_review")
        self.assertEqual(before, self.tables())
        self.assertEqual(self.put_milestone(review=AGY, fix=AGY)[0], 409)
        self.store.log_event(self.run_id, "candidate_writer_recorded", payload={
            "scope": "task", "target_id": "M1-T1", "model_key": "gemini-4-carbon", "source": "expert",
        })
        before = self.tables()
        self.assertEqual(self.put_task(execute=CODEX, review=AGY)[0], 409)
        self.assertEqual(before, self.tables())

    def test_preview_and_two_step_swap(self):
        self.freeze()
        self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        self.assertEqual(self.put_milestone(review=AGY)[0], 200)
        path = self.path + "/preview"
        before = self.tables()
        here = {"path": str(self.repo), "generation": self.server.workspace_generation}
        changes = {"M1": {"review_model": CODEX}, "M1-T1": {"review_model": CODEX}}
        for string in (str(self.fixture.root), str(self.repo)):
            status, body = self.request("POST", path, {"changes": changes, "expected_workspace": string})
            self.assertEqual(status, 400, body)
            self.assertEqual(set(body), {"error"})
            self.assertIsInstance(body["error"], str)
        for stale in ({**here, "path": str(self.fixture.root)}, {**here, "generation": here["generation"] + 1}):
            self.assert_rejected(self.request("POST", path, {"changes": changes, "expected_workspace": stale}),
                                 409, "WORKSPACE_CHANGED")
        self.assertEqual(before, self.tables())
        status, result = self.request("POST", path, {"changes": changes, "expected_workspace": here})
        self.assertEqual(status, 200, result)
        self.assertEqual(set(result), {"policy", "active", "conflicts", "alternatives", "disabled_reasons"})
        self.assertEqual((result["policy"], result["active"]), ("strict", True))
        self.assertEqual({c["kind"] for c in result["conflicts"]}, {"self_review", "cross_node"})
        self.assertEqual(result["alternatives"]["M1"], ["gemini-4-carbon"])
        self.assertIn("gpt-6.2-sol", result["disabled_reasons"]["M1-T1"])
        self.assertNotIn("M1", result["disabled_reasons"])
        self.assertEqual(before, self.tables())
        self.assertEqual(self.put_milestone(review=CODEX)[0], 200)
        self.assertEqual(self.put_task(execute=AGY)[0], 200)
        self.assertEqual(self.request("POST", path, {"changes": {}})[0], 400)
        self.assertEqual(self.request("POST", path, {"changes": {}, "expected_workspace": here})[1]["conflicts"], [])

    def test_default_only_considers_integrated_writes(self):
        keys = frozenset({"gpt-6.2-sol", "gemini-4-carbon"})
        self.store.save_review_separation_snapshot(self.run_id, "default", rs.ActivationSnapshot(True, keys, keys, {}))
        self.assertEqual(self.put_task(execute=CODEX, review=CODEX)[0], 200)
        for key, integrated in (("gpt-6.2-sol", True), ("gemini-4-carbon", False)):
            self.store.log_event(self.run_id, "candidate_writer_recorded", payload={
                "scope": "milestone", "target_id": "M1", "model_key": key, "integrated": integrated,
            })
        here = {"path": str(self.repo), "generation": self.server.workspace_generation}
        changes = {"node_kind": "milestone", "target_id": "M1", "review_model": CODEX}
        status, body = self.request("POST", self.path + "/preview", {"changes": changes, "expected_workspace": here})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["conflicts"][0]["kind"], "cross_node")
        self.assertEqual(self.put_milestone(review=CODEX)[0], 200)


class LaunchReviewTests(WebServerTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(all_ready_host())
        self.enterContext(patch("vibebaton.web_server.studio_settings.cli_scan_max_age_sec", return_value=0))

    def save(self, value):
        return self.send_json("/api/config/review-separation", {"review_separation": value}, "PUT")[0]

    def test_config_and_freeze(self):
        self.assertEqual(self.save("invalid"), 400)
        self.assertEqual(self.save("strict"), 200)
        self.assertEqual(self.server.loader.reload(force=True).policies.review_separation, "strict")
        status, _, body = self.send_json("/api/runs", {"rfc_markdown": "# Review"})
        self.assertEqual(status, 201, body)
        load = self.server.store.load_review_separation_snapshot
        frozen = load(body["run_id"])
        self.assertEqual(frozen[0], "strict")
        self.assertTrue(frozen[1].exec_models)
        self.assertEqual(self.save("relaxed"), 200)
        self.assertEqual(load(body["run_id"]), frozen)

    def test_launch_override(self):
        def launch(value):
            return self.send_json("/api/runs/start", {"rfc_markdown": "# Review", "review_separation": value})

        self.assertEqual(launch(None)[0], 400)
        status, _, body = launch("strict")
        self.assertEqual(status, 201, body)
        self.assertEqual(self.server.store.load_review_separation_snapshot(body["run_id"])[0], "strict")

    def test_graph_opt_in(self):
        self.assertEqual(self.save("strict"), 200)
        graph = _graph_payload()
        for name, kind in (("router", "router"), ("expert", "worker"), ("merge", "merge"), ("review", "reviewer")):
            graph["nodes"].append(dict(id=name, type=kind + "_node", label=name))
        for node in graph["nodes"]:
            if node["type"] in ("worker_node", "reviewer_node"):
                node["config"] = {"provider": "codex_sub", "model": "gpt-6.2-sol@high"}
        for source, target in (("gate", "router"), ("router", "merge"), ("router", "expert"),
                               ("expert", "merge"), ("merge", "review")):
            graph["edges"].append(dict(id=source + target, source=source, target=target,
                                       sourceHandle="escalate" if target == "expert" else "out"))

        def validate(**options):
            return self.send_json("/api/graph/validate", {"graph": graph, **options})[2]

        baseline = validate()
        self.assertNotIn("review_separation", baseline)
        self.assertEqual(validate(include_review_separation=False), baseline)
        self.assertEqual(validate(include_review_separation=1), baseline)
        result = validate(include_review_separation=True)
        review = result.pop("review_separation")
        self.assertEqual(result, baseline)
        self.assertTrue(review["evaluated"], baseline)
        self.assertEqual(review["nodes"][0]["status"], "conflict")
        self.assertEqual(review["nodes"][0]["upstream_writers"], ["expert", "worker"])
