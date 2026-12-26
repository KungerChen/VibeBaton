# Phase 28 前置调研：各提供方配额重置时刻与限额样本调查

- **调研日期**：2026-12-12
- **依据要求**：[docs/UPCOMING_PHASES_PLAN.md](UPCOMING_PHASES_PLAN.md) 6.3（Phase 28 立项前提）
- **核对基线**：`main`（`56f46f7`）、本机 `.baton/state.sqlite`、`.baton/runs/*`、`~/.codex/sessions/`、`tests/fixtures/live_output/claude_stream.jsonl`、`src/vibebaton/cli_runner.py`、`src/vibebaton/http_provider.py`、`src/vibebaton/db.py`、`src/vibebaton/engine.py`

---

## 1. 本机状态库与历史运行样本复盘

### 1.1 `events` 与 `provider_quotas` 实证统计

查询 `D:\Projects\VibeBaton\.baton\state.sqlite`，全库历史上共记录 **5 次** `quota_rate_limited` 事件与 **6 次** `quota_cooldown_wait` 事件，全部集中在两次运行中：

| 运行 ID | 时间 (epoch) | 提供方 / 模型 | 事件序列与退避步长 | 实际调用表现 |
| --- | --- | --- | --- | --- |
| `run-20261123-202125-67cb66` | `1795525771–1795526987` | `codex_sub`（`gpt-6.2-sol@max` / `gpt-6.2-astra@xhigh`） | 4 次 `quota_rate_limited` + 5 次 `quota_cooldown_wait`：`300.0s → 77.7s（复用未到期冷却）→ 900.0s → 1800.0s → 1800.0s` | `M1-T1`、`M1-T2` 均在 **7.2s–11.9s** 内 `exit_code=1` 返回，未生成 `out/` 成功产物 |
| `run-20261206-063223-c452f2` | `1796588239` | `dsh_opencode`（`deepseek-v4.1-flash@max`） | 1 次 `quota_rate_limited` + 1 次 `quota_cooldown_wait`：`30.0s` | `M3-T3` 运行 **2599.7s** 后 `exit_code=1` 退出 |

当前 `provider_quotas` 表 4 条记录如下（2026-12-12 实查）：

- `claude_sub`：`cooldown_hits = 0`，`cooldown_until = 0.0`
- `agy_sub`：`cooldown_hits = 0`，`cooldown_until = 0.0`
- `codex_sub`：`cooldown_hits = 4`，`backoff_step = 0`，`cooldown_until = 0.0`，`updated_at = 1797014152.51`（约 2026-12-11），`last_reason` 前缀为 `{"type":"thread.started",...}\n{"type":"item.completed","item":{"id":"item_0","type":"error","message":"Codex is ignoring 1 unrecognized configuration setting...`
- `dsh_opencode`：`cooldown_hits = 1`，`backoff_step = 0`，`cooldown_until = 0.0`，`updated_at = 1796919474.69`，`last_reason` 前缀为 `{"type":"session","sessionId":"session-0fec4ca6-...`

### 1.2 6.3 第 4 条遗留疑点查明（两处独立现象）

1. **为什么 `codex_sub` 的 `last_reason` 显示为配置警告、`updated_at` 却在 2026-12-11？**
   - `db.py` `reset_provider_backoff()` 在后续调用成功时只重置 `cooldown_until = 0.0, backoff_step = 0` 并刷新 `updated_at`，不清空 `cooldown_hits` 与 `last_reason`，因此 `codex_sub` 保留的是 2026-11-23 连续 4 次失败写入的历史摘要，而 `updated_at` 是近期运行成功归零的时间。
   - 2026-11-23 当时 `engine.py` 写入 `last_reason` 取的是 `(res.stderr or res.stdout)[:500]` 并由 `db.py` 截前 300 字符；而 `codex exec --json` 首行恒为 `thread.started`、第二行常为无害的 `Codex is ignoring 1 unrecognized configuration setting` 配置警告，真正的尾部限流报错被头部截断丢弃（此问题已在 `8f364c5` 通过 `CLIResult.failure_excerpt()` 修复）。
   - 该次调用在 **7.2s–11.9s** 快速以 `exit_code=1` 失败且连触发 4 次，属于真实的 Codex 请求受限，而非把正常成功跑完误判为限流。
