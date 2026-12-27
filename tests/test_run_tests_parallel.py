"""scripts/run_tests_parallel.py: summary lines, exit code, rechecks of failed modules and the early stop."""

from __future__ import annotations

import io
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton.regression_lock import full_run_slot, regression_state_dir

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_tests_parallel.py"

PASS = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
SKIP = "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('x')\n    def test_s(self): pass\n    def test_a(self): pass\n"
FAIL = "import unittest\nclass T(unittest.TestCase):\n    def test_f(self): self.fail('boom')\n"
# Fails the first time it runs in this tree, passes afterwards.
FLAKY = (
    "import unittest\nfrom pathlib import Path\n"
    "MARK = Path(__file__).with_name('flaky.mark')\n"
    "class T(unittest.TestCase):\n"
    "    def test_once(self):\n"
    "        if not MARK.exists():\n"
    "            MARK.touch()\n"
    "            self.fail('first run')\n"
)
# Fails its first two runs in this tree: in the pool and on the recheck that follows at once.
FAILS_TWICE = (
    "import unittest\nfrom pathlib import Path\n"
    "RUNS = Path(__file__).with_name('twice.runs')\n"
    "class T(unittest.TestCase):\n"
    "    def test_third_time(self):\n"
    "        runs = len(RUNS.read_text()) if RUNS.exists() else 0\n"
    "        RUNS.write_text('x' * (runs + 1))\n"
    "        if runs < 2:\n"
    "            self.fail(f'run {runs + 1}')\n"
)
# Leaves a file behind when it runs.
RECORD = (
    "import unittest\nfrom pathlib import Path\n"
    "class T(unittest.TestCase):\n"
    "    def test_a(self):\n"
    "        Path(__file__).with_name('later.ran').touch()\n"
)
# The script starts the largest files first.
PADDING = "#" + "x" * 2000 + "\n"


def module_tree(test, modules, *, scripts=None):
    root = Path(test.enterContext(tempfile.TemporaryDirectory())).resolve()
    (root / "tests").mkdir()
    for name, source in modules.items():
        (root / "tests" / f"{name}.py").write_text(source, encoding="utf-8")
    if scripts is not None:
        (root / "scripts").mkdir()
        for name in (SCRIPT.name, "run_wsl_regression.py", "wsl_trial_studio.py"):
            (root / "scripts" / name).write_text(scripts, encoding="utf-8")
    return root


