# VibeBaton Studio Workbench, Phase 24: 签收页代码变更审阅与逐行批注

- **状态**：已完成并归档（2026-12-11 合入 `b9b318e`，见 LOG `20261211-143306-p24-merged`）。立项于 2026-12-11。Phase 23 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P23.md](../docs/RFC_STUDIO_WORKBENCH_P23.md)。由宿主会话（Fable 5.2 High）起草；经 Fable 5.2 Medium 对照代码做了一轮事实与语义一致性复核（阻断 5、应改 17、小问题 11），已逐条裁决并改入；Phase 23 与评审意见分级合入后按 `main`（`bd4038a`）重新核对过点名的符号。用户已授权按推荐值推进，文末列出自行拍板的决策供复核。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 2 节；`docs/NEXT_STEPS_ANALYSIS.md` 9.1 第 2 项（用户已确认的候选）；Phase 23 RFC 决策 5。
- **代码事实**：按 `main`（`bd4038a`）核对。实现与审查以符号名为准，行号只作提示。
- **施工方式**：不自举。宿主定计划并终审；核心实现交 Opus 5.5 XHigh，批量工作交 Opus 5.5 Medium，代码审查交 Fable 5.2 Medium。见 `docs/UPCOMING_PHASES_PLAN.md` 8.2。
- **施工基线**：从 `main`（`bd4038a` 之后的立项提交）开一个独立分支和工作树施工。主工作区里别的会话未提交的文件不会出现在这个工作树里；合回 `main` 时按既有做法先按字节备份那些文件。

## 动机

终审签收页现在只有交付摘要、证据矩阵和一个改动文件的路径列表（`#signoff-files`）。用户在批准合入或要求修改之前看不到代码改了什么，只能去外部工具里看。要求修改时也只能写一段总体意见，没法指到具体的文件和行。

## Goals

1. **在签收页直接看本轮运行的代码改动**：按文件展示 unified diff，带新旧行号。
2. **最需要人看的文件排在前面**：只用状态库、运行目录和 Git 里已有的事实排序，不调用模型，并在文件头标出排到这里的原因。
3. **两种视图**：按优先级看全部文件；按里程碑和任务分组看。
4. **逐行批注**：点行号给单行或连续多行写批注，草稿保存在浏览器本地，刷新不丢。
5. **批注原样进入修订运行**：点「要求修改」后，批注的文件、行号、引用的代码和原话一字不差地出现在修订运行的修订说明里。
6. **零回归**：不提供差异加载器时签收页与现在完全一样；没有批注时，传给修订链路的对象和修订说明的字符串与现在完全相同。

## Constraints

本期只加一个只读接口、一个前端组件，并在现有的修订链路上多带一个可选字段。不改引擎调度，不改 `request-changes` 接口。

### 后端：`src/vibebaton/signoff_diff.py` 与 `GET /api/runs/{id}/diff`

1. **适用范围**：运行的 `start_sha` 与 `result_sha` 都非空就提供差异，不看运行状态。`result_sha` 有四个写入点：进入 `READY_FOR_FINAL_GATE`（`StateStore.mark_run_ready`）、停止并重新规划、未合入回滚、`set_run_result_sha`。由此有两个后果，都按现状接受：中途停止的运行显示的是停止时的半成品差异；回滚后两个提交的树相同，差异为空。
2. **不可用时**返回 `409`，`code` 为 `DIFF_UNAVAILABLE`，并带 `reason`。按下面的顺序判定，命中第一条就返回：
   - `legacy_run`：没有 `start_sha`（状态库里 26 次运行有 19 次属于这种）。
   - `no_result`：没有 `result_sha`。
   - `commits_missing`：`git cat-file -e <sha>^{commit}` 对两个提交中的任何一个失败；仓库目录已经不存在、启动 Git 抛出 `OSError` 时也归为这一条。Git 以非零退出码失败的其他情况返回 `409 GIT_ERROR`。
3. **差异范围**：`start_sha` 与 `result_sha` 两个提交之间的树差异（两点语义，不是 `git_ops.get_diff_against` 的三点语义）。按提交取，不受运行分支之后是否前进影响。修订运行的 `start_sha` 等于父运行的 `result_sha`，所以看到的是这一轮的增量。
4. **Git 的调用方式**（这一条写死，不留选择）：
   - 新模块里不出现 `subprocess`，一律调 `git_ops._run_git_bytes(repo, args, check=False)` 取字节输出。不从 `web_server` 导入任何东西，避免循环导入。
   - 所有 `diff` 与 `log` 调用都在子命令之前带同一组全局参数 `-c core.quotePath=false -c diff.suppressBlankEmpty=false --literal-pathspecs`：
     - `core.quotePath=false` 让非 ASCII 路径原样输出，与 `task_changes` 里的路径一致。
     - `diff.suppressBlankEmpty=false`：用户全局打开这个配置时，空的上下文行会输出成完全空行，后面的行号整体错位。
     - `--literal-pathspecs` 是 git 的全局选项，必须放在 `diff`、`log` 之前。它让路径只按字面匹配：`src/[id].tsx` 不会当作通配符再匹配上 `src/i.tsx`，所以补丁里只有这一个文件。
   - 文件清单：`diff --numstat -z --no-renames <start> <result>` 取增删行数（二进制文件的两个数是 `-`），`diff --name-status -z --no-renames <start> <result>` 取状态。两者都按 NUL 切分。
   - 补丁正文：对每个要内联的文件单独调一次 `diff --no-color --no-renames --no-ext-diff --no-textconv -U3 --src-prefix=a/ --dst-prefix=b/ <start> <result> -- <path>`。类型变更（文件变成符号链接或反过来）时同一路径输出两节，一删一增，两节的内容都收进来：遇到以 `diff --git ` 开头的行就结束当前 hunk，之后的 `---`、`+++`、`index` 等头部行不进入任何 hunk。不按路径挑选某一节。
   - 解码与切行：输出按 UTF-8、`errors="replace"` 解码；只按 `\n` 切行，每行末尾至多去掉一个 `\r`。不用 `str.splitlines()`，它会在换页符和 Unicode 行分隔符处切行。
