# Studio 体验优化 63 · 项目检查取消后正确收尾成功和出错响应

## 目标

已整合预设读取和冲突保护。基准 4b163b8a 实测 36 次回环 TCP 复位均打印异常，6 次中断后纠正提示均未重现。此前第 47 期只处理了成功响应等少数出口，留下 18 个错误响应断开样例，会把真正业务诊断与传输异常混在一起。还曾有不相关测试修补。本期从干净的整合版重新限定六个入口，独立完成、验证和复审。

## 约束

仅修改 src/vibebaton/web_server.py 和 tests/test_guided_session_api.py、tests/test_web_server.py 直接相关部分。按 6 个已经匹配的处理器区分断开，保留响应错误状态、提示去重和原来的锁操作、鉴权先后、CORS、SSE、远程和非目标行为。禁止修改无关测试及超时、全局异常处理或日志，遇到无关失败上报宿主。遵守 SAFE-001、SAFE-008、DATA-005。生产和合计相对 4b163b8a 各净增 <=0，复用相同准备，不删断言或挤行。

### 并发与边界

不允许通用吞异常、对所有请求静默或用连接状态猜测。仅对 _get_guided_session、_get_workspace_info、_get_workspace_worktree_presets、_get_lineup_profiles、_get_cli_registry、_post_cli_registry_scan，捕获 end_headers 或 wfile.write 真实传输阶段的 ConnectionAbortedError、ConnectionResetError、BrokenPipeError。准备、鉴权、序列化、CORS、读取、业务、发送后失败照常记录。无额外网络、重启、缓存、账本、存盘、重试或请求协议。收到发送成功的结果不等于用户已阅读。 同一处理器直接成功和映射到 _dispatch 错误分支的 400、500 等均适用。真实业务异常照常诊断一次，若写回该错误时对端又已断开，不要出现第二份堆栈。只在通过路由和鉴权后标记，标记不得串到下一次 keep-alive 请求。

## 验收

1. 对指定六路，断开时关闭本次连接，停止写出且不发第二次 500 或打印异常栈。正常消息和 CORS 仍完整，不能扩大到其他端点或业务阶段，底层发送失败与业务异常的语义分开。 覆盖 _BadRequest、_SessionIOError 及业务 RuntimeError 后写错误响应连接恰好断开，前两项无附加日志，后一项保留原堆栈一次。
2. _get_lineup_profiles 继续在原锁内先去重。仅在本次新增提示签名且本次网络写出确知断开时，持 _LINEUP_PROFILES_LOCK 对原先持有的那个集合 discard 原签名。保留其他请求已确认的签名、跨站保护、并发保存后新集合中相同签名，响应期间不占锁。无第二次读取或保存。
3. 补可重复的响应与提示测试，包括成功后只展示一次、断开后重读及非目标出错保持原样。里程碑通过后宿主再以真实回环复位、并发故障注入和重启对照核验 239 项，正常业务不增加外部开销。回退参考为合入前提交。 补真实目标处理器的代表性 400 和 500，以及非目标和提示验证。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4b163b8a --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
