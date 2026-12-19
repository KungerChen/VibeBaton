# VibeBaton Studio & Assistant 全站重构 · 跨 AI 执行总规划（AI Execution Plan）

> **核心设计原则**：**易用 · 优雅 · 美观**
> **适用对象**：无当前对话记忆的接手 AI（宿主 Orchestrator / VibeBaton 自举协调者 / 独立执行 Agent）
> **施工基线**：衔接 Phase 31。Studio 界面轨使用独立期号 **UI-P0–UI-P5C**，与功能主线 **Phase 32–36** 交错推进，总顺序见[三方会审决议](TRI_REVIEW_DECISIONS_20261218.md)第五节 Step 0–12。助手轨 A1、A2 已在主工作区实现，撤销重做立项（见第〇节）。

---

## 〇、修订状态（先读）

本计划已按[三方会审决议](TRI_REVIEW_DECISIONS_20261218.md)（下称「决议」）第二节的 10 项强制修订改写，2026-12-19 生效；改写前的原稿见提交 `6a4cd400`。

**冲突以决议为准。** 执行顺序只看决议第五节 Step 0–12，本计划不再单独规定先后。

**期号对照。** 原期号不得再用于 RFC、分支名、LOG 与经验库检索：

| 原期号 | 新期号 | 决议 Step | 说明 |
|---|---|---|---|
| A1、A2 | — | Step 0 | 撤销重做立项；主工作区已实现，随 Phase 32 收尾合并归档（决议二.1） |
| P0 / Phase 32 | UI-P0 | Step 2 | 范围按决议二.3 瘦身 |
| P1 / Phase 33 | UI-P1a、UI-P1b | Step 2、Step 7 | P1a 深链协议；P1b 44px 顶栏 |
| P2 / Phase 34 | UI-P2 | Step 4 | 蓝图发车面外壳定型 |
| P3 / Phase 35 | UI-P3 | Step 8 | 施工监控页与共用画布 |
| P4 / Phase 36 | UI-P4 | Step 9 | 终审签收页 |
| P5A / Phase 37A | UI-P5A | Step 11 | 默认跳过，实测百节点卡顿再启用 |
| P5B / Phase 37B | 并入 UI-P1b | Step 7 | 设置中心只做轻量收口（决议二.6） |
| P5C + A3 | UI-P5C | Step 12 | 契约安全收口与全矩阵桌面走查 |

功能主线的期号另有所指：Phase 32 自动升级与专精修复（在途）、Phase 33 Studio 助手第一批、Phase 34 统一模型库与供应商管理、Phase 35 多渠道备用与三域配额、Phase 36 异构审核职责分离。

**已取消，不得施工：** A1、A2 重做；`SettingSelect`、`StatusMark`；`uiPrefs` 双写迁移；独立 `lib/drafts.ts`；全站清零 `--status-*` 与原生 `<select>` / `<details>`；删除 `ScopeBadge.tsx`；设置中心「本机 / 项目 / 团队」三段导航、全站草稿底坞、运行中项目分区 `inert` 锁死；在 UI-P2 抢建 `providerQuota.ts`。

**标记。** 正文里「〔决议二.N〕」表示该处已按决议改写；「〔审计〕」是[风险审计](TRI_REVIEW_RISK_AUDIT_20261218.md)核实过的代码实况；「〔拍板 N〕」是用户 2026-12-19 逐条拍板的结果（决议第六节第 N 条），与决议原文冲突时以拍板为准。

**2026-12-19 拍板要点。** 体量按生产加测试计，每期加一道代码量自动检查（预算由用户定，超出直接不通过）；功能期生产加测试净增不超过 0；Phase 36 按决议原方案；UI-P0 一次建齐基元并同期替换旧实现；浮层改栈前先列清单经用户确认；宽度判断改用 CSS 容器查询；每屏最多 1 个主按钮；新颜色变量为 `--status-*` 的别名；流体换肤与水声、Lab 导览与 `QuickStart` 保留；Markdown 渲染另行立项换成熟库并按需加载。

---

## 一、给接手 AI 的角色定义与必读上下文

你正在接手 **VibeBaton** 的 Studio 全站重构工程。视觉定稿与分期规格已经过三方会审修订，你的职责是**按决议第五节的顺序和本计划分期立项、写 RFC、隔离施工、逐期验证并合入**。本计划与决议冲突时以决议为准；发现本计划与代码实况不符时，先停下来报告宿主，不要自行改写交互规范与信息架构。

### 1.1 开工前必读项目规范（按顺序）

1. 仓库协作规范：[AGENTS.md](../../AGENTS.md)（施工方式、工作树隔离、PowerShell `PYTHONPATH`、并行回归、前端只读联接构建命令）。
2. 全局架构蓝本：[STUDIO_MASTER_PLAN.md](../STUDIO_MASTER_PLAN.md)、[ROADMAP.md](../ROADMAP.md)、[UPCOMING_PHASES_PLAN.md](../UPCOMING_PHASES_PLAN.md)。
3. 工程经验库检索引导：每次立项（起草 `.baton/00_RFC.md`）、排错和终审前，必须在仓库根目录执行：
   ```powershell
   python scripts/search_lessons.py --files <本阶段拟改核心文件> --query "<关键词>"
   ```
   并用 `--id <ID>` 读取命中条目原文，将适用约束写入 `.baton/00_RFC.md` 的「Verification & Acceptance Criteria」。

### 1.2 四份上游规格与视觉基准（仓库内路径）

> 开始某一阶段前，务必先读取对应方案书的对应章节，并用 HTML 对比原型作为视觉验收参照。原型与方案书都早于决议，与决议冲突的部分（如设置中心三段导航、`StatusMark`）以决议为准。

| 资料类型 | 文件路径 | 用途说明 |
|---|---|---|
| Studio 分期详规 | [studio_redesign_phased_plan.md](studio_redesign_phased_plan.md) | **UI-P0–UI-P5 规格**（原稿称 Phase 32–37 / P0–P5，期号已按第〇节改名）：含第 3 章设计系统底座契约、第 4 章逐期文件清单/状态机/验收标准、第 5 章风险与回滚边界；范围与决议冲突处以决议为准 |
| 助手重构方案 | [assistant_redesign_proposal.md](assistant_redesign_proposal.md) | **背景参考**：A1、A2 已在主工作区实现并撤销重做立项（决议二.1）。内容含顶栏、空会话接力棒舞台、`⌃/⌄` 幽灵导航、`Tab` 幽灵预测、Context/Quota 浮层、前后端文件与 P0/P1 必修缺陷表，Step 0 合并归档时用于核对 |
| Studio 视觉基准 | [studio_full_redesign_showcase.html](studio_full_redesign_showcase.html) | 6 大页面 1:1「改造前 vs 改造后」交互原型（含暗/亮主题、reduced-motion 模拟与窄宽切换） |
| 助手视觉基准 | [assistant_full_redesign_before_after.html](assistant_full_redesign_before_after.html) | 助手面板「改造前 vs 改造后」最终定稿交互原型（`320/360/480px`、多状态与额度切换） |

