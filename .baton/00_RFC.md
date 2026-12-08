# VibeBaton Studio Workbench, Phase 17: 无人值守运行的可靠性（发车起点、登录就绪、门禁启动失败）

- **状态**：已立项生效（2026-12-08，用户对 `docs/NEXT_STEPS_ANALYSIS.md` 回复「按推荐立项」：范围取推荐的前三项，各项待定问题全部取推荐值，见文末「已拍板决策」，待用户复核）。立项前经两轮独立对抗复核修正（第一轮代码事实与语义一致性 29 处，第二轮 15 处）。Phase 16 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P16.md](../docs/RFC_STUDIO_WORKBENCH_P16.md)。
- **日期**：2026-12-08
- **来源**：`docs/NEXT_STEPS_ANALYSIS.md` 与同日全项目对抗式审查（LOG `20261208-235900-whole-project-adversarial-review`）。代码事实按 2026-12-08 的 `main`（`a858f94`）核对，行号会漂移，以符号名为准；`cli.py` 以已提交版本为准（工作区里有另一会话未提交的改动）。
- **发车方式**：本期从 Studio 发车（走 `Engine.create_run` 的谱系分支），不用 `baton run`，因为那正是 M1 要修的路径。main 工作区里 `src/vibebaton/cli.py`、`tests/test_desktop_app.py` 等文件有另一会话未提交的改动，本期 M1 也改 `cli.py`：终审合入前先确认那些改动的去向。

### 动机

用户雇用 VibeBaton 是为了「交一份 RFC，第二天早上拿到能直接合入 main、并且有证据的结果，中间尽量不用人管」。本期处理三件事：

