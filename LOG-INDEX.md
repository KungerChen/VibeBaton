ID | 日期 | 行为 | LOG.md 起始行 | commit hash
--- | --- | --- | --- | ---
L0001 | 2026-11-25 | 模型目录：按退役日期下架、同步降噪、每日后台同步、Claude 真实 ID | 5 | 8746ba9
L0002 | 2026-11-25 | 旧 Claude 模型 ID 覆盖值自动迁移 | 32 | 839f0e7
L0003 | 2026-11-25 | 模型目录：订阅 CLI 列表为准、恢复 DSH 下拉、数据清理、推荐落在可用模型 | 51 | 6548e80
L0004 | 2026-11-25 | 头脑风暴：11 个结构化场景、项目摘要、平实提示词、使用 L0 模型 | 79 | b0a04a2
L0005 | 2026-11-25 | 图标按尺寸从 SVG 渲染；任务栏发糊实测为 Chromium 放大 16dip favicon，声明与一次性 WM_SETICON 均无效 | 104 | 341f9cb
L0006 | 2026-11-26 | 引导模式蓝图：一句话起步、一次一问、清单逐项点亮、失败可见可重试 | 127 | c763ca5
L0007 | 2026-11-26 | 离线蓝图：无检查命令时追问命令而非说可以开工；给谁用写进 RFC | 154 | 856d611
L0008 | 2026-11-26 | 无 Git 身份时初始化仓库补仓库级身份与首个提交；无提交仓库拒绝开工 | 174 | 61b6880

## 后续记录

