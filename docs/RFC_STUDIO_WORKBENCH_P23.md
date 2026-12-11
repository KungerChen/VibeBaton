# VibeBaton Studio Workbench, Phase 23: 失败面板人工接手交还与换模型重试

- **状态**：已立项生效。Phase 22 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P22.md](../docs/RFC_STUDIO_WORKBENCH_P22.md)。2026-12-10 用户确认将「人工接手再交还」与「换模型重试」列为 Phase 23，并在离开期间授权按推荐值持续推进。界面文案与交互经 Gemini 4 Neon High 只读顾问复核并核实采纳，初稿经独立对抗与语义一致性复核后立项。文末列出期间自行拍板的决策，留待用户回来复核。
- **来源**：[下一步分析](../docs/NEXT_STEPS_ANALYSIS.md) 第 9.1 节候选 1 与第 9.2 节「换模型重试」，以及 Phase 21、Phase 22 自举运行三次被里程碑评审退回后无法交还继续的实测痛点。
- **代码事实**：按 2026-12-10 的 `main`（`7114d8b`）逐符号核对。行号可能随提交微移，实现与评审以符号名为准。

### 评审口径

本期涉及失败后的 Git 接手目录（worktree）生命周期与重试派发覆盖。借鉴 Phase 21、Phase 22 的经验，「Constraints」中单列「必须保证与只需接受」两张清单。里程碑评审请严格以那一节与「Verification & Acceptance Criteria」为准：

- 违反「必须保证」任一条、验收标准未满足或存在真实功能缺陷，为阻断项。
- 「只需接受」中列明的情形属于设计取舍，不算缺陷。
- 清单未点名的极端外部并发（如人工在点击交还的同一毫秒用外部终端强行 `git worktree remove` 或 `git update-ref`），只要服务端拒绝并返回 409/400 或安全报错、不静默丢代码且不破坏既有测试，不作为阻断项。

### 动机

当前运行进入 `FAILED` 后，施工页抽屉的失败面板（`FailedRunDecisionPanel`）只能原样重试、按诊断建议扩白名单/加超时/带说明重试，或停止并重新规划：

1. **无法人工接手后再交还引擎继续跑**：
   - 里程碑门禁或里程碑评审连续退回耗尽预算后（如 Phase 21 的 M1、Phase 22 的 M2），`_run_milestone_gate_and_review` 的 `finally` 块会把临时目录 `_ms_<id>` 删掉，磁盘上不留可直接编辑的检出目录。
   - 即使开发者手工把里程碑分支检出并提交了修复，面板上也没有「交还」入口：点普通重试时，若有失败任务会从旧起点重新调模型覆盖；若里程碑在 `fix_round == 0` 留有未应用的 `review_json`，还会再次触发模型的修复轮而非直接跑门禁与评审。结果开发者只能手工合入 `main`，原运行永远停在 `FAILED`，后续里程碑也无法继续自动执行。
2. **无法在失败面板一键换模型重试**：
   - 某个执行模型在特定任务或里程碑修复上反复卡死、撞语法盲区或无响应时，用户若想换另一个已就绪模型试一次，只能去改 `.baton/baton.toml`（影响全局角色与后续所有任务）或停止重发车。

## Goals

1. **失败即备好接手目录，可随时查看与刷新**：运行在规划完成后因任务或里程碑失败进入 `FAILED` 时，引擎自动在 `<worktree_root>/<run_id后6位>/takeover-<milestone_id小写>` 检出失败里程碑的分支（`milestone["branch_name"]`），挂载共享 `web/node_modules` 联接并记录基准提交 `baseline_sha`。旧运行或目录被删时，可在面板一键准备接手目录。`GET /api/runs/{id}/handoff` 纯只读返回路径、分支、是否脏、领先基准的新提交数与可交还状态。
2. **提交后一键交还，从自动检查与评审恢复并跑完后续里程碑**：开发者在接手目录修改并 `git commit` 后点「交还并继续」（`POST /api/runs/{id}/handoff`，`action: "return"`）。服务端校验无未提交文件、分支相对 `baseline_sha` 有新提交且仍以运行集成分支（`dev_branch`）为祖先，随后安全卸载接手目录（保留里程碑分支引用与新提交），将该里程碑内已失败的任务标为人工完成（`PASSED`），未执行的下游 `PENDING` 任务保持 `PENDING`，清空里程碑上未应用的旧评审残留后恢复运行：先跑剩余 `PENDING` 任务（若有），再直接跑该里程碑的机械门禁与里程碑评审，通过后照常继续后续里程碑直至 `READY_FOR_FINAL_GATE`。
3. **保护未提交的人工改动**：只要接手目录中存在未提交改动（`git_ops.list_changed_files(..., base_ref="HEAD")` 非空），「交还并继续」与普通 `/retry` 均返回 `409 WORKTREE_DIRTY`，绝不静默删除或覆盖人工未提交代码；接手目录干净时，普通 `/retry`、`stop_and_replan` 与引擎续跑前都会先安全卸载接手目录（不删分支），避免 Git 因同一分支被两个 worktree 占用而报错。
4. **失败面板支持换模型重试**：`POST /api/runs/{id}/retry` 新增可选字段 `retry_model`（格式 `provider:model` 或 `provider:model@effort[+speed]`）。仅本次重试的目标改用该模型（有失败任务时覆盖这些失败任务的执行模型，压过任务分工表、钉选与阵容；无失败任务但有失败里程碑时覆盖该里程碑修复轮的 `critical_executor`；规划失败时覆盖 `tactical_planner`），其他任务与后续里程碑保持原分工与阵容不变。
5. **零回归与严格防冲突**：不传新字段时，`/retry`、`/diagnosis`、引擎派发、事件载荷与提示词与现在完全一致；**现有测试文件一个都不改**；前端严禁触碰 `web/src/i18n/messages.ts` 的 `SETTINGS_EN` / `SETTINGS_ZH` 区块以及主工作区其他模块的未提交改动范围。

## Constraints

本期所有后端模块、HTTP 接口与 Studio 前端改动均须遵守以下契约、测试兼容红线与工作区隔离要求。

### 新模块 `src/vibebaton/handoff.py`

集中管理接手目录的路径计算、只读状态检查、创建与卸载，避免把文件与 Git 细节散落在 `web_server.py` 与 `engine.py`：

1. **`HandoffConflictError(Exception)`**：带 `code: str` 与 `message: str`（以及可选 `details: dict[str, Any]`），供 HTTP 层映射为 `_LineageError(exc.code, exc.message, **(exc.details or {}))`（即 `409 {"error": message, "code": code, **details}`）。错误码集合：
   - `RUN_NOT_FAILED`：运行当前不是 `FAILED`。
   - `HANDOFF_UNAVAILABLE`：仓库不是 Git 仓库、运行尚无失败里程碑（如规划阶段失败），或失败里程碑的 `branch_name` 在 Git 中不存在。
   - `WORKTREE_DIRTY`：接手目录存在未提交或越界链接文件（附 `dirty_files: list[str]`）。
   - `NO_HANDOFF_COMMIT`：里程碑分支当前 `HEAD` 与 `baseline_sha` 相同，尚无新提交。
   - `INVALID_HANDOFF_BASE`：里程碑分支当前 `HEAD` 不是运行集成分支（lineage 运行为 `baton/runs/<run_id>`，legacy 运行为 `cfg.daemon.dev_branch`）的后代，或接手目录当前检出的分支/HEAD 与 `refs/heads/<branch_name>` 不一致。
