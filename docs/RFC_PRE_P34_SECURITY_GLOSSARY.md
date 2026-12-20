# VibeBaton Studio · 前置修补期（安全边界闭合与术语库正文按需读取）

**RFC v1.0 · Phase 34a 开工前的独立前置交付**

基线为本地 `main` 与 `origin/main` 同步提交 `62e280e9`。本期完成 Phase 34 RFC 联合会审（Claude Fable 5.2 Medium 与 GPT 6.3 Astra XHigh）及术语库按需读取评估中确认的三项高收益前置工作：闭合恢复写入接口的桌面端鉴权缺口、防止离开旧页面时误推进新工作区的晨报阅读游标、以及将 229 条术语库正文（约 336 KB 源码）从首屏同步主包拆出改为按需异步加载。

## Goals

1. 闭合 `SAFE-002`：`POST /api/runs/{id}/recovery` 仅允许本机桌面会话执行，已认证远端会话保持 `GET` 只读预览。
2. 闭合 `UI-003`：`POST /api/briefing/seen` 支持可选 `expected_workspace` 并在服务端锁内校验，前端 `markBriefingSeen` 与 `recordBriefingLeave` 携带当前工作区身份，避免离开旧页面推进新工作区游标。
3. 完成「速赢批第二刀」：把六个术语分类模块的正文（`ai.ts`、`engineering.ts`、`errors.ts`、`git.ts`、`vibebaton.ts`、`web_http.ts`）改为按需动态 `import()`，保留轻量同步索引供术语匹配与高亮，使首屏同步 JS gzip9 从 `682,639` 字节显著下降至 `≤ 590,000` 字节（预期约 `567,000` 字节）。

## Constraints

本期不新增任何 npm 依赖，不改动历史运行、主工作区未提交文件或预算脚本默认值，只在当前分支和隔离工作树内完成。

### 动态体量与包体积预算

- **代码基线（`main@62e280e9`）**：生产 `160,634` 行，测试 `203,660` 行，合计 `364,294` 行；首屏同步 JS gzip9 为 `682,639` 字节。
- **动态预算（用户 2026-12-20 确认）**：目标净增 `≤ 0`，机器硬限 `+300`（`python scripts/size_budget.py --base 62e280e9 --max-net-total 300`）；`web_server.py` 与 `engine.py` 单期各净增 `≤ 200` 行；无新增 `> 1,500` 行的生产文件。
- **首屏主包目标**：`web/dist` 首屏同步 JS gzip9 `≤ 590,000` 字节（较 `682,639` 字节净降 `≥ 92,639` 字节）。禁止通过删除术语条目、删减双语文案、删断言或压行达标。
- **轻量索引约束**：严禁手写第二份完整术语清单；若生成或抽取轻量索引（仅含同步匹配所需元数据：`id`、`term`、`aliases`、`category`、`autoMatch`、`matchCase` 等，不包含 `oneLiner_*` / `plainExplain_*` / `example_*` / `whyItMatters_*` 等双语长正文），应保持极简并与分类模块严格一致（由现有测试或构建前校验守住）。

### 经验与安全约束

