# VibeBaton Studio Workbench, Phase 26: 运行中模型调用的实时输出与阻塞计数

- **状态**：已立项生效（2026-12-11）。Phase 25 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P25.md](../docs/RFC_STUDIO_WORKBENCH_P25.md)。由宿主会话（Fable 5.2 High）起草；经 Fable 5.2 Medium 对照代码复核一轮（阻断 6、应改 10、小问题 7），已逐条裁决并改入。用户已授权按推荐值推进，文末列出自行拍板的决策供复核。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 4 节；`docs/NEXT_STEPS_ANALYSIS.md` 9.1（用户已确认的候选）。
- **代码事实**：按 `main`（`b5eba2c`）核对。实现与审查以符号名为准，行号只作提示。
- **施工方式**：不自举。宿主定计划并终审；核心实现交 Opus 5.5 XHigh，批量工作交 Opus 5.5 Medium，代码审查交 Fable 5.2 Medium。见 `docs/UPCOMING_PHASES_PLAN.md` 8.2。
- **施工基线**：从 `main` 的立项提交开独立分支和工作树施工。主工作区里别的会话未提交的文件（含 `.baton/baton.toml`、`messages.ts`、`index.css`）不会出现在工作树里；合回 `main` 时按既有做法先按字节备份、合入后原样还原并逐行核对。

## 动机

一个核心任务常常要跑 15 到 45 分钟。这期间画布上只有计时器在走，看不到模型在做什么，也分不清它是在干活还是卡住了。门禁命令已经有实时日志（任务和里程碑的抽屉里都能看到），模型调用没有。

另外，运行停下来等人决策时，收件箱和决策卡只说「有一项待处理」，看不出这一项卡住了后面多少工作。

## Goals

1. **看到正在运行的模型调用的输出**：点开运行中的任务或里程碑，抽屉里跟随显示当前这次调用到目前为止的输出；底坞「终端」页签里点开一个还在跑的调用也一样。
2. **输出是可读的**：Codex、Claude、AGY 逐行输出的 JSON 事件被整理成「模型说了什么、调用了什么工具」的文字；可以切到原始输出。
3. **决策卡和收件箱显示卡住了多少工作**：这一项卡住本里程碑几个任务，后面还有几个里程碑、几个任务在等。
4. **零回归**：实时输出只是旁路多写一份文件。调用的结果、用量、计费、限流判断、超时判断与现在完全相同；写这份文件失败不影响调用。

本期不改任何默认命令模板。Codex 的默认模板本来就逐行输出，开箱就有实时输出；Claude 和 AGY 的默认模板是结束后一次性输出，怎样改成流式、现在有什么代价，写进文档（见「默认模板不动」）。

## Constraints

本期不改表结构，不改引擎调度，不改 `/artifacts` 与 `/gate-logs` 两个既有接口，不改 `GateActivity`。

### 旁路落盘（`cli_runner.run_provider_cli`）

`run_provider_cli` 与 `invoke_provider` 新增仅关键字参数 `live_file: Path | None = None`，后者原样传给前者（HTTP 提供方忽略它）。不传时行为与现在逐字节相同。传了之后：

- 子进程启动成功之后、开始读管道之前，创建父目录并用 `gate_log_io.open_gate_log(live_file, "ab")` 打开（不存在就新建，追加写；只打开单链接的普通文件，不跟随符号链接；Windows 上允许别的进程同时读）。这个函数不负责清空旧文件，那是引擎的事（见下）。
- `_drain` 读到 **stdout** 的每一块字节，在照常累积到内存、更新 `last_activity` 之后，原样写进这个文件并立即刷新。stderr 不写。
- 文件最多写 16 MiB（常量 `MAX_LIVE_OUTPUT_BYTES`）。写满之后不再写，调用照常继续。
- 打开或写入时出现 `OSError`，从这一刻起这次调用不再旁路写，不抛出，不记事件。
- 文件在子进程被回收之后关闭（正常结束、超时、被杀、异常、协程被取消都一样）。
- 不改内存里的累积上限，不改限流正则的匹配对象，不改停滞与硬超时的判断。

不做脱敏。这份文件的内容就是调用结束后写进产物的 stdout，`/artifacts` 接口今天也是原样提供产物。

### 引擎接线（`engine._dispatch_provider`）

