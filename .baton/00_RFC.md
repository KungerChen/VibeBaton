# VibeBaton Studio · Phase 34c：受控决策卡、受控恢复卡与桌面安全收口

**RFC v1.0 · 基线 `main@2327a242`（Phase 34b 已合入并推送，`.bootstrap-runner` 已更新）**

本期是 Phase 34（Studio 助手第一批）拆分为三小期（34a / 34b / 34c）的最后一期，聚焦「助手可提出待决策处置卡与统一恢复方案卡（经确认后在原有锁事务内执行），彻底杜绝非重入锁死锁与隐式 `local_desktop=True` 放行，并明确排除 `/finalize` 终审批准/回退」。

## Goals

1. **无 handler 加锁助手函数与 `local_desktop` 显式传参（M1）**：抽出假设 `server._launch_lock` 与 `server.config_lock` 已持有的无 handler 执行函数（`_resolve_decision_locked` 与 `web_recovery.execute_recovery_locked`），避免从 `assistant_actions._confirm_locked` 回调时发生非重入锁死锁；移除 `assistant_actions.{confirm_card,refresh_card,dismiss_card}` 与 `web_assistant.post_card_{confirm,refresh,dismiss}` 的 `local_desktop: bool = True` 默认值，强制所有调用点显式传入。
2. **受控待决策卡（M2）**：注册 `resolve_decision`（自动暴露 `propose_resolve_decision`）用于处置运行中的开放决策（`approve` / `reject`），`local_desktop_only=True`，指纹绑定 `decision_id` 与 `policy_version`，严格排除 `READY_FOR_FINAL_GATE` 及一切 `/finalize` 终审批准/回退操作。
3. **受控恢复卡与远端桌面守卫（M2）**：注册 `execute_recovery`（自动暴露 `propose_execute_recovery`），严格复用 `web_recovery.py` 的 `{plan_id, expected_workspace}` 语义（`local_desktop_only=True`，绝不携带 `failure_round` 或换模型字段，指纹绑定 `plan_id`）；在工具描述中明确区分 `resume_run`（仅简单暂停续跑）与 `execute_recovery`（执行经核验的新鲜统一恢复方案）；核对远端 UI 恢复入口均禁用/隐藏 POST 执行按钮（收口前置修补期 Fable 备注 #3）。

本期不做：将 `/finalize` 批准或回退放入决策卡；在恢复卡中加入换模型或 `failure_round` 参数；向远端开放任何桌面专属写权限。

## Constraints

本期改动全部在隔离工作树 `D:\Projects\VibeBaton-wt-p34c`（分支 `feat/phase34c-controlled-cards`）中完成，零新增外部依赖，不改动主工作区未提交文件、历史运行记录、预算脚本默认值或已确认的门禁命令。

### 基线与动态体量预算

- **代码基线（`main@2327a242`）**：生产代码 `161,746` 行，测试代码 `204,158` 行，合计 `365,904` 行；`web_server.py` `8,029` 行，`engine.py` `5,335` 行，`assistant.py` `1,485` 行，`assistant_actions.py` `564` 行，`assistant_actions_run.py` `215` 行，`web_recovery.py` `309` 行。
- **动态预算（用户已批准）**：目标净增 `≤ +500` 行，机器硬限 `+1,000` 行（`python scripts/size_budget.py --base 2327a242 --max-net-total 1000`）。
- **超长文件与主包限制**：`web_server.py` 与 `engine.py` 单期各净增 `≤ 200` 行；`assistant.py` 保持 `< 1,500` 行；不新增超过 `1,500` 行的生产文件；`web/dist` 首屏同步 JS gzip9 `≤ 595,000` 字节。

### 安全、权限与经验库约束

- **`SAFE-002`（桌面专属写操作）**：`resolve_decision` 与 `execute_recovery` 均须标记 `local_desktop_only=True`，远端调用 `confirm_card`/`refresh_card`/`dismiss_card` 一律返回 `403 LOCAL_DESKTOP_ONLY`；移除 `local_desktop: bool = True` 默认值，防止新入口静默绕过远端鉴权。
- **`UI-003`（跨工作区隔离）**：决策卡与恢复卡均绑定 `workspace_generation`，恢复方案还须通过 `web_recovery._plan` 重算核对 `plan_id`；状态过期或切换工作区一律返回 `409` / `stale` 拒绝执行。
- **防非重入锁死锁**：`assistant_actions._confirm_locked` 在持有 `server._launch_lock` 与 `server.config_lock` 的状态下回调执行函数，严禁在 `_resolve_decision_locked` / `execute_recovery_locked` 中再次申请这两把锁。
- **终审隔离**：决策卡严格拒绝 `READY_FOR_FINAL_GATE` 及无开放决策的 `/finalize` 操作；`execute_recovery` 不得接受 `failure_round` 或 `retry_model` 参数。
- **远端 UI 守卫**：确认并测试 `RecoveryDialog.tsx` 与其他恢复触发面在 `is_remote` 为真时禁用/隐藏恢复 POST 按钮，仅保留桌面跳转提示。

### 必须保证

