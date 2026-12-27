"""Route direct targeted commands without widening their selection or recursing."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

_PYTEST_NATIVE = {
    "-h", "--help", "-V", "--version", "--collect-only", "--co", "--collectonly",
    "--fixtures", "--fixtures-per-test", "--markers", "--lf", "--last-failed", "--ff",
    "--failed-first", "--nf", "--new-first", "--cache-show", "--cache-clear", "--pdb",
    "--pdbcls", "--trace", "--debug", "--setup-only", "--setup-show", "--setup-plan",
}
_PYTEST_FLAGS = {
    "-v", "-q", "-s", "-l", "-x", "--exitfirst", "--disable-warnings", "--strict-markers",
    "--strict-config", "--no-header", "--no-summary", "--showlocals", "--runxfail",
}
_PYTEST_VALUES = {
    "--tb", "--capture", "--color", "--code-highlight", "--import-mode", "--show-capture",
    "--assert", "--override-ini", "-o", "--durations", "--maxfail", "--ignore", "--ignore-glob",
    "--deselect", "--config-file", "-c", "-k", "-m", "-r", "-W",
}
_PYTEST_SHORT_VALUES = ("-k", "-m", "-r", "-W", "-o", "-c")


def observe_selection(tool: str, output: Path, config) -> None:
    """Collect real CLI case IDs for supplemental matching, without parsing human output."""
    rows = []

    def save():
        with output.open("x", encoding="utf-8") as stream:
            json.dump(rows, stream)

    if tool == "pytest":
        class Recorder:
            def pytest_runtest_logreport(self, report):
                if report.when == "call" or report.when == "setup" and report.skipped:
                    rows.append((report.nodeid, report.skipped and not hasattr(report, "wasxfail")))

            def pytest_sessionfinish(self):
                save()

        config.pluginmanager.register(Recorder())
    else:
        import unittest

        class Result(unittest.TextTestResult):
            def startTest(self, test):
                rows.append([test.id(), False])
                super().startTest(test)

            def addSkip(self, test, reason):
                if rows and rows[-1][0] == test.id():
                    rows[-1][1] = True
                super().addSkip(test, reason)

            def stopTestRun(self):
                super().stopTestRun()
                save()

        unittest.TextTestRunner.resultclass = Result


def _announce(message: str) -> None:
    print(f"[vibebaton] {message}", file=sys.stderr, flush=True)


def _inside(value: str, workdir: Path, root: Path) -> bool:
    try:
        return (workdir / value).resolve().is_relative_to(root)
    except OSError:
        return False


def _value(arg, tokens, index, option, sep, value):
    if sep or len(option) == 2 and len(arg) > 2:
        return (value if sep else arg[len(option):]), index
    if index >= len(tokens):
        return None, index
    return tokens[index], index + 1


def _pytest_reason(args: list[str], workdir: Path, root: Path) -> str | None:
    positionals, i = [], 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            positionals.extend(args[i:])
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        key, sep, value = arg.partition("=")
        if key in _PYTEST_NATIVE:
            return f"collection, cache or debug option {arg} stays native"
        if key in _PYTEST_FLAGS:
            if sep:
                return f"unsupported pytest option {arg}"
            continue
        if re.fullmatch(r"-[vqsxl]+", arg):
            continue
        option = next((s for s in _PYTEST_SHORT_VALUES if arg.startswith(s)), None)
        if option is None and key in _PYTEST_VALUES:
            option = key
        if option is None:
            return f"unsupported or plugin pytest option {arg}"
        value, i = _value(arg, args, i, option, sep, value)
        if value is None:
            return f"incomplete pytest option {arg}"
        if option in ("-c", "--config-file"):
            candidate = (workdir / value).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                return f"config file {value} is outside the checkout"
        elif option == "--ignore" and not _inside(value, workdir, root):
            return f"ignore path {value} is outside the checkout"
        elif option == "--deselect":
            path = value.split("::", 1)[0]
            if not path or not _inside(path, workdir, root):
                return f"deselected test {value} is outside the checkout"
    for token in positionals:
        path = token.split("::", 1)[0]
        if not path or path == "-" or not _inside(path, workdir, root):
            return f"selection path {token} is outside the checkout"
        if not (workdir / path).resolve().exists():
            return f"selection path {token} does not exist"
    return None


def _unittest_reason(args: list[str], workdir: Path, root: Path) -> str | None:
    discover = bool(args) and args[0] == "discover"
    if "discover" in args and not discover:
        return "unittest discover must be the first argument"
    positionals, i = [], 1 if discover else 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            positionals.extend(args[i:])
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        key, sep, value = arg.partition("=")
        if key in ("-v", "--verbose", "-q", "--quiet", "-f", "--failfast", "-c", "--catch",
                   "-b", "--buffer", "--locals"):
            if sep:
                return f"unsupported unittest option {arg}"
            continue
        if re.fullmatch(r"-[vqfbc]+", arg):
            continue
        option = None
        if key in ("-k", "--durations") or discover and key in (
                "-s", "--start-directory", "-p", "--pattern", "-t", "--top-level-directory"):
            option = key
        elif discover:
            option = next((s for s in ("-s", "-p", "-t") if arg.startswith(s)), None)
            if option is None and arg.startswith("-k"):
                option = "-k"
        elif arg.startswith("-k"):
            option = "-k"
        if option is None:
            return f"unsupported unittest option {arg}"
        value, i = _value(arg, args, i, option, sep, value)
        if value is None:
            return f"incomplete unittest option {arg}"
        if option in ("-s", "--start-directory", "-t", "--top-level-directory"):
            candidate = (workdir / value).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_dir():
                return f"discovery path {value} is outside the checkout"
    for token in positionals:
        if discover:
            candidate = (workdir / token).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_dir():
                return f"discovery path {token} is outside the checkout"
        else:
            pattern = (r"tests\.test_\w+(?:\.\w+)*" if workdir == root
                       else r"test_\w+(?:\.\w+)*" if workdir == root / "tests" else None)
            if token.endswith(".py") and (workdir / token).is_file():
                token = token.removeprefix("./")[:-3].replace("/", ".")
            if pattern is None or not re.fullmatch(pattern, token):
                return f"unittest target {token} is outside the test package"
    return None


def _validate(tool: str, args: list[str], raw: list[str], workdir: Path, root: Path) -> str | None:
    if not all(isinstance(a, str) and a and "\x00" not in a for a in [*args, *raw]):
        return "invalid argument"
    if any(Path(a.split("::")[0]).is_absolute() or "\\" in a for a in args):
        return "host-specific path or escaping"
    if len(raw) > 256:
        return "too many arguments"
    if tool == "pytest":
        return _pytest_reason(args, workdir, root)
    if tool == "unittest":
        return _unittest_reason(args, workdir, root)
    return f"unsupported tool {tool}"


def _executor_hashes(root: Path) -> dict[str, str]:
    paths = [root / "scripts" / name for name in ("run_wsl_regression.py", "regression_discovery.py")]
    paths += sorted((root / "scripts").glob("wsl_trial*.py"))
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}


def _wsl_pytest_available() -> bool:
    try:
        from wsl_trial import DISTRO, NO_WINDOW, wsl_executable
    except ImportError:
        DISTRO = "Ubuntu-24.04"
        NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

        def wsl_executable() -> str:
            if sys.platform == "win32":
                candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"
                if candidate.is_file():
                    return str(candidate)
            return "wsl.exe"
    code = "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('pytest') else 3)"
    try:
        proc = subprocess.run(
            [wsl_executable(), "--distribution", DISTRO, "--cd", "/", "--exec", "/usr/bin/env", "-i",
             "PATH=/usr/local/bin:/usr/bin:/bin", "LC_ALL=C.UTF-8", "/usr/bin/python3", "-I", "-B",
             "-c", code],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            **NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _run_selection(root: Path, snap, spec: dict) -> int:
    from vibebaton.regression_lock import regression_state_dir
    from wsl_trial import NO_WINDOW

    out = (regression_state_dir(root) / "discovery-runs" /
           f"{snap.sha[:12]}-{uuid.uuid4().hex[:12]}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vb-select-") as folder:
        path = Path(folder) / "selection.json"
        path.write_text(json.dumps(spec, ensure_ascii=True), encoding="utf-8")
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(root / "scripts/wsl_trial.py"),
                   "selection", snap.sha, str(root), str(out), "--selection", str(path)]
        print(f"WSL2 · {spec['tool']} targeted selection · cwd {spec['cwd']}", flush=True)
        guest_code = subprocess.call(command, cwd=root, env=snap.env, **NO_WINDOW)
        result = out / "results.json"
        if guest_code and not result.is_file():
            return guest_code
        report = json.loads(result.read_bytes())
        if guest_code and not report.get("selected"):
            return guest_code
        if report["candidate"] != snap.sha or report["source_tree"] != snap.tree or not report["selected"]:
            raise RuntimeError("No matching WSL2 cases for this snapshot")
        skipped = [key for key, skip in report["selected"] if skip]
        if not skipped:
            return guest_code
        # Repeat the exact CLI selection, including filters and repeats. Never expand to a module.
        _announce(f"Windows supplement for {len(skipped)} WSL2 skips")
        cases = Path(folder) / "windows.json"
        env = dict(os.environ, HOME=folder, USERPROFILE=folder, _VIBEBATON_WSL_SELECTION="1",
                   _VIBEBATON_CASES=str(cases), VIBEBATON_DSH_CREDENTIALS=str(Path(folder) / ".absent"))
        env.pop("OPENCODE_API_KEY", None)
        code = subprocess.call([sys.executable, "-B", "-m", spec["tool"], *spec["args"]],
                               cwd=root / spec["cwd"], env=env, **NO_WINDOW)
        if code:
            return guest_code or code
        actual = Counter(key for key, skip in json.loads(cases.read_bytes()))
        if Counter(skipped) - actual:
            raise RuntimeError("Windows supplement missed skipped cases")
        return guest_code


def route(root: Path, tool: str, args: list[str], workdir: Path, *,
          invocation: list[str] | None = None) -> int | None:
    root, workdir = Path(root).resolve(), Path(workdir).resolve()
    if not workdir.is_relative_to(root):
        _announce("targeted selection stays on Windows: working directory is outside the checkout.")
        return None
    from vibebaton.regression_commands import DISCOVERY_FLAGS, discovery_modules

    modules = discovery_modules(tool, args, workdir) if workdir in (root, root / "tests") else []
    if modules and not any(arg.startswith("-") for arg in args):
        missing = [name for name in ("wsl_trial_targeted.py", "wsl_trial_snapshot.py")
                   if not (root / "scripts" / name).is_file()]
        if missing:
            _announce("targeted tests stay on Windows: missing " + ", ".join(missing) + ".")
            return None
        try:
            from run_tests_parallel import parse_options
            from wsl_trial_targeted import parallel

            options = parse_options([*DISCOVERY_FLAGS, *(Path(m).stem for m in modules)])
        except ImportError as exc:
            _announce(f"targeted tests stay on Windows: cannot load WSL2 runner ({exc}).")
            return None
        return parallel(root, options)
    raw = [str(a) for a in (invocation if invocation is not None else args)]

    def portable(arg):
        path, sep, node = arg.partition("::")
        return path.replace("\\", "/") + sep + node if "\\" in path and (workdir / path).exists() else arg

    args, raw = list(map(portable, args)), list(map(portable, raw))
    reason = _validate(tool, args, raw, workdir, root)
    if reason:
        _announce(f"targeted command stays native on Windows: {reason}.")
        return None
    spec = {"tool": tool, "args": raw, "cwd": workdir.relative_to(root).as_posix() or "."}
    if [str(a) for a in args] != raw:
        spec["check"] = [str(a) for a in args]
    if tool == "pytest" and os.environ.get("PYTEST_ADDOPTS"):
        spec["env"] = {"PYTEST_ADDOPTS": os.environ["PYTEST_ADDOPTS"]}
    missing = [name for name in ("wsl_trial.py", "wsl_trial_guest.py", "wsl_trial_snapshot.py",
                                 "run_wsl_regression.py")
               if not (root / "scripts" / name).is_file()]
    if missing:
        _announce("targeted selection stays on Windows: missing " + ", ".join(missing) + ".")
        return None
    try:
        import run_wsl_regression as runner

        for module, why in runner.NATIVE.items():
            if any(re.search(rf"(?:^|[./]){re.escape(Path(module).stem)}(?:[.:]|$)", a) for a in args):
                _announce(f"Windows-only selection: {why}")
                return None
        backend = runner.select_backend(None)
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        _announce(f"targeted selection stays on Windows: cannot check WSL2 ({exc}).")
        return None
    if backend != "wsl2":
        detail = {"windows-disabled": "WSL2 acceleration is off in Studio settings",
                  "windows-fallback": "WSL2 preflight unavailable",
                  "native": "this platform is not Windows"}.get(backend, str(backend))
        _announce(f"{tool} targeted selection stays on Windows: {detail}.")
        return None
    if tool == "pytest" and not _wsl_pytest_available():
        _announce("pytest targeted selection stays on Windows: WSL2 lacks pytest.")
        return None
    try:
        from wsl_trial_snapshot import single_flight, snapshot

        with snapshot(root, sealed=False) as snap:
            identity = dict(
                entry="discovery", snapshot=snap.sha, tree=snap.tree, selection=spec, backend=backend,
                platform=sys.platform, python=sys.version, executable=sys.executable,
                executor=_executor_hashes(root),
            )

            def run():
                return _run_selection(root, snap, spec)

            return single_flight(root, identity, run)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        _announce(f"Targeted selection could not complete: {exc}")
        return 1
