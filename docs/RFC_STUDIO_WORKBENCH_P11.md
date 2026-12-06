> Archived 2026-12-06: archived copy of the completed Studio Workbench Phase 11 RFC (`.baton/00_RFC.md`), delivered by bootstrap run `run-20261205-110544-da3430` and merged into `main` (`613b879`); `.baton/00_RFC.md` promoted to Phase 13 (Studio assistant, read-only Q&A).

# VibeBaton Studio Workbench, Phase 11: 计划注册时的确定性体检（Plan Lint）

- **状态**：已立项生效（用户 2026-12-05 授权写入 `.baton/00_RFC.md`）。Phase 10 已于同日合入 `main`（`ca8b7e0`）。用户拍板：本期定为 Phase 11，原失败诊断草稿顺延为 Phase 12（分支 `feat/p11-failure-diagnosis` 不改名）；只报告、不重生成、不升级拦截（见文末「已拍板决策」）。
- **日期**：2026-12-05
- **来源**：研究报告 [PMP 思想优化多智能体编排](REPORT_PMP_ORCHESTRATION.md) 的第一优先建议，即把 WBS 的「100% 覆盖、互不重叠」规则和需求跟踪矩阵的「行列缺口」做成计划期的机器校验。下文代码事实起草时按 `834465a` 核对，立项前已按 Phase 10 合入后的 `main`（`1bebd2c`）复核并更新行号，行号可能随后续提交漂移。

### 动机：一条只写在提示词里的规则

规划器规则 11（[prompts/l1_planner.md:16](../prompts/l1_planner.md)）要求：如果任务的 `verify_cmd` 运行的既有测试模块会因本任务的改动而断言过时，这个测试文件必须在该任务的 `allowed_paths` 内。这条规则是人读完事故后补进提示词的，引擎从不检查它。

自举运行 `run-20261204-181955-26e68a` 栽在同一个缺口上：`M1-T02` 的 `verify_cmd` 运行 `tests.test_web_server`，该文件不在白名单内，执行者三次尝试都失败，耗时约 37 分钟、约 2.9 美元，最终判 `FAILED`（LOG `20261204-210500`）。人工修复方法是直接编辑计划文件，为 9 个任务补白名单（LOG `20261204-214500`）。

起草时用一段约 30 行的脚本（只做字符串匹配和文件存在性判断）检查了这条运行**修复前**的计划备份 `01_PLAN.dag.before-allowed-paths-fix.json`：

- 标出 10 个任务，人工修复的 9 个全部在内。
- 多出的 `M1-T01`（`tests/test_stdlib_only.py`）是误报。那是一个只读的结构测试，任务不会让它的断言过时，修复后的计划也没有把它加入白名单。
- 修复后的计划只剩这一条误报。

结论分两层：这类检查能在开工前发现真实缺口；它判断不了「会不会让断言过时」，所以只能当警告，不能当拦截。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 计划进入执行的路径 | 有三条，都在 `_ensure_plan` 里返回计划：续跑或预先提供计划（读 `plan_path`，仅当该运行还没有登记里程碑时才调用 `register_plan`）、精简流程（无模型调用生成）、规划器生成。之后直接进入里程碑循环，中间没有检查点 | `engine.py:1267`（调用）、`:1512-1591`（`_ensure_plan`；续跑分支 `:1519-1525`，精简分支 `:1534-1548`，规划器分支 `:1577-1586`） |
| 计划注册事件 | `plan_registered` 只有一句消息，没有载荷 | `db.py:1529-1583` |
| 已有的计划校验 | 只有结构校验：ID 唯一、依赖存在、里程碑内无环 | `schemas.py:271-299`（`validate_graph`） |
| 任务与里程碑字段 | `TaskSpec` 含 `allowed_paths`、`verify_cmd`、`depends_on`、`acceptance_criteria`（自由文本）；`MilestoneSpec` 含 `gate_commands`。验收条件和任务之间没有外键 | `schemas.py:81-98`、`:167-172` |
| 验收条件绑定 | 规划器可以提议 `criterion_bindings`（条件编号 → 门禁命令），发车时人工确认的绑定写在事件里，确认的绑定优先 | `schemas.py:207-235`；`evidence.py:617`（`_confirmed_bindings`） |
| 「未运行」何时可见 | 验收页按「绑定命令是否有回执」判定 `bound_not_run`，命令字符串必须完全相同；要等运行结束才看得到 | `evidence.py:650-720`（`missing` 在 `:684`，状态在 `:689-696`） |
| 回执里的命令字符串 | 任务门禁把 `spec.verify_cmd` 整串作为一条命令；里程碑门禁按 `gate_commands` 逐条运行 | `engine.py:1985-1993`、`:2543` |
| 空白名单 | `allowed_paths` 为空表示**不限制** | `git_ops.py:735-747` |
| 精简流程 | 精简计划的唯一任务按设计 `allowed_paths` 为空、`verify_cmd` 为空 | `engine.py:241-272`（`_lean_flow_plan`）；`plan_flow_selected` 事件载荷带 `flow` |
| 测试 ID 到文件的映射 | 已有函数把 unittest 点分 ID 映射到唯一测试文件（取最长前缀） | `gates.py:143-153`（`_failing_test_module`） |
| 界面与晨报 | 计划事件已有中英文标签；新事件若无标签，界面显示原始键，晨报计入 `other` | `web/src/i18n/liveEvents.ts:16-17`、`:121-122`；`report.py:1033`（`derive_briefing`）、`:1097`、`:1165`；`case_export.py:457` |

