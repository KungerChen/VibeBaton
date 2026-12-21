# VibeBaton Studio · Step 4（UI-P2）：蓝图发车面外壳定型

**RFC v1.0 · 基线 `main@9abfa819`（Step 2 `UI-P0/P1a`、Phase 35a/35b 与主工作区四组整合已合入）**

本期对应[三方会审决议](docs/design/TRI_REVIEW_DECISIONS_20261218.md)第五节 **Step 4（`UI-P2` 蓝图发车面外壳定型）**，并顺手收口 Phase 35b 复审留下的 4 项非阻断备注。核心目标是让蓝图立项与发车页清晰表达「能不能发车、差什么」，主行动按钮永远在底坞右侧同一位置，长表单与 RFC/工具配置收进右侧 `380px` Sheet，为后续 Step 5（Phase 35 多渠道备用与费用锁）和 Step 6（Phase 36 异构审核职责分离）定型外壳与策略预留位。

## Goals

1. **基础外壳基元与单一就绪真相源（M1）**：
   - 新建 `web/src/components/ui/Sheet.tsx`（含样式 `ui.css` 与单测 `Sheet.test.ts`）：右侧 `380px` 滑入抽屉，窄容器自动退化为底部 Sheet（采用 CSS 容器查询 / 媒体查询，遵循决议第六节第 9 条），接入 `lib/overlay.ts`（`useOverlay` / `handleOverlayEscape`）与关闭焦点还原，严守 `4px/8px` 间距、无 `backdrop-filter: blur`。
   - 新建 `web/src/components/ui/ActionDock.tsx`（含样式与单测 `ActionDock.test.ts`）：`52px` 底坞基元，左摘要、中/右次级动作、最右唯一 Primary（`data-primary`），支持阻塞/冷却态 `aria-disabled="true"` 并点击弹出原因 `Popover`。
   - 新建 `web/src/components/guided/launchReadiness.ts`（含单测 `launchReadiness.test.ts`）：`ready / partial / blocked / cooldown`（及加载态 `checking`）四态唯一纯函数真相源，输出统一 `state`、`pendingCount` 与结构化 `items`，确保顶栏 `ReadinessCapsule` 与底坞 `ActionDock` 永远显示同一状态与同一待处理计数；就绪态绝不出现红色冷却徽章。
   - **顺手收口 Phase 35b 4 项非阻断备注**：
     1. `web/src/components/settings/SceneModeSettings.tsx` 与 `web/src/components/settings/DiagnosisDefaults.tsx` 的 `ModelPicker` `group` 改用 `formatProviderDisplay(...)`；
     2. `web/src/components/guided/GuidedLaunchBar.tsx`（`UpgradeNotice`）升级预览请求 `queryModelUpgrades` 补传 `expected_workspace`（存在工作区身份时）；
     3. `web/src/components/guided/GuidedSetupStep.tsx` 残留 `.guided-setup__role-grid` 与 `web/src/components/guided/GuidedLaunchBar.css` 中 `guided-launch-bar__upgrade-*` 样式收口；
     4. `web/src/components/assistant/AssistantToolbar.tsx` 的 `ModelPicker` 弹层补 `data-assistant-popup` 属性（`ModelPicker.tsx` 增加可选透传属性），保证外部点击与助手浮层协同正确。

2. **蓝图发车面外壳定型与非模态内联推荐（M2）**：
   - **`GuidedLaunchBar` 外壳定型**：底部动作栏改为复用 `ActionDock`，左侧展示 `launchReadiness` 摘要，右侧固定唯一 Primary（每屏最多 1 个可见 `data-primary="true"`，遵循决议第六节第 11 条）；阻塞或冷却态 Primary 设 `aria-disabled="true"` 且点击弹出原因 `Popover`（而非静默无响应）。
   - **发车确认容器模态化与预留钩子③**：发车确认区（`guided-launch-bar__confirm`）收进遮罩 `<Modal>` 对话框（切换页面再切回自动收起）；在确认容器内显式预留策略位（`policySlot?: ReactNode` 及 `data-launch-policy-slot="true"` 容器节点），供 Step 5（Phase 35）与 Step 6（Phase 36）直接挂载策略控件。
   - **右侧 `380px` Sheet 收拢长配置**：蓝图页中的工作区/工具配置或长 RFC 预览通过 `Sheet` 呈现；收起的规模/推荐条不留占位空隙且对隐藏区域加 `inert` 防止键盘 Tab 误入。
   - **`SceneModeOffer` 非模态内联化**：将 `SceneModeOffer` 从 `App.tsx` 的全局阻断 `<Modal>` 弹窗改为发车区非模态内联推荐卡（保留 `data-scene-offer="true"`、`onChoose('on' | 'off')`、`onHide` 及键盘焦点可访问性），同步更新 `App.sceneMode.test.ts` 与 `SceneModeOffer` 相关单测。
   - **`ReadinessCapsule` 与设置深链对齐**：`ReadinessCapsule` 消费 `launchReadiness.ts`；蓝图/发车面「前往设置」统一调用 `openSettings(section, group)` 触发 `--ring` 双脉冲；`useGuidedSession.ts` 对外返回结构保持向后兼容（只增不改）。

