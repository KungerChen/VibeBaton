# Master RFC — Step 9 (`UI-P4`)：终审签收页、延迟 Diff 防串运行与 `web_server.py` 兼容补丁拔除

## 1. 背景与目标

依据 `docs/design/TRI_REVIEW_DECISIONS_20261218.md` 第四、五、六、七节与 `docs/design/studio_redesign_ai_execution_plan.md` 阶段 6，本阶段交付 **Step 9 (`UI-P4`)**：

1. **终审签收页「判词 → 证据 → 变更」骨架与长报告进 `InspectorPanel / Sheet`（M1）**：
   - 重整 `GuidedSignOffPanel.tsx` 为清晰的「判词（Verdict）→ 证据（Evidence）→ 变更（Changes）」三段骨架，保留并展示 Phase 36 异构审核豁免标注（`review_separation_waived`）；
   - 将长战报正文 / 详单抽离进 `InspectorPanel` / `Sheet` 展示，保持主签收面紧凑可读；
   - 合并战报与 `SignoffDiffViewer.tsx` 之间重复的文件操作/路径格式化代码，精简 `GuidedSignOffPanel.tsx`（当前 1,883 行，目标明显瘦身）。
2. **`signoffAnnotations.ts` 扩展未提交编辑恢复缓冲区 + 修复 `MobileWorkbench.tsx` 延迟 Diff 串运行（M1）**：
   - 在 `web/src/components/guided/signoffAnnotations.ts` 中扩展未提交编辑恢复缓冲区（草稿按 `(workspace, runId)` 隔离持久与安全恢复）；
   - 修复 `web/src/components/guided/MobileWorkbench.tsx`（原 `:210-254`）按需拉取 Diff 时的跨运行竞态：用请求序号 + 当前 `runId` 守卫响应，切换运行后迟到的 Diff 响应一律丢弃，补单测。
3. **后端 `report.py` 预加载行参数 + 安全拔除 `web_server.py:134-188` 兼容补丁（M2）**：
   - 在 `src/vibebaton/report.py:786-803` 的 `compute_run_telemetry` 增加可选预加载关键字参数（`run`、`milestones`、`tasks`、`events`），传入时跳过重复 SQLite 查询；
   - 更新 `src/vibebaton/web_server.py` 内部调用点（如 `_get_runs`、快照序列化）改为传预加载关键字参数；
   - 同步更新 `tests/test_panel_trace_api.py:664-675`（改用现行签名）后，**彻底拔除 `src/vibebaton/web_server.py:134-188`** 的 `_compute_run_telemetry_compat` 与 `_export_sanitized_case_compat` monkey-patch（净减 ~55 行）。
4. **首屏主包压至 `<= 510 KB`（M2）**：
   - 将首屏非必需的重型模块（如 `GuidedLiveCanvas` / `@xyflow/react`、`BottomDock`、`ContextDrawer` 等）改为 `React.lazy()` 按需加载，将 `vite build` 主 chunk gzip 从 `554 KB` 收口至 **`<= 510 KB`**。

## 2. 强制保留边界（严禁破坏）

- **保留**流体换肤与水声（`liquid-theme`）、Lab 导览与 `QuickStart`、6 个 `SETTINGS_SECTIONS` 分区、`ScopeBadge.tsx`、`--status-*` 色板、`tokensContract.test.ts`、`i18n.test.ts`（英文 100% 纯 ASCII、禁出现 `/opencode/i`、新键禁入 `guided.m3`、每屏最多 1 个主按钮且设置干净态为 0）。
- 严格执行 `python scripts/size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 510000`；`web_server.py` 净减；`engine.py` 净增 `0`；不新增超 1,500 行生产文件；不新增 npm 依赖。

## 3. 删除清单与预计释放行数（严守 `<= 0` 硬预算）

| 删除/去重项 | 预计释放生产行 | 预计释放测试行 |
| :--- | :---: | :---: |
| 拔除 `src/vibebaton/web_server.py:134-188` 两处兼容 monkey-patch | ~55 | ~10 |
| 合并 `GuidedSignOffPanel.tsx` 与 `SignoffDiffViewer.tsx` 重复文件操作/战报展开代码 | ~180 | ~60 |
| 精简剩余 `*.test.ts(x)` 本地 `function mount` 模板至 `testSupport/reactDom.ts`（按需抵消新测试） | — | ~180 |
| **预计释放合计** | **~235 行** | **~250 行** |

## 4. 建议里程碑拆分（2 个里程碑）

- **M1：终审签收页骨架、战报进 `InspectorPanel/Sheet`、文件操作去重、`signoffAnnotations` 草稿恢复与 `MobileWorkbench` Diff 防串运行**
  - 重整 `GuidedSignOffPanel.tsx` 为「判词 → 证据 → 变更」，长报告进 `InspectorPanel` / `Sheet`，保留 Phase 36 豁免标注；
  - 合并战报与 `SignoffDiffViewer` 重复文件操作；
  - 扩展 `signoffAnnotations.ts` 未提交编辑恢复缓冲区，修 `MobileWorkbench.tsx` 延迟 Diff 串运行并补单测。
- **M2：后端 `report.py` 预加载参数 + 拔除 `web_server.py:134-188` + 主包压至 `<= 510 KB` + 全量五联验收**
  - `report.py` 支持预加载行参数，更新 `web_server.py` 调用点与 `tests/test_panel_trace_api.py`，安全拔除 `web_server.py:134-188` 补丁；
  - 懒加载 `GuidedLiveCanvas`（及按需 `BottomDock` / `ContextDrawer`）将主包 gzip 压至 `<= 510 KB`；
  - 全量门禁与 `size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 510000`、`run_wsl_regression.py --milestone` 通过。

## 5. 验收条件（AC01–AC07）

- **AC01**：`GuidedSignOffPanel` 按「判词 → 证据 → 变更」清晰呈现，长报告通过 `InspectorPanel` / `Sheet` 展示，Phase 36 豁免标注保留，战报与 Diff 文件操作重复代码已合并。
- **AC02**：`signoffAnnotations.ts` 支持未提交编辑恢复缓冲区并按工作区/运行隔离；`MobileWorkbench.tsx` 切换运行后迟到的 Diff 响应被正确丢弃，有回归单测。
- **AC03**：`report.compute_run_telemetry` 支持预加载行参数；`web_server.py:134-188` 兼容 monkey-patch 已彻底删除；`test_panel_trace_api.py` 与相关后端测试全部通过。
- **AC04**：`python scripts/size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 510000` 通过；`web_server.py` 净减，`engine.py` 零改动，无新增超 1,500 行生产文件。
- **AC05**：前端四联检查（`gen_studio_locations.py --check`、`typecheck`、`vitest`、`vite build --configLoader runner`）全绿，首屏主包 gzip `<= 510 KB`。
- **AC06**：Python 全量回归 `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone` 通过。
- **AC07**：保留边界全部完好（流体换肤与水声、Lab 导览与 `QuickStart`、6 个设置分区、`ScopeBadge`、`--status-*`、零新增 npm 依赖）。
