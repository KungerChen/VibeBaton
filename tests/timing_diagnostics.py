"""Failure-only timing notes for real engine, process and HTTP tests."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from inspect import iscoroutinefunction
from unittest.mock import patch

from vibebaton.db import StateStore


class Timeline:
    def __init__(self) -> None:
        self.start = time.monotonic()
        self._lock = threading.Lock()
        self._steps: deque[str] = deque(maxlen=64)

    def mark(self, step: str) -> None:
        with self._lock:
            self._steps.append(f"{time.monotonic() - self.start:.3f}s t{threading.get_ident()} {step}")

    @contextmanager
    def diagnose(self, store: StateStore | None = None, run_id: str | None = None) -> Iterator[None]:
        try:
            yield
        except Exception as exc:
            self.mark(type(exc).__name__)
            with self._lock:
                exc.add_note("Timing: " + " | ".join(self._steps))
            if store is not None:
                # Do not spend another normal busy timeout on a potentially locked database.
                try:
                    uri = store.db_path.as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as conn:
                        event = conn.execute(
                            "SELECT kind FROM events WHERE (? IS NULL OR run_id=?) ORDER BY id DESC LIMIT 1",
                            (run_id, run_id),
                        ).fetchone()
                        busy = conn.execute(
                            "SELECT count(*) FROM run_execution_locks WHERE (? IS NULL OR run_id=?)",
                            (run_id, run_id),
                        ).fetchone()[0]
                    exc.add_note(f"Latest event: {event[0] if event else 'none'}, execution locks: {busy}")
                except sqlite3.Error as error:
                    exc.add_note(f"State snapshot unavailable: {type(error).__name__}")
            raise

    @contextmanager
    def watch(self, owner: object, name: str) -> Iterator[None]:
        """Time an existing callable without retaining its arguments or results."""
        original = getattr(owner, name)

        def call(*args, **kwargs):
            self.mark(name + " start")
            try:
                return original(*args, **kwargs)
            finally:
                self.mark(name + " end")

        async def awaited(*args, **kwargs):
            self.mark(name + " start")
            try:
                return await original(*args, **kwargs)
            finally:
                self.mark(name + " end")

        with patch.object(owner, name, awaited if iscoroutinefunction(original) else call):
            yield

    @contextmanager
    def engine_steps(self) -> Iterator[None]:
        from vibebaton import engine

        with ExitStack() as stack:
            for name in ("create_worktree", "merge_branch_with_resolver", "merge_branch_into", "remove_worktree"):
                stack.enter_context(self.watch(engine, name))
            for name in ("execute_run", "_run_gates", "_merge_with_conflict_resolution"):
                stack.enter_context(self.watch(engine.OrchestrationEngine, name))
            for name in ("claim_run_execution", "release_run_execution"):
                stack.enter_context(self.watch(StateStore, name))
            yield
