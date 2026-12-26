# VibeBaton Studio Workbench, Phase 16: 全站位置注册表与助手跳转

- **状态**：已完成并于 2026-12-08 终审合入 main（`7b87764`，dev 合并提交 `21a97cc`，运行 `run-20261207-170341-550a27`）。下文原为 `.baton/00_RFC.md`，Phase 17 立项时归档到此；「已拍板决策」为用户离开期间按推荐值所定，待复核。合入记录见 LOG `20261208-100000-p16-final-gate-merge`。
- **日期**：2026-12-07
- **来源**：用户 2026-12-07 的两条要求：「助手没办法进行跳转和提供正确的跳转链接」「不能只实现跳转到部分地方，我需要的是助手能够跳转到 VibeBaton 中任何地方」，并决定单独作为 Phase 16。助手体验批次（LOG `20261207-173000-assistant-ux-batch`）已做「运行链接必须真实存在」「明确要求时 3 秒倒计时后自动打开」。下文代码事实按 2026-12-07 的 `main`（`6f88bbe`）核对，行号会漂移，以符号名为准。

### 动机

现在只有 12 个地址能直接打开：蓝图、实验室、`#recipe=`、`#/settings` 与设置的 6 个分区、运行的施工页和验收页（运行地址另可带 `?workspace=`）。全站盘点出 88 个位置，其余都靠组件内部状态打开（选中某个任务、失败诊断、底栏的门禁或终端、术语表的词条、设置里的某个分组），没有地址，助手当然跳不过去。另外 Python 的 `assistant_routes.validate_route` 手工照抄前端 `hashRoute.ts` 的规则，两处靠人工保持一致，而且它不接受任何查询参数（`#/run/x/build?workspace=…` 也会被拒）。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 前端路由 | `blueprint`、`lab`（含 `#recipe=`）、`settings/<6 个分区>`（未知分区回落到偏好）、`run/<id>/<build\|signoff>`；运行路由只读取 `?workspace=`，为空或重复时整个地址无效，其他参数被忽略；`useHashRoute` 只监听 `hashchange`/`popstate`，其 `navigate(route, {replace})` 会同时 `replaceState` 与更新 React 状态 | `web/src/lib/hashRoute.ts` `parseHash`、`formatRoute`、`Route` |
| 后端路由校验 | `validate_route` 返回 `(规范地址, 中文名, 英文名)`；不接受查询参数；唯一调用方是 `_open_view`，它另外要求运行 ID 已记录在当前工作区 | `src/vibebaton/assistant_routes.py`；`assistant_tools_actions._open_view` |
| 围栏格式 | 无工具档用 `{"open_view":"<地址>"}`，可带 `"navigate_now": true`；围栏说明文本在系统提示内 | `assistant_action_fence.py`；`assistant_tools_actions.fence_instructions` |
| 施工页抽屉 | 抽屉面板由 `drawerOwner(decisionPending, relaySelection)` 推导，待决事项永远优先于选中项；选中任务是 `selectRelay({kind:'node', id:'live-task-'+taskId})`，里程碑是 `'live-ms-'+milestoneId`；`selectRelay` 对当前活动运行会 `saveSession({open_drawer})`；失败处置面板即 `failedDecisionOpen` 的决策抽屉，用户点「稍后」后只剩 `GuidedFailedBanner` 横幅 | `GuidedWorkbench.tsx` `drawerOwner`、`selectRelay`；`ContextDrawer.tsx` |
| 施工页路由 effect | 以 `routeKey = formatRoute(route)` 与按 `shownStep` 推出的 `desired`（只带 `workspacePath`）比较，不同就 `onRouteChange(desired, {replace})`；阶段由运行状态决定（进行中→施工，`READY_FOR_FINAL_GATE`/`COMPLETED`→验收） | `GuidedWorkbench.tsx` 路由 effect、`stepFromRun` |
| 现有路由测试 | `tests/test_assistant_routes.py` 的 `test_mirrored_names_match_hash_route_source` 导入 `_PAGE_LABELS` 等私有名并用正则扫描 `hashRoute.ts`；`hashRoute.test.ts` 对路由对象做精确 `toEqual`；`palette.test.ts` 的 `EXPECTED_COMMAND_IDS` 与 `demoIds` 逐项比较；`tests/fixtures/assistant_tier_cases.json` 由前后端共用 | 各测试文件 |
| 底栏 | `DockTab = 'timeline' \| 'terminal' \| 'gates' \| 'relay'`；模块级 `openDockTab(tab)` 与 `isDockMounted()` | `BottomDock.tsx` |
| 验收页 | 任务详情 `setSignOffTask({runId, taskId})`；证据矩阵行带 `data-criterion`；分节：时间机器（lineage）、指标、放行记录、证据矩阵、变更文件 | `GuidedWorkbench.tsx`；`GuidedSignOffPanel.tsx`；`EvidenceMatrix` |
| 设置分组 | 只有 `settings-run-policy`、`settings-roles`、`settings-diagnosis` 三个分组有 `id`；`SettingsGroup` 已支持 `id` 属性；项目分区的分组在配置异步加载后才渲染 | `components/settings/SettingsLayout.tsx`、`ProjectDefaults.tsx`、`DiagnosisDefaults.tsx` |
| 全局浮层 | 术语表 `openGlossary(termId?)`（未知词条回落到第一条）；晨报 `openBriefing()`（仅本地模式）；助手记忆抽屉是 `AssistantPanel` 内部状态；待决收件箱是 `DecisionInbox` 内部状态 | `App.tsx` `AppContent`；`AssistantPanel.tsx`；`DecisionInbox.tsx` |
| 术语表词条 | `ALL_GLOSSARY_TERM_IDS` 共 229 个，`GLOSSARY_BY_ID` 可用于校验 | `web/src/data/glossary/manifest.ts`、`web/src/data/glossary.ts` |
| 实验室 | 指南、导入、导出是 `lab.setGuideOpen`、`lab.setTransferModal('import' \| 'export-recipe')`；导览 `lab.onStartTour` | `components/lab/LabHost.tsx`、`useLabState.ts` |
| 命令面板 | 导航命令手写在 `PALETTE_COMMAND_DEFS`，没有 `settings.assistant` | `components/palette/registry.ts` |
| 助手当前视图 | `App.tsx` 用 `MutationObserver` 从 DOM 读选中的任务后 `assistantStore.setView` | `App.tsx` 中上报 `setView` 的 `useLayoutEffect` |
| 无工具档的提示 | 有运行时用户消息为 JSON `{"question", "current_view_facts"}`；无运行时为纯文本问题；Phase 13 验收第 1 条要求不出现当前页面以外的运行（两个夹具运行都是 `FAILED`） | `assistant.answer`；`tests/test_assistant_acceptance_matrix.py` `test_criterion_1_*` |
| 系统提示基线 | 无记忆、无人设时与 Phase 14 逐字节相同（`save_memory` 一项例外） | `tests/test_assistant_conversation_modes.py` |
| 进行中的运行 | `assistant_tools_run._ACTIVE_STATUSES`、`run_overview` 已按「进行中优先」列出运行并带地址 | `assistant_tools_run.py` |

