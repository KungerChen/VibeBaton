# VibeBaton Studio Workbench, Phase 27: 任务工作树通用预置与外部真实项目试点

- **状态**：已归档完成（2026-12-12，代码与试点已合入 `main` `ea08eca`；试点报告见 [docs/PILOT_AI_BOT.md](PILOT_AI_BOT.md)）。Phase 26 的 RFC 已归档为 [docs/RFC_STUDIO_WORKBENCH_P26.md](RFC_STUDIO_WORKBENCH_P26.md)。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 5 节。
- **代码事实**：按 `main`（`56f46f7`）核对。实现与审查以符号名为准。
- **施工方式**：不自举。宿主（Fable 5.2 High）定计划并终审；核心实现交 Opus 5.5 XHigh，批量工作与测试交 Opus 5.5 Medium，代码审查交 Fable 5.2 Medium。见 `docs/UPCOMING_PHASES_PLAN.md` 8.2。

## 动机

目前 [git_ops.py](../src/vibebaton/git_ops.py) 的任务工作树与门禁检出目录只硬编码处理 `web/node_modules`（`_attach_shared_node_modules` 与 `_detach_shared_node_modules`）。面对外部真实项目（Monorepo 多包 `node_modules`、Python `.venv`、Rust `target`、以及未提交进 Git 的 `.env.test` 等测试配置文件），每次新建任务工作树会缺少依赖或本地环境配置，直接卡在验证门禁上；同时若共享 `.venv` 以可编辑方式指向主仓库源码，门禁可能测到主仓库旧代码而不是工作树内的新改动。

## Goals

1. **通用 `[worktree]` 预置配置**：通过 `baton.toml` 的 `[worktree]` 节配置 `shared_dirs`（任意依赖目录联接）与 `copy_files`（测试环境配置按字节预置复制），取代写死的 `web/node_modules` 特例，并向下兼容未显式配置 `[worktree]` 的现有项目。
2. **保护主仓库与 Git 提交干净度**：卸载任何工作树前统一先安全解绑全部已挂载联接再删除工作树；未修改的 `copy_files` 副本不触发变更审计、白名单越界或「工作树有未提交改动」拦截；预置副本若被任务意外改动则作为越界写入处理并记事件，防止本地测试配置或密钥混入分支。
3. **确保门禁测到工作树源码**：[gates.py](../src/vibebaton/gates.py) 将工作树源码目录（`src/` 与根目录）置于导入搜索路径首位；就绪探测识别 `.venv` 指向主仓库的可编辑安装并明确提醒。
4. **Studio 自动探测与一键写入**：工作区就绪检查自动扫描仓库常见依赖目录（如 `node_modules`、`*/node_modules`、`.venv`、`venv`）并在界面中支持一键保存至本地 `.baton/baton.toml`。

## Constraints

本期所有配置、挂载、复制、守卫、探测与界面入口均遵守以下硬约束与边界条件，禁止在工作树中执行 `npm install`、`pip install` 等会经由共享联接回写主仓库依赖目录的操作。

### 1. `[worktree]` 配置契约（[config.py](../src/vibebaton/config.py)）

- 新增 `@dataclass WorktreeSettings`，挂在 `BatonConfig.worktree`（默认值：`shared_dirs: list[str] = field(default_factory=list)`、`copy_files: list[str] = field(default_factory=list)`、`explicit: bool = False`）。
- 未配置 `[worktree]` 节时，`explicit = False`，保留兼容行为：若主仓库存在 `web/node_modules` 目录则自动视为共享目录；显式写出 `[worktree]` 即使为空表，也严格按配置列表执行。
- 解析 `shared_dirs` 与 `copy_files` 时规范化为POSIX相对路径；严禁空字符串、绝对路径、含 `..` 的路径、`.git` 或 `.baton` 下路径及互为父子包含的重叠 `shared_dirs` 条目，违反时抛出既有配置校验异常。
- 当 [baton.example.toml](../baton.example.toml) 与 [web_server.py](../src/vibebaton/web_server.py) 的配置持久化辅助写出 `.baton/baton.toml` 时，保留既有注释与其余配置段不丢失。

### 2. 工作树预置挂载、元数据记录与安全卸载（[git_ops.py](../src/vibebaton/git_ops.py)）

- 引入 `WorktreePresetSpec` 与通用辅助 `apply_worktree_presets(repo, worktree_dir, presets)` / `detach_worktree_presets(worktree_dir)`：
  - **路径与链接安全**：只允许位于已解析主仓库根目录之内且目标自身不是符号链接/重解析点逃逸的路径。
  - **挂载 `shared_dirs`**：主仓库对应目录存在且工作树对应位置尚未存在任何文件、目录或链接时，创建 Windows Directory Junction（`CreateJunction`）或 POSIX symlink；父目录自动按需创建（同时禁止穿越或跟随父路径上的符号链接）。
  - **复制 `copy_files`**：主仓库对应普通文件存在（非符号链接逃逸、单链接常规文件）且工作树对应目标尚不存在时，按字节复制到工作树并计算 SHA-256 摘要。
  - **元数据存储**：将本次预置实际挂载的 `shared_dirs` 列表及每个 `copy_files` 副本的相对路径与原始 SHA-256 写入该工作树独立 Git 元数据文件（`rev-parse --git-path vibebaton_presets.json`），不向工作树目录写入任何额外未跟踪文件。
