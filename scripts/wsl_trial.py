"""Transfer a candidate and its report baseline to a disposable WSL2 Git repository."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from runpy import run_path
import sqlite3
import subprocess
import sys
import time


COMMAND = "python scripts/run_tests_parallel.py"
MILESTONE = f'python -I -B -X utf8 "{Path(__file__).resolve().with_name("run_wsl_regression.py")}" --milestone'
DISTRO = "Ubuntu-24.04"
BASELINE = "2ee37453"
MAX_WSL_JOBS = 24
DEFAULT_WSL_JOBS = min(20, os.cpu_count() or 14)
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def wsl_executable() -> str:
    if sys.platform == "win32":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"
        if candidate.is_file():
            return str(candidate)
    return "wsl.exe"
# A platform partition can cover the whole inventory. The coordinator already
# owns the slot. Older checkouts predate the locked_wait entry point.
PARTITION = ("import sys; sys.path.insert(0,'scripts'); from run_tests_parallel import main; "
             "sys.exit(main(locked_wait=0.0) if 'locked_wait' in main.__code__.co_varnames else main())")


def report_baseline():
    """Only test_panel_report needs an extra historical Git tree."""
    if not Path("tests/test_panel_report.py").is_file():
        return None, None
    try:
        return ref(BASELINE + "^{commit}"), ref(BASELINE + ":src/vibebaton/report.py")
    except subprocess.CalledProcessError:
        return None, None


def validate_group(command, modules):
    if command == MILESTONE:
        command = COMMAND
    if not re.fullmatch(re.escape(COMMAND) + r"(?: test_[A-Za-z0-9_]+)*", command):
        raise ValueError("Only the registered Python gate can launch a group")
    allowed = command.split()[2:]
    if not modules or len(set(modules)) != len(modules) or (allowed and not set(modules) <= set(allowed)):
        raise ValueError("Group must be a nonempty subset of the active gate")


def load_selection(parser, path):
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        parser.error("Invalid selection specification")
    allowed = {"tool", "args", "cwd", "env", "check"}
    if (not isinstance(spec, dict) or not {"tool", "args", "cwd"} <= spec.keys()
            or not set(spec) <= allowed):
        parser.error("Invalid selection specification")
    tool, args, cwd = spec["tool"], spec["args"], spec["cwd"]
    check = spec.get("check", args)
    extra = spec.get("env", {})
    if (tool not in ("unittest", "pytest") or not isinstance(args, list) or not isinstance(check, list)
            or len(args) > 256 or len(check) > 256
            or not all(isinstance(a, str) and a and "\x00" not in a for a in [*args, *check])):
        parser.error("Invalid selection arguments")
    if (not isinstance(cwd, str) or not cwd or "\\" in cwd or "\x00" in cwd
            or PurePosixPath(cwd).is_absolute() or ".." in PurePosixPath(cwd).parts):
        parser.error("Invalid selection directory")
    if (not isinstance(extra, dict) or not set(extra) <= {"PYTEST_ADDOPTS"}
            or not all(isinstance(v, str) and "\x00" not in v for v in extra.values())):
        parser.error("Invalid selection environment")
    root = Path(__file__).resolve().parents[1]
    classifier = root / "src/vibebaton/regression_commands.py"
    if classifier.is_file():
        workdir = (root / cwd).resolve()
        classify = run_path(str(classifier))["classify_discovery"]
        if not workdir.is_relative_to(root.resolve()) or classify(tool, check, workdir, repo=root) != "targeted":
            parser.error("Selection must stay targeted inside the checkout")
    result = dict(tool=tool, args=args, cwd=cwd, env=extra)
    if check != args:
        result["check"] = check
    return result


def git(*args, data=None, cwd=None):
    return subprocess.check_output(["git", *args], input=data, cwd=cwd, **NO_WINDOW)


def ref(name):
    return git("rev-parse", "--verify", name).decode().strip()


def encode(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def current_review(stage, sha):
    """Only serve the exact live gate on the latest independently reviewed commit."""
    run = (stage / "evidence/run-id.txt").read_text(encoding="utf-8-sig").strip()
    db = stage / "VibeBaton/.baton/state.sqlite"
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("begin")
        event_row = conn.execute(
            "select id,milestone_id,payload_json from events where run_id=? "
            "and kind='gate_started' order by id desc limit 1", [run]).fetchone()
        if not event_row:
            raise RuntimeError("No milestone gate has started")
        event, mid, data = event_row
        gate = json.loads(data)
        if gate["command"] == MILESTONE:
            location = Path.cwd().resolve()
            if (location.parent.parent != db.parent.resolve() / "worktrees" or
                    location.parent.name != run[-6:] or location.name != f"_ms_{mid.lower()}"):
                raise RuntimeError("Wrong milestone worktree for the registered gate")
        state = json.loads(conn.execute("select states from bootstrap_runs where run_id=?",
                                        [run]).fetchone()[0])[mid]
        status = conn.execute("select status from runs where id=?", [run]).fetchone()[0]
        commands = json.loads(conn.execute(
            "select gate_commands_json from milestones where run_id=? and id=?", (run, mid)).fetchone()[0])
        closed = conn.execute(
            "select 1 from events where run_id=? and id>? and kind='bootstrap_gate_finished' "
            "and json_extract(payload_json,'$.log_key')=?", (run, event, gate["log_key"])).fetchone()
        if not (status == "RUNNING" and state["phase"] == "final" and gate["scope"] == "milestone"
                and gate["target_id"] == mid and event > state["review_event"] and not closed
                and state["review"]["verdict"] == "PASS" and state["reviewer"]
                and state["reviewer"] == state["review"]["reviewer"] and state["review"]["target_id"] == mid
                and not state["review"]["blocking_issues"] and 0 <= gate["gate_index"] < len(commands)
                and state["revision"] == gate["revision"]
                and commands[gate["gate_index"]] == gate["command"]
                and gate["candidate"] == state["candidate"] == state["last_reviewed"] == sha):
            raise RuntimeError("Requires the open final gate on the approved candidate")
    return dict(run=run, review=state["review_event"], gate=event, milestone=mid, index=gate["gate_index"],
                reviewer=state["reviewer"], command=gate["command"], log_key=gate["log_key"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["cases", "modules", "cancel", "full", "group", "studio",
                                          "standalone", "selection"])
    parser.add_argument("candidate")
    parser.add_argument("stage", type=Path, nargs="?")
    parser.add_argument("out", type=Path)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--modules", nargs="+", default=[])
    parser.add_argument("-j", type=int, default=DEFAULT_WSL_JOBS)
    parser.add_argument("--heavy-jobs", type=int, default=None)
    parser.add_argument("--no-retry", action="store_true")
    parser.add_argument("--fail-fast", action="store_true")
    args = parser.parse_args()
    if args.heavy_jobs is None:
        args.heavy_jobs = args.j
    if args.fail_fast and args.mode != "modules":
        parser.error("Only named modules support fail-fast")
    if (args.stage is None) != (args.mode == "standalone"):
        parser.error("Only standalone runs omit the gate stage")
    start = time.monotonic()
    if not re.fullmatch("[0-9a-f]{40}", args.candidate) or not (1 <= args.heavy_jobs <= args.j <= MAX_WSL_JOBS):
        parser.error("Require full candidate and bounded worker count")
    sha = ref(args.candidate + "^{commit}")
    if sha != args.candidate:
        parser.error("Resolved object differs from candidate")
    batches, selection = [], None
    if args.selection is not None and args.mode != "selection":
        parser.error("Selection options are only valid in selection mode")
    if args.mode == "selection":
        if args.selection is None or args.modules or args.cases:
            parser.error("Selection mode requires exactly one --selection specification")
        selection = load_selection(parser, args.selection)
    elif args.mode == "cases":
        batches = json.loads(args.cases.read_text(encoding="utf-8"))
        if not (batches and all(batches) and 0 < sum(map(len, batches)) <= 100 and
                all(re.fullmatch(r"tests\.test_\w+\.\w+\.test_\w+", name)
                    for batch in batches for name in batch)):
            parser.error("Require explicit targeted cases")
    elif args.mode in ("modules", "cancel"):
        if not (1 <= len(args.modules) <= 14 and all(re.fullmatch(r"test_\w+", m) for m in args.modules)):
            parser.error("Require limited named modules")
    elif args.mode in ("group", "studio", "standalone"):
        if not args.modules or not all(re.fullmatch(r"test_\w+", m) for m in args.modules):
            parser.error("No valid module list")
    elif args.modules or args.cases:
        parser.error("Full pilot has no filters")
    if args.mode in ("studio", "standalone"):
        here = Path(__file__).resolve().parent
        sys.path[:0] = [str(here), str(here.parents[2] if here.parent.name == "_assets" else here.parent / "src")]
        from vibebaton.regression_lock import inside_full_run
        from wsl_trial_studio import current_studio_gate
        if not inside_full_run(Path.cwd()):
            parser.error("Full partitions require the unified regression coordinator")

    def read_gate():
        return current_studio_gate(sha) if args.mode == "studio" else current_review(args.stage, sha)

    gate = read_gate() if args.mode in ("full", "group", "studio") else None
    if args.mode == "group":
        validate_group(gate["command"], args.modules)
    if args.mode == "full" and gate["command"] != COMMAND:
        parser.error("Not a full Python gate")
    old, report_blob = report_baseline()
    tree = ref(sha + "^{tree}")
    revisions = list(dict.fromkeys([sha, old] if old else [sha]))
    objects = git("rev-list", "--objects", "--no-object-names", *(c + "^{tree}" for c in revisions))
    payload = git("pack-objects", "--stdout", "--delta-base-offset", "--threads=2",
                  data=objects + ("\n".join(revisions)+"\n").encode("ascii"))
    guest = Path(__file__).with_name("wsl_trial_guest.py").read_bytes()
    observer = Path(__file__).with_name("wsl_trial_observer.py").read_text(encoding="utf-8")
    config = dict(mode=args.mode, candidate=sha, baseline=old, tree=tree, cases=batches,
                  report_blob=report_blob, modules=args.modules, no_retry=args.no_retry, keep_going=not args.fail_fast,
                  jobs=args.j, heavy=args.heavy_jobs, observer=observer, partition=PARTITION, pack_size=len(payload))
    if selection is not None:
        config["selection"] = selection
    args.out.mkdir(parents=True, exist_ok=False)
    command = [wsl_executable(), "--distribution", DISTRO, "--cd", "/", "--exec",
               "/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "LC_ALL=C.UTF-8",
               "/usr/bin/python3", "-I", "-B", "-c",
               f"import sys; exec(compile(sys.stdin.buffer.read({len(guest)}), 'guest.py', 'exec'))"]
    blob = guest + encode(config) + b"\n" + payload
    sent = time.monotonic()
    if gate:
        if read_gate() != gate:
            raise RuntimeError("Gate moved while preparing candidate")
    # The guest watches this pipe. A cancelled Windows owner closes it even on forced exit.
    with (args.out / "guest.err").open("wb") as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, **NO_WINDOW
    ) as proc:
        result = None
        try:
            try:
                proc.stdin.write(blob)
                proc.stdin.flush()
                if args.mode == "cancel":
                    proc.stdin.close()
            except OSError:
                pass
            for line in proc.stdout:
                if line.startswith(b"VB "):
                    print(line[3:].decode("utf-8", "replace").rstrip(), flush=True)
                else:
                    try:
                        result = json.loads(line)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        result = None
                        break
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if proc.wait() or result is None:
            raise RuntimeError(f"WSL2 failed to return results. See {args.out / 'guest.err'}")
        data = result
    data.update(prep_s=sent-start, size_bytes=len(payload), gate=gate,
                observer_sha=hashlib.sha256(observer.encode()).hexdigest(),
                guest_sha=hashlib.sha256(guest).hexdigest(), **{k:v for k,v in config.items() if k!="observer"})
    for i, row in enumerate(data["runs"]):
        path = args.out / f"run-{i}.log"
        path.write_bytes(row.pop("log").encode("utf-8"))
        row["log_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    for key in ("observations", "measurements"):
        entries = data.pop(key)
        data[key+"_count"] = len(entries)
        (args.out / (key+".json")).write_bytes(encode(entries))
    data["elapsed_s"] = time.monotonic()-start
    (args.out / "results.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(sha[:8], args.mode, "rc", [row["rc"] for row in data["runs"]], "clean", data["clean"],
          "removed", data["removed"], "observations", data["observations_count"],
          "tests_s", round(data["execution_s"], 3), "total_s", round(data["elapsed_s"], 3))
    if not data["removed"] or not data["clean"] or any(row["remaining"] or row["lingering"] for row in data["runs"]):
        return 2
    if args.mode == "cancel":
        return int(data["runs"][0]["rc"] != -15)
    if args.mode == "selection":
        rc = data["runs"][0]["rc"]
        return rc if 0 <= rc <= 255 else 1
    return int(any(row["rc"] for row in data["runs"]))


if __name__ == "__main__":
    sys.exit(main())
