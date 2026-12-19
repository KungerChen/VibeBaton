"""unittest skips tests/__init__.py for 'discover -s tests' but visits child packages."""
import sys


def check_unittest():
    # The runner's per-module worker uses the discovery API, not this CLI.
    if getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None) == "unittest.__main__":
        from pathlib import Path
        from runpy import run_path
        hook = Path(__file__).resolve().parents[2] / "scripts/regression_discovery.py"
        result = run_path(str(hook))["dispatch"]("unittest", sys.argv[1:])
        if result is not None:
            raise SystemExit(result)


def load_tests(loader, suite, pattern):
    check_unittest()
    return suite
