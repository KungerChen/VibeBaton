# Studio 界面重构与功能主线整合 · 三方会审确认决议（2026-12-18）

- **状态**：前置准备、第三轮（Phase 36）与第四轮（精简瘦身与防膨胀）交叉会审定稿均已落盘，未改动任何业务代码或 `main` 提交历史。〔审计更正〕原文称「设计基准入仓」，实际当时只在主工作区，未进任何提交；2026-12-19 已提交到分支 `docs/design-baseline-20261219`（原稿 `6a4cd400`，更正在其后一个提交），随 Step 0 并入 `main`。
- **评审方**：
  - 第一～三轮：Codex `gpt-6.3-astra@max` · Claude `claude-fable-5-2@high` · Gemini `gemini-4-carbon@high`
  - 第四轮：Codex `gpt-6.3-astra@xhigh` · Claude `claude-opus-5-5@max` · Gemini `gemini-4-carbon@high`
- **关联资产（同目录）**：
  - [studio_redesign_ai_execution_plan.md](studio_redesign_ai_execution_plan.md)
  - [studio_redesign_phased_plan.md](studio_redesign_phased_plan.md)
  - [studio_full_redesign_showcase.html](studio_full_redesign_showcase.html)
  - [assistant_full_redesign_before_after.html](assistant_full_redesign_before_after.html)
  - [assistant_redesign_proposal.md](assistant_redesign_proposal.md)（2026-12-19 补入）
- **风险审计**：[TRI_REVIEW_RISK_AUDIT_20261218.md](TRI_REVIEW_RISK_AUDIT_20261218.md)。正文中「〔审计更正〕」是对事实的更正，不改变决议本身。
- **用户拍板**：审计提出的待定事项已于 2026-12-19 由用户逐条拍板，结果见第六节；与前文冲突处以第六节为准，受影响的条目标有「〔第六节第 N 条〕」。

- **编号更新（2026-12-19）**：新插入一期 Phase 33「无人值守模式与速赢批删减」，它同时完成第五节的 Step 0.5 速赢批。下文原定的 Phase 33、34、35、36 依次顺延为 Phase 34、35、36、37，正文保留原编号不改，按本条对照阅读。见 [.baton/00_RFC.md](../../.baton/00_RFC.md)。

---

## 一、已执行的三项前置确认动作

1. **S0 无损备份快照已建立**：
   - 分支：`backup/s0-main-worktree-20261218`
   - 提交：`e713f02f867ef91fed4f3eb923d70e08ab7e2dec`（短哈希 `e713f02f`，基于 `HEAD` `8199a137`）
   - 范围：通过独立临时 Git 索引打包当前主工作区全部未提交业务与文档改动（共 156 个差异文件），**排除本机 `.baton/baton.toml`**；主工作区文件、暂存区（空）及 `main` 指针均原封不动，未干扰正在运行中的 Phase 32。
2. **全站最小徽标字号拍板升至 `12px`（排入 `UI-P0-M1` 实施）**：
   - 将 `web/src/index.css` 中的 `--fs-badge` 由 `0.6875rem`（`11px`）修改为 `0.75rem`（`12px`），并在同一里程碑同步更新 `web/src/styles/tokensContract.test.ts` 第 `292` 行精确字面量断言与第 `300` 行最低字号断言（`11` → `12`），同时回归标签宽度、表格高度与中英文换行。
3. **仓库外视觉原型与规划文档已迁入 `docs/design/`**：
   - 四份上游规格与 HTML 交互原型已原样复制至本目录，供后续独立工作树与自举执行模型直接读取，无需访问仓库外路径。
   - 〔审计更正〕原样复制的四份是执行计划、分期方案和两份 HTML 原型；执行计划列为助手轨权威规格的 `assistant_redesign_proposal.md` 当时漏了，执行计划里也仍是仓库外绝对路径。2026-12-19 已补入该文件，并把三份文档中的绝对路径改为仓库内相对路径。自举工作树从提交创建，文件进了提交才读得到。

---

## 二、对 `studio_redesign_ai_execution_plan.md` 的 10 项强制修订

