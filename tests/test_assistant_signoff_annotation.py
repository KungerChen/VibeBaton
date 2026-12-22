"""Sign-off note suggestions: validation, stale cards and a draft that writes nothing."""

import unittest
from functools import partial

from tests.lineage_fixtures import LineageFixture
from vibebaton.assistant_actions import ACTIONS, ActionContext, ActionError, confirm_card, propose
from vibebaton.schemas import RunStatus
from vibebaton.web_server import create_server

ACTION, READY = "suggest_signoff_annotation", RunStatus.READY_FOR_FINAL_GATE


class SignoffAnnotationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        root, repo, self.base = self.fixture.root, self.fixture.repo, self.fixture.add_commit("src/a.py", "A\nB\n", "Base")
        self.head = self.fixture.add_commit("src/a.py", "KEY = 1\nNAME = 2\n", "Add")
        self.server = self.enterContext(create_server(
            repo, port=0, credentials_path=root / "credentials.json", assistant_config_path=root / "a.json"))
        self.store, self.session = self.server.store, self.server.assistant_sessions.create().session_id
        self.confirm = partial(confirm_card, self.server, self.server.card_registry,
                               self.server.assistant_sessions, local_desktop=False)
        self.run_id = self.store.create_run(repo, repo / "README.md")
        self.set_run(READY, self.head)
        self.params = {"run_id": self.run_id, "path": "src\\a.py", "side": "new", "start": 1, "end": 2,
                       "text": "  Rename KEY \n", "quote": "+KEY = 1\n+NAME = 2"}

    def set_run(self, status: RunStatus, sha: str | None) -> None:
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status = ?, start_sha = ?, result_sha = ?", (status.value, self.base, sha))

    def propose(self, params: dict, language: str = "en"):
        self.context = ActionContext(self.server, self.session, language, self.server.workspace_generation)
        return propose(ACTION, params, self.context, self.server.card_registry, after_repo_read=False)

    def snapshot(self) -> tuple:
        return (len(self.store.get_events_after(0)), self.store.get_run(self.run_id),
                self.fixture.git("status", "--porcelain"), self.fixture.git("for-each-ref"))

    def test_card_returns_the_draft_without_side_effects(self) -> None:
        before = self.snapshot()
        chinese = self.propose({**self.params, "side": "old", "text": "x" * 2_000}, "zh")
        card = self.propose(self.params)
        self.assertEqual([row["after"] for row in card.rows], ["src/a.py", "1-2 (after the change)", "Rename KEY"])
        self.assertEqual([row["label"] for row in chinese.rows], ["目标文件", "行范围", "建议批注"])
        self.assertEqual(self.snapshot(), before)
        draft = {"id": None, "path": "src/a.py", "side": "new", "start": 1, "end": 2, "text": "Rename KEY",
                 "quote": self.params["quote"]}
        receipt = {"ok": True, "run_id": self.run_id, "head_sha": self.head, "draft": draft}
        self.assertEqual(self.confirm(card.card_id), (200, {"status": "executed", "receipt": receipt}))
        self.assertEqual(self.snapshot(), before)

    def test_quote_is_rebuilt_from_the_diff_as_the_page_formats_it(self) -> None:
        self.base = self.fixture.add_commit("src/a.py", "old\n" + "same\n" * 20 + "end\n", "Long base")
        self.set_run(READY, self.fixture.add_commit("src/a.py", "\n".join("abcdefghi") + "\n" + "same\n" * 20 + "z\n", "Long"))
        six = "+a\n+b\n+c\n+d\n+e\n+f"
        for side, start, end, given, quote in (("new", 1, 9, six + "\n+g\n+h\n+i", six + "\n... (3 more lines)"),
                                               ("new", 1, 6, "+ a", six), ("old", 1, 2, "", "-old\n same")):
            card = self.propose({**self.params, "side": side, "start": start, "end": end, "quote": given})
            self.assertEqual(self.confirm(card.card_id)[1]["receipt"]["draft"]["quote"], quote)
        for start, end in ((20, 20), (9, 14), (1, 30), (99, 99)):  # unchanged, past a hunk, across hunks, no such line
            self.assertRaisesRegex(ActionError, "lines_not_in_diff", self.propose, {**self.params, "start": start, "end": end})

    def test_invalid_parameters_are_rejected(self) -> None:
        cases = [{"side": "both"}, {"start": 0}, {"start": 3}, {"start": True}, {"end": True}, {"end": 2.0},
                 {"text": " \n"}, {"text": "x" * 2_001}, {"quote": None}, {"path": "../a.py"}, {"path": "/a.py"},
                 {"path": "C:\\a.py"}, {"path": "README.md"}, {"run_id": "missing"}, {"extra": 1}]
        missing = [{key: value for key, value in self.params.items() if key != field} for field in self.params]
        for params in [*missing, *({**self.params, **change} for change in cases)]:
            with self.assertRaises(ActionError, msg=params):
                self.propose(params)

    def test_run_must_be_ready_and_unchanged(self) -> None:
        for state in ((RunStatus.RUNNING, self.head), (READY, None), (READY, "f" * 40)):
            self.set_run(*state)
            self.assertRaises(ActionError, self.propose, self.params)
        for status, sha in ((RunStatus.RUNNING, self.head), (READY, self.base)):
            self.set_run(READY, self.head)
            card = self.propose(self.params)
            self.set_run(status, sha)  # execute must also notice a change that lands after the card check
            self.assertRaises(ActionError, ACTIONS[ACTION].execute, card.params, self.context, card)
            self.assertEqual(self.confirm(card.card_id), (409, {"code": "CARD_STALE", "reason": "state_changed"}))
