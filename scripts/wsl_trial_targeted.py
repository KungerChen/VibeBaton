"""Run an exact module selection without full-suite admission or history."""
from argparse import Namespace
from contextlib import chdir
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

import run_wsl_regression as runner
from run_wsl_regression import announce, load, require, write


def linux_group(snap, out: Path, modules: set[str], options: Namespace):
    """Keep each bounded guest receipt and expose one checked platform summary."""
    names = sorted(modules)
    limit = 14
    if len(names) > limit:
        out.mkdir()
    attempts, observations, batches, summaries = [], [], [], []
    for index in range(0, len(names), limit):
        folder = out if len(names) <= limit else out / f"batch-{index // limit}"
        group = set(names[index:index + limit])
        result = runner.run_linux(snap.sha, Path.cwd(), folder, group, False, None, options, snap=snap)
        if folder == out:
            return result
        rows = load(folder/"measurements.json")
        if not index:
            start = dict(rows[0], modules=len(names))
        attempts.extend(rows[1:-1])
        observations.extend(load(folder/"observations.json"))
        batches.append(load(folder/"results.json"))
        summaries.append(rows[-1])
        with (out/"run-0.log").open("ab") as log:
            log.write((folder/"run-0.log").read_bytes())
        require(options.keep_going or not rows[-1]["exit_code"] or index + limit >= len(names),
                f"Confirmed failure. NOT RUN: {names[index + limit:]}")

    # Do not average percentiles. The per-process timings and Git statistics
    # stay in the original batch files, covered by the parent report hashes.
    end = dict(event="summary", commit=snap.sha, run_id=start["run_id"], batches=summaries,
               exit_code=max(s["exit_code"] for s in summaries))
    for key in ("tests", "skipped", "missing_metrics", "seconds", "serial_seconds"):
        end[key] = sum(s[key] for s in summaries)
    for key in ("failed", "flaky", "not_run"):
        end[key] = sorted(name for s in summaries for name in s[key])
    rows = [start, *(dict(row, run_id=start["run_id"]) for row in attempts), end]
    values = runner.check_attempts(modules, snap.sha, rows, observations, end["exit_code"],
                                   no_retry=options.no_retry, keep_going=options.keep_going)
    write(out/"measurements.json", rows)
    write(out/"observations.json", observations)
    write(out/"results.json", dict(candidate=snap.sha, source_tree=snap.tree, mode="modules", gate=None,
                                   clean=all(b["clean"] for b in batches), removed=all(b["removed"] for b in batches),
                                   modules=[n[:-3] for n in names], batches=batches))
    return values


def parallel(root: Path, options: Namespace, *, context: dict | None = None) -> int:
    from wsl_trial_snapshot import single_flight, snapshot

    root = root.resolve()
    sealed = context is not None
    if options.metrics_dir and not sealed:
        options.metrics_dir = options.metrics_dir.resolve()
    names = runner.module_names(options)
    require(sealed == (runner.STUDIO_GATE in os.environ), "Studio registration mismatch")
    require(names and all(re.fullmatch(r"test_\w+\.py", n) for n in names), "Expected named test modules")
    if sealed:
        require(context == json.loads(os.environ[runner.STUDIO_GATE]) and names == context["modules"]
                and root == Path.cwd().resolve(), "Wrong Studio selection or registration")
    inventory = {p.name for p in (root/"tests").glob("test_*.py") if p.is_file()}
    expected, wsl, native = runner.partition(set(names))
    require(expected <= inventory and (len(expected) == 1 or expected != inventory),
            "Missing module or full suite in targeted request")
    enabled = runner.acceleration_enabled()
    with chdir(root), snapshot(root, sealed=sealed) as snap:
        head = runner.ref("HEAD")
        active = runner.current_studio_gate(head) if sealed else None
        if sealed:
            require(snap.sha == head == context["sha"] and active["mode"] == "targeted"
                    and active["ticket"] == context["ticket"] and re.fullmatch("[a-f0-9]{32}", active["ticket"]),
                    "Wrong targeted gate or candidate")
        backend, reason = runner.backend_policy(options, enabled, targeted=True, windows_only=not wsl)
        if backend == "wsl2" and not wsl:
            reason = "Windows-only selection: " + ", ".join(runner.NATIVE[n] for n in names)
            announce(reason)
        policy = dict(j=options.j, heavy_jobs=options.heavy_jobs, keep_going=options.keep_going,
                      no_retry=options.no_retry, metrics_dir=str(options.metrics_dir) if options.metrics_dir else None)
        manifest = dict(selection="targeted", mode="targeted" if sealed else "standalone", gate=active,
                        candidate=snap.sha, tree=snap.tree, native_head=head, source_ref=None, diagnostic=False,
                        enabled=enabled, backend=backend,
                        fallback_reason=reason, expected=sorted(expected), executor=runner.executors(), options=policy)

        def validate():
            if sealed:
                runner.check_candidate(head, root, active)
            else:
                with snapshot(root) as current:
                    require(current.tree == snap.tree and runner.ref("HEAD") == head, "Targeted inputs changed")

        owner = False

        def run():
            nonlocal owner
            owner = True
            started = time.monotonic()
            ticket = active["ticket"] if sealed else uuid.uuid4().hex[:12]
            out = runner.regression_state_dir(root) / "wsl-runs" / f"{snap.sha[:12]}-{ticket}"
            announce(f"Targeted · {backend} · {', '.join(names)} · Evidence: {out}")
            if backend != "wsl2":
                return runner.native_report(out, manifest, started, options, 0.0, validate)
            try:
                return runner.dual_report(out, manifest, started, options, wsl, native, False, validate,
                                          lambda: linux_group(snap, out/"linux", wsl, options))
            except RuntimeError:
                # A fail-fast stop cannot produce a complete receipt. Retain
                # the real attempts even when a later batch never started.
                if options.metrics_dir:
                    for side in ("linux", "windows"):
                        path = out/side/"measurements.json"
                        parts = [path] if path.exists() else sorted((out/side).glob("batch-*/measurements.json"))
                        if parts:
                            runner.export_metrics(options, out, side, (r for p in parts for r in load(p)))
                raise

        if sealed:
            validate()
            return run()
        identity = dict(entry="parallel", tree=snap.tree, head=head, modules=names, options=policy, backend=backend,
                        enabled=enabled, reason=reason,
                        python=sys.version, executable=sys.executable, executor=manifest["executor"])
        result = single_flight(root, identity, run)
        if not owner:
            validate()
        return result
