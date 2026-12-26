# Phase 32 收口交接（2026-12-19）

## 一、要做什么

Phase 32 合入 `main` 之前，把它新增的超长生产代码拆小，让它通过代码量检查。只搬代码，不改功能，不删测试。做完交回跑 Phase 32 的宿主会话，由它终审并合入。你不合入 `main`，也不推送。

## 二、背景

- Phase 32（自动升级与专精修复）的 7 个里程碑都已通过。运行 `run-20261215-160025-fae59cf61f41470387979cb58f55bd1d` 停在 `READY_FOR_FINAL_GATE`，等待终审。
- 用户 2026-12-19 决定合入前先收口，见[三方会审决议](TRI_REVIEW_DECISIONS_20261218.md)第六节第 16 条。依据是代码量检查的实测（相对起点 `6185cf0d`）：
  - 生产加测试净增 +36,798 行；
  - `review_repair.py` 2,586 行、`cli_runner.py` 1,877 行、`evidence.py` 1,504 行，单文件上限 1,500 行；
  - `engine.py` 净增 +3,516 行。
- 用户的取舍：
  - `engine.py` 只搬新增的方法，净增上限 +1,000；
  - 测试不动；
  - 总量预算 +37,000，比现状 +36,798 多留约 200 行，给新模块的导入和文件头；
  - 终审与合入交回原会话。

## 三、起点与分支

- 起点是 Phase 32 运行分支 `baton/runs/run-20261215-160025-fae59cf61f41470387979cb58f55bd1d` 的当前提交，写本文时是 `47a6d9dd`。开工前用 `git rev-parse` 确认；如果变了，以新提交为准，并告诉用户。
- 按 `AGENTS.md`，在独立工作树新建分支 `chore/p32-closeout`，不在主工作区改。跑全量回归前先为 `web/node_modules` 建目录联接。
- `C:\Users\A\.codex\worktrees\vb-p32\VibeBaton` 里的运行属于另一个会话。不要在那里执行会改变运行状态的命令，例如 `baton run`、恢复或终审。

## 四、要改的四个文件

1. **`src/vibebaton/engine.py`**（4,211 → 7,727 行）
   - 把 Phase 32 新增的部分整块搬到新模块，例如 `engine_repair.py`，用 mixin 类让 `OrchestrationEngine` 继承：
     - `OrchestrationEngine` 的 45 个新方法；
     - 11 个新增的模块级类和函数；
     - 两部分合计约 2,500 行。
   - 17 个原有方法里新加的 832 行不动，例如 `_execute_task`、`_dispatch_provider`、`_invoke_role`。
   - 目标：相对 `6185cf0d` 净增 ≤ +1,000。
   - 新方法清单（在起点提交上重算一次，以实际为准）：

     ```powershell
     python -c "import ast, subprocess; s = lambda r: {n.name for c in ast.parse(subprocess.check_output(['git', 'show', r + ':src/vibebaton/engine.py']).decode()).body if isinstance(c, ast.ClassDef) and c.name == 'OrchestrationEngine' for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}; print(sorted(s('47a6d9dd') - s('6185cf0d')))"
     ```

     写本文时的结果：`_accepted_pass`、`_check_repair_control`、`_finish_v1_task`、`_initial_candidate_review`、`_integrate_milestone`、`_integrated_candidate`、`_invoke_repair_targets`、`_invoke_review_call`、`_launch_repair_authorization`、`_milestone_targets`、`_open_retry_cycle`、`_publish_candidate`、`_queue_returned_review`、`_raise_review_auth`、`_read_repair_receipt`、`_recheck_merge`、`_recover_milestone_merge`、`_recovered_review`、`_repair_domain`、`_repair_plan`、`_repair_provider_states`、`_repair_review_data`、`_repair_review_notes`、`_repair_route`、`_repair_snapshots`、`_repair_v1_task_round`、`_restart_v1_task`、`_retired_gate_checkout`、`_review_history`、`_review_milestone_candidate`、`_review_template`、`_review_workspace`、`_run_v1_review`、`_saved_review_template`、`_seal_repair`、`_stop_repair_budget`、`_task_regression`、`_task_target_allowed`、`_verify_handoff_task`、`_voided_heal_calls`、`invoke_repair`、`preview_repair`、`repair_scope`、`run_scoped_repair`、`validate_candidate`。

     新增的模块级定义：`RepairGateFailed`、`RepairStopped`、`_RepairCall`、`_ReviewCall`、`_ReviewWaiting`、`_WriterChanged`、`_active_pin`、`_retained_repair_seat`、`_within_launch`、`prepare_candidate_merge`、`task_review_duty`。它们若被外部按 `vibebaton.engine.X` 导入，原模块要保留同名转出。