5. **默认响应**（不带 `file` 参数）：
   ```json
   {
     "run_id": "run-...",
     "base_sha": "<start_sha>",
     "head_sha": "<result_sha>",
     "totals": { "files": 12, "additions": 340, "deletions": 57 },
     "milestones": [
       { "id": "M1", "title": "后端差异模块", "tasks": [ { "id": "M1-T1", "title": "解析补丁" } ] }
     ],
     "files": [
       {
         "path": "src/vibebaton/handoff.py",
         "status": "added",
         "binary": false,
         "additions": 120,
         "deletions": 0,
         "priority": 2,
         "reasons": [
           { "kind": "reworked", "milestone_id": "M1", "round": 2 },
           { "kind": "core_task", "task_id": "M1-T1" }
         ],
         "task_ids": ["M1-T1"],
         "milestone_ids": ["M1"],
         "hunks": [
           {
             "old_start": 0, "old_lines": 0, "new_start": 1, "new_lines": 120,
             "header": "@@ -0,0 +1,120 @@",
             "lines": [ { "type": "add", "old": null, "new": 1, "text": "\"\"\"Takeover worktrees.\"\"\"" } ]
           }
         ],
         "deferred": false,
         "truncated": false
       }
     ]
   }
   ```
   - 没有任何改动时返回 `200`，`files` 为空数组。
   - `milestones` 是里程碑与任务的对照表，供按任务视图显示标题：取自 `store.get_milestones(run_id)`（按 `idx` 顺序）和 `store.get_tasks(run_id)`（按状态库返回的顺序，归到各自的 `milestone_id` 下）。没有任务的里程碑也列出，`tasks` 为空数组。按文件加载的响应同样带这个字段。
   - `status` 取 `added`、`modified`、`deleted`。`--name-status` 的 `A` 对应 `added`，`D` 对应 `deleted`，其余（包括类型变更 `T`）都算 `modified`。因为用了 `--no-renames`，改名显示为一删一增。
   - 行的 `type` 取 `context`、`add`、`del`。`\ No newline at end of file` 标记行不进入 `lines`。
   - hunk 头省略行数时（如 `@@ -1 +1 @@`）行数按 1 处理。
   - 二进制文件：`binary` 为真，`hunks` 为 `null`，`additions` 与 `deletions` 为 0。
   - 没有 hunk 的改动（仅权限变更、子模块指针）：`hunks` 为空数组。
6. **体量保护**（常量集中在 `signoff_diff.py` 顶部）。这里的「改动行数」统一指 `--numstat` 给出的增加行数加删除行数，在取补丁之前就能知道：
   - 单个文件的改动行数超过 800：不取它的补丁，`hunks` 为 `null`，`deferred` 为真。
   - 按排序后的顺序累计内联文件的改动行数；加上当前文件会超过 6,000 时，当前文件和它后面的全部文件都设为 `deferred`。
   - 按排序后的顺序数内联取补丁的文件（`MAX_INLINE_FILES = 200`）；已经取满 200 个时，下一个要取补丁的文件和它后面的全部文件都设为 `deferred`。这一条与上一条任一满足即触发，处理相同。要取补丁的文件指不是二进制、改动行数在 1 到 800 之间的文件。
   - `--numstat` 给出 `0 0` 且不是二进制的文件（新增或删除空文件、仅权限变更），不取补丁，不起 git 进程，直接给 `hunks: []`，也不占上一条的 200 个名额。
   - 单行文本超过 2,000 个字符就截断，该行带 `"clipped": true`。
7. **按文件加载**：`GET /api/runs/{id}/diff?file=<path>` 返回同样的外层结构，`files` 里只有这一个文件，带完整的 `hunks`，`totals` 仍是整次运行的合计。
   - `lines` 的总条数超过 20,000 时在行的边界截断，`truncated` 为真。截断后最后一个 hunk 头里的行数可能与实际条数不一致，这一点按现状接受。
   - `file` 必须与改动清单里的某个路径完全相同，否则返回 `400`。这条规则同时保证不能借这个接口读取改动清单以外的文件。
8. **类别与标记**。每个文件有一个类别和零到多个标记：
   - **类别**（三选一，按这个顺序判定）：
     1. 文档与生成物 `docs`：`docs/` 下的文件、`*.md`、锁文件（`package-lock.json`、`*.lock`）、`*.gen.ts`、图片（`.png`、`.jpg`、`.jpeg`、`.gif`、`.webp`、`.svg`、`.ico`）。
     2. 测试 `test`：`tests/` 下的文件、文件名形如 `test_*.py`、`*.test.ts`、`*.test.tsx`。
     3. 其余都是生产代码。
   - **标记**：
     - `review_flagged`（评审点名）：路径出现在本次运行任何一份评审结论的 `blocking_issues[].file` 里。字段 `{ kind, source: "task" | "milestone", id }`，按 `(source, id)` 去重。来源见第 9 条。
     - `reworked`（经历过返修）：任务级为 `{ kind, task_id }`，里程碑级为 `{ kind, milestone_id, round }`，各自按这些字段去重。判定见第 10 条。
     - `core_task`（核心任务）：路径出现在 `tier == "critical"` 的任务的 `task_changes` 里，且类别是生产代码。字段 `{ kind, task_id }`。
   - **`reasons`** 等于全部标记，后面跟一个类别原因：类别是文档时加 `{ kind: "docs" }`，是测试时加 `{ kind: "test" }`；是生产代码且没有任何标记时加 `{ kind: "routine" }`，有标记时不加。
   - **`priority`** 取下列各项里的最小值：有 `review_flagged` 为 1；有 `reworked` 为 2；有 `core_task` 为 3；类别是测试或生产代码为 4；类别是文档为 5。
   - **排序**：`priority` 升序；同级内按改动行数从多到少；再按路径升序。