2. **路径约定**：
   - `takeover_worktree_path(repo: Path, worktree_root: str | Path, run_id: str, milestone_id: str) -> Path`：将相对 `worktree_root` 先基于 `repo.resolve()` 解析为绝对路径（复用 `Path(worktree_root)` 相对 `repo.resolve()` 拼接并 `.resolve()`），返回 `<resolved_worktree_root> / run_id[-6:] / f"takeover-{milestone_id.lower()}"`。注意：解析 `git worktree list --porcelain -z` 输出的路径时，Windows 下 Git 输出正斜杠路径，比对路径一律用 `Path(entry_path).resolve() == wt_path.resolve()`。
3. **只读检查 `inspect_handoff(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str) -> dict[str, Any] | None`**：
   - **纯只读**：不创建或删除目录、不执行 `git worktree prune`、不改 Git 引用、不写 SQLite。
   - 若运行不存在、`run["status"] != "FAILED"`、`not is_git_repository(repo)`，或 `store.get_milestones(run_id)` 中没有 `status == "FAILED"` 的里程碑，返回 `None`。
   - 取按 `idx` 排最前的 `FAILED` 里程碑 `m_row`（`milestone_id = m_row["id"]`，`branch_name = m_row["branch_name"]`）。若 `not branch_name` 或 Git 中不存在 `refs/heads/{branch_name}`，返回 `None`。
   - `head_sha = resolve_ref_sha(repo, f"refs/heads/{branch_name}")`。
   - `events = store.get_events(run_id, limit=-1)`，`epoch = diagnosis.failure_epoch(events)`。在当前 `epoch`（即最后一个 `failure_retried` 事件之后）查找 `kind == "handoff_worktree_prepared"` 且 `payload.get("milestone_id") == milestone_id` 的最新事件；若存在且其 `baseline_sha` 为非空字符串则取之，否则 `baseline_sha = head_sha`。
   - 检查 `wt_path` 是否在 `git worktree list --porcelain -z` 中注册为该仓库的链接工作树**且磁盘目录 `wt_path.is_dir()` 实际存在**（防止用户手工删除磁盘目录后 `.git/worktrees/...` 残留导致 `cwd=wt_path` 抛 `FileNotFoundError`）：
     - 未注册或 `not wt_path.is_dir()`：`worktree_exists = False`，`branch_checked_out = True`（无现存目录分支冲突，允许重新准备或若分支已有新提交亦可安全清理残余元数据后交还），`dirty_files = []`。
     - 已注册且 `wt_path.is_dir()`：`worktree_exists = True`；检查该 worktree 记录是否检出在 `branch refs/heads/{branch_name}` 且 `resolve_ref_sha(wt_path, "HEAD") == head_sha`（满足则 `branch_checked_out = True`，否则 `branch_checked_out = False`）；调 `git_ops.list_changed_files(wt_path, base_ref="HEAD")` 得到 `dirty_files`（自动忽略 `node_modules`、`__pycache__`、`web/dist`、`.baton` 等临时产物并检测越界符号链接）。
   - 计算 `dev_branch = f"baton/runs/{run_id}" if run["start_sha"] else cfg.daemon.dev_branch`；若 `refs/heads/{dev_branch}` 存在，用 `git merge-base --is-ancestor <dev_sha> <head_sha>` 判断 `head_sha` 是否仍从 `dev_branch` 演进（`is_descendant`），否则 `is_descendant = True`。`valid_base = is_descendant and branch_checked_out`。
   - 计算 `ahead_commits`：当 `head_sha == baseline_sha` 或 `not valid_base` 时为 `0`；若 `baseline_sha` 是 `head_sha` 的祖先，取 `git rev-list --count <baseline_sha>..<head_sha>` 的整数值；若用户在 `dev_branch..head_sha` 范围内做过 `commit --amend` 或交互变基使 `baseline_sha` 不再是祖先但 `head_sha != baseline_sha` 且 `is_descendant` 为真，取 `git rev-list --count <dev_sha>..<head_sha>`（至少为 `1`），允许合法的 amend 后交还。
   - 查询该里程碑下的任务：`failed_task_ids`（`status == "FAILED"`）、`pending_task_ids`（`status == "PENDING"`）。
   - 返回字典（字段固定）：
     ```json
     {
       "milestone_id": "M2",
       "branch_name": "milestone/7c5fbf-m2",
       "worktree_path": "D:\\Projects\\VibeBaton\\.baton\\worktrees\\7c5fbf\\takeover-m2",
       "worktree_exists": true,
       "baseline_sha": "e720d0d...",
       "head_sha": "e720d0d...",
       "ahead_commits": 0,
       "dirty": false,
       "dirty_files": [],
       "valid_base": true,
       "can_return": false,
       "failed_task_ids": [],
       "pending_task_ids": []
     }
     ```
     其中 `can_return = (not dirty) and (head_sha != baseline_sha) and valid_base`。
4. **准备接手目录 `prepare_takeover_worktree(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, actor: str = "engine") -> dict[str, Any]`**：
   - 先校验运行处于 `FAILED`（否则抛 `HandoffConflictError("RUN_NOT_FAILED", ...)`）且存在带有效 `branch_name` 的失败里程碑（否则抛 `HandoffConflictError("HANDOFF_UNAVAILABLE", ...)`）。
   - 若 `wt_path` 已注册在 `refs/heads/{branch_name}` 上**且 `wt_path.is_dir()` 为真**：**绝不重置或覆盖已有目录**；仅当当前 `failure_epoch` 尚无该里程碑的 `handoff_worktree_prepared` 事件时补记一条事件（`baseline_sha = head_sha`），然后直接返回最新 `inspect_handoff(...)` 结果。
   - 若 `wt_path` 未注册或磁盘目录已被删除（`not wt_path.is_dir()`）：调 `git_ops.create_worktree(repo, wt_path, branch_name, f"refs/heads/{branch_name}")`（内部会先 `git worktree prune` 清理悬空元数据，再以 `git worktree add -B` 检出在 `branch_name` 当前 `HEAD` 并挂载共享 `web/node_modules`），在当前 `failure_epoch` 尚无该里程碑的准备事件时取 `baseline_sha = head_sha`（若已有准备事件则保留原 `baseline_sha`，防止用户误删目录后点「准备接手目录」把之前已提交的领先计数清零！），写事件 `handoff_worktree_prepared`（`actor=actor`，`milestone_id=milestone_id`，`message=f"Prepared takeover worktree for {milestone_id} at {wt_path}"`，`payload={"milestone_id": milestone_id, "branch_name": branch_name, "worktree_path": str(wt_path), "baseline_sha": baseline_sha, "failure_epoch": epoch}`），返回 `inspect_handoff(...)` 结果。
5. **只读脏检查 `assert_takeover_worktrees_clean(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str) -> None` 与卸载接手目录 `cleanup_takeover_worktrees(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, refuse_dirty: bool = True) -> None`**：
   - `assert_takeover_worktrees_clean`（纯只读检查，供 `/retry` 与 `/handoff` 在修改数据库或卸载目录之前先拦截脏目录，避免后续参数校验失败时已把干净目录误删）：若 `is_git_repository(repo)`，遍历 `store.get_milestones(run_id)` 中已注册且 `wt_path.is_dir()` 的 `takeover_worktree_path`，若 `dirty_files = list_changed_files(wt_path, base_ref="HEAD")` 非空，抛 `HandoffConflictError("WORKTREE_DIRTY", "Takeover worktree has uncommitted changes.", {"dirty_files": dirty_files})`。
   - `cleanup_takeover_worktrees`：
     - 若 `not is_git_repository(repo)`，直接返回。
     - 遍历 `store.get_milestones(run_id)`，对每个已注册在 Git worktree 列表中的 `takeover_worktree_path`：
       - 若 `not wt_path.is_dir()`（磁盘目录已被外部删除）：运行 `git worktree prune` 释放分支占用锁后继续下一个。
       - 若 `refuse_dirty` 为真：先检查该 worktree 记录是否仍检出在 `branch refs/heads/{m_row['branch_name']}`（否则抛 `HandoffConflictError("INVALID_HANDOFF_BASE", ...)`），再查 `dirty_files = list_changed_files(wt_path, base_ref="HEAD")`（非空时抛 `HandoffConflictError("WORKTREE_DIRTY", "Takeover worktree has uncommitted changes.", {"dirty_files": dirty_files})`）。
       - 调 `git_ops.remove_worktree(repo, wt_path, branch_name=None, expected_branch=m_row["branch_name"] if refuse_dirty else None, allow_detached=not refuse_dirty)`（当 `refuse_dirty=True` 且 `remove_worktree` 因分支不匹配抛 `GitError` 时，捕获并转为 `HandoffConflictError("INVALID_HANDOFF_BASE", ...)`；**始终 `branch_name=None`，先解绑 `web/node_modules` 联接再移除 worktree，绝不删除里程碑分支**）。