1. **撤销 `A1`、`A2` 重做立项**：主工作区已实现助手界面重构、上下文压缩与遥测配额，改在 Phase 32 收尾后合并归档，并修复两项实查缺陷（`assistantStore.ts` 跨工作区额度请求串台、`AssistantPanel.css:166` 裸 `outline: none`）。
2. **采用独立 `UI-P*` 期号**：绝不占用 `Phase 32–36` 功能主线期号；功能期拥有数据、状态机与权限逻辑，UI 期仅负责基元与容器外壳。
3. **`UI-P0` 瘦身（反向抽取法）**：仅交付 `--fs-badge: 0.75rem`、全局 `--warning/--error/--success`、`lib/topLayerHost.ts`（修复原生 `<dialog>` `::backdrop` 遮挡 `Toast` 的现存 Bug）、升级版 `lib/overlay.ts` LIFO 栈（保留原 5 个导出，接管助手私有 `Escape` 监听）以及 `Popover / Menu / IconButton / Tooltip / Segmented`；`Sheet` 与 `InspectorPanel` 随首个消费页面落地，取消重复建设 `SettingSelect`、`StatusMark`、`uiPrefs` 双写迁移与独立 `drafts.ts`。〔审计更正〕现有 `overlay.ts` 是单槽互斥（打开新浮层会先关掉上一个，`overlay.test.ts:6` 钉死），不是栈；自己处理 `Escape` 的生产文件有 16 个。改为 LIFO 会改变现有交互。〔第六节第 6、7、8、15 条〕改栈前先列出可叠加与须互斥的浮层清单，经用户确认后再改；基元一次建齐，并在同期替换各页面的手写实现，净增不超过 0；新色名定义为 `--status-*` 的别名。
4. **保留 `:root` `--status-*` 色板与 `ScopeBadge.tsx`**：拒绝全站清零 `--status-*`（守住 `tokensContract.test.ts` 30 变量及 WCAG 对比度门禁），`UI-P5C` 仅扫描禁止业务组件新增裸 `var(--status-*)`；保留 `ScopeBadge.tsx` 并升级为「`16px` 图标 + `Tooltip` + `.sr-only` + `data-scope`」（同时继续服务 `ConfirmCard.tsx`）。
5. **取消全站清零 `<select>` / `<details>`**：仅由 `Phase 34-M3` 的统一 `<ModelPicker />` 替换 9 处需要搜索和比对渠道的模型选择器；保留 `MobileWorkbench.tsx`（`<= 639px`）及简单表单/折叠区的原生控件。
6. **取消设置中心「三段导航」「全站草稿底坞」「运行中项目分区 `inert` 锁死」**：维持 6 个路由分区（`preferences / notifications / providers / assistant / project / data`，仅加「本机与连接 / 当前项目与数据」两级视觉组头，不虚构「团队」段）；保持干净态 `0` 主按钮契约；运行中改为非阻塞「修改将在下次发车生效」提示。
7. **修正有效工作台宽度测量**：`InspectorPanel` 与 Lab 三栏布局必须扣除已展开的悬浮助手实际遮挡宽度（`effectiveWidth = containerWidth - (assistantOpen ? assistantDockWidth + 16 : 0) < 900` 退化为底部 `Sheet`；Lab 双栏展开门槛 `>= 992px`；`<= 639px` 继续由 `MobileWorkbench` 独立接管）。〔第六节第 9 条〕改用 CSS 容器查询按工作台实际宽度判断，不再用此公式。
8. **严守 `tokensContract` 与 `i18n.test.ts` 硬门禁**：浮层偏移用 `4px/8px`（禁 `6px` 与 `backdrop-filter: blur`）、禁施工页无限呼吸点、禁 Emoji 字符（如 `⏮ ▶ ⏭` 改用 `lucide-react`）、英文文案 100% 纯 ASCII、禁出现 `/opencode/i` 字样、新键禁入 `guided.m3`、单屏可见 `data-primary="true"` 恒为 `1`。〔审计更正〕与第 6 条「保持干净态 `0` 主按钮」冲突（`movedControlsInventory.test.ts:365` 断言设置干净态为 0），全局也没有「恒为 1」的检查；`i18n.test.ts:360` 只锁 `guided.m3` 顶层 20 组，组内加键不会被拦。〔第六节第 11 条〕改为每屏最多 1 个主按钮，设置干净态可以为 0。
9. **`BatonEdge` SMIL 止动前移至 `UI-P3`**：施工页 `GuidedLiveCanvas` 直接复用 `CanvasWorkspace`，必须在 `UI-P3-M1` 接入 `useReducedMotion()` 门控 `<animateMotion>` 粒子与运行态守卫，`UI-P5A` 仅专注 Lab 拖拽计算分离与性能。
10. **`providerQuota.ts` 归属 `Phase 35-M2` + 五联全量门禁**：严格区分 `account_quota` / `channel_cooldown` / `assistant_local` 三域，不在 `UI-P2` 抢建；每期门禁必跑 `gen_studio_locations.py --check` + `npm.cmd --prefix web run typecheck` + `npm.cmd --prefix web test` + `npm.cmd --prefix web run build -- --configLoader runner` + `python scripts/run_tests_parallel.py`。

---

## 三、第三轮交叉会审定稿：Phase 36「异构审核职责分离（`review_separation`）」

### 1. 触发门槛与统一命名
- 统一命名：`[policies].review_separation`、纯函数模块 `src/vibebaton/review_separation.py`、事件前缀 `review_separation_*`、错误码 `review_separation_unsatisfiable` / `REVIEW_SEPARATION_CONFLICT`（避免与 Phase 32 AC37「同型号独立复审」及多模型会审 `distinct_models` 混淆）。
- 激活门槛（**发车时冻结进快照**，运行中冷却不导致规则自动休眠）：扣除 `host_native`、未就绪渠道、未核实身份及当次运行费用锁（如 `subscription_only`）后，若 $|\mathcal{M}_{\text{review}}^{\text{run}}| \ge 2 \land |\mathcal{M}_{\text{exec}}^{\text{run}}| \ge 1$ 则激活，否则休眠不阻塞单模型用户。
- 排除人工签收 L0（`brainstorm_and_final_gate` / `human_gate_node`）；身份归一复用下沉至 `model_catalog.py` 的 `canonical_model_key()` 并传入当前运行目录。

### 2. 五项交叉分歧最终裁决
1. **`strict` 口径 —— 单向因果排斥 + 窄反向守卫 + 完整写入源**：
   - 逐任务微审 `review ∉ W(T)`、里程碑大审 `milestone_reviewer ∉ W(M)`（写入源补全：任务执行/备用/升档/专家接管、常规修复、**第 0 轮挂账修复**及**自动冲突解决器实际改码**）；
   - **窄反向守卫**：审过任务 `T` 当前候选的模型不得再接管/修复 `T`；审过 `M` 的模型不得担任 `M` 的修复席（双模型下修复席优先复用已在 `W(M)` 内的执行型号，防止耗尽唯一异构审核身份）；
   - 兼容 Phase 22 默认分工表（如 `backend_core.execute` 与 `backend_bulk.review` 同用 `gpt-6.2-sol`），无需整 M 跨任务并行占位锁；
   - `default` 模式仅要求每个里程碑的 `milestone_reviewer` ≠ 最近一次向该里程碑分支实际写入并集成代码的单一模型；`relaxed` 不限制。
