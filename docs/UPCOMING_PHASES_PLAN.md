# VibeBaton 后续各期总体计划（跨模型交接方案）

- **基线状态**：2026-12-11，Phase 22「任务分工」（按领域 × 级别分配执行与逐任务审核模型）已合入 `main`；Phase 23「失败面板人工接手交还与换模型重试」正在自举执行。
- **用途**：供后续接手的模型据此起草各期 `.baton/00_RFC.md` 并推进实现。各期按依赖顺序排列，每期均可独立验收发版。每期 RFC 草稿先交用户确认再立项；只有用户明确授权离开期间自动推进时，才可按推荐值直接立项。
- **修订记录**：2026-12-11 做过一次可行性复核，对照 `main`（`8774a43`）的代码和 `.baton/state.sqlite` 逐项核对后修订。改动有四类，原有的机制设计全部保留：
  1. 调整期次顺序：签收页 Diff 回到 Phase 24，与 Phase 23 RFC 决策 5 的记录一致；节点改模型顺延为 Phase 25。
  2. 里程碑双审从节点改模型一期里拆出并暂缓，原因见 3.3。
  3. 更正与代码不符的事实（模型解析优先级、配额表名、已有的冷却续跑、Claude 与 agy 的输出格式、非回环绑定的现状）。
  4. 每期新增「可行性复核与立项前须处理」小节，列出立项前必须解决或写进 RFC 的事项。
- **施工方式变更**：2026-12-11 用户决定 Phase 23 结束后不再自举，由宿主会话直接接手后续各期，并规定了四档模型分工。做法见 8.2，决策记录见 1.3。

## 1. 演进主线与期次总览

VibeBaton 的核心目标是：**开发者提交一份 RFC，多模型通宵自动完成规划、实现、机械门禁与交叉评审，第二天直接拿到可合入 `main` 的代码与完整验证证据。**

围绕这一闭环，后续工作按以下六个期次推进：

| 期次 | 主题 | 解决的核心问题 | 建议里程碑数 |
| --- | --- | --- | --- |
| **Phase 24**（已完成，2026-12-11 合入 `b9b318e`，见 LOG `20261211-143306-p24-merged`） | 签收页按任务看 Diff、逐行批注与确定性文件排序 | 在终审签收页直接审阅代码改动、按风险信号排优先级，并把逐行批注自动转成下一轮修订指令 | 3（M1–M3） |
| **Phase 25**（已完成，2026-12-11 合入，见 LOG `20261211-215413-p25-merged`） | 未运行节点单点改模型与规划后暂停调图 | 补齐节点级模型自定义，打通「分工表 → 单节点微调 → 失败换模型重试」全链路 | 3（M1–M3） |
| **Phase 26**（已完成，2026-12-12 合入 `08ed7a3`，见 LOG `20261212-p26-merged`） | 运行中模型调用实时输出流与收件箱阻塞计数 | 消除长耗时任务的黑盒等待感，并用 DAG 依赖关系直观量化每个挂起决策卡住了多少下游任务 | 2（M1–M2） |
| **Phase 27**（已完成，2026-12-12 合入 `ea08eca`，见 LOG `20261212-p27-worktree-presets` / `20261212-p27-pilot-ai-bot`） | 任务工作树通用预置与外部真实项目试点 | 支持任意项目的共享依赖目录联接与环境文件预置，并在外部真实仓库跑通端到端闭环 | 1–2，试点作为合入后的人工验收 |
| **Phase 28**（已完成，2026-12-12 合入 `0bc8fdf`，见 LOG `20261212-p28-quota-reset`） | 配额可见性与撞限额停到重置时间 | 解析各家 CLI 限额重置时刻，在界面展示恢复时间并在无备用模型时精准休眠到点自动续跑 | 2（M1–M2），立项以样本调查结论为前提 |
| **Phase 29**（已完成，2026-12-12 合入 `main`，见 LOG `20261212-p29-remote-mobile`） | 外网访问认证与手机端最小闭环 | 为非本机访问提供安全认证底座，并在手机窄屏上完成进度查看、决策放行、换模型重试与终审签收 | 3（M1–M3） |
| **暂缓** | 里程碑双审席位（设计保留在 3.2 第 3 条） | 用异构双模型联合评审里程碑 | 看「评审意见分级」合入后一到两期的退回数据再定 |

### 1.1 前置事项（不占期次编号）

1. **Phase 23 收尾**（已完成，2026-12-11 11:36 合入 `bc6d89c`）：终审合入、推送、写 LOG、重新 `promote-seed`。
2. **合入「评审意见分级」分支**（已完成，2026-12-11 合并提交 `bd4038a`，见 LOG `20261211-121023-review-tiers-merged`）`claude/nervous-hawking-d3174a`（提交 `d455392`、`9213ae5`）：评审把每条意见标为阻断、已知限制或建议，只有阻断项触发返工。该分支基于 Phase 22 合入前的 `main`，改了 `engine.py`、`schemas.py`、`prompts/l1_milestone_reviewer.md`、`report.py`、`rfc_checker.py` 等 11 个文件，合入时要变基、处理与 Phase 22 和 Phase 23 的冲突并跑全量回归。本项目不再自举之后，退回次数的数据不会再从自己的开发里来，要靠外部试点（Phase 27）和用户实际使用时的运行记录来观察。
3. **配额样本调查**（Phase 28 的立项前提，可与任一期并行）：做法见 6.3。
4. **同步项目入口文档**（`AGENTS.md` 已随 Phase 24 立项更新；README 仍待用户确认）：`AGENTS.md` 的验证一节还写着自举运行的门禁约定，接手后改成 8.2 的施工方式；README 里涉及开发方式的说明等用户确认后再改。

