# Phase 32 收口验收报告（2026-12-19）

对应交接文件：`docs/design/P32_CLOSEOUT_HANDOFF_20261219.md`（分支 `feat/size-budget-gate`）。按第七节整理，交回 Phase 32 宿主会话终审与合入。本分支未合入 `main`，未推送。

## 一、分支与提交

- 起点：运行分支 `baton/runs/run-20261215-160025-fae59cf61f41470387979cb58f55bd1d` 的 `47a6d9dd1300272fe8adb48e751df1e1c597c2ab`，开工前已确认没有变化。
- 分支：`chore/p32-closeout`，工作树在 `D:\Projects\VibeBaton-wt-p32-closeout`。
- 提交：
  - `d4a8e4da4e79f4cdf9039b50bae11b180987e8f0`：拆分代码，只搬不改。
  - `29c41ecf9b309e61df61bad2ab5ce859eb1299fe`：`LOG.md` 和 `LOG-INDEX.md` 各追加一条，ID `20261219-032000-p32-closeout`。
  - 本报告的提交。

## 二、文件行数

| 文件 | 收口前 | 收口后 |
|---|---:|---:|
| `src/vibebaton/engine.py` | 7,727 | 5,065 |
| `src/vibebaton/review_repair.py` | 2,586 | 1,285 |
| `src/vibebaton/cli_runner.py` | 1,877 | 1,041 |
| `src/vibebaton/evidence.py` | 1,504 | 1,166 |

| 新模块 | 行数 | 内容 |
|---|---:|---|
| `engine_repair.py` | 1,282 | `RepairMixin`：定范围修复的预览、授权、派发和封存；另有 12 个新增的模块级定义（`RepairGateFailed`、`RepairStopped`、`_RepairCall`、`_ReviewCall`、`_ReviewWaiting`、`_WriterChanged`、`_active_pin`、`_retained_repair_seat`、`_within_launch`、`prepare_candidate_merge`、`task_review_duty`、`_REPAIR_NOT_STARTED`），都由 `engine` 原名转出 |
| `engine_review.py` | 1,438 | `ReviewMixin`：v1 任务轮次、里程碑集成和复审 |
| `repair_routing.py` | 447 | 修复目标、席位、回归证明、路由预览 |
| `repair_scope.py` | 565 | 工作范围、回执、变更检查、产物、合并进度 |
| `repair_recovery.py` | 328 | 恢复契约：重试周期、恢复点、候选引用、交接、预算视图 |
| `cli_output.py` | 854 | 命令行输出解析：用量、回答文本、复审传输、错误摘录 |
| `repair_material.py` | 363 | v1 复审的修复材料：冻结 RFC 章节、样本、验收条目 |

`OrchestrationEngine` 改为继承 `RepairMixin` 和 `ReviewMixin`。45 个新方法都没改名，也没改签名。

## 三、测试里的替换

- `engine_repair` 和 `engine_review` 是从 `engine.py` 搬出来的。搬出的代码里，凡是引用 `engine` 模块级项目名的地方，都改成调用时经 `_engine.X` 取值，标准库直接导入。这样测试里的 `patch("vibebaton.engine.X")` 和 `patch.object(engine_module, …)` 仍然生效，包括 `run_provider_cli`、`run_gate_suite`、`invoke_provider`、`pricing`、`prepare_candidate_merge` 等。
- `repair_material` 从 `evidence.py` 搬出，也按同样做法经 `_evidence.X` 取值，因为测试会替换 `vibebaton.evidence.check_gate_candidate`。
- 新模块在文件末尾才导入原模块，所以无论先导入哪一个都不会出现循环导入失败。
- 逐行核对过：从 `engine.py` 删去的每一行，都原样出现在新模块里，只是多了 `_engine.` 前缀。用自写的 AST 检查确认，所有模块都没有未定义的名字，`_engine.X` 和 `_evidence.X` 都存在。

## 四、交接文件没写到、由我决定的三处（都只是搬代码）

