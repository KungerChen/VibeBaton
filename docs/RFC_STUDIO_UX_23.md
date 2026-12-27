# Studio 体验优化 23 · 总览读取离线时跟随最新事件窗口

## 目标

独立 Chrome 重放发现第 16 期候选还有一个边界。总览请求发出时本地有两个未解决延期。请求悬挂期间两条记录随进度滚出 200 条窗口，随后服务返回 503。当前本地无延期，总览仍显示发起时的 2 条，普通进度下长期不更新。目标是让失败时的本地回退始终跟随当前窗口。

## 约束

仅限 ContextDrawer.tsx 的 useOverviewEvents 与相邻单元测试。保留 16 已通过的跨窗口、纯进度不额外查历史、短窗口、跨项目、旧版完整返回与过期请求保护。参考 UI-001、UI-004。基于 a38c787d 保持生产、合计各净增不超过 0，不准挤行、删断言、改超时。

### 并发与边界

区分请求中、成功返回空历史、失败退回本地三种状态。失败时读取本次 render 的新 events，不能冻结在请求建立或失败瞬间的旧数组，也不能将成功返回的空列表当失败。响应没有到达时不提前展示不完整的历史计数。保留客户端、runId、来源引用与 effect 的过期保护。

## 验收

1. 请求中本地收到了连续无关进度，读失败时延期和计划检查使用最新本地数据，失败之后继续滚动同样更新，无重读风暴。
2. 保留正常成功、空响应、过时成功或失败、跨项目和事件跳窗行为。扩展现有延迟读取用例精确断言内容与调用次数。宿主按独立 Chrome 的窗口、并发、兼容和离线四类情形复验，回退参考合入第一父提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base a38c787d --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
