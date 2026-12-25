"""Line annotations on a revision: word for word in revisions.md, invisible to what the child RFC yields.

Phase 24 must-guarantees 5 and 6. The sign-off page appends its compiled line annotations to the
revision note it sends to ``POST /api/runs/{id}/request-changes``. The block must reach the child's
``revisions.md`` unchanged, and the child RFC must yield the same verification commands and
acceptance criteria as without it, whatever the user wrote in a note.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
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

# The acceptance list runs straight into the next heading: no blank line closes its last item.
TIGHT_BLUEPRINT = """# Hello tool, revised

## Goals

Print a greeting twice.

## Verification & Acceptance Criteria

```bash
python -m unittest tests.test_hello
```

1. The tool prints hello twice.
2. The log names the run.
## Notes

Keep the greeting short.
"""

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "signoff_annotations"
# The block exactly as ``compileLineAnnotations`` (web/src/components/guided/signoffAnnotations.ts) writes
# it for the notes in annotations.json; signoffAnnotations.test.ts checks that it still does.
BLOCK = (FIXTURES / "compiled.md").read_text(encoding="utf-8")
# Paths that begin like an acceptance heading ("test-utils/", "验收-", "tests/"), Chinese, backticks, and
# a note holding a heading the RFC reader knows, bullets, a shell fence and a numbered list.
ANNOTATIONS: list[dict[str, Any]] = json.loads((FIXTURES / "annotations.json").read_text(encoding="utf-8"))["annotations"]
TRICKY_TEXT = next(note["text"] for note in ANNOTATIONS if note["id"] == "tricky")
QUOTED = "".join(f"> {line}".rstrip() + "\n" for line in BLOCK.splitlines())  # as the child's RFC holds it


def _note(*, with_annotations: bool, blueprint: str = REVISED_BLUEPRINT) -> str:
    """The revision note as ``revisionNote`` in GuidedWorkbench.tsx joins it."""
    words = ["Tighten the greeting.", *([BLOCK] if with_annotations else [])]
    return "\n\n".join([*words, f"Revised blueprint:\n\n{blueprint}"])


class SignoffAnnotationsRevisionTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def revise(self, key: str, note: str) -> dict[str, Any]:
        """Launch a parent from PARENT_RFC, give it a result commit and request changes with ``note``."""
        status, body = self._post("/api/runs/start", {"rfc_markdown": PARENT_RFC, "launch_request_id": key})
        self.assertEqual(status, 201, body)
        parent = fx.legacy_sample(self.store, body["run_id"])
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
        for note in ANNOTATIONS:
            for value in (note["path"], note["quote"], note["text"]):
                self.assertIn(value, revisions)
        self.assertIn(QUOTED, self.child_rfc(child))
        # The blueprint was written from the note and may have moved on from it.
        self.assertNotIn("Tighten the greeting.", self.child_rfc(child))

    def test_annotations_change_no_verification_command_or_acceptance_criterion(self) -> None:
        # A parent takes one revision only, so each note goes to its own parent launched from the same RFC.
        plain_child = self.revise("plain", _note(with_annotations=False))
        plain = self.child_rfc(plain_child)
        self.store.update_run_status(plain_child["id"], RunStatus.FAILED)  # frees the repository for the next launch
        noted = self.child_rfc(self.revise("noted", _note(with_annotations=True)))
        self.assertIn(QUOTED, noted)
        self.assertNotIn("Line annotations", plain)

        commands = extract_verification_commands(plain)
        self.assertEqual(commands, ["python -m unittest tests.test_hello"])
        self.assertEqual(extract_verification_commands(noted), commands)
        criteria = acceptance_criteria(plain)
        self.assertEqual([item["text"] for item in criteria], [
            "The tool prints hello twice.", "The log names the run.",
        ])
        self.assertEqual(acceptance_criteria(noted), criteria)

        # The same note without the quote would have added both a command and criteria: the input is a real test.
        unfenced = f"{noted.rstrip()}\n\n{TRICKY_TEXT}\n"
        self.assertIn("python -m unittest tests.test_extra", extract_verification_commands(unfenced))
        self.assertIn("Run the new check.", [item["text"] for item in acceptance_criteria(unfenced)])

    def test_a_note_heading_never_joins_an_acceptance_item_left_open_by_the_blueprint(self) -> None:
        # A note heading that read as an acceptance heading ("### test-utils/a.py:1 (new)", "### 验收-报告.md:...")
        # added its tail to the blueprint's last acceptance item when no blank line closed that item.
        plain_child = self.revise("tight-plain", _note(with_annotations=False, blueprint=TIGHT_BLUEPRINT))
        plain = self.child_rfc(plain_child)
        self.store.update_run_status(plain_child["id"], RunStatus.FAILED)  # frees the repository for the next launch
        noted = self.child_rfc(self.revise("tight-noted", _note(with_annotations=True, blueprint=TIGHT_BLUEPRINT)))
        self.assertIn(QUOTED, noted)
        self.assertIn("test-utils/a.py", noted)
        self.assertIn("验收-报告.md", noted)

        criteria = acceptance_criteria(plain)
        self.assertEqual([item["text"] for item in criteria], [
            "The tool prints hello twice.", "The log names the run.",
        ])
        self.assertEqual(acceptance_criteria(noted), criteria)
        commands = extract_verification_commands(plain)
        self.assertEqual(commands, ["python -m unittest tests.test_hello"])
        self.assertEqual(extract_verification_commands(noted), commands)
