# VibeBaton Studio Workbench, Phase 19: 新项目首跑可靠性

- **状态**：已立项生效。2026-12-09 用户对文末三项拍板，全部取推荐值；随后说「立项并发车」。Phase 18 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P18.md](../docs/RFC_STUDIO_WORKBENCH_P18.md)。
- **来源**：外部试点 [docs/PILOT_WORKSCHEDULE.md](../docs/PILOT_WORKSCHEDULE.md)。VibeBaton 第一次用在别的仓库上，就撞上了 F07、F08、F09、F03、F02。这些问题只会在「新项目、第一次运行」时出现，所以本仓库自举的 21 次运行从没碰到过。
- **复核**：经过两轮对抗复核，都逐条对照了代码。第一轮发现阻断 3 处、应修 10 处、小问题 2 处；第二轮发现阻断 2 处、应修 5 处、小问题 8 处。全部已改入本稿。
- **代码事实**：按 2026-12-09 的 `main`（`ce987a8`）核对。行号会漂移，以符号名为准。

### 动机

试点的结果可以直接合入，但第一次施工就失败了。失败的原因不是代码写错，而是仓库环境：没有 Git 身份，执行者改好的文件提交不上。接着，自动诊断没有给出结论；重试又让执行者把 9 分钟的活从头做了一遍。

普通用户在新项目上第一次运行，看到的是「施工失败」加一段英文 git 报错，很可能就此放弃。这一期只解决首跑：

- 能预先处理的，在发车时就处理掉；
- 处理不了的，失败后不丢工作，诊断能拿到证据。

### 现状核对表

| 编号 | 现象 | 代码事实 |
|---|---|---|
| F07 | 提交时报 `Author identity unknown`，里程碑判失败 | **已有一套「默认身份」做法，只是没覆盖这种情况**：<br>• Studio 给没有提交的仓库开启版本历史时，`web_server._make_first_commit` 会在解析不到 `user.name`/`user.email` 时写入仓库本地的 `VibeBaton <vibebaton@localhost>`（`_DEFAULT_GIT_IDENTITY`），已有身份不会被覆盖；<br>• `git_ops.ensure_git_ready` 在仓库没有 HEAD 时做同样的事；<br>• `_integrate_commits` 合并时用 `-c user.name=VibeBaton -c user.email=vibebaton@localhost`；<br>• `tests/test_guided_api.py` 的 `TestWorkspaceFirstCommit` 守着这个行为（「即使机器上没有 Git 身份」）。<br>漏掉的是：**已有提交、却解析不到身份**的仓库，比如试点用的克隆。每次守护进程执行运行，包括发车、恢复，以及人工或自动诊断触发的重试，都会经过 `OrchestrationEngine._execute_run_claimed`。它在第一个任务开工前调用 `ensure_git_ready`。 |
| F09 | 重试会从头重新调用执行者 | `OrchestrationEngine._execute_task` 中：<br>• `commit_worktree_changes`（`git_ops.py`）先 `git add -A` 暂存，再把不合格的路径 reset 掉，然后 `git commit`；<br>• 提交抛出的 `GitError` 被 `except GitError` 接住：任务标 FAILED，记 `git_error` 事件；<br>• `finally` 里的 `remove_worktree` 删掉工作树，改动随之丢失。<br>任务分支从 `milestone_branch` 切出，但兄弟任务可能在它运行期间把改动合进 `milestone_branch`；`commit_worktree_changes` 自己用 `_audit_base`（merge-base）作基准。 |
| F08 | 诊断报 `provider_error`：agy 读文件被拒 | 试点运行的 `.baton/runs/<run>/prompts/diagnosis_1.md` 里，执行者输出带着任务工作树的绝对路径（`…/.baton/worktrees/03ed5b/t1/docs/USER_GUIDE.md`）。这个工作树已被删掉，也不在诊断的只读检出目录里，agy 读它时被沙箱拒绝，结果没有任何输出。<br>带路径的不只执行者输出（`diagnosis._last_outputs`），`failure_facts` 里的 `last_error`、`exec_errors[].message`、`gate_receipts[].output_tail` 也会有，并且经过 `json.dumps` 转义。<br>诊断的检出起点是里程碑分支（`_start_point`），提交失败的改动不在里面。<br>我用同样的只读启动参数（`--mode plan --sandbox`）读工作目录内的文件，能读到。但「读工作目录外的路径被拒」是根因这一点，只是从提示词内容推断的，还没用 agy 复现验证。 |
| F03 | 新项目使用默认阵容，界面没有说明 | `config.find_config_path` 的顺序是：仓库内配置 → 源码检出根目录的 `baton.example.toml`（`parents[2]`）。<br>`web_server._editable_config_path` 已经会判断当前生效的配置是不是 example。<br>`_workspace_info(repo)` 返回 5 个字段，由 `tests/test_guided_api.py` 的 `WORKSPACE_INFO_FIELDS` 断言字段集合完全相等。 |
| F02 | `.baton/` 出现在 `git status` 里 | 本仓库靠自己的 `.gitignore` 挡住运行时目录，新项目没有这些规则。<br>运行时路径包括 `guided/`、`logs/`、`runs/`、`state.sqlite*`、`ui_rfcs/`、`worktrees/`、`prompts/`、`out/`、`doctor_smoke/`（`cli.py`）。<br>其中 `db_path`、`worktree_root` 可以配置（`config.py`）。 |

