# Master RFC — Step 7 (`UI-P1b`)：44px 单行顶栏、命令面板去重与设置中心轻量收口

## 1. 背景与目标

依据 `docs/design/TRI_REVIEW_DECISIONS_20261218.md` 第二、四、五、六、七节与 `docs/design/studio_redesign_ai_execution_plan.md` 阶段 3 / 阶段 9，本阶段交付 **Step 7 (`UI-P1b`)**：

1. **44px 单行顶栏与溢出菜单**：将 `HeaderBar` 收敛为 44px 单行不换行顶栏；右侧使用 28px 无框图标按钮（复用 `ui/IconButton` / `ui/Tooltip`），窄视口下将次级入口收进新建的 `web/src/components/ui/OverflowMenu.tsx`（基于 `ui/Menu`）。
2. **`CommandPalette` 去除 6 个重复偏好开关**：删除 `palette/registry.ts:207-258` 中与设置中心重复的 6 个偏好开关（`switch.termLens`、`switch.theme`、`switch.language`、`switch.sound`、`switch.motion`、`switch.typewriter`），同步清理 `App.tsx:801-818` 的 `prefs` / setter 传递与 `palette.test.ts` 对应旧测试（保留 `switch.assistant` 与所有导航/操作命令）。
3. **设置中心轻量收口与 `ScopeBadge` 图标化**：
   - 维持全部 **6 个 `SETTINGS_SECTIONS` 路由分区**（`preferences / notifications / providers / assistant / project / data`），在左侧导航增加「本机与连接 / 当前项目与数据」两级视觉组头（不虚构「团队」段），标记 `aria-current="page"`；保持干净态 0 主按钮；运行中项目设置改为非阻塞提示「修改将在下次发车生效」。
   - 保留 `web/src/components/settings/ScopeBadge.tsx`（继续服务 `SettingsLayout` 与 `ConfirmCard.tsx`），升级为「`16px` `lucide-react` 图标 + `Tooltip` + `.sr-only` + `data-scope`」。
4. **首屏主包瘦身（gzip `<= 590 KB`）**：将 `GlossaryDrawer` 改为 `React.lazy()` 按需加载（与 `SettingsCentre` / `CommandPalette` 一致），剥离首屏不必要的同步导入，确保 `vite build` 主包 gzip `<= 590 KB`（当前基线 `600.91 KB`）。
5. **测试辅助去重（兑现 `<= 0` 硬预算）**：在 `web/src/testSupport/reactDom.ts` 抽取共享 `mount` 辅助函数，并将至少 33 份前端测试文件中的重复本地 `function mount(...)` 模板代码收拢至该共享辅助。

## 2. 强制保留边界（严禁破坏）

- **保留**流体换肤与水声（`liquid-theme`）、Lab 气泡导览（`tour/*`）与 `QuickStartModal`、全部 6 个 `SETTINGS_SECTIONS` 分区、`ScopeBadge.tsx` 文件、`--status-*` 色板、`tokensContract.test.ts`、`i18n.test.ts`（英文 100% 纯 ASCII、禁出现 `/opencode/i`、新键禁入 `guided.m3`、每屏最多 1 个主按钮且设置干净态为 0）。
- **严禁**新增后端路由或改动 `web_server.py` / `engine.py`；严禁新增 npm 依赖。

## 3. 删除清单与预计释放行数（严守 `<= 0` 硬预算）

本阶段验收严格执行 `python scripts/size_budget.py --max-net-production 0 --max-net-total 0`（取消动态加预算）：

| 删除/去重项 | 预计释放生产行 | 预计释放测试行 |
| :--- | :---: | :---: |
| 删除 `palette/registry.ts` 6 个重复偏好开关、`PaletteContext.prefs` 与 `App.tsx` 传递 | ~105 | ~130 |
| 精简 `HeaderBar.tsx` / `HeaderBar.css` 冗余按钮文字与重复样式（接入 `IconButton`/`OverflowMenu`） | ~45 | — |
| 精简 `SettingsCentre.overlay.tsx` / `SettingsCentre.css` 与 `ScopeBadge.tsx` 旧文本徽标样式 | ~25 | — |
| 收拢 ≥33 份前端 `*.test.ts(x)` 本地 `function mount(...)` 至 `testSupport/reactDom.ts` | — | ~420 |
| **预计释放合计** | **~175 行** | **~550 行** |

## 4. 建议里程碑拆分（2 个里程碑）

- **M1：44px 顶栏 + `OverflowMenu` + `CommandPalette` 去重 + `GlossaryDrawer` 懒加载**
  - 新建 `web/src/components/ui/OverflowMenu.tsx`；改造 `HeaderBar.tsx/.css` 为 44px 单行与 28px 图标按钮；
  - 删 `CommandPalette` 6 个重复偏好开关（`registry.ts`、`App.tsx`、`palette.test.ts` 等关联测试）；
  - `App.tsx` 中 `GlossaryDrawer` 改 `React.lazy()` 按需加载，压低主包 gzip 至 `<= 590 KB`；
  - 补/更新 `HeaderBar`、`OverflowMenu`、`palette` 单元测试。
- **M2：设置中心轻量收口 + `ScopeBadge` 图标化 + 33 份测试 `mount` 收拢 + 全量验收**
  - `SettingsCentre.overlay.tsx` / `SettingsCentre.css` 左侧导航加「本机与连接 / 当前项目与数据」两级视觉组头、`aria-current="page"`、运行中非阻塞提示；
  - `ScopeBadge.tsx` 升级为 `16px` 图标 + `Tooltip` + `.sr-only` + `data-scope`（守住 `ConfirmCard.tsx` 与 `SettingsLayout.tsx`）；
  - 将 ≥33 份测试文件的重复 `mount` 辅助收拢至 `web/src/testSupport/reactDom.ts`；
  - 全部门禁与 `size_budget.py --max-net-production 0 --max-net-total 0` 达标。

## 5. 验收条件（AC01–AC08）

- **AC01**：`HeaderBar` 高度为 `44px` 单行不换行，右侧图标按钮统一 `28px`，`OverflowMenu.tsx` 基于 `ui/Menu` 工作正常且键盘/焦点/Escape 可用。
- **AC02**：`CommandPalette` 不再包含 6 个重复偏好开关（`switch.termLens/theme/language/sound/motion/typewriter`），`switch.assistant` 及全部导航命令照常可用，相关测试更新通过。
- **AC03**：设置中心保持全部 6 个路由分区（`preferences / notifications / providers / assistant / project / data`），具备「本机与连接 / 当前项目与数据」两级视觉组头与 `aria-current="page"`，干净态 0 主按钮，运行中显示非阻塞提示。
- **AC04**：`ScopeBadge.tsx` 保留并升级为 `16px` 图标 + `Tooltip` + `.sr-only` + `data-scope`，`SettingsLayout` 与 `ConfirmCard` 均正常渲染且无障碍语义完整。
- **AC05**：至少 33 份前端测试文件的本地 `mount` 辅助收拢至 `web/src/testSupport/reactDom.ts`，零测试削弱。
- **AC06**：`python scripts/size_budget.py --max-net-production 0 --max-net-total 0` 通过；不新增超 1,500 行生产文件。
- **AC07**：前端五联检查全绿：`python scripts/gen_studio_locations.py --check`、`npm.cmd --prefix web run typecheck`、`npm.cmd --prefix web test -- --run`、`npm.cmd --prefix web run build -- --configLoader runner`，且首屏主 chunk gzip `<= 590 KB`。
- **AC08**：Python 回归 `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone` 通过。
