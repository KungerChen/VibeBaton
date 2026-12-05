"""Phase 11 M1: read-only failure diagnosis core, facts and signals."""

from __future__ import annotations

import unittest

from tests.lineage_fixtures import LineageFixture
from vibebaton.config import DiagnosisSettings, parse_config_dict
from vibebaton.panel_isolation import IsolatedTree, prepare_isolated_worktree, reset_and_remove


class DiagnosisSettingsTests(unittest.TestCase):
    def test_missing_table_means_defaults(self) -> None:
        cfg = parse_config_dict({})

        self.assertEqual(cfg.diagnosis, DiagnosisSettings(auto_on_failure=True, auto_apply=False))

    def test_table_overrides_each_switch(self) -> None:
        cfg = parse_config_dict({"diagnosis": {"auto_on_failure": False, "auto_apply": True}})

        self.assertEqual(cfg.diagnosis, DiagnosisSettings(auto_on_failure=False, auto_apply=True))

    def test_non_boolean_values_and_bad_shapes_are_rejected(self) -> None:
        for raw in (
            {"diagnosis": {"auto_on_failure": "yes"}},
            {"diagnosis": {"auto_apply": 1}},
            {"diagnosis": {"auto_retry": True}},
            {"diagnosis": True},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_config_dict(raw)


class IsolationStartPointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.fixture.git("checkout", "-b", "milestone/m1")
        self.fixture.add_commit("tests/test_api.py", "pinned\n", "Milestone work")
        self.fixture.git("checkout", "main")

    def _tree(self, **options: str) -> IsolatedTree:
        tree = prepare_isolated_worktree(self.fixture.repo, "run-sp", "diagnosis", "d1", **options)
        self.assertIsInstance(tree, IsolatedTree)
        self.addCleanup(reset_and_remove, tree)
        return tree

    def test_default_start_point_stays_head(self) -> None:
        tree = self._tree()

        self.assertFalse((tree.path / "tests" / "test_api.py").exists())

    def test_start_point_checks_out_the_named_branch(self) -> None:
        tree = self._tree(start_point="milestone/m1")

        self.assertEqual((tree.path / "tests" / "test_api.py").read_text(encoding="utf-8"), "pinned\n")
        self.assertEqual(self.fixture.git("rev-parse", "--abbrev-ref", "HEAD"), "main")


if __name__ == "__main__":
    unittest.main()