## Goals

1. **计划一注册就做一次确定性体检**：在 `register_plan` 之后、第一个里程碑开工之前，用纯函数检查计划，结果写成一条 `plan_lint_reported` 事件。体检不调用任何模型，不执行仓库里的任何命令，只做字符串、集合运算和文件存在性判断。
2. **四项检查覆盖报告列出的四个缺口**：`verify_cmd` 引用的既有测试不在白名单内（规则 11）；验收条件绑定的命令没有被安排运行；同一里程碑内可并行的任务白名单重叠；非精简流程的任务白名单为空。解析不了的情况一律记为「未能判定」，绝不算作通过。
3. **体检结果在运行开始前就能看到**：施工页的运行总览、实时事件流、晨报和脱敏导出都能看到体检结果，不必等失败或验收时才发现问题。

## Constraints

- **沿用长期约束**：后端保持 Python 3.11+ 纯标准库，`tests/test_stdlib_only.py` 持续通过；不改 `web/package-lock.json`；遵循 Unslop 九遍检查与 [tokensContract.test.ts](../web/src/styles/tokensContract.test.ts)。每个操作面至多一个 `data-primary="true"`；中英文文案键严格对称，英文纯 ASCII、句首大写。四个受保护路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状。每轮只推进一个可验证目标，并追加 `LOG.md` 与 `LOG-INDEX.md`。
- **只报告，不改变状态机**：体检结果不改变运行、里程碑或任务状态，不进入 `WAITING_HUMAN`，不发桌面或 Webhook 通知，不修改计划文件。理由有三：
  - 规则 11 的检查有已知误报（见动机中的 `M1-T01`）。
  - 审批疲劳的证据不支持每份计划都停下等人。
  - Phase 12 草稿（失败诊断，原 Phase 11）已把相邻的「引擎内前置拦截」列为 Non-Goal 并留待用户拍板。
- **零模型调用、零命令执行**：体检只读取计划对象、RFC 文本、运行事件和仓库工作树里的文件存在性（`Path.is_file`），不运行 `verify_cmd`、不调用 Git 写操作、不写 `role_invoked`，因此不计入 `[limits]` 用量。
- **不改模式**：`PlanDAG`、`TaskSpec`、`MilestoneSpec`、`CriterionBinding` 的字段和 `state.sqlite` 的表结构都不变。所需信息全部从现有字段推导；结果只以新事件类型落盘。
- **诚实分级**：每条发现标 `severity`，取值只有 `warning` 和 `info`。没有「通过」这一级：没有发现问题时显示中性文本「未发现问题」，不用绿色令牌 `--status-passed`（它只用于真实门禁回执）。解析不了的输入进入 `undetermined` 列表，并计入界面上的「未能判定」数。

## Non-Goals

- 体检不通过时拦截运行、转入 `WAITING_HUMAN` 或要求人工批准计划。
- 把体检结果反馈给规划器重新生成计划（用户 2026-12-05 拍板不做，见「已拍板决策」第 2 条）。
- 自动修补计划（例如自动把测试文件加入白名单）。
- 给 `TaskSpec` 增加「验收条件 → 任务」的外键字段。需要它时另立 RFC。
- 计划文件版本化、人工改计划时记录前后哈希、失败现场保留。这些属于报告的第三条建议；本期只在体检事件里记录计划哈希，用来判断是否需要重新体检（见 M1 第 3 条）。
- 判断「任务改动是否真的会让某条断言过时」。这需要理解代码语义，确定性检查做不到。
- 检查 `verify_cmd` 和 `gate_commands` 能否运行成功、执行要多久。

