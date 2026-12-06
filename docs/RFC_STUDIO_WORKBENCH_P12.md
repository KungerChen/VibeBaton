# VibeBaton Studio Workbench, Phase 12: 运行失败后的模型诊断与受控处置

- **期号**：起草时编为 Phase 11；2026-12-05 用户把计划体检定为 Phase 11，本期顺延为 **Phase 12**。分支名 `feat/p11-failure-diagnosis` 与 LOG 中含 `p11-` 的条目 ID 保持原样，正文的期号已统一改为 12。
- **状态**：**已按本稿实现，用户于 2026-12-05 验收**（分支 `feat/p11-failure-diagnosis`），没有经过自举运行，所以不写入 `.baton/00_RFC.md`。实现与本稿的偏离见 `LOG.md` 中 ID 含 `p11-` 的各条。2026-12-06 把最新 `main`（Phase 10、Phase 11、门禁超时与可见性、测试提速之后）合入本分支，补齐「与 Phase 10 的依赖」第 2、3 条的衔接，待拍板的 9 项由用户全部按默认做法确认。以下为起草时的状态说明：草稿，未立项，未开工；用户已决定不等 Phase 10 合入，本期在独立分支上与 Phase 10 并行施工。
- **日期**：2026-12-04
- **来源**：用户在失败决策面板上提出的需求（增加「让模型评估失败」、可追问的对话、授权后由模型处理、设置开关），经讨论修改为下文方案，两处分歧已于 2026-12-04 由用户拍板（见「已拍板决策」）。动机与验收夹具取自自举运行 `run-20261204-181955-26e68a` 的真实失败。下文代码事实均按 2026-12-04 的 `main`（`73dfaab`）核对，行号可能随后续提交漂移。

### 真实案例（动机与夹具原型）

运行 `run-20261204-181955-26e68a`（`overnight`，Phase 10 自举，`start_sha` 为空，没有引导会话的 `launch_request_id`）。任务 `M1-T02` 的 `verify_cmd` 是 `python -m unittest tests.test_approval_policy_web tests.test_web_server`，`allowed_paths` 是 `src/vibebaton/web_server.py`、`src/vibebaton/engine.py`、`src/vibebaton/db.py`、`tests/test_approval_policy_web.py`、`tests/approval_policy_fixtures.py`，不含 `tests/test_web_server.py`。该文件第 645 行断言 `/api/config/roles` 的返回键恰好是六个（`config_path`、`providers`、`roles`、`budget_profile`、`model_catalog`、`limits`），而任务要求在返回里加上 `policies`。`critical_executor`（`codex_sub:gpt-6.2-sol@max`，`escalate_role` 与 `assignee_role` 相同，所以不会升级）连试 3 次，用时 1043.5s、729.6s、476.6s，三次门禁都是 `exit=1`。自愈 2 次耗尽后，任务、里程碑 M1、运行依次判 `FAILED`，运行摘要只有 “Milestone M1 failed.”。另一个失败用例 `test_live_stream_emits_status_changes_and_new_events_then_closes_on_shutdown`（`tests/test_web_server.py:1469`）的原因**未确认**：`last_error` 截断在 1000 字符，正好切掉了它的回溯；门禁回执的 `output_tail` 被 `http.server` 访问日志占满（该运行早于 `5d6fe10`）。该运行没有 `limits_in_force` 事件，也就是没有设硬限额。当时面板上只有「重试失败任务」「稍后处理」两个按钮，重试接口不接收任何说明。以上内容经只读查询 `.baton/state.sqlite`（`mode=ro`）核对。

