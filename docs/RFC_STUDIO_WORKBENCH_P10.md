> Archived 2026-12-05: archived copy of the completed Studio Workbench Phase 10 RFC (`.baton/00_RFC.md`), delivered and merged into `main` (`ca8b7e0`); `.baton/00_RFC.md` promoted to Phase 11 (Plan Lint). Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 10: 分级审批策略与运行中动态授权

- **状态**：已立项生效（用户已授权写入 `.baton/00_RFC.md`）。
- **日期**：2026-12-04
- **来源**：综合 **Gemini 4 Carbon (Medium)**、**Claude Fable 5.2 (Medium)** 与 **GPT-6.2 Astra (Xhigh)** 三方代码核对与架构裁决定稿（底稿备份见 [RFC_APPROVAL_POLICY.md](../docs/RFC_APPROVAL_POLICY.md)）。

### 三方会审关键裁决摘要

| 议题 | 三方收敛裁决 | 核心依据（对应现行代码事实） |
| --- | --- | --- |
| **工作流与审批解耦** | `mode`（`overnight` / `panel` / 兼容 `interactive`）与 `lean_flow` 仅决定编排拓扑；新增独立 `approval_policy`，且不占用顶层阵容字段 `preset` | `engine.py` 中 `interactive` 原先无任何审批分支；顶层 `preset` 已被阵容预设占用（`web_server.py:3506`） |
| **单一事实源与快照隔离** | 仅持久化规范化门禁集合 `gates`，档位名（`step_by_step` / `smart_guard` / `final_gate_only` / `custom`）由 `gates` 确定性派生；发车时写入运行事件快照，运行中绝不读取实时热重载的 `baton.toml` | `config.py:616` 按文件修改时间热重载且恢复时 `reload(force=True)`，直读配置会导致在途运行行为漂移与谱系不可复现 |
| **首期档位与默认推荐** | 新配置与 Studio 发车默认推荐 **`smart_guard`**；已有显式旧配置按原义展开兼容（不静默放宽权限）；**`full_auto`（自动合并主分支）延后至独立下期** | `_approve_lineage` 位于 Web 层锁内（`web_server.py:3940`），且空门禁返回 0、门禁回执缺候选提交 SHA、备份标签建于发车时而非合入前基准 |
| **细粒度门禁收敛** | 保留 3 个可调门禁（`task_scope_amendment`、`milestone_amendment`、`milestone_signoff`）+ 1 个首期固定开启门禁（`final_merge`）；砍掉 `task_escalation` 与运行期 `rfc_signoff` | 任务内升级位于 `_execute_task` 循环中途且未持久化循环上下文；RFC 签字已在发车确认完成，旧 `rfc_signoff` 记弃用告警后忽略 |
| **免审闭环防漏检** | `task_scope_amendment` 免审时**严禁直接合入未获 `PASS` 的代码**；必须仅限里程碑叶子任务、具备真实通过的机械门禁回执，并以策略署名（严禁伪造人工批准文案）触发单次范围内复审获 `PASS` 后方可合入并登记 `scope_deferred`，由里程碑第 0 轮专项补齐与销账 | 直接合入 `PLAN_AMENDMENT` 会放过白名单内真缺陷，且非叶子任务提前标通过会导致同里程碑下游依赖任务消费半成品适配器 |
| **运行中动态授权安全** | 每个卡点分配独立 `decision_id` 与类型；中途切档仅追加策略版本、不自动拉起守护进程；「同类自动放行」仅对策略门禁展示，在同一数据库事务内仅重置同类等待项，绝不误放行并发 Git 冲突 | `db.py:922` 无任务 ID 批准会重置全部等待任务，`ContextDrawer.tsx` 与 `GuidedDecisionModal.tsx` 分别承载里程碑级与任务级卡点 |

## Goals

