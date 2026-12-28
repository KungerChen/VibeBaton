# Studio 体验优化 68 · 将项目和工具检查绑定到刚读到的目录代次

## 目标

两次实际读取之间另一个窗口可以先切换项目。同一路径切走再切回，路径相同也不是同一代。GET 后客户端继续按单独路径扫描，收到无归属的结果会把旧检查当成成功。在暂未合入的服务端候选 028920ea 中，扫描接口已有可选 expected_workspace，能在扫描前后拒绝旧代。现为向导添上这项信息。

## 约束

只改前端扫描请求和必要测试。保持兼容没有 generation 的旧服务、原来的显式目录参数、force、AbortSignal、可选调用、登录焦点、安装、补扫、密钥变更、抽屉和预发车排队。不得减少校验、重试冲突、修改服务端或扩展写操作。以 be1b8bc8 为候选基线，生产和合计分别净增 <=0，合并重复测试装配与相同逻辑，不挤行、不改门禁或删断言。

### 并发与边界

沿用 UI-001、UI-003 与工程中的 isWorkspaceIdentity。优先采用 scanCliRegistry(repoPath?,force?,signal?,expectedWorkspace?:WorkspaceIdentity)，只在具备可信 path 和 generation 时按 server 约定发送 JSON expected_workspace:{path,generation}，严禁把整个 WorkspaceInfo 写入请求，更不能用输入框内容。真实远端限制和权限不变。GET 中的新信息不能改借另一次请求或旧视图的代次，不能只靠请求取消。

## 验收

1. 首次加载、延迟扫描、完整重查、重新检查、候选工作区选择、登录或安装后的工具重扫和发车前复核都在已有身份时带上相应绑定。每个同轮探测及凭据变动补扫保留相同工作区，跨代不能合并在途请求。同目录用户主动刷新应该仍有效，未选输入路径不能改变检查的项目。
2. 服务端 WORKSPACE_CHANGED 在当前请求不能转换为成功或允许推进。被替换的请求、前一代错误可以按原逻辑丢弃。较旧服务没有身份时的请求体和参数保持兼容，不向用户发起的其他调用添加全局身份。保留慢请求手动替换与发车前不可取消规则。
3. 断言 body 的完整集合、首次/重查/切换和受保护的回包、可选身份缺失、延迟以及键盘场景，确保原有覆盖。用相同的测试装配消除重复。宿主在两端联合验证 409、晚到回包、切换、同名新代、正常仅一次写入和真实连接取消。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base be1b8bc8 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
