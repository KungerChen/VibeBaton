"""API tests for combined assistant export and redaction."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from tests.assistant_memory_fixtures import make_local_assistant_dir, make_tracked_baton_git_repo
from vibebaton import web_server
from vibebaton.assistant_memory import LogRecord, MemoryStore
from vibebaton.credentials import save_credentials


SESSION_ID = "1" * 32
OTHER_SESSION_ID = "2" * 32
STARTED_AT = "2026-12-07T08:00:00.000000Z"
ENDED_AT = "2026-12-07T08:01:00.000000Z"

SECRET = "sk-live-ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
LITERAL_SECRET = "fixture-literal-credential-value"
EMAIL = "alice@example.com"
PRIVATE_IP = "192.168.1.20"
DIFF = (
    "diff --git a/app.py b/app.py\n"
    "index 1111111..2222222 100644\n"
    "--- a/app.py\n"
    "+++ b/app.py\n"
    "@@ -1,2 +1,2 @@\n"
    "-old line\n"
    "+new line\n"
)
FENCE = "```python\nprint('fenced block stays')\n```"


class AssistantExportApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = make_tracked_baton_git_repo(self.root / "project")
        self.local = make_local_assistant_dir(self.root)
        self.credentials = self.local / "credentials.json"
        self.config = self.local / "assistant_config.json"
        self.store = MemoryStore(self.repo)
        self.absolute_path = str(self.repo / "private" / "notes.txt")
        self.stack = (
            "Traceback (most recent call last):\n"
            f'  File "{self.absolute_path}", line 7, in <module>\n'
            "    main()\n"
            "ValueError: fixture boom\n"
        )
        self.server = self.enterContext(web_server.create_server(
            self.repo, port=0, credentials_path=self.credentials, assistant_config_path=self.config,
        ))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)) as client:
            client.request(method, "/api/assistant/" + path, json.dumps(body) if body is not None else None, headers)
            with client.getresponse() as response:
                return response.status, json.load(response)

    def export(self, **fields: object) -> tuple[int, dict[str, object]]:
        body = {"scope": "all", "format": "markdown", "redacted": True, **fields}
        return self.request("POST", "export", body)

    def seed_sensitive_content(self) -> None:
        save_credentials({"VIBEBATON_ASSISTANT_API_KEY": LITERAL_SECRET}, self.credentials)
        content = "\n\n".join((
            "Remember these fixture values.",
            f"secret={SECRET}",
            f"path={self.absolute_path}",
            f"mail={EMAIL}",
            f"host={PRIVATE_IP}",
            f"literal={LITERAL_SECRET}",
            DIFF,
            self.stack,
            FENCE,
        ))
        records = [
            LogRecord(id="a" * 32, at=STARTED_AT, role="user", text=content),
            LogRecord(id="b" * 32, at=ENDED_AT, role="assistant", text="Logged copy.\n" + content),
            LogRecord(id="c" * 32, at=ENDED_AT, role="card", card={
                "action": "export_fixture", "status": "pending", "detail": f"{SECRET} {self.absolute_path}",
            }),
        ]
        self.store.add_item(content, ["fixture"])
        self.store.append_records(SESSION_ID, records)

    @staticmethod
    def json_texts(value: object) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from AssistantExportApiTests.json_texts(item)
        elif isinstance(value, list):
            for item in value:
                yield from AssistantExportApiTests.json_texts(item)

    def exported_text(self, fmt: str, content: str) -> str:
        if fmt == "markdown":
            return content
        return "\n".join(self.json_texts(json.loads(content)))

    def file_listing(self) -> list[str]:
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file())

    def test_redacted_exports_replace_sensitive_text_and_keep_fenced_blocks(self) -> None:
        self.seed_sensitive_content()
        for fmt, extension in (("markdown", ".md"), ("json", ".json")):
            with self.subTest(fmt=fmt):
                status, payload = self.export(format=fmt)
                self.assertEqual(status, 200, payload)
                self.assertTrue(str(payload["filename"]).endswith(extension))
                text = self.exported_text(fmt, str(payload["content"]))
                for sensitive in (
                    SECRET, LITERAL_SECRET, EMAIL, PRIVATE_IP, self.absolute_path,
                    "diff --git", "ValueError: fixture boom",
                ):
                    self.assertNotIn(sensitive, text)
                for marker in (
                    "[REDACTED]", "[REDACTED_EMAIL]", "[REDACTED_IP]", "[diff stripped]",
                    "[stack trace stripped]", FENCE,
                ):
                    self.assertIn(marker, text)

    def test_full_exports_preserve_original_text(self) -> None:
        self.seed_sensitive_content()
        for fmt in ("markdown", "json"):
            with self.subTest(fmt=fmt):
                status, payload = self.export(format=fmt, redacted=False)
                self.assertEqual(status, 200, payload)
                text = self.exported_text(fmt, str(payload["content"]))
                for original in (
                    SECRET, LITERAL_SECRET, EMAIL, PRIVATE_IP, self.absolute_path,
                    DIFF, self.stack, FENCE,
                ):
                    self.assertIn(original, text)

    def test_redacted_card_strips_multiline_diff_and_stack(self) -> None:
        card_diff = DIFF.replace("+new line", "+card-only-diff-line")
        card_stack = self.stack.replace("ValueError: fixture boom", "ValueError: card-only boom")
        self.store.append_records(SESSION_ID, [
            LogRecord(id="a" * 32, at=STARTED_AT, role="card", card={
                "action": "review_diff", "diff": card_diff, "stack": card_stack,
            }),
        ])

        for fmt in ("markdown", "json"):
            with self.subTest(fmt=fmt):
                status, payload = self.export(format=fmt)
                self.assertEqual(status, 200, payload)
                text = self.exported_text(fmt, str(payload["content"]))
                self.assertNotIn("card-only-diff-line", text)
                self.assertNotIn("ValueError: card-only boom", text)
                self.assertIn("[diff stripped]", text)
                self.assertIn("[stack trace stripped]", text)

        status, payload = self.export(format="markdown", redacted=False)
        self.assertEqual(status, 200, payload)
        text = str(payload["content"])
        self.assertIn("card-only-diff-line", text)
        self.assertIn("ValueError: card-only boom", text)

        status, payload = self.export(format="json", redacted=False)
        self.assertEqual(status, 200, payload)
        text = self.exported_text("json", str(payload["content"]))
        self.assertIn(card_diff, text)
        self.assertIn(card_stack, text)

    def test_selected_scope_exports_only_chosen_items_and_rejects_empty_selection(self) -> None:
        first = self.store.add_item("first-memory-marker")
        self.store.add_item("second-memory-marker")
        self.store.append_records(SESSION_ID, [
            LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="first-session-marker"),
        ])
        self.store.append_records(OTHER_SESSION_ID, [
            LogRecord(id="b" * 32, at=ENDED_AT, role="user", text="second-session-marker"),
        ])

        status, payload = self.export(scope="selected", memory_ids=[first["id"]])
        self.assertEqual(status, 200, payload)
        text = str(payload["content"])
        self.assertIn("first-memory-marker", text)
        self.assertNotIn("second-memory-marker", text)
        self.assertNotIn("first-session-marker", text)

        status, payload = self.export(scope="selected", session_ids=[SESSION_ID])
        self.assertEqual(status, 200, payload)
        text = str(payload["content"])
        self.assertIn("first-session-marker", text)
        self.assertNotIn("second-session-marker", text)
        self.assertNotIn("first-memory-marker", text)

        for fields in ({}, {"memory_ids": []}, {"session_ids": []}, {"memory_ids": [], "session_ids": []}):
            with self.subTest(fields=fields):
                status, payload = self.export(scope="selected", **fields)
                self.assertEqual((status, payload.get("code")), (400, "EMPTY_SELECTION"))

    def test_export_returns_413_above_eight_mebibytes(self) -> None:
        huge = "x" * (8 * 1024 * 1024 + 1)
        self.store.append_records(SESSION_ID, [
            LogRecord(id="a" * 32, at=STARTED_AT, role="user", text=huge),
        ])
        status, payload = self.export(redacted=False)
        self.assertEqual((status, payload.get("code")), (413, "EXPORT_TOO_LARGE"))

    def test_export_writes_no_files_and_reflects_deletions_and_updates(self) -> None:
        deleted = self.store.add_item("before-delete-marker")
        updated = self.store.add_item("before-update-marker")
        kept = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="keep-log-marker")
        removed = LogRecord(id="b" * 32, at=ENDED_AT, role="assistant", text="drop-log-marker")
        self.store.append_records(SESSION_ID, [kept, removed])

        self.store.delete_items([deleted["id"]])
        self.store.update_item(updated["id"], content="after-update-marker", expected_updated_at=updated["updated_at"])
        self.assertTrue(self.store.delete_record(SESSION_ID, removed["id"]))
        before = self.file_listing()

        for fmt in ("markdown", "json"):
            with self.subTest(fmt=fmt):
                status, payload = self.export(format=fmt)
                self.assertEqual(status, 200, payload)
                text = str(payload["content"])
                self.assertNotIn("before-delete-marker", text)
                self.assertNotIn("before-update-marker", text)
                self.assertIn("after-update-marker", text)
                self.assertNotIn("drop-log-marker", text)
                self.assertIn("keep-log-marker", text)

        self.assertEqual(self.file_listing(), before)

    def test_export_checks_the_expected_workspace(self) -> None:
        self.store.add_item("workspace-marker")
        status, payload = self.export(expected_workspace={"path": str(self.repo), "generation": 1})
        self.assertEqual(status, 200, payload)
        status, payload = self.export(expected_workspace={"path": str(self.repo), "generation": 2})
        self.assertEqual((status, payload.get("code")), (409, "WORKSPACE_CHANGED"))

    def test_markdown_export_closes_unclosed_fences_per_entry(self) -> None:
        self.store.add_item("Broken memory\n```python\nprint(1)")
        self.store.append_records(SESSION_ID, [
            LogRecord(id="d" * 32, at=STARTED_AT, role="assistant", text="Half code\n````ts\nconst x = 1;"),
            LogRecord(id="e" * 32, at=ENDED_AT, role="user", text="Next message"),
        ])
        status, payload = self.export(format="markdown", redacted=False)
        self.assertEqual(status, 200, payload)
        md = str(payload["content"])
        self.assertIn("print(1)\n```", md)
        self.assertIn("const x = 1;\n````", md)

    def test_export_isolates_corrupt_memory_and_log_files(self) -> None:
        item = self.store.add_item("selected-memory-marker")
        self.store.append_records(SESSION_ID, [
            LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="selected-session-marker"),
        ])
        bad_log = self.store.directory / "logs" / f"{OTHER_SESSION_ID}.jsonl"
        bad_log.write_bytes(b"\xff\xfe{bad-json\n")

        status, payload = self.export(scope="selected", memory_ids=[item["id"]], session_ids=[])
        self.assertEqual(status, 200, payload)
        self.assertIn("selected-memory-marker", str(payload["content"]))

        (self.store.directory / "memory.json").write_bytes(b'{"schema_version": 1, "items": [')
        status, payload = self.export(scope="selected", memory_ids=[], session_ids=[SESSION_ID])
        self.assertEqual(status, 200, payload)
        self.assertIn("selected-session-marker", str(payload["content"]))

        status, payload = self.export(scope="all", format="json")
        self.assertEqual(status, 200, payload)
        exported = json.loads(str(payload["content"]))
        self.assertEqual(exported["memories"], [])
        self.assertEqual([s["session_id"] for s in exported["sessions"]], [SESSION_ID])


if __name__ == "__main__":
    unittest.main()
