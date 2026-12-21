# RFC 终版：Step 2 · `UI-P0` 精简底座 + `UI-P1a` 深链协议

> **状态**：已获用户拍板批准（经 Claude Fable 5.2 中 + GPT 6.3 Astra XHigh 双专家只读会审修订定稿）
> **基准提交**：`main@20447633`（已完成 Windows `review_parts.py` ACL 修复及 Phase 34a/b/c）
> **上游依据**：`docs/design/TRI_REVIEW_DECISIONS_20261218.md`、`docs/design/studio_redesign_ai_execution_plan.md`

---

## 一、背景与范围

### 1.1 目标
为后续 **Step 3（Phase 35：统一模型库与供应商管理 + `#06` 换型影响范围预览与服务端校验）** 一次性提供零返工的 UI 基元、Toast 顶层托管、浮层栈与统一 `Escape` 调度、设置深链修复与契约护栏，使 Phase 35 可直接消费 `Popover`、`Segmented`、`Menu`、`IconButton`、`Tooltip`。

### 1.2 明确不做（严守三方决议与会审边界）
- 不改动既有页面的视觉布局（仅 `--divider` 分隔线、焦点环统一与 `--fs-badge` `11px → 12px`）。
- 不清零 `:root` 的 `--status-*` 色板（保留 `tokensContract.test.ts` 30 变量、双主题与 WCAG 对比度门禁）；业务组件全面裸状态色扫描留给 `UI-P5C`。
- 不删除 `ScopeBadge.tsx`（留待 `UI-P1b` 升级）。
- 不清零原生 `<select>` / `<details>`（留待 Phase 35 `<ModelPicker />` 替换 9 处模型选择器）。
- 不提前建设：`Sheet.tsx`、`ActionDock.tsx`（归 `UI-P2`）、`InspectorPanel.tsx`（归 `UI-P3`）、`providerQuota.ts`、`SettingSelect`、`StatusMark`、`lib/uiPrefs.ts`、`lib/drafts.ts`。
- 不改动任何后端业务接口或数据库表结构（保留全量门禁回归验证）。
- **本期排除 `SignoffDiffViewer`**（主工作区存在其他会话未提交改动，留待其提交后再迁）。

---

## 二、核心交付与验收标准（AC01–AC10）

