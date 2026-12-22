# VibeBaton Studio · Step 5（Phase 35）：多渠道备用、三域配额与费用锁

**RFC v1.0 · 基线 `main@b6c30572`（Step 4 `UI-P2` 蓝图发车外壳与 `policySlot` 预留位③ 已合入）**

本期对应[三方会审决议](docs/design/TRI_REVIEW_DECISIONS_20261218.md)第五节 **Step 5（`Phase 35` 多渠道备用、三域配额与费用锁，M1–M3）**。目标是打通「仅用已确认套餐」费用锁、收敛引擎派发与备用过滤的通用 `candidate_predicate` 预留钩子④（供 Step 6 / Phase 36 异构审核直接复用）、建立严格三域隔离的前端 `lib/providerQuota.ts` 并消除重复自算配额逻辑，以及为统一 `<ModelPicker />` 增加就绪/冷却/套餐排序建议。

## Goals

1. **多渠道备用、费用锁与预留钩子④（M1）**：
   - 新建纯函数策略模块 `src/vibebaton/dispatch_policy.py`（控制 `engine.py` 净增 `<= 150` 行、`web_server.py` 净增 `<= 120` 行）：
     - 提供 `is_confirmed_subscription_provider(provider_name, provider_cfg)`：区分已确认套餐/免费渠道（订阅 CLI：`claude_sub` / `codex_sub` / `agy_sub` / `gemini_sub` / `opencode_cli` / `dsh_opencode`）与按量 API 渠道（`*_http` 及 `dsh_deepseek`），支持配置字段覆盖。
     - 定义通用候选过滤谓词 `CandidatePredicate = Callable[[str, str], bool]`（参数 `(provider, model)`）及 `filter_dispatch_candidates(...)`，统一执行 `subscription_only` 费用锁与外部注入的 `candidate_predicate`。
   - `PolicySettings` 新增 `subscription_only: bool = False`（旧项目缺键默认 `False`）；`POST /api/runs`（及 `GuidedLaunchRunRequest`）支持本次发车透传 `subscription_only: bool` 并冻结入运行快照，运行期间派发与备用切换严守该费用锁（绝不静默切入按量 API 渠道）。
   - 引擎 `_invoke_role`（含主/备用链派发）收敛为接收可选 `candidate_predicate: CandidatePredicate | None = None`，通过 `dispatch_policy.filter_dispatch_candidates` 统一过滤候选（**预留钩子④**，供 Phase 36 直接注入异构审核排除谓词）。
   - 在 `UI-P2` 确认容器预留位 `policySlot`（`data-launch-policy-slot="true"`）挂载渠道备用摘要与「仅用已确认套餐（`subscription_only`）」开关：开启后若当前阵容存在非套餐渠道则清晰提示并联动阻断/提醒，发车时将 `subscription_only` 透传给后端。

2. **三域隔离 `lib/providerQuota.ts` 与前端配额收敛（M2）**：
   - 新建 `web/src/lib/providerQuota.ts`（含单测 `providerQuota.test.ts`），严格隔离三大配额域，绝不混写或串台：
     1. `account_quota`：官方/CLI 账户级多窗口剩余额度（5h / weekly、`remaining_percent`、`reset_at`）；
     2. `channel_cooldown`：运行时渠道级 429 冷却与 `billing_exhausted`（按供应商隔离，倒计时归零自动恢复）；
     3. `assistant_local`：本机助手 `UsageLedger` 台账（`calls` / `tokens` / `estimated_cost_usd`）。
   - 收敛消费者并删除各处重复自算配额逻辑：
     - `web/src/components/guided/QuotaStatus.tsx` 改为复用 `lib/providerQuota.ts`（保持现有导出签名向后兼容）；
     - `web/src/components/assistant/QuotaPopover.tsx` 接入 `lib/providerQuota.ts` 三域口径，消除重复状态与倒计时自算；
     - `web/src/components/settings/ProjectPricing.tsx` 宽表展示接入 `ui/Sheet.tsx`（保持原有深链与编辑功能完整），并展示渠道计费域标识与 `providerQuota` 摘要。