5. **小修：Anthropic 接口的思考强度不生效**（已完成，见 LOG `20261212-small-fixes-stream-json-and-anthropic-effort`；2026-12-11 发现）。已按第一种修法落地：当目标主机为 `api.anthropic.com` 时，经 `anthropic_messages.py` 走原生 Messages 接口（`POST /v1/messages`）并用 `output_config: {"effort": ...}` 发送思考强度（同时支持 `x-api-key`、OAuth `sk-ant-oat*` `Bearer`、`anthropic-workspace-id`、`tool_use`/`tool_result` 与流式 SSE，并在 `assistant_probe.py` 识别 `output_config` 拒绝回退）；其余提供方保持 OpenAI 兼容层 `/chat/completions`。
6. **小修：全量门禁提速**（2026-12-11 已做并提交 `7ffb938`，见 LOG `20261211-103532-gate-speedup`）。实测根因不是下面说的测试互相争抢，而是每次启动进程都要排队等 Windows Defender 扫描；最终做的是 `git` 调用少起一个 `conhost.exe`、并行脚本失败立即重跑并可提前结束，加上用户给 `git.exe` 加的 Defender 排除项，全量从 36 到 38 分钟降到约 9 分钟。遗留两项：终审合入路径上重复的 `rev-parse` 可以合并（占那类测试进程启动的一半）；`tests/test_scene_mode_engine.py` 在读到本机 `.baton/baton.toml` 时会失控占用内存，原因未查明。以下是当初的记录。`AGENTS.md` 写全量回归约 4 分钟，Phase 23 运行里实测是 36 到 38 分钟（2,133 秒、2,257 秒）。日志显示：215 个模块按 14 路并行，10 个模块各超过 10 分钟，最慢的 `test_handoff_and_retry_model_engine.py` 并行时 1,756 秒，单独跑只要两三分钟；另有 8 个模块并行时失败、单独重跑全过。原因是重型集成测试（建 Git 仓库、开子进程）互相争抢。要做的事：实测不同并行度下的总时长；给重型模块单独限流；拆分最慢的文件；失败的模块改为立即单独复核，确认是真失败就提前结束并报告已知的失败清单。
7. **小修：让 Claude 与 AGY 的默认输出改成流式之前要先处理的三件事**（已完成，见 LOG `20261212-small-fixes-stream-json-and-anthropic-effort`；2026-12-11 发现）。已处理全部三项前置条件：(a) `cli_runner` 在非零退出匹配 `rate_limit_regex` 前过滤正常的流式事件（含 Claude `"allowed"` `rate_limit_event` 与工具结果回显），只保留报错事件、非 JSON 行与 `stderr`；(b) `_TailBuffer` 在内存中保留最后 16 MiB 输出并在截断头部时对齐 UTF-8 边界，长任务流式输出不再丢失末尾 `result` 与 `usage`；(c) 新增 `CLIResult.failure_excerpt()` 从 `stderr` 或结构化输出末尾提取真实报错，替换引擎与诊断/助手/头脑风暴中的 `stdout[:N]` 切片。随后已将 `baton.example.toml` 与 `presets/cli_registry.json` 中 Claude（含 `--verbose`）与 AGY 的默认 `--output-format` 切换为 `stream-json`，并同步更新 `tests/test_cli_usage_billing.py`。
8. **待用户确认：本机直接调用 Codex 被拒绝**（2026-12-11 22:00 前后）。从命令行执行 `codex exec --json` 时，`gpt-6.3-astra`、`gpt-6.2-sol`、`gpt-6.2-astra` 都返回 `model_not_in_accessible_catalog`（「用 ChatGPT 账号使用 Codex 时不支持这个模型」）。原因未查明，可能只是调用环境不同；如果是账号可用模型有变化，用 `codex_sub` 的运行会受影响。

### 1.2 排期依据

近三期自举运行的主要损耗是里程碑评审不收敛，不是功能缺口。状态库里 `milestone_rejected` 事件的次数：Phase 21（运行 `…bf346e`）9 次，Phase 22（`…7c5fbf`）8 次，Phase 23（`…822ee3`）截至 2026-12-11 07:49 为 6 次。三期都在里程碑上熔断，靠人工接手才过。排期因此遵循三条：

- 已经写好、直接针对这个问题的「评审意见分级」先合入。
- 几乎不碰引擎调度的 Phase 24（只读接口加前端）排在最前。
- 会改 `_execute_task` 和 `_run_milestone_gate_and_review` 的 Phase 25 排在其后；会提高退回概率的双审暂缓。

用户随后在 2026-12-11 决定：Phase 23 结束后本项目不再自举，由宿主会话直接施工（见 8.2）。期次顺序不因此改变，但评审收敛的效果要到外部试点时才看得到。

### 1.3 决策记录

用户在 2026-12-11 把「方案最终拍板」交给宿主会话（Fable 5.2 High）。下面四项原为待用户确认，现由宿主定下，用户可以随时改：

1. **期次顺序**：按本文件的顺序执行，签收页 Diff 为 Phase 24。
2. **Phase 25 的主题**：「节点改模型、规划后暂停调图」在 `LOG-INDEX.md`、`docs/ROADMAP.md`、`docs/NEXT_STEPS_ANALYSIS.md` 里没有用户确认过的记录。先留在排期里，轮到它立项时再向用户确认一次是否要做。2026-12-11 19:15 轮到它时，用户正要求按计划继续自动推进，宿主据此直接立项；用户随时可以叫停或改主题。
3. **双审**：暂缓。等评审意见分级在外部试点里跑出数据，再从 3.3 第 2 条的三种规则里选，或者不做。
4. **手机端批准终审合入**：默认关闭，要在桌面端设置里单独打开（7.3 第 3 条）。Phase 29 立项时写进 RFC。

---

## 2. Phase 24：签收页按任务看 Diff、逐行批注与确定性文件排序

### 2.1 目标与核心想法

终审签收页（Act 3 Sign-off）目前只有交付摘要与门禁证据矩阵，用户在批准合入 `main` 或发起修订轮前看不到代码改动本身。本期在签收页直接提供**按任务分组与按全量变更切换的结构化 Diff 审阅器**，用纯确定性工程信号把最需要人把关的文件排到最前，并支持在任意代码行旁写批注，一键汇总成带精确 `文件路径:行号` 的修订说明发给修订轮。

### 2.2 核心机制设计

1. **结构化 Diff 解析与任务归属映射（`src/vibebaton/signoff_diff.py`）**
   - 基于运行基准提交与结果提交（`start_sha..result_sha`）计算完整文件变更集，同时结合状态库中各任务的合并提交 / `task_changes` 记录，为每个变更文件标注归属任务列表（如 `["M1-T2", "M1 (修复轮 #1)"]`）。
   - **纯确定性文件排序规则**（只用状态库和 Git 历史里已有的事实，零模型调用、零等待；哪些事实取自 Git 见 2.3）：
     1. **第一优先级（评审曾点名）**：在里程碑评审或逐任务微审的 `blocking_issues` / `nitpicks` 中被点名过的文件；
     2. **第二优先级（经历过返修）**：在里程碑修复轮（`milestone_fix_applied`）或任务自愈重试（`attempt > 1`）中被修改过的文件；
     3. **第三优先级（核心业务代码）**：`tier == "critical"` 核心任务新增或修改的生产代码（排除测试与文档）；
     4. **第四优先级（普通代码与测试）**：`tier == "routine"` 任务的生产代码及所有新增/修改的测试文件；
     5. **第五优先级（文档与生成物）**：`docs/`、`*.md`、锁文件与静态资源（排在末尾）。
   - **大变更集性能保护**：`GET /api/runs/{id}/diff` 首屏返回全部文件的元数据、排序原因徽章、增删行数及普通体量文件的 hunk；单个文件 diff 超过 800 行时首屏返回折叠摘要，点开时通过 `GET /api/runs/{id}/diff?file=<path>` 按需加载完整 hunk。