1. **将二元审批拆分为可配置的分级审批策略（`ApprovalPolicy`）**：消除以往“无人工值守仍频繁因单任务白名单范围缺口挂起等待”与“人工干预无粒度区分”的痛点。将编排拓扑（`mode` / `lean_flow`）与人工审批边界彻底正交解耦，在项目默认设置与发车确认栏提供 **`step_by_step`（步步确认）**、**`smart_guard`（智能托管，默认推荐）**、**`final_gate_only`（仅终验把关）** 三档预设及三项可调细粒度开关（单任务范围缺口 `task_scope_amendment`、里程碑修订 `milestone_amendment`、里程碑例行签字 `milestone_signoff`，外加首期固定开启的最终合并 `final_merge`），手调组合不匹配预设时自动标示为 `custom`（自定义）。
2. **建立“免打扰但不漏检、不丢活”的受控挂账与里程碑销账闭环**：在 `smart_guard` 与 `final_gate_only` 下，当里程碑叶子任务通过物理路径白名单与真实机械门禁回执，仅因需改动 `allowed_paths` 之外的共享模块而被审校提出 `PLAN_AMENDMENT` 时，引擎以项目审批策略名义（严禁伪造人工批准措辞）执行单次白名单内质量复审；确认白名单内产物合格（`PASS`）后先行合入里程碑分支并登记结构化挂账项（`scope_deferred`），不发送半夜告警通知；随后在该里程碑收口阶段由具备全仓写权限的 `critical_executor` 执行专项第 0 轮集成补齐（不挤占常规审校驳回轮次），并经里程碑门禁与审校逐项核验销账（`scope_deferred_resolved`）。里程碑级自动收敛耗尽轮次后退回 `WAITING_HUMAN` 而非直接判 `FAILED`，保住隔夜成果可续跑。
3. **提供运行中动态授权与零黑盒审计晨报**：支持在施工页决策面板勾选「本次运行后续同类卡点自动放行」（单次运行临时生效，同一事务内幂等放行同类卡点且绝不触碰并发代码冲突），支持在「运行总览」中途切换运行策略基线（仅作用于后续决策点，若当前卡点已被新策略免除则在原决策面提供单主按钮显式确认放行），并将所有策略放行、挂账、销账与策略变更以引擎或人工署名完整计入 `report.py` 晨报、实时事件流、脱敏导出与最终验收页。

## Constraints

- **标准库与兼容性边界**：后端保持 Python 3.11+ 纯标准库实现，`tests/test_stdlib_only.py` 持续通过；不引入第三方依赖，不改动 `web/package-lock.json`。保留现有 `WorkflowMode`（`overnight` / `panel` / `interactive`）与顶层阵容 `preset` 字段语义，新增字段统一置于 `approval_policy` 对象下。替换 `.baton/00_RFC.md` 前须经用户明确指令，四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状。
- **配置迁移与运行快照不可变性**：`baton.toml` 的 `[policies].require_human_approval_at` 继续作为持久化键，仅存储规范化后的门禁键集合，`preset` 一律由门禁集合确定性反推，禁止预设名与门禁数组双写落盘。旧值 `"plan_amendment"` 规范化展开为 `["task_scope_amendment", "milestone_amendment"]`；旧值 `"rfc_signoff"` 记录一条弃用告警后忽略；非字符串元素、未知门禁名或缺失 `"final_merge"` 的配置在解析与接口入口直接抛 `ValueError` / 返回 `400`。未显式配置该键的新项目默认取 `smart_guard`（`["milestone_amendment", "final_merge"]`）；已显式写入旧数组的存量配置严格按展开结果执行，绝不静默放宽用户既有授权；未携带 `approval_policy` 的 `mode = "interactive"` 请求固定映射为 `step_by_step`，`overnight` 与 `panel` 取项目 `[policies]` 解析结果。运行创建时在派发前将生效门禁集、策略版本号与来源写入运行事件快照；运行中途修改 `baton.toml` 热重载仅影响后续新发车，绝不改变在途运行行为。停止重规划生成的子运行继承父运行最新 `run_baseline` 策略，标为 `run_ephemeral` 的单次运行临时放行、历史 `decision_id` 与单次人工批准均不跨代继承。
- **物理安全与不可绕过硬底线**：任何审批档位均不得绕过物理路径白名单（`git_ops.py` 含未跟踪目录展开校验）、符号链接越界拦截、`[limits]` 硬限额熔断（进入 `PAUSED`）以及真实 Git 代码合并冲突（`MergeConflictError` 进入独立的 `merge_conflict` 人工卡点；关闭 `auto_resolve_merge_conflicts` 时普通合并冲突同样归一为 `MergeConflictError` 而非通用 `GitError`）。界面与文档统一表述为「零策略性审批打断」，并明示上述硬底线停机条件。
- **挂账证据、叶子约束与诚实归因**：仅当任务同时满足（a）为当前里程碑内的叶子任务（同里程碑无其他任务的 `depends_on` 指向该任务）、（b）具有非空 `allowed_paths` 且物理白名单校验通过、（c）若任务配置了 `verify_cmd` 且开启机械门禁则当前候选产物具备真实 `exit_code == 0` 门禁回执（无配置 `verify_cmd` 时须在二次复审中核验静态产物完整性）、（d）注入策略放行说明后的二次审校返回 `PASS` 并给出指向 `allowed_paths` 之外的结构化缺口条目时，方可登记 `scope_deferred`。若二次审校返回 `MINOR_FIX` / `MAJOR_REWORK`，必须走常规返工循环修复白名单内缺陷；若二次审校仍返回 `PLAN_AMENDMENT`、缺口涉及新产品需求或违反 RFC 排除项，必须回退 `WAITING_HUMAN`。策略放行注入的提示词与事件必须写明 `project approval policy` 与所依据的策略事件 ID，严禁伪造 `human project owner explicitly approved` 文案，且自动放行与挂账全程零桌面/Webhook 告警投递。
- **Unslop 九遍规则与 Studio 视觉契约**：遵循 Unslop（`heydamir/unslop`，CC BY 4.0）九遍检查顺序与 Studio Phase 4 石墨中性色阶，通过 [tokensContract.test.ts](../web/src/styles/tokensContract.test.ts) 强校验：字号严格限五级令牌、字重限 `400/500/600`、间距吸附 `4px` 网格、计数启用 `tabular-nums`；绿色令牌（`--status-passed`）仅限真实门禁回执使用，策略标签与挂账计数一律使用中性文本与边框令牌；严禁表情符号、渐变发光、卡片套卡片与呼吸脉冲动画；每个操作面（发车确认框、任务决策弹窗、上下文抽屉运行面板）在任意状态下最多保留一个 `data-primary="true"` 主按钮；中英文文案键严格对称，英文句首大写且纯 ASCII。
- **施工纪律**：每轮仅推进一个可验证目标，追加 `LOG.md` 与 `LOG-INDEX.md` 记录；四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状。

