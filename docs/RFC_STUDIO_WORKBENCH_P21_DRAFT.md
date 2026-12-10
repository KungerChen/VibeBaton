# VibeBaton Studio Workbench, Phase 21: 终审在后台跑，看得见进度

- **状态**：草稿。2026-12-09 用户离开 8 小时，授权按推荐值继续自举优化，文末三项取推荐值 A。初稿经两轮对抗复核（后端、前端各一份：阻断 10 处，应修 17 处，小问题 14 处），已全部改入。
- **来源**：[下一步分析](NEXT_STEPS_ANALYSIS.md) 第 8.3 节候选 C，以及 P20 终审的实测。
- **代码事实**：按 2026-12-09 的 `main`（`2c5a3a0`）核对。行号会漂移，以符号名为准。

### 动机

终审批准（`POST /api/runs/{id}/finalize`，`action: "approve"`）是一个同步请求。base 有漂移时，它会在请求线程里把运行链上的门禁全部重跑一遍：

- P20 的运行 `run-request-…09e0e0` 终审在服务端跑了约 45 分钟：15 条门禁，其中两次全量回归，每次约 20 分钟。4806fec 去重后仍剩一次全量。宿主的客户端请求中途超时，服务端照样跑完并合入了，客户端只能查数据库才知道结果。
- 整个批准过程持有服务端全局锁 `_launch_lock`（`_dispatch` 处理 `_post_run_finalize` 时加锁）。门禁跑多久，发车、暂停、改审批策略、切换工作区等请求就得等多久。
- 终审门禁不写 `gate_started`，也不写实时日志：`_gate_integrated_commit` 调 `run_gate_suite` 时没有传 `on_command_start`。签收页只有一个「处理中」按钮。刷新页面后这个状态就丢了：运行仍是 `READY_FOR_FINAL_GATE`，批准按钮又能点，页面上看不出门禁还在跑。
- 门禁命令没能启动时（`GATE_EXECUTION_FAILED`），签收页只显示「整合后的检查无法运行」，即使响应里带了 `gates` 也不列出来：`approvalFailure` 没有映射这个错误码。

## Goals

1. 签收页批准时，请求在同步检查结束后立即返回。集成和门禁放到 Studio 服务进程的后台线程里跑，结束后照旧写 `final_gate_approved`，或者写一个新的失败事件。
2. 门禁期间不持有 `_launch_lock`。
3. 进度可见：每条终审门禁都写 `gate_started`（scope 为 `final`）和实时日志；签收页显示所处阶段、第几条门禁，以及这条门禁的日志尾部。
4. 刷新页面、换设备，或 Studio 重启后，都能从事件恢复批准状态：进行中、成功、失败或中断。
5. 同步调用不受影响：请求不带新字段时，行为、响应和事件都与现在完全一致，现有测试不需要改。

## Constraints

### 请求与适用范围

- `POST /api/runs/{id}/finalize` 新增可选布尔字段 `background`，默认 `false`；不是布尔值时返回 400，校验方式与 `stash_dirty` 相同。
- 只有 **lineage 运行**（`run["start_sha"]` 非空）的 `approve` 会走后台。legacy 运行的 approve，以及 revise、rollback，都忽略这个字段，按原来的同步路径执行，响应不变。所以带了 `background: true` 的调用方仍可能收到同步的 200。

### 代码组织（防止同步路径变化）

- `_approve_lineage` 拆成两部分：
  - **同步检查**：在请求线程里执行；
  - **后续阶段**：模块级函数，负责漂移判断、集成、门禁和提交事务。
- 后续阶段不接收请求 handler（`self`）。它需要的东西由同步检查阶段先取好再传入：
  - `repo`、`store`、`chain`、`run` 快照、门禁命令列表；
  - `worktree_root`、`gate_timeout_sec`（由热加载的配置在当时取值）；
  - stash 信息、执行锁 token。

  后续阶段只返回结果 dict 或抛异常，由调用方决定是 `_send_json` 还是写事件。