---

## 二、不可违反的工程红线（Hard Guardrails）

1. **隔离工作树施工，严禁污染主工作区**：
   - 每一期必须在独立 Git 分支与独立 `git worktree` 中施工；主工作区可能存在其他会话未提交文件，**绝不修改、不覆盖、不替其提交**。
   - 在独立工作树跑全量或构建前，先为 `web/node_modules` 建立只读目录联接。
   - 若使用 VibeBaton 自举运行施工，发车前先在干净 `HEAD` 上执行 `promote-seed` 更新 `.bootstrap-runner`。
2. **Windows PowerShell 环境规则**：
   - 运行仓库内任何 Python 命令前，必须先设置：
     ```powershell
     $env:PYTHONPATH = Join-Path (Get-Location) 'src'
     ```
   - PowerShell 5.1 不使用 `&&` 或 `||`，使用 `;` 并检查 `$LASTEXITCODE`。
   - 前端构建命令（适配只读 `node_modules` 联接）：
     ```powershell
     npm run build -- --configLoader runner
     ```
3. **零新增 npm 依赖**：
   - `Popover`、`Menu`、`Sheet`、`Tooltip`、`InspectorPanel`、`ActionDock`、`Segmented` 等 UI 基元全部基于现有技术栈手写，禁止新增第三方 npm 包（确需新依赖必须单独在主工作区立项）。`SettingSelect`、`StatusMark` 已取消〔决议二.3〕。例外：Markdown 渲染按〔拍板 13〕另行立项换成熟库并按需加载。
4. **严格向后兼容**：
   - **后端字段只增不改**：所有新遥测/结构化字段必须为可选字段，前端对缺失字段优雅降级（如显示 `"—"` 或回退已有文案）。
   - **`messages.ts` 只追加不删除**：各期仅在各自命名空间块内追加双语键值，中英键名必须严格对称；旧键统一留到 **UI-P5C** 清零。
   - **`localStorage` 双键并存迁移**：新键写入新版本格式，首次读取兼容旧键，**UI-P5C 之前不删除旧键**，确保任意一期单独 revert 不丢用户状态。`uiPrefs` 双写迁移已取消〔决议二.3〕，本条只约束确需变更的其他存储键。
5. **UI 与无障碍硬约束**：
   - 只使用语义 CSS 变量（暗/亮双主题自适应），**严禁 `:root` 颜色覆写或硬编码色值**；Diff/状态着色使用语义变量的 `color-mix`。
   - 全站最小字号 `12px`（含 SVG 文本，画布使用固定尺寸 + 滚动，禁止 `w-full` 等比缩小文字）。
   - 严禁裸 `focus:outline-none`，必须保留等价的 `--ring` 焦点指示。
   - `prefers-reduced-motion: reduce` 全覆盖，循环动画（流光粒子等）仅在「进行中」运行且提供静态分支；施工页不用无限循环的呼吸点〔决议二.8〕。
   - 关闭态浮层、折叠区、隐藏导航统一设置 `inert`；所有图标按钮必须提供 `aria-label`（`title` 不算）。
6. **每期一次独立合并提交**：
   - 除 `UI-P0` 外，每期保持单一完整合并提交，以便出现问题时可单期独立 `git revert`。
7. **测试契约硬门禁不得放宽**〔决议二.8〕：
   - 浮层偏移只用 `4px` / `8px`，禁用 `6px` 与 `backdrop-filter: blur`；不用 Emoji 字符（如 `⏮ ▶ ⏭`，改用 `lucide-react` 图标）。
   - 守住 `tokensContract.test.ts` 与 `i18n.test.ts`：英文文案 100% ASCII，不出现 `/opencode/i` 字样，新键不进 `guided.m3`；单屏可见的 `data-primary="true"` 最多 1 个（见下一条）。
   - 主按钮：每屏最多 1 个，设置干净态可以为 0〔拍板 11〕。〔审计〕`i18n.test.ts:360` 只锁 `guided.m3` 顶层的 20 组，组内新增键不会被拦，需要时补检查。
8. **每期全量门禁**〔决议二.10、拍板 2〕：
   ```powershell
   python scripts/gen_studio_locations.py --check
   npm.cmd --prefix web run typecheck
   npm.cmd --prefix web test
   npm.cmd --prefix web run build -- --configLoader runner
   python scripts/run_tests_parallel.py
   ```
   另加第六联：`python scripts/size_budget.py`，放在每期最后一个里程碑或终审的验收里（一期之内先加后删很正常，不要每个任务都跑）。默认以当前分支与 `main` 的分叉点为基准，要求生产加测试净增不超过 0、不再出现新的超过 1,500 行的生产文件、`web_server.py` 与 `engine.py` 各净增不超过 200 行；UI 期加 `--max-net-production 0`，首屏主包预算用 `--max-bundle-gzip <字节>`（需先构建）。超出直接判不通过，不接受理由；预算数字只由用户在 RFC 里改〔拍板 2、10〕。

---

## 三、开工前 6 项只读核对（Pre-Flight Check）

> 在编写第一期 `.baton/00_RFC.md` 或修改任何代码之前，接手 AI 必须先只读检查以下 6 项仓库实况（不要凭猜测假设）：