- 实时文件的路径是 `<run_dir>/live/<artifact_key>.log`，`<run_dir>` 用 `db.run_directory()` 取。
- **记下 `role_invoked` 事件之前**，不论提供方是什么类型，先删除这个路径上已有的文件（没有就算了，删不掉也不报错）。这样同一个键被再次派发（限流重试、备用提供方、改走 HTTP）时，旧调用的输出不会被当成新调用的。
- CLI 类型的提供方调用时传 `live_file`；HTTP 提供方不传。经 `_dispatch_provider` 的调用（`_invoke_role` 与 `_invoke_panel_provider`）都因此带上；失败诊断、助手、头脑风暴等不经它的调用不带。
- **记下 `role_completed` 事件之后**：状态为成功时删除这个文件（删不掉就留着）；其他状态保留，供排查。调用抛异常或被取消、没有 `role_completed` 时文件也保留。

### 可读整理（新模块 `src/vibebaton/live_output.py`）

纯函数，除了读指定的文件不碰任何状态，不调用 `subprocess`，不从 `web_server` 导入。

`render_line(line: str) -> str` 把一行原始输出变成要显示的文字（可能是空串；下面说「显示一行」的都带结尾换行）。先按 JSON 解析这一行：

- **不是 JSON**：显示这一行，超过 2,000 个字符截断。
- **是 JSON 但不是对象**：不显示。
- **是对象**：按下面的顺序判断它属于哪一家，只看列出的取值；都不属于就按「通用」处理。
  1. **AGY**：顶层 `event` 是 `init`、`step_update`、`result` 之一。字段在与事件同名的子对象里：
     - `step_update`：取子对象 `step_update`。它的 `step_type` 为 `agent_response` 且 `text_delta` 是字符串时，原样显示这段增量，**不补换行**；这一条同时 `state` 为 `DONE` 时再补一个换行。没有 `text_delta` 的 `agent_response` 不显示。`step_type` 为 `tool` 且 `state` 为 `ACTIVE` 时显示一行 `> <tool_name> <tool_info.parameters 的紧凑 JSON，最多 160 字符>`；其他状态的工具步骤不显示。
     - `result`：取子对象 `result`。`status` 为 `SUCCESS` 时显示一行 `[done]`，否则显示一行 `[error] <status>`。
     - `init`：不显示。
  2. **Codex**：顶层 `type` 是 `thread.started`、`turn.started`、`turn.completed`、`turn.failed`、`item.started`、`item.updated`、`item.completed`、`error` 之一。
     - `item.started` 且 `item.type` 为 `command_execution`：显示一行 `> <item.command，最多 300 字符>`。
     - `item.completed`，按 `item.type`：`agent_message` 显示 `item.text` 一行（可多行）；`reasoning` 显示一行 `· <item.text，最多 300 字符>`；`command_execution` 仅在 `item.exit_code` 是非零整数时显示一行 `  exit <code>`；`file_change` 显示一行 `> edit <各 changes[].path 用逗号连接，最多 300 字符>`；`mcp_tool_call` 显示一行 `> <item.server>.<item.tool>`；`web_search` 显示一行 `> search <item.query，最多 300 字符>`；`error` 显示一行 `[error] <item.message，最多 500 字符>`。
     - `error`：显示一行 `[error] <message，最多 500 字符>`。`turn.failed`：显示一行 `[failed]`。
     - 其余情况不显示。
  3. **Claude**：顶层 `type` 是 `system`、`assistant`、`user`、`result`、`rate_limit_event` 之一。字段在顶层和 `message` 里：
     - `assistant`：依次处理 `message.content` 里的块。`text` 块显示它的文字一行；`tool_use` 块显示一行 `> <name> <input 的紧凑 JSON，最多 160 字符>`；其他块不显示。
     - `system` 且 `subtype` 为 `task_summary`、`detail` 是非空字符串：显示一行 `· <detail>`。
     - `result`：`is_error` 为真时显示一行 `[error] <result，最多 500 字符>`，否则显示一行 `[done]`。
     - 其余情况不显示。
  4. **通用**：顶层有字符串字段 `text`、`message`、`content`、`delta` 之一（按这个顺序取第一个）就显示它一行（最多 2,000 字符）；否则不显示。

字段缺失或类型不对时按「不显示」处理，不抛异常。`>`、`·`、`[done]`、`[error]`、`[failed]`、`exit`、`edit`、`search` 是固定的英文符号，不本地化。

