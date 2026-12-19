"""Direct test discovery uses the same selection rules as Studio, even without PYTHONPATH."""
from pathlib import Path
from runpy import run_path
import subprocess
import sys


def dispatch(tool: str, args: list[str]) -> int | None:
    root = Path(__file__).resolve().parents[1]
    classify = run_path(str(root / "src/vibebaton/regression_commands.py"))["classify_discovery"]
    selection = classify(tool, args, Path.cwd(), repo=root)
    if selection == "targeted":
        return None
    if selection != "full":
        print("Cannot preserve these full-suite options. Use "
              "python -I -B -X utf8 scripts/run_wsl_regression.py --standalone.", file=sys.stderr)
        return 2
    return subprocess.call([sys.executable, "-I", "-B", "-X", "utf8",
                            "scripts/run_wsl_regression.py", "--standalone"], cwd=root)
