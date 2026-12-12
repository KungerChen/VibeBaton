"""Run each tests/test_*.py module in its own process, several at a time.

Each module runs as `python -m unittest discover -s tests -p <file>` from the
repo root, with the repo's src prepended to PYTHONPATH. Output is shown only
for modules that fail. A module that runs zero tests counts as a failure.

Some tests time real work and fail only while the machine is busy, so a module
that fails is run again at once. If it passes then, it is reported as FLAKY and
does not fail the run. If it fails again, no further modules are started; when
the running ones have finished, it gets one more run on its own:

- it fails alone too: the run ends there. The modules that never started are
  listed as NOT RUN, and the failures reported are the ones known so far.
- it passes alone: it is FLAKY, and the remaining modules run.

--keep-going runs every module before those solo runs, for a complete list of
failures. --no-retry takes the first failure of a module as final.

The last lines follow unittest's format (`Ran N tests in Xs`, then `OK (...)` or
`FAILED (...)`), so gate receipts and Studio read them like a serial run.

Usage: python scripts/run_tests_parallel.py [-j N] [--keep-going] [--no-retry] [module ...]
"""

import argparse
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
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
    parser.add_argument("--keep-going", action="store_true", help="run every module even after a failure is confirmed")
    parser.add_argument("--no-retry", action="store_true", help="do not rerun failed modules")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("modules", nargs="*", help="restrict to these modules, e.g. test_engine or tests/test_engine.py")
    args = parser.parse_args()
    root = args.root.resolve()
    tests_dir = root / "tests"

    if args.modules:
        paths = [tests_dir / f"{Path(m).stem}.py" for m in args.modules]
    else:
        paths = list(tests_dir.glob("test_*.py"))
    if not paths:
        parser.error(f"No test_*.py modules found in {tests_dir}")
    paths.sort(key=lambda p: p.stat().st_size, reverse=True)  # heaviest first keeps the tail short

    env = dict(os.environ)
    # On Windows patch.dict restores an empty value as a missing variable, and some Python builds drop
    # an empty variable as soon as it is set. A later Git command then rejects the entire inherited
    # sequence of configuration pairs, so a pair whose value is empty or already missing switches it off.
    count = env.get("GIT_CONFIG_COUNT", "")
    if sys.platform == "win32" and count.isdecimal() and any(
        not env.get(f"GIT_CONFIG_VALUE_{index}") for index in range(int(count))
    ):
        env["GIT_CONFIG_COUNT"] = "0"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root / "src"), env.get("PYTHONPATH")]))

    started = time.monotonic()
    results = {}
    flaky = []
    queue = deque(paths)
    failed_twice = []  # failed in the pool and on the recheck; each gets a solo run once the pool is idle
    lock = threading.Lock()  # guards the lists above and keeps one module's output together
    stop = threading.Event()

    def attempt(path, tag, label):
        name, ok, tests, skipped, seconds, output = run_module(root, path, env)
        with lock:
            results[name] = (ok, tests, skipped)
            print(f"{tag} {'ok  ' if ok else 'FAIL'} {name:<45} {tests:>4} tests {seconds:7.1f}s", flush=True)
            if not ok:
                show_output(name, output, label)
        return ok

    def worker():
        while True:
            with lock:
                if stop.is_set() or not queue:
                    return
                path = queue.popleft()
                tag = f"[{len(paths) - len(queue):>3}/{len(paths)}]"
            if attempt(path, tag, "parallel run"):
                continue
            passed_recheck = not args.no_retry and attempt(path, "[recheck]", "recheck")
            with lock:
                if passed_recheck:
                    flaky.append(path.name)
                    continue
                failed_twice.append(path)
                if not args.keep_going:
                    stop.set()

    confirmed = False
    while queue and not confirmed:
        stop.clear()
        with ThreadPoolExecutor(max_workers=args.j) as pool:
            for job in [pool.submit(worker) for _ in range(args.j)]:
                job.result()
        while failed_twice:
            path = failed_twice.pop()
            if not args.no_retry and attempt(path, "[solo]   ", "solo run"):
                flaky.append(path.name)
            else:
                confirmed = True

    failed = sorted(n for n, (ok, _, _) in results.items() if not ok)
    not_run = sorted(path.name for path in queue)
    total_tests = sum(tests for _, tests, _ in results.values())
    total_skipped = sum(skipped for _, _, skipped in results.values())
    wall = time.monotonic() - started
    print(f"\n{len(paths)} modules, {len(failed)} failed, {len(flaky)} flaky, {len(not_run)} not run (-j {args.j})")
    for name in sorted(flaky):
        print(f"FLAKY: {name}")
    for name in failed:
        print(f"FAILED: {name}")
    for name in not_run:
        print(f"NOT RUN: {name}")
    print("-" * 70)
    print(f"Ran {total_tests} tests in {wall:.3f}s\n")
    notes = [f"not_run={len(not_run)}"] if not_run else []
    notes += [f"skipped={total_skipped}"] if total_skipped else []
    notes += [f"flaky={len(flaky)}"] if flaky else []
    if failed:
        print(f"FAILED (modules={len(failed)}{''.join(', ' + n for n in notes)})")
    else:
        print("OK" + (f" ({', '.join(notes)})" if notes else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