### 引擎与数据库：自动备目录、交还恢复与换模型重试

1. **失败时自动准备接手目录与停止时清理（`engine.py`）**：
   - 在 `OrchestrationEngine.execute_run` 的里程碑循环里，当 `_execute_milestone` 返回 `False` 时：**必须在 `self.store.update_run_status(run_id, RunStatus.FAILED, summary=summary)` 已提交落库、且重新读取 `self.store.get_run(run_id)["status"] == RunStatus.FAILED.value` 之后**（包含 `_execute_milestone` 内部因 `dag_deadlock` 已将状态置为 `RunStatus.FAILED` 的分支；若因并发 `stop_and_replan` 使状态保持 `PAUSED` 则跳过），在触发自动失败诊断与 `_emit_attention(..., "failed", ...)` 之前，若 `is_git_repository(self.repo_path)`，在 `try ... except (GitError, OSError, HandoffConflictError) as exc` 中调用 `handoff.prepare_takeover_worktree(self.store, self.repo_path, self.cfg, run_id, actor="engine")`；若抛出异常，仅记录 `worktree_cleanup_warning` 事件，不影响运行进入 `FAILED` 与后续自动诊断。
   - 在 `execute_run` 准备执行某个未通过里程碑之前（`ensure_branch(self.repo_path, m_branch, dev_branch)` 之前）：若该运行仍有残留已注册的接手目录（例如用户从 CLI 直接恢复运行），调 `handoff.cleanup_takeover_worktrees(self.store, self.repo_path, self.cfg, run_id, refuse_dirty=False)` 解锁分支，防止后续 `_merge_with_conflict_resolution` 更新 `m_branch` 时被 worktree 占用锁拦截。
   - 在 `OrchestrationEngine.stop_run_for_replan` 完成停止落库后：在 `try ... except Exception` 中调 `handoff.cleanup_takeover_worktrees(self.store, self.repo_path, self.cfg, run_id, refuse_dirty=False)` 清理残留接手目录（同时覆盖 HTTP `_post_run_stop_and_replan` 与 MCP `baton_control(action="stop_and_replan")`）。
2. **交还事务 `StateStore.return_handoff_run`（`db.py`）**：
   - 签名：
     ```python
     def return_handoff_run(
         self,
         run_id: str,
         *,
         milestone_id: str,
         branch_name: str,
         baseline_sha: str,
         handoff_sha: str,
         note: str | None = None,
         idempotency_key: str | None = None,
     ) -> RetriedTasks:
     ```
   - 在 `BEGIN IMMEDIATE` 事务内执行：
     - 校验 `idempotency_key`（传入时用 `validate_idempotency_key` 校验，不合法抛 `DiagnosisError("invalid_idempotency_key", ...)`）与 `note`（传入时须为长度 ≤ `MAX_NOTE_CHARS` 的字符串，strip 后为空视为 `None`，不合法抛 `DiagnosisError("invalid_note", ...)`）。
     - 幂等重放：若 `idempotency_key` 已存在于该运行的 `failure_retried` 事件（`replay = diagnosis.find_retry_replay(events, idempotency_key)` 非空）：当 `replay.get("mode") == "handoff"` 时直接返回 `RetriedTasks(replay.get("task_ids") or [], applied=replay.get("applied"), replayed=True)`，不重复写库；当 `replay.get("mode") != "handoff"`（即与普通 `/retry` 的幂等键跨模式冲突）时抛 `DiagnosisError("idempotency_key_conflict", "idempotency_key was already used for a non-handoff retry.")`。
     - 校验运行存在且 `status == "FAILED"`（否则抛 `ValueError`），无未解决的 `decisions`、无 `run_stop_requests`、无活动 `run_execution_locks`、无同仓库冲突活动运行（否则抛 `ActiveRunError`）。
     - 查出 `milestone_id` 下所有 `status == "FAILED"` 的任务 ID 列表 `resolved_task_ids`（按 `id` 排序）：
       - 将这些 `FAILED` 任务更新为 `status = "PASSED"`、`last_error = NULL`、`updated_at = now`（它们已由人工提交在 `branch_name` 上解决；同里程碑内尚未执行的 `PENDING` 任务保持 `PENDING` 不动）。
     - 将 `milestone_id` 更新为 `status = "PENDING"`、`review_json = NULL`、`updated_at = now`（**关键**：清空 `review_json`，确保 `_run_milestone_gate_and_review` 不会在 `fix_round == 0` 时误把交还前的旧驳回意见当成 `pending_fix_feedback` 去调 `critical_executor`，而是直接对人工提交跑门禁与里程碑评审！历史评审记录早已完整保存在 `events` 表中）。
     - 若存在其他 `status == "FAILED"` 的里程碑（防御性处理），将其重置为 `PENDING`。
     - 将 `runs` 更新为 `status = "PAUSED"`、`finished_at = NULL`、`updated_at = now`（与 `retry_failed_run` 一致，紧接着由调用方 `resume_run` 并拉起守护进程）。
     - 写入事件 `manual_handoff_returned`（`actor="human"`，`milestone_id=milestone_id`，`message=f"Handed back manual commit {handoff_sha[:7]} on {branch_name}"`，`payload={"milestone_id": milestone_id, "branch_name": branch_name, "baseline_sha": baseline_sha, "handoff_sha": handoff_sha, "resolved_task_ids": resolved_task_ids, **({"note": clean_note} if clean_note else {})}`）。
     - 写入事件 `failure_retried`（`actor="human"`，`message=f"Resumed {milestone_id} after manual handoff ({handoff_sha[:7]})"`，`payload={"task_ids": resolved_task_ids, "milestone_ids": [milestone_id], "source": "human", "mode": "handoff", "branch_name": branch_name, "baseline_sha": baseline_sha, "handoff_sha": handoff_sha, "note": clean_note, "note_source": "human" if clean_note else None, "diagnosis_id": None, "idempotency_key": idempotency_key, "applied": {"handoff_sha": handoff_sha, "note": clean_note}}`）。这样 `failure_epoch`、里程碑修复轮预算重置、晨报与 `count_human_interventions` 自动无缝衔接。
   - **交还说明透传到里程碑评审**：若最新的 `failure_retried` 事件带 `mode == "handoff"`、目标包含当前 `milestone.id` 且 `note` 非空，`_run_milestone_gate_and_review` 在首次调用 `self._run_review` 时将该人工交还说明拼入 `acceptance_criteria`（例如 `"Project owner handoff note:\n<note>"`），让里程碑评审知晓人工处理背景；无 `note` 时提示词一字不改。
