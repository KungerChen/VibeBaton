"""Project convention scan: order, bounds, redaction and repository boundary."""
from __future__ import annotations
import tempfile
import unittest
from pathlib import Path
from tests.test_assistant_tools_repo import make_context
from vibebaton.assistant_tools import RepoPathError, call_tool, resolve_repo_path

TOKEN = "ghp_" + "a1B2" * 9

class ProjectConventionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())) / "repo"
        self.repo.mkdir()
        self.context = make_context(self.repo)
    def write(self, relative: str, text: str) -> None:
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    def test_present_files_order_fenced_headings_and_redaction(self) -> None:
        self.write("AGENTS.md", "# Agents\n```sh\n# fake\n```\n## Rules\nbody\n")
        self.write("CLAUDE.md", f"# Claude {TOKEN}\ntext {TOKEN}\n")
        self.write("CONTRIBUTING.md", "# Contribute\n")
        self.write(".baton/conventions.md", "# Baton\n")
        data = call_tool("get_project_conventions", self.context, {}).data
        self.assertEqual([item["path"] for item in data["files"]],
                         ["AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".baton/conventions.md"])
        self.assertEqual(data["files"][0]["headings"], ["Agents", "Rules"])
        self.assertNotIn(TOKEN, str(data))
        self.assertIn("[REDACTED]", data["files"][1]["excerpt"])
    def test_missing_unreadable_and_truncated_files_are_bounded(self) -> None:
        empty = call_tool("get_project_conventions", self.context, {})
        self.assertTrue(empty.ok and empty.data["files"] == [], empty.data)
        self.assertIn("No project convention files found", empty.data["summary"])
        self.write("AGENTS.md", "".join(f"# H{n}\n" for n in range(40)) + "x" * 50_000)
        (self.repo / "CLAUDE.md").mkdir()
        partial = call_tool("get_project_conventions", self.context, {})
        item = partial.data["files"][0]
        self.assertTrue(len(item["headings"]) == 20 and len(item["excerpt"]) == 1000)
        self.assertIn("truncated: AGENTS.md", partial.data["summary"])
        self.assertIn("skipped unreadable: CLAUDE.md", partial.data["summary"])
    def test_outside_link_is_not_read_and_shared_rule_stays_closed(self) -> None:
        outside = self.repo.parent / "outside"
        outside.mkdir()
        (outside / "conventions.md").write_text("# Outside\n", encoding="utf-8")
        try:
            from _winapi import CreateJunction
            CreateJunction(str(outside), str(self.repo / ".baton"))
        except ImportError:
            (self.repo / ".baton").symlink_to(outside, target_is_directory=True)
        self.assertEqual(call_tool("get_project_conventions", self.context, {}).data["files"], [])
        with self.assertRaises(RepoPathError):
            resolve_repo_path(self.repo, ".baton/conventions.md")
