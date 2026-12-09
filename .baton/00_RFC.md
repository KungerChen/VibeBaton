# VibeBaton Studio Workbench, Phase 18: 人工介入次数

- **状态**：已立项生效（2026-12-08，用户对草稿回复「按推荐立项」，文末各项全部取推荐值，见「已拍板决策」，待复核）。立项前经两轮对抗复核（第一轮 16 处，第二轮 10 处应修与若干小问题）。Phase 17 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P17.md](../docs/RFC_STUDIO_WORKBENCH_P17.md)。
- **来源**：`docs/NEXT_STEPS_ANALYSIS.md` 推荐的第 4 项。Phase 17 已经让运行更少需要人兜底，这一期给出一个结果指标，用来衡量这件事有没有做到、以后有没有退步。
- **代码事实**：按 2026-12-08 的 `main`（`d8a3ea7`）核对，行号会漂移，以符号名为准。

### 动机

VibeBaton 的价值是「交一份 RFC，中途尽量不用人管」。目前没有任何地方告诉用户：这次运行中途要他动了几次手。晨报和签收页只有「人工批准」一个数，而且只算批准，不算驳回、失败重试、恢复和扩大写入范围；战报完全没有这类数字。

按下文口径用现有事件回算（复核员独立重算一致），最近四期的人工介入次数（不含终审签收）是：

| 运行 | 决策（含并入的扩权） | 失败处置 | 单独的运行控制 | 合计 | 引擎外操作（本期看不见） |
| --- | --- | --- | --- | --- | --- |
| P14 `e4dcb6` | 1 | 5 | 2 | **8** | 3 次手工修复提交 |
| P15 `9e16dc` | 3 | 1 | 0 | **4** | 手改计划文件 |
| P16 `550a27` | 4 | 0 | 0 | **4** | — |
| P17 `8c6418` | 1 | 0 | 0 | **1** | — |

注：`actor=human` 表示经人工通道写入的事件，不区分真人与代理操作者。P14–P17 的扩权与批准不少是 AI 操作者在用户授权期间按推荐值处理的，仍计为人工介入。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 人工事件写入点 | `human_decision`（批准、驳回、要求修改）、`failure_retried`、`run_resumed`/`run_paused`（Web 控制端点与助手的 pause/resume 都走 `_post_run_control_locked`）、`manual_escalation`、`revision_requested`、`final_gate_approved`、`final_gate_rolled_back`、`lineage_rolled_back`、`approval_policy_updated`（`run_baseline` 与 `run_ephemeral` 在 explicit 来源时都记 human）、`task_scope_extended`（产品代码只由 `retry_failed_run` 写；P14–P17 里随决策出现的扩权是会话临时脚本 `widen_and_approve.py` 直接写的，规则 1 的单元测试用 `store.log_event` 构造这类事件） | `db.py` `_consume_decision_in_conn`、`record_human_decision`、`retry_failed_run`、`_log_approval_policy_in_conn`；`web_server.py` 各控制端点；`assistant_actions_run.py` |
| 重试的关联字段 | `retry_failed_run` 在一个事务里写扩展事件与 `failure_retried`，后者 `payload.applied` 带 `scope_extension_event_id`、`gate_timeout_event_id`；随后的 `run_resumed` 是另一次写入 | `db.py` `retry_failed_run`；`web_server.py` 画布重试端点 |
| actor 不准的地方 | 人触发的「停止并重新规划」经 `engine.py` `stop_run_for_replan` 调 `db.py` `complete_run_stop`，裸 INSERT 没填 actor（默认 engine）；MCP `baton_control` 的 pause/resume 不写任何事件 | `db.py` `complete_run_stop`；`mcp_server.py` `baton_control` |
| 旧 actor | `human_resolved` 的 actor 是 `L0 (Gemini)`，`plan_amendment_resolved` 是 `l0_gatekeeper`（都是模型）；早期有 2 条 actor 为 human 的 `run_completed`（早期终审签收） | 状态库实查 |
| 自动恢复 | `task_step_up`、`task_escalated`、`role_fallback`、`milestone_fix_*`、`merge_conflict_resolved`、`auto_approved`（policy）、`failure_retried` 中 `source=auto_apply` 的记录 | `engine.py`、`db.py` 对应写入点 |
| 晨报 | `derive_briefing` 按阅读游标统计窗口内事件，已有 `human_approvals`、`policy_auto_handled`；`counts` 必须满足 `sum(counts.values()) == event_count`（`test_briefing_api.py`、`test_approval_policy_report.py`、`test_failure_projection.py`、`test_limit_circuit_breaker.py` 四处） | `report.py` `derive_briefing` |
| 战报 | `generate_battle_report` 按整个运行统计，没有人工相关的行；`tests/test_allocation.py` 逐字节比对的旧输出只有 engine 事件 | `report.py` `generate_battle_report`、`_build_en_report`、`_build_zh_report`、`_smart_allocation_summary` |
| 签收页取数 | 没有单独的签收 API：签收页读 `GET /api/runs/{id}`（`loadSignOffLineage`），响应由 `_run_snapshot` 生成，SSE 快照也用它；其键集合被 `test_web_server.py`（两处）与 `test_limits_api.py`（一处）钉死 | `web_server.py` `_run_snapshot`；`GuidedSignOffPanel.tsx` |
| 状态库 | `.baton/state.sqlite` 不入库（`.gitignore`），施工工作树里拿不到 | `.gitignore` |