## Non-Goals

- 在本期实现无需人工确认自动将运行分支合入基准分支（`main`）的 `full_auto`（`final_merge = false`）能力；该能力须待独立下期完成引擎内共享合并服务、非空门禁精确候选 SHA 对账、`pre_merge_head` 备份标签与 Git/SQLite 崩溃恢复对账后再行立项。
- 引入单任务角色自动升级前的人工审批停点（`task_escalation`）或运行启动后的二次 `rfc_signoff` 引擎停点。
- 允许非叶子任务在同里程碑下游消费者尚未获取依赖实现前跳过范围缺口直接放行，或允许绕过物理路径白名单在单任务阶段跨出 `allowed_paths` 写文件。
- 为 CLI 或 MCP 新增破坏向后兼容的必填启动参数（CLI 与 MCP 通过可选策略参数及 `[policies]` 默认值平滑接入）。

## Architecture & Deliverables

| 分期 | 可独立验收的交付范围 | 对应验收条目 |
| --- | --- | --- |
| **M1 · 策略契约、兼容解析与运行快照隔离** | `config.py` 四门禁规范化与三档预设派生；Web / CLI / MCP 启动快照落盘与热重载隔离；谱系子运行 `run_baseline` 继承；`GET/POST /api/config/roles` 项目默认策略读写 | 第 1–4 条 |
| **M2 · 受控挂账复审、里程碑第 0 轮补齐与销账闭环** | 叶子任务判定、门禁回执核验、策略署名二次审校、`scope_deferred` 落盘；里程碑修复计数持久化、第 0 轮专项补齐、`scope_deferred_resolved` 销账拦截；里程碑修订限轮收敛退回 `WAITING_HUMAN` 与 `milestone_signoff` 间歇停点 | 第 5–9 条 |
| **M3 · 有类型卡点、运行中动态授权与并发事务守卫** | 卡点 `decision_id` 与 `decision_kind` 持久化；`/resolve` 幂等键、策略版本校验与同类卡点定点批量重置；`POST /api/runs/<id>/approval-policy` 运行中切档与免唤醒单主按钮衔接；关闭自动解冲突时的 `MergeConflictError` 归一 | 第 10–12 条 |
| **M4 · Studio 四处界面、晨报聚合与全范围核验** | `ProjectDefaults.tsx`、`GuidedLaunchBar.tsx`、`GuidedDecisionModal.tsx`、`ContextDrawer.tsx` 接入；`report.py`、`liveEvents.ts`、`case_export.py` 事件分类与晨报/验收页投影；Unslop 与双语双主题多端核验 | 第 13–16 条 |

### M1 · 策略契约、兼容解析与运行快照隔离

