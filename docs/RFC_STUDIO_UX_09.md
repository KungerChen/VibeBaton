# Studio 体验优化 09 · 打开长运行时只传输工作台需要的事件

## 目标

Studio 施工页收到推送时已经只保留最近 200 条事件。首次请求和历史切换仍把全量历史传输给浏览器，随后丢弃多余的行。总览再下载一次完整历史，只为四种事件。隔离 HTTP 测试 30,006 条合成事件时，这两次响应各约 13.7 MB。复用原快照与现有事件索引，减少等待、传输与解析。

## 约束

基线 f6739158。范围限于现有运行只读 GET 的可选视图、客户端与运行状态、总览消费者、直接相关回归。不改默认接口响应、路由权限、工作区隔离、完整历史、链路、手动操作、事件流、刷新时机和窗口上限，不添加第三方依赖、数据库迁移、缓存、后台作业或全局配置。新增视图用于显示。未经选择的历史 API 调用、签收、诊断、门禁、修复摘要仍能读完整历史。生产及含测试净增均不得超过 0，精简同一功能已有的重复逻辑与测试准备，保持可读性。禁止删除断言、挤行、改无关代码或放宽任何检查。

### 并发与边界

按 DATA-003、UI-019、SAFE-003、DATA-004。保留 run workspace 绑定、404、归档状态和无最新运行时的既有空快照，保持同一套授权及作用域检查。新版本客户端兼容忽略查询参数的旧版本服务，以及只实现原方法的注入客户端。不得把只含概览事件的结果当成完整快照，不能通过简化网络请求减少遥测、人工干预、待决策、配额、任务、审批和修复记录。防止串工作区和旧请求覆盖。

## 验收

1. GET /api/runs/{id} 与 GET /api/runs/latest 明确带 events=recent 时，返回与原响应同形的快照，events 仅为按原顺序最后 STREAM_EVENT_LIMIT 条。先用完整快照算出原统计再截断，复用 _recent_events。仅明确带单一合法值时选择视图，未指定、未知或重复参数保持原行为。运行状态仓的普通 GET 打开、刷新和切换按需用这个视图，保留本地 200 条限制和已有旧客户端兜底。
2. GET /api/runs/{id}?events=overview 仅用于总览，返回带 events 的只读结果，按原始顺序完整列出 scope_deferred、scope_deferred_resolved、plan_lint_reported、plan_lint_failed 四种事件，包括窗口之外的内容。优先复用 get_events_by_kinds，避免生成整份快照。ContextDrawer 获取总览时使用，原有完整客户端与新请求返回旧格式时继续正确筛选。工作区客户端变化且 run id 相同，也不能显示旧结果。
3. 新增自动回归覆盖默认与两种视图、时序和窗口、旧服务或模拟客户端、早期标记、工作区、空运行及失败边界。宿主用隔离 HTTP 实际对比每一条、传输体积、旧 GET 和最新快照，并用 Chrome 核对真实工作台。按本地提交回退。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base f6739158 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