- 所有创建与卸载入口（`create_worktree`、`create_takeover_worktree`、`remove_worktree` 及 [web_server.py](../src/vibebaton/web_server.py) 的后台终审门禁临时检出）统一调用上述通用辅助，替代原先写死的 `_attach_shared_node_modules` / `_detach_shared_node_modules`（保留原私有函数名作为薄封装或委托，确保既有单测直接兼容）。
- `remove_worktree` 清理前读取工作树预置元数据与已挂联接，即使 `cfg` 已被热重载改动，仍按写入工作树时登记的全部 `shared_dirs` 先逐个解绑（Windows 只 `os.rmdir` 重解析点，POSIX 只 `unlink`），确认无误后再删工作树目录；删失败需回滚恢复预置且绝不能删除主仓库源目录内任何文件。

### 3. 变更检测、白名单守卫与任务提示词约束（[git_ops.py](../src/vibebaton/git_ops.py)、[engine.py](../src/vibebaton/engine.py)）

- `list_changed_files`、`list_uncommitted_files`、`check_path_whitelist`、`commit_worktree_changes` 与 `remove_worktree(..., discard_untracked_artifacts=True)` 读取当前工作树预置元数据：
  - 对元数据登记的未改写 `copy_files` 副本（目标文件存在且字节 SHA-256 仍与复制时完全一致）与未逃逸的已登记 `shared_dirs` 联接：自动视为预置环境状态，不计入 `list_changed_files` / `list_uncommitted_files` / `commit_worktree_changes` / `WORKTREE_DIRTY`，并在非强删前清理。
  - 若任务或人工修改了某个预置 `copy_files` 副本的内容（SHA-256 变化）或改写指向越界：视为越界/真实变更处理，**不提交**进任务提交，并记录 `preset_file_modified_reverted` 事件（或由白名单守卫回退还原初始预置状态）。
- [engine.py](../src/vibebaton/engine.py) `_build_task_prompt` 当检测到工作树存在预置的 `shared_dirs` 时，附加一条明确约束提示：禁止在任务工作树内运行依赖安装或升级命令（如 `npm install`、`pip install`、`poetry update`），以免改动主仓库共享依赖。

### 4. 门禁导入优先级与可编辑安装提醒（[gates.py](../src/vibebaton/gates.py)）

- [gates.py](../src/vibebaton/gates.py) `_run_gate_command` 设置子进程环境变量 `PYTHONPATH` 时，按优先级顺序前置 `workdir / "src"`（若为目录）与 `workdir`（避免重复加入），确保无论是 `src/` 布局还是平铺布局，门禁优先加载当前工作树里的源码而非主仓库 `.venv` 里的可编辑安装。
- 新增纯读取检测函数，检查仓库常见虚拟环境目录（`.venv`、`venv`）的 `site-packages` 中是否存在指向主仓库路径的 `.pth` / `direct_url.json`（`editable=true`）引用，供接口与 UI 展示温和告警。

### 5. 工作区预置探测接口与 Studio 界面

- 新增只读与保存接口（接入 `web_server.py` `ROUTES` 与 [client.ts](../web/src/api/client.ts)）：
  - `GET /api/workspace/worktree-presets`：返回当前生效配置（`shared_dirs`、`copy_files`、`explicit`）、自动识别出的候选依赖目录列表（深度上限与忽略 `.git`/`.baton`）、`copy_files` 中缺失/存在状态以及 `.venv` 可编辑安装告警。
  - `PUT /api/workspace/worktree-presets`：校验并原子写入主仓库 `.baton/baton.toml` 的 `[worktree]` 节，保持其他段落与注释完整。
- Studio 设置页与向导就绪区：在项目默认/工作区准备处展示自动探测到的共享依赖目录与 `copy_files` 列表，提供「应用推荐预置」与编辑保存操作；存在 `copy_files` 时用清晰提示提醒只放本地测试用途配置，因为模型工作器对工作树拥有读权限。

### 6. 必须保证与只需接受

**必须保证（Concurrency & Boundaries — 违反任一条为阻断项）**：