1. **规范门禁枚举与预设反推（[config.py](../src/vibebaton/config.py) + [schemas.py](../src/vibebaton/schemas.py)）**：
   - 定义四个合法门禁键：`ALLOWED_APPROVAL_GATES = ("task_scope_amendment", "milestone_amendment", "milestone_signoff", "final_merge")`，首期强制要求 `"final_merge"` 在集合内。
   - 定义三档标准预设映射（顺序固定去重）：
     - `step_by_step`：`("task_scope_amendment", "milestone_amendment", "milestone_signoff", "final_merge")`
     - `smart_guard`：`("milestone_amendment", "final_merge")`
     - `final_gate_only`：`("final_merge",)`
     - 其余包含 `"final_merge"` 的合法子集（如旧默认展开后的 `("task_scope_amendment", "milestone_amendment", "final_merge")`）反推 `preset = "custom"`。
   - `PolicySettings` 默认值更新为 `smart_guard` 对应的 `["milestone_amendment", "final_merge"]`。解析 `require_human_approval_at` 时校验列表及元素均为 `str`：遇到 `"plan_amendment"` 展开为 `"task_scope_amendment"` 与 `"milestone_amendment"`；遇到 `"rfc_signoff"` 记录弃用日志并剔除；遇到未知字符串、非字符串或结果不含 `"final_merge"` 时抛 `ValueError`（保留 `full_auto` 作为已知但首期未启用预设名，报错信息明确提示首期必须保留 `final_merge`）。
2. **发车快照与谱系继承（[web_server.py](../src/vibebaton/web_server.py)、[cli.py](../src/vibebaton/cli.py)、[mcp_server.py](../src/vibebaton/mcp_server.py)）**：
   - Web（`/api/runs/start`）、CLI（`baton start` 可选 `--approval-preset`）与 MCP（`baton_start` 可选 `approval_preset`）统一经过同一套策略解析器，在创建运行事务内写入初始策略事件 `approval_policy_updated`（`actor = "human"` 或 `"engine"`，`payload = { "version": 1, "gates": [...], "preset": "...", "scope": "run_baseline", "source": "explicit" | "project_default" | "legacy_interactive" | "lineage_inherited" }`），同步镜像至 `guided_launch_selection.approval_policy`。相同发车幂等键重发时原样返回既有运行，不覆写策略快照。
   - 引擎在所有决策点一律从该运行的事件流读取最新生效门禁集（`effective_approval_policy(run_id)`），绝不读取 `self.cfg.policies.require_human_approval_at` 实时热重载值。
   - 停止重规划创建子运行时，默认继承父运行最新一条 `scope == "run_baseline"` 的门禁集（忽略父运行 `scope == "run_ephemeral"` 的临时放行），并在发车栏向用户展示可改选。
   - `GET /api/config/roles` 与 `POST /api/config/roles` 扩展 `policies.approval_policy`（返回 `{ gates, preset }`，支持写入预设名或门禁数组并落盘至 `baton.toml` 的 `require_human_approval_at`）。

### M2 · 受控挂账复审、里程碑第 0 轮补齐与销账闭环

1. **单任务 `PLAN_AMENDMENT` 策略复审与叶子挂账（[engine.py](../src/vibebaton/engine.py) + [schemas.py](../src/vibebaton/schemas.py)）**：
   - 扩展 `ReviewVerdict` 可选结构化字段 `deferred_items: list[DeferredScopeItem]`（每项含 `criterion_ref: str`、`missing_behavior: str`、`suggested_paths: list[str]`、`verification_hint: str`）。
   - 当任务在 `_execute_task` 收到审校 `PLAN_AMENDMENT` 时：
     - 若生效策略包含 `task_scope_amendment`，或该任务不是当前里程碑内的叶子任务，或任务无非空 `allowed_paths`，或任务配置了 `verify_cmd`（且开启 `machine_gate_before_ai_review`）但当前候选状态无 `exit_code == 0` 门禁回执：进入 `WAITING_HUMAN`（`decision_kind = "task_scope_amendment"`）。
     - 若生效策略不含 `task_scope_amendment` 且满足上述前置条件：引擎构造策略范围说明（`source = "policy"`，写明依据项目审批策略版本 `vN` 延后跨路径集成工作，要求审校员仅对 `allowed_paths` 内已交付文件的正确性、契约一致性与测试质量给出结论，并将跨路径缺口填入 `deferred_items`），对当前工作树产物执行**至多 1 次**白名单内复审：
       - 二次审校返回 `MINOR_FIX` 或 `MAJOR_REWORK`：进入原有任务返工循环（消耗 `reject_count`），修复白名单内缺陷后重新门禁与审校；
       - 二次审校返回 `PASS`（且提取到指向 `allowed_paths` 之外合法仓库相对路径的 `deferred_items` 或明确范围延后说明，经路径规范化校验不含新产品范围冲突）：合入里程碑分支，并在同一完成流程写入 `scope_deferred` 事件（`actor = "engine"`，含稳定 `deferral_id`、`milestone_id`、`source_task_id`、`commit_sha`、`policy_event_id`、`items`），**不调用** `_emit_attention(category="waiting_human")`；
       - 二次审校仍返回 `PLAN_AMENDMENT` 或目标含糊越界：安全退回 `WAITING_HUMAN`（`decision_kind = "task_scope_amendment"`）。
   - 同步补齐角色升级路径：若任务此前因机械门禁自愈失败升级至 `critical_executor`，仍须经过微审（不可因升级跳过审校而丢失质量与范围核验）。
