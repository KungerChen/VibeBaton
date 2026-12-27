"""Wave 1 security & bug regression tests for web server, domain, redaction, MCP, and HTTP transport."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from tests.test_panel_case_export import _seed_panel_run
from vibebaton import (
    brainstorm,
    case_export,
    credentials,
    guided_session,
    http_provider,
    mcp_server,
    model_catalog,
    panel,
    presets,
    pricing,
    web_server,
)
from vibebaton.config import NotificationSettings, PricingSettings, ProviderConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


def _link_dir(link_path: Path, target_dir: Path) -> None:
    if sys.platform == "win32":
        from _winapi import CreateJunction

        CreateJunction(str(target_dir), str(link_path))
    else:
        os.symlink(target_dir, link_path, target_is_directory=True)


@contextmanager
def _file_symlink(link_path: Path, target_file: Path) -> Iterator[None]:
    """Create a real file symlink when permitted, or simulate Path symlink semantics on unprivileged Win32."""
    try:
        os.symlink(target_file, link_path)
    except OSError:
        # Unprivileged Windows fallback: write a placeholder and simulate symlink resolution to target_file.
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if not link_path.exists():
            link_path.write_text("LINK_PLACEHOLDER", encoding="utf-8")
        real_is_symlink = Path.is_symlink
        real_resolve = Path.resolve
        norm_link = os.path.normcase(str(real_resolve(link_path)))
        resolved_target = real_resolve(target_file)

        def fake_is_symlink(self: Path) -> bool:
            try:
                if os.path.normcase(str(self.absolute())) == norm_link:
                    return True
            except OSError:
                pass
            return real_is_symlink(self)

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            try:
                if os.path.normcase(str(self.absolute())) == norm_link:
                    return real_resolve(target_file, strict=strict)
            except OSError:
                pass
            return real_resolve(self, strict=strict)

        try:
            with (
                patch.object(Path, "is_symlink", fake_is_symlink),
                patch.object(Path, "resolve", fake_resolve),
            ):
                yield
        finally:
            link_path.unlink(missing_ok=True)
    else:
        try:
            yield
        finally:
            link_path.unlink(missing_ok=True)


class TestItem1WorkspacePickerInjection(unittest.TestCase):
    """Defect 1: Command/script injection in _pick_workspace_directory."""

    def test_macos_osascript_passes_initial_dir_via_argv_not_interpolated(self) -> None:
        malicious = Path('/tmp/proj" & do shell script "touch /tmp/pwned" & "')
        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="/Users/alice/ok\n", stderr="")
        with (
            patch.object(web_server.sys, "platform", "darwin"),
            patch.object(web_server.subprocess, "run", return_value=fake_proc) as mock_run,
        ):
            picked = web_server._pick_workspace_directory(malicious)

        self.assertEqual(picked, "/Users/alice/ok")
        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[0], "osascript")
        self.assertEqual(cmd[1], "-e")
        self.assertIn("on run argv", cmd[2])
        self.assertIn("item 1 of argv", cmd[2])
        self.assertNotIn("do shell script", cmd[2])
        self.assertEqual(cmd[3], str(malicious))

    def test_windows_powershell_fallback_passes_initial_dir_via_env_fixing_smart_quote_breakout(self) -> None:
        # U+2019 RIGHT SINGLE QUOTATION MARK breaks out of PowerShell single-quoted literals.
        malicious = Path("C:\\Projects\\Bob\u2019s; Start-Process calc.exe; \u2019")
        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="C:\\Safe\\Picked\r\n", stderr="")
        with (
            patch.object(web_server.sys, "platform", "win32"),
            patch.dict(sys.modules, {"tkinter": None}),
            patch.object(web_server.subprocess, "run", return_value=fake_proc) as mock_run,
        ):
            picked = web_server._pick_workspace_directory(malicious)

        self.assertEqual(picked, "C:\\Safe\\Picked")
        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        kwargs = mock_run.call_args.kwargs
        ps_command = cmd[cmd.index("-Command") + 1]
        self.assertIn("$env:VIBEBATON_INITIAL_DIR", ps_command)
        self.assertNotIn("calc.exe", ps_command)
        self.assertNotIn("\u2019", ps_command)
        self.assertEqual(kwargs["env"]["VIBEBATON_INITIAL_DIR"], str(malicious))


class TestOpenLocalPathNeverExecutes(unittest.TestCase):
    """The Open button on a model-written script or launcher must reveal it in Explorer, never run it by association."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _open(self, name: str, *, platform: str = "win32", pathext: str = ".COM;.EXE;.BAT;.CMD", reveal: bool = False):
        target = self.root / name
        if not target.exists():
            target.write_text("x", encoding="utf-8")
        with (
            patch.object(web_server.sys, "platform", platform),
            patch.dict(os.environ, {"PATHEXT": pathext}),
            patch.object(web_server.os, "startfile", create=True) as startfile,
            patch.object(web_server.subprocess, "Popen") as popen,
        ):
            web_server._open_local_path(target, reveal=reveal)
        return target, startfile, popen

    def test_windows_reveals_executable_files_instead_of_starting_them(self) -> None:
        expected_explorer = web_server.windows_system_binary("explorer")
        for name in ("run.bat", "RUN.CMD", "tool.exe", "app.com", "script.js", "macro.VBS", "page.hta", "link.lnk",
                     "site.url", "setup.msi", "prof.ps1", "keys.reg", "boot.appref-ms"):
            with self.subTest(name=name):
                target, startfile, popen = self._open(name)
                startfile.assert_not_called()
                popen.assert_called_once_with([expected_explorer, f"/select,{target}"], shell=False)

    def test_windows_honours_pathext_entries(self) -> None:
        expected_explorer = web_server.windows_system_binary("explorer")
        target, startfile, popen = self._open("tool.py", pathext=".COM;.EXE;.PY")
        startfile.assert_not_called()
        popen.assert_called_once_with([expected_explorer, f"/select,{target}"], shell=False)
        target, startfile, popen = self._open("tool.py", pathext=".COM;.EXE")
        startfile.assert_called_once_with(str(target))
        popen.assert_not_called()

    def test_windows_reveals_archive_help_and_addin_launchers(self) -> None:
        # .pyz runs through py.exe, .chm through hh.exe and .xll loads as an Excel add-in DLL.
        expected_explorer = web_server.windows_system_binary("explorer")
        for name in ("check.pyz", "check.pyzw", "mod.pyc", "help.chm", "addin.xll", "snap.msc",
                     "x.settingcontent-ms", "lib.library-ms", "q.search-ms", "fix.diagcab", "pkg.appinstaller",
                     "pkg.msix", "pkg.appx"):
            with self.subTest(name=name):
                target, startfile, popen = self._open(name)
                startfile.assert_not_called()
                popen.assert_called_once_with([expected_explorer, f"/select,{target}"], shell=False)

    def test_windows_still_opens_documents_and_directories(self) -> None:
        for name in ("notes.txt", "diagram.png", "report.html"):
            with self.subTest(name=name):
                target, startfile, popen = self._open(name)
                startfile.assert_called_once_with(str(target))
                popen.assert_not_called()
        folder = self.root / "folder.bat"
        folder.mkdir()
        target, startfile, popen = self._open("folder.bat")
        startfile.assert_called_once_with(str(target))
        popen.assert_not_called()
        target, startfile, popen = self._open("notes.txt", reveal=True)
        startfile.assert_not_called()
        popen.assert_called_once_with(["explorer", f"/select,{target}"], shell=False)

    def test_macos_and_linux_are_unchanged(self) -> None:
        target, _, popen = self._open("run.bat", platform="darwin")
        popen.assert_called_once_with(["open", str(target)], shell=False)
        target, _, popen = self._open("run.bat", platform="linux")
        popen.assert_called_once_with(["xdg-open", str(target)], shell=False)