Claude 与 AGY 的事件形状取自 2026-12-11 在本机用真实命令行抓到的输出（Claude Code 2.1.317、agy 1.5.29），裁剪并去掉本机信息后由宿主提供为测试夹具 `tests/fixtures/live_output/claude_stream.jsonl`、`agy_stream.jsonl`。Codex 的形状取自现有解析测试和它的事件文档，没有真实样例（见「只需接受」）。

`read_chunk(path, offset, *, finished, raw, limit=262_144)` 从文件读一段并整理，返回显示文字、下一次的字节偏移、`eof`、`reset`、`capped`、是否可用：

- 用 `gate_log_io.open_gate_log(path, "rb")` 打开。打不开（不存在、是符号链接、硬链接数大于 1 等）：不可用。
- `offset` 大于文件大小：从 0 读起，`reset` 为真。
- 从 `offset` 起最多读 `limit` 字节，在读到的字节里找最后一个换行，只处理到它为止（含），下一次的偏移就在它后面。剩下的半行留给下一次。三种例外：
  - 读到了文件末尾、`finished` 为真：剩下的半行也处理，偏移到文件末尾。
  - 读到了文件末尾、`finished` 为假、一个换行都没有：不显示任何东西，偏移不变。
  - 读满了 `limit`、一个换行都没有（这一行比窗口还长）：从窗口末尾继续往后分块找下一个换行。找到了，显示一行 `[line longer than 256 KiB skipped]`，偏移到那个换行后面；直到文件末尾都没找到，`finished` 为真时同样显示这一行并把偏移放到文件末尾，为假时不显示、偏移不变。
- 每一行按 UTF-8 解码（`errors="replace"`），去掉行尾的 `\r`。`raw` 为真时不整理，每行原样显示（最多 2,000 字符）；否则交给 `render_line`。
- `eof`：返回的偏移等于读取时的文件大小。`capped`：文件大小不小于 `MAX_LIVE_OUTPUT_BYTES`。

### 接口 `GET /api/runs/{id}/live-output`

只读。处理函数 `_get_run_live_output(workspace, run_id)`，加进 `ROUTES`。查询参数：

- `target`（任务编号或里程碑编号）与 `call`（一条 `role_invoked` 事件的整数 id）二选一。都没有、都有、`call` 不是整数：`400`。
- `offset`：非负整数，缺省 0；不合法 `400`。
- `raw`：值为 `1` 时返回原始行。

找调用：

- `call`：这次运行里 id 等于它的 `role_invoked` 事件；没有就 `404`。
- `target`：这次运行里最后一条满足「`task_id` 等于它」或「`task_id` 为空且 `milestone_id` 等于它」的 `role_invoked` 事件。一条都没有时返回 `200`，`call` 为 `null`。里程碑编号因此只对到里程碑级的调用（评审、修复），不会对到它下面任务的调用。
- 调用是否还在跑，三个条件都满足才算：
  - 运行的状态是 `PLANNING`、`RUNNING` 或 `WAITING_HUMAN`（规划期间有规划器和专家小组的调用；等人决策时别的任务可能还在跑）。
  - 按 `evidence._invocations` 现有的配对规则，这条 `role_invoked` 没有配上 `role_completed`。
  - 它之后没有同样 `actor`、`task_id`、`milestone_id` 的更新的 `role_invoked`（被取消或抛了异常的调用不会有 `role_completed`，不能一直算在跑）。

找文件：`db.run_directory()` 下的 `live/<artifact_key>.log`，`artifact_key` 取自事件载荷并经 `is_worktree_id` 校验。这个文件只属于同一 `artifact_key` 下最后一条 `role_invoked`；请求的调用不是那一条时按不可用处理。

响应：

```json
{
  "call": {"id": 412, "artifact_key": "M1-T1_exec_1", "role": "critical_executor",
           "model": "gpt-6.2-sol@high", "task_id": "M1-T1", "milestone_id": "M1", "started_at": 1797050000.0},
  "running": true,
  "available": true,
  "offset": 18233,
  "text": "…",
  "eof": true,
  "reset": false,
  "capped": false
}
```

- `role` 与 `model` 从事件的 `actor`（`<role>:<model>`，按第一个冒号拆）取；`started_at` 是事件的 `created_at`。
- `call` 为 `null` 时其余字段为 `running: false, available: false, offset: 0, text: "", eof: true, reset: false, capped: false`。
- 不可用（没有文件）时 `text` 为空、`offset` 原样返回、`eof` 为真、`reset` 与 `capped` 为假。`running` 仍按上面的规则如实返回。
- 运行不存在：`404`。
- 读取运行用只读方式，不触发执行锁清理（与 `_get_run_diff` 相同）。接口不写任何东西。

