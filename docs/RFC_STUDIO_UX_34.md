# Studio 体验优化 34 · 加快 Windows 本地启动前的空端口确认

## 目标

Windows 本地静默启动在关闭旧实例前和启动新服务前各确认一次 127.0.0.1 监听状态。临时空端口的连接探测两次约 809 ms，独占绑定验证后立即释放的隔离对照约 0.6 ms。保留两次确认与所有版本和实例身份校验，缩短空端口常规路径。

## 约束

仅限 src/vibebaton/studio_launcher.py 和 tests/test_studio_launcher.py 的检查及相关测试。沿用 WIN-014、WIN-020、WIN-023。保持现有进程选择、回收、运行证明、构建依赖和资源校验、就绪握手、主机参数、原超时和错误语义。不借此改变旧版本、鉴权、启动器界面、入口及脚本。相对 16ff69d0 生产和合计净增各 <=0，消除本职责重复构造，不得挤行、删断言或放宽测试。

### 并发与边界

只在 Windows、明确 127.0.0.1、常规有效非零端口且支持 SO_EXCLUSIVEADDRUSE 时尝试。仅独占绑定成功且已释放时可直接认定当次没有监听，不 listen、不长占，也不视为保留了端口。绑定失败、选项或套接字失败、其他地址或平台等一律保留原 create_connection(timeout=0.4) 判断。失败不能推断为占用，更不能触发额外进程清理。

## 验收

1. 空端口的两次检查仍各自执行，走独占绑定后释放而无连接等待。对 Windows 其他场景和非 Windows，原有监听判断及错误行为保持。成功和失败都关闭临时 socket。
2. 已占用、仅绑定未监听、绑定失败和旧进程退出前后均按原监听语义处理。健康检查和版本核验必须继续拒绝身份不符、错误端口、过早退出及仅凭 200 或 401 的成功。保留重定向及本机进程路径保护和 .cmd 规则。
3. 补确定性自动测试，隔离真实端口或模拟套接字验证分支，禁止用固定真实服务端口、停止用户进程或用计时时限作绿灯。宿主在 Windows 临时项目独立端口测试原生启动、首页与构建资源。回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 16ff69d0 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