3. **换模型重试（`diagnosis.py`、`db.py`、`engine.py`）**：
   - **校验 `validate_retry_model(retry_model: object, cfg: BatonConfig | None = None, *, needs_worktree_edits: bool = True) -> str`（`diagnosis.py`）**：
     - 须为非空字符串，`.strip()` 后不含空白字符且长度 ≤ 256；用 `:` 切出 `provider` 与 `model_spec`，两者均非空（且 `@` 若存在，模型名与档位段均非空），否则抛 `DiagnosisError("invalid_retry_model", "retry_model must be a valid provider:model[@effort] string.")`。
     - 当传入 `cfg` 时：`provider` 必须在 `cfg.providers` 中（否则抛 `DiagnosisError("unknown_retry_provider", f"Provider {provider!r} is not configured.")`）；若 `needs_worktree_edits` 为真且 `cfg.providers[provider].type == "http"`，抛 `DiagnosisError("http_provider_cannot_edit", f"Provider {provider!r} is HTTP-only and cannot edit files in a worktree.")`。
   - **`plan_retry` 与 `StateStore.retry_failed_run`**：
     - `plan_retry` 新增关键字参数 `retry_model: object = None` 与 `cfg: BatonConfig | None = None`。`needs_worktree_edits = bool(failed) or any(m["status"] == TaskStatus.FAILED.value for m in milestones)`（若任务和里程碑列表均无失败项，即为规划阶段失败，`needs_worktree_edits = False`，允许 HTTP 提供方参与规划重试）。返回字典新增 `"retry_model": validated_model_or_none`。
     - `StateStore.retry_failed_run` 新增关键字参数 `retry_model: str | None = None` 与 `cfg: BatonConfig | None = None`：
       - **向后兼容硬约束**：当 `retry_model is None` 且原有可选参数全为 `None` 且 `source == "human"` 时，`extended` 仍为 `False`，写出的 `failure_retried` 事件载荷保持 `{"task_ids": task_ids, "milestone_ids": milestone_ids}` 一字不差（保护 `tests/test_diagnosis_retry_note.py` 等既有断言）。
       - 当传入 `retry_model` 时，`extended = True`；`applied` 中包含 `"retry_model": plan["retry_model"]`（未传 `retry_model` 时**不往 `applied` 加该键**，保护既有 `/retry` 响应结构测试！），`failure_retried` 事件 `payload` 中写入 `"retry_model": plan["retry_model"]`。
   - **引擎单次重试覆盖（`diagnosis.py` + `engine.py`）**：
     - `TaskOverlay` 新增字段 `retry_model: str | None = None`。`task_overlay` 在最新一条 `failure_retried` 事件满足 `retry.get("mode") != "handoff"`、`task_id in (retry.get("task_ids") or [])` 且 `retry.get("retry_model")` 为非空字符串时填入该值。
     - 新增 `milestone_retry_model(events: list[dict[str, Any]], milestone_id: str) -> str | None`：当最新一条 `failure_retried` 事件满足 `retry.get("mode") != "handoff"`、`retry.get("task_ids") == []`、`milestone_id in (retry.get("milestone_ids") or [])` 时返回其 `retry_model`（否则 `None`）。
     - 新增 `planner_retry_model(events: list[dict[str, Any]]) -> str | None`：当最新一条 `failure_retried` 事件满足 `retry.get("task_ids") == []` 且 `retry.get("milestone_ids") == []` 时返回其 `retry_model`（否则 `None`）。
     - `_execute_task`：在任务尝试循环外维护 `escalated_in_retry = False`（每当循环内触发 `current_role = spec.escalate_role` 升级角色时置 `escalated_in_retry = True`）。当 `overlay.retry_model` 非空、`step_up_target is None`、`not escalated_in_retry` 且其 `provider in self.cfg.providers` 时，本次尝试的执行模型直接使用 `self.cfg.resolve_role(current_role, model_overrides={current_role: overlay.retry_model})` 解析出的 `(provider, model)`，`reason = f"Retry model selected after failure: {overlay.retry_model}."`，`pin_honored = False`，且调用 `self._invoke_role` 时 `preferred=()`、`model_overrides={**overrides, current_role: overlay.retry_model}`（从而压过任务分工表 `exec_specs`、任务 `pinned` 与阵容默认模型；若该模型在调用时撞限额或认证失效，仍照常走角色 `fallback` 链；若第一轮自愈后触发 `schedule_step_up` 或 `escalate_role`，后续升档/升级角色照常使用升级目标模型而非重复卡在已失败的 `retry_model`）。其他未失败任务完全不受影响。
     - `_apply_milestone_fix`：若 `rm = diagnosis.milestone_retry_model(self.store.get_events(run_id, limit=-1), milestone.id)` 非空且其 `provider in self.cfg.providers`，调用 `critical_executor` 时传 `model_overrides={**overrides, "critical_executor": rm}`。
     - `_ensure_plan`：若 `pm = diagnosis.planner_retry_model(self.store.get_events(run_id, limit=-1))` 非空且其 `provider in self.cfg.providers`，调用 `tactical_planner` 时传 `model_overrides={**overrides, "tactical_planner": pm}`。

### HTTP 接口契约

**铁律**：`GET /api/runs/{id}/diagnosis` 的顶层键集合已被 `tests/test_failure_diagnosis_web.py::test_overview_keys_match_the_studio_contract` 严格钉死，**严禁向 `GET /api/runs/{id}/diagnosis` 响应增加任何键**。新增独立的 `handoff` 接口，并向 `POST /api/runs/{id}/retry` 增加可选字段 `retry_model`：

1. **`GET /api/runs/{id}/handoff`**：
   - 与 `_get_run_diagnosis` 一样走只读运行工作区解析（`_RunReadWorkspace`），运行不存在返回 `404`。
   - 返回 `200`：
     ```json
     {
       "run_id": "run-...",
       "handoff": { ... } | null,
       "failed_models": ["codex_sub:gpt-6.2-sol@max"],
       "retry_models": [
         {
           "provider": "claude_sub",
           "model": "claude-opus-5-5",
           "label": "Claude Opus 5.5",
           "family": "claude",
           "efforts": ["low", "medium", "high"],
           "default_effort": "high"
         }
       ]
     }
     ```
   - `handoff` 为 `handoff.inspect_handoff(store, repo, cfg, run_id)` 的返回值（非 `FAILED`、无失败里程碑或非 Git 仓库时为 `null`）。
   - `failed_models`：排序去重列表，合并：
     1. 任务级失败模型 `diagnosis.failed_models(facts)`；
     2. 当无失败任务但有失败里程碑时，当前 `failure_epoch` 内 `event["milestone_id"] == failed_milestone_id` 且 `payload.get("role") == "critical_executor"` 的 `role_completed` 事件中的 `f"{payload['provider']}:{payload['model']}"`；
     3. 当规划阶段失败（无失败任务且无失败里程碑）时，当前 `failure_epoch` 内 `payload.get("role") == "tactical_planner"` 的 `role_completed` 事件中的 `f"{payload['provider']}:{payload['model']}"`。
   - `retry_models`：取 `scene_mode.target_options(self._readiness(workspace.repo, cfg))` 的就绪模型列表（每项序列化结构与 `/api/scene-mode` 的 `options` 一致：`provider`、`model`、`label`、`family`、`efforts`、`default_effort`；当存在失败任务或失败里程碑需要编辑工作树时过滤掉 `cfg.providers[p].type == "http"` 的纯 HTTP 提供方，规划阶段失败则保留）。
