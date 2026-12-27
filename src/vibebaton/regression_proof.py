"""Verify an isolated runner's output before issuing a Studio gate receipt."""

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

from .git_ops import probe_git
from .regression_commands import inspect_regression, targeted_modules
from .regression_lock import _full_run_root, regression_state_dir, studio_runner

MAX_WSL_JOBS = 24

NATIVE = {
    "test_desktop_app.py": "Edge installation paths require Windows",
    "test_win32_no_window.py": "Win32 process and _winapi tests",
    "test_repair_distribution.py": "WSL lacks bdist_wheel for the isolated build",
    "test_web_fullstack.py": "WSL lacks npm and the Windows Studio dependency junction",
}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def executor_hashes(runner: Path) -> dict[str, str]:
    scripts = runner.parent
    paths = [runner, scripts / "run_tests_parallel.py", scripts / "regression_metrics.py",
             *sorted(scripts.glob("wsl_trial*.py"))]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def _options(command: str, workdir: Path) -> dict:
    flags = inspect_regression(command, workdir)[2] or []
    windows = sys.platform == "win32"
    jobs, heavy = (8, 4) if windows else (14, None)
    metrics = None
    tokens = iter(flags)
    for arg in tokens:
        if arg.startswith("-j"):
            jobs = int(arg[2:].lstrip("=") or next(tokens))
        elif arg.startswith("--heavy-jobs"):
            heavy = int(arg.partition("=")[2] or next(tokens))
        elif arg.partition("=")[0] == "--metrics-dir":
            metrics = str(Path(arg.partition("=")[2] or next(tokens)))
    return dict(j=jobs, heavy_jobs=min(jobs, jobs if heavy is None else heavy), metrics_dir=metrics,
                no_retry="--no-retry" in flags, keep_going="--keep-going" in flags)


def _target_plan(context, plan, report):
    reason = plan["fallback_reason"]
    _require(plan["selection"] == report["selection"] == "targeted"
             and reason == report["fallback_reason"] and plan["diagnostic"] is False,
             "wrong targeted plan")
    runner = Path(context["runner"]) if "runner" in context else studio_runner(Path(context["root"]))
    _require(runner.name == "run_wsl_regression.py" and plan["executor"] == executor_hashes(runner),
             "changed Studio executor")
    options = _options(context["command"], Path(context["root"]))
    _require(json.dumps(plan["options"], sort_keys=True) == json.dumps(options, sort_keys=True), "wrong targeted options")
    backend = report["backend"]
    windows_only = all(name in NATIVE for name in context["modules"])
    if backend == "windows-fallback":
        if options["j"] > MAX_WSL_JOBS and not windows_only:
            _require(reason == f"WSL2 supports at most {MAX_WSL_JOBS} workers.", "wrong concurrency fallback")
        else:
            _require(isinstance(reason, str) and re.fullmatch(r"WSL2 preflight unavailable \(.+\)\.", reason, re.S),
                     "unexplained Windows execution")
    elif backend == "windows-disabled":
        _require(reason == "WSL2 acceleration is off in Studio settings.", "wrong disabled reason")
    elif backend == "wsl2" and windows_only:
        _require(reason == "Windows-only selection: " + ", ".join(NATIVE[n] for n in context["modules"]),
                 "wrong Windows-only reason")
    else:
        _require(reason is None and (backend != "wsl2" or options["j"] <= MAX_WSL_JOBS), "unexpected backend or reason")
    tree = probe_git(Path(context["root"]), "rev-parse", context["sha"] + "^{tree}")
    _require(tree and not tree.returncode and plan["tree"] == tree.stdout.strip()
             and plan["native_head"] == context["sha"], "wrong targeted tree")