- **锁**：后续阶段接收 `commit_guard` 参数，在提交事务前后进入它：
  - 同步路径传 `contextlib.nullcontext()`，因为 `_dispatch` 已持有 `_launch_lock`，而这把锁不可重入；
  - 后台路径传 `server._launch_lock`。
  - 共用代码里禁止直接引用 `_launch_lock`。
- **可 patch 的名字**：`_gate_integrated_commit`、`_move_base_ref`、`run_gate_suite` 和 `integrate_in_isolated_worktree` 仍定义在 `web_server` 模块或从它导入，调用时通过 `web_server` 的模块全局名查找。现有测试靠 patch `web_server._gate_integrated_commit`、`web_server._move_base_ref` 和 `vibebaton.web_server.run_gate_suite` 来工作。后台逻辑如果单独放到新模块，也只能通过 `web_server` 模块调用这几个函数。
- `_gate_integrated_commit` 新增关键字参数 `on_command_start=None`，透传给 `run_gate_suite`。同步路径传 `None`，**不写** `gate_started`。
- **错误码**：把 `_dispatch` 的 except 链抽成 `_error_body(exc) -> (status, body) | None`，同步响应和后台失败事件共用，`code` 与 `details` 都由它生成，不再另列一份清单。抽出后 `_dispatch` 的行为不变，`RUN_SUPERSEDED` 等现有映射照旧。

### 同步阶段（请求线程，返回 202 之前）

按 `_approve_lineage` 现有的顺序和错误码执行。任何一步失败都直接返回 409，与现在相同，不写开始事件。

1. 检查运行状态是否为 `READY_FOR_FINAL_GATE`，否则返回 `RUN_STALE`。
2. 取得执行锁：`token = store.claim_run_execution(run_id)`。锁已被占用时返回 `RUN_BUSY`。
3. 检查运行链、`result_sha`，以及结果是否是根运行 `start_sha` 的后代。
4. 检查工作区是否有未提交改动：
   - 没有 `stash_dirty` 时返回 `DIRTY_WORKTREE`，附带 `dirty_files`、`dirty_entries`；
   - 有 `stash_dirty` 时立即 stash，并把 stash 信息交给后台。

检查通过后，按下面顺序继续：

1. 在**取得执行锁之后**计算 `approval_id = "a<n>"`，`n` 是该运行已有 `final_gate_started` 的个数加 1。执行锁保证跨进程唯一。
2. 在进程内登记表中登记 `(run_id, approval_id)`。登记表用 `threading.Lock` 保护。
3. 写事件 `final_gate_started`：actor 为 `human`，message 为 note，payload 为 `{approval_id, stashed, result_sha, base_head}`。其中 `base_head` 是批准开始时的 base sha。
4. 启动守护线程 `final-gate-<run_id>`。
5. 返回 **202**：

   ```json
   {"ok": true, "run_id": "...", "action": "approve", "status": "READY_FOR_FINAL_GATE",
    "approval": {"approval_id": "a1", "state": "running"}}
   ```

   `status` 仍是运行状态，不能写成 `running`。

同步阶段出错时，要释放已取得的执行锁、还原已做的 stash、撤销登记。`Thread.start()` 抛异常时同样处理，并且不能留下没有终态的 `final_gate_started`（先写事件再起线程，起线程失败就补写一条 `final_gate_failed`，code 为 `INTERNAL_ERROR`）。

### 后台阶段（线程内）

- 后续阶段的 `on_command_start` 回调，为每条命令写一条 `gate_started`：
  - actor 为 `engine`；
  - payload 与引擎的 `_run_gates` 同构：`scope: "final"`、`target_id: run_id`、`index`、`total`、`command`、`timeout_sec`、`log_key`，另加 `approval_id`；
  - `log_key = "final-<approval_id>-<index>"`；
  - 实时日志写到 `<repo>/.baton/runs/<run_id>/gates/<log_key>.log`，现有的 `GET /api/runs/{id}/gate-logs/{log_key}` 不用改。