1. **浮层与落点现有 API**：读取 `web/src/lib/overlay.ts`、`web/src/lib/focusTrap.ts`、`web/src/lib/locationLanding.ts`、`web/src/lib/overlayLanding.ts`，确认是在原有导出上直接扩展还是封装适配层，并确认 `web/src/lib/locations.gen.ts` 的真实生成源脚本。〔审计〕`overlay.ts` 现在是单槽互斥：打开新浮层会先关掉上一个（`overlay.test.ts:6` 钉死这一行为）；自己处理 `Escape` 的生产文件有 16 个。决议二.3 要升级为 LIFO 栈，这会改变约 10 个调用处的现有行为（例如 `Ctrl+K` 不再顺手关掉设置）。〔拍板 6〕改栈前先列出可叠加与须互斥的浮层清单，经用户确认后再改；确认前保持现有行为。
2. **CSS 语义变量完备度**：读取 `web/src/index.css`（及 `web/src/styles/` 相关文件），核对 `--backdrop`、`--ring`、`--warning`、`--error`、`--success` 是否齐全，规划 `--divider` 的定义位置。
3. **路由与本地存储现状**：读取 `web/src/lib/hashRoute.ts` 并全局检索 `localStorage` 键名，记录需保留重定向兼容的旧 Hash 格式与需迁移的旧存储键名。
4. **运行页与画布复用关系**：检查 `web/src/components/guided/GuidedWorkbench.tsx` 与 `RelaySwimlanes.tsx`，确认 Guided 运行页复用 `CanvasWorkspace.tsx` 的方式。施工页 `GuidedLiveCanvas` 直接复用 `CanvasWorkspace`，因此 `BatonEdge` 粒子止动与并发上限归 UI-P3-M1，UI-P5A 只做 Lab 拖拽计算分离与性能〔决议二.9〕。
5. **后端文件与测试模块实名**：核对 `src/vibebaton/` 下 `assistant_redesign_proposal.md` 与 `studio_redesign_phased_plan.md` 提及的 Python 模块真实路径，并列出 `tests/` 目录实际 `test_*.py` 模块名（`python scripts/run_tests_parallel.py` 末尾参数为模块名而非 shell 通配符，需按实际模块名传参）。
6. **基线回归确认**：在干净工作树确认当前测试脚本（前端 `npx vitest run` / `npm run build -- --configLoader runner` 与后端 `python scripts/run_tests_parallel.py`）可正常跑通。

---

## 四、执行顺序与模块唯一归属

为防止界面期与功能期互相踩踏或重复造轮子，执行顺序与模块归属按以下规定：

### 4.1 执行顺序

按决议第五节 Step 0 → Step 12 推进（Step 0 与 Step 1 之间有 Step 0.5 速赢批），期号对照见第〇节。原稿的双轨并行拓扑图已作废（见提交 `6a4cd400`）。

### 4.2 重叠模块唯一归属表（禁止双方各写一套）

| 重叠能力 | 唯一归属阶段 | 另一轨的正确消费方式 |
|---|---|---|
| OS `prefers-reduced-motion` 动态监听（`web/src/lib/motion.ts`，`useReducedMotion` 已在 `:43`） | **UI-P0**（仅补缺） | `BatonEdge` 粒子止动在 **UI-P3-M1** 接入〔决议二.9〕 |
| 全局 `Esc` 关闭优先级与浮层管理（`web/src/lib/overlay.ts`、`focusTrap.ts`）、`lib/topLayerHost.ts` | **UI-P0** | 保留 `overlay.ts` 原 5 个导出，接管助手私有 `Escape` 监听（`AssistantRoot.tsx`）〔决议二.3〕；改栈前先列可叠加与须互斥清单，经用户确认后再改〔拍板 6〕 |
| 分供应商配额与冷却后端端点 | 已实现（主工作区助手重构，Step 0 归档） | 后续各期读取同一接口，不新建第二套配额端点 |
| 配额前端共享 store（`web/src/lib/providerQuota.ts`） | **Phase 35-M2**〔决议二.10〕 | 严格区分 `account_quota` / `channel_cooldown` / `assistant_local` 三域；`QuotaStatus`、`QuotaPopover`、`ProjectPricing` 统一订阅并删净各处自算配额；UI-P2 不抢建 |
| 计价模型与费用格式化（`pricing.py`、`cost_source`、`billingFormat.ts`） | 已实现（主工作区助手重构）+ 共用 `billingFormat.ts` | UI-P3、UI-P5A 与设置计价复用同名字段与格式化函数 |
| 28px 幽灵按钮、12px 护栏、`inert` 规则、`--divider` | **UI-P0** | 助手在工作台外侧（320–480px）；`InspectorPanel` 在工作台内侧（默认 380px），用 CSS 容器查询按工作台实际宽度判断，`< 900px` 时退化为底部 `Sheet`；Lab 双栏展开门槛 `>= 992px`；`<= 639px` 由 `MobileWorkbench` 接管〔拍板 9，取代决议二.7 的公式〕 |
| 文案文件隔离 | **各自负责** | 助手继续使用 `assistant/strings.ts`，主工作台继续使用 `i18n/messages.ts`，不合并文件但共用同一术语词表 |

---

## 五、逐阶段可执行施工手册（Playbook）

> 每期均应在 `.baton/00_RFC.md` 中落地后施工；以下每节均包含目标、真实文件清单、核心改造与验收命令。各节验收命令之外，每期一律再跑第二节第 8 条的全量门禁（含代码量自动检查）〔决议二.10、拍板 2〕。

### 阶段 1 · `[A1]` 助手后端遥测、计价、手动压缩与配额接口（已撤销）

> **〔决议二.1〕已撤销重做立项**：主工作区已实现本节内容，随 Phase 32 收尾在 Step 0 合并归档。下文只作背景参考，不得据此立项施工。

- **目标**：打通助手 `context_prompt_tokens` 与累计用量的分离统计、API 等效费用、手动压缩端点及分供应商配额/冷却查询。
- **核心文件**（具体符号按 Pre-Flight 核对为准）：
  - `src/vibebaton/assistant.py`、`assistant_transport.py`、`openai_responses.py`、`pricing.py`、`assistant_context.py`、`web_assistant.py`、`assistant_routes.py`、`opencode_api.py`、`web_opencode.py`、`db.py`、`web_server.py`
- **关键改造**：
  1. 分离单轮最新上下文窗口占用（`context_prompt_tokens`）与累计输入/缓存读取/输出 Token；OpenAI Compatible SSE 补充 `stream_options: {"include_usage": true}`，兼容解析 `prompt_tokens_details.cached_tokens` 与 Anthropic 缓存字段。
  2. 记录模型耗时、工具耗时、TTFT 与输出 TPS，随 `turn_done` 与历史会话接口下发。
  3. `pricing.py` 补全 `kimi-k2.5` 等常见助手模型单价，输出 `turn_cost_usd`、`session_cost_usd`、`total_cost_usd`、`cost_source: "billed" | "api_estimate"` 与缓存节省估算。
  4. 新增 `POST /api/assistant/chat/<session_id>/compact` 手动压缩接口（复用自动压缩摘要逻辑，返回压缩前后 Token、`released_tokens` 与分隔标记事件；生成中拒绝压缩并返回冲突状态码）。
  5. 对接按 `provider` 隔离的配额预算、重置时间、请求计数与 `cooldown_until` 时间戳。
  6. 可选：在 `turn_done` 中结合当前运行状态生成 1–3 条轻量推荐胶囊及默认 Ghost Text 预测。
