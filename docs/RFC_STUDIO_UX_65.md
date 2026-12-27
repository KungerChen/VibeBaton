# Studio 体验优化 65 · 检查工具时由服务端复核项目身份，切换项目后丢弃旧结果

## 目标

打开目录有时碰上另一个窗口切换项目。现有 GET 后再 POST 读取工具，从发出 POST 到工具返回之间若工作区已切换而事件流还未通知，旧响应仍可能让页面短暂显示已就绪。隔离页面已在换到另一个目录与相同路径换代两个场景复现。实际发车已有独立保护。这里先为服务端读取增加可选的工作区身份核对，兼容原客户端。

## 约束

本期只改 POST /api/cli-registry/scan 的服务端与回归，后续单独由向导携带身份。沿用 _expected_workspace(body) 和 _check_run_workspace，保留所有旧用法与身份认证、仅本机显式 repo_path 的原有权限、长扫描与强制刷新在锁外执行的约定。不要改变扫描或目录缓存行为、安装、登录、助手或日志、不增加探测。保留 _post_cli_registry_scan_locked 与 _run_cli_registry_scan 的内部调用约定。生产与合计相对 4b163b8a 各净增 <=0，复用同类检查与测试装配，不挤行或删减断言。

### 并发与边界

遵循 UI-003、SAFE-003、SAFE-008、SAFE-009。鉴权、远端与代理显式路径的限制仍在解析身份之前。无 expected_workspace 时响应、可选 repo_path 和 force 以及旧客户端能力完全相同。仅可选请求 JSON 增加现有同名身份字段。无需在通用调度持锁。不要把扫描、文件系统、模型刷新、网络发送或阻塞测试放进配置锁。

## 验收

1. 认证后读取可选 expected_workspace，格式与现有解析器一致。缺失时按原路径，非法身份 400。带身份且路径或代次与当前工作区不同，在准备扫描前返回 409 WORKSPACE_CHANGED，不应执行扫描。显式 repo_path 合法时也必须与绑定目标对应，避免拿当前身份扫描另一个项目。明确指定其他目录的旧请求继续可用，远程显式路径请求即使带错误身份仍按原先 403。
2. 在原短锁内验证并固定输入，慢扫描、已有强制刷新继续在锁外。带身份的请求在回复结果前短暂重新锁定并核验。若同路径换代或另一目录已生效，丢弃过时的成功结果并返回 409，不能把旧快照伪装为当前成功。保持无身份原请求的锁和结果语义，不影响其他工作区和助手请求。
3. 补确定性 API 级回归，覆盖当前、身份错误、扫描中切换、同名换代与无身份原路径。不能通过真调用厂商工具测试。宿主另用临时 Git 工作区与真实回环 HTTP 验证延迟扫描不挡切换，认证与原有返回保持一致，合并前提交作回退参照。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4b163b8a --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