9. **评审点名的来源**：
   - `milestones.review_json` 与 `tasks.last_review_json`（JSON 对象，取其中的 `blocking_issues`）。
   - 运行目录 `out/` 下每一轮评审的原始产物。文件名用状态库里已知的任务 ID 和里程碑 ID 拼出来匹配：`^<任务ID>_(review|scene_review|scope_review)_\d+(_call_\d+)?\.json$` 与 `^milestone_<里程碑ID>_review_r\d+(_call_\d+)?\.json$`。ID 要先做正则转义。
   - 原始产物是模型的原文回复。读之前先 `stat`：不是普通文件的跳过，大于 1 MiB（1,048,576 字节）的跳过。解析方式：读成文本，调 `schemas.extract_json_object`，从结果里取 `blocking_issues`，逐项只读 `file`。不调 `ReviewVerdict.from_dict`，它对其他字段的严格校验会连带丢掉 `file` 有效的条目。读文件或解析抛出 `OSError`、`UnicodeError`、`SchemaValidationError`、`ValueError` 时跳过这一份，不报错。
   - `file` 是模型自由填写的，比较前先归一化：反斜杠换成正斜杠，去掉开头的 `./`，去掉末尾的 `:<数字>`。评审模型在临时工作树里运行，写出的绝对路径前缀是工作树路径，所以绝对路径按来源剥前缀，依次尝试下面几个，比较时在 Windows 上不分大小写：
     - 任务级评审：该任务的 `tasks.worktree_path`。
     - 里程碑级评审：任一任务 `worktree_path` 的父目录下的 `_ms_<里程碑ID小写>`。引擎里里程碑评审工作树就在这个位置（`engine.py` 里的 `review_wt`）。
     - 仓库根目录。

     剥不掉的绝对路径忽略。归一化后与改动清单里的路径精确比较，对不上就忽略，不做后缀匹配。
   - `nitpicks` 是纯字符串，不参与。
10. **返修的判定**：
    - 任务级：该任务有两条以上 `task_changes` 事件，或有 `task_review_rejected` 事件。不用 `tasks` 表里的计数列，失败后重试会把它们清零。
    - 里程碑级：在里程碑分支 `milestones.branch_name` 存在时，取 `log <start_sha>..refs/heads/<branch> --format=%x00%H%x00%s --name-only -z --no-renames`（前面带第 4 条的全局参数），挑出标题以 `fix(<里程碑ID>): remediation (round ` 开头的提交（字符串前缀比较，不用正则），轮次从标题里解析，这些提交改过的路径算返修。分支不存在时跳过，不报错。
    - 日志的解析不靠内容猜测。输出形如 `\0<sha>\0<标题>\0\n<路径>\0<路径>\0\0<sha>\0<标题>\0…`，每个提交前有一个空记录。按 NUL 切分；遇到空记录且后面还有至少两个记录，就按位置取 SHA 和标题；其余是路径，每个提交的第一个路径去掉一个前导换行。不按「40 或 64 位十六进制」识别提交，文件名也可能长这样。
    - 范围延期整合（标题是 `scope deferral integration`）和人工接手的提交不算返修。
11. **归属**：`task_ids` 取自 `task_changes` 事件，按首次出现的顺序。`milestone_ids` 是这些任务所属的里程碑加上里程碑级返修的里程碑，按里程碑顺序。差异里有、但两者都对不上的文件，两个数组都为空。
12. **只读**：不创建或删除工作树，不改 Git 引用，不新增事件，不改 `runs`、`tasks`、`milestones` 三张表，不写运行目录。`StateStore.get_run` 会顺带清理已死进程留下的执行锁（改 `runs`、`tasks`，写 `executor_recovered` 事件），所以读取运行改用 `_HandoffReadStore(workspace.store).get_run(run_id)`，与 Phase 23 的 `_get_run_handoff` 相同。传给 `run_diff` 的仍是 `workspace.store`，它只调 `get_tasks`、`get_milestones`、`get_events`，这些不清理执行锁。
13. **路由与处理函数**：在 `ROUTES` 里 `_get_run_evidence` 一带加一条 `("GET", re.compile(r"/api/runs/([^/]+)/diff"), "_get_run_diff")`。`_get_run_diff(self, workspace: _RunReadWorkspace, run_id)` 照 `_get_run_evidence` 的写法：运行用第 12 条的方式读取，不存在调 `_send_run_not_found`；查询参数用 `parse_qs(urlsplit(self.path).query, keep_blank_values=True)` 读取，`file` 为空值或出现多次都返回 `400`；不可用抛 `_LineageError("DIFF_UNAVAILABLE", 说明, reason=...)`；非法 `file` 抛 `_BadRequest`。
14. **契约文档**：在 `docs/guided2/session_contract.md` 的「Guided HTTP contract」下新增「Sign-off diff」小节，登记这个接口、`file` 参数、三种 `reason` 和体量保护的数值；在「Launch and lineage」里补一句：修订说明的末尾可以带一个批注块。

