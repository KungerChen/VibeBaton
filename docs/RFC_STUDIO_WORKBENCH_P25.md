# VibeBaton Studio Workbench, Phase 25: 未运行节点单点改模型与规划后暂停

- **状态**：已完成并归档（2026-12-11 合入 `b5eba2c`，见 LOG `20261211-215413-p25-merged`）。立项于 2026-12-11。Phase 24 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P24.md](../docs/RFC_STUDIO_WORKBENCH_P24.md)。由宿主会话（Fable 5.2 High）起草；经 Fable 5.2 Medium 对照代码复核一轮（阻断 2、应改 13、小问题 7），已逐条裁决并改入。用户已授权按推荐值推进，文末列出自行拍板的决策供复核。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 3 节（3.2 第 1、2、4 条与 3.3、3.4）。里程碑双审不在本期。
- **代码事实**：按 `main`（`7a9c618`）核对。实现与审查以符号名为准，行号只作提示。
- **施工方式**：不自举。宿主定计划并终审；核心实现交 Opus 5.5 XHigh，批量工作交 Opus 5.5 Medium，代码审查交 Fable 5.2 Medium。见 `docs/UPCOMING_PHASES_PLAN.md` 8.2。
- **施工基线**：从 `main` 的立项提交开独立分支和工作树施工。主工作区里别的会话未提交的文件（含 `GuidedBrainstormStep.tsx`、`GuidedLaunchBar.tsx`、`messages.ts`）不会出现在工作树里；合回 `main` 时按既有做法先按字节备份、合入后原样还原并逐行核对。

## 动机

Phase 22 能按场景批量分配模型，Phase 23 能在节点失败后换模型重试。中间缺一块：节点还没开跑时，用户没法只给某一个任务或里程碑换模型。想换只能改分工表或运行阵容，影响面是一整类节点。

另外，任务节点是规划器跑完才生成的。规划一结束引擎就直接开跑第一个任务，用户来不及在它开跑前调整。

## Goals

1. **任务开跑前可以单独指定模型**：执行模型和逐任务评审模型。
2. **里程碑结束前可以单独指定模型**：里程碑评审模型和修复模型，从下一次评审或修复起生效。
3. **不用暂停或重启运行**：前面的节点在跑时改后面的节点，引擎启动那个节点时读到最新的指定。
4. **发车时可选「规划完成后暂停」**：规划器画出整张图后先停下，用户调好节点、确认后才开跑第一个任务。默认关闭。
5. **在画布上操作**：点开节点就能改，改过的节点有标记，时间线有记录。
6. **零回归**：一次运行没有 `node_model_updated` 事件、也没有打开规划后暂停时，引擎的调度、模型选择和事件序列与现在完全相同。

## Constraints

本期不改表结构，不改审批门禁的清单与预设，不做里程碑双审。

### 事件 `node_model_updated`

节点的手动指定存成只追加的事件，写在 `events` 表里。每条事件带这个节点的**完整**指定；同一节点以最后一条为准。

- 任务节点：事件的 `task_id` 列为任务编号，`milestone_id` 列为所属里程碑。载荷：
  ```json
  {"node_kind": "task", "target_id": "M3-T1",
   "execute_model": "claude_sub:claude-opus-5-5@high",
   "review_model": null}
  ```
- 里程碑节点：事件的 `milestone_id` 列为里程碑编号，`task_id` 为空。载荷：
  ```json
  {"node_kind": "milestone", "target_id": "M2",
   "review_model": "claude_sub:claude-fable-5-2@high",
   "fix_model": null}
  ```
- 模型写成 `provider:model@effort`，可带 `+speed`，与 Phase 23 的 `retry_model` 同一种写法。`null` 表示这一项沿用默认。两项都是 `null` 等于恢复默认。
- `actor` 为 `human`。`message` 用一句英文说明改了什么，例如 `M3-T1 execute model set to claude_sub:claude-opus-5-5@high`、`M2 models reset to defaults`。

`src/vibebaton/diagnosis.py` 新增纯函数，从事件列表算出某个节点当前的指定，做法与 `task_overlay`、`milestone_retry_model` 相同：

```python
@dataclass(frozen=True)
class NodeModels:
    execute_model: str | None = None   # 任务
    review_model: str | None = None    # 任务与里程碑
    fix_model: str | None = None       # 里程碑

def node_models(events, node_kind: str, target_id: str) -> NodeModels
```

载荷不是对象、`node_kind` 或 `target_id` 对不上、某一项不是字符串也不是 `null` 的事件被跳过，不抛异常。没有匹配事件时返回全为 `None` 的 `NodeModels`。

### 引擎怎么用

**任务执行模型**（`_execute_task`）。从函数开头已经读出的那份 `events` 算 `node_models(events, "task", task.id)`。在尝试循环里，Phase 23 的 `retry_model` 分支之后、`_resolve_task_worker_model` 之前插入一个分支：

