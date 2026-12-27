# Studio 体验优化 40 · 并行读取独立工具的本地模型，缩短手动复查等待

## 目标

强制检查项目时，默认本机模型发现依次等 agy models、gemini --list-models 与 claude --help，每个命令都有自己的超时。3 个模拟 75 毫秒探测合计约 234 毫秒，在保持原合并规则的隔离对照中，并行后约 76 毫秒。目标是让用户少等，同时保留工具可用性、错误回退、目录次序和持久化规则。

## 约束

只改 model_catalog.py 及其单元测试。遵循 RFC-004、WIN-020、WIN-023、TEST-009，只用离线替身。不得实际使用用户工具、密钥、联网或执行登录。相对 4b163b8a 生产和合计净增各 <=0，可提炼三处相同的 CLI 调用、结果装配和测试准备，不挤行、不删行为与断言、不改超时。 用原模拟接口验证，不调用真实模型或登录。保持默认强制复查以及普通与强刷交错的原有隔离。

### 并发与边界

只在 _collect_local_and_vendor_probes 的模型与声明探测都为真正内置默认实现时并行。保留原先显式 run、which、单独调用和替换的探测函数，不把注入函数并发化或静默绕过。保持跨请求 _REFRESH_LOCK、_CACHE_LOCK、默认函数延迟绑定、环境开关和公开返回值。保留默认工具解析、无窗口、参数、编码、单工具超时、成功过滤和分组回退。

## 验收

1. 内置默认组合将三个本地命令并行，峰值至多 3，每项最多执行一次。保留速度探测在前、厂商探测在后、AGY→Gemini→Codex 的合并次序，不依赖完成顺序。只在全部本地结果确定后合并，调用完成时不残留本轮工作线程、后台写入或跨轮共享。
2. 某条缺失、超时、非零退出或解析为空时保留原语义，其他工具成功结果仍可用。保留单独调用和注入实现的串行顺序、异常分组回退、禁用某一组和原有刷新并发行为。线程资源不足时仍能按原顺序合并。已经入队的任务可能在创建线程失败后执行，不能无条件补跑；等本轮线程都退出后只补未执行的任务，空结果也算完成。
3. 用事件或屏障证明真正并行、乱序装配、异常和原有注入顺序，不用真实 CLI 或绝对耗时门槛。引擎保留全套已有探测与并发测试。宿主复测 45 组功能和 45 组故障样本，回退参考整合前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4b163b8a --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