2. **逐行批注与一键生成修订指令（`SignoffDiffViewer.tsx`）**
   - 签收页新增「代码变更（Diff）」主审阅区，支持在 **「按风险优先级查看全部文件」** 与 **「按里程碑 / 任务分组查看」** 两种视图间切换，每个文件头展示排序原因标签（如 `评审点名`、`第 2 轮修复改动`、`核心任务 M1-T3`）。
   - 点击任意代码行号（或拖选连续多行）展开行内批注输入框，支持添加、编辑、删除单条批注；所有草稿按 `run_id` 实时持久化在浏览器本地存储，刷新或切换页面不丢失。
   - 签收操作栏实时显示 `已添加 N 条代码批注`。当用户点击「要求修改并启动修订轮」时，前端将全部逐行批注自动编译为结构化修订规范（包含精确文件路径、新旧行号区间、3 行上下文 diff 引用及用户批注原话），与顶层总体修改意见合并后提交给修订运行接口，使修订轮的规划器与执行者直接定位到具体代码行。

### 2.3 可行性复核与立项前须处理

结论：可行，是六期里风险最低的一期。后端加一个只读接口，另要补一段把批注带到修订运行的链路（第 3 条），不碰引擎调度；工作量主要在前端。第 2 到第 6 条来自 2026-12-11 对签收页与修订链路的只读调研。

1. **适用范围限定为谱系运行**（`start_sha` 非空）。状态库 26 次运行里有 19 次没有 `start_sha`，对它们 `GET /api/runs/{id}/diff` 要返回明确的「此运行不支持」，不能返回空结果。`result_sha` 在运行进入 `READY_FOR_FINAL_GATE` 时由 `StateStore.mark_run_ready` 写入（取集成分支头），签收时已经可用。
2. **修复轮改过哪些文件要从里程碑分支取**。`milestone_fix_applied` 事件的载荷只有 `{"round": N}`，没有文件清单。引擎的合入全部是 squash（`git_ops.merge_branch_into`），运行分支上每个里程碑只有一条 `milestone(Mx): …` 提交；`feat(<任务>)` 和 `fix(Mx): remediation (round N)` 只留在 `milestone/<短ID>-<mx>` 分支上。取修复轮文件要读里程碑分支，并处理三种情况：分支已被清理、轮次编号在重试后重复、分支上混有人工提交。任务归属直接用 `task_changes` 事件的 `changed_files`，`evidence.derive_evidence` 已有现成的 `file_tasks` 映射。
3. **批注到不了修订说明的原文，链路要补**。签收页点「要求修改」不直接调用 `request-changes`：它先走 `stopAndReplan`，把文字存进会话并回到蓝图页，由模型改写蓝图，用户重新发车时才调用 `requestChanges`，此时 `note` 是「修改意见 + Revised blueprint + 整份 RFC」（`GuidedWorkbench.tsx` 的 `stopAndReplan` 与 `startReplannedRevision`）。RFC 要定清楚批注怎么原样带到修订运行，例如把批注作为结构化字段随会话保存，发车时原文附在 `note` 末尾，不经模型改写。`request-changes` 对 `note` 只校验非空，没有长度上限，批注总量的上限要在 RFC 里自己定。
4. **「评审曾点名」只能取阻断项**。`ReviewVerdict.nitpicks` 是纯字符串，没有文件字段；`milestone_rejected` 和 `task_review_rejected` 事件没有载荷；`milestones.review_json` 与 `tasks.last_review_json` 只保留最后一次评审。历史上被点名的文件要读每轮评审的原始输出（运行目录 `out/` 下的 `milestone_<M>_review_r<N>.json`、`<T>_review_<attempt>.json`）里 `blocking_issues[].file`。2.2 排序规则第一级里的 `nitpicks` 因此不可用。
5. **差异范围按谱系定**。修订运行的 `start_sha` 等于父运行的 `result_sha`，所以 `start_sha..result_sha` 只是本轮增量。RFC 要写明签收页默认看本轮增量还是整条谱系的改动。`git_ops.get_diff_against` 用三点语法且会截断，不能直接复用。
6. **已知会撞上的约束测试**：新增行与删除行的着色不能用 `--status-passed*`；签收页待终审状态只能有一个主按钮；中文文案每条都要含汉字；新增页面落点要同时改 `LANDING_IDS` 的测试、`studio_locations.py` 及其生成物；不要往 `guided.m3` 加顶层分组，文案挂在 `guided.signOff` 下。
7. **前端没有现成的 Diff 组件**，`SignoffDiffViewer` 要从头写，M2 是本期最大的一块。
8. `tasks.tier` 的取值确为 `critical` 和 `routine`，排序规则第三、第四级可以直接使用。

### 2.4 建议里程碑拆分

- **M1**：`signoff_diff.py`（unified diff 解析、任务与修复轮归属映射、五级确定性排序、大文件分页）与 `GET /api/runs/{id}/diff` 只读接口。
- **M2**：签收页 `SignoffDiffViewer`（双视图切换、风险原因标签、折叠展开、行内与多行批注交互及本地草稿持久化）。
- **M3**：批注编译为结构化修订 Markdown、接入签收页「要求修改」发车链路与双语完整回归。

---

## 3. Phase 25：未运行节点单点改模型与规划后暂停调图（里程碑双审席位暂缓）

### 3.1 目标与核心想法

Phase 22 解决了按领域（后端/前端/文案 × 核心/批量）批量分配模型，Phase 23 解决了节点失败后换模型重试，中间还缺一块关键拼图：**在节点尚未开跑（`PENDING`）时，允许用户随时在画布上点选任意单个任务或里程碑节点指定模型，并支持为里程碑配置双模型联合评审。**

同时，由于具体任务节点在 `tactical_planner` 规划完成后才生成，若默认直接进入 `M1-T1`，用户来不及在第一个任务开跑前调整它的模型。因此在发车时提供一个可选开关「规划完成后暂停确认节点」，让规划器画出整张接力图后先停在画布上供用户微调，确认后再正式开跑。

