# Studio 体验优化 57 · 工作区身份错位时保留当前草稿和输入能力

## 目标

A 窗口已载入项目会话时，另一窗口能将同一服务切到 B。额外的工作区详情请求此时返回 B，会让仍属于 A 的编辑框、发送和默认设置提示临时切错上下文。两窗口真实回环实测可重现；仅接纳与本次已载入会话相符的详情即可让用户在 A 继续编辑，由原有写保护报告变更，待用户恢复。

## 约束

仅改 GuidedWorkbench 中由蓝图/验收界面发起的附加 getWorkspaceInfo 返回处理及定向回归。遵循 UI-003、UI-019、UI-022、DATA-005。保留完整详情读取、请求数、接口、旧后端和其他入口。相对 54113817 生产与合计净增均 <=0，提炼同职责重复逻辑与测试准备，不挤行或删断言。

### 并发与边界

不放宽 GuidedBrainstormStep 的 sessionMatches、会话绑定、过期代次保护、409 或草稿恢复，不用缓存、不自动恢复写入、不改服务端、路由、切换、用户确认以及发车前校验。保留正常设置刷新能读取新版 config_is_default 和 workspace_key；只处理异步返回和本次工作区的归属。

## 验收

1. 已有 loadedWorkspace 时，不消费路径不同或双方代次存在且不同的工作区详情，包括工作区键、默认设置和传给编辑器的路径。同路径 A→B→A 仍按代次区分；未提供代次的旧接口若路径一致仍能正常更新。没有加载身份、请求已被替换或读取失败沿用原规则。
2. 两窗口切换后，旧页不会把外来路径交给原编辑器，保留用户输入。仍由原有期望路径和代次作条件写，写入错误能正常报告 WORKSPACE_CHANGED，只有人工恢复才能重新绑定保存。稍后正确详情仍能应用，不增加请求或重新挂载，不过滤合法项目切换。
3. 补可控异步返回回归，保留现有切换、发车、默认设置和草稿测试。宿主将以两个独立浏览器上下文真实切换，核查无跨目录写入、原代次拒绝、回原目录显式恢复一次。回退参考整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 54113817 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
