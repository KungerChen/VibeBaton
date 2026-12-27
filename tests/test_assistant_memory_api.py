"""Loopback HTTP coverage for assistant memory, logs and workspace guards."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from tests.assistant_memory_fixtures import make_local_assistant_dir, make_tracked_baton_git_repo
from vibebaton import web_assistant_memory, web_server
from vibebaton.assistant_memory import LogRecord, MemoryStore

SESSION_ID = "1" * 32
OTHER_SESSION_ID = "2" * 32
STARTED_AT = "2026-12-07T08:00:00.000000Z"
LATER_AT = "2026-12-07T08:01:00.000000Z"


class AssistantMemoryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a = make_tracked_baton_git_repo(self.root / "A")
        self.repo_b = make_tracked_baton_git_repo(self.root / "B")
        self.local = make_local_assistant_dir(self.root)
        self.credentials = self.local / "credentials.json"
        self.config = self.local / "assistant_config.json"
        self.server = self.enterContext(web_server.create_server(
            self.repo_a, port=0, credentials_path=self.credentials, assistant_config_path=self.config,
        ))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, object]:
        return self.send(method, "/api/assistant/" + path, body)

    def send(self, method: str, target: str, body: dict[str, object] | None = None) -> tuple[int, object]:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)) as client:
            client.request(method, target, json.dumps(body) if body is not None else None, headers)
            with client.getresponse() as response:
                return response.status, json.load(response)

    def select_workspace(self, repo: Path) -> dict[str, object]:
        status, payload = self.send("POST", "/api/workspace/select", {"path": str(repo)})
        self.assertEqual(status, 200, payload)
        assert isinstance(payload, dict)
        return payload

    def memory(self) -> dict[str, object]:
        status, payload = self.request("GET", "memory")
        self.assertEqual(status, 200, payload)
        assert isinstance(payload, dict)
        return payload

    def logs(self) -> list[dict[str, object]]:
        status, payload = self.request("GET", "logs")
        self.assertEqual(status, 200, payload)
        assert isinstance(payload, list)
        return payload

    def log(self, session_id: str) -> list[dict[str, object]]:
        status, payload = self.request("GET", f"logs/{session_id}")
        self.assertEqual(status, 200, payload)
        assert isinstance(payload, list)
        return payload

    def append_log(self, repo: Path, session_id: str, text: str, at: str = STARTED_AT) -> LogRecord:
        record = LogRecord(id=uuid4().hex, at=at, role="user", text=text)
        MemoryStore(repo).append_records(session_id, [record])
        return record

    @staticmethod
    def bound(path: str, workspace: dict[str, object]) -> str:
        return f"{path}?{urlencode({'expected_workspace': json.dumps(workspace)})}"

    def test_empty_reads_do_not_create_storage(self) -> None:
        status, listing = self.request("GET", "memory")
        self.assertEqual(status, 200, listing)
        assert isinstance(listing, dict)
        self.assertEqual(listing["items"], [])
        self.assertEqual(listing["used_chars"], 0)
        self.assertEqual(listing["limit_chars"], 3_000)
        self.assertEqual(listing["skipped_count"], 0)
        self.assertEqual(listing["workspace"], {"path": str(self.repo_a), "generation": 1})
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.log("e" * 32), [])
        self.assertFalse(MemoryStore(self.repo_a).directory.exists())

    def test_memory_listing_reports_limit_usage_and_skipped_items(self) -> None:
        self.config.write_text(json.dumps({"advanced": {"memory_inject_chars": 3}}), encoding="utf-8")
        store = MemoryStore(self.repo_a)
        for content in ("ab", "cdef", "g"):
            store.add_item(content)

        listing = self.memory()
        self.assertEqual(listing["limit_chars"], 3)
        self.assertEqual(listing["used_chars"], 7)
        self.assertEqual(listing["skipped_count"], 1)
        self.assertEqual([item["content"] for item in listing["items"]], ["ab", "cdef", "g"])
        self.assertEqual(listing["workspace"], {"path": str(self.repo_a), "generation": 1})
        self.assertEqual(json.loads((store.directory / "memory.json").read_bytes())["items"], listing["items"])

    def test_memory_crud_batch_delete_and_clear(self) -> None:
        created: list[dict[str, object]] = []
        for number in range(3):
            status, payload = self.request("POST", "memory", {"content": f"Memory {number}", "tags": ["tag", str(number)]})
            self.assertEqual(status, 200, payload)
            assert isinstance(payload, dict) and isinstance(payload["item"], dict)
            self.assertEqual(payload["item"]["content"], f"Memory {number}")
            created.append(payload["item"])
        first, second, third = created

        status, updated = self.request("PATCH", f"memory/{first['id']}", {
            "content": "Memory 0 edited", "tags": ["edited"], "expected_updated_at": first["updated_at"],
        })
        self.assertEqual(status, 200, updated)
        assert isinstance(updated, dict) and isinstance(updated["item"], dict)
        self.assertEqual(updated["item"]["content"], "Memory 0 edited")
        self.assertEqual(updated["item"]["tags"], ["edited"])
        self.assertGreater(updated["item"]["updated_at"], first["updated_at"])
        self.assertEqual([item["id"] for item in self.memory()["items"]], [first["id"], second["id"], third["id"]])

        status, deleted = self.request("DELETE", f"memory/{second['id']}")
        self.assertEqual((status, deleted), (200, {"deleted": 1}))
        self.assertEqual([item["id"] for item in self.memory()["items"]], [first["id"], third["id"]])

        status, deleted = self.request("POST", "memory/delete", {
            "ids": [first["id"], first["id"], third["id"], "f" * 32],
        })
        self.assertEqual((status, deleted), (200, {"deleted": 2}))
        self.assertEqual(self.memory()["items"], [])

        for content in ("Keep", "Remove"):
            self.assertEqual(self.request("POST", "memory", {"content": content})[0], 200)
        status, cleared = self.request("POST", "memory/clear", {})
        self.assertEqual((status, cleared), (200, {"deleted": 2}))
        self.assertEqual(self.memory()["items"], [])

    def test_patch_rejects_stale_revisions_and_explicit_nulls_without_writing(self) -> None:
        store = MemoryStore(self.repo_a)
        item = store.add_item("Original")
        memory_path = store.directory / "memory.json"
        status, patched = self.request("PATCH", f"memory/{item['id']}", {
            "content": "Edited", "expected_updated_at": item["updated_at"],
        })
        self.assertEqual(status, 200, patched)
        assert isinstance(patched, dict) and isinstance(patched["item"], dict)
        current = patched["item"]
        before = memory_path.read_bytes()

        status, conflict = self.request("PATCH", f"memory/{item['id']}", {
            "tags": [], "expected_updated_at": item["updated_at"],
        })
        self.assertEqual(status, 409, conflict)
        assert isinstance(conflict, dict)
        self.assertEqual(conflict["code"], "MEMORY_CHANGED")
        self.assertEqual(memory_path.read_bytes(), before)

        for body in ({"content": None}, {"tags": None}):
            with self.subTest(body=body):
                status, rejected = self.request("PATCH", f"memory/{item['id']}", {
                    **body, "expected_updated_at": current["updated_at"],
                })
                self.assertEqual(status, 400, rejected)
                assert isinstance(rejected, dict)
                self.assertEqual(rejected["code"], "INVALID_MEMORY")
                self.assertEqual(memory_path.read_bytes(), before)

        for body in ({"content": "字" * 2_001}, {"tags": ["tag"] * 9}, {"tags": ["字" * 33]}):
            with self.subTest(body=body):
                status, rejected = self.request("PATCH", f"memory/{item['id']}", {
                    **body, "expected_updated_at": current["updated_at"],
                })
                self.assertEqual(status, 400, rejected)
                assert isinstance(rejected, dict)
                self.assertEqual(rejected["code"], "INVALID_MEMORY")
                self.assertEqual(memory_path.read_bytes(), before)

        status, rejected = self.request("PATCH", f"memory/{item['id']}", {"content": "No token"})
        self.assertEqual(status, 400, rejected)
        self.assertEqual(memory_path.read_bytes(), before)

        status, missing = self.request("PATCH", f"memory/{'0' * 32}", {
            "content": "Absent", "expected_updated_at": current["updated_at"],
        })
        self.assertEqual((status, missing), (404, {"error": "Memory item not found"}))
        self.assertEqual(self.memory()["items"][0]["content"], "Edited")

    def test_post_rejects_invalid_content_capacity_and_suspected_secrets(self) -> None:
        invalid_bodies = (
            {"content": ""},
            {"content": "x" * 2_001},
            {"content": "ok", "tags": ["tag"] * 9},
            {"content": "ok", "tags": ["字" * 33]},
            {"content": "ok", "tags": "tag"},
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                status, payload = self.request("POST", "memory", body)
                self.assertEqual(status, 400, payload)
                assert isinstance(payload, dict)
                self.assertEqual(payload["code"], "INVALID_MEMORY")

        status, secret = self.request("POST", "memory", {"content": "Remember sk-fixture-only-123456789"})
        self.assertEqual(status, 400, secret)
        assert isinstance(secret, dict)
        self.assertEqual(secret["code"], "SECRET_DETECTED")
        self.assertNotIn("sk-fixture-only-123456789", json.dumps(secret))

    def test_patch_rejects_suspected_secrets_without_modifying_item(self) -> None:
        status, created = self.request("POST", "memory", {"content": "Prefer pytest for unit tests"})
        self.assertEqual(status, 200, created)
        assert isinstance(created, dict) and isinstance(created["item"], dict)
        item = created["item"]

        status, secret = self.request("PATCH", f"memory/{item['id']}", {
            "content": "Token sk-fixture-only-123456789",
            "expected_updated_at": item["updated_at"],
        })
        self.assertEqual(status, 400, secret)
        assert isinstance(secret, dict)
        self.assertEqual(secret["code"], "SECRET_DETECTED")
        self.assertNotIn("sk-fixture-only-123456789", json.dumps(secret))
        self.assertEqual(MemoryStore(self.repo_a).list_items()[0]["content"], "Prefer pytest for unit tests")

    def test_post_rejects_capacity_overflow(self) -> None:

        store = MemoryStore(self.repo_a)
        self.assertFalse(store.directory.exists())
        store.directory.mkdir(parents=True)
        items = [
            {
                "id": f"{number:032x}", "created_at": STARTED_AT, "updated_at": STARTED_AT,
                "content": f"Item {number}", "tags": [], "source_session_id": None,
            }
            for number in range(500)
        ]
        memory_path = store.directory / "memory.json"
        memory_path.write_text(json.dumps({"schema_version": 1, "items": items}), encoding="utf-8")
        before = memory_path.read_bytes()
        status, full = self.request("POST", "memory", {"content": "Item 501"})
        self.assertEqual(status, 409, full)
        assert isinstance(full, dict)
        self.assertEqual(full["code"], "MEMORY_FULL")
        self.assertEqual(memory_path.read_bytes(), before)
        self.assertEqual(len(store.list_items()), 500)

    def test_concurrent_posts_and_deletes_keep_memory_json_valid(self) -> None:
        store = MemoryStore(self.repo_a)
        memory_path = store.directory / "memory.json"
        start = threading.Barrier(3, timeout=10)
        stop = threading.Event()

        def mutate(label: str) -> tuple[set[str], set[str]]:
            start.wait()
            ids = []
            for number in range(20):
                status, payload = self.request("POST", "memory", {"content": f"{label}-{number}"})
                self.assertEqual(status, 200, payload)
                assert isinstance(payload, dict) and isinstance(payload["item"], dict)
                ids.append(payload["item"]["id"])
            for item_id in ids[:5]:
                status, payload = self.request("DELETE", f"memory/{item_id}")
                self.assertEqual((status, payload), (200, {"deleted": 1}))
            return set(ids), set(ids[:5])

        def read_loop() -> int:
            start.wait()
            reads = 0
            while not stop.is_set():
                try:
                    raw = memory_path.read_bytes()
                except FileNotFoundError:
                    pass
                except PermissionError:
                    if os.name != "nt":
                        raise
                    # A Windows reader can race the atomic replacement of the destination.
                else:
                    self.assertEqual(json.loads(raw)["schema_version"], 1)
                    reads += 1
                stop.wait(0.001)
            return reads

        with ThreadPoolExecutor(max_workers=3) as pool:
            left = pool.submit(mutate, "left")
            right = pool.submit(mutate, "right")
            reader = pool.submit(read_loop)
            try:
                left_ids, left_deleted = left.result(timeout=60)
                right_ids, right_deleted = right.result(timeout=60)
            finally:
                stop.set()
            reads = reader.result(timeout=10)

        self.assertGreater(reads, 0)
        expected = (left_ids | right_ids) - (left_deleted | right_deleted)
        self.assertEqual(len(expected), 30)
        self.assertEqual({item["id"] for item in store.list_items()}, expected)

    def test_switching_workspaces_changes_the_memory_and_log_lists(self) -> None:
        MemoryStore(self.repo_a).add_item("workspace-A")
        MemoryStore(self.repo_b).add_item("workspace-B")
        self.append_log(self.repo_a, SESSION_ID, "A session")
        self.append_log(self.repo_b, OTHER_SESSION_ID, "B session")

        listing = self.memory()
        self.assertEqual([item["content"] for item in listing["items"]], ["workspace-A"])
        self.assertEqual(listing["workspace"], {"path": str(self.repo_a), "generation": 1})
        self.assertEqual([session["session_id"] for session in self.logs()], [SESSION_ID])

        selected = self.select_workspace(self.repo_b)
        self.assertEqual(selected["path"], str(self.repo_b))
        listing = self.memory()
        self.assertEqual([item["content"] for item in listing["items"]], ["workspace-B"])
        self.assertEqual(listing["workspace"], {"path": str(self.repo_b), "generation": 2})
        self.assertEqual([session["session_id"] for session in self.logs()], [OTHER_SESSION_ID])

        selected = self.select_workspace(self.repo_a)
        self.assertEqual(selected["generation"], 3)
        listing = self.memory()
        self.assertEqual([item["content"] for item in listing["items"]], ["workspace-A"])
        self.assertEqual(listing["workspace"], {"path": str(self.repo_a), "generation": 3})
        self.assertEqual([session["session_id"] for session in self.logs()], [SESSION_ID])

    def test_stale_workspace_guards_leave_memory_and_logs_unchanged(self) -> None:
        store = MemoryStore(self.repo_a)
        item = store.add_item("Guarded")
        record = self.append_log(self.repo_a, SESSION_ID, "Keep this")
        memory_path = store.directory / "memory.json"
        log_path = store.directory / "logs" / f"{SESSION_ID}.jsonl"
        before_memory, before_log = memory_path.read_bytes(), log_path.read_bytes()

        for expected in ({"path": str(self.repo_a), "generation": 2}, {"path": str(self.repo_b), "generation": 1}):
            with self.subTest(expected=expected):
                for method, path in (
                    ("GET", "memory"), ("GET", "logs"),
                    ("DELETE", f"memory/{item['id']}"), ("DELETE", f"logs/{SESSION_ID}"),
                    ("DELETE", f"logs/{SESSION_ID}/{record['id']}"),
                ):
                    status, payload = self.request(method, self.bound(path, expected))
                    self.assertEqual(status, 409, payload)
                    assert isinstance(payload, dict)
                    self.assertEqual(payload["code"], "WORKSPACE_CHANGED")
                for method, path, body in (
                    ("PATCH", f"memory/{item['id']}", {
                        "content": "Changed", "expected_updated_at": item["updated_at"],
                        "expected_workspace": expected,
                    }),
                    ("POST", "memory/delete", {"ids": [item["id"]], "expected_workspace": expected}),
                    ("POST", "memory/clear", {"expected_workspace": expected}),
                    ("POST", "memory", {"content": "Changed", "expected_workspace": expected}),
                ):
                    status, payload = self.request(method, path, body)
                    self.assertEqual(status, 409, payload)
                    assert isinstance(payload, dict)
                    self.assertEqual(payload["code"], "WORKSPACE_CHANGED")

        self.assertEqual(memory_path.read_bytes(), before_memory)
        self.assertEqual(log_path.read_bytes(), before_log)
        current = {"path": str(self.repo_a), "generation": 1}
        status, listing = self.request("GET", self.bound("memory", current))
        self.assertEqual(status, 200, listing)
        status, deleted = self.request("POST", "memory/delete", {"ids": [], "expected_workspace": current})
        self.assertEqual((status, deleted), (200, {"deleted": 0}))

    def test_log_listing_preview_order_and_deletes(self) -> None:
        store = MemoryStore(self.repo_a)
        older = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="字" * 81)
        reply = LogRecord(id="b" * 32, at=LATER_AT, role="assistant", text="Answer")
        newer = LogRecord(id="c" * 32, at="2026-12-07T08:02:00.000000Z", role="user", text="Newer question")
        store.append_records(SESSION_ID, [older, reply])
        store.append_records(OTHER_SESSION_ID, [newer])
        logs_dir = store.directory / "logs"
        for name in ("invalid.jsonl", f"{'A' * 32}.jsonl", f"{'3' * 32}.tmp", "notes.txt"):
            (logs_dir / name).write_text("ignored\n", encoding="utf-8")

        self.assertEqual(self.logs(), [
            {"session_id": OTHER_SESSION_ID, "started_at": newer["at"], "updated_at": newer["at"],
             "message_count": 1, "preview": "Newer question"},
            {"session_id": SESSION_ID, "started_at": STARTED_AT, "updated_at": LATER_AT,
             "message_count": 2, "preview": "字" * 80},
        ])
        self.assertEqual(self.log(SESSION_ID), [older, reply])

        status, payload = self.request("DELETE", f"logs/{SESSION_ID}/{older['id']}")
        self.assertEqual((status, payload), (200, {"deleted": True}))
        status, payload = self.request("DELETE", f"logs/{SESSION_ID}/{older['id']}")
        self.assertEqual((status, payload), (200, {"deleted": False}))
        self.assertEqual(self.log(SESSION_ID), [reply])
        status, payload = self.request("DELETE", f"logs/{SESSION_ID}/{reply['id']}")
        self.assertEqual((status, payload), (200, {"deleted": True}))
        self.assertEqual(self.log(SESSION_ID), [])
        self.assertNotIn(SESSION_ID, [session["session_id"] for session in self.logs()])
        self.assertEqual(self.request("DELETE", f"logs/{SESSION_ID}"), (200, {"deleted": False}))
        self.assertEqual(self.request("DELETE", f"logs/{OTHER_SESSION_ID}"), (200, {"deleted": True}))
        self.assertEqual(self.logs(), [])

    def test_log_session_ids_reject_traversal_and_malformed_values(self) -> None:
        record = self.append_log(self.repo_a, SESSION_ID, "Safe")
        for invalid in ("..", "a" * 31, "a" * 33, "A" * 32, "g" * 32):
            with self.subTest(invalid=invalid):
                status, payload = self.request("GET", f"logs/{invalid}")
                self.assertEqual(status, 400, payload)
                assert isinstance(payload, dict)
                self.assertEqual(payload["code"], "INVALID_SESSION_ID")
                status, payload = self.request("DELETE", f"logs/{invalid}")
                self.assertEqual(status, 400, payload)
                assert isinstance(payload, dict)
                self.assertEqual(payload["code"], "INVALID_SESSION_ID")

        status, payload = self.request("DELETE", f"logs/{SESSION_ID}/..")
        self.assertEqual(status, 400, payload)
        assert isinstance(payload, dict)
        self.assertEqual(payload["code"], "INVALID_ID")
        for encoded in ("logs/a%2Fb", "logs/..%2F.."):
            with self.subTest(encoded=encoded):
                status, payload = self.request("DELETE", encoded)
                self.assertEqual(status, 400, payload)
                assert isinstance(payload, dict)
                self.assertEqual(payload["code"], "INVALID_SESSION_ID")

        # unquote() runs before route matching, so an encoded slash in a
        # single-segment ID can only yield 404 from the router. The two-segment
        # DELETE forms above still reach the handler; slash-containing IDs are
        # covered directly below.
        for invalid in ("../outside", "a/b", "a\\b", "a" * 33, "a" * 32 + "\n"):
            with self.subTest(invalid=invalid):
                status, payload = web_assistant_memory.get_log(self.server, invalid)
                self.assertEqual((status, payload.get("code")), (400, "INVALID_SESSION_ID"))
                status, payload = web_assistant_memory.delete_log(self.server, invalid)
                self.assertEqual((status, payload.get("code")), (400, "INVALID_SESSION_ID"))
                status, payload = web_assistant_memory.delete_log_record(self.server, invalid, record["id"])
                self.assertEqual((status, payload.get("code")), (400, "INVALID_SESSION_ID"))
        self.assertFalse((self.root / "outside.jsonl").exists())
        self.assertEqual(len(MemoryStore(self.repo_a).read_session(SESSION_ID)), 1)

    def test_memory_item_ids_are_validated_before_any_mutation(self) -> None:
        store = MemoryStore(self.repo_a)
        item = store.add_item("Retain")
        memory_path = store.directory / "memory.json"
        before = memory_path.read_bytes()
        for invalid in ("..", "f" * 31, "f" * 33, "F" * 32, "g" * 32):
            with self.subTest(invalid=invalid):
                status, payload = self.request("DELETE", f"memory/{invalid}")
                self.assertEqual(status, 400, payload)
                assert isinstance(payload, dict)
                self.assertEqual(payload["code"], "INVALID_ID")
        status, payload = self.request("PATCH", f"memory/{'g' * 32}", {
            "content": "Nope", "expected_updated_at": item["updated_at"],
        })
        self.assertEqual(status, 400, payload)
        assert isinstance(payload, dict)
        self.assertEqual(payload["code"], "INVALID_ID")
        status, payload = self.request("POST", "memory/delete", {"ids": [item["id"], "g" * 32]})
        self.assertEqual(status, 400, payload)
        assert isinstance(payload, dict)
        self.assertEqual(payload["code"], "INVALID_ID")
        self.assertEqual(memory_path.read_bytes(), before)
        status, payload = web_assistant_memory.delete_memory(self.server, "../outside")
        self.assertEqual((status, payload.get("code")), (400, "INVALID_ID"))

    def test_memory_listing_takes_config_lock_before_the_repository_lock(self) -> None:
        MemoryStore(self.repo_a).add_item("Visible")
        observed: list[tuple[bool, bool]] = []
        real_read_items = MemoryStore._read_items

        def observe(store: MemoryStore):
            observed.append((self.server.config_lock.locked(), store._lock.locked()))
            return real_read_items(store)

        with patch.object(MemoryStore, "_read_items", new=observe):
            status, listing = self.request("GET", "memory")
        self.assertEqual(status, 200, listing)
        self.assertEqual(observed, [(True, True)])

    def test_corrupt_files_allow_log_listing_memory_clear_and_save_recovery(self) -> None:
        store = MemoryStore(self.repo_a)
        healthy = self.append_log(self.repo_a, SESSION_ID, "Healthy session")
        log_path = store.directory / "logs" / f"{SESSION_ID}.jsonl"
        log_path.write_bytes(log_path.read_bytes() + b"\n" + b'{"truncated":\n')
        (store.directory / "logs" / f"{OTHER_SESSION_ID}.jsonl").write_bytes(b"\xff\xfe{bad\n")

        self.assertEqual([entry["session_id"] for entry in self.logs()], [SESSION_ID])
        self.assertEqual(self.log(SESSION_ID), [healthy])

        memory_path = store.directory / "memory.json"
        memory_path.write_bytes(b'{"schema_version": 1, "items": [')
        status, cleared = self.request("POST", "memory/clear", {})
        self.assertEqual((status, cleared), (200, {"deleted": 0}))
        self.assertEqual(self.memory()["items"], [])

        memory_path.write_bytes(b"\xff\xfecorrupt")
        status, saved = self.request("POST", "memory", {"content": "Recovered via API"})
        self.assertEqual(status, 200, saved)
        assert isinstance(saved, dict) and isinstance(saved["item"], dict)
        self.assertEqual([item["content"] for item in self.memory()["items"]], ["Recovered via API"])


if __name__ == "__main__":
    unittest.main()
