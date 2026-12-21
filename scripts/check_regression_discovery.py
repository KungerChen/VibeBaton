"""Exercise direct discovery in a two-module fixture. Never run the project's full suite."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap

_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

REAL_FILES = (
    "pyproject.toml", "conftest.py", "tests/__init__.py", "tests/_regression/__init__.py",
    "scripts/regression_discovery.py", "scripts/wsl_trial_discovery.py",
    "src/vibebaton/regression_commands.py",
)
RUNNER_STUB = """\
import os, sys
NATIVE = {}
def select_backend(options=None):
    backend = os.environ.get("FIXTURE_BACKEND", "wsl2")
    print(f"fixture backend {backend}", flush=True)
    return backend
if __name__ == "__main__":
    raise SystemExit(7 if sys.argv[1:] == ["--standalone"] else 8)
"""
TARGETED_STUB = """\
import json, os
from pathlib import Path
def parallel(root, options, *, context=None):
    Path(root, "fixture-parallel.json").write_text(json.dumps({
        "modules": list(options.modules), "j": options.j, "heavy_jobs": options.heavy_jobs,
        "keep_going": options.keep_going, "no_retry": options.no_retry, "context": context}))
    return int(os.environ.get("FIXTURE_RC", "9"))
"""
SNAPSHOT_STUB = """\
from contextlib import contextmanager
from dataclasses import dataclass
import json, os
from pathlib import Path
@dataclass(frozen=True)
class Snapshot:
    sha: str
    tree: str
    env: dict
@contextmanager
def snapshot(root, sealed=False):
    Path(root, "fixture-snapshot.json").write_text("entered")
    yield Snapshot("a" * 40, "b" * 40, dict(os.environ, FIXTURE_SNAP="1"))
    Path(root, "fixture-snapshot.json").write_text("exited")
def single_flight(root, identity, run):
    path = Path(root, "fixture-flights.json")
    data = json.loads(path.read_text()) if path.exists() else {}
    key = json.dumps(identity, sort_keys=True)
    if key not in data:
        data[key] = run()
        path.write_text(json.dumps(data))
    return data[key]
"""
SELECTION_STUB = """\
import json, os, sys
from pathlib import Path
DISTRO = "Ubuntu-24.04"
def main():
    if sys.argv[1:2] != ["selection"]:
        return 8
    root = Path(__file__).resolve().parents[1]
    spec = json.loads(Path(sys.argv[sys.argv.index("--selection") + 1]).read_text())
    path = root / "fixture-selection.json"
    calls = json.loads(path.read_text()) if path.exists() else []
    calls.append(dict(spec=spec, snap_env=os.environ.get("FIXTURE_SNAP"), argv=sys.argv[1:]))
    path.write_text(json.dumps(calls), encoding="utf-8")
    out = Path(sys.argv[4])
    out.mkdir()
    (out / "results.json").write_text(json.dumps(dict(candidate=sys.argv[2], source_tree="b"*40,
                                                      selected=[["Local.test_ok", False]])))
    print("fixture selection output", flush=True)
    return int(os.environ.get("FIXTURE_RC", "0"))
if __name__ == "__main__":
    raise SystemExit(main())
"""
PARALLEL_STUB = """\
import argparse
from pathlib import Path
def parse_options(argv, *, parser=None):
    p = parser or argparse.ArgumentParser()
    p.add_argument("-j", type=int, default=8)
    p.add_argument("--heavy-jobs", type=int, default=4)
    p.add_argument("--metrics-dir", type=Path, default=None)
    p.add_argument("--keep-going", action="store_true")
    p.add_argument("--no-retry", action="store_true")
    p.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("modules", nargs="*")
    return p.parse_args(argv)
"""
LOCK_STUB = """\
from pathlib import Path
def regression_state_dir(root):
    path = Path(root) / ".fixture-state"
    path.mkdir(parents=True, exist_ok=True)
    return path
"""
HARNESS = """\
import contextlib, io, json, os, runpy, sys
import tempfile  # Cache the real shutil.rmtree before call() spoofs sys.platform.
from pathlib import Path
root = Path(__file__).resolve().parent
dispatch = runpy.run_path(str(root / "scripts/regression_discovery.py"))["dispatch"]
NAMES = ("fixture-parallel.json", "fixture-selection.json", "fixture-snapshot.json", "fixture-flights.json")

