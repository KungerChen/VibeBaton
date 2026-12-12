# Phase 26 云端施工交接（2026-12-11 夜，太平洋时间）

这份文件给接手的人或对话看：现在做到哪、还差什么、怎么验证、下一步做什么。文末有一段可以直接复制的开工提示词。

规范是 [.baton/00_RFC.md](../.baton/00_RFC.md)（Phase 26「运行中模型调用的实时输出与阻塞计数」），立项提交 `90bc079`。

## 背景

- 本机的宿主会话在 2026-12-11 22:25 前后派了后端 M1 和前端 M2 两个实现代理，约 7 分钟后撞上 5 小时用量上限，两个代理都没来得及提交。本机工作树 `D:\Projects\VibeBaton-p26`（分支 `feat/p26-live-output`）和 `D:\Projects\VibeBaton-p26-web`（分支 `feat/p26-live-output-web`）里可能留有未提交的半成品。
- 云端会话从 GitHub 上的 `90bc079` 重新实现了 M1 和 M2。**云端没有用到本机那两个工作树里的任何东西**，分支名加了 `-cloud` 后缀，避免撞名。
- 本机会话在上限重置后如果继续在本机工作树施工，两边会各做一份。**先决定用哪一份，再继续。**

## 分支（都已推到 GitHub，都没有合进 main）

| 分支 | 内容 | 顶端提交 |
| --- | --- | --- |
| `feat/p26-live-output-cloud` | 后端 M1（三个提交） | `9133784` |
| `feat/p26-live-output-web-cloud` | 前端 M2（四个提交） | `766d11b` |
| `feat/p26-integration-cloud` | 上面两个合在一起，加这份交接、两个待定补丁、LOG | 看 `git log -1` |

## 做完了什么

**后端（已提交）**

- `cli_runner.py`：`run_provider_cli` 与 `invoke_provider` 的 `live_file` 参数。stdout 旁路写文件，16 MiB 上限，写失败不影响调用。
- 新模块 `live_output.py`：`render_line`（AGY、Codex、Claude、通用四套整理规则）、`read_chunk`（按字节偏移读取，256 KiB 窗口）。
- `web_server.py`：`GET /api/runs/{id}/live-output`，只读。
- 新模块 `blocking.py`：`blocked_scope`。`report.derive_inbox` 给每个收件箱项加 `blocked`，顺序不变。
- `docs/guided2/session_contract.md` 新增「Live output」小节（只写了已提交的部分）。
- 测试：`tests/test_live_output.py`、`tests/test_live_output_api.py`、`tests/test_blocking.py`。

**前端（已提交）**

- `client.ts`：`LiveOutputChunk`、`getRunLiveOutput`、快照的 `decision_blocking`、收件箱项的 `blocked`、演示模式的空结果。
- 新组件 `LiveCallOutput.tsx` 及样式和测试：2 秒轮询、同一时刻一个请求、追加、重置、新调用、400,000 字符上限、贴底与「回到最新」、原始输出开关、各状态的一句说明。
- `GuidedWorkbench.tsx`：任务抽屉（`RUNNING`、`REVIEWING`）和里程碑抽屉（`RUNNING`）接入。
- `BottomDock.tsx`：终端页签的可选加载属性。
- `i18n/blockedScope.ts`：阻塞计数的一句话；`DecisionInbox`、`RunDecisionPanel`、`GuidedDecisionModal` 三处显示。
- `messages.ts`：`guided.liveOutput.*` 十条文案和 `blockedScope`，中英文。

## 没做完的，按重要程度排

### 1. 两处实现要改钉死的既有测试，停下来等用户决定（阻断：不做这一步功能不通）

RFC 第 10 条规定：钉死的既有测试非改不可时先停下来说明。下面两处都属于这种情况，实现已写好并验证过，以补丁形式放在 `docs/p26_cloud_handoff/`，**没有应用**。

| 补丁 | 实现了什么 | 要改的既有断言 |
| --- | --- | --- |
| `p26_engine_wiring.patch` | `engine._dispatch_provider` 的接线：派发前删旧文件，CLI 调用传 `live_file`，成功后删文件。**不应用它，真实运行不会写出任何实时文件。** | `tests/test_http_provider_engine.py` 的 `test_cli_dispatch_preserves_runner_arguments_and_audit_payload` 断言了传给 `run_provider_cli` 的完整参数，要加一个 `live_file=…` |
| `p26_decision_blocking_snapshot.patch` | 运行快照的顶层字段 `decision_blocking`。**不应用它，决策卡和任务决策里不显示阻塞计数**（收件箱不受影响）。 | `tests/test_web_server.py` 两处、`tests/test_limits_api.py` 一处、`tests/test_human_interventions_display.py` 一处断言了快照的完整键集合，要各加一个 `"decision_blocking"` |