2. **`POST /api/runs/{id}/handoff`**：
   - 将 `"_post_run_handoff"` 注册进 `web_server._dispatch` 的 `_launch_lock` 写锁处理器集合；在 HTTP 层统一把 `HandoffConflictError` 映射为 `_LineageError(exc.code, exc.message, **(exc.details or {}))`（409），把 `DiagnosisError` 映射为 `_BadRequest(str(exc))`（400）。请求体必须为 JSON 对象且只允许键 `{"action", "note", "idempotency_key"}`（多余键或非法类型返回 `400`）：
   - `action == "prepare"`：
     - 调 `handoff.prepare_takeover_worktree(store, repo, cfg, run_id, actor="human")`；成功返回 `200 {"run_id": run_id, "handoff": info}`。
   - `action == "return"`：
     - **先校验参数与幂等重放（在卸载接手目录之前完成，绝不在 400/409 拒绝请求时误删目录）**：
       - 校验 `idempotency_key`（若提供则调 `diagnosis.validate_idempotency_key`）与 `note`（若提供须为长度 ≤ `MAX_NOTE_CHARS` 的字符串）。
       - 若带 `idempotency_key` 且 `replay = diagnosis.find_retry_replay(events, idempotency_key)` 非空：当 `replay.get("mode") == "handoff"` 时直接返回 `200 {"run_id": run_id, "status": store.get_run(run_id)["status"], "retried_tasks": replay.get("task_ids") or [], "applied": replay.get("applied"), "replayed": True}`；当 `replay.get("mode") != "handoff"` 时返回 `400`（跨模式幂等键冲突）。
       - 校验运行存在（否则 `404`）、`run["status"] == "FAILED"`（否则 `409 RUN_NOT_FAILED`），且无活动运行锁/停止请求/未决人工决策（否则 `409 RUN_BUSY`）；若 `run["start_sha"]` 非空则 `_validate_run_branch(repo, run)`。
     - 调 `info = handoff.inspect_handoff(store, repo, cfg, run_id)`：
       - `info is None` -> `409 HANDOFF_UNAVAILABLE`；
       - `info["dirty"]` -> `409 WORKTREE_DIRTY`（附 `dirty_files`）；
       - `not info["valid_base"]` -> `409 INVALID_HANDOFF_BASE`；
       - `info["head_sha"] == info["baseline_sha"]` -> `409 NO_HANDOFF_COMMIT`。
     - 全部前置校验通过后，调 `handoff.cleanup_takeover_worktrees(store, repo, cfg, run_id, refuse_dirty=True)` 卸载接手目录（保留 `branch_name` 上的 `head_sha`）。
     - 调 `retried = store.return_handoff_run(run_id, milestone_id=info["milestone_id"], branch_name=info["branch_name"], baseline_sha=info["baseline_sha"], handoff_sha=info["head_sha"], note=payload.get("note"), idempotency_key=payload.get("idempotency_key"))`。
     - 调 `store.resume_run(run_id)`，记 `run_resumed`（`actor="human"`，`message="Run resumed after manual handoff"`），调 `pid = self._spawn_run_daemon(run_id, RunStatus.PAUSED)`，成功时记 `daemon_spawned` 并返回 `200 {"run_id": run_id, "status": "RUNNING", "milestone_id": info["milestone_id"], "handoff_sha": info["head_sha"], "retried_tasks": list(retried), "daemon_pid": pid, "applied": retried.applied}`。
3. **`POST /api/runs/{id}/retry` 扩展与接手目录联动**：
   - `web_diagnosis._RETRY_KEYS` 新增 `"retry_model"`。
   - **校验与卸载顺序（严禁在 400/409 拒绝时删除接手目录）**：
     1. 幂等重放命中（且 `replay.get("mode") != "handoff"`）时按原逻辑直接返回 `replayed: True`（若拿已用于 `handoff` 的 `idempotency_key` 调 `/retry` 则返回 `400`）。
     2. 调只读 `handoff.assert_takeover_worktrees_clean(store, repo, cfg, run_id)`：若接手目录里有未提交的人工改动，立即返回 `409 WORKTREE_DIRTY`（保留接手目录原封不动）。
     3. 当请求带 `retry_model` 时：先用当前配置校验 `validate_retry_model(retry_model, cfg, needs_worktree_edits=...)`（失败返回 `400`），再用 `self._readiness(workspace.repo, cfg)` 检查所选 `provider` 是否 `ready`（未就绪返回 `409 {"error": ..., "code": "PROVIDER_NOT_READY"}`）。
     4. 执行 `web_diagnosis.retry_failed_run(store, run_id, options, cfg=cfg)` 完成全部选项校验与 SQLite 状态流转。
     5. **仅在 `retry_failed_run` 成功后、拉起守护进程前**，调 `handoff.cleanup_takeover_worktrees(store, repo, cfg, run_id, refuse_dirty=False)` 安全卸载干净的接手目录以解锁里程碑分支。
   - 在 `_post_run_stop_and_replan`（以及 `OrchestrationEngine.stop_run_for_replan`）成功停止运行后，清理残留接手目录（`refuse_dirty=False`，忽略清理异常）。

### Studio 前端契约

**既有测试与并行改动保护（铁律）**：

- `web/src/components/guided/FailureDiagnosisSummary.tsx`、`failureDiagnosis.ts` 及其测试文件 `FailureDiagnosisSummary.test.ts`、`failureDiagnosis.test.ts` **保持零破坏**：
  - 不改变 `primaryFailureAction` 返回的按钮顺序与 `FailureDiagnosisSummary` 内部的 `data-action` 列表（`FailureDiagnosisSummary.test.ts` 精确断言了 `view.actions()`）。
  - 不向 `MESSAGES[locale].guided.m3.failed` 增加键（`failureDiagnosis.test.ts:214` 钉死了它的 11 个键）。
  - 不向 `MESSAGES[locale].guided.m3.diagnosis` 增加带缩写大写字母的句子（`failureDiagnosis.test.ts:207` 钉死了严格单句首大写正则），也不向 `MESSAGES[locale].guided.m3` 顶层新增分组键（`i18n.test.ts:348` 钉死了 20 个顶层分组）。
  - 所有新增界面文案统一放在 **`MESSAGES[locale].guided.relay.failureRecovery`** 下（满足中英键对称、英文纯 7-bit ASCII 字符——不含 `·` 或弯引号、**中文每个字符串或函数返回值必须至少含一个汉字**——无档位占位符 `'-'` 在 JSX 中直接渲染字面量而非放进 `MESSAGES.zh`，提供方显示统一过 `formatProviderDisplay(opt.provider)` 以确保绝不出现裸 `opencode`）。
  - `FailureDiagnosis.css` 契约红线：`FailureDiagnosis.css` 受 `tokensContract.test.ts`（`PHASE_9_CSS`）与 `FailureDiagnosisSummary.test.ts` 双重扫描，新增样式的 `gap`/`margin*`/`padding*`/`inset*`/`height`/`min-height`/`max-height` **必须全部是 `4px` / `0.25rem` 的整数倍**（禁止 `2px`/`0.125rem` 或百分比 `height`），禁止在非 badge 选择器使用 `--fs-badge`，且文件中（含注释）**禁止出现** `--status-passed`、`green`/`emerald`/`lime`/`success`、`animation`、`@keyframes`、`gradient` 及任何 emoji。
  - **禁止触碰** `web/src/i18n/messages.ts` 中 `SETTINGS_EN` / `SETTINGS_ZH` 区域，**禁止触碰** `GuidedBrainstormStep.tsx`、`GuidedLaunchBar.tsx`、`Preferences.tsx`、`registry.ts`、`index.css`、`motion.ts`、`LiquidThemeEngine.ts`、`theme/*`。

