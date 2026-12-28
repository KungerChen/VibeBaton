# Studio 体验优化 59 · 每次打开运行只核对一次项目身份，保留主动重试

## 目标

在 46 的项目身份轻量核对之后，Windows Chrome 24 次导航仍发出 45 次身份请求。同一次地址变化同时发 popstate 与 hashchange，首次高亮、阶段纠正及旧路径转键又触发一次核对。另有混入空 identity 项仍误用轻量协议。让一次操作只有一轮核对，同时保留每次真正的新请求、明确失败和恢复。

## 约束

仅修改 App、hashRoute、身份查询与相应测试，遵守 UI-001、UI-003、UI-011。保留权限、原有工作区校验、助手、普通入口、设置和完整历史读取。没有缓存配置、固定等待、时间窗口或跨作用域共享。相对 0b959269 生产和合计净增均 <=0，通过消除同职责重复装配和测试准备达到，禁止挤行、删断言或改时限。

### 并发与边界

必须保留原生前进后退、同 URL 历史项 popstate、同 hash 主动 dispatchEvent 重试和其他路由事件。不同 run、同 run 的不同查询与阶段、工作区代次或 key、不同客户端和显式重新导航均按原规则重新检查。导航守卫及地址规范化照常，不能隐藏失败或对过期结果重定向。保持旧宿主和全量 workspace/info 响应。

## 验收

1. 浏览器一次操作的 popstate 加 hashchange 仅核一次。只对已完成同一导航的受信任重复事件、同一运行内部 replace 纠正阶段或清理高亮参数、已核对的旧路径转键消除重复。任务仍正确高亮且焦点可用。设置叠层不会使底下的已规范化运行重新检查，退出设置后正常重新核对。
2. 主动同地址重试、历史后退、查询变化以及跨项目保持独立，迟到回复不改变后续项目。GET /api/workspace/info?identity=key 仅在 identity 恰有一个非空 key 且没有其它空项时轻读。重复含空值、混合、未知值等仍全量。旧 identity=1 及其加空项保持两字段的原行为。
3. 补稳定回归，保留旧断言、错误处理、路由与事件选择。宿主执行隔离 Chrome 24 组以及设置、兼容性、延迟回复、同页手动重试与重复键负对照。回退参照合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 0b959269 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