## Non-Goals

- **严禁在本期新建 `web/src/lib/providerQuota.ts`**（归属 Step 5 / Phase 35-M2，遵循决议二.10 与五 Step 4）。
- 不改写后端路由契约与既有 API 响应结构（若无需后端字段则零改动后端）。
- 不做 `UI-P3` 施工监控页、`UI-P4` 终审签收页或 `UI-P1b` 44px 顶栏改版。
- 不修改 `web/src/styles/tokensContract.test.ts` 的 12px 最小字号护栏或引入 `backdrop-filter: blur`、Emoji 字符、英文非 ASCII 文案或 `/opencode/i` 字样。

## Constraints

- 全部改动在隔离分支 `feat/step4-ui-p2`（工作树 `D:\Projects\VibeBaton-wt-uip2`）中完成，零新增外部依赖。
- 严格遵守 `AGENTS.md` 与工程经验 `UI-006`（全键盘、单浮层互斥、375px 窄屏主操作可见）、`UI-007`（状态色专有化、每幕单一主按钮）。
- **分工原则**：常规迁移、样式收口、单测补齐优先由 `bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`）承担；`Sheet` / `ActionDock` 视觉基元与 `GuidedLaunchBar` 外壳重构由核心/高能力执行者完成。
- **动态体量预算与硬门禁**（基线 `9abfa819`，当前生产 `165,555`、测试 `209,849`、合计 `375,404`、首屏主包 gzip `583,740` 字节）：
  - `python scripts/gen_studio_locations.py --check`
  - `npm.cmd --prefix web run typecheck`
  - `npm.cmd --prefix web test`
  - `npm.cmd --prefix web run build -- --configLoader runner`
  - `python -B -X utf8 scripts/size_budget.py --base 9abfa819 --max-net-production 650 --max-net-total 1800 --max-bundle-gzip 612927`
  - 里程碑门禁：`python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`（终审阶段 `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --ref feat/step4-ui-p2`）

## Acceptance Criteria

- **AC01**：新增 `web/src/components/ui/Sheet.tsx` 与 `web/src/components/ui/ActionDock.tsx` 及其样式与单测；`Sheet` 支持右侧 `380px` 抽屉与窄屏底部退化、`overlay.ts` 接入与焦点还原；`ActionDock` 支持左摘要、次级动作、右唯一 Primary 与阻塞态 `aria-disabled` + 原因 `Popover`。
- **AC02**：新增 `web/src/components/guided/launchReadiness.ts` 及单测，统一计算 `ready / partial / blocked / cooldown / checking` 状态、`pendingCount` 与原因列表；就绪态不显示红色冷却徽章；`ReadinessCapsule` 与 `ActionDock` 共用该真相源，待处理计数在任意状态下严格一致。
- **AC03**：完成 Phase 35b 4 项非阻断复审备注收口（`SceneModeSettings`/`DiagnosisDefaults` 分组用 `formatProviderDisplay`、`GuidedLaunchBar` 升级预览补传 `expected_workspace`、`GuidedSetupStep` `.guided-setup__role-grid` 与 `GuidedLaunchBar.css` `.guided-launch-bar__upgrade-*` 样式收口、`AssistantToolbar` 的 `ModelPicker` 弹层补 `data-assistant-popup`），并有对应单测覆盖。
- **AC04**：`GuidedLaunchBar` 接入 `ActionDock` 与 `launchReadiness`；阻塞/冷却态点击 Primary 弹出原因 `Popover`；发车确认容器改用 `<Modal>` 并在切页返回后自动收起；确认容器内预留 `policySlot`（`data-launch-policy-slot="true"`）钩子③；长配置/预览收进 `Sheet`，折叠推荐条不留空隙且加 `inert`。
- **AC05**：`SceneModeOffer` 改为发车区非模态内联推荐（不再使用全局阻断 `<Modal>`），保留选择/隐藏/键盘可访问性及 `App.sceneMode.test.ts` 覆盖；不新建 `providerQuota.ts`。
- **AC06**：上述全部前端检查、构建、体量预算与全量 Python 回归门禁全绿通过。
