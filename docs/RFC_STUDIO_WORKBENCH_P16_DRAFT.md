# Studio Workbench Phase 16 RFC（草稿）：全站位置注册表与助手跳转

- **状态**：草稿，**未立项**。用户已决定把「助手能跳转到 VibeBaton 中任何地方」单独作为 Phase 16，并要求 RFC 先给用户看、确认后才立项。本文末尾的「待你拍板」各项确认之前，不写入 `.baton/00_RFC.md`，也不发车。
- **来源**：用户 2026-12-07 的两条要求：「助手没办法进行跳转和提供正确的跳转链接」「不能只实现跳转到部分地方，我需要的是助手能够跳转到 VibeBaton 中任何地方」；助手体验批次（LOG `20261207-173000-assistant-ux-batch`）已经做了「运行链接必须真实存在」「明确要求时倒计时后自动打开」，本期在此之上把可达范围扩到全站。代码事实按 2026-12-07 的 `main`（`4b3e7fa`）核对，行号会漂移，以符号名为准。

### 动机

现在只有 13 个位置能用链接打开：蓝图、实验室、`#recipe=`、设置的 6 个分区、运行的施工页和验收页（另有 `?workspace=`）。全站盘点出约 100 个其他位置——选中某个任务、决策面板、失败诊断、门禁日志、证据矩阵、修订历史、底栏的门禁或终端、术语表的某个词条、设置里的某个分组、实验室的某个节点——都靠组件内部状态打开，没有地址，助手当然跳不过去。另外 Python 的 `assistant_routes.validate_route` 手工照抄了前端 `hashRoute.ts` 的规则，两处要人工保持一致。

### 现状核对表

| 事实 | 位置 |
|---|---|
| 前端路由只有 `blueprint / lab(+recipe) / settings/<section> / run/<id>/<build|signoff>?workspace=` | `web/src/lib/hashRoute.ts` `parseHash`、`formatRoute` |
| 助手跳转只校验上面这些路由；运行 ID 已校验必须存在；`navigate_now` 已有 | `src/vibebaton/assistant_routes.py` `validate_route`；`assistant_tools_actions._open_view` |
| 命令面板有一份不完整的目的地清单（无参数、无地址、Python 读不到） | `web/src/components/palette/registry.ts` `PALETTE_COMMAND_DEFS` |
| 施工页已有「路由 → 选中运行」的 effect；选中任务、选中边、打开底栏 tab 都有现成函数 | `GuidedWorkbench.tsx` 路由 effect 与 `selectRelay`、`openDockTab`、`setSignOffTask` |
| 会话恢复已能把 `open_drawer {run_id, task_id}` 还原成选中任务，是现成的「任务深链」通道 | `GuidedWorkbench.tsx` session 恢复段 |
| 助手当前视图靠 MutationObserver 从 DOM 读选中的任务 | `App.tsx` 中 `assistantStore.setView` 的上报段 |
| CLI 档按 Phase 13 验收第 1 条「只依据当前页面」，提示里不得出现当前页面以外的运行 | `tests/test_assistant_acceptance_matrix.py` `test_criterion_1_*` |
| 系统提示（无记忆、无人设时）对 Phase 14 固定基线逐字节比较，仅 `save_memory` 一项例外 | `tests/test_assistant_conversation_modes.py` |
| 盘点时发现两个疑似无人挂载的组件：`inspector/PricingModal.tsx`、`guided/ProjectDefaultsModal.tsx` | 只记录，本期不删 |

## Goals

1. **一份位置注册表，前后端共用**：`src/vibebaton/data/studio_locations.json` 是唯一事实源，每条记录含 `id`、`parent`、`kind`、中英文名、地址模板、参数及其校验方式、可用条件、打开方式、助手可否自动跳转。Python 的 `validate_route` 与前端的 `parseHash/formatRoute`、命令面板的导航命令都由它生成或读取，不再各写一份。
2. **页面内位置都有地址**：地址统一用查询参数，例如 `#/run/{runId}/build?task={taskId}`、`#/run/{runId}/build?dock=gates`、`#/run/{runId}/signoff?section=evidence`、`#/settings/project?group=roles`、`#/lab?node={nodeId}`，全局浮层用 `?overlay=glossary&term={termId}`。打开地址时页面执行对应动作：选中、展开、切换 tab 或滚动到位并高亮约 2 秒。
3. **助手按注册表跳转**：`open_view` 改为接收 `{location, params}`，服务端按注册表校验（运行、任务、里程碑必须存在，词条必须在术语表里，枚举值必须合法）后生成地址；新增只读工具 `list_locations`（工具档）返回注册表里助手可用的条目。用户明确要求时沿用已有的 3 秒可取消倒计时。
4. **找不到时如实说明**：目标暂时打不开（例如该运行没有失败诊断、决策面板占着抽屉）时，助手说明原因并给出最近的上一级位置。
5. **防遗漏**：静态测试要求每条注册记录都有前端打开函数、中英文名与参数校验；浏览器走查对注册表逐条打开并截图核对。

## Constraints

