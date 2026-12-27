"""Run each tests/test_*.py module in its own process, several at a time.

Run from the repo root with its src prepended to PYTHONPATH. A module that
runs zero tests counts as a failure. Full runs queue across linked worktrees.
Windows defaults to WSL2 plus native checks (Studio > Preferences > Advanced).
Named modules skip the full queue. Listing the entire suite still selects the full regression.

On failure, rerun the whole module. If it passes, report FLAKY. Otherwise
stop dispatch, drain the pool and check it once more on its own. Resume on
recovery, or report the remaining modules as NOT RUN on confirmed failure.

--keep-going covers all modules before solo checks. It defers the first
recheck of heavy modules until the pool is idle. --no-retry takes the first
failure as final. --metrics-dir records each attempt in a per-run JSONL file
including direct subprocess.run Git timings in the module interpreter.

The final unittest-style summary is consumed by gate receipts and Studio.
"""

import argparse
import hashlib
import json
import math
import os
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, nullcontext
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
SOURCE = DEFAULT_ROOT.parents[1] if DEFAULT_ROOT.name == "_assets" else DEFAULT_ROOT / "src"
sys.path[:0] = [str(SOURCE), str(DEFAULT_ROOT / "scripts")]
import regression_metrics as metrics
from vibebaton.regression_lock import STUDIO_GATE, full_run_slot, has_regression_runner, regression_state_dir

DEFAULT_JOBS = 8 if sys.platform == "win32" else 14
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
# The first two groups cover the 14 concurrency probes and modules with >=500 direct Git calls
# in the first full Windows profile (baa482e, first attempts only).
# The final pair exercises CLI stub readiness and process cleanup after timeout.
GIT_HEAVY_CALLS = 500
HEAVY = frozenset("""
    test_assistant_cards_api test_wave1_engine_git_db test_engine_lineage
    test_wave1_cli_sandbox test_engine_notifications test_failure_diagnosis_web
    test_final_gate_background test_gates test_conflict_resolver_engine
    test_conflict_resolver_gate test_conflict_resolver_merge
    test_conflict_resolver_merge_direct
    test_lineage_e2e test_handoff_and_retry_model_engine test_node_models_engine
    test_approval_policy_milestone test_engine_lean_flow

    test_failure_actions test_handoff_and_retry_model_api test_limit_circuit_breaker
    test_failure_diagnosis test_guided_api test_guided_lineage_api test_conflict_resolver
    test_final_gate_background_busy test_approval_policy_web test_plan_signoff
    test_approval_policy_deferral test_signoff_diff test_approval_policy_negative
    test_plan_lint_engine test_gate_receipts test_approval_policy_signoff
    test_commit_identity test_commit_failure_patch

    test_assistant_chat_integration test_cli_usage_billing
""".split())
# File size alone starts some of the longest modules late on a cold checkout.
COLD_PRIORITY = {
    name: idx
    for idx, name in enumerate(reversed((
        "test_unattended_dispatch",
        "test_run_recovery_milestones",
        "test_repair_milestones",
        "test_unattended_dispatch_more",
        "test_guided_session_api",
        "test_run_recovery",
        "test_unattended_engine",
        "test_limited_repairs",
        "test_web_fullstack",
        "test_repair_distribution",
        "test_web_server",
        "test_repair_routing",
        "test_repair_task_sequences",
        "test_milestone_recovery",
        "test_repair_restart",
        "test_repair_engine",
        "test_benchmark_harness",
        "test_desktop_session",
        "test_run_tests_parallel",
        "test_repair_walkthrough",
        "test_no_console_window",
        "test_handoff_and_retry_model_engine",
        "test_node_models_engine",
        "test_final_gate_background",
        "test_failure_actions",
    )), start=1)
}


def history_path(root):
    host = hashlib.sha256(socket.gethostname().encode()).hexdigest()[:16]
    return regression_state_dir(root) / f"history-{sys.platform}-{host}.json"


def read_history(path):
    try:
        runs = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(runs, list):
            return [run for run in runs[-5:] if isinstance(run, dict) and all(
                type(value) in (float, int) and math.isfinite(value) and value >= 0 for value in run.values()
            )]
    except (OSError, ValueError, OverflowError):
        pass  # History is only a scheduling hint.
    return []


def append_history(path, history, values):
    try:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(history[-4:] + [values]), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        print(f"Could not save scheduling history ({type(exc).__name__})", file=sys.stderr)


def medians(history):
    names = {name for run in history for name in run}
    return {name: statistics.median(run[name] for run in history if name in run) for name in names}