### 3.2 核心机制设计

1. **只追加的节点模型覆盖事件（`node_model_updated`）**
   - 直接复用 `events` 表做事件覆盖（overlay），不改表结构，且前序里程碑正在跑时修改后续 `PENDING` 节点**无需暂停或重启守护进程**，引擎在启动每个节点前实时读取最新覆盖：
     - **任务节点载荷**：
       ```json
       {
         "node_kind": "task",
         "target_id": "M3-T1",
         "execute_model": "claude_sub:claude-opus-5-5@high",
         "review_model": "claude_sub:claude-fable-5-2@high"
       }
       ```
       其中 `execute_model` / `review_model` 传 `null` 表示恢复沿用任务分工或运行阵容；`review_model` 传 `"off"` 表示显式关闭该任务的逐任务微审。
     - **里程碑节点载荷**：
       ```json
       {
         "node_kind": "milestone",
         "target_id": "M2",
         "reviewer_models": [
           "codex_sub:gpt-6.2-astra@xhigh",
           "claude_sub:claude-fable-5-2@high"
         ],
         "fix_model": "codex_sub:gpt-6.2-sol@high+fast"
       }
       ```
   - **模型解析优先级（由高到低）**。第 3 到第 7 级是 `main` 上 `_execute_task` 与 `_resolve_task_worker_model` 的现状，本期只在它们之上插入第 2 级，不改它们之间的先后：
     1. 失败后的单次 `retry_model`（Phase 23，仅作用于当前失败重试轮）
     2. 单节点手动覆盖 `node_model_updated`
     3. 任务分工表 `scene_mode`（Phase 22；开启且目标提供方已配置时生效，会压过下面各级）
     4. 本次运行阵容对该角色的覆盖 `runs.model_overrides_json`
     5. 任务重试用尽后的自动升档目标（仅在没有分工表、钉选和阵容覆盖时出现）
     6. 计划内钉选模型 `TaskSpec.pinned + assigned_model`
     7. 项目 `baton.toml` 默认角色路由与预算档分配（`resolve_task_allocation`）

2. **规划后暂停调图门禁（`plan_signoff`）**
   - 在 `approval_policy.py` 的门禁枚举中新增 `"plan_signoff"`；发车栏（`GuidedLaunchBar.tsx`）与运行中审批策略面板提供「规划完成后暂停确认节点」/ `Pause after planning to review nodes` 开关（默认关闭，保持全自动直通体验）。
   - 开启 `"plan_signoff"` 时，`OrchestrationEngine._ensure_plan` 生成并落盘 `01_PLAN.dag.json` 后，开启 `decision_kind = "plan_signoff"` 并将运行置为 `WAITING_HUMAN`。用户在施工画布点选任意节点改完模型后，在抽屉决策卡点击「确认并开始施工」/ `Confirm & start build`（走现有 `/api/runs/{id}/resolve`），引擎立即从 `M1-T1` 开跑。

3. **里程碑原生双模型联合审核（`_run_milestone_gate_and_review`）**
   - **本条暂缓，不进 Phase 25 的 RFC**，设计原样保留供日后立项，原因与备选合成规则见 3.3 第 2 条。在此之前，里程碑节点载荷里的 `reviewer_models` 只接受 1 个模型，接口与面板里的「联合评审第二席位」不实现。
   - 单席高强度评审模型（如 `gpt-6.2-astra@xhigh`）容易在多轮修复后不断发散边缘假设；而异构双模型（如 `codex_sub:gpt-6.2-astra@xhigh` + `claude_sub:claude-fable-5-2@high`）联合评审能兼顾代码深度与契约收敛性。
   - 支持在发车阵容/策略或单个里程碑节点上指定 1–2 个里程碑评审模型（`reviewer_models`）：
     - 机械门禁通过后，引擎并发调用所有评审席位（各自走对应提供方并发槽位、只读参数与冷却备用链，产物分别记为 `milestone_<id>_review_r<round>_s1` / `_s2`）；
     - **全部席位返回 `PASS`**：里程碑通过并合入运行集成分支；
     - **任一席位返回 `MINOR_FIX` 或 `MAJOR_REWORK`**：合并各席位的 `blocking_issues`（标明席位来源，同文件同行号去重），送入**同一轮** `_apply_milestone_fix`，一次修复同时回应两边的阻断项，不双倍消耗 `max_milestone_fix_rounds`；
     - **单席配额耗尽或不可用且无备用**：记录 `milestone_co_reviewer_unavailable` 告警事件，以另一就绪席位结论为准；所有席位均不可用时转 `WAITING_HUMAN`，不误判为代码驳回。

4. **HTTP 接口与 Studio 界面**
   - `GET /api/runs/{id}/node-models`：只读返回各任务与里程碑节点的当前状态、生效模型、来源标签（`手动指定` / `任务分工` / `运行阵容` / `默认配置`）及可选就绪模型列表（复用 `scene_mode.target_options`，任务执行与里程碑修复过滤纯 HTTP 提供方）。
   - `PUT /api/runs/{id}/node-models`：校验目标节点当前仍为 `PENDING`（已进入 `RUNNING` / `PASSED` / `FAILED` 返回 `409 NODE_NOT_PENDING`），校验模型格式与提供方配置后写入 `node_model_updated` 事件。
   - `ContextDrawer.tsx` 与 `BatonNode.tsx`：点开 `PENDING` 任务或里程碑节点时直接渲染模型与思考档位选择器（里程碑节点提供「主评审模型」+「联合评审第二席位（可选）」+「修复执行模型」）及「恢复默认」按钮；画布节点卡对手动改过模型的节点显示醒目的手动锁定小标。

### 3.3 可行性复核与立项前须处理

结论：节点覆盖和规划后暂停可行，沿用 Phase 23 已有的事件覆盖做法；双审按现在的合成规则会适得其反，先拆出去。