2. **`dsh_opencode`（事件 `#2856`）确认为限流正则误判**
   - 检查 `run-20261206-063223-c452f2` 的 `out/M3-T3_exec_1.json` 证实：`M3-T3` 当时连续运行 2599.7s，是因为在多轮重试 Vitest 测试时撞上 `Win32Error: SetNamedSecurityInfoW failed (Win32 5)` 沙箱 ACL 报错退出 `1`；但由于 43 分钟的工具输出/测试日志里出现了源码中常见的 `quota`、`429`、`rate_limit` 字样，旧版 `cli_runner.py` 扫描整段 `stdout` 时被 `rate_limit_regex` 误命中为 `rate_limited`。
   - `8f364c5` 提交的 `_rate_limit_haystack()` 已过滤 Claude、Codex、AGY 的正常流式 JSONL 事件，但尚未包含 DSH（OpenCode）的 JSONL 事件形状（`{"type":"session",...}`、`{"type":"status",...}`、`tool_call`/`tool_result`）。**Phase 28 须把 DSH 的非报错流式事件一并纳入 `_rate_limit_haystack()` 过滤清单。**

---

## 2. 各提供方配额重置时刻报出能力对照表

对照本机真实 CLI 样本（`tests/fixtures/live_output/claude_stream.jsonl`、`~/.codex/sessions/**/*.jsonl`）、现有 HTTP 代码（`src/vibebaton/http_provider.py`）与各家官方文档/错误信息规范整理如下：

| 提供方 | 输出通道与真实/文档样本格式 | 能否取得绝对重置时刻 | 能否区分窗口限额 vs 硬性欠费 | 稳定性与 Phase 28 处理结论 |
| --- | --- | --- | --- | --- |
| `claude_sub`<br>（Claude Code `stream-json --verbose`） | 1. 流式 JSONL 事件（本机 `claude_stream.jsonl` 第 3 行实证）：<br>`{"type":"rate_limit_event","rate_limit_info":{"status":"allowed"\|"rejected","rateLimitType":"five_hour","resetsAt":1797063000}}`<br>2. 终端/错误文本：`You've hit your session limit · resets <Time>` 或 `Limit reached, resets at <Time>` | **能**（`resetsAt` 为确定性 Unix 秒整数）<br>文本兜底常无时区/日期，不可靠 | 可靠：`rateLimitType`（`five_hour` / 周期限额）属于 `window_cooldown`；`credit balance is too low` 等属于 `billing_exhausted` | **高稳定**。<br>`rate_limit_event.rate_limit_info.resetsAt` 可直接用于精准休眠到点唤醒；纯文本墙钟仅作 UI 展示 |
| `codex_sub`<br>（Codex CLI `exec --json`） | 1. 本地 rollout JSONL（本机实测 `token_count`）：<br>`payload.rate_limits.primary.resets_at`（Unix 秒 `1797653459`、`window_minutes: 10080`）、`used_percent`、`credits`、`spend_control_reached`<br>2. 错误事件：<br>API 级：`Please try again in 6.514s`；<br>订阅级：`usage_limit_exceeded` 含 `retry_after_timestamp`（ISO-8601 UTC）或 `"try again at 4:12 PM"` | **条件支持**：`retry_after_timestamp` / `rate_limits.primary.resets_at` 为绝对时刻，`Please try again in Ns` 为相对秒数；`"at 4:12 PM"` 无时区 | 可靠：`spend_control_reached` / `insufficient_quota` 为 `billing_exhausted`；`rate_limit_exceeded` / `usage_limit_exceeded` 为 `window_cooldown` | **中高稳定**。<br>Unix 秒、`retry_after_timestamp` 与明确相对秒数可用于精准休眠；本地 rollout 的 `token_count.rate_limits` 可补充剩余额度与重置展示；无时区 `"4:12 PM"` 不做长休眠 |
| `agy_sub` / `gemini_sub` | Google RPC 429 JSON / 文本：`RESOURCE_EXHAUSTED`、`rateLimitExceeded`；RPM/TPM 偶含 `google.rpc.RetryInfo.retryDelay`（如 `"16s"`）；RPD 日限额固定按太平洋时间（PT）午夜重置，**响应体通常不返回绝对重置时间戳** | **极弱 / 无**（仅有部分 RPM 含相对 `retryDelay` 秒数） | 可结合 `QuotaFailure.quotaId` 或账户额度文案辅助区分 | **不具备可靠绝对时间来源**。<br>仅解析相对等待秒数与展示当前退避冷却倒计时，**不接入 `max_quota_sleep_sec` 跨小时长休眠** |
| `dsh_opencode` / `dsh_deepseek` | JSONL/文本透传上游 HTTP 429 或余额错误；DeepSeek API 欠费报 `402 / Insufficient Balance`，限流无固定绝对重置时间戳 | **无** | 能：`Insufficient Balance` / `insufficient_quota` 为 `billing_exhausted` | **无重置时间戳**。<br>展示冷却剩余时间 + 区分硬性欠费；同时修复 `_rate_limit_haystack` 对 DSH 正常流事件的过滤 |
| `anthropic` HTTP<br>（`http_provider.py` 原生 `/v1/messages`） | HTTP 响应头：<br>`anthropic-ratelimit-requests-reset`、<br>`anthropic-ratelimit-tokens-reset`（ISO-8601 UTC，如 `2026-12-12T18:00:00Z`）及 `retry-after` | **能**（ISO-8601 UTC + `Retry-After`） | 能：`credit balance is too low` / `402` 为 `billing_exhausted` | **高稳定**。<br>现状 `http_provider.py` 只读了 `Retry-After`，Phase 28 需同步透传 `anthropic-ratelimit-*-reset` |
| `openai_http` HTTP | HTTP 响应头：`Retry-After`（秒）、`x-ratelimit-reset-requests`、`x-ratelimit-reset-tokens`（Go duration 字符串如 `6m0s`、`1s`）；错误体 `error.code == "insufficient_quota"` | **能**（确定性相对时长 + `Retry-After`） | 能：`insufficient_quota` 为硬性欠费/额度耗尽（**现状 `http_provider.py:129` 把它当成 `429 rate_limited` 去等冷却，是缺陷**） | **高稳定**。<br>将 `insufficient_quota` 从限流重分到 `billing_exhausted` 立即转人工；其余解析相对时长 |
| `gemini_http` HTTP | JSON 错误体 `error.details[]`：`@type: "type.googleapis.com/google.rpc.RetryInfo"` 的 `retryDelay`（如 `"16s"`），以及 `QuotaFailure` | **仅相对秒数**（RPD 仅 PT 午夜规则，无动态时间戳） | 部分可从 `QuotaFailure` 判断 | 仅用于相对秒数冷却，RPD 无绝对字段时保持退避与倒计时展示 |

