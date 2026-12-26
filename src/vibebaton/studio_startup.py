"""Checks shared by the desktop launcher and its newly started Studio process."""

import ctypes
import hashlib
import json
import os
from pathlib import Path

from . import studio_settings
from .git_ops import probe_git
from .studio_build import _digest, needs_web_build

LAUNCH_ENV = "_VIBEBATON_STUDIO_STARTUP"
LAUNCH_HEADER = "X-VibeBaton-Startup"


def system_animates() -> bool:
    """Whether Windows shows animations. A browser that it starts at sign-in can read this too early, and then reports
    the opposite to every page until it is closed."""
    shown = ctypes.c_int()
    return os.name == "nt" and bool(
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(shown), 0) and shown.value)  # SPI_GETCLIENTAREAANIMATION


def _require(condition, step: str) -> None:
    if not condition:
        raise RuntimeError(f"Studio startup check failed ({step}). Check the local installation and relaunch.")


def check_protections(root: Path) -> list[str]:
    """Exercise real decision paths without creating a run, taking a gate slot or running tests."""
    from . import evidence, gates, regression_lock as lock, regression_proof
    from .engine import OrchestrationEngine, MilestoneSpec, PlanDAG
    from .regression_commands import classify_discovery

    full, single = "pytest tests", "python scripts/run_tests_parallel.py test_gates"
    _require(lock.has_regression_runner(root), "regression runner")
    m = MilestoneSpec("M1", "startup", gate_commands=[full, "python -m unittest discover -s tests", single])
    OrchestrationEngine._normalize_regression(root, PlanDAG("1", "startup", [m]), set(), "")
    _require(m.gate_commands == [lock.STUDIO_MILESTONE, single], "plan")
    _require(lock.managed_gate_root(m.gate_commands[0], root, "milestone") == root
             and lock.managed_gate_root(single, root, "task") is None
             and lock.targeted_modules(single, root) == ["test_gates.py"], "dispatch")
    try:
        lock.managed_gate_root(full, root, "task")
    except OSError:
        pass
    else:
        raise RuntimeError("Studio allowed a full regression outside a milestone")

    _require(classify_discovery("unittest", ["discover", "-s", "tests"], root) == "full"
             and classify_discovery("pytest", ["tests"], root) == "full"
             and classify_discovery("pytest", ["tests/test_gates.py"], root) == "targeted"
             and not lock.targeted_modules("pytest tests/test_gates.py -k probe", root), "discovery")
    result = dict(command=lock.STUDIO_MILESTONE, passed=True, exit_code=0)
    _require(gates.verify_regression is evidence.verify_regression is regression_proof.verify_regression
             and evidence._successful(result) and not evidence._successful(dict(result, regression_required=True)),
             "receipt")
    return ["plan", "dispatch", "discovery", "receipt"]


def runtime_snapshot(root: Path) -> dict:
    """Capture local changes too. HEAD by itself cannot identify the running code."""
    from . import web_server
    _require(root == Path(__file__).resolve().parents[2], "installation path")
    _require(not needs_web_build(root), "frontend changed during startup")
    routes = {(verb, path.pattern, handler) for verb, path, handler in web_server.ROUTES}
    for verb in ("GET", "PUT"):
        handler = f"_{verb.lower()}_regression_settings"
        _require((verb, "/api/studio-settings/regression", handler) in routes
                 and handler in web_server._LOCAL_DESKTOP_ONLY_HANDLERS
                 and callable(getattr(web_server._CanvasRequestHandler, handler, None)), "acceleration setting")
    paths = list((root / "src/vibebaton").rglob("*.py"))
    # These hooks run in other Python processes. Check them without importing pytest or discovering tests.
    for name, *entries in (
        ("conftest.py", "pytest_cmdline_main"), ("tests/__init__.py", "check_unittest"),
        ("tests/_regression/__init__.py", "load_tests"), ("scripts/regression_discovery.py", "dispatch"),
        ("scripts/run_tests_parallel.py", "main"), ("scripts/run_wsl_regression.py", "automatic"),
        ("scripts/wsl_trial_targeted.py", "parallel"), ("scripts/wsl_trial_discovery.py", "route"),
        ("scripts/wsl_trial_snapshot.py", "snapshot", "single_flight"),
    ):
        path = root / name
        _require(path.resolve().is_relative_to(root)
                 and set(entries) <= set(compile(path.read_bytes(), name, "exec").co_names), name)
        paths.append(path)
    paths.extend(root / "scripts" / name for name in (
        "launch_studio.pyw", "regression_metrics.py", "wsl_trial.py", "wsl_trial_checkout.py",
        "wsl_trial_guest.py", "wsl_trial_observer.py", "wsl_trial_studio.py"))
    paths.append(root / "web/dist/.studio-build")
    head = probe_git(root, "rev-parse", "--short=8", "HEAD")
    return dict(revision=head.stdout.strip() if head and not head.returncode else "local",
                fingerprint=_digest(root, paths)[:16], protections=check_protections(root))


def startup_proof(nonce: str, repo: Path, credentials: Path, runtime: dict) -> str:
    # Only the new child inherits the random launch ID. Never send that ID or the paths over HTTP.
    value = [nonce, str(Path(__file__).resolve()), str(repo), str(credentials),
             runtime, studio_settings.regression_settings(credentials)]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def server_startup(repo: Path, credentials: Path, static_dir: Path) -> tuple[dict | None, str]:
    nonce = os.environ.pop(LAUNCH_ENV, None)
    if not nonce:
        return None, ""
    root = Path(__file__).resolve().parents[2]
    _require(static_dir == (root / "web/dist").resolve(), "frontend directory")
    runtime = runtime_snapshot(root)
    return runtime, startup_proof(nonce, repo, credentials, runtime)