## Goals

1. **一份位置注册表，前后端共用**：Python 模块 `src/vibebaton/studio_locations.py` 是唯一事实源，列出每个位置的 ID、父级、种类、中英文名、结构化地址、参数及校验方式、可用条件与助手可用性。脚本 `scripts/gen_studio_locations.py` 由它生成 `web/src/lib/locations.gen.ts`；`validate_route`、前端 `parseHash`/`formatRoute` 与命令面板的地址与标签都改为读注册表，不再各写一份。
2. **约 60 个位置有地址**：现有 12 个地址不变，新增下文「首批位置」表中的 50 个。打开地址时页面执行对应动作（选中、切换 tab、滚动到位）并让目标高亮约 2 秒。
3. **助手按注册表跳转**：`open_view` 接受 `{location, params}` 或带位置参数的地址，服务端按注册表逐项校验后生成规范地址；新增只读工具 `list_locations`；无工具档每次提问附带精简的位置目录与进行中的运行（至多 5 条）。
4. **找不到时如实说明**：参数无效时工具返回原因与最近的上一级位置；页面上目标打不开时显示一条说明并停在上一级。
5. **防遗漏**：静态测试要求注册表中每个有地址的位置都有前端落点、中英文名与参数校验；浏览器走查按注册表逐条打开并截图。

## Constraints