`docs/guided2/session_contract.md` 新增「Live output」小节：文件位置与生命周期、接口、整理规则、`decision_blocking` 与收件箱的 `blocked`、以及怎样让 Claude 和 AGY 流式输出。

### 阻塞计数（新模块 `src/vibebaton/blocking.py`）

纯函数 `blocked_scope(tasks, milestones, *, task_id, milestone_id) -> dict`，输入是状态库里这次运行的任务行和里程碑行，输出：

```json
{"in_milestone": 3, "later_milestones": 2, "later_tasks": 7}
```

- 「未完成」指状态不是 `PASSED` 也不是 `SKIPPED`。里程碑按 `idx` 排序。
- **指到任务**（`task_id` 非空）：`in_milestone` 是这个任务所在里程碑里，从它出发沿依赖关系（别的任务的 `depends_on` 里有它，逐层传递）能到达的未完成任务数，含它自己（它自己未完成时）。只看同一里程碑里的任务，跨里程碑的 `depends_on` 忽略，与调度器一致。`later_milestones`、`later_tasks` 是这个里程碑之后未完成的里程碑数和其中未完成的任务数。
- **指到里程碑**（`task_id` 为空、`milestone_id` 非空）：`in_milestone` 是这个里程碑里未完成的任务数；`later_*` 同上。
- **都为空**（规划确认、整次运行级的决策和提醒）：`in_milestone` 为 0，`later_milestones`、`later_tasks` 是所有未完成的里程碑数和任务数。
- 编号对不上任何行、或运行还没有计划时三项都是 0。依赖从任务行的 `spec_json` 里取（可用 `evidence._task_dependencies`）；读不出来的当作没有依赖。

接出去的两处：

- 运行快照（`_run_snapshot`）新增顶层字段 `decision_blocking`：一个对象，键是每个打开的决策的 `decision_id`，值是按该决策的 `task_id`、`milestone_id` 算出的结果；没有打开的决策时是空对象。**`open_decisions` 的每一项保持原样**（它们被几条既有测试按整体相等断言，`_open_decision_payloads` 也被审批接口复用），所以不往里面加字段。
- `GET /api/inbox` 的每一项多一个 `blocked` 字段（`report.derive_inbox`），按这一项指到的任务和里程碑编号计算，总是一个对象。`derive_inbox` 现在不读任务和里程碑，要为每个出现在收件箱里的运行各读一次。

收件箱的排序不变。

### 默认模板不动

本期不改 `baton.example.toml`、`presets/cli_registry.json` 和仓库里的 `.baton/baton.toml`。原因是把 Claude 和 AGY 的默认输出改成流式之前，运行器里有三件事要先处理，它们都不属于「旁路多写一份文件」，单独立项更稳妥：

- **限流误判**。调用以非零退出时，运行器拿限流正则去搜全部 stdout 和 stderr。Claude 的流式输出每次都带一条 `rate_limit_event`，会被示例配置里的正则命中，于是任何失败的 Claude 调用都被当成限流去等冷却。
- **累积上限保留的是开头**。stdout 在内存里最多累积 16 MiB，超出的丢掉。流式输出里工具结果会重复出现在事件里，长任务可能超过上限，这时最后那条带结果和用量的事件会丢。
- **失败说明取的是开头**。引擎在几处用 stdout 的前 500 个字符当失败说明，流式输出的第一条是很长的初始化事件。

`session_contract.md` 的新小节写明：

- AGY：把命令里的 `--output-format json` 改成 `--output-format stream-json` 即可，其余参数不变。本机实测能跑，现有解析器取到的文字和用量正确。代价是上面第三条（失败说明变得不好读）。
- Claude：要改成 `--output-format stream-json` 并加 `--verbose`（不加会直接报错退出）。现有解析器取到的文字和用量正确，但上面三条都会遇到，其中限流误判会影响失败处理，**暂不建议开启**。

### 前端

**接口与类型**（`web/src/api/client.ts`）：`LiveOutputChunk` 类型与 `getRunLiveOutput(runId, {target?, call?, offset, raw?})`；运行快照类型加可选的 `decision_blocking`；`InboxItem` 加可选的 `blocked`。演示模式下 `getRunLiveOutput` 返回 `call: null` 的空结果。

**实时输出组件**（新组件 `web/src/components/guided/LiveCallOutput.tsx` 及样式、测试）。属性：加载函数 `load(offset, raw)`、模式（`target` 或 `call`）、是否启用、语言。

