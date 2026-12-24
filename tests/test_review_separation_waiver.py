import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from tests import test_review_separation_engine as separation
from vibebaton import review_separation as rs
from vibebaton.db import _POLICY_DECISION_KINDS
from vibebaton.unattended_audit import audit_review_separation
from vibebaton.web_server import _BadRequest, _CanvasRequestHandler, _open_decision_payloads


class WaiverTests(unittest.IsolatedAsyncioTestCase):
    blocked_candidate = separation.CandidateTests.blocked_candidate

    async def test_explicit_review_and_audit(self):
        fixture, store, state = await self.blocked_candidate()
        card, = _open_decision_payloads(store, store.list_open_decisions("run"))
        labels = card["option_labels"]["waive_once"]
        self.assertTrue(labels["zh"] and labels["en"].isascii())
        self.assertNotIn("waive_once", _POLICY_DECISION_KINDS)
        handler = Mock()
        handler.server.store = store
        handler.server.repo_path = fixture.case.repo
        body = dict(decision="waive_once", decision_id=card["decision_id"])
        for flags in (dict(source="policy_apply"), dict(auto_approve_same_kind=True)):
            handler._read_json_body.return_value = dict(body, **flags)
            with self.assertRaises(_BadRequest):
                _CanvasRequestHandler._post_run_resolve(handler, "run")
        self.assertEqual(len(fixture.case.events("review_separation_waive_rejected")), 2)
        handler._read_json_body.return_value = body
        with patch("vibebaton.web_server._launch_resolved", return_value=(123, "RUNNING", None)):
            _CanvasRequestHandler._post_run_resolve(handler, "run")
        self.assertEqual(handler._send_json.call_args.args[0], 200)
        request = store.get_repair_state(fixture.node).pending.request
        self.assertNotEqual(request.review_id, state.pending.request.review_id)
        self.assertTrue(store.review_waiver(request, "task_review"))
        await fixture.execute(["PASS"], True)
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])
        self.assertFalse(store.review_waiver(request, "task_review"))
        waived, = fixture.case.events("review_separation_waived")
        self.assertEqual(waived["candidate_sha"], state.candidate.candidate_sha)
        self.assertEqual(waived["actor"], "human")
        self.assertTrue(waived["model_key"])
        events = store.get_events("run", limit=-1)
        self.assertTrue(audit_review_separation(events))
        store.audit_review_waivers("run")
        self.assertTrue(fixture.case.events("review_separation_audited")[-1]["passed"])
        store.log_event("run", "review_separation_waived", task_id="T1", payload=dict(waived, decision_id="fake"))
        store.audit_review_waivers("run")
        self.assertFalse(fixture.case.events("review_separation_audited")[-1]["checks"]["review_separation"])
        self.assertFalse(audit_review_separation([e for e in events if e["kind"] != "human_decision"]))
        event = next(e for e in events if e["kind"] == "review_separation_waived")
        self.assertFalse(audit_review_separation([*events, event]))
        for field in ("run_id", "node_id", "candidate_sha", "round", "purpose"):
            changed = dict(waived, **{field: 42 if field == "round" else "different"})
            self.assertFalse(rs.waiver_matches(waived, changed))
            event["payload_json"] = json.dumps(changed)
            self.assertFalse(audit_review_separation(events))

    async def test_second_dispatch_for_correction_is_blocked(self):
        fixture, store, _ = await self.blocked_candidate()
        with self.assertRaises(ValueError):
            store.resolve_decision("run", "waive_once", source="human")
        decision_id = store.list_open_decisions("run")[0]["decision_id"]
        store.resolve_decision("run", "waive_once", decision_id=decision_id, source="human")
        await fixture.execute(["invalid"], False)
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])
        self.assertEqual(len(fixture.case.events("review_separation_waived")), 1)
        self.assertEqual(len(fixture.case.events(rs.ERROR_UNSATISFIABLE)), 2)
        self.assertEqual(len(store.list_open_decisions("run")), 1)

    async def test_subscription_lock_still_filters_paid_provider(self):
        fixture, store, _ = await self.blocked_candidate()
        decision_id = store.list_open_decisions("run")[0]["decision_id"]
        store.resolve_decision("run", "waive_once", decision_id=decision_id, source="human")
        engine = fixture.case.engine
        guard = engine._separation_guard("run", "T1", "M1")
        guard.allow_same_model_once = True
        name = separation.EXPERT.provider
        paid = replace(engine.cfg.providers[name], billing_kind="metered")
        with patch.dict(engine.cfg.providers, {name: paid}), patch.object(
                engine, "_guided_launch_selection", return_value={"subscription_only": True}):
            select = engine._candidate_filter("run", engine.cfg, "reviewer", "T1", "M1", guard)
            self.assertEqual(select([(name, separation.EXPERT.spec)]), [])
