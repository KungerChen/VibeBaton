"""Run a reviewed milestone gate, or independently test a committed VibeBaton branch.

Standalone: run_wsl_regression.py --standalone [--repo DIR] [--ref BRANCH] [--check]
Registered Studio or bootstrap milestone: run_wsl_regression.py --milestone
Legacy host: run_wsl_regression.py STAGE DESTINATION CANDIDATE "python scripts/run_tests_parallel.py"
"""
import argparse
from collections import Counter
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
from vibebaton.studio_settings import regression_settings
from wsl_trial import COMMAND, MILESTONE, PARTITION, current_review, git, ref, report_baseline
from wsl_trial_checkout import checkout, check_platforms, repository, revision
from wsl_trial_studio import current_studio_gate

# Ownership is determined before execution. Neither side can overrule a nonzero exit.
NATIVE = {
    "test_desktop_app.py": "Edge installation paths require Windows",
    "test_win32_no_window.py": "Win32 process and _winapi tests",
    "test_repair_distribution.py": "WSL lacks bdist_wheel for the isolated build",
    "test_web_fullstack.py": "WSL lacks npm and the Windows Studio dependency junction",
}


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
    expected = set(names) or inventory
    windows = expected.intersection(NATIVE)
    linux = expected if diagnostic else expected - windows
    require(bool(expected) and linux | windows == expected, "Incomplete plan")
    return expected, linux, windows


def check_attempts(requested, sha, rows, observations, rc, *, no_retry=False):
    require(requested and len(rows) >= 3, "No modules or results")
    start, end = rows[0], rows[-1]
    require(start["event"] == "start" and end["event"] == "summary" and start["modules"] == len(requested),
            "Missing runner summary or module count")
    require(all(r["commit"] == sha and r["run_id"] == start["run_id"] for r in rows),
            "Different Git version or runner")
    require(start["keep_going"] and start["no_retry"] is no_retry and not end["not_run"] and not end["missing_metrics"],
            "Incomplete execution or missing metrics")
    require(rc == end["exit_code"] == int(bool(end["failed"])), "Process exit and summary differ")
    observed = {(o["module"], o["pid"]): o for o in observations}
    require(len(observed) == len(rows) - 2 == len(observations), "Observation count mismatch")
    last, values = {}, {}
    for r in rows[1:-1]:
        name, attempt = r["module"], r["attempt"]
        prev = last.get(name)
        require(r["event"] == "attempt" and name in requested and 1 <= attempt <= (1 if no_retry else 3)
                and (not prev or not prev["ok"]) and attempt == (prev["attempt"]+1 if prev else 1),
                f"Unexpected attempt for {name}")
        probe = observed.pop((name, r["pid"]), None)
        require(probe, f"Missing observation for {name}")
        cases = {entry[0]: entry[1:] for entry in probe["cases"]}
        require(0 < r["tests"] == probe["tests"] == len(cases) == len(probe["cases"])
                and all(not k.startswith("<") for k in cases), f"Incomplete case IDs in {name}")
        require(probe["skipped"] == r["skipped"] == sum(v[0] == "skip" for v in cases.values()),
                f"Skipped count mismatch in {name}")
        require(all(v[0] in {"ok", "skip", "fail", "error", "xfail", "xpass"} for v in cases.values()),
                f"Unknown result category for {name}")
        bad = {k for k, v in cases.items() if v[0] in ("fail", "error", "xpass")}
        require(bad == {key.removeprefix("tests.") for key in r["failed_ids"]}
                and r["ok"] == (not bad and r["exit_code"] == 0), f"Inconsistent result in {name}")
        if prev:
            require(set(values[name]) == set(cases), f"Different test IDs on retry: {name}")
        last[name], values[name] = r, cases
    require(set(last) == requested and not observed, "Missing module or unpaired result")
    require(sum(r["tests"] for r in last.values()) == end["tests"] and
            sum(r["skipped"] for r in last.values()) == end["skipped"], "Mismatched test totals")
    require(set(end["failed"]) == {n for n,r in last.items() if not r["ok"]}, "Final failures differ")
    if not no_retry:
        require(all(r["ok"] or (r["attempt"] == 3 and r["serial"]) for r in last.values()),
                "A failure was not confirmed individually")
    return values, end


def worker_flags(options):
    if not options:
        return []
    flags = ["-j", str(options.j), "--heavy-jobs", str(options.heavy_jobs)]
    return flags + (["--no-retry"] if options.no_retry else [])


