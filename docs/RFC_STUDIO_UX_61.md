# Studio 体验优化 61 · 从运行链接进入新记录时保留目标快照，避免反向重读

## 目标

从工作台 A 打开已经核对项目的运行 B，App 首次取得 B 快照后，工作台较早的纠偏 effect 会误选一次 A，后面的路由 effect 又正确选回 B。实际网络次序 B 最近事件、A 最近事件、B 最近事件、B 总览。目标是只消除这次过期的 A，不损失对真实直播、当前工作的保护。

## 约束

仅改 web/src/components/guided/GuidedWorkbench.tsx 和同目录 workbenchRoute.test.ts。遵守 UI-019、UI-001、UI-003。保留 App 已有鉴权、工作区校验和代次。不能删掉路由真正的 B 选择、延迟选择、已有历史固定、签收读取、事件、订阅、内容或断言。相对 09423bde 生产和合计各净增 <=0，复用既有路由测试装配，不挤行、不调时限。

### 并发与边界

只在确有绑定工作区的运行链接、runWorkspace 已核实、目标等于新快照且 handledRouteKey.current 还没处理该 routeKey 时，给后面的落点 effect 让出本次旧选择。迟来的无关直播、无项目链接、已处理地址、当前选择及 syncStatus、pending、恢复中的历史保护沿用原条件。保留旧路径、工作区 key、导航、失败与回退。

## 验收

1. A 活跃或固定时，同时收到已验证的 B 运行链接和 B 快照，选择记录只有合法 B，不短暂改选 A。通过绑定的旧路径、工作区 key、返回当前时也沿用原选择或 follow 逻辑。仅首个过期 A 被省掉。
2. 无关直播 B 到达但没有待处理的绑定 B 链接，仍让历史 A 保持固定。已处理链接、无 scope、无关 C、恢复、loading、error、pending、旧响应、路由焦点与回到当前不倒退。
3. 保留现有路由单测并加行为检查，核对实际选择顺序而非墙钟。宿主另用归档 Chrome 轨迹比较 18 个 recent 及总览等请求来源，正确减少一个旧调用，其他路线、两次完整签收读取均保留。回退参照合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 09423bde --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
