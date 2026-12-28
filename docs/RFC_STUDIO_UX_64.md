# Studio 体验优化 64 · Windows 发车复核命中同一项目已完成的工具检查

## 目标

Studio 发车时会复核编程工具。当前 _scan_launch_host 的预查使用原始路径字符串，cli_registry.scan_host_clis 使用规范凭据路径，两处在 Windows 大小写、扩展路径和等价拼写下不一致。实测同一份有效结果仍要两遍搜索 9 个工具，每次热查共 18 次，约 82 毫秒。对齐缓存键仍须检查每个二进制及密钥名称的当前状态。

## 约束

只改 src/vibebaton/web_server.py 的 _scan_launch_host 及 tests/test_launch_readiness.py 的对应覆盖。遵守 UI-011、WIN-020、DATA-013。相对 4b163b8a 生产和总量净增各 <=0，保留全部断言、原计时与角色检查。可复用相关测试装配，不能挤行。

### 并发与边界

复用 cli_registry._normalize_credentials_path，不另写一套。不能绕过每次发车的就绪校验，不以降低刷新频率或扩大缓存命中范围提速。保留过期、密钥变化、二进制变更、登录和安装清理、强制扫描、单独并发组、深复制隔离、原 cli_registry.scan_host_clis 签名和调用次数契约。不读写真实凭据、不调用外部模型。

## 验收

1. 同一凭据路径的等价写法在有效热查只解析每个工具一次，不二次进入 scan_host_clis。保持测试中跨两次发车只调用一次 scan_host_clis 的断言，并校验有效热查不发生二次路径搜索。
2. 不同凭据路径仍隔离，过期、零时效、强制刷新、密钥名和工具路径变化仍通过原流程校验。原有角色选择、退路、就绪拒绝、发车和失败处理均保留。
3. 自动化使用跨平台稳定的非规范路径夹具，确保修复前未命中、修复后通过，不用耗时断言。宿主将用普通及 Windows 扩展路径和真实 PATH 只读复核查找次数。回退参照整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4b163b8a --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