1. **命令行发车起点陈旧（已反复发生）**：`baton run` 从长期 `dev` 分支开工，`dev` 从不与 main 同步。P16 因此出现「两边各实现一份」，合并时 11 处冲突要手工处理。
2. **账号登录过期让运行空转（已发生）**：claude 登录过期后，审查出错被当成驳回，白跑两轮修复。审查已改为出错换备用，但执行、规划、修复轮、冲突解决仍会把认证失败当普通错误消耗次数；普通发车也不检查登录状态。
3. **门禁命令没能启动会让整个运行失败（预防性）**：门禁进程本身起不来（工作目录不存在、shell 或 bash 无法启动）时，异常冒到运行顶层，运行记为失败。本仓库尚未发生过。最近几期反复出现的门禁环境事故（P15/P16 施工者沙箱里的 `WinError 32`、`taskkill` 拒绝访问）表现为退出码 1，与真回归无法用窄规则区分，本期**不**处理（见 Non-Goals）。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 命令行发车 | `cmd_run` 先查参数，RFC 不存在时返回 2（在建 `state.sqlite` 之前），再调 `store.create_run`，不记 `start_sha`/`base_ref`；`ActiveRunError`、`GitError` 未捕获；只有会诊模式构建就绪快照 | `cli.py` `cmd_run`（HEAD 版）；`db.py` `StateStore.create_run` |
| MCP 发车 | `baton_start` 同样调 `store.create_run`；响应键集合为 `{run_id, daemon_pid, status, message}` | `mcp_server.py` `baton_start` |
| Studio 发车 | Git 仓库走 `OrchestrationEngine.create_run`：起点取 `refs/heads/<base_branch>`，建 `baton/runs/<id>`，写 RFC 快照，`create_lineage_run` 记 `start_sha`/`base_ref`；非 Git 仓库走 `store.create_run`；无提交的 Git 仓库发车前被拦 | `web_server.py` `_start_run`；`engine.py` `create_run`、`run_branch`；`db.py` `create_lineage_run` |
| 旧运行路径 | `start_sha` 为空时 `execute_run` 用 `cfg.daemon.dev_branch`，`ensure_git_ready` → `ensure_branch` 只在分支不存在时创建（起点陈旧的根因）；终审对旧运行 squash dev 后推进 base | `engine.py` `execute_run`；`git_ops.py` `ensure_git_ready`、`ensure_branch`；`web_server.py` `_post_run_finalize` |
| 占位检查 | `create_lineage_run` 拦截同仓库任何活动运行（含旧运行）；`store.create_run` 只拦谱系运行、执行锁与停止请求 | `db.py` |
| 本仓库数据 | `dev` 落后 main 38 个提交且有 10 个独有提交；状态库 19 条运行 `start_sha` 全为空、进行中 0 条；`run_exception` 事件 0 条 | 2026-12-08 实测 |
| 发车前检查 | `_preflight` 只在会诊或带 `lineup` 时构建快照，否则用空 `ReadinessSnapshot(())`；拒绝时 `409 {error, code:"LAUNCH_PREFLIGHT", codes:[…], …}`；`validate_launch_selection` 不看角色 `fallback`；托管阵容由 `_lineup_valid` 要求每个提供方本身就绪 | `web_server.py` `_preflight`；`workflow_recommend.py` `validate_launch_selection`、`_lineup_valid`、`_ready_providers` |
| 就绪快照 | `ProviderReadiness` 只有 `provider_id/kind/provider_ready/credential_ready`；HTTP：配置齐且密钥存在即就绪；CLI：按驱动扫描状态，有 `auth_check_cmd` 时以其退出码为准；扫描并行、单个子进程超时 10 秒；`_SCAN_CACHE` 是进程内全局字典，整机一条，默认缓存 10 分钟 | `workflow_recommend.py` `build_readiness_snapshot`；`cli_registry.py` `scan_host_clis`、`_scan_entry`、`_SCAN_CACHE` |
| 认证检查命令 | 有：claude（`claude auth status`）、codex（`codex login status`）、opencode（`opencode auth list`）。没有：dsh、gemini、agy、aider、qwen、copilot（后三者对应 HTTP 提供方）。dsh、gemini、agy 的 `login_cmd` 就是启动该 CLI 本身。一个提供方可对应多个驱动（`dsh_opencode` ← dsh、opencode；`gemini_sub`/`gemini_http` ← gemini） | `presets/cli_registry.json` |
| 长期令牌缺口 | 扫描子进程不注入本地保存的 `CLAUDE_CODE_OAUTH_TOKEN`，网页登录过期而令牌有效时误判「未登录」；`credentials._check_cli` 会注入 | `cli_registry.py` `_probe`；`credentials.py` `_check_cli`、`optional_env_for_provider` |
| 运行中错误分类 | `CLIResult.status` 为 `ok/rate_limited/stalled/timeout/error`；`timeout`、`stalled` 先判，非 0 退出且 `rate_limit_regex` 命中 stdout+stderr 全文为 `rate_limited`；`parsed.error` 只在原本为 `ok` 时改判 `error`；HTTP 401 当前为 `("error", 401)` | `cli_runner.py` 状态判定；`http_provider.py` `run_http_provider` |
| 出错时的处理 | `_invoke_role`：限流等待后换备用；其他错误仅 `fallback_on_error=True`（只有审查）时换备用。`_ProviderQuotaExhausted` 有三个捕获层：`_execute_task` 的 `except (MergeConflictError, _ProviderQuotaExhausted)` 开任务级决策（无注意力事件）；`_run_milestone_gate_and_review` 的同名 except 走 `_request_human_decision`；`_execute_run_claimed` 的运行级兜底处理规划等其余路径；`_invoke_role` 只返回结果，`_ProviderQuotaExhausted` 由各调用方抛出 | `engine.py` `_invoke_role`、`_execute_task`、`_run_milestone_gate_and_review`、`_execute_run_claimed` |
| 次数何时记账 | 任务 `attempts` 在调用模型**之前**经 `update_task(attempts=…)` 持久化；里程碑修复先写 `milestone_fix_round` 事件再调用模型，恢复时按事件数重建 `fix_round` | `engine.py` 任务派发、`_apply_milestone_fix`、`_run_milestone_gate_and_review` |
| 合并路径 | 冲突解决与合并门禁在 `asyncio.to_thread(merge_branch_with_resolver, …)` 中执行；resolver 或 gate_checker 抛出的任何异常都被包成 `MergeConflictError(reason="resolver failed"/"gate checker failed")`；`gate_checker` 只返回 `.passed`；先例 `_caused_by_limit_pause` 沿 `__cause__` 链识别 | `git_ops.py` `merge_branch_with_resolver`；`engine.py` `_merge_with_conflict_resolution`、`_caused_by_limit_pause` |
| 决策恢复 | approve：运行回到 `RUNNING` 并重新执行，`WAITING_HUMAN` 的任务回到 `PENDING`，重新派发时在新工作树里重跑执行者；reject/revise：转 `PAUSED`。决策行（`RunDecision`）只有 `kind/task_id/milestone_id/candidate_sha` 等，没有原因字段；`open_decision` 只收 `prompt` | `db.py` `record_human_decision`、`resolve_decision`、`RunDecision`、`open_decision`；`engine.py` 任务派发 |
| 门禁执行 | 经 shell 执行：Windows 上命令像 POSIX 时 `create_subprocess_exec(bash, "-c", …)`，否则 `create_subprocess_shell`（cmd.exe）。命令内程序缺失**不抛异常**：cmd.exe 返回 9009（或 1），bash 返回 127。只有工作目录不存在、shell 本身起不来时抛 `OSError`，当前不捕获，冒到 `_execute_run_claimed` 的 `except Exception` 记 `run_exception` 并置 `FAILED`；超时强制退出码 124 | `gates.py` `_run_gate_command`；`engine.py` `_execute_run_claimed` |
| 回执与证据 | 回执是 `gate_receipt` 事件，`passed` 按 `exit_code == 0` 算；`derive_evidence` 只要有一条最新回执 `exit_code != 0` 就判 `failed`；`summary` 被 `tests/test_evidence.py` 与 `tests/test_evidence_api.py` 整字典比较；终审 `_gate_integrated_commit` 仅在 `OSError` 时抛 `GATE_EXECUTION_FAILED`（不带 `gates`），套件不通过抛 `GATE_FAILED(gates=…)`，调用方按 `details["gates"]` 记回执 | `evidence.py`；`web_server.py` `_gate_integrated_commit` 与调用方 |
| 先例 | `cli_runner` 把找不到可执行文件记 127、命令行过长记 126 | `cli_runner.py` |

## Goals

