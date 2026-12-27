"""Cross-platform gate invariants. These tests never launch a full suite."""
import asyncio
from contextlib import chdir, closing, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from vibebaton.regression_lock import STUDIO_GATE, STUDIO_MILESTONE
from tests.test_run_tests_parallel import module_tree

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import run_tests_parallel as parallel
    import run_wsl_regression as runner
    import wsl_trial_checkout as independent
    import wsl_trial_targeted as targeted
    from run_wsl_regression import COMMAND, NATIVE, check_attempts, combine, run_native, selection
    from wsl_trial import MILESTONE, current_review, validate_group

SHA = "4" * 40
NAME = "test_conflict_resolver_engine.py"


def passing_attempts(names, **flags):
    common = dict(commit=SHA, run_id=names[0])
    rows = [dict(common, event="start", modules=len(names), full_run=False, **flags)]
    observed = []
    for name in names:
        item = dict(module=name, pid=1, tests=1, skipped=0)
        rows.append(dict(common, **item, event="attempt", attempt=1, ok=True, exit_code=0, failed_ids=[]))
        observed.append(dict(item, cases=[["x", "ok"]]))
    rows.append(dict(common, event="summary", tests=len(names), skipped=0, exit_code=0, failed=[], flaky=[],
                     not_run=[], missing_metrics=0, seconds=1, serial_seconds=0))
    return rows, observed


@contextmanager
def gate_database(db, root, mid, event, gate):
    # The verifier uses a separate read-only connection, so publish each mutation immediately.
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.executescript("""
            CREATE TABLE runs(id,status,repo_path);
            CREATE TABLE milestones(run_id,id,gate_commands_json);
            CREATE TABLE tasks(run_id,id,milestone_id,spec_json);
            CREATE TABLE bootstrap_runs(run_id,states);
            CREATE TABLE events(id,run_id,milestone_id,task_id,kind,payload_json);
        """)
        conn.execute("INSERT INTO runs VALUES ('run','RUNNING',?)", (str(root),))
        task = gate["target_id"] if gate["scope"] == "task" else None
        conn.execute("INSERT INTO events VALUES (?,'run',?,?,'gate_started',?)", (event, mid, task, json.dumps(gate)))
        yield conn


