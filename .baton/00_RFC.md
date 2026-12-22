# Master RFC — Step 8 (`UI-P3`)：施工监控页、共用画布与 Phase 36 非阻塞 4a/4b 收口

## 1. 背景与目标

依据 `docs/design/TRI_REVIEW_DECISIONS_20261218.md` 第二、四、五、六、七节与 `docs/design/studio_redesign_ai_execution_plan.md` 阶段 5，本阶段交付 **Step 8 (`UI-P3`)** 并合入 **Phase 36 非阻塞 4a/4b**：

1. **`BatonEdge` SMIL 止动与并发上限 + 四态视觉派生态（M1）**：
   - `web/src/components/edges/BatonEdge.tsx` 接入 `useReducedMotion()` 门控 `<animateMotion>` 粒子与运行态守卫，限制并发流动粒子数，确保无障碍减动效与静止态零 SMIL 消耗。
   - 施工页共用画布（`GuidedLiveCanvas` / `CanvasWorkspace`）节点与连线呈现清晰的四态视觉派生态，严禁施工页无限呼吸点（守住 `tokensContract.test.ts`；注意 `BatonEdge.css` 不在状态色白名单内，暂停态连线应使用中性色 token 如 `--border-strong`/`--text-muted` 配合虚线区分，不得使用 `--warning` / `--status-waiting`）。
2. **`ui/InspectorPanel.tsx` 收编 `ContextDrawer` / `NodeDetailDrawer` + 清理死包装与重复逻辑（M2）**：
   - 首建 `web/src/components/ui/InspectorPanel.tsx`（44px 统一头、默认 `380px`、`320–480px` 可拖拽、双击复位并记忆；按工作台 CSS 容器查询 `< 900px` 退化为底部 `Sheet`〔拍板 9〕）。
   - 用 `InspectorPanel` 统一收编 `ContextDrawer.tsx` 与 `NodeDetailDrawer.tsx` 的外框壳层（同步迁施工页与签收页 `GuidedWorkbench.tsx` 两处调用），删除重复抽屉外框代码。
   - 退役 `web/src/components/guided/GuidedDecisionModal.tsx` 末尾死包装（原 `:877-886`），去重 `GuidedFailedBanner` 重复横幅逻辑，并将 4 处重复的 `cooldownProviderSet`（`FailureRecoverySection.tsx`、`GuidedLaunchBar.tsx`、`L0ModelSwitcher.tsx`、`NodeModelEditor.tsx`）收敛到 `web/src/lib/providerQuota.ts` 统一导出。
3. **并入 Phase 36 非阻塞 4a/4b（M2）**：
   - **4a**：`web/src/components/guided/NodeModelEditor.tsx`（原 `:249`）在可编辑节点首次打开时即预拉 `/api/runs/{id}/node-models/preview`（复用请求序号防竞态），前端 `web/src/components/guided/reviewSeparation.ts` 按原因码输出中英文双语禁用文案。
   - **4b**：`src/vibebaton/web_server.py:7311-7315` 删除字符串型 `expected_workspace` 自动补当前 `generation` 的降级分支，统一走 `_expected_workspace(body)` 强制对象型校验 `path + generation`（符合工程经验 `UI-003`）；同步收紧 `web/src/api/client.ts` 对应类型与后端/前端测试。
4. **`BottomDock` 主行动与未读跟随 + 首屏主包压至 `<= 560 KB`（M3）**：
   - 扩展 `BottomDock.tsx` 底部坞主行动与未读跟随体验（精简冗余状态代码）；
   - 将首屏非必需的重型子视图（如 `GuidedSignOffPanel` / `FailureDiagnosisDialog` / `LineageTimeMachine` 等）改为 `React.lazy()` 按需加载，将 `vite build` 主 chunk gzip 从 `583 KB` 收口至 **`<= 560 KB`**。

## 2. 强制保留边界（严禁破坏）

- **保留**流体换肤与水声（`liquid-theme`）、Lab 导览与 `QuickStart`、6 个 `SETTINGS_SECTIONS` 分区、`ScopeBadge.tsx`、`--status-*` 色板、`tokensContract.test.ts`、`i18n.test.ts`（英文 100% 纯 ASCII、禁出现 `/opencode/i`、新键禁入 `guided.m3`、每屏最多 1 个主按钮且设置干净态为 0）。
- `web_server.py` 单期净增 **`<= 200` 行**（实际应净减）；`engine.py` 净增 `0` 行；不新增超 1,500 行生产文件；不新增 npm 依赖。