1. **所有发车都从 main 谱系开工**：`baton run` 与 MCP `baton_start` 在 Git 仓库里改走 `Engine.create_run`，与 Studio 一致，不再读写长期 `dev` 分支；`start_sha` 为空的旧运行照旧走老路径。
2. **发车前确认每个角色能用**：非托管发车（Studio 普通发车、非托管修订发车、`baton run`、`baton_start`）检查角色主提供方；主提供方未就绪但有已就绪备用时警告并照常发车，都未就绪时拒绝并给出登录或配置提示。托管阵容沿用现有检查，拒绝时附同样的提示。修好就绪扫描不注入长期令牌的误判。
3. **运行中登录失效不再空转**：认证失败有独立状态 `auth_failed`；任何角色遇到它先换备用；备用也不行时运行转「等待人工」并写明原因；**不消耗任何次数预算**；人处理后按现有恢复机制继续。
4. **门禁区分「命令没能启动」**：门禁进程启动时抛 `OSError` 记为环境错误：回执与证据矩阵单独显示，不触发自修、升级、修复轮或冲突解决重试，运行转「等待人工」而不是整体失败。

## Constraints

### 通用

- **沿用长期约束**：后端 Python 3.11+ 纯标准库，`tests/test_stdlib_only.py` 持续通过；不改 `web/package-lock.json`；遵循 Unslop 九遍检查与 `tokensContract.test.ts`；每个可见面至多一个 `data-primary="true"`；新增文案中英对称，英文纯 ASCII、句首大写。
- **冻结范围**：不改助手行为、系统提示、位置注册表，不改设置页的结构与交互。例外两条：设置页 `ProviderTools` 的状态徽标允许新增「未核实登录」；助手调用 CLI 失败时的报错文本因新增 `auth_failed` 状态而变化，视为允许。
- **新增字段带默认值**：本期新增的 dataclass 字段一律带默认值（如 `environment_error: str | None = None`、`auth_verified: bool = False`），按位置构造的既有代码与测试不受影响；读取扫描条目时用 `entry.get("auth_verified", False)`。
- **旧运行兼容**：`start_sha` 为空的运行在 `execute_run`、`stop_run_for_replan`、`_post_run_finalize`、`baton_final_package` 中的行为一字不改；`[daemon] dev_branch` 配置项保留，只服务旧运行。
- **决策原因字段**：`StateStore.open_decision` 新增可选关键字参数 `reason: str | None`（本期取值只有 `auth_expired`、`gate_environment_error`）与 `details: dict | None`。二者**只在非空时**写入该决策的 `waiting_human_decision` 事件 payload（`reason` 及 `details` 平铺的 `provider`、`login_cmd`、`api_key_env`、`command`、`environment_error`），并由 `web_server._open_decision_payloads` 输出到 `open_decisions` 条目；没有原因的决策不出现这些键。`RunDecision`、`run_decisions` 表与 `list_open_decisions` 都不改。`_request_human_decision` 新增可选参数 `reason`、`details` 与 `extra`，分别传给 `open_decision` 与 `_emit_attention`。前端决策卡、收件箱、注意力横幅只按 `open_decisions` 条目的 `reason` 选择专门文案。

### 发车起点（M1）

- Git 仓库：`cmd_run` 与 `baton_start` 调 `OrchestrationEngine.create_run(rfc_path, mode=, plan_path=, model_overrides=, approval_policy=)`；非 Git 仓库保留 `store.create_run`。三处发车共用一个 Git 仓库判定（与 Studio `_workspace_info` 口径一致）。
- `cmd_run` 的检查顺序固定为：参数与 plan 解析（错误返回 1）→ RFC 文件存在性（返回 2）→ 就绪检查（返回 1）→ 建运行（错误返回 1）。RFC 检查通过之前不扫描、不建 `state.sqlite`；会诊模式现有的快照构建移到 RFC 检查之后，与就绪检查共用同一次扫描。
- 配置的 `base_branch` 不存在：报错（命令行返回 1，MCP 返回工具错误），提示在 `baton.toml [daemon] base_branch` 设置正确的主分支名；**不退回当前分支**。
- 无任何提交的 Git 仓库：报错并提示先提交一次，不自动建初始提交。
- 同仓库已有活动运行：按 `create_lineage_run` 拒绝并写明是哪个运行（比旧路径严格，有意为之）。
- 不提供退回旧行为的开关。

### 发车前就绪检查（M2）