class DefaultRoutingTests(unittest.TestCase):
    def test_host_requires_complete_fresh_proof_even_if_the_candidate_script_exits_zero(self):
        from vibebaton import evidence, gates, regression_lock as slots, studio_settings
        from vibebaton.regression_proof import verify_regression

        source = "import unittest\nclass Check(unittest.TestCase):\n    def test_ok(self): pass\n"
        root = module_tree(self, dict(test_a=source, test_b=source), scripts="print('Ran 1 test')\n")

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

        git("init", "-q")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        enabled = sys.platform != "win32"
        setting = self.enterContext(patch.object(studio_settings, "regression_settings", return_value={"enabled": enabled}))
        command = "python -m unittest discover -s tests"
        with slots.regression_source(integrated_sha=sha, credentials_path=root / "isolated.json"):
            result = asyncio.run(gates.run_gate_command(command, root))
            setting.assert_called_once_with(root / "isolated.json")
            self.assertTrue(result.passed, result.stderr)
            proof = result.regression
            self.assertEqual((proof["command"], proof["tests"], proof["modules"]), (command, 2, 2))
            folder = slots.regression_state_dir(root) / "wsl-runs" / proof["report"]
            context = dict(root=str(root), integrated=sha, sha=sha, command=command, enabled=enabled,
                           ticket=proof["report"].split("-")[1])
            self.assertEqual(verify_regression(context), proof)
            for named in (COMMAND + " test_a", "python -m unittest tests.test_a", "pytest tests/test_a.py"):
                with self.subTest(command=named):
                    targeted = asyncio.run(gates.run_gate_command(named, root))
                    self.assertTrue(targeted.passed, targeted.stderr)
                    receipt = targeted.regression
                    self.assertEqual((receipt["selection"], receipt["tests"], receipt["modules"]), ("targeted", 1, 1))
                    plan = runner.load(folder.parent / receipt["report"] / "plan.json")
                    self.assertEqual(plan["expected"], ["test_a.py"])
                    for flag in ("no_retry", "keep_going"):
                        self.assertIs(plan["options"][flag], not named.startswith(COMMAND))
            with self.assertRaises(ValueError):
                verify_regression(dict(context, command="pytest"))
            (folder / "cases.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "changed cases"):
                verify_regression(context)
            fake = gates.GateCommandResult(STUDIO_MILESTONE, True, 0, "Ran 1 test", "", 0)
            self.assertFalse(evidence.receipt_payload("milestone", "M", fake)["passed"])
            with patch.object(gates, "_run_gate_command", return_value=fake):
                blocked = asyncio.run(gates.run_gate_command(STUDIO_MILESTONE, root))
                self.assertFalse(blocked.passed)
                self.assertIn("receipt rejected", blocked.stderr)
        with slots.regression_source(integrated_sha=sha, scope="task"), \
                patch.object(gates, "_run_gate_command") as launch:
            for cmd in ("pytest tests", "python -m unittest discover", "pytest tests && echo ok"):
                self.assertFalse(asyncio.run(gates.run_gate_command(cmd, root)).passed)
            launch.assert_not_called()

    def test_windows_legacy_and_project_routing_skip_internal_partitions(self):
        root = module_tree(self, {"test_a": ""})
        (root / ".git").mkdir()
        self.enterContext(patch.object(parallel, "DEFAULT_ROOT", root))
        auto = self.enterContext(patch.object(runner, "automatic", return_value=5))
        slot = self.enterContext(patch.object(parallel, "full_run_slot", return_value=nullcontext(0)))
        native = self.enterContext(patch.object(parallel, "run_suite", return_value=0))
        with patch.object(parallel, "sys", platform="win32"):
            self.assertEqual(parallel.main(["test_a"]), 0)
            auto.assert_not_called()
            self.assertEqual(parallel.main(["-j2", "--heavy-jobs", "1", "--no-retry"]), 5)
            self.assertEqual(runner.worker_flags(auto.call_args.args[1]),
                             ["-j", "2", "--heavy-jobs", "1", "--no-retry"])
            self.assertEqual(parallel.main([], locked_wait=1.5), 0)
            self.assertEqual(native.call_args.args[-1], 1.5)
            slot.assert_not_called()
        with patch.object(parallel, "sys", platform="linux"):
            self.assertEqual(parallel.main([]), 0)
        (root / "scripts").mkdir()
        for script in ("run_tests_parallel", "run_wsl_regression", "wsl_trial_studio", "wsl_trial_targeted"):
            (root / f"scripts/{script}.py").touch()
        with patch.object(targeted, "parallel", return_value=7) as route:
            with patch.object(parallel, "sys", platform="win32"):
                self.assertEqual(parallel.main(["-j2", "test_a"]), 7)
                self.assertEqual(route.call_args.args[1].modules, ["test_a"])
                self.assertEqual(parallel.main(["test_a"], locked_wait=0), 0)
                with patch.dict(os.environ, _VIBEBATON_NATIVE_ROOT=str(root)):
                    self.assertEqual(parallel.main(["test_a"]), 0)
            with patch.object(parallel, "sys", platform="linux"):
                self.assertEqual(parallel.main(["test_a"]), 0)
            route.assert_called_once()
        slot.assert_called_once()
        auto.assert_called_once()

    def test_preflight_runs_only_when_enabled(self):
        self.enterContext(redirect_stdout(StringIO()))
        probe = self.enterContext(patch.object(runner, "check_platforms"))
        pref = self.enterContext(patch.object(runner, "regression_settings", return_value={"enabled": False}))
        with patch.object(runner, "sys", platform="linux"):
            self.assertEqual(runner.select_backend(None), "native")
        pref.assert_not_called()
        with patch.object(runner, "sys", platform="win32"):
            self.assertEqual(runner.select_backend(None), "windows-disabled")
            probe.assert_not_called()
            pref.return_value = {"enabled": True}
            self.assertEqual(runner.select_backend(None), "wsl2")
            args = parallel.parse_options(["-j25", "--heavy-jobs", "25"])
            self.assertEqual(runner.select_backend(args), "wsl2")
            self.assertEqual((args.j, args.heavy_jobs), (24, 24))
            args24 = parallel.parse_options(["-j24", "--heavy-jobs", "24"])
            self.assertEqual(runner.select_backend(args24), "wsl2")
            self.assertEqual((args24.j, args24.heavy_jobs), (24, 24))
            probe.side_effect = FileNotFoundError("wsl.exe")
            self.assertEqual(runner.select_backend(None), "windows-fallback")

    def test_studio_command_must_match_an_open_registered_gate(self):
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(repo))
        db = repo / ".baton/state.sqlite"
        db.parent.mkdir()
        context = dict(command=STUDIO_MILESTONE, root=str(repo), sha=SHA, integrated=None, db=str(db),
                       log=str(db.parent / "runs/run/gates/key.log"))
        self.enterContext(patch.dict(os.environ, {STUDIO_GATE: json.dumps(context)}))
        gate = dict(log_key="key", scope="milestone", target_id="M1", index=2, total=2, command=STUDIO_MILESTONE)
        with gate_database(db, repo, "M1", 7, gate) as conn:
            conn.execute("INSERT INTO milestones VALUES ('run','M1',?)", (json.dumps(["first", STUDIO_MILESTONE]),))
            self.assertEqual(runner.current_studio_gate(SHA)["gate"], 7)
            with self.assertRaisesRegex(RuntimeError, "candidate"):
                runner.current_studio_gate("2"*40)
            conn.execute("UPDATE milestones SET gate_commands_json=?", (json.dumps(["first", COMMAND]),))
            with self.assertRaisesRegex(RuntimeError, "registration"):
                runner.current_studio_gate(SHA)
            conn.execute("UPDATE milestones SET gate_commands_json=?", (json.dumps(["first", STUDIO_MILESTONE]),))
            conn.execute("INSERT INTO events VALUES (8,'run','M1',NULL,'gate_receipt',?)", (json.dumps(gate),))
            with self.assertRaisesRegex(RuntimeError, "closed"):
                runner.current_studio_gate(SHA)


class TargetedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(STUDIO_GATE, None)
        os.environ.pop("_VIBEBATON_REGRESSION_GATE", None)
        self.snap = SimpleNamespace(sha=SHA, tree="a"*40, env={"GIT_INDEX_FILE": "isolated"})
        self.enterContext(patch.object(runner, "full_run_slot", side_effect=AssertionError))
        self.stub = SimpleNamespace(snapshot=lambda root, sealed=False: nullcontext(self.snap),
                                    single_flight=lambda root, identity, run: run())
        self.enterContext(patch.dict(sys.modules, wsl_trial_snapshot=self.stub))
        self.preference = self.enterContext(patch.object(runner, "regression_settings", return_value={"enabled": True}))
        self.enterContext(patch.object(runner, "ref", return_value=SHA))
        self.enterContext(patch.object(runner, "regression_state_dir", return_value=self.root))
        self.enterContext(patch.object(runner, "sys", platform="win32", executable=sys.executable))
        Path("tests").mkdir()
        Path("tests", NAME).touch()

    def test_device_preference_is_fixed_before_snapshot(self):
        self.preference.return_value = {"enabled": False}
        with patch.object(self.stub, "snapshot", side_effect=RuntimeError("snapshot started")), \
                self.assertRaisesRegex(RuntimeError, "snapshot started"):
            targeted.parallel(self.root, parallel.parse_options([NAME]))
        self.preference.assert_called_once()

    def test_named_invocation_cannot_use_a_full_or_different_studio_ticket(self):
        os.environ["_VIBEBATON_REGRESSION_GATE"] = "reserved"
        options = parallel.parse_options(["--root", str(self.root), NAME])
        for modules in ([], ["test_other.py"]):
            os.environ[STUDIO_GATE] = json.dumps(dict(modules=modules))
            with self.assertRaisesRegex(RuntimeError, "module selection"):
                runner.studio(options)

    def test_studio_disabled_still_requires_fresh_targeted_proof(self):
        ticket = "f"*32
        context = dict(sha=SHA, ticket=ticket, modules=[NAME], enabled=False)
        active = dict(mode="targeted", ticket=ticket, gate=8, candidate=SHA,
                      command=COMMAND + " -j2 --no-retry " + NAME)
        os.environ[STUDIO_GATE] = json.dumps(context)
        self.enterContext(patch.object(runner, "repository", return_value=self.root))
        self.enterContext(patch.object(runner, "current_studio_gate", return_value=active))
        self.enterContext(patch.object(runner, "git", return_value=b""))
        self.enterContext(patch.object(runner, "check_platforms", side_effect=AssertionError))
        with self.assertRaisesRegex(RuntimeError, "registration"):
            targeted.parallel(self.root, parallel.parse_options([NAME]), context=dict(context, enabled=True))

        def native(args, *, locked_wait, evidence):
            opts = parallel.parse_options(args)
            self.assertEqual((opts.modules, opts.j, opts.no_retry, opts.keep_going, locked_wait),
                             ([NAME], 2, True, False, 0))
            evidence["rows"], evidence["observations"] = passing_attempts([NAME], keep_going=False, no_retry=True)
            return 0

        with patch.object(parallel, "main", side_effect=native) as launch:
            self.assertEqual(runner.studio(), 0)
            with self.assertRaises(FileExistsError):
                runner.studio()
            launch.assert_called_once()
        self.preference.assert_not_called()
        out = self.root / "wsl-runs" / f"{SHA[:12]}-{ticket}"
        plan, report = (runner.load(out/f"{file}.json") for file in ("plan", "report"))
        self.assertEqual((plan["gate"], report["event"], report["tests"]), (active, 8, 1))
        for data in (plan, report):
            self.assertEqual((data["selection"], data["backend"]), ("targeted", "windows-disabled"))
            self.assertTrue(data["fallback_reason"])

    def test_dirty_large_group_uses_bounded_modules_and_one_metrics_summary(self):
        names = [f"test_{i:02}.py" for i in range(15)]
        for name in names:
            Path("tests", name).touch()
        self.enterContext(patch.object(runner, "ref", return_value="b"*40))
        self.enterContext(patch.object(runner, "backend_policy", return_value=("wsl2", None)))

        def guest(cmd, *, env):
            self.assertIs(env, self.snap.env)
            self.assertIn("--no-retry", cmd)
            start = cmd.index("modules")
            self.assertEqual(cmd[start+1], SHA)
            out = Path(cmd[start+3])
            out.mkdir()
            batch = [n+".py" for n in cmd[cmd.index("--modules")+1:]]
            self.assertTrue(1 <= len(batch) <= 14)
            rows, observed = passing_attempts(batch, jobs=3, heavy_jobs=1, keep_going=True, no_retry=True)
            runner.write(out/"results.json", dict(candidate=SHA, source_tree=self.snap.tree, mode="modules",
                         modules=cmd[cmd.index("--modules")+1:],
                         clean=True, removed=True, gate=None, baseline_blob=None,
                         runs=[dict(rc=0, remaining=0, lingering=0)]))
            runner.write(out/"measurements.json", rows)
            runner.write(out/"observations.json", observed)
            (out/"run-0.log").touch()
            return 0

        opts = parallel.parse_options(["-j3", "--heavy-jobs=1", "--no-retry", "--keep-going",
                                       "--metrics-dir=metrics", *names, names[0]])
        with patch.object(runner.subprocess, "call", side_effect=guest) as launch:
            self.assertEqual(targeted.parallel(self.root, opts), 0)
            self.assertEqual(launch.call_count, 2)
        metrics, = Path("metrics").glob("*.jsonl")
        rows = list(map(json.loads, metrics.read_bytes().splitlines()))
        self.assertEqual((rows[0]["modules"], rows[-1]["tests"]), (15, 15))
        self.assertCountEqual([r["module"] for r in rows[1:-1]], names)
        with patch.object(runner, "run_linux", side_effect=RuntimeError("guest failed")), \
                patch.object(runner, "native_report", side_effect=AssertionError), \
                self.assertRaisesRegex(RuntimeError, "guest failed"):
            targeted.parallel(self.root, opts)