2. **Lab 图校验契约 —— 显式开关 + 顶层 `review_separation` 对象**：
   - 保持 `graph_schema.validate_graph()`、`validate_all_presets()` 及 `localSimulator.ts` 零改动（守住 `tests/test_presets.py:48-55` 对全部 8 个内置预设 `errors == [] && warnings == []` 的硬断言）；
   - 仅当 `POST /api/graph/validate` 请求体显式传 `include_review_separation: true` 时，才在响应顶层附加 `review_separation` 结构化对象（守住 `tests/test_web_server.py:414-423` 精确相等断言）；
   - 逆向穿透 `gate_node / merge_node / router_node` 定位上游 `worker_node`，**保留 `escalate` 为前向专家写码路径**（不按名称一律剔除）；离线 `demo` 模式缺省显示「未评估」。
3. **`PUT /api/runs/{id}/node-models` 对调死锁与契约保护**：
   - 严格保持 `GET` 与 `PUT` 原成功响应体零改动（守住 `tests/test_node_models_api.py:117` 对 GET 顶层键集合的精确断言与 `:170` 对 `PUT == GET` 的断言〔审计更正〕）；
   - 同节点显式自审返回 `409 REVIEW_SEPARATION_CONFLICT`（零事件写入）；跨节点冲突允许分步落库，解开 `{A, B}` 对调死锁；
   - 新增只读 `POST /api/runs/{id}/node-models/preview`（带 `expected_workspace`），返回冲突详情、替代建议与禁用原因；
   - 硬拦点设在**计划就绪后首次派发前 + `plan_signoff` 放行 + 冷却唤醒 + 每次实际审核派发前**。
4. **历史兼容与运行中无解逃生舱**：
   - **4a 旧项目缺键**：新项目模板 `baton.example.toml` 显式写 `review_separation = "default"`；`PolicySettings.review_separation` 默认与旧项目缺键均按 `"relaxed"`（无冻结快照的历史运行恢复同样按 `"relaxed"`），Studio 发车确认区对旧项目弹一次性推荐开启 `"default"`（参照 Phase 31 首次阵容确认）。〔审计〕没有自带配置文件的项目会直接读包内模板（`config.py:751` 回落到 `baton.example.toml`），模板一写 `"default"`，这类老项目会静默开启并绕过一次性推荐。〔第六节第 5 条〕用户知情后选择按原方案实施。
   - **4b 人工显式单次豁免**：运行中遇到 429 宁等冷却恢复绝不切入同模备用；动态无解（如 2 模型 + `subscription_only` 下专家接管占满 `{A, B}`）走 `_ReviewerUnavailable` 转 `WAITING_HUMAN`（候选保留、`repairs_used` 不增、零通过），决策卡提供「改派合规审核模型 / 人工显式单次豁免 / 重做或中止」。单次豁免（`allow_same_model_once=True`）严守 **5 条铁律**：① 仅限人工显式点选（禁 `auto_approve_same_kind` 与策略自动放宽，不可被 `db.py:1920` 改策略自动豁免；〔审计更正〕改策略自动豁免与 `auto_approve_same_kind` 都只作用于 `db.py:39` 的 `_POLICY_DECISION_KINDS`，新决策种类不加入该集合即天然不受影响）；② 绑定 `(run, node, candidate_sha, round, purpose)`；③ 仍新开独立审核调用（绝不跳过审核）；④ 绝不突破 `subscription_only` 费用锁与授权范围；⑤ 写 `review_separation_waived` 审计并在签收页与战报标注。
5. **三里程碑拆分**：
   - **P36-M1**：`review_separation.py` 纯函数、`PolicySettings` 配置、推荐器协同（含 `workflow_recommend.py:816-818` `lean` 分支，保证推荐阵容自己通过预检）、发车预检、`PUT` / 只读 `/preview`、`/api/graph/validate` 显式顶层字段。
   - **P36-M2**：计划就绪后检查、`_run_review` / `_invoke_role` 候选排除谓词、窄反向守卫、`candidate_writer_recorded` 全写入源追踪、429 冷却等待、`WAITING_HUMAN` 与 5 锁单次豁免、事后不变式 `audit`。
   - **P36-M3**：蓝图发车确认区（`Segmented` 三档 + 老项目一次性推荐 + 一键收敛）、施工画布 `NodeModelEditor`（禁用原因与 `/preview` 警告）、Lab `useLabState` + `GraphEditor` 上游定位（带入蓝图重走预检）、双语与签收/战报豁免标注。

---

## 四、第四轮交叉会审定稿：精简瘦身与防膨胀规则