- 先定义「本次尝试的手动模型」：`execute_model` 不为空且它的提供方在本次尝试读到的 `cfg.providers` 里，就是它；否则为空。配置是每次尝试重新读的，所以这个值按尝试计算。
- 条件：`retry_model` 分支没有命中，且本次尝试的手动模型不为空。这个分支不看 `step_up_target`：从事件恢复出来的自动升档目标也压不过手动指定。
- 效果与 `retry_model` 分支同形：`dispatch_overrides = {**overrides, current_role: execute_model}`，本次尝试不套用分工表（`exec_specs = ()`），不算计划内钉选生效（`pin_honored = False`）。`task_allocated` 事件的 `reason` 写 `node model set by the user`。
- 它对这个任务的每一次尝试都生效，角色升档之后也一样（升档只换角色，模型仍是手动指定的）。
- 本次尝试的手动模型不为空时，`schedule_step_up` 返回假，不安排自动升档，也不写 `task_step_up` 事件。这一条对命中 `retry_model` 的尝试同样适用，否则下一次尝试会带着升档目标落进手动分支，时间线上留下一条没有发生的升档。理由与运行阵容覆盖相同：这是用户明确的选择。

由此，任务执行模型的优先级从高到低是：

1. 失败后的单次 `retry_model`（Phase 23；升档或自动升档后不再生效，现状）。
2. 本期的手动指定 `execute_model`。
3. 分工表（Phase 22；开启且目标提供方已配置时套在下面各级之上）。
4. 运行阵容对该角色的覆盖。
5. 重试用尽后的自动升档目标（只在没有分工表、阵容覆盖和生效的钉选时出现）。
6. 计划内钉选模型。
7. `baton.toml` 的角色路由与预算档分配。

第 3 到第 7 级是现状，本期不改它们之间的先后。

**逐任务评审模型**。逐任务评审有两条路径：规划器给了 `reviewer_role` 时的微审（范围评审复用同一套参数），以及分工表核心场景下用 `micro_orchestrator` 的场景评审。`review_model` 不为空且提供方已配置时，两条路径调用 `_run_review` 都改为 `overrides = {**overrides, <该次评审的角色>: review_model}`、`preferred = ()`。它只换模型，不改变评审做不做：本来没有逐任务评审的任务，指定了也不会多出一次评审。

**里程碑评审模型**（`_run_milestone_gate_and_review`）。每次调用里程碑评审之前重新读一次事件，算 `node_models(events, "milestone", milestone.id)`。`review_model` 不为空且提供方已配置时，这次评审用 `overrides = {**overrides, milestone.reviewer_role: review_model}`。

**里程碑修复模型**（`_apply_milestone_fix`）。该函数已经在每轮修复前读事件。先按现状套用 `milestone_retry_model`；它没有命中时，`fix_model` 不为空且提供方已配置，则 `overrides = {**overrides, "critical_executor": fix_model}`。这个函数也用于第零轮的范围延期整合，`fix_model` 对那一次调用同样生效。

四处共同的规则：

- 指定的提供方在引擎读取时已经不在配置里，就当作没有指定，与 `retry_model` 的现状一致。
- 指定的提供方在冷却中或调用返回错误时，沿用 `_invoke_role` 对阵容覆盖的现有处理（等待冷却或走该角色的备用链），本期不新增逻辑。命令模板填不进去的写法（强度不被接受、提供方命令里没有 `{speed}` 却带了 `+speed`）不属于这一类：它会让 `format_command_template` 抛 `ValueError`，任务执行和里程碑修复不恢复这种错误，运行会直接失败。所以这类写法必须在写入时拒绝，见「HTTP 接口」。
- 实际用了哪个模型，由现有的 `role_invoked` 等事件记录，本期不新增「已生效」事件。

### 什么时候能改

写入由 `StateStore` 的一个新方法完成，在**同一个** `BEGIN IMMEDIATE` 事务里检查状态并追加事件（用 `_log_event_in_conn`）：

- 运行的状态是 `COMPLETED` 或 `SUPERSEDED` 时拒绝：抛现有的 `RunTerminalError`，按现有映射返回 `409 RUN_STALE` 或 `409 RUN_SUPERSEDED`。其他状态都可以改，包括 `WAITING_HUMAN`、`PAUSED`、`FAILED`。`GET` 里运行级的 `editable` 就是这个条件。
- **任务**：`tasks.status` 是 `PENDING` 才能改，否则 `409 NODE_NOT_EDITABLE`。任务从 `PENDING` 变成 `RUNNING` 发生在 `StateStore.try_dispatch_task` 的事务里，引擎在这之后才读事件，所以两边严格有先后：返回 200 的写入一定被这个任务接下来的那次执行读到（读到之后是否采用按优先级和提供方是否仍在配置里决定）；派发之后的写入一定被拒绝。
- **里程碑**：`milestones.status` 不是 `PASSED`、`FAILED`、`SKIPPED` 就能改，否则 `409 NODE_NOT_EDITABLE`。里程碑在第一个任务开跑前就变成 `RUNNING`，评审和修复要晚得多，所以不能照搬「只有 `PENDING` 能改」。改动从引擎下一次调用评审或修复起生效；正在进行的那一次调用不受影响。
- 节点不存在：`404`。
- 这个方法不清理已死进程留下的执行锁，也不把它们的任务放回 `PENDING`。守护进程崩溃后还停在 `RUNNING` 的任务，要等现有的恢复路径把它放回 `PENDING` 之后才能改。

