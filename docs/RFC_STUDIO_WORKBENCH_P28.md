# VibeBaton Studio Workbench, Phase 28: 配额可见性与撞限额停到重置时间

- **状态**：已立项生效（2026-12-12，用户已授权按推荐方案全程自主推进）。Phase 27 的 RFC 已归档为 [docs/RFC_STUDIO_WORKBENCH_P27.md](../docs/RFC_STUDIO_WORKBENCH_P27.md)。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 6 节；前置调研见 [docs/QUOTA_RESET_SURVEY.md](../docs/QUOTA_RESET_SURVEY.md)。
- **代码事实**：按 `main`（`ea08eca`）核对。实现与审查以符号名为准。
- **施工方式**：不自举。由宿主会话完成 M1/M2 实现与全面验证。

## 动机

通宵混跑多家订阅制 CLI（`claude_sub`、`codex_sub`、`agy_sub`、`dsh_opencode`）与 HTTP API 时，一旦主选模型撞上配额窗口上限且无可用备用模型，现有机制只能按静态退避阶梯 `cooldown_backoff_sec` 或粗略相对秒数等待，既读不懂 Claude `rate_limit_event.rate_limit_info.resetsAt`、Codex `retry_after_timestamp` / `rate_limits.primary.resets_at`、Anthropic/OpenAI 响应头重置时刻，也分不清短期窗口限额与硬性欠费/额度耗尽（如 `insufficient_quota`、`402 Insufficient Balance`、`credit balance is too low`、`spend_control_reached`）；此外 `cli_runner._rate_limit_haystack` 尚未过滤 DSH 的正常流式事件，且 Studio 界面无法查看各提供方的预计恢复时间或冷却倒计时。

## Goals

1. **多厂商配额信号与重置时刻解析（[quota_parser.py](../src/vibebaton/quota_parser.py)）**：收集并固化真实样本夹具，解析各提供方的绝对重置时刻 `reset_at`（Unix 秒）、相对等待秒数 `retry_after_sec`，以及限额类别（`window_cooldown` 短期窗口限额 vs `billing_exhausted` 硬性欠费/额度耗尽）；严禁猜测无时区的本地墙钟字符串（如 `"4:12 PM"`、`"resets 5pm"`）。
2. **修复两项历史限流缺陷**：在 [cli_runner.py](../src/vibebaton/cli_runner.py) `_rate_limit_haystack` 纳入 DSH（OpenCode）正常非报错流式 JSONL 事件过滤，消除 `run-20261206-063223-c452f2` 类误判；在 [http_provider.py](../src/vibebaton/http_provider.py) 透传完整限流响应头（`retry-after`、`x-ratelimit-reset-*`、`anthropic-ratelimit-*-reset`）并将 `insufficient_quota` / `402` 重分类为 `billing_exhausted`。
3. **无备用模型时的精准休眠续跑**：新增 `[policies].max_quota_sleep_sec`（默认 `21600` 秒 / 6 小时）。撞上 `window_cooldown` 时有就绪备用仍零等待立即切换；全部候选冷却且有可靠重置时刻并在上限内时，引擎进入可观测的 `quota_waiting_until_reset` 等待态直到 `reset_at + 15s` 自动唤醒续跑（支持随时暂停与单点改派模型立即唤醒）；遇 `billing_exhausted` 或等待超出上限则立刻转 `WAITING_HUMAN` 并发外部通知。
4. **Studio 配额恢复时间可见性**：增量扩展 SQLite `provider_quotas`（`reset_at`、`quota_kind`、`rate_limit_summary`），在顶栏就绪胶囊旁、施工页运行总览抽屉、冷却任务抽屉与实时时间线清楚展示冷却倒计时、预计恢复本地时刻与欠费告警。

## Constraints

本期所有解析规则、数据库迁移、休眠状态机与前端配额展示均遵守以下硬约束与边界条件，绝不在无可靠来源时猜测长休眠时刻，也不把配额阻塞计入人工介入次数。

### 1. 多厂商配额解析器契约（[quota_parser.py](../src/vibebaton/quota_parser.py)）