## Architecture & Deliverables

| 分期 | 可独立验收的交付范围 | 对应验收条目 | 施工顺序 |
| --- | --- | --- | --- |
| **M1 · 体检内核与引擎接入** | 新模块 `plan_lint.py`（四项检查、未能判定、计划哈希）；`_ensure_plan` 三条路径之后的体检钩子；续跑时按哈希决定是否重新体检 | 第 1–7 条 | 首个里程碑 |
| **M2 · 运行总览、事件标签、晨报与导出** | `ContextDrawer.tsx` 运行总览新增「计划体检」区块；`liveEvents.ts` 中英文标签；`report.py` 一等计数；`case_export.py` 映射；双语双主题与 375px 走查 | 第 8–11 条 | M1 之后 |

### M1 · 体检内核与引擎接入

1. **纯函数接口（新模块 `src/vibebaton/plan_lint.py`）**：
   - `lint_plan(plan: PlanDAG, *, rfc_text: str | None, repo_path: Path, confirmed_bindings: dict, lean: bool) -> dict`，返回：

     ```json
     {
       "version": 1,
       "plan_sha256": "...",
       "findings": [
         {"check": "verify_scope", "severity": "warning", "milestone_id": "M1", "task_id": "M1-T02",
          "criterion_id": null, "subjects": ["tests/test_web_server.py"], "detail": "..."}
       ],
       "undetermined": [{"check": "verify_scope", "task_id": "M2-T03", "reason": "discover_command"}],
       "counts": {"warning": 1, "info": 0, "undetermined": 1}
     }
     ```

   - `plan_sha256` 对 `plan.to_dict()` 做规范化 JSON 序列化（`sort_keys=True`、`ensure_ascii=False`、紧凑分隔符）后取 SHA-256，不对原始文件字节取哈希，因此格式化差异不影响结果。
   - `detail` 是确定性模板生成的英文短句，界面按 `check` 键显示本地化文案，不直接显示 `detail`。
2. **四项检查**：
   - **`verify_scope`（warning，对应规则 11）**：从 `verify_cmd` 中提取两类测试引用。一是 unittest 点分模块 ID：以 `-m unittest` 之后的参数为准，复用 `gates._failing_test_module` 的最长前缀映射，根目录为 `repo_path`。二是以 `.py` 结尾的相对路径（pytest 风格）。只保留在 `repo_path` 下**已存在**的文件，因为本任务新建的测试不算既有测试；凡是不被任务 `allowed_paths` 匹配的（复用 `git_ops` 的 glob 匹配规则），记一条 `verify_scope`。`allowed_paths` 为空时跳过本项，由 `empty_scope` 报告。以下情况记入 `undetermined`，不报发现：
     - 命令里有 `discover`。
     - 命令调用的是脚本或包管理器，例如 `bash x.sh`、`npm test`、`make`。
     - 点分 ID 映射到多个文件（歧义）。映射到零个文件的点分 ID 视为本任务新建的测试，直接跳过，不影响同一命令里其他引用的判定。
   - **`criterion_unscheduled`（warning，对应跟踪矩阵的行缺口）**：用 `evidence.acceptance_criteria(rfc_text)` 取编号验收条件。对每条有绑定的条件，绑定来源先取发车时人工确认的绑定，没有时再取计划里的 `criterion_bindings` 提议。如果绑定里有命令不与任何任务的 `verify_cmd` 或任何里程碑的 `gate_commands` 条目逐字相等，记一条发现，`subjects` 列出这些命令。这类条件在验收页注定落入 `bound_not_run`。没有任何绑定的条件记 `info` 级 `criterion_unbound`，不算警告：现行验收页对它们也有「仅引用」「未关联」两种状态。`rfc_text` 不可用时，本项整体记入 `undetermined`。
   - **`parallel_overlap`（warning，对应 WBS 互斥规则）**：只在同一里程碑内比较，并且只比较依赖图中互不可达的任务对（两者都不是对方的祖先，也就是可能同时运行）。以下情况算重叠：
     - 两边有逐字相同的条目。
     - 一边的字面路径（不含 `*?[`）被另一边的 glob 匹配。
     - 两边都是字面路径，且其中一个是另一个的目录前缀。

     两边都是 glob 的条目对不做判断，只累加 `undetermined` 计数，不逐对列出，避免刷屏。
   - **`empty_scope`（warning）**：`lean` 为假时，`allowed_paths` 为空的任务记一条发现，说明「该任务的白名单不限制任何路径」。`lean` 为真（精简流程按设计不设白名单）时跳过本项。
