"""Run each tests/test_*.py module in its own process, several at a time.

Each module runs as `python -m unittest discover -s tests -p <file>` from the
repo root, with the repo's src prepended to PYTHONPATH. Output is shown only
for modules that fail. A module that runs zero tests counts as a failure.

Usage: python scripts/run_tests_parallel.py [-j N] [module ...]
"""

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
DEFAULT_JOBS = 14


def run_module(path, env):
    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", path.name],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    # Keep raw bytes: the child encodes per PYTHONIOENCODING/locale, so pass them through untouched.
    ran = re.search(rb"^Ran (\d+) tests? in", proc.stdout, re.M)
    skipped = re.search(rb"skipped=(\d+)", proc.stdout)
    tests = int(ran.group(1)) if ran else 0
    ok = proc.returncode == 0 and tests > 0
    return path.name, ok, tests, int(skipped.group(1)) if skipped else 0, time.monotonic() - started, proc.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-j", type=int, default=DEFAULT_JOBS, help=f"modules to run at once (default {DEFAULT_JOBS})")
    parser.add_argument("modules", nargs="*", help="restrict to these modules, e.g. test_engine or tests/test_engine.py")
    args = parser.parse_args()

    if args.modules:
        paths = [TESTS / f"{Path(m).stem}.py" for m in args.modules]
    else:
        paths = list(TESTS.glob("test_*.py"))
    paths.sort(key=lambda p: p.stat().st_size, reverse=True)  # heaviest first keeps the tail short

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), env.get("PYTHONPATH")]))

    started = time.monotonic()
    total_tests = total_skipped = 0
    failed = []
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        futures = [pool.submit(run_module, p, env) for p in paths]
        for done, future in enumerate(as_completed(futures), 1):
            name, ok, tests, skipped, seconds, output = future.result()
            total_tests += tests
            total_skipped += skipped
            print(f"[{done:>3}/{len(paths)}] {'ok  ' if ok else 'FAIL'} {name:<45} {tests:>4} tests {seconds:7.1f}s", flush=True)
            if not ok:
                failed.append(name)
                print(f"===== {name} output =====", flush=True)
                sys.stdout.buffer.write(output)
                print(f"\n===== end {name} =====", flush=True)

    print(f"\n{len(paths)} modules, {total_tests} tests, {total_skipped} skipped, "
          f"{len(failed)} failed modules, {time.monotonic() - started:.1f}s wall (-j {args.j})")
    for name in sorted(failed):
        print(f"FAILED: {name}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