### 前端：`SignoffDiffViewer` 与签收页

**既有测试的约束**（复核时逐条对过代码）：

- `GuidedSignOffPanel.test.ts` 钉死了签收页的落点 id（6 个）和 5 个 section id。本期不新增落点，审阅器放在现有的 `#signoff-files` 区块内。
- `i18n.test.ts` 只钉死 `guided.m3` 的顶层分组。新文案挂在 `guided.signOff.diff` 下，要同时改 `interface Messages`、英文、中文三处。中英键对称；英文不含中日韩字符；中文每一条字符串或函数返回值都至少含一个汉字。测试会用 `(2, 3)` 调用每个文案函数，所以文案函数的参数只能是数字或能容忍数字的类型，不能假设是对象。
- `tokensContract.test.ts` 对所有 CSS 生效的规则：
  - 不写十六进制或 `rgb` 颜色，不写裸字号字重，不用 `text-transform: uppercase`。十六进制规则也扫非测试的 TS 与 TSX，代码里不要出现 `'#add'` 这样像颜色的字符串。
  - `--status-passed*` 与 `--status-waiting*` 各有文件白名单，新 CSS 不在其中，不能用。
  - `--fs-badge` 只能用在选择器名含 `badge`、`pill`、`count`、`tag`、`chip`、`status`、`kbd`、`live`、`shortcut` 的规则里。
  - 选择器名里不要出现 `tier`、`handle`、`preset`、`squircle`、`port-tag`、`difficulty` 再配 `--status-*`。
  - `components/guided` 下（包括测试文件）不出现表情符号。
  - 签收页在待终审状态只能有一个 `data-primary` 按钮。审阅器里的按钮都不是主按钮。
- 多处测试用的假客户端没有 `getRunDiff` 方法，签收页相关的测试环境里 `window` 也没有 `localStorage`。下面第 2 条和第 5 条的规定由此而来。
- 新样式放在独立的 `SignoffDiffViewer.css`，不改 `GuidedSignOffPanel.css`。不改 `index.css`，不新增全局令牌。
- 不动 `web/src/i18n/messages.ts` 里的 `SETTINGS_EN` 与 `SETTINGS_ZH` 区域。

1. **API 客户端**（`web/src/api/client.ts`）：新增类型 `RunDiffResponse`、`RunDiffFile`、`RunDiffHunk`、`RunDiffLine`、`RunDiffReason`、`RunDiffMilestone`、`RunDiffTask`，以及 `BatonApiClient.getRunDiff(runId, file?)`。本地模式调 `requestJson`，`file` 用 `encodeURIComponent` 拼进查询串。演示模式返回一个被拒绝的 `ApiError`，状态 409，`code` 为 `DIFF_UNAVAILABLE`，`reason` 为 `demo`。
2. **签收页接线**：`GuidedSignOffPanelProps` 新增可选的 `diffLoader?: (runId: string, file?: string) => Promise<RunDiffResponse>`。加载器成功时返回数据，失败时抛出。
   - `GuidedWorkbench` 挂载签收页时，照旁边的 `rfcLoader` 写：`typeof runClient.getRunDiff === 'function'` 才传。
   - 不传、加载中、加载失败这三种情况，`#signoff-files` 都渲染现在的路径列表。
   - 失败且是 `DIFF_UNAVAILABLE` 时，在列表上方用一句话说明原因。`legacy_run`、`no_result`、`commits_missing` 各一句；`demo` 不显示说明。其他失败显示一句通用说明，说明旁有「重试」按钮，点击重新加载；三种不可用原因不给重试。
   - 加载成功时渲染 `SignoffDiffViewer`，区块标题里的文件数改用 `totals.files`。页面上方的指标数字不变。
   - 没有改动（`files` 为空）时显示一句「本轮没有代码改动」。
3. **新组件 `web/src/components/guided/SignoffDiffViewer.tsx`**：
   - 属性：`diff`、`locale`、`loadFile(path)`（签收页传 `(path) => diffLoader(runId, path)`）、`annotations`（`useSignoffAnnotations` 返回的控制对象，组件只显示和编辑批注，不持有）、`canAnnotate`、可选的 `onOpenPath`。
   - 顶部一行：总计（文件数、增加行数、删除行数）和视图切换。视图切换是两个按钮组成的单选组：「按优先级」与「按任务」，默认按优先级。
   - 按任务视图：按响应里的对照表 `milestones` 分组，里程碑和组内的任务都按对照表的顺序排，不按 ID 猜。一个文件的 `task_ids` 含某个任务时放在这个任务下，属于多个任务时在每个任务下各出现一次。`milestone_ids` 含某个里程碑、但 `task_ids` 里没有这个里程碑的任务的文件，放在该里程碑组内的「里程碑修复」小组。归属对不上对照表里任何里程碑和任务的文件归到最后的「其他改动」。没有文件的里程碑和任务不显示。
   - 分组标题带前缀：里程碑组是「里程碑 M1 · 标题」（英文 `Milestone M1 - title`），任务组是「任务 M1-T1 · 标题」（英文 `Task M1-T1 - title`）。ID 与标题之间中文用 ` · `、英文用 ` - ` 分隔；对照表里标题为空时只显示 ID。原因徽标里的任务和里程碑同样写成「ID · 标题」或 `ID - title`。
   - 文件头：路径、增删行数、原因徽标、折叠开关。每种 `kind` 一个本地化名称，里程碑和轮次写在徽标里。优先级 1 和 2 的文件默认展开，但最多展开前 5 个；其余默认折叠。
   - 文件头保留现有的「打开」和「在资源管理器显示」两个动作；`status` 为 `deleted` 的文件不显示这两个动作。
   - `deferred` 的文件：显示一句说明和「加载完整改动」按钮，点击调 `diffLoader(runId, path)`。加载失败在该文件内显示一句说明，可重试。
   - `truncated` 的文件：在正文末尾显示一句说明，不给按钮。
   - 差异正文：新旧两列行号加一列文本，等宽字体，横向可滚动，不做语法高亮。增加行底色用 `--accent-soft`，删除行底色用 `--status-failed-soft`，行首另有 `+`、`-`，不只靠颜色区分。
   - 二进制文件、没有 hunk 的改动各显示一句说明。