def sort_modules(paths, history, heavy_modules):
    times = medians(history)

    def priority(path):
        if path.name in times:
            return 3, times[path.name], 0
        cold = COLD_PRIORITY.get(path.stem, 0)
        if cold:
            return 2, cold, path.stat().st_size
        return int(path.stem in heavy_modules), 0, path.stat().st_size

    paths.sort(key=priority, reverse=True)


def commit_id(root, env):
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], env=env, cwd=root,
                              capture_output=True, timeout=10, stdin=subprocess.DEVNULL, **_NO_WINDOW)
        if proc.returncode == 0 and re.fullmatch(rb"[0-9a-f]{40,64}", proc.stdout.strip()):
            return proc.stdout.strip().decode("ascii")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def run_module(root, path, env, scratch, measure, collect=False):
    data_path = scratch / f"{uuid.uuid4().hex}.json"
    mode = "evidence" if collect else ("metrics" if measure else "plain")
    command = [sys.executable, metrics.__file__, str(data_path), mode,
               "discover", "-s", "tests", "-p", path.name]
    record = {"module": path.name, "started_at": metrics.local_now(), "start_monotonic": time.monotonic()}
    try:
        # Local Studio credentials can silently add opencode_http to a fixture's providers.
        # Give each attempt a fresh home, including subprocesses started by its tests.
        home = data_path.with_suffix(".home")
        home.mkdir()
        env = dict(env, HOME=str(home), USERPROFILE=str(home), _VIBEBATON_NATIVE_ROOT=str(root))
        env.pop("OPENCODE_API_KEY", None)
        with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **_NO_WINDOW) as proc:
            try:
                output, _ = proc.communicate()
                record.update(pid=proc.pid, exit_code=proc.returncode)
            except BaseException:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait()
                raise
    except OSError as exc:
        output = f"Could not launch module: {exc}\n".encode("utf-8")
        record.update(pid=None, exit_code=None, launch_error=type(exc).__name__)
    record.update(end_monotonic=time.monotonic(), ended_at=metrics.local_now())
    record["seconds"] = record["end_monotonic"] - record["start_monotonic"]
    # A test may print a convincing unittest summary or exit before discovery finishes.
    # Count only the structured result returned by this attempt's runner.
    samples = []
    try:
        data = json.loads(data_path.read_text(encoding="utf-8"))
        tests, skipped = data["tests"], data["skipped"]
        if type(tests) is not int or type(skipped) is not int or min(tests, skipped) < 0:
            raise ValueError("invalid unittest counts")
        record.update(tests=tests, skipped=skipped, ok=record["exit_code"] == 0 and tests > 0 and data["ok"] is True)
        if measure:
            record.update(failed_ids=data["failed_ids"], git=metrics.git_stats(data["git_samples"]))
            samples = data["git_samples"]
        if collect:
            record["cases"] = data["cases"]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        record.update(tests=0, skipped=0, ok=False, git=None, failed_ids=None, result_error=type(exc).__name__)
        if "launch_error" not in record:
            output += b"\nNo valid unittest result received from child.\n"
    return record, output, samples


def show_output(name, output, label):
    print(f"===== {name} output ({label}) =====", flush=True)
    sys.stdout.buffer.write(output)
    print(f"\n===== end {name} =====", flush=True)


def run_suite(args, root, paths, env, wait_sec):
    history_file = None if args.modules else history_path(root)
    history = read_history(history_file) if history_file else []
    git_file = history_file.with_name("git-counts-" + history_file.name) if history_file else None
    git_history = read_history(git_file) if git_file else []
    heavy_modules = HEAVY | {Path(name).stem for name, calls in medians(git_history).items()
                             if calls >= GIT_HEAVY_CALLS}
    sort_modules(paths, history, heavy_modules)
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stream = None
        collect = args.evidence is not None
        if collect:
            args.evidence.update(rows=[], observations=[])
        if args.metrics_dir or collect:
            run_id = uuid.uuid4().hex
            if args.metrics_dir:
                args.metrics_dir.mkdir(parents=True, exist_ok=True)
                stream = stack.enter_context((args.metrics_dir / f"{run_id}.jsonl").open("x", encoding="utf-8"))
            common = dict(run_id=run_id, commit=commit_id(root, env), jobs=args.j,
                          heavy_jobs=args.heavy_jobs, runner_pid=os.getpid(), queue_seconds=wait_sec)

        def emit(event, **fields):
            if not (stream or collect):
                return
            # Keep case IDs and skip reasons out of the ordinary scheduling metrics.
            cases = fields.pop("cases", None)
            row = dict(common, event=event, **fields)
            if collect:
                args.evidence["rows"].append(row)
                if cases is not None:
                    args.evidence["observations"].append(dict(cases=cases, **{
                        key: fields[key] for key in ("module", "pid", "tests", "skipped")}))
            if stream:
                print(json.dumps(row), file=stream, flush=True)

        def run(path):
            return run_module(root, path, env, scratch, bool(args.metrics_dir) or collect, collect)

        started = time.monotonic()
        emit("start", started_at=metrics.local_now(), start_monotonic=started, modules=len(paths),
             keep_going=args.keep_going, no_retry=args.no_retry, full_run=not args.modules)
        status, first_times, first_counts = dispatch(args, paths, run, emit, started, heavy_modules)
        if history_file and len(first_times) == len(paths):
            append_history(history_file, history, first_times)
            if len(first_counts) == len(paths):
                append_history(git_file, git_history, first_counts)
        return status