`PENDING` 不等于从没跑过：失败重试、恢复和人工放行都会把任务放回 `PENDING`。这些任务同样可以改，下一次执行生效。

### HTTP 接口

两条路由加进 `web_server.py` 的 `ROUTES`。

**`GET /api/runs/{id}/node-models`**，只读：

```json
{
  "run_id": "…",
  "editable": true,
  "tasks": [
    {"id": "M1-T1", "title": "…", "milestone_id": "M1", "status": "PENDING",
     "editable": true, "execute_model": null, "review_model": null}
  ],
  "milestones": [
    {"id": "M1", "title": "…", "status": "RUNNING",
     "editable": true, "review_model": null, "fix_model": null}
  ],
  "options": {"execute": [ … ], "review": [ … ]}
}
```

- `editable`（运行级）为假时所有节点的 `editable` 都为假。
- 各节点的模型字段是当前的手动指定，没有就是 `null`。本期不计算「不指定时会用哪个模型」。
- `options.review` 是 `scene_mode.target_options` 对当前就绪情况的结果；`options.execute` 是它去掉 `http` 类型提供方之后的结果。任务执行模型和里程碑修复模型从 `execute` 里选，两种评审模型从 `review` 里选。就绪情况用缓存的扫描结果，不强制重新扫描。
- 运行没有计划（还在规划）时 `tasks`、`milestones` 为空数组。运行不存在返回 `404`。
- 处理函数名为 `_get_run_node_models`，第一个参数是 `workspace`（`/api/runs/` 下 `GET` 的分发约定）。读取运行用只读方式，不触发执行锁清理（与 `_get_run_diff` 相同）。

**`PUT /api/runs/{id}/node-models`**，请求体是一个节点的完整指定：

```json
{"node_kind": "task", "target_id": "M3-T1", "execute_model": "…", "review_model": null}
{"node_kind": "milestone", "target_id": "M2", "review_model": null, "fix_model": "…"}
```

处理函数名为 `_put_run_node_models`，加进分发器里要拿 `_launch_lock` 并检查 `expected_workspace` 的那份处理函数清单（与 `_post_run_retry`、`_post_run_resolve` 并列）。

- 该类节点的两个模型键都必须出现，值是字符串或 `null`；除 `node_kind`、`target_id`、这两个模型键和可选的 `expected_workspace` 之外多出别的键、缺键、类型不对，返回 `400`，`code` 为 `invalid_request`。
- **只校验与节点当前指定不同的那些项**。没有改动的项原样保留，即使它的提供方现在未就绪或已不在可选项里；否则一个失效的旧指定会让另一项也改不了。
- 每个要校验的非空模型：
  - 长度不超过 256、不含空白（首尾的空白也算，存下来的值与发来的值逐字相同）、能拆出提供方和模型名，否则 `400 invalid_model`。
  - 提供方不在配置里：`400 unknown_provider`。
  - `execute_model`、`fix_model` 用了 `http` 类型的提供方：`400 http_provider_cannot_edit`。
  - 提供方已配置但当前未就绪：`409 PROVIDER_NOT_READY`（与失败重试接口一致）。
  - 去掉强度和速度之后，必须是对应可选项清单（执行与修复用 `options.execute`，评审用 `options.review`）里的一项，带了强度时强度必须在该项的 `efforts` 里，否则 `400 invalid_model`。
  - 带 `+speed` 时，速度按 `model_speed` 的现有规则解析，且该提供方的命令模板里必须有 `{speed}`，否则 `400 invalid_model`。
- `400` 的响应体由处理函数自己发，形如 `{"error": "…", "code": "…"}`（先例是 RFC 排版接口）。错误信息自己写，不复用提到 `retry_model` 的那些句子。
- 检查顺序：请求体形状（400）→ 运行不存在（404）→ 模型的写法、未知提供方、`http` 提供方（400）→ 就绪（409）→ 可选项、强度与速度（400）→ 事务内的节点不存在（404）与状态检查（409）。可选项清单只含就绪的提供方，所以就绪要排在可选项检查之前，否则报不出「未就绪」。`expected_workspace` 写在查询串里时由分发器先检查，它的 `409 WORKSPACE_CHANGED` 排在请求体形状的 `400` 之前。
- 整个请求只取一次就绪快照，既用于校验也用于响应；用缓存的扫描结果，不强制重新扫描。
- 任何被拒绝的请求都不写事件。
- 成功返回 `200`，响应体与 `GET` 相同（写入后的最新状态）。
- 与上一条事件内容完全相同的写入照常追加事件，不做去重。

`docs/guided2/session_contract.md` 新增「Node models」小节，写明两条接口、事件载荷、优先级和可改条件。

### 规划后暂停

**发车选项**。发车请求（与 `lean_flow` 同一处校验和保存）新增可选的布尔字段 `pause_after_plan`：

