"""示例用隔离 Studio：真实后端，不调用模型；主目录与仓库都在 RUN_DIR。
用法: serve.py SRC_ROOT DIST PORT RUN_DIR SCENE；SCENE 为 fresh、blueprint、running、waiting、two、failed、ready 之一。"""
import json, os, re, subprocess, sys, time
from pathlib import Path
from unittest.mock import patch
ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(Path(__file__).parent))
from project_files import BASE, TASK_FILES
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
sys.dont_write_bytecode = True
from tests.assistant_fixtures import _fixture_git as git
from tests.browser.p13_fixture import isolate_home
from tests.browser.p14_fixture import ready_provider
from tests.browser.p15_fixture import MODEL, fixture_config
from tests.browser import p16_fixture as p16
from vibebaton import assistant, assistant_config, cli_registry, evidence, guided_session, web_assistant
from vibebaton.assistant_transport import TransportResult
from vibebaton.assistant_cli import ReadOnlyCliResult
from vibebaton.db import StateStore, run_directory
from vibebaton.gates import GateCommandResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus, TaskTier
from vibebaton.web_server import create_server

DIST, port, run_dir, scene = Path(sys.argv[2]).resolve(), int(sys.argv[3]), Path(sys.argv[4]).resolve(), sys.argv[5]
READY = {"claude", "codex", "opencode", "agy"}
CMD = ["python -m unittest -q tests.test_invoice_schema", "python -m unittest -q tests.test_export_totals",
       "npm --prefix web run typecheck", "python -m unittest -q tests.integration.test_roundtrip_export_with_multi_currency_and_discounts"]
RFC = f"""# 发票导出 v2：多币种、折扣与对账单

## Goals

为财务同事提供可核对的发票导出，支持 CSV 与 PDF 两种格式。

## Constraints

- 只用 Python 标准库；前端不新增依赖。

## Non-Goals

- 不做在线支付。

## Verification & Acceptance Criteria

1. 发票符合字段约定（`{CMD[0]}`）。
2. 导出包含各币种合计（`{CMD[1]}`）。
3. 前端类型检查通过（`{CMD[2]}`）。
4. 多币种折扣发票导出后可读回且金额一致，误差不超过 0.01（`{CMD[3]}`）。
5. 财务同事能看懂导出文件的表头。
"""
PLAN = PlanDAG("v1.0", "M", [
    MilestoneSpec("M1", "发票字段约定与校验", gate_commands=[CMD[0]], tasks=[
        TaskSpec("M1-T1", "定义发票字段并写校验", tier=TaskTier.CRITICAL, assignee_role="critical_executor", allowed_paths=["src/invoice/schema.py", "tests/test_invoice_schema.py"], acceptance_criteria=["字段缺失时报错并指出字段名"], verify_cmd=CMD[0]),
        TaskSpec("M1-T2", "币种表与舍入规则（日元、韩元没有小数位）", allowed_paths=["src/invoice/currency.py"], verify_cmd=CMD[0]),
        TaskSpec("M1-T3", "折扣规则", depends_on=["M1-T1"], allowed_paths=["src/invoice/discount.py"], verify_cmd=CMD[0]),
    ]),
    MilestoneSpec("M2", "导出 CSV 与 PDF，含多币种合计、折扣明细与对账单页脚", gate_commands=[CMD[1], CMD[3]], tasks=[
        TaskSpec("M2-T1", "CSV 导出", depends_on=["M1-T3"], allowed_paths=["src/invoice/export_csv.py", "tests/test_export_totals.py"], verify_cmd=CMD[1]),
        TaskSpec("M2-T2", "PDF 导出（标准库实现，含中文字体回退）", tier=TaskTier.CRITICAL, assignee_role="critical_executor", depends_on=["M1-T3"], allowed_paths=["src/invoice/export_pdf.py"], verify_cmd=CMD[1]),
        TaskSpec("M2-T3", "核对导出后读回的金额", depends_on=["M2-T1", "M2-T2"], allowed_paths=["tests/integration/test_roundtrip_export_with_multi_currency_and_discounts.py"], verify_cmd=CMD[3]),
    ]),
    MilestoneSpec("M3", "导出页面", gate_commands=[CMD[2]], tasks=[
        TaskSpec("M3-T1", "导出对话框", depends_on=["M2-T3"], allowed_paths=["web/src/ExportDialog.tsx"], verify_cmd=CMD[2]),
        TaskSpec("M3-T2", "进度与错误提示", depends_on=["M3-T1"], allowed_paths=["web/src/ExportProgress.tsx"], verify_cmd=CMD[2]),
    ]),
], summary="三个里程碑：先定字段，再做导出，最后接页面。")

