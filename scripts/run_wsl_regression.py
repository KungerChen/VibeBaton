"""Run a live Python milestone gate on WSL2 with explicit native Windows coverage."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from wsl_trial import COMMAND, current_review, git, ref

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


def check_attempts(requested, sha, rows, observations, rc):
    require(requested and len(rows) >= 3, "No modules or results")
    start, end = rows[0], rows[-1]
    require(start["event"] == "start" and end["event"] == "summary" and start["modules"] == len(requested),
            "Missing runner summary or module count")
    require(all(r["commit"] == sha and r["run_id"] == start["run_id"] for r in rows),
            "Different Git version or runner")
    require(start["keep_going"] and not start["no_retry"] and not end["not_run"] and not end["missing_metrics"],
            "Incomplete execution or missing metrics")
    require(rc == end["exit_code"] == int(bool(end["failed"])), "Process exit and summary differ")
    observed = {(o["module"], o["pid"]): o for o in observations}
    require(len(observed) == len(rows) - 2 == len(observations), "Observation count mismatch")
    last, values = {}, {}
    for r in rows[1:-1]:
        name, attempt = r["module"], r["attempt"]
        prev = last.get(name)
        require(r["event"] == "attempt" and name in requested and 1 <= attempt <= 3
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
    require(all(r["ok"] or (r["attempt"] == 3 and r["serial"]) for r in last.values()),
            "A failure was not confirmed individually")
    return values, end


def run_linux(sha, stage, out, modules, full):
    mode = "full" if full else "group"
    cmd = [sys.executable, "-I", "-B", str(HERE/"wsl_trial.py"), mode, sha, str(stage), str(out)]
    if not full:
        cmd += ["--modules", *[n[:-3] for n in sorted(modules)]]
    print(f"WSL2 · {len(modules)} modules · {mode} · SHA {sha}", flush=True)
    rc = subprocess.call(cmd)
    data = load(out/"results.json")
    require(data["clean"] and data["removed"] and data["candidate"] == sha and data["source_tree"] == ref("HEAD^{tree}")
            and data["baseline_blob"] == ref("15c6833:src/vibebaton/report.py")
            and data["gate"] == current_review(stage, sha), "WSL2 version, cleanup or review mismatch")
    require(len(data["runs"]) == 1 and data["runs"][0]["rc"] == rc
            and not data["runs"][0]["remaining"] and not data["runs"][0]["lingering"],
            "WSL2 process, cleanup or exit mismatch")
    return check_attempts(modules, sha, load(out/"measurements.json"), load(out/"observations.json"), rc)


def run_native(sha, out, modules):
    require(modules, "Empty native plan could launch a second full regression")
    out.mkdir()
    observer = out / "observer"
    observer.mkdir()
    records = out / "records"
    records.mkdir()
    (observer / "sitecustomize.py").write_bytes((HERE/"wsl_trial_observer.py").read_bytes())
    env = os.environ.copy()
    root = Path.cwd()
    env.update(PYTHONPATH=os.pathsep.join([str(root/"src"), str(observer)]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", VB_PILOT_REPORT=str(records),
               VB_PILOT_REPO=str(root))
    cmd = [sys.executable, "scripts/run_tests_parallel.py", "--keep-going", "--metrics-dir", str(out),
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
    return check_attempts(modules, sha, rows, observed, rc)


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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("candidate")
    parser.add_argument("command")
    parser.add_argument("--diagnostic", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    sha = args.candidate
    require(re.fullmatch("[a-f0-9]{40}", sha) and ref("HEAD") == sha and not git("status", "--porcelain"),
            "Requires a clean checkout of the approved SHA")
    active = current_review(args.stage, sha)
    require(args.command == active["command"], "Wrong command for open gate")
    inventory = {p.name for p in Path("tests").glob("test_*.py")}
    tracked = {Path(p).name for p in git("ls-tree", "-r", "--name-only", sha, "--", "tests").decode().splitlines()
               if re.fullmatch(r"tests/test_\w+\.py", p)}
    require(inventory == tracked, "Working tree and committed modules differ")
    full = args.command == COMMAND
    diagnostic = full and args.diagnostic
    expected, wsl, native = selection(args.command, inventory, diagnostic)
    root = args.destination / f"{active['index']}-{active['gate']}"
    root.mkdir(parents=True, exist_ok=False)
    manifest = dict(gate=active, candidate=sha, diagnostic=diagnostic, expected=sorted(expected),
                    linux=sorted(wsl), native={key:NATIVE[key] for key in sorted(native)},
                    executor={p.name: digest(p) for p in [Path(__file__), *sorted(HERE.glob("wsl_trial*.py"))]})
    manifest["wsl_unavailable"] = {k: v for k, v in manifest["native"].items() if k not in wsl}
    write(root/"plan.json", manifest)
    print(f"Registered: {args.command}\nEvidence: {root}", flush=True)
    left, lsummary = run_linux(sha, args.stage, root/"linux", wsl, diagnostic) if wsl else ({}, {})
    supplemental = {m for m, rows in left.items() if any(v[0] == "skip" for v in rows.values())}
    if full and "test_conflict_resolver_engine.py" in expected:
        supplemental.add("test_conflict_resolver_engine.py")
    native |= supplemental
    write(root/"native-plan.json", dict(modules=sorted(native), supplemental=sorted(supplemental)))
    require(current_review(args.stage, sha) == active and ref("HEAD") == sha, "Gate changed before native coverage")
    right, rsummary = run_native(sha, root/"windows", native) if native else ({}, {})
    require(ref("HEAD") == sha and not git("status", "--porcelain") and current_review(args.stage, sha) == active,
            "Candidate or active gate changed during validation")
    matrix = combine(expected, left, right, native)
    write(root/"cases.json", matrix)
    write(root/"wsl-coverage.json", dict(not_scheduled=manifest["wsl_unavailable"],
         skipped={k:v for k,v in matrix.items() if v["wsl"] and v["wsl"][0] == "skip"}))
    missing = {k:v for k,v in matrix.items() if v["result"] == "skipped"}
    failures = {k:v for k,v in matrix.items() if v["result"] == "failed"}
    totals = dict(Counter(r["result"] for r in matrix.values()))
    files = [root/"plan.json", root/"native-plan.json", root/"cases.json", root/"wsl-coverage.json"]
    for side in ("linux", "windows"):
        if (root/side).is_dir():
            files.extend(root/side/f for f in ("measurements.json", "observations.json", "run-0.log"))
    if left:
        files.append(root/"linux"/"results.json")
    elapsed = time.monotonic()-started
    rc = int(bool(failures or lsummary.get("exit_code", 0) or rsummary.get("exit_code", 0)))
    write(root/"report.json", dict(candidate=sha, event=active["gate"], modules=len(expected), tests=len(matrix),
                                   totals=totals, not_executed=missing, failures=failures,
                                   wsl_modules=len(left), windows_modules=len(right),
                                   subsystems={"wsl":lsummary, "windows":rsummary},
                                   seconds=elapsed, exit_code=rc,
                                   hashes={p.relative_to(root).as_posix():digest(p) for p in files}))
    print(f"{len(expected)} modules, {len(left)} WSL2, {len(right)} Windows. Actual totals: {totals}")
    for key, item in failures.items():
        print("FAILED", key, item)
    for key, item in missing.items():
        print("SKIPPED", key, item)
    print(f"Report SHA256 {digest(root/'report.json')}")
    print(f"Ran {len(matrix)} tests in {elapsed:.3f}s")
    print(("FAILED" if rc else "OK") + (f" (skipped={len(missing)})" if missing else ""))
    return rc


if __name__ == "__main__":
    sys.exit(main())