### 1. 目标重定（放弃“机械删 50% 代码行”）
- 实测基线（`main@8199a137` + 主工作区未提交改动）：后端生产 `60,560L`、前端生产 `85,249L`（生产总盘 `145,809L`），测试 `158,937L`；`vb-p32` 合入后预计再增 `~13.1kL` 生产与 `~23.5kL` 测试。**不减体验和功能前提下，纯零损失结构瘦身真实上限为 `3.5k–5.5k` 生产行（`2.5%–3.8%`）+ `2k–3k` 测试行**（即使加上轻度边角取舍也仅 `4%–6.5%`）。〔审计更正〕生产代码的结构性上限经独立核查成立；测试侧已核实可减约 2.2 万行（`tests/fixtures/human_interventions/p14_p17.json` 的 16,380 行可换成约 40 行合成夹具，覆盖与变异测试结果相同），估计可减 4.0 万–5.4 万行，见审计 3.6。
- 改为三项可验证的工程瘦身目标〔第六节第 1、2、3、10 条补充：体量按生产加测试计；防膨胀改为自动检查；不插瘦身期，瘦身拆进各期；各期生产加测试净增不超过 0〕：
  1. **首屏 JS 主包按需加载瘦身 `30%–50%`**：当前主包 `2.34 MB`（gzip `761 KB`），目标压至 **gzip `< 500 KB`**（`katex`、229 词库正文、`SettingsCentre`、`CommandPalette` 改为按需懒加载）；
  2. **重复维护点清零**：8 份内置预设单一来源（直引根 `presets/*.baton.json`）、`messages.ts` 手写接口改从 `en` 自动推导（内存实验证实保留函数签名约束后净减 **`~1,375L`**、零错误）、`Inbox/Briefing` 单次派生、助手与 Web 共享只读查询层；
  3. **每期严守 4 条防膨胀铁律**（见下文第 5 节）。

### 2. 按推荐拍板的低频/边角取舍
- **撤掉 `liquid-theme` 流体换肤与水声**（排入 **Step 0.5**）：保留 `attentionAlerts.ts` 独立双音提示音，音量存储键迁至 `lib/sound.ts`，主题切换走现有同步 `commitThemeSync`。〔第六节第 4 条〕撤销本条：保留流体换肤与水声。
- **晨报弹窗并入 `DecisionInbox`「离开期间」分区**（排入 **Step 1 `P33-M2`**）：保留离开游标、过夜统计与签收页复用的 `ApprovalActivity`，撤掉独立 `OvernightBriefingDialog`。
- **保留 Workflow Lab 主体与 `demo`/案例回放；砍掉 Lab 旧气泡导览 `tour/*` 与 `QuickStart`**（排入 **Step 6 前**）；可选的 **Step 11 `UI-P5A` 默认跳过**（实测百节点卡顿再启）。〔第六节第 4 条〕导览与 `QuickStart` 保留，不删；Step 11 默认跳过不变。
- **229 条术语库全留，正文改为懒加载**（守住 `glossary.test.ts` `>= 220` 词与 `related` 连通性）；**`CommandPalette` 去掉与 Settings 重复的 6 个偏好开关**（排入 **Step 7**）；**助手人设与 `OfflineGuide` 主体保留**。

### 3. 明确否决的旧方案踩坑项
- **禁删活体 `.bootstrap-runner` 种子运行器**（仅在 `.gitignore` 补 `.bootstrap-runner.previous-*/`）。〔审计更正〕这个 `.gitignore` 补丁可省：每个 `.bootstrap-runner.previous-*` 目录自带内容为 `*` 的 `.gitignore`。
- **否决 `Settings 6→5`**（坚守第 2 节 6 个 `SETTINGS_SECTIONS` 分区，仅修深链直达）。
- **保留 `getLatestLineageRun`、`offlineRfc.ts`、`POST /api/assistant/memory/delete`、`assistantStore` 工作区身份源与 `studio_locations.py`**。
- **禁直接删 `web_server.py:124-176` monkey-patch**（生产 `_get_runs` 仍依赖 4 参数避免 N+1 查询；须先给 `report.compute_run_telemetry` 补预加载行参数再拔除）。〔审计更正〕补丁实际在 `web_server.py:122-173`，还包含 `case_export.export_sanitized_case` 的旧调用形态兼容；4 参数调用（`:2650`、`:5585`）省掉的是同一请求里重读运行、里程碑、任务和全量事件。`_get_runs` 本身逐个运行查询（最多 20 个），拔除不会新增 N+1，但每个运行会多读一遍事件；`tests/test_panel_trace_api.py:664-675` 同时依赖两处旧调用形态，拔除时一起改。

### 4. 优先修复的 3+1 个顺手真 Bug
1. **`ExportCaseModal` 自身补引 CSS**（**Step 0.5**）：修复未进过懒加载 Lab 时在 Build 页冷启动导出案例弹窗无样式的问题。
2. **`App.tsx:870,876` 设置深链直达具体落点**（**Step 2**）：单价直达 `#/settings/data?dialog=pricing`，阵容直达 `?group=lineups`。
3. **`shortcut.ts:36` 确认态漏拦 `Ctrl+K`**（**Step 2**）：改为属性存在且非 `""`/`"false"` 一律拦截，并为 `DesktopSettings.tsx` 重启确认框补齐 `data-confirm-open="true"`（保留非模态 `GuidedDecisionDrawer` 豁免）。
4. **`BriefingRunBlock` 裸 `fetch` 改走 `client` + 消灭 5 秒双轮询**（**Step 1 `P33-M2`**）：补齐工作区过期响应防护，`Inbox` 与 `Briefing` 合并为单次快照派生。

### 5. 四条每期防膨胀铁律（写入后续所有 RFC 验收门禁）

> 〔第六节第 2、10 条〕四条铁律由代码量自动检查脚本执行：超出预算直接判不通过，不接受理由，放宽只能由用户修改预算数字；第 2 条「超标须写明理由」的出口作废，功能期预算为生产加测试净增不超过 0。

