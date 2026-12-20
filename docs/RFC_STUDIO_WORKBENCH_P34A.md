# VibeBaton Studio · Phase 34a：通知、定位与收件箱晨报合一

**RFC v1.0 · 基线 `main@4aaf3f5f`（前置修补期已合入并推送，`.bootstrap-runner` 已更新）**

本期是 Phase 34（Studio 助手第一批）拆分为三小期（34a / 34b / 34c）后的第一期，聚焦「收到提醒 → 精准点进待办 → 看懂离开期间发生了什么 → 手机端透明签收」的闭环。后续 Phase 34b 负责共享只读查询层 `run_queries.py` 与运行级助手深读，Phase 34c 负责受控决策卡与恢复卡。

## Goals

1. **可行动的通知与安静时段（M1）**：统一收口所有失败路径的外部通知投递后置逻辑（事件即时落库，仅延迟外部投递至 `_after_run_failed` 诊断 / `auto_apply` 判定完毕），补齐安全的通知直达链接与最小版安静时段，并提供受 `UI-003` 与 `SAFE-002` 保护的 `[notifications]` 配置写回接口与设置页控件。
2. **手机端合入目标透明（#03）**：在 `RemoteAccessSettings.tsx` 与 `MobileWorkbench.tsx` 显式展示真实项目、运行、`base_ref` 目标分支与候选合并提交；签收提交携带 `reviewed_merge_sha` 并正确处理 `409` 目标漂移；旧运行目标不明时要求回桌面核对。
3. **通用决策定位协议（#05）**：修正 `hashRoute.ts:248` 暴露本机路径的问题，建立不含本机绝对路径、绑定工作区身份、`run_id`、`decision_id`（及可选 `policy_version`）的定位协议，打通通知、收件箱、晨报与命令面板四个入口，目标过期时绝不误展示同运行下另一待办的操作按钮。
4. **收件箱/晨报合一与双轮询消除（M2）**：提供合并的只读 Inbox+Briefing 快照接口（保持 `/api/inbox` 与 `/api/briefing` 向后兼容），消除 `App.tsx` 的 5 秒双轮询；将 `OvernightBriefingDialog` 并入 `DecisionInbox` 的「离开期间」分区并删除旧弹窗三件套；将 `BriefingRunBlock.tsx:78` 裸 `fetch` 迁入 `BatonApiClient`；在暂停态展示统一修复窗口提供的在途审核信息（#09）；并收口前置修补审查建议 #1（晨报已读遇 `409 WORKSPACE_CHANGED` 时刷新工作区身份）。

本期不做：共享只读查询层 `run_queries.py`、助手深读工具与运行级对话（留 Phase 34b）；助手决策卡与恢复卡（留 Phase 34c）；到点补发定时器；远端权限扩大；「以后不用再问」免确认开关。

## Constraints

本期改动全部在隔离工作树 `D:\Projects\VibeBaton-wt-p34a`（分支 `feat/phase34a-notify-inbox`）中完成，零新增外部依赖，不改动主工作区未提交文件、历史运行记录、预算脚本默认值或已确认的门禁命令。

### 基线与动态体量预算

- **代码基线（`main@4aaf3f5f`）**：生产代码 `160,759` 行，测试代码 `203,818` 行，合计 `364,577` 行；`web_server.py` `8,015` 行，`engine.py` `5,328` 行，`assistant_tools_run.py` `1,824` 行，`notifier.py` `309` 行；首屏同步 JS gzip9 为 `565,201` 字节。
- **动态预算（用户已批准）**：目标净增 `≤ +500` 行，机器硬限 `+1,000` 行（`python scripts/size_budget.py --base 4aaf3f5f --max-net-total 1000`）；若落在 `+501..+1,000` 须在里程碑审核与终审确认无冗余膨胀。
- **超长文件与主包限制**：`web_server.py` 与 `engine.py` 单期各净增 `≤ 200` 行；不新增超过 `1,500` 行的生产文件；`web/dist` 首屏同步 JS gzip9 `≤ 595,000` 字节。
- **抵消减量来源**：将 `OvernightBriefingDialog` 并入 `DecisionInbox` 后，迁移有效断言至 `DecisionInbox.test.ts` 并删除 `OvernightBriefingDialog.tsx`（170 行）、`OvernightBriefingDialog.css`（约 5.3 KB）与 `OvernightBriefingDialog.test.ts`（约 43.7 KB）。严禁通过删断言、压行或跳过失败达标。

### 安全、权限与经验库约束

