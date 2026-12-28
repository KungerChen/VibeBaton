# Studio 体验优化 67 · 切换项目时保留最近目录，失去本机资格立即清空

## 目标

候选 2de7a4e9 的真实临时 Git 和 Chrome 对照中，常规 24 项通过，另有 7 项失败。打开或浏览切到 B 时，旧项目事件流恰好重连会误删 A。同一客户端重新获取健康信息成功但 trusted_local 变为 false、字段缺失或远程时，已展开的历史和预填仍可能可见，因 App 的 mode 与 authRequired 未变而未更新。

## 约束

只修复本机最近项目这两处，不改实际授信和远端校验，不加接口或主动请求，不改事件流时序，不持久化路径或改变打开动作。相对 2de7a4e9 生产和合计净增分别 <=0，优先共享相关的本机资格判断、状态和测试准备，保留原有断言和交互，不挤行。

### 并发与边界

遵循 UI-003、UI-019、UI-022、SAFE-009。保留 401、403、跨标签锁屏和订阅释放，以及 reconnecting 时隐藏、无可信切换证明的普通断线后旧记录不重新出现的既有回归。区分正常切换关闭旧事件流与一般掉线，不用时间阈值区分。不要通过重挂工作台刷新资格，避免丢草稿、滚动和会话。

## 验收

1. 仅在同一已确认本机客户端正常切换工作区、目标路径和代次匹配且会话与持久化都确认时，切换引起的短暂旧事件流重连结束后可见刚才的目录。顺序覆盖选中回执先到、工作区变更先到，浏览和手动打开均要保留。重连中隐藏。普通断线后同一旧 health 和旧 workspace 原样返回不可复活旧路径。未确认、加载失败、退出和真实失去本机资格清空。
2. 同一客户端重新获取健康信息成功，哪怕 mode 和 authRequired 没变，trusted_local=false、字段缺失、远端标志或需要登录都应立即收起最近目录并清掉由此预填的值。资格恢复后旧历史不得复活，保留正常手输与草稿。兼顾 init 与已有健康信息更新来源，过期响应不得重新显示旧列表。
3. 补正反向回归，保留本机限定、键盘预填不请求、明确 Enter 打开、切换前草稿先保存、重载及换客户端清空。宿主在隔离 Chrome 与临时项目复测。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 2de7a4e9 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