- 回执的写入方式不变：整套门禁结束（或失败）后，由 `record_gate_receipts` 统一写入，scope 为 `final`。
- **成功**：照旧在事务里插入 `final_gate_approved`。后台路径在插入时就把 `approval_id` 和 `changed_files` 放进 payload；同步路径的 payload 不变。之后不再改写这条事件。
- **失败**：在提交事务之前，任何异常都写事件 `final_gate_failed`。
  - actor 为 `engine`，payload 为 `{approval_id, code, error, details}`，`code`/`error`/`details` 来自 `_error_body`。
  - 未预料到的异常记为 `INTERNAL_ERROR`，并打印 traceback。
  - 运行状态保持 `READY_FOR_FINAL_GATE`，`main` 不动。
- **成功之后的异常**：`final_gate_approved` 提交后再出现异常（例如 `_set_session_stage`），只打日志，不再写 `final_gate_failed`。
- **stash**：失败时按现有逻辑还原。后台路径还原失败时不吞掉异常，写进 `details.stash_restore_error`，同时保留 `details.stashed`，让用户能用现有的 stash 还原入口自行处理。同步路径维持现状。
  - 门禁期间用户改了工作区时，提交前的 `_move_base_ref` 会返回 `DIRTY_WORKTREE`，`details` 要带上 `dirty_files` 和 `stashed`。
- **收尾顺序**（固定）：写终态事件 → 释放执行锁 → 从登记表移除。
- 服务端提供 `join_background_approvals(timeout)`，测试用它在清理前等线程结束。

### 读取批准状态

新增 `GET /api/runs/{id}/approval`：

- handler 签名为 `(workspace, run_id)`，走 `_dispatch` 的 GET run 路由。
- 运行不存在时用 `_send_run_not_found` 返回。
- 不持有 `_launch_lock`。

返回值：

```json
{"run_id": "...", "approval": null}
{"run_id": "...", "approval": {"approval_id": "a1", "state": "running", "started_at": 0.0, "result_sha": "...",
  "phase": "gating", "gate": {"index": 2, "total": 3, "command": "...", "log_key": "final-a1-2",
  "timeout_sec": 3600, "started_at": 0.0, "event_id": 123}}}
{"run_id": "...", "approval": {"approval_id": "a1", "state": "succeeded", "result": {...}}}
{"run_id": "...", "approval": {"approval_id": "a1", "state": "failed", "code": "GATE_FAILED", "error": "...", "details": {...}}}
{"run_id": "...", "approval": {"approval_id": "a1", "state": "interrupted", "stashed": null}}
```

- **看哪一次批准**：取该运行最近一条 `final_gate_started`。
  - 返回值里带上它的 `result_sha`。
  - 如果这次批准是 `failed` 或 `interrupted`，而它的 `result_sha` 不等于运行当前的 `result_sha`（结果已经变了），返回 `approval: null`。
- **`state` 的判定顺序**：
  1. 登记表里有这个 `approval_id`，就是 `running`；即使终态事件已经写入，也以登记表为准。
  2. 有同一 `approval_id` 的 `final_gate_approved`，就是 `succeeded`；有 `final_gate_failed`，就是 `failed`。
  3. 都没有时，`store.has_run_executor(run_id)` 为真，就是 `running`，说明另一个 Studio 进程正在跑；否则就是 `interrupted`。
- **`phase`**：
  - 还没有这次批准的 `gate_started` 时为 `integrating`。没有漂移时一直停在这个值，直到结束。
  - 之后为 `gating`。`gate` 字段取最后一条 `gate_started` 的信息；如果这是另一个进程在跑、本进程看不到细节，`gate` 可以为空。
  - 等待提交锁和提交事务的阶段，仍然显示为 `gating`。
