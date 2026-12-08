"""Exercise assistant management and card confirmation against disposable Git repos."""

from __future__ import annotations

import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.assistant_fixtures import _fixture_git
from tests.assistant_memory_fixtures import make_local_assistant_dir, make_tracked_baton_git_repo
from vibebaton import web_server
from vibebaton.assistant_actions import ActionContext, propose
from vibebaton.assistant_memory import LogRecord, MemoryStore


def _construction_events(repo: Path) -> list[tuple[object, ...]]:
    db_path = repo / ".baton" / "state.sqlite"
    with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as connection:
        return connection.execute("SELECT * FROM events ORDER BY id").fetchall()


class AssistantRepoHygieneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.local = make_local_assistant_dir(self.root)

    def start_studio(self, name: str) -> web_server._CanvasHTTPServer:
        repo = make_tracked_baton_git_repo(self.root / name)
        server = self.enterContext(web_server.create_server(
            repo, port=0, credentials_path=self.local / "credentials.json",
            assistant_config_path=self.local / "assistant_config.json",
        ))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return server

    def request(
        self, server: web_server._CanvasHTTPServer, method: str, path: str, body: dict[str, object] | None = None,
    ) -> Any:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as client:
            client.request(method, f"/api/assistant/{path}", json.dumps(body) if body is not None else None, headers)
            with client.getresponse() as response:
                payload = json.load(response)
                self.assertEqual(response.status, 200, (method, path, payload))
                return payload

    def test_management_round_trip_keeps_git_and_construction_events_unchanged(self) -> None:
        server = self.start_studio("project")
        repo = server.repo_path
        server.store.log_event("fixture-run", "fixture_event")
        before_events = _construction_events(repo)
        before_git = _fixture_git(repo, "status", "--porcelain")
        self.assertIn(b"?? .baton/state.sqlite", before_git)

        store = MemoryStore(repo)
        ignore = store.directory / ".gitignore"
        memory = store.directory / "memory.json"
        self.assertFalse(store.directory.exists())
        item = self.request(server, "POST", "memory", {"content": "Write commit messages in English"})["item"]
        self.assertEqual(ignore.read_bytes(), b"*\n")
        self.assertEqual(_fixture_git(repo, "status", "--porcelain"), before_git)
        self.assertEqual(set(store.directory.iterdir()), {ignore, memory})

        item_path = f"memory/{item['id']}"
        updated = self.request(server, "PATCH", item_path, {
            "expected_updated_at": item["updated_at"], "content": "Write commit subjects in English", "tags": ["git"],
        })["item"]
        self.assertEqual(self.request(server, "GET", "memory")["items"], [updated])

        # M1 exposes log management over HTTP. Seed records through the storage API.
        session_id = "1" * 32
        records = [
            LogRecord(id="2" * 32, at="2026-12-07T08:00:00Z", role="user", text="Which language should I use?"),
            LogRecord(id="3" * 32, at="2026-12-07T08:00:01Z", role="assistant", text="Use English."),
        ]
        store.append_records(session_id, records)
        log_path = f"logs/{session_id}"
        log_file = store.directory / f"{log_path}.jsonl"
        sessions = self.request(server, "GET", "logs")
        self.assertEqual([(row["session_id"], row["message_count"]) for row in sessions], [(session_id, 2)])
        self.assertEqual(self.request(server, "GET", log_path), records)

        exported = self.request(server, "POST", "export", {"scope": "all", "format": "json", "redacted": False})
        document = json.loads(exported["content"])
        self.assertEqual(document["memories"], [updated])
        self.assertEqual(document["sessions"][0]["records"], records)
        self.assertEqual(set(store.directory.rglob("*")), {ignore, memory, log_file.parent, log_file})

        profile = {"name": "Mira", "avatar": "default", "personality": "concise_engineer"}
        self.assertEqual(self.request(server, "PUT", "profile", profile)["profile"], profile)
        self.assertEqual(self.request(server, "GET", "profile")["profile"], profile)
        self.assertEqual(json.loads(server.assistant_profile_path.read_bytes()), profile)

        batch_item = self.request(server, "POST", "memory", {"content": "Delete in a batch"})["item"]
        self.request(server, "POST", "memory", {"content": "Clear along with the store"})
        self.assertEqual(self.request(server, "DELETE", item_path), {"deleted": 1})
        self.assertEqual(self.request(server, "POST", "memory/delete", {"ids": [batch_item["id"]]}), {"deleted": 1})
        self.assertEqual(self.request(server, "POST", "memory/clear"), {"deleted": 1})
        self.assertEqual(self.request(server, "GET", "memory")["items"], [])

        self.assertEqual(self.request(server, "DELETE", f"{log_path}/{records[0]['id']}"), {"deleted": True})
        self.assertEqual(self.request(server, "GET", log_path), records[1:])
        self.assertEqual(self.request(server, "DELETE", log_path), {"deleted": True})
        self.assertEqual(self.request(server, "GET", "logs"), [])

        self.assertEqual(set(store.directory.rglob("*")), {ignore, memory, log_file.parent})
        self.assertEqual(_fixture_git(repo, "status", "--porcelain"), before_git)
        self.assertEqual(_construction_events(repo), before_events)

    def test_manual_post_and_card_confirmation_use_the_same_save_once_each(self) -> None:
        manual = self.start_studio("manual")
        confirmed = self.start_studio("confirmed")
        manual_store = MemoryStore(manual.repo_path)
        card_store = MemoryStore(confirmed.repo_path)
        before_card_events = _construction_events(confirmed.repo_path)
        params = {"content": "Write commit messages in English", "tags": ["git", "team"]}
        session = confirmed.assistant_sessions.create(mode="project")
        ctx = ActionContext(confirmed, session.session_id, "en", confirmed.workspace_generation, session.mode)

        with patch.object(web_server, "_save_memory_locked", wraps=web_server._save_memory_locked) as save:
            card = propose("save_memory", params, ctx, confirmed.card_registry, after_repo_read=False)
            save.assert_not_called()
            self.assertFalse(card_store.directory.exists())

            posted = self.request(manual, "POST", "memory", params)
            save.assert_called_once_with(manual, params)
            save.reset_mock()

            result = self.request(confirmed, "POST", f"cards/{card.card_id}/confirm")
            save.assert_called_once_with(confirmed, {**params, "source_session_id": session.session_id})

        self.assertEqual(result["status"], "executed")
        manual_item, = manual_store.list_items()
        card_item, = card_store.list_items()
        self.assertEqual(manual_item, posted["item"])
        self.assertEqual(card_item, result["receipt"]["item"])
        generated_fields = {"id", "created_at", "updated_at"}
        manual_fields, card_fields = (
            {key: value for key, value in item.items() if key not in generated_fields}
            for item in (manual_item, card_item)
        )
        # The two paths store the same content and tags; only the card knows the conversation it came from.
        self.assertEqual(manual_fields, {**params, "source_session_id": None})
        self.assertEqual(card_fields, {**params, "source_session_id": session.session_id})
        self.assertEqual(_construction_events(confirmed.repo_path), before_card_events)
