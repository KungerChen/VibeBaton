# Studio 体验优化 21 · 让蓝图推荐与草稿保存互不冲突，防止修订恢复覆盖并发选择

## 目标

真实隔离 Studio 复现两类会话缺陷。配置非默认角色后，连续读取推荐两次会把版本从 8 推进到 10，首次粘贴或在线聊天后的阵容保存被误报为另一个窗口的编辑。另一处是重规划丢失响应后，恢复旧子运行可能覆盖另一窗口后选的运行。要求两处都保留真实版本保护。

## 约束

按 DATA-005、UI-003、WIN-020 保护用户草稿、发车冻结、工作区和有意的重置。沿用 bd587ff5 / 4f964457 / c14c0f6b 的 revision CAS。仅限蓝图推荐内部的派生来源记录，以及已核实父子关系后恢复修订时的会话写入与相关测试。不得削弱任何真实用户写入的版本校验或增长。不能改角色配置、真实会话、推荐算法、对话保存、发车行为或协议，无自动发车。与 4875b044 比生产和合计净增分别不超过 0，可在触及的同一职责区域提炼重复逻辑及测试准备，不挤行、不删断言、不改超时。

### 并发与边界

workflow.guided_settings_roles 是根据设置推导的来源记录，保留跨重启还原默认值及 last-used 不串入别的项目的语义。只允许这一内部回填在锁中重读并深合并最新映射，使用原始原子保存而不推进用户编辑 revision，内容相同或空映射不写盘。不能基于旧快照写整个会话、吞掉 IO 或绕过大小限制。不能盲目同步新 revision 掩盖真正的冲突。config_lock 是不可重入 Lock，短临界区按 config_lock → _session_lock，不能持锁跑耗时推荐或工具探测。

## 验收

1. 粘贴推荐和聊天 ready_to_launch 两条路径的派生来源不得额外推进版本。聊天响应 session_revision 继续反映正常聊天写入。真实 PUT、重置、启动和用户编辑仍推进 revision，带旧 revision 仍被拒绝。来源保留已有角色，项目撤回设置、重启与保存上次阵容后原样工作。
2. 在慢扫描/推荐前捕获真实工作区路径、generation 和会话重置 epoch，回填前在同一次加锁中重验，避免重置空白/清对话或 A→B→A 之后的旧来源污染。旧请求抛出相应 WORKSPACE_CHANGED 或 BRAINSTORM_SESSION_CHANGED，不影响新窗口的编辑。保留保护性重载、大小限制与正确错误映射。同一个 (role, spec) 并发时按键复核来源，若当前值已不同于本次计算前读取的值且不等于待写值，不能用过时来源覆盖或以重试强写（例如 @low 的真正默认从 @high 变为手选 @medium 后，迟到的旧推荐不能改回 @high）。不同键并发须合并保留。
3. startReplannedRevision 的 recover 在写 child 时使用刚才验证过的 session.revision（0 是有效值），没有版本保持旧接口。另一窗口先写即 409 SESSION_CONFLICT，恢复 catch 必须原样透传，不能以早先的网络错误取代。保留 pending intent、说明与父子校验、无冲突成功恢复。
4. 新增确定性回归，复用已有测试准备。宿主复核真实隔离 API 与浏览器 11 组场景、持久化和并发栅栏，回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4875b044 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