4. **逐行批注**：
   - **开放条件**：只有签收页的 `canRevise` 为真且差异已加载成功时才能批注，这个值作为 `canAnnotate` 传给组件。为假时行号是普通文本，不显示草稿，也不显示批注条数。有批注时，操作栏在条数后面提示「批注只在要求修改时提交，批准合入不会带上它们」。
   - 行号是按钮。增加行和上下文行取新文件行号（`new` 侧），删除行取旧文件行号（`old` 侧）。点击打开该行下方的批注输入框。
   - 多行：按住 Shift 再点同一个 hunk 里同一侧的另一行。批注覆盖的范围是「该侧行号落在起止行号之间的所有行」：`new` 侧包括其间的增加行和上下文行，`old` 侧包括其间的删除行和上下文行。
   - 一条批注的数据：`{ id, path, side, start, end, text, quote }`。`quote` 是覆盖范围内各行的原文，每行带类型前缀（`+`、`-` 或一个空格）；超过 6 行时只留前 6 行，再加一行 `... (N more lines)`。
   - 可以保存、编辑、删除。有批注的行在行号旁有标记，批注显示在对应行的下方。
   - **批注清单**：审阅器底部列出全部批注（路径与行号、原话、删除按钮），不依赖文件是否展开。点一条定位到对应文件。
   - 有批注的 `deferred` 文件在挂载时自动按文件加载，保证批注能显示在行上。
   - **上限与各自的后果**：满 100 条不能再新增；单条超过 2,000 个字符不能保存；编译后的文本超过 40,000 个字符不能提交。三种情况各有一句说明。
5. **本地草稿**（`web/src/components/guided/signoffAnnotations.ts`）：
   - 签收页持有钩子 `useSignoffAnnotations({ runId, headSha, enabled })`，`headSha` 取差异的 `head_sha`，`enabled` 与 `canAnnotate` 是同一个值。
   - 钩子返回的 `annotations` 始终是内存里的清单，`enabled` 为假时也照样返回；`enabled` 只决定是否访问存储，以及增、改、删是否生效。`enabled` 由真变假（例如提交期间页面忙）时批注留在内存里，再变回真时不重新读存储。显示与否由调用方按 `canAnnotate` 决定。
   - 键为 `vibebaton.signoff.annotations.v1:<runId>`，值里带 `head_sha`。读到的 `head_sha` 与当前差异的 `head_sha` 不一致时丢弃草稿。
   - 读取和保存只在 effect 里做，读写都包在 `try/catch` 里。存储不可用时草稿只留在内存里，并显示一句「草稿不会保存到本机」。
   - 没有传 `diffLoader`、差异没加载成功、或 `canRevise` 为假时，完全不访问存储。
   - `clear()` 立即删除存储键并清空内存，不等 effect（页面可能在同一次更新里卸载）；`enabled` 已经变假时也照样删除；批注从未读入过时不碰存储。
   - `onRequestRevision` 成功返回、且返回结果校验通过（`run_id` 是本运行、`status` 为 `SUPERSEDED`）之后调 `clear()`，此时批注已经存进会话；失败或校验不通过不调，请求期间换了运行也不调。
6. **编译成修订说明**（纯函数 `compileLineAnnotations(annotations, fileOrder)`，放在 `signoffAnnotations.ts`，`fileOrder` 传 `diff.files.map(f => f.path)`；同一文件导出 `compiledAnnotationsTooLong(annotations, fileOrder)`，审阅器和签收页都用它判断编译后是否超长）：
   - 输出是确定的 Markdown，标题和标签用英文，因为读它的是模型。按文件在优先级视图里的顺序排，文件内按起始行号排。结果末尾没有换行。
   - 格式（标题以 `Note on` 开头，单行写 `Note on path:120 (new)`，多行写 `Note on path:120-124 (new)`）：
     ````markdown
     ## Line annotations

     ### Note on src/vibebaton/handoff.py:120-124 (new)

     ```diff
     +    wt_path = takeover_worktree_path(repo, root, run_id, milestone_id)
     ```

     ```text
     这里要先校验路径在工作树根目录之内。
     ```
     ````
   - 批注原话原样写入，不改写、不翻译，放在 `text` 围栏里。引用的代码和批注原话各用一道围栏，长度都按其中最长的反引号串再加一个（至少三个），里面的反引号串关不上围栏。
   - 原话放进围栏的理由：子运行 RFC 要提取验收条目（`evidence.acceptance_criteria`）和验收命令（`rfc_checker.extract_verification_commands`），两者都按标题切分章节、跳过围栏里的行。原话不加围栏时，用户在批注里写的 `## Verification & Acceptance Criteria`、编号列表、```bash 围栏会变成新的验收条目和验收命令。放进 `text` 围栏后这些行不再被扫到，`text` 围栏落在验收章节里也不提取命令。
   - 标题加 `Note on` 前缀的理由：两个提取函数按标题文字的开头认章节。不加前缀时，路径以 `acceptance`、`verification`、`test`、`tests`、`testing`、`验收` 开头的批注标题会被读成验收章节的标题；路径在这些词之后紧跟 `:`、`：`、`-`、`—`、`–` 之一时（如 `test-utils/a.py`、`验收-报告.md`），标题的其余文字还会被当成验收章节的一行，蓝图验收章节的最后一条编号条目后面没有空行就接下一个标题时，这行字会被并进那条验收条目。以 `Note on` 开头的标题不匹配任何章节。
   - 标题用二级。修订运行的 RFC 是「原 RFC + Requested changes + 修订说明」，而修订说明里本来就含整份改写后的蓝图；批注块用二级标题排在最后：`## Line annotations` 结束蓝图的最后一节；每条批注的标题以 `Note on` 开头，不会被读成任何章节；原话与引用都在围栏里。