3. **引擎接入（[engine.py](../src/vibebaton/engine.py)）**：
   - `_ensure_plan` 的三条路径在返回计划之前（规划器和精简分支在 `register_plan` 与 `plan_generated` 之后；续跑分支无论本次是否调用了 `register_plan`），调用同一个私有方法 `_lint_registered_plan(run_id, plan)`。它读取 RFC 文本、确认的绑定（从运行事件取）和 `plan_flow_selected` 事件里的 `flow`，再调用 `lint_plan`，写一条 `plan_lint_reported` 事件（`actor = "engine"`，载荷即返回值）。
   - **幂等与重新体检**：写事件前先取该运行最近一条 `plan_lint_reported`。如果它的 `plan_sha256` 与本次相同，就不再写。这样，续跑时计划未变不会重复记录；人工编辑过计划文件后续跑（`26e68a` 的修复方式），会得到一条新的体检记录。
   - **体检失败不影响运行**：`lint_plan` 抛出任何异常时，写 `plan_lint_failed`（`actor = "engine"`，消息截断到 500 字符），运行照常继续。
4. **晨报不因新事件把计数推入 `other`**：M1 只保证引擎和事件层正确；`report.py` 的一等计数放在 M2，与界面一起验收。

### M2 · 运行总览、事件标签、晨报与导出

1. **运行总览「计划体检」区块（[ContextDrawer.tsx](../web/src/components/guided/ContextDrawer.tsx)）**：
   - 显示最近一条 `plan_lint_reported` 的三项计数：警告、提示、未能判定。
   - 展开后按检查项分组列出发现，每条显示里程碑、任务 ID、涉及的文件或命令。
   - 计数用 `tabular-nums`，全部用中性文本与边框令牌，零绿色。
   - 区块不新增任何按钮，不改变运行总览原有的唯一主按钮。
   - 没有体检事件的历史运行，区块显示「本运行没有计划体检记录」。
   - 计划被重新体检过时，只显示最新一次，并注明「计划变更后重新体检」。
2. **事件标签（[liveEvents.ts](../web/src/i18n/liveEvents.ts)）**：`plan_lint_reported`（「计划体检完成」/ "Plan check completed"）与 `plan_lint_failed`（「计划体检出错」/ "Plan check failed"），两张表（标题与摘要）各补一行，中英文对称。
3. **晨报与导出（[report.py](../src/vibebaton/report.py)、[case_export.py](../src/vibebaton/case_export.py)）**：
   - `derive_briefing` 新增一等计数 `plan_lint_warnings`（取每次运行最近一条体检的 warning 数），两类新事件不再落入 `other`。
   - 按 Phase 6 Non-Goal，晨报不排序、不给「下一步建议」。
   - 脱敏导出把两类事件映射到既有节点状态；发现里的文件路径与命令按导出现有的脱敏规则处理。

## Verification & Acceptance Criteria

1. **规则 11 真实回归**：把 `run-20261204-181955-26e68a` 修复前的计划裁剪成测试夹具（只保留 `id`、`depends_on`、`allowed_paths`、`verify_cmd`、`gate_commands` 等字段，测试文件用临时仓库里的空文件代替），断言 `verify_scope` 恰好标出 `M1-T01`、`M1-T02`、`M1-T03`、`M1-T04`、`M1-T05`、`M2-T01`、`M3-T01`、`M3-T02`、`M3-T03`、`M4-T02` 共 10 个任务，其中 `M1-T02` 的 `subjects` 为 `["tests/test_web_server.py"]`。同时断言以 `npm` 开头的 7 个任务（`M1-T06`、`M4-T01`、`M4-T03` 至 `M4-T07`）进入 `undetermined` 而不是 `findings`。用修复后的计划重跑，`verify_scope` 只剩 `M1-T01`（`tests/test_stdlib_only.py`）。
2. **`verify_scope` 边界**：
   - 本任务新建、仓库里还不存在的测试文件不报。
   - 被 glob 白名单（如 `tests/test_*.py`）覆盖的不报。
   - 含 `discover`、`npm test`、`bash x.sh` 的命令进入 `undetermined`，不进入 `findings`。
   - 点分 ID 有歧义（同名文件在两个根目录下）时进入 `undetermined`。
   - `allowed_paths` 为空的任务不报 `verify_scope`。