1. **替旧必删旧**：新组件/新共享函数接管后，同一里程碑必须删净旧实现与废弃测试，禁留兼容薄壳。
2. **单期净增预算**：`UI-P*` 期生产代码目标**净增 `<= 0`**；`Phase 33–36` 功能期立项必写净增预算，验收分列报告生产行数、测试行数与主包 gzip，超标须写明理由或当期同模块去重抵消。
3. **首屏包体积门禁**：`vite build` 主 chunk gzip 较上期涨超 **5%** 判失败；新增重库与大型浮层默认强制 `lazy()`。
4. **巨石禁涨令**：不新增超过 `1,500` 行的生产文件；`web_server.py` 与 `engine.py` 单期净增 **`<= 200` 行**，新策略一律独立纯函数模块。

---

## 五、整合执行顺序总表（Step 0 → Step 12，含 Step 0.5 速赢批）

> **完成情况（2026-12-22）**：Step 0–12 已全部合入 `main`，Step 11 按默认跳过。各步的规范见 [RFC 索引](../RFC_HISTORY.md)，施工记录见 [LOG-INDEX.md](../../LOG-INDEX.md)。

> **编号变更对照**：原计划 `Step 0–5` 保持不变；**Step 0 与 Step 1 之间新增轻量 `Step 0.5`（1 天纯前端速赢批）**；新增 **Step 6 = `Phase 36`（异构审核职责分离）**；原 `Step 6–11` 顺延为 **`Step 7–12`**。

