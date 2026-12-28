# Studio 体验优化 37 · 蓝图策略和预算即时读取，编程工具在原缓存中继续预热

## 目标

打开蓝图时，工作台读取审批策略、回退与计费方式，编辑区同时读取预算和限额，施工画布也会读取并发设置。三处都不使用 model_catalog，却必须等待所有服务商检查并分别生成目录。8 个模拟工具每个 120ms，冷双读实测约 127ms。直接取消全部探测会把首次可选命令建议拖到约 363ms。复用原并发探测但不等待冷结果，双读约 7ms，首次建议与设置完整读取仍可沿用预热。

## 约束

只改 /api/config/roles 的显式轻量 GET、已有 _ProviderProbeCache、BatonApiClient、引导蓝图与施工三处调用及对应验证。沿用 SAFE-001、UI-001、UI-011、RFC-004。旧 API、设置页、发车、命令建议、模型目录、预设、审批、费用与权限全部保持。生产和合计相对 5cf2ddf9 各净增 <=0，复用相关处理与测试准备，不挤行、不删减断言或改等待要求。

### 并发与边界

仅明确 catalog=0 单值触发该分支，空值、重参、其他值不触发。正常角色读取或设置写入仍要等待探测和完整构建，不能把未完成结果当成已就绪。复用原按服务商的并发合并、锁外启动、过期与失效机制，不新增线程池、全局缓存、前端长期共享、探测次数或常驻循环。配置与工作区必须同一快照，原刷新和错误恢复、演示模式和仅实现旧接口的客户端不变。 基线已整合单次扫描内的元数据一致性，保留已有扫描代次保护和请求合并。轻量读取不可改变发车前和设置页的确认规则。

## 验收

1. GET /api/config/roles?catalog=0 返回完整默认、预算、限额、回退、计费、并发、审核、名称和工作区字段，只有 model_catalog 显式为空列表，既不等冷探测也不 build_model_catalog。沿用原 _ProviderProbeCache.check 添加默认等待冷结果的关键字参数 wait_for_cold，轻量分支对原 provider 集合发起已有预热且不读取未完成数据。完整请求并发到达依然等待同一次，失败可重试，失效后旧结果不可复活。
2. 仅 GuidedWorkbench 的蓝图策略与施工限额/并发、GuidedBrainstormStep 的当前预算/限额三处明确请求这种结果。不额外读完整接口。旧服务返回完整结构仍能消费，默认 getRolesConfig 与 getRoles、设置缓存、作用域与发车检查、鉴权、用户选择和工作区变更原样。普通新项目初载名单另有 26 号优化，不改变其调用和权限。
3. 补关键自动回归，验证冷读不等、正常情况仍等完整结果、参数退回与前端选择。宿主在模拟阻塞、异常和换代下比较实际业务结果和后续建议。不得访问真实服务商或外部配置。回退参考整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 5cf2ddf9 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
