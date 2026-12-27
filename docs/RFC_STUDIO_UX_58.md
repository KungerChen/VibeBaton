# Studio 体验优化 58 · 在并发扫描和阵容保存合流版验证单次检查结果一致

## 目标

从已整合 20、24、26、30、44、21、29 的 1b44d082 出发。36 的工作流曾对无关测试做结构变更，正式交接 06b5fb97 已还原该文件。交回时该路径不在任务权限内，原里程碑未通过，保留现场。只取正式交接中六个与工具检查相关的 Python 文件差异，重新适配和核验。在原始兼容设置下，合成 32 个本机 DSH 配置、暖扫描时一次 /api/cli-registry/scan 重读注册表 6 次、枚举配置目录 69 次、读取文件状态 2208 次。同一请求中途目录变化时，名称、可用性、下一步建议可能来自不同版本。只在一次响应内复用，下一请求仍重新读取。

## 约束

范围限扫描响应、cli_registry、credentials 与 dsh_profiles 的必要元数据读取及定向回归。沿用 SAFE-001、UI-011。保护凭据和配置，不在响应、缓存、日志、测试写入真实密钥或路径，禁止改变探测逻辑、登录校验、安装、强刷、权限、安全检查和持久化。生产与合计相对 1b44d082 净增各 <=0。提炼同职责重复实现与测试准备，不移除断言，不挤行、不改时限。 前端、无关测试和全局配置不得改动，尤其是 web/src/lib/landingRender.test.ts。不得调整门禁或时限。

### 并发与边界

注册表、DSH 映射、引用和当前配置只沿本请求显式传递，不放入进程公共状态、长生命周期缓存或跨线程环境。强扫原有读取顺序与显式失效保留。不得扩大锁范围、跨项目共享派生结论，或让同键并发扫描合并失效。保留对外函数缺省参数和原有调用点含 build_recommended_lineup、discovered_dsh_display_names、_driver_provider_ids(driver)，空集合与未传参数严格区分。

## 验收

1. _run_cli_registry_scan 每次只 load_cli_registry 一次，复用其扫描、按 id 查找、prereq_status 与推荐。一次响应至多一次 discover_dsh_providers 及一次配置版本遍历，现有发现和优先级不变。ready、keys_needed、providers_ready、推荐、显示名、_next_step_notes 都基于同一份 DSH 和注册表数据，避免重复推导。暖读仍获取本次新鲜引用、HTTP 键是否存在及顶层运行时状态，缓存中 driver 的 prereq_missing 不被偷偷改写。
2. 普通、无工具、缺登录、缺密钥、目录缺失或存在但空、无效项、自定义与内置重名、注册表与目录同路径更新、并发不同项目和强制刷新保持旧口径。无目录时的 dsh_deepseek 与存在空目录时的默认发现不能混淆。内置 dsh_opencode 对 OPENCODE_API_KEY 的优先级及任意非 dsh_ 自定义配置的识别不变。响应只含既有公开信息且跨请求不会污染。
3. 补确定性回归，不触及真实 CLI、配置或外网。宿主按 60 组隔离输入核对稳定响应完整哈希、请求中途换代、读取次数和合并探测行为。合流 30 后另核探测路径晚变，回退参考整合前提交。 在只含虚拟环境占位 DEEPSEEK_API_KEY 时单例仍通过并完整还原环境，其他服务商检查不读用户资料。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 1b44d082 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