def _guest_results(root, plan, hashes):
    _require("linux/results.json" in hashes, "missing WSL2 results")
    data = json.loads((root / "linux/results.json").read_bytes())
    names = [name[:-3] for name in plan["linux"]]
    batches = data.get("batches", [data])
    _require(data["modules"] == names and [m for b in batches for m in b["modules"]] == names,
             "wrong WSL2 selection")
    for batch in batches:
        run, = batch["runs"]
        _require(batch["candidate"] == plan["candidate"] and batch["source_tree"] == plan["tree"]
                 and batch["mode"] == "modules" and batch["gate"] is None and batch["clean"] and batch["removed"]
                 and run["rc"] == 0 and not run["remaining"] and not run["lingering"], "invalid WSL2 run")


def _platforms(root, plan, report, modules, matrix, targeted):
    if report["backend"] != "wsl2":
        if targeted:
            _require(not ({"linux", "native", "wsl_unavailable"} & plan.keys())
                     and report["native_modules"] == len(modules), "wrong native plan")
        return {"native": ("", modules)}
    _require("native-plan.json" in report["hashes"], "missing Windows plan")
    supplement = json.loads((root / "native-plan.json").read_bytes())
    skipped_cases = {k: row for k, row in matrix.items() if row["wsl"] and row["wsl"][0] == "skip"}
    windows = set(supplement["modules"])
    _require(set(plan["native"]) <= windows and all(row["windows"] for row in skipped_cases.values()),
             "missing Windows coverage")
    if targeted:
        # Derive the partition on the host. A worker cannot opt a module out of WSL.
        native = modules & NATIVE.keys()
        skipped = {key.partition("::")[0] for key in skipped_cases}
        _require(plan["linux"] == sorted(modules - native)
                 and plan["wsl_unavailable"] == plan["native"] == {k: NATIVE[k] for k in native}
                 and supplement["supplemental"] == sorted(skipped)
                 and supplement["modules"] == sorted(native | skipped)
                 and report["wsl_modules"] == len(modules - native) and report["windows_modules"] == len(windows),
                 "wrong targeted platform plan")
        _require("wsl-coverage.json" in report["hashes"] and json.loads((root / "wsl-coverage.json").read_bytes())
                 == dict(not_scheduled=plan["native"], skipped=skipped_cases), "wrong WSL2 coverage")
        if plan["linux"]:
            _guest_results(root, plan, report["hashes"])
    return {"wsl": ("linux/", set(plan["linux"])), "windows": ("windows/", windows)}


def checked_attempts(requested, sha, rows, observations, *, no_retry, keep_going):
    """Validate each attempt against the observed cases before trusting either summary."""
    _require(requested and len(rows) >= 3, "No modules or results")
    start, end = rows[0], rows[-1]
    _require(start["event"] == "start" and end["event"] == "summary" and start["modules"] == len(requested),
             "Missing runner summary or module count")
    _require(all(r["commit"] == sha and r["run_id"] == start["run_id"] for r in rows),
             "Different Git version or runner")
    _require(start["keep_going"] is keep_going and start["no_retry"] is no_retry
             and not end["not_run"] and not end["missing_metrics"],
             "Incomplete execution or missing metrics")
    observed = {(o["module"], o["pid"]): o for o in observations}
    _require(len(observed) == len(rows) - 2 == len(observations), "Observation count mismatch")
    last, values = {}, {}
    for r in rows[1:-1]:
        name, attempt = r["module"], r["attempt"]
        prev = last.get(name)
        _require(r["event"] == "attempt" and name in requested and 1 <= attempt <= (1 if no_retry else 3)
                 and (not prev or not prev["ok"]) and attempt == (prev["attempt"] + 1 if prev else 1),
                 f"Unexpected attempt for {name}")
        probe = observed.pop((name, r["pid"]), None)
        _require(probe, f"Missing observation for {name}")
        cases = {entry[0]: entry[1:] for entry in probe["cases"]}
        _require(0 < r["tests"] == probe["tests"] == len(cases) == len(probe["cases"])
                 and all(k and not k.startswith("<") for k in cases), f"Incomplete case IDs in {name}")
        _require(probe["skipped"] == r["skipped"] == sum(v[0] == "skip" for v in cases.values()),
                 f"Skipped count mismatch in {name}")
        _require(all(v[0] in {"ok", "skip", "fail", "error", "xfail", "xpass"} for v in cases.values()),
                 f"Unknown result category for {name}")
        bad = {k for k, v in cases.items() if v[0] in ("fail", "error", "xpass")}
        _require(bad == {key.removeprefix("tests.") for key in r["failed_ids"]}
                 and r["ok"] is (not bad and r["exit_code"] == 0), f"Inconsistent result in {name}")
        if prev:
            _require(set(values[name]) == set(cases), f"Different test IDs on retry: {name}")
        last[name], values[name] = r, cases
    _require(set(last) == requested and not observed, "Missing module or unpaired result")
    return last, values


