"""Phase 30 M1: registered prerequisites, their install endpoint and the Windows PATH refresh.

Covers acceptance item 3 of the Phase 30 RFC. Installers never run (``fake_cli_env`` fakes them) and the
Windows registry is always a stub.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from vibebaton import cli_registry, web_server
from vibebaton.cli_registry import REGISTRY_PATH, load_cli_registry

from tests.test_cli_registry import fake_calls, fake_cli_env
from tests.test_guided_api import GuidedApiTestCase

NODE_WIN = ["winget", "install", "--id", "OpenJS.NodeJS.LTS", "-e", "--source", "winget",
            "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity"]
NODE_MAC = ["brew", "install", "node"]


class RegistryPrereqTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def load(self, data: dict[str, Any]) -> cli_registry.CliRegistry:
        path = self.directory / "cli_registry.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return load_cli_registry(path)

    def test_shipped_prereqs(self) -> None:
        prereqs = {p["id"]: p for p in load_cli_registry()["prereqs"]}
        self.assertEqual(list(prereqs), ["node", "python"])
        self.assertEqual(prereqs["node"], {
            "id": "node", "name": "Node.js", "url_en": "https://nodejs.org/en/download",
            "url_zh": "https://nodejs.org/zh-cn/download", "install": {"win32": NODE_WIN, "darwin": NODE_MAC},
        })
        self.assertEqual(prereqs["python"], {
            "id": "python", "name": "Python", "url_en": "https://www.python.org/downloads/",
            "url_zh": "https://www.python.org/downloads/",
        })

    def test_invalid_prereqs_fail_at_load(self) -> None:
        def mutated(change) -> dict[str, Any]:
            data = copy.deepcopy(self.raw)
            change(data["prereqs"][0])
            return data

        cases = {
            "unknown id": mutated(lambda p: p.update(id="ruby")),
            "installer not allowlisted": mutated(lambda p: p["install"].update(win32=["curl", "https://x.invalid"])),
            "shell syntax": mutated(lambda p: p["install"].update(darwin=["brew", "install", "node;rm"])),
            "unknown platform": mutated(lambda p: p["install"].update(linux=["brew", "install", "node"])),
            "plain http url": mutated(lambda p: p.update(url_en="http://nodejs.org/en/download")),
            "missing name": mutated(lambda p: p.pop("name")),
        }
        for label, data in cases.items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                self.load(data)

    def test_a_registry_without_prereqs_still_loads(self) -> None:
        data = copy.deepcopy(self.raw)
        del data["prereqs"]
        self.assertEqual(self.load(data)["prereqs"], [])


class PrereqStatusTests(unittest.TestCase):
    def status(self, platform: str, found: set[str]) -> dict[str, dict[str, Any]]:
        with patch.object(sys, "platform", platform), \
                patch.object(cli_registry, "resolve_cli_binary", side_effect=lambda b: f"/x/{b}" if b in found else None):
            return {item["id"]: item for item in cli_registry.prereq_status()}

    def test_install_command_and_installer_presence(self) -> None:
        self.assertEqual(self.status("win32", {"winget", "node"})["node"],
                         {"id": "node", "present": True, "install_cmd": NODE_WIN, "can_install": True})
        self.assertEqual(self.status("win32", set())["node"],
                         {"id": "node", "present": False, "install_cmd": NODE_WIN, "can_install": False})
        self.assertEqual(self.status("darwin", {"brew"})["node"],
                         {"id": "node", "present": False, "install_cmd": NODE_MAC, "can_install": True})
        self.assertEqual(self.status("linux", {"winget", "brew"})["node"],
                         {"id": "node", "present": False, "install_cmd": None, "can_install": False})
        self.assertEqual(self.status("win32", {"winget", "python3"})["python"],
                         {"id": "python", "present": True, "install_cmd": None, "can_install": False})


class RunPrereqInstallTests(unittest.TestCase):
    def test_runs_the_registry_argv_without_a_shell(self) -> None:
        with patch.object(sys, "platform", "win32"), fake_cli_env(installed={"winget"}) as fakes:
            result = cli_registry.run_prereq_install("node", confirmed=True)
            self.assertEqual(fake_calls(fakes["run"]), [["/fake/bin/winget", *NODE_WIN[1:]]])
            kwargs = fakes["run"].call_args.kwargs
            self.assertIs(kwargs["shell"], False)
            self.assertEqual(kwargs["timeout"], 900.0)
            # The same no-window flag as tool installs (none on other systems).
            self.assertEqual(kwargs.get("creationflags"), cli_registry._NO_WINDOW.get("creationflags"))
            if os.name == "nt":
                self.assertEqual(kwargs["creationflags"], cli_registry.subprocess.CREATE_NO_WINDOW)
            fakes["refresh_path"].assert_called_once_with()
        self.assertEqual(result, {"id": "node", "ok": True, "command": NODE_WIN, "returncode": 0, "output": "installed\n"})

    def test_failure_reports_the_output_and_does_not_refresh_path(self) -> None:
        with patch.object(sys, "platform", "darwin"), fake_cli_env(installed={"brew"}, install_returncode=3) as fakes:
            result = cli_registry.run_prereq_install("node", confirmed=True)
            fakes["refresh_path"].assert_not_called()
        self.assertEqual(result, {"id": "node", "ok": False, "command": NODE_MAC, "returncode": 3, "output": "installed\n"})

    def test_refusals_run_nothing(self) -> None:
        with patch.object(sys, "platform", "linux"), fake_cli_env(installed={"winget", "brew"}) as fakes:
            with self.assertRaises(PermissionError):
                cli_registry.run_prereq_install("node", confirmed=False)
            with self.assertRaises(KeyError):
                cli_registry.run_prereq_install("ruby", confirmed=True)
            with self.assertRaises(cli_registry.PrereqInstallUnavailable):
                cli_registry.run_prereq_install("node", confirmed=True)
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_tools_and_prereqs_share_one_executor(self) -> None:
        result = {"id": "x", "ok": True, "command": [], "returncode": 0, "output": ""}
        with patch.object(sys, "platform", "win32"), \
                patch.object(cli_registry, "_run_install_recipe", return_value=result) as execute:
            cli_registry.run_prereq_install("node", confirmed=True)
            cli_registry.run_cli_install("claude", confirmed=True)
        self.assertEqual([call.args[:2] for call in execute.call_args_list], [
            ("node", NODE_WIN), ("claude", load_cli_registry()["drivers"][0]["install_cmd"]),
        ])


class InstallEndpointTests(GuidedApiTestCase):
    def install(self, payload: dict[str, Any]) -> tuple[int, Any]:
        return self._post("/api/cli-registry/install", payload)

    def test_refusals(self) -> None:
        with fake_cli_env(installed={"winget", "brew"}) as fakes:
            self.assert_error(self.install({"prereq": "node"}), 400)
            self.assert_error(self.install({"prereq": "node", "confirmed": False}), 400)
            self.assert_error(self.install({"prereq": "ruby", "confirmed": True}), 404)
            self.assert_error(self.install({"prereq": "node", "id": "claude", "confirmed": True}), 400)
            self.assert_error(self.install({"prereq": "python", "confirmed": True}), 409)  # no command anywhere
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_this_platform_without_a_command_is_409(self) -> None:
        with patch.object(cli_registry, "prereq_install_cmd", return_value=None), \
                fake_cli_env(installed={"winget", "brew"}) as fakes:
            self.assert_error(self.install({"prereq": "node", "confirmed": True}), 409)
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_remote_identity_is_refused(self) -> None:
        with patch.object(web_server._CanvasRequestHandler, "_is_trusted_local_request", return_value=False), \
                fake_cli_env(installed={"winget", "brew"}) as fakes:
            status, body = self.install({"prereq": "node", "confirmed": True})
        self.assertEqual((status, body.get("code")), (403, "LOCAL_DESKTOP_ONLY"))
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_success_and_failure_keep_the_install_response_shape(self) -> None:
        recipe = ["brew", "install", "node"]
        with patch.object(cli_registry, "prereq_install_cmd", return_value=list(recipe)):
            for code in (0, 2):
                with self.subTest(returncode=code), fake_cli_env(installed={"brew"}, install_returncode=code) as fakes:
                    status, body = self.install({"prereq": "node", "confirmed": True,
                                                 "command": ["winget", "install", "evil"], "argv": ["evil"]})
                    self.assertEqual(status, 200, body)
                    self.assertEqual(body, {"id": "node", "ok": code == 0, "command": recipe, "returncode": code,
                                            "output": "installed\n"})
                    self.assertEqual(fake_calls(fakes["run"]), [["/fake/bin/brew", "install", "node"]])
                    self.assertEqual(fakes["refresh_path"].call_count, 1 if code == 0 else 0)

    def test_scan_and_registry_responses_carry_prereqs(self) -> None:
        with fake_cli_env(installed={"node", "winget"}):
            status, body = self._post("/api/cli-registry/scan")
        self.assertEqual(status, 200, body)
        by_id = {item["id"]: item for item in body["prereqs"]}
        self.assertEqual(set(by_id), {"node", "python"})
        self.assertEqual(set(by_id["node"]), {"id", "present", "install_cmd", "can_install"})
        self.assertIs(by_id["node"]["present"], True)
        self.assertIs(by_id["python"]["present"], False)
        self.assertEqual((by_id["python"]["install_cmd"], by_id["python"]["can_install"]), (None, False))
        status, registry = self._get("/api/cli-registry")
        self.assertEqual(status, 200)
        self.assertEqual([(p["id"], p["name"]) for p in registry["prereqs"]], [("node", "Node.js"), ("python", "Python")])


class _FakeKey:
    def __init__(self, value: str | None) -> None:
        self.value = value

    def __enter__(self) -> "_FakeKey":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _fake_winreg(system: str | None, user: str | None, variables: dict[str, str]) -> Mock:
    module = Mock()
    module.HKEY_LOCAL_MACHINE, module.HKEY_CURRENT_USER = "HKLM", "HKCU"
    values = {"HKLM": system, "HKCU": user}

    def open_key(root: str, subkey: str) -> _FakeKey:
        if values[root] is None:
            raise FileNotFoundError(subkey)
        return _FakeKey(values[root])

    def expand(text: str) -> str:
        for name, value in variables.items():
            text = text.replace(f"%{name}%", value)
        return text

    module.OpenKey = Mock(side_effect=open_key)
    module.QueryValueEx = Mock(side_effect=lambda key, name: (key.value, 2))
    module.ExpandEnvironmentStrings = Mock(side_effect=expand)
    return module


class RefreshWindowsPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))

    def test_appends_only_new_expanded_directories(self) -> None:
        os.environ["PATH"] = "C:\\A;C:\\B\\"
        fake = _fake_winreg(
            system="C:\\a\\;%SYS%\\bin;C:\\New1",
            user="c:\\b;C:\\New1\\;C:\\NEW1;C:\\New2;",
            variables={"SYS": "C:\\Sys"},
        )
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": fake}):
            added = cli_registry.refresh_windows_path()
        self.assertEqual(added, ["C:\\Sys\\bin", "C:\\New1", "C:\\New2"])
        self.assertEqual(os.environ["PATH"], "C:\\A;C:\\B\\;C:\\Sys\\bin;C:\\New1;C:\\New2")
        self.assertEqual([call.args[0] for call in fake.OpenKey.call_args_list], ["HKLM", "HKCU"])
        fake.ExpandEnvironmentStrings.assert_called()

    def test_nothing_new_leaves_path_untouched_and_a_missing_key_is_skipped(self) -> None:
        os.environ["PATH"] = "C:\\A;C:\\B"
        fake = _fake_winreg(system=None, user="c:\\a\\;C:\\B", variables={})
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": fake}):
            self.assertEqual(cli_registry.refresh_windows_path(), [])
        self.assertEqual(os.environ["PATH"], "C:\\A;C:\\B")

    def test_other_platforms_do_not_touch_the_registry(self) -> None:
        os.environ["PATH"] = "/usr/bin"
        fake = _fake_winreg(system="C:\\New", user="C:\\New2", variables={})
        with patch.object(sys, "platform", "linux"), patch.dict(sys.modules, {"winreg": fake}):
            self.assertEqual(cli_registry.refresh_windows_path(), [])
        fake.OpenKey.assert_not_called()
        self.assertEqual(os.environ["PATH"], "/usr/bin")

    def test_a_forced_scan_refreshes_path_first(self) -> None:
        order: list[str] = []
        scan = {"drivers": [], "http_api_keys_present": [], "scanned_at": 1.0}
        prepared = web_server._PreparedCliRegistryScan(Path("."), Mock(providers={}, roles={}), Path("c.json"))
        with patch.object(cli_registry, "refresh_windows_path", side_effect=lambda: order.append("refresh")), \
                patch.object(cli_registry, "invalidate_scan_cache", side_effect=lambda: order.append("invalidate")), \
                patch.object(cli_registry, "scan_host_clis", side_effect=lambda *a, **k: order.append("scan") or scan), \
                patch.object(cli_registry, "build_recommended_lineup", return_value={"ready": False, "roles": {}}), \
                patch.object(cli_registry, "lineup_ready_providers", return_value=[]), \
                patch.object(cli_registry, "driver_keys_needed", return_value={}), \
                patch.object(cli_registry, "prereq_status", return_value=[]), \
                patch.object(web_server.studio_settings, "cli_scan_max_age_sec", return_value=600.0):
            web_server._run_cli_registry_scan(web_server._PreparedCliRegistryScan(
                prepared.repo_path, prepared.config, prepared.credentials_path, force=True))
            self.assertEqual(order, ["refresh", "invalidate", "scan"])
            order.clear()
            web_server._run_cli_registry_scan(prepared)
            self.assertEqual(order, ["scan"])


if __name__ == "__main__":
    unittest.main()