| 编号 | 模块 / 目标 | 核心要求与验收标准 |
| :--- | :--- | :--- |
| **AC01** | **Token 升级** | `web/src/index.css` 中 `--fs-badge` 由 `0.6875rem`（11px）改为 `0.75rem`（12px）；同步更新 `web/src/styles/tokensContract.test.ts` 第 287 行测试标题、第 292 行字面量断言与第 300 行最低字号断言（`11 → 12`）。在 `index.css` 新增 `--warning: var(--status-waiting)`、`--error: var(--status-failed)`、`--success: var(--status-passed)` 与 `--divider: color-mix(in srgb, var(--border) 60%, transparent)`。核对并处理 `AssistantRoot.css:4-6` 同名三变量（避免同名两色）；护栏将 `var(--warning)` 等同 `--status-waiting` 校验，避免绕过 `tokensContract.test.ts:621` 扫描。保留双主题色板与 WCAG 对比度检查。 |
| **AC02** | **`topLayerHost.ts`（Toast 置顶）** | 新建 `web/src/lib/topLayerHost.ts`，修复原生 `<dialog>::backdrop` 遮挡 `ToastHost` 的现存 Bug。因浏览器顶层按进入顺序叠放，若采用 Popover API（`popover="manual"` + `showPopover()`），必须在每次新 `<dialog>` 打开时重新置顶（hide/show），或沿用助手已验证的“挂入最顶层打开对话框”方案。必须覆盖：先弹 Toast 再开 `<dialog>`、嵌套 `<dialog>`、无 Popover API 环境回退及 `aria-live="polite"` 播报。**不抢焦点、不入 `Escape` 栈、不阻塞下层操作**。 |
| **AC03** | **`overlay.ts` 浮层栈与统一 `Escape`** | 1. 保留原有 5 个导出（`hasActiveOverlay`、`closeActiveOverlay`、`closeAllOverlays`、`openExclusiveOverlay`、`useExclusiveOverlay`）以及 `overlay.test.ts:6-27` 钉死的互斥、同 ID 更新、重复关闭幂等性；**删去多余的五态关闭状态机**。<br>2. 严格按第三节用户拍板清单实现互斥槽 + 可叠加子层栈；记录打开前触发器引用并在关闭时回焦（已卸载则回退区域容器）。<br>3. **严格保留既有助手契约**（`AssistantRoot.test.ts:1020-1043, 1093-1110, 1395-1411`）：在设置/对话框内打开助手时，第一次 `Escape` 先收起助手（含按展开逆序收起 `<details>`），第二次才关闭设置/对话框。<br>4. 统一 `Escape` 调度（避免 `document` 捕获、原生 `cancel` 与 React 事件重复触发），同一次 `Escape` 只产生一次关闭动作，保留 IME 组合态、长按与内部控件消费。<br>5. `Modal.tsx` 补监听原生 `close` 事件，防止连按 `Escape` 导致浏览器绕过 `preventDefault` 时栈态脱节；**拒绝关闭的浮层（如 `GuidedDecisionModal`、`SceneModeOffer` 保存中）必须留在栈内，不得先出栈再调回调**。<br>6. 路由关闭仅监听路径/页面切换，**禁止因 `locationLanding.ts:105-117` 落点后清除查询参数而误关刚打开的弹窗**。 |
| **AC04** | **五大 UI 基元** | 新建 `web/src/components/ui/{Popover,Menu,IconButton,Tooltip,Segmented}.tsx` 与共享 `ui.css`（由 `T2.2` 独占编写，避免并发冲突）：<br>- `IconButton`：复用 `Button size="icon"/"icon-sm"` 薄封装，**强制提供可访问名称**（`aria-label` 或等价文本）。<br>- `Segmented`：实现 `role="radiogroup"` / `role="radio"`、**四方向键（含上下键）切换**、禁用项跳过、单一 Tab 停靠点（roving tabindex）。<br>- `Menu`：**直接从 `AssistantToolbar.tsx:277-310` 抽取**，不重写，支持方向键、`Home`/`End`/`Escape`。<br>- `Popover`：接入 `overlay.ts` 子层栈与锚点定位/视口夹取。<br>- `Tooltip`：hover/focus 延迟显隐，`Escape` 瞬时关闭，不抢焦点。 |
| **AC05** | **精准替旧删旧（外观不变）** | 仅迁移下列明确点名消费者，禁止开放式全站乱改：<br>1. **`Popover`**：`DecisionInbox`、`InstallConfirmPopover`、`AssistantToolbar`（`ContextPopover` / `QuotaPopover`；**必须保留 `data-assistant-popup` 三处契约** `AssistantRoot.tsx:532`、`AssistantPanel.tsx:456`、`ComposerGhostInput.tsx:5` 及定位夹取）。<br>2. **`Segmented`**：迁移 `Preferences.tsx:64/69/74`、`OpenCodeApiSettings.tsx:545`（4 处 `role="group"` 的 `.settings-segmented`）、`AssistantSettings.tsx:736`、`ProjectDefaults.tsx:256`，删净失去消费者的旧 `.settings-segmented` 样式。<br>3. **明确排除**：`PersonaSettings.tsx:272`（头像选择）、`AssistantSettings.tsx:759`（CLI 列表）、`ApprovalPolicyPicker.tsx:58`（原生 radio）、**`SignoffDiffViewer`（本期跳过，避开主工作区未提交改动）**。<br>4. **`IconButton` / `Tooltip` / `Menu`**：仅替换对应点名调用点并清理孤儿 CSS；同步更新 `movedControlsInventory.test.ts:234-244, 366-371` 路径断言并保留全部行为断言（包括干净态 `0` 主按钮与 `Escape` 契约）。 |
| **AC06** | **`UI-P1a` 设置深链直达** | 扩展 `web/src/App.tsx:301-310` 的 `openSettings`，使 `:922` `onOpenPricing` 直达 `#/settings/data?dialog=pricing`、`:928` `onOpenSceneSettings` 直达 `#/settings/data?group=lineups`（注册表 `locations.gen.ts:250,286` 与 `DataSection.tsx:37` 已就绪）。保留返回历史；补齐非本机模式（`requires=("local",)`）回退与单测。 |
| **AC07** | **`Ctrl+K` 确认态拦截** | 修复 `web/src/components/palette/shortcut.ts:36`：属性 `data-confirm-open` 存在且 trim 后非 `""` 且非 `"false"` 一律拦截 `Ctrl+K`。为 `DesktopSettings.tsx:118` 与 `DiagnosisDefaults.tsx:165-166` 嵌套确认框补 `data-confirm-open="true"`。更新 `palette.test.ts:1014` 清单，补测 `retry_with_model`、动态 action 与 `hidden` 子树；保留非模态 `GuidedDecisionDrawer` 豁免。 |
| **AC08** | **容器查询顺延说明** | 本期**不提前铺设无消费者的 `< 900px` 容器查询规则**（避免 `container-type` 引入布局隔离改变后代 `position: fixed` 定位）。现状门槛为 `960px`（`index.css:358`、`LabHost.css:23`），目标门槛 `992px` 与 `< 900px` 容器查询统一留待 `UI-P2` / `UI-P3` 随消费者同步落地；本项仅确认现有 `960px` / `639px` `MobileWorkbench` 行为未被破坏。 |
| **AC09** | **契约护栏与测试 DOM 去重** | 扩展现有 `tokensContract.test.ts`（字号/裸色/别名）与 `i18n.test.ts`（中英键校验，不重复造轮子）。收敛并复用既有 `web/src/testSupport/reactDom.ts`（289 行），在 `T3.3` 串行删除重复测试 DOM 辅助（包括 `guidedLoop:124-176` 与 `workbenchReadiness:12-64` 完全相同的 53 行，`workbenchRoute:21-110`、`runOverviewCaseExport:11-89`、`GuidedBrainstormStep:505-571`、`InstallConfirmPopover:69-150`、`DecisionInbox:67` 等）。禁止删减有效断言或压行过关。 |
| **AC10** | **五联门禁 + 动态预算** | 必须全部通过：<br>- `python scripts/gen_studio_locations.py --check`<br>- `npm.cmd --prefix web run typecheck`<br>- `npm.cmd --prefix web test`<br>- `npm.cmd --prefix web run build -- --configLoader runner`<br>- `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`（每个里程碑审核节点在已登记门禁内跑一次；独立回归不能替代门禁签收）<br>- `python -B -X utf8 scripts/size_budget.py --base acbb6d14 --max-net-production 350 --max-net-total 2000 --max-bundle-gzip 597319` |