1. `assistant_actions.{confirm_card,refresh_card,dismiss_card}` 与 `web_assistant.post_card_{confirm,refresh,dismiss}` 不再拥有 `local_desktop: bool = True` 默认值，所有调用点显式传递。
2. `_resolve_decision_locked` 与 `web_recovery.execute_recovery_locked` 均可在已持有 `server._launch_lock` + `server.config_lock` 的状态下无死锁执行。
3. `resolve_decision` 卡片绑定 `decision_id` 与 `policy_version`，远端返回 `403 LOCAL_DESKTOP_ONLY`，过期决策返回 `stale`，且严格拒绝 `/finalize`（`READY_FOR_FINAL_GATE`）。
4. `execute_recovery` 卡片绑定 `plan_id`（严禁携带 `failure_round` 或模型覆盖字段），远端返回 `403 LOCAL_DESKTOP_ONLY`，现场变化返回 `stale`，工具描述明确区分 `resume_run` 与 `execute_recovery`。
5. 远端模式下恢复对话框禁用/隐藏 POST 执行按钮并提示桌面处理；同步更新 `tests/test_assistant_conversation_modes.py`、`tests/test_assistant_actions_parity.py` 及相关契约测试。

### 只需接受

1. 旧式无 `decision_id` 的画布决策 POST 继续保留在原有 HTTP handler 中，但助手决策卡只允许针对明确的开放 `decision_id` 发起。
2. 已有 `resume_run` 保持原有行为不变，仅通过工具描述与文档明确其与 `execute_recovery` 的职责分工。

## Milestones

### M1 · 无 handler 加锁助手函数与 `local_desktop` 显式传参

1. 在 `web_server.py` 提取 `_return_handoff_for_server`、`_retry_failed_for_server`（不依赖 HTTP handler）与 `_resolve_decision_locked`（假设调用方已持有 `server._launch_lock` 与 `server.config_lock`，拒绝 `READY_FOR_FINAL_GATE`）；在 `web_recovery.py` 提取 `execute_recovery_locked(server, rid, plan_id, *, locale="zh")`。
2. 移除 `assistant_actions.{confirm_card,refresh_card,dismiss_card}` 和 `web_assistant.post_card_{confirm,refresh,dismiss}` 的 `local_desktop: bool = True` 默认值，并同步更新所有调用点与测试。

### M2 · 受控决策卡、受控恢复卡、远端 UI 守卫与契约测试同步

1. 在 `assistant_actions_run.py` 注册 `resolve_decision`（`local_desktop_only=True`，`lock_mode="locked"`，指纹绑定 `decision_id` + `policy_version`，明确排除 `/finalize`）与 `execute_recovery`（`local_desktop_only=True`，`lock_mode="locked"`，严格复用 `web_recovery` `plan_id` 语义，无 `failure_round` 或模型覆盖字段）；澄清 `resume_run` 工具描述。
2. 核对远端 UI 恢复表面（`RecoveryDialog.tsx`、`ContextDrawer.tsx`）在 `is_remote` 时禁用/隐藏 POST 按钮并补齐断言。
3. 同步更新 `tests/test_assistant_actions_parity.py`、`tests/test_assistant_conversation_modes.py`（及适用处 `NodeDetailDrawer.test.ts`），新增死锁回归、`LOCAL_DESKTOP_ONLY` 拒绝、过期 `plan_id`/`policy_version` 拒绝及 `/finalize` 排除测试。

## Verification & Acceptance Criteria

1. **AC01　移除隐式 `local_desktop=True` 默认值。** `assistant_actions` 与 `web_assistant` 的卡片确认/刷新/关闭入口全部要求显式关键字参数 `local_desktop`，无隐式放行默认。
2. **AC02　无死锁锁内执行。** 通过 `confirm_card` 触发 `resolve_decision` 与 `execute_recovery` 在已持有 `_launch_lock` + `config_lock` 下正常执行完成，无非重入锁死锁。
3. **AC03　受控决策卡与 `/finalize` 排除。** `resolve_decision` 正确处置开放决策并绑定 `decision_id` 与 `policy_version`；远端返回 `403 LOCAL_DESKTOP_ONLY`；过期策略版本返回 `stale`；`READY_FOR_FINAL_GATE` 或无开放决策时严格拒绝。
4. **AC04　受控恢复卡与 `resume_run` 分工。** `execute_recovery` 严格复用 `web_recovery` `plan_id` 校验且不接受 `failure_round` / `retry_model`；远端返回 `403 LOCAL_DESKTOP_ONLY`；现场变化返回 `stale`；工具描述清晰区分 `resume_run` 与 `execute_recovery`。
5. **AC05　远端 UI 恢复按钮守卫。** 远端模式下 `RecoveryDialog` 不渲染可点击的恢复 POST 按钮，并给出本机桌面提示。
6. **AC06　质量、体量与包体积门禁。** 五道正式门禁全部通过；`python scripts/size_budget.py --base 2327a242 --max-net-total 1000` 通过（目标 `≤ +500`，上限 `+1,000`）；`web_server.py`、`engine.py` 各净增 `≤ 200`，`assistant.py` `< 1,500`，`SYNC_JS_GZIP9 ≤ 595,000` 字节。

里程碑审核按顺序运行以下命令，开发与任务内只跑定向验证。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

终审由宿主运行 `python scripts/size_budget.py --base 2327a242 --max-net-total 1000` 并核对首屏同步 JS gzip9 `≤ 595,000` 字节。回退方式：在隔离工作树 `git revert` 本次合并提交，保留聊天历史、用户设置与主工作区未提交文件。