起草期间，这条运行已被人工修复（LOG `20261204-214500-p10-run-allowed-paths-retry`，与本草稿同时写入，尚未提交）。修复方法是：直接编辑运行目录下的 `01_PLAN.dag.json`，为 9 个任务补上白名单，并在任务描述末尾加一句范围说明（不得为掩盖回归而削弱或删除断言）；原计划另存为备份，然后调用无说明的 `/retry`，运行恢复为 `RUNNING`。这正是本草稿「扩大白名单后重试」动作的手工版本。本期要把它变成有校验、有事件、可幂等的动作，并保持计划文件不可变（改为事件叠加），这样审计时能看出谁、依据什么、扩大了哪些路径。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 失败决策面板 | 按钮固定是「重试 / 停止并重新规划（仅限会话运行）/ 稍后处理」，主按钮永远是重试。「稍后处理」只是前端状态，不写事件 | `web/src/components/guided/ContextDrawer.tsx:491-531`（重试主按钮 `:520-521`）；挂载与可决策判定见 `GuidedWorkbench.tsx:833-837`、`:1623-1635`；「稍后」只调用 `setResolvedDecisionKey`（`GuidedWorkbench.tsx:1634`）；主按钮仲裁见 `GuidedWorkbench.tsx:1153-1167`；横幅见 `GuidedFailedBanner.tsx:17`、`GuidedWorkbench.tsx:1504-1508` |
| 失败文案 | 英文在 `guided.m3.failed`，位于 `messages.ts:224-236`；中文同名段位于 `:632-644`（与任务书所写「中英各一份都在 632 行附近」不同，英文段在 224 行） | `web/src/i18n/messages.ts:224`、`:632` |
| 重试接口 | `POST /api/runs/<id>/retry` 不读请求体；只接受 `FAILED`，重置后续跑并派生守护进程 | `web_server.py:204`（路由）、`:3724-3743`；`db.py:932-968` 的 `retry_failed_run` 在 `BEGIN IMMEDIATE` 内把 FAILED 任务和里程碑置回 PENDING、清零 `self_heal_count` 与 `review_reject_count`，写 `failure_retried`（`actor='human'`，payload 只有 `task_ids`） |
| 不带说明的原因 | 有意为之：不复用 `human_decision`，因为它会注入「业主已批准」的强指令；也不放一个传不到模型的输入框 | LOG `20261204-081900-failed-run-retry-decision`；批准措辞见 `engine.py:2381-2394`；返工上下文在 `engine.py:2395-2396` |
| 门禁失败分支 | 自愈 → 升阶（`schedule_step_up`）→ 升级角色 → 判 `FAILED`；`last_error` 截断为 1000 字符 | `engine.py:1801-1869`（`[:1000]` 在 `:1866`）；白名单越界分支 `:1760-1791` |
| 白名单外失败测试 | 已能识别，并写进反馈、`mechanical_gate_caught.payload.out_of_scope_tests` 和 `last_error`，但**不改状态机**，耗尽后仍判 `FAILED` | `engine.py:1811-1827`；`gates.py:156`（`out_of_scope_failing_tests`）。任务书说这些改动未提交，核对结果是已在 `5d6fe10`（2026-12-04 21:07）提交，并由 LOG `20261204-210500-gate-feedback-and-parallel-tests` 记录。当前工作区里未提交的只有四个受保护路径 |
| 失败现场 | 任务结束时 `finally` 删除任务工作树和任务分支，失败那次尝试的代码差异不保留；留下来的是里程碑分支、门禁回执和每次调用的提示词与输出 | `engine.py:2064-2065`；`git_ops.py:645-646`（`branch -D`）；回执 `evidence.py:119-130`，`output_tail` 取 4000 字符（`evidence.py:19`、`:115`）；调用落盘在 `.baton/runs/<id>/prompts/*.md`、`out/*.json` |
| 白名单语义 | `allowed_paths` 为空表示**不限制**；校验只看规范化后的 glob 匹配 | `git_ops.py:733-746`（`bool(allowed_paths) and not _matches_any_glob(...)`） |
| 任务规格来源 | 续跑时从 `runs.plan_path` 指向的计划文件重读规格；目前没有任何运行中修改 `allowed_paths` 的机制 | `engine.py:1374-1381` |
| 门禁超时 | 固定 1800 秒，引擎调用时不传超时，配置里也没有对应项 | `gates.py:199`、`:271`；`engine.py:888` |
| 只读机制 | 专家会诊使用隔离检出：只能从 `HEAD` 检出，跟踪文件去掉写权限；CLI 带只读参数；结束后做脏检查（含被忽略文件） | `panel_isolation.py:111-142`（`start_point="HEAD"` 在 `:129`）、`:166-177`、`:180-191`；用法见 `panel.py:694-731`（违规记 `read_only_violation` 并删除传输输出）；只读命令改写见 `engine.py:87`、`:1311-1312` |
| 无仓库调用 | 头脑风暴和 RFC 格式化在临时目录里调用模型，不挂载仓库 | `brainstorm.py:1113-1145`；`rfc_format.py:362-397`（`dispatch_read_only`） |
| 头脑风暴对话 | 同步请求，前端没有超时；模型选择支持 `requested_l0_model`，会校验 provider 已配置；助手回复用 Markdown 渲染 | `web_server.py:2771-2876`（校验在 `:2793-2816`）；`brainstorm.py:1214`；`GuidedBrainstormStep.tsx:93-104`（`BrainstormTurn`） |
| 默认模型与选择控件 | 运行级模型调用优先用引导会话的 `selected_l0_model`，其次按角色顺序取第一个就绪的；前端用 `L0ModelSwitcher`，选项来自 `/api/guided/l0-models` | `web_server.py:2939-2954`（`_l0_dispatch`）；`brainstorm.py:1044-1110`（优先顺序 `:1075`）；`web_server.py:2628-2648`；`L0ModelSwitcher.tsx:16-27` |
| 表达风格 | 只存在浏览器 `localStorage`（设备级），只有签收页使用；服务端完全不知道它 | `web/src/lib/expressionStyle.ts:3-16`；`Preferences.tsx:20-50`；`GuidedSignOffPanel.tsx:340`、`:458`；`signOffOutcome.ts:107`。`src/` 下没有 `expression_style` |
| Markdown 渲染 | 有现成组件 `MarkdownView` 和 `MarkdownInline` | `web/src/components/ui/MarkdownView.tsx:230`、`:234`；用于 `BottomDock.tsx:255`、`GuidedSignOffPanel.tsx:1005` 等 |
| 布局 | 右侧抽屉固定 360px，宽度小于 1100px 时改为单列；已有宽弹窗 `Modal wide`（60rem） | `GuidedWorkbench.css:242`、`:292-294`；`ui/Modal.tsx:18`、`:55`；`ui.css:261-263`；先例 `BattleReportModal.tsx:100` |
| 硬限额计量 | 只统计运行事件流里的 `role_invoked`（次数）和 `role_completed`（时长、费用）；限额取自运行内的 `limits_in_force` 快照 | `report.py:300-436`；引擎派发前检查 `engine.py:720-731`，触限处理 `:443-519`。终态运行进入 `_pause_for_limit` 会直接抛 `RunLimitPause`，不写 `limit_reached`（`:452-461`） |
| 会诊是否计入限额 | **计入，但有条件**：运行设了限额（`_limited_runs`）或开启交叉复核时，会诊调用会写 `role_invoked` 并在派发前检查限额；两者都没有时，只在会诊事件里记费用。Web 层直接发起的运行级模型调用（如 `/api/runs/<id>/translations` 的通俗说明）**不计入** | `engine.py:1281`、`:1313-1316`、`:1066-1085`；`report.py:372-374`；`web_server.py:2917-2937`（`translation.translate_texts` 的参数里没有 store，按签名判断） |
| 设置作用域 | 设置中心只有两种作用域徽章：`device`（浏览器本地）和 `project`（`baton.toml`）；项目级上限通过 `PUT /api/config/limits` 写入 | `settings/ScopeBadge.tsx:3`；`ProjectDefaults.tsx:117-169`；`web_server.py:148`、`:2121`；`config.py:184-191`、`:436` |
| 开关二次确认 | 已有「开关触发确认弹窗」的先例 | `guided/CrossReviewConfirmModal.tsx:9-26`（基于 `ui/Modal`） |
| 晨报、事件、导出 | `failure_retried` 目前没有中英文标签（界面直接显示原始键），晨报里计入 `other` | `liveEvents.ts:139-145`（兜底）；`report.py:982`、`:1038`；导出映射在 `case_export.py:459` 附近 |
| Phase 10 现状 | 未合入：`src/`、`web/src/` 中没有 `decision_kind`、`decision_id`、`approval_policy`（`rfc_format.py:326` 是 Codex 的 CLI 参数，与此无关） | `grep` 核对 |

## Goals

1. **失败后先有一份可信的只读诊断**：运行进入 `FAILED` 后，引擎（不依赖 Studio 是否打开）自动在隔离只读检出里调用一个与失败执行者不同的模型，至多一次。产出结构化结论（失败类别、根因、证据引用、建议动作）和 Markdown 叙述报告。进度、时间、状态、门禁回执这类事实由服务端从运行记录确定性取出，与模型文本分开展示。诊断调用计入 `[limits]` 硬限额。
2. **把「处理问题」收敛为有类型、可审计的处置动作**：模型只能**提出**动作，由服务端或引擎校验并执行，写事件、幂等。首期动作：带说明重试、给失败任务扩大 `allowed_paths` 后重试、延长门禁超时后重试、停止并重新规划（沿用现有接口）。默认每个动作都由用户逐次点击确认；项目设置「诊断后直接执行建议的处置」（默认关）打开后，引擎可以在护栏内自动执行一个动作。
3. **失败面板按失败类别给出唯一主按钮，并提供可恢复的追问对话**：抽屉放摘要和唯一主按钮；完整报告与只读追问对话放进宽弹窗，叙述受「表达风格」影响并按 Markdown 渲染。对话和报告落盘到运行目录并写事件，可恢复，可进入脱敏导出。没有引导会话的运行（CLI、MCP、自举）同样可用。

## Constraints

