# Studio 体验优化 43 · 打开项目和设置场景时跳过用不到的整套工作流推荐

## 目标

每次打开和切换项目都会请求 /api/scene-mode。场景表只使用就绪服务商与模型目录，却每次构建评审团、默认阵容和精简阵容。在自定义 CLI 并发保持相同的隔离对照里，3 千个模型有榜单的 GET 从约 89 毫秒降至 28 毫秒。目标是复用蓝图模型列表的轻量就绪路径，减少每次进入时的重复计算。

## 约束

仅切换场景表 GET 和 PUT 的就绪读取到已有轻量路径，必要时调整轻量标识的命名及其定向测试。参照 UI-003、RFC-004、HTTP-007、TEST-009。不要修改场景定义、榜单、用户开关、目录刷新、选型规则、完整预检、发车与正式推荐，不触及真实工具、配置或帐号。生产和总量相对 00de843b 净增各 <=0，复用已有职责，勿挤行、删减断言。

### 并发与边界

保留工作区和配置一致读取、真实探测、未注册自定义 CLI 至多 4 并发和凭据验证，既有禁用与错误回退语义不变。PUT 在等待前与持锁写入前的两个 expected_workspace 校验必须保留。禁止跨次复用结果、减少检查或用空数据替代真实推荐。

## 验收

1. GET、PUT 使用同版模型和当前 providers，不需要默认组队、panel、额外榜单或隐含工作流的计算。优先复用上轮蓝图轻量读取。场景独立榜单、配置和型号线选择保持原样，state=off 或 unset 也需要完整返回推荐、可选项目、保存表和自动调整。
2. GET、PUT 保存前和保存后的响应、开关状态、定制表、选项顺序、已选角色都与原先一致。工作区改变仍返回正确冲突且不能写入，已有检查和失败处理一处也不能省。其他所有读取，尤其正式推荐与发车预检，不因此进入轻量模式。
3. 新增确定性回归覆盖轻量路径与开关、选项、写入边界。宿主用独立接口对照 29 个场景和 21 组型号线，并核对 3 千项输入，回退参照合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 00de843b --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