- 新增纯标准库模块 `src/vibebaton/quota_parser.py`，导出 `QuotaKind = Literal["window_cooldown", "billing_exhausted", ""]`、`QuotaInfo` 数据类、`parse_go_duration_seconds`、`parse_iso_or_epoch_timestamp`、`has_billing_exhaustion_signal` 与 `parse_quota_signal`。
- **可靠重置时刻白名单（允许 `reliable_reset=True` 触发长休眠）**：
  - `claude_sub`：`rate_limit_event.rate_limit_info.resetsAt`（Unix 秒整数/浮点，毫秒值自动规范为秒）。
  - `codex_sub`：`retry_after_timestamp`（含时区的 ISO-8601 或 Unix epoch）、`rate_limits.primary.resets_at`（Unix epoch）、明确相对等待时长（如 `"Please try again in 6.514s"`）。
  - `anthropic` HTTP：响应头 `anthropic-ratelimit-requests-reset`、`anthropic-ratelimit-tokens-reset` 等含时区 ISO-8601 UTC 时间戳及 `retry-after`。
  - `openai_http` HTTP：响应头 `Retry-After` 与 Go duration 格式的 `x-ratelimit-reset-requests` / `x-ratelimit-reset-tokens`（如 `6m0s`、`1h2m3.5s`、`250ms`）。
- **仅倒计时不长休眠提供方（`reliable_reset=False`）**：
  - `agy_sub`、`gemini_sub`、`dsh_opencode`、`dsh_deepseek`、`gemini_http`：解析明确相对秒数（如 Google RPC `RetryInfo.retryDelay: "16s"`、文本 `"retry after 2 minutes"`）与错误原因摘要用于退避冷却与 UI 倒计时展示，绝不将无动态时间戳的固定规则跨小时接入 `max_quota_sleep_sec`。
- **禁止猜测无时区墙钟**：仅含 `"try again at 4:12 PM"` 或 `"resets 5pm"` 而无时区或 Unix/ISO 基准时，`reset_at=None`、`reliable_reset=False`，只保留原文摘要供 UI 提示。
- **硬性欠费/额度耗尽分类（`quota_kind="billing_exhausted"`）**：匹配 HTTP `402`、`insufficient_quota`、`exceeded your current quota`、`Insufficient Balance`、`credit balance is too low`、`spend_control_reached`，统一置 `reset_at=None`、`reliable_reset=False`。

### 2. CLI/HTTP 采集与 SQLite 状态持久化（[cli_runner.py](../src/vibebaton/cli_runner.py)、[http_provider.py](../src/vibebaton/http_provider.py)、[db.py](../src/vibebaton/db.py)）

- [cli_runner.py](../src/vibebaton/cli_runner.py)：将 DSH（OpenCode）正常流式事件类型（`session`、`status`、`tool_call`、`tool_result`、`step_start`、`step_finish`、`text`、`message`、`assistant_message`、`final`、`done`）加入 `_KNOWN_STREAM_BENIGN_TYPES`，防止工具日志里出现的关键词误触发 `rate_limited`。
- `CLIResult` 尾部追加带默认值的字段 `quota_kind: str = ""`、`reset_at: float | None = None`、`quota_summary: str = ""`、`reliable_reset: bool = False`，保证现有位置/关键字调用签名 100% 兼容。
- [http_provider.py](../src/vibebaton/http_provider.py)：同步透传小写的限流相关响应头，并用 `quota_parser.parse_quota_signal` 填充 `CLIResult` 上述配额字段；保持 `insufficient_quota` 等返回 `status="rate_limited"` 的既有接口契约不破坏旧测试断言，同时通过 `quota_kind="billing_exhausted"` 向引擎明确传达不可冷却恢复语义。
- [db.py](../src/vibebaton/db.py)：`provider_quotas` 保留现有主键与 6 列兼容，在 `_init_schema` 通过 `PRAGMA table_info(provider_quotas)` 检查后增量执行 `ALTER TABLE provider_quotas ADD COLUMN` 添加 `reset_at REAL NOT NULL DEFAULT 0.0`、`quota_kind TEXT NOT NULL DEFAULT ''` 与 `rate_limit_summary TEXT NOT NULL DEFAULT ''`。`trigger_provider_cooldown` 支持记录 `reset_at`（未来时刻按 `reset_at + 15s` 计算 `cooldown_until`）与 `billing_exhausted`（不设置虚假未来 `cooldown_until`）；`reset_provider_backoff` 在调用成功恢复时清空 `reset_at`、`quota_kind` 与 `rate_limit_summary`。

