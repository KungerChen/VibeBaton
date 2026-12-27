# Studio 体验优化 32 · 切换项目时让目标工作台独立保存路径，避免首次输入报冲突

## 目标

从蓝图、运行或工具卡片选另一个项目，服务可先切到 B，刷新又使 B 工作台提前挂载。A 旧面板仍在直接发送无 expected_revision 的 B 路径写入。隔离 Chrome 中，旧写在 B 的 GET 0 和保存之间完成时，B 首次保存即 409；B 已进入蓝图则第一次输入 409，已存在的 B 草稿也会因同路径重复写而冲突。选择目录、浏览、新建和已有历史等 11 种交错均复现。需要让装载目标会话的工作台承担目标保存。

## 约束

只调整 GuidedSetupStep、GuidedWorkbench、必要的 useGuidedSession 和直接回归。沿用 UI-001、UI-003、UI-019、UI-022、DATA-005。保留 API、身份、版本保护、可恢复草稿、真实冲突提示、首次同意、可见历史和启动限制。前端交接不增加请求、不把错误吞成成功、不允许跨目录或跨代保存。以 16ff69d0 为基线，生产和合计净增各 <=0，可共享相关重复准备与渲染逻辑，不挤行、不削断言、不改测试配置。

### 并发与边界

必须区分明确按 path+generation 重挂的工作台、没有该父级保障的独立表单、providersOnly、旧版无 generation 的宿主和同源。不能仅凭回调存在或路径相等推断。目标先被后台刷新或另一个操作挂载也应安全。切出前仍要成功冲刷 A，失败可重试，取消不切换。保留项目缓存失效。勿用抑制 409、无条件重试、调长等待、放宽服务地域/版本校验或同值特判服务端解决。

## 验收

1. 在明确重挂目标的工作台，从 A 选择、浏览或创建 B，路径按真实 path 与 generation 交接。A 不得调用无版本直接保存 B，也不代替 B 扫描、刷新和继续。目标工作台自己的会话就绪且归属相同时，仅当路径缺失或不同时使用自己的 save 和 flush 保存一次，expected_revision=0 同样有效。已有蓝图、首次同意、无工具或非 Git 停留在设置时也应记住操作，不能等到用户点击继续才保存。
2. 后台先挂 B 和直接切换结果两种顺序均安全。B 仅扫描一次，自动进入或首次输入按已确认版本继续，A→B→A 晚到不能串项目、覆盖草稿或重写同路径。目标保存错误仍可见、能重试，真实多窗口冲突仍阻止覆盖。初次打开未明确切换不因此新增写入。保留独立表单切换、同项目保存、旧宿主、取消、源保存失败和手动操作行为。
3. 补有价值的确定性回归，不删减现有 standalone 的有版本与无版本调用断言。宿主使用临时服务、Git 与 Chrome 复测先后顺序、已有蓝图、草稿、切换失败与手动确认，回退参考整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 16ff69d0 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
