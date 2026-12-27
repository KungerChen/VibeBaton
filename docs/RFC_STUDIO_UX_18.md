# Studio 体验优化 18 · 打开项目已就绪后可靠进入蓝图，保留多窗口冲突保护

## 目标

用户现场打开新项目时顶部已就绪，正文仍长时间显示检查中。隔离 Chrome 与真实临时 Git/Studio 服务复现。会话处于 setup，路径已相同且 revision=2。GuidedSetupStep.rememberWorkspace 绕开会话队列 PUT 路径成功使版本升到 3。随后 GuidedWorkbench.onReady 带旧版本 2 PUT 蓝图，服务器报 409 SESSION_CONFLICT。页面没有可见的处理入口。修复该自冲突，遇到真实并发编辑要清楚提示。

## 约束

以 4875b044 为基线，仅修向导同项目保存、进入蓝图失败显示与相应测试。保留 bd587ff5 的工作区路径 + generation 与会话 revision 检查、用户草稿、首用阵容确认、切换目标写入和所有发车门禁。不改服务器、现有会话 hook 的 CAS、草稿、认证、真实数据或配置。体量生产、合计净增各不超过 0，可合理消除相同作用域内的重复 JSX 或测试准备，不删验收断言、不挤行或改测试超时。

### 并发与边界

参考 UI-001、UI-003、UI-019、DATA-005。严禁使用最新版本强制重发旧内容，禁止无条件绕过冲突、吞掉错误或重置会话。切换文件夹时旧组件可能暂持源会话，目标路径或代次不匹配时不能通过源队列写入目标，也不能把目标 revision 同步回源。保留无 generation 的旧版场景。禁止任何自动接受阵容、丢失编辑、自动启动模型或发布。

## 验收

1. 同源自动进入、手动继续、首次推荐与自行配置都不能在会话所有者外另写路径。相同路径可省同值写，空路径或旧保存值要通过所属 guidedSession.save/flush 确认写入并跟进版本。确实切换目标的 applyWorkspace 保持既有目标绑定正确。以当前会话的 workspace（含 generation）判定同源，不能只凭保存的 workspace_path。
2. 运行处在 setup 时真冲突须展示清楚的现成双语提示和可操作的重新读取入口，不能继续显示假检查、无条件进入蓝图或自动覆盖。复用已有 sessionAttempt 和会话刷新路径，保留异步回调保护、首次使用和蓝图草稿。向导推进时真实加载或保存失败必须可见。
3. 补回归证明带版本的新空项目和已保存路径、同路径换代或不同目标、409 保护。用户已有断言均保留。宿主使用隔离 Chrome 与真实会话服务验收，回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4875b044 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
