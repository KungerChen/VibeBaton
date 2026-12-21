"""Direct test discovery uses the shared selection and targeted routing rules."""
from contextlib import contextmanager
import os
from pathlib import Path
from runpy import run_path
import subprocess
import sys

_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


@contextmanager
def _paths(root: Path):
    entries = [str(root / "scripts"), str(root / "src")]
    old = sys.path[:]
    sys.path[:0] = entries
    try:
        yield
    finally:
        sys.path[:] = old


def dispatch(tool: str, args: list[str], *, invocation: list[str] | None = None, config=None) -> int | None:
    root = Path(__file__).resolve().parents[1]
    classify = run_path(str(root / "src/vibebaton/regression_commands.py"))["classify_discovery"]
    selection = classify(tool, args, Path.cwd(), repo=root)
    if os.environ.get("_VIBEBATON_WSL_SELECTION") == "1":
        if selection == "targeted":
            output = os.environ.pop("_VIBEBATON_CASES", None)
            if output:
                observe = run_path(str(root / "scripts/wsl_trial_discovery.py"))["observe_selection"]
                observe(tool, Path(output), config)
            return None
        print("WSL2 selection must remain targeted. Use the project full-suite entry instead.",
              file=sys.stderr)
        return 2
    if selection == "targeted":
        if sys.platform != "win32" or os.environ.get("_VIBEBATON_NATIVE_ROOT") == str(root):
            return None
        helper = root / "scripts" / "wsl_trial_discovery.py"
        if not helper.is_file():
            print("[vibebaton] Targeted tests stay on Windows: missing scripts/wsl_trial_discovery.py.",
                  file=sys.stderr)
            return None
        with _paths(root):
            route = run_path(str(helper))["route"]
            try:
                return route(root, tool, args, Path.cwd().resolve(), invocation=invocation)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                print(f"[vibebaton] Targeted routing could not complete: {exc}", file=sys.stderr)
                return 1
    if selection != "full":
        print("Cannot preserve these full-suite options. Use "
              "python -I -B -X utf8 scripts/run_wsl_regression.py --standalone.", file=sys.stderr)
        return 2
    return subprocess.call([sys.executable, "-I", "-B", "-X", "utf8",
                            "scripts/run_wsl_regression.py", "--standalone"], cwd=root, **_NO_WINDOW)
