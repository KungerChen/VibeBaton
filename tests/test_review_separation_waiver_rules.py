import inspect
import json
import re
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from tests import test_review_separation_engine as separation
from vibebaton import db, model_catalog, review_separation as rs
from vibebaton.cli_runner import CLIResult
from vibebaton.unattended_audit import audit_review_separation
from vibebaton.web_server import _BadRequest, _CanvasRequestHandler, _open_decision_payloads


class WaiverRuleNegativeTests(unittest.IsolatedAsyncioTestCase):
    blocked_candidate = separation.CandidateTests.blocked_candidate

    async def test_law1_waiver_is_explicit_human_only(self):
        fixture, store, _ = await self.blocked_candidate()
        card, = _open_decision_payloads(store, store.list_open_decisions("run"))
        body = dict(decision="waive_once", decision_id=card["decision_id"])
        handler = Mock()
        handler.server.store = store
        handler.server.repo_path = fixture.case.repo
        for flags in (dict(source="policy_apply"), dict(auto_approve_same_kind=True)):
            with self.subTest(flags=flags):
                handler._read_json_body.return_value = dict(body, **flags)
                with self.assertRaises(_BadRequest):
                    _CanvasRequestHandler._post_run_resolve(handler, "run")
        self.assertEqual(len(fixture.case.events("review_separation_waive_rejected")), 2)
        for flags in (dict(source="policy_apply"), dict(auto_approve_same_kind=True, source="human"), {}):
            with self.subTest(store_flags=flags):
                with self.assertRaises(ValueError):
                    store.resolve_decision("run", "waive_once", decision_id=card["decision_id"], **flags)
        self.assertFalse(fixture.case.events("human_decision"))
        self.assertFalse(fixture.case.events("review_separation_waived"))
        self.assertEqual([d["decision_id"] for d in store.list_open_decisions("run")], [card["decision_id"]])
        source = inspect.getsource(db)
        definition = re.search(r"^_POLICY_DECISION_KINDS\s*=\s*(.+)$", source, re.M)
        self.assertIsNotNone(definition)
        self.assertNotIn("waive_once", definition.group(1))
        self.assertNotIn("waive_once", db._POLICY_DECISION_KINDS)

    async def test_law2_waiver_binding_rejects_each_single_field_change(self):
        fixture, store, _ = await self.blocked_candidate()
        store.resolve_decision("run", "waive_once", decision_id=store.list_open_decisions("run")[0]["decision_id"], source="human")
        state = store.get_repair_state(fixture.node)
        request = state.pending.request
        binding = store._waiver_binding(state, "task_review")
        self.assertTrue(store.review_waiver(request, "task_review"))
        with store._connect() as conn:
            decision_id = conn.execute(
                "SELECT decision_id FROM review_waivers WHERE run_id=? AND review_id=?",
                ("run", request.review_id),
            ).fetchone()[0]
        replacements = {
            "run_id": binding["run_id"] + "-other",
            "node_id": binding["node_id"] + "-other",
            "candidate_sha": "different-sha",
            "round": binding["round"] + 1,
            "purpose": "other_purpose",
        }
        for field in ("run_id", "node_id", "candidate_sha", "round", "purpose"):
            with self.subTest(field=field):
                changed = dict(binding, **{field: replacements[field]})
                self.assertNotEqual(changed[field], binding[field])
                self.assertFalse(rs.waiver_matches(binding, changed))
                with store._connect() as conn:
                    conn.execute(
                        "UPDATE review_waivers SET binding_json=? WHERE run_id=? AND review_id=?",
                        (json.dumps(changed), "run", request.review_id),
                    )
                self.assertFalse(store.review_waiver(request, "task_review"))
                with store._connect() as conn:
                    self.assertIsNone(conn.execute(
                        "SELECT 1 FROM review_waivers WHERE run_id=? AND review_id=?",
                        ("run", request.review_id),
                    ).fetchone())
                    conn.execute(
                        "INSERT INTO review_waivers VALUES (?, ?, ?, ?)",
                        ("run", request.review_id, decision_id, json.dumps(binding)),
                    )
        self.assertTrue(store.review_waiver(request, "task_review"))
        await fixture.execute(["PASS"], True)
        waived = fixture.case.events("review_separation_waived")
        self.assertEqual(len(waived), 1)
        self.assertEqual({key: waived[0][key] for key in binding}, binding)

    async def test_law3_waiver_still_runs_a_fresh_review_and_never_passes_directly(self):
        fixture, store, state = await self.blocked_candidate()
        previous_review_id = state.pending.request.review_id
        before = [e for e in store.get_events("run", limit=-1)
                  if e["kind"] == "role_invoked"
                  and json.loads(e["payload_json"]).get("purpose") == "task_review"]
        self.assertEqual(before, [])
        store.resolve_decision("run", "waive_once", decision_id=store.list_open_decisions("run")[0]["decision_id"], source="human")
        resumed = store.get_repair_state(fixture.node)
        request = resumed.pending.request
        self.assertNotEqual(request.review_id, previous_review_id)
        self.assertEqual(fixture.calls, ["task_execute"])
        self.assertFalse(fixture.case.events("task_passed"))
        after_resolve = store.get_events("run", limit=-1)
        self.assertFalse([
            e for e in after_resolve
            if e["kind"] == "role_invoked"
            and json.loads(e["payload_json"]).get("review_id") == request.review_id
        ])
        await fixture.execute(["invalid"], False)
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])
        events = store.get_events("run", limit=-1)
        reviews = [
            e for e in events
            if e["kind"] == "role_invoked"
            and json.loads(e["payload_json"]).get("purpose") == "task_review"
        ]
        self.assertEqual(len(reviews), len(before) + 1)
        self.assertEqual(json.loads(reviews[-1]["payload_json"])["review_id"], request.review_id)
        self.assertFalse(fixture.case.events("task_passed"))
        waived = [e for e in events if e["kind"] == "review_separation_waived"]
        self.assertEqual(len(waived), 1)
        self.assertLess(waived[0]["id"], reviews[-1]["id"])

    async def test_law3_waiver_verdict_comes_from_fresh_review(self):
        fixture, store, _ = await self.blocked_candidate()
        store.resolve_decision("run", "waive_once", decision_id=store.list_open_decisions("run")[0]["decision_id"], source="human")
        request = store.get_repair_state(fixture.node).pending.request

        def reply(_file, state):
            raw = {
                "target_id": "T1",
                "candidate_id": state.candidate.candidate_id,
                "verdict": "MINOR_FIX",
                "summary": "Wrong title",
                "blocking_issues": [{
                    "file": "web/index.html", "tier": "blocking", "category": "content",
                    "line": 1, "criterion": "AC-1", "message": "Wrong title",
                    "suggested_fix": "Restore h1", "verification": "Inspect h1",
                }],
                "issue_checks": [],
                "change_checks": [],
                "delta_result": "not_applicable",
                "nitpicks": [],
            }
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        state = await fixture.execute([reply], False)
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])
        events = store.get_events("run", limit=-1)
        reviews = [
            e for e in events
            if e["kind"] == "role_invoked"
            and json.loads(e["payload_json"]).get("purpose") == "task_review"
        ]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(json.loads(reviews[-1]["payload_json"])["review_id"], request.review_id)
        self.assertEqual(len(state.reviews), 1)
        self.assertEqual(state.reviews[-1].review.request.review_id, request.review_id)
        self.assertEqual(state.reviews[-1].review.verdict.value, "MINOR_FIX")
        self.assertEqual(state.reviews[-1].effective_verdict.value, "MINOR_FIX")
        self.assertEqual(state.pending.kind, "repair")
        updated = [e for e in events if e["kind"] == "review_issues_updated"]
        self.assertEqual(len(updated), 1)
        self.assertEqual(json.loads(updated[-1]["payload_json"])["verdict"], "MINOR_FIX")
        rejected = fixture.case.events("task_review_rejected")
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["verdict"], "MINOR_FIX")
        self.assertFalse(fixture.case.events("task_review_passed"))
        self.assertFalse(fixture.case.events("task_passed"))

    async def test_law4_subscription_lock_and_unauthorized_providers_block_waiver(self):
        fixture, store, _ = await self.blocked_candidate()
        store.resolve_decision("run", "waive_once", decision_id=store.list_open_decisions("run")[0]["decision_id"], source="human")
        engine = fixture.case.engine
        guard = engine._separation_guard("run", "T1", "M1")
        guard.allow_same_model_once = True
        name = separation.EXPERT.provider
        paid = replace(engine.cfg.providers[name], billing_kind="metered")
        self.assertTrue(guard(name, separation.EXPERT.spec))
        with patch.dict(engine.cfg.providers, {name: paid}), patch.object(
                engine, "_guided_launch_selection", return_value={"subscription_only": True}):
            select = engine._candidate_filter("run", engine.cfg, "reviewer", "T1", "M1", guard)
            self.assertEqual(select([(name, separation.EXPERT.spec)]), [])
        blocked = fixture.case.events("dispatch_candidates_blocked")[-1]
        self.assertTrue(blocked["subscription_only"])
        self.assertEqual(blocked["kept"], [])
        self.assertEqual(blocked["blocked_by_subscription_lock"], [f"{name}:{separation.EXPERT.spec}"])
        models = model_catalog.BUNDLED_MODELS
        lineup = {
            "review": [
                ("codex_sub", "gpt-6.2-astra"),
                ("claude_sub", "claude-sonnet-5-5"),
                ("openai_http", "gpt-5"),
            ],
            "execute": [
                ("dsh_opencode", "deepseek-v4.1-flash"),
                ("openai_http", "gpt-4o"),
            ],
        }
        authorized = {
            "codex_sub": {"ready": True, "billing_kind": "subscription"},
            "claude_sub": {"ok": True, "billing_kind": "subscription"},
            "dsh_opencode": {"ready": True, "billing_kind": "subscription"},
        }
        for extra in ({}, {"ready": False}):
            with self.subTest(providers_cfg=extra):
                snapshot = rs.compute_activation(
                    lineup, models=models, providers_cfg=dict(authorized, openai_http=extra),
                    subscription_only=True,
                )
                self.assertTrue(snapshot.active)
                self.assertNotIn(rs.identity_key("openai_http", "gpt-5", models=models),
                                 snapshot.review_models)
                self.assertNotIn(rs.identity_key("openai_http", "gpt-4o", models=models),
                                 snapshot.exec_models)
                self.assertEqual(snapshot.excluded["openai_http:gpt-5"], "provider_not_ready")
                self.assertEqual(snapshot.excluded["openai_http:gpt-4o"], "provider_not_ready")

    async def test_law5_waiver_audit_requires_single_matching_event(self):
        fixture, store, _ = await self.blocked_candidate()
        store.resolve_decision("run", "waive_once", decision_id=store.list_open_decisions("run")[0]["decision_id"], source="human")
        request = store.get_repair_state(fixture.node).pending.request
        await fixture.execute(["PASS"], True)
        events = store.get_events("run", limit=-1)
        waived_events = [e for e in events if e["kind"] == "review_separation_waived"]
        self.assertEqual(len(waived_events), 1)
        waived_event = waived_events[0]
        waived = json.loads(waived_event["payload_json"])
        self.assertEqual(waived["review_id"], request.review_id)
        human = [e for e in events if e["kind"] == "human_decision"
                 and json.loads(e["payload_json"]).get("separation_action") == "waive_once"]
        self.assertEqual(len(human), 1)
        self.assertTrue(audit_review_separation(events))
        for name, changed_payload in {
            "decision_id": dict(waived, decision_id="fake"),
            "review_id": dict(waived, review_id="other-review"),
            "candidate_sha": dict(waived, candidate_sha="different"),
        }.items():
            with self.subTest(mismatch=name):
                tampered = [dict(e) for e in events]
                for event in tampered:
                    if event["id"] == waived_event["id"]:
                        event["payload_json"] = json.dumps(changed_payload)
                self.assertFalse(audit_review_separation(tampered))
        self.assertFalse(audit_review_separation([e for e in events if e["kind"] != "human_decision"]))
        self.assertFalse(audit_review_separation([*events, dict(waived_event)]))
        store.log_event("run", "review_separation_waived", task_id="T1",
                        payload=dict(waived, decision_id="fake"))
        store.audit_review_waivers("run")
        audited = fixture.case.events("review_separation_audited")[-1]
        self.assertFalse(audited["passed"])
        self.assertFalse(audited["checks"]["review_separation"])