## Goals

1. **已有提交、没有身份的仓库也能跑**：沿用既有的默认身份做法，并告诉用户这件事已经发生（待拍板第 1 项）。
2. **提交失败不丢工作**：先存成补丁，失败详情写明补丁位置，诊断也能看到补丁内容。
3. **诊断能读到证据**：提示词里不再出现指向工作树的绝对路径；提交失败时，把补丁摘要交给诊断。
4. **新项目的阵容来源看得见**（待拍板第 2 项）。
5. **运行时文件不出现在用户的 `git status` 里**：只写本地的 `info/exclude`，不改仓库里跟踪的文件。

## Constraints

### 默认身份（推荐方案）

- **新增 `git_ops.ensure_commit_identity(repo) -> bool`**：
  - 先用 `is_git_repository` 判断，不是 Git 仓库就直接返回 False，不调用 git config、不报错。非 Git 工作区照旧由 `ensure_git_ready` 按原来的方式失败。
  - 用 `git config user.name`、`git config user.email` 判断，和 `_make_first_commit` 用的是同一个判定。读不到的那一项写入仓库本地配置，值为 `VibeBaton` / `vibebaton@localhost`。
  - 已有的值一律不覆盖。
  - 只要写入了任何一项，就返回 True。
  - 注意：这个判定读不到 `GIT_AUTHOR_*` 等环境变量。所以只靠环境变量提供身份时，仍会写入本地身份并记事件，但提交作者仍以环境变量为准（git 的优先级如此）。这一点是有意为之，测试要按此断言。
- **`_make_first_commit` 与 `ensure_git_ready`**：改为调用这个函数，行为不变，`TestWorkspaceFirstCommit` 照常通过。
- **调用点**：只有一处，在 `_execute_run_claimed` 中调用 `ensure_git_ready` 之前。
  - 发车、恢复和重试都会经过这里，所以不改 `create_run`、`web_diagnosis`、`mcp_server`。
  - 返回 True 时，向该运行记一条事件 `git_identity_defaulted`，`actor` 为 `engine`，载荷 `{"name": "VibeBaton", "email": "vibebaton@localhost"}`。
- **M1 不改发车预检，也不改三个入口的返回形状**：不新增 409，M1 不改 `cli.py`、`mcp_server.py`、`GuidedBrainstormStep.tsx`。
- **事件文本与前端**：
  - 事件 message 为英文 `Set a default commit identity (VibeBaton <vibebaton@localhost>) in this repository's local git config; change it with git config.`。
  - 前端在 `web/src/i18n/liveEvents.ts` 的 `EVENT_KIND_LABELS` 加短标签：中文「已设默认提交身份」，英文 "Default commit identity set"。
  - 在 `FALLBACK_SUMMARY_BY_KIND` 加中文长句：「已为此仓库设置默认提交身份 VibeBaton，可用 git config 改成你自己的。」

### 提交失败

- **范围**：只处理 `_execute_task` 里 `commit_worktree_changes` 那一次调用抛出的 `GitError`，其他位置的 `GitError` 照旧处理。
  - 实现方式：在这次调用外包一层 try，把异常改抛成一个私有子类 `_TaskCommitError(GitError)`。现有的 `except GitError` 仍然会接住它，再在里面按类型分出补丁分支。
