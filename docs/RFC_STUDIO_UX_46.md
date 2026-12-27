# Studio 体验优化 46 · 助手打开与重连时只核对当前项目身份

## 目标

助手在每次打开和运行事件重连后都要向服务器核对当前项目。虽然只消费 path、generation 和 workspace_key，目前却请求完整目录信息，额外启动 Git。隔离的临时三项目测试中，身份核对中位数 150 毫秒，返回三个所需字段为 9 毫秒。目标是保留每次验证及已有工作区链接，消除无用的 Git 过程。

## 约束

沿用 _get_workspace_info 和既有身份与键生成方法。普通 /api/workspace/info 仍返回完整信息，?identity=1 仍只返回 path 与 generation。新 ?identity=key 显式请求三项，旧后端会按原约定返回全量，前端仍能接受。不要变更鉴权、健康检查、设置、助手其他接口、消息或缓存策略。遵循 UI-001、UI-003、UI-011，生产和合计相对 34a8812c 均净增 <=0，合并同职责重复实现、构造和测试准备，不挤行、删旧断言或放宽时限。

### 并发与边界

相同一轮身份的路径与 generation 在 config_lock 内同时取值。workspace_key 依同一 repo 快照在锁外沿用 workspace_key 函数，响应锁外发送。新轻量分支不执行 Git、读取 RFC、加载设置或探测工具。保留助手重开和断线每次真实核验、失效和并发保护，绝不缓存身份替代核对，不放开过期卡片与导航。

## 验收

1. 普通完整模式、identity=1、identity=key 三种响应保持各自字段。新模式只有 path、generation、workspace_key，与全量一致。额外重复值等原有未匹配路由保留全量行为。键生成不占配置锁，期间切换仍不得串项目。
2. 助手 store 的工作区核对请求显式选择精简带键模式。AssistantApiClient 无参请求及其他客户端仍走原完整接口，已启动旧后端返回全量时照常解析。保留现有非枚举 workspace_key、失效检查、请求数、切换、导航和失败恢复，错误不得视为成功。
3. 后端用真实路由核对三个模式及轻量无 Git。前端验证请求 URL、GET 方法、次数、旧后端、关闭重开与过期返回，保留原先断言。宿主在临时项目和隔离浏览器复测助手重开、跨项目、SSE 故障，回退参考整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 34a8812c --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
