# VibeBaton Studio 助手界面重构与遥测能力方案书

> **核心原则**：**易用 · 优雅 · 美观**
> **交互式效果图定稿**：[assistant_full_redesign_before_after.html](file:///C:/Users/A/.gemini/antigravity/brain/d60d0bb7-e155-47f4-86f5-5fdfc014ac3a/assistant_full_redesign_before_after.html)
> **本地可复制路径**：`C:\Users\A\.gemini\antigravity\brain\d60d0bb7-e155-47f4-86f5-5fdfc014ac3a\assistant_full_redesign_before_after.html`

---

## 一、背景与改造目标

现行 Studio 右侧助手面板（`AssistantRoot` / `AssistantPanel`）在高频使用场景下存在五类核心痛点：

1. **顶栏冗余与模式割裂**：顶栏堆叠模式文案、状态标签与多排按钮，挤压对话区视野；“记忆与日志”“新对话”仍为分散文字按钮。
2. **上下文与费用黑盒**：缺少当前上下文占用比、分项构成（消息 / 工具 / 系统 / 记忆）、手动压缩入口，以及“本次 / 本会话 / 总费用（含 API 等效估算）”与订阅制剩余额度/冷却倒计时展示。
3. **空会话与回合衔接生硬**：空会话缺少契合 VibeBaton“接力棒”定位的视觉引导；回合结束后缺少轻量、可控的下一句建议（参考 `dsh-next-message-predictor`）。
4. **正文与输入区视觉厚重**：助手回复套有冗余外框卡片，思考过程与导航按钮（“跳到最新”）不够轻盈；底部输入区模型与思考控件交互距离远且缺少紧贴弹出菜单；多行输入出现垂直滚动条。
5. **状态机与无障碍隐患**：前端 SSE 取消竞态、面板拖拽监听泄漏、确认卡执行期间输入未锁定、跨窗口压缩基准不一致及 `prefers-reduced-motion` 覆盖不完整。

本方案书给出完整的设计规范、前后端架构改造与分期验收标准。

---

## 二、交互式原型与多轮评审定稿

交互式前后对比原型已通过四轮跨模型深审并完成本地验证：

- **可点击链接**：[assistant_full_redesign_before_after.html](file:///C:/Users/A/.gemini/antigravity/brain/d60d0bb7-e155-47f4-86f5-5fdfc014ac3a/assistant_full_redesign_before_after.html)
- **可复制路径**：`C:\Users\A\.gemini\antigravity\brain\d60d0bb7-e155-47f4-86f5-5fdfc014ac3a\assistant_full_redesign_before_after.html`
- **覆盖交互场景**：`空会话 12%`、`历史浏览（⌃⌄同显）`、`回合后建议（Tab 预测）`、`高占用 76%（压缩流）`、`生成中`，并支持 `320 / 360 / 480px` 响应宽度、拖拽调宽及 `72% / 22% / 冷却 / 无上限` 额度切换。
- **评审打磨记录**：
  - `claude-opus-5-5 (high)`：信息架构瘦身、Context 与额度左置布局、回合后 `Tab` 幽灵预测交互；
  - `claude-fable-5-2 (medium / high)`：VibeBaton 接力棒空会话 SVG/CSS 舞台、19 项逻辑/排版/动效精细打磨；
  - `Codex (gpt-6.3-astra · xhigh)`：全量 BUG 体检（检出 P0 × 0、P1 × 8、P2 × 10 并全部修复）；
  - 静态语法与约束校验通过（`node --check`、94 个 DOM ID 核验、全语义 CSS 变量、`>= 12px` 字号及 `prefers-reduced-motion` 全覆盖）。

---

## 三、信息架构与核心 UI 规范

### 3.1 极简顶栏（Header）
- **左侧**：紧凑 `V` 徽标 + `VibeBaton` 标题 + 条件显示虚线 `临时` 徽章（仅在临时对话开启时展示，去掉冗长模式解释与模型冗余标签）。
- **右侧**：三个无框 `28×28px` 幽灵图标按钮依次为 **开启/关闭临时对话**（`aria-pressed`）、**记忆与日志**、**新对话**。
- **临时态反馈**：开启临时对话时，通过浮在聊天区上方的半透明 Toast 提示「已开启临时对话 · 撤销」（4s 自动淡出，悬停或键盘聚焦时暂停计时，收起时保护焦点），不挤压正文布局。

### 3.2 空会话舞台（Empty Stage）
- **核心视觉**：采用 `>_`（开发者） → `Relay Baton`（VibeBaton 接力棒） → `Thinking Bubble`（助手思维气泡）S 型轨道接力动画，底部 3 段进度条随光脉冲依次点亮，兼顾品牌辨识度与极简克制。
- **状态响应**：
  - 聚焦输入框时舞台轻微柔化退后（`is-dimmed`）；
  - 临时对话模式转为虚线轮廓与微脉冲（`is-temporary`）；
  - `prefers-reduced-motion: reduce` 时定格为清晰的中间态静态构图。
- **底部引导**：左对齐展示状态摘要（如 `run-71d30b · M3 已退回 · 2 小时前`）与 3 枚低对比度推荐胶囊；切换临时模式时胶囊动态切换为与项目无关的通用提问，不再整行消失。

### 3.3 对话流与滚动导航
- **消息排版**：保留用户右侧圆角气泡；助手正文去框化直接铺在面板底色上（`13px` / 行高 `1.65`），拉大视觉呼吸感；`思考过程` 转为轻量无框可折叠行（`> 已思考 12s`）。
- **代码块**：左上简洁展示，右上悬停复制按钮带背景底色防止长命令横向滚动穿过，并在触屏设备（`@media (hover: none)`）常显；区分复制成功（`✓`）与失败（`!`）状态。
- **幽灵折线导航 `⌃` / `⌄`**：
  - 采用右下角固定槽位 `24×24px` **纯无框幽灵折线**（仅 hover 显示底色，按压 `scale(0.9)` 反馈）。
  - `⌃` 基于当前视口阅读底线向上跳转至**上一轮回复结尾**（`[data-turn-end]`），而非一跳到顶；`⌄` 跳转至最新底部（生成中带微型主题色状态点）。
  - 仅用户真实滚动或点击 `⌃`/`⌄`/展开思考时更新 `pinnedToBottom` 状态，配合 `#after-body { overflow-anchor: none; }` 防止 `ResizeObserver` 覆盖用户读历史意图。

### 3.4 统一底部输入区与预测交互
- **自适应无滚动条多行输入**：
  - 字号与行高统一为 `13px / 1.65`，最高 `120px`；
  - CSS 隐藏原生垂直滚动条（`scrollbar-width: none` / `::-webkit-scrollbar { display: none }`），超出 `120px` 时切换 `overflow-y: auto` 保持滚轮与键盘光标可读滚动但不显示拉动条。
- **回合后推荐胶囊 + `Tab` 幽灵预测**：
  - 回复结束后在消息底部展示最多 3 枚推荐胶囊（stagger 入场）；
  - 参考 `dsh-next-message-predictor` 交互：输入框**聚焦且光标位于文本末尾、无选区、无开启浮层、非 IME 组字态**时展示灰色幽灵预测文本 + 居中 `Tab` 键帽（同时清空原生 `placeholder` 防止文字重叠）；按 `Tab`（不含 `Shift+Tab`）采纳为草稿（不自动发送），`Esc` 忽略，失焦或移动光标自动收起。
- **底部工具栏（左 → 右）**：
  1. **模型胶囊** + **思考强度胶囊**（`default / low / medium / high` 四档，<= `360px` 隐藏「思考」文字仅留阶梯图标）：菜单紧贴**各自触发按钮正上方**对齐弹出。
  2. **Context 进度环** + **订阅额度液位柱**：紧靠发送键左侧，**不加「余」字**（如 `12%`、`72%`、`14:20`、`$14`），<= `320px` 且正常态自动隐藏百分比文字保留图形；点击锚定输入卡右上沿向上弹出对应浮层。
  3. **发送 / 停止键（`28×28px` 圆形）**：发送箭头与中性停止方块采用原位缩放交叉淡入，生成中按 `Enter` 不误停，压缩期间锁定禁用。

### 3.5 Context 浮层、压缩流与订阅额度浮层
- **提示条与手动压缩闭环**：
  - 上下文占用达到 `>= 70%` 时平滑展开提示条，触发 `80%` 自动压缩或手动点击「立即压缩」后进入压缩态（按钮转入微调微旋转、进度条闪光扫过、圆环呼吸），完成后平滑展开聊天内「已压缩早期对话 · 释放 X.XK」分隔线（早期轮次降为 `0.5` 透明度），提示条转为绿色成功态（2.5s 自动收起，鼠标/焦点驻留暂停），点击「查看」在容器内居中定位到分隔线。
  - **跨模型一致换算**：提示条前后比例统一按当前选中模型的 `windowK` 实时换算 `pctOf(usedK + releasedK) -> pctOf(usedK)`；已压缩后禁止重复点击「立即压缩」。
- **Context 浮层布局**：
  - 顶部大数字百分比与 `已用 / 窗口上限`；
  - 分段比例条（对话消息 / 工具定义 / 系统提示词 / 记忆与人设）+ `80%` 自动压缩刻度线 + 手动压缩按钮；
  - **三列核心费用区**：明确展示 **本次**、**本会话**、**总费用**，在订阅/无真实账单时下方标注「API 等效估算 · 缓存省 ~$X.XX」；
  - 底部可折叠 **用量明细**（输入 / 缓存读取 / 输出 Token 与缓存命中率、轮步数、模型耗时、工具耗时、TTFT、TPS）。
- **订阅额度浮层**：
  - 按**供应商（Provider）**隔离配额与冷却状态，顶部实时显示当前供应商名称（如 `OpenCode Go` / `Anthropic` / `OpenAI`）；
  - 覆盖 4 种状态：`正常（72%）`、`低余量预警（22% 橙色）`、`限流冷却中（红色时钟 + 实时倒计时 + 快捷切模型，切跨供应商后自动恢复可用，切回原供应商仍保留冷却截止时间）`、`无上限月消耗（$14）`；
  - 支持手动同步刷新（防连点与切模型重置保护）。

### 3.6 响应式宽度与无障碍
- 面板支持 `320px–480px` 拖拽调宽（左侧 `8px` 抓手，支持键盘焦点 `←` / `→` 按 `16px` 步进与双击复位 `480px`），通过 `ResizeObserver` 联动 `syncLayout()` 同步多行输入高度与浮层边界。
- 收起态提示条、关闭态浮层与隐藏态 `⌃`/`⌄` 统一设置 `.inert` 与 `aria-hidden` 防止过渡期焦点误入；全部浮层支持 `Escape` 优先关闭与回焦触发器；全局 `@media (prefers-reduced-motion: reduce)` 下实现零过渡、零动画、即时数字与即时滚动。

---

## 四、前后端技术落地方案（映射仓库真实文件）

### 4.1 后端改动（Python / `src/vibebaton/`）

1. **用量遥测与缓存统计（[assistant.py](file:///d:/Projects/VibeBaton/src/vibebaton/assistant.py)、[assistant_transport.py](file:///d:/Projects/VibeBaton/src/vibebaton/assistant_transport.py)、[openai_responses.py](file:///d:/Projects/VibeBaton/src/vibebaton/openai_responses.py)）**
   - 区分单次请求最新的 `context_prompt_tokens`（决定当前 Context 占用环）与累计 `total_input_tokens` / `cached_tokens` / `output_tokens`；
   - OpenAI Compatible SSE 请求补充 `stream_options: {"include_usage": true}`，统一解析 `prompt_tokens_details.cached_tokens` 与 Anthropic `cache_read_input_tokens` / `cache_creation_input_tokens`；
   - 记录模型耗时、工具调用耗时、TTFT 与输出 TPS，经 SSE `turn_done` 与会话历史接口下发给前端。
2. **API 等效计价补齐（[pricing.py](file:///d:/Projects/VibeBaton/src/vibebaton/pricing.py)）**
   - 补全 `kimi-k2.5` 等常见助手模型单价表，输出 `turn_cost_usd`、`session_cost_usd`、`total_cost_usd` 及 `cost_source: "billed" | "api_estimate"` 与缓存节省估算。
3. **手动压缩接口（[assistant_context.py](file:///d:/Projects/VibeBaton/src/vibebaton/assistant_context.py)、[web_assistant.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_assistant.py)、[assistant_routes.py](file:///d:/Projects/VibeBaton/src/vibebaton/assistant_routes.py)）**
   - 新增 `POST /api/assistant/chat/<session_id>/compact` 路由，复用并对齐自动压缩摘要逻辑，返回压缩前后 Token、`released_tokens` 与分隔标记事件，生成中拒绝压缩返回冲突状态码。
4. **分供应商配额与冷却状态（[opencode_api.py](file:///d:/Projects/VibeBaton/src/vibebaton/opencode_api.py)、[web_opencode.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_opencode.py)、[db.py](file:///d:/Projects/VibeBaton/src/vibebaton/db.py)）**
   - 对接 `provider_quotas` 按 `provider` 维度的剩余预算、重置时间、请求计数与冷却 `cooldown_until` 时间戳，新增或复用配额查询与刷新端点。
5. **可选下一句建议预测**
   - 在每轮回复结束后由后端结合当前运行状态（M3 退回、门禁失败、确认卡等）生成 1–3 条轻量推荐胶囊及默认 Ghost Text 预测，按需附带在 `turn_done` 载荷中。

### 4.2 前端改动（TypeScript / React / `web/src/`）

1. **核心组件重构**
   - [AssistantRoot.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantRoot.tsx) / [AssistantRoot.css](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantRoot.css)：精简顶栏结构、集成左侧拖拽/键盘调宽、统一托管 `Model` / `Thinking` / `Context` / `Quota` 四个浮层与临时对话浮层 Toast。
   - [AssistantPanel.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantPanel.tsx) / [AssistantPanel.css](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantPanel.css)：接入 `EmptyStage`（VibeBaton 接力棒 SVG 动画）、无框助手正文、轻量折叠思考块、代码块复制反馈、纯无框 `⌃` / `⌄` 阅读导航、`CompactDivider` 折叠动画与推荐胶囊、`Tab` 幽灵预测叠加层、Context 环与额度液位柱。
   - 新建/拆分轻量组件：`EmptyStage.tsx`、`ContextPopover.tsx`、`QuotaPopover.tsx`、`ComposerGhostInput.tsx`（保持单文件清晰可读、无重复逻辑）。
2. **状态机与接口层**
   - [assistantStore.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/assistantStore.ts) / [types.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/types.ts) / [strings.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/strings.ts)：维护 `compactPhase`、分供应商配额 Map、冷却倒计时、`pinnedToBottom` 及上下文明细/费用模型。
   - [api.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/api.ts)：封装 `compactSession(sessionId)`、配额查询/刷新及改进后的可中断 SSE 流客户端。
   - [motion.ts](file:///d:/Projects/VibeBaton/web/src/lib/motion.ts)：补齐 OS `matchMedia('(prefers-reduced-motion: reduce)')` 动态监听。

---

## 五、真实代码落地必修复缺陷清单（前期深审 + Codex 审计）

在把方案落地到真实代码时，一并解决此前子 Agent 与 Codex Xhigh 排查出的高优先级缺陷：

| 级别 | 模块 / 位置 | 问题描述与修复要点 |
|---|---|---|
| **P0** | [api.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/api.ts) | `AbortController.abort()` 在 SSE 首帧到达前未透传至底层 `fetch`/流读取循环导致无法秒停 → 立即传入 `signal` 并在首帧前退出。 |
| **P0** | [AssistantRoot.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantRoot.tsx) | 面板拖拽调宽在组件卸载或窗口失焦时存在指针监听残留 → 改用 `setPointerCapture` 与统一清理钩子。 |
| **P0** | [assistantStore.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/assistantStore.ts) / [ConfirmCard.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/ConfirmCard.tsx) | 确认卡执行期间输入框与模式切换未锁定 → 确认中禁用冲突操作并给出一致状态提示。 |
| **P0** | [AssistantRoot.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantRoot.tsx) | 捕获阶段全局 `Escape` 监听劫持子浮层/输入预测关闭 → 明确关闭优先级：浮层菜单 → Ghost Text → 抽屉/面板。 |
| **P1** | [AssistantPanel.tsx](file:///d:/Projects/VibeBaton/web/src/components/assistant/AssistantPanel.tsx) | `smooth` 滚动与流式自动贴底冲突 → 用显式 `pinnedToBottom` + `overflow-anchor: none` 解耦，用户滚动即时生效。 |
| **P1** | [assistant.py](file:///d:/Projects/VibeBaton/src/vibebaton/assistant.py) | `prompt_tokens` 混用累计值与单轮上下文值 → 分离 `context_tokens`（当前窗口占比）与累计输入计费统计。 |
| **P1** | [assistantStore.ts](file:///d:/Projects/VibeBaton/web/src/components/assistant/assistantStore.ts) | 压缩与发送竞态、切模型分母不一致、冷却与刷新的旧定时器覆盖 → 统一状态守卫、版本号/供应商隔离与 `inert` 隔离。 |
| **P1** | [motion.ts](file:///d:/Projects/VibeBaton/web/src/lib/motion.ts) | `deviceReducesMotion()` 缺少 OS 媒体查询支持 → 增加标准 `matchMedia` 监听并在 CSS 全量覆盖。 |

---

## 六、分阶段实施计划与验收标准

1. **工作区与自举准备**：按仓库规范在独立分支与独立工作树开展施工（不污染主工作区未提交文件），准备 `web/node_modules` 联接。
2. **Phase 1 — 后端遥测、计价、手动压缩与配额接口**：
   - 验收：`python scripts/run_tests_parallel.py test_assistant* test_pricing* test_opencode*` 全部通过；验证 SSE usage 缓存统计、API 估算与手动压缩边界。
3. **Phase 2 — 前端 UI / 动效 / 状态机重构与 P0/P1 修复**：
   - 验收：补齐/更新 `AssistantRoot.test.ts`、`AssistantPanel.test.ts`、`assistantStore.test.ts`、`api.test.ts`；在 `web/` 执行 `npm.cmd run build -- --configLoader runner`（按链接只读情况选用）零报错通过，并在真实 Studio 桌面端走查 `320/360/480px`、暗/亮主题、IME 中文输入、压缩流与冷却倒计时。
4. **Phase 3 — 全量回归门禁**：
   - 验收：运行 `python scripts/run_tests_parallel.py` 全量回归与前端构建，零失败收口合入。
