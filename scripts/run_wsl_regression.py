"""Run a reviewed milestone gate, or independently test a committed VibeBaton branch.

Standalone: run_wsl_regression.py --standalone [--repo DIR] [--ref BRANCH] [--check]
Registered Studio or bootstrap milestone: run_wsl_regression.py --milestone
Legacy host: run_wsl_regression.py STAGE DESTINATION CANDIDATE "python scripts/run_tests_parallel.py"
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] if HERE.parent.name == "_assets" else HERE.parent / "src")]
from vibebaton.regression_lock import STUDIO_GATE, STUDIO_MILESTONE, full_run_slot, regression_state_dir
from vibebaton.regression_proof import NATIVE, checked_attempts, executor_hashes
from vibebaton.studio_settings import regression_settings
from wsl_trial import COMMAND, MAX_WSL_JOBS, MILESTONE, NO_WINDOW, PARTITION, current_review, git, ref, report_baseline

STATIC_OVERLAP_MODULES = (
    "test_conflict_resolver_engine.py",
    "test_conflict_resolver_gate.py",
    "test_conflict_resolver_merge.py",
    "test_conflict_resolver_merge_direct.py",
    "test_assistant_actions_workspace_windows.py",
    "test_assistant_profile_api.py",
    "test_case_export.py",
    "test_cli_runner_stream_json.py",
    "test_effort_invariants.py",
    "test_gate_process_cleanup.py",
    "test_gates.py",
    "test_install_script.py",
    "test_no_console_window.py",
    "test_process_tree_probe.py",
    "test_review_parts.py",
    "test_run_tests_parallel_windows.py",
    "test_sandbox.py",
    "test_worktree_presets_windows.py",
)
from wsl_trial_checkout import checkout, check_platforms, repository, revision
from wsl_trial_studio import current_studio_gate


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def load(p):
    return json.loads(p.read_text(encoding="utf-8"))


def write(p, data):
    with p.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def selection(command, inventory, diagnostic=False):
    tokens = command.split()
    require(re.fullmatch(re.escape(COMMAND) + r"(?: test_[A-Za-z0-9_]+)*", command), "Unexpected Python gate")
    names = [n + ".py" for n in tokens[2:]]
    require(len(names) == len(set(names)) and set(names) <= inventory, "Unregistered or duplicate module")
    return partition(set(names) or inventory, diagnostic)


def partition(expected, diagnostic=False):
    windows = expected.intersection(NATIVE)
    linux = expected if diagnostic else expected - windows
    require(bool(expected) and linux | windows == expected, "Incomplete plan")
    return expected, linux, windows


def check_attempts(requested, sha, rows, observations, rc, *, no_retry=False, keep_going=True):
    try:
        last, values = checked_attempts(requested, sha, rows, observations,
                                        no_retry=no_retry, keep_going=keep_going)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    end = rows[-1]
    require(rc == end["exit_code"] == int(bool(end["failed"])), "Process exit and summary differ")
    require(sum(r["tests"] for r in last.values()) == end["tests"] and
            sum(r["skipped"] for r in last.values()) == end["skipped"], "Mismatched test totals")
    require(set(end["failed"]) == {n for n,r in last.items() if not r["ok"]}, "Final failures differ")
    if not no_retry:
        require(all(r["ok"] or (r["attempt"] == 3 and r["serial"]) for r in last.values()),
                "A failure was not confirmed individually")
    return values, end


def worker_flags(options, *, explicit_only=False):
    if not options:
        return []
    flags = []
    if not explicit_only or getattr(options, "explicit_jobs", True):
        flags += ["-j", str(options.j)]
    if not explicit_only or getattr(options, "explicit_heavy_jobs", True):
        flags += ["--heavy-jobs", str(options.heavy_jobs)]
    return flags + (["--no-retry"] if options.no_retry else [])


def _overlap_windows_options(options):
    explicit_j = bool(options and getattr(options, "explicit_jobs", False))
    explicit_h = bool(options and getattr(options, "explicit_heavy_jobs", False))
    jobs = min(5, options.j) if explicit_j else 5
    heavy = min(jobs, min(2, options.heavy_jobs) if explicit_h else 2)
    return argparse.Namespace(
        j=jobs,
        heavy_jobs=heavy,
        no_retry=bool(options and options.no_retry),
        keep_going=True,
        metrics_dir=None,
        explicit_jobs=True,
        explicit_heavy_jobs=True,
    )


def _merge_native_batches(win_dir, batch_dirs, modules, sha, options):
    attempts, observations, summaries = [], [], []
    start = None
    with (win_dir / "run-0.log").open("xb") as log:
        for folder in batch_dirs:
            rows = load(folder / "measurements.json")
            if start is None:
                start = dict(rows[0], modules=len(modules))
            attempts.extend(rows[1:-1])
            observations.extend(load(folder / "observations.json"))
            summaries.append(rows[-1])
            log.write((folder / "run-0.log").read_bytes())
    end = dict(
        event="summary",
        commit=sha,
        run_id=start["run_id"],
        batches=summaries,
        exit_code=max(s["exit_code"] for s in summaries),
    )
    for key in ("tests", "skipped", "missing_metrics", "seconds", "serial_seconds"):
        end[key] = sum(s[key] for s in summaries)
    for key in ("failed", "flaky", "not_run"):
        end[key] = sorted(name for s in summaries for name in s[key])
    rows = [start, *(dict(row, run_id=start["run_id"]) for row in attempts), end]
    values, summary = check_attempts(
        modules, sha, rows, observations, end["exit_code"],
        no_retry=bool(options and options.no_retry), keep_going=True,
    )
    write(win_dir / "measurements.json", rows)
    write(win_dir / "observations.json", observations)
    return values, summary


def export_metrics(options, root, side, rows):
    if options and options.metrics_dir:
        options.metrics_dir.mkdir(parents=True, exist_ok=True)
        destination = options.metrics_dir / f"{root.name}-{side}.jsonl"
        with destination.open("x", encoding="utf-8") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)


def run_linux(sha, stage, out, modules, diagnostic, active, options=None, *, snap=None):
    mode = ("full" if diagnostic else "group") if stage else "standalone"
    if active and "mode" in active:
        mode = "studio"
    if snap is not None:
        mode = "modules"
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE/"wsl_trial.py"), mode, sha]
    if stage:
        cmd.append(str(stage))
    cmd.append(str(out))
    cmd.extend(worker_flags(options, explicit_only=snap is None))
    if snap is not None and not options.keep_going:
        cmd.append("--fail-fast")
    if not diagnostic:
        cmd += ["--modules", *[n[:-3] for n in sorted(modules)]]
    print(f"WSL2 · {len(modules)} modules · {mode} · SHA {sha}", flush=True)
    rc = subprocess.call(cmd, env=snap.env if snap is not None else None, **NO_WINDOW)
    data = load(out/"results.json")
    tree = snap.tree if snap is not None else ref("HEAD^{tree}")
    require(data["clean"] and data["removed"] and data["candidate"] == sha and data["source_tree"] == tree
            and data["baseline_blob"] == report_baseline()[1] and data["mode"] == mode
            and data["gate"] == active, "WSL2 version, cleanup or review mismatch")
    require(len(data["runs"]) == 1 and data["runs"][0]["rc"] == rc
            and not data["runs"][0]["remaining"] and not data["runs"][0]["lingering"],
            "WSL2 process, cleanup or exit mismatch")
    if snap is not None:
        require(data["modules"] == sorted(n[:-3] for n in modules), "Wrong WSL2 selection")
    return checked_output(out, modules, sha, rc, options, snap is not None)


def checked_output(out, modules, sha, rc, options, targeted):
    rows = load(out/"measurements.json")
    if targeted:
        if rc or any(r.get("attempt", 0) > 1 for r in rows):
            announce((out/"run-0.log").read_text(encoding="utf-8", errors="replace"))
        require(rows and not rows[0]["full_run"] and (rows[0]["jobs"], rows[0]["heavy_jobs"]) ==
                (options.j, options.heavy_jobs), "Wrong targeted execution options")
    return check_attempts(modules, sha, rows, load(out/"observations.json"), rc,
                          no_retry=bool(options and options.no_retry), keep_going=not targeted or options.keep_going)


def run_native(sha, out, modules, options=None, *, targeted=False):
    require(modules, "Empty native plan could launch a second full regression")
    out.mkdir()
    observer = out / "observer"
    observer.mkdir()
    records = out / "records"
    records.mkdir()
    (observer / "sitecustomize.py").write_bytes((HERE/"wsl_trial_observer.py").read_bytes())
    env = os.environ.copy()
    env.pop(STUDIO_GATE, None)
    env.pop("_VIBEBATON_REGRESSION_GATE", None)
    root = Path.cwd()
    env.update(PYTHONPATH=os.pathsep.join([str(root/"src"), str(observer)]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", VB_PILOT_REPORT=str(records),
               VB_PILOT_REPO=str(root))
    cmd = [sys.executable, "-c", PARTITION, "--metrics-dir", str(out),
           *(["--keep-going"] if not targeted or options.keep_going else []),
           *worker_flags(options),
           *[n[:-3] for n in sorted(modules)]]
    print(f"Windows · {len(modules)} modules · SHA {sha}", flush=True)
    with (out/"run-0.log").open("xb") as log:
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **NO_WINDOW) as proc:
            try:
                for line in proc.stdout:
                    log.write(line)
                    if line.startswith(b"[") and b" tests " in line and len(line) < 190:
                        print("Windows", line.decode("utf-8", "replace").rstrip(), flush=True)
                rc = proc.wait()
            except BaseException:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait()
                raise
    metrics_files = sorted(out.glob("*.jsonl"))
    if len(metrics_files) != 1:
        log_tail = (out / "run-0.log").read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
        tail = "\n".join(log_tail).strip() or "(empty log)"
        raise RuntimeError(
            f"Windows native runner exited {rc} with {len(metrics_files)} metrics files:\n{tail}"
        )
    metrics_file = metrics_files[0]
    rows = [json.loads(s) for s in metrics_file.read_text(encoding="utf-8").splitlines()]
    observed = [load(f) for f in records.glob("test_*.json")]
    write(out/"measurements.json", rows)
    write(out/"observations.json", observed)
    return checked_output(out, modules, sha, rc, options, targeted)


def combine(expected, linux, windows, required):
    require(set(linux) | set(windows) == expected and required <= windows.keys(),
            "Missing a required platform or module")
    require(all(linux.values()) and all(windows.values()), "Empty module results")
    merged = {}
    for name in sorted(expected):
        left, right = linux.get(name, {}), windows.get(name, {})
        for key in sorted(left.keys() | right.keys()):
            a, b = left.get(key), right.get(key)
            if a and a[0] == "skip":
                require(b, f"WSL skip lacks a Windows result: {name} {key}")
            if a and a[0] in ("fail", "error", "xpass") or b and b[0] in ("fail", "error", "xpass"):
                status = "failed"
            elif any(row and row[0] == "ok" for row in (a, b)):
                status = "passed"
            elif any(row and row[0] == "xfail" for row in (a, b)):
                status = "expected_failure"
            else:
                status = "skipped"
            merged[name + "::" + key] = dict(wsl=a, windows=b, result=status)
    return merged


def check_candidate(sha, stage, active):
    require(ref("HEAD") == sha and not git("status", "--porcelain", "--untracked-files=normal"),
            "Requires a clean checkout of the selected commit")
    if stage is not None:
        current = current_studio_gate(sha) if "mode" in active else current_review(stage, sha)
        require(current == active, "Gate changed during validation")


def inventory_for(sha):
    inventory = {p.name for p in Path("tests").glob("test_*.py")}
    tracked = {Path(p).name for p in git("ls-tree", "-r", "--name-only", sha, "--", "tests").decode().splitlines()
               if re.fullmatch(r"tests/test_\w+\.py", p)}
    require(inventory and inventory == tracked, "Working tree and committed modules differ or are empty")
    return inventory


def executors():
    return executor_hashes(Path(__file__))


def execute(sha, root, *, stage=None, active=None, diagnostic=False, check=False, source_ref=None, options=None):
    started = time.monotonic()
    standalone = stage is None
    require(standalone == (active is None) and not (standalone and diagnostic) and not (check and not standalone),
            "Independent results cannot be used for gate validation")
    command = COMMAND if standalone or "mode" in active or active["command"] == MILESTONE else active["command"]
    check_candidate(sha, stage, active)
    for path in ("scripts/run_tests_parallel.py", "scripts/regression_metrics.py"):
        require(Path(path).is_file(), f"Missing required runner: {path}")
    inventory = inventory_for(sha)
    full = command == COMMAND
    expected, wsl, native = selection(command, inventory, diagnostic)
    if check:
        if wsl:
            report_baseline()
        # The WSL environment was already probed before selecting this backend.
        check_platforms(False, native)
        print(f"Preflight only: {len(expected)} modules, {len(wsl)} WSL2, {len(native)} Windows "
              "before supplemental checks. No tests executed.")
        return 0
    mode = "standalone" if standalone else active.get("mode", "milestone")
    manifest = dict(mode=mode, gate=active, candidate=sha, source_ref=source_ref, diagnostic=diagnostic,
                    backend="wsl2", enabled=True, expected=sorted(expected), executor=executors())
    print(f"{mode}: {active['command'] if active else command}\nEvidence: {root}", flush=True)
    return dual_report(root, manifest, started, options, wsl, native, full,
                       lambda: check_candidate(sha, stage, active),
                       lambda: run_linux(sha, stage, root/"linux", wsl, diagnostic, active, options))


def dual_report(root, manifest, started, options, wsl, native, full, validate, linux):
    expected = set(manifest["expected"])
    root.mkdir(parents=True, exist_ok=False)
    manifest.update(linux=sorted(wsl), native={key:NATIVE[key] for key in sorted(native)})
    manifest["wsl_unavailable"] = {k: v for k, v in manifest["native"].items() if k not in wsl}
    write(root/"plan.json", manifest)
    static_extra = {name for name in STATIC_OVERLAP_MODULES if name in expected} if full else set()
    static_win = (native | static_extra) if (
        full and manifest.get("selection") != "targeted" and len(wsl) > 1
    ) else set()
    native_sha = manifest.get("native_head", manifest["candidate"])
    static_dir = root / "windows-static"
    if static_win:
        with ThreadPoolExecutor(max_workers=1) as pool:
            static_future = pool.submit(
                run_native, native_sha, static_dir, static_win, _overlap_windows_options(options),
            )
            try:
                left, lsummary = linux()
            except BaseException:
                try:
                    static_future.result()
                except Exception:
                    pass
                raise
            static_right, static_summary = static_future.result()
    else:
        left, lsummary = linux() if wsl else ({}, {})
        static_right, static_summary = {}, {}
    supplemental = {m for m, rows in left.items() if any(v[0] == "skip" for v in rows.values())} | static_extra
    native = native | supplemental
    write(root/"native-plan.json", dict(modules=sorted(native), supplemental=sorted(supplemental)))
    validate()
    right, rsummary = {}, {}
    if static_win:
        dynamic = native - static_win
        if not dynamic:
            static_dir.rename(root/"windows")
            right, rsummary = static_right, static_summary
        else:
            win_dir = root / "windows"
            win_dir.mkdir()
            batch0 = win_dir / "batch-0"
            static_dir.rename(batch0)
            batch1 = win_dir / "batch-1"
            run_native(native_sha, batch1, dynamic, options)
            validate()
            right, rsummary = _merge_native_batches(win_dir, [batch0, batch1], native, native_sha, options)
    elif native:
        kwargs = {}
        if manifest.get("selection") == "targeted":
            kwargs["targeted"] = True
            announce(f"Windows · required: {manifest['native']} · WSL2 skipped: {sorted(supplemental)}")
        right, rsummary = run_native(native_sha, root/"windows", native, options, **kwargs)
        validate()
    matrix = combine(expected, left, right, native)
    write(root/"cases.json", matrix)
    write(root/"wsl-coverage.json", dict(not_scheduled=manifest["wsl_unavailable"],
         skipped={k:v for k,v in matrix.items() if v["wsl"] and v["wsl"][0] == "skip"}))
    totals = dict(Counter(r["result"] for r in matrix.values()))
    files = [root/"plan.json", root/"native-plan.json", root/"cases.json", root/"wsl-coverage.json"]
    for side in ("linux", "windows"):
        if (root/side).is_dir():
            files.extend(root/side/f for f in ("measurements.json", "observations.json", "run-0.log"))
            if options and options.metrics_dir:
                export_metrics(options, root, side, load(root/side/"measurements.json"))
    if left:
        files.append(root/"linux"/"results.json")
        files.extend(sorted((root/"linux").glob("batch-*/*.*")))
    if right:
        files.extend(sorted((root/"windows").glob("batch-*/*.*")))
    print(f"{len(expected)} modules, {len(left)} WSL2, {len(right)} Windows. Actual totals: {totals}")
    return finish(root, manifest, matrix, files, started, {"wsl":lsummary, "windows":rsummary},
                  wsl_modules=len(left), windows_modules=len(right))


def finish(root, manifest, matrix, files, started, summaries, **counts):
    elapsed = time.monotonic()-started
    missing = {k:v for k,v in matrix.items() if v["result"] == "skipped"}
    failures = {k:v for k,v in matrix.items() if v["result"] == "failed"}
    rc = int(bool(failures) or any(s.get("exit_code") for s in summaries.values()))
    report = {k:manifest[k] for k in ("mode", "candidate", "source_ref", "backend", "enabled")}
    if "selection" in manifest:
        report.update(selection=manifest["selection"], fallback_reason=manifest["fallback_reason"])
    report.update(event=(manifest["gate"] or {}).get("gate"), modules=len(manifest["expected"]), tests=len(matrix),
                  totals=dict(Counter(r["result"] for r in matrix.values())), not_executed=missing, failures=failures,
                  subsystems=summaries, seconds=elapsed, exit_code=rc, **counts,
                  hashes={p.relative_to(root).as_posix():digest(p) for p in files})
    write(root/"report.json", report)
    for key, item in failures.items():
        print("FAILED", key, item)
    for key, item in missing.items():
        print("SKIPPED", key, item)
    checksum = digest(root/"report.json")
    print(f"Report {root/'report.json'}\nReport SHA256 {checksum}")
    if (manifest["gate"] or {}).get("ticket"):
        print(f"VB-REGRESSION {checksum}", file=sys.stderr, flush=True)
    if "wsl" in summaries:  # The in-process native runner already emitted its own totals.
        print(f"Ran {len(matrix)} tests in {elapsed:.3f}s")
        print(("FAILED" if rc else "OK") + (f" (skipped={len(missing)})" if missing else ""))
    return rc


def announce(message):
    print(message, flush=True)


def select_backend(options):
    return backend_policy(options)[0]


def acceleration_enabled():
    """Read the host decision before creating an isolated test environment."""
    if sys.platform != "win32":
        return True
    if STUDIO_GATE in os.environ:
        return json.loads(os.environ[STUDIO_GATE])["enabled"]
    from vibebaton.credentials import default_credentials_path
    return regression_settings(default_credentials_path())["enabled"]


def backend_policy(options, enabled=None, *, targeted=False, windows_only=False):
    """Decide once, before testing. An executed failure never switches backends."""
    if sys.platform != "win32":
        announce("Native parallel regression on this platform")
        return "native", None
    if enabled is None:
        enabled = acceleration_enabled()
    if not enabled:
        reason = "WSL2 acceleration is off in Studio settings."
        announce(reason + " Using Windows parallel regression.")
        return "windows-disabled", reason
    if options and options.j > MAX_WSL_JOBS and not windows_only:
        if targeted:
            reason = f"WSL2 supports at most {MAX_WSL_JOBS} workers."
            announce(reason + " Using Windows parallel regression to preserve -j.")
            return "windows-fallback", reason
        announce(f"Limiting WSL2 concurrency to {MAX_WSL_JOBS}.")
        options.j, options.heavy_jobs = MAX_WSL_JOBS, min(options.heavy_jobs, MAX_WSL_JOBS)
    try:
        check_platforms(not windows_only, ())
        if targeted and not windows_only:
            report_baseline()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        reason = f"WSL2 preflight unavailable ({exc})."
        announce(reason + " Using Windows parallel regression before testing.")
        return "windows-fallback", reason
    return "wsl2", None


def dispatch(sha, root, wait, *, stage=None, active=None, options=None, check=False, source_ref=None):
    backend = select_backend(options)
    if backend == "wsl2":
        return execute(sha, root, stage=stage, active=active, options=options, check=check, source_ref=source_ref)

    started = time.monotonic()
    check_candidate(sha, stage, active)
    expected = inventory_for(sha)
    if check:
        require(Path("scripts/run_tests_parallel.py").is_file(), "Missing native runner")
        announce(f"Preflight only: {len(expected)} native modules. No tests executed.")
        return 0
    manifest = dict(mode=active.get("mode", "milestone") if active else "standalone", gate=active,
                    candidate=sha, source_ref=source_ref, backend=backend, enabled=backend!="windows-disabled",
                    expected=sorted(expected), executor={Path(__file__).name: digest(Path(__file__))})
    return native_report(root, manifest, started, options, wait, lambda: check_candidate(sha, stage, active))


def native_report(root, manifest, started, options, wait, validate):
    from run_tests_parallel import main as native_main

    expected = set(manifest["expected"])
    targeted = manifest.get("selection") == "targeted"
    sha = manifest.get("native_head", manifest["candidate"])
    root.mkdir(parents=True, exist_ok=False)
    write(root/"plan.json", manifest)
    args = ["--root", str(Path.cwd()), *worker_flags(options)]
    if not targeted or options.keep_going:
        args.append("--keep-going")
    metrics = options.metrics_dir if not targeted and options and options.metrics_dir else root
    announce(f"Native parallel · {manifest['candidate']} · Metrics: {metrics}")
    evidence = {}
    modules = manifest["expected"] if targeted else []
    result = native_main([*args, "--metrics-dir", str(metrics), *modules], locked_wait=wait, evidence=evidence)
    validate()
    if result and not evidence:
        return result
    if targeted:
        export_metrics(options, root, "native", evidence["rows"])
    write(root/"measurements.json", evidence["rows"])
    write(root/"observations.json", evidence["observations"])
    values, summary = check_attempts(expected, sha, evidence["rows"], evidence["observations"], result,
                                     no_retry=bool(options and options.no_retry),
                                     keep_going=not targeted or options.keep_going)
    matrix = {k:dict(native=v["windows"], result=v["result"])
              for k,v in combine(expected, {}, values, expected).items()}
    write(root/"cases.json", matrix)
    files = [root/f for f in ("plan.json", "cases.json", "measurements.json", "observations.json")]
    return finish(root, manifest, matrix, files, started, {"native":summary}, native_modules=len(expected))


def module_names(options):
    return list(dict.fromkeys(Path(m).name.removesuffix(".py") + ".py" for m in options.modules))


def studio(options=None):
    context = json.loads(os.environ[STUDIO_GATE])
    targeted = bool(context.get("modules"))
    require(targeted or "_VIBEBATON_REGRESSION_GATE" in os.environ, "Studio gate has no reservation")
    worktree = Path.cwd().resolve()
    if options is not None:
        require(options.root.resolve() == worktree and module_names(options) == (context.get("modules") or []),
                "Wrong Studio checkout or module selection")
    require(repository(worktree) == worktree, "Expected the Studio gate checkout")
    sha = ref("HEAD")
    active = current_studio_gate(sha)
    if targeted or options is None and active["command"] != STUDIO_MILESTONE:
        from vibebaton.regression_commands import parallel_options
        from run_tests_parallel import parse_options
        flags = parallel_options(active["command"])
        if targeted or flags is not None:
            options = parse_options(flags or [])
    ticket = context["ticket"]
    require(re.fullmatch("[a-f0-9]{32}", ticket), "Invalid Studio ticket")
    if targeted:
        from wsl_trial_targeted import parallel
        options.modules = context["modules"]
        return parallel(worktree, options, context=context)
    with full_run_slot(worktree, os.environ, announce) as wait:
        parent = regression_state_dir(worktree) / "wsl-runs"
        root = parent / f"{sha[:12]}-{ticket}"
        return dispatch(sha, root, wait, stage=worktree, active=active, options=options)


def automatic(root, options):
    if options.metrics_dir:
        options.metrics_dir = options.metrics_dir.resolve()
    if STUDIO_GATE in os.environ:
        return studio(options)
    if "_VIBEBATON_REGRESSION_GATE" in os.environ:
        return bootstrap(COMMAND, options)
    return independent(["--repo", str(root)], options)


def independent(argv, options=None):
    parser = argparse.ArgumentParser(prog="run_wsl_regression.py --standalone", allow_abbrev=False)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="VibeBaton checkout (default: current)")
    parser.add_argument("--ref", help="Committed branch, tag or SHA. Omit to use a clean HEAD")
    parser.add_argument("--output-dir", type=Path, help="Parent of a new, separate evidence directory")
    parser.add_argument("--check", action="store_true", help="Verify checkout, dependencies and backend without running tests")
    args = parser.parse_args(argv)
    require("_VIBEBATON_REGRESSION_GATE" not in os.environ and STUDIO_GATE not in os.environ,
            "A reserved gate must use the milestone interface")
    repo = repository(args.repo)
    with full_run_slot(repo, os.environ, announce) if not args.check else nullcontext() as wait:
        sha = revision(repo, args.ref)
        announce(f"Standalone · {repo} · {args.ref or 'HEAD'} · {sha} · committed files only")
        parent = args.output_dir.resolve() if args.output_dir else regression_state_dir(repo) / "wsl-runs"
        root = parent / f"{sha[:12]}-{uuid.uuid4().hex[:12]}"
        with checkout(repo, sha):
            return dispatch(sha, root, wait, check=args.check, source_ref=args.ref or "HEAD", options=options)


def milestone(stage, destination, sha, command, diagnostic=False, *, options=None):
    require(re.fullmatch("[a-f0-9]{40}", sha) and ref("HEAD") == sha, "Expected the approved commit")
    active = current_review(stage, sha)
    require(command == active["command"], "Wrong command for open gate")
    full = command in (COMMAND, MILESTONE)
    with full_run_slot(Path.cwd(), os.environ, announce) if full else nullcontext() as wait:
        # Validate the same event again after queuing. Never transfer an invocation to a later gate.
        root = destination / f"{active['index']}-{active['gate']}"
        diagnostic = diagnostic and command == COMMAND
        if full and not diagnostic:
            return dispatch(sha, root, wait, stage=stage, active=active, options=options)
        return execute(sha, root, stage=stage, active=active, diagnostic=diagnostic)


def bootstrap(command, options=None):
    worktree = Path.cwd().resolve()
    baton = worktree.parent.parent.parent
    require(baton.name == ".baton" and baton.parent.name == "VibeBaton" and worktree.name.startswith("_ms_"),
            "Run --milestone inside an active bootstrap milestone checkout")
    stage = baton.parent.parent
    return milestone(stage, stage / "evidence/wsl-milestones", ref("HEAD"), command, options=options)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--standalone"]:
        return independent(argv[1:])
    if argv == ["--milestone"]:
        return studio() if STUDIO_GATE in os.environ else bootstrap(MILESTONE)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False, epilog=f"Register this exact command:\n{MILESTONE}")
    parser.add_argument("stage", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("candidate")
    parser.add_argument("command")
    parser.add_argument("--diagnostic", action="store_true")
    args = parser.parse_args(argv)
    return milestone(args.stage, args.destination, args.candidate, args.command, args.diagnostic)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Regression could not complete: {exc}")
