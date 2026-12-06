"""Run each tests/test_*.py module in its own process, several at a time.

Each module runs as `python -m unittest discover -s tests -p <file>` from the
repo root, with the repo's src prepended to PYTHONPATH. Output is shown only
for modules that fail. A module that runs zero tests counts as a failure.

A module that fails is run once more on its own after the others finish: some
tests time real work and can fail only while the machine is busy. If it passes
alone it is reported as FLAKY and does not fail the run; --no-retry turns this off.

The last lines follow unittest's format (`Ran N tests in Xs`, then `OK (...)` or
`FAILED (...)`), so gate receipts and Studio read them like a serial run.

Usage: python scripts/run_tests_parallel.py [-j N] [--no-retry] [module ...]
"""

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_JOBS = 14


def run_module(root, path, env):
    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", path.name],
        cwd=root,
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


def show_output(name, output, label):
    print(f"===== {name} output ({label}) =====", flush=True)
    sys.stdout.buffer.write(output)
    print(f"\n===== end {name} =====", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-j", type=int, default=DEFAULT_JOBS, help=f"modules to run at once (default {DEFAULT_JOBS})")
    parser.add_argument("--no-retry", action="store_true", help="do not rerun failed modules on their own")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("modules", nargs="*", help="restrict to these modules, e.g. test_engine or tests/test_engine.py")
    args = parser.parse_args()
    root = args.root.resolve()
    tests_dir = root / "tests"

    if args.modules:
        paths = [tests_dir / f"{Path(m).stem}.py" for m in args.modules]
    else:
        paths = list(tests_dir.glob("test_*.py"))
    paths.sort(key=lambda p: p.stat().st_size, reverse=True)  # heaviest first keeps the tail short

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root / "src"), env.get("PYTHONPATH")]))

    started = time.monotonic()
    results = {}
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        futures = [pool.submit(run_module, root, p, env) for p in paths]
        for done, future in enumerate(as_completed(futures), 1):
            name, ok, tests, skipped, seconds, output = future.result()
            results[name] = (ok, tests, skipped)
            print(f"[{done:>3}/{len(paths)}] {'ok  ' if ok else 'FAIL'} {name:<45} {tests:>4} tests {seconds:7.1f}s", flush=True)
            if not ok:
                show_output(name, output, "parallel run")

    flaky = []
    for name in sorted(n for n, (ok, _, _) in results.items() if not ok):
        if args.no_retry:
            break
        _, ok, tests, skipped, seconds, output = run_module(root, tests_dir / name, env)
        print(f"[retry] {'ok  ' if ok else 'FAIL'} {name:<45} {tests:>4} tests {seconds:7.1f}s", flush=True)
        if ok:
            flaky.append(name)
            results[name] = (ok, tests, skipped)
        else:
            show_output(name, output, "solo retry")

    failed = sorted(n for n, (ok, _, _) in results.items() if not ok)
    total_tests = sum(tests for _, tests, _ in results.values())
    total_skipped = sum(skipped for _, _, skipped in results.values())
    wall = time.monotonic() - started
    print(f"\n{len(paths)} modules, {len(failed)} failed, {len(flaky)} flaky (-j {args.j})")
    for name in flaky:
        print(f"FLAKY: {name}")
    for name in failed:
        print(f"FAILED: {name}")
    print("-" * 70)
    print(f"Ran {total_tests} tests in {wall:.3f}s\n")
    notes = [f"skipped={total_skipped}"] if total_skipped else []
    notes += [f"flaky={len(flaky)}"] if flaky else []
    if failed:
        print(f"FAILED (modules={len(failed)}{''.join(', ' + n for n in notes)})")
    else:
        print("OK" + (f" ({', '.join(notes)})" if notes else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
