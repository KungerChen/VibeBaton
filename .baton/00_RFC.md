# VibeBaton Studio · Step 6（Phase 36）：异构审核职责分离（`review_separation`）

**RFC v1.0 · 基线 `main@692453e3`（Step 3–5 四处前序预留钩子①–④ 已全部就位）**

本期对应[三方会审决议](docs/design/TRI_REVIEW_DECISIONS_20261218.md)第三节、第五节 **Step 6（`Phase 36` 异构审核职责分离，M1–M3）**及第六节第 4、5 条拍板。目标是确保代码编写模型与审核模型在可控档位下实现异构职责分离，直接消费前序四处预留钩子（① `model_catalog.canonical_model_key`、② `ModelPicker.getOptionDisabledReason`、③ `GuidedLaunchBar.policySlot`、④ `engine._invoke_role` 的 `candidate_predicate`）。

## Goals

1. **M1 — 纯函数策略、配置与接口预检（`P36-M1`）**：
   - 新建纯函数模块 `src/vibebaton/review_separation.py`（控制 `engine.py`、`web_server.py` 单文件净增均 `<= 200` 行）：
     - 统一命名：`[policies].review_separation`（`"relaxed" | "default" | "strict"`）、事件前缀 `review_separation_*`、错误码 `review_separation_unsatisfiable` / `REVIEW_SEPARATION_CONFLICT`。
     - 身份归一复用 `model_catalog.canonical_model_key(provider, model, models=...)`（预留钩子①），排除人工签收 L0（`brainstorm_and_final_gate` / `human_gate_node`）。
     - **激活门槛（发车时冻结入运行快照，运行中冷却不导致规则自动休眠）**：扣除 `host_native`、未就绪渠道、未核实身份及当次运行费用锁（`subscription_only`）后，若 $|\mathcal{M}_{\text{review}}^{\text{run}}| \ge 2 \land |\mathcal{M}_{\text{exec}}^{\text{run}}| \ge 1$ 则激活，否则休眠不阻塞单模型用户。
     - **三档口径**：
       - `strict`：单向因果排斥（逐任务微审 `review ∉ W(T)`、里程碑大审 `milestone_reviewer ∉ W(M)`，涵盖全部写入源：任务执行/备用/升档/专家接管、常规修复、第 0 轮挂账修复及自动冲突解决器实际改码）+ 窄反向守卫（审过任务 `T` 当前候选的模型不得再接管/修复 `T`；审过 `M` 的模型不得担任 `M` 的修复席，双模型下修复席优先复用已在 `W(M)` 内的执行型号）。
       - `default`：每个里程碑的 `milestone_reviewer` ≠ 最近一次向该里程碑分支实际写入并集成代码的单一模型。
       - `relaxed`：不限制。
   - **历史兼容与默认模板**：`PolicySettings.review_separation` 默认与旧项目缺键均按 `"relaxed"`（无冻结快照的历史运行恢复同样按 `"relaxed"`）；新项目模板 `baton.example.toml` 显式写入 `review_separation = "default"`（遵循决议第六节第 5 条）。
   - **推荐器协同**：更新 `workflow_recommend.py`（含 `lean` 分支），确保默认推荐阵容自身通过预检。
   - **发车预检与 API 契约保护**：
     - `GET/PUT /api/runs/{id}/node-models` 严格保持原成功响应体零改动（守住 `tests/test_node_models_api.py` 精确顶层键与 `PUT == GET` 断言）；同节点显式自审返回 `409 REVIEW_SEPARATION_CONFLICT`（零事件写入）；跨节点冲突允许分步落库以解开 `{A, B}` 对调死锁。
     - 新增只读 `POST /api/runs/{id}/node-models/preview`（支持 `expected_workspace`），返回冲突详情、替代建议与禁用原因。
     - `POST /api/graph/validate` 仅在请求体显式传 `include_review_separation: true` 时在响应顶层附加 `review_separation` 结构化对象（逆向穿透 `gate_node / merge_node / router_node` 定位上游 `worker_node`，保留 `escalate` 为前向专家写码路径）；严禁改动 `graph_schema.validate_graph()`、`validate_all_presets()`、`localSimulator.ts` 及缺省响应（守住 `tests/test_presets.py` 与 `tests/test_web_server.py` 精确断言）。

2. **M2 — 引擎强制执行、全写入源追踪与 5 锁单次豁免（`P36-M2`）**：
   - 通过预留钩子④（`_invoke_role` 的 `candidate_predicate`）在计划就绪后首次派发前、`plan_signoff` 放行、冷却唤醒及每次实际审核派发前执行硬拦。
   - 记录 `candidate_writer_recorded` 事件追踪全部写入源，并落实窄反向守卫。
   - 遇 429 限流宁等冷却恢复绝不切入同模备用；动态无解走 `_ReviewerUnavailable` 转 `WAITING_HUMAN`（候选保留、`repairs_used` 不增、零自动通过），决策卡提供「改派合规审核模型 / 人工显式单次豁免 / 重做或中止」。
   - **单次豁免（`allow_same_model_once=True`）严守 5 条铁律**：① 仅限人工显式点选（严禁加入 `db.py` 的 `_POLICY_DECISION_KINDS`，不受 `auto_approve_same_kind` 或改策略自动豁免影响）；② 绑定 `(run, node, candidate_sha, round, purpose)`；③ 仍新开独立审核调用（绝不跳过审核）；④ 绝不突破 `subscription_only` 费用锁与授权范围；⑤ 写 `review_separation_waived` 审计事件并在事后 `audit` 核验。