- **补丁**：
  - 在 `finally` 删除工作树之前，写出 `<run_dir>/patches/<spec.id>-attempt<n>.patch`。
    - `<run_dir>` 即 `.baton/runs/<run>`；
    - `n` 是任务当前的 `attempts`，重试会累加，不归零；
    - `spec.id` 按原样，不改大小写。
  - 内容：`git diff --cached --binary <base>`，其中 `<base>` 是 `merge-base(milestone_branch, HEAD)`。
    - 只含 `commit_worktree_changes` 已经暂存的合格路径；`.baton/` 和范围外的路径已被它排除。
    - 新文件在 `add -A` 时已经暂存，所以会包含在内。
    - 如果失败发生在 `add` 之前，补丁可能缺少新文件，此时只记一条警告。
  - 不使用临时索引：`_sanitized_git_env` 会剥掉 `GIT_INDEX_FILE`。
- **事件**：
  - 保留现有的 `git_error`（`engine.py` 的人工注意逻辑和 `GuidedWorkbench.tsx` 都依赖它）。
  - 紧接着追加 `task_commit_failed`，载荷为 `{"patch": <仓库相对 POSIX 路径>, "base_sha": <base>, "files": [...], "error": <截断到 1000 字>}`。
  - 补丁写不出来时，照样记 `task_commit_failed`，但载荷是 `patch: null`，并附 `reason`（写补丁时出的错，截断到 300 字）。
  - 事件 message 为英文 `Commit failed; changes saved as patch <path>`；补丁写不出来时为 `Commit failed; changes could not be saved`。
- **失败详情**：任务的 `last_error` 在原报错后追加一行 `Changes saved as patch: <仓库相对路径>`。现有的失败横幅和任务详情都直接显示 `last_error`，不改前端组件。
- **标签**：`liveEvents.ts` 加上 `task_commit_failed` 的短标签：中文「提交失败，改动已存为补丁」，英文 "Commit failed, patch saved"。
- 任务依旧标 FAILED，工作树照常清理。

### 诊断证据

- **替换的位置**：
  - 只替换 `diagnosis._prompt_facts` 和 `_last_outputs` 的返回值，不修改 `failure_facts` 本身。`failure_facts` 会原样写进 `result.json` 和 API。
  - `_prompt_facts` 同时被 `build_diagnosis_prompt` 和 `build_chat_prompt` 使用，两者都会受益。
  - 替换在 `json.dumps` 之前进行，所以不用处理双反斜杠；另写一条测试，用转义后的形态确认没有漏网。
- **替换的对象**（`<root>` 是配置里的 `worktree_root` 用 pathlib 解析后的绝对路径，它可以位于仓库之外）：
  1. 该运行所有任务在 `tasks.worktree_path` 里记录的确切路径；
  2. `<root>/_merge_<一个目录段>/`；
  3. `<root>/<一个目录段>/<一个目录段>/`：覆盖任务目录、里程碑目录 `_ms_<m>`、`baton-lineage-*/worktree`、`baton-gates-*/worktree`。
  - 每个目录段只匹配一个目录名：`[^/\\]+`。
  - 第 1 条优先于第 2 条，第 2 条优先于第 3 条。
- **匹配规则**：
  - 盘符和路径不区分大小写；
  - 正斜杠和反斜杠都算分隔符；
  - 同时匹配 MSYS 写法（`/d/Projects/...` 对应 `D:\Projects\...`）。
- **替换结果**：替换成空串，使剩下的部分成为仓库相对路径，余下的分隔符统一成 `/`。
- **提示词开头加一句**：「只读当前工作目录内的文件。证据里的路径都相对于仓库根目录；不要去读其他位置的绝对路径。」
- **补丁摘要**：只有当前一轮失败里，该任务有 `task_commit_failed` 事件时，`failure_facts` 的 `failed_tasks[]` 中对应条目才增加 `commit_failure: {patch, files, diff_head}`，其中 `diff_head` 是补丁的前 4000 个字符。没有这个事件的条目不加这个键。
- **不改 agy 的只读启动参数。**

### 运行时排除