1. **一期只做两件事**。原方案把节点覆盖、`plan_signoff`、并发双审放进同一个 M1，三者都落在 `engine.py` 的 `_execute_task` 和 `_run_milestone_gate_and_review`，正是 Phase 21 到 Phase 23 反复被退回的区域。本期只做节点覆盖和 `plan_signoff`，并按 3.4 拆成更小的里程碑。
2. **双审的合成规则要重新定**。「任一席位驳回即返工」是取两席意见的并集，退回概率只会比单席高，与「兼顾收敛性」的目标相反。实例：Phase 23 的 M1 被 `gpt-6.2-astra@xhigh` 退回 5 次，最后是人工收尾加 `claude-fable-5-2@high` 判通过；按并集规则，astra 那一席仍会否决。它和「评审意见分级」（1.1 第 2 条）改的是同一段代码，要等分级合入并有了数据再决定；本项目不再自举之后，数据来自外部试点和用户实际使用的运行记录。到时可选的规则：
   - **仲裁式**：平时只用主席位；主席位驳回时，第二席只复核那些阻断项是否成立，两席都认定的才触发返工。
   - **并集但只计阻断级**：依赖评审意见分级，两席的「已知限制」和「建议」都不触发返工。
   - **维持单席**：分级之后退回次数已经降下来，就不做双审。
3. **优先级表按代码写**。3.2 第 1 条的优先级已按 `main` 更正：分工表在 `_execute_task` 里最后套用，会压过阵容覆盖和钉选；阵容覆盖在 `_resolve_task_worker_model` 开头返回，排在钉选之前。原稿把钉选排在分工表和阵容之上，与代码不符。
4. **`plan_signoff` 与 `step_by_step` 预设**。`approval_policy.py` 里 `step_by_step` 直接等于 `ALLOWED_APPROVAL_GATES`，`tests/test_approval_policy.py` 也按这个等式断言。往枚举里加 `plan_signoff` 会让「逐步确认」预设自动带上规划后暂停。RFC 要明确这是有意为之，还是把预设改成显式列表保持原行为。
5. **覆盖写入与节点启动的先后**。`PUT` 校验节点为 `PENDING` 之后、引擎读取覆盖之前，节点可能已经开跑。RFC 的「只需接受」里写明：以引擎启动节点时读到的覆盖为准，晚到的写入返回 `409 NODE_NOT_PENDING`。
6. **读取方式沿用 Phase 23**。Phase 23 的 `retry_model` 就是从事件里算出覆盖（`diagnosis.task_overlay`、`diagnosis.milestone_retry_model`），`node_model_updated` 用同一种做法，「改后续节点不用重启守护进程」因此成立。立项时以 Phase 23 合入后的 `main` 为准核对这些符号。

### 3.4 建议里程碑拆分

以下拆分已按 3.3 去掉双审，并把原 M1 拆小。

- **M1**：`node_model_updated` 事件覆盖解析（任务执行、逐任务微审、里程碑评审与修复模型）及后端引擎测试。
- **M2**：`plan_signoff` 门禁暂停与恢复、`GET/PUT /api/runs/{id}/node-models` 接口、发车与策略接口扩展 `plan_signoff`、`session_contract.md` 更新及 API 测试。
- **M3**：画布节点抽屉单点改模型面板、发车栏「规划后暂停调图」开关、节点手动指定徽章与时间线事件本地化。
- **日后若做双审**：单独立项，含并发双审合成逻辑、默认双审配置和面板里的第二席位。

---

## 4. Phase 26：运行中模型调用实时输出流与收件箱阻塞计数

### 4.1 目标与核心想法

解决施工阶段的两个可观测性痛点：
1. 一个核心任务或全量门禁往往运行 15–45 分钟，期间只能看到计时器跳动，看不到模型 CLI 正在输出什么进展；
2. 运行出现挂起决策或局部任务卡住时，顶栏收件箱只显示有待办决策，看不出这个卡点究竟拦住了后面多少工作。

### 4.2 核心机制设计

1. **模型调用实时输出流（`cli_runner.py` + `GET /api/runs/{id}/live-output`）**
   - `cli_runner.py` 在读取子进程 stdout/stderr 管道时，除在内存中累积最终输出外，按行/分块增量写入 `<run_dir>/live/<artifact_key>.stream.log`（写入前流经路径与凭据脱敏器；对逐行输出事件的 CLI，同时提取可读的助手进展文本与工具调用摘要行。目前只有 Codex 是逐行输出，Claude 与 AGY 要先改输出格式，见 4.3 第 1 条）。
   - 新增纯只读增量接口 `GET /api/runs/{id}/live-output?target=<task_id|milestone_id>&offset=<byte_offset>&limit=65536`，返回当前活跃 `artifact_key`、最新字节偏移、是否仍在运行及新增文本片段（结束后无缝回退读取归档产物）。
   - Studio 底坞「终端」面板与选中 `RUNNING` 节点的右侧抽屉每 2 秒增量拉取新字节，支持自动贴底滚动（向上滚屏阅读时自动暂停贴底，点「回到最新」恢复）及切换该节点的历史尝试轮次。

2. **收件箱与决策卡的确定性阻塞计数**
   - 直接基于 `01_PLAN.dag.json` 的任务 `depends_on` 有向无环图与里程碑顺序计算受阻范围：
     - **任务级挂起/失败**：计算同一里程碑内从该任务出发的可达未完成下游任务数 `blocked_in_milestone`（含自身），以及后续未完成里程碑的任务总数 `blocked_in_later_milestones`；
     - **里程碑级挂起（修订/签收）或规划签收**：汇总其后所有待推进的里程碑与任务数。
   - 在顶栏注意力提示（落点见 4.3 第 4 条，`AttentionBanner` 这个旧组件名已禁用）、收件箱计数胶囊与抽屉决策卡醒目展示（如 `卡住当前里程碑 3 个任务 · 后续 2 个里程碑待推进`）；存在多个待处理项时，按直接阻塞任务数降序排列。

### 4.3 可行性复核与立项前须处理

结论：可行。落盘和阻塞计数都是小改动，漏掉的是 Claude 与 AGY 的输出格式。

1. **Claude 与 AGY 现在没有中间输出**。仓库内 `.baton/baton.toml` 的 `claude_sub` 命令用 `--output-format json`，整段结束才输出一次；本机配置里的 `agy_sub` 也是 `json`。只有 Codex 的 `exec --json` 逐行输出。要给这两家做实时输出，M1 须包含：
   - 默认命令模板改用 `stream-json`。`cli_runner._detect_cli_format` 已能识别 `json` 和 `stream-json` 两种模式，AGY 的只读调用也已经在用 `stream-json`（`engine.py` 的只读提供方改写）。
   - 已有项目的配置不强制迁移：旧配置照常能跑，界面如实显示「该工具结束后才输出」。
   - 用量与计费解析的回归测试，两种格式各一组。