- 不是布尔值返回 `400`。它不要求同时提供 `lineup`。
- 为真时写进这次运行的 `guided_launch_selection` 事件载荷；为假或缺省时不写这个键。
- 修订运行沿用父运行的选择：从父运行最后一条 `guided_launch_selection` 事件的载荷里直接读这个键，不依赖载荷里有没有 `lineup`（`lean_flow` 的继承只在有 `lineup` 时才读得到，这里不能照搬 `_run_selection` 的写法），写进子运行的选择里。

**决策类型**。`db.py` 的 `DecisionKind` 新增 `"plan_signoff"`。它**不**加进 `approval_policy.ALLOWED_APPROVAL_GATES`，因此：

- 审批预设（含「逐步确认」）、已保存的策略、`baton.toml` 的 `require_human_approval_at`、设置页和运行中的审批策略面板都不变。
- 它不属于 `_POLICY_DECISION_KINDS`，没有「同类自动放行」。

**引擎**。在主流程里计划已就绪、运行被置为 `RUNNING` 之后、进入里程碑循环之前：

- 发车选项里 `pause_after_plan` 不为真时，这段代码什么都不做。
- 为真时调用 `StateStore` 的新方法 `wait_for_plan_signoff(run_id, prompt)`。它在一个 `BEGIN IMMEDIATE` 事务里依次判断，返回三种结果之一：
  - 这次运行已经有过 `plan_signoff` 决策（不论是否已解决、结果如何，查 `run_decisions.decision_kind`）：返回「已确认过」，不改任何东西。引擎继续进入里程碑循环。
  - 运行不是 `RUNNING`，或有停止请求：返回「不能等待」，不改任何东西。引擎读出运行当前的状态并返回，不进入里程碑循环（对照 `milestone_signoff` 处的做法），避免恰好在这个间隙到来的暂停或停止被越过。
  - 否则用 `_open_decision_in_conn` 打开 `plan_signoff` 决策（运行变为 `WAITING_HUMAN`），返回「已打开」。引擎发出与其他决策相同的提醒，随后返回，守护进程退出。
- 提示语是一句英文，带里程碑数和任务数，例如 `The plan is ready: 3 milestones, 11 tasks. Adjust node models if needed, then confirm to start.`
- 用户批准后走现有的 `/api/runs/{id}/resolve`：运行回到 `RUNNING`，新的守护进程启动，这次检查发现已有 `plan_signoff` 决策，直接进入里程碑循环。
- 用户拒绝时沿用现有语义：运行变为 `PAUSED`。之后恢复运行会直接开跑，不再问第二次。
- 预先提供计划的运行、精简流程的运行同样在这个位置暂停。

### 前端

**接口与类型**（`web/src/api/client.ts`）：`NodeModelsResponse` 等类型，`getNodeModels(runId)`、`putNodeModel(runId, body)`；`DecisionKind` 加 `'plan_signoff'`；发车请求类型加 `pause_after_plan?: boolean`。`messages.ts` 里 `approvalPolicy.effects` 的 `satisfies Record<DecisionKind, string>` 改为 `Record<Exclude<DecisionKind, 'plan_signoff'>, string>`；按决策类型取 `kindLabels`、`effects` 的三处（`ContextDrawer.tsx` 一处、`GuidedDecisionModal.tsx` 两处）对 `plan_signoff` 走专门的文案，不索引这两组。演示模式下 `getNodeModels` 返回 `editable: false` 的空结果，`putNodeModel` 拒绝。

**节点模型编辑器**（新组件 `web/src/components/guided/NodeModelEditor.tsx` 及样式、测试）。以属性接收一个节点的当前指定、可选项和保存回调：

- 每个可指定的项一行：一个模型下拉框和一个思考强度下拉框。模型下拉的第一项是「沿用默认」。选了模型后强度默认取该选项的 `default_effort`，可在它的 `efforts` 里改。
- 已有的指定如果不在可选项里（提供方当前未就绪，或带 `+speed`），下拉框里仍显示它的原文，并保持不变，除非用户改选。
- 改动不会立即发送。有未保存的改动时「应用」按钮可用；「恢复默认」把两项都设回沿用默认并立即保存。没有改动的项提交时原样带上当前的指定。
- 保存中禁用控件；失败时在编辑器内显示接口返回的原因（按 `code` 给出本地化说明，未知的显示原文），已填的选择保留。失败原因是 `NODE_NOT_EDITABLE` 时，宿主重新取一次节点模型，编辑器随之变为只读。
- 节点不可改时不渲染下拉框，只读显示当前指定（没有指定就不显示这个区块）。
- 任务节点的两项是「执行模型」「逐任务评审模型」，后者下面有一句说明：只在这个任务有逐任务评审时生效。里程碑节点的两项是「评审模型」「修复模型」。

**接入画布**（`GuidedWorkbench.tsx`、`ContextDrawer.tsx`、`BatonNode.tsx`）：