---

## 3. 对 Phase 28 立项与设计的落地建议

本次调查确认 **Phase 28 具备清晰可落地的立项条件**，但须严格按「有可靠数据源才精准休眠、无时间戳只展示剩余冷却时间」收敛边界：

1. **分提供方策略（对应 `6.3` 第 1 条）**：
   - `claude_sub`、`codex_sub`、`anthropic` HTTP、`openai_http`：支持从事件/响应头解析确定的 `reset_at_epoch`（Unix 秒、ISO-8601 或明确相对 duration），当无就绪备用模型且距离重置不超过 `policies.max_quota_sleep_sec`（默认 6 小时）时进入可观测的 `quota_waiting_until_reset` 精准休眠（`reset_at + 15s` 自动唤醒）。
   - `agy_sub`、`gemini_sub`、`dsh_opencode`、`dsh_deepseek`、`gemini_http`：仅解析明确相对等待秒数并在 `provider_quotas` / UI 展示冷却倒计时与原因，不做跨小时精准长休眠。
   - **禁止猜测无时区墙钟**（如 `"try again at 4:12 PM"` 或 `"resets 5pm"`）：无法确定时区或日期跨越时，只展示原始提示文本与倒计时退避，避免错睡一整天或提前频繁撞限额。
2. **修复 `insufficient_quota` 与 DSH 误判**：
   - 在 `http_provider.py` 与 `cli_runner.py` 中把 `insufficient_quota`、`Insufficient Balance`、`credit balance is too low`、`spend_control_reached` 统一分类为 `billing_exhausted`（新增非冷却直接挂起状态），命中后立刻转 `WAITING_HUMAN` 并发出通知，不再盲目进入指数冷却循环。
   - 在 `cli_runner._rate_limit_haystack()` 补充 DSH JSONL 正常状态/工具回显事件过滤，彻底消除类似 `run-20261206-063223-c452f2` 的误判。
3. **补齐 HTTP 响应头透传**：
   - `http_provider._post_chat_completions()`（及 Anthropic 原生请求分支）目前仅返回 `Retry-After` 单一头字段，Phase 28 需一并返回完整的限流头字典（`retry-after`、`x-ratelimit-reset-*`、`anthropic-ratelimit-*-reset`）供 `quota_parser.py` 解析。
4. **`provider_quotas` 表增量迁移**：
   - 保持现有主键与 6 列（`provider`、`cooldown_until`、`backoff_step`、`cooldown_hits`、`last_reason`、`updated_at`）兼容，仅 `ALTER TABLE` 增量追加 `reset_at REAL NOT NULL DEFAULT 0.0`、`quota_kind TEXT NOT NULL DEFAULT ''`、`rate_limit_summary TEXT NOT NULL DEFAULT ''`。