class IndependentRegressionTests(unittest.TestCase):
    def test_standalone_cannot_consume_a_gate_or_accept_its_arguments(self):
        with patch.dict(os.environ, {"_VIBEBATON_REGRESSION_GATE": "reserved"}):
            with self.assertRaisesRegex(RuntimeError, "reserved gate"):
                runner.main(["--standalone"])
        with redirect_stderr(StringIO()):
            for args in (["--standalone", "stage", "out", SHA, COMMAND],
                         ["--standalone", "--diagnostic"], ["--standalone", "--modules", "test_x"],
                         ["stage", "out", SHA, COMMAND, "--standalone"]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as raised:
                    runner.main(args)
                self.assertEqual(raised.exception.code, 2)
        with self.assertRaisesRegex(RuntimeError, "Independent results"):
            runner.execute(SHA, None, stage=Path("missing"))
        with self.assertRaisesRegex(RuntimeError, "Independent results"):
            runner.execute(SHA, None, active={"command": COMMAND})

    def test_dirty_default_and_git_overrides_are_rejected(self):
        with patch.object(independent, "git", return_value=b" M file"):
            with self.assertRaisesRegex(RuntimeError, "Uncommitted"):
                independent.revision(Path.cwd(), None)
        with patch.dict(os.environ, {"GIT_WORK_TREE": "another"}):
            with self.assertRaisesRegex(RuntimeError, "checkout overrides"):
                independent.repository(Path.cwd())
        with self.assertRaises(ValueError):
            independent.revision(Path.cwd(), "--all")

    def test_live_review_changes_cannot_be_replaced_by_a_standalone_run(self):
        with patch.object(runner, "ref", return_value=SHA), patch.object(runner, "git", return_value=b""), \
                patch.object(runner, "current_review", return_value={"gate": 99}):
            with self.assertRaisesRegex(RuntimeError, "Gate changed"):
                runner.check_candidate(SHA, Path("stage"), {"gate": 98})

    def test_milestone_requires_the_checkout_and_the_exact_registered_command(self):
        with tempfile.TemporaryDirectory() as empty, chdir(empty), self.assertRaisesRegex(RuntimeError, "milestone"):
            runner.main(["--milestone"])
        with patch.object(runner, "ref", return_value=SHA), \
                patch.object(runner, "current_review", return_value={"command": COMMAND}), \
                self.assertRaisesRegex(RuntimeError, "Wrong command"):
            runner.milestone(Path("stage"), Path("out"), SHA, MILESTONE)
        validate_group(MILESTONE, ["test_example"])
        with self.assertRaises(ValueError):
            validate_group(MILESTONE.replace("--milestone", "--standalone"), ["test_example"])

    def test_bootstrap_explicit_groups_and_diagnostics_keep_their_registered_backend(self):
        for command, diagnostic in ((COMMAND + " test_example", False), (COMMAND, True)):
            active = dict(command=command, index=0, gate=2)
            with patch.object(runner, "ref", return_value=SHA), \
                    patch.object(runner, "current_review", return_value=active), \
                    patch.object(runner, "full_run_slot", return_value=nullcontext(0)), \
                    patch.object(runner, "dispatch") as route, patch.object(runner, "execute") as execute:
                runner.milestone(Path("stage"), Path("out"), SHA, command, diagnostic)
                route.assert_not_called()
                execute.assert_called_once_with(SHA, Path("out/0-2"), stage=Path("stage"),
                                                active=active, diagnostic=diagnostic)

    def test_checkout_report_and_cleanup_on_success_and_error(self):
        # Exercise real Git, lock, branch selection and dependency links. No nested suite.
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = base / "project copy"
        modules = repo / "web/node_modules"
        for folder in (modules, repo / "scripts", repo / "tests"):
            folder.mkdir(parents=True)
        (repo / ".gitignore").write_text("web/node_modules\n", encoding="utf8")
        (repo / "web/package.json").write_text("{}", encoding="utf8")
        (modules / "keep").write_text("original", encoding="utf8")
        for name in ("scripts/run_tests_parallel.py", "scripts/regression_metrics.py",
                     "tests/test_web_fullstack.py", "tests/test_dual.py"):
            (repo / name).touch()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo).decode().strip()

        git("init", "-q", "-b", "main")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        git("branch", "chore/example")
        (repo / "tests/test_dual.py").write_text("local edit", encoding="utf8")
        original = git("worktree", "list", "--porcelain")
        dest = base / "evidence"
        args = ["--standalone", "--repo", str(repo), "--ref", "chore/example", "--output-dir", str(dest)]

        def side(out):
            out.mkdir()
            for name in ("measurements.json", "observations.json", "run-0.log"):
                (out / name).write_text("[]", encoding="utf8")

        def linux(candidate, stage, out, names, diagnostic, active, options):
            self.assertEqual((candidate, stage, names, diagnostic, active),
                             (sha, None, {"test_dual.py"}, False, None))
            self.assertNotEqual(Path.cwd(), repo)
            self.assertEqual(Path("tests/test_dual.py").read_bytes(), b"")
            self.assertEqual(Path("web/node_modules").resolve(), modules)
            side(out)
            (out / "results.json").write_text("{}", encoding="utf8")
            return {"test_dual.py": {"gap": ["skip", "Windows only"]}}, {"exit_code": 0}

        def native(candidate, out, names, options):
            self.assertEqual((candidate, names), (sha, {"test_dual.py", "test_web_fullstack.py"}))
            side(out)
            return {n: {"gap": ["ok"]} for n in names}, {"exit_code": 0}

        self.enterContext(patch.object(runner, "current_review", side_effect=AssertionError("read live gate")))
        self.enterContext(patch.object(runner, "select_backend", return_value="wsl2"))
        self.enterContext(redirect_stdout(StringIO()))
        before = Path.cwd()
        with patch.object(runner, "run_linux", side_effect=linux), patch.object(runner, "run_native", side_effect=native):
            self.assertEqual(runner.main(args), 0)
        folder, = dest.iterdir()
        data = runner.load(folder / "report.json")
        self.assertEqual((data["mode"], data["event"], data["candidate"], data["source_ref"], data["totals"]),
                         ("standalone", None, sha, "chore/example", {"passed": 2}))
        self.assertIsNone(runner.load(folder / "plan.json")["gate"])
        with patch.object(runner, "run_linux", side_effect=RuntimeError("guest unavailable")):
            with self.assertRaisesRegex(RuntimeError, "guest unavailable"):
                runner.main(args)
        self.assertEqual(len(list(dest.glob("*/report.json"))), 1)
        self.assertEqual(git("worktree", "list", "--porcelain"), original)
        self.assertEqual(Path.cwd(), before)
        self.assertEqual((repo / "tests/test_dual.py").read_text(encoding="utf8"), "local edit")
        self.assertEqual((modules / "keep").read_text(encoding="utf8"), "original")