- **沿用 Phase 10 的长期约束**：后端保持 Python 3.11+ 纯标准库，`tests/test_stdlib_only.py` 持续通过；不改 `web/package-lock.json`；遵循 Unslop 九遍检查与 [tokensContract.test.ts](../web/src/styles/tokensContract.test.ts)（字号五级令牌，字重 `400/500/600`，间距 4px 网格，计数用 `tabular-nums`，不用表情、渐变、卡片套卡片、呼吸动画）。每个操作面（上下文抽屉失败面板、诊断宽弹窗、危险开关确认框）在任何状态下至多一个 `data-primary="true"`。中英文文案键严格对称，英文纯 ASCII、句首大写。绿色令牌 `--status-passed` 只用于真实门禁回执，诊断类别、建议动作和自动处置标记一律用中性令牌。四个受保护路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状：施工期验证一律用临时仓库夹具，不写本仓库自己的 `baton.toml`。每轮只推进一个可验证目标，并追加 `LOG.md` 与 `LOG-INDEX.md`。
- **只读保证（诊断与对话阶段）**：诊断调用只在 `panel_isolation.prepare_isolated_worktree` 产生的检出里运行。CLI 必须带 `read_only_cli_flags` 给出的只读参数；拿不到只读参数的 CLI 不能当诊断模型，返回 `400`，自动诊断时跳过该候选。调用结束先跑 `tree_is_dirty`，再读输出；一旦变脏，记 `failure_diagnosis_failed`（`reason = "read_only_violation"`），删除该次传输输出，**不展示、不保存任何结论和建议动作**。追问对话不挂载仓库，沿用 `rfc_format.dispatch_read_only` 在临时目录调用，上下文只有事实包与诊断报告。主工作树、运行分支、任务分支在诊断与对话期间不得出现任何写入。
- **处置动作的边界**：模型输出里的动作只是**建议**，必须经过和人工点击相同的服务端校验器，校验失败就不显示为可执行按钮。任何动作都不得绕过：物理路径白名单校验机制本身（`check_path_whitelist` 与 `revert_disallowed_files` 不改；扩大白名单只追加具体文件路径，不允许 glob 或目录，扩大后的集合必须非空）、门禁回执（重试后照常重跑 `verify_cmd` 取证，绝不复用旧回执）、最终合并的人工验收（`READY_FOR_FINAL_GATE` 之后的流程不变）。计划文件 `01_PLAN.dag.json` 保持不可变；白名单扩展和超时调整以事件叠加，由引擎读取。
- **「直接执行」的护栏**（仅在 `[diagnosis].auto_apply = true` 时生效）：
  1. 每次失败至多自动执行一个动作。自动动作执行后，若同一任务再次失败，引擎只做自动诊断，不再自动处置，运行停在 `FAILED` 等人（防循环）。判定完全由事件推导：最近一条 `failure_retried` 的 `source == "auto_apply"` 且 `task_ids` 包含本次失败的任务。
  2. 可自动执行的动作只有三种：`retry`（仅限诊断类别为 `transient`）、`retry_with_scope`（仅限 `deterministic`，且每条新增路径都必须出现在确定性信号 `out_of_scope_tests` 里，不能只凭模型断言）、`retry_with_gate_timeout`（仅限该任务最近一次失败回执是 `exit_code == 124`）。`stop_and_replan` 会改动蓝图和谱系，始终需要人工确认；`undetermined` 类别一律不自动处置。
  3. 自动执行的事件署名为引擎按项目设置执行：`actor = "engine"`，`source = "auto_apply"`，`setting = "diagnosis.auto_apply"`，并带 `diagnosis_id`。写入执行模型提示词的说明标为 “forwarded by the engine under the project setting”，**严禁**出现 `human project owner`、`approved` 等人工批准措辞。
  4. 自动执行同样服从 `[limits]`：诊断调用与重试后的执行调用都计入同一份运行用量；触限时引擎停下（诊断记 `failure_diagnosis_skipped`，`reason = "limit_reached"`；续跑后的派发照常进入现有 `PAUSED` 熔断），不再自动处置。
  5. 白名单校验机制、门禁回执、最终合并人工验收不受该选项影响。
- **事实与模型文本分离**：进度、时间戳、状态、尝试次数、用时、费用、门禁退出码、白名单与命令，一律来自服务端事实包 `facts`，界面直接渲染，不交给模型复述后再展示。模型叙述在界面上单独成区，并标注模型名和「模型分析，可能有误」。结构化字段（`category`、`recommended_action` 等）用英文枚举，由服务端校验，不受表达风格和语言影响。
- **计入限额**：诊断和每一轮对话都按现有计量写 `role_invoked` 与 `role_completed`（角色名 `failure_diagnostician`，带 `artifact_key`），因此自动进入 `compute_run_limit_state`、底栏「终端」和 `/api/runs/<id>/artifacts/<key>`。派发前若 `compute_run_limit_state(...)["reached"]` 不为空，就不调用模型，写 `failure_diagnosis_skipped`，接口返回 `409 RUN_LIMIT_REACHED`。不写 `limit_reached`：该事件的语义是暂停，而失败运行不会被暂停。
- **兼容性**：`POST /api/runs/<id>/retry` 不带请求体时，行为与今天完全一致，现有测试不改。CLI 和 MCP 不新增必填参数。`GET /api/config/roles` 的返回键集合不变（`tests/test_web_server.py:645` 钉死了它），诊断设置走独立接口。

## Non-Goals

- 让模型直接修改仓库、运行任意命令、执行 Git 操作，或拥有任何「最高权限」。
- 引擎内前置拦截：机械门禁因 `allowed_paths` 之外的测试失败、自愈耗尽时改判 `WAITING_HUMAN`（范围修订卡点），而不是 `FAILED`。理由：这需要新增卡点类型，与 Phase 10 M3 的 `decision_kind` 和 `decision_id` 模型重叠（LOG `20261204-210500` 已因此暂缓）；而且会改变整套失败语义和大量既有测试（LOG `20261204-081900`）。本期用「失败 → 诊断 → 扩大白名单后重试」覆盖同一场景，代价是多一个失败周期。等 Phase 10 合入后另立一期，复用 `decision_kind = "task_scope_amendment"` 实现（见「仍待用户拍板」第 2 条）。
- 诊断时重跑 `verify_cmd` 或任何测试，以补全被截断的门禁输出。理由：执行仓库代码会产生写入（被忽略的缓存文件也会让 `tree_is_dirty` 判脏），与只读保证冲突。
- 诊断与自动处置覆盖 `WAITING_HUMAN`、`PAUSED`、`COMPLETED` 运行，或覆盖单任务内的中途失败；本期只处理运行级 `FAILED`。
- 把表达风格改成项目级或服务端持久化；它仍是设备级，只随请求传递。
- 重新设计失败通知（桌面与 Webhook 投递不变）。

## Architecture & Deliverables

| 分期 | 可独立验收的交付范围 | 对应验收条目 | 施工顺序 |
| --- | --- | --- | --- |
| **M1 · 只读诊断内核、事实包与对话后端** | 新模块 `diagnosis.py`（事实包、确定性信号、目标模型选择、提示词、输出解析与校验、隔离调用、计量与落盘）；`panel_isolation.prepare_isolated_worktree` 增加 `start_point`；`config.py` 的 `[diagnosis]`；引擎失败后的自动诊断钩子；`GET/POST /api/runs/<id>/diagnosis`、`POST /api/runs/<id>/diagnosis/chat`、`GET/PUT /api/config/diagnosis` | 第 1–6、9 条 | 首个里程碑 |
| **M2 · 受控处置动作与重试说明注入** | `/retry` 扩展字段与统一事务；`task_scope_extended`、`gate_timeout_extended` 事件及引擎读取；重试说明注入执行提示词；`auto_apply` 护栏 | 第 7、8、10–12 条 | M1 之后；与 M3 并行（文件集合不相交） |
| **M3 · Studio 失败面板、诊断宽弹窗与对话** | 新组件 `FailureDiagnosisSummary`、`FailureDiagnosisDialog`、纯函数 `failureDiagnosis.ts`；`FailedRunDecisionPanel` 接入；`client.ts` 新方法；表达风格随请求传递 | 第 13–16 条 | M1 之后；与 M2 并行 |
| **M4 · 设置、晨报与导出投影、全范围核验** | 新组件 `settings/DiagnosisDefaults.tsx`（两个项目级开关与危险确认）；`report.py`、`liveEvents.ts`、`case_export.py` 的事件映射；双语双主题、键盘与 375px 走查 | 第 17–20 条 | M2、M3 都完成后串行 |

### M1 · 只读诊断内核、事实包与对话后端

