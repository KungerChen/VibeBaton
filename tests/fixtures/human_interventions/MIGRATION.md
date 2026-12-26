# M1-T06 · AC16 迁移清单

替换前，用 `count_human_interventions` 回放 `80c9639e` 中同路径的 `p14_p17.json`，将四份完整返回值保存到 `p14_p17.expected.json`。精简时按运行和原顺序保留所有 `actor` 为 `human` 或 `operator` 的事件，包括被合并计数的事件。

| 运行 | 原事件数 | 保留事件数 | 人工干预数 | 必要签收数 |
|---|---:|---:|---:|---:|
| p14 | 600 | 15 | 8 | 1 |
| p15 | 469 | 8 | 4 | 1 |
| p16 | 387 | 6 | 4 | 1 |
| p17 | 328 | 3 | 1 | 1 |

`test_human_interventions.py` 保留原 25 个用例，新增 `test_fixture_p14_to_p17_matches_full_event_replay`，逐运行比对总数、六个分类和必要签收数。

两份审批测试共用 [approval_policy_helpers.py](../../approval_policy_helpers.py)。原用例 ID 和断言均留在原方法中。

| 原位置 | 迁移内容 | 保留在原处的检查 |
|---|---|---|
| `test_approval_policy_decisions.py` 的 `DecisionEngineTests` | 仓库初始化、引擎重开、启动和回执筛选移入 `ApprovalEngineCase` | 3 个引擎用例检查重建、冲突和额度耗尽。另有 10 个事务用例保持原样 |
| `test_approval_policy_rerun.py` 的 `TaskRerunAfterCleanupTests` | 共用同一基类，按任务 ID 筛选回执 | 2 个用例保留独立验证脚本、产物记录、人工审批和同类自动审批断言 |
| 两处单任务重跑用例的 `invoke` | `rerun_roles()` 为每个用例创建执行和评审替身 | 各用例仍检查调用次数和审批备注 |

在仓库根目录定向复验。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
python scripts/run_tests_parallel.py test_human_interventions test_approval_policy_decisions test_approval_policy_rerun
```