- **沿用长期约束**：后端 Python 3.11+ 纯标准库，`tests/test_stdlib_only.py` 持续通过；不改 `web/package-lock.json`；遵循 Unslop 九遍检查与 `tokensContract.test.ts`；每个可见面至多一个 `data-primary="true"`；新增文案中英对称，英文纯 ASCII、句首大写。
- **沿用 Phase 13–15 的助手约束**：只读工具、仓库读取边界、凭据、用量账本、动作白名单与确认卡、工作区代次、硬边界、记忆与日志规则，全部不放宽。
- **确认类位置不可达**：以下位置登记在注册表中，`assistant` 为 `"never"`、没有地址：`run.build.stop-confirm`、`run.signoff.stop-confirm`、`blueprint.reset-confirm`、`settings.data.reset-confirm`、`blueprint.install-cli`、`run.signoff.rollback-preview`、`blueprint.launch-confirm`、`blueprint.cross-review-confirm`、`run.signoff.revise`、`run.build.failure.retry-confirm`、`settings.project.diagnosis-confirm`、`blueprint.rfc.restore-confirm`。`open_view` 对它们一律拒绝，它们也不出现在 `list_locations` 与位置目录中。
- **打开地址不改项目状态**：落点只改变「看哪里」，从不代替用户点击按钮，也不发出改变项目或运行的请求。唯一例外是施工页选中任务时既有的 `saveSession({open_drawer})`（guided 会话记录抽屉位置，用于刷新后恢复），保持原样。
- **地址语法**：
  - 每个位置的地址是结构化字段 `route: {"path": <路径模板或 null>, "query": {<固定参数>}}`，路径模板中的占位符只有 `{runId}`；浮层（`overlay.*`）的 `path` 为 `null`，另有 `attach_to`（可挂载的页面位置 ID 列表）；可变参数登记在 `params` 中（参数名 → `{"type": "enum"|"run_task"|"run_milestone"|"term"|"int", "values"?: [...], "min"?: 1, "max"?: 999}`）。
  - 查询参数的输出顺序：`workspace` 永远第一，其余按注册表登记顺序。编码与浏览器 `URLSearchParams.toString()` 完全一致（空格为 `+`，只有 `*-._` 与字母数字不编码）；Python 侧用 `urllib.parse.quote_plus(v, safe="*")` 后再把 `~` 替换为 `%7E`。样例覆盖空格、`\`、`:`、`~`、中文与 `%`。示例地址（目录与 `list_locations` 中）是模板字符串，`{runId}` 等占位符原样输出、不经编码。
  - 一个地址由一个「页面位置」（`page.*`、`settings.*` 分区、`run.build`、`run.signoff`）加至多三个「子位置」组成：至多一个 panel/group/dialog 类（`panel`、`task`、`milestone`、`section`、`group`、`dialog` 参数互斥）、至多一个底栏 tab（`dock`）、至多一个浮层（`overlay`，`glossary` 可带 `term`）。`section=evidence&criterion=n` 合起来算一个子位置（`run.signoff.criterion`），`overlay=glossary&term=x` 算一个子位置（`overlay.glossary.term`）。`criterion` 必须与 `section=evidence` 同时出现；dialog 类子位置与浮层不能同时出现（两者会被 `useExclusiveOverlay` 互相关掉）。一个参数只有在当前页面位置的子树中登记过、或是浮层且其 `attach_to` 含当前页面时才合法（例如 `#/blueprint?dock=gates` 非法）；设置地址不接受任何浮层。
  - `workspace` 只属于运行地址，含义与规则不变（为空或重复时整个地址无效，与现状一致）。其他参数出现未登记名称、重复、非法取值或违反组合规则时，前端保留页面位置与合法的 `workspace`，丢弃全部位置参数，路由对象带 `invalidParams: true` 以显示说明；后端 `parse_route` 对同样的输入抛出 `ValueError`。后端所有校验错误的消息都以 `Invalid Studio route` 开头，原因附在其后（`test_rejects_*` 用 `assertRaisesRegex` 匹配这一前缀）。
- **向后兼容**：现有 12 个地址的解析结果不变（`#/settings/<未知>` 在前端仍回落到偏好、在后端仍被拒绝）。行为变化只有两处：运行地址带未登记参数（如 `?workspace=a&foo=1`）以前忽略 `foo`，现在按上一条丢弃位置参数并显示说明（`workspace` 保留，页面照常打开）；助手的 `open_view` 不再生成 `#recipe=…` 地址（`link_only`），`validate_route` 本身仍接受它。
- **一次性参数**：除 `workspace` 外，位置参数是「打开时执行一次」的指令。落点动作完成或判定打不开后，前端调用 `useHashRoute().navigate(<去掉位置参数的路由>, {replace: true, state: window.history.state})`（不用原生 `history.replaceState`，以免 React 路由状态残留参数；传入现有 `state`，以免丢掉 `settingsBase`/`settingsFrom`），不新增历史记录；用户之后的点击不回写地址。目标依赖的数据未加载完时最多等待 10 秒，超时按「打不开」处理；注册表 `requires` 字段（`local`：仅本地模式；`not_lab`：实验室以外的页面）不满足时立即判为打不开。
- **施工页路由 effect 与阶段**：运行的实际阶段按 `stepFromRun` 的规则（`READY_FOR_FINAL_GATE`、`COMPLETED` 为验收，其余为施工）。`handledRouteKey` 与 `desired` 的比较都用去掉位置参数的地址；阶段一致时规范化地址保留位置参数直到落点完成；落点在该 effect 切换运行时的 `setSelection(null)` 之后执行。阶段不符时（例如进行中的运行打开 `signoff?section=…`）：规范化为实际阶段，`dock` 与浮层子位置在实际阶段照常落点，其余子位置丢弃并显示「这个运行当前在施工/验收阶段」。后端 `open_view` 按同一规则校验阶段，不符则拒绝并给出实际阶段的页面地址。
- **抽屉优先级**：`drawerOwner` 规则不改。带 `task` 或 `milestone` 的地址在有待决事项时照常选中目标，但抽屉仍显示待决事项，并显示说明「请先处理待决事项，处理后会显示所选任务」；待决事项处理完后抽屉按既有规则显示所选项。
- **失败与待决**：`panel=failure` 只对状态为 `FAILED` 的运行有效；失败运行上的 `panel=decision` 等同于 `panel=failure`。失败处置面板因用户已点「稍后」而不显示时，滚动到 `GuidedFailedBanner` 并高亮；该运行不是最近一次失败（`failedDecidable` 为假，面板与横幅都不出现）时判为打不开，原因「只有最近一次失败可以处置」。
- **自动跳转范围**：`navigate_now` 只对种类为 `page`、`panel`、`group`、`tab`、`overlay` 的位置生效；地址中含 `dialog` 类子位置（`dialog` 参数或 `overlay=briefing`）时只给链接，服务端去掉 `navigate_now` 并在工具结果里注明 `"navigate_now_ignored": "dialog"`。前端已有的 3 秒可取消倒计时与「同一链接只触发一次」不变。
- **系统提示不变**：围栏格式仍是 `{"open_view":"<地址>"}`，地址可以带位置参数；`build_system_prompt` 与 `fence_instructions` 的文本一字不改，Phase 14 基线测试与 `save_memory` 例外照旧。工具描述只在请求的 `tools` 中，不属于系统提示。
- **无工具档的数据段**：`page_only`、`page_only_stream` 与 `cli_page_only` 三档，用户消息一律改为 JSON 对象：`question`、（有运行时）`current_view_facts`、以及 `studio_directory`。
  - `studio_directory.locations`：`assistant` 为 `"allowed"` 的位置，每项是二元组 `[位置 ID, 该位置的示例地址]`（示例地址用 `{runId}`、`{taskId}`、`{milestoneId}`、`{termId}`、`{n}` 作占位符；浮层的示例挂在 `#/blueprint` 上，如 `#/blueprint?overlay=glossary`）。不含名称。
  - `studio_directory.active_runs`：从最近 50 个运行中选出状态属于 `_ACTIVE_STATUSES` 的，按创建时间从新到旧至多 5 条，每条只有 `run_id`、`status`、`summary` 首行前 80 字、`route`（由 `format_route` 生成，ID 正确编码）。
  - 单测断言 `locations` 部分紧凑序列化不超过 7000 字符；`active_runs` 由条数与字段长度限定，运行时不再截断。
  - 已结束的运行（`FAILED`、`COMPLETED`、`SUPERSEDED`）不进入 `active_runs`，因此 Phase 13 验收第 1 条的三个测试（夹具运行均为 `FAILED`）不改照常通过；**进行中的其他运行会出现在 `active_runs` 中**，这是对 Phase 13「不出现当前页面以外的运行」的有意放宽（已拍板决策 1）。工具档（`query_on_demand*`）不附带该数据段，改用 `list_locations` 与 `list_runs`。临时对话同样附带该数据段（它不是记忆）。会话历史中保存的仍是纯文本问题（沿用现有行为），只有本轮发送的消息带数据段。
