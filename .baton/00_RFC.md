# VibeBaton Studio · Phase 34b：共享只读查询层、运行级深读与运行级对话

**RFC v1.0 · 基线 `main@6ad89fd8`（Phase 34a 已合入并推送，`.bootstrap-runner` 已更新）**

本期是 Phase 34（Studio 助手第一批）拆分为三小期（34a / 34b / 34c）后的第二期，聚焦「只读分诊更准、助手看得全 Phase 23–28 运行事实、同一次运行内切任务与跨 `tool_tier` 对话不断线」。后续 Phase 34c 负责受控决策卡与恢复卡。

## Goals

1. **共享只读查询层与 `assistant_tools_run.py` 瘦身（M1）**：抽取 `src/vibebaton/run_queries.py` 收拢 `assistant_tools_run.py`（基线 `1,824` 行）与 `web_server.py` 重复的只读运行派生逻辑（不改变既有 HTTP 成功响应顶层键），使 `assistant_tools_run.py` 行数净降。
2. **补齐分诊与运行级只读事实（M1）**：扩展既有 `get_inbox_and_briefing`（严格只读：不推进游标、不清理执行锁）输出四态分诊、同运行全部待决策、`blocked_scope` 与当前失败轮次诊断归属；新增只读 `get_run_facts` 汇总签收证据（`evidence.derive_evidence`）、配额/冷却状态、人工接手状态（`handoff.inspect_handoff`）、节点模型（`diagnosis.node_models`）与统一修复预览摘要（复用 `web_recovery.py` 只读语义）。
3. **拔除 DOM 爬虫与运行级对话（M2）**：移除 `App.tsx:361-385` 的 `querySelector` + `MutationObserver` DOM 爬虫，改为受控状态传递当前运行与选中任务；将 `assistant.py:1376` 会话作用域收口至 `(repo_root, workspace_generation, run_id)`（同运行切任务保留历史、跨 `tool_tier` 连续、预取上下文显式标注当前选中任务）；聊天日志写入 `run_id` 并兼容无 `run_id` 旧日志；提供 3 套确定性只读问答配方；仅在非默认表达风格下追加「先给结论」指令（不动默认提示词基线）。

本期不做：受控决策卡与恢复卡（留 Phase 34c）；修改 `tests/test_assistant_conversation_modes.py` 钉住的默认提示词正文；向远端扩大任何权限。

## Constraints

本期改动全部在隔离工作树 `D:\Projects\VibeBaton-wt-p34b`（分支 `feat/phase34b-run-queries-chat`）中完成，零新增外部依赖，不改动主工作区未提交文件、历史运行记录、预算脚本默认值或已确认的门禁命令。

### 基线与动态体量预算

- **代码基线（`main@6ad89fd8`）**：生产代码 `161,360` 行，测试代码 `203,669` 行，合计 `365,029` 行；`web_server.py` `8,043` 行，`engine.py` `5,335` 行，`assistant_tools_run.py` `1,824` 行，`assistant.py` `1,477` 行；首屏同步 JS gzip9 为 `568,749` 字节。
- **动态预算（用户已批准）**：目标净增 `≤ +500` 行，机器硬限 `+1,000` 行（`python scripts/size_budget.py --base 6ad89fd8 --max-net-total 1000`）。
- **超长文件与主包限制**：`web_server.py` 与 `engine.py` 单期各净增 `≤ 200` 行；`assistant_tools_run.py` 净降；`assistant.py` 保持 `< 1,500` 行；不新增超过 `1,500` 行的生产文件；`web/dist` 首屏同步 JS gzip9 `≤ 595,000` 字节。

### 安全、权限与经验库约束

- **`UI-003`（跨工作区隔离）**：所有只读查询与预取严格绑定当前 `(repo_root, workspace_generation)`；切换运行或工作区时不得把旧工作区/旧运行事实带入新预取。
- **严格只读保证**：`get_inbox_and_briefing` 与 `get_run_facts` 不得推进晨报游标、不得清理或接管执行锁、不得写入任何事件或状态库。
- **默认提示词基线锁**：不得改动被 `tests/test_assistant_conversation_modes.py` 逐字钉住的默认系统提示词正文；「先给结论」仅在用户选择非默认表达风格时追加。
- **前端契约守卫**：新增文案中英文键严格对称，英文纯 ASCII，不出现 `/opencode/i` 字样，不新增裸 `focus:outline-none` 或 `< 12px` 字号，每屏最多 1 个主按钮。
- **顺带收口 Phase 34a 审查小备注**：在 `App.test.ts` 补一条校验 `snapkey` 实际进入哈希路由的断言（如涉及 `App.tsx`）。

### 必须保证