- **验收**：所有新增字段向后兼容可选；针对上述模块的实际测试全部通过。
  ```powershell
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py <assistant/pricing/opencode 相关测试模块名>
  ```

---

### 阶段 2 · `[UI-P0]` 设计系统底座与跨页契约（Step 2，与 UI-P1a 同批）

- **目标**：建设统一 UI 基元、浮层管理、语义 Token 与静态护栏测试，**本阶段不改动既有页面视觉布局**（仅 `--divider` 分隔线与焦点环统一）。生产代码净增 `<= 0`（决议四.5 第 2 条）。〔拍板 7、8〕一次建齐基元，同期用新组件替换各页面手写的弹出框、菜单、提示并删除旧代码，外观不变，本期净增不超过 0。〔审计〕只建不替换时预计净增 500–900 行（推测）；`IconButton` 与现有 `Button size=icon` 重复，合并时择一。
- **核心文件**：
  - 修改：`web/src/index.css`、`web/src/components/ui/{ui.css,button.tsx,badge.tsx,switch.tsx,Modal.tsx,Toast.tsx}`、`web/src/lib/{overlay.ts,focusTrap.ts,motion.ts,locationLanding.ts,overlayLanding.ts}`、`web/src/components/{SplitHandle.tsx,splitPane.ts}`、`web/src/i18n/{messages.ts,index.tsx}`
  - 新建〔决议二.3，反向抽取法〕：`web/src/lib/topLayerHost.ts`（修复原生 `<dialog>` 的 `::backdrop` 遮挡 `Toast`）、`web/src/components/ui/{Popover,Menu,IconButton,Tooltip,Segmented}.tsx`。`Sheet`、`ActionDock` 在 UI-P2 首建，`InspectorPanel` 在 UI-P3 首建；`EmptyState`、`SectionHeader` 不在本期交付；`StatusMark`、`SettingSelect`、`lib/uiPrefs.ts`、`lib/drafts.ts` 已取消。
  - Token〔决议一.2、二.3〕：`web/src/index.css` 中 `--fs-badge` 由 `0.6875rem` 改为 `0.75rem`（12px），同步 `web/src/styles/tokensContract.test.ts` 第 292 行字面量断言与第 300 行最低字号断言（11 → 12），回归标签宽度、表格高度与中英文换行；新增全局 `--warning` / `--error` / `--success`。〔拍板 15〕新色名定义为别名：`--warning: var(--status-waiting)`、`--error: var(--status-failed)`、`--success: var(--status-passed)`，与现有 `--destructive: var(--status-failed)` 同一做法。〔审计〕改后 `--fs-badge` 与 `--fs-meta` 同为 `0.75rem`。
- **关键规范**：
  1. `overlay.ts` 升级为 LIFO 栈，保留原 5 个导出并接管助手私有 `Escape` 监听〔决议二.3；拍板 6：先列清单经用户确认再改〕；实现 `closed → opening → open → closing → closed` 状态机，`closing` 即设 `inert`；记录触发器引用（卸载时回退到区域标题/容器）、是否模态、是否参与路由切换自动关闭（记忆型视图开关除外）。
  2. 统一几何契约：`44px` 顶栏、`52px` sticky 底坞、`InspectorPanel`（UI-P3 首建；默认 `380px`，`320–480px` 可拖拽、双击复位并记忆；按工作台容器宽度（CSS 容器查询）`< 900px` 时退化为带遮罩的底部 Sheet〔拍板 9〕）、`Segmented`（`radiogroup`/`radio`）。`StatusMark`、`SettingSelect` 已取消，原生 `<select>` 保留〔决议二.3、二.5〕。
  3. 新增语义变量 `--divider`（`color-mix` 混合 `--border` 60%）；禁止新增 `--status-*`，现有 `:root` `--status-*` 色板保留〔决议二.4〕。
  4. **Vitest 静态护栏测试**：扫描 `web/src`，禁止新增硬编码色值、禁止 `< 12px` 字号、禁止新增 `--status-*`、校验 `messages.ts` 中英键集合完全一致（既有存量违规先列白名单并标注归属期，白名单只减不增）。
  5. （已取消〔决议二.3〕）`uiPrefs.ts` 带版本号的双写迁移。
  6. 收敛 `web/src/testSupport/reactDom.ts` 与各测试文件自带的重复 DOM 辅助（决议五 Step 2）。
- **验收**：所有新基元与护栏通过单测；前端构建与后端回归全绿。
  ```powershell
  cd web
  npx vitest run src/components/ui src/lib src/i18n
  npm run build -- --configLoader runner
  cd ..
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py
  ```

---

### 阶段 3 · `[UI-P1a / UI-P1b]` 全局外壳与导航（页 1；UI-P1a 深链协议在 Step 2，UI-P1b 44px 顶栏在 Step 7）

- **目标**：收敛为 `44px` 单行顶栏，统一溢出菜单、命令面板、收件箱、术语表/透镜、全局 Toast 宿主与 Guided/Lab 切换边界。
- **核心文件**：
  - 修改：`web/src/App.tsx/.css`、`HeaderBar.tsx/.css`、`palette/{CommandPalette.tsx/.css,registry.ts,matcher.ts,shortcut.ts}`、`guided/{DecisionInbox,GlossaryDrawer,OvernightBriefingDialog,MobileWorkbench}.tsx/.css`、`term/{TermLensRoot,TermHost,termStore}.ts(x)`、`Term.css`、`tour/{GuidedTourOverlay.tsx/.css,tourSteps.ts}`、`lab/LabHost.tsx`（仅模式切换入口）、`lib/{hashRoute,workspaceEvents}.ts`、`i18n/messages.ts`
  - 新建：`web/src/components/ui/OverflowMenu.tsx`