def gate(store, ws, rid, tid, mid, cmd, code, n=1, out=None):
    key = f"task-{tid}-aud-{n}"
    store.log_event(rid, "gate_started", task_id=tid, milestone_id=mid, payload={"scope": "task", "target_id": tid, "index": 1, "total": 1, "command": cmd, "timeout_sec": 600, "log_key": key})
    out = out or ("----------------------------------------------------------------------\nRan 20 tests in 3.42s\n\nOK\n" if code == 0 else "FAIL: test_discounted_amounts_survive_a_roundtrip\nAssertionError: Decimal('1099') != Decimal('1100')\n\nRan 20 tests in 4.10s\n\nFAILED (failures=1)\n")
    log = run_directory(ws, rid) / "gates" / f"{key}.log"; log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(f"{out}\n[vibebaton] gate exit {code} after 4.1s\n".encode())
    evidence.record_gate_receipts(store, rid, "task", tid, [GateCommandResult(cmd, code == 0, code, out, "", 4.1)], task_id=tid, milestone_id=mid)

def call(store, ws, rid, role, prov, model, tid, mid, done=True, key=None, sec=312.0, live=None, purpose=None):
    key = key or f"{tid or mid or 'plan'}_{role}"
    cid = f"{rid[-6:]}-{key}"
    meta = {"artifact_key": key, "call_id": cid, "role": role, "provider": prov, "model": model, "target_id": tid or mid}
    if purpose: meta["purpose"] = purpose
    store.log_event(rid, "role_invoked", actor=f"{role}:{model}", task_id=tid, milestone_id=mid, message=f"Invoking {role} ({prov}/{model})", payload=meta)
    if live:
        f = run_directory(ws, rid) / "live" / f"{key}.log"; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(live, encoding="utf-8")
    if done:
        store.log_event(rid, "role_completed", actor=f"{role}:{model}", task_id=tid, milestone_id=mid, payload={**meta, "status": "ok", "exit_code": 0, "duration_sec": sec, "usage": {"prompt_tokens": 182345, "completion_tokens": 9120}, "cost_usd": 0.42})

def pass_milestone(ws, rid, mid):
    """演示没有真实的里程碑交付，正式接口会拒绝，所以直接写状态。"""
    import sqlite3
    c = sqlite3.connect(ws / ".baton/state.sqlite"); c.execute("UPDATE milestones SET status='PASSED' WHERE run_id=? AND id=?", (rid, mid)); c.commit(); c.close()

def passed(store, ws, rid, upto):
    n = 0
    call(store, ws, rid, "tactical_planner", "claude_sub", "claude-opus-5-6@high", None, None, sec=188)
    for m in PLAN.milestones:
        for t in m.tasks:
            if n >= upto: return
            n += 1
            role = str(t.assignee_role); prov, model = (("codex_sub", "gpt-6.3-astra@medium") if role == "critical_executor" else ("opencode_cli", "deepseek-v4.1-flash@max"))
            call(store, ws, rid, role, prov, model, t.id, m.id)
            store.log_event(rid, "task_changes", task_id=t.id, milestone_id=m.id, payload={"changed_files": list(t.allowed_paths)})
            gate(store, ws, rid, t.id, m.id, t.verify_cmd, 0)
            call(store, ws, rid, "micro_orchestrator", "agy_sub", "gemini-4-neon@high", t.id, m.id, sec=64, purpose="review")
            store.update_task(rid, t.id, status=TaskStatus.PASSED, attempts=1, last_provider=prov, last_model=model) if False else store.update_task(rid, t.id, status=TaskStatus.PASSED, attempts=1)
            store.log_event(rid, "task_passed", task_id=t.id, milestone_id=m.id)  # 画布据此把走过的线画成实线
        if n <= upto: pass_milestone(ws, rid, m.id)

