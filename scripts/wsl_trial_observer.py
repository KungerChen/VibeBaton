"""Read unittest events from one outer regression_metrics child, without changing it."""
import re
import sys


def test_id(case):
    key = getattr(case, "test_case", case).id()
    return key.removeprefix("tests.") if re.fullmatch(r"[\w.]+", key) else "<fixture>"


def case_status(seen, result):
    """Use the same case identity and status for observed and native runs."""
    status = [[key, "ok"] for key in seen]
    by_id = {item[0]: item for item in status}
    for entries, label in ((result.skipped, "skip"), (result.expectedFailures, "xfail"),
                           (result.failures, "fail"), (result.errors, "error"),
                           ([(t, "") for t in result.unexpectedSuccesses], "xpass")):
        for case, reason in entries:
            key = test_id(case)
            item = by_id.get(key)
            if item is None:
                item = [key, label]
                status.append(item)
            item[1:] = [label]
            if label == "skip":
                item.append(" ".join(str(reason).split())[:240])
    return status


def observe():
    import json
    import os
    import time
    import unittest
    from pathlib import Path

    output = Path(os.environ["VB_PILOT_REPORT"])
    root = Path(os.environ["VB_PILOT_REPO"]).resolve()
    module = sys.argv[-1]
    if (len(sys.argv) != 8 or sys.argv[3:7] != ["discover", "-s", "tests", "-p"]
            or not re.fullmatch(r"test_\w+\.py", module)
            or Path.cwd().resolve() != root or not output.is_dir()
            or Path(sys.argv[0]).resolve() != root / "scripts" / "regression_metrics.py"):
        return
    started = time.time_ns()
    seen = []
    monitor = sys.monitoring
    slot = next((n for n in (3, 4) if monitor.get_tool(n) is None), None)
    if slot is None:
        return
    monitor.use_tool_id(slot, "vibebaton-trial")

    def start(code, offset):
        try:
            seen.append(test_id(sys._getframe(1).f_locals["test"]))
        except Exception:
            seen.append("<unknown>")

    def finish(code, offset, result):
        try:
            data = dict(pid=os.getpid(), start=started, module=module, tests=result.testsRun,
                        skipped=len(result.skipped), cases=case_status(seen, result), end=time.time_ns())
            (output / f"{module}-{started}-{os.getpid()}.json").write_text(
                json.dumps(data), encoding="utf-8")
        except Exception:
            # Missing observations are a comparison error, never a test result.
            pass

    monitor.register_callback(slot, monitor.events.PY_START, start)
    monitor.register_callback(slot, monitor.events.PY_RETURN, finish)
    monitor.set_local_events(slot, unittest.TestResult.startTest.__code__, monitor.events.PY_START)
    monitor.set_local_events(slot, unittest.TextTestRunner.run.__code__, monitor.events.PY_RETURN)


if sys.argv[0].endswith("regression_metrics.py") and hasattr(sys, "monitoring"):
    try:
        observe()
    except Exception:
        pass