## Goals

1. **一个后端统一的口径**：新增纯函数 `count_human_interventions(events, *, since_event_id=None)`，只读事件，Python 一处实现；晨报、战报、签收页都用它。新指标不在前端计算（前端现有的 `signOffApprovalActivity` 保持原样）。
  入参：`store.get_events` 的行（读 `payload_json`）；也接受已解析的 `payload` 字典，两者都有时以 `payload` 为准。夹具测试直接传夹具事件。
2. **三处显示**：签收页 KPI 加一格「人工介入」；战报增加小节「人工介入」；晨报每个运行显示其窗口内的人工介入次数。
3. **补齐两处漏记**：MCP 的 pause/resume 写 `run_paused`/`run_resumed`（actor human）；`complete_run_stop` 写入的 `run_stopped_for_replan` 记 actor human。

## Constraints

### 口径

- **只认** `actor` 为 `human` 或 `operator`（`operator` 只见于外部脚本写入的早期事件），且 `payload.source` 不是 `policy`、`policy_apply`、`auto_apply` 的事件。`human_resolved`、`plan_amended`、`plan_amendment_resolved` 一律不计；不在下列 1–6 类里的 human 事件（如 `milestone_signoff_recorded`）一律不计。
- **术语**：下文「人工事件」指满足上一条的任何事件，包括不计数的种类（如 `failure_chat_turn`、`criterion_binding_confirmed`、`final_gate_approved`）；「下一条人工事件」是在人工事件序列里按 id 紧随的一条，中间的 engine 或模型事件跳过。
- **排序与配对**：全部按 `events.id` 排序，不用 `created_at`。先执行规则 2，再执行规则 1。
  1. **决策**：每条 `human_decision` 计 1 次（批准、驳回、要求修改都算）。一条 human `task_scope_extended`（且不是任何 `failure_retried.payload.applied.scope_extension_event_id` 指向的事件），如果按 id 排序它之后的下一条人工事件是 `human_decision`，就并入这次决策，不要求同一任务。
  2. **失败处置**：每条 `failure_retried` 计 1 次。并入其 `payload.applied` 指向的扩展事件；按 id 排序，它之后的下一条人工事件如果是 `run_resumed`，也并入。
  3. **运行控制**：未被并入的 `run_paused`、`run_resumed` 各计 1 次（一次暂停和随后的恢复计 2 次），`manual_escalation`、`run_stopped_for_replan` 各计 1 次。
  4. **改动结果**：`revision_requested`、`final_gate_rolled_back`、`lineage_rolled_back` 各计 1 次。`revision_requested` 记在父运行上，子运行的计数里看不到；先「停止并重新规划」再「要求修改」会计 2 次。
  5. **策略修改**：只计 `scope=run_baseline` 且 `version>1` 的 human `approval_policy_updated`（发车时显式指定的 v1 不计；随决策产生的 `run_ephemeral` 记录不另计，「同类自动批准」点一次只算一次）。
  6. **未并入的扩权**：没被规则 1、2 并入的 human `task_scope_extended` 各计 1 次。
