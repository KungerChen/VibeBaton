# VibeBaton Studio 全站重构完整分期落地方案

> **核心原则**：**易用 · 优雅 · 美观**
> **施工节奏**：衔接 Phase 31，本方案规划界面轨 UI-P0–UI-P5（原稿称 Phase 32–37 / P0–P5，已按三方会审决议改名；下文简称 P0–P5 均指 UI-P*），每期可独立转写为 `.baton/00_RFC.md`。
> **状态**：立项蓝本（待各期 RFC 细化）。**2026-12-19 起，范围以[三方会审决议](TRI_REVIEW_DECISIONS_20261218.md)为准**：期号对照、执行顺序与已取消条目见[执行计划](studio_redesign_ai_execution_plan.md)第〇节，各节开头的「〔决议〕」提示列出受影响的条目；原稿见提交 `6a4cd400`。

## 1. 顶部元信息

### 1.1 已定稿交互式原型

| 原型 | 链接 | 仓库内路径 |
|---|---|---|
| Studio 全站对比原型 | [studio_full_redesign_showcase.html](studio_full_redesign_showcase.html) | `docs/design/studio_full_redesign_showcase.html` |
| 助手基准对比原型 | [assistant_full_redesign_before_after.html](assistant_full_redesign_before_after.html) | `docs/design/assistant_full_redesign_before_after.html` |

### 1.2 命名约定

- **P0–P5** 专指本方案的施工阶段，正式期号为 UI-P0–UI-P5C（对照见执行计划第〇节）；`Phase 32–36` 专指功能主线，两者不得混用。
- **页1–页6** 指 `studio_opus_decisions.json` 的六个页面。终审文档里的 "P1–P6" 在本文一律改称页1–页6，避免与阶段混淆。
- **A1–A3** 指《助手重构方案书》内部的 Phase 1–3（后端遥测 / 前端重构 / 全量回归）。助手是独立轨道，不占用 UI-P* 编号；其中 A1、A2 已在主工作区实现并撤销重做立项（决议二.1）。

### 1.3 与《助手重构方案书》的协同与去重

助手方案保持独立立项，本方案不重复规定其内容。重叠部分按下表划定唯一归属。

| 重叠点 | 唯一归属 | 另一方的做法 |
|---|---|---|
| `web/src/lib/motion.ts` 的 OS `matchMedia` 监听 | 本方案 P0 | 助手 A2 直接消费。若 A2 先落地，P0 只补测试，不重写 |
| 全局 `Esc` 关闭优先级与浮层栈 | 本方案 P0（`web/src/lib/overlay.ts`、`focusTrap.ts`） | 助手四个浮层与 Ghost Text 注册进同一个栈，优先级为：菜单 / Popover → Ghost Text → Inspector / Sheet / 抽屉 → 助手面板 |
| 分供应商配额与冷却（后端） | 助手 A1（`opencode_api.py`、`web_opencode.py`、`db.py`） | 本方案只读取同一端点，不新增第二套接口 |
| 分供应商配额与冷却（前端状态） | 新建共享模块 `web/src/lib/providerQuota.ts`（P2 建立，或由 A2 先建） | `assistantStore.ts` 与 `guided/QuotaStatus.tsx` 都订阅它，禁止各自轮询。这是对助手方案 4.2 的一处修订，需在 A2 的 RFC 中登记 |
| 计价与费用口径（`pricing.py`、`cost_source`） | 助手 A1 | 运行监控、Lab 定价、设置计价沿用同名字段与格式化函数（`inspector/billingFormat.ts`） |
| 28px 幽灵图标、12px 护栏、`inert` 规则、reduced-motion | 本方案 P0（第 3 章） | 助手原型已符合，A2 实现时引用 P0 基元 |
| 面板宽度 | 各自负责 | 助手面板在工作台外侧（320–480px），Inspector 在工作台内侧（默认 380px）。Inspector 是否退化为底部 sheet 按**工作台容器宽度**判断，不按视口 |
| 文案 | 各自负责 | 助手继续用 `assistant/strings.ts`，主工作台用 `i18n/messages.ts`，不合并文件，但遵循同一术语表 |

> 〔决议二.1、二.3、二.7、二.10〕上表归属已调整：A1、A2 已实现并撤销重做立项；`providerQuota.ts` 归 Phase 35-M2，区分 `account_quota` / `channel_cooldown` / `assistant_local` 三域；Inspector 退化改用 CSS 容器查询按工作台实际宽度判断（决议第六节第 9 条）。以[执行计划](studio_redesign_ai_execution_plan.md) 4.2 为准。

**推荐时序**（已作废）：执行顺序按决议第五节 Step 0–12；A3 并入 UI-P5C。

### 1.4 前提与待核对项

本方案只依据文件清单与三份输入资料编写，没有读取源码内容。以下几点请在各期 RFC 起草时先核对：

1. `lib/overlay.ts`、`focusTrap.ts`、`locationLanding.ts`、`overlayLanding.ts` 的现有 API，决定是扩展还是包一层。
2. `index.css` 中 `--backdrop`、`--ring`、`--warning`、`--error`、`--success` 是否齐全。
3. 现有 `localStorage` 键名与 Hash 路由格式。
4. Guided 运行页是否复用 `CanvasWorkspace.tsx`（React Flow），这决定 P3 与 P5 的文件边界。
5. `tests/` 下 Python 测试文件的实际命名（本文命令里的通配模式按此修正）。
6. "新建"文件均放在清单中已存在的目录，文件名为建议名。

## 2. 全局架构与分期总览

### 2.1 分期总览表