7. **修订链路**（`GuidedSignOffPanel.tsx`、`GuidedWorkbench.tsx`）：
   - 现状：签收页的 `requestRevision` 不直接调用 `request-changes`。它调 `onRequestRevision({ runId, prior_rfc, requested_changes })`，由 `GuidedWorkbench.stopAndReplan` 把内容存进会话的 `brainstorm.guided_revision` 并回到蓝图页；用户重新发车时，`startReplannedRevision` 里的 `revisionNote` 把「修改意见」和「Revised blueprint」拼成 `note` 再调 `requestChanges`。
   - 要改的三处类型：`SignOffRevisionContext` 新增可选的 `line_annotations?: string`；`GuidedWorkbench` 里挂载签收页的那个内联回调把它转发下去；`stopAndReplan` 的形参类型同样新增。
   - 签收页：有批注时，操作栏显示批注条数；「提交修改意见」在总体意见非空或有批注时可用。总体意见为空而有批注时，`requested_changes` 取固定的英文句子 `Apply the line annotations below.`。
   - `stopAndReplan`：`guided_revision` 里的 `requested_changes` 只存总体意见，批注单独存在 `line_annotations` 里；`guided_input` 取「总体意见 + 空行 + 批注块」，让蓝图页改写蓝图时也能看到批注。
   - `revisionNote`：在现有两段之后追加第三段 `line_annotations`（原样，不裁剪），三段用空行连接，空段略过。
   - **兼容性**：没有批注时，回调参数、`guided_revision` 的 JSON 都不带 `line_annotations` 这个键（不是空字符串，也不是 `null`），`guided_input` 和 `revisionNote` 的结果与现在完全相同。`startReplannedRevision` 的恢复逻辑靠 `event.message === revisionNote(session)` 匹配，两边用同一个函数，加了批注之后仍然成立。
   - `request-changes` 接口和 `_request_changes` 不改。批注随 `note` 写进子运行的 `revisions.md`，也会进入子运行的 RFC 正文。
8. **界面文案**：先自己写一版，再按既有约定请 Gemini 文案顾问过一遍，核实后采纳。

### 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. `GET /api/runs/{id}/diff` 只读：调用前后 Git 引用、工作树列表、事件数都不变，`runs`、`tasks`、`milestones` 三张表不变。
2. `file` 参数只能取改动清单里的路径，不能借它读到任何其他文件。
3. 默认响应的体量有上限：内联文件的改动行数合计不超过 6,000，内联取补丁的文件不超过 200 个，单行不超过 2,000 个字符。
4. 不传 `diffLoader` 时签收页的渲染与现在一致；没有批注时，传给修订链路的对象不多出任何键，修订说明的字符串与现在完全相同。
5. 批注的路径、行号、引用的代码和原话，一字不差地出现在子运行的 `revisions.md` 里。
6. 带批注块的修订说明不改变子运行 RFC 里验收命令和验收条目的提取结果。
7. 新模块不直接调用 `subprocess`，不从 `web_server` 导入。
8. 既有测试全部通过。既有测试文件原则上不改；如果某条钉死的测试非改不可，先停下来向宿主说明理由。

**只需接受（不算缺陷）**：

1. 没有 `start_sha` 的旧运行不提供差异，签收页说明原因并保留原来的路径列表。
2. 里程碑分支被清理后，里程碑级的返修标不出来。范围延期整合和人工接手的提交不算返修。
3. 改名显示为一删一增。
4. 批注草稿只存在当前浏览器里，清除浏览器数据会丢。
5. 只看本轮运行的增量，不提供整条谱系的累计差异。
6. 不做语法高亮，不做并排对比视图。
7. 蓝图页的输入框里预填了批注，用户在那里删改不会改变修订说明末尾追加的批注原文。
8. 未批准之前工作区不在 `result_sha` 上，文件头的「打开」看到的是工作区里的文件，不一定是差异里的内容。这是现状。
9. 按文件加载被截断时，最后一个 hunk 头里的行数可能与实际条数不一致。
10. 本地存储不可用时批注只在签收页的内存里。提交修改意见期间宿主会卸载签收页，提交失败后重新挂载的签收页读不回这些批注，要重新写。
11. 批注标题里的路径如果含有 `concurrency`、`boundar`、`guarantee` 这类字样，`rfc_checker.extract_boundary_sections` 会把这一条批注当成边界小节的一部分交给里程碑评审。这只是多给了评审一段上下文，不影响验收命令和验收条目。
12. 提交修订在停止请求发出之前失败时，页面回到签收页但不显示失败原因。这是本期之前就有的行为。

## Milestones

### M1: 后端差异模块与只读接口

