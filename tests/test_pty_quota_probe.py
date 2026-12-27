"""Unit tests for the trusted PTY quota probe, its parser, cache and settings API."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request

from tests.test_web_server import WebServerTestCase
from vibebaton import cli_runner, pty_quota_probe, studio_settings, web_server

PATH = "/api/studio-settings/pty-quota"
DEFAULTS = {"enabled": False, "auto_probe": False, "interval_minutes": 15}
NOW = 1797059400.0
CLAUDE_PTY_FIXTURE = (
    "\x1b[2J\x1b[H\x1b[1mUsage\x1b[0m SECRET_CLAUDE_MARKER\r\n"
    "Current session\r\n"
    "████████░░░░░░░░ 42% used\r\n"
    "Resets in 3h 12m\r\n"
    "\r\n"
    "Current week (all models)\r\n"
    "████████████████ 20% used\r\n"
    "Resets in 4d 2h\r\n"
    "SECRET_CLAUDE_TERMINAL_TEXT\r\n"
)
CODEX_PTY_FIXTURE = (
    "\x1b[32mCodex\x1b[0m SECRET_CODEX_MARKER\r\n"
    "5h limit: [█████████░] 75% left (resets in 2h 30m)\r\n"
    "Weekly limit: [████████░░] 60% left (resets 2026-12-25T12:00:00Z)\r\n"
    "SECRET_CODEX_TERMINAL_TEXT\r\n"
)


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _pty_snapshot(
    provider: str = "claude_sub", *, percent: float = 58.0, reset_at: int = 1797070920,
    fetched_at: int = 1797060100, source: str = "pty_probe", sync_failed: bool = False,
    probe_timeout: bool = False,
) -> dict[str, object]:
    windows = [] if source != "pty_probe" else [
        {"window": "5h", "remaining_percent": percent, "reset_at": reset_at},
        {"window": "weekly", "remaining_percent": min(100.0, percent + 22.0), "reset_at": reset_at + 345600},
    ]
    return {
        "provider": provider, "source": source,
        "remaining_percent": percent if source == "pty_probe" else None,
        "reset_at": reset_at if source == "pty_probe" else None,
        "cooldown_until": None, "requests": None, "monthly_cost_usd": None, "unlimited": False,
        "fetched_at": fetched_at if source == "pty_probe" else None,
        "sync_failed": sync_failed, "probe_timeout": probe_timeout,
        "groups": [] if not windows else [{"id": "default", "windows": windows}],
    }


class _FakeClock:
    def __init__(self, monotonic_now: float = 100.0, wall_now: float = 1_700_000_000.0) -> None:
        self.monotonic_now, self.wall_now = monotonic_now, wall_now


class _FakeSession:
    def __init__(self, chunks: list[bytes], *, pid: int = 4242, exit_when_empty: bool = False) -> None:
        self._chunks = list(chunks)
        self.pid = pid
        self.writes: list[bytes] = []
        self.closed = False
        self._exit_when_empty = exit_when_empty

    def read(self, timeout: float) -> bytes | None:
        if self._chunks:
            return self._chunks.pop(0)
        return b"" if self._exit_when_empty else None

    def write(self, data: bytes) -> None:
        self.writes.append(data)

    def exited(self) -> bool:
        return self._exit_when_empty and not self._chunks

    def wait_exit(self, timeout: float) -> bool:
        return True

    def close(self) -> None:
        self.closed = True


class PtyQuotaSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="baton-pty-quota-settings-")
        self.addCleanup(self._tmp.cleanup)
        self.credentials_path = Path(self._tmp.name) / "credentials.json"
        self.settings_file = studio_settings.settings_path(self.credentials_path)

    def test_defaults_when_missing_or_malformed(self) -> None:
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), DEFAULTS)
        for raw in (
            "not-json",
            "[]",
            json.dumps({"experimental_pty_quota_probe": 1, "experimental_pty_quota_auto": "true",
                        "experimental_pty_quota_interval_min": 0}),
            json.dumps({"experimental_pty_quota_probe": 0, "experimental_pty_quota_auto": 1,
                        "experimental_pty_quota_interval_min": True}),
            json.dumps({"experimental_pty_quota_interval_min": 15.0}),
        ):
            with self.subTest(raw=raw):
                self.settings_file.write_text(raw, encoding="utf-8")
                self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), DEFAULTS)

    def test_invalid_stored_values_fall_back_individually(self) -> None:
        self.settings_file.write_text(
            json.dumps({
                "experimental_pty_quota_probe": False,
                "experimental_pty_quota_auto": True,
                "experimental_pty_quota_interval_min": 1441,
            }),
            encoding="utf-8",
        )
        self.assertEqual(
            studio_settings.pty_quota_probe_settings(self.credentials_path),
            {"enabled": False, "auto_probe": True, "interval_minutes": 15},
        )

    def test_round_trip_partial_updates_and_bounds(self) -> None:
        saved = studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, enabled=True, auto_probe=True, interval_minutes=1,
        )
        self.assertEqual(saved, {"enabled": True, "auto_probe": True, "interval_minutes": 1})
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), saved)

        updated = studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, auto_probe=False, interval_minutes=1440,
        )
        self.assertEqual(updated, {"enabled": True, "auto_probe": False, "interval_minutes": 1440})

        disabled = studio_settings.save_pty_quota_probe_settings(self.credentials_path, enabled=False)
        self.assertEqual(disabled, {"enabled": False, "auto_probe": False, "interval_minutes": 1440})
        document = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(document, {
            "experimental_pty_quota_probe": False,
            "experimental_pty_quota_auto": False,
            "experimental_pty_quota_interval_min": 1440,
        })

    def test_invalid_values_raise_and_leave_file_unchanged(self) -> None:
        studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, enabled=True, auto_probe=True, interval_minutes=30,
        )
        before = self.settings_file.read_bytes()
        for kwargs in (
            {},
            {"enabled": 1},
            {"enabled": "true"},
            {"enabled": None},
            {"auto_probe": 0},
            {"auto_probe": "false"},
            {"interval_minutes": 0},
            {"interval_minutes": 1441},
            {"interval_minutes": -1},
            {"interval_minutes": True},
            {"interval_minutes": False},
            {"interval_minutes": 15.0},
            {"interval_minutes": "15"},
            {"interval_minutes": None},
            {"enabled": False, "interval_minutes": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                studio_settings.save_pty_quota_probe_settings(self.credentials_path, **kwargs)
            self.assertEqual(self.settings_file.read_bytes(), before)

    def test_save_uses_atomic_replace_and_preserves_other_settings(self) -> None:
        studio_settings.save(self.credentials_path, 45, show_console_on_launch=True)
        studio_settings.save_opencode_use_go(self.credentials_path, False)
        replacements: list[tuple[Path, Path, bytes]] = []
        real_replace = studio_settings.os.replace

        def record_replace(source: object, destination: object) -> None:
            replacements.append((Path(source), Path(destination), Path(destination).read_bytes()))
            real_replace(source, destination)

        with patch.object(studio_settings.os, "replace", side_effect=record_replace):
            saved = studio_settings.save_pty_quota_probe_settings(
                self.credentials_path, enabled=True, auto_probe=False, interval_minutes=60,
            )
        self.assertEqual(saved, {"enabled": True, "auto_probe": False, "interval_minutes": 60})
        self.assertEqual(len(replacements), 1)
        source, destination, old_content = replacements[0]
        self.assertEqual(destination, self.settings_file)
        self.assertEqual(source.parent, self.settings_file.parent)
        self.assertFalse(source.exists())
        self.assertNotIn("experimental_pty_quota_probe", json.loads(old_content))
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 45, "show_console_on_launch": True},
        )
        self.assertIs(studio_settings.load_opencode_use_go(self.credentials_path), False)
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), saved)


class PtyQuotaApiTests(WebServerTestCase):
    def test_get_defaults_put_round_trip_and_bounds(self) -> None:
        self.assertLessEqual(
            {"_get_pty_quota_settings", "_put_pty_quota_settings"},
            web_server._LOCAL_DESKTOP_ONLY_HANDLERS,
        )
        status, _, body = self.get(PATH)
        self.assertEqual((status, body), (200, DEFAULTS))
        for interval in (1, 1440):
            with self.subTest(interval=interval):
                payload = {"enabled": True, "auto_probe": True, "interval_minutes": interval}
                status, _, saved = self.send_json(PATH, payload, method="PUT")
                self.assertEqual((status, saved), (200, payload))
                self.assertEqual(self.get(PATH)[2], payload)
        status, _, saved = self.send_json(PATH, {"auto_probe": False}, method="PUT")
        self.assertEqual((status, saved), (200, {"enabled": True, "auto_probe": False, "interval_minutes": 1440}))
        status, _, saved = self.send_json(PATH, {"enabled": False}, method="PUT")
        self.assertEqual((status, saved), (200, {"enabled": False, "auto_probe": False, "interval_minutes": 1440}))

    def test_put_rejects_invalid_values_without_writing(self) -> None:
        initial = {"enabled": True, "auto_probe": True, "interval_minutes": 45}
        self.assertEqual(self.send_json(PATH, initial, method="PUT")[0], 200)
        settings_file = studio_settings.settings_path(self.credentials_path)
        before = settings_file.read_bytes()
        for payload in (
            {},
            {"unknown": True},
            {"enabled": 1},
            {"enabled": "true"},
            {"auto_probe": 0},
            {"auto_probe": "false"},
            {"interval_minutes": 0},
            {"interval_minutes": 1441},
            {"interval_minutes": True},
            {"interval_minutes": 15.0},
            {"interval_minutes": "15"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.send_json(PATH, payload, method="PUT")[0], 400)
                self.assertEqual(settings_file.read_bytes(), before)

    def test_remote_get_and_put_are_local_desktop_only(self) -> None:
        settings_file = studio_settings.settings_path(self.credentials_path)
        refused = {"error": "This action is restricted to the local desktop Studio.", "code": "LOCAL_DESKTOP_ONLY"}
        for header in ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "X-Real-IP"):
            with self.subTest(header=header):
                get_request = Request(self.base + PATH, headers={
                    "Origin": self.DEV_ORIGIN, header: "203.0.113.9",
                })
                status, _, body = self._request(get_request)
                self.assertEqual((status, body), (403, refused))
                put_request = Request(
                    self.base + PATH, method="PUT", data=b'{"enabled": true}',
                    headers={
                        "Content-Type": "application/json", "Origin": self.DEV_ORIGIN, header: "203.0.113.9",
                    },
                )
                status, _, body = self._request(put_request)
                self.assertEqual((status, body), (403, refused))
        self.assertFalse(settings_file.exists())


class PtyQuotaParserTests(unittest.TestCase):
    def test_claude_and_codex_fixtures_strip_ansi_and_only_return_numeric_windows(self) -> None:
        claude = pty_quota_probe.parse_pty_quota_windows("claude_sub", CLAUDE_PTY_FIXTURE, now=NOW)
        self.assertEqual(claude, [
            {"window": "5h", "remaining_percent": 58.0, "reset_at": 1797070920},
            {"window": "weekly", "remaining_percent": 80.0, "reset_at": 1797412200},
        ])
        codex = pty_quota_probe.parse_pty_quota_windows("codex_sub", CODEX_PTY_FIXTURE, now=NOW)
        self.assertEqual(codex, [
            {"window": "5h", "remaining_percent": 75.0, "reset_at": int(NOW + 9000)},
            {"window": "weekly", "remaining_percent": 60.0, "reset_at": _epoch("2026-12-25T12:00:00Z")},
        ])
        for parsed in (claude, codex):
            serialized = json.dumps(parsed)
            for forbidden in ("SECRET_", "Current session", "Resets", "\x1b", "Usage"):
                self.assertNotIn(forbidden, serialized)
        self.assertEqual(pty_quota_probe.strip_ansi("\x1b[31mred\x1b[0m\r\nline\x1b]0;title\x07"), "red\nline")
        self.assertEqual(pty_quota_probe.parse_pty_quota_windows("agy_sub", CLAUDE_PTY_FIXTURE, now=NOW), [])
        for invalid in (None, 123, b"\xff\xfe"):
            self.assertEqual(pty_quota_probe.parse_pty_quota_windows("claude_sub", invalid, now=NOW), [])

    def test_malformed_values_are_dropped_and_full_window_without_reset_is_allowed(self) -> None:
        malformed = (
            "5h limit: 50% left (resets soon)\r\n"
            "Weekly limit: 100% left\r\n"
        )
        self.assertEqual(pty_quota_probe.parse_pty_quota_windows("codex_sub", malformed, now=NOW), [
            {"window": "weekly", "remaining_percent": 100.0, "reset_at": None},
        ])
        self.assertEqual(pty_quota_probe.parse_pty_quota_windows(
            "codex_sub", "5h limit: 150% left (resets in 1h)\r\n", now=NOW,
        ), [])
        self.assertEqual(pty_quota_probe.parse_pty_quota_windows(
            "claude_sub",
            "Current session\r\n0% used (resets in 1h)\r\n"
            "Current week\r\n80% remaining (resets 1797657600)\r\n",
            now=NOW,
        ), [
            {"window": "5h", "remaining_percent": 100.0, "reset_at": int(NOW + 3600)},
            {"window": "weekly", "remaining_percent": 80.0, "reset_at": 1797657600},
        ])


class PtyQuotaResolutionTests(unittest.TestCase):
    def test_workspace_binary_and_baton_config_are_never_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workspace, trusted = root / "workspace", root / "trusted_bin"
            (workspace / ".baton").mkdir(parents=True)
            trusted.mkdir()
            name = "claude.exe" if sys.platform == "win32" else "claude"
            trusted_exe, planted = trusted / name, workspace / name
            trusted_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            planted.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            if os.name != "nt":
                trusted_exe.chmod(0o755)
                planted.chmod(0o755)
            (workspace / ".baton" / "baton.toml").write_text(
                f'[providers.claude_sub]\ncommand = ["{planted.as_posix()}"]\n', encoding="utf-8",
            )
            old_cwd = Path.cwd()
            os.chdir(workspace)
            try:
                untrusted = pty_quota_probe.resolve_executable(
                    "claude_sub", env={"PATH": os.pathsep.join(["", ".", "relative-bin"])},
                )
                resolved = pty_quota_probe.resolve_executable(
                    "claude_sub", env={"PATH": os.pathsep.join(["", ".", str(trusted)])},
                )
            finally:
                os.chdir(old_cwd)
            self.assertIsNone(untrusted)
            self.assertEqual(Path(resolved).resolve(), trusted_exe.resolve())
            self.assertIsNone(pty_quota_probe.resolve_executable("unknown", env={"PATH": str(trusted)}))


class PtyQuotaFetchAndRunnerTests(unittest.TestCase):
    def test_fetch_uses_isolated_temp_cwd_and_never_leaks_raw_terminal_text(self) -> None:
        captured: dict[str, object] = {}

        def fake_run(provider: str, executable: str, cwd: str, *, timeout_sec: float | None = None):
            captured.update(provider=provider, executable=executable, cwd=cwd, timeout_sec=timeout_sec)
            captured["exists_during"] = Path(cwd).is_dir()
            return pty_quota_probe._ProbeResult(CLAUDE_PTY_FIXTURE, started=True)

        with patch.object(pty_quota_probe, "resolve_executable", return_value="/trusted/private/claude"), \
             patch.object(pty_quota_probe, "_run_pty_command", side_effect=fake_run):
            snapshot = pty_quota_probe._fetch_snapshot("claude_sub")
        self.assertTrue(captured["exists_during"])
        self.assertFalse(Path(str(captured["cwd"])).exists())
        self.assertIn("baton-pty-quota-", str(captured["cwd"]))
        self.assertEqual((captured["provider"], captured["executable"], captured["timeout_sec"]),
                         ("claude_sub", "/trusted/private/claude", None))
        self.assertEqual((snapshot["source"], snapshot["remaining_percent"], snapshot["probe_timeout"]),
                         ("pty_probe", 58.0, False))
        self.assertEqual(snapshot["groups"][0]["windows"][0]["window"], "5h")
        serialized = json.dumps(snapshot)
        for forbidden in ("SECRET_", "/trusted/private/claude", "Current session", "\x1b"):
            self.assertNotIn(forbidden, serialized)

    def test_missing_binary_and_timeout_or_blocked_snapshot_safely_fail(self) -> None:
        with patch.object(pty_quota_probe, "resolve_executable", return_value=None), \
             patch.object(pty_quota_probe, "_run_pty_command", side_effect=AssertionError("must not spawn")):
            missing = pty_quota_probe._fetch_snapshot("claude_sub")
        self.assertEqual((missing["source"], missing["sync_failed"], missing["probe_timeout"]),
                         ("none", True, False))
        for result in (
            pty_quota_probe._ProbeResult("", started=True, timed_out=True),
            pty_quota_probe._ProbeResult("", started=True, blocked=True),
        ):
            with patch.object(pty_quota_probe, "resolve_executable", return_value="/trusted/claude"), \
                 patch.object(pty_quota_probe, "_run_pty_command", return_value=result):
                failed = pty_quota_probe._fetch_snapshot("claude_sub")
            self.assertEqual((failed["source"], failed["sync_failed"], failed["probe_timeout"], failed["groups"]),
                             ("none", True, True, []))

    def test_timeout_is_ten_seconds_and_kills_full_process_tree(self) -> None:
        self.assertEqual(pty_quota_probe.PROBE_TIMEOUT_SEC, 10.0)
        session = _FakeSession([], pid=777)
        with patch.object(pty_quota_probe, "_open_pty_session", return_value=session), \
             patch.object(cli_runner, "kill_process_tree") as kill_tree:
            result = pty_quota_probe._run_pty_command("claude_sub", "/trusted/claude", tempfile.gettempdir(), timeout_sec=0.05)
        self.assertEqual((result.started, result.timed_out, result.blocked), (True, True, False))
        kill_tree.assert_called_once_with(777)
        self.assertEqual((session.writes, session.closed), ([], True))

    def test_trust_and_login_prompts_kill_process_tree_without_sending_input(self) -> None:
        for prompt in (
            b"\x1b[33mDo you trust the files in this folder?\x1b[0m\r\n",
            b"Please log in to continue\r\n",
        ):
            with self.subTest(prompt=prompt):
                session = _FakeSession([prompt], pid=888)
                with patch.object(pty_quota_probe, "_open_pty_session", return_value=session), \
                     patch.object(cli_runner, "kill_process_tree") as kill_tree:
                    result = pty_quota_probe._run_pty_command(
                        "claude_sub", "/trusted/claude", tempfile.gettempdir(), timeout_sec=2.0,
                    )
                self.assertEqual((result.started, result.timed_out, result.blocked), (True, True, True))
                kill_tree.assert_called_once_with(888)
                self.assertEqual((session.writes, session.closed), ([], True))

    def test_split_trust_prompt_does_not_write_before_ready(self) -> None:
        session = _FakeSession([b"\x1b[2JDo you tr", b"ust the files in this folder?\r\n"], pid=889)
        with patch.object(pty_quota_probe, "_open_pty_session", return_value=session), \
             patch.object(cli_runner, "kill_process_tree") as kill_tree:
            result = pty_quota_probe._run_pty_command(
                "claude_sub", "/trusted/claude", tempfile.gettempdir(), timeout_sec=2.0,
            )
        self.assertEqual((result.started, result.timed_out, result.blocked), (True, True, True))
        kill_tree.assert_called_once_with(889)
        self.assertEqual((session.writes, session.closed), ([], True))

    def test_trailing_context_percent_does_not_overwrite_quota_window(self) -> None:
        parsed = pty_quota_probe.parse_pty_quota_windows(
            "claude_sub",
            "Weekly limit: 60% left\nResets in 2h\nContext remaining: 10%\n",
            now=NOW,
        )
        self.assertEqual(parsed, [{"window": "weekly", "remaining_percent": 60.0, "reset_at": NOW + 2 * 3600}])

    def test_multiline_reset_countdown_does_not_split_window_section(self) -> None:
        weekly_5h = pty_quota_probe.parse_pty_quota_windows(
            "claude_sub", "Weekly limit: 60% left\nResets in 5h\n", now=NOW,
        )
        self.assertEqual(weekly_5h, [{"window": "weekly", "remaining_percent": 60.0, "reset_at": NOW + 5 * 3600}])
        weekly_7d = pty_quota_probe.parse_pty_quota_windows(
            "claude_sub", "Weekly limit: 60% left\nResets in 7d\n", now=NOW,
        )
        self.assertEqual(weekly_7d, [{"window": "weekly", "remaining_percent": 60.0, "reset_at": NOW + 7 * 86400}])
        both = pty_quota_probe.parse_pty_quota_windows(
            "codex_sub",
            "5h limit: 72% left\nResets in 2h\nWeekly limit: 60% left\nResets in 5h\n",
            now=NOW,
        )
        self.assertEqual(both, [
            {"window": "5h", "remaining_percent": 72.0, "reset_at": NOW + 2 * 3600},
            {"window": "weekly", "remaining_percent": 60.0, "reset_at": NOW + 5 * 3600},
        ])

    def test_provider_slash_inputs_and_completed_exit_skip_termination(self) -> None:
        for provider, fixture, expected_input in (
            ("claude_sub", CLAUDE_PTY_FIXTURE, b"/usage\r"),
            ("codex_sub", CODEX_PTY_FIXTURE, b"/status\r"),
        ):
            with self.subTest(provider=provider):
                session = _FakeSession([b"CLI ready\r\n", fixture.encode("utf-8")], pid=999, exit_when_empty=True)
                with patch.object(pty_quota_probe, "_open_pty_session", return_value=session), \
                     patch.object(cli_runner, "kill_process_tree") as kill_tree:
                    result = pty_quota_probe._run_pty_command(
                        provider, "/trusted/cli", tempfile.gettempdir(), timeout_sec=2.0,
                    )
                self.assertEqual((result.started, result.timed_out, result.blocked), (True, False, False))
                self.assertEqual(session.writes, [expected_input])
                self.assertTrue(session.closed)
                kill_tree.assert_not_called()
                self.assertTrue(pty_quota_probe.parse_pty_quota_windows(provider, result.output, now=NOW))

    def test_conpty_session_close_closes_pipes_before_pseudoconsole_and_process_after(self) -> None:
        import ctypes

        calls: list[tuple[str, int]] = []

        class _FakeKernel32:
            def WaitForSingleObject(self, handle: object, timeout_ms: int) -> int:
                calls.append(("WaitForSingleObject", int(getattr(handle, "value", 0))))
                return 0

            def TerminateProcess(self, handle: object, code: int) -> int:
                calls.append(("TerminateProcess", int(getattr(handle, "value", 0))))
                return 1

            def CloseHandle(self, handle: object) -> int:
                calls.append(("CloseHandle", int(getattr(handle, "value", 0))))
                return 1

            def ClosePseudoConsole(self, handle: object) -> None:
                calls.append(("ClosePseudoConsole", int(getattr(handle, "value", 0))))

        session = pty_quota_probe._ConPtySession(
            _FakeKernel32(), pid=1234, process_handle=11, in_write=22, out_read=33, pc_handle=44,
        )
        if sys.platform == "win32":
            session.close()
            session.close()
        else:
            fake_wintypes = SimpleNamespace(HANDLE=lambda value: SimpleNamespace(value=value))
            with patch.dict(sys.modules, {"ctypes.wintypes": fake_wintypes}), \
                 patch.object(ctypes, "wintypes", fake_wintypes, create=True):
                session.close()
                session.close()
        self.assertEqual(calls, [
            ("WaitForSingleObject", 11),
            ("CloseHandle", 22),
            ("CloseHandle", 33),
            ("ClosePseudoConsole", 44),
            ("CloseHandle", 11),
        ])


class PtyQuotaCacheTests(unittest.TestCase):
    def test_ten_concurrent_reads_spawn_once_and_release_cache_lock_while_fetching(self) -> None:
        cache = pty_quota_probe.PtyQuotaCache()
        started, release = threading.Event(), threading.Event()
        spawns: list[str] = []
        spawn_lock = threading.Lock()

        def fake_fetch(provider: str):
            with spawn_lock:
                spawns.append(provider)
            started.set()
            release.wait(5.0)
            return _pty_snapshot(provider)

        results: list[object] = [None] * 10
        errors: list[BaseException] = []
        barrier = threading.Barrier(10)

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=5)
                results[index] = cache.read("claude_sub")
            except BaseException as exc:
                errors.append(exc)

        with patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
            threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(10)]
            for thread in threads:
                thread.start()
            self.assertTrue(started.wait(5.0), "probe did not start")
            time.sleep(0.05)
            acquired = cache._condition.acquire(timeout=0.5)
            if acquired:
                cache._condition.release()
            remote_during = cache.read("claude_sub", refresh=True, allow_spawn=False)
            spawns_during = len(spawns)
            release.set()
            for thread in threads:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive(), "singleflight waiter did not wake")
        self.assertEqual((errors, spawns, spawns_during), ([], ["claude_sub"], 1))
        self.assertTrue(acquired, "cache lock stayed held while probe ran")
        self.assertEqual((remote_during["source"], remote_during["probe_timeout"]), ("none", False))
        for result in results:
            assert isinstance(result, dict)
            self.assertEqual((result["source"], result["remaining_percent"], result["probe_timeout"]),
                             ("pty_probe", 58.0, False))
            self.assertEqual(len(result["groups"][0]["windows"]), 2)

    def test_allow_spawn_false_age_refresh_and_failure_preserve_previous_snapshot(self) -> None:
        clock = _FakeClock()
        cache = pty_quota_probe.PtyQuotaCache()
        outputs = [
            _pty_snapshot(percent=60.0, reset_at=1797070000, fetched_at=1_700_000_000),
            _pty_snapshot(source="none", sync_failed=True, probe_timeout=True),
            _pty_snapshot(percent=70.0, reset_at=1797070100, fetched_at=1_700_000_040),
        ]
        spawns: list[str] = []

        def fake_fetch(provider: str):
            spawns.append(provider)
            return outputs.pop(0)

        with patch.object(pty_quota_probe, "time", SimpleNamespace(
            monotonic=lambda: clock.monotonic_now, time=lambda: clock.wall_now,
        )), patch.object(pty_quota_probe, "_fetch_snapshot", side_effect=fake_fetch):
            cold = cache.read("claude_sub", allow_spawn=False)
            self.assertEqual((spawns, cold["source"], cache.age_seconds("claude_sub")), ([], "none", None))
            self.assertTrue(cache.is_stale("claude_sub", 900))
            first = cache.read("claude_sub")
            self.assertEqual((len(spawns), first["source"], first["remaining_percent"]), (1, "pty_probe", 60.0))
            clock.monotonic_now = 1000.0
            cached = cache.read("claude_sub")
            self.assertEqual((len(spawns), cached["remaining_percent"], cache.is_stale("claude_sub", 900)),
                             (1, 60.0, False))
            clock.monotonic_now = 1000.1
            self.assertTrue(cache.is_stale("claude_sub", 900))
            failed = cache.read("claude_sub", refresh=True)
            self.assertEqual((len(spawns), failed["source"], failed["remaining_percent"], failed["fetched_at"],
                              failed["sync_failed"], failed["probe_timeout"]),
                             (2, "pty_probe", 60.0, 1_700_000_000, True, True))
            clock.monotonic_now, clock.wall_now = 1901.0, 1_700_000_040
            recovered = cache.read("claude_sub", max_age_sec=900)
            self.assertEqual((len(spawns), recovered["source"], recovered["remaining_percent"],
                              recovered["sync_failed"], recovered["probe_timeout"]),
                             (3, "pty_probe", 70.0, False, False))


if __name__ == "__main__":
    unittest.main()
