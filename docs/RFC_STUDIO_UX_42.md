# Studio 体验优化 42 · 打开项目时按服务商和型号线查找场景推荐

## 目标

项目启动与切换都会读取场景表。recommend_scene_table 给六个场景选模型时，逐个拿整个目录查同系列更新。合成 3000 个模型时，120 次 latest_in_line 合计检查 36 万个候选。在保留原比较器的隔离对照里，先按服务商和型号线归类可把这组候选缩到 14 个，单次推荐约 266→37 毫秒。

## 约束

仅改 scene_mode.py 的推荐筛选与 test_scene_mode.py。沿用 RFC-004、HTTP-007、TEST-009，全部合成数据，禁止更改型号线规则、有效性、就绪、版本和排名规则、服务商次序、功能开关、用户配置和接口。体量相对 dcb7b8bc 生产与合计净增各 <=0，合并局部重复处理、测试准备，不挤行、不删除原验证。

### 并发与边界

索引只活在单次推荐中，不替换完整目录、旧代表型号仍可用、不同项目及同一列表下一次更新后必须重算；不改通用 latest_in_line 和 _best_successor，保持选择时的顺序和各种回退，不能假定官方、提要和本机列出的模型等价。

## 验收

1. 单次 recommend_scene_table 按 provider_listed 与 model_catalog.model_line(id) 限定每次 latest_in_line 的候选，保留原目录次序、可用状态检查、供应方归属、代表型号已下架、同版本并列和同线更新行为。避免对无关条目成百次扫描，不引入跨次缓存。
2. 保留各槽位的配置、角色能力、CLI 优先、努力档位、等级、排名、实际选项与不可用时的默认回退。feed-only 不能成为自动升级的来源。相邻调用改变输入不会复用旧结果，未就绪、不提供同线及无版本条目保持原样。
3. 用合成目录和可核对的比较回归验证语义与查找规模，保留旧断言。宿主对比 21 组工具、型号线、榜单、边缘和同名场景，记录命中候选与接口耗时。回退参照整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base dcb7b8bc --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