2. **落盘点已经具备**。`run_provider_cli` 的 `_drain` 按 4096 字节读管道，旁路写一份到 `live/` 目录即可。
3. **门禁输出复用现有实时日志**。门禁命令已经边跑边写日志（`gates.py` 的实时日志，`gate_started` 事件带 `log_key`）。`live-output` 接口在目标是里程碑或正在跑门禁的任务时，直接读对应的门禁日志，不用另造一套落盘。4.1 提到的「全量门禁 15–45 分钟看不到进展」靠这一条解决。
4. **界面落点按实际组件写**。底坞「终端」页签（`BottomDock.tsx`）现在列出已完成的调用及其产物，本期在它上面加运行中的跟随。收件箱组件是 `DecisionInbox.tsx`。`AttentionBanner` 是已被移除的旧外壳组件，`web/src/components/guided/oldShellRemoval.test.ts` 断言这个文件和名字不得再出现，所以 4.2 第 2 条里的「注意力横幅」不能照这个名字新建，要落在现有的顶栏或 `DecisionInbox` 上。

### 4.4 建议里程碑拆分

- **M1**：`cli_runner` 流式脱敏落盘与 JSONL 可读摘要提取、`GET /api/runs/{id}/live-output` 增量接口、DAG 阻塞计数纯函数及后端测试。
- **M2**：底坞终端与抽屉实时输出跟随组件、收件箱/横幅/决策卡阻塞计数展示与前端测试。

---

## 5. Phase 27：任务工作树通用预置与外部真实项目试点

### 5.1 目标与核心想法

目前 VibeBaton 的 20 余次运行里，除 2026-12-09 的 WorkSchedule 试点外都是自举构建自身仓库，`git_ops.py` 只硬编码了 `web/node_modules` 一个共享目录联接。推向外部真实项目（Python `.venv`、Rust `target`、Monorepo 多包 `node_modules`、本地测试环境 `.env.test`）时，每次建任务 worktree 若重新装依赖或缺少未入库的本地测试配置，会直接卡在门禁环境上。本期将工作树预置泛化为配置能力，并拿一个外部真实仓库跑通全流程检验。

### 5.2 核心机制设计

1. **`baton.toml` 新增 `[worktree]` 预置契约**
   - `shared_dirs = ["web/node_modules", ".venv"]`：在创建任务工作树、里程碑评审工作树与人工接手工作树时，自动挂载指向主仓库对应目录的共享目录联接（Windows Junction / POSIX symlink；联接本身做不到只读，见 5.3 第 2 条）；卸载任何工作树前统一先解绑全部联接再移除目录，杜绝递归误删主仓库依赖；路径校验严格限制在主仓库根目录之内。未显式配置时保持对 `web/node_modules` 的自动探测兼容。
   - `copy_files = [".env.test", "config/local.test.json"]`：创建工作树时从主仓库按字节复制指定的本地未跟踪配置文件；同时将该清单记入工作树元数据，使 `list_changed_files` / `list_uncommitted_files` 与任务白名单守卫自动忽略内容未发生变化的预置副本，防止把本地私密环境文件误提交进分支。
   - Studio「工作区就绪检查」自动探测常见依赖目录（`node_modules`、`*/node_modules`、`.venv`、`venv`）并在初始化项目时一键填入推荐 `shared_dirs`。

2. **外部真实仓库端到端试点**
   - 选用本机另一个真实项目（如 `WorkSchedule`、`PMP Navigator` 或 `AI_BOT`），只通过 Studio 界面走完「选目录与工作树预置 → 头脑风暴生成蓝图 → 自动施工 → 签收页看 Diff 合入」，不靠宿主手改白名单或提示词，完整记录人工介入次数、门禁一次通过率与摩擦点，沉淀试点报告并反哺默认规划与脚手架提示词。

### 5.3 可行性复核与立项前须处理

结论：预置机制可行；有两个会悄悄出错的隐患要在 RFC 里堵住，试点不适合当里程碑。

1. **共享 `.venv` 可能让门禁测错代码**。项目如果是可编辑安装（`pip install -e .`），虚拟环境导入的是主仓库的源码，工作树里的改动不会被测到，门禁照样通过。RFC 要有两项：
   - 门禁环境把工作树的源码路径放在导入路径最前（本仓库自举就是靠 `PYTHONPATH` 指向工作树的 `src`）。
   - 就绪检查发现 `.venv` 里有指向主仓库的可编辑安装时给出警告。
   - 验收里加一条：在工作树里改一处源码，门禁测到的是工作树的版本。
2. **联接做不到只读**。任务工作树里跑一次 `npm install` 或 `pip install` 就会改到主仓库的依赖目录。这一点列入「只需接受」，同时在任务提示词里禁止在工作树内安装或升级依赖。
3. **`copy_files` 会把文件交到模型手里**。模型 CLI 以可写权限在工作树里运行，读得到复制进来的环境文件。配置说明和界面要写明只放测试用配置。预置副本被改动后怎么处理也要写进 RFC，建议视为越界改动：不计入任务提交，并记一条事件。
4. **外部试点已经做过一次**。记录在 LOG `20261209-045003-pilot-workschedule` 和 `docs/PILOT_WORKSCHEDULE.md`（摩擦点 F01–F10），Phase 19「新项目首跑可靠性」由它而来。这次试点要回答的是新问题：
   - 带前端依赖或虚拟环境的项目，预置之后门禁能否一次跑通。
   - Phase 19 的几项修复在另一个新项目上是否生效。
5. **试点从 RFC 里程碑里移出**。它是人工活动，没有机械门禁能验收。改为预置能力合入后的人工验收步骤，由宿主会话只通过 Studio 界面操作完成，摩擦点修复按发现的内容另行安排。

### 5.4 建议里程碑拆分

- **M1**：`[worktree]` 配置解析、`git_ops.py` 通用目录联接挂载/解绑与 `copy_files` 预置副本排除守卫、Studio 工作区常见依赖自动识别。体量偏大时可把 Studio 自动识别拆成单独的 M2。
- **合入后的人工验收（原 M2，不算里程碑）**：外部真实仓库端到端试跑、摩擦点修复与试点复盘报告。

---

## 6. Phase 28：配额可见性与撞限额停到重置时间

### 6.1 目标与核心想法

通宵混跑多家订阅制 CLI（Claude、Codex、Antigravity/Gemini、DSH）时，一旦某家触发小时级或日级配额窗口上限，现有机制若没有备用模型，会按退避阶梯或 CLI 报出的「N 秒/分钟后重试」设一段冷却，睡到冷却结束再自动续跑；它读不懂「几点重置」这类绝对时刻，分不清窗口限额和欠费，界面上也看不到恢复时间。本期让引擎听懂各家工具报出的配额重置时刻，在 Studio 直接把冷却与恢复时间透明化，并在无备用模型时精准休眠到重置时刻自动唤醒续跑。