1. 未配置 `[worktree]` 的现有仓库行为完全兼容（自动挂载/解绑 `web/node_modules`），所有既有测试不改断言直接通过。
2. 任何卸载、清理、回滚或并发任务工作树操作中，绝不递归删除或写坏主仓库的共享依赖源目录；多个任务工作树同时挂载/解绑同一共享目录时通过既有操作锁或独立工作树 Git 元数据保证并发安全、互不踩踏。
3. 未改动的 `copy_files` 副本永远不会污染 `git status` 审计结果或被 `commit_worktree_changes` 提交进仓库分支；配置路径越界（`..`、绝对路径、`.git`、符号链接逃逸）必须在校验阶段与挂载前被双重拒绝。
4. `PYTHONPATH` 在工作树 `src/` 与工作树根目录存在可编辑安装竞争时，实际门禁进程导入的一定是工作树版本而不是主仓库源码，并有集成回归测试实证验证。
5. `src/vibebaton/` 新增与修改代码保持纯 Python 标准库实现（通过 `test_stdlib_only.py`）。

**只需接受（不算缺陷）**：

1. Windows Junction 与 POSIX symlink 物理上无法对任务进程做到只读挂载；防止工作树内安装依赖误改主仓库依赖由任务提示词明确约束，不做文件系统级写隔离。
2. `copy_files` 会把对应测试环境文件复制到工作树中，供执行模型与测试门禁读取；正式生产密钥不得放入 `copy_files`。
3. 外部真实仓库端到端试点属于合入后的人工验收活动（由宿主会话纯走 Studio 界面实操），不作为机审里程碑写入本 RFC 门禁。

## Milestones

### M1: 通用 `[worktree]` 配置、工作树预置守卫与源码导入优先级（后端核心）

- **范围**：修改 `src/vibebaton/config.py`、`src/vibebaton/git_ops.py`、`src/vibebaton/gates.py`、`src/vibebaton/engine.py`（`_build_task_prompt`、`create_worktree`/`remove_worktree` 调用传参）；新增 `tests/test_worktree_presets.py` 并补充既有测试（只新增用例）。
- **交付**：`WorktreeSettings` 解析与严格校验；通用 `shared_dirs` 挂载/安全解绑与 `copy_files` 复制及 SHA-256 校验；基于工作树 Git 元数据的变更/白名单守卫与越界修改处理；`_run_gate_command` 源码导入优先级与 `.venv` 可编辑安装检测；提示词依赖安装禁令。
- **验证**：
  - `python -m unittest tests.test_worktree_presets tests.test_gates tests.test_wave1_engine_git_db tests.test_stdlib_only`

### M2: 工作区探测接口与 Studio 界面设置（前后端联调）

- **范围**：修改 `src/vibebaton/web_server.py`（`/api/workspace/worktree-presets` 路由与配置读写、`run_final_gate` 接入通用预置）、`docs/guided2/session_contract.md`、`web/src/api/client.ts`、`web/src/components/settings/` 与 `web/src/components/guided/` 相关组件及 `web/src/i18n/messages.ts` 与测试。
- **交付**：工作区常见依赖目录自动识别；`GET/PUT /api/workspace/worktree-presets` 接口；Studio 工作区就绪面板与项目设置中 `[worktree]` 推荐填入、编辑保存与安全提醒。
- **验证**：
  - `python -m unittest tests.test_web_server tests.test_guided_api tests.test_worktree_presets`
  - `npm --prefix web test`、`npm --prefix web run typecheck`

## Verification & Acceptance Criteria

1. **配置校验**：合法相对路径列表正常解析；空路径、绝对路径、`..` 逃逸、`.git`/`.baton` 内路径及互为包含的重叠 `shared_dirs` 均抛出明确配置错误；未配 `[worktree]` 时与旧版自动挂载 `web/node_modules` 行为一致。
2. **挂载、清理与主仓库安全**：配置多个 `shared_dirs`（含多级路径如 `packages/app/node_modules`、`.venv`）创建与移除工作树后，工作树内可访问目标目录且主仓库源目录文件数量与内容完全无损；删去配置后再删旧工作树仍能按记录彻底解绑。
3. **`copy_files` 净度与篡改保护**：预置复制 `.env.test` 后，`list_changed_files`、`list_uncommitted_files`、`check_path_whitelist` 与 `commit_worktree_changes` 均不会将其报告或提交；模型改动 `.env.test` 内容时会被拦下并触发还原与事件记录。
4. **可编辑 `.venv` 源码隔离**：在单测构造「主仓库含 `.venv/Lib/site-packages/demo.pth` 指向主仓库源码、工作树修改了源码返回值」的场景，运行 `run_gate_command` 断言门禁实际执行的是工作树修改后的版本。
5. **全量门禁**（干净工作树内全部通过）：

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已确认的设计决策

1. **`.env.test` 等副本被任务改写后的处置**：视为越界改动，自动还原初始预置字节并记录 `preset_file_modified_reverted` 事件，绝不提交进分支（2026-12-12 用户确认）。
2. **外部试点目标仓库**：Phase 27 合入 `main` 后，人工验收试点正式选定 **`AI_BOT`**（2026-12-12 用户确认）。