class TestItem2SymlinkAndPathTraversal(GuidedApiTestCase):
    """Defect 2: Symlink overwrite & path traversal across brainstorm, guided_session, panel, web, MCP, presets."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def test_confirm_blueprint_rejects_symlinked_baton_dir_and_rfc_file(self) -> None:
        outside_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        victim = outside_dir / "00_RFC.md"
        victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")

        repo_a = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        _link_dir(repo_a / ".baton", outside_dir)
        with self.assertRaises(ValueError):
            brainstorm.confirm_blueprint(repo_a, "# New RFC\n\n## Goals\n- Test\n")
        self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

        repo_b = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (repo_b / ".baton").mkdir()
        with _file_symlink(repo_b / ".baton" / "00_RFC.md", victim):
            with self.assertRaises(ValueError):
                brainstorm.confirm_blueprint(repo_b, "# New RFC\n\n## Goals\n- Test\n")
        self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

    def test_guided_session_rejects_symlinks_catches_recursion_and_caps_size(self) -> None:
        outside_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        external_session = outside_dir / "session.json"
        external_session.write_text('{"active_stage": "signoff"}', encoding="utf-8")

        # 1. Directory link at .baton/guided escaping repo
        repo_link = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (repo_link / ".baton").mkdir()
        _link_dir(repo_link / ".baton" / "guided", outside_dir)
        for fn in (
            lambda: guided_session.load_session(repo_link),
            lambda: guided_session.save_session(repo_link, guided_session.default_session()),
            lambda: guided_session.reset_session(repo_link),
        ):
            with self.assertRaises(ValueError):
                fn()
        self.assertEqual(external_session.read_text(encoding="utf-8"), '{"active_stage": "signoff"}')

        # 2. File symlink at session.json
        repo_file_link = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (repo_file_link / ".baton" / "guided").mkdir(parents=True)
        with _file_symlink(repo_file_link / ".baton" / "guided" / "session.json", external_session):
            for fn in (
                lambda: guided_session.load_session(repo_file_link),
                lambda: guided_session.save_session(repo_file_link, guided_session.default_session()),
                lambda: guided_session.reset_session(repo_file_link),
            ):
                with self.assertRaises(ValueError):
                    fn()
        self.assertEqual(external_session.read_text(encoding="utf-8"), '{"active_stage": "signoff"}')

        # 3. Deeply nested JSON (RecursionError) yields default_session() and 200 on HTTP GET
        session_file = self.repo / ".baton" / "guided" / "session.json"
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text("[" * 4000 + "]" * 4000, encoding="utf-8")
        self.assertEqual(guided_session.load_session(self.repo), guided_session.default_session())
        status, body = self._get("/api/guided/session")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["session"], guided_session.default_session())

        # 4. Oversized session.json (> 2 MiB) yields default_session()
        session_file.write_bytes(b'{"active_stage": "setup", "pad": "' + (b"x" * (2 * 1024 * 1024 + 64)) + b'"}')
        self.assertEqual(guided_session.load_session(self.repo), guided_session.default_session())

    def test_panel_load_template_rejects_absolute_dotdot_and_symlinks(self) -> None:
        outside_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        secret = outside_dir / "secret.md"
        secret.write_text("TOP_SECRET_TEMPLATE", encoding="utf-8")

        for bad_prompt in (
            str(secret),
            "../" + secret.name,
            "prompts/../../secret.md",
            "/etc/passwd",
        ):
            with self.subTest(prompt=bad_prompt), self.assertRaises(ValueError):
                panel._load_template(bad_prompt, self.repo)

        _link_dir(self.repo / "linked_prompts", outside_dir)
        try:
            with self.assertRaises(ValueError):
                panel._load_template("linked_prompts/secret.md", self.repo)
        finally:
            if sys.platform == "win32":
                os.rmdir(self.repo / "linked_prompts")
            else:
                (self.repo / "linked_prompts").unlink()

        (self.repo / "prompts").mkdir(exist_ok=True)
        with _file_symlink(self.repo / "prompts" / "evil.md", secret):
            with self.assertRaises(ValueError):
                panel._load_template("prompts/evil.md", self.repo)

    def test_web_server_request_changes_read_run_plan_and_finalize_revise_symlinks(self) -> None:
        outside_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        secret_file = outside_dir / "secret.md"
        secret_file.write_text("# Secret Outside Repo\n", encoding="utf-8")

        # 1. _read_run_plan rejects outside repo and symlinked plan_path
        outside_plan = outside_dir / "plan.json"
        outside_plan.write_text(
            json.dumps({"rfc_version": "v1", "complexity_tier": "S", "milestones": []}),
            encoding="utf-8",
        )
        self.assertIsNone(web_server._read_run_plan({"repo_path": str(self.repo), "plan_path": str(outside_plan)}))
        with _file_symlink(self.repo / "linked_plan.json", outside_plan):
            self.assertIsNone(
                web_server._read_run_plan({"repo_path": str(self.repo), "plan_path": str(self.repo / "linked_plan.json")})
            )

        # 2. _post_run_finalize (revise) rejects symlinked revisions.md without touching external target
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        run_dir = self.repo / ".baton" / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        victim_rev = outside_dir / "revisions_target.md"
        victim_rev.write_text("UNCHANGED", encoding="utf-8")
        with _file_symlink(run_dir / "revisions.md", victim_rev):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "revise", "note": "Injected note"})
        self.assertEqual(status, 400, body)
        self.assertEqual(victim_rev.read_text(encoding="utf-8"), "UNCHANGED")
        self.store.update_run_status(run_id, RunStatus.COMPLETED)

        # 3. _request_changes rejects rfc_snapshot_path / rfc_path escaping run_dir / repo
        status_start, started = self._post(
            "/api/runs/start",
            {"rfc_markdown": "# Lineage RFC\n\nBody.\n", "launch_request_id": "sec-req-changes"},
        )
        self.assertEqual(status_start, 201, started)
        l_run_id = started["run_id"]
        _git(self.repo, "checkout", "-q", f"baton/runs/{l_run_id}")
        (self.repo / "work.txt").write_text("ok\n", encoding="utf-8")
        _git(self.repo, "add", "-f", "--", "work.txt")
        _git(self.repo, "commit", "-q", "-m", "work")
        sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self.store.set_run_result_sha(l_run_id, sha)
        # Simulated pre-contract completion with no reviewed candidate.
        fx.legacy_sample(self.store, l_run_id)
        self.store.update_run_status(l_run_id, RunStatus.READY_FOR_FINAL_GATE)

        with self.store._connect() as conn:
            conn.execute(
                "UPDATE runs SET rfc_snapshot_path = ? WHERE id = ?",
                (str(secret_file), l_run_id),
            )
        status_rc1, body_rc1 = self._post(f"/api/runs/{l_run_id}/request-changes", {"note": "Try read secret"})
        self.assertEqual(status_rc1, 400, body_rc1)

        with self.store._connect() as conn:
            conn.execute(
                "UPDATE runs SET rfc_snapshot_path = NULL, rfc_path = ? WHERE id = ?",
                (str(secret_file), l_run_id),
            )
        status_rc2, body_rc2 = self._post(f"/api/runs/{l_run_id}/request-changes", {"note": "Try read secret 2"})
        self.assertEqual(status_rc2, 400, body_rc2)

    def test_mcp_start_and_presets_load_preset_validation(self) -> None:
        outside_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        outside_rfc = outside_dir / "outside_rfc.md"
        outside_rfc.write_text("# Outside\n", encoding="utf-8")
        outside_plan = outside_dir / "outside_plan.json"
        outside_plan.write_text("{}", encoding="utf-8")
        valid_rfc = self.repo / "00_RFC.md"
        valid_rfc.write_text("# Valid\n", encoding="utf-8")

        mcp = VibeBatonMCPServer(default_repo=self.repo)
        with patch.object(mcp_server, "_spawn_detached_daemon", return_value=9999):
            # Reject absolute outside RFC, relative .. RFC, directory RFC
            for bad_rfc in (str(outside_rfc), f"../{outside_rfc.name}", "."):
                with self.subTest(rfc=bad_rfc), self.assertRaises((ValueError, FileNotFoundError)):
                    mcp.dispatch_tool("baton_start", {"repo_path": str(self.repo), "rfc_path": bad_rfc})

            # Reject plan_path outside repo
            with self.assertRaises(ValueError):
                mcp.dispatch_tool(
                    "baton_start",
                    {"repo_path": str(self.repo), "rfc_path": "00_RFC.md", "plan_path": str(outside_plan)},
                )

            # Reject invalid mode & invalid model_overrides
            with self.assertRaises(ValueError):
                mcp.dispatch_tool(
                    "baton_start",
                    {"repo_path": str(self.repo), "rfc_path": "00_RFC.md", "mode": "bogus"},
                )
            for bad_overrides in (["not_a_dict"], {"bulk_worker": 123}):
                with self.subTest(overrides=bad_overrides), self.assertRaises(ValueError):
                    mcp.dispatch_tool(
                        "baton_start",
                        {"repo_path": str(self.repo), "rfc_path": "00_RFC.md", "model_overrides": bad_overrides},
                    )

        # presets.load_preset explicit path suffix & directory containment + symlink rejection
        with self.assertRaises(ValueError):
            mcp.dispatch_tool("baton_list_presets", {"directory": str(outside_dir)})
        non_preset = outside_dir / "not_a_preset.json"
        non_preset.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            presets.load_preset(non_preset)

        outside_preset = outside_dir / "evil.baton.json"
        outside_preset.write_text(json.dumps(presets.load_preset("starter_2tier").to_dict()), encoding="utf-8")
        allowed_dir = self.repo / "custom_presets"
        allowed_dir.mkdir()
        with self.assertRaises(ValueError):
            presets.load_preset(outside_preset, directory=allowed_dir)
        with _file_symlink(allowed_dir / "linked.baton.json", outside_preset):
            with self.assertRaises(ValueError):
                presets.load_preset(allowed_dir / "linked.baton.json", directory=allowed_dir)


class TestItem3WebServerCsrfLocksAndErrors(GuidedApiTestCase):
    """Defect 3: Empty-body CSRF, Sec-Fetch-Site, read-only GET /api/lineup-profiles, locks & error handling."""

    def setUp(self) -> None:
        super().setUp()
        # Constructors without credentials_path must also start with remote access off.
        self.enterContext(patch.object(Path, "home", return_value=self.credentials_path.parent))

    def test_empty_body_non_json_content_type_rejected_415_while_omitted_ct_succeeds(self) -> None:
        # Omitted Content-Type with empty body on optional-body POST still works
        req_ok = Request(
            self.base + "/api/guided/session/reset",
            data=None,
            headers={"Origin": self.DEV_ORIGIN},
            method="POST",
        )
        status_ok, _, _ = self._request(req_ok)
        self.assertEqual(status_ok, 200)

        # HTML form Content-Types with Content-Length: 0 must be rejected with 415!
        for ct in (
            "application/x-www-form-urlencoded",
            "text/plain",
            "multipart/form-data; boundary=---xyz",
        ):
            with self.subTest(content_type=ct):
                req_bad = Request(
                    self.base + "/api/guided/session/reset",
                    data=b"",
                    headers={"Content-Type": ct},
                    method="POST",
                )
                status_bad, _, body_bad = self._request(req_bad)
                self.assertEqual(status_bad, 415, body_bad)
                self.assertIn("application/json", body_bad["error"])

    def test_sec_fetch_site_cross_site_blocked_bound_host_allowed_and_wildcard_url(self) -> None:
        # Cross-site Sec-Fetch-Site without allowed Origin is blocked with 403
        req_cross = Request(
            self.base + "/api/guided/session/reset",
            data=b"{}",
            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            method="POST",
        )
        status_cross, _, body_cross = self._request(req_cross)
        self.assertEqual(status_cross, 403, body_cross)
        self.assertIn("Cross-origin", body_cross["error"])

        # Cross-site Sec-Fetch-Site WITH allowed loopback Origin (e.g. Vite dev server) succeeds
        req_vite = Request(
            self.base + "/api/guided/session/reset",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Sec-Fetch-Site": "cross-site",
                "Origin": "http://localhost:5173",
            },
            method="POST",
        )
        status_vite, _, _ = self._request(req_vite)
        self.assertEqual(status_vite, 200)

        # A page served by an explicitly bound host is same-origin with its own Host header; other ports are not
        self.assertTrue(web_server._allowed_origin("http://192.168.1.50:7860", "192.168.1.50:7860"))
        self.assertFalse(web_server._allowed_origin("http://192.168.1.99:7860", "192.168.1.50:7860"))
        self.assertFalse(web_server._allowed_origin("http://192.168.1.50:3000", "192.168.1.50:7860"))
        self.assertFalse(web_server._allowed_origin("http://192.168.1.50:7860", "0.0.0.0"))

        # VibeBatonWebServer.url maps 0.0.0.0 -> 127.0.0.1 (a non-loopback bind needs the explicit opt-in)
        with patch.dict(os.environ, {"VIBEBATON_ALLOW_REMOTE": "1"}), patch("sys.stderr", new=io.StringIO()):
            ui = web_server.VibeBatonWebServer(
                self.repo, host="0.0.0.0", port=0, credentials_path=self.credentials_path
            )
        self.addCleanup(ui.server.server_close)
        bound_port = ui.server.server_address[1]
        self.assertEqual(ui.url, f"http://127.0.0.1:{bound_port}")

    def test_non_loopback_bind_is_refused_without_opt_in_and_warns_with_it(self) -> None:
        # Any LAN peer can claim Host: 127.0.0.1, so a wildcard or LAN bind would expose the whole write API.
        for host in ("0.0.0.0", "::", "192.168.1.50"):
            with self.subTest(host=host), patch.dict(os.environ):
                os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
                with patch.object(web_server, "create_server") as create:
                    with self.assertRaisesRegex(ValueError, "VIBEBATON_ALLOW_REMOTE"):
                        web_server.VibeBatonWebServer(
                            self.repo, host=host, port=0, credentials_path=self.credentials_path
                        )
                create.assert_not_called()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"VIBEBATON_ALLOW_REMOTE": "1"}), patch("sys.stderr", new=stderr):
            ui = web_server.VibeBatonWebServer(self.repo, host="0.0.0.0", port=0, credentials_path=self.credentials_path)
        self.addCleanup(ui.server.server_close)
        self.assertIn("WARNING", stderr.getvalue())
        for host in ("127.0.0.1", "localhost", "::1", "[::1]"):
            with self.subTest(host=host), patch.dict(os.environ), patch.object(web_server, "create_server") as create:
                os.environ.pop("VIBEBATON_ALLOW_REMOTE", None)
                create.return_value.server_address = ("127.0.0.1", 1)
                web_server.VibeBatonWebServer(
                    self.repo, host=host, port=0, credentials_path=self.credentials_path
                )
                create.assert_called_once()

    def test_every_response_forbids_framing(self) -> None:
        # Clickjacking: a cross-site page must not be able to load Studio in an iframe.
        for path in ("/", "/api/health", "/api/no-such-route", "/favicon.ico"):
            with self.subTest(path=path):
                _, headers, _ = self._request(Request(self.base + path, method="GET"))
                self.assertEqual(headers["X-Frame-Options"], "DENY")
                self.assertEqual(headers["Content-Security-Policy"], "frame-ancestors 'none'")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        _, headers, _ = self._request(Request(
            self.base + "/api/guided/session/reset", method="OPTIONS",
            headers={"Origin": self.DEV_ORIGIN, "Access-Control-Request-Method": "POST"},
        ))
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_explicitly_bound_lan_host_serves_its_own_pages_but_not_other_ports(self) -> None:
        self.server.bound_host = "192.168.1.50"
        lan = "192.168.1.50:7860"

        def post(origin: str) -> tuple[int, Any, Any]:
            return self._request(Request(
                self.base + "/api/guided/session/reset",
                data=b"{}",
                headers={"Content-Type": "application/json", "Host": lan, "Origin": origin},
                method="POST",
            ))

        status, headers, body = post(f"http://{lan}")
        self.assertEqual(status, 200, body)
        self.assertEqual(headers["Access-Control-Allow-Origin"], f"http://{lan}")
        status, headers, body = post("http://192.168.1.50:3000")
        self.assertEqual(status, 403, body)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_get_lineup_profiles_does_not_rewrite_file_on_disk(self) -> None:
        path = self.credentials_path.parent / "lineup_profiles.json"
        raw_json = json.dumps(
            {
                "profiles": [],
                "last_used": {
                    "roles": {"bulk_worker": "dsh_opencode"},
                    "model_overrides": {"bulk_worker": "dsh_opencode:deepseek-v4.1-flash@medium"},
                },
            },
            indent=2,
        ).encode("utf-8")
        path.write_bytes(raw_json)

        status, body = self._get("/api/lineup-profiles")
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["last_used"]["model_overrides"]["bulk_worker"],
            "dsh_opencode:deepseek-v4.1-flash@low",
        )
        self.assertEqual(len(body["corrections"]), 1)
        # Disk file must NOT have been rewritten by GET!
        self.assertEqual(path.read_bytes(), raw_json)

    def test_dismissed_alerts_and_briefing_routes_acquire_locks(self) -> None:
        dismissed_locked_during_read: list[bool] = []
        orig_read_dismissed = web_server._read_dismissed_alerts

        def check_dismissed_lock(path: Path) -> list[str]:
            # A non-reentrant Lock held by current thread cannot be acquired with blocking=False.
            acquired = web_server._DISMISSED_ALERTS_LOCK.acquire(blocking=False)
            if acquired:
                web_server._DISMISSED_ALERTS_LOCK.release()
            dismissed_locked_during_read.append(not acquired)
            return orig_read_dismissed(path)

        with patch.object(web_server, "_read_dismissed_alerts", side_effect=check_dismissed_lock):
            status, _ = self._get("/api/attention/dismissed")
        self.assertEqual(status, 200)
        self.assertEqual(dismissed_locked_during_read, [True])

        briefing_locked_from_other_thread: list[bool] = []
        orig_read_cursors = web_server._read_briefing_cursors

        def check_briefing_lock(path: Path) -> dict[str, Any]:
            other_acquired: list[bool] = []

            def probe_lock() -> None:
                got = web_server._BRIEFING_CURSORS_LOCK.acquire(blocking=False)
                if got:
                    web_server._BRIEFING_CURSORS_LOCK.release()
                other_acquired.append(got)

            t = threading.Thread(target=probe_lock)
            t.start()
            t.join(2)
            briefing_locked_from_other_thread.append(not other_acquired[0])
            return orig_read_cursors(path)

        with patch.object(web_server, "_read_briefing_cursors", side_effect=check_briefing_lock):
            self.assertEqual(self._get("/api/briefing")[0], 200)
            self.assertEqual(self._post("/api/briefing/seen", {})[0], 200)
        self.assertTrue(all(briefing_locked_from_other_thread), briefing_locked_from_other_thread)

    def test_workspace_open_oserror_returns_500_and_put_config_role_bad_toml_returns_400(self) -> None:
        self.server.path_opener = Mock(side_effect=OSError("explorer launch failed"))
        status_open, body_open = self._post("/api/workspace/open", {})
        self.assertEqual(status_open, 500, body_open)
        self.assertIn("error", body_open)

        # Corrupt roles.<role> in baton.toml on disk into a string after initial load so expected["roles"][role_name].update fails
        _ = self.server.loader.current
        self.config_path.write_text('roles = "corrupted"\n[roles.bulk_worker]\nmodel = "old"\n', encoding="utf-8")
        # Wait: invalid TOML raises ValueError (TOMLDecodeError), whereas valid TOML where roles.bulk_worker is a scalar:
        self.config_path.write_text('[roles]\nbulk_worker = "scalar_not_table"\n', encoding="utf-8")
        status_put, _, body_put = self.send_json(
            "/api/config/roles/bulk_worker", {"model": "gpt-6.2-sol@high"}, method="PUT"
        )
        self.assertEqual(status_put, 400, body_put)
        self.assertIn("error", body_put)


class TestItem4CaseExportAndBrainstormRedaction(unittest.TestCase):
    """Defect 4: 4-layer redaction bypasses, ReDoS & local credential scrubbing."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.credentials_path = self.directory / "credentials.json"
        self.enterContext(
            patch("vibebaton.credentials.default_credentials_path", return_value=self.credentials_path)
        )

    def test_4a_file_urls_are_anonymized_and_audited_while_https_urls_stay_protected(self) -> None:
        for raw_uri in (
            "file:///Users/alice/secret/notes.md",
            "file:///home/bob/project/app.py",
            "file:///C:/Users/Alice/Documents/key.txt",
            "file://localhost/Users/charlie/todo.txt",
        ):
            with self.subTest(uri=raw_uri):
                redacted, count = case_export.anonymize_paths(raw_uri, None)
                self.assertGreaterEqual(count, 1, raw_uri)
                for name in ("alice", "Alice", "bob", "charlie"):
                    self.assertNotIn(name, redacted)
                self.assertFalse(case_export.audit_serialized(json.dumps({"msg": raw_uri})))
                self.assertTrue(case_export.audit_serialized(json.dumps({"msg": redacted})), redacted)

        https_url = "https://example.test/Users/alice/docs?path=/home/bob/x"
        self.assertEqual(case_export.anonymize_paths(https_url, None), (https_url, 0))
        self.assertTrue(case_export.audit_serialized(json.dumps({"msg": https_url})))

    def test_4b_root_private_tmp_var_and_volumes_paths_anonymized(self) -> None:
        for raw_path in (
            "/root/.ssh/id_ed25519",
            "/private/tmp/session-123/token.txt",
            "/private/var/folders/ab/cd/T/out.log",
            "/Volumes/WorkSSD/client_project/spec.md",
        ):
            with self.subTest(path=raw_path):
                redacted, count = case_export.anonymize_paths(raw_path, None)
                self.assertEqual(count, 1, raw_path)
                self.assertNotEqual(redacted, raw_path)
                self.assertFalse(case_export.audit_serialized(json.dumps({"p": raw_path})))
                self.assertTrue(case_export.audit_serialized(json.dumps({"p": redacted})), redacted)

    def test_4c_windows_semicolon_path_lists_anonymize_each_segment(self) -> None:
        raw = r"D:\tools\bin;C:\Users\Alice\secret.txt;E:\build\out"
        redacted, count = case_export.anonymize_paths(raw, None)
        self.assertEqual(count, 3)
        self.assertNotIn("Alice", redacted)
        self.assertIn(";", redacted)
        self.assertEqual(redacted, r"<path>/bin;<home>\secret.txt;<path>/out")

    def test_4d_missed_layer1_secrets_webhooks_and_http_provider_headers(self) -> None:
        for url_or_token in (
            "https://discordapp.com/api/webhooks/123/secret-hook-token",
            "https://ptb.discord.com/api/webhooks/123/secret-ptb-token",
            "https://canary.discord.com/api/webhooks/123/secret-canary-token",
            "https://open.larksuite.com/open-apis/bot/v2/hook/secret-lark-token",
            "gho_1234567890abcdefghij1234",
            "ghu_1234567890abcdefghij1234",
            "ghs_1234567890abcdefghij1234",
            "ghr_1234567890abcdefghij1234",
            "AIzaSyA1234567890abcdefghij_1234567890ab",
        ):
            with self.subTest(secret=url_or_token):
                redacted, count = case_export.redact_secrets(url_or_token, None)
                self.assertEqual(count, 1)
                self.assertIn("[REDACTED]", redacted)
                self.assertFalse(case_export.audit_serialized(json.dumps({"s": url_or_token})))

        # Config with webhook_url, webhook_url_env, and HTTP provider with empty api_key_env + custom auth header
        self.credentials_path.write_text(
            json.dumps({"CUSTOM_WEBHOOK_ENV": "https://hooks.internal.corp/secret-env-path"}),
            encoding="utf-8",
        )
        cfg = parse_config_dict({
            "providers": {
                "header_only_http": {
                    "type": "http",
                    "base_url": "https://llm.internal.corp/v1",
                    "api_key_env": "",
                    "headers": {"X-Api-Key": "header-only-secret-val-999"},
                },
            },
            "notifications": {
                "webhook_url": "https://hooks.internal.corp/direct-secret-hook",
                "webhook_url_env": "CUSTOM_WEBHOOK_ENV",
            },
        })
        patterns = case_export._literal_secret_patterns(None, self.credentials_path, cfg)
        sample = (
            "Sent to https://hooks.internal.corp/direct-secret-hook and "
            "https://hooks.internal.corp/secret-env-path with header-only-secret-val-999"
        )
        scrubbed, hits = case_export._replace_secrets(sample, patterns)
        self.assertEqual(hits, 3)
        self.assertNotIn("direct-secret-hook", scrubbed)
        self.assertNotIn("secret-env-path", scrubbed)
        self.assertNotIn("header-only-secret-val-999", scrubbed)

    def test_4e_unified_diffs_with_dev_null_and_blank_context_lines_are_stripped(self) -> None:
        new_file_diff = "\n".join((
            "--- /dev/null",
            "+++ b/src/secret.py",
            "@@ -0,0 +1,4 @@",
            "+def a():",
            "+    return 'secret1'",
            "",
            "+def b():",
            "+    return 'secret2'",
        ))
        deleted_file_diff = "\n".join((
            "--- a/src/old_secret.py",
            "+++ /dev/null",
            "@@ -1,2 +0,0 @@",
            "-API_SECRET = 'xyz'",
            "-print(API_SECRET)",
        ))
        blank_ctx_git_diff = "\n".join((
            "diff --git a/app.py b/app.py",
            "--- a/app.py",
            "+++ b/app.py",
            "@@ -1,5 +1,5 @@",
            " def first():",
            "-    old_line = 1",
            "+    new_secret_line = 2",
            "",
            " def second():",
            "+    another_secret_line = 3",
        ))
        for label, diff in (
            ("new_file", new_file_diff),
            ("deleted_file", deleted_file_diff),
            ("blank_ctx", blank_ctx_git_diff),
        ):
            with self.subTest(label=label):
                text = f"Intro\n{diff}\n\nOutro"
                stripped, diff_count, _ = case_export.strip_code_blocks(text)
                self.assertEqual(diff_count, 1)
                self.assertEqual(stripped, "Intro\n[diff stripped]\n\nOutro")
                self.assertFalse(case_export.audit_serialized(json.dumps({"d": diff})))

    def test_4f_js_stack_redos_completes_under_50ms_and_matches_bare_and_anonymous_frames(self) -> None:
        evil = "  at " + "f(" * 25000
        t0 = time.perf_counter()
        res, _, stacks = case_export.strip_code_blocks(evil)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(stacks, 0)
        self.assertEqual(res, evil)
        self.assertLess(elapsed_ms, 50.0, f"ReDoS regression: took {elapsed_ms:.2f}ms")

        modern_stack = "\n".join((
            "    at Array.map (<anonymous>)",
            "    at /app/src/index.js:42:13",
        ))
        stripped, _, count = case_export.strip_code_blocks(f"Error:\n{modern_stack}\nDone")
        self.assertEqual(count, 1)
        self.assertEqual(stripped, "Error:\n[stack trace stripped]\nDone")

    def test_4g_no_reviews_omits_panel_previews(self) -> None:
        store, run_id, _ = _seed_panel_run(self.directory)
        store.log_event(
            run_id,
            "panel_member_completed",
            message="Specialist finished",
            payload={
                "member_id": "arch",
                "perspective": "Architecture",
                "provider": "claude_sub",
                "model": "opus@high",
                "ok": True,
                "preview": "UNIQUE_SPECIALIST_REVIEW_PREVIEW_TEXT",
                "output_path": "",
                "error": "",
            },
        )
        store.log_event(
            run_id,
            "panel_synthesized",
            message="Synthesis complete",
            payload={
                "member_count": 3,
                "succeeded_count": 2,
                "provider": "claude_sub",
                "model": "sonnet@high",
                "elapsed_sec": 5.0,
                "preview": "UNIQUE_SYNTHESIZER_MASTER_PREVIEW_TEXT",
                "master_spec_path": "",
            },
        )
        bundle = case_export.export_sanitized_case(store, run_id, include_review_summaries=False)
        serialized = json.dumps(bundle)
        self.assertNotIn("UNIQUE_SPECIALIST_REVIEW_PREVIEW_TEXT", serialized)
        self.assertNotIn("UNIQUE_SYNTHESIZER_MASTER_PREVIEW_TEXT", serialized)
        self.assertNotIn("Keep [REDACTED] out of shared cases", serialized)

    def test_4h_brainstorm_safe_error_scrubs_local_credentials_and_tokens(self) -> None:
        self.credentials_path.write_text(
            json.dumps({"DEEPSEEK_API_KEY": "local-ds-secret-val", "OPENAI_API_KEY": "local-oa-key"}),
            encoding="utf-8",
        )
        exc = RuntimeError(
            "Failed with local-ds-secret-val and AIzaSyD1234567890abcdefghij12345 and "
            "github_pat_11ABCDEF0123456789_secretTokenValue"
        )
        safe = brainstorm._safe_error(exc)
        self.assertNotIn("local-ds-secret-val", safe)
        self.assertNotIn("AIzaSyD1234567890abcdefghij12345", safe)
        self.assertNotIn("github_pat_11ABCDEF0123456789_secretTokenValue", safe)
        self.assertIn("***", safe)


