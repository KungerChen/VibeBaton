"""Desktop login codes and session boundaries for Studio remote access."""

from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from concurrent.futures import Future, ProcessPoolExecutor, wait
from contextlib import contextmanager
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, patch
from urllib.parse import urlsplit
from urllib.request import Request

from tests.test_guided_api import GuidedApiTestCase
from vibebaton import web_auth, web_server


def _without_last_seen(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_last_seen(v) for k, v in value.items() if k != "last_seen_at"}
    if isinstance(value, list):
        return [_without_last_seen(v) for v in value]
    return value


class DesktopSessionManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 1_800_000_000.0
        self.credentials = Path(tmp.name) / "credentials.json"
        self.auth_path = web_auth.resolve_remote_auth_path(self.credentials)
        self.code_path = self.credentials.resolve().with_name("desktop_login.json")
        self.mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.enterContext(patch.object(web_auth, "detect_candidate_urls", return_value=[]))

    def _issue_code(self) -> str:
        with patch.object(web_auth.time, "time", return_value=self.now):
            return web_auth.issue_desktop_code(self.credentials)

    def _pair_phone(self) -> tuple[str, dict]:
        if not self.mgr.is_enabled():
            self.mgr.update_config(enabled=True)
        pairing = self.mgr.create_pairing_code("https://baton.ts.net:7860/")
        return self.mgr.exchange_pairing_code(pairing["pairing_code"], client_ip="100.64.1.9")

    def test_legacy_session_defaults_to_remote_and_persists_on_next_save(self) -> None:
        token, _ = self._pair_phone()
        payload = json.loads(self.auth_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["sessions"][0].pop("kind"), "remote")
        self.auth_path.write_text(json.dumps(payload), encoding="utf-8")

        mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertEqual(mgr.verify_session_token(token)["kind"], "remote")
        self.assertEqual(mgr.get_config_snapshot()["sessions"][0]["kind"], "remote")
        mgr.update_config(enabled=True)
        saved = json.loads(self.auth_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["sessions"][0]["kind"], "remote")

    def test_desktop_session_persists_only_digest_and_prunes_expired_sessions(self) -> None:
        self._pair_phone()
        self.now += web_auth.SESSION_TTL_SEC
        token, meta = self.mgr.issue_desktop_session()
        self.assertTrue(meta["session_id"].startswith("dsk-"))
        self.assertEqual(meta["label"], "This computer")
        self.assertEqual(meta["kind"], "desktop")
        self.assertEqual(meta["created_at"], self.now)
        self.assertEqual(meta["expires_at"], self.now + web_auth.SESSION_TTL_SEC)
        self.assertNotIn("token_sha256", meta)

        persisted = self.auth_path.read_text(encoding="utf-8")
        self.assertNotIn(token, persisted)
        entry, = json.loads(persisted)["sessions"]
        self.assertEqual(entry["token_sha256"], hashlib.sha256(token.encode()).hexdigest())
        mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        session = mgr.verify_session_token(token)
        self.assertEqual(session["kind"], "desktop")
        self.assertNotIn("token_sha256", session)
        self.assertNotIn("current", session)
        self.assertEqual(mgr.get_config_snapshot()["sessions"], [session])
        self.now = meta["expires_at"]
        self.assertIsNone(mgr.verify_session_token(token))

    def test_expired_sessions_are_hidden_without_writing_until_next_config_save(self) -> None:
        self.mgr.issue_desktop_session()
        self.now += web_auth.SESSION_TTL_SEC
        with patch.object(web_auth, "_write_private_json", side_effect=OSError("read only")) as write:
            self.assertEqual(self.mgr.get_config_snapshot()["sessions"], [])
            write.assert_not_called()
        self.mgr.update_config(allow_remote_finalize=True)
        self.assertEqual(json.loads(self.auth_path.read_text(encoding="utf-8"))["sessions"], [])

    def test_issue_code_replaces_previous_digest_with_private_file(self) -> None:
        self.assertEqual(web_auth.resolve_desktop_code_path(self.credentials), self.code_path)
        old = self._issue_code()
        if os.name != "nt":
            self.code_path.chmod(0o644)
        self.now += 5
        code = self._issue_code()
        self.assertNotEqual(code, old)
        self.assertEqual(web_auth.DESKTOP_CODE_TTL_SEC, 120)
        self.assertEqual(json.loads(self.code_path.read_text(encoding="utf-8")), {
            "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
            "expires_at": self.now + 120,
        })
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.code_path.stat().st_mode), 0o600)
        with self.assertRaises(web_auth.InvalidDesktopCodeError):
            self.mgr.exchange_desktop_code(old, client_ip="127.0.0.1", desktop_code_path=self.code_path)
        self.assertTrue(self.code_path.exists())

    def test_exchange_cannot_delete_a_replacement_issued_by_another_process(self) -> None:
        self.now = time.time()
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as launcher:
            old = launcher.submit(web_auth.issue_desktop_code, self.credentials).result(timeout=15)
            read_text = Path.read_text
            replacements: list[Future[str]] = []

            def replace_after_read(path: Path, **kwargs: Any) -> str:
                content = read_text(path, **kwargs)
                if path == self.code_path:
                    # Give the launcher a chance to overwrite the file before unlink.
                    replacements.append(launcher.submit(web_auth.issue_desktop_code, self.credentials))
                    wait(replacements, timeout=0.75)
                return content

            with patch.object(Path, "read_text", replace_after_read):
                self.mgr.exchange_desktop_code(old, client_ip="127.0.0.1", desktop_code_path=self.code_path)
            replacement, = replacements
            fresh = replacement.result(timeout=15)
        self.mgr.exchange_desktop_code(fresh, client_ip="127.0.0.1", desktop_code_path=self.code_path)

    def test_desktop_code_is_consumed_once_even_with_remote_access_off(self) -> None:
        code = self._issue_code()
        token, meta = self.mgr.exchange_desktop_code(
            code, client_ip="127.0.0.1", desktop_code_path=self.code_path, device_label=" Workstation "
        )
        self.assertFalse(self.code_path.exists())
        self.assertEqual(meta["label"], "Workstation")
        self.assertEqual(meta["kind"], "desktop")
        self.assertEqual(self.mgr.verify_session_token(token)["session_id"], meta["session_id"])
        with self.assertRaises(web_auth.InvalidDesktopCodeError):
            self.mgr.exchange_desktop_code(code, client_ip="127.0.0.1", desktop_code_path=self.code_path)
        self.assertEqual(len(self.mgr.get_config_snapshot()["sessions"]), 1)

    def test_expired_code_is_deleted_at_deadline(self) -> None:
        code = self._issue_code()
        self.now += 120
        with self.assertRaises(web_auth.InvalidDesktopCodeError):
            self.mgr.exchange_desktop_code(code, client_ip="127.0.0.1", desktop_code_path=self.code_path)
        self.assertFalse(self.code_path.exists())
        self.assertEqual(self.mgr.get_config_snapshot()["sessions"], [])

    def test_corrupt_code_files_are_deleted(self) -> None:
        for i, content in enumerate(("{", "[]", '{"expires_at": 2000000000}')):
            with self.subTest(content=content):
                self.code_path.write_text(content, encoding="utf-8")
                with self.assertRaises(web_auth.InvalidDesktopCodeError):
                    self.mgr.exchange_desktop_code(
                        "wrong", client_ip=f"192.0.2.{i + 1}", desktop_code_path=self.code_path
                    )
                self.assertFalse(self.code_path.exists())

    def test_desktop_backoff_is_shared_with_pairing_and_resets_on_success(self) -> None:
        ip = "127.0.0.1"
        code = self._issue_code()
        for _ in range(2):
            with self.assertRaises(web_auth.InvalidDesktopCodeError):
                self.mgr.exchange_desktop_code("wrong", client_ip=ip, desktop_code_path=self.code_path)
        with self.assertRaises(web_auth.AuthRateLimitedError) as third:
            self.mgr.exchange_desktop_code("wrong", client_ip=ip, desktop_code_path=self.code_path)
        self.assertEqual(third.exception.retry_after_sec, 1)
        with self.assertRaises(web_auth.AuthRateLimitedError):
            self.mgr.exchange_desktop_code("wrong", client_ip=ip, desktop_code_path=self.code_path)
        self.now += 1
        with self.assertRaises(web_auth.AuthRateLimitedError) as fourth:
            self.mgr.exchange_pairing_code("wrong", client_ip="::ffff:127.0.0.1")
        self.assertEqual(fourth.exception.retry_after_sec, 2)
        # The back-off refuses wrong codes only; a correct desktop code still gets in.
        self.mgr.exchange_desktop_code(code, client_ip=ip, desktop_code_path=self.code_path)
        with self.assertRaises(web_auth.InvalidPairingCodeError):
            self.mgr.exchange_pairing_code("wrong", client_ip=ip)

    def test_bulk_revoke_keeps_desktops_and_invalidates_pending_pairing(self) -> None:
        desktop, _ = self.mgr.issue_desktop_session()
        phone, _ = self._pair_phone()
        pending = self.mgr.create_pairing_code("https://baton.ts.net:7860/")
        self.assertEqual(self.mgr.revoke_sessions(), 1)
        with self.assertRaises(web_auth.InvalidPairingCodeError):
            self.mgr.exchange_pairing_code(pending["pairing_code"], client_ip="100.64.1.9")
        mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertIsNone(mgr.verify_session_token(phone))
        self.assertEqual(mgr.verify_session_token(desktop)["kind"], "desktop")

    def test_failed_bulk_revoke_keeps_phone_and_pending_pairing_until_retry(self) -> None:
        phone, _ = self._pair_phone()
        self.mgr.create_pairing_code("https://baton.ts.net:7860/")
        with patch.object(web_auth, "_write_private_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.mgr.revoke_sessions()
        self.assertTrue(self.mgr.get_config_snapshot()["pairing_active"])
        self.assertIsNotNone(self.mgr.verify_session_token(phone))
        self.assertEqual(self.mgr.revoke_sessions(), 1)
        self.assertFalse(self.mgr.get_config_snapshot()["pairing_active"])

    def test_failed_logout_can_be_retried(self) -> None:
        token, _ = self._pair_phone()
        with patch.object(web_auth, "_write_private_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.mgr.revoke_session_token(token)
        self.assertTrue(self.mgr.revoke_session_token(token))
        reloaded = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertIsNone(reloaded.verify_session_token(token))

    def test_targeted_revoke_invalidates_pending_pairing_even_for_unknown_id(self) -> None:
        _, phone = self._pair_phone()
        for session_id, expected in ((phone["session_id"], 1), ("missing", 0)):
            with self.subTest(session_id=session_id):
                pending = self.mgr.create_pairing_code("https://baton.ts.net:7860/")
                self.assertEqual(self.mgr.revoke_sessions(session_id), expected)
                with self.assertRaises(web_auth.InvalidPairingCodeError):
                    self.mgr.exchange_pairing_code(pending["pairing_code"], client_ip="100.64.1.9")

    def test_targeted_revoke_can_remove_either_kind_but_protects_current(self) -> None:
        current, meta = self.mgr.issue_desktop_session()
        keep = web_auth.hash_session_token(current)
        for token, other in (self._pair_phone(), self.mgr.issue_desktop_session()):
            self.assertEqual(self.mgr.revoke_sessions(other["session_id"], keep_token_sha256=keep), 1)
            self.assertIsNone(self.mgr.verify_session_token(token))
        pending = self.mgr.create_pairing_code("https://baton.ts.net:7860/")
        with self.assertRaises(web_auth.CannotRevokeCurrentSessionError):
            self.mgr.revoke_sessions(meta["session_id"], keep_token_sha256=keep)
        self.assertIsNotNone(self.mgr.verify_session_token(current))
        self.mgr.exchange_pairing_code(pending["pairing_code"], client_ip="100.64.1.9")

    def test_unknown_token_reloads_sessions_only_when_the_file_changed(self) -> None:
        self.mgr.update_config(enabled=True)
        other = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        phone, phone_meta = self._pair_phone()
        self.mgr.revoke_sessions(phone_meta["session_id"])
        desktop, _ = self.mgr.issue_desktop_session()
        pending = self.mgr.create_pairing_code("https://baton.ts.net:7860/")
        for _ in range(2):
            with self.assertRaises(web_auth.InvalidPairingCodeError):
                self.mgr.exchange_pairing_code("wrong", client_ip="192.0.2.7")
        with patch.object(self.mgr, "_load", wraps=self.mgr._load) as load:
            self.assertIsNone(self.mgr.verify_session_token(phone))
            self.assertIsNone(self.mgr.verify_session_token("unknown"))
            load.assert_not_called()

            # The other instance never saw this instance's sessions and overwrites the file.
            other.update_config(enabled=False, allow_plaintext_lan=True)
            token, meta = other.issue_desktop_session()
            self.assertEqual(self.mgr.verify_session_token(token)["session_id"], meta["session_id"])
            load.assert_called_once()
            self.assertIsNone(self.mgr.verify_session_token(phone))
            load.assert_called_once()
        # A reload only adds sessions: flags, own sessions, counters and the pending code stay.
        self.assertTrue(self.mgr.is_enabled())
        self.assertFalse(self.mgr.allow_plaintext_lan)
        self.assertIsNotNone(self.mgr.verify_session_token(desktop))
        with self.assertRaises(web_auth.AuthRateLimitedError):
            self.mgr.exchange_pairing_code("wrong", client_ip="192.0.2.7")
        self.mgr.exchange_pairing_code(pending["pairing_code"], client_ip="100.64.1.9")

    def test_startup_waits_briefly_for_a_held_file_without_writing(self) -> None:
        self.mgr.update_config(enabled=True)
        token, meta = self.mgr.issue_desktop_session()
        read_bytes, attempts = Path.read_bytes, []

        def held_twice(path: Path) -> bytes:
            attempts.append(path)
            if len(attempts) <= 2:
                raise PermissionError(13, "The process cannot access the file")
            return read_bytes(path)

        with (patch.object(Path, "read_bytes", held_twice), patch.object(web_auth.time, "sleep") as sleep,
              patch.object(web_auth, "_write_private_json") as write):
            mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleep.call_count, 2)
        write.assert_not_called()
        self.assertTrue(mgr.is_enabled())
        self.assertEqual(mgr.session_id_for_snapshot(token), meta["session_id"])

    def test_startup_refuses_a_file_that_stays_unreadable(self) -> None:
        self.mgr.update_config(enabled=True)
        saved = self.auth_path.read_bytes()
        held = PermissionError(13, "The process cannot access the file")
        with (patch.object(Path, "read_bytes", side_effect=held), patch.object(web_auth.time, "sleep") as sleep,
              self.assertRaises(web_auth.UnreadableRemoteAuthError) as refused):
            web_auth.RemoteAuthManager(self.auth_path)
        self.assertEqual(sleep.call_count, len(web_auth._STARTUP_READ_RETRY_SEC))
        self.assertLess(sum(web_auth._STARTUP_READ_RETRY_SEC), 1)
        message = str(refused.exception)
        self.assertIn(str(self.auth_path), message)
        self.assertIn("deleting it turns remote access off and unpairs all devices", message)
        self.assertEqual(self.auth_path.read_bytes(), saved)

    def test_startup_refuses_a_malformed_file_but_skips_bad_entries(self) -> None:
        self.assertFalse(self.auth_path.exists())
        self.assertFalse(web_auth.RemoteAuthManager(self.auth_path).is_enabled())
        for content in (b"{", b"[]", b"null", b"\xff\xfe{}"):
            with self.subTest(content=content):
                self.auth_path.write_bytes(content)
                with patch.object(web_auth.time, "sleep") as sleep:
                    with self.assertRaises(web_auth.UnreadableRemoteAuthError):
                        web_auth.RemoteAuthManager(self.auth_path)
                sleep.assert_not_called()
                self.assertEqual(self.auth_path.read_bytes(), content)
        token = "kept-token"
        self.auth_path.write_text(json.dumps({"enabled": True, "sessions": [
            1, {"session_id": 2}, {"session_id": "rem-kept", "token_sha256": web_auth.hash_session_token(token),
                                   "expires_at": self.now + 60},
        ]}), encoding="utf-8")
        mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertTrue(mgr.is_enabled())
        self.assertEqual(mgr.session_id_for_snapshot(token), "rem-kept")

    def test_a_reload_of_a_malformed_file_changes_nothing(self) -> None:
        token, meta = self.mgr.issue_desktop_session()
        self.auth_path.write_bytes(b"\xff\xfe{}")
        self.assertIsNone(self.mgr.verify_session_token("unknown"))
        self.assertEqual(self.mgr.session_id_for_snapshot(token), meta["session_id"])

    def test_a_reload_that_cannot_read_the_file_is_tried_again(self) -> None:
        self.mgr.update_config(enabled=True)
        token, meta = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now).issue_desktop_session()
        with patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Access is denied")):
            self.assertIsNone(self.mgr.verify_session_token(token))
        self.assertEqual(self.mgr.verify_session_token(token)["session_id"], meta["session_id"])

    def test_files_are_saved_where_chmod_is_refused(self) -> None:
        # File systems without POSIX modes refuse chmod.
        with patch.object(web_auth.os, "chmod", side_effect=PermissionError(1, "Operation not permitted")):
            self.mgr.update_config(enabled=True)
            token, _ = self.mgr.issue_desktop_session()
            code = self._issue_code()
        mgr = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertTrue(mgr.is_enabled())
        self.assertEqual(mgr.verify_session_token(token)["kind"], "desktop")
        mgr.exchange_desktop_code(code, client_ip="127.0.0.1", desktop_code_path=self.code_path)

    def test_session_entries_with_unusable_fields_are_skipped_at_startup_and_on_reload(self) -> None:
        token, meta = self.mgr.issue_desktop_session()
        garbage = (
            {"created_at": "yesterday"}, {"created_at": [1]}, {"last_seen_at": {"a": 1}}, {"expires_at": 10 ** 400},
            {"expires_at": float("inf")}, {"expires_at": "4000000000"}, {"token_sha256": "é" * 64},
            {"token_sha256": "A" * 64}, {"token_sha256": "abc"},
        )
        saved = json.loads(self.auth_path.read_text(encoding="utf-8"))
        good, = saved["sessions"]
        bad = [{**good, "session_id": f"dsk-bad{i}", **fields} for i, fields in enumerate(garbage)]
        self.auth_path.write_text(json.dumps({**saved, "sessions": [*bad, good]}), encoding="utf-8")

        loaded = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now)
        self.assertEqual([s["session_id"] for s in loaded.get_config_snapshot()["sessions"]], [meta["session_id"]])
        self.assertIsNone(loaded.verify_session_token("unknown"))
        self.assertEqual(loaded.verify_session_token(token)["session_id"], meta["session_id"])

        # The same entries written by another instance are skipped on a reload too.
        other_token, other = web_auth.RemoteAuthManager(self.auth_path, clock=lambda: self.now).issue_desktop_session()
        saved = json.loads(self.auth_path.read_text(encoding="utf-8"))
        self.auth_path.write_text(json.dumps({**saved, "sessions": [*bad, *saved["sessions"]]}), encoding="utf-8")
        self.assertIsNone(self.mgr.verify_session_token("unknown"))
        self.assertEqual(self.mgr.verify_session_token(other_token)["session_id"], other["session_id"])
        self.assertEqual(self.mgr.verify_session_token(token)["session_id"], meta["session_id"])

    def test_redeem_waiting_for_the_code_lock_does_not_block_verification(self) -> None:
        token, _ = self.mgr.issue_desktop_session()
        code = self._issue_code()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real_lock = web_auth._desktop_code_lock

        @contextmanager
        def held_by_another_process(path: Path) -> Iterator[None]:
            entered.set()
            release.wait(10)
            with real_lock(path):
                yield

        redeemed: list[Any] = []
        verified: list[Any] = []
        with patch.object(web_auth, "_desktop_code_lock", held_by_another_process):
            redeem = threading.Thread(target=lambda: redeemed.append(self.mgr.exchange_desktop_code(
                code, client_ip="127.0.0.1", desktop_code_path=self.code_path)))
            redeem.start()
            self.assertTrue(entered.wait(5))
            verify = threading.Thread(target=lambda: verified.append(self.mgr.verify_session_token(token)))
            verify.start()
            verify.join(2)
            self.assertFalse(verify.is_alive(), "verification waited for the desktop code lock")
            release.set()
            redeem.join(5)
        self.assertIsNotNone(verified[0])
        self.assertEqual(redeemed[0][1]["kind"], "desktop")

    def test_code_lock_failure_is_not_counted_and_keeps_the_code(self) -> None:
        code = self._issue_code()

        @contextmanager
        def timed_out(path: Path) -> Iterator[None]:
            raise OSError(36, "Resource deadlock avoided")
            yield

        with patch.object(web_auth, "_desktop_code_lock", timed_out):
            for _ in range(3):
                with self.assertRaises(OSError):
                    self.mgr.exchange_desktop_code(code, client_ip="127.0.0.1", desktop_code_path=self.code_path)
        self.assertTrue(self.code_path.exists())
        for _ in range(2):
            with self.assertRaises(web_auth.InvalidDesktopCodeError):
                self.mgr.exchange_desktop_code("wrong", client_ip="127.0.0.1", desktop_code_path=self.code_path)
        self.mgr.exchange_desktop_code(code, client_ip="127.0.0.1", desktop_code_path=self.code_path)

    def test_replace_is_retried_while_another_handle_holds_the_file(self) -> None:
        self.mgr.update_config(enabled=False)
        replace, replaced = os.replace, []
        held = PermissionError(13, "Access is denied")

        def held_once(src: Any, dst: Any) -> None:
            replaced.append(src)
            if len(replaced) == 1:
                raise held
            replace(src, dst)

        with (patch.object(web_auth.os, "replace", held_once),
              patch.object(web_auth.tempfile, "mkstemp", wraps=tempfile.mkstemp) as created,
              patch.object(web_auth.time, "sleep") as sleep):
            self.mgr.update_config(enabled=True)
        self.assertEqual((len(replaced), created.call_count, sleep.call_count), (2, 1, 1))
        self.assertLess(sum(web_auth._REPLACE_RETRY_SEC), 0.5)
        self.assertTrue(web_auth.RemoteAuthManager(self.auth_path).is_enabled())
        self.assertEqual([p.name for p in self.auth_path.parent.iterdir()], [self.auth_path.name])

        with (patch.object(web_auth.os, "replace", side_effect=held), patch.object(web_auth.time, "sleep"),
              self.assertRaises(PermissionError)):
            self.mgr.update_config(enabled=False)
        self.assertTrue(self.mgr.is_enabled())
        self.assertEqual([p.name for p in self.auth_path.parent.iterdir()], [self.auth_path.name])

    def test_temp_file_cleanup_runs_only_when_the_replace_did_not_happen(self) -> None:
        unlink = Path.unlink

        def refuse(path: Path, *args: Any, **kwargs: Any) -> None:
            raise PermissionError(13, "Access is denied")

        with patch.object(Path, "unlink", refuse):
            self.mgr.update_config(enabled=True)
        self.assertTrue(web_auth.RemoteAuthManager(self.auth_path).is_enabled())
        with (patch.object(web_auth.os, "replace", side_effect=OSError(28, "No space left on device")),
              patch.object(Path, "unlink", refuse), self.assertRaises(OSError) as failed):
            self.mgr.update_config(enabled=False)
        self.assertEqual(failed.exception.errno, 28)
        self.assertTrue(self.mgr.is_enabled())
        for leftover in self.auth_path.parent.glob(".remote_auth_*.json"):
            unlink(leftover)