两个补丁互不依赖。除了上面五处断言，不改任何既有测试。补丁里还带着各自的新测试（`LiveEngineWiringTests` 7 条、快照的 2 条）和契约文档里对应的句子。

用户同意后：

```bash
git apply docs/p26_cloud_handoff/p26_engine_wiring.patch docs/p26_cloud_handoff/p26_decision_blocking_snapshot.patch
python scripts/run_tests_parallel.py --keep-going
git add -A && git commit   # 说明里写清改了哪五处既有断言和原因
```

云端实测（两个补丁都应用后的后端树）：225 个模块、3,027 项，失败的 4 个模块与 `main` 在同一台 Linux 机器上的基线完全相同，没有新增失败。

### 2. 两份真实样例夹具不在 GitHub 上

`tests/fixtures/live_output/claude_stream.jsonl` 和 `agy_stream.jsonl` 只在本机后端工作树里（未跟踪），原件在本机 scratchpad 的 `p26_samples/fixtures/`。云端没有编造它们。

- `tests/test_live_output.py` 的 `RealSampleTests` 两条用例读这两个路径，文件不在时**跳过**并说明原因。
- 把两个文件复制到 `tests/fixtures/live_output/` 并提交后，这两条会自动跑。**Claude 和 AGY 的整理规则目前只用按 RFC 文字构造的事件测过，没有见过真实输出**；AGY 工具步骤的字段位置（`step_update.tool_name`、`step_update.tool_info.parameters`）是按 RFC 文字理解的，要先拿真实样例核对。

### 3. 没在 Windows 上跑过

云端是 Linux、Python 3.13。Windows 相关的行为（追加写的文件能被别的进程同时读、关闭后能删除、硬超时那条测试）没有实测。合入前要在本机干净工作树里跑一遍全量和前端三条命令。

### 4. 浏览器走查没做（验收第 8 条）

云端没有浏览器。底坞里实时输出区域的高度是否撑得起来（只让文字区滚动）没有眼见为实，走查时重点看。

### 5. 没做的流程项

- 两边的代码审查（原计划各由 Fable 5.2 Medium 做一轮）。
- 文案的 Gemini 顾问复核。底坞已有的那句「（非实时）」现在不完全准确，留给文案复核。
- README 没动，等用户确认本期有效后再写（Phase 24、25、26 和门禁提速都还没写进去）。

## 与 RFC 不同或 RFC 没说到的地方

后端：

- `call`、`offset` 超过 18 位数字返回 400（避免 `int()` 的位数限制变成 500）；空的 `target=` 返回 400；负数的 `call` 返回 404。
- Codex `file_change` 的路径用「逗号加空格」连接。AGY 的 `[error] <status>` 截断到 500 字符。
- 16 MiB 上限把删不掉的旧文件里已有的字节也算进去。`MAX_LIVE_OUTPUT_BYTES` 放在 `live_output.py`，`cli_runner` 从那里导入。
- （补丁里）没有 `role_completed` 的调用（`record_role=False`）成功后也删文件。

前端：

- 一次结果没到末尾且偏移前进了，就立即取下一段，不等 2 秒（仍然同一时刻只有一个请求）。想回到严格 2 秒，删掉 `createLiveOutputPoller` 里标着 "read on at once to catch up" 的那一行。
- 第一次成功取到结果之前什么都不渲染，所以没有这个接口的服务端下抽屉与现在一样。
- 调用跑的时候一直没有输出、结束后文件消失：显示「这次调用已结束」，不显示「没有实时输出」。
- 离开终端页签或收起底坞会取消对实时调用的选中，再点开重新询问。
- 底坞点开在跑的调用时，偏移 0 会被读两次（底坞问一次，组件自己再取一次）。
- 标题下多了一行「角色 · 模型」，用的是已有的格式化函数，没有新文案。

## 验证方式（可以亲手跑）

在 `feat/p26-integration-cloud` 的干净检出里：

