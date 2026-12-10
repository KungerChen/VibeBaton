"""Verify that gate log readers reject files swapped in after validation."""

from __future__ import annotations

import operator
import os
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from tests.test_failure_diagnosis import VERIFY, FailedRun
from vibebaton import assistant_tools_run
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import parse_config_dict


class AssistantGateLogSafetyTests(unittest.TestCase):
    def test_get_gate_log_rejects_a_link_swapped_in_after_path_validation(self) -> None:
        run = FailedRun(self, exit_codes=())
        context = ToolContext(store=run.store, repo_root=run.repo, config=parse_config_dict({}), view={})
        key = "task-T1-log-1"
        run.store.log_event(
            run.run_id, "gate_started", task_id="T1",
            payload={"scope": "task", "target_id": "T1", "command": VERIFY, "log_key": key},
        )
        log = run.run_dir / "gates" / f"{key}.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text("gate output", encoding="utf-8")
        outside = run.repo / "outside.log"
        outside.write_text("outside the run", encoding="utf-8")
        read_log = assistant_tools_run.read_gate_live_log

        def replace_then_read(path: Path):
            self.assertEqual(path, log)
            path.unlink()
            path.hardlink_to(outside)
            return read_log(path)

        with patch.object(assistant_tools_run, "read_gate_live_log", side_effect=replace_then_read) as read:
            result = call_tool("get_gate_log", context, {"run_id": run.run_id, "log_key": key})
        read.assert_called_once()
        self.assertFalse(result.ok, result)

    def test_page_read_uses_validated_file_after_path_replacement(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = root / "gate.log"
        log.write_text("original gate log", encoding="utf-8")
        replacement = root / "replacement.log"
        replacement.write_text("replacement content", encoding="utf-8")
        open_log = assistant_tools_run.open_gate_log

        def open_then_replace(path: Path, mode):
            handle = open_log(path, mode)
            log.rename(root / "original.log")
            replacement.replace(log)
            return handle

        with patch.object(assistant_tools_run, "open_gate_log", side_effect=open_then_replace) as opened:
            page = assistant_tools_run._read_live_log_page(log, 0)
        opened.assert_called_once_with(log, "rb")
        self.assertEqual(page, {"text": "original gate log", "size": 17, "next_offset": None})
        self.assertEqual(log.read_text(encoding="utf-8"), "replacement content")

    def test_page_read_rejects_a_hardlink_added_after_open(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = root / "gate.log"
        log.write_text("original gate log", encoding="utf-8")
        open_log = assistant_tools_run.open_gate_log

        def open_then_link(path: Path, mode):
            handle = open_log(path, mode)
            (root / "linked.log").hardlink_to(log)
            handle.read = lambda *args: self.fail("Read from a file with an added hardlink")
            return handle

        with patch.object(assistant_tools_run, "open_gate_log", side_effect=open_then_link):
            with self.assertRaises(PermissionError):
                assistant_tools_run._read_live_log_page(log, 0)

    def test_each_page_closes_its_single_duplicate_even_when_open_fails(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = root / "gate.log"
        log.write_text("gate output", encoding="utf-8")
        dup, open_path = os.dup, Path.open
        duplicates: list[int] = []

        def track_dup(fd: int) -> int:
            duplicate = dup(fd)
            duplicates.append(duplicate)
            return duplicate

        for fail_open in (False, True):
            def open_page(path: Path, *args, **kwargs):
                # Windows io.open may convert the same argument more than once.
                first, second = operator.index(path), operator.index(path)
                self.assertEqual(first, second)
                if fail_open:
                    raise PermissionError("Simulated page open failure")
                return open_path(path, *args, **kwargs)

            with (
                self.subTest(fail_open=fail_open),
                patch.object(os, "dup", side_effect=track_dup),
                patch.object(Path, "open", new=open_page),
            ):
                try:
                    for _ in range(30):
                        if fail_open:
                            with self.assertRaisesRegex(PermissionError, "Simulated page open failure"):
                                assistant_tools_run._read_live_log_page(log, 0)
                        else:
                            page = assistant_tools_run._read_live_log_page(log, 0)
                            self.assertEqual(page["text"], "gate output")
                    self.assertEqual(len(duplicates), 30)
                    for fd in set(duplicates):
                        with self.assertRaises(OSError):
                            os.fstat(fd)
                finally:
                    for fd in set(duplicates):
                        with suppress(OSError):
                            os.close(fd)
                    duplicates.clear()