def force(ws, rid, status, summary):
    import sqlite3
    c = sqlite3.connect(ws / ".baton/state.sqlite"); c.execute("UPDATE runs SET status=?, summary=? WHERE id=?", (status, summary, rid)); c.commit(); c.close()

def legacy_contract(ws, rid):
    """演示运行没有逐条审核凭据，按旧版运行记录，合入时只查门禁和 Git。"""
    import sqlite3
    c = sqlite3.connect(ws / ".baton/state.sqlite")
    eid, text = c.execute("SELECT id, payload_json FROM events WHERE run_id=? AND kind='run_created' ORDER BY id LIMIT 1", (rid,)).fetchone()
    payload = json.loads(text); payload.pop("repair_contract", None)
    c.execute("UPDATE events SET payload_json=? WHERE id=?", (json.dumps(payload), eid)); c.commit(); c.close()

def stretch(ws):
    """演示记录是几秒内写完的，按比例往前拉开，让耗时和时间线像真的跑了一个半小时。"""
    import sqlite3
    c, now = sqlite3.connect(ws / ".baton/state.sqlite"), time.time()
    factor = 5400 / (now - c.execute("SELECT MIN(created_at) FROM runs").fetchone()[0])
    for table, columns in {"runs": ("created_at", "updated_at", "finished_at"), "milestones": ("created_at", "updated_at"), "tasks": ("created_at", "updated_at"), "events": ("created_at",)}.items():
        for column in columns:
            c.execute(f"UPDATE {table} SET {column} = ? - (? - {column}) * ? WHERE {column} IS NOT NULL", (now, now, factor))
    c.commit(); c.close()

def write(ws, files):
    for p, text in files.items():
        (ws / p).parent.mkdir(parents=True, exist_ok=True); (ws / p).write_text(text, encoding="utf-8", newline="\n")

EXTRA = ["python -m unittest -q tests.test_tax_rules", "python -m unittest -q tests.test_statement_footer", "npm --prefix web run lint", "npm --prefix web run test -- --run src/export", "python -m unittest -q tests.integration.test_pdf_font_fallback", "ruff check src tests", "mypy src/invoice", "python scripts/check_links.py docs"]

def finish(store, ws, r):
    # 验收条件没有点名的检查，列在「运行级回执」里；最后一条没通过
    for n, cmd in enumerate(EXTRA): gate(store, ws, r, "M3-T1", "M3", cmd, int(n == len(EXTRA) - 1), 20 + n)
    git(ws, "checkout", "-qB", f"baton/runs/{r}")
    for t in [t for m in PLAN.milestones for t in m.tasks]:
        write(ws, TASK_FILES[t.id])
        git(ws, "add", "."); git(ws, "commit", "-qm", f"{t.id} {t.title}")
    rs = git(ws, "rev-parse", "HEAD").decode().strip(); git(ws, "checkout", "-q", "main")
    legacy_contract(ws, r); store.set_run_result_sha(r, rs); force(ws, r, "READY_FOR_FINAL_GATE", "全部里程碑通过，等待验收")