- **`SAFE-002`**：`GET /api/runs/{id}/recovery` 允许已认证远端会话只读访问，`POST /api/runs/{id}/recovery` 必须加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`，远端调用返回 HTTP `403` 与 `LOCAL_DESKTOP_ONLY` 且先丢弃请求体。不改变既有桌面端恢复行为。
- **`UI-003`**：`_post_briefing_seen` 接受可选字符串 `expected_workspace`，在 `self.server.config_lock` 内复用既有工作区匹配语义核验（与当前解析后的工作区路径或工作区身份一致），不匹配时返回 HTTP `409` 与 `WORKSPACE_CHANGED` 且不写入游标；缺省未传时保持向后兼容。`client.ts` 中 `markBriefingSeen` 与 `recordBriefingLeave` 发送当前工作区标识（无可靠工作区标识时不盲发空对象推进游标或保留现有安全回退并在单测覆盖）。
- **`ENG-006` / 测试入口**：Python 全量回归一律使用 `scripts/run_wsl_regression.py --milestone`，定向测试使用 `scripts/run_tests_parallel.py <module>`（Windows 默认走 WSL2 加速，遵从用户高级开关）。
- **前端契约守卫**：保持 `glossary.test.ts` 的 `≥ 220` 词与 `related` 连通性检查，保持 `tokensContract.test.ts`、`i18n.test.ts`、`RecoveryDialog.test.tsx` 与 `termLens.test.ts` 全部通过。禁止新增裸 `focus:outline-none` 或 `< 12px` 字号；英文文案纯 ASCII，不出现 `/opencode/i` 字样。

### 必须保证

1. 远端会话对 `POST /api/runs/{id}/recovery` 返回 `403` 且不触发任何锁内写操作或守护进程启动；远端对 `GET /api/runs/{id}/recovery` 仍可只读获取计划。
2. 切换工作区后旧页面的 `POST /api/briefing/seen`（携带旧 `expected_workspace`）返回 `409` 且不修改新工作区的阅读游标；同工作区正常推进游标，省略 `expected_workspace` 的旧调用方仍兼容。
3. 首屏同步 JS 产物不再静态打包六个术语分类模块的正文（`oneLiner_*`、`plainExplain_*`、`example_*` 等）；`web/dist` 首屏同步 JS gzip9 `≤ 590,000` 字节。
4. 术语高亮（`matcher.ts`、`allocate.ts`、`Term.tsx`）与命令面板术语搜索（`palette/registry.ts`）仍可正常匹配全部术语；打开 `GlossaryDrawer`、`Term` 悬停/详情、`OfflineGuide` 或执行全文搜索时按需异步加载对应正文，加载失败有优雅降级且不崩溃。
5. `glossary.test.ts`、`termLens.test.ts`、`GlossaryDrawer.test.ts`、`OfflineGuide.test.ts` 与全部前后端回归全绿。

### 只需接受

1. 首次打开术语抽屉或首次加载术语正文时允许出现短暂异步加载态（但应避免闪烁并缓存已加载分类，不重复请求）。
2. 首屏压低到约 `567 KB` 后不强求单靠本期压到 `500 KB` 以下（剩余减量留给后续独立优化）。
3. `web/src/data/glossary/*.ts` 六个分类源文件本身保留完整 229 条双语内容，仅改变导入与打包边界。

## Milestones

本期仅设 1 个里程碑（M1），内部拆分为互不重叠的后端安全修补、前端术语库异步化与定向回归收口三项工作，一次性通过五道门禁验收。

### M1 · 安全边界修补与术语库正文按需读取

1. **后端安全与游标隔离（`src/vibebaton/web_server.py`、`web/src/api/client.ts` 及对应单测）**
   - 将路由表 `("GET", ..., "_run_recovery")` / `("POST", ..., "_run_recovery")` 拆分为 `_get_run_recovery` 与 `_post_run_recovery`；将 `_post_run_recovery` 加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`，同步更新 `_RUN_ROUTE_HANDLERS`（或对应集合）与 `tests/test_web_auth.py`、`tests/test_web_recovery.py`。
   - 扩展 `_post_briefing_seen` 支持可选 `expected_workspace`，在 `config_lock` 内核验，不匹配返回 `409 WORKSPACE_CHANGED`；同步更新 `web/src/api/client.ts` 的 `markBriefingSeen` 与 `recordBriefingLeave` 发送当前工作区标识，并补充前后端定向反例测试。
2. **前端术语库按需读取（`web/src/data/glossary.ts` 及 7 个消费模块与测试）**
   - 保留 `manifest.ts` 作为顺序/ID 单一来源；拆分轻量同步元数据索引与异步分类正文加载器（`loadGlossaryCategory` / `loadGlossary` / `searchGlossaryAsync` 或等效简洁 API，并缓存 Promise 避免重复请求与竞态）。
   - 更新 `matcher.ts`、`allocate.ts`、`Term.tsx`、`termContent.ts`、`palette/registry.ts`、`GlossaryDrawer.tsx`、`OfflineGuide.tsx` 等全部消费处，移除对 6 个分类正文的同步静态 import，确保 Vite 构建把正文打进独立按需 chunk。
   - 更新相关单测，保留全部 `≥ 220` 词、别名排序与 `related` 连通性断言。
3. **测试收口与门禁验收**
   - 补充并运行 `test_web_auth`、`test_web_recovery`、`test_briefing_api`（若存在）及全部受影响前端测试；核对首屏主包 gzip9 与 `size_budget.py`。

## Verification & Acceptance Criteria

1. **AC01　恢复写入桌面限制（`SAFE-002`）。** 隔离测试验证：已配对远端会话调 `GET /api/runs/{id}/recovery` 正常返回只读计划；调 `POST /api/runs/{id}/recovery` 返回 `403 LOCAL_DESKTOP_ONLY` 且无任何受理事件写入；本机桌面会话 `GET`/`POST` 均保持原行为。
2. **AC02　晨报游标工作区校验（`UI-003`）。** 服务端测试覆盖：匹配 `expected_workspace` 返回 `200` 并推进游标；不匹配返回 `409 WORKSPACE_CHANGED` 且游标文件零修改；省略该字段保持向后兼容；非法类型返回 `400`。前端 `client.ts` 测试验证 `markBriefingSeen` 与 `recordBriefingLeave` 携带当前工作区标识。
3. **AC03　术语库异步拆分与首屏瘦身。** `npm --prefix web run build -- --configLoader runner` 成功产出独立术语正文 chunk；主入口同步 JS 经 gzip9 压缩后 `≤ 590,000` 字节（较基线 `682,639` 字节净降 `≥ 90 KB`），且主同步 chunk 内不再内嵌 229 条术语的 `plainExplain_*` / `example_*` 长正文。
4. **AC04　术语功能完整性与无竞态。** `glossary.test.ts` 验证全部 ≥ 220 条术语及 `related` 连通性；术语自动高亮、命令面板搜索、术语抽屉、离线向导与 `Term` 详情弹窗在异步加载后均正常展示且支持缓存；快速切换搜索/语言或模拟加载失败时无未捕获异常、不串写过期结果。
5. **AC05　质量、契约与动态预算。** 五道正式门禁全部通过；`python scripts/size_budget.py --base 62e280e9 --max-net-total 300` 通过（目标 `≤ 0`，若在 `1..300` 之间须在里程碑审核与终审确认无冗余）；`web_server.py` 与 `engine.py` 各净增 `≤ 200` 行；无新增 `> 1,500` 行生产文件。

里程碑审核按顺序运行以下命令，开发与任务内只跑定向验证。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

终审由宿主运行 `python scripts/size_budget.py --base 62e280e9 --max-net-total 300` 并核对 `web/dist` 首屏同步 JS gzip9 `≤ 590,000` 字节。回退方式：在隔离工作树 `git revert` 本次合并提交，保留用户设置与历史运行数据，不改主工作区未提交文件。
