# VibeBaton 开发经验积累与教训总结

本文沉淀了 VibeBaton 从 Phase 1 到 Phase 31 自举演进、Studio 助手重构、Windows 适配及多渠道模型实测中积累的工程经验、典型踩坑与已验证的解法，供后续设计、排错与代码评审直接参考。

---

## 一、HTTP 传输、流式响应与多模型渠道接入

### 1. HTTP Keep-Alive 连接复用优先于盲目引入 WebSocket
<!-- lesson: HTTP-001 | HTTP 连接复用与 SSE 尾块排空 | Keep-Alive WebSocket TTFT 连接池 断线 ResponseNotReady | src/vibebaton/assistant_transport.py -->
- **误区**：听到某渠道“支持 WebSocket 可大幅降低 TTFT”就想在设置里加强制开关。
- **真相与代价**：
  - 实时核查 OpenCode 目录（`opencode` 97 个模型、`opencode-go` 39 个模型）与本地 `~/.dsh/profiles`，**公开推理接口目前仍走标准 HTTP + SSE，并未提供 `wss://` 推理端点**。
  - WebSocket 不会提高服务端模型的生成吞吐（tok/s），只能省掉 TCP/TLS 握手（约 50–400ms）；而跨国网关 2s+ TTFT 的大头是网关路由、上游排队与 Prefill。强上 WebSocket 还会带来新依赖、代理易断连与心跳重连维护成本。
- **已验证解法（[assistant_transport.py](../src/vibebaton/assistant_transport.py)）**：
  - 用纯标准库实现线程安全 LIFO `_ConnectionPool`（空闲 TTL `55s`、单目标上限 `4`、全局上限 `16`、`atexit` 清理），默认带 `Connection: keep-alive`，全 HTTP 渠道零副作用通用。
  - **关键细节**：
    1. **SSE chunked 尾块排空**：`_read_stream` 读到 `data: [DONE]` 后，`HTTPResponse` 往往还没读走最后的 `0\r\n\r\n` 结束块，`isclosed()` 仍为 `False`。归还前需设 `0.5s` 短超时排空尾块，既防止 `ResponseNotReady` 又避免异常代理阻塞 60s。
    2. **陈旧连接透明重试**：复用空闲连接若遇服务端/代理静默踢线（`RemoteDisconnected` / `BadStatusLine` / `BrokenPipeError` / `ConnectionResetError` / `ConnectionAbortedError`），自动丢弃旧连接并以新建连接重试一次。
    3. **Mock 隔离**：连接池 key 必须包含 `connection_class`（`(connection_class, scheme, host, port)`），且 `conn.sock is None` 或 `response.will_close` 为真时不入池，避免单测打桩污染真实连接。

### 2. OpenCode Go 会话亲和头与前缀缓存
<!-- lesson: HTTP-002 | OpenCode Go 会话头与缓存命中 | MissingSessionID 400 前缀缓存 | src/vibebaton/opencode_api.py, src/vibebaton/assistant.py -->
- **踩坑**：直连 `https://opencode.ai/inference/go/openai/v1/chat/completions` 不带会话头会直接返回 `HTTP 400 (MissingSessionID)`；同时前几轮冷跑发现 OpenCode 侧缓存命中为 0。
- **解法（[opencode_api.py](../src/vibebaton/opencode_api.py)、[assistant.py](../src/vibebaton/assistant.py)）**：
  - 对 `/inference/go` 路由自动补齐 `x-opencode-session`（聊天透传 `session.session_id`，独立探测使用进程内稳定的 UUID），既满足校验，又让同一会话尽量路由到同一节点以命中服务端自动前缀缓存（OpenCode Go 缓存读价仅为普通输入的 1/50）。
  - 系统提示词前缀保持字节级稳定，不把动态时间、随机 ID 插在前缀开头。

### 3. DeepSeek V4.1 Flash 多渠道与速度档位实测规律
<!-- lesson: HTTP-003 | DeepSeek 多渠道速度与调用成本实测 | DSH TTFT 吞吐 Fast Ultra 速度档 | src/vibebaton/opencode_api.py, src/vibebaton/pricing.py -->
同题（Python 语义陷阱 + `min_swaps_to_palindrome` 17 用例校验，`reasoning_effort="high"`）实测结果：
- **官方 API（`deepseek-flash`）** 是综合平衡最优：TTFT 仅 `0.27s`，生成吞吐 `~222 tok/s`（非高峰单价最优，工作日部分时段 2× 高峰倍率）。
- **OpenCode 速度三档同权重不同池**：Standard（1×，`~80–104 tok/s`，全天无高峰倍率）、Fast（5×，`~653 tok/s`，相对 Standard 提速 ~8.2×、相对官方 API ~3×）、Ultra Fast（10×，`~875 tok/s`，仅比 Fast 快 ~34%）。**Fast 是“时间换钱”甜点档**；Fast/Ultra Fast 提升的是解码吞吐，TTFT 仍集中在 `2.2–3.0s`。
- **OpenCode Go 等效于 Standard 池**：实测生成吞吐 `75–152 tok/s`，走订阅额度但同样受工作日高峰 2× 扣额影响。
- **施工节点 vs Studio 助手分工**：
  - 后台施工依赖 Agent 工具循环，必须走 CLI/DSH（推荐 `dsh_account` / `dsh_deepseek` / `dsh_opencode`）；注意 DSH 会注入约 `8k` token 的工具 Schema 与系统提示词（`--json` 非逐字流式），且 `dsh_opencode_api` 对 `deepseek-v4.1-flash` 曾漏配 `reasoningEfforts`。
  - Studio 助手自带轻量只读工具，**直连 HTTP 明显优于套一层 DSH**（省去 2.5–4.2s CLI 冷启动、8k 无关工具前缀，且支持真逐字流式与完整用量回报）。

### 4. 厂商协议兼容、思考强度与上下文窗口
<!-- lesson: HTTP-004 | Anthropic 工作区头与转发协议 | Anthropic 鉴权 工作区 | src/vibebaton/anthropic_messages.py, src/vibebaton/opencode_api.py -->
- **Anthropic 组织级密钥与原生接口**：Org Key 访问 `api.anthropic.com` 需带工作区头与 `anthropic-version`（`20261208-anthropic-workspace-key`、`20261208-anthropic-http-provider`），而经 `opencode.ai/.../anthropic` 转发改用 `Authorization: Bearer`。
<!-- lesson: HTTP-005 | 工具 Schema 和流式参数被端点拒绝 | 400 422 oneOf stream_options | src/vibebaton/assistant_transport.py -->
- **工具 Schema 兼容性**：部分 OpenAI 兼容端点拒绝顶层 `oneOf` 并返回 400（`20261208-real-endpoint-acceptance`）；部分端点不支持 `stream_options`，遇到 400/422 提示拒收时需自动剥离 `stream_options` 后重试（[assistant_transport.py](../src/vibebaton/assistant_transport.py)）。
<!-- lesson: HTTP-006 | 思考强度与速度档校验 | effort fast 档位 | src/vibebaton/model_catalog.py, src/vibebaton/cli_registry.py -->
- **思考强度单一事实源**：思考档位与速度档（`@effort+fast`）必须由工具/目录/Feed 数据统一校验并规范化，不能在各处硬编码猜测（`20261127-effort-source-of-truth`）。
<!-- lesson: HTTP-007 | 模型切换和手动上下文窗口 | contextWindow 上下文 窗口 | src/vibebaton/model_catalog.py, web/src/components/settings/AssistantSettings.tsx | UI-004 -->
- **模型上下文窗口全链路自动对齐**：助手的 `context_window_tokens` 不应写死 `128000`，而要从 DSH YAML（`contextWindow`）、OpenCode 目录、内置模型表和自定义 `/models` 响应透传到前端；切换模型自动更新，用户手动改写后则保留手改值。
<!-- lesson: HTTP-008 | 工具循环与实际请求次数 | 账单 重复请求 tool loop | src/vibebaton/assistant.py -->
- **Tool Loop 计次认知**：助手单次提问若触发 $N$ 轮工具调用，账单与用量日志会出现 $N+1$ 次 API 请求，属于标准的多轮回传机制而非异常重复。