- 启用后立即取一次，之后每 2 秒取一次。停用或卸载时停止，晚到的结果丢弃；同一时刻最多一个请求在途。
- **什么时候停**：`call` 模式下，一次结果是「不在跑」且（`eof` 为真或不可用）之后停止。`target` 模式下启用期间一直轮询，因为同一个目标会接着开始下一次调用（执行之后是评审，退回之后重跑）。
- 把每次返回的 `text` 接在已有文字后面，用返回的 `offset` 取下一段。`reset` 为真时先清空。`call.id` 变了（同一个目标开始了新的调用）先清空并从 0 取。
- 已经显示了文字之后收到「不可用」（成功的调用结束后文件被删）：保留已显示的文字，按已结束处理。
- 只在内存里保留最后 400,000 个字符，超出的从头部丢掉，并在顶部显示一句「较早的输出已省略」。
- 默认贴底滚动。用户向上滚动后停止贴底，出现「回到最新」按钮，点了之后恢复贴底。
- 一个「原始输出」开关：切换后清空并从 0 重新取，带 `raw`。
- 各状态的一句说明：还没有调用（`call` 为空）；这次调用没有实时输出（一开始就不可用）；在跑但还没有任何文字（说明有些工具被配置成结束后才输出）；已结束；`capped`（输出太长，后面的没有记录）。
- 文字用等宽字体显示在可滚动的区域里，区域有可访问的名称。不做 Markdown 渲染。

**接入**：

- `GuidedWorkbench.tsx`：任务抽屉在任务状态为 `RUNNING` 或 `REVIEWING` 时渲染这个组件（`target` 模式，任务编号）；里程碑抽屉在里程碑状态为 `RUNNING` 时渲染（`target` 模式，里程碑编号）。先判断 `typeof runClient.getRunLiveOutput === 'function'`，没有就不渲染。
- `BottomDock.tsx` 的「终端」页签：新增一个可选的加载属性，不传时行为与现在完全相同。传了之后，点开一个调用时先用 `call` 模式取一次：结果是「在跑」时，这一行显示实时输出组件（接着轮询）；否则走现有的产物读取。调用结束后组件保留已显示的文字并标为已结束，不自动换成产物；再点开一次这一行就走产物读取。页签的集合不变。

**阻塞计数的显示**：

- 一个格式化函数把计数变成一句话，三项都是 0 或没有计数时返回空。中文例：「卡住本里程碑 3 个任务，后面还有 2 个里程碑、7 个任务在等」；只有后面的部分时：「后面还有 2 个里程碑、7 个任务在等」；只有本里程碑时：「卡住本里程碑 3 个任务」。英文对应，只用 ASCII 字符。
- 显示在三处：`DecisionInbox.tsx` 每一项的说明下面（取这一项的 `blocked`）；`ContextDrawer.tsx` 的 `RunDecisionPanel`；任务决策的内容（`GuidedDecisionModal.tsx`）。后两处按决策的 `decision_id` 从快照的 `decision_blocking` 里取，取不到就不显示。数字用 `tabular-nums`。
- 不加动画。颜色令牌遵守 `tokensContract.test.ts` 的白名单。

新文案放进 `messages.ts` 已有的分组或 `guided.m3` 之外，以 `i18n.test.ts` 不改就通过为准。界面文案在 M2 定稿时请 Gemini 顾问复核。

### 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. 不传 `live_file` 时 `run_provider_cli` 的行为不变；传了之后，返回的文字、用量、费用、退出状态、限流判断、超时与停滞判断与不传时相同。
2. 旁路写失败（目录建不出来、磁盘满、文件被占用）不影响调用结果，不抛异常。
3. 实时文件不超过 16 MiB；接口一次整理的窗口不超过 256 KiB。
4. `GET /api/runs/{id}/live-output` 只读，只会打开 `<run_dir>/live/` 下、文件名来自这次运行某条 `role_invoked` 事件 `artifact_key` 的文件；不跟随符号链接；调用前后事件数、三张表和执行锁不变。
5. 一个键下的实时文件不会被算到更新的调用头上：新调用的 `role_invoked` 记下之前旧文件已被删除。
6. 没有实时文件的情况（本期之前的运行、HTTP 提供方、已成功结束的调用）接口返回不可用，界面照常。
7. `blocked_scope` 只依赖传入的行，同样的输入得到同样的输出；跨里程碑的依赖不计入。
8. 快照里 `open_decisions` 的每一项不变；收件箱的排序不变。
9. `live_output.py` 与 `blocking.py` 不调用 `subprocess`，不从 `web_server` 导入。
10. 既有测试全部通过。既有测试文件只新增用例；某条钉死的测试非改不可时（例如有测试断言快照或收件箱项的完整键集合），先停下来向宿主说明理由。
11. 客户端没有 `getRunLiveOutput`、或它失败时，抽屉和底坞与现在一样；不给 `BottomDock` 传新属性时它的行为不变。

