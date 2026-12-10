"""Verify that gate log readers reject files swapped in after validation."""

from __future__ import annotations

import tempfile
import unittest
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

    def test_page_read_rejects_a_different_inode_or_added_hardlink(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        open_path = Path.open
        for change in ("replace", "link"):
            with self.subTest(change=change):
                log = root / f"{change}.log"
                log.write_text("original gate log", encoding="utf-8")
                other = root / f"{change}-other.log"
                if change == "replace":
                    other.write_text("replacement content", encoding="utf-8")

                def change_then_open(path: Path, *args, **kwargs):
                    self.assertEqual(path, log)
                    if change == "replace":
                        other.replace(log)
                    else:
                        other.hardlink_to(log)
                    handle = open_path(path, *args, **kwargs)
                    handle.read = self.fail_on_read
                    return handle

                with patch.object(Path, "open", new=change_then_open):
                    with self.assertRaises(PermissionError):
                        assistant_tools_run._read_live_log_page(log, 0)

    def fail_on_read(self, *args, **kwargs):
        self.fail("The unverified file descriptor was read")