## 3. 删除清单与预计释放行数（严守 `<= 0` 硬预算）

本阶段严格执行 `python scripts/size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 560000`：

| 删除/去重项 | 预计释放生产行 | 预计释放测试行 |
| :--- | :---: | :---: |
| 抽离 `InspectorPanel.tsx` 并删净 `ContextDrawer.tsx` / `NodeDetailDrawer.tsx` 重复壳层与 CSS | ~220 | ~80 |
| 退役 `GuidedDecisionModal.tsx` 末尾死包装 + 去重 `GuidedFailedBanner` 重复横幅 | ~55 | ~30 |
| 4 处 `cooldownProviderSet` 收敛至 `providerQuota.ts` | ~45 | — |
| `web_server.py:7311-7315` 删除字符串型 `expected_workspace` 降级分支 | ~5 | — |
| 剩余前端 `*.test.ts(x)` 本地 `function mount` 收拢至 `testSupport/reactDom.ts`（如有需要抵消新测试） | — | ~200 |
| **预计释放合计** | **~325 行** | **~310 行** |

## 4. 建议里程碑拆分（3 个里程碑）

- **M1：`BatonEdge` SMIL 止动与并发上限 + 施工画布四态视觉派生态**
  - 改造 `BatonEdge.tsx/.css` 接入 `useReducedMotion()` 与并发粒子上限，补测试。
- **M2：`ui/InspectorPanel.tsx` 收编 + 清理死包装/去重 `cooldownProviderSet` + Phase 36 4a/4b**
  - 新建 `ui/InspectorPanel.tsx` 收编 `ContextDrawer` & `NodeDetailDrawer`（同步迁 `GuidedWorkbench.tsx` 两处调用）；
  - 删 `GuidedDecisionModal` 死包装、去重 `GuidedFailedBanner`、4 处 `cooldownProviderSet` 迁入 `providerQuota.ts`；
  - 落 Phase 36 4a（`NodeModelEditor` 首开预拉 preview + `reviewSeparation.ts` 双语原因码）与 4b（`web_server.py` 强制对象型 `expected_workspace` + 收紧 `client.ts`）。
- **M3：`BottomDock` 主行动与未读跟随 + 首屏懒加载压包至 `<= 560 KB` + 全量五联验收**
  - 完善 `BottomDock` 主行动与未读跟随；按需 `React.lazy()` 拆分首屏非必需重型视图压低主包 gzip `<= 560 KB`；
  - 跑齐 `gen_studio_locations.py --check`、`typecheck`、`vitest`、`vite build --configLoader runner`、`size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 560000` 与 `run_wsl_regression.py --milestone`。

## 5. 验收条件（AC01–AC08）

- **AC01**：`BatonEdge` 在 `useReducedMotion()` 为真或非运行态下完全停用 `<animateMotion>`，并发流动粒子数有上限且有单测覆盖。
- **AC02**：`ui/InspectorPanel.tsx` 具备 44px 统一头、默认 `380px` 可拖拽（`320–480px`）与双击复位记忆、CSS 容器查询 `< 900px` 退化为底部 Sheet；`ContextDrawer` 与 `NodeDetailDrawer` 及 `GuidedWorkbench` 施工/签收两处调用均已收编。
- **AC03**：`GuidedDecisionModal.tsx` 死包装已退役；4 处 `cooldownProviderSet` 已统一收敛至 `providerQuota.ts`；`GuidedFailedBanner` 重复横幅已去重。
- **AC04（P36-4a）**：`NodeModelEditor` 可编辑节点首次打开即预拉 `/node-models/preview`（带请求序号防竞态），`reviewSeparation.ts` 按原因码输出中英文双语禁用文案。
- **AC05（P36-4b）**：`web_server.py` `_preview_node_models` 拒绝字符串型 `expected_workspace` 并统一校验对象型 `path + generation`；`client.ts` 类型收紧且前后端测试通过。
- **AC06**：`BottomDock` 主行动与未读跟随正常，无回归。
- **AC07**：`python scripts/size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 560000` 通过；`web_server.py` 与 `engine.py` 净增均 `<= 200` 行；不新增超 1,500 行生产文件。
- **AC08**：前端五联检查与 `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone` 全绿。
