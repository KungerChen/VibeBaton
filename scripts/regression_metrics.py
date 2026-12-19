"""Unittest child result handoff and optional Git timings for the parallel runner."""

import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

# Unrecognized subcommands may be private aliases or even arguments. Never emit them.
_VERBS = frozenset("""
    add apply branch cat-file check-ignore checkout cherry-pick clean clone commit config
    diff diff-index fetch for-each-ref init log ls-files ls-tree merge merge-base mv pull
    push read-tree rebase remote reset restore rev-list rev-parse rm show show-ref
    stash status switch symbolic-ref tag update-index update-ref version worktree write-tree
""".split())


def local_now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def git_stats(samples):
    durations = sorted(ms for _, ms in samples)
    count = len(durations)
    return {
        "count": count,
        "verbs": dict(Counter(name for name, _ in samples)),
        "median_ms": statistics.median(durations) if count else None,
        "p95_ms": durations[math.ceil(count * 0.95) - 1] if count else None,
    }


def git_verb(command):
    if not isinstance(command, (list, tuple)) or not command:
        return None
    if os.path.basename(str(command[0])).lower() not in ("git", "git.exe"):
        return None
    args = iter(command[1:])
    for item in args:
        word = str(item)
        if word in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"):
            next(args, None)
        elif not word.startswith("-"):
            return word if word in _VERBS else "other"
    return "other"


def failed_ids(result):
    ids = set()
    for case, _ in result.failures + result.errors + [(case, None) for case in result.unexpectedSuccesses]:
        # Subtest representations include their parameters, which may contain secrets.
        case = getattr(case, "test_case", case)
        name = case.id()
        fixture = re.fullmatch(r"(?:setUp|tearDown)(?:Class|Module) \(([\w.]+)\)", name)
        target = fixture[1] if fixture else name
        if all(part.isidentifier() for part in target.split(".")):
            ids.add(name)
    return sorted(ids)


def run_child():
    destination = Path(sys.argv.pop(1))
    mode = sys.argv.pop(1)
    measure = mode in ("metrics", "evidence")
    if mode == "evidence":
        from wsl_trial_observer import case_status, test_id

        seen = []

        class Recorder(unittest.TextTestResult):
            def startTest(self, test):
                seen.append(test_id(test))
                super().startTest(test)
    sys.path[0] = os.getcwd()
    samples = []
    original = subprocess.run

    def traced(*args, **kwargs):
        verb = git_verb(args[0] if args else kwargs.get("args"))
        if verb is None:
            return original(*args, **kwargs)
        started = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            samples.append((verb, round((time.perf_counter() - started) * 1000, 3)))

    class Runner(unittest.TextTestRunner):
        if mode == "evidence":
            resultclass = Recorder

        def run(self, test):
            result = super().run(test)
            data = {"tests": result.testsRun, "skipped": len(result.skipped), "ok": result.wasSuccessful()}
            if measure:
                data.update(failed_ids=failed_ids(result), git_samples=samples)
            if mode == "evidence":
                data["cases"] = case_status(seen, result)
            destination.write_text(json.dumps(data), encoding="utf-8")
            return result

    if measure:
        subprocess.run = traced
    try:
        unittest.main(module=None, testRunner=Runner)
    finally:
        subprocess.run = original


if __name__ == "__main__":
    run_child()