def dispatch(args, paths, run, emit, started, heavy_modules):
    # Only the dispatcher mutates the queues, totals, or JSONL stream.
    queue = paths.copy()
    results = {}
    first_times = {}
    first_counts = {}
    first_samples = []
    flaky = []
    deferred = []
    failed_twice = []
    samples = []
    first_failure = confirmed_failure = None
    serial_seconds = 0.0
    missing_metrics = 0

    def finish(outcome, number, serial=False):
        nonlocal first_failure, confirmed_failure, missing_metrics, serial_seconds
        record, output, timings = outcome
        name, ok = record["module"], record["ok"]
        results[name] = record
        if number == 1:
            first_times[name] = record["seconds"]
            tag = f"[{len(first_times):>3}/{len(paths)}]"
            if record.get("git") is not None:
                first_counts[name] = record["git"]["count"]
            first_samples.extend(timings)
        else:
            tag = "[recheck]" if number == 2 else "[solo]   "
        if serial:
            serial_seconds += record["seconds"]
        if (args.metrics_dir or args.evidence is not None) and record["git"] is None:
            missing_metrics += 1
            print(f"Missing child metrics for {name}", file=sys.stderr, flush=True)
        samples.extend(timings)
        if not ok:
            elapsed = record["end_monotonic"] - started
            if first_failure is None or elapsed < first_failure:
                first_failure = elapsed
            if args.no_retry or number == 3 or "launch_error" in record:
                if confirmed_failure is None or elapsed < confirmed_failure:
                    confirmed_failure = elapsed
        emit("attempt", **record, attempt=number, serial=serial, heavy=Path(name).stem in heavy_modules)
        print(f"{tag} {'ok  ' if ok else 'FAIL'} {name:<45} {record['tests']:>4} tests {record['seconds']:7.1f}s",
              flush=True)
        if not ok:
            show_output(name, output, ("parallel run", "recheck", "solo run")[number - 1])
        elif number > 1:
            flaky.append(name)
        return ok

    with ThreadPoolExecutor(max_workers=args.j) as pool:
        while queue and confirmed_failure is None:
            active = {}
            heavy_count = 0
            while active or queue:
                while queue and len(active) < args.j:
                    if not args.keep_going and (failed_twice or confirmed_failure is not None):
                        break
                    index = next((i for i, p in enumerate(queue)
                                  if heavy_count < args.heavy_jobs or p.stem not in heavy_modules), None)
                    if index is None:
                        break  # Only heavy modules remain; wait for a slot.
                    path = queue.pop(index)
                    heavy_count += path.stem in heavy_modules
                    active[pool.submit(run, path)] = (path, 1)
                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    path, number = active.pop(future)
                    heavy = path.stem in heavy_modules
                    heavy_count -= heavy
                    if finish(future.result(), number):
                        continue
                    if args.no_retry or "launch_error" in results[path.name]:
                        continue
                    if number == 2:
                        failed_twice.append(path)
                    elif heavy and args.keep_going:
                        deferred.append(path)
                    else:
                        heavy_count += heavy
                        active[pool.submit(run, path)] = (path, 2)

            for path in deferred:
                passed = finish(run(path), 2, serial=True)
                if not passed and "launch_error" not in results[path.name]:
                    failed_twice.append(path)
            deferred.clear()
            while failed_twice:
                path = failed_twice.pop()
                finish(run(path), 3, serial=True)

    failed = sorted(name for name, result in results.items() if not result["ok"])
    not_run = sorted(path.name for path in queue)
    total_tests = sum(result["tests"] for result in results.values())
    total_skipped = sum(result["skipped"] for result in results.values())
    ended = time.monotonic()
    wall = ended - started
    emit("summary", ended_at=metrics.local_now(), end_monotonic=ended, seconds=wall, tests=total_tests,
         skipped=total_skipped, flaky=sorted(flaky), failed=failed, not_run=not_run, exit_code=int(bool(failed)),
         first_failure_seconds=first_failure, confirmed_failure_seconds=confirmed_failure,
         serial_seconds=serial_seconds, missing_metrics=missing_metrics,
         git=metrics.git_stats(samples), first_git=metrics.git_stats(first_samples))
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
    return int(bool(failed)), first_times, first_counts


