"""Line annotations on a revision: word for word in revisions.md, invisible to what the child RFC yields.

Phase 24 must-guarantees 5 and 6. The sign-off page appends its compiled line annotations to the
revision note it sends to ``POST /api/runs/{id}/request-changes``. The block must reach the child's
``revisions.md`` unchanged, and the child RFC must yield the same verification commands and
acceptance criteria as without it, whatever the user wrote in a note.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton.evidence import acceptance_criteria
from vibebaton.rfc_checker import extract_verification_commands
from vibebaton.schemas import RunStatus

PARENT_RFC = """# Hello tool

## Goals

Print a greeting from the command line.

## Verification & Acceptance Criteria

1. The tool prints hello.
2. The tests pass.

```bash
python -m unittest discover -s tests
```
"""

REVISED_BLUEPRINT = """# Hello tool, revised

## Goals

Print a greeting twice.

## Verification & Acceptance Criteria

1. The tool prints hello twice.
2. The log names the run.

```bash
python -m unittest tests.test_hello
```
"""

# A note can hold anything: here a heading the RFC reader knows, bullets, a shell fence and a numbered list.
TRICKY_TEXT = """Before merging, make sure of this:
## Verification & Acceptance Criteria
- the retry stays bounded
- the log names the run
```bash
python -m unittest tests.test_extra
npm test
```
1. Run the new check.
2. Compare the output."""

ANNOTATIONS = (
    ("src/vibebaton/handoff.py", "120-124", "new",
     "+    wt_path = takeover_worktree_path(repo, root, run_id, milestone_id)\n+    return wt_path",
     "这里要先校验路径在工作树根目录之内。"),
    # A heading for a path under tests/ is read as an acceptance heading; the fences keep that harmless.
    ("tests/test_handoff.py", "8", "new", "+    self.assertTrue(path.exists())", TRICKY_TEXT),
    ("docs/guide.md", "3", "old", "-Use ```bash fences.", "Keep the `bash` hint."),
)


def _fence(text: str) -> str:
    return "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)


def _annotation(path: str, lines: str, side: str, quote: str, text: str) -> str:
    """One note exactly as ``compileLineAnnotations`` in web/src/components/guided/signoffAnnotations.ts writes it."""
    quote_fence, text_fence = _fence(quote), _fence(text)
    return (f"### {path}:{lines} ({side})\n\n{quote_fence}diff\n{quote}\n{quote_fence}\n\n"
            f"{text_fence}text\n{text}\n{text_fence}")


BLOCK = "\n\n".join(["## Line annotations", *(_annotation(*note) for note in ANNOTATIONS)])


def _note(*, with_annotations: bool) -> str:
    """The revision note as ``revisionNote`` in GuidedWorkbench.tsx joins it."""
    parts = ["Tighten the greeting.", f"Revised blueprint:\n\n{REVISED_BLUEPRINT}"]
    return "\n\n".join([*parts, BLOCK] if with_annotations else parts)


class SignoffAnnotationsRevisionTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def revise(self, key: str, note: str) -> dict[str, Any]:
        """Launch a parent from PARENT_RFC, give it a result commit and request changes with ``note``."""
        status, body = self._post("/api/runs/start", {"rfc_markdown": PARENT_RFC, "launch_request_id": key})
        self.assertEqual(status, 201, body)
        parent = body["run_id"]
        _git(self.repo, "checkout", "-q", f"baton/runs/{parent}")
        (self.repo / "hello.py").write_text("print('hello')\n", encoding="utf-8")
        _git(self.repo, "add", "-f", "--", "hello.py")
        _git(self.repo, "commit", "-q", "-m", "hello")
        sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self.store.set_run_result_sha(parent, sha)
        self.store.update_run_status(parent, RunStatus.READY_FOR_FINAL_GATE)
        status, body = self._post(f"/api/runs/{parent}/request-changes", {"note": note})
        self.assertEqual(status, 200, body)
        child = self.store.get_run(body["revision_run_id"])
        self.assertEqual(child["parent_run_id"], parent)
        return child

    def child_rfc(self, child: dict[str, Any]) -> str:
        return Path(child["rfc_path"]).read_text(encoding="utf-8")

    def test_every_path_line_quote_and_note_reaches_revisions_md_word_for_word(self) -> None:
        child = self.revise("with-notes", _note(with_annotations=True))
        revisions = (self.repo / ".baton" / "runs" / child["id"] / "revisions.md").read_text(encoding="utf-8")
        self.assertIn(BLOCK, revisions)
        for path, lines, side, quote, text in ANNOTATIONS:
            self.assertIn(f"### {path}:{lines} ({side})", revisions)
            self.assertIn(quote, revisions)
            self.assertIn(text, revisions)
        self.assertTrue(revisions.rstrip("\n").endswith(BLOCK))
        self.assertIn(BLOCK, self.child_rfc(child))

    def test_annotations_change_no_verification_command_or_acceptance_criterion(self) -> None:
        # A parent takes one revision only, so each note goes to its own parent launched from the same RFC.
        plain_child = self.revise("plain", _note(with_annotations=False))
        plain = self.child_rfc(plain_child)
        self.store.update_run_status(plain_child["id"], RunStatus.FAILED)  # frees the repository for the next launch
        noted = self.child_rfc(self.revise("noted", _note(with_annotations=True)))
        self.assertIn(TRICKY_TEXT, noted)
        self.assertNotIn(BLOCK, plain)

        commands = extract_verification_commands(plain)
        self.assertEqual(commands, ["python -m unittest discover -s tests", "python -m unittest tests.test_hello"])
        self.assertEqual(extract_verification_commands(noted), commands)
        criteria = acceptance_criteria(plain)
        self.assertEqual([item["text"] for item in criteria], [
            "The tool prints hello.", "The tests pass.", "The tool prints hello twice.", "The log names the run.",
        ])
        self.assertEqual(acceptance_criteria(noted), criteria)

        # The same note outside its fence would have added both a command and criteria: the input is a real test.
        text_fence = _fence(TRICKY_TEXT)
        unfenced = noted.replace(f"{text_fence}text\n{TRICKY_TEXT}\n{text_fence}", TRICKY_TEXT)
        self.assertNotEqual(unfenced, noted)
        self.assertIn("python -m unittest tests.test_extra", extract_verification_commands(unfenced))
        self.assertIn("Run the new check.", [item["text"] for item in acceptance_criteria(unfenced)])