1. **API 客户端（`web/src/api/diagnosis.ts`、`web/src/api/client.ts`）**：
   - `RetryRunRequest` 新增可选 `retry_model?: string`；`RetryRunResult.applied` 新增可选 `retry_model?: string | null`、`handoff_sha?: string | null`。
   - 新增类型 `RunHandoffInfo`、`RetryModelOption`（复用或对齐 `SceneTargetOption`）、`RunHandoffResponse`、`PostRunHandoffRequest`（`{ action: 'prepare' | 'return'; note?: string; idempotency_key?: string }`）、`PostRunHandoffResult`。
   - `BatonApiClient` 新增：
     - `getRunHandoff(runId: string): Promise<RunHandoffResponse>`（`this.mode !== 'local'` 时返回 `{ run_id: runId, handoff: null, failed_models: [], retry_models: [] }`）。
     - `postRunHandoff(runId: string, body: PostRunHandoffRequest): Promise<PostRunHandoffResult>`。
   - `FailureDiagnosisClient`（`FailureDiagnosisSummary.tsx`）将 `getRunHandoff` 与 `postRunHandoff` 声明为**可选方法**（`Partial<Pick<BatonApiClient, 'getRunHandoff' | 'postRunHandoff'>>`），这样既有 `FailureDiagnosisSummary.test.ts` 中的 `fakeClient` 无需改动即可通过类型检查！
2. **新组件 `web/src/components/guided/FailureRecoverySection.tsx`（挂载于 `ContextDrawer.tsx` 的 `FailedRunDecisionPanel` 内，`FailureDiagnosisSummary` 正下方）**：
   - 仅当 `diagnosis?.client?.getRunHandoff` 存在时激活读取（随 `runId`、`diagnosis.refreshKey` 变化重读，并在 `typeof window !== 'undefined' && typeof window.addEventListener === 'function'` 时监听 `window` 的 `focus` 事件静默刷新一次——兼容 Vitest 中无 `addEventListener` 的轻量 `window` 桩——方便开发者从编辑器提交切回 Studio 时无需手点刷新即可直接交还）。
   - **单一主按钮守卫**：`FailureDiagnosisSummary` 已持有当前阶段的唯一 `data-primary="true"` 按钮，`FailureRecoverySection` 内的所有按钮一律不设 `data-primary="true"`，样式全部复用 `ContextDrawer.css` / `FailureDiagnosis.css` 现有 CSS 变量令牌（严禁写裸像素字号或裸十六进制颜色，确保 `tokensContract.test.ts` 全绿）。
   - **第一部分：换模型重试（`retry_models.length > 0` 时渲染）**：
     - 未展开时显示次级按钮 `换模型重试` / `Retry with another model`（`data-action="open_retry_with_model"`，`disabled={blocked}`）。
     - 点击后展开内联确认区（`data-confirm-open="retry_with_model"`）：
       - 模型 `<select>`（`data-field="retry-model-select"`）：列出 `retry_models`，若某项的 `${opt.provider}:${opt.model}` 匹配 `failed_models` 的去档位前缀，在选项文字末尾标注 `（上次失败）` / ` (failed)`；初始默认选中第一个**不在** `failed_models` 中的模型（若全在其中则选第一项）。
       - 思考档位 `<select>`（`data-field="retry-effort-select"`）：跟随当前选中模型的 `efforts`（默认 `default_effort`；`efforts` 为空时禁用并显示 `-`）。
       - 可选说明 `<textarea>`（`给模型的说明（可选）` / `Note for the model (optional)`）。
       - 作用范围说明：`仅本次重试改用所选模型，后续任务保持原模型分工。` / `Only this retry uses the selected model; later tasks keep their assigned models.`
       - 确认按钮 `用所选模型重试` / `Retry with this model`（`data-action="submit_retry_with_model"`）与 `取消` / `Cancel`：每次打开生成固定 `idempotency_key`（失败重试保留同一 key），调 `client.retryRun(runId, { retry_model, ...(note.trim() ? { note: note.trim(), note_source: 'human' } : {}), idempotency_key })`，成功后收起并调 `diagnosis.onRetried()`；409/400 错误在确认区内以 `role="alert"` 本地化展示。
   - **第二部分：人工接手（`handoff !== null` 时渲染）**：
     - 使用 `<details className="failure-recovery__takeover" data-takeover="true">` 包裹，`<summary>` 标题为 `人工接手` / `Manual takeover`。
     - **折叠/展开规则**：初始当 `handoff.dirty || handoff.ahead_commits > 0 || !handoff.worktree_exists` 时自动展开，干净且 `0` 个新提交时默认折叠（用户手动点开/收起后尊重用户操作；当后台刷新首次变为 `dirty` 或 `ahead_commits > 0` 时自动展开）。
     - 若 `!handoff.worktree_exists`：
       - 显示里程碑分支 `handoff.branch_name`，提示 `尚未准备接手目录。创建后可在本地修改并提交，再交还继续运行。` / `No takeover worktree yet. Prepare one to edit and commit locally, then hand back to resume.`
       - 按钮 `准备接手目录` / `Prepare worktree`（加载态 `准备中...` / `Preparing...`，`data-action="handoff_prepare"`），点击调 `postRunHandoff(runId, { action: 'prepare' })` 并更新状态。
     - 若 `handoff.worktree_exists`：
       - 展示两行只读代码字段及各自的一键复制按钮（`复制` / `Copy` -> `已复制` / `Copied`）：
         - `接手目录` / `Worktree path`：`<code data-field="handoff-path">{handoff.worktree_path}</code>`
         - `里程碑分支` / `Milestone branch`：`<code data-field="handoff-branch">{handoff.branch_name}</code>`
       - 状态提示（`data-field="handoff-status"`，按优先级）：
         1. `!handoff.valid_base`：`当前分支或基准与里程碑分支不一致，请切回原里程碑分支后再交还。` / `Current branch or base does not match the milestone branch. Switch back before handing back.`
         2. `handoff.dirty`：中文 `检测到 N 个未提交文件。请先提交或还原改动后再交还。`；英文按单复数渲染 `1 uncommitted file detected. Commit or discard changes before handing back.` / `N uncommitted files detected. Commit or discard changes before handing back.`
         3. `handoff.ahead_commits > 0`：中文 `检测到 N 个新提交，可以交还并继续运行。`；英文按单复数渲染 `1 new commit ready to hand back.` / `N new commits ready to hand back.`
         4. 其余（干净且 0 新提交）：`在该目录修改并提交（git commit）后点击「交还并继续」，将从自动检查和里程碑评审恢复运行。` / `Edit and commit in this worktree, then hand it back to resume from automated checks and milestone review.`
       - 可选交还说明输入框（`给里程碑评审的说明（可选）` / `Note for milestone review (optional)`）。
       - 按钮行：
         - `刷新状态` / `Refresh status`（`data-action="handoff_refresh"`）：重新调用 `getRunHandoff(runId)`。
         - `交还并继续` / `Hand back & continue`（`data-action="handoff_return"`）：当 `blocked || submitting || !handoff.can_return` 时直接 `disabled`；点击调 `postRunHandoff(runId, { action: 'return', ...(note.trim() ? { note: note.trim() } : {}), idempotency_key })`，成功后调 `diagnosis.onRetried()`；若返回 `WORKTREE_DIRTY`、`NO_HANDOFF_COMMIT`、`INVALID_HANDOFF_BASE`、`RUN_NOT_FAILED`、`RUN_BUSY`，以 `role="alert"` 显示对应中英文提示并重读 `getRunHandoff`。