- **`result`（succeeded）**：取同步 200 响应的字段。
  - `ok`、`run_id`、`action`、`status: "COMPLETED"`、`backup_tag`、`base_branch`、`merged_commit`、`changed_files` 直接来自 `final_gate_approved` 的 payload。
  - `base_head` 等于 `merged_commit`，与同步响应一致，**不是**`pre_merge_head`。
  - `reintegrated` 取 payload 里的 `drifted`，`stashed` 取 payload 里的 `stashed`。
  - `gates` 是这次批准的门禁回执：本次 `final_gate_started` 事件之后、scope 为 `final`、target 为 run_id 的回执，按顺序转成 `BackgroundGate = {command, exit_code, passed, duration_sec, output_tail, environment_error?}`。
- **`details.gates`（failed）**：也用 `BackgroundGate` 结构。事件 payload 里只存这个结构，不存完整的 stdout/stderr，以免事件表和 SSE 快照膨胀。
- **`interrupted` 只在读取时判定，不补写事件。** 执行锁 token 的格式是 `pid:<pid>:<ctime>:<uuid>`。token 所属进程退出后，现有的回收逻辑会清理它；回收之后就可以再次批准，得到新的 `approval_id`。如果线程异常退出而进程还活着，锁不会被回收，所以 `finally` 里释放锁是唯一保障。

### 后台批准进行中的其他入口

判定条件：登记表里有这个 run_id，或者执行锁还没释放。满足时，以下入口返回 409 `RUN_BUSY`：

- `_post_run_control_locked`（pause/resume），HTTP 和助手的 `pause_run` 都走这里。否则暂停会把运行改成 PAUSED，几十分钟后提交时变成 `RUN_STALE`。
- `_post_run_stop_and_replan`。
- `_post_workspace_stash_restore`：至少要挡住还原这次批准持有的那份 stash。
- `_switch_workspace_locked`：检查放在这个函数里，因为助手的切换工作区动作直接调用它，不经过 `_switch_workspace`。仓库里有任何一次后台批准在跑时，都返回 409。

以下入口已经被执行锁覆盖，不用加代码，只补测试：

- 同一运行的 approve 和 rollback：`claim_run_execution` 返回 `RUN_BUSY`。
- revise 和 request_changes：`create_run` 发现父运行有在途工作时返回 `RUN_BUSY`。

`retry` 只接受 FAILED 的运行，保持原样。不持有 `_launch_lock` 的读请求（GET 运行、SSE、门禁日志）不受影响。

### Studio 签收页

**数据从宿主注入**

- `GuidedSignOffPanel` 新增两个可选属性：
  - `approvalLoader?: (runId) => Promise<RunApprovalResponse>`
  - `gateLogLoader?: (runId, logKey) => Promise<GateLiveLog>`
- 这两个属性都**不提供默认的同源实现**。`GuidedWorkbench` 从 `runClient` 传入，写法沿用现有的 `typeof runClient.x === 'function' ? … : undefined`，保证按工作区限定。
- **没有 `approvalLoader` 时**，签收页不发 `background`，也不读初始状态，行为与现在完全一致。

**发出批准**

- `background: true` 在 `approve()` 里加上，只在有 `approvalLoader` 时加，覆盖 stash 并合入的情形。
- `buildFinalizePayload` 的默认行为不变。`finalizeRun` 与 `stash_dirty` 一样，只在值为 true 时转发 `background`。

**区分响应**

- 新增类型 `FinalizeAccepted`。`finalizeRun` 和 `SignOffFinalizer` 的返回类型改为 `FinalizeResult | FinalizeAccepted`。
- 响应体带 `approval` 对象时，进入进行中视图；**不能**写进 `completed`，也不能触发现有的 "Invalid approval response" 校验。
- 收到 200 COMPLETED 时，照旧走同步成功分支（legacy 运行、或者假服务器，都可能这样返回）。

**成功与失败共用的处理**