def verify_regression(context: dict) -> dict:
    """Use host-owned context, never a report path or counts parsed from test output."""
    workdir, sha = Path(context["root"]), context["sha"]
    named = targeted_modules(context["command"], workdir)
    _require(re.fullmatch("[a-f0-9]{40}", sha) and re.fullmatch("[a-f0-9]{32}", context["ticket"])
             and context.get("modules", []) == named
             and (named or _full_run_root(context["command"], workdir) == workdir.resolve()),
             "invalid ticket or command selection")
    folder = f"{sha[:12]}-{context['ticket']}"
    root = regression_state_dir(workdir) / "wsl-runs" / folder
    _require(root.resolve() == root.parent.resolve() / folder
             and not (root / "report.json").is_symlink(), "invalid report path")
    raw = (root / "report.json").read_bytes()
    report = json.loads(raw)
    hashes = report["hashes"]
    _require({"plan.json", "cases.json"} <= hashes.keys(), "missing evidence")
    for name, expected in hashes.items():
        path = root / name
        _require(path.resolve().is_relative_to(root.resolve()), "invalid evidence path")
        with path.open("rb") as stream:
            _require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, "changed " + name)
    plan = json.loads((root / "plan.json").read_bytes())
    gate = plan["gate"]
    _require(all(report[k] == plan[k] for k in ("candidate", "mode", "backend", "enabled"))
             and report["candidate"] == gate["candidate"] == sha and gate["ticket"] == context["ticket"]
             and gate["command"] == context["command"] and gate["mode"] == report["mode"]
             and report["event"] == gate["gate"] and plan["source_ref"] is report["source_ref"] is None,
             "wrong gate or candidate")
    if named:
        _require(report["mode"] == "targeted", "expected targeted receipt")
        _target_plan(context, plan, report)
    else:
        _require("targeted" not in (plan.get("selection"), report.get("selection")), "expected full receipt")
    if context["integrated"]:
        _require((named or report["mode"] == "integrated") and context["integrated"] == sha
                 and gate["gate"] is None and not gate.get("suite"), "wrong integration")
    else:
        log = Path(context["log"])
        _require((named or report["mode"] in ("milestone", "gate")) and gate["run"] == log.parent.parent.name
                 and gate["log_key"] == log.stem and type(gate["gate"]) is int, "wrong gate event")
        if context.get("db"):
            try:
                _require(gate == studio_gate(context, workdir.resolve(), sha), "wrong active gate")
            except (RuntimeError, sqlite3.Error) as exc:
                raise ValueError("inactive Studio gate") from exc
        elif named:
            _require(gate["index"] == context["index"], "wrong gate index")
    backend = report["backend"]
    enabled = context["enabled"]
    allowed = {"wsl2", "windows-fallback"} if enabled else {"windows-disabled"}
    _require(type(enabled) is bool and plan["enabled"] is report["enabled"] is enabled
             and backend in (allowed if sys.platform == "win32" else {"native"}),
             "unexpected execution platform")
    tree = probe_git(workdir, "ls-tree", "-r", "--name-only", sha, "--", "tests")
    _require(tree and tree.returncode == 0, "missing candidate tree")
    inventory = {Path(p).name for p in tree.stdout.splitlines() if re.fullmatch(r"tests/test_\w+\.py", p)}
    modules = set(named) or inventory
    _require(modules and modules <= inventory and plan["expected"] == sorted(modules)
             and type(report["modules"]) is int and report["modules"] == len(modules),
             "module inventory mismatch")
    matrix = json.loads((root / "cases.json").read_bytes())
    _require(type(report["tests"]) is int and len(matrix) == report["tests"]
             and {k.partition("::")[0] for k in matrix} == modules,
             "missing tests or modules")
    totals = Counter(row["result"] for row in matrix.values())
    _require(set(totals) <= {"passed", "skipped", "expected_failure"} and totals == report["totals"]
             and not report["failures"] and report["exit_code"] == 0, "failed or inconsistent regression")
    sides = _platforms(root, plan, report, modules, matrix, bool(named))
    if named:
        _require(report["subsystems"].keys() == sides.keys()
                 and all(set(row) == {*sides, "result"} for row in matrix.values())
                 and report["not_executed"] == {k:v for k,v in matrix.items() if v["result"] == "skipped"},
                 "wrong targeted coverage")
    for side, (prefix, required) in sides.items():
        summary = report["subsystems"][side]
        by_id = {key:row[side] for key,row in matrix.items() if row[side]}
        seen = list(by_id.values())
        _require({key.partition("::")[0] for key in by_id} == required, "wrong platform inventory")
        if not required and not summary:
            continue
        _require(summary["exit_code"] == 0 and not summary["failed"] and not summary["not_run"]
                 and len(seen) == summary["tests"] and all(row[0] in ("ok", "skip", "xfail") for row in seen)
                 and sum(row[0] == "skip" for row in seen) == summary["skipped"]
                 and all(prefix + name in hashes for name in ("observations.json", "measurements.json")),
                 "incomplete " + side + " regression")
        rows = json.loads((root / prefix / "measurements.json").read_bytes())
        observations = json.loads((root / prefix / "observations.json").read_bytes())
        if named:
            opts = plan["options"]
            last, _ = checked_attempts(required, sha, rows, observations,
                                       no_retry=opts["no_retry"], keep_going=opts["keep_going"])
            start = rows[0]
            _require(start["full_run"] is False
                     and (start["jobs"], start["heavy_jobs"]) == (opts["j"], opts["heavy_jobs"]),
                     "incorrect targeted runner options")
        else:
            last = {r["module"]: r for r in rows[1:-1]}
        actual = {o["module"]+"::"+key:result for o in observations if o["pid"] == last[o["module"]]["pid"]
                  for key,*result in o["cases"]}
        _require(rows[-1] == summary and set(last) == required and all(
            r["commit"] == sha and r["ok"] is True for r in last.values()) and actual == by_id,
            "module observations do not match " + side)
    for row in matrix.values():
        statuses = {row[side][0] for side in sides if row[side]}
        expected = "passed" if "ok" in statuses else "expected_failure" if "xfail" in statuses else "skipped"
        _require(statuses and row["result"] == expected, "incorrect case verdict")
    details = dict(selection="targeted", fallback_reason=report["fallback_reason"]) if named else {}
    return dict(details, candidate=sha, command=gate["command"], gate=gate["gate"], suite=gate.get("suite"),
                report=folder, sha256=hashlib.sha256(raw).hexdigest(), backend=backend, enabled=enabled,
                tests=len(matrix), modules=len(modules), totals=dict(totals))