### 6.2 核心机制设计

1. **各家 CLI / HTTP 配额重置时刻解析器（`src/vibebaton/quota_parser.py`）**
   - 收集并固化 Claude CLI、Codex CLI、Gemini / AGY CLI、DSH 以及 OpenAI/Anthropic HTTP 响应头（`Retry-After`、`x-ratelimit-reset-*`）的真实限额输出样本库，解析出确定性的 `reset_at_epoch`（Unix 秒）与限额类别（`window_cooldown` 短期窗口限额 vs `billing_exhausted` 账户硬性欠费/额度耗尽）。
   - 扩展 SQLite `provider_quotas` 表记录 `reset_at`、`quota_kind` 与原始摘要，并在 `/api/setup/readiness`、顶栏就绪胶囊与运行遥测中直接返回各提供方的预计恢复时刻。

2. **无备用模型时的精准休眠续跑（`max_quota_sleep_sec`）**
   - 当任务或评审的模型撞上 `window_cooldown`：
     - 有就绪备用模型（任务分工备用链或角色 `fallback`）时，照常零等待立即切备用；
     - 所有候选与备用均在冷却中，且最早恢复时刻距当前不超过 `policies.max_quota_sleep_sec`（默认 6 小时，覆盖典型 5 小时订阅重置窗口）时，引擎将运行状态置为可观测的冷却等待态（写入 `quota_waiting_until_reset` 事件，支持随时暂停或手动换模型），睡到 `reset_at + 15s` 自动唤醒继续执行，不消耗失败次数与修复轮；
     - 遇到 `billing_exhausted` 或等待时长超过阈值时，立即转人工处理并推送外部通知。

### 6.3 可行性复核与立项前须处理

结论：是六期里前提最不确定的一期。先做样本调查，再决定立不立项、做多大。

1. **样本调查是立项前提，不是 M1 里的开发任务**。用户确认过的条件是「先逐家核实 CLI / API 工具能否可靠报出配额重置时间」（`docs/NEXT_STEPS_ANALYSIS.md` 9.2）。撞限额的输出没法按需生成，历史上只有 5 次 `quota_rate_limited` 事件。调查做法：
   - 翻 `.baton/runs/*/` 里历次调用的产物和 `provider_quotas.last_reason`，找真实的限额输出。
   - 查各家 CLI 与 API 的官方文档。
   - 产出一张表：每家是否报出重置时刻、格式、是否稳定。
   - 报不出重置时刻的那几家，只做「展示冷却剩余时间」，不做精准休眠。
2. **已有的能力不要重做**。引擎已经会睡到冷却结束再自动续跑（`engine.py` 调度处的 `quota_cooldown_wait`，历史上出现过 6 次），`cli_runner.parse_retry_after_seconds` 已能解析「N 秒/分钟后重试」，超过 `notifications.on_long_cooldown_sec` 的冷却会发注意力通知。本期真正新增的是四项：解析绝对重置时刻、区分窗口限额与欠费、界面展示恢复时间、休眠上限 `max_quota_sleep_sec`。
3. **表名与迁移**。表是 `provider_quotas`，现有列为 `provider`、`cooldown_until`、`backoff_step`、`cooldown_hits`、`last_reason`、`updated_at`。新增列要兼容旧库。
4. **调查时顺带确认有没有误判**。`codex_sub` 的 `cooldown_hits` 为 4，`last_reason` 开头却是一条配置告警（`Codex is ignoring 1 unrecognized configuration setting`）。该字段被截断，看不出后文有没有真的限额提示，要确认 `rate_limit_regex` 是否把别的输出当成了限额。

### 6.4 建议里程碑拆分

- **M1**：多厂商配额输出样本夹具、`quota_parser.py`、`provider_quotas` 字段扩展及就绪/遥测接口展示。
- **M2**：引擎无备用精准休眠唤醒状态机、Studio 顶栏与运行抽屉倒计时展示及手动提前改派联动。

---

## 7. Phase 29：外网访问认证与手机端最小闭环

### 7.1 目标与核心想法

让开发者离开电脑时，能通过手机浏览器（配合 Tailscale、Cloudflare Tunnel 或局域网地址）安全查看运行进展、放行挂起决策、触发换模型重试或批准后台终审合入。外网暴露必须以认证为前提，因此把认证底座与手机窄屏视图放在同一期交付。

### 7.2 核心机制设计

1. **非回环地址强制认证底座（`src/vibebaton/web_auth.py`）**
   - 绑定默认 `127.0.0.1` / `::1` 时保持本机直连免登录，不影响桌面日常使用与既有测试。
   - 当 `--host` 绑定非回环地址或开启远程访问模式时，强制启用认证（未配置令牌时拒绝在公网/局域网裸奔启动；现在的做法是默认拒绝、设环境变量才放行，见 7.3 第 1 条）：
     - 桌面端设置页支持一键生成「手机配对二维码」（内含一次性短期配对码），手机扫码后交换长期 `HttpOnly; SameSite=Strict` 会话 Cookie（服务端存哈希，可随时在桌面一键吊销全部远程设备）；
     - 全部 `/api/*` 读写接口与 SSE 事件流统一校验会话，登录接口带指数失败限流与 CSRF / Origin 校验。

2. **手机端最小闭环视图（`< 640px` 响应式移动工作台）**
   - 手机窄屏下自动折叠桌面三栏与 React Flow 节点画布，呈现高信噪比的单列四卡片移动视图：
     1. **当前运行状态头**：阶段进度、活跃模型与耗时、配额冷却倒计时、暂停/恢复开关；
     2. **待办收件箱（置顶）**：挂起决策卡（含 Phase 26 阻塞任务数，一键批准/驳回/填说明）或失败恢复卡（一键重试 / Phase 23 换模型重试）；
     3. **实时进展流**：Phase 26 模型/门禁实时输出尾部与最新关键时间线事件；
     4. **终审签收卡**：交付摘要、门禁全绿/失败矩阵、按风险排序的移动端单列文件 Diff 折叠列表，以及一键「批准后台合入」（Phase 21 后台进度条）或「提交修改意见」。

### 7.3 可行性复核与立项前须处理

结论：可行，但体量最大，而且依赖前面多期。认证底座可以先独立交付，手机视图跟在它所依赖的各期之后。