2. **里程碑第 0 轮专项补齐、计数持久化与销账（[engine.py](../src/vibebaton/engine.py)）**：
   - 将里程碑已消耗的常规修复轮数持久化至事件流/状态表，守护进程重启恢复后继续沿用剩余配额，不从零重置。
   - 进入 `_run_milestone_gate_and_review` 时，汇总本里程碑全部未关闭的 `scope_deferred` 条目：
     - 若存在未关闭条目且尚未执行过挂账补齐轮，先启动**第 0 轮专项集成补齐**（调用 `critical_executor`，注入全部挂账条目的来源任务、缺失行为、建议路径与验证提示，此轮不扣减 `max_review_rejects`），完成后再执行里程碑机械门禁与 `milestone_reviewer` 审校；若无挂账条目则直接执行里程碑门禁，零额外调用。
     - `milestone_reviewer` 的提示词显式列出本里程碑待销账的 `deferral_id` 清单，要求逐项核对集成实现与门禁回执；仅当里程碑门禁 `exit_code == 0` 且审校返回 `PASS` 确认全部挂账项已关闭时，写入 `scope_deferred_resolved`（`actor = "engine"`，`deferral_ids`、`milestone_commit_sha`）并标记里程碑 `PASSED`。
   - 当里程碑审校返回 `PLAN_AMENDMENT` 时：若生效策略包含 `milestone_amendment`，进入 `WAITING_HUMAN`（`decision_kind = "milestone_amendment"`）；若不含（`final_gate_only`），在原 RFC 授权范围内转入 `critical_executor` 常规修复循环（与审校驳回共享持久化的 `max_review_rejects` 配额），配额耗尽仍未获 `PASS` 时转入 `WAITING_HUMAN`（`decision_kind = "milestone_amendment"`）并推送一次 `waiting_human` 提醒，保住已修成果供人工裁决续跑。
3. **里程碑间例行签字（`milestone_signoff`）**：
   - 当生效策略包含 `milestone_signoff` 且当前通过的里程碑**不是最后一个里程碑**时，在 `milestone_passed` 落盘后、下一里程碑创建分支前，将运行置为 `WAITING_HUMAN` 并登记运行级卡点（`decision_kind = "milestone_signoff"`，绑定当前里程碑 `id` 与通过时的分支 `commit_sha`）。用户批准后记录已签字检查点，恢复执行直接进入下一里程碑，绝不重复询问同一里程碑；最后一个里程碑直接进入既有的 `READY_FOR_FINAL_GATE`。

### M3 · 有类型卡点、运行中动态授权与并发事务守卫

1. **有类型卡点模型与冲突分类修正（[db.py](../src/vibebaton/db.py) + [git_ops.py](../src/vibebaton/git_ops.py) + [engine.py](../src/vibebaton/engine.py)）**：
   - 每次进入 `WAITING_HUMAN` 均生成唯一 `decision_id`，在事件与状态快照中记录 `decision_kind`（`"task_scope_amendment"` | `"milestone_amendment"` | `"milestone_signoff"` | `"merge_conflict"` | `"general"`）、`milestone_id`、`task_id`（里程碑级为 `null`）及候选提交 `candidate_sha`。若任务级卡点在人工批准恢复时原临时分支/工作树已清理，引擎按既有重跑契约带批准上下文重新执行并重新通过机械门禁，严禁将旧门禁回执套用于新生成产物。
   - 修正 `git_ops.py` 合并分支路径：当 `auto_resolve_merge_conflicts = False` 发生 Git 合并冲突时，同样抛出 `MergeConflictError`（而非通用 `GitError`），确保任何档位下代码冲突均稳定进入 `decision_kind = "merge_conflict"` 的 `WAITING_HUMAN` 卡点。