- **既有测试的允许改动**（仅限以下几类，其余断言不改）：
  - (a) 断言无工具档用户消息为纯文本、或断言其 JSON 键集合的测试，改为解析 JSON 并忽略 `studio_directory` 键；已知：`test_assistant_chat_integration.py` 的 `test_prefetch_scopes_prompt_across_selections_in_the_same_session`（未选中运行时的问题列表）与 `test_context_error_compacts_and_retries_once_with_separate_usage_rows`，`test_assistant_acceptance_matrix.py` 的 `test_criterion_8_context_too_long_compacts_once_and_retries`，`test_assistant_zero_side_effects.py` 的 `test_tool_and_prefetch_questions_only_append_private_usage_metadata`；
  - (b) `page_only` 档位标签相关：`web/src/components/assistant/strings.test.ts`、`tierDisplay` 相关测试与共用的 `tests/fixtures/assistant_tier_cases.json` 中这条标签改为新文案；
  - (c) `open_view` 工具参数模式与描述的断言；
  - (d) 命令面板：`palette.test.ts` 的 `EXPECTED_COMMAND_IDS` 与演示模式 `demoIds` 只允许在 `settings.providers` 之后新增 `settings.assistant` 一项；
  - (e) `tests/test_assistant_routes.py`：`test_returns_canonical_route_and_labels` 与各 `test_rejects_*` 的期望不变；模块顶部导入私有名的 `import` 行可改；`test_mirrored_names_match_hash_route_source` 改为比对注册表与 `locations.gen.ts`；
  - (f) 夹具中状态为 `RUNNING` 或 `PENDING` 的「其他运行」因 `active_runs` 进入无工具档提示而触发的排除断言——已知 `tests/test_assistant_chat_integration.py` 的 `test_prefetch_scopes_prompt_across_selections_in_the_same_session` 与 `test_cli_default_fallback_uses_read_only_flags_and_current_view`（其替身 CLI 脚本需改为解析提示中的 JSON 并排除目录段）——改为排除 `studio_directory` 后再断言，断言对 `current_view_facts`、历史消息与工具结果仍然成立；
  - (g) 因用户消息变长而改变压缩触发次数的上下文管理测试（已知 `test_context_threshold_compacts_before_sending_and_reuses_the_summary`），只允许调整夹具的 `context_window_tokens`（目录约 3500 字符，按 `estimate_tokens` 约 1750 token）使原有断言的含义保持不变；
  - (h) `hashRoute.test.ts` 中精确比较路由对象的断言保持不变（`location`、`params`、`invalidParams` 只在有位置参数时出现）；新规则下行为改变的用例（见「向后兼容」）改期望并注明原因。
- **档位标签**：`page_only` 的标签由「仅依据当前页面」/`Based on the current page only` 改为「依据当前页面与运行列表」/`Based on the current page and run list`，其余档位不变。
- **生成文件**：新建 `.gitattributes`（仓库目前没有），只含一行 `web/src/lib/locations.gen.ts text eol=lf`；一致性测试比较前统一换行符。
- **不改业务逻辑**：需要受控化的组件只增加「打开到某处」的入口（属性或模块级函数），不改其内部行为；两个疑似无人挂载的组件（`inspector/PricingModal.tsx`、`guided/ProjectDefaultsModal.tsx`）与未被渲染的 `GuidedDecisionModal` 不处理。