- **关键改造**：
  1. 顶栏左侧：品牌 + `24px` 模式胶囊 + 面包屑；右侧 `28px` 幽灵图标按钮：收件箱、命令面板、术语透镜（`aria-pressed` 驱动状态）、术语表、实验室入口；窄容器按优先级收进 `⋯` 溢出菜单，功能全等价。
  2. 顶栏浮层互斥态：`none | inbox | palette | glossary | briefing | overflow`；`Esc` 仅关栈顶并回焦触发器；路由或模式切换自动收起全部浮层。
  3. 收件箱角标、列表与「N 条新」共享单一数据源，归档清空后角标消失并展示空态。
  4. 命令面板居中定位不与动画 `transform` 冲突，匹配逻辑逐条指令独立匹配（不做跨条拼接误匹配）。
  5. Guided / Lab 切换以 Hash 路由为唯一事实来源；Inspector 开关按模式分别记忆；全局 Toast 宿主提升至 `App.tsx`。原「切换前检查 `drafts.ts`」已取消〔决议二.3、二.6〕。
  6. `GuidedTourOverlay` 锚点切换为稳定 `data-*` 属性（导览按〔拍板 4〕保留）；旧 Hash 经 `hashRoute.ts` 单向兼容重定向；旧顶栏样式保留至 UI-P2 开工后清理。
  7. **UI-P1a 深链协议（Step 2）**〔决议四.4〕：`App.tsx:870,876` 的设置深链直达具体落点（单价 `#/settings/data?dialog=pricing`，阵容 `?group=lineups`）；`shortcut.ts:36` 改为「确认态属性存在且不是 `""` / `"false"`」就拦截 `Ctrl+K`，并给 `DesktopSettings.tsx` 的重启确认框补 `data-confirm-open="true"`（保留非模态 `GuidedDecisionDrawer` 豁免）。
  8. **UI-P1b（Step 7）**〔决议五 Step 7、四.2〕：`HeaderBar` 44px 单行 + `OverflowMenu.tsx`；`CommandPalette` 去掉与设置重复的 6 个偏好开关；设置中心轻量收口见阶段 9。晨报弹窗 `OvernightBriefingDialog` 在 Phase 33-M2 并入 `DecisionInbox`。〔拍板 4〕晨报并入收件箱、命令面板去掉 6 个重复开关照做；流体换肤与水声、导览与 `QuickStart` 保留。
- **验收**：Esc 回焦、窄屏 `⋯` 可达、切换页面浮层收起、旧 Hash 直达、任意页面可弹 Toast。
  ```powershell
  cd web
  npx vitest run src/components/palette src/components/term src/components/guided src/lib
  npm run build -- --configLoader runner
  cd ..
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py
  ```

---

### 阶段 4 · `[A2]` 助手前端重构与高危缺陷修复（已撤销）

> **〔决议二.1〕已撤销重做立项**：主工作区已实现，Step 0 合并归档时只修两项实查缺陷：`assistantStore.ts` 跨工作区额度请求串台、`AssistantPanel.css:166` 裸 `outline: none`。〔审计〕串台路径：`refreshQuota` 只按渠道去重在途请求、不带工作区代次；`updateWorkspace` 切换工作区时不清额度；`send` 在冷却中直接返回——工作区 A 的冷却会挡住工作区 B 的发送。下文只作背景参考。

- **目标**：1:1 还原定稿的助手交互原型，并一并清除审计发现的 4 项 P0 与 4 项 P1 缺陷。
- **核心文件**：
  - 修改：`web/src/components/assistant/{AssistantRoot.tsx/.css,AssistantPanel.tsx/.css,assistantStore.ts,api.ts,types.ts,strings.ts,ConfirmCard.tsx}`
  - 新建（建议拆分）：`EmptyStage.tsx`（VibeBaton 接力棒 S 型轨道 SVG/CSS 舞台）、`ContextPopover.tsx`、`QuotaPopover.tsx`、`ComposerGhostInput.tsx`、`web/src/lib/providerQuota.ts`（若 P2 尚未建立）
- **关键改造与必修缺陷**：
  1. **UI 与交互落地**：极简顶栏（3 枚 `28px` 幽灵图标 + 临时对话浮层 Toast）；空会话接力棒舞台（聚焦柔化、临时对话虚线态、reduced-motion 静态中间态、底部摘要与动态切换胶囊）；无框助手正文与轻量化思考折叠行；代码块悬停/触屏常显带底色复制按钮（区分成功/失败）；右下角纯无框 `⌃ / ⌄` 幽灵折线导航（`⌃` 跳至上一轮回复结尾 `[data-turn-end]`）；隐藏垂直滚动条自适应多行输入 + `Tab` 幽灵预测（聚焦且光标在末尾、无选区、无浮层、非 IME 态显示，同步清空 `placeholder`）；模型/思考/Context 环/额度液位柱（不加「余」字）紧贴上方弹出，含手动压缩动画、分隔线定位与三列费用（本次/本会话/总费用 + API 等效估算）。
  2. **必修 P0**：
     - `api.ts`：`AbortController.signal` 透传至 `fetch` 与首帧前读取循环，实现真正秒停；
     - `AssistantRoot.tsx`：面板 `320–480px` 拖拽使用 `setPointerCapture` 与完整卸载清理，避免监听泄漏；支持键盘 `←/→` `16px` 步进与双击复位 `480px`；
     - `ConfirmCard.tsx` / `assistantStore.ts`：确认卡执行期间锁定输入与模式切换；
     - 浮层与 `Escape` 统一接入 P0 的 `overlay.ts` 浮层栈。
  3. **必修 P1**：显式 `pinnedToBottom` + `overflow-anchor: none` 避免流式拉扯；统一使用后端 `context_prompt_tokens`；压缩/发送/切模型分母重算/跨供应商冷却定时器严格加版本号与供应商隔离守卫。
- **验收**：更新并全绿通过 `AssistantRoot`、`AssistantPanel`、`assistantStore`、`api` 相关单测；桌面端实测 `320/360/480px`、暗亮主题、IME 输入、手动压缩与冷却倒计时。
  ```powershell
  cd web
  npx vitest run src/components/assistant src/lib
  npm run build -- --configLoader runner
  ```

---

### 阶段 5 · `[UI-P2]` 蓝图发车面外壳定型（页 2，Step 4）

- **目标**：清晰表达「能不能发车、差什么」，主行动按钮永远在底坞右侧同一位置，长表单收进右侧 Sheet。
- **核心文件**：
  - 修改：`web/src/components/blueprint/BlueprintSetupLanding.tsx`、`guided/{GuidedBrainstormStep,GuidedSetupStep,GuidedLaunchBar,ReadinessCapsule,WorkflowSwitchPill,SceneModeOffer,CliSummaryBar,L0ModelSwitcher,InstallConfirmPopover}.tsx/.css`、`guided/{QuotaStatus.tsx,ProjectDefaultsModal.tsx,guidedErrors.ts,useGuidedSession.ts}`、`guided/ContextDrawer.tsx/.css`、`inspector/wizard/{RfcStep.tsx/.css,messages.ts}`、`inspector/launchWizard.ts`、`nodes/readiness.ts`、`i18n/messages.ts`
  - 新建〔决议五 Step 4〕：`guided/launchReadiness.ts`、`ui/Sheet.tsx`、`ui/ActionDock.tsx`。`providerQuota.ts` 不在本期建，归 Phase 35-M2〔决议二.10〕。
  - 后端（可选增量）：`src/vibebaton/{guided_session,web_server}.py` 返回结构化就绪检查项（项 + 级别 + 原因）