- **范围**：新增 `src/vibebaton/signoff_diff.py`、`tests/test_signoff_diff.py`、`tests/test_signoff_diff_api.py`；修改 `src/vibebaton/web_server.py`（一条路由、一个处理函数）、`docs/guided2/session_contract.md`。
- **交付**：清单与补丁的解析、类别与标记、排序、体量保护、按文件加载、三种不可用原因、空差异。
- **验证**：
  - `python scripts/run_tests_parallel.py test_signoff_diff test_signoff_diff_api test_web_server test_no_console_window test_evidence`
  - 里程碑结束时在干净工作树里跑 `python scripts/run_tests_parallel.py`。

### M2: 差异审阅器与逐行批注

- **范围**：新增 `SignoffDiffViewer.tsx`、`SignoffDiffViewer.css`、`SignoffDiffViewer.test.ts`、`signoffAnnotations.ts`、`signoffAnnotations.test.ts`；修改 `web/src/api/client.ts`、`web/src/i18n/messages.ts`（只动 `guided.signOff`）。
- **交付**：两种视图、原因徽标、折叠与按需加载、行号选择、批注的增删改、批注清单、本地草稿、三种上限提示、编译函数。本里程碑的组件以属性接收数据，不接签收页。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`。

### M3: 接入签收页与修订链路

- **范围**：修改 `GuidedSignOffPanel.tsx`、`GuidedWorkbench.tsx` 及各自的测试文件（只新增用例），以及 `signoffAnnotations.ts`、`signoffAnnotations.test.ts`、`web/src/i18n/messages.ts`；`signoffAnnotations.test.ts` 是本期 M2 新增的测试，因编译格式变更而调整；新增一条后端测试覆盖必须保证第 5、6 条，它与 `signoffAnnotations.test.ts` 共用 `tests/fixtures/signoff_annotations/` 下的编译格式夹具（前端读取时把 CRLF 统一成 LF；`.gitattributes` 被 `tests/test_studio_locations.py` 钉死为一行，不能为夹具加规则）。
- **交付**：`diffLoader` 接线与三种退回情形、批注条数、提交条件、`line_annotations` 贯穿 `stopAndReplan` 与 `revisionNote`、成功后清草稿、界面文案定稿。
- **验证**：M2 的三条前端命令；干净工作树里的 Python 全量；浏览器走查（验收第 9 条）。

## Verification & Acceptance Criteria

1. **差异正确**：在测试用的 Git 仓库里造一次运行，含新增、修改、删除各一个文件，一个二进制文件，一个带 CRLF 行尾的文件，一个路径含空格和中文的文件。`GET /api/runs/{id}/diff` 返回的状态、增删行数、每行的新旧行号与 `git diff` 的结果一致；CRLF 文件的每行文本末尾没有 `\r`；中文路径原样返回。
   - 路径含方括号的文件（如 `src/[id].tsx`，旁边另有 `src/i.tsx`）只返回自己的内容。
   - 文件变成符号链接或反过来时，删除行和新增行都在。
   - 仓库配置打开 `diff.suppressBlankEmpty` 时，空的上下文行和后面各行的行号不错位。
   - 默认响应和按文件加载的响应都带 `milestones`，没有任务的里程碑 `tasks` 为空数组。
2. **只读**：调用前后 `git for-each-ref`、`git worktree list` 的输出和事件数完全相同。状态库里有已死进程留下的执行锁时，调用前后锁、事件数和 `runs`、`tasks`、`milestones` 三张表都不变。
3. **不可用与空差异**：三种不可用情况各返回 `409 DIFF_UNAVAILABLE` 和对应的 `reason`，两个 SHA 都没有时是 `legacy_run`，仓库目录不存在时是 `commits_missing`；运行不存在返回 `404`；两个提交的树相同时返回 `200` 且 `files` 为空。
4. **类别、标记与排序**：
   - 夹具里五级文件各一个，返回顺序为 1 到 5 级。
   - 被评审点名的文档排第一级，`reasons` 是 `review_flagged` 加 `docs`。
   - 核心任务的测试文件排第四级，`reasons` 只有 `test`。
   - 评审产物里的 `file` 写成 `./src/x.py`、`src\x.py`、`src/x.py:12` 都能对上 `src/x.py`；内容损坏的产物被跳过。
   - 评审产物里的 `file` 写成任务工作树或里程碑评审工作树下的绝对路径能对上，盘符大小写不同也能对上；另一个目录下同名文件的绝对路径对不上。
   - 大于 1 MiB 或不是普通文件的评审产物被跳过，恰好 1 MiB 的照常读取。
   - 文件名带 `_call_2` 后缀的产物被读到；`M1-T2_scope_review_1.json` 归到任务 `M1-T2`。
   - 里程碑分支不存在时不报错，只是少了里程碑级返修。
   - 返修提交里有一个文件名是 40 位十六进制字符的文件时，它和它之后的路径都归到这个提交。
   - 同一文件同时有任务级和里程碑级返修时，`reasons` 里任务级在前。
   - `payload_json` 为空、不是合法 JSON 或不是对象的事件被跳过，接口不返回 `500`。
5. **体量保护**：
   - 一个改动 900 行的文件在默认响应里 `deferred` 为真、`hunks` 为 `null`，带 `file` 参数能取到完整内容。
   - 恰好 800 行的文件内联，801 行的 `deferred`。
   - 多个文件累计超过 6,000 行时，从会超出的那个文件起全部 `deferred`；累计恰好 6,000 行时全部内联。
   - 第 201 个要取补丁的文件 `deferred`；`--numstat` 为 `0 0` 的文件 `hunks` 为空数组，不起 git 进程，也不占 200 个名额。
   - 超过 2,000 字符的行被截断并带 `clipped`，恰好 2,000 字符的不截断；超过 20,000 条的按文件加载带 `truncated`。
   - `file` 传改动清单以外的路径（包括 `../` 形式、绝对路径和大小写变体）或空值返回 `400`。
6. **审阅器**：
   - 两种视图都能渲染；按任务视图里的里程碑和任务按对照表的顺序排，分组标题带「里程碑」「任务」前缀；多任务文件在每个任务下出现；只有里程碑归属的文件在「里程碑修复」下；归属对不上对照表的在「其他改动」下；没有文件的里程碑和任务不显示。
   - 优先级 1、2 的文件默认展开且不超过 5 个。
   - 点击行号能添加批注，Shift 点击能选多行，`quote` 带类型前缀。
   - 满 100 条时不能新增，单条超长不能保存，编译后超长不能提交，三种情况各有说明。
   - `canRevise` 为假时行号不是按钮，也不访问本地存储。
   - 本地存储不可用时组件照常渲染，并显示草稿不会保存的说明。
7. **签收页接线**：不传 `diffLoader`、加载中、加载失败都渲染原来的路径列表；三种 `reason` 各有对应的说明；空差异显示「本轮没有代码改动」。
8. **修订链路**：
   - 带两条批注点「要求修改」后，会话里的 `guided_revision` 含 `line_annotations`，其中的 `requested_changes` 不含批注；重新发车时 `requestChanges` 收到的 `note` 以编译后的批注块结尾。
   - 不加批注走同样的流程：回调参数和 `guided_revision` 都没有 `line_annotations` 这个键，`note` 与本期之前完全相同。
   - 后端测试：把带批注块的 `note` 交给 `_request_changes`，子运行的 `revisions.md` 里能逐字找到批注的路径、行号、引用代码和原话；子运行 RFC 提取出的验收命令和验收条目与不带批注时相同，批注原话里含 `## Verification & Acceptance Criteria`、`- ` 列表、```bash 围栏和编号列表、批注落在 `tests/` 下的文件时也相同。
   - 修订蓝图的验收章节最后一条后面不空行就接下一个标题、批注路径以 `test-`、`验收-` 开头时，子运行 RFC 提取出的验收条目与验收命令与不带批注时相同。