- **检查对象**（非托管发车）：对 `cfg.roles` 中除 `brainstorm_and_final_gate` 外的每个角色，用 `cfg.resolve_role(role, model_overrides=<本次发车合并后的覆盖：role_providers 转换结果与 --override/model_overrides>)` 求主提供方；`policies.auto_resolve_merge_conflicts` 为假时跳过 `conflict_resolver`；提供方为 `None`（`host_native`）的跳过。分配器在运行中给任务挑的执行者模型不在发车检查范围内，由运行期兜底。
- **判定**：主提供方就绪 → 通过；主提供方未就绪、`fallback` 中有已就绪者 → 警告 `role_fallback_only`；都未就绪 → 拒绝 `role_provider_not_ready`。
- **托管阵容**（payload 带 `lineup`）：`lineup_unavailable` 判定不变；当 `codes` 含 `lineup_unavailable` 时响应另附 `not_ready` 列表（形状同下）。`role_fallback_only` 与 `role_provider_not_ready` 只用于非托管发车。
- **数据**：
  - `CliScanEntry` 新增 `auth_verified: bool`：驱动有 `auth_check_cmd` 且以其判定为就绪时为 `true`。
  - `ProviderReadiness` 的字段、`asdict` 输出与助手的两处序列化（`web_assistant`、`assistant_tools.get_studio_context`）**都不改**。提示信息由 `workflow_recommend` 新增的 `provider_hints(snapshot, scan, cfg) -> dict[str, ProviderHint]` 给出，`ProviderHint` 含 `auth_verified: bool`、`installed: bool`、`login_cmd: str | None`、`api_key_env: str | None`：CLI 取匹配驱动中第一个已安装者的 `login_cmd`（注册表 argv 用空格拼接）；HTTP 提供方 `login_cmd` 为 `None`、`api_key_env` 为其密钥变量名；无注册驱动的自定义 CLI 二者都为 `None`。
- **响应形状**：
  - 拒绝：`409 {error, code: "LAUNCH_PREFLIGHT", codes: [..., "role_provider_not_ready"], not_ready: [{role, provider, reason, login_cmd, api_key_env}]}`。`reason` 取 `not_installed`（CLI 未安装）、`not_authenticated`（已安装、认证检查未通过）、`missing_key`（HTTP 缺密钥）、`unknown`（无注册驱动的自定义 CLI）；`login_cmd`、`api_key_env` 按提供方类型填其一，另一个为 `null`，`unknown` 时都为 `null`。
  - 成功：响应体只在有警告时增加 `warnings: [{code: "role_fallback_only", role, provider, fallback, reason, login_cmd, api_key_env}]`；没有警告时不加该键（MCP 响应键集合因此不变）。
  - 提示文案按 `reason` 选择：`not_installed`「<角色> 的 <工具> 未安装」、`not_authenticated`「<角色> 的 <工具> 未登录：在终端运行 `<login_cmd>`」（dsh、gemini、agy 写「运行 `<cmd>` 并按提示登录」）、`missing_key`「<角色> 的 <提供方> 缺少密钥：检查 <api_key_env>」、`unknown`「<角色> 的 <提供方> 不可用，请运行 `baton doctor` 检查」。
  - 命令行：每条警告打印到 stderr，以 `[warn]` 开头；拒绝时打印每个角色的提示并返回 1。MCP：同名 `warnings` 字段（只在有警告时出现），拒绝时为工具错误，正文含 `not_ready`。
- **扫描与缓存**：Studio 沿用缓存（默认 10 分钟），不强制刷新；`cmd_run`、`baton_start` 是独立进程，扫描不走缓存（`max_age_sec=0`）。`/api/runs/start` 的前端超时从 15 秒提高到 60 秒（该请求已带幂等 `launch_request_id`）；修订发车（`/request-changes`）不设超时、行为不变，其响应中的 `warnings` 显示在修订成功提示下方。
- **长期令牌**：扫描 claude 驱动时注入 `credentials.optional_env_for_provider` 给出的令牌，与 `credentials._check_cli` 一致。
- **没有认证检查命令的工具**：装了且能报版本即视为就绪，`auth_verified=false`；发车栏与设置页 `ProviderTools` 对 `status=ready` 且 `auth_verified=false` 的工具标注「未核实登录」。

### 运行中认证失败（M3）

- **分类**：
  - `ProviderConfig.auth_error_regex`，默认 `(failed to authenticate|not logged in|oauth\S*\s.{0,40}(expired|invalid)|\b401\b|unauthori[sz]ed)`，忽略大小写；可在 `baton.toml` 按提供方覆盖，空字符串表示关闭；非法时与 `rate_limit_regex` 一样报错。
  - 只在状态原本会判为 `error`（退出码非 0，且不是 `timeout`、`stalled`、`rate_limited`）时匹配。匹配对象：stderr 解码后的最后 4096 个字符，加上 `parse_cli_output_and_usage` 解析出的 `parsed.error` 文本；**不匹配 stdout 正文**。
  - 优先级：`timeout` > `stalled` > `rate_limited` > `auth_failed` > `error`。
  - `CLIResult.status` 新增 `auth_failed`。HTTP 提供方的 **401** 响应归为 `auth_failed`；403 保持 `error`。
