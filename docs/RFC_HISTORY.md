# 历次 RFC 索引

各期 RFC 的入口与一句话简介，按期号倒序。现行规范在 [.baton/00_RFC.md](../.baton/00_RFC.md)；施工过程见 [LOG-INDEX.md](../LOG-INDEX.md)。

| 期 | 文档 | 简介 | 浏览器走查 |
|---|---|---|---|
| Step 10 (助手第二批) | [RFC_STEP10_ASSISTANT2.md](RFC_STEP10_ASSISTANT2.md) | 只读人工接手交接单（`assistant_takeover.py`）、签收批注建议卡直写批注草稿、项目约定只读扫描与带入蓝图；2026-12-22 合入 `main`（`6dc804c9`） | — |
| Step 9.5 (Markdown) | [RFC_STEP9_5_MARKDOWN.md](RFC_STEP9_5_MARKDOWN.md) | 自研 Markdown 解析器换成 `marked`，保留自己的 React 渲染、公式、提示块与安全链接过滤，生产代码净减 819 行；2026-12-22 合入 `main`（`28673365`） | — |
| Step 9 (UI-P4) | [RFC_STEP9_UI_P4.md](RFC_STEP9_UI_P4.md) | 签收页改为「结论 → 证据 → 变更」三段，未保存的批注可恢复，修手机端切换运行后错收旧 Diff，`report.py` 支持预加载并移除运行时补丁；2026-12-22 合入 `main`（`9fe4099f`） | — |
| Step 8 (UI-P3) | [RFC_STEP8_UI_P3.md](RFC_STEP8_UI_P3.md) | 施工页与共用画布：连线动画遵从减少动态效果并限制数量、`InspectorPanel` 统一右侧面板、底栏主行动与未读跟随，并入 Phase 36 的 4a/4b 两项收口；2026-12-22 合入 `main`（`97e138ee`） | — |
| Step 7 (UI-P1b) | [RFC_STEP7_UI_P1B.md](RFC_STEP7_UI_P1B.md) | 44px 单行顶栏与「更多」菜单、命令面板去掉与设置重复的 6 个开关、设置中心分组；2026-12-21 合入 `main`（`a5f423cc`） | — |
| Step 6 (Phase 36) | [RFC_STEP6_PHASE36.md](RFC_STEP6_PHASE36.md) | 评审职责分离 `review_separation`（`relaxed` / `default` / `strict`）：发车预检、改派拦截、引擎按写入来源过滤评审模型、单次豁免与战报标注；双模型终审 B1–B9 闭环，2026-12-21 合入 `main`（`196deb55`） | — |
| Step 5 (Phase 35) | [RFC_STEP5_PHASE35.md](RFC_STEP5_PHASE35.md) | 多渠道备用、费用锁（`dispatch_policy.py` + `subscription_only` + 预留钩子④ `candidate_predicate`）、三域隔离 `lib/providerQuota.ts`、`ProjectPricing` `Sheet` 与 `<ModelPicker />` 排序建议；双异族终审 B1–B5 闭环，2026-12-21 合入 `main`（`692453e3`） | — |
| Step 4 (UI-P2) | [RFC_STEP4_UI_P2.md](RFC_STEP4_UI_P2.md) | 蓝图发车面外壳定型：`Sheet` / `ActionDock` / `launchReadiness` 单一真相源、确认弹窗与策略预留位③、非模态内联 `SceneModeOffer` 及 Phase 35b 4 项收口；双异族终审 B1–B5 闭环，2026-12-21 合入 `main`（`b6c30572`） | — |
| P35a (CLI 配额) | [RFC_PHASE35A_CLI_QUOTA.md](RFC_PHASE35A_CLI_QUOTA.md) | 全 CLI 三档通用额度面板（`agy_quota.py` 官方直查 + 多窗口采集 + `UsageLedger` 本地台账兜底）与极简 `QuotaPopover` 新鲜度状态机；2026-12-21 合入 `main`（`4040c125`） | — |
| Step 2 (UI-P0 + UI-P1a) | [RFC_STEP2_UI_P0_P1A.md](RFC_STEP2_UI_P0_P1A.md) | 浮层与基础组件统一（`Popover` / `Menu` / `IconButton` / `Tooltip` / `Segmented`、统一 `Escape` 栈）与设置深链直达；M1、M2 自举通过，M3 由宿主收口，2026-12-21 合入 `main` | — |
| P34c | [RFC_STUDIO_WORKBENCH_P34C.md](RFC_STUDIO_WORKBENCH_P34C.md) | 无 handler 锁内助手、移除 6 处 `local_desktop=True` 默认值、受控 `resolve_decision` 卡（排除 `/finalize`）与受控 `execute_recovery` 卡（复用 `plan_id`）；2026-12-20 合入 `main`（`cc76f495`，净增 `+612`） | — |
| P34b | [RFC_STUDIO_WORKBENCH_P34B.md](RFC_STUDIO_WORKBENCH_P34B.md) | 共享只读查询层 `run_queries.py`（`assistant_tools_run.py` 瘦身至 1,750 行、`web_server.py` 净减 14 行）、四态分诊（含死锁归入 `waiting_recovery`）、只读 `get_run_facts`（剥离 `plan_id`）、拔除 `App.tsx` DOM 爬虫改为受控 `onSelectedTaskChange(runId, taskId)`、运行级对话跨任务/跨 `tool_tier` 连续、聊天日志 `run_id` 兼容旧日志、3 套中英文对称只读配方及非默认预设「先给结论」；2026-12-20 合入 `main`（`2327a242`，净增 `+875`） | — |
| P34a | [RFC_STUDIO_WORKBENCH_P34A.md](RFC_STUDIO_WORKBENCH_P34A.md) | 失败通知外部投递后置、零依赖安静时段（含 Windows `winreg` `TZI` 回退）、`#03` 手机签收目标透明、`#05` 通用决策定位协议、只读 `/api/inbox-briefing` 消除 5 秒双轮询、晨报并入 `DecisionInbox`（净减旧弹窗三件套）与 `#09` 暂停态在途审核；2026-12-20 合入 `main`（`6ad89fd8`，净增 `+452`） | — |
| 前置修补 | [RFC_PRE_P34_SECURITY_GLOSSARY.md](RFC_PRE_P34_SECURITY_GLOSSARY.md) | SAFE-002 恢复写入限本机桌面、UI-003 晨报游标核验工作区身份、229 条术语库正文按需懒加载（首屏同步 JS gzip9 `682,639` → `565,201` 字节）；2026-12-20 合入 `main`（`4aaf3f5f`） | — |
| 独立交付 | [RFC_STUDIO_UNIFIED_RECOVERY.md](RFC_STUDIO_UNIFIED_RECOVERY.md) | 统一修复窗口「修复并继续」（AC01–AC10）：单一恢复入口、可信回执判定、服务端计划与一次受理、里程碑隔离修复及 050aff 回放、返工收敛与无损分片审核；2026-12-20 与全项目 WSL2 加速及审核重试修复联合合入 `main`（`62e280e9`） | ✓（隔离与 7860 实测） |
| P33 | [RFC_STUDIO_WORKBENCH_P33.md](RFC_STUDIO_WORKBENCH_P33.md) | 无人值守模式与速赢批删减，五个里程碑已签收。[终审及回放](design/P33_FINAL_REVIEW_20261219.md)，2026-12-19 合入本地 `main` | 隔离验证 |
| P32 | [RFC_STUDIO_WORKBENCH_P32.md](RFC_STUDIO_WORKBENCH_P32.md) | 自动升级与专精修复：问题清单、审核纠错、受权升档、修复范围、强制复审、恢复与 Studio 证据，七个里程碑，合入前收口拆分超长模块。2026-12-19 合入本地 main | — |
| P31 | [RFC_STUDIO_WORKBENCH_P31.md](RFC_STUDIO_WORKBENCH_P31.md) | 默认模型随产品线解析、首次确认阵容、新型号提醒与刷新协调。2026-12-15 合入 `6185cf0` | ✓（隔离走查） |
| P30 | [RFC_STUDIO_WORKBENCH_P30.md](RFC_STUDIO_WORKBENCH_P30.md) | 新手上路：新增提供方 `dsh_deepseek` 与补丁、命令行必需密钥按需注入、DSH 凭据 `refs` 读取与三处同口径就绪判断、前置条件（Node.js / Python）下载链接与一键安装、引导第一步行内编辑密钥与安装后重扫；`b52527d` 合入本地 `main` | ✓（隔离 17861 走查） |
| P29.1 | [RFC_STUDIO_WORKBENCH_P29_1.md](RFC_STUDIO_WORKBENCH_P29_1.md) | 桌面会话：远程访问开启后，桌面身份只认桌面会话；打开开关的浏览器直接获得，`baton ui` 与新增的 `baton open` 用一次性口令打开窗口；远程访问关闭时一切不变。用 VibeBaton 自举运行施工，2026-12-13 合入本地 `main` | — |
| P28 | [RFC_STUDIO_WORKBENCH_P28.md](RFC_STUDIO_WORKBENCH_P28.md) | 配额可见性与撞限额停到重置时间：新增纯标准库 [quota_parser.py](../src/vibebaton/quota_parser.py)（区分 `window_cooldown` 与 `billing_exhausted`、严禁猜测无时区墙钟）、修复 DSH 流式误判与 HTTP 限流头透传、扩展 `provider_quotas` 三列（`reset_at`/`quota_kind`/`rate_limit_summary`）、`policies.max_quota_sleep_sec` 无备用精准休眠唤醒与单点改派唤醒、以及 Studio 顶栏胶囊与施工抽屉配额倒计时；合入 `0bc8fdf` | ✓（本机 7878 走查） |
| P27 | [RFC_STUDIO_WORKBENCH_P27.md](RFC_STUDIO_WORKBENCH_P27.md) | 任务工作树通用预置与外部真实项目试点：`[worktree]`（`shared_dirs` / `copy_files`）通用挂载解绑、Git 元数据追踪与未改动副本零污染、`PYTHONPATH` 源码优先级与可编辑 `.venv` 告警、`GET/PUT /api/workspace/worktree-presets`、Windows `cmd.exe` 前导正斜杠门禁路径修复；`AI_BOT-Pilot` 零人工介入一次通过验收，见 [PILOT_AI_BOT.md](PILOT_AI_BOT.md) | ✓（`AI_BOT-Pilot` 7877 走查） |
| P26 | [RFC_STUDIO_WORKBENCH_P26.md](RFC_STUDIO_WORKBENCH_P26.md) | 运行中模型调用的实时输出与阻塞计数：`cli_runner.run_provider_cli` 旁路写 stdout 至 `<run_dir>/live/<artifact_key>.log`（限 16 MiB）、`live_output.py` 整理 Claude/Codex/AGY 输出并按偏移增量读取、`GET /api/runs/{id}/live-output`、`LiveCallOutput` 抽屉与底坞「终端」页签实时跟随、`blocking.py` 确定性计算收件箱与决策卡阻塞计数；本机补齐真实样例与 AGY/滚动修复后合入 `08ed7a3` | ✓（本机 7876 走查） |
| P23 | [RFC_STUDIO_WORKBENCH_P23.md](RFC_STUDIO_WORKBENCH_P23.md) | 失败面板人工接手交还与换模型重试：运行在规划后失败时自动检出里程碑接手目录（`takeover-<里程碑>`），人工修改并提交后在失败面板点「交还并继续」，从剩余待办、机械门禁与里程碑评审恢复并跑完后续里程碑；接手目录有未提交改动时交还与重试都返回 `409 WORKTREE_DIRTY`；`POST /api/runs/{id}/retry` 新增单次生效的 `retry_model`。自举运行在 M1、M2 上各熔断后由人工接手完成 | — |
| P24 | [RFC_STUDIO_WORKBENCH_P24.md](RFC_STUDIO_WORKBENCH_P24.md) | 签收页代码变更审阅与逐行批注：新增只读接口 `GET /api/runs/{id}/diff`，按文件返回本轮运行的差异，按确定性规则（评审点名、经历过返修、核心任务、其余代码与测试、文档）分五级排序并标出原因，带体量上限与按文件加载；签收页可按优先级或按里程碑与任务查看，点行号给单行或多行写批注，草稿存在浏览器本地；要求修改时批注原样进入修订运行的修订说明。第一期由宿主会话直接施工，不自举。 |
| P25 | [RFC_STUDIO_WORKBENCH_P25.md](RFC_STUDIO_WORKBENCH_P25.md) | 未运行节点单点改模型与规划后暂停：任务开跑前可单独指定执行模型和逐任务评审模型，里程碑结束前可单独指定评审模型和修复模型，存为只追加的 `node_model_updated` 事件，引擎启动节点时读取；`GET`、`PUT /api/runs/{id}/node-models`；发车选项 `pause_after_plan` 让规划完成后先停在 `plan_signoff` 决策上，调好节点、确认后才开跑；画布抽屉里的模型编辑器与「自选模型」小标。 |
| P29 | [RFC_STUDIO_WORKBENCH_P29.md](RFC_STUDIO_WORKBENCH_P29.md) | 外网访问认证与手机端最小闭环：纯标准库的二维码与配对码、远端会话 Cookie、传输检查、桌面专属与远端终审限制，桌面端的配对设置与手机登录页，窄屏单列四卡片工作台。文末记了合入后的核对：助手接口绕过桌面专属限制的缺口已修；「开启远程访问后凭本机凭证认桌面」另立为 Phase 29.1。 |
| P22 | [RFC_STUDIO_WORKBENCH_P22.md](RFC_STUDIO_WORKBENCH_P22.md) | 任务分工（原称场景模式，`Task routing`）：按任务领域（后端、前端、文案）× 级别（核心、批量）分配执行与逐任务审核模型（执行列在前、审核列在后，默认表优先、缺位按 Arena 榜补位）；可用模型达到 2 家 4 型号且未表态时提醒一次；中大型项目核心任务加一次不终结任务的逐任务审核；分工模型不可用、冷却或报错时不等冷却立即切备用并落回阵容；新增 `src/vibebaton/scene_mode.py`、`GET/PUT /api/scene-mode` 及事件 `scene_domains_resolved`、`scene_fallback`、`task_scene_review_unresolved`。M1 自举通过，M2 三连退回后在独立分支完成 M2–M4 并经独立盲审与全量门禁合入（`a63357d`、`7114d8b`） | — |
| P21 | [RFC_STUDIO_WORKBENCH_P21.md](RFC_STUDIO_WORKBENCH_P21.md) | 终审在后台跑，看得见进度（依据是 P20 终审：同步请求在服务端跑了约 45 分钟，期间持有全局锁，签收页没有进度，刷新就丢）：`finalize` 的 approve 可带 `background: true`，lineage 运行返回 202 后在 Studio 服务进程的后台线程里集成并跑门禁；终审门禁写 `gate_started`（scope `final`）与实时日志；新增 `GET /api/runs/{id}/approval` 与事件 `final_gate_started`、`final_gate_failed`；后台批准期间的 pause、停止重规划、stash 还原、切换工作区返回 `RUN_BUSY`；签收页显示进度、刷新后恢复，并映射 `GATE_EXECUTION_FAILED`。不带新字段时同步路径不变。自举运行 M1 三次被评审驳回，M1 手工收尾、M2 手写后合入（ded0758） | — |
| P20 | [RFC_STUDIO_WORKBENCH_P20.md](RFC_STUDIO_WORKBENCH_P20.md) | 里程碑级失败可诊断：诊断事实补评审结论、修复轮与修复输出尾部，信号 `milestone_review_rejected`、`remediation_stalled`，重试 note 进入修复轮，运行摘要写明原因 | — |
| P19 | [RFC_STUDIO_WORKBENCH_P19.md](RFC_STUDIO_WORKBENCH_P19.md) | 新项目首跑可靠性：默认提交身份、运行时排除、提交失败存补丁与诊断证据、默认阵容说明；来源见 [外部试点](PILOT_WORKSCHEDULE.md) | — |
| P18 | [RFC_STUDIO_WORKBENCH_P18.md](RFC_STUDIO_WORKBENCH_P18.md) | 人工介入次数：口径函数 `count_human_interventions`，夹具回算 P14–P17 为 8、4、4、1 | — |
| P17 | [RFC_STUDIO_WORKBENCH_P17.md](RFC_STUDIO_WORKBENCH_P17.md) | 无人值守运行的可靠性：发车起点、登录就绪、门禁命令没能启动；立项依据见 [下一步分析](NEXT_STEPS_ANALYSIS.md) | — |
| P16 | [RFC_STUDIO_WORKBENCH_P16.md](RFC_STUDIO_WORKBENCH_P16.md) | 全站位置注册表与助手跳转 | [p16_walkthrough.mjs](../tests/browser/p16_walkthrough.mjs) |
| P15 | [RFC_STUDIO_WORKBENCH_P15.md](RFC_STUDIO_WORKBENCH_P15.md) | 助手记忆、聊天日志与人设；[M4 门禁与人工实测记录](../LOG.md#20261207-140451-p15-m4-remediation) | [p15_walkthrough.mjs](../tests/browser/p15_walkthrough.mjs) |
| P14 | [RFC_STUDIO_WORKBENCH_P14.md](RFC_STUDIO_WORKBENCH_P14.md) | 助手 I-b | — |
| P13 | [RFC_STUDIO_WORKBENCH_P13.md](RFC_STUDIO_WORKBENCH_P13.md) | 助手 I-a | — |
| P12 | [RFC_STUDIO_WORKBENCH_P12.md](RFC_STUDIO_WORKBENCH_P12.md) | 运行失败后的模型诊断与受控处置；直接在分支实现，未经自举运行 | — |
| P11 | [RFC_STUDIO_WORKBENCH_P11.md](RFC_STUDIO_WORKBENCH_P11.md) | — | — |
| P10 | [RFC_STUDIO_WORKBENCH_P10.md](RFC_STUDIO_WORKBENCH_P10.md) | 审批策略：项目默认、单次发车覆盖、运行中放行及挂账回执入口，见 [README 审批策略](../README.md#approval-policy)；第 15 条的端到端走查用浏览器驱动 | [p10_walkthrough.mjs](../tests/browser/p10_walkthrough.mjs) |
| P9 | [RFC_STUDIO_WORKBENCH_P9.md](RFC_STUDIO_WORKBENCH_P9.md) | — | — |
| P8 | [RFC_STUDIO_WORKBENCH_P8.md](RFC_STUDIO_WORKBENCH_P8.md) | — | — |
| P7 | [RFC_STUDIO_WORKBENCH_P7.md](RFC_STUDIO_WORKBENCH_P7.md) | — | — |
| P6 | [RFC_STUDIO_WORKBENCH_P6.md](RFC_STUDIO_WORKBENCH_P6.md) | — | — |
| P5 | [RFC_STUDIO_WORKBENCH_P5.md](RFC_STUDIO_WORKBENCH_P5.md) | — | — |
| P4 | [RFC_STUDIO_WORKBENCH_P4.md](RFC_STUDIO_WORKBENCH_P4.md) | — | — |
| P3 | [RFC_STUDIO_WORKBENCH_P3.md](RFC_STUDIO_WORKBENCH_P3.md) | — | — |
| P2 | [RFC_STUDIO_WORKBENCH_P2.md](RFC_STUDIO_WORKBENCH_P2.md) | — | — |
| P1 | [RFC_STUDIO_WORKBENCH_P1.md](RFC_STUDIO_WORKBENCH_P1.md) | — | — |
| Guided 2.0 | [guided2/RFC_GUIDED_MODE_2.md](guided2/RFC_GUIDED_MODE_2.md) | — | — |
| 阶段 3 | [RFC_STAGE3_DRAFT.md](RFC_STAGE3_DRAFT.md) | — | — |

Step 3（Phase 35a、35b：渠道上下文窗口隔离、供应商卡片页、统一 `ModelPicker`）、Step 6.5（自举引擎可靠性）、Step 12（收口核验）以及之后的界面审查、设置重做与缺陷修复没有单独的 RFC，见[三方会审决议](design/TRI_REVIEW_DECISIONS_20261218.md)第五、七节和 [LOG-INDEX.md](../LOG-INDEX.md)。

简介栏写「—」的，是原 AGENTS.md 里没有附简介的各期；需要时看对应 RFC 的开头。