2. **定点批准、同类自动放行与幂等锁（`POST /api/runs/<id>/resolve`）**：
   - 请求扩展可选参数 `decision_id`、`expected_policy_version`、`idempotency_key` 与 `auto_approve_same_kind: bool`（默认 `false`）。仅当 `decision_kind` 属于 `("task_scope_amendment", "milestone_amendment", "milestone_signoff")` 时允许 `auto_approve_same_kind = true`，对 `merge_conflict` 或 `general` 传 `true` 直接返回 `400`。
   - 在 `BEGIN IMMEDIATE` 事务内校验：相同 `idempotency_key` 重放直接返回原响应；若目标 `decision_id` 已消费或 `expected_policy_version` 与当前最新策略版本不一致，返回 `409 Conflict` 及最新状态，防止双标签页竞态或旧页面误批同一任务的新卡点。
   - 校验通过后在同一事务内：（a）消费当前卡点并写入 `human_decision`（人为点击时 `actor = "human"`）；（b）若勾选 `auto_approve_same_kind`，追加一条 `approval_policy_updated`（`scope = "run_ephemeral"`，`version = prev + 1`，从有效门禁集移除该 `decision_kind`），并**仅**将该运行下其余正处于 `WAITING_HUMAN` 且 `decision_kind` 完全相同的等待项一并重置为可执行态、逐项写入 `auto_approved`（`actor = "engine"`，`source = "policy"`，`policy_event_id`），其余不同类型卡点（如并发的 `merge_conflict`）保持 `WAITING_HUMAN` 原状不动；（c）仅当该运行已无任何未决 `WAITING_HUMAN` 卡点、运行未处于 `PAUSED` / 停止重规划且旧执行器已退出时，将运行置回 `RUNNING` 并拉起守护进程（守护进程启动失败时保留已落盘批准并允许无副作用重试拉起）。
3. **运行中途切换策略基线（`POST /api/runs/<id>/approval-policy`）**：
   - 接收 `{ gates, expected_policy_version, idempotency_key }`，校验 `"final_merge"` 仍在集合内后追加 `approval_policy_updated`（`actor = "human"`，`scope = "run_baseline"`，`version = prev + 1`）。
   - **纯切档接口绝不自动重置已挂起任务，也绝不拉起守护进程**，新策略从下一个决策点起生效；若切向更严格档位，不影响已完成任务。若当前运行正处于 `WAITING_HUMAN` 且存在至少 1 个卡点的 `decision_kind` 已被新策略免除，前端原决策面将唯一主按钮切换为「按新策略放行 N 项并继续」（写明具体效果，如“将范围缺口转交里程碑收口补齐”），用户点击后走 `/resolve` 同一并发守卫路径（标记 `source = "policy_apply"`）安全恢复。

### M4 · Studio 四处界面、晨报聚合与全范围核验

1. **四处 Studio 界面接入（严格遵守单主按钮与平铺令牌规范）**：
   - **项目默认设置（[ProjectDefaults.tsx](../web/src/components/settings/ProjectDefaults.tsx)）**：在预算档位同级新增带 `<ScopeBadge scope="project" />` 的「默认审批策略」平铺单选组（`步步确认` / `智能托管（推荐）` / `仅终验把关`）与可展开的「细粒度审批点」复选组（三项可调开关 + 置灰锁定的「合入主分支前最终验收（本期必选）」），手调后预设指示自动变为「自定义」，同步更新 `projectCache.test.ts`。
   - **发车栏与启动确认框（[GuidedLaunchBar.tsx](../web/src/components/guided/GuidedLaunchBar.tsx)）**：发车栏展示当前生效审批档位摘要，支持本次发车前改选而不污染 `baton.toml`；启动确认弹窗明确列出本次生效档位、开启的人工门禁及不可绕过的硬底线提示，弹窗内仅保留「确认启动」唯一主按钮。
   - **任务级决策弹窗（[GuidedDecisionModal.tsx](../web/src/components/guided/GuidedDecisionModal.tsx)）与里程碑/运行级上下文抽屉（[ContextDrawer.tsx](../web/src/components/guided/ContextDrawer.tsx)）**：两处决策面统一识别 `decision_kind`；仅在策略门禁类卡点渲染默认未勾选的复选框「本次运行后续同类卡点自动放行」；「运行总览」面板展示当前生效策略档位与版本号并提供切档入口；当新策略已覆盖当前等待卡点时，两处决策面各自将本面唯一 `data-primary="true"` 主按钮更新为「按新策略放行 N 项并继续」。