1. **新模块 [diagnosis.py](../src/vibebaton/diagnosis.py)（新增，纯标准库）**：
   - `failure_facts(store, run_id) -> dict`：确定性事实包，内容包括：运行（`status`、`mode`、`summary`、`created_at`、`finished_at`、有无引导会话）；里程碑和任务状态表；对每个 FAILED 任务给出 `allowed_paths`、`verify_cmd`、`attempts`、逐次执行模型、用时与费用（取自 `role_completed`）、门禁回执（`exit_code`、`duration_sec`、`output_tail`，取自 `evidence.gate_receipts`）、`last_error`、`out_of_scope_tests`（取自 `mechanical_gate_caught`）；`limit_state`（取自 `compute_run_limit_state`）；`failure_epoch`，即当前失败之前 `failure_retried` 事件的条数（首次失败为 `0`）。
   - `failure_signals(facts) -> dict`：确定性信号，包括 `timed_out`（最近回执 `exit_code == 124`）、`exec_error`（有 `task_exec_error`）、`out_of_scope_tests`、`repeated_gate_failure`（同一 `verify_cmd` 连续 ≥2 次以相同非 124 退出码失败）。
   - `pick_diagnosis_target(cfg, repo, failed_model, requested=None)`：用户显式指定时按 `web_server.py:2793-2816` 的规则校验；否则的候选顺序是：引导会话的 `brainstorm.selected_l0_model`（只读读取，与 `_l0_dispatch` 一致），然后是 `brainstorm._provider_dispatch` 的角色优先顺序（`brainstorm.py:1075`）。跳过与失败执行模型同为 `provider:model`（忽略 `@effort`）的候选，也跳过拿不到只读参数的 CLI。若只剩同一模型，则照常使用，并在结论里标 `heterogeneous: false`。夹具场景下（26e68a 的阵容）应得到 `agy_sub:gemini-4-carbon@medium`。
   - `run_failure_diagnosis(store, cfg, repo, run_id, *, trigger, target, locale, expression_style, credentials_path)`，按以下顺序执行：
     1. 限额预检；
     2. 写 `failure_diagnosis_started`；
     3. 用 `prepare_isolated_worktree(repo, run_id, "diagnosis", f"d{n}", start_point=<失败里程碑分支，缺失时用运行分支或 HEAD>)` 准备检出；
     4. 写 `role_invoked`，调用 `cli_runner.invoke_provider`（命令按 `engine._panel_read_only_command` 的方式改写为只读），写 `role_completed`；
     5. 用 `tree_is_dirty` 检查；
     6. 解析输出；
     7. 用 `reset_and_remove` 清理检出；
     8. 落盘并写 `failure_diagnosis_completed` 或 `failure_diagnosis_failed`。

     提示词由事实包、信号、失败任务的最后一次执行输出摘要和 RFC 快照摘录组成，并明确要求「不执行代码、不写文件」。
   - 输出契约：Markdown 叙述 + 一个 ` ```json ` 代码块，字段为 `category`（`"transient" | "deterministic" | "undetermined"`）、`root_cause`（≤300 字符）、`evidence`（引用事件 ID 或 `path:line`）、`recommended_action`（`{ "kind": "retry" | "retry_with_scope" | "retry_with_gate_timeout" | "stop_and_replan" | "none", "task_id", "add_paths", "gate_timeout_sec", "note" }`）。服务端校验：JSON 缺失或非法时，`category` 记为 `undetermined`、`recommended_action` 记为 `null`；模型判 `transient`，但信号显示 `repeated_gate_failure` 或 `out_of_scope_tests` 非空时，降为 `undetermined` 并记 `category_overridden: "conflicts_with_signals"`；`recommended_action` 必须通过 M2 的同一组校验器做干跑（M1 先实现路径与超时校验函数，M2 接入事务），不通过则置 `null` 并记原因。
   - 落盘：`.baton/runs/<id>/diagnosis/<diagnosis_id>/report.md`（叙述）、`result.json`（结构化结论 + 当时的 `facts` 快照 + `target` + `heterogeneous`）、`chat.jsonl`（每轮一行：`role`、`content`、`model`、`at`）。调用的提示词与原始输出仍按现有约定写到 `prompts/<artifact_key>.md` 与 `out/<artifact_key>.json`。`artifact_key` 取 `diagnosis_<n>` 和 `diagnosis_<n>_chat_<k>`，满足 `schemas.is_worktree_id`。
   - 事件（均为 `actor = "engine"` 或 `"human"`，其中 `trigger` 区分 `auto` 与 `manual`）：
     - `failure_diagnosis_started`：`{ diagnosis_id, trigger, target, failure_epoch }`
     - `failure_diagnosis_completed`：`{ diagnosis_id, category, recommended_action, heterogeneous, report_path, failure_epoch }`
     - `failure_diagnosis_failed`：`{ diagnosis_id, reason: "read_only_violation" | "isolation_error" | "provider_error" | "invalid_output" }`
     - `failure_diagnosis_skipped`：`{ reason: "limit_reached" | "disabled" | "no_read_only_target", failure_epoch }`
     - `failure_chat_turn`：`{ diagnosis_id, turn, artifact_key }`
2. **[panel_isolation.py](../src/vibebaton/panel_isolation.py)**：`prepare_isolated_worktree` 与 `run_isolated` 增加关键字参数 `start_point: str = "HEAD"`，透传给 `create_worktree`（现为 `:129` 的硬编码）。现有调用点不变。
3. **[config.py](../src/vibebaton/config.py)**：新增 `DiagnosisSettings(auto_on_failure: bool = True, auto_apply: bool = False)`，解析可选的 `[diagnosis]` 表，加入 `:436` 的表类型校验；非布尔值抛 `ValueError`。表缺省时等同默认值。
4. **引擎钩子（[engine.py](../src/vibebaton/engine.py)，只改 `execute_run`）**：`execute_run`（`:998-1035`）在释放执行锁之后，若结果为 `FAILED`、`cfg.diagnosis.auto_on_failure` 为真、且当前 `failure_epoch` 下还没有 `trigger == "auto"` 的 `failure_diagnosis_started`，就调用 `diagnosis.run_failure_diagnosis(trigger="auto")`。这覆盖守护进程、CLI（`cli.py:247`、`:257`）和 MCP 发起的运行。叙述默认使用 `DEFAULT_EXPRESSION_STYLE` 的等价值，语言见「仍待用户拍板」第 4 条。诊断在锁外进行，不阻塞用户重试：若诊断完成时运行已不是同一 `failure_epoch` 的 `FAILED`，结论照常落盘，但标 `superseded: true`，不再作为当前决策展示。M2 的自动处置也挂在这里。
5. **Web 接口（[web_server.py](../src/vibebaton/web_server.py)，路由须插在 `:201` 的通配 `GET /api/runs/([^/]+)` 之前）**：
   - `GET /api/runs/<id>/diagnosis`：返回 `{ facts, signals, diagnoses: [{ diagnosis_id, trigger, status, category, recommended_action, heterogeneous, superseded, target, created_at }], current_id, report_markdown, chat: [...] }`。只读取事件授权过的路径（同 `evidence.read_artifact` 的做法），不接受客户端给出的文件路径。
   - `POST /api/runs/<id>/diagnosis`：请求体 `{ model?: "provider:model@effort", locale: "zh" | "en", expression_style?: { tone, clarity, structure } }`，用于手动诊断或换模型重诊。仅 `FAILED` 可用，否则返回 `409 RUN_NOT_FAILED`；同一运行已有进行中的诊断时返回 `409 DIAGNOSIS_IN_PROGRESS`。在后台线程执行，立即返回 `202 { diagnosis_id, status: "running" }`，完成情况经现有 `/api/runs/stream` 事件推送。`expression_style` 三个字段按 `expressionStyle.ts:6-10` 的枚举校验，非法时返回 `400`。
   - `POST /api/runs/<id>/diagnosis/chat`：请求体 `{ diagnosis_id, message, locale, expression_style? }`，同步返回 `{ reply, turn, responding_model, facts_at }`，与头脑风暴同为同步模式。服务端从 `chat.jsonl` 读取历史，客户端不提交历史。上下文 = 最新事实包（每轮重新确定性生成）+ 诊断报告 + 历史；走 `dispatch_read_only`；同样先做限额预检，并写 `role_invoked`、`role_completed`、`failure_chat_turn`。`superseded` 的诊断只读不可追问，返回 `409 DIAGNOSIS_STALE`。
   - `GET/PUT /api/config/diagnosis`：读写 `{ auto_on_failure, auto_apply }`，写入方式与 `PUT /api/config/limits`（`:2121`）一致。

### M2 · 受控处置动作与重试说明注入

1. **扩展 `POST /api/runs/<id>/retry`（[web_server.py](../src/vibebaton/web_server.py) `:3724` + [db.py](../src/vibebaton/db.py) `:932`）**：请求体所有字段都可选，空体行为不变。
   - `note`（≤4000 字符）、`note_source`（`"human" | "diagnosis"`）、`diagnosis_id`、`idempotency_key`（≤128 字符）。
   - `scope_extension: { task_id, add_paths: [...] }` 的校验：`task_id` 必须是本运行的 FAILED 任务，且原 `allowed_paths` 非空；`add_paths` 为 1–10 条仓库相对 POSIX 路径，不得是绝对路径或盘符，不含 `..`、反斜杠、glob 元字符，不在 `.baton/` 或 `.git/` 下，不被现有 `allowed_paths` 覆盖；每条必须是失败里程碑分支上已跟踪的文件，或出现在该任务的 `out_of_scope_tests` 中。
   - `gate_timeout_sec`：只有当被重试任务最近一次回执为 `exit_code == 124` 时才接受，取值范围为当前生效值到 7200 之间（不含下界）。
   - `retry_failed_run` 扩展为 `retry_failed_run(run_id, *, note=None, note_source=None, diagnosis_id=None, scope_extension=None, gate_timeout_sec=None, idempotency_key=None, actor="human", source="human")`，在同一个 `BEGIN IMMEDIATE` 事务内完成：幂等重放检查（在 `failure_retried` 事件里查同一 `idempotency_key`，命中则原样返回，不写新事件）；若带 `diagnosis_id`，核对其 `failure_epoch` 等于当前值，否则返回 `409 DIAGNOSIS_STALE`；写 `task_scope_extended`（`{ task_id, added_paths, previous_allowed_paths, effective_allowed_paths, diagnosis_id, failure_epoch, actor, source }`）和 `gate_timeout_extended`（`{ timeout_sec, previous_timeout_sec, task_ids, diagnosis_id, actor, source }`）；扩展 `failure_retried` 的 payload，加入 `note`、`note_source`、`diagnosis_id`、`idempotency_key`、`source`、`applied`；`actor` 取调用者，不再硬编码 `'human'`。
   - 响应在原字段之外增加 `applied: { scope_extension_event_id, gate_timeout_event_id, note }`。
2. **引擎读取（[engine.py](../src/vibebaton/engine.py)）**：
   - `_execute_task` 开头（`:1645-1651` 附近）计算生效白名单 = `spec.allowed_paths` 加上该任务全部 `task_scope_extended.added_paths`。白名单校验（`:1761`）、越界测试识别（`:1811`）、提交过滤（`:1872-1873`）和提示词中的白名单（`:2356-2360`）都改用生效集合。`git_ops` 不改。
   - 若该任务被最近一条 `failure_retried` 覆盖且带 `note`，提示词增加独立一节 `## Retry Note`。措辞分三种：
     - `note_source == "human"`：“The project owner added this note when retrying after a failure.”
     - `note_source == "diagnosis"`：“A failure diagnosis by <model>, forwarded by the project owner when retrying.”
     - 自动执行：“A failure diagnosis by <model>, forwarded by the engine under the project setting `diagnosis.auto_apply`.”

     这一节与 `Authoritative Human Project Owner Decision`（`:2381-2394`）分开，绝不包含 `APPROVED` 或 `human project owner explicitly approved`。若该任务有 `task_scope_extended`，这一节还要固定追加一句范围说明（沿用 LOG `20261204-214500` 人工修复时的措辞）：新增文件只在本任务规定的行为变化使断言过时处更新，不得为掩盖回归而削弱或删除断言。
   - `_run_gates`（`:883-888`）读取该运行最新的 `gate_timeout_extended.timeout_sec`（没有则为 1800），作为 `run_gate_suite(..., timeout_sec=...)` 的参数。