- 把同步成功分支抽成 `applyApprovalSuccess(operationRunId, result)`，同步 200 和轮询拿到 `succeeded` 都调用它。它要做的事包括：`setStashed`、`setOutcome`、`setCompleted`、`onFinalized`、重新读取 lineage，以及写 `currentBaseSha`。
- 失败也走同一条路：把 `failed` 构造成 `new ApiError(409, error, { code, ...details })`，交给现有的 `approvalFailure`，映射不上的再交给 `showFailure`。
  - `INTEGRATION_CONFLICT` 对应 conflict 视图，`GATE_FAILED` 对应 gate_failed 视图，`DIRTY_WORKTREE` 对应 dirty_worktree 视图（提交前仍可能出现）。
  - `INTERNAL_ERROR` 不在 `m3.errors` 里，按现有的 `localizeGuidedError` 兜底。

**进行中视图**

- 位置：放在 `currentOutcome` 的位置，与 outcome 互斥。outcome 按 `{runId, …}` 存储，切换运行时不会串到别的运行上。
- 进行中时：
  - outcome 为空；
  - 按钮栏照常显示，但批准、请求修改、回滚、时光机都禁用；
  - 证据矩阵的确认绑定随 `busy` 一起禁用。
- `integrating` 阶段：显示一行「正在把结果集成到最新的 main」。
- `gating` 阶段：
  - 导出并复用 `GateActivity.tsx` 里的 `LiveGate`。如果不复用，就用 `LiveGateView` 加 `pollGateLog`。
  - 数据来自 `approval.gate`，日志用 `gateLogLoader` 读取。
  - 不挂整个 `GateActivity`，不改它的 scope 类型。
  - 这一阶段不再单独显示一行阶段说明，由 `LiveGateView` 自带的「第 i/n 条检查」标题代替。
- 提示一句：「批准完成前，请不要修改本地工作区。」

**忙状态**

- `onBusyChange(true)` 只覆盖 POST 请求本身。
- 进行中阶段只把本页的 `busyRuns` 标为忙。工作台的其他操作不禁用，由服务端的 `RUN_BUSY` 兜底，否则整个工作台会被锁几十分钟。

**轮询**

- 每 3 秒调用一次 `approvalLoader`。间隔可以通过 `approvalPollMs` 注入，测试时用。
- 轮询绑定 `(runId, approval_id)`：
  - `runId` 变化或组件卸载时，停止轮询、清掉定时器，并按现有的 `activeOp` 规则释放忙状态；
  - 回到这个运行时，重新读一次，恢复状态。
- 每次轮询都核对返回的 `approval_id`。不一致（另一台设备发起了新的批准）时，改为跟踪新的那个。
- 轮询期间 SSE 推来的 `runStatus` 离开 `READY_FOR_FINAL_GATE` 时，立刻再读一次，不等 3 秒。进行中视图还在的时候，不显示 `isApproved` 的通用文案。
- 网络错误或 5xx：照常每 3 秒重试，显示一条不打断操作的提示（`role="status"`），不弹 alert，也不解除忙状态。
- 404，或工作区不匹配（409）：停止轮询，交给 `showFailure`。

**打开页面或刷新时**

- 有 `approvalLoader` 时，先读一次状态：
  - `running`：直接进入进行中视图。
  - `failed`：在页面上显示上次失败，并标出 `started_at`。
  - `interrupted`：显示「上次批准在完成前中断了（Studio 可能重启过）。main 可能已经包含这次结果，请先核对再重新批准。」批准按钮可用。若 `stashed` 非空，给出现有的 stash 还原入口。
  - `succeeded`：**不**调用 `onFinalized`，也不重放结果，交给现有的 `isApproved` 渲染。
  - 后端已经过滤掉 `result_sha` 不匹配的结果，所以过期的失败不会出现。
- 重新批准时如果收到 `RUN_BUSY`，先读一次状态，读到 `running` 就进入进行中视图。这覆盖了另一台设备、或另一个 Studio 进程已经在批准的情况。

**`GATE_EXECUTION_FAILED`**

- 动机里提到的缺口这样修，同步路径和后台路径都适用：
  - 带 `gates` 时，复用 gate_failed 的门禁列表，但标题用 `m3.errors.GATE_EXECUTION_FAILED`，不用「检查未通过」；
  - `GateCommandResult` 增加可选字段 `environment_error`。`VerificationResult` 遇到这个字段时，显示「无法运行：…」，不显示退出码。