**只需接受（不算缺陷）**：

1. 实时输出不脱敏，与现有的产物接口一致。Studio 只监听本机。
2. 被配置成结束后一次性输出的工具（默认模板的 Claude、AGY，以及 Gemini 等），结束前实时输出是空的。本期不改默认模板。
3. 没有专门规则的工具只显示非 JSON 的行和带常见文字字段的事件；其余要切到原始输出看。
4. stderr 不显示。
5. 同一个产物键被重新派发时，上一次调用的实时输出被删除。
6. 成功结束的调用不保留实时文件。正在看的人会少看到结束前最后不到两秒的输出，界面保留已显示的文字并标为已结束，不自动换成产物。
7. Codex 的整理规则没有用真实输出验证过：2026-12-11 本机直接调用 `codex exec` 时所有模型都被拒绝（`model_not_in_accessible_catalog`）。规则按文档和现有测试里的形状写。
8. 阻塞计数是按计划结构算的静态数字，不考虑并行度和预计时间。`milestone_signoff` 决策指到的是刚通过的上一个里程碑，它的 `in_milestone` 总是 0。
9. 抽屉里只显示当前这次调用；看以前的尝试去终端页签。
10. 失败诊断、助手和头脑风暴的模型调用没有实时输出。冲突解决和专家小组的调用不带任务或里程碑编号，只能在终端页签里按调用打开；专家小组的调用只在记了 `role_invoked` 时才有。
11. 冲突解决之后重跑的门禁（事件的 `scope` 为 `merge`）在抽屉里仍然看不到实时日志；这是现状，本期不处理。
12. AGY 的一段回复如果以不带增量的 `DONE` 结束，它后面的一行会接在同一行上。
13. 被取消或抛了异常的调用留下的实时文件不会被清理。

## Milestones

### M1: 旁路落盘、整理、接口与阻塞计数

- **范围**：修改 `src/vibebaton/cli_runner.py`、`src/vibebaton/engine.py`（只在 `_dispatch_provider`）、`src/vibebaton/web_server.py`（一条路由、一个处理函数、`_run_snapshot`）、`src/vibebaton/report.py`（`derive_inbox`）、`docs/guided2/session_contract.md`；新增 `src/vibebaton/live_output.py`、`src/vibebaton/blocking.py`、`tests/test_live_output.py`、`tests/test_live_output_api.py`、`tests/test_blocking.py`、`tests/fixtures/live_output/`。
- **交付**：落盘及其失败隔离；引擎接线与文件的生命周期；三家的整理规则与原始模式；按偏移读取；接口；阻塞计数及两处接出；契约文档。
- **验证**：
  - `python scripts/run_tests_parallel.py test_live_output test_live_output_api test_blocking test_cli_usage_billing test_no_console_window test_web_server test_scene_mode_engine test_limits_api test_approval_policy_resolve_api`
  - 里程碑结束时在干净工作树里跑 `python scripts/run_tests_parallel.py`。

### M2: 实时输出组件、接入与阻塞计数显示