3. **自动处置（`execute_run` 钩子的后半段）**：自动诊断完成、`cfg.diagnosis.auto_apply` 为真，且同时满足以下条件时，以 `actor = "engine"`、`source = "auto_apply"` 调用同一个 `retry_failed_run`，`idempotency_key = f"auto:{run_id}:{failure_epoch}"`，然后在同一进程内 `resume_run` 并再次 `execute_run`（只再进入一次）：
   - 结论未被 `superseded`；
   - `recommended_action.kind` 在三种可自动执行的动作之内，并满足 Constraints 中各自的前置条件；
   - 防循环条件不成立；
   - 运行限额未触；
   - Phase 10 已合入时，还要满足「与 Phase 10 的依赖」第 3 条的策略条件。

   任一条件不满足时，写 `failure_auto_apply_skipped`（`{ diagnosis_id, reason }`），运行留在 `FAILED`。

### M3 · Studio 失败面板、诊断宽弹窗与对话

1. **纯函数 `web/src/components/guided/failureDiagnosis.ts`（新增）**：`primaryFailureAction(diagnosis, facts, hasSession)` 返回唯一主动作，规则如下：

   | 诊断状态 / 类别 | 主按钮 | 其余按钮（次要） |
   | --- | --- | --- |
   | 未开启、进行中、失败、被跳过，或 `undetermined` | 重试失败任务 | 让模型诊断（或重新诊断）、停止并重新规划（有会话时）、稍后处理 |
   | `transient` | 重试失败任务；若建议为 `retry_with_gate_timeout` 且校验通过，主按钮改为「延长门禁超时到 N 秒后重试」 | 带说明重试、查看诊断 |
   | `deterministic` 且 `retry_with_scope` 通过校验 | 「把 N 个文件加入白名单后重试」（列出路径） | 重试、停止并重新规划（有会话时）、查看诊断 |
   | `deterministic`，没有可执行建议 | 有会话时为停止并重新规划，否则为查看诊断 | 重试 |

   所有执行类按钮都会先打开确认步骤，明确列出将写入的事件效果（新增路径、超时值、注入说明的全文）。用户确认后才调用 `/retry`，并带上 `diagnosis_id` 与新生成的 `idempotency_key`。