- `VerificationResult` 同时兼容 `output_tail` 和 `stdout`/`stderr`。
- 生产代码不再调用 `approveAndMerge`，它的映射不用改。

**文案与无障碍**

- 新增文案放在 `guided.m3.signOff.background.*`，例如 `integrating`、`interrupted`、`progressUnavailable`、`keepWorktree`，中英文都要有。不要再加 `locale === 'zh' ? … : …` 这样的内联文案。
- 进行中区域：
  - 用 `role="status"`，只在阶段或门禁序号变化时更新文字，不随每次轮询播报；
  - 日志 `<pre>` 不放进 live region；
  - `aria-busy` 只加在进度区域上。
- 命令放在 `<code data-term-skip="true">` 里。
- `interrupted` 用 `role="status"`，`failed` 沿用 `role="alert"`。
- demo 模式下，`getRunApproval` 返回 `{run_id, approval: null}`，写法同 `getRunRfc`。

### 既有测试

- 不改任何现有的 Python 测试，也不改任何现有的前端测试，只新增测试。
  - 因为没有 `approvalLoader` 时签收页不发 `background`，现有签收页测试的请求体断言不受影响。
  - `guidedLoop` 的假服务器没有 `getRunApproval`，Workbench 判断后不会传入 loader。

### 已知限制（本期接受）

- 进程在后台批准中途被杀时，`finally` 不会执行：门禁临时工作树和 git worktree 登记会残留，门禁子进程可能变成孤儿。
  - 现有的 `git worktree prune` 只在 `git_ops.create_worktree` 的带分支路径里执行，`_gate_integrated_commit` 走不到。所以本期在 `_gate_integrated_commit` 的 `worktree add` 之前补一次 `git worktree prune`（`check=False`），残留的登记在下一次终审时就会清掉。
- `_move_base_ref` 已经移动 ref、而 SQLite 事务还没提交时被杀，会出现 main 已前进、运行仍是 READY 的状态。同步路径本来就有这个窗口，后台化把暴露时间拉长了。`interrupted` 的提示文案已经提醒用户先核对。

### 沿用长期约束

- 终审仍由人签收，不新增自动批准。
- 门禁命令集合和去重规则（4806fec）不变：只有 base 漂移时才跑门禁，没有漂移就直接推进。
- `final_gate_approved` 原有字段的语义不变。现有读取方（报告、介入次数统计、助手工具、案例导出）都不需要改。
- `final_gate_failed` 和 `gate_started` 的 actor 都是 `engine`，不计入人工介入次数。

## Non-Goals

- 不把 revise、rollback 改为后台，它们都很快。
- 不把终审移到运行守护进程里，只用 Studio 服务进程里的线程。
- 不做门禁并行，也不做「只改了 LOG 就跳过门禁」之类的优化。
- 不加新的 `RunStatus`。
- 不改助手的工具与动作语义；只有上面列出的 pause_run 和 switch_workspace，会在后台批准期间返回 `RUN_BUSY`。

## Architecture & Deliverables

### M1 · 后端：后台批准、进度事件、状态读取与并发保护

- `src/vibebaton/web_server.py`：拆分 `_approve_lineage`，抽出 `_error_body`，`_post_run_finalize` 解析 `background`，并新增：
  - 后台线程和登记表；
  - `join_background_approvals`；
  - `_get_run_approval` 及其路由；
  - `_gate_integrated_commit` 的 `on_command_start` 参数；
  - 上面列出的各个 `RUN_BUSY` 检查。
- `docs/guided2/lineage_contract.md`：finalize 一节补上：
  - `background` 字段、202 响应和 `GET /approval`；
  - 新事件 `final_gate_started`、`final_gate_failed`；
  - 新错误码 `INTERNAL_ERROR`，并入稳定码列表；
  - 现有但文档里没写的 `stash_dirty`。