class TestItem5McpHttpCredentialsAndBoundedFetches(unittest.TestCase):
    """Defect 5: MCP baton_health HTTP & JSON-RPC 2.0, single-pass secret scrub, bounded HTTP reads & scheme guard."""

    def test_5a_mcp_baton_health_probes_http_providers(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cfg_path = repo / "baton.toml"
        cfg_path.write_text(
            '[providers.openai_http]\ntype = "http"\nbase_url = "https://api.openai.com/v1"\napi_key_env = "OPENAI_API_KEY"\n',
            encoding="utf-8",
        )
        mcp = VibeBatonMCPServer(default_repo=repo, explicit_config=cfg_path)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-health-key-123456"}):
            health = mcp.dispatch_tool("baton_health", {"repo_path": str(repo)})
        self.assertEqual(len(health["providers"]), 1)
        entry = health["providers"][0]
        self.assertEqual(entry["provider"], "openai_http")
        self.assertEqual(entry["type"], "http")
        self.assertIs(entry["ok"], True)
        self.assertEqual(entry["binary"], "")
        self.assertEqual(entry["resolved"], "")
        self.assertIn("https://api.openai.com/v1", entry["detail"])

    def test_5b_mcp_jsonrpc_parse_error_invalid_request_null_id_and_invalid_params(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        mcp = VibeBatonMCPServer(default_repo=repo)

        # Notification ("id" absent) -> None
        self.assertIsNone(mcp.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        # Request with explicit "id": None -> response with "id": None
        null_id_resp = mcp.handle_request({"jsonrpc": "2.0", "id": None, "method": "ping"})
        self.assertEqual(null_id_resp, {"jsonrpc": "2.0", "id": None, "result": {}})

        # Non-dict request -> -32600 Invalid Request
        for non_dict in ([], 123, "bad", True):
            resp = mcp.handle_request(non_dict)  # type: ignore[arg-type]
            self.assertEqual(resp["id"], None)
            self.assertEqual(resp["error"]["code"], -32600)

        # Invalid params / tool_args -> -32602
        bad_params = mcp.handle_request({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": [1, 2]})
        self.assertEqual(bad_params["id"], 7)
        self.assertEqual(bad_params["error"]["code"], -32602)

        bad_args = mcp.handle_request({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "baton_list_presets", "arguments": "not-an-object"},
        })
        self.assertEqual(bad_args["id"], 8)
        self.assertEqual(bad_args["error"]["code"], -32602)

        # serve_stdio handles JSONDecodeError with -32700 Parse error
        stdin = io.StringIO("{malformed json\n[]\n")
        stdout = io.StringIO()
        with patch.object(mcp_server.sys, "stdin", stdin), patch.object(mcp_server.sys, "stdout", stdout):
            mcp.serve_stdio()
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual((lines[0]["id"], lines[0]["error"]["code"]), (None, -32700))
        self.assertEqual((lines[1]["id"], lines[1]["error"]["code"]), (None, -32600))

    def test_5c_http_sanitize_and_credentials_single_pass_empty_env_and_timeout_race(self) -> None:
        provider = ProviderConfig("gw", type="http", api_key_env="", headers={"X-Api-Key": "act"})
        # Secret "act" is a substring of "[redacted]"; must NOT wipe message to ""!
        sanitized = http_provider._sanitize("Action failed for key act!", provider, "redacted")
        self.assertEqual(sanitized, "Action failed for key [redacted]!")
        self.assertEqual(http_provider._sanitize("Token redacted rejected", provider, "redacted"), "Token [redacted] rejected")

        # Empty api_key_env message should be clean
        msg = http_provider._missing_api_key_message(provider)
        self.assertNotIn("env  or", msg)

        # credentials.probe_role_or_provider single-pass masking & completed worker with 0 remaining budget
        cred_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cred_path = cred_dir / "credentials.json"
        cfg = parse_config_dict({
            "providers": {"cli_p": {"command": ["echo"], "env": {"EXTRA": "••••"}}},
            "roles": {"r": {"provider": "cli_p", "model": "m"}},
        })
        res = credentials.probe_role_or_provider(
            cfg,
            provider="cli_p",
            health_checker=lambda _p, _t: (True, "Ready with •••• token"),
            credentials_path=cred_path,
        )
        self.assertTrue(res["ok"])
        self.assertNotEqual(res["detail"], "")
        self.assertIn("Ready with", res["detail"])

        # Completed worker must return outcome even if monotonic clock advances past timeout_sec right after join
        clock_vals = iter([100.0, 100.1, 100.2, 105.5, 105.6])
        res_race = None
        with patch.object(credentials.time, "monotonic", side_effect=lambda: next(clock_vals, 106.0)):
            res_race = credentials.probe_role_or_provider(
                cfg,
                provider="cli_p",
                health_checker=lambda _p, _t: (True, "Completed in time"),
                timeout_sec=5.0,
                credentials_path=cred_path,
            )
        self.assertTrue(res_race["ok"], res_race)
        self.assertEqual(res_race["detail"], "Completed in time")

        # credentials._read_local_credentials retries transient Windows PermissionError
        cred_path.write_text(json.dumps({"OPENAI_API_KEY": "sk-ok"}), encoding="utf-8")
        real_read_text = Path.read_text
        attempts = 0

        def flaky_read_text(self_path: Path, *args: Any, **kwargs: Any) -> str:
            nonlocal attempts
            if self_path == cred_path and attempts == 0:
                attempts += 1
                raise PermissionError("transient lock")
            return real_read_text(self_path, *args, **kwargs)

        with patch.object(credentials.os, "name", "nt"), patch.object(Path, "read_text", flaky_read_text):
            loaded = credentials._read_local_credentials(cred_path, ("OPENAI_API_KEY",))
        self.assertEqual(loaded, {"OPENAI_API_KEY": "sk-ok"})

    def test_5d_scheme_guard_and_bounded_reads_in_pricing_catalog_and_http_provider(self) -> None:
        # 1. Non-HTTP(S) URLs rejected immediately
        for bad_url in ("file:///etc/passwd", "ftp://example.com/rates.json"):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    pricing._fetch_pricing(bad_url, 1.0)
                with self.assertRaises(ValueError):
                    model_catalog._default_fetcher(bad_url, 1.0)

        # 2. Oversized responses raise ValueError
        class _OversizedResponse:
            status = 200
            headers = {}

            def __enter__(self) -> _OversizedResponse:
                return self

            def __exit__(self, *args: object) -> None:
                pass

            def geturl(self) -> str:
                return "https://example.com/feed.json"

            def read(self, amt: int | None = None) -> bytes:
                return b"x" * (amt if amt is not None else 1024)

        with patch.object(pricing.urllib.request, "urlopen", return_value=_OversizedResponse()):
            with self.assertRaises(ValueError):
                pricing._fetch_pricing("https://example.com/feed.json", 1.0)

        with patch.object(model_catalog.urllib.request, "urlopen", return_value=_OversizedResponse()):
            with self.assertRaises(ValueError):
                model_catalog._default_fetcher("https://example.com/feed.json", 1.0)

        with patch.object(http_provider.urllib.request, "urlopen", return_value=_OversizedResponse()):
            with self.assertRaises(ValueError):
                http_provider._post_chat_completions("https://example.com/v1/chat/completions", b"{}", {}, 1.0)


if __name__ == "__main__":
    unittest.main()