3. **M3 — 三端画布 UI、双语与签收/战报豁免标注（`P36-M3`）**：
   - **蓝图发车确认区（`policySlot` 预留钩子③）**：接入 `Segmented` 三档切换（`relaxed` / `default` / `strict`）、老项目一次性推荐开启 `"default"` 提示条与一键收敛阵容按钮。
   - **施工画布 `NodeModelEditor`（预留钩子②）**：消费 `getOptionDisabledReason` 标注禁用原因，并调用只读 `POST /api/runs/{id}/node-models/preview` 展示跨节点冲突警告与替代建议。
   - **Workflow Lab（`useLabState` + `GraphEditor`）**：显式传 `include_review_separation: true` 展示上游写入者与分离状态（离线 `demo` 模式显示「未评估」），带入蓝图后重走预检；保留 Lab 导览与 `QuickStart`（遵循决议第六节第 4 条）。
   - **双语与签收/战报标注**：在签收页与战报（`report.py` + `GuidedSignOffPanel`）清晰展示 `review_separation_waived` 豁免记录；严守英文纯 ASCII、无 Emoji、无 `/opencode/i` 字样。

## Non-Goals

- 绝不删除 Workflow Lab 导览 `tour/*` 或 `QuickStart`（遵循决议第六节第 4 条）。
- 绝不修改 `graph_schema.validate_graph()`、`validate_all_presets()`、`localSimulator.ts` 或破坏 `tests/test_presets.py`、`tests/test_web_server.py`、`tests/test_node_models_api.py` 现有精确契约断言。
- 不新增外部 Python 或 npm 依赖，不改动 `web/src/styles/tokensContract.test.ts` 护栏。

## Constraints

- 全部改动在隔离分支 `feat/step6-phase36`（工作树 `D:\Projects\VibeBaton-wt-p36`）完成。
- 严格遵循 `AGENTS.md`、经验 `ENG-001`、`ENG-002`、`ENG-005`、`TEST-009`。
- **分工原则**：`bulk_worker`（`opencode_cli:deepseek-v4.1-flash@max`）承担 60%–80% 的单测、配置模板、双语与 UI 常规接入；`critical_executor`（`codex_sub:gpt-6.3-astra@medium`）承担 `review_separation.py` 核心契约、引擎强制执行与 5 锁豁免状态机。
- **动态体量预算与硬门禁**（基线 `692453e3`，生产 `170,009`、测试 `214,959`、合计 `384,968`、首屏主包 gzip `595,720` 字节，+5% 上限 `625,506` 字节）：
  - `python scripts/gen_studio_locations.py --check`
  - `npm.cmd --prefix web run typecheck`
  - `npm.cmd --prefix web test`
  - `npm.cmd --prefix web run build -- --configLoader runner`
  - `python -B -X utf8 scripts/size_budget.py --base 692453e3 --max-net-production 2400 --max-net-total 5600 --max-bundle-gzip 625506 --file-growth src/vibebaton/web_server.py=200 --file-growth src/vibebaton/engine.py=200`
  - 里程碑门禁：`python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`（终审 `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --ref feat/step6-phase36`）

## Acceptance Criteria

- **AC01**：新增纯函数模块 `src/vibebaton/review_separation.py` 与完整单测，准确实现激活门槛冻结、三档口径（`relaxed`/`default`/`strict` 含窄反向守卫与全部写入源）、`canonical_model_key` 归一与 L0 排除；`PolicySettings.review_separation` 默认 `"relaxed"`、`baton.example.toml` 显式 `"default"`；`workflow_recommend.py` 推荐阵容自身通过预检。
- **AC02**：`PUT /api/runs/{id}/node-models` 保持成功响应体零改动，同节点自审返回 `409 REVIEW_SEPARATION_CONFLICT` 且零事件写入，跨节点允许分步对调；新增只读 `POST /api/runs/{id}/node-models/preview`（带 `expected_workspace`）；`POST /api/graph/validate` 仅在 `include_review_separation: true` 时附加顶层 `review_separation` 字段，缺省响应与 8 预设零改动。
- **AC03**：引擎通过 `candidate_predicate`（预留钩子④）在全部硬拦点强制执行职责分离与窄反向守卫，`candidate_writer_recorded` 追踪全部写入源；429 等待冷却不切同模备用；动态无解走 `_ReviewerUnavailable` 转 `WAITING_HUMAN`（候选保留、`repairs_used` 不增）；单次豁免严守 5 条铁律并写 `review_separation_waived` 审计与事后 `audit`。
- **AC04**：蓝图确认弹窗 `policySlot`（预留钩子③）接入 `Segmented` 三档切换、老项目一次性推荐与一键收敛；`NodeModelEditor` 接入 `getOptionDisabledReason`（预留钩子②）与 `/node-models/preview` 冲突提示；Lab 接入显式 `include_review_separation: true` 与离线「未评估」；签收页与战报展示豁免标注，双语完整。
- **AC05**：全部前端检查、构建、体量预算（含 `web_server.py <= 200`、`engine.py <= 200`）与全量 Python 回归门禁全绿通过。