- 运行处于施工画布时取一次 `getNodeModels`；收到 `node_model_updated` 实时事件、保存成功、运行状态变化时重新取。取失败时不显示编辑器，画布其余部分照常。调用前先判断 `typeof runClient.getNodeModels === 'function'`（与 `getRunDiff` 的做法相同），既有测试里不带这个方法的客户端照常工作。
- 任务被派发时既不改运行状态也不发 `node_model_updated`，所以接口返回的 `editable` 会过时。前端因此再套一层：节点可改 = 接口返回的 `editable` 为真，**并且**画布实时快照里这个节点的状态符合可改条件（任务为 `PENDING`；里程碑不是 `PASSED`、`FAILED`、`SKIPPED`）。
- 编辑器渲染在 `GuidedWorkbench.tsx` 组装抽屉内容的地方，作为任务详情（`NodeDetailDrawer`）和里程碑面板（`RelayNodePanel`）旁边的并列区块；不改这两个组件的内部，只给 `NodeDetailDrawer` 加一个可选的 `backLabel` 属性（见「决策卡」）。
- 有手动指定的节点在画布卡片上显示一个「自选模型」小标（英文 `Custom model`），带 `title` 说明指定了什么。不叫「手动」，是因为在自动施工的画布上它容易被读成这个任务需要人工介入。小标不用通过或等待状态的颜色令牌。

**发车栏**（`GuidedLaunchBar.tsx` 与 `GuidedBrainstormStep.tsx`）：发车请求由 `GuidedBrainstormStep.tsx` 的 `launchRequest()` 组装，开关的状态也放在那里，以属性传给发车栏，做法对照精简流程开关。

- 开关「规划完成后暂停」（英文 `Pause after planning`）形态与精简流程开关相同（`input role="switch"`），下面一句说明。它固定渲染在审批策略那一块的正下方，不依赖精简流程开关是否出现（那个开关只在符合精简条件的小项目上才有）。
- 默认关闭。打开时发车请求带 `pause_after_plan: true`，关闭时不带这个键。
- 修订发车时不渲染这个开关，由服务端沿用父运行的选择。
- 开关的状态不存进引导会话，每次进入发车步骤都是关闭。

**决策卡**（`ContextDrawer.tsx` 的 `RunDecisionPanel`，以及 `GuidedDecisionModal.tsx`）：`plan_signoff` 决策用专门的标题、提示语和按钮文字（标题「规划已完成」，批准按钮「确认并开始施工」，拒绝按钮「先暂停」），不渲染审批策略编辑器，也没有「同类自动放行」（`isPolicyGateKind` 对它本来就为假）。它的文案不放进 `approvalPolicy.kindLabels` 和 `effects`（这两组被 `i18n.test.ts` 钉死为门禁清单加两个固定类型）。 停在这个决策期间，用户点开画布上的节点时抽屉显示节点面板（含编辑器），点空白处、任务面板的返回按钮或决策链接回到决策卡；这时任务面板的返回按钮文字是「返回规划确认」。其他决策类型打开时，抽屉仍由决策卡占据，行为不变。

**文案位置**：`guided.m3` 下的分组集合被 `i18n.test.ts` 钉死，本期不在它下面新增分组。新文案放进已有的分组，或放在 `guided.m3` 之外；以 `i18n.test.ts` 不改就通过为准。

**时间线**（`web/src/i18n/liveEvents.ts`）：`node_model_updated` 有中英文标签和兜底摘要。

界面文案在 M3 定稿时请 Gemini 顾问复核。

### 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. 一次运行没有 `node_model_updated` 事件、发车选项里没有 `pause_after_plan` 时，引擎的行为与现在相同：既有的引擎测试不改就通过。
2. 任务执行模型的优先级符合「引擎怎么用」里的七级顺序：`retry_model` 压过手动指定，手动指定压过分工表、阵容、自动升档、钉选和默认路由。
3. 手动指定的评审模型不改变评审是否发生，只改变用哪个模型。
4. `PUT` 的状态检查与事件追加在同一个事务里：对任务返回 200 的写入一定被该任务接下来的那次执行读到；任务已派发之后的写入返回 409 且不写事件。
5. `PUT` 校验不过（格式、未知提供方、`http` 提供方用于执行或修复、不在可选项里、强度或速度填不进命令模板、提供方未就绪、节点或运行状态不允许）时不写任何事件。接口接受的写法不会让引擎在填命令模板时抛错。
6. 打开规划后暂停时，在 `plan_signoff` 决策被批准之前没有任何任务被派发；每次运行最多打开一次这个决策。
7. 运行停在 `plan_signoff` 决策上时，`PUT` 能改任务和里程碑的指定，批准后的执行读到这些指定并按优先级采用。
8. `GET /api/runs/{id}/node-models` 只读：调用前后事件数、`runs`、`tasks`、`milestones` 和执行锁都不变。
9. `approval_policy.ALLOWED_APPROVAL_GATES`、`APPROVAL_PRESETS` 和前端的 `APPROVAL_GATES`、`POLICY_GATE_KINDS` 不变。
10. 既有测试全部通过。既有测试文件原则上只新增用例；某条钉死的测试非改不可时，先停下来向宿主说明理由。

**只需接受（不算缺陷）**：