def reset():
    for name in NAMES:
        (root / name).unlink(missing_ok=True)

def call(tool, args, *, backend="wsl2", rc="0", platform="win32", cwd=None):
    old_platform, old_cwd = sys.platform, Path.cwd()
    old_env = {key: os.environ.get(key) for key in ("FIXTURE_BACKEND", "FIXTURE_RC")}
    os.environ["FIXTURE_BACKEND"], os.environ["FIXTURE_RC"] = backend, rc
    sys.platform = platform
    if cwd is not None:
        os.chdir(root / cwd)
    err, out = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = dispatch(tool, args)
    finally:
        sys.platform, os.chdir(old_cwd)
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return code, err.getvalue(), out.getvalue()

def selected():
    return json.loads((root / "fixture-selection.json").read_text())

reset()
code, err, _ = call("unittest", ["tests.test_a"], platform="linux")
assert code is None and not (root / "fixture-parallel.json").exists(), (code, err)

reset()
code, err, _ = call("unittest", ["tests.test_a"], rc="9")
info = json.loads((root / "fixture-parallel.json").read_text())
assert code == 9 and info["modules"] == ["test_a"] and info["no_retry"] and info["keep_going"], (code, info, err)
reset()
code, err, _ = call("pytest", ["tests/test_a.py"], rc="9")
info = json.loads((root / "fixture-parallel.json").read_text())
assert code == 9 and info["modules"] == ["test_a"], ("pytest module", code, info, err)

reset()
code, err, out = call("unittest", ["tests.test_a.Local.test_ok"], rc="0")
assert code == 0 and len(selected()) == 1, (code, err, out)
first = selected()[0]
assert first["spec"]["tool"] == "unittest" and first["spec"]["args"] == ["tests.test_a.Local.test_ok"]
assert first["spec"]["cwd"] == "." and first["snap_env"] == "1"
assert (root / "fixture-snapshot.json").read_text() == "exited"
code, err, out = call("unittest", ["tests.test_a.Local.test_ok"], rc="0")
assert code == 0 and len(selected()) == 1, ("duplicate was not shared", code, err)
code, err, out = call("unittest", ["tests.test_b.Local.test_ok"], rc="5")
assert code == 5 and len(selected()) == 2, (code, err, out)
code, err, out = call("unittest", ["tests.test_b.Local.test_ok"], rc="5")
assert code == 5 and len(selected()) == 2, ("failed duplicate was not shared", code, err)

reset()
code, err, out = call("unittest", ["discover", "-s", "tests", "-k", "ok"])
assert code == 0 and selected()[0]["spec"]["args"] == ["discover", "-s", "tests", "-k", "ok"], (code, err)
reset()
code, err, out = call("unittest", ["test_a.Local.test_ok"], cwd="tests")
assert code == 0 and selected()[0]["spec"]["cwd"] == "tests", (code, err)

reset()
code, err, out = call("unittest", ["tests.test_a.Local.test_ok"], backend="windows-disabled")
assert code is None and not (root / "fixture-snapshot.json").exists(), (code, err)
assert "stays on Windows" in err and "acceleration is off" in err, err
reset()
code, err, out = call("unittest", ["tests.test_a.Local.test_ok"], backend="windows-fallback")
assert code is None and not (root / "fixture-snapshot.json").exists(), (code, err)
assert "preflight unavailable" in err, err

reset()
code, err, out = call("pytest", ["--collect-only"])
assert code is None and not (root / "fixture-snapshot.json").exists() and "collection" in err, (code, err)
reset()
code, err, out = call("pytest", ["--hypothesis-seed=1", "tests/test_a.py"])
assert code is None and not (root / "fixture-snapshot.json").exists() and "unsupported" in err, (code, err)

reset()
saved_path = os.environ.get("PATH", "")
os.environ["PATH"] = ""
try:
    code, err, out = call("pytest", ["-k", "ok"])
finally:
    os.environ["PATH"] = saved_path