### 3. 配置与引擎休眠唤醒状态机（[config.py](../src/vibebaton/config.py)、[engine.py](../src/vibebaton/engine.py)）

- [config.py](../src/vibebaton/config.py) `PolicySettings` 新增 `max_quota_sleep_sec: int = 21600`，解析时严格校验非负整数（拒绝布尔值与负数）；[baton.example.toml](../baton.example.toml) 补充注释说明。
- [engine.py](../src/vibebaton/engine.py) `_invoke_role` 与 `_wait_provider_cooldown`：
  - 若当前尝试返回 `quota_kind == "billing_exhausted"`：记录状态后不消耗重试休眠时间，立即尝试下一可用备用；若无可用备用，立即抛出 `_ProviderQuotaExhausted` 进入 `WAITING_HUMAN` 决策并推送注意力通知。
  - 若当前提供方因 `window_cooldown` 冷却（含刚触发或调派前已在冷却）且配置有就绪备用模型（无冷却且非欠费）：立即切换就绪备用（记 `role_fallback`），零长等待；若所有候选与备用均在冷却中，计算最早可恢复提供方的剩余时间：
    - 若等待时间超过 `cfg.policies.max_quota_sleep_sec`（或 `max_quota_sleep_sec == 0` 且存在长冷却/可靠重置等待），不进入长睡，立即抛出 `_ProviderQuotaExhausted` 转人工；
    - 否则（存在 `window_cooldown` 且 `0 < wait_sec <= max_quota_sleep_sec`），将任务状态置为 `TaskStatus.COOLDOWN`，写入 `quota_waiting_until_reset` 事件（`actor != "human"`，不计入 `count_human_interventions`），超过 `on_long_cooldown_sec` 时发送 `long_cooldown` 注意力通知，在 `_wait_provider_cooldown` 内每 `0.5s` 检查一次运行暂停/停止或单点改派模型（`node_models` 若切换至非冷却且未欠费的其它就绪提供方则立即唤醒改派），并在不消耗 `self_heal_count`、`review_reject_count` 或 `fix_round` 的前提下自动续跑。

### 4. Studio 界面与契约文档（[web_server.py](../src/vibebaton/web_server.py)、[session_contract.md](guided2/session_contract.md)、`web/src/`）

- `web_server._sse_snapshot_signature` 将 `reset_at` 与 `quota_kind` 纳入快照变更签名；`/api/health`、`/api/runs/{id}`、`/api/runs/stream` 已返回的 `quotas` 自动携带新增字段。
- [web/src/i18n/liveEvents.ts](../web/src/i18n/liveEvents.ts) 本地化 `quota_waiting_until_reset` 与增强 `quota_rate_limited` 摘要（含本地 `HH:MM` 预计重置时刻或欠费提示，保持英文纯 ASCII、中文含汉字且零 `opencode` 字样）。
- 在 [ReadinessCapsule.tsx](../web/src/components/guided/ReadinessCapsule.tsx)（及蓝图/工作台会话栏）与 [ContextDrawer.tsx](../web/src/components/guided/ContextDrawer.tsx)（运行总览抽屉与冷却中任务面板）展示当前活跃提供方的冷却倒计时、预计恢复本地时刻与欠费状态，遵循设计令牌契约（禁止用 `--status-waiting` 或 `--status-passed` 渲染冷却状态，统一使用中性令牌与 `tabular-nums`）；新增文案仅挂在 `MESSAGES[locale].guided.quota`，不改动 `guided.m3` 20 个顶层键及主工作区脏文件相邻区域。

### 5. 必须保证与只需接受

**必须保证（Concurrency & Boundaries — 违反任一条为阻断项）**：

1. 无时区本地墙钟文本（如 `"4:12 PM"`）绝不推测日期/时区去设定长休眠，只做原样提示或标准相对退避。
2. DSH（OpenCode）正常工具输出日志包含 `"quota"`、`"429"` 等文本时绝不误判为 `rate_limited`。
3. `billing_exhausted`（HTTP `402`、`insufficient_quota`、`Insufficient Balance`、`credit balance is too low`、`spend_control_reached`）与超出 `max_quota_sleep_sec` 的等待，在无可用备用时立即转 `WAITING_HUMAN`，绝不空耗指数退避循环。
4. 自动 `quota_waiting_until_reset` 休眠与唤醒不消耗任务失败/自修/审校/修复轮次，也不计入 `count_human_interventions`。
5. `src/vibebaton/` 保持纯 Python 标准库（通过 `test_stdlib_only.py`）；所有既有后端与前端契约测试（`i18n.test.ts`、`tokensContract.test.ts`、`oldShellRemoval.test.ts`）零修改断言直接通过。