## Non-Goals

- 盘点中「难」类位置（原生 `<details>` 折叠区、组件内部 tab、战报弹窗、终端里的单次调用、实验室节点与边的选中、蓝图头脑风暴的内部面板、术语表的详情 tab 与分类筛选、记忆抽屉的分页等约 30 个）：列入后续。
- 施工页的交接边与面板专家提案、运行历史切换、实验室预设与窄屏分栏：参数在后端无法可靠校验或依赖派生 ID，列入后续。
- 不把表单内的单个输入框做成地址；粒度到分组、面板或 tab 为止。
- 不让助手代替用户点击按钮或填写内容。
- 助手当前视图仍按现有方式从 DOM 读取选中的任务（改为从路由读取需要「用户点击回写地址」，与一次性参数规则冲突，列入后续）。
- 真实模型对位置目录的使用效果不进自动化门禁（替身的回答是预设的），合入后由用户人工实测。

## Architecture & Deliverables

### 首批位置

现有 12 个地址登记为 11 个页面位置（`kind` 为 `page`），行为不变：

| 页面位置 ID | 地址 |
| --- | --- |
| `page.blueprint` | `#/blueprint` |
| `page.lab` | `#/lab` |
| `page.lab.recipe` | `#recipe=…` |
| `settings.preferences`（`#/settings` 是它的别名，不单独登记） | `#/settings/preferences` |
| `settings.notifications`、`settings.providers`、`settings.assistant`、`settings.project`、`settings.data` | `#/settings/<分区>` |
| `run.build`、`run.signoff` | `#/run/{runId}/build`、`#/run/{runId}/signoff`（可带 `?workspace=`） |

`#recipe=…` 的 `assistant` 为 `"link_only"`（载荷不校验，只能由用户已有的链接打开，助手不生成），`#/settings` 是 `#/settings/preferences` 的别名。新增 50 个子位置，`assistant` 默认为 `"allowed"`：

| 区域 | 位置 ID | 种类 | 地址 | 参数校验（后端） | `requires` | 前端落点 |
| --- | --- | --- | --- | --- | --- | --- |
| 设置 · 偏好 | `settings.preferences.expression`、`.appearance`、`.sound`、`.reading` | group | `#/settings/preferences?group=<id 末段>` | 固定 | — | 打开分区后滚动到该分组并高亮 |
| 设置 · 通知 | `settings.notifications.permission`、`.channels` | group | `#/settings/notifications?group=…` | 固定 | — | 同上 |
| 设置 · 工具与服务 | `settings.providers.scan`、`.credentials`、`.tools` | group | `#/settings/providers?group=…` | 固定 | `local` | 同上 |
| 设置 · 助手 | `settings.assistant.persona` | group | `#/settings/assistant?group=persona` | 固定 | `local` | 同上 |
| 设置 · 项目配置 | `settings.project.run-policy`、`.roles`、`.diagnosis` | group | `#/settings/project?group=…` | 固定 | `local` | 沿用锚点 `settings-run-policy`、`settings-roles`、`settings-diagnosis`，配置加载后滚动 |
| 设置 · 本机数据 | `settings.data.lineups`、`.cases`、`.session`、`.about` | group | `#/settings/data?group=…` | 固定 | `lineups` 为 `local` | 同上 |
| 设置 · 本机数据 | `settings.data.pricing` | dialog | `#/settings/data?dialog=pricing` | 固定 | `local` | 打开模型单价对话框 |
| 施工页 | `run.build.overview`、`run.build.setup` | panel | `#/run/{runId}/build?panel=<overview\|setup>` | 运行已记录 | — | 清除选中显示运行总览；打开就绪向导 |
| 施工页 | `run.build.decision` | panel | `#/run/{runId}/build?panel=decision` | 运行已记录 | — | 有待决事项时抽屉即显示它并高亮；没有时停在运行总览并说明「这个运行现在没有待决事项」；失败运行见 Constraints |
| 施工页 | `run.build.failure` | panel | `#/run/{runId}/build?panel=failure` | 运行已记录且状态为 `FAILED` | — | 失败处置面板并滚动到诊断摘要；见 Constraints「失败与待决」 |
| 施工页 | `run.build.task` | panel | `#/run/{runId}/build?task={taskId}` | 任务属于该运行 | — | `selectRelay` 选中 `live-task-{taskId}`（受抽屉优先级约束） |
| 施工页 | `run.build.milestone` | panel | `#/run/{runId}/build?milestone={milestoneId}` | 里程碑属于该运行 | — | 选中 `live-ms-{milestoneId}` |
| 施工页 | `run.build.export-case` | dialog | `#/run/{runId}/build?dialog=export-case` | 运行已记录 | `local` | 打开导出案例对话框 |
| 施工页底栏 | `run.build.dock.timeline`、`.terminal`、`.gates`、`.relay` | tab | `#/run/{runId}/build?dock=<timeline\|terminal\|gates\|relay>` | 运行已记录 | — | `openDockTab(tab)`；底栏未挂载时等待，超时判为打不开 |
| 验收页底栏 | `run.signoff.dock.timeline`、`.terminal`、`.gates`、`.relay` | tab | `#/run/{runId}/signoff?dock=…` | 运行已记录 | — | 同上 |
| 验收页 | `run.signoff.lineage`、`.kpis`、`.approvals`、`.evidence`、`.files` | group | `#/run/{runId}/signoff?section=<lineage\|kpis\|approvals\|evidence\|files>` | 运行已记录 | — | 滚动到该节并高亮；该节未渲染（如没有放行记录、没有证据矩阵）时停在验收页并说明 |
| 验收页 | `run.signoff.criterion` | group | `#/run/{runId}/signoff?section=evidence&criterion={n}` | 整数 1–999 | — | 滚动到 `data-criterion` 为 n 的行；不存在时停在证据矩阵并说明 |
| 验收页 | `run.signoff.task` | panel | `#/run/{runId}/signoff?task={taskId}` | 任务属于该运行 | — | `setSignOffTask` 打开任务详情 |
| 蓝图 | `blueprint.setup` | panel | `#/blueprint?panel=setup` | 固定 | — | 打开就绪向导 |
| 全局浮层 | `overlay.glossary`、`overlay.glossary.term` | overlay | `<页面地址>?overlay=glossary`、`…&term={termId}` | 词条 ID 属于注册表登记的 229 个 | — | `openGlossary(termId)` |
| 全局浮层 | `overlay.briefing` | dialog | `<页面地址>?overlay=briefing` | 固定 | `local` | `openBriefing()` |
| 全局浮层 | `overlay.memory` | overlay | `<页面地址>?overlay=memory` | 固定 | — | 打开助手面板并展开记忆抽屉 |
| 全局浮层 | `overlay.inbox` | overlay | `<页面地址>?overlay=inbox` | 固定 | `local`、`not_lab` | 打开待决收件箱 |
| 实验室 | `lab.guide`、`lab.import`、`lab.export` | dialog | `#/lab?dialog=<guide\|import\|export>` | 固定 | — | `setGuideOpen(true)`、`setTransferModal('import' \| 'export-recipe')` |
| 实验室 | `lab.tour` | overlay | `#/lab?overlay=tour` | 固定 | — | `onStartTour`（`attach_to` 只有 `page.lab`） |