3. **`criterion_unscheduled`**：
   - RFC 有三条编号验收条件：条件 1 的确认绑定命令与某任务 `verify_cmd` 逐字相同；条件 2 的计划提议命令不在任何 `verify_cmd` 或 `gate_commands` 中；条件 3 无绑定。断言只有条件 2 产生 warning，条件 3 产生 `info` 级 `criterion_unbound`。
   - 同一条件同时有确认绑定和计划提议时，以确认绑定为准。
   - RFC 文本缺失时本项整体进入 `undetermined`。
   - 体检结论与运行结束后 `derive_evidence` 的 `bound_not_run` 判定在**已确认绑定**范围内一致：在同一夹具上补齐门禁回执事件后，绑定来源为确认绑定的条件里，体检标出的正好是 `bound_not_run` 的条件。`derive_evidence` 只把确认绑定计入 `bound_not_run`（`evidence.py:617`、`:684`），只有计划提议的条件不要求集合相等，只断言体检对它们给出 warning。
4. **`parallel_overlap`**：同一里程碑有 A、B、C 三个任务，C 依赖 A。A 与 B 都包含 `src/x.py` 时报重叠；A 与 C 有相同条目时不报，因为有依赖、不会并行；跨里程碑的相同条目不报；A 为 `src/*.py`、B 为 `src/y.py` 时报重叠；两边都是 glob 时只增加 `undetermined` 计数。
5. **`empty_scope`**：规划器路径下 `allowed_paths` 为空的任务报 warning。精简流程计划（`_lean_flow_plan` 生成，`plan_flow_selected.flow == "lean"`）的 `T1` 不报。
6. **引擎接入与幂等**：
   - 规划器、精简、预先提供计划三条路径各跑一次，每次运行在第一条任务级 `role_invoked` 之前恰好写一条 `plan_lint_reported`。
   - 计划不变时续跑，体检事件数不增加。
   - 续跑前手改计划文件（给某任务追加一个白名单条目），续跑后新增一条 `plan_lint_reported`，`plan_sha256` 不同，发现相应减少。
   - 让 `lint_plan` 抛异常时写 `plan_lint_failed`，运行照常进入里程碑执行。
7. **零副作用**：在第 1、6 条的运行中断言以下数量都为 0：体检过程中由体检写的 `role_invoked` 事件、体检调用的子进程（用替身函数断言 `run_gate_command` 与 `asyncio.create_subprocess_*` 未被调用）、运行状态变更、`waiting_human` 提醒、计划文件写入。`compute_run_limit_state` 的结果在加入体检前后相同。
8. **运行总览**：有 2 条 warning、1 条 `info`、1 条未能判定的运行，区块计数分别显示 2、1、1，展开后按检查项分组；无发现时显示「未发现问题」且零 `--status-passed`；历史运行显示「本运行没有计划体检记录」；重新体检过的运行只显示最新一次并带说明。
9. **事件、晨报、导出**：两类新事件在实时事件流显示中英文标签而非原始键；`derive_briefing` 对含体检事件的运行 `other == 0` 且 `plan_lint_warnings` 等于最近一次体检的 warning 数；脱敏导出包含两类事件且路径按现有规则脱敏。
10. **视觉契约**：新增与修改的组件通过 `tokensContract.test.ts` 与 Unslop 九遍检查；运行总览在各状态下 `data-primary="true"` 至多一个；中英文文案键对称，英文纯 ASCII、句首大写。在 `1280×860` 纯键盘与 `375×812` 触屏宽度下覆盖中英文与深浅主题，零横向溢出。
11. 全量 Python 单元测试、前端测试、TypeScript 类型检查与生产构建全部通过。

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已拍板决策（2026-12-05）

1. **期号与先后**：本期定为 **Phase 11**，原「运行失败后的模型诊断与受控处置」草稿顺延为 Phase 12（分支 `feat/p11-failure-diagnosis` 不改名）。先后：Phase 10 合入 `main` 后开工本期，本期合入后再把失败诊断分支变基到最新 `main`。
2. **体检之后不让规划器修正**：只报告，不把发现反馈给规划器重新生成。原因：`verify_scope` 有已知误报，可能让规划器为误报改计划，且会多一次规划器调用。
3. **本期不升级为拦截**：先只报告，攒几次运行后，用返工统计核对「被标出的任务是否真的更容易失败」，再决定某一项检查要不要升级为卡点。升级时复用 Phase 10 的 `decision_kind` 模型，另立 RFC。
