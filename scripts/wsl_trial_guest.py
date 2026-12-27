"""Guest half of the local Windows/WSL2 comparison. Runs from stdin in a fresh tmpfs."""
import json
import os
from pathlib import Path
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


def read_processes(group):
    matches = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == group and fields[0] != "Z":
                matches.append(int(stat.parent.name))
        except (OSError, ValueError, IndexError):
            continue
    return matches


def run(root, report, options):
    source = root / "source"
    home, tmp, tools, monitor, records, measurements = (
        root / key for key in ("home", "tmp", "bin", "monitor", "records", "metrics"))
    for path in (source, home, tmp, tools, monitor, records, measurements):
        path.mkdir()
    (tools / "python").symlink_to(sys.executable)
    (monitor / "sitecustomize.py").write_text(options["observer"], encoding="utf-8")
    env = dict(PATH=f"{tools}:/usr/local/bin:/usr/bin:/bin", LC_ALL="C.UTF-8",
               HOME=str(home), USERPROFILE=str(home), TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp),
               GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               PYTHONPATH=str(source / "src"), VIBEBATON_DSH_CREDENTIALS=str(home / ".absent"))
    selection = options.get("selection") if options["mode"] == "selection" else None
    if selection:
        env.update(selection.get("env", {}))
        if selection["tool"] == "pytest":
            cache = f"-o cache_dir={tmp / 'pytest-cache'}"
            env["PYTEST_ADDOPTS"] = " ".join(filter(None, [env.get("PYTEST_ADDOPTS", ""), cache]))
    def git(*args, data=None):
        return subprocess.check_output(["git", *args], cwd=source, input=data, env=env).strip()

    candidate = options["candidate"]
    old = options["baseline"]
    start = time.monotonic()
    git("init", "-q", "-b", "main")
    git("index-pack", "--stdin", data=sys.stdin.buffer.read(options["pack_size"]))
    shallow = candidate + "\n" + (old + "\n" if old and old != candidate else "")
    (source / ".git/shallow").write_text(shallow, encoding="ascii")
    git("checkout", "-q", "--detach", candidate)
    assert git("rev-parse", "HEAD").decode() == candidate
    assert git("rev-parse", "HEAD^{tree}").decode() == options["tree"]
    if old:
        assert git("rev-parse", f"{old}:src/vibebaton/report.py").decode() == options["report_blob"]
        assert git("show", f"{old}:src/vibebaton/report.py")
    assert not git("status", "--porcelain")
    report.update(checkout_s=time.monotonic()-start, python=sys.version.split()[0],
                  git=git("--version").decode(), node=bool(shutil.which("node", path=env["PATH"])),
                  tmpfs=str(root), source_tree=options["tree"], baseline_blob=options["report_blob"])
    if options["mode"] == "cancel":
        batches = [["-c", "import time; time.sleep(60)"]]
    elif options["mode"] == "cases":
        batches = [["-m", "unittest", "-v", *group] for group in options["cases"]]
    elif options["mode"] == "selection":
        batches = [["-m", selection["tool"], *selection["args"]]]
    else:
        env.update(VB_PILOT_REPORT=str(records), VB_PILOT_REPO=str(source),
                   PYTHONPATH=f"{source}/src:{monitor}")
        batches = [["-c", options["partition"], "-j", str(options["jobs"]),
                    "--heavy-jobs", str(options["heavy"]), "--metrics-dir", str(measurements),
                    *(["--keep-going"] if options.get("keep_going", True) else []),
                    *(["--no-retry"] if options["no_retry"] else []), *options["modules"]]]
    report["runs"] = []
    start = time.monotonic()
    for i, args in enumerate(batches):
        batch_home = home / str(i)
        batch_home.mkdir()
        before = time.monotonic()
        log = root / f"trial-{i}.log"
        cwd = source
        batch_env = dict(env, HOME=str(batch_home), USERPROFILE=str(batch_home))
        if selection:
            cwd = (source / selection["cwd"]).resolve()
            if not cwd.is_relative_to(source.resolve()) or not cwd.is_dir():
                raise RuntimeError("Invalid selection working directory")
            cases = records / "selected"
            batch_env.update(_VIBEBATON_WSL_SELECTION="1", _VIBEBATON_CASES=str(cases))
        with log.open("wb") as out:
            proc = subprocess.Popen([sys.executable, "-B", *args], cwd=cwd,
                                    env=batch_env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                def parent_closed():
                    while not finished.is_set():
                        if select.select([sys.stdin], [], [], 0.25)[0] and not os.read(0, 1):
                            if proc.poll() is None:
                                try:
                                    os.killpg(proc.pid, signal.SIGTERM)
                                except ProcessLookupError:
                                    pass
                            return
                finished = threading.Event()
                watcher = threading.Thread(target=parent_closed, daemon=True)
                watcher.start()
                for line in proc.stdout:
                    out.write(line)
                    if selection:
                        print("VB " + line.decode("utf-8", "replace").rstrip("\n"), flush=True)
                    elif line.startswith(b"[") and b" tests " in line and len(line) < 190:
                        print("VB WSL2", line.decode("utf-8", "replace").rstrip(), flush=True)
                code = proc.wait()
                finished.set()
                watcher.join()
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                unclosed = read_processes(proc.pid)
                if unclosed:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    for _ in range(50):
                        if not read_processes(proc.pid):
                            break
                        time.sleep(0.1)
        report["runs"].append(dict(seconds=time.monotonic()-before, rc=code, lingering=len(unclosed),
                                   remaining=len(read_processes(proc.pid)),
                                   log=log.read_text(encoding="utf8",errors="replace")))
    if selection and (not code or cases.exists()):
        report["selected"] = json.loads(cases.read_bytes())
    report["execution_s"] = time.monotonic()-start
    report["max_child_rss_kib"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    report["measurements"] = [json.loads(line) for m in measurements.glob("*.jsonl")
                              for line in m.read_text(encoding="utf-8").splitlines()]
    report["observations"] = [json.loads(p.read_text(encoding="utf8")) for p in records.glob("*.json")]
    report["clean"] = not bool(git("status", "--porcelain"))


options = json.loads(sys.stdin.buffer.readline())
report = {}
if subprocess.check_output(["findmnt", "-no", "FSTYPE", "/dev/shm"]).strip() != b"tmpfs":
    raise RuntimeError("Expected dedicated tmpfs")
if shutil.disk_usage("/dev/shm").free < 2 * 1024**3:
    raise RuntimeError("Insufficient free tmpfs")
with tempfile.TemporaryDirectory(prefix="vb-wsl-", dir="/dev/shm") as owned:
    stop = threading.Event()
    def sample():
        available = int(next(l.split()[1] for l in Path("/proc/meminfo").read_text().splitlines()
                             if l.startswith("MemAvailable:")))
        return available, shutil.disk_usage("/dev/shm").used
    initial, used = sample()
    def measure():
        while True:
            current, shm = sample()
            report["wsl_available_drop_peak_kib"] = max(report.get("wsl_available_drop_peak_kib", 0),
                                                        initial-current)
            report["tmpfs_peak_bytes"] = max(report.get("tmpfs_peak_bytes", 0), shm-used)
            if stop.wait(0.20):
                break
    progress = threading.Thread(target=measure, daemon=True)
    progress.start()
    try:
        run(Path(owned), report, options)
    finally:
        stop.set()
        progress.join()
    cleaning = time.monotonic()
report["removed"] = not Path(owned).exists()
report["cleanup_s"] = time.monotonic()-cleaning
print(json.dumps(report))