| 期号 / P 阶段 | 名称与核心目标 | 覆盖页面 / 模块 | 前置依赖 | 规模 | 风险 | 自举并行可行性 |
|---|---|---|---|---|---|---|
| **UI-P0** | 设计系统底座与跨页契约：UI 基元、浮层栈、Token、动效、文案规则。不改页面布局 | `ui/*`、`lib/*`、`index.css`、`i18n/*` | Phase 31 | M | 低 | 可与助手 A1 并行。自身宜单工作树串行，因为它是所有后续期的公共依赖 |
| **UI-P1a / UI-P1b** | 全局外壳与导航：44px 顶栏、溢出菜单、命令面板、收件箱、术语表、全局 Toast、Guided / Lab 切换 | 页1；`HeaderBar`、`palette/*`、`term/*`、`App.tsx` | P0 | M | 中 | 需先于 P2–P5 合入，因为它独占 `App.tsx` 与 `HeaderBar`。可与助手 A2 并行 |
| **UI-P2** | 蓝图立项页：微徽章 + popover、52px 动作坞、渐进披露、RFC sheet、设置深链 | 页2；`blueprint/*`、`guided/` 立项相关、`inspector/wizard/*` | P0、P1 | M | 中 | 可与 P3 并行，文件基本不相交，共享点只有 `GuidedWorkbench.tsx` 与 `messages.ts` |
| **UI-P3** | 运行监控页：统一 Inspector、日志坞与动作坞合一、实时数据呈现规范 | 页3；`guided/` 运行相关 | P0、P1 | L | 高 | 可与 P2 并行。P4 必须等它合入 |
| **UI-P4** | 终审签收页：「结论 → 证据 → 变更」骨架、状态机 primary、批注草稿、破坏性模态 | 页4；`guided/` 签收相关、`signoff_diff.py` | P3 | L | 高 | 串行于 P3 之后。可与 P5 的设置轨并行 |
| **UI-P5A / UI-P5C**（5B 并入 UI-P1b） | Workflow Lab 与设置中心，以及全站清零收口（`--status-*`、`Badge` 变体、`ScopeBadge`、原生 `<select>`） | 页5、页6；`lab/*`、画布、`settings/*`、`transfer/*` | P0、P1。清零收口需 P2–P4 全部合入 | L | 高（Lab）/ 中（设置） | 拆成 5A（Lab）与 5B（设置）两棵工作树并行，最后做 5C 清零与全量回归 |

> 〔决议〕上表的前置依赖与并行关系作废，按决议第五节 Step 0–12 推进；P5 的全站清零范围已收窄，保留 `--status-*`、`ScopeBadge` 与原生 `<select>` / `<details>`（决议二.4、二.5）。

### 2.2 依赖关系

原稿的依赖图已作废，执行顺序按决议第五节 Step 0–12（原图见提交 `6a4cd400`）。

### 2.3 全程硬约束

- **零新增 npm 依赖**。`web/node_modules` 是只读联接，所有基元（Popover、Sheet、Menu 等）手写。确需新依赖时单独立项，在主工作区处理。
- **每期一棵独立工作树、一个分支、一次合并提交**，回滚即 revert 该合并提交。
- **`messages.ts` 只追加**。各期在自己的命名空间块内新增键，不重排、不删除旧键，旧键统一在 P5C 清理。
- **后端字段只增不改**。新字段一律可选，前端对缺失字段有降级显示。

## 3. 设计系统底座与跨页契约（P0 规范正文）

本章是所有后续期的验收基线，P0 负责把它落成代码。

> 〔决议二.3–二.8〕本章中的 `StatusMark`、`SettingSelect`、`uiPrefs`、`drafts.ts` 已取消；`:root` `--status-*` 色板保留；浮层偏移只用 4px / 8px，不用 `backdrop-filter: blur`；施工页不用无限循环呼吸点；Inspector 退化按工作台容器宽度判断（CSS 容器查询，决议第六节第 9 条）；每屏最多 1 个主按钮，设置干净态可以为 0（第 11 条）；新颜色变量为 `--status-*` 的别名（第 15 条）。与此冲突的内容作废。

### 3.1 尺寸与几何基线

| 元素 | 规范 |
|---|---|
| 页面顶栏 | 44px、单行不换行。右侧只放 28px 无框图标按钮，空间不足收进 `⋯` 溢出菜单 |
| 底坞 | 52px sticky，顶部 1px 分隔线，不用卡片底色。左侧 24px 摘要胶囊，中部 24px 幽灵 tabs（计数 > 0 才显示），右侧最多一个 ghost 次级 + 唯一 28px primary（带快捷键） |
| Inspector | 工作台内右侧非模态推挤面板，默认 380px，可拖拽 320–480px，双击复位并记忆。统一 44px 头：标题 + 微徽章 + 24px `← ▭ ✕` 按钮。内容无框分节，同一时间只显示一个。**工作台容器宽度 < 900px 时退化为带遮罩的底部 sheet** |
| Sheet / 抽屉 | 右侧 380px、44px 头，侧滑进场（不用下拉菜单的进场方向） |
| 浮层卡 | `rounded-xl`（12px）、1px `--border`、`shadow-lg`。锚定偏移只用 4px / 8px 并对齐触发器（原稿 6px 已按决议二.8 作废） |
| 按钮与圆角 | 顶栏与对话框动作 28px，行内操作 24px（悬停或 `focus-within` 显现，`pointer: coarse` 常显）。按钮与行一律 `rounded-lg`（8px），kbd 4px |
| 微徽章 | 24px，状态统一为「20px 图标 + 短词 + 语义色」。计数为 0 不渲染，一律 `tabular-nums` |
| 段头 | 32px sticky（标题 + 计数 + 24px 折叠） |
| 正文与列表 | 去框、去卡片底色，层次只靠留白、字重和分隔线 |
| 分段条 | `Segmented` 28px 外框、内部 24px 项，语义为 `radiogroup` / `radio` |
| 空态 | 20px 图标 + 一行标题，可选一行说明与一个动作 |

**对终审遗留项的裁定**：

- **分隔线**：采纳规范值。P0 新增唯一语义变量 `--divider`（`--border` 的 60% 混合），各页只引用它，不直接写 `--border/60`。原型保持现状，以真实代码为准。
- **Toast 容器**：P1 提升到 `App.tsx` 一级，全站可用。
- **原型未演示的四项**（页3 状态徽章 popover、页6 即时项 ✓ 反馈、Inspector 窄屏退化、`pulse-ring` 落点）：以本章文字为准，在真实 Studio 内验收。

### 3.2 浮层 / Popover / Drawer 统一机制

1. **单一浮层栈**。所有浮层通过 `lib/overlay.ts` 注册，统一走 top-layer，禁止局部 z-index 补丁。
2. **关闭规则**
   - `Esc` 只关闭栈顶一层。
   - 外部 `pointerdown` 关闭非模态浮层，点击自身触发器是切换，不会"先关再开"。
   - 路由或页面切换时收起全部浮层。
   - "记忆型视图开关"（如小地图）不参与自动关闭。
3. **焦点**
   - 关闭态浮层、折叠区、隐藏导航一律设 `inert`。
   - 模态用 `focusTrap.ts` 圈定焦点。
   - 关闭后焦点回到触发元素。触发元素已卸载时，回退到所在区域的标题或容器。
4. **ARIA 契约**

   | 场景 | 属性 |
   |---|---|
   | 开关类按钮 | `aria-pressed`。选中样式只由该属性驱动，不写死在 class |
   | 打开浮层的触发器 | `aria-expanded` + `aria-haspopup` + `aria-controls` |
   | 不可用但需解释 | `aria-disabled="true"` + 原因 popover。禁止用 `disabled` 或单纯 `opacity` |
   | 进行中 | `aria-busy`，相关区域 `inert` |
   | Switch | `role="switch"` + `aria-checked` |
   | 图标按钮 | 必须有 `aria-label`，`title` 不算 |

