"""Phase 35a AC01/AC02 contract tests for trusted cached ``agy usage`` quota."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, threading, time, unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from vibebaton import agy_quota, cli_runner
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "agy_quota"
def _fixture(name: str) -> bytes: return (FIXTURES / name).read_bytes()
def _epoch(iso: str) -> int: return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
def _payload(fraction: float) -> bytes:
    bucket = {"id": "bucket-5h", "window": "5h", "remaining_fraction": fraction, "reset_time": "2026-12-21T18:34:19Z"}
    return json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [{"name": "Synthetic Group", "buckets": [bucket]}]}}}).encode("utf-8")
class FakeClock:
    def __init__(self, monotonic_now: float = 100.0, wall_now: float = 1_700_000_000.0) -> None:
        self.monotonic_now, self.wall_now = monotonic_now, wall_now
class FakeStream:
    def __init__(self, data: bytes = b"") -> None:
        self._data, self._position, self.bytes_read, self.closed = data, 0, 0, False
    def read(self, size: int = -1) -> bytes:
        size = len(self._data) - self._position if size < 0 else size
        chunk = self._data[self._position:self._position + size]
        self._position += len(chunk); self.bytes_read += len(chunk)
        return chunk
    def close(self) -> None: self.closed = True
class FakeProcess:
    def __init__(self, output: bytes = b"", *, pid: int = 4242, exit_code: int = 0,
                 wait_started: threading.Event | None = None, wait_release: threading.Event | None = None) -> None:
        self.stdout, self.pid, self._exit_code, self.returncode = FakeStream(output), pid, exit_code, None
        self.waits: list[float | None] = []; self.killed = False
        self._wait_started, self._wait_release = wait_started, wait_release
    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        if self._wait_started: self._wait_started.set()
        if self._wait_release is not None and not self._wait_release.wait(timeout):
            raise subprocess.TimeoutExpired(["agy"], timeout)
        self.returncode = self._exit_code
        return self.returncode
    def kill(self) -> None: self.killed, self.returncode = True, -9
def _clock_patch(clock: FakeClock):
    return patch.object(agy_quota, "time", SimpleNamespace(monotonic=lambda: clock.monotonic_now, time=lambda: clock.wall_now))
@contextmanager
def _spawn_patch(fake_popen, exe: str = "/trusted/agy"):
    with patch.object(agy_quota, "resolve_agy_executable", return_value=exe), \
         patch.object(agy_quota.subprocess, "Popen", new=fake_popen):
        yield
class AgyQuotaFixtureTests(unittest.TestCase):
    def test_realistic_and_malformed_fixtures(self) -> None:
        parsed = agy_quota.parse_usage_json(_fixture("usage_multi_group.json")); assert parsed is not None
        self.assertEqual([g["id"] for g in parsed["groups"]], ["Gemini Models", "Claude and GPT models"])
        gemini, claude = parsed["groups"]
        self.assertEqual([(w["window"], round(w["remaining_percent"], 4), w["reset_at"]) for w in gemini["windows"]], [("5h", 79.3924, _epoch("2026-12-21T18:34:19Z")), ("weekly", 85.0157, _epoch("2026-12-27T07:22:13Z"))])
        self.assertEqual(claude["windows"], [{"window": "5h", "remaining_percent": 100.0, "reset_at": None}, {"window": "weekly", "remaining_percent": 85.8523, "reset_at": _epoch("2026-12-24T04:34:18Z")}])
        self.assertEqual((round(parsed["remaining_percent"], 4), parsed["reset_at"]), (79.3924, _epoch("2026-12-21T18:34:19Z")))
        malformed = agy_quota.parse_usage_json(_fixture("usage_malformed_buckets.json")); assert malformed is not None
        self.assertEqual([g["id"] for g in malformed["groups"]], ["Valid Group", "Zero Remaining Group"])
        self.assertEqual(malformed["groups"][0]["windows"], [{"window": "5h", "remaining_percent": 50.0, "reset_at": _epoch("2026-12-21T20:00:00Z")}, {"window": "weekly", "remaining_percent": 100.0, "reset_at": None}])
        self.assertEqual(malformed["groups"][1]["windows"], [{"window": "5h", "remaining_percent": 0.0, "reset_at": _epoch("2026-12-21T22:00:00Z")}])
        self.assertEqual((malformed["remaining_percent"], malformed["reset_at"]), (0.0, _epoch("2026-12-21T22:00:00Z")))
    def test_whitelist_sanitization_and_full_invalid_reset(self) -> None:
        payload = json.loads(_fixture("usage_multi_group.json"))
        payload["response"] = "SECRET_STDOUT_MARKER"
        data = payload["command"]["data"]; data["description"] = "SECRET_GROUP_DESCRIPTION"
        data["groups"][0]["description"] = "SECRET_INNER_DESCRIPTION"
        bucket = data["groups"][0]["buckets"][0]
        bucket["description"], bucket["path"] = "SECRET_BUCKET_DESCRIPTION", "/private/secret/agy"
        serialized = json.dumps(agy_quota.parse_usage_payload(payload))
        for forbidden in ("SECRET_STDOUT_MARKER", "SECRET_GROUP_DESCRIPTION", "SECRET_INNER_DESCRIPTION",
                          "SECRET_BUCKET_DESCRIPTION", "description", "response", "conversation_id",
                          "/private/secret/agy", "Weekly Limit Remaining"):
            self.assertNotIn(forbidden, serialized)
        for raw_id, raw_name, expected in (
            ("/private/secret/agy", "Gemini Models", "Gemini Models"),
            ("C:\\Users\\secret\\agy.exe", "Gemini Models", "Gemini Models"),
            ("bad\x00id\n", "路径/秘密", "group-1"),
            ("安全分组", "C:\\private\\secret\\agy.exe", "安全分组"),
        ):
            case = json.loads(_fixture("usage_multi_group.json"))
            group = case["command"]["data"]["groups"][0]; group["id"], group["name"] = raw_id, raw_name
            cleaned = agy_quota.parse_usage_payload(case); assert cleaned is not None
            self.assertEqual((cleaned["groups"][0]["id"], len(cleaned["groups"])), (expected, 2))
            self.assertIsNotNone(cleaned["remaining_percent"])
            for secret in ("/private/secret/agy", "secret\\agy.exe", "路径/秘密", "bad\\u0000id"):
                self.assertNotIn(secret, json.dumps(cleaned))
        renamed = json.loads(_fixture("usage_multi_group.json"))
        for group, name in zip(renamed["command"]["data"]["groups"], ("中文分组", "English Group")): group["id"] = name
        normal = agy_quota.parse_usage_payload(renamed); assert normal is not None
        self.assertEqual([g["id"] for g in normal["groups"]], ["中文分组", "English Group"])
        self.assertEqual(normal["groups"][0]["windows"][1], {"window": "weekly", "remaining_percent": 85.0157, "reset_at": _epoch("2026-12-27T07:22:13Z")})
        invalid_full = json.loads(_fixture("usage_malformed_buckets.json"))
        invalid_full["command"]["data"]["groups"] = [
            {"id": "Allowed Chinese 分组", "buckets": [
                {"window": "5h", "remaining_fraction": 0.5, "reset_time": "2026-12-21T20:00:00Z"},
                {"window": "weekly", "remaining_fraction": 1},
            ]},
            {"id": "Invalid String", "buckets": [{"window": "weekly", "remaining_fraction": 1, "reset_time": "invalid"}]},
            {"id": "Invalid Bool", "buckets": [{"window": "5h", "remaining_fraction": 1, "reset_time": True}]},
            {"id": "Keep Earlier", "buckets": [
                {"window": "5h", "remaining_fraction": 0.4, "reset_time": "2026-12-21T21:00:00Z"},
                {"window": "5h", "remaining_fraction": 1, "reset_time": "invalid"},
            ]},
        ]
        cleaned_full = agy_quota.parse_usage_payload(invalid_full); assert cleaned_full is not None
        self.assertEqual([g["id"] for g in cleaned_full["groups"]], ["Allowed Chinese 分组", "Keep Earlier"])
        self.assertEqual(cleaned_full["groups"][0]["windows"], [{"window": "5h", "remaining_percent": 50.0, "reset_at": _epoch("2026-12-21T20:00:00Z")}, {"window": "weekly", "remaining_percent": 100.0, "reset_at": None}])
        self.assertEqual(cleaned_full["groups"][1]["windows"], [{"window": "5h", "remaining_percent": 40.0, "reset_at": _epoch("2026-12-21T21:00:00Z")}])
        valid = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": []}}}
        self.assertEqual(agy_quota.parse_usage_payload(valid), {"remaining_percent": None, "reset_at": None, "groups": []})
        for bad in ([], {**valid, "status": "FAILURE"}, {**valid, "status": "success"}, {**valid, "command": {"name": "chat", "data": {"groups": []}}}, {**valid, "command": {"name": "usage"}}, {**valid, "command": "usage"}, {**valid, "command": {"name": "usage", "data": {"groups": "broken"}}}):
            self.assertIsNone(agy_quota.parse_usage_payload(bad))
        for raw in (b"", b"not-json", b"\xff\xfe"): self.assertIsNone(agy_quota.parse_usage_json(raw))
class AgyQuotaResolutionAndSubprocessTests(unittest.TestCase):
    def test_cwd_workspace_config_trusted_path_and_windows_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve(); workspace, trusted = root / "workspace", root / "trusted_bin"
            (workspace / ".baton").mkdir(parents=True); trusted.mkdir()
            name = "agy.exe" if sys.platform == "win32" else "agy"
            trusted_exe, planted = trusted / name, workspace / name
            trusted_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8"); planted.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            for extra in ("agy", "agy.exe", "agy.cmd"): (workspace / extra).write_text("project-local program", encoding="utf-8")
            (workspace / ".baton" / "baton.toml").write_text(
                f'[providers.agy_sub]\ncommand = ["{planted.as_posix()}", "usage", "--output-format", "json"]\n', encoding="utf-8")
            if os.name != "nt": trusted_exe.chmod(0o755); planted.chmod(0o755)
            spawned: list[list[str]] = []
            def fake_popen(cmd, **kwargs): spawned.append(list(cmd)); return FakeProcess(_fixture("usage_multi_group.json"))
            old_cwd = Path.cwd(); os.chdir(workspace)
            try:
                env = {"LOCALAPPDATA": str(root / "empty-localappdata")}
                with patch.dict(os.environ, {**env, "PATH": os.pathsep.join(["", ".", "relative-bin"])}, clear=False), \
                     patch.object(agy_quota, "_fallback_candidates", return_value=[]), patch.object(agy_quota.subprocess, "Popen", new=fake_popen):
                    untrusted = agy_quota.resolve_agy_executable(); failed = agy_quota.AgyQuotaCache().read()
                with patch.object(agy_quota, "_fallback_candidates", return_value=[]):
                    resolved = agy_quota.resolve_agy_executable(env={**env, "PATH": os.pathsep.join(["", ".", str(trusted)])})
            finally: os.chdir(old_cwd)
            self.assertIsNone(untrusted)
            self.assertEqual((spawned, failed["sync_failed"], failed["groups"]), ([], True, []))
            self.assertEqual(Path(resolved).resolve(), trusted_exe.resolve())
            both, shim_only, local_app = root / "both", root / "shim_only", root / "local_appdata"
            both.mkdir(); shim_only.mkdir(); native, shim = both / "agy.exe", both / "agy.cmd"
            native.write_bytes(b"MZ-native"); shim.write_text("@echo off\r\n", encoding="utf-8")
            fallback_exe = local_app / "agy" / "bin" / "agy.exe"; fallback_exe.parent.mkdir(parents=True); fallback_exe.write_bytes(b"MZ-fallback")
            (shim_only / "agy.cmd").write_text("@echo off\r\n", encoding="utf-8")
            if os.name != "nt":
                for path in (native, shim, fallback_exe, shim_only / "agy.cmd"): path.chmod(0o755)
            with patch.object(agy_quota, "_is_windows", return_value=True):
                preferred = agy_quota.resolve_agy_executable(env={"PATH": str(both), "LOCALAPPDATA": str(root / "missing_local")})
                fallback = agy_quota.resolve_agy_executable(env={"PATH": str(shim_only), "LOCALAPPDATA": str(local_app)})
            self.assertEqual((Path(preferred).resolve(), Path(fallback).resolve()), (native.resolve(), fallback_exe.resolve()))
    def test_fixed_command_hardened_options_stdout_cap_and_nonzero_exit(self) -> None:
        spawned: list[tuple[list[str], dict[str, object]]] = []
        def fake_popen(cmd, **kwargs):
            spawned.append((list(cmd), dict(kwargs))); return FakeProcess(_fixture("usage_multi_group.json"))
        executable = str(Path(tempfile.gettempdir()) / "private-bin" / "agy")
        with _spawn_patch(fake_popen, exe=executable): result = agy_quota.AgyQuotaCache().read()
        self.assertFalse(result["sync_failed"])
        argv, kwargs = spawned[0]
        self.assertEqual((argv, kwargs["shell"], kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]),
                         ([executable, "usage", "--output-format", "json"], False, subprocess.DEVNULL, subprocess.PIPE, subprocess.DEVNULL))
        self.assertIn(kwargs["cwd"], {str(Path.home()), tempfile.gettempdir()})
        if sys.platform == "win32": self.assertTrue(kwargs["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else: self.assertIs(kwargs["start_new_session"], True); self.assertNotIn("creationflags", kwargs)
        self.assertNotIn(executable, json.dumps(result))
        windows_options = agy_quota._process_creation_options("win32")
        self.assertEqual(windows_options, {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)})
        with patch.object(agy_quota, "_process_creation_options", return_value=windows_options), _spawn_patch(fake_popen, exe="/trusted/agy"):
            agy_quota.AgyQuotaCache().read()
        self.assertEqual(spawned[1][1]["creationflags"], windows_options["creationflags"])
        self.assertEqual(agy_quota.MAX_STDOUT_BYTES, 64 * 1024)
        process = FakeProcess(_fixture("usage_multi_group.json") + b" " * (80 * 1024))
        with _spawn_patch(lambda cmd, **kwargs: process), patch.object(cli_runner, "kill_process_tree") as kill_tree:
            capped = agy_quota.AgyQuotaCache().read()
        kill_tree.assert_not_called()
        self.assertEqual((capped["sync_failed"], len(capped["groups"]), process.stdout.bytes_read, process.stdout.closed),
                         (False, 2, agy_quota.MAX_STDOUT_BYTES, True))
        with _spawn_patch(lambda cmd, **kwargs: FakeProcess(_fixture("usage_multi_group.json"), exit_code=2)):
            failed = agy_quota.AgyQuotaCache().read()
        self.assertEqual((failed["sync_failed"], failed["groups"], failed["remaining_percent"]), (True, [], None))
class AgyQuotaCacheTests(unittest.TestCase):
    def _threaded(self, count: int, reader):
        results: list[object] = [None] * count; errors: list[BaseException] = []; barrier = threading.Barrier(count)
        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=5); results[index] = reader()
            except BaseException as exc: errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(count)]
        for thread in threads: thread.start()
        return threads, results, errors
    def test_ten_concurrent_first_reads_spawn_once_and_release_locks_while_running(self) -> None:
        cache = agy_quota.AgyQuotaCache(); started, release = threading.Event(), threading.Event()
        spawned: list[list[str]] = []; spawn_lock = threading.Lock()
        def fake_popen(cmd, **kwargs):
            with spawn_lock: spawned.append(list(cmd))
            return FakeProcess(_fixture("usage_multi_group.json"), wait_started=started, wait_release=release)
        with _spawn_patch(fake_popen, exe="/trusted/private/agy"):
            threads, results, errors = self._threaded(10, cache.read)
            self.assertTrue(started.wait(5.0), "subprocess did not start"); time.sleep(0.05)
            acquired_cache_lock = cache._condition.acquire(timeout=0.5)
            if acquired_cache_lock: cache._condition.release()
            config_lock = threading.Lock(); acquired_config_lock = config_lock.acquire(timeout=0.5)
            if acquired_config_lock: config_lock.release()
            remote_during_fetch = cache.read(refresh=True, allow_spawn=False); spawns_during = len(spawned); release.set()
            for thread in threads:
                thread.join(timeout=5); self.assertFalse(thread.is_alive(), "waiter thread did not wake")
        self.assertEqual((errors, len(spawned), spawns_during, remote_during_fetch["groups"]), ([], 1, 1, []))
        self.assertTrue(acquired_cache_lock and acquired_config_lock)
        for result in results:
            assert result is not None
            self.assertEqual((result["sync_failed"], result["provider"], result["source"], len(result["groups"])),
                             (False, "agy_sub", "official_cli", 2))
            self.assertAlmostEqual(result["remaining_percent"], 79.3924, places=4)
            self.assertNotIn("/trusted/private/agy", json.dumps(result))
    def test_success_ttl_and_refresh_debounce(self) -> None:
        clock, spawns = FakeClock(), 0
        def fake_popen(cmd, **kwargs):
            nonlocal spawns
            spawns += 1; return FakeProcess(_payload(0.2 + 0.1 * spawns))
        cache = agy_quota.AgyQuotaCache()
        with _clock_patch(clock), _spawn_patch(fake_popen):
            first = cache.read(); self.assertEqual((spawns, first["fetched_at"]), (1, 1_700_000_000))
            self.assertAlmostEqual(first["remaining_percent"], 30.0)
            clock.monotonic_now = 159.9; self.assertAlmostEqual(cache.read()["remaining_percent"], 30.0); self.assertEqual(spawns, 1)
            clock.monotonic_now, clock.wall_now = 160.0, 1_700_000_010
            expired = cache.read(); self.assertEqual((spawns, expired["fetched_at"]), (2, 1_700_000_010))
            self.assertAlmostEqual(expired["remaining_percent"], 40.0)
            clock.monotonic_now = 164.9; self.assertAlmostEqual(cache.read(refresh=True)["remaining_percent"], 40.0); self.assertEqual(spawns, 2)
            clock.monotonic_now, clock.wall_now = 165.0, 1_700_000_020
            refreshed = cache.read(refresh=True); self.assertEqual((spawns, refreshed["fetched_at"]), (3, 1_700_000_020))
            self.assertAlmostEqual(refreshed["remaining_percent"], 50.0)
    def test_refresh_singleflights_six_second_round_and_allows_new_refresh(self) -> None:
        clock, spawns = FakeClock(), 0; started, release = threading.Event(), threading.Event()
        def fake_popen(cmd, **kwargs):
            nonlocal spawns
            spawns += 1; fraction = (0.3, 0.7, 0.9)[spawns - 1] if spawns <= 3 else 0.7
            return FakeProcess(_payload(fraction), wait_started=started if spawns > 1 else None,
                               wait_release=release if spawns > 1 else None)
        cache = agy_quota.AgyQuotaCache()
        with _clock_patch(clock), _spawn_patch(fake_popen):
            self.assertAlmostEqual(cache.read()["remaining_percent"], 30.0); clock.monotonic_now = 106.0
            threads, results, errors = self._threaded(6, lambda: cache.read(refresh=True))
            self.assertTrue(started.wait(5.0)); time.sleep(0.05)
            clock.monotonic_now, clock.wall_now = 112.0, 1_700_000_060.0; release.set()
            for thread in threads: thread.join(timeout=5); self.assertFalse(thread.is_alive())
            self.assertEqual((errors, spawns), ([], 2))
            for result in results:
                assert result is not None
                self.assertEqual((result["sync_failed"], result["fetched_at"]), (False, 1_700_000_060))
                self.assertAlmostEqual(result["remaining_percent"], 70.0)
            self.assertEqual(len({json.dumps(r, sort_keys=True) for r in results}), 1)
            self.assertAlmostEqual(cache.read(refresh=True)["remaining_percent"], 90.0); self.assertEqual(spawns, 3)
    def test_timeout_kills_process_tree_and_releases_all_waiters(self) -> None:
        started, gate = threading.Event(), threading.Event(); processes: list[FakeProcess] = []
        class TimeoutProcess(FakeProcess):
            def wait(self, timeout: float | None = None) -> int:
                self.waits.append(timeout)
                if len(self.waits) == 1:
                    started.set(); gate.wait(2.0); raise subprocess.TimeoutExpired(["agy", "usage"], timeout)
                return self.returncode or -9
        def fake_popen(cmd, **kwargs):
            process = TimeoutProcess(b"", pid=777); processes.append(process); return process
        cache = agy_quota.AgyQuotaCache()
        with _spawn_patch(fake_popen), patch.object(cli_runner, "kill_process_tree") as kill_tree:
            threads, results, errors = self._threaded(4, cache.read)
            try: self.assertTrue(started.wait(5.0)); time.sleep(0.05)
            finally: gate.set()
            for thread in threads:
                thread.join(timeout=5); self.assertFalse(thread.is_alive(), "waiter did not wake after timeout")
            self.assertEqual((agy_quota.FETCH_TIMEOUT_SEC, len(processes), processes[0].waits[0]), (8.0, 1, 8.0))
            kill_tree.assert_called_once_with(777); self.assertEqual(errors, [])
            for result in results:
                assert result is not None
                self.assertTrue(result["sync_failed"])
                self.assertEqual((result["groups"], result["remaining_percent"], result["source"]), ([], None, "none"))
            self.assertTrue(cache.read(refresh=True)["sync_failed"]); self.assertEqual(len(processes), 1)
    def test_failure_negative_cache_preserves_last_snapshot_and_recovers(self) -> None:
        clock, spawns = FakeClock(), 0; outputs = [_payload(0.6), b"not-json", _payload(0.9)]
        def fake_popen(cmd, **kwargs):
            nonlocal spawns
            output, spawns = outputs[spawns], spawns + 1; return FakeProcess(output)
        cache = agy_quota.AgyQuotaCache()
        with _clock_patch(clock), _spawn_patch(fake_popen):
            first = cache.read(); self.assertAlmostEqual(first["remaining_percent"], 60.0)
            old_groups = json.loads(json.dumps(first["groups"])); clock.monotonic_now, clock.wall_now = 161.0, 1_700_000_100
            failed = cache.read(refresh=True); self.assertEqual(spawns, 2); self.assertTrue(failed["sync_failed"])
            self.assertEqual((failed["source"], failed["remaining_percent"], failed["groups"], failed["fetched_at"]),
                             ("official_cli", 60.0, old_groups, 1_700_000_000))
            clock.monotonic_now = 190.9; still_old = cache.read(refresh=True); self.assertEqual(spawns, 2); self.assertTrue(still_old["sync_failed"])
            self.assertEqual((still_old["groups"], still_old["fetched_at"]), (old_groups, 1_700_000_000))
            clock.monotonic_now, clock.wall_now = 191.0, 1_700_000_200; recovered = cache.read(refresh=True)
            self.assertEqual((spawns, recovered["sync_failed"], recovered["remaining_percent"], recovered["fetched_at"]),
                             (3, False, 90.0, 1_700_000_200))
            self.assertNotEqual(recovered["groups"], old_groups)
        clock, spawns = FakeClock(50.0), 0
        def failing_then_ok(cmd, **kwargs):
            nonlocal spawns
            spawns += 1; return FakeProcess(_payload(0.8), exit_code=2) if spawns == 1 else FakeProcess(_payload(0.4))
        cache = agy_quota.AgyQuotaCache()
        with _clock_patch(clock), _spawn_patch(failing_then_ok):
            failed = cache.read(); self.assertEqual((spawns, failed["sync_failed"], failed["source"], failed["groups"]), (1, True, "none", []))
            self.assertIsNone(failed["fetched_at"]); clock.monotonic_now = 79.9
            self.assertEqual((spawns, cache.read(refresh=True)["sync_failed"]), (1, True)); clock.monotonic_now = 80.0
            recovered = cache.read(refresh=True); self.assertEqual((spawns, recovered["sync_failed"]), (2, False))
            self.assertAlmostEqual(recovered["remaining_percent"], 40.0)
    def test_allow_spawn_false_only_returns_cache_and_zero_window_derives_no_cooldown(self) -> None:
        clock, spawns = FakeClock(), 0
        def fake_popen(cmd, **kwargs):
            nonlocal spawns
            spawns += 1; return FakeProcess(_fixture("usage_malformed_buckets.json"))
        cache = agy_quota.AgyQuotaCache()
        with _clock_patch(clock), _spawn_patch(fake_popen):
            cold = cache.read(refresh=True, allow_spawn=False)
            self.assertEqual((spawns, cold["groups"], cold["source"], cold["remaining_percent"]), (0, [], "none", None))
            local = cache.read(); self.assertEqual((spawns, local["sync_failed"], local["remaining_percent"]), (1, False, 0.0))
            self.assertIsNone(local["cooldown_until"])
            self.assertEqual((local["requests"], local["monthly_cost_usd"], local["unlimited"]), (None, None, False))
            clock.monotonic_now = 500.0; cached = cache.read(refresh=True, allow_spawn=False)
            self.assertEqual((spawns, cached["sync_failed"], cached["groups"], cached["remaining_percent"]),
                             (1, False, local["groups"], 0.0))
