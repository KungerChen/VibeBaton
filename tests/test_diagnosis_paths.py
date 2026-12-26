"""Tests for diagnosis prompt path scrubbing, read-only instruction, and commit_failure summary."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.lineage_fixtures import LineageFixture
from tests.test_failure_diagnosis import EXECUTOR, FailedRun, FakeDiagnostician, LINEUP, VERIFY, always_ready, verdict
from vibebaton import diagnosis
from vibebaton.config import BatonConfig, parse_config_dict
from vibebaton.db import run_directory
from vibebaton.evidence import receipt_payload
from vibebaton.panel_isolation import read_only_cli_flags
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

READ_ONLY_SENTENCE = "只读当前工作目录内的文件。证据里的路径都相对于仓库根目录；不要去读其他位置的绝对路径。"


def _path_variants(path: Path) -> list[str]:
    """Return backslash, forward-slash, flipped-drive-case, and MSYS variants of an absolute path."""
    posix = path.as_posix()
    native = str(path)
    variants = [native, posix]
    match = re.match(r"^([A-Za-z]):/(.*)$", posix)
    if match:
        drive, rest = match.group(1), match.group(2)
        other_drive = drive.lower() if drive.isupper() else drive.upper()
        variants.extend([
            f"{other_drive}:\\{rest.replace('/', '\\')}",
            f"{other_drive}:/{rest}",
            f"/{drive.lower()}/{rest}",
            f"/{drive.upper()}/{rest}",
        ])
    else:
        # Also exercise Windows-style synthetic variants when running on POSIX.
        variants.append(posix.replace("/", "\\"))
    return list(dict.fromkeys(variants))


def _forbidden_prefixes(root: Path) -> list[str]:
    prefixes: list[str] = []
    for variant in _path_variants(root):
        prefixes.append(variant)
        escaped = json.dumps(variant)[1:-1]
        if escaped != variant:
            prefixes.append(escaped)
    return list(dict.fromkeys(prefixes))


class DiagnosisPathsTests(unittest.TestCase):
    def test_diagnosis_and_chat_prompts_scrub_worktree_paths_and_include_commit_failure(self) -> None:
        fixture = self.enterContext(LineageFixture())
        fixture.add_commit(".gitignore", ".baton/\n*.log\n", "Ignore runtime files")
        repo = fixture.repo.resolve()

        outside_parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        outside_root = outside_parent / "ExternalWorktrees"
        cfg: BatonConfig = parse_config_dict({
            **LINEUP,
            "daemon": {"prevent_sleep_windows": False, "worktree_root": str(outside_root)},
        })
        store = fixture.open_db()
        rfc_path = fixture.root / "rfc.md"
        rfc_path.write_text("# Path scrubbing test\n", encoding="utf-8")
        run_id = store.create_run(repo, rfc_path)

        t1 = TaskSpec(
            "T1", "Task with commit failure", assignee_role="critical_executor", reviewer_role=None,
            escalate_role="critical_executor", verify_cmd=VERIFY, allowed_paths=["src/task_file.py"],
        )
        t2 = TaskSpec(
            "T2", "Task without commit failure", assignee_role="critical_executor", reviewer_role=None,
            escalate_role="critical_executor", verify_cmd=VERIFY, allowed_paths=["docs/exact_nested.md"],
        )
        store.register_plan(run_id, PlanDAG("v1", "Paths", [MilestoneSpec("M1", "Milestone", tasks=[t1, t2])]))
        branch = store.get_milestones(run_id)[0]["branch_name"]
        fixture.git("checkout", "-b", branch)
        fixture.add_commit("src/task_file.py", "VALUE = 1\n", "Add task file")
        fixture.add_commit("docs/exact_nested.md", "# Docs\n", "Add docs")
        fixture.git("checkout", "main")

        run_dir = run_directory(repo, run_id)
        out_dir = run_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        t1_wt = outside_root / run_id[-6:] / "t1"
        t2_wt = outside_root / "custom" / "nested" / "t2"
        ms_wt = outside_root / run_id[-6:] / "_ms_m1"
        merge_wt = outside_root / "_merge_baton_runs_test"
        lineage_wt = outside_root / "baton-lineage-abc123" / "worktree"
        gates_wt = outside_root / "baton-gates-xyz789" / "worktree"

        t1_variants = _path_variants(t1_wt)
        ms_variants = _path_variants(ms_wt)
        merge_variants = _path_variants(merge_wt)
        lineage_variants = _path_variants(lineage_wt)
        gates_variants = _path_variants(gates_wt)
        t2_variants = _path_variants(t2_wt)

        t1_uri_wt = t1_wt.as_posix()
        ms_uri_wt = ms_wt.as_posix()
        merge_uri_wt = merge_wt.as_posix()
        t1_uri_prefix = f"file:///{t1_uri_wt}" if re.match(r"^[A-Za-z]:/", t1_uri_wt) else f"file://{t1_uri_wt}"
        ms_uri_prefix = f"file:///{ms_uri_wt}" if re.match(r"^[A-Za-z]:/", ms_uri_wt) else f"file://{ms_uri_wt}"
        merge_uri_prefix = (
            f"file:///{merge_uri_wt}" if re.match(r"^[A-Za-z]:/", merge_uri_wt) else f"file://{merge_uri_wt}"
        )

        # Build last_error and executor outputs mixing backslash, forward-slash, flipped-case drive, and MSYS forms.
        t1_last_error = (
            f"Failed at {t1_variants[0]}\\src\\task_file.py:12; "
            f"review={ms_variants[-1]}/src/review_check.py; "
            f"merge={merge_variants[min(2, len(merge_variants) - 1)]}/src/merge_target.py"
        )
        t1_exec_output = (
            f"Edited {t1_variants[1]}/src/win_task.py and checked "
            f"{lineage_variants[-1]}/src/lineage_change.py and "
            f"{gates_variants[0]}\\tests\\gate_check.py and "
            f"[exact]({t1_uri_prefix}/docs/uri_exact.md)"
        )
        t2_last_error = (
            f"Exact nested {t2_variants[-1]}/docs/exact_nested.md and bare {t2_variants[0]}"
        )
        t2_exec_output = (
            f"Inspected {t2_variants[1]}/docs/nested_out.md and "
            f"{merge_variants[0]}\\docs\\merge_out.md and "
            f"[ms]({ms_uri_prefix}/docs/uri_ms.md) and "
            f"[merge]({merge_uri_prefix}/docs/uri_merge.md)"
        )

        for task_id, wt, last_err, exec_out in (
            ("T1", t1_wt, t1_last_error, t1_exec_output),
            ("T2", t2_wt, t2_last_error, t2_exec_output),
        ):
            key = f"{task_id}_exec_1"
            store.log_event(run_id, "role_invoked", actor=EXECUTOR, task_id=task_id, milestone_id="M1",
                            payload={"artifact_key": key})
            (out_dir / f"{key}.json").write_text(exec_out, encoding="utf-8")
            store.log_event(run_id, "role_completed", actor=EXECUTOR, task_id=task_id, milestone_id="M1",
                            payload={"role": "critical_executor", "provider": "codex_sub",
                                     "model": "gpt-6.2-sol@max", "duration_sec": 10.0,
                                     "status": "ok", "exit_code": 0})
            store.log_event(run_id, "task_exec_error", actor=EXECUTOR, task_id=task_id,
                            message=f"Exec saw {t1_variants[0]}\\src\\exec_err.py")
            store.log_event(run_id, "gate_receipt", task_id=task_id, milestone_id="M1",
                            payload=receipt_payload("task", task_id, {
                                "command": VERIFY, "exit_code": 1, "stdout": "",
                                "stderr": f"FAIL in {gates_variants[-1]}/tests/gate_tail.py",
                                "duration_sec": 1.0,
                            }))
            store.update_task(run_id, task_id, status=TaskStatus.FAILED, attempts=1,
                              worktree_path=str(wt), last_error=last_err)

        patch_rel = f".baton/runs/{run_id}/patches/T1-attempt1.patch"
        patch_file = repo / patch_rel
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_head = "diff --git a/src/task_file.py b/src/task_file.py\n@@ -1 +1,2 @@\n+COMMIT_FAILURE_DIFF_HEAD\n"
        patch_body = patch_head + ("+padding_line_for_4000_char_cap\n" * 200) + "+TAIL_BEYOND_4000_MARKER\n"
        patch_file.write_text(patch_body, encoding="utf-8", newline="\n")
        store.log_event(
            run_id,
            "task_commit_failed",
            task_id="T1",
            milestone_id="M1",
            message=f"Commit failed; changes saved as patch {patch_rel}",
            payload={
                "patch": patch_rel,
                "base_sha": "0" * 40,
                "files": ["src/task_file.py"],
                "error": "commit-msg hook rejected commit",
            },
        )
        store.update_milestone(run_id, "M1", TaskStatus.FAILED)
        store.update_run_status(run_id, RunStatus.FAILED, summary="M1 failed")

        # failure_facts itself keeps raw paths and adds commit_failure ONLY to T1.
        facts = diagnosis.failure_facts(store, run_id)
        facts_by_id = {t["task_id"]: t for t in facts["failed_tasks"]}
        self.assertIn("commit_failure", facts_by_id["T1"])
        self.assertNotIn("commit_failure", facts_by_id["T2"])
        self.assertEqual(set(facts_by_id["T1"]["commit_failure"]), {"patch", "files", "diff_head"})
        self.assertEqual(facts_by_id["T1"]["commit_failure"]["patch"], patch_rel)
        self.assertEqual(facts_by_id["T1"]["commit_failure"]["files"], ["src/task_file.py"])
        self.assertEqual(len(facts_by_id["T1"]["commit_failure"]["diff_head"]), 4000)
        self.assertEqual(facts_by_id["T1"]["commit_failure"]["diff_head"], patch_body[:4000])
        self.assertIn(str(outside_root), facts_by_id["T1"]["last_error"])

        fake = FakeDiagnostician()
        with patch("vibebaton.cli_runner.run_provider_cli", fake):
            result = asyncio.run(diagnosis.run_failure_diagnosis(
                store, cfg, repo, run_id, trigger="manual", target=None,
                locale="zh", expression_style=None, provider_ready=always_ready,
            ))
        self.assertIsNotNone(result)
        assert result is not None
        diagnosis_prompt = fake.calls[0]["prompt"]

        # Verify result.json still holds unscrubbed facts + commit_failure only on T1.
        saved = json.loads((run_dir / "diagnosis" / "diagnosis_1" / "result.json").read_text(encoding="utf-8"))
        saved_by_id = {t["task_id"]: t for t in saved["facts"]["failed_tasks"]}
        self.assertIn(str(outside_root), saved_by_id["T1"]["last_error"])
        self.assertIn("commit_failure", saved_by_id["T1"])
        self.assertNotIn("commit_failure", saved_by_id["T2"])

        chat_prompts: list[str] = []

        def fake_dispatch(*, prompt: str, **_kwargs: Any) -> tuple[str, str]:
            chat_prompts.append(prompt)
            return "gemini-4-carbon@medium", "Chat reply"

        diagnosis.run_diagnosis_chat(
            store, cfg, repo, run_id, "diagnosis_1", "Which patch failed?", locale="zh", dispatch=fake_dispatch,
        )
        chat_prompt = chat_prompts[0]

        for label, prompt in (("diagnosis", diagnosis_prompt), ("chat", chat_prompt)):
            self.assertTrue(prompt.startswith(READ_ONLY_SENTENCE), f"{label} prompt must start with read-only sentence")
            for forbidden in _forbidden_prefixes(outside_root):
                self.assertNotIn(forbidden, prompt, f"{label} prompt leaked prefix {forbidden!r}")
                self.assertNotIn(forbidden.lower(), prompt.lower(), f"{label} prompt leaked prefix (ci) {forbidden!r}")
            self.assertIn("COMMIT_FAILURE_DIFF_HEAD", prompt)
            self.assertIn(json.dumps(facts_by_id["T1"]["commit_failure"]["diff_head"]), prompt)
            facts_match = re.search(r"## Run facts[^\n]*\n\n```json\n(.*?)\n```", prompt, re.S)
            self.assertIsNotNone(facts_match, f"{label} prompt missing Run facts JSON block")
            assert facts_match is not None
            prompt_facts_obj = json.loads(facts_match.group(1))
            prompt_by_id = {t["task_id"]: t for t in prompt_facts_obj["failed_tasks"]}
            self.assertEqual(prompt_by_id["T1"]["commit_failure"], facts_by_id["T1"]["commit_failure"])
            self.assertNotIn("commit_failure", prompt_by_id["T2"])
            self.assertEqual(prompt_by_id["T2"]["last_error"], "Exact nested docs/exact_nested.md and bare ")
            self.assertNotIn("TAIL_BEYOND_4000_MARKER", prompt)
            # Repo-relative paths from facts must remain with forward slashes.
            for expected in (
                "src/task_file.py:12",
                "src/review_check.py",
                "src/merge_target.py",
                "docs/exact_nested.md",
                "src/exec_err.py",
                "tests/gate_tail.py",
            ):
                self.assertIn(expected, prompt, f"{label} prompt missing repo-relative path {expected}")
                self.assertNotIn(expected.replace("/", "\\"), prompt)

        # Diagnosis prompt also scrubs _last_outputs.
        for expected in (
            "src/win_task.py",
            "src/lineage_change.py",
            "tests/gate_check.py",
            "docs/nested_out.md",
            "docs/merge_out.md",
            "[exact](docs/uri_exact.md)",
            "[ms](docs/uri_ms.md)",
            "[merge](docs/uri_merge.md)",
        ):
            self.assertIn(expected, diagnosis_prompt)
            self.assertNotIn(expected.replace("/", "\\"), diagnosis_prompt)
        self.assertNotIn("file://", diagnosis_prompt)

        # Ensure agy launch arguments were not changed.
        self.assertEqual(read_only_cli_flags(cfg.providers["agy_sub"]), ["--mode", "plan", "--sandbox"])

    def test_report_rewrites_links_into_the_diagnosis_checkout(self) -> None:
        # P19 retest: the model linked files by the absolute path of its own isolated checkout.
        run = FailedRun(self)

        class CheckoutLinks(FakeDiagnostician):
            async def __call__(self, provider: Any, *, workdir: Path, **kwargs: Any) -> Any:
                tree = Path(workdir).resolve()
                self.reply = verdict(narrative=(
                    f"See [api]({tree.as_uri()}/src/api.py) and `{tree}\\tests\\test_api.py`."
                ))
                self.reply = self.reply.replace(
                    "A pinned test outside allowed_paths.", f"Pinned by {tree.as_posix()}/tests/test_api.py",
                )
                self.tree = tree
                return await super().__call__(provider, workdir=workdir, **kwargs)

        fake = CheckoutLinks()
        result = run.diagnose(fake)
        assert result is not None
        report = (run.run_dir / "diagnosis" / "diagnosis_1" / "report.md").read_text(encoding="utf-8")
        self.assertIn("[api](src/api.py)", report)
        self.assertIn("`tests/test_api.py`", report)
        self.assertEqual(result["root_cause"], "Pinned by tests/test_api.py")
        for text in (report, json.dumps(result, ensure_ascii=False)):
            self.assertNotIn("file://", text)
            for variant in _path_variants(fake.tree):
                self.assertNotIn(variant.casefold(), text.casefold())

    def test_scrubber_handles_synthetic_d_drive_msys_and_priority_order(self) -> None:
        outside_root = r"D:\Projects\OutsideWT"
        exact_wt = r"D:\Projects\OutsideWT\626c9a\t1"
        custom_exact_wt = r"D:\Projects\OutsideWT\deep\nest\t2"
        raw_facts = {
            "run": {"run_id": "run-1"},
            "failed_tasks": [
                {
                    "task_id": "T1",
                    "last_error": (
                        r"1=D:\Projects\OutsideWT\626c9a\t1\src\a.py "
                        r"2=d:/projects/outsidewt/626c9a/t1/src\b.py "
                        r"3=/d/Projects/OutsideWT/626c9a/t1/src/c.py "
                        r"4=/D/projects/outsidewt/626c9a/_ms_m1/src\ms.py "
                        r"5=d:\Projects\OutsideWT\_merge_feat_x\src\merge.py "
                        r"6=D:/Projects/OutsideWT/baton-lineage-99/worktree/src\lin.py "
                        r"7=/d/projects/outsidewt/baton-gates-77/worktree/tests\gate.py "
                        r"8=D:\Projects\OutsideWT\deep\nest\t2\pkg\mod.py "
                        r"9=cwd=D:\Projects\OutsideWT\626c9a\t1"
                    ),
                }
            ],
            "limit_state": {"reached": None},
        }
        run_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (run_dir / "out").mkdir(parents=True, exist_ok=True)
        (run_dir / "out" / "T1_exec_1.json").write_text(
            "\n".join([
                r"out /D/Projects/OutsideWT/_merge_y/docs\guide.md",
                "[exact](file:///D:/Projects/OutsideWT/626c9a/t1/docs/exact_link.md)",
                "[root](file:///d:/projects/outsidewt/626c9a/_ms_m1/docs/root_link.md)",
                "[merge](file:///D:/Projects/OutsideWT/_merge_y/docs/merge_link.md)",
                "[two](file://D:/Projects/OutsideWT/baton-lineage-99/worktree/docs/two_slash.md)",
                "[bare](file:///D:/Projects/OutsideWT/626c9a/t1)",
            ]),
            encoding="utf-8",
        )
        raw_facts["failed_tasks"][0]["executions"] = [{"artifact_key": "T1_exec_1"}]
        snapshot = copy.deepcopy(raw_facts)

        scrubbed_outputs = diagnosis._last_outputs(
            run_dir,
            raw_facts,
            worktree_paths=[exact_wt, custom_exact_wt],
            worktree_root=outside_root,
        )
        prompt = diagnosis.build_diagnosis_prompt(
            raw_facts,
            {"timed_out": False},
            locale="en",
            expression_style=diagnosis.DEFAULT_EXPRESSION_STYLE,
            last_outputs=scrubbed_outputs,
            rfc_excerpt="",
            worktree_paths=[exact_wt, custom_exact_wt],
            worktree_root=outside_root,
        )
        chat_prompt = diagnosis.build_chat_prompt(
            raw_facts,
            "Report",
            [],
            "Question?",
            locale="en",
            expression_style=diagnosis.DEFAULT_EXPRESSION_STYLE,
            worktree_paths=[exact_wt, custom_exact_wt],
            worktree_root=outside_root,
        )

        # Input facts must never be mutated.
        self.assertEqual(raw_facts, snapshot)

        for label, text in (("diagnosis", prompt), ("chat", chat_prompt)):
            self.assertTrue(text.startswith(READ_ONLY_SENTENCE), label)
            for leaked in (
                r"D:\Projects\OutsideWT",
                r"D:\\Projects\\OutsideWT",
                r"d:\Projects\OutsideWT",
                r"d:\\Projects\\OutsideWT",
                "d:/projects/outsidewt",
                "D:/Projects/OutsideWT",
                "/d/Projects/OutsideWT",
                "/D/projects/outsidewt",
                "/D/Projects/OutsideWT",
            ):
                self.assertNotIn(leaked, text, f"{label} leaked {leaked!r}")
            for expected in (
                "1=src/a.py",
                "2=src/b.py",
                "3=src/c.py",
                "4=src/ms.py",
                "5=src/merge.py",
                "6=src/lin.py",
                "7=tests/gate.py",
                "8=pkg/mod.py",
                "9=cwd=",
            ):
                self.assertIn(expected, text, f"{label} missing {expected!r}")
        self.assertIn("out docs/guide.md", prompt)
        for expected in (
            "[exact](docs/exact_link.md)",
            "[root](docs/root_link.md)",
            "[merge](docs/merge_link.md)",
            "[two](docs/two_slash.md)",
            "[bare]()",
        ):
            self.assertIn(expected, prompt)
        self.assertNotIn("file://", prompt)

    def test_scrubber_handles_posix_file_uri_links(self) -> None:
        outside_root = "/tmp/outside-wt"
        exact_wt = "/tmp/outside-wt/abc123/t1"
        run_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (run_dir / "out").mkdir(parents=True, exist_ok=True)
        (run_dir / "out" / "T1_exec_1.json").write_text(
            "\n".join([
                "[exact](file:///tmp/outside-wt/abc123/t1/docs/a.md)",
                "[root](file:///tmp/outside-wt/abc123/_ms_m1/docs/b.md#L10-L20)",
                "[other](file:///opt/unrelated/docs/c.md)",
                "xfile:///tmp/outside-wt/abc123/t1/docs/d.md",
            ]),
            encoding="utf-8",
        )
        facts = {
            "run": {"run_id": "run-posix"},
            "failed_tasks": [{"task_id": "T1", "executions": [{"artifact_key": "T1_exec_1"}]}],
        }
        scrubbed_outputs = diagnosis._last_outputs(
            run_dir,
            facts,
            worktree_paths=[exact_wt],
            worktree_root=outside_root,
        )
        text = scrubbed_outputs["T1"]
        self.assertIn("[exact](docs/a.md)", text)
        self.assertIn("[root](docs/b.md#L10-L20)", text)
        self.assertIn("[other](file:///opt/unrelated/docs/c.md)", text)
        self.assertIn("xfile:///tmp/outside-wt/abc123/t1/docs/d.md", text)

    def test_commit_failure_scoped_to_current_epoch_and_handles_null_patch(self) -> None:
        fixture = self.enterContext(LineageFixture())
        repo = fixture.repo.resolve()
        store = fixture.open_db()
        rfc_path = fixture.root / "rfc.md"
        rfc_path.write_text("# Epoch test\n", encoding="utf-8")
        run_id = store.create_run(repo, rfc_path)

        t1 = TaskSpec("T1", "Task 1", reviewer_role=None, allowed_paths=["a.py"])
        t2 = TaskSpec("T2", "Task 2", reviewer_role=None, allowed_paths=["b.py"])
        store.register_plan(run_id, PlanDAG("v1", "Epoch", [MilestoneSpec("M1", "M1", tasks=[t1, t2])]))

        # Earlier failure epoch had task_commit_failed for T1.
        store.log_event(
            run_id,
            "task_commit_failed",
            task_id="T1",
            milestone_id="M1",
            message="Commit failed; changes saved as patch .baton/runs/old.patch",
            payload={"patch": ".baton/runs/old.patch", "base_sha": "0" * 40, "files": ["a.py"], "error": "err"},
        )
        store.log_event(run_id, "failure_retried", actor="human", payload={"task_ids": ["T1", "T2"]})

        # Current epoch: T1 fails without task_commit_failed; T2 fails with patch=None.
        store.log_event(
            run_id,
            "task_commit_failed",
            task_id="T2",
            milestone_id="M1",
            message="Commit failed; changes could not be saved",
            payload={"patch": None, "base_sha": "0" * 40, "files": ["b.py"], "error": "err", "reason": "disk full"},
        )
        store.update_task(run_id, "T1", status=TaskStatus.FAILED, attempts=2, last_error="gate failed")
        store.update_task(run_id, "T2", status=TaskStatus.FAILED, attempts=1, last_error="commit failed")
        store.update_run_status(run_id, RunStatus.FAILED)

        facts = diagnosis.failure_facts(store, run_id)
        by_id = {t["task_id"]: t for t in facts["failed_tasks"]}
        self.assertNotIn("commit_failure", by_id["T1"])
        self.assertEqual(by_id["T2"]["commit_failure"], {"patch": None, "files": ["b.py"], "diff_head": ""})


if __name__ == "__main__":
    unittest.main()