ID | 日期 | 摘要 | 日志路径与锚点 | 状态
--- | --- | --- | --- | ---
20261126-080223-m1-favicon-gate | 2026-11-26 | M1 全量门禁：修正过时的 ICO 断言并验证实际资源 | [LOG.md](LOG.md#20261126-080223-m1-favicon-gate) | 用户已验收（2026-11-27）
20261126-082838-m2-session-contract | 2026-11-26 | M2-T1 会话存储、推荐接口及契约 | [LOG.md](LOG.md#20261126-082838-m2-session-contract) | 用户已验收（2026-11-27）
20261126-115602-m2-guided-integration | 2026-11-26 | M2-T4 会话 API、推荐与启动前检查 | [LOG.md](LOG.md#20261126-115602-m2-guided-integration) | 用户已验收（2026-11-27）
20261126-122618-m2-brainstorm-lock | 2026-11-26 | M2 会话锁并发修复与回归 | [LOG.md](LOG.md#20261126-122618-m2-brainstorm-lock) | 用户已验收（2026-11-27）
20261126-123140-m2-gates | 2026-11-26 | M2 前三项门禁、panel 夹具和历史记录迁移 | [LOG.md](LOG.md#20261126-123140-m2-gates) | 用户已验收（2026-11-27）
20261126-123645-m2-scan-stale-response | 2026-11-26 | 扫描期间草稿更新和重置的过时响应保护 | [LOG.md](LOG.md#20261126-123645-m2-scan-stale-response) | 用户已验收（2026-11-27）
20261126-124814-m2-remediation-verification | 2026-11-26 | M2 最终四项门禁、跳过项与验收边界 | [LOG.md](LOG.md#20261126-124814-m2-remediation-verification) | 用户已验收（2026-11-27）
20261126-183037-m3-t6-guided-loop | 2026-11-26 | M3 Guided 四阶段闭环与会话恢复 | [LOG.md](LOG.md#20261126-183037-m3-t6-guided-loop) | 用户已验收（2026-11-27）
20261126-211349-workflow-recommendation | 2026-11-26 | 推荐工作流按规模分档、保留定制团队、panel 全员就绪才推荐；推荐卡片重排 | [LOG.md](LOG.md#20261126-211349-workflow-recommendation) | 已自测待用户验收
20261126-221815-provider-names-launch-card | 2026-11-26 | 工具显示名统一；推荐卡片移到对话区下方横向展开 | [LOG.md](LOG.md#20261126-221815-provider-names-launch-card) | 已自测待用户验收
20261126-233025-studio-master-plan | 2026-11-26 | Studio 总体执行方案书（三幕工作台 + Lab）与三项已拍板决策，仅文档 | [LOG.md](LOG.md#20261126-233025-studio-master-plan) | 文档已写，待用户审阅
20261127-0940-small-project-lean-plan | 2026-11-27 | 小项目规划精简：规模传到规划指令、去掉逐任务审校 | [LOG.md](LOG.md#20261127-0940-small-project-lean-plan) | 已自测待用户验收
20261127-1300-effort-source-of-truth | 2026-11-27 | 思考强度来自工具/声明/feed 数据，所有出口统一校验；小项目团队两种型号 | [LOG.md](LOG.md#20261127-1300-effort-source-of-truth) | 已自测待用户验收
20261127-m3-accepted | 2026-11-27 | 用户确认 M3 验收通过；立项前核实假设 1、5、7 | [LOG.md](LOG.md#20261127-m3-accepted) | M3 已验收
20261127-rfc-studio-workbench-p1 | 2026-11-27 | 新 RFC 立项：Studio Workbench Phase 1 + 小任务精简流程；Guided 2.0 RFC 归档 | [LOG.md](LOG.md#20261127-rfc-studio-workbench-p1) | RFC 已立项，未施工
20261127-rfc-roadmap-section | 2026-11-27 | 现行 RFC 末尾加后续各期路线图（仅信息，不进本期范围） | [LOG.md](LOG.md#20261127-rfc-roadmap-section) | 已写入
20261127-p1-m1-lean-flow | 2026-11-27 | Phase 1 里程碑 1：小任务精简流程（跳过规划、一做一审）、单次运行开关、推荐里的流程字段；真实规划模型未把路线图拆进计划 | [LOG.md](LOG.md#20261127-p1-m1-lean-flow) | 用户已验收（2026-11-29）
20261127-p1-m2-one-launch-path | 2026-11-27 | Phase 1 里程碑 2：蓝图"粘贴 RFC"快车道、发车卡内确认（团队、模式、流程、项目预算）、精简流程开关；删除 StartRunModal，三处入口统一进工作台；浏览器走通旅程 2（超时重试只得到一个运行） | [LOG.md](LOG.md#20261127-p1-m2-one-launch-path) | 用户已验收（2026-11-29）
20261127-p1-m3-three-act-shell | 2026-11-27 | Phase 1 里程碑 3：默认进工作台、阶段轨只编号蓝图/施工/验收、setup 降为就绪胶囊（缺什么才展开向导，只拦发车不改阶段）；验收页合并结果与验证结果分开、空门禁显示"无门禁记录"；费用显示"未上报"并给出覆盖率 | [LOG.md](LOG.md#20261127-p1-m3-three-act-shell) | 用户已验收（2026-11-29）
20261127-windows-posix-gate-fix | 2026-11-27 | Windows 下 POSIX 门禁命令改由 Git Bash 执行、修复 GBK 输出解码乱码，并约束头脑风暴/规划提示词只生成跨平台验证命令 | [LOG.md](LOG.md#20261127-windows-posix-gate-fix) | 用户已验收（2026-11-29）
20261127-p1-wrapup | 2026-11-27 | Phase 1 收尾：八条验收标准逐条证据；最终外壳上重走旅程 2（零点击到蓝图、超时重试只得到一个运行）；README 与教程按现状更新；假设 7 成立 | [LOG.md](LOG.md#20261127-p1-wrapup) | Phase 1 用户已验收（2026-11-29）
20261127-p2-prep-artifact-key | 2026-11-27 | Phase 2 准备：`role_invoked` 事件补 `artifact_key`（纯增量）；方案书假设 1 补上后成立（三处边界），假设 2 在遥测里不成立、可由事件推出，只影响 Phase 3 | [LOG.md](LOG.md#20261127-p2-prep-artifact-key) | 用户已验收（2026-11-29）
20261127-rfc-studio-workbench-p2 | 2026-11-27 | 新 RFC 立项：Studio Workbench Phase 2（运行存储、只读接力图、情境抽屉与底坞、LiveRunPanel 字段迁移、交接卡、证据矩阵三态）；Phase 1 RFC 归档；与方案书的差异：门禁回执事件、三个只读接口、字面引用规则 | [LOG.md](LOG.md#20261127-rfc-studio-workbench-p2) | RFC 已验收
20261127-p2-m1-run-store | 2026-11-27 | Phase 2 里程碑 1：运行存储（一条事件流、显式跟随最新运行、运行控制）；四处门禁留 `gate_receipt` 回执；证据模块与三个只读接口（交接、交接物、证据表三态）；浏览器确认工作台与专业界面同一运行、只开一条流 | [LOG.md](LOG.md#20261127-p2-m1-run-store) | 用户已验收（2026-11-29）
20261127-p2-m2-relay-drawer | 2026-11-27 | Phase 2 里程碑 2：施工阶段的只读接力图（有记录的交接实线、仅按计划的虚线）、情境抽屉（决策 > 选中 > 总览，技术细节按面板类型记忆）、交接卡（逐项记录值或"未知"）；浏览器实测含失败与通过的门禁回执 | [LOG.md](LOG.md#20261127-p2-m2-relay-drawer) | 用户已验收（2026-11-29）
20261128-p2-m3-dock-migration | 2026-11-28 | Phase 2 里程碑 3：底坞（时间线写明最近 200 条、终端、门禁）；`LiveRunPanel` 字段迁入运行总览、任务面板和底坞并有清单测试；运行级决策进抽屉、按钮写明运行短 ID；查看旧运行不被别的运行带走、可回到当前运行 | [LOG.md](LOG.md#20261128-p2-m3-dock-migration) | 用户已验收（2026-11-29）
20261128-p2-m4-evidence-matrix | 2026-11-28 | Phase 2 里程碑 4 与收尾：验收页证据矩阵（三态，只有退出码为 0 的门禁回执算通过，另列运行级回执）；旅程 1 与旅程 4 的对象绑定部分在浏览器走通；十条验收标准逐条证据；README 与教程按现状更新 | [LOG.md](LOG.md#20261128-p2-m4-evidence-matrix) | Phase 2 用户已验收（2026-11-29）
20261128-engine-decision-pause-stop | 2026-11-28 | 修复三处引擎问题：批准等待中的任务后它会重跑而不是再次等待；继续和批准先等前一个执行者退出（最多 10 秒）；暂停后执行者离开时任务回到待执行，已暂停的运行可以停止。仅在分支上提交 | [LOG.md](LOG.md#20261128-engine-decision-pause-stop) | 已自测，未合并未推送，待用户验收
20261128-engine-fix-delivery | 2026-11-28 | 交付引擎修复：用户同意后把 `fix/engine-decision-pause-stop` 快进合并到 `main`，`dev` 同步，推送；没有新的代码改动 | [LOG.md](LOG.md#20261128-engine-fix-delivery) | 已合并并推送，待用户验收
20261128-cli-mcp-executor-exit-wait | 2026-11-28 | CLI 的 `baton resolve` 与 MCP 的 `baton_resolve`、`baton_control` 在批准和继续前先等前一个执行者退出（最多 10 秒），等不到就拒绝。仅在分支上提交 | [LOG.md](LOG.md#20261128-cli-mcp-executor-exit-wait) | 已自测，未合并未推送，待用户验收
20261128-cli-mcp-fix-delivery | 2026-11-28 | 交付 CLI 与 MCP 入口的修复：用户同意后把 `fix/cli-mcp-executor-exit-wait` 快进合并到 `main`，`dev` 同步，推送；没有新的代码改动 | [LOG.md](LOG.md#20261128-cli-mcp-fix-delivery) | 已合并并推送，待用户验收
20261128-lean-team-and-blueprint-width | 2026-11-28 | 精简流程时推荐表、调整团队和发车确认只列实际调用的两个角色（里程碑审校、核心执行）；蓝图面板最大宽度 56rem 改为 90rem。仅在分支上提交 | [LOG.md](LOG.md#20261128-lean-team-and-blueprint-width) | 已自测，未合并未推送，待用户验收
20261128-setup-panel-width-on-blueprint | 2026-11-28 | 在蓝图页点开就绪胶囊时，设置面板与加宽后的蓝图同宽。仅在分支上提交 | [LOG.md](LOG.md#20261128-setup-panel-width-on-blueprint) | 已自测，未合并未推送，待用户验收
20261128-panel-specialists-and-document-height | 2026-11-28 | 勾选专家小组后列出每位专家的视角、工具和型号（推荐结果新增 `panelists`）；打开技术文档后右栏延伸到与左栏底部对齐。仅在分支上提交 | [LOG.md](LOG.md#20261128-panel-specialists-and-document-height) | 已自测，未合并未推送，待用户验收
20261128-blueprint-ui-fixes-delivery | 2026-11-28 | 交付三组蓝图页改动（精简团队显示与加宽、设置面板同宽、专家列表与技术文档对齐）：用户同意后把 `fix/lean-team-and-blueprint-width` 快进合并到 `main`，`dev` 同步，推送；没有新的代码改动 | [LOG.md](LOG.md#20261128-blueprint-ui-fixes-delivery) | 已合并并推送，待用户验收
20261128-panelists-for-saved-blueprints | 2026-11-28 | 改动前保存的蓝图缺专家名单时补取一次，只补名单、不动原推荐，勾选专家小组后能列出专家。仅在分支上提交 | [LOG.md](LOG.md#20261128-panelists-for-saved-blueprints) | 已自测，未合并未推送，待用户验收
20261128-panel-auto-team | 2026-11-28 | 专家小组按就绪的供应方自动组队：每天抓 Arena 榜单按三个角度选型号，家族不重复，强度取中等或其上最近一档；不同型号不足两个时禁用；发车记录名单、引擎照记录运行。命令行模式未改。仅在分支上提交 | [LOG.md](LOG.md#20261128-panel-auto-team) | 已自测，未合并未推送，待用户验收
20261128-panel-factuality-board | 2026-11-28 | 专家小组"来源与安全"角度改按 Arena 文字事实性总榜排名；抓取对偶发 503 重试，单个榜失败时保留其余并在下次补齐。仅在分支上提交 | [LOG.md](LOG.md#20261128-panel-factuality-board) | 已自测，未合并未推送，待用户验收
20261128-panel-auto-team-delivery | 2026-11-28 | 交付专家小组三组改动（旧蓝图补取专家名单、按就绪供应方和 Arena 榜单自动组队、来源与安全改用事实性榜）：用户同意后把 `feat/panel-auto-team` 快进合并到 `main`，`dev` 同步，推送；没有新的代码改动 | [LOG.md](LOG.md#20261128-panel-auto-team-delivery) | 已合并并推送，待用户验收

20261128-node-cost-and-signoff-summary | 2026-11-28 | 规划节点在精简流程标明已跳过并补齐非任务节点成本显示；最终验收「最终交付成果」过滤机械合并日志并展示真实执行/评审摘要（兼容旧运行）。仅在分支上提交 | [LOG.md](LOG.md#20261128-node-cost-and-signoff-summary) | 已自测，未合并未推送，待用户验收
20261128-panel-auto-team-delivery-correction | 2026-11-28 | 更正专家小组交付记录：实际是不切换分支只移指针后推送，Python 全量在仓库外的干净检出里重跑；补做 `main` 上的前端全量、构建和 `.bootstrap-runner` 更新。没有代码改动 | [LOG.md](LOG.md#20261128-panel-auto-team-delivery-correction) | 已补做并验证，本条未合并未推送
20261128-node-cost-signoff-delivery | 2026-11-28 | 用户同意后把 `fix/node-cost-and-signoff-summary`（节点成本与签收摘要、专家小组交付记录更正）快进合并到本地 `main`，`dev` 同步，重建前端并更新运行副本；没有新的代码改动 | [LOG.md](LOG.md#20261128-node-cost-signoff-delivery) | 已本地合并，未推送，待用户验收
20261128-panel-custom-team | 2026-11-28 | 专家小组可由用户为本次运行自选：三个固定角度各自改工具、模型和思考强度，三位全是同一个模型时不能开始；服务端重新校验并把名单记进运行记录，修订轮沿用。仅在分支 `feat/panel-custom-team` 上提交 | [LOG.md](LOG.md#20261128-panel-custom-team) | 已自测，未合并未推送，待用户验收
20261128-panel-custom-team-delivery | 2026-11-28 | 用户同意后把 `feat/panel-custom-team`（自选专家小组）快进合并到本地 `main`，`dev` 同步，更新运行副本；没有新的代码改动 | [LOG.md](LOG.md#20261128-panel-custom-team-delivery) | 已本地合并，未推送，待用户验收
20261128-node-cost-and-custom-team-push | 2026-11-28 | 用户同意后把本地 `main`、`dev`（节点成本与签收摘要、自选专家小组）和两个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261128-node-cost-and-custom-team-push) | 已推送，待用户验收

20261129-p1-p2-accepted-and-docs-sync | 2026-11-29 | 用户确认 Phase 1 与 Phase 2 验收通过并拍板 Phase 3 前置决策（证据矩阵「模型提议 + 人确认」、命令行自动组队开关默认开、核实假设 3 与 4）；专家中文名改为「事实与严谨性」，同步更新 README、教程与方案书标准 3。仅在分支上提交 | [LOG.md](LOG.md#20261129-p1-p2-accepted-and-docs-sync) | 已自测，未合并未推送

20261129-p1-p2-accepted-delivery | 2026-11-29 | 交付 Phase 1/2 验收落账、文档同步、专家中文名更新与定稿 SPEC（证据矩阵绑定与自动组队开关）：快进合并到 `main`，同步 `dev` 并推送 | [LOG.md](LOG.md#20261129-p1-p2-accepted-delivery) | 已合并并推送

20261129-panel-auto-team-switch | 2026-11-29 | 实现专家小组自动组队开关（`[panel].auto_team` 默认开、CLI `--auto-panel`/`--no-auto-panel`、Studio 开关与持久化）、手配后提醒保存配置及一键恢复上次手配专家 | [LOG.md](LOG.md#20261129-panel-auto-team-switch) | 已自测，未提交，待用户验收

20261129-rfc-studio-workbench-p3-draft | 2026-11-29 | 起草 Phase 3 RFC 草稿（已确认的验收条件绑定、哈希路由与 Lab 隔离、谱系时间机器、决策收件箱与接力泳道、最后删除旧壳；五个里程碑、十四条验收标准）；只写草稿，未换代 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p3-draft) | 草稿待用户审阅，未提交

20261129-rfc-studio-workbench-p3 | 2026-11-29 | 新 RFC 立项：Studio Workbench Phase 3（已确认的验收条件绑定、哈希路由与 Lab 隔离、谱系时间机器、决策收件箱与接力泳道、最后删除旧壳）；Phase 2 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p3) | RFC 已立项，未施工，未提交

20261129-rfc-p3-empty-gate-summary | 2026-11-29 | 现行 RFC（Phase 3）把空门禁的运行总结收进里程碑 1（新增验收标准 14，共 15 条）；不拆期；工期粗估 3 到 4 天；提交换代文档 | [LOG.md](LOG.md#20261129-rfc-p3-empty-gate-summary) | 已提交在分支，未合并未推送
20261129-stage0-panel-switch-and-p3-rfc-merge | 2026-11-29 | 阶段 0：异构盲审修复专家自动组队开关遗留改动（三级回退、全链路目录归一化、就绪探测），连同 Phase 3 RFC 换代本地合入 `main`/`dev` 并同步运行副本 | [LOG.md](LOG.md#20261129-stage0-panel-switch-and-p3-rfc-merge) | 已本地合并，未推送，待用户终验
20261129-p3-m1-criterion-bindings | 2026-11-29 | Phase 3 里程碑 1：已确认的验收条件绑定（发车默认展开确认、模型提议待确认、已绑定未运行态、勾选返工预填、文件反查任务）与无门禁双语诚实运行总结 | [LOG.md](LOG.md#20261129-p3-m1-criterion-bindings) | 已本地合并，未推送，待用户终验
20261129-p3-m2-routes-and-lab | 2026-11-29 | Phase 3 里程碑 2：哈希路由（含 `#recipe=` 离线分享与后退/前进恢复）、工作流实验室只读隔离、项目默认配置弹窗与单向阵容发车桥 | [LOG.md](LOG.md#20261129-p3-m2-routes-and-lab) | 已本地合并，未推送，待用户终验
20261129-p3-m3-lineage-time-machine | 2026-11-29 | Phase 3 里程碑 3：谱系时间机器（目标映射与行内禁用原因、回退预览、双栏不可变蓝图快照对比及单一确认回退） | [LOG.md](LOG.md#20261129-p3-m3-lineage-time-machine) | 已本地合并，未推送，待用户终验
20261129-p3-m4-inbox-and-swimlanes | 2026-11-29 | Phase 3 里程碑 4：顶栏纯导航决策收件箱（`/api/inbox`）与底坞全事件模型接力泳道（`/api/runs/{id}/relay-timeline`） | [LOG.md](LOG.md#20261129-p3-m4-inbox-and-swimlanes) | 已本地合并，未推送，待用户终验
20261129-p3-m5-journeys-and-cleanup | 2026-11-29 | Phase 3 里程碑 5：四条端到端放行旅程与三类时间机器回退实测、撤除 `studioMode`/`liveViewActive`/`LiveRunPanel` 旧壳及双语文档同步 | [LOG.md](LOG.md#20261129-p3-m5-journeys-and-cleanup) | 已本地合并，未推送，待用户终验

20261129-rfc-studio-workbench-p4-draft | 2026-11-29 | 起草 Phase 4 RFC 草稿（字号与状态色令牌、统一设置中心、术语透视镜、键盘/触屏/窄屏走查；四个里程碑、十五条验收标准）；仓库里没有 Phase 4 记录，经用户确认起草 Phase 4；只写草稿，未换代 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p4-draft) | 草稿待用户审阅，未提交

20261129-rfc-studio-workbench-p4 | 2026-11-29 | 新 RFC 立项：Studio Workbench Phase 4（字号与状态色令牌、统一设置中心、术语透视镜、键盘/触屏/窄屏走查）；Phase 3 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p4) | RFC 已立项，未施工，未提交
20261129-stage0-p4-rfc-merge | 2026-11-29 | 阶段 0：提交 Phase 4 RFC 换代与 Phase 3 RFC 归档，本地快进合入 `main`/`dev` 作为 Phase 4 干净起点 | [LOG.md](LOG.md#20261129-stage0-p4-rfc-merge) | 已本地合并，未推送，待用户终验
20261129-p4-m1-tokens | 2026-11-29 | Phase 4 里程碑 1：五级字号与三级字重令牌、五种专有状态色与中性主按钮、每阶段单一主按钮及全仓源码/对比度守卫 | [LOG.md](LOG.md#20261129-p4-m1-tokens) | 已本地合并，未推送，待用户终验
20261129-p4-m2-settings-centre | 2026-11-29 | Phase 4 里程碑 2：五分区设置中心（`#/settings/<section>` 刷新保持）、诚实作用域徽章、单浮层互斥、只读环境变量状态与 `POST /api/notifications/test` | [LOG.md](LOG.md#20261129-p4-m2-settings-centre) | 已本地合并，未推送，待用户终验
20261129-p4-m3-term-lens | 2026-11-29 | Phase 4 里程碑 3：术语透视镜（`Alt+T` 开关、每屏 ≤8 处去重、`<Term>`/`<TermScope>` 禁区防呆、单委托翻转弹层与节点端口说明，移除 `GlossaryTerm`） | [LOG.md](LOG.md#20261129-p4-m3-term-lens) | 已本地合并，未推送，待用户终验
20261129-p4-m4-walkthroughs-and-docs | 2026-11-29 | Phase 4 里程碑 4 与收尾：纯键盘、触屏与 `375px` 窄屏双语浅深色走查、`<dialog>` 连续 Escape 修复及双语 README/教程同步（15 条验收标准全绿） | [LOG.md](LOG.md#20261129-p4-m4-walkthroughs-and-docs) | 已本地合并，未推送，待用户终验
20261129-p4-delivery-push | 2026-11-29 | 用户确认后将 Studio Workbench Phase 4 本地 `main`、`dev` 与五个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261129-p4-delivery-push) | 已推送，待用户验收
20261129-p4-acceptance | 2026-11-29 | 用户确认 Studio Workbench Phase 4 验收通过，一期（Phase 1–4）全部交付并验收 | [LOG.md](LOG.md#20261129-p4-acceptance) | 已验收，未提交
20261129-rfc-studio-workbench-p5-draft | 2026-11-29 | 起草 Phase 5 RFC 草稿（`Ctrl+K` 导航面板：导航、开关、术语查询，不接 AI，不改后端），含命令盘点；未换代 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p5-draft) | 草稿待用户确认，未提交
20261129-rfc-studio-workbench-p5 | 2026-11-29 | 新 RFC 立项：Studio Workbench Phase 5（`Ctrl+K` 导航面板：导航、开关、术语查询，不接 AI，不改后端）；Phase 4 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261129-rfc-studio-workbench-p5) | RFC 已立项，未施工，未提交
20261129-p5-m1-palette-shell | 2026-11-29 | Phase 5 里程碑 1：`Ctrl+K` 导航面板外壳、21 条静态导航与设备开关、顶栏按钮、确认框守卫及单浮层焦点协调 | [LOG.md](LOG.md#20261129-p5-m1-palette-shell) | 已本地合并，未推送，待用户终验
20261129-p5-m2-dynamic-groups | 2026-11-29 | Phase 5 里程碑 2：动态收件箱待办、最近运行（上限 8 条、离线隐藏、诚实状态文案）与双语别名术语查询（上限 8 条、直达术语表词条） | [LOG.md](LOG.md#20261129-p5-m2-dynamic-groups) | 已本地合并，未推送，待用户终验
20261129-p5-m3-walkthroughs-and-docs | 2026-11-29 | Phase 5 里程碑 3 与整期收尾：纯键盘零点击与 `375px` 触屏双语浅深色走查、跨阶段导航焦点锚定修复、双语文档同步与 14 条验收标准逐条证据 | [LOG.md](LOG.md#20261129-p5-m3-walkthroughs-and-docs) | 已本地合并，未推送，待用户终验
20261129-p5-delivery-push | 2026-11-29 | 用户确认后将 Studio Workbench Phase 5 本地 `main`、`dev` 与三个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261129-p5-delivery-push) | 已推送，待用户验收
20261130-rfc-studio-workbench-p6-draft | 2026-11-30 | 起草 Phase 6 RFC 草稿（隔夜晨报：服务端按阅读游标确定性汇总事件，不调模型）；核实方案书假设 6；未换代 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p6-draft) | 草稿待用户确认，未提交
20261130-rfc-studio-workbench-p6 | 2026-11-30 | 用户确认 Phase 5 验收通过；新 RFC 立项：Studio Workbench Phase 6（隔夜晨报）；Phase 5 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p6) | RFC 已立项，未施工，未提交
20261130-p6-m1-server-briefing | 2026-11-30 | Phase 6 里程碑 1：服务端阅读游标（`briefing_cursors.json`）与确定性晨报摘要（`derive_briefing`、`/api/briefing`、`/api/briefing/seen`） | [LOG.md](LOG.md#20261130-p6-m1-server-briefing) | 已本地合并，未推送，待用户终验
20261130-p6-m2-briefing-view | 2026-11-30 | Phase 6 里程碑 2：「离开期间」晨报对话框、收件箱文字标记与入口、`Ctrl+K` 命令及页面隐藏/关闭游标记录 | [LOG.md](LOG.md#20261130-p6-m2-briefing-view) | 已本地合并，未推送，待用户终验
20261130-p6-m3-walkthroughs-and-docs | 2026-11-30 | Phase 6 里程碑 3 与整期收尾：超 200 事件真守护进程 + 无头 Chrome 纯键盘与 `375px` 触屏双语浅深色走查、零模型文本加固、双语文档及方案书假设 6 落账（16 条验收标准全绿） | [LOG.md](LOG.md#20261130-p6-m3-walkthroughs-and-docs) | 已本地合并，未推送，待用户终验
20261130-p6-delivery-push | 2026-11-30 | 用户确认后将 Studio Workbench Phase 6 本地 `main`、`dev` 与三个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261130-p6-delivery-push) | 已推送，待用户验收
20261130-rfc-studio-workbench-p7-draft | 2026-11-30 | 起草 Phase 7 RFC 草稿（硬指标熔断：调用次数、模型工作时间、已上报费用到额自动暂停）；核实计量来源与引擎停止行为；未换代 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p7-draft) | 草稿待用户确认，未提交
20261130-rfc-studio-workbench-p7 | 2026-11-30 | 用户确认 Phase 6 验收通过；新 RFC 立项：Studio Workbench Phase 7（硬指标熔断）；Phase 6 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p7) | RFC 已立项，未施工，未提交
20261130-p7-m1-metering-and-breaker | 2026-11-30 | Phase 7 里程碑 1：`baton.toml` `[limits]` 校验、纯函数计量（`compute_run_limit_state`）、引擎派发前硬指标熔断暂停与待办/晨报联动 | [LOG.md](LOG.md#20261130-p7-m1-metering-and-breaker) | 已本地合并，未推送，待用户终验
20261130-p7-m2-studio-limits | 2026-11-30 | Phase 7 里程碑 2：`PUT /api/config/limits` 与遥测 `limit_state`、设置中心项目默认上限、发车卡继承值、施工页实时用量及琥珀色触限暂停与续授额度交互 | [LOG.md](LOG.md#20261130-p7-m2-studio-limits) | 已本地合并，未推送，待用户终验
20261130-p7-m3-walkthroughs-and-docs | 2026-11-30 | Phase 7 里程碑 3 与整期收尾：三项上限真守护进程 + 无头 Chrome 纯键盘与 `375px` 触屏双语浅深色走查、设置中心内层网格防溢出与底坞中文事件打磨、双语文档及方案书 8.3 节落账（17 条验收标准全绿） | [LOG.md](LOG.md#20261130-p7-m3-walkthroughs-and-docs) | 已本地合并，未推送，待用户终验
20261130-p7-delivery-push | 2026-11-30 | 用户确认后将 Studio Workbench Phase 7 本地 `main`、`dev` 与三个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261130-p7-delivery-push) | 已推送，待用户验收
20261130-rfc-studio-workbench-p8-draft | 2026-11-30 | 起草 Phase 8 RFC 草稿（会诊溯源完整版：提案编号、综合者采纳记录、节点抽屉展示）；核实现有会诊落盘内容；未换代 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p8-draft) | 草稿待用户确认，未提交
20261130-rfc-studio-workbench-p8 | 2026-11-30 | 用户确认 Phase 7 验收通过；新 RFC 立项：Studio Workbench Phase 8（会诊溯源完整版）；Phase 7 RFC 归档；`AGENTS.md` 索引更新 | [LOG.md](LOG.md#20261130-rfc-studio-workbench-p8) | RFC 已立项，未施工，未提交
20261130-p8-m1-panel-trace-record | 2026-11-30 | Phase 8 里程碑 1：专家提案确定性解析与编号、路径单次校验、综合者同次调用决策分离与校验、`trace.json` 与 `panel_trace_recorded` 落盘 | [LOG.md](LOG.md#20261130-p8-m1-panel-trace-record) | 已本地合并，未推送，待用户终验
20261130-p8-m2-studio-panel-trace | 2026-11-30 | Phase 8 里程碑 2：只读 `/api/runs/{id}/panel-trace` 事件授权接口、专家与综合者节点抽屉展示、无分歧单行回退与跨节点提案跳转 | [LOG.md](LOG.md#20261130-p8-m2-studio-panel-trace) | 已本地合并，未推送，待用户终验
20261130-p8-m3-walkthroughs-and-docs | 2026-11-30 | Phase 8 里程碑 3 与整期收尾：四组真实守护进程 + 无头 Chrome 纯键盘与 `375px` 触屏双语深浅色走查、实测打磨、术语表/文档与方案书 8.3 节落账（17 条验收标准全绿） | [LOG.md](LOG.md#20261130-p8-m3-walkthroughs-and-docs) | 已本地合并，未推送，待用户终验
20261130-p8-delivery-push | 2026-11-30 | 用户确认后将 Studio Workbench Phase 8 本地 `main`、`dev` 与三个回退标签推送到远端；没有代码改动 | [LOG.md](LOG.md#20261130-p8-delivery-push) | 已推送，待用户验收
20261130-studio-ui-regressions | 2026-11-30 | 修复设置里主题切换无动效（描边层被铺成不透明底色、动效层被模态对话框顶层压住）、验收战报摘要周期性重拉闪烁、设置里模型单价表格行被压成 0 高；查明预算档位被阵容显式模型覆盖，待用户拍板 | [LOG.md](LOG.md#20261130-studio-ui-regressions) | 已提交到 `fix/studio-ui-regressions`，未合并，未推送
20261130-studio-ui-regressions-correction | 2026-11-30 | 更正交付状态：三处界面回归修复实际被另一对话的 `152447d`（Phase 8 推送记录）一并提交并推送到 `origin/dev`，`main` 未含；不改写历史 | [LOG.md](LOG.md#20261130-studio-ui-regressions-correction) | 已提交，未推送
20261201-063526-budget-lineup-studio-fixes | 2026-12-01 | 预算档位推荐阵容与 Studio 角色配置、实验室剧本说明、验收终端 Markdown、事件原文，全量测试与 7881 五项隔离实测通过 | [LOG.md](LOG.md#20261201-063526-budget-lineup-studio-fixes) | 已自测，待用户验收（独立分支本地提交）
20261201-budget-lineup-studio-fixes-delivery | 2026-12-01 | 用户确认预算档位推荐与 Studio 修复交付，记录回退标签及 `main`、`dev` 快进推送 | [LOG.md](LOG.md#20261201-budget-lineup-studio-fixes-delivery) | 已授权交付，推送后核验，功能待用户验收
20261201-081821-studio-ux-round2 | 2026-12-01 | 第二轮体验升级，双轨主题切换、项目配置缓存、实验室预设演示和验收摘要 | [LOG.md](LOG.md#20261201-081821-studio-ux-round2) | 已自测，待用户验收
20261201-071547-local-studio-7860-sync | 2026-12-01 | 主工作树合入 main，重建前端与 bootstrap runner，重启并核验 7860 | [LOG.md](LOG.md#20261201-071547-local-studio-7860-sync) | 已自测，待用户验收
20261201-studio-ux-round2-delivery | 2026-12-01 | 用户确认 Studio 第二轮快进合入、推送两条分支与回退标签，再同步主工作树并重启 7860 | [LOG.md](LOG.md#20261201-studio-ux-round2-delivery) | 已授权交付，待部署核验
20261201-090742-signoff-layout-bilingual | 2026-12-01 | 验收对照分栏预览、离线双向工程文案、旧运行缺失基准与双屏实测（历史 27/0、构造 2/4） | [LOG.md](LOG.md#20261201-090742-signoff-layout-bilingual) | 已自测，待用户验收（独立分支本地提交）
20261201-091759-signoff-mobile-first-item | 2026-12-01 | 375px 自然进入验收即可完整读到首组计数与首条，双语双场景首屏几何验证及双屏回归 | [LOG.md](LOG.md#20261201-091759-signoff-mobile-first-item) | 已自测，待用户验收（独立分支本地提交）
20261201-studio-ux-round2-7860-verification | 2026-12-01 | 核验发布引用、服务切换、线上资源和保护路径 | [LOG.md](LOG.md#20261201-studio-ux-round2-7860-verification) | 已自测，待用户验收（本地记录）
20261201-signoff-layout-bilingual-delivery | 2026-12-01 | 第三轮验收版式与双语呈现合入、分支与回退标签推送、本地 7860 重建重启 | [LOG.md](LOG.md#20261201-signoff-layout-bilingual-delivery) | 已授权交付，部署结果见本条实测证据
20261201-093317-repair-audit | 2026-12-01 | 项目缺陷排查与累计修复报告，含复现、代码与验证 | [LOG.md](LOG.md#20261201-093317-repair-audit) | 本轮收尾见下一条
20261202-084100-repair-closeout | 2026-12-02 | 主分支缺陷修复收尾与全量复核 | [LOG.md](LOG.md#20261202-084100-repair-closeout) | 已自测，待用户验收
20261202-unslop-studio-pass | 2026-12-02 | 按 Unslop 九遍规则去 AI 味：石墨灰阶与铜色强调、扁平 logo、句首大写与去拟人文案、去循环动画、间距吸附网格、签收页去嵌套 | [LOG.md](LOG.md#20261202-unslop-studio-pass) | 已自测，待用户验收（worktree unslop，未提交）
20261202-unslop-studio-pass-2 | 2026-12-02 | Unslop 第二轮：Providers 去胶囊与卡套卡、修订历史接力线、示例按钮按内容宽度、ICO 补齐八个尺寸 | [LOG.md](LOG.md#20261202-unslop-studio-pass-2) | 已自测，待用户验收（worktree unslop，未提交）
20261202-unslop-commit | 2026-12-02 | Unslop 两轮改动提交到 unslop 分支 | [LOG.md](LOG.md#20261202-unslop-commit) | 788d5e2
20261202-signoff-model-translation | 2026-12-02 | 验收页去掉“具体要求见原始记录”占位，改为模型翻译并按运行缓存，无模型时显示原文 | [LOG.md](LOG.md#20261202-signoff-model-translation) | 见 unslop 分支提交
20261202-101900-wave2-selfhost-general-fixes | 2026-12-02 | 原生自举并发修复第 63–81 项一般缺陷并通过全量 2,826 项门禁（累计追加至 `REPAIR_REPORT.md`） | [LOG.md](LOG.md#20261202-101900-wave2-selfhost-general-fixes) | 已自测，待用户验收
20261203-studio-icon-cache-bust | 2026-12-03 | 应用窗口与任务栏旧图标：图标地址加版本号、标题栏 theme-color 改为石墨底色 | [LOG.md](LOG.md#20261203-studio-icon-cache-bust) | 见本条提交
20261203-wave2-p8-closeout-and-gemini-rfc | 2026-12-03 | 收口提交阶段二一般缺陷修复（第 63–81 项）并归档 Phase 8 RFC 副本（保留 `.baton/00_RFC.md` 不变）；起草 `docs/Gemini_RFC.md`（粘贴补救与专家两轮并行交叉复核，未开工） | [LOG.md](LOG.md#20261203-wave2-p8-closeout-and-gemini-rfc) | 已本地提交收口；`Gemini_RFC.md` 草稿未提交、未开工
20261203-091326-codex-rfc-draft | 2026-12-03 | 起草 Codex 候选 RFC，列明草稿整理、专家交叉复核的四期交付与 18 条验收标准 | [LOG.md](LOG.md#20261203-091326-codex-rfc-draft) | 草稿已自检、待审阅，未开工
20261203-093553-claude-rfc-draft | 2026-12-03 | 起草 Claude 候选 RFC：四个草稿整理入口、一轮并行交叉复核（弹窗确认、不走备用型号）、四期 16 条验收 | [LOG.md](LOG.md#20261203-093553-claude-rfc-draft) | 草稿已自检、待审阅，未开工，无提交
20261203-094700-merged-rfc-final | 2026-12-03 | 综合 Gemini、Codex、Claude 三稿输出最终合并定稿 `docs/Merged_RFC.md`（四期 18 条验收，未覆盖 `.baton/00_RFC.md`） | [LOG.md](LOG.md#20261203-094700-merged-rfc-final) | 合并定稿已自检，待授权换代与开工
20261203-095804-merged-rfc-three-fixes | 2026-12-03 | 修正合并版 RFC 的分期与验收对应、占位符规则矛盾、第 2 与第 5 条验收冲突 | [LOG.md](LOG.md#20261203-095804-merged-rfc-three-fixes) | 已自检，待审阅，无提交
20261203-095955-merged-rfc-definitions | 2026-12-03 | 补全合并版 RFC 六处定义不清项（命令探测复用现有扫描、预览位置、默认型号、HTTP 复核输入、fallback 说法、符号链接用例） | [LOG.md](LOG.md#20261203-095955-merged-rfc-definitions) | 已自检，待审阅，无提交
20261203-100657-merged-rfc-review | 2026-12-03 | 合并 RFC 修订四处问题，新增两条验收并核对四期与收尾的 20 条映射 | [LOG.md](LOG.md#20261203-100657-merged-rfc-review) | 文档已自检、待审阅，未开工
20261203-174600-replan-decision-closeout | 2026-12-03 | 收口提交工作树存量改动（返工直接修改原 RFC、人工决策抽屉展示卡点进展与审校建议）并通过回归门禁 | [LOG.md](LOG.md#20261203-174600-replan-decision-closeout) | 已本地提交收口
20261203-174700-rfc-studio-workbench-p9 | 2026-12-03 | 用户授权新 RFC 立项：Studio Workbench Phase 9（粘贴草稿整理与专家交叉复核）写入 `.baton/00_RFC.md`，更新 `AGENTS.md` 与 `.bootstrap-runner`，启动 VibeBaton 多模型自举工作流 | [LOG.md](LOG.md#20261203-174700-rfc-studio-workbench-p9) | 已立项并启动多模型自举施工
20261203-194629-m1-t6-rfc-draft-actions | 2026-12-03 | 接入草稿命令提示、聊天携带及全栈回归 | [LOG.md](LOG.md#20261203-194629-m1-t6-rfc-draft-actions) | 已自测，待用户验收
20261203-201137-p9-m1-remediation | 2026-12-03 | 修复验收围栏、候选命令、加粗标题和草稿阵容探测回归 | [LOG.md](LOG.md#20261203-201137-p9-m1-remediation) | 已自测，待用户验收
20261204-041103-m2-t4-rfc-format | 2026-12-04 | 接入预算选型、工作区切换取消及 RFC 整理全栈回归 | [LOG.md](LOG.md#20261204-041103-m2-t4-rfc-format) | 已自测，待用户验收
20261204-082749-m3-t5-cross-review-closeout | 2026-12-04 | Studio Phase 9 M3 专家交叉复核及离线对话回归（实现基线 `8f1dc71`） | [LOG.md](LOG.md#20261204-082749-m3-t5-cross-review-closeout) | 定向自测通过，全量门禁受宿主权限阻塞
20261204-105255-m4-t4-cross-review-launch | 2026-12-04 | 交叉复核开关、启动快照与 409 重新确认，覆盖工作台与 HTTP 派发边界 | [LOG.md](LOG.md#20261204-105255-m4-t4-cross-review-launch) | 已自测，待用户验收
20261204-110117-m4-panel-trace-compat | 2026-12-04 | 修复普通专家小组抽屉的复核误报与栏目顺序，两条回归及五条门禁通过 | [LOG.md](LOG.md#20261204-110117-m4-panel-trace-compat) | 已自测，待用户验收
20261204-115931-p9-m5-t3-closeout | 2026-12-04 | Phase 9 M5-T3 补录里程碑提交与全量门禁（验证基线 `6f6121b`） | [LOG.md](LOG.md#20261204-115931-p9-m5-t3-closeout) | 本机前端与定向回归通过，次轮编排器通过第 20 条
20261204-130057-p9-m5-gate-remediation | 2026-12-04 | 固定报告兼容快照的时间数据并适配共享依赖下的 Vitest 启动 | [LOG.md](LOG.md#20261204-130057-p9-m5-gate-remediation) | 编排器四项门禁通过，本机 Python 全量受进程权限影响
20261204-134035-p9-m5-edge-focus | 2026-12-04 | Phase 9 施工图五条连线键盘焦点修复与回归 | [LOG.md](LOG.md#20261204-134035-p9-m5-edge-focus) | 第 19 条及前端门禁通过，本轮 Python 全量待编排器复验
20261203-212500-dock-terminal-output | 2026-12-03 | 施工底栏“终端”补齐模型调用的提示词与输出落盘 | [LOG.md](LOG.md#20261203-212500-dock-terminal-output) | 89472b3
20261204-041500-stale-running-read-recovery | 2026-12-04 | 读路径自动回收已退出执行进程锁并提示恢复：修复守护进程意外中断后仍显示 RUNNING 无提示的问题，同步续跑 `run-20261203-174817-b2b3ff`（PID `73660`） | [LOG.md](LOG.md#20261204-041500-stale-running-read-recovery) | 已自测并提交至 `main`（未动 `dev`）
20261204-081900-failed-run-retry-decision | 2026-12-04 | M3 失败根因（全量门禁 600 秒超时）、运行失败自动弹出决策面板并可在 Studio 内重试（含 MCP 发起的最新运行），续跑自举运行 | [LOG.md:2346](LOG.md#20261204-081900-failed-run-retry-decision) | 3ebb202, a06619a（未推送）
20261204-163500-plain-criteria-explanations | 2026-12-04 | 自举运行跑完到待终审；签收页验收条件“通俗说明”改由模型按运行缓存生成，不再与原文相同 | [LOG.md:2364](LOG.md#20261204-163500-plain-criteria-explanations) | 8d0c8b3（前端矩阵部分随未提交通俗说明功能留在工作区；未推送）
20261204-171500-p9-final-gate-merge | 2026-12-04 | 推送 main；Phase 9 自举运行终审通过并合入 main（LOG 冲突经 dev 合入 main 化解，未提交改动临时 stash 后原样恢复） | [LOG.md:2383](LOG.md#20261204-171500-p9-final-gate-merge) | 8e42b1a（合入提交与 dev 未推送）
20261204-172000-plain-description-commit | 2026-12-04 | 提交并推送签收页证据矩阵“通俗说明”改动（暂存恢复功能仍留在工作区） | [LOG.md:2398](LOG.md#20261204-172000-plain-description-commit) | ba22eea
20261204-180000-stash-restore-commit | 2026-12-04 | 提交并推送终审前暂存未提交改动、合入后一键恢复（顺带删去重复的 restoreStash 定义，typecheck 归零） | [LOG.md:2407](LOG.md#20261204-180000-stash-restore-commit) | f183bb9
20261204-180300-rfc-studio-workbench-p10 | 2026-12-04 | 新 RFC 立项：Studio Workbench Phase 10（分级审批策略与运行中动态授权）写入 `.baton/00_RFC.md`，归档 Phase 9 RFC，对齐 `dev` 并启动自举施工 | [LOG.md:2419](LOG.md#20261204-180300-rfc-studio-workbench-p10) | 已本地提交立项并启动多模型自举施工
20261204-190000-stash-exact-bytes | 2026-12-04 | 暂存恢复逐字节还原，修复 LF 文件经 stash 往返后变成 CRLF | [LOG.md:2425](LOG.md#20261204-190000-stash-exact-bytes) | ce63b4d（未推送）
20261204-210500-gate-feedback-and-parallel-tests | 2026-12-04 | 门禁失败反馈不再截断并标出白名单外的失败测试，规划器新增第 11 条规则，新增并行测试脚本（全量约 20 分钟降到约 3 分钟） | [LOG.md:2437](LOG.md#20261204-210500-gate-feedback-and-parallel-tests) | 5d6fe10, a08825e（未推送）
20261204-214500-p10-run-allowed-paths-retry | 2026-12-04 | 给 Phase 10 自举运行的 9 个任务白名单补上门禁里跑的回归测试文件，经 Studio 重试接口恢复运行 | [LOG.md:2459](LOG.md#20261204-214500-p10-run-allowed-paths-retry) | 计划文件不进版本库；LOG 未提交
20261204-235100-p10-run-timeout-retry | 2026-12-04 | Phase 10 自举运行第二次失败（`M2-T02` 撞 2400 秒硬超时），将 `codex_sub` 硬超时调到 3600 秒并经 Studio 重试接口恢复 | [LOG.md:2480](LOG.md#20261204-235100-p10-run-timeout-retry) | 配置文件不进版本库；LOG 未提交
20261205-000100-frontend-runtime-and-test-hygiene | 2026-12-05 | 全面审查后的第一批：前端运行时 6 项（时间线滚动、抽屉刷新、Markdown 记忆化、后台轮询、术语抽屉、旧快照覆盖）与测试卫生 5 项（通知与定价同步、超时、导入、编码、git 隔离） | [LOG.md:2497](LOG.md#20261205-000100-frontend-runtime-and-test-hygiene) | 54c3ac8, d189d05
20261205-025100-web-hardening-engine-cli-fixes | 2026-12-05 | 审查第二批：Web 服务 4 项（打开文件不执行脚本、来源校验收紧为同源加 `VIBEBATON_DEV_ORIGINS`、500 留堆栈并精简访问日志、哈希资源长缓存）与引擎、CLI 探测 3 项（探测输出按 UTF-8 解码、调度轮询用配置间隔、工作树清理失败不再让运行失败） | [LOG.md:2527](LOG.md#20261205-025100-web-hardening-engine-cli-fixes) | 8e68d8d, 6934a62
20261205-042200-plan-lint-rfc-draft | 2026-12-05 | 起草计划体检（Plan Lint）RFC 草稿，四项计划期确定性检查只报告不拦截；用户决定排在 Phase 10/11 之前 | [LOG.md:2555](LOG.md#20261205-042200-plan-lint-rfc-draft) | 未提交
20261205-091500-signoff-summary-markdown | 2026-12-05 | 终审页「已完成」与「最终交付成果」的任务摘要按 Markdown 显示（保留换行、本地链接只显示文字、加粗内代码），附战报两条提示的原因分析 | [LOG.md:2569](LOG.md#20261205-091500-signoff-summary-markdown) | 20a497e
20261204-222125-p10-m1-task-amendment | 2026-12-04 | Phase 10 M1 任务范围修订恢复人工决策，三条里程碑门禁通过 | [LOG.md](LOG.md#20261204-222125-p10-m1-task-amendment) | 已自测，待验收
20261205-005934-p10-m2-deferral-gate | 2026-12-05 | Phase 10 M2 修复叶子任务复审门禁，补齐发车、角色配置和新项目默认策略回归 | [LOG.md](LOG.md#20261205-005934-p10-m2-deferral-gate) | 专项门禁通过，全量待宿主复验
20261205-023315-p10-m2-milestone-gate-required | 2026-12-05 | Phase 10 M2 缺少里程碑门禁时等待范围修订，保留已有挂账并验证恢复销账 | [LOG.md](LOG.md#20261205-023315-p10-m2-milestone-gate-required) | 前两条门禁通过，全量受宿主进程权限阻塞，待验收
20261205-044656-p10-m3-typed-conflict-gate | 2026-12-05 | Phase 10 M3 修正真实冲突和限额快照回归 | [LOG.md](LOG.md#20261205-044656-p10-m3-typed-conflict-gate) | 前两条门禁及限额 API 回归通过，全量待宿主复验
20261205-081420-p10-m4-t07 | 2026-12-05 | Phase 10 M4 审批策略接线、晨报与验收销账、双语双主题走查 | [LOG.md](LOG.md#20261205-081420-p10-m4-t07) | 前端及八组走查已通过，待用户验收，Python 全量受宿主权限限制
20261205-120000-p10-final-gate-merge | 2026-12-05 | Phase 10 自举运行终审合入 main：暂存挡路文件、在 dev 上化解 4 处冲突并修 3 处合并后才暴露的测试，再批准合入 | [LOG.md:2651](LOG.md#20261205-120000-p10-final-gate-merge) | 74e5add, ca8b7e0
20261205-130000-rfc-studio-workbench-p11-plan-lint | 2026-12-05 | 新 RFC 立项：Studio Workbench Phase 11（计划体检，只报告不拦截）写入 `.baton/00_RFC.md`，归档 Phase 10 RFC，行号按新 main 复核 | [LOG.md:2663](LOG.md#20261205-130000-rfc-studio-workbench-p11-plan-lint) | 与本条记录同一提交
20261205-191000-p11-push-and-bootstrap-start | 2026-12-05 | 推送 Phase 11 立项与回退标签，本地 dev 对齐新 main，刷新 runner，启动自举运行 `run-20261205-110544-da3430` | [LOG.md:2672](LOG.md#20261205-191000-p11-push-and-bootstrap-start) | 与本条记录同一提交
20261205-203000-p11-rfc-fix-and-run-retry | 2026-12-05 | 修正 Phase 11 RFC 两处歧义（零匹配点分 ID、确认绑定一致性），批准 M1-T03 修订，扩大 M1-T02 白名单后重试运行 da3430 | [LOG.md:2683](LOG.md#20261205-203000-p11-rfc-fix-and-run-retry) | 与本条记录同一提交
20261205-213000-local-branch-cleanup | 2026-12-05 | 删除计划体检草稿；清理 57 个已合入本地分支和 43 个旧运行里程碑分支（指向记在条目里） | [LOG.md:2698](LOG.md#20261205-213000-local-branch-cleanup) | 与本条记录同一提交
20261205-220000-studio-rebuild-restart | 2026-12-05 | 重建 web/dist 并经 launch-studio.ps1 重启 7860，审批策略界面可见，运行 da3430 不受影响 | [LOG.md:2707](LOG.md#20261205-220000-studio-rebuild-restart) | 与本条记录同一提交
20261205-223000-da3430-smart-guard-and-handoff-removal | 2026-12-05 | 运行 da3430 审批策略中途切到 smart_guard（策略版本 2），删除 HANDOFF_PHASE2.md | [LOG.md:2715](LOG.md#20261205-223000-da3430-smart-guard-and-handoff-removal) | 与本条记录同一提交
20261205-224500-report-to-docs-and-dev-force-push | 2026-12-05 | PMP 研究报告入库为 docs/REPORT_PMP_ORCHESTRATION.md，RFC 来源改回链接；推旧标签后强推 origin/dev 对齐到 863823d | [LOG.md:2723](LOG.md#20261205-224500-report-to-docs-and-dev-force-push) | 与本条记录同一提交
20261205-230000-budget-lineup-plan-removal | 2026-12-05 | 删除已落地的预算阵容开工单 docs/budget_lineup_plan.md | [LOG.md:2730](LOG.md#20261205-230000-budget-lineup-plan-removal) | 与本条记录同一提交
20261206-002200-assistant-design-feasibility-revision | 2026-12-06 | 助手预研方案书按可行性评审修订：补通道能力差、CLI 预取模式、动作白名单与注入防护，期次 I 拆三期 | [LOG.md:2737](LOG.md#20261206-002200-assistant-design-feasibility-revision) | 与本条记录同一提交
20261206-002700-da3430-gate-timeout-raise | 2026-12-06 | da3430 的 M2-T06 门禁在 1800s 硬超时处被掐断；执行器快照门禁超时改为 3600s，强制结束守护进程后续跑（新 pid 56516） | [LOG.md:2746](LOG.md#20261206-002700-da3430-gate-timeout-raise) | 与本条记录同一提交
20261206-010100-assistant-design-codex-revision | 2026-12-06 | 助手预研方案书经 Codex 修订（实测基线、复用只读 CLI、确认卡绑定、7.1 验收场景），复核后补四处小修 | [LOG.md:2755](LOG.md#20261206-010100-assistant-design-codex-revision) | 与本条记录同一提交
20261205-215829-p11-m1-t05-plan-lint-engine | 2026-12-05 | Phase 11 M1-T05 三条计划路径接入体检，续跑按哈希去重，异常降级与副作用回归 | [LOG.md](LOG.md#20261205-215829-p11-m1-t05-plan-lint-engine) | 已自测，待用户验收
20261206-004421-p11-m2-t06 | 2026-12-06 | Phase 11 M2-T06 晨报体检计数接线、Unslop 九遍检查与八组 Studio 浏览器走查 | [LOG.md](LOG.md#20261206-004421-p11-m2-t06) | 前端与走查通过，待用户验收，Python 全量待宿主复验
20261206-030000-p11-final-gate-merge | 2026-12-06 | Phase 11 自举运行 da3430 终审合入 main：核对 11 条验收并重跑浏览器走查，main 合进 dev 化解 LOG 冲突后批准合入 | [LOG.md:2809](LOG.md#20261206-030000-p11-final-gate-merge) | 613b879（未推送）
20261206-013000-gate-timeout-config | 2026-12-06 | 门禁命令超时改为可配置项 policies.gate_timeout_sec（默认 1800），引擎与 Studio 终审门禁均读取；分支 feat/gate-timeout-config | [LOG.md:2818](LOG.md#20261206-013000-gate-timeout-config) | 与本条记录同一提交
20261206-012000-canvas-row-overlap | 2026-12-06 | 运行画布任务行间距 150px 小于卡片高度 175px 导致上下重叠，改为常量 LIVE_ROW_GAP=200 | [LOG.md:2827](LOG.md#20261206-012000-canvas-row-overlap) | 与本条记录同一提交
20261206-013500-gate-visibility | 2026-12-06 | Studio 任务/里程碑详情显示门禁回执与全量测试汇总；引擎记 gate_started 并写实时日志，新增 gate-logs 接口，详情面板显示运行中门禁的实时输出 | [LOG.md:2835](LOG.md#20261206-013500-gate-visibility) | 与本条记录同一提交
20261206-033500-gate-branches-merge | 2026-12-06 | 门禁超时可配置与 Studio 门禁可见性两个分支变基合入 main（快进到 f17aa33），合并后全量测试通过 | [LOG.md:2845](LOG.md#20261206-033500-gate-branches-merge) | 与本条记录同一提交（未推送）
20261206-034500-studio-rebuild-restart-gates | 2026-12-06 | 重建前端并经 launch-studio.ps1 重启 7860，门禁记录、实时输出界面与画布修复生效 | [LOG.md:2854](LOG.md#20261206-034500-studio-rebuild-restart-gates) | 与本条记录同一提交（未推送）
20261206-043000-test-speedup | 2026-12-06 | 测试提速：并行脚本加失败模块单独重跑与 unittest 式汇总，修冷却测试负载下偶发失败，规划器禁止任务验收跑全量，AGENTS.md 改用并行脚本（约 4 分钟） | [LOG.md:2862](LOG.md#20261206-043000-test-speedup) | 与本条记录同一提交（未推送）
20261206-045000-promote-seed | 2026-12-06 | 推送 main（至 2131110），从干净临时工作树 promote-seed，快照与提交逐文件一致 | [LOG.md:2875](LOG.md#20261206-045000-promote-seed) | 与本条记录同一提交
20261206-050000-gate-timeout-3600 | 2026-12-06 | 本地 .baton/baton.toml 设 gate_timeout_sec = 3600（不提交），仓库代码与执行器快照均读到 3600 | [LOG.md:2884](LOG.md#20261206-050000-gate-timeout-3600) | 与本条记录同一提交（未推送）
20261206-061500-cleanup-branches-runner-dev | 2026-12-06 | 删除两个已合入本地分支和两份旧执行器快照备份；dev 打标签留底后快进对齐 main | [LOG.md:2891](LOG.md#20261206-061500-cleanup-branches-runner-dev) | 与本条记录同一提交（未推送）
20261204-212200-rfc-p11-draft | 2026-12-04 | 起草 Phase 11 RFC 草稿（运行失败后的模型诊断与受控处置；四个里程碑、20 条验收）；用户拍板两段式权限与默认授权；在独立分支并行实现 | [LOG.md:2900](LOG.md#20261204-212200-rfc-p11-draft) | 草稿已抽查，待用户审阅；仅在分支 `feat/p11-failure-diagnosis`
20261204-215737-p11-m1-diagnosis-core | 2026-12-04 | Phase 11 M1：只读失败诊断内核、事实包、引擎自动诊断钩子、对话后端与诊断设置接口 | [LOG.md:2912](LOG.md#20261204-215737-p11-m1-diagnosis-core) | dfa0026, 74dd618, 3b9ce4e, 96da64c, 681b37a（未推送）
20261204-223000-p11-m3-diagnosis-panel | 2026-12-04 | Phase 11 M3：失败面板诊断摘要（按类别唯一主按钮、执行前确认）、诊断宽弹窗与只读追问对话、客户端方法与双语文案 | [LOG.md:2939](LOG.md#20261204-223000-p11-m3-diagnosis-panel) | 子代理自测通过，待最后核查；`21172b8`…`ae525cd`
20261204-223320-p11-m2-failure-actions | 2026-12-04 | Phase 11 M2：/retry 可选字段与统一事务（说明、扩大白名单、延长门禁超时、幂等）、引擎读取生效白名单与重试说明、auto_apply 护栏与同进程续跑一次 | [LOG.md:2959](LOG.md#20261204-223320-p11-m2-failure-actions) | accf329, 2e55e0e, 2edb816（未推送）
20261204-223458-p11-m4-settings-and-projection | 2026-12-04 | Phase 11 M4（非走查部分）：设置中心两个项目级诊断开关与危险确认框，失败诊断与处置事件进入晨报、实时事件和脱敏导出 | [LOG.md:2983](LOG.md#20261204-223458-p11-m4-settings-and-projection) | 子代理自测通过，待真机走查与最后核查；`8d6e713`…`5e9a120`
20261204-232631-p11-walkthrough-and-alignment | 2026-12-04 | Phase 11 前后端契约对齐与真机走查：前端补齐 /retry 重放与错误、事实包超时、跳过原因；修复失败面板因诊断事件重挂而关闭弹窗；场景 A（4 种组合）与 B–E 走通 | [LOG.md:3006](LOG.md#20261204-232631-p11-walkthrough-and-alignment) | ee66c67, 9ab8690（未推送）
20261204-233317-p11-final-check | 2026-12-04 | Phase 11 最后核查：独立复跑四条全量命令（Python 1639 条、前端 1666 条、类型检查、构建均通过），抽查只读保证与自动处置护栏代码及走查证据；列出遗留问题 | [LOG.md:3026](LOG.md#20261204-233317-p11-final-check) | 已核查，待用户验收；未合并未推送
20261205-000531-p11-failed-decision-in-view | 2026-12-05 | 失败页面首屏可见性：横幅详情限高 8rem、抽屉先显示诊断摘要与按钮、确认步骤滚入可见区并留白；真机四轮测量通过 | [LOG.md:3048](LOG.md#20261205-000531-p11-failed-decision-in-view) | 已验证，待用户验收；`03f7c54`、`6d7655b`、`b922b52`、`79f7233`
20261205-001004-p11-accepted-and-pushed | 2026-12-05 | 用户验收 Phase 11；中英文 README 增加“失败诊断”一条，草稿状态改为已实现并验收；推送分支 `feat/p11-failure-diagnosis`（未合入 main/dev） | [LOG.md:3070](LOG.md#20261205-001004-p11-accepted-and-pushed) | 已验收，分支已推送，未合并
20261205-001614-p11-merge-main-prep | 2026-12-05 | 把 main（到 `656f751`）合进 Phase 11 分支，解决两个 LOG 文件的追加冲突，合并后四条全量门禁通过 | [LOG.md:3085](LOG.md#20261205-001614-p11-merge-main-prep) | 已验证；合并提交 `3f98f12`
20261206-060000-p12-merge-main | 2026-12-06 | 失败诊断分支合入最新 main：14 个文件冲突，门禁时限取项目配置与重试延长的较大值，修 5 处合并后暴露的问题，全量通过 | [LOG.md:3103](LOG.md#20261206-060000-p12-merge-main) | 合并提交
20261206-064500-p12-p10-handoff | 2026-12-06 | Phase 12：9 项拍板全部按默认；自动扩大白名单服从审批策略、处置事件带 policy_version、幂等键统一校验；文档期号改为 12 | [LOG.md:3115](LOG.md#20261206-064500-p12-p10-handoff) | 与本条记录同一提交（未推送）
20261206-070000-p12-merge-into-main | 2026-12-06 | Phase 12 失败诊断与受控处置快进合入 main（c98f811），删除旧草稿副本，抽跑 99 条通过 | [LOG.md:3127](LOG.md#20261206-070000-p12-merge-into-main) | 与本条记录同一提交（未推送）
20261206-073000-p12-push-restart-seed | 2026-12-06 | 推送 main 与 Phase 12 分支，重建重启 Studio，从干净工作树 promote-seed（快照=f804e98） | [LOG.md:3135](LOG.md#20261206-073000-p12-push-restart-seed) | 与本条记录同一提交
20261206-074500-readme-policy-and-parallel-tests | 2026-12-06 | README 中英文补自动扩大白名单服从审批策略的说明，测试命令改为并行脚本 | [LOG.md:3143](LOG.md#20261206-074500-readme-policy-and-parallel-tests) | 与本条记录同一提交
20261206-080000-cleanup-merged-worktrees | 2026-12-06 | 删除已合入的 VibeBaton-p11 与 VibeBaton-unslop 工作树及分支（含远端分支）、旧快照备份，dev 快进到 914426a | [LOG.md:3150](LOG.md#20261206-080000-cleanup-merged-worktrees) | 与本条记录同一提交
20261206-090000-rfc-p13-assistant-ia | 2026-12-06 | 立项 Phase 13 Studio 助手只读问答（I-a）：上限改为防失控高上限加分页与上下文自动整理，P11 RFC 归档 | [LOG.md:3159](LOG.md#20261206-090000-rfc-p13-assistant-ia) | 与本条记录同一提交
20261206-093500-p13-bootstrap-start | 2026-12-06 | 推送 Phase 13 立项与回退标签，dev 对齐，自举运行 c452f2 发车（smart_guard，门禁 3600 秒） | [LOG.md:3168](LOG.md#20261206-093500-p13-bootstrap-start) | 与本条记录同一提交
20261206-113000-cli-hard-timeout-3600 | 2026-12-06 | 全部 CLI 模型调用硬超时调到 3600 秒（本地 baton.toml，deepseek 原 1200 秒两次超时） | [LOG.md:3175](LOG.md#20261206-113000-cli-hard-timeout-3600) | 与本条记录同一提交
20261206-114500-cli-stall-timeout-900 | 2026-12-06 | 全部 CLI 卡死判定统一为 900 秒（本地 baton.toml，dsh_opencode 原 240） | [LOG.md:3184](LOG.md#20261206-114500-cli-stall-timeout-900) | 与本条记录同一提交
20261206-123000-codex-fast-speed-tier | 2026-12-06 | 模型规格加速度档（`@effort+fast`）：Codex 快速档命令占位符、目录速度档、Studio 设置页与发车栏开关 | [LOG.md:3192](LOG.md#20261206-123000-codex-fast-speed-tier) | 与本条记录同一提交
20261206-131500-merge-fast-tier-local-config | 2026-12-06 | 速度档快进合入 main（8629665），本机 baton.toml 的 codex 命令加 service_tier 占位符（实测对运行中的旧快照无害） | [LOG.md:3204](LOG.md#20261206-131500-merge-fast-tier-local-config) | 与本条记录同一提交
20261206-134500-c452f2-resume-fast-tier | 2026-12-06 | 运行 c452f2 停下换 76ed13c 快照，两个 Codex 角色开快速档后续跑（新 pid 93536），实测 service_tier=priority | [LOG.md:3212](LOG.md#20261206-134500-c452f2-resume-fast-tier) | 与本条记录同一提交
20261206-140000-planner-spec-inherits-role-speed | 2026-12-06 | 计划指定模型时继承任务所属角色对同一模型设置的速度档（allocation._with_role_speed） | [LOG.md:3223](LOG.md#20261206-140000-planner-spec-inherits-role-speed) | 与本条记录同一提交
20261206-150500-c452f2-m3t2-scope-widen | 2026-12-06 | c452f2 的 M3-T2 范围修订：驳回后用 task_scope_extended 叠加 7 个后端/客户端路径，批准新决策带说明重跑（pid 94372） | [LOG.md:3231](LOG.md#20261206-150500-c452f2-m3t2-scope-widen) | 与本条记录同一提交
20261206-152500-dsh-no-probe-files | 2026-12-06 | dsh 工作者提示词加第 5 条：禁止在工作树建探测/草稿文件（c452f2 三次因此违规），对在途运行即时生效 | [LOG.md:3240](LOG.md#20261206-152500-dsh-no-probe-files) | 与本条记录同一提交
20261206-145000-p13-m3-offline-readiness | 2026-12-06 | Phase 13 M3 离线指南复用工作区就绪快照，模型列表错误响应保留清单 | [LOG.md](LOG.md#20261206-145000-p13-m3-offline-readiness) | 已自测待用户验收
20261206-171500-p13-final-gate-merge | 2026-12-06 | Phase 13 终审：main 合进 dev 解 LOG 冲突，全量 1998/前端 1913/走查 8 组通过，暂存法批准合入（043360e），推送、重启 Studio、promote-seed、README 加助手与速度档 | [LOG.md:3337](LOG.md#20261206-171500-p13-final-gate-merge) | 与本条记录同一提交
20261206-174500-rfc-p14-assistant-ib | 2026-12-06 | 立项 Phase 14 助手 I-b（确认卡、工作区切换、硬边界、注入防护）：对抗复核两轮修 18 处，P13 RFC 归档 | [LOG.md:3347](LOG.md#20261206-174500-rfc-p14-assistant-ib) | 与本条记录同一提交
20261206-180000-p14-bootstrap-start | 2026-12-06 | Phase 14 自举运行 e4dcb6 发车（smart_guard，门禁 3600 秒，Codex 快速档） | [LOG.md:3356](LOG.md#20261206-180000-p14-bootstrap-start) | 与本条记录同一提交
20261206-190500-e4dcb6-m1r2-scope-widen | 2026-12-06 | e4dcb6 的 M1-R2 范围修订：加 assistant_actions.py 白名单批准重跑；发现有在途任务时批准修订后守护进程退出不派发的引擎缺陷，手动续跑 | [LOG.md:3363](LOG.md#20261206-190500-e4dcb6-m1r2-scope-widen) | 与本条记录同一提交
20261206-203000-canvas-dependency-columns | 2026-12-06 | 施工画布按里程碑内依赖深度分列、按 depends_on 连线（用户要求），无依赖里程碑布局不变 | [LOG.md:3371](LOG.md#20261206-203000-canvas-dependency-columns) | 与本条记录同一提交
20261206-234500-claude-cli-auth-expired | 2026-12-06 | claude CLI 登录过期致 M3 审查两次失败并误触修复轮；里程碑审查与规划改由 codex 领衔（本机配置），记引擎缺陷：审查出错不走备用 | [LOG.md:3378](LOG.md#20261206-234500-claude-cli-auth-expired) | 与本条记录同一提交
20261207-000500-e4dcb6-m3-retry | 2026-12-07 | e4dcb6 的 M3 被 codex 审查判 MAJOR_REWORK（7 项界面/契约缺口），自动诊断 undetermined，带审查要点重试 | [LOG.md:3387](LOG.md#20261207-000500-e4dcb6-m3-retry) | 与本条记录同一提交
20261207-003000-claude-long-lived-token | 2026-12-07 | claude 长期令牌（claude setup-token）作为可选凭据只注入 claude_sub 调用；本机配置移除未登录的 gemini_sub 备用 | [LOG.md:3395](LOG.md#20261207-003000-claude-long-lived-token) | 与本条记录同一提交
20261207-010500-e4dcb6-m3-retry2 | 2026-12-07 | e4dcb6 的 M3 第二次被审查判失败（并发与切换类数据丢失、聊天发错端点、卡片缺 run_id），再次重试 | [LOG.md:3402](LOG.md#20261207-010500-e4dcb6-m3-retry2) | 与本条记录同一提交
20261207-021500-claude-token-verified | 2026-12-07 | claude 长期令牌实测可用；规划改回 claude，里程碑审查因在途快照无令牌注入暂留 codex | [LOG.md:3409](LOG.md#20261207-021500-claude-token-verified) | 与本条记录同一提交
20261207-030000-e4dcb6-m3-manual-fix | 2026-12-07 | e4dcb6 的 M3 三次不收敛，人工在里程碑分支修 4 项（限额保存绑定工作区、PATCH 来源校验、过期卡核验失败、链接保留来源项目），第三次重试 | [LOG.md:3416](LOG.md#20261207-030000-e4dcb6-m3-manual-fix) | 与本条记录同一提交
20261207-043000-e4dcb6-m3-manual-fix2 | 2026-12-07 | e4dcb6 的 M3 第四次失败，人工补运行写请求绑定来源工作区与历史选择回归（5571d3b），纠正一次在旧提交上重跑门禁的失误 | [LOG.md:3423](LOG.md#20261207-043000-e4dcb6-m3-manual-fix2) | 与本条记录同一提交
20261207-053000-e4dcb6-m3-reviewer-back-to-claude | 2026-12-07 | e4dcb6 的 M3 第五次失败：修诊断持锁回归与 init_git 后向导刷新（c98a28c），全站多标签绑定记为后续；新快照 c9c8a61 下审查改回 claude opus，第五次重试 | [LOG.md:3431](LOG.md#20261207-053000-e4dcb6-m3-reviewer-back-to-claude) | 与本条记录同一提交
20261207-061500-task-dependency-handoffs | 2026-12-07 | 补任务间依赖交接记录（evidence.derive_handoffs），修复按依赖分列后中间连线全变虚线、失去动效 | [LOG.md:3439](LOG.md#20261207-061500-task-dependency-handoffs) | 与本条记录同一提交
20261206-195453-p14-m1-workspace-generation | 2026-12-06 | Phase 14 M1 同步工作区代次响应契约并补切换失败回归 | [LOG.md](LOG.md#20261206-195453-p14-m1-workspace-generation) | 专项通过，全量待运行环境复验
20261206-231815-p14-m3-workspace-switch | 2026-12-06 | Phase 14 M3 工作区同步、原卡重试与执行回执摘要 | [LOG.md](LOG.md#20261206-231815-p14-m3-workspace-switch) | 四条门禁及 8 组浏览器走查通过，待用户验收
20261206-234436-p14-m3-workspace-races | 2026-12-06 | Phase 14 M3 草稿写入绑定源工作区，切换回执重放同步当前工作区 | [LOG.md](LOG.md#20261206-234436-p14-m3-workspace-races) | 四条门禁及 9 组浏览器走查通过，待用户验收
20261207-001945-p14-m3-workspace-recovery | 2026-12-07 | Phase 14 M3 模型地址按工作区刷新，保留草稿与流式事件，恢复执行回执 | [LOG.md](LOG.md#20261207-001945-p14-m3-workspace-recovery) | 四条门禁及 13 组浏览器走查通过，待用户验收
20261207-004752-p14-m3-workspace-safety | 2026-12-07 | Phase 14 M3 重置隔离、切换草稿锁、发送核验与离线入口 | [LOG.md](LOG.md#20261207-004752-p14-m3-workspace-safety) | 四条门禁及 3 组浏览器走查通过，待用户验收
20261207-012245-p14-m3-bound-workspace | 2026-12-07 | Phase 14 M3 工作区绑定、蓝图草稿恢复、离线入口和确认卡顺序 | [LOG.md](LOG.md#20261207-012245-p14-m3-bound-workspace) | 四条门禁及 8 组浏览器走查通过，待用户验收
20261207-013300-p14-m3-review-remediation | 2026-12-07 | Phase 14 M3 草稿并发与延迟回执、运行目标、项目默认值刷新 | [LOG.md](LOG.md#20261207-013300-p14-m3-review-remediation) | 四条门禁及八组浏览器走查通过，待用户验收
20261207-022249-p14-m3-workspace-isolation | 2026-12-07 | Phase 14 M3 项目设置身份校验、工作区核验恢复与运行入口隔离 | [LOG.md](LOG.md#20261207-022249-p14-m3-workspace-isolation) | 四条门禁及两组浏览器走查通过，待用户验收
20261207-025035-p14-m3-run-links-and-cards | 2026-12-07 | Phase 14 M3 运行链接激活核验、角色目标及不限值显示 | [LOG.md](LOG.md#20261207-025035-p14-m3-run-links-and-cards) | 四项门禁及八组浏览器走查通过，待用户验收
20261207-034318-p14-m3-run-workspace-guards | 2026-12-07 | Phase 14 M3 终审、发车、修订和运行链接校验，诊断保留源项目且释放启动锁 | [LOG.md](LOG.md#20261207-034318-p14-m3-run-workspace-guards) | 四项门禁及两组浏览器走查通过，待用户验收
20261207-035849-p14-m3-workspace-concurrency | 2026-12-07 | Phase 14 M3 蓝图聊天绑定源项目，运行读取释放锁，运行链接等待最新核验 | [LOG.md](LOG.md#20261207-035849-p14-m3-workspace-concurrency) | 四项门禁及两组浏览器走查通过，待用户验收
20261207-043536-p14-m3-diagnosis-workspace | 2026-12-07 | Phase 14 M3 手动诊断在同一锁内校验并取得源工作区 | [LOG.md:3558](LOG.md#20261207-043536-p14-m3-diagnosis-workspace) | 四项门禁通过，待用户验收
20261207-070000-p14-final-gate-merge | 2026-12-07 | Phase 14 终审：main 合进 dev，全量 2156/前端 2063/走查 8 组通过，暂存法（字节级恢复）合入 dc3450f，推送、重启 Studio、promote-seed | [LOG.md:3575](LOG.md#20261207-070000-p14-final-gate-merge) | 与本条记录同一提交
20261207-074500-engine-reviewer-fallback-and-reopened-tasks | 2026-12-07 | 引擎修复：审查调用出错依次走备用、全失败停下等人（不再当驳回触发修复轮）；在途批准的暂停任务同轮重新派发 | [LOG.md:3585](LOG.md#20261207-074500-engine-reviewer-fallback-and-reopened-tasks) | 与本条记录同一提交
20261207-083000-rfc-p15-assistant-ic | 2026-12-07 | 立项 Phase 15 助手 I-c（记忆只在明确要求时写入、两档对话、日志与导出、人设）：对抗复核两轮修 24 处，P14 RFC 归档 | [LOG.md:3593](LOG.md#20261207-083000-rfc-p15-assistant-ic) | 与本条记录同一提交
20261207-084000-p15-bootstrap-start | 2026-12-07 | Phase 15 自举运行 9e16dc 发车（快照 dce92d6，规划与审查回到 claude） | [LOG.md:3602](LOG.md#20261207-084000-p15-bootstrap-start) | 与本条记录同一提交
20261207-160000-p15-m1-scope-decisions | 2026-12-07 | Phase 15 M1 两次任务范围补授权（T3 导出补文件、T2 错误码以实现为准并把 501 占位交给 T6），M1 通过合入 dev | [LOG.md:3608](LOG.md#20261207-160000-p15-m1-scope-decisions) | 与本条记录同一提交
20261207-180000-live-card-executor-vs-reviewer | 2026-12-07 | 施工画布任务卡执行者不再被微审覆盖，微审单列、补回并发 ×N 标记 | [LOG.md:3616](LOG.md#20261207-180000-live-card-executor-vs-reviewer) | 与本条记录同一提交
20261207-183000-node-passed-badge | 2026-12-07 | 任务卡「通过」徽标去掉重复 ✓，改中性醒目描边（绿色保留给门禁回执） | [LOG.md:3626](LOG.md#20261207-183000-node-passed-badge) | 与本条记录同一提交
20261207-184500-p15-m2t3-baseline-exception | 2026-12-07 | P15 M2-T3 明确验收第 3 条例外：仅 save_memory 一项可与 Phase 14 系统提示不同，测试改用 dc3450f 固定基线 | [LOG.md:3634](LOG.md#20261207-184500-p15-m2t3-baseline-exception) | 与本条记录同一提交
20261207-185500-micro-review-no-fast-confirmed | 2026-12-07 | 用户确认微审角色去掉 +fast 为有意设置 | [LOG.md:3641](LOG.md#20261207-185500-micro-review-no-fast-confirmed) | 与本条记录同一提交
20261207-191500-settings-scan-cache-and-copy | 2026-12-07 | 设置：CLI 扫描缓存可设置默认 10 分钟并行探测，工具页与助手不再每次等 5 秒；设置文案排版一轮修正 | [LOG.md:3646](LOG.md#20261207-191500-settings-scan-cache-and-copy) | 与本条记录同一提交
20261207-195500-settings-interaction-pass | 2026-12-07 | 设置交互改版：开关统一、保存按钮按需出现、本机分组、中文思考强度、通知与单价小项 | [LOG.md:3658](LOG.md#20261207-195500-settings-interaction-pass) | 与本条记录同一提交
20261207-201500-role-defaults-layout | 2026-12-07 | 项目配置角色卡片对齐：保存按钮移到标题行，字段同行等高，快速开关与强度同行 | [LOG.md:3674](LOG.md#20261207-201500-role-defaults-layout) | 与本条记录同一提交
20261207-213000-settings-layout-redesign | 2026-12-07 | 设置中心改版第一批：加宽窗口、统一分组卡片与行版式、项目配置拆三组、本机数据归类 | [LOG.md:3683](LOG.md#20261207-213000-settings-layout-redesign) | 与本条记录同一提交
20261207-120000-p15-m2-passed | 2026-12-07 | Phase 15 M2 通过并合入 dev，M3 开工 | [LOG.md:3697](LOG.md#20261207-120000-p15-m2-passed) | 与本条记录同一提交
20261207-140000-p15-m3-passed | 2026-12-07 | Phase 15 M3 通过并合入 dev，M4 开工 | [LOG.md:3702](LOG.md#20261207-140000-p15-m3-passed) | 与本条记录同一提交
20261207-150000-p15-m4-golden-example | 2026-12-07 | Phase 15 M4 因参考示例写成描述而失败：改计划重试 M4-T2；引擎对无效路径改为文字参考 | [LOG.md:3707](LOG.md#20261207-150000-p15-m4-golden-example) | 与本条记录同一提交
20261207-131500-p15-m4-readme | 2026-12-07 | Phase 15 M4-T3：两份 README 补记忆、日志与人设（两档对话、默认脱敏导出、本机人设与落盘位置） | [LOG.md:3717](LOG.md#20261207-131500-p15-m4-readme) | 随 Phase 15 终审合入
20261207-134624-p15-m4-integration | 2026-12-07 | Phase 15 M4 集成、门禁与第 14 条实测状态 | [LOG.md:3726](LOG.md#20261207-134624-p15-m4-integration) | 随 Phase 15 终审合入
20261207-140451-p15-m4-remediation | 2026-12-07 | Phase 15 M4 修复键盘触点断言并补记第 15 条宿主门禁回执 | [LOG.md:3761](LOG.md#20261207-140451-p15-m4-remediation) | 随 Phase 15 终审合入
20261207-153000-p15-final-gate-merge | 2026-12-07 | Phase 15 终审：main 合进 dev 解冲突，全量 2272/前端 2160/走查 8 组通过，审计 11 条满足，暂存法合入 7a839e7，推送、快照、重启 | [LOG.md:3774](LOG.md#20261207-153000-p15-final-gate-merge) | 与本条记录同一提交
20261207-160000-post-p15-fixes | 2026-12-07 | P15 合入后：记忆文件损坏不再中断回答；提交 agy 只读诊断修复（stream-json 标准输入，拒读记为出错） | [LOG.md:3784](LOG.md#20261207-160000-post-p15-fixes) | 2d7ef4c、1dcc144 与本条记录
20261207-173000-assistant-ux-batch | 2026-12-07 | 助手体验批次：滚动跟随与回到最新、不重放、表格、等待文案、思考强度芯片、停靠侧栏、卡片结局写回、list_runs、跳转校验与倒计时、CLI 600 秒上限 | [LOG.md:3791](LOG.md#20261207-173000-assistant-ux-batch) | 42d6fe5 与本条记录
20261207-181500-assistant-settings-copy | 2026-12-07 | 助手设置：连接方式改名并加标题、加载与无工具状态、CLI 卡片显示名与参数折叠、强度中文名、保存移到高级之后等 | [LOG.md:3804](LOG.md#20261207-181500-assistant-settings-copy) | d917e3b 与本条记录
20261207-183000-agy-readonly-induction | 2026-12-07 | 实测 agy 助手只读：写文件、执行命令、调用 MCP 工具均被拦；MCP 服务发现与资源列表未拦，待用户定 | [LOG.md:3813](LOG.md#20261207-183000-agy-readonly-induction) | 与本条记录同一提交
20261207-190000-p16-rfc-draft | 2026-12-07 | 起草 Phase 16 RFC（全站位置注册表与助手跳转，未立项，4 项待拍板）；修运行总览单价入口指向本机数据 | [LOG.md:3822](LOG.md#20261207-190000-p16-rfc-draft) | 4b3e7fa 与本条记录
20261207-200000-credentials-editor | 2026-12-07 | 设置「工具与服务」增加只写的 API 密钥编辑器（经用户授权推翻 Phase 4「不收密钥」规则） | [LOG.md:3828](LOG.md#20261207-200000-credentials-editor) | b030898 与本条记录
20261207-201000-memory-source-session | 2026-12-07 | 经确认卡保存的记忆记下来源会话 source_session_id | [LOG.md:3836](LOG.md#20261207-201000-memory-source-session) | cbb4286 与本条记录
20261207-213000-p16-rfc-promote | 2026-12-07 | Phase 16 立项（全站位置注册表与助手跳转，4 项按推荐值，两轮对抗复核）；修设置跳转分组时整窗滚走 | [LOG.md:3843](LOG.md#20261207-213000-p16-rfc-promote) | 6f88bbe 与本条记录
20261207-221500-persona-custom-name | 2026-12-07 | 助手人设「自定义名字」选项可选，选择后清空名字并聚焦输入框 | [LOG.md:3852](LOG.md#20261207-221500-persona-custom-name) | 97a4dcb 与本条记录
20261207-224500-persona-avatars-baton-vivi | 2026-12-07 | 人设新增接力棒、薇薇形象，网格 4×2 末格为自定义；P16 M2-T6 扩权 AssistantRoot.tsx | [LOG.md:3859](LOG.md#20261207-224500-persona-avatars-baton-vivi) | 5d1578a 与本条记录
20261207-231500-select-chevron | 2026-12-07 | 共享下拉框隐藏原生箭头，改画内移的「v」 | [LOG.md:3869](LOG.md#20261207-231500-select-chevron) | a8a5250 与本条记录
20261207-233000-expression-style-labels | 2026-12-07 | 表达风格三项默认选项改为「干脆直接（默认）」「简单（通俗易懂）」「精简清单（默认）」 | [LOG.md:3876](LOG.md#20261207-233000-expression-style-labels) | 2e2b5a1 与本条记录
20261207-235000-sound-preview-level | 2026-12-07 | 声音试听实测 -41 dBFS 听不见，主增益 0.18 提到 2.2（约 -19 dBFS） | [LOG.md:3883](LOG.md#20261207-235000-sound-preview-level) | 1cf0d2c 与本条记录
20261208-001500-browser-notifications-switch | 2026-12-08 | 通知设置加本机开关，关闭后不弹浏览器通知且不动权限；P16 M2-T2「19 个」计数澄清后批准 | [LOG.md:3891](LOG.md#20261208-001500-browser-notifications-switch) | 671c78f 与本条记录
20261208-013000-credential-verify | 2026-12-08 | 凭据设置加「检查」联网确认密钥；7 个密钥中 5 个有效、Anthropic 需工作区头、助手密钥无端点可查 | [LOG.md:3900](LOG.md#20261208-013000-credential-verify) | 1c13a65 与本条记录
20261208-014500-assistant-key-label | 2026-12-08 | 凭据列表补「助手 API 密钥（HTTP 端点）」名称 | [LOG.md:3910](LOG.md#20261208-014500-assistant-key-label) | d0e1bd4 与本条记录
20261208-031500-anthropic-workspace-key | 2026-12-08 | Anthropic 组织级密钥需工作区头：检查带上提供方请求头；整理接入步骤与多用户处理建议 | [LOG.md:3916](LOG.md#20261208-031500-anthropic-workspace-key) | 8ab15b9 与本条记录
20261207-170341-p16-m4-integration | 2026-12-07 | Phase 16 M4 落点修复与 592 项矩阵走查 | [LOG.md:3924](LOG.md#20261207-170341-p16-m4-integration) | 浏览器与前端已自测，Python 宿主门禁与用户验收待完成
20261208-100000-p16-final-gate-merge | 2026-12-08 | Phase 16 终审：P16 改动三方应用到 main，解 11 处冲突，全量门禁与 8 组走查通过 | [LOG.md:3951](LOG.md#20261208-100000-p16-final-gate-merge) | 本条所在合并提交
20261208-120000-anthropic-workspace-id | 2026-12-08 | 本机 Anthropic 工作区 ID：凭据设置新增输入，发往 api.anthropic.com 的请求自动带工作区头 | [LOG.md:3965](LOG.md#20261208-120000-anthropic-workspace-id) | 57d0b44 与本条记录
20261208-123000-anthropic-http-provider | 2026-12-08 | 本机 baton.toml 加 anthropic_http 提供方；修检查缺 anthropic-version 头 | [LOG.md:3976](LOG.md#20261208-123000-anthropic-http-provider) | 49b2d58 与本条记录
20261208-131500-assistant-on-anthropic-http | 2026-12-08 | 助手切到 anthropic_http / claude-opus-5-5，检测连接四项通过 | [LOG.md:3984](LOG.md#20261208-131500-assistant-on-anthropic-http) | 本条记录
20261208-140000-real-endpoint-acceptance | 2026-12-08 | P13–P16 真实端点实测：修工具结构顶层 oneOf 致 400；记忆、确认卡、跳转通过，边界卡未触发等 4 项待定 | [LOG.md:3990](LOG.md#20261208-140000-real-endpoint-acceptance) | 59ec301 与本条记录
20261208-160000-real-endpoint-fixes | 2026-12-08 | 修真实端点实测 4 项：终审后摘要、边界卡说明、词条 ID 工具、无工具档目录说明；复测通过 | [LOG.md:4004](LOG.md#20261208-160000-real-endpoint-fixes) | 944b7fb 与本条记录
20261208-171500-assistant-settings-layout | 2026-12-08 | 助手设置页改用分组卡片 + 行版式（人设、连接、高级、用量） | [LOG.md:4016](LOG.md#20261208-171500-assistant-settings-layout) | cbad3ab 与本条记录
20261208-183000-assistant-settings-advisor | 2026-12-08 | 助手设置文案与交互经 Gemini 顾问复核：采纳 10 条、部分 1 条、不采纳 1 条 | [LOG.md:4028](LOG.md#20261208-183000-assistant-settings-advisor) | 6b1573c 与本条记录
20261208-203000-settings-advisor-pass | 2026-12-08 | 其余五个设置分区经 Gemini 顾问复核：45 条中采纳约 28 条，其余逐条记明不采纳理由 | [LOG.md:4037](LOG.md#20261208-203000-settings-advisor-pass) | 0e5037f 与本条记录
20261208-213000-project-config-advisor-followup | 2026-12-08 | 项目配置补做顾问暂缓项：角色折叠摘要、预算与角色说明、直接执行依赖自动诊断 | [LOG.md:4049](LOG.md#20261208-213000-project-config-advisor-followup) | 4149c8b 与本条记录
20261208-223000-project-config-adversarial-review | 2026-12-08 | 项目配置中文与 375 宽走查，对抗式审查后修复折叠、角色说明、诊断开关与读屏关联 | [LOG.md:4059](LOG.md#20261208-223000-project-config-adversarial-review) | 8c5c052 与本条记录
20261208-235900-whole-project-adversarial-review | 2026-12-08 | 全项目对抗式审查：25 条确认缺陷修 24（1 部分、1 跳过）；第一性原理分析写成 docs/NEXT_STEPS_ANALYSIS.md | [LOG.md:4075](LOG.md#20261208-235900-whole-project-adversarial-review) | d79185c..7ed6314 与本条记录
20261208-235950-studio-copy-advisor-pass | 2026-12-08 | 全站九个界面文案与交互经 Gemini 顾问复核：采纳 106 条，检查员问题与走查发现均已修 | [LOG.md:4123](LOG.md#20261208-235950-studio-copy-advisor-pass) | 0d5e9e4..519c303 与本条记录
20261209-003000-p17-rfc-promoted | 2026-12-09 | Phase 17 立项：发车起点、登录就绪、门禁启动失败；两轮对抗复核修正 44 处 | [LOG.md:4176](LOG.md#20261209-003000-p17-rfc-promoted) | 本条提交
20261209-010000-p17-launch | 2026-12-09 | Phase 17 发车：种子引擎经 Studio 谱系路径，起点 7eeb3b4 | [LOG.md:4200](LOG.md#20261209-010000-p17-launch) | 本条提交
20261209-013000-assistant-thinking-dots | 2026-12-09 | 助手「思考中」恢复三点动效（P15 验收 13 的回归） | [LOG.md:4216](LOG.md#20261209-013000-assistant-thinking-dots) | f5bab72 与本条记录
20261209-p17-m4t3-scope-approved | 2026-12-09 | P17 运行中 M4-T3 扩大写入范围（晨报投影、工作台横幅），按推荐值批准 | [LOG.md:4225](LOG.md#20261209-p17-m4t3-scope-approved) | 运行中，无提交
20261208-083529-p17-m1-lineage-remediation | 2026-12-08 | Phase 17 M1 发车夹具、Git 仓库探测与跨入口活动运行回归 | [LOG.md](LOG.md#20261208-083529-p17-m1-lineage-remediation) | 专项通过，全量待宿主复验
20261208-104337-p17-m2-readiness-remediation | 2026-12-08 | Phase 17 M2 扫描字段契约、离线发车夹具与规划者前置检查回归 | [LOG.md](LOG.md#20261208-104337-p17-m2-readiness-remediation) | 已自测，全量待宿主复验
20261208-125054-p17-m3-auth-remediation | 2026-12-08 | Phase 17 M3 晨报与收件箱的认证详情、执行器退出后的批准重试 | [LOG.md](LOG.md#20261208-125054-p17-m3-auth-remediation) | 已自测，全量待宿主复验
20261208-144500-p17-m4-wrapup | 2026-12-08 | Phase 17 收尾：中英 README 运行与门禁补三项行为，LOG 记录 | [LOG.md](LOG.md#20261208-144500-p17-m4-wrapup) | 文档已写；验证命令受沙箱限制未执行，待宿主复验
20261208-145707-p17-m4-remediation | 2026-12-08 | Phase 17 M4 晨报只读门禁补修及双语回归 | [LOG.md](LOG.md#20261208-145707-p17-m4-remediation) | 已自测，Python 全量待宿主复验，界面待用户验收
20261209-p17-final-gate-merge | 2026-12-09 | Phase 17 终审合入 main（da2c5ea），另一会话改动逐行恢复 | [LOG.md:4305](LOG.md#20261209-p17-final-gate-merge) | da2c5ea 与本条记录
20261209-p17-ui-walkthrough | 2026-12-09 | P17 界面人工走查（夹具工作区）：修门禁环境错误提示与中文标签页标题 | [LOG.md:4324](LOG.md#20261209-p17-ui-walkthrough) | a5b82a3 与本条记录
20261209-p18-draft-and-c22 | 2026-12-09 | c22 收尾（导入图错误本地化）；起草 Phase 18「人工介入次数」（未立项） | [LOG.md:4345](LOG.md#20261209-p18-draft-and-c22) | d8a3ea7 与本条记录
20261208-p18-rfc-promoted | 2026-12-08 | Phase 18 立项：人工介入次数（夹具回算 8/4/4/1，两轮复核）；更正前几条日期 | [LOG.md:4361](LOG.md#20261208-p18-rfc-promoted) | 本条提交
20261208-204313-p18-launch | 2026-12-08 | Phase 18 发车（按用户设置的角色与模型，overnight） | [LOG.md:4386](LOG.md#20261208-204313-p18-launch) | 本条提交
20261208-222015-p18-final-gate-merge | 2026-12-08 | Phase 18 终审合入（657406f）；独立复核；晨报中文括号小修 | [LOG.md:4398](LOG.md#20261208-222015-p18-final-gate-merge) | 657406f、721512d 与本条记录
20261209-040604-p18-copy-review | 2026-12-09 | P18 合入后文案复核（Gemini 顾问，采纳 6 否决 4） | [LOG.md:4420](LOG.md#20261209-040604-p18-copy-review) | 95a2455 与本条记录
20261209-041106-next-steps-round2 | 2026-12-09 | 第二轮第一性原理分析：推荐外部试点，其次自动裁决扩权 | [LOG.md:4441](LOG.md#20261209-041106-next-steps-round2) | 本条提交
20261209-045003-pilot-workschedule | 2026-12-09 | 外部试点 WorkSchedule：能直接合入；发现新项目首跑 4 个问题 | [LOG.md:4457](LOG.md#20261209-045003-pilot-workschedule) | 本条提交
20261209-051559-p19-draft | 2026-12-09 | 起草 P19「新项目首跑可靠性」：两轮对抗复核，待拍板 3 项（未立项） | [LOG.md:4474](LOG.md#20261209-051559-p19-draft) | 本条提交
20261209-052834-p19-rfc-promoted | 2026-12-09 | Phase 19 立项：新项目首跑可靠性（三项拍板取推荐值） | [LOG.md:4497](LOG.md#20261209-052834-p19-rfc-promoted) | 本条提交
20261209-052935-p19-launch | 2026-12-09 | Phase 19 发车（overnight，按用户设置的角色与模型） | [LOG.md:4509](LOG.md#20261209-052935-p19-launch) | 本条提交
20261209-090815-p19-merged | 2026-12-09 | Phase 19 终审合入 f9f3308（m2 一次重试，人工介入 1 次） | [LOG.md:4518](LOG.md#20261209-090815-p19-merged) | 本条提交
20261209-092231-p19-retest | 2026-12-09 | P19 合入后人工复测两项通过（无身份首跑、提交失败 agy 诊断） | [LOG.md:4546](LOG.md#20261209-092231-p19-retest) | 本条提交
20261209-093217-p20-rfc-promoted | 2026-12-09 | Phase 20 立项：里程碑级失败可诊断（三项取推荐值） | [LOG.md:4567](LOG.md#20261209-093217-p20-rfc-promoted) | 本条提交
20261209-093310-p20-launch | 2026-12-09 | Phase 20 发车（overnight，按用户新设的阵容） | [LOG.md:4588](LOG.md#20261209-093310-p20-launch) | 本条提交
20261209-101411-p20-m1-repair-output-tail | 2026-12-09 | Phase 20 M1 修复超长日志的尾部读取 | [LOG.md](LOG.md#20261209-101411-p20-m1-repair-output-tail) | 已自测待复审，全量门禁待复验
20261209-122218-p20-m2-repair-round-summary | 2026-12-09 | Phase 20 M2 修正运行摘要的修复轮归属 | [LOG.md](LOG.md#20261209-122218-p20-m2-repair-round-summary) | 已自测待复审，全量门禁待复验
20261209-142500-p20-merged | 2026-12-09 | Phase 20 终审合入 | [LOG.md:4623](LOG.md#20261209-142500-p20-merged) | e39fbab
20261209-150500-p20-fix-artifact-key | 2026-12-09 | P20 回放发现并修复修复轮输出被覆盖；记录评审 CLI 报错被计为驳回 | [LOG.md:4633](LOG.md#20261209-150500-p20-fix-artifact-key) | 0da7625
20261209-151500-p20-finding2-correction | 2026-12-09 | 更正：评审报错计为驳回已在 dce92d6 修复 | [LOG.md:4642](LOG.md#20261209-151500-p20-finding2-correction) | 本条提交
20261209-165500-diagnosis-reply-paths | 2026-12-09 | 诊断报告改写诊断检出的绝对路径 | [LOG.md:4647](LOG.md#20261209-165500-diagnosis-reply-paths) | 4d9fe9d
20261209-165800-p20-retest | 2026-12-09 | Phase 20 合入后人工复测全链通过 | [LOG.md:4654](LOG.md#20261209-165800-p20-retest) | 本条提交
20261209-174000-final-gate-dedupe | 2026-12-09 | 终审重新跑门禁时去掉重复命令 | [LOG.md:4673](LOG.md#20261209-174000-final-gate-dedupe) | 4806fec
20261209-184500-gate-bytecode-experiment | 2026-12-09 | 实验：门禁禁用字节码不是变慢主因（不改） | [LOG.md:4684](LOG.md#20261209-184500-gate-bytecode-experiment) | 本条提交
20261209-181000-sandbox-taskkill-skip | 2026-12-09 | 执行者沙箱里杀不掉子进程树的四个用例改为明确跳过 | [LOG.md:4691](LOG.md#20261209-181000-sandbox-taskkill-skip) | 2b58aa8
20261209-184500-p21-rfc-promoted | 2026-12-09 | Phase 21 立项：终审后台化与进度（三项取推荐值） | [LOG.md:4707](LOG.md#20261209-184500-p21-rfc-promoted) | 本条提交
20261209-202436-p21-m1-remediation | 2026-12-09 | Phase 21 M1 后台批准：跨实例并发、状态一致性、锁恢复与同步兼容 | [LOG.md](LOG.md#20261209-202436-p21-m1-remediation) | 已自测，待用户验收
20261209-213501-p21-m1-review-repair | 2026-12-09 | Phase 21 M1 批准失败恢复、终态持久化、回执范围、修订互斥及日志访问 | [LOG.md](LOG.md#20261209-213501-p21-m1-review-repair) | 已自测，待用户验收
20261209-232124-p21-m1-retry | 2026-12-09 | Phase 21 M1 发布超时、stash 归属、门禁失败收尾和兼容性 | [LOG.md](LOG.md#20261209-232124-p21-m1-retry) | 已自测，待用户验收
20261210-003414-p21-m1-publication-receipts | 2026-12-10 | Phase 21 M1 发布归属、门禁回执、stash 与助手日志分页 | [LOG.md](LOG.md#20261210-003414-p21-m1-publication-receipts) | 已自测，待用户验收
20261210-022200-p21-m1-event-5435 | 2026-12-10 | Phase 21 M1 回退归属、门禁清理、批准登记与兼容性 | [LOG.md](LOG.md#20261210-022200-p21-m1-event-5435) | 已自测，待用户验收
20261210-031500-p21-m1-approval-review | 2026-12-10 | Phase 21 M1 Git 回退、日志描述符和跨实例状态 | [LOG.md](LOG.md#20261210-031500-p21-m1-approval-review) | 已自测，待用户验收
20261210-073000-p21-manual-merge | 2026-12-10 | Phase 21 自举失败后手工收尾 M1、手写 M2 并合入 | [LOG.md:4789](LOG.md#20261210-073000-p21-manual-merge) | 本条提交
20261210-080500-p21-readme | 2026-12-10 | README 补上后台批准 | [LOG.md:4811](LOG.md#20261210-080500-p21-readme) | 本条提交
20261210-063000-p22-rfc-promoted | 2026-12-10 | Phase 22 立项：场景模式（十一项取推荐值） | [LOG.md:4818](LOG.md#20261210-063000-p22-rfc-promoted) | 本条提交
20261210-071607-p22-m1-scene-remediation | 2026-12-10 | Phase 22 M1 修复领域推断、单行反引号、空模型校验和推荐上限 | [LOG.md](LOG.md#20261210-071607-p22-m1-scene-remediation) | 定向和全量门禁通过，待复审与用户验收
20261210-084652-p22-m2-route-remediation | 2026-12-10 | Phase 22 M2 修复场景回退、调用证据、审核结论和合入归属 | [LOG.md](LOG.md#20261210-084652-p22-m2-route-remediation) | 定向和全量门禁通过，待复审与用户验收
20261210-092203-p22-m2-route-gate | 2026-12-10 | Phase 22 M2 稳定 CLI 回退回归，补充审核登录失效覆盖 | [LOG.md](LOG.md#20261210-092203-p22-m2-route-gate) | 定向和全量门禁通过，待复审与用户验收
20261210-105506-p22-m2-cli-dispatch | 2026-12-10 | Phase 22 M2 限定场景 CLI 错误转换，恢复阵容兼容行为 | [LOG.md](LOG.md#20261210-105506-p22-m2-cli-dispatch) | 定向和全量门禁通过，待复审与用户验收
20261210-115042-p22-m2-cli-startup | 2026-12-10 | Phase 22 M2 修复场景执行与核心审核的 CLI 启动失败回退 | [LOG.md](LOG.md#20261210-115042-p22-m2-cli-startup) | 定向和全量门禁通过，待复审与用户验收
20261210-131837-p22-m2-cli-recovery | 2026-12-10 | Phase 22 M2 统一 CLI 失败回退，补全审核证据并绑定合入 SHA | [LOG.md](LOG.md#20261210-131837-p22-m2-cli-recovery) | 两项门禁通过，复审发现启动参数错误
20261210-145503-p22-m2-env-startup | 2026-12-10 | Phase 22 M2 回退启动参数错误，补齐精简流程模型断言 | [LOG.md](LOG.md#20261210-145503-p22-m2-env-startup) | 定向和全量门禁通过，待复审与用户验收
20261210-063500-p22-launch | 2026-12-10 | Phase 22 发车（overnight，种子引擎谱系路径，起点 a7d1b68） | [LOG.md:4922](LOG.md#20261210-063500-p22-launch) | 本条提交
20261210-154000-p22-manual-merge | 2026-12-10 | Phase 22 自举 M2 三连退回熔断后完成 M2–M4、独立复核、合入与人工复测 | [LOG.md:4928](LOG.md#20261210-154000-p22-manual-merge) | a63357d 与本条记录
20261210-160000-fix-no-terminal-assistant-reopen | 2026-12-10 | 合入修复分支：消除探测子进程终端闪现与助手重开卡顿 | [LOG.md:4948](LOG.md#20261210-160000-fix-no-terminal-assistant-reopen) | 313294f 与本条记录
20261210-160500-fix-milestone-remediation-display | 2026-12-10 | 修复里程碑修复轮在施工画布与时间线上不可见的问题 | [LOG.md:4956](LOG.md#20261210-160500-fix-milestone-remediation-display) | e37d584 与本条记录
20261210-160600-next-steps-candidates | 2026-12-10 | 下一步分析补充对照 Mira、T3 Code、Orca 的候选项 | [LOG.md:4965](LOG.md#20261210-160600-next-steps-candidates) | 0ff9e13 与本条记录
20261210-162500-p22-readme-closeout | 2026-12-10 | Phase 22 最终收尾：同步中英文 README 场景模式并清理交接文档 | [LOG.md:4970](LOG.md#20261210-162500-p22-readme-closeout) | 3013e0a
20261210-163000-p22-gemini-copy-adopted | 2026-12-10 | 采纳 Gemini 文案顾问两条建议：中文定名「任务分工」、分工表执行列在前 | [LOG.md:4979](LOG.md#20261210-163000-p22-gemini-copy-adopted) | 7114d8b
20261210-165500-p23-rfc-promoted | 2026-12-10 | Phase 23 立项：失败面板人工接手交还与换模型重试（五项取推荐值） | [LOG.md:4987](LOG.md#20261210-165500-p23-rfc-promoted) | 本条提交
20261210-180900-p23-m1-handoff-remediation | 2026-12-10 | Phase 23 M1 修复自动重试草稿保护、交还门禁顺序、批量卸载检查和路径边界 | [LOG.md](LOG.md#20261210-180900-p23-m1-handoff-remediation) | 两项门禁通过，待复审和用户验收
20261210-190811-p23-m1-sync-approval-cleanup | 2026-12-10 | Phase 23 M1 同步审批在回复成功前释放执行锁 | [LOG.md](LOG.md#20261210-190811-p23-m1-sync-approval-cleanup) | 两项门禁通过，待复审和用户验收
20261210-204000-p23-m1-takeover-retry-safety | 2026-12-10 | Phase 23 M1 接手目录保护、重试状态恢复与换模型派发 | [LOG.md](LOG.md#20261210-204000-p23-m1-takeover-retry-safety) | 两项门禁通过，待复审和用户验收
20261210-221508-p23-m1-takeover-resume | 2026-12-10 | Phase 23 M1 构建产物卸载、独立工作树隔离与模型升档恢复 | [LOG.md](LOG.md#20261210-221508-p23-m1-takeover-resume) | 两项门禁通过，待复审和用户验收
20261211-063400-p23-m2-http-remediation | 2026-12-11 | Phase 23 M2 重试草稿保护、事务内恢复准入、换模型就绪刷新 | [LOG.md](LOG.md#20261211-063400-p23-m2-http-remediation) | 两项门禁通过，待复审和用户验收
20261211-080237-p23-m2-handoff-ref | 2026-12-11 | Phase 23 M2 校验并锁定交还提交 | [LOG.md](LOG.md#20261211-080237-p23-m2-handoff-ref) | 两项门禁通过，待复审和用户验收
20261211-114000-p23-merged-and-closed | 2026-12-11 | Phase 23 终审合入与收尾：人工接手交还、换模型重试及 Phase 24–29 交接总计划 | [LOG.md:5066](LOG.md#20261211-114000-p23-merged-and-closed) | 本条提交
20261211-090206-assistant-stream-pacing | 2026-12-11 | 修复助手流式回答的打字机效果：按打字节奏匀速显示 | [LOG.md:5078](LOG.md#20261211-090206-assistant-stream-pacing) | 5ad85fc
20261211-103532-gate-speedup | 2026-12-11 | 门禁提速：git 调用少起一个进程，并行脚本失败立即复核并可提前结束 | [LOG.md:5098](LOG.md#20261211-103532-gate-speedup) | 本条提交
20261210-063300-review-tiers | 2026-12-10 | 评审意见分级：只有真实场景问题才触发返工 | [LOG.md:5133](LOG.md#20261210-063300-review-tiers) | d455392、9213ae5
20261211-121023-review-tiers-merged | 2026-12-11 | 合入评审意见分级分支，并补上与 Phase 22、Phase 23 的衔接 | [LOG.md:5167](LOG.md#20261211-121023-review-tiers-merged) | 本条提交
20261211-121258-p24-rfc-promoted | 2026-12-11 | Phase 24 立项：签收页代码变更审阅与逐行批注（十二项取推荐值，不再自举） | [LOG.md:5195](LOG.md#20261211-121258-p24-rfc-promoted) | 本条提交
20261211-143306-p24-merged | 2026-12-11 | Phase 24 完成：签收页代码变更审阅与逐行批注（宿主直接施工，未自举） | [LOG.md:5212](LOG.md#20261211-143306-p24-merged) | 本条提交
20261211-192111-scene-test-hermetic | 2026-12-11 | 查明并修掉全量回归占满内存的原因：一条测试读了本机配置 | [LOG.md:5244](LOG.md#20261211-192111-scene-test-hermetic) | 本条提交
20261211-194308-p25-rfc-promoted | 2026-12-11 | Phase 25 立项：未运行节点单点改模型与规划后暂停 | [LOG.md:5261](LOG.md#20261211-194308-p25-rfc-promoted) | 本条提交
20261211-194445-audit-fixes | 2026-12-11 | 专项修复 B01–B15，Git、运行恢复、签收、用量与分发 | [LOG.md](LOG.md#20261211-194445-audit-fixes) | 已自测待验收，独立工作树未合入
20261211-201449-audit-integration | 2026-12-11 | 审计修复合入检查，修正实时推送占用 SQLite 文件 | [LOG.md](LOG.md#20261211-201449-audit-integration) | 主分支已合入 685a616，全量通过，待用户验收
20261211-215413-p25-merged | 2026-12-11 | Phase 25 完成：未运行节点单点改模型与规划后暂停 | [LOG.md:5301](LOG.md#20261211-215413-p25-merged) | 本条提交
20261211-222409-p26-rfc-promoted | 2026-12-11 | Phase 26 立项：运行中模型调用的实时输出与阻塞计数 | [LOG.md:5336](LOG.md#20261211-222409-p26-rfc-promoted) | 本条提交
20261211-232051-p26-cloud-takeover | 2026-12-11 | Phase 26 云端接手：后端 M1 与前端 M2 实现完，两处待用户决定，未合入 | [LOG.md:5351](LOG.md#20261211-232051-p26-cloud-takeover) | 已自测待用户验收，未合入 main
20261211-233500-p26-cloud-wiring | 2026-12-11 | Phase 26：引擎接线与快照 decision_blocking 提交，改了五处既有断言（用户已同意） | [LOG.md:5374](LOG.md#20261211-233500-p26-cloud-wiring) | 已自测待用户验收，未合入 main
20261211-233200-p26-cloud-merged | 2026-12-11 | Phase 26 云端实现合入 main（用户决定；Windows、真实样例、走查未做） | [LOG.md:5391](LOG.md#20261211-233200-p26-cloud-merged) | 已合入 main，待本机验证与用户验收
20261212-014300-p26-local-closeout | 2026-12-12 | Phase 26 本机收尾：补齐真实样例、AGY 换行与底坞滚动修复、Windows 全量与走查通过 | [LOG.md:5406](LOG.md#20261212-014300-p26-local-closeout) | 本条提交（已快进合入 main 并推送）
20261212-small-fixes-stream-json-and-anthropic-effort | 2026-12-12 | 两项小修：api.anthropic.com 原生 Messages 思考强度 + Claude/AGY 流式输出前提与默认模板切换 | [LOG.md:5431](LOG.md#20261212-small-fixes-stream-json-and-anthropic-effort) | 本条提交（已快进合入 main 并推送）
20261212-live-model-catalog-refresh | 2026-12-12 | 修复新发布模型（GPT-6.3 Astra 等）不及时刷新：实时 Codex 叠加、官方 /models 探针、场景过滤与前端刷新 | [LOG.md:5451](LOG.md#20261212-live-model-catalog-refresh) | 本条提交（已快进合入 main 并推送）
20261212-p27-rfc-promoted | 2026-12-12 | Phase 27 立项（AI_BOT 试点）、Phase 28 配额调研、旧工作树清理与文档同步 | [LOG.md:5475](LOG.md#20261212-p27-rfc-promoted) | 本条提交（已快进合入 main 并推送）
20261212-p27-worktree-presets | 2026-12-12 | Phase 27（M1+M2）：`[worktree]` 通用预置配置、安全挂载解绑、副本还原事件、PYTHONPATH 优先、探测/保存接口与 Studio 设置 | [LOG.md:5485](LOG.md#20261212-p27-worktree-presets) | 全量门禁通过，分支待确认合入 main（合入后用 AI_BOT 试点）
20261212-p27-pilot-ai-bot | 2026-12-12 | Phase 27 外部真实项目试点（`AI_BOT-Pilot`）：发现并修复 Windows `cmd.exe` 前导正斜杠门禁路径缺陷，Run 2 零干预一次通过并合入 | [LOG.md:5503](LOG.md#20261212-p27-pilot-ai-bot) | 本条提交（含 `gates.py` 修复，已合并推送 `main`）
20261212-p28-rfc-promoted | 2026-12-12 | Phase 28 立项（配额可见性与撞限额停到重置时间）：归档 P27、打 `pre-rfc-p28-20261212`、通过 100/100 RFC 自检并同步文档 | [LOG.md:5517](LOG.md#20261212-p28-rfc-promoted) | 本条提交（已快进合入 `main` 并推送）
20261212-p28-quota-reset | 2026-12-12 | Phase 28（M1+M2）：多厂商配额解析、DSH 误判修复、`max_quota_sleep_sec` 精准休眠唤醒、`billing_exhausted` 快速升级与 Studio 配额展示 | [LOG.md:5525](LOG.md#20261212-p28-quota-reset) | 本条提交（已快进合入 `main` 并推送）
20261212-p29-rfc-promoted | 2026-12-12 | Phase 29 立项（外网访问认证与手机端最小闭环）：归档 P28、打 `pre-rfc-p29-20261212`、通过 100/100 RFC 自检并同步文档 | [LOG.md:5543](LOG.md#20261212-p29-rfc-promoted) | 本条提交（已快进合入 `main` 并推送）
20261212-agy-readonly-no-strict | 2026-12-12 | agy 只读启动去掉 `toolPermission: strict`，修复无人值守读文件被拒（真实 agy 实测读通、写/命令/MCP 仍被拦） | [LOG.md:5550](LOG.md#20261212-agy-readonly-no-strict) | 本条提交
20261212-195708-windows-gates | 2026-12-12 | 修复 Windows 门禁路径、引号与重定向误判，恢复 Python 3.11 导入和 UTF-8 模式下的中文诊断 | [LOG.md](LOG.md#20261212-195708-windows-gates) | 7d4a36c 已自测，待用户验收
20261212-212839-windows-gates-main | 2026-12-12 | Windows 门禁修复合入 main，保留主线及其他会话修改 | [LOG.md](LOG.md#20261212-212839-windows-gates-main) | 合并自测通过，待用户验收
20261212-p29-remote-mobile | 2026-12-12 | Phase 29（M1–M3）：纯标准库 QR 与 SHA-256 扫码鉴权、HTTP/SSE 与桌面权限隔离、桌面配对设置及 `<640px` 单列四卡片移动工作台 | [LOG.md:5584](LOG.md#20261212-p29-remote-mobile) | 本条提交（已快进合入 `main` 并推送）
20261212-214420-assistant-council | 2026-12-12 | 助手借鉴 Claude Duet 的 20 项候选：双模型只读会审与最终方案；记下 Phase 29 合入后仍在的助手接口缺口 | [LOG.md:5601](LOG.md#20261212-214420-assistant-council) | 本条提交，只改文档
20261212-v130-release-and-cleanup | 2026-12-12 | `v1.3.0` 发布文档收口（README/CHANGELOG/ROADMAP/版本号）、刷新 `.bootstrap-runner` 与清理已合入工作树/分支 | [LOG.md:5620](LOG.md#20261212-v130-release-and-cleanup) | 本条提交（已合入 `main` 并打标签 `v1.3.0`）
20261212-readme-homepage-overhaul | 2026-12-12 | GitHub 主页完全重构与图示事实校验：重写中英文 README、重绘 hero/timeline 矢量图并替换 `v1.3.0` 三端实机截图 | [LOG.md:5632](LOG.md#20261212-readme-homepage-overhaul) | 本条提交（已合入 `main` 并推送）
20261212-readme-homepage-review | 2026-12-12 | GitHub 主页复审：修正版本徽章、两处发布日期与自举期数口径，重排快速开始，重画流程图，接口清单收进折叠表 | [LOG.md:5645](LOG.md#20261212-readme-homepage-review) | 本条提交
20261212-230123-assistant-desktop-only | 2026-12-12 | 修掉助手接口绕过桌面专属限制的缺口；记下审查发现的其他远端可达路径 | [LOG.md:5663](LOG.md#20261212-230123-assistant-desktop-only) | 765b6e7、8ad0bd1，全量通过
20261212-studio-overview-reshoot | 2026-12-12 | 重拍施工页截图（替身 CLI 演示运行，放大到节点可读）；三个 Release 已由别处建好 | [LOG.md:5689](LOG.md#20261212-studio-overview-reshoot) | 本条提交
20261212-233258-p29-1-desktop-session-launch | 2026-12-12 | Phase 29.1 立项：桌面会话；按用户要求改用 VibeBaton 自举运行施工 | [LOG.md:5699](LOG.md#20261212-233258-p29-1-desktop-session-launch) | 本条提交，待发车
20261213-003547-m1-desktop-session-gate | 2026-12-13 | M1 监听配置隔离与助手并发测试复修，209 项通过 | [LOG.md](LOG.md#20261213-003547-m1-desktop-session-gate) | 已自测，待用户验收
20261213-005031-m1-desktop-session-contract | 2026-12-13 | M1 修正重新开启时的会话签发、吊销和口令覆盖竞态，214 项通过 | [LOG.md](LOG.md#20261213-005031-m1-desktop-session-contract) | 已自测，待用户验收
20261213-013451-m1-session-write-failure | 2026-12-13 | M1 会话写入失败后保留原状态，验证吊销重试与凭据重载，226 项通过 | [LOG.md](LOG.md#20261213-013451-m1-session-write-failure) | 已自测，待用户验收
20261213-014839-m1-read-only-snapshot | 2026-12-13 | M1 响应快照只读，访问日志省略查询串，231 项通过 | [LOG.md](LOG.md#20261213-014839-m1-read-only-snapshot) | 已自测，待用户验收
20261213-030620-m2-launcher-loopback-port | 2026-12-13 | M2 限制桌面口令仅用于回环地址，启动提示使用实际端口，102 项通过 | [LOG.md](LOG.md#20261213-030620-m2-launcher-loopback-port) | 已自测，待用户验收
20261213-033059-m3-settings-desktop-login | 2026-12-13 | M3 设置页在路由解析前提取桌面口令，保留分组，前端 2830 项通过 | [LOG.md](LOG.md#20261213-033059-m3-settings-desktop-login) | 已自测，待用户验收
20261212-215557-windows-regression-perf | 2026-12-12 | Windows 全量回归并发实测、跨工作树排队、Git 查询减量和时序修复 | [LOG.md](LOG.md#20261212-215557-windows-regression-perf) | 8465939 连续 3 轮通过，中位 18 分 10 秒，已自测待用户验收
20261213-032030-windows-regression-main | 2026-12-13 | Windows 全量回归优化合入主线，验证并发调度、工作树隔离与进程回收 | [LOG.md](LOG.md#20261213-032030-windows-regression-main) | 合并自测通过，待用户验收
20261212-233546-p29-1-run-launch | 2026-12-12 | Phase 29.1 发车（overnight，种子引擎谱系路径）与两次人工接手 | [LOG.md](LOG.md#20261212-233546-p29-1-run-launch) | 见条目
20261213-042112-p29-1-final-review | 2026-12-13 | Phase 29.1 桌面会话终审通过，合入本地 main（未推送） | [LOG.md](LOG.md#20261213-042112-p29-1-final-review) | 见条目
20261213-072022-p30-onboarding-launch | 2026-12-13 | Phase 30「新手上路」立项（DSH 与 DeepSeek 官方密钥，引导第一步通用改进） | [LOG.md](LOG.md#20261213-072022-p30-onboarding-launch) | 见条目
20261213-092100-p30-final-review | 2026-12-13 | Phase 30「新手上路」接管复验、干净环境 DSH 实测与隔离浏览器走查通过 | [LOG.md](LOG.md#20261213-092100-p30-final-review) | `d4ba438` 待快进合入 `main`
20261213-093000-p31-model-defaults-launch | 2026-12-13 | 合入 Phase 30（`b52527d`）并立项 Phase 31「默认模型机制」（VibeBaton 自举施工） | [LOG.md](LOG.md#20261213-093000-p31-model-defaults-launch) | 见条目
20261214-205252-live-model-dock | 2026-12-14 | 施工底栏置顶并高亮运行中的模型，显示并行数量 | [LOG.md](LOG.md#20261214-205252-live-model-dock) | 已自测，待用户验收
20261214-210129-dock-selected | 2026-12-14 | 选中运行项保留蓝色 | [LOG.md](LOG.md#20261214-210129-dock-selected) | 已自测，待用户验收
20261213-105602-p31-m1-gates | 2026-12-13 | Phase 31 M1 修复蓝图编辑解析及场景设置断言 | [LOG.md](LOG.md#20261213-105602-p31-m1-gates) | 已自测，待用户验收
20261213-133013-p31-m1-review | 2026-12-13 | Phase 31 M1 交叉评审确认身份与跨渠道别名 | [LOG.md](LOG.md#20261213-133013-p31-m1-review) | 已自测，待用户验收
20261213-145427-p31-m1-presets | 2026-12-13 | Phase 31 M1 外部预设保留目录外型号 | [LOG.md](LOG.md#20261213-145427-p31-m1-presets) | 已自测，待用户验收
20261214-055227-p31-m2-review | 2026-12-14 | Phase 31 M2 发车升级事件、混合选择与设置写入 | [LOG.md](LOG.md#20261214-055227-p31-m2-review) | 已自测，待用户验收
20261214-070428-p31-m2-toml | 2026-12-14 | Phase 31 M2 父表、三引号备用与 Claude 旧型号升级 | [LOG.md](LOG.md#20261214-070428-p31-m2-toml) | 已自测，待用户验收
20261214-090112-p31-m2-dotted | 2026-12-14 | Phase 31 M2 点分角色键升级 | [LOG.md](LOG.md#20261214-090112-p31-m2-dotted) | 已自测，待用户验收
20261214-180656-p31-m3-gates | 2026-12-14 | Phase 31 M3 首次确认与设置回归 | [LOG.md](LOG.md#20261214-180656-p31-m3-gates) | 已自测，待用户验收
20261214-191023-p31-m3-remediation | 2026-12-14 | Phase 31 M3 发车确认复审修复 | [LOG.md](LOG.md#20261214-191023-p31-m3-remediation) | 已自测，待用户验收
20261214-201131-p31-m3-async | 2026-12-14 | M3 更换期间的绑定建议与手工发车后的首次状态 | [LOG.md](LOG.md#20261214-201131-p31-m3-async) | 已自测，待用户验收
20261214-205230-p31-m3-reopen | 2026-12-14 | M3 确认卡重开与手工阵容 | [LOG.md](LOG.md#20261214-205230-p31-m3-reopen) | 已自测，待用户验收
20261214-234103-p31-m3-viewport | 2026-12-14 | M3 移动视图下保存场景与英文提醒 | [LOG.md](LOG.md#20261214-234103-p31-m3-viewport) | 已自测，待用户验收
20261215-013650-p31-m3-seats | 2026-12-15 | M3 首次推荐过滤与交叉评审新席位 | [LOG.md](LOG.md#20261215-013650-p31-m3-seats) | 已自测，待用户验收
20261215-042751-p31-m3-retry | 2026-12-15 | M3 项目写入后在原确认卡重试场景保存 | [LOG.md](LOG.md#20261215-042751-p31-m3-retry) | 已自测，待用户验收
20261215-131411-p31-m3-catalog | 2026-12-15 | M3 确认卡打开前刷新完成时同步角色和专家强度 | [LOG.md](LOG.md#20261215-131411-p31-m3-catalog) | 已自测，待用户验收
20261215-155300-p31-final-review | 2026-12-15 | Phase 31「默认模型机制」L0 终审、目录同步与 OpenCode 合并修复、全量回归与隔离浏览器走查通过并合入 main | [LOG.md](LOG.md#20261215-155300-p31-final-review) | 已自测终审并快进合入 `main`
20261215-094348-assistant-redesign | 2026-12-15 | Studio 助手界面、上下文压缩、遥测与配额 | [LOG.md](LOG.md#20261215-094348-assistant-redesign) | 当时受基线失败阻塞，已由 [后续修复](LOG.md#20261215-162843-assistant-integration) 合入
20261215-162843-assistant-integration | 2026-12-15 | 修复测试与类型错误，验证助手及 Studio 主工作区更新 | [LOG.md](LOG.md#20261215-162843-assistant-integration) | 已合入本地主工作区并更新 Studio，已自测，待用户验收
20261215-203720-assistant-live | 2026-12-15 | 真实助手三轮临时对话和压缩，长编号修复 | [LOG.md](LOG.md#20261215-203720-assistant-live) | 已自测，待用户验收
20261215-205007-empty-motion | 2026-12-15 | 恢复始终开启下的助手接力动画 | [LOG.md](LOG.md#20261215-205007-empty-motion) | 已自测，待用户验收
20261215-205944-assistant-loading-efforts | 2026-12-15 | 等待动效、恢复模型支持的思考档位，7860 桌面复验 | [LOG.md](LOG.md#20261215-205944-assistant-loading-efforts) | 已自测，待用户验收
20261216-042648-high-max | 2026-12-16 | 高档和 Max 同题实测、补齐双语 Max 说明 | [LOG.md](LOG.md#20261216-042648-high-max) | 已自测，待用户验收
20261216-063810-engineering-lessons | 2026-12-16 | 全局经验检索规则、标准库脚本与 VibeBaton 70 条经验索引 | [LOG.md](LOG.md#20261216-063810-engineering-lessons) | 已自测，待用户验收
20261216-065043-lessons-integration | 2026-12-16 | 经验库与检索工具 354c9e2 已快进合入本地 main，保留并行工作，未推送 | [LOG.md](LOG.md#20261216-065043-lessons-integration) | 已自测，待用户验收
20261214-044620-p32-v02-approved | 2026-12-14 | 自动升级与专精修复 v0.2 定稿 | [LOG.md](LOG.md#20261214-044620-p32-v02-approved) | 用户确认规范
20261215-155900-p32-launch | 2026-12-15 | Phase 31 合入后复核并立项 Phase 32，隔离复现审核缺陷与基线失败 | [LOG.md](LOG.md#20261215-155900-p32-launch) | 施工中
20261215-164029-p32-m1-store | 2026-12-15 | Phase 32 M1 问题历史、版本隔离、基线差异与 SQLite 事务验证 | [LOG.md](LOG.md#20261215-164029-p32-m1-store) | 已自测，待用户验收
20261215-174100-p32-m1-isolation | 2026-12-15 | M1 面板阵容和测试凭据隔离 | [LOG.md](LOG.md#20261215-174100-p32-m1-isolation) | 已自测，待用户验收
20261215-182752-p32-m1-review | 2026-12-15 | M1 候选绑定、过期回包与历史验证轮 | [LOG.md](LOG.md#20261215-182752-p32-m1-review) | 已自测，待用户验收
20261215-190634-p32-m1-replay | 2026-12-15 | Phase 32 M1 返修结果重放修正 | [LOG.md](LOG.md#20261215-190634-p32-m1-replay) | 已自测，待自举复审
20261215-201116-p32-m2-review | 2026-12-15 | Phase 32 M2 四类审核、一次补正、重审待办与原子核销 | [LOG.md](LOG.md#20261215-201116-p32-m2-review) | 已自测，待用户验收
20261215-204337-p32-m2-fix1 | 2026-12-15 | M2 首次复审七项修正及门禁 | [LOG.md](LOG.md#20261215-204337-p32-m2-fix1) | 已自测，待复审
20261215-230100-p32-m2-fix2 | 2026-12-15 | M2 重复键、补正席位、原文证据、角色异常与冻结章节 | [LOG.md](LOG.md#20261215-230100-p32-m2-fix2) | 已自测，待复审
20261216-022741-p32-m2-fix3 | 2026-12-16 | M2 嵌套条款、异常回复、批处理计量、补正模板和范围挂账 | [LOG.md](LOG.md#20261216-022741-p32-m2-fix3) | 已自测，待复审
20261216-045416-p32-m2-fix4 | 2026-12-16 | M2 旧审批、行内条款、备用冷却、模板计量与补正 | [LOG.md](LOG.md#20261216-045416-p32-m2-fix4) | 已自测，待集成门禁与复审
20261216-061916-p32-m2-handoff | 2026-12-16 | Phase 32 M2 审核恢复、范围复核及返修提速实测 | [LOG.md](LOG.md#20261216-061916-p32-m2-handoff) | 已自测，待自举复审
20261216-074706-p32-m2-fix5 | 2026-12-16 | M2 完整回执、审核派发与恢复、模板预检和复审材料 | [LOG.md](LOG.md#20261216-074706-p32-m2-fix5) | 已自测，待集成门禁与复审
20261216-091246-p32-m2-fix6 | 2026-12-16 | M2 计划和增量核验、审核写入检查、备用计量与登录决定绑定 | [LOG.md](LOG.md#20261216-091246-p32-m2-fix6) | 已自测，待集成门禁与复审
20261216-104022-p32-review-host | 2026-12-16 | M2 累计返修接管与验证 | [LOG.md](LOG.md#20261216-104022-p32-review-host) | 已自测，待自举复审
20261216-113725-p32-m2-review-trust | 2026-12-16 | M2 宿主复核审核依据、权限及传输失败 | [LOG.md](LOG.md#20261216-113725-p32-m2-review-trust) | 已自测，待自举复审
20261216-123442-p32-m2-evidence | 2026-12-16 | M2 宿主收紧审核依据与失败终态判定 | [LOG.md](LOG.md#20261216-123442-p32-m2-evidence) | 已自测，待自举复审
20261216-133528-p32-m2-transport | 2026-12-16 | M2 宿主验证新旧审核协议与传输故障 | [LOG.md](LOG.md#20261216-133528-p32-m2-transport) | 已自测，待自举复审
20261216-143255-p32-m2-envelope | 2026-12-16 | M2 直接接管审核正文与传输封装的边界 | [LOG.md](LOG.md#20261216-143255-p32-m2-envelope) | 已自测，待自举复审
20261216-152653-p32-m2-terminal | 2026-12-16 | M2 宿主补齐审核终态与旧报告兼容 | [LOG.md](LOG.md#20261216-152653-p32-m2-terminal) | 已自测，待自举复审
20261216-162337-p32-m2-stream | 2026-12-16 | M2 交还前核对末回合、截断和计量 | [LOG.md](LOG.md#20261216-162337-p32-m2-stream) | 已自测，待自举复审
20261216-172513-p32-m2-traces | 2026-12-16 | M2 宿主统一终态、正文与费用记录 | [LOG.md](LOG.md#20261216-172513-p32-m2-traces) | 已自测，待自举复审
20261216-182241-p32-m2-review-plan | 2026-12-16 | 第 16 次打回后接管与自举提速方案 | [LOG.md](LOG.md#20261216-182241-p32-m2-review-plan) | 已自测，待自举复审
20261216-225920-micro-source | 2026-12-16 | M2 审核正文来源与终态组合回归 | [LOG.md](LOG.md#20261216-225920-micro-source) | 已定向自测，待原运行核销
20261216-231411-m2-owner-proof | 2026-12-16 | M2 事件 591 七项接管修复 | [LOG.md](LOG.md#20261216-231411-m2-owner-proof) | 已定向验证，待原验收命令及核验
20261217-043825-m2-host-closure | 2026-12-17 | M2 宿主接管输入边界、计量与章节识别 | [LOG.md](LOG.md#20261217-043825-m2-host-closure) | 已自测，待独立核验
20261217-044759-m2-transport | 2026-12-17 | M2 校验彩色警告、纯文本故障与结构化诊断 | [LOG.md](LOG.md#20261217-044759-m2-transport) | 宿主自测通过，待签收
20261217-045610-m2-quota-proof | 2026-12-17 | M2 请求编号、支出限制与可靠冷却复验 | [LOG.md](LOG.md#20261217-045610-m2-quota-proof) | 定向验证通过
20261217-050255-m2-wait | 2026-12-17 | M2 保留可靠冷却时间 | [LOG.md](LOG.md#20261217-050255-m2-wait) | 定向核验通过
20261217-050804-duration-label | 2026-12-17 | M2 时长数字与限流信号隔离 | [LOG.md](LOG.md#20261217-050804-duration-label) | 已自测，待独立核定
20261217-064800-m3-routing | 2026-12-17 | M3 路由、派发复核、授权和实际调用计量 | [LOG.md](LOG.md#20261217-064800-m3-routing) | 已自测，待用户验收
20261217-071620-m3-remediation | 2026-12-17 | M3 复审修复，授权、回归证明、冷却及核销，定向 82 项通过 | [LOG.md](LOG.md#20261217-071620-m3-remediation) | 已自测，待引擎门禁和用户验收
20261217-073841-m3-dispatch | 2026-12-17 | M3 第二次复审修复 12 项，授权、派发计量、证据及旧版隔离，定向 96 项通过 | [LOG.md](LOG.md#20261217-073841-m3-dispatch) | 已自测，待引擎门禁和用户验收
20261217-080155-m3-owner | 2026-12-17 | M3 两轮后接管派发授权与未启动计量 | [LOG.md](LOG.md#20261217-080155-m3-owner) | 已定向自测，待独立核销
20261217-081823-m3-authority | 2026-12-17 | M3 生效锁、重试阶梯及启动失败计量 | [LOG.md](LOG.md#20261217-081823-m3-authority) | 已定向自测，待独立核销
20261217-083415-m3-host-seal | 2026-12-17 | M3 机械回退、因果证据与未启动占额 | [LOG.md](LOG.md#20261217-083415-m3-host-seal) | 已定向自测，待独立核销
20261217-091350-m3-contract | 2026-12-17 | M3 持久化计数与机械自愈契约对照 | [LOG.md](LOG.md#20261217-091350-m3-contract) | 已定向自测，待独立核销
20261217-105705-m4-scope | 2026-12-17 | M4 专项返修、候选封存与隔离验证 | [LOG.md](LOG.md#20261217-105705-m4-scope) | 57 项通过，待引擎门禁和用户验收
20261217-113006-m4-remediation | 2026-12-17 | M4 复审修复，验证回执、路径授权、增量与自愈 | [LOG.md](LOG.md#20261217-113006-m4-remediation) | 69 项通过，待引擎门禁和用户验收
20261217-115201-m4-gate-recheck | 2026-12-17 | M4 零测试、同名方法和门禁补正 | [LOG.md](LOG.md#20261217-115201-m4-gate-recheck) | 旧审核夹具受阻，待验收
20261217-121429-m4-receipts | 2026-12-17 | M4 旧测试夹具迁移和门禁接口复验 | [LOG.md](LOG.md#20261217-121429-m4-receipts) | 已定向自测，待独立核销
20261217-124108-m4-host | 2026-12-17 | M4 授权来源、自愈目标、验收原文与跨方法检查 | [LOG.md](LOG.md#20261217-124108-m4-host) | 已定向自测，待独立核销
20261217-125742-m4-final-delta | 2026-12-17 | M4 撤销交付与 TypeScript 方法边界 | [LOG.md](LOG.md#20261217-125742-m4-final-delta) | 已定向自测，待独立核销
20261217-170143-m5-merge | 2026-12-17 | M5 接管、返修、三条合入路径与签收守卫 | [LOG.md](LOG.md#20261217-170143-m5-merge) | 已定向自测，待集成门禁和用户验收
20261217-181050-m5-scene | 2026-12-17 | M5 旧场景按门禁提交合入，保留 v1 源引用校验 | [LOG.md](LOG.md#20261217-181050-m5-scene) | 已定向自测，待引擎门禁和用户验收
20261217-204135-m5-receipt | 2026-12-17 | M5 接管旧交付和计量撤销夹具 | [LOG.md](LOG.md#20261217-204135-m5-receipt) | 已定向自测，待独立核销
20261217-214003-m5-host-guards | 2026-12-17 | M5 返工额度封顶后宿主处理合入保护、派发验证和审核等待 | [LOG.md](LOG.md#20261217-214003-m5-host-guards) | 进行中
20261217-221247-m5-owner-verification | 2026-12-17 | M5 接管修复 16 项审查发现并通过 201 项组合验证 | [LOG.md](LOG.md#20261217-221247-m5-owner-verification) | 已定向自测，待独立核销
20261217-225324-m5-routing-worktrees | 2026-12-17 | M5 迁移路由样例到真实 Git 目录，恢复核对全部 17 项 | [LOG.md](LOG.md#20261217-225324-m5-routing-worktrees) | 已定向自测，待独立核销
20261217-230448-m5-live-bindings | 2026-12-17 | M5 处理并行批准后的版本失效与模型短暂冷却 | [LOG.md](LOG.md#20261217-230448-m5-live-bindings) | 已定向自测，待独立核销
20261217-231812-m5-cooldown-lock | 2026-12-17 | M5 在冷却唤醒和登记时重查同一有效执行目标 | [LOG.md](LOG.md#20261217-231812-m5-cooldown-lock) | 已定向自测，待独立核销
20261217-232829-m5-admission-races | 2026-12-17 | M5 用 18 项时序对照验证额度与改选的事务边界 | [LOG.md](LOG.md#20261217-232829-m5-admission-races) | 已定向自测，待独立核销
20261217-234307-m5-effective-queue | 2026-12-17 | M5 清理改选前失效备用，认证等待只指向实际提供方 | [LOG.md](LOG.md#20261217-234307-m5-effective-queue) | 已定向自测，待独立核销
20261218-0500-m6-recovery-entry | 2026-12-18 | M6 统一任务恢复入口、限额守卫与跨阶段验证，汇总 M6 | [LOG.md](LOG.md#20261218-0500-m6-recovery-entry) | 已定向自测，待引擎门禁和独立核销
20261218-0730-m6-auto-apply-hold | 2026-12-18 | M6 诊断遇未决决定交由存储层拦截，修复 T05/T08 守卫冲突 | [LOG.md](LOG.md#20261218-0730-m6-auto-apply-hold) | 已定向自测，待引擎门禁和独立核销
20261218-063357-m6-host-retry-admission | 2026-12-18 | M6 宿主接管，修复调度恢复、授权、周期和调用计量 | [LOG.md](LOG.md#20261218-063357-m6-host-retry-admission) | 宿主处理中，尚未交还
20261218-065158-m6-host-recovery-receipts | 2026-12-18 | M6 以 Git 回执恢复中断并核验人工交还的每个节点 | [LOG.md](LOG.md#20261218-065158-m6-host-recovery-receipts) | 宿主处理中，尚未交还
20261218-071856-m6-host-integration-boundaries | 2026-12-18 | M6 补齐旧周期交还、审批并发与检出缺失的集成路径 | [LOG.md](LOG.md#20261218-071856-m6-host-integration-boundaries) | 已分组自测，待完整门禁及独立核销
20261218-083338-m6-host-closed-outputs | 2026-12-18 | M6 核销后追加的 7 个断点和交还场景 | [LOG.md](LOG.md#20261218-083338-m6-host-closed-outputs) | 已定向自测，待独立签收和全部门禁
20261218-091604-m6-host-recovery-signoff | 2026-12-18 | M6 宿主签收前修复四条阻断路径 | [LOG.md](LOG.md#20261218-091604-m6-host-recovery-signoff) | 已定向自测，待独立核验及正式门禁
20261218-092337-m6-retry-identity | 2026-12-18 | 修复连续明确重试后失去原审核依据的阻断 | [LOG.md](LOG.md#20261218-092337-m6-retry-identity) | 已定向自测，待原项签收
20261218-142000-m7-walkthrough | 2026-12-18 | M7 四条离线走查、库副本回退、AC01–AC38 对照 | [LOG.md](LOG.md#20261218-142000-m7-walkthrough) | 定向 4/4，战报和交还界面待修，待引擎门禁及用户验收
20261218-153900-m7-gate0-repair | 2026-12-18 | M7 gate-0：新版契约默认启用后六个模块的旧样本与断言同步 | [LOG.md](LOG.md#20261218-153900-m7-gate0-repair) | 定向 16 模块通过（1 FLAKY），待引擎门禁
20261218-163000-m7-fix3 | 2026-12-18 | M7 终审三项阻断：失败恢复与签收接线、v1 战报打回数、场景执行授权 | [LOG.md](LOG.md#20261218-163000-m7-fix3) | 定向通过，待引擎门禁与宿主复验
20261218-171939-m7-repair-rounds | 2026-12-18 | M7 人工交还按实际派发显示轮次和停止原因，双语面板 41 项和隔离浏览器通过 | [LOG.md](LOG.md#20261218-171939-m7-repair-rounds) | 定向已过，待审核与用户验收
20261218-191335-m7-gate-1549 | 2026-12-18 | M7 审核门禁 1549 的三个测试夹具，五条最终失败用例已通过 | [LOG.md](LOG.md#20261218-191335-m7-gate-1549) | 待独审和全量门禁
20261218-213933-m7-gate-1577 | 2026-12-18 | M7 审核门禁 1577，限流与通知继续走新版，手工样本明确来源，33 项定向通过 | [LOG.md](LOG.md#20261218-213933-m7-gate-1577) | 待独审及全量门禁
20261219-000045-m7-gate-1602 | 2026-12-19 | M7 手工待签收样本和工作树预设，22 例已定向通过 | [LOG.md](LOG.md#20261219-000045-m7-gate-1602) | 待独审及全量门禁
20261219-003751-m7-wsl-fixtures | 2026-12-19 | WSL2 278 个模块一次收集失败，26 个具名例与 14 个审批模块定向通过 | [LOG.md](LOG.md#20261219-003751-m7-wsl-fixtures) | 待独审及正式门禁
20261219-010640-m7-cross-platform-mount | 2026-12-19 | 合并冲突共享链接仅改临时样本，保留 73 处断言，双端各 4 例首跑通过 | [LOG.md](LOG.md#20261219-010640-m7-cross-platform-mount) | 待独审及正式门禁
20261219-012055-m7-guided-loop | 2026-12-19 | 向导启动预览四例复现，补工作区和顺序校验，定向 278 例通过 | [LOG.md](LOG.md#20261219-012055-m7-guided-loop) | 待独审及正式门禁
20261219-032000-p32-closeout | 2026-12-19 | Phase 32 收口：拆分超长生产文件，体量检查通过，全量 4139 例与基线逐条一致 | [LOG.md](LOG.md#20261219-032000-p32-closeout) | d4a8e4da
20261219-041500-p32-closeout-lessons | 2026-12-19 | Phase 32 收口经验入库：TEST-009 拆分模块的测试替换、TEST-010 全量接续与回执复用 | [LOG.md](LOG.md#20261219-041500-p32-closeout-lessons) | c02bb50e
20261219-004048-design-baseline | 2026-12-19 | 三方会审设计文档入库、执行计划按决议改写、决议事实更正，仅文档 | [LOG.md](LOG.md#20261219-004048-design-baseline) | 已自测，待用户验收
20261219-012228-design-decisions | 2026-12-19 | 用户逐条拍板 15 项审计待定事项并写入设计文档，仅文档 | [LOG.md](LOG.md#20261219-012228-design-decisions) | 已记录，待用户验收
20261219-012652-budget-confirmed | 2026-12-19 | 用户知悉更正后确认功能期预算保持净增不超过 0，仅文档 | [LOG.md](LOG.md#20261219-012652-budget-confirmed) | 已记录
20261219-013517-size-budget-gate | 2026-12-19 | 代码量自动检查脚本 size_budget.py 与 9 项测试 | [LOG.md](LOG.md#20261219-013517-size-budget-gate) | 已自测，待用户验收
20261219-020322-p32-closeout-handoff | 2026-12-19 | Phase 32 合入前收口的拍板与交接文件，仅文档 | [LOG.md](LOG.md#20261219-020322-p32-closeout-handoff) | 已交接，待其他会话施工
20261219-033303-p32-host-review | 2026-12-19 | 收口、模块首导修复与体量门禁已在独立工作树集成，复用 M7 和收口全量回执 | [LOG.md](LOG.md#20261219-033303-p32-host-review) | 已自测，继续 Step 0
20261219-003936-p32-wsl-compare | 2026-12-19 | M7 原始回归对照与同机 WSL2 试验 | [LOG.md](LOG.md#20261219-003936-p32-wsl-compare) | 进行中
20261219-014110-wsl-milestone | 2026-12-19 | 同一审核提交的双平台回归与逐用例核对 | [LOG.md](LOG.md#20261219-014110-wsl-milestone) | 已自测，待用户验收
20261219-030726-wsl-independent | 2026-12-19 | WSL2 独立分支全量与自举里程碑入口 | [LOG.md](LOG.md#20261219-030726-wsl-independent) | 已自测，待用户验收
20261219-031358-wsl-closeout | 2026-12-19 | 收口会话使用通用入口完成独立回归，与基线逐例对齐 | [LOG.md](LOG.md#20261219-031358-wsl-closeout) | 已自测，待用户验收
20261219-035450-p32-step0-integration | 2026-12-19 | 归档助手、解决冲突并验证额度隔离、焦点、OpenCode Go 及提速入口，保留工作区无关改动 | [LOG.md](LOG.md#20261219-035450-p32-step0-integration) | 已自测，待主线快进
20261219-035905-p32-local-main | 2026-12-19 | 先引入含收口和双平台工具的候选，再合入经验库，核验 73 条索引与 20 个保留文件 | [LOG.md](LOG.md#20261219-035905-p32-local-main) | 本地已合入，未推送
20261219-041215-default-regression | 2026-12-19 | 全量提速默认路由与设备高级开关 | [LOG.md](LOG.md#20261219-041215-default-regression) | 已自测，待用户验收
20261219-050817-agents-regression | 2026-12-19 | 明确 AI 全量必须走加速入口，保留定向测试与设备选择 | [LOG.md](LOG.md#20261219-050817-agents-regression) | 已自测，待用户验收
20261219-072813-regression-policy | 2026-12-19 | 全量统一执行与门禁回执校验 | [LOG.md](LOG.md#20261219-072813-regression-policy) | 已自测，待用户验收
20261219-075824-studio-startup | 2026-12-19 | 桌面启动本地版本校验、加速偏好和四层防护自检 | [LOG.md](LOG.md#20261219-075824-studio-startup) | 已自测，待用户验收
20261219-120000-p33-launch | 2026-12-19 | 立项 Phase 33：无人值守模式与速赢批删减（暂不发车） | [LOG.md](LOG.md#20261219-120000-p33-launch) | 已立项，待发车
20261219-125510-p33-canvas-model | 2026-12-19 | 画布按改派和实际调用显示模型 | [LOG.md](LOG.md#20261219-125510-p33-canvas-model) | 已自测，等候画面验收
20261219-213110-studio-opencode-live | 2026-12-19 | Studio 显示 OpenCode CLI 正文、工具状态和后台等待 | [LOG.md](LOG.md#20261219-213110-studio-opencode-live) | 独立分支已自测，待加载和用户验收
20261219-215855-regression-progress | 2026-12-19 | 并行测试按首轮结果递增编号，复核不重复计数 | [LOG.md](LOG.md#20261219-215855-regression-progress) | 独立分支已自测，待合入
20261219-222155-live-cli-transport | 2026-12-19 | Studio 内置 CLI 过程事件与助手最终答复 | [LOG.md](LOG.md#20261219-222155-live-cli-transport) | 独立分支已自测，待加载和用户验收
20261219-222400-p33-opencode-worker | 2026-12-19 | OpenCode Go 执行命令预检与启动一致 | [LOG.md](LOG.md#20261219-222400-p33-opencode-worker) | 已自测，待用户验收
20261219-223642-p33-gate-live | 2026-12-19 | Studio 对运行中的旧版门禁按完成顺序显示进度 | [LOG.md](LOG.md#20261219-223642-p33-gate-live) | 已加载 7860，待用户验收
20261219-232735-p33-claude-notices | 2026-12-19 | Claude 审核通知与最终判定分离 | [LOG.md](LOG.md#20261219-232735-p33-claude-notices) | 独立分支已自测，待合入
20261219-234100-p33-final | 2026-12-19 | Phase 33 五项里程碑终审与 Studio 修复集成 | [LOG.md](LOG.md#20261219-234100-p33-final) | 已终审，待用户验收
20261220-033808-wsl-targets | 2026-12-20 | 全项目定向验证共用 WSL2 加速策略 | [LOG.md](LOG.md#20261220-033808-wsl-targets) | 进行中
20261220-050000-studio-delivery-authorization | 2026-12-20 | 用户确认合并范围与仅此一次的代码量预算 | [LOG.md](LOG.md#20261220-050000-studio-delivery-authorization) | 进行中
20261219-111241-studio-recovery-plan | 2026-12-19 | Studio 统一修复窗口与排期建议 | [LOG.md](LOG.md#20261219-111241-studio-recovery-plan) | 独立草案待评审
20261219-111354-studio-recovery-order | 2026-12-19 | 统一修复窗口将在 Phase 33 合入后独立交付 | [LOG.md](LOG.md#20261219-111354-studio-recovery-order) | 顺序已确认，待 Phase 33 合入
20261219-111920-studio-ux | 2026-12-19 | Studio 七项易用性建议及验收和回退 | [LOG.md](LOG.md#20261219-111920-studio-ux) | 只读核对，待评审
20261219-112050-studio-recovery-count | 2026-12-19 | 人工交还后的累计派修次数 | [LOG.md](LOG.md#20261219-112050-studio-recovery-count) | 只读核对，待评审
20261219-112905-studio-ux-acceptance | 2026-12-19 | 细化首批七项的插入点、验收和回退 | [LOG.md](LOG.md#20261219-112905-studio-ux-acceptance) | 只读核对，待评审
20261219-113354-studio-pause | 2026-12-19 | Studio 暂停期间显示在途审核的建议 | [LOG.md](LOG.md#20261219-113354-studio-pause) | 只读核对，待评审
20261220-000013-recovery-launch | 2026-12-20 | Phase 33 合入后单独交付统一修复窗口 | [LOG.md](LOG.md#20261220-000013-recovery-launch) | 进行中
20261220-041635-recovery-evidence | 2026-12-20 | 统一修复窗口的五道门禁与宿主实测 | [LOG.md](LOG.md#20261220-041635-recovery-evidence) | 已自测，待独立审核及最终合入
20261220-045200-recovery-signoff | 2026-12-20 | 统一修复窗口独立审核与正式签收 | [LOG.md](LOG.md#20261220-045200-recovery-signoff) | 已自测，待用户验收
20261220-052200-studio-wsl-signoff | 2026-12-20 | 统一修复窗口、Python 加速与审核重试判定联合签收 | [LOG.md](LOG.md#20261220-052200-studio-wsl-signoff) | 已自测，待用户验收
20261220-093000-pre-p34-security-glossary | 2026-12-20 | 前置修补期：SAFE-002 恢复写入桌面限制、UI-003 晨报游标工作区核验与 229 条术语正文按需读取 | [LOG.md](LOG.md#20261220-093000-pre-p34-security-glossary) | 已终审，待合入推送
20261220-114200-phase34a-notify-inbox | 2026-12-20 | Phase 34a：失败通知后置、零依赖安静时段、#03 手机签收、#05 定位协议、收件箱/晨报合一与 #09 在途审核 | [LOG.md](LOG.md#20261220-114200-phase34a-notify-inbox) | 已终审，待合入推送
20261220-121500-phase34b-run-queries-chat | 2026-12-20 | Phase 34b：共享只读查询层、四态分诊、get_run_facts、拔除 DOM 爬虫、运行级对话、3 套配方与非默认「先给结论」 | [LOG.md](LOG.md#20261220-121500-phase34b-run-queries-chat) | 已终审，准备合入推送
20261220-124200-phase34c-controlled-cards | 2026-12-20 | Phase 34c：无 handler 锁内助手、显式 local_desktop、受控决策卡（排除 /finalize）、受控恢复卡与远端桌面守卫 | [LOG.md](LOG.md#20261220-124200-phase34c-controlled-cards) | 已终审，准备合入推送
20261220-180000-fix-review-parts-win-acl | 2026-12-20 | 修复 Windows 下 review_parts.py 使用 mkdtemp 剥离继承 ACL 导致沙箱审校拒绝访问；新增 Windows icacls 回归与 WIN-015 经验 | [LOG.md](LOG.md#20261220-180000-fix-review-parts-win-acl) | 已合入并推送（ac26ade3 全量回归通过）
20261221-055000-fix-agy-readonly-review | 2026-12-21 | 修复 agy_sub 只读审查模式拒绝 shell 命令导致空响应（审查模板禁 shell、新增单测与 CLI-006 经验，实测无 denied_actions） | [LOG.md](LOG.md#20261221-055000-fix-agy-readonly-review) | 已合入并推送（含 2ee37453 基线修复，fa9c0236 全量通过）
20261221-061800-claude-local-review-parts | 2026-12-21 | 扩展 review_parts.local_lineup() 支持 claude -p --permission-mode plan 本地只读分片 | [LOG.md](LOG.md#20261221-061800-claude-local-review-parts) | 已合入并推送（7f34de02 全量回归通过）
20261221-060506-m1-acl-output | 2026-12-21 | M1 Windows ACL 本地化输出回归 | [LOG.md](LOG.md#20261221-060506-m1-acl-output) | 待登记门禁重跑
20261221-070017-m2-escape | 2026-12-21 | M2 嵌套确认框 Escape 只关闭一层 | [LOG.md](LOG.md#20261221-070017-m2-escape) | 待登记门禁重跑
20261221-075000-step2-ui-p0-p1a-closeout | 2026-12-21 | Step 2（UI-P0 精简底座 + UI-P1a 深链协议）交付：M1/M2 自举通过，M3 完整整合 T3.1a/T3.1b(Opus)/T3.2 并完成去重收口，Fable PASS_WITH_NOTES，全量 4,559/4,559 通过 | [LOG.md](LOG.md#20261221-075000-step2-ui-p0-p1a-closeout) | 已合入并推送
| 20261221-172600-phase35a-closeout | 2026-12-21 | Phase 35a 收官：渠道窗口隔离、canonical_model_key 下沉、TOML 锁内收敛、终态 providers 卡片页 | [LOG.md](LOG.md#20261221-172600-phase35a-closeout) | 已验·待主工作区合入（`origin/feat/phase35a`） |
20261221-182800-phase35b-closeout | 2026-12-21 | Phase 35b 收官：统一 ModelPicker、9 处选择器迁移、#06 完整换型影响预览与防静默落盘 | [LOG.md](LOG.md#20261221-182800-phase35b-closeout) | 已验·待主工作区合入（`origin/feat/phase35b`）
20261221-132128-m2-launch-remediation | 2026-12-21 | UI-P2 M2 发车与配置浮层回归修复 | [LOG.md](LOG.md#20261221-132128-m2-launch-remediation) | 前端已自测，待审核节点 Python 全量和用户验收
20261221-134100-step4-ui-p2-closeout | 2026-12-21 | Step 4（UI-P2 蓝图发车面外壳定型）收官：Sheet/ActionDock/launchReadiness、发车确认模态与预留钩子③、内联 SceneModeOffer 与 Phase 35b 4 项收口，双异族终审 B1-B5 全部修毕，全量 3,565 前端 + 4,608 Python 通过 | [LOG.md](LOG.md#20261221-134100-step4-ui-p2-closeout) | 已合入并推送
20261221-144217-p35-m1-remediation | 2026-12-21 | Phase 35 M1 费用锁与旧事件兼容修复 | [LOG.md](LOG.md#20261221-144217-p35-m1-remediation) | 待审核节点复验
20261221-154100-p35-m2-remediation | 2026-12-21 | Phase 35 M2 配额收敛与体量修复，六道门禁本地通过 | [LOG.md](LOG.md#20261221-154100-p35-m2-remediation) | 待审核节点复验
20261221-154824-p35-m2-contract | 2026-12-21 | M2 恢复配额输入契约，六条本地检查通过 | [LOG.md](LOG.md#20261221-154824-p35-m2-contract) | 待补登记 Python 门禁并复审
20261221-162200-step5-phase35-closeout | 2026-12-21 | Step 5（Phase 35 多渠道备用、三域配额与费用锁）收官：dispatch_policy.py + subscription_only + 预留钩子④ candidate_predicate、三域隔离 lib/providerQuota.ts、ProjectPricing Sheet 与 ModelPicker 排序建议，双异族终审 B1-B5 全部闭环 | [LOG.md](LOG.md#20261221-162200-step5-phase35-closeout) | 已验，准备合入推送
20261221-1915-step6-phase36-review-separation | 2026-12-21 | Step 6（Phase 36 `review_separation` 异构审核职责分离）自举交付、双模型 L0 终审与 B1–B9 收口 | [LOG.md](LOG.md#20261221-1915-step6-phase36-review-separation) | 已验收待合入
20261221-204018-model-picker-groups | 2026-12-21 | 模型选择器分组标题重做：加粗吸顶、组间分隔、数据去向移到右侧 | [LOG.md](LOG.md#20261221-204018-model-picker-groups) | e76383c3
20261221-205500-step6-5-engine-hardening | 2026-12-21 | Step 6.5：自举引擎并发恢复与交付链校验、ReviewParts read_receipt 异构分片审核（Claude+agy 真机通过）、夹具瘦身（净减 ~2,300 行）与 clean_worktrees.py | [LOG.md](LOG.md#20261221-205500-step6-5-engine-hardening) | 待全量回归与合入
20261221-223000-step7-ui-p1b | 2026-12-21 | Step 7 (UI-P1b)：44px 单行顶栏与 OverflowMenu、命令面板去重 6 开关、设置两级组头与 ScopeBadge 图标化、44 份测试 mount 收拢、GlossaryDrawer 懒加载 | [LOG.md](LOG.md#20261221-223000-step7-ui-p1b) | 已通过双审与全量门禁
20261222-001600-step8-ui-p3 | 2026-12-22 | Step 8 (UI-P3 + Phase 36 4a/4b)：BatonEdge SMIL 止动与并发上限、InspectorPanel 收编、cooldownProviderSet 统一、P36 4a/4b 收口、BottomDock 主行动与未读跟随、主包压至 <=560KB | [LOG.md](LOG.md#20261222-001600-step8-ui-p3) | 已通过双审与全量门禁
20261222-014000-step9-ui-p4 | 2026-12-22 | Step 9 (UI-P4 签收面三段式、草稿恢复与报告去补丁)：Verdict→Evidence→Changes 三段骨架、战报入 InspectorPanel、SignOffFileActions 合并、signoffAnnotations 草稿恢复与未保存防丢、MobileWorkbench Diff 竞态守卫、report.py 预加载与移除 monkey-patch、CanvasWorkspace 懒加载主包压至 ~485KB | [LOG.md](LOG.md#20261222-014000-step9-ui-p4) | 已通过双审与全量门禁
20261222-024700-step9-5-markdown | 2026-12-22 | Step 9.5 (Markdown 解析器换库 `marked`)：删除自研 `blocks.ts` + `inline.ts`（-1,345 行），新增 `marked` 适配层 `parser.ts` 保留 React 零 HTML 渲染与 KaTeX/GFM 提示块/安全链接过滤，懒加载 `MemoryDrawer` 带失败回退，净减生产 -819 / 合计 -628 行，主包 498.5 KB | [LOG.md](LOG.md#20261222-024700-step9-5-markdown) | 已通过双审与全量门禁
20261222-040900-step10-assistant2 | 2026-12-22 | Step 10 (助手第二批)：Takeover Brief 只读交接单、签收批注建议卡直写 `signoffAnnotations.ts`（含 `signOffLineage.ts` 拆包主包降至 497.5 KB）、项目约定只读扫描与非破坏性带入蓝图 | [LOG.md](LOG.md#20261222-040900-step10-assistant2) | 已通过双审与全量门禁
20261222-041600-step12-ui-p5c | 2026-12-22 | Step 12 (UI-P5C 契约收口与全矩阵核验)：清理 6 份样式表净删 111 行冗余/旧 CSS（双审恢复动态拼接 `.bottom-dock__pass`/`.bottom-dock__fail` 并补单测）、归档 Step 6.5–10 工程经验（ENGINE-001/UI-014/DATA-004）并重建索引、完成 clean_worktrees.py 盘点与最终五联全量门禁（主包 < 500 KB） | [LOG.md](LOG.md#20261222-041600-step12-ui-p5c) | 已通过双审复核与全量门禁
20261222-111524-ui-review-settings | 2026-12-22 | UI 审查落地与设置重做：九页设置、逐件审批、手机合并核对、可拖动的助手面板、统一箭头与叫法，删除 87 条无用文案 | 7461 | 5384263f
20261222-112358-remote-off-refuses-lan | 2026-12-22 | 关闭远程访问后立即拒绝其他设备（原先认证随之停用而端口仍对局域网开放，修 B1） | 7484 | 873a5245
20261222-113534-backend-audit-b3-b8 | 2026-12-22 | 后端审查 B3–B7：慢客户端不再占锁、推送只带最近 200 条、手机实时输出续读、静态文件压缩、文档现状收敛；B8 不单独重构 | 7501 | fc3ab360
20261222-113923-assistant-proposal-format | 2026-12-22 | 助手的提问和操作提议不再被误判为格式不对：提示词补全字段、可选值与角色名，不能执行时如实提示 | 7521 | 340031f1
20261223-070407-ui-distinct-surfaces | 2026-12-23 | 界面拉开区分度：底色四层、铜色只表示已交棒、标题分级；画布上没轮到的评审卡和验收卡不再跟着显示运行中或失败 | 7543 | 214bb284
20261223-075142-small-defects | 2026-12-23 | 小缺陷修复：没打开的新路径不再作用到旧项目、新人运行失败可诊断、发车确认写明起点、里程碑修复不再重复跑全量、实验室预设拉开列距 | 7571 | b7ca9b75
20261223-085203-docs-post-v130 | 2026-12-23 | 补 v1.3.0 之后的文档：更新日志、中英文 README 与新截图、路线图，归档 Step 2 与 Step 6–10 的 RFC | 7593 | f187db82
20261223-092839-v140-release | 2026-12-23 | 发布 v1.4.0：版本号、更新日志与路线图定日期、README 版本表与时间线图、升级与安装验证 | 7614 | 3db1c59e
20261223-200415-review-separation-launch | 2026-12-23 | 评审职责分离在命令行和 MCP 发车时真正生效：改用已同步的型号目录，只计已就绪的渠道，没启用时说明原因；返修重新判断当时没能启用的规则 | 7632 | d39b83e7
20261223-231544-run-recovery | 2026-12-23 | 修好五种「出一次小状况，运行就再也推不动」：余额耗尽后充值、首次施工被打断、修复没有结果、修复或评审途中暂停、评审途中引擎被杀 | 7655 | 521ec348
20261224-024611-limited-repairs | 2026-12-24 | 返修时能修的模型都没有额度，改成停下等人：待办写明模型、限流或余额用完、预计恢复时间，批准后接着修；写到一半撞上限流也一样 | 7683 | 138cdb65
20261224-062000-quota-wait-recovery | 2026-12-24 | 「修复并继续」撞上限流后停在里程碑上等人，批准后能接着返修 | 7713 | 9e952567
20261223-211231-mcp-utf8-and-real-cost | 2026-12-23 | 修自查 G1、C1、C2：`baton mcp` 收发改为 UTF-8；OpenCode、agy 的缓存计入输入，Gemini 能查到单价；Claude 用自报金额，单价表只补缺 | 7728 | 1a860836
20261223-230021-rework-rules | 2026-12-23 | 返工规则：写进配置的新型号返修时可以提高思考强度、接手和当备用；里程碑第一次返修计入返工次数，已发出的运行照旧计 | 7756 | 853a4323
20261224-015500-rework-metering-mark | 2026-12-24 | 返工新算法的标记改记在运行创建事件里，v1.4.0 仍能打开新版发的无人值守运行；更正上一条的适用范围 | 7779 | a849aae4
20261223-221250-blocked-review-and-replan | 2026-12-23 | 修自查 A6、A7、A8：退回蓝图再启动只用修订后的规范；没有合规评审模型时，桌面、手机和命令行都能改派、单次豁免、重做或中止，改派须先选模型；单次豁免只认人，MCP 不能代答 | 7793 | cfcbb5b5
20261224-010630-replan-draft-and-review-list | 2026-12-24 | 合入前审查的修复：退回蓝图时草稿按真正跑过的规范重建，手机上的修改要求和逐行批注不再丢；「改派」只列出引擎真会用来评审的模型；写明中止后不能继续 | 7826 | ff37aed5
20261224-004000-remote-launch-and-settings-roles | 2026-12-24 | 手机默认不能发起施工，另设开关；附言里的命令一律不执行；设置里改过的角色从 Studio 发车时真正用上，不会带到别的项目；发车页不再误报评审冲突 | 7851 | 4cdafc79
20261224-061500-remote-launch-and-settings-roles-recheck | 2026-12-24 | 复查后修正手机发车和设置角色：附言逐行引用不带来命令，设置里的型号不外传，选定的阵容刷新后保留，角色可恢复默认 | 7885 | 7ab57403
20261224-053000-dsh-local-channels | 2026-12-24 | DeepSeek Harness 用账号登录或本机有配置时，引擎认得按渠道生成的配置文件，写代码和评审不再被拒绝 | 7913 | 553a6c7a
20261224-072500-five-branches-merged | 2026-12-24 | 五个修复分支合入本地 main，没有推送：运行卡死、退回蓝图与改派、手机发车开关与设置里的模型、MCP 中文与费用、返工规则、DeepSeek Harness 渠道 | 7927 | 6543c508
20261224-073300-after-merge-checks | 2026-12-24 | 修合入后发现的两个小问题：中断的调用不再把空等的时间算成模型用时；设置页晚到的搜索索引不再让前端测试偶尔报错 | 7957 | 4d2cfd1d
20261225-065500-last-review-before-v141 | 2026-12-25 | v1.4.1 发版前终审修复收口：忽略产物不再判脏、接管与合并中断恢复、发车阵容稳定性、保留下一份计划与平板提意见、对话框改掉的行批注不再拼回规范 | 7975 | 865a3dc4（待用户决定合入）
20261225-075800-v141-release | 2026-12-25 | 发布 v1.4.1 准备与推送：版本号、更新日志、中英文 README 与时间线图，合入 main 并推送 | 7994 | 834c723e
20261226-051228-audit-limits | 2026-12-26 | 多 Agent 对抗审查首轮，修复达到模型分钟上限仍继续派发 | [LOG.md](LOG.md#20261226-051228-audit-limits) | 68c6f897，已自测，待用户验收
20261226-051407-audit-decisions-drafts | 2026-12-26 | 修复并发中止、接管预览、草稿归属、迟到请求和部分修改批注 | [LOG.md](LOG.md#20261226-051407-audit-decisions-drafts) | 522beb74，已自测，待用户验收
20261226-052547-audit-integration | 2026-12-26 | 合并中断恢复、冷却让锁、拒绝后重询、蓝图工作区与同名节点清单 | [LOG.md](LOG.md#20261226-052547-audit-integration) | f5fe0061，已自测，待用户验收
20261226-053447-audit-handoff-session | 2026-12-26 | 接管误清理、审批恢复、跨页重置保护和 Windows 读取阻塞 | [LOG.md](LOG.md#20261226-053447-audit-handoff-session) | a11d5fdf，已自测，待用户验收
20261226-054247-audit-lessons | 2026-12-26 | 补充 Git 管道、接管目录归属和跨页重置的验证经验 | [LOG.md](LOG.md#20261226-054247-audit-lessons) | 已自测，待用户验收
20261226-055446-audit-reviews-billing | 2026-12-26 | 并行审查中止恢复、候补调度、蓝图批注、返修计数与停止提醒 | [LOG.md](LOG.md#20261226-055446-audit-reviews-billing) | 2eab2eab，已自测，待用户验收
20261226-055458-audit-first-full | 2026-12-26 | 第一轮独立全量和后续定向验证，待解决净增行数 | [LOG.md](LOG.md#20261226-055458-audit-first-full) | 0a2de8af，已自测，待用户验收
20261226-060111-audit-retry-usage | 2026-12-26 | 恢复原候选的审查，未启动退位与返修候补的计数 | [LOG.md](LOG.md#20261226-060111-audit-retry-usage) | e4613d14，已自测，待用户验收
20261226-060149-audit-resume-dialog | 2026-12-26 | 暂停恢复跨页面、跨服务去重和发车中断接续 | [LOG.md](LOG.md#20261226-060149-audit-resume-dialog) | 4a1d6a47，已自测，待用户验收
20261226-061145-audit-quota-handoff | 2026-12-26 | 欠费和冷却并发、精确路径审批、过期阵容请求 | [LOG.md](LOG.md#20261226-061145-audit-quota-handoff) | a9d77019，已自测，待用户验收
20261226-061238-audit-bound-control | 2026-12-26 | 同名运行绑定、跟随选择、战报校正及审批验证 | [LOG.md](LOG.md#20261226-061238-audit-bound-control) | 758e80c3，已自测，待用户验收
20261226-062403-audit-recovery-meter | 2026-12-26 | 修复恢复框、阵容撤销、异常计费和计时，复核工作区回归 | [LOG.md](LOG.md#20261226-062403-audit-recovery-meter) | a982034d，已自测，待用户验收
20261226-064317-audit-shared-lineups | 2026-12-26 | 修复跨窗口及跨进程阵容覆盖，缩减首屏加载内容，校正历史状态和阶段耗时 | [LOG.md](LOG.md#20261226-064317-audit-shared-lineups) | 42309ee9，已自测，待用户验收
20261226-064720-audit-quota-regression | 2026-12-26 | 复核评审冷却与用量回执，第三轮双平台回归 | [LOG.md](LOG.md#20261226-064720-audit-quota-regression) | 58d50c25，体量超标，继续审查
20261226-065525-audit-user-input | 2026-12-26 | 修复恢复选项重读、文件迟到覆盖与慢保存丢稿 | [LOG.md](LOG.md#20261226-065525-audit-user-input) | 8e5054eb，已自测，待用户验收
20261226-065635-audit-pause-and-progress | 2026-12-26 | 修复评审续跑、并发暂停、战报和并行模型计时 | [LOG.md](LOG.md#20261226-065635-audit-pause-and-progress) | b373908f，已自测，待用户验收
20261225-100030-ui-libraries | 2026-12-25 | 把用户选定的组件库接进 Studio：sonner 提示、单价表排序与连续滚动、用量按日期、模型顺序拖动、配对码、数字滚动、教程翻页、highlight.js 着色、行内差异等 13 项，等用户看审核页 | 8007 | 58470df0
20261225-223000-ui-libraries-review | 2026-12-25 | 按用户审核意见改 7 条：Edge 误报减少动效导致数字、教程和拖动不滑动，提示叠放，单价表对齐，日历加「今天」，教程循环与自动翻页，去掉重复报错；等用户复看 | 8035 | 58470df0
20261225-224812-ui-libraries-approved | 2026-12-25 | 用户复看后 13 条全部通过；启动器在依赖和锁文件对不上时先安装，升级的用户不会构建失败；README 补一句，经验库加 4 条；用户放行净增，合入本地 main | 8067 | 58470df0
20261226-070100-audit-ui-compat | 2026-12-26 | 在隔离审查分支核对已批准的主线组件升级 | [LOG.md](LOG.md#20261226-070100-audit-ui-compat) | 86ee62cf + 05f3d6cf，进行中
20261226-071455-audit-integration | 2026-12-26 | 合并新版界面后的独立回归、归档撤销和暂停计时 | [LOG.md](LOG.md#20261226-071455-audit-integration) | f0b5a64a / c910934e / eb0ed3ea，已自测，待用户验收
20261226-071507-audit-drafts-signals | 2026-12-26 | 保留待存蓝图、隔离战报操作和服务额度诊断 | [LOG.md](LOG.md#20261226-071507-audit-drafts-signals) | 082b8527，已自测，待用户验收
20261226-072742-audit-visible-archive | 2026-12-26 | 隔离归档操作、撤销停止确认、核对复审和命令状态 | [LOG.md](LOG.md#20261226-072742-audit-visible-archive) | 8992f797，已自测，待用户验收
20261226-072802-audit-resize-copy | 2026-12-26 | 修复发送过程中切换布局的漏发与重复发送、纠正复制反馈 | [LOG.md](LOG.md#20261226-072802-audit-resize-copy) | 98a951bd / 4d1a46a8，已自测，待用户验收
20261226-074655-audit-return-export | 2026-12-26 | 前台返回、建议答复和导出内容切换的迟到结果 | [LOG.md](LOG.md#20261226-074655-audit-return-export) | d5bfb918 / ec531380 / 912f229c，已自测，待用户验收
20261226-074719-audit-review-stop | 2026-12-26 | 未派发复审卡住停止流程的修复及 61b58543 独立全量回归 | [LOG.md](LOG.md#20261226-074719-audit-review-stop) | 61b58543，已自测，待用户验收
20261226-074830-audit-mobile-retry | 2026-12-26 | 移动重试反馈、独立读取失败恢复与清空草稿确认 | [LOG.md](LOG.md#20261226-074830-audit-mobile-retry) | 92c0b5d9 / 13db7a4b，已自测，待用户验收
20261226-075611-audit-model-finalize | 2026-12-26 | 连续选择模型的保存与恢复、移动后台验收互斥 | [LOG.md](LOG.md#20261226-075611-audit-model-finalize) | 7fecb62d / 6f09b33e / d50d1c11，已自测，待用户验收
20261226-075622-audit-wait-reap | 2026-12-26 | 撤销旧签收的后续影响及最后一项批准后异常退出的恢复 | [LOG.md](LOG.md#20261226-075622-audit-wait-reap) | fbf0cf4f / 457b4ab3，已自测，待用户验收
20261226-080943-audit-project-answer | 2026-12-26 | 隔离移动端的跨项目回执、区分显式模型选择和回复 | [LOG.md](LOG.md#20261226-080943-audit-project-answer) | 1ecc404f / 5a3e775b / ec442818 / 483c8e6a，已自测，待用户验收
20261226-081002-audit-report-language | 2026-12-26 | 切换语言时旧战报仍可复制、战报链接语言和工作区不一致 | [LOG.md](LOG.md#20261226-081002-audit-report-language) | 83f4888a / 6da86990，已自测，待用户验收
20261226-082801-audit-mobile-evidence | 2026-12-26 | 移动验收更新本次门禁结果，复用 App 测试装配 | [LOG.md](LOG.md#20261226-082801-audit-mobile-evidence) | ef73dee2 / 5ee1134e，已自测，待用户验收
20261226-082815-audit-approval-launch | 2026-12-26 | 防止旧批准重放抢先启动，保留后续有效的里程碑恢复操作 | [LOG.md](LOG.md#20261226-082815-audit-approval-launch) | 62a14ac6 / 9dd38b71，已自测，待用户验收
20261226-083350-audit-recovery-overlap | 2026-12-26 | 恢复操作与发起事件对应，处理额度暂停及归档后旧答复 | [LOG.md](LOG.md#20261226-083350-audit-recovery-overlap) | a8a1e64c / 05b1a74d / 100ab39e / 0a96139d，已自测，待用户验收
20261226-083505-audit-desktop-evidence | 2026-12-26 | 桌面验收更新证据，归档后禁止确认新的检查绑定 | [LOG.md](LOG.md#20261226-083505-audit-desktop-evidence) | 17f4bf67 / 663c2e38，已自测，待用户验收
20261226-084919-audit-action-handoff | 2026-12-26 | 排队与交接期间保留后来暂停和新待办，重试与交还只启动本次操作 | [LOG.md](LOG.md#20261226-084919-audit-action-handoff) | 0c101648 / 2c2d680e / 7b324769 / 8d75219e，已自测，待用户验收
20261226-085004-audit-report-evidence | 2026-12-26 | 验收后重读战报与证据，移动端读取失败可以单独重试 | [LOG.md](LOG.md#20261226-085004-audit-report-evidence) | 3aa7b9eb / ba712c40 / fd44682b，已自测，待用户验收
20261226-085011-audit-draft-reset | 2026-12-26 | 返修正文与自动带入分开保存，重置期间切换屏幕保留操作结果 | [LOG.md](LOG.md#20261226-085011-audit-draft-reset) | 9e055c8c / 57625722 / 69dc0126 / b8294955，已自测，待用户验收
20261226-085035-audit-archive-protection | 2026-12-26 | 归档后禁改节点模型与样本标记，清除未完成的恢复意图 | [LOG.md](LOG.md#20261226-085035-audit-archive-protection) | 882661e0 / 3759b5f1 / c5b1ecb5，已自测，待用户验收
20261226-090014-audit-session-carry | 2026-12-26 | 重开对话允许带入同一草稿，切屏恢复后保留手动改写 | [LOG.md](LOG.md#20261226-090014-audit-session-carry) | c4a79806 / 2268b110，已自测，待用户验收
20261226-090018-audit-db-open | 2026-12-26 | 通过第二轮双平台独立回归，修正命令开库等待后误答后来的问题 | [LOG.md](LOG.md#20261226-090018-audit-db-open) | 38ae45e5，已自测，待用户验收
20261226-090915-audit-model-locale | 2026-12-26 | 模型下线保留手选，首次打开战报即可切换语言 | [LOG.md](LOG.md#20261226-090915-audit-model-locale) | 77ff6627 / 651e524d，已自测，待用户验收
20261226-090924-audit-diagnosis-cancel | 2026-12-26 | 归档与诊断受理互斥，执行取消后可恢复 | [LOG.md](LOG.md#20261226-090924-audit-diagnosis-cancel) | f2d530f4 / 6d89b103，已自测，待用户验收
20261226-092841-audit-rfc-original | 2026-12-26 | 同轮切换保留恢复原稿，取消确认丢弃迟到导入，提示词按当前命令刷新 | [LOG.md](LOG.md#20261226-092841-audit-rfc-original) | f0cc6a70 / 2c272a52 / 06328bc3，已自测，待用户验收
20261226-092846-audit-effort-options | 2026-12-26 | 合法速度档可随思考强度保留，目录未到不提交旧档位 | [LOG.md](LOG.md#20261226-092846-audit-effort-options) | 8d1d3c6b / 9d64fb45，已自测，待用户验收
20261226-092913-audit-diagnosis-turn | 2026-12-26 | 同文追问按轮保留，诊断编号与失败轮次一并复核 | [LOG.md](LOG.md#20261226-092913-audit-diagnosis-turn) | 8e88867d / 8f063cc1 / 58d8a12d / 4cdaf25f / 18ae3b03，已自测，待用户验收
20261226-092929-audit-http-delivery | 2026-12-26 | 已送达的模型用量在取消和超时后仍计一次，拒绝非有限费用 | [LOG.md](LOG.md#20261226-092929-audit-http-delivery) | 72c63a90 / 6d73bca7 / 2eaf3e26，已自测，待用户验收
20261226-093741-audit-viewport | 2026-12-26 | 窄屏保留整理预览与原稿，核实独立全量回执 | [LOG.md](LOG.md#20261226-093741-audit-viewport) | 3ea19518，已自测，待用户验收
20261226-093800-audit-replay-queue | 2026-12-26 | 审批重放锁定原卡，追问校验完整结果与最新失败 | [LOG.md](LOG.md#20261226-093800-audit-replay-queue) | 7180d16c，已自测，待用户验收
20261226-093922-audit-lessons | 2026-12-26 | 补充计量、审批重放和诊断排队的工程经验 | [LOG.md](LOG.md#20261226-093922-audit-lessons) | 已自测，待用户验收
20261226-095121-audit-blueprint-revisit | 2026-12-26 | 查看历史时保留整理结果，只读蓝图拒绝助手写入 | [LOG.md](LOG.md#20261226-095121-audit-blueprint-revisit) | a844bb47，已自测，待用户验收
20261226-095136-audit-diagnosis-refresh | 2026-12-26 | 自动诊断按轮次受理，重读结果只发一次请求，摘要显示建议任务 | [LOG.md](LOG.md#20261226-095136-audit-diagnosis-refresh) | 44139fa0，已自测，待用户验收
20261226-095154-audit-implicit-approvals | 2026-12-26 | 无编号审批重放只处理原待办，保留并发最后一张卡的启动权 | [LOG.md](LOG.md#20261226-095154-audit-implicit-approvals) | 8e552ba4，已自测，待用户验收
20261226-101104-audit-queued-resume | 2026-12-26 | 旧继续请求让位给较新的人工决定，双连接验证只启动一次 | [LOG.md](LOG.md#20261226-101104-audit-queued-resume) | 5526188c，已自测，待用户验收
20261226-101149-audit-epoch-read | 2026-12-26 | 诊断摘要和详情共用一份失败记录，未上报耗时明确标出 | [LOG.md](LOG.md#20261226-101149-audit-epoch-read) | d7b8d0f8，已自测，待用户验收
20261226-101150-audit-locked-blueprint | 2026-12-26 | 蓝图只读状态覆盖编辑入口，清单跨语言修改保留原文缩进 | [LOG.md](LOG.md#20261226-101150-audit-locked-blueprint) | 4aadcb62，已自测，待用户验收
20261226-101234-audit-receipt-order | 2026-12-26 | 签收摘要与证据表一致，保留后到失败、环境错误和零测试 | [LOG.md](LOG.md#20261226-101234-audit-receipt-order) | 29a39f80，已自测，待用户验收
20261226-101235-audit-retry-pause | 2026-12-26 | 自动重试等待期间尊重新人工暂停，核对诊断及签收批次的独立全量 | [LOG.md](LOG.md#20261226-101235-audit-retry-pause) | db90d686，已自测，待用户验收
20261226-102449-audit-late-approvals | 2026-12-26 | 拒绝过期无编号审批，保留被拒绝任务的原问题和原候选 | [LOG.md](LOG.md#20261226-102449-audit-late-approvals) | ab03b10c，已自测，待用户验收
20261226-102450-audit-diagnosis-thread | 2026-12-26 | 后台线程启动失败立即结束诊断，允许接着手动重试 | [LOG.md](LOG.md#20261226-102450-audit-diagnosis-thread) | 27b9bd25，已自测，待用户验收
20261226-102623-audit-signoff-refresh | 2026-12-26 | 签收页保留当前翻译和通俗说明，补齐长运行的早期文件 | [LOG.md](LOG.md#20261226-102623-audit-signoff-refresh) | c42e02c5，已自测，待用户验收
20261226-102624-audit-start-receipts | 2026-12-26 | 启动准备失败只回读核对，两个窗口正文冲突保留现稿并阻止误发 | [LOG.md](LOG.md#20261226-102624-audit-start-receipts) | cedc7598，已自测，待用户验收
20261226-102704-audit-stop | 2026-12-26 | 按用户要求完成在修项并停审，留存隔离分支、定向验证和待办 | [LOG.md](LOG.md#20261226-102704-audit-stop) | cedc7598，已自测，待用户验收
20261226-111800-audit-round2-fixes-and-full-regression | 2026-12-26 | 接手第二轮多路对抗审查与修复（跨来源证据、双窗口乐观锁、跨入口/远端权限、Windows 预设大小写、前端测试夹具收口）并通过双平台全量回归 | [LOG.md](LOG.md#20261226-111800-audit-round2-fixes-and-full-regression) | 448b24a8，已自测（双全量通过），待用户验收
20261226-114100-audit-wave4-5-fixes-and-full-regression | 2026-12-26 | 第四五波对抗审查修复（模型目录缓存自愈、MCP 图校验边界与符号链接防护、CLI 异常与 status 退出码）并通过 342 模块双平台全量回归 | [LOG.md](LOG.md#20261226-114100-audit-wave4-5-fixes-and-full-regression) | 9366c4ff，已自测（双全量通过），待用户验收
20261226-115600-audit-wave6-responses-sse-and-full-regression | 2026-12-26 | 第六波对抗审查修复 OpenAI Responses SSE response.failed 吞错与非流式失败判定并通过 343 模块双平台全量回归 | [LOG.md](LOG.md#20261226-115600-audit-wave6-responses-sse-and-full-regression) | 8c517e7f，已自测（双全量通过），待用户验收
20261226-121400-audit-wave7-panel-planlint-and-full-regression | 2026-12-26 | 第七波对抗审查修复专家互审失败重试死循环与 plan_lint 等价路径冲突并通过 343 模块 5,085 项双平台全量回归 | [LOG.md](LOG.md#20261226-121400-audit-wave7-panel-planlint-and-full-regression) | 195030a8，已自测（双全量通过），待用户验收
20261226-124300-audit-wave8-security-engine-gates-and-full-regression | 2026-12-26 | 第八波深水区对抗审查修复 6 项远端安全、门禁尾部截断、冲突解决取消与重检分支泄漏缺陷并通过 5,096 项双平台全量回归 | [LOG.md](LOG.md#20261226-124300-audit-wave8-security-engine-gates-and-full-regression) | 5e6798ea，已自测（双全量通过），待用户验收
20261226-130300-audit-wave9-assistant-shutdown-hotreload-cooldown-and-full-regression | 2026-12-26 | 第九波对抗审查修复 5 项助手持久化/账本并发、后台终审关停、热重载容错与冷却期同 provider 模型热切换缺陷并通过 5,113 项双平台全量回归 | [LOG.md](LOG.md#20261226-130300-audit-wave9-assistant-shutdown-hotreload-cooldown-and-full-regression) | bfcc0126，已自测（双全量通过），待用户验收
20261226-131800-audit-wave10-report-gate-verdict-and-full-regression | 2026-12-26 | 第十波深角审查修复 report.py 仅按 exit_code==0 判门禁通过的问题并通过 344 模块 5,115 项双平台全量回归 | [LOG.md](LOG.md#20261226-131800-audit-wave10-report-gate-verdict-and-full-regression) | 743f3cf2，已自测（双全量通过），待用户验收
20261226-140300-audit-wave11-deep-fixes-and-full-regression | 2026-12-26 | 第十一波三路深挖修复 7 项前端深链接/探测、CLI 失败分类、配额时间戳与周额度、Anthropic 超限、里程碑恢复事务与幽灵干预计数缺陷并通过双全量回归 | [LOG.md](LOG.md#20261226-140300-audit-wave11-deep-fixes-and-full-regression) | d68e7a17，已自测（双全量通过），待用户验收
20261226-142300-audit-wave12-settings-diagnosis-rfc-restart-open-and-full-regression | 2026-12-26 | 第十二波三路深挖修复 6 项设置中心异步竞态、诊断纯订阅崩溃/绕过、RFC 子标题截断、重启互斥回滚与 baton open 身份校验缺陷并通过双全量回归 | [LOG.md](LOG.md#20261226-142300-audit-wave12-settings-diagnosis-rfc-restart-open-and-full-regression) | 429c4e69，已自测（双全量通过），待用户验收
20261226-144800-audit-1226-main-delivery | 2026-12-26 | 经用户授权清理 34 个本轮临时工作树与分支、合入最新 main（5386f67d）并通过双全量回归后本地快进合入 main（未推送），留存回退标签 pre-audit-1226-merge | [LOG.md](LOG.md#20261226-144800-audit-1226-main-delivery) | 17e5dcf8，已本地合入 main，未推送，待用户终验
20261226-024432-signoff-fold | 2026-12-26 | 验收页的运行级回执、运行级改动文件和改动的文件默认收起，标题写明条数和没通过的，用户看过示例后合入本地 main | 8084 | 7ebe245d
20261226-024300-lock-after-second-scan | 2026-12-26 | 手机已登录时又扫了配对码，「锁定退出」后不再自动登录：确认已登录就清掉地址里的配对码，返回和刷新也不会再提交；未登录时扫码自动登录不变 | 8105 | 3160c81b
20261226-072300-assistant-chips | 2026-12-26 | 助手空白页的两组推荐词合成一组 3 条，按运行状态切换，按钮显示短句、点击填入完整提问，用户看过示例后合入本地 main | 8669 | ae89b003
20261226-180800-opt-wave13-perf-chunks-db-api-ux | 2026-12-26 | 持续优化第 13 波：经验库补齐 6 条、签收页 IME/弃稿同步、Vite 主包拆包 -72.5%、SQLite 复合索引与查询计划优化、轮询接口冗余查询消除，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-180800-opt-wave13-perf-chunks-db-api-ux) | 870a2c64，已双全量验证并合入推送
20261226-182600-opt-wave14-pricing-git-n1-render-clock-ux | 2026-12-26 | 持续优化第 14 波：价格表 stat 缓存、git_ops 批量符号链接检查与中文冲突修复、后端 N+1/签收 diff 合并、前端根时钟/TermHost/BottomDock/Canvas 渲染提速与远端提醒/相机/IME 修复，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-182600-opt-wave14-pricing-git-n1-render-clock-ux) | cbc77539，已双全量验证并合入推送
20261226-183700-opt-wave15-assistant-sec-markdown-settings | 2026-12-26 | 持续优化第 15 波：助手账本 stat 缓存、交接单脱敏正则外提、工作区敏感子目录隔离、通知损坏凭据容错、流式 Markdown definitions 引用稳定、助手面板关闭跳过回流、设置页冒号模型与远程配置竞态修复，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-183700-opt-wave15-assistant-sec-markdown-settings) | ef3fc3d9，已双全量验证并合入推送
20261226-184900-opt-wave16-preset-sec-storage-catalog-guided | 2026-12-26 | 持续优化第 16 波：修复工作树预设父链接隔离逃逸、设置/存储并发锁与缓存、模型目录 OpenCode 合并缓存、GuidedSetupStep 7 接口冗余重载、Workbench 卸载守卫与签收并发计数/头脑风暴 IME，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-184900-opt-wave16-preset-sec-storage-catalog-guided) | 7d6ad98a，已双全量验证并合入推送
20261226-190900-opt-wave17-gates-cli-eng-context-overlay-perf | 2026-12-26 | 持续优化第 17 波：门禁实时日志 UTF-8 截断防乱码、cmd_resolve 锁异常优雅退出、冷却等待 wake_check 去重、ContextDrawer 跨运行竞态、DecisionInbox/overlay 焦点修复与 CommandPalette/Toaster/MobileWorkbench 性能优化，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-190900-opt-wave17-gates-cli-eng-context-overlay-perf) | ae7de89a，已双全量验证并合入推送
20261226-191600-opt-wave18-dsh-opencode-gate-lessons | 2026-12-26 | 持续优化第 18 波：dsh_profiles 缓存零读盘与自定义凭据路径修复、OpenCode Go 补齐 x-opencode-session 与 HTTP/缓存容错、GateActivity 1s 时钟记忆化、13–17 波 4 条工程经验入库，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-191600-opt-wave18-dsh-opencode-gate-lessons) | 3429836e，已双全量验证并合入推送
20261226-193200-opt-wave19-git-speed-stream-db-auth-css | 2026-12-26 | 持续优化第 19 波：git_ops/evidence 削减 26% 子进程使全量回归提速 47.5s、SSE 单连接探针与 DB 热路径批量化、rescan_auth_decision 补齐密钥校验、CSS 合成层微光动画，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-193200-opt-wave19-git-speed-stream-db-auth-css) | 0a739d66，已双全量验证并合入推送
20261226-194500-opt-wave20-git-speed2-db-snapshot-utf8-catalog | 2026-12-26 | 持续优化第 20 波：git_ops 第二轮子进程削减使全量回归破 5 分钟（284.0s，累计提速 67.8s）、单连接原子快照与索引路由、证据 UTF-8 截断与仓库 4 MiB 读限、模型目录自定义 DSH 缓存修复，双全量回归通过并合入推送 | [LOG.md](LOG.md#20261226-194500-opt-wave20-git-speed2-db-snapshot-utf8-catalog) | 3c9bd817，已双全量验证并合入推送
20261226-195400-opt-wave21-diagnosis-unattended-sweep-closeout | 2026-12-26 | 持续优化第 21–22 波收官：diagnosis.py 失败任务大日志尾读修复、unattended.py project_history 单次 JOIN 消除写事务内 N+1、全仓剩余模块收尾审计 0 缺陷，双全量回归 5,200 passed 通过并合入推送 | [LOG.md](LOG.md#20261226-195400-opt-wave21-diagnosis-unattended-sweep-closeout) | 92cd8238，已双全量验证并合入推送
20261226-170300-opt-wave23-24-git-speed3-wal-win32-atomic-fe | 2026-12-26 | 持续优化第 23–24 波：Git 第 3 轮提速使全量回归降至 240.5s（累计提速 111.3s）、SQLite WAL/user_version 快速路径、Windows 原子替换重试与启动器/URI/套接字泄漏修复、前端无障碍与死 i18n 清理，双全量回归 5,231 passed 通过并合入推送 | [LOG.md](LOG.md#20261226-170300-opt-wave23-24-git-speed3-wal-win32-atomic-fe) | 2ae75e0f，已双全量验证并合入推送
20261226-171100-opt-wave25-git-speed4-repair-dedup-fe-render-vitest | 2026-12-26 | 持续优化第 25 波：Git 第 4 轮提速使全量回归降至 212.5s（累计提速 139.3s / -39.6%，Windows 冲突引擎降至 59.5s）、validate_candidate/evidence 校验去重、前端 Workbench/BottomDock/SignOff/Brainstorm 定时器隔离与 Vitest 提速至 24.96s，双全量回归 5,236+4,441 passed 通过并合入推送 | [LOG.md](LOG.md#20261226-171100-opt-wave25-git-speed4-repair-dedup-fe-render-vitest) | 73e041c1，已双全量验证并合入推送
20261226-172600-opt-wave26-cli-wake-handoff-assistant-clocks | 2026-12-26 | 持续优化第 26 波：cli_runner 即时唤醒、handoff/engine_review 热路径优化、终门禁/引导测试提速使全量回归降至 204.2s（累计提速 147.6s / -42.0%），并修复助手流式整树重渲染、设置页过期时钟空转与 GraphEditor 超时未捕获拒绝，双全量回归 5,236+4,447 passed 通过并合入推送 | [LOG.md](LOG.md#20261226-172600-opt-wave26-cli-wake-handoff-assistant-clocks) | 9f32ad0d，已双全量验证并合入推送
20261226-173500-opt-wave27-git-speed5-engine-snapshot-test-lessons | 2026-12-26 | 持续优化第 27 波：Git 第 5 轮（7 处 worktree list 纯 Python 快路径与 writer_snapshot 加速）、引擎重复快照复用、test_unattended_meter 提速 70.8% 使全量回归降至 200.8s（累计提速 151.0s / -42.9%），并沉淀 6 条新工程经验（总计 113 条），双全量回归 5,238 passed 通过并合入推送 | [LOG.md](LOG.md#20261226-173500-opt-wave27-git-speed5-engine-snapshot-test-lessons) | 2975bb9e，已双全量验证并合入推送
20261226-174700-opt-wave28-security-diag-mcp-presets-fe-races | 2026-12-26 | 持续优化第 28 波：修复 diagnosis.read_chat 符号链接逃逸、sandbox wheel 资源缺失、mcp_server RecursionError/limit=-1/句柄回收、presets 中间符号链接绕过，以及前端 GuidedSetupStep/Brainstorm 竞态、SplitHandle 失焦卡死与 focusTrap 过滤；双平台全量回归首次破 200s（196.4s，5,248+4,456 passed）并合入推送 | [LOG.md](LOG.md#20261226-174700-opt-wave28-security-diag-mcp-presets-fe-races) | b1bbaf22，已双全量验证并合入推送
20261226-175600-opt-wave29-brainstorm-sec-studio-trans-fe-modals | 2026-12-26 | 持续优化第 29 波：修复 brainstorm.py README 符号链接泄漏、studio_storage/build 迁移与目录误读、translation 锁表/部分批次状态与动态 DSH 提示、前端 ModelPicker 闭包泄漏/CommandPalette NaN/GlossaryDrawer Escape/QuickStartModal 键盘无障碍；双全量回归 5,255+4,462 passed（197.1s + 23.4s）并合入推送 | [LOG.md](LOG.md#20261226-175600-opt-wave29-brainstorm-sec-studio-trans-fe-modals) | ea95713c，已双全量验证并合入推送
20261226-180700-opt-wave30-2min-regression-config-notifier | 2026-12-26 | 持续优化第 30 波：WSL2 默认 14 路并发与 COLD_PRIORITY 优先层、Windows 冲突引擎均衡双模块拆分与崩溃日志诊断、config/notifier 安全与容错加固；双平台全量回归 5,262 passed 骤降至 132.2s（累计提速 219.6s / -62.4%，Windows 关键路径降至 32.8s）并合入推送 | [LOG.md](LOG.md#20261226-180700-opt-wave30-2min-regression-config-notifier) | fe7ec21d，已双全量验证并合入推送
20261226-181800-opt-wave31-assistant-security-termlens-deadcss | 2026-12-26 | 持续优化第 31 波：堵住助手 PATCH memory / PUT profile 密钥绕过与 .baton 符号链接逃逸、修复 refresh_card 终态重铸漏洞、增加仓库搜索预算与 --no-patch 防泄漏、修复 TermLens 焦点抢占并净删 117 行死代码/CSS；双平台全量回归首次跌破 2 分钟（119.4s，5,273+4,463 passed）并合入推送 | [LOG.md](LOG.md#20261226-181800-opt-wave31-assistant-security-termlens-deadcss) | b295f5de，已双全量验证并合入推送
20261226-182900-opt-wave32-108s-regression-panel-unattended | 2026-12-26 | 持续优化第 32 波：WSL2 20 路并发与两大长尾均衡拆分、Windows 专属用例抽离与冲突引擎拆分、修复 panel.py 误吞 CancelledError 与 web_unattended.outlier 跨工作区 KeyError/null 崩溃；双平台全量回归 5,276 passed 降至 108.0s（累计提速 243.8s / -69.3%，Windows 关键路径降至 27.7s）并合入推送 | [LOG.md](LOG.md#20261226-182900-opt-wave32-108s-regression-panel-unattended) | 6e57c1d2，已双全量验证并合入推送
20261226-183700-opt-wave33-http-ssrf-dsh-conpty-lessons | 2026-12-26 | 持续优化第 33 波：修复 credential_verify/model_catalog/http_provider 重定向密钥泄漏与协议绕过、opencode_api base_url SSRF 与 quota_parser RecursionError、dsh_profiles !!js 转义与原子写、Windows ConPTY 清理死锁，并沉淀 5 条新工程经验（总计 118 条）；双全量回归 5,286 passed（108.2s）并合入推送 | [LOG.md](LOG.md#20261226-183700-opt-wave33-http-ssrf-dsh-conpty-lessons) | f9a41d00，已双全量验证并合入推送
20261226-184500-opt-wave34-win-which-race-recursion-signoff-mobile | 2026-12-26 | 持续优化第 34 波：修复 cli_runner Windows _which_without_curdir 修改 os.environ 并发崩溃与 output_file 符号链接/读限、补齐 web_server/evidence/search_lessons RecursionError 捕获，以及前端 GuidedSignOffPanel 重叠轮询竞态、MobileWorkbench 切换失败运行默认模型与 RemoteLoginView IME 双重提交；双全量回归 5,291+4,469 passed（108.7s + 25.2s）并合入推送 | [LOG.md](LOG.md#20261226-184500-opt-wave34-win-which-race-recursion-signoff-mobile) | 5394262f，已双全量验证并合入推送
20261226-185700-opt-wave35-git-gpg-engine-lifecycle-app-i18n | 2026-12-26 | 持续优化第 35 波：修复 git_ops 压缩提交/备份标签 GPG 签名与 stash 恢复容错、engine 分支回滚/负数尝试/取消排空，以及前端 App 登出与锁屏快捷键、GraphEditor 嵌套 label 与 i18n 非有限值/NaN:NaN/原型链碰撞；双全量回归 5,299+4,479 passed（107.4s + 24.8s）并合入推送 | [LOG.md](LOG.md#20261226-185700-opt-wave35-git-gpg-engine-lifecycle-app-i18n) | 696e21ce，已双全量验证并合入推送
20261226-190400-opt-wave36-http-redirect-json-recursion-sweep | 2026-12-26 | 持续优化第 36 波：全仓安全模式横扫收口——studio_launcher 禁重定向、model_catalog/opencode_api/pricing 拒绝重定向前关套接字，以及剩余 13 个模块 19 处 json.loads/raw_decode 补齐 RecursionError（生产净增 0 行）；双全量回归 5,305 passed（106.3s）并合入推送 | [LOG.md](LOG.md#20261226-190400-opt-wave36-http-redirect-json-recursion-sweep) | 38330837，已双全量验证并合入推送
20261226-190900-opt-wave37-92s-regression-20s-vitest | 2026-12-26 | 持续优化第 37 波：补齐 COLD_PRIORITY 消除 15.5s WSL2 尾跑并拆分 test_conflict_resolver_merge_direct，使双平台全量回归骤降至 92.1s（累计提速 259.7s / -73.8%，Windows 关键路径 22.3s）；Vitest 切换 threads + forks 隔离使前端全量降至 20.0s（5,305+4,479 passed）并合入推送 | [LOG.md](LOG.md#20261226-190900-opt-wave37-92s-regression-20s-vitest) | dd7ed2e9，已双全量验证并合入推送
20261226-191900-opt-wave38-pkg-scripts-lessons4 | 2026-12-26 | 持续优化第 38 波：排除 wheel 误打包 conftest.py（scripts/_build.py 守住零第三方导入红线）、迁移 SPDX license、加固 clean_worktrees 与 launch-studio.ps1，并沉淀 4 条新工程经验（总计 122 条）；双平台全量回归 5,306 passed（92.7s）并合入推送 | [LOG.md](LOG.md#20261226-191900-opt-wave38-pkg-scripts-lessons4) | c45f9549，已双全量验证并合入推送
20261226-192500-opt-wave39-fe-storage-hold-web-api-guards | 2026-12-26 | 持续优化第 39 波：修复前端 attentionAlerts 受限 localStorage 挂载崩溃与 SettingsCentre holdInView 观察器残留，加固 web_server 工作区/workflow 非字典校验与远程桌面专属接口边界；双全量回归 5,310+4,482 passed（93.3s + 20.6s）并合入推送 | [LOG.md](LOG.md#20261226-192500-opt-wave39-fe-storage-hold-web-api-guards) | 5b43ad51，已双全量验证并合入推送
20261226-193800-opt-wave40-sse-revocation-db-indexes-fe-settings | 2026-12-26 | 持续优化第 40 波：修复助手 SSE 远端撤销未中断与超大 days 500、auth 优先于 expected_workspace；SQLite 消除 merge_intent 永久写锁、新增活动/父运行部分索引（提速 239x）与 UNION ALL 事件查询（提速 46x）并补齐跨工作区隔离；修复设置页 5 处切工作区竞态/焦点/计数缺陷；双全量 5,317+4,487 passed（93.8s）并合入推送 | [LOG.md](LOG.md#20261226-193800-opt-wave40-sse-revocation-db-indexes-fe-settings) | 4a246074，已双全量验证并合入推送
20261226-194800-opt-wave41-cli-boundaries-fe-drawers | 2026-12-26 | 持续优化第 41 波：加固 cli.py 7 处错误边界与非 UTF-8 控制台输出（保留精确路径 ValueError 与直调子命令契约，1,489 行），修复前端引导抽屉与弹窗 4 处切客户端/切决定竞态与全量拉取失败卡死；双平台全量回归再刷新低至 91.7s（5,327+4,492 passed）并合入推送 | [LOG.md](LOG.md#20261226-194800-opt-wave41-cli-boundaries-fe-drawers) | 0a63300f，已双全量验证并合入推送
20261226-195800-opt-wave42-report-asst-launchbar-vitest | 2026-12-26 | 持续优化第 42 波：修复 assistant_memory 时间戳 UTC 规范化与 dismiss_card 重复记账、report.derive_in_flight_review 旧事件 FIFO 配对与自定义评审目的识别、GuidedLaunchBar 替换锁与跨工作区回调竞态，并将 vitest.config.cts 迁移至 test.projects 消除弃用警告；双全量 5,331+4,495 passed 并合入推送 | [LOG.md](LOG.md#20261226-195800-opt-wave42-report-asst-launchbar-vitest) | d7480249，已双全量验证并合入推送
20261226-200300-opt-wave43-repair-path-reviewparts-asst-drag | 2026-12-26 | 持续优化第 43 波：修复 engine_repair Windows 工作区路径大小写/斜杠/扩展前缀静默撤销修复授权与 review_parts 截断输入 IndexError（均 0 净增生产行），修复前端 AssistantRoot 拖拽中途关闭或失焦后拖拽永久卡死；双全量 5,333+4,497 passed（95.4s）并合入推送 | [LOG.md](LOG.md#20261226-200300-opt-wave43-repair-path-reviewparts-asst-drag) | c6b0a4e7，已双全量验证并合入推送
20261226-201100-opt-wave44-handoff-workflow-planlint | 2026-12-26 | 持续优化第 44 波：修复 workflow_recommend 动态 DSH 提供方漏匹配与单次迭代器耗尽、handoff 未提交事务 WAL 不可见与缺失 _OWNER_MARKER 释放分离 HEAD、plan_lint 目录前缀与通配符重叠漏报；双平台全量回归 5,338 passed（92.9s）并合入推送 | [LOG.md](LOG.md#20261226-201100-opt-wave44-handoff-workflow-planlint) | 9a3bf9c0，已全量验证并合入推送
20261226-202100-opt-wave45-asst-rfc-winicon-lessons5 | 2026-12-26 | 持续优化第 45 波：全仓剩余后端模块收口——修复 assistant_profile Windows \\?\ 路径绕过、assistant_transport 流式无字节上限、assistant_telemetry 浮点 inf 溢出、rfc_checker 制表符标题层级归零、windows_icon stop 超时句柄/HICON 并发销毁，并沉淀第 37–44 波 5 条工程经验（总计 127 条）；双平台全量回归 5,343 passed（96.9s）并合入推送 | [LOG.md](LOG.md#20261226-202100-opt-wave45-asst-rfc-winicon-lessons5) | 6d266a41，已全量验证并合入推送
20261226-202400-opt-wave46-scripts-overlap-90s-regression | 2026-12-26 | 持续优化第 46 波：修复 run_tests_parallel Windows 默认并发泄漏至 WSL2、wsl_trial BrokenPipeError 掩盖 guest.err 与 wsl_trial_guest killpg TOCTOU 竞态；将 8 个静态 Windows 模块与 WSL2 并发执行并将 WSL2 上限提至 24，双平台全量回归 5,348 passed 再刷新低至 90.8s（较第 18 波提速 261.0s / -74.2%）并合入推送 | [LOG.md](LOG.md#20261226-202400-opt-wave46-scripts-overlap-90s-regression) | 536ee636，已全量验证并合入推送
20261226-205100-opt-wave47-cross-module-lifecycle-api-contracts | 2026-12-26 | 持续优化第 47 波：跨模块深度审计修复 5 处真实缺陷——web_recovery 不再把验后失败的 AI 提交误判为就绪人工交接、milestone_recovery 决定出口发 DEFERRED 避免恢复冲突与卡死、handoff 清理失败改暂停保留交接成果、MobileWorkbench 无人值守修订补齐 unattended.confirmation 与工作区绑定、assistant telemetry 补齐 expected_workspace 校验；双全量 5,354+4,499 passed 并合入推送 | [LOG.md](LOG.md#20261226-205100-opt-wave47-cross-module-lifecycle-api-contracts) | 49cf68a6，已双全量验证并合入推送
20261226-190607-studio-ux-01 | 2026-12-26 | 签收变更、批注定位与大样本交互基线 | [LOG.md](LOG.md#20261226-190607-studio-ux-01) | 进行中
20261226-193821-studio-ux-nav | 2026-12-26 | 签收路径检索、批注定位与大变更浏览，六项门禁及浏览器实测 | [LOG.md](LOG.md#20261226-193821-studio-ux-nav) | 9ac9820e，已自测待用户验收
20261226-194048-studio-ux-live | 2026-12-26 | 交接和时间线接手修复、任务检索与重复请求基线 | [LOG.md](LOG.md#20261226-194048-studio-ux-live) | 进行中
20261226-195536-studio-ux-review | 2026-12-26 | 已核对交接、时间线、Ctrl+K 的评审与实测，继续画布和大文件 | [LOG.md](LOG.md#20261226-195536-studio-ux-review) | 2f4f6a4e，02 与 03 已自测待用户验收
20261226-200659-studio-ux-canvas | 2026-12-26 | 远端定位、交接匹配与 300 任务重绘基线 | [LOG.md](LOG.md#20261226-200659-studio-ux-canvas) | 31a0810a，05 已自测待用户验收
20261226-202158-studio-ux-updates | 2026-12-26 | 按需请求通过评审与整合定向复测，长文件、画布、时间线、快照持续验证 | [LOG.md](LOG.md#20261226-202158-studio-ux-updates) | f6739158，04 已自测待用户验收
20261226-204005-studio-ux-review | 2026-12-26 | 大文件渐进显示合入，保留画布渠道名、简报重复请求与时间线低高度的复现 | [LOG.md](LOG.md#20261226-204005-studio-ux-review) | 4b2979bf，06 已自测待用户验收，其余继续
20261226-210130-studio-ux-snapshots | 2026-12-26 | 精简工作台事件传输和缺失回执计时，复核时间线与首屏重复请求 | [LOG.md](LOG.md#20261226-210130-studio-ux-snapshots) | 09、13 已自测待用户验收，其余继续
20261226-213152-studio-ux-interactions | 2026-12-26 | 时间线、历史取数、画布与签收查找、长对话及蓝图输入验证 | [LOG.md](LOG.md#20261226-213152-studio-ux-interactions) | 08、10、11、14、15 已自测，窄窗签收待修
20261226-213539-studio-ux-open | 2026-12-26 | 恢复新项目卡在检查页的现场，复核历史请求、离线及并发问题 | [LOG.md](LOG.md#20261226-213539-studio-ux-open) | 本机前端已恢复，18 终审及 16 后续、20、21 继续
20261226-214800-opt-wave48-studio-hotpath-perf-vitest-overlap | 2026-12-26 | 持续优化第 48 波：Studio 后端热接口大幅提速（count_human_interventions 71.6x、derive_inbox 4.6x、derive_briefing 3.1x、get_presets 3.3x、get_runs_list_data 3.2x，单连接批查消除 N+1），消除 Vitest 25 个空转子进程与 MaxListenersExceededWarning，并将全部 18 个静态/必跳过 Windows 模块纳入单批并发重叠；双全量 5,357+4,499 passed 并合入推送 | [LOG.md](LOG.md#20261226-214800-opt-wave48-studio-hotpath-perf-vitest-overlap) | 6d50c57f，已双全量验证并合入推送
20261226-220501-studio-ux-sync | 2026-12-26 | 修复新项目检查卡住，合流批量读并核对独立启动包与长历史 | [LOG.md](LOG.md#20261226-220501-studio-ux-sync) | 本地 68b45f5c 已自测待用户验收，后续提速继续
20261226-220100-opt-wave49-remote-auth-lock-pair-toctou-77s | 2026-12-26 | 持续优化第 49 波：修复远端会话被吊销/跨标签登出/禁用后不锁回 RemoteLoginView、assistantStore 切工作区与在途校验竞态、web_auth 禁用期配对码签发/兑换 TOCTOU 竞态与 web_assistant 无时区时间戳本地偏移；双平台全量回归首破 80 秒达 77.9s（5,360+4,504 passed，累计提速 273.9s / 4.51x）并合入推送 | [LOG.md](LOG.md#20261226-220100-opt-wave49-remote-auth-lock-pair-toctou-77s) | b6aff5dd，已双全量验证并合入推送
20261226-221500-opt-wave50-win-cwd-hijack-git-timeout-launcher | 2026-12-26 | 持续优化第 50 波：全仓堵住 Windows CWD 可执行文件劫持（git/taskkill/powershell/explorer/wsl.exe/shutil.which 及空回退，新增 15 条专项测试），为 git_ops 核心调用补齐超时并转换 GitError，加固 studio_launcher 异常进程树回收、.cmd cwd 与超时以及测试脚本中断清理；双平台全量回归 5,381 passed（85.7s）并合入推送 | [LOG.md](LOG.md#20261226-221500-opt-wave50-win-cwd-hijack-git-timeout-launcher) | 740c2ef2，已全量验证并合入推送
20261226-222100-opt-wave51-lessons5-132-full-audit-closeout | 2026-12-26 | 持续优化第 51 波：沉淀第 45–50 波 5 条新工程经验（ENG-018、WIN-023、TEST-017、SAFE-009、DATA-013，经验库增至 132 条）；前端 lib/data/types/main.tsx 与打包/安装脚本/契约健康检查全部确认 0 缺陷；双平台全量回归 5,381 passed（78.0s）并合入推送 | [LOG.md](LOG.md#20261226-222100-opt-wave51-lessons5-132-full-audit-closeout) | 85141bd1，已全量验证并合入推送
20261226-223301-studio-entry-release | 2026-12-26 | 独立工作树合流到第 51 波，验证启动器、项目入口与双平台回归 | [LOG.md](LOG.md#20261226-223301-studio-entry-release) | 已自测待用户验收，冷启动和慢检查继续
20261226-225155-studio-entry-races | 2026-12-26 | 固定两种切换时序，实测目标路径独写、等待时编辑和保存失败恢复 | [LOG.md](LOG.md#20261226-225155-studio-entry-races) | 隔离样例已测，正式代码待自举和整合
20261226-223700-opt-wave52-nosniff-flakes-git-template-77s | 2026-12-26 | 持续优化第 52 波：web_server 补齐 X-Content-Type-Options: nosniff 安全响应头（净增 +1 行），消除 3 处实测历史抖动（含 16.7% assistant_telemetry 轮转竞态），清理测试冗余 sleep 与补齐 poll_interval=0.01，并在 4 组核心 Git 夹具中引入模板目录缓存减少 7,189 次 Git 子进程；双平台全量回归 5,381 passed 再刷新低至 77.4s 并合入推送 | [LOG.md](LOG.md#20261226-223700-opt-wave52-nosniff-flakes-git-template-77s) | 21982fd5，已全量验证并合入推送
20261226-225300-opt-wave53-git-repair-commit-perf-75s | 2026-12-26 | 持续优化第 53 波：生产 git_ops 修复提交路径 8 项无损子进程削减（单次修复提交 Git 子进程 39 次降至 18 次 / -54%，全部 TOCTOU 守卫完整保留），全仓 8 份核心文档 211 处本地链接与引用核验 0 缺陷；双平台全量回归 5,382 passed 再刷新低至 75.0s（较第 18 波提速 276.8s / 4.69x）并合入推送 | [LOG.md](LOG.md#20261226-225300-opt-wave53-git-repair-commit-perf-75s) | a7aabaf1，已全量验证并合入推送
20261226-231004-studio-entry-trace | 2026-12-26 | 合流至第 53 波，实测从启动器到编辑、跨项目草稿和并发推荐 | [LOG.md](LOG.md#20261226-231004-studio-entry-trace) | ready 已自测待用户验收，实验候选待独立评审
20261226-230900-opt-wave54-sealed-candidate-review-perf-74s | 2026-12-26 | 持续优化第 54 波：消除 restore_candidate_checkout/_review_milestone_candidate/_run_v1_review/validate_candidate/_retired_gate_checkout 5 处背靠背冗余封存候选与评审工作区 Git 子进程（engine_review.py 严守 1,500 行，保留全部 TOCTOU 守卫）；双平台全量回归 5,382 passed 再刷新低至 74.4s（较第 18 波提速 277.4s / -78.9% / 4.73x）并合入推送 | [LOG.md](LOG.md#20261226-230900-opt-wave54-sealed-candidate-review-perf-74s) | e6b61825，已全量验证并合入推送
20261226-231500-opt-wave55-lessons2-134-studio-smoke-20of20 | 2026-12-26 | 持续优化第 55 波（7 小时连续优化收官）：沉淀第 52–54 波 2 条工程经验（GIT-008、TEST-018，经验库增至 134 条），隔离实例实机安全复验 20/20 全绿（含 nosniff/CSP/X-Frame-Options/路径遍历/远端鉴权全链路）；最终双全量 5,382+4,504 passed（75.3s）并合入推送 | [LOG.md](LOG.md#20261226-231500-opt-wave55-lessons2-134-studio-smoke-20of20) | c24d07f8，已双全量验证并合入推送
20261226-234135-studio-entry-waits | 2026-12-26 | 同步主线 55，验证慢请求、草稿与连续重试占满连接的问题 | [LOG.md](LOG.md#20261226-234135-studio-entry-waits) | ready 已自测待用户验收，慢检查样例继续验证
20261226-235536-studio-entry-recovery | 2026-12-26 | 验证慢检查主动释放读取请求，复现旧项目锁住新目录和小窗错误不可见 | [LOG.md](LOG.md#20261226-235536-studio-entry-recovery) | 隔离验证完成，产品待自举和独立审核
20261227-001700-studio-entry-git | 2026-12-27 | 减少打开项目的 Git 调用，临时仓库切换中位 588 → 310.5 ms | [LOG.md](LOG.md#20261227-001700-studio-entry-git) | 24 已自测待用户验收，入口恢复继续自举
20261227-003800-studio-entry-scans | 2026-12-27 | 合并入口服务商读取和同键工具扫描，保留主线校验，登记两次交接 | [LOG.md](LOG.md#20261227-003800-studio-entry-scans) | 20、26、30 已自测待用户验收，入口联测在途
20261227-005300-studio-entry-locks | 2026-12-27 | 项目切换和冲突不再阻塞其他读取，记录首次加载恢复和路径重试联测 | [LOG.md](LOG.md#20261227-005300-studio-entry-locks) | 44 已自测待用户验收，其余在独立验收树或自举中
20261227-013000-studio-entry-collaboration | 2026-12-27 | 合入阵容来源和草稿冲突保护，记录 116 次切换及组合检查失败样本 | [LOG.md](LOG.md#20261227-013000-studio-entry-collaboration) | 21、29 已自测待用户验收，入口恢复和扫描整合继续
20261227-021228-entry-preset-ready | 2026-12-27 | 合入项目选择、后台预设和多窗口保护，记录真实目录与 4.5 秒延迟结果 | [LOG.md](LOG.md#20261227-021228-entry-preset-ready) | 已自测待用户验收，慢工具优化继续
20261227-024827-draft-interleave | 2026-12-27 | 记录真实路径慢扫描对照、恢复稿与交叉重查复现、工具探测和断连复核 | [LOG.md](LOG.md#20261227-024827-draft-interleave) | 接管续修中，未交付未签收候选
20261227-033015-draft-retry-checks | 2026-12-27 | 区分目标目录锁等待与工具扫描，复测确认阵容、连续冲突和本机历史边界 | [LOG.md](LOG.md#20261227-033015-draft-retry-checks) | 接管与复审中，用户运行实例未改
20261227-042500-open-under-load | 2026-12-27 | 隔离实测 31 个挂起请求、草稿恢复、目录归属及输入重绘，记录剩余并发场景 | [LOG.md](LOG.md#20261227-042500-open-under-load) | 接管与复审中，尚未切换服务
20261227-050700-open-coordination | 2026-12-27 | 重查连点、草稿跨目录恢复、配额刷新与长文本和模型目录实测 | [LOG.md](LOG.md#20261227-050700-open-coordination) | 独立接管与复审中，未切换服务
20261227-035104-m1-lineup-response | 2026-12-27 | 修复阵容保存测试的响应模拟 | [LOG.md](LOG.md#20261227-035104-m1-lineup-response) | 已自测待门禁及用户验收
20261227-053034-ux35-recovery | 2026-12-27 | 35 移动端草稿恢复与重置冲突，373 项通过 | [LOG.md](LOG.md#20261227-053034-ux35-recovery) | 已自测待验收
20261227-053406-ux35-dock | 2026-12-27 | 底栏 JSON 高亮后完整文本回归，66 项通过 | [LOG.md](LOG.md#20261227-053406-ux35-dock) | 已自测待验收
20261228-042956-ux39-legacy-refresh | 2026-12-28 | 旧宿主重查更新目录，绑定会话拒绝异路径 | [LOG.md](LOG.md#20261228-042956-ux39-legacy-refresh) | 定向自测通过，待门禁与验收
20261227-043048-ux45-readiness | 2026-12-27 | 45 重查区分跨目录阻塞与同目录部分就绪 | [LOG.md](LOG.md#20261227-043048-ux45-readiness) | 已自测待门禁及用户验收
20261227-053442-ux68-ascii | 2026-12-27 | UX 68 修正三条英文等待提示，i18n 26/26 | [LOG.md](LOG.md#20261227-053442-ux68-ascii) | 已自测待用户验收
20261227-054200-legacy-folder-retry | 2026-12-27 | 复现旧服务切换目录停滞，复测草稿恢复、慢态排版和模型选择器 | [LOG.md](LOG.md#20261227-054200-legacy-folder-retry) | 联合验证中，未替换服务
20261228-043000-ux-finish | 2026-12-28 | 收尾既有项目打开、草稿保护与目录同步，核对中断后恢复的评审 | [LOG.md](LOG.md#20261228-043000-ux-finish) | 集成自测中，未发布
20261228-045800-ux-combined | 2026-12-28 | 合并项目打开和重查、目录切换和同步，记录独立分支与联合验证差异 | [LOG.md](LOG.md#20261228-045800-ux-combined) | 合并自测中，未替换用户环境
20261228-052030-ux-ready | 2026-12-28 | 交付项目慢检查提前输入、草稿恢复、跨目录重查和读取优化，记录最终回归及对照耗时 | [LOG.md](LOG.md#20261228-052030-ux-ready) | 已自测，待用户验收
