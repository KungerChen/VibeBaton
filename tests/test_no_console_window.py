"""Background child processes must not open a console window on Windows.

A Studio, daemon or MCP process that has no console gets a visible terminal window for every
console child it starts, unless the call passes ``CREATE_NO_WINDOW``. The scan below fails when a
spawn site in ``src/vibebaton`` passes neither ``creationflags`` nor a ``**options`` mapping.
"""

from __future__ import annotations

import ast
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import assistant_tools_repo, cli_registry, credentials, model_catalog

SRC = Path(__file__).resolve().parents[1] / "src" / "vibebaton"
SPAWN_FUNCTIONS = {
    ("subprocess", "run"), ("subprocess", "Popen"), ("subprocess", "check_output"), ("subprocess", "check_call"),
    ("subprocess", "call"), ("asyncio", "create_subprocess_exec"), ("asyncio", "create_subprocess_shell"),
}
# Parameters that default to a subprocess function and are called like one.
INJECTED_SPAWNERS = {("model_catalog.py", "run"), ("desktop_app.py", "popen")}
# Calls that open a window on purpose or never run on Windows: (file, function, first argument).
EXEMPT = {
    ("desktop_app.py", "launch_studio_window", "*"): "starts the browser window Studio is shown in",
    ("web_server.py", "_open_local_path", "[windows_system_binary('explorer'), f'/select,{target}']"): "opens the file manager",
    ("web_server.py", "_open_local_path", "argv"): "macOS: opens Finder",
    ("web_server.py", "_open_local_path", "['xdg-open', str(open_target)]"): "Linux: opens the file manager",
    ("web_server.py", "_pick_workspace_directory", "['osascript', '-e', script, start]"): "macOS folder dialog",
    ("web_server.py", "_pick_workspace_directory", "cmd"): "Linux folder dialog",
}


def spawn_sites() -> list[tuple[str, str, str, int, bool]]:
    """(file, function, first argument, line, passes window options) for every spawn call."""
    sites = []
    for path in sorted(SRC.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                target = node.func
                direct = (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                          and (target.value.id, target.attr) in SPAWN_FUNCTIONS)
                injected = isinstance(target, ast.Name) and (path.name, target.id) in INJECTED_SPAWNERS
                if not (direct or injected):
                    continue
                first = ast.unparse(node.args[0]) if node.args else ""
                hidden = any(keyword.arg in ("creationflags", None) for keyword in node.keywords)
                sites.append((path.name, function.name, first, node.lineno, hidden))
    return sites


class SpawnSiteScanTests(unittest.TestCase):
    def test_every_background_spawn_passes_window_options(self) -> None:
        sites = spawn_sites()
        self.assertGreater(len(sites), 20, "the scan no longer finds the spawn calls")
        missing = [f"{name}:{line} in {function}: {first}" for name, function, first, line, hidden in sites
                   if not hidden and not {(name, function, first), (name, function, "*")} & set(EXEMPT)]
        self.assertEqual(missing, [], "these calls would flash a console window on Windows")

    def test_every_exemption_still_matches_a_call(self) -> None:
        sites = spawn_sites()
        present = {(name, function, first) for name, function, first, _line, _hidden in sites}
        present |= {(name, function, "*") for name, function, _first, _line, _hidden in sites}
        self.assertEqual(sorted(set(EXEMPT) - present), [])


@unittest.skipUnless(os.name == "nt", "CREATE_NO_WINDOW exists only on Windows")
class WindowFlagTests(unittest.TestCase):
    """The scan checks that options are passed; these check that the options hide the window."""

    def assert_hidden(self, call) -> None:
        self.assertTrue(call.kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW, call)

    def completed(self, stdout: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, stdout, "")

    def test_cli_probe(self) -> None:
        with patch.object(cli_registry.subprocess, "run", return_value=self.completed("1.0")) as run:
            cli_registry._probe("tool.exe", ["tool", "--version"])
            self.assert_hidden(run.call_args)

    def test_credential_check(self) -> None:
        from vibebaton.config import ProviderConfig

        provider = ProviderConfig(name="local_cli", type="cli", command=["python", "--version"])
        with patch.object(credentials.subprocess, "run", return_value=self.completed()) as run:
            credentials._check_cli(provider, 0.5)
            self.assert_hidden(run.call_args)

    def test_assistant_git(self) -> None:
        with patch.object(assistant_tools_repo.subprocess, "run", return_value=self.completed()) as run:
            assistant_tools_repo._run_git(Path("."), "status")
            self.assert_hidden(run.call_args)

    def test_model_probes(self) -> None:
        calls = []

        def run(argv, **kwargs):
            calls.append(kwargs)
            return self.completed()

        missing = Path(__file__).with_name("no-such-codex-cache.json")
        model_catalog.probe_cli_models(run=run, which=lambda name: name, codex_cache_path=missing)
        model_catalog.probe_cli_declared_efforts(run=run, which=lambda name: name)
        self.assertEqual(len(calls), 3)
        for kwargs in calls:
            self.assertTrue(kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW, kwargs)


if __name__ == "__main__":
    unittest.main()