def studio_gate(context: dict, root: Path, sha: str) -> dict:
    command = context["command"]
    modules = targeted_modules(command, root)
    if (Path(context["root"]) != root or context["sha"] != sha
            or context.get("modules", []) != modules
            or not modules and _full_run_root(command, root) != root
            or modules and not re.fullmatch("[a-f0-9]{32}", context.get("ticket", ""))):
        raise RuntimeError("Wrong Studio checkout, candidate or regression command")
    identity = dict(command=command, candidate=sha, ticket=context.get("ticket"))
    if context["integrated"] is not None:
        # Final approval checks the combined commit. It cannot sign a milestone.
        if context["integrated"] != sha or context["db"]:
            raise RuntimeError("Expected the integrated commit")
        return dict(identity, mode="targeted" if modules else "integrated", gate=None)
    if not context["log"] or not context["db"]:
        raise RuntimeError("Missing Studio gate registration")
    log = Path(context["log"])
    run = log.parent.parent.name
    uri = Path(context["db"]).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        row = conn.execute("SELECT status,repo_path FROM runs WHERE id=?", (run,)).fetchone()
        if (not row or row[0] != "RUNNING"
                or log.parent != Path(row[1]).resolve() / ".baton/runs" / run / "gates"):
            raise RuntimeError("Inactive Studio run or mismatched log")
        record = conn.execute(
            "SELECT * FROM events WHERE run_id=? AND kind='gate_started' "
            "AND json_extract(payload_json,'$.log_key')=? ORDER BY id DESC LIMIT 1", (run, log.stem),
        ).fetchone()
        if not record:
            raise RuntimeError("Missing Studio gate start")
        event, mid = record["id"], record["milestone_id"]
        gate = json.loads(record["payload_json"])
        scope, target, index = gate["scope"], gate["target_id"], gate["index"]
        if (gate["command"] != command or context.get("scope") not in (None, scope)
                or modules and scope not in ("task", "milestone")
                or type(index) is not int or type(gate["total"]) is not int or not 1 <= index <= gate["total"]):
            raise RuntimeError("Wrong command for open Studio gate")
        if scope == "task":
            if not modules:
                raise RuntimeError("Use named tests in task verification")
            row = conn.execute("SELECT milestone_id,spec_json FROM tasks WHERE run_id=? AND id=?",
                               (run, target)).fetchone()
            if (not row or row[0] != mid or record["task_id"] != target or gate["total"] != 1
                    or json.loads(row[1]).get("verify_cmd") != command):
                raise RuntimeError("Studio task command registration changed")
        elif scope == "milestone":
            row = conn.execute("SELECT gate_commands_json FROM milestones WHERE run_id=? AND id=?",
                               (run, mid)).fetchone()
            commands = [c for c in json.loads(row[0]) if c.strip()] if row else []
            if target != mid or len(commands) != gate["total"] or commands[index-1] != command:
                raise RuntimeError("Studio milestone command registration changed")
        suite = gate.get("gate_suite_id")
        if suite:
            from .evidence import check_gate_candidate
            from .review_repair import Candidate, NodeKey

            payload = gate["candidate"]
            candidate = Candidate(**{**payload, "node": NodeKey(**payload["node"])})
            if modules and (not gate.get("regression_required") or gate.get("targeted") != {
                    "ticket": context["ticket"], "enabled": context["enabled"]}):
                raise RuntimeError("Wrong targeted gate registration")
            if (not gate.get("execution_owner") or candidate.node != NodeKey(run, scope, target)
                    or candidate.candidate_sha != sha
                    or check_gate_candidate(candidate, root) != gate["checkout"]):
                raise RuntimeError("Changed sealed Studio candidate")
        claimed = False
        for row in conn.execute(
            "SELECT * FROM events WHERE run_id=? AND id>? AND kind IN "
            "('gate_started','gate_command_claimed','gate_receipt','gate_commands_finished',"
            "'gate_round_interrupted')", (run, event),
        ):
            later = json.loads(row["payload_json"])
            if row["kind"] == "gate_command_claimed":
                if (suite and later.get("gate_suite_id") == suite and later.get("index") == index
                        and row["milestone_id"] == mid and (scope != "task" or row["task_id"] == target)
                        and later.get("execution_owner") == gate.get("execution_owner")
                        and later.get("candidate") == gate["candidate"]):
                    claimed = True
            elif ((suite and later.get("gate_suite_id") == suite)
                  or (later.get("scope"), later.get("target_id")) == (scope, target)):
                raise RuntimeError("Studio gate is closed or superseded")
        if suite and not claimed:
            raise RuntimeError("Missing Studio command claim")
    mode = "milestone" if scope == "milestone" else "gate"
    return dict(identity, mode="targeted" if modules else mode, run=run, gate=event,
                milestone=mid, index=index, log_key=log.stem, suite=suite)