| Step | 原编号 | 阶段 | 核心交付与零返工边界（含 4 处前序预留钩子与随期减法动作） |
| :---: | :---: | :--- | :--- |
| **0** | 0 | `S0 快照`（已完成 `e713f02f`）+ `Phase 32` 收尾 + `A-归档` | 等 `vb-p32` M7 收口并合入后（〔第六节第 16 条〕），在干净工作树合并助手重构（解 7 文件 14 处冲突）并修 `assistantStore.ts` 跨工作区额度串台与 `AssistantPanel.css:166`；同步入库 `docs/design/*` 定稿（〔审计更正〕已于 2026-12-19 提交到分支 `docs/design-baseline-20261219`，Step 0 合并该分支即可；合并前先移走主工作区里同名的未跟踪副本，否则 Git 会拒绝合并，内容相同也一样）；删主工作区 `test_assistant_chat_integration.py` 重复 63 行测试（〔审计〕其中 2 个测试方法各定义了两遍，前一份从未执行）与死函数 `infer_family`（〔审计更正〕它只在主工作区没人调用：`main` 与 Phase 32 仍在 `model_catalog.py:1577` 调用，主工作区把调用改成了 `_infer_dsh_model_family`；必须先合入主工作区改动、全仓确认无调用后再删）；`.gitignore` 补 `.bootstrap-runner.previous-*/`（可省，见第四节第 3 条）。 |
| **0.5** | **新增** | **纯前端轻量速赢批（不动后端路由；〔第六节第 12 条〕拆两批：第一批主包先到约 540KB，术语库改按需读取后第二批再冲 500KB）** | 修 `ExportCaseModal` 缺 CSS 真 Bug；删 `P0-1~3` 三个空壳（`ProjectDefaultsModal`、`PricingModal` 迁测试/CSS、`RecipeTransferModals`）与 Lab `export-case` 死分支；收窄 `guided/index.ts` 无消费者导出；8 份内置预设直引根 `presets/*.baton.json`（`-~500L`）；`messages.ts` 手写接口改从 `en` 自动推导并保留函数签名约束（`-~1,375L`，零错误；〔审计〕需用 `satisfies` 补回至少 18 处 `Record<联合类型>` 穷举约束）；首屏 `lazy()` 分包第一刀（`katex`、229 词库正文、`SettingsCentre`、`CommandPalette`；〔审计〕词库正文目前被 7 个模块同步读取，要先改成按需读取）；〔第六节第 4 条〕保留流体换肤与水声（原计划撤除，已取消）；记录四项基线（生产行数/主包 gzip/超 1,500 行文件数/全量回归耗时）。 |
| **1** | 1 | `Phase 33` Studio 助手第一批（M1–M5） | M1 失败通知后置 + Webhook 直达 + 安静时段（含 `MobileWorkbench` 深链就绪）；M2 `get_inbox_and_briefing` 四态分诊 + **合并 `Inbox/Briefing` 单次派生消灭 5 秒双轮询 + 晨报并入 `DecisionInbox` + 拔除 `BriefingRunBlock` 裸 `fetch`**；M3 消除 4 处页面事实偏差 + 跨 `tool_tier` 会话连续性 + 3 套只读配方 + **共享只读查询层收拢 `assistant_tools_run.py` 与 `web_server.py`** + **拔除 `App.tsx:349-373` DOM 爬虫**；M4 决策卡（`local_desktop` 必传、手机按决策 ID 记备注）；M5 定向重试卡。 |
| **2** | 2 | `UI-P0` 精简底座 + `UI-P1a` 深链协议（3 里程碑） | `--fs-badge: 0.75rem (12px)`、全局 `--warning/--error/--success`、`topLayerHost.ts`（修 `Toast` 遮挡）、`overlay.ts` LIFO 栈收编现有 `Escape`/焦点逻辑（〔审计更正〕自己处理 `Escape` 的生产文件有 16 个，不是 5 处；〔第六节第 6 条〕先列清单经用户确认再改）、`Popover / Menu / IconButton / Tooltip / Segmented`、**修 `App.tsx:870,876` 设置深链直达与 `shortcut.ts:36` + `DesktopSettings` 重启确认标记**、按工作台容器宽度判断（〔第六节第 9 条〕CSS 容器查询）、`testSupport/reactDom.ts` 收敛重复 DOM 辅助。 |
| **3** | 3 | `Phase 34` 统一模型库与供应商管理（M1–M3） | M1 修渠道上下文窗口覆盖 Bug（**预留①：将 `canonical_model_key` 下沉至 `model_catalog.py`**）；M2 用 `UI-P0` 基元一步建成终态 `providers` 卡片页（**顺手抽 `_edit_repo_toml_locked` 收敛 7 处 TOML 手术**）；M3 基于 `UI-P0` `Popover` 交付统一 `<ModelPicker />` 替换 9 处入口并**同步删净旧级联下拉框**（**预留②：支持传入选项禁用原因回调**）。 |
| **4** | 4 | `UI-P2` 蓝图发车面外壳定型（2 里程碑） | 新增 `guided/launchReadiness.ts`；首建 `ui/Sheet.tsx` 与 `ActionDock.tsx`，将 `GuidedLaunchBar` 外壳定型为底坞 + 发车确认容器 + 右侧 `380px Sheet`（**顺手将 `SceneModeOffer` 强弹窗改为发车区非模态内联推荐**；**预留③：确认容器预留一行策略位**，不提前建 `providerQuota.ts`）。 |
| **5** | 5 | `Phase 35` 多渠道备用、三域配额与费用锁（M1–M3） | M1 直接往 `UI-P2` 确认容器填入渠道备用与“仅用已确认套餐”锁（**预留④：派发与备用过滤收敛为接收通用 `candidate_predicate`**）；M2 首建三域隔离版 `lib/providerQuota.ts` 接入 `QuotaStatus / QuotaPopover / ProjectPricing`（宽表进 `Sheet`，**删净各处自算配额逻辑**）；M3 `<ModelPicker />` 排序建议。 |
| **6** | **新增** | **`Phase 36` 异构审核职责分离（M1–M3）** | 〔第六节第 4 条〕不再砍 Lab 导览与 `QuickStart`；直接消费 Step 3–5 四处预留钩子：M1 纯函数+配置+推荐器+预检+`/preview`+图显式字段；M2 引擎过滤+窄反向守卫+写入追踪+429 等待+5 锁豁免；M3 三端画布 UI+双语+战报标注。（**已完成 `196deb55`**） |
| **6.5** | **新增** | **自举引擎可靠性与分片审核收口窗口（M1–M2，不自举）** | 见第七节（2026-12-21 Opus 5.6 High + GPT-6.3 Astra XHigh 会审定案）：M1 修并发 `WAITING_HUMAN` 兄弟任务 `unregistered_task_checkout`（2a）、禁裸写 `milestone=PASSED` 并校验运行分支交付链（2b）、补 `round0_repair` 边界测试（4c）；M2 落 `ReviewParts` 分片首尾随机标记 `read_receipt` 协议恢复 Claude plan-mode/`agy` 异构分片审核、交付只读优先的 `scripts/clean_worktrees.py`、合并 `tests/fixtures/unattended/` 三份重复夹具与删 `before-migration.json`（净减 `≥ 800` 行）；合入后立刻 `promote-seed` 再发车 Step 7。 |
| **7** | 6 | `UI-P1b` 44px 顶栏外观与设置轻量收口（2 里程碑） | `HeaderBar` 44px 单行 + `OverflowMenu.tsx`；**`CommandPalette` 删掉与 Settings 重复的 6 个偏好开关及状态/测试传递**；设置中心「本机 / 项目」视觉组头与 `ScopeBadge.tsx` 图标化升级；33 份测试 `mount` 辅助收拢至 `testSupport/reactDom.ts`（净增预算：生产 `≤ 0`、合计 `≤ 0`、主包 `≤ 590 KB`）。 |
| **8** | 7 | `UI-P3` 施工监控页与共用画布（3 里程碑） | `BatonEdge` SMIL 止动与并发上限、四态视觉派生态；首建 `ui/InspectorPanel.tsx` 收编 `ContextDrawer / NodeDetailDrawer`（同步迁施工页+签收页两处调用、**退役 `GuidedDecisionModal.tsx:877-886` 死包装并去重横幅与 4 处重复 `cooldownProviderSet`**）；扩展 `BottomDock` 主行动与未读跟随；**并入 Phase 36 非阻塞 4a/4b**（`NodeModelEditor` 首开预拉 preview + 前端按原因码双语映射，`/node-models/preview` 强制对象型 `expected_workspace` 校验 `generation`）（净增预算：生产 `≤ 0`、合计 `≤ 0`、主包 `≤ 560 KB`）。 |
| **9** | 8 | `UI-P4` 终审签收页（2 里程碑） | 「判词 → 证据 → 变更」骨架、长报告进 `InspectorPanel / Sheet`、展示 Phase 36 豁免标注；合并战报与 Diff 文件操作重复代码；在 `signoffAnnotations.ts` 扩展未提交编辑恢复缓冲区并修 `MobileWorkbench` 延迟 Diff 串运行；**给 `report.compute_run_telemetry` 补预加载行参数后安全拔除 `web_server.py:134-188` 兼容补丁**（净增预算：生产 `≤ 0`、合计 `≤ 0`、主包 `≤ 510 KB`）。 |
| **10** | 9 | 外部项目试点 → 助手第二批 / 白名单扩权（按数据择优） | Takeover Brief 人工接手交接单、签收页选区建议批注草稿（直接写入 `signoffAnnotations.ts`）、项目约定按需配方与带入蓝图。 |
| **11** | 10 | `UI-P5A` Workflow Lab 布局与性能（**默认跳过**） | 仅在实测百节点画布卡顿后按需启用：三栏布局（展开门槛 `>= 992px`）+ 左下小地图浮岛 + 全 `lucide-react` 回放菜单 + 拖拽位置与结构计算分离。 |
| **12** | 11 | `UI-P5C` 契约安全收口与全矩阵桌面走查 | 一次性清理失去消费者的旧 CSS 与无引用 `messages.ts` 死键；执行五联全量门禁、主包 gzip 核验、明暗/中英/动效/多分辨率走查与经验库归档。 |