class PlatformPlanTests(unittest.TestCase):
    def test_exact_plan(self):
        native = {"test_desktop_app.py", "test_win32_no_window.py", "test_web_fullstack.py",
                  "test_repair_distribution.py"}
        self.assertEqual(set(NATIVE), native)
        inventory = native | {NAME, "test_new.py"}
        self.assertEqual(selection(COMMAND, inventory), (inventory, {NAME, "test_new.py"}, native))
        self.assertEqual(selection(COMMAND, inventory, True), (inventory, inventory, native))
        self.assertEqual(selection(COMMAND + " test_new test_web_fullstack", inventory),
                         ({"test_new.py", "test_web_fullstack.py"}, {"test_new.py"}, {"test_web_fullstack.py"}))

    def test_invalid_command_or_names(self):
        for suffix in (" test_unknown", " test_x test_x", "  test_x", " test_x && dir", " --help"):
            with self.subTest(suffix=suffix), self.assertRaises(RuntimeError):
                selection(COMMAND + suffix, {"test_x.py"})

    def test_scoped_group(self):
        validate_group(COMMAND + " test_x test_y", ["test_x"])
        validate_group(COMMAND, ["test_y"])
        for command, group in [(COMMAND, []), (COMMAND, ["test_a", "test_a"]),
                               (COMMAND + " test_y", ["test_x"]), ("npm test", ["test_y"])]:
            with self.assertRaises(ValueError):
                validate_group(command, group)
        with self.assertRaises(RuntimeError):
            run_native(SHA, None, set())

    def test_run_native_reports_log_tail_when_metrics_missing(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "win"

            class _FakeProc:
                stdout = [b"Traceback (most recent call last):\n", b"RuntimeError: boom\n"]

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def wait(self):
                    return 2

            with patch.object(runner.subprocess, "Popen", return_value=_FakeProc()), \
                    redirect_stdout(StringIO()):
                with self.assertRaisesRegex(RuntimeError, r"exited 2 with 0 metrics files[\s\S]*RuntimeError: boom"):
                    run_native(SHA, out, {NAME})

    def test_dual_report_schedules_all_conflict_resolver_modules_on_full_run(self):
        expected = {
            NAME,
            "test_conflict_resolver_gate.py",
            "test_conflict_resolver_merge.py",
            "test_conflict_resolver_merge_direct.py",
            "test_gates.py",
            "test_sandbox.py",
        }
        manifest = dict(mode="standalone", gate=None, candidate=SHA, source_ref="HEAD",
                        diagnostic=False, backend="wsl2", enabled=True, expected=sorted(expected), executor={})
        seen_native = []

        def fake_linux(run_dir):
            linux_dir = run_dir / "linux"
            linux_dir.mkdir()
            for name in ("measurements.json", "observations.json", "run-0.log"):
                (linux_dir / name).write_text("[]", encoding="utf-8")
            (linux_dir / "results.json").write_text("{}", encoding="utf-8")
            return {m: {"ok": ["ok"]} for m in expected}, {"exit_code": 0}

        def fake_native(sha, out, modules, options=None, **kwargs):
            seen_native.append(set(modules))
            out.mkdir()
            for name in ("measurements.json", "observations.json", "run-0.log"):
                (out / name).write_text("[]", encoding="utf-8")
            return {m: {"ok": ["ok"]} for m in modules}, {"exit_code": 0}

        with tempfile.TemporaryDirectory() as td, redirect_stdout(StringIO()), \
                patch.object(runner, "run_native", side_effect=fake_native):
            run_dir = Path(td) / "run"
            rc = runner.dual_report(run_dir, manifest, 0.0, None, expected, set(), True,
                                    lambda: None, lambda: fake_linux(run_dir))
            self.assertEqual(rc, 0)
            self.assertEqual(seen_native, [expected])
            plan = runner.load(run_dir / "native-plan.json")
            self.assertEqual(plan["supplemental"], sorted(expected))

    def test_one_platform_cannot_cancel_failure(self):
        for left, right in (("error", "ok"), ("ok", "fail"), ("xpass", "skip")):
            matrix = combine({NAME}, {NAME: {"x": [left]}}, {NAME: {"x": [right]}}, {NAME})
            self.assertEqual(matrix[NAME + "::x"]["result"], "failed")

    def test_skipped_requires_same_id_and_is_never_assumed_passed(self):
        skipped = {NAME: {"x": ["skip", "requires Windows"]}}
        for bad in ({}, {NAME: {}}, {NAME: {"other": ["ok"]}}):
            with self.assertRaises(RuntimeError):
                combine({NAME}, skipped, bad, {NAME})
        matrix = combine({NAME}, skipped, skipped, {NAME})
        self.assertEqual(matrix[NAME + "::x"]["result"], "skipped")
        self.assertEqual(combine({NAME}, skipped, {NAME: {"x": ["ok"]}}, {NAME})[NAME + "::x"]["result"],
                         "passed")

    def test_check_attempts_rejects_partial_stale_and_inconsistent_evidence(self):
        rows, data = passing_attempts([NAME], keep_going=True, no_retry=False)
        self.assertEqual(check_attempts({NAME}, SHA, rows, data, 0)[0], {NAME: {"x": ["ok"]}})
        for key, bad, index in (("commit", "5"*40, 1), ("pid", 2, 1), ("modules", 2, 0),
                                ("attempt", 2, 1), ("not_run", [NAME], 2), ("tests", 0, 2),
                                ("failed_ids", ["x"], 1), ("exit_code", 1, 2)):
            other = [r.copy() for r in rows]
            other[index][key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check_attempts({NAME}, SHA, other, data, 0)

    def test_live_gate_bound_to_candidate_review_command_and_open_event(self):
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td)
            (stage/"evidence").mkdir()
            (stage/"evidence/run-id.txt").write_text("run", encoding="utf-8")
            db = stage/"VibeBaton/.baton/state.sqlite"
            db.parent.mkdir(parents=True)
            gate = dict(scope="milestone", target_id="M7", log_key="log", command=COMMAND,
                        gate_index=0, candidate=SHA, revision=3)
            state = dict(phase="final", revision=3, candidate=SHA, last_reviewed=SHA, review_event=11,
                         reviewer="reviewer", review=dict(target_id="M7", reviewer="reviewer",
                                                         verdict="PASS", blocking_issues=[]))
            with gate_database(db, stage/"VibeBaton", "M7", 12, gate) as con:
                con.execute("INSERT INTO milestones VALUES ('run','M7',?)", [json.dumps([COMMAND])])
                con.execute("INSERT INTO bootstrap_runs VALUES ('run',?)", [json.dumps({"M7": state})])
                self.assertEqual(current_review(stage, SHA)["gate"], 12)
                with self.assertRaises(RuntimeError):
                    current_review(stage, "6"*40)
                for bad in (dict(phase="decide"), dict(revision=2), dict(review_event=13),
                            dict(review=dict(state["review"], verdict="MINOR_FIX")), dict(last_reviewed="old")):
                    con.execute("UPDATE bootstrap_runs SET states=?", [json.dumps({"M7": dict(state, **bad)})])
                    with self.assertRaises(RuntimeError):
                        current_review(stage, SHA)
                con.execute("UPDATE bootstrap_runs SET states=?", [json.dumps({"M7": state})])
                gate["command"] = MILESTONE
                con.execute("UPDATE milestones SET gate_commands_json=?", [json.dumps([MILESTONE])])
                con.execute("UPDATE events SET payload_json=?", [json.dumps(gate)])
                direct = db.parent / "worktrees/run/_ms_m7"
                direct.mkdir(parents=True)
                with chdir(direct), patch.object(runner, "ref", return_value=SHA), \
                        patch.object(runner, "full_run_slot", return_value=nullcontext(0.25)), \
                        patch.object(runner, "select_backend", return_value="wsl2") as route, \
                        patch.object(runner, "execute", return_value=0) as call:
                    self.assertEqual(runner.main(["--milestone"]), 0)
                    route.assert_called_once_with(None)
                    self.assertEqual(call.call_args.kwargs["active"]["command"], MILESTONE)
                    self.assertEqual(call.call_args.kwargs["active"]["gate"], 12)
                    self.assertEqual(call.call_args.args[1], stage.resolve() / "evidence/wsl-milestones/0-12")
                    route.return_value = "native"
                    with patch.object(runner, "git", return_value=b""), \
                            patch.object(runner, "inventory_for", return_value={"test_example.py"}), \
                            patch.object(parallel, "main", return_value=1) as native:
                        self.assertEqual(runner.main(["--milestone"]), 1)
                        self.assertEqual(native.call_args.kwargs["locked_wait"], 0.25)
                        call.assert_called_once()
                with self.assertRaisesRegex(RuntimeError, "Wrong milestone worktree"):
                    current_review(stage, SHA)
                con.execute("INSERT INTO events VALUES (13,'run','M7',NULL,'bootstrap_gate_finished',?)",
                            [json.dumps({"log_key": "log"})])
                with chdir(direct), self.assertRaisesRegex(RuntimeError, "open final gate"):
                    current_review(stage, SHA)


class NoWindowFlagTests(unittest.TestCase):
    def test_host_subprocesses_pass_create_no_window_on_windows_only(self):
        import wsl_trial

        expected = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.assertEqual(wsl_trial.NO_WINDOW, expected)
        self.assertEqual(parallel._NO_WINDOW, expected)

        with patch.object(wsl_trial.subprocess, "check_output", return_value=b"ok") as mocked_git:
            wsl_trial.git("status")
        for key, value in expected.items():
            self.assertEqual(mocked_git.call_args.kwargs.get(key), value)

        with patch.object(independent.subprocess, "run") as mocked_run:
            independent.check_platforms(True, ())
        for key, value in expected.items():
            self.assertEqual(mocked_run.call_args.kwargs.get(key), value)

    def test_wsl_trial_default_workers_match_linux_cap(self):
        import wsl_trial

        self.assertEqual(wsl_trial.MAX_WSL_JOBS, 24)
        self.assertEqual(wsl_trial.DEFAULT_WSL_JOBS, min(20, os.cpu_count() or 14))

    def test_explicit_worker_flags_do_not_leak_windows_defaults_to_wsl(self):
        with patch.object(parallel, "sys", platform="win32"):
            default_opts = parallel.parse_options([])
            self.assertFalse(default_opts.explicit_jobs)
            self.assertFalse(default_opts.explicit_heavy_jobs)
            self.assertEqual(runner.worker_flags(default_opts, explicit_only=True), [])
            self.assertEqual(runner.worker_flags(default_opts, explicit_only=False),
                             ["-j", str(default_opts.j), "--heavy-jobs", str(default_opts.heavy_jobs)])

            no_retry_opts = parallel.parse_options(["--no-retry"])
            self.assertEqual(runner.worker_flags(no_retry_opts, explicit_only=True), ["--no-retry"])

            jobs_only = parallel.parse_options(["-j16"])
            self.assertTrue(jobs_only.explicit_jobs)
            self.assertFalse(jobs_only.explicit_heavy_jobs)
            self.assertEqual(runner.worker_flags(jobs_only, explicit_only=True), ["-j", "16"])

            both_opts = parallel.parse_options(["-j16", "--heavy-jobs", "6"])
            self.assertTrue(both_opts.explicit_jobs)
            self.assertTrue(both_opts.explicit_heavy_jobs)
            self.assertEqual(runner.worker_flags(both_opts, explicit_only=True),
                             ["-j", "16", "--heavy-jobs", "6"])

    def test_wsl_trial_handles_broken_pipe_and_invalid_json_cleanly(self):
        import wsl_trial

        class _BrokenPipeStdin:
            def write(self, data):
                raise BrokenPipeError("guest exited early")

            def flush(self):
                raise BrokenPipeError("guest exited early")

            def close(self):
                raise BrokenPipeError("guest exited early")

        class _OkStdin:
            def write(self, data):
                return len(data)

            def flush(self):
                pass

            def close(self):
                pass

        for label, stdin_obj, stdout_lines, rc in (
            ("broken_pipe", _BrokenPipeStdin(), [], 1),
            ("invalid_json", _OkStdin(), [b"VB WSL2 [1/1] ok\n", b"not-valid-json\n"], 0),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                out = Path(td) / "out"

                class _FakeProc:
                    def __init__(self):
                        self.stdin = stdin_obj
                        self.stdout = stdout_lines

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                    def wait(self):
                        return rc

                argv = ["wsl_trial.py", "standalone", SHA, str(out), "--modules", "test_a"]
                with patch.object(sys, "argv", argv), \
                        patch.object(wsl_trial, "ref", return_value=SHA), \
                        patch.object(wsl_trial, "report_baseline", return_value=(None, None)), \
                        patch.object(wsl_trial, "git", return_value=b""), \
                        patch("vibebaton.regression_lock.inside_full_run", return_value=True), \
                        patch.object(wsl_trial.subprocess, "Popen", return_value=_FakeProc()), \
                        redirect_stdout(StringIO()):
                    with self.assertRaisesRegex(RuntimeError, r"WSL2 failed to return results\. See .*guest\.err"):
                        wsl_trial.main()

    def test_wsl_trial_guest_guards_all_killpg_calls_for_process_lookup_error(self):
        import ast

        guest_path = SCRIPTS / "wsl_trial_guest.py"
        tree = ast.parse(guest_path.read_text(encoding="utf-8"), filename=str(guest_path))
        killpg_nodes = []

        def walk(node, guarded=False):
            if isinstance(node, ast.Try):
                handles_lookup = any(
                    isinstance(h.type, ast.Name) and h.type.id == "ProcessLookupError"
                    or (isinstance(h.type, ast.Tuple) and any(
                        isinstance(elt, ast.Name) and elt.id == "ProcessLookupError" for elt in h.type.elts
                    ))
                    for h in node.handlers
                )
                for child in node.body:
                    walk(child, guarded or handles_lookup)
                for child in (*node.handlers, *node.orelse, *node.finalbody):
                    walk(child, guarded)
                return
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os" and node.func.attr == "killpg"):
                killpg_nodes.append((node.lineno, guarded))
            for child in ast.iter_child_nodes(node):
                walk(child, guarded)

        walk(tree)
        self.assertEqual(len(killpg_nodes), 3)
        self.assertTrue(all(guarded for _, guarded in killpg_nodes), killpg_nodes)

    def test_dual_report_overlaps_static_windows_with_wsl_and_merges_dynamic_batch(self):
        import threading

        expected = {"test_desktop_app.py", NAME, "test_dynamic_skip.py", "test_linux_only.py"}
        wsl = {NAME, "test_dynamic_skip.py", "test_linux_only.py"}
        native = {"test_desktop_app.py"}
        manifest = dict(mode="standalone", gate=None, candidate=SHA, source_ref="HEAD",
                        diagnostic=False, backend="wsl2", enabled=True, expected=sorted(expected), executor={})
        overlap_started = threading.Event()
        linux_entered = threading.Event()
        seen_calls = []

        def fake_linux(run_dir):
            linux_entered.set()
            self.assertTrue(overlap_started.wait(timeout=5), "static Windows batch did not overlap with WSL2")
            linux_dir = run_dir / "linux"
            linux_dir.mkdir()
            rows, obs = passing_attempts(sorted(wsl), keep_going=True, no_retry=False)
            runner.write(linux_dir / "measurements.json", rows)
            runner.write(linux_dir / "observations.json", obs)
            (linux_dir / "run-0.log").write_text("wsl log\n", encoding="utf-8")
            (linux_dir / "results.json").write_text("{}", encoding="utf-8")
            return {
                NAME: {"x": ["ok"]},
                "test_dynamic_skip.py": {"x": ["skip", "Windows only"]},
                "test_linux_only.py": {"x": ["ok"]},
            }, rows[-1]

        def fake_native(sha, out, modules, options=None, **kwargs):
            seen_calls.append((set(modules), options.j if options else None, options.heavy_jobs if options else None))
            if set(modules) == {"test_desktop_app.py", NAME}:
                overlap_started.set()
                self.assertTrue(linux_entered.wait(timeout=5), "WSL2 did not overlap with static Windows batch")
            out.mkdir()
            rows, obs = passing_attempts(sorted(modules), keep_going=True, no_retry=False)
            runner.write(out / "measurements.json", rows)
            runner.write(out / "observations.json", obs)
            (out / "run-0.log").write_text(f"win {sorted(modules)}\n", encoding="utf-8")
            return {m: {"x": ["ok"]} for m in modules}, rows[-1]

        with tempfile.TemporaryDirectory() as td, redirect_stdout(StringIO()), \
                patch.object(runner, "run_native", side_effect=fake_native):
            run_dir = Path(td) / "run"
            rc = runner.dual_report(run_dir, manifest, 0.0, None, wsl, native, True,
                                    lambda: None, lambda: fake_linux(run_dir))
            self.assertEqual(rc, 0)
            self.assertEqual(seen_calls, [
                ({"test_desktop_app.py", NAME}, 5, 2),
                ({"test_dynamic_skip.py"}, None, None),
            ])
            report = runner.load(run_dir / "report.json")
            self.assertEqual(report["exit_code"], 0)
            self.assertEqual(report["windows_modules"], 3)
            self.assertEqual(report["totals"], {"passed": 4})
            merged_rows = runner.load(run_dir / "windows" / "measurements.json")
            merged_obs = runner.load(run_dir / "windows" / "observations.json")
            self.assertEqual(merged_rows[0]["modules"], 3)
            self.assertEqual(merged_rows[-1], report["subsystems"]["windows"])
            self.assertEqual(len(merged_obs), 3)
            self.assertIn("windows/batch-0/measurements.json", report["hashes"])
            self.assertIn("windows/batch-1/measurements.json", report["hashes"])
            log_text = (run_dir / "windows" / "run-0.log").read_text(encoding="utf-8")
            self.assertIn("test_desktop_app.py", log_text)
            self.assertIn("test_dynamic_skip.py", log_text)

    def test_overlap_windows_options_respects_smaller_explicit_limits(self):
        opts = parallel.parse_options(["-j2", "--heavy-jobs", "1", "--no-retry"])
        capped = runner._overlap_windows_options(opts)
        self.assertEqual((capped.j, capped.heavy_jobs, capped.no_retry), (2, 1, True))
        large = parallel.parse_options(["-j16", "--heavy-jobs", "8"])
        capped_large = runner._overlap_windows_options(large)
        self.assertEqual((capped_large.j, capped_large.heavy_jobs, capped_large.no_retry), (5, 2, False))

    def test_run_native_kills_child_on_base_exception(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "native"

        class _InterruptStream:
            def __iter__(self):
                return self

            def __next__(self):
                raise KeyboardInterrupt()

        class _InterruptPopen:
            def __init__(self, *_args, **_kwargs):
                self.stdout = _InterruptStream()
                self.killed = False
                self.waited = 0

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def kill(self):
                self.killed = True

            def wait(self):
                self.waited += 1
                return -9

        fake = _InterruptPopen()
        with (
            patch.object(runner.subprocess, "Popen", return_value=fake),
            self.assertRaises(KeyboardInterrupt),
        ):
            run_native(SHA, out, {"test_a.py"})
        self.assertTrue(fake.killed)
        self.assertGreaterEqual(fake.waited, 1)

    def test_wsl_executable_resolves_system32_on_windows(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            import wsl_trial
            import wsl_trial_discovery

        fake_sysroot = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wsl_exe = fake_sysroot / "System32" / "wsl.exe"
        wsl_exe.parent.mkdir(parents=True)
        wsl_exe.write_bytes(b"")

        with (
            patch.object(wsl_trial.sys, "platform", "win32"),
            patch.dict(os.environ, {"SystemRoot": str(fake_sysroot)}),
        ):
            self.assertEqual(wsl_trial.wsl_executable(), str(wsl_exe))
            with patch.object(independent.subprocess, "run") as run_mock:
                independent.check_platforms(True, set())
            self.assertEqual(run_mock.call_args.args[0][0], str(wsl_exe))
            with patch.object(
                wsl_trial_discovery.subprocess, "run", return_value=SimpleNamespace(returncode=0)
            ) as disc_mock:
                self.assertTrue(wsl_trial_discovery._wsl_pytest_available())
            self.assertEqual(disc_mock.call_args.args[0][0], str(wsl_exe))

        wsl_exe.unlink()
        with (
            patch.object(wsl_trial.sys, "platform", "win32"),
            patch.dict(os.environ, {"SystemRoot": str(fake_sysroot)}),
        ):
            self.assertEqual(wsl_trial.wsl_executable(), "wsl.exe")