- **换备用**：`_invoke_role` 遇到 `auth_failed` 一律按顺序尝试 `role.fallback`（不受 `fallback_on_error` 限制），每次切换记 `role_fallback` 事件，`payload.reason = "auth_failed"`。
- **转等待人工**：由 `_invoke_role` 抛 `_ProviderAuthExpired`（`_ProviderQuotaExhausted` 的子类，带 `provider`、`login_cmd`、`api_key_env`，`provider` 取主提供方），条件是本次尝试过的每个目标都返回 `auth_failed`（含没有备用的情况）。只要有一个备用返回了非 `auth_failed` 的结果，就把该结果按原逻辑返回给调用方（因此 `_ReviewerUnavailable` 与任务升级分支不会收到 `auth_failed`）。在哪一层被接住，就由哪一层开 `general` 决策：
  - 任务执行、任务审查：`_execute_task` 的现有 except，开任务级决策（带 `task_id`）；
  - 里程碑修复、里程碑审查：`_run_milestone_gate_and_review` 的现有 except，开里程碑级决策（带 `milestone_id`）；
  - 规划及其余：`_execute_run_claimed` 的运行级兜底；
  - 冲突解决：resolver 遇到 `_ProviderAuthExpired` 直接抛出，由 `git_ops` 包进 `MergeConflictError.__cause__`；`_merge_with_conflict_resolution` 新增 `_caused_by(exc, cls)`（仿照 `_caused_by_limit_pause`，沿 `__cause__`/`__context__` 链查找），找到后重新抛出原异常，由外层按认证失败处理，**不开 `merge_conflict` 决策、不计冲突解决次数**。`git_ops.py` 不改。
  - 每一处都写 `provider_auth_expired` 事件，`open_decision(..., reason="auth_expired", details={provider, login_cmd, api_key_env})`，并发 `waiting_human` 注意力事件，`extra={"reason": "auth_expired", "provider", "login_cmd", "api_key_env"}`（`_emit_attention` 把 `extra` 平铺进 payload，且按类别去重，所以重扫不读注意力事件）。
- **不消耗次数**（以持久化值为准，恢复前后相等）：
  - 任务：`tasks.attempts` 在抛出前回写为本次调用前的值；`self_heal_count`、`escalated`、`review_reject_count` 不变。
  - 里程碑修复：因认证失败中断的修复轮，在 `finally` 中写 `milestone_fix_round_voided` 事件（payload 带 round）；重建 `fix_round` 时 voided 只抵消同一 `failure_retried` 区段内的轮次，结果不小于 0。
  - 规划：认证失败不计入规划的格式错误重试次数。
  - 冲突解决：认证失败时不写 `merge_conflict_failed` 事件、不开 `merge_conflict` 决策；恢复后重新合并时 `merge_conflict_detected` 事件只多出 1 条（冲突解决次数是局部变量，不持久化）。
- **恢复**：人 approve 后按现有机制继续：任务级中断重新派发该任务（执行者在新工作树重跑）；规划中断重新规划；里程碑级中断重新进入该里程碑的门禁与审查循环；已 `PASSED` 的任务与里程碑不重跑。reject 或 revise 按现有语义转 `PAUSED`。**本期不做同一工作树内的断点续跑。**
- **恢复前重扫**：只在服务端处理决策的入口做（Web 的决策批准与 resolve 端点、`baton resolve`、MCP `baton_resolve`）。提供方从决策 `waiting_human_decision` 事件 payload 的 `provider` 读取（不读注意力事件）。Web 入口只看被批准的那条决策；CLI 与 MCP 的 resolve 一次处理全部打开的决策，因此对所有 `reason="auth_expired"` 的打开决策涉及的提供方逐个重扫，任何一个未就绪就整体拒绝。重扫调用新增的 `cli_registry.rescan_drivers(driver_ids)`（`max_age_sec=0` 只探测这些驱动，并替换当前进程缓存中对应条目）；HTTP 提供方只检查密钥是否存在。仍未就绪时：Web 返回 `409 {code: "PROVIDER_STILL_NOT_READY", provider, reason, login_cmd, api_key_env}`，CLI 返回 1 并打印提示，MCP 返回工具错误；**都不消耗决策**，运行保持 `WAITING_HUMAN`。引擎侧不清缓存。
- **会诊专家**调用保持现状（失败的专家按现有逻辑跳过）。

### 门禁命令没能启动（M4）

- **唯一信号**：`_run_gate_command` 在 `create_subprocess_shell`/`create_subprocess_exec` 处抛出 `OSError`。`FileNotFoundError`、`NotADirectoryError` 记 `exit_code` 127，`PermissionError` 记 126，其余 `OSError` 记 127；`passed=False`；`GateCommandResult.environment_error` 为原因文本（异常类名与消息）。只捕获 `OSError`，`asyncio.CancelledError` 照常抛出。`GateSuiteResult` 新增只读属性 `environment_error`（最后一条结果的值）。
- **不算环境错误**：超时 124；任何由进程返回的非零退出码，包括命令内程序缺失时 cmd.exe 的 9009 与 bash 的 127；输出中的 `WinError 32`、`Access denied` 等文字。
- **回执**：`receipt_payload` 在有值时加 `environment_error`；旧回执无该键按原逻辑；`latest_gate_receipt_passed` 不变（非零退出码仍判不通过）。
- **证据判定顺序**：关联命令的最新回执中，有不带 `environment_error` 的非零回执 → `failed`；否则有带 `environment_error` 的回执 → `state="receipt", result="environment_error"`；否则保持原逻辑。`summary` 新增 `environment_error` 计数。签收摘要为它新增原因文案「检查无法运行」，并和 `failed` 一样阻止「全部满足」。
- **引擎**：
  - 任务门禁、里程碑门禁遇到环境错误：不加自修次数、不升级、不开修复轮；写 `gate_environment_error` 事件，`open_decision(..., reason="gate_environment_error", details={command, environment_error})`（任务级带 `task_id`，里程碑级带 `milestone_id`），注意力事件 `extra={"reason": "gate_environment_error", "command", "environment_error"}`，运行转 `WAITING_HUMAN`。恢复按 M3「恢复」一条的现有机制（任务重新派发，里程碑重新进入门禁与审查循环）。
  - 合并门禁：`gate_checker` 发现套件带环境错误时抛新增的 `_GateEnvironmentError`，`_merge_with_conflict_resolution` 按 `_caused_by` 识别后重新抛出；`_execute_task` 与 `_run_milestone_gate_and_review` 的现有 except 元组加上 `_GateEnvironmentError`，分别开任务级、里程碑级 `general` 决策（`reason="gate_environment_error"`），不写 `git_error` 与 `merge_conflict_failed`，不开 `merge_conflict` 决策。
  - 终审门禁：`_gate_integrated_commit` 在判断 `suite.passed` 之前先检查环境错误，有则抛 `_LineageError("GATE_EXECUTION_FAILED", …, gates=results)`，调用方照常记回执。