1. engine 新增部分共 2,694 行，一个模块放不下，所以拆成 `engine_repair` 和 `engine_review` 两个。
2. 交接文件说 `review_repair` 没有替换，实际测试里有 3 处 `patch.object(rr, "preview_repair")`（`test_repair_routing`、`test_repair_thresholds`），用来确认 `choose_repair` 不触发预览。为了让这些替换继续生效，`choose_repair` 留在 `review_repair.py`。原模块末尾用 `import *` 转出新模块的公开名字，再显式转出外部要用的 `_execution_seats`、`_locked`、`_primary_seat` 和 `_repair_slot`。拆分后不再用到的导入已删去。
3. `cli_runner` 新增的复审辅助函数只有 347 行，不够降到 1,500 行以内。而且 `parse_cli_output_and_usage` 依赖上方各厂商的解析函数，只搬新函数会造成循环导入。所以把 113–952 行整段输出解析（含约 490 行原有代码）搬到 `cli_output.py`。这段代码不用任何被测试替换的名字，与文件其余部分也没有反向依赖。`review_template_error` 用到被替换的 `resolve_cli_binary`，留在原文件。

`ReviewEvidence` 不需要搬，留在 `evidence.py`。

## 五、验收结果

1. **代码量检查**：通过。用的是 `feat/size-budget-gate:scripts/size_budget.py`，参数 `--repo . --base 6185cf0d --max-net-total 37000 --file-growth src/vibebaton/engine.py=1000`，完整输出如下：

   ```
   体量检查：基准 6185cf0d → 当前工作区
     生产代码 139,544 → 153,117（+13,573）
     测试代码 178,339 → 201,704（+23,365）
     合计 317,883 → 354,821（+36,938）
   通过
   ```

   `engine.py` 相对 `6185cf0d` 净增 +854。
2. **全量回归**：通过。按宿主的要求，用 `run_wsl_regression.py --standalone --repo D:\Projects\VibeBaton --ref chore/p32-closeout` 跑了一次，耗时 264.88 秒。
   - 回执：`D:\Projects\VibeBaton\.git\vibebaton-regression\wsl-runs\d4a8e4da4e79-f204d0ee4424\report.json`，SHA256 为 `4e6b3983913c5d3f9635b5f327646448524fe4ed0ada08ded0963e937cda0521`。
   - 候选提交为 `d4a8e4da`，共 278 个模块、4,139 个用例：4,132 通过、7 跳过、0 失败，没有重试，也没有未运行的。
   - WSL2 跑 274 个模块，Windows 专项 15 个模块（202 个用例），两边退出码都是 0。`report.json` 登记了 11 个文件的哈希，逐一核对一致。
3. **位置注册表**：`python scripts/gen_studio_locations.py --check` 退出码 0。
4. **用例数不变**：拿基线 `47a6d9dd` 的 M7 正式回执 `platform-47a6d9dd/3-1712`（4,139 例，4,132 通过、7 跳过）逐条对比 `cases.json`。
   - 用例编号完全相同，结果没有一条变化。
   - 7 个跳过及其原因一致。
   - 平台覆盖一致：仅 WSL 3,937 例，两端都跑 177 例，仅 Windows 25 例。
   - `native-plan.json` 相同。

## 六、测试文件改动

无。`git diff --name-only 47a6d9dd HEAD -- tests` 输出为空。

## 七、过程记录

- **定向验证**：在收口工作树上跑了 9 个模块共 281 个用例，结果 0 失败、1 个 FLAKY。
  - FLAKY 的是 `test_quota_parser.py::EngineQuotaSleepAndEscalationTests.test_sleep_until_reset_within_limit_logs_event_and_zero_interventions`。并行运行和随后的复核都因 5 秒超时失败，独跑后 15 个用例全部通过。
  - 这个用例在基线 `47a6d9dd` 上，用同样的高负载对照跑了两次，结果一样超时。在收口前后两份正式回执里它都通过。判断是机器负载造成的，与本次改动无关。
- **我自己启动的 Windows 全量**：
  - 基线那轮在 `47a6d9dd` 上完成 13 个模块，用例数与 3-1712 一致，之后用 Ctrl+C 正常停止。
  - 收口那轮还在排队、没有执行任何模块时就撤掉了。
  - 两把锁都已释放，锁文件没有删，调度历史没有写入。
  - 日志保存在会话临时目录：`base_regression.log`、`closeout_regression.log`、`quick1.log`、`closeout_wsl.log`。

## 八、交回宿主的事项

- 终审，以及把 `chore/p32-closeout` 并入运行分支或 `main`。`main` 上不能出现没有收口的 Phase 32。
- 合并 `feat/size-budget-gate` 前，先移走主工作区 `docs/design/` 下与它同名的未跟踪副本。本报告的文件名与那些副本不同。
- 用不到的临时工作树 `D:\Projects\VibeBaton-wt-p32-base`（detached `47a6d9dd`），可以删掉。
