"""Verify an isolated runner's output before issuing a Studio gate receipt."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

from .git_ops import probe_git
from .regression_lock import regression_state_dir


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify_regression(context: dict) -> dict:
    """Use host-owned context, never a report path or counts parsed from test output."""
    workdir, sha = Path(context["root"]), context["sha"]
    folder = f"{sha[:12]}-{context['ticket']}"
    root = regression_state_dir(workdir) / "wsl-runs" / folder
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
             and report["event"] == gate["gate"] and report["source_ref"] is None, "wrong gate or candidate")
    if context["integrated"]:
        _require(report["mode"] == "integrated" and context["integrated"] == sha, "wrong integration")
    else:
        log = Path(context["log"])
        _require(report["mode"] in ("milestone", "gate") and gate["run"] == log.parent.parent.name
                 and gate["log_key"] == log.stem and type(gate["gate"]) is int, "wrong gate event")
    backend = report["backend"]
    enabled = context["enabled"]
    allowed = {"wsl2", "windows-fallback"} if enabled else {"windows-disabled"}
    _require(report["enabled"] is enabled and backend in (allowed if sys.platform == "win32" else {"native"}),
             "unexpected execution platform")
    tree = probe_git(workdir, "ls-tree", "-r", "--name-only", sha, "--", "tests")
    _require(tree and tree.returncode == 0, "missing candidate tree")
    modules = {Path(p).name for p in tree.stdout.splitlines() if re.fullmatch(r"tests/test_\w+\.py", p)}
    _require(modules and plan["expected"] == sorted(modules) and report["modules"] == len(modules),
             "module inventory mismatch")
    matrix = json.loads((root / "cases.json").read_bytes())
    _require(len(matrix) == report["tests"] and {k.partition("::")[0] for k in matrix} == modules,
             "missing tests or modules")
    totals = Counter(row["result"] for row in matrix.values())
    _require(set(totals) <= {"passed", "skipped", "expected_failure"} and totals == report["totals"]
             and not report["failures"] and report["exit_code"] == 0, "failed or inconsistent regression")
    if backend == "wsl2":
        _require("native-plan.json" in hashes, "missing Windows plan")
        supplement = json.loads((root/"native-plan.json").read_bytes())
        sides = {"wsl":("linux/", set(plan["linux"])), "windows":("windows/", set(supplement["modules"]))}
        _require(set(plan["native"]) <= sides["windows"][1] and not any(
            row["wsl"] and row["wsl"][0] == "skip" and not row["windows"] for row in matrix.values()),
            "missing Windows coverage")
    else:
        sides = {"native":("", modules)}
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
        last = {r["module"]:r for r in rows[1:-1]}
        actual = {o["module"]+"::"+key:result for o in observations if o["pid"] == last[o["module"]]["pid"]
                  for key,*result in o["cases"]}
        _require(rows[-1] == summary and set(last) == required and all(
            r["commit"] == sha and r["ok"] is True for r in last.values()) and actual == by_id,
            "module observations do not match " + side)
    for row in matrix.values():
        statuses = {row[side][0] for side in sides if row[side]}
        expected = "passed" if "ok" in statuses else "expected_failure" if "xfail" in statuses else "skipped"
        _require(statuses and row["result"] == expected, "incorrect case verdict")
    return dict(candidate=sha, command=gate["command"], gate=gate["gate"], suite=gate.get("suite"),
                report=folder, sha256=hashlib.sha256(raw).hexdigest(), backend=backend, enabled=enabled,
                tests=len(matrix), modules=len(modules), totals=dict(totals))