**只需接受（不算缺陷）**：

1. 未实际撞上各家订阅 CLI 线上长窗口限流时，端到端休眠与唤醒行为通过可控夹具与可暂停模拟时钟验证，不依赖线上强行刷爆真实订阅额度。
2. 跨重启时仅凭已落盘在 SQLite `provider_quotas` 里的 `cooldown_until` 与 `reset_at` 恢复展示与剩余等待；重启前尚未落盘的事件不追溯。

## Milestones

### M1: 多厂商配额解析、历史缺陷修复与数据库增量迁移（后端核心）

- **范围**：新增 `src/vibebaton/quota_parser.py` 与 `tests/test_quota_parser.py`；修改 `src/vibebaton/cli_runner.py`、`src/vibebaton/http_provider.py`、`src/vibebaton/db.py`、`src/vibebaton/web_server.py`（`_sse_snapshot_signature`）。
- **交付**：7 家 CLI/HTTP 样本夹具全覆盖解析、DSH 流过滤、HTTP 限流头透传与 `insufficient_quota`/`402` 重分类、`provider_quotas` 增量三列兼容旧库迁移。
- **验证**：
  - `python -m unittest tests.test_quota_parser tests.test_http_provider tests.test_cli_runner tests.test_stdlib_only`

### M2: 引擎休眠唤醒状态机与 Studio 配额展示（配置、引擎与前后端联调）

- **范围**：修改 `src/vibebaton/config.py`、`baton.example.toml`、`src/vibebaton/engine.py`、`docs/guided2/session_contract.md`；修改 `web/src/types/graph.ts`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`、`web/src/i18n/liveEvents.ts`、`web/src/components/guided/ReadinessCapsule.tsx`、`web/src/components/guided/GuidedWorkbench.tsx`、`web/src/components/guided/ContextDrawer.tsx` 及相关前端单元测试。
- **交付**：`policies.max_quota_sleep_sec` 配置与校验、无备用精准休眠至重置/欠费直转人工/等待中单点改派立即唤醒、Studio 顶栏就绪区与施工抽屉配额状态及倒计时展示。
- **验证**：
  - `python -m unittest tests.test_quota_parser tests.test_wave1_engine_git_db tests.test_human_interventions`
  - `npm --prefix web test`、`npm --prefix web run typecheck`

## Verification & Acceptance Criteria

1. **多厂商解析与边界安全**：覆盖 Claude `resetsAt`、Codex `retry_after_timestamp`/`rate_limits.primary.resets_at`/相对秒、Anthropic ISO 响应头、OpenAI Go duration 响应头、Google `RetryInfo`、`402`/`insufficient_quota`/`Insufficient Balance`/`credit balance is too low`/`spend_control_reached` 欠费识别，以及无时区墙钟拒绝长休眠、DSH 正常流日志零误判。
2. **数据库兼容迁移**：在含旧 6 列 `provider_quotas` 的 SQLite 数据库上初始化 `StateStore`，成功增量迁移 `reset_at`、`quota_kind`、`rate_limit_summary` 且保留历史记录。
3. **引擎休眠、欠费直转人工与不计人工介入**：
   - 有就绪备用模型时撞 `window_cooldown` 立即零等待切换备用；
   - 无就绪备用且可靠重置时间在 `max_quota_sleep_sec` 内时进入 `TaskStatus.COOLDOWN` 并记录 `quota_waiting_until_reset`，冷却解除或单点改派模型后自动继续，不消耗自修/修复轮且人工介入计数为 `0`；
   - 遇 `billing_exhausted` 或等待超出 `max_quota_sleep_sec` 时不盲目冷却，直接转 `WAITING_HUMAN`。
4. **全量门禁与浏览器走查**（干净工作树内全部通过，另在独立端口实测顶栏胶囊与施工抽屉配额显示）：

```bash
python scripts/run_tests_parallel.py --keep-going
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```