3. **`<ModelPicker />` 排序建议（M3）**：
   - 为 `web/src/components/ui/ModelPicker.tsx` 增加纯函数排序建议（支持可选 `sortContext`：就绪渠道、冷却渠道、`subscriptionOnly`），在不破坏搜索过滤、渠道分组、渠道隔离上下文窗口与 `getOptionDisabledReason` 禁用契约的前提下，将「就绪且未冷却、符合套餐锁」的选项优先排前，对冷却中或受费用锁影响的选项给出明确标签提示；在关键发车/阵容入口传入 `sortContext`，补齐 `ModelPicker.test.ts` 单测。

## Non-Goals

- 不在本期实现 Phase 36 的 `review_separation` 异构审核规则或 `review_separation.py`（仅交付预留钩子④ `candidate_predicate`）。
- 不新增外部 Python 或 npm 依赖，不改动 `web/src/styles/tokensContract.test.ts` 的 12px 护栏。
- 不破坏现有 `GET/PUT /api/runs/{id}/node-models`、`POST /api/graph/validate` 及既有测试的精确响应契约。
- 不修改 `QuotaPopover` 在无数据时的极简兜底文案规范。

## Constraints

- 全部改动在隔离分支 `feat/step5-phase35`（工作树 `D:\Projects\VibeBaton-wt-p35`）完成。
- 严格遵循 `AGENTS.md`、经验 `ENG-011`（`billing_exhausted` 不盲等、按重置时间精准休眠）、`HTTP-006`（思考与速度档统一校验）、`TEST-009`（拆分模块防 patch 失效）。
- **分工原则**：`bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`）承担 60%–80% 的常规实现、消费者迁移与单测补齐；`critical_executor`（`codex_sub:gpt-6.3-astra@medium`）承担 `dispatch_policy.py` + `engine.py` 派发集成、`providerQuota.ts` 三域核心契约及 `ModelPicker` 排序架构。
- **动态体量预算与硬门禁**（基线 `b6c30572`，生产 `167,454`、测试 `212,154`、合计 `379,608`、主包 gzip `590,530` 字节）：
  - `python scripts/gen_studio_locations.py --check`
  - `npm.cmd --prefix web run typecheck`
  - `npm.cmd --prefix web test`
  - `npm.cmd --prefix web run build -- --configLoader runner`
  - `python -B -X utf8 scripts/size_budget.py --base b6c30572 --max-net-production 1300 --max-net-total 3250 --max-bundle-gzip 620056 --file-growth src/vibebaton/web_server.py=120 --file-growth src/vibebaton/engine.py=150`
  - 里程碑门禁：`python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`（终审 `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --ref feat/step5-phase35`）

## Acceptance Criteria

- **AC01**：新增纯函数模块 `src/vibebaton/dispatch_policy.py` 与完整单测；`PolicySettings.subscription_only` 默认 `False`；`POST /api/runs` 支持本次覆盖 `subscription_only` 并冻结快照；`_invoke_role` 接收 `candidate_predicate` 并通过 `filter_dispatch_candidates` 统一执行费用锁与谓词过滤（**预留钩子④**），锁开启时绝不静默切入按量 API 渠道。
- **AC02**：蓝图发车确认弹窗的 `policySlot`（`data-launch-policy-slot="true"`）挂载「仅用已确认套餐」开关与备用链摘要，状态透传至 `startRun`，开启且阵容含按量渠道时给出清晰提示并阻止误发车。
- **AC03**：新增三域隔离 `web/src/lib/providerQuota.ts` 及单测，严格区分 `account_quota` / `channel_cooldown` / `assistant_local` 三域，按供应商隔离且倒计时归零自动恢复。
- **AC04**：`QuotaStatus.tsx`、`QuotaPopover.tsx`、`ProjectPricing.tsx` 接入 `lib/providerQuota.ts`（`ProjectPricing` 宽表接入 `Sheet`），删净重复自算配额逻辑，现有前端单测全部通过。
- **AC05**：`<ModelPicker />` 支持可选 `sortContext` 智能排序（就绪/未冷却/符合套餐锁优先，冷却或受限项后置并提示），保持搜索、渠道分组、渠道隔离窗口与 `getOptionDisabledReason` 不退化，单测覆盖完整。
- **AC06**：全部前端检查、构建、体量预算（含 `engine.py <= 150`、`web_server.py <= 120`）与全量 Python 回归门禁全绿通过。
