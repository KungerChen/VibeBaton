# Studio 体验优化 26 · 打开项目时轻量读取服务商，避免重复认证检查

## 目标

GuidedSetupStep 只使用配置服务商的名字，却先取完整角色响应，等待预算、能力目录与每个服务商的探测，再扫描本机工具。隔离的 8 服务商模拟中只读名字也需 8 次额外检查。这些检查与实际工具就绪规则不同。目标是仅在向导取名字时不做无关探测，并保留实际工具扫描与后续就绪门禁。

## 约束

遵守 UI-011、UI-001、SAFE-001。只给 GET /api/config/roles 增加显式 providers=1 轻量读取，旧调用、完整请求、读写配置、检查规则、认证、术语与动态模型显示名不变。只改向导消费、BatonApiClient、小范围服务端与对应测试。无真实认证、安装、调用模型或修改用户配置。生产及合计相对 4bec3c27 均 <=0，优先合并相同职责下重复映射与测试准备，不可挤行、删断言、改时限。

### 并发与边界

新的只读投影不代替就绪结论。包含当前完整的已配置 provider ID（含未就绪项），顺序不变，workspace 保留 path/generation。旧服务器可能返回完整角色配置，向导和显示名注册须兼容。不要把不完整的投影当作完整 RolesConfigResponse 缓存。设置和 RightInspector 等仍走原整包。不能增加新查询中的凭据读取或命令、私密字段泄露。

## 验收

1. 仅明确 providers=1 返回 workspace 和精简的 providers 映射（每项最多附应有的 display_name，名字来源沿用已有对应逻辑）。不触发 provider_checks、_budget_config_payload 或额外 CLI、目录构建、敏感字段读取。常规 /api/config/roles 保留全量响应和原行为。
2. 向导首次进入和换工作区时仅获取轻量列表，保留旧 fake/client 的 getRoles fallback 与 demo 行为，旧后端返回完整响应时也正确解析。保留动态显示名，不在设置缓存放轻量数据，工具缺失及部分就绪的提示、重新扫描、授权和提示不改变。防止项目切换后的旧列表更新当前项目。
3. 补充完整与轻量两路关键测试，证明未触发无关检查、保留名称及默认行为。宿主以隔离服务和浏览器验证，回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4bec3c27 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