1. **现状是默认拒绝、环境变量放行**。`web_server.py` 的服务启动处，绑定非回环地址时默认抛错拒绝启动；只有设了 `VIBEBATON_ALLOW_REMOTE=1` 才放行，并打印「无认证」警告。`_host_allowed` 只校验 Host 头，放行之后任何能连上的人都能调用全部接口。本期是用认证替换这个逃生口，RFC 要写明 `VIBEBATON_ALLOW_REMOTE` 的去留：废弃，或保留为「明知无认证仍要裸跑」的显式开关。
2. **传输安全要二选一**。局域网明文 HTTP 下 Cookie 设不了 `Secure`，配对码和会话都可能被同网段嗅探。RFC 须选定一种：
   - 只支持经 Tailscale、Cloudflare Tunnel 这类自带加密的通道访问。
   - 允许局域网明文，但在配对界面写明风险并要求用户确认。
3. **手机端能否批准终审合入由用户定**。合入 `main` 是全站权限最高的操作。建议默认只开放查看、决策放行和重试，终审合入要在桌面端设置里单独打开。
4. **依赖关系**。手机视图用到 Phase 23 的换模型重试、Phase 24 的 Diff、Phase 26 的实时输出与阻塞计数、Phase 28 的冷却倒计时。某一期没做时，对应卡片要能降级显示，不能整页不可用。
5. **体量**。现有样式里窄屏媒体查询约 18 处，没有成形的移动工作台。M3 是三个里程碑里最大的，可按「收件箱与重试」「实时进展」「移动签收」再拆。

### 7.4 建议里程碑拆分

- **M1**：`web_auth.py` 会话认证、非回环启动强制守卫、一次性二维码配对与设备吊销接口及安全回归测试。
- **M2**：桌面设置页远程访问开关与扫码配对弹窗、移动端登录页。
- **M3**：窄屏移动工作台单列闭环（收件箱决策、换模型重试、实时输出尾部、移动签收与后台合入进度）及移动端视口走查。

---

## 8. 给接手模型的工程执行准则

1. **立项与 RFC 自检**：
   - 新一期立项前先将上一期 `.baton/00_RFC.md` 归档至 `docs/RFC_STUDIO_WORKBENCH_P<N>.md` 并登记到 `docs/RFC_HISTORY.md`，对当前 `HEAD` 打 `pre-rfc-p<N+1>-<YYYYMMDD>` 标签。
   - 新 `.baton/00_RFC.md` 写完后运行 `vibebaton.rfc_checker.check_rfc_readiness`，确认 `score == 100`、`safe_for_overnight == True`、`warnings == []`（注意 `## Constraints` 等顶层章节标题与第一个 `###` 子标题之间保留一行引导正文，供解析器识别章节非空）。
   - 立项前对照真实代码核对所有函数签名，并避开既有契约测试钉死的固定键集合（如 `GET /api/runs/{id}/diagnosis` 的顶层字段、`MESSAGES[locale].guided.m3` 的 20 个顶层分组、`FailureDiagnosis.css` 的 `4px` 间距整数倍与禁用词规则）。
   - 在 RFC 的 `Constraints` 中单列「必须保证与只需接受」两张清单，收敛里程碑评审边界。

2. **施工方式：Phase 23 之后不再自举，由宿主会话直接接手**（用户 2026-12-11 决定）：
   - 分工：

     | 模型与档位 | 负责 |
     | --- | --- |
     | Fable 5.2 High（宿主会话） | 制定计划、方案最终拍板、终审 |
     | Fable 5.2 Medium | 代码审查 |
     | Opus 5.5 XHigh | 核心实现、复杂推理 |
     | Opus 5.5 Medium | 批量工作（测试补齐、本地化与文案落地、文档、机械改动） |

   - 每期流程：
     1. 宿主对照当时的 `main` 起草 RFC，写清验收标准、「必须保证与只需接受」、里程碑和每个里程碑的验证命令。
     2. 在独立分支和工作树（`feat/p<N>-<主题>`）上施工，不在主工作区直接改。
     3. 核心与复杂部分派给 Opus 5.5 XHigh，批量部分派给 Opus 5.5 Medium。会写同一批文件的子代理一次只跑一个。
     4. 每个里程碑做完先跑它的定向测试，再交 Fable 5.2 Medium 审查。给审查方的是 diff 和 RFC，不给宿主自己的结论。
     5. 宿主逐条核实审查意见：阻断项退回实现方修，其余记录在案。审查与修复最多两轮，仍有分歧由宿主裁决，不再无限返工。
     6. 终审由宿主做：全量回归、前端三项门禁、通读 diff、对照验收标准逐条核对，界面改动在浏览器里实测。通过后合入 `main`、推送、写 LOG，重建前端并重启 Studio；README 等用户确认后再更新。
   - `.bootstrap-runner` 种子和「发车后保持 `main` 不动」的规矩只用于自举运行，Phase 23 结束后本项目的开发不再用到。`promote-seed` 命令和自举能力作为产品功能保留，产品自身的运行效果改由外部试点检验（Phase 27）。
   - `rfc_checker` 的 100 分检查从发车条件降为草稿自检。RFC 仍是每期的规范，归档与打标签的做法不变。

3. **标准验证门禁与工作树清理**：
   - Python 全量并行回归：`python scripts/run_tests_parallel.py`
   - 前端测试、类型与构建：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`
   - 手工创建的临时 Git worktree 如挂载了共享 `web/node_modules` 目录联接，在 `git worktree remove` 前先用 `cmd /c rmdir <worktree>\web\node_modules` 解除联接，保护主仓库依赖目录。

4. **里程碑粒度与评审收敛**（2026-12-11 复核补充）：
   - 不要把一期的全部后端塞进一个 M1。Phase 21 到 Phase 23 的熔断都发生在这种里程碑上。一个里程碑只碰引擎的一条主路径，能独立跑门禁。
   - 立项前把本文件里涉及的符号、表名、组件名对照当时的 `main` 再核一遍。本文件写于 Phase 23 合入之前，`engine.py`、`db.py`、`git_ops.py` 在 Phase 23 里有较大改动。
   - 没有机械门禁能验收的工作（外部试点、样本调查、真机走查）不写成里程碑，改为立项前调研或合入后的人工验收。

5. **保护主工作区里别的会话的改动**：
   - 主工作区长期有另一会话未提交的文件（2026-12-11 时为 15 个已跟踪文件，另有 `research_notes/` 和 `src/vibebaton/windows_icon.py`）。不替它提交，也不覆盖。
   - 终审合入前按字节备份这些文件，已跟踪与未跟踪的分开暂存，合入后还原并逐个核对。
   - RFC 的白名单避开这些文件；确实要改同一个文件时，先和用户确认。