- **只读与安全不放宽**：破坏性或确认类位置（停止并重新规划、重置蓝图草稿、安装 CLI、回退预览、发车确认、交叉复核确认）在注册表里标 `assistant: never`，助手不能链接，更不能自动打开。
- **抽屉优先级**：施工页右侧抽屉同一时间只显示一个面板，优先级为「待决事项 > 当前选中 > 运行总览」。深链选中任务时若有待决事项，按优先级显示待决事项，并提示用户先处理；注册表用 `blocked_by: decision_pending` 表达。
- **工作区**：运行类地址沿用 `?workspace=`；跨项目的链接仍按 Phase 14 的规则只在来源项目里打开。
- **地址向后兼容**：现有 13 个地址保持不变，旧书签照常打开。
- **助手提示词**：导航说明会进入系统提示，这会改变「与 Phase 14 逐字节相同」的基线。本期把基线测试改为：除 `save_memory` 一项与本期新增的导航说明段外逐字节相同，并给新段落单独做固定文本断言。

## Non-Goals

- 不把表单内的单个输入框做成地址（例如「项目配置里第 3 个角色的模型下拉」），粒度到分组或面板为止。
- 不让助手代替用户点击按钮或填写内容；跳转只是打开位置。
- 不改动任何页面的业务逻辑；需要「受控化」的组件只增加打开或关闭的参数。
- 不处理两个疑似无人挂载的组件。

## Architecture & Deliverables

### M1 · 注册表与地址解析

- `studio_locations.json` 与它的 JSON Schema；首批收录盘点中「易」「中」两类约 60 个位置，加上现有 13 个。
- Python：`assistant_routes` 改为读注册表并校验参数；`run_exists`、`task_in_run`、`milestone_in_run`、`glossary_term`、`settings_group` 等校验复用只读的运行证据存储（不回收执行锁）。
- 前端：生成 `web/src/lib/locations.gen.ts`；`parseHash/formatRoute` 支持查询参数；命令面板导航命令改由注册表生成。
- 测试：注册表与 messages 文案一致；Python 与前端对同一组地址解析结果一致；旧地址全部照常。

### M2 · 页面落点

- 施工页：在现有路由 effect 里按 `task / node / edge / dock / panel` 调用 `selectRelay`、`openDockTab` 等；签收页按 `task / section` 调用 `setSignOffTask` 或滚动定位。
- 设置：`group` 参数滚动到已有锚点并高亮；补齐偏好、通知、工具与服务、助手、本机数据各分组的锚点。
- 全局：术语表与词条、晨报、助手面板。
- 实验室：`pane`、`node/edge`、预设配方。
- 「难」类位置中用户点名需要的（待你拍板第 3 项）在本里程碑受控化。

### M3 · 助手

- `open_view` 改为 `{location, params, navigate_now?}`；服务端校验并生成地址；无效时返回原因和建议的上一级。
- 新增 `list_locations`（工具档，只读）。
- CLI 档如何获得可跳转的位置与运行（待你拍板第 1 项）。
- 助手当前视图改为从路由读 `location + params` 上报，替代从 DOM 抓取。

### M4 · 验收夹具与走查

- 静态测试：每条记录都有打开函数、中英文名、参数校验；`assistant: never` 的条目无法被 `open_view` 生成。
- 浏览器走查：按注册表逐条打开（中英 × 1280/375），截图核对位置正确、高亮出现；对 10 个典型问法（「跳到正在跑的施工」「打开失败诊断」「看 M2-T3 的门禁日志」「打开术语表的门禁词条」「去设置里改角色模型」等）验证助手给出正确链接，明确要求时倒计时后打开。
- 全量门禁：Python 全量、前端测试、类型检查、生产构建。

## Verification & Acceptance Criteria

1. 注册表是唯一事实源：Python 与前端解析同一组地址的结果一致；删除注册表里任一条目后，对应地址在两端都被拒绝。
2. 现有 13 个地址与旧书签行为不变。
3. 注册表中每个「易」「中」类位置都能通过地址打开到正确状态（选中、展开、tab、滚动加高亮）；浏览器走查逐条截图。
4. 抽屉优先级：有待决事项时打开任务地址，抽屉显示待决事项并给出说明；处理后自动回到所选任务。
5. 助手对运行、任务、里程碑、词条等参数逐一校验，不存在的目标被拒绝并给出上一级位置；`assistant: never` 的位置无法生成链接。
6. 明确要求跳转时 3 秒倒计时可取消，同一次只触发一次；只要链接时不自动打开。
7. 系统提示仅新增导航说明段，其余与 Phase 14 基线（含 `save_memory` 例外）逐字节相同。
8. 全量门禁通过。

## 待你拍板（立项前需要确认）

1. **CLI 档能否看到全站位置与运行列表**。CLI 档目前按 Phase 13 只依据当前页面，查看运行 A 时不会把运行 B 发给模型，所以它在蓝图页无法知道「正在跑的施工」是哪个运行。选项：
   - **A（推荐）**：每次提问附带一份精简的「位置目录 + 进行中的运行（最多 5 条，只含 ID、状态、标题）」，界面上的能力档文案从「仅依据当前页面」改为「依据当前页面与运行列表」。这会修改 Phase 13 验收第 1 条的口径。
   - **B**：保持现状，CLI 档只能跳到当前页面已知的位置；需要全站跳转时请用 API 档。
2. **首批范围**：
   - **A（推荐）**：本期做「易」「中」类约 60 个位置加注册表与助手，「难」类（原生折叠区、组件内部 tab、战报弹窗等约 40 个）列为后续。
   - **B**：一次做全部约 100 个，工作量约翻倍。
3. **「难」类里有没有你现在就想要的**：例如「失败诊断对话框」「证据矩阵某一条」「底栏终端里某次调用」「助手的记忆抽屉」。点名的会在 M2 受控化。
4. **自动跳转的范围**：明确要求时自动打开，是否只限页面、面板、分组这类「看」的位置（推荐），对话框类一律只给链接。