---

## 三、用户已拍板浮层清单（满足三方决议第六节第 6 条）

1. **互斥顶层浮层**（开一个关前一个，切页面/路径自动关闭）：
   - `SettingsCentre`（`settings/SettingsCentre.overlay.tsx`）
   - `GlossaryDrawer`（`guided/GlossaryDrawer.tsx`）
   - `PaletteLauncher`（非设置态）
   - `DecisionInbox`（`guided/DecisionInbox.tsx`）
   - 非嵌套 `Modal`（含 `ProjectPricing`、`RecoveryDialog`、`FailureDiagnosisDialog` 等）
   - `LabHost` 内部 `QuickStart` / 导入 / 导出弹窗（离开 Lab 清理活动层）
2. **可叠加子层**（压入 LIFO 子层栈顶，`Escape` 仅关最顶层并回焦触发器）：
   - 嵌套 `Modal`（如 `DesktopSettings` 重启确认、`DiagnosisDefaults` 嵌套确认）
   - 设置页内 `PaletteLauncher`（`exclusive=false`）
   - 对话框内的 `TermLensRoot` 术语卡（普通页面维持互斥；普通悬停提示不抢焦点）
   - `InstallConfirmPopover`（设置内作为子层，工作台内作为独立确认层，保留 `Ctrl+K` 拦截）
   - `AssistantToolbar` 的 `ContextPopover` / `QuotaPopover` / 模型与思考力度菜单
   - `MemoryDrawer`（从设置内助手打开时保留设置宿主）
3. **特殊保护 / 不入栈**：
   - **`AssistantRoot` 本体**：不随切路由自动关；**维持现状**：寄居对话框内时，第一次 `Escape` 先收助手（含按展开逆序收 `<details>`），第二次才关宿主对话框。
   - **`GuidedDecisionModal`**：强制决策，**禁止 `Escape` 或互斥替换绕过决策**（当前工作台非模态 Drawer 继续豁免）。
   - **`SceneModeOffer`**：已有浮层时不弹，保存中拒绝关闭（内联改造留 `UI-P2`）。
   - **`GuidedTourOverlay`**：非模态导览，遇原生对话框让位，关闭后可继续。
   - **`NodeDetailDrawer`**：独立时入栈，嵌入 `ContextDrawer` 时不入栈。
   - **`ToastHost`**：经 `topLayerHost.ts` 始终置顶，不抢焦点、不入 `Escape` 栈。
   - **内联按键消费（不入栈）**：`ComposerGhostInput`、`CommandPalette` 搜索框、签收批注编辑、`ContextDrawer` 原生 `<select>`（打开前只清浮层不清宿主）。
   - **`MobileWorkbench`**：保留移动独立入口与原生选择器，不引入桌面浮层机制。
4. **路由切换边界**：仅监听路径/页面切换；`locationLanding.ts:105-117` 成功落点后清除查询参数**不得**关闭刚打开的弹窗。

---

## 四、代码量预算（用户已拍板）

- **基准提交**：`20447633`
- **生产代码净增上限**：**`<= +350`**（`--max-net-production 350`，2026-12-21 用户拍板方案一）
- **生产 + 测试总计**：**`<= +2,000`**（`--max-net-total 2000`，2026-12-21 用户拍板方案一，保留全部有效单测）
  - 实际超出 `0` 的部分记录在验收报告中，由 **Phase 35** 预算评估时核对冲抵。
