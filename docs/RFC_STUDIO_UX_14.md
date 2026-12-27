# Studio 体验优化 14 · 打开工作台时减少交接、节点模型与收件箱的历史读取

## 目标

隔离真实 HTTP 追踪显示，连续三次进入含 3 万条进度的运行，收件箱取整段事件 13 次。每个交接请求取整段一次，每个模型面板请求两次，竞争下数据库取数占这些请求耗时的 92% 以上。三种用途按需读取，保持全历史中的有效记录与所有响应不变。

## 约束

以 30ca6e45 为基线，限现有交接和节点模型查询、订阅来源读取、收件箱按任务状态省去无意义历史读取及相关回归。保留前端与后台各接口形状、工作区身份、权限、锁、模型选择和审核隔离、归档与游标语义。禁止修改模型选择或审批策略、真实配置、数据库结构、完整历史 API、客户端和业务写入。生产及含测试净增均不超过 0 行，优先合并相同查询及测试准备，不删测、挤行或无关调整。

### 并发与边界

遵守 ENG-014、DATA-003、DATA-006、TEST-009。只使用现有 StateStore 和 get_events_by_kinds，所有相关事件按原有 id 顺序读取，不按时间排序、不限制最近条数、不共享全局缓存。保留独立查询的现有时机。不能漏掉旧的调用、所有回执里的直接与合并命令、重试失效、先前选择、决策、归档、冷却、交接和历史提示。

## 验收

1. GET handoffs 按实际消费的种类读取。包含 role_invoked、role_completed、gate_receipt、task_passed、task_review_passed、task_review_rejected、milestone_passed、milestone_rejected、task_changes、ready_for_final_gate、final_gate_approved。保留原始归属、历史顺序和原有的回执单次解析。模型面板用 node_model_updated 和 guided_launch_selection 各自的有序窄读代替无关全历史，仍由原程序判定合法的最近选择、清空模型、订阅约束与配置回落。
2. derive_inbox 对 RUNNING / PLANNING 且无 COOLDOWN 的运行跳过无意义的整段 get_events。不能缓存伪空历史。对待确认、终审、暂停、失败、冷却等保持完整性。与 derive_briefing 合用，无游标、零游标、非零游标和各运行位置均保持原有输出。需要全历史的运行仍能完整补读和复用。
3. 用确定性自动化校验调用范围和结果，对照原全历史计算，不降低断言。宿主在混合样本、含三万进度的真实 HTTP 工作台复验，记录查询负载与交互耗时。回退按本地合入父提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 30ca6e45 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