- **关键改造**：
  1. 就绪状态唯一真相源（`readiness.ts`）：`就绪 / 部分就绪 / 阻塞 / 配额冷却` 四态严格驱动顶栏微徽章、底坞左侧摘要、次级与 Primary（阻塞与冷却态 Primary 设 `aria-disabled="true"` 并点击弹出原因 Popover）。
  2. 渐进披露：已完成步骤折叠为单行摘要；RFC 预览、工作区与工具配置移入右侧 `380px` Sheet；规模建议条收起后不留占位且内部控件不可聚焦（`inert`）；发车确认改用遮罩模态对话框。
  3. 「前往设置」调用统一深链 `open(section, group)` 触发 `--ring` 双脉冲；`QuotaStatus.tsx` 等 Phase 35-M2 建成 `providerQuota.ts` 后再订阅。
  4. 〔决议五 Step 4〕`GuidedLaunchBar` 外壳定型为底坞 + 发车确认容器 + 右侧 `380px` Sheet；`SceneModeOffer` 强弹窗改为发车区非模态内联推荐；确认容器预留一行策略位，供 Phase 35、36 填入。
- **验收**：就绪态不误报红标，顶栏与底坞待处理数始终一致；切换页面回来模态自动收起；阻塞态点击 Primary 可解释原因。
  ```powershell
  cd web
  npx vitest run src/components/guided src/components/blueprint src/components/inspector src/components/nodes src/lib
  npm run build -- --configLoader runner
  cd ..
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py <guided/brainstorm/rfc/opencode 相关测试模块名>
  ```

---

### 阶段 6 · `[UI-P3]` 施工监控页与共用画布（页 3，Step 8；必须早于 UI-P4）

- **目标**：节点/交接/门禁统一进 `InspectorPanel`，日志区与动作坞合二为一，去除打断式失败/暂停横幅，严防 SSE 竞态。
- **核心文件**：
  - 修改：`web/src/components/guided/{GuidedWorkbench,BottomDock,RelaySwimlanes,NodeDetailDrawer,HandoffCard,GateActivity,LiveCallOutput,NodeModelEditor,GuidedFailedBanner}.tsx/.css`、`guided/{BriefingRunBlock.tsx,typewriterStore.ts,FailureDiagnosis.css,failureDiagnosis.ts,FailureDiagnosisDialog.tsx,FailureDiagnosisSummary.tsx,FailureRecoverySection.tsx}`、`i18n/{liveEvents,runLimits,blockedScope,messages}.ts`、`lib/runLinkReload.ts`
  - 后端（可选增量）：`src/vibebaton/{live_output,web_server,web_diagnosis}.py` 增补与 A1 同名口径的耗时与费用字段
- **关键改造**：
  1. 四态状态机：`执行中`（连线流动 + 次级「停止…」模态确认 + Primary「进入签收」`aria-disabled`；不用无限循环呼吸点〔决议二.8〕）/ `已暂停`（`--warning` + 静止）/ `失败`（`--error` + 连线变红静止 + 查看诊断/重试）/ `完成`（中性静止 + 进入签收）。
  2. 统一 Inspector：`NodeDetailDrawer` 剥离抽屉外壳作为内容节接入 `InspectorPanel`；按对象 ID 切换，对象在实时更新中消失时显示「对象已不存在」空态且不自动关闭、不抢焦点。
  3. 合一底坞：左摘要、中日志 Tabs（`aria-pressed`）、右唯一 Primary；上方日志面板记忆高度 `120–720px` 并支持双击复位。
  4. 实时数据与 SSE 防竞态：流式文本去框 `mono 12px / 1.6`；距底 `40px` 自动跟随，离开浮出「↓ N」；Run ID 全站统一可点击复制；Primary 点击校验状态版本防误触发，SSE 重渲染不得移动焦点或关闭浮层，卸载/切换运行立即取消订阅并丢弃迟到事件。
  5. `GuidedFailedBanner` 暂保留导出名防断引用（内部改为顶栏微徽章），UI-P5C 统一重命名/清理。
  6. **画布动效止动（本期 M1）**〔决议二.9〕：施工页 `GuidedLiveCanvas` 直接复用 `CanvasWorkspace`，用 `useReducedMotion()` 门控 `BatonEdge` 的 `<animateMotion>` 粒子，并加运行态守卫与并发上限。〔审计〕`useReducedMotion` 已在 `lib/motion.ts:43`；`BatonEdge.tsx:92,95` 两处 `<animateMotion repeatCount="indefinite">` 目前没有门控。
  7. 〔决议五 Step 8〕首建 `ui/InspectorPanel.tsx`，收编 `ContextDrawer` / `NodeDetailDrawer`；退役 `GuidedDecisionModal.tsx:752-761` 的兼容包装并去重横幅；扩展 `BottomDock` 主行动与未读跟随。〔审计〕该包装在生产代码里没有引用，但 `palette.test.ts:890` 仍把它列在清单里，退役时同步改测试。
- **验收**：1280px 宽度同时打开助手时画布字号 `>= 12px`、Inspector 自动判定推挤或底部 Sheet；切到失败/暂停态流动立即停止；Esc 关闭 Inspector 后焦点精确返回触发行/节点。
  ```powershell
  cd web
  npx vitest run src/components/guided src/i18n src/lib
  npm run build -- --configLoader runner
  cd ..
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py <live_output/web_server/diagnosis/gates 相关测试模块名>
  ```

---

### 阶段 7 · `[UI-P4]` 终审签收页（页 4，Step 9，依赖 UI-P3）

