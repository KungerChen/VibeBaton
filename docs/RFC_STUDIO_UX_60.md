# Studio 体验优化 60 · 打开历史运行链接时按工作台实际窗口读取事件

## 目标

主工作台的运行详细事件窗口已经是最近 200 条。通过运行链接进入时，App 先下载完整历史，把唯一需要的首帧快照交给 createRunStore 后立即切至最近 200 条。隔离生产版本的 2,808 条事件样本单次传输 1,322,397 字节，使用既有 recent 视图后为 99,076 字节。复用当前显示窗口，让其他完整读取与遥测保持原行为。

## 约束

只改 App.tsx 的首次 scopedClient.getRun(runId) 与 App.test.ts 的直接相关覆盖，不更改业务数据和事件窗口、接口、store、权限、客户端配置、详情刷新时机或签收。沿用 09 的 DATA-003、UI-019、SAFE-003、DATA-004。生产和合计相对 01fc516e 均净增 <=0，不挤行、不删断言、不改测试时限。

### 并发与边界

只有构造初始显示快照时才临时选最近视图。保留原 scopedClient 实例作为 openedRun.client，继续用于完整读取。旧后端忽略查询、只实现 getRun 的注入客户端都应保持可用。先核对真实工作区身份，再绑定 expected_workspace。409、404、失败重试、前进后退、高亮定位、旧路径规范化、归档、设置叠层全部沿用原规则。

## 验收

1. 正确 key、旧路径、切换项目后首次加载、手动重新打开都以临时 recent 视图读取初始快照。同一请求仍携带预期工作区，仍有时序及归属校验。
2. 普通历史、签收、修订决策、门禁恢复、窗口之前的事件摘要和侧边总览仍用各自的视图。只裁剪首个展示快照的 events，其他字段和完整获取能力不受影响。
3. 保留并加强现有对应请求断言，核对传输窗口、工作区及次数。宿主在里程碑通过后再复测大小历史、过期工作区、焦点与首个响应字节。回退参照整合前版本。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 01fc516e --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