- **首屏主包 gzip 上限**：**`597,319` 字节**（`568,876 * 1.05`，`--max-bundle-gzip 597319`）
- **验收命令**：
  ```powershell
  python -B -X utf8 scripts/size_budget.py --base acbb6d14 --max-net-production 350 --max-net-total 2000 --max-bundle-gzip 597319
  ```

---

## 五、三里程碑拆分与模型编排（72.7% `OpenCode GO / DeepSeek-V4.1-Flash-Max`，严格「相接不同」）

> **规则说明**：
> - 并行无依赖的兄弟任务允许同族（吃满 `opencode_cli` 并发 4）；
> - **所有有前后依赖的连线（含跨里程碑边）以及 执行 → 微审 → 里程碑大审 严格异族**；
> - `ui.css` 由 `T2.2` 独占，`AssistantToolbar.tsx` 迁移隔离在 `T3.1b`，孤儿 CSS 与测试去重放在 `T3.3` 串行收尾。

| 里程碑 | 任务 ID | 并行/串行 | 任务内容与文件边界 | 角色 / 目标模型 |
| :--- | :--- | :--- | :--- | :--- |
| **M1** | T1.1 | 并行 | AC01 Token 升级（`index.css`、`AssistantRoot.css:4-6` 冲突核对、`tokensContract.test.ts:287,292,300`） | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M1** | T1.2 | 并行 | AC06 `UI-P1a` 深链直达（`App.tsx:301-310,922,928`、非本机回退、返回历史与单测） | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M1** | T1.3 | 并行 | AC07 `Ctrl+K` 拦截修复（`shortcut.ts:36`、`DesktopSettings.tsx:118`、`DiagnosisDefaults.tsx:165-166`、`palette.test.ts:1014`）+ AC08 现状确认 | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M1** | T1.4 | 并行 | AC09 静态护栏扩展（`tokensContract.test.ts`、`i18n.test.ts`，别名等同校验） | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M1 大审** | — | 汇合 | M1 门禁（含 `--milestone`）+ 审校 | `milestone_reviewer`（`claude_sub:fable@medium`） |
| **M2** | T2.1 | 串行 1 | AC02 `topLayerHost.ts` + AC03 `overlay.ts` 栈与统一 `Escape` + `Modal.tsx` `close` 兜底 | `critical_executor`（`codex_sub:gpt-6.3-astra@medium`） |
| **M2** | T2.2 | 串行 2 | AC04 五大 UI 基元 + 独占 `ui.css`（`Menu` 抽自 `AssistantToolbar:277-310`） |主力前端（`claude_sub:claude-opus-5-5@medium`） |
| **M2** | T2.3 | 串行 3 | 基元 + 浮层栈 + `topLayerHost` 独立行为/键盘/回焦/无障碍单测 | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M2 大审** | — | 汇合 | M2 门禁（含 `--milestone`）+ 审校 | `milestone_reviewer`（`claude_sub:fable@medium`） |
| **M3** | T3.1a | 并行 | AC05a `DecisionInbox` + `InstallConfirmPopover` 接入 `Popover` 并删旧 | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M3** | T3.1b | 并行 | AC05a `AssistantToolbar` 复杂弹层迁移（守住 3 处 `data-assistant-popup` 契约与定位夹取） | 主力前端（`agy_sub:gemini-4-neon@high`） |
| **M3** | T3.2 | 并行 | AC05b `Segmented` 替旧（`Preferences:64/69/74`、`OpenCodeApiSettings:545`、`AssistantSettings:736`、`ProjectDefaults:256`，排除 `PersonaSettings`/`ApprovalPolicyPicker`/`SignoffDiffViewer`） | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M3** | T3.3 | 串行收尾 | AC05c 点名 `IconButton`/`Tooltip`/`Menu` 与孤儿 CSS 清理 + AC09 测试 DOM 去重 + `movedControlsInventory.test.ts` 路径更新 | `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`） |
| **M3 大审** | — | 终审 | AC10 全量五联门禁（含 `--milestone` + `size_budget.py`）+ 终审签收 | `milestone_reviewer`（`claude_sub:fable@medium`） |

> **统计**：11 个执行任务中 **`bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`）占 8 个（72.7%）**。所有任务计划必须按上述 `role` 映射派发，严禁将 M2 `T2.1` 或 M3 `T3.1b` 误标为 `bulk_worker`。

---

## 六、回滚边界

- M1、M2、M3 各自独立里程碑提交，可在隔离工作树按里程碑精准 `git revert`；
- 本期不涉及任何后端状态或数据库表结构变更，回滚零数据风险。