---

## 六、2026-12-19 用户逐条拍板（审计待定事项）

依据[风险审计](TRI_REVIEW_RISK_AUDIT_20261218.md)，用户于 2026-12-19 逐条拍板如下。与前文冲突处以本节为准。

| # | 事项 | 拍板结果 | 影响前文 |
|---|---|---|---|
| 1 | 体量口径 | 按生产代码加测试代码计（基线约 32.8 万行，减半目标约 16.4 万行）；文档不计入 | 四.1 |
| 2 | 防膨胀执行方式 | 改为自动检查：每期验收加脚本，生产与测试代码量、单文件长度、首屏包体积超出预算直接判不通过，不接受理由；放宽只能由用户修改预算数字 | 四.5 |
| 3 | 瘦身期 | 不暂停功能期，不单独插瘦身期或试点；瘦身拆进各期顺手做 | 四.1、五 |
| 4 | 功能取舍 | 只做合并去重：晨报弹窗并入 `DecisionInbox`，`CommandPalette` 去掉与设置重复的 6 个开关；保留流体换肤与水声、Lab 导览与 `QuickStart` | 四.2、五 Step 0.5 / 6 / 7 |
| 5 | Phase 36 | 按第三节原方案实施，含默认值安排；用户已知审计 F5–F8 指出的风险 | 三 |
| 6 | 浮层机制 | 先列出可叠加与须互斥的浮层清单，经用户确认后再改 `overlay.ts`；确认前保持现有「开一个关一个」 | 二.3、五 Step 2 |
| 7 | UI-P0 范围 | 按二.3 一次建齐 `Popover / Menu / IconButton / Tooltip / Segmented` | 二.3 |
| 8 | UI-P0 预算 | 同期用新组件替换各页面手写的弹出框、菜单、提示并删除旧代码，外观不变，净增不超过 0 | 二.3、四.5 |
| 9 | 宽度判断 | 改用 CSS 容器查询按工作台实际宽度判断，取代二.7 的公式；Lab 双栏 `>= 992px`、`<= 639px` 由 `MobileWorkbench` 接管不变 | 二.7、五 Step 2 |
| 10 | 功能期预算 | Phase 33–36 各期生产加测试净增不超过 0 | 四.5 |
| 11 | 主按钮 | 每屏最多 1 个，设置干净态可以为 0 | 二.6、二.8 |
| 12 | 速赢批 | 拆两批：第一批主包 gzip 先到约 540KB；术语库正文改为按需读取后，第二批再冲 500KB 以下 | 四.1、五 Step 0.5 |
| 13 | 自研件换库 | Markdown 渲染单独立项换成熟库并按需加载，突破「零新增 npm 依赖」，用户已同意（评估：现有解析加渲染压缩后约 10KB，成熟库约 45–60KB，代码约省 1,000–1,400 行）；二维码生成在 Python 后端，按核心零第三方依赖的承诺保留自研 | 执行计划第二节第 3 条 |
| 14 | 浏览器走查脚本 | `tests/browser` 的 p11–p15 合并为一个数据驱动脚本，约 1,200 行 | — |
| 15 | 新增颜色变量 | `--warning`、`--error`、`--success` 分别定义为 `var(--status-waiting)`、`var(--status-failed)`、`var(--status-passed)`；设计稿只引用了这三个名字，没有给色值 | 二.3 |
| 16 | Phase 32 合入前收口 | 合入 `main` 前先收口：`review_repair.py`、`cli_runner.py`、`evidence.py` 拆到每个文件 1,500 行以内；`engine.py` 只搬 Phase 32 新增的方法，净增上限 +1,000；测试不动，总量预算 +37,000（现状 +36,798）。收口交给其他会话施工，终审与合入交回 Phase 32 的宿主会话，见[收口交接](P32_CLOSEOUT_HANDOFF_20261219.md) | 五 Step 0 |

**按以上选择的体量预期**：各期净增不超过 0 只保证生产加测试总量不再变大。审计估算不删功能时可删的冗余约 4.6 万–6.6 万行，而 Phase 33–36 预计新增约 6 万–10 万行（推测，按 Phase 31、32 的增量外推），这些冗余基本会被用来抵消新功能，总量预计持平或略降，到不了一半。要让总量真正下降，需要把某些期的预算设为净减，或另行做模块精简重写试点（审计 3.7）。第 10 条提问时的选项说明写了「走完 12 步大约能降 15%–20%」，这个说法不准确，以本段为准。用户得知这一更正后，于 2026-12-19 确认保持第 10 条。

---

## 七、2026-12-21 后 Phase 36 双模型会审增补（Opus 5.6 High × GPT-6.3 Astra XHigh）

基线 `main@196deb55`（生产 `172,237`、测试 `217,846`、合计 `390,083` 行；首屏主包 gzip `595,759` 字节）。Step 4–6 连续三期功能交付后，双方就自举引擎隐患、分片审核异构断链、体量回正、Phase 36 遗留尾项与 112 个历史工作树清理完成联合只读会审，定案如下并直接融入第五节排期：

### 1. 在 Step 7 前插入短窗口 `Step 6.5`（不自举，合入后立即 `promote-seed`）