1. `src/vibebaton/run_queries.py` 抽离重复的只读派生逻辑后，`assistant_tools_run.py` 行数严格低于 `1,824` 行，且不破坏既有 HTTP 端点响应顶层键。
2. `get_inbox_and_briefing` 严格只读（游标文件与执行锁零变化），返回四态分诊（`waiting_decision`、`waiting_recovery`、`ready_for_signoff`、`auto_waiting`）、`needs_human`、同运行全部待决策、`blocked_scope` 及 `diagnosis_matches_round`。
3. `get_run_facts` 准确返回证据核对、配额/冷却状态、人工接手状态、节点模型与只读统一修复预览摘要。
4. `App.tsx` 不再包含 `querySelector('.guided-relay__node--selected')` 或 `.node-detail-drawer__task-id` 等 DOM 爬虫代码；当前运行与选中任务通过受控状态传递。
5. 同一运行内切换任务或跨 `tool_tier` 切换均保持会话连续，且新一轮预取上下文显式标注当前选中任务；聊天日志记录 `run_id` 并兼容无 `run_id` 的旧日志。
6. 3 套只读配方零模型开销直到用户点击发送；默认提示词与 `tests/test_assistant_conversation_modes.py` 基线逐字一致。

### 只需接受

1. 旧聊天日志无 `run_id` 时按兼容模式可读，不回填改写历史日志。
2. `get_run_facts` 在缺少仓库 Git 状态或无修复计划时返回结构化 `available: false` / `null` 字段，不抛异常、不伪造数据。

## Milestones

### M1 · 共享只读查询层 `run_queries.py` 与运行级事实工具

1. 新增 `src/vibebaton/run_queries.py`：收拢 `assistant_tools_run.py` 与 `web_server.py` 重复的只读运行摘要、证据、待决策、阻塞范围、配额冷却、人工接手、节点模型、四态分诊与修复预览辅助；`assistant_tools_run.py` 改为委托调用并显著瘦身（`< 1,824` 行）。
2. 扩展 `get_inbox_and_briefing`（保持严格只读，兼容原有 `inbox` / `briefing` / `scope_deferrals` 键），新增 `triage`（四态归类、`needs_human`、同运行全部待决策、`blocked_scope`、`diagnosis_matches_round`）。
3. 新增只读工具 `get_run_facts`（参数 `run_id`），复用 `run_queries.py` 返回 `evidence`、`quotas`、`handoff`、`node_models` 与只读 `recovery_preview`（复用 `web_recovery.py` 语义）。

### M2 · 拔除 DOM 爬虫、运行级对话、3 套配方与「先给结论」

1. 移除 `App.tsx:361-385` DOM 爬虫，在 `GuidedWorkbench.tsx` 新增受控 `onSelectedTaskChange` 回调传入 `assistantStore.setView(...)`。
2. 更新 `assistant.py:1376` 会话作用域为 `(repo_root, workspace_generation, run_id)`（同运行切任务、跨 `tool_tier` 连续；切换工作区或运行仍隔离），预取/当前视图上下文显式标注 `task_id`；`assistant.py` 行数严格保持 `< 1,500`。
3. 聊天日志记录 `run_id`（`assistant_memory.py` / `assistant_export.py` 向后兼容无 `run_id` 旧日志）；新增 3 套确定性只读问答配方（「能否直接合入核对」「当前阻塞与下一步」「失败原因与恢复选项」）；非默认表达风格下追加「先给结论」指令，不动默认提示词基线。

## Verification & Acceptance Criteria

1. **AC01　共享查询层与体积瘦身。** `run_queries.py` 被 `assistant_tools_run.py`（及适用处 `web_server.py`）复用，`assistant_tools_run.py` 行数严格 `< 1,824` 行，既有 HTTP 接口响应顶层键不变。
2. **AC02　严格只读四态分诊。** `get_inbox_and_briefing` 调用前后晨报游标文件与执行锁零变化；正确输出四态归类、`needs_human`、同运行全部待决策（突破每运行 1 条限制）、`blocked_scope` 及 `diagnosis_matches_round`。
3. **AC03　运行级事实工具 `get_run_facts`。** 准确返回证据核对、配额冷却、人工接手状态、节点模型与只读修复预览摘要；缺失时结构化降级且零写操作。
4. **AC04　拔除 DOM 爬虫。** `App.tsx` 不再包含 `.guided-relay__node--selected` 或 `.node-detail-drawer__task-id` 的 `querySelector` 爬虫，受控回调同步 `assistantStore.setView`。
5. **AC05　运行级对话与跨 `tool_tier` 连续性。** 同运行切任务保留历史且新预取标明新 `task_id`；跨 `tool_tier` 切换保留历史；切运行或工作区仍隔离；聊天日志写入 `run_id` 且旧日志无 `run_id` 可读。
6. **AC06　3 套只读配方与「先给结论」。** 3 套配方中英文对称、点击预填不自动发起写操作；非默认表达风格追加「先给结论」，默认提示词与 `tests/test_assistant_conversation_modes.py` 逐字一致。
7. **AC07　质量、体量与包体积门禁。** 五道正式门禁全部通过；`python scripts/size_budget.py --base 6ad89fd8 --max-net-total 1000` 通过（目标 `≤ +500`，上限 `+1,000`）；`web_server.py`、`engine.py` 各净增 `≤ 200`，`assistant.py` `< 1,500`，`SYNC_JS_GZIP9 ≤ 595,000` 字节。

里程碑审核按顺序运行以下命令，开发与任务内只跑定向验证。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

终审由宿主运行 `python scripts/size_budget.py --base 6ad89fd8 --max-net-total 1000` 并核对首屏同步 JS gzip9 `≤ 595,000` 字节。回退方式：在隔离工作树 `git revert` 本次合并提交，保留聊天历史、用户设置与主工作区未提交文件。