2. **抽屉摘要 `FailureDiagnosisSummary.tsx`（新增）**：由 `FailedRunDecisionPanel`（`ContextDrawer.tsx:505`）渲染在失败详情下方，只改动该组件的按钮区，其余不动。内容包括：事实行（失败任务、尝试次数、累计用时、最后一次退出码，全部取自 `facts`）、类别标签（中性令牌）、一句 `root_cause`、模型名与「模型分析，可能有误」提示、「查看完整诊断与追问」入口，以及上表决定的唯一主按钮。诊断进行中显示静态文字状态，不用脉冲动画。
3. **宽弹窗 `FailureDiagnosisDialog.tsx`（新增）**：基于 `ui/Modal` 的 `wide`（`Modal.tsx:18`，60rem）。分为三区：「运行记录（确定性）」表格；「模型分析」区，用 `MarkdownView`（`ui/MarkdownView.tsx:234`）渲染 `report.md`；「追问」对话区，复用 `BrainstormTurn`（`GuidedBrainstormStep.tsx:93`）渲染每一轮。另有模型选择（`L0ModelSwitcher`，选项来自 `getL0Models()`，默认值取服务端 `pick_diagnosis_target` 的结果并标出「已避开失败执行模型」）、「用所选模型重新诊断」。对话区上方常驻只读说明：「对话只读，不会修改仓库；处置需在抽屉里确认」。弹窗内唯一主按钮是「发送」。弹窗不提供执行类按钮，执行入口只在抽屉，以保证每个操作面只有一个主按钮。在 375px 下弹窗占满视口宽度。
4. **客户端与状态（`web/src/api/client.ts`）**：新增 `getRunDiagnosis(runId)`、`startRunDiagnosis(runId, body)`、`sendDiagnosisChat(runId, body)`，并让 `retryRun(runId, body?)` 接受 M2 的可选字段。诊断与对话请求一律附带 `useExpressionStyle()` 的当前值和界面语言。表达风格只影响叙述（`report.md` 与对话回复），结构化字段与 `facts` 不受影响。
5. **文案**：在 `messages.ts` 中英两侧新增 `guided.m3.diagnosis` 段（新段落，不改 `failed` 段既有键），键名完全对称。

### M4 · 设置、晨报与导出投影、全范围核验

1. **`web/src/components/settings/DiagnosisDefaults.tsx`（新增）**：由 `SettingsCentre.tsx` 在项目默认区（`:84` 附近）多挂一行，不改 `ProjectDefaults.tsx`。
   - 「失败后自动诊断（只读）」默认开，带 `<ScopeBadge scope="project" />`。
   - 「诊断后直接执行建议的处置」默认关，带 `<ScopeBadge scope="project" />`。打开时，先弹出基于 `ui/Modal` 的警告确认框（先例 `CrossReviewConfirmModal.tsx`），写明后果：“隔夜无人值守时，模型的建议可能被自动执行：扩大任务白名单、延长门禁超时并重试，这会产生模型花费；每次失败至多自动执行一次，停止并重新规划始终需要你确认，最终合并仍需你验收”。确认框唯一主按钮是「仍要开启」，「取消」是次要按钮。确认后才调用 `PUT /api/config/diagnosis`；关闭时不需要确认。
   - **作用域建议：项目级**。原因：自动诊断和自动处置都由引擎在守护进程里执行，CLI 与 MCP 发起的运行也要生效，引擎读不到浏览器的 `localStorage`；设备级设置在这里根本不会被看到。
2. **晨报、事件与导出（[report.py](../src/vibebaton/report.py)、[liveEvents.ts](../web/src/i18n/liveEvents.ts)、[case_export.py](../src/vibebaton/case_export.py)）**：
   - `derive_briefing` 新增计数 `diagnoses`（`failure_diagnosis_completed`）、`failure_actions`（`failure_retried`，并区分 `source` 为人工还是 `auto_apply`）。`task_scope_extended` 与 `gate_timeout_extended` 进入重点摘要。本期新增的事件和 `failure_retried` 都不再落入 `other`。
   - `liveEvents.ts` 为全部新事件以及 `failure_retried` 补中英文标签与摘要；自动执行显示「引擎按项目设置执行」，不使用人工批准的文案。
   - `case_export.py` 把诊断报告与对话正文经 `sanitize_text` 脱敏后纳入导出，把 `failure_diagnosis_*` 与 `task_scope_extended` 映射进轨迹。

## 与 Phase 10 的依赖

Phase 12 不依赖 Phase 10 的任何交付物：失败运行处于终态，不是 `WAITING_HUMAN` 卡点，所以不需要 `decision_id` 或 `decision_kind`。两期在同一批文件上并行，衔接规则如下。

1. **两期都会改的文件，以及 Phase 12 的触碰范围**：

   | 文件 | Phase 10 改动 | Phase 12 只改这些位置 |
   | --- | --- | --- |
   | `src/vibebaton/engine.py` | `_execute_task` 的 `PLAN_AMENDMENT` 分支、里程碑循环、策略快照读取 | `execute_run` 末尾的钩子（一处调用 `diagnosis.py`）；`_execute_task` 开头计算生效白名单与重试说明（一处）；`_build_task_prompt` 增加一个可选参数；`_run_gates` 的超时参数 |
   | `src/vibebaton/db.py` | `/resolve` 事务、`decision_id` 持久化 | 只改 `retry_failed_run` 的签名和函数体 |
   | `src/vibebaton/web_server.py` | 路由表、`/resolve`、`/approval-policy`、`/api/config/roles` 增加 `policies` | 路由表新增 4 行；`_post_run_retry` 读取请求体；其余处理函数放进新文件 `src/vibebaton/web_diagnosis.py`（以模块级函数被处理器调用） |
   | `src/vibebaton/config.py` | `[policies]` 规范化 | 新增 `[diagnosis]` 数据类与解析函数，`:436` 的元组加一项 |
   | `src/vibebaton/report.py`、`case_export.py`、`web/src/i18n/liveEvents.ts` | 新增四类策略事件 | 各自新增独立分支或映射项，不改既有分支 |
   | `web/src/components/guided/ContextDrawer.tsx`、`GuidedWorkbench.tsx` | 决策面识别 `decision_kind`、「按新策略放行」主按钮、运行总览切档 | 只改 `FailedRunDecisionPanel`（`:491-531`）的属性与按钮区；`GuidedWorkbench` 只在 `:1623-1635` 传入诊断数据；`primaryTarget` 仲裁（`:1153-1167`）**不新增目标**，沿用 `failed_decision` |
   | `web/src/i18n/messages.ts`、`web/src/api/client.ts` | 新增策略文案与接口 | 新增独立的 `guided.m3.diagnosis` 段和独立方法；`retryRun` 只增加可选参数 |
   | `tests/test_web_server.py` | `:645` 的键集合要加入 `policies` | **不改**；Phase 12 的测试放进新文件 `tests/test_failure_diagnosis.py`、`tests/test_failure_actions.py`、`tests/test_failure_diagnosis_web.py` |

   Phase 10 独有、Phase 12 不碰的文件：`schemas.py`、`git_ops.py`、`GuidedDecisionModal.tsx`、`GuidedLaunchBar.tsx`、`ProjectDefaults.tsx`。Phase 12 独有的新文件：`diagnosis.py`、`web_diagnosis.py`、`failureDiagnosis.ts`、`FailureDiagnosisSummary.tsx`、`FailureDiagnosisDialog.tsx`、`DiagnosisDefaults.tsx`，以及上述三个测试文件。
2. **后合入一方的衔接点**：
   - 若 Phase 10 先合入，Phase 12 变基时：
     - `retry_failed_run` 的幂等键格式与 Phase 10 `/resolve` 的 `idempotency_key` 取同一校验函数（长度与字符集）；
     - `failure_retried` 和自动处置事件补上 Phase 10 的策略版本字段（`policy_version`，取 `effective_approval_policy(run_id)` 的版本），便于晨报对照；
     - `report.derive_briefing` 的计数表合并两期新增键，并保证 `other == 0` 的断言同时覆盖两期事件；
     - `liveEvents.ts` 的标签表合并。
   - 若 Phase 12 先合入，Phase 10 合入时需在 `_execute_task` 的 `PLAN_AMENDMENT` 改动中保留生效白名单的计算（不要改回 `spec.allowed_paths`），并在 Phase 10 的叶子任务判定里同样使用生效白名单。
3. **自动处置与审批策略的关系**：
   - Phase 10 已合入时，`retry_with_scope` 的自动执行还要求运行的生效门禁集**不含** `task_scope_amendment`；在 `step_by_step` 档位，扩大白名单始终需要人工确认。另外两种自动动作不受审批档位限制，但写事件时附带当时的策略版本。
   - Phase 10 未合入时，只看 `[diagnosis].auto_apply` 一项。