def advance(ws, r):
    """把「施工中」场景往前推一步：完成正在做的任务，再开始下一个；全部完成后进入验收。"""
    store = StateStore(ws / ".baton/state.sqlite", workspace=ws)
    if str(store.get_run(r)["status"]) != "RUNNING": return
    status = {t["id"]: str(t["status"]) for t in store.get_tasks(r)}
    tasks = [(m, t) for m in PLAN.milestones for t in m.tasks]
    busy = next(((m, t) for m, t in tasks if status[t.id] in ("RUNNING", "GATE_CHECKING")), None)
    def model(t): return ("codex_sub", "gpt-6.3-astra@medium") if str(t.assignee_role) == "critical_executor" else ("opencode_cli", "deepseek-v4.1-flash@max")
    if busy:
        m, t = busy
        store.log_event(r, "task_changes", task_id=t.id, milestone_id=m.id, payload={"changed_files": list(t.allowed_paths)})
        gate(store, ws, r, t.id, m.id, t.verify_cmd, 0, n=9)
        call(store, ws, r, str(t.assignee_role), *model(t), t.id, m.id)
        store.update_task(r, t.id, status=TaskStatus.PASSED, attempts=1); status[t.id] = "PASSED"
        store.log_event(r, "task_passed", task_id=t.id, milestone_id=m.id)
        if all(status[x.id] == "PASSED" for x in m.tasks): pass_milestone(ws, r, m.id)
    if any(v in ("RUNNING", "GATE_CHECKING") for v in status.values()): return
    ready = next(((m, t) for m, t in tasks if status[t.id] == "PENDING" and all(status[d] == "PASSED" for d in t.depends_on)), None)
    if ready:
        m, t = ready
        store.update_milestone(r, m.id, TaskStatus.RUNNING); store.update_task(r, t.id, status=TaskStatus.RUNNING, attempts=1)
        call(store, ws, r, str(t.assignee_role), *model(t), t.id, m.id, done=False, purpose="task_execute", live=json.dumps({"type": "item.completed", "item": {"id": "m0", "type": "agent_message", "text": f"开始处理：{t.title}"}}, ensure_ascii=False) + "\n")
    elif all(v == "PASSED" for v in status.values()):
        finish(store, ws, r)