3. **时间线事件本地化（`web/src/i18n/liveEvents.ts`）**：
   - `handoff_worktree_prepared`：标签 `{ en: 'Takeover Worktree Ready', zh: '接手目录已就绪' }`，摘要 `{ en: 'Prepared takeover worktree for manual edits', zh: '已准备人工接手目录' }`（同时在 `formatFailureEvent` 与 `FALLBACK_SUMMARY_BY_KIND` 中处理，确保即使 `rawMessage` 含英文或中文工作树路径也稳定输出本地化摘要）。
   - `manual_handoff_returned`：标签 `{ en: 'Handed Back', zh: '已交还修改' }`，摘要 `{ en: 'Handed back with manual changes', zh: '已交还修改并继续' }`（同样在 `formatFailureEvent` 与 `FALLBACK_SUMMARY_BY_KIND` 中处理）。
   - `failure_retried`（`formatFailureEvent` 增强）：
     - 当 `payload.mode === 'handoff'` 时，摘要渲染为 `Handed back with manual changes · Started by you` / `已交还修改并继续 · 由你发起`；
     - 当 `payload.retry_model` 为非空字符串时，先经 `formatProviderReferences(retryModel)` 脱敏提供方名（将 `dsh_opencode:...` 转为 `DSH:...`），摘要附带所换模型（例如 `Failed work retried with Claude:opus@high · Started by you` 或原规范串经 `formatProviderReferences` 后的结果 / `已改用 ... 重试失败的工作 · 由你发起`，保留原有无 `retry_model` 时的输出一字不改，确保现有 `liveEvents` 测试全过）。

### 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. `GET /api/runs/{id}/handoff` 全程纯只读：不创建/删除目录，不改 Git 引用，不写 SQLite。
2. `GET /api/runs/{id}/diagnosis` 的响应键集合与结构一字不改。
3. 不带 `retry_model` 的 `store.retry_failed_run(run_id)` 与 `POST /api/runs/{id}/retry` 写出的事件载荷与响应字段集合与现在完全相同。
4. 接手目录存在未提交改动（`list_changed_files(..., base_ref="HEAD")` 非空）时，`POST /api/runs/{id}/handoff`（`action: "return"`）与 `POST /api/runs/{id}/retry` 都必须返回 `409 WORKTREE_DIRTY`，绝不删除或覆盖未提交文件。
5. 卸载接手目录时必须先解绑共享 `web/node_modules` 联接（复用 `remove_worktree(..., branch_name=None)`），**绝不能递归删除主仓库 `web/node_modules`，也绝不能删除里程碑分支 `refs/heads/milestone/...`**。
6. 交还成功后，该里程碑上旧的 `review_json` 被清空，`fix_round` 预算重置为 0；若无剩余 `PENDING` 任务，引擎直接执行该里程碑的机械门禁与 `milestone_reviewer`，绝不在门禁/评审前先调 `critical_executor` 跑一轮多余的自动修复。
7. `retry_model` 只作用于本次被重试的失败任务（或失败里程碑的修复执行者、规划失败时的规划器），且在任务分工开启时也能压过该失败任务的分工表首选模型；同一运行中其他已通过或未开始的任务与后续里程碑不受影响。
8. 现有测试文件零修改，且所有既有前端/后端测试原样通过。

**只需接受（不作为缺陷或阻断项）**：

1. 规划阶段失败（尚无任何里程碑分支）时没有里程碑工作树可接手，`handoff` 返回 `null`，面板只提供换模型重试与原有重试/重规划操作。
2. 人工在接手目录提交的代码本身不受单个任务的 `allowed_paths` 白名单限制（与里程碑修复轮的权限一致：项目拥有者自己提交的跨文件修复即为权威决定，后续由里程碑机械门禁、里程碑评审和 L0 终审把关）。
3. `stop_and_replan` 是用户主动确认放弃当前运行并重做蓝图的终结操作，清理残留接手目录时采用 `refuse_dirty=False`。
4. 换模型重试在第一轮尝试用所选 `retry_model` 失败并耗尽 `max_self_heal_attempts` 后，若触发 `schedule_step_up` 或 `escalate_role`，后续升档/升级按既有规则执行。

## Milestones

### M1: 后端接手目录、交还恢复与换模型派发

- **范围**：新增 `src/vibebaton/handoff.py`；修改 `src/vibebaton/diagnosis.py`、`src/vibebaton/db.py`、`src/vibebaton/engine.py`；新增 `tests/test_handoff_and_retry_model_engine.py`。
- **交付**：
  - `handoff.py` 实现 `HandoffConflictError`、`takeover_worktree_path`、`inspect_handoff`、`prepare_takeover_worktree`、`assert_takeover_worktrees_clean`、`cleanup_takeover_worktrees`。
  - `diagnosis.py` 实现 `validate_retry_model`、`plan_retry(..., retry_model=..., cfg=...)`、`TaskOverlay.retry_model`、`milestone_retry_model`、`planner_retry_model`。
  - `db.py` 扩展 `retry_failed_run(..., retry_model=..., cfg=...)` 并新增 `return_handoff_run`。
  - `engine.py` 在里程碑失败落库 `FAILED` 后自动准备接手目录、在里程碑启动前与 `stop_run_for_replan` 后清理残留接手目录、在交还带 `note` 时向里程碑评审透传说明，并在 `_execute_task`、`_apply_milestone_fix`、`_ensure_plan` 中接入 `retry_model`。
- **门禁**：
  - `python scripts/run_tests_parallel.py test_handoff_and_retry_model_engine test_failure_diagnosis test_diagnosis_retry_note test_diagnosis_milestone_facts test_scene_mode_engine test_stash_identity`
  - `python scripts/run_tests_parallel.py`

### M2: HTTP 接口与契约文档

- **范围**：修改 `src/vibebaton/web_diagnosis.py`、`src/vibebaton/web_server.py`、`docs/guided2/session_contract.md`；新增 `tests/test_handoff_and_retry_model_api.py`。
- **交付**：
  - `GET /api/runs/{id}/handoff` 与 `POST /api/runs/{id}/handoff`（`prepare` 与 `return`，含幂等重放与全部 409 错误码映射）。
  - `POST /api/runs/{id}/retry` 支持 `retry_model`（含提供方就绪检查 `409 PROVIDER_NOT_READY`）与脏接手目录保护（`409 WORKTREE_DIRTY`）；`stop_and_replan` 清理残留接手目录。
  - 更新 `docs/guided2/session_contract.md`。
- **门禁**：
  - `python scripts/run_tests_parallel.py test_handoff_and_retry_model_api test_failure_diagnosis_web test_guided_api test_scene_mode_api test_web_server`
  - `python scripts/run_tests_parallel.py`

### M3: Studio 失败面板换模型重试、人工接手与时间线

- **范围**：新增 `web/src/components/guided/FailureRecoverySection.tsx`、`web/src/components/guided/FailureRecoverySection.test.ts`、`web/src/i18n/liveEvents.handoff.test.ts`；修改 `web/src/api/diagnosis.ts`、`web/src/api/client.ts`、`web/src/components/guided/FailureDiagnosisSummary.tsx`（仅扩展 `FailureDiagnosisClient` 可选方法类型）、`web/src/components/guided/ContextDrawer.tsx`、`web/src/components/guided/FailureDiagnosis.css`、`web/src/i18n/messages.ts`、`web/src/i18n/liveEvents.ts`（确保现有测试文件 100% 零修改）。
- **交付**：
  - `BatonApiClient` 新增 `getRunHandoff`、`postRunHandoff` 及 `RetryRunRequest.retry_model`。
  - `FailureRecoverySection` 实现「换模型重试」（失败模型标记、异构模型默认预选、档位联动、幂等 key、错误提示）与可折叠「人工接手」（自动展开规则、`window focus` 静默刷新、路径/分支复制、四态文案、未就绪时禁用「交还并继续」、旧运行一键准备接手目录）。
  - `liveEvents.ts` 与 `messages.ts`（`guided.relay.failureRecovery`）补齐双语文案，严守单一主按钮与设计令牌约束。
- **门禁**：
  - `npm --prefix web test`
  - `npm --prefix web run typecheck`
  - `npm --prefix web run build -- --configLoader runner`
  - `python scripts/run_tests_parallel.py`

## Verification & Acceptance Criteria