- **范围**：新增 `LiveCallOutput.tsx` 及样式、测试；修改 `web/src/api/client.ts`、`GuidedWorkbench.tsx`、`BottomDock.tsx`、`DecisionInbox.tsx`、`ContextDrawer.tsx`、`GuidedDecisionModal.tsx`、`web/src/i18n/messages.ts`，以及各自的测试文件（只新增用例）；`BottomDock` 的调用方按需传新属性。
- **交付**：组件的轮询、追加、重置、截断、贴底与原始开关；抽屉与终端页签的接入；阻塞计数的格式化与三处显示；文案定稿。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`；浏览器走查（验收第 8 条）。

M2 按本文的接口形状施工，与 M1 并行。

## Verification & Acceptance Criteria

1. **落盘**（用一个逐行打印并在两行之间停顿的子进程做替身）：
   - 传 `live_file` 时，子进程还没退出，文件里已经有先打印的那几行；结束后文件内容等于 stdout 的全部字节。
   - 传与不传，返回的 `CLIResult`（文字、用量、退出码、状态）相同；非零退出且输出里有限流字样时，两种情况下的状态也相同。
   - 父目录建不出来、文件写到一半变得不可写：调用照常成功，返回值相同。
   - stdout 超过上限（测试里把上限调小）：文件停在上限，返回的文字仍然完整。
   - stderr 的内容不出现在文件里。
   - 超时被杀的调用：文件里有被杀之前的输出，文件已关闭（能被删除）。
2. **引擎接线**：
   - CLI 提供方的调用带 `live/<artifact_key>.log`，HTTP 提供方不带。
   - 成功的调用结束后文件不在，失败的调用结束后文件还在。
   - 同一个键再次派发时，新调用开始前旧文件已不在；第二次改走 HTTP 提供方时也一样。
3. **整理**：
   - 两份真实样例夹具逐行整理后，Claude 的结果依次有 `> Read …`、`· Reading note.txt`、模型最后那句话和 `[done]`，没有别的行；AGY 的结果依次有 `> read_file …`、由多段增量拼成的完整一句话（中间没有换行，开头没有空行）和 `[done]`。
   - Codex：用构造的事件覆盖 `item.started` 的命令、`agent_message`、`reasoning`、非零与零退出码、`file_change`、`mcp_tool_call`、`web_search`、`error` 项、顶层 `error`、`turn.failed`，以及不显示的 `thread.started`、`turn.completed`。
   - 归属：顶层 `{"type":"error"}` 按 Codex 显示；带 `type` 但取值不在三家清单里的对象按通用规则处理（有 `text` 就显示）。
   - 非 JSON 行原样显示并截断到 2,000 字符；JSON 数组和数字不显示；字段类型不对（`content` 不是数组、`text_delta` 不是字符串、`step_update` 不是对象等）不抛异常。
4. **按偏移读取**：
   - 文件末尾是半行时不显示这半行，下一次从这半行的开头读；`finished` 为真时显示。
   - 空文件、运行中且只有半行的文件：不显示，偏移不变，不报错。
   - 一个多字节字符落在窗口边界上时不产生乱码。
   - `offset` 大于文件大小时从头读，`reset` 为真。
   - 一行比窗口长：显示一次跳过提示，偏移落在这一行的换行之后，接下来的内容正常；这一行还没写完且调用在跑时不前进也不报错。
   - `raw` 模式返回原始行。行尾是 `\r\n` 时不留下 `\r`。
   - 反复用返回的偏移读取直到 `eof`，拼起来的文字与一次读完的结果相同。
5. **接口**：
   - 运行中的调用：`target` 为任务编号和 `call` 为事件 id 都能取到同一份文字；连续两次请求，第二次用第一次返回的 `offset`，只拿到新增的部分。
   - `running`：有配对的 `role_completed` 时为假；同一 `actor`、任务、里程碑有更新的 `role_invoked` 时旧的那条为假；运行状态为 `PLANNING`、`RUNNING`、`WAITING_HUMAN` 时可以为真，为 `PAUSED`、`FAILED`、`COMPLETED` 时为假。
   - 目标没有任何调用：`200`，`call` 为 `null`。`call` 不存在：`404`。运行不存在：`404`。参数不合法（两个都给、都不给、`offset` 为负或非数字、`call` 非整数）：`400`。
   - 没有实时文件：不可用。同一 `artifact_key` 有更新的调用时请求旧的那条：不可用。
   - `live/` 下的文件硬链接数大于 1：不可用。是符号链接：不可用（当前系统建不了符号链接时跳过这一条）。
   - 调用前后事件数、`runs`、`tasks`、`milestones` 与执行锁不变。
   - `target` 为里程碑编号时取到的是该里程碑评审或修复的调用，不是它下面任务的调用。
   - `role`、`model` 与事件的 `actor` 一致。
6. **阻塞计数**：
   - 一个里程碑里 A 被 B 依赖、B 被 C 依赖、D 独立：指到 A 时 `in_milestone` 为 3；A 已通过而指到 B 时为 2；指到 D 时为 1。
   - 下游任务已 `PASSED` 或 `SKIPPED` 时不计。跨里程碑的 `depends_on` 不计入。
   - 指到里程碑、两个编号都为空、编号对不上、没有计划，各按规则返回。
   - 快照里 `decision_blocking` 的键与打开的决策一一对应，`open_decisions` 各项与本期之前逐项相等；收件箱的项带 `blocked`，顺序与本期之前相同。
7. **前端**：
   - 组件：启用后取一次并按间隔继续取；文字被追加；`reset` 和 `call.id` 变化时清空；`call` 模式下结束且到末尾后不再取，`target` 模式下继续取并能接上下一次调用；停用后不再取，晚到的结果不显示；显示过文字后收到不可用，文字保留并标为已结束；超过保留上限时丢掉头部并显示省略说明；各状态的说明文字；原始开关切换后从 0 重新取并带 `raw`。
   - 任务抽屉在 `RUNNING`、`REVIEWING` 时有组件，`PENDING`、`PASSED` 时没有；里程碑抽屉在 `RUNNING` 时有。客户端没有这个方法时都没有。
   - 终端页签：传了加载属性时，点开在跑的调用显示组件，点开不在跑的调用走产物读取；不传时与现在完全相同（既有测试不改就通过）。
   - 阻塞计数的一句话在三种组合下的中英文；三项都是 0 时不显示；收件箱项、运行决策卡、任务决策里各能看到；快照没有 `decision_blocking` 时不显示也不报错。
   - `tokensContract.test.ts`、`i18n.test.ts`、`oldShellRemoval.test.ts`、`BottomDock.test.ts` 和 `DecisionInbox.test.ts` 里既有的断言不改就通过。
8. **浏览器走查**：用测试夹具起一个进程内的 Studio，造一次运行：一个任务在跑、有一条未配对的 `role_invoked`，并由脚本每秒往它的实时文件里追加几行样例事件。确认：任务抽屉里文字持续增加并贴底；向上滚动后停止贴底，「回到最新」能恢复；原始开关能切换；脚本补上 `role_completed` 并删掉文件后，已显示的文字还在并标为已结束；终端页签里点开这个调用也能跟随；一个打开的决策在决策卡和收件箱里显示阻塞计数；中英文和深浅主题都正常。
9. **全量门禁**：
   ```bash
   python scripts/run_tests_parallel.py
   npm --prefix web test
   npm --prefix web run typecheck
   npm --prefix web run build -- --configLoader runner
   ```
   Python 全量在干净的工作树里跑。

## 已自行拍板的决策（待用户复核）

1. **本期不改默认命令模板**，Claude 和 AGY 默认仍是结束后一次性输出。理由：复核发现改成流式会带出三个运行器问题（失败的 Claude 调用被误判为限流、累积上限丢掉结尾的结果、失败说明变成初始化事件），都不在「旁路多写一份文件」的范围里。这三件事处理完再改默认值，记为后续事项。代价是本期开箱只有 Codex 有实时输出，AGY 要用户自己改一个参数。
2. **去掉「里程碑门禁日志看不到」这一项**。理由：复核查明里程碑的全量门禁事件本来就带里程碑编号，抽屉已经能显示；看不到的只有冲突解决之后重跑的那种门禁，很少见，记为已知限制。
3. **整理放在读取时做，落盘只写原始字节**。理由：落盘在调用的读管道循环里，越简单越不容易影响调用；整理规则以后可以改而不用重跑。
4. **实时输出不脱敏**。理由：流式脱敏要处理跨块的密钥，做不稳；内容与现有产物接口提供的相同，Studio 只监听本机。外网访问那一期（Phase 29）再统一处理。
5. **只写 stdout**。理由：三家工具的进展都在 stdout；stderr 多是工具自己的日志。
6. **成功的调用结束后删除实时文件，失败的保留**。理由：运行目录没有清理机制，全留下来会越积越多；失败时这份输出对排查有用。
7. **阻塞计数放在快照的新字段 `decision_blocking` 里，不加进 `open_decisions` 的每一项**。理由：那些项被几条既有测试按整体相等断言，生成它们的函数还被审批接口复用。
8. **收件箱不按阻塞数重新排序**。理由：收件箱是每次运行一项、按时间倒序；不同运行之间的阻塞数没有可比性，改排序会打乱已有的习惯。
9. **抽屉里不提供切换历史尝试**。理由：终端页签已经列出每一次调用。
10. **阻塞计数不接失败面板**。理由：失败面板已经有诊断和后续影响的说明；以后有需要再接。
11. **数值**：实时文件 16 MiB、单次窗口 256 KiB、轮询 2 秒、界面保留 400,000 字符、单行 2,000 字符。理由：与门禁实时日志的上限一致，单次响应在几百 KB 以内。