- 新增 `tests/test_final_gate_background.py`：
  - 复用 `tests/test_guided_lineage_api.py` 的夹具（`TestGuidedLineageApi` 的 `launch`、`commit_run`、`register_gates`、`external_commit`）。
  - **慢门禁用哨兵文件控制**，不用 sleep：

    ```
    python -c "import pathlib,time;p=pathlib.Path(r'<sentinel>');exec('while not p.exists(): time.sleep(0.05)')"
    ```

    由测试决定何时放行。
  - **`integrating` 阶段**：`patch.object(web_server, "integrate_in_isolated_worktree", side_effect=…)` 先等一个 `threading.Event`，再调原函数，以此把流程卡住。
  - 等待结束靠轮询 `GET /approval`，最长 60 秒。每个用例清理前调用 `join_background_approvals`。
  - 构造「锁已被回收」时，用一个已经退出的子进程的 pid 写 `pid:<dead>:0:x`；或者不写锁，只写 `final_gate_started`。

### M2 · Studio：签收页进度、刷新恢复与失败映射

- `web/src/api/client.ts`：
  - `finalizeRun` 支持 `background`；
  - 新增 `FinalizeAccepted`、`RunApprovalResponse` 和 `getRunApproval`，含 demo 分支；
  - `GateCommandResult` 增加 `environment_error?` 和 `output_tail?`。
- `web/src/components/guided/GuidedSignOffPanel.tsx`、`GuidedSignOffPanel.css`：新增两个注入属性、进行中视图、轮询、刷新恢复、`applyApprovalSuccess`，以及 `GATE_EXECUTION_FAILED` 的映射。
- `web/src/components/guided/GateActivity.tsx`：导出 `LiveGate`，或者让 `LiveGateView` 加 `pollGateLog` 可以复用。
- `web/src/components/guided/GuidedWorkbench.tsx`：从 `runClient` 注入两个 loader。
- `web/src/i18n/messages.ts`：新增文案。
- 测试：
  - `GuidedSignOffPanel.test.ts`：用 `vi.fn` 注入 loader，用 `approvalPollMs` 或 fake timers 控制轮询；
  - `client.test.ts`：覆盖请求体和 demo 模式。

## Verification & Acceptance Criteria

1. **后台成功**：base 漂移，注册两条门禁，第一条被哨兵阻塞，带 `background: true` 批准。
   - 哨兵还没放行时，POST 已经返回 202，响应里有 `approval.approval_id`，`status` 为 `READY_FOR_FINAL_GATE`。
   - 用 patch 卡住集成时，`GET /approval` 返回 `running`，`phase` 为 `integrating`。
   - 门禁被阻塞时，`GET /approval` 返回 `running`、`phase` 为 `gating`；`gate.log_key == "final-a1-1"` 的日志能通过 gate-logs 接口读到；运行状态仍为 `READY_FOR_FINAL_GATE`。
   - 放行后，`state == "succeeded"`，`result` 满足：
     - `merged_commit == git rev-parse main`，`base_head == merged_commit`，`reintegrated is True`；
     - `changed_files` 等于 `git diff --name-only <pre_merge_head> <merged_commit>`；
     - `[g.command, g.exit_code]` 与注册的门禁一致。
   - 运行状态为 `COMPLETED`，`final_gate_approved` 带 `approval_id` 和 `changed_files`。
2. **后台失败**：
   - 门禁失败时，`state == "failed"`，`code == "GATE_FAILED"`，`details.gates` 用 `BackgroundGate` 结构并包含失败的那条；final 回执已写；`main` 没动；运行仍为 `READY_FOR_FINAL_GATE`。读到 failed 之后再次批准，不会收到 `RUN_BUSY`。
   - 集成冲突时，`code == "INTEGRATION_CONFLICT"`，`details` 带 `conflicts` 和 `base_head`。