5. **模态边界**。带遮罩（`--backdrop`，不用 `backdrop-filter: blur`〔决议二.8〕）的模态只用于破坏性确认（停止、回滚、丢弃、拒绝、覆盖未保存内容）以及命令面板、发车确认、过夜简报这类居中对话框。其余输入走 Inspector 或 sheet，禁止模态叠模态。
6. **动效**。进场 160ms、退场 120ms，统一 `cubic-bezier(0.22,1,0.36,1)`。reduced-motion 下只保留 ≤ 80ms 淡入淡出。

### 3.3 Token、字号、动效与文案

- **颜色**：只用语义 CSS 变量，暗 / 亮主题自适应。禁止 `:root` 颜色覆写与硬编码色值，diff 等着色用语义变量的 `color-mix`。`--status-*` 自 P0 起禁止新增，P5C 清零。
- **字号**：最低 12px。SVG 文本不得因等比缩放低于 12px，画布用固定尺寸加滚动，不用 `w-full` 缩放。
- **焦点指示**：禁止裸 `focus:outline-none`，必须有等价的 `--ring` 或边框替代。
- **动效**：`prefers-reduced-motion: reduce` 全覆盖。所有循环动画（流光、呼吸点、`animateMotion`、pulse）必须有静态分支，且只在"进行中"状态运行。JS 侧统一经 `lib/motion.ts` 判断。
- **落点高亮**：2px `--ring` 双脉冲，reduced-motion 下为静态描边。
- **跨页落点**：统一调用受控的 `open(section, group?)`，禁止 DOM 模拟点击。
- **文案**
  - 组件内禁止硬编码文案、标点与括号拼接，全部走 `MESSAGES` 键或格式化函数。
  - 中英双语同步新增，缺一即构建期测试失败。
  - 术语透镜（`term/*`）是术语解释的唯一入口。新术语先进 `term/termContent.ts`，再在 `messages.ts` 引用。
  - 既有的独立文案源（`assistant/strings.ts`、`inspector/wizard/messages.ts`、`guided/engineeringText.ts`、`playbackLabels.ts`）不合并，但遵循同一规则。
- **编辑型表面的双轨保存**：即时项乐观写入，用 12px ✓ 加 `aria-live` 反馈。草稿项按对象 ID 保留，由 52px 脏底坞统一提交（「N 项未保存」/ 放弃 / 保存 · N `⌘S`）。只有存在草稿时，离开才弹确认。

## 4. 逐期详细落地规格

每期通用的交付与验证约定（下文各期不再重复）：

- 在独立工作树与独立分支施工，`web/node_modules` 使用只读联接。
- 前端构建在 `web/` 下执行 `npm.cmd run build -- --configLoader runner`。
- 前端单测执行 `npx vitest run`（或仓库既有的测试脚本）。同目录既有 `*.test.ts(x)` 同步更新，新模块配套新增同名测试。
- Python 回归执行 `python scripts/run_tests_parallel.py`，可按模式缩小范围。
- 每期合入前在真实 Studio 桌面端走查暗 / 亮主题、中 / 英文、reduced-motion 开 / 关。

### 4.1 UI-P0 — 设计系统底座

> 〔决议一.2、二.3、二.4、二.7〕本期只交付 `--fs-badge: 0.75rem`、全局 `--warning/--error/--success`、`lib/topLayerHost.ts`、升级版 `lib/overlay.ts`（保留原 5 个导出）以及 `Popover / Menu / IconButton / Tooltip / Segmented`；`Sheet`、`InspectorPanel` 随首个消费页面落地；`SettingSelect`、`StatusMark`、`uiPrefs` 双写迁移、独立 `drafts.ts` 取消；保留 `:root` `--status-*` 色板。按决议第六节第 7、8 条一次建齐基元，同期替换各页面手写实现，净增不超过 0；改浮层机制前先列清单经用户确认（第 6 条）。下文与此冲突的内容作废。