- **新增 `git_ops.ensure_runtime_excluded(repo, cfg) -> bool`**：
  - **exclude 文件的位置**：用 `git -C <工作区> rev-parse --git-path info/exclude` 求出，以兼容链接工作树（那里的 `.git` 是一个文件）。
    - 这条命令在主工作树里返回相对路径（从子目录调用时是 `../../.git/info/exclude`），在链接工作树里返回绝对路径。相对路径要按工作区目录解析，不能按 Python 进程的当前目录解析。
    - `info/` 目录不存在时先创建。
  - **前缀**：工作区是仓库的子目录时，模式要加上 `git rev-parse --show-prefix` 得到的前缀。
  - **模式**：
    - `<prefix>.baton/` 下的 `guided/`、`logs/`、`runs/`、`ui_rfcs/`、`prompts/`、`out/`、`doctor_smoke/`；
    - 由配置推出的 `db_path` 加 `*`；
    - 由配置推出的 `worktree_root/`。
  - **不排除**：`.baton/baton.toml` 和 `.baton/00_RFC.md`。
  - **写法**：
    - 已存在的行不重复写；
    - 新写入的行前面加一行注释 `# VibeBaton runtime (added automatically)`；
    - 任何 OSError 或 GitError 都静默返回 False，不阻断流程。
- **调用时机**：
  - Studio 启动时的初始工作区：挂在 `VibeBatonWebServer.__init__` 上，不挂在 `create_server`。`tests/test_assistant_repo_hygiene.py` 经 `create_server` 启动后，断言 `?? .baton/state.sqlite` 仍可见，这条测试必须继续通过。
  - `_switch_workspace_locked` 切换到 Git 工作区时。
  - `create_run` 时。

### 新项目阵容来源（推荐方案 A）

- **后端**：
  - `_workspace_info` 增加一个可选关键字参数 `config_path: Path | None = None`。只有传入时才输出 `config_is_default`，判定复用 `_editable_config_path` 里与 example 的比较。
  - 只有 `GET /api/workspace/info`、select、browse 三处传入这个参数，三者返回相同。
  - 其他调用方不传，返回保持不变：init-git、Studio 发车、`assistant_actions_workspace.py`、`tests/test_cli_run_lineage.py`。
- **前端**：
  - `web/src/api/client.ts` 的 `WorkspaceInfo` 加可选字段 `config_is_default`。
  - **数据怎么传到发车栏**：`GuidedWorkbench.tsx` 已经调用了 `getWorkspaceInfo()`，现在多取这个字段，经 `GuidedBrainstormStep.tsx` 透传给 `GuidedLaunchBar.tsx`，作为新增的可选 prop `configIsDefault`。
  - **发车栏显示**：`configIsDefault` 为 true 时显示一句「此项目还没有自己的配置，用的是默认阵容」，再接一个「去项目配置」链接。
    - 这句提示独立渲染，不依赖 `lineupBudget` 是否为空。
    - 链接复用现有的 `onOpenBudget` 回调，它已经接到 `openSettings('project')`；不经过 `palette/registry.ts`。
  - **文案**：中英文案放在 `messages.ts` 的 `guided.m3.launch` 下，不新增顶层分组（`i18n.test.ts` 断言了 `guided.m3` 子组的集合）。

### 既有测试的允许改动（仅限以下几类，其余断言不改）

1. `tests/test_guided_api.py` 的 `WORKSPACE_INFO_FIELDS`，以及「select/browse 与 info 返回相同」的相关断言：只加 `config_is_default`。
2. 依赖本机全局身份的测试夹具（如 `tests/assistant_fixtures.py` 只用 `-c user.name=` 临时提供身份）：可以在夹具仓库里补上本地身份，不改断言。
3. 只 patch 了 `vibebaton.engine.ensure_git_ready`、却在非 Git 临时目录上真实执行引擎的测试（如 `test_engine_poll_and_cleanup.py`、`test_allocation.py`、`test_gate_feedback.py`）：一般不需要改，因为 `ensure_commit_identity` 遇到非 Git 目录直接返回。若仍受影响，只允许再 patch `vibebaton.engine.ensure_commit_identity`。
4. `GuidedLaunchBar` 和 `GuidedBrainstormStep` 的 props 快照或渲染测试：只为新增的可选 prop 补默认值。

### 测试隔离（无身份用例的标准写法）

- 用 `mock.patch.dict(os.environ, ...)` 修改**进程级**环境：`probe_git` 和 `_run_git` 读的是 `os.environ`。
- 必须设置：
  - `GIT_CONFIG_GLOBAL=os.devnull`
  - `GIT_CONFIG_NOSYSTEM=1`