<!-- lesson: HTTP-009 | 取消与超时期间的已交付用量 | 计量 回执 费用 超时 取消 asyncio timeout | src/vibebaton/http_provider.py, src/vibebaton/cli_runner.py, tests/test_unattended_dispatch.py | HTTP-008 -->
- HTTP 响应已交付、等待协程还没恢复时，外部取消或请求超时都可能让计量遗漏已上报的费用。
- 对已启用整期计量的运行，沿用协议解析器读取已到达的响应。区分明确的零值和未知费用，保留原取消或超时结果，不等待迟到响应，也不补发请求。
- 用本地传输替身控制交付与唤醒顺序，分别核对费用、调用次数和终态。见[计量复测](../LOG.md#20261226-092929-audit-http-delivery)。

<!-- lesson: HTTP-010 | urllib 重定向剥离敏感头、拒绝时关闭连接并尊重单测 urlopen 打桩 | urllib 重定向 redirect add_unredirected_header _SafeRedirectHandler _NoRedirectHandler fp.close urlopen monkeypatch 健康检查 | src/vibebaton/credential_verify.py, src/vibebaton/http_provider.py, src/vibebaton/model_catalog.py, src/vibebaton/opencode_api.py, src/vibebaton/pricing.py, src/vibebaton/studio_launcher.py | HTTP-001 SAFE-001 -->
- `urllib.request.Request(..., headers=...)` 默认把请求头放进 `headers`，遇到 3xx 重定向时 `HTTPRedirectHandler` 会把 `Authorization` / `x-api-key` 等敏感头原样转发到跳转目标；默认处理器也未拦截非 `http`/`https` 跳转，拒绝跳转时若不关闭响应句柄 `fp` 会泄漏套接字，而本机健康检查（`studio_launcher`）若跟随重定向可能被诱导跳离回环端点。
- 认证与敏感头须通过 `request.add_unredirected_header(name, value)` 写入；外部请求统一挂载 `_SafeRedirectHandler` 校验目标协议为 `http`/`https` 且具合法主机名，拒绝跳转前若 `fp` 存在须先 `fp.close()`；本机启动器健康检查使用 `build_opener(ProxyHandler({}), _NoRedirectHandler())` 显式禁用重定向；各模块切换自定义 opener 时须对比模块加载时捕获的默认 `urlopen` 与当前 `urllib.request.urlopen`，检测到已被单测 monkeypatch 时仍调用当前 `urllib.request.urlopen`，避免绕过既有单测打桩（`e1297612`、`8643597a`、`a92d846d`）。

---

## 二、多模型编排引擎与自举施工

### 1. 外部 CLI 故障不能当成“代码被驳回”
<!-- lesson: ENG-001 | 评审服务失败与代码驳回分流 | 认证 过期 超时 fallback 返工 | src/vibebaton/engine.py, src/vibebaton/cli_runner.py | ENG-003 -->
- **教训（`20261206-claude-cli-auth-expired`、`20261207-engine-reviewer-fallback-and-reopened-tasks`）**：`claude` 登录过期导致里程碑评审连续失败时，旧逻辑把它误判为 `MAJOR_REWORK`，反而触发修复轮改坏代码。
- **解法**：区分“评审服务调用出错（认证/超时/进程异常）”与“评审明确驳回”。评审调用出错依次走备用模型，全失败则停下等人介入，绝不自动当驳回触发返工。
<!-- lesson: ENG-002 | 按评审意见严重程度决定返工 | 分级 review 拒绝 | src/vibebaton/engine.py -->
- **评审意见分级（`20261210-review-tiers`）**：只有真实影响正确性或场景闭环的问题才触发返工，避免模型因吹毛求疵陷入无限修补。
<!-- lesson: ENG-003 | 只读 CLI 的长提示词和空回答 | agy 诊断 stream-json denied_actions | src/vibebaton/cli_runner.py, src/vibebaton/rfc_format.py -->
- **只读调用的空回答也是故障（`20261207-160000-post-p15-fixes`，`1dcc144`）**：失败诊断一直返回“无法判断”。根因是诊断提示词约 36KB，超过 `cli_runner` 的 20000 字参数上限后被换成“去读文件”的指针，而 `agy` 只读调用读文件被拒、回答为空，被记成 `undetermined`。解法：`agy` 只读调用改走 stream-json 标准输入，`denied_actions` 加空回答记为调用出错。
<!-- lesson: ENG-004 | 修复预算耗尽前按故障类型排查 | 里程碑 熔断 故障注入 | src/vibebaton/engine.py -->
- **同类问题按整类修，不逐个修（`20261213-042112-p29-1-final-review`，`9c430b6`）**：里程碑评审每轮只报当轮复现的那一个问题，引擎每轮只修那一个，而修复额度只有两轮，Phase 21 的 M1 和 Phase 29.1 的 M1 都因此熔断。人工接手时先归类（如写盘失败分“必须成功”与“顺带维护”两类），配一张故障注入测试表，再做一轮对抗审查，一次通过。里程碑过大也会放大这个问题，Phase 22 起拆成纯函数、引擎、接口、界面四段。

### 2. 进程锁、并发回收与中断恢复
<!-- lesson: ENG-005 | 审批和续跑时的进程锁交接 | 僵尸锁 双写 暂停 恢复 进程锁 | src/vibebaton/db.py, src/vibebaton/engine.py, src/vibebaton/web_server.py -->
- **教训（`20261128-engine-decision-pause-stop`、`20261204-041500-stale-running-read-recovery`、`20261207-043536-p14-m3-diagnosis-workspace`）**：守护进程崩溃或审批切换时，若不等待前一个执行者退出就立即续跑，会出现双写冲突或锁卡死。
- **解法**：
  - CLI/MCP/Studio 的批准与继续操作先等待前一个执行者退出（最多 10 秒），等不到则拒绝；
  - 在途批准的暂停任务要在同轮重新派发；
  - 读路径发现锁对应进程已退出时自动回收僵尸锁并提示恢复；
  - 同步审批等接口必须在返回成功响应**之前**释放执行锁（`20261210-190811-p23-m1-sync-approval-cleanup`）。
<!-- lesson: ENG-006 | 守护进程仍按旧门禁超时运行 | 600 1800 超时 重试 daemon exit=124 | src/vibebaton/gates.py, src/vibebaton/web_server.py, tests/test_web_server.py | TEST-003 -->
- **门禁上限已改为 1800 秒，M3-T5 仍连续三次在 600 秒超时（`exit=124`）。**
  守护进程仍在运行旧代码。重启 Studio 后点“重试失败任务”，从 `daemon_spawned` 找到新进程，确认它加载了 1800 秒的上限。
  M3-T5 第五次尝试通过，随后 M4、M5 通过。见 [失败与重试](../LOG.md#20261204-081900-failed-run-retry-decision)和[续跑结果](../LOG.md#20261204-163500-plain-criteria-explanations)。

<!-- lesson: ENG-012 | 原审批和后续发车绑定同一张卡 | 幂等 重放 续跑 CLI MCP daemon_launch | src/vibebaton/db.py, src/vibebaton/cli.py, tests/test_cli_mcp_executor_wait.py | ENG-005 -->
- 旧指令重发时，待办列表可能已经为空，或第一项已经是另一个问题。按当前列表补全原审批会报错或替下一张卡发车。
- 新式待办把原决策号保存在内部幂等回执中。启动事务再次核对该决策，已发车只回放结果，缺少原始身份的旧回执不能用于发起新的执行。
- 分别模拟重放前移除或更换待办、原调用尚未发车、已返回进程号，核对人工作答次数和启动次数。见[审批重放](../LOG.md#20261226-093800-audit-replay-queue)。

<!-- lesson: ENG-013 | 排队的诊断和追问必须对应同一次失败 | 失败轮次 重试 追问 诊断 受理 failure_epoch | src/vibebaton/diagnosis.py, src/vibebaton/web_diagnosis.py, tests/test_failure_diagnosis.py, tests/test_unattended_diagnosis.py | ENG-005 -->
- 等待选择模型、取得写锁或等待上一轮追问期间，原任务可能重试又失败。前后都显示 FAILED 也可能是两个故障。
- 受理前绑定失败轮次，在登记开始事件的事务内复核并分配诊断号。追问拿到最新事实后再比对状态和轮次，旧报告不能与新故障一起发给模型。
- 用排队时重试、重试又失败及未改变运行三种顺序，核对派发、提示词、结算和对话轮数。见[诊断受理](../LOG.md#20261226-092913-audit-diagnosis-turn)和[追问复测](../LOG.md#20261226-093800-audit-replay-queue)。

<!-- lesson: ENG-015 | 子进程监控循环用 asyncio.wait 即时唤醒并同步更新取消竞态桩 | asyncio.wait asyncio.sleep 轮询 唤醒 子进程 监控 取消 竞态 cli_runner | src/vibebaton/cli_runner.py, tests/test_gate_process_cleanup.py | WIN-002 TEST-009 -->
- 子进程监控循环若用无条件的 `await asyncio.sleep(0.1)` 轮询 `finished.done()`，即使子进程在几毫秒内退出，也会白等完整的 100ms 周期，拉长高频 CLI 调用与回归测试耗时。
- 改用 `await asyncio.wait({finished}, timeout=wait_sec)`（`wait_sec` 取 `0.1` 与剩余硬超时/停滞超时的最小值），子进程结束即刻唤醒，同时保留超时与停滞检查语义（`bb0582a0`）。
- 同步核对依赖轮询点的取消竞态测试：例如 Windows 清理测试 `test_gate_process_cleanup.py` 原先打桩 `asyncio.sleep` 卡住监控循环，切到 `asyncio.wait` 后须同步改为打桩 `asyncio.wait`，否则取消窗口不再被拦截（`9f32ad0d`）。

<!-- lesson: ENG-016 | asyncio.gather(return_exceptions=True) 须显式重抛非 Exception 的 BaseException | asyncio.gather return_exceptions BaseException CancelledError KeyboardInterrupt panel | src/vibebaton/panel.py, tests/test_panel.py | ENG-015 -->
- 在 `asyncio.gather(..., return_exceptions=True)` 收集多专家并发结果时，若只对特定业务异常重抛、其余 `BaseException` 一律转成失败结果对象，会把 `asyncio.CancelledError`、`KeyboardInterrupt`、`SystemExit` 等控制流异常静默吞掉，破坏取消传播与优雅停机。
- 遍历 `gather` 返回值时必须显式检查 `isinstance(item, BaseException) and not isinstance(item, Exception)` 并立即重抛，只把普通 `Exception` 收敛为单成员失败结果（`panel.py` `run_panel_phase`，`6e57c1d2`）。

<!-- lesson: ENG-017 | 打包构建钩子置于 scripts/ 以守住 stdlib-only 红线并排除根目录 conftest.py | setuptools cmdclass BuildPy build_py stdlib_only wheel 打包 conftest.py _assets pyproject.toml | pyproject.toml, scripts/_build.py, tests/test_stdlib_only.py | TEST-009 -->
- 将 `setuptools` 的自定义 `cmdclass`（如 `BuildPy`）放进 `src/vibebaton/` 会在生产包内引入静态第三方导入（`from setuptools.command.build_py import build_py`），直接触发 `test_stdlib_only.py` 零外部依赖红线；同时打包 `vibebaton._assets` 数据文件时若不显式过滤，容易把仓库根目录的 `conftest.py` 误打进 wheel。
- 自定义构建钩子必须放在包外的 `scripts/_build.py` 并由 `pyproject.toml` 的 `[tool.setuptools.cmdclass]` 引用，保持 `src/vibebaton/` 严格零第三方静态导入；在 `BuildPy` 中显式排除根目录 `conftest.py` 并完整保留业务数据文件，同时使用 SPDX 字符串 `license = "MIT"` 与 `license-files = ["LICENSE"]` 避免废弃警告（`247d14af`、`c45f9549`）。

<!-- lesson: ENG-018 | 跨模块恢复状态机守卫顺序、决定退出事件与交接清理降级 | web_recovery milestone_recovery STARTED can_return DEFERRED milestone_recovery_conflict _RepairersLimited _ProviderAuthExpired cleanup_takeover_worktrees handoff WAITING_HUMAN | src/vibebaton/web_recovery.py, src/vibebaton/milestone_recovery.py, src/vibebaton/engine.py, src/vibebaton/db.py, tests/test_milestone_recovery.py, tests/test_web_recovery.py | ENG-005 GIT-003 DATA-006 -->
- 跨模块恢复链路中，状态机守卫顺序或退出事件稍有错配就会导致误分类或恢复冲突：
  - `web_recovery._plan` 必须先检查 `milestone_recovery.STARTED`，再判断 `handoff.can_return`（`info["can_return"]`），否则 `milestone_recovery._repair` 验后失败的 AI 提交会被误判为已就绪的人工交接；
  - `milestone_recovery.run_pending` 在 `_RepairersLimited` 或 `_ProviderAuthExpired` 决定出口退出接管时，必须发射 `DEFERRED`（`milestone_recovery_deferred`）事件，否则用户驳回 `unfinished_write` 或批准 `auth_expired` 续跑时会撞上 `milestone_recovery_conflict`；同时 `db._fail_running_milestones()` 须将无待决事项、无 `merge_intent` 且无 `review_wait` 的孤立 `WAITING_HUMAN` 里程碑收口为 `FAILED`；
  - `engine.py` 在 `return_handoff_run` 之后若 `cleanup_takeover_worktrees` 失败，且最新 `failure_retried` 为 `mode == "handoff"`，应暂停运行并发提醒以保留已提交的人工交接成果，而非把运行标成 `FAILED` 并留下 `PENDING` 里程碑（`49cf68a6`）。

### 3. 计划期体检（Plan Lint）与任务白名单护栏
<!-- lesson: ENG-007 | 任务白名单与门禁范围 | PlanLint allowed_paths 叶子任务 | src/vibebaton/plan_lint.py -->
- **白名单与门禁匹配（`20261204-214500-p10-run-allowed-paths-retry`、`20261206-043000-test-speedup`）**：任务白名单必须覆盖对应门禁要跑的回归测试文件；规划规则禁止叶子任务验收直接跑耗时全量回归（全量留给里程碑/终审门禁）。
<!-- lesson: ENG-008 | 门禁失败输出被截断 | 白名单 反馈 失败日志 | src/vibebaton/gates.py, src/vibebaton/engine.py | ENG-007 -->
- **门禁失败不截断反馈（`20261204-210500-gate-feedback-and-parallel-tests`）**：门禁失败输出不能盲目截断，且要显式标出白名单之外的失败测试，否则执行者看不见真因。
<!-- lesson: ENG-009 | 限制 DSH 工作者生成临时文件 | DSH 草稿 探测文件 | src/vibebaton/engine.py -->
- **约束模型副作用（`20261206-152500-dsh-no-probe-files`）**：在 DSH 工作者提示词中明确禁止在工作树新建临时探测/草稿文件。
<!-- lesson: ENG-010 | 参考示例路径不存在时回退文本 | golden_example 路径 | src/vibebaton/engine.py -->
- **参考示例降级（`20261207-150000-p15-m4-golden-example`）**：计划中传入的参考示例路径若不是真实文件，引擎应安全降级为纯文本参考而非硬报错。
<!-- lesson: ENG-014 | 流式与门禁失败信号完整性 | SSE response.failed 截断 VB-REGRESSION gate_receipt_passed exit_code 吞错 | src/vibebaton/openai_responses.py, src/vibebaton/gates.py, src/vibebaton/evidence.py, src/vibebaton/report.py | ENG-008 HTTP-001 -->
- **流式解析、门禁输出截断与回执判定任意一环丢弃尾部或结构化错误，都会把真实失败伪装成通过或空结果**：
  - OpenAI Responses SSE 流式解析必须显式处理 `response.failed` / `error` 事件并抛出异常，同时把 `incomplete` 映射为明确的截断原因，严禁静默吞错或当正常结束；
  - 门禁流读取（`_drain_gate_stream`）超长截断时必须保留尾部字节，防止末尾的 `VB-REGRESSION` 校验行、失败摘要与回溯栈被头部日志挤掉；
  - 报告与摘要层判断门禁成败必须统一复用 `evidence.gate_receipt_passed`，严禁只看 `exit_code == 0`（零退出码仍可能包含空测试或协议级失败回执）。

### 4. 配额精准休眠与快速升级
<!-- lesson: ENG-011 | 配额重置时间与余额耗尽 | 限额 休眠 退避 认证 | src/vibebaton/quota_parser.py, src/vibebaton/engine.py -->
- **教训（`20261212-p28-quota-reset`）**：撞限额若用固定退避要么盲目空等、要么高频撞墙；而余额耗尽（`billing_exhausted`）等待也不会恢复。
- **解法**：解析多厂商配额重置时间，在 `max_quota_sleep_sec` 内精准休眠唤醒；遇到明确余额耗尽或 DSH 认证失效则快速升级给人处理，并修复 DSH 日志中的限额误判。

### 5. 自举与分支交付纪律
<!-- lesson: GIT-001 | 干净 HEAD 与自举工作树 | promote-seed 自举 工作树 分支 | AGENTS.md -->
- **干净起跑（`AGENTS.md`、`20261206-045000-promote-seed`）**：自举前必须从干净 `HEAD` 更新 `.bootstrap-runner`；每期在独立分支和工作树施工，绝不覆盖或替其他会话提交主工作区未提交文件。
<!-- lesson: GIT-002 | 暂存恢复的换行符与原始字节 | stash CRLF LF 恢复 | src/vibebaton/git_ops.py, src/vibebaton/web_server.py -->
- **暂存恢复必须逐字节还原（`20261204-190000-stash-exact-bytes`）**：`git stash` 往返在 Windows 下会把 LF 文件转成 CRLF，导致终审合并出现大面积无意义换行符 diff，必须采用逐字节恢复。
<!-- lesson: GIT-003 | 临时工作树清理失败 | 文件占用 清理 Windows | src/vibebaton/git_ops.py, src/vibebaton/engine.py -->
- **工作树清理容错（`20261205-025100-web-hardening-engine-cli-fixes`）**：运行结束后的临时工作树清理失败（如 Windows 文件占用）只记警告，不应让已完成验证的运行被判失败。
<!-- lesson: GIT-004 | dev 与 main 起点不同造成假冲突 | merge 冲突 合并 分支 双亲 -->
- **`dev` 与 `main` 起点不同时不要直接 merge（`20261208-100000-p16-final-gate-merge`）**：Phase 16 的 `dev` 从上一期终审点起步，而 `main` 上那一期的合入提交不以 `dev` 为父，直接合并出现大量假冲突，同一功能（`open_view`、跳转倒计时）还在两边各实现了一份。解法：核对两树相同后，把 `dev` 的增量用 `git apply -3` 应用到 `main`，再用 `git commit-tree -p dev -p main` 补上双亲并更新 `dev`。发车前先让 `dev` 对齐 `main` 可以避免。

<!-- lesson: GIT-005 | 重复停止运行时原接管路径可能已经另作他用 | stop_and_replan detached 误删 接管目录 分支 | src/vibebaton/handoff.py, tests/test_handoff_and_retry_model_engine.py | GIT-003 -->
- 停止运行并清理接管目录后，再次收到停止请求时，原路径可能已有新的未提交文件。即使路径和分支同名，也可能是后来建立的工作树。
- 预检全组接管目录的运行标记和当前分支，在 Git 卸载前再次核实分支。不再属于原运行的目录应保留并记警告。
- Windows 临时仓库覆盖切分支、分离 HEAD 和新工作树复用旧路径，另测原属接管目录的清理。见[接管回归](../LOG.md#20261226-053447-audit-handoff-session)。

<!-- lesson: GIT-006 | 40 位十六进制本地分支名在 resolve_ref_sha 中优先于裸提交 SHA | resolve_ref_sha 40位 十六进制 SHA 分支 refs/heads 歧义 fast-path | src/vibebaton/git_ops.py, tests/test_git_ops.py, tests/test_git_ops_batch.py | GIT-005 -->
- 为 `resolve_ref_sha` 加快速路径时，若遇到匹配 40 位十六进制正则的 `ref` 就直接跳过 `refs/heads/<ref>^{commit}` 检查、按裸提交 SHA 解析，会破坏“本地分支优先于同名标签或裸提交”的既定解析顺序。
- 即使 `ref` 形如 40 位十六进制字符串，只要 `ref != "HEAD"` 且不以 `refs/` 开头，仍须优先校验 `refs/heads/{ref}^{commit}`（或结合已核验的 live-ref 映射确认无同名本地分支后再走裸提交快路径），并保留同名分支覆盖测试（`d2333e6f`、`73e041c1`）。

<!-- lesson: GIT-007 | 无人值守 git commit 与 git tag 须显式禁用 GPG 签名并固定提交身份 | git_ops gpgsign commit.gpgsign tag.gpgSign GPG pinentry user.name user.email 无人值守 挂起 | src/vibebaton/git_ops.py, tests/test_git_ops.py | GIT-001 RFC-002 -->
- 宿主机器若在全局 `~/.gitconfig` 开启了 `commit.gpgsign=true` 或 `tag.gpgSign=true`，无人值守的压缩合入（`_integrate_commits`）或备份标签创建（`create_backup_tag`）会触发 GPG 签名或弹出 `pinentry` 密码框，在无头环境中直接失败或无限挂起；未配置 `user.name`/`user.email` 的仓库也会让 `git commit` 报错。
- 凡无人值守执行的 `git commit` 与 `git tag`，均须显式传入 `-c commit.gpgsign=false`（并固定 `-c user.name=VibeBaton -c user.email=vibebaton@localhost`）或 `-c tag.gpgSign=false`（标签名前加 `--` 分隔），确保完全不依赖宿主全局签名与身份配置（`c65a6bd5`）。

<!-- lesson: GIT-008 | 生产修复提交与封存候选路径的零风险 Git 子进程去重（守住跨变更 TOCTOU 边界） | git_ops TOCTOU write-tree _repair_dirty switch_before_index merge-base rev-list rev-parse check_sealed_candidate _verified_source _read_verified_head_tree_fast _review_workspace 去重 性能 | src/vibebaton/git_ops.py, src/vibebaton/engine_review.py, src/vibebaton/engine_repair.py, src/vibebaton/evidence.py, src/vibebaton/repair_material.py, tests/test_git_ops.py | GIT-006 TEST-008 -->
- 跨变更边界必须完整保留所有 TOCTOU 守卫——包括修复提交前后的 `write-tree` / `_repair_dirty` 核验，以及空命令路径的 `switch_before_index` 校验，严禁为提速省略跨写入窗口的状态复核。
- 在不可变 SHA 或零写入跨度内，可零风险削减冗余 Git 子进程：消除自反 `merge-base`/`rev-list`/`diff(T, T)`，将提交后校验合并为单次 `rev-parse HEAD^{commit} HEAD^ HEAD^{tree}` 并缓存已验证提交/祖先，复用 `_verified_source` 的 64 位十六进制签出摘要，对已核验存在的候选目录跳过重复 `check_sealed_candidate`，并为 `_review_workspace` 使用纯 Python 快速路径 `_read_verified_head_tree_fast`（Waves 53–54 累计削减约 10,700 次 Git 调用，单次修复提交子进程数下降 54%：`a7aabaf1`、`e6b61825`）。

### 6. 命令行调外部模型做只读评审
<!-- lesson: CLI-001 | 旧版 Codex 过滤可用模型 | model_not_in_accessible_catalog 缓存 升级 tar -->
- **`codex` 旧版拿不到新模型（`20261212-214420-assistant-council`）**：`codex exec -m gpt-6.3-astra` 报 `model_not_in_accessible_catalog`，起初误判成账号没有权限。根因是 PATH 上的 CLI 版本太旧，服务端按客户端版本过滤模型目录；模型清单缓存会被不同版本的客户端轮流覆盖，不能当证据。升级后正常。`codex update` 要从 PowerShell 跑，Git Bash 里会用到 Git 自带的 `tar`，把盘符当成远程主机而解包失败。
<!-- lesson: CLI-002 | Windows 只读沙箱的本地读取限制 | blocked by policy 评审 -->
- **Windows 上 `codex` 只读沙箱读不了本地文件**：`-s read-only` 加 `approval_policy="never"` 时本地读命令全部 `rejected: blocked by policy`，它会改从已连接的 GitHub 读同一提交，所以待评审的提交要先推送。
<!-- lesson: CLI-003 | 只读评审使用独立快照 | git archive 评审 快照 -->
- **给评审看的代码用快照**：`git archive <commit> | tar -x` 导出到仓库外的独立目录，每位评审一份。不建工作树，免得评审进程写到公共 `.git`。

<!-- lesson: CLI-004 | Claude 任务通知干扰评审 | task_notification task_summary summary 流式 正文 计费 | src/vibebaton/cli_output.py, tests/test_live_cli_modes.py | ENG-001 -->
- 同一批流式事件里的任务通知和评审都可能带 `summary`，只按键名区分会把整份日志当成答复。
- 先按驱动、事件类型和子类型识别通知。只让已完成的答复提供判定，通知夹带额外判定字段时继续拒绝混合输入。
- 用真实事件回放比对正文摘要、输入、输出和缓存计数，再测通知前置、后置、独立出现和夹带字段。见 `20261219-232735-p33-claude-notices`。

<!-- lesson: CLI-005 | 区分 Claude 重试通知和最终失败 | api_retry system result 同一会话 审核误判 | src/vibebaton/cli_output.py, tests/test_live_cli_modes.py | CLI-004 ENG-001 -->
- 已经恢复的 `system/api_retry` 通知含错误字段。只按这个字段判断，会把随后成功的独立审核打成服务失败。
- 先识别 Claude 驱动和完整事件流。仅当通知字段、次数合法，同一会话最后一条是唯一成功结果且有正文时，才略过该通知。其他错误照常阻断。
- 回放 144 条真实事件，核对答复和用量。再测跨会话、缺少终态和夹带错误。见 [20261220-052200-studio-wsl-signoff](../LOG.md#20261220-052200-studio-wsl-signoff)。

<!-- lesson: CLI-006 | agy 只读审查模式拒绝 shell 命令导致空响应 | agy denied_actions request-review Bash 空响应 plan sandbox task_review | prompts/repair_v1_task_review.md, prompts/repair_v1_milestone_review.md, tests/test_repair_milestone_template.py | CLI-002 -->
- `agy --mode plan --sandbox` 在无头只读审查时放行只读文件工具（如 `read_file`），但会以 `request-review` 拒绝 `run_command`/`Bash` 并以 `denied_actions`、空 `response` 结束（退出码仍为 0），被引擎判为 `review_unavailable (cli_error)`。
- 严禁为只读审查添加 `--dangerously-skip-permissions`；必须在 `repair_v1_task_review.md` 与 `repair_v1_milestone_review.md` 明确禁止运行 shell/terminal 命令，要求仅用只读文件工具检查提供的 diff、门禁回执与仓库文件。见 [20261221-055000-fix-agy-readonly-review](../LOG.md#20261221-055000-fix-agy-readonly-review)。

---

## 三、Windows 平台与子进程专项避坑

### 1. `.cmd` 启动路径解析与管道死锁
<!-- lesson: WIN-003 | Windows 启动 .cmd 时解析绝对路径 | dsh.cmd 挂起 Popen which | src/vibebaton/cli_runner.py -->
- **`.cmd` 相对路径陷阱（本次 DSH 实测踩坑）**：`dsh.cmd` 内部用 `"%~dp0..\..\..\..\DeepSeek Harness.exe"` 定位主程序。直接传裸名 `"dsh.cmd"` 给 `subprocess.Popen` 可能导致相对路径解析错误或挂起，必须先用 `shutil.which("dsh")` 解析出完整绝对路径再启动。
<!-- lesson: WIN-004 | stderr 管道写满导致死锁 | 堵塞 卡死 挂起 PIPE | src/vibebaton/cli_runner.py | WIN-002 -->
- **标准错误管道死锁**：子进程在未消费的 `stderr=PIPE` 上输出日志时极易写满缓冲区卡死；高输出或长时 CLI 应将 `stderr` 重定向到临时文件（或独立线程排空），并加超时看门狗与进程树清理。
<!-- lesson: WIN-002 | CLI 超时后子进程仍在写入 | Windows Job 进程树 取消 超时 回收 | src/vibebaton/cli_runner.py, src/vibebaton/_windows_job.py, tests/test_gate_process_cleanup.py -->
- **CLI 超时后仍写出了完成标记。** Windows 上父进程退出、管道关闭后，后台子进程仍可继续写文件。
  Windows Job 可用时，普通 CLI 先加入 Job 再运行。超时、停滞或取消时终止整组进程，正常返回只释放句柄，保留后台服务。
  修复后连续 3 次对照均无回收后写入。见 [`cli_runner.py`](../src/vibebaton/cli_runner.py) 的 `run_provider_cli` 和[实测记录](../LOG.md#20261212-215557-windows-regression-perf)（`7235633`）。
<!-- lesson: WIN-005 | 后台探测闪现终端黑框 | CREATE_NO_WINDOW Windows 弹窗 | src/vibebaton/cli_runner.py, src/vibebaton/desktop_app.py -->
- **消除终端窗口闪现（`20261210-160000-fix-no-terminal-assistant-reopen`）**：Windows GUI/后台守护进程启动子进程探测时，必须传入 `creationflags=subprocess.CREATE_NO_WINDOW`，否则每次探测都会在桌面闪现黑框。
<!-- lesson: WIN-006 | 守护进程的 Git 子进程收到控制台中断 | 3221225786 DETACHED_PROCESS Windows | src/vibebaton/web_server.py, src/vibebaton/cli_runner.py -->
- **守护进程的 `git` 子进程以退出码 `3221225786` 结束（`20261127-p2-m2-relay-drawer`、`20261128-engine-decision-pause-stop`）**：浏览器实测时演示运行一开始就失败，曾连续 5 次。这个退出码是控制台中断：从代理的 shell 后台任务启动服务端，或运行中途另有工具调用结束，中断信号会传到以 `DETACHED_PROCESS` 启动的守护进程的子进程。解法：服务端和无头浏览器各用 `Start-Process -WindowStyle Hidden` 独立启动，守护进程用 `CREATE_NO_WINDOW`，一次演示运行只用一条长命令驱动。改后连跑 4 个场景零中断。这是实测环境的问题，不是产品缺陷。

### 2. 门禁命令跨平台与编码问题
<!-- lesson: WIN-001 | Windows 门禁程序路径被当作开关 | 门禁 路径 斜杠 cmd.exe Git Bash POSIX | src/vibebaton/gates.py, tests/test_gates.py | WIN-007 -->
- **试点门禁在 0.02 秒内失败，Python 还没启动。** `cmd.exe` 把 `.venv/Scripts/python.exe` 中的斜杠当作开关分隔符。
  只转换程序路径的分隔符，保留 `tests/sub`、`dir/b`、内联代码和回执原文。
  共创和规划提示词要求生成跨平台命令。检测到已有 POSIX 语法且能找到 Git Bash 时，改用它执行（`20261127-windows-posix-gate-fix`）。
  15 组对照中 14 组通过，故意失败的断言仍被拦截。见 [试点记录](../LOG.md#20261212-p27-pilot-ai-bot)、[`gates.py`](../src/vibebaton/gates.py) 的 `_normalize_windows_cmd_executables`（`7d4a36c`）。
<!-- lesson: WIN-007 | Windows 门禁与命令行的中文编码 | 编码 UTF-8 CP936 GBK 乱码 | src/vibebaton/gates.py, tests/test_gates.py, scripts/search_lessons.py, tests/test_search_lessons.py -->
- **Studio 开了 `-X utf8`，门禁回执和实时日志里的中文仍乱码。** 子进程输出的是 CP936，此时 `getpreferredencoding(False)` 仍返回 UTF-8。
  先严格按 UTF-8 解码，失败后在 Windows 用 `locale.getencoding()` 读取系统编码。两种编码的样本都能显示原文并保留退出码 1。
  见 [`gates.py`](../src/vibebaton/gates.py) 的 `_decode_process_output` 和[中文诊断回归](../LOG.md#20261212-195708-windows-gates)。
  经验检索命令的中文输出也曾乱码。[`search_lessons.py`](../scripts/search_lessons.py) 在命令行入口将标准输出和错误流设为 UTF-8，[CP936 对照](../LOG.md#20261216-063810-engineering-lessons)确认成功和报错消息均可按 UTF-8 读取。
<!-- lesson: WIN-019 | 实时日志尾部截断未剥离 UTF-8 续字节导致 Windows 整段乱码 | UTF-8 续字节 0x80 0xBF seek max_bytes 实时日志 尾部 乱码 ACP GBK cp1252 mojibake | src/vibebaton/gates.py, src/vibebaton/cli_runner.py | WIN-007 -->
- **按字节偏移截尾（`seek(size - max_bytes)`）可能正好落在多字节 UTF-8 字符中间**：若直接解码，开头的 1–3 个孤立续字节（`0x80..0xBF`）会触发严格 `utf-8` 解码失败；在 Windows 上解码器随后回退到系统旧 ACP（GBK/cp1252），把原本合法的整段 UTF-8 尾部全部译成乱码。
- **规则**：凡对 UTF-8 日志做定长尾部截断或 `seek` 采样，解码前必须先剥离头部最多 3 个 UTF-8 续字节（`0x80 <= b <= 0xBF`），再执行解码（参考 `cli_runner.py` 尾部缓冲区处理与 `gates.py` 实时日志读取）。

### 3. PowerShell 5.1 与前端构建工具链
<!-- lesson: WIN-008 | PowerShell 5.1 命令语法差异 | Shell PowerShell -->
- **Shell 语法差异（`AGENTS.md`）**：Windows 默认 PowerShell 5.1 不支持 `&&` / `||` 及 `head` / `tail` / `grep` 等 POSIX 参数，需用 `;`、`Select-String`、`Select-Object`。
<!-- lesson: WIN-009 | PowerShell 执行策略拦截前端工具 | npm npx ps1 -->
- **执行策略绕过**：系统禁用 `.ps1` 脚本策略时，`npx` / `npm` 会被拦截，应直接调用 `npx.cmd` / `npm.cmd`。
<!-- lesson: WIN-010 | 工作树共享只读前端依赖 | node_modules 目录联接 Vite 构建 | web/package.json, AGENTS.md -->
- **只读共享 `node_modules` 联接（`AGENTS.md`）**：在独立工作树为 `web/node_modules` 建目录联接后，Vite 构建需使用 `npm run build -- --configLoader runner`，避免默认配置加载器向只读联接目标写入临时文件。删工作树前先用 `cmd /c rmdir` 只解除联接，再 `git worktree remove`（一直按这个顺序做；直接删会不会波及联接目标没有单独验证过）。
<!-- lesson: WIN-016 | 新增前端依赖要演练旧依赖升级 | 依赖 package-lock node_modules npm ci 升级 启动器 构建失败 | src/vibebaton/studio_launcher.py, src/vibebaton/studio_build.py -->
- **新增前端依赖后，要拿旧的依赖目录演练一次升级（`20261225-224812-ui-libraries-approved`）**：启动器原来只在没有 `node_modules` 时安装，已经装过旧依赖的用户拉取新版后启动，会直接构建失败，而开发用的工作树里依赖是齐的，测试全过也发现不了。演练方法是把新代码和旧版的 `node_modules` 放进临时目录，走 `_run_web_build`。
<!-- lesson: WIN-011 | shell 转义改坏 Markdown 和脚本 | heredoc 反引号 反斜杠 | LOG.md -->
- **含反引号、反斜杠或 `\n` 的内容不要用 shell heredoc 写文件**：写 LOG 条目和实测场景脚本时内容被 shell 转义改坏过，改用写文件工具后没再出现。

### 4. Windows 桌面图标与沙箱进程树限制
<!-- lesson: WIN-012 | Windows 任务栏图标发糊 | favicon ICO 缓存 | src/vibebaton/desktop_app.py -->
- **任务栏图标发糊（`L0005`、`20261202-unslop-studio-pass-2`、`20261203-studio-icon-cache-bust`）**：Chromium 会直接放大 16dip favicon；必须由 SVG 按 8 个标准尺寸渲染并打包进 ICO，且图标 URL 加版本号破缓存。
<!-- lesson: WIN-013 | 受限沙箱无法终止进程树 | taskkill 权限 Windows | tests/process_tree_probe.py -->
- **沙箱 `taskkill` 限制（`20261209-181000-sandbox-taskkill-skip`）**：部分执行者沙箱权限无法强杀子进程树，对应 4 个用例在受限沙箱下明确跳过而非误报失败。
<!-- lesson: WIN-014 | 快捷方式误认旧 Studio | 启动器 端口就绪 健康检查 缓存 | scripts/launch_studio.pyw, src/vibebaton/studio_launcher.py, src/vibebaton/studio_startup.py, src/vibebaton/studio_build.py -->
- 新进程退出时旧端口仍能返回 200，启用远程认证时未登录也能收到 401。仅凭状态码可能认错实例。
- 桌面启动器要核对存活子进程、本次启动标识、工作区与版本，前端校验同时覆盖输入和产物。保留时间戳替换文件、损坏资源以及启动子进程提前退出都要单独测。
- 实际验证从桌面快捷方式进入，核对服务父进程、版本、运行标识和四层检查。见[桌面启动记录](../LOG.md#20261219-075824-studio-startup)。
<!-- lesson: WIN-015 | Windows mkdtemp 剥离继承 ACL 导致沙箱审校拒绝访问 | mkdtemp ACL NTFS 沙箱 Permission denied review_parts | src/vibebaton/review_parts.py, tests/test_review_parts.py -->
- Windows 上 Python 3.12+ 的 `tempfile.mkdtemp` 会以 `0o700` 创建受保护 DACL，剥离父目录继承的 NTFS ACE（包括 `CodexSandboxUsers`），导致只读沙箱审校进程读取 `manifest.json` 时报 `Permission denied`。
- 凡需由受限沙箱子进程读取的运行期子目录，在 Windows 上改用 `secrets.token_hex` + `Path.mkdir(exist_ok=False)` 原子创建以继承父目录现有 ACL（不得弱化权限或调用 `icacls /grant`），POSIX 仍保留 `tempfile.mkdtemp`。见[Windows ACL 修复记录](../LOG.md#20261220-180000-fix-review-parts-win-acl)。

<!-- lesson: WIN-017 | Git 继承宿主正在读取的标准输入后挂起 | stdin PIPE Windows ls-files Git 卡住 管道 | src/vibebaton/git_ops.py, tests/test_win32_no_window.py | WIN-004 -->
- Node 通过管道启动 Python，宿主用标准输入等退出信号时，Git for Windows 连 `ls-files -z` 和 `rev-parse` 都可能要等管道关闭才返回。
- 无输入的非交互调用显式使用 `stdin=DEVNULL`。需要经标准输入提交路径或引用的调用继续传入原始字节。
- 保持宿主管道开启复测，普通与字节查询均在 0.05 秒内返回，显式传路径的暂存也通过。见[浏览器与管道实测](../LOG.md#20261226-053447-audit-handoff-session)。
<!-- lesson: WIN-018 | Windows 大小写不敏感预设与文件锁轮转 | casefold copy_files shared_dirs replace PermissionError 账本 轮转 退避 | src/vibebaton/git_ops.py, src/vibebaton/assistant_telemetry.py, src/vibebaton/web_assistant.py, tests/test_worktree_presets.py, tests/test_assistant_telemetry.py | DATA-003 -->
- **Windows NTFS 默认大小写不敏感且打开文件会阻塞 `os.replace()`**：
  - `git_ops` 处理工作树预设的 `copy_files` / `shared_dirs` 匹配时，在 Windows 下必须按 `casefold()` 归一化路径，并在覆盖前清理 Git 索引中的大小写变体，避免同路径不同大小写并存或漏匹配；
  - 账本/日志轮转（如 `UsageLedger`）执行 `replace()` 时必须与读路径共用同一把进程内锁，并对 Windows `PermissionError`（`winerror` 5 / 32，常见于杀软或并发句柄瞬时占用）做短退避重试，避免轮转失败打断写入或读出半截文件。

<!-- lesson: WIN-020 | 合并 Windows 原子替换重试助手时须保留既有 mock 契约 | atomic_replace os.replace Path.replace PermissionError 共享冲突 重试 mock patch web_auth web_server | src/vibebaton/_atomic_fs.py, src/vibebaton/web_auth.py, src/vibebaton/web_server.py, tests/test_atomic_fs.py | WIN-018 TEST-009 -->
- 将各模块应对 Windows 瞬时共享冲突（`PermissionError`、`WinError 5/32`）的替换重试逻辑抽成公共助手 `_atomic_fs.atomic_replace` 时，若调用方既有单测通过 `patch.object(web_auth.os, "replace")` 或 `patch.object(Path, "replace")` 注入故障来验证重试与回滚，直接改调公共模块内部的 `os.replace` 会导致原有打桩失效。
- 收敛跨模块文件替换重试时须先核查调用方的 `os.replace` / `Path.replace` 测试契约：在需要保留原打桩面的位置继续经由原符号调用（如 `web_auth._write_private_json` 保留 `os.replace`、`web_server._replace_file_with_retry` 保留 `Path(src).replace(dst)`），避免重构静默绕过既有隔离测试（`5c17725d`、`8f3b1457`、`2ae75e0f`）。

<!-- lesson: WIN-021 | Windows 路径探测禁改 os.environ 且 ConPTY 销毁须先关管道再 ClosePseudoConsole | _which_without_curdir NoDefaultCurrentDirectoryInExePath os.environ PATHEXT ConPTY ClosePseudoConsole CloseHandle 死锁 竞态 | src/vibebaton/cli_runner.py, src/vibebaton/pty_quota_probe.py, tests/test_cli_runner_stream_json.py, tests/test_pty_quota_probe.py | WIN-003 WIN-004 -->
- Windows 上为防止 `shutil.which` 隐式搜索当前工作目录，若临时向全局 `os.environ` 写入并恢复 `NoDefaultCurrentDirectoryInExePath`，即便加锁也会与其他线程读取环境或派发子进程发生全局状态竞态；`_which_without_curdir` 在 Windows 上须保持纯只读，直接扫描 `env`/`os.environ` 中的绝对 `PATH` 目录与 `PATHEXT` 后缀，绝不修改 `os.environ`（`7f65d057`）。
- 销毁 Windows ConPTY 会话（`_ConPtySession.close` 及 `_open_windows_conpty` 的失败清理 `close_handles`）时，若在关闭管道句柄之前调用 `ClosePseudoConsole`，ConPTY 可能因等待输出管道排空而永久死锁；必须先 `CloseHandle` 关闭读写管道句柄，再调用 `ClosePseudoConsole`，最后关闭进程与线程句柄（`aa63f17c`）。

<!-- lesson: WIN-022 | Windows 工作区路径须用 _same_workspace_path 归一化且 CLI 非 UTF-8 控制台配置须覆盖直调入口 | _same_workspace_path 盘符大小写 反斜杠 扩展路径前缀 engine_repair _reconfigure_stdio errors=replace CLI 直调 | src/vibebaton/engine_repair.py, src/vibebaton/cli.py, tests/test_repair_evidence.py, tests/test_cli_error_boundaries.py | WIN-007 WIN-018 -->
- 比较持久化的工作区路径与当前 `str(self.repo_path)` 时绝不能用裸字符串 `!=`：Windows 盘符大小写差异、`\` 与 `/` 混用及 `\\?\` 扩展路径前缀都会导致裸比较误判为不同工作区，进而静默撤销全部修复授权与升档权限（`engine_repair.py:_launch_repair_authorization`）；所有工作区路径等价判定必须统一经由 `_same_workspace_path(...)` 归一化（`a4265bd8`）。
- CLI 针对 Windows 非 UTF-8 控制台的 `sys.stdout`/`sys.stderr` `reconfigure(errors="replace")`（`_reconfigure_stdio()`）不能仅写在 `main()` 中：单测与脚本常直接调用 `cmd_status`、`cmd_report`、`_print_open_decisions` 等子命令函数，必须在这些独立入口也确保可调用生效，避免直调路径在 GBK/CP936 控制台下抛出 `UnicodeEncodeError`（`0a63300f`）。

<!-- lesson: WIN-023 | Windows 禁止裸名可执行文件 CWD 劫持并统一经 SystemRoot 或无当前目录 PATH 解析 | NeedCurrentDirectoryForExePathW CWD 劫持 git taskkill powershell explorer wsl.exe _which_without_curdir resolve_git_executable windows_system_binary SystemRoot System32 --prefix .cmd | src/vibebaton/git_ops.py, src/vibebaton/cli_runner.py, src/vibebaton/studio_launcher.py, scripts/wsl_trial.py, tests/test_win_cwd_hijack_hardening.py | WIN-003 WIN-021 SAFE-003 -->
- Windows 上默认 `NeedCurrentDirectoryForExePathW == True`：向子进程或 `shutil.which()` 传入裸名（`"git"`、`"taskkill"`、`"powershell.exe"`、`"explorer"`、`"wsl.exe"`），或在 `resolve_cli_binary()` 返回 `None` 时回退到裸名，都会先于 `System32`/`PATH` 搜索 `os.getcwd()`；当守护进程以 `cwd=repo_path` 运行时，不可信仓库根目录下的同名 `git.exe`/`taskkill.exe` 即可劫持执行。
- **规则**：Git 统一经 `git_ops.resolve_git_executable()`（Windows 下走 `_which_without_curdir("git")`），CLI 与门禁工具在 Windows 下统一走 `_which_without_curdir` 并在返回 `None` 时立即抛出 `FileNotFoundError`、禁止回退裸名；系统二进制（`taskkill.exe`、`powershell.exe`、`explorer.exe`、`wsl.exe`）一律经 `cli_runner.windows_system_binary()` 从 `SystemRoot\System32` 解析；调用 `.cmd` 包装器（如 `studio_launcher._run_web_build`）时改传 `cwd=str(web_dir)` 而非 `--prefix`（避免路径含 `&` 元字符风险），并补齐 `stdin=DEVNULL` 与显式超时（`f3dd37ff`、`740c2ef2`）。

---

## 四、测试体系、门禁性能与环境隔离

### 1. 并行测试调度与 `FLAKY` 判别（`scripts/run_tests_parallel.py`）
<!-- lesson: TEST-001 | 依据首跑度量限制 Git 密集模块并发 | Windows 并行 并发 限流 重型 Git 长尾 | scripts/run_tests_parallel.py, tests/test_run_tests_parallel.py -->
- **实效**：将 Windows 全量 Python 回归从串行 ~20 分钟以上压缩到并行可控（~3–18 分钟区间，视负载而定）。
- **核心设计（`AGENTS.md`、`20261212-215557-windows-regression-perf`）**：
  - **长尾优先**：按本机同平台最近 5 轮中位耗时降序派发，避免最后剩一个大模块拖慢总时长。
  - **原先的 14 个重型模块只覆盖首跑 Git 调用的 38.6%。** 另有 18 个模块各调用 Git 至少 500 次，未受重型并发限制。
    将这 18 个模块加入固定名单。其余模块取同机同平台最近 5 轮有完整度量的全量回归，首跑用 `subprocess.run` 直接调用 Git 的次数中位数达到 500 就按重型调度。
    Windows 默认总并发 8、重型上限 4。最终版本连续 3 轮全量均无首跑失败。见 [并发实测](../LOG.md#20261212-215557-windows-regression-perf)（`504ef2d`、`8465939`）。
  <!-- lesson: TEST-003 | 工作树排队与门禁超时计时 | 全量 等锁 排队 门禁 超时 | src/vibebaton/regression_lock.py, src/vibebaton/gates.py, tests/test_regression_lock.py | ENG-006 -->
  - **同一仓库的两个工作树跑全量，排队 4.48 秒，限时 4 秒的门禁仍通过。**
    直接运行 `python scripts/run_tests_parallel.py` 时，门禁先拿锁再计时，只计入实际执行的 0.35 秒。用 shell 包装或串联命令时，等锁也计入外层超时。
    见 [`regression_lock.py`](../src/vibebaton/regression_lock.py) 的 `gate_run_slot` 和[排队复验](../LOG.md#20261212-215557-windows-regression-perf)。
  <!-- lesson: TEST-004 | 并行失败后独跑复核 | FLAKY 重试 零测试 | scripts/run_tests_parallel.py -->
  - **快速确认与 `FLAKY` 分级**：连续两次失败立即暂停新派发，待在跑模块完成后逐个独跑复核；独跑通过记 `FLAKY`，真失败则提前终止并列出 `NOT RUN`；零测试直接判失败。

### 2. Hermetic 测试隔离（杜绝本机配置污染）
<!-- lesson: TEST-005 | 进程替身读流不结束耗尽内存 | 83GB 内存 泄漏 死循环 mock speed | tests/test_scene_mode_engine.py, src/vibebaton/cli_runner.py -->
- **场景测试的内存占用在约 20 分钟内涨到 83 GB，其他进程无法启动。** 本机 `.baton/baton.toml` 的命令模板多了 `{speed}`，预期的模板错误没有触发。
  进程替身的 `read()` 每次都返回非空对象，`_drain` 一直读，替身不断累积调用记录，超时检查也得不到执行。
  测试改用 `CODEX_COMMAND_WITHOUT_SPEED`，误启动 CLI 就立即抛错。同一 1.5 GB 上限下，修前 12 秒触顶，修后全模块 43 项通过。
  见 [`test_scene_mode_engine.py`](../tests/test_scene_mode_engine.py) 和[限内存复现](../LOG.md#20261211-192111-scene-test-hermetic)（`7a9c618`）。
<!-- lesson: TEST-006 | 非回环测试误读本机远程认证配置 | 环境污染 隔离 credentials_path | tests/test_wave1_web_domain_security.py, src/vibebaton/web_auth.py -->
- **非回环监听测试在 4 路和 8 路并发下都失败。** 测试未传 `credentials_path`，服务读取了本机已启用的远程认证配置。
  在临时用户目录模拟启用状态复现后，三处创建服务的代码都改为传入测试路径。原有拒绝、警告和回环放行断言全部通过。
  见 [`test_wave1_web_domain_security.py`](../tests/test_wave1_web_domain_security.py) 和[配置隔离记录](../LOG.md#20261212-215557-windows-regression-perf)（`640313d`）。
<!-- lesson: TEST-002 | 回归隔离本机配置与凭据 | 测试 工作树 环境 隔离 | scripts/run_tests_parallel.py, AGENTS.md | TEST-005 TEST-006 -->
- **铁律**：
  - 运行全量或单模块测试前，将 `VIBEBATON_DSH_CREDENTIALS` 设为不存在的路径（`run_tests_parallel.py` 已内置自动设置）；
  - 全量回归尽量在干净独立工作树运行，避免主工作区未提交改动与本机数据干扰。

### 3. 基于度量做性能优化，不被直觉误导
<!-- lesson: TEST-007 | 禁用字节码并非门禁耗时主因 | 性能 字节码 缓存 | src/vibebaton/gates.py -->
- **反例证伪（`20261209-184500-gate-bytecode-experiment`）**：曾怀疑禁用字节码缓存（`-B`）拖慢门禁，实验对比后证伪（不是主因），果断不改；
<!-- lesson: TEST-008 | 度量并减少重复的 Git 和门禁命令 | 性能 提速 metrics-dir | src/vibebaton/git_ops.py, scripts/run_tests_parallel.py -->
- **真正有效的提速（`20261211-103532-gate-speedup`、`20261209-174000-final-gate-dedupe`）**：通过 `--metrics-dir` 度量 Git 调用次数与耗时分布，砍掉冗余 Git 子进程（每处少起一个进程）、消除终审门禁重复命令、将旧仓库目录查询减量，才真正拿到稳定提速。

<!-- lesson: TEST-018 | 高并发回归测试防抖与进程内 Git 模板目录缓存 | 并发 抖动 flake poll_interval thread.join copytree 模板缓存 git_init lineage_fixtures test_assistant_telemetry | tests/test_assistant_telemetry.py, tests/test_cli_error_boundaries.py, tests/test_credentials.py, tests/lineage_fixtures.py, tests/test_repair_scope.py, tests/test_repair_milestones.py, tests/test_milestone_recovery.py | TEST-001 TEST-008 TEST-017 -->
- 在 20 路高并发 CPU 争用下，过短的线程同步等待（如 `test_assistant_telemetry.py` 原 `0.15s`）会引发两位数抖动率（48 轮中失败 8 次 / 16.7%）；应改为充裕的 `2.0s` 等待（正常路径零额外耗时），并为测试用 HTTP 服务器统一传入 `poll_interval=0.01` 与 `thread.join(timeout=5)`，兼顾收敛速度与回收确定性。
- 面向高频创建临时 Git 仓库的测试夹具（`lineage_fixtures.py`、`test_repair_scope.py`、`test_repair_milestones.py`、`test_milestone_recovery.py`），可在进程内缓存已初始化的 `.git` 模板目录并通过 `shutil.copytree` 克隆，在保持 100% 真实 Git 覆盖的前提下消除数千次重复 `git init`/`commit` 子进程开销（Wave 52 15 个定向模块减少 7,189 次 Git 调用，`21982fd5`）。

### 4. 拆分模块时保持测试替换生效
<!-- lesson: TEST-009 | 拆分模块后测试替换失效 | patch patch.object mock 拆分 搬迁 重构 mixin 循环导入 转出 体量 | src/vibebaton/engine.py, src/vibebaton/engine_repair.py, src/vibebaton/engine_review.py, src/vibebaton/review_repair.py, src/vibebaton/evidence.py, src/vibebaton/repair_material.py | TEST-005 -->
- **`patch("vibebaton.engine.X")` 只替换 `engine` 模块里的名字 `X`。** 被搬到新模块的代码如果在文件顶部直接 `from .cli_runner import X`，替换就打不到它，测试可能真去调用外部 CLI（后果见 TEST-005）。Phase 32 收口时，测试里这样替换 `engine` 名字的地方超过一百处。做法见[收口记录](../LOG.md#20261219-032000-p32-closeout)（`d4a8e4da`）：
  - 搬出的代码凡是引用原模块的项目级名字，一律在调用时经原模块取值（`_engine.X`、`_evidence.X`），标准库则直接导入。
  - 改写交给 AST 脚本，再做三项核对：原模块删掉的每一行都原样出现在新模块里，只多了前缀；新模块没有未定义的名字；每个 `_engine.X` 都确实存在。
  - 新模块在文件末尾才写 `from . import engine as _engine`，模块级代码（基类、装饰器、默认参数）只用直接导入的名字。这样不论先导入哪个模块，都不会因循环导入失败。
  - 方法放进 mixin，再让原类继承（`OrchestrationEngine(RepairMixin, ReviewMixin)`）。`patch.object(OrchestrationEngine, ...)` 和 `patch.object(engine, "_invoke_role")` 都照常生效。
- **同一模块内部的调用也可能脱离替换。** 测试用 `patch.object(rr, "preview_repair")` 确认 `choose_repair` 不会触发预览。如果两个函数一起搬到新模块，替换只改了 `review_repair` 上的名字，新模块内部的调用照旧走原函数，测试就会假通过。所以被替换的函数和调用它的函数都要留在原模块。
- **动手前两种写法都要搜**：`patch("mod.X")` 和 `patch.object(mod, "X")`，连同模块别名（`rr`、`engine_module`）。交接文件写着“没有替换”的 `review_repair`，实际上有 3 处。
- **原模块末尾的 `from .new import *` 不会转出下划线开头的名字。** 外部用到的私有名（如 `rr._primary_seat`）要显式转出。
- **先算账，再定搬哪些。** 交接文件列出的 `cli_runner` 新增函数只有 347 行，可要降到 1,500 行以内至少得减 377 行，单搬这些函数还会造成循环导入。最后整段搬走 840 行的输出解析：这一段内聚，对文件其余部分没有反向依赖，也不引用任何被替换的名字。
- **总量预算按行计。** 新模块的文件头、导入和转出都要计入，拆分后不再用到的导入应删去。
- 每个拆出的模块都要在全新解释器里单独作为第一项导入，再检查原模块的转出名。进程里已有模块缓存时，循环导入可能被掩盖。收口时发现先导入 repair_scope 会漏转出，先导入 repair_routing 或 repair_recovery 会报错。调整反向导入位置后 11 种首导顺序均通过，见 [宿主核验](../LOG.md#20261219-033303-p32-host-review)。

### 5. 全量回归的接续与同提交回执复用
<!-- lesson: TEST-010 | 全量回归接续与复用同提交回执 | WSL2 提速 回执 report.json cases.json 接续 重复全量 Ctrl+C 孤儿进程 锁 FLAKY 负载 | scripts/run_tests_parallel.py, src/vibebaton/regression_lock.py, scripts/run_wsl_regression.py | TEST-003 TEST-004 -->
- **两轮全量同时进行时，Windows 上单个模块要跑 500–2,400 秒，约一小时只完成 13 个，全量共 278 个。** 同一提交改用 WSL2 提速工具 `run_wsl_regression.py --standalone --ref <已提交的分支>`：WSL2 跑 274 个模块，Windows 专项跑 15 个，合计 278 个模块、4,139 个用例，用时约 265 秒。见[收口记录](../LOG.md#20261219-032000-p32-closeout)。
- **复用回执，不重跑。**
  - 同一提交已有正式回执的，核对以下几项后直接采用：`report.json` 的 `candidate`；`hashes` 里每个文件的 SHA-256；`cases.json` 的总数和逐例结果；两端退出码；`failures`。
  - 只跑完一部分的那轮，按模块把用例数和回执逐一对照，确认没有矛盾后再停。
- **前后对比按 `cases.json` 逐个用例编号比，不能只比总数。** 要比对的有：编号集合、每例结果、跳过原因、平台覆盖（仅 WSL、两端都跑、仅 Windows）。
- **开跑前先问清楚三件事。**
  - 是否已有基线回执。
  - 挂了两轮全量的话，它们会排队串行执行。
  - 不传 `--metrics-dir` 就不会生成逐次执行的 JSONL，事后补不回来。
- **停掉重复的全量。**
  - 先按命令行、子进程所属的工作树核实身份，不要拿旧 PID 直接杀。
  - 用 Ctrl+C 事件（`AttachConsole` 加 `GenerateConsoleCtrlEvent`）让 `run_tests_parallel.py` 正常退出。
  - Windows 上父进程退出后，正在跑的模块子进程会成为孤儿，需要单独核实后停掉。
  - 全量锁是操作系统文件锁，进程一退出就释放。用非阻塞方式加锁再解锁即可确认，不要删锁文件。中途停止的轮次不会写入调度历史。
- **把超时归因到负载之前，先在基线上对照。** `test_quota_parser` 有个用 5 秒 `wait_for` 的用例，高负载下并行运行和复核都超时，独跑通过，记为 `FLAKY`。同样负载下，基线提交也一样超时；而收口前后两份 WSL 回执里它都通过，这才能判定是负载所致。

### 6. 双平台回归的覆盖与失败判定
<!-- lesson: TEST-011 | 双平台回归按用例对齐并保留失败 | WSL2 Windows 补测 跳过 用例编号 独立全量 门禁回执 | scripts/run_wsl_regression.py, scripts/wsl_trial.py, scripts/wsl_trial_checkout.py, tests/test_wsl_regression.py | TEST-001 TEST-003 TEST-004 -->
- WSL2 跑完模块仍可能跳过 Windows 专属用例，两个系统的通过总数也可能包含重叠。先固定同一签收提交、模块归属与必补项，再按模块和用例编号逐个核对。
- Windows 补跑含跳过项的模块，任一端最终失败都保留。两个系统都跳过要分别记录原因。WSL 缺工具与平台限制分别说明。比较耗时时同时列出准备与原生补测。
- M7 两次正式检查各覆盖 278 模块、4,139 例，4,132 通过、7 跳过。原先 3 个 POSIX 冲突失败在 Windows 均通过，仍按失败处理并修复临时仓库。见 `20261219-014110-wsl-milestone`。
- 一个分支在跑、另一个分支排队时，先核对工作树、提交和实际完成的模块。独立全量固定提交，结果标明 `standalone`，只作为测试证据。里程碑还要验证当前审核、命令、未关闭的事件及对应工作树。两个入口共用原全量锁。见 `20261219-030726-wsl-independent`。

### 7. 在测试里模拟操作系统
<!-- lesson: TEST-012 | 平台模拟只替换被测模块引用 | sys.platform msvcrt enum_certificates Windows Linux WSL2 mock patch | tests/test_wsl_regression.py, tests/test_regression_settings.py | TEST-009 TEST-011 -->
- 两个在 Windows 通过的模块到 Ubuntu 后分别报找不到 `msvcrt` 和 `enum_certificates`。测试修改了全进程共享的 `sys.platform`，让临时导入的标准库走到 Windows 分支。
- 被测代码只读取平台名时，在它使用名字的位置替换引用，例如 `patch.object(studio_settings, "sys", platform="win32")`。保留标准库的真实平台判断。
- 分别在两个系统复核。修正后 Windows 两个模块 18 例通过，WSL2 相关 13 个模块 143 例通过，唯一跳过的 Windows 专项已在 Windows 通过。见 `107ddd2a` 和 [20261219-041215-default-regression](../LOG.md#20261219-041215-default-regression)。

### 8. 全量测试的识别和签收
<!-- lesson: TEST-013 | 全量入口与回执校验 | pytest unittest discover discovery 全量枚举 定向过滤 逐例回执 | src/vibebaton/regression_commands.py, src/vibebaton/regression_proof.py, scripts/regression_discovery.py | TEST-010 TEST-011 -->
- 全量可能由自动发现或列完所有模块触发。`unittest discover -s tests` 跳过起点目录的 `__init__.py`，还需要子包的 `load_tests`。单模块、筛选和只收集用例要单独验证。
- 正式全量由宿主指定入口和本轮报告位置，核对候选提交、门禁事件、逐例结果和完整性。用户关闭加速后也要留存原生报告。恢复时重新核验，不能只看退出码或输出摘要。
- 用隔离小仓库运行 `python scripts/check_regression_discovery.py` 检查命令分流，安装 pytest 时一并检查 pytest 路径。修改已通过报告的逐例文件后，恢复签收被拒绝。见 [20261219-072813-regression-policy](../LOG.md#20261219-072813-regression-policy)。

### 9. 定向加速使用当前内容

<!-- lesson: TEST-014 | WSL2 定向验证工作区快照与并发去重 | 未提交修改 旧种子备份 single_flight 预检 共享失败 | scripts/wsl_trial_snapshot.py, scripts/wsl_trial_targeted.py, tests/test_wsl_snapshot.py | TEST-011 TEST-013 -->
- 干净工作树通过后，带旧种子备份的主工作区仍可能拒绝生成快照。按实际生成规则排除根目录备份，保留对任意嵌套仓库、越界链接和敏感文件的检查。
- 独立定向要包含暂存、修改、删除和新增的输入。相同快照、选择、选项、平台策略与门禁上下文才共享在途执行，失败也要传给等待者。执行中输入改变时禁止签收新内容。
- 用未提交的故障用例、并发提交、执行中改动、预检失败和关闭开关分别验证。拿原门禁逐例对照通过结果，见 [20261220-052200-studio-wsl-signoff](../LOG.md#20261220-052200-studio-wsl-signoff)。

### 10. 前端的假页面
<!-- lesson: TEST-015 | 断言不要直接比较假页面的元素 | vitest 断言 toBe 元素 卡住 超时 内存 reactDom | web/src/testSupport/reactDom.ts -->
- **`expect(元素).toBe(另一个元素)` 失败时会打印整棵假页面**，进程卡住直到超时或内存耗尽，看上去像用例没有结果。改成 `expect(a === b).toBe(true)`，或者比较下标和文字。

<!-- lesson: TEST-016 | 轻量 DOM 替身 TestElement.matches 须兼容现代伪类 | TestElement matches focus-visible 伪类 reactDom DOM 替身 | web/src/testSupport/reactDom.ts | TEST-015 -->
- 前端单测使用的轻量 DOM 替身 `TestElement.matches` 若仅硬编码支持 `:disabled`，当焦点管理或无障碍代码调用 `el.matches(':focus-visible')` 时，会在测试环境一律返回 `false`，导致真实浏览器能命中的分支在单测中被静默跳过或行为失真。
- 在 `TestElement.matches` 的伪类分支中显式兼容 `:focus-visible` 等组件依赖的现代伪类，确保轻量 DOM 替身与真实浏览器的选择器语义保持一致（`web/src/testSupport/reactDom.ts`，`5f0f7019`）。

<!-- lesson: TEST-017 | 高核数 Windows 下限制 Vitest 进程池上限并避免双平台并发参数泄漏与清理掩错 | Vitest poolOptions maxForks maxThreads MaxListenersExceededWarning STATIC_OVERLAP_MODULES run_tests_parallel run_wsl_regression BrokenPipeError ProcessLookupError killpg | web/vitest.config.cts, scripts/run_tests_parallel.py, scripts/run_wsl_regression.py, scripts/wsl_trial.py, scripts/wsl_trial_guest.py | TEST-011 TEST-015 -->
- 在高核数 Windows 宿主上，Vitest `test.projects` 中仅含 2 个测试文件的 `forks` 项目若不显式设上限，会按宿主 CPU 核心数拉起约 27 个空转 Node 子进程并触发 `MaxListenersExceededWarning`；须在 `web/vitest.config.cts` 顶层同时限定 `poolOptions.threads.maxThreads` 与 `poolOptions.forks.maxForks`（如 `FORKS_TESTS.length`），消除空转进程与告警（`24ca3c33`）。
- 双平台 Python 回归脚本中，`run_tests_parallel.parse_options()` 须区分显式传入与默认 `-j`/`--heavy-jobs`，避免将 Windows 默认的 `-j 8 --heavy-jobs 4` 误传给 WSL2；同时将静态已知的 Windows 专属/必跳过模块纳入 `STATIC_OVERLAP_MODULES` 与 WSL2 单批并发重叠执行，并在 `wsl_trial.py` 写包捕获 `BrokenPipeError`/`OSError` 与 `wsl_trial_guest.py` 的 `os.killpg()` 捕获 `ProcessLookupError`，防止早期退出或清理竞态掩盖 `guest.err` 诊断或丢弃已通过结果（`536ee636`、`24ca3c33`）。

---

## 五、Studio 前端架构、并发竞态与 UX 规范

### 1. 异步竞态与多工作区串数据防护
<!-- lesson: UI-001 | 工作区切换后的过时响应 | 请求序号 并发 扫描 竞态 | web/src/components/settings/AssistantSettings.tsx | UI-003 -->
- **过时响应覆盖（`20261126-123645-m2-scan-stale-response`、`AssistantSettings.tsx`）**：扫描/模型发现/保存接口返回时，用户可能已切换选项或工作区。必须用单调递增的请求序号（`modelsRequest`、`probeRequest`）与编辑代次（`editEpoch`）守卫，丢弃过期响应。
<!-- lesson: UI-002 | 底栏调用输出缺失与空结果缓存 | 终端 未记录 标准输出 artifact | src/vibebaton/engine.py, web/src/components/guided/BottomDock.tsx, web/src/components/guided/BottomDock.test.ts, tests/test_http_provider_engine.py -->
- **模型已回复，重开底栏仍显示“未记录”。** 部分 CLI 只写标准输出，底栏还会缓存调用结束前读到的空结果。
  `_dispatch_provider` 只在输出文件缺失或为空时补写非空的 `res.text`。若上次请求成功但 `output` 为空，再次点开该调用时 `openCall` 会重新读取。
  修复前失败的 3 项断言均通过。见 [终端输出记录](../LOG.md#20261203-212500-dock-terminal-output)和 [`BottomDock.test.ts`](../web/src/components/guided/BottomDock.test.ts)（`89472b3`）。
<!-- lesson: UI-003 | 服务端绑定源工作区避免串写 | 竞态 串数据 切换 workspace_generation 工具检查 expected_workspace | src/vibebaton/web_server.py, src/vibebaton/web_assistant.py, web/src/components/guided/GuidedSetupStep.tsx, tests/test_guided_api.py -->
- **跨工作区切换隔离（`20261207-034318-p14-m3-run-workspace-guards`、`20261207-035849-p14-m3-workspace-concurrency`）**：所有写入、诊断、重试与运行链接在并发切换工作区时，必须在服务端同一把锁内校验并绑定**源工作区及其 `workspace_generation`**，防止“切换后把 A 项目的草稿/限额写进 B 项目”。
- 检查工具时，用户可能切走又回到原目录。路径相同，旧检查的代次已经失效。服务端在锁内核对路径和代次，在锁外运行慢探测，返回结果前再持锁复核。失配时返回 `409 WORKSPACE_CHANGED`，清掉旧结果，允许用户重新检查。
- `tests/test_guided_api.py` 的 `test_scan_workspace_binding` 覆盖了扫描前和扫描中的切换。浏览器复核还要在切回同一目录后点“重新检查”，确认请求使用新代次且旧会话未写入（`fcce4095`）。
<!-- lesson: UI-019 | 前端深链接鉴权门控与异步代次守卫 | authRequired 深链接 URL 参数 loader 切换 epoch 代次 迟到响应 竞态 | web/src/App.tsx, web/src/components/guided/EvidenceMatrix.tsx, web/src/components/inspector/GraphEditor.tsx, web/src/components/settings/AssistantSettings.tsx, web/src/components/settings/CredentialSettings.tsx | UI-001 UI-003 -->
- **未登录门控与组件复用边界最易因副作用过早执行或迟到响应回写导致丢参、串态**：
  - 当应用处于 `authRequired` 未登录态时，不得触发会改写或剥离 URL 深链接参数的副作用，应待鉴权通过后再消费并清理参数；
  - 组件在复用边界切换 `loader`、目标工作区或表单配置时，必须立即清空依赖旧源的派生状态，并用单调递增的请求代次（`epoch` / 序号）与归属校验丢弃迟到的诊断探测、凭据校验、保存与回执加载响应。

### 2. React 状态更新的闭包陷阱
<!-- lesson: UI-004 | React 闭包覆盖刚更新的上下文窗口 | draft chooseMode 状态 覆盖 | web/src/components/settings/AssistantSettings.tsx | HTTP-007 -->
- **踩坑（本次 `AssistantSettings.tsx` 修复）**：在 `chooseMode` 中连续调用 `chooseCli(...)` 再调用 `update({ mode, advanced: ... })` 时，当前渲染闭包里的 `draft` 还是旧值，后者会把前者刚算出的 `advanced.contextWindow` 覆盖回去。
- **解法**：同一事件周期内不要对同一 state 切片做“子函数局部更新 + 外层用旧快照覆盖更新”；应先判断分支、合并成一次状态补丁，或全部使用函数式更新且不互相覆盖同一子对象。
<!-- lesson: UI-020 | React useSyncExternalStore 在 active 切为 false 时因同快照跳过提交 | useSyncExternalStore Object.is bailout liveClock active 定时器 订阅 useState | web/src/engine/liveClock.ts, web/src/engine/liveClock.test.ts | UI-004 -->
- **踩坑**：用 `useSyncExternalStore` 实现共享时钟/轮询 Hook 时，若在 `active` 从 `true` 切为 `false` 的到期 tick 上退回返回旧的冻结锚点快照，React 会判定 `Object.is(next, prev) === true` 并直接跳过（bailout）子组件更新提交，导致界面停留在过期状态。
- **解法**：仅在模块级共享底层定时器与订阅分发，各 Hook 实例使用独立 `useState` 持有当前时间值，确保 `active` 转为 `false` 时的末次 tick 更新总能稳定提交。

### 3. 交互细节、渲染性能与视觉克制
<!-- lesson: UI-005 | 流式渲染开销与画布节点重叠 | 打字 时间线 画布 行距 | web/src/components/assistant/AssistantPanel.tsx, web/src/engine/liveRunGraph.ts -->
- **流式体验与性能（`20261205-000100-frontend-runtime-and-test-hygiene`、`20261211-090206-assistant-stream-pacing`）**：
  - 时间线截断保留最近 200 条、Markdown 渲染做记忆化（避免流式刷新时整段历史重复 parse）、流式输出做匀速打字节奏平滑；
  - 运行画布卡片高度（175px）大于旧行距（150px）会造成节点重叠，必须用显式几何常量（`LIVE_ROW_GAP = 200`）约束。
<!-- lesson: UI-006 | 键盘焦点和窄屏主操作 | Escape 375px 双语 键盘 窄屏 -->
- **全键盘、单浮层与 375px 窄屏底线（Phase 4–5）**：
  - 全局弹窗/抽屉/命令面板单浮层互斥与 `Escape` 焦点还原；
  - 每次 UI 改动需经纯键盘、375px 窄屏与双语（中/英）深浅色走查，防英文/中文标签溢出或首屏看不到主操作。
<!-- lesson: UI-007 | 状态色和主操作的视觉层级 | Unslop 视觉 按钮 -->
- **Unslop 视觉克制**：去冗余渐变/阴影/嵌套卡片与拟人化文案，状态色专有化（如绿色留给门禁通过回执），每幕保持单一清晰主按钮。
<!-- lesson: UI-008 | Markdown 宽表格被挤成一字一行 | overflow-wrap 横向滚动 表格 | web/src/components/assistant/AssistantPanel.css, web/src/components/ui/MarkdownView.css -->
- **`overflow-wrap: anywhere` 会继承进表格（`20261207-173000-assistant-ux-batch`，`AssistantPanel.css`）**：助手回答里的宽表格每格被挤成一字一行，外层的横向滚动永远不触发。根因是消息容器的 `overflow-wrap: anywhere` 继承到单元格，把表格最小宽度压到单字。解法：单元格恢复正常断行，表头不换行，宽表交给外层横向滚动。
<!-- lesson: UI-009 | 底栏区分并行模型调用与重试 | 运行中 高亮 计数 role_invoked | web/src/components/guided/BottomDock.tsx, web/src/components/guided/BottomDock.test.ts | UI-010 -->
- **底栏只列调用开始事件，分不清同一模型的并行任务和重试。**
  按 `actor`、`task_id`、`milestone_id` 配对 `role_invoked` 与 `role_completed`。三项相同的重试只保留最新一次运行标记。
  回放 T1 重试、T2 并行、T3 完成的事件后，只高亮 T1 的新调用和 T2，暂停运行后高亮清空。
  见 [`BottomDock.tsx`](../web/src/components/guided/BottomDock.tsx) 的 `runningCallIds` 和[模拟快照验证](../LOG.md#20261214-205252-live-model-dock)。
<!-- lesson: UI-010 | 运行中模型选中后变灰 | 高亮 点击 选中 蓝色 CSS | web/src/components/guided/BottomDock.css, web/src/components/guided/BottomDock.tsx | UI-009 -->
- **点选运行中的模型后，蓝色行变灰。** 通用的 `[aria-pressed='true']` 规则排在运行样式之后，覆盖了蓝底。
  在通用规则后补上 `[data-running='true'][aria-pressed='true']`。浏览器点击示例行后，蓝底加深、边框和运行标记仍可见。
  见 [`BottomDock.css`](../web/src/components/guided/BottomDock.css) 和[选中状态复验](../LOG.md#20261214-210129-dock-selected)。

<!-- lesson: UI-017 | 浏览器会误报减少动效 | 动效 消失 不滚动 跳动 prefers-reduced-motion 误报 Edge 自启 matchMedia dnd-kit sonner | web/src/lib/motion.ts, src/vibebaton/studio_startup.py -->
- **动效「没了」，先查浏览器报告了什么（`20261225-223000-ui-libraries-review`）**：随 Windows 登录自启的浏览器可能过早读到动画设置，此后一直报告「减少动效」。全新配置的浏览器和无头测试都重现不了，用 CDP 的 `Emulation.setEmulatedMedia` 设 `prefers-reduced-motion: reduce` 才能重现。新写的动效看 `data-motion` 或 `useReducedMotion`，不要只写媒体查询。第三方库用脚本问浏览器的，由 `answerMotionQueries` 统一回答；样式里自带媒体查询的，要单独盖回去。
<!-- lesson: UI-018 | 靠样式实现的行为要在真实浏览器里验证 | CSS 优先级 animation 简写 animation-play-state 悬停 暂停 不生效 | web/src/components/QuickStartModal.css -->
- **`animation` 简写会把播放状态设回 `running`**：暂停规则写在后面但优先级更低时，从来不会生效。教程的「鼠标放上去就停住」就是这样，单元测试直接调用回调，照样全过。靠样式实现的行为要在真实浏览器里量一次，再留一条比较两条规则优先级的用例。

<!-- lesson: UI-021 | 将高频实时计时器下沉到叶子组件并对过期截止时间停表 | useLiveClock 定时器 重渲染 级联 叶子组件 倒计时 截止时间 性能 | web/src/components/guided/BottomDock.tsx, web/src/components/guided/GuidedSignOffPanel.tsx, web/src/components/guided/GuidedBrainstormStep.tsx, web/src/components/assistant/AssistantPanel.tsx, web/src/components/settings/ProjectPricing.tsx, web/src/components/settings/RemoteAccessSettings.tsx | UI-005 UI-020 -->
- 在工作台、签收面板、共创面板、助手面板或设置页容器顶层直接订阅 1s/30ms 实时计时器（如 `useLiveClock` 或流式逐字揭示定时器），每次 tick 都会触发整棵子树重渲染级联，放大布局与渲染开销。
- **规则**：把实时耗时、倒计时与流式揭示定时器隔离到仅渲染该局部文本的叶子组件中，并记忆化父级派生状态与回调 props；同时将 `useLiveClock` 的 `active` 条件严格门控在“存在活跃且尚未过期的截止时间”上（如配对码或价格倒计时到期即停表），避免无意义常驻轮询（`bc611d16`、`b7ee717b`、`fcade670`、`192c6036`）。

<!-- lesson: UI-022 | 前端切工作区须重置 seeded/序号令牌并在关窗或失焦时清理浮窗拖拽状态 | seeded loadSeq sequence client 切换工作区 重置 草稿 AssistantRoot finishMove window.blur useLayoutEffect 拖拽卡死 | web/src/components/settings/WorktreePresetsSettings.tsx, web/src/components/settings/Notifications.tsx, web/src/components/settings/SceneModeSettings.tsx, web/src/components/guided/FailureDiagnosisDialog.tsx, web/src/components/guided/RecoveryDialog.tsx, web/src/components/assistant/AssistantRoot.tsx | UI-015 UI-019 -->
- 持有 `seeded` ref、请求序号（`loadSeq` / `sequence`）或 `client` 级缓存的设置页与弹窗组件（`WorktreePresetsSettings`、`Notifications`、`SceneModeSettings`、`FailureDiagnosisDialog`、`RecoveryDialog`），在 `client` 切换或置为 `null` 时必须立即重置草稿/派生结果并递增序号令牌，且所有在途响应回写与 `finally` 解锁前都须核验序号与当前工作区一致，防止旧工作区请求回写污染新视图（`b631ca8c`、`f7a7060a`、`d7480249`）。
- 浮窗拖拽交互（`AssistantRoot.tsx`）须对齐缩放清理逻辑：补齐 `finishMove`、`window.blur` 监听及 `useLayoutEffect([open, outlet, finishMove])` 清理，防止拖拽中途按 `Escape`/`Ctrl+/` 关闭面板、切换出口或窗口失焦后残留 `moving` 状态，导致触控永久无法拖动或桌面端下次拖动误写旧坐标（`c6b0a4e7`）。

### 4. 助手面板的打开速度、重放与会话记忆
<!-- lesson: UI-011 | 助手重开时重复扫描模型 | CLI 探测 缓存 首屏 性能 | src/vibebaton/cli_registry.py, web/src/components/settings/AssistantSettings.tsx -->
- **每次打开等 4 秒多（`20261207-191500-settings-scan-cache-and-copy`，`44cd26f`）**：前端每次打开都清空模型发现结果重新请求，后端 `cli_registry.scan_host_clis` 串行探测 7 个 CLI，实测 4.4 秒。解法：探测改并行，扫描结果缓存（默认 10 分钟，可设置，重新扫描或切换工作区时清掉）；前端重开时沿用上次成功的结果并在后台刷新，实测从 1.1–2.2 秒降到约 15 毫秒。
- **优化不能绕过既有安全测试**：第一版想让同一工作区重开时跳过核对，被既有安全测试挡下后撤回，改成 600 毫秒内不显示提示，工作区信息仍每次重新读取。
<!-- lesson: UI-012 | 重开面板重复播放最新回答 | 重放 打字 store | web/src/components/assistant/assistantStore.ts -->
- **重开面板重放最新回答（`20261207-173000-assistant-ux-batch`）**：面板关闭即卸载，重开后组件内的“已播放”标记重置，最新回答又打一遍字。这类状态要放进 store，每条回答只打字一次。
<!-- lesson: UI-013 | 确认卡结果丢失导致无法改回 | 会话 历史 记忆 取消 | src/vibebaton/assistant.py, src/vibebaton/web_assistant.py -->
- **确认卡的结局要写回会话历史（同上，`6783572`）**：确认卡把预算档改掉后，再说“帮我改回来”改不回。根因是卡片确认、取消、失败后结果不进 `session.messages`，模型不知道已经执行，也不知道原值。解法：卡片结局（含改前→改后）作为一条记录追加进历史；“改回来”仍然出确认卡。

---

## 六、状态持久化、安全与远端鉴权

### 1. 零密钥（Zero-Secret）红线
<!-- lesson: SAFE-001 | 日志与配置脱敏、凭据只写 | 脱敏 泄露 零密钥 | src/vibebaton/credentials.py, src/vibebaton/web_server.py -->
- DSH overlay 补丁文件、模型目录缓存、`baton.toml`、`--metrics-dir` JSONL、脱敏导出包、错误提示与访问日志**绝对不落盘或打印明文密钥**（URL 剥离 `userinfo`、headers 过滤鉴权头、DSH YAML 剥离字面 `apiKey`、访问日志省略查询串 `20261213-014839-m1-read-only-snapshot`）。
- 凭据编辑器采用**只写不回显**模式，前端只展示掩码或就绪布尔状态。

### 2. 桌面回环 vs 远端隔离
<!-- lesson: SAFE-002 | 桌面专属接口与远端鉴权 | 回环 远程 Origin 同源 白名单 | src/vibebaton/web_auth.py, src/vibebaton/web_server.py, src/vibebaton/web_assistant.py -->
- **教训（`20261212-230123-assistant-desktop-only`、`20261213-030620-m2-launcher-loopback-port`）**：外网认证上线后，曾出现助手接口绕过桌面专属限制的缺口。
- **解法**：桌面免配对口令严格限定在回环地址（loopback），非回环访问强制走 SHA-256 扫码会话鉴权，敏感与本地专属接口逐一校验请求来源与作用域；`Origin` 校验收紧为同源加显式白名单 `VIBEBATON_DEV_ORIGINS`；文件打开接口只读取不执行脚本。
<!-- lesson: SAFE-003 | 远端安全守卫三原则 | LOCAL_DESKTOP_ONLY SSE 吊销 重检 X-Forwarded-For Host Tailscale 伪造 反代 | src/vibebaton/web_server.py, src/vibebaton/web_auth.py, tests/test_web_auth.py | SAFE-002 DATA-003 -->
- **远端访问与反代场景下的三项强约束（缺一即构成越权缺口）**：
  - **写接口默认归口桌面专属白名单**：任何新增的本地凭据、配置、暂存恢复或工作区写接口，必须显式登记到 `_LOCAL_DESKTOP_ONLY_HANDLERS`，并在鉴权测试中覆盖远端拒绝；
  - **SSE 长连接唤醒前重检权限**：已建立的 SSE 推送流不可只在握手时鉴权，每次唤醒写帧前必须重新核验会话有效性、锁屏状态与传输权限，会话吊销后立即断流；
  - **反代地址取最右端且不信客户端 `Host`**：解析 `X-Forwarded-For` 时取受信任反代追加的最右端地址而非可由客户端伪造的最左端；绝不把客户端自报的 `Host` 头当作 Tailscale 等私网传输层的身份证明。
<!-- lesson: SAFE-004 | 工作树预设删除目标前须逐级校验父目录符号链接与联接 | symlink junction 符号链接 目录联接 工作树预设 restore_modified_preset_files lexists 越界删除 | src/vibebaton/git_ops.py, tests/test_worktree_presets.py | WIN-018 SAFE-003 -->
- **工作树预设恢复/清理删除 `dst = wt_root / rel` 前，仅检查 `dst` 本身是否为链接远远不够**：若 `rel.parts[:-1]` 中任一父目录已被替换为指向外部宿主的 symlink 或 Windows junction，`os.path.lexists(dst)` 与后续删除操作会穿透该父链接，误删宿主目录中的外部文件。
- **规则**：删除任何相对路径目标前，必须自顶向下逐级校验 `rel.parts[:-1]` 的每个父目录组件，发现首个符号链接或目录联接立即停止并拒绝穿透删除。

<!-- lesson: SAFE-005 | 读路径与工作树校验须逐级拦截中间符号链接与目录联接 | symlink junction reparse read_chat presets brainstorm worktree 越界读取 | src/vibebaton/diagnosis.py, src/vibebaton/presets.py, src/vibebaton/brainstorm.py, src/vibebaton/assistant_tools_run.py, tests/test_failure_diagnosis.py, tests/test_presets.py, tests/test_brainstorm_hardening.py, tests/test_assistant_tools_live_worktree.py | SAFE-004 -->
- 读路径与工作树边界校验不能只判断最终文件存在或仅检查末尾节点的 `is_symlink()`：若中间父目录（如 `.baton`、`.baton/worktrees`、`run_dir/diagnosis`、预设子目录或仓库根目录下的 `README.md`）被替换为符号链接或 Windows 目录联接（junction / `st_reparse_tag`），读取或工作树定位就会穿透逃逸到预期根目录之外，同时未限制读取字节上限还可能被大文件拖垮内存。
- 凡涉及受限目录读取与工作树定位，均须逐级校验未解析的中间目录与目标本身是否为 symlink / junction / reparse point，核验 `resolve()` 结果未偏离根目录，并设硬性字节上限：`diagnosis.read_chat` 拦截 `diagnosis` / `diag_dir` / `chat.jsonl` 链接并限 4 MiB（`c227c079`）；`presets._validate_preset_in_directory` 逐段检查未解析中间组件并限 2 MiB（`bd3896b6`）；`brainstorm.project_context` 通过 `_is_safe_repo_file` 拦截 `README` 符号链接逃逸并限制上下文与清单读取字节（`b2ca40f4`）；`assistant_tools_run._validated_task_worktree` 同时校验 `.baton` 与 `.baton/worktrees` 及其 `resolve()` 归属（`4a5089a6`）。

<!-- lesson: SAFE-006 | 助手记忆与画像全写入口密文拦截对齐及提示词注入纵深防御 | SECRET_DETECTED patch_memory put_profile _has_suspected_secret 提示词 脱敏 纵深防御 | src/vibebaton/web_assistant_memory.py, src/vibebaton/web_assistant_profile.py, src/vibebaton/assistant.py, tests/test_assistant_memory_api.py, tests/test_assistant_memory_injection.py, tests/test_assistant_profile_api.py | SAFE-001 DATA-004 -->
- 仅在创建入口拦截疑似密钥而遗漏编辑或画像更新入口，会导致调用方通过 `PATCH` / `PUT` 绕过密文检查把密钥写入本地记忆或助手画像；即使所有写入口都拦截，磁盘上的 `memory.json` 或画像文件仍可能被外部手工改写后直接拼入系统提示词发往上游模型。
- 必须对齐全量写入口并在拼装提示词前叠加二次脱敏形成纵深防御：`web_assistant_memory.patch_memory` 与 `web_assistant_profile.put_profile` 统一调用 `_has_suspected_secret` 拒绝含疑似密钥的内容（返回 `400 SECRET_DETECTED`）；`assistant.answer` 在将 `memory_section` 与 `persona_section` 注入系统提示词前，再经 `case_export._literal_secret_patterns` 与 `case_export._replace_secrets` 做最后一道脱敏防线（`b295f5de`）。

<!-- lesson: SAFE-007 | 生成 !!js YAML 叠加配置须用 json.dumps 编码字面量、原子写入并深度剥离认证头 | dsh_profiles !!js YAML overlay json.dumps 注入 原子写入 atomic_replace api_key authorization x-api-key x-goog-api-key | src/vibebaton/dsh_profiles.py, tests/test_dsh_profiles.py | SAFE-001 SAFE-006 -->
- `dsh_profiles.ensure_dsh_overlay_patch` 生成含 `!!js` 表达式的 YAML 叠加补丁时，仅做 `replace("'", "\\'")` 无法阻断反斜杠、换行符或控制字符引发的 JS/YAML 注入，直接 `write_text` 覆写也会在并发读取或中断时留下半截配置；同时仅在顶层剥离 `apiKey` 会漏掉嵌套缩进处的 `apiKey`/`api_key` 及 `headers` 下的认证头。
- 嵌入 `!!js` 表达式的字符串字面量必须使用 `json.dumps(...)` 编码；补丁落盘须经同目录临时文件与 `atomic_replace` 原子替换并在 `finally` 中 `suppress_unlink` 清理残留；提取上游 provider 字段时须在任意缩进层级剥离 `apiKey`/`api_key`，并在 `headers:` 块内深度剥离 `authorization`、`x-api-key`、`x-goog-api-key`，守住零密钥红线（`b692263d`）。

<!-- lesson: SAFE-008 | 查询参数校验须后置于路由与鉴权守卫且所有 SSE 流须逐帧复核撤销状态 | _dispatch _expected_workspace_query 401 403 400 LOCAL_DESKTOP_ONLY _remote_auth_required SSE _stream_access_revoked post_chat | src/vibebaton/web_server.py, src/vibebaton/web_assistant.py, tests/test_web_auth.py, tests/test_assistant_remote_boundary.py | SAFE-003 -->
- HTTP 分发器（`web_server.py:_dispatch`）中的通用查询参数解析（如 `_expected_workspace_query`）必须放在路由匹配、`_LOCAL_DESKTOP_ONLY_HANDLERS` 与 `_remote_auth_required` 鉴权守卫**之后**执行；若前置到鉴权前，未认证或无权访问的远端请求会先拿到 `400` 而非 `401`/`403`，既破坏鉴权语义也会暴露参数校验行为。
- 除 `GET /api/runs/stream` 外，所有 SSE 流式端点（包括 `POST /api/assistant/chat` 的 `emit()`）都必须在发送每一帧前调用 `_stream_access_revoked()` 复核远端会话与访问开关；一旦被吊销，须立即终止上游模型生成并关闭流连接，禁止已建流在吊销后继续吐出令牌（`9ab4e8de`）。

<!-- lesson: SAFE-009 | 远端鉴权吊销须全标签即时锁屏且配对码签发与兑换须在锁内复核开关 | RemoteAuthManager subscribeAuthLost reloadSession RemoteLoginView AUTH_REQUIRED PLAINTEXT_LAN_DISABLED storage 跨标签 锁屏 TOCTOU create_pairing_code exchange_pairing_code RemoteAuthDisabledError | src/vibebaton/web_auth.py, src/vibebaton/web_server.py, web/src/api/client.ts, web/src/App.tsx, tests/test_web_auth.py | SAFE-002 SAFE-003 SAFE-008 -->
- 远端会话被服务端吊销、远程访问被关闭或同设备另一标签页登出后，已打开的前端标签页若不统一监听失权信号，会继续停留在旧工作台界面而非即时锁屏：须在 `BatonApiClient` 提供跨 `withRunWorkspace` 共享的 `subscribeAuthLost`，于收到 `401 AUTH_REQUIRED` 或 `403 PLAINTEXT_LAN_DISABLED` 时广播，并由 `App.tsx` 将 `subscribeAuthLost`、`onStreamError` 与 `signOutRemote` 经单飞 `reloadSession` 及 `localStorage` `'storage'` 事件联动，确保同设备全部标签页立即锁回 `RemoteLoginView`（`7d507050`）。
- 服务端 `RemoteAuthManager` 禁用远程访问与配对码操作之间存在 TOCTOU 竞态：必须在 `self._lock` 内于 `create_pairing_code`（抛出 `RemoteAuthDisabledError` 并由路由映射为 `409 REMOTE_AUTH_DISABLED`）和 `exchange_pairing_code`（直接拒绝兑换）双处复核 `self._enabled`，杜绝禁用瞬间签发或兑换配对码（`b6aff5dd`）。

### 3. 容错与原子写入
<!-- lesson: DATA-001 | 外部记忆文件损坏后的降级 | 持久化 损坏 memory | src/vibebaton/assistant_memory.py -->
- 外部状态文件（如 `memory` 文件损坏 `20261207-160000-post-p15-fixes`）损坏时降级跳过而非中断主流程；
<!-- lesson: DATA-002 | 凭据与配置写入失败回滚 | 原子写入 回滚 | src/vibebaton/web_assistant.py, src/vibebaton/credentials.py -->
- 凭据或配置持久化失败时保留原状态并回滚（`web_assistant.py`、`20261213-013451-m1-session-write-failure`）；
<!-- lesson: DATA-003 | SSE 发送首帧时仍占用 SQLite | WinError 32 Windows 文件锁 连接释放 实时推送 | src/vibebaton/web_server.py, tests/test_web_server.py -->
- **实时推送测试连续两次在清理 SQLite 文件时报 `WinError 32`。** 在 `_write_sse` 入口统计连接，发现发送首帧时仍占着一个数据库连接。
  `_stream_changed` 用短连接检查变化，读完即关闭，再发送事件或等待。首帧写出时的连接数从 1 降到 0，4 项推送测试通过。
  见 [`test_web_server.py`](../tests/test_web_server.py) 的 `test_stream_releases_database_before_writing_or_waiting` 和[合入复验](../LOG.md#20261211-201449-audit-integration)。

<!-- lesson: DATA-005 | 旧请求可能覆盖同一工作区的新蓝图 | 草稿 重放 重置 重新开始 多标签页 launch_request_id | src/vibebaton/web_server.py, tests/test_guided_session_api.py, web/src/components/guided/GuidedBrainstormStep.tsx -->
- 旧发车请求重放时，新输入可能还没有请求编号。两个页面也可能指向同一工作区和同一父运行，却看到不同版本的草稿。
- 重放只回填空白会话或同一请求。重置可见对话时，在同一把锁内比较工作区、父运行和确认时的草稿，内容已变化就保留新稿并提示刷新。
- 交叉验证未发送输入、在线草稿、对话消息和粘贴文本，并保留正常重放、重置及重启后的恢复用例。见[蓝图实测](../LOG.md#20261226-053447-audit-handoff-session)。

<!-- lesson: DATA-006 | SQLite 写事务内复核控制态与归档态 | BEGIN IMMEDIATE 写事务 archived_at status run_stop_requests 竞态 回滚 恢复 | src/vibebaton/web_server.py, src/vibebaton/milestone_recovery.py, tests/test_guided_lineage_api.py, tests/test_milestone_recovery.py | ENG-005 DATA-005 -->
- **跨外部 IO 的先读后写极易覆盖并发归档、暂停或停止指令**：`_rollback_lineage`、`milestone_recovery` 等流程在事务外检查运行状态后，若经过外部 Git 或文件系统 IO 再进入 SQLite 写事务，期间原运行可能已被并发归档、暂停或收到停止请求。
- **规则**：凡经历事务外 IO 再提交状态变更的写路径，必须在 `BEGIN IMMEDIATE` 写事务内重新查询并核验 `status`、`archived_at` 与 `run_stop_requests`，条件已变则立即中止回滚，绝不凭旧快照覆写控制态。

<!-- lesson: DATA-007 | 本地持久化损坏自愈与配置热重载容错 | 缓存 损坏 字段类型 单行截断 自愈 热重载 KeyError TypeError AttributeError | src/vibebaton/model_catalog.py, src/vibebaton/assistant_memory.py, src/vibebaton/assistant_export.py, src/vibebaton/config.py | DATA-001 DATA-002 -->
- **本地缓存、记忆、导出日志与配置文件损坏不应造成永久 500 或打崩运行引擎**：
  - 缓存反序列化（如 `model_catalog`）须校验关键字段类型，遇类型损坏或结构异常时安全降级回退，保证清除或强制同步能够覆盖重建；
  - 记忆与 JSONL 日志读路径须容忍单行截断与非法 JSON，隔离损坏文件以便自愈，不阻断后续读取与清空；
  - `HotReloadConfig.reload` 等配置热重载入口须捕获 `KeyError`、`TypeError`、`AttributeError` 等解析与结构异常，保留上一次有效配置并记警告，绝不让一次手改失误击穿在线主循环。

<!-- lesson: DATA-008 | SQLite 复合索引升序配合逆向扫描消除 TEMP B-TREE 与可选条件拆分 | SQLite 复合索引 ASC DESC rowid USE TEMP B-TREE ORDER BY repo_path created_at IS NULL 索引失效 | src/vibebaton/db.py, tests/test_db_indexes.py | DATA-006 -->
- **SQLite 会向索引键隐式追加 `rowid ASC`**：为 `WHERE repo_path = ? ORDER BY created_at DESC, rowid DESC` 建索引时，若写成 `(repo_path, created_at DESC)`，键序为 `(created_at DESC, rowid ASC)`，与 `rowid DESC` 反向，仍会触发 `USE TEMP B-TREE`；改为升序 `(repo_path, created_at)` 后，SQLite 可直接逆向扫描索引，零临时 B 树满足 `(created_at DESC, rowid DESC)`。
- **可选过滤条件在 Python 侧拆分支**：避免在 SQL 中写 `(? IS NULL OR repo_path = ?)`，该模式会阻止 SQLite 选定复合索引；应按参数是否为空在 Python 层拼接对应查询分支，并用 `EXPLAIN QUERY PLAN` 回归测试锁定执行计划。

<!-- lesson: DATA-009 | SQLite schema 快路径须仅在无 _RunRequest 时启用且 PRAGMA 失败须关连接 | PRAGMA user_version _init_schema _RunRequest _connect 连接泄漏 WAL synchronous | src/vibebaton/db.py, tests/test_db_indexes.py | DATA-003 DATA-008 -->
- `StateStore._init_schema` 用 `PRAGMA user_version` 命中全表与索引已就绪的快路径时，若未限定 `request is None`，会在带 `_RunRequest` 参数的初始化调用上跳过重试与事件水位同步路径；快路径必须门控为 `user_version == _SCHEMA_USER_VERSION and request is None`。
- 同时 `StateStore._connect()` 里的 `PRAGMA busy_timeout`、`PRAGMA synchronous = NORMAL`、`PRAGMA foreign_keys = ON` 等初始化语句必须置于 `try ... finally: conn.close()` 块内，避免任一 PRAGMA 抛错时泄漏未关闭的 SQLite 连接句柄（`7a1023be`、`d2333e6f`）。

<!-- lesson: DATA-010 | 超长失败日志诊断须读文件尾部且定长文本读取须防截断多字节 UTF-8 误判 | diagnosis tail _read_bounded strict UTF-8 截断 多字节 上限 _MAX_REPO_TEXT_BYTES | src/vibebaton/diagnosis.py, src/vibebaton/evidence.py, src/vibebaton/assistant_tools_repo.py, tests/test_failure_diagnosis.py, tests/test_evidence.py, tests/test_assistant_tools_repo.py | WIN-019 ENG-008 -->
- 失败任务输出日志超过字节上限时，诊断提取（`diagnosis._last_outputs`）若默认从文件头截断再切末尾字符，读到的仍是头部日志而非真正包含报错与回溯栈的尾部，必须显式传入 `tail=True` 读取文件尾部（`90a56efc`）。
- 定长文本读取在字节边界可能切在多字节 UTF-8 字符中间：`evidence._read_bounded(..., strict=True)` 须在严格 UTF-8 解码前先判定 `strict and truncated`（或在严格解码前剥离不完整的多字节 UTF-8 尾字节），避免被截断的合法大文件因 `UnicodeError` 误返 `None`；同时仓库文本搜索与分页读取（`assistant_tools_repo.py`）须先按 `_MAX_REPO_TEXT_BYTES` 拦截超大文件，防止无界内存加载（`9aa4b796`）。

<!-- lesson: DATA-011 | 不可信 JSON 解析与递归遍历须防 RecursionError 击穿 | RecursionError json.loads 深层嵌套 不可信 JSON 容错 | src/vibebaton/mcp_server.py, src/vibebaton/assistant_memory.py, src/vibebaton/quota_parser.py, src/vibebaton/opencode_api.py, tests/test_mcp_server.py, tests/test_assistant_memory_store.py | DATA-007 -->
- Python 标准库 `json.loads` 在解析极深嵌套 JSON（如千层 `[` / `{`）时会抛出 `RecursionError`，而 `RecursionError` 不是 `ValueError` 或 `json.JSONDecodeError` 的子类；仅捕获 `ValueError` / `JSONDecodeError` 的解析与递归遍历入口会被恶意或损坏输入直接击穿，引发进程崩溃或未捕获异常。
- 凡解析来自外部协议、标准输入、上游响应、CLI 输出或本地可编辑文件的 JSON，均须将 `RecursionError` 与 `ValueError` / `JSONDecodeError` 一并捕获并按非法输入安全降级：`mcp_server.py` 的图校验与 JSON-RPC 读循环、`assistant_memory.py` 的 `memory.json` 与 JSONL 读取、`quota_parser.py` 的限额输出解析及 `opencode_api.py` 的响应与缓存解码均已显式兜底 `RecursionError`（`92197c2d`、`b295f5de`）。

<!-- lesson: DATA-012 | SQLite 多值过滤改用 UNION ALL、覆盖部分索引与 _init_schema 只读快路径谓词对齐 | SQLite UNION ALL idx_events_run_kind 覆盖部分索引 idx_events_run_activity MAX(created_at) _init_schema needs_reconcile BEGIN IMMEDIATE merge_intent | src/vibebaton/db.py, tests/test_db_indexes.py | DATA-008 DATA-009 -->
- **多 `kind` 过滤与最新活动时间查询的索引计划**：`WHERE run_id = ? AND kind IN (...) ORDER BY id` 会令 SQLite 退化为经 `idx_events_run` 扫描该运行全部事件行，改写为按单 `kind` 拆分的 `UNION ALL` 查询（`_query_events_by_kinds`）可稳定命中 `idx_events_run_kind`（实测 ~45.8x 提速）；`MAX(created_at) ... WHERE kind NOT IN (...)` 则需建立覆盖部分索引 `idx_events_run_activity ON events(run_id, created_at, id) WHERE kind NOT IN (...)`（实测 ~239x 提速），并用 `EXPLAIN QUERY PLAN` 单测锁定。
- **`_init_schema` 只读快路径谓词必须与实际对账条件完全一致**：若 `needs_reconcile` 漏掉对账逻辑中的排除项（如 `merge_intent`）或未按 `self.workspace` 限定 `phase_receipts` 检查范围，会导致每次只读打开都误判需要修复并获取 `BEGIN IMMEDIATE` 写锁，放大并发阻塞；任何对账过滤条件变更都必须同步更新只读快路径谓词（`4a246074`）。

<!-- lesson: DATA-013 | Studio 读热路径单连接批查、解析前廉价列预过滤与预设图 stat 缓存 | N+1 单连接 批查 derive_briefing derive_inbox generate_battle_report _get_runs count_human_interventions _HUMAN_ACTORS json.loads _load_graph mtime_ns 性能 | src/vibebaton/db.py, src/vibebaton/interventions.py, src/vibebaton/report.py, src/vibebaton/presets.py, src/vibebaton/web_server.py | DATA-008 DATA-012 SAFE-005 -->
- Studio 高频只读接口（`derive_briefing`、`derive_inbox`、`generate_battle_report`、`_get_runs`）逐运行、逐表反复打开 SQLite 连接并对全部事件执行 `json.loads`，在长运行或多运行仓库下会产生显著 N+1 延迟：
  - 将跨表/多运行聚合查询收敛为单 SQLite 连接批查（`get_briefing_batch_data`、`get_battle_report_data`、`get_runs_list_data`），消除循环内重复建连（实测 `derive_inbox` 4.6x、`derive_briefing` 3.1x、`_get_runs` 3.2x 提速）；
  - 对事件荷载解析遵循“先用廉价标量列过滤、再排序与 `json.loads`”：`interventions.count_human_interventions` 先过滤 `actor in _HUMAN_ACTORS` 再排序解包（实测 71.6x 提速），`derive_briefing` 跳过非荷载事件的 JSON 反序列化；
  - 预设图读取（`presets._load_graph`）以 `(path, mtime_ns, size)` 做线程安全缓存并返回深拷贝防调用方污染，同时保留完整的符号链接/重解析点路径校验（`6d50c57f`）。

---

## 七、需求立项与验证方法论

### 1. RFC 立项先做两轮对抗式复核与前置假设核实
<!-- lesson: RFC-001 | 立项复核接口和验收语义 | RFC 规划 歧义 白名单 derive_evidence | src/vibebaton/evidence.py, src/vibebaton/plan_lint.py -->
- 从 Phase 14 到 Phase 29 的实践证明：立项前用异构模型做两轮对抗复核（单期常修出 18–44 处接口歧义、边界漏洞与状态冲突），同时先在真实仓库核实工程假设（如遥测字段是否真实落盘），比直接发车后返工省数倍成本。
- **只核行号不够，要核语义（`20261205-203000-p11-rfc-fix-and-run-retry`）**：Phase 11 立项时只核对了代码行号，漏掉两处歧义（零匹配的点分 ID、确认绑定的一致性），自举运行跑了约一小时后一个任务三次门禁失败、另一个提出范围修订，只能人工改 RFC、扩白名单再重试。立项前把每条规则和验收断言对照它依赖的现有函数读一遍（如 `derive_evidence` 只把确认绑定计入 `bound_not_run`）；白名单只有测试文件的任务，它依赖的实现规则尤其要写得没有歧义。

### 2. 外部真实项目试点才能暴露“冷启动”盲区
<!-- lesson: RFC-002 | 外部项目首跑与冷启动盲区 | 新项目 Git 身份 初始提交 试点 | src/vibebaton/git_ops.py, src/vibebaton/gates.py | WIN-001 -->
- 自举一直在 VibeBaton 自己这个成熟仓库里跑，掩盖了大量“新项目首跑”问题；引入外部试点（`WorkSchedule`、`AI_BOT`）后，直接暴露出无 Git 身份、无初始提交、Windows 门禁斜杠路径、新项目默认策略等 4+ 个真实缺陷，促成了 Phase 19/27 的根本修复。

### 3. Mock 永远不能替代真机与真实端点验证
<!-- lesson: RFC-003 | 真实端点和设备验证的必要性 | 联调 冒烟 Mock 声音 | src/vibebaton/assistant_transport.py, src/vibebaton/opencode_api.py | HTTP-002 HTTP-005 -->
- 大量线上问题只在真实联调时才暴露：
  - OpenAI 兼容端点对工具 Schema `oneOf` 报 400；
  - OpenCode Go 缺 `x-opencode-session` 报 `MissingSessionID`；
  - 声音试听 `-41 dBFS` 在真机几乎听不见（`20261207-235000-sound-preview-level`）；
  - `agy` 只读模式加 `toolPermission: strict` 会导致无人值守读文件被拒（`20261212-agy-readonly-no-strict`）。
- **结论**：单元测试保回归基线，关键外部链路与 UI 必须保留真实端点冒烟 + 无头浏览器真机走查。

### 4. 下结论前查完整的事实源
<!-- lesson: RFC-004 | 价格和模型目录的完整查询顺序 | 行情 预设 缓存 排名 | src/vibebaton/pricing.py, src/vibebaton/model_catalog.py -->
- **内置表里没有，不等于产品不知道**：换预设模型时只看了 `pricing.py` 的内置价格表，就去问用户新模型的价格，其实“模型单价”的行情缓存里早有。价格按 `pricing.resolve_model_pricing()` 的顺序查（用户自定义 → 行情缓存 → 内置表），模型清单查 `model_catalog.get_model_catalog()` 及其缓存，排名查榜单缓存。
<!-- lesson: RFC-005 | 截断的搜索输出遗漏已支持的 CLI | 搜索 截断 grep | src/vibebaton/rfc_format.py -->
- **不要拿截断的搜索输出当全貌**：曾只看了被截断的 grep 结果，就断定 `rfc_format._READ_ONLY_CLI_ARGS` 只有三个 CLI，实际早已包含 `gemini` 和 `agy`，据此排的待办大半是多余的。涉及“有没有”的结论，把定义处完整读一遍再说。

### 5. Step 6.5–10 自举与前端拆包复盘
<!-- lesson: ENGINE-001 | 并发 WAITING_HUMAN 兄弟任务停放与交付链校验 | WAITING_HUMAN unregistered_task_checkout 里程碑 交付链 read_merge_facts | src/vibebaton/engine.py, src/vibebaton/db.py -->
- **并发 `WAITING_HUMAN` 时兄弟任务须先封存停放，且禁止裸写里程碑 `PASSED`**：在 Step 6.5 中修复了兄弟任务早于封存候选即因 `WAITING_HUMAN` 抛出 `RunLimitPause` 导致恢复时误判 `unregistered_task_checkout` 的隐患，随后在 Step 7 真实自举中直接保护了 `M2-T5` / `M2-T6`。同时 v1 运行禁止 `update_milestone(..., PASSED)` 绕过交付，建下一里程碑前用 `read_merge_facts(..., allow_descendant=True)` 核验运行分支交付链（严禁改从 `base_ref` 分叉）。
<!-- lesson: UI-014 | 懒加载分包必须断开静态共享链并加失败回退 | lazy 分包 主包 gzip ErrorBoundary fallback signoffAnnotations MemoryDrawer | web/src/components/assistant/AssistantPanel.tsx, web/src/components/guided/signOffLineage.ts -->
- **动态 `import()` 遇到同入口静态共享链不会拆包，且必须有失败回退**：Step 10 中 `signOffLineage.ts` 静态导入 `signoffAnnotations.ts` 导致 `assistantStore.ts` 的动态导入失效（Vite 报 `dynamic import will not move module into another chunk`），将 `waivedAnnotations` 解耦后主包立降约 1 KB；Step 9.5 中 `MemoryDrawer` 懒加载漏了失败回退，一旦旧哈希分包 404 会导致整个应用卸载，须在 `lazy()` 的 `import().catch(...)` 提供可关闭回退组件。
<!-- lesson: DATA-004 | 只读预览禁触发生效写副作用并覆盖全类凭据脱敏 | 只读 预览 get_run recover_stale 脱敏 Basic 数据库连接串 | src/vibebaton/db.py, src/vibebaton/case_export.py, src/vibebaton/assistant_actions_run.py -->
- **只读预览不得顺手触发执行锁回收，脱敏须覆盖 HTTP Basic 与 URL 凭据**：`StateStore.get_run()` 默认调用 `_reap_stale_locks_safely()`，导致助手预览动作会修改同工作区其他失效运行状态，须传 `recover_stale=False`。同时 `case_export._SECRET_RE` 须覆盖 `Basic <base64>` 与 `scheme://user:pass@host` 数据库/HTTP 连接串，避免只读工具泄露凭据。

<!-- lesson: UI-015 | 指针捕获会改变双击事件的目标 | 拖动 双击 setPointerCapture dblclick target 合成事件 | web/src/components/assistant/AssistantRoot.tsx -->
- **指针捕获会改变 `click` / `dblclick` 的目标**：按下时由外层面板调用 `setPointerCapture`，随后的双击事件目标就是面板，按标题栏判断的复位逻辑因此从不触发。应由被按下的部分（标题栏、拖动条）自己捕获。单元测试直接向标题栏派发事件测不出这个问题，拖动、双击这类交互要用浏览器级的真实鼠标事件（如 CDP `Input.dispatchMouseEvent`）再验证一次。

<!-- lesson: UI-016 | 类型检查不能证明文案无人使用 | 无用文案 删除 messages 动态下标 Record 首屏体积 | web/src/i18n/messages.ts -->
- **类型检查通过不等于文案没人用**：删键后 `tsc` 不报错，只说明没有静态引用。状态、错误码、原因码按 `copy.errors[code]` 之类的动态下标取用，且常带 `Record<string, string>` 断言，删掉后界面会缺字。删除前还要确认键名在前端和 Python 源码里都没有以任何形式出现，并排除动态取用的分组。

<!-- lesson: ENGINE-002 | 规则开关要逐个入口核对是否真的生效 | 开关 生效 静默 停用 入口 命令行 MCP Studio 返修 型号目录 限流 | src/vibebaton/engine.py, src/vibebaton/review_separation.py, src/vibebaton/cli.py, src/vibebaton/mcp_server.py -->
- **开关打开不等于规则生效（`20261223-200415-review-separation-launch`）**：`review_separation` 上线后，Studio 用已同步的型号目录判断能否启用，命令行和 MCP 却用内置型号表。新型号不在表里，规则就自动停用，也没有提示。6 次自举通过的 9 个里程碑里，8 个由最后写代码的模型自己评审。做这类规则时：
  - 从 Studio、命令行、MCP、返修各发车一次，直接读数据库里冻结的状态。测试用的型号要比内置表新。
  - 条件不足而停用时，告诉用户没有生效、缺什么。上线后抽查真实运行记录，确认规则触发过。
  - 让规则生效和修改规则本身分开做。那次修复顺手改了「评审限流时谁来接手」，改了三版，每轮复查都找出新漏洞，最重的一种会让运行失败且重试无效，最后全部撤回。