2. **`src/vibebaton/review_repair.py`**（2,586 行，126 个顶层定义）：按内聚的几组拆成几个模块，每个 ≤ 1,500 行，例如状态与协议、选题与决策、回归证明、修复产物。`review_repair` 保留为对外入口并转出原有名字，现有的 `from .review_repair import …` 不用改。测试里没有按模块路径替换它的地方，是四个文件里最容易拆的。
3. **`src/vibebaton/cli_runner.py`**（1,401 → 1,877 行）：把 Phase 32 新增的复审辅助函数搬到新模块，降到 ≤ 1,500。这些函数包括 `_review_transport_failure`、`review_template_error`、`_review_documents`、`_final_review_text`、`_review_source`、`_plain_diagnostics`、`_review_text`、`_finished_answer` 等。
4. **`src/vibebaton/evidence.py`**（787 → 1,504 行）：把新增的修复证据部分搬到新模块，降到 ≤ 1,500。这部分包括 `build_repair_material`、`ReviewEvidence`、`ReviewSample`、`_repair_sections` 等。

新模块每个 ≤ 1,500 行，只用标准库，`tests/test_stdlib_only.py` 会检查。

## 五、必须遵守

- **只搬，不改。** 不改逻辑，不加功能，不删测试，测试文件原则上不改。确实要改的（例如替换目标的模块路径）在报告里逐条写明原因。
- **测试里的替换不能失效。**
  - 测试按 `vibebaton.engine.X` 替换函数的地方很多：`patch("vibebaton.engine.X")` 124 处，`patch.object(engine, …)` 12 处。被替换最多的是 `run_provider_cli`（46 处）、`run_gate_suite`（19）、`invoke_provider`（18）、`pricing`（17）、`_invoke_role`（7）。
  - 搬走的代码如果在新模块顶部直接 `from .cli_runner import run_provider_cli` 再调用，测试的替换就不生效，可能真的去调用外部命令行工具。
  - 新模块用到这些名字时，一律在调用时经由 `vibebaton.engine` 取，例如函数内先 `from . import engine as _engine`，再 `_engine.run_provider_cli(...)`；或者改成调用 `self` 上的方法。
  - `cli_runner` 同理：`patch("vibebaton.cli_runner.X")` 32 处、`patch.object(cli_runner, …)` 21 处。搬函数前先在测试里查它本身、以及它调用的名字有没有被替换，被替换的优先留在原文件。`evidence` 有 4 处，`review_repair` 没有。
- **新模块要进安装包。** 分发测试 `tests/test_repair_distribution.py`（AC36）会比较源码、wheel 和种子运行器，确认新模块被打进了包。
- **不碰主线。** 不合入 `main`，不推送，不改 Phase 32 运行分支本身。收口提交在你自己的分支上。
- **超出范围先停下。** 遇到本文没覆盖的情况，或者需要改逻辑、改测试才能继续，先停下报告，不要自行决定。

## 六、验收（全部通过才算完成）

1. **代码量检查。** 脚本在分支 `feat/size-budget-gate` 上，还没进 `main`，先导出到临时目录再运行：

   ```powershell
   python -c "import pathlib, subprocess, tempfile; p = pathlib.Path(tempfile.gettempdir(), 'size_budget.py'); p.write_bytes(subprocess.check_output(['git', 'show', 'feat/size-budget-gate:scripts/size_budget.py'])); print(p)"
   ```

   ```powershell
   python <上一条打印的路径> --repo . --base 6185cf0d --max-net-total 37000 --file-growth src/vibebaton/engine.py=1000
   ```

   输出须为「通过」，即：没有生产文件新超过 1,500 行，`engine.py` 净增 ≤ +1,000，`web_server.py` 净增 ≤ +200，总量 ≤ +37,000。
2. **全量回归。** 在干净的独立工作树运行 `python scripts/run_tests_parallel.py`，全部通过。没有前端改动时，可以不跑前端构建。
3. **位置注册表。** `python scripts/gen_studio_locations.py --check` 通过。
4. **用例数不变。** 收口前后各跑一次全量，对比汇总里的用例总数。

## 七、交回时的报告

- 新建了哪些模块，各多少行；四个文件收口前后的行数。
- 代码量检查的完整输出，全量回归的汇总行（模块数、用例数、失败数）。
- 改了哪些测试。应为零；如果有，逐条说明原因。
- `chore/p32-closeout` 的提交号。并按项目约定在 `LOG.md`、`LOG-INDEX.md` 追加一条记录。

## 八、交回之后

由 Phase 32 的宿主会话终审并合入。可以先把收口提交并入运行分支再终审，也可以在合入 `main` 时一并合入；但 `main` 上不能出现没收口的 Phase 32。

合入时还要处理决议第五节 Step 0 的其他事项。另外，合并 `feat/size-budget-gate` 前，先移走主工作区 `docs/design/` 下的同名未跟踪副本，否则 Git 会拒绝合并。