- **不计**：`final_gate_approved`（另列 `required_signoffs`；早期 actor 为 human 的 `run_completed` 也计入 `required_signoffs`）、`criterion_binding_confirmed`（发车前设置）、`failure_chat_turn`（只问不改）、自动恢复全部、`waiting_human_decision` 等「引擎请人」的事件。
- **返回值**：`{"total": int, "by_category": {"decision", "failure_action", "run_control", "outcome", "policy", "scope_extension"}: int, "required_signoffs": int}`，六个键始终都在。
- **范围**：签收页与战报按整个运行统计；晨报在 `derive_briefing` 已取到的整段运行历史上配对，只统计主事件 id 大于阅读游标 `since.event_id` 的介入（避免游标前的重试与游标后的恢复被拆开）；主事件指并入组里的 `human_decision` 或 `failure_retried`，未并入的事件就是它自己；`required_signoffs` 同样按 id 大于 `since_event_id` 过滤。子运行先按单个运行统计，不沿链累加。
- **看不见的部分如实写明**：引擎外的手工提交、手改计划文件不计入；三处显示都附一句「不含引擎外的手工修改」，英文 `Excludes manual changes made outside the engine`。

### 输出

- **签收页**：`_run_snapshot` 新增顶层键 `human_interventions`（整运行，即上述返回值）；签收页 KPI 一格显示 `total`，其下 `kpi-note` 常显非零分类与「终审签收 k 次」。无运行时（`run_id` 为空或不存在）快照不变、不含该键（TypedDict 用 `NotRequired`）。前端类型 `human_interventions?:` 为可选；`SignOffLineage` 新增可选字段，由 `loadSignOffLineage` 透传。
- **晨报**：每个运行新增字段 `human_interventions`（完整返回值，窗口口径），与 `human_approvals` 同级，**不放进 `counts`**，四处 `sum(counts) == event_count` 不变式不变。
- **战报**：只在 `total > 0` 时输出小节。插入点：`generate_battle_report` 中 `summary_index` 计算之后、`lines.extend(_smart_allocation_summary(...))` 之前，插入 `["", "## 人工介入", "", "- <行文>"]`（英文 `## Human interventions`）；用完整 `events`，不用 `recent_events`。类别为 0 的省略（这是规则，不是输出文字），分隔符 ` · `；k=0 时省略「另有终审签收」整句；英文 N=1 写 `1 human intervention`，k=1 写 `1 required sign-off`。中文标题「人工介入」，行文「人工介入 N 次（决策 a · 失败处置 b · 运行控制 c · 改动结果 d · 策略修改 e · 单独扩权 f）；另有终审签收 k 次。不含引擎外的手工修改。」英文标题 `Human interventions`，行文 `N human interventions (decisions a · failure actions b · run control c · outcomes d · policy changes e · scope extensions f); plus k required sign-offs. Excludes manual changes made outside the engine.`
- **前端文案**：施工者自做中英文案；Gemini 顾问复核在合入后由操作者执行，不作为里程碑验收。

### 既有测试的允许改动（仅限以下几类，其余断言不改）

- (a) `tests/test_web_server.py` 两处与 `tests/test_limits_api.py` 一处对 `GET /api/runs/{id}` 响应键集合的断言，各加入 `human_interventions` 一个键。
- (b) `tests/test_briefing_api.py` 无需改动（它不钉运行条目的键集合）；`EXPECTED_COUNT_KEYS` 不变。
- (c) 前端 `GuidedSignOffPanel.test.ts` 只新增 KPI 用例，现有断言不变。

### 沿用长期约束

纯标准库、中英对称、英文纯 ASCII、Unslop 与令牌契约、每个可见面至多一个主按钮。

## Non-Goals

