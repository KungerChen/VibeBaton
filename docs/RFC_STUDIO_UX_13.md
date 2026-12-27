# Studio 体验优化 13 · 减少长运行快照中重复解析和估算调用时间的工作

## 目标

宿主把 30,002 条进度为主的事件送入正式快照函数。人工干预计数在载入 30,002 个非人工载荷上花了约 66 ms。另一组 8,817 条混合历史只有 63 次未配对的调用，估算这些时间反复复制并遍历历史后缀。保留原计算口径和全部历史，让这两处工作随输入规模平稳增长。

## 约束

以 db5e5f91 为基线，只调整 report.py 调用耗时计算与 interventions.py 人工干预计算及对应单元测试，保持现有公开签名和格式。不动 SQLite、SSE、计费政策、可见性、门禁、调度、回执或服务器读写。禁止缓存旧结果、改历史、少算调用、引入依赖、调低测试或通过挤行和无关改动达标。生产及含测试净增均不超过 0 行，优先消除同类估算、字段处理和测试搭建的真实重复。

### 并发与边界

遵守 ENG-014、UI-009 的证据完整性、并发重试隔离要求。只读当前传入的顺序，时间戳可能回退，不能按时间重排。无全局状态、不修改输入。支持没有 call_id 的旧事件、重复键、失去结束回执、并行任务、跨里程碑、任务与里程碑同时存在、人工分组、有效与无效载荷。避免对每个已配对事件额外执行重活。保持预取空结果不回查。

## 验收

1. compute_run_telemetry 保持现有 FIFO 和 actor、任务、里程碑、call_id 配对逻辑。对未配对 role_invoked 用线性扫描或等效有界索引代替逐次复制和扫描后续历史。保留战术规划、任务评审与执行、里程碑评审与修复各自最近的后续终止事件、旧调用回退、时间回拨、运行态与活跃计时语义。计费、阶段、注意事项、原排序和整体输出保持一致。
2. 人工干预先按原 actor 范围排除自动记录，避免为这些记录解析 JSON。保留 human、operator 的自动来源判别、非计数人工事件的隔断作用、按编号排序、已解析载荷和空值、窗口及吸收规则和必需签收。
3. 用确定性回归证明无大批无关载荷解析、不会反复读取整个历史后缀，验证交错评审与重试、无回执、时间回拨等结果。宿主对照基线做混合历史差分与实测。按本地整合前提交回退。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base db5e5f91 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
