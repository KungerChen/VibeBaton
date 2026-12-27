"""Golden examples for isolated assistant memory, logs and persona storage."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from tests.assistant_fixtures import _fixture_git
from tests.assistant_memory_fixtures import (
    make_local_assistant_dir, make_tracked_baton_git_repo, make_workspace_with_memory,
)
from vibebaton import cli, web_assistant_memory, web_server
from vibebaton.assistant_actions import ActionContext, propose, refresh_card
from vibebaton.assistant_memory import (
    InvalidId, InvalidMemory, LogRecord, MemoryChanged, MemoryFull, MemoryStore, _timestamp, count_skipped,
    select_for_injection, used_chars,
)
from vibebaton.assistant_profile import (
    BUILTIN_AVATARS, DEFAULT_PROFILE, PERSONALITY_PRESETS, AssistantProfile, default_profile_path, load_profile,
    profile_path_available, save_profile, validate_profile,
)
from vibebaton.credentials import save_credentials


SESSION_ID = "1" * 32
OTHER_SESSION_ID = "2" * 32
STARTED_AT = "2026-12-07T08:00:00.000000Z"
ENDED_AT = "2026-12-07T08:01:00.000000Z"


class MemoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = MemoryStore(self.root / "project")
        self.memory_path = self.store.directory / "memory.json"
        self.log_path = self.store.directory / "logs" / f"{SESSION_ID}.jsonl"

    def test_golden_repository_round_trip_uses_ignored_files_only(self) -> None:
        repo = make_tracked_baton_git_repo(self.store.repo_root)
        self.assertEqual(_fixture_git(repo, "ls-files", ".baton"), b".baton/baton.toml\n")
        before = _fixture_git(repo, "status", "--porcelain")

        item = self.store.add_item("提交信息用英文", ["git"], SESSION_ID)
        records = [
            LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="你好\n请记住这条约定。"),
            LogRecord(id="b" * 32, at=ENDED_AT, role="assistant", text="已收到。"),
        ]
        self.store.append_records(SESSION_ID, records)

        self.assertRegex(item["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(item["created_at"], item["updated_at"])
        self.assertEqual(item["source_session_id"], SESSION_ID)
        self.assertEqual((self.store.directory / ".gitignore").read_bytes(), b"*\n")
        self.assertEqual(json.loads(self.memory_path.read_bytes()), {"schema_version": 1, "items": [item]})
        self.assertEqual([json.loads(line) for line in self.log_path.read_bytes().splitlines()], records)
        self.assertEqual(MemoryStore(repo).list_items(), [item])
        self.assertEqual(MemoryStore(repo).read_session(SESSION_ID), records)
        self.assertEqual(_fixture_git(repo, "status", "--porcelain"), before)
        self.assertEqual(
            {path for path in self.store.directory.rglob("*") if path.is_file()},
            {self.store.directory / ".gitignore", self.memory_path, self.log_path},
        )

    def test_missing_reads_and_no_op_deletes_are_read_only_and_projects_are_isolated(self) -> None:
        self.assertEqual(self.store.list_items(), [])
        self.assertEqual(self.store.used_chars(), 0)
        self.assertEqual(self.store.list_sessions(), [])
        self.assertEqual(self.store.read_session(SESSION_ID), [])
        self.assertEqual(self.store.delete_items([SESSION_ID]), 0)
        self.assertEqual(self.store.clear(), 0)
        self.assertFalse(self.store.delete_session(SESSION_ID))
        self.assertFalse(self.store.delete_record(SESSION_ID, OTHER_SESSION_ID))
        self.store.append_records(SESSION_ID, [])
        self.assertFalse(self.store.directory.exists())

        a = make_workspace_with_memory(self.root / "a", "workspace-A")
        b = make_workspace_with_memory(self.root / "b", "workspace-B")
        self.assertEqual([item["content"] for item in MemoryStore(a).list_items()], ["workspace-A"])
        self.assertEqual([item["content"] for item in MemoryStore(b).list_items()], ["workspace-B"])
        self.assertIsNot(MemoryStore(a)._lock, MemoryStore(b)._lock)

    def test_updates_check_revision_and_only_change_requested_fields(self) -> None:
        first = self.store.add_item("Remember this", ["project"], SESSION_ID)
        second = self.store.add_item("Another item")
        updated = self.store.update_item(first["id"], content="New wording", expected_updated_at=first["updated_at"])
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertGreater(updated["updated_at"], first["updated_at"])
        self.assertEqual(updated, {**first, "content": "New wording", "updated_at": updated["updated_at"]})
        before = self.memory_path.read_bytes()

        with self.assertRaises(MemoryChanged):
            self.store.update_item(first["id"], tags=[], expected_updated_at=first["updated_at"])
        self.assertEqual(self.memory_path.read_bytes(), before)
        self.assertIsNone(self.store.update_item("f" * 32, tags=[], expected_updated_at=first["updated_at"]))

        self.assertEqual(self.store.delete_items([first["id"], first["id"], "f" * 32]), 1)
        self.assertEqual(self.store.list_items(), [second])
        self.assertEqual(self.store.clear(), 1)
        self.assertEqual(json.loads(self.memory_path.read_bytes()), {"schema_version": 1, "items": []})

    def test_timestamp_normalizes_naive_malformed_and_offset_values(self) -> None:
        naive_past = _timestamp(after="2026-01-01T00:00:00")
        self.assertTrue(naive_past.endswith("Z"))
        self.assertEqual(_timestamp(after="2099-01-01T00:00:00"), "2099-01-01T00:00:00.000001Z")

        malformed = _timestamp(after="not-a-date")
        self.assertTrue(malformed.endswith("Z"))

        offset = _timestamp(after="2099-01-01T00:00:00+02:00")
        self.assertEqual(offset, "2098-12-31T22:00:00.000001Z")

        for raw_ts in ("2026-01-01T00:00:00", "not-a-date", "2099-01-01T00:00:00+02:00"):
            with self.subTest(raw_ts=raw_ts):
                item = self.store.add_item("seed")
                payload = json.loads(self.memory_path.read_bytes())
                payload["items"][-1]["updated_at"] = raw_ts
                self.memory_path.write_text(json.dumps(payload), encoding="utf-8")
                updated = self.store.update_item(item["id"], content="updated", expected_updated_at=raw_ts)
                self.assertIsNotNone(updated)
                assert updated is not None
                self.assertTrue(updated["updated_at"].endswith("Z"))
                self.assertNotEqual(updated["updated_at"], raw_ts)
                if raw_ts == "2099-01-01T00:00:00+02:00":
                    self.assertEqual(updated["updated_at"], "2098-12-31T22:00:00.000001Z")

    def test_content_and_tag_bounds_are_measured_in_code_points(self) -> None:
        tags = ["字" * 32] * 8
        valid = self.store.add_item("🤖" * 2_000, tags)
        self.assertEqual(len(valid["content"]), 2_000)
        self.assertIsNone(valid["source_session_id"])
        self.assertEqual(valid["tags"], tags)
        before = self.memory_path.read_bytes()
        for content, invalid_tags in (("", []), ("字" * 2_001, []), ("ok", ["tag"] * 9), ("ok", ["字" * 33]),
                                      ("ok", "tag"), ("ok", [1]), ("\ud800", []), ("ok", ["\udfff"])):
            with self.subTest(content_length=len(content), tags=invalid_tags), self.assertRaises(InvalidMemory):
                self.store.add_item(content, invalid_tags)
        with self.assertRaises(InvalidMemory):
            self.store.update_item(valid["id"], tags=["字" * 33], expected_updated_at=valid["updated_at"])
        self.assertEqual(self.memory_path.read_bytes(), before)

    def test_capacity_rejects_item_501_and_an_item_can_be_added_after_deletion(self) -> None:
        ids = [self.store.add_item(f"Item {number}")["id"] for number in range(500)]
        self.assertEqual(len(set(ids)), 500)
        before = self.memory_path.read_bytes()
        with self.assertRaises(MemoryFull):
            self.store.add_item("Item 501")
        self.assertEqual(self.memory_path.read_bytes(), before)
        self.assertEqual(self.store.delete_items(ids[:1]), 1)
        self.store.add_item("Replacement")
        self.assertEqual(len(self.store.list_items()), 500)

    def test_injection_skips_an_oversized_item_and_continues_with_the_next_one(self) -> None:
        oldest = {**self.store.add_item("好"), "updated_at": STARTED_AT}
        oversized = {**self.store.add_item("不能放入"), "updated_at": "2026-12-07T08:00:30.000000Z"}
        newest = {**self.store.add_item("a🤖"), "updated_at": ENDED_AT}
        items = [oversized, oldest, newest]
        self.assertEqual(select_for_injection(items, 3), [newest, oldest])
        self.assertEqual(used_chars(items), 7)
        self.assertEqual(self.store.used_chars(), 7)
        self.assertEqual(count_skipped(items, 3), 1)
        self.assertEqual(select_for_injection(items, 0), [])
        self.assertEqual(count_skipped(items, 0), 3)

    def test_invalid_ids_are_rejected_before_any_mutation(self) -> None:
        item = self.store.add_item("Retain this")
        record = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="Retain this too")
        self.store.append_records(SESSION_ID, [record])
        previous_memory = self.memory_path.read_bytes()
        previous_log = self.log_path.read_bytes()
        for invalid in ("../outside", "a/b", "a" * 31, "a" * 33, "A" * 32, "a" * 32 + "\n", "g" * 32):
            operations = (
                lambda: self.store.read_session(invalid),
                lambda: self.store.append_records(invalid, []),
                lambda: self.store.delete_session(invalid),
                lambda: self.store.delete_record(invalid, record["id"]),
                lambda: self.store.delete_record(SESSION_ID, invalid),
                lambda: self.store.append_records(SESSION_ID, [record, {**record, "id": invalid}]),
                lambda: self.store.add_item("Ignore this", source_session_id=invalid),
                lambda: self.store.update_item(invalid, expected_updated_at=item["updated_at"], tags=[]),
                lambda: self.store.delete_items([item["id"], invalid]),
            )
            for number, operation in enumerate(operations):
                with self.subTest(invalid=invalid, operation=number), self.assertRaises(InvalidId):
                    operation()
        self.assertEqual(self.memory_path.read_bytes(), previous_memory)
        self.assertEqual(self.log_path.read_bytes(), previous_log)

    def test_log_listing_summarizes_records_and_ignores_unrelated_names(self) -> None:
        user = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="字" * 81)
        card = LogRecord(id="b" * 32, at=ENDED_AT, role="card", card={"action": "save_memory", "status": "pending"})
        boundary = LogRecord(id="c" * 32, at=ENDED_AT, role="boundary", code="no_changes")
        link = LogRecord(id="d" * 32, at=ENDED_AT, role="navigate", route="#/build")
        self.store.append_records(SESSION_ID, [user, card])
        self.store.append_records(SESSION_ID, [boundary, link])
        self.store.append_records(OTHER_SESSION_ID, [user])
        for name in ("invalid.jsonl", f"{'A' * 32}.jsonl", f"{'3' * 32}.tmp"):
            (self.log_path.parent / name).write_bytes(b"This file is ignored.\n")

        self.assertEqual(self.store.read_session(SESSION_ID), [user, card, boundary, link])
        self.assertEqual(self.store.list_sessions(), [
            {"session_id": SESSION_ID, "started_at": STARTED_AT, "updated_at": ENDED_AT,
             "message_count": 4, "preview": "字" * 80},
            {"session_id": OTHER_SESSION_ID, "started_at": STARTED_AT, "updated_at": STARTED_AT,
             "message_count": 1, "preview": "字" * 80},
        ])
        self.assertTrue(self.store.delete_record(SESSION_ID, user["id"]))
        self.assertFalse(self.store.delete_record(SESSION_ID, user["id"]))
        self.assertEqual(self.store.read_session(SESSION_ID), [card, boundary, link])
        self.assertEqual(self.store.list_sessions()[0]["preview"], "")
        self.assertTrue(self.store.delete_record(OTHER_SESSION_ID, user["id"]))
        self.assertEqual(len(self.store.list_sessions()), 1)
        self.assertTrue(self.store.delete_session(SESSION_ID))
        self.assertEqual(self.store.list_sessions(), [])

    def test_memory_and_log_mutations_replace_complete_files_and_clean_up_on_failure(self) -> None:
        self.store.add_item("First item")
        user = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="First line\nSecond line")
        response = LogRecord(id="b" * 32, at=ENDED_AT, role="assistant", text="Answer")
        self.store.append_records(SESSION_ID, [user])
        old_files = {path: path.read_bytes() for path in (self.memory_path, self.log_path)}
        real_replace = os.replace
        replaced = []

        def check_replace(temporary: Path, destination: Path) -> None:
            self.assertEqual(temporary.parent, destination.parent)
            self.assertNotEqual(temporary, destination)
            self.assertEqual(destination.read_bytes(), old_files[destination])
            if destination == self.memory_path:
                self.assertEqual(len(json.loads(temporary.read_bytes())["items"]), 2)
            else:
                self.assertEqual([json.loads(line) for line in temporary.read_bytes().splitlines()], [user, response])
            real_replace(temporary, destination)
            replaced.append(destination)

        with patch.object(os, "replace", side_effect=check_replace):
            self.store.add_item("Second item")
            self.store.append_records(SESSION_ID, [response])
        self.assertEqual(replaced, [self.memory_path, self.log_path])
        current = {path: path.read_bytes() for path in old_files}
        with patch.object(os, "replace", side_effect=PermissionError("Fixture replace failed")):
            with self.assertRaises(PermissionError):
                self.store.add_item("Third item")
            with self.assertRaises(PermissionError):
                self.store.delete_record(SESSION_ID, response["id"])
        self.assertEqual({path: path.read_bytes() for path in old_files}, current)
        self.assertEqual(set(self.store.directory.iterdir()), {
            self.store.directory / ".gitignore", self.memory_path, self.log_path.parent,
        })
        self.assertEqual(list(self.log_path.parent.iterdir()), [self.log_path])

    def test_two_instances_keep_concurrent_add_delete_and_append_operations_consistent(self) -> None:
        seed = self.store.add_item("initial memory")
        alias = MemoryStore(self.store.directory.parent / "..")
        self.assertIs(alias._lock, self.store._lock)
        start = threading.Barrier(3, timeout=5)
        stop = threading.Event()

        def mutate(store: MemoryStore, label: str) -> tuple[set[str], LogRecord]:
            start.wait()
            ids = [store.add_item(f"{label}-{number}")["id"] for number in range(20)]
            self.assertEqual(store.delete_items(ids[:5]), 5)
            record = LogRecord(id=uuid4().hex, at=STARTED_AT, role="user", text=label)
            store.append_records(SESSION_ID, [record])
            return set(ids[5:]), record

        def read_disk() -> int:
            start.wait()
            reads = 0
            while not stop.is_set():
                try:
                    raw = self.memory_path.read_bytes()
                except PermissionError:
                    if os.name != "nt":
                        raise
                    # The ordinary Windows file reader may contend with a rename.
                else:
                    self.assertEqual(json.loads(raw)["schema_version"], 1)
                    reads += 1
                stop.wait(0.001)
            return reads

        with ThreadPoolExecutor(max_workers=3) as pool:
            left = pool.submit(mutate, self.store, "left")
            right = pool.submit(mutate, alias, "right")
            reader = pool.submit(read_disk)
            try:
                left_ids, left_record = left.result(timeout=20)
                right_ids, right_record = right.result(timeout=20)
            finally:
                stop.set()
            self.assertGreater(reader.result(timeout=10), 0)

        self.assertEqual({item["id"] for item in self.store.list_items()}, left_ids | right_ids | {seed["id"]})
        self.assertCountEqual(self.store.read_session(SESSION_ID), [left_record, right_record])

    def test_corrupt_log_lines_and_files_are_isolated_from_healthy_sessions(self) -> None:
        first = LogRecord(id="a" * 32, at=STARTED_AT, role="user", text="First healthy line")
        second = LogRecord(id="b" * 32, at=ENDED_AT, role="assistant", text="Second healthy line")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_bytes(
            b"\n   \n"
            + (json.dumps(first) + "\n").encode("utf-8")
            + b'{"id": "truncated\n'
            + b'{"id": "not-a-valid-id", "at": "2026-12-07T08:00:30Z", "role": "user"}\n'
            + b"\xff\xfecorrupt-utf8\n"
            + (json.dumps(second) + "\n").encode("utf-8")
        )
        broken_log = self.log_path.parent / f"{OTHER_SESSION_ID}.jsonl"
        broken_log.write_bytes(b"\xff\xfe{not valid json\n")

        self.assertEqual(self.store.read_session(SESSION_ID), [first, second])
        self.assertEqual(self.store.read_session(OTHER_SESSION_ID), [])
        self.assertEqual(self.store.list_sessions(), [{
            "session_id": SESSION_ID,
            "started_at": STARTED_AT,
            "updated_at": ENDED_AT,
            "message_count": 2,
            "preview": "First healthy line",
        }])

    def test_clear_and_add_item_recover_from_corrupt_memory_json(self) -> None:
        self.store.directory.mkdir(parents=True, exist_ok=True)
        for raw in (b'{"schema_version": 1, "items": [', b"\xff\xfe", b'{"schema_version": 99, "items": "bad"}'):
            with self.subTest(action="clear", raw=raw):
                self.memory_path.write_bytes(raw)
                self.assertEqual(self.store.clear(), 0)
                self.assertEqual(json.loads(self.memory_path.read_bytes()), {"schema_version": 1, "items": []})
                self.assertEqual(self.store.list_items(), [])
            with self.subTest(action="add_item", raw=raw):
                self.memory_path.write_bytes(raw)
                item = self.store.add_item("Recovered preference")
                self.assertEqual(self.store.list_items(), [item])


class AssistantProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.local = self.root / "local"
        self.config_path = self.local / "assistant_config.json"
        self.profile_path = default_profile_path(self.config_path)

    def test_profile_falls_back_on_missing_corrupt_or_out_of_bounds_data_without_writing(self) -> None:
        self.assertEqual(load_profile(self.profile_path, "en"), DEFAULT_PROFILE("en"))
        self.assertEqual(load_profile(self.profile_path, "zh"), DEFAULT_PROFILE("zh"))
        self.assertEqual(DEFAULT_PROFILE("zh").name, "助手")
        self.assertEqual(DEFAULT_PROFILE("en").name, "Assistant")
        self.assertFalse(self.local.exists())
        self.local.mkdir()
        for bad in (b"{", b"\xff", b"[]", b'{"name":"x"}',
                    json.dumps({**DEFAULT_PROFILE().to_dict(), "personality": "x" * 301}).encode()):
            with self.subTest(raw=bad):
                self.profile_path.write_bytes(bad)
                self.assertEqual(load_profile(self.profile_path, "zh"), DEFAULT_PROFILE("zh"))
                self.assertEqual(self.profile_path.read_bytes(), bad)

    def test_profile_accepts_builtins_badges_and_bounded_custom_text(self) -> None:
        for avatar in BUILTIN_AVATARS:
            for personality in PERSONALITY_PRESETS:
                self.assertEqual(
                    validate_profile({"name": " Mira ", "avatar": avatar, "personality": personality}),
                    AssistantProfile("Mira", avatar, personality),
                )
        badges = [{"kind": "initials", "value": "鲸鲸"}]
        emoji_badges = ("🦉", "👩🏽‍💻", "🇨🇳", "1️⃣", "🏳️‍🌈", "🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f")
        badges += [{"kind": "emoji", "value": emoji} for emoji in emoji_badges]
        for badge in badges:
            with self.subTest(badge=badge):
                profile = validate_profile({"name": "字" * 24, "avatar": badge, "personality": "温" * 300})
                self.assertEqual(profile.avatar, badge)
                self.assertEqual(profile.personality, "温" * 300)

    def test_profile_rejects_invalid_names_avatar_values_and_personalities(self) -> None:
        valid = DEFAULT_PROFILE().to_dict()
        cases = {
            "name": ("", " " * 4, "a" * 25, "\nName", "Name\t", "Name\u202e", "Name\u2028"),
            "avatar": ("unknown", {"kind": "initials", "value": "ABC"}, {"kind": "initials", "value": "A\0"},
                       {"kind": "emoji", "value": "❄️🧊"}, {"kind": "emoji", "value": "a\u200db"},
                       {"kind": "emoji", "value": "Ⓐ\u200dⒷ"}, {"kind": "emoji", "value": "🇨🇳🇯"},
                       {"kind": "emoji", "value": ""}),
            "personality": ("", "x" * 301, "calm\0", "calm\u2029", "Do not use ``` fences"),
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    validate_profile({**valid, field: value})

    def test_save_replaces_the_local_profile_and_preserves_the_old_file_on_failure(self) -> None:
        default = DEFAULT_PROFILE()
        custom = AssistantProfile("鲸鲸", {"kind": "emoji", "value": "👩🏽‍💻"}, "warm_companion")
        save_profile(self.profile_path, default)
        previous = self.profile_path.read_bytes()
        real_replace = os.replace

        def check_replace(temporary: Path, destination: Path) -> None:
            self.assertEqual(destination, self.profile_path)
            self.assertEqual(temporary.parent, destination.parent)
            self.assertEqual(destination.read_bytes(), previous)
            self.assertEqual(json.loads(temporary.read_bytes()), custom.to_dict())
            real_replace(temporary, destination)

        with patch.object(os, "replace", side_effect=check_replace) as replace:
            save_profile(self.profile_path, custom)
        replace.assert_called_once()
        with patch.object(os, "replace", side_effect=PermissionError("Fixture replace failed")):
            with self.assertRaises(PermissionError):
                save_profile(self.profile_path, default)
        self.assertEqual(load_profile(self.profile_path, "en"), custom)
        self.assertEqual(list(self.local.iterdir()), [self.profile_path])

    def test_profile_path_is_distinct_from_local_settings_and_outside_the_workspace(self) -> None:
        workspace = self.root / "project"
        credentials = self.local / "credentials.json"
        usage = self.local / "assistant_usage.jsonl"
        self.assertEqual(self.profile_path, self.local / "assistant_profile.json")
        self.assertTrue(profile_path_available(self.profile_path, self.config_path, credentials, usage, workspace))
        for path in (self.config_path, credentials, usage, workspace, workspace / "profile.json",
                     self.local / ".." / "project" / "profile.json"):
            with self.subTest(path=path):
                self.assertFalse(profile_path_available(path, self.config_path, credentials, usage, workspace))
        self.assertFalse(self.local.exists())


class AssistantMemoryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = make_tracked_baton_git_repo(self.root / "project")
        self.local = make_local_assistant_dir(self.root)
        self.credentials = self.local / "credentials.json"
        self.config = self.local / "assistant_config.json"
        self.server = self.enterContext(web_server.create_server(
            self.repo, port=0, credentials_path=self.credentials, assistant_config_path=self.config,
        ))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)) as client:
            client.request(method, "/api/assistant/" + path, json.dumps(body) if body is not None else None, headers)
            with client.getresponse() as response:
                return response.status, json.load(response)

    def test_post_checks_workspace_and_uses_the_shared_save_under_config_lock(self) -> None:
        body = {"content": "Use English for commit messages", "tags": ["git"],
                "expected_workspace": {"path": str(self.repo), "generation": 1}}
        real_save = web_server._save_memory_locked

        def save_while_locked(
            server: web_server._CanvasHTTPServer, submitted: dict[str, object],
        ) -> tuple[int, dict[str, object]]:
            self.assertIs(server, self.server)
            self.assertTrue(server.config_lock.locked())
            return real_save(server, submitted)

        with patch.object(web_server, "_save_memory_locked", side_effect=save_while_locked) as save:
            status, payload = self.request("POST", "memory", {
                **body, "expected_workspace": {"path": str(self.repo), "generation": 2},
            })
            self.assertEqual((status, payload["code"]), (409, "WORKSPACE_CHANGED"))
            save.assert_not_called()
            self.assertFalse(MemoryStore(self.repo).directory.exists())
            status, payload = self.request("POST", "memory", body)
        self.assertEqual(status, 200, payload)
        save.assert_called_once_with(self.server, body)
        self.assertEqual(MemoryStore(self.repo).list_items(), [payload["item"]])

    def test_post_rejects_token_formats_and_configured_literals_before_storage(self) -> None:
        literal = "fixture-only-credential-without-a-token-prefix"
        save_credentials({"VIBEBATON_ASSISTANT_API_KEY": literal}, self.credentials)
        for secret in ("sk-fixture-only-123456789", literal):
            with self.subTest(kind="literal" if secret == literal else "token"):
                status, payload = self.request("POST", "memory", {"content": f"Remember {secret}"})
                self.assertEqual((status, payload["code"]), (400, "SECRET_DETECTED"))
                self.assertNotIn(secret, json.dumps(payload))
        self.assertFalse(MemoryStore(self.repo).directory.exists())

    def test_malformed_memory_items_and_deep_json_log_records(self) -> None:
        store = MemoryStore(self.repo)
        store.directory.mkdir(parents=True, exist_ok=True)
        (store.directory / "memory.json").write_text(
            json.dumps({"schema_version": 1, "items": ["not-a-dict", {"id": "a", "content": 123}]}),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            store.list_items()
        self.assertEqual(store.list_items(skip_invalid=True), [])

        logs_dir = store.directory / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        valid_record = {"id": OTHER_SESSION_ID, "at": "2026-12-07T08:00:00Z", "role": "user", "text": "hello"}
        deep_line = "[" * 2_000 + "]" * 2_000
        (logs_dir / f"{SESSION_ID}.jsonl").write_text(
            f"{deep_line}\n{json.dumps(valid_record)}\n", encoding="utf-8",
        )
        self.assertEqual(store.read_session(SESSION_ID), [valid_record])

    def test_log_delete_query_arguments_and_default_profile_path(self) -> None:
        identity = {"path": str(self.repo), "generation": 1}
        query = urlencode({"expected_workspace": json.dumps(identity)})
        with patch.object(web_assistant_memory, "delete_log_record", wraps=web_assistant_memory.delete_log_record) as call:
            self.assertEqual(
                self.request("DELETE", f"logs/{SESSION_ID}/{OTHER_SESSION_ID}?{query}"),
                (200, {"deleted": False}),
            )
        call.assert_called_once_with(self.server, SESSION_ID, OTHER_SESSION_ID, (str(self.repo), 1))
        self.assertEqual(self.server.assistant_profile_path, default_profile_path(self.config))
        self.assertEqual(list(self.local.iterdir()), [])

    def test_cli_passes_the_injected_profile_path_to_the_server(self) -> None:
        injected = self.local / "custom_profile.json"
        with patch.object(web_server.VibeBatonWebServer, "serve_forever", autospec=True) as serve:
            self.assertEqual(cli.main([
                "ui", "--repo", str(self.repo), "--port", "0", "--no-open", "--assistant-profile-path", str(injected),
            ]), 0)
        serve.assert_called_once()
        self.assertEqual(serve.call_args.args[0].server.assistant_profile_path, injected)
        self.assertFalse(injected.exists())

    def test_card_captures_session_mode_and_can_resolve_its_workspace_on_refresh(self) -> None:
        registry, sessions = self.server.card_registry, self.server.assistant_sessions
        self.assertEqual(sessions.create().mode, "project")
        session = sessions.create(mode="temporary")
        ctx = ActionContext(self.server, session.session_id, "en", 1, session.mode)
        original = propose("set_budget_profile", {"profile": "eco"}, ctx, registry, after_repo_read=True)
        status, event = refresh_card(self.server, registry, sessions, original.card_id, local_desktop=True)
        self.assertEqual(status, 200, event)
        fresh = registry.get(event["card_id"])
        assert fresh is not None
        for card in (original, fresh):
            self.assertEqual(card.session_mode, "temporary")
            self.assertEqual(MemoryStore(card.workspace_path).repo_root, self.repo)


if __name__ == "__main__":
    unittest.main()