```bash
# 后端：本期新增的三个模块加 RFC 点名的六个
python scripts/run_tests_parallel.py test_live_output test_live_output_api test_blocking test_cli_usage_billing test_no_console_window test_web_server test_scene_mode_engine test_limits_api test_approval_policy_resolve_api
# 后端全量
python scripts/run_tests_parallel.py --keep-going
# 前端（在 web/ 下；node_modules 是只读联接时构建要带 --configLoader runner）
npm test
npm run typecheck
npm run build -- --configLoader runner
```

云端实测结果（Linux，Python 3.13，Node 22）：

- 上面第一条（后端分支 `9133784`）：9 个模块 254 项，全部通过，跳过 6 项（其中 2 项是缺真实夹具）。
- 后端全量（后端分支 `9133784`）：225 个模块 3,018 项，4 个模块失败。同一台机器上 `main`（`90bc079`）的基线是 222 个模块 2,947 项，失败的是同样 4 个模块、同样的用例：`test_desktop_app`、`test_runtime_exclude`、`test_web_fullstack`、`test_win32_no_window`。它们依赖 Windows 或已构建的前端，不是本期带来的。
- 前端（前端分支 `766d11b`）：基线 176 个文件 2,691 项；现在 178 个文件 2,773 项，全部通过；`tsc --noEmit` 无错误；构建成功。

人眼验证（应用两个补丁之后才有意义）：起 Studio，跑一次用 Codex 的任务，点开运行中的任务，抽屉里应当看到文字持续增加；运行停在决策时，决策卡和收件箱里应当有一句「卡住本里程碑 N 个任务，后面还有…」。

## 下一步

1. 用户决定是否改那五处钉死的断言。同意就应用两个补丁、跑全量、提交。
2. 把两份真实夹具从本机复制进来并提交，跑 `test_live_output`，按结果修整理规则。
3. 在 Windows 本机干净工作树里跑全量门禁四条。
4. 代码审查、文案复核、浏览器走查（验收第 8 条）。
5. 用户复核后合入 `main`，更新 LOG 的状态；README 等用户确认后再改。

## 可复制的开工提示词

```text
接手 VibeBaton Phase 26（运行中模型调用的实时输出与阻塞计数）的收尾。

先读：仓库分支 feat/p26-integration-cloud 上的 docs/P26_CLOUD_HANDOFF.md（交接全文）、.baton/00_RFC.md（规范）、AGENTS.md（怎么跑测试）、LOG.md 里的 20261211-232051-p26-cloud-takeover。

现状：后端 M1 和前端 M2 已在云端实现并推到 feat/p26-live-output-cloud、feat/p26-live-output-web-cloud，合并在 feat/p26-integration-cloud，都没有合进 main。本机 D:\Projects\VibeBaton-p26 和 D:\Projects\VibeBaton-p26-web 里可能有上一个会话没提交的半成品，不要和云端这份混用；以云端分支为准，除非我另说。

按顺序做：
1. 从 origin/feat/p26-integration-cloud 开一个新工作树继续，不在主工作区直接改。
2. 问我是否同意改五处钉死的既有断言（见交接文件「没做完的」第 1 条）。我同意后应用 docs/p26_cloud_handoff/ 下的两个补丁，跑全量，提交。我没同意之前不要应用。
3. 把本机 D:\Projects\VibeBaton-p26\tests\fixtures\live_output\ 下的 claude_stream.jsonl 和 agy_stream.jsonl 复制到新工作树的同一路径并提交（不要改内容），跑 test_live_output；RealSampleTests 两条如果失败，按真实样例修 live_output.py 的整理规则，不要改样例。
4. 在 Windows 上跑全量门禁：python scripts/run_tests_parallel.py；web/ 下 npm test、npm run typecheck、npm run build -- --configLoader runner。
5. 做 RFC 验收第 8 条的浏览器走查，重点看底坞终端页签里实时输出区域的滚动。
6. 每一步的结果记进 LOG.md 并更新 LOG-INDEX.md。

界限：不推 main、不合并，合并前先问我；不改默认命令模板（baton.example.toml、presets/cli_registry.json、.baton/baton.toml）；既有测试文件只加用例；不运行任何模型命令行，测试只用替身子进程；README 等我确认本期有效后再改；SPEC 不动。
收尾要给出实际跑出来的测试数字和我可以亲手验证的步骤。
```