「页面地址」指 `#/blueprint`、`#/lab` 或运行地址（术语表、晨报、记忆的 `attach_to` 为 `page.blueprint`、`page.lab`、`run.build`、`run.signoff`）。确认类位置的父级一律登记为所在页面位置（如 `blueprint.rfc.restore-confirm` 的父级为 `page.blueprint`）。计数：设置 18、施工页 7、两个底栏 8、验收页 7、蓝图 1、浮层 5、实验室 4，共 50。

### M1 · 注册表与地址解析

1. `src/vibebaton/studio_locations.py`：常量 `LOCATIONS`（每项 `id`、`parent`、`kind`、`label_zh`、`label_en`、`route`（结构化，`never` 项为 `None`）、`params`、`requires`、`assistant`）与 `LOCATION_TERM_IDS`（229 个）。纯数据加纯函数：`parse_route(route) -> (page_location_id, params, [(location_id, sub_params), …], workspace | None)`（`params` 含 `runId`），未知地址、未登记参数、重复参数、非法取值与违反组合规则一律 `ValueError`；`format_route(location_id, params: dict) -> str`，`params` 含 `runId`（运行类）、该位置的查询参数，浮层可带 `page`（页面位置 ID，缺省 `page.blueprint`）；多个子位置组合只经 `route` 写法出现。参数的「属于该运行」类校验不在这里做（见 M3）。
2. `assistant_routes.validate_route` 改为基于注册表：仍返回 `(规范地址, 中文名, 英文名)`；现有 12 个地址的返回值与现在完全一致；带位置参数的地址按注册表校验格式，名称取按注册表输出顺序最末一个子位置的名称。
3. `scripts/gen_studio_locations.py` 生成 `web/src/lib/locations.gen.ts`（导出 `STUDIO_LOCATIONS` 与 `LOCATION_TERM_IDS`，文件头注明「生成文件，勿手改」）；Python 测试断言重新生成的内容与仓库中的文件一致（统一换行符后比较）。
4. 前端 `hashRoute.ts`：`Route` 的各分支增加可选 `location`、`params`、`invalidParams`，只在有位置参数时出现；`parseHash`/`formatRoute` 按生成的注册表解析与生成，现有字段与解析结果不变。`parseHash` 接受可选的注入注册表参数（缺省用生成文件），供测试传入删减后的副本。命令面板的标签（`COMMAND_LABELS`）、`keywords`、`available` 与处理函数都不变，只新增「面板命令 ID → 位置 ID」映射并由静态测试校验映射的位置都存在；新增 `settings.assistant` 命令（放在 `settings.providers` 之后，`settingsCommand` 的类型放开 `assistant`，`messages.ts` 中英各补一条标签）。
5. 测试：共享样例文件 `tests/fixtures/studio_location_cases.json`，每条含输入地址与分别给 Python（`py`）和前端（`ts`）的期望（两端合理差异如设置未知分区，在样例中分别写明），两端各读一遍；覆盖每个注册项至少一个合法与一个非法样例、全部 12 个现有地址、组合规则与编码样例。前端测试断言 `LOCATION_TERM_IDS` 与 `ALL_GLOSSARY_TERM_IDS` 集合相同；中英名称非空、英文 ASCII 且句首大写。