def seed(ws):
    ws.mkdir(parents=True)
    (ws / ".baton").mkdir()
    (ws / ".baton/00_RFC.md").write_text(RFC, encoding="utf-8")
    cfg = (ROOT / "baton.example.toml").read_text(encoding="utf-8").replace("prevent_sleep_windows = true", "prevent_sleep_windows = false")
    (ws / ".baton/baton.toml").write_text(cfg + "\n[notifications]\nenabled = false\nquiet_hours_enabled = true\n[pricing]\nauto_sync = false\n", encoding="utf-8")
    write(ws, BASE)
    git(ws, "init", "-q", "-b", "main"); git(ws, "add", "."); git(ws, "commit", "-qm", "init")
    store = StateStore(ws / ".baton/state.sqlite", workspace=ws)
    ids = {k: f"run-20261221-{h}-{x}" for k, h, x in (("completed", "090001", "c0ffee"), ("waiting", "100002", "a115ed"), ("two", "103002", "2dec1d"), ("ready", "110003", "5e1ec7"), ("running", "120004", "b011d0"), ("failed", "130005", "fa11ed"), ("paused", "111003", "9a05ed"))}
    ids = {k: v for k, v in ids.items() if k in ("completed", scene)}
    sha = git(ws, "rev-parse", "HEAD").decode().strip()
    for r in ids.values():
        store.create_run(ws, ws / ".baton/00_RFC.md", run_id=r)
        store.register_plan(r, PLAN)
    for r in ids.values():
        store.set_run_lineage(r, parent_run_id=None, base_ref="main", start_sha=sha)
        git(ws, "branch", f"baton/runs/{r}", sha)  # 恢复运行时会核对这个分支
    # 完成
    r = ids["completed"]; passed(store, ws, r, 99); store.set_run_result_sha(r, sha)
    store.log_event(r, "final_gate_approved", actor="human", message="ok", payload={"base_branch": "main", "pre_merge_head": sha, "merged_commit": sha})
    store.update_run_status(r, RunStatus.COMPLETED, summary="已合入 main")
    # 待签收：真实差异
    for key in ("ready", "paused"):
        if key in ids:
            r = ids[key]; passed(store, ws, r, 99)
            finish(store, ws, r)
            if key == "paused": force(ws, r, "PAUSED", "验收前暂停")
    # 运行中
    if "running" in ids:
        r = ids["running"]; passed(store, ws, r, 3)
        force(ws, r, "RUNNING", "正在导出")
        store.update_milestone(r, "M2", TaskStatus.RUNNING)
        store.update_task(r, "M2-T1", status=TaskStatus.GATE_CHECKING, attempts=2); store.update_task(r, "M2-T2", status=TaskStatus.RUNNING, attempts=1)
        live = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in [{"type": "thread.started", "thread_id": "t"}] + [x for i in range(30) for x in (
            {"type": "item.completed", "item": {"id": f"c{i}", "type": "command_execution", "command": f"rg -n \"font\" src/invoice --max-count {i}", "exit_code": 0, "aggregated_output": "ok"}},
            {"type": "item.completed", "item": {"id": f"m{i}", "type": "agent_message", "text": f"第 {i+1} 步：检查 PDF 页脚的合计行，确认折扣明细在各币种下对齐。"}})])
        call(store, ws, r, "critical_executor", "codex_sub", "gpt-6.3-astra@medium", "M2-T2", "M2", done=False, live=live, purpose="task_execute")
        call(store, ws, r, "bulk_worker", "opencode_cli", "deepseek-v4.1-flash@max", "M2-T1", "M2")
        gate(store, ws, r, "M2-T1", "M2", CMD[1], 1)
        store.log_event(r, "gate_started", task_id="M2-T1", milestone_id="M2", payload={"scope": "task", "target_id": "M2-T1", "index": 1, "total": 1, "command": CMD[1], "timeout_sec": 600, "log_key": "task-M2-T1-aud-2"})
    # 等待决策
    if "waiting" in ids:
        r = ids["waiting"]; passed(store, ws, r, 4)
        force(ws, r, "RUNNING", ""); store.update_milestone(r, "M2", TaskStatus.RUNNING)
        store.open_decision(r, "task_scope_amendment", "M2", "M2-T2", None, prompt="任务需要修改 src/invoice/fonts/fallback_table.py，它不在允许范围内。是否放行这个文件？")
        store.open_decision(r, "milestone_signoff", "M1", None, sha, prompt="M1 已通过门禁和评审，是否继续？")
    # 两个任务同时等待
    if "two" in ids:
        r = ids["two"]; passed(store, ws, r, 3)
        force(ws, r, "RUNNING", ""); store.update_milestone(r, "M2", TaskStatus.RUNNING)
        store.open_decision(r, "task_scope_amendment", "M2", "M2-T2", None, prompt="任务需要修改 src/invoice/fonts/fallback_table.py，它不在允许范围内。是否放行这个文件？")
        store.open_decision(r, "task_scope_amendment", "M2", "M2-T1", None, prompt="M2-T1 想删除 tests/test_export_totals.py 里的 3 个旧用例。是否放行？")
    # 失败
    if "failed" in ids:
        r = ids["failed"]; passed(store, ws, r, 5)
        call(store, ws, r, "bulk_worker", "opencode_cli", "deepseek-v4.1-flash@max", "M2-T3", "M2")
        gate(store, ws, r, "M2-T3", "M2", CMD[3], 1)
        store.update_task(r, "M2-T3", status=TaskStatus.FAILED, attempts=3, last_error="Verification gate failed: AssertionError: 1099 != 1100")
        store.update_milestone(r, "M2", TaskStatus.FAILED); store.update_run_status(r, RunStatus.FAILED, summary="读回金额不一致")
        cause = "日元没有小数位，折扣后的金额应四舍五入到 1100，当前实现直接截断成了 1099。"
        code = Path(p16.__file__).read_text(encoding="utf-8").replace("The round-trip check found a different invoice total.", cause)
        exec(compile(code, p16.__file__, "exec"), p16.__dict__); p16.TASK_ID = "M2-T3"; p16.record_diagnosis(store, ws, r)
    stretch(ws)
    s = guided_session.default_session(); s["workspace_path"] = str(ws)
    if scene in ids: s.update(active_stage="signoff" if scene in ("ready", "paused") else "build", active_run_id=ids[scene])
    if scene in ids: s["brainstorm"]["latest_rfc_draft"] = RFC  # 「要求修改」需要这次运行的蓝图草稿
    if scene == "blueprint":  # 一段已经问完的对话，可以直接看气泡、清单和开工准备
        goal, answers = "给发票工具加上按币种导出 PDF 的功能，折扣明细在每个币种下都要对齐", ["财务同事", "先做一个最小能用的版本", "不要引入新的依赖", "跑一遍项目现有的自动测试"]
        asks = ["这个东西主要给谁用？", "这一次先做到什么程度？", "有没有不能动的东西？比如不能改的文件、不能加的新依赖。", "做完以后，怎么确认它真的好了？", "该问的都问完了。看看右边的蓝图，没问题就可以开工了。"]
        s["active_stage"] = "blueprint"
        team = {"brainstorm_and_final_gate": "agy_sub:gemini-4-carbon@medium", "tactical_planner": "claude_sub:claude-opus-5-5@medium", "milestone_reviewer": "claude_sub:claude-opus-5-5@medium",
                "micro_orchestrator": "codex_sub:gpt-6.2-sol@high", "critical_executor": "codex_sub:gpt-6.2-sol@high", "bulk_worker": "opencode_cli:deepseek-v4.1-flash@max"}
        lineup = {"roles": {k: v.split(":")[0] for k, v in team.items()}, "model_overrides": team, **{'budget': 'balanced', 'size': 'medium'}}
        s["workflow"].update(mode="overnight", lineup=lineup)
        checklist = [{"id": i, "status": "clear", "value": v} for i, v in zip(("what", "who", "scope", "limits", "done"), [goal, *answers])]
        turn = {"reply": asks[-1], "rfc_markdown": RFC, "provider_used": None, "offline": True, "error": None, "guide": {"question": "", "options": [], "checklist": checklist},
                "blueprint": {"title": goal, "summary": "", "deliverables": [], "touched_areas": [], "verification_plan": [], "readiness_score": 100, "ready_to_launch": True},
                "recommendation": {"lineup": lineup, **{'mode': 'overnight', 'preset': None, 'size': 'medium', 'reason_code': 'medium_relay', 'explanation_key': 'workflow.medium_relay', 'fallback': False, 'size_changed': None, 'explanation_codes': ['size_estimated', 'medium_relay'], 'substitutions': [], 'missing_panelists': [], 'effort_changes': [], 'panelists': [{'id': 'ux_copy', 'perspective': 'UX & Copy', 'provider': 'claude_sub', 'model': 'claude-fable-5-2@medium'}, {'id': 'visual_structure', 'perspective': 'Visual & Structure', 'provider': 'agy_sub', 'model': 'gemini-4-carbon@medium'}, {'id': 'source_safety', 'perspective': 'Source & Safety', 'provider': 'codex_sub', 'model': 'gpt-6.2-astra@medium'}], 'panel_blocked': None, 'panel_ranking_as_of': None, 'panel_synthesizer': None, 'flow': 'full', 'flow_reason': 'size_not_small'}}}
        s["brainstorm"].update(
            guided_turn_snapshot=json.dumps(turn, ensure_ascii=False), messages=[m for said, ask in zip([goal, *answers], asks) for m in ({"role": "user", "content": said}, {"role": "assistant", "content": f"记下了，蓝图已更新。\n\n{ask}"})],
            checklist=checklist, latest_rfc_draft=RFC)
    guided_session.save_session(ws, s)
    return ids