1. 任务一旦派发就不能再改；想换模型要等它失败后走 Phase 23 的换模型重试。
2. 里程碑的指定对正在进行的那次评审或修复不生效，从下一次起生效。
3. 接口和界面不显示「不指定时会用哪个模型」；那要重算分工表、阵容、钉选和预算档，本期不做。
4. 指定的提供方后来从配置里删掉时，指定被静默忽略，不发事件。
5. 指定了逐任务评审模型、但这个任务没有逐任务评审时，指定不起作用，界面只有一句静态说明。
6. 规划后暂停被拒绝后运行变为 `PAUSED`，恢复运行会直接开跑，不再确认。
7. 规划后暂停只能在发车时选，运行中不能开关。
8. 界面的强度下拉不提供 `+speed`；接口接受带 `+speed` 的写法（提供方命令模板支持时）。
9. 不做里程碑双审；里程碑的评审模型只有一个。
10. 手动指定不跨运行继承：修订运行的节点是重新规划的，不带父运行的指定。
11. 接口只接受可选项清单里的模型（就绪提供方上目录里的模型），不接受目录之外的自定义模型名。
12. 守护进程崩溃后停在 `RUNNING` 的任务，在现有恢复路径把它放回 `PENDING` 之前不能改。
13. 批准 `plan_signoff` 的请求恰好赶在退出中的守护进程还持有执行锁时到达，运行可能停在 `WAITING_HUMAN` 而没有新的守护进程。这与 `milestone_signoff` 现有的情况相同，本期不处理。
14. 就绪情况用缓存的扫描结果，可能比实际滞后；写入时就绪、执行时不可用的提供方，按引擎现有的冷却与备用处理。
15. 一项带 `+speed` 的指定被接受之后，运行中途有人把该提供方命令模板里的 `{speed}` 删掉，再只改同一节点的另一项时，这项旧指定不会被重新校验，执行时填模板会报错。这是「只校验改动过的项」的代价，需要运行中改配置才会遇到。
16. 离开抽屉或切换节点时不提示未保存的改动，没点「应用」的选择会丢。

## Milestones

### M1: 事件覆盖与引擎读取

- **范围**：修改 `src/vibebaton/diagnosis.py`（`NodeModels`、`node_models`）、`src/vibebaton/engine.py`（四处读取）；新增 `tests/test_node_models_engine.py`。
- **交付**：纯函数及其单元测试；任务执行、两条逐任务评审路径、里程碑评审、里程碑修复四处的读取；优先级与零回归的引擎测试。
- **验证**：
  - `python scripts/run_tests_parallel.py test_node_models_engine test_scene_mode_engine test_handoff_and_retry_model_engine test_engine_lineage test_review_tiers`
  - 里程碑结束时在干净工作树里跑 `python scripts/run_tests_parallel.py`。

### M2: 写入接口与规划后暂停

- **范围**：修改 `src/vibebaton/db.py`（写入方法、`DecisionKind`、`wait_for_plan_signoff`）、`src/vibebaton/web_server.py`（两条路由、发车选项与修订继承）、`src/vibebaton/engine.py`（暂停点）、`src/vibebaton/diagnosis.py`（模型写法的校验，可泛化 `validate_retry_model`，其现有行为与报错文字不变）、`docs/guided2/session_contract.md`；新增 `tests/test_node_models_api.py`、`tests/test_plan_signoff.py`。
- **交付**：`GET`/`PUT` 接口及全部校验；写入与派发的先后保证；发车选项的校验、保存与修订继承；暂停、批准、拒绝后恢复三条路径。
- **验证**：
  - `python scripts/run_tests_parallel.py test_node_models_api test_plan_signoff test_node_models_engine test_approval_policy test_approval_policy_signoff test_approval_policy_resolve_api test_web_server test_guided_api`
  - 里程碑结束时在干净工作树里跑 `python scripts/run_tests_parallel.py`。

### M3: 画布编辑器、发车开关与决策卡