def parse_options(argv, *, parser=None):
    parser = parser or argparse.ArgumentParser()
    parser.description, parser.formatter_class = __doc__, argparse.RawDescriptionHelpFormatter
    parser.add_argument("-j", type=int, default=None, help=f"modules to run at once (default {DEFAULT_JOBS})")
    parser.add_argument("--heavy-jobs", type=int, help="concurrent heavy modules (default 4 on Windows, otherwise -j)")
    parser.add_argument("--metrics-dir", type=Path, help="directory for one JSONL file per run")
    parser.add_argument("--keep-going", action="store_true", help="run every module even after a failure is confirmed")
    parser.add_argument("--no-retry", action="store_true", help="do not rerun failed modules")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("modules", nargs="*", help="restrict to these modules, e.g. test_engine or tests/test_engine.py")
    args = parser.parse_args(argv)
    args.explicit_jobs = args.j is not None
    args.explicit_heavy_jobs = args.heavy_jobs is not None
    if args.j is None:
        args.j = DEFAULT_JOBS
    if args.heavy_jobs is None:
        args.heavy_jobs = 4 if sys.platform == "win32" else args.j
    if args.j < 1 or args.heavy_jobs < 1:
        parser.error("-j and --heavy-jobs must be positive")
    args.heavy_jobs = min(args.j, args.heavy_jobs)
    return args


def main(argv=None, *, locked_wait=None, evidence=None):
    parser = argparse.ArgumentParser()
    args = parse_options(argv, parser=parser)
    args.evidence = evidence
    root = args.root.resolve()
    tests_dir = root / "tests"

    paths = list(dict.fromkeys(tests_dir / f"{Path(m).stem}.py" for m in args.modules))
    # Only the coordinator passes locked_wait, never CLI arguments. A platform
    # partition can include every module and must not wait on its own parent.
    if locked_wait is None and (root / ".git").exists():
        supported = has_regression_runner(root)
        if supported and len(paths) > 1:
            inventory = set(tests_dir.glob("test_*.py"))
            if inventory and inventory.issubset(paths):
                if len(paths) != len(inventory):
                    parser.error("Full suite includes unexpected module names")
                args.modules = []
        legacy = root == DEFAULT_ROOT and (sys.platform == "win32" or STUDIO_GATE in os.environ)
        targeted = (args.modules and supported and (root / "scripts/wsl_trial_targeted.py").is_file()
                    and os.environ.get("_VIBEBATON_NATIVE_ROOT") != str(root)
                    and (sys.platform == "win32" or STUDIO_GATE in os.environ))
        if args.modules and supported and not targeted:
            print(f"Native parallel · {sys.platform} · {len(paths)} named modules", flush=True)
        if targeted or not args.modules and (supported or legacy):
            try:
                if targeted and STUDIO_GATE not in os.environ:
                    from wsl_trial_targeted import parallel
                    return parallel(root, args)
                from run_wsl_regression import automatic
                return automatic(root, args)
            except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
                sys.exit(f"Regression could not complete: {exc}")

    env = dict(os.environ)
    if locked_wait is not None:
        env.pop(STUDIO_GATE, None)
        env.pop("_VIBEBATON_REGRESSION_GATE", None)
    # On Windows patch.dict restores an empty value as a missing variable, and some Python builds drop
    # an empty variable as soon as it is set. A later Git command then rejects the entire inherited
    # sequence of configuration pairs, so a pair whose value is empty or already missing switches it off.
    count = env.get("GIT_CONFIG_COUNT", "")
    if sys.platform == "win32" and count.isdecimal() and any(
        not env.get(f"GIT_CONFIG_VALUE_{index}") for index in range(int(count))
    ):
        env["GIT_CONFIG_COUNT"] = "0"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root / "src"), env.get("PYTHONPATH")]))
    # Results must not depend on this host's ~/.dsh/.credentials.yaml: point DSH key lookups at a missing file.
    env["VIBEBATON_DSH_CREDENTIALS"] = str(root / ".no-dsh-credentials" / ".credentials.yaml")

    slot = (nullcontext(locked_wait or 0.0) if args.modules or locked_wait is not None
            else full_run_slot(root, env, report=lambda msg: print(msg, flush=True)))
    with slot as wait_sec:
        # A queued checkout can change before this invocation receives its slot.
        if not args.modules:
            paths = list(tests_dir.glob("test_*.py"))
        if not paths:
            parser.error(f"No test_*.py modules found in {tests_dir}")
        for path in paths:
            if not path.is_file():
                parser.error(f"Missing test module: {path.name}")
        return run_suite(args, root, paths, env, wait_sec)


if __name__ == "__main__":
    sys.exit(main())