- **目标**：构建「结论 → 证据 → 变更」无框骨架，单主行动随 5 种签收状态精准切换，支持不丢失的 Diff 批注草稿。
- **核心文件**：
  - 修改：`web/src/components/guided/{GuidedSignOffPanel,SignoffDiffViewer,EvidenceMatrix,PanelTraceSection,CrossReviewConfirmModal,GuidedDecisionDrawer,GuidedDecisionModal,LineageSummary,LineageTimeMachine}.tsx/.css`、`guided/{signoffAnnotations.ts,SignOffOutcomeCard.tsx,signOffOutcome.ts,panelTrace.ts,crossReview.ts,lineageTargets.ts,BottomDock.tsx}`、`inspector/BattleReportModal.tsx`（完整报告改为 Sheet）、`ui/MarkdownView.tsx/.css`、`i18n/messages.ts`
  - 后端（可选增量）：`src/vibebaton/{signoff_diff,evidence,web_server}.py` 返回结构化门禁失败计数与证据摘要
- **关键改造**：
  1. 首屏一句判词 + 一行 `tabular-nums` 指标，下方为「证据」「变更」两段（`32px` sticky 段头）；长报告/原始输出/会审长文统一进 Inspector 或 Sheet（不做全站清零 `<details>`〔决议二.5〕）。
  2. 五态对照：`待签收`（拒绝… / 批准）/ `已有批注`（底坞 Tab 显批注数 / 提交修改 · N）/ `门禁失败`（`--error` · N 门禁失败 / 批准为 `aria-disabled` + 原因）/ `合并校验中`（`aria-busy` + 证据与 Diff 区 `inert`）/ `合并失败`（恢复暂存 / 回滚…破坏性模态）。判词、徽章、底坞计数必须共享同一选择器。
  3. Diff 行键盘可聚焦（`Enter`/`Space` 打开批注浮层），草稿按 `文件+行` 存入 `signoffAnnotations.ts` 扩展的未提交编辑恢复缓冲区（独立 `lib/drafts.ts` 已取消〔决议二.3〕），关闭浮层/切文件/切页不丢失；进入合并校验中时自动收起批注浮层。
  4. 人工裁决除破坏性场景外改走 `InspectorPanel` 节；全页停用多变体 `Badge`，统一语义 `color-mix` Diff 着色（`StatusMark` 已取消〔决议二.3〕，状态色沿用 `--status-*`〔决议二.4〕）。
  5. 〔决议五 Step 9〕展示 Phase 36 的豁免标注；修 `MobileWorkbench` 延迟 Diff 串运行；给 `report.compute_run_telemetry` 补预加载参数后拔除 `web_server.py` 的兼容补丁。〔审计〕补丁实际在 `web_server.py:122-173`，同时兼容遥测与 `case_export.export_sanitized_case` 两处旧调用形态；生产中的 4 参数调用（`:2650`、`:5585`）是把已读出的运行、里程碑、任务和事件直接传入，避免同一请求重读全量事件；`tests/test_panel_trace_api.py:664-675` 同时依赖两处旧调用形态，拔除时一起改。
- **验收**：合并校验中证据与 Diff 不可交互聚焦；待签收态不显示 `0` 批注计数；草稿跨页保留；仅有拒绝/回滚走遮罩确认。
  ```powershell
  cd web
  npx vitest run src/components/guided src/components/ui src/components/inspector
  npm run build -- --configLoader runner
  cd ..
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py <signoff/evidence/panel/web_server 相关测试模块名>
  ```

---

### 阶段 8 · `[UI-P5A]` Workflow Lab 布局与性能（Step 11，默认跳过）

> 〔决议四.2、五 Step 11〕默认跳过，仅在实测百节点画布卡顿后启用；启用时只做三栏布局（展开门槛 `>= 992px`）、左下小地图浮岛、全 `lucide-react` 回放菜单、拖拽位置与结构计算分离。粒子止动已前移到 UI-P3。`PricingModal`、`RecipeTransferModals` 空壳与 Lab `export-case` 死分支在 Step 0.5 处理；`tour/*` 与 `QuickStart` 按〔拍板 4〕保留。

- **目标**：回归「左库 240px + 中央画布 + 右侧 `InspectorPanel` + 左下唯一浮岛」稳定布局，优化百节点画布性能（原生 `<select>` 保留〔决议二.5〕）。
- **核心文件**：
  - 修改：`web/src/components/lab/{LabHost.tsx/.css,useLabState.ts,labLineup.ts}`、`guided/labLineupBridge.ts`、`CanvasWorkspace.tsx/.css`、`nodes/BatonNode.tsx/.css`、`edges/BatonEdge.tsx/.css`、`ui/base-node.tsx`、`LeftSidebar.tsx/.css`、`RightInspector.tsx/.css`、`PlaybackBar.tsx/.css`、`playbackLabels.ts`、`sidebarTransfer.ts`、`recipePlaza.ts`、`inspector/{GraphEditor.tsx,PricingModal.tsx/.css,billingFormat.ts}`、`RecipeTransferModals.tsx/.css`、`QuickStartModal.tsx/.css`、`transfer/{ExportCaseModal,ExportRecipeModal,ImportTransferModal}.tsx`、`transfer/{exportCase,exportRecipe,importPreview}.ts`、`tutorial/TutorialDiagrams.tsx`、`i18n/{messages,presets}.ts`