- **失败诊断**：`repeated_gate_failure` 不计带 `environment_error` 的回执。
- **前端**：`GateReceipt.environment_error?: string` 与证据 `summary.environment_error?: number` 均为可选，缺省按无与 0 处理。

### 既有测试的允许改动（仅限以下几类，其余断言不改）

- (a) `tests/test_failure_diagnosis.py::test_cli_run_diagnoses_its_failure_once` 中对已失败运行再次 `execute_run` 返回 `FAILED` 的断言，改为断言谱系运行抛 `RunTerminalError`；同文件 `test_mcp_start_diagnoses_its_failure_once` 只允许加就绪替身。
- (b) 调用 `/api/runs/start`、修订发车、`cmd_run` 或 MCP `baton_start` 而未替身主机扫描的测试，只允许加一个共享的「全部就绪」扫描替身（`tests/` 下新建 fixture）；已替身 `build_readiness_snapshot` 的测试，只允许在替身快照里补齐角色所需的提供方。已知包括：`test_limits_api.py`、`test_lineage_e2e.py`、`test_web_fullstack.py`、`test_guided_lineage_api.py`、`test_evidence_api.py`、`test_failure_diagnosis_web.py`、`test_approval_policy_lineage.py`、`test_lineage_superseded_api.py`、`test_wave1_web_domain_security.py`、`test_panel.py`、`test_cli_mcp_executor_wait.py`、`test_approval_policy_mcp.py`、`test_failure_actions.py`、`test_wave2_core_t1.py`、`test_panel_auto_team_switch.py`。
- (c) `tests/test_reviewer_fallback.py` 中以认证失败文本为样本、断言状态为 `error` 或消息含 `(error)` 的测试，改用非认证类错误样本，原断言含义保持；认证类另写新用例。
- (d) `tests/test_evidence.py::test_three_states_and_only_receipts_count` 与 `tests/test_evidence_api.py` 中 `summary` 的整字典比较加 `environment_error: 0`。
- (e) 前端 `EvidenceMatrix.test.ts`、`signOffOutcome.test.ts` 只新增格子、原因分支与用例；`signOffOutcome.ts` 允许新增 `environment_error` 分支；现有断言不变。
- (f) `tests/test_approval_policy_mcp.py::test_start_records_explicit_presets_and_gate_lists` 在每个子用例开始前把上一个运行置为终态（如 `COMPLETED`），断言不变。
- (g) `tests/test_http_provider.py::test_api_key_never_leaks_into_result_fields` 中 401 的期望状态改为 `auth_failed`，脱敏断言不变。

## Non-Goals

- 「人工介入次数」指标（分析文档第 4 项）：下一期。
- 施工者沙箱里测试输出中的环境事故（`WinError 32`、`taskkill` 拒绝访问、沙箱授权失败）与命令内的程序缺失（9009/127）：不识别为环境错误。
- 按输出文字或事先解析程序路径识别门禁环境错误。
- 同一工作树内的断点续跑；门禁环境错误恢复后「只重跑门禁、不重跑执行者」。
- 删除 `[daemon] dev_branch`、迁移或清理用户 `dev` 分支上的提交（只写迁移说明）。
- claude 以退出码 0 加 `is_error` 返回的认证错误；HTTP 403 的细分；gemini、agy 新增发车前认证检查命令。
- Studio 普通发车、修订发车、命令行、MCP 以外的入口（暂停后恢复：`baton resolve --resume`、MCP `baton_control resume`、助手的 `resume_run` 卡）新增就绪检查；认证失效后的恢复只按「恢复前重扫」一条处理。
- 自动化浏览器走查驱动：界面变化在合入前人工走查，不作为门禁。

## Architecture & Deliverables

### M1 · 命令行与 MCP 发车走谱系

