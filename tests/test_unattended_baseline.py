"""Phase 33 AC01。把本模块单独复制到 80c9639e 的 tests/，在仓库根目录复录。

设置 PYTHONPATH 指向该工作树的 src 后运行
python -m tests.test_unattended_baseline --record <新目录>
逐文件比对输出与 tests/fixtures/unattended/ 中的 JSON，禁止覆盖基线。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.approval_policy_fixtures import fixture_git, make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from vibebaton import cli, diagnosis
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, find_config_path
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.notifier import AttentionNotifier, NotificationResult
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec

FIXTURES = Path(__file__).parent / "fixtures" / "unattended"
CASES: dict[str, str | None] = {
    "missing": "",
    "disabled": "[unattended]\nenabled = false",
    "auto_apply": "[diagnosis]\nauto_apply = true",
    "limits": "[limits]\nmax_invocations = 1",
    "fallback": None,
}
Row = dict[str, Any]


class ScriptedCLI:
    revision = False

    async def __call__(self, provider: Any, **kwargs: Any) -> CLIResult:
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        if role == "tactical_planner":
            task = TaskSpec("T1", "Write result", assignee_role="critical_executor",
                            reviewer_role=None, allowed_paths=["result.txt"])
            plan = PlanDAG("v1", "S", [MilestoneSpec("M1", "Result", tasks=[task])])
            return CLIResult("ok", 0, json.dumps(plan.to_dict()), "", 3.0, [], cost_usd=0.25)
        if role == "critical_executor":
            if self.revision:
                return CLIResult("auth_failed", 1, "", "expired", 0.5, [])
            return CLIResult("error", 1, "", "connection reset", 1.5, [])
        if role == diagnosis.ROLE:
            text = json.dumps({
                "category": "transient", "root_cause": "Connection reset",
                "evidence": ["connection reset"], "recommended_action": {"kind": "retry", "note": "Retry once."},
            })
            return CLIResult("ok", 0, f"```json\n{text}\n```", "", 2.0, [])
        raise AssertionError(role)


def checkpoint(store: StateStore, rid: str, stage: str) -> Row:
    events = store.get_events(rid, limit=-1)
    row = store.get_run(rid)
    limits = compute_run_limit_state(events)
    if pause := limits["limit_pause"]:
        at = next(e["created_at"] for e in events if e["id"] == pause["event_id"])
        if pause["created_at"] == at:
            pause["created_at"] = float(pause["event_id"])
    return {
        "stage": stage, "run_id": rid, "parent_run_id": row["parent_run_id"],
        "status": row["status"], "last_event": events[-1]["id"],
        "tasks": {t["id"]: t["status"] for t in store.get_tasks(rid)},
        "milestones": {m["id"]: m["status"] for m in store.get_milestones(rid)},
        "auto_apply": sum(
            json.loads(e["payload_json"]).get("source") == "auto_apply"
            for e in events if e["kind"] == "failure_retried"
        ),
        "limits": limits,
    }


def normalize(result: Row, repo: Path, root: str, child: str) -> Row:
    """保留事件主键及所有引用。时钟按事件编号表示，调用和决策按首次出现编号。"""
    aliases = {root: "root", child: "revision", fixture_git(repo, "rev-parse", "HEAD"): "<initial-sha>"}
    times: dict[float, float] = {}
    for event in result["events"]:
        event["created_at"] = float(event["id"])
        payload = event["payload"] = json.loads(event.pop("payload_json"))
        for key in ("call_id", "decision_id"):
            if value := payload.get(key):
                aliases.setdefault(value, f"<{key}-{event['id']}>")
        for key in ("created_at", "consumed_at", "at"):
            if payload.get(key) is not None:
                payload[key] = times.setdefault(payload[key], event["created_at"])

    def replace(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: replace(v) for k, v in value.items()}
        if isinstance(value, list):
            return [replace(v) for v in value]
        if isinstance(value, str):
            if str(repo) in value:
                value = value.replace(str(repo), "<repo>").replace(os.sep, "/")
            for original, alias in aliases.items():
                value = value.replace(original, alias)
            return value.replace(f"/{root[-6:]}-", "/root-").replace(f"/{root[-6:]}/", "/root/")
        return value

    return replace(result)


def record(case: str) -> Row:
    script = ScriptedCLI()
    with (
        tempfile.TemporaryDirectory() as directory,
        patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   HOME=directory, USERPROFILE=directory, VIBEBATON_DISABLE_MODEL_SYNC="1",
                   VIBEBATON_DSH_HOME="", VIBEBATON_DSH_CREDENTIALS=str(Path(directory) / "absent")),
        all_ready_host(),
        patch("vibebaton.engine.run_provider_cli", new=script),
        patch("vibebaton.engine.pricing.trigger_background_pricing_sync"),
        patch.object(AttentionNotifier, "notify", return_value=NotificationResult(False, None, [])),
    ):
        repo = make_repo_with_policy(Path(directory), None).resolve()
        baton = repo / ".baton"
        config = baton / "baton.toml"
        config.unlink()
        template = find_config_path(repo)
        base = template.read_text(encoding="utf-8") + "\n"
        extra = "[unattended]\nenabled = true" if case == "enabled" else CASES[case]
        if extra is not None:
            config.write_text(base + extra, encoding="utf-8")
        selected = find_config_path(repo)
        code = cli.main(["run", "--repo", str(repo), "--rfc", ".baton/00_RFC.md"])
        store = StateStore(baton / "state.sqlite")
        root = store.get_latest_run()["id"]
        engine = OrchestrationEngine(repo, HotReloadConfig(selected), store)
        steps = [checkpoint(store, root, "launch")]
        if case == "limits":
            config.write_text(base + "[limits]\nmax_invocations = 9", encoding="utf-8")
            asyncio.run(engine.resume_run(root))
            steps.append(checkpoint(store, root, "resume"))
        asyncio.run(engine.stop_run_for_replan(root))
        script.revision = True
        child = engine.create_run(baton / "00_RFC.md", parent_run_id=root,
                                  guided_launch_selection={"pause_after_plan": True})
        steps.append(checkpoint(store, root, "superseded"))
        asyncio.run(engine.execute_run(child))
        steps.append(checkpoint(store, child, "plan_signoff"))
        decision, = store.list_open_decisions(child)
        store.resolve_decision(child, "approve", decision_id=decision["decision_id"])
        steps.append(checkpoint(store, child, "approved"))
        asyncio.run(engine.execute_run(child))
        steps.append(checkpoint(store, child, "auth_expired"))
        return normalize({
            "config": selected.name, "extra": extra, "exit": code, "steps": steps,
            "events": store.get_events_after(0, [root, child]),
        }, repo, root, child)


def write_json(path: Path, data: Row) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def capture(directory: Path) -> None:
    directory.mkdir()
    authorization = None
    for case in CASES:
        result = record(case)
        # 十份相同的授权表只存一份。比对前还原各事件的完整载荷。
        for event in result["events"]:
            if event["kind"] == "repair_authorization":
                if authorization is None:
                    authorization = event["payload"]
                    write_json(directory / "repair_authorization.json", authorization)
                if event["payload"] == authorization:
                    event["payload"] = {"$ref": "repair_authorization.json"}
        write_json(directory / f"{case}.json", result)

    # 旧版忽略新表。只保存复现证据，后续实现新功能时不要求复现旧缺口。
    probe = record("enabled")
    write_json(directory / "gap.json", {
        "base": "80c9639e", "extra": probe["extra"],
        "expected": {"unattended_snapshot": 1, "auto_apply": 1},
        "observed": {
            "unattended_snapshot": sum(e["kind"] == "unattended_snapshot" and e["run_id"] == "root"
                                       for e in probe["events"]),
            "auto_apply": probe["steps"][0]["auto_apply"],
        },
        "launch": probe["steps"][0],
        "events": [e["kind"] for e in probe["events"] if e["id"] <= probe["steps"][0]["last_event"]],
    })


class UnattendedBaselineTests(unittest.TestCase):
    @staticmethod
    def _load_fixture(case: str) -> Row:
        raw = json.loads((FIXTURES / f"{case}.json").read_text(encoding="utf-8"))
        if base_name := raw.get("$base"):
            base = json.loads((FIXTURES / base_name).read_text(encoding="utf-8"))
            base.update(raw.get("overrides") or {})
            return base
        return raw

    def check_case(self, case: str) -> None:
        expected = self._load_fixture(case)
        authorization = json.loads((FIXTURES / "repair_authorization.json").read_text(encoding="utf-8"))
        for event in expected["events"]:
            if event["payload"] == {"$ref": "repair_authorization.json"}:
                event["payload"] = authorization

        actual = record(case)
        for key in ("steps", "events"):
            observed, frozen = actual[key], expected[key]
            self.assertEqual(len(observed), len(frozen), key)
            for index, (row, baseline) in enumerate(zip(observed, frozen)):
                self.assertEqual(json.dumps(row, sort_keys=True), json.dumps(baseline, sort_keys=True),
                                 f"{key}[{index}]")
        self.assertEqual(actual, expected)
        # 再把冻结的旧事件直接交给计量函数，覆盖触顶、续跑、修订各时点。
        for event in expected["events"]:
            event["payload_json"] = json.dumps(event.pop("payload"))
        for step in expected["steps"]:
            with self.subTest(stage=step["stage"]):
                events = [
                    e for e in expected["events"]
                    if e["run_id"] == step["run_id"] and e["id"] <= step["last_event"]
                ]
                self.assertEqual(compute_run_limit_state(events), step["limits"])

    def test_missing(self) -> None:
        self.check_case("missing")

    def test_disabled(self) -> None:
        self.check_case("disabled")

    def test_auto_apply(self) -> None:
        self.check_case("auto_apply")

    def test_limits(self) -> None:
        self.check_case("limits")

    def test_fallback(self) -> None:
        self.check_case("fallback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True)
    capture(parser.parse_args().record)