1. **失败自动备好接手目录**：两里程碑（M1、M2）运行中，M1 因任务失败或里程碑评审耗尽进入 `FAILED` 时，`<worktree_root>/<短ID>/takeover-m1` 已自动检出在 `milestone/<短ID>-m1` 上，记录 `handoff_worktree_prepared` 事件，`inspect_handoff` 返回 `worktree_exists: true`、`ahead_commits: 0`、`dirty: false`、`can_return: false`。
2. **只读契约**：调用 `GET /api/runs/{id}/handoff` 前后，仓库分支引用、worktree 列表与 SQLite 事件数量完全不变；`GET /api/runs/{id}/diagnosis` 的响应键集合与 Phase 22 完全一致。
3. **旧运行补建与幂等保护**：对没有接手目录的 `FAILED` 运行调 `POST /api/runs/{id}/handoff`（`{"action": "prepare"}`）可创建接手目录；目录已存在且含人工修改时再次调 `prepare` 不会覆盖或重置人工改动；用户误删目录后再次调 `prepare` 仍保留当前失败轮最初的 `baseline_sha`。
4. **脏目录与无提交拦截**：
   - 接手目录存在未提交修改或未跟踪源码文件时，`POST /api/runs/{id}/handoff`（`action: "return"`）与 `POST /api/runs/{id}/retry` 均返回 `409`（`code: "WORKTREE_DIRTY"`，含 `dirty_files`），目录中的未提交文件原封不动；但目录中存在 `web/node_modules` 联接或 `__pycache__` 不会被误判为脏。
   - 接手目录干净但未产生新提交（`head_sha == baseline_sha`）时，`action: "return"` 返回 `409`（`code: "NO_HANDOFF_COMMIT"`）。
5. **交还恢复并跑通后续里程碑（端到端核心闭环）**：
   - **里程碑级失败交还**：M1 所有任务已通过、M1 评审耗尽失败后，人工在 `takeover-m1` 提交一个新 commit 并调 `POST /api/runs/{id}/handoff`（`action: "return"`，附 `note`）：接手目录被安全卸载（`milestone/<短ID>-m1` 分支与新提交保留，主仓库 `web/node_modules` 完好），M1 **不调 `critical_executor`**，直接执行 M1 机械门禁与 `milestone_reviewer`（提示词含人工 `note`），通过后合入运行分支并自动执行、通过 M2，整次运行到达 `READY_FOR_FINAL_GATE`。
   - **任务级失败交还**：M1 含 `M1-T1`（`FAILED`）与依赖它的 `M1-T2`（`PENDING`）时，人工在 `takeover-m1` 提交修复并交还：`M1-T1` 标为 `PASSED`，引擎在人工提交之上继续自动执行 `M1-T2`，随后跑 M1 门禁与评审并进入 `READY_FOR_FINAL_GATE`。
   - 携带相同 `idempotency_key` 重复提交 `action: "return"` 返回 `200`（`replayed: true`），不重复写事件或重启守护进程。
6. **换模型重试精准生效**：
   - 在开启任务分工（`scenes` 非空）的运行中，`M1-T1` 在模型 A 上失败后，调 `POST /api/runs/{id}/retry` 传 `retry_model: "<providerB>:<modelB>@high"`：重跑时 `M1-T1` 实际派发给 `<providerB>:<modelB>@high`（压过任务分工表首选），而后续 `M1-T2` 与 M2 任务仍按原任务分工表/阵容派发。
   - 里程碑级失败（无失败任务）传 `retry_model` 重试时，该里程碑的修复轮 `critical_executor` 使用 `retry_model`。
   - 传未配置提供方、任务/里程碑失败传纯 HTTP 提供方返回 `400`；传未就绪提供方返回 `409 PROVIDER_NOT_READY`。
   - 不传 `retry_model` 的普通重试，事件载荷与响应与 Phase 22 逐字段一致。
7. **Studio 失败面板与时间线**：
   - `FailureRecoverySection` 在 `retry_models` 非空时展示「换模型重试」，默认预选非 `failed_models` 的模型并对失败过的模型标出 `（上次失败）` / `(failed)`，切换模型联动档位，确认后带 `retry_model` 与 `idempotency_key` 调 `retryRun`。
   - `handoff` 非空时渲染「人工接手」`<details>`：干净且 0 新提交时默认折叠，脏或有新提交或目录缺失时自动展开；`window` 触发 `focus` 时静默刷新；未满足 `can_return` 时「交还并继续」按钮禁用并显示对应四态说明；满足后点击调 `postRunHandoff({ action: 'return', ... })` 并刷新运行；目录缺失时可点「准备接手目录」。
   - `handoff_worktree_prepared`、`manual_handoff_returned` 及带 `mode: "handoff"` / `retry_model` 的 `failure_retried` 在中英文时间线上有本地化名称与摘要。
   - 整个失败抽屉保持至多一个 `data-primary="true"` 主按钮。
8. **全量门禁与零既有测试修改**：`git diff main -- tests/ web/src/**/*.test.*` 对既有测试文件无任何修改，且以下门禁全部通过：

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已自行拍板的决策（待用户回来复核）

用户离开前授权按默认推荐值持续推进，以下五项均取推荐值 A：

1. **接手目录检出在哪个分支上**
   - **A（已取）**：直接检出在失败里程碑的 `milestone/<短ID>-<里程碑>` 分支上，交还或重试前先卸载该 worktree（不删分支）。开发者在里面直接 `git commit` 就落在该里程碑分支上，零分支合并摩擦；且未交还前有脏文件检查保护。
   - B：另开一条 `handoff/<短ID>-<里程碑>` 临时分支，交还时再快进/合并回里程碑分支。多一层分支概念与合并状态。
2. **任务级失败（同一里程碑还有未跑的下游 `PENDING` 任务）能否人工接手交还**
   - **A（已取）**：支持。交还时只把当前 `FAILED` 任务标为人工解决（`PASSED`），尚未执行的下游 `PENDING` 任务在人工新提交之上继续自动跑，跑完再进里程碑门禁与评审；若原本所有任务都已 `PASSED`（如 P21、P22 的里程碑评审熔断），则立即进里程碑门禁与评审。两种失败形态体验完全统一。
   - B：仅当里程碑内所有任务都已 `PASSED` 时才开放人工接手。任务卡死时仍没法人工帮一把后继续。
3. **换模型重试的作用范围**
   - **A（已取）**：单次重试覆盖（通过事件 `overlay` 作用于本次失败的任务、里程碑修复轮或规划器），不改写项目的 `baton.toml` 与运行的全局 `model_overrides_json`，避免把一次救急模型带进后续无关领域任务。
   - B：永久改写整次运行对应角色的 `model_overrides_json`。开启任务分工时角色覆盖本来就会被分工表压过，且会污染后续里程碑。
4. **面板信息密度与默认折叠**
   - **A（已取，采纳 Gemini 文案顾问建议）**：「人工接手」用 `<details>` 包裹，干净且尚无新提交时默认折叠，检测到未提交文件、已有新提交或目录缺失时自动展开，并在窗口重新获得焦点（`window focus`）时自动静默刷新 Git 状态。
   - B：始终全量展开并要求每次手点刷新按钮。窄抽屉里会把失败原因挤出首屏，且从编辑器切回 Studio 多一次点击。
5. **Phase 23 与「签收页看 diff、逐行批注」的分期**
   - **A（已取）**：本期聚焦失败面板闭环（「人工接手交还」+「换模型重试」），拆为 3 个紧致里程碑；「签收页看 diff、逐行批注」作为紧随其后的 Phase 24 独立立项。吸取 P21、P22 教训，避免单期横跨施工失败抽屉与签收页两套互不相干的大表面导致评审发散。
   - B：两套功能塞进同一期 RFC。