9. **浏览器走查**：在本机 Studio 打开一次已完成的谱系运行的签收页，确认差异能显示、两种视图能切换、中英文界面都正常、深浅两种主题下增删行都能分辨。再用一次待终审的运行确认能添加和删除批注、刷新后草稿还在。
10. **全量门禁**：
    ```bash
    python scripts/run_tests_parallel.py
    npm --prefix web test
    npm --prefix web run typecheck
    npm --prefix web run build -- --configLoader runner
    ```
    Python 全量在干净的工作树里跑。

## 已自行拍板的决策（待用户复核）

1. **差异范围取本轮运行的增量**，不做整条谱系的累计差异。理由：签收的对象就是这一轮；累计差异可以以后加一个切换。
2. **审阅器放在现有的 `#signoff-files` 区块里**，不新增页面落点。理由：落点 id 被三处测试和一个生成文件钉死，新增要同时改 `studio_locations.py` 及其生成物，收益不大。
3. **评审点名的来源包含每一轮评审的原始产物**，解析不出来就跳过。理由：运行能走到签收，最后一次评审必然是通过的，只看最后一次就永远标不出「曾被点名」。
4. **里程碑级返修从里程碑分支上的修复提交取**，分支不在就不标。理由：引擎内部的合入都是 squash，运行分支上没有这些提交；为此去改引擎记录文件清单超出了本期范围。
5. **任务级返修用事件判断**，不用 `tasks` 表里的计数。理由：失败后重试会把计数清零。
6. **批注编译结果用英文标题**，批注原话不动。理由：读它的是规划和执行模型。
7. **只有批注、没有总体意见时也能提交**，总体意见用一句固定的英文代替。理由：逐行批注本身已经是完整的修改要求。
8. **批注同时进入蓝图页的输入和修订说明的末尾**。理由：前者让改写蓝图时能参考，后者保证原文不经模型改写就到达修订运行。代价是「只需接受」第 7 条。
9. **只在能发起修订时开放批注**。理由：提交不了的批注没有去处。
10. **增加行用 `--accent-soft`、删除行用 `--status-failed-soft`**，不新增全局令牌。理由：通过状态和等待状态的颜色令牌有文件白名单，改 `index.css` 会碰到别的会话未提交的改动。
11. **体量数值**：单文件 800 行内联、默认响应共 6,000 行、按文件加载 20,000 条、单行 2,000 字符；批注 100 条、每条 2,000 字符、编译后 40,000 字符。理由：让默认响应保持在几百 KB 以内，批注总量远小于会话文档的 2 MiB 上限。
12. **不做语法高亮和并排视图**。理由：前端没有相关依赖，引入会明显增加体积和工作量，先把审阅和批注做通。
13. **接口响应带一份里程碑与任务的对照表**，审阅器按它分组，不从任务编号推断。理由：任务编号是自由字符串，推断会分错组。
14. **批注原话和引用的代码都放进围栏，批注标题以 `Note on` 开头**。理由：实测不加保护时，原话里的标题、列表、命令块和某些路径会被子运行 RFC 的验收条目与验收命令提取函数当真。
15. **界面文案经 Gemini 顾问复核**：12 条文案建议全部采纳；交互建议采纳「提示批准合入不带批注」（用一句说明，不弹确认框）；不采纳「跨改动段多选时的即时提示」和「总字数进度条」。理由：后两项会增加界面元素，而静态说明和超限提示已经覆盖。