4. **语义交接**：Phase 10 M2 让里程碑级收敛耗尽后退回 `WAITING_HUMAN` 而不是 `FAILED`。合入后，这类情况不再触发 Phase 12 的诊断，属于预期行为。Phase 12 的验收夹具只使用任务级机械门禁失败，两期合入顺序如何都不影响夹具结论。
5. **并行与串行**：Phase 12 内部，M1 先行；M2（`db.py`、`engine.py`、`web_server.py` 的重试部分）与 M3（只改 `web/`）的文件集合不相交，可以并行；M4 必须在 M2、M3 都完成后串行进行。与 Phase 10 之间，M1 与 M3 基本只新增文件，可随时施工；M2 会改 `engine.py` 的 `_execute_task`，应在 Phase 10 M2 合入后再做最终变基并全量回归。

## 已拍板决策（2026-12-04）

1. **权限模型：两段式**。诊断与聊天只读；用户授权后，模型只提出有类型的处置动作，由引擎或服务端执行并记事件。不存在「最高权限」。用户原提议「授权后模型可处理问题，给予最高权限」不采用。
2. **默认授权**：「失败后自动诊断（只读）」开关默认开；处置动作默认需要用户逐次点击确认；另设项目级选项「诊断后直接执行建议的处置」，默认关，打开时必须弹出警告并二次确认，警告写明后果（隔夜无人值守时模型的建议可被自动执行：扩大白名单、重试并产生花费）。

## 已拍板决策（2026-12-06，下列 9 项全部按默认做法）

正文已按下列各条的默认做法编写并实现，用户于 2026-12-06 确认全部采用，未作改动。

**与 Phase 10 的衔接（2026-12-06 已实现）**：Phase 10 先合入，按「与 Phase 10 的依赖」第 2、3 条补齐三处：
- 自动执行 `retry_with_scope` 前读取运行的生效审批策略，门禁集含 `task_scope_amendment` 时跳过并记 `failure_auto_apply_skipped`（`reason = "approval_policy_requires_confirmation"`），延长超时与普通重试不受影响；
- 带诊断信息的重试写 `task_scope_extended`、`gate_timeout_extended`、`failure_retried` 时附上当时的 `policy_version`（运行没有策略快照时不写；无参数的普通重试保持原有载荷）；
- 重试、`/resolve` 与策略更新的 `idempotency_key` 统一由 `approval_policy.validate_idempotency_key` 校验（1 到 128 个字母、数字或 `._:-`）。
- 另外，门禁时限与 2026-12-06 合入的项目配置 `policies.gate_timeout_sec` 合并：平时取项目配置，失败重试延长过则取二者较大值；诊断事实包里的当前时限取自最近的 `gate_started` 或延长事件。

1. **「直接执行」的护栏细节**（已写入 Constraints 和验收第 11–12 条）：
   - (a) 每次失败至多自动执行一个动作，同一任务在自动动作之后再次失败就停下；
   - (b) 署名为 `actor = "engine"`、`source = "auto_apply"`、`setting = "diagnosis.auto_apply"`，并带 `diagnosis_id`；
   - (c) 计入并服从 `[limits]`，触限即停；
   - (d) 可自动执行的动作限于 `retry`（瞬时类）、`retry_with_scope`（确定性类）、`retry_with_gate_timeout`（超时类），`stop_and_replan` 永不自动执行。理由：前三者都不改动蓝图和谱系，可以通过回滚运行撤销；停止重规划会终结当前运行，并生成新的 RFC 和子运行；
   - (e) **本草稿的补充**：自动扩大白名单时，每条路径都必须出现在确定性信号 `out_of_scope_tests` 里，不能只凭模型给出的路径。代价是：越界的不是测试文件（例如共享源码模块）时，不会自动扩大；
   - (f) 设置为项目级，理由见 M4 第 1 条。
2. **引擎内前置拦截**（白名单外测试导致自愈耗尽时，转人工卡点而不是 `FAILED`）：本草稿建议列为 Non-Goal，等 Phase 10 合入后另立一期，理由见 Non-Goals。另一种做法是本期直接做，代价是与 Phase 10 M3 的卡点模型冲突，并要改大量既有失败语义测试。
3. **「延长门禁超时后重试」是否进入本期**：现在门禁超时固定 1800 秒且不可配置（`gates.py:199`、`engine.py:888`），本动作要新增运行级的超时叠加事件。依据是 LOG `20261204-081900` 记录的真实超时失败。上限暂定 7200 秒（固定常量，不做成配置项）。用户可以把这个动作砍掉，只保留另外三种。
4. **自动诊断叙述用什么语言**：引擎没有界面语言和表达风格。默认做法是：语言跟随 RFC 快照（含中文则用中文，判断方式同 `brainstorm._prefers_zh` 的思路），风格取 `DEFAULT_EXPRESSION_STYLE` 的等价值。用户在 Studio 里手动重诊时，按当前语言和风格重新生成，这会多一次计费调用。
5. **自动诊断在执行锁之外运行**：好处是不阻塞用户立即重试；代价是可能和用户的重试并发，产生一份标为 `superseded` 的诊断，费用照计。另一种做法是持锁诊断，期间重试返回 `409`。
6. **旧运行证据不全**：26e68a 这类旧运行没有逐次的失败用例清单，`last_error` 也截在 1000 字符。是否在本期给 `mechanical_gate_caught` 增加 `failing_tests` 字段（`engine.py:1828-1835`，与 Phase 10 共享 `_execute_task`）？默认**不加**，诊断只能把这类情况标为证据不足。
7. **「稍后处理」不写事件**（与任务书「每个动作都写事件」不同）：它不改任何状态，保持现在的前端行为（`GuidedWorkbench.tsx:1634`），避免给晨报的 `other` 计数和审计添加噪声。如果需要审计它，可以加一个 `failure_decision_deferred` 事件。
8. **扩大白名单用事件叠加，还是直接改计划文件**：LOG `20261204-214500` 的人工修复是直接改 `01_PLAN.dag.json` 并留备份。本草稿默认用事件叠加，计划文件保持不可变，理由是审计可追溯、并发更安全。代价是引擎在 `_execute_task` 里多一步合并，且界面上未开始的任务要从事件推导出生效白名单。
9. **追问对话不挂载仓库**：默认只给事实包和诊断报告（临时目录，`dispatch_read_only`），成本低，且不必每轮都建隔离检出。代价是追问时模型不能重新翻看代码；如需翻看，可以每轮使用隔离检出，代价是每轮多几秒到几十秒，并多一次脏检查。

## Verification & Acceptance Criteria