3. **不阻塞其他请求**：门禁被哨兵阻塞期间，一个需要 `_launch_lock` 的请求能够返回。例如对同一仓库发车，预期 409 `RUN_BUSY`：这个请求无论有没有后台批准都会返回 `RUN_BUSY`，测试只证明它没有被锁卡住。
4. **互斥**：后台批准进行中，以下请求都返回 409 `RUN_BUSY`：
   - 对同一运行再次 approve（同步或后台）；
   - revise、rollback；
   - pause；
   - stop-and-replan；
   - 还原这次批准持有的 stash；
   - 切换工作区：HTTP 入口和直接调用 `_switch_workspace_locked` 两条路径各测一次。
5. **同步检查不变**：
   - 工作区脏、且不带 `stash_dirty` 时，同步返回 `DIRTY_WORKTREE`，不写 `final_gate_started`。
   - 带 `stash_dirty` 时：后台失败，本地改动被还原；后台成功，`result.stashed` 为真。
6. **中断**：
   - 只写 `final_gate_started`，没有登记、也没有执行锁时，返回 `interrupted`。
   - 用已退出进程的 pid 写入执行锁，等锁被回收后再次批准：得到 `a2`，并且能成功。
   - 结果换过之后（`result_sha` 不同），旧的 failed 或 interrupted 返回 `approval: null`。
7. **同步路径不变**：不带 `background` 时，现有的 finalize 测试全部原样通过，包括：
   - `tests/test_guided_lineage_api.py`
   - `tests/test_lineage_e2e.py`
   - `tests/test_gate_environment_error.py::FinalGateEnvironmentTests`
   - `tests/test_guided_api.py`

   同步路径不写 `gate_started`。
8. **Studio**（新增测试，不改旧测试）：
   - 有 loader 时：
     - 批准请求带 `background: true`；
     - 收到 202 后显示进行中视图，按钮禁用，`onBusyChange(true)` 只在 POST 期间为真；
     - 轮询到 `succeeded`：渲染 reintegrated，门禁列表来自 `result.gates`，撤销目标可用；
     - 轮询到 `failed` 且 code 为 `GATE_FAILED`：渲染 gate_failed；
     - 初次读到 `running`：直接进入进行中视图；初次读到 `interrupted`：显示中断提示，批准按钮可用。
   - 没有 loader 时：请求体与现在相同，不读状态。
   - 带了 background 却收到 200：按同步成功处理。
   - 切换运行或卸载后，loader 不再被调用。
   - 返回的 `approval_id` 不一致时，改为跟踪新的那一个。
   - 轮询期间 `runStatus` 变成 `COMPLETED` 时，进行中视图消失。
   - 同步 409 `GATE_EXECUTION_FAILED` 带 `gates` 时，渲染门禁列表，标题用该错误的文案，并显示 `environment_error`。
9. 全量门禁通过：

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

10. **人工复测**（不作为门禁，合入后做）：
    - 在临时克隆上制造漂移，让终审带一条约 1 分钟的门禁，在 Studio 签收页批准；
    - 页面应立即进入进行中视图，能看到第几条门禁和日志；
    - 门禁期间刷新页面，进度仍在；
    - 结束后显示合入结果。

## 待拍板（附推荐）

1. **后台化范围**
   - **A（推荐）**：只覆盖 lineage 运行的 approve，而且请求要带 `background: true`；签收页有 loader 时才发。旧调用和全部现有测试不受影响。
   - B：lineage 运行的 approve 一律走后台。行为更统一，但现有的同步测试都要改。
2. **进度从哪里读**
   - **A（推荐）**：新增 `GET /api/runs/{id}/approval`，由事件、登记表和执行锁推导状态；日志复用现有的 gate-logs 接口。
   - B：只靠 SSE 快照里的事件，前端自己推导。推导逻辑会在前端和助手各写一份，而且前端看不到登记表和执行锁。
3. **中断怎么记**
   - **A（推荐）**：只在读取时判定，不补写事件；另一个进程正在跑时，靠执行锁识别为 `running`。
   - B：Studio 启动时扫描未结束的批准，补写 `final_gate_failed`（`INTERRUPTED`）。记录更完整，但多个 Studio 实例并存时可能误判。
