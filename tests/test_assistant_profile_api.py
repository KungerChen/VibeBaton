"""Golden examples of the local assistant persona HTTP contract."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from tests.assistant_memory_fixtures import make_local_assistant_dir, make_tracked_baton_git_repo
from vibebaton import assistant_config, web_server
from vibebaton.assistant_profile import DEFAULT_PROFILE, _comparable_path, profile_path_available


class AssistantProfileApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = make_tracked_baton_git_repo(self.root / "project")
        self.local = make_local_assistant_dir(self.root)
        self.credentials = self.local / "credentials.json"
        self.config = self.local / "assistant_config.json"
        self.profile = self.local / "assistant_profile.json"
        self.server = self.serve(self.profile)

    def serve(
        self, profile_path: Path, config_path: Path | None = None,
    ) -> web_server._CanvasHTTPServer:
        server = self.enterContext(web_server.create_server(
            self.repo, port=0, credentials_path=self.credentials,
            assistant_config_path=self.config if config_path is None else config_path,
            assistant_profile_path=profile_path,
        ))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return server

    def request(
        self, method: str, path: str = "profile", body: dict[str, object] | None = None,
        server: web_server._CanvasHTTPServer | None = None,
    ) -> tuple[int, dict[str, object]]:
        target = self.server if server is None else server
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with closing(http.client.HTTPConnection("127.0.0.1", target.server_port, timeout=10)) as client:
            client.request(method, "/api/assistant/" + path,
                           json.dumps(body) if body is not None else None, headers)
            with client.getresponse() as response:
                return response.status, json.load(response)

    def test_round_trip_writes_atomically_and_reports_the_local_scope(self) -> None:
        status, payload = self.request("GET")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {
            "profile": DEFAULT_PROFILE("en").to_dict(), "path_available": True, "scope": "local",
        })
        self.assertFalse(self.profile.exists())

        chosen = {"name": " 鲸鲸 ", "avatar": {"kind": "emoji", "value": "🦉"}, "personality": "warm_companion"}
        expected = {"name": "鲸鲸", "avatar": {"kind": "emoji", "value": "🦉"}, "personality": "warm_companion"}
        status, payload = self.request("PUT", body={"profile": chosen})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload, {"profile": expected, "path_available": True, "scope": "local"})
        self.assertEqual(json.loads(self.profile.read_text(encoding="utf-8")), expected)

        previous = self.profile.read_bytes()
        updated = {**expected, "personality": "patient_mentor"}
        real_replace = os.replace

        def check_and_replace(temporary: Path, destination: Path) -> None:
            self.assertEqual(destination, self.profile)
            self.assertEqual(temporary.parent, destination.parent)
            self.assertNotEqual(temporary, destination)
            self.assertEqual(destination.read_bytes(), previous)
            self.assertEqual(json.loads(temporary.read_text(encoding="utf-8")), updated)
            real_replace(temporary, destination)

        with patch.object(assistant_config.os, "replace", side_effect=check_and_replace) as replace:
            status, payload = self.request("PUT", body=updated)
        replace.assert_called_once()
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.request("GET"), (200, {
            "profile": updated, "path_available": True, "scope": "local",
        }))
        self.assertEqual([path.name for path in self.local.iterdir()], [self.profile.name])

    def test_the_persona_and_personalization_pages_do_not_erase_each_other(self) -> None:
        persona = {"name": "Mira", "avatar": "default", "personality": "terse_operator", "traits": {"emoji": "less", "detail": "default"}}
        about = {"call_me": "Lin", "about_me": "Backend developer", "instructions": "Answer in Chinese.\nShow commands first."}
        self.assertEqual(self.request("PUT", body={**persona, **about})[0], 200)
        status, payload = self.request("PUT", body={**persona, "personality": "candid_partner"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["profile"], {**persona, **about, "personality": "candid_partner", "traits": {"emoji": "less"}})
        status, payload = self.request("PUT", body={**persona, "instructions": ""})
        self.assertNotIn("instructions", payload["profile"])
        for bad in ({"traits": {"mood": "more"}}, {"traits": {"emoji": "max"}}, {"call_me": "a\nb"}, {"instructions": "x" * 2001}):
            with self.subTest(bad=bad):
                self.assertEqual(self.request("PUT", body={**persona, **bad})[0], 400)

    def test_each_out_of_bounds_field_is_rejected_without_writing(self) -> None:
        valid = {"name": "Mira", "avatar": "default", "personality": "concise_engineer"}
        cases = {
            "name": ("", " " * 4, "x" * 25, "bad\nname"),
            "avatar": ("unknown", {"kind": "initials", "value": "ABC"}, {"kind": "emoji", "value": "❄️🧊"}),
            "personality": ("", "x" * 301, "Do not use ``` fences"),
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    status, payload = self.request("PUT", body={**valid, field: value})
                    self.assertEqual((status, payload["code"]), (400, "VALIDATION"))
                    self.assertFalse(self.profile.exists())
        status, payload = self.request("PUT", body={"profile": {**valid, "name": ""}})
        self.assertEqual((status, payload["code"]), (400, "VALIDATION"))
        self.assertFalse(self.profile.exists())

    def test_get_falls_back_to_the_localized_default_for_corrupt_files(self) -> None:
        out_of_bounds = (
            {**DEFAULT_PROFILE("en").to_dict(), "name": "x" * 25},
            {**DEFAULT_PROFILE("en").to_dict(), "personality": "x" * 301},
        )
        for raw in (b"{", b"\xff", b"[]", json.dumps({"name": "x"}).encode(),
                    *(json.dumps(profile).encode() for profile in out_of_bounds)):
            with self.subTest(raw=raw):
                self.profile.write_bytes(raw)
                status, payload = self.request("GET", "profile?lang=zh")
                self.assertEqual(status, 200)
                self.assertEqual(payload["profile"], DEFAULT_PROFILE("zh").to_dict())
                self.assertTrue(payload["path_available"])
                self.assertEqual(self.profile.read_bytes(), raw)

    def test_get_never_creates_files_beside_the_configuration(self) -> None:
        assistant_config.save(assistant_config.AssistantConfig(), self.config)
        status, payload = self.request("GET")
        self.assertEqual(status, 200)
        self.assertTrue(payload["path_available"])
        self.assertEqual(list(self.local.iterdir()), [self.config])

    def test_put_returns_409_for_workspace_or_shared_local_paths(self) -> None:
        valid = {"name": "Mira", "avatar": "robot", "personality": "rigorous_architect"}
        blocked = {
            "workspace": self.repo / "assistant_profile.json",
            "configuration": self.config,
            "credentials": self.credentials,
            "usage ledger": self.local / "assistant_usage.jsonl",
        }
        for label, path in blocked.items():
            with self.subTest(path=label):
                server = self.serve(path)
                status, payload = self.request("GET", server=server)
                self.assertEqual(status, 200)
                self.assertFalse(payload["path_available"])
                self.assertEqual(payload["profile"], DEFAULT_PROFILE("en").to_dict())
                status, payload = self.request("PUT", body=valid, server=server)
                self.assertEqual((status, payload["code"]), (409, "PROFILE_PATH_UNAVAILABLE"))
                self.assertFalse(path.exists())

    def test_put_returns_409_for_the_fallback_usage_ledger(self) -> None:
        home = self.root / "home"
        fallback = home / ".vibebaton" / "assistant_usage.jsonl"
        fallback.parent.mkdir(parents=True)
        fallback.write_bytes(b'{"channel": "cli", "model": "kept"}\n')
        before = fallback.read_bytes()
        with patch.object(Path, "home", return_value=home):
            server = self.serve(fallback, self.repo / "assistant_config.json")
            status, payload = self.request("GET", server=server)
            self.assertEqual(status, 200)
            self.assertFalse(payload["path_available"])
            self.assertEqual(payload["profile"], DEFAULT_PROFILE("en").to_dict())
            status, payload = self.request(
                "PUT", body={"name": "Mira", "avatar": "robot", "personality": "rigorous_architect"},
                server=server,
            )
            self.assertEqual((status, payload["code"]), (409, "PROFILE_PATH_UNAVAILABLE"))
        self.assertEqual(fallback.read_bytes(), before)

    def test_workspace_symlink_to_an_outside_profile_is_rejected_and_preserved(self) -> None:
        target = self.root / "outside" / "assistant_profile.json"
        target.parent.mkdir()
        target.write_bytes(json.dumps({
            "name": "Mira", "avatar": "default", "personality": "patient_mentor",
        }).encode())
        before = target.read_bytes()
        link = self.repo / "assistant_profile.json"
        try:
            link.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"File symlinks are unavailable: {exc}")
        server = self.serve(link)
        status, payload = self.request("GET", server=server)
        self.assertEqual(status, 200)
        self.assertFalse(payload["path_available"])
        self.assertEqual(payload["profile"], DEFAULT_PROFILE("en").to_dict())
        status, payload = self.request(
            "PUT", body={"name": "Mira", "avatar": "robot", "personality": "rigorous_architect"},
            server=server,
        )
        self.assertEqual((status, payload["code"]), (409, "PROFILE_PATH_UNAVAILABLE"))
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), target)
        self.assertEqual(target.read_bytes(), before)

    def test_path_conflict_is_reported_before_profile_validation(self) -> None:
        conflict = self.serve(self.config)
        for body in ({}, {"profile": {}}, {"name": "", "avatar": "unknown", "personality": ""}):
            with self.subTest(body=body):
                status, payload = self.request("PUT", body=body, server=conflict)
                self.assertEqual((status, payload["code"]), (409, "PROFILE_PATH_UNAVAILABLE"))
        self.assertFalse(self.config.exists())
        self.assertFalse(self.profile.exists())

        status, payload = self.request("PUT", body={})
        self.assertEqual((status, payload["code"]), (400, "VALIDATION"))
        self.assertFalse(self.profile.exists())

    def test_get_uses_the_requested_locale_for_the_default_name(self) -> None:
        for lang, name in (("en", "Assistant"), ("zh", "助手")):
            with self.subTest(lang=lang):
                status, payload = self.request("GET", f"profile?lang={lang}")
                self.assertEqual(status, 200)
                self.assertEqual(payload["profile"]["name"], name)
                self.assertEqual(payload["scope"], "local")
                self.assertTrue(payload["path_available"])
                self.assertFalse(self.profile.exists())
                self.assertEqual(list(self.local.iterdir()), [])

    def test_put_rejects_suspected_secrets_in_profile_fields(self) -> None:
        base = {"name": "Mira", "avatar": "default", "personality": "concise_engineer"}
        for field_name in ("about_me", "instructions", "personality"):
            with self.subTest(field=field_name):
                status, payload = self.request(
                    "PUT", body={**base, field_name: "Use sk-fixture-only-123456789"},
                )
                self.assertEqual((status, payload["code"]), (400, "SECRET_DETECTED"))
                self.assertNotIn("sk-fixture-only-123456789", json.dumps(payload))
        self.assertFalse(self.profile.exists())

    def test_put_rejects_oversized_emoji_avatar_payloads(self) -> None:
        base = {"name": "Mira", "personality": "concise_engineer"}
        payloads = (
            "\u200d".join(["\U0001f600"] * 40),
            "\U0001f3f4" + "\U000e0067" * 70 + "\U000e007f",
        )
        for avatar_value in payloads:
            with self.subTest(length=len(avatar_value)):
                status, payload = self.request(
                    "PUT", body={**base, "avatar": {"kind": "emoji", "value": avatar_value}},
                )
                self.assertEqual((status, payload["code"]), (400, "VALIDATION"))
        self.assertFalse(self.profile.exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows extended-length paths are Windows-specific")
    def test_profile_path_available_rejects_windows_extended_length_paths(self) -> None:
        usage = self.local / "assistant_usage.jsonl"

        def extended(path: Path) -> str:
            resolved = str(path.resolve())
            if resolved.startswith("\\\\?\\"):
                return resolved
            if resolved.startswith("\\\\"):
                return "\\\\?\\UNC\\" + resolved[2:]
            return "\\\\?\\" + resolved

        for blocked in (self.repo / "assistant_profile.json", self.config, self.credentials, usage):
            with self.subTest(blocked=blocked):
                self.assertFalse(profile_path_available(
                    extended(blocked), self.config, self.credentials, usage, self.repo,
                ))
        self.assertTrue(profile_path_available(
            extended(self.profile), self.config, self.credentials, usage, self.repo,
        ))
        self.assertEqual(
            _comparable_path(Path(r"\\?\UNC\Server\Share\Repo\assistant_profile.json")),
            _comparable_path(Path(r"\\server\share\repo\assistant_profile.json")),
        )


if __name__ == "__main__":
    unittest.main()