- **关键改造**：
  1. 左栏（`⌘\`）与右 Inspector（`⌘.`）折叠态均由 `aria-pressed` 驱动；Inspector 头部关闭按钮为真实可聚焦按钮；小地图作为唯一左下浮岛（内缩 `12px`）的锚定 Popover，设为「记忆型视图开关」不参与切换/外部点击自动关闭。
  2. 底坞统一承载 4 种 Lab 模式：`编辑` / `回放`（隐藏问题 Tab，集成刻度条与速度 Chip） / `错误`（导出 `aria-disabled` + 修复首个问题） / `不支持`（传输控件 `inert`）。案例/场景/速度全部改用 `24px` Chip + Menu。
  3. 导出/分享改走锚定菜单（明确区分复制成功/失败），导入预览与定价宽表进 Inspector 节或右侧 Sheet，仅覆盖未保存内容时弹遮罩确认。
  4. **画布性能**：`BatonNode`/`BatonEdge` 记忆化，节点拖拽期间禁止重算 Inspector 内容与写入 `localStorage`（松手后一次性提交）；Inspector 开合不重置画布视口。粒子止动与并发上限已前移到 UI-P3〔决议二.9〕。
- **验收**：折叠后按钮取消激活态且宽度记忆准确；百级节点拖拽流畅；reduced-motion 下画布与教程图全静止。

---

### 阶段 9 · 设置中心轻量收口（并入 `UI-P1b`，Step 7）

> 〔决议二.6、二.4〕取消「本机 / 项目 / 团队」三段导航、全站草稿底坞与运行中项目分区 `inert` 锁死。维持 6 个路由分区（`preferences / notifications / providers / assistant / project / data`），只加「本机与连接 / 当前项目与数据」两级视觉组头，不虚构「团队」段；保持干净态 0 主按钮；运行中改为非阻塞提示「修改将在下次发车生效」。`ScopeBadge.tsx` 保留并升级为「16px 图标 + Tooltip + `.sr-only` + `data-scope`」，继续服务 `ConfirmCard.tsx`。下文已按此改写。

- **目标**：图形化表达作用域，完善深链定位与共享配额展示（「即时生效 vs 草稿保存」双轨已取消〔决议二.6〕）。
- **核心文件**：
  - 修改：`web/src/components/settings/{SettingsCentre.tsx/.css,SettingsLayout.tsx,projectCache.ts,ScopeBadge.tsx}`、`settings/` 下全部分区组件（`Preferences`、`Notifications`、`DesktopSettings`、`DataSection`、`CredentialSettings`、`ProviderTools`、`ProjectDefaults`、`ProjectLineups`、`ProjectPricing`、`SceneModeSettings`、`ApprovalPolicyPicker`、`AssistantSettings`、`CliScanCacheSetting`、`DiagnosisDefaults`、`OpenCodeApiSettings`、`PersonaSettings`、`RemoteAccessSettings`、`WorktreePresetsSettings`）、`guided/ProjectDefaultsModal.tsx`、`RemoteLoginView.tsx/.css`、`i18n/messages.ts`
  - 后端（可选增量）：`src/vibebaton/{studio_settings,web_server}.py` 支持部分字段保存并逐项返回结果（保持全量提交兼容）
- **关键改造**：
  1. （已取消〔决议二.6〕）双轨保存与全站草稿底坞；即时项沿用现有保存方式与 `aria-live` 反馈。
  2. 运行中不锁定、不设 `inert`，在受影响的项目分区显示非阻塞提示「修改将在下次发车生效」〔决议二.6〕。
  3. 维持 6 个路由分区，左侧导航只加「本机与连接 / 当前项目与数据」两级视觉组头并标记 `aria-current="page"`；组头用升级后的 `ScopeBadge`（`16px` 图标 + Tooltip 说明真实存储位置）；长尾编辑进 Inspector，计价宽表进 Sheet；密钥只写且掩码展示；配额与冷却等 Phase 35-M2 建成 `providerQuota.ts` 后订阅。
  4. 深链接口 `open(section, group)` 自动滚动到目标组并触发 `--ring` 双脉冲高亮（深链直达的修复在 UI-P1a，见阶段 3 第 7 条）。
- **验收**：运行中修改项目设置时出现「下次发车生效」提示且不被拦截；Switch 关态滑块双主题清晰；干净态无主按钮；蓝图「前往设置」深链直达并高亮准确。

---

### 阶段 10 · `[UI-P5C]` 契约安全收口与全矩阵桌面走查（Step 12，全部前序合入后执行）

- **目标**：彻底清零过渡期保留的旧变量、旧组件、旧键名与白名单，完成 Studio 轨与助手轨联合全量验收。
- **清零对象**：
  1. 不清零 `--status-*`〔决议二.4〕：只扫描并禁止业务组件新增裸 `var(--status-*)`；
  2. `web/src/components/ui/badge.tsx` 废弃多变体；
  3. 保留 `ScopeBadge.tsx`〔决议二.4〕；`settings-pill` 类仍被 `ProviderTools.tsx` 使用，不在清零范围；
  4. 不清零原生 `<select>` / `<details>`〔决议二.5〕：只核对 9 处模型选择器已由 Phase 34-M3 的 `<ModelPicker />` 替换并删净旧级联下拉框；
  5. 各期暂留的旧样式、失去消费者的旧 CSS、`GuidedFailedBanner` 过渡包装命名、`messages.ts` 废弃无引用键、UI-P0 护栏白名单（清零归零）；
  6. *注*：`localStorage` 旧键清理代码建议作为独立收口或晚一个版本移除，避免过早清除影响紧急回滚。
- **终审验证命令（必须全部零错误、零残留通过）**：
  ```powershell
  # 1. 契约核查〔决议二.4、二.5〕：业务组件不得新增裸 var(--status-*)，模型选择器只剩 <ModelPicker />。
  #    检查写成 Vitest 静态护栏，随下面的全量前端单测一起运行；另跑第二节第 8 条全量门禁。

  # 2. 全量前端单测与生产构建（独立干净工作树 + web/node_modules 联接）
  cd web
  npx vitest run
  npm run build -- --configLoader runner
  cd ..

  # 3. 全量 Python 回归门禁
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  python scripts/run_tests_parallel.py
  ```
- **人工桌面走查清单（合入前必做）**：
  - 暗色主题 / 亮色主题对比度与 `--divider` / Switch 滑块清晰度；
  - 中文 / 英文切换无截断、无括号硬拼接；
  - OS 开启 `prefers-reduced-motion` 后全局零循环动画、交互退化为 `<= 80ms` 淡入淡出或静态描边；
  - `1280px`（同时展开助手 + Inspector）与工作台容器宽度 `< 900px` 的窄工作台（Inspector 退化为底部 Sheet，〔拍板 9〕）无重叠与文字 `< 12px`；
  - 助手 `320/360/480px`、IME 中文输入 `Tab` 预测、手动压缩、分供应商冷却倒计时。
- **收尾经验沉淀**：按 `AGENTS.md` 检查本次施工是否有新工程经验需写入 `docs/ENGINEERING_LESSONS.md`，并顺序运行 `python scripts/search_lessons.py --build`、`python scripts/search_lessons.py --check` 与 `python scripts/run_tests_parallel.py test_search_lessons`。

---

## 六、每期独立回滚边界速查

- **UI-P0**：唯一硬前置；一旦后续期合入不可单独撤回。
- **UI-P1a / UI-P1b / UI-P2 / UI-P4 / UI-P5A**：任意一期均可直接 `git revert` 对应合并提交独立撤回（得益于后端只增字段、旧路由重定向兼容与旧组件延迟至 UI-P5C 删除）。A1 / A2 已撤销，不单独立期。
- **UI-P3**：若 UI-P4 已合入，需先 revert UI-P4 再 revert UI-P3。
- **UI-P5C**：单独一次合并提交放在最后，出现样式/键名遗漏问题可单独回滚 UI-P5C 恢复旧变量与过渡包装。
