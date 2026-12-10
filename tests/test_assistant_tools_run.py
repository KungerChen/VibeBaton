"""Read-only run evidence tools for the Studio assistant (Phase 13 M2-T2)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_failure_diagnosis import VERIFY, FailedRun, FakeDiagnostician
from vibebaton import assistant_tools_run, gates
from vibebaton.assistant_tools import REGISTRY, ToolContext, ToolResult, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.diagnosis import failure_facts
from vibebaton.evidence import OUTPUT_TAIL_CHARS, receipt_payload
from vibebaton.schemas import RunStatus

TOOL_NAMES = {
    "get_run_state",
    "get_task_detail",
    "get_gate_log",
    "get_plan_lint",
    "get_failure_diagnosis",
}
PAGE_BYTES = 32 * 1024


class RunToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.run = FailedRun(self, exit_codes=())
        self.run.store.update_task(self.run.run_id, "T1", attempts=2)
        self.context = ToolContext(
            store=self.run.store,
            repo_root=self.run.repo,
            config=parse_config_dict({}),
            view={},
        )
        self.log_keys = ("task-T1-abc-1", "task-T1-abc-2")
        self.old_tail = "FAIL: legacy receipt recorded before live logging"
        self.tails = {
            self.log_keys[0]: "FAIL: test_keys (first retry output)",
            self.log_keys[1]: "FAIL: test_keys (second retry output)",
        }
        for attempt in (1, 2):
            self.run.store.log_event(
                self.run.run_id, "role_invoked", actor="critical_executor:gpt-6.2-sol@max",
                task_id="T1", milestone_id="M1", payload={"artifact_key": f"T1_exec_{attempt}"},
            )
            self.run.store.log_event(
                self.run.run_id, "role_completed", actor="critical_executor:gpt-6.2-sol@max",
                task_id="T1", milestone_id="M1", payload={
                    "role": "critical_executor", "provider": "codex_sub", "model": "gpt-6.2-sol@max",
                    "duration_sec": 1043.5, "status": "ok", "exit_code": 0, "cost_usd": 1.25,
                },
            )
        # A receipt from before live logs existed: no gate_started event names it.
        self.log_receipt(self.old_tail)
        for index, log_key in enumerate(self.log_keys, 1):
            self.log_started(log_key, index)
            self.log_receipt(self.tails[log_key])
        # The gate attributed the pinned test, so the diagnostic retry_with_scope action is valid.
        self.run.store.log_event(
            self.run.run_id, "mechanical_gate_caught", task_id="T1", milestone_id="M1",
            payload={"command": VERIFY, "out_of_scope_tests": ["tests/test_api.py"]},
        )
        self.gates = self.run.run_dir / "gates"
        self.gates.mkdir(parents=True, exist_ok=True)
        self.log_text = ("0123456789abcdef" * 5000)[:70_000]

    def log_started(self, log_key: str, index: int, total: int | None = None) -> None:
        self.run.store.log_event(
            self.run.run_id, "gate_started", task_id="T1", milestone_id="M1",
            payload={
                "scope": "task", "target_id": "T1", "index": index,
                "total": total if total is not None else len(self.log_keys),
                "command": VERIFY, "timeout_sec": 1800, "log_key": log_key,
            },
        )

    def log_receipt(self, output: str) -> None:
        self.run.store.log_event(
            self.run.run_id, "gate_receipt", task_id="T1", milestone_id="M1",
            payload=receipt_payload("task", "T1", {
                "command": VERIFY, "exit_code": 1, "stdout": "", "stderr": output, "duration_sec": 12.5,
            }),
        )

    def live_log_path(self, log_key: str) -> Path:
        return self.gates / f"{log_key}.log"

    def event_count(self) -> int:
        return len(self.run.store.get_events_after(0))

    def call_read_only(self, name: str, arguments: dict[str, object]) -> ToolResult:
        """Call one tool and prove it did not append an event to the run ledger."""
        before = self.event_count()
        result = call_tool(name, self.context, arguments)
        self.assertEqual(self.event_count(), before, f"{name} wrote events")
        return result

    def test_registry_registers_the_five_run_tools(self) -> None:
        self.assertLessEqual(TOOL_NAMES, set(REGISTRY))
        for name in TOOL_NAMES:
            with self.subTest(name=name):
                tool = REGISTRY[name]
                self.assertEqual(tool.name, name)
                self.assertEqual(tool.parameters["type"], "object")
                self.assertIs(tool.parameters["additionalProperties"], False)
                self.assertTrue(tool.description)
        self.assertEqual(REGISTRY["get_gate_log"].parameters["properties"]["offset"]["default"], 0)

    def test_get_run_state_reports_states_recent_events_and_limit_usage(self) -> None:
        for index in range(30):
            self.run.store.log_event(self.run.run_id, "telemetry", message=f"probe {index}")

        result = self.call_read_only("get_run_state", {"run_id": self.run.run_id})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["run"]["status"], "FAILED")
        self.assertEqual(result.data["run"]["summary"], "Milestone M1 failed.")
        [milestone] = result.data["milestones"]
        self.assertEqual(
            milestone,
            {"milestone_id": "M1", "title": "API", "status": "FAILED", "branch_name": self.run.branch},
        )
        [task] = result.data["tasks"]
        self.assertEqual(task, {
            "task_id": "T1", "milestone_id": "M1", "title": "Add the policies key",
            "status": "FAILED", "attempts": 2,
        })
        self.assertEqual(len(result.data["recent_events"]), 20)
        self.assertEqual(result.data["recent_events"][-1]["message"], "probe 29")
        self.assertEqual(result.data["recent_event_limit"], 20)
        self.assertEqual(result.data["limit_usage"]["usage"]["invocations"], 2)
        self.assertIsNone(result.data["limit_usage"]["limits"])

    def test_get_task_detail_reports_spec_receipts_and_gate_log_keys(self) -> None:
        result = self.call_read_only("get_task_detail", {"run_id": self.run.run_id, "task_id": "T1"})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["spec"], {"allowed_paths": ["src/api.py"], "verify_cmd": VERIFY})
        self.assertEqual(result.data["attempts"], 2)
        self.assertEqual(result.data["last_error"], "Mechanical verification gate FAILED")
        receipts = result.data["receipts"]
        self.assertEqual(
            [receipt["output_tail"] for receipt in receipts],
            [self.old_tail, self.tails[self.log_keys[0]], self.tails[self.log_keys[1]]],
        )
        # The legacy receipt has no start event; the retries use the key of their own attempt.
        self.assertEqual([receipt["log_key"] for receipt in receipts], [None, *self.log_keys])
        for receipt in receipts:
            self.assertEqual(receipt["command"], VERIFY)
            self.assertEqual(receipt["exit_code"], 1)
            self.assertEqual(receipt["duration_sec"], 12.5)
        self.assertIn(str(OUTPUT_TAIL_CHARS), result.data["output_tail_note"])

    def test_get_task_detail_notes_the_stored_tail_limit(self) -> None:
        self.log_receipt("x" * 5000)

        result = self.call_read_only("get_task_detail", {"run_id": self.run.run_id, "task_id": "T1"})

        [long_tail] = [r["output_tail"] for r in result.data["receipts"] if len(r["output_tail"]) > 100]
        self.assertEqual(len(long_tail), OUTPUT_TAIL_CHARS)
        self.assertIn("4000", result.data["output_tail_note"])

    def test_get_task_detail_pairs_a_retry_receipt_with_the_retry_log_key(self) -> None:
        interrupted = "task-T1-11111111-1"
        retried = "task-T1-22222222-1"
        retry_tail = "FAIL: test_keys (the retry recorded the only receipt)"
        self.log_started(interrupted, 1, total=1)
        # The first execution was interrupted before it recorded a receipt.
        self.log_started(retried, 1, total=1)
        self.log_receipt(retry_tail)

        detail = self.call_read_only("get_task_detail", {"run_id": self.run.run_id, "task_id": "T1"})

        last = detail.data["receipts"][-1]
        self.assertEqual(last["output_tail"], retry_tail)

        interrupted_log = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": interrupted,
        })
        self.assertTrue(interrupted_log.ok)
        self.assertEqual(interrupted_log.data["text"], "")
        self.assertFalse(interrupted_log.data["stored_tail_only"])
        self.assertTrue(interrupted_log.data["evidence_incomplete"])

        retried_log = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": last["log_key"],
        })
        self.assertTrue(retried_log.ok, retried_log.data)
        self.assertEqual(retried_log.data["log_key"], last["log_key"])
        self.assertEqual(retried_log.data["text"], retry_tail)
        self.assertTrue(retried_log.data["stored_tail_only"])

        raw_key_log = self.call_read_only("get_gate_log", {"run_id": self.run.run_id, "log_key": retried})
        self.assertEqual(raw_key_log, retried_log)

        other_run = self.run.store.create_run(self.run.repo, self.run.fixture.root / "rfc.md")
        for key in (last["log_key"], retried):
            foreign_log = self.call_read_only("get_gate_log", {"run_id": other_run, "log_key": key})
            self.assertFalse(foreign_log.ok)
            self.assertIn("recorded no gate log", foreign_log.data["reason"])

    def test_run_tools_leave_stale_executor_locks_for_normal_recovery(self) -> None:
        active_run = self.run.store.create_run(self.run.repo, self.run.fixture.root / "rfc.md")
        self.run.store.update_run_status(active_run, RunStatus.RUNNING)
        self.run.store.claim_run_execution(active_run)
        [before] = self.run.store.get_run_lineage_chain(active_run)

        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            for name, extra in (
                ("get_run_state", {}),
                ("get_task_detail", {"task_id": "T1"}),
                ("get_gate_log", {"log_key": self.log_keys[0]}),
                ("get_plan_lint", {}),
                ("get_failure_diagnosis", {}),
            ):
                with self.subTest(tool=name):
                    result = self.call_read_only(name, {"run_id": self.run.run_id, **extra})
                    self.assertTrue(result.ok, result.data)
                    self.assertEqual(self.run.store.get_run_lineage_chain(active_run), [before])

    def test_list_runs_puts_active_runs_first_with_their_routes_and_writes_nothing(self) -> None:
        done_run = self.run.store.create_run(self.run.repo, self.run.fixture.root / "rfc.md")
        self.run.store.update_run_status(done_run, RunStatus.COMPLETED)
        active_run = self.run.store.create_run(self.run.repo, self.run.fixture.root / "rfc.md")
        self.run.store.update_run_status(active_run, RunStatus.RUNNING)
        self.run.store.claim_run_execution(active_run)
        [before] = self.run.store.get_run_lineage_chain(active_run)

        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            result = self.call_read_only("list_runs", {})
        self.assertTrue(result.ok, result.data)
        runs = result.data["runs"]
        self.assertEqual(runs[0]["run_id"], active_run, "the running run comes first")
        self.assertEqual([run["active"] for run in runs], [True, False, False])
        by_id = {run["run_id"]: run for run in runs}
        self.assertEqual(by_id[active_run]["route"], f"#/run/{active_run}/build")
        self.assertEqual(by_id[done_run]["route"], f"#/run/{done_run}/signoff")
        self.assertEqual(by_id[self.run.run_id]["status"], "FAILED")
        self.assertEqual(by_id[self.run.run_id]["current_milestone"]["milestone_id"], "M1")
        self.assertEqual(self.run.store.get_run_lineage_chain(active_run), [before], "stale lock was reaped")
        self.assertFalse(call_tool("list_runs", self.context, {"limit": 3}).ok)

    def test_get_gate_log_pages_a_large_log_by_offset(self) -> None:
        self.live_log_path(self.log_keys[0]).write_text(self.log_text, encoding="utf-8")

        pages = []
        offset = 0
        for _ in range(10):
            result = self.call_read_only("get_gate_log", {
                "run_id": self.run.run_id, "log_key": self.log_keys[0], "offset": offset,
            })
            self.assertTrue(result.ok)
            pages.append(result.data)
            if result.data["next_offset"] is None:
                break
            offset = result.data["next_offset"]
        else:
            self.fail("gate log paging did not finish")

        self.assertEqual([page["size"] for page in pages], [len(self.log_text)] * len(pages))
        self.assertEqual([page["next_offset"] for page in pages], [PAGE_BYTES, 2 * PAGE_BYTES, None])
        self.assertEqual("".join(page["text"] for page in pages), self.log_text)
        self.assertEqual(
            [len(page["text"]) for page in pages],
            [PAGE_BYTES, PAGE_BYTES, len(self.log_text) - 2 * PAGE_BYTES],
        )
        for page in pages:
            self.assertFalse(page["stored_tail_only"])
            self.assertFalse(page["evidence_incomplete"])
        self.assertTrue(pages[0]["truncated"])
        self.assertFalse(pages[-1]["truncated"])

    def test_get_gate_log_reads_the_requested_range_on_following_pages(self) -> None:
        log_path = self.live_log_path(self.log_keys[0])
        log_path.write_text(self.log_text, encoding="utf-8")
        arguments = {"run_id": self.run.run_id, "log_key": self.log_keys[0]}
        first = self.call_read_only("get_gate_log", arguments)
        offset = first.data["next_offset"]
        self.assertEqual(offset, PAGE_BYTES)

        reads: list[tuple[int, int]] = []
        open_log = assistant_tools_run.open_gate_log

        def track_open(path, mode):
            handle = open_log(path, mode)
            if path == log_path:
                read = handle.read

                def track_read(size: int = -1) -> bytes:
                    reads.append((handle.tell(), size))
                    return read(size)

                handle.read = track_read
            return handle

        with (
            patch.object(assistant_tools_run, "open_gate_log", new=track_open),
            patch.object(gates, "open_gate_log", new=track_open),
        ):
            second = self.call_read_only("get_gate_log", {**arguments, "offset": offset})

        self.assertEqual(second.data["text"], self.log_text[PAGE_BYTES:2 * PAGE_BYTES])
        self.assertIn((PAGE_BYTES, PAGE_BYTES), reads)
        self.assertTrue(all(start >= PAGE_BYTES and 0 < size <= PAGE_BYTES for start, size in reads), reads)

    def test_get_gate_log_rejects_a_link_swapped_in_after_path_validation(self) -> None:
        path = self.live_log_path(self.log_keys[0])
        path.write_text("gate output", encoding="utf-8")
        outside = self.run.repo / "outside.log"
        outside.write_text("outside the run", encoding="utf-8")
        read_live_log = assistant_tools_run.read_gate_live_log

        def replace_then_read(log_path: Path):
            self.assertEqual(log_path, path)
            log_path.unlink()
            log_path.hardlink_to(outside)
            return read_live_log(log_path)

        with patch.object(assistant_tools_run, "read_gate_live_log", side_effect=replace_then_read):
            result = self.call_read_only("get_gate_log", {
                "run_id": self.run.run_id, "log_key": self.log_keys[0],
            })

        self.assertFalse(result.ok, result)

    def test_get_gate_log_keeps_bytes_when_the_log_grows_between_reads(self) -> None:
        path = self.live_log_path(self.log_keys[0])
        path.write_text(self.log_text, encoding="utf-8")
        original = assistant_tools_run.read_gate_live_log
        appended = False

        def append_after_metadata(log_path, *args):
            nonlocal appended
            result = original(log_path, *args)
            if not appended:
                appended = True
                with log_path.open("ab") as handle:
                    handle.write(b"APPENDED")
            return result

        with patch.object(assistant_tools_run, "read_gate_live_log", side_effect=append_after_metadata):
            first = self.call_read_only("get_gate_log", {
                "run_id": self.run.run_id, "log_key": self.log_keys[0],
            })
        self.assertTrue(first.ok)
        self.assertEqual(first.data["text"], self.log_text[:PAGE_BYTES])

        pages = [first.data]
        offset = first.data["next_offset"]
        self.assertIsNotNone(offset)
        for _ in range(10):
            result = self.call_read_only("get_gate_log", {
                "run_id": self.run.run_id, "log_key": self.log_keys[0], "offset": offset,
            })
            self.assertTrue(result.ok)
            pages.append(result.data)
            if result.data["next_offset"] is None:
                break
            offset = result.data["next_offset"]
        else:
            self.fail("gate log paging did not finish")

        self.assertEqual(pages[0]["size"], len(self.log_text) + len("APPENDED"))
        self.assertEqual("".join(page["text"] for page in pages), self.log_text + "APPENDED")

    def test_get_gate_log_pages_a_non_utf8_log_without_skipping_bytes(self) -> None:
        raw = b"caf\xff ok\n" * 10_000
        path = self.live_log_path(self.log_keys[0])
        path.write_bytes(raw)

        pages = []
        offset = 0
        for _ in range(10):
            result = self.call_read_only("get_gate_log", {
                "run_id": self.run.run_id, "log_key": self.log_keys[0], "offset": offset,
            })
            self.assertTrue(result.ok)
            pages.append(result.data)
            if result.data["next_offset"] is None:
                break
            self.assertGreater(result.data["next_offset"], offset)
            offset = result.data["next_offset"]
        else:
            self.fail("non-UTF-8 gate log paging did not finish")

        text = "".join(page["text"] for page in pages)
        self.assertEqual([page["size"] for page in pages], [len(raw)] * len(pages))
        self.assertEqual(text.count("caf"), 10_000)
        self.assertEqual(text.count("ok"), 10_000)
        self.assertEqual(text, assistant_tools_run.read_gate_live_log(path, max_bytes=len(raw))["text"])

    def test_get_gate_log_pages_a_cp936_log_across_a_page_boundary(self) -> None:
        prefix = "a" * (PAGE_BYTES - 1)
        text = prefix + "中" * ((40_001 - len(prefix)) // 2)
        raw = text.encode("cp936")
        self.assertEqual(len(raw), 40_001)
        path = self.live_log_path(self.log_keys[0])
        path.write_bytes(raw)

        pages = []
        offset = 0
        with (
            patch.object(assistant_tools_run, "sys", SimpleNamespace(platform="win32")),
            patch.object(assistant_tools_run.locale, "getpreferredencoding", return_value="cp936"),
        ):
            for _ in range(10):
                result = self.call_read_only("get_gate_log", {
                    "run_id": self.run.run_id, "log_key": self.log_keys[0], "offset": offset,
                })
                self.assertTrue(result.ok)
                pages.append(result.data)
                if result.data["next_offset"] is None:
                    break
                self.assertGreater(result.data["next_offset"], offset)
                offset = result.data["next_offset"]
            else:
                self.fail("CP936 gate log paging did not finish")

        self.assertEqual([page["size"] for page in pages], [len(raw)] * len(pages))
        # The page boundary cuts the first CJK character in half; the next page resumes at its first byte.
        self.assertEqual(pages[0]["next_offset"], len(prefix))
        joined = "".join(page["text"] for page in pages)
        self.assertNotIn("\ufffd", joined)
        self.assertEqual(joined, text)

    def test_get_gate_log_notes_when_only_the_stored_tail_exists(self) -> None:
        result = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": self.log_keys[1],
        })

        self.assertTrue(result.ok)
        self.assertEqual(result.data["size"], 0)
        self.assertIsNone(result.data["next_offset"])
        self.assertTrue(result.data["stored_tail_only"])
        self.assertTrue(result.data["evidence_incomplete"])
        self.assertEqual(result.data["text"], self.tails[self.log_keys[1]])
        self.assertIn("4000", result.data["note"])
        self.assertIn("incomplete", result.data["note"])

    def test_stored_tails_are_attributed_to_their_own_log_keys(self) -> None:
        first = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": self.log_keys[0],
        })
        second = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": self.log_keys[1],
        })

        self.assertEqual(first.data["text"], self.tails[self.log_keys[0]])
        self.assertEqual(second.data["text"], self.tails[self.log_keys[1]])

    def test_get_gate_log_rejects_unrecorded_keys_and_bad_offsets(self) -> None:
        for log_key, fragment in (
            ("unrecorded", "recorded no gate log"),
            ("../state", "must name a gate log"),
        ):
            with self.subTest(log_key=log_key):
                result = self.call_read_only("get_gate_log", {
                    "run_id": self.run.run_id, "log_key": log_key,
                })
                self.assertFalse(result.ok)
                self.assertIn(fragment, result.data["reason"])
        for offset in (-1, "0", True, 1.5):
            with self.subTest(offset=offset):
                result = self.call_read_only("get_gate_log", {
                    "run_id": self.run.run_id, "log_key": self.log_keys[0], "offset": offset,
                })
                self.assertFalse(result.ok)
                self.assertIn("offset", result.data["reason"])

    def test_get_gate_log_rejects_redirected_storage(self) -> None:
        outside = self.run.fixture.root / "redirected-gates"
        outside.mkdir()
        (outside / f"{self.log_keys[0]}.log").write_text("outside evidence", encoding="utf-8")
        self.gates.rmdir()
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(self.gates))
        else:
            self.gates.symlink_to(outside, target_is_directory=True)

        result = self.call_read_only("get_gate_log", {
            "run_id": self.run.run_id, "log_key": self.log_keys[0],
        })

        self.assertFalse(result.ok)
        self.assertIn("redirected", result.data["reason"])

    def test_get_plan_lint_returns_the_latest_report(self) -> None:
        empty = self.call_read_only("get_plan_lint", {"run_id": self.run.run_id})
        self.assertTrue(empty.ok)
        self.assertFalse(empty.data["found"])
        self.assertIsNone(empty.data["counts"])

        first = {
            "version": 1, "plan_sha256": "sha-first",
            "findings": [{"check": "empty_scope", "severity": "warning", "subjects": []}],
            "undetermined": [], "counts": {"warning": 3, "info": 0, "undetermined": 0},
        }
        second = {
            "version": 1, "plan_sha256": "sha-second",
            "findings": [
                {"check": "verify_scope", "severity": "warning", "subjects": ["tests/test_api.py"]},
                {"check": "criterion_unbound", "severity": "info", "subjects": []},
            ],
            "undetermined": [{"check": "parallel_overlap", "task_id": None, "reason": "glob_vs_glob"}],
            "counts": {"warning": 1, "info": 1, "undetermined": 1},
        }
        self.run.store.log_event(self.run.run_id, "plan_lint_reported", actor="engine", payload=first)
        self.run.store.log_event(self.run.run_id, "plan_lint_reported", actor="engine", payload=second)

        result = self.call_read_only("get_plan_lint", {"run_id": self.run.run_id})

        self.assertTrue(result.data["found"])
        self.assertEqual(result.data["counts"], second["counts"])
        self.assertEqual(result.data["findings"], second["findings"])
        self.assertEqual(result.data["undetermined"], second["undetermined"])
        self.assertEqual(result.data["plan_sha256"], "sha-second")
        self.assertIsNotNone(result.data["reported_at"])

    def test_get_failure_diagnosis_returns_facts_and_the_recorded_verdict(self) -> None:
        facts_before = failure_facts(self.run.store, self.run.run_id)

        result = self.call_read_only("get_failure_diagnosis", {"run_id": self.run.run_id})

        self.assertEqual(result.data["facts"], facts_before)
        self.assertIsNone(result.data["category"])
        self.assertIsNone(result.data["recommended_action"])
        self.assertIn("No diagnosis", result.data["note"])

        self.run.diagnose(FakeDiagnostician())
        facts_after = failure_facts(self.run.store, self.run.run_id)
        result = self.call_read_only("get_failure_diagnosis", {"run_id": self.run.run_id})

        self.assertEqual(result.data["facts"], facts_after)
        self.assertEqual(result.data["diagnosis_status"], "completed")
        self.assertFalse(result.data["superseded"])
        self.assertEqual(result.data["category"], "deterministic")
        self.assertEqual(result.data["recommended_action"], {
            "kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/test_api.py"],
            "gate_timeout_sec": None, "note": "Update the pinned key set only.",
        })
        self.assertIn("No new diagnosis", result.data["note"])

    def test_unknown_runs_tasks_and_invalid_arguments_are_refused(self) -> None:
        for name, arguments in (
            ("get_run_state", {}),
            ("get_task_detail", {"run_id": self.run.run_id}),
            ("get_gate_log", {"run_id": self.run.run_id}),
        ):
            with self.subTest(name=name):
                result = self.call_read_only(name, arguments)
                self.assertFalse(result.ok)
                self.assertEqual(result.data["tool"], name)

        for name, extra in (
            ("get_run_state", {}),
            ("get_task_detail", {"task_id": "T1"}),
            ("get_gate_log", {"log_key": self.log_keys[0]}),
            ("get_plan_lint", {}),
            ("get_failure_diagnosis", {}),
        ):
            with self.subTest(name=name):
                result = self.call_read_only(name, {"run_id": "run-missing", **extra})
                self.assertEqual(result, ToolResult(
                    ok=False, data={"tool": name, "reason": "Run 'run-missing' not found."},
                ))

        result = self.call_read_only("get_task_detail", {"run_id": self.run.run_id, "task_id": "T9"})
        self.assertEqual(result.data["reason"], f"Task 'T9' not found in run {self.run.run_id!r}.")


if __name__ == "__main__":
    unittest.main()


class CurrentSummaryTests(unittest.TestCase):
    PENDING = ("All 4 milestone(s) passed mechanical gates and AI reviews and are merged into 'dev'. "
               "Ready for L0 final gate review before merging to 'main'.")

    def test_a_final_gate_outcome_replaces_the_pending_sentence(self) -> None:
        from vibebaton.assistant_tools_run import _current_summary

        run = {"summary": self.PENDING}
        self.assertEqual(_current_summary(run, []), self.PENDING)
        self.assertEqual(_current_summary(run, None), self.PENDING)
        approved = _current_summary(run, [{"kind": "milestone_passed"}, {"kind": "final_gate_approved"}])
        self.assertTrue(approved.endswith("The final gate was approved and the run was merged into 'main'."))
        self.assertNotIn("Ready for L0", approved)
        rolled = _current_summary(run, [{"kind": "final_gate_approved"}, {"kind": "final_gate_rolled_back"}])
        self.assertTrue(rolled.endswith("The final gate approval was later rolled back."))
        self.assertEqual(_current_summary({"summary": "Run failed."}, [{"kind": "final_gate_approved"}]), "Run failed.")
        self.assertEqual(_current_summary({"summary": None}, None), "")