assert code is None and not (root / "fixture-snapshot.json").exists(), (code, err)
assert "pytest" in err and "stays on Windows" in err, err
print("targeted discovery routing fixture passed")
"""


def prepare(source: Path, root: Path) -> None:
    for rel in REAL_FILES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, root / rel)
    (root / "scripts/run_wsl_regression.py").write_text(RUNNER_STUB, encoding="utf-8")
    for name in ("a", "b"):
        (root / f"tests/test_{name}.py").write_text(
            "import unittest\nfrom pathlib import Path\nclass Local(unittest.TestCase):\n"
            "    def test_ok(self):\n        (Path(__file__).parents[1] / 'ran').touch()\n",
            encoding="utf-8")


def check(root: Path) -> None:
    source = Path(__file__).resolve().parents[1]
    prepare(source, root)
    marker = root / "ran"

    def verify(args, code, *, cwd=root, collect=False, observe=False):
        marker.unlink(missing_ok=True)
        env = dict(os.environ, PYTEST_ADDOPTS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        if observe:
            cases = root / (args.split()[0] + ".json")
            env.update(_VIBEBATON_WSL_SELECTION="1", _VIBEBATON_CASES=str(cases))
        proc = subprocess.run([sys.executable, "-B", "-m", *args.split()], cwd=cwd, capture_output=True,
                              env=env, **_NO_WINDOW)
        if observe:
            self_case, = json.loads(cases.read_bytes())
            assert self_case[0].endswith("test_ok") and self_case[1] is False, self_case
        if proc.returncode != code or marker.exists() != (code == 0 and not collect):
            raise AssertionError((args, proc.returncode, proc.stdout[-500:], proc.stderr[-500:]))

    for args in ("unittest", "unittest tests", "unittest discover -s tests", "unittest discover -s tests -t .",
                 "unittest discover -s tests -p test_*.py", "unittest tests.test_a tests.test_b"):
        verify(args, 7)
    verify("unittest discover", 7, cwd=root / "tests")
    verify(f"unittest discover -s {root.name}/tests", 7, cwd=root.parent)
    verify("unittest discover -s tests -p test_a.py", 0)
    verify("unittest discover -s tests -k ok", 0)
    verify("unittest tests.test_a.Local.test_ok", 0)
    verify("unittest tests.test_a.Local.test_ok", 0, observe=True)
    print("unittest discovery and targeted cases passed")
    if not find_spec("pytest"):
        print("pytest not installed, skipped pytest CLI checks")
    else:
        for args in ("pytest", "pytest tests -q", "pytest tests/test_a.py tests/test_b.py"):
            verify(args, 7)
        verify("pytest", 7, cwd=root / "tests")
        verify(f"pytest {root.name}/tests", 7, cwd=root.parent)
        verify("pytest -x", 2)
        verify("pytest tests/test_a.py::Local::test_ok", 0)
        verify("pytest --import-mode=importlib test_a.py", 0, cwd=root / "tests")
        verify("pytest -k ok", 0)
        verify("pytest --collect-only", 0, collect=True)
        verify("pytest tests/test_a.py::Local::test_ok", 0, observe=True)
        print("pytest discovery, unsupported options, collection and targeted cases passed")

    win = root.parent / "winrepo"
    prepare(source, win)
    (win / "scripts/wsl_trial_targeted.py").write_text(TARGETED_STUB, encoding="utf-8")
    (win / "scripts/wsl_trial_snapshot.py").write_text(SNAPSHOT_STUB, encoding="utf-8")
    (win / "scripts/wsl_trial.py").write_text(SELECTION_STUB, encoding="utf-8")
    (win / "scripts/wsl_trial_guest.py").write_text("# fixture placeholder\n", encoding="utf-8")
    (win / "scripts/run_tests_parallel.py").write_text(PARALLEL_STUB, encoding="utf-8")
    (win / "src/vibebaton/__init__.py").write_text("", encoding="utf-8")
    (win / "src/vibebaton/regression_lock.py").write_text(LOCK_STUB, encoding="utf-8")
    (win / "harness.py").write_text(textwrap.dedent(HARNESS), encoding="utf-8")
    env = dict(os.environ, PYTEST_ADDOPTS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.pop("PYTHONPATH", None)
    proc = subprocess.run([sys.executable, "-B", "harness.py"], cwd=win, capture_output=True,
                          text=True, env=env, **_NO_WINDOW)
    if proc.returncode:
        raise AssertionError((proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:]))
    print(proc.stdout.strip())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory) / "repo")