1. `cli.py` `cmd_run`：按「发车起点」改走 `OrchestrationEngine.create_run`，捕获 `ActiveRunError`、`GitError`、`ValueError`，打印到 stderr 并返回 1；无提交、base 分支缺失给出专门提示；检查顺序按 Constraints。`--detach`、会诊事件、`asyncio.run(engine.execute_run)` 不变。
2. `mcp_server.py` `baton_start`：同口径，错误以工具错误返回。
3. 共用的 Git 仓库判定函数，三处发车共用。
4. README（中英）把「在 `dev` 上汇集，再合并到 `main`」改为「每次运行在 `baton/runs/<id>` 上施工，验收后合入 main」，并写迁移说明：旧 `dev` 上未合入的工作需先手工合并或另存分支。
5. 测试 `tests/test_cli_run_lineage.py`：main 前进后用 `cmd_run` 发车，断言 `start_sha` 等于 main 的 HEAD、运行分支为 `baton/runs/<id>`、`dev` 未被修改；base 分支缺失、无提交、已有活动运行各返回 1 并给出提示；RFC 缺失仍返回 2 且不建 `state.sqlite`；MCP `baton_start` 同口径；一个 `start_sha` 为空的旧运行仍能执行到 `READY_FOR_FINAL_GATE`。

### M2 · 发车前就绪检查

1. `cli_registry.py`：`CliScanEntry.auth_verified`；claude 驱动扫描注入长期令牌；`rescan_drivers(driver_ids)`。
2. `workflow_recommend.py`：`ProviderHint` 与 `provider_hints`（`ProviderReadiness` 不改）；新增纯函数，按「检查对象」与「判定」对角色映射与快照求出 `not_ready` 与 `warnings`。
3. `web_server.py`：`_preflight` 对所有发车模式构建快照并调用上述函数；普通发车与非托管修订发车接入；托管阵容拒绝时附 `not_ready`；按「响应形状」返回。
4. `cli.py` `cmd_run` 与 `mcp_server.py` `baton_start`：同样检查（`max_age_sec=0`），按「响应形状」输出。
5. 前端：`/api/runs/start` 超时 60 秒；发车栏对 `role_provider_not_ready`（与托管阵容附带的 `not_ready`）按 `reason` 逐条显示「响应形状」里的提示文案；`warnings` 在发车或修订成功后提示；「未核实登录」标注。中英文案对称。
6. 测试 `tests/test_launch_readiness.py`：普通发车、非托管修订发车、`cmd_run`、`baton_start` 在主提供方未就绪时按有无已就绪备用分别拒绝或警告；托管阵容拒绝时附 `not_ready`；`model_overrides` 把角色改到另一提供方时检查改后的提供方；`conflict_resolver` 按开关跳过；扫描注入令牌后 claude 判为就绪；Studio 缓存命中时不重复扫描；无警告时响应不含 `warnings` 键。

### M3 · 运行中认证失败

1. `config.py`：`ProviderConfig.auth_error_regex` 与解析校验；`baton.example.toml` 注明。
2. `cli_runner.py`：`auth_failed` 判定；`http_provider.py` 的 401 归类。
3. `engine.py`：`_ProviderAuthExpired`、`_caused_by`；`_invoke_role` 换备用；四个捕获层（任务、里程碑、运行级、合并）按「转等待人工」处理；「不消耗次数」各项；`_request_human_decision` 的 `reason`/`extra` 参数。
4. `db.py`：`open_decision(..., reason=, details=)`；`web_server._open_decision_payloads` 输出 `reason` 等键；Web、CLI、MCP 的决策处理入口加「恢复前重扫」。
5. 前端：决策卡、收件箱、注意力横幅对 `reason="auth_expired"` 显示「<工具> 登录已失效：在终端运行 `<login_cmd>` 后点继续」（HTTP 为「检查 <api_key_env> 后点继续」）；批准时收到 `PROVIDER_STILL_NOT_READY` 显示「仍未登录」并保持决策；事件时间线对 `role_fallback`（`reason=auth_failed`）显示「登录失效，已换用备用模型」。
6. 测试 `tests/test_auth_failed.py`：
   - 分类：`Failed to authenticate: OAuth session expired`、`401 OAuth access token is invalid`（stderr）、`Not logged in`、`Error: 401 Unauthorized` 判 `auth_failed`；反例：退出码 1、stdout 正文含 `401 Unauthorized`、stderr 为普通错误 → `error`；退出码 0 → `ok`；限流文本同时出现时为 `rate_limited`；HTTP 401 → `auth_failed`，403 → `error`。
   - 处理：任务执行、任务审查、规划、里程碑修复、里程碑审查、冲突解决各一例：有备用时换备用继续；无备用时转 `WAITING_HUMAN`，决策 `kind="general"`、`reason="auth_expired"`、`task_id`/`milestone_id` 正确，冲突解决不出现 `merge_conflict` 决策；恢复前后 `tasks.attempts`、`self_heal_count`、`escalated`、`review_reject_count`、重建后的 `fix_round` 相等；冲突解决用例按「不消耗次数」的事件条数断言。
   - 恢复前重扫：Web、CLI、MCP 三个入口在提供方仍未就绪时拒绝且决策未被消耗；就绪后 approve 正常。

### M4 · 门禁命令没能启动与收尾