def run_linux(sha, stage, out, modules, diagnostic, active, options=None):
    mode = ("full" if diagnostic else "group") if stage else "standalone"
    if active and "mode" in active:
        mode = "studio"
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE/"wsl_trial.py"), mode, sha]
    if stage:
        cmd.append(str(stage))
    cmd.append(str(out))
    cmd.extend(worker_flags(options))
    if not diagnostic:
        cmd += ["--modules", *[n[:-3] for n in sorted(modules)]]
    print(f"WSL2 · {len(modules)} modules · {mode} · SHA {sha}", flush=True)
    rc = subprocess.call(cmd)
    data = load(out/"results.json")
    require(data["clean"] and data["removed"] and data["candidate"] == sha and data["source_tree"] == ref("HEAD^{tree}")
            and data["baseline_blob"] == report_baseline()[1] and data["mode"] == mode
            and data["gate"] == active, "WSL2 version, cleanup or review mismatch")
    require(len(data["runs"]) == 1 and data["runs"][0]["rc"] == rc
            and not data["runs"][0]["remaining"] and not data["runs"][0]["lingering"],
            "WSL2 process, cleanup or exit mismatch")
    return check_attempts(modules, sha, load(out/"measurements.json"), load(out/"observations.json"), rc,
                          no_retry=bool(options and options.no_retry))