LONG = "当前有一次运行失败，另有两件事等你处理。\n\n## 失败原因\n\n`M2-T3` 的读回校验失败，日元折扣的舍入差了 1。\n\n| 币种 | 期望 | 实际 |\n| --- | ---: | ---: |\n| JPY | 1100 | 1099 |\n| USD | 11.00 | 11.00 |\n\n```python\ndef round_minor(amount, currency):\n    return amount.quantize(MINOR[currency], rounding=ROUND_HALF_UP)\n```\n\n1. 先看 `src/invoice/discount.py` 的舍入。\n2. 修好后重试这个任务。\n\n页面上的红字和校验程序不用动：\n\n```css\n#total .late { color: #c0392b; margin: 0 4px; }\n```\n\n```c\n#include <stdio.h>\nint main(void) { return printf(\"%d\\n\", 1100); }\n```\n"
PERSONA = "（示例环境的模拟回复，不调用真实模型）\n\n`M2-T3` 没过，是**日元舍入**的问题：门禁读回 1099，期望 1100。\n\n`src/invoice/discount.py` 直接截断了小数，改成四舍五入后重跑这个任务即可，其他币种不受影响。"
def http(*, messages, tools=(), on_delta=None, cancel_token=None, **k):
    if len(messages) == 2 and "只使用给出的事实" in str(messages[0].content) or "using only the facts given" in str(messages[0].content):
        time.sleep(1.2); return TransportResult(text=PERSONA, finish_reason="stop")
    if on_delta:
        for i in range(0, len(LONG), 24):
            on_delta(LONG[i:i+24]); time.sleep(.03)
    return TransportResult(text=LONG, finish_reason="stop")