1. **只读保证（正例）**：Python 测试用假 CLI 提供方完成一次诊断，断言：调用的 `cwd` 位于 `.baton/worktrees/<run_id>/` 之下；命令带有 `read_only_cli_flags` 给出的参数；结束后 `tree_is_dirty` 为假，检出已移除；主工作树 `git status --porcelain` 与诊断前逐字节一致；对话轮次的 `cwd` 不在仓库内。
2. **只读保证（反例）**：假提供方在检出里写入一个文件（分别测试已跟踪文件、新文件、被忽略文件三种），断言：写入 `failure_diagnosis_failed`（`reason = "read_only_violation"`）；不存在 `report.md` 和 `result.json`；`out/diagnosis_<n>.json` 已删除；`GET /api/runs/<id>/diagnosis` 不返回任何类别或建议动作；界面主按钮仍是「重试失败任务」。
3. **自动诊断只触发一次，且覆盖所有入口**：分别经 CLI `baton start`、MCP `baton_start`、Web 启动跑出一次任务级 `FAILED`，三种入口各产生恰好 1 条 `trigger = "auto"` 的 `failure_diagnosis_started`；对同一失败重复调用 `execute_run`（旧版 `FAILED` 早退路径）不再触发；`auto_on_failure = false` 时数量为 0。
4. **异构默认模型**：使用 26e68a 的阵容（`critical_executor = codex_sub:gpt-6.2-sol@max`），`pick_diagnosis_target` 不返回 `codex_sub:gpt-6.2-sol@*`；只剩这一个就绪模型时可以返回它，但标 `heterogeneous: false`；显式指定未配置的 provider 时返回 `400`。
5. **限额计入与触限**：给运行设 `max_invocations = N`，构造失败时已用 `N-1` 次。断言：自动诊断写 1 对 `role_invoked` 与 `role_completed`，使 `compute_run_limit_state` 的 `invocations == N`；之后手动诊断与对话都返回 `409 RUN_LIMIT_REACHED`，写 `failure_diagnosis_skipped`，提供方调用次数为 0，没有新写 `limit_reached`；界面显示确定性事实，主按钮是重试。
6. **事实与叙述分离、表达风格只影响叙述**：同一假提供方以两种 `expression_style` 各诊断一次，断言：两次的 `facts` 与结构化字段（`category`、`recommended_action`）完全相同，提示词中只有叙述风格段不同；界面上的时间、尝试次数、退出码取自 `facts`，不出现在模型 Markdown 区。
7. **26e68a 式夹具（核心验收）**：在临时仓库中复现：既有测试文件钉死接口返回键集合，任务要求新增一个键，`verify_cmd` 同时运行该文件，`allowed_paths` 不含它。依次断言：
   - (a) 任务自愈耗尽后运行为 `FAILED`，`mechanical_gate_caught.payload.out_of_scope_tests` 含该文件；
   - (b) 自动诊断类别为 `deterministic`，建议 `retry_with_scope`，并通过校验；
   - (c) 抽屉的唯一主按钮是「把 1 个文件加入白名单后重试」；
   - (d) 用户确认后写 `task_scope_extended`（`actor = "human"`）与 `failure_retried`（带 `diagnosis_id`）；
   - (e) 重试中白名单校验使用扩展后的集合，`verify_cmd` 重新执行并生成新的 `exit_code == 0` 回执，任务 `PASSED`，计划文件字节不变；
   - (f) 同一 `idempotency_key` 重放不产生第二条事件。
8. **校验器反例**：`add_paths` 为 `**`、`../x`、绝对路径、`.baton/state.sqlite`、未跟踪且不在 `out_of_scope_tests` 中的路径、超过 10 条，或原 `allowed_paths` 为空时，均返回 `400`，且无任何事件写入；`gate_timeout_sec` 在最近回执不是 124 时，或取值超过 7200 时，返回 `400`；`diagnosis_id` 的 `failure_epoch` 过期时返回 `409 DIAGNOSIS_STALE`；空请求体的 `/retry` 与现有 `test_web_server` 用例行为一致。
9. **瞬时类主按钮仍是重试**：假提供方第一次执行返回非 `ok`，构造 `task_exec_error` 导致失败。断言诊断类别为 `transient`，主按钮是「重试失败任务」；门禁 `exit_code == 124` 的夹具中，主按钮是「延长门禁超时到 N 秒后重试」，确认后 `_run_gates` 以该值调用 `run_gate_suite`。模型判 `transient`、但信号有 `repeated_gate_failure` 时，类别被降为 `undetermined`。
10. **重试说明注入**：带 `note` 重试后，下一次执行提示词含 `## Retry Note` 与原文；三种来源各自使用规定措辞；全部提示词中不出现 `APPROVED`、`human project owner explicitly approved`，也不出现 `Authoritative Human Project Owner Decision` 小节（除非另有真实 `human_decision`）。
11. **直接执行与护栏**：`auto_apply = true` 时，在第 7 条夹具上断言：
    - (a) 无人工操作即写 `task_scope_extended` 与 `failure_retried`，二者都是 `actor = "engine"`、`source = "auto_apply"`，并带 `diagnosis_id` 与 `setting`，执行提示词使用引擎署名措辞；
    - (b) 让同一任务在自动动作后再次失败：产生第二次自动诊断，但写 `failure_auto_apply_skipped`（`reason = "repeat_after_auto_apply"`），运行停在 `FAILED`；
    - (c) 新增路径不在 `out_of_scope_tests` 中，或建议为 `stop_and_replan`、`undetermined` 时，不自动执行；
    - (d) 限额已触时不自动执行；
    - (e) 自动重试后到达 `READY_FOR_FINAL_GATE` 时仍需人工终验，不会自动合并。
12. **危险开关的二次确认**：在设置中心打开「诊断后直接执行建议的处置」时弹出警告框，在用户点「仍要开启」之前不发出 `PUT /api/config/diagnosis`；取消后开关仍为关；关闭开关无需确认；两个开关都显示项目级徽章；`baton.toml` 缺省 `[diagnosis]` 时读到 `{ auto_on_failure: true, auto_apply: false }`。
13. **无引导会话的运行可用**：对一条由 MCP 发起、没有会话的失败运行（复现 `start_sha` 为空的旧版运行），Studio 在「最新运行」路径（`GuidedWorkbench.tsx:835`）下显示诊断摘要、宽弹窗与对话，「扩大白名单后重试」可用，「停止并重新规划」不出现。
14. **对话落盘与恢复**：进行 3 轮对话后重启 Web 服务并刷新页面，对话按原顺序恢复（来自 `chat.jsonl`）；每轮都有 `failure_chat_turn` 事件，以及可经 `/api/runs/<id>/artifacts/<key>` 读取的提示词与输出；重试后旧诊断标为 `superseded`，对话变为只读，发送接口返回 `409 DIAGNOSIS_STALE`。
15. **Markdown 渲染**：报告中的标题、列表、表格、代码块与行内代码经 `MarkdownView` 渲染为对应元素，不以原始 `#`、`|`、反引号文本显示；对话中助手回复同样按 Markdown 渲染，用户消息按纯文本显示。
16. **单主按钮与双语**：Vitest 覆盖 `primaryFailureAction` 的全部分支，以及抽屉、宽弹窗、危险确认框在各状态下 `data-primary="true"` 至多 1 个；`messages.ts` 新增键中英对称，英文纯 ASCII、句首大写；类别标签与自动处置标记不使用 `--status-passed`；`tokensContract.test.ts` 通过。
17. **晨报、事件与导出**：包含全部新事件的运行在 `derive_briefing` 中 `other == 0`，人工与自动处置分开计数；`liveEvents.ts` 对新事件和 `failure_retried` 都有中英文标签；脱敏导出包含诊断报告与对话，且经过 `sanitize_text`（构造的密钥字符串被替换）。
18. **键盘与窄屏**：在 `1280×860` 桌面纯键盘与 `375×812` 触屏宽度下，覆盖中英文与深浅主题，走通「失败 → 自动诊断摘要 → 打开宽弹窗追问 2 轮 → 换模型重诊 → 确认扩大白名单重试」。焦点环清晰可见，`Esc` 能关闭弹窗并把焦点还给触发按钮，全程没有横向溢出。
19. **并行施工不破坏既有契约**：`tests/test_web_server.py:645` 的键集合断言在 Phase 12 分支上不变；`git diff --stat` 显示 Phase 12 对共享文件的改动只落在「与 Phase 10 的依赖」表列出的位置。
20. **全量门禁**：全量 Python 单元测试、前端测试、TypeScript 类型检查与生产构建全部通过。

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```