def run_native(sha, out, modules, options=None):
    require(modules, "Empty native plan could launch a second full regression")
    out.mkdir()
    observer = out / "observer"
    observer.mkdir()
    records = out / "records"
    records.mkdir()
    (observer / "sitecustomize.py").write_bytes((HERE/"wsl_trial_observer.py").read_bytes())
    env = os.environ.copy()
    env.pop(STUDIO_GATE, None)
    root = Path.cwd()
    env.update(PYTHONPATH=os.pathsep.join([str(root/"src"), str(observer)]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", VB_PILOT_REPORT=str(records),
               VB_PILOT_REPO=str(root))
    cmd = [sys.executable, "-c", PARTITION, "--keep-going", "--metrics-dir", str(out),
           *worker_flags(options),
           *[n[:-3] for n in sorted(modules)]]
    print(f"Windows · {len(modules)} modules · SHA {sha}", flush=True)
    with (out/"run-0.log").open("xb") as log:
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            for line in proc.stdout:
                log.write(line)
                if line.startswith(b"[") and b" tests " in line and len(line) < 190:
                    print("Windows", line.decode("utf-8", "replace").rstrip(), flush=True)
            rc = proc.wait()
    metrics_file, = out.glob("*.jsonl")
    rows = [json.loads(s) for s in metrics_file.read_text(encoding="utf-8").splitlines()]
    observed = [load(f) for f in records.glob("test_*.json")]
    write(out/"measurements.json", rows)
    write(out/"observations.json", observed)
    return check_attempts(modules, sha, rows, observed, rc, no_retry=bool(options and options.no_retry))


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
    root.mkdir(parents=True, exist_ok=False)
    manifest = dict(mode=mode, gate=active, candidate=sha, source_ref=source_ref, diagnostic=diagnostic,
                    backend="wsl2", enabled=True,
                    expected=sorted(expected),
                    linux=sorted(wsl), native={key:NATIVE[key] for key in sorted(native)},
                    executor={p.name: digest(p) for p in [Path(__file__), *sorted(HERE.glob("wsl_trial*.py"))]})
    manifest["wsl_unavailable"] = {k: v for k, v in manifest["native"].items() if k not in wsl}
    write(root/"plan.json", manifest)
    print(f"{mode}: {active['command'] if active else command}\nEvidence: {root}", flush=True)
    left, lsummary = run_linux(sha, stage, root/"linux", wsl, diagnostic, active, options) if wsl else ({}, {})
    supplemental = {m for m, rows in left.items() if any(v[0] == "skip" for v in rows.values())}
    if full and "test_conflict_resolver_engine.py" in expected:
        supplemental.add("test_conflict_resolver_engine.py")
    native |= supplemental
    write(root/"native-plan.json", dict(modules=sorted(native), supplemental=sorted(supplemental)))
    check_candidate(sha, stage, active)
    right, rsummary = run_native(sha, root/"windows", native, options) if native else ({}, {})
    check_candidate(sha, stage, active)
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
                options.metrics_dir.mkdir(parents=True, exist_ok=True)
                destination = options.metrics_dir / f"{root.name}-{side}.jsonl"
                with destination.open("x", encoding="utf-8") as stream:
                    for row in load(root/side/"measurements.json"):
                        print(json.dumps(row), file=stream)
    if left:
        files.append(root/"linux"/"results.json")
    print(f"{len(expected)} modules, {len(left)} WSL2, {len(right)} Windows. Actual totals: {totals}")
    return finish(root, manifest, matrix, files, started, {"wsl":lsummary, "windows":rsummary},
                  wsl_modules=len(left), windows_modules=len(right))


def finish(root, manifest, matrix, files, started, summaries, **counts):
    elapsed = time.monotonic()-started
    missing = {k:v for k,v in matrix.items() if v["result"] == "skipped"}
    failures = {k:v for k,v in matrix.items() if v["result"] == "failed"}
    rc = int(bool(failures) or any(s.get("exit_code") for s in summaries.values()))
    report = {k:manifest[k] for k in ("mode", "candidate", "source_ref", "backend", "enabled")}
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
    """Decide once, before testing. An executed failure never switches backends."""
    if sys.platform != "win32":
        announce("Native parallel regression on this platform")
        return "native"
    from vibebaton.credentials import default_credentials_path

    enabled = (json.loads(os.environ[STUDIO_GATE])["enabled"] if STUDIO_GATE in os.environ
               else regression_settings(default_credentials_path())["enabled"])
    if not enabled:
        announce("WSL2 acceleration is off in Studio settings. Using Windows parallel regression.")
        return "windows-disabled"
    if options and options.j > 20:
        announce("Limiting WSL2 concurrency to 20.")
        options.j, options.heavy_jobs = 20, min(options.heavy_jobs, 20)
    try:
        check_platforms(True, ())
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        announce(f"WSL2 preflight unavailable ({exc}). Using Windows parallel regression before testing.")
        return "windows-fallback"
    return "wsl2"


def dispatch(sha, root, wait, *, stage=None, active=None, options=None, check=False, source_ref=None):
    backend = select_backend(options)
    if backend == "wsl2":
        return execute(sha, root, stage=stage, active=active, options=options, check=check, source_ref=source_ref)

    from run_tests_parallel import main as native_main

    started = time.monotonic()
    check_candidate(sha, stage, active)
    expected = inventory_for(sha)
    if check:
        require(Path("scripts/run_tests_parallel.py").is_file(), "Missing native runner")
        announce(f"Preflight only: {len(expected)} native modules. No tests executed.")
        return 0
    root.mkdir(parents=True, exist_ok=False)
    manifest = dict(mode=active.get("mode", "milestone") if active else "standalone", gate=active,
                    candidate=sha, source_ref=source_ref, backend=backend, enabled=backend!="windows-disabled",
                    expected=sorted(expected), executor={Path(__file__).name: digest(Path(__file__))})
    write(root/"plan.json", manifest)
    args = ["--root", str(Path.cwd()), "--keep-going", *worker_flags(options)]
    metrics = options.metrics_dir if options and options.metrics_dir else root
    announce(f"Native parallel · {sha} · Metrics: {metrics}")
    # The parent already owns the shared slot. Tests must not inherit a live gate registration.
    context = os.environ.pop(STUDIO_GATE, None)
    try:
        evidence = {}
        result = native_main([*args, "--metrics-dir", str(metrics)], locked_wait=wait, evidence=evidence)
    finally:
        if context is not None:
            os.environ[STUDIO_GATE] = context
    check_candidate(sha, stage, active)
    if result and not evidence:
        return result
    write(root/"measurements.json", evidence["rows"])
    write(root/"observations.json", evidence["observations"])
    values, summary = check_attempts(expected, sha, evidence["rows"], evidence["observations"], result,
                                     no_retry=bool(options and options.no_retry))
    matrix = {k:dict(native=v["windows"], result=v["result"])
              for k,v in combine(expected, {}, values, expected).items()}
    write(root/"cases.json", matrix)
    files = [root/f for f in ("plan.json", "cases.json", "measurements.json", "observations.json")]
    return finish(root, manifest, matrix, files, started, {"native":summary}, native_modules=len(expected))


def studio(options=None):
    require("_VIBEBATON_REGRESSION_GATE" in os.environ, "Studio gate has no reservation")
    worktree = Path.cwd().resolve()
    require(repository(worktree) == worktree, "Expected the Studio gate checkout")
    sha = ref("HEAD")
    active = current_studio_gate(sha)
    if options is None and active["command"] != STUDIO_MILESTONE:
        from vibebaton.regression_commands import parallel_options
        from run_tests_parallel import parse_options
        flags = parallel_options(active["command"])
        if flags is not None:
            options = parse_options(flags)
    ticket = json.loads(os.environ[STUDIO_GATE])["ticket"]
    require(re.fullmatch("[a-f0-9]{32}", ticket), "Invalid Studio ticket")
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