- **M1 · 自举引擎交付链修复（P0）**
  - **2a 并发 `WAITING_HUMAN` 兄弟任务恢复**：根因在 `engine.py:4135` 早于 `:4138` 封存候选调用 `_check_repair_control(settling=True)`，而 `engine_repair.py:412` 将 `WAITING_HUMAN` 视作暂停抛出 `RunLimitPause`。修复：在 `try_dispatch_task()` 停止新派发的同时，允许**自身无待决事项、已完成编辑且通过白名单检查**的兄弟任务先封存候选并停放恢复（复用 `engine.py:3776-3806` 与 `engine_review.py:636-643` 停放路径，扩展至普通 `WAITING_HUMAN` 与有/无审核两类任务），不放宽全局 `settling`，保留用户暂停、停止请求与真实 `unregistered_task_checkout` 拦截。
  - **2b 里程碑分支起点与交付链校验**（纠正初判：**严禁改从 `base_ref` 分叉**，否则会混入并行会话提交）：根因在 `db.py:4628` 允许裸写 `update_milestone(..., PASSED)` 绕过交付，且 `engine.py:2882` 仅看状态跳过导致运行分支停留在 `start_sha`。修复：v1 运行禁止 `update_milestone` 直接写 `PASSED`（统一走 `complete_milestone`）；创建下一里程碑前用 `git_ops.read_merge_facts()` 核验上一里程碑 `milestone_passed.result_sha` 为运行分支 `baton/runs/<id>` 祖先，偏离则停机保留现场并指引走 `return_handoff_run` 或另开运行。
  - **4c `round0_repair` 标签边界核验**：普通第 0 轮已在 `engine.py:4905-4914` 正确传 `round0_repair`；针对 `engine.py:4783-4787` 提前进入 scoped repair 路径补一条定向回归测试，若复现误标为 `repair` 则显式传递来源。
- **M2 · `ReviewParts` 异构审核协议 + 夹具瘦身 + 工作树盘点脚本**
  - **分片审核 `read_receipt` 协议（P1）**：解决审核模板禁 shell 与 `review_parts.py:111-114` 要求计算 SHA256 的协议自相矛盾。引擎为每个分片首尾行注入随机标记（仅存于分片文件，不进 manifest/提示词/日志），并在转义 `\n` 后插真实换行防超长单行截断；审核 JSON 顶层新增 `read_receipt` 数组按顺序回传标记，引擎比对顺序与完整性并保留磁盘 `verify()`；`local_lineup()` 改为检查改写后的只读命令（支持 Claude `--permission-mode plan` 与 `agy --mode plan --sandbox`）。须对 Claude 与 `agy` 各做一次 ≥3 片（工作目录外）真实调用验证；若 `agy` 实测无法读工作目录外文件则暂不放行 `agy`，Claude plan-mode 照常合入。
  - **测试基线去重（兑现净减）**：将 `tests/fixtures/unattended/{disabled,missing,fallback}.json`（三份各 858 行，仅差 2–4 个字段）合并为公共基线 + 差异补丁（保留逐字节还原校验，释放约 `1,650` 行）；清理已直读根目录 `presets/` 后冗余的 `before-migration.json`（约 `1,225` 行）及 `test_repair_review.py` / `test_repair_verdicts.py` 重复夹具。`Step 6.5` 目标总净变化 `≤ -800` 行。
  - **工作树安全盘点与清理脚本 `scripts/clean_worktrees.py`**：默认只读盘点，加 `--apply` 才执行；必须同时满足已登记附加工作树、未锁定、`git status` 干净、无活跃进程/48h 无改动、对应运行已终结且无执行锁/待决/恢复义务、无子工作树；删除前先写 `refs/vibebaton-archive/<日期>/<名称>` 保护游离提交，调用 `git_ops.remove_worktree(..., force=False)`（不传 `branch_name` 不删分支，自动先拆 junction 防止误删主仓 `web/node_modules`）；对 `VibeBaton-wt-p35` / `VibeBaton-wt-uip2` 等未登记空壳先拆联接再删空目录；41 个含未提交改动的工作树仅列清单由用户决定。

### 2. Phase 36 非阻塞 4a/4b 与 Step 7–12 强瘦身预算落地

- **取消终审动态加预算惯例**：自 `Step 6.5` 起每期 RFC 开工前列明删除清单与预计释放行数，UI 期（Step 7/8/9/12）验收统一执行 `--max-net-production 0 --max-net-total 0`；超预算直接打回，不跨期借余，不通过压行或削弱测试过关。
- **Phase 36 非阻塞 4a/4b 落入 Step 8（`UI-P3` M2）**：
  - `NodeModelEditor.tsx:249` 可编辑节点首次打开即预拉 `/node-models/preview`（复用请求序号防竞态），前端 `reviewSeparation.ts` 按原因码输出中英文禁用文案；
  - `web_server.py:7311-7315` 删除字符串 `expected_workspace` 自动补当前 `generation` 分支，统一按对象校验 `path + generation`，同步收紧 `client.ts:3196` 类型。
- **更新失效行号**：原决议 `GuidedDecisionModal.tsx:752-761` 已移至 `:877-886`，`web_server.py:122-173` 已移至 `:134-188`；`tests/browser` p11/p13/p14/p15 已部分收敛至 1,071 行，不再重复计入 1,200 行删除预算；首屏 `Glossary` / `SettingsCentre` / `CommandPalette` 懒加载已落地，Step 7–12 包体优化聚焦 `GlossaryDrawer`、`BottomDock`、`GuidedSignOffPanel`/`SignoffDiffViewer` 与同步辅助导入剥离（目标依次 `≤590 / ≤560 / ≤510 / <500 KB`）。
- **Markdown 换库**：保留为 Step 9 之后的独立小期（已获第六节第 13 条批准，预计净减生产 `~600` / 合计 `~1,000` 行）。