**目标与业务价值**
把第 3 章落成可复用的基元和可自动检查的护栏，让后续五期只做"组装"，不再各自发明浮层、底坞和徽章。本期用户几乎无感知，只有分隔线变浅与焦点环统一。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/index.css`（补齐语义变量、`--divider`、reduced-motion 全局规则） |
| 修改 | `web/src/components/ui/ui.css`、`button.tsx`、`badge.tsx`（标记旧变体为弃用，暂不删除）、`switch.tsx`（关闭态滑块对比度、`role="switch"`）、`Modal.tsx`（接入浮层栈与遮罩）、`Toast.tsx`（关闭按钮 `aria-label`，为 P1 提升做准备） |
| 修改 | `web/src/lib/overlay.ts`、`focusTrap.ts`、`motion.ts`、`locationLanding.ts`、`overlayLanding.ts`（统一 `open(section, group?)` 入口） |
| 修改 | `web/src/components/SplitHandle.tsx`、`splitPane.ts`（双击复位、宽度记忆、键盘步进） |
| 修改 | `web/src/i18n/messages.ts`（新增 `ui.*` 公共键）、`web/src/i18n/index.tsx`（格式化函数入口） |
| 新建 | `web/src/components/ui/`：`IconButton.tsx`、`Tooltip.tsx`、`Popover.tsx`、`Menu.tsx`、`Sheet.tsx`、`InspectorPanel.tsx`、`ActionDock.tsx`、`StatusMark.tsx`、`Segmented.tsx`、`SettingSelect.tsx`、`EmptyState.tsx`、`SectionHeader.tsx` |
| 新建 | `web/src/lib/uiPrefs.ts`（带版本号的 `localStorage` 读写与迁移）、`web/src/lib/drafts.ts`（按对象 ID 的草稿存储与脏计数） |

说明：`web/src/lib/locations.gen.ts` 是生成文件，不手改。若落点清单要变，从其生成源（应为 `src/vibebaton/studio_locations.py`，待核对）修改后重新生成。

**核心改造项与交互边界**

- 浮层栈状态机：`closed → opening → open → closing → closed`。`closing` 期间即设 `inert`。每个条目记录触发器引用与"是否模态""是否参与自动关闭"。
- `InspectorPanel` 只负责几何与头部，内容由各页传入。它通过容器宽度监听在推挤面板与底部 sheet 之间切换，切换时保留打开状态与滚动位置。
- `ActionDock` 只负责三段布局与"唯一 primary"约束（开发模式下传入多个 primary 时告警）。
- `StatusMark` 只接受 `neutral / warning / error / success` 四种语义。
- 护栏测试（Vitest，静态扫描 `web/src`）：
  - 禁止新增硬编码色值。
  - 禁止小于 12px 的字号。
  - 禁止新增 `--status-`。
  - `messages.ts` 中英键集合一致。

**渐进交付与向后兼容**

- 只新增基元，不替换页面里的用法，旧组件照常工作。
- `uiPrefs.ts` 迁移策略：新键用新名字写入，首次读取时从旧键拷贝，旧键保留不删。这样任何一期回滚都不丢用户状态，旧键在 P5C 统一清理。
- 全局唯一可见变化是 `--divider`，改一个变量即可回退。

**验收标准与命令**

1. 每个基元都有单测，覆盖 Esc 关栈顶、外部点击、触发器切换、焦点回退、`inert`、reduced-motion 分支。
2. 护栏测试通过，现存违规项以白名单形式列出并标注归属期，白名单只减不增。
3. 既有 Vitest 与 Python 回归零失败，页面截图除分隔线外无差异。

```powershell
cd web
npx vitest run src/components/ui src/lib src/i18n
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py
```

### 4.2 UI-P1a / UI-P1b — 全局外壳与导航（页1）

> 〔决议五 Step 2、Step 7〕拆为 UI-P1a（深链协议，Step 2）与 UI-P1b（44px 顶栏与设置轻量收口，Step 7）；`drafts.ts` 草稿检查取消。按决议第六节第 4 条：晨报弹窗并入 `DecisionInbox`、命令面板去掉 6 个重复开关照做；`tour/*` 与 `QuickStart` 保留。

**目标与业务价值**
用户在任何页面都能用同一套方式找到命令、决策、术语和设置。顶栏从多排文字按钮收敛为一行图标，窄窗口下功能不丢失。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/App.tsx`、`web/src/App.css`（全局 Toast 宿主、浮层根、Inspector 与助手面板的布局关系） |
| 修改 | `web/src/components/HeaderBar.tsx`、`HeaderBar.css` |
| 修改 | `web/src/components/palette/CommandPalette.tsx`、`CommandPalette.css`、`registry.ts`、`matcher.ts`、`shortcut.ts` |
| 修改 | `web/src/components/guided/`：`DecisionInbox.tsx/.css`、`GlossaryDrawer.tsx/.css`、`OvernightBriefingDialog.tsx/.css`、`MobileWorkbench.tsx/.css` |
| 修改 | `web/src/components/term/`：`TermLensRoot.tsx`、`TermHost.tsx`、`termStore.ts`、`Term.css` |
| 修改 | `web/src/components/tour/GuidedTourOverlay.tsx/.css`、`tourSteps.ts`（引导锚点随顶栏结构更新） |
| 修改 | `web/src/components/lab/LabHost.tsx`（仅模式切换入口）、`web/src/lib/hashRoute.ts`、`workspaceEvents.ts` |
| 修改 | `web/src/i18n/messages.ts`（`shell.*`） |
| 新建 | `web/src/components/ui/OverflowMenu.tsx` |

**核心改造项与交互边界**

- **顶栏**：左侧品牌、模式胶囊（24px）与面包屑。右侧为 28px 图标：收件箱、命令面板、术语透镜（`aria-pressed`）、术语表、实验室入口。容器变窄时按优先级逐个收进 `⋯` 菜单，菜单内功能与原按钮等价。
- **顶栏浮层互斥**：状态为 `none | inbox | palette | glossary | briefing | overflow` 之一。命令面板与过夜简报带遮罩，其余为锚定 popover 或侧滑抽屉。
- **收件箱**：角标数字、列表行数与"N 条新"来自同一数据源。归档后同步递减，清空后显示空态。
- **命令面板**：居中方式不得与开合动画的 `transform` 冲突。匹配逐条指令进行，不做跨指令拼接匹配。
- **Guided / Lab 切换**：模式以 Hash 路由为唯一事实来源。切换前检查草稿，存在草稿时走破坏性确认。切换后收起全部浮层，Inspector 的打开状态按模式分别记忆。
- **Toast**：宿主在 `App.tsx`，所有页面可推送。全局错误用 Toast，局部错误就近内联。

**渐进交付与向后兼容**

- 既有 Hash 路由全部保留可用。若需新增路由段，旧格式经 `hashRoute.ts` 重定向到新格式，并加测试锁定。
- 快捷键不变，只新增不改。
- `GuidedTourOverlay` 的锚点改为稳定的 `data-*` 标识，避免随结构再次失效。
- 旧顶栏样式保留到 P2 开工时再删，回滚 P1 只需 revert 一次合并。

**验收标准与命令**

1. 打开收件箱后按 Esc 能关闭，焦点回到收件箱按钮。
2. 窄容器下通过 `⋯` 可到达术语透镜、术语表、实验室。
3. 连续归档到空，角标消失并出现空态。
4. 打开任一浮层后切换页面或模式，浮层已收起。
5. 旧书签 Hash 直达正确页面。
6. 任意页面可弹出 Toast。

```powershell
cd web
npx vitest run src/components/palette src/components/term src/components/guided src/lib
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py
```

### 4.3 UI-P2 — 蓝图立项页（页2）

> 〔决议二.10、五 Step 4〕`providerQuota.ts` 不在本期建，归 Phase 35-M2；本期首建 `Sheet`、`ActionDock` 与 `guided/launchReadiness.ts`，`SceneModeOffer` 强弹窗改为发车区内联推荐，确认容器预留一行策略位。

**目标与业务价值**
用户一眼看清"能不能发车、差什么"。主行动永远在同一位置，长内容不再把窄栏撑乱。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/components/blueprint/BlueprintSetupLanding.tsx` |
| 修改 | `web/src/components/guided/`：`GuidedBrainstormStep.tsx/.css`、`GuidedSetupStep.tsx/.css`、`GuidedLaunchBar.tsx/.css`、`ReadinessCapsule.tsx/.css`、`WorkflowSwitchPill.tsx/.css`、`SceneModeOffer.tsx/.css`、`CliSummaryBar.tsx/.css`、`L0ModelSwitcher.tsx/.css`、`InstallConfirmPopover.tsx/.css`、`QuotaStatus.tsx`、`ProjectDefaultsModal.tsx`、`ContextDrawer.tsx/.css`、`guidedErrors.ts`、`useGuidedSession.ts` |
| 修改 | `web/src/components/inspector/wizard/RfcStep.tsx`、`RfcStep.css`、`messages.ts`、`web/src/components/inspector/launchWizard.ts` |
| 修改 | `web/src/components/nodes/readiness.ts`（就绪项计数的唯一来源） |
| 修改 | `web/src/i18n/messages.ts`（`blueprint.*`） |
| 新建 | `web/src/lib/providerQuota.ts`（共享配额与冷却状态，见 1.3） |
| 后端（仅当现有载荷缺字段时） | `src/vibebaton/guided_session.py`、`web_server.py`：就绪检查返回结构化的"项 + 级别 + 原因"，不返回拼好的句子 |

**核心改造项与状态机**

- **就绪状态对照表**（顶栏徽章与底坞摘要必须引用同一个计数）：

  | 状态 | 顶栏微徽章 | 底坞左侧摘要 | 次级 | primary |
  |---|---|---|---|---|
  | 就绪 | 中性灰点，不显示配额冷却 | 就绪摘要 | — | 发车（可用） |
  | 部分就绪 | `--warning` · N 项待处理 | 同一个 N | 查看待处理 | 发车（可用，确认框内列出风险） |
  | 阻塞 | `--error` | 查看阻塞原因 | — | 发车（`aria-disabled` + 原因 popover） |
  | 配额冷却 | `--error` 时钟 + 倒计时 | 同上 | 切换模型 | 同阻塞 |

- **渐进披露**
  - 已完成步骤折叠为单行摘要。
  - RFC 预览、工作区与工具配置进右侧 380px sheet。
  - 规模建议条收起时不得残留占位，且内部控件不可被 Tab 到。
- **发车确认**走带遮罩的对话框，不在原地展开。
- **"前往设置"**调用 `open(section, group)`，落点为 `--ring` 双脉冲。本期对接的是现有设置中心，P5B 改版后接口不变。
- **配额**：`QuotaStatus.tsx` 改为订阅 `providerQuota.ts`。冷却截止时间按供应商隔离，倒计时归零后自动恢复。

**渐进交付与向后兼容**

- `useGuidedSession.ts` 的对外返回结构只增不改。
- 输入草稿的 `localStorage` 键经 `uiPrefs.ts` 迁移，保留旧键。
- 后端结构化字段是新增的可选字段。字段缺失时，前端回退到现有文案。
- `ProjectDefaultsModal.tsx` 本期只改样式与浮层接入，表单迁往 Inspector 留给 P5B。

**验收标准与命令**

1. 就绪态不出现红色冷却徽章，顶栏与底坞的待处理数量在任何状态下一致。
2. 打开发车确认后切到运行页再切回，对话框已收起。
3. 折叠规模建议条后，底坞上方无残留空隙。
4. 阻塞态点击 primary，弹出原因 popover 而不是无响应。
5. 输入框有可见的焦点指示。

```powershell
cd web
npx vitest run src/components/guided src/components/blueprint src/components/inspector src/components/nodes src/lib
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py test_guided* test_brainstorm* test_rfc* test_opencode*
```

### 4.4 UI-P3 — 运行监控页（页3）

> 〔决议二.8、二.9、五 Step 8〕`BatonEdge` 粒子止动与并发上限在本期 M1 完成；施工页不用无限循环呼吸点；本期首建 `InspectorPanel`，收编 `ContextDrawer` / `NodeDetailDrawer`。

**目标与业务价值**
运行中的一切对象（节点、交接、门禁）用同一个 Inspector 查看，日志与主行动合成一条底坞。失败和暂停不再用横幅打断，用户始终知道下一步按哪个键。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/components/guided/`：`GuidedWorkbench.tsx/.css`、`BottomDock.tsx/.css`、`RelaySwimlanes.tsx/.css`、`NodeDetailDrawer.tsx/.css`、`HandoffCard.tsx/.css`、`GateActivity.tsx/.css`、`LiveCallOutput.tsx/.css`、`NodeModelEditor.tsx/.css`、`BriefingRunBlock.tsx`、`typewriterStore.ts` |
| 修改 | `web/src/components/guided/`：`GuidedFailedBanner.tsx/.css`、`FailureDiagnosis.css`、`failureDiagnosis.ts`、`FailureDiagnosisDialog.tsx`、`FailureDiagnosisSummary.tsx`、`FailureRecoverySection.tsx`（横幅改为顶栏徽章 + popover，诊断内容进 Inspector 节） |
| 修改 | `web/src/i18n/liveEvents.ts`、`runLimits.ts`、`blockedScope.ts`、`messages.ts`（`run.*`） |
| 修改 | `web/src/lib/runLinkReload.ts` |
| 后端（可选字段） | `src/vibebaton/live_output.py`、`web_server.py`、`web_diagnosis.py`：运行事件增补耗时与费用字段，命名与助手 A1 的 `cost_source` 等保持一致 |

若核对发现 Guided 运行页复用了 `CanvasWorkspace.tsx`，本期只让它消费 Token，不改节点与连线，画布改造统一归 P5A。

**核心改造项与状态机**

- **运行状态对照表**

  | 状态 | 顶栏徽章 | 连线动效 | 次级 | primary |
  |---|---|---|---|---|
  | 执行中 | 中性呼吸点 | 流动 | 停止…（破坏性确认） | 进入签收（`aria-disabled` + 原因） |
  | 已暂停 | `--warning` + popover | 静止 | 停止… | 继续 |
  | 失败 | `--error` + popover（含诊断入口） | 静止并变为 `--error` | 查看诊断 | 重试 |
  | 完成 | 中性 | 静止 | — | 进入签收 |

- **Inspector**
  - 节点、交接、门禁详情统一进入，同一时间只显示一个，按对象 ID 切换。
  - `NodeDetailDrawer` 改造为 Inspector 的内容节，不再自带抽屉外壳。
  - 对象因实时更新而消失时，Inspector 显示"对象已不存在"空态。不自动关闭，不抢焦点。
- **合一底坞**
  - 左侧为摘要胶囊，中部为日志类 tabs（选中态由 `aria-pressed` 驱动），右侧为唯一 primary。
  - 面板在底坞上方展开，高度 120–720px 并记忆，双击把手复位。
- **实时数据**
  - 流式文本去框，mono 12px、行高 1.6。
  - 距底部 40px 内才自动跟随，离开后浮出「↓ N」。
  - 首次加载用 skeleton，其后静默刷新。
  - 时间用相对刻度，绝对时间放进 tooltip。
- **泳道画布**：固定尺寸加横向滚动，不随容器等比缩小。连线流动只在"执行中"运行。
- **Run ID**：全站同一格式，点击复制，带 `aria-label`。
- **SSE 竞态处理**
  - primary 的点击处理器校验渲染时的状态版本，版本不一致则忽略本次点击并提示状态已更新。
  - 实时事件引起的重渲染不得移动焦点、不得关闭已打开的浮层。
  - 组件卸载或切换运行时，取消订阅并丢弃迟到事件。

**渐进交付与向后兼容**

- 运行页的 Hash 路由与运行链接不变。
- 日志面板高度、Inspector 宽度使用新键，旧键保留。
- `GuidedFailedBanner` 文件保留，内部改为渲染徽章。其导出名不变，避免牵动其他引用，真正的重命名留到 P5C。
- 后端新增字段缺失时，费用与耗时位置显示"—"，不显示 0。

**验收标准与命令**

1. 窗口 1280px 且助手面板打开时，画布文字不小于 12px，Inspector 按容器宽度正确选择推挤或底部 sheet。
2. 切到失败态后连线停止流动并变红，暂停与完成态同样静止。
3. Inspector 打开期间持续收到实时事件，焦点与滚动位置不变。
4. Esc 关闭 Inspector 后，焦点回到触发的节点或行。
5. 执行中的 primary 为 `aria-disabled` 并可解释原因。
6. 长日志滚动流畅，离开底部后不被拉回。

```powershell
cd web
npx vitest run src/components/guided src/i18n src/lib
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py test_live_output* test_web_server* test_diagnosis* test_gates*
```

### 4.5 UI-P4 — 终审签收页（页4）

> 〔决议二.3、二.5、五 Step 9〕批注草稿存入 `signoffAnnotations.ts` 扩展的恢复缓冲区（独立 `drafts.ts` 取消）；`StatusMark` 已取消；不做全站清零 `<details>`；拔除 `web_server.py` 兼容补丁前先给 `report.compute_run_telemetry` 补预加载参数。

**目标与业务价值**
签收人首屏拿到结论，证据与变更按需展开。主行动随状态切换而不是并排，误操作的空间降到最低。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/components/guided/`：`GuidedSignOffPanel.tsx/.css`、`SignoffDiffViewer.tsx/.css`、`signoffAnnotations.ts`、`EvidenceMatrix.tsx/.css`、`SignOffOutcomeCard.tsx`、`signOffOutcome.ts`、`PanelTraceSection.tsx/.css`、`panelTrace.ts`、`crossReview.ts`、`CrossReviewConfirmModal.tsx/.css`、`GuidedDecisionDrawer.tsx/.css`、`GuidedDecisionModal.tsx/.css`、`LineageSummary.tsx/.css`、`LineageTimeMachine.tsx/.css`、`lineageTargets.ts`、`BottomDock.tsx` |
| 修改 | `web/src/components/inspector/BattleReportModal.tsx`（完整报告改进 sheet） |
| 修改 | `web/src/components/ui/MarkdownView.tsx`、`MarkdownView.css`（长文在 Inspector / sheet 内的排版） |
| 修改 | `web/src/i18n/messages.ts`（`signoff.*`，含全部格式化函数） |
| 后端（可选字段） | `src/vibebaton/signoff_diff.py`、`evidence.py`、`web_server.py`：门禁失败计数与证据摘要以结构化字段返回 |

**核心改造项与状态机**

- **骨架**
  - 首屏为一句判词加一行 tabular 指标。
  - 其下依次为证据、变更两段，各带 32px sticky 段头。
  - 原始输出、完整报告、会审长文进 Inspector 或 sheet，不在原地展开。
- **签收状态对照表**

  | 状态 | 顶栏徽章 | 次级（ghost） | primary |
  |---|---|---|---|
  | 待签收 | 中性 | 拒绝…（破坏性模态） | 批准 |
  | 已有批注 | 中性 + 批注计数进底坞 tab | 拒绝… | 提交修改 · N |
  | 门禁失败 | `--error` · N 门禁失败 | 查看失败项 | 重试（批准为 `aria-disabled` + 原因） |
  | 合并校验中 | 中性呼吸点 | — | `aria-busy`，证据区与 Diff 区 `inert` |
  | 合并失败 | `--error` | 恢复暂存 | 回滚…（破坏性模态） |

  判词、顶栏徽章、底坞 tab 的失败数与批注数必须来自同一个选择器。

- **批注**
  - Diff 行可用键盘聚焦，回车或空格打开批注浮层。
  - 草稿按"文件 + 行"保留在 `lib/drafts.ts`，关闭浮层不丢。
  - 进入合并校验中时，自动收起批注浮层。
- **人工裁决**：裁决表单与绑定确认放进 Inspector 节，Esc 始终可关闭。`GuidedDecisionModal` 只保留破坏性场景，其余路径改走 `GuidedDecisionDrawer` 的 Inspector 形态。
- **判定样式**：统一用 `StatusMark`，本页停用 `Badge` 多变体。Diff 着色只用语义变量的 `color-mix`。

**渐进交付与向后兼容**

- 既有批注数据结构不变，草稿是新增的本地层，提交后清除。
- 决策类深链（从收件箱跳到某个裁决）继续可用，落点改为打开 Inspector 对应节。
- 后端结构化计数缺失时，前端由现有列表长度推导。

**验收标准与命令**

1. 合并校验中，证据行与 Diff 行不可点击、不可聚焦。
2. 判词、徽章、底坞三处的失败数与批注数一致，待签收态不显示批注计数。
3. 写了一半的批注在关闭浮层、切换文件、切页返回后仍在。
4. 拒绝与回滚必须经过带遮罩的确认，其余操作没有遮罩。
5. 全页没有 `<details><pre>` 式的原地展开。
6. 批注输入框有可见的焦点指示。

```powershell
cd web
npx vitest run src/components/guided src/components/ui src/components/inspector
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py test_signoff* test_evidence* test_panel* test_web_server*
```

### 4.6 UI-P5 — Workflow Lab、设置中心与全站清零（页5、页6）

> 〔决议〕5A 改为 UI-P5A（Step 11，默认跳过）；5B 并入 UI-P1b（Step 7），只做轻量收口；5C 改为 UI-P5C（Step 12）。

本期分三段：5A 与 5B 并行，5C 在全部前序合入后收口。

#### 5A · Workflow Lab

> 〔决议二.5、二.9〕不清零原生 `<select>`；粒子止动已前移到 UI-P3；`tour/*` 与 `QuickStart` 保留（决议第六节第 4 条）。

**目标与业务价值**
编辑器回归"三栏 + 唯一浮岛"的稳定布局，回放控制与问题列表集中到底坞，画布在大图上依然流畅。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/components/lab/LabHost.tsx/.css`、`useLabState.ts`、`labLineup.ts`、`web/src/components/guided/labLineupBridge.ts` |
| 修改 | `web/src/components/CanvasWorkspace.tsx/.css`、`nodes/BatonNode.tsx/.css`、`edges/BatonEdge.tsx/.css`、`ui/base-node.tsx` |
| 修改 | `web/src/components/LeftSidebar.tsx/.css`、`RightInspector.tsx/.css`、`PlaybackBar.tsx/.css`、`playbackLabels.ts`、`sidebarTransfer.ts`、`recipePlaza.ts` |
| 修改 | `web/src/components/inspector/GraphEditor.tsx`、`PricingModal.tsx/.css`、`billingFormat.ts` |
| 修改 | `web/src/components/RecipeTransferModals.tsx/.css`、`QuickStartModal.tsx/.css`、`transfer/ExportCaseModal.tsx`、`ExportRecipeModal.tsx`、`ImportTransferModal.tsx`、`exportCase.ts`、`exportRecipe.ts`、`importPreview.ts` |
| 修改 | `web/src/components/tutorial/TutorialDiagrams.tsx`（循环动画的静态分支） |
| 修改 | `web/src/i18n/messages.ts`（`lab.*`）、`web/src/i18n/presets.ts` |

**核心改造项与状态机**

- **三栏**
  - 左库 240px，无框，sticky 段头，`⌘\` 折叠。
  - 中央画布。
  - 右侧 `RightInspector` 改用 `InspectorPanel` 外壳，`⌘.` 折叠。
  - 两个折叠按钮的选中态由 `aria-pressed` 驱动，Inspector 头部的关闭按钮是真实按钮。
- **唯一浮岛**：位于画布左下，内缩 12px。小地图是它的锚定 popover，默认关闭并记忆，属于记忆型视图开关，不参与自动关闭。
- **Lab 模式对照表**

  | 模式 | 底坞中段 | 问题 tab | 次级 | primary |
  |---|---|---|---|---|
  | 编辑 | 案例 / 场景 chip | `--warning` · N（N > 0 才显示） | 导出（锚定菜单） | 运行 / 回放 |
  | 回放 | `⏮ ▶ ⏭`、刻度条、`N/M`、速度 chip | 隐藏 | 退出回放 | 暂停 / 继续 |
  | 错误 | 同编辑 | `--error` · N | 导出（`aria-disabled` + 原因） | 修复首个问题 |
  | 不支持 | 传输控件 `inert` | `--warning` · N | 查看原因（popover） | — |

- **选择器**：案例、场景、速度全部改为 24px chip 加菜单，清除原生 `<select>`。
- **流程分级**
  - 导出、分享用锚定菜单，复制反馈区分成功与失败。
  - 导入、定价进 Inspector 节或 sheet，`PricingModal` 的宽表格进右侧 sheet。
  - 只有覆盖未保存内容时才弹遮罩确认。
- **画布性能**
  - 节点与连线组件做记忆化。拖拽期间不触发 Inspector 内容重算，不写 `localStorage`，松手后一次性提交。
  - 流光粒子只在"进行中"的连线上运行。同时运行的数量设上限，超出时降级为静态高亮。页面不可见时暂停。
  - 用 CSS 动画替代 SVG `animateMotion`，以便统一受 reduced-motion 与状态控制。
  - Inspector 开合引起的画布尺寸变化不自动重置视口。

**向后兼容**

- 已导出的配方与案例文件格式不变，导入预览逻辑只改外观。
- 栏宽、小地图开关、速度偏好经 `uiPrefs.ts` 迁移。
- Lab 的 Hash 路由不变。

**验收标准**

1. 折叠左栏或右栏后，按钮不再显示选中底色。再按一次恢复，宽度与上次一致。
2. 回放模式下问题 tab 隐藏，错误态显示为红色且计数正确。
3. 百级节点的图上拖拽节点无明显掉帧，失败、暂停、完成态没有流动动画。
4. 开启 reduced-motion 后，画布与教程图全部为静态。
5. `web/src/components` 下不再有原生 `<select>`。

#### 5B · 设置中心

> 〔决议二.4、二.6〕取消「本机 / 项目 / 团队」三段导航、全站草稿底坞与运行中项目分区 `inert` 锁死；维持 6 个路由分区，只加「本机与连接 / 当前项目与数据」两级视觉组头；运行中改为非阻塞提示「修改将在下次发车生效」；保留并升级 `ScopeBadge.tsx`；保持干净态 0 主按钮。下文与此冲突的内容作废。

**目标与业务价值**
设置项"改了就生效"还是"需要保存"一目了然，作用域用图形表达，深链能把用户准确送到某一组设置。

**文件清单**

| 类型 | 路径 |
|---|---|
| 修改 | `web/src/components/settings/SettingsCentre.tsx/.css`、`SettingsLayout.tsx`、`projectCache.ts` |
| 修改 | `web/src/components/settings/`：`Preferences.tsx`、`Notifications.tsx`、`DesktopSettings.tsx`、`DataSection.tsx`、`CredentialSettings.tsx`、`ProviderTools.tsx`、`ProjectDefaults.tsx`、`ProjectLineups.tsx`、`ProjectPricing.tsx`、`SceneModeSettings.tsx`、`ApprovalPolicyPicker.tsx/.css`、`AssistantSettings.tsx/.css`、`CliScanCacheSetting.tsx/.css`、`DiagnosisDefaults.tsx/.css`、`OpenCodeApiSettings.tsx/.css`、`PersonaSettings.tsx/.css`、`RemoteAccessSettings.tsx/.css`、`WorktreePresetsSettings.tsx/.css` |
| 修改 | `web/src/components/settings/ScopeBadge.tsx`（内部改为 16px 图标 + Tooltip，5C 再移除文件） |
| 修改 | `web/src/components/guided/ProjectDefaultsModal.tsx`、`RemoteLoginView.tsx/.css` |
| 修改 | `web/src/i18n/messages.ts`（`settings.*`） |
| 后端（仅在需要部分保存时） | `src/vibebaton/studio_settings.py`、`web_server.py`：保存接口接受部分字段并逐项返回结果 |

**核心改造项与状态机**

- **双轨保存**：每个设置项在代码里显式声明为"即时"或"草稿"。

  | 页面状态 | 头部徽章 | 底坞 | 说明 |
  |---|---|---|---|
  | 干净 | 无 | 不显示 | 即时项写入后显示 12px ✓ |
  | 有草稿 | 无 | 「N 项未保存」/ 放弃 / 保存 · N（`⌘S`） | 离开时弹确认 |
  | 保存中 | 无 | primary `aria-busy` | 失败项就近内联报错，其余项正常提交 |
  | 运行中锁定 | 运行中 | 不显示 | 项目级分区 `inert`。点击不产生草稿，徽章不消失 |
  | 只读 | 只读 | 不显示 | 同上 |

- **作用域**：导航按"本机 / 项目 / 团队"分段。每组组头出现一次 16px 图标，Tooltip 写明存储位置。当前导航项带 `aria-current="page"`。
- **控件词汇**：`Switch`、`Segmented`、`SettingSelect`、带内嵌单位的 tabular 数字输入。清除原生 `<select>` 与 `<details>`。密钥只写，掩码显示。
- **长尾编辑**：长文本、高级参数、外部账户详情进 Inspector。计价与用量宽表进右侧 sheet。
- **深链**：`open(section, group)` 滚动到目标组并触发 `--ring` 双脉冲。P2 已接入的调用点行为不变。
- **与助手协同**：`AssistantSettings.tsx`、`OpenCodeApiSettings.tsx` 展示的配额与冷却读取 `providerQuota.ts`，不自建状态。

**向后兼容**

- 设置的存储格式与后端键名不变。
- 部分保存是接口的可选能力，整体提交的旧路径保持可用。

**验收标准**

1. 运行中点击阵容 chip 无反应，"运行中"徽章保持。
2. Switch 关闭态的滑块在两种主题下清晰可辨。
3. 存在草稿时离开会弹确认，没有草稿时直接离开。
4. `⌘S` 保存后脏底坞消失，N 与实际草稿数一致。
5. 从蓝图页"前往设置"能落到正确分组并高亮。

#### 5C · 全站清零与收口

> 〔决议二.4、二.5〕不清零 `--status-*`（只禁止业务组件新增裸 `var(--status-*)`），不删 `ScopeBadge.tsx`，不清零原生 `<select>` / `<details>`（只核对 9 处模型选择器已由 `<ModelPicker />` 替换）；`settings-pill` 仍被 `ProviderTools.tsx` 使用。下文与此冲突的内容作废。

- **清零对象**：`--status-*` 变量、`ui/badge.tsx` 的多变体、`settings/ScopeBadge.tsx`、`settings-pill` 类、原生 `<select>` 与 `<details>`、各期保留的旧样式与旧 `localStorage` 键、`messages.ts` 中无引用的旧键、P0 护栏白名单。
- 与助手 A3 合并执行全量回归。

**P5 验证命令**

```powershell
cd web
npx vitest run
npm.cmd run build -- --configLoader runner
cd ..
python scripts/run_tests_parallel.py
```

清零核对（均应无结果）：

```powershell
rg -n -e "--status-" web/src
rg -n "<select|<details" web/src/components
rg -n "ScopeBadge|settings-pill" web/src
```

## 5. 跨期风险矩阵与回滚边界

### 5.1 风险矩阵

| 风险点 | 影响期 | 等级 | 缓解方案 |
|---|---|---|---|
| Guided / Lab 双模式切换与路由 | P1、P5A | 高 | Hash 是模式的唯一事实来源。旧 Hash 重定向并用测试锁定。切换前检查草稿，切换后收起浮层。Inspector 状态按模式分别记忆 |
| React Flow 画布拖拽与流光粒子性能 | P5A（P3 泳道同理） | 高 | 节点与连线记忆化，拖拽期间不写存储、不重算 Inspector。粒子只在进行中运行，设数量上限，页面不可见时暂停。Inspector 开合不重置视口。合入前在大图上做人工性能走查 |
| 全局浮层焦点与 SSE 实时事件流竞态 | P1、P3、P4 | 高 | 单一浮层栈。实时重渲染不移动焦点、不关闭浮层。primary 点击校验状态版本。对象消失时 Inspector 显示空态而不自动关闭。卸载时取消订阅并丢弃迟到事件 |
| 助手与主工作台共享遥测状态 | P2、P3、P5B、助手 A2 | 中 | 配额与冷却只有 `providerQuota.ts` 一个前端来源，按供应商隔离并带版本号，旧定时器不得覆盖新状态。费用字段与格式化函数同名同源。两条轨道的 RFC 互相引用 1.3 的归属表 |
| 后端新增遥测字段向下兼容 | A1、P2–P5 | 中 | 字段只增不改且全部可选。前端对缺失字段显示"—"或回退旧文案。Python 测试增加"旧载荷仍可解析"的用例。前后端可以分别回滚 |
| `web/node_modules` 只读联接构建约束 | 全部 | 中 | 全程零新增依赖。构建一律带 `--configLoader runner`。若测试或构建工具尝试向联接目录写缓存而失败，把缓存目录指向工作树内的其他位置。依赖变更单独在主工作区立项 |
| `messages.ts` 并行合并冲突 | P2–P5 并行期 | 中 | 各期在独立命名空间块内只追加。删除集中在 5C。中英键一致性由 P0 护栏测试保证 |
| Inspector 与助手面板同时打开挤压工作台 | P3 起 | 中 | 退化判断基于工作台容器宽度。小于 900px 时改为底部 sheet |
| `localStorage` 状态迁移 | P0–P5 | 低 | 新键新名，旧键只读保留到 5C。迁移函数幂等并有单测 |
| 引导教程锚点失效 | P1 起 | 低 | 锚点改为稳定的 `data-*` 标识。每期验收包含走一遍引导 |
| 原型与真实实现的偏差 | 全部 | 低 | 终审报告是静态走查结论，原型未在浏览器实测。每期验收以真实 Studio 的双主题走查为准，原型只作视觉参照 |

### 5.2 每期独立回滚边界

| 期 | 回滚方式 | 回滚后的系统状态 | 不可逆点 |
|---|---|---|---|
| P0 | revert 合并提交 | 基元与护栏消失，页面无变化。若后续期已合入则不可单独回滚，这是唯一的硬前置 | 无 |
| P1 | revert 合并提交 | 恢复旧顶栏与旧浮层。新旧 Hash 都可用，因为重定向是单向兼容的 | 无 |
| P2 | revert 合并提交 | 恢复旧蓝图页。`providerQuota.ts` 归 Phase 35-M2，不受本期回滚影响 | 无 |
| P3 | revert 合并提交 | 恢复旧运行页与旧抽屉。后端新增字段可以保留，旧前端会忽略它们 | P4 合入后需先回滚 P4 |
| P4 | revert 合并提交 | 恢复旧签收页。本地批注草稿被忽略，不影响已提交的数据 | 无 |
| P5A / P5B | 各自 revert | Lab 与设置互不影响，可单独回滚其一。P5B 已并入 UI-P1b，随 UI-P1b 一起回滚 | 无 |
| P5C | revert 合并提交 | 恢复被清除的旧变量与旧键。因此 5C 应作为独立提交，且放在最后 | 旧 `localStorage` 键一旦在用户机器上被清理就无法恢复，所以清理代码应晚一个版本发布 |

**通用回滚保障**

- 每期一个合并提交。
- 后端只做加法。
- 本地状态新旧键并存。
- 旧组件延迟一期删除。

以上四条同时成立时，任意一期（P0 除外）都能在不动其他期的前提下撤回。