class DesktopSessionServerTests(GuidedApiTestCase):
    CONFIG = "/api/remote-auth/config"
    LOGIN = "/api/remote-auth/desktop-login"
    REVOKE = "/api/remote-auth/revoke"
    SESSION = "/api/remote-auth/session"

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(web_auth, "detect_candidate_urls", return_value=[]))

    def _http(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        status: int = 200,
        error: str | None = None,
    ) -> tuple[HTTPMessage, dict[str, Any]]:
        req_headers = {"Host": "127.0.0.1", **(headers or {})}
        data = None
        if body is not None:
            req_headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=data, headers=req_headers, method=method)
        actual, response_headers, payload = self._request(request)
        self.assertEqual(actual, status, payload)
        if error:
            self.assertEqual(payload["code"], error)
            self.assertNotIn("Set-Cookie", response_headers)
        return response_headers, payload

    def _raw(self, lines: list[str], body: bytes = b"") -> tuple[int, str, Any]:
        """Send a hand-written request (repeated headers, chunked bodies); return status, head and body."""
        request = "\r\n".join([*lines, "Connection: close", "", ""]).encode("latin-1") + body
        with socket.create_connection(("127.0.0.1", urlsplit(self.base).port), timeout=10) as sock:
            sock.sendall(request)
            response = b""
            while chunk := sock.recv(65536):
                response += chunk
        head, _, payload = response.partition(b"\r\n\r\n")
        try:
            parsed = json.loads(payload)
        except ValueError:
            parsed = payload
        # A request line http.server cannot parse is answered without a status line.
        status = int(head.split(b" ", 2)[1]) if head.startswith(b"HTTP/") else 0
        return status, head.decode("latin-1"), parsed

    def _desktop_headers(self, headers: HTTPMessage) -> dict[str, str]:
        cookie = headers.get("Set-Cookie", "")
        self.assertTrue(cookie.startswith(f"{web_auth.COOKIE_NAME}="))
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie)
        return {"Cookie": cookie.split(";", 1)[0]}

    def test_bind_uses_only_the_selected_credentials_directory(self) -> None:
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        default = home / ".vibebaton" / "credentials.json"
        web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(default)).update_config(enabled=True)
        with (patch.object(Path, "home", return_value=home), patch.dict(os.environ),
              patch.object(web_server, "create_server") as create, patch("sys.stderr")):
            os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
            with self.assertRaisesRegex(ValueError, "VIBEBATON_ALLOW_REMOTE"):
                web_server.VibeBatonWebServer(self.repo, host="0.0.0.0", port=0, credentials_path=self.credentials_path)
            create.assert_not_called()
            create.return_value.server_address = ("0.0.0.0", 7860)
            web_server.VibeBatonWebServer(self.repo, host="0.0.0.0", port=0)
            create.assert_called_once()

    def test_unreadable_remote_access_state_stops_the_server_before_it_binds(self) -> None:
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"
        path = web_auth.resolve_remote_auth_path(self.credentials_path)
        path.write_text('{"enabled": true, "sessions": []}', encoding="utf-8")
        read_bytes = Path.read_bytes

        def held(target: Path) -> bytes:
            if target == path:
                raise PermissionError(13, "The process cannot access the file")
            return read_bytes(target)

        with (patch.object(Path, "read_bytes", held), patch.object(web_auth, "_STARTUP_READ_RETRY_SEC", ()),
              patch.object(web_server, "_CanvasHTTPServer") as bind):
            with self.assertRaises(web_auth.UnreadableRemoteAuthError):
                self._create_server()
            # baton ui ends with the message instead of a traceback.
            with self.assertRaises(SystemExit) as stop:
                web_server.VibeBatonWebServer(self.repo, port=0, credentials_path=self.credentials_path)
        bind.assert_not_called()
        self.assertIn(str(path), str(stop.exception.code))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"enabled": true, "sessions": []}')

    def test_only_direct_desktop_cookie_grants_desktop_access_when_enabled(self) -> None:
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        self.assertTrue(config["enabled"])
        issued, = config["sessions"]
        self.assertEqual(issued["kind"], "desktop")
        self.assertIs(issued["current"], True)

        self._http("GET", "/api/runs", status=401, error="AUTH_REQUIRED")
        self._http("GET", self.CONFIG, status=403, error="LOCAL_DESKTOP_ONLY")
        _, anonymous = self._http("GET", self.SESSION)
        self.assertTrue(anonymous["transport_allowed"])
        self.assertTrue(anonymous["is_remote"])
        self.assertFalse(anonymous["authenticated"])

        _, config = self._http("GET", self.CONFIG, headers=desktop)
        current, = config["sessions"]
        self.assertEqual(current["session_id"], issued["session_id"])
        self.assertEqual(current["kind"], "desktop")
        self.assertIs(current["current"], True)
        self.assertNotIn("token_sha256", current)
        _, local = self._http("GET", self.SESSION, headers=desktop)
        self.assertFalse(local["is_remote"])

        forwarded = {**desktop, "X-Forwarded-For": "100.88.12.34"}
        self._http("GET", self.CONFIG, headers=forwarded, status=403, error="LOCAL_DESKTOP_ONLY")
        self._http("GET", "/api/runs", headers=forwarded)
        _, remote = self._http("GET", self.SESSION, headers=forwarded)
        self.assertTrue(remote["authenticated"])
        self.assertTrue(remote["is_remote"])
        _, health = self._http("GET", "/api/health", headers=forwarded)
        self.assertTrue(health["remote_auth"]["is_remote"])
        self.assertNotIn("system_animates", health)  # another device has its own setting
        for extra in ({"X-Forwarded-For": "192.168.1.44"}, {"Host": "studio.example.com"}):
            with self.subTest(extra=extra):
                self._http(
                    "GET", "/api/runs", headers={**desktop, **extra}, status=403, error="PLAINTEXT_LAN_DISABLED"
                )

        self._http("PUT", self.CONFIG, body={"enabled": False}, headers=desktop)
        self._http("GET", "/api/runs")
        _, disabled = self._http("GET", self.CONFIG)
        self.assertFalse(disabled["enabled"])
        retained, = disabled["sessions"]
        self.assertEqual(retained["session_id"], issued["session_id"])
        self.assertIs(retained["current"], False)

    def test_desktop_login_requires_direct_loopback_and_consumes_code_once(self) -> None:
        body = {"code": web_auth.issue_desktop_code(self.credentials_path), "device_label": "Laptop"}
        for enabled in (False, True):
            self.server.remote_auth.update_config(enabled=enabled)
            for headers in ({"X-Forwarded-For": "203.0.113.10"}, {"Host": "studio.example.com"}):
                with self.subTest(enabled=enabled, headers=headers):
                    self._http(
                        "POST", self.LOGIN, body=body, headers=headers, status=403, error="LOCAL_DESKTOP_ONLY"
                    )
        for invalid in ({}, {"code": 1}, {"code": " "}, {**body, "device_label": False}):
            self._http("POST", self.LOGIN, body=invalid, status=400)

        headers, login = self._http("POST", self.LOGIN, body=body)
        self.assertTrue(login["authenticated"])
        self.assertEqual(login["session"]["kind"], "desktop")
        self.assertEqual(login["session"]["label"], "Laptop")
        _, config = self._http("GET", self.CONFIG, headers=self._desktop_headers(headers))
        self.assertEqual(config["sessions"][0]["session_id"], login["session"]["session_id"])
        self._http("POST", self.LOGIN, body=body, status=401, error="INVALID_DESKTOP_CODE")

    def test_expired_and_invalid_codes_count_towards_rate_limit(self) -> None:
        with patch.object(web_auth.time, "time", return_value=0):
            expired = web_auth.issue_desktop_code(self.credentials_path)
        self._http("POST", self.LOGIN, body={"code": expired}, status=401, error="INVALID_DESKTOP_CODE")
        self._http("POST", self.LOGIN, body={"code": "wrong"}, status=401, error="INVALID_DESKTOP_CODE")
        headers, result = self._http(
            "POST", self.LOGIN, body={"code": "wrong"}, status=429, error="AUTH_RATE_LIMITED"
        )
        self.assertEqual(result["retry_after_sec"], 1)
        self.assertTrue(result["code_rejected"])
        self.assertEqual(headers["Retry-After"], "1")

    def test_unencodable_code_counts_as_wrong_and_keeps_the_valid_code(self) -> None:
        now = 1_800_000_000.0
        clock = self.enterContext(patch.object(self.server.remote_auth, "_clock", return_value=now))
        with patch.object(web_auth.time, "time", return_value=now):
            code = web_auth.issue_desktop_code(self.credentials_path)
        code_path = web_auth.resolve_desktop_code_path(self.credentials_path)
        for bad in ("\ud800", "x\udfffy"):
            self._http("POST", self.LOGIN, body={"code": bad}, status=401, error="INVALID_DESKTOP_CODE")
        _, result = self._http(
            "POST", self.LOGIN, body={"code": "\udc00"}, status=429, error="AUTH_RATE_LIMITED"
        )
        self.assertEqual(result["retry_after_sec"], 1)
        self.assertTrue(code_path.exists())
        clock.return_value = now + 1
        _, login = self._http("POST", self.LOGIN, body={"code": code})
        self.assertEqual(login["session"]["kind"], "desktop")
        self.assertFalse(code_path.exists())

    def test_correct_desktop_code_gets_in_while_relayed_failures_keep_the_back_off(self) -> None:
        # Behind a relay without forwarding headers every caller is 127.0.0.1 and shares one counter.
        clock = self.enterContext(patch.object(self.server.remote_auth, "_clock", return_value=1_800_000_000.0))
        self._http("PUT", self.CONFIG, body={"enabled": True})
        retry = 0
        for attempt in range(13):
            clock.return_value += retry
            path = (self.LOGIN, "/api/remote-auth/login")[attempt % 2]
            _, result = self._http("POST", path, body={"code": "wrong"}, status=401 if attempt < 2 else 429)
            retry = result.get("retry_after_sec", 0)
        self.assertEqual(retry, 300)
        self._http("POST", self.LOGIN, body={"code": "wrong"}, status=429, error="AUTH_RATE_LIMITED")
        with patch.object(web_auth.time, "time", return_value=clock.return_value):
            code = web_auth.issue_desktop_code(self.credentials_path)
        headers, login = self._http("POST", self.LOGIN, body={"code": code})
        self._desktop_headers(headers)
        self.assertEqual(login["session"]["kind"], "desktop")
        self._http("POST", self.LOGIN, body={"code": "wrong"}, status=401, error="INVALID_DESKTOP_CODE")

    def test_cookie_issued_by_another_instance_on_the_same_directory_is_accepted(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        self._desktop_headers(headers)
        first = self.base
        self.base = self.start_server(self._create_server())
        code = web_auth.issue_desktop_code(self.credentials_path)
        # Cookies are kept per host, so the browser now holds only the second instance's cookie.
        headers, login = self._http("POST", self.LOGIN, body={"code": code})
        desktop = self._desktop_headers(headers)
        self.base = first
        self._http("GET", "/api/runs", headers=desktop)
        _, config = self._http("GET", self.CONFIG, headers=desktop)
        self.assertEqual(
            [s["session_id"] for s in config["sessions"] if s["current"]], [login["session"]["session_id"]]
        )

    def test_stat_or_read_fault_on_a_reload_still_answers_401(self) -> None:
        self._http("PUT", self.CONFIG, body={"enabled": True})
        path = web_auth.resolve_remote_auth_path(self.credentials_path)
        nope = {"Cookie": f"{web_auth.COOKIE_NAME}=nope"}
        stat, read_bytes, denied = Path.stat, Path.read_bytes, PermissionError(13, "Access is denied")

        def bad_stat(target: Path, *args: Any, **kwargs: Any) -> os.stat_result:
            if target == path:
                raise denied
            return stat(target, *args, **kwargs)

        def bad_read(target: Path) -> bytes:
            if target == path:
                raise denied
            return read_bytes(target)

        for name, fault in (("read", patch.object(Path, "read_bytes", bad_read)),
                            ("stat", patch.object(Path, "stat", bad_stat))):
            with self.subTest(fault=name):
                # Another instance changed the file, so the unknown cookie makes the server re-read it.
                token, _ = web_auth.RemoteAuthManager(path).issue_desktop_session()
                with fault:
                    self._http("GET", "/api/runs", headers=nope, status=401, error="AUTH_REQUIRED")
                self._http("GET", "/api/runs", headers={"Cookie": f"{web_auth.COOKIE_NAME}={token}"})

    def test_chunked_body_without_length_is_refused_before_anything_runs(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)["Cookie"]
        auth = self.server.remote_auth
        phones = [
            auth.exchange_pairing_code(auth.create_pairing_code("https://studio.example.com")["pairing_code"],
                                       client_ip="100.64.1.9")
            for _ in range(2)
        ]
        auth.create_pairing_code("https://studio.example.com")
        body = json.dumps({"session_id": phones[0][1]["session_id"]}).encode("utf-8")
        status, _, result = self._raw(
            ["POST /api/remote-auth/revoke HTTP/1.1", "Host: 127.0.0.1", f"Cookie: {desktop}",
             "Content-Type: application/json", "Transfer-Encoding: chunked"],
            f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n0\r\n\r\n",
        )
        self.assertEqual((status, result["code"]), (411, "LENGTH_REQUIRED"))
        for token, _ in phones:
            self.assertIsNotNone(auth.session_id_for_snapshot(token))
        self.assertTrue(auth.get_config_snapshot()["pairing_active"])

    def test_session_cookie_is_found_in_any_of_several_cookie_headers(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        pair = self._desktop_headers(headers)["Cookie"]
        for cookies in (["theme=dark", pair], [pair, "theme=dark"], [f"{web_auth.COOKIE_NAME}=junk", pair]):
            with self.subTest(cookies=cookies):
                status, _, config = self._raw(
                    ["GET /api/remote-auth/config HTTP/1.1", "Host: 127.0.0.1", *(f"Cookie: {c}" for c in cookies)]
                )
                self.assertEqual(status, 200, config)

    def test_logout_never_revokes_a_desktop_session(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        _, pairing = self._http("POST", "/api/remote-auth/pair", headers=desktop, body={})
        phone_headers, _ = self._http("POST", "/api/remote-auth/login", body={"code": pairing["pairing_code"]})
        phone = {"Cookie": phone_headers["Set-Cookie"].split(";", 1)[0]}
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self._http("PUT", self.CONFIG, body={"enabled": enabled}, headers=desktop)
                self._http(
                    "POST", "/api/remote-auth/logout", headers=desktop, body={},
                    status=409, error="CANNOT_REVOKE_CURRENT_SESSION",
                )
                _, config = self._http("GET", self.CONFIG, headers=desktop)
                self.assertEqual(len([s for s in config["sessions"] if s["current"]]), 1)
        headers, _ = self._http("POST", "/api/remote-auth/logout", headers=phone, body={})
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertIsNone(self.server.remote_auth.session_id_for_snapshot(phone["Cookie"].split("=", 1)[1]))

    def test_desktop_cookie_from_a_non_loopback_peer_is_not_the_desktop(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        code = web_auth.issue_desktop_code(self.credentials_path)
        setup = web_server._CanvasRequestHandler.setup

        def lan_peer(handler: web_server._CanvasRequestHandler) -> None:
            setup(handler)
            handler.client_address = ("192.168.1.77", 54321)

        with patch.object(web_server._CanvasRequestHandler, "setup", lan_peer):
            _, session = self._http("GET", self.SESSION, headers=desktop)
            self.assertTrue(session["is_remote"])
            self._http("GET", "/api/runs", headers=desktop, status=403, error="PLAINTEXT_LAN_DISABLED")
            self._http("GET", self.CONFIG, headers=desktop, status=403, error="LOCAL_DESKTOP_ONLY")
            self._http("POST", self.LOGIN, headers=desktop, body={"code": code}, status=403, error="LOCAL_DESKTOP_ONLY")
        self._http("GET", self.CONFIG, headers=desktop)
        self._http("POST", self.LOGIN, body={"code": code})

    def test_each_relay_header_alone_makes_a_desktop_cookie_remote(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        code = web_auth.issue_desktop_code(self.credentials_path)
        relays = {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Host": "127.0.0.1", "Forwarded": "for=127.0.0.1",
                  "X-Real-IP": "127.0.0.1"}
        for name, value in relays.items():
            with self.subTest(header=name):
                relayed = {**desktop, name: value}
                _, session = self._http("GET", self.SESSION, headers=relayed)
                self.assertTrue(session["is_remote"])
                self._http("GET", self.CONFIG, headers=relayed, status=403, error="LOCAL_DESKTOP_ONLY")
                self._http("POST", self.LOGIN, headers=relayed, body={"code": code}, status=403,
                           error="LOCAL_DESKTOP_ONLY")
        self._http("GET", self.CONFIG, headers=desktop)

    def test_reserved_cookie_name_before_the_session_cookie_keeps_the_desktop(self) -> None:
        # Cookies are kept per host, not per port, so another app on 127.0.0.1 can add this one.
        other = "version=1"
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True}, headers={"Cookie": other})
        desktop = {"Cookie": f"{other}; {self._desktop_headers(headers)['Cookie']}"}
        issued, = config["sessions"]
        _, session = self._http("GET", self.SESSION, headers=desktop)
        self.assertTrue(session["authenticated"])
        self.assertFalse(session["is_remote"])
        _, config = self._http("GET", self.CONFIG, headers=desktop)
        self.assertEqual([s["session_id"] for s in config["sessions"] if s["current"]], [issued["session_id"]])

        code = web_auth.issue_desktop_code(self.credentials_path)
        headers, login = self._http("POST", self.LOGIN, body={"code": code}, headers=desktop)
        desktop = {"Cookie": f"{other}; {self._desktop_headers(headers)['Cookie']}"}
        current_id = login["session"]["session_id"]
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self._http("PUT", self.CONFIG, body={"enabled": enabled}, headers=desktop)
                _, config = self._http("GET", self.CONFIG, headers=desktop)
                self.assertEqual([s["session_id"] for s in config["sessions"] if s["current"]], [current_id])
                self._http(
                    "POST", self.REVOKE, headers=desktop, body={"session_id": current_id},
                    status=409, error="CANNOT_REVOKE_CURRENT_SESSION",
                )

    def test_session_cookie_is_read_whatever_the_neighbouring_cookies_are(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        pair = self._desktop_headers(headers)["Cookie"]
        name, _, token = pair.partition("=")
        neighbours = (
            "Path=/", "expires=Wed, 21 Oct 2015 07:28:00 GMT", "Domain=example.com", "Max-Age=5", "Secure",
            "HttpOnly", "SameSite=Lax", "Comment=x", "$Version=1", "junk", 'a="open', "=x", "a=b=c",
        )
        for cookie in (
            *(f"{other}; {pair}" for other in neighbours),
            f'{name}="{token}"',
            f' {name} = "{token}" ; theme=dark',
            f"{pair}; Version=1; junk",
        ):
            with self.subTest(cookie=cookie):
                _, session = self._http("GET", self.SESSION, headers={"Cookie": cookie})
                self.assertFalse(session["is_remote"])

    def test_access_log_redacts_one_time_codes_on_success_and_error(self) -> None:
        self.server.static_dir = self.repo
        (self.repo / "index.html").write_text("Studio", encoding="utf-8")
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            os.environ["VIBEBATON_ACCESS_LOG"] = "1"
            self.assertEqual(self.get("/?desktop=mock-launch-code")[0], 200)
            self.assertEqual(self.get("/?pair=MOCK-PAIR-CODE&lang=en")[0], 200)
            for variant in ("/?x=1&%64esktop=mock-encoded", "/?x=1;desktop=mock-semicolon", "/?DESKTOP=mock-upper"):
                self.assertEqual(self.get(variant)[0], 200)
            os.environ.pop("VIBEBATON_ACCESS_LOG")
            self.assertEqual(self.get("/api/missing?x=1&desktop=mock-retry-code")[0], 404)
            # A malformed request line is logged as the access line and inside the quoted error message.
            for line in ("GET /?desktop=mock-bad-version HTTP/1.1 extra",
                         "GET /?desktop=mock-bad-syntax HTTP/1.1 x HTTP/1.1"):
                self._raw([line, "Host: 127.0.0.1"])
        output = stderr.getvalue()
        self.assertIn('"GET /?desktop=REDACTED HTTP/1.1" 200', output)
        self.assertIn('"GET /?pair=REDACTED&lang=en HTTP/1.1" 200', output)
        self.assertIn('"GET /?x=1&%64esktop=REDACTED HTTP/1.1" 200', output)
        self.assertIn('"GET /?x=1;desktop=REDACTED HTTP/1.1" 200', output)
        self.assertIn('"GET /?DESKTOP=REDACTED HTTP/1.1" 200', output)
        self.assertIn('"GET /api/missing?x=1&desktop=REDACTED HTTP/1.1" 404', output)
        self.assertIn("Bad request syntax", output)
        self.assertNotIn("mock-", output.lower())

    def test_enable_snapshot_survives_expiry_during_the_only_write(self) -> None:
        auth = self.server.remote_auth
        clock = self.enterContext(patch.object(auth, "_clock", return_value=1_800_000_000.0))
        old_token, old = auth.issue_desktop_session()
        clock.return_value = old["expires_at"] - 1
        save = web_auth._write_private_json

        def expire_during_write(path: Path, payload: dict[str, Any]) -> None:
            if clock.return_value >= old["expires_at"]:
                raise OSError("second write denied")
            save(path, payload)
            clock.return_value = old["expires_at"]

        with patch.object(web_auth, "_write_private_json", side_effect=expire_during_write) as write:
            headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        write.assert_called_once()
        desktop = self._desktop_headers(headers)
        self.assertTrue(config["enabled"])
        current, = config["sessions"]
        self.assertTrue(current["current"])
        self.assertNotEqual(current["session_id"], old["session_id"])
        reloaded = web_auth.RemoteAuthManager(auth.path, clock=clock)
        self.assertTrue(reloaded.is_enabled())
        self.assertEqual(reloaded.get_config_snapshot()["sessions"][0]["session_id"], current["session_id"])
        self.assertIsNone(reloaded.verify_session_token(old_token))
        self._http("GET", self.CONFIG, headers=desktop)

    def test_disabled_revoke_snapshot_prunes_expired_sessions_in_the_only_write(self) -> None:
        auth = self.server.remote_auth
        clock = self.enterContext(patch.object(auth, "_clock", return_value=1_800_000_000.0))
        _, old = auth.issue_desktop_session()
        clock.return_value += 10
        _, target = auth.issue_desktop_session()
        clock.return_value = old["expires_at"]
        with patch.object(web_auth, "_write_private_json", wraps=web_auth._write_private_json,
                          side_effect=[DEFAULT, OSError("second write denied")]) as write:
            _, result = self._http("POST", self.REVOKE, body={"session_id": target["session_id"]})
        write.assert_called_once()
        self.assertFalse(result["enabled"])
        self.assertEqual(result["revoked"], 1)
        self.assertEqual(result["sessions"], [])
        self.assertEqual(json.loads(auth.path.read_text(encoding="utf-8"))["sessions"], [])

    def test_disabled_revoke_snapshot_marks_current_without_touching_cookie(self) -> None:
        auth = self.server.remote_auth
        clock = self.enterContext(patch.object(auth, "_clock", return_value=1_800_000_000.0))
        token, caller = auth.issue_desktop_session()
        _, target = auth.issue_desktop_session()
        clock.return_value += 120
        with patch.object(web_auth, "_write_private_json", wraps=web_auth._write_private_json,
                          side_effect=[DEFAULT, OSError("second write denied")]) as write:
            _, result = self._http("POST", self.REVOKE, body={"session_id": target["session_id"]},
                                   headers={"Cookie": f"{web_auth.COOKIE_NAME}={token}"})
        write.assert_called_once()
        self.assertEqual(result["revoked"], 1)
        current, = result["sessions"]
        self.assertTrue(current["current"])
        self.assertEqual(current["session_id"], caller["session_id"])

    def test_failed_write_when_enabling_changes_nothing_and_the_request_can_be_retried(self) -> None:
        auth = self.server.remote_auth
        auth.update_config(allow_remote_finalize=True)
        auth.issue_desktop_session("Earlier")
        path = web_auth.resolve_remote_auth_path(self.credentials_path)
        saved = path.read_bytes()
        before = auth.get_config_snapshot()
        body = {"enabled": True, "allow_plaintext_lan": True, "allow_remote_finalize": False}
        denied = PermissionError(13, "Access is denied")
        with patch.object(web_auth, "_write_private_json", side_effect=denied), patch("sys.stderr"):
            headers, _ = self._http("PUT", self.CONFIG, body=body, status=500)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(auth.get_config_snapshot(), before)

        with patch.object(web_auth, "_write_private_json", wraps=web_auth._write_private_json) as write:
            headers, config = self._http("PUT", self.CONFIG, body=body)
        self.assertEqual(write.call_count, 1)
        desktop = self._desktop_headers(headers)
        self.assertTrue(config["enabled"])
        self.assertTrue(config["allow_plaintext_lan"])
        self.assertFalse(config["allow_remote_finalize"])
        current, = [s for s in config["sessions"] if s["current"]]
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(saved["enabled"])
        self.assertCountEqual(
            [s["session_id"] for s in saved["sessions"]], [s["session_id"] for s in config["sessions"]]
        )
        self.assertEqual(len(saved["sessions"]), 2)
        _, config = self._http("GET", self.CONFIG, headers=desktop)
        self.assertEqual([s["session_id"] for s in config["sessions"] if s["current"]], [current["session_id"]])

    def test_failed_desktop_login_write_consumes_code_without_leaving_a_session(self) -> None:
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        body = {"code": web_auth.issue_desktop_code(self.credentials_path)}
        path = web_auth.resolve_remote_auth_path(self.credentials_path)
        saved = path.read_bytes()
        with patch.object(web_auth, "_write_private_json", side_effect=OSError("disk full")), patch("sys.stderr"):
            failed, _ = self._http("POST", self.LOGIN, body=body, status=500)
        self.assertNotIn("Set-Cookie", failed)
        self.assertEqual(path.read_bytes(), saved)
        self._http("POST", self.LOGIN, body=body, status=401, error="INVALID_DESKTOP_CODE")
        _, after = self._http("GET", self.CONFIG, headers=desktop)
        self.assertEqual(after["sessions"], config["sessions"])

        self._http("PUT", self.CONFIG, headers=desktop, body={"allow_remote_finalize": True})
        persisted = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(persisted["allow_remote_finalize"])
        self.assertEqual(persisted["sessions"], json.loads(saved)["sessions"])

    def test_failed_desktop_revoke_can_be_retried_and_survives_reload(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        code = web_auth.issue_desktop_code(self.credentials_path)
        other_headers, login = self._http("POST", self.LOGIN, body={"code": code})
        other = self._desktop_headers(other_headers)
        body = {"session_id": login["session"]["session_id"]}
        self._http("POST", "/api/remote-auth/pair", headers=desktop, body={})
        _, before = self._http("GET", self.CONFIG, headers=desktop)
        self.assertTrue(before["pairing_active"])
        with patch.object(web_auth, "_write_private_json", side_effect=OSError("disk full")), patch("sys.stderr"):
            self._http("POST", self.REVOKE, headers=desktop, body=body, status=500)
        _, after = self._http("GET", self.CONFIG, headers=desktop)
        self.assertEqual(after["sessions"], before["sessions"])
        self.assertTrue(after["pairing_active"])

        _, retry = self._http("POST", self.REVOKE, headers=desktop, body=body)
        self.assertEqual(retry["revoked"], 1)
        self.assertFalse(retry["pairing_active"])
        self._http("GET", self.CONFIG, headers=other, status=403, error="LOCAL_DESKTOP_ONLY")
        self.base = self.start_server(self._create_server())
        self._http("GET", self.CONFIG, headers=desktop)
        self._http("GET", self.CONFIG, headers=other, status=403, error="LOCAL_DESKTOP_ONLY")
        self._http("GET", "/api/runs", headers=other, status=401, error="AUTH_REQUIRED")

    def _fault_fixture(self, *, remote: bool) -> SimpleNamespace:
        """A fresh server whose cookies idled past the last-seen refresh, with one session already expired."""
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"
        server = self._create_server()
        self.base = self.start_server(server)
        auth = server.remote_auth
        start = 1_800_000_000.0
        clock = self.enterContext(patch.object(auth, "_clock", return_value=start - web_auth.SESSION_TTL_SEC + 30))
        expired, _ = auth.issue_desktop_session()
        clock.return_value = start
        auth.update_config(enabled=True)
        desktop, desktop_meta = auth.issue_desktop_session()
        pairing = auth.create_pairing_code("https://studio.example.com")
        phone, phone_meta = auth.exchange_pairing_code(pairing["pairing_code"], client_ip="100.64.1.9")
        with patch.object(web_auth.time, "time", return_value=start):
            desktop_code = web_auth.issue_desktop_code(self.credentials_path)
        pairing_code = auth.create_pairing_code("https://studio.example.com")["pairing_code"] if remote else ""
        if not remote:
            auth.update_config(enabled=False)
        fixture = SimpleNamespace(
            auth=auth,
            cookies={"desktop": desktop, "phone": phone, "expired": expired},
            desktop_id=desktop_meta["session_id"],
            phone_id=phone_meta["session_id"],
            pairing_code=pairing_code,
            desktop_code=desktop_code,
        )
        clock.return_value = start + 61
        return fixture

    @contextmanager
    def _disk_fault(self, mode: str) -> Iterator[None]:
        """"unwritable": every write and delete fails; "one write fails": only the first write does;
        "deletes fail": writes succeed and every delete in the credentials directory fails."""
        denied = PermissionError(13, "Access is denied")
        save, unlink, writes = web_auth._write_private_json, Path.unlink, []

        def write(path: Path, payload: dict[str, Any]) -> None:
            writes.append(path)
            if mode == "unwritable" or (mode == "one write fails" and len(writes) == 1):
                raise denied
            save(path, payload)

        def delete(path: Path, *args: Any, **kwargs: Any) -> None:
            if mode in ("unwritable", "deletes fail") and path.parent == self.credentials_path.resolve().parent:
                raise denied
            unlink(path, *args, **kwargs)

        with patch.object(web_auth, "_write_private_json", write), patch.object(Path, "unlink", delete), \
                patch("sys.stderr"):
            yield

    def _accepted_state(self, fixture: SimpleNamespace) -> list[dict[str, Any]]:
        """What the live manager and a manager freshly loaded from the same file accept and list."""
        states = []
        for auth in (fixture.auth, web_auth.RemoteAuthManager(fixture.auth.path, clock=fixture.auth._clock)):
            snapshot = {k: v for k, v in auth.get_config_snapshot().items() if not k.startswith("pairing_")}
            accepts = {name: auth.session_id_for_snapshot(token) for name, token in fixture.cookies.items()}
            states.append({**snapshot, "accepts": accepts})
        return states

    def test_disk_faults_fail_only_requests_whose_purpose_is_the_write(self) -> None:
        pair_login, logout = "/api/remote-auth/login", "/api/remote-auth/logout"
        desktop_code, pairing_code = (lambda f: {"code": f.desktop_code}), (lambda f: {"code": f.pairing_code})
        phone_id, desktop_id = (lambda f: {"session_id": f.phone_id}), (lambda f: {"session_id": f.desktop_id})
        modes = ("unwritable", "one write fails", "deletes fail")
        # Columns: name, remote access on, method, path, cookie, body, then the (first, retry) status for each
        # fault in `modes`, injected during the first request only.
        rows = [
            ("read config", True, "GET", self.CONFIG, "desktop", None, (200, 200), (200, 200), (200, 200)),
            # Once enabled, the cookie the new session replaced is no longer the desktop.
            ("enable", False, "PUT", self.CONFIG, "desktop", {"enabled": True}, (500, 200), (500, 200), (200, 403)),
            ("disable", True, "PUT", self.CONFIG, "desktop", {"enabled": False}, (500, 200), (200, 200), (200, 200)),
            ("change flags", True, "PUT", self.CONFIG, "desktop", {"allow_remote_finalize": True},
             (500, 200), (200, 200), (200, 200)),
            ("create pairing code", True, "POST", "/api/remote-auth/pair", "desktop", {},
             (200, 200), (200, 200), (200, 200)),
            ("pairing login", True, "POST", pair_login, "phone", pairing_code, (500, 200), (500, 200), (200, 401)),
            ("desktop login", True, "POST", self.LOGIN, "desktop", desktop_code, (500, 200), (500, 401), (500, 200)),
            ("wrong desktop code", True, "POST", self.LOGIN, "desktop", {"code": "wrong"},
             (401, 401), (401, 401), (401, 401)),
            ("session as desktop", True, "GET", self.SESSION, "desktop", None, (200, 200), (200, 200), (200, 200)),
            ("session as phone", True, "GET", self.SESSION, "phone", None, (200, 200), (200, 200), (200, 200)),
            ("logout as desktop", True, "POST", logout, "desktop", {}, (409, 409), (409, 409), (409, 409)),
            ("logout as phone", True, "POST", logout, "phone", {}, (500, 200), (500, 200), (200, 200)),
            ("revoke phone", True, "POST", self.REVOKE, "desktop", phone_id, (500, 200), (200, 200), (200, 200)),
            ("revoke all phones", True, "POST", self.REVOKE, "desktop", {}, (500, 200), (200, 200), (200, 200)),
            ("revoke current desktop", True, "POST", self.REVOKE, "desktop", desktop_id,
             (409, 409), (409, 409), (409, 409)),
            ("runs as desktop", True, "GET", "/api/runs", "desktop", None, (200, 200), (200, 200), (200, 200)),
            ("runs as phone", True, "GET", "/api/runs", "phone", None, (200, 200), (200, 200), (200, 200)),
            ("runs with expired cookie", True, "GET", "/api/runs", "expired", None,
             (401, 401), (401, 401), (401, 401)),
        ]
        for name, remote, method, path, cookie, body, *expected in rows:
            for mode, (first_status, retry_status) in zip(modes, expected, strict=True):
                with self.subTest(name, fault=mode):
                    fixture = self._fault_fixture(remote=remote)
                    headers = {"Host": "127.0.0.1"}
                    if cookie:
                        headers["Cookie"] = f"{web_auth.COOKIE_NAME}={fixture.cookies[cookie]}"
                    payload = body(fixture) if callable(body) else body
                    if payload is not None:
                        headers["Content-Type"] = "application/json"
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None

                    def send() -> tuple[int, HTTPMessage, Any]:
                        return self._request(Request(self.base + path, data=data, headers=headers, method=method))

                    with self._disk_fault(mode):
                        status, first_headers, first_body = send()
                    self.assertEqual(status, first_status, first_body)
                    if status == 500:
                        self.assertNotIn("Set-Cookie", first_headers)
                    live, persisted = self._accepted_state(fixture)
                    self.assertEqual(live, persisted)

                    status, _, retry_body = send()
                    self.assertEqual(status, retry_status, retry_body)
                    if method == "GET" and first_status == 200:
                        # Bookkeeping never changes an answer; only the unsaved last_seen_at may lag.
                        self.assertEqual(_without_last_seen(first_body), _without_last_seen(retry_body))
                    live, persisted = self._accepted_state(fixture)
                    self.assertEqual(live, persisted)

    def test_enabling_with_existing_desktop_cookie_issues_new_current_session(self) -> None:
        code = web_auth.issue_desktop_code(self.credentials_path)
        headers, login = self._http("POST", self.LOGIN, body={"code": code})
        desktop = self._desktop_headers(headers)
        old_token = desktop["Cookie"].split("=", 1)[1]
        with patch.object(web_auth, "_write_private_json", side_effect=PermissionError(13, "denied")), \
                patch("sys.stderr"):
            failed, _ = self._http("PUT", self.CONFIG, body={"enabled": True}, headers=desktop, status=500)
        self.assertNotIn("Set-Cookie", failed)
        self.assertEqual(self.server.remote_auth.session_id_for_snapshot(old_token), login["session"]["session_id"])
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True}, headers=desktop)
        fresh = self._desktop_headers(headers)
        self.assertNotEqual(fresh, desktop)
        # The new session replaces the one the browser presented, in the same write.
        current, = config["sessions"]
        self.assertTrue(current["current"])
        self.assertEqual(current["kind"], "desktop")
        self.assertNotEqual(current["session_id"], login["session"]["session_id"])
        self._http("GET", self.CONFIG, headers=desktop, status=403, error="LOCAL_DESKTOP_ONLY")
        _, snapshot = self._http("GET", self.CONFIG, headers=fresh)
        self.assertEqual(snapshot["sessions"], config["sessions"])

    def test_redeeming_again_from_the_same_browser_replaces_its_desktop_session(self) -> None:
        self.server.remote_auth.update_config(enabled=True)
        code = web_auth.issue_desktop_code(self.credentials_path)
        old = self._desktop_headers(self._http("POST", self.LOGIN, body={"code": code})[0])
        code = web_auth.issue_desktop_code(self.credentials_path)
        headers, login = self._http("POST", self.LOGIN, body={"code": code, "device_label": " "}, headers=old)
        new = self._desktop_headers(headers)
        self.assertEqual(login["session"]["label"], "This computer")
        _, config = self._http("GET", self.CONFIG, headers=new)
        self.assertEqual([(s["session_id"], s["current"]) for s in config["sessions"]],
                         [(login["session"]["session_id"], True)])
        self._http("GET", self.CONFIG, headers=old, status=403, error="LOCAL_DESKTOP_ONLY")

    def test_redeeming_with_a_phone_or_unknown_cookie_removes_nothing(self) -> None:
        auth = self.server.remote_auth
        auth.update_config(enabled=True)
        desktop, _ = auth.issue_desktop_session()
        phone, phone_meta = auth.exchange_pairing_code(
            auth.create_pairing_code("https://studio.example.com")["pairing_code"], client_ip="100.64.1.9"
        )
        for presented in (phone, "unknown-token"):
            with self.subTest(presented=presented[:7]):
                code = web_auth.issue_desktop_code(self.credentials_path)
                self._http("POST", self.LOGIN, body={"code": code},
                           headers={"Cookie": f"{web_auth.COOKIE_NAME}={presented}"})
        self.assertEqual(auth.session_id_for_snapshot(phone), phone_meta["session_id"])
        self.assertIsNotNone(auth.session_id_for_snapshot(desktop))
        self.assertEqual(len(auth.get_config_snapshot()["sessions"]), 4)

    def test_failed_redeem_keeps_the_presented_desktop_session(self) -> None:
        self.server.remote_auth.update_config(enabled=True)
        code = web_auth.issue_desktop_code(self.credentials_path)
        headers, first = self._http("POST", self.LOGIN, body={"code": code})
        old = self._desktop_headers(headers)
        code = web_auth.issue_desktop_code(self.credentials_path)
        with patch.object(web_auth, "_write_private_json", side_effect=PermissionError(13, "denied")), \
                patch("sys.stderr"):
            failed, _ = self._http("POST", self.LOGIN, body={"code": code}, headers=old, status=500)
        self.assertNotIn("Set-Cookie", failed)
        _, config = self._http("GET", self.CONFIG, headers=old)
        self.assertEqual([s["session_id"] for s in config["sessions"]], [first["session"]["session_id"]])
        # The code was spent by the failed attempt; a fresh one from baton open replaces the session.
        code = web_auth.issue_desktop_code(self.credentials_path)
        headers, login = self._http("POST", self.LOGIN, body={"code": code}, headers=old)
        _, config = self._http("GET", self.CONFIG, headers=self._desktop_headers(headers))
        self.assertEqual([s["session_id"] for s in config["sessions"]], [login["session"]["session_id"]])

    def test_reenable_one_second_before_expiry_restores_full_desktop_lifetime(self) -> None:
        clock = self.enterContext(patch.object(self.server.remote_auth, "_clock", return_value=1_800_000_000.0))
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        old = self._desktop_headers(headers)
        deadline = config["sessions"][0]["expires_at"]
        self._http("PUT", self.CONFIG, body={"enabled": False}, headers=old)
        clock.return_value = deadline - 1
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True}, headers=old)
        fresh = self._desktop_headers(headers)
        self.assertIn(f"Max-Age={web_auth.SESSION_TTL_SEC}", headers["Set-Cookie"])
        current, = [s for s in config["sessions"] if s["current"]]
        self.assertEqual(current["expires_at"], deadline - 1 + web_auth.SESSION_TTL_SEC)
        clock.return_value = deadline
        self._http("GET", self.CONFIG, headers=old, status=403, error="LOCAL_DESKTOP_ONLY")
        self._http("GET", self.CONFIG, headers=fresh)

    def test_repeated_enable_keeps_current_cookie_and_session(self) -> None:
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        headers, repeated = self._http("PUT", self.CONFIG, body={"enabled": True}, headers=desktop)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(repeated["sessions"], config["sessions"])

    def test_direct_caller_can_revoke_own_phone_cookie_when_disabled(self) -> None:
        headers, _ = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        _, pairing = self._http("POST", "/api/remote-auth/pair", headers=desktop, body={})
        headers, login = self._http("POST", "/api/remote-auth/login", body={"code": pairing["pairing_code"]})
        phone = {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}
        self._http("PUT", self.CONFIG, body={"enabled": False}, headers=desktop)
        _, result = self._http(
            "POST", self.REVOKE, headers=phone, body={"session_id": login["session"]["session_id"]}
        )
        self.assertEqual(result["revoked"], 1)
        remaining, = result["sessions"]
        self.assertEqual(remaining["kind"], "desktop")
        self.assertFalse(remaining["current"])

    def test_enabling_with_a_phone_cookie_issues_a_separate_desktop_session(self) -> None:
        auth = self.server.remote_auth
        auth.update_config(enabled=True)
        pairing = auth.create_pairing_code("https://studio.example.com")
        token, phone = auth.exchange_pairing_code(pairing["pairing_code"], client_ip="100.88.12.34")
        auth.update_config(enabled=False)
        mobile = {"Cookie": f"{web_auth.COOKIE_NAME}={token}"}
        headers, config = self._http("PUT", self.CONFIG, headers=mobile, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        self.assertCountEqual(
            [(s["kind"], s["current"]) for s in config["sessions"]], [("desktop", True), ("remote", False)]
        )
        self._http("GET", self.CONFIG, headers=mobile, status=403, error="LOCAL_DESKTOP_ONLY")
        _, result = self._http("POST", self.REVOKE, headers=desktop, body={"session_id": phone["session_id"]})
        self.assertEqual(result["revoked"], 1)
        self._http("GET", "/api/runs", headers=mobile, status=401, error="AUTH_REQUIRED")

    def test_revoke_preserves_current_and_bulk_only_removes_phones(self) -> None:
        headers, config = self._http("PUT", self.CONFIG, body={"enabled": True})
        desktop = self._desktop_headers(headers)
        current_id = config["sessions"][0]["session_id"]
        code = web_auth.issue_desktop_code(self.credentials_path)
        other_headers, login = self._http("POST", self.LOGIN, body={"code": code})
        other = self._desktop_headers(other_headers)
        other_id = login["session"]["session_id"]
        _, pairing = self._http("POST", "/api/remote-auth/pair", headers=desktop, body={})
        phone_headers, _ = self._http("POST", "/api/remote-auth/login", body={"code": pairing["pairing_code"]})
        phone = {"Cookie": phone_headers["Set-Cookie"].split(";", 1)[0]}
        self._http("GET", "/api/runs", headers=phone)
        self._http("GET", self.CONFIG, headers=phone, status=403, error="LOCAL_DESKTOP_ONLY")
        _, config = self._http("GET", self.CONFIG, headers=desktop)
        self.assertCountEqual(
            [(s["kind"], s["current"]) for s in config["sessions"]],
            [("desktop", True), ("desktop", False), ("remote", False)],
        )

        self._http(
            "POST", self.REVOKE, headers=desktop, body={"session_id": current_id},
            status=409, error="CANNOT_REVOKE_CURRENT_SESSION",
        )
        _, bulk = self._http("POST", self.REVOKE, headers=desktop, body={})
        self.assertEqual(bulk["revoked"], 1)
        self.assertEqual(
            {s["session_id"]: s["current"] for s in bulk["sessions"]}, {current_id: True, other_id: False}
        )
        self._http("GET", "/api/runs", headers=phone, status=401, error="AUTH_REQUIRED")
        self._http("GET", self.CONFIG, headers=other)
        _, single = self._http("POST", self.REVOKE, headers=desktop, body={"session_id": other_id})
        self.assertEqual(single["revoked"], 1)
        remaining, = single["sessions"]
        self.assertEqual(remaining["session_id"], current_id)
        self.assertIs(remaining["current"], True)
        self._http("GET", "/api/runs", headers=other, status=401, error="AUTH_REQUIRED")

    def test_server_loads_legacy_cookie_as_remote_even_on_loopback(self) -> None:
        path = web_auth.resolve_remote_auth_path(self.credentials_path)
        token = "legacy-mobile-token"
        path.write_text(json.dumps({
            "enabled": True,
            "sessions": [{
                "session_id": "rem-legacy",
                "token_sha256": web_auth.hash_session_token(token),
                "expires_at": 4_000_000_000,
            }],
        }), encoding="utf-8")
        self.base = self.start_server(self._create_server())
        headers = {"Cookie": f"{web_auth.COOKIE_NAME}={token}"}
        self._http("GET", "/api/runs", headers=headers)
        self._http("GET", self.CONFIG, headers=headers, status=403, error="LOCAL_DESKTOP_ONLY")
        _, session = self._http("GET", self.SESSION, headers=headers)
        self.assertTrue(session["is_remote"])
        self.assertEqual(session["session"]["kind"], "remote")