class RunTestsParallelTests(unittest.TestCase):
    def test_modules_do_not_inherit_host_opencode_credentials(self):
        source = (
            "import os, unittest\nfrom pathlib import Path\n"
            "class T(unittest.TestCase):\n"
            "    def test_home(self):\n"
            "        self.assertNotIn('OPENCODE_API_KEY', os.environ)\n"
            "        self.assertFalse((Path.home() / '.vibebaton' / 'credentials.json').exists())\n"
        )
        with tempfile.TemporaryDirectory() as home:
            credentials = Path(home) / ".vibebaton" / "credentials.json"
            credentials.parent.mkdir()
            credentials.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, HOME=home, USERPROFILE=home, OPENCODE_API_KEY="fixture"):
                result = self.run_script({"test_home": source})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(credentials.exists())

    def run_script(self, modules: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        root = module_tree(self, modules)
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), "-j", "2", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )

    def test_only_a_complete_list_enters_the_coordinator(self):
        root = module_tree(self, {"test_one": PASS, "test_two": SKIP}, scripts="")
        (root / ".git").mkdir()
        with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]), patch("sys.stderr"), \
                patch("run_wsl_regression.automatic", return_value=7) as auto:
            import run_tests_parallel as runner
            base = ["--root", str(root)]
            all_names = [*base, "tests/test_two.py", "test_one", "test_one"]
            with patch.object(runner, "run_suite", return_value=0):
                self.assertEqual(runner.main([*base, "test_one"]), 0)
                self.assertEqual(runner.main(all_names, locked_wait=0), 0)
                with self.assertRaises(SystemExit):
                    runner.main([*all_names, "test_missing"])
                (root / "tests/test_two.py").unlink()
                self.assertEqual(runner.main([*base, "test_one"]), 0)
                (root / "tests/test_two.py").touch()
                auto.assert_not_called()
            for platform in ("linux", "win32"):
                with patch.object(runner, "sys", platform=platform):
                    self.assertEqual(runner.main(base), 7)
                    self.assertEqual(runner.main(all_names), 7)
                    self.assertEqual(auto.call_args.args[1].modules, [])

    def test_native_receipt_keeps_cases_separate_from_metrics(self):
        root = module_tree(self, {"test_fail": FAIL, "test_skip": SKIP})
        evidence = {}
        with patch.object(sys, "path", sys.path.copy()), patch("sys.stdout"):
            run = runpy.run_path(str(SCRIPT))["main"]
            args = ["--root", str(root), "--metrics-dir", str(root), "--keep-going", "--no-retry"]
            self.assertEqual(run(args, locked_wait=1.5, evidence=evidence), 1)
        rows = next(root.glob("*.jsonl")).read_text(encoding="utf8").splitlines()
        self.assertEqual(evidence["rows"], list(map(json.loads, rows)))
        self.assertEqual(evidence["rows"][0]["queue_seconds"], 1.5)
        self.assertNotIn("cases", evidence["rows"][1])
        self.assertCountEqual([case for obs in evidence["observations"] for case in obs["cases"]],
                              [["test_fail.T.test_f", "fail"], ["test_skip.T.test_a", "ok"],
                               ["test_skip.T.test_s", "skip", "x"]])

    def test_empty_suite_cannot_pass_a_gate(self) -> None:
        result = self.run_script({})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No test_*.py modules found", result.stderr)

    def test_progress_numbers_follow_results_even_when_the_second_job_finishes_first(self) -> None:
        root = module_tree(self, {"test_first": PASS + PADDING, "test_second": PASS})
        with patch.object(sys, "path", sys.path.copy()):
            main = runpy.run_path(str(SCRIPT))["main"]

        # Present the newest submission first, independently of machine speed.
        def newest(active, *, return_when):
            return [next(reversed(active))], ()

        with patch.dict(main.__globals__, wait=newest), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(["--root", str(root), "-j", "2"]), 0)
        rows = re.findall(r"(?m)^\[\s*(\d+/\d+)] ok\s+(\S+)", out.getvalue())
        self.assertEqual(rows, [("1/2", "test_second.py"), ("2/2", "test_first.py")])

    def test_all_passing_prints_unittest_style_totals(self) -> None:
        result = self.run_script({"test_one": PASS, "test_two": SKIP})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertRegex(result.stdout, r"(?m)^Ran 4 tests in [\d.]+s$")
        self.assertRegex(result.stdout, r"(?m)^OK \(skipped=1\)$")

    def test_a_module_that_fails_again_alone_fails_the_run(self) -> None:
        result = self.run_script({"test_one": PASS, "test_bad": FAIL})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_bad.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1\)$")
        self.assertIn("boom", result.stdout)

    def test_a_module_that_passes_on_its_solo_retry_is_reported_as_flaky(self) -> None:
        result = self.run_script({"test_one": PASS, "test_flaky": FLAKY})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("FLAKY: test_flaky.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^OK \(flaky=1\)$")
        self.assertRegex(result.stdout, r"(?m)^Ran 3 tests in [\d.]+s$")

    def test_no_retry_keeps_the_first_failure(self) -> None:
        result = self.run_script({"test_flaky": FLAKY}, "--no-retry")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_flaky.py", result.stdout)

    def test_a_confirmed_failure_stops_modules_that_have_not_started(self) -> None:
        # One job at a time, largest file first: the failing module runs before the other one starts.
        result = self.run_script({"test_first": FAIL + PADDING, "test_later": RECORD}, "-j", "1")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_first.py", result.stdout)
        self.assertIn("NOT RUN: test_later.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1, not_run=1\)$")
        self.assertFalse(self.ran_marker(result).exists(), result.stdout)

    def test_keep_going_runs_every_module_after_a_failure(self) -> None:
        result = self.run_script({"test_first": FAIL + PADDING, "test_later": RECORD}, "-j", "1", "--keep-going")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1\)$")
        self.assertTrue(self.ran_marker(result).exists(), result.stdout)

    def test_a_module_that_only_passes_alone_is_flaky_and_the_rest_still_runs(self) -> None:
        result = self.run_script({"test_first": FAILS_TWICE + PADDING, "test_later": RECORD}, "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("FLAKY: test_first.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^OK \(flaky=1\)$")
        self.assertTrue(self.ran_marker(result).exists(), result.stdout)

    def measured(self, modules, *args):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result = self.run_script(modules, "--metrics-dir", str(directory), *args)
        files = list(directory.glob("*.jsonl"))
        self.assertEqual(len(files), 1, result.stderr)
        rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["event"], "start")
        self.assertEqual(rows[-1]["event"], "summary", result.stderr)
        self.assertEqual(rows[-1]["exit_code"], result.returncode)
        self.assertEqual({row["run_id"] for row in rows}, {files[0].stem})
        return result, rows[1:-1], rows[-1]

    def test_empty_module_and_no_retry_keep_going_still_fail(self) -> None:
        result, attempts, summary = self.measured(
            {"test_empty": "# empty\n", "test_fails": FAIL, "test_other": SKIP},
            "--no-retry", "--keep-going",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(summary["failed"], ["test_empty.py", "test_fails.py"])
        self.assertEqual(summary["tests"], 3)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["not_run"], [])
        self.assertEqual([a["attempt"] for a in attempts], [1, 1, 1])
        self.assertIsNotNone(summary["confirmed_failure_seconds"])

    def test_metrics_keep_attempts_but_do_not_record_private_arguments_or_output(self) -> None:
        source = """import unittest, subprocess
class T(unittest.TestCase):
    def test_fail(self):
        subprocess.run(["git", "-c", "probe.secret=PRIVATE_ARG", "version"], check=True)
        with self.subTest(token="PRIVATE_DATA"):
            self.fail("PRIVATE_OUTPUT")
"""
        with patch.dict(os.environ, {"PRIVATE_ENV": "PRIVATE_VALUE"}):
            result, attempts, summary = self.measured({"test_gates": source}, "--keep-going")
        self.assertEqual(result.returncode, 1)
        self.assertIn("PRIVATE_OUTPUT", result.stdout)
        self.assertNotIn("PRIVATE_", json.dumps([attempts, summary]))
        self.assertEqual([a["attempt"] for a in attempts], [1, 2, 3])
        self.assertEqual([a["serial"] for a in attempts], [False, True, True])
        for row in attempts:
            self.assertGreater(row["pid"], 0)
            self.assertEqual(row["exit_code"], 1)
            self.assertEqual(row["failed_ids"], ["test_gates.T.test_fail"])
            self.assertEqual(row["git"]["verbs"], {"version": 1})
            self.assertGreater(row["end_monotonic"], row["start_monotonic"])
            self.assertTrue(row["started_at"] and row["ended_at"])
        self.assertEqual(summary["git"]["count"], 3)
        self.assertEqual(summary["first_git"]["count"], 1)
        self.assertEqual(summary["git"]["p95_ms"], max(a["git"]["p95_ms"] for a in attempts))
        self.assertEqual(summary["tests"], 1)
        self.assertGreater(summary["confirmed_failure_seconds"], summary["first_failure_seconds"])

    def test_heavy_recheck_is_deferred_and_counts_once_on_recovery(self) -> None:
        result, attempts, summary = self.measured(
            {"test_gates": FAILS_TWICE + PADDING, "test_small": FLAKY}, "-j", "1", "--keep-going",
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual([(a["module"], a["attempt"]) for a in attempts], [
            ("test_gates.py", 1), ("test_small.py", 1), ("test_small.py", 2),
            ("test_gates.py", 2), ("test_gates.py", 3),
        ])
        self.assertEqual(summary["tests"], 2)
        self.assertEqual(summary["flaky"], ["test_gates.py", "test_small.py"])
        tags = re.findall(r"(?m)^\[\s*([^]]+)]\s+(?:ok|FAIL)\s", result.stdout)
        self.assertEqual(tags, ["1/2", "2/2", "recheck", "recheck", "solo"])
        self.assertIsNone(summary["confirmed_failure_seconds"])
        self.assertGreater(summary["serial_seconds"], 0)

    def test_heavy_limit_allows_light_module_to_run_while_heavy_slot_busy(self) -> None:
        wait_for_light = """import time, unittest
from pathlib import Path
class T(unittest.TestCase):
    def test_overlap(self):
        deadline = time.monotonic() + 15
        while not Path(__file__).with_name("later.ran").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.02)
"""
        result, attempts, _ = self.measured(
            {"test_gates": wait_for_light + PADDING, "test_lineage_e2e": PASS, "test_small": RECORD},
            "--heavy-jobs", "1", "--no-retry",
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        rows = {row["module"]: row for row in attempts}
        first = rows["test_gates.py"]
        self.assertLess(rows["test_small.py"]["start_monotonic"], first["end_monotonic"])
        self.assertGreaterEqual(rows["test_lineage_e2e.py"]["start_monotonic"], first["end_monotonic"])

    def test_history_uses_last_five_first_runs_and_targeted_runs_leave_it_untouched(self) -> None:
        result = self.run_script({"test_big": PASS + PADDING, "test_small": PASS}, "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        root = self.ran_marker(result).parents[1]
        history, = regression_state_dir(root).glob("history-*.json")
        runs = [{"test_big.py": n, "test_small.py": 5} for n in [99, 99, 99, 1, 1, 1]]
        history.write_text(json.dumps(runs), encoding="utf-8")
        full = subprocess.run(result.args, capture_output=True, text=True, timeout=60)
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertLess(full.stdout.index("test_small.py"), full.stdout.index("test_big.py"))
        before = history.read_bytes()
        self.assertEqual(json.loads(before)[:-1], runs[-4:])
        # Acquiring the same repository's full slot must not delay a targeted invocation.
        with full_run_slot(root, {}, lambda _: None):
            target = subprocess.run([*result.args, "test_big", "tests/test_big.py"],
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual(target.returncode, 0, target.stderr)
        self.assertIn("Ran 2 tests", target.stdout)
        self.assertEqual(history.read_bytes(), before)

    def test_timing_sensitive_cli_modules_use_heavy_slots_even_without_git_calls(self) -> None:
        result, attempts, summary = self.measured(
            {"test_assistant_chat_integration": PASS, "test_cli_usage_billing": FAIL, "test_light": PASS},
            "--keep-going", "--no-retry",
        )
        self.assertEqual({a["module"] for a in attempts if a["heavy"]},
                         {"test_assistant_chat_integration.py", "test_cli_usage_billing.py"})
        self.assertEqual(summary["git"]["count"], 0)
        self.assertEqual(summary["failed"], ["test_cli_usage_billing.py"])
        self.assertEqual(result.returncode, 1)

    def test_cold_git_modules_follow_measured_long_runs_but_precede_unmeasured_light_modules(self) -> None:
        modules = {
            "test_failure_actions": PASS, "test_node_models_engine": PASS,
            "test_commit_failure_patch": PASS + PADDING, "test_light": PASS + PADDING * 2,
            "test_measured": PASS,
        }
        result, attempts, _ = self.measured(modules, "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual([a["module"] for a in attempts[:3]], [
            "test_node_models_engine.py", "test_failure_actions.py", "test_commit_failure_patch.py",
        ])
        self.assertEqual([a["heavy"] for a in attempts], [True, True, True, False, False])
        root = self.ran_marker(result).parents[1]
        history, = regression_state_dir(root).glob("history-*.json")
        history.write_text('[{"test_measured.py": 900}]', encoding="utf-8")
        again = subprocess.run(result.args, capture_output=True, text=True, timeout=60)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertLess(again.stdout.index("test_measured.py"), again.stdout.index("test_node_models_engine.py"))

    def test_cold_priority_non_heavy_modules_precede_unprioritized_heavy_modules(self) -> None:
        modules = {
            "test_run_recovery": PASS, "test_limited_repairs": PASS,
            "test_commit_failure_patch": PASS + PADDING, "test_light": PASS + PADDING * 2,
        }
        result, attempts, _ = self.measured(modules, "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual([a["module"] for a in attempts], [
            "test_run_recovery.py", "test_limited_repairs.py",
            "test_commit_failure_patch.py", "test_light.py",
        ])
        self.assertEqual([a["heavy"] for a in attempts], [False, False, True, False])

    def test_git_history_uses_measured_first_runs_only_and_changes_heavy_recheck(self) -> None:
        first = self.run_script({"test_hot": PASS, "test_cold": PASS}, "-j", "1")
        root = self.ran_marker(first).parents[1]
        state = regression_state_dir(root)
        history, = state.glob("history-*.json")
        git_file = history.with_name("git-counts-" + history.name)
        self.assertFalse(git_file.exists())
        counts = [{"test_hot.py": n, "test_cold.py": 999 - n} for n in (0, 499, 499, 500, 501, 999)]
        git_file.write_text(json.dumps(counts), encoding="utf-8")
        self.assertEqual(subprocess.run(first.args, capture_output=True, timeout=60).returncode, 0)
        self.assertEqual(json.loads(git_file.read_bytes()), counts)
        # One Git call on the first attempt and none on recheck.
        hot = FLAKY.replace("MARK.touch()", "MARK.touch()\n            import subprocess\n"
                            "            subprocess.run(['git', 'version'], check=True)")
        (root / "tests" / "test_hot.py").write_text(hot, encoding="utf-8")
        measured = subprocess.run([*first.args, "--metrics-dir", str(root), "--keep-going"],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(measured.returncode, 0, measured.stdout)
        attempts = [json.loads(line) for line in next(root.glob("*.jsonl")).read_text().splitlines()[1:-1]]
        self.assertEqual({a["module"] for a in attempts if a["heavy"]}, {"test_hot.py"})
        self.assertEqual((attempts[-1]["module"], attempts[-1]["attempt"], attempts[-1]["serial"]),
                         ("test_hot.py", 2, True))
        self.assertEqual(json.loads(git_file.read_bytes()), counts[-4:] + [{"test_hot.py": 1, "test_cold.py": 0}])

    def test_full_runner_reports_queue_then_starts_after_slot_release(self) -> None:
        self.check_queued_run(add_failure=False)

    def test_full_runner_discovers_failure_added_while_queued(self) -> None:
        self.check_queued_run(add_failure=True)

    def check_queued_run(self, *, add_failure: bool) -> None:
        root = module_tree(self, {"test_light": RECORD})
        log = root / "runner.log"
        with log.open("wb") as stream, full_run_slot(root, {}, lambda _: None):
            child = subprocess.Popen(
                [sys.executable, str(SCRIPT), "--root", str(root), "--metrics-dir", str(root),
                 "--keep-going", "--no-retry"],
                stdout=stream, stderr=subprocess.STDOUT,
            )
            self.addCleanup(child.wait, 30)
            self.addCleanup(child.kill)
            deadline = time.monotonic() + 20
            while "queued" not in log.read_text(encoding="utf-8", errors="replace"):
                self.assertIsNone(child.poll(), log.read_bytes())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            self.assertFalse((root / "tests" / "later.ran").exists())
            if add_failure:
                (root / "tests" / "test_late.py").write_text(FAIL, encoding="utf-8")
        self.assertEqual(child.wait(timeout=30), int(add_failure), log.read_bytes())
        if add_failure:
            self.assertIn(b"FAILED: test_late.py", log.read_bytes())
        self.assertTrue((root / "tests" / "later.ran").exists())
        first = next(root.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[0]
        self.assertGreater(json.loads(first)["queue_seconds"], 0)

    def test_metrics_and_plain_discovery_ignore_spoofed_output_and_include_fixture_failures(self) -> None:
        modules = {
            "test_empty": "print('Ran 99 tests in 0.1s\\n\\nOK (skipped=77)')\n",
            "test_bad": SKIP + """
def tearDownModule():
    raise RuntimeError("PRIVATE_TEXT")

class Bad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("PRIVATE_TEXT")
    def test_unreached(self): pass

class Last(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        raise RuntimeError("PRIVATE_TEXT")
    def test_a(self):
        print("Ran 99 tests in 0.1s\\n\\nOK (skipped=77)")
""",
            "test_before": PASS + "def setUpModule(): raise RuntimeError('PRIVATE_TEXT')\n",
        }
        flags = ("--no-retry", "--keep-going")
        plain = self.run_script(modules, *flags)
        measured, attempts, summary = self.measured(modules, *flags)
        for result in (plain, measured):
            self.assertEqual(result.returncode, 1)
            self.assertIn("Ran 99 tests", result.stdout)
            self.assertRegex(result.stdout, r"Ran 3 tests in [\d.]+s\n\nFAILED \(modules=3, skipped=1\)")
        self.assertEqual(summary["tests"], 3)
        self.assertEqual(summary["skipped"], 1)
        self.assertNotIn("PRIVATE_TEXT", json.dumps(attempts))
        rows = {a["module"]: a for a in attempts}
        self.assertEqual(rows["test_empty.py"]["tests"], 0)
        self.assertEqual(rows["test_bad.py"]["failed_ids"], [
            "setUpClass (test_bad.Bad)", "tearDownClass (test_bad.Last)", "tearDownModule (test_bad)",
        ])
        self.assertEqual(rows["test_before.py"]["failed_ids"], ["setUpModule (test_before)"])

    def test_missing_child_result_cannot_pass_even_with_successful_looking_output(self) -> None:
        source = """import os
print("Ran 99 tests in 0.1s\\n\\nOK", flush=True)
os._exit(0)
"""
        result, attempts, summary = self.measured({"test_early_exit": source}, "--no-retry")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(summary["missing_metrics"], 1)
        self.assertEqual(summary["tests"], 0)
        self.assertEqual(attempts[0]["exit_code"], 0)
        self.assertGreater(attempts[0]["pid"], 0)
        self.assertFalse(attempts[0]["ok"])

    def test_launch_error_is_not_retried_or_counted_as_success(self) -> None:
        root = module_tree(self, {"test_ok": PASS})
        with patch.object(sys, "path", sys.path.copy()):
            run = runpy.run_path(str(SCRIPT))["main"]
        argv = [str(SCRIPT), "--root", str(root), "--metrics-dir", str(root), "test_ok"]
        with patch.object(sys, "argv", argv), patch("sys.stdout"), patch("sys.stderr"), \
                patch("subprocess.Popen", side_effect=FileNotFoundError("PRIVATE_PATH")) as popen:
            self.assertEqual(run(), 1)
            popen.assert_called_once()
        text = next(root.glob("*.jsonl")).read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE_PATH", text)
        _, attempt, summary = map(json.loads, text.splitlines())
        self.assertEqual(attempt["launch_error"], "FileNotFoundError")
        self.assertIsNone(attempt["exit_code"])
        self.assertEqual(summary["missing_metrics"], 1)
        self.assertEqual(summary["failed"], ["test_ok.py"])

    def test_invalid_concurrency_is_rejected(self) -> None:
        for flag in ("-j", "--heavy-jobs"):
            with self.subTest(flag=flag):
                result = self.run_script({"test_ok": PASS}, flag, "0")
                self.assertEqual(result.returncode, 2)
                self.assertIn("must be positive", result.stderr)

    def test_run_module_kills_child_on_base_exception(self) -> None:
        root = module_tree(self, {"test_ok": PASS})
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
            import run_tests_parallel as runner

        class _InterruptPopen:
            def __init__(self, *_args, **_kwargs):
                self.pid = 12345
                self.returncode = None
                self.killed = False
                self.waited = 0

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def communicate(self):
                raise KeyboardInterrupt()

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
            runner.run_module(root, root / "tests" / "test_ok.py", os.environ.copy(), scratch, False)
        self.assertTrue(fake.killed)
        self.assertGreaterEqual(fake.waited, 1)

    def ran_marker(self, result: subprocess.CompletedProcess[str]) -> Path:
        root = Path(result.args[result.args.index("--root") + 1])
        return root / "tests" / "later.ran"


if __name__ == "__main__":
    unittest.main()
