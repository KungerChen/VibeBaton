"""Skip tests that must terminate a process tree where the environment forbids it.

Executor sandboxes on Windows refuse ``taskkill /T /F`` (Access denied), so tests that check a timed-out or
cancelled child was stopped fail there for every source version. The host gate can terminate processes and
still runs them.
"""

from __future__ import annotations

import functools
import subprocess
import sys
import unittest

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@functools.cache
def process_tree_kill_blocked() -> str | None:
    """Why ``taskkill /T /F`` cannot stop a child here, or ``None`` when it can (always ``None`` off Windows)."""
    if sys.platform != "win32":
        return None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=_NO_WINDOW)
    try:
        result = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(child.pid)],
            capture_output=True, text=True, errors="replace", check=False, creationflags=_NO_WINDOW,
        )
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            detail = (result.stdout + result.stderr).strip()[:200]
            return f"taskkill exited {result.returncode} and the child kept running: {detail}"
        return None
    finally:
        if child.poll() is None:
            try:
                child.kill()
                child.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass


def require_process_tree_kill(case: unittest.TestCase) -> None:
    reason = process_tree_kill_blocked()
    if reason is not None:
        case.skipTest(f"This environment cannot terminate a child process tree; the host gate runs this test. ({reason})")
