# Studio 体验优化 25 · 可选预置不阻塞打开项目，保住用户刚保存的目录

## 目标

真实隔离浏览器中，工作树预置 GET 即使只读也持有配置锁，并挡在启动工具扫描前。人为增加 450 ms 检测，同一入口从约 480 增至约 890 ms，运行列表和实时事件首包也一起等。另在已加载页面，设置页保存 manual-shared 与 vendor 后，工具面板仍拿旧候选提示再次应用，点击后只剩 vendor。慢 GET 和正常网速都可复现。

## 约束

集中在预置 GET 快照、向导异步展示、与设置页的数据同步及应用推荐时保护既有手填项。保留真实文件检测、显式配置、校验和警告、初次阵容同意、工具就绪、工作区和草稿保存流程。不要碰真实用户项目、启动模型、改安全校验、锁内写入顺序、通用网络基础设施或其他功能。基于 4bec3c27 生产及合计净增各 <=0，提炼配置及测试准备重复逻辑，不挤行、改限时或删断言。

### 并发与边界

遵守 UI-001、UI-003、SAFE-004。项目切换时同一 client 可以复用。响应与可写内容需绑定 path、generation、当前加载轮次并防卸载。旧版无 generation 的测试按当前语义处理。不能由于慢 GET 让设置页等同一请求，也不能迟到覆盖用户刚更新的值。新配置不得被旧抽屉直接覆写，不得后台自动修改任何设置。

## 验收

1. GET /api/workspace/worktree-presets 在 config_lock 内仅捕获一致的项目、配置路径、稳定设置和代次，锁外完成候选、文件和警告检测。PUT 编辑仍原子。初次打开与切换均让可选预置后台读取，不挡工具扫描、continue、编辑和合理的表单操作。失败不阻塞，成功后仍有推荐与警告，providersOnly 不调用。
2. 设置页已保存或已刷新过候选后，再开向导不得展示过时版本、重复提示已应用选项、丢失手填目录。保证普通已加载、较早的向导 GET 迟到、设置页后台 GET 迟到、A→B→A、过期 PUT 和不同 client 都不会互相覆盖，沿用现有 projectCache 归属与写保护。应用前以最新当前项目配置为准，只合并用户选择的推荐，不重新引入已删除项，不允许用陈旧项取代较新的手填数据。
3. 补确定性测试，必须保留已有点击和竞态断言、path/generation 绑定与显式保存删除语义。宿主复测真实 Chrome 10 组和 450ms 锁等待，回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4bec3c27 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