### M2 · 页面落点

1. 落点调度：新增 `web/src/lib/locationLanding.ts`，按位置 ID 分派到各页面注册的落点函数；页面通过 `registerLanding(locationId, handler)` 注册，handler 返回 `"done" | "unavailable" | "pending"`；`pending` 时数据到达后重试，10 秒超时视为 `unavailable`；`requires` 不满足时不调用 handler，直接 `unavailable`。完成或打不开后按 Constraints 去掉一次性参数。
2. 高亮：目标元素加 `data-location-highlight="true"` 约 2 秒，样式用已有令牌（描边 `var(--ring)`），尊重「减少动效」偏好（只描边、不动画）。
3. 打不开的说明：用已有的 toast 显示「这个位置现在打不开：<原因>，已停在<上一级名称>」；原因文案（需要本地模式、实验室中不可用、阶段不符、没有待决事项、该节不存在、条目不存在、加载超时、地址参数无效）中英对称。
4. 各落点按「首批位置」表实现：设置分组为缺 `id` 的 `SettingsGroup` 补 `id`（项目分区沿用现有三个锚点）；`settings.providers.tools` 落在 `ProviderTools` 驱动列表的 `<section>`、`settings.assistant.persona` 落在 `PersonaSettings` 根节点，两者补 `id`；施工页在路由 effect 中按 Constraints 处理后调用 `selectRelay`、`openDockTab`、`setSetupOpen` 等；验收页调用 `setSignOffTask` 或滚动；浮层在 `App.tsx` 调用 `openGlossary`、`openBriefing` 与为助手面板、记忆抽屉、收件箱新增的打开入口；实验室调用 `useLabState` 的既有函数。
5. 静态测试：每个页面模块导出常量 `LANDING_IDS`（它在挂载后注册的位置 ID），单测断言各模块 `LANDING_IDS` 的并集等于注册表中全部有地址的子位置；另有渲染级测试抽查设置分组、施工页任务、底栏、术语表各一项确实在挂载后注册。

### M3 · 助手

1. `open_view` 参数模式：去掉 `required`，`additionalProperties: false`，属性为 `route`、`location`、`params`、`navigate_now`；处理函数强制「`route` 与 `location` 二选一」。服务端：经 `parse_route` 解析或经 `format_route` 生成规范地址（不再用正则判断运行地址）；`never` 与 `link_only` 位置拒绝；模型给出的 `workspace` 参数一律拒绝（由前端 `NavigateLink` 按现状补上）；运行参数要求运行已记录（沿用 `_RunEvidenceStore`，不回收执行锁，拒绝原因保留现有的 `not recorded` 字样）；`task`、`milestone` 要求属于该运行（`_RunEvidenceStore.get_tasks`、`get_milestones`）；`panel=failure` 要求运行状态为 `FAILED`（`get_run`）；`term` 要求在 `GLOSSARY_TERM_IDS` 中。拒绝消息写明原因，并给出最近的、校验能通过的上一级位置的地址（例如任务不存在时给 `#/run/{runId}/build`）。含 `dialog` 类子位置时去掉 `navigate_now`。下发的 `navigate` 事件载荷仍为 `{route, label, navigate_now?}`。
2. 围栏 `{"open_view":"<地址>"}` 经同一校验；围栏不支持 `location` 写法。围栏地址被拒且存在可通过校验的上一级位置时，改为下发上一级地址的链接（不自动打开），视为已处理，不触发格式提示；没有上一级时沿用现有的格式提示。
3. 新增只读工具 `list_locations`（工具档）：无参数，返回 `assistant` 为 `allowed` 的全部条目（`id`、`kind`、当前语言名称、示例地址、参数及取值说明；`term` 参数只说明「术语表词条 ID」，不展开 229 个值）。
4. `run_overview` 生成的 `route` 改用 `format_route`；无工具档的 `studio_directory` 按 Constraints 生成；`page_only` 档位标签改为新文案。

### M4 · 验收夹具、走查与收尾

1. 夹具：一个临时工作区，含 `RUNNING`（带任务与里程碑）、`WAITING_HUMAN`（带待决事项）、`FAILED`（带失败诊断）与 `COMPLETED`（带证据矩阵与放行记录）四个运行；助手的可脚本化替身（工具档、预取档、CLI 档）。
2. 浏览器走查 `tests/browser/p16_walkthrough.mjs`（M4 的门禁产物：截图目录与结果 JSON 写入运行证据）：按注册表逐条打开全部有地址的位置（中英文 × 深浅主题 × `1280×860` 与 `375×812`），每条截图并断言目标存在且出现高亮、或出现对应的「打不开」说明；并断言从设置地址到位置参数被去掉的这段时间内没有非 GET 请求，唯一例外是 guided 会话的 `PUT`，且其请求体的键集合是 `{open_drawer}` 的子集。另用替身走 10 个典型问法（「跳到正在跑的施工」「打开失败诊断」「看 M2-T3 的门禁日志」「打开术语表的门禁词条」「去设置里改角色模型」「打开验收页的证据矩阵第 3 条」「打开记忆抽屉」「看终端」「打开模型单价」「打开实验室导入」），只验证服务端校验与前端行为：合法链接被接受并按种类决定是否倒计时打开，对话框类只给链接，非法参数被拒绝并给出上一级地址。
3. README（中英）「Studio 助手」一节补全站跳转；LOG 追加本期记录，并注明「真实模型使用位置目录的效果未验证，合入后由用户实测」。