- **`UI-003`（跨工作区隔离）**：`PUT /api/notifications/settings`（或等效写回端点）必须在 `self.server.config_lock` 内校验 `expected_workspace`，不匹配返回 `409 WORKSPACE_CHANGED` 且零写入；前端在 `App.tsx` 晨报已读收到 `409 WORKSPACE_CHANGED` 时调用 `assistantStore.refreshWorkspaceInfo()` 刷新本页工作区身份；所有合并快照与 `BriefingRunBlock` 请求必须丢弃跨工作区或过时响应。
- **`SAFE-002`（桌面专属与远端鉴权）**：`[notifications]` 配置写回接口必须加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`，远端会话返回 `403 LOCAL_DESKTOP_ONLY` 且先丢弃请求体。手机端签收（#03）不得扩大远端权限，继续受配对会话鉴权与远端终审开关限制。
- **`ENG-005`（进程锁交接）**：延迟外部通知投递不得长期持有执行锁；`_after_run_failed` 诊断与 `auto_apply` 仍在执行锁外运行。
- **`UI-002` / `ENG-009` / `GIT-003`**：前端不将未加载或请求失败误缓存为空成功状态；不把临时脚本或测试日志提交入库；隔离运行与门禁清理临时工作树。
- **前端与文案契约**：新增文案严格保持中英文键对称，英文纯 ASCII，不出现 `/opencode/i` 字样，不新增裸 `focus:outline-none` 或低于 `12px` 的字号，每屏最多 1 个主按钮，设置页干净态保持 0 主按钮，保持 `tokensContract.test.ts`、`i18n.test.ts`、`gen_studio_locations.py --check` 全部通过。
- **测试入口规范**：Python 全量回归一律使用 `scripts/run_wsl_regression.py --milestone`，定向测试使用 `scripts/run_tests_parallel.py <module>`（Windows 默认走 WSL2 加速）。

### 必须保证

1. `human_attention_required` 事件仍即时写入事件库供 Studio/SSE/收件箱感知；仅外部投递（`notifier.notify`）对失败路径延迟至 `_after_run_failed` 诊断与 `auto_apply` 判定完毕（`auto_apply` 成功转入恢复时不发外部 `failed` 通知；诊断超时或异常时仍发兜底 `failed` 通知且不含虚假建议）。
2. 覆盖全部失败路径（`_fail_milestone` `engine.py:2758`、RFC 缺失 `2543`、未捕获异常 `2737`、规划失败 `3107` 及既有的无人值守延迟 `2438-2451`），尽量将判定/调度辅助抽入 `notifier.py` 或小辅助模块，确保 `engine.py` 净增远低于 `+200` 行。
3. 通知直达链接（`deep_link`）绝不包含本机绝对路径、密钥、配对码或写操作副作用；无可用 Studio 地址时仅含 `run_id` 与相对路由，不发死链。
4. 安静时段（支持跨午夜区间与本地/配置时区）仅静默非紧急类别（`ready_for_final_gate`、`long_cooldown`）；绝不静默 `waiting_human`、需人工介入的 `failed`、`paused` 与 `limit_warning`。前后端（`notifier.py` 与 `web/src/engine/attentionAlerts.ts`）判定口径一致，不创建到点补发定时器。
5. 决策定位协议与 `hashRoute.ts:248` 不再向 URL 哈希写入原始本机 `workspacePath`（改用安全工作区标识或相对作用域，并兼容读取旧链接时安全降级）；绑定 `(workspace_id/generation, run_id, decision_id, policy_version?)`；目标已处理、策略版本变化或切工作区时显式提示过期，绝不呈现同运行下另一待办的可执行按钮。
6. `App.tsx` 不再存在 `getInbox` + `getBriefing` 5 秒双轮询；`OvernightBriefingDialog.tsx`、`OvernightBriefingDialog.css`、`OvernightBriefingDialog.test.ts` 已删除且仓库内无残留引用；`BriefingRunBlock.tsx` 不再包含裸 `fetch(`。

### 只需接受

1. 安静时段被静默的通知保留在收件箱与晨报中，不做后台定时补发。
2. 既有 `/api/inbox` 与 `/api/briefing` 端点继续保留只读兼容，新增合并只读接口（或同构快照）供 `App.tsx` 单次轮询使用。
3. 远端旧运行若服务端无法确定真实 `base_ref` 或候选提交，手机端仅提示回桌面核对并禁用直接批准，不尝试前端猜测分支名。
4. 验收以隔离副本、模拟通知通道、真实 HTTP/DOM 测试与自动化门禁为准，不向用户真实外部群发送 Webhook 消息。

## Milestones

按依赖拆分为两个里程碑（M1 与 M2），均在 `feat/phase34a-notify-inbox` 上依次完成。

### M1 · 通知后置、安静时段、配置写回与 #03 / #05 协议

1. **失败通知外部投递后置与安全直达链接**（`src/vibebaton/notifier.py`、`src/vibebaton/engine.py`、`src/vibebaton/config.py` 及对应单测）
   - 在 `config.py` 的 `NotificationSettings` 增加安静时段配置字段（开关、起止 `HH:MM`、时区可选默认本地）及诊断等待上限字段（若需）。
   - 在 `notifier.py` 新增纯函数：安全 `deep_link` 构造（严禁本机绝对路径、凭据、配对码，无地址时降级相对路由）、安静时段判定 `is_quiet_hours`（支持跨午夜与 `ZoneInfo`，出错回退非静默以免吞掉紧急告警）、以及 `should_notify` 的安静时段约束（豁免 `waiting_human`、`failed`、`paused`、`limit_warning` 与 `test`）。
   - 在 `engine.py` 统一失败路径：即时落库 `human_attention_required` 事件，延迟外部投递至 `_after_run_failed` 诊断 / `auto_apply` 收尾；覆盖 `2438-2451`、`2543`、`2737`、`2758`、`3107` 全部失败入口；诊断失败/超时兜底投递，`auto_apply` 成功转入恢复时跳过外部 `failed` 投递；保持 `engine.py` 简洁紧凑。
2. **`[notifications]` 配置读写接口与设置页**（`src/vibebaton/web_server.py`、`web/src/api/client.ts`、`web/src/components/settings/Notifications.tsx`、`web/src/engine/attentionAlerts.ts`、`web/src/i18n/messages.ts`）
   - 新增 `GET /api/notifications/settings` 与 `PUT /api/notifications/settings`（`PUT` 加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`，并在 `config_lock` 内校验 `expected_workspace`，复用现有 TOML 写回规则）。
   - 将安静时段判定口径同步给 `attentionAlerts.ts` 浏览器通知提醒（通过 API 下发的设置字段驱动），避免前后端不一致。
   - 扩展 `Notifications.tsx` 支持编辑安静时段与通知偏好，保持干净态 0 主按钮与现有测试按钮契约。
3. **易用性 #03（手机端合入目标透明）**（`web/src/components/settings/RemoteAccessSettings.tsx`、`web/src/components/guided/MobileWorkbench.tsx`、`web/src/i18n/messages.ts` 及单测）
   - 手机签收卡片显式展示真实项目名、运行编号、服务端 `base_ref` 目标分支与候选合并提交（短 SHA）。
   - 批准按钮写明目标分支，提交时携带 `reviewed_merge_sha`，收到 `409` 目标漂移时刷新并提示核对，不自动重试。
   - 旧运行缺乏目标信息时提示回桌面核对并禁用远端批准；同步完善 `RemoteAccessSettings.tsx` 说明文案（中英双语一致）。
4. **易用性 #05（通用决策定位协议）**（`web/src/lib/hashRoute.ts`、`web/src/lib/locationLanding.ts` 及单测）
   - 修正 `hashRoute.ts:248` 生成哈希时不再写入原始本机 `workspacePath`，改为不含路径的安全工作区标识或相对作用域，解析端兼容旧格式时安全校验。
   - 定义决策定位对象与解析规则，绑定 `(workspace, run_id, decision_id, policy_version?)`，提供统一的过期状态判别（已处理、策略版本变更、工作区切换）供 M2 与后续 Phase 34c 复用。

### M2 · 合并 Inbox/Briefing、晨报并入收件箱与 #05 / #09 接入

1. **合并只读快照接口与消除 5 秒双轮询**（`src/vibebaton/web_server.py`、`web/src/api/client.ts`、`web/src/App.tsx` 及单测）
   - 新增合并只读端点（如 `GET /api/inbox-briefing` 或同构响应）一次返回 `inbox` 与 `briefing`（严格只读：不推进游标、不清理执行锁）；保留 `/api/inbox` 与 `/api/briefing` 兼容。
   - `App.tsx` 将 `getInbox` + `getBriefing` 5 秒双轮询合并为单次请求并带工作区代次/序号过期防护；在 `markBriefingSeen` 遇 `409 WORKSPACE_CHANGED` 时调用 `assistantStore.refreshWorkspaceInfo()`（前置修补审查建议 #1）。
2. **`BriefingRunBlock.tsx` 迁移与 `OvernightBriefingDialog` 并入 `DecisionInbox`**（`web/src/components/guided/BriefingRunBlock.tsx`、`DecisionInbox.tsx/.css/.test.ts`、`App.tsx`、`web/src/components/palette/*` 及删除旧弹窗三件套）
   - 将 `BriefingRunBlock.tsx:78` 裸 `fetch(path)` 改为调用 `BatonApiClient`，补齐并发切工作区/请求过期丢弃逻辑。
   - 在 `DecisionInbox.tsx` 内新增「离开期间」分区，完整保留离开游标时间、过夜统计、`BriefingRunBlock`、标记已读操作与 `ApprovalActivity` 入口；迁移 `OvernightBriefingDialog.test.ts` 中全部有效断言至 `DecisionInbox.test.ts` 后，删除 `OvernightBriefingDialog.tsx`、`OvernightBriefingDialog.css`、`OvernightBriefingDialog.test.ts`，清理全仓残留引用。
3. **接入 #05 决策定位与 #09 暂停态在途审核信息**（`DecisionInbox.tsx`、`BriefingRunBlock.tsx`、`palette/*`、`GuidedWorkbench.tsx`、`web_recovery.py` 如需透出只读字段）
   - 从通知跳转、收件箱、晨报「离开期间」分区与命令面板打开具体决策时统一走 #05 定位协议；目标已处理、策略版本变更或工作区切换后显式显示过期提示，绝不呈现同运行下另一待办的可执行按钮。
   - 暂停态运行复用统一修复窗口（`web_recovery.py` 或快照只读信息）展示在途独立审核状态（#09），不误导用户以为后台审核已停止。

## Verification & Acceptance Criteria

1. **AC01　失败通知即时落库与外部投递后置。** 单测覆盖 `auto_apply` 自救成功（事件落库但跳过外部 `failed` 投递）、诊断完成（投递带建议）、诊断超时/异常（兜底投递不含虚假建议），并覆盖 RFC 缺失、未捕获异常、`_fail_milestone`、规划失败及无人值守路径。
2. **AC02　安全直达链接与安静时段。** 载荷在有/无 Studio 运行时地址时均正确降级，不含本机绝对路径、密钥或配对码；安静时段覆盖跨午夜与不同时区，`ready_for_final_gate`/`long_cooldown` 被静默，而 `waiting_human`/`failed`/`paused`/`limit_warning` 照常送达；`notifier.py` 与 `attentionAlerts.ts` 判定一致，无补发定时器。
3. **AC03　通知设置写回与权限边界。** `PUT` 配置写回在 `config_lock` 内校验 `expected_workspace`（不匹配返回 `409 WORKSPACE_CHANGED` 且零修改），远端调用返回 `403 LOCAL_DESKTOP_ONLY` 且先丢弃请求体；`Notifications.tsx` 支持配置安静时段并保持干净态 0 主按钮。
4. **AC04　手机端合入目标透明（#03）。** `RemoteAccessSettings.test.ts` 与 `MobileWorkbench.test.ts` 覆盖 `main`、自定义 `base_ref`、候选提交展示、`reviewed_merge_sha` 传递、`409` 目标漂移处理、旧运行目标不明禁止批准以及权限关闭场景，中英文文案一致。
5. **AC05　通用决策定位协议（#05）。** `hashRoute.ts` 不再向哈希写入原始本机 `workspacePath`；同一运行下存在 A、B 两条待办时，通知、收件箱、晨报与命令面板点选 B 均直接定位 B；B 已处理、策略版本变更或工作区切换后显式提示过期且零误提交/零误展示 A 的操作按钮。
6. **AC06　合并快照与双轮询消除。** 合并只读接口前后晨报游标与执行锁零变化，既有 `/api/inbox` 与 `/api/briefing` 兼容；`App.tsx` 不再存在 `getInbox`+`getBriefing` 5 秒双轮询；`BriefingRunBlock.tsx` 无裸 `fetch(` 且丢弃过期响应；晨报已读遇 `409` 触发 `refreshWorkspaceInfo()`。
7. **AC07　晨报并入收件箱与暂停态在途审核（#09）。** `DecisionInbox`「离开期间」分区完整保留离开游标、过夜统计、`BriefingRunBlock`、标记已读与 `ApprovalActivity`；`OvernightBriefingDialog.tsx/.css/.test.ts` 已删除且无残留引用；暂停态运行正确展示在途审核信息。
8. **AC08　质量、体量与包体积门禁。** 五道正式门禁全部通过；`python scripts/size_budget.py --base 4aaf3f5f --max-net-total 1000` 通过（目标 `≤ +500`，上限 `+1,000`）；`web_server.py` 与 `engine.py` 各净增 `≤ 200` 行；无新增 `> 1,500` 行生产文件；`web/dist` 首屏同步 JS gzip9 `≤ 595,000` 字节；中英文键对称且无违反 `tokensContract`。

里程碑审核按顺序运行以下命令，开发与任务内只跑定向验证。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

终审由宿主运行 `python scripts/size_budget.py --base 4aaf3f5f --max-net-total 1000` 并核对首屏同步 JS gzip9 `≤ 595,000` 字节。回退方式：在隔离工作树 `git revert` 本次合并提交，保留用户配置、事件历史与主工作区未提交文件。