- 必须清掉：`GIT_AUTHOR_*`、`GIT_COMMITTER_*`、`EMAIL`。
- 在测试仓库里设置 `user.useConfigOnly=true`，防止 git 用主机名拼出邮箱。
- 「靠环境变量提供身份」的用例：四个 `GIT_AUTHOR_*` / `GIT_COMMITTER_*` 变量都要设。断言本地身份仍被写入，但提交作者是环境变量给的那个（见「默认身份」最后一条）。

### 沿用长期约束

- 不提交另一会话的文件，不读取、不打印任何密钥值。
- 另一会话在 `messages.ts`、`GuidedLaunchBar.tsx`、`GuidedBrainstormStep.tsx`、`palette/registry.ts`、`cli.py` 等文件上有未提交的改动。本期 M3 会改前三个文件，终审合入时按以往做法，用暂存加三方恢复处理。

## Non-Goals

- 发车时拒绝没有身份的仓库：待拍板第 1 项的备选，推荐方案不采用。
- 用补丁自动恢复、跳过执行者（待拍板第 3 项）。
- 把 pre-commit 钩子的失败反馈给执行者去自愈。
- F05（门禁命令没采用项目文档里的测试命令）、F06（验收绑定状态矛盾）、F01（切换项目的入口难找）：都是低严重度，列入后续。
- 修改 agy 的只读启动参数。

## Architecture & Deliverables

### M1 · 默认身份与运行时排除

- **`git_ops.py`**：
  - 新增 `ensure_commit_identity`、`ensure_runtime_excluded`；
  - `ensure_git_ready` 改为调用 `ensure_commit_identity`。
- **`web_server.py`**：
  - `_make_first_commit` 改为调用 `ensure_commit_identity`；
  - 在 `VibeBatonWebServer.__init__` 和 `_switch_workspace_locked` 中调用 `ensure_runtime_excluded`。
- **`engine.py`**：
  - `_execute_run_claimed` 中调用 `ensure_commit_identity`，并记录 `git_identity_defaulted`；
  - `create_run` 中调用 `ensure_runtime_excluded`。
- **`web/src/i18n/liveEvents.ts`**：加入新事件的标签。
- **测试**：
  - `tests/test_commit_identity.py`：覆盖以下情形：
    - 无身份时，执行运行会写入默认身份并记事件，任务能提交；
    - 有全局身份时不写；
    - 只有其中一项时只补缺的那项；
    - 用环境变量提供身份时：本地身份照写，提交作者取环境变量；
    - 非 Git 工作区：不调用 git config 写入，不记事件；
    - 在第一次执行与重试之间删掉本地身份，重试时会重新补上；
    - `TestWorkspaceFirstCommit` 不变。
  - `tests/test_runtime_exclude.py`：
    - 幂等，重复调用不加重复行；
    - 不覆盖已有内容；
    - 链接工作树和子目录工作区的前缀正确；
    - 配置改了 `db_path` 时模式随之变化；
    - 写入失败时返回 False；
    - 集成用例：在新仓库里先建 `.baton/baton.toml`，经 Studio 测试服务器切换工作区并发车，之后 `git status --porcelain -uall` 只列出 `.baton/baton.toml`。

### M2 · 提交失败与诊断证据

- **`engine.py`**：补丁、`task_commit_failed`、`last_error` 追加一行。
- **`diagnosis.py`**：
  - 在 `_prompt_facts` 和 `_last_outputs` 的返回值上做路径替换；
  - 提示词开头加那句说明；
  - `failed_tasks[]` 条目加 `commit_failure` 摘要（`tests/test_failure_diagnosis_web.py` 断言了键集合；没有这个事件的条目不加键，所以那些断言不受影响）。
- **`web/src/i18n/liveEvents.ts`**：加入 `task_commit_failed` 的标签。
- **测试**：
  - `tests/test_commit_failure_patch.py`：用会失败的 `commit-msg` 钩子制造提交失败；同时让兄弟任务先把改动合入 `milestone_branch`，用来验证 merge-base 选对了。断言：
    - 补丁存在，含新文件；
    - 在 `base_sha` 的临时 detached 工作树里 `git apply --check --binary` 通过；
    - `git_error` 在前、`task_commit_failed` 在后，载荷正确；
    - `last_error` 带补丁路径；
    - 工作树已经清理。
  - `tests/test_diagnosis_paths.py`：执行者输出和 `last_error` 里分别出现 Windows 正斜杠、反斜杠、MSYS 写法、大小写不同的盘符、里程碑目录、合并目录和谱系目录的路径。断言最终提示词（含 `json.dumps` 之后的形态）中不再有任何指向工作树的绝对前缀，`commit_failure` 摘要也在里面。