## Verification & Acceptance Criteria

1. **唯一事实源**：`locations.gen.ts` 由脚本从 `studio_locations.py` 生成且与之一致；共享样例文件中每个地址在 Python 与前端各自得到样例写明的结果；从注册表临时副本删除任一条目后，对应地址在 Python 端被 `parse_route` 拒绝、在前端被注入该副本的 `parseHash` 拒绝。
2. **向后兼容**：现有 12 个地址的解析结果、`validate_route` 返回值与旧书签行为不变（Constraints「向后兼容」所列的唯一变化除外）；`test_returns_canonical_route_and_labels` 与各 `test_rejects_*` 不改期望并通过。
3. **落点**：首批 50 个新位置每一个都能通过地址打开到正确状态（选中、tab、滚动加高亮，或对话框打开）；打开后地址去掉位置参数、React 路由状态与地址一致、历史记录条数不增加；浏览器走查逐条截图。
4. **打不开时的说明**：不存在的任务、没有待决事项时的 `panel=decision`、超出范围的 `criterion`、阶段不符的子位置、`requires` 不满足的位置、未渲染的验收页分节，各显示对应说明并停在上一级；非法参数、重复参数、未登记参数与违反组合规则的地址丢弃位置参数并显示说明。
5. **抽屉优先级与失败面板**：有待决事项时打开 `task` 地址，抽屉显示待决事项与说明，待决事项处理后显示所选任务；失败运行上的 `panel=decision` 与 `panel=failure` 结果相同；已点「稍后」时滚动到失败横幅。
6. **助手校验**：不存在的运行、阶段不符的运行地址、不属于该运行的任务与里程碑、非 `FAILED` 运行的 `panel=failure`、未登记的词条、`never` 与 `link_only` 位置、模型给出的 `workspace`，`open_view` 都拒绝并给出上一级地址；合法请求生成的地址与 `format_route` 一致，`route` 与 `location` 两种写法对同一位置生成相同地址；无工具档围栏地址被拒时下发上一级地址的链接。
7. **自动跳转**：含 `dialog` 类子位置时 `navigate_now` 被去掉且工具结果注明；其他种类保留；前端 3 秒倒计时可取消，同一链接只触发一次；只要链接时不自动打开。
8. **数据段与系统提示**：三种无工具档的请求含 `studio_directory`，`active_runs` 只含进行中的运行且至多 5 条，`locations` 紧凑序列化不超过 7000 字符且不含 `never`、`link_only` 位置；工具档请求不含该数据段；Phase 13 验收第 1 条的三个测试照常通过；无记忆、无人设时系统提示与 Phase 14 基线逐字节相同。
9. **安全**：`never` 位置不出现在 `list_locations`、`studio_directory` 与任何生成的链接中；走查中从设置地址到参数被去掉之间没有非 GET 请求（guided 会话 `PUT` 且键集合 ⊆ `{open_drawer}` 除外）。
10. **界面**：说明与高亮在中英文 × 深浅主题 × `1280×860` / `375×812` 下零横向溢出（走查结果 JSON 记录）；`tokensContract.test.ts` 与 Unslop 检查通过；新增文案中英对称；既有测试只按 Constraints「允许改动」所列改动。
11. **全量门禁**：Python 全量、前端测试、类型检查与生产构建全部通过。

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已拍板决策（2026-12-07，用户离开期间按推荐值定，待复核）

1. **无工具档可以看到位置目录与进行中的运行**（草稿待拍板第 1 项选 A）：每次提问附带精简目录与至多 5 条进行中的运行，档位标签改为「依据当前页面与运行列表」。这是对 Phase 13「不出现当前页面以外的运行」的有意放宽：已结束的运行仍不进入提示，进行中的运行只给 ID、状态、标题首行与地址。
2. **首批范围为「易」「中」两类**（第 2 项选 A）：新增 50 个位置；「难」类约 30 个与交接边、实验室节点等列为后续。
3. **「难」类本期不点名**（第 3 项）：用户未点名，按推荐不做。
4. **自动跳转只限「看」的位置**（第 4 项）：页面、面板、分组、tab、浮层可自动打开；对话框一律只给链接。
5. **位置参数是一次性的**：打开后从地址中去掉，避免与用户后续点击不一致；助手当前视图的上报方式本期不改。
6. **系统提示不改**：导航能力通过工具、围栏地址与用户消息的数据段提供，Phase 14 基线保持逐字节相同（草稿中「新增导航说明段」的设想因此取消）。
7. **本期范围**：一期自举施工，分 M1–M4 四个里程碑。