- 用 git 启发式识别引擎外的手工提交（已验证可行但不可靠：作者都叫 VibeBaton，只能靠提交信息模板与时间圈定）。
- 跨运行的趋势图表或「人工介入随时间变化」页面。
- 「求助次数」（引擎请人介入的次数）的显示。
- 区分真人与代理操作者。
- 子运行沿链累加。

## Architecture & Deliverables

### M1 · 口径与补记

1. `src/vibebaton/interventions.py`：`count_human_interventions`，实现上述排序、配对与类别规则。
2. MCP `baton_control` 的 pause/resume 写事件（actor human），与 Web 端点同序：`store.pause_run`/`resume_run` 成功后、拉起守护进程前写，message 为 `Run {action} requested via MCP`；`complete_run_stop` 的 `run_stopped_for_replan` 记 actor human。
3. 夹具 `tests/fixtures/human_interventions/p14_p17.json`：四个运行的**全部**事件（含 engine 事件，用于验证排除规则），每条只保留 `id, kind, actor, task_id, milestone_id, created_at`，以及载荷里的 `decision, source, scope, version, decision_id, decision_kind, applied, task_ids`；去掉 `message`、`note`、`prompt`、`reason`、`added_paths`；`applied` 只保留 `scope_extension_event_id`、`gate_timeout_event_id`；没有保留键时省略 `payload`。已在立项时由本机状态库生成并提交，施工时只读。夹具里的 `failure_retried` 都没有 `applied`，因此「`applied` 指向的扩展并入」只由单元测试覆盖。
4. 测试 `tests/test_human_interventions.py`：每类各一例；并入规则（跨任务的扩权并入决策、`applied` 指向的扩展与下一条恢复并入重试、`run_ephemeral` 不另计、v1 策略不计）；自动恢复与旧 actor 不计；晨报窗口跨游标配对；扩权与决策之间隔着 engine 事件仍并入、隔着一条 human `failure_chat_turn` 不并入；连续两条扩权再接决策时只有后一条并入；用夹具回算出 8、4、4、1。

### M2 · 三处显示

1. `_run_snapshot` 与 `derive_briefing` 加字段；战报小节按「输出」一节实现。
2. 前端：签收页 KPI 一格、晨报运行块一行；顾问复核见「前端文案」。
3. 测试：签收快照、晨报、战报、前端各自覆盖有与没有人工事件两种情况；战报 `total=0` 时不输出小节。

## Verification & Acceptance Criteria

1. **口径**（`tests/test_human_interventions.py`）：每类计数、配对与排除规则全部符合；夹具回算四个历史运行为 8、4、4、1。
2. **补记**：MCP pause/resume 与 `complete_run_stop` 写出 actor human 的事件。
3. **显示**：签收快照、战报、晨报三处数值与口径函数一致，且都附「不含引擎外的手工修改」；`total=0` 时战报不输出该小节。
4. **兼容**：`counts` 不变式、战报逐字节比对、`signOffApprovalActivity` 现有输出都不变；既有测试只按「允许改动」所列改动。
5. **全量门禁**：Python 全量、前端测试、类型检查与生产构建全部通过。

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已拍板决策（2026-12-08，用户「按推荐立项」，全部取推荐值，待复核）

1. 终审签收算不算介入？**定：不算**，另列「必需签收」。
2. 驳回、要求修改算不算？**定：算**。
3. 扩权与紧随其后的决策、重试与紧随其后的恢复，是否各合并为一次？**定：合并**（按事件顺序就近配对）。
4. 一次暂停加随后的恢复算几次？**定：2 次**（各是一次主动操作）。
5. 「同类自动批准」点一次算几次？**定：1 次**。
6. 引擎外的手工提交要不要用 git 启发式计入？**定：本期不计**，只写明「不含引擎外的手工修改」。
7. MCP 的 pause/resume 补写事件？**定：同意**，改动很小。
8. 代理操作者（如 AI 在授权期间按推荐值批准）算不算人工介入？**定：算**，因为它代表「运行自己没能处理、需要外部介入」。
9. 本期规模：**一期自举施工，M1–M2 两个里程碑**，从 Studio 发车（谱系路径）。