1. `gates.py`：`environment_error` 字段、启动异常捕获、`GateSuiteResult.environment_error`。
2. `evidence.py`：回执字段、判定顺序与 `summary` 计数。
3. `engine.py`：任务、里程碑、合并门禁的环境错误分支与 `_GateEnvironmentError`；`web_server.py` 终审门禁；`diagnosis.py` 排除。
4. 前端：证据矩阵新增「环境无法运行」格子（中性色，不算通过也不算失败）；签收摘要新增「检查无法运行」原因并阻止「全部满足」；门禁活动、底栏、晨报对带 `environment_error` 的回执显示「无法运行：<原因>」代替退出码；决策卡等对 `reason="gate_environment_error"` 显示专门文案。中英对称。
5. 测试 `tests/test_gate_environment_error.py`：
   - 真实用例：工作目录不存在 → 环境错误（127）。
   - 替身用例：patch `vibebaton.gates.asyncio.create_subprocess_shell` 与 `create_subprocess_exec` 分别抛 `FileNotFoundError`、`PermissionError`、`NotADirectoryError` → 127/126/127，均为环境错误。
   - 反例：命令内程序缺失（如 `definitely-missing-tool --x`）走普通失败路径（非零退出码、无 `environment_error`）；超时仍为 124；取消仍抛 `CancelledError`。
   - 引擎：任务门禁、里程碑门禁、合并门禁各一例，自修次数、升级、修复轮、冲突解决次数不变，运行转 `WAITING_HUMAN` 而非 `FAILED`，决策 `reason="gate_environment_error"`；终审返回 `GATE_EXECUTION_FAILED` 且记下回执。
   - 证据：同一标准下真失败优先于环境错误；只有环境错误时为 `environment_error`。前端 `EvidenceMatrix.test.ts`、`signOffOutcome.test.ts` 补对应用例。
6. 收尾：README（中英）「运行与门禁」一节补三项行为；LOG 追加本期记录。

## Verification & Acceptance Criteria

1. **发车起点**（`tests/test_cli_run_lineage.py`）：Git 仓库中 `baton run` 与 `baton_start` 新建的运行 `start_sha` 等于当时 main 的 HEAD、在 `baton/runs/<id>` 上施工、不读写 `dev`；base 分支缺失、无提交、已有活动运行时拒绝并提示；RFC 缺失仍返回 2；非 Git 仓库行为不变；`start_sha` 为空的旧运行仍能执行与终审。
2. **发车就绪**（`tests/test_launch_readiness.py`）：非托管发车入口在主提供方与备用都未就绪时拒绝（`role_provider_not_ready`，`not_ready` 带 `login_cmd` 或 `api_key_env`），只有备用就绪时照常发车并带 `role_fallback_only` 警告；托管阵容拒绝时附 `not_ready`；长期令牌有效时 claude 判为就绪；无警告时响应键集合不变。
3. **登录失效**（`tests/test_auth_failed.py`）：分类正例与反例全部符合；六个调用点有备用时换备用，无备用时转 `WAITING_HUMAN` 并带 `reason="auth_expired"`；各项次数恢复前后相等；冲突解决不产生 `merge_conflict` 决策；恢复前重扫未就绪时不消耗决策。
4. **门禁命令没能启动**（`tests/test_gate_environment_error.py`）：启动失败记为环境错误回执，证据显示 `environment_error`，不消耗任何次数，运行转 `WAITING_HUMAN` 而非 `FAILED`；命令内程序缺失、超时与普通失败行为不变；终审返回 `GATE_EXECUTION_FAILED` 并记回执。
5. **兼容**：旧运行、会诊、助手、位置注册表行为不变；既有测试只按「允许改动」所列改动。
6. **界面**：新增文案中英对称；`tokensContract.test.ts` 与 Unslop 检查通过。发车栏拒绝态、决策卡（两种 `reason`）、证据矩阵环境错误格在中英文 × 深浅主题 × `1280×860`/`375×812` 下的横向溢出，由合入前人工走查确认（不作为门禁）。
7. **全量门禁**：Python 全量、前端测试、类型检查与生产构建全部通过。

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已拍板决策（2026-12-08，用户「按推荐立项」，全部取推荐值，待复核）

1. **范围**：分析文档推荐的前三项；第 3 项按核实结果收窄为「门禁命令没能启动」，属预防性修补；「人工介入次数」下一期；助手与设置本期冻结（两条例外见 Constraints）。
2. **发车起点**：命令行与 MCP 一律从 main 谱系开工，不保留 `dev` 开关；`dev_branch` 暂留只服务旧运行；base 分支缺失与无提交时报错；`dev` 上的独有提交只写迁移说明。
3. **就绪检查**：主提供方未就绪但备用就绪时只警告；Studio 沿用扫描缓存，命令行与 MCP 不走缓存；没有认证检查命令的工具视为就绪但标注「未核实登录」；托管阵容沿用现有判定，只补提示。
4. **运行中登录失效**：复用角色现有 `fallback`，不新增配置；备用不行时用 `WAITING_HUMAN`（`general` 决策加 `reason`），不用 `PAUSED`；恢复沿用现有机制，不做断点续跑；恢复前只重扫失败的提供方，仍未就绪不消耗决策。
5. **决策原因**：`open_decision` 新增可选 `reason` 与 `details`，只在非空时存入既有事件 payload 并经 `open_decisions` 返回，不改表结构与 `RunDecision`。
6. **门禁环境错误**：只认启动时的 `OSError`；超时与任何进程返回的非零码都不算；收件箱复用 `general` 决策；遇到后等人处理，不自动重试。
7. **界面验收**：本期不写自动化浏览器驱动，合入前人工走查。
8. **本期**：一期自举施工，分 M1–M4 四个里程碑，从 Studio 发车。