- **范围**：新增 `NodeModelEditor.tsx` 及样式、测试；修改 `web/src/api/client.ts`、`GuidedWorkbench.tsx`、`ContextDrawer.tsx`、`GuidedDecisionModal.tsx`、`BatonNode.tsx`（及样式）、`GuidedLaunchBar.tsx`、`GuidedBrainstormStep.tsx`、`web/src/i18n/messages.ts`、`web/src/i18n/liveEvents.ts`，以及各自的测试文件（只新增用例）。
- **交付**：编辑器、画布接入、自选模型小标、发车开关、`plan_signoff` 决策卡、时间线标签、文案定稿。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`；浏览器走查（验收第 9 条）。

M3 按本文的接口形状施工，可以与 M1、M2 并行；M1、M2 都改 `engine.py`，按顺序做。

## Verification & Acceptance Criteria

1. **纯函数**：
   - 同一节点多条事件以最后一条为准；别的节点、别的 `node_kind` 的事件不影响结果。
   - 两项都是 `null` 的事件之后，结果与没有事件相同。
   - 载荷不是合法 JSON、不是对象、字段类型不对的事件被跳过。
2. **任务执行模型**（引擎测试，用脚本化的 CLI 替身记录每次调用的提供方和模型）：
   - 只有手动指定时，任务用指定的模型执行。
   - 同时有分工表、运行阵容覆盖和计划内钉选时，仍用手动指定的模型；去掉手动指定后恢复为分工表的目标。
   - 同时有 `retry_model` 时用 `retry_model`。
   - 任务失败重试时每次尝试都用手动指定的模型；重试用尽后不发生自动升档，也没有 `task_step_up` 事件。
   - 同时有手动指定和 `retry_model` 时，`retry_model` 那次尝试之后也没有 `task_step_up` 事件。
   - 事件里已有自动升档目标的任务，加上手动指定后用手动指定的模型。
   - 指定的提供方不在配置里时，按没有指定处理。
3. **评审与里程碑**：
   - 有 `reviewer_role` 的任务，逐任务评审用指定的评审模型；分工表核心场景的场景评审同样。
   - 没有逐任务评审的任务指定了评审模型，评审调用次数仍为零。
   - 里程碑评审用指定的评审模型；第一次评审退回后改指定，第二次评审用新的模型。
   - 里程碑修复用指定的修复模型；同时有 `milestone_retry_model` 时用后者；第零轮的范围延期整合也用指定的修复模型。
4. **零回归**：没有 `node_model_updated` 事件、没有 `pause_after_plan` 的运行，事件种类的序列与本期之前一致（用既有引擎测试覆盖，不改这些测试）。
5. **写入接口**：
   - `PENDING` 的任务写入成功，事件的 `task_id`、`milestone_id`、`actor`、载荷符合约定；`GET` 随后返回这份指定。
   - `RUNNING`、`PASSED` 的任务返回 `409 NODE_NOT_EDITABLE`；`RUNNING` 的里程碑写入成功；`PASSED` 的里程碑返回 `409`。
   - 运行为 `COMPLETED`、`SUPERSEDED` 时分别返回 `409 RUN_STALE`、`409 RUN_SUPERSEDED`；`FAILED`、`PAUSED`、`WAITING_HUMAN` 时可以写。
   - 格式不对、未知提供方、`execute_model` 或 `fix_model` 用 `http` 提供方各返回 `400` 和对应的 `code`；`review_model` 用 `http` 提供方可以写。
   - 模型不在可选项里、强度不在该项的 `efforts` 里、提供方命令模板没有 `{speed}` 却带 `+speed`，各返回 `400 invalid_model`；命令模板有 `{speed}` 时带 `+speed` 可以写。
   - 提供方未就绪返回 `409 PROVIDER_NOT_READY`。
   - 节点已有一项指定的提供方现在未就绪时，只改另一项的请求成功，旧的那一项原样保留在新事件里。
   - 缺键、多键、节点不存在、运行不存在各返回 `400`、`400`、`404`、`404`。
   - 不带 `expected_workspace` 的请求也经过 `_launch_lock`。
   - 以上每种被拒绝的情况，事件数都不变。
   - 先后保证：对同一个任务，在 `try_dispatch_task` 之前提交的写入被随后的执行采用；之后的写入返回 `409`。
6. **只读**：`GET` 调用前后事件数、`runs`、`tasks`、`milestones` 三张表和执行锁不变；状态库里有已死进程留下的执行锁时也一样。
7. **规划后暂停**：
   - 发车带 `pause_after_plan: true`：规划完成后运行为 `WAITING_HUMAN`，有一个打开的 `plan_signoff` 决策，没有任务被派发，计划文件已写出。
   - 此时 `PUT` 给第一个任务指定模型成功；批准决策后任务用这个模型执行。
   - 批准后再次进入主流程不再打开决策。
   - 进入暂停点时运行已不是 `RUNNING` 或已有停止请求：不打开决策，引擎返回运行当前的状态，没有任务被派发。
   - 拒绝后运行为 `PAUSED`；恢复后直接开跑，不再打开决策。
   - 不带这个选项的运行没有 `plan_signoff` 决策。
   - `pause_after_plan` 不是布尔值返回 `400`；不带 `lineup` 也能用；修订运行沿用父运行的选择，父运行发车时没有 `lineup` 也一样。
   - 精简流程的运行同样会暂停。
   - `ALLOWED_APPROVAL_GATES`、`APPROVAL_PRESETS` 的既有断言不改就通过。
8. **前端**：
   - 编辑器：选模型后强度取默认值；改动后「应用」可用，点击后回调收到完整的指定；「恢复默认」回调收到两个 `null`；不在可选项里的已有指定照原文显示并在未改动时原样提交；不可改时没有下拉框；保存失败时显示说明且选择保留。
   - 任务抽屉和里程碑面板在节点可改时渲染编辑器；`getNodeModels` 失败或客户端没有这个方法时不渲染，画布照常。
   - 接口返回 `editable: true` 而实时快照里任务已是 `RUNNING` 时，编辑器为只读；保存返回 `NODE_NOT_EDITABLE` 后重新取并变为只读。
   - 有指定的节点卡片有「自选模型」小标，没有指定的没有。
   - 发车栏开关默认关闭；打开后发车请求带 `pause_after_plan: true`，关闭时请求里没有这个键；没有精简流程开关时它照样出现；修订发车时不出现。
   - `plan_signoff` 决策在抽屉决策卡和决策弹窗里都用专门的标题和按钮文字，没有「同类自动放行」，没有审批策略编辑器。
   - 停在 `plan_signoff` 决策时选中任务或里程碑，抽屉显示带编辑器的节点面板且不被隐藏；取消选中回到决策卡；其他决策类型打开时选中节点，抽屉仍是决策卡。
   - `node_model_updated` 在时间线上有中英文标签。
   - `tokensContract.test.ts`、`i18n.test.ts`、`oldShellRemoval.test.ts` 不改就通过。
9. **浏览器走查**：用测试夹具起一个进程内的 Studio（守护进程用替身），造一次停在 `plan_signoff` 的运行。确认：画布上能点开待运行的任务和里程碑并指定模型、小标出现、刷新后指定还在、恢复默认后小标消失；决策卡的标题与按钮正确，批准后运行继续；发车栏的开关在中英文和深浅主题下都正常。
10. **全量门禁**：
    ```bash
    python scripts/run_tests_parallel.py
    npm --prefix web test
    npm --prefix web run typecheck
    npm --prefix web run build -- --configLoader runner
    ```
    Python 全量在干净的工作树里跑。

## 已自行拍板的决策（待用户复核）

1. **规划后暂停做成发车选项，不加进审批门禁清单**。理由：加进清单会让「逐步确认」预设和旧的交互模式自动带上它，已保存的四门禁策略会被识别成「自定义」，它还会获得「同类自动放行」，而这个决策每次运行只出现一次。做成发车选项不动任何既有的门禁、预设和它们的测试。代价是运行中不能开关（只需接受第 7 条）。
2. **里程碑在结束前都能改，不限于 `PENDING`**。理由：里程碑在第一个任务开跑前就是 `RUNNING`，照搬「只有 `PENDING` 能改」等于几乎不能改。改成下一次评审或修复起生效之后，评审反复退回时可以直接换评审模型，不用等里程碑失败。
3. **任务只在 `PENDING` 时能改，包括被放回 `PENDING` 的任务**。理由：引擎在任务派发后只读一次事件；`PENDING` 是唯一能与派发严格分出先后的状态。
4. **手动指定的执行模型对任务的每次尝试都生效，并关闭自动升档**。理由：用户点名了模型，引擎不应该在重试时悄悄换掉。这与运行阵容覆盖的现有处理一致。
5. **逐任务评审只能换模型，不提供「关闭评审」**。理由：关闭评审会削弱质量保证，而且要同时抑制两条评审路径，风险与收益不相称。以后有需要再加。
6. **里程碑评审模型只有一个**，载荷用 `review_model` 而不是数组。理由：双审暂缓；现在的代码里评审是一个角色，不是模型列表。日后做双审时再扩展载荷。
7. **不计算「默认会用哪个模型」**。理由：要在接口里重算分工表、阵容、钉选和预算档，和引擎里的逻辑容易走样。
8. **每条事件带节点的完整指定**，`PUT` 的请求体也是完整指定。理由：以最后一条为准，读取和校验都最简单，不用按字段合并。
9. **不可改时统一返回 `NODE_NOT_EDITABLE`**，不用计划稿里的 `NODE_NOT_PENDING`。理由：里程碑的可改条件不是 `PENDING`。
10. **`plan_signoff` 被拒绝后恢复运行直接开跑**。理由：沿用现有决策被拒绝的语义，不为它单独设计第二次确认。
11. **修订运行沿用父运行的 `pause_after_plan`**。理由：与 `lean_flow` 一样，修订保持父运行的发车选择；读取方式不同，它不依赖 `lineup`。
12. **接口只接受可选项清单里的模型，并校验强度与速度**。理由：填不进命令模板的写法会让运行在派发时直接失败，这种错误引擎不恢复，必须挡在写入时。代价是不能指定目录之外的自定义模型名。
13. **只校验改动过的项**。理由：请求体是完整指定，不这样做的话，一项失效的旧指定会让另一项也改不了。
14. **就绪检查用缓存的扫描结果**。理由：失败重试接口每次强制重扫，放在这里会让每次保存都等一轮 CLI 扫描；滞后的后果由引擎现有的冷却与备用处理兜住。
15. **发车开关的状态不存进引导会话**。理由：它是一次性的选择，默认关闭最不容易让人意外停在规划后。
16. **界面文案经 Gemini 顾问复核**：16 条文案建议采纳，其中画布小标由「手动」改为「自选模型」，拒绝按钮由「先不开始」改为「先暂停」，「不能再改」的提示改为分别说明任务已开始和里程碑已结束。决策卡提示语里「暂停后恢复会直接开跑」那半句没有按建议删掉，因为抽屉里的决策卡不显示按钮说明。交互建议采纳一条（停在规划确认期间任务面板的返回按钮改为「返回规划确认」）；两条现状已满足；不采纳三条（显示默认模型、离开抽屉时确认未保存改动、画布顶部常驻提示条）。
17. **停在规划确认期间，选中的节点占据抽屉**。理由：审查发现原实现里决策卡一直占着抽屉，用户点节点打不开编辑器，而这正是规划后暂停要解决的场景。只对 `plan_signoff` 这样做，其他决策不变。