real_env = dict(os.environ)
def pick_folder(*args):
    """演示用的用户目录里没有桌面等文件夹，系统的选文件夹窗口会报「位置不可用」，所以用真实环境另开进程来选。"""
    code = "import sys;from pathlib import Path;from vibebaton.web_server import _pick_workspace_directory as f;print(f(Path(sys.argv[1]),*sys.argv[2:]) or '')"
    done = subprocess.run([sys.executable, "-c", code, *map(str, args)], env={**real_env, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout.strip() or None

home = run_dir / "home"; isolate_home(home)
os.environ.update({"VIBEBATON_DISABLE_MODEL_SYNC": "1", "VIBEBATON_OFFLINE_BRAINSTORM": "1"})
resume = (run_dir / "server.json").is_file()  # 断开后重连：沿用原来的数据
local = home / ".vibebaton"; local.mkdir(parents=True, exist_ok=True)
cred = local / "credentials.json"
if not resume: cred.write_text("{}\n", encoding="utf-8")
drivers = json.loads((ROOT / "presets/cli_registry.json").read_text(encoding="utf-8"))["drivers"]
def entry(d):
    st = "ready" if d["id"] in READY else "installed_unauthenticated" if d["id"] == "gemini" else "missing"
    return {"id": d["id"], "status": st, "binary_path": str(local / d["id"]) if st != "missing" else None, "version": "1.2.3" if st != "missing" else None, "prereq_missing": [], "reason_en": {"ready": "Installed and signed in", "missing": "Not installed"}.get(st, "Installed but not signed in"), "reason_zh": {"ready": "已安装并登录", "missing": "未安装"}.get(st, "已安装，未登录")}
def seed_usage(path):
    """助手用量的示例记录：多个模型、两个项目，分布在最近两个月。"""
    from datetime import datetime, timedelta, timezone
    now, rows = datetime.now(timezone.utc), []
    for provider, model, calls, days, prompt, output, cost in (
        ("claude_sub", "claude-opus-5-6", 14, 6, 21400, 1850, None), ("codex_sub", "gpt-6.3-astra", 22, 25, 12800, 960, 0.041),
        ("deepseek_http", "deepseek-v4.1-flash", 37, 28, 5200, 610, 0.0012), ("agy_sub", "gemini-4-neon", 9, 58, 8600, 720, None)):
        for i in range(calls):
            rows.append({"time": (now - timedelta(days=days * i / calls)).isoformat(), "channel": "api" if cost else "cli", "provider": provider, "model": model,
                         "tokens": {"prompt_tokens": prompt + i * 131, "completion_tokens": output + i * 17}, "reported_cost_usd": cost, "stopped": False, "workspace": "ab"[i % 2]})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
def seed_pricing(path):
    """模型单价的示例缓存：5,214 个型号，名字照公开价目表的写法拼出，价格按规则算。"""
    hosts = ("", "azure/", "bedrock/", "vertex_ai/", "openrouter/", "together_ai/", "fireworks_ai/", "groq/", "deepinfra/", "replicate/", "databricks/")
    families = ("claude-opus", "claude-sonnet", "claude-haiku", "gpt", "gpt-mini", "gemini-pro", "gemini-flash", "deepseek-chat", "qwen-coder", "glm", "kimi", "llama", "mistral-large", "command-r", "grok")
    models = {}
    for index in range(5214):
        family, host, revision = index % 15, index // 15 % 11, index // 165
        rate = round((0.1 + (family * 7 + host * 3) % 23 * 0.35) * (1 + revision * 0.02), 2)
        models[f"{hosts[host]}{families[family]}-{1 + revision % 6}.{revision % 5}-20{24 + revision % 3}{1 + revision % 12:02d}15"] = {
            "input_per_1m": rate, "cached_input_per_1m": round(rate / 10, 2), "output_per_1m": round(rate * 5, 2)}
    path.write_text(json.dumps({"fetched_at": time.time() - 3600, "source_url": "", "models": models}), encoding="utf-8")
scan = {"drivers": [entry(d) for d in drivers], "http_api_keys_present": [], "scanned_at": time.time()}
settings = local / "assistant_config.json"
ids = {}
if resume:
    ws = run_dir / ("my new project" if scene == "fresh" else "invoice-studio"); ids = json.loads((run_dir / "server.json").read_text(encoding="utf-8"))["runs"]
elif scene == "fresh":
    ws = run_dir / "my new project"; ws.mkdir(parents=True)
else:
    ws = run_dir / "invoice-studio"; ids = seed(ws); assistant_config.save(fixture_config("tools"), settings)
    (run_dir / "second-project").mkdir(); seed_usage(local / "assistant_usage.jsonl"); seed_pricing(local / "pricing_cache.json")
from vibebaton import web_server
class Handler(web_server._CanvasRequestHandler):
    """只给审核页用：允许被本机的审核页嵌入。产品本身禁止嵌入。"""
    def send_header(self, name, value):
        if name in ("X-Frame-Options", "Content-Security-Policy"): return
        super().send_header(name, value)

with (patch.object(web_server, "_CanvasRequestHandler", Handler), patch.object(web_server, "_pick_workspace_directory", pick_folder), patch.object(Path, "home", return_value=home), patch.object(cli_registry, "scan_host_clis", return_value=scan),
      patch.object(web_assistant, "_custom_models", return_value=[{"id": MODEL, "label": MODEL, "efforts": []}]),
      patch.object(web_assistant, "chat_completions", http),
      create_server(ws, port=port, static_dir=DIST, credentials_path=cred, assistant_config_path=settings, assistant_profile_path=local / "profile.json", provider_probe=ready_provider,
                    daemon_spawner=lambda *a: os.getpid()) as server):
    (run_dir / "server.json").write_text(json.dumps({"origin": f"http://127.0.0.1:{port}", "runs": ids, "pid": os.getpid()}), encoding="utf-8")
    print("ready", ids, flush=True)
    def control():
        """审核页通过标准输入发指令；审核页退出后管道关闭，本进程跟着退出。"""
        import traceback
        for line in commands:
            try:
                if line.strip() == "advance" and scene in ids: advance(ws, ids[scene])
            except Exception: traceback.print_exc()
        os._exit(0)
    if os.environ.get("VB_REVIEW_PIPE"):
        # git 等子进程会继承标准输入，和这里的读取互相卡住，所以先换成空设备。
        commands = os.fdopen(os.dup(0), encoding="utf-8"); os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        import threading; threading.Thread(target=control, daemon=True).start()
    server.serve_forever()
