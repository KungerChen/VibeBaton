# Studio 体验优化 70 · 输入项目需求时跳过隐藏向导的无关重绘

## 目标

对工作台中 16000 字需求稿做四组每组 16 次同步输入。生产版 React 计数显示同一工作区每次编辑都让挂载在隐藏抽屉的向导、ProviderTools 跟着渲染，首段与末段各引起 128 次工具行重绘。组件仍要留在原地执行检查、接收复核和保存结果。基线沿用已具备早期草稿及锁保护的联合候选。

## 约束

仅优化工作台到检查向导的渲染和该子树重复工作，保持请求、可见 UI、语言、DOM 语义、入口和保存时序。不能卸载隐藏向导、暂停事件或轮询、延迟文字响应、放弃逐次更新、修改 API、屏蔽测试、用忽略回调的比较器或保留过期闭包。相对 fee0e8ae 生产和合计各净增 <=0。用同职责共享逻辑抵消新增代码，不压行。

### 并发与边界

可让工作台仅向检查页投影实际依赖的会话信息，让回调在调用时读当前值，再用 React.memo 或 useMemo 避免重复渲染。避免把异步请求发出时的工作区归属换成回执时的。若导出签名被其他调用方使用，保留兼容。首次确认、切换锁、冲突提示、已选模型、主题与语言变动、重试入口和设置回写都必须照常生效。参考 UI-022、DATA-005。

## 验收

1. 不改变组件实例归属的前提下，隐藏抽屉中纯文本编辑时 ProviderTools、GuidedDriverRow 与 CliSummaryBar 重绘为 0。覆盖首次扫描未返回、已就绪、重新检查得到不同工具、关闭后再打字。保留 8 工具更新及打开抽屉查看、关闭、按键和焦点。宿主用生产 React 渲染计数复核。
2. 工作区代次改变、锁进入和释放、重置、推荐与手动确认、草稿冲突与恢复、错误提示、保存重试及阶段交接读取正确且足够新的状态。新旧 workspace identity 不得混用。保留样例中的四次草稿写入及一次阶段推进，不能悄悄重跑初始化请求、忽略后台检查。
3. 合并有重复的向导/工具状态推导和相关测试装配，保留已有断言。定向门禁、构建、类型、体量按原规则。用可重复的回归举证输入时跳过工具树并在真实相关操作时取得当前状态。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base fee0e8ae --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