### M3 · 新项目阵容来源

- **后端**：`web_server.py` 中的 `_workspace_info` 及 select、browse、info 三条路径。
- **前端**：
  - `web/src/api/client.ts`；
  - `GuidedWorkbench.tsx`；
  - `GuidedBrainstormStep.tsx`（只透传 prop）；
  - `GuidedLaunchBar.tsx` 及其测试；
  - `messages.ts`。
- **测试**：
  - 配置为 example 时，`config_is_default` 为 true，仓库有自己的配置时为 false；
  - 三个接口返回相同；
  - 前端只在 true 时显示提示和链接，中英文案都有。

## Verification & Acceptance Criteria

1. **默认身份**：已有提交、没有身份的临时仓库（按「测试隔离」的写法），经过一次执行（及一次重试）之后：
   - 仓库本地配置里有 VibeBaton 身份，任务能提交成功；
   - 事件里有 `git_identity_defaulted`；
   - 已有的身份在任何情况下都不被改动；
   - `TestWorkspaceFirstCommit` 照常通过。
2. **运行时排除**：在新仓库里先创建 `.baton/baton.toml`，再切换工作区并发车。之后 `git status --porcelain -uall` 只列出 `.baton/baton.toml`，不列出任何运行时路径；重复执行，`info/exclude` 里不会出现重复的行。
3. **提交失败**：按 M2 的测试断言全部成立。
4. **诊断证据**：按 M2 的测试断言全部成立。
5. **阵容来源**：按 M3 的测试断言全部成立。
6. **人工复测（不作为门禁，由操作者在合入后做）**：
   - 在 `WorkSchedule-Pilot` 上新建一个没有身份的克隆，从 Studio 发车，应当一次跑通；运行动态里能看到「已设置默认提交身份」；
   - 用 agy 诊断一次人为造成的提交失败（例如加一个会失败的 `commit-msg` 钩子），确认能给出结论。
7. **全量门禁**：Python 全量、前端测试、类型检查与生产构建全部通过。

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 待拍板（附推荐；2026-12-09 已定，全部取推荐值 A）

1. **已有提交、但没有 Git 身份的仓库，怎么处理？**
   - **A（推荐）**：沿用既有做法，自动写入仓库本地的默认身份 `VibeBaton <vibebaton@localhost>`，不覆盖已有身份，并在运行动态里告诉用户。
     - 理由：项目已经在「初始化空仓库」时这样做，引擎合并时也一直用这个身份，所以这样做与既有行为一致；而且不需要人插手。
   - **B**：发车时拒绝，给出中文说明和带仓库路径的命令（`git -C "<repo>" config user.name …`）。
     - 选 B 时：「默认身份」整节改成发车预检，在三个发车入口（`baton run`、MCP `baton_start`、Studio 发车）检查，重试时在 `_execute_run_claimed` 检查并转为等人处理，检查放在路径校验之后、提供方就绪检查之前，并放在 Studio「仓库没有提交」检查之后（避免打破 `test_run_start_refuses_a_repo_without_commits`）；
     - 前端要改 `GuidedBrainstormStep.tsx`，显示专门的文案，并把 `GuidedBrainstormStep.test.ts` 列入允许改动；
     - MCP 的返回形状沿用 `role_provider_not_ready`。
2. **新项目没有配置时，阵容怎么定？**
   - **A（推荐）**：照旧用默认阵容，但在发车栏明确说明，并给出去「项目配置」的链接。
   - **B**：加一份用户级的默认配置（与凭据放在同一目录），排在 example 之前。这会改变配置的查找顺序，影响所有入口。
   - **C**：在 A 的基础上，加一个「从另一个项目复制角色与模型」的按钮。
   - 立项前必须定下来，选了 B 或 C 要重写 M3。
3. **提交失败后，补丁要不要自动复用？**
   - **A（推荐）**：本期只保存补丁、写进失败详情、交给诊断；重试照旧从头执行。
     - 理由：默认身份已经消除了试点实际遇到的原因；其他原因（钩子、签名、锁文件）还没有实际样本。
   - **B**：重试时，如果有补丁、而且 `base_sha` 仍是 `milestone_branch` 的祖先，就直接应用补丁，跳过执行者。要改任务主循环，风险更高。