2. **晨报、实时事件流与验收页投影（[report.py](../src/vibebaton/report.py)、[case_export.py](../src/vibebaton/case_export.py)、[liveEvents.ts](../web/src/i18n/liveEvents.ts)）**：
   - 在 `derive_briefing` 新增一等计数 `scope_deferred`、`scope_deferred_resolved`、`auto_approved`、`policy_updated` 及尚未销账数 `open_scope_deferrals`，四类事件均不再落入 `other`（`other == 0`），且支持在超过默认 20 条重点摘要窗口时按运行查询完整挂账与策略放行明细。
   - 晨报与最终验收页明确区分「人工批准」与「按策略自动放行 / 挂账补齐」，每条挂账项展示来源任务、关联验收条款与销账回执链接，脱敏导出（`case_export.py`）同步纳入四类事件映射。

## Verification & Acceptance Criteria

1. 在 Python 与前端配置测试中验证规范化与反推：`require_human_approval_at = ["rfc_signoff", "plan_amendment", "final_merge"]` 解析为 `("task_scope_amendment", "milestone_amendment", "final_merge")`、派生 `preset == "custom"` 并产生一条 `rfc_signoff` 弃用告警；未配置该键时默认等于 `smart_guard`（`("milestone_amendment", "final_merge")`）；传入未知键、非字符串或不含 `"final_merge"` 的列表（含请求 `full_auto`）在 `config.py` 与 Web/CLI/MCP 入口均在派发前被拒绝。
2. 覆盖 `overnight`、`panel`、`interactive` 三种 `mode` ×（省略策略 / 显式策略 / 存量项目配置）矩阵：省略策略时 `interactive` 固定生成 `step_by_step` 快照，`overnight` 与 `panel` 生成项目配置快照；顶层阵容 `preset` 字段语义保持不变；相同启动幂等键重试仅创建一条运行且策略快照不变。
3. 启动一条 `smart_guard` 运行后，在中途直接修改磁盘 `baton.toml` 的 `require_human_approval_at` 为全开并刷新文件修改时间，断言在途运行的决策点仍严格按发车事件快照免审推进，不受配置文件热重载影响。
4. 对一条运行先执行「运行总览」切档至 `final_gate_only`（`run_baseline`），再模拟一次 `run_ephemeral` 临时放行后触发停止重规划创建子运行：断言子运行继承的是 `run_baseline` 而非 `run_ephemeral`，且父运行的 `decision_id` 与人工批准记录均不跨代生效。
5. 构造含真实可执行脚本的隔离 OOXML 夹具复现 `DeskPilot` 场景：叶子任务 `M1-T05`（`allowed_paths` 仅限测试 JSON，`verify_cmd` 校验 JSON 语法为 `0`）首次审校因适配器缺工作簿级断言返回 `PLAN_AMENDMENT`。在 `smart_guard` 下断言：（a）引擎未直接合入，而是发起携带 `project approval policy`（不含 `human project owner`）的二次审校；（b）二次审校返回 `PASS` 与结构化挂账项后，任务提交仅含白名单内 JSON，登记 `scope_deferred`（`actor = "engine"`），全程人工决策数为 `0`、桌面与 Webhook `waiting_human` 通知投递数为 `0`；（c）里程碑第 0 轮自动调用 `critical_executor` 补齐适配器断言且未扣减 `max_review_rejects`；（d）补齐前旧适配器无法检出工作簿级错误、补齐后里程碑门禁与审校核验通过并写入 `scope_deferred_resolved`，运行最终停在 `READY_FOR_FINAL_GATE`。
6. 在第 5 条夹具上分别注入四种反例并逐一断言：（a）二次审校发现 JSON 本身有语法或契约缺陷返回 `MINOR_FIX` 时，任务进入返工循环而非带病合入；（b）任务的 `verify_cmd` 返回非零或被跳过时，不得登记 `scope_deferred`；（c）同里程碑存在下游任务 `M1-T06` 依赖 `M1-T05`（非叶子任务）时，`M1-T05` 收到 `PLAN_AMENDMENT` 进入 `WAITING_HUMAN` 而非提前放行导致 `M1-T06` 消费半成品；（d）无任何 `scope_deferred` 的里程碑不触发第 0 轮 `critical_executor` 调用。
7. 分别在 `scope_deferred` 刚落盘后及里程碑修复循环第 1 轮中途重启守护进程：恢复后未关闭挂账项不丢失、不重复合并，已消耗的里程碑修复轮数从持久化状态恢复而非归零；只要仍有未销账条目，里程碑绝不标为 `PASSED`。
8. 在 `final_gate_only` 下模拟里程碑审校连续返回 `PLAN_AMENDMENT` 直至耗尽 `max_review_rejects`：断言运行与里程碑状态转入 `WAITING_HUMAN`（`decision_kind = "milestone_amendment"`）而非 `FAILED`，人工批准并附指导意见后可原地续跑至完成。
9. 在 `step_by_step`（含 `milestone_signoff`）下运行双里程碑计划：`M1` 通过后、`M2` 创建分支前运行停在 `WAITING_HUMAN`（`decision_kind = "milestone_signoff"`）；批准后恢复进入 `M2` 且重启守护进程不会对 `M1` 重复索要签字；最后一个里程碑 `M2` 通过后直接进入 `READY_FOR_FINAL_GATE`，不产生多余的间歇签字停点。
10. 在同一运行中同时构造任务 A（`task_scope_amendment`）与任务 B（关闭自动解冲突后触发的真实 Git 合并冲突，`merge_conflict`）两个 `WAITING_HUMAN` 卡点：（a）任务 B 严禁显示「同类自动放行」复选框；（b）在任务 A 勾选「本次运行后续同类自动放行」提交后，任务 A（及同运行可能并存的同类任务 C）在同一事务内获批重置，而任务 B 保持 `WAITING_HUMAN`，运行仍为 `WAITING_HUMAN` 且守护进程启动数为 `0`；（c）随后人工解决任务 B 并批准后，守护进程恰好拉起 `1` 次。
11. 验证动态授权并发与状态守卫：（a）双标签页携带同一 `decision_id` 但不同幂等键并发提交，或携带过期 `expected_policy_version` 提交时，后者稳定返回 `409` 且不污染新卡点；（b）仅调用 `POST /api/runs/<id>/approval-policy` 切档时，守护进程启动数为 `0`，已挂起卡点保持 `WAITING_HUMAN`，原决策面唯一主按钮变为「按新策略放行 N 项并继续」；（c）当运行同时处于手动暂停、硬限额 `PAUSED`、停止重规划或旧执行器尚未退出时，批准或应用新策略均不会违规拉起守护进程。
12. 验证任务级卡点清理后恢复：当已在 `WAITING_HUMAN` 的任务因离开 `_execute_task` 清理了临时工作树，后续获人工或新策略放行恢复时，引擎重新生成产物并重新执行 `verify_cmd` 取证，绝不复用旧提交的门禁回执。
13. 验证 `derive_briefing`、`liveEvents.ts` 与 `case_export.py`：包含 `scope_deferred`、`scope_deferred_resolved`、`auto_approved`、`approval_policy_updated` 的运行在晨报中准确统计各项计数与未销账数，`other` 计数为 `0`，超过 20 条重点事件时仍能查全挂账明细；晨报与验收页清晰区分「人工批准」与「策略自动处理」，并可从挂账项跳转查看对应里程碑门禁回执。
14. 新增与修改的全部前端组件通过 `tokensContract.test.ts` 与 Unslop 九遍检查：每个操作面（发车确认框、`GuidedDecisionModal`、`ContextDrawer`）在各状态下 `data-primary="true"` 按钮数至多为 `1`；策略与挂账徽标零 `--status-passed` 绿色令牌、零表情符号、零循环脉冲动画；中英文文案键完全对称且英文纯 ASCII 句首大写。
15. 在 `1280×860` 桌面纯键盘与 `375×812` 触屏宽度下覆盖中英文与深浅主题，完整走通「项目默认设置改选 → 发车栏单次覆盖与确认框核对 → 施工中切档与同类自动放行 → 晨报与终验页核对挂账销账记录」，焦点环清晰可见且全程零横向溢出。
16. 全量 Python 单元测试、前端测试、TypeScript 类型检查与生产构建全部通过。

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## Roadmap After This RFC (information only)

本节仅供路线图参考，不属于本期施工范围：在后续独立分期中完成引擎层共享最终合并服务、非空最终门禁精确候选 SHA 对账、`pre_merge_head` 备份标签与 Git/SQLite 崩溃对账后，再行开放 `full_auto`（`final_merge = false`）自动合入基准分支能力。
