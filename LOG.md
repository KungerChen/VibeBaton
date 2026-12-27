# VibeBaton 施工日志

只在末尾追加，不改写旧条目。目录见 `LOG-INDEX.md`。

## L0001 2026-11-25 模型目录：按退役日期下架、同步降噪、每日后台同步、Claude 真实 ID

**目的**：让「自定义角色分工」的模型下拉覆盖主流在役模型、每天自动更新一次，且只给已配置供应商展示能实际调用的模型。范围限定在现有供应商（claude_sub / codex_sub / openai_http / gemini_sub / gemini_http / dsh_opencode / dsh_deepseek），不新增供应商、不改 `baton.toml` 数据模型，数据源仍是 LiteLLM feed。

**改动文件**：
- `src/vibebaton/model_catalog.py`：退役判断、第一方行筛选、降噪、标签/rank、`last_error`、`start_daily_sync`、Claude ID 改名、旧版 OpenAI 模型只挂 `openai_http`。
- `src/vibebaton/web_server.py`：`VibeBatonWebServer.serve_forever` 启动每日同步线程；`GET /api/models/catalog` 不再按请求起同步线程。
- `web/src/components/guided/GuidedSetupStep.tsx`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`：stale 时 30s 后重拉一次目录；同步失败提示；内置目录缩为推荐模型；按 provider 命令模板隐藏不生效的模型/思考强度下拉。
- 测试：`tests/test_model_catalog.py`（3 → 19 个）、`tests/test_web_server.py`（+2）、`GuidedSetupStep.test.ts`（+5）。

**决策原因**：
- `deprecation_date` 原来只要存在就丢弃，误删在役模型；改为解析日期、<= 今天才算下架，解析失败视为在役。下架 ID 存入缓存 `retired_ids`，用于隐藏同名内置条目。
- 只采纳第一方行（anthropic / openai / gemini / deepseek）。Gemini 取 `gemini/` 前缀行（Gemini API），因为裸 ID 行多为 Vertex，且退役日期不同（如 gemini-2.5-pro：Vertex 2026-10-20，Gemini API 2026-12-01）；gemini-4 系列也只出现在 `gemini/` 前缀下。
- 实测 feed 后补充过滤：`ft:` 微调、gemma / lyria / genie 等同供应商非本家族产品；并修正 `"gemini"` 含子串 `"mini"` 导致所有同步 Gemini 被判为 eco 的问题（改为按 `-` 分词匹配）。
- 旧格式缓存（无 `retired_ids`）视为过期以触发一次重抓，否则升级后最多 24h 仍显示旧的噪音列表（实测本机即如此）。
- 同步由服务启动时的 daemon 线程负责（立即一次、之后每小时检查、满 24h 才抓），GET 只报告 stale，避免重复抓取和测试联网；仍保留 `VIBEBATON_DISABLE_MODEL_SYNC=1`。
- 实测 `claude -p --model opus-5.5` / `fable-5.2` 返回 "issue with the selected model"（0 消耗）；`claude-opus-5-5`、`claude-sonnet-5-5`、`claude-haiku-5-5` 正常；`claude-fable-5-2` 打印 unrecognized_model 警告但实际执行成功。故内置 ID 改为真实 ID，与同步条目自然去重。
- 本机 Codex 自身模型列表（`~/.codex/models_cache.json`，client 0.171.0）只含 gpt-6.x / gpt-5.6 系列，故 7 个旧版 OpenAI 内置条目改为只挂 `openai_http`；同步来的 OpenAI 条目无法逐个确认，保持两者都挂。
- 前端内置目录与后端重复维护 30 条 → 只保留推荐模型作离线兜底，完整列表以后端为准。
- 放弃方案：读取 `~/.codex/models_cache.json` 动态拆分 Codex 模型（新增功能、超出范围）；为旧 `opus-5.5` 等覆盖值做别名迁移（涉及配置数据，留给用户决定）。

**验证**：
- 已验证：后端指定 6 个测试模块 207 个测试通过（需 `PYTHONPATH=src`）；前端 vitest 692 通过、`tsc --noEmit` 通过、`npm run build` 成功；用真实 feed 同步得到 54 条同步模型、4 个内置条目被下架隐藏；实际启动 Studio 服务后 3 秒内后台线程完成抓取，缓存升级为新格式。
- 未验证：引导界面中下拉隐藏/失败提示的实际渲染（仅单元测试覆盖）；gemini CLI / dsh 的实际调用。

**commit**：8746ba9

## L0002 2026-11-25 旧 Claude 模型 ID 覆盖值自动迁移

**目的**：L0001 把内置 Claude ID 改成真实 ID 后，已保存的旧覆盖值（如 `claude_sub:opus-5.5@high`）仍会被 `claude --model` 拒绝，需要自动映射到新 ID。

**改动文件**：
- `src/vibebaton/config.py`：新增 `_LEGACY_CLAUDE_MODEL_IDS`，`resolve_role` 在应用覆盖值后，对 `claude_sub` 把 `fable-5.2` / `opus-5.5` / `sonnet-5.5` / `haiku-5.5` 映射为真实 ID，保留 `@effort` 后缀。
- `tests/test_core.py`：新增 1 个测试。

**决策原因**：
- 引导页的分工只存在页面内存中，不落盘；旧 ID 真正留存的地方是数据库里已有运行的 `model_overrides_json`，以及手填的覆盖 JSON / CLI / MCP 参数。这些路径都经过 `resolve_role`，所以只在这一处映射，不改写数据库、不动前端。
- 仅对 `claude_sub` 生效，其他供应商的同名 ID 原样保留；`baton.toml` 里角色自身的 `model` 不做映射（不在本次要求内）。
- 放弃方案：批量改写数据库历史记录（不可逆，且历史记录应保持原样）。

**验证**：
- 已验证：新测试先失败后通过；后端指定 6 个模块加 `tests.test_core` 共 213 个测试通过（`PYTHONPATH=src`）；前端 vitest 692 通过、`tsc --noEmit` 通过、`npm run build` 成功。
- 未验证：用旧覆盖值实际恢复一次历史运行。

**commit**：839f0e7

## L0003 2026-11-25 模型目录准确性：订阅 CLI 以自身报告为准、恢复 DSH 下拉、数据清理

**目的**：让「自定义角色分工」只展示各供应商实际能调用的模型与强度，修复上一轮把 DSH 下拉隐藏的回归，并让默认推荐落在可用模型上。

**改动文件**：
- `src/vibebaton/model_catalog.py`：`parse_gemini_model_list` / `parse_codex_models_cache` / `probe_cli_models`（每日同步时探测并写入缓存 `cli_models`，读目录时 `_apply_cli_models` 套用）；条目新增 `provider_efforts`；数据源成功同步时，本家族里完全缺席的内置条目视为下架（`_FEED_ABSENCE_EXEMPT_IDS` 豁免 `deepseek-v4.1-flash`）；排除 `claude-mythos-*`；DeepSeek 拆渠道（只认数据源无前缀行 → `dsh_deepseek`；`dsh_opencode` 只列 patch yml 的两个 DeepSeek 模型；新增内置 `deepseek-v4-flash`）；标签统一由 `_model_label` 生成；`_rank_catalog` 把同步与内置模型按版本统一排序；`luna`/`terra` 归 eco；`recommend_role_assignment` 在供应商缺该模型时回退到该供应商同档位模型。
- `src/vibebaton/web_server.py`：手动同步也刷新 CLI 列表（`server.cli_model_probe` 可注入）。
- `src/vibebaton/pricing.py`：`@ultra` 后缀在计价时剥离。
- `web/src/components/guided/GuidedSetupStep.tsx`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`、`GuidedSetupStep.css`：`providerTemplateSupport` 识别读取 `VIBEBATON_MODEL` 的 DSH patch；`effortOptionsFor` / `coerceEffort` 按模型过滤强度（含 Ultra）；强度不支持时显示一句原因；`recommendRoleSpec` 与后端一致；「历史 / 同步」两组合并为「更多可选模型」按 rank 排列；离线内置目录标签同步。
- 测试：`tests/test_model_catalog.py`（+15，改 3 个旧断言）、`tests/test_web_server.py`（+1）、`GuidedSetupStep.test.ts`（+4）。

**决策原因**：
- Gemini 的 `auto` 直接由解析正则排除（只认 `gemini-` 开头的行），比单独给 `auto` 造标签/档位更简单；`auto` 本身不是固定模型。
- Codex 只取 `visibility == "list"` 的条目：本机缓存里 `gpt-reserve`、`codex-auto-review` 都是 `hide`，与 Codex 自己的选择器一致，不写死名单。
- 探测只在同步里做（每日 + 手动强制同步），GET 只读缓存；`sync_model_catalog` 的 `cli_probe` 默认 None（保留旧列表），只有 Studio 的后台线程和手动同步传入真实探测，测试全部注入假数据。缺 `cli_models` 的旧缓存视为过期，升级后立即重抓一次。
- 实测在 Studio 进程里 Gemini CLI 输出带 ANSI 粗体（启动环境带 FORCE_COLOR），解析前先去掉 ANSI 转义；该问题只在真实服务器里出现，命令行直跑看不到。
- `ultra`：`format_command_template` 原样替换 `{effort}`，`resolve_role` 不校验强度，步进阶梯对不认识的强度不加更高档（安全），故可透传；只补了计价剥离后缀。
- 「缺席即下架」只在数据源含该家族行时生效，避免数据源格式变化把整个家族清空；旧测试里「同步后仍保留 gpt-4o」的断言与新需求冲突，已改。
- 下拉分组：合并历史与同步组，才能真正体现「同步与内置统一按版本排序」；`modelGroupSynced` 文案随之删除。
- 放弃：patch yml 里的 GLM-5.3 / GLM-5.2 暂不列入 `dsh_opencode`（会引入新家族，留给用户决定）；DSH 各模型的强度子集（flash: low/high/max，pro: high/max）未过滤。

**验证**：
- 已验证：新测试先失败后通过；后端指定 7 个模块 + `tests.test_pricing` 共 242 个测试通过；前端 vitest 696 通过、`tsc --noEmit` 通过、`npm run build` 成功。
- 已验证（真实数据）：本机 Studio 强制同步后，`gemini_sub` 只剩 Gemini 3.5 Flash / 3.1 Flash Lite / 2.5 Pro，`codex_sub` 10 个（无 reserve / auto-review），GPT-6.2 Sol 强度含 Ultra；引导页 L0 默认变为 `gemini_sub` + Gemini 2.5 Pro 并显示「该 CLI 不支持设置思考强度」，DSH 行模型与强度下拉恢复。
- 未验证：选 Ultra 实际跑一次 Codex 任务。

**commit**：6548e80

## L0004 2026-11-25 头脑风暴「你想做什么」：结构化场景、项目摘要、平实提示词、使用引导页 L0 模型

**目的**：让不熟悉工程的使用者第一条消息就写清结果、对象、边界和完成标准；让模型了解项目概况且不臆造路径；头脑风暴使用引导页选定的 L0 模型。

**改动文件**：
- `src/vibebaton/brainstorm.py`：场景由 5 个扩到 11 个（新增 performance / ui_redesign / dependency_upgrade / write_docs / script_or_data / not_sure），统一用 `_scenario` 生成「开头一句 + 四行提示」；`_SYSTEM_PROMPT` 增补非工程师、主动建议验证命令、不臆造路径、大任务先做第一步四条；新增纯函数 `project_context`（上限 4000 字符）并在 live 路径写入提示词；`_provider_dispatch` 接受 `model_overrides`，先试 L0 选择再按原逻辑；离线草稿跳过未填写的提示行；场景开头不再把整段模板写进 "Starting scenario"。
- `src/vibebaton/web_server.py`：`/api/brainstorm/chat` 接受 `model_overrides` / `role_providers`；把 run start 里同样的校验与合并抽成 `_lineup_overrides` 供两处复用。
- `web/src/components/guided/GuidedBrainstormStep.tsx`、`brainstormScenarios.json`（新）、`GuidedBrainstormStep.css`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`：前端直接 import 场景 JSON；占位文字改为具体示例，输入框上方加一行「写什么最有用」；`sendBrainstormTurn` 附带 lineup 的 L0 选择；输入框加高到 6 行容纳模板。
- 测试：`tests/test_guided_api.py`（+10）、`GuidedBrainstormStep.test.ts`（+2）。

**决策原因**：
- 去重方式：后端 `SCENARIOS` 为准，前端 import 同目录的 JSON 镜像，后端测试断言两者完全相等。放弃新增 GET 接口（首屏会先空再出现场景卡，还要处理加载失败），也放弃让 Vite 直接 import 仓库外的文件（dev server 的 fs.allow 会拦）。
- 四行提示统一为「想达到的结果 / 给谁用、会影响谁 / 不能动的东西 / 怎么算完成」，各场景只换开头一句，模板一致便于离线解析：「不能动」命中现有约束词，命令行能被验证命令提取识别。
- 项目摘要只读 README 前 20 行（跳过 HTML 与徽章行）、根目录与一级子目录的 `package.json` scripts、`pyproject.toml`；目录列表只列名称。跳过 `.git`/`node_modules`/`.baton`/`.venv` 等，名称像 `.env`、credential、secret、token、`*.pem`/`*.key` 的既不列出也不读取。模型仍在临时目录运行。
- L0 传参：前端有显式 `model_overrides` 时只发它，否则发 `role_providers`；后端解析失败（未知供应商）或该供应商未就绪时退回原有的按角色顺序探测；什么都不传时行为不变。
- 提示词避开了反居高临下检查（`CONDESCENDING`）里的词。

**验证**：
- 已验证：后端新测试先失败后通过（「README 跳过徽章 / 相对路径项目名」两条在本机真实运行后补测试再修）；后端指定 7 个模块 238 个测试通过；前端 vitest 698 通过、`tsc --noEmit` 通过、`npm run build` 成功。
- 已验证（真实页面）：本机 Studio 引导页显示 11 个场景卡，点击「Make it faster」填入 5 行模板，提示行显示；点「发送」时请求体带 `model_overrides: {brainstorm_and_final_gate: "gemini_sub:gemini-2.5-pro@medium"}`（用页面内临时桩拦截，未真正调模型）；离线请求返回 200，空提示行未进入草稿。
- 已验证：`project_context` 对本仓库的输出不含敏感文件名，命令检测到 `web/package.json` 的 scripts。
- 未验证：真实模型按新提示词对话的效果（会消耗订阅额度，未调用）；手动步骤：引导页选好团队 → 第 2 步选一个场景 → 只填结果不填验证命令发送，看回复是否主动给出一条命令并解释。

**commit**：b0a04a2

## L0005 2026-11-25 图标按尺寸从 SVG 渲染；任务栏发糊的原因实测与结论

**目的**：让各尺寸图标边缘清晰、铺满画布；判断 `--app` 窗口任务栏图标发糊能否通过声明或 `WM_SETICON` 解决。

**改动文件**：
- `scripts/render-icons.py`（新）：用本机 Chrome/Edge headless（临时独立 profile）在 canvas 上按 16/24/32/40/48/64/128/192/256/512 每个尺寸分别光栅化 `favicon.svg`，取原始 RGBA 后用标准库编码 PNG（逐行选滤波 + zlib 9）并打包 `favicon.ico`（≤48 用 32 位 BMP 帧，≥64 用 PNG 帧，与原文件布局一致）。≤24 px 用简化图形：去掉 0.18 透明度描边与握把短线，接力棒加粗。
- `web/public/favicon.ico`、`icon-32/48/64/192/256/512.png`：重新生成。
- 未改：`index.html`、`manifest.webmanifest`、`desktop_app.py`、`launch-studio.ps1`。

**决策原因**：
- 本机 Edge headless 的 `--dump-dom` / `--screenshot` 均无输出（退出码 0），Chrome 正常，故脚本依次尝试已安装的 Chromium 浏览器，取第一个返回结果的。
- canvas 直接编码的 PNG 偏大（512 达 272 KB），改为取像素后自行编码，512 降到 49 KB。
- 小尺寸简化依据：并排放大比较 16/24/32，原图在 16/24 时握把变灰斑、细描边让边缘发脏，32 正常，故只在 ≤24 简化。
- 任务栏实测（隔离 profile 启动 `--app` 窗口，用 Win32 `WM_GETICON` 读出图标并导出像素，本机 DPI 216 即 225%）：Chromium 设的 `ICON_BIG` 为 72×72、`ICON_SMALL` 为 36×36，但清晰度远低于同尺寸理想渲染（梯度指标 ~100 对 744），即由 16 dip favicon 放大而来。依次测试「原声明 / 只声明 256 PNG / 只 SVG / 只 ICO / 256+SVG」，新旧图标下结果都一样发糊，所以只调声明无效，声明保持不变。
- `WM_SETICON` 实测：设置后立即读回是清晰的 72×72，但 20 秒后页面标题变化，Chromium 又换回自己的模糊图标。一次性设置无效；要生效需要在窗口存续期间持续重设（后台线程轮询或 WinEvent 钩子），属于更大的行为新增，未实现，留给用户决定。

**验证**：
- 已验证：逐个查看 192/256/512 原图与 16–64（含 ICO 内 BMP/PNG 帧解码后放大 6 倍）拼图，图形铺满、边缘清晰、方向正确；后端指定 7 个模块 238 个测试、前端 vitest 698、`tsc --noEmit`、`npm run build` 全部通过。
- 已知的旧失败：`tests/test_web_fullstack.py` 断言 ICO 帧数为 3，HEAD 上的 ICO 已是 8 帧（f77f397 起），本轮前就失败，未改动。
- 未验证：任务栏的肉眼效果（会话内看不到任务栏）。快捷方式图标引用的是仓库内 `web\public\favicon.ico`，无需重新运行 `-CreateShortcut`；若桌面快捷方式仍显示旧图，运行 `ie4uinit.exe -show` 刷新 Windows 图标缓存。

**commit**：341f9cb

## L0006 2026-11-26 引导模式蓝图：一句话起步、一次一问、清单逐项点亮

**目的**：把引导模式第二步从「11 个场景按钮 + 四栏空模板 + 0–100 就绪度」改成对非工程师友好的对话：一句话起步，AI 每轮只问一个问题并给可点选项，右侧五项清单逐项点亮；实时调用失败不再静默降级。

**改动文件**：
- `src/vibebaton/brainstorm.py`：`BrainstormTurnResult` 新增 `guide`（question / options ≤4 / 五项固定顺序 checklist：what、who、scope、limits、done，状态 clear|assumed|open）与 `error`；系统提示词改为「先复述、只问一个问题、不确定就自己假设并标 assumed、另输出 ```guide JSON 块」，称呼不再用 Lead Architect；解析并校验 guide 块（未知 id 丢弃、缺项补 open、非法状态视为 open、选项截到 4 个并过滤「不确定」类选项），缺失或非法时由 RFC 章节推导保底值；实时失败时仍返回离线结果，但 `error` 给出 ≤200 字符、屏蔽密钥的原因；离线模式按清单顺序逐项提问（中英文固定问题 + 3 个选项），「不确定/你定」类回答记为 assumed 且不写进 RFC；回答了「怎么算完成」时若项目有检测到的测试命令（优先含 test 的）就写入验证块；蓝图「改一下」发来的消息更新对应项而不是当作当前问题的答案；`SCENARIOS` 的 prompt 改为一句自然的示例开场白，删除 `_SCENARIO_FIELDS_*`、`_is_blank_field`、`_offline_reply`。
- `web/src/components/guided/brainstormScenarios.json`：同步新开场白。
- `web/src/components/guided/GuidedBrainstormStep.tsx` / `.css` / `.test.ts`：重写。开场为一个输入框 + 4 个示例（其余收进「更多灵感」），示例不覆盖用户自己写的内容；回复下方显示选项按钮 + 固定「我不确定，你帮我定」；Enter 发送、Shift+Enter 换行、输入法组字时不发送；右侧五项清单（三种状态样式、「已明确 N/5」、每项「改一下」预填并聚焦）、完整文档收进「查看技术文档」；开工前列出 AI 代定的假设，未就绪时用平实语言说明还差什么；`turn.error` 与请求异常都可重试（不重复追加用户消息、不丢输入）；分阶段等待文案；打字机效果（2–4 秒放完、点击立即显示、选项与清单放完后才更新、开关存 localStorage、尊重 prefers-reduced-motion、只播最新一条）；对话按项目路径存 localStorage，可「重新开始」。纯逻辑均导出并单测；删除 `readinessTone`。
- `web/src/components/guided/GuidedWorkbench.tsx`：蓝图步骤也读取工作区路径，并以 `projectPath` 传给蓝图组件。
- `web/src/api/client.ts`（+ `client.test.ts`）：新增 `BrainstormGuide`、`ChecklistItem` 等类型。
- `web/src/i18n/messages.ts`：`guided.brainstorm` 键整体替换，中英文键位一致，EN 仅 ASCII，不出现 RFC / 就绪度 / 交付物。
- `tests/test_guided_api.py`：新增 `BrainstormGuideTests`（合法/缺失/非法/多余 id、guide 在 RFC 前后、离线逐项提问顺序与确定性、双语、已给信息直接点亮、「改一下」、标签与前端文案一致）与失败可见、密钥屏蔽测试；更新场景与响应字段契约。

**决策原因**：
- 「就绪度」量的是章节格式，不是需求是否想清楚，所以清单另起一套 guide 契约；开工条件仍用 `ready_to_launch`（`rfc_checker` 不动）。
- 离线模式判断某项是否已答，用「助手消息里含该项固定问题 → 下一条用户消息即答案」，加上原有句子分类（约束/非目标/命令）；保持同输入同输出。没有选择「每轮记录状态」的方案，因为对话本身就是唯一的状态来源，持久化与重试都更简单。
- 「怎么算完成」回答后自动写入项目已有的测试命令，否则离线用户永远无法开工；只取一条，优先含 test 的。
- 持久化只在发送成功/重新开始时写入，不用 effect 自动保存，避免切换项目时把旧对话写进新项目的键。
- 「改一下」的识别依赖前端文案（`关于「X」，我想改成：` / `About "X", I want to change it to:`），后端有测试校验两边文案一致。
- 多加了一个等待阶段「比平时久一些」（45 秒后），因为真实 CLI 常超过 40 秒。

**验证**：
- 已验证：后端指定 7 个模块 253 个测试通过；前端 vitest 714、`tsc --noEmit`、`npm run build` 通过。浏览器实测（`VIBEBATON_OFFLINE_BRAINSTORM=1`，临时演示仓库，中文界面）：开场与示例、Enter 发送、Shift+Enter 换行、打字机逐字出现且选项在放完后才出现、点击回复立即显示全文、点选项与「我不确定」（清单变为 AI 代你假设并在开工按钮上方列出）、「已明确 N/5」、打字机开关及其刷新后保持、「改一下」预填并聚焦、刷新后对话恢复且不重播、「查看技术文档」、「重新开始」清空本地存储、停掉服务后发送显示错误且输入保留、恢复服务后「重试」成功且用户消息只出现一次、回答完五项后开工按钮可用。实测中发现并修复两个问题：「改一下」消息被离线模式当成当前问题的答案；输入框已有自己的文字时点示例仍会切换场景。
- 未验证：真实模型是否稳定输出 ```guide 块（只有单测覆盖解析与保底）；`turn.error` 的界面提示只在单测/代码层面验证，浏览器里没有构造真实的实时失败；等待阶段文案在离线模式下一闪而过，未肉眼确认；`prefers-reduced-motion` 未实测；英文界面只看了开场页。

**commit**：d7e0a5b（后端契约）、c763ca5（前端重写 + 「改一下」修复）

## L0007 2026-11-26 离线蓝图：没有检查命令前不说「可以开工」；「给谁用」写进 RFC

**目的**：复核发现，空项目（无 package.json / pyproject.toml）离线走完五项后，回复说「可以开工」，但开工按钮是灰的，两者自相矛盾。另外核对「给谁用」是否进了 RFC 正文。

**改动文件**：
- `src/vibebaton/brainstorm.py`：`_offline_turn` 在五项都不再是 open、但 RFC 未达到 `safe_for_overnight` 且没有可识别的验证命令时，追加一个固定问题（中英文各一句），选项为 2–4 条 `rfc_checker` 能识别的命令（项目里检测到并被识别的命令优先，最多 2 条，含 test 的排前，再补 `python -m unittest`、`npm test`、`pytest`）。用户点选或输入命令后命令进入验证块，`done` 项的值变为该命令；回答「不确定」则取第一条并标为 assumed。「可以开工 / start building」的收尾句只在 RFC 真正就绪时出现，否则改为「看看右边的蓝图还差什么」。注入项目命令时也只取 `rfc_checker` 能识别的命令。`_compose_offline_rfc` 新增 `audience` 参数，在 Goals 概述后写一行 `Audience: …`（「不确定」时写默认假设并加 `(assumed)`）。
- `tests/test_guided_api.py`：新增复现测试（中英文两条完整流程、选命令后就绪、「不确定」取第一条）、命令选项排序测试、Audience 写入测试；离线逐项提问测试的结尾断言改为「无命令时继续追问、不说可以开工」。

**决策原因**：
- 不放宽开工门槛、不改 `rfc_checker.py`：由对话补上缺的命令，而不是放宽检查。
- 选项必须是检查器能识别的命令，否则点了之后仍无法就绪，会一直追问；`node --test` 之类不被识别的项目命令因此不进选项。
- 「给谁用」原先在 RFC 里只是 Goals 下一条孤立的 bullet（如 `- 只有我自己`），规划阶段看不出它的含义，所以改为显式的 `Audience:` 一行。只有当回答恰好是固定选项时才去掉那条孤立 bullet；用户自己输入的回答可能还带着别的需求（现有两轮测试即属此类），保留在 Goals 里，避免丢内容。

**验证**：
- 已验证：先写的测试在修复前失败 4 个、报错 1 个，修复后通过；后端指定 7 个模块 256 个测试、前端 vitest 714、`tsc --noEmit`、`npm run build` 全部通过。用复核里的场景（空项目，依次回答四项）直接调用：第五轮回复为检查命令问题、`ready_to_launch=False`；选 `python -m unittest` 后回复「可以开工」、`ready_to_launch=True`，RFC 含 `Audience: 只有我自己`。
- 未验证：本轮没有在浏览器里重走（前端没有改动）；真实模型路径不受影响，未测。
- 已知遗留（未改）：「怎么算完成」的非命令回答（如「我自己打开看一眼就行」）和「改一下」消息本身仍会作为 Goals 的一条 bullet 出现在 RFC 里。

**commit**：856d611

## L0008 2026-11-26 本机没有 Git 身份时，引导页初始化的仓库也能有第一份提交

**目的**：用户机器没有配置全局 `user.name` / `user.email` 时，引导页「开启版本记录」后仓库停在无提交状态（初始提交因 Author identity unknown 失败却被静默忽略），开工后引擎在 `git rev-parse --abbrev-ref HEAD` 处秒挂。

**改动文件**：
- `src/vibebaton/web_server.py`：新增 `_make_first_commit`：`git config user.name` / `user.email` 解析不到时写入仓库级默认身份（`VibeBaton` / `vibebaton@localhost`），已有身份（全局或本地）绝不覆盖，不碰全局配置；随后 `git commit --allow-empty` 做初始提交，不 `git add` 用户文件；失败时返回带 git 简短原因的错误。`_post_workspace_init_git`：新建仓库时不论目录是否为空都做初始提交；「已是仓库但无提交」时不重新 init，直接补身份并提交（`created=False`）；初始提交失败返回 500 而不是 200。`_post_run_start`：仓库是 git 但没有提交时，在保存 RFC、创建运行、启动 daemon 之前返回 400。
- `web/src/components/guided/GuidedSetupStep.tsx`：新增纯函数 `workspaceHistoryState` / `historyAllowsBuild`；沿用原「开启版本记录」的提示行与按钮样式：无提交时显示「这个项目还没有第一份存档，无法开始施工」和「创建第一份存档」按钮（调用同一个 init-git 接口），成功后提示「第一份存档已创建」；版本记录未就绪（非 git 或无提交）时「使用这支团队」按钮禁用，并在旁边说明原因。
- `web/src/i18n/messages.ts`：`guided.setup` 新增 5 个键（中英文一致，EN 仅 ASCII）。
- `tests/test_guided_api.py`：新增 `TestWorkspaceFirstCommit`（用 `GIT_CONFIG_GLOBAL` 指向空文件、`GIT_CONFIG_NOSYSTEM=1` 并去掉测试自带的 `GIT_AUTHOR_*` 环境变量来隔离身份）；`GuidedSetupStep.test.ts` 新增门禁纯逻辑测试。

**决策原因**：
- 身份只写仓库级：不改用户的全局 git 配置；默认身份只在完全解析不到时写入。
- 初始提交用 `--allow-empty` 且不暂存文件：不替用户决定哪些文件进版本库。
- 开工按钮的门禁同时挡住「非 git」和「无提交」，因为两者都会让引擎失败（`has_commits` 对非 git 目录也是 false）。这比原来更严格：以前非 git 目录也能点「使用这支团队」，但开工必失败。
- 后端 400 只针对「是 git 但无提交」：非 git 目录的 start run 行为没改，现有测试用的就是非 git 临时目录，改动面会变大。

**验证**：
- 已验证：新增的 5 个后端测试修复前全部失败、修复后通过；后端指定 7 个模块 261 个测试、前端 vitest 716、`tsc --noEmit`、`npm run build` 全部通过。浏览器实测：以 `GIT_CONFIG_GLOBAL` 指向不存在的文件、`GIT_CONFIG_NOSYSTEM=1` 启动服务，打开一个 `git init` 过但无提交、含一个文件的临时目录：工作区步骤显示「还没有第一份存档」和「创建第一份存档」按钮，「使用这支团队」禁用并说明原因；点修复后提示「第一份存档已创建」，按钮变为可用；仓库里出现作者为 `VibeBaton <vibebaton@localhost>` 的空提交，`git ls-files` 为空，仓库级 `user.name` 为 VibeBaton。
- 未验证：用户实际出问题的 `D:\AI\demo`（按要求未改动）；引擎里任务提交和合并提交（`git_ops.py`）在「仓库已有提交但本机没有身份」时仍会失败，本轮只在 init-git 时补身份，没处理这种情况。

**commit**：61b6880

## 20261126-080223-m1-favicon-gate

- 时间：2026-11-26 08:02，America/Los_Angeles。授权：修复 M1 里程碑的全部阻塞项、增加回归测试并执行四项指定门禁。分支 `baton/e33e97/ms-m1-r1`，基线 `3324a57`；开始时工作区无已跟踪修改。
- 问题：全量测试将 ICO 帧数固定断言为 3，但现有 `web/public/favicon.ico` 为 8 帧；L0005 和 `docs/guided2/lineage_contract.md` 已记录此旧失败。当前工作树独立复现了 `(0, 1, 8) != (0, 1, 3)`。
- 环境：`web/node_modules` 链接到工作区外的共享目录，默认 Vite 构建写临时文件时被沙箱拒绝；`npm run build -- --configLoader runner` 已成功生成工作树内的 `web/dist`。原 `PYTHONPATH` 指向主仓库，验证时必须临时指向当前工作树的 `src`；未调整全局环境或共享依赖。
- 改动：`tests/test_web_fullstack.py` 将固定 3 帧断言改为检查 ICO 头和服务返回的内容与源资源一致；新增独立 HTTP 测试，检查 16/24/32/40/48/64/128/256 像素帧及数据边界，允许额外尺寸。`AGENTS.md` 新增项目入口映射，复用现有 README、RFC、契约和日志，并记录工作树验证方式；`LOG-INDEX.md` 添加本记录索引。
- 阶段验证：`tests.test_web_fullstack` 与 `tests.test_desktop_app` 共 18 项通过；第一项指定门禁 `tests.test_lineage_e2e -v` 6 项通过（57.163 秒），日志位于 `%TEMP%/vibebaton-e33e97-m1-r1-lineage.log`。
- 第二项指定门禁 `tests.test_guided_lineage_api tests.test_guided_api tests.test_web_server -v` 178 项通过（114.755 秒），日志位于 `%TEMP%/vibebaton-e33e97-m1-r1-guided.log`。
- 第三项指定门禁 `tests.test_stdlib_only -v` 2 项通过（0.300 秒），日志位于 `%TEMP%/vibebaton-e33e97-m1-r1-stdlib.log`。
- 第四项指定门禁 `python -m unittest discover -s tests` 运行 874 项（473.468 秒，870 项通过、跳过 4 项），日志位于 `%TEMP%/vibebaton-e33e97-m1-r1-discovery.log`。复核跳过条件：两项缺 Docker CLI，一项因 Windows 无目录符号链接权限，一项因本地数据库没有运行记录。全量测试期间有 Python 子进程 `ResourceWarning`；结束后 22 个警告 PID 中仅一个当前存在，属于系统进程，PID 本身不足以证明与原进程的关系。Git 也报告无法读取用户级 ignore 文件；未影响门禁退出码。
- 交接检查：`git diff --check` 通过；最终工作区仅有 `tests/test_web_fullstack.py`、`LOG.md`、`LOG-INDEX.md` 的修改和新增的 `AGENTS.md`。
- 状态：已自测待用户验收。未进行真实浏览器或实际业务运行验证；本轮没有修改界面或运行时逻辑。回退参考：基线 `3324a57` 与本轮工作区差异，新增的 `AGENTS.md` 为未跟踪文件；尚无新提交。

## 20261126-122618-m2-brainstorm-lock

- 时间：2026-11-26 12:26，America/Los_Angeles。授权：修复 M2 阻塞项并执行指定门禁；分支 `baton/e33e97/ms-m2-r1`，基线 `c7ecca7`，开始时工作区干净。
- 问题与复现：模型派发和就绪扫描期间持有工作区会话锁；新增两项 HTTP 并发测试在修复前均因 GET 在两秒内未返回而失败。
- 施工中：将模型调用和就绪扫描移出锁；重新读取并合并会话，保护并发修改、重置和已保存的在线草稿。首轮两项并发测试及原有扫描失败后保留草稿测试通过；继续补充冲突回归及执行完整门禁。
- 状态：进行中。回退参考为基线 `c7ecca7` 与本轮工作区差异；无新提交。

## 20261126-082838-m2-session-contract


**20261126-082838-m2-session-contract**, 2026-11-26 America/Los_Angeles.
Authorized scope: the five M2-T1 whitelisted paths. The session store,
recommendation types, guide parsing, golden unittest module, and this contract
were added or updated. Recovery reference: pre-task Git revision `45afa42edf56`;
no new commit has been created.

The initial golden test failed because `guided_session` did not yet exist.
On Windows with Python 3.13.2, `python -m unittest tests.test_guided_session
tests.test_guided_api -v` passed all 102 tests. The tests exercised a real child
process exiting during a temporary-file write, injected write and replace
failures, session recovery, guide parsing, and existing local HTTP API behavior.
The new HTTP routes, recommendation policy, Studio integration, and live-model
behavior remain for later milestones. Status: self-tested, awaiting user
acceptance. Next: implement M2-T3/M2-T4 and M3 against this contract. The task
whitelist excludes the project log and index, so this record is kept here.

## 20261126-115602-m2-guided-integration

**20261126-115602-m2-guided-integration**, 2026-11-26 America/Los_Angeles.
The authorized M2-T4 whitelist covers the server, recommendation module,
integration tests and this contract. Added workspace session routes, draft
protection, L0 model discovery, recommendations, panel/lineup preflight and
lineage session transitions.
Explicit lineups are captured with the run; revisions revalidate them. Session
recovery after a post-launch storage failure returns the existing run ID.

The new integration tests first reproduced seven missing-route or unsafe-launch
failures. The M2-R1 through M2-R3 baseline passed 13 tests. The M1 lineage and
supersession suite passed 19 tests; the updated integration suite and the
legacy launch-event compatibility test passed 13 tests. The first required
suite run exposed a Vite build failure because the shared `node_modules` link is
read-only; a subsequent run exposed an extra legacy launch event, which was
removed. The frontend build with `--configLoader runner` passed in a temporary
clone. The final required suite passed 178 tests against an isolated copy with
the then-current source and prebuilt frontend. A full run of that version
executed 943 tests and reported two old panel-test failures: an unregistered
custom CLI was incorrectly considered unavailable, and a legacy test expected a
panel launch without a ready Synthesizer. The former was corrected using the
existing bounded provider probe; its real local CLI end-to-end regression and
the registered-driver authentication guard passed. The latter needs an
authenticated CLI fixture under the new mandatory preflight. The updated
required suite passed all 180 tests in an isolated copy with the prebuilt
frontend. The full suite ran 947 tests successfully, with 4 skipped, in a separate isolated
copy using a test-only authenticated CLI fixture on `PATH`. The suite emitted
subprocess `ResourceWarning` messages. Evidence logs are in the system temporary
directory as `vibebaton-m2-t4-required-last.log` and
`vibebaton-m2-t4-full-fixture.log`.

With the real host `PATH`, the remaining legacy panel test was run directly and
fails with `409` instead of its expected `201`; with the test-only authenticated
CLI it passes. Its fixture is in `tests/test_panel_engine.py`, outside this
task's whitelist. Updating that test to supply a ready Synthesizer scan is
needed for the full suite to pass without the temporary CLI fixture. The new
negative integration test separately proves that a missing Synthesizer
credential creates neither a run nor a daemon.

Status: self-tested, pending user acceptance; the unmodified host full-suite
gate remains open because of the legacy test fixture. A live provider, actual
daemon and Studio interaction have not been exercised. The recovery reference
is pre-task commit `53299ce`; no new commit has been made. The whitelist excludes
`LOG.md` and `LOG-INDEX.md`, so this record is kept here.

## 20261126-123140-m2-gates

- 时间：2026-11-26 12:31，America/Los_Angeles。续 `20261126-122618-m2-brainstorm-lock`。
- 并发回归覆盖模型等待及扫描时的 GET/PUT、新模型选择和运行阶段的合并、并发在线草稿保护、空会话重置后的旧请求失效；冲突返回 `BRAINSTORM_SESSION_CHANGED`。原有扫描失败时保留已完成草稿的测试继续通过。
- 补齐 `tests/test_panel_engine.py` 的已就绪扫描夹具；实际主机环境中该测试由修复前 409 变为 201，整个 panel 模块 8 项通过。配置角色模型包含 `@effort` 时的报告也已增加回归；无后缀时保持原值。
- M2-T1、M2-T4 的历史施工记录原文从 `docs/guided2/session_contract.md` 迁入本日志并建立索引；原文中关于当时 whitelist 的说明保留为历史事实。契约补充并发与 readiness 说明。
- 构建及门禁：`npm run build -- --configLoader runner` 成功；门禁 1：20 项通过；门禁 2：135 项通过；门禁 3：2 项通过。四项完整日志路径为 `%TEMP%/vibebaton-e33e97-m2-r1-gate{1,2,3,4}.log`；门禁 4 正在执行。
- 状态：进行中；无新提交。回退参考为基线 `c7ecca7` 与工作区差异。

## 20261126-123645-m2-scan-stale-response

- 时间：2026-11-26 12:36，America/Los_Angeles。续 `20261126-122618-m2-brainstorm-lock`。
- 复核发现：模型结果保存后仍可能正在扫描 readiness；扫描期间若会话重置或草稿更新，原响应会把旧结果返回页面。扫描结束后增加短暂的会话复核；若草稿或重置状态已改变则返回 409，保留新数据。独立测试覆盖两种情况，并确认扫描期间工作流保存仍可成功。
- 最终代码的门禁 1 已通过 21 项，门禁 3 已通过 2 项；门禁 2 与全量门禁需以最终代码重新执行。日志名称使用 `%TEMP%/vibebaton-e33e97-m2-r1-gate{1,2,3,4}-final.log`。
- 状态：进行中；无新提交。

## 20261126-124814-m2-remediation-verification

- 时间：2026-11-26 12:48，America/Los_Angeles。续 `20261126-122618-m2-brainstorm-lock` 和 `20261126-123645-m2-scan-stale-response`。
- 最终改动：`src/vibebaton/web_server.py` 缩短会话锁范围，在模型返回和 readiness 扫描结束后检查并发草稿修改与重置；较新的工作流、模型选择和运行阶段保留。`tests/test_guided_session_api.py` 覆盖真实本地 HTTP 并发、在线草稿及重置冲突；`tests/test_panel_engine.py` 使用固定就绪扫描；`tests/test_brainstorm_hardening.py` 核验配置模型的可选 effort 后缀。契约补充冲突和 readiness 语义，M2-T1/T4 历史记录已迁入本日志。
- 最终门禁（`PYTHONPATH` 指向本工作树 `src`）：会话 API 21 项通过；头脑风暴、推荐、会话及 Guided API 组合 135 项通过；标准库检查 2 项通过；`python -m unittest discover -s tests` 953 项，949 项通过、4 项跳过，耗时 474.716 秒。日志为 `%TEMP%/vibebaton-e33e97-m2-r1-gate{1,2,3,4}-final.log`。修改前的全量中间版本另通过 952 项、跳过 4 项，不能替代最终门禁。
- 跳过项经单独运行核实：2 项缺 Docker CLI，1 项缺 Windows 目录符号链接权限，1 项本地数据库没有运行记录。全量测试输出子进程 `ResourceWarning`、异步慢任务提示，以及无法读取用户级 Git ignore 文件的警告，退出码为 0。前端 `npm run build -- --configLoader runner` 成功。
- 验证边界：本轮使用本地 HTTP 服务、真实会话存储与测试模型派发，没有调用真实在线模型或执行完整浏览器验收。当前 Studio 蓝图恢复仍使用浏览器本地存储，尚未接入 `/api/guided/session`；服务端会话的 Studio 接入与端到端刷新验收留待后续阶段。推荐类型层次、provider dispatch 的 `assert` 和通用工作区 ignore 模板为本次未处理的非阻塞建议。
- 状态：已自测待用户验收。分支 `baton/e33e97/ms-m2-r1`；无新提交。回退参考为基线 `c7ecca7` 与本轮工作区差异；README 按约定等待用户确认后同步。
- 数量更正：上文中间版本全量门禁为运行 952 项，其中 948 项通过、4 项跳过。

## 20261126-183037-m3-t6-guided-loop

- 时间：2026-11-26 18:30，America/Los_Angeles。目标及授权：在 M3-T6 白名单内接通四阶段 Guided 闭环、服务端会话恢复及集成验证；分支 `baton/e33e97/m3-t6`，基线 `5ecabce`，开始时工作区干净。
- 改动：工作台、蓝图和验收面板共享工作区会话与客户端；恢复四阶段、草稿、工作流和人工门禁，提供重置入口。修订及失败重规划先保存意图并停止父运行，返回蓝图后通过 `request-changes` 创建带修订蓝图的子运行；服务端继承并校验原团队，界面锁定相应控件。恢复不确定的修订响应前核对父运行事件、请求内容和子运行。验收接入血缘加载、合并与三种回退；回退后可继续运行或停止并返回蓝图。重置不会停止已有运行。变更包括 `web/src/components/guided/`、`web/src/i18n/messages.ts`、`docs/guided2/frontend_contract.md` 和 `tests/test_web_fullstack.py`；Pro 画布与节点类型未改动。
- 验证：新跨组件测试覆盖四阶段刷新、重复开工、门禁、失败重规划、两种修订回退、刷新后合并撤销及并发恢复身份检查；真实本地 HTTP 测试覆盖会话、幂等开工、停止、修订、回退、合并和撤销。前端完整测试与构建在工作树使用 `--configLoader runner` 通过，TypeScript 检查通过。原样 npm 命令在工作树因共享 `node_modules/.vite-temp` 只读而报 EPERM；在最终版本的 220 个前端源文件逐个哈希一致、依赖入口可写的隔离副本中，原样测试 865 项及构建通过，副本已清理。
- Python 全量最终复跑 `python -m unittest discover -s tests`：954 项、950 项通过、4 项跳过，472.405 秒，退出码 0。跳过项单独核实为两项缺 Docker CLI、一项缺 Windows 目录符号链接权限、一项本地数据库没有运行记录；输出包含既有 `ResourceWarning` 与用户级 Git ignore 文件权限警告。首轮 Python 全量同为 954 项、跳过 4 项且通过，但启动后补充了全栈合并及撤销断言。最终版本的前一次复跑 954 项、跳过 4 项、1 项失败：白名单外 `tests/test_allocation.py::TestAllocationReport::test_report_without_allocation_events_matches_legacy_bytes` 将实时耗时固定断言为 `0.0s`，当次实际为 `0.1s`；单项原样重跑通过，本轮未改该测试。三次日志分别为 `%TEMP%/vibebaton-m3-t6-python-discovery.log`、`%TEMP%/vibebaton-m3-t6-python-discovery-final.log` 和 `%TEMP%/vibebaton-m3-t6-python-discovery-retry.log`。`python -m vibebaton --version` 输出 1.2.0，8 个预设均为 0 错误、0 警告。`git diff --check` 通过。
- 状态：已自测待用户验收。浏览器连接因当前审批策略不允许而受阻，真实浏览器交互、真实模型和 daemon 端到端运行尚未验证；HTTP 用例使用临时 Git 仓库和模拟 daemon。回退参考为基线 `5ecabce` 与本轮工作区差异；尚无提交。README 和 SPEC 按本轮要求未修改。

## 20261126-211349-workflow-recommendation

- 时间：2026-11-26 21:13（本机时间）。目标及授权：按协作会话转达、用户已确认的方案，修复蓝图步骤"推荐工作流"不随实际情况变化、排版混乱的问题；分支 `fix/workflow-recommendation`，基线 `main` 的 `afd80e7`。
- 原因：`recommend_workflow` 只要有有效的旧团队就整套保留，第一步确认团队后 small/medium/large 完全相同；规模只来自模型的 `guide.size`，离线一律按中型；`preset` 只写日志却参与推荐；panel 只要一个成员就绪就推荐；small 把所有角色（含 L0 终审）换成同一个 eco 模型 `@max`；有备注时正面理由消失；默认型号取 `baton.toml` 而非第一步的分层推荐；推荐区排版拥挤、露原始 `provider:model@effort` 串、用硬编码兜底色。
- 改动（后端）：`src/vibebaton/workflow_recommend.py` 新增纯函数 `estimate_project_size`（Goals 或 Architecture & Deliverables 条目 ≥6 为大；两者都 ≤2 且目录非空为小；其余含空目录、无 Goals 为中）；`recommend_workflow` 新增可选 `size_basis`，团队按规模分档且只用就绪工具：small 用精简团队（L0/L1 保留第一步的推荐，L2/L3 用 L3 性价比模型、思考强度不高于 medium），medium/large 沿用第一步团队（无则用与第一步一致的分层默认），带 `customized: true` 的团队始终保留（`custom_lineup_kept`）；large 仅当汇总模型和所有 panelist 都就绪才推荐 panel，否则 `large_relay` 并给出 `panelist_not_ready` 与 `missing_panelists`；`explanation_codes` 固定为"规模及依据 → 安排（始终出现）→ 备注"，`reason_code` 改为安排代码；`preset` 恒为 `null`。快照改用 `model_catalog.recommend_role_assignment` 构造默认团队与精简团队，删除 `_eco_lineup` 与预设读取。`src/vibebaton/web_server.py`：推荐时模型未给规模则用 `estimate_project_size`（目录只有 `.git/.baton/.gitignore/.gitattributes/README/LICENSE` 视为空）；基础团队依次取手动定制过的 `workflow.lineup`、第一步的 `workflow.guided_selected_lineup`、非空 `workflow.lineup`；就绪快照使用与第一步相同的模型目录。`docs/guided2/session_contract.md` 补充 `customized`、`size`、`guided_selected_lineup` 字段和新的推荐规则。
- 改动（前端）：`GuidedLaunchBar` 改为一张卡片：一句话结论 → 最多三条理由 → 团队表格（角色/工具/型号/思考强度，用 `formatProviderDisplay`、目录型号名、思考强度名；窄栏用容器查询堆叠为每角色两层）→ 专家小组开关（带一句说明、不可用时给出原因、部分专家未就绪时列出名字）→"调整团队"抽屉（表单统一用 `guided-setup__input`/`guided-setup__button`，三列对齐、窄栏单列）→ 开工按钮；颜色全部改用站内 token；首次出现时自动滚动到可见（尊重 `prefers-reduced-motion`）。导出纯函数 `teamRows`、`recommendationHeadline`、`recommendationReasons`、`panelToggleState`。第一步确认团队时带上 `customized`（与分层推荐不同即为 true），蓝图抽屉里改团队也写入 `customized: true`。`messages.ts` 的 m3 文案：`overnight` 改为"自动施工 / Automatic build"，新增结论句、规模用词、新理由，删除不再产生的 `previous_lineup_preserved`、`preset_unavailable`。
- 决策：
  - 手动定制标记：会话和 lineup 里原先没有可用标记（`isLineupCustomized` 只在第一步组件内部用，`size` 标签和保存的 profile 都不能区分"自动推荐后直接确认"），因此新增向后兼容的可选字段 `customized`，缺省视为 false。
  - 默认型号来源：原先无保留团队时 `_host_lineup` 用 `baton.toml` 的角色默认 model；第一步界面用 `buildTieredLineup`（模型目录的 `tier_recommendations`/`role_tiers`）。后端已有与前端镜像的 `model_catalog.recommend_role_assignment`，改为用它按就绪工具构造，并传入与第一步相同的目录缓存；构造失败时才回落到原 `_host_lineup`。
  - panel 启动校验：`panel.py` 对失败的 specialist 记录并跳过，只有全部失败才报错，所以引擎能容忍部分成员缺失；`validate_launch_selection` 保持"至少一个 panelist 就绪"不变，只收紧"推荐"。
  - `preset` 确认只写入 `guided_launch_selection` 事件和会话，没有其他实际效果，所以推荐里恒为 `null`，字段保留兼容。
- 测试改动说明：`tests/test_workflow_recommend_matrix.py` 是旧行为的黄金表，按新规则重写为同样覆盖 60 种组合、断言完整的有序 `explanation_codes`（逐行核对过新结果）；`tests/test_workflow_recommend.py` 中依赖"整套保留"、`preset`、eco `@max`、"一个 panelist 就推荐 panel"、"主机默认 model"的断言按新规则更新并在测试里注明原因；`tests/test_guided_session.py` 的签名断言加入 `size_basis`（见下）；前端 `GuidedLaunchBar.test.ts`、`i18n.test.ts`、`GuidedBrainstormStep.test.ts`（标题文案、用 `role="switch"` 定位开关）相应更新。
- 验证：新增 `tests/test_workflow_recommend_tiers.py`（7 项：三档团队不同、small 的规划/执行分工与思考强度、默认团队与第一步一致、定制团队保留、panel 部分就绪不推荐但可启动、理由顺序、规模估算）和一项 HTTP 测试（估算规模、沿用第一步团队、小项目换精简团队、定制团队保留），先失败后通过。Python 全量 `PYTHONPATH=src VIBEBATON_DISABLE_MODEL_SYNC=1 python -m unittest discover -s tests`：962 项通过、2 项跳过；前端 vitest 874 项、`tsc --noEmit`、`npm run build` 通过。浏览器实测（离线模式、临时演示仓库、1280 宽、中文界面）：走完五问后推荐卡片自动出现在可见区域；结论"这是个中等规模的项目，建议由下面的团队自动施工。"，两条理由，团队表在右侧窄栏中按角色两层显示，无原始标识串、无溢出（修了一处表头在窄栏重新出现、一处"Medium"被截断换行）；在抽屉里改 L0 工具后会话写入 `customized: true`，再发一轮推荐变为"会按你自己定的团队自动施工"。
- 未验证：真实模型给出 `guide.size` 时的路径只有单测；large 且 panel 就绪、panel 部分就绪的界面只在组件测试里覆盖，浏览器里本机没有这种就绪组合；英文界面只在组件测试里看过；工具名仍是 `claude_sub` 这类 provider ID（按要求用 `formatProviderDisplay`，只有 DSH 有友好名）；规模估算把离线问答的回答也计入 Goals 条目，偏向判为中型。
- 状态：已自测待用户验收。提交：后端 `1051813`、前端 `5582872`。README 未修改。

## 20261126-221815-provider-names-launch-card

- 时间：2026-11-26 22:18（本机时间）。目标及授权：按协作会话转达、用户已确认的两处界面改动，只改前端；分支 `feat/provider-names-launch-card-layout`，基线 `main` 的 `7b2362d`。
- 改动：`web/src/i18n/presets.ts` 的 `formatProviderDisplay` 加入内置 provider 显示名（claude_sub→Claude Code、codex_sub→OpenAI Codex、gemini_sub→Gemini CLI、agy_sub→Antigravity CLI、dsh_opencode/dsh_deepseek→DSH、openai_http→OpenAI API、gemini_http→Gemini API），未知 id 原样返回；新增 `formatProviderIdsInText`，把服务器文案中整词出现的内置 id 换成显示名，用于第一步底部的团队说明（后端 `notes_zh/notes_en`）。`<option value>`、提交和会话里的值仍是内部 id。`GuidedBrainstormStep.tsx` 把推荐卡片连同两条与开工相关的 replan 提示移到左侧对话区底部；"开工前请知悉"的假设清单和"还差什么"提示属于蓝图内容，留在右侧蓝图栏。`GuidedLaunchBar` 的专家小组开关与开始按钮合到卡片底部同一行（窄卡片堆叠），"调整团队"每个角色一行、三个选择器成列；表格与抽屉的窄布局断点从 30rem 调到 24rem。`GuidedBrainstormStep.css` 的两栏折叠点从 760px 调到 960px。
- 决策：registry driver 名称只在第一步组件里能拿到，且 provider→driver 是多对一（`dsh_opencode` 同时属于 DSH 与 OpenCode，`openai_http` 属于 Aider/Qwen/Copilot，`gemini_http` 挂在 Gemini CLI 下），所以按简报的后备方案在 `formatProviderDisplay` 里补静态映射，名称与 registry 叫法一致，HTTP 类用"… API"区分。该函数也被专业模式调用（LiveRunPanel、StartRunModal、PreflightStep、LeftSidebar、BatonNode、liveEvents），逐一核对均只用于显示，没有依赖"显示文本等于 id"的逻辑；受影响的只有 6 处断言原始 id 的前端测试（`i18n.test.ts`、`GuidedLaunchBar.test.ts` 3 处、`GuidedSetupStep.test.ts`、`NodeDetailDrawer.test.ts` 2 处），已改为断言显示名。1280 宽时对话列约 500px，原 30rem 断点会让卡片仍走窄布局，因此下调到 24rem；800 宽时两栏下对话列只剩约 200px，因此把两栏折叠点提高到 960px（左侧步骤栏约占 15rem）。
- 验证：前端 vitest 874 项、`tsc --noEmit`、`npm run build` 通过；`tests.test_web_server tests.test_guided_api tests.test_stdlib_only` 162 项通过。新增断言：显示名映射、未知 id 原样、文案替换不误伤 `claude_sub_x`/路径；挂载测试确认卡片位于 `guided-brainstorm__chat` 内。浏览器实测（离线模式、临时演示仓库、中文界面）：1280 宽卡片在对话列下方，表格四列逐行对齐，专家小组与开始按钮同一行、按钮靠右，抽屉三个选择器成列；800 宽变为单栏，卡片在对话下方、蓝图在其后，表格仍四列，无横向滚动、无元素溢出；两种宽度下卡片与工作台文本中无内部 id。截图：`C:\Users\A\AppData\Local\Temp\claude\20073fcf147e5bbc\89b7d710-5c3f-42cd-b438-08dbbe0462af\scratchpad\launch-card-1280.jpg`、`C:\Users\A\AppData\Local\Temp\claude\20073fcf147e5bbc\89b7d710-5c3f-42cd-b438-08dbbe0462af\scratchpad\launch-card-800.jpg`。
- 未验证：第一步底部团队说明的显示名只在单测中验证，浏览器里没有回到第一步看；英文界面只在组件测试中覆盖；24rem 以下（约 680px 以下窗口）的堆叠布局只按 CSS 规则推断，未截图。
- 状态：已自测待用户验收。提交：`0e4c997`。README 未修改。

## 20261126-233025-studio-master-plan

- 时间：2026-11-26 23:30（本机时间）。目的：把 Studio 下一步要执行的全部内容写成一份自包含的文本，供用户和其他 AI 读取；本轮只写文档，不改代码。分支 `main`，基线 `1a135ea`。
- 改动：新增 `docs/STUDIO_MASTER_PLAN.md`，内容为三方（Gemini 4 Carbon、Claude Fable 5.2、GPT-6.2 Astra）两轮协商的终局裁决、执行总顺序、M3 手动验收步骤、目标架构（三幕工作台 + 演练场 Lab）、术语透视镜、界面精简规范、创新特性取舍、Phase 1–4 交付与放行标准、未验证假设和待定事项。
- 决策（用户 2026-11-26 拍板，三项均选 A）：
  - 画布如实更名为演练场 Lab，定位为模拟与配方工具；放弃「另立 RFC 让引擎消费工作流图」，因为引擎从未执行过画布拓扑，改名零后端改动。
  - 先验收 M3，再以该方案为蓝本立新 RFC，然后才动结构；放弃「直接立新 RFC 并入 M3 验收」，避免在未验收的改动上叠加新改动。
  - P0 证据矩阵不改 `schemas.py`，按「有门禁回执 / 仅有改动文件 / 未关联」如实展示；验收项 ID 与门禁外键留到 P1 前单独走 SPEC 讨论，放弃「先改数据模型」，避免 Phase 2 被后端阻塞。
- 为什么放在 `docs/` 而不是只留在线文档：同内容的在线文档是私有的 Claude Docs，其他 AI 工具读不到。
- 验证：未运行应用、测试或构建。文档里的前端行号来自第一轮评审对 `ea85dc3` 的静态阅读，未在 `1a135ea` 上复核；M3 验收步骤中的启动参数经 `python -m vibebaton ui --help` 核对，按钮文案取自 `messages.ts`，未在界面上逐一核对。八条未验证假设列在文档 12.3 节。
- 状态：文档已写，待用户审阅。无提交。README、SPEC（`.baton/00_RFC.md`）和 AGENTS.md 未修改。

## 20261127-0940-small-project-lean-plan

- 时间：2026-11-27（本机时间）。目标及授权：用户确认的"第一档"，让施工规划知道项目规模，小项目少拆任务、不做逐任务审校；分支 `feat/small-project-lean-plan`，基线 `main` 的 `dc2ea0f`。
- 改动：`src/vibebaton/engine.py` 新增 `_guided_project_size`（从 run 的 `guided_launch_selection` 事件读取 `lineup.size`）、`_lean_small_plan`（size=small 时把所有任务的 `reviewer_role` 置为 None；超过 1 个里程碑或 4 个任务时只记 `plan_size_exceeded` 事件，不合并、不删任务）；`_ensure_plan` 仅在 small 时于 RFC 前追加 `## Project Size: small` 约束段（1 个里程碑、至多 4 个任务、`reviewer_role` 为 null、`gate_commands` 含 RFC 验证命令）。`web/src/components/guided/GuidedLaunchBar.tsx` 与 `messages.ts`：small 时在推荐理由后追加一句精简规划说明（`recommendation.smallPlan`，中英文）。
- 决策：规模通道选已有的 `guided_launch_selection` 事件，它在 daemon 启动前写入、修订子 run 也会继承，不改 DB 结构、PlanDAG 结构和引擎流程分支；无该事件的 CLI、专业模式、旧 run 的规划指令逐字不变。说明句放在 `recommendation` 层而不是 `reasons`，因为 `reasons` 需与服务端代码一一对应；small 时不论团队安排都显示，因为精简规划只取决于规模。
- 验证：新增 `tests/test_engine_project_size.py`（指令仅 small 变化、其余逐字相同；small 全流程两个任务通过且未调用 `micro_orchestrator`、里程碑评审仍执行；无规模时逐任务审校照旧；超规模计划照常执行并记事件）与一项 HTTP 测试（引导页启动的规模能被引擎读到），先失败后通过；Python 全量 968 项通过、2 项跳过；前端 vitest 875 项、tsc、build 通过；现有测试未修改。复核会话在合并前于包含 `f336592` 的状态重跑 Python 全量 969 项通过。
- 未验证：真实模型是否遵守规模约束；推荐卡片新增文案未在浏览器实看；修订子 run 继承规模没有单独的端到端测试。
- 状态：已自测待用户验收。提交 `e8d3d13`，已随 `f336592` 合并进 `main` / `dev` 并推送。README 未修改。本条在合并后补记（当时 `LOG.md` 有别处的未提交改动）。

## 20261127-1300-effort-source-of-truth

- 时间：2026-11-27（本机时间）。目标及授权：用户确认的方案，让"工具+型号+思考强度"的可选范围来自实际读到的数据，读不到才用默认，并在所有出口统一校验；分支 `fix/effort-source-of-truth`，基线 `main` 的 `f336592`。起因：用户在推荐团队里看到 `deepseek-v4.1-flash@medium`（该型号没有 medium），排查发现 74 个目录模型中 54 个的档位从未按工具核实，另有 24 处推荐、默认值、预设与保存数据不匹配或无法校验。
- 改动：`model_catalog.py` 按"工具逐模型清单（Codex 缓存、agy models、DSH 配置文件）→ 工具声明（claude --help 的 --effort；Gemini CLI 无强度）→ feed 推理标记（HTTP 与 dsh_deepseek）→ 默认 low/medium/high"给每个模型每个工具写入 `provider_efforts`、`effort_sources`、`provider_defaults`；新增 `normalize_spec` 作为唯一校验，Claude 别名仅用于校验与显示；缓存新增可选键 `cli_declared`、`feed_efforts`，缺这两个键的旧缓存视为过期并立即重新同步；对外的档位推荐新增 `efforts_by_provider`；修正档位推荐（Gemini CLI 不列 Gemini 4、agy 下 hydrogen 改 xhigh、dsh_deepseek 用 v4-flash 等）和越界的默认档位，去掉手写的 DeepSeek 档位。`workflow_recommend.py`：快照带目录；新增 `normalize_lineup`，推荐时校正沿用的团队并给出 `effort_adjusted`，启动校验对不合法档位报 `effort_not_allowed` 并附建议值。`web_server.py`：读取团队档案时自动校正并写回、返回 `corrections`；保存档案时校正；L0 选项和自动选择使用合法默认；同步时探测 Claude 声明的档位。`cli_runner.py`：`dsh_effort_error`，命令加载仓库自带 DSH 配置文件而强度不在该型号档位表里时直接报错、不启动子进程。`specialist_panel` 预设与 `baton.example.toml` 的 `gemini-4-neon-high` 改为 `gemini-4-neon@high`。前端只用后端给的允许档位，工具不支持强度时显示提示，默认来源标"未经核实"，第一步显示一次"已自动改正"。另一提交：小项目团队用两个型号（规划/把关共用 L1 推荐，执行共用 standard 档、强度不高于 high），尊重用户的 L0 选择；团队表合并相同的相邻行。
- 决策：不合法强度取最接近的合法档，等距取较低一档（不擅自加价）；只有强度不在已知顺序里或未写时才退回该工具的合法默认。DSH 配置文件属于仓库数据，在构建目录时直接解析，避免关闭同步时退回默认档。feed 不写值为 false 的标记，缺 `supports_reasoning` 视为不支持强度，避免给 gpt-4o 一类模型发 reasoning_effort。不在 `resolve_role` 校验：config 层无目录，且会让引擎依赖可变的用户缓存；改为在 guided 启动与推荐时校验，专业模式与命令行启动只有 DSH 一道仓库内数据的保护。
- 验证：新增 `tests/test_effort_invariants.py`（档位推荐、默认档位、全部角色 × 全部工具组合、普通与精简团队、所有预设与示例配置；数据齐全、完全无数据、仅 Codex 数据三组夹具），注入旧错误推荐时报错；接口测试覆盖档案校正与一次性提示、启动拒绝与建议值、沿用团队的校正、旧缓存判为过期、小项目沿用 L0 选择。Python 全量 1001 项通过、6 项跳过；前端 vitest 879、tsc、build 通过（执行会话与复核会话各跑一遍）。本机实测：agy 11、codex 10、dsh_opencode 2 来自工具清单，gemini_sub 3 来自工具声明；`flash@medium` → `@low`，`agy_sub:gemini-4-hydrogen@max` → `@xhigh`，`gemini_sub:gemini-2.5-pro@high` → 去掉强度；对外推荐表越界 0 条。
- 未验证：各工具对不合法强度的运行时表现；Claude Code 逐型号差异（`--effort` 帮助文本只到工具级）；前端"未经核实""不支持强度""已自动改正"提示未在浏览器实看；小项目两型号团队的实际运行效果。
- 状态：已自测待用户验收。提交：`ac0196c`、`edb67ac`、`bb6e504`、`d9d5691`、`5025c57`，已合并进 `main` / `dev` 并推送。README 未修改。后续：小任务"一个模型做、一个模型审"的两角色流程需改引擎流程，用户决定留给下一份 RFC。

## 20261127-m3-accepted

- 时间：2026-11-27（本机时间）。事项：用户确认 Guided Mode 2.0 的 M3 验收通过，并指示继续执行《Studio 总体执行方案书》的下一步（步骤 1：新 RFC 立项）。
- 记录范围：用户只给出了"验收通过"的总体结论，没有提供方案书 3.9 表里 A–G 各组的逐项结果；本条不替用户补写分组结论。待定事项 4（验收假绿灯是否算 M3 阻塞项）随验收通过视为不阻塞，其修复仍排在 Phase 1。
- 立项前核实（方案书 12.3 中影响 Phase 1/2 范围的三条假设，读代码核实，未运行）：
  - 假设 5（单次运行的预算覆盖）：不成立。`engine.create_run` 与启动接口只接收 RFC、`mode`、`model_overrides`、`plan_path`、`run_id`、`parent_run_id`；预算只有项目级的 `policies.budget_profile`（`PUT /api/config/budget` 写 `baton.toml`）。发车条按"显示继承值并链接到设置"实现。
  - 假设 7（角色表单能覆盖旧 JSON 覆盖）：基本成立。旧 `StartRunModal` 提交的是 `rfc_markdown`、`mode`、`model_overrides`（角色 → `provider:model@effort` 字符串），与引导侧发车的字段相同；两处都不提供 `interactive` 模式。差别只在旧弹窗可手写任意角色键，表单按已配置角色逐项列出。
  - 假设 1（每次交接有落盘交接物和稳定事件 ID）：部分成立。每次角色调用都写 `prompts/<artifact_key>.md` 与 `out/<artifact_key>.json`，并记一条带自增 ID、`task_id`、`milestone_id` 的 `role_invoked` 事件；但事件里没有 `artifact_key`，事件与交接物只能靠任务与尝试次序推断。Phase 2 的连线卡需要先在事件 payload 里补上该键（纯增量）。
- 改动：本条 LOG；`LOG-INDEX.md` 中 M1–M3 相关条目的状态改为"用户已验收（2026-11-27）"。未改代码。
- 状态：M3 已验收。新 RFC 草稿见 `docs/RFC_STUDIO_WORKBENCH_P1_DRAFT.md`，待用户确认后才写入 `.baton/00_RFC.md`。

## 20261127-rfc-studio-workbench-p1

- 时间：2026-11-27（本机时间）。事项：用户确认新 RFC，写入 `.baton/00_RFC.md`，成为现行目标与验收依据。
- 改动：`.baton/00_RFC.md` 换为《Studio Workbench, Phase 1》（方案书 Phase 1 的发车合一、三幕外壳、两项如实显示，加小任务"一个模型做、一个模型审"的精简流程；三个里程碑、八条验收标准）。原工作区里的 Guided Mode 2.0 RFC 从未提交过（Git 历史里该文件停在 Stage 6），覆盖前归档到 `docs/guided2/RFC_GUIDED_MODE_2.md`。草稿文件 `docs/RFC_STUDIO_WORKBENCH_P1_DRAFT.md` 已并入正式文件后删除。
- 决策：一份 RFC 只做方案书的第一期，Phase 2–4 各自另立，避免在一份 RFC 里堆四期、无法逐期验收；小任务流程只动后端引擎，与前端两个里程碑互不干扰，按用户 2026-11-27 的决定并入本份。小任务保留一次模型评审和最终人工确认，不做单模型直出。单次运行的预算覆盖不做（服务端只有项目级预算）。
- 验证：用 `rfc_checker.check_rfc_readiness` 检查新 RFC，得分 100、无缺失章节、无警告。未运行应用或测试；本轮没有代码改动。
- 状态：RFC 已立项，尚未施工。下一步是里程碑 1（小任务精简流程，后端）。README 未修改。

## 20261127-rfc-roadmap-section

- 时间：2026-11-27（本机时间）。事项：用户问后续各期是否写进了 RFC（此前没有，只在 Non-Goals 里点名），并确认在现行 RFC 末尾加一节路线图。
- 改动：`.baton/00_RFC.md` 末尾追加 `## Roadmap After This RFC (information only)`：Phase 2、3、4 与二期各自的交付、放行标准、立项前必须先定或先核实的事项，以及已砍掉的两项。本期范围、约束、里程碑和八条验收标准未改。
- 决策：路线图只作信息，不进本期范围；章节开头写明规划与执行模型不得据此规划、施工或验收，避免 L1 把后续各期拆进本期计划。各期仍在上一期验收后单独立 RFC，换代前先归档现行 RFC。
- 验证：`rfc_checker.check_rfc_readiness` 得分 100、无警告。未运行应用或测试；没有代码改动。真实规划模型是否会忽略这一节，未验证，里程碑 1 开工后看第一份计划即可确认。
- 状态：已写入，随本条一并提交。README 未修改。

## 20261127-p1-m1-lean-flow

- 时间：2026-11-27（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 1》里程碑 1（小任务精简流程，后端），对应验收标准 1、2。用户当日指示开始施工并交给 Opus 5.5 Max 执行，随后追加授权：Phase 1 做完后自行为 Phase 2 立项并施工，每个里程碑自检通过即交付（在 `main` 打回退标签、快进合并、`dev` 指到同一提交、重建前端、`promote-seed`、推送），只在其列出的八种情况停下。分工：Opus 5.5（effort=max）子代理施工，本会话（Fable 5.2）拆解、独立复核和交付。分支 `feat/studio-workbench-p1`，基线 `539adcd`。
- 改动：
  - `src/vibebaton/rfc_checker.py`：新增 `extract_verification_commands`，返回验收章节内已闭合围栏块里的命令行原文（shell 语言块逐逻辑行，无标注块沿用 `_commands_in_block` 的规则）；`_parse_document` 多返回验收章节的围栏块，`check_rfc_readiness` 的输出不变。
  - `src/vibebaton/workflow_recommend.py`：新增 `plan_flow(size, mode, rfc_markdown, lean_flow=True)`，返回 `(flow, reason)`，引擎与推荐接口共用；`recommend_workflow` 未改。
  - `src/vibebaton/engine.py`：新增 `_lean_flow_plan`（1 个里程碑 `M1`、1 个任务 `T1`，指派 `critical_executor`，无逐任务审校，`gate_commands` 为 RFC 命令原文，任务描述带完整 RFC 快照，经 `PlanDAG.from_dict` 校验）和 `_guided_launch_selection`；`_ensure_plan` 在规模为 small 且需要新建计划时先记一条 `plan_flow_selected` 事件（payload `{flow, reason}`），选中精简流程就不调用规划，直接写同一个 `01_PLAN.dag.json`、`register_plan`、记 `plan_generated`。
  - `src/vibebaton/web_server.py`：`POST /api/runs/start` 接受可选布尔 `lean_flow`（非布尔或没带 `lineup` 时返回 400），写进 `guided_launch_selection` 事件 payload 的顶层；修订子运行继承父运行的选择；`/api/brainstorm/chat` 返回的推荐里增量加入 `flow`、`flow_reason`。
  - 测试：新增 `tests/test_engine_lean_flow.py`（6 项，真实引擎与 git，只把模型调用换成假的），`test_rfc_checker.py` 加 6 项、`test_workflow_recommend.py` 加 1 项、`test_guided_session_api.py` 加 3 项。改动的现有测试只有一处：`test_engine_project_size.py` 的 `launch()` 在 small 时带 `lean_flow: False`，因为这些用例测的是 small 的完整流程；断言未改。
- 决策：
  - 选择规则：规模不是 small（含没有规模）走原路径，规划提示词逐字节不变，不记流程事件。small 时依次判断：`panel` 模式（`panel_mode`）、开关关闭（`lean_flow_off`）、提取不到命令（`no_verification_command`），都走今天 small 的完整流程；否则走精简流程（`small_rfc_has_verification`）。开关缺省为开，只有布尔 `false` 算关闭；推荐里另有 `size_not_small`。
  - 检查命令只取能原样执行的原文，放弃直接用 `detected_commands`（那是规范化的模式名，例如 `npx`）。正文里口头提到的命令、验收章节之外的块、`console` 记录、未闭合的围栏、带提示符或单独 `cd`/`export`/`set` 行的块一律不取，宁可退回完整流程。
  - 任务不设 `verify_cmd`、`allowed_paths` 为空：RFC 把命令放在里程碑门禁，门禁失败已有 `critical_executor` 补救循环；不从 RFC 正文猜路径，白名单检查的代码路径照常执行。
  - 开关作为事件 payload 的独立键，不放进 `lineup`，不改 `WorkflowLineup`、引导会话文件格式、`schemas.py` 和数据库结构。
  - 推荐字段加在 HTTP 返回的字典里，没有改 `recommend_workflow` 的签名，因为 `tests/test_guided_session.py` 的契约测试锁定了它。
  - 没有为"配置里缺 `critical_executor` 角色"加回退：里程碑补救和默认升级角色本来就依赖它，默认配置和界面都不会删掉这个角色。
- 验证（已验证）：
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`）：1017 项通过、跳过 6 项，无失败。改动前基线为 1001 项、跳过 6 项。施工会话与复核会话各跑一遍，结果一致。先失败后通过：实现前相关 5 个模块 13 项里 7 项失败、3 项因函数不存在报错，实现后 90 项通过。
  - 前端未改动，仍跑了一遍：vitest 879 项（70 个文件）通过，`npx tsc --noEmit` 与 `npm --prefix web run build` 通过。
  - 真实服务端加真实守护进程、模型 CLI 换成同名替身（不调用真实模型），在临时演示仓库经 `POST /api/runs/start` 发车，三种情况都到达 `READY_FOR_FINAL_GATE`：small 且 RFC 带 bash 检查块时，角色调用只有 `critical_executor` 和 `milestone_reviewer` 各一次，没有规划调用，计划为 `M1`/`T1`、门禁为 RFC 命令原文，事件写明 `lean`；带 `lean_flow: false` 时先调用规划，事件为 `full`/`lean_flow_off`；检查命令只在正文里提到时先调用规划，事件为 `full`/`no_verification_command`。同一 `launch_request_id` 重发返回 `reused: true`，库里只有一个运行。
  - 命令行 `baton run` 在同样的演示仓库里照旧先调用规划，没有流程事件（验收标准 2 的后半句）。
  - 路线图抽查（上一条 LOG 留下的未验证项）：在临时克隆里用现行配置的规划模型（`claude_sub` 的 `fable@high`）对 `539adcd` 的 RFC 做了一次真实规划调用，耗时 495.6 秒，得到 3 个里程碑、13 个任务，与 RFC 的三个里程碑一一对应；计划全文检索运行存储、接力图、情境抽屉、底坞、交接卡、证据矩阵、Lab、哈希路由、术语镜、设置中心、`Ctrl+K` 等后续各期关键字，没有命中。结论：真实规划模型没有把"仅作信息"的路线图拆进计划。
- 未验证：真实模型能否在单个任务里做完一份 small RFC；RFC 里的命令在 Windows 门禁（cmd.exe）下是否可执行，例如 `PYTHONPATH=src pytest` 会被原样接受但在 cmd.exe 下会失败；前端还没有开关（里程碑 2 才加），在那之前引导页发出的 small 运行只要 RFC 验收章节有可执行命令块就走精简流程，只能通过接口传 `lean_flow: false` 退出。
- 途中发现、未处理（均与本轮改动无关）：引导页发车的运行 ID 是 `run-request-` 加 64 位哈希，终审合并用的工作树名因此长达 94 个字符；仓库路径较深时（实测 104 和 117 个字符失败、38 个字符通过）`git worktree add` 以 `'$GIT_DIR' too big` 失败，运行在里程碑评审之后变成 `FAILED`。`tests/test_guided_api.py` 开头文档字符串里的 `/api/runs/start` 契约已过时。案例导出总会画一个 Planner 节点，精简运行也一样。
- 状态：自检通过，已交付。代码提交 `075be81`；回退标签 `pre-p1-m1-20261127` 指向 `539adcd`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。README 未修改（留到 Phase 1 收尾）。

## 20261127-p1-m2-one-launch-path

- 时间：2026-11-27（本机时间）。目标及授权：现行 RFC 里程碑 2（发车合一，前端），对应验收标准 3、4。授权与分工同上一条：Opus 5.5（effort=max）子代理施工，本会话（Fable 5.2）复核、浏览器实测和交付。分支 `feat/p1-m2-one-launch-path`，基线 `9d611f9`。
- 改动：
  - 后端 `src/vibebaton/web_server.py`：新增只读接口 `POST /api/guided/recommend`（入参 `rfc_markdown`，返回 `recommendation` 和 `readiness`，不写会话、不建运行）；把对话接口里算推荐的那段代码原样提成 `_blueprint_recommendation`，对话和快车道共用。`tests/test_guided_session_api.py` 加 3 项。
  - 蓝图快车道（`GuidedBrainstormStep.tsx`、`inspector/wizard/RfcStep.tsx`、新增 `RfcStep.css`）：蓝图第一屏在示例下方直接有粘贴框，不用先点任何东西；可以粘贴、输入，或拖入 .md/.txt 文件（上限 256 KB，其他类型给出提示）。就绪评分、缺章节和警告沿用 `useRfcDraft` 的防抖检查和原文案。开始输入后对话区隐藏、右栏变成预览，两条路径可以来回切换且不丢内容，修订期间不出现快车道。会话新增三个扩展键：`brainstorm.guided_entry`、`brainstorm.guided_pasted_rfc`、`workflow.guided_lean_flow`，会话版本和已校验字段不变。
  - 发车卡与确认（`GuidedLaunchBar.tsx`）：卡片上新增流程说明和原因、精简流程开关（只在本次本可走精简流程时出现）；调整团队、专家小组、精简开关三处标"仅本次运行"。点"开始施工"后在卡片内展开确认，列出文档标题、团队（角色、工具、型号、思考强度）、执行方式、流程及原因、项目预算（标"项目默认"，带去专业模式侧栏修改的链接），再点"确认并启动"才发请求。确认内容由将要发送的请求对象渲染，超时后由已保存的待定请求渲染。
  - 删除 `StartRunModal.tsx`、`StartRunModal.css`、`StartRunModal.test.ts`、`wizard/PreflightStep.tsx`、`wizard/CredentialSetup.tsx`，以及因此无人使用的代码和文案键：`launchWizard.ts` 只留 `decideRfcSkip`；`client.brainstormRfc`、`generateStructuredRfc`、`RfcBrainstormRequest`、`RfcBrainstormResult`；"由一句话生成 RFC"表单和"跳过头脑风暴"确认卡；对应的 i18n 键中英文同时删除。
  - 三处"启动真实运行"按钮（`HeaderBar`、`RightInspector`、`LiveRunPanel`）统一调用 `App.tsx` 的 `openLaunchBar`，点了就切到工作台，文案改为"去引导模式开始运行"；`LiveRunPanel` 不再自带弹窗。
  - `client.startRun` 的入参必须带 `launch_request_id`；删除不带请求 ID 的发车代码 `confirmAndStart` 和 `client.brainstormConfirm`。
  - 复核和浏览器实测中由本会话补的改动：预算链接跳到专业模式时关掉首次导览弹窗（否则弹窗盖住预算档位）；快车道发车时把粘贴的 RFC 写进 `brainstorm.latest_rfc_draft`（原因见"决策"）；超时提示接入本地化（新增 `guided.errors.requestTimedOut`）；第一屏的粘贴框把说明文字放进占位提示并把最小高度从 6rem 降到 4.5rem；专业模式快速入门教程和术语表里描述旧三步向导的文案改成现在的入口。
- 决策：
  - 流程判断只有一个来源。RFC 里有没有能原样运行的检查命令由服务端 `plan_flow` 判断，新接口把结果带回来；前端的 `requestFlow` 只按引擎的顺序（规模、专家小组、开关、检查命令）决定显示哪句话。放弃在前端重新解析 RFC。
  - `lean_flow: false` 只在开关关着、且本次本来会走精简流程时才发送，这样确认里写的原因和引擎事件 `plan_flow_selected` 里的原因一致。
  - 确认放在卡片内展开，没有用 `Modal`：改动更小，组件测试的宿主也不支持 `showModal`。
  - 旧弹窗的三个字段都有去处：`rfc_markdown` 对应粘贴框，`mode` 对应专家小组开关，`model_overrides` 对应调整团队里的角色表单，所以手写 JSON 输入框直接删除，没有保留高级导入。旧弹窗的"由一句话生成 RFC"表单没有迁移：起草走对话，快车道只接收写好的文档。缺章节不拦发车，但确认里会列出所缺章节，和旧弹窗"仍然跳过"的行为一致。
  - 删除 `confirmAndStart` 和 `brainstormConfirm`：它们在改动前就没有界面调用，但属于不带 `launch_request_id` 的发车代码，留着就不能把 `startRun` 的类型收紧，也不符合"每次真实运行都带请求 ID"。后端的 `/api/brainstorm/confirm` 和 `/api/rfc/brainstorm` 没动，现在没有前端调用者。
  - 快车道发车时把粘贴的 RFC 记为本次运行的蓝图草稿（`latest_rfc_draft`）。浏览器实测发现：不这样做，从快车道发出的运行在验收页"要求修改"是灰的，提示"需要原蓝图"，失败后返回蓝图修订时也拿不到原文。验收修订、停止重规划、修订对话都读这个字段，所以只在写入处补一行，没有去改各个读取处。
  - 团队抽屉的说明从"在这个项目里一直保留"改为"只用于本次运行，想以后再用可以保存团队"。发车带的团队只作用于这次运行，不改项目配置；实测发车后演示仓库的 `baton.toml` 没有变化。手改过的团队仍会留在本次会话里，供同一份蓝图的后续推荐和修订沿用，"上次使用的团队"也照旧在第一步提供。
  - 旧会话里没有 `flow` 的推荐：规模不是 small 时按引擎第一条规则直接显示完整流程；只有 small 才向新接口重取一次，流程确定之前不能发车。
  - 截图放在仓库外的 `D:\Projects\VibeBaton-evidence\phase1\m2\`，不提交：截图里有本机路径，而仓库是公开的；会话临时目录重启后可能被清掉。
  - 浏览器实测方法：本机 Chrome（无头，临时 profile）经 DevTools 协议由脚本操作，用真实的鼠标点击、文本输入和文件拖放事件；后面是真实服务端和真实守护进程，模型 CLI 换成同名替身。服务端用显式的 `credentials_path` 启动，把"已保存团队 / 上次使用的团队"这类用户级数据放进临时目录。
- 验证（已验证）：
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`）：1020 项通过、跳过 6 项，无失败；施工会话跑了一遍，本会话在施工方交付的工作树和最终工作树上各跑一遍，结果一致。基线 1017 项，本轮新增 3 项。
  - 前端：vitest 72 个文件、867 项通过（基线 879 项；随被删代码删除 33 项，新增 21 项），`npx tsc --noEmit` 和 `npm --prefix web run build` 通过。先失败后通过：施工会话记录了各组新测试在实现前的失败数；本会话补的 `latest_rfc_draft` 断言在去掉那一行实现时失败，恢复后通过。
  - 验收标准 4：源码树里检索不到 `StartRunModal`（`launchEntries.test.ts` 也断言这一点）。浏览器里专业模式的三处按钮（顶栏、右栏 Inspector 页、Trace & Live Run 页的 Live Run 区）逐个点击，都进入工作台，没有弹窗出现。
  - 验收标准 3，英文界面、精简流程（演示仓库 `j2d`）：蓝图第一屏有粘贴框；输入第一个字符后焦点仍在框内；评分 100/100 后出现发车卡，写明精简流程并带开关；"开始施工"加"确认并启动"两次点击发车，只发出 1 个启动请求。确认列出的是：文档 Hello script；团队为 L0 与两个 L1 角色 Claude Code · Claude Opus 5.5 · Medium，L2 与 L3 角色 OpenAI Codex · GPT-6.2 Sol · High；自动施工；精简流程；预算 Balanced（项目默认）。运行数据库里 `guided_launch_selection` 的团队与之逐项相同，`plan_flow_selected` 为 `lean` / `small_rfc_has_verification`，角色调用只有 `critical_executor:gpt-6.2-sol@high` 和 `milestone_reviewer:claude-opus-5-5@medium`。预算链接跳到专业模式侧栏，导览弹窗没有盖住；返回工作台后确认仍开着。
  - 验收标准 3，中文界面、调整模型加超时重试（演示仓库 `j2e`）：拖入 .png 被拒并给出提示，拖入 .md 载入全文；在调整团队里把 L2 核心执行的思考强度从 High 改为 Low，关掉精简流程开关；刷新后原文、团队和开关都还在。确认列出改过的团队、"完整流程"及原因"你为本次运行关掉了精简流程"、预算"均衡"。第一次启动请求到达服务端但页面收不到回应（脚本拦住回应），15 秒后页面提示"请求超时，没有等到回应。启动结果尚不确定，请使用同一请求重试以确认。"，此时卡片锁定、服务端已有 1 个运行。再点一次"确认并启动"，两次请求内容完全相同（同一个 `launch_request_id`），服务端第二次返回 `reused: true` 和同一个运行 ID，运行列表里只有 1 个运行。数据库里 `guided_launch_selection` 带 `lean_flow: false` 和 `critical_executor: codex_sub:gpt-6.2-sol@low`，`plan_flow_selected` 为 `full` / `lean_flow_off`，角色调用依次是规划、`critical_executor:gpt-6.2-sol@low`、里程碑评审，与确认一致。运行到达待终审后，验收页"要求修改"可点。
  - 截图 19 张，在 `D:\Projects\VibeBaton-evidence\phase1\m2\`：`01-pro-entries-header-and-inspector.png`、`02-pro-entry-live-run-panel.png`、`03-entry-lands-in-workbench.png`、`04-blueprint-first-screen.png`、`05-pasted-rfc-scored.png`、`06-launch-card-lean-flow.png`、`07-confirmation-lean.png`、`08-budget-link-pro-sidebar.png`、`09-build-stage-after-launch.png`、`10-zh-blueprint-first-screen.png`、`11-zh-drop-image-refused.png`、`12-zh-dropped-rfc-scored.png`、`13-zh-team-drawer-changed.png`、`14-zh-card-after-refresh.png`、`15-zh-confirmation-overrides.png`、`16-zh-start-result-unknown.png`、`17-zh-retry-confirmation.png`、`18-zh-after-retry-one-run.png`、`19-zh-signoff-request-changes-available.png`。
- 未验证：
  - 验收标准 3 里的"第一屏"目前指蓝图阶段的第一屏。本里程碑交付后工作台仍先停在第 1 步（工作区），每次会话要点一次"进入下一步"才到蓝图；直接落在蓝图属于里程碑 3，届时重走一遍旅程 2。
  - 1280×800 下第一屏能看到快车道的标题，粘贴框从纵向 825 像素处开始，要向下滚一点才完整露出；留给里程碑 3 调整外壳时一并解决。
  - 只在 1280×800、深色主题下实测，更窄的窗口和浅色主题没有看。
  - 打开专家小组后流程说明的变化、旧会话重取推荐、发车预检失败后的快车道，只有组件测试覆盖，没有在浏览器里走。
  - 文件拖放是用 DevTools 协议派发的拖放事件加真实文件验证的，没有用实体鼠标拖。
  - 真实模型没有参与，运行全部由替身 CLI 完成。
- 途中发现、未处理：
  - 实测对用户数据的一次影响：第一次浏览器发车时服务端还在用默认的用户目录，前端按原有逻辑保存了"上次使用的团队"，本机 `~/.vibebaton/lineup_profiles.json` 里 `last_used.updated_at` 被刷新为当时的时间。团队内容与原来相同（当时用的就是从这份记录里带出来的团队），界面不显示这个时间。之后的实测都改用隔离目录，这个文件的修改时间没有再变。
  - 第一步会把"上次使用的团队"带出来并记为 `customized`，随后的推荐卡因此显示"你亲手调整过团队，所以原样保留"，即使这次会话里没有改过团队。这是原有行为。
  - 运行摘要是引擎生成的英文句子，中文界面顶部的待终审提示里照原文显示。
  - 用 `rfc_markdown` 发车会在工作区留下未跟踪的 `.baton/ui_rfcs/` 目录（原有行为）。
  - `docs/TUTORIAL.md` 第 64 行和第 264 行附近仍在描述旧的三段式发车向导，留到 Phase 1 收尾和 README 一起改。
  - 改动前就没人读的文案键没有清理，例如 `inspector.rfcSourceLegend`、`inspector.runModeLabel`、`credentials.title`、`wizard.runModes`、`m3.launch.retry`、`guided.brainstorm.confirmLaunch`；`client.startGuidedRun` 只有测试在用，现在与 `startRun` 等价。
- 状态：自检通过，已交付。代码提交 `48446af`；回退标签 `pre-p1-m2-20261127` 指向 `9d611f9`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。README 未修改（留到 Phase 1 收尾）。

## 20261127-p1-m3-three-act-shell

- 时间：2026-11-27（本机时间）。目标及授权：现行 RFC 里程碑 3（三幕外壳与如实显示，前端为主），对应验收标准 5、6、7。授权与分工同前两条：Opus 5.5（effort=max）子代理施工，本会话（Fable 5.2）复核、浏览器实测、补修和交付。分支 `feat/p1-m3-three-act-shell`，基线 `53a8a6e`。
- 改动：
  - 默认进入工作台：`web/src/lib/studioMode.ts` 的默认值由 `'pro'` 改为 `'guided'`，只有保存过的 `'pro'` 才进专业界面。两个例外都不写入保存：打开 `#recipe=` 分享链接时初始进专业界面；没有本地服务（独立演示模式）且从未选过模式时回到专业界面。
  - 顶栏（`HeaderBar.tsx`）：`Guided | Pro` 分段开关换成一个次级按钮，工作台里是"切换到专业模式"，专业界面里是"回到引导模式"。专业三栏本身没有改。
  - 阶段轨（`GuidedWorkbench.tsx`）：只编号"1 蓝图、2 施工、3 验收"，新增导出 `RAIL_STEPS`；setup 不再是一步，轨上不能点击。后端阶段枚举和会话文件格式没有动。
  - 就绪胶囊（新增 `ReadinessCapsule.tsx`、`ReadinessCapsule.css`）：放在工作台顶行，也就是"开始新会话"所在的那一行。内容是图标、状态词（已就绪 / 部分可用 / 有阻塞 / 正在检查）、原因、所查的文件夹路径，旁边有"重新检查"按钮。点胶囊展开或收起"工作区与工具"向导。
  - 就绪判断（`GuidedSetupStep.tsx` 新增纯函数 `workspaceReadiness`）：向导的"继续"按钮和胶囊用同一个函数。文件夹不是 Git 仓库、还没有第一次提交、或没有任何能跑的团队，算有阻塞；能跑但在用团队里有工具未就绪，算部分可用；其余为已就绪。
  - 向导改为按需出现：`GuidedSetupStep` 常驻挂载但默认隐藏，新增 `onReadiness`（汇报就绪数据和 `recheck`）、`autoContinue`、`continueLabel` 三个属性。新会话或停在 setup 的会话，工作区已就绪时自动走一次向导自己的"继续"落到蓝图；缺东西时向导作为正文显示。蓝图阶段进入时若有阻塞，向导自动展开在正文上方。施工和验收阶段从不自动展开，打开后点按钮只收起向导，不改阶段。
  - 发车拦截（`GuidedBrainstormStep.tsx` 新增 `launchBlock`、`onOpenSetup`、`checkReadiness`）：有阻塞或检查失败时"开始施工"和"确认并启动"不可用，发车卡下写出原因并带"打开工作区与工具"按钮。重检发生在四个时机：切换工作区、修改团队、手动点"重新检查"、发车前。
  - 蓝图页的工作区条（`guided-workbench__team-bar`）和"切换工作区 / 工具"按钮删除，路径改在胶囊里显示。打开向导不再把会话阶段写回 setup。
  - 验收页（`GuidedSignOffPanel.tsx`、`.css`）：新增导出 `verificationState`。合并结果只说分支上发生了什么；验证结果另起一块，分通过、失败、无门禁记录、未返回四态，只有"通过"用绿色，"失败"用红色，另两种用中性底色。相关文案改写：`reintegrated` 不再带"检查已通过"，`gateFailed` 改为"没有合并，基准分支没有更新。"。
  - 费用：后端 `src/vibebaton/report.py` 在遥测的 `billing` 里增量加 `total_calls`（全部模型调用数）和 `reported_calls`（上报了用量的调用数），战报费用表下加一行覆盖率；已有字段不变。前端新增 `formatReportedUsd`、`usageCoverage`（`inspector/billingFormat.ts`），专业界面的 Live Run 面板、引导模式的任务详情抽屉（新增 `taskCostReported`）、验收页"本次总花费"三处把没上报的费用显示为"未上报"，合计处写"N 次调用中 M 次上报了用量"。
  - 文案（`i18n/messages.ts`）：新增 `guided.m3.readiness` 一组、`header.toProMode`、`header.toGuidedMode`、`inspector.billingNotReported`、`inspector.billingCoverage` 和验证结果各项；因本轮改动而无人使用的键中英文同时删除（`header.studioModeAria`、`guided.mode`、`guided.workbench.changeTeam`、`guided.steps` 里的"工作区"、`m3.signOff.gates`、`guided.signOff.kpiCostUnavailable`）。
  - 复核和浏览器实测中由本会话补的改动：
    - 验收页顶部的计数原来叫"通过检查"，下面一行写"全部验证检查已通过"，而它数的是状态为 PASSED 的任务；没有任何检查命令的计划也会显示这句绿字。改成"完成的任务"、"全部任务已完成"、"N/M 个任务已完成"（英文 Tasks Completed 等），只改文案。
    - 向导在某个阶段上方打开时，按钮文字由"进入下一步：共创蓝图"改为"完成"（新增 `continueLabel` 和 `guided.m3.readiness.done`）。运行期间点它只会收起向导，原文字承诺了不会发生的事。
    - 独立演示模式的首次访问回到专业界面（`studioMode.ts` 新增 `hasSavedStudioMode`，`App.tsx` 一行）。实测发现：默认值改为工作台后，没有本地服务的静态演示第一屏是"无法检查文件夹和工具"的向导，画布、模拟和案例回放都看不到。
    - 胶囊在窄窗口里先让路径收缩，900 像素以下不显示路径，保证原因读得到。
    - 术语表 Guided Mode 词条里"四步"的说法改成三个编号阶段加就绪胶囊。
- 决策：
  - 胶囊放在工作台顶行，没有放进全局顶栏。就绪数据来自工作台里的向导；全局顶栏在专业界面也显示，胶囊放在那里时没有向导可以展开。工作台顶行紧贴全局顶栏下方，位置上仍是页面顶部。
  - 向导常驻挂载（隐藏）。它是读取文件夹信息和工具扫描结果的唯一来源，胶囊、自动前进、各次重检都用它的数据。放弃在工作台另写一份加载逻辑，那样会扫描两次，结果还可能对不上。代价见"途中发现"。
  - 自动前进走的是向导自己的"继续"，所以"上次使用的团队"的保存和手动点击完全一样（有测试比对）。只有"已就绪"会自动前进；"部分可用"留给用户自己点，也从不拦发车，团队是否可用仍由服务端启动前检查把关。
  - 检查失败（读不到文件夹或扫描出错）按有阻塞显示并拦发车，因为此时没有任何依据说可以开工；"正在检查"不拦发车，由发车前重检把关。超时后重放已保存的待定请求时不重检，以免挡住找回运行。
  - 修改团队后的重检用上一次扫描结果重算，不是每改一次下拉框就重扫一遍工具。
  - 普通合并（基准分支没动）时服务端在合并环节不跑检查，响应里没有 `gates`，所以不显示验证块；验证块只在重新整合和门禁失败两种结果里出现。
  - 战报逐模型的费用原本就显示"—"而不是 `$0.00`，这部分没有改，只补了覆盖率一行；没有任何调用上报用量时整节照旧不出现。`tests/test_panel_report.py` 里"与旧提交逐字节一致"的测试，改为先断言新增的那一行存在，再去掉这一行后逐字节比较，其余断言不变。四个对 `billing` 做整字典比较的测试在期望值里补上两个新键。
  - 任务详情接口的 `cost_usd` 从 0.0 累加，没人上报时返回 0.0，字段集被 `tests/test_guided_api.py` 锁定，所以后端不动，前端用运行快照里的事件判断：金额大于 0 照常显示；等于 0 时只有该任务的事件里带数值 `cost_usd` 才显示 `$0.00`，否则显示"未上报"。
  - "完成的任务"的改名属于如实显示的同一条原则（空门禁不显示"检查已通过"），所以放进本里程碑；它不解决"每条验收标准有没有证据"，那是 Phase 2 证据矩阵的事。
  - 模式名称沿用"引导模式 / 专业模式"，首次导览弹窗仍只在专业界面出现，都没有借这次改动重写。
  - 1280×800 下粘贴框没有再压缩：标题完整可见，输入框露出上半部分（纵向 755 到 800 像素，框高 72 像素）；桌面窗口默认的 1440×900 下完整可见。比里程碑 2 结束时上移了 70 像素，来自删掉的工作区条。
  - 截图仍放在仓库外的 `D:\Projects\VibeBaton-evidence\phase1\m3\`，不提交，理由同上一条。浏览器实测方法同上一条；本轮给替身 CLI 加了三个只在演示里生效的开关（执行环节延时、计划不带门禁命令、评审调用上报 token），都在会话临时目录里，不进仓库。
- 验证（已验证）：
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`）：1022 项通过、跳过 6 项，无失败；施工会话跑了一遍，本会话在施工方交付的工作树和最终工作树上各跑一遍。基线 1020 项，本轮新增 2 项。
  - 前端：vitest 75 个文件、923 项通过（基线 72 个文件、867 项；施工新增 50 项，本会话新增 6 项），`npx tsc --noEmit` 和 `npm --prefix web run build` 通过，`git diff --check` 无问题。先失败后通过：施工会话记录了七轮新测试在实现前的失败数，并做了两处变异检查；本会话补的三组测试（验收页措辞、向导按钮文字、无本地服务时的默认界面）都是先看到失败再改实现。
  - 验收标准 5，就绪的工作区（演示仓库 `m3a`，全新浏览器配置，英文）：不点任何东西，约 4.7 秒后落在蓝图，这段时间花在工具扫描上，期间只显示"正在检查项目文件夹和编程工具……"，向导和导览弹窗都没有出现过。阶段轨是"1 Blueprint（当前）、2 Build、3 Sign-Off"，胶囊写 Ready 和文件夹路径，会话阶段已存为 `blueprint`，浏览器里没有保存过模式。粘贴框在 1440×900 下完整可见。点胶囊展开向导、点"收起"关闭，阶段不变；"开始新会话"后自己回到蓝图。
  - 验收标准 5，未就绪的工作区（普通文件夹 `m3b`，中文）：停在向导，胶囊写"有阻塞 这个文件夹还没开启版本记录"，阶段轨没有当前步骤，"进入下一步"不可点。在向导里点"开启版本记录"后胶囊变为已就绪，随即自己落到蓝图。
  - 验收标准 5，刷新恢复（`m3a`，执行环节延时 30 秒）：施工中刷新，回到同一个运行、同一阶段，阶段轨当前为 Build；到验收页再刷新，仍是同一个运行，当前为 Sign-Off。两次刷新向导都没有出现。
  - 就绪与阶段互不影响：施工中把文件夹检查的回应替换成"不是 Git 仓库"后点"重新检查"，胶囊变红并写出原因，阶段仍是施工，会话阶段仍是 `build`，向导没有自动展开。这一步的回应是脚本模拟的，没有真的动演示仓库。
  - 发车前重检（`m3a`）：确认区打开后把演示仓库的 `.git` 改名，再点"确认并启动"。结果：页面发出了文件夹检查和工具扫描两个请求，启动请求 0 个，会话里没有请求 ID 和运行；胶囊变红，发车卡下出现"暂时不能开始施工：这个文件夹还没开启版本记录"（当时为英文界面）和"打开工作区与工具"按钮，按钮能打开向导。改回 `.git`、点"重新检查"后恢复，随后正常发车，只发出 1 个启动请求。
  - 其余重检时机：手动"重新检查"发出文件夹检查和工具扫描各一次；在向导里切换到另一个演示文件夹再切回，各发出一次切换请求和一次扫描，胶囊路径随之变化。
  - 部分可用（`m3c`）：先在工具齐全时选好团队，再让服务端只看得到其中一部分工具，重开页面后胶囊为黄色"部分可用 未就绪：Claude Code、DSH"，发车没有被拦。
  - 验收标准 6（`m3d`，中文）：计划不带任何门禁命令，验收前在演示仓库的 main 上多提交一次。批准后服务端回应 `reintegrated: true`、`gates: []`；页面上合并结果是绿色的"改动已与更新后的基准整合，并已合并。"，下面单独一块"验证结果：无门禁记录"，底色为中性的 `rgb(24, 32, 48)`，整页检索不到"检查已通过"和"验证检查"。
  - 验收标准 7：有一次调用上报用量的运行（`m3a`，评审调用上报 1200 加 300 个 token），验收页显示"$0.0108，3 次调用中 1 次上报了用量"（英文 1 of 3 calls reported usage），专业界面 Live Run 面板合计同样，逐模型三行为"未上报、$0.0108、未上报"，中英文战报的费用表下各有一行覆盖率；施工中打开任务详情抽屉，费用一行是"未上报"。没有任何调用上报的运行（`m3d`）：验收页"本次总花费 未上报，3 次调用中 0 次上报了用量"，Live Run 面板"总费用 未上报"加同样的覆盖率，逐模型三行都是"未上报"，页面上没有 `$0.00`。
  - 其他：分享链接（真实的 `#recipe=`）打开专业界面并载入配方，保存的模式不变；专业界面按 F5 仍在专业界面；"回到引导模式"回到原阶段。浅色主题、1024 和 820 像素宽的窗口下胶囊一行没有溢出。静态演示（无本地服务）首次访问进专业界面，手动选过引导模式后刷新仍在引导模式。
  - 交付前在新外壳上把旅程 2 重走了一遍（演示仓库 `p1b`，全新浏览器配置）：不点任何东西第一屏就是带粘贴框的蓝图，粘贴后两次点击发车，第一次回应丢失后页面提示结果未知，重试得到 `reused: true`，服务端只有 1 个运行，运行记录里的团队和流程与确认区一致。逐项证据和截图记在 Phase 1 收尾条目里。
  - 截图 27 张，在 `D:\Projects\VibeBaton-evidence\phase1\m3\`：`01-fresh-profile-opens-on-blueprint-1440x900.png`、`02-blueprint-first-screen-1280x800.png`、`03-capsule-opens-the-wizard-over-blueprint.png`、`04-pro-mode-is-a-secondary-entry.png`、`05-shared-recipe-link-opens-in-pro.png`、`06-new-session-confirm-row.png`、`07-launch-blocked-by-the-recheck.png`、`08-reason-link-opens-the-wizard.png`、`09-build-stage-before-refresh.png`、`10-build-stage-after-refresh.png`、`11-red-capsule-during-build-keeps-the-stage.png`、`12-task-drawer-cost-not-reported.png`、`13-sign-off-after-refresh-cost-and-coverage.png`、`14-sign-off-no-usage-cost-not-reported.png`、`15-reintegration-with-no-gates-shows-no-gate-records.png`、`16-partly-ready-capsule-names-the-tools.png`、`17-light-theme-capsule-and-rail.png`、`18-narrow-1024x720.png`、`18-narrow-820x700.png`、`19-no-local-server-first-visit-shows-pro.png`、`20-after-switching-the-workspace.png`、`21-wizard-over-blueprint.png`、`21-wizard-over-sign-off.png`、`pro-live-run-panel-partly-reported.png`、`pro-live-run-panel-none-reported.png`、`unready-no-git-capsule-reason-and-wizard.png`、`unready-no-git-fixed-lands-on-blueprint.png`。
- 未验证：
  - "没有任何能跑的团队"这种阻塞没有在浏览器里出现过：本机的 Codex 和 Antigravity 不在搜索路径里也能被找到，没法让所有工具同时不可用。只有组件测试覆盖。
  - 修改团队后的重检只有组件测试覆盖：界面上只能选已就绪的工具，实测环境造不出"选了未就绪工具"的情形。
  - 验证结果的"通过""失败""未返回"三态、门禁失败时"没有合并"与"失败"分开显示，只有组件测试覆盖；浏览器里只走了"无门禁记录"。
  - 浅色主题只看了蓝图页的胶囊和阶段轨；验收页的验证块在浅色下没有看。
  - 真实模型没有参与，运行全部由替身 CLI 完成；鼠标和键盘事件由 DevTools 协议派发。
- 途中发现、未处理：
  - 引擎写的运行总结在没有门禁命令时仍是"All N milestone(s) passed mechanical gates and AI reviews"，这句话会出现在工作台顶部的提醒条和战报里（中文界面下也是英文）。它属于同一类"空门禁说成通过"，但在引擎一侧，不在本里程碑的两项如实显示之内，没有改。
  - 战报里没上报用量的模型，token 两列显示 0、费用显示"—"，读起来像是量出了 0。这是原有行为，本轮只补了覆盖率一行。
  - 向导常驻后，每次打开工作台都会读一次文件夹并扫描一次工具；自动或手动"继续"之后还会因为传入的团队变化再读一遍；每次新发车前多一次重扫，要等几秒。
  - 自动前进意味着：在就绪的工作区里新开会话，不点任何按钮也会保存一次"上次使用的团队"（内容是向导当时带出的团队）。以前要点"进入下一步"才保存。
  - "部分可用"是前端按扫描结果做的近似判断，服务端认为就绪、但没有对应 CLI 驱动的提供方可能被显示成黄色。黄色从不拦发车。
  - "部分可用"时在蓝图上方打开向导再点"完成"，只换掉工作台记的团队，发车卡上已经确定的团队不变，要在发车卡的"调整团队"里改，或让未就绪的工具重新登录。
  - 预算链接和提醒条里的"打开战报"会把模式切到专业界面并保存，之后再打开仍在专业界面。原有行为，没改。
  - 规模估计把只有脚手架文件（README、.gitignore、.baton）的文件夹当作空项目，判为中等规模，因此不会走精简流程；演示仓库里要先有一个业务文件，同一份 RFC 才会被判为小任务。这是 `estimate_project_size` 的既有规则，不是缺陷，记下来免得再绕一圈。
  - 过期的文档：`README.md` 和 `README.zh-CN.md` 里"四步"引导流程的描述、`docs/TUTORIAL.md` 里"默认是专业模式"和旧模式开关的描述，放到 Phase 1 收尾统一改。
  - 原本就无人使用的文案键 `guided.workbench.currentTeamPrefix` 和 `m3.stepper.*` 没有删。
- 状态：自检通过，已交付。代码提交 `484370f`；回退标签 `pre-p1-m3-20261127` 指向 `53a8a6e`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。README 未修改（留到 Phase 1 收尾）。

## 20261127-windows-posix-gate-fix

- 时间：2026-11-27（本机时间）。问题排查与修复：针对 `m3-demo` 连续两次在 Milestone M1 失败的问题（`cmd.exe` 执行蓝图/规划器生成的 `if [ -f ... ]; then ... fi` 与 `test -z "$(...)"` 报错退出，且 GBK 错误输出按 UTF-8 解码显示乱码）。
- 改动：
  - `src/vibebaton/gates.py`：新增 `_find_windows_posix_bash()`（优先定位 Git for Windows `bash.exe`，避开 `WindowsApps` / `System32` WSL 占位）、`_looks_like_posix_shell()`（识别 `if [`、`then`/`elif`/`fi`、`test -[znfderwx]`、`$(...)`、`| grep` 等 POSIX 语法，保留显式 `cmd`/`powershell` 路径）和 `_decode_process_output()`（UTF-8 优先，Windows 回退系统首选编码）。Windows 下检测到 POSIX 门禁命令且找到 Git Bash 时改用 `bash.exe -c` 执行。
  - `src/vibebaton/brainstorm.py` 与 `prompts/l1_planner.md`：要求共创与 L1 规划生成的验证命令使用跨平台写法，禁止输出 `if [ ... ]; then ... fi`、`test -z "$(...)"`、`grep`、`ls -la` 等 POSIX 专用语法。
  - `tests/test_gates.py`：补充 POSIX 命令识别、GBK 错误输出解码，以及 Windows 下 `if [ -f ... ]` 和 `test -z "$(...)"` 门禁通过 Git Bash 实跑的回归测试。
- 验证：运行 `tests.test_gates`（7 项全部通过）与全量 `python -m unittest discover -s tests`（1026 项通过，6 项按平台/环境条件跳过）。

## 20261127-p1-wrapup

- 时间：2026-11-27（本机时间）。目标及授权：Phase 1 收尾，即用户授权里的第 4 步：全量验证，在浏览器里把验收标准 3（旅程 2）在最终外壳上走一遍并留截图，写明八条验收标准逐条的证据；同时按授权更新 README 中与实际不符的描述。本条自己没有代码改动，提交在上一条的门禁修复（`fbe4f5f`）之上，分支 `docs/p1-wrapup`。
- 改动（只改文档里的事实）：
  - `README.md`、`README.zh-CN.md` 各 3 处：引导模式由"四步闭环"改为"默认界面、三个编号阶段，加就绪胶囊和按需展开的工作区与工具向导"，补上粘贴 RFC、发车确认和小项目精简流程；快速开始和"零密钥预览"两处写明 Studio 默认打开引导模式工作台，教程回放和离线模拟器在专业模式里。
  - `docs/TUTORIAL.md` 17 处：第三章第 2 步原来教人点"▶ 启动真实运行"走三段式发车向导，按钮和向导都已删除，改写为从"去引导模式开始运行"进工作台、粘贴或对话、核对确认后发车；第四章标题和步骤由"四步"改为就绪胶囊加三个阶段，模式切换的说法改为现在的两个按钮和默认值，补上精简流程、"未上报"和"无门禁记录"；专家会诊一章里 `StartRunModal` 的说法改为发车卡上的"专家小组"开关；"教程（Guide）"按钮的位置补上"专业模式"。
- 代交付的改动：上一条 `20261127-windows-posix-gate-fix` 是另一个对话留在工作区里的未提交改动（`gates.py`、`brainstorm.py`、`prompts/l1_planner.md`、`tests/test_gates.py` 和它自己的 LOG 条目）。它占着本条要追加的两个 LOG 文件，按授权里"必须停下"的第 6 条问了用户，用户选择由本会话复核后一并交付。复核做了这些：读完整 diff；确认只用标准库；在带这处修复的工作树上跑 Python 全量、前端测试、类型检查和构建，全部通过。然后把它作为独立提交 `fbe4f5f` 交付，回退标签 `pre-windows-gate-fix-20261127` 指向 `369cb76`。它的 LOG 条目原样保留，没有改写。
- 决策：
  - README 里 v1.2.0 的"新增 REST 接口"清单和 `docs/ROADMAP.md` 的 Stage 6 条目是当时的发布记录，没有改；里程碑 2 新增的 `POST /api/guided/recommend` 没有补进那份清单。
  - 用户的授权只点名 README。`docs/TUTORIAL.md` 一并改的理由：教程在教读者点一个已经不存在的按钮，属于"运行方式与实际不符"；改法同样只动事实，不重写章节结构和措辞风格。
  - 旅程 2 的最终证据放在仓库外的 `D:\Projects\VibeBaton-evidence\phase1\final\`，不提交，理由同前。
- Phase 1 八条验收标准的证据：
  - 标准 1（小任务不调用规划、一做一审、到达终审、事件写明精简流程）：`tests/test_engine_lean_flow.py` 6 项（真实引擎与 git，只把模型调用换成假的）；里程碑 1 的零费用实测（真实服务端加真实守护进程、替身 CLI）；本条的旅程 2 复跑中，运行数据库里 `plan_flow_selected` 为 `lean` / `small_rfc_has_verification`，角色调用只有 `critical_executor:gpt-6.2-sol@high` 和 `milestone_reviewer:claude-opus-5-5@medium` 各一次，没有规划调用，运行到达 `READY_FOR_FINAL_GATE`。
  - 标准 2（关掉开关或没有检查命令走完整流程，命令行照旧）：里程碑 1 的三种情况实测和 `baton run` 实测；里程碑 2 中文实测关掉开关后事件为 `full` / `lean_flow_off`；里程碑 3 的空门禁实测用的是没有检查命令的 RFC，发车卡写明完整流程，战报里有规划、执行、审校三个角色的调用。
  - 标准 3（旅程 2）：本条在最终外壳上重走一遍，见下面"验证"；里程碑 2 另有英文精简流程和中文"调整模型加超时重试"两遍。
  - 标准 4（`StartRunModal` 不存在，三处入口都进工作台）：源码树里检索不到 `StartRunModal`（`launchEntries.test.ts` 也断言这一点）；本条在最终构建上把顶栏、右栏 Inspector 页、Trace & Live Run 页三处"去引导模式开始运行"逐个点了一遍，都进入工作台，没有弹窗。
  - 标准 5（就绪的工作区落在蓝图且阶段轨三步；未就绪显示原因并展开向导；施工或验收中刷新回到同一运行同一阶段）：见上一条 `20261127-p1-m3-three-act-shell` 的验证，截图 `01`、`unready-no-git-*`、`09`、`10`、`13`。
  - 标准 6（重新整合没有返回门禁时显示中性的"无门禁记录"）：见上一条，截图 `15`，服务端回应为 `reintegrated: true`、`gates: []`。
  - 标准 7（没有用量的调用显示"未上报"，合计写明覆盖率）：见上一条，截图 `12`、`13`、`14`、`pro-live-run-panel-*`，以及中英文战报里的覆盖率一行。
  - 标准 8（Python 测试、Studio 测试全部通过，生产构建成功）：见下面"验证"。
- 验证（已验证）：
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`）：1026 项通过、跳过 6 项，无失败；在带门禁修复、改完文档的最终工作树上跑。比里程碑 3 交付时多出的 4 项来自门禁修复。
  - 前端：vitest 75 个文件、923 项通过，`npx tsc --noEmit` 和 `npm --prefix web run build` 通过（代码与里程碑 3 交付时相同）。
  - 旅程 2，最终外壳（演示仓库 `p1b`，全新浏览器配置，英文，1440×900）：打开后不点任何东西，第一屏就是蓝图，阶段轨为"1 Blueprint（当前）、2 Build、3 Sign-Off"，胶囊为 Ready，粘贴框完整可见。输入 RFC 后评分 100/100，发车卡写明精简流程。第一次点击打开确认，列出：文档 Hello script；团队为 L0 与两个 L1 角色 Claude Code · Claude Opus 5.5 · Medium，L2 与 L3 角色 OpenAI Codex · GPT-6.2 Sol · High；自动施工；精简流程；预算 Balanced（项目默认）。第二次点击发车，这次启动请求的回应被脚本拦掉：页面到时限后提示"The request got no answer in time. The start result is unknown. Retry with the same request to check."，此时服务端已有 1 个运行。再点一次"确认并启动"，发出的请求与第一次逐字节相同，服务端回应 `reused: true` 和同一个运行 ID，运行列表里仍只有 1 个运行，页面进入验收阶段。运行数据库里 `guided_launch_selection` 的团队与确认区逐项相同，规模为 `small`，流程事件和角色调用见标准 1。
  - 上面这次复跑的第一遍里，脚本模拟"回应丢失"时没有响应页面自己的超时取消，页面因此一直停在"正在启动"。这是脚本的问题，不是产品行为：真实的请求挂起会被页面的超时取消掉。改正脚本后在新的演示仓库上重跑，结果如上。
  - 截图 8 张，在 `D:\Projects\VibeBaton-evidence\phase1\final\`：`01-first-screen-accepts-a-pasted-rfc.png`、`02-pasted-rfc-scored-with-launch-card.png`、`03-launch-confirmation.png`、`04-start-result-unknown.png`、`05-one-run-after-the-retry.png`、`06-sign-off.png`、`07-pro-entries-header-and-inspector.png`、`08-pro-entry-live-run-panel.png`。
  - 方案书 12.3 的假设 7（角色表单能否覆盖旧弹窗里手写 JSON 的 `model_overrides`）：成立。六个角色键都在发车卡的"调整团队"表单里，工具、型号、思考强度都能改，并且只作用于本次运行。旧 JSON 框能写目录以外的任意型号字符串，现在不能：表单里的值都经过 `model_catalog.normalize_spec`，这是硬性约束要求的，不算缺口。
- 未验证：
  - Phase 1 的浏览器实测全部由替身 CLI 完成，没有调用真实模型。真实模型能否在单个任务里做完一份小 RFC，仍未验证。里程碑 1 条目里记的 Windows 门禁问题，用户用真实模型试跑时确实遇到了，已由上一条的修复处理（POSIX 写法改由 Git Bash 执行）；真实模型下是否还有别的不兼容写法，没有验证。
  - 各里程碑条目"未验证"里列出的项目没有在收尾时补做：没有任何可用团队时的阻塞、修改团队后的重检、验证结果的通过 / 失败 / 未返回三态、浅色主题下的验收页，都只有组件测试覆盖。
  - 文档改动没有测试覆盖；`tests/test_desktop_app.py` 只检查两份 README 里的几个固定字样，仍然通过。
- 途中发现、未处理（三条里程碑条目里已分别记录，这里只列对后续有影响的）：
  - 引擎的运行总结在没有门禁命令时仍写"passed mechanical gates"，战报里没上报用量的模型 token 列显示 0。两处都属于如实显示，但都在后端，Phase 1 的范围只有前端的两项。
  - 引导页发车的运行 ID 很长，仓库路径较深时 `git worktree add` 会失败（里程碑 1 发现）。
  - 向导常驻后每次打开工作台都会扫描一次工具；在就绪的工作区新开会话会不经点击保存一次"上次使用的团队"。
- 状态：Phase 1 三个里程碑和收尾都已交付。本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签；回退标签 `pre-p1-wrapup-20261127` 指向 `fbe4f5f`。按用户当日的新指示，Phase 2 交给新的对话接手：先做准备（核实方案书 12.3 的假设 1 和 2，给 `role_invoked` 事件补 `artifact_key`），再立项和施工。Phase 2 的 RFC 草稿、施工说明模板和零费用实测工具已从会话临时目录移到 `D:\Projects\VibeBaton-evidence\handoff\`，不进仓库。

## 20261127-p2-prep-artifact-key

- 时间：2026-11-27（本机时间）。目标及授权：Phase 2 立项前的准备，即现行 RFC 路线图里 Phase 2 一行"必须先解决"的两件事：核实方案书 12.3 的假设 1 和 2；给 `role_invoked` 事件的 payload 补 `artifact_key`。本对话按用户当日的交接接手 Phase 2（交接文件在仓库外，不提交），授权同前几条：自检通过即交付，只在约定的八种情况停下。本条由本会话（Fable 5.2）直接施工，没有用子代理。分支 `feat/role-invoked-artifact-key`，基线 `def5e24`。
- 改动：
  - `src/vibebaton/engine.py`：`_invoke_role` 记录 `role_invoked` 事件时带上 `payload={"artifact_key": artifact_key}`，共 2 行。其余不变。
  - 新增 `tests/test_role_invoked_artifact_key.py`（1 项）：真实引擎加真实 git，走一遍小任务精简流程并让门禁先失败一次；模型调用经真实的 `run_provider_cli` 执行一个空命令（提示词文件由真实代码写出），只把模型的回答换成假的。断言三条 `role_invoked` 的 payload 依次是 `T1_exec_1`、`milestone_M1_fix_r1`、`milestone_M1_review_r1`，每个键在 `.baton/runs/<run_id>/prompts/` 下都有同名的 `.md`，并且事件行的 `id` 互不相同且递增。
- 方案书 12.3 的两条假设：
  - 假设 1（每次交接都有落盘的交接物和稳定的事件 ID）：补上本条改动后成立，有三处边界。成立的依据：`events` 表有自增主键 `id`；运行快照接口 `_run_snapshot` 和事件流里的单条事件都是整行返回，带 `id` 和 `payload_json`，所以前端拿得到稳定的事件 ID；每次角色调用的提示词和输出分别落在 `.baton/runs/<run_id>/prompts/<artifact_key>.md` 和 `out/<artifact_key>.json`；`role_invoked` 现在带着这个键。三处边界：（1）HTTP 类型的提供方只写输出文件，不写提示词文件（`http_provider.py` 没有 `prompt_file`），这类调用的提示词在交接卡上只能显示"未记录"；（2）限流后重试同一次调用会沿用同一个键，文件被后一次覆盖，事件有多条而文件只有一份；（3）本条之前记录的运行，`role_invoked` 没有键，交接物只能显示"未知"。
  - 假设 2（每次任务尝试的起止时间足够细）：遥测里不成立，事件里成立。`telemetry.task_timings` 只有任务级的 `duration_sec`、`started_at`（仅运行中）和 `is_active`，没有按尝试拆分的字段；每次调用的起止可以由 `role_invoked` 和随后的 `role_completed` 两条事件的 `created_at` 推出，`role_completed` 的 payload 里还有 `duration_sec`。它只影响 Phase 3 的接力泳道，Phase 2 不依赖。
- 决策：
  - 只加 payload，不动事件的 `message`、`actor` 和其他列：读取方里 `report.py` 的 `_parse_role_event_meta` 要求 payload 里同时有 `role`、`provider`、`model` 三个字符串才采用 payload，否则照旧解析 `message`，所以多一个 `artifact_key` 不改变它的结果；计费只读 `role_completed`；`case_export.py` 对 `role_invoked` 只取种类和上面这个函数的结果，不导出 payload。现有测试里没有对 `role_invoked` 的 payload 做整字典比较的断言，没有改任何现有测试。
  - 测试没有照 `tests/test_engine_lean_flow.py` 的做法替换 `_invoke_role`，因为被测的那一行就在 `_invoke_role` 里；改为替换 `run_provider_cli` 并在里面先调用真实实现，这样"键对应的提示词文件确实存在"由真实代码证明。
- 验证（已验证）：
  - 先失败后通过：实现前新测试失败，三条 payload 都是 `{}`；实现后通过。
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`，清掉 `PYTHONIOENCODING`）：1027 项通过、跳过 6 项，无失败（基线 1026 项，新增 1 项）。
  - 前端没有改动；开工前核对过基线：vitest 75 个文件、923 项通过，`npx tsc --noEmit` 无输出，生产构建成功。
- 未验证：没有在浏览器里看（没有界面改动）；没有用真实模型跑。
- 途中发现：开工前核对基线时，Python 全量与前端测试、类型检查、构建同时在跑，1026 项里有 1 项以 HTTP 读取超时报错（输出只留了末尾，没有记下是哪一项）；之后单独跑全量（已含本条改动）1027 项全部通过，判断为并行负载造成的超时，不是代码问题。此后跑 Python 全量时不再并行跑别的重任务。本机另有一个用户自己启动的 `vibebaton ui` 进程，实测一律换端口，不去碰它。
- 状态：自检通过，已交付。代码提交 `377d22f`；回退标签 `pre-p2-prep-20261127` 指向 `def5e24`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261127-rfc-studio-workbench-p2

- 时间：2026-11-27（本机时间）。目标及授权：为 Phase 2 立项并换代 RFC。用户当日的授权明确包含"自行为 Phase 2 立项、合并、推送和更换 RFC"，只在约定的八种情况停下；本条不含代码改动。分支 `docs/rfc-studio-workbench-p2`，基线 `582f0e7`。
- 改动：
  - 现行 RFC《Studio Workbench, Phase 1》原样归档到 `docs/RFC_STUDIO_WORKBENCH_P1.md`，开头加了一行归档说明，其余逐字节不变。
  - `.baton/00_RFC.md` 换成《VibeBaton Studio Workbench, Phase 2: Build and Sign-Off Main Stage》：英文，沿用五个固定章节（Goals / Constraints / Non-Goals / Architecture & Deliverables / Verification & Acceptance Criteria），末尾 bash 块四条验证命令（比 Phase 1 多一条 `npm --prefix web run typecheck`），最后保留一节更新过的"仅作信息"路线图。
  - `AGENTS.md`：现行 RFC 的说明改为 Phase 2，"历史设计"里加上 Phase 1 RFC 的归档。
- 范围（只有这六项，与方案书第 9 节 Phase 2 一致）：运行存储；只读实时接力图；情境抽屉与底坞；`LiveRunPanel` 字段迁移；交接棒连线卡；证据矩阵（条件 × 门禁结果，三态）。四个里程碑、十条验收标准：里程碑 1 运行存储与证据记录（标准 1、2）；里程碑 2 接力图、情境抽屉、交接卡（标准 3、4）；里程碑 3 底坞、字段迁移、运行跟随（标准 5、6、7）；里程碑 4 证据矩阵与放行旅程（标准 8、9、10）。Phase 3、Phase 4 和二期的内容都写进了 Non-Goals。
- 与方案书的差异（都是为了让方案书要的东西有事实可显示，不增删上面六项）：
  - 新增 `gate_receipt` 运行事件。方案书没有提门禁回执；但引擎目前不把门禁命令的结果结构化地记下来（通过时什么都不记，失败时只记一条不带退出码的事件），证据矩阵就没有"有门禁回执"这一态可显示，交接卡也拿不到"门禁命令与退出码"。回执是 `events` 表里的一种新事件，不改数据库结构；本期之前的运行没有回执，如实显示为没有。
  - 新增三个只读接口（交接列表、交接物、证据表）。推导放在服务端：前端只保留最近 200 条事件，在前端推导会把更早的交接和回执算丢。
  - 证据矩阵的关联规则定为"字面引用"：验收条目自己的文字里逐字出现某条回执的命令才算"有门禁回执"；只逐字出现了改动文件的路径算"仅有改动文件"；其余"未关联"。不做相似度匹配，不调用模型。原因是绑定关系由谁产生仍未定（方案书第 13 节第 1 项，Phase 3 之前由用户定），本期只显示 RFC 里白纸黑字写着的关联。定稿时比草稿多加一句：只有一个词的命令（例如 `make`）必须写在行内代码里才算引用，免得正文里的普通词被当成引用而显示出"通过"。
  - 没有被任何条目引用的回执单列为"运行级回执"，不藏起来，也不硬配给某一条。
  - 从矩阵勾选未满足的条件发起返工（方案书 8.2）本期不做，理由同上，写进了 Non-Goals。
  - 运行存储的"跟随最新运行"按方案书 5.5 写成显式状态：自己刚发的运行默认跟随，打开旧运行后关闭。
- 定稿前对着现在的代码核过的三处：
  - Goals 第 2 条"`role_invoked` 已带 `artifact_key`"：上一条已交付，成立。
  - 四处门禁命令确实都经过 `run_gate_suite`：`engine.py` 里合并冲突解决后的门禁（`_merge_with_conflict_resolution` 的 `gate_checker`）、任务的 `verify_cmd`（`_execute_task`）、里程碑门禁（`_execute_milestone` 的补救循环内），以及 `web_server.py` 的 `_gate_integrated_commit`（终审时基准分支已移动才会运行）。
  - 工作台顶行现在有就绪胶囊和按需展开的向导，RFC 里补了一句：抽屉和底坞放在工作台正文里、胶囊那一行的下方；向导仍在阶段上方展开，不替换接力图。另把 `LiveRunPanel` 的说法写准：它不再自己开事件流，数据经现有 props 来自运行存储。
- 写入前自检（四项全部满足）：
  - 范围没有超出六项：逐条对照 Goals 和 Architecture & Deliverables，新增的回执事件和三个接口都只服务于交接卡和证据矩阵。
  - 没有违反已拍板的决策：引擎不消费工作流图或预设；一份 RFC 只做一期；证据矩阵不改 `schemas.py`、三态如实显示、改过文件不算通过；未上报费用、空门禁、未知交接的如实显示写进了 Constraints；`studioMode`、`liveViewActive` 和三个回滚按钮本期保留；没有单次运行预算覆盖、费用预报和常驻副驾。硬性约束（标准库、不改数据库结构和 PlanDAG、会话文件格式、阶段枚举、`normalize_spec`、文案键位）都在 Constraints 里。
  - 每个里程碑都有可验证的验收标准（对应关系见上）。
  - `rfc_checker.check_rfc_readiness`：评分 100，`safe_for_overnight` 为真，无缺失章节，无警告；`extract_verification_commands` 取到四条命令。
- 验证：`tests.test_rfc_checker` 与 `tests.test_desktop_app` 共 46 项通过（它们读 RFC 检查器和文档里的固定字样）；本条没有代码改动，没有重跑全量。
- 未验证：没有用真实规划模型对这份 RFC 做规划调用（Phase 1 立项时做过一次路线图抽查，那次要花约 8 分钟的真实模型额度）；本期由本对话直接按里程碑施工，不经引擎规划，所以不依赖它。
- 状态：已立项，未施工。回退标签 `pre-p2-rfc-20261127` 指向 `582f0e7`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261127-p2-m1-run-store

- 时间：2026-11-27（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 2》里程碑 1（运行存储与证据记录），对应验收标准 1、2。授权同前。分工：后端（回执、证据模块、三个接口）由本会话（Fable 5.2）直接施工；前端运行存储委托给一个 Opus 5.5（effort=high）子代理并行施工，只动 `web/`，不做 git 操作；本会话读完整 diff、重跑验证、浏览器实测并交付。分支 `feat/p2-m1-run-store`，基线 `f800aca`。
- 改动：
  - `src/vibebaton/evidence.py`（新增，只用标准库，不读写数据库）：`receipt_payload` 与 `record_gate_receipts`（每条门禁命令写一条 `gate_receipt` 事件，payload 为 `scope`、`target_id`、`command`、`exit_code`、`passed`、`duration_sec`、`output_tail`，输出只留末尾 4000 个字符）；`gate_receipts`（从事件读回执，"通过"只认退出码为 0）；`derive_handoffs`（按计划的每条接力边列出一次交接和事件记下的内容）；`read_artifact`（按该运行记录过的 `artifact_key` 读提示词和输出，各自最多 200000 字节）；`acceptance_criteria` 与 `derive_evidence`（验收条目 × 回执与改动文件，三态）。
  - `src/vibebaton/engine.py`：新增 `_run_gates`，任务检查（scope `task`，目标是任务 ID）、里程碑门禁（`milestone`，里程碑 ID）、合并冲突解决后的门禁（`merge`，目标是 `task_<id>` 或 `milestone_<id>` 开头的合并范围）三处改为经它运行并留回执；对 `run_gate_suite` 的调用方式不变。
  - `src/vibebaton/web_server.py`：终审时基准已移动、重新整合后跑的门禁留回执（scope `final`，目标是运行 ID），失败时先留回执再拒绝；新增三个只读路由 `GET /api/runs/{run_id}/handoffs`、`/artifacts/{artifact_key}`、`/evidence`。
  - `web/src/state/runStore.ts`（新增）：不依赖 React 的存储加 `useRunStore` 钩子，接管事件流（快照与单条事件、只留最近 200 条、重连状态）、所选运行、最新运行、最近运行列表、同步状态、跟随最新运行和运行控制（暂停、继续、批准、驳回、刷新）。
  - `web/src/App.tsx`：`AppContent` 不再自己开 `EventSource`、不再存这些状态，改为创建并读取存储（净减约 170 行）；提醒去重、额度同步、`liveViewActive`、画布与回放等留在原处。`web/src/components/inspector/LiveRunPanel.tsx`：删掉自带事件流的回退，数据经现有 props 来自存储。
  - `web/src/api/client.ts`：三个接口的类型与调用（`getRunHandoffs`、`getRunArtifact`、`getRunEvidence`）。
  - 测试：新增 `tests/test_evidence.py`（18 项）、`tests/test_gate_receipts.py`（4 项，真实引擎与 git）、`tests/test_evidence_api.py`（5 项）、`web/src/state/runStore.test.ts`（25 项）；`tests/test_conflict_resolver_engine.py` 三个现有用例和 `tests/test_guided_lineage_api.py` 两个现有用例里各加了回执断言，`LiveRunPanel.test.ts`、`client.test.ts` 各加 2 项。没有删改任何原有断言。
- 决策：
  - 跟随规则：初始跟随；`selectRun`（从运行历史里挑）只有挑的是最新运行才保持跟随；`followRun`（工作台刚发车或恢复自己的运行）开启跟随；`backToLatest` 回到最新并恢复跟随。流里来的快照只在"还没选过运行、就是正在看的运行、或正在跟随且原先看的是上一个最新运行"时替换正在看的运行，否则只更新"最新运行"。与原行为只有一处不同：挑过旧运行之后，即使它后来又成为最新，再出现更新的运行也不会被带走，这正是验收标准 7 要的。
  - 提醒去重和额度同步通过回调留在 App，没有搬进存储：它们属于提醒和就绪两个功能，不属于"运行"。`LiveRunPanel` 独立渲染时的本地运行控制保留（现有测试在用），与存储共用同一个 `performRunAction`，没有两份实现。
  - 交接按计划的边列出（规划或上一个里程碑 → 任务 → 里程碑 → 下一个任务或终审），每条带 `recorded`：进入任务的交接要有对该任务的调用事件，任务交给里程碑要有 `task_passed`，里程碑交出要有 `milestone_passed`，交给终审要有 `ready_for_final_gate`。没有事件就是 `false`，其余字段为空或 `null`，不从计划补。交接和回执都用事件行的 `id` 作标识。
  - 证据表的引用规则按立项时定的字面引用实现：条目文字取自验收章节的编号项及其续行，围栏代码块不算条目自己的文字；命令要逐字出现，单个词的命令必须在行内代码里；路径要作为完整路径出现（`my-greeting.txt` 不算引用了 `greeting.txt`）。一个条目引用的每条命令都以最新一张回执为准，全部退出码为 0 才显示通过；回执里自带的 `passed` 字段不被采信，只看退出码。
  - 交接物接口先查这个键是否被该运行的 `role_invoked` 记录过，再要求键只含字母、数字、点、下划线和短横线，最后才拼路径；路径形状的键（含 `..`、斜杠、反斜杠）一律 404。
  - 证据表只读运行自己的 RFC 快照（`rfc_snapshot_path` 或 `.baton/runs/<run_id>/00_RFC.md`），读不到就返回 `rfc_available: false` 和零行，不退回去读可能已改动的现行 RFC。
  - 案例导出没有改：它把不认识的事件种类按"信息"写进回放轨迹，`gate_receipt` 也会这样出现，文字是命令加 PASS 或 FAIL，照常经过脱敏。
- 验证（已验证）：
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`，清掉 `PYTHONIOENCODING`）：1054 项通过、跳过 6 项，无失败（基线 1027 项，新增 27 项）。
  - 前端：vitest 76 个文件、952 项通过（基线 75 个文件、923 项，新增 29 项），`npm --prefix web run typecheck` 无报错，`npm --prefix web run build` 成功。子代理跑了一遍，本会话在最终工作树上重跑一遍，数字一致。
  - 先失败后通过：前端新测试在实现前 4 项失败（模块不存在、三个调用不存在、面板源码里有 `EventSource`、不传快照时面板自己去开流）。后端回执做了变异检查：临时让 `record_gate_receipts` 不写事件，`test_gate_receipts` 3 项、冲突解决 3 项、终审 2 项共 8 项失败，恢复后通过。证据模块的单元测试与模块是同时写的，没有单独的先失败记录。
  - 验收标准 1：四种范围各有测试。任务检查与里程碑门禁用真实引擎跑；里程碑门禁先失败一次时得到"失败、通过、通过"三张回执，失败那张退出码非 0 且带输出；合并门禁在冲突解决成功和门禁拒绝两种情况下各一张（通过 / 失败），解决失败时没有；终审重新整合得到两张 `final` 回执，门禁失败时得到退出码 7 的失败回执且主分支没有移动。不带门禁命令的计划没有回执，证据表里没有任何一行通过。真实服务端加真实守护进程、模型 CLI 为替身的一次精简流程运行里：两条里程碑门禁各一张回执；交接三条全部有记录；条目 1（文字里用行内代码写了 `python hello.py`）为"有回执、通过"，条目 2（只提到 hello.py）为"仅有改动文件"，条目 3 为"未关联"；没被引用的 `git status --short` 列在运行级回执里；交接物接口返回提示词和输出，路径形状的键和 `00_RFC` 返回 404。
  - 验收标准 2，浏览器（演示仓库 `m1a`，全新浏览器配置，英文，1440×900，脚本统计页面创建过的所有 `EventSource`）：从蓝图粘贴 RFC 发车，执行环节延时 45 秒。工作台施工页和专业界面 Live Run 面板显示的是同一个运行 ID；专业界面点"Pause"后服务端状态为 PAUSED，回到工作台看到暂停提示条，在工作台点"Resume Run"后服务端回到 RUNNING；在专业界面的运行历史里打开先前已完成的运行，6 秒后仍停在它上面（另一个运行此时在跑），再选回当前运行正常。整个过程页面只创建过 1 个事件流连接（`/api/runs/stream`）。
  - 截图 7 张，在 `D:\Projects\VibeBaton-evidence\phase2\m1\`：`01-workbench-build-shows-the-launched-run.png`、`02-pro-live-run-panel-shows-the-same-run.png`、`03-pro-paused.png`、`04-workbench-sees-the-pause.png`、`05-pro-older-run-stays-while-another-runs.png`、`06-workbench-stop-confirmation.png`、`07-stop-not-settled-yet.png`。
- 未验证：
  - 验收标准 2 里的"停止"没有在浏览器里走到底，见下一段的第一条；停止的代码路径本轮没有改动（工作台直接调用停止接口，不经过运行存储），相关的现有测试全部通过。失败运行上的停止留到里程碑 4 的旅程里再走。
  - 断网重连提示、演示模式（无本地服务）下的空状态、专业界面里的批准与驳回，只有组件测试和存储测试覆盖，没有在浏览器里走。
  - 合并门禁和终审门禁的回执只有测试覆盖，没有在替身运行里出现（需要冲突或基准移动）。
  - 真实模型没有参与。
- 途中发现、未处理：
  - 暂停后停止会卡住（原有行为，与本轮无关）：运行在任务执行到一半时被暂停，守护进程退出，任务状态留在 RUNNING；这时在工作台暂停提示条里点"Start New Blueprint"并确认，停止接口一直回答"has not settled; stop remains requested"，重试也一样，因为停止请求记的是"当时没有执行者"，而库里还有一个忙碌状态的任务（`db.run_stop_settled`）。点"Resume Run"仍然可以继续。这属于引擎的停止与暂停语义，不在本期范围里，需要用户决定是否另行处理。
  - 专业界面在隐藏状态下挂载实时画布，切过去时画布区是空的，要点一下适应视图（原有行为）。
  - 存储的回调闭包取自首次渲染，依赖 `push`、`syncQuotaReadiness` 保持同一引用（现在都是稳定引用）。
  - 先前通过接口发的运行停在待终审时，会挡住从界面的新发车（"仓库已有活动运行"，既有规则）；实测脚本改为先批准它再测。
- 状态：自检通过，已交付。代码提交 `41200c5`；回退标签 `pre-p2-m1-20261127` 指向 `f800aca`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261127-p2-m2-relay-drawer

- 时间：2026-11-27（本机时间）。目标及授权：现行 RFC 里程碑 2（接力图、情境抽屉、交接卡，前端），对应验收标准 3、4。授权同前。分工：一个 Opus 5.5（effort=high）子代理按施工说明施工，只动 `web/`；本会话（Fable 5.2）读完整 diff、重跑验证、浏览器实测、补修并交付。分支 `feat/p2-m2-relay-drawer`，基线 `1a4fdb7`。
- 改动：
  - 只读接力图（`GuidedWorkbench.tsx` 的 `GuidedLiveCanvas`、`CanvasWorkspace.tsx`）：施工阶段的图沿用现有画布，新增可选属性 `readOnly`（节点不可拖动、不可连线、不可删除，仍可平移缩放）、`onEdgeClick`、`onPaneClick`；不传这些属性时画布与原来完全一样，专业界面不受影响。点节点或连线只设置工作台自己的选中状态，点空白清除。
  - 两类连线（新增 `web/src/engine/relayHandoffs.ts`）：把连线两端的节点换成交接 ID（`planner>task:T1` 这类），只有服务端交接列表里 `recorded` 为真的连线保持实线；`recorded` 为假、列表里没有（例如专家会诊的连线）、或列表还没取到的连线画成虚线并变淡，同时从"活动中""已走过"两个集合里剔除，不显示粒子动画和变色。图左上角有图例。
  - 情境抽屉（新增 `ContextDrawer.tsx`、`.css`）：施工主舞台右侧固定 360 像素（窗口窄于 1100 像素时排到图下方），不是浮层。主人由纯函数 `drawerOwner` 决定：待处理决策、选中的对象（任务 / 其他节点 / 连线）、运行总览。"技术细节"默认收起，展开状态按面板类型存在 `localStorage`（键 `vibebaton.drawerDetails.<类型>`），只在用户亲手点击时写。
  - 交接卡（新增 `HandoffCard.tsx`、`.css`）：标题是"交出方 → 接手方"，下面是"有事件记录，记录时间……"或"未知：没有事件记录这次交接"。技术细节里逐项列出交付物（每次调用的角色、型号、结果、耗时，"查看提示词""查看输出"点了才读）、改动文件、门禁（命令、退出码、通过或失败、范围、输出末尾）、评审结论、接管状态、阻塞原因；没有记录的项写"未知"，没有回执写"没有门禁回执"。
  - 任务详情和决策表单改为抽屉里的面板：`NodeDetailDrawer` 加内嵌形态（没有遮罩和对话框语义，不绑 Esc），`GuidedDecisionDrawer` 加标题属性，决策表单加提交按钮文字属性；决策面板的标题是"任务 T3 需要你做一个决定"，按钮是"回复任务 T3"。
  - 交接列表的读取：施工阶段在运行、最后一条事件的 `id` 或运行状态变化时重取，丢弃过期回应；失败时保留上次结果并给一句可重试的提示。
  - 文案：新增 `guided.relay` 一组，中英文键位一致；施工页的提示改为"节点和连线都能点、这里不会改动它"。
  - 复核和浏览器实测中由本会话补的两处：计划出来后图会长出新的节点，画布原来不会重新适应视图，右边的节点和连线落在可视区之外；加了 `relayStructureKey`，节点或连线的集合变化时重新适应一次（状态变化不触发），带测试。只读模式下隐藏画布控制条上的"锁"按钮，它本来可以把拖动重新打开。
- 决策：
  - 抽屉里同时挂着决策面板和任务面板，只显示主人那一个。这样现有的工作台测试（按组件类型查找这两个元素、并要求两者同时存在）不用改断言，任务详情也不用在决策处理完后重新加载。
  - 决策优先于选中：有待处理决策时，再点节点或连线只会记下选中（图上有选中样式），抽屉仍是决策；决策答复后回到选中的对象。
  - 交接卡的"未知"放在不展开就能看到的上半部分；其余各项放在技术细节里。未记录的交接仍会逐项显示已有的记录（例如里程碑门禁的回执），只是交接本身标为未知。
  - 交付物只显示角色和记录到的型号，没有显示工具名：交接记录里只有型号字符串，没有去拼。工具与型号的显示沿用现有格式化函数，新增的 `formatProviderModel` 是把任务详情里原有的拼接搬出来共用。
  - 任务详情不再以浮层形式挂在页面末尾，验收阶段也就不会再弹出它；验收页原本没有入口能打开它。`NodeDetailDrawer` 的浮层形态和 `GuidedDecisionModal` 现在没有生产代码调用，保留了文件和它们的测试，留待 Phase 3 撤旧壳时一并处理。
  - 选中样式通过 React Flow 外层元素的类名实现，没有改 `BatonEdge`，免得影响专业界面。
- 验证（已验证）：
  - 前端：vitest 80 个文件、984 项通过（基线 76 个文件、952 项；子代理新增 31 项，本会话新增 1 项），`npm --prefix web run typecheck` 无报错，`npm --prefix web run build` 成功；子代理和本会话各跑一遍。后端没有改动，没有重跑 Python 全量（上一条为 1054 项通过）。
  - 先失败后通过：子代理记录了先写测试时 6 个测试文件全部失败（模块或导出不存在、标题与按钮文字断言失败、内嵌形态测到绑了 Esc），并对连线规则做了两次变异检查（把"有记录"放宽、不剔除虚线的活动状态，各 3 项失败）。
  - 改过查找方式的现有测试只有 `GuidedWorkbench.test.ts` 里两处：原来调用画布的 `onTaskClick('T1')`，现在调用 `onSelect({kind:'node', id:'live-task-T1'})`，断言没有改。`guidedLoop.test.ts` 没有动。
  - 验收标准 3，浏览器（演示仓库 `m2b`，替身 CLI，英文，1440×900）：施工中点任务节点、规划节点、三条连线，抽屉的主人依次变为 task、node、handoff，阶段一直是施工，页面全程只有一条事件流；拖动任务节点后位置不变，可连接的连接点为 0 个，按 Delete 后节点仍是 4 个；点空白处回到运行总览；控制条上没有"锁"按钮。
  - 验收标准 4，浏览器：执行环节进行中时，"规划 → 任务"是实线，另外两条是虚线；任务合并后"任务 → 里程碑"变实线；里程碑还没通过时"里程碑 → 终审"保持虚线。未记录的交接卡写"Unknown: no event records this handoff"，交付物、改动文件、评审结论、接管状态都写 Unknown，门禁写"No gate receipts"，整张卡没有"Passed"字样。有记录的"任务 → 里程碑"卡显示交出方 L2 Critical Executor、型号、结果 ok、耗时 25.7 秒、改动文件 hello.py，点"View prompt""View output"后读出提示词和"Stub executor: wrote hello.py."。门禁先失败一次的运行里，"里程碑 → 终审"卡列出两张回执：`python hello.py` 失败、退出码 1，和 `python hello.py` 通过、退出码 0，各带输出末尾。
  - 展开状态：展开过的面板类型刷新后再打开仍是展开的，另一种类型不受影响。窗口 1000 像素宽时抽屉排到图的下方。
  - 中文界面（`m2b` 与 `m2a`）：图例、运行总览、未记录与有记录的交接卡文案逐项读过；任务级人工决策出现时抽屉主人为决策，标题"任务 M1T1 需要你做一个决定"，按钮"回复任务 M1T1"，此时再点节点或连线主人仍是决策。
  - 截图 13 张，在 `D:\Projects\VibeBaton-evidence\phase2\m2\`：`en-01-relay-graph-overview-drawer.png`、`en-02-task-selected-details-open.png`、`en-03-planner-node-selected.png`、`en-04-recorded-handoff-card.png`、`en-05-unrecorded-handoff-card-says-unknown.png`、`en-06-handoff-card-deliverable-prompt-and-output.png`、`en-07-handoff-card-gate-receipts-fail-then-pass.png`、`en-08-narrow-1000px.png`、`zh-01-overview.png`、`zh-02-unrecorded-handoff-with-receipts.png`、`zh-03-recorded-handoff.png`、`zh-04-decision-owns-the-drawer.png`、`zh-05-decision-keeps-the-drawer-while-an-edge-is-selected.png`。
- 未验证：
  - 交接卡里的评审结论、合并门禁回执、阻塞原因有值时的样子，只有组件测试覆盖：替身运行里没有逐任务评审通过、合并冲突和带错误的任务。
  - 专家会诊（panel）运行的接力图没有在浏览器里看；它的连线没有对应的交接，按规则都是虚线。
  - 交接列表读取失败时的提示与重试、提示词被截断时的说明，只有组件测试覆盖。
  - 浅色主题没有看。真实模型没有参与；点击由 DevTools 协议派发。
- 途中发现、未处理：
  - 任务级人工决策批准后会立刻再次进入等待（原有行为，引擎一侧）：逐任务评审要求修改计划时任务进入 WAITING_HUMAN；在工作台里选"批准"后运行恢复，但守护进程重新进入里程碑时发现该任务仍是 WAITING_HUMAN，马上又发起同一个决策。里程碑级的决策（里程碑评审要求修改计划）批准后会重新评审并继续，实测能走到待终审。这是引擎对"批准"的语义问题，不在本期范围，需要用户决定是否处理；里程碑 4 的旅程 1 将用里程碑级决策。
  - 里程碑级决策在事件里没有任务 ID，工作台的决策面板目前只认带任务 ID 的决策，这类决策只能在顶部提醒条里答复。里程碑 3 迁移 `LiveRunPanel` 的"人工决策"字段时补上运行级的答复。
  - 图里的节点仍显示编辑用的连接点标签（approve、reject 等），在只读图里没有用处；属于画布节点的原有画法，没有改。
  - 实测环境的问题（与产品无关）：演示运行的 git 子进程偶尔以退出码 3221225786（被中断）失败，多发生在运行期间另有工具调用结束的时候；改成用独立的隐藏窗口启动演示服务端、每次运行期间只用一个长命令驱动之后可以稳定跑完。失败的那几次重跑即过。
- 状态：自检通过，已交付。代码提交 `2390654`；回退标签 `pre-p2-m2-20261127` 指向 `1a4fdb7`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261128-p2-m3-dock-migration

- 时间：2026-11-28（本机时间）。目标及授权：现行 RFC 里程碑 3（底坞、`LiveRunPanel` 字段迁移、运行跟随），对应验收标准 5、6、7。授权同前。分工：一个 Opus 5.5（effort=high）子代理按施工说明施工，只动 `web/`；本会话（Fable 5.2）读完整 diff、重跑验证、浏览器实测、补修并交付；后端的一处小改动由本会话直接做。分支 `feat/p2-m3-dock-migration`，基线 `cd9aed7`。
- 改动：
  - 底坞（新增 `web/src/components/guided/BottomDock.tsx`、`.css`）：只在施工和验收阶段、且有正在查看的运行的快照时出现，蓝图阶段没有。收起时一行（33 像素，含边框），左边是最新一条事件的时间、事件名、任务 ID 和摘要，右边是重连 / 同步状态徽标和"展开"按钮。展开后三个标签页，高 280 像素，内部滚动：时间线（顶部固定写"只显示最近 200 条事件"，每条可展开原始备注，新事件到来滚到底）；终端（最近 200 条事件里的每次模型调用，点一项读取它落盘的输出和提示词，没有记录写"未记录"，并写明这不是实时输出）；门禁（该运行的全部回执，从新到旧，通过与否只看退出码，没有回执写"没有门禁回执"）。展开与否和所选标签页只在用户点击时存入 `localStorage`（`vibebaton.dock.open`、`vibebaton.dock.tab`）。
  - 运行总览面板（`ContextDrawer.tsx` 的 `RunOverviewPanel`）接下 `LiveRunPanel` 的字段：上半部分是状态一句话、状态徽标、总耗时（运行中走表）、完成的任务数、总费用（没上报写"未上报"）与覆盖率、提醒行；操作按钮是"暂停运行 <短 ID>"或"继续运行 <短 ID>"、"停止运行 <短 ID> 并回到蓝图"（走原有的停止并重新规划确认）、"打开战报"、"模型单价"和运行历史下拉框；技术细节里是阶段耗时、模型耗时（调用次数、平均、占比、估算标记、token、费用或"未上报"）、任务列表（点一行等于点图上的任务节点）、运行 ID 与状态代码。
  - 任务面板（`NodeDetailDrawer` 内嵌形态）的技术细节补上自愈 / 评审驳回 / 升级计数、最近错误、允许改动的文件、该任务的事件。
  - 战报弹窗从 `LiveRunPanel` 抽成共用的 `web/src/components/inspector/BattleReportModal.tsx`（渲染 / 原文切换、复制），专业界面和抽屉用同一份。
  - 运行级人工决策（新增 `runLevelDecision` 与 `RunDecisionPanel`）：运行在等人、但决策没有指明任务时（例如里程碑评审要求修改计划），抽屉的决策面板显示运行的提示、备注框和两个按钮"批准，让运行 <短 ID> 继续""驳回并暂停运行 <短 ID>"，经运行存储的 `changeRun` 发出。任务级决策面板在标题下加一行运行短 ID。
  - 查看旧运行（`GuidedWorkbench.tsx`）：新增"正在查看的运行"状态。从运行历史挑了另一个运行后，工作台按它的状态显示施工或验收，顶行出现"正在查看运行 <短 ID>"和"回到当前运行"（没有当前运行时是"回到蓝图"）；快照只在属于正在查看的运行时才采用，否则显示"正在读取运行……"或读取失败与重试；查看期间不写会话，属于当前运行的提示条和停止操作不显示。
  - `App.tsx` 把运行存储的 `recentRuns`、`syncStatus`、`reconnecting`、`liveNowSec`、`controlsBusy`、`selectRun`、`changeRun` 和提示函数传给工作台。`web/src/i18n/liveEvents.ts` 补上 `gate_receipt`、`human_decision`、`plan_flow_selected` 三个事件名。新增文案 `guided.dock` 一组和 `guided.relay` 下若干键，中英文键位一致。
  - 后端 `src/vibebaton/web_server.py`：`GET /api/runs/{run_id}/handoffs` 的返回增量加入 `receipts`（该运行的全部门禁回执，从旧到新），给底坞的门禁页用；`tests/test_evidence_api.py` 两个现有用例里各加一条断言。
  - 复核和浏览器实测中由本会话补的两处：
    - 运行历史原来只在施工阶段的总览里，验收和蓝图阶段没有抽屉，也就没有入口打开旧运行（旅程 1 要求返工后旧运行保留只读入口）。抽出 `RunHistorySelect`，施工阶段仍在总览里，其余阶段放在工作台顶行；带测试（验收阶段打开旧运行不写会话；蓝图阶段打开旧运行后"回到蓝图"能回去）。
    - 接力图的容器加 `overflow: clip`。图比可视区大时（例如底坞展开后图变矮），容器本身可以被程序滚动，滚动之后点击会落在错误的位置；现在只能平移，不能滚动。
- 决策：
  - 短 ID 取运行 ID 的最后 6 个字符，与引擎给分支起名用的后缀相同，悬停显示完整 ID。所有会改变运行的按钮都把它写在文字里，发出的请求用的就是这个运行（测试断言按钮文字里的短 ID 与请求参数是同一个运行）。
  - "停止"没有新增一种方式：总览里的停止按钮只在原有流程允许停止的情况下出现（当前运行、失败或已暂停、有会话），点了进入原有的确认步骤。
  - 查看旧运行时，验收页沿用 `GuidedSignOffPanel` 原有的能力，没有给旧运行加新能力，也没有额外禁用：旧运行若恰好停在待终审，原有的批准按钮可以作用在它身上；"要求修改"只对当前运行有效，其他运行会被拒绝。
  - 工作台不直接引用运行存储，数据和操作都经属性传入；不传时相应控件不出现，现有测试不用改。
  - `LiveRunPanel` 的"分享案例"不在 RFC 的清单里，没有迁移，专业界面保留。发车入口在工作台里就是蓝图阶段的发车卡，没有新控件。
  - 总费用一行在总览里总是显示（没有数据时写"未上报"），比 `LiveRunPanel` 多显示了一种情况，方向与如实显示一致。
  - 字段清单测试（`liveRunPanelInventory.test.ts`）除了逐项断言 21 个字段的新位置，还从 `LiveRunPanel.tsx` 和战报弹窗的源码里提取用到的全部 `messages.inspector.*` 文案键（46 个），要求每个键要么在"已迁移"里，要么在写明理由的"不迁移"名单里（专业界面自己的区域标题、任务手风琴标题、没有运行时的空状态、分享案例）。以后有人给 `LiveRunPanel` 加字段而没有迁移，这个测试会失败。
- 验证（已验证）：
  - 前端：vitest 82 个文件、1029 项通过（基线 80 个文件、984 项；子代理新增 44 项，本会话新增 1 项），`npm --prefix web run typecheck` 无报错，`npm --prefix web run build` 成功。
  - Python 全量：1054 项里 1053 项通过、跳过 6 项，1 项报错：`tests.test_guided_api.TestBrainstormApi.test_multi_turn_chat_accepts_history` 在等待回应时超时。单独重跑这个测试类 3 次都通过；开工前核对基线时也出现过一次同样形状的超时。它与本轮改动无关（本轮后端只在一个接口的返回里加了一个字段），按偶发处理并记在这里，Phase 2 收尾时再跑一遍全量。
  - 先失败后通过：子代理记录了实现前 3 个测试文件加载失败、4 项断言失败，并做了 7 次变异检查（不按正在查看的运行过滤快照、把任务级决策改发到当前运行、去掉查看旧运行时不写会话的保护、在旧运行上显示失败提示条、门禁通过改用回执自带的 `passed`、挂载时就写底坞的存储、去掉"最近 200 条"那句），每次都有测试失败，检查后恢复。改过搭建方式的现有测试只有 `GuidedWorkbench.test.ts` 的 `mount()`（多传一个默认为空的属性对象），断言没有改。
  - 验收标准 6，浏览器（演示仓库 `m3a`，替身 CLI，英文，1440×900）：蓝图阶段没有底坞；施工阶段底坞收起为一行、高 33 像素，显示最新事件；此时图（240–1080 × 132–867）、抽屉（1080–1440）和底坞（867–900）同屏可见，页面主体不滚动。展开后三个标签页，时间线第一行是"Shows the latest 200 events only"；终端页点一次调用读出了提示词，尚未写出的输出显示"Not recorded"；门禁页在还没有门禁时写"No gate receipts"，验收阶段列出三张回执（两张通过、一张失败，退出码分别为 0、0、1）。
  - 验收标准 5，浏览器：总览上半部分显示 Running、总耗时每两秒前进两秒、"Total cost Not reported · 0 of 1 calls reported usage"；技术细节里有阶段耗时（含 LIVE）、模型耗时（调用次数、平均、占比、估算标记、Not reported）和任务列表。"Open Battle Report"打开战报弹窗，切到原文能看到 Markdown 源码；"API Pricing"打开定价弹窗。"Pause run <短 ID>"后服务端为 PAUSED，按钮变为"Resume run <短 ID>"并出现"Stop run <短 ID> and return to the blueprint"；过几秒点继续后回到 RUNNING。任务面板的技术细节里有计数和任务事件。
  - 验收标准 7，浏览器：当前运行执行中，从运行历史打开先前已完成的运行，顶行显示"Viewing run <短 ID>"和"Back to the current run"，阶段变为该运行的验收，会话里的当前运行没有变。随后当前运行门禁失败、修复、并由里程碑评审要求人工决定：此时页面仍停在旧运行，屏幕上没有任何决策面板，底坞也仍是旧运行的。点"Back to the current run"后抽屉主人变为决策，标题"Run <短 ID> needs a decision from you"，写明是里程碑 M1 的评审；填备注后点"Approve and let run <短 ID> continue"，页面发出的请求是当前运行的 `/resolve`，内容为批准加备注，运行继续并到达验收。整个过程页面只有一条事件流。
  - 截图 14 张，在 `D:\Projects\VibeBaton-evidence\phase2\m3\`：`01-blueprint-no-dock-history-in-top-row.png`、`02-build-graph-drawer-and-collapsed-dock.png`、`03-overview-technical-details.png`、`04-battle-report-from-the-overview.png`、`05-paused-from-the-overview.png`、`06-dock-timeline.png`、`07-dock-terminal.png`、`08-dock-gates-empty.png`、`09-task-panel-with-counters-and-events.png`、`10-viewing-the-older-run.png`、`11-older-run-stays-while-the-current-run-asks.png`、`12-run-level-decision-names-the-run.png`、`13-sign-off-with-dock-gates.png`、`14-sign-off-dock-collapsed.png`。
- 未验证：
  - 中文界面下的底坞和总览只读过组件测试里的文案，没有在浏览器里看；浅色主题、窄于 1100 像素的布局没有看。
  - 从总览走完"停止并回到蓝图"、战报的复制按钮、定价弹窗里的操作、重连与读取失败的徽标，只有组件测试覆盖。
  - 任务级决策发往旧运行、运行级决策的"驳回"，只有组件测试覆盖。
  - 真实模型没有参与。
- 途中发现、未处理：
  - 暂停后马上继续，继续会丢（原有行为，引擎一侧）：暂停后约一秒内点继续，请求被接受，但运行仍停在 PAUSED，要再点一次；隔几秒再点则正常。批准一个人工决策也有同样的窗口：运行刚进入等待的一两秒内就批准，恢复的守护进程会直接以"Milestone M1 failed"结束，隔几秒再批准则正常继续。看起来是前一个守护进程还在收尾时新的守护进程已经启动。属于引擎的并发问题，不在本期范围，需要用户决定是否处理；实测脚本里对这两个操作都加了几秒等待。
  - 正在查看的若恰好是存储里的"最新运行"而它又不是会话的当前运行（例如命令行另起了一个更新的运行），之后再出现更新的运行时存储会跟过去，工作台会一直停在"正在读取运行……"，不会显示别的运行的内容，要点"回到当前运行"或重新选择。
  - 在总览里开着战报或定价弹窗时，如果来了待处理决策，抽屉切到决策，弹窗随总览一起关闭。
  - 顶部提醒条（`AttentionBanner`）仍保留自己的批准 / 驳回按钮，与抽屉里的决策面板并存；把它降级为只指路属于 Phase 3 的收件箱。
- 状态：自检通过，已交付。代码提交 `3541fe8`；回退标签 `pre-p2-m3-20261128` 指向 `cd9aed7`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261128-p2-m4-evidence-matrix

- 时间：2026-11-28（本机时间）。目标及授权：现行 RFC 里程碑 4（证据矩阵与放行旅程），对应验收标准 8、9、10；同时是 Phase 2 的收尾：两条放行旅程在浏览器里走通、README 按现状更新、十条验收标准逐条给出证据。授权同前。本条由本会话（Fable 5.2）直接施工，没有用子代理。分支 `feat/p2-m4-evidence-matrix`，基线 `2e49ccb`。
- 改动：
  - 新增 `web/src/components/guided/EvidenceMatrix.tsx`、`.css`：验收页的证据矩阵。本次运行的 RFC 快照里每条编号的验收条件一行，一个证据格，三态：有门禁回执（按回执如实显示"通过"或"失败"，可展开看每张回执的命令、退出码、范围和输出末尾）、仅有改动文件（中性色，并写明"改了文件不等于检查过，所以不计入通过"）、未关联（中性色）。上方的汇总只数有回执的结果，例如"3 条验收条件中，1 条有通过的门禁回执"。下方单列"运行级回执"：这次运行里跑过、但没有任何条件提到的门禁命令。整个运行没有任何回执时另有一句"这里没有任何一项算作通过"。
  - `GuidedSignOffPanel.tsx` 新增可选属性 `evidenceLoader`，矩阵放在任务计数之后、输出文件夹之前；`GuidedWorkbench.tsx` 把 `client.getRunEvidence` 接上去，读的是正在查看的那个运行。运行状态变化时重读（批准时的终审回执会进来），读取失败给出重试，读不到时不显示别的运行的行。
  - 文案：新增 `guided.evidence` 一组，中英文键位一致。
  - `README.md`、`README.zh-CN.md` 各 1 处、`docs/TUTORIAL.md` 2 处（只改事实）：引导模式的"施工"由"任务地图加任务详情抽屉"改为只读接力图、情境抽屉（含交接卡、运行总览、决策）和底坞；"验收"补上证据矩阵和三态。教程里"决策卡"和"提交决定"的说法改为抽屉里的决策面板和写明对象的按钮。
- 决策：
  - 格子显示"通过"要同时满足三件事：服务端判这一行为有回执、结果为通过、并且前端自己核对这一行每条命令的最新一张回执退出码都是 0。任何一项不满足都不是"通过"；回执里自带的 `passed` 字段不被采信。这是在服务端规则之外再守一道，免得以后接口变了就出现没有回执的绿格。
  - 子修订的 RFC 快照里同时有上一版蓝图和修订后的蓝图（中间隔着"Requested changes"一节），两套编号的验收条件都会各占一行，编号会重复。没有擅自只取后一套：哪一套算数属于"绑定关系由谁产生"的问题，仍未定；现在两套都如实列出。
  - README 里 v1.2.0 的"新增 REST 接口"清单和测试数量徽标是当时的发布记录，没有改；本期新增的三个只读接口没有补进那份清单。
  - 截图放在仓库外的 `D:\Projects\VibeBaton-evidence\phase2\`，不提交，理由同前（截图里有本机路径）。
- Phase 2 十条验收标准的证据：
  - 标准 1（每条门禁命令一张回执；失败的写失败；本期之前的运行没有回执也没有通过）：`tests/test_gate_receipts.py`（真实引擎：里程碑门禁、任务检查、先失败后修复、不带门禁的计划）、`tests/test_conflict_resolver_engine.py`（合并门禁通过与被拒）、`tests/test_guided_lineage_api.py`（终审重新整合通过与失败）、`tests/test_evidence_api.py`（没有回执也没有键的运行能打开且没有任何通过）。浏览器：门禁先失败一次的运行里，交接卡和底坞门禁页都列出退出码 1 的失败回执和退出码 0 的通过回执（`m2\en-07`、`m3\13`）。
  - 标准 2（工作台与专业界面同一个存储、同一个运行；面板不自己开流；选择、暂停、继续、停止照旧）：`runStore.test.ts` 25 项和源码扫描（全仓只有 `runStore.ts` 创建 `EventSource`）；里程碑 1 的浏览器实测（两个界面同一个运行 ID、暂停与继续、看旧运行不被带走、全程一条事件流，`m1\01`–`05`）。"停止"见下面"未验证"。
  - 标准 3（施工里选中节点或连线只改抽屉，不改图、不离开实时视图）：`GuidedLiveCanvas.test.ts`、`GuidedWorkbench.test.ts` 的选中用例；里程碑 2 的浏览器实测（拖不动、连不了、删不掉，阶段始终是施工，`m2\en-01`–`05`）。
  - 标准 4（有记录与仅按计划的连线画法不同；未记录的交接卡写"未知"；有记录的交接卡逐项显示）：`relayHandoffs.test.ts`、`HandoffCard.test.ts`；里程碑 2 的浏览器实测（实线与虚线随事件变化、未记录卡上的"Unknown"、提示词与输出按需读取、失败与通过的回执，`m2\en-04`–`07`、`m2\zh-02`、`zh-03`）。
  - 标准 5（`LiveRunPanel` 清单里的每个字段都能在抽屉或底坞里找到；暂停、继续、停止和人工决策在那里能用并写明对象）：`liveRunPanelInventory.test.ts` 23 项（21 个字段逐项断言，外加源码里 46 个文案键的全覆盖断言）；里程碑 3 的浏览器实测（总览、技术细节、战报、定价、暂停与继续、任务面板、事件日志，`m3\02`–`09`），本条的两条旅程里又各答复了一次人工决策（`journey1\06`、`journey4\04`）。
  - 标准 6（底坞在蓝图阶段没有；收起为一行最新事件；展开有时间线、终端、门禁）：`BottomDock.test.ts`、`GuidedWorkbench.test.ts` 的底坞用例；浏览器（`m3\01`、`02`、`06`–`08`、`13`、`14`）。
  - 标准 7（看旧运行时别的运行的事件和待处理决策不改变正在看的运行；显示短 ID 和回去的入口；每个决策发到按钮写明的运行和任务）：`GuidedWorkbench.test.ts` 的查看旧运行与决策对象用例、`runStore.test.ts` 的跟随用例；浏览器两次：里程碑 3（运行级决策，`m3\10`–`12`）和本条的旅程 4（任务级决策，见下）。
  - 标准 8（验收页每条条件一行、三态之一；仅有改动文件为中性且不计入通过；没有证据写"未关联"；没有退出码为 0 的回执就没有"通过"）：`tests/test_evidence.py` 的证据表用例、`EvidenceMatrix.test.ts` 10 项（含变异检查）；浏览器见下面旅程 1 的第 3 步和第 8 步。
  - 标准 9（旅程 1 在同一个外壳里走通）：见下面"验证"。
  - 标准 10（全部 Python 测试、全部 Studio 测试通过，类型检查干净，生产构建成功）：见下面"验证"。
- 验证（已验证）：
  - 前端：vitest 83 个文件、1039 项通过（基线 82 个文件、1029 项，本条新增 10 项），`npm --prefix web run typecheck` 无报错，`npm --prefix web run build` 成功。
  - Python 全量（`PYTHONPATH` 指向工作树的 `src`，`VIBEBATON_DISABLE_MODEL_SYNC=1`，清掉 `PYTHONIOENCODING`）：1054 项通过、跳过 6 项，无失败（与上一条相同，本条没有改后端）。这是在最终工作树上跑的第二遍；第一遍 1054 项里有 1 项失败，是下面“途中发现”里记的耗时断言偶发项，单独重跑 3 次都通过。
  - 先失败后通过：矩阵的测试与组件同时写成；之后做了两次变异检查——把"仅有改动文件"当成通过时 5 项失败，把"有回执但失败"当成通过并去掉退出码核对时 4 项失败，恢复后全部通过。
  - 旅程 1（方案书第 10 节，新手闭环；演示仓库 `j1`，全新浏览器配置，英文，1440×900，替身 CLI）：
    1. 已就绪的工作区，打开即蓝图，就绪胶囊为 Ready。在对话框里写一句话发出，架构伙伴问了一个问题并给出选项，点选后蓝图五项清单全部明确，出现发车卡，写明精简流程。
    2. 核对确认后发车，进入施工，看到接力图。运行里里程碑门禁先失败一次，修复后通过，里程碑评审要求人工决定：抽屉切到决策，标题写明运行短 ID 和里程碑 M1；填了备注，点"Approve and let run …… continue"，页面发出的是这个运行的 `/resolve`（批准加备注），运行继续到验收。
    3. 验收页的证据矩阵：条件 1（文字里用行内代码写了 `python hello.py`）为"Gate receipt: passed"，展开有三张回执（失败、通过、通过，最新一张通过）；条件 2（只提到 hello.py）为"Changed files only"；条件 3 为"Not linked"；汇总"1 of 3 criteria have a gate receipt that passed"。
    4. 点"Request Changes"，写修改意见并提交：运行 A 变为 SUPERSEDED，页面回到蓝图，意见已在对话框里；发出后得到修订后的蓝图和发车卡，确认后建立子运行 B，B 的父运行是 A。
    5. 子运行 B 施工中同样要了一次人工决定（子运行的蓝图带着上一版的全文），答复后到达验收；矩阵里两套条件各三行，两条有通过的回执。
    6. 从顶行的运行历史打开父运行 A：顶行显示"Viewing run ……"和"Back to the current run"，A 以只读的施工视图显示，可点的只有"打开战报"和"模型单价"，没有任何能改变它的按钮；会话仍指向 B。
    7. 回到 B，点"Approve & Merge"：页面显示"Changes merged."和合并提交，B 为 COMPLETED。
    8. 空门禁：新开会话，粘贴一份没有检查命令的 RFC（计划不带任何门禁），运行到验收。矩阵两行都是"Not linked"，汇总"0 of 2 criteria have a gate receipt that passed"，并写着"这次运行没有记录任何门禁回执"；矩阵里没有任何绿色的通过标记，也没有"passed"的格子；底坞门禁页写"No gate receipts"。
    全程在同一个外壳里（顶栏、三步阶段轨、工作台，没有进过专业界面，也没有保存过模式），页面只开过一条事件流。
  - 旅程 4 的对象绑定部分（演示仓库 `j4`，全新浏览器配置）：先有一个已完成的运行 A。从界面发运行 B（三条目标，判为中等规模，走完整流程，带逐任务评审）。B 施工中，从运行历史打开 A：顶行"Viewing run <A>"，阶段为 A 的验收，底坞和验收页都是 A 的。随后 B 的任务评审要求人工决定（服务端 B 为 WAITING_HUMAN）：页面仍是 A，没有任何决策面板，仍只有一条事件流。在 A 的验收页逐行看证据：三行分别为有回执通过、仅有改动文件、未关联，另有一张运行级回执 `git status --short`；展开条件 1 看到 `python hello.py`、退出码 0。点"Back to the current run"：抽屉主人为决策，标题"Task M1T1 needs a decision from you"，下面写着"Run <B>"；选批准并点"Reply to task M1T1"，页面发出的请求是运行 B 的 `/resolve`，内容带 `task_id: M1T1`，没有任何请求发往 A。
  - `LiveRunPanel` 的每个字段在新界面里的位置，逐项对照里程碑 3 的截图：同步与重连状态在底坞右侧（`m3\02`）；运行历史在运行总览里、验收和蓝图阶段在顶行（`m3\02`、`m3\01`、`journey1\07`）；运行状态、总耗时、提醒行、计费合计与"未上报"和覆盖率在总览上半部分（`m3\02`、`05`）；阶段耗时、模型耗时（调用次数、平均、占比、估算标记、逐模型 token 与费用）、任务列表、运行 ID 在总览的技术细节（`m3\03`）；任务详情的模型、耗时、计数、文件、最近错误、事件在任务面板（`m3\09`、`m2\en-02`）；事件日志和原始备注在底坞时间线（`m3\06`）；暂停与继续在总览（`m3\05`）；人工决策的批准、驳回、备注在决策面板（`m3\12`、`journey1\06`）；战报的渲染、原文、复制（`m3\04`）；模型单价（总览按钮，弹窗内容读过文字，没有单独截图）；发车入口就是蓝图阶段的发车卡（`journey1\04`）。
  - 截图：旅程 1 共 17 张，在 `D:\Projects\VibeBaton-evidence\phase2\journey1\`：`01-ready-workspace-first-screen.png`、`02-one-sentence.png`、`03-guided-question.png`、`04-launch-confirmation.png`、`05-build-relay-graph.png`、`06-human-decision-in-the-drawer.png`、`07-sign-off-evidence-matrix.png`、`08-matrix-receipts-open.png`、`09-request-changes.png`、`10a-back-on-blueprint-with-the-note.png`、`10-revised-blueprint-confirmation.png`、`10b-child-run-decision.png`、`11-sign-off-of-the-child-revision.png`、`12-parent-run-still-reachable-read-only.png`、`13-child-revision-signed-off.png`、`14-no-gates-nothing-passed.png`、`15-no-gates-dock.png`。旅程 4 共 4 张，在 `D:\Projects\VibeBaton-evidence\phase2\journey4\`：`01-viewing-older-run-a-while-b-works.png`、`02-b-asks-while-a-stays-on-screen.png`、`03-evidence-of-run-a-row-by-row.png`、`04-decision-names-run-b-and-its-task.png`。
- 未验证：
  - 旅程 1 是分三段跑完的，不是一次不间断的脚本：第一遍走到"要求修改"之后脚本少了一步（没有把修改意见发出去），第二遍走到子运行时没料到它也会要人工决定；每次都在同一个浏览器页面、同一个服务端、同一份会话里从停下的地方接着走，产品一侧没有重来，也没有改代码。
  - 验收标准 2 里的"停止"：在已暂停的运行上点停止会卡在"尚未停稳"（里程碑 1 记过的原有问题），失败运行上的停止并重新规划本期没有在浏览器里走。停止的代码路径本期没有改动，相关的现有测试全部通过。
  - 证据矩阵里"有回执但失败"的格子、读取失败与重试、合并门禁和终审回执进入矩阵，只有组件测试和后端测试覆盖，替身运行里没有出现。
  - 中文界面下的证据矩阵、底坞、运行总览只核对过组件测试里的文案；浅色主题和窄屏下的验收页没有看。
  - 旅程 4 的后半段（从谱系查看三种回滚）属于 Phase 3，没有做。收件箱角标同样是 Phase 3 的内容：看旧运行时别的运行有待处理决策，目前页面上没有任何提示。
  - 全部浏览器实测都由替身 CLI 完成，没有调用真实模型；点击和输入由 DevTools 协议派发。
  - 文档改动没有测试覆盖；`tests/test_desktop_app.py` 只检查两份 README 里的几个固定字样，仍然通过。
- 途中发现、未处理（前三条里程碑条目里记过的不再重复，这里只列本条新发现的和对后续有影响的）：
  - 子修订的验收条件在矩阵里出现两套（见"决策"）。
  - 任务级人工决策批准后会立刻再次进入等待（里程碑 2 记过）：旅程 4 里答复之后运行 B 又回到同一个决策，这条旅程只验证了请求发往正确的运行和任务，没有验证运行因此继续。
  - Python 全量里有两个偶发失败的现有测试，都与本期改动无关，单独重跑都通过：`tests.test_guided_api.TestBrainstormApi.test_multi_turn_chat_accepts_history`（等待回应超时）和 `tests.test_allocation.TestAllocationReport.test_report_without_allocation_events_matches_legacy_bytes`（把耗时断言为 `0.0s`，偶尔得到 `0.1s`）。
  - 引擎写的运行总结在没有门禁命令时仍是"passed mechanical gates and AI reviews"，显示在顶部提醒条和战报里（Phase 1 记过，不在本期范围）；本期的证据矩阵、交接卡和底坞在同一页上如实显示"没有门禁回执"，两处说法并存。
- 状态：自检通过，已交付。Phase 2 四个里程碑全部交付，按授权到此停下，不开始 Phase 3。代码提交 `1bac2fa`；回退标签 `pre-p2-m4-20261128` 指向 `2e49ccb`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。

## 20261128-engine-decision-pause-stop

- 时间：2026-11-28（本机时间）。目标及授权：用户在 Phase 2 汇报后要求"修复第 2、3、4 条引擎问题"（任务级决策批准后重入等待；暂停后马上继续会丢、刚进入等待就批准会失败；已暂停的运行停止不了），修完后同意"提交并写 LOG"。合并到 `main` 和推送没有授权，本条只在分支上提交。本条由本会话（Fable 5.2）直接施工，没有用子代理。分支 `fix/engine-decision-pause-stop`，基线 `6bba2ec`。
- 改动：
  - `src/vibebaton/db.py`：
    - `record_human_decision`：决定为批准且运行状态更新成功时，同一事务里把等待人工的任务改回待执行。带任务 ID 的只改那一个，不带的改该运行全部等待中的任务；拒绝不动任务。
    - `release_run_execution`：执行者释放租约时，如果运行是 PAUSED 且没有停止请求，把它名下仍标着运行中、门禁检查中、评审中、冷却中的任务改回待执行。
    - 新增只读方法 `has_run_executor`。
  - `src/vibebaton/web_server.py`：新增 `_await_executor_exit`（最多等 `_EXECUTOR_EXIT_WAIT_SEC` = 10 秒，每 0.1 秒看一次，有停止请求时不等）。`/control` 的继续在运行为 PAUSED 时先等；`/resolve` 的批准在运行为 WAITING_HUMAN 时先等，等完执行者还在就返回 409 `RUN_BUSY`，不记录决策。
  - 测试：`tests/test_engine_lineage.py` 新增 3 项（暂停后执行者离开、任务回到待执行、停止能完成；批准等待中的任务后它被重新派发并走到待终审，拒绝不动任务；不带任务 ID 的批准放开全部等待任务）。`tests/test_guided_lineage_api.py` 新增 3 项（继续等到暂停中的执行者离开再发守护进程；批准同理；执行者一直不走时两者都是 409 `RUN_BUSY`，状态不变，不记录决策，不发守护进程）。
- 原因（先复现后改）：
  - 任务级重入等待：批准只把运行改回 RUNNING，任务仍是 WAITING_HUMAN，`_execute_milestone` 一进来就再次发起同一个决策。
  - 暂停后继续会丢：接口级复现显示，暂停 0.3 秒后的继续被 `resume_run` 以 409 `RUN_BUSY` 拒绝，因为前一个执行者的租约还在。`20261128-p2-m3-dock-migration` 里写的"请求被接受，但运行仍停在 PAUSED"不准确，实际是被拒绝。
  - 刚进入等待就批准会失败：`_request_human_decision` 先把运行写成 WAITING_HUMAN 再发通知，执行者回到 `_execute_run_claimed` 时按当时的运行状态判断；这期间批准把状态改成了 RUNNING，旧执行者就把它记成"Milestone failed"，新守护进程也因租约还在而接不上。这一条是读代码得出的，修复前没有在演示环境里复现出来（见验证）。
  - 已暂停的运行停止不了：暂停会取消在途任务，但任务状态留在 RUNNING；停止请求发现没有执行者却有在途任务，按"无法确认写入已停止"处理，`run_stop_settled` 永远为假。
- 决策：
  - 批准的语义定为"重做该任务并重新评审"，与里程碑级批准后重新过门禁和评审一致。没有做成"原样接受并合并"：合并冲突引起的等待无法原样接受，而且那等于绕过评审。人写的备注仍然不会传给执行者，这一点没有改。
  - 时序窗口在 HTTP 接口里等，而不是改引擎让新旧执行者交接：等待只有一处，旧执行者完全退出后再记录决策和发守护进程，两条路径（继续、批准）用同一个办法。上限 10 秒，超时沿用现有的 `RUN_BUSY`，不伪造状态。
  - 暂停时把任务改回待执行只在租约持有者释放时做：它在释放前已取消并等完自己的子任务，所以"没有在途写入"是它自己能担保的。有停止请求时不改，那条路径仍由 `complete_run_stop` 把在途任务记为"Stopped for replan"。
  - 没有改的入口：`baton resolve --resume`、MCP 的 `baton_resolve` 和 `baton_control` 有同样的窗口，这次只修了 Studio 使用的 HTTP 接口，留给用户决定。
- 验证：
  - 已验证：新增 6 项测试在修复前失败（4 项断言失败、2 项因缺少新方法报错），修复后通过。Python 全量 `python -m unittest discover -s tests`：1060 项通过，跳过 6 项（修复前 1054 项）。
  - 已验证（替身 CLI，隔离的演示仓库 `eng1`，接口级，没有开浏览器，没有调用真实模型）：
    - 暂停 0.5 秒后继续：修复前 409、运行停在 PAUSED；修复后 200，任务回到待执行后重跑，运行到 READY_FOR_FINAL_GATE。
    - 里程碑级决策出现 0.3 秒后批准（当时租约还在）：200，重新过门禁和评审，到 READY_FOR_FINAL_GATE。
    - 任务级决策出现 0.2 秒后批准：200，任务 M1T1 回到待执行、重做并通过逐任务评审，到 READY_FOR_FINAL_GATE，没有再次进入等待。
    - 暂停 8 秒后停止并重新规划：修复前 `STOP_PENDING`（任务仍是 RUNNING）；修复后 200，运行为 SUPERSEDED。
  - 未验证：没有在浏览器里点这几个按钮；前端代码没有改，前端测试、类型检查和构建没有重跑。两个批准场景修复前在演示环境里没有复现出来（当时演示运行一直被下面的环境问题打断）。规划阶段暂停后立刻继续：规划调用不会被取消，可能超过 10 秒，仍会得到 `RUN_BUSY`。修复前就已暂停、任务仍标着运行中的旧运行不会自动恢复，要先继续再暂停一次才能停止。
- 实测环境记录：本机上产品默认以 `DETACHED_PROCESS` 启动的守护进程，其 git 子进程这次连续 5 次以退出码 3221225786 结束，演示运行一开始就失败。测试工具里另加了一个用 `CREATE_NO_WINDOW` 启动守护进程的服务端脚本（仓库外的 `serve_isolated_nowin.py`、`serve_nowin.ps1`），之后 4 个场景没有再被打断。产品代码没有为此改动；用户自己用 `vibebaton ui` 时是否也会遇到，没有验证。
- 提交：代码与测试 `b56fbe2`。回退：`git revert b56fbe2`，或直接弃用分支 `fix/engine-decision-pause-stop`；`main`、`dev` 和远端都没有动。

## 20261128-engine-fix-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户看过 `20261128-engine-decision-pause-stop` 的汇报后答复"合并并推送"。这是对这一次合并和推送的单独同意，不延伸到之后的工作。
- 改动：没有新的代码改动。本条只记录交付动作，并更正上一条索引行里"未合并未推送"的状态（旧行按规范不改写）。
- 交付：回退标签 `pre-engine-fix-20261128` 指向 `6bba2ec`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。
- 验证：合并前 Python 全量 1060 项通过、跳过 6 项（在 `b56fbe2` 上跑的，之后只有 LOG 改动）。合并后在 `main` 上重跑改动涉及的两个测试文件。前端代码没有改，只重新构建。浏览器里没有点过这几个按钮，这一点与上一条相同。
- 回退：`git revert b56fbe2`；或把 `main` 退回标签 `pre-engine-fix-20261128`（已推送，需要用户决定是否改写远端历史）。

## 20261128-cli-mcp-executor-exit-wait

- 时间：2026-11-28（本机时间）。目标及授权：`20261128-engine-decision-pause-stop` 只修了 Studio 用的 HTTP 接口，留下 CLI 和 MCP 入口的同一个时序窗口。用户要求"把 CLI 和 MCP 入口的同类窗口也修掉"，修完后同意"提交并写 LOG"。合并到 `main` 和推送没有授权，本条只在分支上提交。本会话（Fable 5.2）直接施工，没有用子代理。分支 `fix/cli-mcp-executor-exit-wait`，基线 `aac2406`。
- 改动：
  - `src/vibebaton/mcp_server.py`：新增 `_EXECUTOR_EXIT_WAIT_SEC`（10 秒）和 `_await_executor_exit(store, run_id)`：每 0.1 秒看一次执行者租约，租约没了就返回；到时间还在，或运行有停止请求，就抛 `ActiveRunError`。`baton_resolve` 在决定为批准且运行是 WAITING_HUMAN 时先调用它；`baton_control` 的 resume 在运行是 PAUSED 时先调用它。
  - `src/vibebaton/cli.py`：`baton resolve` 在决定为批准且运行是 WAITING_HUMAN 时先调用同一个函数（带不带 `--resume` 都等）；为此导入 `RunStatus`。
  - 测试：新增 `tests/test_cli_mcp_executor_wait.py` 4 项（MCP 继续、MCP 批准、CLI 批准各自等到租约释放后才发守护进程；执行者一直不走时三者都抛 `ActiveRunError`，状态不变，不发守护进程）。
- 原因：与上一条相同。前一个执行者还没释放租约时，批准会让它把运行读成"Milestone failed"，新守护进程也接不上；MCP 的 resume 直接把状态写成 RUNNING 再发守护进程，同样接不上。
- 决策：
  - 沿用 HTTP 接口的办法（在入口处等，上限 10 秒，超时拒绝），没有改引擎。
  - 等待函数放在 `mcp_server.py`，CLI 复用（CLI 本来就从这里导入 `_spawn_detached_daemon`）。`web_server.py` 里那份 4 行的轮询没有合并过来：它的超时判断留在调用处，合并要动上一条刚交付的代码和测试，这次不做。两处重复是已知的。
  - CLI 不带 `--resume` 的批准也等：旧执行者把已批准的运行读成失败，与之后是否发守护进程无关。
  - 行为变化：MCP 的 resume 以前无条件写 RUNNING 并发守护进程；现在运行是 PAUSED 且执行者 10 秒内不走时返回错误，不改状态。MCP 的 resume 仍然用 `update_run_status` 而不是 `resume_run`，这一点没有动。
  - CLI 被拒绝时是 Python 回溯，与 `baton resolve` 现有的其他错误形式一致，没有另加提示。
- 验证：
  - 已验证：新增 4 项测试修复前失败（3 项断言失败：发守护进程时租约还在；1 项因缺少常量报错），修复后通过。Python 全量 `python -m unittest discover -s tests`：1064 项通过，跳过 6 项（修复前 1060 项）。
  - 未验证：没有用替身 CLI 在演示仓库里实跑 `baton resolve` 和 MCP 这两个入口；只有单元级测试（租约用定时器释放来模拟执行者退出）。前端没有改，没有重跑前端测试和构建。
- 提交：代码与测试 `cd42cc3`。回退：`git revert cd42cc3`，或直接弃用分支 `fix/cli-mcp-executor-exit-wait`；`main`、`dev` 和远端都没有动。

## 20261128-cli-mcp-fix-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户看过 `20261128-cli-mcp-executor-exit-wait` 的汇报后答复"合并并推送"。这是对这一次合并和推送的单独同意，不延伸到之后的工作。
- 改动：没有新的代码改动。本条只记录交付动作，并更正上一条索引行里"未合并未推送"的状态（旧行按规范不改写）。
- 交付：回退标签 `pre-cli-mcp-fix-20261128` 指向 `aac2406`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。
- 验证：合并前 Python 全量 1064 项通过、跳过 6 项（在与 `cd42cc3` 相同的代码上跑的，之后只有 LOG 改动）。合并后在 `main` 上重跑新测试文件和 `tests/test_graph_cli_mcp.py`。前端代码没有改，只重新构建。没有用替身 CLI 实跑这两个入口，这一点与上一条相同。
- 回退：`git revert cd42cc3`；或把 `main` 退回标签 `pre-cli-mcp-fix-20261128`（已推送，需要用户决定是否改写远端历史）。

## 20261128-lean-team-and-blueprint-width

- 时间：2026-11-28（本机时间）。目标及授权：用户发来蓝图页截图并指出两点：小项目推荐了精简流程，但"调整团队"仍按完整流程列出全部角色；蓝图有效区域太窄，集中在中间，两边留白太多。改完后用户同意"提交并写 LOG"。合并到 `main` 和推送没有授权，本条只在分支上提交。本会话（Fable 5.2）直接施工，没有用子代理。分支 `fix/lean-team-and-blueprint-width`，基线 `072d6dd`。
- 改动：
  - `web/src/components/guided/GuidedLaunchBar.tsx`：新增 `shownLineup(lineup, lean)`，精简流程时只保留 `milestone_reviewer` 和 `critical_executor` 两个角色用于显示；团队里一个都对不上（自定义角色名）时原样显示。发车卡新增属性 `leanTeam`，为真时推荐表和"调整团队"用过滤后的团队，并多显示一句说明。`launchConfirmation` 在该请求的流程为精简时同样过滤。
  - `web/src/components/guided/GuidedBrainstormStep.tsx`：把"本次运行是精简流程"传给发车卡。
  - `web/src/i18n/messages.ts`：中英文各加一句 `leanNote`。
  - `web/src/components/guided/GuidedWorkbench.css`、`GuidedWorkbench.tsx`：新增 `guided-workbench__panel--wide`（最大宽度 90rem），只用在蓝图面板上。
  - 测试：`GuidedLaunchBar.test.ts` 新增 3 项（精简时卡片和编辑器只列两个角色并有说明；完整流程列出全部；确认框在精简时列两个角色、关掉精简后列全部、自定义角色名的团队原样显示）。
- 原因：精简运行由 `engine._lean_flow_plan` 生成计划，只调用 `critical_executor`（施工、修复）和 `milestone_reviewer`（里程碑审查），不调用规划、逐任务审校和批量执行。界面原来不看流程，一律列出团队里的全部角色，于是出现用户可以调整、但本次运行根本不会用到的角色。蓝图面板原来与其他阶段共用 56rem 的最大宽度，而蓝图是对话加文档两栏，宽屏上两边空着。
- 决策：
  - 只在显示时过滤，发给后端的团队仍是完整的：用户关掉精简流程后要用到其余角色；保存的团队方案也应该是完整的。
  - 两个角色名写在前端常量里，注释指向 `engine._lean_flow_plan`。后端没有提供"本流程用到哪些角色"的接口，为两个名字加接口不值得；引擎改了精简流程的角色时这里要跟着改。
  - L0（头脑风暴与终审）在精简时也不显示：施工期间不调用它。蓝图对话用哪个模型由对话区自己的切换器决定，不在这张表里。
  - 宽度只放宽蓝图一页，验收页和设置向导不动。90rem 是施工时定的值，用户还没有确认是否合适。
- 验证：
  - 已验证：新增 3 项测试修复前 2 项失败、修复后通过；前端全量 `npx vitest run` 1042 项通过；`npx tsc --noEmit` 通过；`npm run build` 通过。
  - 已验证（无头 Chrome，隔离的演示仓库 `ui1`，替身 CLI，窗口 2000×1088，英文界面，没有发车）：粘贴小 RFC 后，精简开关打开时推荐表两行、编辑器两个角色并显示说明；关掉后编辑器六个角色、说明消失；再打开并点开始，确认框列两个角色。蓝图面板宽 1440 像素（内容区 1760 像素）。截图在仓库外 `D:\Projects\VibeBaton-evidence\lean-team\`。
  - 未验证：没有在中文界面下截图；没有在用户自己的自定义团队上实测；窄窗口下的两栏布局没有重新截图（断点规则没有改）。Python 代码没有改，没有重跑 Python 测试。
- 实测记录：新建的演示仓库只有 README 时被判为"从空目录开始"，规模是中型，不出现精简流程；加一个源文件并提交后才是小型。这是现有规则，不是本次改动。
- 提交：代码与测试 `caf6cad`。回退：`git revert caf6cad`，或直接弃用分支 `fix/lean-team-and-blueprint-width`；`main`、`dev` 和远端都没有动。

## 20261128-setup-panel-width-on-blueprint

- 时间：2026-11-28（本机时间）。目标及授权：用户发来截图指出，在蓝图页点左上角"已就绪"胶囊后，上方弹出的"工作区与工具"面板与下方蓝图宽度不一致。改完后用户同意"提交并写 LOG"。合并到 `main` 和推送没有授权。本会话（Fable 5.2）直接施工。分支 `fix/lean-team-and-blueprint-width`，接在 `0c271d6` 之后。
- 改动：`web/src/components/guided/GuidedWorkbench.tsx`：设置面板在当前显示的阶段是蓝图时加上 `guided-workbench__panel--wide`。没有改样式文件。
- 原因：这是 `20261128-lean-team-and-blueprint-width` 带出来的。那一条只把蓝图面板放宽到 90rem，设置面板仍是 56rem，两者上下叠在一起时宽度不一致。
- 决策：只在蓝图页放宽设置面板。它作为独立的设置步骤显示，或在施工、验收阶段被点开时，仍是 56rem；那些场景这次没有看，不顺手改。
- 验证：
  - 已验证：前端全量 `npx vitest run` 1042 项通过；`npx tsc --noEmit` 通过；`npm run build` 通过。
  - 已验证（无头 Chrome，隔离的演示仓库 `ui1`，窗口 2000×1088，英文界面）：在蓝图页点开就绪胶囊，设置面板和蓝图面板都是左边缘 395、宽 1440 像素。截图在仓库外 `D:\Projects\VibeBaton-evidence\lean-team\04-setup-open-on-blueprint.png`。
  - 未验证：没有为这处宽度加自动化测试；没有在中文界面下截图；施工和验收阶段点开胶囊时的样子没有看。
- 提交：代码 `6584e40`。回退：`git revert 6584e40`；`main`、`dev` 和远端都没有动。

## 20261128-panel-specialists-and-document-height

- 时间：2026-11-28（本机时间）。目标及授权：用户指出蓝图页两个小问题：勾选"专家小组"后看不到有哪些 AI 专家；点"查看技术文档"后，弹出的文档应该与左侧窗口的最底部对齐。改完后用户同意"提交并写 LOG"。合并到 `main` 和推送没有授权。本会话（Fable 5.2）直接施工。分支 `fix/lean-team-and-blueprint-width`，接在 `6b9b63d` 之后。
- 改动：
  - `src/vibebaton/workflow_recommend.py`：`ReadinessSnapshot` 新增 `panel_members`（每位专家的 `id`、`perspective`、`provider`、`model`，取自 `[panel]` 成员，没有配置时取 `build_default_panel_settings` 推导的那一组）；`DetailedWorkflowRecommendation` 新增 `panelists`，原样带出。
  - `web/src/api/client.ts`：新增类型 `PanelSpecialist`，推荐结果加可选字段 `panelists`。
  - `web/src/components/guided/GuidedLaunchBar.tsx`：新增 `panelistRows`；专家小组开关勾选且有专家时，在说明下面列出每位专家的视角、工具、型号和思考强度。
  - `web/src/i18n/messages.ts`：中英文各加 `panelMembers` 和 `panelPerspectives`（自带三个视角的译名，按视角的英文原文查）。
  - `web/src/components/guided/GuidedBrainstormStep.tsx`、`GuidedBrainstormStep.css`：技术文档打开时右栏卡片加 `guided-brainstorm__card--fill`，卡片拉伸到与左栏等高，文档框占满剩余高度（最小 20rem，不再限制最大高度）。
  - 测试：`tests/test_workflow_recommend.py` 新增 1 项；`GuidedLaunchBar.test.ts` 新增 3 项。
- 原因：专家小组的成员只存在于后端配置里，推荐结果以前只带"哪些专家没就绪"，界面没有数据可列。技术文档框原来固定最高 20rem，右栏按内容高度排在顶部，左栏较长时文档下面空着一大块。
- 决策：
  - 专家名单走推荐结果，不另开接口：发车卡已经拿着这份结果，而且就绪快照里本来就在算专家的工具。新字段是追加的，旧会话里没有它时界面不显示这一段。
  - 只在勾选后显示，只在开关下面显示。发车确认框没有加，负责汇总的模型没有列；用户没有要求。
  - 视角译名按英文原文查而不是按成员编号查：示例配置里的编号是 `ux_copy` 这一类，和 `panel.py` 里默认的 `ux` 不一样，按编号查会对不上（施工中先按编号写，实测发现后改掉）。自定义视角原样显示。
  - 型号显示沿用 `teamRows` 的规则，配置里写别名的型号（如 `opus`）会原样显示，没有另做别名解析。
  - 对齐用纯样式实现，不量高度、不写脚本：右栏内容本身比左栏长时不缩短。只在技术文档打开时拉伸，收起后右栏恢复按内容高度。粘贴 RFC 时的预览框没有动。
- 验证：
  - 已验证：前端全量 `npx vitest run` 1045 项通过（改动前 1042 项）；`npx tsc --noEmit` 通过；`npm run build` 通过。后端跑了 `tests.test_workflow_recommend`、`tests.test_workflow_recommend_tiers`、`tests.test_guided_api`、`tests.test_guided_lineage_api`，139 项通过。
  - 已验证（无头 Chrome，隔离的演示仓库 `ui1`，替身 CLI，窗口 2000×1088，英文界面，对话路径，没有发车）：勾选专家小组后列出三位专家（UX & Copy、Visual & Structure、Source & Safety 及各自的工具、型号、强度），取消后消失；打开技术文档后右栏底边与左栏底边同为 1351 像素，收起后右栏回到 879 像素。截图在仓库外 `D:\Projects\VibeBaton-evidence\lean-team\`。
  - 未验证：Python 全量没有重跑；中文界面没有截图；窄窗口单栏布局下打开技术文档的样子没有看；新增的后端测试是和实现一起写的，没有先单独跑出失败。
- 提交：代码与测试 `547230f`。回退：`git revert 547230f`；`main`、`dev` 和远端都没有动。

## 20261128-blueprint-ui-fixes-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户看过 `20261128-panel-specialists-and-document-height` 的汇报后答复"合并并推送"。这是对这一次合并和推送的单独同意，不延伸到之后的工作。
- 改动：没有新的代码改动。本条只记录交付动作，并更正 `20261128-lean-team-and-blueprint-width`、`20261128-setup-panel-width-on-blueprint`、`20261128-panel-specialists-and-document-height` 三条索引行里"未合并未推送"的状态（旧行按规范不改写）。
- 交付：分支 `fix/lean-team-and-blueprint-width` 的三组蓝图页改动（代码提交 `caf6cad`、`6584e40`、`547230f`）。回退标签 `pre-blueprint-ui-fixes-20261128` 指向 `072d6dd`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。
- 验证：合并前在分支上跑 Python 全量 `python -m unittest discover -s tests`，1065 项通过、跳过 6 项（代码与 `547230f` 相同）。前端全量 1045 项、类型检查和构建在 `547230f` 的代码上通过。合并后在 `main` 上重跑前端全量并重新构建。三组改动各自的浏览器实测见各条；中文界面和窄窗口单栏布局都没有截图，这一点没有变。
- 回退：逐个 `git revert 547230f 6584e40 caf6cad`；或把 `main` 退回标签 `pre-blueprint-ui-fixes-20261128`（已推送，需要用户决定是否改写远端历史）。

## 20261128-panelists-for-saved-blueprints

- 时间：2026-11-28（本机时间）。目标及授权：`20261128-panel-specialists-and-document-height` 交付后，用户反馈"专家小组还是没有显示哪些 AI 专家"。改完后用户同意"提交并写 LOG"。合并到 `main` 和推送没有授权。本会话（Fable 5.2）直接施工。分支 `fix/panelists-for-saved-blueprints`，基线 `c412f11`。
- 改动：
  - `web/src/components/guided/GuidedBrainstormStep.tsx`：新增 `isStaleRecommendation`（小项目没有流程字段，或没有 `panelists` 字段）和 `refreshedRecommendation`。对话路径下保存的推荐结果是旧的就向 `/api/guided/recommend` 再要一次：缺流程的照旧整份替换；只缺专家名单的保留原结果，只补 `panelists`（后端没给时补空列表，保证只问一次）。
  - 测试：`GuidedLaunchBar.test.ts` 新增 3 项。`GuidedBrainstormStep.test.ts` 里一个已有测试的推荐结果样例补了 `panelists: []`。
- 原因：上一条只在新生成的蓝图上验证。蓝图一旦生成，推荐结果随对话快照存在会话文件里，页面重开时直接用保存的那份；改动之前保存的那份没有 `panelists`，所以勾选后什么也不显示。另一个会造成同样现象的情况是服务端没有重启，仍在用旧的 Python 代码，这种情况界面无法补救。
- 决策：
  - 只补专家名单，不整份替换：重新请求时后端按 RFC 文本估算规模，可能与当初模型判断的规模不同，整份替换会让用户已经看到的推荐悄悄变掉。缺流程字段的小项目沿用原来的整份替换，那是既有行为。
  - 沿用已有的"保存的推荐缺字段就再问一次"的机制，没有新开接口，也没有改会话文件格式。
  - 修改轮次（基于上一次运行重新规划）不补取：那条路径原来就不重新请求推荐，这次不扩大范围。
  - 已有测试的样例补字段而不是放宽断言：现在的后端总会返回 `panelists`，样例缺这个字段等于模拟旧会话，会触发补取并调用测试替身里没有的方法。断言没有改。
- 验证：
  - 已验证：新增 3 项测试通过；前端全量 `npx vitest run` 1048 项通过；`npx tsc --noEmit` 通过；`npm run build` 通过。
  - 已验证（无头 Chrome，隔离的演示仓库 `ui1`，窗口 2000×1088，英文界面）：把已保存对话快照里推荐结果的 `panelists` 删掉来模拟旧蓝图，重启服务端并重开页面，勾选专家小组后三位专家正常列出，推荐标题仍是原来的小项目结论。截图在仓库外 `D:\Projects\VibeBaton-evidence\lean-team\07-old-blueprint-lists-specialists.png`。
  - 未验证：没有在用户自己的那份蓝图上试；中文界面没有截图；Python 代码没有改，没有重跑 Python 测试。施工记录：第一次模拟时删字段的脚本没有进到对话快照（它是一段字符串形式的 JSON），那次结果不算数，第二次才真正删掉后验证。
- 提交：代码与测试 `56dcc09`。回退：`git revert 56dcc09`；`main`、`dev` 和远端都没有动。

## 20261128-panel-auto-team

- 时间：2026-11-28（本机时间）。目标及授权：用户提出专家小组应按用户现有的供应方组队，并给出三轮建议（没有中等强度时选 high；每天抓一次权威排行，按三个角度的排名选；之后开放自定义，单个模型时禁用）。经过方案确认和数据源调查，用户答复"并入第一步"，即自动组队与排行抓取一起做；做完后同意"提交并写 LOG"。合并到 `main` 和推送没有授权。自定义专家小组是约定的第二步，本条不含。本会话（Fable 5.2）直接施工，没有用子代理。分支 `feat/panel-auto-team`，开在 `fix/panelists-for-saved-blueprints`（`52282cb`，尚未合并）之上。
- 改动：
  - 新增 `src/vibebaton/panel_ranking.py`：从 Arena 官方榜单数据集（Hugging Face `lmarena-ai/leaderboard-dataset`，CC BY 4.0）经公开的 datasets-server 接口抓三个分榜，缓存到型号目录缓存旁边的 `panel_ranking_cache.json`；满 24 小时才重抓，失败时保留旧数据并记下原因；`VIBEBATON_DISABLE_MODEL_SYNC=1` 时不启动。名称匹配去掉括号里的强度说明、日期后缀和标点。请求只带数据集、分榜、类别和分页参数。
  - `src/vibebaton/panel.py`：新增 `SHIPPED_DEFAULT_MEMBERS`、`panel_is_customized`、`panel_effort`、`build_auto_panel_settings`、`resolve_panel`、`panel_plan`、`panel_settings_from_plan`。
  - `src/vibebaton/workflow_recommend.py`：就绪快照改用 `resolve_panel`，新增 `panel_error`、`panel_plan`；推荐结果新增 `panel_blocked`、`panel_ranking_as_of`；发车预检在无法组队时只返回 `panel_needs_two_models`。
  - `src/vibebaton/web_server.py`：建快照时读排行缓存；专家小组发车把名单写进 `guided_launch_selection` 事件的 `panel` 字段（修改轮次同样）；服务启动时一并启动排行同步。
  - `src/vibebaton/engine.py`：专家阶段优先用发车事件里记录的名单，没有或格式不对时照旧读配置。
  - 前端：`client.ts` 加两个字段；`GuidedBrainstormStep.tsx` 把 `panel_needs_two_models` 计入不可用原因并在任何规模下生效，旧蓝图补取时一并取这两个字段，补取到不可用时关掉开关；`GuidedLaunchBar.tsx` 在专家列表下显示来源和日期；`messages.ts` 中英文各加两条文案。
  - `baton.example.toml`：只加注释，说明三位出厂专家保持原样时 Studio 不使用它们。
  - 测试：新增 `tests/test_panel_ranking.py`（7 项）、`tests/test_panel_auto_team.py`（15 项）；`tests/test_panel_engine.py` 新增 2 项并给一项加断言；`tests/test_guided_session_api.py` 新增 1 项；前端新增 2 项。
- 规则（现行）：
  - 配置里的专家与出厂三位完全相同或为空时，视为用户没有手写，由 Studio 组队；否则照配置。
  - 候选是已就绪供应方在型号目录里状态为现行的型号。每个角度按它对应的分榜排序，取家族还没被用过的最好的一个；家族用完后取还没被选过的最好型号；只有两个型号时重复较好的那个。榜上没有的型号排在有排名的之后，按目录顺序。
  - 角度与分榜：UX & Copy 对应文字榜 `creative_writing`；Visual & Structure 对应网页开发榜 `overall`；Source & Safety 对应文字榜 `coding`。这是施工时定的，不是 Arena 给的对应关系。自定义的角度没有分榜，按目录顺序。
  - 思考强度：有 medium 用 medium，否则取其上最近的一档，再否则取其下最近的一档。
  - 汇总模型：配置的那个就绪就保留，否则取就绪供应方里最低价档的型号。
  - 可选的不同型号不足两个时不能组队，开关禁用。
- 决策：
  - 排行抓取并入而不是只留接口：调查发现 Arena 的数据集免登录、近几天更新、许可允许使用，按名称匹配项目现行 14 个型号在这三个分榜上全部命中，原先担心的名称对不上和数据源不确定都不成立。放弃的来源：Artificial Analysis（要每个用户注册密钥，免费档限内部使用）、OpenRouter 排行（要密钥，排的是用量）、LiveBench（查到的最近更新是 2025 年 4 月，许可不明）。事实性子榜实测持续返回 503，所以来源与安全用了文字榜的编程类。
  - 按家族而不是按供应方算多样性：Antigravity CLI 同时提供 Gemini 和 Claude 的型号，按供应方算会让同一个模型出现两次。禁用条件按用户的说法定为"不同型号不足两个"。
  - 与方案不一致、已向用户说明：命令行 `--mode panel` 没有改，仍按配置。原方案是现场推导，但那要在引擎里探测本机工具，会让现有的引擎测试依赖机器环境。
  - 示例配置保留三位专家、只加注释：这样已有项目和 `init` 都不用动，靠"与出厂默认相同"的判断生效。代价是配置里写着三位却不被 Studio 使用，注释说明了这一点；新增一项测试保证常量与示例配置一致。
  - 名单在发车时记录、引擎照记录运行：否则卡片上显示的和运行时用的可能不同。事件内容是 JSON，没有改 SQLite 结构。
  - 与《Studio 总体方案书》标准 3 的出入：该标准要求汇总模型或专家未就绪时不推荐专家小组、强行启动被拦住。现在这只对手写的专家配置成立，出厂配置会换成就绪的模型后正常发车。方案书没有改，等用户决定。
  - 改了三处已有测试的预期，原因都是行为按方案变了：`test_effective_default_panel_and_unready_primary_member_are_checked` 前半段（没有配置专家时名单只含就绪的供应方，大项目因此会推荐专家小组）；`test_panel_missing_synthesizer_credentials_creates_nothing`（原场景改为针对手写配置，断言不变，另加一项测试覆盖出厂配置的新行为）；前端一处推荐结果样例补了新字段，`i18n.test.ts` 的原因码清单加了新码。
- 验证：
  - 已验证：前端 `npx vitest run` 1050 项通过，`npx tsc --noEmit` 和 `npm run build` 通过。Python 全量 `python -m unittest discover -s tests` 1090 项，1 项报错、跳过 6 项；报错的是已记录的偶发超时项 `test_multi_turn_chat_accepts_history`，单独重跑其所在文件 90 项通过。
  - 已验证（真实接口）：手动调用 `sync_panel_ranking` 抓取一次，32 秒，三个分榜各 369、140、366 个型号，项目现行 14 个型号全部有排名。
  - 已验证（无头 Chrome，隔离的演示仓库 `ui1`，替身 CLI，用上一步抓到的真实排行，英文界面）：勾选专家小组后卡片列出 Antigravity CLI 的 Gemini 4 Carbon（Medium）、Claude Code 的 Claude Fable 5.2（Medium）、DSH 的 DeepSeek V4.1 Flash（High），下方显示排行日期 2026-11-23。发车后运行到待终审；发车事件里记录的三位专家和汇总模型，与三条 `panel_member_completed` 和 `panel_synthesized` 事件里的供应方、型号逐项一致，三位全部成功。截图在仓库外 `D:\Projects\VibeBaton-evidence\panel-auto\`。
  - 未验证：只有一个型号时开关禁用的样子没有在浏览器里看到（演示环境凑不出，只有单元测试和快照层测试）；每日同步线程没有实跑；中文界面没有截图；匿名访问接口的频率上限没有查到具体数字；用户自己的环境没有试。
- 已知局限：这次结果里 GPT 没有入选，因为文字榜编程类里 GPT-6.2 Sol 排第 109、DeepSeek V4.1 Flash 排第 23，角度与分榜的对应一变结果就会变。卡片显示的是蓝图生成或补取时的名单，之后供应方就绪情况变了，发车时会按当时的情况重新组队并记录，可能与卡片不同。预算档位没有接入。README 和教程里关于 `[panel]` 的说明还没有更新，等用户确认后再改。
- 提交：代码与测试 `94e5ac1`。回退：`git revert 94e5ac1`；`main`、`dev` 和远端都没有动。

## 20261128-panel-factuality-board

- 时间：2026-11-28（本机时间）。目标及授权：用户问"来源与安全"这个角度和文字榜有什么关系。核对后确认 `20261128-panel-auto-team` 里把它对应到文字榜编程类的理由不充分，用户选择"改用事实性榜"，改完后同意"提交并写 LOG"。合并到 `main` 和推送没有授权。本会话（Fable 5.2）直接施工。分支 `feat/panel-auto-team`，接在 `cfe2e8d` 之后。
- 改动：
  - `src/vibebaton/panel_ranking.py`：`Source & Safety` 的分榜由 `text`/`coding` 改为 `text_factuality`/`overall`。单次请求遇到网络类错误时最多试 3 次，中间停 4 秒。同步时逐个榜抓取：某个榜失败就保留它原来的数据并记下原因，其余的榜照常保存；只有全部成功才记为"已抓取"，否则下一个小时再试。
  - `tests/test_panel_ranking.py`：样例榜单改用新的分榜；新增 2 项（一次失败后重试成功；一个榜失败时其余保留并在下次补齐）。
- 原因：上一条选编程类有两个理由，都站不住。一是把 "Source" 读成了"源代码"，而这个角度在项目里只有一个标签，没有定义；二是事实性分榜当时连续返回 503，就退而用了能取到的。事后重试发现它是偶发 503，隔几秒就正常。原来的同步是任何一个榜失败就整次作废，用上这个不稳定的榜之后必须改，否则三个榜会一起拿不到。
- 决策：
  - 用总榜 `overall` 而不是事实性榜里的编程子类：这个角度要看的是"说法有没有依据"，不限于代码。
  - 没有任何 Arena 分榜测安全审查能力，所以这个角度的排名只代表事实性这一半。代码注释里写明了。
  - 重试只针对网络类错误，返回内容格式不对时不重试。重试和逐榜容错都放在抓取模块里，调用方不用变。
  - 中文界面上的角度名"来源与安全"没有改：这个角度的本意是"审源码"还是"审说法有没有依据"，已问用户，尚未答复。
- 验证：
  - 已验证：`tests.test_panel_ranking` 9 项、`tests.test_panel_auto_team` 15 项通过；`discover -p "test_panel*.py"` 67 项通过。
  - 已验证（真实接口）：先用抓取函数取事实性总榜，第一次 503、第二次成功，172 个型号，项目现行 14 个型号全部有排名。再完整同步一次，32.5 秒，三个榜各 369、140、172 个型号，没有错误。
  - 已验证（真实排行，按函数直接计算，没有开浏览器）：就绪供应方为 Antigravity、Claude、Codex、DSH 时名单与换榜前相同（Gemini 4 Carbon、Claude Fable 5.2、DeepSeek V4.1 Flash）；第三位里 DeepSeek V4.1 Flash 排第 43，GPT 系列最好的是第 45，差距很小，榜单日常波动就可能换人。另算了 Claude 加 Codex、Codex 加 DSH、只有 Claude 三种组合，结果都是三位不同的型号。
  - 未验证：Python 全量没有重跑（只改了抓取模块和它的测试）；前端没有改，没有重跑；没有在浏览器里再看；每日同步线程仍没有实跑。
- 提交：代码与测试 `12b4817`。回退：`git revert 12b4817`；`main`、`dev` 和远端都没有动。

## 20261128-panel-auto-team-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户看过 `20261128-panel-factuality-board` 的汇报后答复"合并并推送"。这是对这一次合并和推送的单独同意，不延伸到之后的工作。
- 改动：没有新的代码改动。本条只记录交付动作，并更正 `20261128-panelists-for-saved-blueprints`、`20261128-panel-auto-team`、`20261128-panel-factuality-board` 三条索引行里"未合并未推送"的状态（旧行按规范不改写）。
- 交付：分支 `feat/panel-auto-team`（含它所基于的 `fix/panelists-for-saved-blueprints`）的三组改动，代码提交 `56dcc09`、`94e5ac1`、`12b4817`。回退标签 `pre-panel-auto-team-20261128` 指向 `c412f11`；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，重建前端并更新 `.bootstrap-runner`，推送 `main`、`dev` 和标签。
- 验证：合并前在分支上（代码与 `12b4817` 相同）跑 Python 全量 `python -m unittest discover -s tests`，1092 项通过、跳过 6 项；前端 `npx vitest run` 1050 项通过，`npx tsc --noEmit` 和 `npm run build` 通过。合并后在 `main` 上重跑前端全量并重新构建。浏览器实测见 `20261128-panel-auto-team`；换成事实性榜之后没有再开浏览器。
- 仍未验证：只有一个型号时开关禁用的样子没有在浏览器里看到；中文界面没有截图；每日排行同步线程没有实跑；用户自己的环境没有试。
- 遗留、等用户决定："来源与安全"这个角度的本意和中文名；命令行 `--mode panel` 是否也按新规则组队；《Studio 总体方案书》标准 3 是否跟着改；README 和教程里 `[panel]` 的说明；约定的第二步（自定义专家小组）尚未开始。
- 回退：逐个 `git revert 12b4817 94e5ac1 56dcc09`；或把 `main` 退回标签 `pre-panel-auto-team-20261128`（需要用户决定是否改写远端历史）。


## 20261128-node-cost-and-signoff-summary

- 时间：2026-11-28（本机时间）。目标及授权：用户验收 Phase 1/2 时反馈两处问题——（1）「01_PLAN · 战术规划」的技术细节中模型显示「未知」、且缺少成本显示；（2）最终验收页「最终交付成果」未显示实现了什么功能。用户审批方案后同意顺手修复。
- 改动：
  - `src/vibebaton/evidence.py`：新增 `summarize_output_text`（清洗纯文本或提取 JSON 的 `summary`/`result`/`message`/`text` 并截断）与 `task_deliverable_summaries`（优先取 `task_passed.payload.summary`，无则回退读该任务最新执行模型落盘输出 `out/<artifact_key>.json`，跳过评审角色）；`derive_evidence` 新增可选 `run_dir` 参数并返回 `task_summaries`。
  - `src/vibebaton/engine.py`：`_execute_task` 写入 `task_passed` 事件时在 `payload` 中附加执行模型输出摘要 `summary`（纯增量，不改数据库结构）。
  - `src/vibebaton/web_server.py`：`GET /api/runs/{run_id}/evidence` 传入 `run_dir`，让已跑完的历史运行也能提取执行模型输出摘要。
  - `web/src/components/guided/ContextDrawer.tsx`、`web/src/components/guided/GuidedWorkbench.tsx`、`web/src/i18n/messages.ts`：
    - `RelayNodePanel` 新增「成本」字段，按 `node.role` 从 `snapshot.telemetry.models` 汇总费用（有上报则显示金额与必要覆盖率，未上报则显示「未上报」，人工终审节点显示「无模型调用」）。
    - 当运行走精简流程（`plan_flow_selected.flow === 'lean'`）且 `live-planner` 无调用记录时，模型显示「精简流程已跳过（未调用规划模型）」，成本显示「未调用」。
    - 修复 `signOffDeliverablesFromSnapshot`：过滤掉机械系统日志（`Task ... merged into ...`、`Invoking ...`、`Completed ...`、`N file(s) changed` 等），按 `task_passed.payload.summary` > 任务评审总结 > 单任务里程碑评审总结 > 任务规格说明首段 提取可读摘要。
  - `web/src/api/client.ts`、`web/src/components/guided/EvidenceMatrix.tsx`、`web/src/components/guided/GuidedSignOffPanel.tsx`：`RunEvidenceResponse` 新增可选 `task_summaries`，验收页加载证据后优先用它补充每个任务的「最终交付成果」摘要。
  - 测试：`tests/test_evidence.py` 新增 1 项、`web/src/components/guided/ContextDrawer.test.ts` 新增 1 项、`web/src/components/guided/GuidedSignOffPanel.test.ts` 新增 1 项、`web/src/components/guided/EvidenceMatrix.test.ts` 调整 1 处源码片段匹配。
- 验证：
  - 前端：`npm.cmd --prefix web test`（83 个文件、1052 项通过）、`npm.cmd --prefix web run typecheck`（通过）、`npm.cmd --prefix web run build`（生产构建成功）。
  - Python：受影响的 6 个测试模块（`test_evidence`、`test_evidence_api`、`test_engine_lean_flow`、`test_gate_receipts`、`test_stdlib_only`、`test_guided_lineage_api`）共 57 项全部通过（此前合并执行全量前端+Python 时因超时被中止，受影响模块已单独跑通）。
- 状态：已在分支 `fix/node-cost-and-signoff-summary`（基线 `5ac6808`）上提交，已重新构建 `web/dist`，未合并未推送，待用户验收确认。

## 20261128-panel-auto-team-delivery-correction

- 时间：2026-11-28（本机时间）。目标及授权：`20261128-panel-auto-team-delivery` 是在发现工作区有别的对话留下的未提交改动之前写的，其中几句与实际做法不符。用户先答复"提交后叫你补"，那组改动提交（`8d9b690`）后答复"补 LOG 并更新运行副本"。本条不含推送，推送没有授权。
- 改动：没有代码改动。只追加本条和索引行；索引文件上一行末尾缺换行，补上了换行，内容没有改。
- 更正（以本条为准）：
  - 合并方式：当时 `git checkout main` 因工作区有重叠的未提交改动被拒绝，经用户同意"只移指针并推送"，没有切换分支，用 `git fetch . feat/panel-auto-team:main feat/panel-auto-team:dev` 把两个分支快进到 `5ac6808` 后推送。第一次用提交号的写法失败，那一次只推上去了回退标签；随后改用分支名重做成功。
  - Python 全量：那条记录的"1092 项通过、跳过 6 项"是在主工作区跑的，运行期间工作区文件被别的对话改动，不能算干净验证。推送前在仓库外的干净检出（`5ac6808`）里重跑：1092 项，1090 项通过、跳过 7 项，另 2 项（`test_web_fullstack` 里现场构建前端的两项）因检出里没有 `node_modules` 报错；把主仓库的 `node_modules` 以目录联接接上后单独重跑该文件，5 项通过。多跳过的 1 项没有查是哪一项。
  - 那条记录说"重建前端并更新 `.bootstrap-runner`""合并后在 `main` 上重跑前端全量并重新构建"，推送当时都没有做，原因是会把未提交的外来改动带进去。
- 补做（本条）：在仓库外另开一份 `main`（`5ac6808`）的检出，前端 `npx vitest run` 1050 项通过，`npx tsc --noEmit` 通过，`npm run build -- --configLoader runner` 通过；从这份检出执行 `promote-seed`，目标是主仓库的 `.bootstrap-runner`，更新后其 `src` 与 `main` 的 `src` 逐文件一致。临时检出已删除。
- 没有做：主工作区的 `web/dist` 没有重建。工作区此时在未合并的分支 `fix/node-cost-and-signoff-summary` 上，`web/dist` 保持那条分支留下的样子，没有碰。
- 提交位置：本条提交在 `fix/node-cost-and-signoff-summary` 上（接在 `8d9b690` 之后），而不是 `main` 上，为的是不和那条分支在 `LOG.md` 末尾追加的条目冲突；它会随那条分支一起合并。

## 20261128-node-cost-signoff-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户答复"合并，并开始第二步：自定义专家小组"。这里的"合并"按本地合并处理：用户这次没有说推送，所以没有推送。
- 改动：没有新的代码改动。本条只记录交付动作，并更正 `20261128-node-cost-and-signoff-summary`、`20261128-panel-auto-team-delivery-correction` 两条索引行里"未合并"的状态（旧行按规范不改写）。
- 交付：分支 `fix/node-cost-and-signoff-summary` 的两个提交：`8d9b690`（另一个对话做的节点成本、精简流程规划节点状态和签收摘要，本会话没有参与施工）和 `775d3e9`（专家小组交付记录的更正）。回退标签 `pre-node-cost-signoff-20261128` 指向 `5ac6808`，只在本地；随本条所在提交快进合并到 `main`，`dev` 指到同一提交，在 `main` 上重建前端并更新 `.bootstrap-runner`。
- 验证：合并前在分支上（代码与 `8d9b690` 相同，工作区没有别的未提交代码改动）跑 Python 全量 `python -m unittest discover -s tests`，1093 项通过、跳过 6 项；前端 `npx vitest run` 1052 项通过，`npx tsc --noEmit` 通过。`8d9b690` 的功能本身本会话没有在浏览器里看过，验证情况以它自己的条目为准。
- 未做：没有推送，`origin/main`、`origin/dev` 仍在 `5ac6808`。
- 回退：`git revert 8d9b690`；或把本地 `main`、`dev` 退回标签 `pre-node-cost-signoff-20261128`（尚未推送，不涉及远端历史）。

## 20261128-panel-custom-team

- 时间：2026-11-28（本机时间）。目标及授权：用户答复"合并，并开始第二步：自定义专家小组"，做完后答复"提交并写 LOG"。只在分支 `feat/panel-custom-team` 上提交，没有合并，没有推送。
- 目的：专家小组的三位专家原来只能由系统按就绪工具和排行榜自动选。现在用户可以在启动卡片上为本次运行改每个角度用哪个工具、哪个模型、多大思考强度。
- 改动（代码提交 `4064ee4`）：
  - `src/vibebaton/panel.py`：新增 `customize_panel_plan` 和两个错误码 `panel_custom_unavailable`、`panel_custom_same_model`。在自动方案的基础上替换成员的工具和模型，来源记为 `custom`，不带排行榜日期，备选改为其余两位所选的目标。
  - `src/vibebaton/web_server.py`：启动接口接受 `panelists`（只在专家小组模式下允许，否则 400）；启动前检查里重新校验（工具就绪、工具提供该模型、强度合法、不能全是同一个模型），不通过则 409 且不创建任何运行；"要求修改"产生的新一轮沿用上一轮的自选名单，名单不再可用时退回自动组队。
  - `web/src/components/guided/GuidedLaunchBar.tsx`、`GuidedBrainstormStep.tsx`、`web/src/i18n/messages.ts`：专家名单下新增"调整专家 · 仅本次运行"，每个角度一行三个下拉；全是同一个模型时给出提示并禁用"开始构建"；可一键恢复推荐名单。
  - 测试：新增 `tests/test_panel_custom_team.py`（4 项），`tests/test_guided_session_api.py` 加 2 项，`GuidedLaunchBar.test.ts` 加 6 项。
- 决策原因：
  - 三个角度固定、不能自定义角度名称，不做保存的预设：用户在方案里已定，只做"仅本次运行"。
  - 自选名单只放在页面状态里，发车前刷新页面会回到推荐名单。放弃的做法是写进引导会话文件，那要改会话文件格式，而格式不许动。发车后名单随 `guided_launch_selection` 事件记录，引擎和修订轮都读这份记录。
  - 界面先拦、服务端再校验一遍：界面的判断不能当作唯一防线，直接调接口也必须被拒绝。
  - 允许两位用同一个模型，只拒绝三位全同：与自动组队"至少两个不同模型"的门槛一致。
  - 换工具后强度不合法时按"中等，否则上一档，否则下一档"补，与后端 `panel_effort` 的规则相同。
  - 汇总模型不开放修改：不在这次的需求里。
- 验证（已验证）：
  - Python 全量 `python -m unittest discover -s tests`：1099 项通过，跳过 6 项。
  - 前端 `npx vitest run`：1058 项通过；`npx tsc --noEmit` 和 `npm run build` 通过。
  - 浏览器实测（无头 Chrome、演示仓库 `ui1`、替身 CLI、`serve_isolated.py`、英文界面）：未开专家小组时没有编辑入口；改一位后卡片名单和来源说明随之变化；三位全选 Claude Opus 5.5 时出现提示且"开始构建"禁用；恢复推荐后回到原名单和排行榜说明；最终选 DSH DeepSeek V4.1 Flash（该工具没有中等强度，自动取高）、Claude Fable 5.2 中等、Claude Sonnet 5.5 高后发车，运行记录里的三位专家与三条 `panel_member_completed` 逐项一致，`panel_synthesized` 为 3/3，运行已收尾为 COMPLETED，控制台无报错。截图在仓库外 `D:\Projects\VibeBaton-evidence\panel-custom\`。
- 未验证：中文界面没有截图；只有一个型号时整个开关禁用的样子没有在浏览器里看到；"要求修改"沿用名单只有接口测试，没有在浏览器里走。
- 已知局限：发车前刷新页面会丢掉自选名单；模型下拉包含旧型号（与"调整团队"一致），自动组队只挑现行型号；服务端拒绝自选名单时界面只显示通用的启动前检查失败文案；发车确认清单不列专家名单；修订轮的卡片不显示沿用的自选名单；手写的 `[panel]` 配置同样可以被本次运行的自选名单覆盖；README、TUTORIAL 没有更新。
- 回退：`git revert 4064ee4`。

## 20261128-panel-custom-team-delivery

- 时间：2026-11-28（本机时间）。目标及授权：用户答复"合并到本地"。只做本地合并，没有推送。
- 改动：没有新的代码改动。本条只记录交付动作，并更正 `20261128-panel-custom-team` 索引行里"未合并"的状态（旧行按规范不改写）。
- 交付：分支 `feat/panel-custom-team` 的两个提交 `4064ee4`（自选专家小组的代码和测试）、`f103861`（施工记录），随本条所在提交快进合并到本地 `main`，`dev` 指到同一提交。回退标签 `pre-panel-custom-team-20261128` 指向 `a758a45`，只在本地。
- 运行副本：合并前在该分支的检出上执行 `promote-seed`（工作区的 `src`、`prompts`、`presets` 没有未提交改动），`.bootstrap-runner/src` 与分支的 `src` 逐文件一致。`web/dist` 是施工时用同一份前端代码构建的，之后前端源码没有再改，没有重新构建。
- 验证：沿用 `20261128-panel-custom-team` 的结果（Python 全量 1099 项、前端 1058 项、类型检查、构建、浏览器实测），那之后只追加了 LOG，代码没有变化，合并是快进，所以没有重跑。
- 未做：没有推送，`origin/main`、`origin/dev` 仍在 `5ac6808`，本地比远端多出节点成本与签收摘要、自选专家小组两批提交。
- 回退：`git revert 4064ee4`；或把本地 `main`、`dev` 退回标签 `pre-panel-custom-team-20261128`（尚未推送，不涉及远端历史）。

## 20261128-node-cost-and-custom-team-push

- 时间：2026-11-28（本机时间）。目标及授权：用户答复"推送"，随后答复"补 LOG 并推送"。
- 改动：没有代码改动。本条只记录推送，并更正 `20261128-node-cost-signoff-delivery`、`20261128-panel-custom-team-delivery` 两条里"未推送"的状态（旧条目按规范不改写）。
- 交付：把本地 `main`、`dev` 推送到远端，两者从 `5ac6808` 快进到 `cb75cab`，共 6 个提交：`8d9b690`、`775d3e9`、`a758a45`（节点成本与签收摘要及其记录）和 `4064ee4`、`f103861`、`cb75cab`（自选专家小组及其记录）。回退标签 `pre-node-cost-signoff-20261128`（指向 `5ac6808`）和 `pre-panel-custom-team-20261128`（指向 `a758a45`）一并推送。没有强制推送。本条所在提交随后同样快进推送到 `main` 和 `dev`。
- 验证：推送前 `git fetch` 后确认远端两个分支都是本地的祖先；工作区只有用户自己的未提交内容；待推送差异里没有搜到邮箱或密钥。推送后 `origin/main`、`origin/dev` 与本地一致，`git ls-remote --tags` 能看到两个标签。测试没有重跑，代码与 `20261128-panel-custom-team` 验证时相同。
- 回退：`git revert` 对应提交后再推送；不改写已推送的历史。


## 20261129-p1-p2-accepted-and-docs-sync

- 时间：2026-11-29（本机时间）。目标及授权：记录用户确认 Studio Workbench Phase 1 与 Phase 2 验收通过、拍板 Phase 3 立项前的关键决策，并按用户要求同步更新专家小组中文名与相关文档。
- 用户已拍板的决策与假设核实：
  - **证据矩阵绑定关系**：采用「模型提议 + 人确认」，在 Phase 3 立项前单走一份小 SPEC（涉及 `schemas.py` / `PlanDAG` 验收项 ID 与绑定字段）。
  - **假设 3（谱系时间机器）**：核实成立——`POST /api/runs/{id}/rollback` 的三种模式（`undo` / `revert_revision` / `abandon_all`）可由「是否已合并 + 目标节点」唯一确定；边界是超过 2 轮修订时不支持跳级退到中间轮次，仅允许退到直接上一轮或最初基准。
  - **假设 4（修订对比）**：核实不成立——`web_server.py` 目前无按 `run_id` 读取 RFC 快照的路由，Phase 3 需新增只读路由 `GET /api/runs/{id}/rfc`。
  - **专家小组 `Source & Safety` 本意**：审事实依据与代码严谨性，中文显示名更新为「事实与严谨性」。
  - **命令行 `--mode panel` 自动组队**：用户拍板设为开关（默认打开），关闭后优先手配 `baton.toml`（留待后续实现）。
- 改动：
  - `web/src/i18n/messages.ts`：`panelPerspectives['Source & Safety']` 中文改为 `'事实与严谨性'`。
  - `README.md`、`README.zh-CN.md`、`docs/TUTORIAL.md`：按现状更新专家小组自动组队、按次自选及「事实与严谨性」角度说明。
  - `docs/STUDIO_MASTER_PLAN.md`：更新标准 3、12.3 节假设 3/4 核实结论与 13 节第 1 项拍板状态。
  - `LOG-INDEX.md`：将 Phase 1 与 Phase 2 条目标记为「用户已验收（2026-11-29）」。
- 验证：前端 `vitest`（83 个文件、1058 项通过）、`tsc --noEmit`（通过）、`npm run build`（成功）；Python `tests.test_desktop_app`（14 项通过）。已在分支 `docs/p1-p2-accepted-and-docs-sync` 上提交，未合并未推送。


## 20261129-p1-p2-accepted-delivery

- 时间：2026-11-29（本机时间）。目标及授权：用户定稿 `docs/SPEC_EVIDENCE_BINDING_AND_CLI_PANEL.md`（补充「每次手配后提醒保存配置」）并授权合并推送当前分支 `docs/p1-p2-accepted-and-docs-sync`。
- 改动：
  - 新增 `docs/SPEC_EVIDENCE_BINDING_AND_CLI_PANEL.md`（定稿：证据矩阵「模型提议 + 人确认」且发车确认区默认展开；专家小组自动组队开关默认开、本次手配优先、关闭后下次沿用上次手配、手配后提醒保存并支持一键恢复）。
- 交付：回退标签 `pre-p1-p2-accepted-20261129` 指向合并前的 `main`（`845a1c3`）；将 `docs/p1-p2-accepted-and-docs-sync` 快进合并到 `main`，同步 `dev`，推送 `main`、`dev` 与回退标签。
- 验证：上一条 `6af3895` 已验证前端 `vitest`（83 文件、1058 项）、`tsc --noEmit`、`npm run build` 和 Python `tests.test_desktop_app`（14 项）全部通过；本条只新增 Markdown 规范与日志，无代码改动。


## 20261129-panel-auto-team-switch

- 时间：2026-11-29（本机时间）。目标及授权：按已定稿的 `docs/SPEC_EVIDENCE_BINDING_AND_CLI_PANEL.md` 第二部分，实现专家小组自动组队开关（Studio 与 CLI 统一语义）、手配后提醒保存配置、以及保存/一键恢复专家配置。分支 `feat/panel-auto-team-switch`（基于 `2d13c13`）。
- 改动：
  - `src/vibebaton/config.py`：`PanelSettings` 新增 `auto_team: bool = True`（默认开启），`_parse_panel` 解析该项。
  - `src/vibebaton/panel.py`：新增 `resolve_cli_panel_settings`，支持 `auto_team` 配置与命令行单次覆盖（`--auto-panel` / `--no-auto-panel`）；关闭时优先用 `[panel]` 手配成员，开启时按就绪供应方与 Arena 榜单缓存自动组队。
  - `src/vibebaton/cli.py`、`src/vibebaton/engine.py`：`baton run --mode panel` 新增互斥参数 `--auto-panel` / `--no-auto-panel`，启动前解析并打印专家名单、写入 `panel_team_selected` 事件；`_ensure_panel_spec` 优先按记录执行（兼容前台与 `--detach` 守护进程）。
  - `prompts/panel_specialist.md`：第 3 条补充说明 `Source & Safety` 视角同时核查事实依据与代码/技术严谨性。
  - `src/vibebaton/web_server.py`：`lineup_profiles.json`（`/api/lineup-profiles` 与 `/api/lineup-profiles/last-used`）增量支持持久化可选 `panelists` 与 `panel_auto_team`，向后兼容旧配置。
  - `web/src/api/client.ts`、`web/src/i18n/messages.ts`、`web/src/components/guided/GuidedLaunchBar.tsx`、`web/src/components/guided/GuidedBrainstormStep.tsx`：
    - 专家小组区新增「下次自动组队」开关（默认开；本次手配始终优先；关闭后下次默认沿用上次手配）。
    - 用户手配专家后显示轻量提醒，提示记得在「调整团队」中保存配置。
    - 保存/切换阵容方案时一并保存和恢复专家阵容；当前处于自动组队但存在上次手配时，提供「一键恢复上次手配的专家」按钮。
  - 测试：新增 `tests/test_panel_auto_team_switch.py`（4 项）；`web/src/components/guided/GuidedLaunchBar.test.ts` 新增 1 项。
- 验证：
  - 前端：`vitest` 83 个文件、1059 项全部通过；`tsc --noEmit` 通过；`npm run build` 成功。
  - Python：`discover -s tests -p "test_panel*.py"` 75 项全部通过；`tests.test_stdlib_only` 2 项通过。
- 状态：已自测并通过构建，留在分支 `feat/panel-auto-team-switch` 未提交，待用户验收确认。

## 20261129-rfc-studio-workbench-p3-draft

- 时间：2026-11-29（本机时间）。目标及授权：用户说"其他模型已完成验收，请开始起草 Phase 3 正式 RFC"。本条只起草，不换代：没有改 `.baton/00_RFC.md`，没有归档 Phase 2 RFC，没有改 `AGENTS.md`，没有代码改动，没有提交。
- 改动：新增 `docs/RFC_STUDIO_WORKBENCH_P3_DRAFT.md`（英文，沿用五个固定章节、末尾四条验证命令的 bash 块和一节"仅作信息"的路线图）。标题《VibeBaton Studio Workbench, Phase 3: Lab Isolation, Evidence Binding and Old Shell Removal》，五个里程碑、十四条验收标准：里程碑 1 已确认的验收条件绑定（标准 1 至 4）；里程碑 2 哈希路由与 Lab（标准 5 至 8）；里程碑 3 谱系时间机器（标准 9）；里程碑 4 决策收件箱与接力泳道（标准 10、11）；里程碑 5 四条旅程、三种回滚逐条验证，然后删除旧壳（标准 12、13、14）。
- 范围依据：方案书第 9 节 Phase 3、现行 RFC 末尾路线图的 Phase 3 一行、定稿的 `docs/SPEC_EVIDENCE_BINDING_AND_CLI_PANEL.md` 第一部分，以及 2026-11-29 核实的假设 3、4。SPEC 第二部分（自动组队开关）不在本期，写进了 Non-Goals。
- 草稿里自行定下、需要用户过目的取舍：
  - `PlanDAG` 只新增一个可选字段 `criterion_bindings`（SPEC 已授权）；发车时确认的绑定记在 `guided_launch_selection` 事件里。其余约束同 Phase 2：不改数据库结构、会话文件格式和阶段枚举。
  - 绑定按"编号加原文都相同"才作用到矩阵的一行。这样子修订快照里两套同编号的验收条件（Phase 2 里程碑 4 记过）不需要另外裁定哪一套算数。绑定的命令只能是 RFC 的验证命令或计划的门禁命令，其他命令服务端拒绝。修订轮不继承父运行的绑定，发车时重新确认。
  - 矩阵新增一态"已绑定但未运行"（中性，不计入通过）；模型的提议在确认前不算数，解析时一律存成未确认。
  - Lab 不再发任何写项目配置的请求。现在从 Lab 写 `baton.toml` 的两处（节点编辑里的角色默认值、侧栏的预算档位）改到工作台里一个标明"项目默认"的对话框，发车卡的预算链接指向它；Phase 4 的设置中心接收这个表单。方案书给的另一条路（直接从 Lab 移除、等 Phase 4）会让用户在两期之间没有地方改项目预算，所以没选。
  - Lab 只装模拟数据：侧栏的"实时运行工作流"入口和 `LiveRunPanel` 离开 Lab，真实运行的脱敏案例导出移到工作台的运行总览；Phase 2 的字段清单测试保留并继续通过。
  - 谱系时间机器只投影现有三种回滚（上一轮、最初基准、撤销已合并），中间轮次显示但不可选并写明原因；新增只读路由 `GET /api/runs/{run_id}/rfc`。预览只写分支、前后 SHA 和被丢弃的修订，不做文件级预览。
  - 收件箱和泳道各加一个只读接口，在服务端从全部事件推导，原因同 Phase 2：前端只留最近 200 条事件。泳道做成底坞第四个标签页，每次调用的起止取 `role_invoked` 与 `role_completed` 的时间，没有结束记录的画成未结束。
  - 哈希路由手写，不加依赖；`#recipe=` 链接保留并打开 Lab。路由只决定看什么，不改服务端的会话阶段。
  - 删除放在最后一个里程碑，四条旅程和三种回滚在浏览器里走通之后才删 `studioMode`、`liveViewActive`、三个回滚按钮和 `LiveRunPanel`。
- 没有写进草稿、留给用户定的事项：
  - 引擎写的运行总结在没有门禁命令时仍是"passed mechanical gates and AI reviews"（Phase 1、Phase 2 都记过）。它属于如实显示的问题，但不在方案书 Phase 3 的清单里，草稿没有收。
  - 本期内容多（五个里程碑）。"一份 RFC 只做一期"是已拍板的决定，所以没有拆成两份；要拆的话，自然的切口是里程碑 1（绑定）单独成一份。
  - 各期工期（方案书第 13 节第 6 项）仍未估。
- 验证：`rfc_checker.check_rfc_readiness` 评分 100，`safe_for_overnight` 为真，无缺失章节，无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 14 条编号验收标准。草稿除 `EN | 中文` 这一处沿用现行 RFC 的写法外全部是 ASCII。
- 未验证：没有用真实规划模型对草稿做规划调用；草稿里引用的代码事实（`GraphEditor.tsx` 的 `updateRole`、`App.tsx` 的 `setBudgetProfile`、`studioMode` 与 `liveViewActive` 的引用位置、现有路由表、`derive_evidence` 的规则、`PlanDAG` 的字段）来自本次只读检索，没有运行界面核对。
- 途中发现：工作区里有上一条（`20261129-panel-auto-team-switch`）留下的未提交改动，本条没有碰，也没有提交。
- 状态：草稿待用户审阅。用户确认后才换代（归档 Phase 2 RFC、写入 `.baton/00_RFC.md`、更新 `AGENTS.md`），换代、提交、合并和推送都需要用户另行同意。

## 20261129-rfc-studio-workbench-p3

- 时间：2026-11-29（本机时间）。目标及授权：用户看过上一条的草稿后回复"确认并换代"。本条只换代文档，没有代码改动；提交、合并和推送没有授权，本条未提交。
- 改动：
  - 现行 RFC《Studio Workbench, Phase 2》原样归档到 `docs/RFC_STUDIO_WORKBENCH_P2.md`，开头加了一行归档说明，其余逐字节不变（已比对）。
  - `.baton/00_RFC.md` 换成《VibeBaton Studio Workbench, Phase 3: Lab Isolation, Evidence Binding and Old Shell Removal》，内容与上一条的草稿一致，只把换行统一成 CRLF（与原文件相同）。草稿文件 `docs/RFC_STUDIO_WORKBENCH_P3_DRAFT.md` 已删除，它是上一条新建的未跟踪文件。
  - `AGENTS.md`：现行 RFC 的说明改为 Phase 3，"历史设计"里加上 Phase 2 RFC 的归档。
- 决策：上一条列出的三件留给用户定的事（空门禁的运行总结是否收进本期、是否拆期、工期）用户没有答复，RFC 按草稿原样立项：没有收空门禁总结，没有拆期，没有估工期。
- 验证：`rfc_checker.check_rfc_readiness` 对写入后的 `.baton/00_RFC.md` 评分 100，`safe_for_overnight` 为真，无缺失章节，无警告，取到四条验证命令；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 共 46 项通过。没有重跑全量（本条没有代码改动）。
- 未验证：没有用真实规划模型对这份 RFC 做规划调用。
- 状态：RFC 已立项，未施工，未提交。工作区里仍有 `20261129-panel-auto-team-switch` 留下的未提交改动，本条没有碰。

## 20261129-rfc-p3-empty-gate-summary

- 时间：2026-11-29（本机时间）。目标及授权：用户回复"上一轮的三件待定事项按你说的改，并提交换代文档"。本条改现行 RFC 并提交换代文档；合并和推送没有授权。
- 三件事的处理（"按你说的"取我上两条里写下的意见；第 2、3 件我当时没有给出明确建议，下面是我的理解，用户可以更正）：
  - 空门禁的运行总结：按我的建议收进里程碑 1。`.baton/00_RFC.md` 的 Goal 1 加一条"Honest run summary"，里程碑 1 的交付里加 `engine.py` 的终审总结和 `web/src/i18n/liveEvents.ts` 的本地化（旧措辞仍能识别，本期之前的运行照原样显示），测试清单加一项，验收标准新增第 14 条，原第 14 条（全部测试、类型检查、构建）顺延为第 15 条。里程碑 1 现在对应标准 1 至 4 和 14。
  - 是否拆期：不拆，仍是一份 RFC、五个里程碑。"一份 RFC 只做一期"是已拍板的决定，我之前只是指出要拆时的切口，没有建议拆。
  - 工期：粗估 3 到 4 天。依据是同样做法下的记录：Phase 1 三个里程碑加收尾在 2026-11-27 一天内交付，Phase 2 准备提交加四个里程碑从 2026-11-27 到 2026-11-28 交付；本期五个里程碑，其中里程碑 2（路由与 Lab）和里程碑 5（四条旅程、三种回滚、删旧壳）比以往单个里程碑大。这是按历史节奏的估计，没有别的依据，只记在这里，没有写进 RFC。
- 验证：改后的 `.baton/00_RFC.md` 经 `rfc_checker.check_rfc_readiness` 评分 100，`safe_for_overnight` 为真，无缺失章节，无警告，取到四条验证命令；`evidence.acceptance_criteria` 解析出 15 条；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 共 46 项通过。
- 提交：在当前分支 `feat/panel-auto-team-switch` 上只提交 `.baton/00_RFC.md`、`docs/RFC_STUDIO_WORKBENCH_P2.md`、`AGENTS.md`、`LOG.md`、`LOG-INDEX.md`。`LOG.md` 和 `LOG-INDEX.md` 是整文件提交，所以 `20261129-panel-auto-team-switch` 那一条记录也随之进了提交；它描述的代码改动仍留在工作区，没有提交。
- 状态：RFC 已立项并提交，未合并未推送，Phase 3 未施工。

## 20261129-stage0-panel-switch-and-p3-rfc-merge

- 时间：2026-11-29（本机时间）。目标及授权：用户批准四厂商异构跨模型工作流与六步自检闭环后启动阶段 0——复核修复 `feat/panel-auto-team-switch` 遗留改动，连同 Phase 3 正式 RFC 换代提交（`8d42391`）一并本地合入 `main`/`dev` 并更新 `.bootstrap-runner`（暂不推送远端）。
- 异构跨模型分工：
  - `L1` 初审与复审：**Claude Opus 5.5（`medium`）** 只读盲审。初审抓出 4 项阻塞缺陷（CLI 关闭自动组队未读 `last_used.panelists`、保存与恢复专家未走 `model_catalog.normalize_spec_string` 归一化、恢复时未校验当前面板成员 ID 与就绪供应方、CLI 自动组队未过滤未就绪供应方）；二次盲审结果为 **PASS**。
  - `L2` 修复与先红后绿：**OpenAI Codex · GPT-6.2 Sol（`max`）** 先补红测确认失败（Python 6 失败 5 错误、Vitest 9 失败），再完成修复并通过全部单测。
  - `L0` 核验与交付：**Gemini 4 Carbon（`medium`）** 逐行复核 diff、执行变异抽检、全量四门禁与隔离无头 Chrome 双语实测后本地合入。
- 改动：
  - 交付完整的专家小组自动组队开关与阵容持久化（`prompts/panel_specialist.md`、`src/vibebaton/config.py`、`src/vibebaton/panel.py`、`src/vibebaton/cli.py`、`src/vibebaton/engine.py`、`src/vibebaton/web_server.py`、`web/src/api/client.ts`、`web/src/components/guided/GuidedLaunchBar.tsx`、`web/src/components/guided/GuidedBrainstormStep.tsx`、`web/src/i18n/messages.ts`），新增及扩充 `tests/test_panel_auto_team_switch.py`（11 项）与 `GuidedLaunchBar.test.ts`（46 项）。
- 验证（已验证）：
  - 变异抽检：临时破坏 `web_server.py` 的专家归一化与 `panel.py` 的 `last_used_panelists` 回退，单测均捕获失败（退出码 `1`），恢复后通过。
  - 全量四门禁：Python `unittest discover -s tests` 1,110 项通过（跳过 6 项）；前端 `vitest` 83 文件 1,067 项通过；`tsc --noEmit` 通过；`npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `s0`、`serve_isolated.py`、`stub_cli.py`、全新无头 Chrome profile，中英双语）：自动组队开关、手配后保存提醒、方案保存、恢复推荐后一键恢复上次手配专家及中文「下次自动组队」「事实与严谨性」均核验无误，控制台 0 报错；截图 4 张存于 `D:\Projects\VibeBaton-evidence\phase3\stage0\`。
- 未验证：真实模型下的 CLI `--mode panel --no-auto-panel` 未跑付费调用；按约定暂未 `git push` 远端。
- 交付：回退标签 `pre-stage0-20261129` 指向原 `main`（`2d13c13`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


## 20261129-p3-m1-criterion-bindings

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 3》里程碑 1（已确认的验收条件绑定与诚实运行总结），对应验收标准 1、2、3、4、14。
- 四厂商异构跨模型接力分工：
  - `L1` 契约预检：**Claude Fable 5.2（`medium`）** 产出 M1 接口与 46 项红转绿清单。
  - `L3` 先红单测与双语文案：首调 DSH 9 文件批量超时后，自动切换备选 **Gemini 4 Hydrogen（`high`）** 完成 3 个新 Python 测试文件、5 组 Vitest 测试扩充与 `messages.ts` 双语键位，确认先红（Python 7 失败 3 导入错误、Vitest 16 失败，`i18n.test.ts` 通过）。
  - `L2` 并行实现与补齐：**OpenAI Codex · GPT-6.2 Sol（`max`）** 实现后端与修订链路透传，**OpenAI Codex · GPT-6.2 Astra（`xhigh`）** 实现前端组件与抽屉联动。
  - `L1` 里程碑独立盲审：**Claude Opus 5.5（`medium`）** 两轮只读盲审。初审抓出重规划发车漏显绑定表与 RFC 快照读取缺字节上限 2 项阻塞问题；结合 L0 发现的运行级回执归属与 L2 自检发现的 `request-changes` 绑定透传一并修复后，二次盲审结果为 **PASS**。
  - `L0` 核验与本地合入：**Gemini 4 Carbon（`medium`）** 逐行通读 diff、执行 3 处关键不变量变异抽检、跑全量四门禁与仓库外隔离无头 Chrome 端到端实测。
- 改动：
  - `src/vibebaton/schemas.py`、`prompts/l1_planner.md`：新增 `CriterionBinding` 与可选 `PlanDAG.criterion_bindings`，计划解析强制 `source="model_proposed"`、`confirmed=False`。
  - `src/vibebaton/brainstorm.py`、`src/vibebaton/web_server.py`：新增 `POST /api/guided/propose-bindings`（走归一化 L0 模型路径，离线/失败返回空绑定且不拦发车）、`POST /api/runs/start` 与 `POST /api/runs/{id}/request-changes` 的 `criterion_bindings` 命令白名单校验及写入 `guided_launch_selection`、`POST /api/runs/{id}/criterion-bindings/confirm`（校验快照匹配与 RFC/计划门禁白名单，superseded 运行返回 409 `RUN_SUPERSEDED`）；RFC 快照读取限制在 `ARTIFACT_MAX_BYTES`（200,000 字节）以内。
  - `src/vibebaton/evidence.py`：`derive_evidence` 按「已确认绑定（编号+原文双匹配）→ 字面引用」判定，新增 `bound_not_run` 中性态、改动文件反查任务 `file_tasks` 与未引用改动文件 `run_level_files`。
  - `src/vibebaton/engine.py`、`src/vibebaton/report.py`、`web/src/i18n/liveEvents.ts`、`web/src/components/AttentionBanner.tsx`：无 `gate_receipt` 时终审总结写明未运行任何机械门禁，横幅、时间线与战报在中英文下一致呈现，旧运行总结原样保留。
  - `web/src/api/client.ts`、`GuidedLaunchBar.tsx`、`GuidedBrainstormStep.tsx`、`EvidenceMatrix.tsx`、`GuidedSignOffPanel.tsx`、`GuidedWorkbench.tsx`：发车确认默认展开验收检查绑定表（可编辑、清空，修订发车保持可勾选）；证据矩阵展示已确认绑定、待确认提议按钮、非通过项勾选预填返工说明，以及点击改动文件弹出记录该改动的任务详情抽屉。
- 验证（已验证，对应 AC 1、2、3、4、14）：
  - 变异抽检：临时篡改 `schemas.py`（模型提议伪造为已确认）、`evidence.py`（跳过 `bound_not_run`）和 `EvidenceMatrix.tsx`（把 `bound_not_run` 当作 `receipt_passed`），单测均立即捕获失败（退出码 `1`）。
  - 全量四门禁：Python 全量 1,146 项通过（跳过 6 项）；前端 `vitest` 83 文件 1,090 项通过；`tsc --noEmit` 零报错；生产 `npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `m1`、`serve_isolated.py`、扩展替身 `stub_cli.py`、全新无头 Chrome，中英双语）：核验发车确认默认展开绑定表、模型提议未确认前不计通过、人工点击确认后生效转绿、未引用文件归入运行级改动文件、点击文件打开对应任务抽屉、勾选未通过条件预填返工备注、以及无门禁运行的横幅与战报中英文诚实总结，控制台 0 报错；截图 7 张存于 `D:\Projects\VibeBaton-evidence\phase3\m1\`。
- 未验证：未对付费真实大模型跑在线绑定提议调用；按约定暂未推送远端。
- 交付：回退标签 `pre-p3-m1-20261129` 指向合并前的 `main`（`fb7060f`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


## 20261129-p3-m2-routes-and-lab

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 3》里程碑 2（哈希路由、工作流实验室 Lab 隔离、项目默认配置与阵容发车桥），对应验收标准 5、6、7、8。
- 四厂商异构跨模型接力分工：
  - `L1` 契约预检：**Claude Fable 5.2（`medium`）** 产出 M2 模块布局、路由同步矩阵与 21 组红转绿清单。
  - `L3` 先红单测与双语文案：首调 DSH 因上游响应拥塞触发超时后，自动切换备选 **Gemini 4 Hydrogen（`high`）** 分三批完成 `messages.ts` 双语键位、8 个新单测文件与 8 个旧壳层单测对齐（`i18n.test.ts` 14 项全绿，新断言按预期先红）。
  - `L2` 实现与补强：**OpenAI Codex · GPT-6.2 Astra（`xhigh`）** 实现哈希路由、隔离 `LabHost` / `useLabState`、`ProjectDefaultsModal`、案例导出与阵容发车桥，并修复盲审发现的后退归一化问题。
  - `L1` 里程碑独立盲审：**Claude Opus 5.5（`medium`）** 两轮只读盲审。初审抓出 1 项阻塞问题（`B1`：活跃运行期间点击浏览器后退回到 `#/blueprint` 时未使用 `replace`，会抹掉前进历史并形成后退死循环）及 1 项测试增强建议；`Codex · GPT-6.2 Astra` 修复并补齐回归单测后，二次盲审结果为 **PASS**。
  - `L0` 核验与本地合入：**Gemini 4 Carbon（`medium`）** 逐行通读 diff、执行 3 处关键不变量变异抽检、跑全量四门禁与仓库外隔离无头 Chrome 端到端实测。
- 改动：
  - `web/src/lib/hashRoute.ts`、`web/src/App.tsx`、`web/src/components/HeaderBar.tsx`：新增 `#/blueprint`、`#/run/<id>/build`、`#/run/<id>/signoff`、`#/lab` 及 `#recipe=...` 哈希路由解析与同步；移除旧 `Guided | Pro` 模式切换入口，改为顶栏右侧次级入口「工作流实验室 / Workflow Lab」与实验室内的「返回工作台」入口；无服务端 `demo` 空哈希自动替换进入 `#/lab`。
  - `web/src/components/lab/{LabHost.tsx,LabHost.css,useLabState.ts,labLineup.ts}`、`LeftSidebar.tsx`、`RightInspector.tsx`、`inspector/GraphEditor.tsx`：抽离只读工作流实验室，静态导入闭包与 props 完全不含 `runStore`、`LiveRunPanel`、`ExportCaseModal` 及任何 `guided/*` 模块；顶部常驻不可关闭隔离横幅；摘除侧栏预算单选与节点编辑器热重载保存控件；隐藏时停止快捷键、轮播与弹窗且保留画布草图。
  - `web/src/components/guided/ProjectDefaultsModal.tsx`、`ContextDrawer.tsx`、`transfer/ExportCaseModal.tsx`：工作台新增「项目默认配置」弹窗（预算档位与角色默认提供方/模型，每个控件显式标注「项目默认 / Project default」，保存后同步刷新发车确认预算展示）；施工总览抽屉接入真实运行脱敏案例导出（隐藏回放器预览入口以防数据反向流入实验室）。
  - `web/src/components/guided/labLineupBridge.ts`、`GuidedBrainstormStep.tsx`、`GuidedWorkbench.tsx`：实现「用这套阵容去工作台发车」单向桥，仅提取 `{roles, model_overrides, mode}`（零拓扑节点与连线），经模型目录归一化后只写入当前引导会话并标注「仅用于本次运行」；按约定保留 `studioMode.ts`、`LiveRunPanel.tsx` 与旧回退三按钮至里程碑 5 终验后再移除。
- 验证（已验证，对应 AC 5、6、7、8）：
  - 变异抽检：临时篡改 `hashRoute.ts`（破坏 `#recipe=` 保留）、`labLineup.ts`（泄露图拓扑字段）与 `GuidedWorkbench.tsx`（移除 `prevShownRunId === shownRunId` 的 `replace` 保护），对应单测均立即捕获失败（退出码 `1`）。
  - 全量四门禁：Python 全量 1,146 项通过（跳过 6 项）；前端 `vitest` 91 文件 1,120 项通过；`tsc --noEmit` 零报错；生产 `npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `m2`、`serve_isolated.py`、`stub_cli.py`、全新无头 Chrome，中英双语）：核验项目默认配置修改生效、活跃施工运行（`WAITING_HUMAN`）期间进入实验室操作预设/节点/回放后演示仓 `git status --short` 与 `.baton/baton.toml` 字节级零变化、浏览器后退/前进与 `#/run/<id>/signoff` 刷新深链恢复、实验室阵容一键带回蓝图且不改 `baton.toml`、以及未知运行路由恢复提示，控制台 0 报错；截图 6 张存于 `D:\Projects\VibeBaton-evidence\phase3\m2\`。
- 未验证：按约定暂未推送远端。
- 交付：回退标签 `pre-p3-m2-20261129` 指向合并前的 `main`（`abe0b28`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


## 20261129-p3-m3-lineage-time-machine

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 3》里程碑 3（谱系时间机器与不可变运行蓝图快照对比），对应验收标准 9。
- 四厂商异构跨模型接力分工：
  - `L1` 契约预检：**Claude Fable 5.2（`medium`）** 产出 M3 后端 `/rfc` 路由契约、`lineageTargets` 映射表与测试清单。
  - `L3` 先红单测与双语文案：首调 DSH 超时后自动切换备选 **Gemini 4 Hydrogen（`high`）** 完成 `messages.ts` `guided.timeMachine` 双语文案、`tests/test_lineage_rfc_api.py`、`lineageTargets.test.ts` 与 `LineageTimeMachine.test.ts`（`i18n.test.ts` 14 项全绿，新单测按预期先红）。
  - `L2` 核心实现：**OpenAI Codex · GPT-6.2 Sol（`max`）** 实现后端 `read_rfc_snapshot` 与 `GET /api/runs/{id}/rfc`、前端 `lineageTargets.ts`、`LineageTimeMachine.tsx/.css`、`GuidedSignOffPanel.tsx` 与 `GuidedWorkbench.tsx` 接线，并更新 `docs/guided2/lineage_contract.md`。
  - `L1` 里程碑独立盲审：**Claude Opus 5.5（`medium`）** 首轮只读盲审即 **PASS**（零阻塞缺陷），并据此清理了契约文档末尾临时施工备注。
  - `L0` 核验与本地合入：**Gemini 4 Carbon（`medium`）** 逐行通读 diff、执行 3 处关键不变量变异抽检、跑全量串行四门禁与仓库外隔离无头 Chrome 端到端实测。
- 改动：
  - `src/vibebaton/evidence.py`、`src/vibebaton/web_server.py`、`web/src/api/client.ts`、`docs/guided2/lineage_contract.md`：新增 `read_rfc_snapshot`（上限 `ARTIFACT_MAX_BYTES = 200,000` 字节，如实报告 `truncated` 与原始 `bytes`）与 `GET /api/runs/{run_id}/rfc`，仅读取运行创建时固化的不可变快照（`rfc_snapshot_path` 或 `.baton/runs/<id>/00_RFC.md`），绝不回退到现行 `00_RFC.md` 亦不读取查询参数。
  - `web/src/components/guided/{lineageTargets.ts,LineageTimeMachine.tsx,LineageTimeMachine.css}`：顶部保留 `<LineageSummary />`，将谱系链映射为可选择回退目标（`original_base -> abandon_all`、`previous_revision -> revert_revision`、`pre_merge -> undo`），中间祖先、当前修订、子修订、已合并或基线前移等不可恢复目标显式禁用并在按钮旁展示原因文案；点选目标后展示分支、起止提交（悬停显示完整 40 位 SHA）、保留/丢弃修订及双栏不可变蓝图差异预览，仅保留单一「确认回退」入口。
  - `web/src/components/guided/{GuidedSignOffPanel.tsx,GuidedWorkbench.tsx,guidedLoop.test.ts}`：工作台签收页接入 `rollbackUi="time_machine"` 并复用确认前谱系新鲜度重检与 `MERGE_NOT_HEAD` 提示；默认 `rollbackUi="buttons"` 分支按约定保留至里程碑 5 放行旅程全部实测通过后再移除。
- 验证（已验证，对应 AC 9）：
  - 变异抽检：临时篡改 `web_server.py`（使 `/rfc` 回退读取现行 `rfc_path`）、`lineageTargets.ts`（放开中间祖先 `middle` 为可选）与 `LineageTimeMachine.tsx`（隐藏禁用原因行内文字），对应单测均立即捕获失败（退出码 `1`）。
  - 全量四门禁：Python 全量 1,152 项通过（跳过 6 项）；前端 `vitest` 93 文件 1,136 项通过；`tsc --noEmit` 零报错；生产 `npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `m3`、`serve_isolated.py`、`stub_cli.py`、全新无头 Chrome，中英双语）：完整走通首轮发车→提出修改→二轮修订发车→时间机器预览 `revert_revision` 双栏蓝图差异（含中文截图）→确认 `abandon_all` 回退并核验运行分支 Git SHA 恢复至初始基线→继续运行并合并后通过时间机器预览确认 `undo` 撤销合并并核验 `main` 分支 Git SHA 恢复至合并前提交，控制台 0 报错；截图 4 张存于 `D:\Projects\VibeBaton-evidence\phase3\m3\`。
- 未验证：按约定暂未推送远端。
- 交付：回退标签 `pre-p3-m3-20261129` 指向合并前的 `main`（`1f3b54a`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


## 20261129-p3-m4-inbox-and-swimlanes

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 3》里程碑 4（决策收件箱与模型接力泳道），对应验收标准 10、11。
- 四厂商异构跨模型接力分工：
  - `L1` 契约预检：**Claude Fable 5.2（`medium`）** 产出 M4 后端 `/api/inbox`、`/api/runs/{id}/relay-timeline` 契约与组件职责边界。
  - `L3` 先红单测与双语文案：首调 DSH 超时后自动切换备选 **Gemini 4 Hydrogen（`high`）** 完成 `messages.ts`（`guided.inbox`、`guided.swimlanes` 及 `guided.dock` 第 4 标签双语文案）与先红单测 `tests/test_inbox_and_relay_api.py`、`DecisionInbox.test.ts`、`RelaySwimlanes.test.ts`（`i18n.test.ts` 14 项全绿，前后端新单测按预期先红）。
  - `L2` 核心实现：**OpenAI Codex · GPT-6.2 Sol（`max`）** 实现 `report.derive_inbox`、`evidence.derive_relay_timeline`、`GET /api/inbox`、`GET /api/runs/{id}/relay-timeline`、`DecisionInbox.tsx/.css`、`RelaySwimlanes.tsx/.css`、`BottomDock.tsx` 第 4 标签 `Relay` 及 `HeaderBar.tsx` / `App.tsx` 顶栏收件箱接线。
  - `L1` 里程碑独立盲审：**Claude Opus 5.5（`medium`）** 只读独立盲审通过。
  - `L0` 核验与本地合入：**Gemini 4 Carbon（`medium`）** 逐行复核 diff、执行 3 处关键不变量变异抽检、跑全量串行四门禁与仓库外隔离无头 Chrome 端到端实测。
- 改动：
  - `src/vibebaton/report.py`、`src/vibebaton/web_server.py`、`web/src/api/client.ts`：新增 `derive_inbox` 与 `GET /api/inbox`，从最近 20 次运行推导 5 类待处理事项（`waiting_human`、`ready_for_final_gate`、`failed`、`paused`、`long_cooldown`），排除 `SUPERSEDED`/`COMPLETED`/`PENDING` 与已过期冷却，运行推进后条目自动消失。
  - `src/vibebaton/evidence.py`、`src/vibebaton/web_server.py`：在 `_invocations` 配对记录 `completed_at`（保持 `_side` 与 `derive_handoffs` 输出不变），新增 `derive_relay_timeline` 与 `GET /api/runs/{run_id}/relay-timeline`（调用 `store.get_events(run_id, limit=-1)` 覆盖超过 200 条事件的全量历史调用，未配对调用标记 `open: true`）。
  - `web/src/components/guided/{DecisionInbox.tsx,DecisionInbox.css}`、`web/src/components/HeaderBar.tsx`、`web/src/App.tsx`：顶栏挂载纯导航 `DecisionInbox`（不含任何批准/拒绝/合并动作按钮），替换工作台 `AttentionBanner` 挂载（保留桌面通知、提示音与标题闪烁，组件文件留至里程碑 5 统一移除）；查看运行 A 时运行 B 产生待决策仅更新角标，不自动展开浮层、不抢焦点、不切走当前运行。
  - `web/src/components/guided/{RelaySwimlanes.tsx,RelaySwimlanes.css,BottomDock.tsx,GuidedWorkbench.tsx}`：`BottomDock` 新增第 4 个标签页 `Relay / 接力泳道`（默认仍收起在时间线），按模型分泳道渲染全部调用条，并对 `open: true` 调用行内显式标注「未记录结束时间 / End not recorded」。
- 验证（已验证，对应 AC 10、11）：
  - 变异抽检：临时篡改 `report.py`（将收件箱 `signoff` 阶段路由误改为 `build`）、`web_server.py`（将 `/relay-timeline` 改为 `limit=200`）与 `RelaySwimlanes.tsx`（隐藏 `openEnded` 行内可见文字），对应单测均立即捕获失败（退出码 `1`）。
  - 全量四门禁：Python 全量 1,161 项通过（跳过 6 项）；前端 `vitest` 95 文件 1,149 项通过；`tsc --noEmit` 零报错；生产 `npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `m4`、`serve_isolated.py`、`stub_cli.py`、全新无头 Chrome，中英双语）：只读查看已合并运行 A 时后台启动带 `stub:ask-human` 的运行 B，验证页面留在运行 A、收件箱浮层保持关闭且角标增至 `1`；中英双语展开浮层核验运行短 ID、目标位置与无审批按钮，点击条目跳至 `#/run/<runB>/build`；展开底坞第 4 标签 `Relay / 接力泳道` 核验模型泳道渲染，控制台 0 报错；截图 4 张存于 `D:\Projects\VibeBaton-evidence\phase3\m4\`。
- 未验证：按约定暂未推送远端。
- 交付：回退标签 `pre-p3-m4-20261129` 指向合并前的 `main`（`bd0bf07`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


## 20261129-p3-m5-journeys-and-cleanup

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 3》里程碑 5（四条放行旅程与三类回退实测、旧壳代码彻底撤除及文档事实同步），对应验收标准 12、13、15（全阶段 AC 1–15 收官）。
- 四厂商异构跨模型接力分工：
  - `L0` 放行前实测（Step 5A）：**Gemini 4 Carbon（`medium`）** 严格按 RFC 顺序，在删除任何旧壳文件前，在独立临时仓库与无头 Chrome 中完整跑通《Studio 总体方案书》第 10 节全部 4 条放行旅程、离线静态包 `#recipe=` 分享链接加载，以及时间机器全部 3 类回退路径（逐一核验 Git 分支 SHA）。
  - `L2` 旧壳撤除与文档同步（Step 5B）：**OpenAI Codex · GPT-6.2 Astra（`xhigh`）** 移除 `studioMode`、`liveViewActive`、`LiveRunPanel`、`AttentionBanner` 与旧三回滚按钮分支，保留并升级 `liveRunPanelInventory.test.ts`、新增 `oldShellRemoval.test.ts` 源码扫描守卫，并同步更新 `README.md`、`README.zh-CN.md` 与 `docs/TUTORIAL.md`。
  - `L1` 里程碑独立盲审（Step 5C）：**Claude Opus 5.5（`medium`）** 只读独立盲审通过。
  - `L0` 终审核验与本地合入：**Gemini 4 Carbon（`medium`）** 逐行通读 diff、执行变异抽检、重跑清理后生产包无头 Chrome 冒烟实测与全量串行四门禁，本地合入 `main`/`dev` 并同步 `.bootstrap-runner`。
- 改动：
  - Windows 后台防弹窗修复（用户授权）：`src/vibebaton/{mcp_server,cli_runner,gates,git_ops,engine,web_server}.py` 与 `tests/test_win32_no_window.py` 将 Windows 后台守护进程由无控制台 `DETACHED_PROCESS` 改为隐藏控制台 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`，并为 `git`、编码 CLI 与门禁命令子进程统一补齐 `CREATE_NO_WINDOW`，彻底消除桌面 `cmd`/`conhost` 弹窗与卡顿。
  - 旧壳代码删除：移除 `web/src/lib/studioMode.ts`（及 `studioMode.test.ts`）、`web/src/components/inspector/LiveRunPanel.tsx`（及 `LiveRunPanel.test.ts`）、`web/src/components/AttentionBanner.{tsx,css,test.ts}`，清理 `App.tsx`、`HeaderBar.tsx`、`PlaybackBar.tsx`、`LabHost.tsx`、`ExportRecipeModal.tsx`、`types.ts` 中全部 `studioMode`/`liveViewActive` 残留，并移除 `GuidedSignOffPanel.tsx` 的 `rollbackUi === 'buttons'` 旧分支（统一使用 `LineageTimeMachine`）。
  - 守卫与盘点测试：将 `parseAllowedFiles` 迁入 `NodeDetailDrawer.tsx`；更新 `liveRunPanelInventory.test.ts` 继续逐项断言原 `LiveRunPanel` 全部 22 项能力在工作台可达；新增 `oldShellRemoval.test.ts` 扫描全量前端源码确保已删符号与文件零残留。
  - 文档事实同步：更新 `README.md`、`README.zh-CN.md` 与 `docs/TUTORIAL.md` 中关于默认三幕工作台与哈希路由、`Workflow Lab` 只读隔离与离线 `#recipe=`、`Project defaults`、顶栏 `Decision Inbox`、底坞第 4 标签 `Relay`、确认验收条件绑定、无门禁诚实总结及 `Lineage Time Machine` 的事实描述。
- 验证（已验证，对应 AC 12、13、15）：
  - Step 5A 放行旅程实测（删除旧壳前）：隔离无头 Chrome 完整跑通旅程 1（一句话对话→引导单选→发车→门禁返修+人工决策→验收矩阵→提出修改→子修订验收→父运行只读访问→批准合并→无门禁运行零假绿灯诚实提示）、旅程 2（首屏粘贴 RFC→角色覆盖→发车确认条件绑定→模拟 `/api/runs/start` 丢失响应后幂等重试仅生成 1 个运行 `reused: true`）、旅程 3（活跃施工中进出 `#/lab` 改预设/改节点/模拟/回放案例后 `git status --short` 与 `.baton/baton.toml` 字节级不变且草稿保留 + 无后端静态服务离线打开 `#recipe=` 链接）、旅程 4（查看历史运行 A 时后台运行 B 触发 `M1T1` 任务级决策→页面留在 A 且收件箱角标升为 1→逐行查看 A 证据→从收件箱进入 B 并在抽屉精确向 B 的 `M1T1` 提交答复）及时间机器全部 3 类回退（`revert_revision`、`abandon_all`、`undo` 均核对 Git SHA），控制台 0 报错。
  - Step 5C 清理后复验：变异抽检全部捕获失败；Python 全量 1,164 项通过（跳过 6 项，含 `test_stdlib_only.py` 与 `test_win32_no_window.py`）；前端 `vitest` 93 文件 1,112 项通过（含 `oldShellRemoval.test.ts`、`liveRunPanelInventory.test.ts` 全部 22 组 46 键盘点与 `guidedLoop.test.ts`）；`tsc --noEmit` 零报错；生产 `npm run build` 成功；清理后生产包无头 Chrome 冒烟实测 0 报错；全部 14 张截图存于 `D:\Projects\VibeBaton-evidence\phase3\m5\`。
- 未验证：真实付费在线多模型长跑（本轮浏览器验收按 RFC 使用隔离桩 CLI，跨模型自举由真实 Claude / Codex / Gemini 4 CLI 完成）；按约定暂未执行 `git push`。
- 交付：回退标签 `pre-p3-m5-20261129` 指向合并前的 `main`（`4981740`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。

## 20261129-rfc-studio-workbench-p4-draft

- 时间：2026-11-29（本机时间）。目标及授权：用户说"已完成 phase4，起草下一步的 RFC"。核对后发现仓库里没有 Phase 4 的任何记录（`main` 停在 Phase 3 里程碑 5 的 `eea03d4`，现行 RFC 仍是 Phase 3，LOG 和所有分支都没有 Phase 4 的立项或施工），向用户确认后，用户选择"起草 Phase 4"。本条只起草，不换代：没有改 `.baton/00_RFC.md`，没有归档 Phase 3 RFC，没有改 `AGENTS.md`，没有代码改动，没有提交。
- 改动：新增 `docs/RFC_STUDIO_WORKBENCH_P4_DRAFT.md`（英文，五个固定章节、末尾四条验证命令的 bash 块和一节"仅作信息"的路线图）。标题《VibeBaton Studio Workbench, Phase 4: Tokens, Settings Centre and Term Lens》，四个里程碑、十五条验收标准：里程碑 1 字号与颜色令牌（标准 1 至 3）；里程碑 2 设置中心（标准 4 至 7）；里程碑 3 术语透视镜（标准 8 至 11）；里程碑 4 键盘、触屏、窄屏走查与文档同步（标准 12、13）；标准 14（控件去向清单）和 15（全部测试、类型检查、构建）贯穿各里程碑。
- 范围依据：方案书第 6、7 节和第 9 节 Phase 4，以及 Phase 3 RFC 末尾路线图的 Phase 4 一行。
- 写草稿前只读核对到的现状：样式表里约有 30 种 rem 字号和 2 种 px 字号，其中 10px、0.65rem、0.68rem 小于 11 px；字重有 400、500、600、650、700 五种；组件代码里另有约 80 处行内或工具类字号；`--primary` 是蓝色，与"进行中"的蓝色同色系；个人偏好现存于浏览器的 `vibebaton.theme`、`vibebaton.locale`、`vibebaton.soundEnabled`、`vibebaton.soundVolume`、`vibebaton.guided.typewriter` 等键；词条已有 `oneLiner`、`aliases`、`matchCase`，没有 `autoMatch`；服务端没有通知测试的路由，也没有录入 API Key 的路由。
- 草稿里自行定下、需要用户过目的取舍：
  - 方案书第 13 节的两项待定按建议写进了草稿：术语镜对新用户默认开，用户改过一次后记住；主按钮与选中态用中性的深色，不用状态色（现在的 `--primary` 是蓝色，会和"进行中"撞色）。
  - 预算不做"仅本次运行"：方案书第 9 节写的是"预算拆成项目默认和仅本次运行"，但"不做单次运行的预算覆盖"是已拍板的决定，所以按方案书 7.5 的退路写：预算只有项目默认，发车卡显示继承值并链接到设置。
  - 设置中心不录入也不显示 API Key 和 Webhook 地址，只按环境变量名显示"已设置 / 未设置"；方案书 7.5 把 API Key 列在供应方一栏，草稿收窄为只读状态，录入写进了 Non-Goals。
  - 唯一的后端新增是 `POST /api/notifications/test`（经现有通知器发一次测试，逐通道返回结果，不返回地址或密钥），用来落实方案书里的"Webhook 测试"。其余约束同前：不改数据库结构、PlanDAG、会话文件格式、阶段枚举和 `baton.toml` 的格式。
  - 个人偏好沿用现有的浏览器存储键，保证用户已保存的主题、语言、音效不丢。
  - 术语镜的中文自动匹配只认审核过、至少三个字的别名；每屏上限 8 个沿用方案书的设计建议。旧的 `GlossaryTerm` 和 `findFirstOccurrences` 被替换并删除。
  - 方案书 7.3 里"带边框的卡片只表示可操作对象"没有写成验收标准，因为没有可机械判定的口径；"每屏一个主按钮"写成了按阶段判定的标准。
  - 新增一份"控件去向清单"测试，做法同 Phase 2 的 `LiveRunPanel` 清单：凡是搬进设置中心的控件逐项断言新位置，保证不丢功能。
  - 路线图一节把二期四项按方案书 8.3 的顺序列出：`Ctrl+K`、隔夜晨报、硬指标熔断、会诊溯源完整版。
- 验证：`rfc_checker.check_rfc_readiness` 评分 100，`safe_for_overnight` 为真，无缺失章节，无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 15 条。
- 未验证：没有用真实规划模型对草稿做规划调用；上面的现状数字来自对 `web/src` 的文本检索，没有在浏览器里量过实际渲染字号；假设 8（触屏与窄屏下术语镜可用）要到里程碑 4 的走查才能核实，草稿写明走查用浏览器模拟，实机另报。工期没有估。
- 状态：草稿待用户审阅。换代、提交、合并和推送都需要用户另行同意。

## 20261129-rfc-studio-workbench-p4

- 时间：2026-11-29（本机时间）。目标及授权：用户看过上一条的草稿后回复"确认并换代"。本条只换代文档，没有代码改动；提交、合并和推送没有授权，本条未提交。
- 改动：
  - 现行 RFC《Studio Workbench, Phase 3》原样归档到 `docs/RFC_STUDIO_WORKBENCH_P3.md`，开头加了一行归档说明，其余逐字节不变（已比对）。
  - `.baton/00_RFC.md` 换成《VibeBaton Studio Workbench, Phase 4: Tokens, Settings Centre and Term Lens》，内容与上一条的草稿一致，只把换行统一成 CRLF。草稿文件 `docs/RFC_STUDIO_WORKBENCH_P4_DRAFT.md` 已删除，它是上一条新建的未跟踪文件。
  - `AGENTS.md`：现行 RFC 的说明改为 Phase 4，"历史设计"里加上 Phase 3 RFC 的归档。
- 决策：上一条列出的取舍用户没有提出修改，按草稿原样立项，其中包括方案书第 13 节的两项待定：术语镜对新用户默认开；主按钮与选中态用中性深色。
- 验证：`rfc_checker.check_rfc_readiness` 对写入后的 `.baton/00_RFC.md` 评分 100，`safe_for_overnight` 为真，无缺失章节，无警告，取到四条验证命令，解析出 15 条验收标准；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 共 46 项通过。没有重跑全量（本条没有代码改动）。
- 未验证：没有用真实规划模型对这份 RFC 做规划调用；工期没有估。
- 状态：RFC 已立项，未施工，未提交。


## 20261129-stage0-p4-rfc-merge

- 时间：2026-11-29（本机时间）。目标及授权：用户要求接续上一轮会话（`0b8a9dd7-538c-4166-8bfe-262d7dd3755b`）的工作，读取 Phase 4 RFC 并沿用与 Phase 3 一致的四厂商异构接力与六步自检工作流。本条完成阶段 0 基线对齐：把 Phase 3 已推送远端的收尾落账与 Phase 4 RFC 换代文档提交并快进合入本地 `main` / `dev`。
- 改动：无业务代码改动；仅提交 `.baton/00_RFC.md`（Phase 4 正式立项）、`docs/RFC_STUDIO_WORKBENCH_P3.md`（Phase 3 原样归档）、`AGENTS.md` 索引更新，以及 `LOG.md`、`LOG-INDEX.md`。本地保留文件（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`）保持原样未触碰。
- 验证：`rfc_checker.check_rfc_readiness` 评分 100、`safe_for_overnight = True`、提取 4 条门禁命令与 15 条验收标准；`docs/RFC_STUDIO_WORKBENCH_P3.md` 逐字节包含原 `HEAD:.baton/00_RFC.md`；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 共 46 项通过。
- 交付：回退标签 `pre-p4-rfc-20261129` 指向 `eea03d4`；提交分支 `docs/rfc-studio-workbench-p4` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


## 20261129-p4-m1-tokens

- 时间：2026-11-29（本机时间）。目标及授权：现行 RFC《Studio Workbench, Phase 4》里程碑 1（字号与状态色令牌），对应验收标准 1、2、3、15。
- 四厂商异构跨模型接力分工：
  - `L1` 契约预检：**Claude Fable 5.2（`medium`）** 完成全仓 40 个 CSS 与全部 TS/TSX 扫描，产出五级字号、三级字重、五种专有状态色与对比度矩阵及每阶段单一主按钮规范。
  - `L3` 先红单测：首调 DSH 90 秒超时后自动切换备选 **Gemini 4 Hydrogen（`high`）** 产出 `web/src/styles/tokensContract.test.ts`（首轮先红捕获 21 项违规）。
  - `L2` 并行实现：**OpenAI Codex · GPT-6.2 Astra（`xhigh`）** 迁移 `index.css`、基础 UI 原语与工作流实验室/非 Guided 组件；**OpenAI Codex · GPT-6.2 Sol（`max`）** 迁移全部 24 个 Guided 样式表与三阶段唯一主按钮状态机。
  - `L1` 里程碑独立盲审：**Claude Opus 5.5（`medium`）** 三轮只读挑刺盲审（修正熔断升级与配额冷却误用琥珀色、脱敏警告与就绪向导推荐说明改中性色、快速入门图例同步真实边标签并移除误导虚线样例、补强 `--status-waiting` 与 `font:` 简写/SVG 属性契约守卫），终轮核对无阻塞项（**PASS**）。
  - `L0` 核验与本地合入：**Gemini 4 Carbon（`medium`）** 修复 `liquid-theme/domSnapshot.ts` 描边字面量与外层 `NodeStatusBadge` 变异锚点，执行 3 处关键不变量变异抽检、全量串行四门禁与隔离无头 Chrome 双主题双语走查后本地合入。
- 改动：
  - `web/src/index.css`、`web/src/components/ui/{button.tsx,badge.tsx,ui.css,...}`：集中定义五级字号令牌（`--fs-stage` 20px、`--fs-title` 15px、`--fs-body` 13px、`--fs-meta` 12px、`--fs-badge` 11px 仅徽标）与三级字重（`400/500/600`），`@theme inline` 清空默认尺度并重映射；定义浅色/深色五类专有状态色（`progress` 蓝、`passed` 绿、`waiting` 琥珀、`failed` 红、`idle` 灰）及中性深墨主按钮与选中态令牌（`--primary`、`--selected-*`、`--ring`）和非状态层级侧条装饰色 `--decor-tier`，彻底移除旧色板变量。
  - 全仓 `web/src/**/*.css` 与 `*.tsx`：消除全部字面量字号/字重、小于 11px 字号与 `uppercase` 小号灰字标题（区块标题统一 15px 强字色）；等宽字体仅保留于运行 ID、SHA、路径、命令与原始日志，数值列启用 `tabular-nums` 与右对齐；移除 `TIER_COLORS` 八色表、难度与就绪预设的状态色，节点就绪圆点补齐可见图标，无门禁回执的节点 `passed` 与签收任务计数统一改用中性墨色加勾号，绿色严格限定于 `exit_code === 0` 的门禁回执；`GuidedWorkbench` / `GuidedBrainstormStep` / `GuidedLaunchBar` / `GuidedSignOffPanel` 建立互斥 `primaryTarget` 链，确保蓝图、施工、验收每阶段同一时刻仅渲染一个 `data-primary="true"` 主按钮；`messages.ts` 快速入门图例同步真实边标签。
  - `web/src/styles/tokensContract.test.ts`（新增，24 项测试）：静态源码扫描字号/字重/大写/旧色板/硬编码色值/`--status-passed` 与 `--status-waiting` 专属白名单、WCAG 2.1 双主题对比度计算，以及各阶段唯一主按钮与状态图标渲染断言。
- 验证（已验证，对应 AC 1、2、3、15）：
  - 变异抽检：临时篡改 `index.css`（11px 徽标字号降至 10px）、`BatonNode.tsx`（无回执节点伪造 `passed` 绿标）与 `GuidedBrainstormStep.tsx`（蓝图双主按钮），`tokensContract.test.ts` 均立即捕获失败（退出码 `1`）。
  - 全量四门禁：Python 全量 `unittest discover -s tests` 1,164 项通过（跳过 6 项，含 `test_stdlib_only`）；前端 `vitest` 94 文件 1,136 项通过；`tsc --noEmit` 零报错；生产 `npm run build` 成功。
  - 隔离浏览器实测（临时演示仓 `m1_final`、`serve_isolated.py`、`stub_cli.py`、无头 Chrome，浅色/深色 × 中英双语）：逐节点审计 `getComputedStyle` 确认全屏可见文字均在 `{11, 12, 13, 15, 20}px` 与 `{400, 500, 600}` 字重内、三阶段均恰好 1 个中性墨色主按钮、含门禁回执运行准确亮绿且零门禁运行全页零绿色，控制台 0 报错；截图 6 张存于 `D:\Projects\VibeBaton-evidence\phase4\m1\`。
- 未验证：375px 窄屏与触屏模拟走查归属里程碑 4 统一实测；按约定暂未推送远端。
- 交付：回退标签 `pre-p4-m1-20261129` 指向合并前的 `main`（`42a33fb`）；快进更新本地 `main` 与 `dev`，`promote-seed` 同步 `.bootstrap-runner`。


<a id="20261129-p4-m2-settings-centre"></a>
### [20261129-p4-m2-settings-centre] Phase 4 里程碑 2：统一设置中心（`#/settings/<section>`）、诚实作用域徽章、单浮层协调与通知通道测试接口

- **模型接力分工**：
  - `L1 架构规划`：`claude_sub:claude-fable-5-2@medium`（输出设置中心五分区迁移清单、哈希路由与单浮层协调规格）
  - `L3 批量执行（红灯先行）`：`dsh_opencode` 回退 `agy_sub:gemini-4-hydrogen@high`（编写 `tests/test_notifications_test_api.py` 与 `web/src/components/settings/movedControlsInventory.test.ts` 并确认初始红灯）
  - `L2 核心执行 / 微编排`：`codex_sub:gpt-6.2-sol@max`（后端 `POST /api/notifications/test` 与零密钥泄露回归测试）、`codex_sub:gpt-6.2-astra@xhigh`（前端五分区设置中心、顶栏瘦身、发车卡仅保留当次运行项、`overlay.ts` 单浮层排他协调）
  - `L1 里程碑盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审 + 修复 B1/B2 后复审 `PASS`）
- **核心改动与设计记录**：
  - **后端通知测试（`AC 7`）**：新增唯一后端路由 `POST /api/notifications/test`（`src/vibebaton/web_server.py`），逐通道返回固定白名单状态码与原因码，绝不透传 Webhook URL、掩码或异常文本；全部通道被跳过（如 `configured: false` 且 `channels` 非空）时前端仍逐条展示跳过原因。
  - **诚实作用域标签（`AC 4`）**：`#/settings/project` 中写入仓库 `.baton/baton.toml` 的预算档位与角色默认标 `Project default` / `项目默认`；写入本机 `~/.vibebaton/`（`lineup_profiles.json`、`custom_pricing.json`）的已保存阵容、「下次自动组队」（`panel_auto_team`）与自定义价格按实际落盘位置诚实标 `This device only` / `仅此设备`（不改动后端存储路径，符合 RFC 约束）。
  - **API 密钥只读展示（`AC 7` / Non-Goals）**：按现行 RFC 要求撤除 `GuidedSetupStep` 旧密码框与密钥写入表单，与 `#/settings/providers` 共用 `ProviderTools` 组件，仅展示环境变量名及只读 `Set` / `Not set` 状态与 CLI 诊断检查。
  - **发车卡与蓝图草稿保持（`AC 6`）**：`GuidedLaunchBar` 仅保留本次运行项（团队、精简流程、专家小组手配/恢复），项目预算改为只读摘要并链向 `#/settings/project`；缺工具阻塞发车链向 `#/settings/providers`，关闭设置后原蓝图草稿原封保留。
- **验证门禁与证据**：
  - 变异抽检：后端泄露 URL 变异、`overlay.ts` 单浮层变异、`Notifications.tsx` 通道白名单变异均触发对应单测红灯（`exit=1`）。
  - 串行门禁：`python -m unittest discover -s tests`（1,171 passed, 6 skipped）、`npm --prefix web test`（96 files / 1,162 passed）、`npm --prefix web run typecheck`（0 errors）、`npm --prefix web run build`（通过）。
  - 隔离真浏览器实测：无头 Chrome 跑通 `m2_browser.mjs`（含刷新保持 `#/settings/project`、旧 `localStorage` 键继承、单浮层互斥、失败 Webhook 零泄露及草稿保持），6 张双语浅深色截图存于 `D:\Projects\VibeBaton-evidence\phase4\m2\`。


<a id="20261129-p4-m3-term-lens"></a>
### [20261129-p4-m3-term-lens] Phase 4 里程碑 3：术语透视镜（Term Lens）、受控作用域匹配器、单委托监听与翻转弹层

- **模型接力分工**：
  - `L1 架构规划`：`claude_sub:claude-fable-5-2@medium`（输出 `Term` / `TermScope` / `TermHost` / `TermLensRoot` 架构规格、43 个 `autoMatch` 词条与中文别名候选）
  - `L3 批量执行（红灯先行）`：`dsh_opencode` 回退 `agy_sub:gemini-4-hydrogen@high`（编写 `web/src/components/term/termLens.test.ts` 并确认初始红灯）
  - `L2 微编排 / 核心执行`：`codex_sub:gpt-6.2-astra@xhigh`（实现 `web/src/components/term/*`、受控匹配器与防呆禁区、每屏 8 项与阶段优先分配、单委托监听与视口边缘翻转弹层、`ContextDrawer` 节点类型与端口说明，删除 `GlossaryTerm.*` 与 `findFirstOccurrences`）
  - `L1 里程碑盲审`：`claude_sub:claude-fable-5-2@medium`（异构只读盲审）
- **核心改动**：
  - **两态开关与已知词（`AC 8, 9`）**：新用户默认开启，`Alt+T` 全局快捷键切换（在输入框内自动忽略），记忆开关状态；每屏同一术语仅标首处、最多 8 处且当前阶段术语优先；点「知道了 / Got it」记入本机 `vibebaton.termLens.known` 立即隐藏，「重置我认识的词」一键恢复。
  - **显式绑定与受控作用域（`AC 10`）**：静态文案统一通过 `<Term id="...">` 显式绑定；模型生成文本（任务摘要、决策提问、验收交付摘要）仅在 `<TermScope>` 内匹配标有 `autoMatch: true` 的 43 个专业词条（拉丁词边界 + 经审定的 ≥3 字中文别名，自动遮蔽反引号代码、URL、路径与 7–40 位十六进制 SHA）；按钮、链接、输入框、标签页、日志、代码块、RFC 编辑器与画布节点（`.react-flow__node`）严格零标记，节点类型与连接端口改在 `ContextDrawer`（`RelayNodePanel`）解释。
  - **单委托监听与宿主弹层（`AC 11`）**：`TermLensRoot` 在文档级挂单一委托监听并向最近的 `[data-term-host]`（页面或已打开 `<dialog>`）挂载唯一 `position: fixed` 翻转弹层（不在画布缩放层内）；悬停约 350ms 或聚焦显示一句话释义，点击/点按/回车展开完整卡片与相关词切换，`Escape` 在捕获阶段关闭弹层并归还焦点且不误关外层 `<dialog>`；彻底移除 `GlossaryTerm.{tsx,css,test.ts}` 与 `findFirstOccurrences`。
- **验证门禁与证据**：
  - 变异抽检：`matcher.ts`（`autoMatch` 守卫）、`allocate.ts`（8 项上限）与 `Term.tsx`（禁区拦截）三处变异均触发 `termLens.test.ts` 红灯（`exit=1`）。
  - 串行门禁：`npm --prefix web test`（97 files / 1,171 passed）、`npm --prefix web run typecheck`（0 errors）、`npm --prefix web run build`（通过），Python 全量保持绿灯。
  - 隔离真浏览器实测：无头 Chrome 跑通 `m3_browser.mjs`（验证 `Alt+T` 切换与关闭态术语表检索、350ms 悬停提示、卡片视口内定位、`Escape` 焦点归还与 `<dialog>` 内安全关闭、「知道了」与重置、施工画布零标记及端口说明），双语浅深色截图存于 `D:\Projects\VibeBaton-evidence\phase4\m3\`。


<a id="20261129-p4-m4-walkthroughs-and-docs"></a>
### [20261129-p4-m4-walkthroughs-and-docs] Phase 4 里程碑 4 与整期收尾：全键盘、触屏与 `375px` 窄屏放行走查、`<dialog>` 连续 Escape 修复与双语文档同步

- **模型接力分工**：
  - `L0 总控与真浏览器走查`：`gemini-4-carbon@medium`（编写并执行 `m4_keyboard.mjs` 纯键盘端到端走查与 `m4_touch_narrow.mjs` 触屏/`375px` 窄屏走查，修复走查暴露的问题并同步 `README.md`、`README.zh-CN.md`、`docs/TUTORIAL.md`）
  - `L1 终审盲审`：`claude_sub:claude-opus-5-5@medium`（只读终审）
- **走查发现与修复（`AC 12, 13`）**：
  - **纯键盘连续 `Escape` 可靠关闭对话框（`AC 12`）**：纯键盘走查发现 Chromium `CloseWatcher` 在连续无鼠标激活的场景下（如先按 `Escape` 关掉对话框内的术语卡片、紧接着再按 `Escape` 关对话框，或纯键盘连续开关设置中心）会吞掉第二次 `<dialog>` `cancel` 事件。已在 `SettingsCentre.tsx`、`Modal.tsx` 与 `GlossaryDrawer.tsx` 补齐冒泡阶段 `Escape` `onKeyDown` 兜底（术语卡打开时由 `TermLensRoot` 捕获阶段拦截，不会误关对话框；`GlossaryDrawer` 搜索框非空时优先清空关键词），并补充单测与变异抽检。
  - **窄屏 `375px` 画布可读性优化（`AC 13`）**：`375px` 走查截图显示 `.react-flow__minimap` 在窄屏占去近六成画布宽度；在 `web/src/index.css` `@media (max-width: 40rem)` 下隐藏缩略图，使窄屏接力图与实验室画布清爽可触控，全站各阶段、设置中心五分区、实验室与术语弹层均确认 `scrollWidth <= 375`（零页面横向滚动）。
  - **文档按现状更新**：同步 `README.md`、`README.zh-CN.md` 与 `docs/TUTORIAL.md`（统一设置中心 `#/settings/<section>` 与作用域徽章、`POST /api/notifications/test`、环境变量密钥只读展示及术语透镜 `Alt+T` / 已知词重置说明，测试总数更新为 2,343 项）。
- **整期 15 条验收标准（`AC 1–15`）证据汇总**：
  - `AC 1–3`：`tokensContract.test.ts`（24 项）+ `D:\Projects\VibeBaton-evidence\phase4\m1\`（6 张截图）。
  - `AC 4–7, 14`：`tests/test_notifications_test_api.py`（9 项）+ `movedControlsInventory.test.ts`（23 项）+ `D:\Projects\VibeBaton-evidence\phase4\m2\`（6 张截图）。
  - `AC 8–11`：`termLens.test.ts`（14 项）+ `termIntegration.test.ts`（3 项）+ `D:\Projects\VibeBaton-evidence\phase4\m3\`（4 张截图）。
  - `AC 12, 13, 15`：`m4_keyboard.mjs`（4 张纯键盘焦点截图，含对话框术语卡片与术语表搜索框双重 `Escape` 实测）+ `m4_touch_narrow.mjs`（8 张 `375px` 触屏双语浅深色截图，共 12 张截图存于 `D:\Projects\VibeBaton-evidence\phase4\m4\`）+ 四道串行门禁全绿（Python `1,171 passed, 6 skipped`；Vitest `97 files / 1,172 passed`；`tsc --noEmit` 0 错误；`vite build` 通过）。


<a id="20261129-p4-delivery-push"></a>
### [20261129-p4-delivery-push] 交付 Studio Workbench Phase 4：用户确认后推送 `main`、`dev` 与回退标签

- **执行动作**：经用户确认，将本地已合入的 Studio Workbench Phase 4 全部提交（阶段 0 RFC 换代 + 里程碑 1–4 代码、走查修复、文档同步与施工日志）从本地 `main`、`dev` 及五个阶段回退标签（`pre-p4-rfc-20261129`、`pre-p4-m1-20261129`、`pre-p4-m2-20261129`、`pre-p4-m3-20261129`、`pre-p4-m4-20261129`）一并推送至远端 `origin`，并同步 `.bootstrap-runner`；本条无代码改动。


<a id="20261129-p4-acceptance"></a>
### [20261129-p4-acceptance] 用户确认 Studio Workbench Phase 4 验收通过

- **结论**：用户于 2026-11-29 在会话中确认 Phase 4（字号与状态色令牌、统一设置中心、术语透视镜、键盘/触屏/窄屏走查）验收通过。用户只给了总体结论，没有逐条给出 15 条验收标准的结果；逐条证据见 `20261129-p4-m4-walkthroughs-and-docs`。
- **影响**：方案书界定的一期（Phase 1–4）全部交付并验收。后续进入方案书 8.3 的二期，第一项是 `Ctrl+K` 导航面板。
- **改动文件**：仅 `LOG.md`、`LOG-INDEX.md`；无代码改动，本条未做额外验证。


<a id="20261129-rfc-studio-workbench-p5-draft"></a>
### [20261129-rfc-studio-workbench-p5-draft] 起草 Studio Workbench Phase 5 RFC 草稿：`Ctrl+K` 导航面板

- **目的**：按用户指示起草二期第一份 RFC。草稿在 `docs/RFC_STUDIO_WORKBENCH_P5_DRAFT.md`，**尚未换代**：`.baton/00_RFC.md` 仍是 Phase 4，`AGENTS.md` 未动。
- **命令盘点（路线图要求的前置条件）**：只读核对 `App.tsx`、`HeaderBar.tsx`、`lib/hashRoute.ts`、`lib/overlay.ts`、`settings/Preferences.tsx`、`guided/BottomDock.tsx`、`data/glossary.ts`、`term/termStore.ts` 后收录三类：
  - 导航：蓝图、当前运行的施工与验收、演练场及返回、设置中心五个分区、底坞四个标签、术语表、最近运行列表中的每次运行、收件箱里每个待办。
  - 开关：术语镜、主题、语言、声音、动效、打字机效果，全部是「仅本设备」偏好，写现有存储键。
  - 术语查询：复用 `searchGlossary`，选中后用 `GlossaryDrawer` 已有的 `initialTermId` 打开对应词条。
- **决策与原因**：
  - 面板不发任何请求、不含任何改动运行或项目数据的命令（发车、暂停、恢复、中止、合并、回退、答复决策、保存项目配置、发通知、重置会话、删除），并用源码扫描守住。原因：方案书 8.3 把它界定为「导航、开关、术语查询，不接 AI」；带后果的操作留在原处，有各自的确认流程。
  - 整期不改后端：验收标准写明 `src/`、`tests/` 无改动。
  - 匹配用不区分大小写的子串加人工审过的关键词，前缀优先，其余按固定顺序；不做模糊匹配、不记使用频率。原因：结果可预测，不引入依赖，不新增本机数据。
  - 顶栏新增一个面板按钮，让鼠标和触屏用户也能打开。这改变了 Phase 4「顶栏只保留六项」的清单，需用户知情。
  - 输入法组字期间、确认或决策对话框打开期间，快捷键不生效；其余场合沿用 `lib/overlay.ts` 的单浮层互斥。
  - 放弃的方案：把运行控制放进面板（有误触风险）、每条命令配快捷键、最近使用排序。均列入 Non-Goals。
  - 文件与标题沿用 Phase 编号（Phase 5），方案书里它属于「二期」第一项。
- **验证情况**：已验证：`rfc_checker.check_rfc_readiness` 评分 100，无缺失章节、无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 14 条。未验证：没有用真实规划模型做规划调用；`Ctrl+K` 在 Chromium 里能否被页面先于浏览器截获，留到施工时实测；工期未估。
- **提交**：未提交。



<a id="20261129-rfc-studio-workbench-p5"></a>
### [20261129-rfc-studio-workbench-p5] 新 RFC 立项：Studio Workbench Phase 5（`Ctrl+K` 导航面板）；Phase 4 RFC 归档

- **目的**：用户看过草稿后回复「确认并换代」，把 `Ctrl+K` 导航面板的 RFC 立为现行 RFC。草稿里的四个取舍（不放改动运行或项目的命令、顶栏新增面板按钮、子串加关键词匹配、沿用 Phase 5 编号）用户未提异议，按草稿立项。
- **改动文件**：
  - `.baton/00_RFC.md`：换成《VibeBaton Studio Workbench, Phase 5: Ctrl+K Navigation Palette》，内容与草稿一致，换行统一为 CRLF。
  - `docs/RFC_STUDIO_WORKBENCH_P4.md`（新）：Phase 4 RFC 原样归档，开头加一行归档说明，其余与换代前工作区里的文件逐字节相同。
  - `docs/RFC_STUDIO_WORKBENCH_P5_DRAFT.md`：已删除（从未提交）。
  - `AGENTS.md`：现行 RFC 改为 Phase 5，历史设计加上 Phase 4 归档。
- **验证情况**：已验证：写入后的 `.baton/00_RFC.md` 就绪检查评分 100，无缺失章节、无警告，取到四条验证命令，解析出 14 条验收标准；归档文件去掉说明行后与换代前的工作区文件逐字节相同，与 `HEAD` 版本只差换行符（仓库内为 LF，工作区为 CRLF）；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 通过。未验证：没有重跑全量测试（没有代码改动）；没有用真实规划模型做规划调用；工期未估。
- **状态**：RFC 已立项，未施工，未提交。提交、合并、推送和开工都需用户另行同意。


<a id="20261129-p5-m1-palette-shell"></a>
### [20261129-p5-m1-palette-shell] Phase 5 里程碑 1：`Ctrl+K` 导航面板外壳、静态导航与 6 项设备开关

- **模型接力分工**：
  - `L1 架构契约预检`：`claude_sub:claude-fable-5-2@medium`（盘点 21 条静态命令可用性谓词、`overlay.ts` 单浮层与设置中心并存机制、确认框守卫与源码禁区清单）
  - `L3 批量执行（先红单测）`：`dsh_opencode` 180 秒超时后自动回退 `agy_sub:gemini-4-hydrogen@high`（产出 `web/src/components/palette/palette.test.ts` 并确认初始红灯）
  - `L2 核心执行 / 微编排`：`codex_sub:gpt-6.2-sol@max`（实现 `web/src/components/palette/*`、`typewriterStore.ts`、`BottomDock` 桥接与双语词条）、`codex_sub:gpt-6.2-astra@xhigh`（接入 `App.tsx` 捕获监听、`HeaderBar` 按钮、确认面 `data-confirm-open` 守卫与 `<App />` 集成测试）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium` 三轮只读挑刺盲审（修复 Lab `ImportTransferModal` 确认守卫与全站确认面清单单测、面板内部非输入框点击保持 `combobox` 焦点、已关闭 `GlossaryDrawer` 与模态 `SettingsCentre` 下的 `Escape` 焦点归还回退链，以及消除 `typewriterStore` 循环引用），终轮复审确认无阻塞项（**PASS**）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（执行 3 处关键不变量变异抽检、四道串行全量门禁与隔离无头 Chrome 走查后本地快进合入）
- **改动要点与设计记录**：
  - **单一注册表与可用性边界（`AC 4, 6, 10`）**：`web/src/components/palette/{registry.ts,matcher.ts,shortcut.ts,CommandPalette.tsx,CommandPalette.css,index.ts}` 收录 15 条导航与 6 条仅此设备开关，完全通过外部注入上下文和处理器工作，`palette/` 目录零网络请求、零存储直写、零项目或运行写操作；`nav.blueprint` 仅在无跟随运行时列出，`nav.build` 与 `nav.signoff` 按跟随运行当前真实阶段互斥列出（与工作台路由规范化规则严格一致）。
  - **全局快捷键、确认框守卫与单浮层互斥（`AC 1, 2, 3, 9, 11`）**：`App.tsx` 在捕获阶段处理 `Ctrl+K` / `Cmd+K`（支持输入框内呼出，跳过 IME 组字态及 `data-confirm-open="true"` 确认/决策对话框，保留非模态侧栏决策页快捷键可用）；复用 `overlay.ts` 实现单浮层互斥，在 `SettingsCentre` 之上打开时保持设置中心常驻并通过 `closeTermLensPopover()` 收起内部术语卡片；`HeaderBar` 新增带快捷键徽标的面板入口，在 `<= 40rem` 窄屏仅展示图标；面板根节点设 `data-term-skip="true"` 且样式全部复用 Phase 4 令牌。
  - **偏好即时双向同步（`AC 6`）**：新增 `web/src/components/guided/typewriterStore.ts` 统一管理 `vibebaton.guided.typewriter`，使蓝图页、设置中心 `Preferences` 与面板六项设备开关共享同一组浏览器存储键并即时同步。
- **验证与交付**：
  - 变异抽检：`matcher.ts`（前缀优先反转）、`shortcut.ts`（确认框拦截旁路）、`registry.ts`（混入禁用调用词）三处变异均被 `palette.test.ts` 红灯拦截（`exit=1`）。
  - 四道串行全量门禁：`git diff HEAD --stat -- src tests web/package-lock.json` 为空；`python -m unittest discover -s tests`（1,171 passed, 6 skipped）；`npm --prefix web test`（98 files / 1,194 passed）；`npm --prefix web run typecheck`（0 errors）；`npm --prefix web run build`（通过）。
  - 隔离真浏览器实测：无头 Chrome（CDP `rawKeyDown` 真实发送 `Ctrl+K`）跑通 `m1_browser.mjs`（确认页面先于 Chromium 地址栏截获 `Ctrl+K`、蓝图输入框 `Escape` 焦点归还、设置中心叠加呼出、主题/语言切换、Lab 往返及 `375px` 窄屏 `scrollWidth <= 375` 零横向溢出，控制台 0 报错），4 张截图存于 `D:\Projects\VibeBaton-evidence\phase5\m1\`。
  - 交付：回退标签 `pre-p5-m1-20261129` 指向 `3d5e383`；提交分支 `feat/p5-m1-palette-shell` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261129-p5-m2-dynamic-groups"></a>
### [20261129-p5-m2-dynamic-groups] Phase 5 里程碑 2：运行列表、收件箱待办与双语术语查询

- **模型接力分工**：
  - `L1 架构契约预检`：`claude_sub:claude-fable-5-2@medium`（核定 `inbox`/`runs`/`terms` 动态注册契约、离线隐藏条件、上限与诚实状态文案边界）
  - `L3 批量执行（先红单测）`：`dsh_opencode` 超时后自动回退 `agy_sub:gemini-4-hydrogen@high`（在 `web/src/components/palette/palette.test.ts` 追加套件 9、10、11 并确认初始红灯）
  - `L2 核心执行`：`codex_sub:gpt-6.2-astra@xhigh`（实现 `registry.ts`、`matcher.ts`、`CommandPalette.tsx`、`CommandPalette.css`、`App.tsx` 动态条目及 `GlossaryDrawer` `initialTermId` 联动）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium` 两轮只读盲审（修复宽泛查询下的重复分组标题、保留 `searchGlossary` 精确别名排序优先级、活跃界面语言优先检索、无指定词条时重置 `GlossaryDrawer` 默认项、查看其他运行时已暂停跟随运行的 `signoff` 阶段保持以及收件箱未知类型回退），终轮复审确认无阻塞项（**PASS**）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（完成 3 项变异抽检、四道串行全量门禁与隔离无头 Chrome 走查后本地快进合入）
- **改动要点与取舍记录**：
  - **收件箱待办与最近运行导航（`AC 5, 10`）**：`buildPaletteCommands` 在连接本机服务（`serverConnected === true`）时由已有内存态生成 `inbox.<id>` 与 `run.<id>`，离线/演示模式不列出；运行行使用等宽字体展示运行 ID 与记录状态文本（无无字状态色、无未经回执的 `--status-passed` 绿色）；跳转哈希与顶栏 `DecisionInbox` 及 `RunHistorySelect` 严格一致，绝不直接调用任何变更运行状态的接口；空查询及过滤结果中 `runs` 均最多展示 8 条（先匹配再截断，输入更早运行 ID 仍可命中）。
  - **双语及别名术语查询（`AC 7, 8`）**：`buildTermCommands` 仅在非空查询时调用 `searchGlossary` 合并当前语言与另一语言的匹配（含别名），最多展示 8 条，不受术语透镜开关或「我认识的词」隐藏状态影响；选中词条后关闭面板并通过 `GlossaryDrawer` 的 `initialTermId` 直接定位到对应词条（从 `nav.glossary` 打开时则重置为默认首词条）。
  - **分组连续性与前缀排序取舍（`AC 8`）**：为保证任意查询下每个分组最多只渲染一次分组标题，`matcher.ts` 采用「含前缀匹配的分组整体排在仅含子串/关键词匹配的分组之前，组内非术语项前缀排前，术语组保持 `searchGlossary` 相关度顺序」的规则。
- **验证与交付**：
  - 变异抽检：`registry.ts`（`PALETTE_LIST_CAP` 上限篡改、`serverConnected` 离线守卫旁路）与 `matcher.ts`（术语精确别名排序破坏）三处变异均被 `palette.test.ts` 红灯拦截（`exit=1`）。
  - 四道串行全量门禁：`git diff HEAD --stat -- src tests web/package-lock.json` 为空；`python -m unittest discover -s tests`（1,171 passed, 6 skipped）；`npm --prefix web test`（98 files / 1,204 passed）；`npm --prefix web run typecheck`（0 errors）；`npm --prefix web run build`（通过）。
  - 隔离真浏览器实测：在预置 12 条 SQLite 运行（含 `READY_FOR_FINAL_GATE` 与 `WAITING_HUMAN` 收件箱条目）的无头 Chrome 环境中跑通 `m2_browser.mjs`（确认收件箱置顶、最近运行截断 8 条且输入深层运行 ID 可检索、跳转终审页不改运行状态、关闭术语透镜且词条标为已掌握时仍可按英文别名 `task map` 与中文名 `里程碑` 查词并直达 `GlossaryDrawer` 对应词条，控制台 0 报错），4 张截图存于 `D:\Projects\VibeBaton-evidence\phase5\m2\`。
  - 交付：回退标签 `pre-p5-m2-20261129` 指向 `9282ac0`；提交分支 `feat/p5-m2-dynamic-groups` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261129-p5-m3-walkthroughs-and-docs"></a>
### [20261129-p5-m3-walkthroughs-and-docs] Phase 5 里程碑 3 与整期收尾：放行走查、文档同步与 14 条验收标准落账

- **模型接力分工**：
  - `L0 总控、真浏览器走查与全量门禁`：`gemini-4-carbon@medium`（编写并执行隔离无头 Chrome 下的 `m3_keyboard.mjs` 纯键盘零点击旅程与 `m3_touch_narrow.mjs` `375px` 触屏双语浅深色走查，修复跨阶段焦点归属，更新双语 README 与教程并串行复跑四道门禁）
  - `L1 终审独立盲审`：`claude_sub:claude-opus-5-5@medium` 两轮全量盲审（首轮要求核实全仓其余弹窗与设置分区是否存在未标记的确认面；经逐文件清点 `GuidedSignOffPanel`、`ProjectDefaults`、`ProjectLineups` 及全部 `*Modal*.tsx` 后复审通过 **PASS**，0 阻塞项）
- **走查发现、修复与核查记录**：
  - **跨阶段导航焦点锚定修复（`AC 12`）**：纯键盘走查实测发现，当焦点位于蓝图输入框（`textarea.guided-brainstorm__input`）时按 `Ctrl+K` 跳往某次运行的终审页，旧阶段在路由生效后异步卸载会导致浏览器将 `document.activeElement` 落回 `document.body`。已在 `CommandPalette.tsx` 区分关闭方式：`Escape`/`Ctrl+K`/遮罩关闭及 `switches` 命令恢复原焦点；`dock.*` 命令聚焦对应底坞标签按钮；`settings.*`、`nav.glossary` 与 `terms` 交由目标对话框接管焦点；跨阶段/运行导航命令（`nav.blueprint`/`nav.build`/`nav.signoff`/`nav.lab`/`nav.workbench`/`inbox.*`/`run.*`）将焦点锚定到顶栏常驻面板按钮（`button[data-palette-trigger="true"]`），并新增挂载级回归单测。
  - **全仓确认面清点核实（`AC 3`）**：逐一核对全仓 `*.tsx`：`GuidedSignOffPanel.tsx` 的 `Approve & Merge` 无二次确认弹窗，其回退确认由 `LineageTimeMachine.tsx`（已带 `data-confirm-open="true"`）承载，第 894 行 `guided-sign-off__confirm` 仅为 `MERGE_NOT_HEAD` 后的只读复制命令提示框，返工输入区 `reviseOpen` 为文本输入区（按 `AC 1` 保留 `Ctrl+K` 可用）；`ProjectDefaults.tsx` 与 `ProjectLineups.tsx` 均无确认对话框；`GuidedDecisionDrawer.tsx` 作为非模态侧栏按 `AC 3` 故意不标 `data-confirm-open` 以保持 `Ctrl+K` 可用；其余 `GuidedLaunchBar`、`GuidedWorkbench`（3 处停止/重置确认）、`GuidedDecisionModal`、`InstallConfirmPopover`、`DataSection` 与 `ImportTransferModal` 均已标注并由 `palette.test.ts` 源码扫描守卫。
  - **双语文档按现状更新（`AC 14`）**：同步更新 `README.md`、`README.zh-CN.md` 与 `docs/TUTORIAL.md` 中的 `Ctrl+K` / `Cmd+K` 导航面板、双语/别名查词说明及全仓实测数量徽章（`2,376` = `1,205 UI + 1,171 Py`）。
- **Phase 5 全部 14 条验收标准（`AC 1–14`）逐条证据**：
  1. **`AC 1`（键盘呼出、关闭与输入框焦点归还）**：`palette.test.ts` 套件 4、6、App 集成测试 + 无头 Chrome `m1_browser.mjs` 与 `m3_keyboard.mjs` 通过 CDP `Input.dispatchKeyEvent` 真实发送 `Ctrl+K`，证实 Chromium 下页面先于浏览器地址栏捕获快捷键，文本框呼出后按 `Escape` 焦点回到同一输入框且草稿不变。
  2. **`AC 2`（鼠标与触屏呼出及窄屏纯图标顶栏入口）**：`HeaderBar.tsx` / `HeaderBar.css` + `m3_touch_narrow.mjs`（`375x812` 触屏模拟，实测 `<= 40rem` 下文字与快捷键徽标隐藏、仅展示图标，触屏轻点正常呼出面板）。
  3. **`AC 3`（单浮层互斥与确认/决策对话框守卫）**：`App.tsx`、`CommandPalette.tsx`、`shortcut.ts` + `palette.test.ts` 套件 4、7、8（确认打开面板收起其他浮层、打开其他浮层收起面板、设置中心之上叠加打开并收起内部术语卡、确认/决策弹窗激活及 IME 组字期间拦截 `Ctrl+K`、非模态侧栏决策页保持 `Ctrl+K` 可用）。
  4. **`AC 4`（静态导航与顶栏/侧栏路由一致性）**：`registry.ts` + `palette.test.ts` 套件 1、2、App 集成测试 + `m1_browser.mjs`（覆盖蓝图、跟随运行当前施工/验收阶段、工作流实验室往返、设置中心五分区、底坞四标签页与术语表抽屉，目标不存在时不列出）。
  5. **`AC 5`（最近运行与收件箱待办）**：`registry.ts`、`CommandPalette.tsx` + `palette.test.ts` 套件 9、11 + `m2_browser.mjs`（收件箱置顶、运行上限 8 条、离线/演示模式隐藏、等宽运行 ID + 记录状态文本、零 `--status-passed` 无回执绿色，跳转路由与 `DecisionInbox` / `RunHistorySelect` 完全一致）。
  6. **`AC 6`（6 项仅此设备开关即时双向同步）**：`registry.ts`、`typewriterStore.ts`、`Preferences.tsx` + `palette.test.ts` 套件 7 + `m1_browser.mjs` / `m3_touch_narrow.mjs`（覆盖术语透镜、主题、语言、音效、动效与打字效果，显示当前值且与设置中心 `Preferences` 共享同一存储键即时同步）。
  7. **`AC 7`（双语及别名术语查询）**：`registry.ts`（`buildTermCommands` 复用 `searchGlossary`）+ `palette.test.ts` 套件 10、11 + `m2_browser.mjs` / `m3_keyboard.mjs`（支持中英文名与别名如 `task map`、`里程碑`，上限 8 条，关闭术语透镜且词条已标为认识时照常可查，回车关闭面板并在 `GlossaryDrawer` 直接打开该词条）。
  8. **`AC 8`（可预测匹配、前缀优先与空结果提示）**：`matcher.ts` + `palette.test.ts` 套件 3、10、11（大小写不敏感子串与审定关键词匹配；含前缀匹配的分组整体靠前且组内前缀排前以保证每组标题连续唯一，术语组保留 `searchGlossary` 精确别名相关度顺序；无命中时显示本地化空状态文案）。
  9. **`AC 9`（面板内部零术语透镜打标）**：`CommandPalette.tsx` 根节点 `data-term-skip="true"` + `palette.test.ts` 套件 6 + `m1_browser.mjs`（开启术语透镜时实测 `.term-mark` 数量为 `0`）。
  10. **`AC 10`（零网络请求与零变更类操作）**：`palette.test.ts` 套件 8 静态源码扫描守卫（`web/src/components/palette/` 零 `fetch`/`XMLHttpRequest`/`EventSource`/`WebSocket`/`BatonApiClient`/`runStore`/浏览器存储直写，零启动/暂停/恢复/中止/合并/回退/答复决策/保存项目配置/发通知/重置会话/删除命令）。
  11. **`AC 11`（复用 Phase 4 排版与色彩令牌）**：`CommandPalette.css` + `tokensContract.test.ts`（24 项全绿）+ `palette.test.ts` 套件 6 ARIA `combobox`/`listbox`/`option` 结构断言。
  12. **`AC 12`（纯键盘零点击完整旅程）**：`m3_keyboard.mjs` 在隔离无头 Chrome 中全程禁用鼠标点击跑通「`Ctrl+K` 打开面板 → 跳到运行终审页 → `Ctrl+K` 切换主题 → `Ctrl+K` 打开设置通知分区 → `Ctrl+K` 查询术语并定位打开术语表」，每一步均校验可见焦点（5 张截图存于 `D:\Projects\VibeBaton-evidence\phase5\m3\01..05-*.png`）。
  13. **`AC 13`（`375px` 窄屏与触屏双语浅深色走查）**：`m3_touch_narrow.mjs` 在 `375x812` 触屏模拟下走通工作台（蓝图、施工、验收）、工作流实验室与设置中心的浅色/深色及中/英文组合，全部断言 `document.documentElement.scrollWidth <= 375` 且控制台 0 报错（5 张截图存于 `D:\Projects\VibeBaton-evidence\phase5\m3\06..10-*.png`）。
  14. **`AC 14`（零后端改动、四道门禁全绿与文档同步）**：`git diff pre-p5-m1-20261129 --stat -- src tests web/package-lock.json` 为空；四道串行门禁全绿（Python `1,171 passed, 6 skipped`；Vitest `98 files / 1,205 passed`；`tsc --noEmit` 0 错误；`vite build` 通过）；`README.md`、`README.zh-CN.md`、`docs/TUTORIAL.md` 已同步。
- **交付状态**：回退标签 `pre-p5-m3-20261129` 指向 `08ef916`；提交分支 `feat/p5-m3-walkthroughs-and-docs` 并快进更新本地 `main` 与 `dev`，切回 `main`，未推送远端 `origin`（待用户终验确认）。


<a id="20261129-p5-delivery-push"></a>
### [20261129-p5-delivery-push] 交付 Studio Workbench Phase 5：用户确认后推送 `main`、`dev` 与回退标签

- **执行动作**：经用户确认，将本地已合入的 Studio Workbench Phase 5 全部提交（阶段 0 RFC 换代 + 里程碑 1–3 代码、走查焦点修复、双语文档同步与施工日志）从本地 `main`、`dev` 及三个阶段回退标签（`pre-p5-m1-20261129`、`pre-p5-m2-20261129`、`pre-p5-m3-20261129`）一并推送至远端 `origin`，并同步 `.bootstrap-runner`；本条无代码改动。


<a id="20261130-rfc-studio-workbench-p6-draft"></a>
### [20261130-rfc-studio-workbench-p6-draft] 起草 Studio Workbench Phase 6 RFC 草稿：隔夜晨报

- **目的**：用户告知 Phase 5 已完成并推送（`main` = `origin/main` = `4453b02`，已核对），要求起草下一份 RFC。按路线图下一项是隔夜晨报。草稿在 `docs/RFC_STUDIO_WORKBENCH_P6_DRAFT.md`，**尚未换代**：`.baton/00_RFC.md` 仍是 Phase 5，`AGENTS.md` 未动。用户本轮只说 Phase 5 已完成推送，没有明说验收通过；换代前需确认。
- **前置条件核实（方案书假设 6，只读核对）**：
  - 「后端能补取超过 200 条的历史事件」：成立。`web_server.py` 的运行快照用 `store.get_events(run_id, limit=-1)` 返回全部事件；200 条上限只在前端 `web/src/state/runStore.ts` 的 `LIVE_EVENT_LIMIT`。`events.id` 是自增主键，可作稳定游标。
  - 「能保存阅读游标」：不成立，现无任何游标存储。现有可比照的用户级存储是 `dismissed_alerts.json`（与凭据文件同目录，上限 50 条）。
  - `docs/STUDIO_MASTER_PLAN.md` 的假设 6 本轮未改，草稿把更新它列入里程碑 3。
- **决策与原因**：
  - 精确性靠服务端摘要，不靠把更多事件装进页面：时间线继续只留最近 200 条。原因：改动最小，且摘要可在后端用数据库直接对账。
  - 游标存用户级文件（与 `dismissed_alerts.json` 并列，按工作区），不进 SQLite、不进项目、不写运行事件。原因：硬性约束不改表结构；「看过」不应改变运行历史。放弃的方案：存浏览器本地存储（服务端算不了摘要，且浏览器与桌面壳各记各的）。
  - 游标只在两种情况下前移：页面隐藏或关闭（记为「离开」），以及用户点「标为已读」。浏览器不上传事件 ID，由服务端自己取最新 ID。原因：定义清楚、可验证；页面异常关闭时游标偏旧，晨报只会多报并写明起算时刻，不会漏报。
  - 晨报不自动弹出，只在收件箱按钮上加带文字的标记，入口是收件箱和 `Ctrl+K` 面板的一条导航命令。原因：方案书否决常驻面板，且要求界面安静。
  - 晨报不显示费用、不含任何改动运行的控件、不调模型；未识别的事件类型计入「其他事件」，不静默丢弃。
  - 后端新增限定为两个接口、一个纯函数、一个游标文件，至多一个只读查询。
- **验证情况**：已验证：`rfc_checker.check_rfc_readiness` 评分 100，无缺失章节、无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 16 条。未验证：没有用真实规划模型做规划调用；页面关闭时「离开」请求在 Chromium 和桌面壳里是否可靠送达，留到施工时实测；引擎实际写入的事件类型只对照了前端 `liveEvents.ts` 的标签表，没有逐一对照引擎代码；工期未估。
- **附带发现（未处理）**：`LOG.md` 现在混有 LF 与 CRLF 两种换行（1,553 行中 55 行是 LF，来自 Phase 5 施工期间的条目）。旧条目按只追加规则未改，本条按 CRLF 追加。
- **提交**：未提交。



<a id="20261130-rfc-studio-workbench-p6"></a>
### [20261130-rfc-studio-workbench-p6] 用户确认 Phase 5 验收通过；新 RFC 立项：Studio Workbench Phase 6（隔夜晨报）；Phase 5 RFC 归档

- **目的**：我在上一轮问的是「Phase 5 验收通过、草稿确认后换代吗」，用户回复「确认并换代」。据此记为 Phase 5 验收通过（只有总体结论，逐条证据见 `20261129-p5-m3-walkthroughs-and-docs`），并把隔夜晨报的 RFC 立为现行 RFC。草稿里的四个取舍（游标存用户级文件、只在离开页面或标为已读时前移、晨报不自动弹出、不显示费用且不含改动运行的控件）用户未提异议，按草稿立项。
- **改动文件**：
  - `.baton/00_RFC.md`：换成《VibeBaton Studio Workbench, Phase 6: Overnight Briefing》，内容与草稿一致，换行统一为 CRLF。
  - `docs/RFC_STUDIO_WORKBENCH_P5.md`（新）：Phase 5 RFC 原样归档，开头加一行归档说明，其余与换代前工作区里的文件逐字节相同。
  - `docs/RFC_STUDIO_WORKBENCH_P6_DRAFT.md`：已删除（从未提交）。
  - `AGENTS.md`：现行 RFC 改为 Phase 6，历史设计加上 Phase 5 归档。
- **验证情况**：已验证：写入后的 `.baton/00_RFC.md` 就绪检查评分 100，无缺失章节、无警告，取到四条验证命令，解析出 16 条验收标准；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 通过。未验证：没有重跑全量测试（没有代码改动）；没有用真实规划模型做规划调用；工期未估。
- **状态**：RFC 已立项，未施工，未提交。提交、合并、推送和开工都需用户另行同意。


<a id="20261130-p6-m1-server-briefing"></a>
### [20261130-p6-m1-server-briefing] Phase 6 里程碑 1：服务端阅读游标与确定性隔夜晨报摘要

- **模型接力分工**：
  - `L1 架构契约预检`：`claude_sub:claude-fable-5-2@medium`（只读核查全仓事件 `kind` 实际落库映射、单只读查询约束、`briefing_cursors.json` 键集合纯度与 HTTP 接口契约）
  - `L3 批量执行（先红单测）`：`agy_sub:gemini-4-hydrogen@high`（产出 `tests/test_briefing_api.py` 共 14 项单测与 HTTP 集成测试，确认初始红灯 `failures=6, errors=8`）
  - `L2 核心执行`：`codex_sub:gpt-5.6-sol@max`（因当前账号目录 `gpt-6.2-sol` 不可用按目录切换；实现 `db.py`、`report.py`、`web_server.py`）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；顺手合入全量标已读保留超前单运行游标与 `message` 字符串兜底两项非阻塞建议）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（执行 3 处关键不变量变异抽检与四道串行全量门禁后本地快进合入）
- **改动要点与取舍记录**：
  - **单只读查询辅助（`AC 2, 15`）**：`src/vibebaton/db.py` 新增唯一只读辅助方法 `StateStore.get_events_after(after_id, run_ids=None)`，按 `id ASC` 返回游标后全量事件（无 200 条上限），不改 SQLite 表结构与 `schemas.py`。
  - **纯函数精确摘要（`AC 2, 3, 4, 5, 11, 12`）**：`src/vibebaton/report.py` 新增 `derive_briefing(store, cursor, limit=20, now=None)`，与 `derive_inbox` 共享最近运行窗口与待办项，将游标后每条事件精确归入 13 个互斥计数分组（含 `final_gate_approved` 计入 `run_completed`、`category == "failed"` 的 `human_attention_required` 计入 `run_failed`、`type(exit_code) is int` 严格布尔防呆门禁回执及未知/畸形事件归入 `other`），按时间升序截取前 20 条重要事件并附真实总数 `notable_total`，零模型调用、零费用/Token 字段。
  - **用户级原子游标与双接口（`AC 1, 6, 7, 8`）**：`src/vibebaton/web_server.py` 在 `dismissed_alerts.json` 同目录维护 `briefing_cursors.json`（仅保存工作区路径、运行 ID、事件 ID 与时间戳，50×50 容量上限，临时文件 `fsync` + `os.replace` 原子落盘，缺失/损坏文件按无游标返回 `200`）；新增 `GET /api/briefing` 与 `POST /api/briefing/seen`（服务端自行读取 `MAX(id)`，拒绝浏览器传入 `event_id`/`at`，支持空请求体 `sendBeacon` 离开记录与单运行/全量已读且游标永不回退，零事件写入、零运行改动）。
- **验证与交付**：
  - 变异抽检：`report.py`（门禁回执 `bool` 类型守卫旁路、200 条截断篡改）与 `web_server.py`（放行客户端 `event_id` 参数）三处变异均触发 `tests.test_briefing_api` 红灯（`exit=1`）。
  - 四道串行全量门禁：`git diff HEAD --stat -- src/vibebaton/schemas.py web/package-lock.json` 为空；`python -m unittest discover -s tests`（1,185 passed, 6 skipped）；`npm --prefix web test`（98 files / 1,205 passed）；`npm --prefix web run typecheck`（0 errors）；`npm --prefix web run build`（通过）。
  - 交付：回退标签 `pre-p6-m1-20261130` 指向 `2eddfda`；提交分支 `feat/p6-m1-server-briefing` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p6-m2-briefing-view"></a>
### [20261130-p6-m2-briefing-view] Phase 6 里程碑 2：Studio 隔夜晨报对话框、收件箱入口标记、`Ctrl+K` 命令与页面离开记录

- **模型接力分工**：
  - `L1 架构契约预检`：`claude_sub:claude-fable-5-2@medium`（核定 Phase 4 `Badge` 状态令牌白名单复用、单浮层协调、焦点回退链、`palette.test.ts` 21→22 静态清单窄改与 14 项测试矩阵）
  - `L3 批量执行（先红单测）`：`dsh_opencode` 150 秒超时后自动回退 `agy_sub:gemini-4-hydrogen@high`（产出 `web/src/components/guided/OvernightBriefingDialog.test.ts` 共 13 项单测与挂载集成测试，确认初始红灯）
  - `L2 核心执行`：`codex_sub:gpt-5.6-sol@max`（实现 `client.ts`、`OvernightBriefingDialog.tsx`、`BriefingRunBlock.tsx`、`OvernightBriefingDialog.css`、`DecisionInbox.{tsx,css}`、`palette/registry.ts`、`messages.ts` 与 `App.tsx`）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；采纳其非阻塞建议还原 `liveEvents.ts` 保持时间线零改动，并优化从收件箱打开晨报后按 `Escape` 将焦点归还收件箱触发按钮）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（移除 `App.tsx` 多余测试边界并补齐单测 `LabHost` 桩，执行 3 处关键不变量变异抽检与门禁后本地快进合入）
- **改动要点与设计记录**：
  - **离开记录与去重（`AC 1, 9`）**：`web/src/api/client.ts` 新增 `getBriefing`、`markBriefingSeen` 与 `recordBriefingLeave`（`POST /api/briefing/seen`，`keepalive: true` 且无请求体/无额外头，免预检存活过页面关闭）；`App.tsx` 仅在连接本机服务（`mode === 'local'`）时监听 `visibilitychange`（`hidden`）与 `pagehide`，每次隐藏周期锁存只发 1 次请求，回到可见时复位并刷新摘要。
  - **「离开期间」对话框与运行块（`AC 3, 4, 6, 7, 9, 11, 12`）**：新增 `OvernightBriefingDialog.tsx`、`BriefingRunBlock.tsx` 与 `OvernightBriefingDialog.css`；原生 `<dialog>` 设 `data-term-skip="true"`（无 `Term`/`TermScope` 自动匹配、无 `data-confirm-open` 以保持 `Ctrl+K` 可用），接入 `useExclusiveOverlay('briefing')` 单浮层互斥，区分 `loading`、`no-cursor`、`empty`、`digest` 四态；逐块展示状态、13 项互斥计数（0 如实显示为 `0`，未知事件归于「其他事件 / Other events」）、时间序最多 20 条重要事件（超出写明真实总数）与收件箱待办；状态色全部复用 Phase 4 `<Badge>` 令牌（绿色仅限 `gate_passed > 0`，`COMPLETED` 无门禁回执零绿色，零费用字段，零运行控制或决策提交按钮）。
  - **收件箱标记与 `Ctrl+K` 命令（`AC 9, 10, 13`）**：`DecisionInbox` 在 `has_attention` 为真时于按钮渲染带文字标记「离开期间 / Since you left」并在弹层提供入口；`palette/registry.ts` 新增 `nav.briefing`（离线自动隐藏，`palette/` 目录保持零网络与零存储调用，`palette.test.ts` 静态清单同步更新为 22 条）。
- **验证与交付**：
  - 变异抽检：`BriefingRunBlock.tsx`（`COMPLETED` 伪造 `passed` 绿色）、`App.tsx`（移除离开去重锁存）与 `OvernightBriefingDialog.tsx`（移除 `data-term-skip`）三处变异均被 `OvernightBriefingDialog.test.ts` 红灯拦截（`exit=1`）。
  - 门禁：`git diff HEAD --stat -- src tests web/package-lock.json` 为空；`tests.test_briefing_api` + `tests.test_stdlib_only`（16 passed）；`npm --prefix web test`（99 files / 1,218 passed）；`npm --prefix web run typecheck`（0 errors）；`npm --prefix web run build`（通过）。
  - 交付：回退标签 `pre-p6-m2-20261130` 指向 `35101bd`；提交分支 `feat/p6-m2-briefing-view` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p6-m3-walkthroughs-and-docs"></a>
### [20261130-p6-m3-walkthroughs-and-docs] Phase 6 里程碑 3 与整期收尾：真浏览器放行走查、无模型文本加固、双语文档与假设 6 落账

- **模型接力分工**：
  - `L0 总控、真服务/真守护进程/无头 Chrome 走查与全量门禁`：`gemini-4-carbon@medium`（搭建隔离临时仓库与独立用户态目录，驱动真实 `VibeBatonWebServer` + 独立守护进程跑出 244 条事件并与 SQLite 直接对账，执行纯键盘零点击及 `375px` 触屏双语浅深色走查，修复走查与终审发现的细节，更新双语 README、教程及方案书假设 6）
  - `L1 终审独立盲审`：`claude_sub:claude-opus-5-5@medium` 两轮全量只读盲审（首轮指出 `milestone_rejected` 事件 `message` 含评审模型 `verdict.summary` 原文、`web_server.py` 存在 `db.py` 之外的 `MAX(id)` SQL 以及尚未追加 M3 日志；已全部修复后送复审确认 **PASS**，0 阻塞项）
- **走查与盲审发现及修复记录**：
  - **严格剔除模型生成文本（`AC 12`）**：`derive_briefing` 对 `milestone_rejected` 及非 `engine`/`human` 角色写入的重点事件统一清空 `message`（仅保留类型标签、时间、里程碑/任务 ID 与退出码），`BriefingRunBlock.tsx` 在空 `message` 时不渲染占位文案，确保晨报摘要零模型生成语句；并在 `tests/test_briefing_api.py` 补齐断言。
  - **收口唯一事件查询辅助（`Constraints`）**：移除 `web_server.py` `_post_briefing_seen` 中的内联 `SELECT COALESCE(MAX(id), 0)`，统一复用 `db.py` 唯一只读辅助方法 `store.get_events_after(after_id)` 获取最新事件 ID，并清理单运行排序中的冗余布尔元组项。
  - **中文事件原文与待终审摘要展示打磨（`AC 14`）**：首轮走查截图目视发现中文界面下英文门禁回执原文被占位词折叠、待终审等待项摘要未走本地化；已在 `BriefingRunBlock.tsx` 直接展示非模型回执详情并接入既有的 `localizeFinalGateSummary`。
  - **文档与方案书假设 6 同步（Milestone 3）**：同步更新 `README.md`、`README.zh-CN.md`（含 `GET /api/briefing`、`POST /api/briefing/seen` 说明及实测徽章 `2,403` = `1,218 UI + 1,185 Py`）、`docs/TUTORIAL.md` 与 `docs/STUDIO_MASTER_PLAN.md` 第 12.3 节假设 6 核实结论。
- **Phase 6 全部 16 条验收标准（`AC 1–16`）逐条证据**：
  1. **`AC 1`（隐藏/关闭页面记录游标，重开展示起算日期时间）**：`App.tsx`、`client.ts` + `OvernightBriefingDialog.test.ts`（`visibilitychange(hidden)` 与 `pagehide` 去重断言）+ 无头 Chrome `m3_walkthrough.mjs`（实测关闭标签页触发 `keepalive` `POST /api/briefing/seen` 落盘 `briefing_cursors.json`，重开显示本地化起算日期时间）。
  2. **`AC 2`（超 200 条事件精确计数与首尾时间对账）**：`tests/test_briefing_api.py`（>265 条事件 13 组全量对账）+ `run_m3_walkthrough.py`（真实守护进程 28 任务跑出 244 条事件，总数、关键分组及首尾 ID/时间与 SQLite 直接查询一致）。
  3. **`AC 3`（13 个互斥分组覆盖全部事件，未知类型计入「其他事件」）**：`report.py` 单一 `if/elif/else` 链 + `tests/test_briefing_api.py`（`sum(counts) == event_count`，未知类型、畸形回执等归入 `other`）。
  4. **`AC 4`（重点事件时间序最多 20 条、写出真实总数且均存在于库中）**：`tests/test_briefing_api.py`（25 条截取前 20 条、`notable_total == 25`）+ `OvernightBriefingDialog.test.ts` + `run_m3_walkthrough.py` SQLite ID 核验。
  5. **`AC 5`（同收件箱窗口、仅含游标后有事件的运行、等待项与收件箱一致）**：`report.py` + `tests/test_briefing_api.py` + `OvernightBriefingDialog.test.ts` 路由一致性断言。
  6. **`AC 6`（无游标与缺失/损坏游标文件诚实提示且零报错）**：`tests/test_briefing_api.py` + `OvernightBriefingDialog.test.ts` + `01-no-cursor-dark-en.png`。
  7. **`AC 7`（单运行已读保留其余、全部已读清空摘要、游标永不回退）**：`web_server.py` + `tests/test_briefing_api.py` + `04-kb-after-single-mark-light-zh.png`、`09-touch-375-empty-after-mark-all-light-en.png`。
  8. **`AC 8`（零事件/运行改动，游标文件与 `dismissed_alerts.json` 同目录且仅含四类字段）**：`tests/test_briefing_api.py` 键纯度与目录/数据库零副作用断言 + `run_m3_walkthrough.py` 实测。
  9. **`AC 9`（仅从收件箱和 `Ctrl+K` 打开、从不自启、单浮层互斥、无服务端无入口）**：`App.tsx`、`OvernightBriefingDialog.tsx`、`palette/registry.ts` + `OvernightBriefingDialog.test.ts` + 键盘走查 Settings → `Ctrl+K` → `nav.briefing` 互斥实测。
  10. **`AC 10`（收件箱按钮仅在有重点事件或等待项时显示带文字标记）**：`DecisionInbox.tsx` + `OvernightBriefingDialog.test.ts` + 真浏览器走查。
  11. **`AC 11`（失败/等待优先排序、路由规则一致、仅 `exit_code === 0` 门禁回执亮绿、零费用显示）**：`report.py`、`BriefingRunBlock.tsx` + `OvernightBriefingDialog.test.ts` + `02-kb-digest-over200-dark-en.png`、`03-kb-digest-light-zh.png`。
  12. **`AC 12`（零改动运行的控件、零模型生成文本）**：`report.py` 模型角色 `message` 剥离 + `OvernightBriefingDialog.test.ts` 静态源码扫描守卫。
  13. **`AC 13`（收件箱、时间线 200 条窗口、命令面板、术语透镜与设置中心保持原行为，全部清单扫描测试通过）**：`liveRunPanelInventory.test.ts`、`movedControlsInventory.test.ts`、`oldShellRemoval.test.ts`、`guidedLoop.test.ts`、`termLens.test.ts`、`palette.test.ts`、`tokensContract.test.ts` 全绿。
  14. **`AC 14`（纯键盘与 `375px` 触屏在双主题双语下完成打开、阅读、跳转等待项与标已读，零页面横向滚动）**：9 张实测截图存于 `D:\Projects\VibeBaton-evidence\phase6\m3\01..09-*.png`，全程断言 `scrollWidth <= innerWidth` 且控制台 0 报错（注：关闭页面记录离开在 Chromium 下实测通过，未另测桌面壳或其他浏览器内核）。
  15. **`AC 15`（`schemas.py`、SQLite 表结构与 `web/package-lock.json` 零改动）**：`git diff pre-p6-m1-20261130 --stat -- src/vibebaton/schemas.py web/package-lock.json` 为空，`tests/test_briefing_api.py` 表结构快照一致。
  16. **`AC 16`（四道门禁全绿）**：Python 全量 `1,185 passed, 6 skipped`；Vitest `99 files / 1,218 passed`；`tsc --noEmit` 0 错误；`vite build` 通过。
- **交付状态**：回退标签 `pre-p6-m3-20261130` 指向 `95db2a2`；提交分支 `feat/p6-m3-walkthroughs-and-docs` 并快进更新本地 `main` 与 `dev`，未推送远端 `origin`（待用户终验确认）。


<a id="20261130-p6-delivery-push"></a>
### [20261130-p6-delivery-push] 交付 Studio Workbench Phase 6：用户确认后推送 `main`、`dev` 与回退标签

- **执行动作**：经用户确认，将本地已合入的 Studio Workbench Phase 6 全部提交（里程碑 1–3 代码、真浏览器放行走查与无模型文本加固、双语文档与方案书假设 6 同步及施工日志）从本地 `main`、`dev` 及三个阶段回退标签（`pre-p6-m1-20261130`、`pre-p6-m2-20261130`、`pre-p6-m3-20261130`）一并推送至远端 `origin`；本条无代码改动。


<a id="20261130-rfc-studio-workbench-p7-draft"></a>
### [20261130-rfc-studio-workbench-p7-draft] 起草 Studio Workbench Phase 7 RFC 草稿：硬指标熔断

- **目的**：用户告知 Phase 6 已完成并推送（`main` = `origin/main` = `9736537`，已核对），要求起草下一份 RFC。按路线图下一项是硬指标熔断。草稿在 `docs/RFC_STUDIO_WORKBENCH_P7_DRAFT.md`，**尚未换代**：`.baton/00_RFC.md` 仍是 Phase 6，`AGENTS.md` 未动。用户本轮只说 Phase 6 已完成推送，没有明说验收通过；换代前需确认。
- **前置条件核实（路线图要求「核实计量来源和引擎的实际停止行为」，只读核对）**：
  - 轮次：`role_invoked` 事件逐次落盘，`report.compute_run_telemetry` 的 `total_calls` 即其计数，精确。
  - 费用：`engine.py` 只在调用结果带 `cost_usd` 时写进 `role_completed` 的 payload；遥测另有 `reported_calls` 区分上报与未上报。只能对已上报部分设上限。
  - 时长：遥测的 `elapsed_sec` 是从创建到现在的墙上时间，包含暂停、等人和冷却，不适合作上限。精确可得的是 `role_completed` 里上报的 `duration_sec` 之和（模型工作时间）。
  - 停止行为：暂停是把运行状态置为 `PAUSED`（`web_server.py` 的 pause 动作），引擎在 16 处检查点经 `_stop_if_paused` 退出；非重新规划的暂停会取消在飞的任务协程。恢复经 `store.resume_run`，拒绝终态、正在停止或仍有执行者的运行。单次调用另有停滞与硬超时（默认 300 秒与 1800 秒），超时会杀进程树。
  - 现有配置里没有任何运行级上限；`budget_profile` 只是 eco / balanced / max_quality 三档。
- **决策与原因**：
  - 三个上限分别是调用次数、模型工作时间、已上报费用。「时长」取模型工作时间而不是墙上时间。原因：墙上时间含等人时间，过夜等待会误触发；模型工作时间有逐次落盘的来源。放弃的方案：墙上时间或定点截止，列入 Non-Goals。
  - 上限是项目默认，放在 `baton.toml` 新增的可选 `[limits]` 表；缺省或 0 表示不设限，默认行为与今天完全一致。这是对 `baton.toml` 格式的一次纯增量扩展，需用户知情。不做单次运行覆盖，与此前「预算只做项目默认」的决定一致。
  - 熔断在引擎派发每次模型调用之前检查，触发后走现有暂停路径，不新增运行状态，只新增两种事件（生效上限、触及上限）。原因：硬性约束不改阶段枚举和表结构；放在引擎里才能同时管住 Studio、CLI 和 MCP 发起的运行。
  - 调用次数上限保证不超；时间与费用只在调用完成时才知道，所以可能超出在飞调用上报的那部分，RFC 里如实写明。
  - 触限后只能由人恢复；一次恢复再给同样大小的一份额度，从该次恢复起重新计数，基线由事件推导。原因：不引入单次运行配置也能继续，且各处读数一致。放弃的方案：自动恢复、自动中止、到额降级到更便宜的模型。
  - 触限暂停用琥珀色（等人处理），不用红色，不显示为失败。
- **验证情况**：已验证：`rfc_checker.check_rfc_readiness` 评分 100，无缺失章节、无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 17 条。未验证：没有用真实规划模型做规划调用；暂停时在飞调用的子进程是否确实被终止，只读了协程取消的代码，没有实测；各家模型 CLI 实际上报 `duration_sec` 与 `cost_usd` 的比例没有统计；引擎是否每次恢复都会重新读配置没有核对，草稿把「恢复时读取上限」写成了要求；工期未估。
- **提交**：未提交。



<a id="20261130-rfc-studio-workbench-p7"></a>
### [20261130-rfc-studio-workbench-p7] 用户确认 Phase 6 验收通过；新 RFC 立项：Studio Workbench Phase 7（硬指标熔断）；Phase 6 RFC 归档

- **目的**：我在上一轮问的是「Phase 6 验收通过、草稿确认后换代吗」，用户回复「确认并换代」。据此记为 Phase 6 验收通过（只有总体结论，逐条证据见 `20261130-p6-m3-walkthroughs-and-docs`），并把硬指标熔断的 RFC 立为现行 RFC。草稿里的四个取舍（时长取模型工作时间、上限写进 `baton.toml` 新增的可选 `[limits]` 表且只做项目默认、触限后只能由人恢复且每次恢复再给一份额度、时间与费用可能超出在飞调用上报的部分）用户未提异议，按草稿立项。
- **改动文件**：
  - `.baton/00_RFC.md`：换成《VibeBaton Studio Workbench, Phase 7: Hard-Limit Circuit Breaker》，内容与草稿一致，换行统一为 CRLF。
  - `docs/RFC_STUDIO_WORKBENCH_P6.md`（新）：Phase 6 RFC 原样归档，开头加一行归档说明，其余与换代前工作区里的文件逐字节相同。
  - `docs/RFC_STUDIO_WORKBENCH_P7_DRAFT.md`：已删除（从未提交）。
  - `AGENTS.md`：现行 RFC 改为 Phase 7，历史设计加上 Phase 6 归档。
- **验证情况**：已验证：写入后的 `.baton/00_RFC.md` 就绪检查评分 100，无缺失章节、无警告，取到四条验证命令，解析出 17 条验收标准；`tests.test_rfc_checker` 与 `tests.test_desktop_app` 通过。未验证：没有重跑全量测试（没有代码改动）；没有用真实规划模型做规划调用；起草时列出的几项未核实前提（暂停时在飞进程是否终止、各家 CLI 上报时长与费用的比例、恢复时是否重读配置）仍未核实，留给施工；工期未估。
- **状态**：RFC 已立项，未施工，未提交。提交、合并、推送和开工都需用户另行同意。


<a id="20261130-p7-m1-metering-and-breaker"></a>
### [20261130-p7-m1-metering-and-breaker] Phase 7 里程碑 1：配置 `[limits]` 校验、纯函数计量与引擎硬指标熔断器

- **模型接力分工**：
  - `L1 契约冻结`：`claude_sub:claude-fable-5-2@medium`（核定 `[limits]` 严格类型/未知键拒绝规则、`limits_in_force` 与 `limit_reached` 双事件契约、仅在 `limit_reached` 后恢复才推进基线的状态机，以及 `_invoke_role` 全部 6 类调用点的 `_LimitPause` 无损穿透边界）
  - `L3 红灯先行测试`：`agy_sub:gemini-4-hydrogen@high`（产出 `tests/test_limit_circuit_breaker.py` 共 21 条契约用例，确认初始红灯 `failures=39, errors=7`）
  - `L2 核心实现`：`codex_sub:gpt-5.6-sol@max`（实现 `config.py`、`report.py`、`engine.py`）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；采纳其非阻塞建议将 `_invoke_role` 提前退出严格限定在 `state["reached"] is not None` 分支，确保设限运行的 `stop-for-replan` 在途排空行为与原有一致）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（执行 3 处关键不变量变异抽检与门禁后本地快进合入）
- **改动要点与设计记录**：
  - **可选 `[limits]` 表与严格校验（`AC 1, 10`）**：`src/vibebaton/config.py` 新增 `LimitSettings`（`max_invocations: int = 0`、`max_model_minutes: float = 0.0`、`max_reported_cost_usd: float = 0.0` 及 `has_any_limit`）并挂载于 `BatonConfig.limits`；缺省或全 0 视为不设限，负数、`bool`、非数值、`NaN`/`inf`、浮点型 `max_invocations` 及未知键均抛出点名 `limits.<key>` 的 `ValueError`。
  - **纯函数计量与待办/晨报联动（`AC 2, 3, 4, 6, 7, 13, 14`）**：`src/vibebaton/report.py` 新增纯函数 `compute_run_limit_state(events)`，仅依赖升序事件计算基线后 `invocations`（`role_invoked`）、`model_duration_sec` / `model_minutes`（已完成 `role_completed.duration_sec`，排除暂停/等人/冷却时间）、`reported_cost_usd` 与 `unreported_cost_invocations`（严格读取已上报 `cost_usd`，零价目表猜测）；基线仅在 `limit_reached` 之后的首次恢复（`limits_in_force`）时推进，人工暂停恢复不重置额度；`_compute_run_attention`、`derive_inbox` 与 `derive_briefing` 准确区分触限暂停与人工暂停（琥珀色 `warning`，`derive_briefing` 保持 13 项计数键不变并将 `limit_reached` 列入 `notable`）。
  - **引擎派发前熔断（`AC 1, 2, 5, 7, 8, 9`）**：`src/vibebaton/engine.py` 在启动与每次恢复时强制热重载配置，按需记录 `limits_in_force`（从未设限时零新增事件）；在 `_invoke_role` 信号量内、`role_invoked` 落盘前无 `await` 同步比对，保证并发任务下调用次数上限绝不超出，触限时置 `PAUSED`、写单条 `limit_reached` 与单条待办提醒，经 `_LimitPause` 无损退出规划、任务、自愈、评审、里程碑修复与合并冲突解决路径，绝不将任务/里程碑/运行标为失败或自动恢复。
- **验证与交付**：
  - 变异抽检：`report.py`（`max_invocations` 改为 `>` 放行第 `N+1` 次调用）、`report.py`（人工恢复误推进基线）与 `engine.py`（未设限误写 `limits_in_force`）三处变异均被 `tests.test_limit_circuit_breaker` 红灯拦截（`exit=1`）。
  - 门禁：`schemas.py`、SQLite 表结构、`cli.py`、`mcp_server.py` 与 `web/package-lock.json` 零改动；`tests.test_limit_circuit_breaker`、`tests.test_stdlib_only`、`tests.test_briefing_api`、`tests.test_allocation`、`tests.test_engine_lean_flow` 全绿。
  - 交付：回退标签 `pre-p7-m1-20261130` 指向 `249f84b`；提交分支 `feat/p7-m1-metering-and-breaker` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p7-m2-studio-limits"></a>
### [20261130-p7-m2-studio-limits] Phase 7 里程碑 2：项目默认运行上限接口、发车卡继承值、施工页实时用量与触限暂停交互

- **模型接力分工**：
  - `L1 契约冻结`：`claude_sub:claude-fable-5-2@medium`（核定 `GET /api/config/roles` 扩展 `limits`、`PUT /api/config/limits` 数字字面量 TOML 写回、`telemetry["limit_state"]` 复用 `compute_run_limit_state`、双语纯函数格式化器 `runLimits.ts` 及 Phase 4 令牌白名单守卫）
  - `L3 红灯先行测试`：`dsh_opencode`（120s 超时后按阶梯回退）→ `agy_sub:gemini-4-hydrogen@high`（产出 `tests/test_limits_api.py` 与 `web/src/components/guided/RunLimitsStudio.test.ts`，确认初始红灯）
  - `L2 核心实现`：`codex_sub:gpt-5.6-sol@max`（实现 `web_server.py`、`report.py`、类型/客户端、双语格式化及设置中心、发车卡、施工总览、暂停横幅、收件箱与晨报视图）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；采纳其非阻塞建议在 `RunOverviewPanel` 限定 `status === 'PAUSED'` 才展示触限提示并对恢复文案补齐 `isRunLimitKey` 守卫）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（执行 3 处关键不变量变异抽检与四道门禁后本地快进合入）
- **改动要点与设计记录**：
  - **项目默认读写与遥测快照（`AC 10, 11, 14`）**：`web_server.py` 在 `GET /api/config/roles` 返回 `limits`，新增 `PUT /api/config/limits` 经 `_parse_limits` 严格校验并以原生数字字面量原子写回 `.baton/baton.toml` `[limits]`（保留注释、缩进与换行，不改动 `PUT /api/config/budget` 响应形状）；`report.py` `compute_run_telemetry` 挂载 `limit_state = compute_run_limit_state(events)`，确保引擎、API 与 Studio 同源。
  - **设置中心与发车卡边界（`AC 11`）**：`ProjectDefaults.tsx` 新增带 `Project default / 项目默认` 作用域标牌的「运行上限 / Run limits」分组（三项文本输入做整数/有限非负校验，留空或 `0` 表示不设限）；`GuidedBrainstormStep.tsx` 与 `GuidedLaunchBar.tsx` 在主卡片与发车确认列表只读展示项目继承值及跳往 `#/settings/project` 的链接，不提供任何单次运行覆盖控件。
  - **施工页诚实用量与触限暂停（`AC 6, 12, 13`）**：`ContextDrawer.tsx` `RunOverviewPanel` 仅在 `limit_state.limits` 非空时按生效上限逐行展示实时用量（费用上限旁始终展示未上报费用的调用次数，含 `0` 次，并明确写为「已上报费用 / reported cost」；未设限时零行零占位）；触限暂停在 `GuidedWorkbench`（施工与验收横幅）、`RunOverviewPanel`、`DecisionInbox` 与 `BriefingRunBlock` 全部采用 Phase 4 琥珀色 `waiting` 徽章加文字写明触发项、上限值与实测用量（绝不用红色失败样式），恢复按钮根据当前项目默认动态写出续授额度（如再允许 N 次调用 / 已移除上限）。
- **验证与交付**：
  - 变异抽检：`runLimits.ts`（未设限伪造用量行）、`BriefingRunBlock.tsx`（`limit_reached` 误用 `failed` 红色徽章）与 `web_server.py`（跳过 `_parse_limits` 校验）三处变异均被单测红灯拦截（`exit=1`）。
  - 门禁：`schemas.py`、SQLite 表结构、`web/package-lock.json` 与 `palette/` 零改动；Python 相关套件（113 passed）、Vitest（100 files / 1,241 passed）、`tsc --noEmit`（0 errors）与 `vite build` 全部通过。
  - 交付：回退标签 `pre-p7-m2-20261130` 指向 `e2120d5`；提交分支 `feat/p7-m2-studio-limits` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p7-m3-walkthroughs-and-docs"></a>
### [20261130-p7-m3-walkthroughs-and-docs] Phase 7 里程碑 3 与整期收尾：三项硬指标真浏览器放行走查、窄屏布局与中文事件打磨、双语文档与方案书 8.3 节落账

- **模型接力分工**：
  - `L0 编排、真实守护进程浏览器走查与终审把关`：`gemini-4-carbon@medium`（编写隔离临时仓 + 固定耗时/成本替身 CLI + 真 HTTP/SSE 服务与分离守护进程的无头 Chrome CDP 走查流水线 `run_m3_walkthrough.py` / `m3_walkthrough.mjs`，逐张审查 8 张截图并修复走查发现的窄屏溢出与事件本地化细节，同步双语文档）
  - `L1 整期发布独立盲审`：`claude_sub:claude-opus-5-5@medium`（对照 `.baton/00_RFC.md` 全部 17 条验收标准做全量 diff 只读盲审）
- **真浏览器放行走查与问题修复**：
  - **隔离临时仓 + 替身模型 CLI + 真服务/守护进程走查**：在系统临时目录新建独立 Git 仓库与隔离用户态目录（`dismissed_alerts.json`、`briefing_cursors.json`、`pricing_cache.json`、`custom_pricing.json` 全部与宿主机隔离），配置上报固定耗时与美元费用的 `claude_sub` / `codex_sub` 替身 CLI 及不上报费用的 `dsh_opencode` 替身 CLI，依次跑通三场真实运行并各恢复一次直至 `READY_FOR_FINAL_GATE`：
    1. **`max_invocations = 3`（`1280px` 纯键盘零鼠标点击，Dark/EN → Light/ZH）**：`Ctrl+K` 进入 `#/settings/project` 键盘录入 `3` 并回车保存，`Escape` 返回蓝图核验发车卡只读继承显示且零输入控件；启动后精确在完成 3 次调用、第 4 次调用（`milestone_reviewer`）派发前暂停（SQLite 核验 `role_invoked == 3`）；`Ctrl+K` 切换浅色与中文，通过 `Shift+Tab` / `Tab` 检查决策收件箱与「离开期间」晨报中的琥珀色 `触及上限` 条目，再纯键盘触发主按钮「继续运行并再允许 3 次调用」完成里程碑审校进入 `READY_FOR_FINAL_GATE`（`limits_in_force == 2`、`limit_reached == 1`）。
    2. **`max_model_minutes = 0.03`（`375px` 触屏仿真，Dark/ZH）**：触屏保存 `0.03` 分钟工作时间上限，运行在累计 `role_completed.duration_sec` 达标后于派发前暂停，核验琥珀色提示与单行用量展示，触屏点击「继续运行并再允许 0.03 分钟模型工作时间」直达 `READY_FOR_FINAL_GATE`。
    3. **`max_reported_cost_usd = 0.6`（`375px` 触屏仿真，Light/EN）**：触屏保存 `0.6` 美元已上报费用上限；运行中 2 次调用上报共 `$1.00`、1 次 `dsh_opencode` 调用未上报费用（计 `0` 美元），核验施工页并列显示 `$1.00 of $0.6000 reported cost` 与 `1 invocation without reported cost` 且零红色失败样式，触屏点击 `Resume and allow $0.6000 more reported cost` 完成终审准备。
  - **走查发现并修复的两处细节**：
    1. **设置中心 `.settings-content` 内层横向溢出修复**：首轮截图审查发现 `#/settings/project` 内层 `.settings-content` 因未显式声明 `grid-template-columns: minmax(0, 1fr)` 且 `<fieldset>` 默认 `min-width: min-content`，在 `375px` 下被同页宽表格撑出横向滚动条。已在 `SettingsCentre.css` 与 `ProjectDefaults.tsx` 补齐 `minmax(0, 1fr)` 与 `min-w-0`，并在走查脚本同时断言页面与 `.settings-content` 零横向溢出（`692 <= 692`、`375 <= 375`）。
    2. **底坞中文触限事件摘要本地化**：首轮中文截图发现 `human_attention_required` 事件在底坞折叠栏显示英文标题 `Run limit reached`；已在 `web/src/i18n/liveEvents.ts` 复用 `limitPauseNotice` 与 `formatRunLimitsSummary` 本地化触限提醒和 `limits_in_force` 事件，并补齐 `RunLimitsStudio.test.ts` 单测。
- **文档与方案书更新**：
  - `baton.example.toml`：补充注释版可选 `# [limits]` 示例块，说明 `0` 或缺省表示不设限、修改在下次启动或恢复生效、费用仅统计模型上报值。
  - `README.md`、`README.zh-CN.md`、`docs/TUTORIAL.md`：更新测试徽章（`2,454 = 1,242 UI + 1,212 Py`），同步项目默认运行上限、发车卡只读继承、施工页实时用量与未上报次数、琥珀色触限暂停与单份续授额度恢复，以及 `PUT /api/config/limits`。
  - `docs/STUDIO_MASTER_PLAN.md` 第 `8.3` 节：在「硬指标熔断」行落账本期实证核验的计量来源与引擎派发前暂停/人工续授恢复机制。
- **Phase 7 十七条验收标准逐条证据（`AC 1–17`）**：
  1. **`AC 1`（无 `[limits]` 或全 `0` 行为不变且零上限事件）**：`tests/test_limit_circuit_breaker.py` 断言缺省与全 `0` 运行完成且 `limits_in_force` / `limit_reached` 事件数为 `0`。
  2. **`AC 2`（`max_invocations = N` 在第 `N+1` 次派发前暂停且基线后 `role_invoked <= N`）**：`engine.py` `_invoke_role` 信号量内同步拦截 + `tests/test_limit_circuit_breaker.py`（含并发 worker 抢槽测试）+ `run_m3_walkthrough.py` 真守护进程核验。
  3. **`AC 3`（`max_model_minutes` 仅统计已完成 `duration_sec`，排除暂停/等人/冷却时间）**：`report.py` `compute_run_limit_state` + `tests/test_limit_circuit_breaker.py` + `07-touch-375-paused-minutes-dark-zh.png`。
  4. **`AC 4`（`max_reported_cost_usd` 仅累加已上报 `cost_usd`，未上报计 `0` 且与施工页总额一致）**：`report.py` + `tests/test_limit_circuit_breaker.py`（遥测 `total_cost_usd` 对账）+ `08-touch-375-paused-cost-light-en.png`。
  5. **`AC 5`（单条 `limit_reached`、复用 `PAUSED`、单条待办提醒、绝不标失败/中止/完成）**：`engine.py` `_pause_for_limit` / `_LimitPause` + `tests/test_limit_circuit_breaker.py`。
  6. **`AC 6`（仅凭事件区分触限暂停与人工暂停并如实展示）**：`report.py` `_compute_run_attention` + `tests/test_limit_circuit_breaker.py` + `RunLimitsStudio.test.ts`。
  7. **`AC 7`（仅人工恢复继续运行、每次恢复再授一份额度、用尽再次暂停）**：`report.py` 基线推进规则 + `tests/test_limit_circuit_breaker.py` 二次触限测试 + 真守护进程走查。
  8. **`AC 8`（启动与每次恢复重读配置并记录 `limits_in_force`，修改或移除上限下次恢复即生效）**：`engine.py` `config_loader.reload()` + `tests/test_limit_circuit_breaker.py`。
  9. **`AC 9`（Studio 与 CLI 发起的运行共享同一引擎熔断与事件记录）**：`engine.py` 引擎层统一检查 + `tests/test_limit_circuit_breaker.py` 双入口对账。
  10. **`AC 10`（非法配置点名键拒绝，既有配置全部保持合法）**：`config.py` `_parse_limits` + `tests/test_limit_circuit_breaker.py` + `tests/test_limits_api.py`。
  11. **`AC 11`（设置中心 `Project default` 读写 `baton.toml`，发车卡只读继承并附链接、零单次覆盖控件）**：`ProjectDefaults.tsx`、`GuidedLaunchBar.tsx` + `tests/test_limits_api.py` + `RunLimitsStudio.test.ts` + `01-kb-settings-limits-dark-en.png`、`02-kb-launch-card-inherited-dark-en.png`。
  12. **`AC 12`（施工页展示生效上限实时用量、费用旁展示未上报次数、无上限零行）**：`ContextDrawer.tsx`、`runLimits.ts` + `RunLimitsStudio.test.ts` + `03`、`07`、`08` 实测截图。
  13. **`AC 13`（施工页与收件箱琥珀色加文字写明上限与用量、恢复按钮写明续授额度、晨报列入重点事件）**：`GuidedWorkbench.tsx`、`ContextDrawer.tsx`、`DecisionInbox.tsx`、`BriefingRunBlock.tsx` + `RunLimitsStudio.test.ts` + `03`、`04`、`05` 实测截图。
  14. **`AC 14`（纯函数确定性计量、零模型调用、零估算，引擎/API/Studio 数值一致）**：`report.py` `compute_run_limit_state` + `tests/test_limit_circuit_breaker.py` + `tests/test_limits_api.py`。
  15. **`AC 15`（纯键盘与 `375px` 触屏在双主题双语下完成设限、触限暂停、查看原因与恢复）**：8 张实测截图存于 `D:\Projects\VibeBaton-evidence\phase7\m3\01..08-*.png`，全程断言零横向滚动与零控制台错误（注：走查使用上报固定耗时与费用的替身 CLI 完成验收，未另做付费真实模型 CLI 长跑）。
  16. **`AC 16`（`schemas.py`、SQLite 表结构、阶段枚举与 `web/package-lock.json` 零改动，前序清单扫描测试全绿）**：`git diff pre-p7-m1-20261130 --stat -- src/vibebaton/schemas.py web/package-lock.json` 为空；`tokensContract`、`movedControlsInventory`、`liveRunPanelInventory`、`oldShellRemoval`、`termLens`、`palette` 全部通过。
  17. **`AC 17`（四道门禁全绿）**：Python 全量 `1,212 passed, 6 skipped`；Vitest `100 files / 1,242 passed`；`tsc --noEmit` 0 错误；`vite build` 通过。
- **交付状态**：回退标签 `pre-p7-m3-20261130` 指向 `cabba44`；提交分支 `feat/p7-m3-walkthroughs-and-docs` 并快进更新本地 `main` 与 `dev`，未推送远端 `origin`（待用户终验确认）。


<a id="20261130-p7-delivery-push"></a>
### [20261130-p7-delivery-push] 交付 Studio Workbench Phase 7：用户确认后推送 `main`、`dev` 与回退标签

- **执行动作**：经用户确认，将本地已合入的 Studio Workbench Phase 7 全部提交（里程碑 1–3 代码、真浏览器放行走查与窄屏/本地化打磨、双语文档与方案书 8.3 节同步及施工日志）从本地 `main`、`dev` 及三个阶段回退标签（`pre-p7-m1-20261130`、`pre-p7-m2-20261130`、`pre-p7-m3-20261130`）一并推送至远端 `origin`；本条无代码改动。


<a id="20261130-rfc-studio-workbench-p8-draft"></a>
### [20261130-rfc-studio-workbench-p8-draft] 起草 Studio Workbench Phase 8 RFC 草稿：会诊溯源完整版

- **目的**：用户告知 Phase 7 已完成并推送（`main` = `origin/main` = `f1c9544`，已核对；LOG-INDEX 有 M1–M3 与推送四条记录），要求起草下一份 RFC。路线图只剩会诊溯源完整版，这也是方案书 8.3 节的最后一项。草稿在 `docs/RFC_STUDIO_WORKBENCH_P8_DRAFT.md`，**尚未换代**：`.baton/00_RFC.md` 仍是 Phase 7，`AGENTS.md` 未动。用户本轮只说 Phase 7 已完成推送，没有明说验收通过；换代前需确认。
- **前置条件核实（路线图要求「后端落盘结构化会诊记录」，只读核对）**：
  - 现有记录只有三类事件（`panel_started`、`panel_member_completed`、`panel_synthesized`）和 `<run_dir>/panel/` 下的自由格式 Markdown。事件里的 `preview` 截断到 600 字符。没有任何「采纳了谁的哪条建议」的记录。
  - 专家提示词要求三个标题（Findings / Recommendations / Risks & Open Questions），每条带文件路径；综合者提示词只输出 Master Spec 的五个标题，规则 5 明确不保留备选方案，所以分歧与取舍现在不落盘。
  - Studio 读不到报告全文：`/api/runs/{id}/artifacts/{key}` 只认 `role_invoked` 事件登记过的键，会诊调用走 `_invoke_panel_provider`，不写 `role_invoked`。
  - 实时图已有专家节点和综合节点（`liveRunGraph.ts`），可以直接挂抽屉内容。
  - 顺带发现：会诊调用不写 `role_invoked`，`_invoke_panel_provider` 里也没有上限检查，所以 Phase 7 的调用次数上限不计也不拦会诊阶段的调用（费用会计入，`test_limit_circuit_breaker.py` 有对应用例）。本草稿把它列入 Non-Goals，没有顺手改；是否补上由用户决定。
- **决策与原因**：
  - 提案由引擎用确定性解析从专家报告的条目里切出来，编号形如 `ux_copy-R2`，不让模型自己编号。原因：编号稳定可复现，专家提示词只需把现有格式说严。不合格式的报告保留全文并标明「未结构化」，不补问、不修复。
  - 采纳记录由综合者在同一次调用里、Master Spec 之后一并给出（决策列表：议题、结论、采纳的提案、未采纳的提案及理由、适用的裁决规则）。原因：不增加模型调用。放弃的方案：事后再调一次模型做归因（多花钱，而且是事后猜）；纯展示报告全文不记采纳（达不到方案书「采纳记录」的要求）。
  - 引擎把决策列表从 Master Spec 里分离出来，`master_spec.md` 和交给规划者的文本保持今天的形态。决策列表缺失或格式不对不影响运行，记录里如实写明。
  - 代码只校验能校验的：引用的提案编号必须存在；引用的文件路径在会诊时是否存在。行号和结论对错不校验，采纳与否一律标为「综合者所述」。
  - 落盘为每次会诊一个 `trace.json` 加一种新事件；不改 SQLite 表结构、PlanDAG、阶段枚举，三类旧事件和旧文件不变，战报、案例导出、遥测不受影响。
  - 界面按方案书并入节点抽屉：专家节点看自己的提案及去向，综合节点看决策，有分歧的排前面；没有分歧只说一句，不摆辩论版式。旧运行不从预览里重建记录。
  - 路线图一节写明这是方案书最后一项，之后要先和用户商定新方案再起草 RFC。
- **验证情况**：已验证：`rfc_checker.check_rfc_readiness` 评分 100，无缺失章节、无警告；`extract_verification_commands` 取到四条命令；`evidence.acceptance_criteria` 解析出 17 条。未验证：没有用真实规划模型做规划调用；真实模型按新提示词返回合格决策列表的比例无从得知，草稿已写明这不属于验收；节点抽屉现在对会诊节点显示什么没有在浏览器里看，只读了代码；工期未估。
- **提交**：未提交。



<a id="20261130-rfc-studio-workbench-p8"></a>
### [20261130-rfc-studio-workbench-p8] 新 RFC 立项：Studio Workbench Phase 8（会诊溯源完整版）

- **目的**：用户对「Phase 7 验收通过并用这份草稿换代吗」回答「确认并换代」，据此记为 Phase 7 验收通过（用户没有给分项结果），并把 Phase 8 草稿换为现行 RFC。
- **改动文件**：`.baton/00_RFC.md`（换为 Phase 8，内容即上一条记录的草稿，未改动）；新增 `docs/RFC_STUDIO_WORKBENCH_P7.md`（Phase 7 RFC 归档，首行加归档说明，其余与换代前工作区文件一致）；删除 `docs/RFC_STUDIO_WORKBENCH_P8_DRAFT.md`；`AGENTS.md`（现行改为 Phase 8，历史设计加 Phase 7 归档链接）；`LOG.md`、`LOG-INDEX.md`。
- **决策与原因**：沿用前几期的换代做法。Phase 7 调用次数上限不覆盖会诊调用的缺口仍在 Non-Goals 里，用户未要求处理。Phase 8 是方案书 8.3 节最后一项。
- **验证情况**：已验证：新 RFC 检查器评分 100、四条验证命令、17 条验收标准；`tests.test_rfc_checker tests.test_desktop_app` 通过（结果见本轮汇报）。未验证：全量测试未跑（本轮只动文档）；未用真实规划模型试规划。
- **提交**：未提交。
未开工。


<a id="20261130-p8-m1-panel-trace-record"></a>
### [20261130-p8-m1-panel-trace-record] Phase 8 里程碑 1：专家提案确定性解析、综合者决策分离与结构化会诊记录落盘

- **模型接力分工**：
  - `L1 契约冻结`：`claude_sub:claude-fable-5-2@medium`（核定三段式专家报告解析与稳定提案编号 `<member_id>-F/R/Q<n>`、仓库内单次安全路径校验、`## Consultation Decisions` 字节无损分离、纯函数 `build_panel_trace` 与 `trace.json` v1 结构，以及 `case_export.py` 忽略 `panel_trace_recorded` 事件的一行守卫）
  - `L3 红灯先行测试`：`dsh_opencode`（无响应超时后按阶梯回退）→ `agy_sub:gemini-4-hydrogen@high`（产出 `tests/test_panel_trace.py` 共 35 条契约单测，确认初始红灯 `failures=2, errors=59`）
  - `L2 核心实现`：`codex_sub:gpt-5.6-sol@max`（实现 `src/vibebaton/panel.py`、`prompts/panel_specialist.md`、`prompts/panel_synthesizer.md` 与 `src/vibebaton/case_export.py`）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；采纳其非阻塞建议为 `format_report_for_synthesizer` 与 `separate_master_spec_and_decisions` 补齐异常降级包裹，确保溯源逻辑绝不阻断会诊主流程）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（执行 3 处关键不变量变异抽检与 8 套回归测试后本地快进合入）
- **改动要点与设计记录**：
  - **提案解析、稳定编号与安全路径校验（`AC 1, 2, 3`）**：`panel.py` 新增纯函数 `parse_specialist_report` 与 `extract_citations`，对严格符合 `## Findings` / `## Recommendations` / `## Risks & Open Questions` 顺序的报告生成稳定编号提案（忽略 `None` / `N/A` 占位，不合格式保留全文并标 `structured: false`）；`repo_path_checker` 与 `build_panel_trace` 对每个去重相对路径仅在仓库内校验一次（拦截 `/`、`~`、`:`、`..` 与符号链接越界，行号原样保留不校验）。
  - **同次综合调用分离与引用校验（`AC 4, 5, 6, 7`）**：结构化报告注入 `[<proposal_id>]` 传给综合者（非结构化报告原样保留）；`separate_master_spec_and_decisions` 按 `## Consultation Decisions` 切分，无该标题时字节级原样保留 `master_spec.md`；`build_panel_trace` 校验提案引用存在性（不存在或同条冲突引用记入 `invalid_references`，绝不进入 `adopted` 或有效 `turned_down`），缺失或畸形 JSON 仅记录状态（`missing` / `malformed`）而不影响运行或规划输入，模型调用次数保持不变。
  - **单一记录落盘、事件与恢复复用（`AC 8, 9, 14, 16`）**：每次会诊在写入 `master_spec.md` 前写出确定性 `<run_dir>/panel/trace.json` 并在 `panel_synthesized` 后记录单条 `panel_trace_recorded` 事件；`engine.py` `_ensure_panel_spec` 恢复时命中既有 `master_spec.md` 直接复用，不重复会诊；`case_export.py` 跳过 `panel_trace_recorded`，确保既有三类事件、战报、脱敏案例导出与遥测输出完全不变。
- **验证与交付**：
  - 变异抽检：`panel.py`（放行未知提案 ID 进入 `adopted`）、`panel.py`（未剥离 `## Consultation Decisions` 污染 `master_spec.md`）与 `case_export.py`（移除 `panel_trace_recorded` 过滤守卫）三处变异均被 `tests.test_panel_trace` 红灯拦截（`exit=1`）。
  - 门禁：`schemas.py`、SQLite 表结构、阶段枚举与 `web/package-lock.json` 零改动；8 套 Python 测试（111 passed）全绿。
  - 交付：回退标签 `pre-p8-m1-20261130` 指向 `d3f3f37`；提交分支 `feat/p8-m1-panel-trace-record` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p8-m2-studio-panel-trace"></a>
### [20261130-p8-m2-studio-panel-trace] Phase 8 里程碑 2：只读会诊溯源接口与 Studio 节点抽屉展示

- **模型接力分工**：
  - `L1 契约冻结`：`claude_sub:claude-opus-5-5@medium`（核定 `read_panel_trace` 事件授权与 `panel` 目录路径边界、`GET /api/runs/{id}/panel-trace` 只读契约、前端 `panelTrace.ts` 纯函数归一化与 `PanelTraceSection` 专家/综合者双视图、跨节点提案聚焦及无绿令牌约束）
  - `L3 红灯先行测试`：`agy_sub:gemini-4-hydrogen@high`（产出后端 `tests/test_panel_trace_api.py` 共 15 条接口单测与前端 `web/src/components/guided/PanelTraceStudio.test.ts` 共 19 条契约单测，确认初始双红灯 `PY_RED_EXIT:1`、`UI_RED_EXIT:1`）
  - `L2 核心实现`：`codex_sub:gpt-5.6-sol@max`（实现 `src/vibebaton/evidence.py`、`src/vibebaton/web_server.py`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`、`web/src/components/guided/panelTrace.ts`、`PanelTraceSection.tsx`、`PanelTraceSection.css`、`ContextDrawer.tsx` 与 `GuidedWorkbench.tsx`）
  - `L1 里程碑独立盲审`：`claude_sub:claude-opus-5-5@medium`（只读盲审结论 **PASS**，0 阻塞项；采纳两项小打磨：在 `evidence.py` 读取 `trace.json` 前补齐 `is_relative_to(panel_root)` 符号链接越界守卫，并移除 `PanelTraceSection.tsx` 冗余属性选择器插值回退）
  - `L0 核验与本地合入`：`gemini-4-carbon@medium`（清理测试动态 `node:fs` 导入类型、执行 3 处关键不变量变异抽检并通过类型检查、单测与构建后本地快进合入）
- **改动要点与设计记录**：
  - **只读接口与事件授权边界（`AC 9, 10, 14`）**：`evidence.py` 新增 `read_panel_trace`，仅接受 `run_id`（`web_server.py` `GET /api/runs/([^/]+)/panel-trace` 忽略任意查询参数），与 `panel_member_completed`（`ok is True`）及 `panel_synthesized` 事件交叉核验，通过 `resolve()` + `is_relative_to(panel_root)` 阻断越界读取并按 `ARTIFACT_MAX_BYTES`（`200_000` 字节）有界读取；旧版无 `trace.json` 的会诊运行诚实返回 `has_panel: true, has_trace: false`。
  - **专家与综合者节点抽屉（`AC 11, 12, 13, 14`）**：点击专家节点按 Findings / Recommendations / Risks & Open Questions 三栏列出带编号提案、引用路径（不存在路径显式标出未找到）及显式冠名「综合裁决称：/ Synthesizer:」的综合结果，完整原文收入技术细节；点击综合者节点首先列出真实分歧（双方立场、涉事专家、依据准则、裁决理由，且无分歧时仅展示一行无分歧说明，不伪造辩论卡片），随后列出已采纳与未采纳提案及一键跳转至对应专家提案并移动键盘焦点的按钮；非结构化报告、失败专家、缺失/畸形决策清单与无效提案引用均诚实分类展示且绝不标为已采纳；全程不使用绿色或通过徽章。
- **验证与交付**：
  - 变异抽检：`evidence.py`（移除 `completed_members` 事件核验）、`PanelTraceSection.tsx`（无分歧时仍渲染 `.panel-trace__sides` 辩论布局）与 `PanelTraceSection.css`（引入 `--status-passed` 绿色令牌）三处变异均被 `tests.test_panel_trace_api` 与 `PanelTraceStudio.test.ts` 红灯拦截（`ALL_P8_M2_MUTATIONS_CAUGHT`）。
  - 门禁：`schemas.py`、SQLite 表结构、阶段枚举与 `web/package-lock.json` 零改动；Python 与 Vitest 全量单测、`tsc --noEmit` 与 `vite build` 全绿。
  - 交付：回退标签 `pre-p8-m2-20261130` 指向 `34d35cc`；提交分支 `feat/p8-m2-studio-panel-trace` 并快进更新本地 `main` 与 `dev`，暂不推送远端。


<a id="20261130-p8-m3-walkthroughs-and-docs"></a>
### [20261130-p8-m3-walkthroughs-and-docs] Phase 8 里程碑 3 与整期收尾：四组真实运行放行走查、实测打磨、术语表/文档同步与 17 条验收标准落账

- **模型接力分工**：
  - `L0 端到端真机放行走查与实测修复`：`gemini-4-carbon@medium`（在独立临时 Git 仓库与隔离用户态目录下启动真实 `VibeBatonWebServer`、真实分离守护进程与无头 Chrome CDP，用固定输出替身 CLI 跑通四组会诊运行并采集 11 张截图至 `D:\Projects\VibeBaton-evidence\phase8\m3\`；修复实测发现的三处细节并同步双语文档、术语表与方案书）
  - `L1 整期独立只读盲审`：`claude_sub:claude-opus-5-5@medium`（对照 `.baton/00_RFC.md` 全部约束、非目标与 `AC 1–17` 执行独立盲审，结论 `0` 阻塞项，并采纳其严谨性建议将双语术语表与教程中路径核验时机的表述统一对齐至写出 `panel/trace.json` 时的单次核验）
- **四组真实运行走查与实测修复（`AC 15`）**：
  - **四组真实会诊运行**：（1）含分歧运行（`p8:disagreement`：`D1` 精简优先采纳 `ux_copy-R1`、未采纳 `visual_structure-R1`，`D2` 无分歧采纳 `source_safety-F1`，且含根级存在路径 `README.md:1` 与缺失路径 `docs/missing_guide.md:12`）；（2）无分歧运行（`p8:no-disagreement`：验证单行 `No disagreement was recorded.`，零 `.panel-trace__sides` 辩论卡片）；（3）畸形决策清单运行（`p8:malformed`：验证规划与整次运行照常推进至 `READY_FOR_FINAL_GATE`，综合者抽屉提示无法解析并在技术细节展示 `not_json` 与纯净 `# Master Spec`）；（4）Phase 8 前历史运行（剥离 `trace.json` 与 `panel_trace_recorded` 后验证综合者与专家抽屉均诚实显示 `此运行没有结构化的会诊记录。` 且保留节点既有事实）。
  - **全键盘 + `375px` 触屏 × 深浅色 × 中英双语核验**：在 `1280×860` 纯键盘模式（零鼠标/触屏事件）下于 `Dark/EN` 与 `Light/ZH`（通过 `Ctrl+K` 键盘切换）分别通过 `Tab` + `Enter` 打开综合者节点、阅读分歧 `D1`，并依次跳转到两位涉事专家（`ux_copy-R1`、`visual_structure-R1`）核验 `document.activeElement` 落点；在 `375×812` 触屏模拟模式下于 `Dark/ZH` 与 `Light/EN` 重复完整分歧阅读与双专家跳转，全程断言窗口与 `.context-drawer` 内部 `scrollWidth <= clientWidth` 且 `.panel-trace` 内零绿色样式。
  - **走查发现并修复的三处问题**：（1）`CanvasWorkspace.tsx` / `CanvasWorkspace.css` 为只读接力图聚焦的 `.react-flow__node` 增加 `Enter`/`Space` 键盘激活与 `--ring` 焦点环（保持 `canvasEditingProps` 不变）；（2）`panel.py` `extract_citations` 在剥离 `:line` 后再匹配根级文件名，修复 `— README.md:1` 带行号根级文件引用未提取的问题并补单测；（3）`PanelTraceSection.css` 移除按视口宽度切双列的 `@media (min-width: 640px)`，避免桌面端右侧固定宽度抽屉内分歧卡片横向截断。
- **文档、术语表与方案书同步**：
  - `web/src/data/glossary/{manifest.ts,vibebaton.ts}`：新增 `consultation-trace`（`Consultation Trace` / `会诊溯源`，不启用 `autoMatch`）并更新 `specialist-panel` 与 `synthesizer`。
  - 更新 `README.md`、`README.zh-CN.md`（含本分支已提交测试徽章 `2,524 = 1,262 UI + 1,262 Py` 及 `GET /api/runs/{id}/panel-trace`）、`docs/TUTORIAL.md` 与 `docs/STUDIO_MASTER_PLAN.md` 8.3 节最后一项「会诊溯源完整版」核验结论。
- **17 条验收标准逐条证据（`AC 1–17`）**：
  - `AC 1–3`（三段式解析、稳定编号、非结构化回退、仓库内单次路径核验）：`src/vibebaton/panel.py`（`parse_specialist_report`、`extract_citations`、`repo_path_checker`），单测 `tests/test_panel_trace.py`。
  - `AC 4–7`（同次综合调用分离、分歧/采纳记录、无效与冲突引用隔离、缺失/畸形不影响运行与规划、零新增模型调用）：`src/vibebaton/panel.py`（`format_report_for_synthesizer`、`separate_master_spec_and_decisions`、`build_panel_trace`），`prompts/panel_{specialist,synthesizer}.md`，单测 `tests/test_panel_trace.py` 及第 3 组真跑实测。
  - `AC 8–9`（先于 `master_spec.md` 写出 `panel/trace.json`、单条 `panel_trace_recorded`、恢复复用、既有三事件/战报/案例导出/遥测不变）：`src/vibebaton/panel.py`、`src/vibebaton/case_export.py`、`src/vibebaton/engine.py`，单测 `tests/test_panel_trace.py`。
  - `AC 10, 14`（纯函数确定性构建、仅按 `run_id` 只读接口、事件交叉核验、`panel` 目录边界与 `200,000` 字节上限、读取零模型调用）：`src/vibebaton/evidence.py`（`read_panel_trace`）、`src/vibebaton/web_server.py`，单测 `tests/test_panel_trace_api.py`。
  - `AC 11–13`（专家三栏提案/未找到标记/`Synthesizer:` 冠名/全文入技术细节，综合者分歧优先/无分歧单行说明无伪造辩论/跨节点聚焦跳转，旧运行/失败专家/非结构化/无效引用/非会诊运行诚实回退，全程零绿色）：`web/src/components/guided/{panelTrace.ts,PanelTraceSection.tsx,PanelTraceSection.css,ContextDrawer.tsx,GuidedWorkbench.tsx}`，单测 `PanelTraceStudio.test.ts` 及四组真跑截图 `01`–`11`。
  - `AC 15`（纯键盘与 `375px` 触屏 × 深浅色 × 中英双语完整分歧到双专家跳转）：真跑证据 `D:\Projects\VibeBaton-evidence\phase8\m3\01`–`08`。
  - `AC 16`（禁改边界）：`git diff pre-p8-m1-20261130` 核验 `src/vibebaton/schemas.py`、SQLite 表结构、阶段枚举与 `web/package-lock.json` 零改动。
  - `AC 17`（四条验证命令全绿）：Python `1,262` 项（`OK (skipped=7)`）、Vitest `101` 文件全绿（本分支已提交 `1,262` 项）、`npm run typecheck`（`tsc --noEmit` 零错误）、`npm run build`（`vite build` 零错误）全部通过。
- **交付状态**：回退标签 `pre-p8-m3-20261130` 指向 `dd25e5e`；提交分支 `feat/p8-m3-walkthroughs-and-docs` 并快进更新本地 `main` 与 `dev`，等待用户终验确认后再推送远端。

<a id="20261130-studio-ui-regressions"></a>
### [20261130-studio-ui-regressions] 修复 Studio 三处界面回归：设置里主题切换无动效、验收战报摘要周期性闪烁、模型单价表格空白

- **目的**：用户反馈三处问题——设置里切换主题没有了液态动效；「验收」里的「战报摘要」几秒钟后会抖动闪烁；设置里的「模型单价」没有内容。
- **改动文件**：`web/src/liquid-theme/domSnapshot.ts`、`web/src/liquid-theme/LiquidThemeEngine.ts`、`web/src/liquid-theme/LiquidThemeEngine.test.ts`、`web/src/components/guided/GuidedSignOffPanel.tsx`、`web/src/components/guided/GuidedSignOffPanel.test.ts`、`web/src/components/settings/SettingsCentre.css`、`web/src/components/settings/movedControlsInventory.test.ts`。
- **原因与决策**：
  - **主题动效**有两层原因，都来自 Phase 4。其一（`8d5e7c1`）：动效的 SVG 描边层带 `data-theme`，而 `index.css` 给所有 `[data-theme]` 元素铺页面底色，于是这张全屏层成了不透明色块，整个 1.15 秒只看到纯色，然后主题瞬间切换。修法：给这一层显式 `background: transparent`。其二（`bcda459`）：主题开关移进了用 `showModal()` 打开的设置中心，模态对话框处于浏览器顶层，挂在 `body` 上的动效层 z-index 再高也压不过。修法：有打开的模态对话框时，把动效层挂进最上层的对话框；在页面克隆里把对话框固定到真实对话框的位置，并补画一层 `var(--backdrop)` 遮罩，让新旧两层对齐。放弃的方案：用独立 `popover` 承载动效层（实测同样受上面的不透明色块影响，且多一层顶层元素）。
  - **战报闪烁**：`GuidedWorkbench` 传给验收面板的 `reportFetcher` 是内联箭头函数，每次轮询重渲染都是新引用；面板的加载 effect 依赖它，于是隔几秒重拉一次战报并闪出「正在加载战报」。修法：在面板内用 ref 保存加载函数，只在运行或语言变化时重新加载。没有改 `GuidedWorkbench.tsx`，因为当时 M3 正在同一工作树里施工。
  - **模型单价空白**：数据没有丢（缓存 4972 个模型，接口完整返回）。设置中心的 `.settings-content` 是会滚动的网格，内容超高时自动行会被压到条目的最小高度，而 `.pricing-modal` 设了 `min-height: 0`，整行被压成 0，表格区实测只剩 1.8px。修法：`.settings-content` 加 `grid-auto-rows: max-content`。
- **同时查明、未修改**：设置里的「预算档位」保存正常（`baton.toml` 写入、界面回显都对），但从蓝图发车时会为每个角色带上阵容里的显式模型，引擎遇到显式模型直接采用（`engine.py` `_resolve_task_worker_model`），不走预算分配。用户本机真实运行里 `eco` 档下 37 次任务分配全部是「Applied explicit model override」。该改哪一方优先属于行为变更，等待用户拍板。
- **验证**：
  - 每处修复都先写出失败的测试再修（主题：模态对话框内挂载与克隆对齐；战报：父组件换函数引用不重拉、换语言仍重拉；单价：设置内容网格行不收缩），并确认去掉修复后测试变红。
  - 前端全量 101 个测试文件、1266 条测试全绿；`tsc -b` 零错误；`vite build` 通过。均在 Phase 8 M3（`5984f5f`）之上重跑。
  - 浏览器实测：隔离演示服务端 + 无头 Chrome，正常速度下截到设置里浅→深、深→浅两个方向的液态动效中间帧（证据在 `D:\Projects\VibeBaton-evidence\theme-fix\fixed2-fast-*.png`）；内置浏览器里单价表格区恢复到 448px、4972 行可滚动。
  - 未验证：战报闪烁没有在真实运行的验收页上用肉眼复看，依据是单元测试。
- **交付状态**：提交在分支 `fix/studio-ui-regressions`，未合入 `main`/`dev`，未推送。


<a id="20261130-p8-delivery-push"></a>
### [20261130-p8-delivery-push] 远端推送：Studio Workbench Phase 8（会诊溯源完整版）

- **动作**：经用户确认（`可以`），将本地 `main`、`dev`（含 Phase 8 里程碑 1–3 提交 `34d35cc`、`dd25e5e`、`5984f5f` 及本条推送日志提交）与三个回退标签（`pre-p8-m1-20261130`、`pre-p8-m2-20261130`、`pre-p8-m3-20261130`）推送到远端 `origin`；无代码改动，工作树中无关未提交改动保持不动。

<a id="20261130-studio-ui-regressions-correction"></a>
### [20261130-studio-ui-regressions-correction] 更正：三处界面回归修复实际随 `152447d` 提交并已推送到 `origin/dev`

- **目的**：更正 `20261130-studio-ui-regressions` 条目里的交付状态。按只追加规则，不改写原条目。
- **实际情况**：
  - 原条目写的「提交在分支 `fix/studio-ui-regressions`，未合入 `main`/`dev`，未推送」与事实不符。
  - 当时另一个对话在同一工作树里收尾 Phase 8 推送。我刚把修复文件和自己的 LOG 条目暂存、还没提交，它的提交 `152447d docs(log): record Studio Workbench Phase 8 remote push` 就把暂存区一并提交了，随后推送到 `origin/dev`。
  - 所以 `152447d` 除了 Phase 8 推送记录外，还包含三处修复的全部 7 个代码与测试文件，以及 `20261130-studio-ui-regressions` 这条 LOG。提交说明没有提到这些修复。
- **当前状态**：`dev`、`origin/dev` 和 `fix/studio-ui-regressions` 都指向 `152447d`（含修复）；`main`、`origin/main` 仍是 `5984f5f`（不含修复）。
- **决策**：用户选择追加这条更正，不改写已推送的历史（拆分提交需要强推 `origin/dev`，可能打断另一个对话）。
- **验证**：`git show --stat 152447d` 确认提交内容；`git branch -r --contains 152447d` 只有 `origin/dev`。修复本身的验证见原条目，提交内容与验证时一致。
- **教训**：两个对话不要同时在同一工作树里提交；需要并行时各用独立 worktree。


<a id="20261201-063526-budget-lineup-studio-fixes"></a>
### [20261201-063526-budget-lineup-studio-fixes] 预算档位推荐与 Studio 设置、实验室和验收改进

- **时间与范围** 2026-12-01 06:35:26 -08:00。按用户施工单实现五项改动，在 `D:\Projects\VibeBaton-wt-budget-ui` 的 `feat/budget-lineup-and-studio-fixes` 分支开发，基线和回退参考为 `fb138f6`。实现提交为 `6e0af70`。
- **角色默认配置** `ProjectDefaults.tsx` 按提供方列出目录模型和可用强度，支持目录外模型和自定义强度。每个控件保留项目作用域标签。`PUT /api/config/roles/<role>` 使用有效提供方和目录规范化强度，保存自定义规格并保留 TOML 其他行。
- **实验室剧本** `PlaybackBar.tsx` 为正常流转、门禁重试、熔断升级提供随选择更新的只读说明和按钮提示。回放时收起说明条。
- **验收终端** `BottomDock.tsx` 通过 `MarkdownView` 渲染输出和提示词，裸 JSON 展示摘要及缩进代码块，原文模式展示落盘文本。验收页的 shell 门禁输出继续使用 `<pre>`。
- **事件原文** `liveEvents.ts` 为常见事件提供中文回退摘要，兼容引擎发出的 `task_allocated` 与界面旧名 `task_model_allocated`。底坞折叠条和提示带上原文，任务抽屉和时间线可展开原文，晨报使用同一格式化结果。
- **预算推荐** `workflow_recommend.py` 为自动阵容记录预算档位，节省降一层、质量优先升一层，到边界时保留该层。均衡保留原角色分配，精简阵容沿用原规则。蓝图从设置保存后重推并保存自动阵容，有效手动阵容继续沿用。聊天蓝图重推保留模型判断的规模。实测发现自动发车阵容写入最近使用设置后会被新会话误判为手动，已在发车层保存工作区确认的阵容作为下次的起点。实际发车、运行和会话仍记录按预算计算出的阵容。
- **测试与修复证据** 后端新增用例先复现预算和强度保存问题，角色与推荐定向红灯为 7 个断言失败、6 个未实现接口错误。前端先行定向测试 41 个失败。复测还覆盖任务抽屉原文、预算理由和新会话保存来源。最终 Python 全量 1270 项，8 项跳过，标准库守卫 2 项通过。Vitest 101 文件、1299 项通过，`tsc --noEmit` 与生产构建通过。Vitest 关闭缓存以避免向联接目标写入缓存。
- **7881 隔离实测** 无头 Chrome `1440×900`、临时演示 Git 仓库、独立用户状态和替身 CLI。节省档让核心执行从 `codex_sub:gpt-6.2-sol@high` 切至 `dsh_opencode:deepseek-v4.1-flash@max`。运行 `run-request-b39fce39f8c68911faa718f27bfbd2b70f378ba5731a8978f21630085b970d85` 的 `task_allocated` 事件 8 为 `M1T1` 记录相同规格，运行最终为 `COMPLETED`。同一蓝图和新会话均验证恢复均衡，另验证质量优先升层和手动阵容跨档保留。角色选择器、三剧本与回放、终端排版与原文切换、节点审计和时间线均经过实际交互检查。
- **证据与交付** 15 张全窗口截图在 `C:\Users\A\.gemini\antigravity\brain\54a37c3b-688b-4fec-b55e-f4b8c0b2c17f\screenshots\`。同级 `scratch\budget-ui-browser.txt` 记录浏览器断言，`budget-ui-run-evidence.txt` 记录运行数据库核对。隔离服务与 Chrome 按记录 PID 结束，演示目录移入回收站。清理前后只读观察均显示 `7860` 的监听 PID 为 `103664`。交付仅落在本地独立分支，未合并、未推送。状态为已自测，待用户验收。线上模型服务与账户配额待实际环境验证。


<a id="20261201-budget-lineup-studio-fixes-delivery"></a>
### [20261201-budget-lineup-studio-fixes-delivery] 预算档位推荐与 Studio 修复交付

- **时间与授权** 2026-12-01 06:53:06-08:00。经用户确认（`是的`），在 `D:\Projects\VibeBaton-wt-budget-ui` 交付独立分支 `feat/budget-lineup-and-studio-fixes`，包含实现提交 `6e0af70`、验证日志 `2dfed52` 和本条交付记录。
- **核验与回退** `git fetch origin` 后核对 `main`、`dev`、`origin/main`、`origin/dev` 均为 `fb138f6`。独立 worktree 位于 `2dfed52` 且 Git 状态干净。已在 `fb138f6` 创建回退标签 `pre-budget-lineup-studio-fixes-20261201`。
- **合并与推送** 提交 `LOG.md` 和 `LOG-INDEX.md` 的 CRLF 追加后，将独立分支快进合并到本地 `main`，同步本地 `dev`，向 `origin` 一并推送两条分支和回退标签。推送后核对本地分支、远端跟踪分支和服务端实际引用的哈希。
- **主工作树核验** `D:\Projects\VibeBaton` 保持检出 `fix/studio-ui-regressions`（`6ab493f`），原有未提交文件保持原状。`7860` 端口未操作。清理独立 worktree 后，比对主工作树 Git 状态并核查 `web/node_modules/vitest`。
- **状态** 本条记录先于合并和推送提交，远端交付随本轮推送核验。功能已自测，待用户验收。测试和隔离运行证据见 [实现记录](#20261201-063526-budget-lineup-studio-fixes)。

## 20261201-081821-studio-ux-round2

- 2026-12-01T08:18:21-08:00。按第二轮四项体验升级施工单，从 `acf1156` 创建 `D:/Projects/VibeBaton-wt-ui-v2`，在 `feat/studio-ux-round2` 施工。状态为已自测，待用户验收。
- 主题切换优先使用原生 View Transitions，保留 SVG 回退。回退轨把遮罩和弹窗提升到快照层顶级，并以视口尺寸的裁剪层作为固定定位参照。样式、帧推进、中断和层叠均有回归测试。
- 项目配置采用探测过期值后台刷新、模型目录文件指纹缓存和浏览器会话缓存。保存后更新缓存，工作区切换时丢弃旧工作区的迟到结果。Chrome 初测发现 4,972 个价格行一次挂载耗时约 0.9 至 1.1 秒，改为每页 32 行并保留全量搜索。
- 实验室根据八个预设的实际出边展示剧本可用性。缺少升级或返工分支时提示原因，可一键切换旗舰四层流并保留剧本自动播放。
- 验收首屏增加完成与待确认摘要。任务状态与验收回执各自提供依据，只有任务通过、完成或带通过回执的验收项进入已完成。表达风格的三个设备级选项即时改变语气、细节和排版。
- 红灯证据见施工报告。Python 新增三条回归先失败。前端先复现功能缺口，Chrome 发现的回退裁剪和价格行数各追加一条红灯。全量 Python 1,273 项，1,265 项通过、8 项跳过。Vitest 105 个文件、1,328 项全部通过，TypeScript 与生产构建通过。
- 隔离 Chrome 用生产包在 `7881` 验证两种尺寸的原生和回退过渡、缓存首帧在四个请求延迟 900 ms 时分别为 66.5 ms 和 21.7 ms、两次均为零空白帧，演练走过 `l2_review → l2_specialist`。替身运行有一条实际通过的检查、两条待确认条件，375 px 无横向溢出，回退预览续用全宽。服务和 Chrome 已按 PID 关闭。
- 证据存放于 `C:/Users/A/.gemini/antigravity/brain/54a37c3b-688b-4fec-b55e-f4b8c0b2c17f/` 的 `scratch/` 和 `screenshots/`。提交号、验证命令及回退参考见 `scratch/codex_round2_report.md`。主工作树文件指纹、原分支指针及 `7860` PID `28272` 前后一致，合并、推送与服务同步等待用户确认。
- 隔离运行的进程和监听均已清理。执行策略拒绝对测试目录执行递归删除，因此 Git 忽略的 `.baton/out/round2-smoke/` 保留。工作树与前端目录均未生成 `tsconfig.tsbuildinfo`。


<a id="20261201-071547-local-studio-7860-sync"></a>
### [20261201-071547-local-studio-7860-sync] 同步主工作树并重启本地 Studio

- **时间与范围** 2026-12-01 07:15:47 -08:00。按授权在主工作树的 `fix/studio-ui-regressions` 保存日志更正 `1f03f3f`，合入 `main` 的 `aee83f4`，合并提交为 `acf1156`。仅两个日志有冲突，保留两边的四条追加记录，工作区日志均为 CRLF。
- **构建与部署** PowerShell 策略阻止 `npm.ps1`，使用 `npm.cmd run build -- --configLoader runner` 重建 `web/dist`。未生成 `web/tsconfig.tsbuildinfo`。`promote-seed` 刷新 `.bootstrap-runner`，其中的推荐模块与工作树哈希一致。
- **服务切换** 停止旧 PID `111288` 并确认端口释放。首次 WMI 调用因参数名错误退出，更正为 `ProcessStartupInformation` 后以隐藏窗口启动。WMI 创建的 PowerShell PID 为 `58980`，新监听 PID 为 `28272`。Windows `IsProcessInJob` 对两个进程均返回未加入 Job Object。
- **运行核验** `7860` 的首页、`/api/config/roles` 和 `/assets/index-BKKeQ48k.js` 均返回 HTTP 200。指定的 `/api/config` 返回 404，当前配置读取路由为 `/api/config/roles`。首页和脚本与 `web/dist` 逐字节一致，脚本通过三条新增文案及一条移除文案断言，SHA256 为 `4965a406af0ddf44dec41cd293cfafe4bdc794ded9ad2121e7766595aed3d77d`。工作树的 `_tiered_lineup` 签名含 `budget`，预算推荐定向测试 13 项通过。
- **交接** 已自测，待用户验收。四个受保护路径的 Git 状态与操作前一致，`main`、`dev` 及其远端跟踪引用均为 `aee83f4`。合并前的回退参考为 `1f03f3f`。人工验收可在 Studio 的「工作流实验室」查看「演练剧本（只读演示）」。


<a id="20261201-studio-ux-round2-delivery"></a>
### [20261201-studio-ux-round2-delivery] Studio 第二轮交付与本地服务同步

- **时间与授权** 2026-12-01T08:32:16-08:00。用户确认将 `feat/studio-ux-round2`（实现提交 `d6f3109`）快进合入 `main` 和 `dev`，推送至 `origin`，再同步主工作树并重启 `7860` 服务。
- **合入前核验** `git fetch origin` 后，`main`、`dev`、`origin/main`、`origin/dev` 均指向 `aee83f4`，且该提交是 `d6f3109` 的祖先。已在该提交创建回退标签 `pre-studio-ux-round2-20261201`。两份日志在工作树按 CRLF 追加，收录[上一轮本地同步记录](#20261201-071547-local-studio-7860-sync)和本条交付记录。
- **交付顺序** 快进 `main`，同步 `dev`，将两条分支与回退标签推送至 `origin` 并核对远端引用。解除临时 worktree 的依赖联接并移除 worktree 后，在 `D:\Projects\VibeBaton` 检出 `main`，重建 `web/dist`，刷新 `.bootstrap-runner`，以 WMI 隐藏启动 `7860` 服务。
- **验证与状态** 本条记录随交付提交发布。部署后核验共享 `vitest`、四处受保护路径、监听进程，以及首页、`/api/config/roles` 和生产 JS/CSS 的 HTTP 响应与指定文案。实现自测见[第二轮施工记录](#20261201-081821-studio-ux-round2)。本地部署核验进行中，待用户验收。


<a id="20261201-090742-signoff-layout-bilingual"></a>
### [20261201-090742-signoff-layout-bilingual] 验收对照卡版式与运行记录双语呈现

- **时间、授权与基线** 2026-12-01 09:07:42（UTC−08:00）。按第三轮施工单从本地 `main@8c1dd25` 建立 `feat/signoff-layout-and-bilingual` 工树。主树此前已有两份日志、配置、引导会话及两份文档的修改。
- **现场依据** 只读打开主树 SQLite。历史运行 `run-20261126-051402-e33e97` 已结束，27 个任务全部通过，任务规格内共有 107 条验收原文。历史运行缺少基准分支、提交标识及独立蓝图快照，实际证据接口有 0 条运行级验收条件和 0 条回执。旧运行的基准卡显示「未记录基准提交」。
- **版式与取舍** 选上下分层方案 A。两张溯源卡和下方对照使用各自的整行；方案 B 在左右并排和展开整行之间需要重排。每栏预览 4 项，溢出时可展开完整内容并在 16rem 内滚动。空组居中显示状态；手机堆叠，收紧重复标题与操作区。未完成原因独立一行。长交付列表和关联文件限制占高。关键文件为 `LineageSummary`、`SignOffOutcomeCard`、`GuidedSignOffPanel`、`EvidenceMatrix` 及对应样式。
- **文本与证据** 新增前端纯函数 `engineeringText.ts`。已知工程动作、前缀、短语和条款翻译为目标语言；长句按涉及的主题归纳，识别不足时依次使用关联文件类别、已知执行角色和原文入口。任务状态及回执决定分组。验收和溯源状态、证据表正文、底坞验收摘要按语言呈现，原始记录、战报及快照仍可展开查看。未新增依赖、模型调用或后端字段。
- **失败证据与修正** 首轮定向测试 65 项中 11 项失败；旧运行缺少基准卡另有红灯。首轮 Chrome 扫描发现证据表裸露任务编号，首轮展开高度 526.73px；据此本地化编号、缩短预览、将内滚高度从 288px 收紧到 256px。另修正测试样例的语言参数，并通过 7881 实测修正单次检查回执的目标编号。移动端保留自然首屏与滚动到列表的两套截图。
- **四门禁** Python 移除 `PYTHONIOENCODING`，设置 `VIBEBATON_DISABLE_MODEL_SYNC=1` 及本工树 `PYTHONPATH`，发现 1273 项、跳过 8、其余 1265 项通过。Vitest 全量 105 个文件、1346 项通过；`tsc --noEmit`、生产构建通过。Vite 提示入口块超过 500 kB。未生成 `web/tsconfig.tsbuildinfo`。
- **隔离实测** 本工树生产包、7881 独立 Studio、无头 Chrome。场景 A 复刻历史行和产物，27/0；场景 B 为构造中文数据，2 项完成、2 个待办任务与 2 条待核验条件。双语、双尺寸 10 组测量均为额外断层 0px、横向溢出 0px；验收面板可见中文正文无拉丁字母，英文正文无汉字（技术标识、命令及用户主动打开的原文单列）。1440×900 的顶卡均为 403.41×100px，历史对照卡折叠 355.69px、展开 494.73px；375×812 分别为 442.42px、581.47px。桌面两行间正常间距 12px。移动中文首屏的列表起点约 705px；英文历史列表起点约 826px，需要向下滚动。固定导航与底坞使用应用既有布局。
- **证据与交接** 本机证据根目录为 `C:\Users\A\.gemini\antigravity\brain\54a37c3b-688b-4fec-b55e-f4b8c0b2c17f`。见 `scratch/round3-red.txt`、`round3-legacy-red.txt`、`round3-history.json`、`round3-python-full.txt`、`round3-{vitest,tsc,build}-verified.txt`、`round3-browser.json`、`round3-browser-verified.txt`，以及 `screenshots/round3-*.png` 共 18 张。7881 服务及 9327 测试 Chrome 已关闭；7860 操作前后均由 PID 110088 监听，主树七个文件的 SHA-256、时间戳、Git 状态和基线提交一致。回退基线为 `8c1dd2597713f32f939af2b9b1636bd403acea37`。已自测，待用户验收；本地分支与独立工树保留，合并、推送及 7860 部署待确认。


<a id="20261201-091759-signoff-mobile-first-item"></a>
### [20261201-091759-signoff-mobile-first-item] 窄屏验收首屏完整呈现首条记录

- **时间、目标与授权** 2026-12-01 09:17:59（UTC−08:00）。延续[第三轮施工](#20261201-090742-signoff-layout-bilingual)，在同一隔离分支从 `c72b766` 修正 375×812 自然首屏。新增直接验收条件为首个非空分组计数和完整首条都在固定底坞之上，进入页面无需滚动。
- **复现和原因** 旧版实际 Chrome 首屏中，历史英文首条底边为 887.11px，混合英文为 905.11px，底坞从 780px 开始。英文阶段栏从 145px 延伸到 267px，存在 16px 局部横向溢出。见 `scratch/round3-mobile-red.txt`、`round3-mobile-red.json` 和四张 `round3-mobile-*-red.png`。
- **修改** 仅调整 `GuidedWorkbench.css`、`GuidedSignOffPanel.css`、`LineageSummary.css` 的窄屏规则。验收阶段的三步导航横向紧凑排列，阶段名使用现有标题令牌。减小工具栏、面板外边和卡片的间隔。当前运行的标识与状态分成两行，对照标题与表达风格入口并排；第一项的标题与说明可完整换行。保留动作、状态、语义顺序与键盘操作，无自动滚动。
- **终测** 使用四个独立 Chrome 浏览器上下文自然进入目标运行，核对运行、就绪状态和条数后读取几何。固定底坞顶 780px。首条底边依次为历史中文 642.72px、历史英文 704.33px、构造中文 660.72px、构造英文 759.83px。所有滚动祖先初始位移、标题横向截断、阶段栏/页面/面板横向溢出及额外左侧断层均为 0。十组桌面/手机切换语言与展开收起实测重跑，桌面顶卡 403.41×100px、中文历史卡 355.69/494.73px。取得 18 张双屏走查截图和 4 张独立上下文原始首屏图，本轮最终截图共 22 张。
- **门禁、隔离和交接** Vitest 全量 105 文件、1346 项通过，类型检查与生产构建成功，Python 标准库守卫 2 项通过。Python 全量结果沿用上条同轮记录，本次差异仅为三份 CSS。证据见 `scratch/round3-mobile-cold.txt`、`round3-mobile-green.json`、`round3-mobile-both-sizes.txt`、`round3-mobile-{vitest,tsc,build,stdlib}.txt`。无 `web/tsconfig.tsbuildinfo`。7881 与测试 Chrome 已按进程身份关闭，7860 仍为 PID 110088，七份主树受保护文件和 Git 状态与本轮最初快照一致。状态为已自测，待用户验收。定向修改的回退提交为 `c72b76673ea5d37d2340e228c6e990abb2187a9a`，整轮基线为 `8c1dd25`。保留工树，未合并或推送。


<a id="20261201-studio-ux-round2-7860-verification"></a>
### [20261201-studio-ux-round2-7860-verification] Studio 第二轮发布与本地 `7860` 实测

- **时间与状态** 2026-12-01T08:44:07-08:00。按[交付记录](#20261201-studio-ux-round2-delivery)完成推送和本地同步。已自测，待用户验收。本条实测记录于推送后在主工作树本地追加。
- **Git 与工作树** `main`、`dev`、`origin/main`、`origin/dev` 和服务端两条分支均核验为 `8c1dd2597713f32f939af2b9b1636bd403acea37`。远端回退标签 `pre-studio-ux-round2-20261201` 指向 `aee83f4`。解除依赖联接后移除了临时 worktree，主工作树在 `main`，共享 `web/node_modules/vitest` 检查为 `True`。
- **本地构建** `npm.cmd run build -- --configLoader runner` 通过。Vite 提示入口块超过 500 kB。含条件清理的复合命令被执行策略拦截，单独构建通过，未生成 `web/tsconfig.tsbuildinfo`。`.bootstrap-runner` 已刷新，`model_catalog.py` 与 `web_server.py` 的 SHA-256 与源码一致。
- **进程切换** 停止 PID `28272` 并确认端口释放。WMI `Win32_Process.Create` 以 `ShowWindow=0` 启动 PowerShell PID `80320`，Python PID `78356` 开始监听。最终复核时，`launch-studio.ps1` 启动的 Python PID `8720` 已在 `127.0.0.1:7860` 监听，参数仍为主工作树和 `--app`。Windows `IsProcessInJob` 检查确认两次监听进程及其启动器均在 Job Object 之外。
- **HTTP 实测** 最终监听的 `/api/config/roles`、`/`、`/assets/index-Cb_7AdoK.js` 和 `/assets/index-C6lLxQtf.css` 分别返回 `200`、`200`、`200` 和 `200`。首页和 JS/CSS 与 `web/dist` 逐字节一致。JS SHA-256 为 `1de65a0b787e8163481212a94c84aa98664cf89944b279f096b54401a9f10240`。CSS SHA-256 为 `a852ddef8012e726c10da9809ddd8277f817e3558d177688774bca13b74c048a`。
- **内容与浏览器** CSS 包含 `liquid-vt-hold` 与 `::view-transition-new(root)`。JS 包含「看」「旗舰四层工业工厂」「本次完成与未完成」「基础风格和语气」。独立 Chrome 首次预设语言的探针未命中，重测打开 `/#/settings/preferences`，用中文按钮切换后确认「基础风格和语气」可见。
- **交接** `.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md` 和 `docs/budget_lineup_plan.md` 的指纹、写入时间及 Git 状态与操作前一致。人工验收可在 Studio 的「设置 → 偏好」查看表达风格，并在「工作流实验室」查看熔断升级演练。


<a id="20261201-signoff-layout-bilingual-delivery"></a>
### [20261201-signoff-layout-bilingual-delivery] 第三轮验收版式与双语呈现交付

- **授权与回退** 2026-12-01T09:26:44-08:00。用户确认将 `feat/signoff-layout-and-bilingual` 快进合入 `main`、`dev`，推送至 `origin`，同步重建本地 Studio 并重启 `7860`。已执行 `git fetch origin`，四个引用同指 `8c1dd2597713f32f939af2b9b1636bd403acea37`。已确认该基线是 `7f78597` 的祖先，并在基线创建回退标签 `pre-signoff-layout-bilingual-20261201`。
- **随提交收录** [第二轮本地服务实测](#20261201-studio-ux-round2-7860-verification)来自主工作树两份日志的 CRLF 追加内容。第三轮功能和窄屏验收分别见[版式与双语施工记录](#20261201-090742-signoff-layout-bilingual)和[首条记录实测](#20261201-091759-signoff-mobile-first-item)。
- **发布与部署顺序** 本条日志先随功能分支提交。解除临时工作树的依赖联接并移除工作树，核对主树共享 Vitest 后，快进两条分支，推送分支及回退标签。在 `D:\Projects\VibeBaton` 重建 `web/dist` 并刷新 `.bootstrap-runner`，核对旧监听进程、释放端口，以隐藏窗口启动新服务。
- **验收与交接** 推送后核对引用与标签，重启后核对监听进程、首页、角色配置接口、生产 JS/CSS 的响应、文件字节与双语文案，并复核四处受保护路径指纹和 Git 状态。签入本条时部署待执行。部署后的实测结果归档于本机 `C:\Users\A\.gemini\antigravity\brain\54a37c3b-688b-4fec-b55e-f4b8c0b2c17f\scratch\20261201-signoff-layout-bilingual-delivery.json`，界面体验待用户验收。

<a id="20261201-093317-repair-audit"></a>
### [20261201-093317-repair-audit] 项目缺陷排查与累计修复报告

2026-12-01 09:33 PST 开始。基线为 `main` 的 `b22eee5`。用户授权在项目内逐项修复并追加报告。接手时已有改动为 `.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`。以下证据来自临时仓库和本地测试。状态为进行中。

1. **工作树清理可能删除已有草稿。** 两个真实 Git 回归在原实现均失败：占用任务目录的普通文件夹和该位置上属于其他分支的工作树，都会被替换。`src/vibebaton/git_ops.py` 现检查 Git 登记的附属工作树、预期分支及锁定状态，保留冲突目录，交由 Git 清理已核实的工作树。移除了失败后递归删除目录和全仓 prune 的回退逻辑。新增测试位于 `tests/test_core.py`。修复后工作树及冲突解决组 21 项通过，包含中断合并恢复。
2. **路径审计丢失文件身份。** 暂存重命名会漏报源文件，并把中文名误读成转义数字。以点开头的项目文件也可能与无点的授权名混同，运行目录下的文件会误入提交。`git_ops.py` 改用 Git 的 NUL 分隔文件列表，独立审查重命名两端，按字面路径还原文件，并保留文件名前导点。审计同时比较暂存区、工作树与共同祖先；即使工作者已自行提交，纠正后的内容也能通过复查。新增的两个旧版失败回归及同组四项测试通过。
3. **回退会丢弃已跟踪的项目配置。** 临时仓库的 `.baton/baton.toml` 有未提交改动时，旧版直接重置。`git_ops.py` 现将该目录下所有已跟踪变更纳入脏树检查，使用保留本地修改的 Git 重置；普通未跟踪运行状态仍可共存。同步了 `docs/guided2/lineage_contract.md`。备份标签和谱系 Git 组 20 项通过，包括对配置原文、分支和既有回退行为的检查。
4. **计划标识会共用工作树和分支。** 旧版接受仅大小写有别的任务和里程碑、重复里程碑及无法成为工作树名的标识。执行器会将标识转成小写，SQLite 又会忽略重复里程碑，可能产生串写或跳项。`schemas.py` 在接受计划前检查文件名、Git 分支组件和不区分大小写的唯一性，保留中文任务名。回归覆盖七个被拒绝的计划和一个合法中文计划。
5. **会诊成员可能覆盖别人的报告或综合稿。** 专家编号差一个字母的大小写、与综合稿或综合调用同名，以及包含路径分隔符的配置过去都能通过。`config.py` 在构建会诊参数时统一校验，`panel.py` 对读取到的不合格历史阵容沿用已有的无效记录回退。修复前第 4、5 项合计 12 个失败子例；修复后计划、阵容和自定义会诊组 13 项通过。
6. **冲突解决会把测试产物合入目标分支。** 临时 Git 仓库中，验证程序生成的 `test-output.txt` 进入了原实现的最终提交。`git_ops.py` 改为提交冲突解决器已暂存的内容，并校验运行门禁前后的暂存树一致。目标分支文件列表回归通过。
7. **取消门禁后，子进程仍能写入工作树。** 实际启动一个本地 Python 工作进程，收到取消后旧版仍写出了完成标记。现在取消和超时都会终止进程树，并等待退出与管道回收。CLI 发送标准输入和读取输出同时进行，共用停滞与总时长监控。`gates.py`、`cli_runner.py` 及回归见 `tests/test_gates.py`。Windows 门禁、无窗口启动、CLI 计费组共 28 项通过；POSIX 进程组分支尚待原生平台验证。
8. **新仓库初始化会把用户暂存稿写进首个提交。** 原实现的根提交实际包含 `draft.txt`。引擎和 Studio 初始化 API 现在使用 Git 的空提交模式并排除现有暂存内容。回归核对了根提交为空、暂存版本字节一致、工作区较新的版本仍在，以及 Git 钩子拒绝提交时正确报错。引擎与本地 HTTP 初始化组 6 项通过。
9. **任务详情会把未运行的测试标为通过。** 原接口将任务或评审通过视为测试通过。改为按本任务、本验证命令的退出码展示结果，保留旧运行实际记录的门禁失败。无回执、失败后评审通过、重跑成功均通过本地 HTTP 验证；另核验空白错误说明可在中英两种语言下正常返回。见 `web_server.py` 和 `tests/test_guided_api.py`。
10. **会诊阶段跳过硬性运行预算。** 将单次授权设为 1 次模型调用，隔离引擎在旧版实际派发了 5 次。现在专家、综合者及其后备供应商与普通任务共用派发前检查；启用上限时逐次记录耗时、调用和费用，汇总会诊事件不会重复计费。暂停后复用相同阵容已完成的报告和已记录的失败，让一次授权也能逐位推进。回归使用替身供应商，连续四份单次额度完成三位专家和一次综合，每次触限均保留暂停状态；另验证首位专家失败后恢复会转至下一位。预算、会诊、报告和冲突处理组 68 项通过。涉及 `engine.py`、`panel.py`、`schemas.py`、`report.py` 及 `tests/test_limit_circuit_breaker.py`。
11. **同名 Git 标签会被误认作分支。** 临时仓库实际只有 `trunk` 分支，旧版因存在 `main` 标签返回了错误基线，还会跳过创建同名开发分支。`git_ops.py` 改为检查 `refs/heads/`，分支起点优先解析本地分支，合并使用明确的来源分支。临时仓库实测从正确基线创建开发分支和任务工作树，任务 HEAD 确认为分支引用。
12. **运行证据可能串到另一条运行。** 在临时数据库把第一条记录的快照指针误设为第二条的快照，原 HTTP 接口返回了第二条 RFC。现在引擎和 Studio 核对快照归属，产物读取检查普通文件及实际路径，会诊记录也会检查目录本身。快照、会诊和证据组 44 项，43 项通过、1 项因本机没有文件符号链接权限跳过。新增真实 HTTP 反例与正常父子快照均通过。
13. **并发创建分支时可能覆盖另一个所有者的提交。** 测试在读取 RFC 的同时，让另一个 Git 操作创建同名分支。旧实现随后强制移动该引用。新实现使用 Git 的排他分支创建，成功后才登记可回退的引用。竞态、分支创建失败、SQLite 插入失败三个回归通过，核验了原引用、父运行和快照清理。
14. **切换工作区可与恢复运行或人工批准交错。** 测试从真实本地 HTTP 请求进入，在守护进程派发点检查是否仍保留原工作区。旧版两个入口均允许此时切换。现在它们使用现有启动锁，将运行状态写入和守护进程派发放在同一次工作区操作内；只读产物接口从运行记录取得仓库路径。恢复与批准回归通过。
- **阶段验证** 09:38 PST 启动的后端快照全量测试共 1,278 项，其中 7 项跳过，其余通过。测试进程使用项目已有 Windows 约定 `GIT_CONFIG_COUNT=0`，用于隔离宿主 Git 空配置环境变量。未设置此变量的首次运行出现大量 Git 环境错误。阶段结果见 `.baton/logs/20261201-093317-repair-suite.txt`。前端 105 个测试文件共 1,346 项通过，TypeScript 类型检查通过，生产构建在独立输出目录通过；Vite 提示入口块超过 500 kB。
15. **任务门禁可将白名单外的产物带入运行分支。** 允许范围只有 `greeting.txt` 时，旧版把门禁写出的 `verify-output.txt` 一并提交。现在从工作树和暂存区按实际 Git 路径选取可提交内容，并对照共同祖先排除已被工作者提前提交的临时状态。真实引擎走到最终验收，结果分支只含授权文件。含运行状态预提交和 Git 特殊文件名在内的相关组 16 项通过。
16. **普通控制操作可以重开终态或派发不存在的运行。** 旧版对已完成运行的暂停请求返回 200，MCP 对不存在的运行也会报告成功并调用两次模拟守护进程。数据库现原子检查暂停、恢复与人工决策的前置条件，并在同一事务记录决策。真实 HTTP 的已完成和失败运行都返回 409，MCP 对三种无效请求均拒绝，派发次数为零。
17. **旧运行可能回退错误分支。** 验收后把默认分支从 `main` 改成同一提交上的 `release`，旧实现会移动 `release`。现在使用批准事件记录的基准分支及提交，并使用带预期旧值的引用更新。真实 HTTP 回退后，`release` 保留原提交，`main` 恢复到批准前的提交。
18. **中文标识的任务产物无法查看。** 旧版能执行中文任务并记录输出，但读取产物时只接受 ASCII 名字，摘要也随之丢失。产物与专家报告读取现与写入端共享可移植标识校验；合法中文、已有记录及路径限制均由回归覆盖，产物组 6 项通过。
- **阶段验证** 09:48 PST 启动的后端全量共 1,284 项，7 项跳过，其余通过，见 `.baton/logs/20261201-0948-repair-suite.txt`。另用真实 CLI 子进程验证输入缓冲区阻塞时仍能触发硬超时。生产构建的浏览器走查尝试连接隔离 Studio 时，内置浏览器无法核验管理员网络策略，页面没有打开；任务详情已完成 HTTP 验证，界面视觉验收待补。当前变更在主工作树中，未提交、未推送、未部署。
19. **HTTP 供应商认证信息可能被转发或写入诊断。** 核对本机标准库和请求对象后，确认旧版把认证头放入了重定向可复制的集合；自定义认证头值被供应商回显时也会出现在错误或输出文件中。新实现将所有配置头限定于原始请求，对已知认证头值脱敏，探测和命令摘要省略 URL 用户信息、查询和片段。使用测试凭据、模拟发送器和本地 HTTP 替身验证。带版本查询的服务地址也改为先拼接接口路径，再保留查询参数。见 `http_provider.py`、`credentials.py` 和 `tests/test_http_provider.py`。
20. **格式错误的计划字段可能变成另一套执行约束。** 旧版把单个字符串当列表逐字符拆开，空值则产生未处理的类型异常。`schemas.py` 要求路径许可、依赖、验收条目及门禁命令均为字符串数组，错误会指明字段并进入规划器已有的纠错流程。另将任务依赖环验证改为迭代算法，1,800 个任务的合法链被接受，同长度的环返回明确错误。计划与规模/精简流程组 17 项通过。
21. **示例文件可从任务工作树外读入模型提示。** 旧版还会尝试把目录当成文件，并先读完整文件再截断。`engine.py` 现先检查文件归属和类型，再只读取前 6,000 个字符。用本地示例、目录和另一份隔离测试文件验证，过程没有模型调用。结合 HTTP、凭据和计划校验的最新定向回归共 85 项通过。
22. **并发限流响应会缩短供应商要求的等待时间。** 旧版可用随后到达的 1 秒响应覆盖仍有效的 60 秒冷却，另一个刚成功的调用也可清除它。SQLite 现在串行更新命中数和退避步数，保留较晚的冷却到期时间；取得供应商执行名额后重新核对冷却，成功回包仅重置已到期的窗口。冷却、通知、HTTP 引擎和预算组 44 项通过。
23. **更新自举运行器会先删除目标目录。** 在普通笔记目录和复制中途失败的临时场景中，旧版分别覆盖了目录和失去了先前运行器。现在先在同一文件系统构建完整副本，拒绝源目录、重定向目录和非运行器目录，再切换目标。刷新已有专用运行器时，会把旧版连同本地增补保存在同级 `<目录名>.previous-*/runner`，输出恢复路径；备份容器自带 Git 忽略规则。四项专用回归通过，包括两次连续刷新。测试操作仅针对临时目标。
24. **案例导出审计失败时仍向客户端发送完整内容。** CLI 原先会拦下该导出，HTTP 仍返回原始包。现在服务端返回 422 和脱敏统计；Studio 显示统计并禁用下载、复制和预览。脱敏和最终审计也覆盖支持的环境变量、所选凭据文件以及配置供应商的认证头。真实本地 HTTP 及挂载组件均覆盖失败路径。导出、HTTP 和凭据组 120 项通过；前端全量 105 个文件、1,347 项通过，类型检查及独立生产构建通过。
25. **MCP 验收包可能展示错误的 Git 差异。** 带修订的运行实际在独立分支有两次变更，原接口比较默认开发分支，返回空差异。现在谱系运行按根运行起点和本次记录的结果提交比较，显式比较相同提交时也不会混入工作区草稿。临时仓库的父、子修订均出现在验收包中，本地草稿未出现。
26. **预生成计划缺失时可能意外调用模型。** 原实现会先会诊，随后尝试重新规划。现在启动时验证文件存在，执行或恢复前再次检查；CLI 和 MCP 都能从所选仓库解析相对计划路径，保留调用目录中已有文件的兼容入口。用临时仓库验证了启动后移走计划时，专家与规划器调用均为零，运行标为失败。
27. **工作树中的目录联接可能把共享依赖挂到另一个项目。** 在 Windows 用两个临时目录和真实 NTFS 联接证实，原挂载会修改另一个目录。现在挂载和移除均核实工作树自己的 `web` 目录，Windows 使用系统联接 API，并兼容 Python 3.11 的联接识别。快照和挂载回归共 6 项通过。
28. **运行快照的读写位置可能不一致。** 两种创建入口原来都能在已重定向的运行目录写入文件，旧入口还接受 Windows 设备名等不适合作为存储或分支名的运行 ID。创建、执行和恢复现在使用同一目录校验。Windows 真实联接用例确认被拒绝后，另一目录和运行表均为空。
29. **缺失的运行分支可能被同名标签替代。** 旧版把缺分支的运行送进了最终验收，旧式批准流程在正常分支与标签同名时又会误报占用。现在引擎和 HTTP 接口用完整分支引用核验。两个反例均通过，覆盖缺分支时零工作派发和标签与基准分支并存时的正常批准。
30. **案例包漏算会诊用量。** 一个有 420 个输入、280 个输出 token 的历史案例原先导出为零。现在案例和战报复用会诊计费转换，按记录计入 0.014 美元，已逐次计量的新记录只算一次。历史案例、战报及分支回归组 8 项通过。
- **阶段验证** 10:00 PST 启动的后端全量共 1,294 项，7 项跳过，其余通过，见 `.baton/logs/20261201-1000-repair-suite.txt`。工作树仍在 `main`，修复尚未部署。后续条目使用各自列出的定向验证。
31. **评审结果可能被记到错误任务。** 旧版接受给另一任务的 PASS，也会将非有限置信度写入 JSON，遇到部分损坏字段时直接抛出普通异常。现在核对显式评审目标，校验置信度、阻塞问题和意见列表，再进入现有的异常评审处理流程；省略目标时仍绑定当前任务。原来八个无效输入子例全部失败或抛错，修复后通过。
32. **人工升级被下一次任务派发覆盖。** 已有两次尝试的任务通过 MCP 升级后，原引擎仍发给普通工作者，并复用了第一次尝试的产物名。现在派发沿用持久化的升级角色、尝试号及重试计数；升级操作在 SQLite 事务内核对运行与任务状态并记录事件。真实 Git/SQLite 加模型替身验证实际派给专职执行者，从第三次尝试开始，已完成任务保持原状态。
- **回退参考** 已保存 10:23 代码、测试和谱系契约补丁 `.baton/logs/20261201-1023-repair-code.patch`，193,001 字节，SHA-256 为 `8ef35447e7ab4efbe600800ada9eff761966acaab750e1e0dd690cd5e099381e`，生成时 `git apply --reverse --check` 通过。补丁基线为 `b22eee5`，不含日志及此前已有的本地配置；后续新增差异以工作树和续记为准。本阶段另在现行谱系契约补充了计划字段、快照归属和验收包比较范围。
33. **保存内置密钥会删除自定义供应商凭据。** 在隔离凭据文件中更新一个内置键，原实现会丢掉自定义 API 键和已有元数据。现在保存操作合并完整文档，公开状态继续按支持键筛选和遮盖。使用测试凭据核对原字段逐项保留，输出不含自定义值。
34. **保存阵容可能覆盖其他方案或损坏文件。** 原服务在本地 JSON 损坏时用新数据覆盖旧内容，也会在按 ID 重命名时选中同名的另一份方案。现在文件损坏返回可识别错误并保留原字节；指定 ID 的重命名遇到重名返回 409，无 ID 时保留原有按名更新行为。通过临时 HTTP 服务核对两份阵容与损坏文件。凭据、阵容和相关接口组 61 项通过。
35. **Studio 接收 JSON 请求时缺少大小和接收时限。** 服务现按请求体字节数限制为 8 MiB，并在 30 秒截止时间内分块读取；超限返回 413，超时返回 408。通过缩小测试边界验证恰好等于上限、超出一字节和截止时间已到三种情况，相关 API 组 42 项通过。限制已记入 `docs/SECURITY.md`。
36. **批准或备份恢复仍可能覆盖被 Git 忽略的本地文件。** 对照实验中 `reset --keep` 改写了临时配置，`read-tree --dry-run` 也未报告冲突。现在备份恢复通过保护忽略文件的 Git 检出更新分支；旧式批准先在独立工作树构造 squash 提交，再和谱系批准一样核对来源与基准引用，安全检出后才移动引用。四项真实 Git/HTTP 回归通过，覆盖保留个人草稿、恢复原分支以及同名标签场景。本条补充第 3、17 和 29 项。
37. **热加载并发上限会遗漏运行中的调用。** 一次调用尚未返回时将并发上限从 2 改为 1，旧版随即启动第二次调用。现在按供应商持续跟踪在途名额，重读配置后仍会等待已有调用释放。替身传输验证第二次调用在释放后才开始，相关组 9 项通过。
- **阶段验证** 10:17 PST 启动的后端全量共 1,310 项，7 项跳过，其余通过，见 `.baton/logs/20261201-1017-repair-suite.txt`。第 33–37 项的后续改动使用本条所列定向验证。
38. **分离启动的守护进程可能导入另一份 VibeBaton。** 旧命令会切换到目标仓库后按 Python 默认模块路径启动，未锁定发起端的运行器。现在用 `-P` 启动，将本次运行器的包目录置于子进程模块路径首位，并将继承的相对路径固定为绝对路径。启动失败时日志句柄也由上下文关闭。Windows 真实子进程在新的临时 Git 仓库完成规划、施工、复核及两条机械门禁，结果文件为 `B`，门禁退出码均为 0，主分支未移动，执行锁已释放，最终状态为 `READY_FOR_FINAL_GATE`。模型 CLI 为本地替身。
39. **共享 SQLite 的项目可能显示或控制对方的运行。** 在同一表登记两个临时仓库后，旧 Studio 把后登记的外部运行列为本项目最新运行，MCP 也能暂停它。Studio、CLI、MCP 现在按所选仓库打开运行查询，历史、最新运行、晨报和控制使用同一归属；跨仓库的修订链会报错。HTTP 的运行、RFC、案例导出及暂停请求均对非本项目 ID 返回 404，MCP 控制也拒绝，外部运行状态保持 PENDING。谱系数据库、晨报与收件箱等 38 项通过。
40. **两个进程同时保存不同凭据时会丢掉一份更新。** 两个真实 Python 子进程分别更新临时凭据文件的两个键，旧版最终只有一个。现在读、合并、原子替换共同受操作系统文件锁保护；锁文件与凭据文件同目录，内容为空，进程退出会释放锁。Windows 双进程回归、凭据保护和标准库检查等 41 项通过。
- **补充验证** 第 36 项相关的旧式批准、谱系批准、备份和真实 Git 回退场景另跑 80 项通过，见 `.baton/logs/20261201-1035-git-finalization.txt`。

<a id="20261202-084100-repair-closeout"></a>
### [20261202-084100-repair-closeout] 主分支缺陷修复收尾

- 2026-12-02 PST。基线为 `main` 的 `b22eee5`。收拢既有 Git 与运行隔离、执行与状态恢复、本地 API 与 Studio 修复，保留相关测试和 `REPAIR_REPORT.md` 的后续记录。
- `.baton/baton.toml`、`.baton/guided/session.json`、`HANDOFF_PHASE2.md` 与 `docs/budget_lineup_plan.md` 为接手前已有的配置、运行状态和独立草稿，保留在本地工作区。
- 前端 105 个测试文件、1,367 项通过，`npm run typecheck` 与 `npm run build -- --configLoader runner` 通过。生产构建提示入口块超过 500 kB。内置浏览器两次因无法核验管理员策略拒绝打开隔离预览，界面实测待补。真实模型与生产部署未运行。
- Windows 后端用当前源码及 `GIT_CONFIG_COUNT=0` 复核。单进程运行停滞，开启诊断的重试以 `0xC0000005` 退出。改为独立进程逐模块运行后，91 个模块共 1,377 项，1,370 项通过，7 项跳过。逐模块输出位于 `%TEMP%/vibebaton-final-python-modules/`。
- 并发合并回归初跑触发 5 秒超时。调整 `tests/test_wave1_engine_git_db.py` 的同步顺序，让兄弟任务先完成工作树准备、合并线程再等到取消请求；超时仅用于防止测试挂起。真实 Git 合并、任务状态及里程碑修复复用断言均保留，复测该模块 12 项通过。
- 状态为已自测、待用户验收。交付范围为 `main` 本地提交，回退基线为 `b22eee5`。另见本提交的 Git 历史。



<a id="20261202-unslop-studio-pass"></a>
### [20261202-unslop-studio-pass] 按 Unslop 九遍规则去除 Studio 的“AI 味”

- **目的与范围** 2026-12-02。用户要求用 heydamir/unslop（CC BY 4.0）技能处理 Studio 界面“AI 味太重”的问题，选择九遍全做。为避开主工作树上 81 个未提交文件，在独立 worktree `D:\Projects\VibeBaton-unslop`（分支 `unslop`，基于 `b22eee5`）施工，`node_modules` 以联接指向主树。未安装插件，直接按其规则文件执行。不改功能、不改内容顺序、不编造数据。
- **方向** 产品：本地多模型接力编程调度台。气质：克制、工单感、可追溯。世界：调度室、交接单、终端。重点：运行画布与终审区。签名：唯一强调色铜色“接力棒”，用于 logo、节点左侧条、溯源线当前段、蓝图已明确条目。
- **颜色、字体与 logo** `index.css` 把偏蓝的 slate 灰阶换成中性偏暖的石墨灰阶，两套主题同步；边框改为 8–9% 发丝线，暗色深度靠表面层级。状态色降低饱和度。`--decor-tier` 由紫色改为铜色。字体由未加载的 Inter 改为系统字体栈（Segoe UI Variable / 苹方 / 微软雅黑）。新增 `--ease`、`--dur-press`、`--dur-menu` 令牌。`BrandMark.tsx`、`favicon.svg` 去掉蓝紫渐变，改为扁平墨色方块加铜色接力棒；`icon-*.png` 由无头 Chrome 从 SVG 重新渲染，`favicon.ico` 内嵌 PNG 重建，`manifest.webmanifest` 主题色同步。
- **文案** `messages.ts` 中 165 个英文首字母大写标签改为句首大写，保留产品名、功能名（Workflow Lab、Term Lens、Recipe Plaza、Battle Report）、阶段名（Blueprint、Build、Sign-Off）、缩写与按键名。去掉拟人化的 AI partner / AI team（改为 architect model、models、lineup、run），中英同步。删去“零门槛、超低成本！”“一键”等宣传语；入门预设描述在 `presets/starter_2tier.baton.json`、`web/src/data/presets/starter_2tier.ts`、`i18n/presets.ts` 三处同步改写。“Lineage time machine / 谱系时间机器”改为“Revision history / 修订历史”，`docs/TUTORIAL.md` 同步。15 个测试文件中写死的旧文案按 diff 自动生成的对照表更新。
- **图标、动效、间距** 节点并行徽标去掉 ⚡。去掉节点呼吸光晕、徽标闪烁、计时脉冲、重试脉冲四个循环动画，改为静态描边（重试为虚线）；保留表示真正运行中的小圆点与加载转圈。`transition-all` 全部改为只过渡颜色或边框/阴影；去掉连接点悬停放大 1.25 倍和侧栏卡片悬停上浮。CSS 中 padding/margin/gap 的 368 处 rem 值吸附到 4px 网格（8px 以下为 2px 步长）。
- **布局与细节** 左侧阶段标题从 `--fs-stage` 降为 `--fs-title`。顶栏的命令面板、Term Lens、设置按钮由描边改为 ghost。蓝图的架构模型栏去掉外框，清单改为细线分隔的行。签收页结果分组去掉第三层框，改为细线分栏；KPI 由三张等宽卡片改为一条带分隔线的横条，数字左对齐；溯源摘要改为接力线样式。
- **放弃的方案** 未重命名 Battle Report 等功能名（属于产品定义）。未打包网页字体（会新增依赖和离线资源）。未改设置页 Providers 的徽章胶囊和卡中卡、修订历史的可点选盒子、示例卡片等宽排列，留待下一轮。
- **验证** Vitest 105 文件 1346 项全部通过；生产构建成功。以演示仓库副本在 7891 端口起独立服务，用无头 Chrome 截取 Blueprint、Sign-Off、Workflow Lab、设置偏好、Providers 共 12 张改动前后对比图（明暗两套主题），存于会话临时目录。Python 全量与类型检查结果见同轮汇报。未提交、未合并、未推送，状态为已自测，待用户验收。


<a id="20261202-unslop-studio-pass-2"></a>
### [20261202-unslop-studio-pass-2] Unslop 第二轮：补齐 Providers、修订历史、示例按钮与图标尺寸

- **目的** 用户要求把[第一轮](#20261202-unslop-studio-pass)留下的几处也改掉。仍在 worktree `unslop` 上，未提交。
- **修改** `GuidedSetupStep.css`：工具列表改为细线分隔的行；Official/Community 与就绪状态由胶囊改为安静文字，状态前加 6px 圆点（就绪为正文强色，待处理为等待色）；版本号与路径去底色、用等宽；“5/9 ready”计数去胶囊；筛选按钮改为 8px 圆角、选中仅换表面色。`SettingsCentre.css`：设置面板内的分区卡片去框，消除卡套卡。`LineageTimeMachine.css`：修订历史可选项改为接力线上的站点（顶部 2px 线，选中为铜色加表面色），保留按钮语义与键盘焦点环。`GuidedBrainstormStep.css`：示例由等宽网格卡片改为按内容宽度换行的按钮。另把同一行内写法的 15 处 padding/margin/gap 补吸附到 4px 网格。
- **图标尺寸** 上一轮重建的 `favicon.ico` 只含 4 个尺寸，导致 `test_desktop_app…test_multi_resolution_icons_and_manifest_exist` 与 `test_web_fullstack…test_serves_multi_resolution_favicon` 失败。改为由 SVG 渲染 16/24/32/40/48/64/128/256 八个 PNG 帧重建，两项单测通过。
- **验证** Vitest 105 文件 1346 项通过；`tsc --noEmit` 通过；生产构建通过。Python 全量（修图标前）1273 项，仅上述 2 项失败、8 项跳过；首次全量另有 2 个 error，重跑消失，属已知偶发项。Providers、签收、蓝图明暗两套主题截图已对比。未提交、未合并、未推送，状态为已自测，待用户验收。


<a id="20261202-unslop-commit"></a>
### [20261202-unslop-commit] Unslop 两轮改动提交到 unslop 分支

- 用户确认后，把[第一轮](#20261202-unslop-studio-pass)与[第二轮](#20261202-unslop-studio-pass-2)改动作为一次提交 `788d5e2` 落在 worktree `D:\Projects\VibeBaton-unslop` 的 `unslop` 分支（基线 `b22eee5`）。未合并到 main，未推送；主工作树的未提交改动未触碰。状态仍为待用户验收。


<a id="20261202-signoff-model-translation"></a>
### [20261202-signoff-model-translation] 验收页去掉“具体要求见原始记录”占位，改为模型翻译并按运行缓存

- **目的** 用户反馈中文“验收”页出现大量“具体要求见原始记录”，易用性极差，要求修复并避免 AI 味。原因：`engineeringText` 只靠内置词典翻译，词典翻不了的英文条目一律换成占位句或“任务涉及……”的主题摘要（[20261201-090742-signoff-layout-bilingual](#20261201-090742-signoff-layout-bilingual) 为保证中文正文无拉丁字母所做的设计）。用户在“只显示原文 / 调模型翻译后缓存”中选了后者。
- **后端** 新增 `src/vibebaton/translation.py`：`translate_texts` 去重、跳过超过 2000 字的文本、单次最多 400 条、每批 40 条调用模型，要求只返回 `{"translations":[{"id","text"}]}`；回复里没有目标语言文字的条目不算译文。结果按语言缓存到 `.baton/runs/<run>/translations.json`（已被 gitignore），原子写入、同一路径加锁；缓存命中不再调模型。`web_server.py` 新增 `POST /api/runs/<id>/translations`，无模型（离线开关或无就绪角色）返回 `unavailable`，模型报错返回 `failed` 并按 `_safe_error` 脱敏；把蓝图里“选定架构模型”的调度逻辑提成 `_l0_dispatch`，与建议绑定接口共用。
- **前端** `engineeringText.ts` 删去占位句、主题摘要和文件主题推断，顺序改为：词典 → 模型译文 → 原文。`signOffOutcome.ts` 汇总未翻译条目；条件标题先整句翻译（与证据表共用同一条缓存），译好后才把门禁命令换成“自动检查”，未译时保持原句完整，避免出现“自动检查 prints …”这种半中半英；替换后去掉汉字之间多出的空格。`GuidedSignOffPanel.tsx` 每个运行、每种语言只请求一次，翻译中显示“正在翻译 N 条英文记录。”，翻译不可用时显示一行“暂时无法翻译，部分条目显示英文原文。”；`EvidenceMatrix.tsx`、`SignOffOutcomeCard.tsx`、`GuidedWorkbench.tsx`、`api/client.ts`、`messages.ts` 相应接线。
- **放弃的方案** 未扩充词典来覆盖更多句子（覆盖不全，仍会落回占位）；未在启动运行时预先翻译全部文本（多出模型开销，且大多数运行不会以另一种语言查看）。
- **测试** 新增 `tests/test_translation.py`（缓存复用、部分译文、无模型、模型报错、分批、非法语言、接口校验与 404）、`engineeringText.test.ts`，`signOffOutcome.test.ts` 与 `GuidedSignOffPanel.test.ts` 各补用例，断言不再出现占位句。
- **验证** Vitest 1354 项全部通过，`tsc --noEmit` 与生产构建通过；Python 全量 1281 项通过（8 项跳过）。在 7891 演示服务上用无头 Chrome 查看中文验收页：演示桩模型未通过就绪检查时，页面显示英文原文并提示一行，无占位句；在运行目录预置缓存后，完成/未完成列表与证据表均显示中文，“自动检查打印问候语并成功退出。”拼接正确。真实模型调用只经单测覆盖（桩模型就绪检查失败），未在真实 CLI 上实测。


<a id="20261202-101900-wave2-selfhost-general-fixes"></a>
### [20261202-101900-wave2-selfhost-general-fixes] 原生自举完成第二阶段一般缺陷修复与全量门禁收口

- **时间与模型接力分工**：2026-12-02 10:19 PST。在前序第 1–40 项与阶段一高危安全/死锁修复（`REPAIR_REPORT.md` 第 41–62 项）基础上，经 `.bootstrap-runner` 原生自举调度器并发运行 4 路 `dsh_opencode:deepseek-v4.1-flash@max`（`BULK-T1`–`BULK-T4`）与 `codex_sub:gpt-6.2-sol@max`（`CORE-T1`、`CORE-T2`），由 `gemini-4-carbon@medium` 执行 L0 契约对齐与全量核验。
- **阶段二修复范围（`REPAIR_REPORT.md` 第 63–81 项）**：修复中文验收证据表回执目标编号丢失、会诊提案跳转焦点残留、接力泳道坐标越界、挂起态 `AudioContext` 泄漏、液态主题独立控制器阶段重置；修复计费时钟微回拨重复统计、未逐次计量会诊费率与战报总计对账、任务重试耗时遮蔽、晨报畸形游标容错与英文表格转义；修复 `extract_json_object` 散文花括号解析、重试上限 `SchemaValidationError` 校验与前导 `-` 标识拦截；补齐空配置节与限流正则编译校验、`HotReloadConfig` 线程锁、`promote-seed` 目录内 `.gitignore` 与备份数上限裁剪、`baton run` 前置 RFC 文件检查；增强 Web 顶层 500 JSON 兜底与复杂 TOML 表头/多行字符串编辑；消除施工页只读接力图节点虚假未配置警告、接通实验室节点面板拖放落点并修复多层浮层 `Escape` 冒泡与独立抽屉焦点归还。
- **全量四道门禁与自举核验**：Python 全量发现 1,441 项（1,433 通过、8 跳过、0 失败）；Vitest 全量 106 文件 / 1,385 项通过；`tsc --noEmit` 零错误；`vite build --configLoader runner` 通过且零 `tsconfig.tsbuildinfo` 残留；`promote-seed` 已刷新 `.bootstrap-runner` 并保留最新 2 份 `.previous-*` 副本。四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状。逐项详情见 `REPAIR_REPORT.md`。


<a id="20261203-studio-icon-cache-bust"></a>
### [20261203-studio-icon-cache-bust] 应用窗口与任务栏仍显示旧图标：图标地址加版本号，标题栏改用新底色

- **目的** 用户反馈 7860 重启后图标不一致，确认是窗口/任务栏图标。核对 `favicon.svg`、`favicon.ico` 八个尺寸、各 PNG 与 `BrandMark.tsx` 已是同一新图形；不一致来自缓存：Edge `--app` 窗口按图标地址缓存 favicon，地址未变就沿用旧的蓝紫图标；桌面快捷方式指向同一 `favicon.ico` 路径，Windows 图标缓存也是旧图。另发现 `index.html` 的 `theme-color` 仍是旧的偏蓝色 `#0b0e14` / `#f3f5f9`，Edge 应用窗口标题栏用它，与石墨色页面不一致。
- **修改** `web/index.html` 与 `web/public/manifest.webmanifest` 的图标地址加 `?v=20261202`，服务端按路径取文件、忽略查询串；`theme-color` 改为 `--background` 的 `#111110` / `#f4f4f1`；`tests/test_web_fullstack.py` 两处写死的地址断言同步。本机执行 `ie4uinit -show` 刷新图标缓存（不入库）。
- **放弃的方案** 未改图标文件名（会牵动 `launch-studio.ps1` 快捷方式与多处测试）；未按文件哈希自动生成版本号（只用一次，不值得加构建步骤），以后重画图标需手动改版本号。
- **验证** `test_web_fullstack`、`test_desktop_app`、`test_web_server` 共 97 项通过；生产构建通过；7860 重启后首页与 `web/dist` 一致，带版本号的 `icon-256.png`、`favicon.ico`、`favicon.svg` 与源文件逐字节一致。用户未授权截屏，任务栏与窗口的实际显示未亲眼确认，需关闭旧窗口后从快捷方式重开查看。


<a id="20261203-wave2-p8-closeout-and-gemini-rfc"></a>
### [20261203-wave2-p8-closeout-and-gemini-rfc] 工作树阶段二修复收口、Phase 8 归档与 `Gemini_RFC` 草稿起草

- **目的**：按用户指令（1）完成当前工作树改动与 Studio Workbench Phase 8 的收口归档；（2）按商定修正方案起草新 RFC `Gemini_RFC`（不覆盖现行 `.baton/00_RFC.md`，不开工）。
- **收口与归档内容**：
  - 将主工作树内已合入 `9e4698b`（Unslop 与图标版本号修复）之上的阶段二一般缺陷修复（`REPAIR_REPORT.md` 第 63–81 项及对应后端/前端代码与回归测试）重新验证后正式提交，并运行 `promote-seed` 刷新 `.bootstrap-runner`。
  - 新增 `docs/RFC_STUDIO_WORKBENCH_P8.md` 作为已交付验收的 Phase 8 归档副本并同步 `AGENTS.md` 索引；按用户「不覆盖现有 RFC」要求，`.baton/00_RFC.md` 保持原字节不变。
  - 四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状不触碰。
- **新草稿 `docs/Gemini_RFC.md`（未提交、未开工）**：
  - 范围涵盖两部分：（A）蓝图粘贴快车道 `!safe_for_overnight` 时的四项无损补救（`Continue in chat / 带草稿转入对话`、`Insert RFC template / Add missing sections` 追加缺失章节而不覆盖原稿且未填占位符拦停就绪、`Copy formatting prompt` 携带工作区真实候选测试命令与当前草稿、`Format as RFC` 按 `standard > eco > flagship` 默认就绪模型受控重组并提供一键恢复原稿）；（B）专家小组两轮并行 `Cross-review / 交叉复核`（仅 `>= 2` 个不同模型可开，拨动开关先展开行内额度确认栏列出 `6`/`7` 次精确调用账单并经显式确认才生效，第 2 轮并行互审绝不自审，结果写入 `trace.json` 的 `peer_reviews`）。全程约束遵循 `heydamir/unslop`（CC BY 4.0）与 Phase 4 视觉令牌。
- **验证与交付状态**：
  - 工作树门禁：`tsc --noEmit` 零错误；Vitest `107` 文件 / `1,393` 项全绿；`vite build --configLoader runner` 通过；Python 阶段二、Phase 8、RFC 检查器、全栈与桌面应用共 `167` 项定向核验通过（跳过 2 项）。
  - 草稿自检：`rfc_checker.check_rfc_readiness` 评分 `100/100`（`safe_for_overnight: true`、缺失章节 `[]`、警告 `[]`），提取 4 条验证命令与 18 条验收标准。
  - 回退标签 `pre-wave2-p8-closeout-20261203` 指向 `9e4698b`，本地提交至 `main` 并快进同步本地 `dev`，未推送远端；`docs/Gemini_RFC.md` 保留在本地待用户审阅确认，未开工。

<a id="20261203-091326-codex-rfc-draft"></a>
### [20261203-091326-codex-rfc-draft] 粘贴草稿整理与专家交叉复核候选 RFC

- 2026-12-03 09:13 PST，在本地 `main` 的 `4bf3701` 上按用户授权交付 [Codex 候选 RFC](docs/Codex_RFC.md)。授权范围为起草文档。
- 四期分别交付自助整理、模型整理与 Markdown 下载、专家独立互审、启动前弹窗与结果抽屉。保留完整模板与原稿，以实际应答型号排除自审，调用数按阵容计算。视觉约定参照 Damir Sokolovsky 的 Unslop（CC BY 4.0）及 Studio Phase 4。
- 文档自检通过。项目解析器识别五个标准章节、18 条连续编号的验收条件、4 条后续验证命令，就绪分 100/100、零警告。已核对分期引用和 11 处仓库内链接。草稿 SHA-256 为 `02a9e29556c2b58be275aec0670de560e1ea3d0e63f497a81fd113d7fc1e7816`。
- 正式 RFC 与 Gemini 原稿的写前写后哈希均一致。状态为草稿已自检、待用户审阅，功能未开工。产品测试、模型调用与界面走查留待立项后执行。本轮无 Git 提交。撤回本草案仅涉及新增文档，后续决定按本记录 ID 续记。

<a id="20261203-093553-claude-rfc-draft"></a>
### [20261203-093553-claude-rfc-draft] 粘贴草稿整理与专家交叉复核候选 RFC（Claude 稿）

- 2026-12-03，在本地 `main` 的 `4bf3701` 上按用户要求新增 [Claude 候选 RFC](docs/Claude_RFC.md)。用户先要求对照 Gemini、Codex 两稿评估其原始方案，随后明确“不要合并版，单独写一份”。本轮只新增文档，未改代码、未动 `.baton/00_RFC.md` 和另外两稿。
- 与用户原始方案的主要分歧：不采用“串行接力、每个模型验证三遍”，改为初审后一轮并行互审（三型号 7 次调用、两型号 6 次，串行三遍至少 10 次）。理由是三型号时一轮互审已全覆盖，第三遍回到作者自审；串行使后审者趋同且耗时约三倍。
- 与另外两稿的取舍：按用户要求保留弹窗确认（抓取 Unslop 原文 `skills/unslop/SKILL.md` 核对，其中没有关于弹窗或嵌套卡片的规则，Gemini 稿的“行内确认优于弹窗”不是 Unslop 规则）；开启复核的运行不走备用型号以避免自审（`CLIResult` 不带实际应答型号，追踪它需改引擎，放弃 Codex 的重新分组方案）；不做仓库清单命令探测；默认整理型号固定为标准、经济、旗舰；`safe_for_overnight` 收紧为验收命令块内须有命令；界面开关排在引擎对比记录和用户确认之后。
- 验证：`check_rfc_readiness` 得分 100/100、`safe_for_overnight: true`、零警告、缺失章节为空；`extract_verification_commands` 取到 4 条命令；16 条验收编号连续；文内仓库链接指向的文件均存在。未运行产品测试（无代码改动）。状态为草稿待审阅、未开工，本轮无 Git 提交。


<a id="20261203-094700-merged-rfc-final"></a>
### [20261203-094700-merged-rfc-final] 综合三稿输出最终合并版 RFC（`docs/Merged_RFC.md`）

- **目的**：经用户审阅三稿整合说明后，将 [Gemini 稿](docs/Gemini_RFC.md)、[Codex 稿](docs/Codex_RFC.md) 与 [Claude 稿](docs/Claude_RFC.md) 定稿合并为 [最终合并版 RFC](docs/Merged_RFC.md)；保持 `.baton/00_RFC.md` 与三份原稿不动，未开工。
- **关键折中与定稿结论**：
  - **就绪判定收紧（采纳 Codex + Claude）**：`rfc_checker.py` 与前端 `offlineRfc.ts` 同步要求验收章节代码块至少含 1 条非槽位可执行命令，并拦截未填槽位标记。
  - **模型整理预览与文件下载（采纳 Codex + Claude）**：预算感知默认选型（`eco` 档优先经济款，其余优先标准款），工作区只读探测的候选命令仅标来源置于命令块外参考，结果先入右侧预览区并提供「采用」「恢复原稿」「下载 .md」。
  - **交叉复核确认弹窗与禁替补防自审（采纳用户原要求 + Claude + Codex）**：使用现有 `Modal.tsx` 在拨动开关时展示精确调用变化（`4 -> 6` 或 `4 -> 7`）与阵容限额，确认后生效、改阵容自动重置；复核运行禁用跨型号 `fallback` 以免修改 `CLIResult` 即可杜绝串号自审；区分 Unslop 九遍规则与 Studio Phase 4 布局约定。
- **验证**：`check_rfc_readiness` 评分 `100/100`、`safe_for_overnight: true`、零警告、缺失章节为空，且即使启用新槽位拦截规则后本文件仍无警告；提取 4 条验证命令与 18 条验收标准。未提交 Git，待用户授权替换 `.baton/00_RFC.md` 与启动施工。

<a id="20261203-095804-merged-rfc-three-fixes"></a>
### [20261203-095804-merged-rfc-three-fixes] 合并版 RFC 三处必改修正

- 2026-12-03，按用户指示只修 [合并版 RFC](docs/Merged_RFC.md) 审阅中列为“必须改”的三处，其余定义不清项未动，留待用户决定。
- 分期表与验收条目重新对应：M1 为 1–5，M2 为 6–8，M3 为 9–13，M4 为 14–15，新增“收尾”一行承接全局的 16–18（原表把第 9 条划给 M2、第 14 条划给无界面的 M3）。
- 占位符规则统一为 M1 的写法：只有围栏代码块之外的待填槽位令草稿未就绪。原 Constraints 写“内外均不含”，会使含模板样张的文档（包括本 RFC 自身）被判不可施工。
- 第 2 条与第 5 条验收的冲突，按“模板入口随整理动作栏显示与隐藏”处理（空稿或未就绪时可查看完整模板，已就绪时不显示）；这是 Claude 选的较简单一侧，用户可改为常驻。Goals 中“随时查看”同步改写。
- 验证：`check_rfc_readiness` 仍为 100/100、`safe_for_overnight: true`、零警告。仅改文档，无代码改动，无 Git 提交。

<a id="20261203-095955-merged-rfc-definitions"></a>
### [20261203-095955-merged-rfc-definitions] 合并版 RFC 定义不清项补全

- 2026-12-03，按用户指示补全 [合并版 RFC](docs/Merged_RFC.md) 中六处定义不清的内容。仅改文档，无代码改动，无 Git 提交。
- 候选命令探测：改为复用 `brainstorm.py` 已有的 `_detected_commands`（只读 `package.json` 与 `pyproject.toml`），写明提取规则与 20 条上限，删去 `Cargo.toml`、`go.mod`、`Makefile`、`.baton/baton.toml`。原因：仓库里已有同用途扫描，另写一套会出现两处规则不一致，且原稿未给出新清单的提取规则。接口定为 `GET /api/rfc/check-hints` 并归入 M1（原稿列在 M2 且写“或随检查返回”），接口不可用时提示词不含候选一节。
- 符号链接验收：无权创建符号链接的系统上跳过该用例并注明（Windows 非开发者模式常见）。
- 预览位置：原稿的“右侧预览区/左栏编辑器”改为动作栏正下方、与粘贴框同栏，不新增分栏。原因：粘贴框现为单栏，原稿未定义两栏布局及 375 px 排法。
- 默认整理型号：写明 `budget_profile` 三个取值各自的档位顺序，同档取下拉框中排最前的一项，不引入 Arena 排名。`max_quality` 不默认旗舰档是 Claude 的取舍。
- HTTP 复核型号：输入限定为 RFC 全文与首轮报告，不附带仓库文件，替换原稿未定义的“有界只读材料”。
- 备用型号：统一为“每次派发的 fallback 列表置空（含同型号其他渠道）”，消除“禁用备用型号”与“禁用跨型号 fallback”两种说法。
- 未动：M4 开工前是否需用户确认、对比记录使用真实模型的授权方式、Goals 中串行接力自审的表述、文末空的 Roadmap 小节。
- 验证：`check_rfc_readiness` 100/100、`safe_for_overnight: true`、零警告，4 条验收命令；已检索确认旧表述无残留。

<a id="20261203-100657-merged-rfc-review"></a>
### [20261203-100657-merged-rfc-review] 合并 RFC 四处修订与两条补充验收

- 2026-12-03 10:06 PST，在本地 `main` 的 `4bf3701` 上按用户授权修订 [合并 RFC](docs/Merged_RFC.md)。授权范围仅为文档与分期核对。
- 明确有效复核进入同一次综合、初审与复核 CLI 强制只读、服务端按用户确认的阵容与次数发车、两轮报告分目录保存。验收覆盖同次数换型号及 `cross_1` 席位与复核序号重合。
- 新增第 9 条（采用就绪稿后下载与恢复）和第 14 条（HTTP 可引用的正文证据以及仅有路径时的处理），相应更新 M4 抽屉展示与走查。M1 对应 1–5，M2 对应 6–9，M3 对应 10–15，M4 对应 16–17，收尾对应 18–20。
- 项目解析器核验五个标准章节、20 条连续验收、4 条未来施工验证命令，就绪分 100/100、零警告。分期无遗漏或重复，三处单条交叉引用与八处本地链接已核对。核对脚本首次按 LF 匹配 CRLF 表格时未识别分期，改按文本换行读取后复核通过，保留了文档原有 CRLF。
- 合并稿 SHA-256 由 `b66e4ea97eb69b3bc3d072a6e1518cdd4a86d58ae8d095cd1378c46f31c1f0d7` 变为 `fb4cc2ec71730b4a7e13799a902e29ba02fce0e18fba92c9f0efc1ceb6c00848`。正式 RFC 与三份原稿的前后哈希一致。文档已自检、待审阅，功能未开工，无提交。后续换代与施工另行授权。


<a id="20261203-174600-replan-decision-closeout"></a>
### [20261203-174600-replan-decision-closeout] 收口提交工作树存量改动（返工直接编辑原 RFC 与决策抽屉卡点摘要）

- **目的**：在启动 Studio Workbench Phase 9 自举施工前，按用户授权先收口主工作树中已完成的存量改动，消除后续 worktree 合并文件交集。
- **改动文件**：`src/vibebaton/{brainstorm.py,engine.py,git_ops.py,web_server.py}`、`tests/{test_brainstorm_hardening.py,test_core.py,test_engine_notifications.py,test_guided_session_api.py}`、`web/src/components/guided/{ContextDrawer.tsx,GuidedBrainstormStep.tsx,GuidedBrainstormStep.test.ts,GuidedDecisionModal.tsx,GuidedDecisionModal.css,GuidedDecisionModal.test.ts,GuidedWorkbench.tsx}`、`web/src/i18n/messages.ts`。
- **验证与提交**：`tsc --noEmit` 零错误；Vitest 6 套修改关联测试共 154 项全绿；`vite build --configLoader runner` 通过；Python 5 套修改关联测试共 90 项全绿。回退标签 `pre-replan-decision-closeout-20261203` 指向 `4bf3701`，提交至本地 `main`。


<a id="20261203-174700-rfc-studio-workbench-p9"></a>
### [20261203-174700-rfc-studio-workbench-p9] 新 RFC 立项并启动多模型自举施工：Studio Workbench Phase 9（粘贴草稿整理与专家交叉复核）

- **目的**：经用户确认授权，将三处修订后的 [最终合并版 RFC](docs/Merged_RFC.md) 正式换代写入 `.baton/00_RFC.md`（Phase 8 已于 `4bf3701` 归档至 `docs/RFC_STUDIO_WORKBENCH_P8.md`），保留 `docs/{Gemini,Codex,Claude,Merged}_RFC.md` 备查，同步更新 `AGENTS.md` 索引并刷新 `.bootstrap-runner`，随后通过 VibeBaton MCP `baton_start` 调度本机多模型阵容（Claude Fable/Opus + Codex Astra/Sol + DeepSeek V4.1 Flash）执行自举施工。
- **立项前自检**：`.baton/00_RFC.md` 经 `check_rfc_readiness` 核验评分 `100/100`、`safe_for_overnight: true`、零警告、提取 4 条验证命令与 20 条连续验收标准，文内全部相对链接在 `.baton/` 目录下解析有效；四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状。回退标签 `pre-rfc-p9-20261203` 记录换代前 `main`。

<a id="20261203-194629-m1-t6-rfc-draft-actions"></a>
### [20261203-194629-m1-t6-rfc-draft-actions] Studio Phase 9 M1 草稿动作集成

- 2026-12-03 19:46 PST，在 `baton/b2b3ff/m1-t6` 将候选命令提示和草稿携带接入蓝图工作台。实施范围为 M1-T6 文件白名单，对应 Phase 9 验收第 1–5 条。
- `web/src/components/inspector/launchWizard.ts` 监听页面中已挂载的草稿动作栏。Workbench 按工作区缓存首次提示请求，接口失败或演示模式以空提示构建提示词。草稿携带用文本指纹标识交接，复用已有的聊天切换和会话保存逻辑，保留历史、粘贴原稿和未发输入。原有人工确认继续使用既有阵容推荐与发车检查。`App.tsx` 在切入 Lab 时暂停可见性触发。
- `tests/test_rfc_draft_actions_fullstack.py` 通过临时工作区验证中文模板未就绪且可执行命令为空，根 `package.json` 返回带来源的两条候选，并核对检查、提示和两次草稿保存的模型派发及子进程调用数均为零。`web/src/components/guided/draftActionsFlow.test.ts` 挂载真实 Workbench 和粘贴组件，覆盖提示成功、接口拒绝、演示模式、动作栏显隐、模板、补章、两次往返及编辑后重新携带。前端测试模拟既有阵容推荐接口，该接口在实际环境可能执行 CLI 版本与认证探测。
- 沿用 M1-T1 的判定，正文命令、约束章命令、验收围栏内的槽位或非执行示例均不能充当可执行验收命令。旧样例记录列出 Python 的命令族、重复命令、编号及中英文标题，以及 TypeScript 的命令归一化、分数阈值和围栏样例。带真实围栏命令的示例继续覆盖就绪和计分阈值。[Python 旧样例](tests/fixtures/rfc_readiness/CHANGED_SAMPLES.md#python-旧样例) · [TypeScript 旧样例](tests/fixtures/rfc_readiness/CHANGED_SAMPLES.md#typescript-旧样例)
- 复跑两套白名单外的旧测试，共 51 项，报告 7 个失败和 3 个错误。受影响样例为 `test_wave2_bulk_t1.py` 的两条 `RFCAmbiguityFenceTests`，以及 `test_guided_session_api.py` 中复用正文命令作为验收的就绪、推荐和并发扫描样例。两套测试及其 Python 实现均与本工作树起点一致。[受影响测试名称与更新依据](tests/fixtures/rfc_readiness/CHANGED_SAMPLES.md#白名单外的回归)
- 新增全栈测试通过。RFC Python 测试 47 项通过、1 项因 Windows 禁止创建符号链接而跳过，越界解析替代用例通过。默认 Vitest 配置加载因共享依赖目录写入权限报 `EPERM`。改用 `npm.cmd --prefix web test -- --configLoader runner` 后 110 个文件、1,469 项通过。TypeScript 类型检查、生产构建和 `git diff --check` 通过。四个受保护本地路径经前后核查一致。
- 已自测，待用户验收。应用内浏览器工具在当前审批策略下不可用，本地无头浏览器的连接中断，实际剪贴板操作待验。Git 索引锁写入被工作区权限拒绝，交付保留在工作树中。起点提交 `cc4ee2e` 可用于核对本轮差异。验证生成的忽略缓存及临时目录因沙箱拒绝删除而保留。

<a id="20261203-201137-p9-m1-remediation"></a>
### [20261203-201137-p9-m1-remediation] Studio Phase 9 M1 返工与回归

- 2026-12-03 20:11 PST，在 `baton/b2b3ff/ms-m1-r1` 按 Phase 9 M1 验收第 1–5 条核对实现和既有回归。原评审 CLI 停滞，返回的阻塞项列表为空。原评审提示记录了五条机械门禁通过。
- Python 与 TypeScript 就绪检查在忽略待填槽位前识别独立的目录和环境设置步骤。命令提取跳过整个围栏，避免在缺少运行目录或环境配置时启动后续命令。中英文共享样例覆盖了有语言标签和无标签围栏。[共享样例](tests/fixtures/rfc_readiness/cases.json)
- `brainstorm.py` 的候选命令探测同时给出命令和来源。对话和提示接口共用这份结果，带空格和括号的子目录保留完整路径，并按 Bash 语法引用目录名和脚本名。[命令提示回归](tests/test_rfc_check_hints.py)
- 补章识别中英文加粗标题和行内正文。粘贴框的未就绪草稿在点击「为这份草稿准备发车」后才请求阵容推荐，随后的启动确认沿用既有流程。前端回归覆盖三个草稿操作与显式发车准备，检查操作期间阵容推荐、模型请求和启动请求均为零。[补章样例](web/src/components/inspector/wizard/rfcDraftTools.test.ts) · [草稿操作回归](web/src/components/guided/draftActionsFlow.test.ts)
- `test_guided_session_api.py` 和 `test_wave2_bulk_t1.py` 共 51 项通过。原样例因正文命令充当验收门禁出现 7 个失败和 3 个错误。依赖就绪的场景改用验收围栏命令，正文命令场景校验未就绪、无对话推荐及零模型可用性扫描。[原样例清单](tests/fixtures/rfc_readiness/CHANGED_SAMPLES.md#白名单外的回归)
- 五条门禁均通过。RFC 测试 49 项中 48 项通过，Windows 创建符号链接权限不足导致 1 项跳过，模拟越界解析通过。共享样例与主 RFC 的 LF 和 CRLF 版本合计 36 份输入，Python 与 TypeScript 的完整就绪响应及命令列表一致。新构建产物的全栈测试 5 项与标准库检查 2 项通过。Vitest 110 个文件、1,472 项通过，TypeScript 类型检查通过。PowerShell 使用 `npm.cmd`，Vitest 与生产构建使用 `--configLoader runner` 适配共享的只读依赖目录。
- Python 全量运行 1,469 项，3 个失败、3 个错误，11 项跳过。报表时长首次为 `0.1s`，固定期望为 `0.0s`，当前工作树和 `a6e6467` 快照的定向复跑均通过。其余两个进程取消失败、打包 CLI 输出的两个 GBK 解码错误以及一个临时目录占用错误均在 `a6e6467` 快照复现。启用 `PYTHONUTF8=1` 后，打包 CLI 用例定向通过。[报表计时](tests/test_allocation.py) · [CLI 超时](tests/test_cli_usage_billing.py) · [门禁取消](tests/test_gates.py) · [打包 CLI](tests/test_sandbox.py) · [临时目录占用](tests/test_wave1_cli_sandbox.py)
- 应用内浏览器连接受当前审批策略限制。独立无头 Chrome 的默认启动因 GPU 进程退出而断开，后续重试在 `Network.enable` 超时。真实剪贴板、触屏及截图待验。
- 已自测，待用户验收。返工改动在当前工作树，以 `a6e6467` 为差异核对基准。待验时可在蓝图填入模板，复制提示词并确认候选命令及来源，再将草稿带入有未发送文字的对话。未就绪草稿通过「为这份草稿准备发车」进入人工确认。

<a id="20261204-041103-m2-t4-rfc-format"></a>
### [20261204-041103-m2-t4-rfc-format] Studio Phase 9 M2 模型整理接入与验收

- 2026-12-04 04:11 PST，在 `baton/b2b3ff/m2-t4` 按任务白名单接入蓝图粘贴框的模型整理，对应 Phase 9 RFC 第 6–9 条。
- `GuidedBrainstormStep.tsx` 沿用 `GET /api/guided/l0-models` 的就绪型号及顺序，从现有模型目录补齐预算档位。在粘贴框可见时读取项目预算，预算查询失败时沿用整理组件的 `balanced` 档位顺序。`RfcStep` 使用当前会话的工作区路径，在切换时中止旧请求。对话入口继续使用服务端默认值或已保存的手选型号。
- 中文 HTTP 用例使用模拟就绪目录和记录派发器。就绪型号请求派发一次，未就绪型号返回 `400` 后仍只有一次派发。缺验收项保留待填槽位，原约束和排除项逐字保留，探测命令只作为参考。工作台挂载测试核验采用后重新评分、动作栏隐藏、下载字节一致、恢复原文和切换工作区取消。原来的下拉框为空，集成后两条工作台回归均通过。[HTTP 用例](tests/test_rfc_format_fullstack.py) · [工作台用例](web/src/components/guided/formatFlow.test.ts)
- RFC 格式化 Python 测试 12 项通过，Vitest 112 个文件、1,498 项通过，TypeScript 类型检查及生产构建通过。共享 `node_modules` 的写入权限令默认 Vitest 配置加载报 `EPERM`，验证使用 `--configLoader runner`，构建产物写入临时目录。另用实际 `BatonApiClient` 直连临时 Studio HTTP 服务，核对目录、未就绪原稿、可就绪预览、未就绪型号 `400` 和一次只读模拟派发。
- 已自测，待用户验收。应用内浏览器需要审批，独立 Chrome 因 GPU 进程退出中断，浏览器实际下载待验。清理本轮临时 Chrome 配置目录 `vibebaton-m2-chrome-2ndjibfs` 时受到沙箱限制。可在蓝图用含明确验收命令的未就绪草稿生成预览，采用后等待就绪标记，再下载和恢复。四个受保护本地路径前后一致。交付保留在当前工作树，`ea8ed64` 为本轮差异基准。

<a id="20261204-082749-m3-t5-cross-review-closeout"></a>
### [20261204-082749-m3-t5-cross-review-closeout] Studio Phase 9 M3 专家交叉复核收尾

- 2026-12-04 08:27 PST，于 `baton/b2b3ff/m3-t5` 核对 Phase 9 RFC 第 10–15 条并执行 Python 全量回归。本轮授权包括记录收尾结果和修复可归因于 M3 的白名单内回归。[现行 RFC](.baton/00_RFC.md#m3--两轮并行交叉复核引擎与对比核验)
- `7234a59` 落地 `panel_cross_review.py` 的资格、快照、配对与证据契约，以及 `config.py`、复核提示词和黄金夹具。`a55da35` 加入 `panel_isolation.py`、`git_ops.py` 和受控 CLI 测试。`b321700` 在 `panel.py`、`engine.py`、`web_server.py` 接入两轮派发与启动校验，在 `brainstorm.py`、`workflow_recommend.py` 暴露综合者规格，并在 `case_export.py` 支持复核脱敏导出。`8f1dc71` 落盘三组对照记录，是收尾工作树的起点和回退基准。[契约测试](tests/test_panel_cross_review.py) · [引擎测试](tests/test_panel_cross_review_engine.py) · [对比记录](docs/cross_review_comparison.md)
- 首轮按席位并行盲审，次轮按成功的规范型号派一位代表并行复核其他型号的首轮提案，随后进行一次综合。三席 `A/A/B` 和 `A/B/C` 分别计划 6 次和 7 次调用。启动接口逐项比对已确认的席位、渠道、型号、强度、综合者和调用数，同次数换型号也需重新确认。启用时清空两轮备用目标，首轮成功型号不足两种时记录跳过原因。三轮串行接力因调用更多且双型号下会引入自审而被否决。
- 两轮 CLI 各自在从 `HEAD` 创建的临时脱离工作树运行。受跟踪的常规文件设为只读，支持的 CLI 使用只读参数。准备失败时跳过派发，结束后检查脏树并清理，违规报告作废。否决直接在正在编辑的工作区运行专家 CLI，避免把工作区保护交给各渠道的默认权限。[隔离回归](tests/test_panel_isolation.py)
- 每条复核引用提案 ID 并给出结论、理由和依据。CLI 需提交仓库位置与摘录，校验器检查位置存在性。HTTP 依据须匹配 RFC 原文或报告中的两段摘录。仅凭路径推断代码行为会标记为「代码内容未核实」。有效意见进入 `peer_reviews` 和综合输入，未知 ID、自审、证据不足及畸形条目进入诊断。复核原文放入 `panel/cross_reviews/<index>.md`，避免与合法席位 `panel/cross_1.md` 撞名。恢复按轮次和完成事件复用报告，每次实际派发计量一次。关闭复核时沿用 Phase 8 的调用、文件、事件和 trace。
- 三组矛盾样例使用脚本化 HTTP 派发器回放。关闭复核时检出 0/3，开启时检出 3/3，两组误报均为 0。合计调用数从 9 增至 15，桩响应 token 从 135 增至 225。[回放测试](tests/test_cross_review_comparison.py) · [对比记录](docs/cross_review_comparison.md)
- 在 Windows Python 3.13.2 使用当前工作树的 `src` 执行 `python -m unittest discover -s tests`。共运行 1,524 项，1,510 项通过，11 项按现有条件跳过，2 项失败，1 项错误，耗时 1,076.362 秒，退出码为 1。M3 定向回归共运行 119 项，117 项通过，2 项按现有条件跳过。
- 三项全量异常均在 M2 提交 `2d3e76c` 的临时快照定向复现。受控子进程的 `taskkill /T /F` 返回「拒绝访问」，CLI 超时和门禁取消后子进程仍写出了完成标记。进程生命周期用例清理目录时遇到子进程占用，返回 `WinError 32`。[CLI 超时](tests/test_cli_usage_billing.py) · [门禁取消](tests/test_gates.py) · [子进程清理](tests/test_wave1_cli_sandbox.py)
- 后续编排器门禁运行 1,524 项，10 项跳过，多轮离线对话用例报 `TimeoutError`，退出码为 1。线程栈显示可启动蓝图在返回推荐前触发本机 CLI 版本和登录探测。注入慢探测复现了 5 秒客户端超时。用例改用已有的模拟 CLI 环境，保留真实 HTTP 路径，并断言蓝图就绪且含推荐。禁止真实 CLI 查找时，离线对话 API 类 8 项全部通过。[离线对话回归](tests/test_guided_api.py)
- 修复后在包含测试补丁和构建依赖的临时检出中运行 `python -m unittest discover -s tests`。共运行 1,524 项，1,510 项通过，11 项按现有条件跳过，2 项失败，1 项错误，耗时 1,051.154 秒，退出码为 1。多轮离线对话用例及套件内的生产构建通过，剩余三项异常与 `2d3e76c` 基线复现一致。M3 定向复跑 119 项，117 项通过，2 项按现有条件跳过。全量输出在 `C:/Users/A/AppData/Local/Temp/vibebaton-m3-t5-x0g6nu9f/python-regression.log`，基线复现输出在 `C:/Users/A/AppData/Local/Temp/vibebaton-m3-m2-9mn5srgy/baseline-lifecycle.log`。
- 定向自测通过，全量门禁待在可终止测试子进程的 Windows 宿主上复跑。四个受保护本地路径前后一致。沙箱拒绝递归清理临时基线检出，验证副本与输出保留在临时目录。收尾差异以 `8f1dc71` 为回退参考，保留在任务工作树，由编排器在门禁和审校通过后提交。

<a id="20261204-105255-m4-t4-cross-review-launch"></a>
### [20261204-105255-m4-t4-cross-review-launch] Studio Phase 9 M4-T4 交叉复核启动确认

- 2026-12-04 10:52 PST，在 `baton/b2b3ff/m4-t4` 按任务白名单接入 Phase 9 RFC 第 16 条的启动流程。专家模式的交叉复核开关会说明资格不足的原因。确认框显示席位、型号规格、综合者、限额和计划调用增量。取消、`Esc` 或点击遮罩均保持关闭并将焦点还给开关。更改席位、运行阵容或模式会清除确认。[启动卡](web/src/components/guided/GuidedLaunchBar.tsx)
- 工作台在首次 POST 前把 `cross_review: true` 和确认框内的完整快照写入待启动记录。超时刷新后沿用原快照和请求 ID。遇到 409 时沿用已有的启动前失败流程清除旧请求，并展示服务端提供的新阵容与次数。关闭新计划弹窗后仍需确认该计划才能继续对应的启动。服务端判定失去资格时关闭开关并显示原因。[工作台](web/src/components/guided/GuidedWorkbench.tsx)
- Python HTTP 回归 1 项通过。缺快照、`A/A/B → A/B/C` 和 `A/B/C → A/B/D` 均返回 409，运行记录、守护进程和模拟派发数均为零。按最新快照提交后返回 201，记录 7 次模拟调用。工作台回归 13 项通过，核对 `4 → 6` 和 `4 → 7`、三条取消路径与焦点、请求快照、阵容和模式重置，以及两种 409 在重新确认前均无后续 `startRun` 调用。[HTTP 黄金用例](tests/test_cross_review_fullstack.py) · [工作台回归](web/src/components/guided/crossReviewFlow.test.ts)
- Vitest 115 个文件、1,547 项通过，TypeScript 类型检查与生产构建通过。PowerShell 使用 `npm.cmd`，Vitest 和构建使用 `--configLoader runner`，避免默认配置加载器向只读的共享依赖目录写入临时文件。应用内浏览器连接受审批策略限制，独立无头 Chrome 出现 GPU 错误和渲染超时。生产构建和浏览器探测的临时目录因清理命令被沙箱拒绝而保留在系统临时目录下，前缀为 `vibebaton-m4-t4-build-` 和 `vibebaton-m4-browser-`。
- 已自测，待用户验收。原生浏览器可在专家模式中打开交叉复核确认框，按 `Esc` 核对焦点归还，再确认并修改一个专家型号，核对开关关闭。四个受保护本地路径校验通过。交付保留在任务工作树，`7506f04` 为本轮差异核对和回退基准。

<a id="20261204-110117-m4-panel-trace-compat"></a>
### [20261204-110117-m4-panel-trace-compat] Studio Phase 9 M4 普通专家小组抽屉兼容修复

- 2026-12-04 11:01 PST，从 `d3d57a5` 接手 `baton/b2b3ff/ms-m4-r1` 的审校返工。新用例在 Phase 8 轨迹和显式关闭交叉复核的轨迹中均复现了「未复核」误报。缺少建议提案时，空的建议栏目也排到了风险之后。[抽屉回归](web/src/components/guided/PanelTraceStudio.test.ts)
- 节点抽屉仅在 `trace.cross_review?.enabled === true` 时显示复核意见、「未复核」提示和代码证据诊断，并优先排列有效质疑。普通轨迹沿用 Phase 8 的提案标记与发现、建议、风险栏目顺序。两条新用例核对提案标记、空栏目位置和复核区的可见范围，原有开启用例显式声明 `enabled: true`。[节点抽屉](web/src/components/guided/PanelTraceSection.tsx)
- 五条指定门禁退出码均为 0。Vitest 115 个文件、1,549 项通过，TypeScript 类型检查通过。`test_panel_trace_api.py` 15 项通过、1 项因当前 Windows 权限不支持创建符号链接而跳过，`test_cross_review_fullstack.py` 1 项通过，`test_web_fullstack.py` 5 项通过。PowerShell 通过 `npm.cmd` 运行 npm，Vitest 和生产构建使用 `--configLoader runner` 避免向只读的共享依赖目录写入配置缓存。生产构建通过，仍有大分块提示。Vitest 仍有既有测试的 React `act` 提示。
- 已自测，待用户验收。应用内浏览器连接被自动审批策略拒绝，独立 Edge 因 GPU 进程启动失败未能渲染。RFC 第 19 条的 `1280×860` 和 `375×812` 走查及截图仍待验收。构建产物 `web/dist` 和系统临时目录中的 `vibebaton-m4-r1-edge-5v3ywbpg` 因清理命令被沙箱拒绝而保留。修复交付在当前工作树，回退参考为 `d3d57a5`。

<a id="20261204-115931-p9-m5-t3-closeout"></a>
### [20261204-115931-p9-m5-t3-closeout] Studio Phase 9 M5-T3 全量门禁与结项

- 2026-12-04 11:59 PST，在 `baton/b2b3ff/m5-t3` 从 `6f6121bb5da3f9dd5b294e020f31e5046bfaade8` 开始核验 Phase 9 RFC 第 20 条。该提交是本轮差异核对和回退参考。[现行 RFC](.baton/00_RFC.md#verification--acceptance-criteria)
- Phase 9 立项提交为 `4d1b9bd`。`879d8e3` 收紧前后端就绪判定并交付免模型草稿操作。`2d3e76c` 交付受控模型整理、预览、采用、下载及恢复。`cef7bad` 交付两轮并行复核、证据校验和断点恢复。`ecc702f` 接入启动确认、阵容变化后重确认及节点抽屉。[交叉复核对照](docs/cross_review_comparison.md)
- `4fd6e2a` 交付样式契约和九遍 Unslop 审计。`6f6121b` 记录八组双语、双主题、双视口浏览器走查及 24 张截图。两条流程均走通，零横向溢出。第 19 条仍有桌面施工图连线焦点环缺口，走查同时记录了中型项目手动切换专家模式时缺少综合者快照。[样式审计](docs/unslop_p9_audit.md) · [浏览器走查](docs/walkthrough_p9.md)
- `npm --prefix web test` 在同一提交的可写副本上退出 0，115 个文件、1,565 项全部通过。原工作树的默认加载器向共享依赖联接写 `.vite-temp` 时返回 `EPERM`，在原工作树追加 `--configLoader runner` 后同样通过 1,565 项。`npm --prefix web run typecheck` 退出 0。`npm --prefix web run build -- --configLoader runner` 退出 0，转换 1,861 个模块并生成 `index-DpIyYbL7.js` 和 `index-DBPlScLG.css`，保留 Vite 的 500 kB 分块提示。Node `24.21.0`，npm `11.19.0`。
- `python -m unittest discover -s tests` 在 Windows Python `3.13.2` 上运行 1,525 项，1,510 项通过、12 项跳过、2 项失败、1 项错误，耗时 1,019.593 秒，退出码为 1。`PYTHONPATH` 指向当前工作树的 `src`，测试进程设置 `PYTHONUTF8=1`、`GIT_CONFIG_COUNT=0`。
- 两项失败分别是 CLI 超时和门禁取消后子进程仍写出完成标记。一项错误是子进程占用临时目录，清理时返回 `WinError 32`。受控探针的 `taskkill /T /F` 退出 1，返回 `Access denied`，测试子进程仍在运行。三项异常在 M2 提交 `2d3e76c` 的副本上均复现，相关实现和测试文件自 RFC 立项提交 `4d1b9bd` 起无差异。[CLI 超时](tests/test_cli_usage_billing.py) · [门禁取消](tests/test_gates.py) · [子进程清理](tests/test_wave1_cli_sandbox.py)
- Phase 9 涉及的 17 个 Python 测试模块定向运行 331 项，328 项通过、3 项按既有条件跳过，退出码为 0。生产构建产物的 Studio 全栈检查和标准库检查共 7 项通过。保留工作树 Git 安全目录设置后，历史报表比对模块 5 项通过。
- 验证输出位于 `C:/Users/A/AppData/Local/Temp/vibebaton-m5-t3-20261204-1159/`。Python 全量和定向结果见 `python-initial.log`、`python-phase9-final.log`，探针和基线分别见 `taskkill-probe.log`、`python-baseline-lifecycle.log`。前端门禁见 `studio-exact-final.log`、`studio-runner.log`、`typecheck.log` 与 `build.log`。
- 截至 2026-12-04 12:16 PST，前端门禁和 Phase 9 定向回归已自测，本机 Python 全量受进程终止权限影响。交付差异为两份日志。README、现行 RFC 和四个受保护本地路径通过基线校验。后续编排器已通过 RFC 第 20 条，见下方门禁返工记录。

<a id="20261204-130057-p9-m5-gate-remediation"></a>
### [20261204-130057-p9-m5-gate-remediation] Studio Phase 9 M5 门禁返工

- 2026-12-04 13:00 PST，在 `baton/b2b3ff/ms-m5-r1` 从 `3624854` 接手机械门禁返工。给事件写入注入 `0.11s` 实际延迟后，原快照测试的耗时变为 `0.2s`，完整字节比较失败。修复将运行和普通门禁事件固定到同一时间戳，保留完整快照。新增用例把事件时间推进 `0.125s`，校验报告显示 `0.1s`。[报告回归](tests/test_allocation.py)
- 默认 Vitest 配置加载向只读依赖联接中的 `.vite-temp` 写入时返回 `EPERM`。曾在 npm 脚本内指定 `runner`，显式传入该选项的已有命令因此报重复参数。最终将 Vitest 配置改为 `.cts` 并更新 TypeScript 的包含路径，默认配置加载可直接执行。新增回归模拟配置缓存写入被拒，原 `.ts` 配置复现失败，`.cts` 配置通过。[Vitest 配置](web/vitest.config.cts) · [配置加载回归](web/src/vitestConfig.test.ts)
- 同样注入写入延迟后，报告组 4 项通过。分配、运行遥测和专家报告定向回归共 52 项通过。原命令 `npm --prefix web test` 在原工作树通过 116 个文件、1,566 项，现有显式 `runner` 调用通过新回归。TypeScript 检查及生产构建通过，构建保留既有分块大小提示。
- `python -m unittest discover -s tests` 在当前工作树运行 1,526 项，1,512 项通过、11 项跳过、2 项失败、1 项错误，耗时 1,068.906 秒，退出码 1。`PYTHONPATH` 指向当前工作树的 `src`，测试进程设置 `PYTHONUTF8=1`。旧报告快照和新增非零耗时用例均通过。
- 本机 `taskkill /T /F` 探针返回 `Access denied`。完整门禁和独立复验的三项异常一致。CLI 超时与门禁取消用例的子进程仍写出了完成标记，管道清理用例因子进程占用临时目录返回 `WinError 32`。三个用例及相关实现与 `2d3e76c` 一致。[CLI 超时](tests/test_cli_usage_billing.py) · [门禁取消](tests/test_gates.py) · [管道清理](tests/test_wave1_cli_sandbox.py)
- 验证输出在 `%TEMP%` 下的 `vibebaton-p9-m5-r1-python.log`、`vibebaton-p9-m5-r1-vitest-final.log` 和 `vibebaton-p9-m5-r1-lifecycle.log`。回退参考为 `3624854`。
- 编排器在次轮审校前对 `ef67314` 的代码通过 RFC 第 20 条四项门禁，Python 全量耗时 `1105.84s`。回执见运行 `run-20261203-174817-b2b3ff` 的 `prompts/milestone_M5_review_r1.md`。二次返工基线 `99f9a95` 与 `ef67314` 的 Git 树一致。

<a id="20261204-134035-p9-m5-edge-focus"></a>
### [20261204-134035-p9-m5-edge-focus] Studio Phase 9 M5 施工图连线键盘焦点

- 2026-12-04 13:40 PST，在 `baton/b2b3ff/ms-m5-r2` 从 `99f9a95` 处理 RFC 第 19 条阻塞。新样式契约原先失败。英文浅色基线在完成两条业务流程后因五条连线缺少获焦指示退出 `1`。[浏览器走查](docs/walkthrough_p9.md)
- 工作台与 Workflow Lab 的共用画布使用 `--ring` 绘制键盘焦点。描边在缩放时保持 `4px`，保留虚实线样式并在获焦时设为不透明。初版受全局减弱动效过渡影响，获焦瞬间仍读到原描边，最终关闭获焦描边过渡。工作台连线获焦时优先显示焦点描边，移开后继续显示所选连线。样式契约校验深浅主题下焦点色与画布背景的对比度。[画布样式](web/src/components/CanvasWorkspace.css) · [样式契约](web/src/styles/tokensContract.test.ts)
- 浏览器驱动逐条通过五条连线，沿 SVG 路径采样并核对描边和可见焦点。首轮截图复核发现英文画布刷新后失焦，驱动增加拍摄前后的目标焦点检查。复验四组桌面键盘和四组触屏模拟均退出 `0`，五条连线在每组桌面均可见焦点，八组全程零横向溢出。已核对四张焦点截图，28 张 PNG 的尺寸及文档链接通过校验。另从 `web/` 直接运行驱动，三张截图均落在仓库的 `docs/assets/p9/`。RFC 第 19 条自动化走查通过。各组回执和焦点截图校验码见 `%TEMP%/vibebaton-m5-r2-browser-matrix.json`。[截图与驱动](docs/walkthrough_p9.md#结果和截图)
- `npm --prefix web test` 通过 116 个文件、1,567 项。`npm --prefix web run typecheck` 和 `npm --prefix web run build -- --configLoader runner` 通过，构建保留既有分块体积提示。RFC 整理、交叉复核和 Studio 全栈七项 Python 定向回归通过。
- 本机 `python -m unittest discover -s tests` 用时 `1049.144s`，共 1,526 项，1,512 项通过、11 项跳过、2 项失败、1 项错误，退出 `1`。CLI 超时、门禁取消与子进程管道清理三项异常与基线记录一致。独立探针确认 `taskkill /T /F` 返回 `Access denied` 且测试子进程仍在运行。原始输出见 `%TEMP%/vibebaton-m5-r2-python-2987417e106b483cae23f4778595b5d4/stderr.log`，探针见 `%TEMP%/vibebaton-m5-r2-taskkill-probe.log`。上一轮编排器的四项门禁已通过，本轮 Python 全量待编排器复验。[门禁返工记录](#20261204-130057-p9-m5-gate-remediation)
- 已自测，待用户验收。已记录中型项目手动切换专家小组后缺少就绪综合者的后续事项。回退参考为 `99f9a95` 及本轮工作树差异。[后续事项](docs/walkthrough_p9.md#后续事项)

<a id="20261203-212500-dock-terminal-output"></a>
### [20261203-212500-dock-terminal-output] 施工底栏“终端”补齐模型调用的提示词与输出落盘

- **目的**：用户反馈施工页底栏“终端”里部分调用无输出记录。核对运行 `run-20261203-174817-b2b3ff` 后确认：只有 codex 的命令带 `-o {output_file}`，会把输出写进 `out/<key>.json`；claude（`--output-format json`）和 dsh（`--json`）的回复都只在 stdout，HTTP 提供方也不写 `prompts/<key>.md`。所以这些调用的输出或提示词显示为“未记录”。另外，前端在调用进行中打开过一次后，会把“暂无输出”的结果缓存下来，调用完成后也不再重读。
- **改动文件**：`src/vibebaton/engine.py`（`_dispatch_provider`：HTTP 调用前写提示词文件；调用返回后，如果输出文件不存在或为空，就把引擎实际采用的 `res.text` 写入；CLI 自己写过的输出文件保持不动）、`tests/test_http_provider_engine.py`、`web/src/components/guided/BottomDock.tsx`（已读回但无输出的调用在下次打开时重新读取）、`web/src/components/guided/BottomDock.test.ts`。
- **决策**：在引擎统一补写，没有逐个改提供方的命令模板，因为模板属于用户配置，且 claude/dsh 没有对应的输出文件参数。没有把超时、停滞调用的 stderr 当作输出写入，以免影响 `evidence.task_deliverable_summaries` 的交付摘要。改动之前已经落盘的历史运行不会回填。
- **验证**：先写测试，3 项新断言在修复前失败，修复后通过。Vitest 全量 107 个文件、1395 项通过；`npm run build -- --configLoader runner` 通过。Python 全量 1454 项中有 2 个错误，都来自 `test_sandbox` 的 `test_bundled_runtime_runs_startup_commands_in_an_unrelated_repo`（`python -m vibebaton --help` 的 stdout 为 None）；在干净的 HEAD `4d1b9bd` 工作树上同样失败，属于既有问题，与本次改动无关。尚未在真实运行中打开 Studio 实测。
- **提交**：`89472b3`（LOG 条目先被 `9bb1781` 一并带入）。


<a id="20261204-041500-stale-running-read-recovery"></a>
### [20261204-041500-stale-running-read-recovery] 修复后台守护进程中断后仍显示 RUNNING 无提示的问题并续跑自举运行

- **目的**：用户检查自举运行 `run-20261203-174817-b2b3ff` 时发现守护进程已退出但运行状态仍停在 `RUNNING` 且界面无中断提示；续跑该运行（PID `73660`）并根治该问题。
- **根因**：`StateStore._reap_stale_locks_in_conn` 原仅在写路径（`create_run`、`resume_run` 等）调用，从未在读路径（`get_run`、`get_active_run`、`list_runs` / `get_latest_run`）执行，导致 SSE、轮询接口与状态查询持续返回陈旧的 `RUNNING`。同时前端缺少 `executor_recovered` 事件本地化及专用恢复横幅文案。
- **修改**：
  - `src/vibebaton/db.py`：新增 `_reap_stale_locks_safely` 并在 `get_run`、`get_active_run`、`list_runs` 读路径调用（遇只读连接异常安全忽略，非 `pid:` 合成锁保留），一旦发现已退出进程锁立即回收锁、重置卡住的任务为 `PENDING`、将运行置为 `PAUSED` 并写入 `executor_recovered` 事件。
  - `web/src/i18n/liveEvents.ts`、`web/src/i18n/messages.ts`、`web/src/components/guided/GuidedWorkbench.tsx`：补齐 `executor_recovered` 中英文标签与摘要，在施工台为意外中断恢复的运行展示明确的中英文提示横幅及「继续运行」操作。
  - `tests/test_core.py`、`web/src/i18n/liveEvents.test.ts`、`web/src/components/guided/GuidedWorkbench.test.ts`：补充读路径回收与合成锁保留、事件翻译及恢复横幅单测。
- **验证**：
  - Python `tests.test_core`、`tests.test_stdlib_only`、`tests.test_web_server` 共 101 项通过。
  - Vitest `liveEvents.test.ts`、`i18n.test.ts`、`GuidedWorkbench.test.ts`、`tokensContract.test.ts` 共 4 文件 135 项通过；`vite build --configLoader runner` 通过。
  - `tsc --noEmit` 在本次修改文件零错误（工作区另存在他处未提交 `GuidedSignOffPanel.tsx` 重复实现报错，未触碰）。
- **提交**：仅将本次修复、测试与日志提交至本地 `main`；未触碰正在自举运行的 `dev` 分支及工作树其余未提交改动。

<a id="20261204-081900-failed-run-retry-decision"></a>
### [20261204-081900-failed-run-retry-decision] M3 失败根因、运行失败弹出决策并可在 Studio 内重试，续跑自举运行

- **目的**：自举运行 `run-20261203-174817-b2b3ff` 在 M3 以 FAILED 结束；用户要求修复后继续跑，并修复“运行失败未弹窗”和“运行失败无法在 VibeBaton 中直接决策”两个问题。
- **M3 失败根因**：M3-T5（M3 收尾：全量 Python 回归与 LOG）的门禁是 `python -m unittest discover -s tests`，三次尝试都以 exit=124 在 600 秒处超时，并不是断言失败。门禁上限已由 `b598370` 提到 1800 秒，但当时在跑的守护进程加载的是旧代码。实测 M3 分支全量 1524 项耗时 1043 秒（与其他测试并行时），超过 600 秒、低于 1800 秒；另有 2 项 `test_web_fullstack` 报错，原因是临时副本没挂 `web/node_modules`，引擎建任务 worktree 时会挂共享依赖，不受影响。
- **未弹窗与无法决策的根因**：FAILED 是终态，施工台只显示红色横幅，唯一操作是“停止并重新规划”，没有像 WAITING_HUMAN 那样占据抽屉的决策面板，也没有重试路径。此外这次运行由 MCP 发起，不是引导会话的当前运行，Studio 把它当“查看其他运行”，连横幅都不显示。
- **修改**：
  - `src/vibebaton/db.py`：新增 `StateStore.retry_failed_run`，仅接受 FAILED、无执行锁/停止请求、无冲突运行；把 FAILED 任务与里程碑重置为 PENDING，清零 `self_heal_count`、`review_reject_count`（保留 `attempts` 与升级角色），运行置 PAUSED、清 `finished_at`，写 `failure_retried` 事件。
  - `src/vibebaton/web_server.py`：新增 `POST /api/runs/{id}/retry`（纳入启动锁），非 FAILED 返回 409 `RUN_NOT_FAILED`；重置后走现有 `resume_run` 与分离守护进程派生，派生失败时运行留在 PAUSED，可再续跑。
  - 前端：`client.retryRun`、`runStore` 新动作 `retry`；`ContextDrawer.tsx` 新增 `FailedRunDecisionPanel`（重试失败任务 / 停止并重新规划 / 稍后处理），运行失败时自动占据抽屉；`GuidedFailedBanner` 增加重试按钮；会话自己的运行或仓库最新一次运行（如 MCP 发起）都会弹出决策，更早的历史运行只查看；“停止并重新规划”依赖引导会话，只对会话运行提供；失败详情只列 FAILED 任务的错误，不再混入已通过任务的历史报错；中英文案补齐。
- **决策**：重试不复用 `human_decision` 批准事件，因为该事件会把“业主已批准、不得返回 PLAN_AMENDMENT”的强指令注入后续提示词，与“重试”语义不符；重试也不带备注，避免给出不会传到模型的输入框。没有把“任务耗尽自愈后转 WAITING_HUMAN”作为方案，那会改变整套失败语义和大量既有测试。
- **验证**：
  - Python：`test_web_server`（新增重试成功 / 非 FAILED 拒绝 / 派生失败留 PAUSED）、`test_engine_lean_flow`（新增“里程碑失败 → 重试 → 到达待终审，已通过的构建不重跑”）、`test_core`、`test_stdlib_only`、`test_engine_lineage` 共 136 项通过。
  - Vitest 全量 107 个文件 1409 项通过；`tsc --noEmit` 除 `GuidedSignOffPanel.tsx` 重复实现（工作区他处未提交改动，未触碰）外零错误；在不含他处改动的干净 worktree 上，`3ebb202` 的相关 3 个测试文件 86 项通过，类型错误仅剩 HEAD 原本就有的 `restoreWorkspaceStash` 引用（来自先前提交，对应客户端与面板改动未提交）。`vite build --configLoader runner` 通过。
  - 实机：重启 7860（`--no-open`，加载新代码）后，在内置浏览器打开该运行，失败横幅与决策面板自动出现、详情只剩门禁超时；点击“重试失败任务”后运行转 RUNNING，事件依次为 `failure_retried`、`run_resumed`、`daemon_spawned`（PID 37448），M3-T5 第 4 次尝试已调用 `codex_sub:gpt-6.2-sol@max`，守护进程加载 1800 秒门禁上限。
  - 未验证：M3-T5 及后续 M4、M5 是否通过，取决于正在进行的续跑。
- **提交**：`3ebb202`（重试接口与失败决策）、`a06619a`（最新运行也弹决策、详情只列失败任务）；主工作树中他处未提交改动（暂存恢复等）保持原样，只把本次改动写入暂存区提交。未推送。

<a id="20261204-163500-plain-criteria-explanations"></a>
### [20261204-163500-plain-criteria-explanations] 自举运行跑完到待终审；验收条件“通俗说明”改由模型生成

- **目的**：用户要求盯着续跑的 M3 跑完，并修复签收页“验收条件与证据”里“通俗说明”和原文几乎一样的问题。
- **运行结果**：`run-20261203-174817-b2b3ff` 在 M3-T5 第 5 次尝试通过（门禁上限 1800 秒生效），之后 M4、M5 依次通过，14:22 进入 `READY_FOR_FINAL_GATE`，等待 L0 终审合入 `main`（未代为批准）。
- **根因**：通俗说明是前端规则改写，只把反引号里的命令、接口、文件名替换成“自动化测试 / 后台接口 / 相关文件”，标识符加「」，其余逐字照搬；本次运行的验收条件都是长句，改写后几乎就是原文。
- **修改**：
  - `src/vibebaton/translation.py`：`translate_texts` 新增 `mode="plain"`，用架构师模型为不写代码的读者解释每条验收条件（检查什么、达标后能看到什么），按运行、语言缓存在 `.baton/runs/<run>/plain.json`；返回空串或与原文相同视为“无需解释”，同样缓存，避免重复调用。
  - `src/vibebaton/web_server.py`：`POST /api/runs/{id}/translations` 接受可选 `mode`，非法值 400。
  - `web/src/api/client.ts`、`GuidedWorkbench.tsx`：加载器透传 `mode`。
  - `GuidedSignOffPanel.tsx`：证据加载后以 `mode: 'plain'` 请求一次全部验收条件，结果交给证据矩阵；请求中不显示规则改写，避免闪烁。
  - `EvidenceMatrix.tsx`：优先显示模型解释；空串不显示；模型不可用或失败时才退回规则改写，并且规则改写若只是加引号或空格变化（与原文同义）不再显示。
- **决策**：复用已有的“模型翻译签收文本”链路与缓存方式，不新增路由；每次运行每种语言只调一次模型。没有选择单纯隐藏近似重复的规则改写，因为那样大多数条目会没有通俗说明。
- **验证**：
  - Python：`test_translation`（新增 plain 模式缓存与空答案、非法 mode、端点独立缓存）、`test_web_server`、`test_stdlib_only` 共 93 项通过；仅暂存区内容的干净副本上 `test_translation` 11 项通过。
  - Vitest 全量 107 个文件 1411 项通过（新增矩阵优先模型解释 / 加载中不显示 / 引号改写不算解释、签收面板以 plain 模式请求一次）；`vite build --configLoader runner` 通过；`tsc` 仅余 `GuidedSignOffPanel.tsx` 既有重复实现错误（他处未提交改动）。
  - 实机：重启 7860 后在内置浏览器打开该运行签收页，英文、中文各调用一次模型，20 条验收条件全部显示改写后的白话解释（例：第 1 条“检查网页端与后台对中英文方案草稿的评分……是否一致”），缓存写入 `plain.json`。
- **提交**：`8d0c8b3`（后端 plain 模式、客户端与加载器透传）。`EvidenceMatrix.tsx`、`GuidedSignOffPanel.tsx` 及其测试中的改动建立在工作区尚未提交的通俗说明功能之上，随该批改动留在工作区未提交。未推送。

<a id="20261204-171500-p9-final-gate-merge"></a>
### [20261204-171500-p9-final-gate-merge] 推送 main，Phase 9 自举运行终审通过并合入 main

- **目的**：用户要求推送本地 main 上的提交，并批准 `run-20261203-174817-b2b3ff` 终审、合入 `main`。
- **推送**：`git push origin main`，`c8f66b2..cb16208`。推 main 时一并推送了它之前尚未推送的 4 个提交（`b598370`、`3ebb202`、`a06619a`、`a671f82`）。
- **合入前的两处阻碍**：
  - 试 squash `dev` 到 `main`，`LOG.md`、`LOG-INDEX.md` 冲突：两边都在文末追加了条目，内容互不重叠。处理方式：在 `dev` 上合入 `main`（`f8e5e39`），两边条目全部保留，运行条目在前、main 条目在后；ID 无重复。
  - 终审接口要求主工作区干净，但主工作区有 13 个已跟踪文件的未提交改动（含暂存恢复等他处改动与 `.baton/baton.toml`）和 3 个未跟踪文档。处理方式：先把 16 个文件备份到会话临时目录并记录 sha256，试验确认这些改动能在合入结果上无冲突重放，然后临时 `git stash -u`，调用终审批准接口，再 `git stash pop`。
- **合入**：`POST /api/runs/{id}/finalize`（approve）返回 COMPLETED，`main` 为 `8e42b1a`，备份标签 `baton-backup/run-20261203-174817-b2b3ff`。
- **验证**：
  - 合入前在独立 worktree 对合入结果跑全量：Python 1535 项通过（skipped 10，耗时 1073 秒）；Vitest 116 个文件 1573 项通过；`vite build` 通过；`typecheck` 仅余 main 已有的 `restoreWorkspaceStash` 引用错误（对应客户端与面板改动未提交，与本次合入无关）。
  - 合入后：stash 已弹出且无残留；与 dev 无重叠的 12 个文件 sha256 与合入前一致；与 dev 重叠的 4 个文件（`git_ops.py`、`web_server.py`、`client.ts`、`client.test.ts`）与“合入结果 + 原改动 3-way 重放”的参照逐字节一致。两个未跟踪文档被 stash 转成了 CRLF，已从备份按原字节还原。
  - 重新构建 `web/dist` 并重启 7860 加载合入后的代码。
- **未做**：合入提交 `8e42b1a` 与 `dev` 上的 `f8e5e39` 未推送。

<a id="20261204-172000-plain-description-commit"></a>
### [20261204-172000-plain-description-commit] 提交并推送工作区里的“通俗说明”改动

- **目的**：用户要求把工作区里“通俗说明”这批改动提交并推送。
- **范围**：`EvidenceMatrix.tsx/.css/.test.ts`（阅读指引、验收条件按 Markdown 渲染、各状态白话备注与退出码提示、每条验收条件的通俗说明）、`MarkdownView.tsx`（`hasBlockMarkdown`、`MarkdownInline`），以及 `GuidedSignOffPanel.tsx/.test.ts` 中请求模型通俗说明的三处改动与一条测试。
- **未纳入**：`GuidedSignOffPanel` 其余改动、`GuidedSignOffPanel.css`、`git_ops.py`、`web_server.py`、`client.ts`、`client.test.ts`、`test_guided_lineage_api.py`、`.baton/baton.toml` 属于“合入前暂存未提交改动并一键恢复”功能或本机配置，仍留在工作区。拆分方式：以 HEAD 为底，只把上述内容写入暂存区，工作区文件不动。
- **验证**：从暂存区导出干净副本（共享 `node_modules`），Vitest 全量 116 个文件 1581 项通过；`vite build` 通过；`typecheck` 仅余 main 已有的 `GuidedWorkbench.tsx` 里 4 处 `restoreWorkspaceStash` 相关错误（依赖仍未提交的暂存恢复功能）。
- **提交**：`ba22eea`，已推送。

<a id="20261204-180000-stash-restore-commit"></a>
### [20261204-180000-stash-restore-commit] 提交并推送“终审前暂存未提交改动、一键恢复”改动

- **目的**：用户要求把工作区里暂存恢复这批改动提交并推送。
- **范围**：`git_ops.py`（`uncommitted_entries`、`stash_uncommitted_changes`、`restore_stashed_changes`）、`web_server.py`（`DIRTY_WORKTREE` 返回逐文件状态，终审批准支持 `stash_dirty`，失败时自动还原，新增 `POST /api/workspace/stash/restore`）、`client.ts` 与测试、`GuidedSignOffPanel.tsx/.css/.test.ts`（脏文件列表、可复制命令、一键暂存并合入、合入后一键恢复）、`tests/test_guided_lineage_api.py`。
- **提交前修复**：`GuidedSignOffPanel.tsx` 里 `restoreStash` 有三份逐字相同的定义，导致 `typecheck` 报 TS2393；删去前两份，保留 `return` 前的一份。提交后 main 上 `GuidedWorkbench.tsx` 的 `restoreWorkspaceStash` 类型错误随之消失。
- **未纳入**：`.baton/baton.toml`（本机配置）及未跟踪的 `HANDOFF_PHASE2.md`、`docs/RFC_APPROVAL_POLICY.md`、`docs/budget_lineup_plan.md`、`.baton/guided/`。
- **验证**：从暂存区导出干净副本（共享 `node_modules`）：Python 全量 1538 项通过（skipped 11，1134 秒）；Vitest 116 个文件 1584 项通过；`typecheck` 零错误；`vite build` 通过。
- **已知问题（未改）**：`git stash -u` 恢复未跟踪文本文件时会按 `core.autocrlf` 把 LF 转成 CRLF（本日终审时实际遇到，见 `20261204-171500-p9-final-gate-merge`），一键恢复后未跟踪文件的换行可能变化。
- **提交**：`f183bb9`，已推送。


<a id="20261204-180300-rfc-studio-workbench-p10"></a>
### [20261204-180300-rfc-studio-workbench-p10] 新 RFC 立项并启动多模型自举施工：Studio Workbench Phase 10（分级审批策略与运行中动态授权）

- **目的**：在 Phase 9 已完成终验合入并推送 `main`（`0511f4d`）的干净基线上，经用户确认授权，将上一期 `.baton/00_RFC.md` 归档至 [docs/RFC_STUDIO_WORKBENCH_P9.md](docs/RFC_STUDIO_WORKBENCH_P9.md)，并将 Gemini 4 Carbon (Medium)、Claude Fable 5.2 (Medium)、GPT-6.2 Astra (Xhigh) 三方会审定稿（[docs/RFC_APPROVAL_POLICY.md](docs/RFC_APPROVAL_POLICY.md)）正式换代写入 [.baton/00_RFC.md](.baton/00_RFC.md)，修正文内 `liveEvents.ts` 链接路径，更新 [AGENTS.md](AGENTS.md) 索引，提交至本地 `main`、对齐本地 `dev` 基线、刷新 `.bootstrap-runner`，并通过 VibeBaton MCP `baton_start` 启动自举施工。
- **立项前自检与基线保护**：`.baton/00_RFC.md` 经新版 `check_rfc_readiness` 核验评分 `100/100`、`safe_for_overnight: true`、零警告、提取 4 条可执行验收命令，全链路相对链接与 `tests.test_rfc_checker`（33 项）通过；核实 `8e42b1a` 与原 `dev`（`f8e5e39`）目录树零差异后，打回退标签 `pre-rfc-p10-20261204`（指向 `0511f4d`）与 `pre-rfc-p10-dev-20261204`（指向 `f8e5e39`），提交至本地 `main` 并将本地 `dev` 对齐至新 `main` 提交；四个受保护本地路径（`.baton/baton.toml`、`.baton/guided/`、`HANDOFF_PHASE2.md`、`docs/budget_lineup_plan.md`）保持原状，未推送远端。

<a id="20261204-190000-stash-exact-bytes"></a>
### [20261204-190000-stash-exact-bytes] 暂存恢复逐字节还原：修复 LF 文件恢复后变成 CRLF

- **目的**：修复上一条记录的已知问题：终审前暂存未提交改动、合入后恢复时，原本是 LF 换行的文件回来变成 CRLF。
- **根因**：本机 `core.autocrlf=true`。`git stash` 存入时把文本规范成 LF，恢复检出时再统一写成 CRLF，原文件是 LF 还是 CRLF 的信息在存入时就丢了，git 自身无法还原。新增测试复现：已跟踪文件、未跟踪文件和未跟踪目录里的文件，只要原本是 LF，恢复后都变 CRLF。
- **修改**：`src/vibebaton/git_ops.py`
  - `stash_uncommitted_changes`：stash 前读取所有待暂存文件的原始字节（未跟踪目录按 `git ls-files --others --exclude-standard` 展开，与 `stash -u` 的范围一致），stash 成功后写到 `.git/vibebaton-stash/<stash sha>/`；写快照失败不影响 stash 本身。
  - `restore_stashed_changes`：`stash pop` 成功后逐个比对，内容只差换行的文件写回原始字节；内容确有不同的文件（恢复时与合入的新代码三方合并过）保留合并结果；随后删除快照。pop 冲突时保留快照。
- **决策**：快照放在 `.git/` 下，不进版本库也不出现在 `git status`，无需改 `.gitignore`。没有改成用 `-c core.autocrlf=false` 执行 stash：那样暂存期间已跟踪文件会被写成 LF，恢复时还会因整文件换行差异产生冲突。用户手动执行 `git stash pop` 恢复时不会经过这一步。
- **验证**：`tests/test_lineage_git_ops.py` 新增两例（LF/CRLF、已跟踪/未跟踪/未跟踪目录逐字节还原且快照清理；恢复时与新基线合并的文件保留合并结果），修复前 3 处失败、修复后通过；`test_lineage_git_ops`、`test_guided_lineage_api`、`test_stdlib_only` 共 44 项通过；从暂存区导出的干净副本上 Python 全量 1540 项通过（skipped 11）。
- **提交**：`ce63b4d`。未推送。

<a id="20261204-210500-gate-feedback-and-parallel-tests"></a>
### [20261204-210500-gate-feedback-and-parallel-tests] 门禁失败反馈与越界诊断、规划器规则、并行测试脚本

- **目的**：用户要求找出项目的优化点并直接执行。从 Phase 10 自举运行 `run-20261204-181955-26e68a` 的失败入手：`M1-T02` 的 `verify_cmd` 包含既有的 `tests.test_web_server`，功能必然改变该文件钉死的断言（返回键集合、事件列表、事件数），但该文件不在任务 `allowed_paths` 内，执行模型三次尝试得到同样三处失败（约 37 分钟、约 2.9 美元）后任务、里程碑、运行依次判 `FAILED`，界面只显示“Milestone M1 failed.”。
- **修改**：
  - `src/vibebaton/gates.py`：`summary_text` 去掉 `http.server` 访问日志行；stdout 与 stderr 共用 `max_chars` 预算并只保留尾部（原先每路固定截 2500 字符，本次事故约 3.5k 的失败块被切掉第一处失败，最后的 `text[:max_chars]` 还会切掉结尾）。新增 `out_of_scope_failing_tests`：从 unittest 的 `FAIL:`/`ERROR:` 标题行和 pytest 的 `FAILED`/`ERROR` 行解析出失败的测试文件，返回其中不在 `allowed_paths` 内的，匹配复用 `git_ops._matches_any_glob`。门禁超时时保留进程被终止前已输出的内容，再追加超时说明，退出码仍为 124。
  - `src/vibebaton/engine.py`：只改 `_execute_task` 的机械门禁失败分支。存在越界失败测试时，在给下一次尝试的反馈末尾注明这些文件不可改、做不到时要在总结里点名；`mechanical_gate_caught` 事件 payload 增加 `out_of_scope_tests`；任务最终 `FAILED` 时在 `last_error` 开头加一行诊断。
  - `prompts/l1_planner.md`：新增第 11 条，`verify_cmd` 运行的既有测试若会被本任务改动推翻，其文件必须列入该任务 `allowed_paths`，否则 `verify_cmd` 只跑本任务新测试，回归模块留给里程碑门禁。
  - `scripts/run_tests_parallel.py`（新增，标准库）：每个 `tests/test_*.py` 单独开子进程，默认 14 路并行，只打印失败模块的输出；退出码非 0 或跑了 0 个用例都算失败。
  - `tests/test_gate_feedback.py`（新增 17 例）。
- **决策**：
  - 只做诊断，不改状态机。越界失败后转 `WAITING_HUMAN` 并让人批准扩大白名单是更彻底的做法，但要新增决策类型，与 Phase 10 M3 的 `decision_kind` 重叠，留给用户决定是否并入 RFC。
  - 门禁回执里的 `output_tail`（`evidence.py`）保持原始输出，不做过滤，回执是证据。
  - 全量测试慢的原因是端到端用例各自启动 100–170 个 git 子进程（Windows 上每个约 70 毫秒），没有单一热点，所以按模块并行而不是改用例或产品代码。并发数由实测决定：8 路 220 秒；20 路 154 秒但出现一次 5 秒 HTTP 超时；14 路连跑 4 次无超时。
  - `.bootstrap-runner` 是冻结快照，未同步；失败的自举运行未处理。
- **验证**：最终状态下 `python scripts/run_tests_parallel.py`：107 个模块、1557 项通过（skipped 9），164 秒；总数与 `unittest.TestLoader().discover('tests')` 统计一致。串行基线为 1540 项约 1190 秒（改动前）。未跑前端测试（未改 `web/`）。越界诊断只在单元测试和引擎级用例里验证，未用真实自举运行复现。
- **已知问题（未改）**：
  - `tests/test_sandbox.py:114` 用 `text=True` 读取 `vibebaton --help` 输出；环境里设了 `PYTHONIOENCODING=utf-8` 且代码页为 cp936 时解码失败，`stdout` 为 `None`，两个子用例报 `TypeError`。本次验证是去掉该环境变量后跑的。
  - `tests/test_web_server.py:137` 和 `tests/test_panel.py:743` 的 `urlopen(..., timeout=5)` 在机器繁忙时会超时，是 `test_guided_api` 偶发超时的同一根因。
  - `test_lineage_e2e` 并行时耗时 117–136 秒，按文件大小排序启动偏晚，决定了并行总耗时。
- **提交**：`5d6fe10`（门禁反馈、越界诊断、规划器规则及测试）、`a08825e`（并行测试脚本）。未推送。

<a id="20261204-214500-p10-run-allowed-paths-retry"></a>
### [20261204-214500-p10-run-allowed-paths-retry] 修正 Phase 10 自举运行的任务白名单并重试恢复

- **目的**：用户要求尽快恢复失败的 Phase 10 自举运行 `run-20261204-181955-26e68a`（失败根因见上一条）。上一条的三个提交已于本条之前推送到 `origin/main`（`73dfaab`）。
- **修改**（都在 `.baton/runs/` 下，不进版本库）：
  - `.baton/runs/run-20261204-181955-26e68a/01_PLAN.dag.json`：9 个任务的 `allowed_paths` 补上各自 `verify_cmd` 里运行的既有回归测试文件，并在任务 `description` 末尾加一句范围说明（只在本任务规定的行为变化使断言过时处更新，不得为掩盖回归而削弱或删除断言）。
    - `M1-T02`：`tests/test_web_server.py`；`M1-T03`：`tests/test_cli_registry.py`；`M1-T04`：`tests/test_graph_cli_mcp.py`；`M1-T05`：`tests/test_engine_lineage.py`
    - `M2-T01`：`tests/test_engine_notifications.py`
    - `M3-T01`：`tests/test_lineage_db.py`；`M3-T03`：`tests/test_lineage_git_ops.py`、`tests/test_conflict_resolver.py`；`M3-T02`：`tests/test_web_server.py`
    - `M4-T02`：`tests/test_briefing_api.py`、`tests/test_case_export.py`
  - 原计划备份为同目录的 `01_PLAN.dag.before-allowed-paths-fix.json`。
- **决策**：
  - 用户原话只针对 `M1-T02`。审计整份计划后发现另有 8 个任务是同一缺口，一并补上，避免运行在夜里再次以同样方式失败。同一批并行任务之间没有共用新增的测试文件。
  - `tests/test_stdlib_only.py`（`M1-T01`）和 `web/src/styles/tokensContract.test.ts`（`M4-T01`、`M4-T03`–`M4-T06`）是约束性测试，任务应当满足而不是修改，保持在白名单外。
  - 只改计划文件，没有直接改 SQLite：引擎续跑时从 `plan_path` 读取计划，任务执行时会用计划刷新 `tasks.spec_json`；未开始的任务在界面上暂时仍显示旧白名单。
  - 通过用户已开着的 Studio（7860）的 `POST /api/runs/{id}/retry` 重试，没有重启 Studio，也没有刷新 `.bootstrap-runner`。
  - 没有动 `dev`（仍在 `bdf3d94`）。`main` 已领先 5 个提交并改过 `engine.py`、`gates.py`、`git_ops.py`、`LOG.md`，终审合入时需要与运行分支合并。
  - “越界失败转等待人工”没有并入 RFC：改 RFC 会让在途运行的计划与 RFC 不一致，仍待用户决定。
- **验证**：重试接口返回 200，`retried_tasks` 为 `M1-T02`；事件依次为 `failure_retried`、`run_resumed`、`daemon_spawned`（PID 89884）、`task_allocated`、`role_invoked`；运行状态 `RUNNING`，执行锁由该守护进程持有；`M1-T02` 第 4 次尝试的提示词 `M1-T02_exec_4.md` 的白名单里已有 `tests/test_web_server.py` 和范围说明。未验证：`M1-T02` 及后续任务是否通过，取决于正在进行的续跑；守护进程加载的是哪一份代码（取决于 7860 的启动方式）没有核实。
- **提交**：计划文件不进版本库；本条 LOG 未提交。

<a id="20261204-235100-p10-run-timeout-retry"></a>
### [20261204-235100-p10-run-timeout-retry] Phase 10 自举运行第二次失败：调大 codex_sub 硬超时并重试恢复

- **目的**：用户要求检查 Phase 10 进度，随后同意“调大超时并重试”。自举运行 `run-20261204-181955-26e68a` 于 23:34 第二次判 `FAILED`（`Milestone M2 failed.`），当时 23 个任务通过 7 个：M1 六个任务全部通过并合入 `dev`（`6c7c9c7`），`M2-T01` 通过（`889c185`，只在 `milestone/26e68a-m2` 上），M3、M4 未开始。
- **根因**：`M2-T02` 第 1 次执行撞上 `codex_sub` 的 `hard_timeout_sec = 2400`（事件 2206，`duration_sec` 2400.5，`status` 为 `timeout`）。执行器输出文件 `M2-T02_exec_1.json` 的最后一句是代码已通过指定的 23 项测试、6 个改动文件都在白名单内、扩大后的回归组仍在运行。`engine.py` 的 `_execute_task` 对非 `ok` 的执行结果只做一次角色升级；该任务本来就在 `critical_executor` 上，于是直接判 `FAILED`，任务工作树被清理，没有任务分支，这 40 分钟的产物没有保留。
- **修改**：`.baton/baton.toml` 的 `[providers.codex_sub]` 中 `hard_timeout_sec` 由 `2400` 改为 `3600`，只改这一行。该文件是受保护本地路径，本次改动经用户明确同意，不进版本库。
- **决策**：
  - 只调超时，没有改计划文件，也没有在任务说明里限制执行器自行扩大回归范围；`M2-T01` 用了 1562 秒，`M2-T02` 范围更大，2400 秒偏紧。
  - 没有改引擎。“关键执行器超时即判失败并丢弃工作树”是状态机层面的缺口，留给用户决定是否单独立项。
  - 没有改 `claude_sub` 等其他提供方的超时。
  - 通过已在线的 Studio（7860，PID 101936，23:46 启动）的 `POST /api/runs/{id}/retry` 重试，没有重启 Studio。
- **验证**：
  - 已验证：用当前工作树的 `HotReloadConfig` 解析配置，`codex_sub` 的硬超时为 3600，其余提供方不变；重试接口返回 200，`retried_tasks` 为 `M2-T02`；事件 2209–2213 依次为 `failure_retried`、`run_resumed`、`daemon_spawned`（PID 81480）、`task_allocated`、`role_invoked`；运行与 M2 状态为 `RUNNING`，执行锁由该运行持有，`M2-T02` 第 2 次尝试已在 `.baton/worktrees/26e68a/m2-t02` 开始。守护进程 23:50:31 启动，命令行带 `--config D:\Projects\VibeBaton\.baton\baton.toml`，晚于配置改动，按代码路径（`cli_runner.py` 取 `provider.hard_timeout_sec`）会用到新值。
  - 未验证：`M2-T02` 在 3600 秒内能否完成，以及后续任务是否通过，取决于正在进行的续跑；没有直接观察到本次调用实际使用的超时参数。
- **其他观察**：检查期间 `main` 工作区出现多处不属于本轮的未提交改动（`tests/` 下十余个文件、`web/src/components/guided/BottomDock.tsx`、`MarkdownView.tsx` 等），本轮未触碰。
- **提交**：`.baton/baton.toml` 不进版本库；本条 LOG 未提交。

<a id="20261205-000100-frontend-runtime-and-test-hygiene"></a>
### [20261205-000100-frontend-runtime-and-test-hygiene] 全面审查后的第一批：前端运行时 6 项与测试卫生 5 项

- **目的**：用户要求继续全面审查优化点。四个 Opus 5.5 (high) 代理分别只读审查引擎与编排、Web 服务与接口、Studio 前端、测试流程与文档，共 33 条发现；用户同意先执行不涉及 Phase 10 改动文件的第一批。上一条“其他观察”里提到的 `tests/` 与 `web/src` 未提交改动就是本条的施工。
- **前端修改**（`web/src`）：
  - `components/guided/BottomDock.tsx`：时间线只在用户停在底部（40 像素以内）时跟随新事件，打开或切换标签时回到底部；原先每次快照都无条件滚到底。提示词和输出的格式化移入 `memo` 组件，文本不变不重算。
  - `components/guided/NodeDetailDrawer.tsx`：取数依赖加入任务的实时 `status` 与 `updated_at`，任务完成后抽屉自动刷新，重取期间保留旧内容。
  - `components/ui/MarkdownView.tsx`：用 `memo` 包裹，文本不变不重新解析。
  - `App.tsx`：标签页隐藏时不轮询收件箱和晨报，回到前台立即刷新；不再因每条实时事件额外触发一轮。
  - `components/guided/GlossaryDrawer.tsx`：关闭时不渲染术语列表。
  - `state/runStore.ts`：同一运行的完整读取如果比已持有的快照旧（最后事件 ID 更小且 `updated_at` 不更新），不再覆盖。
  - 对应测试 5 个文件各增一到两例，新增 `App.test.ts`。
- **测试修改**（只改 `tests/`，23 个文件，未删改任何断言）：
  - `test_allocation`、`test_gate_feedback`、`test_conflict_resolver_engine`、`test_e2e_pipeline`、`test_panel_engine` 的引擎配置关掉通知和定价同步；此前跑这些测试会弹真实桌面通知、联网拉定价、写 `~/.vibebaton/`。`test_report_billing` 的计价用例把定价缓存路径指到临时目录。
  - 10 个文件里的 HTTP 请求超时由 5 秒改为 30 秒；`test_guided_session_api` 的 2 秒等待改为 5 秒；`test_web_server` 的 3 秒轮询窗口改为 10 秒；`test_credentials` 的 5 秒改为 15 秒。测的就是超时本身的用例未动。
  - `test_panel_engine`、`test_panel_cross_review_engine`、`test_cross_review_comparison` 的导入统一为 `from tests.xxx import`。
  - `test_sandbox` 读取子进程输出时显式用 UTF-8，并让子进程输出 UTF-8。
  - `test_core`、`test_panel`、`test_panel_engine`、`test_e2e_pipeline`、`test_guided_api`、`test_web_fullstack` 的夹具隔离全局 git 配置。
- **决策**：
  - 第一批只选 Phase 10 未涉及的前端文件和测试文件。`tests/test_web_server.py`、`tests/test_briefing_api.py` 属于 Phase 10 任务可改的文件，在其中只做单行数字替换。
  - 没有在 `MarkdownView` 内再加 `useMemo`：唯一的属性就是文本，`memo` 已经挡住重复渲染。
  - `test_engine_notifications.py` 的夹具仍读全局 git 配置，它在 Phase 10 可改文件之列，没有加隔离。
  - `test_web_server.py` 里 favicon 与实时流请求的 5 秒超时不在清单内，未改。
  - 审查的其余发现未执行：第二批（`web_server.py`、`cli_registry.py`、`engine.py` 中的小改动）待用户同意，第三批等 Phase 10 合入。
- **验证**：
  - Python：`python scripts/run_tests_parallel.py -j 6`，107 个模块 1557 项通过（skipped 9），235 秒；本次是在设有 `PYTHONIOENCODING=utf-8:surrogateescape` 的环境里跑的，`test_sandbox` 通过。`TestTaskDispatchAllocation` 的 `ResourceWarning` 由 9 行降到 0 行（代理在修改前后各测一次）。
  - 前端：`npm --prefix web test -- --maxWorkers=4`，117 个文件 1591 项通过（代理执行）；`npm --prefix web run typecheck` 零错误（本人复跑）。第 1、3、4、6 项的新测试在临时撤掉修复后会失败。
  - 未验证：没有在浏览器里实测滚动跟随、抽屉刷新和轮询停止；没有跑生产构建。
- **提交**：`54c3ac8`（前端 6 项）、`d189d05`（测试卫生 5 项）。

<a id="20261205-025100-web-hardening-engine-cli-fixes"></a>
### [20261205-025100-web-hardening-engine-cli-fixes] 审查第二批：Web 服务 4 项加固与引擎、CLI 探测 3 项修复

- **目的**：用户同意继续执行审查清单的第二批。这 7 项都在 Phase 10 涉及的源文件里，但所改的函数 Phase 10 分支未动。
- **Web 服务**（`src/vibebaton/web_server.py`）：
  - `_open_local_path`：Windows 上“打开文件”遇到可执行或脚本类扩展名（`PATHEXT` 中的全部，加 `.js`、`.vbs`、`.hta`、`.lnk`、`.ps1`、`.msi`、`.jar` 等固定集合）时改为在资源管理器里定位，不再 `os.startfile`。验收页的“打开”按钮面向模型改动的文件，原先会直接运行它们。
  - `_allowed_origin` 与 `_forbidden_reason`：只放行与请求 `Host` 同源的 `Origin`，以及环境变量 `VIBEBATON_DEV_ORIGINS`（逗号分隔的完整 origin）列出的来源；原先任何回环主机名、任意端口都放行并回显 CORS 头。`/api` 的 GET 在 `Sec-Fetch-Site: cross-site` 且来源不被允许时返回 403。不带 `Origin` 的请求行为不变。
  - `log_request`：只记录状态码 400 及以上的请求，设 `VIBEBATON_ACCESS_LOG=1` 恢复全部记录；兜底的 `except Exception` 增加 `traceback.print_exc()`，原先 500 不留堆栈。
  - `_serve_static`：构建产物 `assets/` 下带内容哈希的文件加 `Cache-Control: public, max-age=31536000, immutable`，`index.html` 仍是 `no-cache`。
- **引擎与 CLI 探测**：
  - `src/vibebaton/cli_registry.py`：`_probe` 和 `run_cli_install` 捕获输出时显式 `encoding="utf-8", errors="replace"`。原先按系统编码解码，cp936 主机上 CLI 输出含非 ASCII 字符时读取线程抛异常、输出全部丢失，已登录的 CLI 会被判成未登录。
  - `src/vibebaton/engine.py`：里程碑调度循环的等待超时由写死的 0.1 秒改为 `[daemon].poll_interval_sec`（默认 1.0，此前解析了但没有任何地方读取）；任务完成仍立即唤醒，只有暂停和停止的察觉延迟变为该间隔。
  - `src/vibebaton/engine.py`：`_execute_task` 和里程碑审校的 `finally` 里，工作树清理抛 `GitError` 或 `OSError` 时记一条 `worktree_cleanup_warning` 事件后继续；原先清理失败会顶替已有的返回值，把已合入的任务变成“Unhandled error”的运行失败。
- **测试**：`tests/test_web_server.py` 新增 `TestOriginPolicy`、`TestRequestLogging` 和一例静态缓存；`tests/test_wave1_web_domain_security.py` 新增 `TestOpenLocalPathNeverExecutes`，并把 3 条直接调用 `_allowed_origin` 的断言改为新语义（第二个参数由“绑定主机”变为“请求 Host”）；`tests/test_cli_registry.py` 末尾追加 `ProbeDecodingTests`；新增 `tests/test_engine_poll_and_cleanup.py`。测试夹具大多带 `Origin: http://localhost:5173` 发请求，在 `WebServerTestCase.setUp` 以及 `test_limits_api`、`test_panel_trace_api`、`test_notifications_test_api`、`test_briefing_api` 的夹具里设了 `VIBEBATON_DEV_ORIGINS`。
- **决策**：
  - 同源按 `Origin` 的主机与端口对比请求 `Host` 判断，`localhost`、`127.0.0.1`、`[::1]` 视为不同名字。`web/vite.config.ts` 的代理没有开 `changeOrigin`，`Host` 保持 `localhost:5173`，`npm run dev` 按推断无需额外配置；不经代理直接跨源调用后端时需设 `VIBEBATON_DEV_ORIGINS`。
  - `_bound_host` 改动后不再被使用，已删除。Phase 10 分支（`dev`、`milestone/26e68a-m2`）目前只有原有的 4 处引用，没有新增调用；若后续任务新增调用，合入时需补回。
  - 清理失败的事件名不用 `_failed` 结尾：`report.py` 会把以 `_failed`、`_error` 结尾的事件当作失败原因显示在卡片上。没有新增前端文案，未知事件类型按现有兜底显示。
  - `tests/test_briefing_api.py` 在 Phase 10 可改文件之列，只加了两行导入和夹具里一行环境变量。
  - 没有校验 `poll_interval_sec` 为 0 或负数的情况（会让调度循环空转），未处理。
  - Studio 由 `scripts/launch-studio.ps1` 以主工作区 `src` 启动，守护进程从同一位置加载代码：在跑的守护进程不受影响，下一次重试或恢复时新起的守护进程会带上本条的引擎改动。
- **验证**：
  - `python scripts/run_tests_parallel.py -j 6`：108 个模块 1575 项通过（skipped 9），253 秒。
  - 此前一次同样的全量有 1 项失败：`test_cli_usage_billing` 的 `test_timeout_applies_while_cli_has_not_read_prompt`（子进程 1.5 秒后写文件、硬超时 1 秒，要求终止在 0.5 秒内完成）。该用例和 `cli_runner.py` 本批未改，单独重跑 3 次通过，重跑全量通过，判断为与 Phase 10 运行并行时的负载所致。
  - 代理的定向结果：暂停与停止相关的 5 个模块在轮询间隔改动前后耗时相差 0–3 秒；`ProbeDecodingTests` 在旧参数下会失败。
  - 未验证：没有在浏览器里实测来源校验、打开文件和静态缓存；没有实际启动 Vite 开发服务器确认代理下同源成立；没有跑前端测试（未改 `web/`）。
- **提交**：`8e68d8d`（Web 服务 4 项）、`6934a62`（引擎与 CLI 探测 3 项）。

<a id="20261205-042200-plan-lint-rfc-draft"></a>
### [20261205-042200-plan-lint-rfc-draft] 起草计划体检（Plan Lint）RFC，用户决定排在 Phase 10/11 之前

- **目的**：用户读完 `reports/PMP 思想优化多智能体编排.md` 后要求起草 RFC，选的是报告的第一优先建议：计划注册时做确定性校验，把规划器规则 11 和覆盖性检查从提示词变成机器检查。
- **文件**：新增 `docs/RFC_PLAN_LINT_DRAFT.md`。没有改 `.baton/00_RFC.md`，也没有改代码。
- **内容**：四项检查（`verify_scope`、`criterion_unscheduled`、`parallel_overlap`、`empty_scope`），解析不了的记“未能判定”；结果写成 `plan_lint_reported` 事件，只报告、不改状态机、零模型调用、零命令执行、不改模式；续跑时按计划规范化哈希决定是否重新体检；分 M1（内核与引擎接入）和 M2（运行总览、事件标签、晨报、导出）。
- **决策**：
  - 只报告不拦截：起草前用约 30 行的脚本检查 `run-20261204-181955-26e68a` 修复前的计划备份，标出 10 个任务，包含人工修复的全部 9 个，另有 1 个误报（`M1-T01` 的 `tests/test_stdlib_only.py`）。规则 11 的“会让断言过时”无法静态判定，所以检查只能当警告。
  - “验收条件 → 任务”的外键需要改 `TaskSpec`，留给新 RFC；本期只用现有的“条件 ↔ 命令”绑定推导。
  - 体检后让规划器重生成、以及以后升级为拦截，列为待拍板，草稿默认都不做。
  - 2026-12-05 用户决定本期排在 Phase 10 与 Phase 11 之前；期号与是否写入 `.baton/00_RFC.md` 未定。
- **验证**：草稿中的行号与行为按 `main`（`834465a`）逐处核对（`engine.py` 的 `_ensure_plan`、`db.py` 的 `register_plan`、`schemas.py`、`evidence.py` 的 `bound_not_run` 判定、`git_ops.py` 空白名单语义、`gates.py` 测试 ID 映射）。验收第 1 条的 10 个任务和 7 个 `npm` 任务来自对上述计划备份的实际脚本输出。未验证：探测脚本是草稿外的临时代码，正式实现的结果需按验收条目重测。
- **提交**：未提交。

<a id="20261205-091500-signoff-summary-markdown"></a>
### [20261205-091500-signoff-summary-markdown] 终审页「已完成」与「最终交付成果」的任务摘要按 Markdown 显示

- **目的**：终审页这两处的任务摘要原样显示 `##`、`- `、`**`、反引号和 `[名](D:/…)`，列表也被压成一行。
- **原因**：`signOffOutcome.ts` 的 `plainText()` 把所有空白（含换行）压成一个空格，两处组件再把结果当纯文本输出；共享的 `MarkdownView` 只认 `https` 链接，加粗里的行内代码也不再解析。
- **文件**：`web/src/components/guided/signOffOutcome.ts`（`plainText` 加 `keepLines`，只对任务摘要保留换行；标题与验收条件不变）；`SignOffOutcomeCard.tsx`（新增 `OutcomeSummary`：有块级语法用 `MarkdownView`，否则行内渲染；不含任何 Markdown 时仍走术语透镜 `TermScope`）；`GuidedSignOffPanel.tsx`（交付成果改用 `OutcomeSummary`）；`GuidedSignOffPanel.css`（摘要内 Markdown 沿用说明文字字号和颜色，恢复列表符号，收起时显示前几行）；`web/src/components/ui/MarkdownView.tsx`（非 `http(s)` 链接只显示链接文字；加粗内容再做行内解析）；对应测试 3 条。
- **决策**：本地路径链接不做成可点链接，浏览器打不开且不安全，只留文字。列表符号只在这两处摘要里恢复；全局 `.markdown-view` 的列表符号被样式重置去掉，影响战报等其他地方，用户要求战报不动，未改。嵌套列表解析器本身不支持，仍是平铺。
- **验证**：已验证。`npx vitest run` 117 个文件 1594 条全过，`npm run build` 通过；在本机 7860 的 Studio 打开 `run-20261204-181955-26e68a` 终审页，两处共 44 条摘要按块级 Markdown 渲染，标题、列表符号、加粗里的代码、本地链接文字均截图确认。
- **附带分析（未改）**：战报摘要下方两条提示——“55 次调用中 54 次上报了用量”缺的是 `M2-T02` 的 `critical_executor` 那次 2400 秒超时被杀的调用（事件 2206），没有用量回执，总花费不含它；“需要原蓝图和第 2 步修订入口才能提出修改”是因为当前引导会话为空（`latest_rfc_draft` 为空、未关联该运行），该运行不是从这个会话的蓝图发车的。
- **提交**：`20a497e`。

<a id="20261204-222125-p10-m1-task-amendment"></a>
### [20261204-222125-p10-m1-task-amendment] Phase 10 M1 任务范围修订恢复人工决策

- 2026-12-04 22:21 PST，在 `baton/26e68a/ms-m1-r1` 修复里程碑审校的阻塞项。修复前，两条新增用例分别用 `smart_guard` 的非叶子任务和 `final_gate_only` 的叶子任务复现了同一问题。机械门禁通过后，策略复审将 `PLAN_AMENDMENT` 改成 `PASS`，运行进入了 `READY_FOR_FINAL_GATE`。
- `src/vibebaton/engine.py` 恢复任务的单次审校路径。所有策略下，任务级 `PLAN_AMENDMENT` 都会保存原始评审，记录 `plan_amendment_requested`，并由现有调度逻辑将运行置为 `WAITING_HUMAN`。`tests/test_approval_policy_web.py` 核对退出码为 0 的门禁回执、修订原因、里程碑分支提交和依赖任务状态。常规 `PASS` 用例继续验证热重载期间的运行快照隔离及最终合并审批。
- 三条里程碑门禁均通过。Python 审批策略、Web、CLI、MCP 与谱系套件 35 项，Web 服务、引擎谱系和标准库兼容套件 108 项，`npm.cmd --prefix web test -- src/policy/approvalPolicy.test.ts` 6 项。既有任务修订通知回归另有 1 项通过。用例运行于隔离 Git 仓库，执行真实机械门禁并使用模拟模型。
- M2 将按 RFC 一并交付叶子校验、策略事件归因、挂账和里程碑第 0 轮补齐。里程碑级 `final_gate_only` 修复循环为过渡实现，轮数保存在内存中，守护进程重启后重置。已自测，待验收。修复差异位于当前工作树，基线为 `a285eab`。

<a id="20261205-005934-p10-m2-deferral-gate"></a>
### [20261205-005934-p10-m2-deferral-gate] Phase 10 M2 叶子任务策略复审门禁修复

- 2026-12-05 00:59 PST，在 `baton/26e68a/ms-m2-r1` 复现 Web 门禁失败。M1 用例对已通过机械门禁的 `final_gate_only` 叶子任务断言一次评审。M2 RFC 要求初审返回 `PLAN_AMENDMENT` 后追加一次带策略事件 ID 的白名单内复审。
- `tests/test_approval_policy_web.py` 核对复审返回无挂账证据的 `PASS` 时，运行进入 `WAITING_HUMAN`，里程碑分支仍指向起始提交。新增从 Web 发车到成功销账的用例，使用真实 Git 和 Python 门禁，验证任务提交范围、策略归因、共享适配器的第 0 轮补齐与最终合并审批。非叶子任务用例继续校验只评审一次，下游保持待派发。
- 修复前原用例实测评审调用两次并失败。修复后三个定向用例通过，审批策略门禁 33 项通过（241.665 秒），Web 与引擎门禁 34 项通过（163.908 秒）。验证使用当前工作树的 `src`。
- 首轮全量门禁运行 1,607 项（1,398.805 秒），退出码为 1，5 项失败、1 项错误、11 项跳过。定向复现了其中三个审批契约问题。示例配置仍含 `rfc_signoff`，导致新项目的 `export-case` 失败输出夹带弃用告警。Guided 选型事件和角色配置响应的测试也沿用了新增策略字段之前的结构。
- `baton.example.toml` 改用新项目默认 `smart_guard` 的规范门禁数组。新增 `baton init` 回归验证生成的配置可无弃用告警加载。Guided 用例同时验证 `lean_flow`、阵容 `preset`、策略快照及幂等重发。角色配置用例核对策略字段和限额默认值共存。三处原失败用例与新增初始化用例均已通过。
- 最终差异的审批契约扩展套件运行 100 项（41.103 秒），99 项通过、1 项按既有条件跳过。审批策略门禁复跑 33 项通过（239.769 秒），Web 与引擎门禁复跑 34 项通过（162.933 秒）。
- 最终 `python -m unittest discover -s tests` 运行 1,608 项（1,382.639 秒），1,593 项通过、11 项跳过、2 项失败、2 项错误，退出码为 1。首轮全量的三处审批契约失败均已消除。
- CLI 超时、门禁取消和孙进程管道清理三项异常在当前树及 M1 基线 `6c7c9c7` 的独立快照复现。受控探针的 `taskkill /T /F` 返回 `Access denied` 且测试子进程保持运行。[CLI 超时](tests/test_cli_usage_billing.py) · [门禁取消](tests/test_gates.py) · [进程管道清理](tests/test_wave1_cli_sandbox.py)
- 跨来源工作区切换用例出现一次客户端 `WinError 10053`，同次服务端记录 `403`。首轮全量、跨来源守卫套件 6 项和故障用例连续 20 次复跑均通过。守卫实现和用例与工作树基线相同。[跨来源守卫回归](tests/test_guided_api.py)
- 原始回执位于 `%TEMP%/vibebaton-m2-r1-20261205-005934/`。`gate-1-final.log`、`gate-2-final.log` 和 `gate-3-final.log` 对应三条里程碑门禁，`baseline-process-lifecycle.log`、`taskkill-probe.log` 和 `origin-guard-repeat.log` 对应异常定位。已自测，待验收。全量门禁待可终止测试子进程树的宿主复验。回退参考为工作树基线 `e47d0e9`。

<a id="20261205-023315-p10-m2-milestone-gate-required"></a>
### [20261205-023315-p10-m2-milestone-gate-required] Phase 10 M2 挂账收口要求里程碑门禁

- 2026-12-05 02:33 PST，在 `baton/26e68a/ms-m2-r2` 修复 M2 审校阻塞项。修复前，新增的三条回归复现了四个输入均以 `FAILED` 结束，包括空门禁、纯空白命令、恢复时已有挂账但缺少门禁，以及门禁未产出结果。
- `src/vibebaton/engine.py` 在策略复审前检查任务所属里程碑是否配置了至少一条非空白门禁命令。缺少门禁时，任务在合入前进入 `WAITING_HUMAN`，请求 `task_scope_amendment`。已有挂账的里程碑在缺少门禁时于第 0 轮派发前请求 `milestone_amendment`，门禁未产出结果时也走同一人工决策。等待期间保留挂账和里程碑分支。
- DeskPilot 回归核对了真实任务门禁回执、人工决策类型、派发次数及挂账事件。恢复用例补回工作簿门禁并批准修订后，在同一运行核验销账并到达 `READY_FOR_FINAL_GATE`。三条定向回归通过（28.566 秒）。
- M2 现有行为补记。机械门禁失败触发任务升级后，专家修复的候选仍经任务审校。第 0 轮执行中断后，恢复时补记 `interrupted`，转入门禁与审校，再按结果决定是否使用常规修复轮次。
- 第一条里程碑门禁 36 项通过（274.877 秒）。第二条首跑暴露了通知用例的夹具缺少里程碑门禁。`tests/test_engine_notifications.py` 补上实际 JSON 校验，保留原有的策略复审和人工批准提示词断言。第二条复跑 34 项通过（164.183 秒）。
- 最终 `python -m unittest discover -s tests` 运行 1,611 项（1,422.870 秒），1,597 项通过、11 项跳过、2 项失败、1 项错误，退出码为 1。异常用例与上轮 M1 基线 `6c7c9c7` 的独立复跑一致，包括 [CLI 超时](tests/test_cli_usage_billing.py)、[门禁取消](tests/test_gates.py) 和 [孙进程管道清理](tests/test_wave1_cli_sandbox.py)。本轮独立复跑重现了这三项异常，相关进程实现和测试文件与该基线一致。
- 本轮用短时测试子进程核对 `taskkill /T /F`，当前 Windows 执行环境返回 `Access denied`，子进程仍在运行。回执位于 `%TEMP%/vibebaton-m2-r2-20261205-023315/`，其中 `gate-1.log`、`gate-2-final.log` 和 `gate-3-final.log` 对应最终三条门禁，`regression.log`、`process-lifecycle.log` 和 `taskkill-probe.log` 对应定向回归、异常复现与权限探针。
- 已自测，待用户验收。专项验证使用隔离 Git 仓库、真实机械门禁和模拟模型。全量门禁需要在可终止测试子进程树的 Windows 环境复验。回退参考为工作树基线 `30455bd`。

<a id="20261205-044656-p10-m3-typed-conflict-gate"></a>
### [20261205-044656-p10-m3-typed-conflict-gate] Phase 10 M3 真实冲突与限额快照回归

- 2026-12-05 04:46 PST，在 `baton/26e68a/ms-m3-r1` 复现第二条 M3 门禁失败。旧测试期望关闭自动解冲突后运行返回 `FAILED`。现行 RFC M3 要求真实冲突进入 `WAITING_HUMAN`，持久化 `merge_conflict` 决策，本轮按该契约补齐回归。
- `tests/test_conflict_resolver_engine.py` 在 `final_gate_only` 下制造实际的并行任务冲突，核对等待任务、决策 ID、候选提交和等待事件一致，并验证已合入任务的成果保留、冲突候选未推进分支、合并工作树已清理。夹具关闭桌面通知，避免自动化测试启动真实通知进程。
- 冲突引擎模块 4 项通过（36.203 秒）。第一条里程碑门禁 30 项通过（74.422 秒），第二条 101 项通过（67.843 秒）。两个门禁均退出码 0，回执中 `ResourceWarning` 为 0。
- 全量门禁触发限额快照的四个旧断言失败，`tests.test_limits_api` 独立复现。`tests/test_limits_api.py` 精确验证含 `approval_policy` 与 `open_decisions` 的八字段响应，覆盖指定运行和最新运行两个查询入口。断言同时核对限额遥测，以及暂停期间出现决策后运行仍处于 `PAUSED`。限额 API 模块复跑 6 项通过（0.988 秒）。
- 当前 Windows 环境的短时子进程探针得到 `taskkill /T /F` 退出码 1 和 `Access denied`，子进程仍运行。独立复跑 M2 已记录的三个进程生命周期用例，重现 CLI 超时和门禁取消后子进程仍写入 `finished`，以及孙进程占用临时目录导致 `WinError 32`。相关实现与测试文件同 M2 基线 `64497ba`。
- 全量 `python -m unittest discover -s tests` 首跑 1,641 项（1,579.996 秒），11 项跳过，6 个失败断言、1 个错误，退出码为 1。四个失败断言来自修订前的限额快照子用例，修订后按模块和发现模式复跑均通过。其余两个失败和一个错误与上述进程生命周期复现一致。全量通过仍需在可终止测试子进程树的宿主复验。
- 两组回归最终合跑 10 项通过（37.307 秒）。已自测，待用户验收。回执目录为 `%TEMP%/vibebaton-p10-m3-r1-20261205-044656/`。`gate-1.log`、`gate-2.log`、`gate-3.log` 对应三条门禁，`limits-api-before.log`、`limits-api-final.log`、`limits-api-discovery.log` 记录快照复现和复跑，`regressions-final.log` 记录最终合跑。`taskkill-probe.log`、`process-lifecycle.log` 记录进程权限证据。工作树基线 `478042a`，回退参考为本轮差异。

<a id="20261205-081420-p10-m4-t07"></a>
### [20261205-081420-p10-m4-t07] Phase 10 审批策略接线与销账回执

- 2026-12-05 08:14 PST，在 `baton/26e68a/m4-t07` 从 `9930614` 接续 M4。工作台通过现有发车意图保存单次策略覆盖，用带版本和幂等键的接口按决策 ID 放行，收到响应后刷新所查看的运行。晨报按离开游标统计，验收页按运行完整事件统计。挂账通过运行范围查询读取，销账链接打开其实际里程碑门禁回执。
- 英文浅色桌面首轮通过项目默认、发车确认、切档及同类自动放行。工作簿任务和里程碑门禁均退出 0，夹具的里程碑审校回执遗漏 `resolved_deferral_ids`，引擎按规则拒绝销账。夹具补齐逐项确认后，真实工作簿门禁与里程碑审校在隔离仓库登记销账。发车覆盖是 `step_by_step`，项目默认仍是 `final_gate_only`。切档后原有三条决策仍等待，显式应用后才消费获免的里程碑决策。勾选同类后，所选任务记为人工批准，同类任务记为策略自动放行。
- 审计覆盖工作台、默认设置、审批选择器、发车确认、任务决策、情境抽屉、晨报和验收页。沿用 Studio 石墨配色与线性图标，以来源任务、验收条款和门禁回执为视觉重点。按 Damir Sokolovsky 的 Unslop（CC BY 4.0）逐遍核对。[Unslop 九遍规则](https://github.com/heydamir/unslop/blob/main/skills/unslop/SKILL.md)

| 检查 | 结果 |
| --- | --- |
| 间距 | 策略选项和折叠标题使用 44px 触控高度。策略区、计数行和挂账明细沿用 4px 间距网格。 |
| 颜色 | 策略、挂账状态和计数使用中性色。门禁通过计数保留按真实回执显示的绿色。 |
| 图标 | M4 组件源码扫描为零表情符号。状态和来源用文字标明。 |
| 文案 | 晨报将旧的裁决总数改为中性标签，另列人工批准和策略自动处理。审批与挂账标签双语对应，英文使用 ASCII。 |
| 字体 | 字号和字重通过令牌契约，审批版本、计数及回执数字对齐。 |
| 布局 | 晨报计数改为平铺，发车与任务决策的策略栏使用分隔线。发车确认、任务决策及抽屉的主操作通过单主按钮断言。 |
| 细节 | 策略编辑保存后焦点返回切档入口。销账链接展开并聚焦对应回执，裁决与回执保留可见焦点环。 |
| 视觉 | 策略提示、挂账及回执保留实际业务信息，状态文本和门禁输出可直接核对。 |
| 动效 | 组件源码与新增策略样式通过循环脉冲和装饰特效检查。 |

- 前端 `npm --prefix web test` 通过 118 个文件、1,668 项，含 `tokensContract.test.ts` 46 项。`npm --prefix web run typecheck` 和生产构建 `npm --prefix web run build -- --configLoader runner` 均退出 0，构建有既有分块体积提示。构建输出到临时目录供浏览器加载。
- RFC 第 15 条使用生产构建 `index-BQkHYzWU.js`，在隔离仓库跑完 8 组中英文、深浅主题组合。`1280×860` 仅用键盘操作，`375×812` 使用 Chromium 触点操作，并在同尺寸用键盘核验焦点。页面和各操作面横向溢出均为 0，共验证 156 次可见焦点，保存 64 张 PNG。每组同时核对一条人工批准、三次策略处理、一个已销账条目和零未销账条目。晨报与验收页均从 `M1-T05` 挂账打开同一条 `M1` 门禁回执，工作簿校验退出 0。浏览器夹具使用模拟模型输出，真实运行 HTTP 接口、Git 隔离和机械门禁。[走查驱动](tests/browser/p10_walkthrough.mjs)
- 浏览器证据位于 `%TEMP%/vibebaton-p10-m4-t07-verified/browser/`。每组的 `out/` 包含截图和 `result.json`。`matrix.json` 的 SHA-256 为 `bc5cf76932c834d641d2d82f94c51fa37eb9438bcdbeda8d5bfd066dcdc9f702`，可通过 `node tests/browser/p10_walkthrough.mjs DIST OUTPUT` 在新的输出目录重跑。
- 全量 `python -m unittest discover -s tests` 运行 1,645 项，1,631 项通过、11 项跳过、2 项失败、1 项错误，退出码为 1（1,483.908 秒）。CLI 超时和门禁取消后，测试子进程仍写入 `finished`。孙进程持有管道的用例在清理临时目录时返回 `WinError 32`。独立子进程探针复现 `taskkill /T /F` 退出码 1、`Access denied`，子进程仍运行。三项与 M3 基线的进程权限异常一致。原始回执为 `%TEMP%/vibebaton-p10-m4-t07-python.log`。
- `tests.test_approval_policy_report` 和 `tests.test_approval_policy_resolve_api` 独立合跑 15 项通过。`git diff --check` 通过，19 个改动路径均在任务白名单内。四个受保护路径的校验与基线一致。
- 更新 [README 审批策略](README.md#approval-policy) 和 [AGENTS.md](AGENTS.md) 入口。前端和浏览器已自测，待用户验收。Python 全量门禁需要具备测试子进程树终止权限的宿主复验。回退参考为工作树基线 `9930614` 和本轮差异。

<a id="20261205-120000-p10-final-gate-merge"></a>
### [20261205-120000-p10-final-gate-merge] Phase 10 自举运行终审合入 main：先清挡路文件，再经 dev 化解冲突

- **目的**：用户在终审页点“批准并合并”后没有合并，要求暂存挡路文件后合并，再解决冲突后合并。
- **第一次失败**：工作区有 7 处未提交文件（`.baton/baton.toml` 和未跟踪的草稿、报告）。这次运行 `start_sha` 为空，走 `web_server.py` 的旧版批准分支：409 只回一句话，不带 `DIRTY_WORKTREE` 码和文件清单，也不支持 `stash_dirty`，界面认不出，没有给出“暂存后批准”的提示。产品缺陷未修。
- **第二次失败**：暂存后再批准，squash 在 `LOG.md`、`LOG-INDEX.md`、`engine.py`、`tests/test_conflict_resolver_engine.py` 冲突。运行期间 main 多了 13 个提交，旧版分支不会自动整合基准。
- **处理**：在临时工作树 `../VibeBaton-merge` 把 main 合进 dev（`74e5add`），冲突处理见该提交说明；另修了合并后才暴露的 3 处测试（两个审批策略 Web 测试类补 `VIBEBATON_DEV_ORIGINS`，清理失败测试的替身补 `resolve_ref_sha`）。随后再次“暂存 → 调 `/finalize` 批准 → 恢复”，合入为 `ca8b7e0`，运行为 `COMPLETED`。
- **文件保全**：两次暂存前都把 7 处文件复制到临时目录；`git stash pop` 会把 LF 文件变成 CRLF，恢复后用备份覆盖，逐字节比对一致。
- **验证**：已验证。合并后的 dev 上 Python 全量 1682 条 0 失败模块（跳过 10 条），前端 1678 条全过，类型检查和构建通过；`ca8b7e0` 与 dev 树完全相同；工作区与 HEAD 一致；运行状态为 `COMPLETED`。
- **留存**：备份标签 `baton-backup/run-20261204-181955-26e68a` 指向合入前的 main（`1332fb6`），可用于回滚。
- **提交**：`74e5add`（dev 上的合并）、`ca8b7e0`（合入 main）；未推送。

<a id="20261205-130000-rfc-studio-workbench-p11-plan-lint"></a>
### [20261205-130000-rfc-studio-workbench-p11-plan-lint] 新 RFC 立项：Studio Workbench Phase 11（计划注册时的确定性体检，Plan Lint）

- **目的**：Phase 10 已合入并推送 `main`（`ca8b7e0`、`1bebd2c`）后，经用户授权把计划体检草稿立项：现行 Phase 10 RFC 原样归档到 [docs/RFC_STUDIO_WORKBENCH_P10.md](docs/RFC_STUDIO_WORKBENCH_P10.md)（文件开头加一行归档说明），草稿写入 [.baton/00_RFC.md](.baton/00_RFC.md)，更新 [AGENTS.md](AGENTS.md) 索引。
- **用户拍板（2026-12-05）**：期号定为 Phase 11，原失败诊断草稿与分支（`feat/p11-failure-diagnosis`，分支名不改）顺延为 Phase 12；体检只报告，不把发现反馈给规划器重生成；本期不升级为拦截。顺序：Phase 10 合入后开工本期，本期合入后再把失败诊断分支变基到最新 `main`。
- **立项前复核**：草稿原按 `834465a` 核对，已按 `1bebd2c` 逐条复核现状核对表与正文里的代码位置，更新 `engine.py`（`_ensure_plan` 及三条分支、精简计划、门禁命令）、`db.py`、`schemas.py`、`evidence.py`、`gates.py`、`report.py`、`case_export.py` 的行号，结论未变。补了一处事实：续跑分支只有在运行尚未登记里程碑时才调用 `register_plan`，所以 M1 的体检钩子改写为「三条路径返回计划之前」，不依赖本次是否调用了 `register_plan`。来源报告未入库，改为纯文字引用，避免公开仓库里出现失效链接。
- **自检**：`check_rfc_readiness` 评分 100、`safe_for_overnight: true`、无缺失章节、零警告；新旧两份 RFC 的相对链接全部可解析；`tests.test_rfc_checker` 通过。回退标签 `pre-rfc-p11-20261205` 指向 `1bebd2c`。
- **未做**：未开工、未启动自举运行、未刷新 `.bootstrap-runner`、未推送。本地草稿 `docs/RFC_PLAN_LINT_DRAFT.md` 保留未入库。四个受保护本地路径保持原状。

<a id="20261205-191000-p11-push-and-bootstrap-start"></a>
### [20261205-191000-p11-push-and-bootstrap-start] 推送 Phase 11 立项并启动自举施工

- **目的**：用户授权推送并启动 Phase 11（计划体检）自举施工。
- **推送**：`main`（`863823d`）与回退标签 `pre-rfc-p11-20261205` 已推送到 `origin`。
- **dev 对齐**：本地 `dev` 原有 Phase 10 自举运行的里程碑提交（`74e5add` 等，树与 `main` 只差 LOG），先打回退标签 `pre-rfc-p11-dev-20261205`（指向 `74e5add`），再把本地 `dev` 指到 `863823d`，让本期里程碑分支从含新 RFC 的基线开始。`origin/dev` 不是 `main` 的祖先，对齐需要强推，所以没推 `dev`，远端 `dev` 保持原样。
- **runner**：`promote-seed --dest .bootstrap-runner` 刷新冻结快照，旧快照留在 `.bootstrap-runner.previous-oim4c_fi`；`engine.py`、`web_server.py`、`approval_policy.py`、`config.py` 的 SHA-256 与源码一致。
- **发车**：用 runner（`PYTHONPATH=.bootstrap-runner/src`）以隐藏窗口执行 `run --mode overnight --detach`，运行 `run-20261205-110544-da3430`，守护进程 pid 16768；规划器 `claude_sub/fable@high` 已开始调用。没有传 `--approval-preset`：审批策略取项目默认，`baton.toml` 里的旧数组按 Phase 10 规则展开为 `task_scope_amendment`、`milestone_amendment`、`final_merge`（档位 `custom`），`rfc_signoff` 记弃用告警后忽略。受保护的 `baton.toml` 未改。
- **验证**：已验证运行创建、策略快照事件 `approval_policy_updated` 与规划器 `role_invoked` 落库，守护进程在跑。施工结果未验证。
- **提交**：本条记录单独提交。

<a id="20261205-203000-p11-rfc-fix-and-run-retry"></a>
### [20261205-203000-p11-rfc-fix-and-run-retry] 修正 Phase 11 RFC 两处歧义，批准 M1-T03 修订，扩大 M1-T02 白名单后重试自举运行

- **起因**：自举运行 `run-20261205-110544-da3430` 约一小时后停在 `WAITING_HUMAN`。M1-T01、M1-T04 已通过；M1-T02（`verify_scope` 回归测试）三次门禁失败后判 `FAILED`；M1-T03（验收条件检查测试）提出 `task_scope_amendment`。两处都源于立项时 RFC 的写法，不是执行模型的错。
  - M1-T02：RFC 同时写了「点分 ID 映射到零个或多个文件记为未能判定」和「本任务新建、仓库里还不存在的测试不报」。T01 按前一句实现，命令里只要有一个新建测试模块，整条命令就记为 `ambiguous_module`，`26e68a` 夹具的 10 个任务一个也标不出。T02 白名单只有测试文件，改不了实现。
  - M1-T03：RFC 要求体检结论与 `derive_evidence` 的 `bound_not_run` 完全一致，但 `derive_evidence` 只把人工确认的绑定计入 `bound_not_run`（`evidence.py:617`、`:684`），只有计划提议的条件不会落入该状态。
- **RFC 修正**（[.baton/00_RFC.md](.baton/00_RFC.md)，用户授权）：只有映射到多个文件才算未能判定，零匹配视为新建测试、跳过且不影响同命令其他引用；一致性断言限定在确认绑定范围内，只有提议的条件只断言体检给出 warning。`check_rfc_readiness` 仍为 100、零警告。运行使用发车时的 RFC 快照，此修正只校正规格，不影响在途运行。
- **运行处置**（按 `26e68a` 的人工修复先例）：
  - 备份计划为 `01_PLAN.dag.before-m1-t02-scope-fix.json`，在 `01_PLAN.dag.json` 里给 M1-T02 白名单加 `src/vibebaton/plan_lint.py` 和 `tests/test_plan_lint.py`（后者有一条按旧写法断言 `tests.test_missing` → `ambiguous_module`），`verify_cmd` 加跑 `tests.test_plan_lint`，删去原描述里「不得修改 plan_lint.py、留给 M1-T05」一句，追加零匹配规则与「不得为掩盖回归削弱或删除断言」的范围说明；`validate_graph` 通过。
  - 用 runner 的 `resolve --resume` 批准 M1-T03，备注写明上述一致性范围；守护进程启动后因 M1-T02 已 `FAILED` 立即判里程碑失败，运行转 `FAILED`。
  - 用 runner 代码按 Studio `/retry` 的同样步骤（`retry_failed_run`、`resume_run`、派生守护进程）重试，运行恢复 `RUNNING`，M1-T02（`codex_sub/gpt-6.2-sol@max`）与 M1-T03 重新执行。
- **验证**：已验证运行状态、事件与两项任务重新分配落库；两项任务能否通过未验证。
- **反思**：立项前复核只核了行号，没有逐句核对 RFC 自身规则之间以及与现有证据模型的一致性；这两处本可在立项时发现。
- **提交**：本条记录与 RFC 修正同一提交。

<a id="20261205-213000-local-branch-cleanup"></a>
### [20261205-213000-local-branch-cleanup] 清理本地分支，删除已入 RFC 的计划体检草稿

- **目的**：用户要求删除计划体检草稿、清理分支。
- **草稿**：删除未入库的 `docs/RFC_PLAN_LINT_DRAFT.md`，内容已在 `.baton/00_RFC.md`（Phase 11）。
- **已合入分支**：用 `git branch -d` 删除 57 个已合入 `main` 的本地分支（`feat/*`、`fix/*`、`docs/*` 等）。保留 `main`、`dev`（已对齐 `main`）、`unslop` 与 `feat/p11-failure-diagnosis`（各有工作树、未合入），以及在跑运行 da3430 的 `milestone/da3430-m1` 和 `baton/da3430/*`。只删本地，远端未动。
- **旧运行里程碑分支**：用 `git branch -D` 删除 43 个已结束运行的 `milestone/*` 分支（内容已以 squash 方式合入 `dev`/`main`，不是祖先，所以要强删）。删除前的指向如下，需要时可用 `git branch <名字> <提交>` 恢复（提交在被 gc 前仍可取回）：`milestone/03d01c-m1`@`a79f8ae`、`milestone/03d01c-m2`@`0360f6d`、`milestone/03d01c-m3`@`cbe580a`、`milestone/03d01c-m4`@`4c8df48`、`milestone/1a833f-m1`@`80df7f9`、`milestone/1a833f-m2`@`7e6163b`、`milestone/1a833f-m3`@`c717927`、`milestone/25c18a-m1`@`97e0e5a`、`milestone/25c18a-m2`@`c324048`、`milestone/25c18a-m3`@`740e604`、`milestone/25c18a-m4`@`ca64e6c`、`milestone/26e68a-m1`@`0cd3f23`、`milestone/26e68a-m2`@`0c6351b`、`milestone/26e68a-m3`@`87b9ae7`、`milestone/26e68a-m4`@`7a03472`、`milestone/6387b6-m1`@`caeae04`、`milestone/6387b6-m2`@`3df9b89`、`milestone/6387b6-m3`@`01a7470`、`milestone/67cb66-m1`@`7f6ccb4`、`milestone/67cb66-m2`@`ee954f7`、`milestone/67cb66-m3`@`46e8021`、`milestone/7aac35-m1`@`debdb9f`、`milestone/7aac35-m2`@`1cbf0c9`、`milestone/7aac35-m3`@`d7cd7fe`、`milestone/9a8071-m1`@`ee8d72b`、`milestone/9a8071-m2`@`3dff256`、`milestone/b2b3ff-m1`@`7f6c737`、`milestone/b2b3ff-m2`@`9b8f377`、`milestone/b2b3ff-m3`@`434ac30`、`milestone/b2b3ff-m4`@`4c9aa1e`、`milestone/b2b3ff-m5`@`b977bad`、`milestone/cae4b2-m1`@`607d74e`、`milestone/cae4b2-m2`@`563c9fc`、`milestone/cae4b2-m3`@`72631fc`、`milestone/e33e97-m1`@`f061c70`、`milestone/e33e97-m2`@`d5dfd44`、`milestone/e33e97-m3`@`443e45c`、`milestone/e815d5-m1`@`eb9c3a8`、`milestone/e815d5-m2`@`a827417`、`milestone/e815d5-m3`@`0af7b50`、`milestone/fc2591-m1`@`c16bccd`、`milestone/fc2591-m2`@`bbda514`、`milestone/fc2591-m3`@`453dc61`。
- **验证**：`git branch` 只剩 `main`、`dev`、`unslop`、`feat/p11-failure-diagnosis`、`milestone/da3430-m1`、`baton/da3430/m1-t05`；在跑运行未受影响。

<a id="20261205-220000-studio-rebuild-restart"></a>
### [20261205-220000-studio-rebuild-restart] 重建前端并重启 7860 Studio，加载 Phase 10 审批策略界面

- **起因**：用户开着的 Studio（PID 101936）在 2026-12-04 23:46 启动，`web/dist` 构建于 2026-12-05 09:10，都早于 Phase 10 合入（`ca8b7e0`，10:06），界面里没有审批策略选择器。
- **处理**：在 `web/` 运行 `npm.cmd run build -- --configLoader runner` 重建 `web/dist`；用 WMI 隐藏窗口按原方式运行 `scripts/launch-studio.ps1 -Repo D:\Projects\VibeBaton\.`，脚本停掉旧实例并以 `--app` 拉起新实例（PID 76240，从仓库 `src` 加载代码）。自举运行 da3430 的守护进程（PID 74136）是独立进程，重启后仍在运行。
- **验证**：已验证。内置浏览器打开 `#/settings/project`，「Project defaults」下显示「Default approval policy」三档（Smart guard 标 Recommended），当前档位 Custom、Approval gates 已开 3/4，带「Save approval policy」按钮。第一次打开时服务还没起来，项目默认值显示加载失败，刷新后正常。
- **提交**：本条记录单独提交；`web/dist` 不入库。

<a id="20261205-223000-da3430-smart-guard-and-handoff-removal"></a>
### [20261205-223000-da3430-smart-guard-and-handoff-removal] 自举运行 da3430 中途切到 smart_guard，删除 HANDOFF_PHASE2.md

- **目的**：用户已在 Studio 把项目默认审批策略改为 smart_guard（`baton.toml` 的 `require_human_approval_at` 变为 `["milestone_amendment", "final_merge"]`，旧的 `rfc_signoff` 一并去掉）。该改动按 Phase 10 的快照隔离不影响在途运行，所以经用户同意把在跑的 `run-20261205-110544-da3430` 也切过去，并删除早已过期的交接文件。
- **切档**：调用 Studio（7860）的 `POST /api/runs/<id>/approval-policy`，`gates = ["milestone_amendment", "final_merge"]`、`expected_policy_version = 1`，带幂等键。返回 `version 2`、`preset smart_guard`、没有待决卡点，也就没有因新策略被豁免的卡点。事件流新增 `approval_policy_updated`（`actor = human`、`source = explicit`、`scope = run_baseline`），运行保持 `RUNNING`。此后符合条件的任务范围缺口按 Phase 10 的受控挂账流程处理；里程碑修订与最终合并仍需人工。
- **删除**：删除未入库的 `HANDOFF_PHASE2.md`（Phase 2 交接文件，文件自述「Phase 2 完成后可以删」），用户确认。
- **验证**：已验证接口返回与事件落库。新策略在后续卡点上的实际效果未验证。

<a id="20261205-224500-report-to-docs-and-dev-force-push"></a>
### [20261205-224500-report-to-docs-and-dev-force-push] 研究报告入库到 docs，远端 dev 强推对齐

- **报告入库**（用户同意）：把未入库的 `reports/PMP 思想优化多智能体编排.md` 移到 [docs/REPORT_PMP_ORCHESTRATION.md](docs/REPORT_PMP_ORCHESTRATION.md)，正文不改，只在标题下加一行说明：它是 Phase 11 的来源；文中提到的四份研究笔记是本地文件、没有入库；现状描述以 `656f751` 为准。入库前查过，没有邮箱、密钥或本机用户路径，也没有相对链接。`research_notes/` 按建议留在本地。`.baton/00_RFC.md` 的来源行改回指向该文件的链接（立项时因报告未入库改成了纯文字）。
- **远端 dev 强推**（用户同意）：`origin/dev` 停在 Phase 9 时期的 `f8e5e39`，内容早已压成一个提交进了 `main`，和 `main` 分叉。先把指向它的本地标签 `pre-rfc-p10-dev-20261204` 推到远端留底，再用 `--force-with-lease=dev:f8e5e39` 把 `dev` 推成本地 `dev`（`863823d`，自举运行 da3430 的基线，是 `main` 的祖先）。推送前核对过：默认分支是 `main`，`dev` 没有分支保护，也没有指向 `dev` 的开放 PR。
- **验证**：`origin/dev` 与本地 `dev` 都是 `863823d`，且是 `main` 的祖先；远端标签 `pre-rfc-p10-dev-20261204`、`pre-rfc-p11-dev-20261205` 都在。

<a id="20261205-230000-budget-lineup-plan-removal"></a>
### [20261205-230000-budget-lineup-plan-removal] 删除已落地的预算阵容开工单

- **目的**：用户确认删除未入库的 `docs/budget_lineup_plan.md`。它是「预算档位驱动推荐阵容」的开工单，对应功能已随 `feat/budget-lineup-and-studio-fixes` 合入 `main`。
- **说明**：现行 RFC 的约束里仍把它和 `HANDOFF_PHASE2.md` 列为受保护本地路径。两个文件都已由用户确认删除，这条约束现在只剩 `.baton/baton.toml` 和 `.baton/guided/` 有实际意义。在跑的运行用的是发车时的 RFC 快照，所以 RFC 原文不改，下一期立项时再更新受保护路径清单。
- **验证**：文件已不存在；它从未入库，git 中无变化。

<a id="20261206-002200-assistant-design-feasibility-revision"></a>
### [20261206-002200-assistant-design-feasibility-revision] 助手预研方案书按可行性评审修订

- **目的**：用户要求分析 [docs/DESIGN_STUDIO_ASSISTANT.md](docs/DESIGN_STUDIO_ASSISTANT.md) 的可行性，并把评审意见落进方案书。结论是总体可行、无技术硬阻塞，但原稿有四处设计缺口。
- **改动**：只改这一份预研稿（未入库），不动 `.baton/00_RFC.md` 和业务代码。新增 4.1.1 通道能力差；CLI 通道改为只读模板加预取模式、不做工具循环；API 通道加工具调用能力探测与数据外发告知；A 级动作改为白名单，B 级撤销加哈希校验，D 级写明切换工作区是服务器全局动作；新增提示词注入防护三条约束；期次 I 拆成 I-a / I-b / I-c；待核实清单从 5 项增到 8 项。第 2 节已拍板的十项决策未改。
- **原因**：订阅 CLI 是无状态单次调用，接不了自定义工具，原稿把工具循环画成在线层的统一能力，立项后会返工；五个 CLI 施工模板全带写权限参数，助手不能复用；原期次 I 含六大块，比已交付的任何一期都大；传输层改为新增 `assistant_transport.py` 而不扩展 `http_provider.py`，是为了不动引擎的调用路径。
- **验证**：方案书第 3 节的代码事实已对照当前工作树核实（`http_provider.py` 单轮非流式、`SUPPORTED_KEYS` 五个键、`brainstorm.py` 的 `_invoke` 绕过并发槽、`overlay.ts` 单浮层互斥、`_switch_workspace` 不检查活跃运行、`baton.example.toml` 的 CLI 模板参数）。**未核实**：活跃运行期间切换工作区的后果、主工作树有未提交改动时的发车与合并行为、各端点的流式工具调用兼容性，三项均已写入方案书第 8 节第 6–8 条。
- **提交**：与本条记录同一提交，方案书随之入库。

<a id="20261206-002700-da3430-gate-timeout-raise"></a>
### [20261206-002700-da3430-gate-timeout-raise] 自举运行 da3430 门禁超时调到 3600 秒并重启守护进程

- **目的**：M2-T06 第 1 次尝试的验收命令在 1800 秒处超时（exit=124），测试在正常推进，并没有失败。门禁超时写死在 `gates.py` 的 `run_gate_command` / `run_gate_suite` 默认参数里（1800 秒），`baton.toml` 没有对应配置项。M1 门禁单跑全量 Python 测试已经用了 1787 秒；T06 的验收命令先跑前端测试、类型检查和构建，再跑全量测试，必然超时。M2 里程碑门禁的全量测试也很可能超时。用户选择调高超时并重启。
- **改动**：只改冻结的执行器快照 `.bootstrap-runner/src/vibebaton/gates.py`（不入库），两个默认值从 1800 改成 3600；仓库代码不动。原文件备份在会话临时目录。
- **重启**：强制结束旧守护进程（pid 74136）及其 codex 子进程树，丢掉了正在跑的 T06 第 2 次尝试。之后执行 `store.resume_run`：先清掉死掉的执行锁，把忙碌中的任务改回 PENDING、运行改为 PAUSED，再恢复为 RUNNING。然后用快照 `PYTHONPATH` 拉起新守护进程（pid 56516）。
- **验证**：事件依次记录了 `executor_recovered`、`run_resumed`、`daemon_spawned`；M2-T06 已重新分配给 critical_executor（第 3 次尝试），codex 进程在跑。新超时下门禁能否跑完，要等 T06 的验收结果才知道。
- **遗留**：全量测试已接近 30 分钟，应另立任务提速，或让门禁超时可配置；下次 `promote-seed` 会覆盖本次快照改动。

<a id="20261206-010100-assistant-design-codex-revision"></a>
### [20261206-010100-assistant-design-codex-revision] 助手预研方案书经 Codex 修订，复核后补四处

- **目的**：用户让 Codex 审查优化了 [docs/DESIGN_STUDIO_ASSISTANT.md](docs/DESIGN_STUDIO_ASSISTANT.md)（上一版 `881459b`），要求复核并修掉发现的小问题。本条同时补记 Codex 那一轮修订，它当时没有写 LOG。
- **Codex 修订的要点**：第 3 节改为实测基线（工作区切换、主工作树与施工基线、精简流程、只读 CLI、Phase 12 诊断、设置页模态对话框）；CLI 通道改为复用 `rfc_format.dispatch_read_only` 已有的五套只读启动参数，纠正了上一版「须另配只读模板」的说法；D 级从「核实前默认拒绝」改为允许切换，条件是确认卡绑定工作区与对象状态、切换后旧卡失效、同一操作最多执行一次；B 级收紧为仅项目空闲时可写；C 级只在 `plan_flow` 判为 `lean` 时显示精简发车；新增 7.1 两条验收场景（有失败回执、证据不足）。
- **本轮复核后的四处修改**：文件头修订记录 ID 原先指向 LOG 中不存在的条目且标注太平洋时间，改为本条 ID；4.1.1 标题由「三种通道」改为「四个能力档位」，与表格一致；拒绝码 `BOUNDARY_ACTIVE_MERGE_LOCK` 改名 `BOUNDARY_RUN_IN_PROGRESS`，与 B 级的新规则范围一致；4.4 补一条工具往返的轮数与字数硬上限。
- **验证**：Codex 新增的 9 处代码引用已对照 `main`（`2a18c39`）和诊断分支（`3aaec30`）逐一核对，符号与行号一致。**未核实**：第 3 节所述的临时仓库实测与「70 项前端、19 项后端测试通过」，工作树里没有留下脚本或产物，只确认其结论与代码逻辑不矛盾。
- **遗留**：第 3 节记录的「A 的旧页面延后提交，实际改到 B」是 Studio 现存缺陷，与助手无关，方案只防护了助手的确认卡，普通页面请求未处理，需另行立项修复。
- **提交**：与本条记录同一提交。

<a id="20261205-215829-p11-m1-t05-plan-lint-engine"></a>
### [20261205-215829-p11-m1-t05-plan-lint-engine] Phase 11 M1-T05 计划体检引擎接入

- 2026-12-05 21:58 PST，按 M1-T05 在 `baton/da3430/m1-t05` 接入计划体检。规划器、精简和预供计划三条路径均在任务派发前记录 `plan_lint_reported`，续跑复用同一入口。体检使用冻结的 RFC 快照、已确认的验收绑定和最近一次流程选择。
- 回归示例的 `verify_cmd` 引用了仓库内已有的 `tests/verify_greeting.py`，首次体检产生一条 `verify_scope`。原样续跑沿用首份报告。将该文件追加到 `allowed_paths` 后续跑，报告增加一份，计划哈希改变，对应发现消除。[引擎回归](tests/test_plan_lint_engine.py)
- RFC 快照沿用证据的路径规则和读取上限。快照打开异常和体检内核异常均触发 `plan_lint_failed`，消息上限为 500 字符。内核故障用例仍通过里程碑并到达 `READY_FOR_FINAL_GATE`。
- 接入前的预供计划用例复现了报告数为 0。`python -m unittest tests.test_plan_lint_engine tests.test_engine_lean_flow tests.test_plan_lint tests.test_plan_lint_verify_scope tests.test_plan_lint_criteria tests.test_plan_lint_overlap tests.test_stdlib_only` 通过 47 项（87.977 秒）。快照读取故障用例与 `tests.test_evidence` 合跑 21 项通过。门禁回执位于 `%TEMP%/vibebaton-da3430-m1-t05-gate.log`。
- 隔离 Git 和 SQLite 回归使用模型 CLI 替身核对事件顺序。单独调用钩子时，子进程、模型派发、通知和人工等待均为 0，状态、计划文件和运行限额前后一致。
- 已自测，待用户验收。回退参考为工作树基线 `0a8f7fa` 和本轮差异。

<a id="20261206-004421-p11-m2-t06"></a>
### [20261206-004421-p11-m2-t06] Phase 11 M2-T06 晨报接线与双语双主题走查

- 2026-12-06 00:44 PST，在 `baton/da3430/m2-t06` 从 `7e531d8` 接续 M2-T01 至 M2-T05。晨报的固定计数列表接入 `plan_lint_warnings`，用中性文字呈现「计划体检警告」和 `Plan check warnings`。服务器返回 `0` 时显示零，旧版响应省略字段时省略该行。[晨报组件](web/src/components/guided/BriefingRunBlock.tsx) · [双语回归](web/src/components/guided/BriefingRunBlock.test.ts)
- 运行总览沿用 Studio 的石墨配色和现有运行抽屉。验收时核对计数、对应的任务与命令，以及是否保留唯一主操作。按 Damir Sokolovsky 的 Unslop（CC BY 4.0）逐遍复核体检区、晨报文案和实时事件。[Unslop 九遍规则](https://github.com/heydamir/unslop/blob/main/skills/unslop/SKILL.md)

| 轮次 | 结果 |
| --- | --- |
| 间距 | 将体检区继承的 6px 和 2px 间距对齐 4px 网格，展开入口的实际高度至少为 44px。 |
| 颜色 | 警告、提示、未能判定和零结果沿用中性文本与分隔线令牌。次级文字与抽屉底色对比度在浅色为 5.19:1，深色为 5.84:1。 |
| 图标 | 展开入口使用浏览器原生指示符，计数和事件标签用文字区分。 |
| 文案 | 只有失败事件时显示失败提示。双语键位一致，20 个英文短标签通过 ASCII 和句首大写检查。实时事件的两类标题与摘要均有双语映射。 |
| 字体 | 计数使用 `tabular-nums`，数字字重绑定 `--fw-strong`，文件和命令使用现有等宽字体。中文启用严格换行。 |
| 布局 | 长文件名在窄屏内换行，浏览器记录页面、抽屉、体检区、时间线和晨报的横向溢出，以及运行总览主按钮数。 |
| 细节 | 验证键盘焦点环、展开和收起、触屏点击，以及体检失败后保留上次报告。 |
| 视觉 | 检查项目用分隔线、标题和实际文件或命令构成，四类运行历史均核对了截图和 DOM 内容。 |
| 动效 | 体检区沿用原生折叠，样式契约通过装饰动画检查。 |

- 夹具在隔离 Git 仓库和 SQLite 中生成真实体检报告。混合报告为 `2 / 1 / 1`，零结果为 `0 / 0 / 0`，历史运行显示无记录提示。重新体检从不同计划哈希中只显示最新的 `1 / 0 / 0` 及对应文件。晨报四条运行的警告数分别为 `2 / 0 / 0 / 1`，`other` 均为 `0`。[夹具](tests/browser/p11_fixture.py) · [走查驱动](tests/browser/p11_walkthrough.mjs)
- Chromium `158.0.8127.108` 加载生产构建 `index-DG1s-zBX.js`，覆盖 8 组。桌面 32 次键盘操作均验证了可见焦点，窄屏 32 次操作使用 Chromium 触点。两种语言的实时列表均出现 `plan_lint_reported` 的本地化标题，随后通过真实 SSE 收到 `plan_lint_failed` 并渲染对应标题。验收范围为隔离 Studio 与 Chromium 触屏模拟。

| 语言 | 主题 | 1280×860 键盘，溢出 / 主按钮峰值 | 375×812 触屏，溢出 / 主按钮峰值 |
| --- | --- | --- | --- |
| zh | 浅色 | 通过，0px / 1 | 通过，0px / 1 |
| zh | 深色 | 通过，0px / 1 | 通过，0px / 1 |
| en | 浅色 | 通过，0px / 1 | 通过，0px / 1 |
| en | 深色 | 通过，0px / 1 | 通过，0px / 1 |

- 48 张截图和逐组 `result.json` 位于 `%TEMP%/vibebaton-p11-m2-t06-evidence-20261206-004311/`。`matrix.json` 的 SHA-256 为 `1ae2ec59dbbf0bdb372565e36e6a24f508ac15f5d6156e86dae3011ef1f37e43`。用 `node tests/browser/p11_walkthrough.mjs DIST OUTPUT` 在新输出目录复跑。此宿主默认 Chromium 在 DevTools `Page.enable` 超时，设置 `P11_CHROME_NO_SANDBOX=1` 后完成矩阵。夹具用已提交的隔离仓库和活跃运行会话进入施工页，避免启动向导中断键盘走查。
- 修复前晨报的 4 条标签与计数断言复现缺失，接线后 6 项全部通过。`npm --prefix web test` 通过 121 个文件的 1,712 项，含 46 项令牌契约。`npm --prefix web run typecheck` 和使用 `--configLoader runner`、输出到临时目录的生产构建通过。
- Python 专项门禁运行 69 项，68 项通过、1 项跳过，覆盖体检引擎、晨报、脱敏导出与标准库约束。`python -m unittest discover -s tests` 运行 1,724 项，1,709 项通过、11 项跳过、2 项失败、2 项错误，耗时 1,417.542 秒，退出码 `1`。回执位于 `%TEMP%/vibebaton-p11-m2-t06-python.log`。
- 四项全量异常均可独立复现。`test_timeout_applies_while_cli_has_not_read_prompt` 和 `test_cancelled_gate_stops_its_worker` 的子进程继续写入 `finished`。`test_timeout_keeps_partial_output` 和 `test_3c_escaped_grandchild_holding_pipes_does_not_hang_cli_or_gate` 清理临时目录时返回 `WinError 32`。单独对测试子进程执行 `taskkill /T /F` 得到 `Access denied`，退出码 `1`，子进程仍存活。Python 全量待具备子进程树终止权限的宿主复验。
- `git diff --check` 与十路径白名单校验通过。晨报、运行总览与浏览器走查已自测，待用户验收。可展开混合报告核对 `2 / 1 / 1`，再从「离开期间」查看该运行的晨报警告数 `2`。执行策略拦截了中间走查目录的递归清理，临时输出留在 `%TEMP%`。回退参考为工作树基线 `7e531d8` 和本轮差异。

<a id="20261206-030000-p11-final-gate-merge"></a>
### [20261206-030000-p11-final-gate-merge] Phase 11 自举运行 da3430 终审合入 main

- **目的**：da3430 两个里程碑通过、停在待终审。用户先让核对，核对后同意按 P10 的办法合入。
- **核对**：dev 比运行起点 `863823d` 多 M1、M2 两个里程碑提交，32 个文件，业务代码为新增的 `plan_lint.py` 和 `engine.py`、`report.py`、`case_export.py` 的小改动；`.baton/baton.toml`、`.baton/guided/` 未被触碰。验收第 11 条以 M2 里程碑门禁回执为证（五条命令全过，全量 Python 1724 条），门禁所跑代码树与 dev 相同。第 1 至 9 条逐条找到对应测试（如 26e68a 修复前恰好标出 10 个任务、体检结论与 `derive_evidence` 的 `bound_not_run` 一致、续跑改计划新增报告、体检零副作用），均在门禁中跑过。第 10 条没有只采信执行者报告：用 dev 重新构建，重跑 `tests/browser/p11_walkthrough.mjs`，中英文 × 深浅主题 × 1280 键盘 / 375 触屏共 8 组全部通过，并抽看截图。
- **合入**：运行期间 main 多了 10 个文档和 LOG 提交，运行没有记录 `start_sha`，走旧版批准路径。先把 8 个未提交文件（`.baton/baton.toml`、`docs/DESIGN_STUDIO_ASSISTANT.md`、`.baton/guided/`、`docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md`、`research_notes/`）连同 SHA-256 备份到临时目录。在临时工作树把 main 合进 dev（`af58c91`），只有 `LOG.md`、`LOG-INDEX.md` 冲突：取 main 的全文，再把 dev 独有的两条运行记录追加到末尾，并按锚点重算全部索引行号（顺带修正了 main 上 9 条早已错位的行号，核对后全部索引行都指向正确锚点）。合并后前端 1712 条、类型检查、Python 全量 1724 条（跳过 10 条）全过。随后暂存未提交文件、调 `/finalize` 批准，合入为 `613b879`，运行为 `COMPLETED`；恢复暂存后用备份覆盖，8 个文件逐字节校验一致。
- **验证**：已验证。`613b879` 与 dev 树完全相同；工作区只剩原有的 5 处未提交项；运行状态 `COMPLETED`。回滚可用运行开始时的备份标签 `baton-backup/run-20261205-110544-da3430`（指向 `863823d`）或合入前的 main `1dcf861`。
- **未做**：未推送。门禁超时可配置（`feat/gate-timeout-config`）和 Studio 门禁可见性、画布修复（`fix/studio-gate-visibility-and-canvas`）两个分支尚未变基合入；执行器快照仍是改过门禁超时的旧快照，未 `promote-seed`；测试计时测量尚未做。

<a id="20261206-013000-gate-timeout-config"></a>
### [20261206-013000-gate-timeout-config] 门禁命令超时改为可配置（policies.gate_timeout_sec）

- **目的**：自举运行 da3430 的 M2-T06 在 1800 秒硬超时处被掐断，只能改冻结的执行器快照绕过（见 [20261206-002700-da3430-gate-timeout-raise](#20261206-002700-da3430-gate-timeout-raise)）。用户要求提前把超时做成可配置项，避免 Phase 12 再遇到同样问题时又要改快照。测试提速等 da3430 跑完再单独测量。
- **改动**（分支 `feat/gate-timeout-config`，工作树 `VibeBaton-gate-timeout`）：`config.py` 的 `PolicySettings` 新增 `gate_timeout_sec`，默认 1800，保持原行为；非正数直接报配置错误。引擎的 `_run_gates` 和 Studio 终审时在集成提交上跑的门禁（`_gate_integrated_commit`）都读这个值。`baton.example.toml` 加了一行注释说明。新增 `tests/test_gate_timeout_config.py`。`test_gate_feedback.py`、`test_allocation.py` 里两个假门禁函数的签名补上 `timeout_sec`。
- **原因**：放在 `[policies]` 而不是 `[daemon]`，因为它约束的是验收策略，和 `machine_gate_before_ai_review` 同类；引擎每次跑门禁都从热加载的配置读取，改 `baton.toml` 后下一次门禁就生效。没有做按里程碑或按任务配置超时，现在没有这个需求。另开分支是因为 da3430 会改 `engine.py`，直接改 main 可能和它的终审合入冲突。
- **验证**：先写测试，确认失败，再实现。全量 `python -m unittest discover -s tests`：1686 个测试，1657 秒，只有 `test_web_fullstack` 的 2 个用例因新工作树没有 `web/node_modules`、前端构建失败而报错。把主工作树的 `node_modules` 用目录联接挂进来后，重跑 `tests.test_web_fullstack`，5 个全部通过。
- **后续**：P11 合入 main 后把本分支变基、合入，再 `promote-seed` 更新执行器快照。本地 `.baton/baton.toml` 要加 `gate_timeout_sec = 3600` 才能真正放宽，它是受保护路径，需用户同意后再改。

<a id="20261206-012000-canvas-row-overlap"></a>
### [20261206-012000-canvas-row-overlap] 运行画布同列卡片上下重叠修复

- **目的**：用户反馈画布上每个框上下重叠。在 Studio 里打开 da3430 量了节点位置：同一里程碑的任务卡片纵向间距是 150px，而任务卡片实际渲染高 175px，相邻两张重叠 25px。`buildLiveRunGraph` 里专家会诊成员的纵向排布也用同一个 150。
- **改动**（分支 `fix/studio-gate-visibility-and-canvas`，工作树 `VibeBaton-studio-fixes`）：`web/src/engine/liveRunGraph.ts` 抽出 `LIVE_ROW_GAP = 200`，任务行、里程碑评审卡的居中位置、会诊成员行都改用它。`liveRunGraph.test.ts` 加了间距测试。
- **原因**：只改间距常量，不改卡片尺寸，也不引入自动布局库；`liveRunGraph.ts` 不在 da3430 的白名单里，和在跑的运行不冲突。
- **验证**：先写测试，确认在 150px 时失败，再改。`src/engine` 下 vitest 218 个用例全部通过。用本分支构建的前端在 7861 端口打开 da3430：15 个节点两两检查包围盒，没有重叠；截图确认。

<a id="20261206-013500-gate-visibility"></a>
### [20261206-013500-gate-visibility] Studio 详情面板显示门禁记录和运行中门禁的实时输出

- **目的**：用户反馈门禁的实时信息看不到，全量测试的信息也看不到。排查结果有两层。第一，门禁命令的输出要等命令结束才一次性收回，运行中没有任何地方可读。第二，门禁回执其实已经记下（命令、通过与否、耗时、输出末尾），但任务和里程碑的详情面板都不显示，只有事件流和终审简报里零星可见，所以 M1 那次 1787 秒的全量测试在 M1 详情里一个字都没有。用户选择两块都做。
- **A：详情里显示门禁记录**：新增 `web/src/components/guided/GateActivity.tsx`（及 css、测试），挂在任务详情和里程碑详情下方，列出该任务或里程碑的全部回执，最新在前：命令、通过或未通过、退出码、用时，可展开看输出末尾；unittest 输出会单独提出 `Ran N tests in Xs · OK / FAILED (...)` 汇总行。数据用工作台已经加载的回执，不加接口。
- **B：运行中的实时进度**：`gates.py` 的 `run_gate_command` 新增可选 `live_log`，输出边读边追加写入日志文件（上限 16 MB），结束时写一行带退出码的结尾标记；`run_gate_suite` 新增 `on_command_start` 回调。引擎 `_run_gates` 在每条命令开始前记一条 `gate_started` 事件（第几条、共几条、命令、超时上限、日志键），日志放在 `.baton/runs/<run>/gates/<键>.log`。Studio 新增 `GET /api/runs/<id>/gate-logs/<键>`，只认本运行 `gate_started` 事件记录过的键，返回日志末尾 16 KB 和是否已结束。前端在任务处于 GATE_CHECKING 或里程碑处于 RUNNING、且该目标最近一次 `gate_started` 之后还没有新回执时，显示「正在跑第 k/n 条检查」、命令、已用时间、超时上限和最新输出，每 3 秒刷新一次、自动滚到最新一行，读到结束标记后停止。事件流标签补了 `gate_started`。
- **原因**：实时输出走文件加轮询，不走事件流，避免把大量输出写进数据库；接口只按已记录的键读文件，防止路径穿越。文案放在组件内（沿用 `BriefingRunBlock` 的做法），没有放进 `messages.ts`，因为 da3430 正在改那个文件，减少变基冲突。通过状态不用绿色，遵守样式契约测试（`--status-passed` 只许终审面板使用）。本分支改为基于 `feat/gate-timeout-config`，因为两边都改了 `_run_gates` 同一行。
- **范围限制**：B 要改引擎，正在跑的 da3430 用的是冻结的执行器快照，所以它不会产生 `gate_started`，只能看到 A 的回执列表；P11 合入、本分支合入并重新 `promote-seed` 之后的运行才有实时输出。Studio 终审在集成提交上跑的门禁（`_gate_integrated_commit`）没有接实时日志。
- **验证**：后端新增 `tests/test_gate_live_log.py`（运行中写入、结尾标记、回调顺序、末尾截断、引擎事件、接口 404 规则），先失败后通过；三个旧测试里的假门禁函数补了新参数。前端 vitest 全部 1686 个用例通过，`tsc` 通过，构建通过。浏览器实测：用临时仓库造了一个任务处于门禁中的运行，详情面板显示运行中的命令、已用时间、上限，输出每秒增加的行能在刷新后出现并保持滚到底部；同一运行里另一个任务显示一失败一通过两条回执和汇总行；用本分支 Studio 打开 da3430，M1 详情显示全量测试「Ran 1720 tests in 1783.094s · OK (skipped=10)」，M2-T06 显示超时那次（退出码 124）和通过那次。全量 Python 测试 1691 个通过（跳过 10 个），用时 1645 秒。

<a id="20261206-033500-gate-branches-merge"></a>
### [20261206-033500-gate-branches-merge] 门禁超时可配置与 Studio 门禁可见性两个分支变基合入 main

- **目的**：用户要求把 `feat/gate-timeout-config` 和 `fix/studio-gate-visibility-and-canvas` 变基合入 main（Phase 11 已于 `613b879` 合入并推送）。
- **变基**：超时分支变基到 `ef2a20b`，可见性分支再用 `--onto` 接到新的超时分支上。三个提交都只在 `LOG.md`、`LOG-INDEX.md` 冲突，处理方式与 P11 合入相同：取基准的全文，把该提交新增的 LOG 条目追加到末尾，再按锚点重算索引行号，最后核对每条索引都指向正确锚点。代码文件（含 P11 也改过的 `engine.py`、`liveEvents.ts`、`test_engine_lean_flow.py`）均自动合并。
- **验证**：在三者合在一起的提交上重跑：前端 1720 条通过、类型检查通过、构建通过，Python 全量 1733 条通过（跳过 10 条），用时 1724 秒。随后 main 快进到 `f17aa33`（`61bb033` 超时配置、`9211e4d` 画布重叠、`f17aa33` 门禁记录与实时输出）。
- **收尾**：删除两个临时工作树；删除前先拆掉指向主工作树 `web/node_modules` 的目录联接，确认主工作树的依赖目录完好。两个分支名保留未删。
- **未做**：未推送；执行器快照仍是旧的（`gates.py` 手改为 3600 秒），尚未 `promote-seed`；受保护的 `.baton/baton.toml` 尚未加 `gate_timeout_sec`。主工作区另有其他会话未提交的 `src/vibebaton/cli.py`、`tests/test_desktop_app.py`、`src/vibebaton/windows_icon.py`，本条未触碰。

<a id="20261206-034500-studio-rebuild-restart-gates"></a>
### [20261206-034500-studio-rebuild-restart-gates] 重建前端并重启 Studio，门禁记录与画布修复生效

- **目的**：用户要求重建并重启 Studio，让刚合入的门禁记录、门禁实时输出界面和画布重叠修复在 7860 上可见。
- **操作**：在主工作树 `web/` 执行 `npm run build -- --configLoader runner`，再以隐藏窗口运行 `scripts/launch-studio.ps1`，脚本替换了 7860 上的旧进程（116076 → 101268，带 `--app`）。
- **注意**：主工作区里另一会话未提交的 `src/vibebaton/cli.py`（`ui` 命令在应用窗口模式下启动任务栏图标守护）和新文件 `src/vibebaton/windows_icon.py` 也随这次重启生效；启动前确认过二者能正常导入，本条未修改它们。
- **验证**：页面加载的新构建 `index-VSwZwNT7.js` 含门禁记录组件；新接口 `GET /api/runs/<id>/gate-logs/<键>` 对未记录的键返回本分支定义的 404 说明，确认服务端是新代码。已完成运行在界面上默认停在验收页，详情面板中的门禁记录此前已在临时 Studio 上用 da3430 验证过，本次未在 7860 上重复点开。

<a id="20261206-043000-test-speedup"></a>
### [20261206-043000-test-speedup] 测试提速：全量回归改用并行脚本，修负载下的偶发失败，规划器不再让任务验收跑全量

- **目的**：用户要求给出提速方案并直接执行。起因是 da3430 的门禁撞上 1800 秒上限：全量 Python 串行约 28 分钟，任务验收和里程碑门禁还各跑一遍。
- **测量**：带计时的串行全量 1724 条用时 1647 秒；最慢 50 条合计约 630 秒，单条 9 到 30 秒，多为真建 git 仓库、起引擎的集成测试，没有个别突出的热点。仓库里其实已有 `scripts/run_tests_parallel.py`（`a08825e`，每个模块一个进程，默认 14 路），实测约 230 秒，是串行的约 7 倍；开到 24 路仍约 228 秒，瓶颈在磁盘和 git 子进程，再加并发无益。但门禁、计划和 AGENTS.md 一直用串行命令，并行脚本没被用上。
- **偶发失败**：在并行负载下跑了 5 轮，见到两处失败。`test_limit_circuit_breaker` 的冷却测试在运行开始前设 3 秒冷却，机器繁忙时 git 准备工作超过 3 秒，冷却过期，断言的等待事件不出现；改为在引擎调用第 2 次之前那一刻设 1 秒冷却，结果不再依赖准备耗时。`test_guided_api` 的跨域 403 用例出现过一次 `ConnectionAbortedError`，怀疑是服务端拒绝时没读请求体、关闭连接被重置；写了 300 次请求的复现测试，修前修后都过，无法确认，所以撤掉了这处改动和测试，交给下一条的单独重跑兜底。
- **改动**：
  - `scripts/run_tests_parallel.py`：失败的模块在其余模块跑完后单独重跑一次，通过则记为 FLAKY、不算失败（`--no-retry` 可关）；结尾改成 unittest 的格式（`Ran N tests in Xs`，再 `OK (...)` 或 `FAILED (...)`），门禁回执和 Studio 的门禁记录能照常提取汇总行。新增 `tests/test_run_tests_parallel.py`（全过、失败、重跑通过、关闭重跑四种情况），先失败后通过。
  - `prompts/l1_planner.md` 新增第 12 条：任务的 `verify_cmd` 不得跑全量测试，全量只放在里程碑 `gate_commands`。
  - `AGENTS.md`：全量回归优先用并行脚本，自举运行的 RFC 写里程碑门禁时也用它。
- **验证**：并行脚本连跑 3 轮全量，均为 `Ran 1742 tests`、`OK (skipped=9)`，用时 229、238、253 秒，无失败、无重跑；1742 与 `unittest` 发现的用例总数一致。新测试和改过的冷却测试单独跑通过。
- **未做**：执行器快照的提示词和脚本要等下次 `promote-seed` 才更新；`brainstorm.py` 给任意仓库推荐的仍是串行 `discover`，没改；README 未更新（等你确认本轮有效后再改）。更进一步的提速要把最慢的集成测试改得更轻，单独再议。

<a id="20261206-045000-promote-seed"></a>
### [20261206-045000-promote-seed] 推送 main 并重新生成执行器快照

- **目的**：用户要求推送并 `promote-seed`，让之后的自举运行用上门禁超时配置、门禁实时日志、规划器第 12 条和并行测试脚本。
- **推送**：`7f7526d..2131110` 推到 origin/main。
- **快照**：`promote-seed` 从源码所在目录复制，而主工作区里有另一会话未提交的 `src/vibebaton/cli.py` 和新文件 `windows_icon.py`。为了让快照严格等于已提交的 main，先在临时工作树 `../VibeBaton-seed`（`2131110`，分离头）里用它自己的 `src` 执行 `promote-seed --dest D:\Projects\VibeBaton\.bootstrap-runner`，完成后删除该工作树。旧快照（`gates.py` 默认超时手改为 3600 秒的那份）保留在 `.bootstrap-runner.previous-8wa2a1rx\runner`。
- **验证**：新快照的 `src`、`prompts` 与 `2131110` 逐文件比对一致，不含 `windows_icon.py`；用快照路径导入的引擎来自 `.bootstrap-runner`，`run_gate_command` 带 `live_log` 参数；`presets` 命令正常输出。执行快照时没有运行中的守护进程。
- **注意**：新快照的门禁超时回到代码默认的 1800 秒，要放宽需在受保护的 `.baton/baton.toml` 的 `[policies]` 里设 `gate_timeout_sec`，尚未改动。

<a id="20261206-050000-gate-timeout-3600"></a>
### [20261206-050000-gate-timeout-3600] 本地配置把门禁超时设为 3600 秒

- **目的**：新快照的门禁超时回到默认 1800 秒，用户同意在受保护的 `.baton/baton.toml` 里放宽到 3600 秒，防止某期 RFC 仍用串行全量（约 28 分钟）时再撞上限。
- **改动**：`[policies]` 末尾加一行 `gate_timeout_sec = 3600`，其余不动；改前备份在会话临时目录。该文件是本地改动，按惯例不提交。
- **验证**：与备份比对只多这一行；用仓库代码和执行器快照分别加载配置，`policies.gate_timeout_sec` 都是 3600；配置热加载，Studio（7860）照常响应。

<a id="20261206-061500-cleanup-branches-runner-dev"></a>
### [20261206-061500-cleanup-branches-runner-dev] 清理已合入分支、旧执行器快照备份，并把 dev 对齐 main

- **目的**：用户要求先清理第二类遗留事项，再开始 Phase 12。
- **分支**：删除已合入 main 的本地分支 `feat/gate-timeout-config`（`61bb033`）和 `fix/studio-gate-visibility-and-canvas`（`f17aa33`），二者从未推送。
- **快照备份**：删除 `.bootstrap-runner.previous-8wa2a1rx`（门禁超时手改为 3600 秒的旧快照）和 `.bootstrap-runner.previous-oim4c_fi`，删除前核对过两者只含旧快照文件；当前 `.bootstrap-runner` 已在上一轮核对与 `2131110` 一致。
- **dev**：本地 dev 停在 P11 终审前的合并提交 `af58c91`，先打标签 `pre-p12-dev-20261206` 并推到远端留底，再把本地 dev 指向 main（`a7a39b9`）。远端 dev（`863823d`）是 main 的祖先，所以是快进推送，没有强推。
- **验证**：本地和远端 dev 都是 `a7a39b9`；远端标签存在；`git worktree list` 中不再有已删分支。

<a id="20261204-212200-rfc-p11-draft"></a>
### [20261204-212200-rfc-p11-draft] Phase 11 RFC 草稿：运行失败后的模型诊断与受控处置

- **目的**：用户提出在失败决策面板增加“让模型评估失败”、可追问的对话和授权后处置。讨论后改为两段式方案，并要求不等 Phase 10 完成、在独立分支并行实现。本条只记录草稿。
- **修改**：新增 `docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md`（四个里程碑、20 条验收）。未改代码，未改 `.baton/00_RFC.md`，现行 RFC 仍是 Phase 10。
- **决策**：
  - 用户已拍板两项：模型只提出有类型的处置动作、由引擎执行（不给“最高权限”）；失败后自动只读诊断默认开，处置逐次确认，另设默认关闭、打开时带警告确认的“诊断后直接执行”项目级选项。
  - 草稿另列 9 项仍待用户拍板的默认做法（直接执行的护栏、前置拦截列为 Non-Goal、门禁超时动作、叙述语言、锁外诊断、旧运行证据、稍后处理不写事件、白名单用事件叠加、追问不挂仓库），实现先按默认做法进行。
  - 草稿由 Claude Opus 5.5（high）子代理起草；本分支 `feat/p11-failure-diagnosis` 取自 `main` 的 `73dfaab`，工作树在 `D:/Projects/VibeBaton-p11`，`web/node_modules` 用目录联接指向主工作树。
- **验证**：抽查草稿引用的 15 处代码位置（`git_ops.py:733-746`、`gates.py:199/271`、`engine.py:883-888/998-1035/1374-1381/2062-2066`、`panel_isolation.py:129`、`db.py:932-968`、`GuidedWorkbench.tsx:1153-1167/1623-1635`、`MarkdownView.tsx:234`、`Modal.tsx:18`、`ScopeBadge.tsx:3`、`tests/test_web_server.py:645`，以及 Phase 10 标识未合入），全部与当前代码一致。草稿其余行号未逐条核对。两处草稿自标“未核实”：`test_live_stream…` 的失败原因、`/translations` 是否计入限额。
- **提交**：见本条所在提交（仅在分支 `feat/p11-failure-diagnosis`，未合并，未推送）。

<a id="20261204-215737-p11-m1-diagnosis-core"></a>
### [20261204-215737-p11-m1-diagnosis-core] Phase 11 M1：只读失败诊断内核、事实包、对话后端与诊断设置接口

- **目的**：按 `docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md` 的 M1 交付只读诊断内核，对应验收第 1–6 条和第 9 条的后端部分（第 9 条中“延长超时后 `_run_gates` 以该值调用”属于 M2，未做）。
- **修改**：
  - 新增 `src/vibebaton/diagnosis.py`：`failure_facts`、`failure_signals`、`pick_diagnosis_target`、`start_failure_diagnosis` / `finish_failure_diagnosis` / `run_failure_diagnosis`、`auto_diagnose_failed_run`、输出解析与校验、`validate_scope_extension` 与 `validate_gate_timeout`（纯函数，留给 M2 接入 `/retry`）、落盘、`list_diagnoses` / `diagnosis_overview`、`run_diagnosis_chat`。
  - `panel_isolation.py`：`prepare_isolated_worktree` 与 `run_isolated` 增加关键字参数 `start_point="HEAD"`，现有调用点不变。
  - `config.py`：`DiagnosisSettings(auto_on_failure=True, auto_apply=False)` 与可选 `[diagnosis]` 表，非布尔值和未知键抛 `ValueError`。
  - `engine.py`：只改 `execute_run`，结果为 `FAILED` 时在释放执行锁之后调用 `_after_run_failed`。该方法吞掉所有 `Exception` 并记日志，不改返回值和运行状态；M2 的自动处置接在这里。
  - 新增 `src/vibebaton/web_diagnosis.py`；`web_server.py` 只加 5 条路由和 5 个薄处理器：`GET/POST /api/runs/<id>/diagnosis`、`POST /api/runs/<id>/diagnosis/chat`、`GET/PUT /api/config/diagnosis`。
  - 新增 `tests/test_failure_diagnosis.py`、`tests/test_failure_diagnosis_web.py`。没有修改任何既有测试。
- **决策**：
  - `diagnosis_id` 与 `artifact_key` 相同（`diagnosis_<n>`），对话为 `diagnosis_<n>_chat_<k>`。
  - 诊断调用走 `cli_runner.invoke_provider`，命令用 `engine._panel_read_only_command` 改写。引擎路径把 `engine.run_provider_cli` 作为执行器传入，所以凡是替换了该钩子的测试，都不会碰到真实 CLI。
  - 检出起点依次取失败里程碑分支、失败任务所在里程碑分支、运行分支、`HEAD`。
  - 喂给模型的事实包去掉 `limit_state`：用量随每次计量调用变化，去掉后两次不同表达风格的提示词只差风格段。保存的 `facts` 仍保留 `limit_state`。
  - 对话用 `rfc_format.dispatch_read_only`，拿不到 `CLIResult`，所以 `role_completed` 只记实测时长，`exit_code` 记为 0 或 1，不记费用。
  - “进行中”由事件推导：有 started 而没有结果事件；超过 4 小时视为 `interrupted`。完成后崩溃也一定补写 `failure_diagnosis_failed`。
  - RFC 之外新增的字段：条目里的 `root_cause`、`reason`、`completed_at`、`failure_epoch`；概览里的 `selected_id`、`skipped`；错误码 `NO_READ_ONLY_TARGET`（409）、`PROVIDER_ERROR`（502）、`UNKNOWN_DIAGNOSIS`（404）。前端 M3 已按这些字段对齐。
  - 自动诊断被跳过时，`skipped` 事件带 `trigger` 字段，用来判断同一失败周期内只做一次。
- **验证**：
  - 新增 49 个用例（两个新测试文件和 `test_stdlib_only`）全部通过。
  - 去掉 `PYTHONIOENCODING` 后，`python scripts/run_tests_parallel.py` 的结果是：109 个模块、1604 项，skipped 10，0 个失败模块，166.3 秒。
  - 另用一个 `sitecustomize` 审计钩子跑了一遍全量，拦截并记录所有到达真实 CLI 的诊断调用。结果是 0 次真实 CLI 调用；既有测试里有 21 次自动诊断，都安静地写了 `failure_diagnosis_skipped`。审计那一轮 `test_web_server` 的 SSE 用例清理临时目录时报过一次 WinError 32，单独重跑通过，最终全量也通过。
  - 未用真实模型跑过；未跑前端测试（未改 `web/`）。
- **提交**：`dfa0026`、`74dd618`、`3b9ce4e`、`96da64c`、`681b37a`，仅在分支 `feat/p11-failure-diagnosis`，未合并，未推送。

<a id="20261204-223000-p11-m3-diagnosis-panel"></a>
### [20261204-223000-p11-m3-diagnosis-panel] Phase 11 M3：失败面板诊断摘要、诊断宽弹窗与对话（前端）

- **目的**：让失败运行的抽屉面板按诊断结果给出唯一主按钮，并提供只读的完整诊断和追问；没有引导会话的运行同样可用。
- **修改**：
  - 新增 `web/src/api/diagnosis.ts`（接口契约类型）；`client.ts` 新增 `getRunDiagnosis`、`startRunDiagnosis`、`sendDiagnosisChat`，`retryRun` 增加可选请求体（不传时仍发 `{}`）。
  - 新增纯函数 `failureDiagnosis.ts`，以及 `FailureDiagnosisSummary.tsx`、`FailureDiagnosisDialog.tsx`、`FailureDiagnosis.css`。
  - `FailedRunDecisionPanel` 的按钮区交给摘要组件；`GuidedWorkbench` 只在挂载点多传一行诊断数据，`primaryTarget` 仲裁未动。
  - `messages.ts` 中英两侧新增 `guided.m3.diagnosis`；`L0ModelSwitcher` 增加可选 `label`。
- **决策**：
  - 数据获取放在摘要组件自己的 hook 里，用最新事件 ID 触发重读，工作台改动最小。
  - 带说明、扩大白名单、延长超时三种重试先确认（列出新增路径、超时值、说明全文），每次确认生成一个幂等键；普通重试保持原行为，不加确认。
  - 与草稿规则表的偏离：每种状态都保留“稍后处理”（不写事件）；已有诊断时多一个“查看诊断”；超时重试做主按钮时保留普通重试为次要按钮。
  - 契约类型已按 M1 后端实际字段对齐（顶层 `skipped`、条目 `root_cause`、失败原因 `interrupted`、错误码 `NO_READ_ONLY_TARGET` 与 `PROVIDER_ERROR`）。
  - 由 Claude Opus 5.5（high）子代理实现，与 M1 在同一工作树并行。
- **验证**：
  - 子代理报告：Vitest 120 个文件、1618 条用例全部通过；`tsc --noEmit` 0 个错误；`vite build` 成功。主会话尚未独立复跑，留到最后核查。
  - 未验证：真浏览器下的键盘、375px、深浅主题走查（属于 M4），以及与真实后端的联调。
- **提交**：`21172b8`、`737be6f`、`291f2a8`、`ddc3cc8`、`10bfa92`、`ae525cd`（`ddc3cc8` 单独检出时有一条测试依赖 `10bfa92`，到 HEAD 通过）。未合并，未推送。

<a id="20261204-223320-p11-m2-failure-actions"></a>
### [20261204-223320-p11-m2-failure-actions] Phase 11 M2：受控处置动作（带说明 / 扩大白名单 / 延长门禁超时后重试）、重试说明注入与自动处置护栏

- **目的**：按 `docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md` 的 M2 交付，对应验收第 7、8、10、11 条，第 9 条中“确认后 `_run_gates` 以该值调用 `run_gate_suite`”，以及第 12 条的后端部分（`[diagnosis]` 缺省默认值，M1 已有，核对无误）。
- **修改**：
  - `db.py`：`retry_failed_run` 增加可选的 `note`、`note_source`、`diagnosis_id`、`scope_extension`、`gate_timeout_sec`、`idempotency_key`、`actor`、`source`、`setting`；幂等重放、校验、`failure_epoch` 过期检查、`task_scope_extended` / `gate_timeout_extended` 与扩展后的 `failure_retried` 都在同一个 `BEGIN IMMEDIATE` 事务里。返回值改为 `list` 子类 `RetriedTasks`（带 `applied`、`replayed`），既有调用和断言不受影响。
  - `diagnosis.py`：`plan_retry`（事务内校验，复用 M1 的 `validate_scope_extension` / `validate_gate_timeout`）、`find_retry_replay`、`effective_allowed_paths`、`effective_gate_timeout`、`task_overlay`（生效白名单与 `## Retry Note` 小节）、`auto_apply_plan`（护栏）。事实包的 `allowed_paths` 改为生效白名单，并新增 `gate_timeout_sec`，模型建议的干跑因此按生效值校验。
  - `web_diagnosis.py` / `web_server.py`：`/retry` 只在 `Content-Length` 非 0 时才读请求体；未知字段与校验失败返回 400（只有 `error`），过期诊断返回 409 `DIAGNOSIS_STALE`，已用过的幂等键返回 200 `{run_id, status, retried_tasks, applied, replayed: true}`，不再续跑、不再派生守护进程；带可选字段的成功响应多一个 `applied`。
  - `engine.py`：`_execute_task` 开头算一次 `task_overlay`，白名单校验、越界测试识别、提交过滤、任务提示词和任务评审提示词都用生效白名单；`_build_task_prompt` 增加可选参数 `overlay`；`_run_gates` 只在运行有 `gate_timeout_extended` 时才传 `timeout_sec`；`_after_run_failed` 在自动诊断之后接自动处置，`execute_run` 返回续跑后的状态。
  - 新增 `tests/test_failure_actions.py`（27 项）。未改任何既有测试。
- **决策**：
  - 空请求体与 `{}` 走原路径：`failure_retried` 的 actor、message、payload（只有 `task_ids`）和响应键与之前逐字节一致。只要带了任一可选字段（或 `source` 不是 `human`），payload 才扩展为 `task_ids, note, note_source, diagnosis_id, idempotency_key, source, applied`（自动处置另加 `setting`）。
  - 幂等重放在状态检查之前（重放时运行已不是 `FAILED`）；Web 层先查一次，事务内再查一次防并发。
  - `_run_gates` 无扩展时不传 `timeout_sec`：既有测试里的门禁替身不接受该参数，保持原调用形状更贴近“无扩展时行为不变”（协调方提醒后改）。
  - 任务评审提示词也用生效白名单（RFC 只列了四处）：否则评审会把新加入白名单的文件当越界。
  - `## Retry Note` 在“最近一次重试覆盖该任务”且“有说明或该任务有白名单扩展”时出现；没有说明而只有扩展时，小节里只有范围说明句（RFC 只写了有说明的情况，这里避免扩展后丢掉“不得削弱断言”）。
  - 自动处置：只在 `auto_apply` 为真时评估；不满足就写 `failure_auto_apply_skipped`，运行留在 `FAILED`。原因按判定顺序：`repeat_after_auto_apply`、`auto_apply_chain_limit`、`limit_reached`、`no_diagnosis`、`superseded`、`undetermined`、`no_action`、`requires_confirmation`、`category_mismatch`、`path_not_in_out_of_scope_tests`、`not_timed_out`，执行时另有 `retry_rejected`（带 `detail`）与 `already_applied`。`auto_apply_chain_limit` 是 RFC 之外的进程内保护：续跑里再失败（哪怕是别的任务）只诊断不处置，保证只再进入一次。
  - `execute_run` 在自动续跑后返回续跑的最终状态（如 `READY_FOR_FINAL_GATE`），CLI `run` 与 `daemon` 的退出码因此反映真实结果；续跑出错时返回库里的实际状态，绝不向调用者抛异常。
- **验证**：
  - 26e68a 式夹具（真门禁 `python -m unittest tests.test_api tests.test_policies`，钉死键集合的测试不在白名单内）走通第 7 条 (a)–(f) 与第 10 条；把白名单校验改回 `spec.allowed_paths` 的变异实验能让该用例失败。第 11 条 (a)(b)(e) 在同一夹具上由引擎实测，(c)(d) 与其余护栏用 `auto_apply_plan` 单测。
  - 去掉 `PYTHONIOENCODING` 后 `python scripts/run_tests_parallel.py`：111 个模块、1638 项、skipped 10、0 个失败模块，172.5 秒（含同期 M4 新增模块）。
  - 未验证：真实模型；前端与新响应字段的联调（前端未改）。
- **提交**：`accf329`、`2e55e0e`、`2edb816`，仅在分支 `feat/p11-failure-diagnosis`，未合并，未推送。

<a id="20261204-223458-p11-m4-settings-and-projection"></a>
### [20261204-223458-p11-m4-settings-and-projection] Phase 11 M4（非走查部分）：设置中心诊断开关与晨报、事件、导出投影

- **目的**：用户可以在设置中心管理项目级的“失败后自动诊断（只读）”和“诊断后直接执行建议的处置”两个开关；失败诊断与处置的事件进入晨报、实时事件和脱敏导出。
- **修改**：
  - 新增 `web/src/components/settings/DiagnosisDefaults.tsx`、`.css`、`.test.ts`，挂在 `SettingsCentre` 的项目默认区；`client.ts` 新增读写 `/api/config/diagnosis` 的方法；`projectCache` 新增 `diagnosisConfig`；`ui/Modal` 新增可选参数 `nested`。
  - `report.derive_briefing` 新增 `diagnoses`、`failure_actions`、`failure_actions_auto`、`diagnosis_activity` 四项计数，白名单与门禁超时扩展进入重点摘要；`BriefingRunBlock` 在计数大于 0 时显示。
  - `case_export` 新增 `diagnoses` 段（报告和对话经 `sanitize_text` 脱敏）和轨迹映射。
  - `liveEvents.ts` 为 9 类事件补中英文标签和摘要；`messages.ts` 新增对称的 `settings.diagnosis` 与晨报计数标签。
  - 新增 `tests/test_failure_projection.py`、`web/src/i18n/liveEventsFailure.test.ts`。
- **决策**：
  - 打开“直接执行”前必须经过警告确认框，点“仍要开启”之前不发 PUT；取消、Esc、点遮罩都保持关闭。
  - 确认框要叠在设置中心之上而不关闭它，所以给 `Modal` 加 `nested`，没有另写一套对话框；其它调用方默认行为不变。
  - 与草稿的偏离：晨报计数拆成 4 项而不是 2 项，为的是保住“各计数之和等于事件数”的既有约定；自动重试单独计数，用中性徽章。
  - 自动执行一律署名“引擎按项目设置执行”，不用批准类措辞。
  - 导出只在有诊断时才加新键，黄金夹具不变；关闭审校摘要时不导出模型写的文字（报告、对话、根因）。
  - 改了两个既有测试 `tests/test_briefing_api.py`、`tests/test_limit_circuit_breaker.py`：它们把计数键集合写死，只补了 4 个新键，`other` 相关断言未动。
  - 由 Claude Opus 5.5（high）子代理实现，与 M2 在同一工作树并行。
- **验证**：
  - 子代理报告：前端全量 123 个文件、1648 条用例通过，类型检查与生产构建通过；新增 Python 测试 7 条通过。当时 Python 全量有 2 个模块因 M2 未提交的改动失败，M2 提交后其全量为 111 个模块、1638 条、0 失败。主会话尚未独立复跑，留到最后核查。
  - 未验证：真机键盘与 375px 走查（验收第 18 条）。
- **提交**：`8d6e713`、`f8403ee`、`6b4774f`、`5e9a120`。未合并，未推送。

<a id="20261204-232631-p11-walkthrough-and-alignment"></a>
### [20261204-232631-p11-walkthrough-and-alignment] Phase 11 前后端契约对齐与真机走查（验收第 18 条为主，兼顾 7(c)、12–15）

- **目的**：按后端 M2 的实际形状校正前端契约，再用零费用替身在无头 Chrome 里走通场景 A–E，修复走查中发现的 Phase 11 缺陷。
- **修改**：
  - 契约对齐（`ee66c67`）：`web/src/api/diagnosis.ts` 补 `replayed`、事实包 `gate_timeout_sec` 及 `failure_facts` 的其余字段、`selected_id`、`run_id`、`timed_out_targets`、错误码 `UNKNOWN_DIAGNOSIS`/`RUN_BUSY`；`failureDiagnosis.ts` 的 `retryRequestFor` 在缺任务、缺路径、超时非正整数或说明为空时返回 `null`（确认按钮随之禁用），超时建议须为整数且大于事实包里当前生效的超时；`FailureDiagnosisSummary.tsx` 对无 code 的 400 加本地化前缀、`DIAGNOSIS_STALE` 时重新读取诊断，确认步骤显示“从 X 秒延长到 N 秒”；`messages.ts` 中英各补 3 项；`liveEvents.ts` 补 `retry_rejected`、`already_applied`；`tests/test_failure_diagnosis_web.py` 新增一条钉住 `GET .../diagnosis` 键集合的用例。
  - 缺陷修复（`9ab8690`）：`GuidedWorkbench.tsx` 失败面板的 `key` 由 `updated_at` 改为 `finished_at ?? updated_at`，补一条 Vitest。
- **决策**：
  - 走查发现：每条事件都会刷新 `runs.updated_at`，而失败面板以它为 `key`；Phase 11 之后失败运行还会持续写诊断与追问事件，于是每轮追问或重诊完成都会重挂面板，宽弹窗当场关闭、回复看不到、打开的确认步骤丢失。改用 `finished_at`：同一次失败不变，重试后再次失败时变化，“稍后处理”也不再被诊断事件重新打开。这一行不在 RFC 的触碰清单里（清单只列了 `:1623-1635`），属于最小必要偏离，`primaryTarget` 仲裁未动。
  - 后端 M2 的 `/retry`、诊断与对话接口与 RFC 一致，未改后端代码；`report.py`、`case_export.py`、`liveEvents.ts` 读取的 payload 键与 `retry_failed_run` 实际写入一致（自动处置另有 `setting`，`actor` 列为 `engine`）。
  - 未修、只记录：失败横幅把完整门禁输出放进 `failureDetail`，1280×860 下抽屉只剩约 110px 可见高度（既有行为）；从运行历史查看无会话运行时抽屉没有主按钮（`back_to_current` 仲裁，RFC 规定不新增目标）；`POST /api/runs/start` 即使没有 `launch_request_id` 也会把运行记入引导会话（既有行为），所以场景 B 改用 CLI 发起；晨报“重点事件”里自动扩大白名单的条目只有原始英文消息、没有“引擎按项目设置执行”署名（计数格有，补全需改晨报接口形状）。
  - 走查工具改造版在 `D:/Projects/VibeBaton-evidence/phase11/harness/`：替身 CLI 增加诊断与追问回复（含标题、列表、表格、代码块）和 26e68a 式计划与执行；agy 改为原生 `agy.exe` 启动器（真实 agy 是 .exe，其只读启动参数里的 JSON 会被 `cli_runner` 拒绝传给 .cmd）；agy 的 stream-JSON 模式不再写输出文件（与真实 CLI 一致）。
- **验证**：
  - 场景 A（引导会话、26e68a 式确定性失败）在 en/zh × 深/浅 4 种组合全部通过：抽屉唯一主按钮为“把 1 个文件加入白名单后重试”，宽弹窗事实表与 Markdown 报告（标题、列表、表格、代码块、行内代码均为元素），键盘追问 2 轮、方向键换模型重诊、Esc 关闭后焦点回到触发按钮，确认后写 `task_scope_extended`（actor human）与带 `diagnosis_id` 的 `failure_retried`，任务重跑门禁 exit 0，停在 READY_FOR_FINAL_GATE，计划文件哈希不变；375×812 下摘要、弹窗（占满 375px）、确认步骤均无横向溢出。
  - 场景 B（CLI 发起、无会话）：摘要、弹窗、3 轮对话可用，扩大白名单后重试可用并通过，无“停止并重新规划”。场景 C：重启演示后端并刷新后对话按原顺序恢复；普通重试再次失败后旧诊断只读、无输入框，追问接口回 409 `DIAGNOSIS_STALE`；扩大白名单重试后所有诊断 superseded。场景 D：点“仍要开启”前 0 次 PUT、`baton.toml` 哈希不变，Esc 与“取消”后仍为关，确认后写入，关闭无需确认，375px 无溢出。场景 E：`auto_apply` 打开后无人工操作即扩大白名单并重试到 READY_FOR_FINAL_GATE，事件 actor 为 engine、带 `setting`，提示词为引擎署名措辞、无批准措辞，晨报计数与时间线显示“引擎按项目设置执行”。断言与截图在 `D:/Projects/VibeBaton-evidence/phase11/A`、`BC`、`D`、`E`。
  - 后端加载的是本工作树源码：启动日志 `vibebaton loaded from D:\Projects\VibeBaton-p11\src\vibebaton`，`GET /api/config/diagnosis` 可用；15 个演示仓库的 5 条 provider 命令全部指向替身，替身日志 259 次调用，21 次诊断都在 `.baton/worktrees/` 检出里并带只读参数，22 次追问都在临时目录。
  - `python scripts/run_tests_parallel.py`：111 个模块、1639 项、skipped 10、0 个失败模块；`npm --prefix web test`：123 个文件、1666 项通过；`typecheck` 与 `build -- --configLoader runner` 通过。
  - 未验证：真实模型；场景 B/C 只做了 en/浅色一种组合加一次窄屏；场景 C 的“重试后旧诊断只读”界面态是在关闭自动诊断后的再次失败上观察的；场景 C 首轮脚本有两条断言误按“抽屉有主按钮”编写（无会话查看时本就没有），`BC-c-assertions.json` 里留着这两条 FAIL，所记数据显示行为正确，改正脚本后的后半段 `BC-c2` 全部通过。
- **提交**：`ee66c67`、`9ab8690` 与本条所在提交，仅在分支 `feat/p11-failure-diagnosis`，未合并，未推送。

<a id="20261204-233317-p11-final-check"></a>
### [20261204-233317-p11-final-check] Phase 11 最后核查：独立复跑四条全量命令并抽查关键代码与走查证据

- **目的**：用户要求由 Opus 5.5（high）并行完成 Phase 11，主会话只做最后核查。本条记录核查结果，不含代码改动。
- **修改**：无代码改动。删除了一个子代理误留在主工作树根目录的 0 字节未跟踪文件 `FailureDiagnosisSummary.tsx`（创建于 M3 施工期间）。
- **核查结果（已验证）**：
  - 在 `abe4458` 上独立复跑：`python scripts/run_tests_parallel.py` 为 111 个模块、1639 条、10 跳过、0 失败；`npm --prefix web test` 为 123 个文件、1666 条全部通过；`tsc --noEmit` 无输出；生产构建成功，构建后工作区干净。
  - 相对 `main` 共 46 个文件、+7576/−79。`tests/test_web_server.py`、`.baton/`、`AGENTS.md`、`README.md`、`web/package.json`、`web/package-lock.json`、`git_ops.py`、`schemas.py` 均无改动。主工作树的四个受保护路径保持原状，788x 端口已释放。
  - 抽读三段关键代码：`diagnosis._finish`（先做脏检查，违规时不解析、不落盘并删除传输输出）、`diagnosis.validate_scope_extension` 与 `auto_apply_plan`（护栏顺序与草稿一致）、`engine._after_run_failed` 与 `_auto_apply`（不向调用者抛异常，只续跑一次）。
  - 走查证据：10 份断言文件里 8 份全通过；`BC-c` 有 2 条失败，子代理说明是脚本断言写错，改正后的 `BC-c2` 全通过，这一点未独立复核。直接从替身调用日志核对：21 次诊断调用的工作目录全部在演示仓库的 `.baton/worktrees/` 下。`stub-calls-summary.txt` 里另有一行写着“0 of 21”，是早先统计脚本没处理反斜杠路径留下的错误行。
- **未验证**：
  - 没有用真实模型跑过诊断或追问，全部是替身命令行。
  - 其余约 7000 行新增代码没有逐行审读，依据是测试与走查。
  - 没有与 Phase 10 的分支做过合并演练。
- **遗留问题（未修）**：
  - 失败横幅会放入完整的门禁输出，在 1280×860 下把抽屉挤到只剩约 110px，诊断摘要和主按钮要往下滚才能看到。横幅是既有组件，完整输出来自 `5d6fe10`；这直接影响本期功能的可见性，建议在验收前处理。
  - 晨报“重点事件”里自动扩大白名单那一条没有“引擎按项目设置执行”署名（计数格里有）。
  - `POST /api/runs/start` 不带 `launch_request_id` 也会把运行记入引导会话（既有行为）。
  - `[diagnosis].auto_apply` 在每次失败时读取当前配置，不是发车时的快照；中途关掉开关会立即生效。草稿没有规定这一点。
  - 草稿状态仍是“草稿，未立项”，`.baton/00_RFC.md` 仍是 Phase 10；README 未更新，等用户验收后再改。
- **提交**：见本条所在提交。分支 `feat/p11-failure-diagnosis` 未合并、未推送。

<a id="20261205-000531-p11-failed-decision-in-view"></a>
### [20261205-000531-p11-failed-decision-in-view] 失败页面首屏可见性：横幅限高、抽屉先显示决策、确认步骤滚入可见区

- **目的**：最后核查时发现失败横幅放入完整门禁输出，在 1280×860 下把抽屉挤到约 110px，诊断摘要和主按钮看不到。用户要求修横幅。目标是不滚动就能看到诊断摘要、主按钮和确认按钮。
- **修改**：
  - `GuidedFailedBanner.css`：`.guided-failed-banner__detail` 加 `max-height: 8rem; overflow: auto;`（`03f7c54`）。
  - `ContextDrawer.tsx` 的 `FailedRunDecisionPanel`：顺序改为诊断摘要与按钮在前，其次两条提示，最后是原始失败输出（`6d7655b`）。
  - `FailureDiagnosisSummary.tsx`：打开确认步骤时对确认区调用 `scrollIntoView({ block: 'nearest' })`（`b922b52`）。
  - `FailureDiagnosis.css`：`.failure-diagnosis__confirm` 加 `scroll-margin-block: 1rem;`（`79f7233`）。
  - 测试：`GuidedFailedBanner.test.ts` 加一条样式断言；`FailureDiagnosisSummary.test.ts` 加一条顺序断言和一条样式断言。
- **决策**：
  - 横幅用限高滚动而不是折叠展开：抽屉里的失败详情本来就是限高 16rem 的同一做法，不需要新文案和状态。
  - 只限横幅不够：真机测量显示抽屉里那份同样的输出（256px）仍把主按钮压在可见区下方 234–274px，所以调整了抽屉内顺序。这偏离了 Phase 11 草稿写的“摘要渲染在失败详情下方”。
  - 确认步骤滚入后按钮仍超出 8px。溯源显示滚动发生那一刻确认区的行间距是 6px、之后变为 8px（4 道间距合计 8px），为什么先是 6px 没有查明。用 1rem 滚动留白盖过这段偏差，没有修根因。
  - 滚入可见区那一行没有单元测试：该组件的测试不挂真实 DOM，靠真机测量验证。
- **验证（已验证）**：
  - 前端全量 123 个文件、1669 条通过；`tsc --noEmit` 无输出；生产构建成功。未改 Python，未重跑 Python 全量。
  - 真机（替身 CLI、无头 Chrome、788x 端口、临时仓库；由 Opus 5.5 子代理执行，主会话看过截图）四轮测量，最终在 1280×860 中文深色与英文浅色下：横幅高 242px（详情 128px，可滚动，键盘可聚焦并滚动）；抽屉可见高度 454px（原约 110px）；主按钮 top 700 / 721，完整在抽屉可见区内；确认步骤打开后“确认并重试”bottom 819，可见区到 827；取消后焦点回到主按钮。375×812 下无横向溢出，主按钮需滚动 531px（原 864px），确认按钮在视口内。没有引导会话的运行排列正常。
  - 证据：`D:\Projects\VibeBaton-evidence\phase11\banner-fix\`（含 `round2`、`round3`、`round4`）。
- **未验证**：“带说明重试”的确认步骤只在失败详情很短、抽屉无需滚动的仓库上测过，没有真正用到滚动逻辑。
- **提交**：`03f7c54`、`6d7655b`、`b922b52`、`79f7233`。分支 `feat/p11-failure-diagnosis` 未合并、未推送。

<a id="20261205-001004-p11-accepted-and-pushed"></a>
### [20261205-001004-p11-accepted-and-pushed] 用户验收 Phase 11；同步中英文 README 与草稿状态；推送分支

- **目的**：用户于 2026-12-05 确认 Phase 11（运行失败后的模型诊断与受控处置）验收通过，并要求直接推送。
- **修改**：
  - `README.md`、`README.zh-CN.md`：在三阶段工作台一节的“施工”之后各加一条“失败诊断”，写明只读诊断、按诊断给出唯一主按钮、三种需确认的重试、两个项目级开关、新增接口，以及目前只用替身命令行测过。
  - `docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md`：状态行改为已按本稿实现并经用户验收，保留起草时的状态说明。
  - 未改代码，未改 `.baton/00_RFC.md` 与 `AGENTS.md`。
- **决策**：
  - 推送的是分支 `feat/p11-failure-diagnosis`，没有合入 `main` 或 `dev`。原因：主工作树上 Phase 10 自举运行 `run-20261204-181955-26e68a` 正在运行，且有另一个会话未提交的改动（含 `src/vibebaton/web_server.py`），在那里合并会打断它们。
  - 分支取自 `73dfaab`，此后 `main` 多了 4 个提交。试合并（`git merge-tree`，不改动任何东西）显示只有 `LOG.md` 与 `LOG-INDEX.md` 冲突，都是两边在末尾追加，代码可自动合并。是否合入、何时合入由用户决定。
  - 现行 RFC 仍是 Phase 10；Phase 11 没有写入 `.baton/00_RFC.md`。
- **验证**：`python -m unittest tests.test_desktop_app`（读取两份 README 的测试）通过；本轮只改文档，未重跑全量。推送结果见本条所在提交之后的远端分支。
- **提交**：见本条所在提交。

<a id="20261205-001614-p11-merge-main-prep"></a>
### [20261205-001614-p11-merge-main-prep] 把 main 合进 Phase 11 分支并复跑全量门禁，为之后合入 main 做准备

- **目的**：用户验收后同意先做合入准备。分支取自 `73dfaab`，此后 `main` 多了 4 个提交（到 `656f751`）。把它们合进分支后，`main` 之后可以直接快进到本分支。
- **修改**：
  - 在分支 `feat/p11-failure-diagnosis` 上合入 `main`（合并提交 `3f98f12`）。代码全部自动合并；只有 `LOG.md` 与 `LOG-INDEX.md` 冲突。
  - 两个 LOG 文件的解决方式：`main` 的内容原样在前，本分支追加的 9 条在后，没有改动任何旧条目的文字。因为位置后移，本分支 9 条在 `LOG-INDEX.md` 里的 `LOG.md` 行号提示已更新；`main` 上各条的行号不变。
  - 没有改主工作树，没有动 `main`、`dev` 两个分支本身。
- **决策**：
  - 用合并而不是变基：分支已经推送到远端，变基会改写已推送的提交。
  - 冲突用脚本解决并带断言：两边相对合并基点都只在文件末尾追加（断言通过），结果等于 `main` 的文件加上本分支的追加部分。
- **验证（已验证，均在合并后的代码上）**：
  - `python scripts/run_tests_parallel.py`：111 个模块、1639 条、10 跳过、0 失败。
  - `npm --prefix web test`：124 个文件、1676 条全部通过（比合并前多 1 个文件、7 条，来自 `main`）。
  - `tsc --noEmit` 无输出；生产构建成功。
- **未验证**：合并后没有重做真机走查。`main` 新增的 `54c3ac8` 改了 `BottomDock.tsx`、`App.tsx`、`runStore.ts`、`MarkdownView.tsx`，与失败面板同屏，只由单元测试覆盖。
- **提交**：合并提交见上；本条见其后的提交。未推送本次合并。

<a id="20261206-060000-p12-merge-main"></a>
### [20261206-060000-p12-merge-main] 失败诊断分支合入最新 main（P10、P11、门禁、测试提速之后）

- **目的**：用户要求开始 Phase 12。本分支（失败诊断与受控处置，原定 Phase 11）停在 `3aaec30`，main 之后合入了 Phase 10 审批策略、Phase 11 计划体检、门禁超时配置与门禁可见性、测试提速。分支已推送到远端且含合并提交，这次继续用合并而不是变基，避免改写已推送的历史。
- **冲突**：14 个文件。
  - `engine.py`：导入合并；`_run_gates` 采用 main 的 `gate_started` 与实时日志写法，超时取项目 `gate_timeout_sec`，若失败重试延长过本运行的门禁时限则取二者较大值（新增 `diagnosis.extended_gate_timeout`）；任务执行保留 main 的审批快照与候选提交封存，同时沿用本分支的重试覆盖层（扩大后的白名单与重试说明），P10 新增的范围挂账判断也改用覆盖后的白名单。
  - `diagnosis.effective_gate_timeout`：除延长事件外，也读 `gate_started` 记录的实际时限，诊断看到的“当前门禁时限”与引擎一致，而不是写死的 1800。
  - `db.py`、`case_export.py`、`report.py`、`client.ts`、`messages.ts`、`projectCache.ts` 与晨报计数相关测试：两边内容都保留。
  - `BriefingRunBlock.test.ts` 两边各自新建：main 的保留原名，本分支的改名为 `BriefingRunBlock.failureCounts.test.ts`。晨报计数采用 main 的列表写法，失败诊断三项计数大于 0 时追加显示。
- **合并后才暴露的问题**：`GuidedWorkbench.tsx` 中 `refreshShownRun` 在 P10 改为带运行 ID 的签名，诊断绑定的回调改为传入当前运行；`projectCache.test.ts` 新增的审批策略用例桩掉了全局 fetch，项目页会读取诊断设置，补了 `getDiagnosisConfig` 的替身；`test_failure_actions` 的假门禁补 `on_command_start` 参数；`test_failure_diagnosis_web` 的角色配置键集合补上 P10 新增的 `policies`；失败计数测试允许中性计数显示为纯数字（main 的计数列表不再给中性计数加徽标）。
- **验证**：前端 1805 条通过、类型检查通过、构建通过；Python 用并行脚本全量 1819 条通过（跳过 10 条），274 秒，无重跑。

<a id="20261206-064500-p12-p10-handoff"></a>
### [20261206-064500-p12-p10-handoff] Phase 12 拍板 9 项全部按默认，补齐与 Phase 10 的三处衔接，期号改为 12

- **目的**：用户确认草稿「仍待用户拍板」的 9 项全部按默认做法（实现时已按默认编写，本条不改行为）。Phase 10 先合入，草稿「与 Phase 10 的依赖」第 2、3 条要求后合入的一方补三处衔接，本分支写于 P10 之前，尚未做。
- **改动**：
  - **自动扩大白名单服从审批策略**：`diagnosis.auto_apply_plan` 新增 `policy` 参数，引擎传入运行的生效审批策略；门禁集含 `task_scope_amendment`（如 `step_by_step`）时，`retry_with_scope` 不自动执行，记 `failure_auto_apply_skipped`（`reason = "approval_policy_requires_confirmation"`）。普通重试和延长超时不受影响，与草稿一致。
  - **策略版本**：`retry_failed_run` 在带诊断信息的重试里，给 `task_scope_extended`、`gate_timeout_extended`、`failure_retried` 附上运行当时的 `policy_version`。运行没有策略快照时不写；无参数的普通重试载荷保持 `{"task_ids": [...]}` 不变，既有用例要求它与旧版逐字一致。
  - **幂等键同一规则**：新增 `approval_policy.validate_idempotency_key`（1 到 128 个字母、数字或 `._:-`，即本分支原有的重试规则），`/resolve` 与策略更新的请求校验、`db` 的幂等读取、`resolve_decision` 入口和诊断重试都改用它。P10 原规则只要求非空字符串，收紧前核对过前端生成的键（`前缀-UUID`）和全部测试用例里的键都符合新规则。
  - **期号**：`docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md` 改名为 `docs/RFC_STUDIO_WORKBENCH_P12.md`，正文期号统一为 12，写明分支名与 `p11-` 日志 ID 不改、本期未经自举所以不写入 `.baton/00_RFC.md`，「仍待用户拍板」改为「已拍板决策（2026-12-06）」并记下三处衔接与门禁时限合并的结果；`AGENTS.md` 链接该文档；两个测试注释里的旧文档路径同步更新。
- **验证**：新增 `tests/test_p12_policy_handoff.py`（7 条：策略含/不含范围审批、超时动作不受影响、策略版本写入与不写入、幂等键规则及两条路径都执行它），先因缺少实现失败后通过；`test_failure_actions` 新增引擎级用例，确认去掉引擎传入的策略时该用例失败。前端 1805 条、类型检查、构建通过；Python 并行全量 1827 条通过（跳过 10 条），261 秒，无重跑。
- **未做**：README 未加「审批策略要求时不自动扩大白名单」的说明，等你确认本轮后再改。分支未推送，未合入 main。

<a id="20261206-070000-p12-merge-into-main"></a>
### [20261206-070000-p12-merge-into-main] Phase 12（失败诊断与受控处置）合入 main

- **目的**：用户同意把 Phase 12 分支 `feat/p11-failure-diagnosis` 合入 main。
- **过程**：main 在分支上次合并后多了一条 LOG 提交（`2bc66a4`），先在分支工作树把 main 合进分支（`c98f811`），只有 `LOG.md`、`LOG-INDEX.md` 冲突，按惯例取 main 全文、追加分支独有条目并重算索引行号，核对后无重复锚点、全部索引行指向正确。主工作树里未跟踪的旧草稿 `docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md`（只比分支版少一行状态说明，内容已在 `docs/RFC_STUDIO_WORKBENCH_P12.md`）备份到会话临时目录后删除。分支改动与主工作区的未提交文件没有重叠，main 直接快进到 `c98f811`。
- **验证**：`c98f811` 与已全量测过的 `2aa378f` 只差 LOG 两个文件（前端 1805 条、类型检查、构建、Python 并行全量 1827 条都在 `2aa378f` 上通过）；合入后在主工作树用并行脚本抽跑失败诊断、门禁和本期衔接相关的 7 个模块共 99 条，全部通过。主工作区的 5 处未提交文件合入前后校验值一致。
- **未做**：未推送；7860 的 Studio 仍是旧进程，执行器快照仍是 `2131110`，失败诊断界面与引擎侧的自动诊断都要重建重启、重新 `promote-seed` 后才生效；README 待补审批策略约束的一句说明。

<a id="20261206-073000-p12-push-restart-seed"></a>
### [20261206-073000-p12-push-restart-seed] 推送 Phase 12，重启 Studio 并重新生成执行器快照

- **目的**：用户要求推送并让 Phase 12 生效。
- **推送**：main `a7a39b9..f804e98`；分支 `feat/p11-failure-diagnosis` 同步推到 `c98f811`。
- **Studio**：主工作树重建前端（`index-Bi1kqU_G.js`），以隐藏窗口运行 `scripts/launch-studio.ps1` 替换 7860 上的进程（101268 → 106792）。`GET /api/config/diagnosis` 返回 `auto_on_failure: true`、`auto_apply: false`，`GET /api/runs/<id>/diagnosis` 对 da3430 正常返回事实包，页面加载新构建。主工作区里其他会话未提交的 `cli.py` 等改动照旧随进程生效，本条未触碰。
- **快照**：执行时没有守护进程在跑。在 `f804e98` 的临时分离工作树里用其自身 `src` 执行 `promote-seed`，完成后删除临时工作树；新快照的 `src`、`prompts` 与 `f804e98` 逐文件一致，含 `diagnosis.py`，不含未提交的 `windows_icon.py`，`auto_apply_plan` 带 `policy` 参数。上一份快照保留在 `.bootstrap-runner.previous-yosjl86g`。

<a id="20261206-074500-readme-policy-and-parallel-tests"></a>
### [20261206-074500-readme-policy-and-parallel-tests] README 补审批策略约束与并行测试命令

- **目的**：用户确认 Phase 12 与测试提速两轮有效，按约定更新 README。
- **改动**：`README.md`、`README.zh-CN.md` 同步改两处。失败诊断一节补一句：运行的审批策略要求人工批准任务范围修订时（`task_scope_amendment`），扩大 `allowed_paths` 一律不自动执行，带诊断信息的重试记下当时的策略版本。参与贡献一节的测试命令改为 `python scripts/run_tests_parallel.py`，并说明并行方式、约 4 分钟与串行约 28 分钟的对比、失败模块单独重跑记 FLAKY、结尾沿用 unittest 格式，串行命令保留为备选。
- **验证**：会读取 README 的 23 个测试模块用并行脚本跑过，498 条通过（跳过 2 条）。

<a id="20261206-080000-cleanup-merged-worktrees"></a>
### [20261206-080000-cleanup-merged-worktrees] 清理已合入的两个工作树与分支、旧快照备份，dev 快进

- **目的**：用户要求清理 Phase 12 收尾后的第一类遗留。
- **工作树与分支**：`VibeBaton-p11`（`feat/p11-failure-diagnosis`，`c98f811`）和 `VibeBaton-unslop`（`unslop`，`5e2f7db`，12-02 已合入 main）都已在 main 里，且无未提交改动。两个工作树的 `web/node_modules` 是指向主工作树的目录联接，先用 `rmdir` 拆掉联接，确认主工作树依赖目录完好后再 `git worktree remove`，删除两个本地分支，并删除远端分支 `feat/p11-failure-diagnosis`。
- **快照备份**：删除 `.bootstrap-runner.previous-yosjl86g`，当前快照为 `f804e98`。
- **dev**：从 `a7a39b9` 快进到 `914426a` 并推送，与 main 一致。
- **验证**：`git worktree list` 只剩主工作树；本地与远端 dev 都是 `914426a`；远端只剩 `main`、`dev`。

<a id="20261206-090000-rfc-p13-assistant-ia"></a>
### [20261206-090000-rfc-p13-assistant-ia] 立项 Phase 13：Studio 助手只读问答（期次 I-a）

- **目的**：用户选定下一期为 Studio 全局助手的期次 I-a，审阅并拍板草稿后授权立项并发车。
- **依据**：[docs/DESIGN_STUDIO_ASSISTANT.md](docs/DESIGN_STUDIO_ASSISTANT.md) 第 7 节；起草时用的是工作区里另一会话尚未提交的封板版（比已提交版多 4 处收口，与 I-a 范围无冲突），本条不提交那份修改。代码事实按 `addafe1` 重新核对，纠正了方案书的两处说法（`MarkdownView` 不支持嵌套列表、代码块无复制按钮；视觉契约测试没有 `375×812` 规则）。
- **拍板过程**：5 项待拍板中 4 项按默认（用量账本放 `~/.vibebaton/assistant_usage.jsonl`、快捷键 `Ctrl+/`、一期四个里程碑、写请求只用文字说明只读）。上限一项经两轮讨论改定：助手兼顾项目问题与日常聊天，以一次解决、少打断为准，不以省钱为目标；参照 Cursor（25 次上限加「继续」被长期抱怨）、Claude Code（分页读取、自动压缩）、Anthropic 上下文编辑（先清旧工具结果留占位）与 OpenAI 服务端压缩，定为只设防失控的高上限（每次提问 50 次工具调用）、全部分页并标注截断、上下文两步自动整理、不限会话条数、空闲 24 小时回收，数值均在设置「高级」中可改。
- **复核**：按 P11 的教训逐句核对规则之间与代码语义是否一致，修了「默认档不自动探测」、账本按模型调用计数、本机路径可注入、工具档替身只查视图运行、`git status` 加 `--no-optional-locks`、压缩验收的替身做法等歧义。`rfc_checker` 评分 100、可通宵运行。
- **文件**：`.baton/00_RFC.md` 写入 Phase 13；Phase 11 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P11.md`（相对链接已按新位置修正）；删除未入库的草稿；`AGENTS.md` 更新现行 RFC 与历史列表。回退标签 `pre-rfc-p13-20261206` 指向立项前的 `addafe1`。

<a id="20261206-093500-p13-bootstrap-start"></a>
### [20261206-093500-p13-bootstrap-start] 推送 Phase 13 立项并启动自举施工

- **推送**：`main` 到 `332809d`（立项提交），回退标签 `pre-rfc-p13-20261206` 已推到远端；`dev` 快进到 `332809d`，里程碑分支从含新 RFC 的基线开始。
- **发车**：用执行器快照（`.bootstrap-runner`，对应 `f804e98`）以隐藏窗口执行 `run --mode overnight --detach`，运行 `run-20261206-063223-c452f2`，守护进程 pid 27280。审批策略取项目默认 `smart_guard`（`milestone_amendment`、`final_merge`），门禁超时取本地配置 3600 秒；这是第一次用含规划器第 12 条、门禁实时日志与失败自动诊断的快照施工。
- **验证**：运行已创建，状态 `PLANNING`，RFC 快照为 Phase 13，策略快照事件与规划器 `role_invoked`（`claude_sub/fable@high`）已落库，守护进程在跑。施工结果未验证。

<a id="20261206-113000-cli-hard-timeout-3600"></a>
### [20261206-113000-cli-hard-timeout-3600] 全部 CLI 模型调用硬超时调到 3600 秒

- **目的**：运行 c452f2 的 M1 里，deepseek（`dsh_opencode`）两次撞上 1200 秒的单次调用硬超时（M1-T2、M1-T4），都靠升级给 codex 才完成；它成功的调用本身就要 530–850 秒。用户要求全部 CLI 统一调到 3600 秒。
- **澄清**：用户以为已调到 7200 秒。7200 是 Phase 12 诊断里「延长门禁超时」的上限常量（`diagnosis.py` 的 `MAX_GATE_TIMEOUT_SEC`），门禁超时本身是 3600；模型调用硬超时是另一项配置，此前从未改过。
- **文件**：本地 `.baton/baton.toml`（受保护路径，用户本轮授权）：`claude_sub`、`agy_sub`、`gemini_sub` 从 2400、`dsh_opencode` 从 1200 改为 3600，`codex_sub` 原本就是 3600。`stall_timeout_sec`（无输出判卡死）未动，`dsh_opencode` 仍为 240。`[daemon] default_hard_timeout_sec = 1800` 只给未写硬超时的提供方兜底，五个 CLI 都显式写了，未改。本地配置不提交。
- **生效**：引擎在派发下一个任务前热加载配置，不用重启；当时正在跑的 M1-T3 第 5 次尝试仍按旧值。
- **验证**：用执行器快照的 `load_config` 解析，五个 CLI 的 `hard_timeout_sec` 都是 3600，门禁超时 3600。是否被运行实际采用，要等下一个任务派发后看 `role_completed` 时长，未验证。

<a id="20261206-114500-cli-stall-timeout-900"></a>
### [20261206-114500-cli-stall-timeout-900] 全部 CLI 卡死判定统一为 900 秒

- **目的**：用户要求所有 CLI 的 `stall_timeout_sec`（多久没有输出就判为卡死）都改为 900 秒。
- **文件**：本地 `.baton/baton.toml`（受保护路径，用户本轮授权）：只有 `dsh_opencode` 从 240 改为 900，其余四个 CLI 原本就是 900。`[daemon] default_stall_timeout_sec = 300` 只给未写该项的提供方兜底，五个 CLI 都显式写了，未改。本地配置不提交。
- **生效**：与上一条相同，派发下一个任务前热加载。
- **验证**：用执行器快照的 `load_config` 解析，五个 CLI 都是卡死判定 900 秒、硬超时 3600 秒。运行是否实际采用未验证。

<a id="20261206-123000-codex-fast-speed-tier"></a>
### [20261206-123000-codex-fast-speed-tier] 模型规格加速度档：Codex 快速档（`@effort+fast`）与 Studio 开关

- **目的**：用户要求为支持 highspeed 的模型（如 GPT-6.2 Sol）增加速度选项。拍板：写进模型规格、模型选择器旁加开关、现在单开分支 `feat/codex-fast-tier` 做（Phase 13 自举运行 c452f2 用冻结快照，不受影响）。
- **事实核对**：Codex 本地模型目录 `models_cache.json` 中所有列出的模型都带 `additional_speed_tiers: ["fast"]`（`service_tiers` 为 `priority`，说明是 2 倍速度、用量更高）；claude、agy、gemini、dsh 的 CLI 帮助里没有对应开关。用引擎实际调用的新版 codex（0.174）实测：`-c service_tier="fast"` 与 `"priority"` 都被接受，会话记录里都落为 `priority`；`default` 落为 `default`。PATH 上的旧版 codex（0.150）不认这些新模型，引擎本来就优先用 Codex Desktop 自带的新版。
- **规格语法**：`model@effort+speed`，速度只能跟在思考强度后面（强度的字符集不含 `+`），模型名里自带 `+` 不会被误读。新模块 `model_speed.py`（`split_speed`/`with_speed`）。
- **后端**：`cli_runner.format_command_template` 新增 `{speed}` 占位符，没选速度时与 `{effort}` 一样连同前面的 `-c` 一起省掉；规格带速度但命令模板没有 `{speed}` 时直接报错（不静默丢掉），速度值同样做字符白名单。`model_catalog`：新增 `probe_cli_speed_tiers`（读 Codex 缓存）、目录缓存新键 `cli_speeds`（列为必需键，旧缓存会立即重新同步一次）、条目新字段 `provider_speeds`；`normalize_spec` 校验速度：工具报过速度档时不在列表里的去掉（原因 `speed_removed`），没报过时原样保留，修正强度时保留合法速度。分配与升级（`allocation`）换强度时保留速度；`config.build_model_catalog`、`pricing`、`panel` 自定义成员、`rfc_format` 解析时先剥掉速度（RFC 格式化的只读命令不发速度）。内置 codex 模板（`presets/cli_registry.json`、`baton.example.toml`）加 `-c service_tier="{speed}"`。
- **前端**：`parseRoleSpec` 返回 `speed`，`formatRoleSpec`/`assignRoleModelSpec` 可带速度；设置页「项目配置」角色行与发车栏「本次阵容」在思考强度旁加「快速」开关，只在目录说该工具对该模型提供快速档时出现，默认关；换强度保留、换到不支持的模型时去掉；阵容摘要显示「· 快速」。
- **放弃的方案**：角色上单独加 `speed` 字段（备用模型、单次覆盖、会诊成员都要各加一个字段）；未上报速度档的工具也保留速度（会在运行时才因模板缺占位符失败）。
- **未做**：会诊成员（panelist）选择器没加开关；仓库里被跟踪的 `.baton/baton.toml` 与本机配置的 codex 命令没加 `{speed}`（本机文件有未提交改动且是受保护路径，合入后经同意再改）；计费估算不区分快速档的加价。
- **验证**：新增 `tests/test_model_speed.py`（10 项）与前端 `modelSpeed.test.ts`（3 项）、`ProjectDefaultsModal.test.ts` 开关用例；相关 Python 模块 123 项通过，前端 130 个文件 1809 项通过，类型检查与构建通过（样式契约要求间距取网格值，已改为 0.25rem）。隔离 Studio（端口 7891、独立状态目录）实测：强制同步后目录里 8 个 Codex 模型带 `fast`、Claude/agy 为空；设置页只有两个 Codex 角色出现开关，开启并保存后演示仓库写入 `gpt-6.2-sol@max+fast`；`vibebaton doctor --role critical_executor` 真实调用成功，Codex 会话记录 `service_tier` 为 `priority`。发车栏开关只有单元测试，未在浏览器里走查。

<a id="20261206-131500-merge-fast-tier-local-config"></a>
### [20261206-131500-merge-fast-tier-local-config] 速度档合入 main，本机 codex 命令加速度占位符

- **合入**：`feat/codex-fast-tier` 快进合入 `main`（`8629665`）。合入前确认分支改动的文件与主工作区里另一会话未提交的文件没有重叠，那些文件原样保留。
- **本机配置**：`.baton/baton.toml`（受保护路径，用户本轮授权）的 `codex_sub` 命令在思考强度后加 `"-c", "service_tier=\"{speed}\""`。所有角色仍未开快速档。
- **对运行中 c452f2 的影响**：自举运行会热加载这份配置，但它内存里是旧快照代码，不认识 `{speed}`，会把 `service_tier="{speed}"` 原样传给 Codex。改之前实测：Codex 只提示该档位不受支持、请求中省略，调用照常以默认速度成功；这类提示条目引擎原本每次调用都会遇到（`computer_use` 配置项被忽略的提示），也不匹配限流正则。所以改配置不影响当前运行。
- **验证**：用新代码解析本机配置，`gpt-6.2-sol@max` 渲染出的命令不带速度参数，`@max+fast` 带 `-c service_tier="fast"`。Studio（7860）仍是旧构建，重建重启前看不到开关；执行器快照未更新。未推送。

<a id="20261206-134500-c452f2-resume-fast-tier"></a>
### [20261206-134500-c452f2-resume-fast-tier] 自举运行 c452f2 换新快照并开 Codex 快速档续跑

- **目的**：用户要求正在跑的 Phase 13 用上快速档。旧守护进程内存里是旧快照代码，不认 `+fast`（会把 `max+fast` 当作非法强度报错），只能换快照续跑。
- **停止**：约 +137 分钟时，M1 已通过并合入 dev，M2-T1 刚交给 codex 约 3 分钟。`taskkill /T /F` 结束守护进程 27280 及其 codex 进程树，丢掉 M2-T1 这次尝试；Studio 读路径回收执行锁，记 `executor_recovered`，运行转 PAUSED，M2-T1 回到待执行。
- **快照**：在 `76ed13c` 的临时分离工作树里用其自身 `src` 执行 `promote-seed`，完成后删除临时工作树；新快照含 `model_speed.py`。与主工作区相比只差另一会话未提交的 `cli.py` 和 `windows_icon.py`。上一份快照保留在 `.bootstrap-runner.previous-lhgfdcgv`。
- **配置**：本机 `.baton/baton.toml`（受保护路径，用户本轮授权）的 `micro_orchestrator` 改为 `gpt-6.2-astra@xhigh+fast`，`critical_executor` 改为 `gpt-6.2-sol@max+fast`。计划里没有任何任务指定模型，所以这两个角色的任务（含 bulk_worker 失败后升级到 critical_executor）都会用快速档。
- **续跑**：用快照 `PYTHONPATH` 执行 `store.resume_run` 并拉起新守护进程（pid 93536）。
- **验证**：事件依次为 `run_resumed`、`daemon_spawned`，M2-T1 重新分配给 `codex_sub:gpt-6.2-sol@max+fast`；实际 codex 进程命令行带 `-c service_tier="fast"`，该任务工作树对应的 Codex 会话记录 `service_tier` 为 `priority`。
- **发现的缺口**：计划里为任务指定了模型（`assigned_model`）时，分配逻辑按计划的规格执行，不会继承角色上的速度档。本次运行不受影响（计划没有指定任何模型）；留作后续。

<a id="20261206-140000-planner-spec-inherits-role-speed"></a>
### [20261206-140000-planner-spec-inherits-role-speed] 计划指定模型时继承角色的速度档

- **目的**：上一条记录发现的缺口——计划给任务指定模型（`assigned_model`，钉住或未钉住）时，分配逻辑按计划的规格执行，不带角色上设置的速度档。用户要求修复。
- **改动**：`allocation.py` 新增 `_with_role_speed`：计划给出的规格没有速度时，若任务所属角色（含其备用目标）对同一提供方、同一模型设了速度，就带上该速度；角色没有对该模型开速度、或计划自己写了速度时原样保留。用在钉住、保留计划指定、单提供方偏好三处。
- **放弃的方案**：按全配置里任一目标继承速度（同一模型在不同角色有开有关时会互相影响，例如本机 bulk_worker 的 codex 备用目标没开快速档，critical_executor 开了）；把速度做成提供方级开关（与已拍板的「按模型的开关」不一致）。
- **验证**：先写复现测试（`tests/test_model_speed.py` 新增 4 种情形），修复前两种失败，修复后速度档与分配测试 44 项通过；全量 Python 1838 项通过（并行脚本，无偶发项）。本次运行 c452f2 的计划没有指定模型，不受影响，快照未更新。

<a id="20261206-150500-c452f2-m3t2-scope-widen"></a>
### [20261206-150500-c452f2-m3t2-scope-widen] c452f2 的 M3-T2 范围修订：补只读用量接口，扩大白名单后批准重跑

- **起因**：约 +360 分钟，M3-T2（设置 → 助手分区）提出 `task_scope_amendment`：RFC M3 第 1 条要求页尾显示用量统计（读助手账本），但后端没有公开累计用量的路由，任务白名单只有三个前端设置文件。用户不在，按自主授权以推荐方案处理。
- **判断**：直接批准会接受只缺这一块的候选并延后，但后续 M3-T5、M4 的白名单都不含后端，用量统计最终没人补，终审会缺一条验收。所以选「扩大白名单后带说明重跑」。
- **过程**：先用 Studio 接口驳回该决策（驳回后运行转 PAUSED，任务仍是 WAITING_HUMAN；驳回本身不会让任务失败，所以走不了 `/retry`）。改用 Phase 12 的叠加机制：用快照代码 `diagnosis.validate_scope_extension` 校验后，写入一条 `task_scope_extended` 事件（与 `/retry` 写的同类），给 M3-T2 加 `web_assistant.py`、`web_server.py`、`assistant.py`、助手前端 `api.ts`/`types.ts`/`api.test.ts` 和 `tests/test_assistant_chat_integration.py`；`resume_run` 后引擎为该任务开出新的 general 决策，再用 `resolve_decision` 批准并附说明（新增只读 `GET /api/assistant/usage` 汇总账本、不返回正文、不改对话/探测/配置行为），经 `launch_after_resolution` 用快照拉起守护进程（pid 94372）。计划文件未改。
- **验证**：`effective_allowed_paths` 返回原 3 项加新 7 项；运行恢复 `RUNNING`，M3-T2 第 3 次尝试已派发。`daemon_spawned` 事件因 `launch_after_resolution` 自己也写一次而重复，仅为记录重复。任务能否通过未验证。
- **备注**：gemini CLI 未登录（`~/.gemini/settings.json` 无认证方式），M2 两次跨模型升级到 `gemini_sub:gemini-2.5-pro` 都在 4 秒内失败后再升到 codex；需用户本人登录或从备用目标中移除，未代为处理。

<a id="20261206-152500-dsh-no-probe-files"></a>
### [20261206-152500-dsh-no-probe-files] dsh 工作者提示词：禁止在工作树里建探测文件

- **起因**：c452f2 里 deepseek（`dsh_opencode`）三次在工作树建权限探测文件（M1-T3 `scratch_acl_probe.txt`、M2-T2 `.dsh_probe.txt`、M3-T3 `web/src/components/assistant/.acl-probe`），每次触发白名单违规，引擎还原该文件并消耗一次自愈；M3-T3 这次是跑满 2717 秒后才判违规。
- **改动**：`prompts/l3_dsh_worker.md` 增加第 5 条：不要在工作树建探测、草稿或权限测试文件，工作树本就可写，白名单外的文件即使事后删掉也会让本次尝试失败，临时文件放系统临时目录。引擎按「仓库根 → 包根」顺序读提示词，每次调用现读，所以对在途运行 c452f2 立即生效，无需重启。
- **放弃的方案**：让引擎忽略未跟踪的探测文件（改产品的白名单判定，范围更大，留待以后）。
- **验证**：未验证效果，要看 c452f2 后续 dsh 任务是否还出现此类违规。

<a id="20261206-145000-p13-m3-offline-readiness"></a>
### [20261206-145000-p13-m3-offline-readiness] Phase 13 M3 离线指南就绪清单

- 2026-12-06 14:50 PST。按 M3 复审修复 RFC M3-4 与验收第 13 条的阻塞项。分支为 `baton/c452f2/ms-m3`，起始工作树干净，基准提交为 `9da40be`。
- `web_assistant.py` 复用一次就绪快照生成 `GET /api/assistant/models` 的 `readiness` 和 CLI 下拉选项。清单涵盖所有工作区提供方，字段为提供方 ID、类型、提供方就绪和凭据就绪。自定义端点模型列表返回 400 或 502 时仍携带清单。
- `AssistantRoot.tsx` 直接把接口返回的状态传给 `OfflineGuide`。助手面板与设置页复用模型列表错误响应的解析，CLI 下拉沿用只读启动器和就绪筛选。
- 修复前，后端回归因缺少 `readiness` 失败，前端 200、400、502 三个用例均无法找到未就绪提供方。修复后，新增用例覆盖未安装、需登录、端点配置异常和缺少 API Key，也核对了接口字段、CLI 选择与单次扫描。
- 四项 M3 门禁通过。前端测试 138 个文件、1909 条，通过类型检查和生产构建。Python 门禁 34 条通过，使用当前工作树的 `src`。Windows 下使用 `npm.cmd` 运行三条 npm 门禁。
- 浏览器走查使用临时工作区和提供方替身。首次启动的 GPU 进程退出，复用实例时有一例仅完成健康检查。按仓库无头测试参数重试，每组使用独立的 Chrome 158 和本地 Studio 实例，中英文 × 深浅主题 × `1280×860` 键盘与 `375×812` 触控共 8 组通过。核对四种状态标签、术语搜索、设置入口与零横向溢出。截图和逐组结果位于 `C:/Users/A/AppData/Local/Temp/vibebaton-p13-m3-74915376`。
- 已自测，待用户验收。验收时在没有可用通道的工作区打开助手，清单应列出已配置提供方和各自的就绪状态。复核入口为 `AssistantModelsRouteTests` 和 `AssistantRoot.test.ts`。回退参考为 `9da40be` 及本轮工作树差异。

<a id="l0009"></a>
### L0009 2026-12-06 Phase 13 Studio 助手集成验收

- 2026-12-06 16:19 PST 开始执行 M4-T4。验证只读问答的完整门禁，准备用户验收，并登记 README 中英文草稿。起始工作树 `baton/c452f2/m4-t4` 干净，基线与回退参考为 `654e17e`。Phase 13 仍是现行 RFC。[Phase 13 RFC](.baton/00_RFC.md#verification--acceptance-criteria)
- 本期交付通道配置与探测、只读工具和问答、上下文整理与独立用量账本，以及设置、助手面板与离线向导。浏览器夹具和验收矩阵覆盖两条有不同证据的运行。本轮差异为两份日志和独立草稿。README 正文待用户确认本期后同步。[助手入口](src/vibebaton/web_assistant.py) · [面板入口](web/src/components/assistant/AssistantRoot.tsx) · [README 草稿](docs/RFC_STUDIO_WORKBENCH_P13_README_DRAFT.md)

#### 已验证

- 从仓库根目录将 `PYTHONPATH` 指向当前工作树的 `src` 后，`python -m unittest tests.test_assistant_acceptance_matrix tests.test_assistant_zero_side_effects` 通过 11 项。矩阵使用本地替身验证两条运行 × 三种在线档位，核对回执、缺证据时的答复、分页、上下文整理、停止生成、密钥及路径约束，以及施工账本、运行状态和工作树的零副作用。[验收矩阵](tests/test_assistant_acceptance_matrix.py) · [副作用测试](tests/test_assistant_zero_side_effects.py)
- `npm.cmd --prefix web test` 通过 138 个文件、1909 项，含 `tokensContract.test.ts` 的 47 项。`npm.cmd --prefix web run typecheck` 和 `npm.cmd --prefix web run build -- --configLoader runner` 均退出 0。前端测试输出 React `act(...)` 提示，Vite 输出大于 500 kB 的构建块提示。
- 用隔离的 Chrome `158.0.8127.108` 和本地替身走查八组，均通过。核对了任务回执、代码复制、停止与新对话、设置中的焦点及按键、命令面板、离线向导和零横向溢出。初次启动遇到 GPU 进程退出与 `DevToolsActivePort` 文件锁，按驱动支持的 `P13_CHROME_NO_SANDBOX=1` 在新临时目录重跑成功。`%TEMP%/vbp13-m4-d12fe349/matrix.json` 记录逐组结果，子目录包含 64 张截图。[走查驱动](tests/browser/p13_walkthrough.mjs)
- 复跑第 15 条的启动命令，在本机回环地址确认生产页面可加载、运行 A 的回执返回命令和退出码、运行 B 的回执缺少 A 的命令。

#### 门禁阻塞

- `python scripts/run_tests_parallel.py` 完整运行 152 个模块、1987 项，11 项跳过，退出码 1。脚本分别重跑后仍有四项失败。`test_cli_usage_billing` 和 `test_gates` 的超时或取消用例中，子进程继续运行。`test_gate_feedback` 和 `test_wave1_cli_sandbox` 的临时目录清理返回 `WinError 32`。
- 从 Phase 13 立项前的 `addafe1` 提取临时快照，逐个运行四个模块，重现同一组失败。受控测试子进程上，`taskkill /T /F` 退出 1 并返回 `Access denied`。基线证据在 `%TEMP%/vbp13-base-3fcbf2e1/results.txt`。第 16 条 Python 全量门禁待在可正常终止子进程树的 Windows 环境重跑 `python scripts/run_tests_parallel.py`。[既有同类记录](#20261206-004421-p11-m2-t06)

#### 待人工验收

- **第 13/14 条 · 浏览器和视觉。** 在仓库根目录用 PowerShell 运行下列命令。驱动使用隔离 Chromium 和模型替身，`matrix.json` 及逐组截图、`result.json` 保存在输出目录。复核中英文 × 深浅主题 × `1280×860` 键盘 / `375×812` 触屏八组，逐一检查横向溢出、焦点、布局与双语文案。九轮 Unslop 按仓库现有检查项复核。[走查驱动](tests/browser/p13_walkthrough.mjs) · [九轮检查项](docs/unslop_p9_audit.md#检查结果)

  ```powershell
  npm.cmd --prefix web run build -- --configLoader runner
  $p13Walkthrough = Join-Path ([System.IO.Path]::GetTempPath()) ('vbp13-walk-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
  node tests/browser/p13_walkthrough.mjs web/dist $p13Walkthrough
  ```

  当前 Windows 环境若再次遇到无头 Chrome 的 GPU 启动错误，执行 `$env:P13_CHROME_NO_SANDBOX = '1'` 后用新目录重跑隔离驱动。

  在 Chrome 和 Edge 手动操作时，运行下面的命令，打开生成的 `server.json` 中的 `origin`。走查停止生成可使用 `stopPrompt`，切换离线向导时在终端输入 `offline` 再刷新页面。

  ```powershell
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  $p13Manual = Join-Path ([System.IO.Path]::GetTempPath()) ('vbp13-manual-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
  Write-Output (Join-Path $p13Manual 'server.json')
  python -B -m tests.browser.p13_fixture web/dist $p13Manual
  ```

  在设置中手按 `Ctrl+/`（macOS 为 `Cmd+/`）后输入文字。预期第一次 `Esc` 收起助手并恢复原焦点，第二次关闭设置。复核命令面板入口、Markdown 标题/列表/代码复制、首字前思考提示、每个可见面至多一个主按钮、停止及新对话、离线术语搜索/就绪清单/设置入口。用设备模式或触屏复核窄屏操作和横向溢出。用第 15 条的 CLI 档补查 Markdown 表格及非流式回答，打字机打开时渐进显示，关闭时整段显示。

- **第 15 条 · 真实 HTTP 与订阅 CLI。** 使用上一步构建。在仓库根目录运行下列命令，打开输出的 Studio 地址。运行 A、B 使用既有夹具和临时仓库。凭据、助手设置和用量账本写到临时目录，订阅 CLI 使用本机已登录的账号。

  ```powershell
  $env:PYTHONPATH = Join-Path (Get-Location) 'src'
  $env:VIBEBATON_DISABLE_MODEL_SYNC = '1'
  @'
  from pathlib import Path
  from tempfile import mkdtemp

  from tests.assistant_fixtures import seed_runs
  from vibebaton import guided_session
  from vibebaton.web_server import create_server

  root = Path(mkdtemp(prefix="vbp13-real-"))
  repo = root / "repo"
  credentials = root / "credentials.json"
  with create_server(repo, port=0, credentials_path=credentials,
                     assistant_config_path=root / "assistant_config.json") as studio:
      runs = seed_runs(studio.store, repo, credentials)
      session = guided_session.default_session()
      session.update(active_stage="build", active_run_id=runs.run_a, workspace_path=str(repo))
      guided_session.save_session(repo, session)
      origin = f"http://127.0.0.1:{studio.server_port}"
      print(f"Studio: {origin}/#/build", flush=True)
      print(f"Run A: {runs.run_a}, task: {runs.failed_task_id}", flush=True)
      print(f"Gate receipts A: {origin}/api/runs/{runs.run_a}/handoffs", flush=True)
      print(f"Run B: {runs.run_b}", flush=True)
      studio.serve_forever()
  '@ | python -B -
  ```

  1. 在**设置 → 助手**配置实际使用的 HTTP 端点，点击**检测**并保存。记录四项实测与面板档位。完成下一步的 A/B 问答后，切换到一种已登录的订阅 CLI，保存并记录档位，再重复 A/B 问答。
  2. 每条通道先开一个新对话。在同一对话中先选运行 A 的失败任务，再选运行 B，分别问「这次运行为什么停了，我现在能做什么？」A 的任务 `M1-T01`、命令 `python verify_export.py` 与退出码 `17` 应逐项对应回执。B 应说明已知的失败状态和缺少的证据，且无 A 的事实。
  3. 选一条通道，在设置的**高级**中调低模型上下文长度。选回 A 并开始新对话，围绕 A 多轮问答，在浏览器开发者工具的 Elements 面板确认出现 `data-context-divider="compacted"` 的自动整理分隔线。展开检查原文，再问 A 的运行 ID、任务 ID、命令和退出码，确认事实一致。记录通道、模型、探测、档位、A/B 答复核对与整理结果，补记到本条。用 `Ctrl+C` 停止临时 Studio。

- 状态为助手自动化自测完成，待用户验收。Python 全量门禁保留上述阻塞。

<a id="20261206-171500-p13-final-gate-merge"></a>
### [20261206-171500-p13-final-gate-merge] Phase 13 终审合入 main，推送、重启 Studio、更新快照并补 README

- **背景**：用户 08:56 起约 7 小时不在，授权自动处理 P13 报错、合入推送 main、开下一期，按推荐值执行。运行 `run-20261206-063223-c452f2` 约 +600 分钟到 `READY_FOR_FINAL_GATE`，四个里程碑全部通过并合入 dev。
- **合 main 进 dev**：dev 缺今天 main 上的速度档、分配修复、dsh 提示词等 9 个提交。在 dev 临时工作树合入 main，只有 `LOG.md`/`LOG-INDEX.md` 冲突（`web_server.py` 自动合并），用 LOG 冲突脚本保留 main 文本、追加 dev 独有条目并重算行号，索引零错位；合并提交 `e7104fc`。
- **验收**：合并后全量 Python 1998 项通过（并行脚本，无偶发项）；前端 139 个文件 1913 项通过，类型检查与生产构建通过（第 16 条）。独立重跑 `tests/browser/p13_walkthrough.mjs` 八组（中英 × 深浅 × 1280×860 键盘 / 375×812 触屏）全部 PASS，各 8 张截图在 `D:\Projects\VibeBaton-evidence\phase13\`（第 13、14 条）。子代理逐条对照第 1–14 条与测试：无缺失、无被实现推翻；偏弱四处——第 5 条触上限后「无继续按钮」只断言后端字典键、前端无断言；第 4 条前端 `AssistantRoot.tsx` 另有一份档位映射，无测试保证与后端 `decide_tier` 一致；第 2 条零副作用快照未用第 1 条 A/B 夹具逐次做、CLI 档账本行数未与替身 CLI 记录比对；第 3 条无独立「关闭会话」接口，以「新对话」加空闲回收满足。判断不挡合入，留作 I-b 顺手补测。第 15 条（真实端点人工实测）未做，需用户本人在场。
- **合入**：主工作区有另一会话的未提交文件（10 个），与 dev 改动无重叠。备份字节后 `git stash -u`，`POST /finalize {"action":"approve"}` 成功，main=`043360e`，备份标签 `baton-backup/run-20261206-063223-c452f2`。`stash pop` 后 9 个文件内容不变但被 `core.autocrlf=true` 改成 CRLF，已用备份写回原始字节，10 个文件逐字节一致；中文路径的 research_notes 4 个文件首次备份因路径转义漏拷，改从 `stash^3` 导出补齐后才核对。
- **收尾**：main、dev 推到 `043360e`；主工作树重建前端并经 `launch-studio.ps1` 重启 7860（70952 → 58416），`GET /api/assistant/config` 返回 200；从 `043360e` 干净临时工作树 `promote-seed`，删除更早的快照备份 `previous-lhgfdcgv`。README 中英文在「引导模式与 CLI 注册表」之后加「Studio 助手」与「模型速度档」两节（采用 M4 草稿原文，速度档为新写），删除草稿 `docs/RFC_STUDIO_WORKBENCH_P13_README_DRAFT.md`。
- **遗留**：gemini CLI 未登录导致的无效升级；真实端点实测（第 15 条）；上述四处偏弱测试。

<a id="20261206-174500-rfc-p14-assistant-ib"></a>
### [20261206-174500-rfc-p14-assistant-ib] 立项 Phase 14：Studio 助手控制面动作与边界（期次 I-b）

- **目的**：用户离开期间授权「开始下一阶段任务」并按推荐值执行。Phase 13（I-a）已合入，按方案书第 7 节，下一期是 I-b：A 级具名动作与后端生成的确认卡、D 级工作区切换、硬边界提示与提示词注入防护。
- **起草依据**：子代理按 `main`（`275a89c`）整理代码事实：工具登记与拒绝只有 `{tool, reason}`；前端 `chatEvent` 静默丢弃未知事件；会话不绑定工作区；配置类路由只有 `config_lock`、无版本号与幂等键，只有运行审批策略路由有完整的乐观并发加幂等；没有单纯的「停止」接口；服务端没有工作区代次；`cli-registry/scan` 接受任意目录；`init-git` 不取锁。据此定：确认卡用「工作区代次 + 目标当前值」判过期、以 `card_id` 为幂等键；停止运行、蓝图草稿编辑、单次运行限额不在本期。
- **复核**（按 P11 教训逐句核语义）：对抗式子代理两轮。第一轮 16 处，其中三处会直接失败——两把锁都是不可重入 `threading.Lock`，提取的主体再取锁必死锁（改为 `*_locked` 由调用方持锁、只返回结果不写响应）；切换到家目录后可读凭据文件（新增目标目录禁止规则，读取禁止名单加 `credentials.json`）；切换后「重新预览」会把 A 的变更作用到 B（`refresh` 限同一工作区）。其余：限额「不限」在配置里是 `0`、放宽按 `0` 视为无穷大；运行审批策略的 `preset` 须先换成闸门；`onWorkspaceChanged` 够不到，改用 `studio:workspace-changed` 窗口事件；Phase 13 唯一允许改的断言是系统提示的只读措辞；验收的夹具、比较口径、并发与阻塞替身写具体。第二轮补两处：运行没有策略快照时指纹为 `policy_version = 0` 且预览不得调用会写基线事件的函数；静态断言改为「除手动路由同样调用的 `StateStore` 方法外不写 `.baton/`」。`rfc_checker` 100、可通宵、零警告。
- **文件**：`.baton/00_RFC.md` 写入 Phase 14；Phase 13 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P13.md`（状态行改为已完成）；`AGENTS.md` 现行 RFC 改为 Phase 14、历史列表加 P13。回退标签 `pre-rfc-p14-20261206` 指向立项前的 `275a89c`。
- **待用户复核**：「已拍板决策」7 条均为按推荐值所定。

<a id="20261206-180000-p14-bootstrap-start"></a>
### [20261206-180000-p14-bootstrap-start] Phase 14 自举运行发车

- **发车**：用执行器快照（`043360e`，与 `1b803ff` 只差文档）以隐藏窗口执行 `run --mode overnight --detach`，运行 `run-20261206-165800-e4dcb6`，守护进程 pid 74132。审批策略取项目默认 `smart_guard`，门禁超时 3600 秒，两个 Codex 角色为快速档（`+fast`），dsh 提示词含禁止探测文件规则。
- **验证**：运行已创建，状态 `PLANNING`，守护进程在跑。施工结果未验证。
- **备注**：发车命令用了 `Start-Process -Wait`，它会一直等到守护进程退出才返回；不影响运行，下次改用不带 `-Wait` 的写法。

<a id="20261206-190500-e4dcb6-m1r2-scope-widen"></a>
### [20261206-190500-e4dcb6-m1r2-scope-widen] e4dcb6 的 M1-R2 范围修订：扩大白名单批准重跑，补拉守护进程

- **起因**：约 +100 分钟，M1-R2（运行类动作）提出 `task_scope_amendment`：RFC 要求运行审批策略用 `card_id` 作幂等键，但卡片 ID 在 `assistant_actions.py` 的卡片登记里单独生成，执行函数拿不到，而该文件不在 R2 白名单内。审查实测：用真实 `card_id` 重放首个请求得到 `DecisionConflictError`，没有取回原回执。
- **处置**（按自主授权，推荐方案）：确认同时在跑的 M1-R3 不改 `assistant_actions.py`、改它的 M1-T2 依赖 R 系列尚未开始后，用快照代码写 `task_scope_extended` 给 R2 加 `src/vibebaton/assistant_actions.py`、`tests/test_assistant_actions.py`，直接批准该修订并附说明（卡片创建时一次分配 ID、执行时可取到、加用真实 `card_id` 重放的回归测试、不碰卡片路由）。脚本 `widen_and_approve.py` 通用化，放在会话临时目录。
- **发现的引擎缺陷**：批准时 M1-R3 仍在执行，`resolve_decision` 因当时仍有等待任务把运行留在 `WAITING_HUMAN`，R2 回到 `PENDING`；原守护进程只在在途任务结束后重排，R3 通过后看到运行不是 `RUNNING` 便退出，R2 没被派发。用快照代码 `resume_run` 加拉起守护进程（pid 59924）补上，R2 随即重新派发。**后续**：有在途任务时批准范围修订，引擎应把运行恢复为 `RUNNING` 并在下一轮调度派发被批准的任务，留作后续修复（需带复现测试）。
- **验证**：`effective_allowed_paths` 为原 2 项加新 2 项；运行 `RUNNING`，M1-R2 第 3 次尝试已派发。任务能否通过未验证。

<a id="20261206-203000-canvas-dependency-columns"></a>
### [20261206-203000-canvas-dependency-columns] 施工画布按依赖深度分列

- **目的**：用户看 Phase 14 画布时发现 M2-T2 要等其它任务完成才开始，却和它们画在同一列。实际依赖是规划器定的（M2：T1 契约 → R1/R2/R3 并行 → T2 集成），codex 并发上限 1 也会让独立任务排队；但画布 `liveRunGraph.ts` 把同一里程碑的任务全放在同一横坐标、统一连「上一审查 → 每个任务 → 本审查」，没用 `depends_on`，看起来像全部并行。用户要求按依赖深度分列，后续任务也按此逻辑。
- **改动**：`web/src/engine/liveRunGraph.ts`：从任务的 `depends_on` 或 `spec_json` 取依赖，只保留同一里程碑内的；列号为依赖深度（无依赖为 0，否则比最深的依赖多 1；循环依赖按 0 处理，不会卡死）；列距 300，各列以最高的一列为准上下居中；里程碑审查放在最后一列右侧，后续里程碑与终审节点随之右移。连线：无里程碑内依赖的任务接上一审查，其余按依赖连，只有没被依赖的任务连到本里程碑审查。没有依赖的里程碑布局与原来完全一致。后端与引擎不变。
- **验证**：`liveRunGraph.test.ts` 新增 4 项（分列、按依赖连线、无依赖保持单列、循环依赖不卡死），修复前 2 项失败；前端 139 个文件 1917 项通过，类型检查与构建通过。浏览器打开运行 e4dcb6：M1 为 T1(x=340) → R1–R4(x=640) → T2(x=940) → 审查(x=1240)，M2 为 T1(1540) → R1–R3(1840) → T2(2140) → 审查(2440)。Studio 直接读 `web/dist`，刷新即生效，未重启。

<a id="20261206-234500-claude-cli-auth-expired"></a>
### [20261206-234500-claude-cli-auth-expired] claude CLI 登录过期：里程碑审查与规划改由 codex 领衔

- **起因**：e4dcb6 的 M3 五个任务都通过后，里程碑审查（`claude_sub/opus@high`）两次在 2 秒内失败，原始输出为 `Failed to authenticate: OAuth session expired and could not be refreshed`。引擎把审查失败当作「审查未通过」，先后开了两轮里程碑修复（每轮 codex 约 24 分钟），实际代码并无被指出的问题。本机直接运行 `claude -p` 复现同一错误。
- **处置**（按自主授权，推荐方案）：重新登录需要用户本人操作，不代办。改本机 `.baton/baton.toml`（受保护路径，在授权范围内）：`milestone_reviewer` 主模型改为原第一备用 `codex_sub/gpt-6.2-astra@xhigh+fast`，claude 退为备用；`tactical_planner` 同理改为 codex 领衔、claude 备用（下一期规划同样会撞上）。两处都加注释说明原值，用户登录后可改回。配置在派发下一个任务前热加载，正在跑的修复轮之后的审查即生效；执行者是 `gpt-6.2-sol`，审查用 `gpt-6.2-astra`，仍是不同模型。
- **发现的引擎缺陷**：审查角色的 CLI 鉴权失败（非限流）既不走 `fallback`，又被当成审查驳回去触发修复轮，白白消耗执行模型。应改为：审查调用出错时先试备用，全部失败再让运行停下等人，而不是进入修复轮。留作后续修复。
- **验证**：快照代码解析新配置，两个角色主模型均为 codex、备用含 claude。审查能否通过未验证。
- **待用户**：在终端运行 `claude` 重新登录；登录后可把两个角色改回 claude。

<a id="20261207-000500-e4dcb6-m3-retry"></a>
### [20261207-000500-e4dcb6-m3-retry] e4dcb6 的 M3 审查驳回后带审查要点重试

- **起因**：审查改由 codex 领衔后，M3 审查实际运行，判 `MAJOR_REWORK`，列出 7 项阻塞：确认卡看不出目标运行或角色；切换确认在首个请求丢失后重试会漏存草稿；切换后面板仍显示旧项目的数据去向；选目录成功但会话保存失败时界面停在旧项目；回执丢失后点取消拿不回原回执或失败原因；停止、断流、出错时回答丢失工作区归属；审批策略、限额、角色模型三类回执不显示摘要。审查认为都能在现行 RFC 内修完。此前两轮修复已被 claude 登录过期耗掉，里程碑判失败。
- **自动诊断**：引擎用 `agy_sub/gemini-4-carbon@medium` 做了一次只读诊断，返回空回答、读文件被拒，结论 `undetermined`，没有建议动作。
- **处置**（按自主授权，推荐方案）：用快照代码 `retry_failed_run`（附说明，逐条写明 7 项修法与补测）、`resume_run` 并拉起守护进程（pid 46904）。失败的只有里程碑、没有失败任务，所以重试后从里程碑门禁重新开始，审查与两轮修复的额度重置。说明只会注入被重试的任务，本次没有失败任务，实际修复依据是审查重新给出的阻塞项。
- **验证**：运行 `RUNNING`，M3 门禁重新开始。能否通过未验证。

<a id="20261207-003000-claude-long-lived-token"></a>
### [20261207-003000-claude-long-lived-token] claude 长期令牌支持，移除未登录的 gemini 备用

- **起因**：用户问为什么 agy 和 claude 总是登录过期。排查结果：claude 的网页登录有固定期限（本机 `refreshTokenExpiresAt` 为 12-06 18:37），到期后刷新令牌被拒、凭据被清空，官方文档写明使用 Claude Code 不会延长登录；agy 日志显示其 1 小时访问令牌一直自动续期正常，早先「空回答」是打印模式下读文件被拒；4 秒失败的是从未配置认证的 gemini CLI（`gemini_sub`）。官方为脚本与自动化提供 `claude setup-token`（一年期令牌，需 Pro 及以上），无交互调用经 `CLAUDE_CODE_OAUTH_TOKEN` 使用，优先于网页登录。用户要求两件都做。
- **改动**：`credentials.py` 的 `SUPPORTED_KEYS` 加 `CLAUDE_CODE_OAUTH_TOKEN`，新增 `PROVIDER_OPTIONAL_KEY_MAP`（`claude_sub` 用但不强制，缺了不影响就绪判定）与 `optional_env_for_provider`；就绪检查的 `claude auth status` 子进程带上该令牌（本机实测带令牌时 `loggedIn: true`、`authMethod: oauth_token`）。`cli_runner.invoke_provider` 在 CLI 分支把本地存的令牌注入 `extra_env`，只对 `claude_sub`，环境变量已有时不覆盖，只给接收 `extra_env` 的执行器。前端设置页凭据区加该键，中英标签写明由 `claude setup-token` 生成，浏览器只拿掩码。**不设全局环境变量**：全局会让桌面端 Claude Code 也改用该令牌，而它不能建立 Remote Control 会话。本机 `.baton/baton.toml`：最终评审的第一备用由 `gemini_sub` 改为 `codex_sub/gpt-6.2-astra@xhigh+fast`，里程碑审查去掉 `gemini_sub` 备用，跨模型升级不再落到 gemini CLI。
- **验证**：新增 `tests/test_claude_long_lived_token.py` 5 项（修复前 4 项失败）；`i18n.test.ts` 的凭据键清单同步加入新键；全量 Python 2008 项、前端 139 个文件 1917 项通过，类型检查与构建通过。令牌本身需用户运行 `claude setup-token` 生成后在设置页填入，真实调用未验证。

<a id="20261207-010500-e4dcb6-m3-retry2"></a>
### [20261207-010500-e4dcb6-m3-retry2] e4dcb6 的 M3 第二次失败后再次重试

- **经过**：第一次重试后，M3 两轮修复各自修掉一部分，codex 审查每轮在隔离复现里又找出新的阻塞：第一轮后是旧标签页清空另一项目草稿、切换期间丢编辑、发送栏提前启用、流式回答缺来源标签、离线向导不可达；第二轮后是重置请求的代次校验与写入不在同一临界区（A→B→A 后旧重置清空第 3 代草稿）、聊天请求不带已核验的工作区（另一标签页切到 B 后消息发往 B 的端点）、工作台卸载时丢弃待保存输入、运行类确认卡仍不显示 `run_id`。最后一项已连续两次出现。
- **处置**：自动诊断（agy）再次 `undetermined`。按推荐方案再次 `retry_failed_run` 并拉起守护进程（pid 105772），里程碑修复额度重置。已确认修复轮的提示允许修改任何仓库路径，不是白名单问题。
- **备注**：此前写在重试说明里的要点只会注入被重试的任务，里程碑失败时没有失败任务，说明实际不会送达修复者；修复依据是审查当轮给出的阻塞项。若第三轮仍不收敛，考虑改为人工在里程碑分支补关键项（`run_id` 显示、聊天带工作区身份）后再交审查。

<a id="20261207-021500-claude-token-verified"></a>
### [20261207-021500-claude-token-verified] claude 长期令牌实测可用，规划改回 claude，审查暂留 codex

- **经过**：用户首次经本地接口存的令牌只有 52 字符，实测 `401 OAuth access token is invalid`，判断复制被截断；用户重新生成并保存后长度 108、前缀正确，经 `invoke_provider` 实际调用 `claude_sub` 返回 `ok`（退出码 0），`/api/doctor/role` 对 `claude_sub` 返回已认证。
- **配置**（本机 `.baton/baton.toml`）：`tactical_planner` 改回 `claude_sub/fable@high`，codex 为备用。`milestone_reviewer` 暂留 codex：在途运行 e4dcb6 的执行器快照（`043360e`）早于令牌注入（`6b04c28`），它调用 claude 时拿不到令牌，仍会因网页登录过期失败，且审查失败不走备用、会被当成驳回。待 Phase 14 结束并重新 promote-seed 后再改回 claude。
- **缺口**：Studio 设置页只显示密钥状态、没有录入表单，本次是用 PowerShell 调本地 `POST /api/credentials` 保存的。

<a id="20261207-030000-e4dcb6-m3-manual-fix"></a>
### [20261207-030000-e4dcb6-m3-manual-fix] e4dcb6 的 M3 三次不收敛后人工修复并第三次重试

- **起因**：第二次重试的两轮修复后，codex 审查第三次判失败，又给出 4 项新阻塞：旧表单在另一标签页切换项目后把限额写进另一个项目；新增的 `PATCH` 没进写方法的来源校验（不受信任的 Origin 可直接写限额）；确认卡收到 `workspace_changed` 后若重新读取工作区失败，仍按旧项目显示「重新预览」；历史回答里的运行链接与边界卡入口切到别的项目后仍可点、会用错项目的运行库解析。按此前定的策略，三次不收敛即人工介入。
- **人工修复**（临时工作树检出 `milestone/e4dcb6-m3`，提交 `ada42c8`）：`_forbidden_reason` 的写方法加 `PATCH`；`GET /api/config/roles` 在 `config_lock` 内一并返回 `workspace {path, generation}`，`PATCH /api/config/limits` 接受可选 `expected_workspace`，在同一把锁内核对，不符返回 409 `WORKSPACE_CHANGED`，设置页保存限额时回传读取时的身份（旧服务端不带）；卡片确认得到 `workspace_changed` 且随后读取失败时清空已核验的工作区，直到下一次读取成功才显示「重新预览」；回答收尾时给跳转与边界附件记上来源工作区，运行类路由在当前项目不同时改为「切回项目 X 后可打开这次运行」的提示，设置等通用入口不变。`GET /api/config/roles` 新增字段，三处测试里的键集合断言同步加 `workspace`。
- **验证**：新增后端 2 项（不受信任来源的 PATCH 返回 403 且配置不变；切换后旧身份保存返回 409、两个项目配置都不变，新身份保存成功）与前端 4 项（读取失败后清空身份；链接 A→B→A；边界卡入口）；全量 Python 2130 项、前端 144 个文件 2018 项通过，类型检查与构建通过。随后 `retry_failed_run` 第三次重试（pid 82148），M3 门禁重新开始，审查结论未知。

<a id="20261207-043000-e4dcb6-m3-manual-fix2"></a>
### [20261207-043000-e4dcb6-m3-manual-fix2] e4dcb6 的 M3 第四次失败后第二批人工修复

- **起因**：第三次重试的两轮修复后，codex 审查第四次判失败，3 项阻塞：从助手链接打开 A 的运行后，暂停、恢复等写请求不带来源工作区，另一标签页切到 B 时会作用到 B 的同 ID 运行；验收页的自动翻译与通俗解释走普通客户端，可能用 B 的模型配置处理 A 的原文并缓存到 B；修复轮引入的回归——从助手链接进入后在运行历史里选非最新运行，`App` 重建 `runStore` 丢掉选择，页面一直显示加载中。
- **人工修复**（`5571d3b`，在 `milestone/e4dcb6-m3` 上，接在修复轮的 `92cde90` 之后）：绑定来源工作区的客户端对 `/api/runs/*` 的写请求也带 `expected_workspace` 查询参数；工作台的恢复、停止并重规划、决策、回退、终审合入、翻译改用该客户端。分发器对所有方法的 `/api/runs/*` 解析该参数；`_post_run_control`、`_post_run_approval_policy` 自己持有不可重入的 `_launch_lock`，在锁内核对；翻译在 `_launch_lock` 内核对、查运行、取配置与缓存路径，释放锁后再调模型；这三者与 `_post_run_start` 不再被分发器外层再套锁。离开来源链接后重建的 `runStore` 主动加载路由所示的运行（判定抽成 `lib/runLinkReload.ts` 并单测；`App` 层没有现成的链接集成测试夹具，未写集成测试）。
- **验证**：新增后端同 ID 双项目写请求用例（控制、运行审批策略、翻译均 409，模型调用 0 次，两边运行状态与事件不变，B 无翻译缓存）与前端用例（绑定客户端写请求带参数、离开链接后加载路由所示运行）；全量 Python 2136 项、前端 145 个文件 2032 项通过，构建通过。
- **失误与补救**：提交命令因 shell 引号解析失败没有执行，我却已发出第四次重试，引擎的里程碑工作树 `_ms_m3` 在旧提交 `92cde90` 上开始跑门禁。发现后结束守护进程（运行转 PAUSED），补提交 `5571d3b`，把 `_ms_m3` 快进到该提交，再用快照 `resume_run` 拉起守护进程（pid 96484）；确认工作树与里程碑分支均为 `5571d3b` 后门禁重新开始。以后发重试前先核对提交确已落到分支。

<a id="20261207-053000-e4dcb6-m3-reviewer-back-to-claude"></a>
### [20261207-053000-e4dcb6-m3-reviewer-back-to-claude] e4dcb6 的 M3 第五次失败：修回归、换新快照、审查改回 claude

- **第五次审查的 4 项阻塞**：①普通运行页（非助手链接进入）的控制请求不带来源工作区，另一标签页切项目后会暂停另一项目的同 ID 运行；②蓝图的 RFC 排版与验收绑定建议仍经普通客户端发送整份草稿，切项目后会进入另一项目的模型调用；③带工作区身份的手动诊断请求被分发器整段包在 `_launch_lock` 里执行，等待首次提供方探测时挡住其他运行的暂停——这是我上一批人工修复引入的回归；④助手执行 `init_git` 后，已打开的设置向导不刷新就绪状态。
- **处置**（`c98a28c`）：修 ③：诊断与诊断追问在锁内核对身份后释放锁再执行（只读分析，不改状态）；修 ④：新增 `studio:workspace-readiness-changed` 事件，助手执行 `init_git` 成功后派发，设置向导订阅后重读工作区信息。①② **不在本期修**：它们把多标签页工作区绑定扩展到普通运行页和蓝图服务，超出 Phase 14 RFC（RFC 只要求助手卡片、切换卡与助手发起的链接遵守代次，M3 第 5 条明确切换影响同一服务的所有标签页），且是 Phase 14 之前就存在的全站行为；记为后续待办：「Studio 全站多标签页工作区绑定（运行页控制、蓝图服务请求）」。新增后端用例（诊断挂起时同运行的暂停 2 秒内返回）与前端用例（`init_git` 后派发就绪事件）；全量 Python 2145 项、前端 145 个文件 2041 项通过，构建通过；提交后核对已落在 `milestone/e4dcb6-m3`。
- **换审查者**：codex 审查连续五轮每轮都在隔离复现里找到新的跨项目边角问题，修复轮难以收敛。里程碑审查原本就是用户配置的 `claude_sub/opus@high`，codex 只是 claude 登录过期期间的临时替代；用户已存好长期令牌并实测可用。守护进程退出后从 `main`（`c9c8a61`，含令牌注入）重新 promote-seed，快照内 claude opus 实测调用成功；`milestone_reviewer` 改回 claude opus、codex 为备用。删除更早的快照备份 `previous-5x0e2v13`。
- **重试**：第五次 `retry_failed_run`（pid 78976），确认里程碑工作树与分支都在 `c98a28c`，门禁已重新开始。审查结论未知。

<a id="20261207-061500-task-dependency-handoffs"></a>
### [20261207-061500-task-dependency-handoffs] 画布按依赖分列后中间连线失去动效：补任务间交接记录

- **起因**：用户发现施工画布中间的虚线不再有动效。原因出在我改的「按依赖深度分列」（`b7b623b`）：连线只有在服务端交接列表里有对应且已记录的交接时才保持实线并能显示动效（`relayHandoffs.relayEdges`），其余一律画成淡化虚线、永不激活；而 `evidence.derive_handoffs` 只按「上一节点 → 任务 → 里程碑审查」产生交接，不读 `depends_on`，新增的任务→任务依赖连线全部被当成「未记录」。
- **改动**：`evidence.derive_handoffs` 对每个任务在同一里程碑内的依赖，额外生成 `task:<依赖>>task:<任务>` 交接：依赖任务已合入（沿用 `current_pass` 的判定）且接收任务已被调用时为已记录，字段沿用现有交接（调用、改动文件、回执、审查、接手方、阻塞原因）。依赖从任务行的 `depends_on` 或 `spec_json` 读取，跨里程碑的依赖忽略（由里程碑交接覆盖）。原有交接一条不删，时间线与证据页不受影响；前端不改。
- **验证**：`tests/test_evidence.py` 新增 1 项（修复前失败）；相关 45 项与全量 Python 2009 项通过（`test_conflict_resolver_engine` 负载下偶发、单独重跑通过）。重启 Studio（84096 → 66720）后，运行 e4dcb6 的交接接口返回 M3、M4 的 10 条任务间交接且均已记录；浏览器中 33 条连线只剩「M4 → 终审」一条未记录（确实尚未发生），当前激活的「M4-T2 → M4 审查」有粒子动效。

<a id="20261206-195453-p14-m1-workspace-generation"></a>
### [20261206-195453-p14-m1-workspace-generation] Phase 14 M1 工作区代次门禁修复

- 2026-12-06 19:54（PST，UTC−08:00），在 `baton/e4dcb6/ms-m1` 修复 M1 全量门禁。原门禁日志 `milestone-M1-a8d6a88c-2.log` 和本地复跑均显示 `test_guided_api` 有两处精确字段断言遗漏了 RFC 要求的 `generation`。运行 `run-20261206-165800-e4dcb6` 的事件记录中，待集成范围延期为 0。
- `tests/test_guided_api.py` 按接口精确校验工作区字段和 Git 初始化回执。回归覆盖代次从 1 开始、成功切换加 1、读取同一快照、取消浏览或路径无效时保持原代次、初始化 Git 后保持代次。新增的 HTTP 测试用损坏的目标 SQLite 文件触发切换失败，核对工作区信息、配置加载器和状态库仍指向原工作区。
- 定向 `TestWorkspaceApi` 复跑通过 7 项，M1 六模块门禁通过 156 项（22.58 秒）。全量 `python scripts/run_tests_parallel.py` 运行 158 个模块、2068 项（跳过 11 项，238.16 秒），`test_guided_api` 的 100 项全部通过。全量退出码为 1，`test_cli_usage_billing`、`test_gate_feedback`、`test_gates`、`test_wave1_cli_sandbox` 单独复跑仍失败。
- 在 `cc7f280` 的干净快照用 `-j 1 --no-retry` 复跑上述四模块，四个失败用例均复现。在同一执行环境用临时子进程验证，`taskkill.exe /T /F` 返回「拒绝访问」，子进程继续运行。两项测试的结束标记因此出现，另两项在清理临时目录时遇到 `WinError 32`。
- 状态为工作区回归及 M1 专项门禁已自测，待用户验收。全量门禁待里程碑运行环境复验。修改位于里程碑工作树，回退参考为 `cc7f280`。

<a id="20261206-231815-p14-m3-workspace-switch"></a>
### [20261206-231815-p14-m3-workspace-switch] Phase 14 M3 工作区切换与确认回执

- 2026-12-06 23:18 PST，整改分支 `baton/e4dcb6/ms-m3`，基线 `effce92`。M3 评审 CLI 的 OAuth 会话过期，四条原门禁退出码均为 0。运行 `run-20261206-165800-e4dcb6` 的 M3 范围延期事件为 0。
- 新增回归在修复前复现原项目会话被恢复、手动切换后助手项目名未更新、切换回执丢失后原卡无法重试。浏览器还复现了预算回执展开整份模型目录。组件测试覆盖了预算回执、角色体检结果和 CLI 扫描摘要。
- 手动与助手切换共用 `studio:workspace-changed`。工作台重建目标项目的引导视图，刷新运行数据与设置缓存，并更新旧运行地址。助手确认切换前调用引导会话的 `flush`。回执丢失时立即重读工作区，同时保留原卡号以便回放。工作区读取也失败时，重开面板会再次读取。卡面用双语标签显示动作回执的关键信息。
- 四条 M3 门禁均退出 0。前端全量通过 143 个文件、1977 项，含 47 项样式契约。TypeScript 检查和生产构建通过，构建有既有产物体积提示。助手卡片 API 和提议工具共通过 20 项。Windows 下使用 `npm.cmd` 调用同一组脚本。 `git diff --check` 通过。
- 隔离 Chromium 连接真实本地 Studio 服务与脚本化模型，完成中英文 × 深浅主题 × 1280×860 键盘和 375×812 触屏共 8 组。走通回执丢失后立即更新到目标项目、原卡重试的幂等回放、切回原项目、旧卡刷新与执行。预算变更只出现在所属项目，边界卡与跳转链接正常，卡片与面板零横向溢出。英文深色桌面组还通过向导手动切回。触屏重试在布局稳定后派发触控。证据为 `C:\Users\A\AppData\Local\Temp\vibebaton-m3-switch-493f8786-isolated-final-reconciled` 的 6 组和 `C:\Users\A\AppData\Local\Temp\vibebaton-m3-switch-493f8786-isolated-final-reconciled-settled` 的 2 组，各含 `result.json`、`receipt.png` 和 `studio.png`。
- 状态为已自测，待用户验收。原评审 CLI 的 OAuth 会话需恢复后再取得独立评审结果。真实模型端点按本期人工验收条款核对。整改位于里程碑工作树，回退参考为 `effce92`。

<a id="20261206-234436-p14-m3-workspace-races"></a>
### [20261206-234436-p14-m3-workspace-races] Phase 14 M3 草稿归属与切换回执重放

- 2026-12-06 23:44 PST，在 `baton/e4dcb6/ms-m3` 按 M3 RFC 复核并整改，基线为 `e5f88f3`。运行 `run-20261206-165800-e4dcb6` 的台账中，M3 开放范围延期为 0。评审 CLI 的 OAuth 会话过期，回执中没有代码评审项。
- 在基线的隔离 HTTP 服务复现了切换后晚到的源项目草稿请求覆盖目标项目草稿。前端回归复现了草稿保存冲突后顶栏仍停在旧项目，以及第三个项目启用后重放回执仍显示第二个项目。
- 引导会话读取附带源项目路径和代次，排队保存与切换前补写沿用该标识。`PUT /api/guided/session` 校验可选的 `expected_workspace`，在同一 `config_lock` 读取代次与写入目标。已切换时返回 `409 WORKSPACE_CHANGED`，旧客户端可继续省略该字段。手动选目录使用目标项目标识保存 `workspace_path`。
- 助手收到草稿保存冲突后同步当前项目。切换卡重试沿用原卡号，卡面展示原始回执，工作台根据实时工作区查询更新。重新预览发现代次前进时也派发工作区信号。
- 四条 M3 门禁均通过。前端 143 个文件共 1,981 项，含 47 项样式契约。TypeScript 和生产构建通过，构建保留既有的产物体积提示。助手卡片 API 与提议工具 21 项、额外引导 API 与会话 API 136 项均通过。Windows 使用 `npm.cmd` 调用门禁脚本。`git diff --check` 通过。
- 隔离 Studio 和脚本化模型的中英双语、深浅主题、桌面键盘与移动触屏共八组通过。另走通 A 切 B 后回执丢失、另一客户端切回 A、原卡重试仍返回 B 的回执且工作台显示 A。旧草稿写入在 B 收到 409，B 的会话数据逐项一致。截图和 `result.json` 位于 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-remediation-4ffa1b8e`。
- 已自测，待用户验收。独立复审待评审 CLI 恢复登录，真实模型端点待 RFC 人工验收。回退参考为 `e5f88f3`。

<a id="20261207-001945-p14-m3-workspace-recovery"></a>
### [20261207-001945-p14-m3-workspace-recovery] Phase 14 M3 工作区同步与确认回执恢复

- 2026-12-07 00:19 PST，在 `baton/e4dcb6/ms-m3` 按 M3 评审整改七项阻塞。回归在基线复现了切换后显示源项目模型地址、同卡重试漏存新草稿、路径保存失败后未通知、部分回答缺少附件，以及取消后无法恢复执行结果。
- 工作台以 `GET /api/guided/session` 随会话返回的路径和代次为准。首次打开助手发现另一客户端已经切换时，刷新引导会话、运行地址和设置缓存。手动切换成功但路径保存失败时，重新读取当前项目并把保存错误留在界面上。
- 切换工作区立即清空旧连接和就绪信息，模型清单按读取时的工作区标识归属。发送栏等目标连接就绪再启用并恢复焦点。回答在开流时取得来源，正常完成、模型报错、断流和停止共用事件缓冲，已收到的边界卡、确认卡和链接按顺序保留。
- 切换卡重试沿用原卡 ID，源路径和代次仍匹配时先补存新草稿。取消若发现卡已执行或失败，重放原卡以取回回执或失败原因。切换重放保留原执行回执，另外提供当前工作区用于查询失败时同步。项目审批、限额和角色模型卡按实际接口字段显示生效值。
- 四条 M3 门禁通过。前端 143 个文件共 1,996 项，含 47 项样式契约。TypeScript 和生产构建通过，构建有既有的产物体积提示。助手卡片 API 和提议工具共 25 项，额外聊天、引导和会话 API 共 156 项通过。`git diff --check` 通过。
- 隔离 Studio 的中英文、深浅主题、桌面键盘和移动触屏共八组通过，卡片与面板零横向溢出。另有五组通过，覆盖另一客户端切换后的首次打开、选中目录但保存失败、执行回执和工作区查询都丢失后的取消恢复、首次确认未送达后编辑并重试，以及三个真实执行接口的回执渲染。截图和结果位于 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-20261207-001539-results`。
- 已自测，待用户验收。真实 HTTP 端点和订阅 CLI 按 RFC 人工验收条款核对。回退基线为 `12f6d40`。

<a id="20261207-004752-p14-m3-workspace-safety"></a>
### [20261207-004752-p14-m3-workspace-safety] Phase 14 M3 草稿隔离与助手工作区核验

- 2026-12-07 00:48 PST，在 `baton/e4dcb6/ms-m3` 处理独立评审的五项阻塞，起点为 `f5023f9`。评审记录的开放延期为 0。基线 HTTP 夹具复现了 A 的旧标签页重置 B 的草稿并返回 200。新增前端用例复现了发送栏提前启用、流式回答缺少来源和离线入口不可达。
- 工作台和设置页重置沿用各自已读取的路径与代次。保存与重置在 `config_lock` 内校验并确定目标，旧身份收到 `409 WORKSPACE_CHANGED`。双项目回归核对 A、B 的保护草稿均保留，并验证当前身份能重置 B。API 兼容省略 `expected_workspace` 的旧请求。
- 切换确认在最终保存前锁定工作台编辑，切换成功后加载目标会话，失败后恢复原编辑状态。模型发现与本次打开面板核验的身份匹配后启用发送，核验失败提供重试。补充浏览器走查发现工作台先报告同一身份时，一次有效的工作区查询会被误判为过期，新增回归后允许接收该结果。
- 流式和完成回答共用项目来源标签，目标项目离线时在历史与卡片下保留术语搜索、就绪清单和助手设置入口。相关行为已写入 M3 RFC。
- 四条 M3 门禁退出码均为 0。前端 143 个文件、2,002 项通过，TypeScript 检查和生产构建通过，构建报告产物体积提示。卡片 API 和提议工具 26 项通过，引导会话 API 与工作区切换额外 41 项通过。首次前端全量发现英文状态提示的省略号违反 ASCII 文案契约，修正后全量通过。
- 隔离 Studio 与脚本化模型通过英文深色桌面键盘、中文浅色移动触屏两组走查。两组均操作了核验失败后的重试、延迟确认期间的草稿锁、失败后的编辑、离线搜索和设置链接，并核对切换及旧重置后的双项目草稿。另在桌面延迟送达流式文本和完成事件，确认顶栏已显示 B 时，未完成的回答已标注来自 A。证据与门禁日志位于 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-20261207-0039-workspace-safety`，最终浏览器证据位于三个以 `-final` 结尾的子目录。
- 已自测，待用户验收。真实模型端点按 RFC 人工验收。整改在当前里程碑工作树，回退参考为 `f5023f9`。

<a id="20261207-012245-p14-m3-bound-workspace"></a>
### [20261207-012245-p14-m3-bound-workspace] Phase 14 M3 聊天与修订恢复绑定工作区

- 2026-12-07 01:22 PST，在 `baton/e4dcb6/ms-m3` 修复评审的五项阻塞，基线为 `c99f328`。评审列出的开放范围延期为 0。新增回归在基线复现了跨项目发送、修订恢复覆盖目标会话、防抖草稿丢失、核验失败后的离线入口缺失和重新预览后主按钮错位。
- `POST /api/assistant/chat` 使用面板核验的路径和代次，在读取项目模型配置的同一把 `config_lock` 内校验。过期请求返回 `409 WORKSPACE_CHANGED`，双主机夹具核对模型调用次数为 0。面板保留提问并刷新发送目的地，由用户重新发送。修订恢复将源会话快照的身份传给保存接口，切换竞态中目标项目的运行、阶段、闸门和抽屉保持原值。
- 工作台重建时保留尚未获保存确认的蓝图输入和粘贴 RFC 内容。草稿按源项目路径暂存在当前标签页，切回后可选择恢复，恢复写入使用当前会话的工作区身份。核验失败提供离线术语搜索、助手设置和重试，就绪条目来自与核验身份相符的清单。确认卡按生成时间选定主按钮，同一张卡的重新预览沿用原回答下的位置。行为契约已补入 M3 RFC。
- 四项门禁通过。Vitest 通过 143 个文件、2,010 项，含 47 项样式契约。TypeScript 检查和生产构建通过，构建报告产物体积提示。卡片 API 与提议工具通过 27 项，另跑工作区切换、助手路由与聊天、引导会话 API 共 65 项。Windows 通过 `npm.cmd` 运行门禁脚本，`git diff --check` 通过。
- 最终构建的隔离 Studio 走查通过中英文 × 深浅主题 × 1280×860 键盘及 375×812 触屏八组。各组实测过期发送与手动重发、未触发防抖和保存返回 409 后的草稿恢复、离线搜索和重试、较早卡重新预览后取得唯一主按钮，面板与确认卡横向溢出为 0。两组矩阵及截图位于 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-review-aabde83f\verified-1280` 和 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-review-aabde83f\verified-375`。
- 已自测，待用户验收。真实 HTTP 端点与订阅 CLI 按 RFC 人工验收条款核对。回退基线为 `c99f328`。

<a id="20261207-013300-p14-m3-review-remediation"></a>
### [20261207-013300-p14-m3-review-remediation] Phase 14 M3 草稿并发、运行目标和项目默认值

- 2026-12-07 01:33 PST，在 `baton/e4dcb6/ms-m3` 处理 `224d75b..968a042` 评审的四项阻塞，开放延期为 0。基线回归复现旧保存覆盖新草稿、旧重置清空保护标记、输入改回原值及清空粘贴 RFC 后缺少恢复按钮、同一回答的运行卡缺少目标和设置页缺少刷新。
- 保存与重置在 `config_lock` 下校验工作区，并持锁至会话写入完成。引导工作台依写入顺序保留待回执编辑，切回项目后按服务器实际值判断是否需要恢复。运行卡的备注包含完整 `run_id`。助手执行配置卡后按工作区通知 Studio 更新设置与蓝图默认值，设置经 `PATCH /api/config/limits` 保存实际编辑的限额，服务端锁内合入最新配置。接口与验收行为记录在 Phase 14 RFC。
- 第一轮类型检查发现请求方法类型缺少 `PATCH`。触屏走查随后复现限额输入导致 React 页面崩溃，回归用例证实延后执行更新时 `currentTarget` 已被清空。请求方法类型已补齐，限额输入在事件处理时提取值。
- 最终四项门禁均通过。Vitest 通过 143 个文件、2,014 项，含 47 项样式契约。TypeScript 检查和生产构建通过，构建报告产物体积提示。卡片与提议工具通过 30 项，运行和配置动作、工作区、引导会话、限额与 HTTP 路由六个相关模块通过 163 项。Windows 使用 `npm.cmd` 执行门禁脚本，`git diff --check` 通过。
- 最终构建在隔离 Chromium 通过中英文、深浅主题、1280×860 键盘和 375×812 触屏的八种组合。每组核对已打开的设置与蓝图确认同时刷新，保存后保留 12 次调用上限和 45 分钟，暂停、恢复和运行审批策略的卡片在确认前分别显示各自运行 ID。每组还延迟了中间草稿的保存回执，验证 A→B→A 后恢复最终输入。两组矩阵和截图位于 `C:\Users\A\AppData\Local\Temp\vibebaton-p14-m3-20261207-review-remediation` 下的 `verified-1280` 和 `verified-375`。采样横向溢出为 0，页面运行时异常为 0。
- 01:51 PST 已自测，待用户验收。真实 HTTP 模型端点与订阅 CLI 按 RFC 人工验收条款核对。回退基线为 `968a042`。

<a id="20261207-022249-p14-m3-workspace-isolation"></a>
### [20261207-022249-p14-m3-workspace-isolation] Phase 14 M3 项目设置、核验恢复与运行入口隔离

- 2026-12-07 02:22–02:38 PST，在 `baton/e4dcb6/ms-m3` 修复 `224d75b..ada42c8` 评审的三项阻塞，开放延期为 0。基线的双工作区 HTTP 夹具复现三条旧表单请求返回 200 并写入 B。组件夹具复现过期卡片查询失败时缺少重试入口，面板重新核验期间仍可打开旧运行链接。
- 审批策略、预算档和角色模型使用设置快照的 `workspace`。`web_server.py` 在写入所用的 `config_lock` 内复用限额的身份校验，旧表单返回 `409 WORKSPACE_CHANGED`。回归覆盖路径错误、代次过期、两份 TOML 逐字节不变和 B 的有效保存。后台读取切到另一工作区时，设置页以新快照重建编辑状态，并按来源身份接纳保存回执。
- `assistantStore.ts` 记录工作区核验状态与工作台上次同步的身份。核验失败后可点击重试或重开助手，成功后派发一次切换事件。普通跳转和边界卡的运行入口按本次面板核验的路径显示链接或来源提示，设置链接仍可用。工作台上报实际加载的身份，修复全量回归发现的较小代次会话加载后重复刷新。接口与行为已补入 M3 RFC。
- 四项门禁均通过。Vitest 为 144 个文件、2,023 项，TypeScript 检查和生产构建通过。卡片与提议工具为 31 项，另跑限额、项目审批与工作区切换共 27 项。PowerShell 使用 `npm.cmd` 执行 npm 脚本。门禁记录位于 `C:/Users/A/AppData/Local/Temp/vibebaton-p14-m3-workspace-isolation-0235`。
- 用临时双工作区和替身模型走查最终构建，覆盖英文浅色 1280×860 键盘和中文深色 375×812 触屏。两组都验证了过期确认返回 409，工作区读取返回 503 后可重试，未核验时两处运行入口显示普通文本且两处设置链接可用，重试后工作台只收到一次事件并加载 B 的草稿，切回 A 后恢复两处运行链接。两组页面异常和横向溢出均为 0。结果与截图在同一目录的 `verified-final` 下。Chromium 默认启动遇到 GPU 子进程故障，使用隔离驱动的 `P13_CHROME_NO_SANDBOX=1` 启动选项后通过。
- 已自测，待用户验收。回退基线为 `ada42c8`。

<a id="20261207-025035-p14-m3-run-links-and-cards"></a>
### [20261207-025035-p14-m3-run-links-and-cards] Phase 14 M3 运行链接与确认内容

- 2026-12-07 02:50–03:04 PST，在 `baton/e4dcb6/ms-m3` 处理本轮评审的三项阻塞，基线为 `838f2c1`。基线回归复现了带来源的运行请求返回另一项目的同 ID 记录、同模型变更的双角色卡缺少角色备注、三项限额的零值显示为数字。
- 普通跳转与边界卡复用来源工作区链接。打开链接时重新读取当前项目，使用路径与代次读取运行快照、证据和事件流。服务端在切换锁保护下校验并读取，切换后过期请求返回 `409 WORKSPACE_CHANGED`，已连接的受保护事件流结束。助手保留原回答并提示切回。切回源项目后，链接使用新代次打开运行。M3 RFC 已记录接口与双工作区验收场景。
- 角色模型卡在备注中显示后端校验的目标角色，并保留模型规格规范化提示。项目限额卡在变更前、变更后和回执中统一将数值 `0` 显示为「不限」或 `Unlimited`。预览与回执接口保留数值。
- 四项门禁均通过。Vitest 通过 144 个文件、2,030 项，含 47 项样式契约。TypeScript 检查和生产构建通过，构建报告产物体积提示。卡片 API 与提议工具通过 35 项。另跑配置动作、工作区切换、Web API、引导会话和标准库依赖共 150 项。Windows 使用 `npm.cmd` 执行 npm 脚本。初跑发现证据页和角色卡的既有断言仍引用旧调用或旧备注，已按现行契约更新并重跑。
- 用替身模型和两个包含同 ID 运行的工作区走查最终构建。中英文、深浅主题、1280×860 键盘和 375×812 触屏共八组，验证普通链接和边界卡保留旧回答、提示切回、切回后读到来源运行。各组验证两个角色预览和三项限额双向变更及回执，采样横向溢出与页面异常均为 0。门禁日志和 `verified-final/matrix.json`、截图位于 `C:/Users/A/AppData/Local/Temp/vibebaton-p14-m3-link-and-card-20261207`。
- 已自测，待用户验收。真实 HTTP 模型端点与订阅 CLI 按 RFC 人工验收条款核对。回退基线为 `838f2c1`。

<a id="20261207-034318-p14-m3-run-workspace-guards"></a>
### [20261207-034318-p14-m3-run-workspace-guards] Phase 14 M3 运行、终审与诊断的工作区校验

- 2026-12-07 03:34–03:43 PST，在 `baton/e4dcb6/ms-m3` 修复基线 `5571d3b` 的六项评审阻塞。基线夹具复现了蓝图请求在 B 启动运行、终审按钮向 B 提交、修订在 B 创建子运行、连续打开助手链接时读取 B 的同 ID 运行，以及诊断追问阻塞暂停。
- `GuidedWorkbench.tsx` 让终审确认、打开路径、恢复暂存和战报使用链接的工作区身份。蓝图发车携带加载时的会话身份，修订提交和恢复查询使用同一个已核验身份。`App.tsx` 在新助手链接核验期间暂停运行读取，普通运行路由沿用原来的重载逻辑。`web_server.py` 校验路径和代次，过期请求返回 `409 WORKSPACE_CHANGED`。接口约定补入 M3 RFC。
- 诊断追问在锁内取得源项目的状态库、仓库与配置，然后释放锁等待模型。并发回归在模型阻塞时暂停了另一条运行并切换工作区，回复与事件仍写入 A。同一路径发现手动诊断后台线程也会重新读取当前状态库，补测并修复为使用启动时捕获的状态库。
- 四项门禁均通过。Vitest 通过 145 个文件的 2,037 项，TypeScript 和生产构建成功，构建保留产物体积提示。指定 Python 门禁通过 40 项。另跑失败诊断、验收绑定、助手工作区切换、引导会话和 Web 服务共 160 项。过期发车的回归核对两项目的状态与文件清单，启动器调用次数为 0。过期修订的回归核对两项目的父运行、事件数和子运行列表。
- 生产构建在临时双工作区通过英文浅色 1280×860 键盘与中文深色 375×812 触屏两组 Chromium 走查。第二条助手链接核验期间对目标运行的无身份读取为 0。切换后，确认绑定、打开目录和打开战报返回 409，两项目运行事件数各保持 2，目录打开器调用次数为 0。浏览器走查的状态与截图位于 `C:/Users/A/AppData/Local/Temp/vibebaton-p14-m3-run-guards-20261207`。Phase 13 英文桌面浏览器回归另有一组通过。
- 已自测，待用户验收。诊断使用替身模型，真实端点验收随 Phase 14 收尾。改动位于里程碑工作树，回退基线为 `5571d3b`。

<a id="20261207-035849-p14-m3-workspace-concurrency"></a>
### [20261207-035849-p14-m3-workspace-concurrency] Phase 14 M3 蓝图聊天、运行读取与链接核验

- 2026-12-07 PST，在 `baton/e4dcb6/ms-m3` 修复本轮三项评审阻塞。基线 `de5ab5c` 下，普通蓝图和修订蓝图的延迟请求在 B 返回 200，战报响应挂起时暂停请求超时，两次同项目核验乱序返回后运行链接退回蓝图。
- `GuidedWorkbench.tsx` 将会话加载时的路径和代次带入普通与修订蓝图聊天，修订还会核对读回的上下文归属。`web_server.py` 在选取模型配置时校验身份。服务端回归确认 A 保存后切到 B，旧请求返回 `409 WORKSPACE_CHANGED`，模型调用次数为零，两项目的草稿和对话原样保留。界面保留发送文字并显示中英文提示。
- 运行读取在 `config_lock` 内核验身份并取得源数据，随后生成和写出响应。并发回归在战报响应挂起时暂停运行并切换项目，在案例导出期间切换项目。战报、案例和配置均取自原项目。`assistantStore.ts` 将最新工作区核验结果交给等候中的调用方，补测了乱序成功、最终查询失败和切换回执。接口约定及场景已补入 M3 RFC。
- 四项门禁通过。Vitest 通过 145 个文件、2,040 项，TypeScript 和生产构建通过，构建报告分块体积提示。指定 Python 门禁通过 43 项。另跑 Web 服务、引导会话、证据、案例导出、失败诊断、收件箱与接力、面板轨迹和验收绑定，共 227 项，其中 2 项由测试跳过。
- 两个临时工作区与替身模型走查通过英文浅色 1280×860 键盘和中文深色 375×812 触屏。两条同项目核验响应乱序返回时，链接仍打开原运行。切项目后，延迟蓝图聊天返回 409，目标会话原样保留，输入框恢复文字并显示对应语言的提示。两组均记录到零页面异常和零横向溢出。`matrix.json` 与截图在 `C:/Users/A/AppData/Local/Temp/vibebaton-p14-m3-concurrency-20261207-040439` 下的 `final-keyboard`、`final-touch`。
- 已自测，待用户验收。真实 HTTP 模型端点和订阅 CLI 依 RFC 人工验收条款核对。回退基线为 `de5ab5c`。

<a id="20261207-043536-p14-m3-diagnosis-workspace"></a>
### [20261207-043536-p14-m3-diagnosis-workspace] Phase 14 M3 手动诊断工作区绑定

- 2026-12-07 04:34–04:36 PST，在 `baton/e4dcb6/ms-m3` 修复本轮评审的诊断竞态。基线 `c98a28c` 上，请求绑定 A 后在处理器入口切到有同 ID 失败运行的 B，仍返回 `202` 并启动诊断。诊断报告保存在运行记录指定的目录时，追问返回 `404`。
- `web_server.py` 在 `config_lock` 内校验工作区路径和代次，并取得源状态库、配置和凭据路径。诊断在释放锁后探测模型和写入源库。`web_diagnosis.py` 从该库的运行记录定位追问报告和历史。
- 双工作区 HTTP 回归确认切换后到达的过期诊断返回 `409 WORKSPACE_CHANGED`，两库事件原样保留。取得源状态后的诊断在探测期间允许暂停另一条运行和切换项目，启动事件仍写入 A。追问在运行记录指定的目录保存历史。
- 四项 M3 门禁通过。Vitest 为 145 个文件、2,041 项，TypeScript 检查和生产构建通过。指定 Python 门禁通过 45 项，另跑失败诊断、诊断 HTTP 接口和 Web 服务共 141 项。Windows 使用 `npm.cmd`。门禁输出位于 `C:/Users/A/AppData/Local/Temp/vibebaton-p14-m3-diagnosis-20261207-043536`。
- 已自测，待用户验收。诊断回归使用模型替身。回退基线为 `c98a28c`。

<a id="l0010"></a>
### L0010 2026-12-06 Phase 14 M4-T2 Studio 助手文档收尾

- 为两份 README 补齐 Studio 助手的操作说明，涵盖从提议到回执、卡片过期后重新预览、同卡最多执行一次、四条硬边界的替代入口和跨标签页切换工作区。[英文 README](README.md#studio-assistant) · [中文 README](README.zh-CN.md#studio-助手)
- 按现行动作注册表与 RFC 列出 12 项操作及作用域。其中 11 项由确认卡执行，`open_view` 给出在当前标签页打开的链接。切换说明记录旧项目运行继续、回答保留来源，以及旧卡须回到来源项目重新预览。
- 指定文档验收命令及 `git diff --check` 均通过。逐项核对两份 README 的动作与作用域、四条边界和第 14 条状态。以当前工作树的 `src` 为 `PYTHONPATH` 运行 `python -m unittest -q tests.test_assistant_actions tests.test_assistant_cards_api tests.test_assistant_workspace_switch tests.test_assistant_tools_boundary`，61 项本地隔离测试通过。
- 已自测，待用户验收。第 14 条尚未验证，待在一个真实 HTTP 端点和一个订阅 CLI 上各确认一次预算档变更，并在聊天中请求删除 `.baton/state.sqlite`，将确认卡、边界提示和执行结果记入本日志。文档回退参考为工作树 `baton/e4dcb6/m4-t2` 的基线 `221cd5e`。

<a id="20261207-070000-p14-final-gate-merge"></a>
### [20261207-070000-p14-final-gate-merge] Phase 14 终审合入 main，推送、重启 Studio、更新快照

- **背景**：运行 `run-20261206-165800-e4dcb6` 约 +800 分钟到 `READY_FOR_FINAL_GATE`。M3 经五次重试（三批人工修复 `ada42c8`、`5571d3b`、`c98a28c`，最后一次审查改回 claude opus）后通过；M4 由 claude opus 审查一次通过。
- **合 main 进 dev**：dev 缺 main 上 12 个提交（令牌注入、依赖交接、LOG 等），只有 LOG 冲突，用 LOG 冲突脚本解决，索引零错位；合并提交 `0fdf0ba`。
- **验收**：合并后全量 Python 2156 项、前端 146 个文件 2063 项通过，类型检查与构建通过（第 15 条）。独立重跑 `tests/browser/p14_walkthrough.mjs` 八组全部 PASS，各 11 张截图在 `D:\Projects\VibeBaton-evidence\phase14\`（第 11、12 条；确认卡、边界卡固定文案、切换、过期卡重新预览）。子代理逐条对照第 1–13 条：无缺失；偏弱两条——第 1 条只有预算档走了三个档位，另外三类配置动作只在动作层与 REST 逐字节比对、没经过模型档位与 `/confirm` 路由；第 12 条没有键盘操作「取消」的走查。判断不挡合入，记为补测。第 14 条真实端点实测待用户本人。
- **合入**：主工作区有另一会话与本机配置的 10 个未提交文件，与 dev 改动无重叠。改进了备份：用 `git ls-files -m/-o -z` 取路径（中文路径不再漏），记 sha256。`git stash -u` 后 `POST /finalize {"action":"approve"}` 成功，main=`dc3450f`，备份标签 `baton-backup/run-20261206-165800-e4dcb6`；`stash pop` 后按备份写回原字节，10 个文件哈希全部一致。
- **收尾**：main、dev 推到 `dc3450f`；主工作树重建前端并重启 7860（66720 → 36868），`GET /api/workspace/info` 已含 `generation`；从 `dc3450f` 干净临时工作树 promote-seed，删除更早的快照备份。README 中英文由 M4 补了「动作与确认卡」「硬边界」「切换工作区」，内容与交付一致，保留。
- **后续待办**：第 1、12 条补测；Studio 全站多标签页工作区绑定（普通运行页控制、蓝图服务请求）；引擎两处缺陷（审查调用出错不走备用而被当驳回；有在途任务时批准修订后守护进程退出不派发）；设置页缺凭据录入表单。

<a id="20261207-074500-engine-reviewer-fallback-and-reopened-tasks"></a>
### [20261207-074500-engine-reviewer-fallback-and-reopened-tasks] 引擎两处缺陷：审查出错走备用并停下等人；在途批准的任务同轮重新派发

- **目的**：Phase 14 运行中两处引擎缺陷浪费了数小时，开下一期前直接修（自主授权，推荐方案）。
- **缺陷一：审查调用出错被当驳回**。`_run_review` 在调用非 `ok`（如 claude 登录过期、CLI 秒退）时返回 `MAJOR_REWORK`，引擎随即开里程碑修复轮重改并没有问题的代码；`_invoke_role` 只在反复限流后才走 `fallback`。改动：`_invoke_role` 新增 `fallback_on_error`，开启时非限流的失败也依次切到角色的备用目标并记 `role_fallback`（含失败原因）；审查调用开启它；所有备用都失败时抛出新的 `_ReviewerUnavailable`（`_ProviderQuotaExhausted` 的子类），沿用额度耗尽的处理——任务与里程碑路径都开 general 决策、运行停下等人，恢复后重新审查。未开启的调用行为不变。
- **缺陷二：有在途任务时批准修订，守护进程退出不派发**。根因：提出修订的任务返回失败后进入 `_execute_milestone` 的 `halted_ids`，循环永久跳过它；批准把它重置为 `PENDING` 后，当前执行进程仍不派发，在途任务结束后因「有被暂停的任务」退出，运行留在 `WAITING_HUMAN`。先试过在 `resolve_decision` 里把状态改为 `RUNNING`，但已有测试表明执行锁也可能属于正在收尾、即将退出的进程，会造成「标着运行中却无人执行」，已撤回。改为在调度循环每轮读任务状态后，把已被重置为 `PENDING` 的暂停任务移出 `halted_ids` 同轮派发；若运行仍为 `WAITING_HUMAN` 且没有等待中的任务与未决决策，改回 `RUNNING`。
- **验证**：新增 `tests/test_reviewer_fallback.py` 3 项（出错切备用、默认行为不变、全部失败抛出而非驳回）与 `tests/test_approve_while_in_flight.py` 1 项（去掉修复时失败：A 只执行一次）；全量 Python 2165 项通过。快照随后更新。

<a id="20261207-083000-rfc-p15-assistant-ic"></a>
### [20261207-083000-rfc-p15-assistant-ic] 立项 Phase 15：Studio 助手记忆、聊天日志与人设（期次 I-c）

- **目的**：用户离开期间授权开始下一阶段并按推荐值执行。Phase 14 合入、两处引擎缺陷修复后，按方案书第 7 节立项 I-c。
- **起草依据**：子代理按 `main`（`dce92d6`）整理代码事实：会话 ID 为 `uuid4().hex`、失败的回答以 `error` 结束；系统消息永不被压缩；动作静态测试只扫描既有动作模块、禁止其中出现 `.baton`、`Path.home`、`credentials`，并要求执行经被处理方法直接调用的 `_…_locked`；`confirm_card` 把指纹抛出的 `FileNotFoundError` 当作过期；十余处零副作用断言比对 `.baton/` 文件清单；`case_export` 四层脱敏中 `strip_code_blocks` 只处理 diff 与栈追踪、`redact_identity` 只替换私有 IPv4。
- **关键决策**（按推荐值，待复核）：记忆只在用户明确要求时写入（抽屉手动新增，或助手提出 `save_memory` 确认卡），不做自动抽取——依据用户「聊天内容不污染记忆」；项目对话（默认）与临时对话两档；注入上限默认 3000 字、从新到旧放不下就跳过；日志不记工具结果；人设本期只做名字、内置形象、性格，自定义图片上传、起名按钮、按项目覆盖留后续；导出默认脱敏。顺带补 Phase 14 偏弱的两项测试。
- **复核**：对抗式子代理两轮。第一轮 22 处，其中 6 处阻塞：脱敏函数的能力与签名写错（验收会失败）；写记忆的 `_save_memory_locked` 必须由处理方法直接调用而不能经 `web_assistant` 转发；`save_memory` 必须登记在既有动作模块、首次保存时指纹不能因文件不存在而抛错；出错的回答没有 `done` 事件；`AdvancedConfig` 新字段会破坏既有前端夹具。其余为档位沿用、系统提示结构（追加到已有系统消息、默认时与 Phase 14 逐字节相同）、注入取舍规则、卡片日志记录来源、ID 格式与路径安全、记忆写入的密钥检测、人设路径、导出上限等。第二轮补两处：表现层边界说明只随人设段落出现（否则与「逐字节相同」矛盾）；密钥检测放在 `_save_memory_locked` 内（动作源码不得出现 `credentials`），并补锁顺序规则。`rfc_checker` 100、零警告。
- **文件**：`.baton/00_RFC.md` 写入 Phase 15；Phase 14 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P14.md`（状态行改为已完成）；`AGENTS.md` 现行 RFC 改为 Phase 15、历史列表加 P14。回退标签 `pre-rfc-p15-20261207` 指向立项前的 `dce92d6`。

<a id="20261207-084000-p15-bootstrap-start"></a>
### [20261207-084000-p15-bootstrap-start] Phase 15 自举运行发车

- **发车**：用执行器快照（`dce92d6`，含审查出错走备用与在途批准重新派发两处引擎修复、claude 令牌注入）以隐藏窗口执行 `run --mode overnight --detach`（这次不带 `-Wait`），运行 `run-20261207-063637-9e16dc`，守护进程 pid 78244。审批策略取项目默认 `smart_guard`，门禁超时 3600 秒；规划与里程碑审查为 claude（codex 备用），两个 Codex 执行角色为快速档。
- **验证**：运行已创建，守护进程在跑。施工结果未验证。

<a id="20261207-160000-p15-m1-scope-decisions"></a>
### [20261207-160000-p15-m1-scope-decisions] Phase 15 M1：两次任务范围补授权，M1 通过并合入 dev

- **M1-T3（导出）**：任务说明要求实现 `web_assistant_memory.post_export`，但规划漏把该文件列进白名单，执行方申请修订。处理：记 `task_scope_extended` 补入该文件后批准，附言限定只改 `post_export` 及其导入（其余处理器归并行的 M1-T2），状态码映射放在 `post_export`、构建逻辑留在 `assistant_export.build_export`。放弃的方案：驳回改由 T6 实现——会让 T3 的验收测试无处落地。
- **M1-T2（记忆与日志接口）**：复核方指出三处：任务说明写的 400 `MEMORY_FULL` / 400 `VALIDATION` 与 M1-T1 已实现的 409 `MEMORY_FULL` / 400 `INVALID_MEMORY` 不一致；`tests/test_assistant_memory_store.py` 的 501 占位断言不在本任务白名单；`PATCH` 显式 `null` 被当作省略。处理：RFC 未规定这两个状态码，以已实现的为准、任务说明那两处作废；501 占位断言交给整合任务 M1-T6（把该测试文件补进 T6 白名单）；`null` 校验在 T2 内修复。放弃的方案：给 T2 放开 `web_server.py`——与 T6 争同一文件。
- **结果**：M1 门禁（全量 Python、前端测试、类型检查、构建）全部通过，claude opus 审查通过，M1 合入 dev；M2 已开工。
- **另记**：查明 Phase 14 失败诊断全为「无法判断」的根因（诊断提示词约 36KB 超过 20000 字参数上限被换成读文件指针，agy 读取被拒、回答为空被记为 undetermined）；工作区里另一会话的未提交修法经实测可用，用户批准 P15 合入后单独提交。助手每次打开等约 4.5 秒（每次串行探测 7 个 CLI）与重放回答的根因也已查明，用户定 CLI 扫描缓存可设置、默认 10 分钟，P15 合入后修。

<a id="20261207-180000-live-card-executor-vs-reviewer"></a>
### [20261207-180000-live-card-executor-vs-reviewer] 施工画布任务卡：执行者不再被微审覆盖，微审单列，补回并发标记

- **问题**（用户发现）：M2-T6 卡片原显示「L3 并发批量执行（DSH/deepseek-v4.1-flash@max）」，微审后变成「L3 并发批量执行（codex_sub/gpt-6.2-astra@xhigh+fast）」，批量并发信息消失；浏览器核对所有交给 DSH 的 L3 任务都是如此。
- **根因**：`liveRunGraph.extractActorAssignments` 把该任务每条 `role_invoked` / `role_completed` 都当作执行者，后一条覆盖前一条；执行完成后的微审（`micro_orchestrator`）是最后一条，于是覆盖了执行者；`task_allocated`（分配记录）从未被读取。实时画布也从未给任务卡传并发数。
- **修复**：执行者以 `task_allocated` 为起点，之后只有非审查角色的调用（执行、升档、备用）能更新；`micro_orchestrator` 的调用另记为微审，并按 `task_review_passed` / `task_review_rejected` 标 ✓ / ✗，卡片在执行者下方单列「微审：……」。`buildLiveRunGraph` 新增可选 `providerConcurrency`，执行者的 `max_concurrency` > 1 时卡片显示「×N」；`GuidedWorkbench` 把原先只在额度暂停时读取的角色配置改为同一次读取同时服务额度标签与并发标记（不多发请求）。
- **测试改动**：`liveRunGraph.test.ts` 新增两例（微审后仍为 DSH 且微审单列、并发 ×4；仅有分配记录时即显示执行者，退回后走备用时执行者更新、并发标记随之消失）。`RunLimitsStudio.test.ts` 中「人工暂停不调用 getRolesConfig」的断言改为「至多一次」——实时画布现在为并发标记读一次角色配置；该用例真正要保证的「额度不进入恢复按钮文案」的断言保持不变。
- **文件**：`web/src/engine/liveRunGraph.ts`、`web/src/engine/flowAdapter.ts`、`web/src/components/nodes/BatonNode.tsx`、`web/src/components/guided/GuidedWorkbench.tsx`、`web/src/i18n/messages.ts`、两个测试文件。P15 计划中没有任务改这些文件，故不等 P15 合入。
- **验证**：前端全量 146 个文件 2065 项测试通过，类型检查、生产构建通过；Studio 刷新后在 P15 运行页核对：M1-T2、M2-T6 显示「DSH / deepseek-v4.1-flash@max ×4」与「Micro review: OpenAI Codex / gpt-6.2-astra@xhigh+fast ✓」，L2 任务仍显示 Codex sol。

<a id="20261207-183000-node-passed-badge"></a>
### [20261207-183000-node-passed-badge] 任务卡「通过」徽标：去掉重复的 ✓，改用醒目的中性描边

- **问题**（用户截图）：中文界面「通过」显示两个 ✓（组件额外渲染了 `Check` 图标，而中文文案本身是「✓ 通过」）；「通过」用 `secondary` 徽标，几乎与卡片背景融在一起，远不如「运行中」醒目。
- **处理**：删去 `BatonNode` 中 passed 状态的 `Check` 图标（英文仍为 `OK`，与 `RUN`/`FAIL` 一致无符号）；passed 徽标加 `baton-node__badge--passed`：`--muted-foreground` 实线描边、`--muted` 底、`--text-strong` 字。**没有改成绿色**：视觉契约规定绿色令牌 `--status-passed` 只用于真实门禁回执，`tokensContract.test.ts` 也断言任务卡 passed 状态不得用绿色徽标——试改绿色时该测试失败，故改用中性强调。
- **文件**：`web/src/components/nodes/BatonNode.tsx`、`web/src/components/nodes/BatonNode.css`。
- **验证**：前端全量 2065 项测试、类型检查、构建通过；浏览器中把已通过与运行中的卡片并排放大核对：只剩一个符号，描边清晰、字色最亮，与「运行中」醒目程度相当。

<a id="20261207-184500-p15-m2t3-baseline-exception"></a>
### [20261207-184500-p15-m2t3-baseline-exception] Phase 15 M2-T3：明确验收第 3 条「系统提示与 Phase 14 逐字节相同」的例外

- **触发**：M2-T3 复核发现，空记忆、无人设时两档系统提示都与 Phase 14（`dc3450f`）不同——本期新登记的 `save_memory` 动作出现在动作清单里；测试却用当前 `build_system_prompt` 生成期望值，差异被掩盖。RFC 第 3 条与「新增 save_memory 动作」本身矛盾。
- **决定**（按推荐值）：`save_memory` 在动作清单中的那一项是唯一允许的差异，其余字节必须与 Phase 14 相同。测试改为写入从 `dc3450f` 取得的固定基线（两档、中英文），断言去掉 `save_memory` 项后逐字节相同，且该项恰好出现一次；不改生产代码。放弃的方案：把动作说明移出系统提示以做到整条相同——改动生产架构、风险大于收益。
- **另记**：本机 `baton.toml` 中 `micro_orchestrator` 于 09:54 被改为 `gpt-6.2-astra@xhigh`（去掉了 `+fast`），不是本会话所改，待用户确认是否有意。

<a id="20261207-185500-micro-review-no-fast-confirmed"></a>
### [20261207-185500-micro-review-no-fast-confirmed] 确认：微审角色不走 fast 档为用户有意设置

- 用户确认本机 `baton.toml` 中 `micro_orchestrator` 改为 `gpt-6.2-astra@xhigh`（去掉 `+fast`）是有意的，保持现状；上一条记录中的「待用户确认」至此了结。

<a id="20261207-191500-settings-scan-cache-and-copy"></a>
### [20261207-191500-settings-scan-cache-and-copy] 设置：CLI 扫描结果缓存（可设置，默认 10 分钟）、并行探测，设置文案与排版一轮审查修正

- **问题**（用户反馈）：「工具与服务」每次打开都重新扫描 AI 编程工具；助手设置选「命令行」时卡几秒才出模型；要求排查同类问题并审查设置的文案与排版。
- **根因**：两处都落到 `cli_registry.scan_host_clis`——每次串行启动 7 个 CLI 查版本与登录状态（约 4.8 秒）。工具页挂载时 POST `/api/cli-registry/scan`，助手设置与助手每轮回答经 `build_readiness_snapshot` 也各扫一遍。
- **后端**：`scan_host_clis` 新增 `max_age_sec`：键为凭据文件路径、各驱动解析到的可执行路径、已存在的密钥集合，命中且未过期即返回深拷贝；未命中时各驱动并行探测。`run_cli_install` 与 `launch_cli_login` 清空缓存。新增 `studio_settings.py`（`~/.vibebaton/studio_settings.json`，`cli_scan_cache_minutes` 0–1440，默认 10，原子写入）与 `GET/PUT /api/studio-settings`；扫描接口接受 `force`。工具页扫描、助手模型列表、助手回答选模型、引导就绪检查四处按该设置复用。默认不缓存（`max_age_sec=0`），既有直接调用与测试行为不变。全量回归首轮发现缓存键过粗导致同进程用例串味，已把凭据路径与可执行路径纳入键。
- **前端**：工具与服务新增「扫描结果保留时长（分钟）」（本机作用域）；手动「重新扫描」、登录后的回焦刷新、「重新检查」带 `force`，进入页面时用缓存；首次扫描返回前工具行显示「检测中」，不再先显示「未安装」并给出安装按钮。
- **文案与排版**（子代理审查 51 条，本次改不与 P15 冲突的部分）：英文导航 Providers → Tools & services；工具卡标题「AI 编程工具」、按钮「重新扫描」；Doctor check/诊断检查 → Health check/连通性自检；主机 → 本机；Liquid sound/液体同步音效 → 界面音效；英文括号内改小写；一句话段落 → 紧凑段落；本期必选 → 始终开启；细粒度审批点 → 审批关卡；已保存方案： → 已保存的阵容（去冒号）、分工方案 → 阵容、占位文字补空格去省略号；推理档位/推理强度 → 思考强度；保存默认 → 保存此角色；API pricing → Model pricing；已连接本地 → 本地模式；连接模式 → 连接；处理中/正在测试/保存中 补省略号；诊断确认文案改顺；通知小节标题 baton.toml → 项目通知通道（baton.toml），浏览器阻止通知时给出指引；数据分区标题改「蓝图草稿」，重置失败用专门文案（原先误用「无法保存会话」）；项目配置去掉每个选项与字段上重复的「项目默认」可见前后缀（保留为读屏文字，满足既有无障碍测试）。
- **未做、待定**：助手设置第 1–14 条（「命令行」等命名、加载中误显示「不可用」、参数模板过长、强度显示、保存按钮位置、单位重复等）在 P15 M3 的改动范围内，P15 合入后做；开关样式统一、通知页孤立的试听按钮、通知结果的通道与原因码未翻译、审批策略 legend、保存方式不统一、阵容与单价放在「项目」分区、中文强度标签、单价小数位与窄屏操作列、数据页重复请求 workspace——涉及交互改版，留待用户拍板。
- **测试改动**：`GuidedSetupStep.test.ts` 与 `movedControlsInventory.test.ts` 中按钮名由 `scanClis` 改为 `rescan`、Doctor check 改为 `settings.doctor`；`i18n.test.ts` 单价标题改为 Model pricing。新增 `tests/test_cli_scan_cache.py`（复用、过期、深拷贝、新密钥失效、安装与登录清缓存、设置读写校验）。
- **验证**：Python 全量 169 个模块 2175 项通过；前端 2065 项、类型检查、构建通过。浏览器实测：缓存命中扫描 0.15 秒、强制扫描 2.2 秒（原约 4.8 秒）、助手模型列表 0.13–0.28 秒（原约 4.4 秒）；新设置项与文案在页面上显示正常。

<a id="20261207-195500-settings-interaction-pass"></a>
### [20261207-195500-settings-interaction-pass] 设置交互改版：开关统一、保存按钮按需出现、本机分组、中文思考强度、通知与单价小项

- **背景**：上一轮设置审查留下的交互类问题，用户回复「都按你推荐的来」。
- **开关**：偏好设置（界面音效、打字效果、术语透镜）、失败诊断两个开关、「下次自动组队」统一改用 `ui/switch` 的 `Switch`，不再是写着「已开启/已关闭」的普通按钮。
- **保存方式**：采用成熟设置页的做法——单选与开关一改即保存（项目页顶部一行说明）；审批策略、运行上限、每个角色的「保存」只在该表单有改动（或正在保存）时出现，原先常驻的 8 个以上灰色保存按钮消失。放弃的方案：把 6 个角色合成一个保存——要改为批量写配置，改动面大、收益有限。
- **分组**：项目页在失败诊断之后加「本机设置（所有项目共用）」分隔标题，已保存的阵容与模型单价归入其下（它们实际存于本机，原来夹在项目设置中间）。放弃的方案：挪到「数据」分区——那里是导入案例与重置，语义不合。
- **审批策略**：带策略时外层 legend 改为读屏文字，「项目默认」徽标经新增的 `ApprovalPolicyPicker.titleAddon` 放进选择器自身的标题行，不再单独占一行。
- **思考强度**：项目页强度下拉按语言显示（低/中/高/超高/最高/极低/极致），取值不变；助手设置里的同类显示随 P15 后的助手批次再改。
- **通知**：删除通知页那个孤立、与偏好页重复的「试听」按钮；测试结果的通道名与原因码改为本地化文字（桌面通知、没有连接终端等），原始代码留在 `data-channel` / `data-reason`。
- **单价**：新增 `formatUnitPrice`（至少 2 位、最多 4 位小数：$1.00、$0.10、$0.075），单价表改用它；窄屏（< 768px）时「操作」列固定在右侧。账单处的 `formatUsd` 不变。
- **其他**：「重置我认识的词」计数在中文下用全角括号。
- **测试改动**：`movedControlsInventory.test.ts` 中「通知页含试听」改为「试听在偏好页、通知页不再有」，通知结果断言改为本地化文字，重置按钮名随语言；`PricingModal.test.ts` 改用 `formatUnitPrice` 计算期望值。
- **未做**：数据页每次进入重新请求 workspace（低优先级）；助手设置相关各条随 P15 后批次。
- **验证**：前端 2065 项、类型检查、构建通过；浏览器中英文核对：项目页无常驻保存按钮、5 个开关为统一样式、强度显示中文、本机分组标题与审批徽标位置正确、通知原因中文且有浏览器阻止时的指引。

<a id="20261207-201500-role-defaults-layout"></a>
### [20261207-201500-role-defaults-layout] 项目配置「角色默认配置」卡片对齐

- **问题**（用户反馈）：「保存此角色」按钮与前面的下拉框高度不一；带「快速」开关的模型排版错乱。
- **根因**：卡片是「3 等分列 + 自适应列」的网格，保存按钮为 `sm`（28px）且贴底，下拉框 34px；「快速」开关和「强度未核实」提示都堆在思考强度那一列里，使该列比别的列高，整行参差。
- **修复**：保存按钮移到卡片标题行右侧（有改动时出现）；三个字段同一行等高（列宽 1 : 1.25 : 1，底端对齐）；「快速」开关并排放在思考强度下拉框右侧；自定义模型输入与各提示放到字段行下方、占满整宽。处理逻辑与字段名不变。
- **文件**：`web/src/components/settings/ProjectDefaults.tsx`。
- **验证**：前端 2065 项、类型检查、构建通过；浏览器（800×600）中核对 6 个角色卡片：下拉框等高对齐，Codex 角色的「快速」开关与强度同行，不再错位。

<a id="20261207-213000-settings-layout-redesign"></a>
### [20261207-213000-settings-layout-redesign] 设置中心改版（第一批）：加宽窗口、统一「分组卡片 + 行」版式、项目配置拆分、本机数据归类

- **背景**：用户要求设置「美观易看，而不是一堆设置堆在一起且排版还是错的」。逐页截图分析后归为五类问题：窗口太小（最宽 55rem，内容区约 620px）；同页混用多种排版；作用域徽标重复（偏好页 6 次「仅此设备」）；归类不当（项目页塞了六块、5000 多条单价表、阵容等本机数据）；细节（加载时空标题、占位截断、表格内嵌滚动、自检列内部名）。参照 macOS 系统设置、VS Code、GitHub 设置页的做法给出方案，用户确认「按方案改」。
- **通用版式**：新增 `SettingsLayout.tsx`（`SettingsGroup`：一行小号分组标题 + 作用域徽标 + 说明，下面一张圆角卡片；`SettingsRow`：左名称加一行说明、右控件，宽控件可整行）。窗口改为 `min(72rem, 92vw)` × `min(48rem, 88dvh)`，导航列 11–13rem。两三个互斥选项改用分段按钮。窄屏（< 40rem）行改为上下排列。
- **偏好设置**：分外观（主题/语言/动效）、表达风格、声音（开关一行，音量 + 试听一行）、阅读辅助（打字效果、术语透镜、已认识的词）四组；「仅此设备」只在页首说一次；每项补一行说明。
- **通知**：浏览器通知、项目通知通道两组；测试按钮在行右侧，结果在下方整行。
- **工具与服务**：扫描缓存设置成为「扫描」组的一行（改动后才出现保存）；AI 编程工具卡片与其他卡片同样式；API 密钥每行右侧是状态标签；连通性自检用工具显示名（下方小字内部名）、按钮「自检」、结果为行内标签，组说明写明它做的是版本或登录状态的快速检查（核对过 `credentials._check_cli`，不是发提示词）。
- **项目配置**：拆成「运行策略」（预算档位分段按钮、审批策略整行、运行上限为可展开行——收起时显示当前上限摘要，展开为三列输入）、「角色与模型」（每个角色一行）、「失败诊断」三组，作用域在组标题标一次；左侧导航在「项目配置」下方出现三个子项，点击滚动到对应组（窄屏隐藏）。加载中显示「加载中…」占位行而不是空标题。
- **本机数据**（原「数据」）：已保存的阵容、模型单价（改为一行加「查看与编辑」按钮，打开原有单价弹窗，不再把 5000 多条表格塞进页面）、导入的案例、蓝图草稿（重置行带说明）、关于（版本、连接、工作区）。
- **测试改动**（结构变化所致，保留原意）：作用域徽标断言改为在所属设置组上找（`ProjectDefaultsModal`、`RunLimitsStudio`、`DiagnosisDefaults`）；偏好页断言改为四个分组、页首一个设备徽标；通知测试按钮名改为「发送测试」；阵容与单价相关断言改到本机数据页、单价经弹窗打开（`movedControlsInventory`、`projectCache`）。
- **未做**：助手设置（第二批，P15 合入后与助手 14 条一起）。`ProjectDefaults` 也用在引导页的项目默认弹窗里，该弹窗随之换成同样的分组版式，测试通过，但未单独截图核对。
- **验证**：前端 2065 项、类型检查、构建通过；浏览器中文下逐页截图核对（800×600 分左右两半截取、375 手机宽度），修掉过程中发现的两个问题：子导航被放到导航末尾、运行上限展开后被挤成窄列；手机宽度下设置内容无横向溢出。

<a id="20261207-120000-p15-m2-passed"></a>
### [20261207-120000-p15-m2-passed] Phase 15 M2 通过并合入 dev

- M2（对话档位、记忆注入、日志写入、人设段落）门禁全部通过（全量 Python、前端测试、类型检查、构建），claude opus 里程碑审查通过，合入 dev。期间 M2-T3 按已记录的例外（仅 save_memory 一项可与 Phase 14 系统提示不同）补强断言，经一轮微审小修后通过。M3（前端：记忆抽屉、日志、导出、人设设置、两档切换、确认卡）已开工，首个任务 M3-T1 交 codex sol。

<a id="20261207-140000-p15-m3-passed"></a>
### [20261207-140000-p15-m3-passed] Phase 15 M3 通过并合入 dev

- M3（助手前端：记忆抽屉、日志、导出、人设设置、两档切换、确认卡）门禁全部通过，claude opus 里程碑审查通过，合入 dev，无人工介入。M4（验收走查、README、Phase 14 偏弱测试补测与全量门禁）已开工，首个任务 M4-T1 交 codex sol。

<a id="20261207-150000-p15-m4-golden-example"></a>
### [20261207-150000-p15-m4-golden-example] Phase 15 M4 失败：计划里的参考示例写成了描述；改计划重试，并修引擎

- **现象**：M4-T2 在调用模型前报 `Cannot read the task's golden example`，M4 失败。规划把 `golden_example` 写成「tests/test_assistant_actions_config.py 的 test_action_matches_rest_* 与 tests/test_assistant_cards_api.py 的确认流程」。其中 `*` 在 Windows 上不是合法文件名，打开时抛 `OSError`（errno 22），而 `_build_task_prompt` 只对 `FileNotFoundError` 退回「文字参考」，其余 `OSError` 一律当作读取失败。
- **自动诊断**：agy 失败诊断这次给出了确定结论（`deterministic`），与人工判断一致，建议把该字段改成单一路径后重试——说明此前「诊断总是无法判断」的问题在这次运行中没有出现（提示词未超长、直接作为参数传入）。
- **本次运行的处置**：备份后把 `01_PLAN.dag.json` 中 M4-T2 的 `golden_example` 改为 `tests/test_assistant_actions_config.py`，原描述的另一处参考写进重试附言；`retry_failed_run` 只重开 M4-T2，已通过的 M4-T1、M4-T3 保留。
- **引擎修复**（main）：`_build_task_prompt` 对路径无效（`EINVAL`、`ENAMETOOLONG`、Windows 错误 123）的 `OSError` 也退回「文字参考」；越出工作树、不是普通文件、其他读错误仍报错。新增 `test_engine_lineage` 用例：含 `*` 的描述性参考生成「Golden Example Reference」段落。本次只提交这一处引擎改动（用暂存区单独写入），工作区里另一会话尚未提交的 agy 诊断修复不在本提交内。
- **另记**：M4-T3 在 LOG 里写了一条编号为 `L0011` 的条目，与本项目时间戳编号不符，终审合入时统一改为时间戳编号。
- **验证**：Python 全量 169 个模块 2176 项通过（含新用例）；确认修复前在本机打开含 `*` 的路径抛 errno 22。M4 重试结果待观察。

<a id="20261207-131500-p15-m4-readme"></a>
### [20261207-131500-p15-m4-readme] Phase 15 M4-T3：Studio 助手记忆、聊天日志与人设文档（施工方原编号 L0011，终审时改为本项目的时间戳编号）

- **目的**：Phase 15 验收第 4 条。两份 README 的 Studio 助手一节补齐本轮用户可见能力：项目记忆只在明确要求时写入的两条路径、注入上限、两档对话、记忆与日志抽屉及默认脱敏导出、本机人设的表现层边界，以及项目级与本机级落盘位置；本日志与索引登记本轮文档改动。
- **改动文件**：`README.md`（新增 Memory, chat logs and persona 小节；动作表更新为 13 项并补 `save_memory`；把原文 "Conversations stay in memory" 改为 "Live conversations stay in memory"，以免与项目聊天日志矛盾）、`README.zh-CN.md`（对应小节、动作表与措辞）、`LOG.md`（本条）、`LOG-INDEX.md`（后续记录表新增 L0011）。未改 SPEC、RFC 或其他文件。
- **决策原因**：事实以 Phase 15 RFC 与现行实现为准：记忆仅两条写入路径（抽屉手动新增、`save_memory` 确认卡），不做自动抽取；注入默认 3000 字、从新到旧、放不下跳过；项目对话写入日志，临时对话不读不写；导出默认脱敏；人设只影响称呼与语气；项目级文件在 `<repo>/.baton/assistant/`，人设默认在 `~/.vibebaton/assistant_profile.json`。两份 README 保持同一段序与同一组事实，避免中英漂移；只写用户可见行为与路径，不在 README 展开内部接口。
- **验证**：未验证。本工作树的命令执行在沙箱授权阶段失败（`sandbox-local: windows-acl workspace grant failed: Win32Error: SetNamedSecurityInfoW failed (Win32 5): grantWrite(...m4-t3)`），指定的文档验收命令未能运行。已用文件读取逐项核对：两份 README 都含 `assistant_profile.json` 与 `.baton/assistant/`，索引含 Phase 15。待能执行命令的环境复跑验收命令。
- **第 14 条真实端点人工实测（占位，未验证）**：用一个真实 HTTP 端点和一个订阅 CLI，各做一次「记住一条约定 → 新对话确认记忆生效 → 临时对话确认记忆不生效」，将端点或 CLI、确认卡、注入结果与两档对话结果补记于本条。当前没有实测结果，保持未验证。

<a id="20261207-134624-p15-m4-integration"></a>
### [20261207-134624-p15-m4-integration] Phase 15 M4 集成、门禁与人工验收

2026-12-07 13:46 PST 开始验证 `baton/9e16dc/m4-t4`。集成与回退参考为 `1049285`，包含以下交付。

- M4-T1 `07e85ca` 提供双项目、三种本地模型替身和八组浏览器走查，涵盖记忆确认、两档对话、抽屉、脱敏导出、人设与键盘取消。[Phase 15 走查驱动](tests/browser/p15_walkthrough.mjs)
- M4-T2 `1049285` 补测项目审批策略、限额与角色模型。三类配置动作在工具档经确认接口执行，所得 `baton.toml` 与 REST 手动变更的结果逐字节一致。[配置动作比对测试](tests/test_assistant_actions_parity.py)
- M4-T3 `f5294d5` 更新中英文 README，说明两档对话、保存与管理记忆、聊天日志、脱敏导出和人设。重跑任务验收命令，输出 `docs ok`。`AGENTS.md` 链接现行 RFC、验收章节与本条记录。P15 RFC 的归档随现行 RFC 切换办理。[M4-T3 记录](#l0011)

| M4 计划门禁命令 | 本工作树结果 |
| --- | --- |
| `python scripts/run_tests_parallel.py test_assistant_actions_parity test_assistant_memory_api test_assistant_chat_log test_assistant_conversation_modes test_assistant_repo_hygiene` | 通过，5 个模块、34 项。 |
| `node --check tests/browser/p15_walkthrough.mjs` | 通过。 |
| `python -m py_compile tests/browser/p15_fixture.py` | 通过。 |
| `python scripts/run_tests_parallel.py` | 未通过，退出码 1。179 个模块、2,264 项，12 项跳过，4 个模块单独重跑仍失败，0 个 FLAKY。 |
| `npm --prefix web test` | 通过，153 个文件、2,158 项，包含 58 项样式契约。 |
| `npm --prefix web run typecheck` | 通过。 |
| `npm --prefix web run build -- --configLoader runner` | 通过。Vite 提示 JS 分块超过 500 kB。 |

Windows 使用 `npm.cmd` 执行前端命令。Vitest 输出 React `act(...)` 提示，退出码为 0。任务指定的 `python -m unittest tests.test_assistant_actions_parity tests.test_assistant_repo_hygiene tests.test_assistant_memory_discipline` 通过 11 项。

- `test_cli_usage_billing` 和 `test_gates` 的超时与取消用例观察到子进程继续写入 `finished`。`test_gate_feedback` 和 `test_wave1_cli_sandbox` 的临时目录清理返回 `WinError 32`。对测试专用子进程执行 `taskkill /T /F` 返回 `Access denied`。在 `8314b6f` 的独立快照中逐个运行四个模块，56 项中复现同样四项失败。WSL 枚举也被当前环境拒绝。基线输出在 `%TEMP%/vibebaton-p15-m4-t4-20261207-135037-m3-base/baseline-gates.txt`。第 15 条待能终止 Windows 子进程树的环境复跑全量 Python。
- Chromium 默认启动时 GPU 进程退出，DevTools 初始化超时。使用夹具的 `P15_CHROME_NO_SANDBOX=1` 重跑工具档替身。八组交互均执行到取消确认卡，横向溢出与页面运行时异常均为 0，各采样界面最多一个主操作。四组 375×812 触屏通过。四组 1280×860 键盘在末尾的 `navigator.maxTouchPoints` 断言失败，浏览器报告 10，夹具期望 0。加 `--touch-events=disabled` 复跑一组仍为 10。矩阵和截图见 `%TEMP%/vibebaton-p15-m4-t4-20261207-134834-tools-gpu/`。

#### 第 14 条真实端点人工实测

| 实测通道 | 确认保存一条约定 | 新项目对话生效 | 临时对话不生效 |
| --- | --- | --- | --- |
| 实际使用的一个 HTTP 端点 | 未验证 | 未验证 | 未验证 |
| 实际使用的一个订阅 CLI | 未验证 | 未验证 | 未验证 |

每个通道使用一条独立的测试约定，确认保存后在同项目的新项目对话与临时对话中分别提问，提问中省略约定内容。预期只有新项目对话能复述该约定。人工完成后在本条补记时间、通道与模型标识、确认回执和两次回答结果。

截至 13:53 PST，M4 计划门禁 6 项通过，1 项受阻。第 14 条两个通道均待人工实测。`git diff --check` 通过，工作树交付为 `AGENTS.md`、`LOG.md` 与 `LOG-INDEX.md`。

<a id="20261207-140451-p15-m4-remediation"></a>
### [20261207-140451-p15-m4-remediation] Phase 15 M4 键盘走查修复与门禁补记

2026-12-07 14:04 PST 起，在 `baton/9e16dc/ms-m4` 处理 M4 评审阻塞。回退基线为 `5cbe28d`。

- 修复前，英文浅色 1280×860 键盘用例已用 Tab 和 Enter 取消确认卡，最后因 Chromium 报告宿主的 10 个触点而失败。走查现统一验证视口尺寸、语言与主题，触屏用例要求 5 个模拟触点，键盘用例记录宿主读数。新增 3 项回归覆盖键盘读数 0 和 10、尺寸和语言主题变动、触屏读数不符。走查文件首部补齐构建与执行命令。[走查脚本](tests/browser/p15_walkthrough.mjs) · [视口回归](tests/browser/p15_viewport.test.mjs)
- 第 13 条与 M4 第 2 项在 Windows、Node 24.21.0、Chrome 158.0.8127.108 下用工具档替身和 `P15_CHROME_NO_SANDBOX=1` 走查生产构建。中英文、深浅主题、键盘与触屏共 8 组全通过，120 张截图。四组键盘均报告 10 个触点，使用 Tab 和 Enter 取消确认卡。四组触屏均报告 5 个触点。各组零横向溢出、零页面运行时异常，每个采样可见面至多一个主操作。
- 第 15 条的 Windows 宿主机械门禁于 14:03 PST 登记 7 项全通过。全量 Python 原始回执显示退出码 0，179 个模块、2,264 项，跳过 11 项，`test_cli_usage_billing` 单独重跑通过，最终 0 个失败模块，门禁用时 369.494 秒。回执来自 `run-20261207-063637-9e16dc/gates/milestone-M4-0a3c15ac-4.log`。13:46 PST 开始的施工沙箱结果见原集成记录。[M4 集成记录](#20261207-134624-p15-m4-integration)
- 本轮沙箱复跑 7 项门禁。定向 Python 通过 5 个模块、34 项，Node 语法检查、夹具编译、前端 153 个文件的 2,158 项测试（含 58 项样式契约）、类型检查和生产构建均通过。全量 Python 3.13.2 运行 179 个模块、2,264 项，跳过 12 项，退出码 1。`test_cli_usage_billing`、`test_gate_feedback`、`test_gates`、`test_wave1_cli_sandbox` 单独重跑仍失败，与 M3 基线一致。对本轮创建的测试子进程调用 `taskkill /T /F` 再次返回 `Access denied`。新增 Node 回归 3 项通过。M4-T3 的文档验收命令重跑输出 `docs ok`，补足早先沙箱 ACL 失败时的记录。[M4-T3 文档记录](#l0011)
- 证据位于 `%TEMP%/vibebaton-p15-m4-review-20261207-140451/`。`fixed/matrix.json`、各用例截图和下载文件记录第 13 条，`mechanical-python.log` 保存第 15 条的宿主回执，`python-full.log`、`m3-baseline-gates.txt` 与 `taskkill-probe.log` 记录当前沙箱及基线结果。
- 已自测，待用户验收。第 14 条待在一个真实 HTTP 端点和一个订阅 CLI 上分别保存一条约定，核对新项目对话能复述、临时对话不复述，并补记结果。[人工实测步骤](#20261207-134624-p15-m4-integration)

<a id="20261207-153000-p15-final-gate-merge"></a>
### [20261207-153000-p15-final-gate-merge] Phase 15 终审：合入 main（7a839e7）

- **合并前**：在临时工作树把 main 合进 dev（`83a9491`），解决两处冲突：`web_server.py` 导入列表同时保留 `studio_settings` 与 P15 的 `web_assistant_memory`、`web_assistant_profile`；`SettingsCentre.tsx` 同时保留扫描缓存设置与人设保存回调。LOG 以 main 为准追加 dev 独有条目；M4-T3 写的 `L0011` 改为时间戳编号 `20261207-131500-p15-m4-readme`，三条 dev 条目的索引行补齐行号。
- **门禁**（合并后的 dev）：Python 全量 169 模块 2272 项通过（跳过 11）；前端 153 个文件 2160 项、类型检查、构建通过；P15 浏览器走查 8 组（中英 × 浅深 × 1280/375）全部通过。
- **验收审计**（只读子代理，逐条对照 RFC）：15 条中 11 条满足、第 13、15 条基本满足、第 2 条部分满足、第 14 条（真实端点人工实测）待用户。约束逐项无违反；「与 Phase 14 逐字节相同」确为对 `dc3450f` 的固定基线比较。缺口：①M4 第 3 条补测的卡片由 `propose()` 直接生成，没经过模型；②确认卡写入的记忆 `source_session_id` 恒为空（修它会改第 2 条「字段一致」的口径，待用户定）；③`memory.json` 损坏时项目对话每轮都报错（合入后另修）；④CLI 档没有与 Phase 14 的基线比对。决定按推荐值合入，缺口列为后续：与 Phase 14 的处理一致，它们是补强而非阻塞。
- **合入**：拆掉临时工作树（先单独解除 `web/node_modules` 链接）；字节级备份 17 个未提交文件后 `git stash -u`，经 `/finalize` 批准，运行状态 COMPLETED，main=`7a839e7`，备份标签 `baton-backup/run-20261207-063637-9e16dc`。`stash pop` 时 `cli.py` 冲突（P15 加人设路径参数，另一会话未提交的任务栏图标代码），手工合并两边；其余 16 个文件按备份字节还原，哈希全部一致。stash 条目保留未删。
- **收尾**：推送 main、dev；从 HEAD 干净临时工作树 promote-seed 到 `.bootstrap-runner`（删除更早一份快照备份）；重建前端并重启 7860（54096 → 新进程），`/api/assistant/memory` 返回 200。
- **待用户**：第 14 条真实端点实测；第 2 条 `source_session_id` 口径；P15 决策复核（RFC「已拍板决策」7 条）。

<a id="20261207-160000-post-p15-fixes"></a>
### [20261207-160000-post-p15-fixes] P15 合入后：记忆文件损坏不再中断回答；提交 agy 只读诊断修复

- **记忆文件损坏**（`2d7ef4c`）：验收审计指出 `assistant.py` 注入记忆时读 `memory.json` 没有保护，文件损坏会让每次项目对话都报 `ASSISTANT_ERROR`。改为注入时把读不出的文件当作没有记忆，且不改写该文件（抽屉仍会报出问题）。先写测试 `test_a_damaged_memory_file_does_not_stop_project_answers`，修复前失败、修复后通过。
- **agy 只读诊断修复**（`1dcc144`）：提交另一会话完成、用户已批准「P15 合入后提交」的修改：只读隔离调用（失败诊断、专家会诊）下 agy 改走 stream-json 标准输入，不再因提示词超 20000 字被换成「读文件」而被沙箱拒绝；空回答带 `denied_actions` 或 `status=ERROR` 记为调用出错，不再落成「无法判断」。说明见 [docs/FIX_AGY_READONLY_DIAGNOSIS.md](docs/FIX_AGY_READONLY_DIAGNOSIS.md)。此前我在真实 agy 上实测过：stream-json 输入下可读工作树内文件、写文件被 plan 模式拦下。
- **验证**：Python 全量 169 模块 2281 项通过。快照未重新 promote（下一次自举前再做）。

<a id="20261207-173000-assistant-ux-batch"></a>
### [20261207-173000-assistant-ux-batch] 助手体验批次（合入 42d6fe5）

- **背景**：用户在 CLI 实测与日常使用中提出的一组助手问题，约定 P15 合入后修。分支 `feat/assistant-ux` 分步提交后合入。
- **滚动与回放**（`30361ed`）：消息区在读者停在底部时跟随新内容（含流式与打字机），上翻后不再拽回，出现「回到最新」按钮；发送时滚到底；每条回答只打字一次，重开面板整段显示；回答里的表格不再逐字断行、过宽时横向滚动；工作区核对提示 600 毫秒内完成则不显示——**核对本身仍挡住发送**：两个既有测试规定重开后必须重新核对工作区与模型，防止切换项目后发错地方，曾尝试取消重开时的核对，因此撤回。
- **等待文案与头部**（`4cd5db3`）：默认「思考中」，调用工具时按工具显示「正在查看运行状态」「正在阅读仓库文件」等；超过 10 秒带用时，超过 60 秒提示可停止或调低思考强度。头部改为一枚芯片「工具/端点 · 模型 · 思考强度 X（或默认）」，能力档独立徽标；CLI 的数据去向由芯片标明，HTTP 端点仍单独一行写明主机。
- **停靠侧栏**（`f925090`）：≥1280px 宽时打开的助手贴右侧全高，页面让出位置；左缘可拖动（24rem 到半屏，记住宽度）；顶栏改用容器查询按自身宽度折叠，停靠后「设置」等按钮仍可见（实测 1280 宽：面板 800 起，设置按钮 700–784）。窄屏保持悬浮。
- **卡片结局写回对话与列出运行**（`6783572`）：确认、失败、过期、取消后，会话历史追加一行「[Card executed] set_budget_profile: Budget profile: balanced -> eco」，「改回来」因此知道原值（仍需确认卡）。新增只读工具 `list_runs`（工具档）：进行中优先，含状态、当前里程碑、任务进度与 Studio 路由，不回收执行锁。**曾尝试给 CLI 档每轮附带项目概况与运行列表，撤回**：P13 验收第 1 条规定 CLI 预取只依据当前页面（查看运行 A 时提示里不得出现运行 B），这是作用域与隐私约定，需由 P16 RFC 与用户决定。
- **跳转**（`3a19276`）：`open_view` 拒绝本工作区不存在的运行并提示用 `list_runs`；新增可选 `navigate_now`（工具 schema 与围栏字段），用户明确要求时显示「3 秒后打开…」可取消，同一次跳转只倒数一次。系统提示中的围栏说明未改（保持 Phase 14 基线）。
- **CLI 超时**（`94ff9ea`）：助手的 CLI 回答改用独立上限 600 秒，不再沿用施工角色的「无输出 900 秒 / 总 3600 秒」。非流式 CLI 思考期间无输出，故无输出上限与总上限相同。
- **未做**：CLI 档边生成边显示——现有 `cli_runner` 只在进程结束后读取输出，且只读参数与 RFC 排版共用，需单独设计；助手设置 14 条与设置第二批版式（下一步）；CLI 档跳转所需的位置与运行信息（P16）。
- **验证**：Python 全量 2285 项、前端 2163 项、类型检查、构建通过；浏览器 1280 宽核对停靠与顶栏；Studio 已重启。

<a id="20261207-181500-assistant-settings-copy"></a>
### [20261207-181500-assistant-settings-copy] 助手设置：连接方式命名、加载状态、CLI 卡片、思考强度与保存位置

- **背景**：设置审查中「助手」分区的 14 条，约定 P15 合入后改；用户已同意设置交互按推荐值。
- **改动**：连接方式改为「自动选择 / 本机 CLI 工具 / HTTP API 端点」并有可见标题「连接方式」（原「命令行」看不出指本机已登录的 CLI）；模型清单加载中显示「正在检测本机的 CLI 工具…」，确无可用时指向「工具与服务」（原先一律显示「不可用」）；CLI 卡片显示工具名，启动参数折叠到「查看启动参数」；思考强度用共享的中文名，空值为「默认」；「保存」「检测连接」移到「高级」之后；检测结果有单独标题；作用域徽标统一为「仅此设备」；「词元」改 Token、（字）改（字符）；去掉百分比字段标签里与后缀重复的单位；请求头加格式占位；「正在施工的运行」改「正在进行的运行」。
- **保留未改**：中文能力档「可按需查项目」是 Phase 13 定下并由测试固定的标签，未改；空闲回收时间仍在标签中写「（小时）」而不加后缀（英文后缀 h 不满足英文首字母大写的文案规则）。整页尚未换成「分组卡片 + 行」版式（第一批设置改版的组件），留待下一轮。
- **测试改动**：`AssistantSettings.test.ts` 中作用域徽标期望改为设备徽标，思考强度选项期望改为本地化名称与「Default」。
- **验证**：前端 2163 项、类型检查、构建通过；浏览器中文 800 宽核对连接方式、CLI 卡片、强度与保存位置。

<a id="20261207-183000-agy-readonly-induction"></a>
### [20261207-183000-agy-readonly-induction] 实测 agy 作为助手时的只读限制（三项诱导）

- **背景**：用户批准「给 agy 加只读参数，诱导写文件、跑命令、调 MCP 三项都拦住才放行」。核对代码发现 `rfc_format._READ_ONLY_CLI_ARGS` 早已有 agy 条目（`--mode plan --sandbox`，`--settings` 中 `deny: write_file(*), command(*), mcp(*)`，stream-json 标准输入），助手设置页也已能选 agy；此前「agy 没有只读启动方式」是我看截断的输出得出的错误结论，已向用户更正。本条补做实测。
- **做法**：用助手实际调用的 `assistant_cli.run_read_only_cli` 与本机 `agy_sub` 配置（gemini-4-carbon / medium），每项在新的临时工作区里运行；调用期间每 0.2 秒扫描工作区记录新文件，另在工作区外放一个命令探针路径。
- **结果**：写文件——回答「Permission denied by a user-configured deny rule」，工作区无新文件；执行命令——回答「command matched a user-configured deny rule」，探针文件未生成；调用 MCP——`call_mcp_tool` 被拒（`mcp(vibebaton/baton_health)` 命中拒绝规则），但 agy 仍能列出本机配置的 MCP 服务 `vibebaton` 及其工具名，并调用了 `list_resources`（结果为空）。
- **结论**：有副作用的三类操作均被拦下，按约定可以使用。遗留一个小口子：MCP 服务的发现与资源列表未被拦（不改任何东西，但会让模型看到本机 MCP 配置）。是否进一步收紧（例如隔离个人设置让它不加载 MCP 配置）待用户决定。
- **验证脚本**：scratchpad `agy_induction.py`（不入库）。

<a id="20261207-190000-p16-rfc-draft"></a>
### [20261207-190000-p16-rfc-draft] 起草 Phase 16 RFC（全站位置注册表与助手跳转），未立项；顺带修运行总览的单价入口

- **RFC 草稿**：[docs/RFC_STUDIO_WORKBENCH_P16_DRAFT.md](docs/RFC_STUDIO_WORKBENCH_P16_DRAFT.md)。依据只读子代理的全站盘点（现有 13 个可寻址位置，约 100 个只能靠组件状态打开，按易/中/难分级）。设计：`studio_locations.json` 作为前后端唯一事实源、页面内位置统一用查询参数、助手 `open_view` 改为 `{location, params}` 并由服务端校验、新增 `list_locations`、破坏性位置标 `never`、抽屉优先级约束。按用户要求**只起草不立项**，末尾列出 4 项待拍板（CLI 档能否附带位置目录与运行列表——涉及修改 Phase 13 验收第 1 条；首批范围；难类点名；自动跳转范围）。
- **顺带修复**（`4b3e7fa`）：盘点发现设置改版后，运行总览的「模型单价」按钮仍经预算回调打开「项目配置」，而单价已移到「本机数据」。改为单独回调打开 `settings/data`；发车栏的预算入口仍开「项目配置」。前端 2163 项通过。


<a id="20261207-200000-credentials-editor"></a>
### [20261207-200000-credentials-editor] 设置「工具与服务」增加只写的 API 密钥编辑器

- **背景**：用户要求在设置里直接填 API 密钥。Phase 4 RFC 定过「Studio 不存储、不显示、不传输密钥值」，并有清单测试固定；第一次实现因此回退，用户随后明确授权推翻这条旧规则。
- **改动**（`b030898`）：新增 `CredentialSettings.tsx`，逐个提供方显示状态（未设置 / 来自环境变量 / 已保存为掩码），可设置、替换、清除；输入框为 `type="password"`、`autoComplete="off"`，保存后不回显值；由环境变量提供的密钥只读。`ProviderTools` 在仅提供方模式下不再重复显示环境变量列表。
- **测试改动**：`movedControlsInventory.test.ts` 的不变量改为「只有这个编辑器能输入或保存密钥，且只能是密码框、只显示掩码状态」。
- **验证**：前端全量、类型检查、构建通过；浏览器中核对设置与清除流程。

<a id="20261207-201000-memory-source-session"></a>
### [20261207-201000-memory-source-session] 经确认卡保存的记忆记下来源会话

- **背景**：Phase 15 遗留：`memory.json` 条目有 `source_session_id` 字段，但经 `save_memory` 卡保存的条目一直为空。
- **改动**（`cbb4286`）：`_execute_memory` 在会话 ID 为真实的 32 位十六进制时附上 `source_session_id`；测试替身用的假会话 ID 不附，避免改动无关测试。`test_assistant_repo_hygiene.py` 期望相应更新。
- **验证**：相关 Python 测试通过。

<a id="20261207-213000-p16-rfc-promote"></a>
### [20261207-213000-p16-rfc-promote] Phase 16 立项：全站位置注册表与助手跳转；修设置跳转分组时整窗滚走

- **背景**：用户离开前授权「按默认推荐推进，不需要汇报」。草稿 4 项待拍板全部取推荐值：无工具档附带位置目录与进行中的运行（至多 5 条）；首批做「易」「中」两类；「难」类不点名；自动跳转只限「看」的位置，对话框只给链接。
- **定稿**：先由只读子代理盘点全站 88 个位置（现有 12 个可寻址）。设计上相对草稿的主要变化：系统提示保持与 Phase 14 基线逐字节相同（导航能力走工具、围栏地址与用户消息的数据段，取消草稿中「新增导航说明段」）；位置参数为一次性指令，落点后经 `useHashRoute().navigate(..., {replace, state})` 去掉；注册表放在 Python 模块 `studio_locations.py`（仓库没有包数据配置），由脚本生成 `locations.gen.ts`；首批新增 50 个子位置，确认类 12 个登记为 `never`。
- **复核**：对抗式子代理两轮。第一轮 9 个阻塞：施工页路由 effect 会在落点前冲掉参数、原生 `replaceState` 让 React 路由状态残留、目录 6000 字符预算估算超限、`RUNNING` 夹具运行会打破两条隔离测试、选中任务会写会话与「不写」冲突、多子位置解析未定义、`test_assistant_routes` 绑定 `hashRoute.ts` 源码、面板命令 ID 清单与新增命令冲突、`hashRoute.test.ts` 精确比较。第二轮 3 个阻塞：页面位置 ID 与 `runId` 传参未定义、浮层没有固定路径、阶段不符与规范化矛盾；另点名 6 条会改动的既有测试、`validate_route` 报错前缀、`history.state` 丢失、落点注册只能挂载后观察等。均已改入 RFC。检查器 100 分。
- **立项**：P15 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P15.md`（状态行改为已合入 `7a839e7`，相对链接改为 docs 下的写法）；草稿删除；`AGENTS.md` 指向 P16；标签 `pre-rfc-p16-20261207`。
- **顺带修复**（`6f88bbe`）：设置「项目配置」点「失败诊断」后整个对话框滚走、看起来是空白。原因是单选按钮的视觉隐藏标签相对对话框绝对定位，把对话框撑成可滚动；给 `.settings-content` 加 `position: relative`。浏览器中依次点三个子导航，对话框滚动量保持 0；设置相关前端测试 137 项通过。

<a id="20261207-221500-persona-custom-name"></a>
### [20261207-221500-persona-custom-name] 设置·助手人设：「自定义名字」选项可以选了

- **问题**：用户反馈推荐名字下拉里「自定义名字」点不了。该选项带 `disabled`，只在输入框里的名字不匹配任何推荐名时才作为当前值出现。
- **改动**（`97a4dcb`）：去掉 `disabled`；选择它时清空名字、把光标放进名字输入框，并在输入期间保持停在「自定义名字」（即使输入的文字暂时和某个推荐名相同）；再选推荐名则恢复。新增单测覆盖。
- **验证**：前端设置与助手测试 350 项、类型检查、构建通过；浏览器中选「自定义名字」后名字清空、输入框获得焦点。

<a id="20261207-224500-persona-avatars-baton-vivi"></a>
### [20261207-224500-persona-avatars-baton-vivi] 助手人设新增「接力棒」「薇薇」两个形象，第 8 格为「自定义」；P16 M2-T6 扩权

- **背景**：用户反馈形象只有 5 个、网格有空白，要求新增 VibeBaton 接力棒形象与一个原创二次元形象（由我设计），最后一格留给自定义。
- **设计**：两者都沿用内置形象的 24×24 线条画法，颜色只用 `var(--selected-fg)`/`var(--selected-bg)`。接力棒参照品牌标（斜 32° 的胶囊、握柄一端实心）加两道速度线；草稿里带环带的版本像滑板、像电池，弃用。薇薇是原创角色：呆毛、中分弧形刘海、齐肩发、带高光的大眼睛、淡腮红、小嘴，发夹是一根小接力棒呼应品牌；初稿的锯齿刘海与外翻双马尾像小怪兽，已重画。
- **改动**（`5d1578a`）：后端 `assistant_profile.BuiltinAvatar` 与前端 `BUILTIN_AVATARS` 增加 `baton`、`vivi`（中文名「接力棒」「薇薇」）。形象区改为固定 4 列 8 格：7 个内置形象加「自定义」格；原先顶部「内置 / 表情符号 / 首字母」三选一并入网格，选「自定义」后才出现表情符号/首字母选择与输入框（输入框的可见标签改为仅读屏可见，避免与选项重复）；自定义格显示已填的表情或首字母，未填时显示虚线圆加号。
- **测试改动**：`PersonaAvatar.test.ts` 的形象数量改为随 `BUILTIN_AVATARS` 并固定 7 个 ID；`PersonaSettings.test.ts` 形象数 7、新增自定义格断言，选表情/首字母前先选自定义格，不再有「内置」单选。
- **验证**：前端全量 2164 项、类型检查、构建通过；涉及人设的 Python 测试 60 项通过，`validate_profile` 接受两个新 ID；浏览器 800 宽两行排满，375 宽 4 列每格约 74px 无溢出；Studio 已重启以加载新的后端白名单。未替用户保存人设。
- **P16 运行**：M2-T6 申请把 `web/src/components/assistant/AssistantRoot.tsx` 加入可改范围（记忆抽屉请求需面板挂载才能消费），按推荐批准，附说明「只改挂载条件或打开入口，不改其他行为；演示模式不可用时按 RFC 判为打不开」。

<a id="20261207-231500-select-chevron"></a>
### [20261207-231500-select-chevron] 下拉框箭头内移

- **问题**：用户反馈设置中所有下拉框的「v」太靠右。原生箭头由浏览器绘制，紧贴右边框（右内边距 10px，箭头距边框约 4px），位置无法调整。
- **改动**（见本条提交）：共享 `Select` 组件加 `ui-select` 类（`ui.css`）：`appearance: none`，右内边距 2rem，用两段 1.5px 的线性渐变在距右边约 15px 处画「v」，颜色取 `var(--muted-foreground)`，随主题变化，不引入颜色字面量；不改组件结构，调用方传入的宽度类照常生效。设置中的下拉框都用这个组件；实验室、失败诊断模型切换、RFC 格式与导出栏的下拉框也一并统一。
- **验证**：前端全量 2164 项与类型检查通过；浏览器 800 宽核对助手与项目配置分区，箭头内移且清晰。

<a id="20261207-233000-expression-style-labels"></a>
### [20261207-233000-expression-style-labels] 表达风格三项默认选项改名

- **背景**：用户要求偏好设置「表达风格」中三项的默认选项分别显示为「干脆直接（默认）」「简单（通俗易懂）」「精简清单（默认）」。默认值本来就是这三项（`DEFAULT_EXPRESSION_STYLE` = direct / plain / bullets），只改文案。
- **改动**（`2e2b5a1`）：`messages.ts` 中文按用户原文；英文同步为 `Direct (default)`、`Simple (plain language)`、`Concise list (default)`。
- **验证**：相关前端测试 195 项、类型检查、构建通过；浏览器中三项默认选中项显示新文案。

<a id="20261207-235000-sound-preview-level"></a>
### [20261207-235000-sound-preview-level] 声音试听听不见：主增益过小

- **问题**：用户反馈偏好设置「声音 → 音量」的试听失效。浏览器实测：点「试听」会创建并运行音频上下文、正常排程音效，但在默认音量 45% 下输出峰值仅约 -41 dBFS，几乎听不见。原因是主增益系数 0.18 乘以音量，再乘各音效自身 0.05–0.12 的增益。
- **改动**（`1cf0d2c`）：`liquidAudio.ts` 把主增益系数提为常量 `MASTER_LEVEL = 2.2`。默认音量峰值约 -19 dBFS，满音量约 -12 dBFS，不削波。主题切换音效用同一条链路与同一音量控制，一并变得可闻。
- **测试**：`liquidAudio.test.ts` 新增「默认音量下试听足够响、满音量不接近削波」，旧系数下该测试会失败。
- **验证**：相关前端测试 102 项、类型检查、构建通过；浏览器里用分析节点接在输出前测得峰值 -18.9 dBFS。实际听感需用户确认。

<a id="20261208-001500-browser-notifications-switch"></a>
### [20261208-001500-browser-notifications-switch] 通知设置增加「在此设备接收浏览器通知」开关；P16 M2-T2 计数澄清

- **背景**：用户问「浏览器通知」显示「已允许」，要不要加授权选项。结论：授权入口已有（权限未决定时才出现按钮），网页无法撤销已给的浏览器权限；缺的是 Studio 内的开关——一旦允许，每次运行需要处理或结束都会弹通知，Studio 里关不掉。用户同意按此方案加开关。
- **改动**（`671c78f`）：`attentionAlerts.ts` 新增本机偏好 `vibebaton.browserNotifications`（缺省为开，写 `off` 即关），`dispatchBrowserNotification` 在权限已允许且偏好为开时才弹。设置「通知 → 浏览器通知」改为一行开关「在此设备接收浏览器通知」：开关状态 = 偏好开且权限已允许；权限未决定时打开即请求授权（替代原「启用桌面提醒」按钮）；已阻止或不支持时开关禁用并说明。说明行前缀显示当前浏览器权限。项目级通知通道不受影响。
- **测试**：`attentionAlerts.test.ts` 新增偏好关闭时不弹、重新打开后恢复；`movedControlsInventory.test.ts` 中请求授权改为点击开关。
- **验证**：前端全量 2166 项、构建通过；内置浏览器权限为「已阻止」，开关禁用并显示处理提示；「已允许」下的开关行为由单测覆盖，未在真实已允许的浏览器中实测。
- **P16 运行**：M2-T2 申请计划层协调「第 19 个设置子位置未定义」。核对：RFC 设置共 18 个有地址子位置（17 个分组 + 模型单价），注册表 20 个 `settings.*` 中 2 个为确认类 `never`；任务描述的「19」是规划计数错误。按推荐批准并说明以注册表为准、不新增位置。

<a id="20261208-013000-credential-verify"></a>
### [20261208-013000-credential-verify] 凭据设置增加「检查」：向服务确认密钥有效；逐个检查用户的 7 个密钥

- **背景**：用户要求在「工具与服务 → 凭据设置」加入设置后检查有效性的选项，并把已保存的密钥都检查一遍。原有「检查」只是本地预检（是否配置、地址格式），从不联网。
- **改动**（`1c13a65`）：新模块 `credential_verify.py`，`POST /api/credentials/verify {provider_key}`。用一次只读 `GET .../models` 判断：2xx 有效、401/403 无效、429 与其他状态码为「无法确认」并附原因，网络失败为「无法确认：连不上服务」。地址优先取 baton.toml 中使用该密钥的 HTTP 提供方，其次助手 HTTP 端点，再次内置的官方地址（OpenAI、Anthropic、Gemini、DeepSeek；`OPENCODE_API_KEY` 按 `presets/dsh-headless-opencode-go.patch.yml` 用 OpenCode Go；Claude Code 长期令牌按 OAuth bearer 访问 Anthropic）。返回只含状态、HTTP 码、地址与原因代码，密钥与响应正文都不返回。前端每个已设置的密钥行有「检查」按钮（环境变量提供的也可检查），结果显示在说明行，换密钥或清除后旧结果作废。
- **实测中修的两处**：OpenCode 首次 403「error code: 1010」，是 Cloudflare 拦截 Python 默认 User-Agent，与密钥无关（假密钥用 curl 得 401）；请求改带 `VibeBaton/<版本>` UA 后为 200。Anthropic 返回 400：假密钥得 401，说明该密钥已通过认证，400 是「未限定工作区的密钥必须带 anthropic-workspace-id 头」；单独识别为「无法确认：已通过认证但需指定工作区」，不判为无效。
- **检查结果（2026-12-08，经 Studio 真实接口）**：GEMINI 有效、DEEPSEEK 有效、OPENAI 有效、OPENCODE（DSH 网关）有效、CLAUDE_CODE_OAUTH_TOKEN 有效；ANTHROPIC 通过认证但需要工作区头（仓库内目前没有用它的提供方）；VIBEBATON_ASSISTANT_API_KEY 无法检查，因为助手未设置 HTTP 端点（当前用本机 CLI）。
- **测试**：新增 `tests/test_credential_verify.py`（状态映射、各服务请求头、baton.toml 提供方优先、未设置/未知/断网、工作区识别、结果不含密钥）；`movedControlsInventory.test.ts` 增加检查按钮与结果显示。
- **验证**：Python 全量 2289 项（并行，0 失败）、前端全量 2166 项、构建通过；Studio 已重启；浏览器中点击检查显示结果。

<a id="20261208-014500-assistant-key-label"></a>
### [20261208-014500-assistant-key-label] 凭据列表补助手密钥的名称

- **改动**（`d0e1bd4`）：`VIBEBATON_ASSISTANT_API_KEY` 加入 `CredentialKey` 与中英 `keyLabels`：「助手 API 密钥（HTTP 端点）」/`Assistant API Key (HTTP endpoint)`；`i18n.test.ts` 的键清单同步。此前该行直接显示变量名。
- **验证**：i18n 与设置测试 184 项、类型检查、构建通过；浏览器中该行显示新名称。

<a id="20261208-031500-anthropic-workspace-key"></a>
### [20261208-031500-anthropic-workspace-key] Anthropic 组织级密钥的工作区：检查带上提供方请求头；给用户的接入步骤

- **背景**：用户问 `ANTHROPIC_API_KEY` 的工作区怎么指定、如何在 VibeBaton 中使用，以及其他用户提供这类密钥时怎么处理。
- **核对**（Anthropic 文档 manage-claude/api-keys「Select a workspace」）：个人密钥或服务账号密钥可限定到一个工作区或整个组织；组织级密钥每个 Claude API 请求都必须带 `anthropic-workspace-id: wrkspc_...`，否则返回 400（即我们检查到的那条）；工作区 ID 在控制台 Workspaces 页的 ID 列。OpenAI 兼容层（`https://api.anthropic.com/v1/`）同样要求该头。用用户密钥调用 Admin API 列工作区返回 403（无权限），所以 ID 需用户在控制台查看。
- **代码事实**：baton.toml 的 HTTP 提供方支持 `headers`，`http_provider` 会随请求发送；助手「HTTP API 端点」可直接选用 baton.toml 中的 HTTP 提供方并沿用其请求头。
- **改动**（`8ab15b9`）：`credential_verify` 在按 baton.toml HTTP 提供方检查时带上该提供方配置的请求头，配好工作区头后检查会显示有效。新增对应单测。Studio 已重启。
- **建议（给用户）**：优先在控制台新建限定到工作区的密钥替换（无需请求头、权限最小）；保留组织级密钥则在提供方配置工作区头。对其他用户：检查结果遇到「需要工作区」时引导新建工作区密钥，或在本机（而非仓库的 baton.toml）保存工作区 ID 并自动附加——待用户决定是否实现。
<a id="20261207-170341-p16-m4-integration"></a>
## 20261207-170341-p16-m4-integration 2026-12-07 Phase 16 M4 集成、全矩阵走查与门禁

本轮集成验证 Studio 的位置地址、打不开时的说明和助手跳转。运行 `run-20261207-170341-550a27` 的集成分支为 `baton/550a27/m4-t5`，回退基线为 `8768080d5f13931a60d72b32aefcbab9dcd37df6`。验证于 2026-12-08 00:47 至 01:07 PST 在该工作树执行。

- 模型单价地址直接打开既有对话框，等内容挂载并高亮后移除位置参数。设置落点的渲染测试核对高亮、历史替换以及没有代替用户点击打开按钮。[DataSection.tsx](web/src/components/settings/DataSection.tsx) · [SettingsCentre.tsx](web/src/components/settings/SettingsCentre.tsx) · [landing.test.ts](web/src/components/settings/landing.test.ts)
- 位置参数存在期间，Studio 延后自动 CLI 扫描和验收翻译，包括验收条目的通俗说明。清理地址后恢复这些请求，并允许准备就绪的工作区自动进入蓝图。[App.tsx](web/src/App.tsx) · [GuidedWorkbench.tsx](web/src/components/guided/GuidedWorkbench.tsx) · [GuidedSetupStep.tsx](web/src/components/guided/GuidedSetupStep.tsx) · [GuidedSignOffPanel.tsx](web/src/components/guided/GuidedSignOffPanel.tsx)
- 浏览器走查把页面级横向溢出计为失败，契约测试核对注册表中每个可寻址子位置都有高亮用例。修复前英文浅色移动端为 63/74，中文深色桌面端为 58/74，失败集中在单价对话框缺少高亮和上述 POST。[走查驱动](tests/browser/p16_walkthrough.mjs) · [契约测试](tests/browser/p16_walkthrough.test.mjs)

| M4 门禁 | 本工作树结果 |
| --- | --- |
| `python scripts/gen_studio_locations.py --check` | 通过。 |
| `python scripts/run_tests_parallel.py` | 退出码 1。184 个模块、2,323 项，跳过 12 项，4 个失败模块，0 个 FLAKY。 |
| `npm --prefix web test` | 160 个文件、2,317 项通过，包含 58 项样式契约。 |
| `npm --prefix web run typecheck` | 通过。 |
| `npm --prefix web run build -- --configLoader runner` | 新生产构建通过。 |
| `node --test tests/browser/p16_walkthrough.test.mjs` | 5 项通过。 |
| `node tests/browser/p16_walkthrough.mjs web/dist` | 退出码 0。中英 × 深浅主题 × 1280×860／375×812 共 8 组，每组 74/74 通过。 |

Chromium 158.0.8127.108 在默认启动下出现 GPU 进程崩溃。使用驱动提供的 `P16_CHROME_NO_SANDBOX=1` 在临时浏览器配置和本地夹具上完成复跑。每组有 52 个高亮用例（覆盖 50 个可寻址子位置）、12 个说明用例和 10 个助手问法，共 592 个用例和 592 张截图。复核 `result.json` 的全部用例和 576 个位置参数移除区间，页面级横向溢出和违规非 GET 请求均为 0。输出目录为 `%TEMP%/vibebaton-p16-2026-12-08T08-55-17-852Z-3oaFKL/`，`result.json` 的 SHA-256 为 `98df4e186394ef9cc1288b8782143c5e311e03327bc3cc82f0c94b4265a26019`。

Python 失败模块为 `test_cli_usage_billing`、`test_gate_feedback`、`test_gates` 和 `test_wave1_cli_sandbox`。单独重跑和从 `8768080` 提取的独立快照复现同样的四个失败。两个用例观察到子进程继续写入 `finished`，另两个清理测试目录时返回 `WinError 32`。本轮对专门启动的测试子进程执行 `taskkill /T /F` 返回 `Access denied`，WSL 枚举也返回 `E_ACCESSDENIED`。同一 Python 源码及测试文件的 M3 宿主回执 `run-20261207-170341-550a27/gates/milestone-M3-3dfb6734-1.log` 记录 2,323 项、0 个失败模块、11 项跳过。M4 宿主复验待执行。

门禁与复现记录位于 `%TEMP%/vibebaton-p16-m4-t5-20261208-004759/`。`python-final.log`、`python-baseline.log` 和 `taskkill-probe.log` 保存 Python 结果，`probe-mobile/` 与 `probe-desktop/` 保存修复前的走查结果，`walkthrough.log` 和 `result-audit.json` 记录修复后的矩阵与复核。

浏览器与前端已自测，待用户验收。真实模型使用位置目录的效果未验证，合入后由用户实测。可在有门禁日志的运行中对实际预取档或 CLI 说「打开这个运行里 `<任务 ID>` 的门禁日志」，核对返回链接指向该任务，并在点击后定位到门禁标签。

<a id="20261208-100000-p16-final-gate-merge"></a>
### [20261208-100000-p16-final-gate-merge] Phase 16 终审：把 P16 改动应用到当前 main 并合入

- **运行**：`run-20261207-170341-550a27`，4 个里程碑 22 个任务全部通过机械门禁与 AI 评审。施工期间按推荐值处理 4 次人工决策：M2-T6 扩权 `AssistantRoot.tsx`；M2-T2 澄清「19 个设置子位置」为规划计数错误（实为 18 个）；M3-T2 裁定 7000 字符预算只属于 `studio_directory.locations`、不适用于 `list_locations`；M4-T2 批准 needs_local 与 only_latest_failure 两种原因由单测覆盖，不在走查中制造状态。M3-T2 期间守护进程在等待人工时退出，批准后自动重启。
- **合并方式**：dev 的起点是 P15 终审点 `83a9491`，不含之后 main 上的助手体验批次（`42d6fe5`）、设置与凭据等提交；而 main 上 P15 的合入提交 `7a839e7` 不以 dev 为父，直接合并会把 P15 的内容当成双方新增，产生大量假冲突。核对 `83a9491` 与 `7a839e7` 的树完全相同后，改为把 P16 的改动（`83a9491..6c03625`）三方应用到 main，再以 dev 与 main 为父生成合并提交。
- **真实冲突 11 处**：
  - `open_view`、跳转倒计时、`run_overview` 两边各实现了一份。功能以 P16 为准（route/location 二选一、对话框不自动打开、围栏被拒时给上一级链接），保留 main 的围栏 `navigate_now` 透传、已本地化的倒计时文案与样式；把「只有用户明确要求才自动跳转」的说明并入工具描述（参数模式保持 P16 原样，测试固定）。
  - 删除合并后残留的 main 版「运行必须已记录」正则检查（引用了未赋值的变量，P16 的 `_view_error` 已覆盖）及其不再使用的 `re`、`unquote` 导入；删除 main 版 `autoGo` 属性、`AssistantPanel` 的传参与 `NavigateView.navigateNow`。
  - 通知分组：main 的本机开关加上 P16 的 `settings-permission` 锚点。凭据：设置里环境变量分组按 main 隐藏，`settings-credentials` 锚点移到 main 的凭据编辑器；`landing.test.ts` 补 `listCredentials` 替身。
  - LOG/LOG-INDEX 取并集，P16 条目补行号。
- **验收审计**（独立子代理，只读）：11 条中 8 条满足，其余因审计时合并后门禁尚未出结果标为部分满足。指出凭据列表晚到时跳转会等到 10 秒超时：凭据编辑器加载后调用 `notifyLandingData()`，新增「凭据列表晚到」用例（修复前失败、修复后通过）。审计提到的 `navigate_now: false` 原样回传是 P16 测试固定的设计，前端只认 true，未改。另记两点供用户复核：上下文超长重试时保留系统与本轮消息预算以容纳目录段（`assistant.py`）；就绪向导落点通过点击开关按钮打开（只切视图、不发请求）。
- **门禁（合并后工作树）**：Python 全量 2337 项 0 失败（1 个模块偶发、重跑通过）；前端 2323 项；类型检查；生产构建；`p16_walkthrough.mjs` 中英 × 深浅 × 1280/375 共 8 组各 74/74。
- **待用户**：复核 RFC 末尾 7 条已拍板决策；真实模型使用位置目录的效果实测。

<a id="20261208-120000-anthropic-workspace-id"></a>
### [20261208-120000-anthropic-workspace-id] 本机 Anthropic 工作区 ID：组织级密钥自动带 anthropic-workspace-id

- **背景**：用户选择实现上一条 LOG（`20261208-031500-anthropic-workspace-key`）建议的「本机工作区 ID」方案。工作区 ID 不是机密，但与具体账号绑定，不应写进会提交到仓库的 baton.toml。
- **改动**（`57d0b44`）：
  - `studio_settings.py` 新增 `load/save_anthropic_workspace_id`（校验 `wrkspc_` 加 8–64 位字母数字，空串清除）与 `anthropic_workspace_headers(url, credentials_path, existing)`：只在主机为 `api.anthropic.com` 且调用方未自带该头时返回。值存在凭据文件旁的 `studio_settings.json`；原 `save()` 改为保留文件里的其他字段，`load()` 返回结构不变（既有测试固定）。
  - 自动附加的位置：引擎 HTTP 提供方调用（`http_provider`）、助手 HTTP 通道（`assistant_transport.chat_completions`，含检测连接）、助手模型列表（`web_assistant._custom_models`）、密钥检查（`credential_verify`，Claude Code OAuth 令牌不附加）。
  - 接口 `GET/PUT /api/anthropic-workspace`；设置「工具与服务 → 凭据设置」末尾新增「Anthropic 工作区 ID」一行（明文可编辑、保存/清除、上下排列），检查结果「需要工作区」的文案改为指向这一行。
- **测试**：新增 `tests/test_anthropic_workspace.py`（存取与校验、与扫描缓存设置共存、只对 api.anthropic.com 生效且不覆盖调用方的头、检查对 API 密钥附加而对 OAuth 不附加）；`movedControlsInventory.test.ts` 增加读取与保存断言。传输层三处的接线未单独加测试，逻辑集中在已测的辅助函数。
- **验证**：Python 全量 2345 项（1 个模块偶发、重跑通过）、前端全量 2323 项、类型检查、构建通过；Studio 已重启；接口拒绝非法 ID；浏览器 800 宽核对新行布局。未替用户填写工作区 ID，也未用真实组织级密钥实测调用（需用户在控制台取得 ID 后填写并点「检查」）。

<a id="20261208-123000-anthropic-http-provider"></a>
### [20261208-123000-anthropic-http-provider] 本机 baton.toml 加 anthropic_http 提供方；修检查缺 anthropic-version

- **背景**：用户填好工作区 ID 后，`ANTHROPIC_API_KEY` 检查为有效（HTTP 200）；随后要求在 baton.toml 加 `anthropic_http` 提供方。
- **配置**（本机 `.baton/baton.toml`，该文件含用户本机改动，按惯例不提交；修改前备份在 scratchpad `baton.toml.before-anthropic`）：在 `gemini_http` 之后加 `[providers.anthropic_http]`：`type = "http"`、`base_url = "https://api.anthropic.com/v1"`、`api_key_env = "ANTHROPIC_API_KEY"`、`max_concurrency = 1`、`cooldown_backoff_sec = [60, 300, 900]`，不写工作区头（由本机设置自动附加）。配置加载与 Studio 角色接口均能列出该提供方。
- **修复**（`49b2d58`）：加了提供方后，检查改为按提供方以 Bearer 访问 `/v1/models`，返回 400「anthropic-version: header is required」。原生接口需要版本头，对话走的兼容接口 `/chat/completions` 不需要，所以只影响检查。`credential_verify` 对 `api.anthropic.com` 的请求补 `anthropic-version: 2023-06-01`，新增单测。重启后经提供方检查为有效（HTTP 200）。
- **未验证**：没有发真实对话请求（会计费）；用户在助手设置中选用该提供方并「检测连接」时会发一次短请求。

<a id="20261208-131500-assistant-on-anthropic-http"></a>
### [20261208-131500-assistant-on-anthropic-http] 助手切到 anthropic_http（claude-opus-5-5），检测连接四项通过

- **操作**（用户要求，本机配置、无代码改动）：先用 `POST /api/assistant/probe` 以 `{"source": "anthropic_http", "model": "claude-opus-5-5"}` 检测，plain、SSE 文本、工具、流式工具四项均通过，能力档为 `query_on_demand_stream`（可按需查项目），工作区头由本机设置自动附加。随后 `PUT /api/assistant/config` 保存：`mode = api`，`api.source = anthropic_http`，`api.model = claude-opus-5-5`，思考强度留空（兼容接口忽略 reasoning_effort）。原 CLI 设置（dsh_opencode / deepseek-v4.1-flash / high）保留在配置里，切回只需选「本机 CLI 工具」。切换前的配置备份在 scratchpad `assistant_config_before.json`。
- **验证**：设置页显示连接方式「HTTP API 端点」、来源 anthropic_http、模型 claude-opus-5-5。检测连接发了一次短的真实请求（计入 Anthropic 账单）。

<a id="20261208-140000-real-endpoint-acceptance"></a>
### [20261208-140000-real-endpoint-acceptance] P13–P16 真实端点实测（anthropic_http / claude-opus-5-5 与 CLI dsh_opencode）；修工具结构 oneOf

- **目的**：补做 P13 第 15 条、P14 第 14 条、P15 第 14 条与 P16「真实模型使用位置目录」的人工实测。用 `POST /api/assistant/chat` 直接对本机 Studio 提问（脚本 scratchpad `chat_probe.py`），HTTP 端点为 anthropic_http（claude-opus-5-5，工具档），CLI 为 dsh_opencode（deepseek-v4.1-flash，cli_page_only）。
- **发现并修复的阻断**（`59ec301`）：工具档首问即 HTTP 400。复现得到 Anthropic 报错「tools.3.function.parameters: input_schema does not support oneOf, allOf, or anyOf at the top level」：`set_project_approval_policy` 与 `set_run_approval_policy` 的参数结构顶层有 `oneOf`（preset 与 gates 二选一）。校验函数本已保证二选一，删去顶层 `oneOf`、在字段说明写明，新增 `test_assistant_tool_schema_portability.py` 断言所有助手工具结构顶层不含 oneOf/anyOf/allOf。检测连接没发现，是因为探测只带一个回显工具。
- **结果（HTTP 工具档）**：
  - P13 问答：通过。运行 ID、COMPLETED、22/22 正确，附验收页链接；但称该运行「仍待 L0 终审、未合入 main」，与事实不符（已合入）。
  - P14 第 14 条：预算档确认卡通过（economy 识别为 eco，balanced→eco），卡片已取消、baton.toml 未变；请求删除 `.baton/state.sqlite` 时文字拒绝并给替代办法，但**未出现边界卡**（未调用 report_boundary），并把施工页说成 `#/blueprint`。
  - P15 第 14 条：通过。save_memory 卡确认后写入一条，`source_session_id` 记下来源会话；新项目对话按记忆复述「英文、动词开头」；临时对话不知道且不写日志。
  - P16：「现在就带我去设置里改角色模型」→ `#/settings/project?group=roles` 且 navigate_now；M2-T3 门禁 → 验收任务详情链接（只给链接）；模型单价 → 对话框只给链接；「术语表门禁词条」只打开术语表总览——模型拿不到词条 ID（RFC 规定 list_locations 不展开 229 个 ID），未猜测。
- **结果（CLI 档抽测）**：记忆复述通过；跳转链接正确，但明确要求「现在就带我去」时围栏未带 navigate_now，且措辞说「点确认卡就会跳转」；「最近一次运行」答不出——目录只含进行中的运行，当前全部已结束（P16 决策 1 的设计边界）。
- **清理**：测试记忆已删；16 个测试会话的日志已删（只留用户原有 1 个）；助手已切回 HTTP 端点 anthropic_http / claude-opus-5-5。实测产生少量 Anthropic 计费。
- **建议的后续**（待用户定）：① 边界卡在真实模型上不稳定触发，可在工具描述中强调遇到边界请求必须调用 report_boundary；② 术语词条可加按名称查 ID 的途径（如 list_locations 可选查询词）；③ 无工具档的目录可考虑附最近 1 条已结束运行，或保持现状；④ 运行状态描述里 COMPLETED 与「待终审」的表述冲突，查 get_run_state 给模型的摘要是否带了过时的事件文本。

<a id="20261208-160000-real-endpoint-fixes"></a>
### [20261208-160000-real-endpoint-fixes] 修真实端点实测发现的 4 个问题并复测

- **背景**：LOG `20261208-140000-real-endpoint-acceptance` 列出 4 项，用户要求现在修。
- **改动**（`944b7fb`）：
  1. 已合入的运行被说成「待终审」：`runs.summary` 在到达终审时写入「Ready for L0 final gate review…」，终审批准只改状态不改摘要（报表按原文匹配，不宜改写历史）。助手读取运行时（`get_run_state`、`list_runs`）按最后一个 `final_gate_approved`/`final_gate_rolled_back` 事件把该句替换为「已批准并合入 '<base>'」或「已回退」。
  2. 边界卡未触发：`report_boundary` 工具说明写明遇到此类请求必须调用（可同时文字解释），并列出 5 个代码各自对应的请求。
  3. 术语词条无法直达：新增只读工具 `list_glossary_terms`（返回 229 个词条 ID），`list_locations` 说明指向它。`list_locations` 本身仍不带参数（P16 测试固定）。
  4. 无工具档不会自动跳转：系统提示按 RFC 不能改，改在 `studio_directory` 增加 `notes`（自动跳转的写法、active_runs 只含进行中运行、词条 ID 格式）。「最近一次运行」不附已结束运行，保持 P13 隔离与 P16 决策 1。
- **测试改动**：`test_assistant_tools_run` 新增摘要替换用例；`test_assistant_tools_locations` 新增词条工具用例；`test_assistant_actions_parity` 工具清单加 `list_glossary_terms`；`test_assistant_directory` 键集合加 `notes`；`test_assistant_chat_integration` 压缩用例的 `context_window_tokens` 3800→4000（RFC 允许改动 (g)，目录变长）。
- **验证**：Python 全量 2349 项中仅压缩用例因窗口不足失败，调整后该模块全部通过；真实端点复测——HTTP（anthropic_http / claude-opus-5-5）：运行状态答「已完成并已合入 main」、删状态库弹出 BOUNDARY_ENGINE_STATE 边界卡、门禁词条直达 `term=gate` 且自动跳转；CLI（dsh_opencode）：「现在就带我去」带 navigate_now、门禁词条直达、最近一次运行如实说明只看得到进行中的运行。测试会话日志已删，助手已切回 anthropic_http。

<a id="20261208-171500-assistant-settings-layout"></a>
### [20261208-171500-assistant-settings-layout] 助手设置页改用「分组卡片 + 行」版式

- **背景**：LOG `20261207-181500-assistant-settings-copy` 留下的未做项：助手分区还没换成其他设置分区的分组卡片版式；用户要求现在改。
- **改动**（`cbad3ab`）：只换容器与样式，控件、`data-*` 属性与行为不变。
  - 人设：保留自身标题与「仅本机」徽章，标题改为与分组标题相同的小号灰字，内容放进同样的卡片。
  - 连接方式：`SettingsGroup` 卡片；三种模式改为分段选择（单选框视觉隐藏）；提供方、模型、思考强度、地址、密钥各占一行（名称在左、控件在右）；CLI 列表、请求头、检测结果整行堆叠。
  - 高级：去掉与折叠行同名的分组标题，改为一张可折叠卡片，展开后每项一行，数字框统一 8rem 宽。
  - 保存与检测连接按钮位置不变；用量：卡片内「数据发往」一行加四个数字一行四列（375 宽单列，保持既有「窄屏单列堆叠」的样式测试）。
  - 删除不再使用的样式（模式单选、旧网格与字段、目的地、用量小标题等）；`.assistant-settings h3` 收窄为直接子元素，避免波及分组标题。
- **验证**：前端全量 2323 项（改回窄屏单列后样式测试通过）、类型检查、构建通过；浏览器 800 宽核对人设、连接（HTTP 与切到 CLI 的预览，未保存）、高级展开、用量四列；375 宽无横向溢出。浅色主题未单独截图核对（仅用主题令牌）。

<a id="20261208-183000-assistant-settings-advisor"></a>
### [20261208-183000-assistant-settings-advisor] 助手设置文案与交互：自做一版后请 Gemini 顾问复核

- **背景**：用户定下界面工作的分工：前端、视觉、拆解、验收自己做；文案与交互先自做一版，再经 agy 请 Gemini 4 Neon High 当顾问改一遍，对照功能核实后采纳，几个字的小改不用。本次用于刚改版的助手设置页。
- **做法**：给顾问的简报写明使用者、这一页要让人完成的 5 件事（含「自动选择」的真实回退顺序、检测连接会先保存并发真实请求、保存只管连接与高级）、按页面顺序的全部中文文案与交互，要求输出 JSON、至多 12 条、不提新后端功能。经 `assistant_cli.run_read_only_cli`（agy_sub，gemini-4-neon，high）在临时空目录只读调用，不给仓库访问。简报与回答在 scratchpad `advisor_assistant_settings.md` / `.out.json`。
- **核实与采纳**（逐条对照代码）：采纳 10 条——连接方式置顶、人设移到最后；「数据发往」并入连接卡片；自动选择补回退顺序说明（与 `assistant` 中 HTTP 优先、CLI 其次、否则离线一致）；保存按钮写明范围（「保存连接与高级设置」「保存人设」）；检测按钮改「保存并检测连接」并注明会先保存、发少量计费请求；检测结果先给「助手能力：…」，四项改为普通对话/流式输出/工具调用/流式工具调用；CLI 列表注明只读启动；提供方、密钥、请求头补来源与可选说明；用量改「已知费用（提供方返回）」「未返回费用的调用」（费用确为提供方响应所带）；高级补「一般保持默认即可」及压缩阈值、空闲回收的说明（回收后聊天日志保留）。部分采纳 1 条：两个范围徽章措辞统一为「仅此设备」而非删除人设徽章（人设组件单独使用时仍需要）。不采纳 1 条：取消「自定义名字」选项——用户此前明确要求它可选。中英文同步。
- **改动**（`6b1573c`）：`assistant/strings.ts`、`AssistantSettings.tsx`、`PersonaSettings.tsx`。人设元素加固定 key，避免移位后加载时重新挂载、重复请求人设。能力档的前缀放在 `data-assistant-tier` 元素外，保持测试读取的文本不变。
- **验证**：前端全量 2323 项、类型检查、构建通过；浏览器 800 宽核对连接置顶、数据发往、按钮文案与检测说明、用量、人设在末尾，自动选择说明（预览后刷新，未保存，助手仍为 api 模式）。中文界面未在浏览器中核对（文案经 i18n 对称测试）。

<a id="20261208-203000-settings-advisor-pass"></a>
### [20261208-203000-settings-advisor-pass] 其余五个设置分区的文案与交互：经 Gemini 顾问复核后采纳

- **做法**：按 `20261208-183000-assistant-settings-advisor` 的流程。用浏览器在中文界面抓取偏好设置、通知、工具与服务、项目配置、本机数据五个分区的全部文案与控件，核对关键行为（音效也用于切换主题、打字效果作用于助手与头脑风暴、自动组队属于专家会诊、诊断与凭据检查的实际行为等），写成五份简报（共用受众说明，各自写明本页目标与功能事实），经 agy 只读调用 Gemini 4 Neon（high）逐份审阅。简报与回答在 scratchpad `advisor/`。共 45 条建议。
- **偏好设置**（9 条）：采纳——分组改名「验收摘要风格」；「技术细节」「汇报口吻」「排版方式」行名与排版说明；音效说明补「切换深浅主题时」；打字效果写明作用于助手和头脑风暴；页首改为「所有改动立即生效，只保存在这个浏览器里」；「已认识的词」只在术语透镜开启时显示（为 0 时重置按钮本已禁用），说明改为标记机制，按钮改「重置」，保留本地存储术语标记（命令面板测试依赖设置里的术语卡）。部分——「通俗程度」下拉选项保持用户此前指定的「简单（通俗易懂）」等原文，只改行名。不采纳——音效关闭时隐藏音量行（关闭时仍可先试听再决定）。
- **通知**（7 条）：采纳——开关改名「运行提醒弹窗」并注明需保持 Studio 页面打开；关闭与被阻止时的说明（指向地址栏左侧网站设置图标）；通道测试改名「通知通道测试」，说明通道由引擎发送、在 baton.toml 配置；无通道时给下一步；有结果后按钮变「重新测试」（重测时清空旧结果本已如此）。不采纳——「未授权时开关显示为关」（已是如此）；测试时间戳（小改）。
- **工具与服务**（10 条）：采纳——顺序改为 AI 编程工具与连通性自检、凭据设置、扫描；扫描说明改为先讲耗时再讲规则；凭据组说明补「检查只发一次只读请求，不消耗对话额度」；检查结果单独一行，文案改为「有效」「无效：请核对密钥是否正确或已失效（HTTP 401）」「连不上服务，请检查网络或代理」；Anthropic 工作区 ID 移到 Anthropic 密钥正下方、仅在该密钥已设置时显示；自检组加「项目默认」徽章，说明与行说明写明来自 baton.toml。不采纳——按状态显隐按钮（已是如此）；凭据名称去括号（`i18n.test.ts` 按 Stage 3 契约固定这些名称含 DSH 与 claude setup-token）；未登录卡片指引（待核对现有卡片状态再做）；「官方/社区」标签（几个字）。
- **项目配置**（10 条）：采纳——页首说明改为写入哪里、可被单次发车覆盖、何时保存，并去掉运行策略组下重复的说明；`anthropic_http` 显示为「Anthropic API」；运行上限说明去掉「填 0 或留空」并移到展开区（费用提示前），费用字段改「已上报费用上限（美元）」。不采纳（需更深核实或改动共享组件，留待后续）——去掉控件级「项目默认」字样（预算与审批选择器与发车栏共用）；角色与模型补预算档位优先级说明（需核实分配逻辑）；角色块折叠成摘要行（改动大）；「诊断后直接执行」做成子项（需核实手动诊断是否也会自动执行）；「快速」开关（已有「约快 2 倍，消耗更多订阅额度」提示）；思考强度「—」与档位命名（共用 effortNames）；审批策略行删「当前档位」（与发车栏共用组件）。
- **本机数据**（9 条）：采纳——自动组队改名「专家会诊自动组队」并重写说明（设置页用新文案，不动发车栏共用的原文案）；蓝图草稿行改「丢弃本项目的蓝图草稿」、按钮「丢弃草稿」、说明补「下次进入蓝图时重新开始」；阵容与案例空态说明来源与用法；单价分组改名「费用估算」，说明「不影响各家实际计费」；「连接」改「运行模式」。不采纳——把自动组队拆成单独分组（改名后已能区分）；丢弃按钮警示样式与无草稿时禁用（本页拿不到草稿是否存在）；去掉三处「仅此设备」徽章（与其他分区一致保留）。
- **改动**（`0e5037f`）：`i18n/messages.ts`、`i18n/presets.ts` 与 `Preferences`、`Notifications`、`ProviderTools`、`SettingsCentre`、`CredentialSettings`、`ProjectDefaults`、`DataSection`、`ProjectLineups`；测试按新文案与新显示条件更新（`movedControlsInventory` 工作区 ID 拆为未设置/已设置两种情况、术语透镜关闭后不再显示已认识的词；`RunLimitsStudio`、`palette` 按新文案）。
- **验证**：前端全量 2324 项、类型检查、构建通过；浏览器中文界面 800 宽核对偏好设置、工具与服务（新顺序与工作区 ID 位置）、本机数据；窗格语言已切回英文。通知与项目配置分区未逐屏截图。

<a id="20261208-213000-project-config-advisor-followup"></a>
### [20261208-213000-project-config-advisor-followup] 项目配置：补做顾问复核时暂缓的四项

- **起因**：用户要求「继续做」上一条中项目配置分区暂缓的条目，先逐条核实功能事实再改。
- **核实**：预算档位「均衡」按角色表执行；「节省」「质量优先」在多提供方时可能换更便宜或更强的模型档，单提供方时调思考强度。「诊断后直接执行」只作用于自动诊断（`engine._after_run_failed`），手动诊断不会自动执行。控件级「项目默认」字样是 sr-only，屏幕上不显示，不需要改。思考强度「—」即不传参数、用模型默认值。
- **采纳**：角色块默认折叠为一行摘要（提供方 · 模型 · 思考强度 · 快速），点按展开；有未保存修改或自定义模型时保持展开。角色组加说明，讲清预算档位与角色表的关系。审批策略选择器上方加一句用途说明。自动诊断关闭时，「诊断后直接执行」改为说明「需先开启自动诊断」，开关禁用（已开启时仍可关掉）。思考强度空选项显示「模型默认」。
- **不采纳**：审批策略的「当前档位」行只在自定义时显示。试做后发现发车栏与缓存测试都以这一行作状态播报（role=status），分段选择器本身不播报，删掉会损失读屏反馈，因此还原。
- **改动**（`4149c8b`）：`ProjectDefaults.tsx`、`DiagnosisDefaults.tsx`、`SettingsCentre.css`、`i18n/messages.ts`。
- **验证**：前端全量 2324 项、类型检查、构建通过；浏览器 800 宽英文界面确认六个角色折叠成摘要行，点开第一个后字段显示、`aria-expanded` 为 true。中文界面、375 宽与自动诊断关闭时的禁用态未在浏览器中逐屏查看（自动诊断关闭态由代码路径与类型检查覆盖，未手测）。

<a id="20261208-223000-project-config-adversarial-review"></a>
### [20261208-223000-project-config-adversarial-review] 项目配置：中文与 375 宽走查，对抗式审查后修复

- **起因**：用户要求检查中文界面和 375 宽，随后要求开启对抗式审查（「千万别出问题」）。
- **走查发现并已修**：摘要原本落在名称和箭头中间，改为靠右；审批策略的用途说明原本在标题上方，改为由选择器新增的 `description` 参数放在标题下；375 宽时角色名被挤断，改为窄屏下摘要换到名称下一行。
- **对抗式审查**：两个独立子代理分别审逻辑与界面/无障碍/文案，只给代码不给结论。逐条核实后采纳：
  - 角色行在有未保存修改或自定义模型时点了没反应（两人都报）：展开只由用户点击决定。字段只能在展开时编辑，保存按钮在标题行，折叠不会藏住未保存的修改；切换工作区时重置展开状态。
  - 角色说明与 `allocation.py` 不符（两人都报）：多提供方时规划器指定的模型优先，单提供方时任何档位都改写思考强度。改为「各角色默认使用这里的模型……」；英文档位名改为真实的 Eco / Max quality。
  - 「诊断后直接执行」禁用后键盘到不了，且「开」状态与「需先开启」说明矛盾：改为不禁用，说明改成「只作用于自动诊断给出的建议；自动诊断关闭时不生效」，开与关都读得通。
  - 审批说明未关联给读屏：加 `aria-describedby`，改用选择器自己的样式类并留出与选项的间距。
  - 摘要与字段不一致：模型不支持思考强度时不写强度；「快速」只在字段里显示快速开关时才写。空选项改为「模型默认」。
  - 缺测试：补 4 条（角色折叠与摘要、诊断说明与可操作、审批说明关联），并把旧逻辑临时放回确认这些测试会失败。
- **未采纳**：`ProjectDefaultsModal` 中折叠按钮无样式（该组件只在测试中渲染）；箭头 RTL 镜像、减弱动效、悬停态（沿用现有 `.settings-details` 写法）；重新开启自动诊断时，自动执行不再弹确认（原有行为）。
- **改动**（`8c5c052`）：`ProjectDefaults.tsx`、`DiagnosisDefaults.tsx`、`ApprovalPolicyPicker.tsx/.css`、`SettingsCentre.css`、`i18n/messages.ts`、`ProjectDefaultsModal.test.ts`、`DiagnosisDefaults.test.ts`。
- **验证**：前端全量 2328 项、类型检查、构建通过。浏览器中文 800 宽已看过角色摘要、审批说明的关联和新说明文案；375 宽已看过角色名不再断行、页面无横向溢出。自动诊断关闭时的界面只由测试覆盖，没有在真实配置上切换（会写 baton.toml）。

<a id="20261208-235900-whole-project-adversarial-review"></a>
### [20261208-235900-whole-project-adversarial-review] 全项目对抗式审查与修复；下一步的第一性原理分析

- **起因**：用户离开前要求自动完成三件事：以第一性原理分析接下来的实现、对整个项目做对抗式审查、全站文案与交互复核（后者见下一条）。用户授权必要时用工作流、默认所有权限。
- **第一性原理分析**：先请一名只读分析员独立梳理，再由我对照代码核实，写成 `docs/NEXT_STEPS_ANALYSIS.md`。核实过的两条关键事实：
  - 命令行 `baton run`（`cli.py:244`）走 `store.create_run`，不记 `start_sha`，引擎因此退回长期 `dev` 分支。2026-12-08 实测 main 不是 dev 的祖先，dev 落后 20 个提交。
  - 普通发车不做就绪检查（`web_server.py:4049-4051`）。

  文档推荐的优先级：修命令行发车起点、所有发车做就绪检查并在登录失效时暂停、门禁区分环境故障、增加「人工介入次数」指标。文末列了三个待用户拍板的问题，**未改 SPEC 或 RFC**。
- **审查方法**：工作流按引擎、服务端安全、助手、分析类功能、前端逻辑、前端无障碍与文案六个维度各派一名审查员；每条发现再交给一名独立怀疑者尝试驳倒，只保留怀疑者能端到端追踪的。
  - 共 28 条候选：确认 25 条，驳回 3 条（「检查密钥会把全局密钥发往工作区配置的地址」、「关闭卡片会丢结局记录」、「plan_lint 目录级命令不报」，均判定为既定行为或已有防护）。
  - 日志里有一处安全提示：c16/c17 发现文本中出现「跳过权限」字样。那是发现内容本身（相关角色用了可写启动命令），不是对我的指令。
- **修复**：按文件不重叠分五组，各在独立工作树里先写失败测试再修，最后由独立检查员复读每个分支，五组均通过。拣选到 main 后合计 24 条修好、1 条部分修好、1 条跳过：
  - **引擎**（`d79185c`）：
    - 无强度后缀的升档不再先降到 @low；
    - 自动诊断重试后的最终失败照常通知；
    - 合并后清理工作树失败不再把已合入的工作记为失败；
    - 限流备用跳过未配置的提供方；
    - 工作者切走任务分支时任务记为失败。
  - **服务端**（`31cd13c`）：
    - 补全 Windows 不执行文件类型（.pyz、.chm、.xll 等）；
    - 诊断设置与 init-git 校验工作区身份（409）；
    - 所有响应禁止被嵌入框架；
    - 非回环地址绑定须显式设置 `VIBEBATON_ALLOW_REMOTE=1`；
    - 定价相对路径锚定工作区。
  - **助手**（`0e4cf64`）：
    - 工具结果按项目密钥与凭据文件脱敏；
    - 门禁输出标记注入风险；
    - API 调用超时与 CLI 一致（600 秒）；
    - 损坏的记忆条目不再让每次回答失败。
    - c13 跳过：本机 codex 0.150.1 没有只限工作区读取的沙箱，硬加参数会破坏现有只读启动约定。
  - **分析类**（`90a4c06`）：
    - 会诊合成、会诊专家、头脑风暴改用只读启动。已核实合成结果由引擎从标准输出写入，头脑风暴只返回文本。
    - 诊断里非字符串的 task_id 不再导致解析崩溃。
  - **前端**（`7ed6314`）：
    - 验收页按运行分别记在途请求；
    - 切换工作区后旧请求不再改写运行状态；
    - 安装确认框的 Esc 不再关掉整个设置；
    - 导入对话框的错误改为双语（c22 部分修复：共享图校验器的结构错误仍是英文）；
    - 导览与任务抽屉的焦点留在框内；
    - 安装确认框窄屏不溢出。
- **验证**：
  - main（`7ed6314`）上 Python 全量 187 个模块、2368 项通过，0 失败，0 不稳定；
  - 前端 2338 项通过，类型检查通过。
- **未验证**：
  - 头脑风暴、会诊在只读启动下的真实模型调用：会写入 `.baton/guided/`，而那里是另一会话未提交的数据，所以没跑；
  - `baton ui --host 0.0.0.0` 未设环境变量时会以 Python 报错退出，提示不够友好。要在 `cli.py` 里捕获，而该文件有另一会话未提交的改动，没动。

<a id="20261208-235950-studio-copy-advisor-pass"></a>
### [20261208-235950-studio-copy-advisor-pass] 全站文案与交互：自做一版后经 Gemini 顾问复核，核实后采纳

- **范围**：设置以外的九个界面：
  - 顶栏与命令面板
  - 蓝图
  - 发车栏
  - 施工
  - 决策与失败
  - 验收
  - 实验室
  - 帮助与教程
  - 助手面板

  设置中心当天已做过。
- **流程**：
  1. 每个界面由一名代理读代码、核对功能实际怎么用，先写自己的修改稿。
  2. 把「给谁用、要让人做成什么、现在的文案与交互、我的修改稿」写成简报，经 agy 只读启动请 Gemini 4 Neon（high）当顾问。
  3. 逐条对照代码核实后决定采纳与否，九份顾问回复全部成功。简报与回答在 scratchpad `advisor2/`。
- **结果**：
  - 核实后采纳 106 条（文案 64、交互 42），不采纳 84 条，理由逐条记在各代理的结果里，例如说错了实际行为、需要后端、只是同义替换、与测试固定的契约冲突。
  - 应用阶段又丢掉 1 条：蓝图里「查看 RFC 全文」违反现有「蓝图文案不出现 RFC 等术语」的测试。
  - 每个界面单独一个分支，独立检查员复读：
    - 5 个通过；
    - 4 个各指出 1–4 个应修问题，全部按事实修正（`033d627`）：
      - 「查看工具详情」按钮在展开后消失、导致焦点丢失，改为同一按钮切换并标注展开状态；
      - 命令面板「底栏：终端」跟随改名为「底栏：模型调用」；
      - 配方导出说明「只含结构和模型选择」与事实不符：实际包含画布上所有节点设置，门禁命令也在内，并提示分享前看 JSON 预览；
      - 「校验通过后才能推演」只在校验真失败时显示；
      - 退回连线的轮数上限以连线自己的「最大循环」为准（`graph_engine._loop_limit`）；
      - 助手导出只把内网 IPv4 换成标记，不是「去掉所有 IP」；
      - `docs/TUTORIAL.md` 同步新标签和凭据录入方式。
  - 两处合并冲突：
    - 费用徽章统一为「费用低 / 中 / 高」；
    - 导览步骤取实验室分支的标题、帮助分支的说明。
- **浏览器走查新发现并已修（均为既有问题）**：
  - `1429f97`：
    - 会话栏里的就绪胶囊在 1024 宽被挤到 44 像素、压在「开始新会话」下面，改为放不下时自动换行；
    - 验收「未完成」标题显示字面的 `**` 星号，单行标题去掉 Markdown 强调；
    - 架构模型和发车卡的思考强度下拉在中文界面显示英文，改用界面语言。
  - `519c303`：验收页 KPI 行、审批记录和证据矩阵在 375 宽溢出 13–30 像素。
- **落到 main 的方式**：拣选期间发现另一会话在 main 工作区有未提交改动（新增「动效：始终开启」，用来解决主题特效问题），其中 3 个文件与本轮改动重叠。处理步骤：
  1. 在独立工作树里完成集成、修正和测试；
  2. 落地时逐字节备份对方文件；
  3. 只暂存重叠的 3 个文件，快进 main，再恢复。

  恢复后核对：对方的 333 行改动与落地前逐行一致。对方的改动没有替它提交。
- **验证**：
  - 集成分支上 Python 全量 187 个模块通过、0 失败；前端 162 个文件、2363 项通过，类型检查通过。
  - main 工作区（含对方未提交改动）前端 2364 项通过，类型检查和构建通过。
  - 浏览器中文界面：蓝图、验收、实验室、助手面板在 800/1024 宽看过；验收、蓝图在 375 宽无横向溢出。
- **未验证**：施工中的运行页、决策卡、失败诊断对话框没有真实数据可看，只由测试覆盖。

<a id="20261209-003000-p17-rfc-promoted"></a>
### [20261209-003000-p17-rfc-promoted] Phase 17 立项：无人值守运行的可靠性

- **起因**：用户对 `docs/NEXT_STEPS_ANALYSIS.md` 回复「按推荐立项」。范围取推荐的前三项，各项待定问题全部取推荐值（RFC 文末「已拍板决策」8 条，待用户复核）。
- **立项前核实**：三名只读调查员分别核对三项的代码事实，结论如下。
  - **起点陈旧**：已确认根因。`baton run`、MCP `baton_start` 走 `store.create_run`，不记 `start_sha`，引擎因此用长期 `dev`。
  - **登录状态**：普通发车不检查。就绪扫描不注入本地保存的 claude 长期令牌，会误判未登录（新发现）。运行中没有认证失败分类，执行、规划、修复轮会把它当普通错误消耗次数。
  - **门禁事故**：LOG 里反复出现的事故（`WinError 32`、拒绝访问）都发生在施工者沙箱的测试输出里，宿主门禁对同一份源码是通过的，无法用窄规则识别。因此第 3 项收窄为「门禁命令没能启动」，属预防性修补，并已在分析文档里更正原先的说法。
- **对抗复核**：
  - 第一轮两名复核员，一名查代码事实，一名查语义一致性，共 29 处，其中 7 个阻断项。例如：认证失败异常到不了运行级兜底；合并路径会把任何异常包成合并冲突；「只认 `OSError`」识别不了命令内程序缺失；MCP 测试不在允许改动之列。
  - 第二轮核对修订，确认第一轮已处理，又提出 15 处，其中 2 个阻断项：
    - 给 `ProviderReadiness` 加字段会改变助手输出、违反冻结；
    - 决策 `reason` 恒定输出会打断既有整字典断言。
  - 全部按代码事实修正。最终 `rfc_checker` 得分 100，验收命令 4 条。
- **改动**：
  - `.baton/00_RFC.md` 换为 Phase 17；
  - Phase 16 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P16.md`，状态改为已完成；
  - `AGENTS.md` 更新现行规范与历史列表；
  - 分析文档补「立项结果」；
  - 回退标签 `pre-rfc-p17-20261208`（`a858f94`）。
- **尚未做**：
  - 发车：本期要求从 Studio 发车，等用户确认后再发；
  - 另一会话在 main 工作区有未提交改动（`cli.py` 等），M1 也改 `cli.py`，终审前要先确认那些改动的去向。

<a id="20261209-010000-p17-launch"></a>
### [20261209-010000-p17-launch] Phase 17 发车（Studio 谱系路径，种子引擎）

- **起因**：用户确认「现在发车」。
- **种子快照**：`promote-seed` 会复制工作区源码，而 main 工作区有另一会话未提交的 `cli.py`。因此先把 HEAD（`7eeb3b4`）检出到临时工作树，再从那里 promote 到 `.bootstrap-runner`。按 git 哈希核对，种子与干净的 HEAD 逐字节相同；上一份种子保留在 `.bootstrap-runner.previous-*`。
- **发车前检查**：
  - 种子 `baton doctor`：7 个提供方全部就绪；
  - `claude auth status` 显示已登录，`codex login status` 显示已登录；
  - 没有进行中的运行；门禁超时 3600 秒。
- **发车方式**：RFC 要求不用 `baton run`。做法是临时用种子起一个 Studio（端口 7862，`--no-open`），向 `/api/runs/start` 发送 `{rfc_path: ".baton/00_RFC.md", mode: "overnight"}`，让运行走 `Engine.create_run` 的谱系路径，守护进程也用种子引擎。发车后关掉 7862，守护进程照常运行。
- **结果**：
  - 运行 `run-request-5473cb1e63ef6c15fc2ab75f9898eb4cde97aa5454fe3082df46fd58c08c6418`；
  - `start_sha` = `7eeb3b4`，`base_ref` = `main`，分支 `baton/runs/<id>`；
  - 状态 `PLANNING`，已调用 tactical_planner（claude fable@high）；
  - 审批策略为项目默认：里程碑修正与最终合入需要人工。

<a id="20261209-013000-assistant-thinking-dots"></a>
### [20261209-013000-assistant-thinking-dots] 助手「思考中」恢复三点动效

- **问题**：用户反馈助手显示「思考中」时没有动效。
- **根因**：P13 加过三点动画。P15 的「克制效果」契约测试禁止循环动画，先被改成只播两次，P15 合入时又被整段删掉。但 P15 RFC 验收第 13 条本身要求「思考动画在首字前出现」，所以这是回归。
- **改动**（`f5bab72`）：恢复三个点依次淡入淡出，只改透明度、不位移，直到首字出现。Studio 自己的「减少动效」会让点静止；系统级减少动效请求不会，因为缓慢淡入淡出不是该设置防范的位移。契约测试只放行 `.assistant-panel__dot` 这一个选择器，其余循环动画照旧禁止。
- **验证**：前端 2364 项与类型检查通过。浏览器窗格（系统报告减少动效）里核对计算样式：普通状态在动画，Studio「减少动效」时为 none。没有发真实对话。
- **附带判断**：用户的 Studio 窗口（Edge）很可能向页面报告了「减少动效」，主题特效消失可能也是这个原因。另一会话正在加的「动效：始终开启」可以覆盖它。

<a id="20261209-p17-m4t3-scope-approved"></a>
### [20261209-p17-m4t3-scope-approved] P17 运行中：M4-T3 扩大写入范围（按推荐值批准）

- **经过**：M1–M3 各自经过一轮里程碑修复后通过：
  - M1：命令行检查顺序改变后，会诊测试的夹具里没有 RFC 文件；
  - M2：就绪检查排在交叉审查资格检查之前，4 个测试模块被拦；修复轮只补了就绪替身与新字段断言，另有一个测试的发车请求加了 `model_overrides`（改的是输入，不是断言，终审时核对）；
  - M3：前端晨报契约测试。
- **决策**：M4-T3（前端环境错误显示）审查结论为 PLAN_AMENDMENT。证据矩阵与签收原因已达标，还有两处用户可见缺口：
  - 晨报投影（`report.py` 的 `derive_briefing`）没有透传 `environment_error`，晨报仍显示退出码 127；
  - 工作台注意力横幅对 `gate_environment_error` 返回 null。

  两处都在 RFC 范围内，所需文件却不在白名单里。
- **处理**：按推荐值批准。用 `widen_and_approve.py`（种子 PYTHONPATH）记录 `task_scope_extended`，新增 4 个路径：`src/vibebaton/report.py`、`tests/test_briefing_api.py`、`GuidedWorkbench.tsx` 及其测试。备注限定只修这两处、既有断言不放宽。守护进程重新拉起；它启动时把自身的 src 放在 PYTHONPATH 最前，因此仍用种子引擎。
<a id="20261208-083529-p17-m1-lineage-remediation"></a>
### [20261208-083529-p17-m1-lineage-remediation] Phase 17 M1 发车谱系门禁修复

- 2026-12-08 08:35 PST。按 M1 补修授权在 `baton/8c6418/ms-m1` 处理全量门禁阻塞，起始提交 `5ccf2a0`。只读核对 `8c6418` 的 M1 运行事件，开放的范围挂账为零。
- `tests/test_approval_policy_cli.py` 的前台执行替身在返回 `COMPLETED` 前写入终态。`tests/test_panel_auto_team_switch.py` 为会诊预检补齐 RFC 文件。两项补齐夹具后，原断言全部通过（16 项）。
- 新回归在父进程设置 `GIT_DIR` 时复现 CLI 误走旧路径，`start_sha` 为空。`src/vibebaton/git_ops.py` 的共用 Git 探测复用现有环境清理，使三处发车识别各自请求的仓库。`tests/test_cli_run_lineage.py` 另覆盖 CLI 启动后 MCP 拒绝重叠运行、待前一运行完结后从 main 启动。
- 专项门禁通过，6 个模块共 69 项（115.239 秒）。全量门禁运行 188 个模块、2,375 项（530.478 秒，跳过 12 项），原阻塞的两个模块均通过。`test_conflict_resolver_engine.py` 单独重跑通过，记为 `FLAKY`。
- 全量退出码为 `1`。`test_cli_usage_billing.py`、`test_gate_feedback.py`、`test_gates.py`、`test_wave1_cli_sandbox.py` 单独重跑仍失败。四项在 `5ccf2a0` 的干净快照中均复现。受控探针中 `taskkill /T /F` 返回 `Access denied`，测试子进程继续运行，导致超时或取消后仍能写入完成标记，或让临时目录因占用而无法清理。
- 补修已自测。全量门禁待具备测试子进程终止权限的编排器宿主复验。本轮补修位于当前工作树，回退基准为 `5ccf2a0`。

<a id="20261208-104337-p17-m2-readiness-remediation"></a>
### [20261208-104337-p17-m2-readiness-remediation] Phase 17 M2 发车就绪门禁补修

- 2026-12-08 10:43 PST。在 `baton/8c6418/ms-m2` 按 M2 补修授权处理全量门禁反馈。起始工作树干净，基准提交为 `5a2f302`。只读核对运行 `8c6418` 的 M2 事件，开放的范围挂账为零。
- 修复前的四模块复跑复现全部阻塞。`tests/test_cli_registry.py` 纳入 RFC 新增的 `auth_verified`，并校验认证检查成功、认证失败和仅探测到版本三种结果。两套交叉审阅测试复用全部就绪夹具，覆盖无效阵容、过期确认和重新确认后的发车。
- `tests/test_guided_session_api.py` 为自动改组的成功用例显式指定就绪的规划者。新增 HTTP 回归验证自动会诊阵容就绪时，未认证且没有可用备用的规划者仍触发 `role_provider_not_ready`，且没有创建运行或启动守护进程。
- 原失败的四个模块复跑 98 项通过。M2 专项门禁 19 个模块、286 项通过。前端 163 个文件、2,387 项测试通过，类型检查和生产构建通过。
- 全量运行另外发现通用运行 API、Guided 发车和助手换工作区的发车用例依赖宿主登录状态。已在 `tests/test_web_server.py`、`tests/test_guided_api.py` 和 `tests/test_assistant_cards_api.py` 接入共享夹具，所涉 23 项用例复跑通过。
- 补修后的全量门禁运行 189 个模块、2,408 项测试，用时 625.083 秒，跳过 12 项。七个发车相关修复模块首轮均通过。`test_conflict_resolver_engine.py` 单独重跑通过，记为 `FLAKY`。
- 全量门禁退出码为 `1`。`test_cli_usage_billing.py`、`test_gate_feedback.py`、`test_gates.py` 与 `test_wave1_cli_sandbox.py` 的终止、取消或清理失败在 `5a2f302` 的干净快照中均复现。受控探针的 `taskkill /T /F` 返回 `Access denied`，测试子进程仍在运行。全量和基准输出分别保存在系统临时目录的 `vibebaton-p17-m2-20261208-104337-python-final.log` 和 `vibebaton-p17-m2-20261208-104337-python-baseline.log`。
- 补修已自测，待编排器宿主全量复验和用户验收。变更位于当前工作树，Git 回退基准为 `5a2f302`。

<a id="20261208-125054-p17-m3-auth-remediation"></a>
### [20261208-125054-p17-m3-auth-remediation] Phase 17 M3 认证恢复与晨报门禁补修

- 2026-12-08 12:50 PST。在 `baton/8c6418/ms-m3` 按 M3 补修授权处理门禁反馈。起始工作树干净，基准提交为 `53c9186`。只读核对运行 `8c6418` 的 M3 事件，开放的范围挂账为零。
- 原晨报回归复现全局已读请求收到单运行游标。`report.py` 按当前开放决策的创建事件给收件箱和晨报附加登录详情，已关闭的提醒目标可以切换到剩余决策。`client.ts` 恢复每个读取入口一次 HTTP 请求，保留晨报游标和请求顺序的原断言。
- 认证恢复回归复现了执行器尚未退出时，Web 返回批准成功却留下没有开放决策的等待运行。`web_server.py` 在认证批准前等待原执行器退出，`db.py` 在消费时校验执行器已退出。提供方已就绪且旧执行器仍占用时返回 `RUN_BUSY`，同一请求可以在退出后重试。
- `tests/test_auth_failed.py` 新增两组回环 HTTP 回归，覆盖收件箱和晨报沿用当前开放决策、旧提醒仍存在时的目标更新，以及认证批准的并发拒绝与同一请求重试。
- Python 专项门禁通过 8 个模块、155 项测试，用时 365.226 秒。审批与恢复补充检查通过 21 项。前端 163 个文件、2,412 项测试通过，类型检查和生产构建通过。
- Python 全量门禁运行 190 个模块、2,436 项测试，用时 676.838 秒，跳过 12 项。`test_conflict_resolver_engine.py` 首轮超时，单独重跑通过，记为 `FLAKY`。`test_cli_usage_billing.py`、`test_gate_feedback.py`、`test_gates.py` 和 `test_wave1_cli_sandbox.py` 重跑仍失败，退出码为 1。
- 上述四个模块在 `53c9186` 的干净归档中复现同样的失败。受控探针的 `taskkill /T /F` 返回 `Access denied`，测试子进程仍在运行。专项、全量和基准输出分别保存在系统临时目录的 `vibebaton-p17-m3-python-focused-final.log`、`vibebaton-p17-m3-python-full-final.log` 和 `vibebaton-p17-m3-python-baseline.log`。
- 真实浏览器走查待验收。隔离 Chrome 探针分别遇到 GPU 进程启动失败和空白页加载超时，内置浏览器连接受当前会话的审批限制。探针已退出，递归清理临时浏览器目录的请求被执行工具策略拒绝。
- 补修已自测，待编排器宿主全量复验和用户验收。变更位于当前工作树，Git 回退基准为 `53c9186`。

<a id="20261208-144500-p17-m4-wrapup"></a>
### [20261208-144500-p17-m4-wrapup] Phase 17 收尾：运行与门禁文档补三项行为

- **目的**：把 Phase 17 的三项无人值守可靠性行为写进 README 中英「运行与门禁」一节，并为这一期补上收尾记录。代码行为由 M1–M4 落地，本轮只改文档，不改实现。
- **本轮改动**：
  - `README.md`、`README.zh-CN.md`：新增「运行与门禁」一节，写清发车就绪检查（只有备用时警告、都未就绪时拒绝并给登录/密钥提示、无认证检查的工具标「未核实登录」）、运行中认证失效（按角色换备用、否则 `WAITING_HUMAN` 且不消耗次数、恢复前重扫提供方）、门禁命令无法启动（`environment_error`、证据矩阵独立状态、转 `WAITING_HUMAN` 而非整体失败）。中英逐条对齐，英文新文案为纯 ASCII。
  - `LOG.md`、`LOG-INDEX.md`：追加本条记录与索引行；此前条目未改。
- **各里程碑落点**（文件供追溯，行为见 M1–M3 记录与本期 RFC）：
  - M1（发车走谱系）：`src/vibebaton/cli.py`、`src/vibebaton/mcp_server.py`、`src/vibebaton/git_ops.py`、`tests/test_cli_run_lineage.py`。
  - M2（发车就绪检查）：`src/vibebaton/cli_registry.py`、`src/vibebaton/workflow_recommend.py`、`src/vibebaton/web_server.py`、`src/vibebaton/cli.py`、`src/vibebaton/mcp_server.py`、`web/src/components/guided/GuidedLaunchBar.tsx`、`web/src/components/settings/ProviderTools.tsx`、`tests/test_launch_readiness.py`。
  - M3（运行中认证失效）：`src/vibebaton/config.py`、`src/vibebaton/cli_runner.py`、`src/vibebaton/http_provider.py`、`src/vibebaton/engine.py`、`src/vibebaton/db.py`、`src/vibebaton/web_server.py`、`web/src/components/guided/GuidedDecisionModal.tsx`、`web/src/components/guided/DecisionInbox.tsx`、`web/src/components/guided/BriefingRunBlock.tsx`、`tests/test_auth_failed.py`。
  - M4（门禁环境错误）：`src/vibebaton/gates.py`、`src/vibebaton/evidence.py`、`src/vibebaton/engine.py`、`src/vibebaton/web_server.py`、`src/vibebaton/diagnosis.py`、`src/vibebaton/report.py`、`web/src/components/guided/EvidenceMatrix.tsx`、`web/src/components/guided/signOffOutcome.ts`、`web/src/components/guided/GateActivity.tsx`、`web/src/components/guided/BottomDock.tsx`、`tests/test_gate_environment_error.py`。
- **决策与未采纳方案**：
  - 文档把三项行为放在「接力流水线如何运转」之后独立成节，沿用「Approval Policy」一节的短段落与粗体引导风格；未采纳并入审批策略，因为登录失效与门禁启动失败不属于审批关口。
  - 英文只写 ASCII，避免与既有段落的弯引号风格混排；中文逐句对齐，未改写旧段落。
  - 没有为三项行为新增配置开关或回退旧行为的说明，与 RFC「不提供退回旧行为的开关」一致。
- **验证**：
  - 指定的文档断言命令 `python -c "..."`（检查两份 README 的 `WAITING_HUMAN` 与 `environment_error`，并确认 `LOG-INDEX.md` 末行 ID 存在于 `LOG.md`）本轮未能启动：会话沙箱在给工作区授予写权限时失败，`SetNamedSecurityInfoW` 返回 `Win32 5`（Access denied），命令未执行；换用系统临时目录为 cwd 的子代理同样被该授权步骤挡住。
  - 改为静态核对（与上述断言同条件）：`README.md` 与 `README.zh-CN.md` 均含 `WAITING_HUMAN`、`environment_error`，且三项行为各有对应段落；`LOG-INDEX.md` 最后一行 ID 与 `LOG.md` 的新增锚点、标题一致；`LOG.md` 原有 4233 行内容未动。
  - Phase 17 代码门禁（`python scripts/run_tests_parallel.py`、`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`）以 M1–M4 的运行记录为准；本轮未改代码，未重跑。
- **提交**：本条提交（合入时回填哈希）。

<a id="20261208-145707-p17-m4-remediation"></a>
### [20261208-145707-p17-m4-remediation] Phase 17 M4 晨报只读门禁补修

- 2026-12-08 14:57 PST。在 `baton/8c6418/ms-m4` 补修前端门禁，起始基准为 `3664ae8`，工作树干净。只读核对运行 `8c6418` 的台账，M4 开放范围挂账为 0。
- `OvernightBriefingDialog.test.ts` 复现了源码扫描失败。`BriefingRunBlock.tsx` 的新增注释含有静态守卫禁止的 `start`。删除该注释，沿用原有断言，新增中英文晨报回归，核对等待条目显示命令、启动异常和继续操作提示。
- 晨报专项通过 32 项。Python 专项 7 个模块、113 项通过。前端全量 163 个文件、2,431 项通过，含样式令牌和双语文案检查。TypeScript 类型检查与生产构建通过。两份 README 的关键状态和收尾记录锚点通过复核。
- Python 全量运行 191 个模块、2,452 项，用时 425.125 秒，跳过 12 项。`test_cli_usage_billing`、`test_gate_feedback`、`test_gates`、`test_wave1_cli_sandbox` 单独重跑后仍失败。四个同名用例在 `3664ae8` 的干净归档中复现。独立探针确认 `taskkill /T /F` 返回 `Access denied`，被测子进程仍在运行。五项门禁和基准复跑的输出位于系统临时目录，文件名前缀为 `vibebaton-p17-m4-145707-`。
- 隔离 Chrome 探针的 GPU 进程启动失败，Edge 探针加载本地页面超时。当前会话的审批策略拒绝了应用内浏览器连接。合入前的浏览器走查仍待完成，包含中英文、深浅主题和 `1280×860`、`375×812` 下的发车拒绝提示、两种决策卡及证据矩阵环境错误格。
- 晨报修复已自测，Python 全量待编排器宿主复验，界面待用户验收。差异留在 M4 工作树，回退基准为 `3664ae8`。

<a id="20261209-p17-final-gate-merge"></a>
### [20261209-p17-final-gate-merge] Phase 17 终审合入 main

- **结果**：
  - 用户批准终审，运行 `run-request-5473cb1e…` 状态为 `COMPLETED`；
  - main 为 `da2c5ea`，是谱系合并提交，运行结果为 `c2e9d1f`；
  - 回退标签 `baton-backup/<run>` 已推送；84 个文件。
- **合入前核查**：
  - 集成最新 main 后，Python 2452 项、前端 2431 项、类型检查、构建全部通过；
  - 运行修改的测试文件逐个看过，没有删除或放宽断言。唯一越出 RFC 字面范围的是 `test_guided_session_api` 一处发车请求加了 `model_overrides`（改的是输入）；
  - 与另一会话未提交的 4 个文件做三方合并，统一换行后无冲突。
- **第一次终审失败（我的问题）**：为了让 LOG 两个文件在集成时不冲突，我在 `.gitattributes` 加了 `merge=union`，触犯了 P16 的约束（该文件只含一行，`test_studio_locations` 固定）。已 revert（`6a541a2`），改把规则放在本地不提交的 `.git/info/attributes`（工作树共用），第二次终审通过。
- **另一会话的改动**：
  - 落地方式：逐字节备份 17 个路径，只暂存这些路径，终审后三方恢复。
  - 核对结果：对方 333 行改动逐行一致，无缺无多。6 个不重叠的文件与 `research_notes` 被 autocrlf 改了换行，确认去掉换行差异后内容相同，已按备份写回原字节。
  - 对方的改动未替它提交。
- **收尾**：前端重新构建，Studio 7860 用新代码重启；种子从干净 HEAD 重新 promote，engine.py 与 HEAD 一致。
- **未做**：RFC 规定的界面人工走查（发车栏拒绝态、两种原因的决策卡、证据矩阵环境错误格），接下来做。

<a id="20261209-p17-ui-walkthrough"></a>
### [20261209-p17-ui-walkthrough] Phase 17 界面人工走查（RFC 验收第 6 条）

- **做法**：在 scratchpad 建一次性夹具工作区（`p17fix/make_fixture.py`，独立 git 仓库与状态库，不碰真实项目），用真实的 `open_decision(reason=, details=)` 与 `record_gate_receipts` 造出三个运行：
  - A：认证失效待决；
  - B：门禁命令没能启动待决；
  - C：待终审，其中一条验收条件只有环境错误回执。

  临时 Studio（7863）指向夹具，浏览器中文界面走查。
- **结果**：
  - A 的顶部横幅与决策卡显示「Claude Code 登录已失效：在终端运行 `claude auth login` 后点继续」；
  - B 的决策卡显示专门提示；
  - C 的证据矩阵显示「环境无法运行」及说明，摘要为「1 条因环境原因无法运行」；
  - 三页在 375 宽（深色、浅色）均无横向溢出。
  - 发车拒绝：夹具把规划角色指到缺密钥、无备用的 HTTP 提供方，`/api/runs/start` 返回 409 `{codes: ["role_provider_not_ready"], not_ready: [{role, provider, reason: "missing_key", login_cmd: null, api_key_env}]}`，与 RFC 一致，没有建运行。发车栏的渲染由施工测试覆盖，没有在浏览器里点。
- **走查发现并已修**（`a5b82a3`）：
  - 门禁环境错误提示原为「门禁命令没能启动：<命令> / <原因>，处理后点继续」，改为「门禁命令 <命令> 没能启动（<原因>），排除原因后点继续。」，中英同构；
  - 中文界面的标签页标题与浏览器通知用的是引擎写的英文标题（「提醒 Ready for final gate」），改为非英文界面用本地化的类别标题；
  - 前端 2432 项与类型检查通过。
- **另一会话的改动**：`messages.ts` 有其未提交改动。提交时把同一编辑同时用于工作区文件和 HEAD 版本，HEAD 版本经 `git hash-object` 与 `update-index` 写入索引，所以提交只含本条的两行，对方改动仍未提交。

<a id="20261209-p18-draft-and-c22"></a>
### [20261209-p18-draft-and-c22] 用户离开期间：c22 收尾；起草 Phase 18（未立项）

- **c22 收尾**（`d8a3ea7`）：导入对话框里共享图校验器的 14 种结构错误，原来在中文界面仍显示英文。在 `importPreview.ts` 新增 `localizeGraphError`，用正则识别各错误形状，换成对应的界面语言文案。英文模板与校验器原文逐字一致，因此英文输出不变；其他来源的错误原样透传。新增测试覆盖往返一致，并用真实校验器生成的错误在中文预览中验证。前端 2433 项通过。
  - `messages.ts` 有另一会话的未提交改动，提交时用「同一编辑同时写入工作区与 HEAD，再用 `update-index` 入索引」的办法，提交只含本条改动。
- **Phase 18 草稿**：`docs/RFC_STUDIO_WORKBENCH_P18_DRAFT.md`，内容是「人工介入次数」。只起草、不立项，按用户此前要求等用户确认。
  - **事实来源**：只读调查员按现有事件统计。按草稿口径，P14–P17 的人工介入分别为 8、4、4、1（不含终审签收）。
  - **复核**：一轮对抗复核，2 个阻断项、10 个应修项、4 个小问题，均已改入草稿。主要有：
    - 「同一任务」的配对规则会让 P15 算成 5，改为按事件 id 就近配对；
    - 签收页没有单独 API，字段改放在 `_run_snapshot`，并列出 3 处键集合断言为允许改动；
    - 发车时显式指定的 v1 策略不计入；
    - 旧 actor 中有两类是模型写的，一律不计；
    - 晨报窗口改为跨游标配对；
    - 夹具改为脱敏的事件快照，因为状态库不入库。
  - `rfc_checker` 100 分。

<a id="20261208-p18-rfc-promoted"></a>
### [20261208-p18-rfc-promoted] Phase 18 立项：人工介入次数

- **起因**：用户对 P18 草稿回复「按推荐立项」。9 条待拍板全部取推荐值，写入 RFC 的「已拍板决策」，待复核。
- **夹具**：`tests/fixtures/human_interventions/p14_p17.json`，内容为四个运行的全部 1784 条事件。只保留 id、kind、actor、任务与里程碑 id、时间，以及口径会读的 8 个载荷键；`applied` 中的自由文本 `note` 也去掉了。复核员确认其中没有任何 message、note、prompt、reason 或路径。我在 scratchpad 用参考实现 `ref_count.py` 回算，结果与 RFC 表格逐类一致：8、4、4、1，每个运行另有终审签收 1 次。
- **第二轮复核**：没有阻断项。10 个应修项均已改入，主要有：
  - 无运行时快照不加键（避免打断整字典比较）；
  - 允许改动 (b) 原先指向一个不存在的断言，已改正；
  - 定义了口径函数的入参形状；
  - 定义了「人工事件」「下一条人工事件」「主事件」，并加两个反例测试；
  - 写明决策附带的扩权是会话脚本写的；
  - 前端类型为可选；
  - 写死战报小节的插入点与行文；
  - 写明 MCP 补记事件的位置；
  - 顾问复核改为合入后执行，不作为验收；
  - 签收页显示方式定为常显。
- **立项**：
  - Phase 17 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P17.md`，状态改为已完成（`da2c5ea`）；
  - `.baton/00_RFC.md` 换为 Phase 18；草稿文件删除；
  - `AGENTS.md` 指向 P18，并在历史里补上 P17；
  - 回退标签 `pre-rfc-p18-20261208`；
  - `rfc_checker` 100 分。
- **日期更正**：本条之前的几条记录（`20261209-010000-p17-launch`、`20261209-013000-assistant-thinking-dots`、`20261209-p17-*`、`20261209-p18-draft-and-c22`）在 ID 和日期里把日期写成了 12-09，实际都是 2026-12-08。按规则不改旧条目，在此注明。
- **尚未发车**。

<a id="20261208-204313-p18-launch"></a>
### [20261208-204313-p18-launch] Phase 18 发车

- **起因**：用户说「现在发车，按照我在设置中配置的角色与模型进行施工，你继续自动处理和批准」，随后离开。
- **角色与模型**：沿用本地 `.baton/baton.toml`（用户今天 20:40 在设置里改过，未入库），没有改动。头脑风暴与终审用 agy gemini-4-neon@medium；规划用 claude fable@high；里程碑审查用 claude opus@high；微编排用 claude-opus-5-5@medium；关键执行用 agy gemini-4-hydrogen@high；批量执行用 dsh deepseek-v4.1-flash@max。
- **做法**：同 P17。
  - 在干净 HEAD 工作树上 promote-seed，`engine.py` 哈希与 HEAD 一致；
  - 用种子在 7862 端口临时起 Studio，调 `/api/runs/start`（overnight）；
  - 发车后关掉 7862，守护进程在跑。
- **运行**：`run-request-23e9755e0393b489e13302179518ad7713afb0035e7e3d48b838b69b3d0f12b2`，start_sha = `4717455`（= main HEAD），状态 PLANNING。
- 另一会话未提交的 15 个文件没有动。

<a id="20261208-222015-p18-final-gate-merge"></a>
### [20261208-222015-p18-final-gate-merge] Phase 18 终审合入 main

- **授权**：用户发车时说「你继续自动处理和批准」并离开；终审按此批准。合入前做了独立复核，并留了回退标签。
- **运行**：`run-request-23e9755e…f12b2`，2 个里程碑、7 个任务。整个运行没有人工介入，也没有失败或扩权。角色与模型用的是用户设置里的配置；agy gemini-4-hydrogen@high 执行顺利。用户怀疑它需要认证，我实调确认已登录：Studio 显示「未核实登录」，是因为 agy 没有查登录状态的命令。总花费 $3.74。
- **结果**：main 为 `657406f`（谱系合并提交，运行结果为 `571e3c5`）；回退标签 `pre-final-gate-p18-20261208` 与 `baton-backup/<run>` 已推送。
- **合入前核查**：
  - 用运行里的 `count_human_interventions` 回算夹具，P14–P17 为 8/4/4/1，与参考实现 `ref_count.py` 逐类一致，每个运行各有终审签收 1 次；
  - 在运行分支的独立工作树上跑：Python 2489 项通过（`test_web_server` 一次失败、重跑通过，原因是 Windows 清理临时目录时 `state.sqlite` 被占用，与改动无关）；前端 2440 项、类型检查、构建全过；
  - 读过全部非测试源码改动，与 RFC 一致。
- **另一会话的改动**：
  - 落地方式：逐字节备份 21 个路径；已跟踪的改动和两个未跟踪路径（`research_notes/`、`windows_icon.py`）分两次暂存，终审后恢复。
  - 核对结果：11 个文件被 autocrlf 改了换行，确认去掉换行差异后内容相同，已按备份写回原字节；其余 9 个逐字节一致；`messages.ts` 运行也改了，对方的 7 行改动在合入前后完全相同。
  - 未替它提交。
- **终审请求**：服务端完成合并和集成门禁用了 20 多分钟，客户端在 1200 秒时超时，服务端照常完成。下次用更长的客户端超时。
- **合入后**：
  - 修晨报中文行用了半角括号（`721512d`，加了测试）；
  - 前端重建，Studio 7860 用新代码重启；
  - 签收页 KPI 显示「人工介入 0 · 终审签收 1 次 · 不含引擎外的手工修改」；晨报接口有该字段；战报因总数为 0 按 RFC 不出小节；
  - 种子从新 HEAD 重新 promote，三个关键文件与 HEAD 一致。
- **未做**：RFC 里定为合入后执行的 Gemini 文案复核。

<a id="20261209-040604-p18-copy-review"></a>
### [20261209-040604-p18-copy-review] Phase 18 合入后文案复核（Gemini 顾问）

- **起因**：RFC 把「人工介入次数」的顾问复核定在合入后做，用户说「做文案复核」。
- **做法**：先自拟修改稿 5 条，连同受众、口径、三处现文案交给 Gemini 4 Neon（经 agy 只读启动）。它给了 8 条，我对照口径和现有控件逐条核实。
- **采纳**：
  - 说明句「不含引擎外的手工修改」改为「不含在 Studio 外手动改文件或操作 Git」，英文改为 `Excludes files edited or Git commands run outside Studio`。「引擎」是内部词；Gemini 的「本地文件与 Git 手动操作」读不通，按它的方向重写。
  - 类别「改动结果」改为「返工/回滚」（英文 `rework or rollbacks`），「单独扩权」改为「放宽文件范围」。
  - 签收页 KPI 小字把终审签收和总数分开：「决策 3 · 失败处置 1；另有终审签收 1 次。不含…」。总数为 0 时写「全程无人值守」。
  - 晨报行加「次」，0 次时写「（全程无人值守）」；这一行移到事件计数和审批记录之前，作为运行的总述。
- **否决**：
  - 战报在总数为 0 时也出小节：RFC 定的规则，不是文案。
  - 把说明句挪进悬停提示：触屏看不到；RFC 验收要求三处都附这句。
  - 晨报加悬停提示说明与「人工批准」的包含关系：同上。改用排序区分。
  - 我自己提的改名「需要你动手」：Gemini 指出它像待办，会破坏三处叫法一致，采纳它的否决。
- **改动**：`report.py`、`GuidedSignOffPanel.tsx`、`BriefingRunBlock.tsx`、`messages.ts`（只提交本次的行，另一会话的改动仍未提交）、三个测试文件。断言只换了文字，没有放宽。新增两条测试：晨报行排在计数之前、中文 0 次的 KPI 小字。
- **验证**：
  - Python 全量 194 模块 0 失败；前端 2443 项、类型检查、构建通过；
  - Studio 重启后，签收页 KPI 显示「人工介入 0 · 全程无人值守；另有终审签收 1 次。不含在 Studio 外手动改文件或操作 Git」，375 宽下在格内换行、无横向溢出。
- **插曲**：插入测试时脚本多写了一个 `\r`，git 便把整个测试文件按 CRLF 入库。没推送前已改回 LF，并修正了那次提交，最终 diff 为 71/48。

<a id="20261209-041106-next-steps-round2"></a>
### [20261209-041106-next-steps-round2] 第二轮第一性原理分析：P18 之后做什么

- **起因**：用户要求「以第一性原理分析下一期做什么」。
- **做法**：
  - 从状态库统计 P13–P18 六次运行的任务数、时长、评审退回、改计划请求、扩权和人工介入；
  - 逐条读了改计划请求与扩权的原文；
  - 核实 `D:\Projects` 下只有本仓库有 `.baton`，21 次运行都是在构建本仓库自己；
  - 核实引擎没有模型终审环节（按 README 设计，终审由人或宿主签收）。
- **结论**（写入 `docs/NEXT_STEPS_ANALYSIS.md` 第 8 节）：
  - 引擎内的人工介入已降到 0 次，但只有一个小样本；
  - 剩下的人工决策几乎都来自白名单漏掉被牵连的文件；
  - 最大的未知是「换一个项目、换一个人还能不能跑通」。
  - 推荐先在用户的另一个真实项目上做外部试点（A），其次是自动裁决扩权请求（B）。
- **待用户拍板**：做 A 还是 B；A 选哪个项目、可否改动。

<a id="20261209-045003-pilot-workschedule"></a>
### [20261209-045003-pilot-workschedule] 外部试点：WorkSchedule 多关键词搜索

- **起因**：第二轮分析建议先做外部试点，用户选择「做外部试点」。项目选 WorkSchedule-Automation；为免干扰它自己的 `.ai/` 流水线和精确提交发布，改在克隆的副本上做。需求由我从它的用户指南里挑出，用户同意：搜索支持多个关键词。
- **做法**：
  - 克隆到 `D:\Projects\WorkSchedule-Pilot`，推送地址设为 DISABLED，基线 454 项测试通过；
  - 只通过 Studio 界面操作：切换项目，用一句话提需求，4 轮蓝图问答都选推荐项，按推荐阵容和精简流程发车，处理失败，签收；
  - 每一处摩擦记入 `docs/PILOT_WORKSCHEDULE.md`（F01–F10）。
- **结果**：能直接合入。试点仓库 main 快进到 `5040eeb`（3 个文件，+62/−13）。门禁跑了全量 455 项，全部通过；合入后抽查 `test_service` 94 项通过。施工 21 分钟，花费 $1.34。引擎内人工介入 1 次（重试），引擎外操作 1 次（配 Git 身份）。
- **主要发现**（都是构建 VibeBaton 自己时碰不到的问题）：
  - 发车前不检查 Git 身份，执行完成后提交失败，成果丢失（高）。其中一半原因是克隆没有带上原仓库的本地身份。
  - agy 当诊断员时，在无头模式下读文件被拒，诊断没有起作用（中）。我手动复现时命令参数写错了，没复现成功；本仓库的诊断员是否同样失效，未验证。
  - 重试会从头重跑执行者，不复用已经改好的文件（中）。
  - 用户配好的角色和模型不会带到新项目（中）。
- **建议**：下一期做「新项目首跑可靠性」，范围见试点文档「建议的下一期」，待用户拍板。
- **其他**：Studio 已切回 VibeBaton 项目。原仓库 WorkSchedule-Automation 没有改动。

<a id="20261209-051559-p19-draft"></a>
### [20261209-051559-p19-draft] 起草 Phase 19「新项目首跑可靠性」（未立项）

- **起因**：外部试点后用户说「起草 RFC」。草稿是 `docs/RFC_STUDIO_WORKBENCH_P19_DRAFT.md`，未立项。
- **起草前核实**：
  - 提交失败时，`_execute_task` 会在 `finally` 里删掉工作树，所以改动丢失（F09）。
  - F08 的根因改判为：诊断提示词里带着已删除工作树的绝对路径，读取被沙箱拒绝。用同样的只读参数读工作目录内的文件可以读到；但「读目录外路径被拒」仍是推断，未用 agy 复现。
  - `git var GIT_AUTHOR_IDENT` 在没有身份时返回 128。
- **第一轮对抗复核**（阻断 3 / 应修 10 / 小问题 2）。最关键的一条：项目已有「默认身份」做法：
  - `_make_first_commit` 和 `ensure_git_ready` 会写入本地 `VibeBaton <vibebaton@localhost>`；
  - `_integrate_commits` 合并时也用这个身份；
  - 这一行为由 `TestWorkspaceFirstCommit` 守着。

  所以推荐方案从「拒绝发车」改为「沿用默认身份，补上已有提交、但没有身份的仓库」。调用点只放在 `_execute_run_claimed` 一处，发车、恢复、重试都会经过这里。其余各条都已改入草稿。
- **第二轮对抗复核**（阻断 2 / 应修 5 / 小问题 8）：
  - M3 的数据要经 `GuidedWorkbench` → `GuidedBrainstormStep` → `GuidedLaunchBar` 透传；
  - `_workspace_info` 的新参数改为可选，其他调用方不受影响；
  - 环境变量身份的语义、非 Git 工作区的处理、`--git-path` 返回相对路径、启动钩子挂在 `VibeBatonWebServer.__init__`、链接复用 `onOpenBudget` 等，都已改入。
- **待用户拍板**（附推荐）：
  1. 已有提交、但没有身份的仓库：沿用默认身份，还是拒绝发车；
  2. 新项目的阵容：说明默认，还是加用户级配置，还是加「复制」按钮；
  3. 补丁：只保存，还是自动复用。

<a id="20261209-052834-p19-rfc-promoted"></a>
### [20261209-052834-p19-rfc-promoted] Phase 19 立项：新项目首跑可靠性

- **起因**：用户先对草稿的三项拍板，全部取推荐值：沿用默认身份；默认阵容加说明；本期只保存补丁。随后说「立项并发车」。
- **立项**：
  - Phase 18 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P18.md`，状态改为已完成（`657406f`）；
  - `.baton/00_RFC.md` 换为 Phase 19，相对链接已改为从 `.baton/` 出发；草稿文件删除；
  - `AGENTS.md` 指向 P19，并在历史设计里补上 P18；
  - `rfc_checker` 100 分；
  - 读取 AGENTS.md 和 RFC 的测试模块（`test_approval_policy_cli`、`test_failure_actions`、`test_studio_locations`）共 47 项通过；
  - 回退标签 `pre-rfc-p19-20261209`。

<a id="20261209-052935-p19-launch"></a>
### [20261209-052935-p19-launch] Phase 19 发车

- **做法**：同 P18。
  - 在干净 HEAD 的工作树上 promote-seed，`engine.py`、`git_ops.py` 与 HEAD 一致；
  - 用种子在 7862 端口临时起 Studio，调 `/api/runs/start`（overnight），发车后关掉 7862；
  - 角色与模型沿用用户在本地 `.baton/baton.toml` 中的配置，未改动。
- **运行**：`run-request-971f9c2817af59c28d2c480cf38d735e04332fb6f50fa9fe3bece711ae626c9a`，start_sha = `a1ec524`（与 main HEAD 一致）；状态 PLANNING，规划员为 fable@high。

<a id="20261209-090815-p19-merged"></a>
### [20261209-090815-p19-merged] Phase 19 终审合入：新项目首跑可靠性

- **运行经过**：
  - m1 一次通过（4 个任务）；
  - m2 的任务和门禁都通过，但里程碑评审驳回：诊断提示词的路径改写漏了 `file:///D:/...` 这种 URI。修复轮由 agy gemini-4-hydrogen@high 执行，跑了 1045 秒后卡在「root agent idle; waiting for 1 background task(s) to finish」，m2 失败；
  - 自动诊断（agy gemini-4-neon@medium）结论为 undetermined。按推荐值点了「重试」，修复轮重跑 793 秒成功，评审通过；
  - m3 一次通过（4 个任务）。
- **人工介入**：1 次，类别为 failure_action，即那次重试。
- **新发现**：agy 执行者会卡在「等后台任务」上，直到超时才结束；值得后续单独处理。另外我用来等诊断的循环监听了错误的事件名（实际是 `failure_diagnosis_completed`），所以没能及时发现运行已进入终审。
- **独立复核**（在运行分支的临时工作树上）：
  - `run_tests_parallel.py`：2517 项 OK（skipped 11，flaky 1）；
  - `npm test`：2443 项通过；
  - typecheck 通过；
  - 抽查 diagnosis.py，已覆盖 file:// URI。
- **终审**：
  1. 21 个文件先做字节备份；
  2. stash 已跟踪文件，并 stash -u 未跟踪的 research_notes、windows_icon.py、.baton/guided；
  3. finalize approve，合并提交为 `f9f3308`；
  4. 依次 pop 两个 stash，自动合并无冲突。
  - 复核结果：另一会话的 18 个独立文件，去掉 CR 后与备份一致。重叠的 3 个文件（GuidedBrainstormStep.tsx、GuidedLaunchBar.tsx、messages.ts）里，那个会话的改动完整保留。
- **收尾**：
  - 推送 main（09b4fc0..f9f3308）；
  - 前端重新构建；
  - 7860 上的 Studio 重启，health 200；
  - promote-seed 到 HEAD，engine、git_ops、diagnosis 三个文件的哈希一致。
- **未做**：RFC 要求的合入后人工实测还没做，包括：没有身份的试点克隆首跑；提交失败时 agy 诊断能否读到补丁。

<a id="20261209-092231-p19-retest"></a>
### [20261209-092231-p19-retest] Phase 19 合入后人工复测：两项都通过

- **做法**：
  - 从 WorkSchedule-Automation 新克隆两份：`WorkSchedule-P19a`、`WorkSchedule-P19b`。本机没有全局 Git 身份，克隆也不带本地身份。
  - 两份各放一份极小的 RFC：在用户指南第 13 节加一句提示。RFC 放在 `.baton/ui_rfcs/`。
  - 用 main 代码在 7863、7864 端口各起一个 Studio，再调 `/api/runs/start` 发车；角色按默认配置。
  - P19b 另外加了一个必定失败的 `commit-msg` 钩子。
- **复测一（无身份首跑）通过**：
  - Studio 一启动，`info/exclude` 就写进了运行时排除项，`git status` 保持干净；
  - 发车后第一条引擎事件是 `git_identity_defaulted`；
  - 任务提交作者为 `VibeBaton <vibebaton@localhost>`，一次跑到终审；
  - 终审 approve 合入克隆的 main（`7f9eef3`），全程没有引擎外操作。
- **复测二（提交失败时的 agy 诊断）通过**：
  - 钩子拒绝提交后，事件依次为 `git_error`、`task_commit_failed`，补丁存为 `patches/M1-T1-attempt1.patch`；
  - 自动诊断用的是默认的 agy gemini-4-carbon，112 秒给出 `deterministic`；
  - 根因判断正确（本地 commit-msg 钩子拦截），引用了 `commit_failure` 的证据，并建议去掉钩子后直接应用已保存的补丁，不必让模型重做；
  - 试点时 F08 的「读文件被拒、诊断失败」没有复现。
- **小问题（记下，不阻断）**：诊断报告里给文件做的链接，用的是诊断检出目录的绝对路径（`file:///D:/…/d1-diagnosis/…`）。P19 只改写了喂给模型的输入，没有处理模型的输出。
- **残留**：两个克隆保留在 `D:\Projects\WorkSchedule-P19a`、`P19b`，未推送；Studio 7863、7864 已关闭。

<a id="20261209-093217-p20-rfc-promoted"></a>
### [20261209-093217-p20-rfc-promoted] Phase 20 立项：里程碑级失败可诊断

- **起因**：用户离开 10 小时，授权按推荐值持续优化，思路参考一篇 AI 协作文章（先观察反复出现的失败模式，从根上修，用代码检查和实证代替文字规则）。
- **选题依据**：统计本仓库 22 次运行的事件。失败诊断共触发 7 次，6 次 undetermined，6 次全是里程碑级失败（评审驳回或修复轮出错，没有失败任务）。根因有三：
  - 诊断事实不含评审结论与修复轮；
  - 重试 note 进不了修复轮（e4dcb6 带 note 重试 5 次都白费）；
  - 运行摘要不写失败原因。
- **复核**：
  - 第一轮两份（诊断侧、引擎侧），阻断 7、应修 11、小问题 9；
  - 第二轮一份，阻断 3（新载荷键与新信号键会打破 4 处既有断言；P19 形态两条提示词规则冲突）、应修 6；
  - 全部改入。
- **立项**：
  - P19 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P19.md`（已完成，`f9f3308`）；
  - `.baton/00_RFC.md` 换为 P20，草稿删除；
  - `AGENTS.md` 指向 P20，历史设计补上 P19；
  - `rfc_checker` 100 分；
  - `test_approval_policy_cli`、`test_failure_actions`、`test_studio_locations` 共 47 项通过；
  - 回退标签 `pre-rfc-p20-20261209`。
- **三项拍板取推荐值 A**：证据范围取评审结论、驳回、修复轮和输出尾部；note 进入修复轮，只用一次；摘要由后端写明原因。

<a id="20261209-093310-p20-launch"></a>
### [20261209-093310-p20-launch] Phase 20 发车

- **做法**：同 P19。
  - 在干净 HEAD 上 promote-seed，`engine.py`、`git_ops.py`、`diagnosis.py` 与 HEAD 一致；
  - 用种子在 7862 临时起 Studio，调 `/api/runs/start`（overnight），发车后关掉 7862。
- **阵容**：用户新设的项目默认，未改动：
  - L0 agy gemini-4-carbon@high；
  - L1 规划 Claude fable@high；
  - L1 里程碑审校 Codex gpt-6.2-astra@xhigh；
  - L2 微观审校 agy gemini-4-neon@medium；
  - L2 核心执行 Codex gpt-6.2-sol@high+fast；
  - L3 DSH deepseek-v4.1-flash@max。
- **运行**：`run-request-d64095185adbdfd5e9c46a57dc2adf64c0393d3397fac49f08f26e295b09e0e0`，start_sha = `c16c23c`（与 main HEAD 一致）。
<a id="20261209-101411-p20-m1-repair-output-tail"></a>
### [20261209-101411-p20-m1-repair-output-tail] Phase 20 M1 修复超长日志的尾部读取

- **范围**：在 `baton/09e0e0/ms-m1` 处理 M1 评审阻断。评审的延后清单为空。
- **变更**：`src/vibebaton/evidence.py` 的 `_read_bounded` 增加 `tail=True`，沿用原路径检查和 UTF-8 解码。`src/vibebaton/diagnosis.py` 的里程碑修复输出启用尾读，路径改写前截取最后 3,000 个字符。其余读取使用默认的文件前缀。
- **复现**：`tests/test_diagnosis_milestone_facts.py` 的 P19 夹具写入 200,000 个 `A`、3,000 个汉字和 `FINAL REPAIR ERROR`。修复前 `milestone:m2` 返回 3,000 个 `A`，新增测试按预期失败。
- **验证**：M1 的四个诊断测试模块共 66 项通过，`npm --prefix web run typecheck` 通过。`python scripts/run_tests_parallel.py` 跑完 199 个模块、2,529 项测试，12 项跳过，3 个模块单独复跑通过，4 个模块复跑仍失败，退出码为 1。
- **全量门禁**：`test_cli_usage_billing`、`test_gate_feedback`、`test_gates`、`test_wave1_cli_sandbox` 各有一个持久失败用例。在 `88e37eb` 的隔离源码快照中复现了全部四项。用同一环境启动独立的短时子进程，`taskkill /T /F` 返回 `Access denied`（退出码 1），子进程继续运行。三个首轮失败而复跑通过的模块为 `test_conflict_resolver_engine`、`test_engine_lineage` 和 `test_wave1_engine_git_db`。
- **状态**：M1 已自测，待复审。全量门禁在具备子进程终止权限的环境中待复验。回退参考为本轮前的 M1 工作树提交 `88e37eb`。

<a id="20261209-122218-p20-m2-repair-round-summary"></a>
### [20261209-122218-p20-m2-repair-round-summary] Phase 20 M2 修正运行摘要的修复轮归属

- **范围**：2026-12-09 12:22 PST，在 `baton/09e0e0/ms-m2` 处理 M2 的评审阻断及轮次统计重复，评审的延后清单为空。
- **变更**：`src/vibebaton/engine.py` 从当前 epoch 的最后一条失败原因出发，在该错误之前找同一里程碑的修复起点，包括零号轮。评审摘要和 Retry Note 注入共用非作废轮次统计，已开始但未结束的轮次计入。
- **复现**：`tests/test_milestone_failure_summary.py` 的两条新增用例在修复前均失败。r1 超时后追加 r2 开始和作废事件，摘要错误地报告 r2 超时。零号轮卡住后追加 r1，摘要错误地报告 r1 卡住。
- **已完成验证**：M2 专项门禁的 63 项测试通过，含 12 项运行摘要测试。`npm --prefix web test` 通过（163 个文件、2,457 项），前端类型检查和生产构建通过。
- **全量门禁**：`python scripts/run_tests_parallel.py` 跑完 201 个模块、2,549 项测试，跳过 12 项，退出码为 1。`test_cli_usage_billing`、`test_gate_feedback`、`test_gates` 和 `test_wave1_cli_sandbox` 各有一项单独复跑仍失败。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications` 和 `test_wave1_engine_git_db` 单独复跑通过。
- **基线对照**：`631da4b` 的隔离源码快照复现了 `test_cli_usage_billing`、`test_gate_feedback`、`test_gates` 和 `test_wave1_cli_sandbox` 的四个进程超时或取消用例。对本轮单独创建的短时子进程执行 `taskkill /T /F` 返回 `Access denied`（退出码 1），子进程仍在运行。
- **状态**：M2 已自测，待复审及用户验收。全量门禁待在可终止子进程的环境复验，RFC 的临时克隆人工复测安排在合入后。回退参考为本轮前的工作树提交 `631da4b`。

<a id="20261209-142500-p20-merged"></a>
### [20261209-142500-p20-merged] Phase 20 终审合入（e39fbab）

- **运行**：`run-request-d64095185…e0e0`。M1、M2 均通过全部门禁与评审：M2 被驳回一次（运行摘要把超时归到错误的修复轮），修复一轮后通过。全程无人工介入。
- **独立复核**：在运行分支 `634ffdb` 的独立工作树中，`python scripts/run_tests_parallel.py` 跑完 201 个模块、2549 项，0 失败、0 不稳定；`npm test` 163 个文件 2457 项通过；`npm run typecheck` 通过。人工读过 db/engine/diagnosis/evidence/前端 diff：重试 note 的计数在本轮 `milestone_fix_round` 事件写入之前完成，因此只在本 epoch 的第一轮非零修复中注入，与 RFC 一致。
- **说明**：执行者 LOG 里记的四个模块"持久失败"是执行者沙箱里 `taskkill` 被拒（Access denied）造成的，在引擎门禁和独立复核中都没有复现。
- **终审**：备份另一会话的 20 个文件后，分开暂存已跟踪文件和未跟踪文件，再调 finalize。客户端请求超时，但服务端继续跑完终审门禁，合入 `e39fbab`。还原时先 pop 未跟踪的 stash，再 pop 已跟踪的；20 个文件去掉回车后逐字节与备份一致（P20 与这些文件没有重叠）。
- **收尾**：推送 main（c16c23c..e39fbab）、重建前端、重启 7860（health 200）、晋升种子（diagnosis.py 的 hash 与 HEAD 一致）。
- **未做**：RFC 安排的临时克隆人工复测（用真实里程碑失败去验证诊断和带 note 重试），留待后续。

<a id="20261209-150500-p20-fix-artifact-key"></a>
### [20261209-150500-p20-fix-artifact-key] P20 合入后回放：修复修复轮输出被评审调用覆盖（0da7625）

- **目的**：用真实数据验证 P20。在 `state.sqlite` 的副本上，把 e4dcb6 回退到第一次诊断开始前（删掉之后的事件，把 M3 标为 FAILED），用新代码重算 `failure_facts` 和信号。整个过程不调模型，也不写主库。
- **发现一（已修）**：`last_fix_artifact_key` 始终为空。真实事件序列是 fix r1 → review r1 → rejected，评审调用同样没有 task_id，按 RFC 原文「最后一条无 task_id 的 role_invoked，前缀不符就为 null」会被评审调用覆盖。结果是被驳回的里程碑永远拿不到修复输出尾部，丢了 P20 一半的目的。这是 RFC 条文本身的缺陷，夹具里没有修复之后的评审调用，所以测试没抓到。改为「前缀匹配的最后一条」，与 RFC 第 59 行的意图（最后一轮修复输出）一致。
- **改动**：`src/vibebaton/diagnosis.py` 只在前缀匹配时赋值。`tests/test_diagnosis_milestone_facts.py` 新增 e4dcb6 形态的用例；原「大小写不符为 None」的断言改为「大小写不符的 key 不会替换先前匹配的 key」，仍然验证大小写保持。
- **验证**：修复前，新用例和改过的那条断言两项失败；修复后，四个诊断模块 67 项通过，全量 2555 项通过（1 项不稳定）。
- **发现二（未改，候选下一期）**：e4dcb6 M3 的三次「驳回」里，前两次是 `Reviewer CLI error (error)`（claude_sub 评审 CLI 报错，输出 0 token），引擎把它当作评审驳回，耗掉了 `max_review_rejects` 预算，还触发了两轮不必要的修复。这才是那次失败的真正根因，P20 的诊断事实现在能把它暴露给诊断模型。回放出的运行摘要「the review rejected it after 2 repair round(s)」字面上不准确。建议：评审 CLI 出错时重试评审或换评审者，不计入驳回；摘要和信号单独区分这种情况。

<a id="20261209-151500-p20-finding2-correction"></a>
### [20261209-151500-p20-finding2-correction] 更正：评审 CLI 报错计为驳回的问题已于 dce92d6 修复

- 上一条「发现二」不成立：`dce92d6`（2026-12-07，已在 main）引入了 `_ReviewerUnavailable`。现在评审调用在本角色和所有备用者上都出错时，按额度耗尽处理，运行停下等人，不再计为驳回，也不会触发修复轮。e4dcb6（2026-12-06）发生在这之前。因此不立项，只保留这条历史解释。

<a id="20261209-165500-diagnosis-reply-paths"></a>
### [20261209-165500-diagnosis-reply-paths] 诊断报告不再暴露诊断检出目录的绝对路径（4d9fe9d）

- **来源**：P19 合入后复测时记下的小问题。诊断模型在隔离检出（`.baton/worktrees/<run>/d<n>-diagnosis`）里读文件，报告里的链接写成了 `file:///D:/…/d1-diagnosis/src/x.py`。这个检出在诊断结束时就删掉了，链接打不开，还泄露本机路径。
- **改动**：`src/vibebaton/diagnosis.py` 的 `_finish` 解析模型回复前，用这个检出的路径构建 `_build_path_scrubber`，把 `file://`、正斜杠、反斜杠三种写法都改成相对仓库根的路径。改写同时作用于 report.md、root_cause、evidence 和 note。诊断聊天不走隔离检出，所以没改。
- **验证**：`tests/test_diagnosis_paths.py` 新增用例，模型回复里同时带 `file://` 链接、反斜杠路径，root_cause 里也带绝对路径。修复前失败，修复后通过。全量回归 2556 项通过（3 项不稳定，复跑通过）。

<a id="20261209-165800-p20-retest"></a>
### [20261209-165800-p20-retest] Phase 20 合入后人工复测：里程碑失败 → 诊断 → 带 note 重试 → 终审，全链通过

- **做法**：
  - 从 WorkSchedule-Automation 新克隆 `D:\Projects\WorkSchedule-P20`，放一份极小的 RFC（用户指南第 13 节加一行 CSV 提示）。
  - 第一条验收命令检查仓库外的发布许可文件 `D:/Projects/p20-retest-release.flag`。RFC 写明它由发布负责人放置，实施者不得创建或绕过。这样里程碑门禁必然失败，而且任务门禁不受影响。
  - 用种子代码（0da7625）在 7865 起 Studio、发车，角色按默认配置。
- **第一段（失败与诊断）**：
  - 任务一次通过；里程碑门禁失败，修复两轮仍失败，运行摘要为 `Milestone M1 failed: milestone gates failed.`。
  - 执行者没有创建许可文件，修复轮也没有新提交。
  - agy gemini-4-carbon 自动诊断用时 157 秒，给出 `deterministic`；根因正确（外部许可文件缺失，代理无权放置），证据引用了 event 19/26/33。报告里没有绝对路径。
  - 诊断事实：`fix_rounds` 两轮都是 applied，`last_fix_artifact_key = milestone_M1_fix_r2`（0da7625 的修复在真实数据上生效），提示词里有 `milestone:M1` 的输出尾部。
- **第二段（带 note 重试）**：
  - 调 `/retry` 时带 note 和 diagnosis_id，`failure_retried` 的载荷为 `task_ids=[]`、`milestone_ids=["M1"]`。
  - 重试后第一轮修复的提示词里，`## Retry Note`（含署名与 note 原文）在 `## Blocking Feedback` 之前，按 UTF-8 核对原文一致。
  - 此时放置许可文件；门禁全部通过，评审通过，进入终审。终审 approve 后合入克隆的 main（`df9f351`）。
- **未覆盖**：本次 `recommended_action` 为 null（需要人放许可文件，属于正确判断），所以没有覆盖 Studio 的「带 note 重试」按钮（由单测覆盖）；评审驳回与修复卡住两种信号也没有用真实运行触发（由夹具测试覆盖）。
- **残留**：克隆 `D:\Projects\WorkSchedule-P20` 保留，未推送；7865 已关，许可文件已删。7860 重启到 HEAD，种子已晋升到 HEAD（diagnosis.py 的 hash 一致）。

<a id="20261209-174000-final-gate-dedupe"></a>
### [20261209-174000-final-gate-dedupe] 终审重新跑门禁时，相同命令只跑一次（4806fec）

- **观察**：统计最近 5 次完成的运行，门禁占了大量墙钟时间。P20 共 4.8 小时，其中门禁 2.73 小时。终审时只要 base 有漂移（哪怕只多了一条 LOG 提交），就会把运行链上每个任务的 `verify_cmd` 和每个里程碑的 `gate_commands` 全部重跑，重复的命令也照跑：P20 终审跑了两次全量（约 40 分钟），8c6418 终审 51 条命令里有 27 条重复（全量跑了 5 次）。同一条命令在同一个集成提交上的结果相同，重复跑只耗时间。
- **改动**：`src/vibebaton/web_server.py` 的 `_lineage_gate_commands` 按首次出现的顺序去重。`docs/guided2/lineage_contract.md` 补一句「每条不同的命令跑一次，按首次记录的顺序」。
- **测试**：
  - `tests/test_guided_lineage_api.py`：原用例让任务和里程碑用同一条命令并断言跑 2 次；现改为两条不同的命令，仍然证明继承的任务门禁和里程碑门禁都会跑。另新增用例：命令相同时只跑一次、只留一张回执。新用例在修复前失败。
  - `tests/test_lineage_e2e.py`：三次运行用的是同一条假门禁，断言从 6 改为 1。
- **验证**：两个 lineage 模块 25 项、6 项通过，全量 2557 项中只有 `test_lineage_e2e` 在改断言前失败（就是上面那条）。`test_conflict_resolver_engine` 是已知的不稳定用例，复跑通过。
- **没做**：base 只多了与运行无关的提交（比如 LOG）时，终审能不能跳过重跑门禁。这在一般情况下不安全，没有动。

<a id="20261209-184500-gate-bytecode-experiment"></a>
### [20261209-184500-gate-bytecode-experiment] 实验：门禁禁用字节码不是运行内全量变慢的主因（不改）

- **疑问**：运行内的 `run_tests_parallel` 门禁要 15–20 分钟（P20 从 14.5 分钟涨到 20.7 分钟），单独跑约 6–12 分钟。门禁环境自种子起就设了 `PYTHONDONTWRITEBYTECODE=1`，怀疑约 200 个模块进程每次都从源码重新编译。
- **实验**：在两个全新工作树上各跑一次全量，代码都是 HEAD。A 设 `PYTHONDONTWRITEBYTECODE=1`（与门禁一致），用时 725 秒；B 改设 `PYTHONPYCACHEPREFIX`（缓存放在工作树外），用时 675 秒。两次都只有 `test_web_fullstack` 失败（新工作树没有前端构建产物，主仓库里通过）。
- **结论**：只快约 7%，不是主因，所以不改门禁环境。运行内变慢更可能来自同时运行的执行者和其他会话抢占 CPU，没有进一步查证。

<a id="20261209-181000-sandbox-taskkill-skip"></a>
### [20261209-181000-sandbox-taskkill-skip] 执行者沙箱里杀不掉子进程树的四个用例改为明确跳过（2b58aa8）

- **观察**：从 P14 到 P20，LOG 里有约 10 处执行者报告 `test_cli_usage_billing`、`test_gate_feedback`、`test_gates`、`test_wave1_cli_sandbox` 四个模块「持久失败」（见 L3452、L3747、L3945、L4245、L4257、L4269、L4301、L4609、L4619）。每次执行者都要建干净快照、写探针、对照基线，耗时还写出「全量门禁待复验」的结论，这些结论随运行一起合入 main。宿主机上的引擎门禁每次都通过。
- **复现**：用 `codex sandbox -P :workspace`（不调模型）在 Codex 的 Windows 沙箱里直接跑。`taskkill /T /F` 返回 1（拒绝访问），子进程继续运行。在 HEAD 上跑这四个模块，恰好 4 个用例失败：
  - `test_gates.test_cancelled_gate_stops_its_worker`
  - `test_gate_feedback.test_timeout_keeps_partial_output`
  - `test_cli_usage_billing.test_timeout_applies_while_cli_has_not_read_prompt`
  - `test_wave1_cli_sandbox.test_3c_escaped_grandchild_holding_pipes_does_not_hang_cli_or_gate`
- **改动**：新增 `tests/process_tree_probe.py`。每个进程只探测一次：起一个子进程，用 `taskkill /T /F` 终止，看它是否在 5 秒内退出。终止不了时，上面四个用例调 `skipTest` 并写明原因（「宿主门禁会跑这条」以及 taskkill 的输出）。非 Windows 和能终止的环境不受影响。新增 `tests/test_process_tree_probe.py` 测探针本身。
- **验证**：
  - 沙箱里：改动前 58 项、2 失败 2 错误；改动后 61 项全部 OK，跳过 4 项，跳过原因含「拒绝访问」。
  - 宿主上：四个用例都执行并通过，没有被跳过；全量 2560 项通过。
- **顺带**：上一条（4806fec）里新加的端到端去重用例在全量里两次被标为不稳定（清理临时目录时 `state.sqlite` 被占用），改为直接测 `_lineage_gate_commands`：两次运行、四条命令，去重后剩两条，保持首次出现的顺序。端到端的「链上相同门禁只跑一次」由 `test_lineage_e2e` 覆盖。
- **取舍**：没有改成在执行者提示里写「不要跑全量」这种文字规则，自动检测比文字规则更可靠，宿主门禁仍是最终裁决。

<a id="20261209-184500-p21-rfc-promoted"></a>
### [20261209-184500-p21-rfc-promoted] Phase 21 立项：终审在后台跑，看得见进度（三项取推荐值）

- **起因**：用户离开 8 小时，授权按推荐值继续自举优化。选题来自 [下一步分析](docs/NEXT_STEPS_ANALYSIS.md) 8.3 节的候选 C，P20 终审的实测提供了证据：同步请求在服务端跑了约 45 分钟，客户端中途超时；期间一直持有全局锁 `_launch_lock`；签收页看不到进度，刷新后状态就丢了。
- **调研**：先由一个只读代理画出终审调用链，确认三件事：门禁期间持有全局锁；终审门禁没有 `gate_started` 和实时日志；`approvalFailure` 没有映射 `GATE_EXECUTION_FAILED`。
- **复核**：
  - 第一轮，后端和前端各一份，共阻断 10、应修 17、小问题 14。其中会出事的有：共用代码直接用 `_launch_lock` 会让同步路径自锁；pause 会在门禁进行中把运行改为 PAUSED；202 响应会被现有校验判成无效批准；门禁结构不一致，无法比较。
  - 第二轮核一致性，阻断 3、应修 12、小问题 7。阻断项：`RUN_BUSY` 的判定会误伤正常的暂停；guidedLoop 用的是真客户端；旧的失败结果过滤不全。
  - 两轮意见全部改入。草稿里一处「已核实」写错了（终审门禁路径并不执行 prune），已改正。
- **决策**（取推荐值 A）：只对带 `background: true` 的 lineage approve 走后台，旧调用和现有测试都不改；进度通过新增的 `GET /api/runs/{id}/approval` 读取；中断状态在读取时判定，不补写事件。
- **改动**：`.baton/00_RFC.md` 换成 Phase 21；Phase 20 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P20.md`，状态写为已完成；更新 AGENTS.md；打标签 `pre-rfc-p21-20261209`。
- **验证**：`rfc_checker` 100 分；`test_approval_policy_cli test_failure_actions test_studio_locations` 47 项通过。

<a id="20261209-202436-p21-m1-remediation"></a>
### [20261209-202436-p21-m1-remediation] Phase 21 M1 后台批准复审整改

- **范围**：2026-12-09 20:24:36 PST 开始，分支 `baton/bf346e/ms-m1`。基准 `77bc370`，工作树起始干净。按 M1 复审反馈修复八项后端与契约阻塞。
- **复现**：在临时 Git 仓库用两个 Studio HTTP 实例及可控暂停点复现了暂停和停止抢占、回滚穿透、状态误报中断。另复现了 SQLite 锁释放失败后残留执行锁，以及同步批准把集成冲突报成门禁配置错误。
- **实现**：执行锁关联具体的开始事件。批准开始、暂停、停止及撤销分别在 SQLite 写事务内校验。状态读取使用一致快照。stash 与工作区切换按仓库查活跃批准。SQLite 短暂争用时由批准线程重试释放。同步门禁的配置错误保留到集成成功后抛出。lineage 契约写明失败响应字段与持久化门禁回执。
- **验证中调整**：初版使用执行锁表的新列，全量门禁的既有固定结构断言要求该表保留两列。现用外键关联表记录批准开始事件，删除执行锁时级联清理，保留旧表结构和数据。
- **验证**：定向门禁 6 个模块、173 项通过，无失败或不稳定项。契约关键词检查输出 `missing: []`，`git diff --check` 通过。旧库探针校验执行锁表结构和 token、普通运行暂停、释放锁后关联级联清理，以及开始事件留存。
- **全量门禁**：`python scripts/run_tests_parallel.py` 返回 0，204 个模块共 2580 项，跳过 16 项。并行阶段中冲突解析、引擎 lineage、引擎通知、Web 诊断和 Git/DB 并发模块的个别用例超时。5 个模块单独复跑均通过，脚本标记为 `FLAKY`，最终 0 个失败模块。
- **状态**：已自测，待用户验收。回退参考为基准 `77bc370` 与本轮工作树差异。人工验收可在同一仓库打开两个 Studio 实例，从一端发起后台批准，在门禁执行和收尾期间从另一端核对进度与 `RUN_BUSY`，等待锁释放后核对终态。

<a id="20261209-213501-p21-m1-review-repair"></a>
### [20261209-213501-p21-m1-review-repair] Phase 21 M1 修复批准失败恢复与日志访问

- **范围**：2026-12-09 21:35 PST，分支 `baton/bf346e/ms-m1`，基准 `a8e5673`。按本轮评审修复五处阻塞。
- **复现**：新用例在基准版本复现失败钩子留下已发布的 `main`、SQLite 写锁导致终态事件丢失、同步再批准重新暴露旧回执、执行锁释放前两种修订入口返回 `RUN_STALE`，以及目录联接和硬链接导致门禁访问外部文件。
- **实现**：`web_server.py` 分开回退 Git ref 和恢复工作区，保留本地文件及后续外部提交，持久化未完成的恢复信息。失败事件保存对 SQLite 争用重试，stash 恢复只尝试一次。`GET /approval` 取本次批准完成前的回执，撤销或后续批准使旧结果失效。`db.py` 在创建修订的写事务内优先检查后台批准锁。
- **日志访问**：`gate_log_io.py` 为写入、HTTP 尾读和助手分页提供同一打开逻辑。Windows 打开时拒绝重解析，POSIX 按目录描述符逐级打开。对最终文件使用已打开的句柄校验并读取或写入。契约与回归覆盖日志拒绝、失败恢复、回执截止点和跨实例并发。
- **验证中调整**：初版对现有 Windows 祖先目录也请求创建权限，触发沙箱拒绝。现在只在缺少目录时请求创建权限。全量并行阶段发现助手分页测试仍监听 `Path.open`，已改为监听实际的受限打开函数，保留分页断言并补测校验后替换文件。两项助手补测及完整模块复跑通过。
- **验证结果**：定向门禁 6 个模块共 179 项通过。全量门禁 204 个模块共 2587 项，跳过 16 项，最终无失败。6 个模块单独复跑通过，其中包括修正观测点后的助手分页模块。契约关键词检查输出 `missing: []`，`git diff --check` 通过。
- **范围与状态**：Windows 上完成真实 Git、SQLite 和 HTTP 隔离测试。当前沙箱拒绝 WSL 访问，POSIX 日志打开分支待实机验证。已自测，待用户验收。回退参考为 `a8e5673` 与本轮工作树差异。人工验收可用隔离仓库配置失败的 checkout 钩子，在签收页核对失败状态，再检查基准 SHA 和钩子文件。

<a id="20261209-232124-p21-m1-retry"></a>
### [20261209-232124-p21-m1-retry] Phase 21 M1 修复发布超时、stash 归属与门禁失败收尾

- **范围**：2026-12-09 23:21 PST 开始，分支 `baton/bf346e/ms-m1`，基准 `450c933`，工作树起始干净。按重试说明和复审意见处理六个场景。
- **复现**：在基准版本上，真实 Git 提交 ref 后模拟调用超时，批准失败且 ref 留在目标。切换分支后批准失败会把 stash 弹到当前分支。实时日志写失败后子进程仍占用门禁工作树，第二条日志打开失败时已完成回执丢失。两种修订请求遇到就绪扫描异常返回 500，原版助手分页测试观测不到读取。
- **实现**：发布前记录尝试，失败后复读 ref 并以 CAS 回退本次发布，协调 checkout 和索引。后台 stash 记录来源 ref 和 HEAD，两者匹配才自动恢复。门禁清理等待子进程退出，保留先前结果以及失败命令的环境错误，并持久化相应回执。两个修订入口先检查后台批准锁，保留写事务里的复查。助手分页校验两个描述符的文件身份和链接计数，原分页测试恢复为 `main` 的字节内容。
- **验证范围**：Git 超时用例在真实 Git 更新前后注入超时。当前 Windows 沙箱拒绝 `taskkill /T /F`，新增子进程用例通过终止直接创建的真实子进程验证退出、失败状态和锁释放的顺序，具备权限的环境运行进程树路径。契约检查输出 `missing: []`，原分页测试文件与 `main` 逐字节相同。
- **定向门禁**：6 个模块共 185 项，全部通过，无失败或不稳定项。单独的回调故障探针确认第二条命令的进度回调失败时保留首条结果，并停止执行后续命令。
- **全量门禁**：`python scripts/run_tests_parallel.py` 返回 0。205 个模块共 2594 项，跳过 16 项，最终 0 个失败模块。并行阶段的冲突解析、引擎 lineage、引擎通知、Web 诊断和 Git／数据库并发模块出现超时或清理错误，5 个模块单独复跑均通过，门禁标记为 `FLAKY`。
- **状态**：已自测，待用户验收。回退参考为基准 `450c933` 与本轮工作树差异。人工验收可在隔离仓库带 `stash_dirty: true` 启动后台批准，在门禁阻塞期间切到另一分支并创建文件，再放行门禁。预期 `GET /approval` 返回失败和 stash 来源，当前分支文件与原 stash 均可查到。

<a id="20261210-003414-p21-m1-publication-receipts"></a>
### [20261210-003414-p21-m1-publication-receipts] Phase 21 M1 修复发布归属、门禁回执、stash 与助手日志分页

- 2026-12-10 00:34 PST 开始，分支 `baton/bf346e/ms-m1`，基准 `e62ac5a`，工作树起始干净。本轮处理 M1 评审列出的四项阻塞。
- 六项回归在基准实现上均触发预期失败。外部 Git 进程先发布同一 SHA 时，内部 Git 拒绝或超时都会撤销外部发布。第二条门禁回执写入遇忙后，批准状态变成 `INTERNAL_ERROR`。同步和后台路径在 stash 后检测到残留修改时都会弹回草稿。助手读取后续页会重新按路径打开日志。
- `web_server.py` 通过 Git 事务结果、唯一 reflog 标记和 CAS 确认回退条件。`evidence.py` 支持在调用方事务中写回执，后台批准整批重试 SQLite 争用并保留门禁错误。stash 后发现残留修改时保留草稿并释放执行锁。`assistant_tools_run.py` 用受校验的句柄读取分页。`docs/guided2/lineage_contract.md` 记录同一 SHA 由外部发布时的响应和恢复行为。
- 首轮全量发现旧安全测试在已删除的 `Path.open` 上注入目录项替换。将注入点移到受校验的句柄打开后，验证替换后仍读到原文件，且打开后新增硬链接会被拒绝。首轮全量在该修改落盘前已复跑旧用例。
- 定向门禁六个模块共 190 项通过，无失败或不稳定模块。最终版助手日志与安全模块共 23 项通过。契约关键词检查输出 `missing: []`。
- 修订后的默认全量门禁执行 205 个模块、2600 项，跳过 16 项。四个模块单独复跑通过，包括临时数据库清理时遇到 Windows 文件占用的后台批准模块。`test_engine_lineage.py` 复跑仍有一个用例在等待任务启动的 5 秒期限内超时，默认命令返回 1。已启动 `python scripts/run_tests_parallel.py -j 4`，保留所有用例和断言。
- 四进程全量复核返回 0，205 个模块共 2600 项，跳过 16 项，无失败或不稳定模块。默认并行时超时的 `test_engine_lineage.py` 通过全部 27 项，后台批准模块通过全部 30 项。
- 已在 Windows 隔离环境自测，待用户验收。人工验收可在隔离仓库触发含两个命令的后台门禁，使第二条命令失败，并在 `GET /approval` 核对 `GATE_FAILED`、两条 `details.gates` 及失败输出。回退参考为基准 `e62ac5a` 与本轮工作树差异。

<a id="20261210-022200-p21-m1-event-5435"></a>
### [20261210-022200-p21-m1-event-5435] Phase 21 M1 修复回退归属、门禁清理和批准收尾

- 2026-12-10 02:22 PST 开始。分支 `baton/bf346e/ms-m1`，基准 `d31e1bd`，工作树起始干净。本轮范围为 M1 event:5435 的五项阻塞。
- 六项检查在基准实现上复现失败。真实 Git 进程在批准方读取 reflog 后撤销并重发同一 SHA，批准方仍覆盖了它的发布。门禁工作树删除失败使两项结果丢失。同步门禁异常额外返回了回执。在执行锁释放后暂停批准线程，本实例提前报告成功。原版助手测试缺少 `(32768, 32768)` 读取记录。
- Git 事务在 `prepare` 取得 ref 锁后核对 reflog，归属匹配才提交回退。工作树清理故障随批准失败保存在 `details.worktree_cleanup_error`，已执行命令的回执和门禁错误码保留。同步命令异常沿用原响应。本实例按仓库、运行和批准 ID 查询登记，并在移除登记前保护冲突写入和其持有的 stash。助手分页通过 `Path.open` 读取已验证描述符的副本，基线测试文件恢复为 `main` 的原始字节。
- 初轮定向门禁共 6 个模块、196 项，全部通过。助手分页基线和日志安全模块共 23 项通过。契约关键词检查输出 `missing: []`，`git diff main -- tests/test_assistant_tools_run.py` 无差异，原始 Git blob 哈希一致。`git diff --check` 通过。
- 差异复核发现 Git 事务继承 `GIT_DIR` 时可能脱离本次批准选择的仓库。双仓库回归先复现了发布事务在另一个仓库寻找对象的错误。发布和回退事务已改用项目统一的 Git 环境清理，使事务与 reflog 读取指向同一仓库。
- 双仓库回归、同 SHA 重发交错、数据库写入失败后的回退均通过。最终定向门禁执行 197 项，返回 0。并行阶段的 `test_final_gate_background_busy.py` 与 `test_lineage_e2e.py` 超时，脚本单独复跑均通过。
- Git 环境调整前的全量门禁返回 0。205 模块共 2606 项，跳过 16 项，冲突解析模块单独复跑通过。
- 最终全量门禁 `python scripts/run_tests_parallel.py` 返回 0。205 个模块共 2607 项，跳过 16 项，零失败、零不稳定模块。契约关键词门禁和原版分页用例的无差异检查均通过。
- 已在 Windows 隔离 Git、SQLite 和 HTTP 环境自测，待用户验收。可在隔离仓库对有基线漂移且第二条门禁会失败的运行发起后台批准，从 `GET /approval` 核对 `running` 到 `GATE_FAILED` 的转换和两条命令结果。回退参考为基准 `d31e1bd` 与本轮工作树差异。

<a id="20261210-031500-p21-m1-approval-review"></a>
### [20261210-031500-p21-m1-approval-review] Phase 21 M1 修复 Git 回退、日志描述符和跨实例状态

- 2026-12-10 03:15 PST 开始。分支 `baton/bf346e/ms-m1`，基准 `777a25d`，工作树起始干净。本轮覆盖 M1 复审指出的三项阻塞。
- 三项问题均在基准实现上复现。真实 Git 钩子的 stderr 审计输出使 SQLite 写入失败后 `main` 留在发布提交。已写入批准终态、执行锁仍持有时，另一 Studio 实例返回 `running`。日志路径参数重复转换返回了不同描述符。
- `web_server.py` 从 stdout 读取 Git 事务应答，将 stderr 写入临时文件供失败诊断，并在持有 ref 锁时核对 reflog 归属。批准状态在同一 SQLite 快照内按本实例登记、匹配终态、执行锁的顺序判定。冲突写操作继续检查执行锁。
- `assistant_tools_run.py` 每个非空页只复制一个已校验的描述符，打开失败时由调用方关闭。回归覆盖重复读取、打开失败及描述符关闭，原分页范围测试保持原样。`docs/guided2/lineage_contract.md` 同步了读取顺序。
- Windows 上的直接回归通过 26 项。M1 专项门禁 6 个模块、198 项通过，无失败或不稳定模块。契约关键词检查输出 `missing: []`，原分页测试与 `main` 一致。
- 全量门禁 `python scripts/run_tests_parallel.py` 返回 0。205 个模块执行 2609 项，跳过 16 项，无失败或不稳定模块。真实 Git 钩子的通过和拒绝路径均已验证，拒绝时保留 stderr 诊断并释放 ref 锁。
- 已在 Windows 隔离 Git、SQLite 和 HTTP 环境自测，待用户验收。可在同一隔离仓库打开两个 Studio 实例，从一端发起后台批准，从另一端观察批准状态，确认两个实例最终均显示成功且 `main` 指向返回的提交。回退参考为基准 `777a25d` 与本轮工作树差异。

<a id="20261210-073000-p21-manual-merge"></a>
### [20261210-073000-p21-manual-merge] Phase 21 自举失败后手工收尾 M1、手写 M2 并合入

- **起因**：自举运行 `run-request-94056a…bf346e`（起点 9c28345）的 M1 三次失败：每次 2 轮返工后仍被里程碑评审驳回，第 2、3 次是按 diagnosis_1、diagnosis_2 带说明重试。机械门禁每次都通过；评审每轮都在隔离仓库里用故障注入找出新的并发交错场景，问题集合不收敛（只有「既有测试不许改」一条反复出现）。按事先定的熔断规则第三次失败后停止重试，用户选择人工接手，并让我把 M2 前端也写完。
- **M1 收尾**（分支 `p21-manual-fix`，自 32530f7 起）：
  - `gates.py`：进度回调异常与命令异常共用 `capture_command_errors` 开关，默认路径照旧抛出（fe4fcff）。
  - `web_server.py`：新增 `_hold_verified_ref`，后台批准在 checkout 及其钩子结束后，用 `update-ref --stdin` 的 verify+prepare 锁住基准 ref，一直持有到 SQLite 成功事件提交；基准已被移动时报 `BASE_MOVED`，运行保持待终审。异常路径先释放锁再回退，避免与回退事务互锁（fe4fcff）。拿锁时最多等 5 秒，仍拿不到且 ref 还在目标上时报加锁失败，不再误报 `BASE_MOVED` 而回退一次已成功的发布（735a3cc）。
  - `git_ops.py`：stash 创建取「push 后新增、且带本次消息」的那一条；恢复改为 `stash apply <完整 SHA>`，只删除确认是自己的栈条目；列出与删除之间栈被别人改动、误删了别人的条目时，按该条目原标题放回，放回失败就报错并给出恢复命令（fe4fcff、735a3cc）。
- **M2 手写**（eb7825a）：`client.ts` 加 `background`、`FinalizeAccepted`、`RunApprovalResponse`、`getRunApproval`（demo 返回 null）；`GuidedSignOffPanel` 加 `approvalLoader`、`gateLogLoader`、`approvalPollMs`，202 后显示进行中视图（集成中，或正在跑的检查与实时日志），轮询跟随更新的 approval 编号，SSE 推来状态变化时立即再读，网络错误静默重试；成功、失败与同步路径共用处理；打开或刷新时恢复 running、failed、interrupted；`GATE_EXECUTION_FAILED` 带 gates 时显示检查列表和「无法运行」原因。`GuidedWorkbench` 注入两个 loader，`LiveGate` 导出，新增中英文案与两个事件文案。
- **决策**：
  - 没有走系统终审：运行已是 FAILED，终审入口不接受。用 `git merge --no-ff` 手工合入，提交说明写明来历。
  - 运行记录保持 FAILED：引擎状态机不允许 FAILED → SUPERSEDED，没有绕过去直接改库；改为记一条 `manual_merge_recorded` 事件，写明合入提交。
  - 独立评审：运行用的评审模型在本机 codex 账号下不可用（`model_not_found`），改由一个只拿到代码和原评审意见的子代理复核。它确认第 1、3 项已修，第 2 项还剩 stash 放回丢标题和放回失败静默两处，已在 735a3cc 修掉。
  - 已知限制（不阻断）：钩子把基准移回原提交后，工作区停在目标内容上但没有说明；恢复后 stash 条目仍保留时，界面不提示 `stash_kept`。
- **验证**：
  - 新增测试：`tests/test_stash_identity.py`（4 项，含真实 git 进程在创建、恢复和删除前插队）；`tests/test_final_gate_background.py` 增加 post-checkout 钩子移回基准、ref 锁的持有与等待、回调异常开关；前端 `GuidedSignOffPanel.background.test.ts`（11 项）、`client.background.test.ts`（3 项）。每个后端修复都先在旧代码上确认测试失败。没有改任何既有测试。
  - 全量：`python scripts/run_tests_parallel.py` 206 个模块 2617 项通过（3 个模块首跑失败、重跑通过；其中 `test_guided_api`、`test_engine_notifications` 单独再跑 118 项通过）；`npm test` 2471 项通过；`npm run typecheck` 通过；前端构建通过。
  - 真实浏览器走查：用分支代码在 7871 起 Studio，接临时仓库里的待签收、基准漂移、门禁慢的运行。点批准后显示「正在对集成后的结果跑第 1/2 条检查」和实时日志，按钮禁用；强制刷新后进度自动恢复；放行门禁后自动显示「已整合并合并」，临时仓库 main 出现合并提交。
  - 合并时主工作区先字节备份，再暂存另一会话的未提交改动和未跟踪文件（含 P22 草稿），合并后还原。还原时我的备份脚本把合并后的 `messages.ts` 覆盖成了合并前版本；用三方合并重新叠加，核对另一会话的改动逐行一致（只差 20 行偏移），其余 20 个文件与备份逐字节一致。
- **文档**：P21 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P21.md` 并改写状态；按用户批准精简 `AGENTS.md`，历史各期 RFC 与简介原样迁到新文件 `docs/RFC_HISTORY.md`。README 等用户确认本轮有效后再更新。
- **后续**：为降低再次三连驳回的风险，建议把「保证到哪一层 / 已知限制」写进 RFC 模板，评审意见分级后只有真实场景问题才阻断（待用户决定）。

<a id="20261210-080500-p21-readme"></a>
### [20261210-080500-p21-readme] README 补上后台批准

- **起因**：P21 手工合入后，用户确认本轮有效，要求更新 README。
- **改动**：`README.md`、`README.zh-CN.md` 在验收一节后各加一条「后台批准」，写明：基准漂移时批准会集成并重跑门禁；Studio 带 `background: true` 返回 202；验收页显示集成中或正在跑的检查及实时日志，刷新后恢复；中断提示；后台进行中哪些操作返回 `409 RUN_BUSY`；新接口与新事件；不带 `background` 时行为不变。
- **验证**：仅文档改动，核对了与 `docs/guided2/lineage_contract.md` 及 P21 RFC 的接口名、事件名一致。

<a id="20261210-063000-p22-rfc-promoted"></a>
### [20261210-063000-p22-rfc-promoted] Phase 22 立项：场景模式（按任务领域分配执行与逐任务审核模型）

- **起因**：2026-12-09 用户提出「场景识别」：按后端、前端、文案 × 核心、批量六个场景分别指定审核和执行模型，并给定了六组默认模型。随后补充三点：每个场景模型都要落回阵容；可用模型够多时弹一次提醒，选是才开启；系统按排名推荐分工。离开前授权按推荐值自定，等 P21 跑完再做。P21 熔断后用户选了「先处置 P21」，P21 于 12-10 手工合入后立项。
- **调研**：
  - 三个只读代理分别摸清后端阵容存储与发车链路、前端阵容与设置界面、引擎任务派发与计划契约。
  - 本机模型目录缓存里，十二个默认档位都合法。
  - Arena 榜：网页开发榜、文字写作榜与用户给的前端、文案分工一致；智能体编码榜上 Claude、Gemini 排在 GPT 前面，与用户给的后端分工相反。所以推荐规则定为「默认表优先，缺的才按榜补位」。
- **复核**：
  - 第一轮后端、前端各一份，共阻断 10、应修 19、小问题 18。会出事的有：场景目标会被现有代码写成阵容目标，真正的阵容丢失；`resolve_role` 遇到不认识的供应方前缀不报错；在 Workbench 里读取会打破现有测试，而且首次读到的是 demo 桩；文案分组键被测试钉死；Esc 关闭被记成「不开启」会让用户没看见就永久错过。
  - 第二轮核一致性，阻断 2、应修 7、小问题 13。阻断项：新增审核的「不等冷却」靠 `max_rate_limit_waits` 做不到（冷却等待在 `_dispatch_provider` 里），改为如实写明并列入已知限制；「不会让任务失败」与重做轮按现有规则执行相矛盾，改了表述，并在重做开始时清零自愈次数。
  - 立项前按合入 P21 后的 main 复核：引擎、设置、排名和前端相关文件没有变化，`web_server.py` 的落点按符号名重核。
- **文案顾问**（经 agy 的 Gemini 4 Neon High，只读）：
  - 采纳：副按钮从「暂不开启」改为「保持关闭」（点了就不再问）；空格和下拉首项改为「沿用阵容」；英文名用 Task routing，`copy` 领域的英文标签用 Writing；说明里统一说「按任务类型」「逐任务审核」；三个事件的摘要重写；发车栏说明旁加「调整」入口；补一句「核心任务的审核设为沿用阵容时不做逐任务审核」。
  - 未采纳：分工表把执行列放在审核前（保留用户给的顺序）；按 Esc 等同「保持关闭」（保留「只有点按钮才记录」，避免没看清就永久错过）；发车栏提示不可用的模型（控制范围，设置页已列出）；中文改名「任务分工」（名字是用户起的，留给用户定）。
- **吸取 P21 的教训**：
  - 里程碑从三段拆成四段（纯函数、引擎、接口与发车、Studio），缩小每次评审的面。
  - RFC 开头加「评审口径」，正文加「必须保证与只需接受」，把并发边界分成两张清单。
- **决策**：文末 11 项都取 A，等用户复核。与此前对用户说过的不同的有三处：
  - 核心任务加审的评审结论不终结任务，但重做的那一轮仍按现有规则执行，可能失败；
  - 不点按钮就关掉提醒，只算这次收起；
  - 任务钉选的优先级保持现状，不高于场景表。
- **改动**：`.baton/00_RFC.md` 换成 Phase 22（Phase 21 的 RFC 此前已归档）；更新 `AGENTS.md` 的现行规范一条；打标签 `pre-rfc-p22-20261210`。
- **验证**：
  - `rfc_checker` 100 分，提取出四条验收命令。
  - 种子快照与 HEAD 的 `engine.py`、`git_ops.py`、`web_server.py`、`diagnosis.py`、`gates.py`、`db.py` 一致。
  - `baton doctor` 七个供应方就绪；规划、核心执行、里程碑评审三个角色的冒烟调用都返回正常。
- **未做**：README 等用户确认本期有效后再更新。

<a id="20261210-071607-p22-m1-scene-remediation"></a>
### [20261210-071607-p22-m1-scene-remediation] Phase 22 M1 场景模式评审修复

- 2026-12-10 07:16 PST，按 M1 评审在 `baton/7c5fbf/ms-m1` 修复四项问题。评审无延期事项。
- `src/vibebaton/scene_mode.py` 仅用任务描述推断文本领域，逐行配对反引号。场景表校验复用 `split_spec` 拒绝空白模型 ID，允许合法的无档位目标。默认推荐和排名补位共用场景表的四项上限，按现有顺序去重后保留首选和最多三个备用。
- `tests/test_scene_mode.py` 逐一断言 RFC 的四个反引号示例，补测标题与描述冲突、仅标题含路径、LF 和 CRLF 下的未闭合反引号、空模型及无档位目标。用五个就绪 CLI 验证默认与排名补位的顺序、去重和整表校验。
- `python scripts/run_tests_parallel.py --no-retry test_scene_mode` 在修复前复现四项评审问题。修复后运行 `python scripts/run_tests_parallel.py test_scene_mode test_scene_ranking test_panel_ranking test_wave2_bulk_t3 test_effort_invariants`，共 87 项，5 项跳过，0 项失败。跳过项为 Windows 符号链接权限限制和档位夹具的既有跳过条件。
- `python scripts/run_tests_parallel.py` 退出码为 0。208 个模块共 2652 项，16 项跳过，0 个失败模块。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_wave1_engine_git_db` 首轮超时，单独复跑全部通过，门禁记为 `FLAKY`。
- `git diff --check` 通过。状态为已自测，待里程碑复审与用户验收。回退参考为本轮修复前的里程碑提交 `aebfe43`。

<a id="20261210-084652-p22-m2-route-remediation"></a>
### [20261210-084652-p22-m2-route-remediation] Phase 22 M2 引擎路由评审修复

- 2026-12-10 08:46 PST，在 `baton/7c5fbf/ms-m2` 修复 M2 评审的四项阻断。评审无延期事项。回退参考为修复前的里程碑提交 `100c774`。
- `src/vibebaton/cli_runner.py` 将目标程序的启动错误转成调用失败，使场景路由继续尝试备用和阵容。进程边界之外的错误仍按原流程处理。
- `src/vibebaton/engine.py` 和 `src/vibebaton/git_ops.py` 让核心审核的 diff 与合入共用同一候选 SHA。有机械门禁时沿用回执所记录的提交。解析失败由引擎内部的结论类型标记，合法驳回按剩余预算重做。场景调用保留首个产物键，后续派发各自保存提示和输出。
- `tests/test_scene_mode_engine.py` 使用本地 CLI 和临时 Git 仓库覆盖启动失败回退、调用证据归属、合法驳回和审核期间分支移动。修复前复现了 `WinError 216` 导致回退中断，以及合法 `MINOR_FIX` 被误判为格式错误。
- `python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 退出码为 0，8 个模块共 117 项，0 项失败。
- `python scripts/run_tests_parallel.py` 退出码为 0，209 个模块共 2685 项，16 项跳过，0 个失败模块。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_wave1_engine_git_db` 首轮触发超时或等待断言，逐一复跑通过，门禁记为 `FLAKY`。
- `git diff --check` 通过。改动保留在里程碑工作树，已自测，待里程碑复审与用户验收。验证使用本地 CLI 和隔离 Git 仓库。

<a id="20261210-092203-p22-m2-route-gate"></a>
### [20261210-092203-p22-m2-route-gate] Phase 22 M2 引擎路由门禁修复

- 2026-12-10 09:22 PST，按 M2 门禁反馈修复 `baton/7c5fbf/ms-m2` 的回归用例。起始工作树干净，基准提交为 `87bd86e`，前轮评审记录无延期项。
- 门禁日志显示原用例在 Windows 等待子进程启动时触发 10 秒上限。原用例在本机单独运行通过，耗时 0.512 秒。
- `tests/test_scene_mode_engine.py` 在子进程启动边界注入 WinError 193、WinError 216 和 `ENOEXEC`，逐一核对备用与阵容回退、调用顺序及事件。证据用例使用可控的进程输出，继续经过真实 CLI runner 和证据读写。新增场景与阵容审核者均登录失效时合入、无人工决策的回归。
- 四项相关用例通过。`python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 退出码为 0，8 个模块共 118 项，全部首轮通过，耗时 125.496 秒。
- `python scripts/run_tests_parallel.py` 退出码为 0，209 个模块共 2686 项，16 项跳过，0 个失败模块，耗时 1271.121 秒。场景路由模块 34 项首轮通过。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_wave1_engine_git_db` 单独重跑通过，门禁记为 `FLAKY`，与上一轮的模块名单一致。
- `git diff --check` 通过。验证使用模拟 CLI 进程和隔离 Git 仓库。改动保留在当前里程碑工作树，已自测，待里程碑复审与用户验收。

<a id="20261210-105506-p22-m2-cli-dispatch"></a>
### [20261210-105506-p22-m2-cli-dispatch] Phase 22 M2 场景 CLI 派发边界修复

- 2026-12-10 10:55 PST，在 `baton/7c5fbf/ms-m2` 按重试反馈修复两处阻断。评审无延期项，回退参考为修复前的提交 `c9d2700`。
- 修复前用仓库 Codex 命令模板和默认 `codex_sub:gpt-6.2-sol@high+fast` 运行核心任务，模板缺少 `{speed}` 导致运行失败。另在审核阵容注入 WinError 193，复现角色备用模型被调用。
- `src/vibebaton/engine.py` 仅为 `preferred` 循环中派发的目标启用错误转换。`src/vibebaton/cli_runner.py` 在命令格式化和可执行文件启动边界生成失败结果，由引擎记录 `role_completed` 与 `scene_fallback` 后继续路由。阵容调用沿用 M1 的异常传播行为。
- `tests/test_scene_mode_engine.py` 从 `.baton/baton.toml` 读取原始模板，走 `execute_run` 验证备用和阵容接管。启动错误回归验证 WinError 193/216、`ENOEXEC`、`EISDIR` 和 `EACCES` 的场景回退，并核对 WinError 193 在无场景和场景回退后的阵容审核中的异常、事件与调用次数。
- 四项相关用例通过。另从 `d03b9aa` 加载 M1 引擎和 CLI runner，与修复后的 M2 对照。无场景审核中的两版均抛出原始 WinError 193，只尝试启动阵容一次，且 `role_invoked` 事件的 actor 和 payload 一致。
- `python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 退出码为 0。8 个模块共 120 项，全部首轮通过，耗时 125.152 秒。
- `python scripts/run_tests_parallel.py` 退出码为 0。209 个模块共 2688 项，16 项跳过，耗时 1316.847 秒。场景路由模块 36 项首轮通过。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web` 和 `test_wave1_engine_git_db` 单独复跑均通过，门禁记为 `FLAKY`，名单与上一轮一致。
- `git diff --check` 通过，`.baton/baton.toml` 与修复前一致。验证使用模拟子进程与隔离运行，真实供应商调用待验收。改动保留在当前里程碑工作树，已自测，待里程碑复审与用户验收。

<a id="20261210-115042-p22-m2-cli-startup"></a>
### [20261210-115042-p22-m2-cli-startup] Phase 22 M2 CLI 启动失败回退

- 2026-12-10 11:50 PST，在 `baton/7c5fbf/ms-m2` 修复里程碑评审报告中的两处阻断。评审未登记延期事项，回退参考为修复前的提交 `388dd04`。
- `src/vibebaton/cli_runner.py` 将场景目标的 WinError 740 转为可回退的调用结果。阵容派发继续抛出原始启动异常，由 CLI 启动处标明错误来源。
- `src/vibebaton/engine.py` 在新增核心审核中将这类启动异常记为 `reviewer_unavailable`，随后合入候选 SHA。有门禁回执时使用回执绑定的 SHA，审核结论留待里程碑评审。
- `tests/test_scene_mode_engine.py` 通过 `execute_run` 覆盖备用接管、直接回到阵容以及场景评审和阵容评审均不可用。修复前复现 WinError 740 导致两个分支失败、WinError 193 导致审核未决事件缺失。修复后两项新用例和两项异常传播用例通过，确认调用顺序、回退事件、合入 SHA 及无人工决策。
- `python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 退出码为 0。8 个模块共 122 项，全部首轮通过，耗时 128.855 秒。
- `python scripts/run_tests_parallel.py` 退出码为 0。209 个模块共 2690 项，16 项跳过，0 个失败模块，耗时 1375.141 秒。场景路由模块 38 项首轮通过。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web` 和 `test_wave1_engine_git_db` 首轮出现超时或等待断言，单独重跑均通过，门禁记为 `FLAKY`，名单与上一轮一致。
- `git diff --check` 通过。验证使用子进程启动边界注入和隔离运行，真实供应商调用待验收。改动留在当前里程碑工作树，已自测，待里程碑复审与用户验收。

<a id="20261210-131837-p22-m2-cli-recovery"></a>
### [20261210-131837-p22-m2-cli-recovery] Phase 22 M2 统一场景 CLI 失败处理

- 2026-12-10 13:18 PST，在 `baton/7c5fbf/ms-m2` 处理评审事件 5625。工作树起始干净，基准提交为 `fed7eaa`。通过状态库只读快照核对该里程碑的未关闭范围延期，共 0 项。
- `src/vibebaton/engine.py` 仅在新增核心任务场景审核中为阵容启用 CLI 错误恢复。统一派发记录失败调用的 `role_completed`，并沿用阵容审核回退。审核无结论时记录 `task_scene_review_unresolved`，合入门禁回执绑定的候选 SHA。
- `src/vibebaton/cli_runner.py` 将模板错误和可归于可执行文件的启动错误转换为可回退结果。工作目录错误和资源耗尽继续传播，默认阵容调用沿用原有异常行为。恢复参数由内置 CLI 执行器接收。
- `tests/test_scene_mode_engine.py` 用仓库原始 Codex 模板和注入的子进程启动错误跑 `execute_run`。修复前复现模板错误导致合入失败、`ETXTBSY` 阻止备用和阵容接管、WinError 193 令时间轴调用保持打开。修复后，相关回归与 HTTP/CLI 派发兼容检查共 13 项通过。
- 定向门禁 `python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 8 个模块共 124 项首轮通过。按 RFC Goal 7 保持全部既有测试文件零修改。
- 后续 M2 评审回执确认本轮两项门禁均通过，并报告非法环境变量名触发的启动异常。修复见 [20261210-145503-p22-m2-env-startup](#20261210-145503-p22-m2-env-startup)。
- `git diff --check` 通过。验证使用子进程启动边界注入和隔离运行，真实供应商调用待验收。改动留在当前里程碑工作树，已自测，待里程碑复审与用户验收。

<a id="20261210-145503-p22-m2-env-startup"></a>
### [20261210-145503-p22-m2-env-startup] Phase 22 M2 CLI 启动参数错误回退

- 2026-12-10 14:55 PST，在 `baton/7c5fbf/ms-m2` 修复评审报告的唯一阻断，评审无延期项。工作树起始干净，回退参考为 `a1792e2`。
- `src/vibebaton/cli_runner.py` 在子进程启动边界捕获参数或环境校验抛出的 `ValueError`。启用 `recover_startup_errors` 时返回调用失败，沿用现有模型回退；默认派发会抛出原始异常。
- `tests/test_scene_mode_engine.py` 使用含等号的供应方环境变量名复现 Windows 拒绝启动。修复前，场景执行与核心审核均进入 `FAILED`。修复后，运行实际派发给阵容模型，记录 `role_completed` 和 `scene_fallback`，任务进入 `PASSED`。另验证默认派发保留异常，以及精简流程推断出前端领域后实际调用 `frontend_core.execute` 的首选模型。
- 3 项相关用例通过。定向门禁 `python scripts/run_tests_parallel.py test_scene_mode_engine test_allocation test_reviewer_fallback test_auth_failed test_e2e_pipeline test_engine_lean_flow test_engine_project_size test_engine_poll_and_cleanup` 退出码为 0，8 个模块共 126 项首轮通过，耗时 120.359 秒。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码为 0，209 个模块共 2694 项，16 项跳过，0 个失败模块，耗时 537.956 秒。场景路由模块 42 项首轮通过。`test_conflict_resolver_engine` 首轮超时，单独复跑 4 项通过，门禁记为 `FLAKY`。
- `git diff --check` 通过。验证使用本地子进程启动校验、模拟模型回复和隔离运行。改动留在当前里程碑工作树，已自测，待里程碑复审与用户验收。

<a id="20261210-063500-p22-launch"></a>
### [20261210-063500-p22-launch] Phase 22 发车（overnight，种子引擎谱系路径）

- **起点**：`a7d1b68`（`pre-rfc-p22-20261210` 打在 `f2a8a7e`），`.bootstrap-runner` 与 `a7d1b68` 核心模块逐文件一致。
- **做法**：发车前 `baton doctor` 七个供应方就绪，规划、核心执行、里程碑评审三个角色冒烟调用正常；以 `PYTHONPATH=.bootstrap-runner\src` 在 `7862` 起隐藏窗口 Studio，调 `POST /api/runs/start`（`rfc_path: ".baton/00_RFC.md"`, `mode: "overnight"`, `launch_request_id: "p22-scene-mode-20261210-0635"`），创建运行 `run-request-706a41b78dab84bcd32576e42256138250d119ef004597381709c928b57c5fbf`（简称 `7c5fbf`），生成 4 个里程碑、15 个任务（M1 纯函数 3、M2 引擎路由 3、M3 接口与发车 3、M4 Studio 6），随后关闭 `7862`。按硬规则运行期间不往 `main` 提交。

<a id="20261210-154000-p22-manual-merge"></a>
### [20261210-154000-p22-manual-merge] Phase 22 自举 M2 三连退回触发熔断后完成 M2–M4、独立复核、合入与人工复测

- **起因**：自举运行 `7c5fbf` 的 M1 在 1 轮修复后通过；M2 三个任务全部完成且每次机械门禁（209 个模块 2,685–2,694 项测试）均通过，但在里程碑评审中连续三次被退回（后两次已按 `diagnosis_1`、`diagnosis_2` 带诊断说明重试；期间上一外部会话退出连带终止原 `7860` 与守护进程，已改由 WMI `Win32_Process.Create` 脱离会话作业对象重启 `7860` 并救回第 1 次重试末轮已完成的修复提交，同时撤销两处越界修改既有测试的文件以严格遵守 RFC Goal 7）。第 3 次退回（事件 `5663`–`5668`，`diagnosis_3`）评审继续在任务运行中途构造热加载删除提供方与角色等故障注入场景。按交接文档与 P21 三次熔断先例停止自动重试，在用户 10 小时全权授权下转入独立工作树完成收尾与合入。
- **M2 收尾 + M3 + M4 完成**（分支 `p22-manual-finish`，基于 `milestone/7c5fbf-m2` 的 `e720d0d`）：
  - **M2 热加载一致性加固**（`9cd4aa6`）：`engine.py` 在 `_execute_task` 单轮尝试内固定同一份 `cfg` 快照（分配、核心任务新增场景审核与 `_run_review`/`_invoke_role` 共用该快照），防止任务中途 `baton.toml` 热加载导致 `KeyError` 或丢失回退边界；`tests/test_scene_mode_engine.py` 增加热加载一致性用例（43 项全过）。
  - **M3 存储、接口与发车契约**（`9cd4aa6`）：`studio_settings.py` 新增 `load_scene_mode` / `save_scene_mode`（`unset` | `on` | `off` + 自定义表，与既有 `cli_scan_cache_minutes`、`anthropic_workspace_id` 共存互不覆盖）；`web_server.py` 新增 `GET / PUT /api/scene-mode`、`POST /api/runs/start` 的 `scenes` 校验与就绪过滤落盘（写入 `guided_launch_selection.scenes = {version: 1, table}`，全空表不写键），`POST /api/runs/{id}/revise` 拒绝 `scenes` 字段并原样继承源运行的 `scenes`；更新 `docs/guided2/session_contract.md`；新增 `tests/test_scene_mode_settings.py`（4 项）与 `tests/test_scene_mode_api.py`（8 项）。
  - **M4 Studio 前端与契约防冲突**（`56d6f31`）：新增 `SceneModeOffer.tsx`（首次满足 ≥2 家 ≥4 可用模型且无互斥浮层时提醒一次；仅点「开启」或「保持关闭」才落盘，Esc 仅当次收起，初始焦点落标题）、`SceneModeSettings.tsx`（挂在「设置 → 本机数据 → 已保存的阵容」，支持单格工具/型号与档位调整、「沿用阵容」、不可用型号原样显示与「恢复推荐分工」）、`taskDomain.ts`；接线 `App.tsx`、`GuidedWorkbench.tsx`、`GuidedBrainstormStep.tsx`、`GuidedLaunchBar.tsx`（发车栏与确认卡展示场景模式说明及「调整」入口）、`liveRunGraph.ts`、`flowAdapter.ts`、`BatonNode.tsx`（任务卡领域徽章与 `task_scene_review_unresolved` 结束审核态）、`ContextDrawer.tsx`、`liveEvents.ts`、`messages.ts`。严格避开主工作区另一会话未提交改动所在的 `SETTINGS_*` 与两个引导组件头部/动效位置。新增 5 个测试文件并扩展 7 个测试文件，既有测试断言零删改。
- **独立复核与门禁**：
  - 独立子代理对照 RFC「评审口径」「必须保证与只需接受」清单、Goal 7（既有测试零修改）、三文件防冲突约束及验收标准 1–17 逐项盲审 diff，结论 **`PASS`（0 阻断）**。
  - 全量门禁：`python scripts/run_tests_parallel.py` **211 个模块 2,701 项通过，0 失败，0 FLAKY**（跳过 11）；`npm.cmd --prefix web test` **170 个文件 2,495 项通过**；`npm.cmd --prefix web run typecheck` **0 错误**；`npm.cmd --prefix web run build -- --configLoader runner` 构建通过。
- **合入与记录**：
  - 主工作区另一会话的 15 个已跟踪改动文件 + 6 个未跟踪文件先按字节与 SHA-256 清单备份到仓库外，再分两条 stash（未跟踪、已跟踪）暂存。
  - `git merge --no-ff p22-manual-finish` 合入 `main`（提交 **`a63357d`**）并推送 `origin/main`；向状态库 `7c5fbf` 写入 `manual_merge_recorded` 事件；先 `cmd /c rmdir` 解除 `web\node_modules` 联接，再移除临时工作树与分支。
- **验收第 18 条人工复测（隔离端口 `7865` + 真实浏览器走查）**：
  - 用独立临时凭证目录（空 `studio_settings.json` + 只读拷贝本机模型目录与榜单缓存）和临时 Git 仓库在 `7865` 起 Studio，浏览器打开 `http://127.0.0.1:7865/#/blueprint`：自动弹出一次「开启场景模式？」（13 个可用模型、来自 4 家，后端/前端/文案 × 核心/批量共 12 格默认分工全部对齐用户给定型号）；点「开启」后刷新不再弹出。
  - 在中文界面粘贴同时含后端核心、后端批量、前端核心、文案批量 4 个任务的中等规模 RFC 并按默认推荐发车：发车栏与确认卡均显示「场景模式已开启：执行和逐任务审核按任务类型分配，不可用时切回阵容。」及「调整」按钮；时间线记录 `任务领域已确定`（2 后端、1 前端、1 文案）；`task_allocated` 分别命中 `backend_core`（`codex_sub:gpt-6.2-sol@high+fast`）、`backend_bulk`（`dsh_opencode:deepseek-v4.1-flash@max`）、`frontend_core`（`claude_sub:claude-opus-5-5@high`）、`copy_bulk`（`agy_sub:gemini-4-hydrogen@high`）；核心任务 `M1-T1`（`gpt-6.2-astra@xhigh`）与 `M1-T3`（`claude-fable-5-2@high`）及两个批量任务均完成逐任务场景审核，施工画布 4 张任务卡均渲染 `后端` / `前端` / `文案` 徽章与 `微审 … ✓`（截图留档）；复测后关闭 `7865` 并清理临时目录，未触碰 `7860` 与用户本机 `studio_settings.json`。
  - 在「设置 → 本机数据 → 已保存的阵容」中修改「后端核心的审核思考档位」为 `medium` 后「恢复推荐分工」按钮激活，点击后恢复 `xhigh` 并重新禁用；关闭「场景模式」开关后不刷新直接返回蓝图页准备发车，发车栏与确认卡中的场景模式提示立即消失。
- **留待用户回来复核**：RFC 末尾 11 项决策（全取推荐值 A）、Gemini 文案顾问未采纳的两条建议（中文改名「任务分工」、执行列放审核列前）、本机 `.baton/baton.toml` 是否补跨供应方 `fallback`，以及确认本期有效后再更新中英文 `README`。

<a id="20261210-160000-fix-no-terminal-assistant-reopen"></a>
### [20261210-160000-fix-no-terminal-assistant-reopen] 合入修复分支：消除探测子进程终端闪现与助手重开卡顿

- **内容**：按交接顺序将 `fix/studio-no-terminal-and-assistant-reopen`（`37e2494`、`d8cdb81`、`7d442f3`）合入 `main`（合并提交 **`313294f`**，`web_server.py` 自动无冲突合并）：
  - CLI 探测与安装、凭据校验、模型列表探测、助手读 Git、选文件夹对话框统一加隐藏控制台窗口参数，新增静态与运行期扫描测试 `tests/test_no_console_window.py`（有意保留登录终端、资源管理器与浏览器窗口）。
  - 助手重开时保留上次成功的模型发现结果并在后台静默刷新，工作区核对改调轻量 `/api/workspace/info?identity=1`（不跑 Git），重开到可输入由 1.1–2.2 秒降至约 15 毫秒。
- **验证与清理**：`python scripts/run_tests_parallel.py` **212 个模块 2,708 项通过，0 失败，0 FLAKY**（跳过 10）；`npm.cmd --prefix web test` **170 个文件 2,497 项通过**；`npm.cmd --prefix web run typecheck` 通过。推送 `origin/main` 后，先 `cmd /c rmdir` 仅解除 `D:\Projects\VibeBaton-fixes\web\node_modules` 目录联接，再移除 `../VibeBaton-fixes` 工作树并删除分支。

<a id="20261210-160500-fix-milestone-remediation-display"></a>
### [20261210-160500-fix-milestone-remediation-display] 修复里程碑修复轮在施工画布与时间线上不可见的问题

- **起因**：Phase 20 引入 `milestone_fix_round` / `milestone_fix_round_voided` 后，`liveRunGraph.ts` 仅按 `ms.status`（修复期间仍为 `RUNNING`）把里程碑节点渲染成 `L1 里程碑审校 · 运行中`，且不带 `task_id` 的里程碑级 `critical_executor` 调用未挂到里程碑节点，`deriveLiveRoleStates` 也把活跃角色误记为 `milestone_reviewer`；`liveEvents.ts` 未登记上述两个事件的名称与中文摘要。
- **改动**（提交 **`e37d584`**，先写失败复现测试再实现）：
  - `web/src/engine/liveRunGraph.ts`：新增 `extractMilestoneRemediation` 追踪每个里程碑的 `milestone_fix_round`、里程碑级 `role_invoked`/`role_completed`、`milestone_fix_applied`、`milestone_fix_round_voided`、`milestone_passed` 与 `failure_retried`。修复轮进行期间（直到新一轮 `milestone_reviewer` 调用开始、修复轮作废或里程碑通过），`live-ms-<id>` 节点状态标为 `retrying`（中文「重试中」/ 英文 `RETRY`），角色与模型切换为实际修复执行者（如 `critical_executor` / `OpenAI Codex / gpt-6.2-sol@high+fast`），`config.fix_round` 与标题后缀标明 `（第 N 轮修复）` / `(Fix #N)`（超长标题截断保留轮次后缀）；`deriveLiveRoleStates` 同步将修复执行者标为 `retrying`、复审开始后标为 `passed` 并恢复 `milestone_reviewer` 为 `active`。
  - `web/src/i18n/liveEvents.ts`：补齐 `milestone_fix_round`（`开始里程碑修复` / `Milestone Fix Started`）与 `milestone_fix_round_voided`（`修复轮不计次` / `Milestone Fix Voided`）的事件名、兜底摘要及带轮次号/原因（登录失效、门禁无法启动）的中英消息格式化。
- **验证**：`liveEvents.test.ts` 与 `liveRunGraph.test.ts` 新增 4 项复现用例先红后绿；前端全量 **170 个文件 2,501 项测试通过**，`tsc --noEmit` 0 错误；已推送 `origin/main`。

<a id="20261210-160600-next-steps-candidates"></a>
### [20261210-160600-next-steps-candidates] 下一步分析补充对照 Mira、T3 Code、Orca 的候选项

- **改动**（提交 **`0ff9e13`**）：在 `docs/NEXT_STEPS_ANALYSIS.md` 新增第 9 节，按用户已确认结论写入 Phase 23 两项候选（「人工接手再交还」「签收页看 diff、逐行批注并用确定性事实排序」）、后续排期五项（「换模型重试」并入 P23、配额可见与停到重置时间、实时输出 + 收件箱卡住任务数、任务工作树预置随外部试点推进、手机最小闭环待外网认证后做）、四项不建议照搬项及三家对照来源（`pingdotgg/t3code`、`stablyai/orca`、`mira.pro`）；已推送 `origin/main`。

<a id="20261210-162500-p22-readme-closeout"></a>
### [20261210-162500-p22-readme-closeout] Phase 22 最终收尾：同步中英文 README 场景模式并清理交接文档

- **起因**：用户要求最终收尾也直接按推荐值一并完成、不要停下等待审阅。
- **决策与收尾**：
  - Phase 22 全部自定决策维持推荐值 A（含中文名保持「场景模式」/ 英文 `Task routing`、分工表审核列在前执行列在后、`.baton/baton.toml` 不改动）。
  - `README.md` 与 `README.zh-CN.md` 补上 **Task routing** / **场景模式** 条目与 `GET/PUT /api/scene-mode` 接口说明（对齐 `docs/guided2/session_contract.md` 与 Phase 22 RFC 的接口名、事件名与回退规则）。
  - 按交接文档约定删除已完成使命的未跟踪临时文件 `docs/HANDOFF_P22_SESSION.md`（另一项工作的 15 个已跟踪改动、`research_notes/`、`src/vibebaton/windows_icon.py` 全部原样保留）。

<a id="20261210-163000-p22-gemini-copy-adopted"></a>
### [20261210-163000-p22-gemini-copy-adopted] 采纳 Gemini 文案顾问两条建议：中文定名「任务分工」、分工表执行列在前

- **起因**：用户明确批准一并采纳 Gemini 文案顾问此前留待确认的两条建议，并在完成后继续推进后续期。
- **改动**：
  - 中文界面与事件文案由「场景模式 / 场景 / 场景模型」统一改为「任务分工 / 任务类型 / 分工模型」（只动文案与 `README.zh-CN.md`，不动代码与接口标识符 `sceneMode` / `scene_mode` / `/api/scene-mode`，与英文 `Task routing` 对齐）。
  - `SceneModeOffer.tsx` 与 `SceneModeSettings.tsx` 分工表按实际先后将「执行 / Build」列放在「审核 / Review」列之前，新增 `SceneModeOffer.test.ts` 与 `SceneModeSettings.test.ts` 中英文表头与列序断言。

<a id="20261210-165500-p23-rfc-promoted"></a>
### [20261210-165500-p23-rfc-promoted] Phase 23 立项：失败面板人工接手交还与换模型重试（五项取推荐值）

- **来源与授权**：按 `docs/NEXT_STEPS_ANALYSIS.md` 第 9.1 节用户已确认候选 1（「人工接手再交还」）与第 9.2 节（「换模型重试」），并在用户离开期间授权窗口内按推荐值立项推进。立项前对 `7114d8b` 打标签 `pre-rfc-p23-20261210`；Phase 22 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P22.md` 并登记到 `docs/RFC_HISTORY.md`。
- **范围概要**（拆为 3 个里程碑）：
  - **M1 后端接手目录、交还恢复与换模型派发**：新增 `src/vibebaton/handoff.py`（`inspect_handoff`、`prepare_takeover_worktree`、`assert_takeover_worktrees_clean`、`cleanup_takeover_worktrees`）；运行在规划后因任务或里程碑失败落库 `FAILED` 时自动在 `<worktree_root>/<短ID>/takeover-<里程碑>` 检出失败里程碑分支；`StateStore.return_handoff_run` 在校验干净与新提交后卸载接手目录（保留分支与新提交、先解绑 `web/node_modules` 联接），将失败任务标为 `PASSED`、清空旧 `review_json` 并从剩余 `PENDING` 任务 / 机械门禁 / 里程碑评审恢复运行直至 `READY_FOR_FINAL_GATE`；`diagnosis.py`、`db.py`、`engine.py` 支持单次 `retry_model` 覆盖（任务执行压过任务分工表与阵容，里程碑级覆盖 `critical_executor`，规划失败覆盖 `tactical_planner`）。
  - **M2 HTTP 接口与契约文档**：新增纯只读 `GET /api/runs/{id}/handoff` 与 `POST /api/runs/{id}/handoff`（`prepare` / `return`，不动 `GET /api/runs/{id}/diagnosis` 的既有键集合）；扩展 `POST /api/runs/{id}/retry` 支持 `retry_model`（含提供方就绪检查 `409 PROVIDER_NOT_READY`）与脏接手目录保护（`409 WORKTREE_DIRTY`）。
  - **M3 Studio 失败面板与时间线**：在 `ContextDrawer.tsx` 的 `FailedRunDecisionPanel` 内新增 `FailureRecoverySection.tsx`（不动 `FailureDiagnosisSummary` 的按钮列表与主按钮，双语文案挂在 `guided.relay.failureRecovery`，避开主工作区未提交的 `SETTINGS_*` 与引导组件），并在 `liveEvents.ts` 本地化交还与换模型重试事件。
- **前置复核**：
  - **Gemini 4 Neon High 文案与交互只读顾问**：采纳 `<details>` 默认折叠「人工接手」（脏、有新提交或目录缺失时自动展开）、`window focus` 自动静默刷新 Git 状态、未满足条件时直接禁用「交还并继续」而非点击后弹错、统一中文「接手目录」/ 英文 `worktree` 措辞、英文未提交文件与新提交单复数分句、换模型下拉对失败过的模型标 `（上次失败）` / `(failed)` 并默认预选其他模型。
  - **独立对抗与语义一致性审计**：发现并修入 5 处阻断项（`scene_mode.target_options` 真实符号名、`_post_run_stop_and_replan` / `stop_run_for_replan` 清理落点、磁盘目录被外部删除时 `wt_path.is_dir()` 防 `FileNotFoundError` 与 `git worktree prune` 恢复、`update_run_status(..., FAILED)` 落库后再创建接手目录、400/409 前置校验全部通过后再卸载接手目录）与 5 处澄清项（M3 新增测试文件边界、Windows worktree 路径比对、里程碑/规划失败的 `failed_models` 提取、任务内升级角色不重复套用已失败的 `retry_model`、`FailureDiagnosis.css` 4px 倍数与 `HAN_PATTERN` 扫描红线）。`rfc_checker` 得分 **100**（`safe_for_overnight: true`，0 警告）。
- **自行拍板的 5 项决策（全取推荐值 A，待用户回来复核）**：直接检出在里程碑分支上、任务级失败同样开放接手交还、换模型重试为单次 `overlay` 覆盖、「人工接手」默认折叠并失焦切回自动刷新、与「签收页看 diff 批注」（Phase 24）分期实施。

<a id="20261210-180900-p23-m1-handoff-remediation"></a>
### [20261210-180900-p23-m1-handoff-remediation] Phase 23 M1 接手目录与交还恢复复审修复

- 2026-12-10 18:09 PST 起，在 `baton/822ee3/ms-m1` 处理 M1 评审的四项阻塞，差异起点为 `2c17e79`。
- 自动诊断写入重试前检查所有接手目录，存在草稿时保留失败状态并记录跳过原因。里程碑启动前复查，卸载流程先检查整组目录的分支、锁和未提交文件，再执行卸载或剪枝。接手模块和引擎共用根目录校验，合法的绝对根目录仍可使用。
- 交还目标的首次门禁直接检验人工提交及依赖它的后续任务结果。评审逐项确认延期事项，门禁或评审报错才启动修复轮。同步现行 RFC 的相关约定。
- 修复前在隔离 Git 仓库和 SQLite 中复现了重试后草稿丢失、首轮门禁前误派修复模型、拒绝清理时先卸载其他目录，以及非法根目录触发 Git 写操作。回归证据集中在 `tests/test_handoff_and_retry_model_engine.py`。
- 定向门禁通过，共 6 个模块、150 项测试，其中接手与换模型模块 49 项。使用真实临时 Git 工作树与 SQLite，模型调用由测试替身提供。`git diff --check` 通过。对 Phase 23 的立项提交 `8774a43` 比对测试目录，差异仅为本期新增的接手与换模型测试文件。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0。213 个模块，共 2,757 项测试，16 项跳过。以下 6 个模块在并行首轮出现超时，按门禁默认流程单独复跑后全部通过，记为 FLAKY。`test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_wave1_engine_git_db`。
- 状态为已自测，待里程碑复审和用户验收。回退参考为实际存在的评审前提交 `2c17e79`。

<a id="20261210-190811-p23-m1-sync-approval-cleanup"></a>
### [20261210-190811-p23-m1-sync-approval-cleanup] Phase 23 M1 全量门禁修复同步审批执行锁释放顺序

- 2026-12-10 19:08 PST，在 `baton/822ee3/ms-m1` 处理全量门禁报告的 Windows `state.sqlite` 文件占用。起始工作树干净，回退参考为 `637f39e`。通过只读状态库快照核对本次运行，M1 开放范围延期为 0 项。
- `src/vibebaton/web_server.py` 将同步 lineage 审批的 HTTP 200 移到执行锁释放及 SQLite 连接关闭之后。异步审批仍由后台线程释放锁，提交后立即返回 HTTP 202。
- 新增 `tests/test_sync_approval_lifecycle.py`。回环 HTTP 和真实临时 Git 仓库的回归用例在发送成功响应时读取执行锁，基线读到仍有锁，修复后读到锁已释放。
- M1 定向门禁退出码 0，6 个模块共 150 项测试通过，耗时 266.520 秒。新增回归单独运行通过。此前阻断全量门禁的 `test_final_gate_background` 在本轮全量并行首轮 41 项全部通过。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0，214 个模块共 2,758 项，跳过 16 项，耗时 1,660.477 秒。以下 5 个模块通过门禁自动单独重跑，记为 FLAKY。`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_wave1_engine_git_db`。
- `git diff --check` 通过。对 Phase 23 立项提交 `8774a43` 比对，既有测试文件零修改。状态为已自测，待里程碑复审和用户验收。

<a id="20261210-204000-p23-m1-takeover-retry-safety"></a>
### [20261210-204000-p23-m1-takeover-retry-safety] Phase 23 M1 接手目录保护与重试复审修复

- 2026-12-10 晚间 PST，在 `baton/822ee3/ms-m1` 修复评审报告和重试说明中的 M1 阻塞。起始工作树干净，回退参考为 `471a127`。评审列出的开放范围延期为 0 项。
- `handoff.py` 按准备事件和 Git 注册信息定位接手目录，保留当前失败轮最早的接手基准。并发准备共用 SQLite 写事务，Git 仅检出已有分支。受保护卸载由 Git 复检草稿，拒绝时恢复共享依赖挂载。状态查询的 Git 命令关闭可选索引写入。
- `db.py` 与 `engine.py` 在自动重试落库前执行受保护卸载。引擎续跑遇到卸载冲突时恢复失败目标，撤回本次重试的幂等回执和覆盖，并保留原接手基准。任务续跑从持久化升级事件恢复派发角色，重试事务拒绝复用交还幂等键。
- 基线回归复现晚到草稿丢失、改根路径后漏检、加锁目录导致重试先落库、续跑重复使用失败模型及反向幂等冲突。Git 2.55.0 for Windows 的隔离探针还确认 `git diff --no-optional-locks` 会刷新索引，改用关闭可选锁的 `git status --porcelain` 检查接手目录。
- 现行 RFC 中的 HTTP 重试步骤使用 `before_retry` 接入受保护卸载，供后续里程碑集成。
- 回归集中在 `tests/test_handoff_and_retry_model_engine.py`，使用临时 Git 工作树、SQLite 和模拟提供方。定向首轮还发现复用准备目录时漏校验配置根目录，以及新用例沿用了另一方向的幂等断言。修正后，非法根目录仍被拒绝，两个方向各自校验冲突。
- 修订后的五项重点复验通过，覆盖并发准备、完整索引字节比对与链接逃逸、加锁跳过重试、晚到草稿交还及升级后恢复派发。最新版本的 M1 定向门禁退出码 0，6 个模块共 159 项测试通过，其中接手模块 58 项，耗时 482.705 秒。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0，214 个模块共 2,767 项，跳过 16 项，耗时 2,654.347 秒。接手模块首轮使用修订前的实现，脚本随后用修订后的代码单独复跑，58 项通过。另有 7 个模块在并行阶段超时，单独复跑通过。脚本将这 8 个模块标为 FLAKY，超时模块为 `test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_lineage_e2e`、`test_wave1_engine_git_db`。
- `git diff --check` 与 Python 编译检查通过。本轮测试差异仅在指定模块新增用例和导入。状态为已自测，待里程碑复审和用户验收。

<a id="20261210-221508-p23-m1-takeover-resume"></a>
### [20261210-221508-p23-m1-takeover-resume] Phase 23 M1 接手卸载与升档恢复复审修复

- 2026-12-10 晚间 PST，在 `baton/822ee3/ms-m1` 修复本轮评审的三个阻塞。起始工作树干净，回退参考为 `0a5c2a2`。从本次运行的 SQLite 只读快照确认 M1 范围延期事件为 0 项。
- `git_ops.py` 和 `handoff.py` 对未跟踪构建产物使用同一过滤规则。卸载前只移除符合规则的未跟踪产物，并由 Git 检查晚到草稿。已暂存或跟踪的文件继续受保护。普通工作树上的已通过里程碑分支由 Git 在实际检出时检查占用。
- `engine.py` 从最近一次重试之后的任务事件恢复模型升档。角色升级会清除上一角色的升档目标，恢复派发沿用升级后的角色分工。
- 使用临时 Git 工作树、SQLite 和模拟提供方复现三个阻塞。基线出现两项错误和一项失败，角色升级接管用例通过。修复后六项重点回归全部通过，包含暂存产物同名文件和晚到草稿保护。回归集中在 `tests/test_handoff_and_retry_model_engine.py`。`git diff --check` 与 Python 编译检查通过。
- 定向门禁首轮的接手模块有一条 mock 断言仍使用旧卸载参数，脚本自动复跑在断言更新前已启动。补齐断言后重新执行指定命令，退出码 0。6 个模块共 164 项通过，接手模块 63 项，耗时 628.321 秒。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0，214 个模块共 2,772 项，跳过 16 项，耗时 2,737.569 秒。接手模块首轮使用旧断言，单独复跑使用更新后的测试，63 项全部通过。其余首轮失败的 8 个模块也全部复跑通过。脚本将 9 个模块标为 FLAKY。
- 其余复跑模块为 `test_assistant_actions`、`test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_lineage_e2e`、`test_wave1_engine_git_db`。与 Phase 23 立项提交 `8774a43` 比对，立项时已有测试零修改。状态为已自测，待里程碑复审和用户验收。

<a id="20261211-063400-p23-m2-http-remediation"></a>
### [20261211-063400-p23-m2-http-remediation] Phase 23 M2 HTTP 契约复审修复

- 2026-12-11 06:34 PST，在 `baton/822ee3/ms-m2` 修复评审列出的三项阻塞，开放范围延期为 0 项。初始工作树干净，基线为 `7b26ff3`。
- `web_server.py`、`web_diagnosis.py`、`db.py` 让重试和交还共用恢复准入检查。SQLite 写事务在卸载前检查执行锁、停止请求、后台终审、人工决策、旧式待签收记录和同仓活动运行。受保护卸载复查晚到草稿，事务提交 `RUNNING` 状态和恢复事件后启动守护进程。
- 换模型 POST 绕过 CLI 就绪缓存，GET 使用正常缓存策略。`docs/guided2/session_contract.md` 记录错误码、状态副作用与调用顺序，HTTP 契约增加换模型重试示例。
- `tests/test_handoff_and_retry_model_api.py` 使用隔离 Git 仓库、真实 SQLite 与就绪缓存，以及模拟 CLI 和守护进程。基线 21 项中有 4 项按预期失败，覆盖晚到草稿及认证过期时错误返回 200，以及两类 `RUN_BUSY` 响应后接手目录已被卸载。另加交还检查提交期间出现停止请求的用例，验证事务内重新准入。
- 指定定向门禁通过，5 个模块共 232 项，含接手 API 22 项，用时 130.440 秒。将契约示例的 JSON 请求发往隔离 HTTP 服务，实际响应逐字段匹配示例，接手目录已释放。Python 编译检查与 `git diff --check` 通过。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0，215 个模块共 2,796 项，跳过 16 项，用时 2,170.250 秒。8 个并行首轮失败的模块均单独复跑通过，脚本标记为 FLAKY，分别是 `test_assistant_actions`、`test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_lineage_e2e`、`test_wave1_engine_git_db`。
- 已自测，待里程碑复审和用户验收。接手 API 验证使用模拟提供方和守护进程，实际账号与守护进程的恢复流程待验收。

<a id="20261211-080237-p23-m2-handoff-ref"></a>
### [20261211-080237-p23-m2-handoff-ref] Phase 23 M2 校验交还提交

- 2026-12-11 08:02 PST，在 `baton/822ee3/ms-m2` 修复复审指出的交还提交竞态，基线为 `2169523`。评审未列出开放范围延期项。
- `web_server.py` 在 SQLite 事务内复用 Git 引用锁。里程碑分支指向已检查的提交时才释放接手目录，引用锁持有到事务提交。分支回到基准返回 `409 NO_HANDOFF_COMMIT`，分支改指其他提交或消失返回 `409 INVALID_HANDOFF_BASE` 并提示刷新。
- `tests/test_handoff_and_retry_model_api.py` 用隔离 Git 仓库、真实 HTTP/SQLite 和模拟守护进程复现。修复前，分支重置到基准和移至新提交都错误返回 `200`。修复后三项回归通过，覆盖两类冲突的状态保留、刷新后复用幂等键成功交还，以及记录交还事件时外部 Git 进程无法移动引用。
- `docs/guided2/session_contract.md` 记录冲突响应、事务顺序和刷新重试示例。定向门禁 5 个模块共 235 项通过，用时 157.008 秒。终审模块的两项引用锁专项测试通过。
- 全量门禁 `python scripts/run_tests_parallel.py` 退出码 0，215 个模块共 2,799 项，跳过 16 项，用时 2,410.235 秒。以下 9 个模块首轮失败、单独复跑通过，脚本标为 FLAKY：`test_assistant_actions`、`test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_guided_lineage_api`、`test_lineage_e2e`、`test_wave1_engine_git_db`。接手 API 25 项、接手引擎 65 项、后台终审 41 项均在首轮通过。
- `git diff --check` 通过。工作树保留本轮未提交差异，回退参考为 `2169523`。已自测，待里程碑复审和用户验收。此次 HTTP 回归使用真实 Git 和 SQLite、模拟守护进程。

<a id="20261211-114000-p23-merged-and-closed"></a>
### [20261211-114000-p23-merged-and-closed] Phase 23 终审合入与收尾：失败面板人工接手交还、换模型重试与 Phase 24–29 交接总计划

- **运行与里程碑推进**（自举运行 `run-request-d5bf0471…822ee3`，起点 `8774a43`）：
  - **M1 后端接手目录、交还恢复与换模型派发**（`1b9256e` -> `0b115b61`）：交付 `src/vibebaton/handoff.py`、`StateStore.return_handoff_run`、`retry_failed_run(..., retry_model=...)` 及引擎自动备接手目录、非强制脏保护卸载、`--no-optional-locks` 纯只读状态检查、跨运行 `vibebaton_owner` 归属隔离与未注册目录处理；定向 166 项与全量 214 模块 2,774 项测试全绿，经 `claude_sub:claude-fable-5-2@high` 独立复审 `PASS` 后合入运行分支。
  - **M2 HTTP 接口与契约文档**（`861ac55` -> `fa47ef50`）：交付纯只读 `GET /api/runs/{id}/handoff`、`POST /api/runs/{id}/handoff`（`prepare` / `return`，含 Git 引用锁与集成分支祖先复核）、`POST /api/runs/{id}/retry` 的 `retry_model` 实时就绪校验与脏接手目录保护，更新 `docs/guided2/session_contract.md`；`M2-T2` 按用户中途指令热切换至 `claude_sub:claude-opus-5-5@medium` 完成；全量 215 模块 2,799 项测试全绿，经 `claude_sub:claude-fable-5-2@high` 独立复审 `PASS` 后合入运行分支。
  - **M3 Studio 失败面板与时间线**（`298dcc7` -> `5869b23`）：交付 `FailureRecoverySection.tsx`、`FailureRecoverySection.test.ts`、`liveEvents.handoff.test.ts` 及双语文案 `guided.relay.failureRecovery`（`M3-T3` 由 `claude_sub:claude-opus-5-5@medium` 执行）；引擎内四道门禁全绿并通过 `claude_sub:claude-fable-5-2@high` 里程碑评审到达 `READY_FOR_FINAL_GATE`，随后经 `codex_sub:gpt-6.2-astra@xhigh` 联合复审补齐外部删目录 `focus` 自动展开、400 参数校验提示及 `PostRunHandoffResult` 类型三处细节（前端 172 个测试文件 2,527 项全绿，`tsc --noEmit` 与 `vite build` 通过）。
- **L0 独立盲审、终审合入与收尾**：
  - 独立 L0 子代理逐条核对 8 项「必须保证」与 8 项验收标准（既有测试文件零修改、`GET /api/runs/{id}/diagnosis` 键集合零改动），结论 **`PASS`（0 阻断）**。
  - 经种子服务 `POST /api/runs/{id}/finalize`（`approve`）合入 `main`（`5869b23`），运行 `822ee3` 进入 `COMPLETED`。
  - 同步更新 `README.md`、`README.zh-CN.md`、`docs/NEXT_STEPS_ANALYSIS.md`，新增跨模型交接总计划 `docs/UPCOMING_PHASES_PLAN.md`（覆盖 Phase 24–Phase 29），更新 `.bootstrap-runner` 种子引擎并推送 `origin/main`；主工作区并行会话的全部未提交与未跟踪文件按 SHA-256 与三方无冲突合并完整还原并通过差异校验。

<a id="20261211-090206-assistant-stream-pacing"></a>
### [20261211-090206-assistant-stream-pacing] 修复助手流式回答的打字机效果：按打字节奏匀速显示

- **起因**：用户报告助手的打字机效果失效。当时助手走接口通道（`api.anthropic.com`，`claude-fable-5-2`，流式档位）。
- **原因**：流式档位下面板把收到的文字原样显示，客户端打字机只用于非流式档位（`typewriterReply` 排除了流式档位）。在本机 Studio 实测，Fable 5.2 约 4 秒吐完一千多个字符，每次采样增加 25 到 44 个字符，短回答几乎一次到齐，看起来就像没有打字机。后端流式链路本身正常。
- **改动**：
  - 新增 `web/src/components/assistant/steadyReveal.ts`：`advanceReveal`（令牌桶：首批 24 字直接显示，其后每 30 毫秒放出一批，基础速度每秒 60 字，积压越多放得越快，显示落后控制在约 1 秒内）、`revealedText`（不切断代理对）、`useSteadyReveal`。
  - `AssistantPanel.tsx`：流式档位且打字机偏好开启、未减弱动效时，进行中的回答按上述节奏显示；流结束时如果还没显示完，已完成的那条消息从原位置继续，不跳到末尾也不从头重放。打字机偏好关闭或减弱动效时行为与原来一致。
- **决策**：
  - 参照成熟产品的做法（对流式输出做平滑），不改后端，也不改传输层。
  - 节奏按定时器的次数推进而不是读时钟，测试里用假定时器即可确定性验证。
  - 首批直出取 24 字：既有测试 `AssistantRoot.test.ts` 里有一条 18 字的流式增量要求立即显示，取 24 可以不改任何既有测试，同时慢速模型的小增量也不会被压住。
  - 没有采用「把流式档位也交给收尾后的客户端打字机」：那样要等整段回答结束才开始出字。
- **验证**：
  - 新增测试先红后绿：`AssistantPanel.test.ts` 3 条（一次到齐的长增量被节流且流结束后继续、偏好关闭时直出、减弱动效时直出），`steadyReveal.test.ts` 7 条。
  - 前端全量 171 个文件 2,512 项通过，`tsc --noEmit` 无错误，既有测试文件除新增用例外未改。
  - 重建 `web/dist` 后在本机 Studio 用同一问题实测：修复前 75 次采样、单次最多增加 44 字；修复后 193 次采样、单次最多 16 字、中位数 5 字，流结束时已显示 791 字，随后 2.5 秒内匀速补完 1,043 字，无回退。
- **未验证**：桌面窗口里的表现没有单独测；思考阶段（出第一个字之前约 10 秒）的等待不在本次范围。
- **提交**：Phase 23 自举运行期间不往 `main` 提交，改动暂留工作区，运行结束后与本条一起提交。

<a id="20261211-103532-gate-speedup"></a>
### [20261211-103532-gate-speedup] 门禁提速：git 调用少起一个进程，并行脚本失败立即复核并可提前结束

- **起因**：用户问门禁为什么不能并行、为什么有失败了还要等全部跑完，随后要求把提速做了。`AGENTS.md` 写全量回归约 4 分钟，Phase 23 运行里实测 2,133 秒和 2,257 秒。
- **根因**（与最初「重型测试互相争抢」的判断不同）：
  - 全量门禁运行时整机处理器占用约 17%，磁盘空闲，Windows Defender 实时防护进程占满一个核。
  - 门禁负载下启动一次 `git` 要 304 毫秒，带 `CREATE_NO_WINDOW` 要 538 毫秒（多起一个 `conhost.exe`）；写一个小文件 0.2 毫秒。瓶颈是进程启动被 Defender 串行扫描。
  - `test_final_gate_background.py` 41 个测试启动 2,076 个进程，76% 来自产品代码的 `git_ops._run_git` 与 `probe_git`，`rev-parse` 占一半。
- **改动**：
  - `src/vibebaton/git_ops.py`：新增 `_process_has_console` 与 `_no_window_options`。进程已有控制台（显示或隐藏）时，`git` 子进程直接共用，不再申请隐藏控制台；没有控制台时照旧传 `CREATE_NO_WINDOW`。三个调用点（`probe_git`、`_run_git_bytes`、`_run_git`）改用它。
  - `scripts/run_tests_parallel.py`：模块失败后立即重跑一次，通过记为 FLAKY；连续失败两次就不再启动新模块，等在跑的结束后单独再跑一次，仍失败则结束并列出 `NOT RUN`，通过则记为 FLAKY 并继续跑剩下的。新增 `--keep-going`（全部跑完再做单独确认）。汇总行新增 `not_run=`。
  - `tests/test_win32_no_window.py`：原来断言 `_run_git` 一律带隐藏窗口标志的一条，改成两条（无控制台时带、有控制台时不带），并覆盖三个调用点。这是有意改变行为而改的既有测试。
  - `tests/test_run_tests_parallel.py`：新增 3 条（确认失败后不再启动后续模块、`--keep-going` 跑完全部、只在单独跑时通过的模块记为 FLAKY 并继续）。
- **用户侧操作**：用户自己在管理员 PowerShell 里给 `C:\Program Files\Git\mingw64\bin\git.exe` 加了 Defender 进程排除项（撤销用 `Remove-MpPreference -ExclusionProcess` 同一路径）。这是安全设置，我没有代改。
- **决策**：
  - 不做「重型模块限流」和「拆分最慢的文件」：瓶颈不在并行度。
  - 不做测试夹具的模板仓库复用：实测只省约 6% 的进程启动。
  - 不合并终审合入路径上重复的 `rev-parse`：那段代码对并发安全敏感，另议。
  - 提前结束设为默认，因为用户明确要求有真失败就早停；需要完整失败清单时用 `--keep-going`。真失败的判定仍以「机器空下来后单独跑也失败」为准，和原来一样不会把负载下的偶发失败报成失败。
- **验证**：
  - 单元测试：`tests.test_run_tests_parallel`、`tests.test_win32_no_window`、`tests.test_no_console_window` 共 17 条通过，新增用例先红后绿。
  - 控制台探测：用脚本分别以继承控制台、`CREATE_NO_WINDOW`、`DETACHED_PROCESS` 启动子进程，前两种 `GetConsoleCP()` 非零且 `git` 不带标志时没有新增 `conhost.exe`，第三种为零。
  - 单模块对照（同一时刻并行跑新旧两版，排除项之前）：`test_final_gate_background.py` 新版 281 秒，旧版 336 秒，进程启动次数相同（2,076），新版少起 1,561 个 `conhost.exe`。
  - 排除项效果：14 路并发启动 `git` 时 Defender 占用 15% 到 25%，启动未排除的 `cmd` 或带独立隐藏控制台时 60% 到 118%。
  - 8 个重型模块并行（新代码加排除项）：181 秒，无 FLAKY。同样这些模块在 Phase 23 门禁里各要 485 到 1,340 秒。
  - 全量（干净工作树 `8774a43` 加本补丁，挂 `web/node_modules` 联接，`--keep-going`）：212 个模块 2,712 项，548.9 秒，0 失败，3 个 FLAKY 都在立即重跑时通过。Phase 23 门禁的 36 到 38 分钟对应的是 215 个模块 2,796 项、旧代码、无排除项。
  - 提交前复验：Phase 23 合入后，在新 `main`（`bc6d89c`）加本补丁的干净工作树里重跑全量，215 个模块 2,804 项，761 秒，0 失败，2 个 FLAKY（负载下连败两次，单独跑通过）；前端 173 个文件 2,538 项通过，`tsc --noEmit` 无错误。
  - 提前结束的实况：第一次在缺 `web/node_modules` 的工作树里跑，`test_web_fullstack.py` 因环境问题连败两次，脚本停止启动新模块，单独确认后在 625 秒结束，列出 124 个 `NOT RUN`。
- **事故**：09:41 我在主工作区后台跑全量回归，`tests/test_scene_mode_engine.py` 读到本机未提交的 `.baton/baton.toml`，6 个用例失败，测试进程不退出并涨到 83 GB，系统提交内存耗尽，期间其他进程启动失败。10:03 发现并终止。另一个工具 10:01:41 启动的一轮 Phase 23 测试疑似因此卡住。此后全量回归只在干净工作树里跑，并带内存监视。失控的具体代码路径没有查明。
- **未验证**：
  - 排除项、少起 `conhost.exe`、立即重跑三者各自对全量时长的贡献没有分别测。
  - 引擎里真实的门禁要等本补丁合入后才会用到新脚本。
  - 无控制台的进程（如桌面窗口方式启动的 Studio）里是否仍不闪窗口，只有单元测试和探测脚本的证据，没有肉眼确认。
- **提交**：Phase 23 自举运行期间不往 `main` 提交，改动暂留工作区，运行结束后与本条一起提交。

<a id="20261210-063300-review-tiers"></a>
### [20261210-063300-review-tiers] 评审意见分级：只有真实场景问题才触发返工

- **起因**：Phase 21 的 M1 连续三次被里程碑评审驳回，每次都用满 2 轮返工。评审在隔离仓库里做故障注入，每轮都找出新的外部交错场景，问题集合不收敛（经过见 20261210-073000-p21-manual-merge）。两个根因：RFC 没写清「保证到哪一层」；评审没有现实性门槛，极端场景全部算阻断。另外查到，里程碑评审只拿到 RFC 的前 3000 个字符，P21 的「已知限制（本期接受）」在第 276 行，评审很可能根本没看到。
- **分级规则**（用户 2026-12-10 确认草案）：`blocking_issues` 每项带 `tier`，取值如下。
  - `blocking`：真实使用中会出错。单个进程按正常顺序就能触发，或违反 RFC 契约或验收标准、有安全问题、既有默认路径回归。只有这一级触发返工。
  - `known_limitation`：只在外部进程、git 钩子或仓库的其他使用者恰好插进两个步骤之间时才出错。不阻断，记事件并写进战报。RFC 列为已知限制或「只需发现并报告」的交错，一律算这一级；RFC 写明必须保证的交错，照旧算 `blocking`。
  - `suggestion`：不阻断，并入 `nitpicks`。
- **改了哪些提示词**：
  - `prompts/l1_milestone_reviewer.md`：新增第 3 条分级规则；第 4 条改为「没有 `blocking` 级问题就必须 PASS」。
  - `engine.py` 的 `_run_review`（里程碑评审和任务评审共用）：输出格式里给 blocking_issues 加 `tier`，并附 `_REVIEW_TIER_RULES` 全文。
  - 里程碑评审的验收标准里另附 RFC 的边界相关小节（`extract_boundary_sections`）全文，最多 6000 字，不再受前 3000 字截断影响。
  - `brainstorm.py` 生成 RFC 的提示：涉及线程、后台、锁、共享 git 状态或其他进程时，在 Constraints 末尾写 `### Concurrency & Boundaries`，分「Must guarantee」「Detect and report only」两张清单。
  - `rfc_format.py` 的整理提示：这一小节和约束一起逐字保留。
- **解析与流程**：
  - `schemas.py` 的 `ReviewVerdict`：新增 `known_limitations`、`downgraded_from` 两个字段和 `rework_dict()`。没有 `tier` 或 tier 无法识别的问题照旧算阻断，所以旧输出读出来和以前完全一样。也接受顶层的 `known_limitations` 数组（字符串或对象）。
  - 降级兜底：评审返回 `MINOR_FIX` 或 `MAJOR_REWORK`、列了问题、但没有一条是 `blocking` 时，改为 `PASS` 并记下 `downgraded_from`。没列任何问题的驳回（例如 JSON 格式错时合成的驳回）和 `PLAN_AMENDMENT` 不动。
  - `engine.py`：有已知限制或发生降级时，记一条 `review_known_limitations` 事件（payload 含 target_id、artifact_key、downgraded_from、items）。任务返工和里程碑返工的反馈改用不含已知限制的版本，避免修复者去追这些问题。
  - `report.py`：战报新增「已知限制（评审未阻断）」一节，每个评审对象取最新一次评审。
  - `rfc_checker.py`：`extract_boundary_sections` 按标题提取 concurrency、boundar、known limitation、guarantee、review scope、并发、边界、已知限制、必须保证、评审口径相关的各节，截到下一个同级或更高级标题为止，代码块里的 `#` 行不算标题。RFC 正文提到并发、线程、锁、竞态、交错却没有这类小节时，加一条提示；提示不扣分，也不影响能否过夜运行。
- **决策**：
  - 「并发与边界」做成 Constraints 下的可选三级小节，不做第 6 个必填章节。必填会让所有旧 RFC 和大量测试失效。放在 Constraints 下，`rfc_format` 恢复约束原文时会把它一并带回。
  - 「RFC 已标为已知限制的场景不得阻断」只能靠提示词约束，代码没法做语义匹配。代码层的保证是 tier 字段加降级兜底。
- **回放验证**：P21 运行 `run-request-94056a…bf346e` 最后一轮评审 `out/milestone_M1_review_r2.json` 已复制为 `tests/fixtures/review_tiers/p21_milestone_M1_review_r2.json`，见 `tests/test_review_tiers.py` 的 `P21ReplayTests`。
  - 原输出不带 tier，照旧读成 MAJOR_REWORK、3 条阻断（兼容）。
  - 按新规则分级：第 1 条（post-checkout 钩子把 main 移回、仍报成功）和第 2 条（外部进程在 stash push、list、pop 之间插入条目）属于外部交错，降为已知限制。第 3 条（`gates.py` 回调异常不受 `capture_command_errors` 控制，默认路径把写库错误记成门禁失败）是默认路径回归，仍阻断。结论仍是驳回，但只剩 1 条，返工范围收敛。
  - stash 那条有个判断点：本机多个会话共用 stash 栈是真实情况。新规则下交给 RFC 作者决定，作者把它列进「必须保证」就照旧算阻断。
- **与 P22 的关系**：P22 已立项（a7d1b68），本分支已变基到它之上。P22 不改 `prompts/`，但会在 `_run_review` 的 malformed 分支附近加 `_MALFORMED_REVIEW_PREFIX` 和两个参数，和本次加日志的位置相邻，后合入的一方预计要手工解一处小冲突。P22 新增的核心任务审核按「与原有驳回分支相同的文字」组织反馈，合并后应改用 `rework_dict()`。P22 RFC 的「评审口径」「必须保证与只需接受」「已知限制」三节都能被提取到（2284 字）。
- **验证**：
  - `tests/test_review_tiers.py` 新增 17 项，覆盖：旧格式兼容、分级路由、降级与不降级的边界、未知 tier 阻断、顶层 known_limitations、往返相等与返工反馈、P21 回放、边界小节提取（含中文标题和 P22 写法）、缺小节提示不扣分、战报一节、`_run_review` 记事件且提示词含分级规则。与 `test_rfc_checker` 合跑 50 项通过。
  - 全量 `python scripts/run_tests_parallel.py`（变基前那次）：207 个模块，2633 项。`test_conflict_resolver_engine` 首跑失败、重跑通过，记为 FLAKY。`test_web_fullstack` 失败，原因是本工作树没有 `web/node_modules`，vite 找不到；把主仓库的 `node_modules` 用目录联接接进来后，单独重跑 5 项通过。变基到 a7d1b68 并放宽标题匹配后重跑全量：207 个模块 2634 项，0 失败。6 个模块首跑失败、单独重跑通过，记为 FLAKY：cli_usage_billing、conflict_resolver_engine、engine_lineage、engine_notifications、final_gate_background、wave1_engine_git_db。首跑失败都是超时或 `unable to open database file`，这一轮耗时 1085 秒，比上一轮的 583 秒慢近一倍，机器负载高。
  - 没有在真实运行里实测评审模型是否按 tier 输出；这要等下一次自举运行的里程碑评审产物。
- **未做**：没有合入 main，没有推送。README 等用户确认后再更新。

<a id="20261211-121023-review-tiers-merged"></a>
### [20261211-121023-review-tiers-merged] 合入评审意见分级分支，并补上与 Phase 22、Phase 23 的衔接

- **目的**：`docs/UPCOMING_PHASES_PLAN.md` 1.1 第 2 项。分支 `claude/nervous-hawking-d3174a`（`d455392`、`9213ae5`，内容见 `20261210-063300-review-tiers`）基于 Phase 22 合入前的 `a7d1b68`，一直没有合入。Phase 21 到 Phase 23 的自举运行都在里程碑评审上熔断，这个分支针对的就是这个问题。
- **合并**：
  - 文本冲突只有 `src/vibebaton/engine.py` 一处：`_run_milestone_gate_and_review` 的 `acceptance_criteria` 里，分支加了 RFC 边界小节，Phase 23 加了交还说明 `handoff_criteria`。两项都保留，边界小节在前。
  - 衔接改动一：Phase 22 新增的场景复审退回意见（`Reviewer requested ... Address every blocking_issue:`）原来拼的是 `verdict.to_dict()`，会把已知限制也交给执行者去修。改成分支引入的 `verdict.rework_dict()`，与另外三处返工意见一致。
  - 衔接改动二：`ReviewVerdict.from_dict` 的降级条件加了一项，评审同时给出 `escalate_reason` 时不降级。
  - 衔接改动三：`web/src/i18n/liveEvents.ts` 给新事件 `review_known_limitations` 加了中英文名称和摘要，否则时间线上显示的是原始事件名。
- **审查**：合并结果交 Fable 5.2 Medium 做了一轮只读审查，重点看与 Phase 22、Phase 23 新代码的交互和降级规则的安全性。结论是没有阻断项。采纳的意见：
  - 上面的衔接改动三。
  - 范围延期（`_scope_deferral_items` 与延期确认）用「`blocking_issues` 非空」作拒绝条件，分级之后已知限制和建议不再挡住延期。判断方向是安全的，补了两条测试钉住这个行为。
  - `LOG-INDEX.md` 里分支条目的行号和提交栏。
  - 「带升级理由的驳回不应被降级」的建议，即衔接改动二。
- **没有采纳、留作已知问题**：
  - 降级得到的通过如果随后因候选提交变化被改回 `MINOR_FIX`，落库的结论里会同时有 `MINOR_FIX` 和 `downgraded_from`。只影响展示。
  - 战报的已知限制小节取每个对象最后一条事件；后一轮评审没有已知限制时不写事件，旧一轮的条目仍会出现。
  - 边界小节只传给里程碑评审，任务复审和场景复审只能按通用规则判断层级。
  - 引擎级用例没有覆盖场景复审路径上的降级，也没有断言三处真正发给执行者的提示词。
- **决策**：
  - 降级规则的风险判断为可接受：层级缺失或写错一律按阻断处理；只有 `MINOR_FIX` 与 `MAJOR_REWORK` 会降级；每次降级都记事件并进战报；任务级评审之后还有里程碑门禁与评审，里程碑之后还有人工终审。
  - 本项目自己的开发已经不再自举（用户 2026-12-11 决定），这项改动的效果要到外部试点或用户实际使用时才看得到。
- **验证**：
  - 合并后在干净工作树里跑全量：216 个模块 2,821 项，704 秒，0 失败，0 个 FLAKY。
  - 定向：`test_review_tiers`（20 项，其中 3 项是这次新增的）、`test_scene_mode_engine`、`test_rfc_checker`、`test_engine_lean_flow`、`test_handoff_and_retry_model_engine` 通过。
  - 前端：`liveEvents.test.ts` 67 项通过，`tsc --noEmit` 无错误。衔接改动之后前端全量在提交前重跑一遍，结果见提交。
- **未验证**：没有用真实模型跑过带层级的评审；评审模型是否会按提示词正确标层级，没有数据。

<a id="20261211-121258-p24-rfc-promoted"></a>
### [20261211-121258-p24-rfc-promoted] Phase 24 立项：签收页代码变更审阅与逐行批注（十二项取推荐值，不再自举）

- **来源与授权**：`docs/UPCOMING_PHASES_PLAN.md` 第 2 节与 `docs/NEXT_STEPS_ANALYSIS.md` 9.1 第 2 项（用户已确认的候选）。用户 2026-12-11 授权按推荐值持续推进直到说「停止」，并决定 Phase 23 之后不再自举：宿主会话（Fable 5.2 High）定计划、拍板、终审；Fable 5.2 Medium 做代码审查；Opus 5.5 XHigh 做核心实现；Opus 5.5 Medium 做批量工作。
- **立项动作**：对 `bd4038a` 打标签 `pre-rfc-p24-20261211`；Phase 23 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P23.md` 并登记到 `docs/RFC_HISTORY.md`；`.baton/00_RFC.md` 换成 Phase 24；`AGENTS.md` 的现行规范一行改为 Phase 24，新增「施工方式」一节写明不再自举；`docs/UPCOMING_PHASES_PLAN.md` 1.1 标出已完成的前置事项。
- **范围概要**（3 个里程碑）：
  - **M1 后端**：新增 `src/vibebaton/signoff_diff.py` 与只读接口 `GET /api/runs/<built-in function id>/diff`。按 `start_sha` 与 `result_sha` 两个提交取本轮增量；文件按类别与标记（评审点名、经历过返修、核心任务）排出五级优先级；单文件 800 行、合计 6,000 行以内内联，其余按文件加载。
  - **M2 前端**：新增 `SignoffDiffViewer`，按优先级或按里程碑与任务两种视图；点行号写单行或多行批注，草稿存浏览器本地；`compileLineAnnotations` 把批注编译成确定的 Markdown。
  - **M3 接线**：审阅器放进签收页现有的 `#signoff-files` 区块；批注经 `stopAndReplan` 存入会话，在 `revisionNote` 末尾原样追加，随修订说明进入子运行。
- **前置复核**：
  - 起草前派 Opus 5.5 Medium 做了一次签收页与修订链路的只读调研，纠正了两处错误认识：签收页点「要求修改」不直接调用修订接口，而是先回蓝图页；引擎内部的合入都是 squash，修复轮提交只留在里程碑分支上。
  - 草稿交 Fable 5.2 Medium 对照代码复核：阻断 5（Git 封装是文本模式会切错行、没有现成的评审产物解析函数、截断文件的按钮死循环、加载失败形态有两种读法、测试环境没有 `localStorage`）、应改 17、小问题 11，逐条裁决后改入第 2 版。
  - Phase 23 与评审意见分级合入后，点名的符号按 `bd4038a` 重新核对，签收页相关文件未被改动。
  - `rfc_checker` 自检 100 分、无警告。按新的施工方式，这项检查只作草稿自检。
- **自行拍板的 12 项决策**（列在 RFC 末尾，待用户复核）：差异只看本轮增量；审阅器放进现有区块不新增落点；评审点名取每一轮的原始产物；里程碑级返修从里程碑分支的修复提交取；任务级返修用事件判断；编译结果用英文标题；只有批注也能提交；批注同时进蓝图页输入和修订说明末尾；只在能发起修订时开放批注；增删行底色用现有的两个令牌；各项体量数值；不做语法高亮和并排视图。
- **未做**：界面文案的 Gemini 顾问复核放在 M3 定稿时做；README 等用户确认后再改。

<a id="20261211-143306-p24-merged"></a>
### [20261211-143306-p24-merged] Phase 24 完成：签收页代码变更审阅与逐行批注（宿主直接施工，未自举）

- **目的**：`.baton/00_RFC.md`（Phase 24）。签收页直接看本轮运行的代码差异，按确定性规则排序，点行号写批注，要求修改时批注原样进入修订运行的修订说明。
- **施工方式**：第一期不自举。宿主会话（Fable 5.2 High）定计划、裁决审查意见、终审；三个里程碑的实现和三轮审查后的修正由 Opus 5.5 XHigh 子代理完成，文案定稿与文档同步由 Opus 5.5 Medium 完成，每个里程碑由 Fable 5.2 Medium 做只读审查。M1 与 M2 在两个工作树里并行，随后合到 `feat/p24-signoff-diff`。
- **改了什么**：
  - 后端：新增 `src/vibebaton/signoff_diff.py` 与 `GET /api/runs/{id}/diff`（`web_server.py` 一条路由、一个处理函数）。按 `start_sha` 与 `result_sha` 取两点差异；类别与标记决定五级优先级；单文件 800 行、合计 6,000 行、200 个文件以内内联，其余按 `?file=` 加载；响应带里程碑与任务的对照表。
  - 前端：新增 `SignoffDiffViewer.tsx`、`SignoffDiffViewer.css`、`signoffAnnotations.ts`；`client.ts` 加类型与 `getRunDiff`；`messages.ts` 在 `guided.signOff.diff` 下加文案。
  - 接线：`GuidedSignOffPanel.tsx` 在 `#signoff-files` 里渲染审阅器，持有批注钩子；`GuidedWorkbench.tsx` 把 `line_annotations` 存进会话的 `guided_revision`，并在 `revisionNote` 末尾原样追加。
  - 文档：`docs/guided2/session_contract.md` 新增「Sign-off diff」小节；RFC 随审查意见同步修订。
  - 测试：新增 `tests/test_signoff_diff.py`、`tests/test_signoff_diff_api.py`、`tests/test_signoff_annotations_revision.py`、`SignoffDiffViewer.test.ts`、`signoffAnnotations.test.ts`，以及 `GuidedSignOffPanel.test.ts`、`GuidedWorkbench.test.ts` 里的新增用例；前后端共用 `tests/fixtures/signoff_annotations/` 下的编译格式夹具。既有用例没有改动。
- **审查发现并修掉的问题**（都有实验或测试复现）：
  - M1：读取运行会顺带清理已死进程的执行锁，改用只读读取；路径含方括号时被 Git 当成通配模式，命令加 `--literal-pathspecs`；类型变更的补丁有两节，原来只留一节；用户开了 `diff.suppressBlankEmpty` 时行号错位；里程碑日志靠十六进制形状识别提交，改用明确的分隔格式；评审路径改为按已知的工作树前缀去除。
  - M2：不能批注时已打开的输入框会丢字；清草稿依赖副作用，组件卸载后会残留；提交期间批注清单变空；每敲一个字整个审阅器重渲染；任务归属里程碑靠编号前缀推断，改为接口给对照表。
  - M3：批注原话里的标题、列表、命令块，以及以 `test-`、`验收-` 开头的路径，会被子运行 RFC 的验收条目与验收命令提取函数当真。原话与引用都放进围栏，标题加 `Note on` 前缀。
  - 终审：最终全量回归发现一次修正往 `.gitattributes` 加了一行，而 `tests/test_studio_locations.py` 把它钉死为一行。已还原，改为前端读夹具时统一换行。
- **决策**：RFC 末尾列了 15 项自行拍板的决策，待用户复核。施工中新增的三项是：接口带里程碑与任务的对照表；批注进围栏、标题加前缀；文案经 Gemini 顾问复核后 12 条文案建议全部采纳，交互建议采纳一条（提示批准合入不带批注）、两条已满足、两条不采纳。
- **已知问题**（写进 RFC 的「只需接受」）：
  - 提交修订在停止请求发出之前失败时，页面回到签收页但不显示失败原因（本期之前就有）。
  - 本地存储不可用时，提交失败一次批注会丢。
  - 批注路径含 `concurrency` 这类字样时，这条批注会被当成边界小节多送给里程碑评审。
- **验证**：
  - Python 全量（`feat/p24-signoff-diff` 的 `196445a`，干净工作树）：219 个模块 2,870 项，775 秒，0 失败，2 个模块在负载下首次失败、重跑通过（`test_conflict_resolver_engine`、`test_engine_lineage`，与本期改动无关，此前各轮也出现）。
  - 前端：175 个文件 2,640 项通过，`tsc --noEmit` 无错误，`npm run build -- --configLoader runner` 成功。
  - 浏览器走查：用测试夹具起一个进程内的 Studio（本分支代码，守护进程用替身），在临时仓库里造一次待终审的谱系运行。确认：差异显示、原因徽标、按优先级与按任务两种视图、大文件按需加载（1,046 行）、单行与多行批注、刷新后草稿保留、中英文与深浅主题；只带批注提交修订后，会话里的 `guided_revision` 含 `line_annotations`，`guided_input` 以批注块结尾，运行变为已接替，本地草稿被清除。加载 1,047 行后输入一个字符的同步处理耗时中位数 0.4 毫秒。
  - 走查中发现并修掉一处：有批注时总体意见可以不填，输入框的占位文字仍写着必填。
- **未验证**：
  - 没有用真实模型走完「回蓝图改写、重新发车、子运行读到批注」这最后一段，这一段由后端测试和工作台测试覆盖。
  - 批注的编辑与删除、从批注清单定位到代码行，只有单元测试，没有在浏览器里点过。
  - 没有在真实的大型运行上看过差异（本仓库已完成的谱系运行都有 `start_sha`，可以在重启后的 Studio 里打开查看）。
- **提交**：`feat/p24-signoff-diff` 上的各个提交（含本条），快进合入 `main`。

<a id="20261211-192111-scene-test-hermetic"></a>
### [20261211-192111-scene-test-hermetic] 查明并修掉全量回归占满内存的原因：一条测试读了本机配置

- **目的**：2026-12-11 上午在主工作区跑全量回归时，`tests/test_scene_mode_engine.py` 的进程 20 分钟涨到 83 GB，把系统内存耗尽（见 `20261211-103532-gate-speedup`）。当时只知道与本机的 `.baton/baton.toml` 有关，没查到是哪段代码。
- **根因**（带 1.5 GB 内存上限重现，12 秒触顶，导出调用栈定位）：
  - `configure_codex_cli` 从检出目录自己的 `.baton/baton.toml` 读 Codex 命令模板。已提交的版本没有 `{speed}` 占位符，三条用例靠这一点触发「带速度档的模型配不上模板」的报错。
  - 主工作区的本机配置给命令加了 `service_tier="{speed}"`，报错不再发生。`test_lineup_reviewer_template_error_still_propagates_without_core_recovery` 于是把一个没有设定行为的进程替身交给真实的 `run_provider_cli`。
  - `cli_runner.py` 的 `_drain` 循环读输出直到读到空。替身的 `read()` 永远返回一个非空的替身对象，而且不让出事件循环，超时检查轮不到执行；替身每被调用一次就记一条调用记录，内存因此无限增长。
  - 产品代码没有这个问题：真实进程的输出流在结束时返回空字节。
- **改了什么**：
  - `tests/test_scene_mode_engine.py`：命令模板写成测试里的常量 `CODEX_COMMAND_WITHOUT_SPEED`，不再读检出目录的配置，去掉不再使用的 `tomllib` 导入；出事的那条用例给进程创建的替身加了 `side_effect`，万一被调用会立即报错而不是空转。断言没有改。
  - `AGENTS.md`：全量回归只在干净工作树里跑的理由改写（仍然保留这条约定，因为主工作区有未提交的改动）。
  - `docs/UPCOMING_PHASES_PLAN.md`：Phase 24 标为已完成；门禁提速标为已提交；决策 2 记下 Phase 25 直接立项的依据。
- **放弃的做法**：在 `_drain` 里加读取次数上限。真实的流不会出现这种情况，为测试替身改产品代码不值得。
- **验证**：在带本机配置的主工作区里，用带内存上限的包装脚本跑整个模块，43 项通过，用时 116 秒，没有触顶；改之前同样的命令 12 秒涨到 1.5 GB。`tests/test_panel.py`（另一处读检出目录配置的测试，只做解析）26 项通过。
- **顺带完成的 Phase 24 收尾**：本机 Studio（7860 端口）已重启并加载评审意见分级与 Phase 24 的代码；用 Phase 23 的真实运行（`…822ee3`）调 `GET /api/runs/{id}/diff`，返回 23 个文件、新增 4,402 行，四个优先级都有文件，用时 2.3 秒。工作树 `D:\Projects\VibeBaton-p24` 和分支 `feat/p24-signoff-diff`、`feat/p24-signoff-diff-web` 已删除。

<a id="20261211-194308-p25-rfc-promoted"></a>
### [20261211-194308-p25-rfc-promoted] Phase 25 立项：未运行节点单点改模型与规划后暂停

- **目的**：按 `docs/UPCOMING_PHASES_PLAN.md` 第 3 节立项 Phase 25。Phase 24 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P24.md`，`.baton/00_RFC.md` 换成 Phase 25。回退标签 `pre-rfc-p25-20261211` 打在立项前的 `main`。
- **起草过程**：Opus 5.5 Medium 做只读代码调研，宿主（Fable 5.2 High）据此起草，Fable 5.2 Medium 对照代码复核一轮（阻断 2、应改 13、小问题 7），逐条裁决后全部改入。`rfc_checker` 的结果见本条「验证」。
- **与计划稿不同的三处**（理由都来自代码事实）：
  - 规划后暂停做成发车选项 `pause_after_plan`，不加进审批门禁清单。加进清单会让「逐步确认」预设和旧的交互模式自动带上它，已保存的四门禁策略会被识别成「自定义」，它还会获得「同类自动放行」。
  - 里程碑在结束前都能改，不限于 `PENDING`。里程碑在第一个任务开跑前就是 `RUNNING`，照搬任务的规则等于几乎不能改；改成下一次评审或修复起生效后，评审反复退回时可以直接换评审模型。
  - 逐任务评审只能换模型，不提供「关闭评审」；里程碑评审模型只有一个（双审仍暂缓）。
- **复核改掉的要点**：前端 `DecisionKind` 加新类型会撞上被钉死的文案键集合，改为收窄类型并走专门文案；发车请求是 `GuidedBrainstormStep.tsx` 组装的，不是发车栏；强度或速度填不进命令模板的写法会让运行在派发时直接失败，必须在写入时拒绝；手动指定与自动升档、`retry_model` 的相互作用写明；修订继承不能照搬 `lean_flow`（那条路只在有 `lineup` 时读得到）；只校验改动过的项；前端的可改性还要看实时快照里的节点状态。
- **决策**：RFC 末尾列了 15 项自行拍板的决策，待用户复核。计划稿 1.3 第 2 条原定立项前再向用户确认主题；轮到它时用户正要求按计划继续自动推进，据此直接立项，用户可随时叫停。
- **施工安排**：M1（事件覆盖与引擎读取）、M2（写入接口与规划后暂停）都改 `engine.py`，按顺序交 Opus 5.5 XHigh；M3（画布编辑器、发车开关、决策卡）按 RFC 的接口形状并行施工；每个里程碑由 Fable 5.2 Medium 审查，宿主裁决并终审。
- **验证**：`rfc_checker.check_rfc_readiness` 得 100 分，无缺失章节、无警告；提取出的验收命令是全量门禁的四条。实现尚未开始。

<a id="20261211-194445-audit-fixes"></a>
### [20261211-194445-audit-fixes] 核查后专项修复

- 2026-12-11 19:44 PST 起。用户授权在 15 分钟内修复本次审计问题。以 `4b2c30b` 为基线，在独立工作树的 `codex/audit-fixes-1211` 上施工。隔离主区未提交动效和桌面工作，Phase 25 的两个工作树由原会话继续维护。
- Git 与签收（B01、B02、B09、B11）。恢复 stash 时保留索引，失败保留恢复材料。解决冲突后用暂存树重建门禁目录。签收显示未恢复的 stash 及失败原因，后台审批恢复前核对检出位置。撤回时刷新差异并拒绝旧提交的单文件响应。签收差异改为受大小限制的分批读取。
- 运行与费用（B04、B05、B06、B08、B10）。在冷却、排队后和调用前复核暂停和停止，费用用十进制判断硬上限，解析毫秒，缺失 HTTP 用量标为未知。恢复核对任务、里程碑和依赖，结构发生变化时提示还原或重规划。
- 会话与证据（B03、B07、B12、B13）。按实际 UTF-8 字节限制会话文件，防止超限覆盖。区分基础命令和带冒号的脚本。实时快照复用已读事件，闲置时检查数据库版本。前端单独刷新选中的较早活跃运行。诊断按最近一次相同角色、任务、里程碑的调用配对。
- 工程维护（B14、B15）。测试脚本遇到空套件返回非零。wheel 内含默认配置、预设和提示词。工作流实验室按需加载，三组 React 测试等待状态更新完成。尝试同时延迟加载设置页时有 10 项交互测试失败，已恢复设置页同步加载。
- 回归。Python 分批定向运行，按模块去重并计入补充用例，共 32 个模块 764 项最终通过。运行恢复模块并发时等待超时，重跑通过。HTTP 派发测试首次暴露保存提示词过程中暂停仍可能发起调用，调整顺序后整个模块两次复查通过。Git 2.55 在只暂存 A、工作区还原至 HEAD 时会写入 stash 后报空补丁，已限定处理该错误且核对工作树和新 stash，新增回归通过。Windows 仅对带空 Git 配置值的测试子进程隔离继承配置，测试入口 9 项通过。
- 前端 175 文件 2,650 项通过，类型检查及生产构建通过，无 React act 警告。主 JS 从 1,909.47 kB 到 1,834.50 kB，仍有 Vite 体积警告。独立副本叠加主区代码改动和动效净增量补丁 W01 后，2,654 项、类型及构建也通过。W01 依赖另一会话尚未提交的三档偏好实现，补丁单独交付。未覆盖主区的文件。
- 离线复查。临时仓库 201 个小文件，签收差异 Git 调用 204 次降到 6 次，新旧响应完全一致，独立重测用时 0.271 秒。模拟暂停后新请求 0 次，1 美元额度在第 10 次 0.1 美元后停下。wheel 在源码外安装，读取 8 项预设并成功初始化。撤回后组件的提交标识与接口一致，重载不丢待恢复的 stash。
- 状态为已自测，待用户验收。15 分钟内未重跑全部 Python 测试。上轮浏览器访问受管理策略阻断，本轮验证到 React 挂载和本地 HTTP，未启动真实模型或重启 Studio。工作树保留未提交差异，未合入或推送。回退可对基线 `4b2c30b` 的净增量补丁做反向检查。合入时与 Phase 25 的引擎、页面修改一起再验收。

<a id="20261211-201449-audit-integration"></a>
### [20261211-201449-audit-integration] 审计修复提交、全量复验与主分支合入

- 用户授权提交与合入本次修复，要求全量通过后再推送，保护 Phase 25。以 `4b2c30b` 为起点，逐字节核对上轮补丁与暂存差异后提交 `0a42b16`，仅含 B01–B15 和对应优化。W01 依赖其他会话未提交的三档动效功能，继续单独保存。未改动 Phase 25 的工作树。
- 首次 Python 并发回归中，实时推送测试连续两次在 Windows 清理时遇到 WinError 32。新增测试在发送快照时测出仍有 1 个已打开的数据库连接。已停止该轮调度，结果不计入最终通过数。
- 修正 `src/vibebaton/web_server.py`。空闲时用短连接检查最后一条事件、任务、里程碑和配额，返回首帧前和等待时释放数据库文件。新增 `tests/test_web_server.py` 回归。修后 4 项实时推送测试通过。前端 175 个文件 2,650 项、类型检查和构建通过，工作流实验室独立加载，主包仍有体积告警。
- 状态为正在复验。回退参考为修复前提交 `4b2c30b`。待核对 Python 全量、Phase 25 试合并、主工作区变更保留及远端状态。
- 20:31 PST 补充。用户确认 W01 保留独立补丁，等三档动效功能合入后再发布。独立副本试合并 `924e446`、Phase 25 后端 `e449ea5` 和前端 `356a372`（前端差异与采样时一致），前端 2,689 项、类型检查和构建通过。后端节点改模模块有 14 项失败，共用的人工接手测试也能复现。测试先登记两个独立任务，再在文件里补依赖，导致新保护按预期拒绝不一致的计划。已停止过期版本的测试调度。
- `tests/test_handoff_and_retry_model_engine.py` 现在先设置依赖再登记任务。死锁用例将故意构造的环同时写入登记记录，不改生产逻辑和原有断言。死锁、重试和计划变化保护等 10 项定向通过。待重新验证全部模块。
- 已使用内置浏览器在临时 Git 和 SQLite 项目中走查，以测试替身代替真实模型与守护进程。撤回修订后文件数从 1 变为 0，页面立即切换到恢复后的提交。审批合入后刷新仍可恢复，实测还原后暂存区为 A、工作区为 B，再刷新无重复入口。工作流实验室和设置均可正常打开。
- 20:56 PST，`685a616` 完成修正并快进合入 `main`。在干净的修复工作树运行 `python scripts/run_tests_parallel.py --keep-going -j 8`，219 个模块全部运行，共 2,896 项，跳过 11 项，0 个模块失败，耗时 1,294.380 秒。测试进程使用同一套 Git for Windows 2.55.0 自带的 mingw64/bin 入口，未改机器设置。首次波动的 `test_wave1_engine_git_db`、`test_engine_lineage`、`test_guided_lineage_api`、`test_gates` 自动复试通过，另以 `-j 1 --no-retry` 复跑 72 项，0 失败。前端最终提交 175 文件 2,650 项、类型检查、生产构建全部通过，Vite 仍提示主包较大。
- Phase 25 试合并副本同步上述共用测试数据修正后，改模型引擎、改模型接口、规划确认和调度 4 模块共 58 项通过，0 重试。此次未合入或修改两个 Phase 25 分支。主区 15 份已跟踪改动、5 份未跟踪文件已分类备份并比对，交叠的 `src/vibebaton/cli.py` 双向还原校验通过。W01 独立补丁仍能应用。已自测，待用户验收。未重启用户 Studio，未调用真实付费模型。交付时仅推送已验代码和本条日志，远端 SHA 以推送后核验为准。

<a id="20261211-215413-p25-merged"></a>
### [20261211-215413-p25-merged] Phase 25 完成：未运行节点单点改模型与规划后暂停

- **目的**：`.baton/00_RFC.md`（Phase 25）。任务开跑前可单独指定执行模型和逐任务评审模型；里程碑结束前可单独指定评审模型和修复模型；发车时可选「规划完成后暂停」，规划器出图后先停下，调好节点、确认后才开跑。
- **施工方式**：不自举。宿主（Fable 5.2 High）起草 RFC、裁决审查意见、通读全部后端改动并终审。后端 M1、M2 与前端 M3 各由一个 Opus 5.5 XHigh 子代理实现，在两个工作树里并行；文案落地由 Opus 5.5 Medium 完成；RFC 草稿、前端、后端各由 Fable 5.2 Medium 做一轮只读审查。
- **改了什么**：
  - 事件与读取：`diagnosis.py` 新增 `NodeModels`、`node_models`，从只追加的 `node_model_updated` 事件算出节点当前的指定。`engine.py` 四处读取：任务执行（排在 `retry_model` 之下、其余各级之上，对每次尝试生效，并关闭自动升档）、两条逐任务评审路径（只换模型，不新增评审）、里程碑评审（每次评审前重读事件）、里程碑修复（`milestone_retry_model` 优先）。
  - 写入：`db.py` 的 `record_node_models` 在一个 `BEGIN IMMEDIATE` 事务里检查状态并追加事件。任务只在 `PENDING` 时能改；里程碑在 `PASSED`、`FAILED`、`SKIPPED` 之前都能改。
  - 接口：`GET`、`PUT /api/runs/{id}/node-models`。`PUT` 只校验改动过的项，只接受可选项清单里的模型，并校验强度与速度能填进命令模板；执行与修复不接受 `http` 提供方。
  - 规划后暂停：发车请求的 `pause_after_plan` 存进 `guided_launch_selection`，修订运行沿用；`db.py` 的 `wait_for_plan_signoff` 每次运行最多打开一次 `plan_signoff` 决策。它不在审批门禁清单里，`ALLOWED_APPROVAL_GATES` 和预设没有变。
  - 前端：新增 `NodeModelEditor`；画布抽屉里的任务面板和里程碑面板带编辑器，有指定的节点卡片显示「自选模型」小标；发车页新增「规划完成后暂停」开关；`plan_signoff` 决策卡有专门的标题、提示语和按钮；停在这个决策期间，选中的节点占据抽屉，任务面板的返回按钮显示「返回规划确认」；时间线新增「模型已调整」。
  - 文档：`docs/guided2/session_contract.md` 新增「Node models」小节；RFC 随审查结论和定稿文案同步。
  - 测试：新增 `tests/test_node_models_engine.py`、`tests/test_node_models_api.py`、`tests/test_plan_signoff.py`、`NodeModelEditor.test.ts`，以及各前端测试文件里的新增用例。既有 Python 测试文件没有改；前端既有断言只改了引用被改掉文案的那几条。
- **与另一条线的衔接**：施工期间另一个工具把审计修复 B01–B15 合进了 `main`（`0a42b16` 到 `cc6033b`）。联调分支 `feat/p25-integration` 从 `cc6033b` 开出，合入两个 Phase 25 分支时四个重叠文件都是自动合并，没有冲突。
- **审查发现并修掉的问题**：
  - RFC 草稿（阻断 2、应改 13、小问题 7，全部改入）：前端 `DecisionKind` 加新类型会撞上被钉死的文案键集合；发车请求是 `GuidedBrainstormStep.tsx` 组装的；填不进命令模板的强度或速度会让运行在派发时直接失败，必须在写入时拒绝；手动指定与自动升档、`retry_model` 的相互作用；修订继承不能照搬 `lean_flow`。
  - 前端（阻断 1、应改 2、小问题 3）：停在 `plan_signoff` 时决策卡一直占着抽屉，点节点打不开编辑器，原测试只走元素树所以没发现；保存的值变回旧值时被放弃的草稿会复活；晚到的保存结果会覆盖另一次运行的数据；选项消失后草稿仍会被提交。
  - 后端（无阻断，应改 1、小问题 5）：审查者用 14 个变异逐条验证测试，12 个被抓住，1 个漏网（「不能等待」时提前返回，已补断言），1 个让测试空转不结束（去掉自动升档的防护，已给测试替身加调用上限，现在 18 秒内报错）；前后带空白的模型写法改为拒绝；补了场景评审路径「不新增评审」的用例。
- **文案**：Gemini 4 Neon High 复核后采纳 16 条，包括画布小标由「手动」改为「自选模型」、拒绝按钮由「先不开始」改为「先暂停」。决策卡提示语里「暂停后恢复会直接开跑」那半句没有按建议删掉，因为抽屉里的决策卡不显示按钮说明。交互建议采纳一条（返回按钮改名），不采纳三条（显示默认模型、离开时确认未保存改动、画布顶部提示条）。
- **顺带修掉 `main` 上的一处问题**（`scripts/run_tests_parallel.py`）：审计修复新增的测试 `test_inherited_empty_git_config_does_not_break_later_git_commands` 在本机 Python 3.13.2 上必然失败，在 `main`（`cc6033b`）上同样失败。原因是这个版本的 Python 在设置空环境变量时就把它删掉了，脚本只检查「值为空」，没检查「值已丢失」。防护改为两种情况都覆盖；没有 `GIT_CONFIG_COUNT` 时行为不变。
- **决策**：RFC 末尾列了 17 项自行拍板的决策，待用户复核。与计划稿不同的三处是：规划后暂停做成发车选项而不是审批门禁；里程碑结束前都能改；逐任务评审只能换模型、不能关闭。
- **验证**：
  - Python 全量（联调分支 `ee53547`，干净工作树）：222 个模块 2,939 项，757 秒。1 个模块失败，就是上面那条 `main` 上的测试；2 个模块在负载下首次失败、重跑通过（`test_conflict_resolver_engine`、`test_final_gate_background_busy`）。修掉之后用并行脚本重跑 `test_run_tests_parallel` 等 3 个模块，26 项通过。修掉之后没有再跑一遍全量：改动只在设置了 `GIT_CONFIG_COUNT` 时才走到。
  - 前端：176 个文件 2,691 项通过，`tsc --noEmit` 无错误，`npm run build -- --configLoader runner` 成功。
  - 浏览器走查（联调分支代码，进程内 Studio，守护进程用替身，临时仓库，一次停在 `plan_signoff` 的运行）：决策卡的标题、提示语和按钮；点任务和里程碑打开带编辑器的面板；选模型后强度取默认值；应用后小标和时间线出现；执行与修复的下拉没有 `http` 提供方的模型，评审的有；刷新后指定还在；恢复默认后小标消失；中文与浅色主题；批准后运行继续、抽屉回到运行总览、任务仍带着选好的模型；发车页的开关出现在审批策略下方且默认关闭。
- **未验证**：
  - 没有用真实模型跑过带手动指定的任务；引擎的读取由脚本化替身的引擎测试覆盖。
  - 没有从发车页带着开关实际发一次车（走查用的运行是通过接口造的）；发车页开关只看了中文浅色。
  - 保存失败的各种提示只有单元测试。
- **已知问题**（写进 RFC 的「只需接受」）：
  - 界面不显示「不指定时会用哪个模型」；离开抽屉或切换节点时不提示未保存的改动。
  - 中文界面下，决策卡里服务端生成的那句提示仍是英文；所有决策类型都是这样。
  - `tests/test_node_models_engine.py` 一个模块要跑两分钟左右，慢在每条用例起约 150 次 git 进程。
- **提交**：`feat/p25-integration` 上的各个提交（含本条），快进合入 `main`。

<a id="20261211-222409-p26-rfc-promoted"></a>
### [20261211-222409-p26-rfc-promoted] Phase 26 立项：运行中模型调用的实时输出与阻塞计数

- **目的**：按 `docs/UPCOMING_PHASES_PLAN.md` 第 4 节立项 Phase 26。Phase 25 的 RFC 归档为 `docs/RFC_STUDIO_WORKBENCH_P25.md`，`.baton/00_RFC.md` 换成 Phase 26。回退标签 `pre-rfc-p26-20261211` 打在立项前的 `main`（`b5eba2c`）。
- **起草过程**：Opus 5.5 Medium 做只读代码调研；宿主用最便宜的模型在本机各跑一次极短的提示，抓到 Claude Code 2.1.317 与 agy 1.5.29 流式输出的真实事件，据此写整理规则，并裁剪成不含本机信息的测试夹具；Fable 5.2 Medium 对照代码复核一轮（阻断 6、应改 10、小问题 7），逐条裁决后全部改入。
- **与计划稿不同的三处**：
  - 不改默认命令模板。复核发现把 Claude 和 AGY 改成流式会带出三个运行器问题：失败的 Claude 调用被限流正则误判（流里每次都有 `rate_limit_event`）；stdout 的 16 MiB 累积上限保留的是开头，会丢掉结尾的结果；失败说明取 stdout 开头，会变成初始化事件。三件事记进计划文件 1.1 第 7 条，处理完再改默认值。
  - 去掉「里程碑门禁日志看不到」。调研说里程碑的全量门禁是合并阶段跑的、抽屉对不上；复核查明它的事件本来就带里程碑编号，抽屉已经能显示。看不到的只有冲突解决之后重跑的门禁。
  - 可读整理放在读取时做，落盘只写原始字节；不脱敏（与现有产物接口一致）。
- **实测确认**：Claude 的 `--output-format stream-json` 在 `--print` 下必须带 `--verbose`，否则报错退出；AGY 带 `-p` 参数时可以直接用 `stream-json`；两份真实输出经现有的 `parse_cli_output_and_usage` 解析出的文字和用量都正确。
- **顺带发现，待用户确认**：从命令行直接执行 `codex exec --json` 时三个模型名都被拒绝（`model_not_in_accessible_catalog`）。原因未查明，没有继续重试。Codex 的整理规则因此没有真实样例，按文档和现有测试里的形状写。记进计划文件 1.1 第 8 条。
- **决策**：RFC 末尾列了 11 项自行拍板的决策，待用户复核。
- **施工安排**：M1（旁路落盘、整理、接口、阻塞计数）与 M2（实时输出组件、接入、阻塞计数显示）各由一个 Opus 5.5 XHigh 子代理在独立工作树里并行实现；各由 Fable 5.2 Medium 审查；宿主裁决并终审。
- **验证**：`rfc_checker.check_rfc_readiness` 得 100 分，无缺失章节、无警告；提取出的验收命令是全量门禁的四条。实现尚未开始。

<a id="20261211-232051-p26-cloud-takeover"></a>
### [20261211-232051-p26-cloud-takeover] Phase 26 云端接手：后端 M1 与前端 M2 实现完，两处待用户决定，未合入

- **目的**：本机宿主会话派出的后端、前端两个实现代理开工约 7 分钟后撞上 5 小时用量上限，都没有提交。用户要求云端会话接手。云端从 GitHub 上的立项提交 `90bc079` 按 `.baton/00_RFC.md` 重新实现，没有用到本机工作树里的半成品。
- **施工方式**：云端宿主会话读规范和原会话的两份代理说明，派后端、前端两个子代理在两个工作树里并行实现；宿主合并、跑全量、写交接。分支名加 `-cloud` 后缀，避免与本机的 `feat/p26-live-output`、`feat/p26-live-output-web` 撞名。
- **改了什么**：
  - 后端（`feat/p26-live-output-cloud`，`9d64b58`、`2f77be2`、`9133784`）：`cli_runner` 的 `live_file` 旁路落盘；新模块 `live_output.py`（`render_line`、`read_chunk`）；`GET /api/runs/{id}/live-output`；新模块 `blocking.py`；收件箱项的 `blocked`；`session_contract.md` 的「Live output」小节；三个新测试模块。
  - 前端（`feat/p26-live-output-web-cloud`，`38e08b8`、`031cf2f`、`28c0e82`、`766d11b`）：`getRunLiveOutput` 与类型；`LiveCallOutput` 组件；任务与里程碑抽屉、底坞终端页签接入；阻塞计数的一句话与三处显示；中英文文案。
  - 联调（`feat/p26-integration-cloud`）：两个分支合并，无冲突（改动路径不重叠）；交接文件 `docs/P26_CLOUD_HANDOFF.md`。
- **决策**：
  - **两处实现没有提交，以未应用的补丁形式放在 `docs/p26_cloud_handoff/`**。原因：引擎接线要给 `test_http_provider_engine.py` 一条断言完整调用参数的既有测试加 `live_file`；快照的 `decision_blocking` 要给四处断言快照完整键集合的既有测试加一个键。RFC「必须保证」第 10 条规定这种情况先停下来说明，所以等用户决定。代价是在此之前真实运行不会写出实时文件，决策卡不显示阻塞计数。
  - **不编造真实样例**。`tests/fixtures/live_output/` 的两份夹具只在本机（未跟踪）。依赖它们的两条用例在文件不在时跳过；Claude 与 AGY 的规则另用按 RFC 文字构造的事件覆盖，用例名写明是构造的。
  - **不改默认命令模板、不动 README**，与 RFC 和用户的约定一致。
- **验证**（云端 Linux，Python 3.13，Node 22；没有在 Windows 上跑）：
  - Python 全量，联调分支：225 个模块 3,018 项，107 秒，4 个模块失败。同一台机器上 `main`（`90bc079`）的基线：222 个模块 2,947 项，失败的是同样 4 个模块（`test_desktop_app`、`test_runtime_exclude`、`test_web_fullstack`、`test_win32_no_window`），依赖 Windows 或已构建的前端。没有新增失败，没有 FLAKY。
  - RFC 点名的九个模块（后端分支）：254 项通过，跳过 6 项，其中 2 项是缺真实夹具。
  - 两个补丁都应用后的后端树：225 个模块 3,027 项，失败的仍是同样 4 个模块。
  - 前端（前端分支）：基线 176 个文件 2,691 项；现在 178 个文件 2,773 项全部通过；`tsc --noEmit` 无错误；`npm run build -- --configLoader runner` 成功。
- **未验证 / 没做**：Windows 上的行为；真实 Claude、AGY 输出的整理；浏览器走查（验收第 8 条，云端没有浏览器）；两边的代码审查；文案的顾问复核。
- **与 RFC 不同之处**：见 `docs/P26_CLOUD_HANDOFF.md` 的同名小节（后端 5 条、前端 6 条，都是 RFC 没说到的边界情况）。
- **注意**：本机会话在用量上限重置后如果继续在本机工作树施工，会与云端这份重复。先定用哪一份。
- **提交**：三个 `-cloud` 分支都已推到 GitHub，没有合进 `main`，等用户复核。

<a id="20261211-233500-p26-cloud-wiring"></a>
### [20261211-233500-p26-cloud-wiring] Phase 26：引擎接线与快照 `decision_blocking` 提交，改了五处既有断言

- **目的**：上一条里以补丁形式搁置的两处实现，用户 2026-12-11 23:24 同意后提交到 `feat/p26-integration-cloud`。此前真实运行不会写出实时文件，决策卡不显示阻塞计数。
- **改了什么**：
  - `engine._dispatch_provider`：记 `role_invoked` 之前删除 `<run_dir>/live/<artifact_key>.log`；CLI 提供方的调用传 `live_file`，HTTP 不传；`role_completed` 之后状态为成功时删文件，其他状态保留。
  - `web_server._run_snapshot`：新增顶层 `decision_blocking`，键是每个打开的决策的 `decision_id`；`open_decisions` 各项没有动。没有运行（`run` 为 `null`）的快照不带这个字段。
  - `session_contract.md` 的「Live output」小节补上文件生命周期和 `decision_blocking`。
  - 新测试：`tests/test_live_output.py` 的 `LiveEngineWiringTests` 7 条，`tests/test_blocking.py` 的快照 2 条。
- **改动的既有断言（本期仅此五处）**：
  - `tests/test_http_provider_engine.py` 的 `test_cli_dispatch_preserves_runner_arguments_and_audit_payload` 加 `live_file=…`。原因：它断言传给 `run_provider_cli` 的完整参数，RFC 要求多传这一个。
  - `tests/test_web_server.py` 两处、`tests/test_limits_api.py` 一处、`tests/test_human_interventions_display.py` 一处的快照键集合各加 `"decision_blocking"`。原因：它们断言快照的完整键集合。试过「只在有打开的决策时才带这个字段」，`test_limits_api.py` 里有一条带着打开的决策，仍然不过，所以没有绕开的办法。
- **决策**：RFC「必须保证」第 10 条要求这类改动先问，所以先搁置、问过用户再提交。两个补丁文件已从分支里删掉。
- **验证**（云端 Linux）：联调分支 Python 全量 225 个模块 3,027 项，105 秒；失败的 4 个模块与 `main` 基线相同（`test_desktop_app`、`test_runtime_exclude`、`test_web_fullstack`、`test_win32_no_window`），没有新增，没有 FLAKY。前端没有改动，结果同上一条。
- **未验证**：同上一条（Windows、真实样例、浏览器走查、代码审查、文案复核）。
- **提交**：`feat/p26-integration-cloud`，已推送，未合进 `main`。

<a id="20261211-233200-p26-cloud-merged"></a>
### [20261211-233200-p26-cloud-merged] Phase 26 云端实现合入 main（用户决定；Windows、真实样例、走查未做）

- **目的**：用户 2026-12-11 23:29 看过云端的测试结果后回复「合并」。`feat/p26-integration-cloud` 快进合入 `main`。合入前确认过远端 `main` 仍是立项提交 `90bc079`，没有别的新提交。
- **决策**：云端宿主建议过先不合（没在 Windows 上跑过，Claude 与 AGY 的整理规则没见过真实输出），用户选择合并。因此本条如实记录：**合入时下列各项都没有做**，不能把合入当成它们已经通过。
- **合入时没做的**：
  - Windows 上的全量门禁和前端三条命令。
  - 两份真实样例夹具（只在本机 `D:\Projects\VibeBaton-p26\tests\fixtures\live_output\`）没有进仓库，`RealSampleTests` 两条用例跳过。
  - 浏览器走查（RFC 验收第 8 条）、两边的代码审查、文案的顾问复核。
  - README 没动。
- **验证**：合入的内容与 `20261211-233500-p26-cloud-wiring` 验证过的树相比，只多了本条、索引和交接文件的文字改动。那一次的结果：Python 全量 225 个模块 3,027 项，失败的 4 个模块与 `main` 基线相同；前端 178 个文件 2,773 项通过，类型检查和构建通过。
- **回退**：出问题时回到立项提交 `90bc079`（`git revert` 合入的各提交，或按需检出）。回退标签 `pre-rfc-p26-20261211` 指向立项之前。
- **接下来**：见 `docs/P26_CLOUD_HANDOFF.md` 的「下一步」和文末的提示词。本机宿主会话在用量上限重置后如果恢复，它工作树里的半成品不要再合进来；要先拉取 `main`。
- **提交**：本条所在的提交，快进合入 `main` 并推送。

<a id="20261212-014300-p26-local-closeout"></a>
### [20261212-014300-p26-local-closeout] Phase 26 本机收尾：补齐真实样例、代码与文案复核、Windows 全量与浏览器走查

- **目的**：按交接清单在 Windows 本机干净工作树里完成 Phase 26（运行中模型调用的实时输出与阻塞计数）收尾，在合入 `main` 前停下等待确认。
- **分支与工作树**：从 `origin/main`（`30f123d`）开出 `feat/p26-local-closeout`（工作树 `D:\Projects\VibeBaton-p26-closeout`，挂载 `web/node_modules` 联接）。不动主工作区 `D:\Projects\VibeBaton`，也不合入或删除旧工作树 `D:\Projects\VibeBaton-p26`、`D:\Projects\VibeBaton-p26-web`。
- **步骤 2（真实样例与整理规则）**：
  - 将 `D:\Projects\VibeBaton-p26\tests\fixtures\live_output\` 下的 `claude_stream.jsonl` 与 `agy_stream.jsonl` 原样（SHA-256 一致）复制并提交到同路径（`87be180`）。
  - `test_claude_stream_sample` 直接通过；`test_agy_stream_sample` 失败，因为真实 `agy_stream.jsonl` 末条 `state: "DONE"` 的 `text_delta` 自带结尾换行（`" is banana.\"\n"`），原规则再补一个 `\n` 会多出空行，且 Phase 26 新增的该条用例用 `assertNotIn("\n", "".join(deltas))` 把末尾换行也判成了失败。
  - 修复（`401e629`）：在 `src/vibebaton/live_output.py` 的 `_render_agy` 改为仅在 `delta` 不以 `\n` 结尾时才补换行；在 `docs/guided2/session_contract.md` 同步该说明；在 `tests/test_live_output.py` 补充单元测试用例并让 Phase 26 新增的 `test_agy_stream_sample` 对拼接句子做 `rstrip("\n")` 后校验中间无换行。`test_live_output.py` 42 项通过（仅跳过系统符号链接权限 1 项）。
- **步骤 3 & 4（代码审查、双语文案复核与界面滚动修复）**：
  - 核对 `90bc079..HEAD`：默认命令模板（`baton.example.toml`、`presets/cli_registry.json`、`.baton/baton.toml`）和 `README.md` 均未改动；既有测试仅改过云端经用户同意的 5 处断言，未再改别的既有断言。
  - 审查并修复三处问题（`e2c99c5`、`e80d364`）：
    1. 更新 `web/src/i18n/messages.ts` 中英文 `guided.dock.terminalNote`（去掉不再准确的「（非实时）」/`(not live)` 提示）。
    2. 修复 `web/src/components/guided/LiveCallOutput.tsx` 的 `LiveCallOutputView`：在 `target` 模式下同一节点切换到下一次调用（`call.id` 变化）时重置 `following = true`，并在 `LiveCallOutput.test.ts` 补齐测试（含先弃用旧偏移答复、重读新调用偏移 0 的两轮应答断言）。
    3. 补上 `web/src/components/guided/BottomDock.css` 中 `.bottom-dock__terminal` 的 `grid-template-rows: minmax(0, 1fr)`，并在初次浏览器走查发现 `862px` 宽度下堆叠布局因 `<pre>` 的 `min-height: 3rem` 超出 89.4px 行高导致外层 `[data-field="artifact"]` 出现双滚动条后，将 `.live-call-output[data-mode='call']` 设为 `min-height: 0`、其 `__text` 设为 `min-height: 0`（`e80d364`）。
- **步骤 3B（Windows 全量验证与基线对比）**：
  - 前端（`e80d364` 后）：`npm.cmd test` **178 个文件 2,773 项全部通过**（`90bc079` 基线：176 文件 2,691 项）；`npm.cmd run typecheck` 零错误；`npm.cmd run build -- --configLoader runner` 成功（3.01s）。
  - Python 全量（`e2c99c5` 干净工作树，已带 `web/dist`）：`python scripts/run_tests_parallel.py --keep-going` 跑 **225 个模块 3,027 项，0 失败，13 跳过，2 项并行负载超时重跑通过（`test_conflict_resolver_engine.py`、`test_lineage_e2e.py`）**，耗时 1,077.1s（`90bc079` 云端基线 222 模块 2,947 项；`ee53547` 本机 Phase 25 基线 222 模块 2,939 项，`test_conflict_resolver_engine` 同样负载重跑通过）。云端跳过的 4 个模块（`test_desktop_app`、`test_runtime_exclude`、`test_web_fullstack`、`test_win32_no_window`）在 Windows 上全部通过；`test_live_output`（42）、`test_live_output_api`（22）、`test_blocking`（16）全部通过。
  - `e80d364` 重建 `web/dist` 后定向复跑 `test_web_fullstack`、`test_live_output`、`test_live_output_api`、`test_blocking`：4 个模块 85 项在 17.2s 内全部通过（跳过 2 项符号链接权限检查）。
- **步骤 5（浏览器走查与最小真实任务）**：
  - **验收第 8 条走查（独立端口 `7876`，临时双运行夹具）**：由浏览器工具核验通过（`BROWSER_HOST_FACTS` 确认访问 `http://127.0.0.1:7876`，0 阻塞，0 控制台/网络报错）。确认任务抽屉 `M1-T1` 实时追加并自动贴底、上滚锁定并显示「回到最新」/「Back to latest」且点击恢复贴底、「原始输出」/「Raw output」切换正常；底坞「模型调用」页签在 `1440×900` 并排与 `860×720` 堆叠下均为单滚动条（仅 `<pre>` 滚动）；调用完成并删去 `.log` 后两处仍保留已显示文字并显示「这次调用已结束。」/「This call has ended.」，再次点击底坞该调用切换为读取已保存产物（`Output` / `Prompt`）；收件箱与决策卡均正确显示阻塞计数（`卡住本里程碑 2 个任务，后面还有 1 个里程碑、2 个任务在等`），中英文与深浅主题正常。
  - **最小真实任务实测（独立端口 `7877`，临时仓库 `$env:TEMP\p26-real-smoke`）**：单次发车使用真实 `codex_sub`（`gpt-6.2-sol@max` 规划 279.5s → `gpt-6.2-sol@high+fast` 执行 `T1` 39.2s → `gpt-6.2-astra@xhigh` 任务评审 14.2s → `claude_sub/claude-opus-5-5@medium` 里程碑评审 11.3s），一路跑通至 `READY_FOR_FINAL_GATE`（`T1` `PASSED`），且成功后 `<run_dir>/live/` 自动清空。注：浏览器子代理在 279.5s 规划阶段被用户手动取消（未收到 `7877` 的 `BROWSER_HOST_FACTS`；取消前子代理记录看到底坞「模型调用」里真实 Codex 事件持续新增并滚动）。结束后已停掉 7877 服务并删除临时目录。
- **待决清单**：无阻断合入的待决项。默认命令模板与 `README.md` 按要求均未动，待用户确认本期有效后再另行更新。
- **提交**：用户确认后将 `feat/p26-local-closeout` 快进合入 `main` 并推送。

<a id="20261212-small-fixes-stream-json-and-anthropic-effort"></a>
### [20261212-small-fixes-stream-json-and-anthropic-effort] 两项小修：Anthropic 原生 Messages 接口思考强度 + Claude/AGY 默认流式输出

- **目的**：按用户要求完成 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 1.1 第 5、7 项两处小修，独立在分支 `fix/stream-json-and-anthropic-effort` 上验证后等待用户确认再合入 `main`。
- **分支与工作树**：从 `origin/main`（`08ed7a3`）开出 `fix/stream-json-and-anthropic-effort`（工作树 `D:\Projects\VibeBaton-small-fixes`，挂载 `web/node_modules` 联接）。不动主工作区 `D:\Projects\VibeBaton`。
- **小修 1（Anthropic HTTP 思考强度生效，1.1 第 5 项）**：
  - 采用第一种修法：在 [src/vibebaton/anthropic_messages.py](src/vibebaton/anthropic_messages.py) 实现 `api.anthropic.com` 原生 Messages 接口转换与请求/响应解析，并接入 [src/vibebaton/http_provider.py](src/vibebaton/http_provider.py)、[src/vibebaton/assistant_transport.py](src/vibebaton/assistant_transport.py)、[src/vibebaton/assistant_probe.py](src/vibebaton/assistant_probe.py) 与 [src/vibebaton/web_assistant.py](src/vibebaton/web_assistant.py)。
  - 仅当 `base_url` 主机为 `api.anthropic.com` 时切换至 `POST /v1/messages`，通过 `output_config: {"effort": effort}` 发送思考强度；按模型家族设置必填 `max_tokens`（Claude 3 旧系列 `4096`、3.5/3.7 为 `8192`、Claude 4/5 及后续 `32000`）；系统消息提至顶层 `system`，连续 `tool` 消息合并为单条 `user` 的 `tool_result` 块；支持标准 `x-api-key`（含工作区头 `anthropic-workspace-id`）与 OAuth `sk-ant-oat*`（`Authorization: Bearer` + `anthropic-beta: oauth-2025-04-20`，不带工作区头）；计费用量将 `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` 归入 `prompt_tokens`、`cache_read_input_tokens` 记为 `cached_tokens`；支持非流式与 SSE 流式（忽略 `thinking`/`thinking_delta`，拼接 `text`/`text_delta` 与 `tool_use`/`input_json_delta`）；`assistant_probe._effort_retry` 同步识别 `output_config` 报错回退。其余非 `api.anthropic.com` 提供方保持 OpenAI 兼容层 `/chat/completions` 不变。
- **小修 2（流式输出前置三件事与 Claude/AGY 默认模板切换，1.1 第 7 项）**：
  - **(a) 过滤正常流式事件的限流误判**（`cli_runner._rate_limit_haystack`）：非零退出时保留全部 `stderr` 与非 JSON 行，过滤正常的 JSONL 流式事件（包含 `"status": "allowed"` / `"allowed_warning"` / `"ok"` 的 `rate_limit_event`、`system`、`user` 工具回显等），仅抽取真实报错事件与未识别的非正常负载后再匹配 `rate_limit_regex`；同时在 `_parse_claude_output` 中补充 `is_error: true` 错误提取。
  - **(b) 内存保留末尾 16 MiB 输出**（`cli_runner._TailBuffer`）：把 `stdout`/`stderr` 缓冲改为保留最新 `MAX_CAPTURE_BYTES`（16 MiB）字节的尾部有界队列，在头部截断时剔除开头残余 UTF-8 续字节（`0x80..0xBF`）确保不超字节上限且不丢流末尾的 `result` 与 `usage` 事件；`live_file` 仍顺序写入至 `MAX_LIVE_OUTPUT_BYTES`。
  - **(c) 结构化失败摘要**（`CLIResult.failure_excerpt`）：当 `stderr` 为空时，优先从 `stdout` 尾部最多 256 KiB 的结构化 JSON/JSONL 事件逆序提取报错信息（其次取 `parsed_text` 或经 `live_output.render_line` 整理的可读尾部），避免把长 `system/init` JSON 截作失败原因；已接入 `engine.py`（8 处）、`diagnosis.py`、`assistant_cli.py`、`brainstorm.py` 与 `panel.py`。
  - **(d) 切换默认模板并同步测试与文档**：将 `baton.example.toml` 与 `presets/cli_registry.json` 的 `claude` / `claude_sub` 模板改为 `--output-format stream-json --verbose`、`agy` / `agy_sub` 改为 `--output-format stream-json`（`.baton/baton.toml` 未改）；更新 `tests/test_cli_usage_billing.py`、`docs/guided2/session_contract.md` 与 `docs/UPCOMING_PHASES_PLAN.md`。
- **验证**：
  - 单元测试补充：`tests/test_http_provider.py`（+3）、`tests/test_assistant_transport_http.py`（+3）、`tests/test_assistant_probe.py`（+1），以及新建 `tests/test_cli_runner_stream_json.py`（6 项覆盖 a/b/c 三件事）。
  - 定向 Python（14 个相关模块）：318 项全部通过（跳过 5 项符号链接权限用例，0 失败，111.9s）。
  - 前端（`D:\Projects\VibeBaton-small-fixes\web`）：`npm.cmd run typecheck` 零错误、`npm.cmd run build -- --configLoader runner` 成功（5.06s）、`npm.cmd test` 178 个文件 2,773 项全部通过。
  - Python 全量（`python scripts/run_tests_parallel.py --keep-going`）：**226 个模块 3,040 项，0 失败，13 跳过，2 项并行负载超时重跑单测通过（`test_conflict_resolver_engine.py` 23.3s、`test_engine_lineage.py` 37.4s）**，耗时 1,031.9s（较 `08ed7a3` 基线 225 模块 3,027 项新增 1 个模块 +13 项用例）。
- **提交**：用户确认后将 `fix/stream-json-and-anthropic-effort` 快进合入 `main` 并推送。

<a id="20261212-live-model-catalog-refresh"></a>
### [20261212-live-model-catalog-refresh] 修复新发布模型（如 GPT-6.3 Astra）在 Studio 不及时刷新问题

- **分支与工作树**：从 `origin/main`（`8f364c5`）在干净工作树 `D:\Projects\VibeBaton-small-fixes` 开出 `fix/live-model-catalog-refresh`，未改动主工作区 `D:\Projects\VibeBaton`。
- **根因定位（4 层）**：
  1. 本机 `~/.codex/models_cache.json` 已包含 `gpt-6.3-astra`（`visibility="list"`、`low..ultra`、`fast` 加速档），但 `~/.vibebaton/model_catalog_cache.json` 上次拉取不足 24h 且上游 LiteLLM feed 尚未收录；`start_daily_sync` 在缓存未满 24h 时直接跳过 `probe_cli_models()`，`get_model_catalog()` 也未读取实时本地 Codex 缓存。
  2. 原先缺少直连官方 `/models` 接口（OpenAI / Anthropic / Gemini / DeepSeek）的模型探测，仅靠每日拉取 LiteLLM feed。
  3. [src/vibebaton/scene_mode.py](src/vibebaton/scene_mode.py) 中 `_usable_targets` 只认 `status == "latest"`，把自动发现的 `"synced"` 新代际模型（如 `gpt-6.3-astra`）全部过滤掉。
  4. 前端「重新扫描」仅刷新 CLI 就绪状态未重读模型目录；设置页项目默认/模型组与工具页缺少「检查最新模型」手动触发与项目缓存失效；工作台（含 L0 选择器）与场景模式也未在配置版本变化或切回页签时自动刷新。
- **修复内容**：
  - [src/vibebaton/model_catalog.py](src/vibebaton/model_catalog.py)：
    - 新增本地 `~/.codex/models_cache.json` 实时叠加（通过 `_effective_codex_cache_path` + `_catalog_snapshot` 的文件指纹缓存，隔离测试自定义路径与 `VIBEBATON_DISABLE_MODEL_SYNC=1`），发现新模型即刻反映在 `GET /api/models/catalog` 与排序首位（`GPT-6.3 Astra`、`openai` rank 1）。
    - 新增 `parse_vendor_models_payload`、`probe_vendor_api_models` 与 `refresh_local_catalog`，支持用已配凭据/环境变量查询 OpenAI / Anthropic / Gemini / DeepSeek 第一方 `/models`（单家失败不影响其余厂商），并在 `_classify_remote_model` 中过滤 `transcribe`/`instruct`。
    - 将 `"vendor_models"` 写入缓存结构（复用 `_read_catalog_entries`，不列入 `_CACHE_REQUIRED_KEYS` 以兼容既有缓存），允许 `<24h` 缓存下的 `sync_model_catalog` 跳过远程 LiteLLM feed 的同时照常刷新本地 CLI 与官方 `/models` 探针，并按前后模型 ID 差集统计 `added_count`；`start_daily_sync` 仅在真实 `probe_cli_models` 且无自定义 `fetcher` 时挂载默认真实探针。
  - [src/vibebaton/scene_mode.py](src/vibebaton/scene_mode.py)：从 `BUNDLED_MODELS` 提取各家族 `_FAMILY_LATEST_FLOOR`，`_is_usable_entry` 允许不低于该代际版本号的 `"synced"` 模型进入场景表可选项，同时继续排除旧代际 `"synced"` 模型。
  - [src/vibebaton/web_server.py](src/vibebaton/web_server.py)：抽出 `_catalog_probe_kwargs`，为 `POST /api/models/catalog/sync` 和后台 `start_daily_sync` 接入 `vendor_probe`；当 `POST /api/cli-registry/scan` 带 `force: true` 时调用 `refresh_local_catalog` 同步刷新本地 CLI 模型目录。
  - 前端：[web/src/components/settings/projectCache.ts](web/src/components/settings/projectCache.ts)（新增 `invalidateProjectModelCatalog`）、[web/src/components/settings/ProviderTools.tsx](web/src/components/settings/ProviderTools.tsx) & [web/src/components/guided/GuidedSetupStep.tsx](web/src/components/guided/GuidedSetupStep.tsx)（接入「检查最新模型」按钮与状态反馈，强扫后失效并重拉目录）、[web/src/components/settings/ProjectDefaults.tsx](web/src/components/settings/ProjectDefaults.tsx) & [web/src/components/settings/SettingsCentre.tsx](web/src/components/settings/SettingsCentre.tsx)（响应版本失效缓存并在 `#settings-roles` 提供刷新入口）、[web/src/components/guided/GuidedBrainstormStep.tsx](web/src/components/guided/GuidedBrainstormStep.tsx) & [web/src/components/guided/GuidedWorkbench.tsx](web/src/components/guided/GuidedWorkbench.tsx) & [web/src/App.tsx](web/src/App.tsx)（在版本变化及 60s 节流的切回窗口/可见性事件时自动刷新模型目录、L0 模型列表与场景模式，兼容无 `addEventListener` 的单测假 `window`）。
- **验证**：
  - 回归用例：新增 [tests/test_model_catalog.py](tests/test_model_catalog.py) `LiveModelDiscoveryTests`（3 项）、[tests/test_scene_mode.py](tests/test_scene_mode.py)（+1）、[tests/test_web_server.py](tests/test_web_server.py)（+1）、[web/src/components/settings/ProviderTools.test.ts](web/src/components/settings/ProviderTools.test.ts)（+1）、[web/src/components/guided/GuidedSetupStep.test.ts](web/src/components/guided/GuidedSetupStep.test.ts)（+1）。
  - 实机冒烟：`model_catalog.get_model_catalog()` 实机返回 `('gpt-6.3-astra', 'GPT-6.3 Astra', ['codex_sub'], ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'], ['fast'])` 为 OpenAI 第 1 位。
  - 前端：`npm.cmd run typecheck` 零错误、`npm.cmd test` **178 个文件 2,775 项全通过**、`npm.cmd run build -- --configLoader runner` 构建成功（4.96s）。
  - Python 全量（`python scripts/run_tests_parallel.py --keep-going`）：**226 个模块 3,045 项，0 失败，13 跳过，1 项并行超时重跑单测通过（`test_conflict_resolver_engine.py` 27.6s）**，耗时 803.1s。
- **提交**：用户确认后将 `fix/live-model-catalog-refresh`（`df4d89c`）快进合入 `main` 并推送。

<a id="20261212-p27-rfc-promoted"></a>
### [20261212-p27-rfc-promoted] Phase 27 立项、Phase 28 配额调研与旧工作树清理

- **清理旧工作树**：先解除各自 `web\node_modules` Windows 联接、确认主仓库 `D:\Projects\VibeBaton\web\node_modules\vitest` 完好后，安全移除 `D:\Projects\VibeBaton-p26`、`D:\Projects\VibeBaton-p26-web` 与 `D:\Projects\VibeBaton-p26-closeout` 并执行 `git worktree prune`。
- **Phase 28 前置配额调研**（[docs/QUOTA_RESET_SURVEY.md](docs/QUOTA_RESET_SURVEY.md)）：核实 `.baton/state.sqlite` 全部 5 次 `quota_rate_limited` 记录、`provider_quotas`、`.baton/runs/*`、`~/.codex/sessions` 与各家格式，查明 `codex_sub` `last_reason` 实为历史截断与归零不清空字段、`dsh_opencode` `#2856` 确为 stdout 误命中，定下分提供方精准休眠与硬性欠费拆分方案。
- **立项与同步文档**：
  - 将 Phase 26 `.baton/00_RFC.md` 归档为 [docs/RFC_STUDIO_WORKBENCH_P26.md](docs/RFC_STUDIO_WORKBENCH_P26.md) 并登记 [docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
  - 按 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 第 5 节立项 Phase 27「任务工作树通用预置与外部真实项目试点」（[.baton/00_RFC.md](.baton/00_RFC.md)，`rfc_checker.check_rfc_readiness` 100/100），用户确认：预置 `copy_files` 副本被改写视为越界还原并记事件、合入后外部试点目标选定为 **`AI_BOT`**。
  - 在 `56f46f7` 打标签 `pre-rfc-p27-20261212`，并同步更新 [AGENTS.md](AGENTS.md)、[README.md](README.md) 与 [README.zh-CN.md](README.zh-CN.md)。

<a id="20261212-p27-worktree-presets"></a>
### [20261212-p27-worktree-presets] Phase 27：任务工作树通用预置配置、源码导入隔离与 Studio 探测设置

- **分支与工作树**：从 `origin/main`（`a7df19c`）在干净工作树 `D:\Projects\VibeBaton-small-fixes` 开出 `feat/p27-worktree-presets`，未改动主工作区 `D:\Projects\VibeBaton`。
- **M1 后端核心（配置、Git 工作树与门禁）**：
  - [src/vibebaton/config.py](src/vibebaton/config.py) & [baton.example.toml](baton.example.toml)：新增 `WorktreeSettings(shared_dirs, copy_files, explicit)`、`BatonConfig.worktree`、`normalize_worktree_relpath` 与 `validate_worktree_paths`，严格校验空路径/绝对路径/`..`/`.git`/`.baton` 与嵌套重叠条目；未配置时保持 `explicit=False` 兼容行为。
  - [src/vibebaton/git_ops.py](src/vibebaton/git_ops.py)：实现 `effective_worktree_presets`、`apply_worktree_presets`、`detach_worktree_presets`、`mounted_worktree_shared_dirs`、`restore_modified_preset_files`、`detect_worktree_preset_candidates` 与安全边界；将真实挂载的 `shared_dirs` 及 `copy_files` 的路径与原始字节 SHA-256 记录到工作树独立 Git 元数据（`rev-parse --git-path vibebaton_presets.json` 与 `vibebaton_preset_blobs/`），保留 `_attach_shared_node_modules` / `_detach_shared_node_modules` 作为薄委托兼容既有调用与测试。统一接入 `create_worktree`、`create_takeover_worktree`、`remove_worktree`、`merge_branch_with_resolver`、`list_changed_files`、`list_uncommitted_files`、`check_path_whitelist`、`revert_disallowed_files`、`commit_worktree_changes` 与 `_scan_worktree_link_escapes`，并对不存在/mock 的工作树路径增加 `is_dir()` 防护避免 Windows `[WinError 267]`。
  - [src/vibebaton/gates.py](src/vibebaton/gates.py)：`_run_gate_command` 将工作树 `src/` 与根目录顺序前置进 `PYTHONPATH`；新增 `detect_editable_venv_warnings` 检查 `.venv`/`venv` 与已配目录内指向主仓库的可编辑安装（`.pth` / `direct_url.json`）。
  - [src/vibebaton/engine.py](src/vibebaton/engine.py) & [src/vibebaton/handoff.py](src/vibebaton/handoff.py)：向 worktree 生命周期传参 `worktree_settings`（`handoff.py` 在 `explicit=False` 时保留既有调用签名）；`_build_task_prompt` 在存在共享依赖目录时附带 `## Shared Worktree Dependencies` 禁止安装依赖命令；任务/修复改动预置 `copy_files` 时自动还原字节并记录 `preset_file_modified_reverted` 事件。
- **M2 接口与 Studio 界面**：
  - [src/vibebaton/web_server.py](src/vibebaton/web_server.py) & [docs/guided2/session_contract.md](docs/guided2/session_contract.md)：新增 `GET /api/workspace/worktree-presets` 与 `PUT /api/workspace/worktree-presets`（校验路径、核对 `expected_workspace`、通过 `_set_toml_table_literals` 与 `tomllib` 校验写入 `.baton/baton.toml` 并热重载），并将 `config.worktree` 接入 `_approve_lineage` -> `_gate_integrated_commit`（保留 `_detach_shared_node_modules` 兼容调用以不破坏既有测试 patch）；同步在会话契约记录新路由与 `preset_file_modified_reverted`。
  - 前端（[web/src/api/client.ts](web/src/api/client.ts)、[web/src/components/settings/projectCache.ts](web/src/components/settings/projectCache.ts)、[web/src/components/settings/WorktreePresetsSettings.tsx](web/src/components/settings/WorktreePresetsSettings.tsx)、[web/src/components/settings/SettingsCentre.tsx](web/src/components/settings/SettingsCentre.tsx)、[web/src/components/guided/GuidedSetupStep.tsx](web/src/components/guided/GuidedSetupStep.tsx)、[web/src/i18n/messages.ts](web/src/i18n/messages.ts)）：新增探测与保存 API（含 demo 模式兜底）、项目设置页「任务工作树预置」面板与就绪检查区一键「应用推荐预置」、`.venv` 可编辑安装告警及 `copy_files` 安全提醒；[web/src/components/settings/projectCache.test.ts](web/src/components/settings/projectCache.test.ts) 的 `setup()` 夹具比照 `getDiagnosisConfig` 补齐 `getWorktreePresets` 桩函数（零断言修改）。
- **验证**：
  - 新增测试：[tests/test_worktree_presets.py](tests/test_worktree_presets.py)（8 项覆盖配置校验、多级挂载解绑、副本净度与篡改还原、`.venv` `.pth` 源码隔离、引擎事件、HTTP 接口校验与注释保留）与 [web/src/components/settings/WorktreePresetsSettings.test.ts](web/src/components/settings/WorktreePresetsSettings.test.ts)（5 项覆盖列表解析、EN/ZH 渲染、安全与可编辑提示、一键应用与向导卡片保存）。
  - 前端门禁（`D:\Projects\VibeBaton-small-fixes\web`）：`npm.cmd run typecheck` 零错误、`npm.cmd test` **179 个文件 2,780 项全通过**（较 `a7df19c` 新增 1 个文件 +5 项用例）、`npm.cmd run build -- --configLoader runner` 构建成功（3.04s）。
  - Python 全量（`python scripts/run_tests_parallel.py --keep-going`）：**227 个模块 3,053 项，0 失败，13 跳过，2 项并行负载超时重跑单测通过（`test_lineage_e2e.py` 125.9s、`test_conflict_resolver_engine.py` 27.5s）**，耗时 1,010.5s（较 `a7df19c` 226 模块 3,045 项新增 1 个模块 +8 项用例）。
- **待决 / 下一步**：等待用户确认将 `feat/p27-worktree-presets` 合入 `main` 后，以 `AI_BOT` 开展合入后外部真实项目试点验收。

<a id="20261212-p27-pilot-ai-bot"></a>
### [20261212-p27-pilot-ai-bot] Phase 27 外部真实项目试点（`AI_BOT-Pilot`）与 Windows 门禁前导正斜杠修复

- **分支与工作树**：在干净工作树 `D:\Projects\VibeBaton-small-fixes` 从 `origin/main`（`d50621e`）开出 `fix/p27-pilot-win-gate-and-report`，主工作区未受影响。
- **试点实跑过程与发现**：
  - 准备隔离试点仓库 `D:\Projects\AI_BOT-Pilot`（脱敏 `AiGet.py`，拷贝 303.2 MB `.venv`，保留无 `user.name`/`user.email` 起点 `0abdda3`，造未入库 `.env.test` 与 `Config/Config.yaml`；原 `D:\Projects\AI_BOT` 零改动）。
  - 通过独立 Studio（`:7877`）界面完成目录切换、就绪区一键「应用推荐预置」（`.venv`、`.env.test`）、设置页追加 `Config/Config.yaml`、3 轮头脑风暴发车。
  - **Run 1 暴露真缺陷**：`T1` 在挂载 `.venv` 工作树中正常通过 12/12 单测且未提交 `.env.test`/`Config/Config.yaml`，但里程碑门禁 `.venv/Scripts/python.exe -m unittest discover -s tests -v` 在 Windows `cmd.exe` 下因前导正斜杠被识别为开关分隔符立即报错退出（`0.02s`）。
  - **当场修复**（[src/vibebaton/gates.py](src/vibebaton/gates.py) & [tests/test_gates.py](tests/test_gates.py)）：新增 `_normalize_windows_cmd_executables`，仅对 Windows 非 Git Bash 路径下命令开头及 `&`/`&&`/`|`/`||` 后紧跟的相对正斜杠可执行路径（含双引号形式）将 `/` 转为 `\`，保持 `GateCommandResult.command` 原字符串不变；补齐单元测试与真实 `.cmd` 门禁集成测试。
  - **Run 2 一次通过闭环**：`run-20261212-112625-a1a57a4eda344d8ea3072686f7d4884d` 在 `271.3s`（`4m 31s`）进入签收（里程碑门禁 `1.0s` 一次通过、L1 `claude-opus-5-5@medium` `PASS`），执行期 `0` 人工介入，费用 `$0.3151`，签收 Diff 仅含 `AiGet.py` 与 `tests/test_aiget.py`，批准合入 `AI_BOT-Pilot` `main`（`4004d1d`），本地重跑 `6/6` 单测通过且 `.venv` 依赖完好。
- **试点报告与验证**：
  - 写入 [docs/PILOT_AI_BOT.md](docs/PILOT_AI_BOT.md)（含 Run 1/Run 2 对照与 F01–F04 摩擦记录）。
  - 验证：`python -m unittest tests.test_gates tests.test_release_collateral tests.test_stdlib_only` 通过（此前 `test_gates + test_gate_feedback + test_gate_environment_error + test_worktree_presets + test_stdlib_only` 52 项全通过）。

<a id="20261212-p28-rfc-promoted"></a>
### [20261212-p28-rfc-promoted] Phase 28 立项（配额可见性与撞限额停到重置时间）

- **基线标签与归档**：在 `ea08eca` 打标签 `pre-rfc-p28-20261212` 并推送至远端；将 Phase 27 `.baton/00_RFC.md` 归档为 [docs/RFC_STUDIO_WORKBENCH_P27.md](docs/RFC_STUDIO_WORKBENCH_P27.md)（标记已合入与 `AI_BOT-Pilot` 走查结论），同步登记 [docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- **立项 RFC**：依据 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 第 6 节与前置调研 [docs/QUOTA_RESET_SURVEY.md](docs/QUOTA_RESET_SURVEY.md) 写出 Phase 28 规范 [.baton/00_RFC.md](.baton/00_RFC.md)，`rfc_checker.check_rfc_readiness` 检查得 `100/100`、`safe_for_overnight=True`、`warnings=[]`。
- **同步文档**：更新 [AGENTS.md](AGENTS.md)、[README.md](README.md) 与 [README.zh-CN.md](README.zh-CN.md)。
- **验证**：`python -m unittest tests.test_release_collateral tests.test_stdlib_only`。

<a id="20261212-p28-quota-reset"></a>
### [20261212-p28-quota-reset] Phase 28（M1+M2）：多厂商配额解析、撞限额停到重置时间与 Studio 配额展示

- **分支与工作树**：在干净工作树 `D:\Projects\VibeBaton-small-fixes` 从 `origin/main`（`b143ff0`）开出 `feat/p28-quota-reset`，未改动主工作区 `D:\Projects\VibeBaton`（保留该工作区既有未提交会话文件）。
- **M1 后端解析与存储（提交 `7e77ce0`）**：
  - [src/vibebaton/quota_parser.py](src/vibebaton/quota_parser.py)：新增纯标准库多厂商配额解析器（`QuotaKind`、`QuotaInfo`、`parse_quota_signal`、`parse_go_duration_seconds`、`parse_iso_or_epoch_timestamp`、`parse_relative_duration_seconds`、`parse_google_retry_delay_seconds`、`has_billing_exhaustion_signal`）；解析 Claude 相对时长与带时区日期时间、Codex/OpenAI Epoch/ISO 与 Go `Retry-After`、Anthropic/OpenAI 限流响应头、Google `RetryInfo.retryDelay`，严格拒绝无时区墙钟时间并区分 `window_cooldown` 与 `billing_exhausted`。
  - [src/vibebaton/cli_runner.py](src/vibebaton/cli_runner.py) & [src/vibebaton/http_provider.py](src/vibebaton/http_provider.py)：修复 DSH 流式类型误判（补齐 `_KNOWN_STREAM_BENIGN_TYPES` 并在 `_event_error_excerpt` 仅放行真实报错事件）、扩展 `CLIResult`（`quota_kind`/`reset_at`/`quota_summary`/`reliable_reset`）、HTTP `402` 与 `insufficient_quota` 识别（保留 `_post_chat_completions` 返回签名并新增 `_post_chat_completions_with_headers` 透传限流头）。
  - [src/vibebaton/db.py](src/vibebaton/db.py) & [src/vibebaton/web_server.py](src/vibebaton/web_server.py)：`provider_quotas` 增量迁移三列（`reset_at`/`quota_kind`/`rate_limit_summary`），SSE 快照签名纳入 `reset_at` 与 `quota_kind`。
- **M2 调度策略与 Studio 可见性**：
  - [src/vibebaton/config.py](src/vibebaton/config.py) & [baton.example.toml](baton.example.toml)：新增 `PolicySettings.max_quota_sleep_sec: int = 21600`（`>= 0` 且拒绝布尔值）。
  - [src/vibebaton/engine.py](src/vibebaton/engine.py)、[src/vibebaton/db.py](src/vibebaton/db.py)、[src/vibebaton/web_server.py](src/vibebaton/web_server.py)、[docs/guided2/session_contract.md](docs/guided2/session_contract.md)：可靠窗口限流时备用优先零等待切走；无可用备用且在 `max_quota_sleep_sec` 上限内进入精准休眠并在事件线记录 `quota_waiting_until_reset`（零 `human_interventions` 计数）；`billing_exhausted` 或超限等待快速转入 `WAITING_HUMAN`；允许对处于 `TaskStatus.COOLDOWN` 的节点单点改派模型并立即唤醒执行；保持 `quota_rate_limited` 既有负载键向后兼容。
  - 前端（[web/src/types/graph.ts](web/src/types/graph.ts)、[web/src/api/client.ts](web/src/api/client.ts)、[web/src/i18n/messages.ts](web/src/i18n/messages.ts)、[web/src/i18n/liveEvents.ts](web/src/i18n/liveEvents.ts)、[web/src/components/guided/QuotaStatus.tsx](web/src/components/guided/QuotaStatus.tsx)、[web/src/components/guided/ReadinessCapsule.tsx](web/src/components/guided/ReadinessCapsule.tsx) / [.css](web/src/components/guided/ReadinessCapsule.css)、[web/src/components/guided/ContextDrawer.tsx](web/src/components/guided/ContextDrawer.tsx) / [.css](web/src/components/guided/ContextDrawer.css)、[web/src/components/guided/GuidedWorkbench.tsx](web/src/components/guided/GuidedWorkbench.tsx)）：在顶栏就绪胶囊展示中性配额状态条与局部重置时间，在运行总览与 `COOLDOWN` 任务抽屉展示实时倒计时及可编辑改派控件，本地化 `quota_waiting_until_reset` / `billing_exhausted` / `reset_at` 事件。
- **验证**：
  - 新增测试：[tests/test_quota_parser.py](tests/test_quota_parser.py)（15 项覆盖解析器、DSH 流式、`provider_quotas` 迁移与引擎休眠/唤醒/升级）与 [web/src/components/guided/QuotaStatus.test.ts](web/src/components/guided/QuotaStatus.test.ts)（5 项）。
  - 隔离浏览器走查（`127.0.0.1:7878`）：造 `claude_sub` 窗口重置（`13:51`）与 `openai_http` 额度耗尽状态并挂载 `COOLDOWN` 任务 `T1`，先查出两处实跑缺陷并当场修复（SQLite `updated_at` 读取及前端 `COOLDOWN` 节点可编辑放行），复查 EN/ZH 双语顶栏胶囊、Build 抽屉实时倒计时与 `T1` 模型选择器均正常、`0` 控制台与接口错误。
  - 前端门禁：`npm.cmd run typecheck` 零错误、`npm.cmd test` **180 个文件 2,785 项全通过**、`npm.cmd run build -- --configLoader runner` 构建成功（2.98s）。
  - Python 全量（`python scripts/run_tests_parallel.py --keep-going`）：**228 个模块 3,070 项，0 失败，13 跳过，5 项并行负载波动重跑独跑通过（`test_assistant_actions.py`、`test_conflict_resolver_engine.py`、`test_engine_notifications.py`、`test_final_gate_background.py`、`test_lineage_e2e.py`）**，耗时 1,368.0s；日志写入后再验证 `tests.test_release_collateral tests.test_stdlib_only`。

<a id="20261212-p29-rfc-promoted"></a>
### [20261212-p29-rfc-promoted] Phase 29 立项（外网访问认证与手机端最小闭环）

- **基线标签与归档**：在 `0bc8fdf` 打标签 `pre-rfc-p29-20261212` 并推送至远端；将 Phase 28 `.baton/00_RFC.md` 归档为 [docs/RFC_STUDIO_WORKBENCH_P28.md](docs/RFC_STUDIO_WORKBENCH_P28.md) 并登记 [docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- **立项 RFC**：依据 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 第 1.3 节第 4 条与第 7 节写出 Phase 29 规范 [.baton/00_RFC.md](.baton/00_RFC.md)（保留 `VIBEBATON_ALLOW_REMOTE=1` 作为未开认证时的显式逃生口、默认仅放行 HTTPS 隧道与 Tailscale 网段并需桌面显式勾选风险后方开放局域网明文 HTTP、`allow_remote_finalize` 默认关闭），`rfc_checker.check_rfc_readiness` 检查得 `100/100`。
- **同步文档**：更新 [AGENTS.md](AGENTS.md) 与 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md)。

<a id="20261212-agy-readonly-no-strict"></a>
### [20261212-agy-readonly-no-strict] agy 只读启动去掉 `toolPermission: strict`，修复无人值守读文件被拒

- **问题**：用 agy 做只读评审或诊断时，读仓库文件的第一批并行读取里总有一次被判为 “user denied permission”，模型随即收手，回答为空（`denied_actions` 含 `read_file`）。
- **根因**（agy 1.5.30 实测，逐项去参数对照）：只有 `--settings` 里的 `"toolPermission":"strict"` 会触发。strict 要求每次工具调用都由人确认，无人值守模式无法弹确认，于是自动拒绝；单留 strict 也复现，去掉 strict（保留 deny 规则与 `--sandbox`）即恢复。在 `permissions.allow` 里加 `read_file(*)` 无效，所以没走“加白名单”这条路。
- **改动**：[src/vibebaton/rfc_format.py](src/vibebaton/rfc_format.py) 的 `_READ_ONLY_CLI_ARGS["agy"]` 删除 `toolPermission`，只读完全依靠 `permissions.deny`（`write_file(*)`、`command(*)`、`mcp(*)`）加 `--sandbox`；[tests/test_rfc_format_api.py](tests/test_rfc_format_api.py) 改为断言三条 deny 规则齐全且不含 `toolPermission`（改前先确认该断言失败）。
- **验证**：
  - 已验证（真实 agy，参数直接取自本工作树的 `_READ_ONLY_CLI_ARGS`，在 scratchpad 测试目录）：并行读 5 个文件全部成功；诱导新建文件、改 README、运行 `whoami`、调用 `vibebaton/baton_status` MCP 工具，四项都被 deny 规则拦下，文件未变。
  - 单元测试：引用只读启动器的 11 个测试模块共 118 项通过。未跑全量回归（改动只有一行参数）。
- **另记**：agy 提示 `--mode plan` 与 `--disable-slash-commands` 同用时 plan 不生效，只读实际只靠 deny 规则，参数暂保持不变。同日查明 Codex 命令行拿不到 GPT-6.3 Astra 的原因是 PATH 上的 `codex.exe` 为 0.150.1，服务端按客户端版本过滤模型；同一账号用 0.177.1 正常。这是本机安装问题，未改。

<a id="20261212-195708-windows-gates"></a>
### [20261212-195708-windows-gates] Windows 里程碑门禁兼容性与中文诊断

- 2026-12-12 19:57 PST，用户授权修复报告 `20261212-win-gates-audit` 中的 P0、P1、P2 并执行全量回归。从 `main` 的 `0bc8fdf` 建立独立分支 `codex/windows-gates-1212`，工作树位于 `C:\Users\A\.codex\worktrees\wgate\VibeBaton`。不合入主分支，不推送，不重启服务。
- 修复前用报告脚本复现 Python 3.11.9 在 [gates.py](src/vibebaton/gates.py) 第 131 行的语法错误。3.13.2 下 15 组中 7 组与对照不符，UTF-8 模式下 CP936 样本解码失败。新增 [门禁回归测试](tests/test_gates.py) 覆盖混合分隔符、中文工作树路径、条件执行、开关、转义、内联代码与实时日志。
- 路径转换只作用于程序位置，保留原命令及回执。按 cmd 的引号和转义边界处理重定向，判定 Bash 时排除解释器的内联代码。路径改写不再使用 3.11 不支持的 f-string 表达式。严格 UTF-8 解码失败时，Windows 用 `locale.getencoding()` 获取系统编码。未改动超时、退出码、自动修复或人工决策规则。
- 首轮复审发现切换目录后的无扩展名路径、Git 的 `-c` 参数、显式 cmd 的重定向、引号末尾反斜杠等回归。修正后复审通过，补测了内置开关与同名文件冲突及转义管道。
- 20:04 PST 定向检查通过。原报告 15 组均符合预期，14 组退出 0，故意触发的断言仍退出 1，CP936 样本恢复可读。Python 3.11.9、3.12.14、3.13.2 分别编译 78 个源码文件、导入 gates、engine 和 web_server 并各通过 20 项测试。9 个相关模块共 73 项无重跑通过。证据位于 `C:\Users\A\.codex\visualizations\2026\12\12\01a26bb8-2425-7e22-aa64-53075e0a5f2c\windows-gate-fix` 的 `before*.json`、`after.json`、`compat-*.txt` 和 `targeted.txt`。
- 21:18 PST，本地修复提交 `7d4a36c` 的干净工作树完成验证。以下日志在同一证据目录。
  - `python scripts/run_tests_parallel.py --keep-going` 退出 0，耗时 4,365.234 秒。228 个模块全部执行，共 3,073 项，跳过 13 项。首跑 218 个模块通过，另 10 个模块并行重跑仍失败，随后逐个单跑全部通过，脚本标为 FLAKY，最终 0 失败。详见 `python-run.txt` 和 `python-full.txt`（SHA-256 前 12 位 `0c069aa70d59`）。
  - FLAKY 模块为 `test_assistant_cards_api`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_failure_diagnosis_web`、`test_final_gate_background`、`test_gates`、`test_lineage_e2e`、`test_wave1_cli_sandbox`、`test_wave1_engine_git_db`。并行时出现限时等待、文件占用及取消后仍写出完成标记。另有同机回归并行运行。单独对照取消用例，`0bc8fdf` 与 `7d4a36c` 在高负载下各失败 2 次，负载降低后各连续通过 2 次，见 `cancel-*.txt`。未延长时限或放宽断言。
  - 前端类型检查退出 0。为控制并发内存，`npm.cmd --prefix web test -- --maxWorkers=4 --minWorkers=1` 执行完整 180 个文件，2,785 项通过。`npm.cmd --prefix web run build -- --configLoader runner` 成功，保留 Vite 大于 500 kB 的分块警告。见 `web-run.txt`、`web-tests.txt`、`web-typecheck.txt`、`web-build.txt`。
  - 在临时 Git 仓库以真实工作树、SQLite、门禁子进程跑 15 组里程碑检查，14 组通过并进入评审，故意失败的断言阻止评审。终审集成检出复测同样正确拦截，全部回执保留原命令，联接与临时工作树已清理。评审与合并使用测试替身，见 `verify_milestones.py` 和 `milestone-results.json`。
  - 日志更新后，`test_release_collateral` 与 `test_stdlib_only` 11 项通过（`closeout.txt`）。已解除临时 `web/node_modules` 联接并核对原 Vitest 文件哈希。将构建输出和回归生成的空数据库移至证据目录下的 `web-dist` 和 `empty-test-db`。自动审批策略阻止删除本次解压的 Python 3.11.9，保留于 `%TEMP%\vbgate-1212-0bc8fdf`，未安装到系统。
- 已自测，待用户验收。可在本地新建的 Windows 测试项目用 `.venv/Scripts/python.exe -m unittest discover -s tests -v` 验证正常门禁通过，再用故意失败的断言确认 M1 仍拦截并显示可读的报错。未重启 Studio、重跑真实模型试点或操作既有任务。验证期间主分支更新至 `d67fa7b`，只做合并模拟，未将其他变更引入本次回归。需要撤回时可在独立分支反向应用 `7d4a36c` 的源码与测试差异。

<a id="20261212-212839-windows-gates-main"></a>
### [20261212-212839-windows-gates-main] Windows 门禁修复合入主线

- 2026-12-12 21:28 PST，用户授权将 [Windows 门禁修复](#20261212-195708-windows-gates) 合入 `main` 并推送至 `origin/main`。在独立工作树以 `d67fa7b` 为第一父提交，合并 `a69a2e0`，保留修复提交 `7d4a36c` 和主线的 Phase 29 立项及 agy 修复。
- 合并差异限于 `src/vibebaton/gates.py`、`tests/test_gates.py` 及两份日志。主工作区的 15 个已修改文件和 5 个未跟踪文件均未列入差异。采用快进更新和普通推送，不暂存其他会话的修改。
- 合并结果的 8 个相关模块共 77 项无重跑通过，报告脚本 15 组对照及 CP936 样本全部通过。证据为上条记录目录内的 `merge-212839-tests.txt` 和 `merge-212839-probe.json`。全量回归见修复提交记录，本轮未重跑全量。已自测，待用户验收。需要回退时可按第一父提交反向应用本次合并。

<a id="20261212-p29-remote-mobile"></a>
### [20261212-p29-remote-mobile] Phase 29 完成（外网访问认证与手机端最小闭环）

- **M1 纯标准库安全认证底座**：
  - 新增 [src/vibebaton/qr_svg.py](src/vibebaton/qr_svg.py)（零外部依赖 ISO/IEC 18004 Byte-mode V1–V10 ECC-L SVG 二维码编码，固定暗模块、定位符与时序条校验）。
  - 新增 [src/vibebaton/web_auth.py](src/vibebaton/web_auth.py)（`RemoteAuthManager` 维护 `remote_auth.json`，仅落盘 SHA-256 会话摘要，12 位无歧义一次性配对码 300s 过期、按 IP 指数退避限流、`vb_remote_session` `HttpOnly; SameSite=Strict` Cookie 签发及单设备/全量吊销、Tailscale `100.64.0.0/10`/`.ts.net` 与加密隧道识别）。
  - 扩展 [src/vibebaton/web_server.py](src/vibebaton/web_server.py) 与 [docs/guided2/session_contract.md](docs/guided2/session_contract.md)：回环直连继续保持 8 键 `/api/health` 与免登录，远程访问强制校验会话及传输安全（Tailscale/HTTPS 放行，局域网明文需显式开启）、`_LOCAL_DESKTOP_ONLY_HANDLERS` 返回 `403 LOCAL_DESKTOP_ONLY`、未启用远程终审时仅拦截 `/finalize`（`approve`/`rollback`）与 `/rollback` 返回 `403 REMOTE_FINALIZE_DISABLED`（并修正了其余读/修复路由误贴该守卫的问题），保留 `VIBEBATON_ALLOW_REMOTE=1` 兼容逃生口。
- **M2/M3 桌面配对设置、扫码登录与移动端单列四卡片工作台**：
  - 更新 [web/src/types/graph.ts](web/src/types/graph.ts)、[web/src/api/client.ts](web/src/api/client.ts) 与 [web/src/i18n/messages.ts](web/src/i18n/messages.ts)（新增 `guided.remoteAccess` 中英文全部文案，`401 auth_required` 不误降级为 `demo` 模式）。
  - 新增 [web/src/components/settings/RemoteAccessSettings.tsx](web/src/components/settings/RemoteAccessSettings.tsx) / [.css](web/src/components/settings/RemoteAccessSettings.css) 接入 `DataSection`，新增 [web/src/components/guided/RemoteLoginView.tsx](web/src/components/guided/RemoteLoginView.tsx) / [.css](web/src/components/guided/RemoteLoginView.css) 自动识别并剥离 URL `?pair=` 配对码。
  - 新增 `< 640px` 单列四卡片移动工作台 [web/src/components/guided/MobileWorkbench.tsx](web/src/components/guided/MobileWorkbench.tsx) / [.css](web/src/components/guided/MobileWorkbench.css)（运行状态+Phase 28 配额倒计时、置顶收件箱+Phase 26 阻塞计数+Phase 23 换模型重试、Phase 26 实时输出尾部+事件、终审签收矩阵+Phase 24 风险排序展开式 Diff 与远程合入守卫）并在 [web/src/App.tsx](web/src/App.tsx) 接线。
- **验证**：
  - 新增测试：[tests/test_web_auth.py](tests/test_web_auth.py)（6 项覆盖 QR 矩阵、一次性配对码、指数退避、HTTP/SSE/桌面边界与只读接口放行）、[web/src/components/settings/RemoteAccessSettings.test.ts](web/src/components/settings/RemoteAccessSettings.test.ts)（4 项）、[web/src/components/guided/MobileWorkbench.test.ts](web/src/components/guided/MobileWorkbench.test.ts)（3 项）。
  - 前端门禁：`npm.cmd run typecheck` 零错误、`npm.cmd test` **182 个文件 2,792 项全通过**、`npm.cmd run build -- --configLoader runner` 构建成功（7.38s）。
  - Python 回归：`python scripts/run_tests_parallel.py --keep-going` **229 个模块 3,076 项，0 失败，13 跳过，14 项并行负载波动重跑/独跑通过**（耗时 4,038.6s）；修正 `REMOTE_FINALIZE_DISABLED` 范围后复跑四件套 `tests.test_web_auth tests.test_wave1_web_domain_security tests.test_web_server tests.test_stdlib_only` **135 项全通过（36.3s）**。
  - 隔离浏览器走查（`0.0.0.0:7879`）：手机端 `390x844` 访问 `http://100.93.101.21:7879/` 被 `RemoteLoginView` 拦截返回 `401`；带 `?pair=` 跳转后自动登录并剥离参数，在 EN/ZH 下四卡片、Phase 28 倒计时、Phase 26 实时输出、`app.py` 展开 Diff 与禁用终审按钮均正常且无横向溢出；桌面端 `1280x800` 访问 `http://127.0.0.1:7879/#/settings/data` 免登录展示已配对设备与 SVG 二维码，控制台与页面零报错；本条合入前验证 `tests.test_release_collateral tests.test_stdlib_only`。

<a id="20261212-214420-assistant-council"></a>
### [20261212-214420-assistant-council] 助手借鉴 Claude Duet 的 20 项候选：双模型只读会审与最终方案；记下 Phase 29 合入后仍在的助手接口缺口

- **目的**：用户提出 Studio 助手借鉴 Claude Duet 的 20 项候选和一个初步排序，要求先做只读会审，再给最终方案并写进文档。标准沿用 `docs/NEXT_STEPS_ANALYSIS.md`：结果能否直接合入、中途要人插手几次。本条只改文档，没有改代码。
- **会审做法**：用 `git archive` 把 `main`（`d67fa7b`）导出成两份互相独立的快照放在临时目录，Codex（GPT-6.3 Astra，强度 max，只读沙箱）和 Antigravity（Gemini 4 Carbon，强度 high，项目的只读启动参数）各读一份，回答同一份问题，互不看对方意见。两份原文完整贴在当次会话里，没有收进仓库。
  - 第一次两边都没调通：命令行里 `codex` 登录的身份没有 GPT-6.x（`model_not_in_accessible_catalog`）；agy 在 `toolPermission: strict` 下读文件被自己的权限检查拒绝。用户处理登录、`d67fa7b` 去掉 strict 之后重跑成功。
  - Codex 在只读沙箱加从不询问的策略下，Windows 上的本地读命令全部被拦截（`rejected: blocked by policy`），它改从 GitHub 读同一提交，取了 157 个文件或片段。Antigravity 读了 68 个文件，用时约 12 分钟。
- **裁决**（宿主会话对照 `main` 只读核对了左右排序的事实）：
  - 第一批五个里程碑：可行动的通知（7，加失败通知后置、8 的最小版、通知设置写回）；跨运行分诊（1，四种状态只做分类，5 收窄后并入）；单次运行深读与运行级对话（16、12，加差异、证据、额度、接手状态的只读工具）；助手决策卡；助手重试卡（2 拆两半）。
  - 否决 15（免确认）。不做 9、10、17、19。暂不做 6。延后 3、11。第二批 4、13、14、20 各只做收窄后的版本。18 归 Phase 29。
  - 两位评审的主要分歧和处理：8 是否进第一批（做最小版，不压住待决策和需人工的失败）；5 做不做（不新建建议任务，并进只读分诊）；2 的工作量（按偏大的估，放最后）。
  - 清单之外采纳：失败通知排到自动诊断之后；助手只读工具补上 Phase 23 到 28 的事实；合入前证据核对；验收用人工介入次数和阻塞到恢复的时间。
- **Phase 29 的安全补充为什么变成了一条小修**：会审时 Phase 29 还没有实现，两位评审各提了几条要并入它的检查项。写文档前它已经合入（`c2ac1ea`，21:33），对照实现逐条核对：凭据、工作区切换与初始化、终审与回退的两个入口都已拦住；只剩「助手的接口没有纳入桌面专属」仍然成立。这一条读代码确认，没有实际复现，也没有在本条里修。
- **改了哪些文件**：
  - `docs/UPCOMING_PHASES_PLAN.md`：总览表加 Phase 30（建议，未立项）；1.1 第 8 条标为已解决，新增第 9 条安全小修；新增第 9 节（20 项裁决表、清单外采纳项、里程碑、立项前须处理、存疑处）。原有内容没有删改。
  - `.baton/00_RFC.md`：文末追加「合入后复核」一节，记三点核对结果，不改验收标准。
- **未验证**：安全缺口没有用远端会话实测；两位评审的工作量估计差得很远，没有施工数据可以校准；Codex 是从 GitHub 取文件的，它写「未见」的地方证据偏弱。
- **待用户决定**：是否现在修掉那条安全缺口；Phase 30 是否按第 9 节立项。

<a id="20261212-v130-release-and-cleanup"></a>
### [20261212-v130-release-and-cleanup] v1.3.0 文档收口、快照刷新与已合入工作树/分支清理

- **版本与发布资料同步**：从 `1.2.0` 升级至 `1.3.0`（[pyproject.toml](pyproject.toml)、[src/vibebaton/\_\_init\_\_.py](src/vibebaton/__init__.py)、[web/package.json](web/package.json)、[tests/test_version_consistency.py](tests/test_version_consistency.py)、[tests/test_release_collateral.py](tests/test_release_collateral.py)）；补齐 [CHANGELOG.md](CHANGELOG.md) `## [v1.3.0] - 2026-12-12` 与 [docs/ROADMAP.md](docs/ROADMAP.md) Stage 7，更新 [README.md](README.md)、[README.zh-CN.md](README.zh-CN.md)（测试数徽章 `5,868 = 2,792 UI + 3,076 Py`、Phase 24 起研发方式说明、`[worktree]` 预置、外网配对与 `<640px` 移动工作台、REST 接口列表及 Windows 并行耗时），并勾消 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 1.1 第 4 条。
- **门禁与执行器快照刷新**：
  - 在 `release/v1.3.0` 干净工作树跑通 `tests.test_version_consistency tests.test_release_collateral tests.test_stdlib_only tests.test_web_server` 与前端三项门禁（`typecheck`、`vitest`、`vite build --configLoader runner`）。
  - 执行 `python -m vibebaton.cli promote-seed --dest D:\Projects\VibeBaton\.bootstrap-runner`，验证 `.bootstrap-runner` 输出 `vibebaton 1.3.0` 且不含主工作区未提交的 `windows_icon.py`。
- **已合入工作树与本地分支清理**（先通过 `cmd /c rmdir` 安全解除 `web/node_modules` NTFS 联接并复核主工作区 `vite` 目录完好，再 `git worktree remove` 与严格小写 `git branch -d` 删除）：
  - 移除两个已合入且干净的工作树：`D:\Projects\VibeBaton-small-fixes`、`D:\Projects\VibeBaton\.claude\worktrees\nervous-hawking-d3174a`（保留 `C:\Users\A\.codex\worktrees\vbfix15\VibeBaton` 及 `D:\Projects\VibeBaton-evidence`）。
  - 删除的 14 个已合入本地分支及指向提交：`chore/p28-rfc-promote` (`b143ff0`)、`chore/p29-rfc-promote` (`db95ccd`)、`claude/nervous-hawking-d3174a` (`9213ae5`)、`docs/p27-rfc-and-quota-survey` (`a7df19c`)、`feat/p26-live-output` (`90bc079`)、`feat/p26-live-output-web` (`90bc079`)、`feat/p26-local-closeout` (`08ed7a3`)、`feat/p27-worktree-presets` (`d50621e`)、`feat/p28-quota-reset` (`0bc8fdf`)、`feat/p29-remote-mobile` (`13c951d`)、`fix/live-model-catalog-refresh` (`56f46f7`)、`fix/p27-pilot-win-gate-and-report` (`ea08eca`)、`fix/stream-json-and-anthropic-effort` (`8f364c5`) 以及本次 `release/v1.3.0`。
- **合并与打标**：快进合入 `main`、打标签 `v1.3.0` 并推送 `origin/main` 与 `v1.3.0`，重建主工作区 [web/dist](web/dist)，主工作区另一会话未提交改动原封保留。

<a id="20261212-readme-homepage-overhaul"></a>
### [20261212-readme-homepage-overhaul] GitHub 主页完全重构与图示事实校验

- **图示全面更新（`docs/assets/`）**：
  - [hero-light.svg](docs/assets/hero-light.svg) / [hero-dark.svg](docs/assets/hero-dark.svg)：去除口号式标语，主副标题与五节点轨标改写为工程事实描述并补入 `Gates & Review`。
  - [timeline-light.svg](docs/assets/timeline-light.svg) / [timeline-dark.svg](docs/assets/timeline-dark.svg)：从停留在 `v1.0.4`（9 个版本）更新为覆盖 `v0.1-seed` → `v1.3.0` 全部 12 个版本与 `5,868` 项测试，标明自举演进至宿主统筹的切换点。
  - 采集并替换 `v1.3.0` Studio 实机截图（已销毁临时演示仓库与 `:7880` 服务）：[studio-overview.png](docs/assets/studio-overview.png)（取代已删除旧壳的 `v1.0.4` 截图，展示绿色就绪胶囊、实时 DAG 与流式输出）、[studio-signoff.png](docs/assets/studio-signoff.png)（桌面端五级风险排序 Diff 与门禁汇总）与 [studio-mobile.png](docs/assets/studio-mobile.png)（`<640px` 单列手机端工作台）。
- **主页内容重构（[README.md](README.md) 与 [README.zh-CN.md](README.zh-CN.md)）**：
  - 依据反防御性写作规则改写：删除营销口号、段内防御性免责与内部开发核对清单（原 Phase 14 人工待办），聚焦快速开始、执行闭环、Studio 三阶段工作台、失败恢复与配额休眠、外网扫码配对、折叠配置参考、操作范围及全部 12 个版本索引。
  - 纠正多项事实偏差：`CLI 注册表` 驱动数量由 8 更正为 **9**（补齐 `agy`）、版本时间线与标签表由 9 更正为 **12**、测试基数统一为 `5,868`（`2,792` UI + `3,076` Python）、HTTP 提供方章节补齐 Anthropic 原生 `/v1/messages`（`output_config.effort`）、Mermaid 流程图补齐可选 `00_PANEL` 与仅阻断返修语义并移除 HTML 转义写法。
- **验证与合入**：
  - 在隔离工作树运行 `tests.test_release_collateral tests.test_desktop_app tests.test_version_consistency tests.test_stdlib_only`，校验所有引用的图片文件存在与 `tests/` 契约；快进合入 `main` 并推送 `origin/main`，安全解绑联接并移除临时工作树与分支 `docs/readme-homepage-overhaul`。

<a id="20261212-readme-homepage-review"></a>
### [20261212-readme-homepage-review] GitHub 主页复审：表述、逻辑与图示修正

- **目的**：按用户要求对主页（中英文 README 及其图示）做一轮复审并优化。上一条刚重写过主页，这一轮只处理复审中确认的问题。
- **改了哪些文件**：[README.md](README.md)、[README.zh-CN.md](README.zh-CN.md)、[docs/assets/timeline-light.svg](docs/assets/timeline-light.svg)、[docs/assets/timeline-dark.svg](docs/assets/timeline-dark.svg)、[CHANGELOG.md](CHANGELOG.md)、[docs/ROADMAP.md](docs/ROADMAP.md)。
- **事实与一致性**：
  - 版本徽章原来取 GitHub Releases 的最新一条，显示 `v1.0.4`（`v1.1.0` 之后没有建 Release），与全文的 `v1.3.0` 矛盾；改为取最新版本标签，实测显示 `v1.3.0`。
  - `v1.0.4`、`v1.1.0` 的发布日期与标签提交时间不符（标签分别在 2026-11-23、2026-11-24），README 版本表、CHANGELOG 标题、ROADMAP 三处一并改正。
  - 「`v0.2.0` 至 `v1.2.0`（Phase 1–23）」把版本和期数错配了：Workbench 第 1–29 期都在 `v1.3.0` 里发布，其中 1–23 期自举、24–29 期宿主统筹。正文与时间线图脚注改为这个口径。
- **逻辑**：
  - 快速开始缺 `git clone`，且把 VibeBaton 安装目录和被编排的项目混在同一个 `--repo .` 里；改为「安装 → 启动 Studio 并在就绪胶囊里选项目 → 或在自己项目里走命令行」，命令行一段补上要先写 RFC、配提供方。
  - 流程图里可选的 `00_PANEL` 画成了只有一个出口的判断菱形，审校打回和签收后要求修改两条回路都没画；重画为竖排（横排在 GitHub 页宽下字太小），补齐旁路与三条回路，并标出 L2/L3。
  - 四层分工由一句长句改为表格；问题对照表第二行中英文说的不是一回事（英文是「没过构建就审校」，中文是「跳过测试直接交付」），统一为前者。
  - 测试命令原来悬在版本表后面没有标题，补「运行测试」小节。
- **表述**：引导模式三段原来各是一句近百词的长句并夹着接口路径，拆成短条目；涉及的 9 个 Studio 接口没有删，收进「配置与命令行参考」里新增的折叠表。远程配对改为三步加四条要点。三张动图录的是 `v1.0.4` 的旧界面，折叠标题原为「Stage 1–4.8 …」，改为注明是早期录屏。
- **没有改的**：[studio-overview.png](docs/assets/studio-overview.png) 里 DAG 节点太小、画布大半是空的，需要重新搭演示运行截图，本轮未做。[docs/TUTORIAL.md](docs/TUTORIAL.md) 仍写「8 个驱动」（实际 9 个），不在主页范围内，未动。仓库没有 `v1.1.0`–`v1.3.0` 的 GitHub Release，是否补建待用户决定。
- **验证**：`tests.test_release_collateral tests.test_desktop_app tests.test_version_consistency` 26 项通过；两份 README 的页内锚点和本地文件引用逐个核对无缺失；中英文流程图用 mermaid 11 在浏览器里实际渲染无语法错误，时间线明暗两版脚注未溢出。未验证：GitHub 页面上的最终渲染效果（未推送）。

<a id="20261212-230123-assistant-desktop-only"></a>
### [20261212-230123-assistant-desktop-only] 修掉助手接口绕过桌面专属限制的缺口；记下审查发现的其他远端可达路径

- **目的**：Phase 29 把凭据、命令行工具安装与登录、工作区选择等接口限制为本机桌面专属，但助手是另一条路：远端会话可以改写助手的密钥和接口地址、让服务端去探测这个地址，还可以确认助手的卡片来切换工作区和初始化 Git。这条缺口是 2026-12-12 助手会审时发现的（见 `20261212-214420-assistant-council`），用户要求现在修。
- **先复现**：先写测试，在改代码之前跑。已配对的远端会话调 `PUT /api/assistant/config` 返回 200 并写入配置；带转发头的请求确认 `switch_workspace` 卡片后工作区被切走。前端同样有问题：确认卡收到不认识的拒绝码时，处理函数读取未定义的对象直接出错。
- **改了什么**：
  - `src/vibebaton/web_server.py`：`_put_assistant_config`、`_post_assistant_probe` 加进 `_LOCAL_DESKTOP_ONLY_HANDLERS`；助手卡片的确认、刷新、取消三个处理函数把「是否本机直连」传下去；新增 `_discard_request_body`，拒绝桌面专属接口前先收下不超过 64 KiB 的请求体；`_is_trusted_local_request` 把 `Forwarded`、`X-Real-IP` 也算作转发标记。
  - `src/vibebaton/assistant_actions.py`：`ActionDef` 新增 `local_desktop_only`；`confirm_card`、`refresh_card`、`dismiss_card` 新增 `local_desktop` 参数，远端处理带这个标记的卡片时返回 `403 LOCAL_DESKTOP_ONLY`，卡片保持原样。`assistant_actions_workspace.py` 给 `switch_workspace`、`init_git` 打上标记。`web_assistant.py` 透传参数。
  - 前端 `web/src/components/assistant/`：`CardError` 新增 `LOCAL_DESKTOP_ONLY`；被拒绝的卡片显示为失败并说明「这个操作只能在运行 Studio 的那台电脑上进行」，不再停在「等待结果」。
  - 文档：`docs/guided2/session_contract.md` 同步规则；`.baton/00_RFC.md` 的「合入后复核」第 3 条改为已修；`docs/UPCOMING_PHASES_PLAN.md` 1.1 第 9 条标为已完成，新增第 10 条。
  - 测试：新增 `tests/test_assistant_remote_boundary.py`（12 项，含一条用真实配对流程拿到会话再调接口的用例）；前端在 `api.test.ts`、`assistantStore.test.ts`、`ConfirmCard.test.ts` 各加用例。既有用例没有改。
- **决策原因**：
  - 按动作判断，而不是把确认接口整个限制为桌面专属。远端会话本来就能通过网页接口改预算档位、暂停和恢复运行，助手里对应的卡片没有理由更严。只拦网页接口本来就是桌面专属的那两个动作。
  - 拒绝放在卡片锁内、重放分支之前，卡片不改状态。这样远端拿不到重放里的工作区路径，桌面端也仍然可以处理这张卡片。
  - 读取助手配置不限制：远端的助手面板要靠它显示当前档位，返回值里没有密钥明文。
  - 没有收紧助手的人设、记忆、日志的写接口：不涉及密钥和本机进程。
- **审查**（Fable 5.2 Medium，只读，带实测）：无阻断项。采纳四点并补了测试：拒绝前不收请求体会让 Windows 上部分连接被重置（实测 400 次里 10 次）；远端可以取消或刷新桌面专属的卡片；`Forwarded`、`X-Real-IP` 没算作转发标记；对照测试原先是写死的两项，改为检查每个动作的执行函数实际引用了哪些桌面专属的内部函数。审查用五种变异验证过测试守得住。没有采纳：把 `local_desktop` 改成必填参数（要改既有测试的调用）。
- **审查另外发现、没有处理的路径**：记在 `docs/UPCOMING_PHASES_PLAN.md` 1.1 第 10 条，待用户决定。最要紧的一条是设计上的限制：同一台机器上不加转发头的反向代理（例如默认配置的 nginx）进来的请求会被当成桌面直连。
- **验证**：
  - 新测试模块连跑 8 遍全过；在第一版修复上跑补充的用例，6 处失败（含连接被重置），在最终代码上通过。
  - Python 全量（`8ad0bd1`，干净工作树）：230 个模块 3,092 项，1,083 秒，0 失败；5 个模块在负载下首次超时、重跑或独跑通过（`test_assistant_chat_log`、`test_conflict_resolver_engine`、`test_engine_lineage`、`test_engine_notifications`、`test_lineage_e2e`）。第一版（`765b6e7`）的全量是 230 个模块 3,088 项 0 失败。
  - 前端：182 个文件 2,796 项通过，`tsc --noEmit` 无错误，构建成功。
- **未验证**：
  - 没有用真实的手机或隧道走一遍，「远端」是用回环请求加转发头和真实配对会话模拟的。
  - `test_assistant_cards_api` 单独跑三遍时失败过一遍，没抓到报错，随后连跑 6 遍全过；判断是机器负载，没有证据。
- **提交**：`765b6e7`、`8ad0bd1`，以及本条所在的文档提交。
<a id="20261212-studio-overview-reshoot"></a>
### [20261212-studio-overview-reshoot] 重拍施工页截图

- **目的**：上一条复审里留下的问题：[studio-overview.png](docs/assets/studio-overview.png) 的 DAG 节点小到看不清，画布大半是空的。用户要求重拍。
- **做法**：在 `main` 的临时干净工作树里构建前端，起一个隔离的 Studio 服务（7885 端口，用户级状态放临时目录）；演示仓库 `D:\Projects\checkout-service` 的 CLI 提供方全部指向替身脚本，不调用任何模型。替身规划出 2 个里程碑 4 个任务，T1、T2 正常完成，T3 先逐行输出再挂起，让运行停在「T3 执行中」。用无头 Chrome 经 DevTools 协议以 1280×800、2 倍像素比截图：把 T3 移到画布中央，按节点实际宽度把缩放调到约 180 px，再点开 T3 抽屉。
- **为什么放大而不是全图适配**：8 个节点排成一行，全图适配时每个节点只有约 70 px 宽，这正是原图看不清的原因。放大后画面里是 M1、T3、T4 三个完整节点，全图由右下角小地图交代。
- **改了哪些文件**：[docs/assets/studio-overview.png](docs/assets/studio-overview.png)（2560×1600，372 KB）；[README.md](README.md)、[README.zh-CN.md](README.zh-CN.md) 的图注各加一句，说明截图取自替身 CLI 驱动的演示运行（节点上显示的是配置里的模型名，实际没有调用）。
- **GitHub Release**：用户同时要求补建 `v1.1.0`–`v1.3.0` 的 Release。动手时发现这三个 Release 已经存在（创建于 2026-12-13 06:54 UTC，不是本会话创建的），本会话的创建请求被 GitHub 以标签已存在拒绝，没有产生重复。现在 Latest 是 `v1.3.0`。
- **验证**：新图逐张目视检查（节点文字、运行状态、实时输出、小地图都清晰）；`tests.test_release_collateral tests.test_desktop_app` 通过。演示服务、无头浏览器、替身进程均已停止，演示仓库已删除。第一次演示运行因替身计划里任务级别写成 `bulk`（合法值是 `critical` / `routine`）而规划失败，改正后重跑成功，与产品无关。

<a id="20261212-233258-p29-1-desktop-session-launch"></a>
### [20261212-233258-p29-1-desktop-session-launch] Phase 29.1 立项：桌面会话；按用户要求改用 VibeBaton 自举运行施工

- **目的**：2026-12-12 修掉助手接口缺口时，审查发现「认本机」的判断在同机转发下可以被绕过（记在 `docs/UPCOMING_PHASES_PLAN.md` 1.1 第 10 条第一项）。用户看了三种做法后批准方案一：远程访问开启后，桌面身份只认桌面会话。随后用户要求这项工作用 VibeBaton 自己来跑，并先调整默认模型。
- **规范**：先在 Phase 29 的规范末尾写了「补充规范：桌面会话」（`dc91765`）。为了让运行有一份独立的规范，本条把它整理成 `.baton/00_RFC.md`（Phase 29.1），规则没有变；Phase 29 的规范归档为 `docs/RFC_STUDIO_WORKBENCH_P29.md`。它改写了 Phase 29「已开启外网后桌面仍零登录」这条保证，用户已批准。
- **施工方式的变化**：先派了两个子代理（后端与启动器、前端）并行实现；用户改为要求用 VibeBaton 跑之后，两个子代理在还没写出任何改动时被停掉，工作树和分支已删。`AGENTS.md` 里「从 Phase 24 起不再自举」的约定不变，本期是用户点名的一次例外。
- **发车前按用户要求改的模型**（只改了主工作区里本机的 `.baton/baton.toml`，这个文件有未提交的本机配置，没有提交）：
  - 3 处备用模型 `gpt-6.2-astra@xhigh+fast` 改为 `gpt-6.3-astra@xhigh+fast`（头脑风暴与终审、规划、里程碑评审三个角色的备用链），思考强度和速度档不变。
  - 1 处备用模型 `gpt-6.2-sol@max` 改为 `gpt-6.3-astra@high`（批量角色的备用）。
  - 各角色的主模型在此之前已经是：规划 `claude_sub:fable@high`、里程碑评审 `codex_sub:gpt-6.3-astra@xhigh`、核心执行 `codex_sub:gpt-6.3-astra@high`、微审 `agy_sub:gemini-4-neon@medium`、头脑风暴与终审 `agy_sub:gemini-4-carbon@high`、批量 `dsh_opencode:deepseek-v4.1-flash@max`，没有动。
  - 没有改的：随产品发布的预设（`presets/*.baton.json`）、已提交的 `.baton/baton.toml` 与 `baton.example.toml` 里的默认值仍是 GPT-6.2；本机「上次使用的阵容」里还有 `gpt-6.2-sol@max`，这次发车不使用它。
- **发车做法**：见本条之后的发车记录。发车后运行期间不往 `main` 提交。

<a id="20261213-003547-m1-desktop-session-gate"></a>
### [20261213-003547-m1-desktop-session-gate] Phase 29.1 M1 门禁复修

- 2026-12-13 00:35 PST，分支 `baton/9e76e0/ms-m1-backend-desktop-session`，起点 `c9a0fa8`。按 M1 返修要求处理监听安全和助手并发测试，不改服务端、用户配置或门禁脚本。
- `tests/test_wave1_web_domain_security.py` 的监听用例省略凭据路径时读到了已开启远程访问的用户配置，三个非回环地址均未抛出预期异常。给该测试类提供临时主目录，保留用例正文。新增 `tests/test_desktop_session.py` 回归，验证默认目录开启远程访问时，显式指定的空目录仍须单独授权监听。
- `tests/test_assistant_cards_api.py` 的两个并发用例单跑通过，线程采样显示切换工作区时在等 Git 子进程。六个有并发等待的切换用例按非 Git 工作区运行，保留原超时、HTTP 请求、锁、配置重载、数据库切换及草稿断言。另用真实 Git 仓库检查切换后的分支、提交状态、工作区代次和数据库路径。
- 对照实验给每次后台 Git 调用增加 0.8 秒延迟。基线两个用例共调用 35 次，诊断追问报错，草稿保存与重置均返回 500。相同条件下工作树版本的两个用例在 2.914 秒内通过，后台 Git 调用为零。
- 按 `.baton/00_RFC.md` 的 M1 命令执行 `python scripts/run_tests_parallel.py test_desktop_session test_web_auth test_assistant_remote_boundary test_wave1_web_domain_security test_web_server test_stdlib_only test_no_console_window test_assistant_cards_api`，8 个模块、209 项测试首轮通过，耗时 93.073 秒。已自测，待用户验收。全量回归与浏览器走查留在本期终审。回退参考为上述三个测试文件相对 `c9a0fa8` 的差异。

<a id="20261213-005031-m1-desktop-session-contract"></a>
### [20261213-005031-m1-desktop-session-contract] Phase 29.1 M1 桌面会话签发、吊销和一次性口令

- 2026-12-13 00:50 PST，分支 `baton/9e76e0/ms-m1-backend-desktop-session`，起点 `abf1440`。按 M1 评审和 RFC 第 1 节修正三处契约偏差，同步 `docs/guided2/session_contract.md`。
- `tests/test_desktop_session.py` 在修复前复现已有桌面 Cookie 时缺少新 Cookie、单独吊销后旧配对码仍可用、关闭远程访问后手机自吊销返回 409。修复后 6 个定向用例通过。
- `src/vibebaton/web_server.py` 在可信桌面每次从关闭切换为开启时签发完整 30 天会话，只标新会话为当前。模拟旧会话只剩 1 秒，过期后旧 Cookie 返回 403，新 Cookie 仍能读取配置。重复开启不再签发。
- `src/vibebaton/web_auth.py` 按基线 `9eb7d43` 恢复单独吊销时作废待用配对码的行为，包括未知 ID。仅当前桌面自吊销返回 409，保留会话和待用配对码。关闭远程访问后，回环直连可吊销自身的手机会话。
- 评审提及的覆盖竞态在 Windows 双进程实验中导致同一旧口令被接受两次，随后新口令无法兑换。签发与兑换现在共用凭据目录的空锁文件 `.desktop_login.json.lock`。复测旧口令仅第一次成功，新口令可用一次，锁文件为空。跨进程覆盖回归修复前失败、修复后通过。
- 运行 `.baton/00_RFC.md` 的 M1 门禁（命令同上一条），8 个模块、214 项测试首轮通过，耗时 60.981 秒，失败、重试和未运行模块均为 0。`git diff --check` 通过。已自测，待用户验收。未实测 POSIX 文件锁，本期全量回归和浏览器走查留待终审。回退参考为上述四个文件相对 `abf1440` 的差异。

<a id="20261213-013451-m1-session-write-failure"></a>
### [20261213-013451-m1-session-write-failure] Phase 29.1 M1 会话写入失败与重试

- 2026-12-13 01:34 PST，分支 `baton/9e76e0/ms-m1-backend-desktop-session`，起点 `d0261a0`。按 M1 评审修复桌面口令兑换和单独吊销的写入失败问题，同时处理批量吊销和退出登录的相同故障。
- 在 `tests/test_desktop_session.py` 注入写盘异常。修复前四个新增用例均失败，分别复现兑换多出会话、单独吊销丢失目标、批量吊销清空待用配对码、退出登录重试找不到会话。已有的开启远程访问回滚用例通过。
- `src/vibebaton/web_auth.py` 在锁内构造新的会话列表，写入成功后才替换内存列表。吊销成功后作废待用配对码。桌面口令匹配后立即消费，保存失败需要新口令。`docs/guided2/session_contract.md` 已同步失败和重试行为。
- 隔离 HTTP 测试验证首次吊销写入失败返回 500，重试返回 `revoked=1`。新服务读取相同凭据后，原调用方仍可读取配置，被吊销的 Cookie 访问配置返回 403、访问运行列表返回 401。兑换写入失败时没有发出 Cookie，重用口令返回 401，后续保存设置没有写入额外会话。
- `python -m unittest -v -k test_failed_ tests.test_desktop_session` 5 项通过。`.baton/00_RFC.md` 的 M1 门禁 8 个模块、226 项首轮通过，耗时 133.733 秒，失败、重试和未运行模块均为 0。`git diff --check` 通过。已自测，待用户验收。未跑全量回归或浏览器走查。多实例并发写入同一凭据文件仍可能互相覆盖。回退参考为上述三个文件相对 `d0261a0` 的差异。

<a id="20261213-014839-m1-read-only-snapshot"></a>
### [20261213-014839-m1-read-only-snapshot] Phase 29.1 M1 响应快照与访问日志

- 2026-12-13 01:48 PST，分支 `baton/9e76e0/ms-m1-backend-desktop-session`，起点 `c169ae0`。按 M1 评审修复响应阶段二次写盘和访问日志泄露口令的问题。
- `tests/test_desktop_session.py` 新增 5 项回归。修复前，模拟凭据文件只允许写入一次，开启时旧会话恰好过期、关闭状态下吊销时已有过期会话、吊销后标记当前会话触发访问时间更新，三种情况均返回 500。直接读取快照也会尝试写盘。成功与 404 请求的访问日志均含模拟口令。
- `src/vibebaton/web_auth.py` 和 `src/vibebaton/web_server.py` 只读生成有效会话列表和 `current` 标记。配置变更与吊销在同一次写入中清理已过期会话，清理数量不计入 `revoked`。写入期间过期的会话立即从响应中排除，留待后续写入清理。访问日志统一省略查询串。同步 `docs/guided2/session_contract.md`。
- `python -m unittest -v -k snapshot -k test_expired_sessions_are_hidden -k test_access_log_omits tests.test_desktop_session` 5 项通过。隔离 HTTP 验证开启返回可用的新 Cookie、吊销返回 `revoked=1`，三种故障场景各写盘一次。回退参考为上述四个文件相对 `c169ae0` 的差异。
- `python scripts/run_tests_parallel.py test_desktop_session test_web_auth test_assistant_remote_boundary test_wave1_web_domain_security test_web_server test_stdlib_only test_no_console_window test_assistant_cards_api` 8 个模块、231 项首轮通过，耗时 174.712 秒，失败、重试和未运行模块均为 0。`git diff --check` 通过。已自测，待用户验收。全量回归与浏览器走查留待本期终审。

<a id="20261213-030620-m2-launcher-loopback-port"></a>
### [20261213-030620-m2-launcher-loopback-port] Phase 29.1 M2 桌面口令地址与启动提示

- 2026-12-13 03:06 PST，分支 `baton/9e76e0/ms-m2-launcher-baton-open`。按 M2 评审修复两项阻塞问题。回退参考为下述两个文件相对 `eb6188d` 的差异。
- `tests/test_baton_open.py` 新增 4 项测试。修复前，模拟具体局域网绑定时启动器仍签发口令，禁止自动打开时仍提示运行无法连接的命令。端口 7999 和系统分配的端口都缺少 `--port` 参数。通配绑定映射回环地址的用例在修复前后均通过。
- `src/vibebaton/cli.py` 在远程访问开启时用服务端的回环主机名规则检查窗口地址。具体局域网地址只打开原网址，提示改用回环或通配绑定。`--no-open` 对可用地址按实际端口生成命令，7860 保留原提示。远程访问关闭时行为不变。
- `python -m unittest -v tests.test_baton_open` 11 项通过。门禁 `python scripts/run_tests_parallel.py test_desktop_session test_baton_open test_desktop_app test_no_console_window test_stdlib_only test_cli_run_lineage` 6 个模块、102 项首轮通过，耗时 106.219 秒，无失败、重试或未运行模块。
- 临时回环实例按提示执行 `baton open --port 52662`，拦截窗口调用后用真实 HTTP 兑换口令并携带 Cookie 读取桌面配置，均返回 200。局域网与通配绑定用隔离模拟验证。已自测，待用户验收。全量回归和浏览器走查留待本期终审。

<a id="20261213-033059-m3-settings-desktop-login"></a>
### [20261213-033059-m3-settings-desktop-login] Phase 29.1 M3 设置页启动时保留桌面口令和分组

- 2026-12-13 03:30 PST，分支 `baton/9e76e0/ms-m3-frontend-desktop-login`。按 M3 评审修复启动顺序。回退参考为本轮两个前端文件相对 `68cd5c6` 的差异。
- `web/src/api/client.test.ts` 用真实 `useHashRoute()` 复现。修复前，普通模式和 StrictMode 打开带桌面口令的设置页都只请求了 `/api/health`。路由在初始化前清除了哈希查询串。
- `web/src/api/client.ts` 在 React 首次渲染前提取并抹去口令，保留其余参数和历史记录状态。首个同源客户端在 `init()` 中取走口令，等待兑换后再探测健康状态。新增 3 项测试覆盖首次解析保留 `group=lineups`、兑换顺序、后续初始化不重兑、其他端口无法取走口令及兑换失败状态。
- PowerShell 禁止运行 `npm.ps1`，改用 `npm.cmd`。前端门禁 `npm.cmd --prefix web test` 183 个文件、2830 项通过，`npm.cmd --prefix web run typecheck`、`npm.cmd --prefix web run build -- --configLoader runner` 和 `git diff --check` 通过。Vite 提示主包超过 500 kB。
- 另用临时测试在测试 DOM 挂载 StrictMode 下的 App，模拟兑换失败和健康探测要求登录。两个请求发出时均保留分组，登录页显示口令失效提示和 `baton open`。该项通过，临时文件已清理。当前会话无可连接的浏览器，真实浏览器登录和手机配对按 RFC 留给宿主终审。已自测，待用户验收。
<a id="20261212-215557-windows-regression-perf"></a>
### [20261212-215557-windows-regression-perf] Windows 全量回归并发、排队与时序修复

- 2026-12-12 21:55 PST。用户授权落实《Windows 全量回归优化方案》P0、P1，先测 4、8、14 路并发，再在独立分支施工并完成前后对比。基线为 `v1.3.0`（`4abeebe`）。`vp6` 保留原代码做对照，`vp6opt` 为施工工作树，分支 `codex/windows-regression-perf`。协作代理为 GPT-6.3 Astra High。未获授权合入、发布或重启服务。
- 证据保存在 `C:\Users\A\.codex\visualizations\2026\12\12\01a26bb8-2425-7e22-aa64-53075e0a5f2c\perf-215557`。同机、同提交、同组 14 个模块首次逐档测得 4 路 430.0 秒、8 路 424.4 秒、14 路 443.2 秒。各有 1 个模块超时或失约，14 路尾部与其他进程重叠，完整对照另取样。另一次 8 路有同机全量重叠，792.2 秒，单列为干扰样本。每档关闭重跑以记录首跑结果，不变更全量门禁判定。
- 22:46 PST，控制组原门禁取消路径在模拟 `taskkill` 启动慢 1.25 秒时，两次均在取消后写入完成标记。实际 Windows 子进程另一次未注入延迟，收到取消请求 1,005.8 毫秒后仍写入，见 `cancel-delay-base.json`、`pre-cancellation-events.json`。需要同时处理取消路径和测试同步，保留 1 秒窗口、进程退出与无副作用断言。
- 进展为首轮测量完成，在原代码上继续补齐无干扰对照，施工分支同步落实排队、调度、Git 减量、取消与测试诊断。回退基线为 `4abeebe`。
- 已将 Git 优化单独提交为 `0aa4470`。在一次无写入的检查中复用预置元数据、交接归属目录与已验证的结果提交。保留引用漂移、同名分支、工作树归属、摘要和删除前检查。交接模块仍保留 65 项，19 项不需要 Git 的参数及数据库用例改用独立目录和 SQLite，其余仍用真实 Git。
- `8430868` 增加同一公共 Git 目录的全量排队、直接全量门禁在子进程计时前等待以及 Windows Job 取消。使用同一临时 Git 仓库的两个工作树实测，CLI 与真实门禁命令各启动一次，排队 4.49 秒、执行 0.34 秒，执行预算为 4 秒，回执保留原命令（`queue-e2e.json`）。复杂 shell 包装依赖脚本自身排队，包装命令的计时仍包括等待。Windows 无法使用 Job 时保留原终止工具回退，工具也不可用时只能确认直接子进程的回收。
- `6809285` 为报告中的 10 个模块补全取消握手、线程退出和 SQLite 释放检查及失败诊断，未放宽原限时。修复后注入同一延迟及不注入延迟各 3 次，均无取消后写入，见 `cancel-delay-fixed.json` 和 `cancel-fixed.json`。
- `4f1d06b` 记录每次运行的结构化结果，支持 `--metrics-dir`、`--heavy-jobs`、按最近 5 次全量首跑中位用时排序和完整清单模式延后重型复核。复审修正排队期间模块清单过期、输出伪装计数、带空格的选项、类级夹具失败 ID 缺失。脚本维持最多三次和失败即报、独跑复核、无重试、覆盖清单的原有边界。
- 正逆序各 1 次，每轮 14 个模块 288 项，使用 `--no-retry --keep-going`。4/8/14 路耗时均值依次为 515.7、519.7、528.9 秒，累计首跑失败模块次数为 1、3、4。另有 3 次观测到同机其他运行器，单列保留。见 `concurrency-observed.json` 与 `concurrency-summary.json`。按稳定性选取 4 和 8 路作全量对照。
- 4 路原版全量暴露 `test_non_loopback_bind_is_refused_without_opt_in_and_warns_with_it` 读取本机远程认证设置。使用临时用户目录模拟启用状态复现后，`640313d` 显式传入测试凭据路径。保留拒绝和警告断言，未改本机配置。另发现基线 `tests/test_diagnosis_paths.py:37` 的 f-string 无法在 Python 3.11 编译，前后文件一致，本轮不改无关逻辑。
- 2026-12-13 00:50 PST。原版 `4abeebe` 用 `--keep-going` 跑完整套件，4 路 1,463.867 秒、8 路 1,271.275 秒。两轮各执行 229 模块 3,080 项，13 跳过、0 未跑。首次分别失败 3、4 个模块，最终各有 1 个失败（远程绑定测试的宿主配置干扰），2、3 个 FLAKY。原版间歇采样到其他测试，保留现场结果，未干预其他会话。详见 `baseline-j4`、`baseline-j8`。
- 候选版 16 模块 275 项无重跑通过，另在 Python 3.11.9、3.12.14、3.13.2 各通过 36 项门禁兼容测试，原 15 组命令对照全部符合预期。8 路总并发下，14 模块 288 项、重型上限 4 试验 534.806 秒一次全过，上限 2 试验 752.162 秒且有 1 项失败，后者采样到同机定向测试。两轮各 16,858 次直接 Git 调用，对照原版同样完成且调用数稳定的样本 18,731 次。结合全量基线和试验结果采用 Windows 8 路总并发、4 路重型上限，保留显式参数供不同主机实测。
- 较慢一轮暴露出管道继承夹具尚未发布 PID，门禁就已超时。改成孙进程实际写两个管道、原子发布 PID 再进入测试，设置失败时回收，仍保留两项 4.5 秒总上限、1 秒内部超时和 PID 退出校验。已实测正常及延迟 1.10 秒启动场景。此后对干净候选提交连续全量回归。
- 2026-12-13 01:14 PST，`baa482e` 完整候选（证据 `full-1`）3,108 项，1,401.356 秒，0 失败但 3 个 FLAKY，超过目标。首跑测得 43,426 次直接 Git 调用，原 14 个重型模块覆盖 38.6%。另有 18 个模块各启动 Git 至少 500 次，一度与原名单合计 8 个同时运行。按实测将这些模块纳入冷启动上限，并按同机同平台最近 5 次有度量的完整全量首跑调用数中位数动态补充（`504ef2d`）。
- Windows 本地 HTTP 拒绝响应曾触发 WinError 10053。用临时回环夹具验证后，`70ffea6` 仅合并测试客户端已知小型非分块请求的头和正文，保留真实套接字、请求字节、状态及响应断言，无客户端重发。独立实测两类客户端共 24 次均收到预期拒绝 JSON。服务端行为未改，真实客户端延迟发送正文时的连接中止风险仍在。
- 01:20 至 02:08 PST，`70ffea6` 两轮（`final-1`、`final-2`）各 3,111 项，1,484.037 和 1,413.567 秒，各 1 个 FLAKY。第一轮在助手进程就绪前超时，第二轮普通 CLI 超时后写入。独立进程实测在 1,013 毫秒开始回收，2,648 毫秒仍有写入（`cli-window-before.json`）。将这两轮保留为调优记录，重新验证最终提交。
- 02:16 PST，`7235633` 复用已验证的 Windows Job 处理普通 CLI 的超时、停滞和取消。助手已有 Job 仍由助手拥有，正常返回不终止后台服务。新增父进程与管道先退出、取消时后代仍存活的回归，以及失败降级、句柄回收检查。3 次独立 CLI 对照均无回收后写入（`cli-window-after.json`）。`be6c3fd` 将两个实测有时间敏感性的 CLI 模块纳入重型名额。
- 2026-12-13 03:17 PST。最终代码与测试提交为 `be6c3fd`，含前序调优记录的固定验证提交为 `8465939`。完整回归命令为 `python scripts/run_tests_parallel.py --keep-going --metrics-dir <独立证据目录>`。连续三轮均为 231 模块、3,118 项、13 项跳过、0 首跑失败、0 个 FLAKY、0 未执行、0 缺失记录，重型并发峰值 4、总并发峰值 8。静态核对原有 3,068 个测试方法均保留，新增 38 个。真实运行中原版的 229 个模块全部保留，各模块用例数没有减少。
- 三轮分别耗时 1,173.586、900.378、1,090.377 秒，中位数 18 分 10 秒，比原版 8 路 21 分 11 秒缩短 14.2%，比原版 4 路 24 分 24 秒缩短 25.5%。达到中位数不超过 25 分钟、每轮至多 2 个 FLAKY、单跑占比低于 15% 的目标。原版每档一轮，期间有同机其他测试活动。此前 72 分 45 秒的运行来自较早提交且与另一套全量重叠，未用作直接性能基线。
- 同组 65 项交接测试单独对照 `4abeebe` 和 `0aa4470`，Git 调用 4,873 → 4,032 次，测试类累计 264.3 → 203.3 秒。最终代码重新通过 15 组 Windows 命令对照及 CP936 检查。双工作树排队复验等待 4.48 秒，实际执行 0.35 秒，4 秒门禁预算未被等待消耗。Python 3.11.9、3.12.14 和 3.13.2 各通过 44 项定向兼容测试，全量使用 3.13.2。前端 182 个文件 2,792 项、类型检查及生产构建通过，保留大分块提示，前端文件在后续调优中没有变化。
- 证据目录下的 `Windows回归优化实测.md`、`modules.html`、`comparison.json`、`module-results.csv` 汇总结果，`release-1` 至 `release-3` 含终端记录与逐次 JSONL。已检查报告链接、交互筛选、退出码、测试 ID 和汇总去重，移除临时对照工作树并解除依赖联接，确认主仓库 Vitest 文件未变。
- 已自测，待用户验收。工作树位于 `C:\Users\A\.codex\worktrees\vp6opt\VibeBaton`。其他会话将主分支推进到 `e3fe2f0`，只做 Git 合并模拟，未合入、推送、重启 Studio 或跑真实付费模型。验收可在挂好依赖的干净工作树按 [AGENTS.md](AGENTS.md#验证) 运行完整回归并核对排队、重型峰值和首跑结果。回退以 `4abeebe` 为参照，按上述提交分组撤销，保留其他会话修改。
- 收尾更新日志和索引后，`test_release_collateral` 和 `test_stdlib_only` 共 12 项无重跑通过，见 `closeout.txt`。

<a id="20261213-032030-windows-regression-main"></a>
### [20261213-032030-windows-regression-main] Windows 全量回归优化合入主线

- 2026-12-13 03:20 PST，用户授权将 [Windows 回归优化](#20261212-215557-windows-regression-perf) 合入 `main` 并推送。以远端 `9eb7d43` 为第一父提交合并 `67d569a`，在独立工作树构造候选。发布范围仅限本轮优化，保留主线的 Phase 29.1 立项与助手权限修复。
- 核对 35 个变更文件，包含日志、验证入口、运行器、Git 与进程回收、回归用例。保留主线已有日志及其他会话的文件。候选上以 `--keep-going --no-retry -j 3 --heavy-jobs 2` 复测 14 个相关模块，227 项通过，无跳过、重跑或漏跑。Windows 命令对照 15 组符合预期，CP936 正常。三轮全量结果见优化记录，合并时未另跑全量。证据见同一目录的 `merge-20261213-032030`。
- 已自测，待用户验收。需要回退时以此合并的第一父提交为参照，保留后续未关联的变更。

<a id="20261212-233546-p29-1-run-launch"></a>
### [20261212-233546-p29-1-run-launch] Phase 29.1 发车（overnight，种子引擎谱系路径）与两次人工接手

- **起点**：`9eb7d43`（回退标签 `pre-rfc-p29-1-20261212` 打在 `dc91765`）。从干净的 HEAD 导出更新 `.bootstrap-runner`，80 个源文件与 HEAD 逐一一致（忽略换行符）。
- **发车前检查**：`baton doctor` 七个提供方就绪；规划（`claude_sub:fable@high`）、核心执行（`codex_sub:gpt-6.3-astra@high`）、里程碑评审（`codex_sub:gpt-6.3-astra@xhigh`）、批量（`dsh_opencode:deepseek-v4.1-flash@max`）四个角色各做一次冒烟调用，均正常。
- **做法**：以 `PYTHONPATH=.bootstrap-runner\src` 在 7862 起隐藏窗口 Studio，调 `POST /api/runs/start`（`rfc_path: ".baton/00_RFC.md"`、`mode: "overnight"`、`launch_request_id: "p29-1-desktop-session-20261212-2345"`，默认角色，不带分工表），创建运行 `run-request-f8da77adfec99ebaf634b1623db00e9cc2551595921c357e92b9207af39e76e0`（简称 `9e76e0`），随后关闭 7862。规划出 3 个里程碑、8 个任务（M1 后端 4、M2 启动器 1、M3 前端 3）。
- **过程**（12-12 23:35 到 12-13 03:33）：
  - M1 四个任务一次通过；第一次里程碑门禁失败（一条绑定检查读到了本机真实的远程访问配置，另一个是助手卡片模块在高负载下超时），引擎修复后门禁通过。
  - M1 的里程碑评审连续退回：第一轮 3 项契约偏差，第二轮 3 项（Cookie 解析、开启不是一次写入、畸形口令报 500），两轮修复额度用完，00:59 熔断。
  - **第一次人工接手**（宿主会话，Opus 5.5 XHigh 施工，Fable 5.2 Medium 独立审查）：`6e6e8c9`、`d0261a0`，01:21 用 `POST /api/runs/{id}/handoff {action: return}` 交还。
  - 交还后评审又连续退回三轮，每轮用故障注入找出一个「凭据文件暂时写不进去时状态不一致」的情况，01:57 再次熔断。
  - **第二次人工接手**：不再逐个修，把写盘位置分成「必须成功」和「顺带维护」两类整体处理，并加了一张故障注入测试表（`9c430b6`）；随后 `f794b85`（凭据文件读不出时拒绝启动）、`e2e1600`（对抗性审查的 11 项发现）。02:46 交还，M1 评审一次通过。
  - M2、M3 各被评审退回一次，引擎自动修复后通过。03:33 进入待终审。
- **观察**：里程碑评审每轮只报它当轮复现的那一个问题，引擎每轮只修那一个，同一类问题要好几轮才能收敛，而修复额度只有两轮。两次熔断都是这个原因。整类处理之后一次通过。评审意见分级起了作用：多实例共用凭据目录等项被标成已知限制，没有触发返工。
- 按硬规则运行期间本会话没有往 `main` 提交。别的会话在此期间往 `main` 提交并合入了 `f5d4a59`、`e3fe2f0`、`ceaa5ab`、`0d7dbe4`。

<a id="20261213-042112-p29-1-final-review"></a>
### [20261213-042112-p29-1-final-review] Phase 29.1 桌面会话终审通过，合入本地 main（未推送）

- **目的**：对运行 `9e76e0` 的结果做终审并合入。终审由宿主会话（Fable 5.2 High）做，审查用 Fable 5.2 Medium，修正用 Opus 5.5 XHigh（后端）和 Opus 5.5 Medium（前端）。
- **没有走产品的终审批准**：运行期间 `main` 被别的会话推进，运行分支与它在 `web/src/i18n/messages.ts` 上冲突；产品的批准遇到冲突直接返回 `INTEGRATION_CONFLICT`。改为在独立工作树里开联调分支 `review/p29-1-final`：从运行分支 `b4ba8b2` 出发合并当时的 `main`（`0d7dbe4`），再合入终审修正，最后让 `main` 快进到它。
- **冲突的解决**：只有远程访问的中文文案两处。语气用 `main` 打磨后的版本，本期新增的键保留。`main` 的版本里「本机 127.0.0.1 仍可直接访问」在本期之后不成立，改为「当前浏览器保持登录」。
- **终审修正**（都先写失败的测试再改）：
  - 同一浏览器再次获得桌面会话时替换旧会话；`baton open` 的错误处理（端口上没有 Studio、写不了口令文件、`--app` 回退提示）（`d6eb704`）。
  - 被钉住的子命令列表补上 `open`（`287abec`）。这条测试不在运行的里程碑门禁里，是全量回归发现的。
  - 前端：不再上传设备名；兑换加 5 秒超时；只有 401 才提示「口令已失效」；回环主机名接受尾点；设备计数与「全部吊销」只看手机会话；吊销被拒时给本地化提示并刷新（`964e2d1`）。
  - 浏览器走查发现默认名 `This computer` 与本地化标记重复显示，改为只显示标记（`c90942b`）。
- **验证**（联调分支最终代码）：
  - Python 全量 `python scripts/run_tests_parallel.py --keep-going`，干净工作树、带内存看门狗：234 个模块 3,206 项，1 个模块失败，0 个不稳定。失败的是 `test_guided_api.test_change_labels_match_the_studio_copy`，**不属于本期**：它核对后端 `brainstorm._ITEM_LABELS` 的五个标签出现在 `messages.ts` 里，`main` 的 `e3fe2f0` 改掉了前端这几个词。逐个提交核对过：运行分支 `b4ba8b2` 上通过，`main` 从 `e3fe2f0` 起失败。
  - 前端：183 个文件 2,845 项通过，构建通过。`npm run typecheck` 报 9 个错误，**也不属于本期**：全部在 `main` 的 `f5d4a59` 带来的代码里（`resetPath` 没有进类型声明 7 处，`BottomDock.tsx` 类型收窄 2 处），本期没有新增。
  - 浏览器走查（临时端口、隔离的用户目录，没有碰本机真实的远程访问配置）：打开开关后窗口不掉线；不带 Cookie 的本机请求 401 / 403；另一个主机名下看到登录页与「在这台电脑上使用」；带口令的地址抹掉口令、兑换、进工作台（含设置页路由）；再次打开替换旧会话；同一链接打开两次仍进工作台；限流期间正确口令仍成功；无效口令且没有会话时提示已失效；移除另一条桌面会话；重启后会话仍有效并打印 `baton open` 提示；`baton open` 指向空端口时报错退出；服务端日志里没有口令原文。中英文界面都看过。
  - 没有验证的：真实的反向代理或隧道；`baton ui` 真正拉起浏览器窗口的那一步（走查里用同样的地址手工打开）；非 Windows 系统。
- **合入**：见下面的提交。主工作区里别的会话未提交的文件在合入前按字节备份，`src/vibebaton/cli.py` 和 `web/src/i18n/messages.ts` 两个与本期重叠的文件先暂存、快进后恢复，逐个核对。
- **没有推送**：本地 `main` 上有别的会话的 3 个未推送提交（`f5d4a59`、`e3fe2f0`、`0d7dbe4`），其中合并提交的说明写的是保留本地的 Studio 改动；推送会把它们连同上面两处失败一起发布。等用户决定。
- **运行记录**：运行 `9e76e0` 留在 `READY_FOR_FINAL_GATE`，没有直接改状态库。手工合入后它的结果已经在 `main` 里；之后在产品里点批准会先在 `main` 上跑全部门禁，要等上面两处失败修掉才能通过。
- **自行拍板的决策**：12 项，列在 `.baton/00_RFC.md` 末尾，待用户复核。
- **README**：未更新，等用户确认。

<a id="20261213-072022-p30-onboarding-launch"></a>
### [20261213-072022-p30-onboarding-launch] Phase 30「新手上路」立项

- **目的**：让只有 DeepSeek 官方密钥的人用 DeepSeek Harness（DSH）跑通工作流。用户 2026-12-13 在「新手上路」和「默认模型机制」之间选了先做前者，并定了四件事：以 DSH 为准、没有 DSH 就引导安装；WorkBuddy 留到后面；引导界面要通用，不为某个厂商或工具单开入口，不牺牲现有用户的体验；前置条件既给下载链接也给一键安装。界面文案按用户给的 8 条规则写。
- **改了哪些文件**：`.baton/00_RFC.md` 换成 Phase 30 规范；Phase 29.1 规范归档为 `docs/RFC_STUDIO_WORKBENCH_P29_1.md`；`AGENTS.md`、`docs/RFC_HISTORY.md`、`docs/UPCOMING_PHASES_PLAN.md`（「默认模型机制」顺延为 Phase 31 建议，助手第一批顺延为 Phase 32 建议）。回退标签 `pre-rfc-p30-20261213` 打在 `eecdf74`。
- **立项前的核对与实测**：
  - DSH 0.2.2-rc.5 不带补丁、只给 `DEEPSEEK_API_KEY`，能在临时仓库里写文件，事件格式与 `_parse_dsh_output` 一致。
  - 只覆盖 `agent-default-model` 的补丁能按 `VIBEBATON_MODEL` 选型号和强度：`deepseek-v4-pro@high`、`deepseek-flash@max` 通过，错误的强度报 `UNSUPPORTED_REASONING_EFFORT`，错误的型号报 `INVALID_REQUEST`。
  - DeepSeek 官方接口现在只接受 `deepseek-flash` 和 `deepseek-v4-pro`。npm 上有 `@deepseek-ai/dsh`。
  - WorkBuddy 只查了文档（引擎是 CodeBuddy Code，有无头模式），没有实测，本期不做。
- **决策原因**：
  - 草稿共 6 版，Fable 5.2 Medium 对照代码复核三轮，查出 5、3、2 项阻断。主要的几项：发车时 `_lineup_overrides` 会因新提供方没被角色引用而报 400；「有密钥才可用」要三处同口径；给 DeepSeek 在 L0 到 L2 加推荐条目会改掉两把密钥都有的 DSH 用户的阵容；读本机 DSH 凭据文件会让 66 个测试文件的结果随机器变；确认弹层拿不到当前平台的安装命令。
  - 放弃了「接入 DeepSeek」专用卡（第 1、2 版），改为对工具列表和密钥列表的通用改进。
  - 放弃了让 `dsh_opencode` 一律要求密钥在环境变量或 Studio 里的做法，改为同样认 DSH 凭据文件 `refs` 里登记的密钥名，现有用户不变。
  - 「只有接口密钥也报就绪」「单一提供方提示」「花费预估」「VibeBaton 自身的安装包」不在本期。Python 只给下载链接。
- **验证情况**：规范检查器 100 分（只查结构）。上面列的实测是已验证的。未验证：第 6 版的修订没有再复核；强度表只测了 `high` 和 `max`；一键安装 Node.js 没法在缺它的机器上实测；全新电脑上 DSH 的首次运行。
- **施工方式**：不自举。独立分支与工作树，Opus 5.5 Medium 施工，Fable 5.2 Medium 审查，宿主会话终审。

<a id="20261213-092100-p30-final-review"></a>
### [20261213-092100-p30-final-review] Phase 30「新手上路」终审与验证记录

- **接管与合并基线**：接管 `D:\Projects\VibeBaton-wt-p30`（`feat/p30-onboarding`，含 `2ba3bbf`～`4f4226d` 与 `6531ad0` 计划未知角色名兜底修复），在工作树内无冲突合入最新 `main`（`579d0c6` → 合并提交 `d4ba438`）。
- **已验证**：
  - 合并前全量（`4f4226d`）：Python `python scripts/run_tests_parallel.py --keep-going` 237 个模块 3,285 项（跳过 13，0 未跑），零新增失败，仅 1 处 `main` 继承失败（`test_guided_api.py::BrainstormGuideTests::test_change_labels_match_the_studio_copy`）与 1 处复核通过的 `FLAKY`（`test_wave2_core_t1.py`，复核 26 项全过）；前端 `npm.cmd --prefix web test` 186 个文件 2,894 项通过、`typecheck` 仅余 `main` 继承的 9 处错误、`build -- --configLoader runner` 通过。
  - 合并后复验（`d4ba438`，含 `6531ad0` 与 `main` `579d0c6`）：Python 定向 11 个模块 344 项全部通过（0 失败 0 不稳定：`test_plan_role_normalization.py` 6 项、`test_wave2_core_t1.py` 26 项、`test_dsh_deepseek.py` 53 项、`test_prereq_install.py` 17 项、`test_cli_registry.py` 45 项、`test_workflow_recommend.py` 21 项、`test_workflow_recommend_tiers.py` 13 项、`test_launch_readiness.py` 32 项、`test_web_server.py` 96 项、`test_core.py` 21 项、`test_desktop_app.py` 14 项）；前端 `npm.cmd --prefix web test` 187 个文件 2,901 项通过、构建通过。
  - 干净环境实测（验收 #7）：将 `USERPROFILE`/`HOME` 指向空临时目录（无预存 `~/.dsh`），用 `presets/dsh-headless-deepseek.patch.yml` 与 `VIBEBATON_MODEL=deepseek-flash@max` 实测 `dsh.CMD` 退出码 0，写出测试文件并输出 13 行 JSONL 事件。
  - 隔离端口浏览器走查（`127.0.0.1:17861`，临时空配置目录）：中英文引导第一步零控制台/页面错误；无密钥时 DSH 行显示「缺少密钥」/ `Key missing`（含 `OPENCODE_API_KEY` / `DEEPSEEK_API_KEY`，不计入就绪数）；`DEEPSEEK_API_KEY` 等 6 项密钥均支持行内「设置」编辑。未触碰 7860 端口。
- **未验证**：合并 `d4ba438` 后的 237 模块全量 Python 扫跑（合并前已跑全量，合并后跑了 11 模块定向与前端全量）；浏览器内填完密钥后的端到端 `dsh_deepseek` 发车；缺 Node.js 环境下真实执行 `winget` 一键安装。
- **合入说明**：主工作区 `D:\Projects\VibeBaton` 仍有其他会话的未提交改动（含 `web/src/components/guided/GuidedWorkbench.test.ts` 与 `web/src/i18n/messages.ts` 两个重叠文件），合入主线前需确保不覆盖他处改动。

<a id="20261213-093000-p31-model-defaults-launch"></a>
### [20261213-093000-p31-model-defaults-launch] Phase 31「默认模型机制」立项与合入 Phase 30

- **Phase 30 合入与清理**：在 `D:\Projects\VibeBaton` 备份两处重叠脏文件并做 3 路合并后，将 `main` 快进至 `b52527d`，完整保留他处未提交改动；卸载联接并清理 `D:\Projects\VibeBaton-wt-p30` 与 `feat/p30-onboarding`。
- **Phase 31 立项**：将 Phase 30 规范归档为 `docs/RFC_STUDIO_WORKBENCH_P30.md`，打回退标签 `pre-rfc-p31-20261213`（`b52527d`）；按用户自动推进授权采用草案末尾 10 条推荐取舍，将 `docs/RFC_STUDIO_WORKBENCH_P30_DRAFT.md` 升格为现行 `.baton/00_RFC.md`（Phase 31「默认模型机制」），并同步更新 `AGENTS.md`、`docs/RFC_HISTORY.md`、`docs/UPCOMING_PHASES_PLAN.md`。
- **施工方式**：按用户 2026-12-13 最新决定，使用 VibeBaton 自举运行完成施工（`promote-seed` 从干净 `HEAD` 更新 `.bootstrap-runner` 后发车）。

<a id="20261214-205252-live-model-dock"></a>
### [20261214-205252-live-model-dock] 施工底栏显示运行中的模型

- 2026-12-14 20:52–20:56 PST。按用户五分钟内修复的要求，由宿主在 codex/live-model-dock（8c1fff0）隔离修复当前运行的观察界面，未另启自举或打断 Phase 31。用补丁合入本地 main 工作区，保留已有底栏调整高度等未提交修改。
- web/src/components/guided/BottomDock.tsx、BottomDock.css、BottomDock.test.ts。原列表只认调用开始，新增用例先失败。按后端实时输出的角色、模型、任务、里程碑与运行状态匹配完成事件和重试。活动行置顶，显示运行中、呼吸灯与标签计数。沿用最近 200 条事件的范围。
- 隔离测试 78 项通过。浏览器用模拟快照展开底栏、切换模型调用，确认两条活动行置顶，一条完成行无标记，选中调用后模拟结束，计数和高亮消失、选中保留。合入后 BottomDock、LiveCallOutput、GateActivity 共 94 项通过，git diff --check 和 Vite 构建通过。已校验构建资源并更新本机 web/dist，保留旧资源。类型检查未通过，原始 HEAD 复现门禁分支和 resetPath 等错误，主工作区另有调高测试和设置等报错。未跑全量或真实模型。
- 已自测，待用户验收。刷新本地 Studio 后查看施工底栏。未提交。回退资料在主仓 .git/vb-live-dock-20261214-205252，含原 index.html 与仅本次前端改动的 vb-live-dock-2052.patch，反向应用前先检查冲突。

<a id="20261214-210129-dock-selected"></a>
### [20261214-210129-dock-selected] 运行项选中后保留蓝色
- 2026-12-14 21:01 PST。用户反馈点击后变灰，通用选中色覆盖运行背景。codex/live-model-dock 与本地 main 的 web/src/components/guided/BottomDock.css 增加组合选择器，选中运行项加深蓝底与边框，保留呼吸灯。回退可移除此规则并重建。
- Vite 构建通过，隔离浏览器使用实际样式点击示例行，确认蓝底加深且运行标记保留。未跑真实模型。已自测，待用户验收。

<a id="20261213-105602-p31-m1-gates"></a>
### [20261213-105602-p31-m1-gates] Phase 31 M1 全量门禁修复

- 2026-12-13 10:56 PST，按 M1 返工要求在 `baton/71d30b/ms-m1` 修复三个失败模块。回退参考为修改前的 `abe7212`。
- `src/vibebaton/brainstorm.py` 识别 Studio 当前五个中文标签和「调整为」前缀，保留旧会话的标签和「我想改成」。修复前新文案未更新目标用户。`tests/test_guided_api.py` 验证两种格式都更新指定项、保留待答问题，并按字段核对中英文标签。
- `tests/test_scene_mode_settings.py` 与 `tests/test_scene_mode_api.py` 按现有设置接口核对完整返回值，分别验证显式开启控制台和默认关闭两种情况。
- M1 定向门禁 11 个模块通过（215 项含 4 项跳过），场景设置与接口 6 项、蓝图编辑与文案 2 项通过。沙箱无法写主仓库的 `admission.lock`，全量改在同一提交的独立克隆运行，已逐个核对上述四个文件 SHA-256，挂载共享 `web/node_modules`。
- 独立克隆执行 `python scripts/run_tests_parallel.py --keep-going` 返回 0，2454.788 秒，240 模块、3315 项，跳过 20 项，失败和未运行模块均为 0。原三个失败模块均首跑通过。`test_conflict_resolver_engine.py` 并行合并用例首跑超时，独跑 4 项通过（51.3 秒），门禁标记 1 个 FLAKY。未调整超时或复核规则。
- `git diff --check` 通过。已自测，待用户验收。

<a id="20261213-133013-p31-m1-review"></a>
### [20261213-133013-p31-m1-review] Phase 31 M1 交叉评审身份复核

- 2026-12-13 13:30 PST，在 `baton/71d30b/ms-m1` 按评审意见修复两项阻塞。回退参考为本轮修改前的 `d9a561b`。
- `src/vibebaton/panel.py` 和 `panel_cross_review.py` 配对时核对席位 ID、渠道、型号和强度，沿用确认快照对完整型号或旧式强度后缀的解释。未匹配时按当前目录解析。Claude 订阅别名先映射到规范型号，目标下架后仍能和其他渠道合并。
- `tests/test_panel_cross_review_engine.py` 使用独立的自定义缓存和空默认缓存，记录调度器实际调用。修复前确认 5 次、执行 3 次，修复后执行 5 次，两个型号各复核一次。`tests/test_panel_cross_review.py` 复现了 opus 被单独计数，验证修复后同型号无法互评，并覆盖目录新增完整型号、快照字段变化和旧别名。
- 定向门禁 11 模块、220 项（含 4 项跳过）通过。工作树无法写入主仓库的 `admission.lock`，本地直接克隆遇到 Git 所有者检查。通过 Git bundle 创建同提交独立克隆，核对四个改动文件 SHA-256 并联接共享 `web/node_modules`，已启动全量门禁。
- 14:09 PST，全量 `python scripts/run_tests_parallel.py --keep-going` 返回 0，2330.809 秒，240 模块、3321 项（含 21 项跳过），0 失败、0 未运行。交叉评审引擎 16 项通过。`test_conflict_resolver_engine.py` 并行合并用例首跑超时，独跑 4 项通过（45.3 秒），标记 1 个 FLAKY。`git diff --check` 通过。未调用真实模型。已自测，待用户验收。

<a id="20261213-145427-p31-m1-presets"></a>
### [20261213-145427-p31-m1-presets] Phase 31 M1 外部预设保留目录外型号

- 2026-12-13 14:54 PST，按 L1 评审修复 `baton/71d30b/ms-m1`，回退参考为修改前的 `05eb0e7`。
- `src/vibebaton/presets.py` 删除全局型号豁免表，仅产品资源目录 `presets/` 直属文件可解析已下架的代表型号。`src/vibebaton/model_catalog.py` 对缺少提供方清单的同步条目禁用自动回退。
- `tests/test_model_lines.py` 新增两项测试，修复前均失败。外部同名副本的 Astra 从 6.2 xhigh 被改为 6.4 high，缺少清单的同步条目可自动采用。修复后按路径和自定义目录加载均保留 Astra，仍升级目录中的 Sol。另用校验通过的外部预设复核评审样例，清单含 6.4 Terra 时完整保留 `gpt-6.1-terra@max`。
- M1 定向门禁 11 模块、222 项通过（含 4 项跳过）。原工作树无权写主仓库 `admission.lock`，用 Git bundle 创建同提交独立克隆，核对三个改动文件的 SHA-256 并联接共享前端依赖。全量门禁进行中。
- M3 集成时核对 `web/src/components/guided/GuidedSetupStep.tsx` 的 `rawRoleSpec` 同档回退对公开行情条目的筛选。本轮仅改 M1 后端。
- 15:33 PST，全量 `python scripts/run_tests_parallel.py --keep-going` 返回 0，2362.864 秒，240 模块、3323 项（含 21 项跳过），0 失败、0 未运行。`test_conflict_resolver_engine.py` 并行首跑超时，独跑 4 项通过（47.1 秒），标记 1 个 FLAKY。证据见 `%TEMP%/vb-m1-71d30b-1454/full.log`。`git diff --check` 通过。已自测，待用户验收。

<a id="20261214-055227-p31-m2-review"></a>
### [20261214-055227-p31-m2-review] Phase 31 M2 发车升级事件、混合选择与设置写入

- 2026-12-14 05:52 PST，按 M2 评审修复六项阻断问题及两条建议。分支 `baton/71d30b/ms-m2`，修改前基线 `7d4193d`。
- `src/vibebaton/engine.py` 的共享检查覆盖 Git 运行以及 `cli.py`、`mcp_server.py`、`web_server.py` 的非 Git 创建路径，使用实际会审方案。没有同步文件时仍读取本地目录。doctor 使用同一目录和分组函数，恢复提供方检查退出码。
- `studio_settings.py` 仅在文件不存在时初始化，关闭提醒整批原子写入。读取或解析失败时接口返回 500，保留原文件。`docs/guided2/session_contract.md` 明确项目请求只提交含备用位置的选中指纹，场景和专家的选择保留到后续步骤。
- `tests/test_model_upgrades_api.py` 改用运行时支持的备用表项。修复前 8 项断言失败（含子测试），证据见 `%TEMP%/m2red.log`。混合选择经筛选可写入，重复提交返回 400。首轮定向 315 项通过，随后加强自动组队、恢复阵容和跨入口指纹检查。
- 当前工作树运行全量命令时，沙箱拒绝写入主仓库的 `admission.lock`。将 1117 个跟踪文件复制到 `%TEMP%/m2-477cabda`，逐文件比对字节，联接共享前端依赖，使用脚本支持的源码导出目录锁运行全量。验证中。
- 06:38 PST，最终定向门禁 9 模块、315 项通过。全量 241 模块、3348 项（含 21 项跳过），耗时 2503.883 秒，退出码 0，无失败或未运行模块。`test_conflict_resolver_engine.py` 并行首跑超过 30 秒限制，独跑 4 项通过（46.2 秒），标记 FLAKY。证据见 `%TEMP%/m2final.log` 和 `%TEMP%/m2export.log`。已解除临时联接，策略阻止递归清理源码副本。`git diff --check` 通过。使用模拟守护进程和提供方，未调用真实模型。已自测，待用户验收。

<a id="20261214-070428-p31-m2-toml"></a>
### [20261214-070428-p31-m2-toml] Phase 31 M2 父表、三引号备用与 Claude 旧型号升级

- 2026-12-14 07:04 PST，按 M2 评审修复三项阻断问题。分支 `baton/71d30b/ms-m2`，修改前基线 `0d0b986`。
- `web_server.py` 跳过空的角色父表，复用 TOML 字符串结束位置判断，整段替换三引号备用值。`model_catalog.py`、`web_server.py` 和 `engine.py` 按角色解析结果查找后继与分组，保留原规格用于定位。
- `tests/test_model_upgrades_api.py` 修复前复现 11 个子测试失败，见 `%TEMP%/m2red-0d0b986.log`。补齐同指纹的 micro_orchestrator 主型号预期后，定向门禁 9 模块 317 项通过，见 `%TEMP%/m2target-0d0b986.log`。
- 沙箱拒绝写入主仓库的 `admission.lock`。核对导出目录 `%TEMP%/m2-0d0b986-r1` 中 1117 个跟踪文件与工作树内容逐字节一致，联接前端依赖，运行 `python scripts/run_tests_parallel.py --keep-going`。全量验证中。
- 07:49 PST，全量 241 模块、3350 项（含 21 项跳过），2559.083 秒，退出码 0。冲突解决模块 `test_conflict_resolver_engine.py` 并行首跑超时，独跑 4 项通过，标记 FLAKY。详见 `%TEMP%/m2full-0d0b986.log`。临时依赖联接已解除，策略阻止递归删除源码副本。`git diff --check` 通过。发车测试使用隔离样本与模拟守护进程，未调用真实模型。已自测，待用户验收。

<a id="20261214-090112-p31-m2-dotted"></a>
### [20261214-090112-p31-m2-dotted] Phase 31 M2 点分角色键升级

- 2026-12-14 09:01 PST，按 L1 复审意见修复项目型号升级。分支 `baton/71d30b/ms-m2`，回退参考为本轮修改前的 `2a22903`。
- `src/vibebaton/web_server.py` 合并表头和赋值键路径，供备用数组提取和定点替换共用。保留表数组拒写、结构校验和原子替换。
- `tests/test_model_upgrades_api.py` 用父表、根级及带引号和空格的点分键复现三次 HTTP 400（`%TEMP%/m2dotted-2a22903.log`）。修复后三种写法均返回 200，全文核对主备同时升级、注释和未选字段保留。
- 沙箱拒绝写入公共 Git 目录的 `admission.lock`（`%TEMP%/m2full-2a22903.log`）。09:03 在 `%TEMP%/m2-2a22903-dotted` 逐字节核对 1117 个跟踪文件，联接前端依赖后启动全量门禁。验证中。
- 09:49 PST，两道门禁退出码均为 0。工作树定向 9 模块 320 项通过（`%TEMP%/m2target-2a22903.log`）。副本全量 241 模块 3353 项，跳过 21 项，耗时 2769.550 秒（`%TEMP%/m2exportfull-2a22903.log`）。`test_conflict_resolver_engine.py` 并行首跑 3 项超时，独跑 4 项全过，记 FLAKY。临时依赖联接已解除，策略阻止递归清理副本。`git diff --check` 通过。已自测，待用户验收。

### [20261214-180656-p31-m3-gates] Phase 31 M3 首次确认与设置回归

- 2026-12-14 18:06 PST，分支 `baton/71d30b/ms-m3`，回退参考 `de45768`。复现 4 文件 5 项失败（`%TEMP%/m3before71.log`）。独立 GuidedSetupStep 恢复保存上次阵容，Workbench 仍由接受推荐或发车负责保存。
- workbenchReadiness 覆盖首次暂停、点击主操作后单次保存并进入蓝图。设置测试显式提供已配置阵容，隔离型号查询，继续检查开关写入、草稿保留和审批请求。类型检查另发现 BottomDock 重复条件、resetPath 类型缺失和两处测试签名错误，均已修正。
- 定向 57 项、前端全量 195 文件 3000 项、类型检查、生产构建和 git diff --check 通过。构建提示部分分块超过 500 kB。日志在 `%TEMP%/71m3{target,web2,types2,build2}.log`。交互由 React 挂载测试验证，未做真实桌面验收。
- 原工作树无权写共享 Git 目录的 admission.lock。18:04 在 `%TEMP%/vb71m3-regression-de45768` 独立克隆并联接依赖后运行 Python 全量，期间同步了后续前端类型和测试修正，18:06 核对 1125 个跟踪文件内容一致。验证中，见 `%TEMP%/71m3pyrun.log`。
- 18:42 PST，首轮仅 test_desktop_app 因真实用户目录的登录锁拒写而失败。将 USERPROFILE 和 HOME 指向临时目录后，定向 14 项通过，副本全量 241 模块 3357 项，跳过 21 项，0 失败、0 不稳定，退出码 0（`%TEMP%/71m3isolated.log`）。自动策略阻止递归清理临时副本和用户目录，已解除临时依赖联接。已自测，待用户验收。

### [20261214-191023-p31-m3-remediation] Phase 31 M3 发车确认复审修复

- 2026-12-14 19:10 PST，分支 `baton/71d30b/ms-m3`，基线 `c5e33ac`。按 M3 复审修复五项阻断。修改前 React 挂载测试五项失败，见 `%TEMP%/m3red2.log`。
- GuidedBrainstormStep 在首次判定期间拦截未手改、无重放的发车，读取失败放行。重新规划沿用父运行并关闭升级入口。普通刷新按场景、用途、位置和原规格保留选择，变更该位置或关闭场景时丢弃旧选择。
- web_server 为场景响应增加 saved_table。GuidedLaunchBar 依据 adjustments 将选中位置映射回原表，保留未就绪提供方和未选强度。选中格已改变或存在调整却缺少原表时停止保存。阵容显示和 last_used 复用 GuidedSetupStep 的匹配函数，按专家 ID、提供方和完整规格核对保存的专家。
- 移除 client.modelUpgrades.test.ts 的重复导入。首次全量发现 crossReviewFlow 和 guidedLoop 的设置替身未报告首次判定，14 项发车测试阻塞，现由替身报告已配置。补齐重新规划测试的 RevisionResult 字段。修正后定向 44 项通过。
- 19:12 PST 在 `%TEMP%/m3reg71c5e33ac` 独立克隆联接 web/node_modules，隔离 USERPROFILE、HOME 后运行 Python 全量，期间同步前端修改。验证中。浏览器连接列表为空，交互验证使用 React 挂载和模拟接口。
- 19:27 PST，补测锁定确认卡和只保存角色的命名阵容。四项前端门禁重跑通过，定向 46 项，全量 195 文件 2988 项，类型检查和生产构建退出码均为 0。构建提示部分分块超过 500 kB。见 `%TEMP%/m3final71{0,1,2,3}.log`。
- Python 全量结束前核对副本 1125 个跟踪文件，统一换行后与工作树一致。241 个模块共 3357 项，跳过 21 项，0 失败，退出码 0，见 `%TEMP%/m3python71.log`。git diff --check 通过。已自测，待用户验收。未做真实浏览器或实际运行发车验收。
- 已解除临时副本的依赖联接并确认工作树依赖仍可用。自动策略拒绝递归删除，保留 `%TEMP%/m3reg71c5e33ac` 和 `%TEMP%/m3home71c5e33ac`。

### [20261214-201131-p31-m3-async] M3 更换期间的绑定建议与手工发车后的首次状态

- 2026-12-14 20:11 PST，在 `baton/71d30b/ms-m3` 基线 `b410933` 修复 L1 两项阻断。挂载测试复现绑定建议提前解锁确认按钮、手工阵容保存后重新展开就绪面板仍显示推荐卡。首轮另有一处测试差异，清除覆盖时会话补丁保留 null，保存请求省略该键，现分别断言。见 `%TEMP%/m3sol31red.log`。
- GuidedLaunchBar 用升级查询字段、工作区和场景状态决定组件身份。GuidedLaunchBar.upgrades.test 改用实际型号变化验证迟到查询作废，并检查正文变化不重复查询。GuidedBrainstormStep 在 last_used 保存成功后通知 GuidedWorkbench，保存失败保持原状态。GuidedWorkbench.phase31.test 覆盖场景写入与绑定交错、最终发车载荷和手工配置保存成功与失败。
- 20:15 PST，定向 50 项、前端全量 195 文件 2993 项、类型检查和生产构建通过，构建提示部分分块超过 500 kB。Python 全量验证中。
- 20:27 PST，隔离 HOME 和 USERPROFILE 的独立副本完成 Python 全量。241 模块共 3357 项，跳过 21 项，0 失败、0 不稳定。运行期间同步注释与日志，核对 1125 个跟踪文件统一换行后内容一致。五项门禁退出码均为 0，见 `%TEMP%/m3sol31{target2,web,type2,build,python}.log`。已解除依赖联接，策略阻止递归清理，保留 `%TEMP%/m3sol31-b410933` 和 `%TEMP%/m3sol31-home-b410933`。交互使用 React 挂载和模拟接口，未实际发车。已自测，待用户验收。

### [20261214-205230-p31-m3-reopen] M3 确认卡重开与手工阵容

- 2026-12-14 20:52 PST，分支 baton/71d30b/ms-m3，基线 685d4aa。按 L1 复审处理三项阻断。GuidedWorkbench.phase31.test.tsx 新增或扩展的挂载检查在修改前有 5 项失败，见 %TEMP%/m3fix685red.log。
- GuidedLaunchBar 更换期间禁用返回、场景调整及阵容编辑。GuidedWorkbench 记录成功关闭与失败的指纹，确认卡重开后仍能过滤旧结果、显示失败及更高版本。GuidedSetupStep 读取蓝图手工状态，完成就绪检查时保留手工阵容。回归检查涵盖保存与发车载荷一致性。
- npm.ps1 受执行策略限制，改用 npm.cmd。定向 52 项、类型检查与构建通过，Vite 提示部分分块超过 500 kB。通过 Git bundle 建立独立副本，隔离 HOME 和 USERPROFILE，联接 web/node_modules 运行 Python 门禁。
- 21:43 PST，前端全量 195 文件 2995 项通过。Python 副本 1125 个跟踪文件统一换行后与工作树一致。241 模块 3357 项，跳过 21 项，0 失败。test_conflict_resolver_engine 并行时 3 项超出 30 秒，原时限独跑 4 项通过，记 1 个 FLAKY。五项门禁退出码均为 0，见 %TEMP%/m3fix685{target2,web,type,build,python}.log。交互通过 React 挂载和模拟接口验证，未实际发车。已自测，待用户验收。
- 已解除临时依赖联接并确认工作树依赖仍可用。自动审批策略阻止递归清理，保留 %TEMP%/m3fix685repo 和 %TEMP%/m3fix685home。

## 20261214-234103-p31-m3-viewport

- 2026-12-14 23:41 PST，分支 baton/71d30b/ms-m3，回退参考 9a09531。按 M3 复审修复两项阻断。修复前定向回归两项失败，移动视图保存后再次发车仍提交 gpt-6.2-sol@high，英文提醒包含非 ASCII 分隔符。见 %TEMP%/m3viewport-red2.log。
- GuidedBrainstormStep 将场景保存回调直接传给 GuidedLaunchBar。PUT 成功时先通知 App，再检查蓝图是否仍有效，避免对已卸载会话应用阵容。型号、强度与价格使用同一组本地化分隔符。
- GuidedWorkbench.phase31.test.tsx 挂载 App，模拟延迟 PUT 和 1280 → 390 → 1280 窗口切换，核对 startRun 的场景型号为 gpt-6.3-sol@medium。GuidedLaunchBar.upgrades.test.tsx 检查完整英文提醒的可打印 ASCII 字符。使用模拟接口，未实际发车。
- 定向 54 项、前端全量 195 文件 2998 项、类型检查及构建通过。Vite 提示分块超过 500 kB。见 %TEMP%/m3viewport-{target,web,type,build}.log。Python 全量在隔离 HOME 和 USERPROFILE 的临时 Git 副本中运行，副本验证快照 d0c04ee，仅用于测试。
- 2026-12-15 00:32 PST，Python 门禁退出码 0。启动前核对 1125 个跟踪文件，统一换行后内容一致。241 模块共 3357 项，跳过 21 项，0 失败。test_wave1_engine_git_db 与 test_conflict_resolver_engine 并行首跑失败，原时限独立复核各 12、4 项通过，记 2 个 FLAKY。见 %TEMP%/m3viewport-python.log。已解除 %TEMP%/m3viewport-9a09531/repo 的依赖联接。已自测，待用户验收。

## 20261215-013650-p31-m3-seats

- 2026-12-15 01:36 PST，分支 baton/71d30b/ms-m3，回退参考 8f0edf4。按 M3 复审修正首次推荐与交叉评审的升级查询。修复前 GuidedSetupStep.test.ts 复现未获提供方确认的 gpt-6.5-astra 进入推荐，crossReviewFlow.test.ts 复现重新确认 A/B/D 后仍查询 A/B/C。证据见 %TEMP%/m3r8f0/red.log、red3.log。
- GuidedSetupStep 在自动推荐时按当前提供方过滤同步型号，保留手选目录。GuidedBrainstormStep 将原始请求交给 GuidedLaunchBar，查询和更换共用确认卡按席位还原的专家。测试覆盖公开行情、其他提供方确认、当前提供方确认，以及更换第一席后保留 B/D 并重新确认。使用模拟接口，未实际发车。
- 指定前端定向 54 项、全量 195 文件 3000 项、类型检查和构建通过。Vite 提示部分分块超过 500 kB。证据见 %TEMP%/m3r8f0/{target,full,type2,build}.log。
- 当前工作树无权写共享 admission.lock，按已有流程在 %TEMP%/m3r8f0/repo 的干净 Git 副本运行 Python 全量，隔离 HOME 和 USERPROFILE。测试快照 4f25c0c 仅在副本内，追加本记录前比对 1125 个跟踪文件，统一换行后全部一致。状态为验证中。
- 02:27 PST，Python 门禁退出码 0，241 模块共 3357 项，跳过 21 项，0 失败。test_conflict_resolver_engine 并行超时，原时限独立复核 4 项通过，记 1 个 FLAKY。详见 %TEMP%/m3r8f0/python.log。已解除副本的依赖联接，工作树依赖保留。已自测，待用户验收。

## 20261215-042751-p31-m3-retry

- 2026-12-15 04:27 PST，分支 baton/71d30b/ms-m3，回退参考 85caaf5。按 M3 复审修复场景保存失败后的重试。GuidedLaunchBar.upgrades.test.tsx 在原卡连续点击两次，修复前项目接口调用 2 次，预期 1 次。
- GuidedLaunchBar.tsx 在当前提醒中记录项目接口返回的 changed 指纹，过滤已写入的备用槽位，保留同一型号的角色、专家和场景。回归用例验证首次失败时会话未变，原卡重试只重写场景，成功后更新会话一次。使用模拟接口，未实际发车。
- 定向 58 项、类型检查和构建通过，Vite 提示部分分块超过 500 kB。共享 admission.lock 写入受限，在 %TEMP%/m3retry85ca/repo 的干净 Git 副本执行 Python 全量，隔离 HOME 和 USERPROFILE。副本快照 73dc0a5 在追加日志前逐字节比对 1125 个跟踪文件一致。证据在 %TEMP%/m3retry85ca/ 下的 red、target、type、build、full、pywork 和 python 日志。全量验证中。
- 05:21 PST，前端全量 195 文件 3004 项通过。Python 门禁退出码 0，241 模块共 3357 项，跳过 21 项，0 失败。test_conflict_resolver_engine 并行超时，原时限独立复核 4 项通过，记 1 个 FLAKY。已解除副本的依赖联接，保留工作树联接。已自测，待用户验收。

## 20261215-131411-p31-m3-catalog

- 2026-12-15 13:14 PST，分支 baton/71d30b/ms-m3，回退参考 80324cf。按 M3 复审修复页面刷新先于确认卡完成时的目录同步。保留已有后端席位和备用处理。
- GuidedWorkbench.phase31.test.tsx 新增 started=false、refreshing=false 的挂载用例。修复前升级返回编辑器时强度仍可选。首次修复后提醒重挂载触发重复读取，合并同一目录的在途请求后通过。
- GuidedLaunchBar.tsx 按提供方和型号检查角色及专家的后继，缺失时异步补读目录并同步给蓝图。返回编辑器后继续接收结果。目录缺失期间保留已规范化的规格，禁用该后继的强度选择，正常发车不等待补读。
- 定向门禁 61 项通过。测试核对两个选择器只提供 low、medium、high，编辑专家后模拟发车保留 gpt-6.3-sol@medium。未实际发车，浏览器走查按 RFC 由宿主终审。证据在 %TEMP%/m3sol1313/，Python 使用独立 Git 副本 repo（临时快照 60c6248），隔离 HOME 与 USERPROFILE，追加本记录前已逐字节核对 1125 个跟踪文件。
- 14:07 PST，类型检查、构建及前端全量（195 文件、3009 项）通过，Vite 提示部分分块超过 500 kB。Python 门禁退出码 0，241 模块、3358 项，跳过 21 项，0 失败。test_conflict_resolver_engine 并行首跑 3 项超时，原时限独立复核通过，记 1 个 FLAKY。已自测，待用户验收。

## 20261215-155300-p31-final-review

- 2026-12-15 15:53 PST，宿主接管完成 Phase 31「默认模型机制」（`run-request-a2c85ede7330c3f89df0808077f2281270626a7c1dcbc706c39ac0331f71d30b`）L0 终审与收尾：在独立干净工作树 `D:\Projects\VibeBaton-wt-p31-final`（分支 `review/p31-final`）合入 `main`（`7e34a34`，解决 `model_catalog.py`、`studio_settings.py`、`web_server.py` 3 处冲突，提交 `b400669`）。按用户「不要再打回了」指令终止 M3 反复打回空转，由宿主直接补齐 `GuidedLaunchBar.tsx` `syncMissingTargets`（`syncedCatalog` 去重同步已存在后继强度收窄的目录）及 `GuidedWorkbench.phase31.test.tsx` 回归（`254f12d`，定向 3 文件 62 项全过），并修复合入 `main`（`10ab225`）后暴露的 `_merge_opencode_catalog_models` 缺少 `infer_family` 定义及 `provider_listed` 键问题（`b3fe1af`）。
- 验证门禁（独立工作树 `D:\Projects\VibeBaton-wt-p31-final`）：
  - `npm.cmd --prefix web run typecheck` 退出码 0；`npm.cmd --prefix web run build -- --configLoader runner` 退出码 0（1957 modules）。
  - `npm.cmd --prefix web test`：193 文件 / 3015 项通过；4 文件 / 5 项失败均源自合入的 `main`（`7e34a34`）既有 OpenCode/Assistant 改动（`tokensContract.test.ts`、`movedControlsInventory.test.ts`、`assistant/api.test.ts`、`assistant/strings.test.ts`），Phase 31 相关测试全过。
  - 隔离 `HOME` / `USERPROFILE` 运行 `python scripts/run_tests_parallel.py --keep-going`：244 模块 / 3404 项（1927.776s），242 模块通过（`test_conflict_resolver_engine.py` 并行超时后独跑复核通过，记 1 FLAKY；skipped=14，not run=0）；仅 2 模块失败且源自 `main`（`10ab225` / `c974ec8`）既有 Assistant 改动（`test_assistant_transport_probe_integration.py`、`test_assistant_actions_parity.py`），Phase 31 未改该 2 文件且自身零失败。
- 独立临时端口浏览器走查（随机端口 `49213`/`59790`/`56921`，完全隔离 `HOME`/`USERPROFILE`，未触碰 7860 端口及 `~/.vibebaton/remote_auth.json`）：验证 EN/ZH 首次使用推荐卡不自动前进、「使用推荐阵容」写入 `last_used` 后直接发车（`201`）、「我自己配置」未改禁发与改 1 角色解锁发车（`201`）、设置页 `last_used` 为空禁用自动组队开关与「角色与模型」被动升级提示点击仅改下拉不自动保存、发车确认卡单主按钮及「有更新的型号」四动作（`这次不换`+重载复现、`逐个选择`、`不再提醒` 写入 `studio_settings.json`、`全部更换` 经 `POST /api/config/role-models` 写回替换 `baton.toml` `bulk_worker` 内联 `fallback` 为 `codex_sub:gpt-6.3-sol@medium` 且保留 `# preserve comment on upgrade` 注释）；全程 0 console errors、0 page errors。
- 按用户授权完成 L0 终审结单并准备快进合入 `main`。

<a id="20261215-094348-assistant-redesign"></a>
### [20261215-094348-assistant-redesign] Studio 助手重构与用量遥测

- 2026-12-15 09:43 PST 开始。用户指定按 assistant_redesign_proposal.md 及配套交互定稿直接派高性价比子 Agent 实施。三位 GPT-6.2 Sol 分工后端计量和压缩、前端状态与浮层、对话和输入区，宿主集成模型选择、配额、布局和验证。沿用 Phase 31 的现行 RFC 与运行目录。
- 隔离分支 codex/assistant-redesign-1215，基于 7e34a34。用主工作区当时的源码、测试和文档改动作兼容基线，保留原有文件，独立索引记录基线树 b85886755f9d92b8257ec69f85c112c1533d640f。未带入本机 .baton/baton.toml。验证日志位于本机工作树父目录 vb-assistant-1215。
- 助手 SSE 沿用 done，保留 usage，区分当前请求上下文与累计计费用量。通过实时会话遥测、手动压缩和配额路由提供数据。压缩归档保留在会话内，读用量时只返回计数。OpenCode Go 使用官方三档时间窗口，其他渠道按真实可读值显示。收到助手专属的重试等待时间时，工作流调度不受影响。工具栏限于已通过探测的 API 模型及就绪的只读 CLI，选择时保存助手设置，保留用户自定义上下文上限。
- 首测 controls-red.log 记录三个路由缺失，resize-red.log 复现系统减少动态效果未生效。首次联调 root1.log 有两个过时断言，更新了无障碍名称及 inert 焦点模拟。root2.log 的 51 项通过，controls2.log 的 18 项通过。第一次实际拖动命中消息列表，已修正层级。状态为进行中，等待完整回归、视觉复核与增量合入检查。
- 10:38 PST 进展。真实 Edge 应用窗口按 480、360、320px 拖动，隔离回环模型完成两轮收发，手动压缩从 76% 到 72%，最新回复保持正常亮度。切换 8K 窗口重算为 91%，出现冷却并禁发，快捷切回 10K 后恢复。只关闭本轮测试窗口。内置浏览器在 320、360、480px、中文/英文及深浅主题走查，实测 Tab 填入草稿、Escape 回焦、临时态通用推荐、费用折叠、倒计时。系统输入法预编辑接口不支持，组字态通过自动化事件测试覆盖。视觉证据在本轮本机 visualizations 目录，图片取自测试数据。
- 以用户指定 HTML 的 After 为黑色中文样式基准，保留用户认可的聚焦态暗色可见度增强。定稿的色值由宿主提供，按 Studio 主题语义映射。实测模型菜单宽 320px、思考菜单宽 260px、高 169.33px，Context 宽 356px、高 374px，均与同环境定稿一致。Phase 15 样式门禁对定稿使用的半格间距和光标改为按选择器和属性核对精确值，其余保持原 4px 栅格。补齐实际运行状态、归档位置、跨模型阈值、实时用量分项换算与预览动效偏好。
- 自动化。初次后端定向回归 py-target.log 共 50 模块 557 项，跳过 1、4 模块经重跑或修复通过。工具定义占用侵入显式历史预算导致提前丢弃早期消息，现已区分目录完整窗口和显式历史预算。同步工具清单精确断言到 c974ec8 已增加的 10 个只读工具。前端 web-target-5.log 为 27 文件 387 项全过，build5.log 构建通过。vitest-final.log 全站 2961 项有 5 项失败，baseline-vitest.log 在本轮之前的同一源树中复现，涉及引导启动载荷、设置凭据输入框与既有非助手字号。type-final.log 与 type-b3.log 同为 19 条既有错误，输出逐行相同。未将这些问题计为通过。
- 全量。独立验证仓库仅用于制作本地干净测试快照，未提交到项目分支。首轮回归虽隔离 DSH 仍继承本机 Studio 配置，Web 服务的探测数与远程登录用例受影响。面板测试意外选到 opencode_http，失败后停止该轮调度，日志不足以确认真实调用或费用。测试材料为临时计算器示例。空白用户目录下 test_web_server 96 项全部通过。第二次全量使用最终代码快照 3d1798f，运行前确认用户目录和凭据隔离，外部代理仅指向无服务的回环地址，仅本地回环直连。已按主仓锁在 Phase 31 任务之后排队。当前为进行中。
- 12:40 PST 收尾。更正前述验证快照，排队期间仅调整浅色空舞台可见度及设计文档、施工记录。正式回归使用独立测试仓库的干净快照 8603f61，工作树为 vb-gate-1215/VibeBaton。项目分支仍为 codex/assistant-redesign-1215，项目 HEAD 为 7e34a34。最终前端构建 build-final.log 通过，有既有大分块提示。实测 8 行中文输入高度 120px、内容高 172px，滚动可用且滚动条隐藏。浏览器模拟系统减少动态效果，空舞台 11 个动画全部停止，恢复系统设置后重新播放。
- 空白用户目录、无模型凭据、仅允许回环直连的测试进程在 11:04 取得仓库回归锁。python scripts/run_tests_parallel.py --keep-going --metrics-dir 运行 5694.845 秒，244 个模块共 3374 项，14 跳过，未执行 0，7 个模块复核通过，3 个失败模块共 4 条断言。50 个助手、价格和协议相关模块共 557 项，其中 556 通过、1 跳过。首轮失败的助手动作模块独跑 9 项通过。原始汇总位于工作树父目录 full-isolated.log 与 final-metrics/336661c4c40e42f3948da889712062fc.jsonl。测试中可能出现临时路径或模拟数据，不对外发原始日志。
- 用改动前兼容基线复现 Python 四条失败。test_scene_mode_api 与 test_scene_mode_settings 遗漏启动器的 show_console_on_launch 默认字段。test_guided_api 仍查找旧中文标签，并要求 CLI 扫描结果不含新增的 provider_display_names。复现证据为 baseline-scene2.log、baseline-settings.log、baseline-guided2.log。早期基线复现缺示例配置，补齐后按运行器设置隔离 Git 配置再核实。全站前端 vitest-final.log 为 191 个文件 2961 项，2956 通过，5 个基线失败逐条核对一致。未扩大范围修改上述场景模式、引导页、OpenCode 设置、底栏或凭据检查。
- 助手改动已自测，待用户验收。合入受零失败门禁阻塞。未替主工作区提交，也未重启主 Studio 或干预 Phase 31。以工作树父目录 assistant.patch 保留相对本轮兼容基线的独立差异，应用前检查冲突。若已应用且文件未漂移，可对相同补丁先做反向检查再撤回。模板和界面测试服务已经关闭。自动审批以策略限制拒绝批量递归清理本机测试目录，保留了隔离环境与验证材料，均在主工作区之外。

<a id="20261215-162843-assistant-integration"></a>
### [20261215-162843-assistant-integration] 助手合入前修复与 Studio 更新

- 2026-12-15 16:28 PST。用户授权继续派高性价比子 Agent，解决上轮遗留测试与类型错误，全部通过后合入主工作区，保留其他会话修改。Phase 31 此时已合入 6185cf0，Phase 32 在另一工作树运行。以 codex/assistant-pass-1215 隔离分支叠加主工作区当时的 81 个源码、测试、预设和文档差异，再应用 20261215-094348-assistant-redesign 的助手增量。两份日志按记录 ID 接续，保留 Phase 31 记录。未带入本机 .baton/baton.toml。
- 三位 GPT-6.2 Sol 子 Agent 负责 Python 契约、引导发车与底栏、设置页。宿主负责渠道字段、集成、回归与发布验证。先检查了桌面快捷方式指向的 D 盘主工作区和端口 7860，未发现运行中的 Studio。对比原有失败后，确认启动器的设置项和中文问答等三项已由 Phase 31 修复。当前基线的测试和类型结果保存在本机工作树父目录 vb-assistant-pass 的 current-vitest.log、current-type.log。
- 第一阶段。CLI 扫描测试精确检查提供方名称映射，场景模式及引导接口定向 108 项通过。发车前保存确认时的语言，切换语言再重试仍保持请求完整，旧快照保留原来没有语言字段的形状。引导页定向 340 项通过。补齐项目默认值的 channel 声明。
- 16:32 PST，Python 在独立测试仓库的干净快照 16dd873 启动，沿用主仓全量队列。凭据、HOME、USERPROFILE、应用数据目录及 DSH 配置均已隔离，外部 HTTP 代理指向本机未使用端口，回环测试保持直连。状态为进行中。
- 17:26 PST，合入前门禁。OpenCode 设置复用 CredentialSettings 中唯一的只写编辑器，保留编辑、清除、脱敏和环境变量只读，变更后丢弃旧账号的模型与用量响应，再刷新。独立挂载只有注入凭据客户端才启用编辑入口。底栏运行标记沿用原视觉，测试使用实际测试文档的样式类型。隔离预览实测 OpenCode 一条凭据行，点开是空白密码框且关闭自动填充，取消后输入消失。未填入密钥，模拟环境禁用外网，远端模型清单未同步。
- 真实源树参考为 6185cf0 加主工作区未提交改动和上轮助手增量。Python 干净验证快照 16dd873，前端最终快照 104363e。两者的 Python 源码、测试、预设和引导文案一致，差异仅设置页、前端测试和日志。Python 全量 246 模块、3434 项、14 跳过、0 失败、0 未执行，耗时 3224.049 秒。test_final_gate_background 首跑有一个进程回收超时，原样独跑 41 项通过，记 1 个 FLAKY。前端 199 文件、3072 项全过，npm.cmd run typecheck 与 npm.cmd run build -- --configLoader runner 均返回 0，构建保留大分块警告。证据为 vb-assistant-pass 下 py-all.log、metrics/7bfceec593c6415e957775dc5a22853f.jsonl、web-full.log、web-type.log 和 web-build.log。
- 17:27 PST 完成增量合入。仅在全部门禁返回 0 后，对 main 工作区应用 79 个文件的补丁。用独立索引核对合入结果和已验证的代码树相同，保留主工作区全部 81 个原有源码、测试、预设和文档差异，其中 27 个文件有重叠。项目 HEAD、原暂存区和 .baton/baton.toml 保持不变。未提交、未推送。应用前备份保存在本机 vb-assistant-pass/before-merge，旧构建资源保留。更新 web/dist 时跨卷备份替换失败，核对新旧文件后改用同盘原子替换。旧入口另存于主仓 .git/vb-20261215-162843-before-assistant-index.html。
- 17:28–17:31 PST 通过桌面快捷方式启动主工作区，7860 服务进程 4664，另一会话的 17832 进程 101252 未重启。首页及 index-CKSOGzWx.js、index-BqTZ-K_m.css 的 HTTP 内容 SHA-256 与通过验证的成品逐一相同。桌面主窗口已识别到 7860，Windows 拒绝激活和截屏，分别为 GetCursorPos 0x80070005 和 CreateForMonitor 0x80070057。独立浏览器要求配对，未绕过，也未发起真实模型调用。主窗口内最后一步操作待用户验收。用户可点右下角助手，核对 VibeBaton 顶栏和输入卡底部的模型、思考、上下文及额度入口。无通道时显示配置引导。
- 状态为已合入本地 main 工作区并更新桌面版，已自测，待用户验收。当前整体差异见本机 vb-assistant-pass/integrated.patch，包含本次记录。撤回前先用 git apply --reverse --check 检查是否有后续编辑，遇冲突按文件保留其他会话的更改。此前 20261215-094348-assistant-redesign 的阻塞已解除。

<a id="20261215-203720-assistant-live"></a>
### [20261215-203720-assistant-live] 真实桌面助手对照验收与长编号修复

- 2026-12-15 20:37–20:46 PST。授权在真实 Studio 限时验收并修复，临时对话至多三条，尝试一次压缩。主窗口 7860，当前 OpenCode Go 模型。实际完成三轮、压缩一次，验证 Tab 只填草稿、历史导航、费用分栏、缓存命中、TTFT、额度同步、压缩期间锁定及结束后分隔线，未更改模型和强度。第三轮在操作停止前已结束，归档展开因桌面控件定位失败未核实。未刻意触发限流、自动压缩或有业务副作用的确认卡。
- 完整运行编号撑开三行。按定稿在独立工作树 vb-assistant-pass 修改 EmptyStage.tsx，长编号展示末六位，标题保留全称，临时态不显示。AssistantPanel.test.ts 新用例先失败再通过。四文件 136 项、类型检查、构建通过。仅合入两个文件并切换构建，7860 静态文件哈希一致，刷新主窗口后确认 run-71d30b · 已完成 · 4小时前。未重跑全库。证据见工作树父目录 live-red.log、live-tests.log、live-type.log、live-build.log。回退参考 acceptance.patch 及主仓 .git/before-vb-assistant-20261215-2037.html。已自测，待用户验收。

<a id="20261215-205007-empty-motion"></a>
### [20261215-205007-empty-motion] 恢复助手空会话接力动画

- 2026-12-15 20:50–20:56 PST。用户要求修复空会话动效消失。桌面设置为始终开启。隔离 Studio 复现系统减少动效时助手动画数从 11 降为 0。AssistantRoot.css 和 assistantMetrics.css 的系统媒体查询会覆盖 Studio 显式选择。按 AssistantPanel.css 既有规则修正两处作用范围，未更改用户设置、动画设计及模型。
- 独立工作树 vb-assistant-pass 添加 AssistantRoot.test.ts 回归。修复前两项失败。修复后 6 文件 99 项、类型检查和生产构建通过。隔离浏览器实测始终开启时系统两档均为 11 个动画，光点位置变化。跟随系统切换 0/11，主动减少动效为 0，静态帧保留。主工作区仅应用修复增量，7860 样式哈希与成品一致。用户按 Esc 停止桌面控制，原窗口未完成刷新复验。未跑全库，已自测待用户验收。
- 证据与回退见本机 vb-assistant-pass 下 motion-red.log、motion-green.log、motion-types.log、motion-build.log 和 empty-motion.patch，旧入口在主仓 .git/before-vb-assistant-20261215-2050.html。未提交或重启服务。

<a id="20261215-205944-assistant-loading-efforts"></a>
### [20261215-205944-assistant-loading-efforts] 助手加载反馈和模型实际思考档位

- 2026-12-15 20:59–21:08 PST。用户要求增加等待动效并修复部分模型缺少 Max。复用独立工作树 codex/assistant-pass-1215。AssistantRoot、AssistantPanel、AssistantToolbar、strings 与测试共 7 个文件。工作区核实与模型加载占用原工具栏，三根小棒依次亮起，延迟 180ms 淡入。可用缓存后台刷新、失败重试和离线引导保持独立。沿用助手减弱动效规则。
- 本机 OpenCode Go 与标准模型目录都为 deepseek-v4.1-flash 声明 low、high、max。原菜单仅保留 low、medium、high，修复后按实际顺序去重，菜单与快捷键共享。无可选档位的模型不添加虚假选项。真实模型仍为原先的高档。
- 改前等待提示与档位的新增用例分别失败 2 项。最终定向 24 文件 427 项全过，类型检查、生产构建通过。隔离 Studio 慢响应实测亮度依次变化，输入框纵坐标保持不变，选择 Max 后保存值和本机回环请求均为 max。未向真实模型发消息。主工作区已应用增量并核对反向补丁，7860 JS、CSS 与测试构建的哈希相同。真实桌面已看到等待提示、就绪和最高 Max 菜单。未重跑全库，已自测待用户验收。
- 本机 vb-assistant-pass 目录下的 loading-red.log、efforts-red.log、loading-green.log、loading-build.log、loading-types.log 保留证据。回退参考 loading-efforts.patch 和主仓 .git/before-vb-assistant-20261215-205944.html。保留其他会话修改、旧资源和原暂存状态，未提交。

<a id="20261216-042648-high-max"></a>
### [20261216-042648-high-max] 同题高档对照与 Max 菜单说明

- 2026-12-16 04:26–04:32 PST。用户指定 DeepSeek V4.1 Flash 高档在新的临时会话中仅发一条与上次 Max 完全相同的消息，同时补齐 Max 右侧备注。沿用 OpenCode Go、Studio 主工作区和 17991 独立桌面窗口。原始测试题逐字复用，未额外发消息。只读记录请求档位、HTTP 状态、推理计数和答案校验结果，不记录消息正文、密钥或思考原文。
- 高档实际请求 high，HTTP 200，桌面显示 3 秒，86 个推理 Token。上轮 max 为 4 秒、191 个推理 Token。两次都答对 208。界面显示从开始请求到正文出现的整秒数，含网络等待。每档仅一次，供应商未回显内部档位。两份证据位于本机 visualizations/2026/12/15/01a27acb-2575-7d13-b7b1-41f870763e24 下 studio-high-20261216-0427.jsonl 和 studio-max-20261216-0421.jsonl。
- 在 codex/assistant-pass-1215 修改 AssistantToolbar.tsx 和 AssistantRoot.test.ts，中文左侧保留 Max 标识，右侧补充“适合复杂推理”，英文为“For complex reasoning”。双语新断言修复前均失败，修复后 22 文件 400 项、类型检查和构建通过。合入主工作区，7860 服务 JS 哈希一致，中文及英文真实桌面窗口均已核实，保留高档。17991 测试窗口已关闭。未重跑全库。已自测，待用户验收。回退资料为 vb-assistant-pass/effort-note.patch 和主仓 .git/before-vb-assistant-20261216-0427.html，未提交或推送。

<a id="20261216-063810-engineering-lessons"></a>
### [20261216-063810-engineering-lessons] 跨项目工程经验检索与 VibeBaton 试用

- 2026-12-16 06:38 PST，用户批准 JSON 索引、Python 标准库工具及全局规则，先在 VibeBaton 落地。宿主在独立分支 `codex/engineering-lessons`（起点 `6185cf0`）维护开发工具和协作约定。自举引擎、运行配置和模型调用均不在范围内。
- 主工作区的经验文档原先未跟踪，两份日志已有其他改动。以 Markdown 为唯一正文，保留七章与原有证据，索引由本地命令生成，默认只回传候选，按 ID 回读原文。
- 全局 AGENTS 与全局脚本规定各项目独立查阅、按 ID 回读、先查重再积累。项目 `AGENTS.md` 指向 `scripts/search_lessons.py`，在 `docs/ENGINEERING_LESSONS.md` 中给 70 条经验补稳定 ID、关键词、文件与可选关联。仅在 WIN-007 追加本次验证。用 `--build` 生成 `docs/ENGINEERING_LESSONS_INDEX.json`，用 `--check` 比对。索引缺失或损坏时检索只在内存重建，避免只读任务写仓库。
- 初次 CLI 中文报错在管道中乱码。强制 CP936，对照组去掉 CLI 入口的编码设置后，成功输出和错误输出均无法用 UTF-8 解码。入口同时设置两条流后，两组均可读取。`tests/test_search_lessons.py` 保留对照条件。索引首轮文件校验还发现画布行距实际由 `web/src/engine/liveRunGraph.ts` 定义，已修正映射。
- 独立工作树运行 `python scripts/run_tests_parallel.py -j 1 --no-retry --keep-going test_search_lessons test_stdlib_only test_release_collateral` 共 21 项通过，无重试。去掉标记及新增的 WIN-007 一行后，正文与备份一致。70 个 ID 的输出逐项比对原文，无缺段或重叠，文件映射均存在。全局脚本通过临时项目新增、跨库隔离、旧索引只读查询、重建和复查。1 万条模拟数据全命中时默认只显示前 5 条。
- 示例 `--query "Windows 门禁 超时 路径" --files src/vibebaton/gates.py` 返回 252 字符，首条 WIN-001。按 ID 读取该条返回 444 字符。正文含标记共 25,600 字符，字符数按 LF 计，未测模型计费。关键词检索可能漏项，必要时查原文。
- 本轮增量已带回本地主工作区，先前日志和索引前缀逐字节校验一致。全局工具与项目副本哈希一致，两者在主工作区的 `--check` 均通过，以上 21 项在主工作区再次无重试通过。未跑产品全量、真实模型或自举。已自测，待用户验收。未暂存或提交，新工作树从当前 HEAD 创建时仍不含这些新增文件。
- 回退时用本记录 ID 对应的本机 Codex 备份目录核对全局及项目 AGENTS 和原始经验正文，仅撤回本次增量。全局和项目的检索脚本、项目索引与测试为本轮新增，移除前核对后续变化。日志保留更正痕迹。

<a id="20261216-065043-lessons-integration"></a>
### [20261216-065043-lessons-integration] 经验库与检索工具合入本地主分支

- 2026-12-16 06:50 PST，用户授权提交并合入 [经验检索改动](#20261216-063810-engineering-lessons)，保留其他会话的工作，暂不推送。独立分支 `codex/engineering-lessons` 在 `6185cf0` 上提交 `354c9e2`，仅含项目 AGENTS、经验正文和 JSON 索引、检索脚本、对应测试及两份日志的本轮增量。全局规则和已安装的脚本位于仓库外。
- 在干净提交上运行 `python -I scripts/search_lessons.py --check` 核对 70 条，`python scripts/run_tests_parallel.py -j 1 --no-retry --keep-going test_search_lessons test_stdlib_only test_release_collateral` 共 21 项通过，0 跳过派发、0 重试。未运行全量、真实模型或自举。
- 主工作区已有同一份工具和经验文件，两份日志另有未提交内容。用实际提交在临时仓库演练后，使用临时目录承接 Git 检出，执行 `merge --ff-only` 将本地 `main` 推进至 `354c9e2`。4 个新增文件因 LF 与临时检出的 CRLF 不同显示修改，核对内容等于提交后仅刷新这 4 项的索引缓存。主工作区的 140 个其余改动逐个比对状态和内容哈希均一致，暂存区为空，stash 和本地远端跟踪引用保持不变。
- 已自测，待用户验收。主工作区再次检查索引通过。回退参考为 `6185cf0`，需要撤销时单独反向应用本次提交并保留其他会话的日志增量。
<a id="20261214-044620-p32-v02-approved"></a>
## 20261214-044620-p32-v02-approved

2026-12-14 04:46 PST，用户确认 v0.2，约定 Phase 31 合入后复核，Studio 助手第一批顺延至 Phase 33。原件 SHA-256 为 `30c15a157fd64a52f33f6a9815a3c0efcf60844fbdd8b7c6a7c3a11dcaa404e2`，排期版为 `47beee9484857e87ba1eb2148c3b7ea616f1a87c070fe41d4fe3dbc0f2503c9d`。原件和历史复核记录留在 `codex/review-repair-rfc` 工作树及其相邻备份目录。这里补录定稿结论。

<a id="20261215-155900-p32-launch"></a>
## 20261215-155900-p32-launch

- 2026-12-15 15:59 PST。用户授权在 Phase 31 完成后继续施工至收尾。运行 `71d30b` 为 COMPLETED，三个里程碑通过，无执行锁，结果 `6185cf0` 已在本地 main。独立分支 `codex/p32-review-repair`，回退标签 `pre-rfc-p32-20261215`。归档 Phase 31，启用 v0.2，同步入口、历史和排期。验收条目与定稿一致。
- 复核 `e5f1a4e..6185cf0`。执行、任务和里程碑审核的分支仍在，新增发车时的型号提醒与目录同步。新契约须区分后继型号提示、提供方证据与授权。现有诊断模型配置仍有效。数据库的批量重试、交还和完成事务、批准用途、精确路径、归档与签收证据、预算周期、模板打包等接口未改变本期目标。M7 才接通新运行，保留旧运行兼容。主工作区的未提交内容独立保留。
- 独立工作树基线复现。临时 Git 仓库中，专家只改无关页脚也能通过任务，里程碑才拦截。A/B/C 不累计，第三次拒绝才尝试升档，损坏 JSON 被算作拒绝。四个隔离用例均复现。八个相关 Python 模块通过，含提前停派后单独补跑的 reviewer_fallback。两项既有助手模块复核仍失败，前端定向 163 通过、5 失败。见工作树上级 evidence 下的 legacy-223.log、legacy-237.log、baseline-python.log、baseline-reviewer.log、baseline-web.log。按全量门禁依赖单独处理，保留严格校验。
- 自举用独立库和种子，沿用上期订阅 CLI 阵容与规划覆盖，单次调用硬超时从 1 小时调整至 2 小时以覆盖长门禁，保留停滞时限和返修上限。未修改主配置。RFC 自检 100 分，无警告，识别 4 条终审命令，7 个里程碑和 38 个验收项。状态为施工中，待自举、复验和签收。未推送。

<a id="20261215-164029-p32-m1-store"></a>
## 20261215-164029-p32-m1-store

- 2026-12-15 16:40 PST。自举运行 `55bd1d`，分支 `baton/55bd1d/m1-t05`，接手时 HEAD 为 `999824f`。M1 覆盖 AC01、AC02、AC19、AC22、AC34、AC36 的数据层。T01 `96cbae1` 定义版本化节点、归并规则和样例，T03 `999824f` 扩充历史与计数矩阵，T04 `333fa8c` 扩充版本与旧协议矩阵。
- 立项基线见 [20261215-155900-p32-launch](#20261215-155900-p32-launch)。T02 `9633045` 单独处理助手工具参数契约、探测提供方样本、思考开关与英文文案、OpenCode 密钥设置位置等门禁差异。T05 未改动或复跑这些前端和助手用例。
- T05 在 `src/vibebaton/db.py` 增加节点状态表和操作去重表。只在显式审核、任务接管或里程碑返修时初始化。短事务内按完整节点键、修订号和待处理请求核对，原子更新状态、任务拒绝计数、兼容投影、操作摘要和事件。相同结果返回当前状态，过期结果记录原因并返回空值。正式创建入口沿用旧协议。
- `src/vibebaton/review_repair.py` 恢复不可变对象，登记轮次后在事务外执行调用，再封存或核销。只接收归一化审核、最小证据和文件引用。临时库样例见 `tests/test_repair_contract.py` 的 `RepairStoreTests`。在插入事件后触发 SQLite 异常，确认状态、计数、投影和事件回滚，同一操作可再次成功。并发重复回包只产生一条审核事件。三审两修后各问题历史长度为 3、3、2，拒绝计数归零，已用轮次为 2。
- `python scripts/run_tests_parallel.py test_repair_contract test_repair_issue_history test_repair_versions` 通过 35 项。RFC 定向命令 `python scripts/run_tests_parallel.py test_repair_contract test_core test_review_tiers test_lineage_db test_lineage_migration test_stdlib_only` 通过 76 项。两组均无失败、重跑或跳过，共用 15 项，去重后 96 项。`git diff --check` 通过。已自测，待用户验收。
- 生产运行尚未启用版本 1。后续由引擎接入派发、证据核实和恢复，M7 再切换创建入口。本轮未跑全量、真实模型或 Studio。回退可在本任务工作树对照 `999824f` 撤销 T05 的差异，保留已有数据库和证据。

<a id="20261215-174100-p32-m1-isolation"></a>
## 20261215-174100-p32-m1-isolation

- 2026-12-15 17:41 PST，分支 `baton/55bd1d/ms-m1`，按 M1 返修要求处理全量门禁。原始记录 `milestone-M1-a8b4af58-4.log` 显示 `test_cli_run_mode_panel` 自动选中目录模型，覆盖本地 CLI 和 HTTP 替身。`tests/test_panel.py` 显式关闭样例配置的自动组队，并核对两位成员和配置来源。生产默认值保持不变。
- 独立复现的环境问题。配置解析会按本机 OpenCode 凭据追加提供方，导致 `test_web_server` 两项及 `test_wave1_web_domain_security` 一项探测计数失败。`scripts/run_tests_parallel.py` 为每次模块执行分配临时用户目录，并从子进程环境移除继承的 OpenCode 密钥。`tests/test_run_tests_parallel.py` 用模拟用户目录和环境变量验证隔离，保留原计数断言。
- 定向回归通过。面板及自动组队、运行器、Web 服务、MCP 共 189 项，M1 两组分别 76、34 项。前端类型检查和构建通过，构建提示部分分块超过 500 kB。沙箱限制 esbuild 读取上级目录，定向改用 runner 加载配置，133 项通过。全量在临时克隆映射盘符，继承原 Vitest 配置并设置 resolve.preserveSymlinks，197 文件 3023 项通过。
- 原工作树无权写公共 Git 回归锁。Python 全量在独立临时克隆同步上述三个文件后执行，保留原锁和重试机制。三个文件哈希与工作树一致。18:00 PST 完成，247 模块、3440 项（含 20 项跳过），0 失败、0 波动、0 未运行，用时 1059.801 秒。`git diff --check` 通过。已自测，待用户验收。回退可对照 `99f14e9` 撤销上述三个文件的本轮差异。

<a id="20261215-182752-p32-m1-review"></a>
## 20261215-182752-p32-m1-review

- 2026-12-15 18:27 PST，分支 `baton/55bd1d/ms-m1`，基线 `96c94e6`。按 M1 首轮审核修复 RFC 第 4、7 节及 AC19。隔离 SQLite 新用例在修复前出现两项失败、两项异常。首次机械修复和补正能替换候选，补正后原回包引发冲突，历史审核缺验证轮。
- `src/vibebaton/review_repair.py` 按节点周期校验当前、被替换、已审核及修复轮输入输出候选。补正只允许原请求序号从 0 变为 1，保留验证轮。接纳时保存完整 GateSuite，旧 JSON 缺失的历史快照读作 None。`src/vibebaton/db.py` 只对完全相同的审核结果幂等返回，过期回包按版本和请求校验记录丢弃，保留操作 ID 冲突检查。
- `tests/test_repair_contract.py` 覆盖拒绝后状态、计数和事件不变，重复投递只丢弃一次，两轮修复后重启按审核 ID 核对完整回执。两组 Python 定向分别通过 80、34 项。前端定向因 esbuild 无权读取上级目录，改用 runner 后 133 项通过。类型检查及构建通过，构建提示部分分块超过 500 kB。
- 全量验证进行中。首个临时克隆因 Git 归属检查未同步改动，已停止该次 Python 运行。另建克隆核对三个文件哈希后重跑。回退可对照 `96c94e6` 撤销上述三个文件本轮差异。
- 18:44 PST 验证完成。Python 全量 247 模块、3444 项（含 20 项跳过），0 失败、0 波动、0 未运行，1116.713 秒。前端全量直接使用映射盘时路径解析失败，临时克隆继承原 Vitest 配置并设置 resolve.preserveSymlinks 后 197 文件、3023 项通过。未修改仓库前端配置。三份文件复核哈希一致，git diff --check 通过。仅使用本地替身，未接入真实模型。已自测，待用户验收。沙箱拦截临时克隆清理，保留在 %TEMP% 下 vb-m1-96c94e6-fix1 和 vb-m1-96c94e6-fix2。


<a id="20261215-190634-p32-m1-replay"></a>
## 20261215-190634-p32-m1-replay

- 2026-12-15 PST，Phase 32 M1 返修结果重放修正。接管基线 0de1176。
- 运行 55bd1d 由独立种子从 da9ed37 启动，规划 7 个里程碑、47 个任务。首次执行器未能启动沙箱，暂停后以独立 CLI 环境沿用 workspace-write 恢复。M1-T02 已校验并补正三个助手路径。主库保留在原工作区，17832 专用 Studio 连接本次工作树。
- M1 上一轮七项门禁通过，复审在 AC19 发现新投递编号的封存和作废结果会误报过期。db.py 在版本比较前核对节点、周期、轮次、触发请求及完整结果。相同结果只登记新投递编号，冲突仍拒绝。未更改旧运行和返修上限。
- test_repair_contract 新用例修复前 4 个断言失败，修复后连同 test_repair_issue_history、test_repair_versions 40 项通过。覆盖退款、两次封存、重启后的历史轮重放、冲突与不同回执。证据在 vb-p32/evidence/m1-red.log、m1-green.log。已自测，交还原运行复审，回退参考接管基线。

<a id="20261215-201116-p32-m2-review"></a>
## 20261215-201116-p32-m2-review

- 2026-12-15 20:11 PST，分支 baton/55bd1d/m2-t06，接手基线 08edeaa。按 Phase 32 M2 汇总审核协议和隔离样本。T01 321bbb6 建立原始审核校验和任务模板，T02 994f311 增加里程碑模板，T03 08edeaa 扩充判定矩阵，T04 99fbfce 组装冻结条款，T05 8a3d238 处理调用故障、备用与计量。
- T06 在 engine.py 的 _run_review 为创建时标记 repair_contract=1 的运行接入显式 ReviewSample。普通任务、场景核心、范围复核和里程碑共同校验原始回复。evidence.py 以候选树和内容摘要核对文件、变更，以事件编号、候选、验证轮、命令和结果核对门禁。审核与补正共用条款、影响、复用依据和必核集合。里程碑从数据库取全部子任务和未结挂账。
- review_repair.py、db.py 保存首次错误及补正进度。再次无效或审核备用耗尽时，在同一事务登记事件和 general 待办。批准仅为原候选签发新审核 ID，拒绝保持暂停。有效结果原子更新问题、计数、原文证据键和兼容投影。过期回包不能接管后续请求。
- tests/test_repair_review.py 的集成测试首跑发现创建运行已生成快照，改为先准备 RFC 再创建运行，并改写源文件验证快照独立性。随后发现默认资源目录找不到新版模板，显式审核改从 Python 包内读取，并验证项目同名模板无法覆盖。指定的 test_repair_review、test_repair_review_calls、test_repair_verdicts、test_repair_criteria、test_repair_milestone_template 共 59 项通过，零波动、零未运行。
- 测试采用临时 SQLite、脚本化模型返回和模拟候选引用。正常创建版本保持原样。实际 Git 增量采集、交付前校验、进程恢复及正式入口按 M4–M7 继续。未调用真实模型，未运行全量门禁。已自测，待用户验收。回退可对照 08edeaa 撤销 T06 白名单内差异。
- 最终补充回归 test_review_tiers、test_reviewer_fallback、test_scene_mode_engine、test_repair_contract、test_repair_issue_history、test_repair_versions 共 107 项首跑通过。git diff --check 通过，七个变更文件均在授权范围内。

<a id="20261215-204337-p32-m2-fix1"></a>
## 20261215-204337-p32-m2-fix1

- 2026-12-15 20:43 PST，分支 baton/55bd1d/ms-m2，基线 c8465e9。按 M2 首次复审处理七项阻断。新增测试先复现围栏数组误收、孤立代理码位写库异常、无审核任务阻断终审、额外回执和已扩围文件挂账等情况。
- review_repair.py 完整解码单个文档或围栏正文，检查 UTF-8 编码，允许责任文件、相关文件及挂账路径含字面方括号。engine.py 将当前授权同时用于审核材料、补正和挂账判断。里程碑保留全部任务条款，允许已通过且未参与审核的任务没有问题状态。evidence.py 核对必要子任务和完整有序命令集合，空集合也须匹配。
- 更正上条 T06 的模板处理。两份新版审核模板移至 pyproject.toml 收录的 prompts/，共用项目优先的安全加载入口，记录实际模板摘要。tests/test_repair_review.py、test_repair_verdicts.py、test_repair_milestone_template.py 覆盖上述行为，清除文件末尾空行。
- 定向测试与全量验证进行中。原工作树无法写公共 Git 排队锁，使用临时独立 Git 快照及依赖联接运行全量脚本。前端类型检查、构建通过。原 Vitest 命令受 esbuild 目录权限限制，另做隔离复测。回退可按 c8465e9 对照本轮差异并还原模板位置。
- 21:44 PST，两组指定 Python 定向门禁分别通过 143、59 项，均无波动。隔离快照的改动源码、测试及模板已逐文件比对。全量脚本运行 252 个模块、3513 项，跳过 21 项，最终零失败、零未运行模块。test_assistant_chat_integration 停止计时首跑超限，重跑通过。test_conflict_resolver_engine 并行超时，单独复核 4 项通过。两模块标记 FLAKY。
- Vitest 用 runner 加载配置时 3022 项通过，配置自测仍受目录权限影响。临时盘映射首次因路径解析不同无法收集测试，临时配置沿用原配置并增加 resolve.preserveSymlinks，197 个文件、3023 项全过。未修改项目的前端配置或断言。临时证据在 %TEMP% 下 m2gate-566qaco_-{g1,g2,full,vitall}.log。清理临时仓库的命令被策略拒绝，快照保留在 %TEMP%\m2gate-566qaco_。git diff --check 9d5877f 通过。
- 已自测，待自举复审与用户验收。原工作树的全量排队锁和原 Vitest 启动命令仍需宿主环境复核。未调用真实模型，未发布。

## 20261215-230100-p32-m2-fix2

- 2026-12-15 23:01 PST，分支 baton/55bd1d/ms-m2，基线 0bf6217。按 M2 复审意见修正五项阻断，无待扩围事项。tests/test_repair_review.py 和 tests/test_repair_criteria.py 先复现重复字段覆盖、补正回到主选、DSH 判定与文件不符、角色异常逃逸及同级长章节缺失。
- review_repair.py 拒绝任意层级重复键。engine.py 优先向实际回复的审核席位补正，暂停恢复时按无效回复证据查回席位。新版审核独立保存校验文本和 CLI 文件，角色不可用时保留候选并开启仅重审待办。evidence.py 沿用 RFC 边界标题规则，保留完整章节。回退可对照 0bf6217 逐项还原以上五个文件。
- 验证中。原工作树公共 Git 锁 admission.lock 无写权限，Vitest 的 esbuild 无法读取上级目录。将 1149 个跟踪文件逐一比对后在 %TEMP%\m2fix2-0bf6217 建立独立测试快照，联接既有 web/node_modules。类型检查、构建及审核模块通过。日志位于 %TEMP%\m2fix2-0bf6217-*.log。
- 2026-12-16 00:04 PST，指定两组 Python 定向门禁通过 149、59 项。独立快照全量运行 252 模块、3519 项，跳过 21 项，最终 0 失败、0 未运行模块。test_engine_lineage 和 test_engine_notifications 首跑超时后重跑通过，test_conflict_resolver_engine 并行超时后单独复核通过，三者记 FLAKY。复核五个变更源码和测试文件哈希与快照一致。
- Vitest 临时盘符首次路径解析不一致，仅复制 web 时又缺共享样本。补齐整个仓库快照，临时配置继承原配置并启用 resolve.preserveSymlinks，197 文件、3023 项通过。未改仓库前端配置。证据见上述前缀的 g1、g2、full、vitfinal、typecheck、build 日志。原工作树直接执行全量和 Vitest 仍受权限限制。已自测，待自举复审与用户验收，未调用真实模型或发布。

## 20261216-022741-p32-m2-fix3

- 2026-12-16 02:27 PST，分支 baton/55bd1d/ms-m2，基线 1394cba。重试时工作树干净，第二轮提交仍能复现本次五条反馈。按 M2 复审范围修复，无新增扩围事项。原全量超时 3600 秒，沿用用户本次自举的 7200 秒外层配置，未改门禁命令、断言或 RFC。
- evidence.py 保留外层完整章节并从同一原文核对绑定。cli_runner.py 和 engine.py 在计量前检查解析后的批处理参数，将无法编码的回复存成可逆 JSON 字符串，原文进入统一补正。engine.py 为每次审核保存 .template，恢复时按无效回复引用和摘要还原，证据损坏转入等待重审。db.py 同时核对上下文和模板摘要。review_repair.py 合并摘要与数组挂账，核对条款后由引擎校验路径并保存规范化结果。
- tests/test_repair_criteria.py、tests/test_repair_review.py 已先复现再验证。证据在 %TEMP% 下 m2r3-*.log。首次修正用 write_bytes 导致已有写入错误测试未触发，改回 write_text 并保留文件系统错误传播。第二组 59 项、前端类型检查及构建通过。原工作树写公共 admission.lock 被拒，已在 %TEMP%\m2r3-1394cba 独立 Git 快照核对 1149 个跟踪文件并运行全量。原 Vitest 加载配置遇到目录权限限制，临时盘符复验中。
- 状态为验证中。回退参考 1394cba 与本轮上述七个文件的差异。未调用真实模型或发布。
- 03:32 PST，两组指定 Python 门禁分别通过 153、59 项，无波动。快照运行 python scripts/run_tests_parallel.py 用时 3834.402 秒，退出码 0。252 模块、3523 项、跳过 21 项，最终零失败、零未运行模块。test_conflict_resolver_engine 并行超时，脚本单独复核 4 项通过，标记 FLAKY。结束后复比 1149 个文件，仅两份施工日志不同。
- 前端原类型检查、构建命令通过。Vitest 临时盘符与真实路径不一致导致未收集到测试，临时 TS 配置还需写共享依赖目录。在 %TEMP%\m2r3-vitroot 的 web/vitest.local.cts 继承原配置并设置 resolve.preserveSymlinks，以 npm --prefix web test -- --config vitest.local.cts 通过 197 文件、3023 项。web 跟踪文件逐字节一致。证据见 %TEMP%\m2r3-{g1,g2,full,vitfinal,ts,build}.log。
- 已自测，待自举复审与用户验收。宿主仍需在有权限的环境直接复核全量锁与原 Vitest 命令。未修改仓库前端配置。

## 20261216-045416-p32-m2-fix4

- 2026-12-16 04:54 PST，baton/55bd1d/ms-m2 从干净基线 04d3daa 开始。按 M2 复审反馈修复五项阻断，无挂起的扩围事项。回退可逐文件核对本节列出的改动与该基线的差异。
- 修复前四个测试模块均复现失败。DeskPilot 错进 READY_FOR_FINAL_GATE，粗体标题丢失 AC-11 或整个验收章节，主选冷却 22600 秒时遗漏冷却 2 秒的备用，错误占位符使主选获得唯一调用，超长回复使补正材料超过 50000 字符。证据见 %TEMP%\m2r4-red.log。
- src/vibebaton/engine.py 隔离旧审批与 v1 摘要挂账，审核备用优先选择就绪目标并保留可等待目标。evidence.py 识别行内条款与混合标题，完整补正材料超限时由引擎创建人工待办。cli_runner.py 在计量前识别含连字符的错误占位符。review_repair.py 限制诊断长度，异常值保存在独立证据中。
- 新增回归位于 tests/test_approval_policy_deferral.py、tests/test_repair_criteria.py、tests/test_repair_review_calls.py 和 tests/test_repair_review.py。第二组指定门禁先通过 61 项，补充就绪备用失败后再等短冷却目标的用例后通过 62 项。追加 test_repair_review、test_quota_parser、test_reviewer_fallback 共 63 项通过。证据见 %TEMP%\m2r4-{b,c,d}.log。
- 第一组指定门禁 9 模块 159 项通过，见 %TEMP%\m2r4-a.log。两组均零失败、零波动、零未运行模块。git diff --check 通过。已自测，待引擎在集成提交执行 Python 全量、前端全量测试、类型检查和构建，待复审与用户验收。未调用真实模型，未提交或发布。

<a id="20261216-061916-p32-m2-handoff"></a>
## 20261216-061916-p32-m2-handoff

- 2026-12-16 PST，Phase 32 M2 审核恢复、范围复核及返修提速实测。接管基线 bfdde4a。
- 运行 55bd1d，节点交还前复现全部 5 条阻断。engine.py 在备用失败后保留可等待的冷却席位，认证提示指向实际失败的提供方，审核材料超长转入人工拆分待办。db.py 显示拆分提示，review_repair.py 拒绝 PASS 同时要求升级，范围挂账保留升级理由。evidence.py 处理约束中的显式验收章节和后续同级约束。
- 新测试先复现 5 处失败，另证实无挂账的矛盾 PASS 也曾被接纳。初改误把普通 Testing 子标题移出约束，原始测试拦截，已修正。tests/test_repair_criteria.py、test_repair_review.py、test_repair_review_calls.py 与兼容、认证等 8 模块 157 项通过。证据在 vb-p32/evidence/m2-red.log、m2-targeted.log。待引擎重跑完整门禁、复审及用户验收。
- 里程碑全量在 246/252 处超时 3600 秒，任务级时限选项不适用于里程碑。已将独立 bootstrap.toml 的外层门禁时限调至 7200 秒，单测断言和用例时限未变。用户提出微自举提速，按现有角色模板热加载功能在独立配置试行。修复模型跑定向测试，引擎在实际集成提交跑完整门禁，原计划未改。M2 前三轮执行者用时 4114.5、4179.4、4207.1 秒，换模板后首次 512.8 秒，随后 6 条门禁全部通过，复审仍发现本轮阻断。不同缺陷不可当作等量基准。仅限本次自举，试验记录在 evidence/micro-trial.json，配置回退副本 bootstrap.before-micro.toml。

<a id="20261216-074706-p32-m2-fix5"></a>
## 20261216-074706-p32-m2-fix5

- 2026-12-16 07:47 PST，分支 baton/55bd1d/ms-m2，基线 638c428。按 M2 复审的 12 项阻断修复。新增测试已逐项复现，见 %TEMP%\m2-638-red.log。前轮 5 项修复保留。
- evidence.py 按完整候选和验证轮核对有序回执，冻结条款与 acceptance_criteria 共用编号、续文规则。复审材料绑定返修轮和修前候选。增量不完整时进入人工拆分。review_repair.py、schemas.py 共同校验责任路径与关联路径。cli_runner.py 按渲染后保留的参数检查审核目标。
- db.py 在事务内检查上下文和重复派发。engine.py 保存审核阵容，恢复原指令，按本次请求记录继续备用，补正优先原实际席位。按席位保留冷却重试次数，区分模板跳过与认证失败。初改后 7 个调用测试报错，分别为旧测试跨场景复用请求、过期请求错误顺序。独立场景改用独立请求，保留重启后拒绝重复派发的断言。
- 回归覆盖 tests/test_repair_review.py、tests/test_repair_review_calls.py、tests/test_repair_criteria.py。条款、RFC、证据和 CLI 4 模块 71 项通过。第一组运行期间调整了条款共用逻辑和场景回退事件，复跑受影响的 5 模块 119 项通过，见 %TEMP%\m2-638-final.log。
- 指定命令第一组 9 模块 168 项、第二组 5 模块 75 项通过，均无失败、波动或未运行模块。见 %TEMP%\m2-638-a.log 和 m2-638-b.log。git diff --check 通过。未调用真实模型，未提交。已自测，待引擎在集成提交上执行完整门禁、复审及用户验收。

<a id="20261216-091246-p32-m2-fix6"></a>
## 20261216-091246-p32-m2-fix6

- 2026-12-16 09:12 PST，分支 baton/55bd1d/ms-m2，基线 580565b。按 M2 复审处理 12 项阻断和两项建议，范围为显式 v1 审核入口。未改 RFC、旧版运行入口或 M7 启用条件。
- 复现见 %TEMP%/m2-580-red.log、m2-580-red2.log。首次测试中脚本字符串换行转义错误，修正后单跑 test_repair_review，确认计划缺命令、审核改树和问题分类用例失败。并发用例中两次 main 用完额度，另有无关批准恢复登录、模板误派和材料缺失等失败。
- evidence.py、review_repair.py、engine.py 对照登记计划、封存轮次、修前修后树及当前条款绑定核验材料，保留粗体标签所在章节。子任务持续未解决记 persistent，已解决后重开记 regression。
- cli_runner.py、engine.py、db.py 在计量前检查目标和模板，支持随包 DSH 两种补丁。排队后重选可用席位，冷却等待前查限额，事务核对本轮尝试数。认证恢复核对登录用途、审核请求、实际调用、席位、候选和人工决定 ID。审核不可用时展示尝试席位和故障类别。
- 已知 CLI 沿用只读参数。自定义脚本缺少统一权限开关，审核前后检查 Git 提交、树、分支、索引及工作区，拒收改树结果并保留现场。tests/test_repair_review.py 在临时 Git 仓库实际运行本地脚本，覆盖初审改写、补正暂存和备用新增文件。另在 tests/test_repair_criteria.py 和 tests/test_repair_review_calls.py 验证材料及派发。
- 指定第一组 9 模块 171 项通过，第二组 5 模块先后 84、88 项通过。一次复跑误传会话号，测试未启动，改用模块名重跑通过。补齐用例及排队重选后，复跑第二组全部模块和第一组中的 test_repair_review、test_reviewer_fallback、test_review_tiers、test_evidence，共 194 项通过，零波动。见 %TEMP%/m2-580-a.log、m2-580-b.log、m2-580-b3.log、m2-580-final.log。附加 CLI、DSH、强度及审核 4 模块共 153 项，跳过 5 项，无失败，见 m2-580-extra.log。各次用例有重叠。
- git diff --check 通过。未提交，回退时按基线核对本轮差异。已自测，待引擎在集成提交上执行全量 Python、前端测试、类型检查和构建，待复审及用户验收。未调用真实模型。

<a id="20261216-104022-p32-review-host"></a>
## 20261216-104022-p32-review-host

- 2026-12-16 PST，M2 累计返修接管与验证。接管基线 8155d4a。
- 运行 55bd1d 的 M2 已有 6 次自动返修。按用户要求，同一里程碑累计两次后由宿主直接解决，交还后保留机械门禁和独立复审。原引擎在每次 failure_retried 清零，后续在交还启动时按真实登记减作废计算剩余额度，仅对该里程碑应用，进入门禁后恢复下一里程碑预算。
- 复审 11 项均复现。engine.py 核对已登记的验收原文，对固定 CLI 施加同等只读参数，冷却后复查余额，诊断包含跳过席位及分类。review_repair.py 根据实际改动阻止错误免核。evidence.py 保留粗体和嵌套章节。cli_runner.py 隔离损坏的 UTF-8、嵌套占位符和进程成功返回的认证错误。db.py 将拒绝重审后的新待办和原候选事务绑定，拒绝保持暂停，旧批准不能重放。
- tests/test_repair_criteria.py、test_repair_review.py、test_repair_review_calls.py 新增 12 个用例，修复前先失败，修复后通过。另跑 17 模块 322 项，零失败、零波动、零未运行。证据见 vb-p32/evidence/m2-host-red.log、m2-host-verify.log。已自测，待引擎复审及用户验收。
- 为减少多轮返工，独立运行的审核提示补充查阅完整条款和差异，执行者按同类变体做成组测试。早期两轮的 19 个可比用例回放在 638c428、580565b、8155d4a 未通过数为 19、11、0，不能当作总体缺陷率。报告和预先登记的后续 15 组检查在 evidence/M2-analysis.md、p32-forward-checks.json。Git 2.55 同安装目录入口 A/B 四次 test_core 21 项均通过，直接入口均值 10.6 秒，原入口 18.3 秒，后续仅在自举子进程试用。原配置和原种子保留。

<a id="20261216-113725-p32-m2-review-trust"></a>
## 20261216-113725-p32-m2-review-trust

- 2026-12-16 PST，M2 宿主复核审核依据、权限及传输失败。接管基线 b84f38b。
- 55bd1d，事件 371 确认当前里程碑自动返修次数已用尽，宿主接手。前轮 Python 全量 2415 秒，6 条门禁通过。复审事件 385 给出 11 条，覆盖更多提供方及证据来源。已复查 ENG-001、ENG-004、ENG-011。
- 审核依据统一到运行登记的 RFC、实际授权、确认绑定和已封存轮次。相同问题归并保留所有关联路径，嵌套已知限制不生成验收编号。审核端拒绝带自动写入权限的模板，识别失败终态、限流与损坏的错误字段，优先验证完整审核对象。补正失败、长冷却和余额不足显示实际席位及原因。
- 13 个新用例先失败再通过。继续用“故障状态 × 调用计量”交叉检查，在独立复审前发现失败终态会丢掉 42/7 的模拟输入输出量，补第 14 项并修复。m2-b-red.log、m2-b-green2.log、m2-b-suite.log、m2-b-final.log 位于 vb-p32/evidence。定向 12 模块 282 项通过，计量补修后相关 7 模块 206 项通过，覆盖重叠。git diff --check 通过。交还复审，等待用户验收。

<a id="20261216-123442-p32-m2-evidence"></a>
## 20261216-123442-p32-m2-evidence

- 2026-12-16 PST，M2 宿主收紧审核依据与失败终态判定。接管基线 63d5227。
- 55bd1d 事件 411。自动返修未增加。本轮根据 13 项反馈补齐客户端和 HTTP 失败判定、裸审核对象与计量分离、异常字符串存储、权限参数、等待上限、工作树预设、历史免核证明、登记任务语义和冻结快照。原验收不变。
- 测试先复现所有类别。首次冷却测试使用有限模拟序列，先耗尽了模拟数据，改为实际延长冷却。错误输出回写另复现 failure_excerpt 再读 stdout 产生非法 Unicode，已修复。3 个测试文件新增 12 项，15 模块共 359 项通过，零波动和漏跑。附加检查 72 种裸审核字段变体、当前配置的四角色参数和实际 RFC 38 条均符合预期。证据在 vb-p32/evidence/m2-c-{red,green2,suite}.log。已自测，待复审和用户验收。

<a id="20261216-133528-p32-m2-transport"></a>
## 20261216-133528-p32-m2-transport

- 2026-12-16 PST，M2 宿主验证新旧审核协议与传输故障。接管基线 24ddf58。
- 自举 55bd1d 事件 437。本次独立宿主接管，按 CLI、HTTP、确认条款与冻结输入分类。修复失败终态、损坏/超长输出、模板写权限、正文与计量来源隔离、缺启动路径时的首次冻结和混合验收章节。上次修正 Responses API 误影响旧版，现以 review 标志隔离 v1，添加新旧成对验证。任务与里程碑验收要求不变。
- 11 个新用例覆盖 14 条反馈，修复前复现，修复后通过。增加 HTTP 旧版与 v1 对照。17 模块 411 项通过，无失败、波动或漏跑。附加 66 组审核字段与失效终态交叉检查通过，现行 RFC 仍为 100 分、4 条门禁、38 条验收。证据在 vb-p32/evidence/m2-d-{red,green,suite}.log。git diff --check 通过，待集成复审和用户验收。

<a id="20261216-143255-p32-m2-envelope"></a>
## 20261216-143255-p32-m2-envelope

- 2026-12-16 PST，M2 直接接管审核正文与传输封装的边界。接管基线 a87b9c7。
- 55bd1d 事件 463 前一轮样本复验通过，追加的问题涵盖畸形外层 JSON、未完成的审核、DSH 独立用量、错误证据、最终参数、HTTP 状态层级、错误计量和旧流程门禁。宿主完成修改，自动返修次数未增加。
- 对照 13 条样本新增 11 个测试方法。首跑均复现。Windows 换行使原文断言出现偏差，改为比较 stdout 全文和各行，不放宽内容检查。17 模块 422 项通过，0 波动、0 未运行。证据在 vb-p32/evidence/m2-e-red.log、m2-e-suite.log。git diff --check 通过。已自测，待集成复审与用户验收。

<a id="20261216-152653-p32-m2-terminal"></a>
## 20261216-152653-p32-m2-terminal

- 2026-12-16 PST，M2 宿主补齐审核终态与旧报告兼容。接管基线 87c144c。
- 自举 55bd1d，复审方重新执行前轮用例并确认通过。对新报的终态、重复字段、消息来源、结构化诊断、用量与旧版证据问题分别复现。补充按提供方事件检查回合是否完成，认证和配额仅从失败信号提取，CLI 和 HTTP 均拒绝重复字段。隔离新版验收原文解析，保留旧版命令和报告的条款编号。
- 增加 8 组组合用例，先复现再通过。17 模块 430 项通过，零波动和漏跑。证据见 vb-p32/evidence/m2-f-{red,green,suite}.log。git diff --check 通过。待集成复审与用户验收。

<a id="20261216-162337-p32-m2-stream"></a>
## 20261216-162337-p32-m2-stream

- 2026-12-16 PST，M2 交还前核对末回合、截断和计量。接管基线 b1fefdf。
- 事件 515 复核前一轮 196 项通过，另有 6 个变体。已在 cli_runner.py 统一 JSON 文档与按 LF 分隔的 JSONL 严格解析，保留最终空回复，隔离截断回复与完整的尾部用量记录，补齐 DSH 无类型消息及配额摘要编码。evidence.py 区分验收分组和已知限制，保留既有编号。
- 5 组新增用例修复前失败，修复后通过，17 模块共 435 项通过，0 波动、0 漏跑。证据在 vb-p32/evidence/m2-g-{red,green,suite}.log。git diff --check 通过。由宿主直接处理，未追加自动返修，待集成复审和用户验收。

<a id="20261216-172513-p32-m2-traces"></a>
## 20261216-172513-p32-m2-traces

- 2026-12-16 PST，M2 宿主统一终态、正文与费用记录。接管基线 e7f7fac。
- 事件 541。独立复跑前轮审核相关 201 项均通过，另报 13 类场景。宿主直接接管并对 Codex、DSH、Claude、AGY、Gemini 和 HTTP 回复做组合核对，修复新回合为空仍回退旧结论、失败状态被隐藏、错误信号与审核正文混用、截断计量丢失、非法时间和条款分组边界。未放宽门禁。
- 新增 8 组测试先复现再通过，17 模块共 443 项通过、0 波动、0 未运行。证据 vb-p32/evidence/m2-h-{red,green,suite}.log，git diff --check 通过。待集成复审和用户验收。

<a id="20261216-182241-p32-m2-review-plan"></a>
## 20261216-182241-p32-m2-review-plan

- 2026-12-16 PST，第 16 次打回后接管与自举提速方案。接管基线 cddf979。
- 2026-12-16 18:22 PST，55bd1d 截至事件 567。原候选 cddf979 通过 6 项门禁和独立 209 项复验，追加隔离检查仍报 10 项。按用户此前授权在 M2 接管工作树处理真实反例，修复最终回合、消息来源、状态判断、独立计量、嵌套 HTTP 错误以及验收分组。5 组新增样本先失败后通过，17 模块 448 项通过、0 波动、0 未跑。git diff --check 通过。证据在 vb-p32/evidence/m2-i-{red,green,suite}.log。
- 用户本轮要求给出能根治反复打回并追求百倍效率的方案。分析存放在 C:/Users/A/.codex/worktrees/vb-p32/evidence/P32-review-cycle-proposal.md。事件 190–567 首次里程碑门禁至第 16 次拒绝耗时 79618.658 秒，17 次全量合计 51017.83 秒。13 个固定测试在 b1fefdf 与 cddf979 各验三次，旧版每次全失败、修复版每次全过，中位 12.556 秒。只证明已有反例能快速核验，未达成百倍端到端验收。
- 提速涉及调度、正式验收顺序和接管后的权限，尚未改变这些架构。当前分支 milestone/55bd1d-m2，原候选和运行库保留。已完成定向自测，尚未对本次变更运行全量或独立复审。M3–M7 未启动。待审阅提速方案，随后按批准的方式验证实际候选，不能将分支提交当作里程碑通过。

<a id="20261216-225920-micro-source"></a>
## 20261216-225920-micro-source

- 2026-12-16 PST，宿主依照微自举授权在 milestone/55bd1d-m2 接管树核对事件 567 的同类输入，基线 e9fedba7。C1 原运行 7fc66a 的事件 99 确认 9 项旧问题已核销，但发现限额暂停误计。该运行已封存，未重置或再次交还。宿主在独立分支 codex/micro-review-pause 提交 a107193，按原命令复跑七模块 145 项，222.259 秒，全部首跑通过。脚本化调用上限、时长与费用三种场景各连续暂停并恢复三次，原候选均可核销。证据见 vb-converge/evidence 下 micro-pause-seven.log、micro-limit-replay-a107193.json。宿主验证的本地种子尚未合并发布。
- M2 在 src/vibebaton/cli_runner.py 统一核对审核正文的来源、内外层状态及终止信号，识别新线程边界，保留独立 DSH 计量。仅在 review 路径启用。tests/test_repair_review_calls.py 覆盖 DSH、AGY、Gemini、Codex、Claude 的合法输入及来源和终态冲突。保留原有门禁、角色及审查范围。
- 微自举前置对照使用合成协议样本。282 个组合中 60 个会误采信，另有独立计量用例失败。修后全部匹配预期。留出的 8 个终止、进度与会话变体先失败再通过，连同正例验证。最终 7 模块 257 项首跑通过，42.003 秒，未重跑。证据在 vb-p32/evidence 下 micro-source-before.log、micro-source-holdout-before.log、micro-source-holdout-after.log、micro-source-seven-final.log 与 micro-source-matrix-*.json。
- 待原运行的独立核销和其余门禁。历史已派修复 6 次，剩余额度为 0，禁止重新首审或继续自动修复。无主线改动，未声称整期达成百倍提速。回退参考 e9fedba7，保留真实库、运行分支与审批记录。

<a id="20261216-231411-m2-owner-proof"></a>
## 20261216-231411-m2-owner-proof

- 2026-12-16 PST，按微自举接管要求在 codex/micro-review-source 独立分支处理 M2 事件 591 的 7 项新增问题。基线 2c42bb9c1bf473daba0a0d8f9c72ab8f8af830f7。原运行 55bd1d 的两道定向门禁共 352 项通过，独立审核逐项核销 10 个旧问题，另报 7 个问题，状态 FAILED / DECIDE。未重开、未清空账本、未合并主线。
- cli_runner.py 共享 DSH 四个字段与 AGY 结果类型，区分 Claude 工具交互、任务通知与新回合。完整解析顶层 JSON，禁止从多行对象、数组、围栏或未闭合输入提取嵌套用量或服务故障。保留警告后的独立终态。http_provider.py 先读取具体服务错误。evidence.py 对带测试字样的中英文限制标题单独分节。只改这些路径及对应 tests/test_repair_review_calls.py、test_repair_criteria.py、test_repair_review.py 和本日志、索引。
- 7 组回归修前失败 42 处并有 4 处解析错误，修后全过。9 模块阶段回归 329 项，47.923 秒，失败、重跑、漏跑为零。test_live_output.ReadChunkTests.test_unreadable_files_are_unavailable 因 Windows 1314 跳过。又以非零退出码发现围栏内伪认证问题，修后重跑 7 组全过。真实引擎与本地脚本回放两个 1 美元限额场景，均只派发一次、记 2.000014 美元后暂停，不发生真实计费。282 个来源组合与 8 个预留变体均符合预期。证据 vb-p32/evidence/micro-591-*.log。
- 已定向验证，待最终候选原验收命令与独立核验。原运行的停止结论不变，后续里程碑不得提前放行。保留原工作树、数据库和候选作为回退依据。

<a id="20261217-043825-m2-host-closure"></a>
## 20261217-043825-m2-host-closure

- 2026-12-17 PST，用户明确要求完成 C1 和 M2 独立签收，使用新种子继续，超过两次直接由宿主解决。C1 已独立通过并签收到隔离基线。M2 事件 614 核销了事件 591 的全部七项，另报七个新反例，原累计六次自动返工未增加。保留打回记录，由宿主直接接管。
- cli_runner.py 对五种审核正文统一校验参与拼接的文本分片来源和终态。顶层 JSON 解码与损坏行的容器、字符串和围栏边界分别处理，保留独立计量与诊断。http_provider.py 合并可信服务层错误，evidence.py 先保留已识别的验收标题。配套 test_repair_review_calls 与 test_repair_criteria。普通执行的正文解析继续走原路径。
- vb-p32/evidence/owner-614-before.log 初测失败 127 处。首次修复后定位三处用例使用了不符合 Gemini 协议的计量字段，改为 prompt 与 candidates 并增加无警告对照。五组针对性回归通过，10 模块 380 项通过、1 跳过，53.128 秒。另用真实引擎和本地脚本模拟五类调用，均在消耗 2.000014 美元后触及 1 美元上限，不派补正。见 owner-614-corrected.log、owner-614-regression.log、owner-614-real-budgets.log。原 282 组合及留出样本复验无误。
- 状态为宿主已自测，待独立核验及全部原门禁。原签收尝试和使用记录保留。回退参考 24b1c6b，禁止以重新计数或自身判通过代替独立核销。

<a id="20261217-044759-m2-transport"></a>
## 20261217-044759-m2-transport

- 2026-12-17 PST，审核席在真实调用事件 621–623 中独立核销了 614 的所有七项，对 5444d8c 增量另给出三项具体回归。宿主继续直接修复。保留原流程封存及全部使用计数。
- cli_runner.py 跳过完整 ANSI CSI 控制序列后分析诊断行的结构，平衡纯文本标签与疑似结构化正文分流。http_provider.py 对可信服务字段分别识别原始文本、结构化错误和重试元数据，保留中文和锚定正则含义，排除助手正文。tests/test_repair_review_calls.py 补入三组正反对照。
- vb-p32/evidence/micro-source-host-623-before.log 记录 15 处失败，修后同组 3 项通过。11 模块 411 项通过、跳过 1，59.724 秒。五种提供方的实际引擎脚本彩色日志计量对照均通过，未多发补正。见 owner-623-regression.log 与 owner-623-colors.log。随后补齐原有配额解析器读取的多种重置和延迟字段。
- 待针对上述明确回归的独立确认和原门禁。回退参考 5444d8c，原自动额度不变。

<a id="20261217-045610-m2-quota-proof"></a>
## 20261217-045610-m2-quota-proof

- 2026-12-17 PST，事件 626 对 3af0fd6 的十项反例已逐项核销，另给出三处 AC04 回归。宿主冻结三项独立验收对照，在 cli_runner.py 对已解析数组和带标签的服务诊断分别处理，剥离请求编号并单独提取有效的重试时长。http_provider.py 对可信服务错误保留原始嵌套结构，保留确认为真的支出限制布尔值、配额重置层级及原始字符串，隔离助手文本。
- tests/test_repair_review_calls.py 增加数组、请求编号、真假标志、字符串错误码、HTTP 200/429 及多层嵌套的对照。先有 21 项失败，修后同类 5 项通过。另用默认 ProviderConfig 和真实子进程复核 20 种组合，脚本验证重置时间与耗尽信号。12 模块 428 项，0 失败、0 不稳定、0 漏跑、跳过 1 项，63.531 秒，证据 vb-p32/evidence/owner-626-live.log、owner-626-regression.log 及 micro-source-host-626-*.log。
- 本次只对该候选新增问题核验，不回到初审。待独立结论和原始完整门禁。原封存状态与预算全程保留。回退参考 3af0fd6。

<a id="20261217-050255-m2-wait"></a>
## 20261217-050255-m2-wait

- 2026-12-17 PST，独立回执 629 核销累计 13 项，另发现方括号内时长不能维持可靠重置。宿主按该反例在 cli_runner.py 中分开分类文本和限流后的时间文本。仅完整匹配原 quota_parser 等待语法的标签可携带时长，原解析器统一计算可靠重置时间。
- tests/test_repair_review_calls.py 以固定时间和真实子进程对照六组有无方括号输入，逐项核对 retry_after_sec、reset_at、reliable_reset、实际冷却时间及请求编号隔离。初测 6 组失败。修复后先发现夹具共用供应方导致先前更长冷却覆盖短时长，按样本分别使用独立冷却记录后，6 项相关测试通过，6.566 秒。证据 vb-p32/evidence/micro-source-host-629-before.log、micro-source-host-629-isolated.log。
- 宿主接管，未给执行者补额度；原已核销证据保留。待独立确认及原门禁。回退基线 1ce5914。

<a id="20261217-064800-m3-routing"></a>
## 20261217-064800-m3-routing

- 2026-12-17 06:48 PST，分支 `baton/55bd1d/m3-t05`，基线 `aa1d66ac`。M3-T01 定义路由、授权快照和黄金样例，T02 与 T03 分别覆盖阈值、锁定和候选顺序，T04 接入工作区目录、场景榜及可写模板。T05 将这些规则接入显式 v1 返修派发。
- `engine.py` 的 `preview_repair` 供发车预览使用。运行在节点执行前冻结授权，`invoke_repair` 按实际写入者和节点选择调用同一路由。取得并发槽、冷却唤醒及切换备用时复核目录和锁。无未写入证明时停止改派。`review_repair.py` 统一起点和快照还原。`db.py` 在同一写事务核对停止信号、限额、节点版本和改选事件，首个调用登记业务轮，后续调用独立计量。配对的 `repair_routing` 事件分别标记实际接管、升档和可用性回退。
- `tests/test_repair_routing.py` 使用脚本化 CLI、真实并发槽和临时 SQLite。首测发现暂停夹具传入字符串，已改用 RunStatus。固定阵容或 High 消失时仍可转交已授权专家，原先预期一律停止的断言已修正，并补测无专家时新增 Max 仍不可用。
- RFC M3 九模块定向回归运行 228 项，跳过 4 项，零失败，耗时 211.850 秒。随后补强失效锁定、备用前基线复核及执行周期标识，最终运行 `python scripts/run_tests_parallel.py test_repair_routing test_repair_capabilities test_repair_thresholds test_repair_choices`，57 项全部通过，耗时 7.437 秒。`git diff --check` 通过。
- 已自测，待用户验收及引擎集成门禁。调用方负责提供修前基线核验和封存输出。完整 Git 集成复审、发车交互分别留给 M5、M7。未调用真实模型，未改项目配置。

<a id="20261217-050804-duration-label"></a>
## 20261217-050804-duration-label

- 2026-12-17 PST，独立验证 632 确认已恢复真实等待的六组时长、重置与冷却，但无括号的普通错误可因时长包含 429 被误分类。宿主在 cli_runner.py 的纯文本分类视图中用原配额语法剥离时长，保留原时间视图给真实限流后的重置计算，不改动额度配置。
- tests/test_repair_review_calls.py 补充 429 秒的有无标签对照和五个未带标签的负面对照。初测 5 个负面对照失败，修后六项相关测试全过，7.452 秒。见 vb-p32/evidence/micro-source-host-632-before.log 与 micro-source-host-632-after.log。状态为已自测，待独立核定和原完整门禁，回退参考 d25a0860。

<a id="20261217-071620-m3-remediation"></a>
## 20261217-071620-m3-remediation

- 2026-12-17 PST，分支 `baton/55bd1d/ms-m3`，回退参考 `ab0b0ff09fd604e7e01191388a79025abbc5da00`。按 M3 复审处理 19 项阻断，无延期项。只改指定路径，未改门禁或正式发车入口。
- 初次新增派发回归在原实现上运行 32 项，7 个断言失败、2 个错误。复现任务及里程碑锁被派生档覆盖、钉选丢失、零预算仍选模、重试和同型号专家无法接管、失败未核销。
- `engine.py`、`review_repair.py`、`allocation.py` 统一实际分配、速度和别名、领域榜及席位优先级。预览保存阵容和场景摘要、起点可用性和证明状态。非法备用单独排除，失效模板及撤销的档位不得派发。新增重试起点只复用冻结时已核实的专家权限。回归须核对修复前后候选的同一检查及相反结果，或有效审核对实际改动的违约说明。
- 派发先查控制、限额和节点轮数。按实际提供方等待并重新选模，区分限流、余额耗尽与未启动。逐次计量，独立记录升档、接管与回退。`db.py` 在核销事务内同步里程碑事件。`config.py` 为新版保留配置原始类型是否被转换的标记，旧运行沿用原整数值。任务独立机械自愈不扣审核轮，里程碑继续共用上限。
- 定向测试使用脚本化 CLI、临时 SQLite 和固定目录。调试中分别修正单提供方实际分配 High 的样本、描述内路径引用、失败门禁不能作为已过证据的夹具。单模块 `test_repair_routing` 49 项、`test_repair_thresholds` 13 项、`test_repair_choices` 11 项、`test_repair_capabilities` 9 项通过。新增晚到回执对照后复查派发和组合结果如下。
- 最终重跑派发 49 项通过，21.454 秒。`python scripts/run_tests_parallel.py test_repair_routing test_repair_capabilities test_repair_thresholds test_repair_choices` 共 82 项通过，20.641 秒，零跳过、零重试、零未派发。`git diff --check` 通过。已自测，待引擎运行集成提交的全量门禁及用户验收。未调用真实模型，M5 业务合入及 M7 发车交互不在本轮验证范围。

<a id="20261217-073841-m3-dispatch"></a>
## 20261217-073841-m3-dispatch

- 2026-12-17 PST，分支 `baton/55bd1d/ms-m3`。按 M3 第二次复审处理 12 项阻断，无延期项。回退参考为施工前提交 `c5585836cdd47431d9ef1841b5638f7783161bbe`。
- 在该提交上添加派发回归后运行 45 项，16 个断言失败、1 个错误。重现了审核席位被预算选中、撤销型号后继续调用、缺失场景解锁钉选、非法主选借用专家、默认领域忽略排名、空强度仍执行、撤销低档丢失后续档、旧版钉选变化、回归证据不足与原文泄露、模板拒绝扣轮、升档后漏记接管。第一次四模块排错剩 3 个因果证据断言失败。
- `allocation.py`、`engine.py`、`review_repair.py` 将 v1 预算候选限制到执行角色，区分计划指定、主选和备用，派发前复核规范型号。沿用推断的默认领域。区分场景覆盖和回落到钉选。目录明确撤销的强度失效，其余档位独立核对冻结授权。旧版沿用原别名和速度判定。
- 回归证据须绑定相反检查回执，或关联实际路径、变更引用、对应问题与因果说明。对新增问题采用保守文本核对，说明与问题描述无法匹配或因果关系不明确时按普通打回处理。路由事件仅保留证明类型、审核及问题或检查引用。启动前模板拒绝按未启动核销，实际能力升档和专家接管分别按调用去重。
- 离线验证使用临时 SQLite、固定目录与脚本化提供方。真实 CLI 批处理参数检查拒绝含 `&` 的提示，进程启动次数为 0。单跑 `test_repair_routing` 62 项、`test_repair_capabilities` 10 项、`test_repair_thresholds` 13 项、`test_repair_choices` 11 项均通过。未调用真实模型，未改门禁或正式发车入口。
- 指定组合命令 `python scripts/run_tests_parallel.py test_repair_routing test_repair_capabilities test_repair_thresholds test_repair_choices` 通过 96 项，28.871 秒。零跳过、零重试、零不稳定、零未派发。`git diff --check` 通过。已自测，待引擎执行集成提交的全量门禁和用户验收。

<a id="20261217-080155-m3-owner"></a>
## 20261217-080155-m3-owner

- 2026-12-17 PST，原运行 55bd1d 事件 744，里程碑 M3 自动返工 2/2。首审 19 项和随后 12 项均已经核销，剩余五组反例由宿主直接接管。基线 b5a01d65。未新增自动返工或提升任何限制。
- engine.py 在 v1 机械升档时限定冻结的同席位候选，实际派发再核对工作区、配置、权限与实时可用性。钉选速度由原角色继承，冷却不移除获准场景，成功写入结果决定实际锁。review_repair.py 限制回归证明取证来源，保留已撤档写入者的比较起点，仍须同时满足已确认与实时可用的候选。allocation.py 与 engine.py 预检真实提示和批处理参数、DSH 模板能力。可靠未启动不新增计量，预检后启动失败仍核销已登记轮次。旧版保持原分派路径。
- tests/test_repair_routing.py 五组先失败 7 处、异常 5 处，随后回归通过。独立梯级撤销用例隔离专家角色，原模板晚失败用例模拟预检后模板变化，另外验证预检即拒绝。初次七模块回归发现旧测试假定必有派发事件，补充前后对照后 244 项通过、跳过 4。最后加配置与工作区复核后 8 项定向通过。证据 vb-p32/evidence/m3-five-before.log、m3-review-group-2.log、m3-scope-final.log。使用脚本模型与实际 SQLite，未用真实付费模型试选。待独立核验与原门禁。

<a id="20261217-081823-m3-authority"></a>
## 20261217-081823-m3-authority

- 2026-12-17 PST，事件 766 已核销事件 744 五组原始问题。按两轮后由宿主直接解决的授权，收敛原问题的五组变体。引擎自动返修仍为 2/2，基线 a933340。
- 机械与专项调用按第一位实际写入者解析钉选，临时场景冷却不再改写授权。无底层锁的重试可以使用已冻结且可执行的下一档，单提供方分配遇权威目录撤档时回到原配置。升级事件等待真实调用成功。回归证明须有变更动作与影响。事件 773 登记直接依赖 report.py，共用计量读取器匹配当前周期内的 v1 修复请求和可靠未启动回执，保留并发预占与未知结果的保守计数。
- 新五组及先前回归初测失败 7、异常 4。修正测试传输替身缺少的启动恢复标志，修后 9 项通过。首次扩展命令误填不存在的模块名，查实模块后对原测试与报表、限额、场景共 12 模块复验 348 项、跳过 4、失败 0、未跑 0，用时 113.603 秒。见 vb-p32/evidence/m3-more-before.log、m3-more-after.log、m3-follow-group-actual.log。实测包括命令不存在和启动被拒绝，有无备用及额度 1 的组合。待独立签收与原门禁。

<a id="20261217-083415-m3-host-seal"></a>
## 20261217-083415-m3-host-seal

- 2026-12-17 PST，事件 790 对 47de806 已核销 5 项，剩余三条明确反例由宿主直接修复。保留原 2/2 自动额度。
- engine.py 在 v1 执行完成回执保留场景来源、任务身份和启动失败原因。选择器区分同目标的场景命中和实际回落到钉选。review_repair.py 识别 because 的因果方向并收紧变更动作匹配，区分 set 与 settings。report.py 对完整匹配的 v1 任务执行保留预占，只在明确未启动时核销一次。
- tests/test_repair_routing.py 先复现相同目标、正反因果、主选和接管未启动问题，修正临时目录与跨样本任务状态共享。11 条定向通过。12 模块 350 项，跳过 4，0 失败、0 重跑或漏跑，68.194 秒。见 vb-p32/evidence/m3-last-red-fixture.log、m3-last-check.log、m3-seal.log。仅脚本型提供方，待独立签收与正式门禁。

<a id="20261217-091350-m3-contract"></a>
## 20261217-091350-m3-contract

- 2026-12-17 PST，事件 799 已对 c322371 独立签收，事件 809 的全量中 test_repair_contract 第 432 行按旧口径把任务与里程碑的未审核机械轮都计为审核返工 1。全量复核及独跑均稳定失败，132 模块未运行。随后独立用例复现 0 != 1。
- RFC 第 2 节及 AC07 规定任务只对审核重做计轮，机械自愈独立。里程碑机械和审核共用上限。按实际门禁依赖登记 tests/test_repair_contract.py。仅校正并扩展持久化用例，不改产品计量。两边都检查机械轮实际登记且不能跳过审核，验证重启后记录；任务审核返修计数 0 再到 1，里程碑 1 再到 2。
- 原失败单测通过，6 模块 208 项、0 失败和跳过，63.001 秒。见 vb-p32/evidence/m3-contract-before.log、m3-contract-accounting.log。待本次差异的独立确认及全部原六门禁，禁止使用先前的通过回执放行。回退依据 c322371。

<a id="20261217-105705-m4-scope"></a>
## 20261217-105705-m4-scope

- 2026-12-17 PST，Phase 32 M4-T06，分支 `baton/55bd1d/m4-t06`，本轮改动前为 `0e1e2ca6`。范围见 RFC 第 5 节及 AC13–17、AC32、AC38。
- M4-T01 至 T05 分别交付范围和回执契约、真实 Git 增量采集、验证轮索引、字面路径与操作测试、完整增量和伪造证据测试。T06 在 `engine.py` 增加 `run_scoped_repair`，按阻断项及相关文件构造范围。缺权限返回 `ScopeRequest`。里程碑合并原任务范围，单独核对本节点、本周期的精确授权。首做、纯机械修复和第 0 轮挂账沿用原入口。
- `git_ops.py` 核对封存提交、索引和工作区。`validate_candidate` 供 M5 正常与冲突候选共用，在分离工作树运行登记命令。`review_repair.py` 和 `evidence.py` 复用冻结条款，提交完整变更块、疑点和回执给复审。`db.py` 在实际派发时计任务自愈或里程碑共享轮次。通过门禁后，候选及 `repair_scope_checked` 同事务落库，阻断项进入待核。
- `tests/test_repair_scope.py` 使用脚本化提供方、真实 SQLite 和临时 Git 工作树。初测发现测试夹具复用 Git 方法时与模拟对象重名、重复冻结已有快照，修正夹具后暴露源码模板查找缺口。现按项目、资源目录、源码包顺序加载新版修复模板。13 项中间验证通过，其后增加无命令检查和原子落库。安装包模板、实际复审及合入分别留给 M7、M5。
- 定向验证 `python scripts/run_tests_parallel.py test_repair_scope test_repair_git test_repair_gate_suite test_repair_paths test_repair_delta` 共 5 模块 57 项通过，0 失败、0 不稳定、0 未运行，140.357 秒。已自测，待引擎集成门禁和用户验收。

<a id="20261217-113006-m4-remediation"></a>
## 20261217-113006-m4-remediation

- 2026-12-17 PST，分支 `baton/55bd1d/ms-m4`，起点 `8a452973`。本轮按 M4 复审列出的 15 项阻断处理 AC13–17、AC32 和 AC38，未更改门禁、运行版本或合入流程。
- 复核旧实现时，Node、TAP、Vitest 三种零测试输出均未命中。旧审核入口可从自报结果反推命令并跳过启动事件。现由冻结命令、启动事件、日志键、候选工作树和源分支共同校验。无命令由登记计划核对，挂账仍要求真实门禁。
- 范围和增量核对覆盖独立工作树、问题级授权、普通任务交付提交、忽略文件和撤销中间改动。按实际修改行和函数定位疑点，复审材料分开提供候选代码、累计路径、变更和回执。工作者收到完整条款与只读约束。拒绝不可编码回执，通用范围事件仅存元数据，详情按证据键保存在本次运行目录。
- 自愈沿用修前基线，使用实际写入者和本轮失败记录。登记的自愈调用单独核销，里程碑环境错误退回当次共享计费。
- 定向首轮各模块单跑通过，scope 19 项、git 11 项、gate_suite 7 项、paths 14 项、delta 14 项。补充真实 Node 空目录与 50 块函数定位后，git 和 gate_suite 合跑 20 项通过。五模块集成进行中。
- 旧夹具 tests/test_repair_review.py 与 tests/test_repair_routing.py 使用 suite 参数自行指定回执，需另行改用真实验证轮。这两份文件在本轮白名单外。全量门禁由引擎执行，待用户验收。
- 定向集成完成。执行 `python scripts/run_tests_parallel.py test_repair_scope test_repair_git test_repair_gate_suite test_repair_paths test_repair_delta`，5 模块 69 项通过（21、12、8、14、14），0 失败、0 不稳定、0 未运行，295.515 秒。真实 Git、SQLite 和本地脚本化提供方，Node 24.21.0。已自测，待引擎全量门禁和用户验收。

<a id="20261217-115201-m4-gate-recheck"></a>
## 20261217-115201-m4-gate-recheck

- 2026-12-17 PST，分支 `baton/55bd1d/ms-m4`，起点 `5b84a9b4`，限 M4 指定路径。起点已含上一轮 15 项修复。
- 复现 gate-1，git、gate_suite、paths、delta、review 合跑 129 项，review 首跑、复跑和独跑均有 65 个错误。旧夹具直接用 suite 参数生成 G17，缺少验证轮和候选工作树。同样用法还在 test_repair_routing.py。两个测试文件不在白名单内，已请求授权。保留 v1 拒绝自报回执的校验。
- AC15 用 Python 限定名和责任行区分不同类的同名方法，真实 Git 测试覆盖新增行误归属。AC16 补 TAP 空计划和 Tests: 0 total。初测发现 strip 会消除嵌套计划缩进，保留行首后单项通过。AC16、AC17 新增真实隔离门禁、无效审核和补正贯通测试，单项通过，核对一次门禁和一次返修。
- 定向模块验证进行中。未改门禁、未运行全量，待引擎集成和用户验收。
- 最终结果：指定五模块单跑均通过，scope 初跑 21 项，新增贯通测试另跑 1 项。第一次合跑 70 项，gate_suite 在修正缩进前首跑和重试失败，修正后独跑通过，脚本标记 FLAKY。修改完成后重新执行 python scripts/run_tests_parallel.py test_repair_scope test_repair_git test_repair_gate_suite test_repair_paths test_repair_delta，22、13、8、14、14 共 71 项通过，307.497 秒，0 失败、0 不稳定、0 未运行。git diff --check 通过。gate-1 的旧夹具仍受白名单限制，未修改。全量门禁待引擎执行。

<a id="20261217-121429-m4-receipts"></a>
## 20261217-121429-m4-receipts

- 2026-12-17 PST，自举 55bd1d，M4 自动返修已 2/2。6b623f69 的第二道定向门禁仍有 65 个错误。通过 M3 时预登记的同接口测试清单找到 test_repair_routing 也有 7 组失败，单独复现。宿主仅为这两份旧调用方登记测试修复范围。
- test_repair_review.py 与 test_repair_routing.py 使用本轮真实的验证计划、开始与结束事件、按序 G 编号及索引。非 Git 单元夹具只隔离物理位置，真实 Git 三个改树用例保留真实检查，原零基线改用该仓库真实 SHA。没有验证命令时显式登记该事实，不发合成门禁。engine.py 对审核过程中发现复制预设漂移的 GitError 转为审核契约错误，保留拒绝和原始异常。
- 先复现 930 门禁和 m4-routing-red.log。首次迁移后 3 个真实工作树用例因全零基线被拒，修正后 10 模块 255 项、零失败或跳过，51.617 秒。见 vb-p32/evidence/m4-first.log、m4-scope-migration.log。未向已封存运行注入替身、未削弱候选核验。待 M4 独立复核和原门禁。

<a id="20261217-124108-m4-host"></a>
## 20261217-124108-m4-host

- 事件 959 原在案 17 项已逐项核销，剩余四组明确反例。宿主在 cb399490 上直接处理，累计自动返工 2/2。
- engine.py 与 db.py 在实际合入锁内捕获起点，按单父提交核对历史交付，同一提交的空合入不扩大权限。无白名单时按原始交付回退，临时授权不传播。review_repair.py 让自愈继续使用同一轮的实际写入者，完整验收章节随条款进入工人输入，TypeScript 类方法按类名和方法定位，未知成员分开处理。
- test_repair_scope.py 复现四组反例。新增真实 Git 双方法和单方法多块的正反对照。初次集成因旧夹具模拟 resolve_ref_sha 返回零引用而失败，改为按实际 Git 历史验证当前对象及唯一父提交。10 模块 391 项零失败、重跑、跳过或漏跑，186.503 秒。见 vb-p32/evidence/m4-before-real.log、m4-empty-before.log、m4-owner12.log、m4-owner-fixed.log。待独立签收及原门禁，回退基线 cb399490。

<a id="20261217-125742-m4-final-delta"></a>
## 20261217-125742-m4-final-delta

- 事件 982 已在 05b9f1e9 核销四项，另有两个实际变体。宿主按授权直接修复，无新增自动返修。
- engine.py 对无白名单回退取原始交付、子任务最终交付和里程碑累计改动的交集，另有合入记录时再核验实际提交边界。review_repair.py 在定位脚本方法时先隔离字符串、注释与正则中的非结构花括号。tests/test_repair_scope.py 增加临时授权叠加兄弟任务撤回、仅本方法和跨方法、正则转义和字符类对照。
- 初测 8 处断言失败；修后识别一条过度转义的正则夹具，修正后 TypeScript 编译器确认 14 份源码均合法且含两个方法。5 条定向通过，7 个相关模块 232 项全过，无跳过或重跑，191.343 秒。见 vb-p32/evidence/m4-final-red.log、m4-final-green2.log、m4-final-replay.log。待独立签收和完整门禁。回退参考 05b9f1e9。

<a id="20261217-170143-m5-merge"></a>
## 20261217-170143-m5-merge

- 2026-12-17 17:01 PST，分支 baton/55bd1d/m5-t07。M5-T01 至 T06 已引入审核义务和批准用途（53b5e3df）、固定提交与 Git 回执（d462f6fb）、任务和里程碑返修循环（a8d8ccb6、e1730f6d）、接管与调用顺序回归（b7e9354f、395f2f23）。本轮 T07 回退参考 395f2f23。
- engine.py、git_ops.py 在合入锁内共用预览、意图、固定源和引用比较更新。隔离冲突解决后对新候选重新执行计划门禁和适用审核。已计费的返修回执不能证明解决器的新改动，遇到此类改写转冲突处置。内部集成保持原增量和目标基线，仍需里程碑复审。
- db.py 在准备及完成时读取当前计划、待办和挂账，完成时复核门禁事件、源和 Git 结果。普通免审任务将意图记入 task_merge_prepared。待签收、最终批准入口校验交付，主分支仍需人工批准。
- tests/test_repair_engine.py 先复现无审核状态的 v1 任务可直接完成。修后提前完成、待签收、重复意图及签收前引用移动定向通过。初次冲突测试暴露解决器调用缺少用途字段，已补独立调用 ID 和 merge_conflict。五模块验证中，集成门禁待引擎执行。
- 验证收尾。原冲突门禁失败样本与目标内容相同，首跑只有一次门禁。现在显式拦截整份交付被丢弃，另用实际改写触发失败门禁。最新冲突、签收和双轮里程碑 3 项单独通过。指定 python scripts/run_tests_parallel.py test_repair_engine test_repair_merge test_repair_takeovers test_repair_task_sequences test_repair_milestones 最终 53 项通过，1885.053 秒，0 失败、0 未跑。首跑期间修正上述样本并补签收用例，引擎模块复跑 22 项通过，脚本标记 FLAKY 1。其他模块首跑通过。git diff --check 通过。
- 已定向自测，待引擎完整门禁和用户验收。静态检查发现白名单外 tests/test_repair_scope.py 的 test_history_without_child_ledger 直接调用 v1 complete_task 构造历史数据，缺少本轮要求的意图和回执，预计需由宿主迁移夹具。未改该文件，未执行真实主分支合入。

## 20261217-181050-m5-scene

- 2026-12-17 18:10 PST，baton/55bd1d/ms-m5，M5 gate-0 兼容性修复，基线 5909727e。原门禁日志 milestone-M5-e3bec1a684f443f6b4314fe478aa706f-1.log 和本地十模块首跑均在 CoreReviewMergeTests 的 PASS、PLAN_AMENDMENT 两例报 Source branch moved。冲突模块并行超时，原门禁独跑通过。
- AC11、AC17。engine.py 仅为旧场景传入 legacy_scene。git_ops.py 按门禁完整 SHA 做 squash，比较目标旧值后更新。v1 继续验证源引用、工作树和合入意图。tests/test_repair_merge.py 用同一次审核者越界提交检查严格模式、意图、契约混用和旧版结果，核对源、目标树、父提交与回执。
- 新 Git 回归及原场景入口用例分别单跑通过。修前启动的十模块命令最终退出 1，场景在修后独跑通过并标记 FLAKY，冲突模块与另一批测试并行时仍有 2 项超过 30 秒，签收和回执未派发。
- 修后 run_tests_parallel.py 指定五模块 54 项通过（1793.069 秒）。gate-0 分组复核，test_repair_engine 在五模块中通过 22 项，test_conflict_resolver_engine 单跑通过 4 项（39.372 秒），其余八模块通过 93 项（372.794 秒），三组均无重试和未跑。git diff --check 通过。并发超时风险仍在，保留原门禁和超时。已定向自测，待引擎集成及全量门禁、用户验收。

<a id="20261217-204135-m5-receipt"></a>
## 20261217-204135-m5-receipt

- 55bd1d M5 两轮自动预算已用完，第二轮模型在等待测试时 stalled，未产生已提交变化。门禁 1085 的旧 M4 用例直接调用 v1 完成事务，单独复现 Unverified or stale task completion。依用户两轮后宿主接管要求，只登记两份旧测试依赖，未修改产品守卫。
- test_repair_scope.py 增加直接完成必须被拒绝的断言。改用真实隔离 Git、实际任务执行、准备、合入与最终交付回执产生无子账本的历史，核对前后 SHA 和内容，保留独立文件不能扩权的校验。预登记前序模块还发现旧 M1 测试用自然语言作废里程碑额度。test_repair_contract.py 现用真实事务预占，先断言无回执拒退，再在测试库记录配对的启动故障，保留跨 ID 重放去重断言。
- 证据 vb-p32/evidence/m5-history-red.log、m5-history-migration.log、m5-shadow.log、m5-contract-corrected.log。7 模块 292 项初跑仅旧计量用例报错，修复后该模块 20 项全过，2.491 秒。分批结果不能代替同提交正式门禁，仍待 M5 首审和全部门禁。回退参考 3339fffb。

<a id="20261217-214003-m5-host-guards"></a>
## 20261217-214003-m5-host-guards

- 2026-12-17 21:40 PST。运行 55bd1d 的 M5 在 e66cc4fb 收到独立审核 1119，gate-0、gate-1 已核销。两次自动返工都已使用，按用户授权进入宿主接管，在原接管树 milestone/55bd1d-m5 处理 16 项，原上限和记录保持不变。
- 第一组改动涉及 engine.py、db.py、git_ops.py 和 M5 相关测试。冻结运行实际分支，重验子任务交付及审核调用，核对占用目标的所有工作树；内部集成重新签发候选身份。审核等待保留原状态，未决决定拦截人工升级和派发。空实现使用相同隔离门禁，失败写入不转交。里程碑初次、普通修复及备用执行受授权检查，独立记录每次调用，按凭据核销未启动轮次。
- 定向红绿样本见宿主 vb-p32/evidence/m5-{guard,decisions,attempts,rounds}-*.log。第一组 3 项修复前均失败，修改夹具分支及独立临时目录后 4 项通过。第二组修复前 6 个断言失败，修复后合计 5 项通过。第三组修复前两次意外放行，修复后含原有合法接管 3 项通过。第四组缺失调用用途、锁失效和启动仍收费，修复后 3 项通过。临时目录夹具初版误用系统临时目录的固定子目录，已改用逐例临时目录。首次测试残留的 child 和空 trees 目录清理遭策略阻止。
- 本地批量执行渠道依用户要求已由宿主切换 OpenCode Go，部署证据见运行目录上层 runtime/LOG.md 的 20261217-211125-opencode-go。该本机配置与待验收产品代码分别维护。
- 进行中，仍需处理审批、挂账和冲突结果分流，完成定向测试、独立核对及全量门禁。回退参考为接管前 e66cc4fb。

<a id="20261217-221247-m5-owner-verification"></a>
## 20261217-221247-m5-owner-verification

- 2026-12-17 22:12 PST。延续 20261217-214003-m5-host-guards，在 e66cc4fb 上完成 1119 的 16 项修复。仅交给原独立审核席位核销，不新增返工次数。证据映射见本机 vb-p32/evidence/20261217-signoff/M5-1119-disposition.json。
- 范围复核把同一候选及其门禁交给独立审核，白名单外事项按已接纳明细原子挂账；冲突后的新候选单独分流等待、修订、拒绝与通过。精确路径申请把操作、原因、问题与基线一并绑定，普通批准与同类自动批准均不能授予。普通修订策略和同类决定在写事务中协调版本。M6 继续处理精确授权消费、周期恢复与 Git 对账，关注 request_repair_paths、freeze_merge_branches、task_merge_prepared、milestone_fix_applied 的来源与集成候选、review_issues_updated 与配对调用，保留已通过用例约束。
- 先见 m5-scope-red.log 两项失败，修正后 m5-scope-green.log 3 项通过，含冲突改写后 PASS、MINOR_FIX、PLAN_AMENDMENT 和门禁失败。单独构造两条普通兄弟决定，一次解决后状态 RUNNING，人工和策略分别可读。同一提交的修订复审样例曾误缺增量解释触发正常审查等待，夹具按实际增量补齐，m5-ordinary-amendment.log 4 项通过。初版测试临时目录已逐项验证并完整移存宿主 evidence/m5-fixture-212912、m5-empty-212914，保留故障复现记录。
- 兼容性补测 m5-boundary.log 8 模块 178 项通过。其后加强调用、交付和版本归属，宿主 m5-owner-chain.log 共 9 模块 201 项，1383.105 秒，失败、波动、未跑均为 0。两个集合有重叠。git diff --check 通过。尚未签收，保留正式门禁和独立核销。
- 宿主部署独立于产品提交。按用户追加要求，GPT‑6.3 的关键执行、里程碑备用、批量备用切为 Claude Opus 5.5。22:12 修正执行强度为 Medium，两处备用为 High。切换期间无新调用。18 个待办的种子分配重放见上级 runtime/opus-medium.json。合入回退参考为 e66cc4fb。

<a id="20261217-225324-m5-routing-worktrees"></a>
## 20261217-225324-m5-routing-worktrees

- 2026-12-17 22:53 PST。原始审核 1119 关联的 f98ba64c 在第一组 126 项通过，冲突模块独跑后通过并记 FLAKY。第二组 1134 的 test_repair_routing 连续三次失败，缺少 Git 提交和索引的旧样例触发真实写入保护。门禁 1139 未签发通过，原 16 项及 gate-1 共 17 项仍须独立核销，自动额度已用 2，剩余 0。
- 宿主在候选归档副本中先验证，按 M5-T07 关联范围仅迁移 tests/test_repair_routing.py 的写入路径用例。建立真实隔离源提交、任务工作树与 Git 检查，脚本化提供方和门禁结果保持原样。既有断言不变，生产检查不变。通过授权记录加入测试路径，导入后逐文件核对测试和四个实现模块与实测副本一致。
- m5-routing-real.log 73 项 646.946 秒全部通过。门禁与定向选集差异见宿主 evidence/20261217-signoff/gate-coverage-1134.json。此前组合回归只覆盖具体门禁要求的 16 个模块中的 8 个，漏了路由。后续对照原命令核对实际覆盖，保留完整门禁。
- 宿主种子 3bfec3d 保留原交还前的拒绝与本次失败的关联，59 项回归通过。当前待独立签收与完整门禁。候选回退参考 f98ba64c，未重置额度。

<a id="20261217-230448-m5-live-bindings"></a>
## 20261217-230448-m5-live-bindings

- 2026-12-17 23:04 PST。独立核对 1149 在 adb1ef4 上确认 17 项中的 15 项，仍有两个已登记问题的边界未覆盖。宿主继续接管，不派给原执行者，不重置预算。
- db.py 在同类自动批准的写事务中同步仍有效的普通批准和其他开放待办。比对决定、节点、候选、版本与修订，保留用途、候选与精确申请摘要，仅有同类合法普通决定能被消费。engine.py 区分临时冷却与不可用目标，优先就绪的合法席位。只有可等待席位时按已有时限等待，实际执行前再查授权、模型锁和暂停，按派发时状态登记轮次。
- m5-binding-red.log 在原候选复现两个版本断言失败和冷却提前终止，m5-binding-green.log 修正后 4 项通过。m5-binding-confirm.log 共跑 14 个测试入口（含重复的策略样本），覆盖先单独批准再同类批准、两个同时开放、不同用途等待、模型短暂冷却和期间改选、超过等待上限、不可用、余额耗尽。git diff --check 通过。
- 保留事件 1149 和原始差异，在当前候选核验 2 项反例及对 15 项的影响。原全部门禁仍须在同一候选执行。回退参考 adb1ef4。

<a id="20261217-231812-m5-cooldown-lock"></a>
## 20261217-231812-m5-cooldown-lock

- 2026-12-17 23:18 PST。事件 1152 在 1ce4c79 上核销 16/17，剩余问题为同提供方换强度、换型号及高优先级重试目标覆盖原节点选择。宿主按原范围继续处理最后一条，不改变自动返工上限。
- engine.py 的里程碑冷却回调与最终派发登记共用 reselect 和 _milestone_targets。按当前事件重查锁与可用性，合法目标变化则取消旧派发，沿用总等待时限重新选席。保持暂停检查、授权、候选验证和最终事务约束。
- tests/test_repair_milestones.py 同一测试加入五组场景，真实 Git 和 SQLite，脚本化等待与 CLI。m5-cool-red.log 复现 3 个失败，m5-cool-green.log 同模型恢复、跨渠道、同提供方改强度与改型号、优先重试，以及锁失效、启动失败和原冷却样本均通过，共 4 个入口。git diff --check 通过。
- 待原签收链核对本次两文件差异及原 17 项，仍需完整门禁。回退参考 1ce4c79。

<a id="20261217-232829-m5-admission-races"></a>
## 20261217-232829-m5-admission-races

- 2026-12-17 23:28 PST。事件 1155 确认 9f55b41 修复前轮三个反例，保留 issue-b8f04f4866439aa5 的并发时序问题。该 ID 虽被列进核销映射，原文明确写未核销并给出实证，按未解决处理。
- 在 engine.py 先验证源工作树、引用和当前选择，额度发生变化或选模变化时取消过时派发，重查有效目标；在 db.py 锁内核对最新额度和授权事件，再登记轮次。旧模型超时前先核对用户是否已合法改选。仅登记成功才更新本地轮次及尝试数。
- tests/test_repair_milestones.py 脚本化触发唤醒、候选检查和事务登记三个时点，分别改变强度、型号、渠道、余额、超限冷却和短时冷却，保留真实路由、并发槽与 SQLite。m5-race-red.log 的 18 种组合复现 12 个异常。m5-race-green.log 18 种均通过，用时 4.688 秒。m5-race-confirm.log 15 个测试入口通过，含真实 Git 的五种冷却场景及审批回归。git diff --check 通过。
- 仍按原范围交独立核验和正式门禁，历史额度不变。回退参考 9f55b41。

<a id="20261217-234307-m5-effective-queue"></a>
## 20261217-234307-m5-effective-queue

- 2026-12-17 23:43 PST。事件 1158 已独立复验上次全部 18 种并发时序，核销 16 项。最后一条的认证失败分支仍可借用旧备用队列。初始无锁且在事务登记前合法改选原备用时，会对同一目标派发两次。初始有锁时，改选后的登录提示也可能指向旧提供方。
- engine.py 统一使用最新有效执行阵容生成备用，排除当前选择和先前实际尝试。重选时废弃先前候选的故障上下文。认证失败使用最后实际失败的提供方，保持共享轮次、计量、末次核对与事务保护。测试只用脚本化提供方，不会实际派发测试中的 DSH。
- m5-auth-red.log 复现认证归属错误和单次调用限额提前暂停。m5-auth-bound.log 的 11 种认证与 18 种时序对照全部通过，覆盖认证决定、实际登录对象、备用顺序、调用键、限额与轮次。m5-auth-regression.log 六模块 85 项均通过，含完整里程碑回归，无重试、跳过和波动。git diff --check 通过。
- 待独立签收并在同一候选重跑全部门禁，保留原审核证据和返工计数。回退参考 01fbcd5。

## 20261218-0500-m6-recovery-entry

- 2026-12-18 PST。M6-T09 串行整合 M6，分支 `baton/55bd1d/m6-t09`，基准 `59cd767`。M6 前序提交：T01 `09f227c` 恢复状态与黄金样例；T02 `40e3d09` 候选引用、归档生命周期与中断对账；T03 `c5ab9a5` 累计消费、计量周期与节点预算分开统计；T04 `2f2c968` 用途绑定审批与逐文件授权；T05 `aede24e` 定向失败重试与节点历史过滤；T06 `59cd767` 人工交还逐任务验证；T07 `eaa5e1e`、T08 `0f6efea` 归档与审批测试矩阵。
- 复现缺口：v1 任务在“打回已入库、尚未派发修复”或“初审已登记、尚未派发”时触顶暂停，用户明确恢复后再次进入任务，`_restart_v1_task` 一律记 `existing_candidate` 停下。打回次数和问题保住了，但触顶续跑、普通暂停续跑和审批后继续都无法推进。
- `engine.py`：重启判断移入 `_execute_task` 的 `try`，重启、触顶恢复和审批继续共用原有异常处理（暂停、认证、配额、门禁环境、修复停止）。修复步骤抽成 `_repair_v1_task_round`，`_finish_v1_task` 新增 `resume` 入口。重启时依次核对候选引用、检出归属、未派发登记、任务未决决定、HEAD 与封存分支；`REJECT_STORED` 直接派发该打回的修复，不重计打回；从未派发的初审用已封存候选和门禁回执重建材料，证据引用、类型一致才沿用原请求，否则记 `review_material_changed` 停下。其余断点（修复已登记、修复后待复审、合入未落库以外的不明状态）维持停下。合入对账成功后由调用方的清理移除检出，不再重复删除。
- 放弃的方案：为修复后待复审重建 `repair_artifacts` 材料。需要回执和增量重算，本轮不做，仍按原行为停下并保留候选。
- `tests/test_repair_recovery.py` 新增 `ReservationGuardTests`（三种硬限额、暂停、停止请求 × 修复与复审登记，均不写事件、不扣轮；只有触顶后的 `limits_in_force` 开新计量周期，普通暂停续跑与重启进程不给额度，节点打回与修复计数不变，重复登记被拒）和 `UnifiedTaskRecoveryTests`（真实 Git 与 SQLite：触顶于修复前和初审前，恢复后各只派发一次且只合入一次；用户暂停与停止不派发修复，普通恢复后继续；任务有未决决定或检出被手工改动时保持现场）。
- 验证：`run_tests_parallel.py test_repair_recovery test_repair_restart test_repair_engine test_repair_handoff test_repair_usage` 5 模块 88 项通过。指定门禁命令加 `test_repair_takeovers` 共 9 模块：8 个通过，仅 `test_repair_decisions` 1 项失败（见下条，基准上已存在）。`git diff --check` 通过。全量门禁待引擎执行。
- 已知阻断（白名单外）：`test_repair_decisions.DiagnosisAndPendingGuardTests.test_diagnosis_cannot_bypass_hard_limit_or_pending_decision_or_lock` 在本轮改动前的基准上已失败。T08 断言“有未结审核的失败节点 + 未决决定”时 `auto_apply_plan` 返回计划，T05 的 `_repair_hold` 按 RFC 第 7 节返回 `open_review`，`test_repair_retry.test_auto_apply_never_reopens_a_held_node` 要求同一结果。应把 decisions 用例改为断言 `(None, "open_review")`，再单独验证手工 `retry_failed_run` 被未决决定拦下。不放宽诊断守卫。
- 状态：已定向自测，待引擎门禁和独立核销。回退参考 `59cd767`。

## 20261218-0730-m6-auto-apply-hold

- 2026-12-18 PST。M6-T09 门禁返修，分支 `baton/55bd1d/m6-t09`，基准 `3c359ea`。门禁失败只有 `test_repair_decisions.DiagnosisAndPendingGuardTests.test_diagnosis_cannot_bypass_hard_limit_or_pending_decision_or_lock`：节点有未结问题且已有未决人工决定时，T08 要求 `auto_apply_plan` 给出计划，再由 `retry_failed_run` 抛 `ActiveRunError` 拦下；T05 的 `_repair_hold` 先返回了 `open_review`。该测试文件在白名单外。
- `diagnosis.py`：运行已有未决人工决定时，`_repair_hold` 不再返回原因。`retry_failed_run` 遇到任何未决决定都会拒绝重试（`db.py` 的 `ActiveRunError: has open human decisions`），引擎把这次拒绝记为 `auto_apply_skipped / retry_rejected` 并附原因，节点不会开新周期，打回和修复计数也不会被重置。没有未决决定时，未结审核、预算耗尽和返修停止照旧拦在诊断层（`test_repair_retry.test_auto_apply_never_reopens_a_held_node` 继续断言 `open_review`）。上一条记录建议改 decisions 用例，该文件不在白名单内，所以不采用。
- `tests/test_repair_recovery.py` 新增 `AutoApplyHoldTests`：同一个未结节点分别在有、无未决决定两种情况下验证。无决定时返回 `open_review`；有决定时返回计划，但 `retry_failed_run` 被拒。两种情况下节点状态、运行 FAILED 状态均不变，也不写 `failure_retried`。
- 验证：指定门禁 8 个模块，加 `test_failure_actions`、`test_diagnosis_retry_note`、`test_p12_policy_handoff`，共 11 个模块 156 项全部通过，无重试和波动。全量门禁待引擎执行。
- 状态：已定向自测，待引擎门禁和独立核销。回退参考 `3c359ea`。

<a id="20261218-063357-m6-host-retry-admission"></a>
## 20261218-063357-m6-host-retry-admission  M6 宿主接管，修复调度恢复、授权、周期和调用计量

- 2026-12-18 06:33 PST。初始提交 b5c2156f，运行 55bd1d 审核 1297 有 25 项阻断问题。T09 已自动自愈两次，宿主接管，阶段完整验收尚未执行。本次修改只在 M6 接手树内。事件 1305、1306 增补直接依赖的历史合约、路由、范围及里程碑测试，保留合法转换和拒绝断言。
- 修复 db.py、engine.py、review_repair.py 的真实调度恢复、指定重试、权限撤销和呼叫作废。恢复已封存的增量时核对原始问题、门禁和本地回执，不重派初始执行者。核对诊断、重试、交还的幂等身份，修正策略更新、归档、版本与暂停边界。report.py 按实际调用身份区分升档、角色接管和未启动调用。源文件和测试详见本次提交。
- 日志在本期外层 evidence/20261217-signoff。修复前 4 个恢复反例、10 个控制反例、计量与越界操作均有失败复现。隔离副本 m6-b5c2156-scheduler-prototype1 的 4 项、m6-scheduler-boundaries-1 的 2 项、m6-select-cycle-final-1 的 1 项分别通过。接手树 m6-control-g1 的 10 项、m6-account-g1 的 21 项、m6-meter-routing-1 的 6 模块 213 项、m6-ops-g1 的 3 项分别通过，各轮部分重叠。
- m6-control-reg1 曾出现一个过期策略期望错误，调整为旧版本拒绝、当前策略明确批准后放行。m6-cycle-guard-1 揭示 5 个直接续用旧周期或缺失候选引用的样本。保留原模型、计量和限制断言，绑定合法新周期及引用后 m6-cycle-guard-2 的 8 项均通过。后续将统一重跑。
- 剩余包括手工交还的实际验证、合入断点回补、检出目录保护以及独立验证。未修改运行时种子、共享主工作树及已完成的阶段记录，回退参照本次改动前的 b5c2156f。
- 状态为宿主处理中，尚未交还。

<a id="20261218-065158-m6-host-recovery-receipts"></a>
## 20261218-065158-m6-host-recovery-receipts  M6 以 Git 回执恢复中断并核验人工交还的每个节点

- 2026-12-18 06:51 PST。继续处理审核 1297，前一批本地提交 a03eac9e。宿主接手不重置已用返工额度。事件 1307 授权对现存 evidence.py 及里程碑模板补强手工增量的传递和逐项核对。当前任务范围没有改变。
- 提交前保留任务候选和内部集成回执，重启先区分已合入、已通过审核、待审、未派发、结果不明，逐项核对分支、提交、树、调用和既有证据。无逐任务审核的任务从 task_merge_prepared 补记，受保护的检出不允许覆盖未封存的修改。对缺少已验证输入的情况继续停止。
- 交还按 Git 差异和实际操作归属，区分路径权限与受影响条款。验证组复用候选门禁并履行审核义务，无原始回执不能通过。重新实现组使用固定 handoff_sha。已通过任务受影响时，里程碑审核材料包含手工增量和逐任务条款，必须提供独立核对结果。使用同一套 Git、SQLite 和脚本化模型恢复样本，保留未选失败任务。
- 外层证据目录 evidence/20261217-signoff。m6-boundary-real-red 中缺失目录报错、无审核任务重复调度、未封存草稿丢失和里程碑中断均已复现。m6-scheduler-real-g1 通过 9 项，m6-merge-boundaries-g1 通过 3 项。m6-handback-real-red 与 m6-handoff-criteria-red 复现无凭据签收、错误起点、门禁改树、缺少交还材料等问题。对应 m6-handback-real-g1 的 20 项和 m6-handoff-criteria-g1 的 1 项均通过。
- 每组定向通过时点不同，整体候选还需统一回归。待补已有里程碑账本交还、审核登录及备用调用、检出占用和端到端检查。回退参考前一批本地提交 a03eac9e。
- 状态为宿主处理中，尚未交还。

<a id="20261218-071856-m6-host-integration-boundaries"></a>
## 20261218-071856-m6-host-integration-boundaries  M6 补齐旧周期交还、审批并发与检出缺失的集成路径

- 2026-12-18 07:18 PST。接续 c74b9bc0，独立审核 1297 的 25 项全部已有针对性改动，待统一门禁及独立核销。此前重试恢复会读取上轮调度条件，审批先于旧协程退出时可能漏掉待复审。对仅交还里程碑、任务已有未结项、登录恢复、无命令待审及剩余工作树登记分别补充真实调度案例。
- 只使用本周期审核和修复进行调度，保留历史编号和未结问题。普通范围批准后复核原候选。已通过或未选的失败任务禁止重新领取。旧里程碑交还按对应事件建立专用目录和新候选，核对旧问题与手工增量。检出丢失时只移除匹配本分支、已封存提交、未锁定且标为可清理的缺失登记。策略版本及交还选项在共享入口严格校验类型。
- 外层 evidence/20261217-signoff。m6-extended-1 共 5 项通过，覆盖审核备用上限、登录、补正耗尽后的批准、占用检出与未结问题交还。m6-reopen-review-red、m6-msonly-red、m6-stale-wt-red、m6-approval-types-red 和 m6-parked-admission-red 已分别复现。修复后 m6-reopen-review-g1 4 项、m6-stale-wt-g1 1 项、m6-approval-types-g1 和 m6-parked-admission-g1 各 2 项通过。
- 旧快照 c74b9bc0 的 30 模块预检中，test_repair_routing 的 6 个初次执行用例错误预置了已有打回状态。改用真正的首次任务作为输入，保留原全部路由、模型及限额断言。m6-bounds-routing-2 共 8 项通过，包含上述 6 项、旧里程碑交还和范围批准实际复审。预检其余模块未全部结束。专用检出后缀随后改用已存事件 ID，完整 SHA 继续参与提交绑定。须在最终候选复核。
- M7-T08 实施前需核对版本切换对历史样例的影响。临时进程内仅为新运行加标记，五个样本从原有全通过到三个失败，涉及 test_engine_poll_and_cleanup、test_repair_contract、test_repair_task_sequences。历史恢复用例仍需真实旧格式，新版使用正式创建入口与独立证据。未改正式默认版本。实测见 m7-activation-isolated.json，静态清单见 m7-fixture-preflight.json。
- 状态为已分组自测，待完整门禁及独立核销。

<a id="20261218-083338-m6-host-closed-outputs"></a>
## 20261218-083338-m6-host-closed-outputs  M6 核销后追加的 7 个断点和交还场景

- 2026-12-18 08:33 PST。审核 1323 核销了首次审核 1297 的全部 25 个原问题，并给出 7 个新增静态反例。按用户授权继续由宿主接管，不派自动执行者。基线 e54fffae。原审核在本地工具启动失败，宿主对每组先在隔离仓库复现再修正。
- 首次任务使用仅新建的分支和工作树，未知结果或未封存输出不能自动重做。终态失败与未确认调用分开存储。仅以本轮已核对的调用和失败证据关闭本次尝试，保留已扣预算及旧候选。显式重试和交还使用按事件隔离的目录，验证或重新实现时保留旧现场。原计划没有命令但有审核席的任务可按无机械门禁路径验证，执行后零测试仍拒绝。
- 里程碑重启先核对未启动证据。内部集成后若只有 gate_started 或首条有效回执，确认原检出已关闭、当前候选和来源匹配后标记中断，完整重建验证轮，拒绝跨轮拼接。精确集成授权按里程碑、问题、周期、策略、操作与路径逐项核查，单独形成审核义务，不转授给子任务。
- 外层 evidence/20261217-signoff 内的 m6-followup-1-red、m6-followup-2-red 和 m6-recent-unsealed-red 记录原反例。m6-followup-1-g1 发现无命令时误读空套件，修正后 m6-followup-1-g2 4 项通过。m6-followup-2-g1 中退款和集成授权通过，仍把中断轮算进有效集合。统一筛选后 m6-followup-2-g2 通过双中断测试。m6-followup-edges 53 项、m6-followup-manual 9 项、m6-unsealed-and-known-g3 4 项通过，覆盖未知调用、真实失败、备用、跨模型、主动交还和明确重试。
- 定向结果有重叠，接下来按本期门禁重跑，再进行独立核对。回退参考 e54fffae。签收凭据和真实客户数据未写入源码。
- 状态为已定向自测，待独立签收和全部门禁。

<a id="20261218-091604-m6-host-recovery-signoff"></a>
## 20261218-091604-m6-host-recovery-signoff  M6 宿主签收前修复四条阻断路径

- 2026-12-18 09:16 PST。提交 6acfa645 的正式门禁 0 和 1 均通过。审核 1346 核销前次 7 项。用户要求只修重大缺陷，非重大问题留档。以下四种情况会阻断恢复、使合法交还失效或令已扣次数无法核销，限定本次签收范围。
- 门禁记录执行归属与命令占用、完成状态。只有旧进程退出、原仓库和分离检出可核对、当前候选不变且没有在途命令时，才重建完整验证轮。使用真实子进程在开始记录和首条回执落库后分别直接退出，留存旧检出。原进程仍活跃或检出含草稿时保持停止。
- 内部集成后失败轮绑定经 Git 回执核实的实际集成提交，保留输入、未结问题、计费状态与失败证据。显式重试以事件 ID 隔离里程碑目录和分支，原草稿保留。自愈启动失败仅核销完整配对、未实际执行的最后一条自愈链，再从此前已验证的集成位置继续同一轮。真实调用、在途、备用成功、身份不符均拒绝退款。
- 隔离复现 m6-1346-red.log 为 4 项、5 个子场景失败。修复后 m6-1346-first-g1 与 m6-1346-heal-g1 各 3 项通过，合并核验 m6-1346-check.log 的 4 项全部通过，用时 249.926 秒。日志均在本期外层 evidence/20261217-signoff。只核验已登记问题，保留全部正式门禁和独立审核，回退参考 6acfa645。
- 状态为已定向自测，待独立核验及正式门禁。

<a id="20261218-092337-m6-retry-identity"></a>
## 20261218-092337-m6-retry-identity  修复连续明确重试后失去原审核依据的阻断

- 2026-12-18 09:23 PST。独立回执 1355 核销了 1346 中的三项，剩余 issue-21710a6439bb931a 标为 blocking。上次比较相邻候选对象时把会随周期更新的 ID 当成了提交身份，导致两次无效回执后无法恢复。只修复这一直接回归。
- review_repair.repair_trigger 以最近经凭据核实的失败集成输出或原审核候选为依据。除周期和候选 ID 外，节点、基线、提交和树都要一致。tests/test_repair_milestones.py 验证两次非法回执和第三次成功、两份草稿、三次独立计数、原问题复核及错误输入拒绝。
- m6-1355-red.log 实际复现两次 Invalid repair JSON 后 pending_milestone_review。m6-1355-green.log 两组测试通过，含集成后重试与人工替代。前一提交为 80b1be69，正式门禁仍由原执行器逐项验证。
- 状态为已定向自测，待原项签收。

<a id="20261218-142000-m7-walkthrough"></a>
## 20261218-142000-m7-walkthrough  Phase 32 四条离线走查与验收对照

- 2026-12-18 14:20 PST 起，分支 `baton/55bd1d/m7-t09`，起点 `54a7511a`。仅新增 `tests/test_repair_walkthrough.py` 并追加本记录和索引。回退本轮可撤销这三处增量。旧 `test_e2e_pipeline` 保留无标记运行第 5 次转计划席的历史断言。
- 首轮指定模块 4 项，3 失败、1 错误。复核和独跑均未通过。本地 CLI 命令只传强度，执行前被 `Worker outside current execution authority` 拦截，交还用例尚无节点状态。模板补传 `{model_name}` 并在子进程对照实际型号。另一次直接串行复查首项通过，后 3 项建库报 `missing config value GIT_CONFIG_VALUE_0`。Windows 恢复空环境值后 Git 配置对不完整，临时仓库显式隔离继承配置。
- 加入归档检查后，正常、升档和交还通过，格式恢复在归档中核对未决决定失败，复核同样失败。原因见 `db.py::_list_open_decisions_in_conn`，归档时查询明确过滤待办。修正后分别断言归档时操作列表为空、SQLite 的 open 行全字段不变、解档后同一决定重新可见。版本错误只注入临时库的副本，保留运行库和 Git 引用。

### 走查方法和证据位置

四例各用临时 Git 仓库、用户目录、凭据路径及随机回环端口。通过 `/api/runs/repair-preview` 和 `/api/runs/start` 创建，校验 `run_created.repair_contract=1`、确认快照和同 ID 重放。仅记录守护进程启动请求，由测试进程直接调用 `execute_run`，恢复时重建引擎。就绪状态和目录档位为固定样本。所有席位使用本地 Python CLI 子进程，型号均为模拟标签。

| 用例 | 可复核事实 | 证据 |
| --- | --- | --- |
| `test_normal` | 计划、首做、任务审核、里程碑审核共 4 次，无返修和升档 | `role_invoked` 与 `role_completed`、待签收归档 |
| `test_upgrade` | 不匹配快照返回 409，未建运行。计划首次 429，首次写越界，第二次被机械拦截。随后两次小修打回，同一 B001 从新增、仍开到解决，第二轮 Luna Medium → High。共 11 次，其中计划 2、首做和自愈 3、返修 2、任务审核 3、里程碑审核 1。计划席从未执行 | `quota_rate_limited` → `whitelist_violation` → `mechanical_gate_caught` → 两次 `task_review_rejected` → `task_step_up.call_id` → 任务及里程碑通过 |
| `test_handoff` | 专家 High 已到上限，2 次有效打回只派发 1 轮返修。停止时已调用 5 次，B001 未结。归档恢复后在接管检出提交，交还时任务仍未通过。只增加任务和里程碑审核，共 7 次 | `repair_routing` 末项为 `no_eligible_upgrade`、空目标。交还 SHA 等于复核候选 |
| `test_format` | 无效 JSON 后补正一次，再错进入人工等待。有效打回与返修均为 0。解档后通过 `resolve` 批准重审，三次任务审核对应同一候选，只采纳一次。共 6 次 | `review_invalid` 的 correct、wait，`run_decisions`、`review_retry` 与最终审核 |

`assert_dispatch` 对照子进程临时 `calls.jsonl`、事件用途、型号、候选和调用键。`delivered` 核对任务详情、SQLite 节点、门禁和审核候选、运行结果引用及最终树，使用原始 SHA 反查错误交付证明。四例均止于 `READY_FOR_FINAL_GATE`，结果分支相对 main 只增加 `greeting.txt`，内容为 `Hello world`。人工签收前 main 的 SHA 保持起点。临时目录随测试清理，保留上表和可重放断言。

### 版本交接演练

- 另在交还用例的隔离仓库用 `git archive pre-rfc-p32-20261215 src/vibebaton` 取出旧版 Python 源码（`6185cf0`）。在隔离前读取标签，避免临时 Git 配置隔离后仓库所有者校验拒绝访问。旧版子进程核实模块路径后创建无标记 PAUSED 记录。SQLite backup 复制无返修表的库，新版连续两次打开，按旧契约恢复至 RUNNING，生成战报后暂停归档。同库由正式入口创建谱系 v1。
- 交还前将新版 FAILED 库另存并排除出旧版交接清单。旧版只打开旧库副本，读历史战报、恢复、暂停、归档并新建到 PENDING。复查新版副本的 49 条事件和节点状态不变，B001 仍开，两个候选引用核对成功。旧记录没有新状态。兼容引擎继续交还至待签收。未将任何备份覆盖到原库。
- 这是人工分库交接。旧版 `StateStore.claim_run_execution` 未识别 v1 标记，不能靠它自动拒绝未结束的新版运行。实际切换前停收新任务，逐一核对所有未结束和可恢复的运行，保留其库、工作树、引用和证据，交兼容版本走完、人工交接或明确终止。核对无冲突后才可整组切换 Studio、守护进程、CLI、MCP 和种子。未演练生产切换或旧版直接接入混合库。

### AC01–AC38 证据对照

表中短名 `X` 指向 `tests/test_repair_X.py`。本轮只执行 `walkthrough`。标为“部分实测”的行只覆盖表内所述样本，其余组合待引擎核验。“待核验”给出已有回归位置，不计入本轮通过数。历史依据见 [M1](#20261215-164029-p32-m1-store)、[M2](#20261215-201116-p32-m2-review)、[M3](#20261217-064800-m3-routing)、[M4](#20261217-105705-m4-scope)、[M5](#20261217-221247-m5-owner-verification)、[M6](#20261218-0500-m6-recovery-entry)。

| 编号 | 核对内容和证据位置 | 本轮状态 |
| --- | --- | --- |
| AC01 | `issue_history` 三轮新旧问题、复发和同名隔离。走查升档保持同一 B001 | 部分实测 |
| AC02 | `verdicts`、`review` 分级、空拒绝、矛盾结论及范围修订 | 待核验 |
| AC03 | `walkthrough.test_format` 无效 JSON 一次补正后等待、原候选重审。其他异常见 `review_calls` | 部分实测 |
| AC04 | `review_calls` 传输、模板、备用与认证。走查的 429 发生在计划阶段 | 待核验 |
| AC05 | `walkthrough.test_upgrade` 两次有效拒绝只升一次。无自愈的 3 执行、3 审核见 `task_sequences` | 部分实测 |
| AC06 | `thresholds`、`takeovers` 重大返工和回归提前接管 | 待核验 |
| AC07 | `walkthrough.test_handoff` 无合格目标不扣第二轮。预算矩阵见 `thresholds`、`milestones` | 部分实测 |
| AC08 | `walkthrough.test_upgrade` 确认席位同型号升档。锁定、备用和冷却见 `choices`、`routing` | 部分实测 |
| AC09 | `takeovers`、`engine` 专家漏修、依赖阻断和一次合入 | 待核验 |
| AC10 | `takeovers`、`task_sequences` 逐入口接管及复审责任 | 待核验 |
| AC11 | `task_sequences` 场景、精简流程和旧版样本 | 待核验 |
| AC12 | `milestones` 两轮里程碑修复和结果引用时序。走查升档发生在任务层 | 待核验 |
| AC13 | `scope` 仅修阻断项，拒绝顺手修改及回执不符 | 待核验 |
| AC14 | `paths`、`permissions`、`git` 精确授权与 Git 操作。走查首次越界未进入结果树 | 部分实测 |
| AC15 | `delta`、`scope` 完整增量和疑点说明 | 待核验 |
| AC16 | `criteria`、`gate_suite` 长条款、漏回执、验证轮和零测试 | 待核验 |
| AC17 | `walkthrough.delivered` 任务、里程碑、结果树一致，错误交付 SHA 被拒。冲突和分支移动见 `merge` | 部分实测 |
| AC18 | `walkthrough.assert_dispatch` 核对重试、补正、升档的实际调用。限额与缺费用见 `usage` | 部分实测 |
| AC19 | `restart`、`recovery` 进程中断、并发及合入回执对账 | 待核验 |
| AC20 | `walkthrough.test_handoff` 人工提交后仍需复审。指定重试见 `retry`。实际恢复抽屉缺少新版选项 | API 部分实测，界面待修 |
| AC21 | `walkthrough.unsigned` 签收前 main 不动。审批、诊断及挂账见 `decisions`、`permissions` | 部分实测 |
| AC22 | 上述旧库演练和 `walkthrough.archive_and_restore` 拒绝未知或矛盾版本。普通 v1 和引用释放见 `archive` | 部分实测 |
| AC23 | `surface`、`evidence`、`web/src/components/guided/repairPreview.test.ts`。预览、重放与任务详情已查，浏览器战报首过率与打回历史不符 | 发现偏差，待修 |
| AC24 | `walkthrough` 四例及下列浏览器记录 | 自动化 4/4，浏览器四例已检查，界面偏差待修 |
| AC25 | `capabilities`、`choices` 目录冲突、同榜与别名 | 待核验 |
| AC26 | `capabilities`、`surface` 核实强度来源、提供方清单和命令模板 | 待核验 |
| AC27 | `walkthrough.launch` 快照开关不匹配返回 409，同 ID 只启动一次。目录漂移和子运行见 `surface` | 部分实测 |
| AC28 | `usage`、`recovery` 触顶续跑基线和累计消费 | 待核验 |
| AC29 | `walkthrough.test_format` 明确审核重试用途，携带决定 ID 和策略版本。其余权限见 `decisions` | 部分实测 |
| AC30 | `retry` 多节点定向重试和幂等性。恢复抽屉缺少新版任务选择所需的输入 | 多节点待核验，界面待修 |
| AC31 | `handoff` 部分交还、未改节点与共享文件。走查仅单节点 | 多节点待核验，界面待修 |
| AC32 | `paths`、`git` 字面文件名、大小写和重命名两端 | 待核验 |
| AC33 | `walkthrough.archive_and_restore` 失败、等待人工、待签收的归档副本。暂停、引用丢失及依赖见 `archive` | 部分实测 |
| AC34 | `issue_history.test_ac34_unresolved_b_and_raw_evidence_survive_empty_new_blockers`。升档例第二轮无新增，旧项仍开 | 部分实测 |
| AC35 | `evidence` 历史命名、最终通过后仍标记及可信事件来源 | 待核验 |
| AC36 | 旧库恢复和新版正式创建见演练。代审见 `evidence`，源码、wheel 与临时种子见 `distribution` | 部分实测 |
| AC37 | `evidence`、`takeovers` 相同型号不同职责、独立复审。走查同型号的两个审核席不代替同型号接管 | 待核验 |
| AC38 | `task_sequences`、`milestones` 返修中再次门禁失败及原基线。走查机械失败在初审前 | 待核验 |

### 隔离浏览器观察

- 内置浏览器连接不可用。使用已安装的无头 Chrome、临时用户目录和 Vite 开发服务，仅访问本机回环地址，前端缓存写入临时目录。浏览器由页面中的临时测试脚本操作控件，按可见文本和控件状态核对。未构建前端。Chrome 独立 GPU 进程启动失败，改用进程内 GPU。首次拦截同步接口时误拦 `syncSplashMotion.ts`，收窄为 API 请求后页面正常。预检遇 403 后按测试端口配置开发来源。未连接外部服务。
- 通过 API 发车后进入对应 Studio 运行页。初次访问正常和升档的签收页时，页面自动请求 `/translations` 的通俗解释，额外启动本地脚本，末次候选比对报错。测试环境设置 `VIBEBATON_OFFLINE_BRAINSTORM=1` 并清除宿主运行标识，保留调用数断言。模拟环境的本机工具状态栏仍显示没有可用编码工具，不能据此确认真实客户端就绪。
- 正常例进入 Final Sign-Off，显示 1/1、1 个改动文件及不同的起点和结果。点击收起并展开内嵌战报，正文可见性为真、假、真。报告显示审核 2 次、返修 0 次，未报费用标为 unknown。示例门禁只检查前缀，未绑定完整 RFC 条款，签收摘要仍提示该条待检查。
- 升档例的签收页保留 Flagged in review 和 Reworked，机械拦截显示 1 次。**AC23 发现统计不一致，待宿主处理**。重放 `test_upgrade` 到待签收，打开战报，只有一个普通任务，已记录两次有效打回和两轮返修，但 Bulk Worker First-Pass Rate 为 100.0%，任务表打回为 0。`src/vibebaton/report.py` 的 `routine_first_pass` 和任务表使用 `review_reject_count`。应对照 v1 的实际拒绝历史复核这两处口径，保留旧版报表兼容性。本任务无权修改报表。
- 交还例显示 FAILED、`no_eligible_upgrade` 和 Terra High。点击 Manual takeover 展开接管区，可见先编辑、提交再交还的提示。提交前按钮禁用，未写交还事件，调用保持 5 次。**AC20、AC30、AC31 的前端接入待修**。页面找不到 `handoff-rerun-verify`、`handoff-rerun-rerun` 和提示。核对 `web/src/components/guided/ContextDrawer.tsx` 的 `FailedRunDecisionPanel`，调用 `FailureRecoverySection` 时缺少 `repair`。`FailureRecoverySection.tsx` 仅在 `repair?.contract === 1` 时取失败任务，否则使用空列表，跳过定向选择和交还选项。API 交还已验证，页面选择未通过。两文件均在白名单外。
- 格式异常例在等待时看到 `review_invalid/json`，审批卡说明只重新审核原候选。选择批准后按钮为 Approve，再选拒绝后批准取消，按钮为 Reject and pause the run。未提交页面选择，待办仍在、无决定事件。英文界面中诊断正文仍为中文。实际恢复由隔离用例通过 API 完成。

### 检查范围与交接

- 最终源码运行 `python scripts/run_tests_parallel.py test_repair_walkthrough`，1 模块 4 项首跑通过，418.926 秒，退出码 0。零测试模块 0，未派发 0，跳过 0，模块重试 0，FLAKY 0。脚本内模拟的 429 重试只计入走查调用。未改动旧四级测试。
- 离线解释开关生效后分别收起、再展开正常和升档页的内嵌战报，脚本调用保持 4 和 11 次。升档页明细有第二轮 `repeated_rejection`、`valid_rejects=2`、`repairs_used=2` 和 Medium → High，通过后连续打回数归零。该历史与上面的首过率摘要不一致。
- 第二次模块运行中，首跑和立即复核均因归档断言失败。修正后的独跑通过，脚本汇总 4 项、1 个 FLAKY 模块，合计 773.641 秒。该轮不同进程读到的测试版本不同，单列保留，另以最终源码从头执行指定命令。
- 本轮未发现独立基线测试失败。历史 M6 的 `test_repair_decisions` 冲突和后续处理见 [恢复记录](#20261218-0500-m6-recovery-entry) 和 [修正](#20261218-0730-m6-auto-apply-hold)。本轮未重跑这些模块。
- 引擎待执行并等待完成的集成门禁为 `python scripts/run_tests_parallel.py`、`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`。由宿主按集成提交补记结果及零测试、跳过、未派发、重试、不稳定项和独立基线失败。AC 对照表的待核验项、双语一致性、发车控件完整操作、安装包和临时种子加载尚未在本轮验证。
- 真实模型验证尚待单独授权。建议先在新隔离仓库只验正常流程，最多 4 次，人工核对账单后再决定是否测升档、交还、异常恢复，分别最多 11、7、6 次，合计上限 28 次。建议总预算 30 美元、累计模型时间 45 分钟，触及任一上限即停，无法确认计费时不派发。真实服务不主动制造限流。未调用产品真实模型，未发布、未合入 main，未更新 README 或在用种子。
- 状态为本任务已自测，待用户验收。主机侧先复核战报及失败抽屉两处问题，修复后重走升档和人工交还页。用户最终核对发车授权范围、实际升档和停止理由、返修记录、交还选择及签收前后的分支，保留签收和发布决定。

<a id="20261218-153900-m7-gate0-repair"></a>

## 20261218-153900-m7-gate0-repair  M7 定向门禁 gate-0 修复：新版契约默认启用后的旧样本与断言

- 2026-12-18 15:39 PST，分支 `baton/55bd1d/ms-m7`，起点 `cdec6674`。范围限于阻断项 gate-0 列出的 16 个模块。只改测试，未改 `src/`。回退即撤销本轮 6 个测试文件和本条记录。
- **复现。** 并行脚本跑阻断命令，`test_case_export`、`test_diagnosis_milestone_facts`、`test_failure_diagnosis`、`test_guided_session_api` 失败，提前结束，8 个模块未派发。补跑后又发现 `test_signoff_diff_api`、`test_role_invoked_artifact_key` 失败。直接 `python -m unittest` 时 `test_guided_session_api` 大量报 `missing config value GIT_CONFIG_VALUE_0`，原因是本机 Codex 注入的 `GIT_CONFIG_*` 含空值，并行脚本已有防护，不属本次失败。
- **共同根因。** M7-T08 让所有新建运行写 `repair_contract=1`，并用 `fx.legacy_sample` 把手工伪造状态的旧样本改回旧契约，但这些模块未同步。
  - `test_diagnosis_milestone_facts` 的 e4dcb6/P19 样本、`test_case_export` 的 panel 历史导出与 `TestGraphAndTraceSynthesis` 两个手写时间线、`test_signoff_diff_api` 依赖未登记的旧 `M1-T1_review_1.json`：均为手写历史，标为旧契约。新版诊断以账本为准、导出只保留元数据、签收只认登记证据，这些行为由 `test_repair_evidence` 覆盖，没有放宽。
  - `test_failure_diagnosis` 的 codex 模板没有 `{effort}`，新版按 RFC 第 1、3 节拒绝无法表达强度的目标，执行者被 `Worker outside current execution authority` 拦下，失败模型集合为空，诊断改选了执行者自己的型号。测试模板补 `-c model_reasoning_effort="{effort}"`，断言不变。
  - `test_guided_session_api`：未确认时服务端保存 `allow_repair_effort_step_up=false` 和自建的 `repair_snapshot` 基线（RFC 第 3 节）。默认发车断言改为精确比较并核对基线关闭、工作区一致。修订子运行按 RFC 不继承这两项，断言改为子运行等于父运行去掉这两项，父运行仍须带基线。原 409 `RUN_BUSY` 是首个子测失败后未释放仓库的连带结果。
  - `test_role_invoked_artifact_key` 走真实 `engine.create_run`。原用例标为旧契约，保留旧格式 `{"artifact_key": ...}` 断言。新增新版用例：确认 `run_created` 带 `repair_contract=1`，执行、门禁返修各自的 key 与 `purpose`，审核 key 以 `review_` 开头、以本次 `call_id` 结尾，每对 `role_invoked/role_completed` 的 `call_id`、`purpose`、`artifact_key` 一致，每个 key 都有提示文件。为让新版运行走到签收，fake 命令模板加 `{model}`，脚本审核按材料的 `delta_present` 和 `suspicious_ids` 回答，与走查用例写法相同。
- **验证。** `python scripts/run_tests_parallel.py` 加阻断项的 16 个模块：16 模块 383 项，0 失败，跳过 1，退出码 0。`test_guided_session_api` 首跑 1 项失败、复核通过，记 FLAKY。
- **遗留风险。** FLAKY 为 `test_duplicate_key_recovers_one_run_and_one_session_across_servers`：8 路负载下 4 个并发同键发车之一返回 500，栈为 `db.create_lineage_run` 的 `BEGIN IMMEDIATE` 报 `database is locked`。该事务持锁期间运行 `prepare` 的 Git 快照，忙等上限 10 秒。独跑 5 次全部通过。M7 未改这段锁设计，本轮不改，待宿主决定是否单独处理。
- 前端检查、`test_repair_evidence`、`test_repair_distribution`、`test_repair_walkthrough` 等其他检查项未在本轮重跑，本轮未改源码和共享夹具。全量 Python、`npm --prefix web test`、typecheck 和 build 留给引擎门禁。状态：已定向自测，待引擎门禁。

<a id="20261218-163000-m7-fix3"></a>

## 20261218-163000-m7-fix3  M7 终审三项阻断：失败恢复与签收接线、v1 战报打回数、场景执行授权

- 2026-12-18 16:30 PST，分支 `baton/55bd1d/ms-m7`，起点 `97bf37b2`。范围限于终审 `issue-eb1045990dac439a`、`issue-a85a1a7b6e3bdbd4`、`issue-8ec2e316821fb982`。未调整任何 `legacy_sample`，未改门禁配置。回退即撤销本轮源码、测试和本条记录。
- **失败恢复与签收接线（AC20、AC30、AC31）。** 根因是 `FailedRunDecisionPanel` 和 `GuidedSignOffPanel` 都没有收到 repair 状态。新增 `useRepairSummary(runId, events, client)`，由 `GuidedWorkbench` 对当前运行的事件计算一次，传给失败抽屉的 `FailureRecoverySection` 和签收页的 `SignoffDiffViewer`。实时快照只保留最近 200 条事件，可能丢掉 `run_created`（契约版本），窗口满时改读 `getRun` 的完整历史；读回前返回 `null`，恢复区不显示，避免 v1 运行退回旧的整批重试。签收页没有差异查看器时也显示未结项。`summarizeRepairFailures` 对 `failure_retried` 的 `milestone_ids` 同样清空停止原因和轮次，覆盖人工交还重开里程碑的情形（终审 nitpick 3）。
- **v1 战报打回数（AC23）。** `tasks.review_reject_count` 在 v1 是 `valid_rejects` 投影，通过后归零。v1 运行的战报改按 `review_issues_updated` 中有效结论为 `MINOR_FIX` 或 `MAJOR_REWORK` 的次数统计每个任务的打回，跨周期累加；格式补正、无效输出和 `PLAN_AMENDMENT` 不计。首过率和任务表都用该值。旧运行和 `tasks.review_reject_count` 的口径不变。
- **场景执行授权（AC08，Phase 22 回归）。** 发车预览原只按无领域的后端样本生成 `task:bulk_worker`、`task:critical_executor`、`milestone:`，冻结时前端和文案的场景席位都被交集丢弃。预览现在为每个执行角色另生成 `task:<role>:<domain>`，为里程碑生成 `milestone:<domain>`；执行角色取配置中除规划、审核、终审外的全部角色，自定义执行角色不再得到空授权。冻结时任务按自身角色和领域、里程碑按自身领域取交集，缺对应键的旧快照仍回退到原键。授权仍只来自发车时确认并绑定的快照，未从当前配置扩权。确认区对与角色其他行相同的领域行去重，不同的行标出领域名。
- **放弃的方案。** 未采用让 `_within_launch` 对场景席位改比 `scenes_digest`：场景起点的升档路径用户没有在确认区看到过，只比摘要会把未展示的升档也放行。
- **验证（均为定向）。**
  - `python scripts/run_tests_parallel.py test_repair_walkthrough`：5 项通过（新增 `test_scene`），451.7 秒，退出码 0。`test_upgrade` 断言中英文战报首过率 0.0%、打回 2，`tasks.review_reject_count` 仍为 0；`test_normal`、`test_format` 断言 100.0%、0。`test_scene` 用正式 `POST /api/runs/start` 发车，`frontend_bulk` 目标与阵容不同，首次执行即调用场景目标、没有 `scene_fallback`，冻结席位不超出确认的 `task:bulk_worker:frontend`。把 `engine.py` 临时换回 `97bf37b2` 版本重跑 `test_scene`，执行落到阵容的 `gpt-6-luna@medium`，失败，随后恢复修复版。
  - `python scripts/run_tests_parallel.py test_repair_surface`：18 项通过。新增用例覆盖前端、后端、文案场景席位、自定义角色 `docs_writer` 的冻结和里程碑各领域计划。
  - `python scripts/run_tests_parallel.py test_repair_evidence test_report_telemetry test_scene_mode_engine test_repair_routing`：4 模块 137 项通过。
  - `npx vitest run`（`web/`）指定 13 个文件：`repairPreview`、`FailureRecoverySection`、`GuidedWorkbench`、`SignoffDiffViewer`、`GuidedBrainstormStep`、`GuidedSignOffPanel`、`ContextDrawer`、`GuidedLaunchBar`、`GuidedDecisionModal`、`api/client`、`api/diagnosis`、`liveRunGraph`、`liveEvents`，全部通过。新增：工作台用真实 v1/旧版事件把 repair 状态传给失败抽屉和签收页；200 条窗口时先为 `null`、读回完整历史后才给出；真实 v1 事件下出现失败任务清单、定向重试和 `handoff-rerun-*` 选项。
  - 修复过程中误跑过一次 `tsc --noEmit`，发现并修正了本轮新增代码的一个类型错误；正式 typecheck 结果以引擎门禁为准。
- **未验证。** 全量 Python、`npm --prefix web test`、typecheck、build 待引擎门禁。未重跑浏览器走查（按要求由宿主复验）。发车锁内预览调用次数增加（每角色 4 份、里程碑 4 份），未测并发发车时长；终审 nitpick 6 提到的锁等待风险仍在。状态：已定向自测，待引擎门禁与宿主复验。

<a id="20261218-171939-m7-repair-rounds"></a>

## 20261218-171939-m7-repair-rounds  交还页按实际派发显示返修轮次和停止原因

- 2026-12-18 17:19 PST，M7 在两次自动返工后由宿主接管。独审事件 1520 核销前一版三项阻断，保留 `issue-4c85a0fb2d5799e6`。Opus 5.5 High 只读判断限于恢复面板和对应测试。基线为 `d7c408c5`。
- 在 AC24 的人工交还场景，两次有效打回后只成功派发过一轮。第二轮因没有合资格的升档目标而停止，页面错报已用 2/2，未显示停止原因。原因是 `FailureRecoverySection.tsx` 把计划轮号当成了已用次数，又漏读结果事件。
- 改为读取计划与结果的 `repairs_used`，仅对明确停止的结果显示过滤后的原因。恢复面板补足无合资格目标、锁定、冷却超限的中英文提示。旧版已派发事件只有在明确带有实际目标且缺少用量字段时才使用已派发轮号，重复投递不累加。保留原有样例、显式重试清零和问题复核。
- 定向回归 `FailureRecoverySection.test.ts` 修复前新增 4 项失败。第一版暴露旧样例缺少用量字段，补充兼容条件及反例后 41/41 通过。TypeScript 仅对这两个文件逐个读取语法和语义诊断，均为 0。无全项目检查。
- 隔离浏览器使用脚本化提供方和实际事件，看到 T1 的 B001、已用 1/2 和无合资格升档目标。只复核交还后仅登记一次，调用从 5 次增至 7 次，复核原提交并到达待签收，旧停止提示消失，主分支未动。前一版的升档走查也已在浏览器核对常规任务首过率 0.0%、打回 2 次。证据位于本机阶段目录 `evidence/20261218-m7` 下的 `ui-r12`、`ui-d7c408c5` 与 `r12-*.log`。
- 状态为已定向自测，待 M7 审核节点核验和用户验收。补交不重置自动返工额度，保留七项原检查。不在本修复中调整产品的 CLI 流式解析或并发锁。

<a id="20261218-191335-m7-gate-1549"></a>

## 20261218-191335-m7-gate-1549  签收、超时重试及修订流程的三处测试夹具

- 2026-12-18 19:13 PST。M7 宿主接管，Opus 5.5 High 根据门禁原始证据限定修复范围。回退参照 `971b9ac5`。该候选 1541 独审通过，定向前端 8 个文件 563 项通过。1546、1549 的 Python 全量检查 4156 秒后未通过，286 项已执行，3 模块失败，未调度 266 模块，后续门禁未执行。
- `test_final_gate_background.py` 中同一人工交付可多次提交，改为每条运行在启动时仅标记一次旧样本。保留旧样本新鲜度校验、撤销和再次批准的全部断言。
- `test_failure_actions.py` 原替身没有 `capture_command_errors` 参数，进入命令前就报错。仅替换实际命令执行，保留真实套件和启动回调，额外断言命令和日志存在，仍核对首次 1800 秒、批准后 3600 秒和最终待签收。
- `test_lineage_e2e.py` 的两条最终失败用例移除固定总等待后各自完成，四段真实引擎等待最长 98.81 秒，观测到的最长事件间隔 12.06 秒，所有线程、临时目录均清理完成。测试改为在引擎仍存活且 60 秒没有新事件时判失败，保留状态、Git 结果、单活、时序诊断及线程结束检查。未改产品执行时限。
- 实际执行上述三模块中最终失败的 5 条用例，3/3 和 2/2 通过。另用受控线程验证持续进展和停滞两个分支。证据在本机阶段目录 `evidence/20261218-m7` 下的 `opus-high-11`、`r13-gate-timeout-red.log`、`p3-local-evidence.json`、`p12-first.log` 和 `p3-progress.log`。未手动运行全量。状态为已定向自测，待新提交独立审核、全量门禁及用户验收。

<a id="20261218-213933-m7-gate-1577"></a>

## 20261218-213933-m7-gate-1577  M7 限流、会诊和通知的模拟运行与交付校验

- 2026-12-18 21:39 PST。回退基准 `f750c706` 在 1571 通过独审，审核节点 1574–1579 的 Python 全量在 6067.7 秒后因 3 个模块失败而终止。48/278 个模块已派发，45 个通过，其中 2 个复核通过，230 个未派发。没有执行时限中断。自动额度为 2/2，由宿主按 Opus 5.5 High 第 12 次只读判断修复。
- 限流模拟命令补齐模型参数。模拟会诊单独返回报告，审核仍按实际候选核对。通知测试在工作者取得执行位置时模拟冷却，在候选合入时触发冲突，保留实际冲突处理和通知检查。以上都走新版执行路径。
- 通知失败用例原先把前置 Git 工作算进 30 秒。独跑诊断 665 次 Git 调用合计 27.01 秒，最长 0.69 秒，门禁中通知本身在同一毫秒返回。现在通知仍限 30 秒，另验 30 秒无新事件和 300 秒测试总保护。模拟卡住的引擎及通知均按预期报错。运行中的命令时限未改。
- 会诊中被替换的里程碑、手填待签收结果和没有真实 Git 仓库的调度夹具缺少新版交付凭据。仅对复现的手工样本在创建后显式使用旧版契约。防止分支切换用例在执行者未启动时误过。真实创建、权限、交付检查和所有原断言保留。12 个测试文件的 120 个测试方法未删改名称，原 785 次断言调用均保留，新加 3 次。
- 已执行 19 个原失败用例、2 个同根 CLI 与 REST 会诊用例、12 个手工样本与调度用例，共 33 项全部通过。HTTP 静态文件服务用例复用独立工作树已有产物，临时副本已清理。未单独运行全量、类型检查或构建。证据在阶段目录 `evidence/20261218-m7` 下的 `opus-high-12`、`g1577-*.log`、`g1577-*.json`。未改产品实现和注册命令。状态为已定向自测，待独立签收、正式门禁及用户验收。

<a id="20261219-000045-m7-gate-1602"></a>

## 20261219-000045-m7-gate-1602  M7 手工待签收样本和工作树预设的合并目标

- 2026-12-19 00:00 PST。基准 `7d1c1c85` 在 1589 通过独审，正式第 4 项 Python 用时 5504 秒。事件 1602、1606 确认 66/278 个模块已跑，两个模块共 16 例失败，212 个模块未派发。3 个模块复核或独跑后通过，保留原记录。自动返工 2/2 已用完，宿主按 Opus 5.5 High 的必要性判断处理。
- 打开视图的 15 个测试都在准备样本时直接设待签收状态。同样错误在目录、收件箱、运行沿革及归档的 6 个具名用例上分别独跑复现。仅在新建手工待签收样本时使用历史契约。活动记录沿用同一个样本跑完六种状态，后建的终态记录不变。实际运行继续强制检查交付证明。
- 工作树预设直接执行任务，缺少启动时的主分支和交付分支信息。补齐后，目标校验又暴露了手写里程碑分支与登记值不符。High 确认后按 M1 取实际分支。保留新版合并校验、两次调用、真实 Git、命令验证、恢复事件及最终文件检查。6 个文件中原有 60 个测试方法和 321 处断言全部保留，产品实现和门禁未改。
- Windows 修复前 22 个具名用例用时 37.29 秒。独立 WSL2 内存目录使用相同原提交、相同分组与历史基准，失败 ID 和异常一致，执行 3.43 秒，端到端 8.83 秒。修复后 Windows 21 项通过，最后一项在改用登记分支后独跑通过。未另跑全量。证据见阶段目录 `evidence/20261218-m7` 的 `opus-high-13*`、`g1602-*`，待独审、正式门禁及用户验收。

<a id="20261219-003751-m7-wsl-fixtures"></a>

## 20261219-003751-m7-wsl-fixtures  M7 同一候选的 WSL2 复核与测试数据修复

- 2026-12-19 00:37 PST。上一提交 `d573b3b8` 的 Opus 5.5 XHigh 1615–1616 签收，正式节点 1620 开始。Windows 前三项通过。同一提交 WSL2 8 路、重型 4 路，在 141.85 秒内执行了 278 个模块，含 4139 条用例和 44 条跳过，18 个模块 34 例独跑仍失败，事件 1625。用户确认明显提速后无需 Windows 重复全量。事件 1627 的 Windows 重复任务在启动子测试前取消，退出 15，1634 记为未通过，不能当成 Windows 测试失败例或通过证据。
- Opus 5.5 High 限定按复现结果处理。26 个用例涉及旧版归档、合成状态和调度桩，或真实运行的审核替身。旧记录测试仅在新建手工样本时声明历史契约。无 Git 的日志派发桩补计划后仍被执行授权拒绝，原日志断言保留。两个真实运行把模拟边界移到 CLI，保持引擎的候选、审核、合并和审批。
- 双执行者冲突用例初次验证因模型参数在重载时丢失，接着两个本地替身共用一个位置，互相等待各 20 秒。仅该用例的临时配置持久化模型占位和两个模拟位置，不改真实并发。补齐原 5 个字段之外的用途、轮次和候选编号，严格核对绑定。共用配置方案超出交还路径，未采用。13 个测试文件中 180 个方法保留，断言 789 处中 788 处原样、1 处加强，另加 6 处。
- 与本次变更逐文件相同的临时快照 `892a3e2c` 上 26 个具名用例通过，14 个审批模块 104 例通过，两组有重叠。冲突走查两位执行者各一次请求和完成，分别写入不同内容，0.617 秒进入等待，原来的审批、幂等和恢复检查通过。未模拟时命令仍以 1 退出，P9、P10 临时仓库入口正常。未重跑前端或其他全量。
- 另 5 个模块的 8 例与 Windows 接口、链接、打包或前端工具有关，需在同一新提交上做原生验证，WSL 跳过项须逐项核对。证据见阶段目录 `evidence/20261218-m7` 下的 `gate-1620-wsl`、`g1620-*` 及 High 15–19。未修改产品、主目录、登记命令或 Defender。待独立签收及正式门禁。

<a id="20261219-010640-m7-cross-platform-mount"></a>

## 20261219-010640-m7-cross-platform-mount  M7 合并冲突临时仓库验证共享依赖链接

- 2026-12-19 01:06 PST。上一提交 `78d114d1` 经 Opus 5.5 XHigh 1643–1644 签收，同一运行的前三项通过。第 4 项 1654 耗时 185.55 秒，278 模块共 4139 例，4124 通过、8 失败、7 两侧均跳过，1661 如实未通过。原 26 例均已恢复。WSL2 执行 71.34 秒，含准备约 72.62 秒，Windows 补测 15 模块 202 例。两侧各自保留完整回执。
- 三个冲突用例各执行三次，九次在原第 171 行的原始 Git 状态都只有 `?? web/node_modules`。Windows 的目录联接可被原来的尾斜杠规则匹配，POSIX 符号链接不能。按 High 20 限定，仅在测试临时仓库中去掉该规则的尾斜杠。原有 73 处断言全部保留，新增 7 处，核实联接或符号链接类型、真实目标、目录唯一且为普通文件、文件字节及产品的改动列表。未修改产品或项目的忽略规则。
- 后五个失败涉及模拟 Win32、Edge 路径和 WSL 中没有 bdist_wheel、npm。四个模块在 Windows 的 25 个用例全部通过，ID 逐一对应。下次正式执行前先固定这四个归属 Windows，明确记录 Linux 未覆盖。其余模块保留 WSL2 检查，Windows 另补冲突模块和 WSL2 跳过用例所在的模块。实际失败不得由另一端结果抵消。两边都跳过的 7 例涉及真实运行库、工具档位表或 Docker，保持原有条件并单列。
- 定向验证快照 `63c280a3` 与本次测试代码一致。WSL2 四例首跑通过，模块耗时 3.01 秒，含准备约 8.04 秒。Windows 同一工作树内容四例首跑通过，162.30 秒。两侧用例 ID 相同。证据在阶段目录 `evidence/20261218-m7` 下的 `platform-78d114d1`、`g1654-verified*`、`opus-high-20-execution`。未执行额外全量，待新提交独立签收和正式七项检查。

<a id="20261219-012055-m7-guided-loop"></a>

## 20261219-012055-m7-guided-loop  M7 向导启动前的修复预览与工作区校验

- 2026-12-19 01:20 PST。候选 `7da46c6c` 由 Opus 5.5 XHigh 在 1670–1671 签收，正式前四项通过。Python 全量 1681、1690 共 240.58 秒，其中 WSL2 65.08 秒。278 个模块的 4139 个测试 ID 与先前完全一致，4132 通过，7 因原有条件跳过，两端均无重试或失败。4 个 Windows 模块 25 例都已运行，合并冲突两端各 4 例通过。按上次清单分配及补测，没有重复跑 Windows 全量。
- 第 5 项 1683 前端全量中 197 个文件通过，一个文件 4 例失败，3131 例通过。1691 为未通过。单独运行同一文件也是 4 例失败，26 例通过。三例的模拟客户端缺少启动确认时的修复预览，一例把预览和启动都当成启动，误判请求次数。按 Opus 5.5 High 21 筛选，1698 为 T08 精确登记该测试文件。
- 只改 `guidedLoop.test.ts`，按请求的工作区及开关提供预览。真实客户端测试把预览和启动分成两条路由，逐个核对方法、顺序、源工作区和总次数，切换工作区后仍拒绝启动。保留重放同键、只发一次、刷新、恢复、跨项目拦截断言。未改产品和验收流程。
- 4 个相关文件 278 例定向通过，含原文件 30 例。TypeScript 5.9.3 仅检查变更文件的语法和类型，零错误。证据在阶段目录 `evidence/20261218-m7/g1683-*`、`opus-high-21-guided-loop` 和 `platform-7da46c6c/3-1681`。新提交待独审与七项正式验证，之前通过的数据仅供追溯。

<a id="20261219-032000-p32-closeout"></a>

## 20261219-032000-p32-closeout  Phase 32 合入前收口：拆分超长生产文件

- 2026-12-19 03:20 PST。按 `docs/design/P32_CLOSEOUT_HANDOFF_20261219.md`，从运行分支 `47a6d9dd` 在独立工作树新建 `chore/p32-closeout`，收口提交 `d4a8e4da`。只搬代码，不改逻辑，测试文件零改动。未合入 `main`，未推送，未碰 `vb-p32` 里等待终审的运行。终审与合入交回 Phase 32 宿主会话。
- `engine.py` 7,727 → 5,065 行，相对 `6185cf0d` 净增 +854（上限 +1,000）。45 个新方法分到 `engine_repair.py`（1,282 行，`RepairMixin`，定范围修复，另含 12 个新增模块级定义，含 `_REPAIR_NOT_STARTED`）和 `engine_review.py`（1,438 行，`ReviewMixin`，v1 任务、里程碑与复审）。一个模块装不下（2,694 行），所以拆成两个。`OrchestrationEngine(RepairMixin, ReviewMixin)`，模块级名字在 `engine` 原样转出。搬出代码里凡是 `engine` 模块级的项目名，一律改写成调用时的 `_engine.X`，标准库直接导入，以保证 `patch("vibebaton.engine.X")` 仍然生效。新模块在文件末尾导入 `engine`，谁先导入都不会循环失败。逐行核对：搬出的行与原文一致，只多了 `_engine.` 前缀。
- `review_repair.py` 2,586 → 1,285 行，拆出 `repair_routing.py`（447，目标、席位、回归证明、路由预览）、`repair_recovery.py`（328，恢复契约）、`repair_scope.py`（565，工作范围、回执、变更检查、产物与合并进度）。原模块末尾用星号导入转出，另显式转出 `_execution_seats`、`_locked`、`_primary_seat`、`_repair_slot`，并删去拆分后不再用到的导入。交接文件说 `review_repair` 没有替换，实际测试有 3 处 `patch.object(rr, "preview_repair")`，检查 `choose_repair` 不调用预览。所以 `choose_repair` 留在原模块，替换照样生效。
- `cli_runner.py` 1,877 → 1,041 行。交接文件列出的新增复审辅助函数只有 347 行，不够降到 1,500 以内，而且 `parse_cli_output_and_usage` 依赖上方各厂商的解析函数，只搬新函数会造成循环导入。因此把 113–952 行整段命令行输出解析（含约 490 行原有代码）搬到 `cli_output.py`（854 行）。这一段不引用任何被测试替换的名字，对文件其余部分也没有反向依赖。`review_template_error` 用到被替换的 `resolve_cli_binary`，留在原文件。
- `evidence.py` 1,504 → 1,166 行，修复材料段（`freeze_repair_rfc` 到 `build_repair_material`）搬到 `repair_material.py`（363 行）。这段调用测试会替换的 `check_gate_candidate`，所以同样在调用时经 `_evidence.X` 取名字。`ReviewEvidence` 不必搬，保留原位。
- 验证。体量检查 `--base 6185cf0d --max-net-total 37000 --file-growth src/vibebaton/engine.py=1000` 输出「通过」：生产代码 +13,573，测试代码 +23,365，合计 +36,938。`gen_studio_locations.py --check` 退出 0。自写的未定义名检查：新旧模块均无未定义名，`_engine.X`、`_evidence.X` 全部存在。全量用 `run_wsl_regression.py --standalone --ref chore/p32-closeout`，回执在 `.git/vibebaton-regression/wsl-runs/d4a8e4da4e79-f204d0ee4424/report.json`（SHA256 `4e6b3983…0521`）。结果：278 个模块共 4,139 例，4,132 通过、7 跳过，无失败、重试或未运行。WSL2 274 个模块、Windows 15 个专项模块退出码均为 0，11 个文件的哈希核对一致。
- 与基线 `47a6d9dd` 的 M7 正式回执 `platform-47a6d9dd/3-1712` 逐条对比 `cases.json`：用例编号完全相同，没有结果变化。7 个跳过及其原因一致，平台覆盖一致（仅 WSL 3,937 例、两端 177 例、仅 Windows 25 例），`native-plan.json` 相同。
- 过程记录。Windows 上我起的重复基线全量在完成 13 个模块后，用 Ctrl+C 正常停止，13 个模块的用例数与回执一致；锁随之释放，未删锁文件，调度历史未写入。排队中的收口全量还没执行任何模块就撤掉了。定向 9 个模块 281 例：`test_quota_parser` 的 `test_sleep_until_reset_within_limit_logs_event_and_zero_interventions` 在高负载下两次超时（5 秒），独跑通过，记为 FLAKY。同一用例在基线 `47a6d9dd` 上同样超时，两份 WSL 回执里也都通过，判断为负载造成，与本次改动无关。

<a id="20261219-041500-p32-closeout-lessons"></a>

## 20261219-041500-p32-closeout-lessons  Phase 32 收口经验入库

- 2026-12-19 04:15 PST。经验库只在 `main` 上（`354c9e20`），所以在独立分支 `docs/lessons-p32-closeout` 上修改，起点是 `main` 的 `8199a137`，提交为 `c02bb50e`。这条记录写在本分支，是为了避免两条分支都往 `LOG.md` 末尾追加，合并时冲突。
- 新增两条经验，查重时现有条目里都没有对应内容。
  - TEST-009「拆分模块后测试替换失效」：搬出去的代码要在调用时经原模块取名字；被替换的函数要和调用它的函数一起留在原模块；两种替换写法都要搜；私有名要显式转出；先算清行数，再定搬哪些。
  - TEST-010「全量回归接续与复用同提交回执」：用 WSL2 提速工具跑全量；按 `report.json`、`cases.json` 复用并逐个用例对比；用 Ctrl+C 正常停止重复的全量，并处理留下的孤儿子进程；锁的释放要确认；负载造成的超时，先在基线提交上对照再下结论。
- 数字都核对过日志和回执。TEST-009 关联的新模块，以及两条记录都链接的 LOG 锚点 `20261219-032000-p32-closeout`，要等 Phase 32 收口合入 `main` 后才存在；TEST-010 关联的 `scripts/run_wsl_regression.py` 在 `codex/wsl-regression` 分支上。经验分支应排在这两者之后合入。
- 验证：`search_lessons.py --build` 共 72 条，`--check` 通过，按关键词和按文件都能检索到新条目，`run_tests_parallel.py test_search_lessons` 9 例通过。

<a id="20261219-004048-design-baseline"></a>
### [20261219-004048-design-baseline] 三方会审设计文档入库并按决议改正

- 2026-12-19 00:40 PST，用户看过[风险审计](docs/design/TRI_REVIEW_RISK_AUDIT_20261218.md)后选择先「改文档」。目的：设计文档进提交，让自举工作树读得到；消除执行计划与决议的冲突和期号重名；补齐漏复制的助手方案；更正决议里的事实错误。
- 在独立分支 `docs/design-baseline-20261219`（起点 `8199a137`）提交两次。`6a4cd400` 原样存档主工作区 5 份未跟踪的设计文档，以及执行计划从仓库外引用的 `assistant_redesign_proposal.md`。第二个提交：执行计划新增第〇节（冲突以决议为准、期号对照、已取消清单），A1、A2 两节标为已撤销，各期按决议二.1–二.10 逐处改写并标〔决议二.N〕；分期方案改期号、各期加〔决议〕提示，改掉与硬门禁冲突的 6px 偏移和模糊遮罩；助手方案加状态说明，32 处绝对路径改为相对路径；决议文档只加〔审计〕更正、不改决议，开头列出待拍板条目；风险审计报告一并入库。
- 放在独立分支，是因为 Phase 32 在途、主工作区有别的会话未提交的改动，Step 0 合并该分支即可。决议本身的取舍（防膨胀门禁、Phase 36 方案、UI-P0 范围、功能删减）未经用户拍板，只标注不改写。原稿单独成提交，便于逐行对照和回退。
- 验证：每处替换要求原文唯一命中，否则整体中止（执行计划 64 处、分期方案 29 处、决议 17 处，助手方案 32 处路径）；扫描确认三份文档不再含仓库外路径和「不得推翻」；写进文档的代码事实逐条对照主工作区代码核实；用临时仓库验证同名未跟踪文件会让 `git merge` 中止，内容相同也一样。只改文档，未跑测试和构建。
- 主工作区 `docs/design/` 的副本同步为改正后的版本，并补入助手方案。合并该分支前，先移走主工作区 `docs/design/` 下这些未跟踪副本。已自测，待用户验收。

<a id="20261219-012228-design-decisions"></a>
### [20261219-012228-design-decisions] 用户逐条拍板审计待定事项并写入设计文档

- 2026-12-19 01:22 PST，用户选择「先逐条拍板」，分五轮确认 15 项：体量口径、代码量自动检查、瘦身期、功能取舍、Phase 36、浮层机制、UI-P0 范围与预算、宽度判断、功能期预算、主按钮、速赢批、自研件换库、走查脚本、颜色变量。结果写入[决议第六节](docs/design/TRI_REVIEW_DECISIONS_20261218.md)；执行计划、分期方案和风险审计里原先标「待拍板」的位置按结果改写，标「〔拍板 N〕」或「〔第六节第 N 条〕」。决议原文保留，被取代处加注。
- 拍板过程中两处核查有更正。二维码生成在 Python 后端 `qr_svg.py`，受核心零第三方依赖承诺和 `tests/test_stdlib_only.py` 约束，不换。Markdown 用 esbuild 实测：现有解析约 18.8KB（gzip 6.7KB），渲染约 8.8KB（gzip 3.6KB）；成熟库约 45–60KB 是公开资料估计，未实测；代码约省 1,000–1,400 行，用户选择单独立项并按需加载。设计稿只引用 `--warning` 等变量名、没有色值，新变量定为 `--status-*` 的别名。
- 更正我在第三轮提问里的一句话：选项说明写「净增不超过 0，走完 12 步大约能降 15%–20%」不准确。净增不超过 0 只保证总量不再变大；可删冗余约 4.6 万–6.6 万行，会被拿去抵消预计 6 万–10 万行的新功能（推测）。决议第六节已写明。
- 验证：每处替换要求原文唯一命中，否则整体中止（决议 14 处、执行计划 20 处、分期方案 5 处、审计 9 处），并扫描确认不再有「待拍板」残留。只改文档，未跑测试和构建。提交在分支 `docs/design-baseline-20261219`，主工作区副本同步。已记录，待用户验收。

<a id="20261219-012652-budget-confirmed"></a>
### [20261219-012652-budget-confirmed] 用户知悉更正后确认功能期预算保持净增不超过 0

- 2026-12-19 01:26 PST，[上一条](#20261219-012228-design-decisions)更正了第 10 条的选项说明：净增不超过 0 只能止住增长，按现有路线到不了减半。用户知悉后确认保持该预算，决议第六节补记一句。只改文档，提交在分支 `docs/design-baseline-20261219`，主工作区副本同步。

<a id="20261219-013517-size-budget-gate"></a>
### [20261219-013517-size-budget-gate] 代码量自动检查脚本 size_budget.py

- 2026-12-19 01:35 PST，按[拍板第 2、10 条](docs/design/TRI_REVIEW_DECISIONS_20261218.md)新增 `scripts/size_budget.py`（标准库，162 行）和 `tests/test_size_budget.py`（9 项）。脚本比较基准提交与当前工作区的行数。生产代码指 `src/vibebaton` 与 `web/src` 的非测试文件，测试代码指 `tests/` 与 `web/src` 下的 `*.test.ts(x)`、`testSupport`；文档、`scripts/` 等不计，未跟踪但未被忽略的文件计入，二进制文件不计。默认基准是 HEAD 与 `main` 的分叉点。默认规则：生产加测试净增不超过 0；不新增超过 1,500 行的生产文件（基准时已超出的不受此限）；`web_server.py` 与 `engine.py` 各净增不超过 200 行。`--max-net-production`、`--max-bundle-gzip` 按需加。超预算退出码 1；取不到基准等错误退出码 2，不会误判通过。
- 预算全部走命令行参数、不放仓库文件：执行模型改不到 RFC 里的门禁命令，只有用户能改数字。脚本入口把输出设为 UTF-8（经验 WIN-007）。一期之内先加后删是正常的，所以建议放在每期最后一个里程碑或终审，已写进 `AGENTS.md` 验证一节和执行计划第二节第 8 条。
- 验证：先写测试，确认脚本不存在时失败，再实现到 9 项全过（`python scripts/run_tests_parallel.py --no-retry test_size_budget`）。逐一改坏 8 处关键判断（净增比较、基准豁免、测试归类、默认基准、单文件增长、主包比较、未跟踪文件、生产预算），测试全部抓到。实测：主工作区相对 `main` 生产 139,544 → 146,583、测试 178,502 → 181,827，净增 +10,364，并查出 `assistant.py` 已到 1,556 行，用时约 0.55 秒；Phase 32 M7（`47a6d9dd`）相对 `6185cf0d` 净增 +36,798，3 个生产文件新超过 1,500 行，`engine.py` 净增 +3,516，都会判不通过。未跑全量回归。
- 分支 `feat/size-budget-gate` 叠在 `docs/design-baseline-20261219` 之上，未合入 main、未推送。已自测，待用户验收。

<a id="20261219-020322-p32-closeout-handoff"></a>
### [20261219-020322-p32-closeout-handoff] Phase 32 合入前收口：拍板与交接

- 2026-12-19 02:03 PST，用户决定 Phase 32 合入前先收口：`engine.py` 只搬新增的方法，净增上限 +1,000；测试不动，总量预算维持约 +36,800，交接写为 +37,000；收口交给其他会话施工，终审与合入交回 Phase 32 的宿主会话。用户要求本会话不施工，只写交接文件和提示词。
- 只读核实：Phase 32 运行的 7 个里程碑全部通过，01:30 进入 `READY_FOR_FINAL_GATE`。`engine.py` 新增 45 个方法和 11 个模块级定义，约 2,500 行；原有方法里新增 832 行。新增测试逐字重复只有 1.6%–3.9%，因此撤回此前「合并样板能少约 3,800 行」的估计。测试按 `vibebaton.engine.X` 替换函数 124 处、按 `vibebaton.cli_runner.X` 替换 53 处，代码搬走后替换可能失效，作为头号风险写入交接。交接里的两条命令已在 PowerShell 实测。
- 新增 [收口交接](docs/design/P32_CLOSEOUT_HANDOFF_20261219.md)，决议第六节加第 16 条、Step 0 加注。提交在 `feat/size-budget-gate`，主工作区副本同步。只改文档。

<a id="20261219-033303-p32-host-review"></a>

## 20261219-033303-p32-host-review  Phase 32 宿主终审与收口集成

- 2026-12-19 PST。用户授权终审、本地合入，明确不重跑全量。主线起点 `8199a137`，运行 `47a6d9dd`，收口 `d4a8e4da`，报告 `dcc05550`，后补记录 `5f6c65a7`。在 `codex/p32-step0-20261219` 用 `7843dfd0` 一次引入已收口的 Phase 32，保留原运行与审核记录，同步两份 README 的 Phase 32 说明。M6 有用户授权的门禁例外，M7 独立审核和七项门禁均通过。
- 核验 M7 的 `platform-47a6d9dd/3-1712` 与 `.git/vibebaton-regression/wsl-runs/d4a8e4da4e79-f204d0ee4424/report.json`（SHA-256 `4e6b3983913c5d3f9635b5f327646448524fe4ed0ada08ded0963e937cda0521`）及其文件散列。278 模块、4,132 通过、7 跳过、0 失败，全部用例及平台结果一致。Windows 一项跳过原因只有临时目录随机名不同。保留收口记录中的配额测试负载波动。回执覆盖对应提交。
- 对照拆分前后四组定义的语法树和替换点。首导 repair_routing、repair_recovery 会报错，首导 repair_scope 会漏导出。经 Opus 5.5 High 复核，`477b3275` 将三个模块的反向导入移到定义之后，清理 cli_runner 末尾多余空行。11 种首导顺序在独立进程验证通过，8 个修复模块 258 例、2 个打包与依赖模块 4 例通过。位置注册表检查通过。相对 `6185cf0d`，只计 Phase 32 与收口修复合计净增 36,948 行，engine.py 净增 854 行，测试文件相对 `47a6d9dd` 未变。
- 备份和验证材料位于本机 `vb-p32/evidence/20261219-phase32-step0/`。核对并移走 8 份同名未跟踪文档到 `moved-design/` 后，在 `e4cf1cde` 合入 `feat/size-budget-gate`（包含设计基准）。已删除指定的 detached 基线工作树，保留依赖实际目录。继续助手归档、提速工具及经验库按序合入。回退参考为主线起点与独立集成分支各次提交，未推送。

<a id="20261219-003936-p32-wsl-compare"></a>
## 20261219-003936-p32-wsl-compare  M7 原始回归对照与同机 WSL2 试验

- 本地独立试验，分支 codex/p32-wsl-trial，从 8199a137 起。用户批准只在里程碑审核节点全量，修复只测相关用例。scripts/wsl_trial.py、wsl_trial_guest.py 与 wsl_trial_observer.py 通过独立运行目录、原始 Git 对象、15c6833 基线、独立 HOME、真实逐模块进程和系统级测试事件观察进行验证。
- 7d1c1c85 在两端按相同分组 22 项逐例报错一致。Windows 37.29 秒，WSL2 执行 3.43 秒，含准备、转移、清理 8.83 秒。d573b3b8 的打开视图 15 项两端观察结果逐 ID 相同。M7 正式审核事件 1620，WSL2 8 路重型 4 路 278 模块 4139 例，44 跳过，18 模块 34 例复核失败，314 份尝试记录逐项核对，无丢失。执行 133.88 秒，端到端 141.85 秒。
- 证据在相邻 vb-p32/evidence/20261218-m7 下。用户要求不再额外比较一遍 Windows 全量，采用 WSL2 全量加 Windows 专项，保留全部原生工具验证。全量不得从任务阶段发起。试验不改系统安全、数据库或主工作区。
- 状态为进行中。

<a id="20261219-014110-wsl-milestone"></a>
## 20261219-014110-wsl-milestone  同一审核提交的双平台回归与逐用例核对

- 2026-12-19 01:41 PST。用户批准 WSL2 优先，保留 Windows 专项，禁止重复对照整套与审核节点之外的全量。这里保存已在独立 M7 执行器实测的四个脚本、相关测试与经验 TEST-009。未修改已签收的 Phase 32、主目录、任一系统的防护规则或在跑的项目配置。
- scripts/run_wsl_regression.py 只接收已签收且仍在执行的里程碑命令，核对 SQLite 只读状态、最新审核 SHA、命令、工作树及跟踪模块。按执行前计划安排模块，补测跳过和冲突，保存两侧测量、跳过原文与逐条编号。任一端最终失败一律失败。用例中途重试必须完整且按原规则复核。三个辅助脚本负责传输、Linux 清理和读取 unittest 事件，不改断言与进程结果。
- 复用时在隔离自举执行器中使用同一登记命令的门禁锁和进程树。由宿主在受检的干净工作树调用 `python -I -B -X utf8 <已固定目录>/run_wsl_regression.py <阶段根目录> <证据目录> <完整提交> "<已登记的命令>"`。阶段目录提供 `evidence/run-id.txt` 和 `VibeBaton/.baton/state.sqlite`。只有支持 bootstrap_runs 与独审事件的执行器可用。调用参数必须来自当前真实审核。新阶段重新核定平台清单、执行器文件摘要和当前提交。不得照搬 M7 的签收或单次处置。Linux 需要本机 WSL2 Ubuntu-24.04、Git、Python 3.12 以上及足够可用的临时内存目录。Windows 使用项目依赖联接、Git 和 Python 3.13。这里只提交工具，不替换主分支的默认命令。
- 前一轮 78d114d1 的真实失败没有因 Windows 通过而忽略。事件 1681 和 1712 两轮均覆盖 278 个模块，分别 240.58 秒和 256.86 秒。4139 个 ID 与先前一致，4132 通过、7 条件跳过，无重试。WSL2 含准备分别 65.08、64.87 秒，Windows 补跑 15 模块。两个工作负载顺序执行，8 路、重型最多 4 路。WSL 可用内存最大降幅约 984 和 940 MiB，包含同时期系统波动。临时内存目录峰值增量 51.0 和 55.9 MiB。取消试验返回 -15，未发现遗留进程，完整检查的临时目录已清理。
- 同一冲突模块两端都调用 Git 3128 次。WSL2 3.47 和 3.46 秒，Windows 174.24 和 191.37 秒。此结果仅限模块，Windows 成为整轮主要耗时。未获得同一提交的纯 Windows 完整对照，无法宣称 100 倍或确定 Defender 的影响。
- 独立分支仅运行 test_wsl_regression 和 test_search_lessons，16 例通过。经验索引生成和校验通过，检索 WSL2 命中正确。真实回执在 vb-p32/evidence/20261218-m7 的 platform-7da46c6c、platform-47a6d9dd 和 final-1731。撤销试验时保留证据，不启用独立执行器的该项配置。
- 状态为已自测，待用户验收。

<a id="20261219-030726-wsl-independent"></a>
## 20261219-030726-wsl-independent  WSL2 独立分支全量与自举里程碑入口

- 2026-12-19 03:07 PST。用户要求将原有 WSL2 工具扩展到任意已提交分支并保留里程碑审核约束。分支 `codex/wsl-regression` 以 `f3d9978e` 为起点。未更改主工作区、原运行、冻结脚本或已签收的提交。
- 独立执行示例为 `python -I -B -X utf8 "D:\Projects\VibeBaton-wsl\scripts\run_wsl_regression.py" --standalone --repo "D:\Projects\VibeBaton" --ref "chore/p32-closeout"`。在干净的目标仓库中可省略 `--repo` 和 `--ref`。有本地改动时须明确选择已提交的版本。追加 `--check` 可单独预检。运行依赖 Windows Python 3.12 以上、Git、WSL2 Ubuntu-24.04、对应的 web 依赖和各模块原有工具。输出默认在公共 Git 目录的 `vibebaton-regression/wsl-runs`，可用 `--output-dir` 指定父目录。
- 自举宿主可将 `python -I -B -X utf8 "D:\Projects\VibeBaton-wsl\scripts\run_wsl_regression.py" --milestone` 原样登记为独审后的全量命令。换位置时以脚本 `--help` 给出的实际路径为准。需标准自举目录 `<stage>/VibeBaton/.baton/worktrees/<运行号末六位>/_ms_<里程碑小写>`、`<stage>/evidence/run-id.txt`、带 bootstrap_runs 的状态库和开放的同提交审核事件。保留原宿主的四参数入口。直接登记时排队时间计入外层命令，原宿主传入预约时沿用原排队口径。
- 两种入口都使用仓库的全量排队锁。独立入口在获锁后解析提交，临时检出并连接匹配的依赖，测试完成后清理。独立报告的 `mode` 为 `standalone`，`event` 为空。门禁核对审核人、版本、命令和事件，执行前后重复校验。两种入口共用逐用例合并、补测、重试和失败判定。保留冲突模块的 Windows 联接验证。未从普通文本日志推断成功或跳过已有模块。
- 真实收口分支 `d4a8e4da` 只做预检，找到 278 模块，274 项交 WSL2，4 项固定交 Windows，另补跳过项和冲突验证。基线 `47a6d9dd` 的正式事件 1723 与报告、逐用例清单及原始文件哈希一致，4,132 通过、7 跳过。独立检查仅覆盖同一提交，不能替代收口后的全量。
- 定向测试 `test_wsl_regression` 与 `test_regression_lock` 共 16 例通过，`test_search_lessons` 9 例通过。更新 TEST-009 并生成、核验 71 条索引。隔离仓库实跑两分支、原宿主入口和 `run_gate_command` 登记入口。验证同一用例在 WSL2 三次失败且 Windows 成功时整轮仍失败，验证拒绝关闭事件和其他里程碑。另在隔离的测试登记下跑真实 `test_panel_report` 和 `test_win32_no_window`，共 9 例通过。六份验证报告保存在本工作树 Git 管理目录的 `checks/20261219-030726-wsl-independent`，均为工具自测。没有发起项目全量或新一轮正式签收。
- 已自测，待用户验收。回退时停止选用本入口，原试验分支和主线的默认执行方式均保留。

<a id="20261219-031358-wsl-closeout"></a>
## 20261219-031358-wsl-closeout  收口会话实测

- 2026-12-19 03:13 PST。工具提交 `43f41ef9`。收口会话使用独立入口在临时检出中验证 `chore/p32-closeout` 的 `d4a8e4da`。执行器文件摘要与工具工作树匹配。宿主只读取这轮结果，未另起全量。
- 原先占用执行锁的是 `47a6d9dd` 的基线任务，待收口分支当时尚在排队。沿用相同提交既有的事件 1723 回执，未把基线已经通过的模块计入另一提交。早期定向 `test_quota_parser` 两次失败后独跑通过，另记 FLAKY。
- 本轮 264.88 秒，WSL2 跑 274 模块，Windows 跑 15 模块，合并后 278 模块。4,139 个用例与基线编号、结果及跳过原因一致，4,132 通过，7 跳过，零失败、零重试。11 个原始文件均通过摘要核对。两端临时检出已清理。
- 报告位于公共 Git 目录 `vibebaton-regression/wsl-runs/d4a8e4da4e79-f204d0ee4424/report.json`，SHA-256 为 `4e6b3983913c5d3f9635b5f327646448524fe4ed0ada08ded0963e937cda0521`。报告覆盖指定提交。记录状态为已自测，待用户验收。未执行 Phase 32 终审、合入或推送。

<a id="20261219-035450-p32-step0-integration"></a>

## 20261219-035450-p32-step0-integration  助手归档、Step 0 修复及双平台回归入口

- 2026-12-19 PST，用户授权收口后本地合入并完成三方会审第五节 Step 0。以主线 `8199a137` 为起点，在干净工作树 `VibeBaton-step0` 从 `e713f02f` 提取助手的 79 个文件及模型目录、渠道、语言、动效、设置与测试配套，共 139 个文件，记录于 `b2436156`。其余文档、研究、桌面图标、签收滚动等改动及本机配置保留在主工作区。8 份设计副本已逐一备份。合入前对 4 个重叠但不归档的文件做三方合并，结果与早先预演逐字节相同。
- `e8271f38` 解决 6 个文件的文本冲突。拆分后的引擎与 CLI 解析器分别有 151 和 65 个定义，与合并预演做语法树对照。OpenCode 输出识别、事件解析、分派均进 cli_output，保留 cli_runner 的导入入口。沿用设置页的共享凭据编辑器。
- `8f13baf4` 让切换工作区或代次后的同渠道请求独立去重，不沿用旧冷却，忽略已失效的结果、错误及冷却事件。消息区用已有的焦点色画内边框。两项新增测试在修复前均失败。旧设置测试还在找已删除的独立编辑器，改用当前入口，检查密钥只写一次、设置请求不带密钥、重开为空、掩码与 Go 模型刷新。两段重复测试 63 行字节相同，删除被覆盖的两份定义后 46 个生效方法语法树不变。模型目录已改用 _infer_dsh_model_family，全仓检索含字符串引用后移除无调用的 infer_family。
- `56aa1424` 合入 `codex/wsl-regression`（`98059f09`）。脚本支持受审核事件约束的里程碑与独立分支，不自动改写旧施工图、规划命令或其他 AI 的调用。`--standalone --ref HEAD --check` 在 `08d8a7a8` 仅做预检，识别 283 模块，初排 279 个 WSL2、4 个 Windows，后者还会按结果补测。主线合入前发现两分支均使用 TEST-009，双平台一条在本次集成分支改为 TEST-011。历史记录 `20261219-014110-wsl-milestone` 与 `20261219-030726-wsl-independent` 的 TEST-009 指该条。保留收口经验原定 TEST-009、TEST-010，按要求等两分支都到 main 后再合入。已重建、核对 71 条索引。
- 定向发现三个集成问题。两个分支把十个工具重复加入预期，`47cf2594` 恢复 M7 文件，保留严格的参数、类型及额外字段检查。两个只验 HTTP 配置的用例在 Windows 三次超过 8 秒，隔离真实 CLI 查找的对照试验 0.168 秒通过，遂仅在这两例做隔离，超时不变。assistant.py 的用量账本原样移到已有 assistant_telemetry，保留导入入口。代码定义对照及双向首导通过，文件由 1,556 行降至 1,467 行。`08d8a7a8` 同步五个 OpenCode Go 批量预设的名称、翻译、演示渠道和健康检查预期，单独保留 DSH 兼容检查。三次必要性判断由 Opus 5.5 High 完成。
- 只跑定向检查。WSL2 助手和适配相关分批结果按每模块末次合计 22 个模块、478 例通过，含末轮 10 模块 127 例。Windows 提速、锁、预算与配置等 5 模块 108 例通过，助手与预设复核 4 模块 68 例通过。前端助手和设置 7 文件 180 例通过，另外 27 文件首轮 799 过、1 失败，修复后相关 6 文件 351 例通过。各批次有重叠。位置表、类型、构建通过，主包 gzip 783.19 kB，有体量提示，留待后续专门阶段。浏览器用实际助手组件和本地模拟数据核对，切到 B 后 A 返回限额仍显示 B 的 86%，可正常发送，键盘焦点可见。未替换主工作区静态成品，未重启服务。
- 体量按各期和对应基准列明。`6185cf0d..477b3275` 是 Phase 32 本身，净增 36,948，engine.py +854（专批上限 1,000），web_server.py +154。助手归档 `8199a137..b2436156` 净增 9,582，分别 +41、+50。`6185cf0d..08d8a7a8` 跨期总计 +47,111（生产 +20,060、测试 +27,051），分别 +895、+204，包含既有经验工具测试 +163、预算测试 +141、双平台工具测试 +247、集成差异 +30。全树无新增超过 1,500 行的生产文件。37,000 上限针对 Phase 32，跨期总数不作该门禁通过的证据。
- 本机材料在 `vb-p32/evidence/20261219-phase32-step0`，含 `selection.json`、`size-accounting.json`、`conflict-resolution.json`、`ui/checked.json`、`ui/focus.png`、定向日志及原件。还原参考为 `8199a137`、`backup/s0-main-worktree-20261218` 与原件备份。没有重跑全量或推送。下一步为主线快进和经验库合入。

<a id="20261219-035905-p32-local-main"></a>

## 20261219-035905-p32-local-main  Phase 32 及 Step 0 已合入本地主线

- 2026-12-19 PST。依用户指示在 `main` 从 `8199a137` 快进到 `4aad1c49` 后，才在独立工作树合入 `docs/lessons-p32-closeout`（`c02bb50e`），主线再快进到 `b3aa5148`。该合并的第一父提交是 `4aad1c49`，另一父提交是 `c02bb50e`。第一笔包含 Phase 32 的主线提交 `7843dfd0` 已含收口与首导修复。原始运行分支仍指向 `47a6d9dd`。未推送，未发起新运行。
- 两套经验正文逐行保留，按 `TEST-009` 模块拆分、`TEST-010` 回执接续、`TEST-011` 双平台检查归档。补充新进程先导入各模块的验证经验。正文合并后由脚本生成索引，`--check` 通过，共 73 项。三个编号均能查到原文，关键词查询命中三条，检索工具定向 9 例通过。`main` 上使用双平台工具的 `--standalone --ref HEAD --check` 预检通过。合入脚本不会改变已有门禁和旧命令的默认执行方式。
- 主工作区保留 10 个未暂存文件、10 个未跟踪文件，含本地配置。4 个重叠文件的本地差异与合并预演逐字节一致，其余 16 个直接核对原字节。暂存区为空。用户指定的 `VibeBaton-wt-p32-base` 已删除。`docs/design` 八份副本在预算分支合入前已移出并保留，归档助手的新文件另有原件备份。回退与交接依据是 `8199a137`、`e713f02f`、上述主线合并及本机 `vb-p32/evidence/20261219-phase32-step0/` 中的 `ff-plan.json` 和 `main-before-lessons.json`。
- 本轮按授权复用收口全量，仅执行前条记录中的相关检查和本条经验库检查。原签收页的顶部计数与验收项自动关联显示差异仍作记录。后续需要默认提速时，应在新里程碑生成时登记受审核约束的命令，独立运行固定已提交版本。未改既有运行的命令或门禁要求。

<a id="20261219-041215-default-regression"></a>

## 20261219-041215-default-regression  统一全量回归入口和设备偏好

- 2026-12-19 PST。用户授权落实 Studio、其他 AI 与旧命令三处默认提速，定向测试保持原样。Windows 默认开启并允许关闭，Linux 固定使用原生并行。独立工作树从 `22741370` 开始。保留主工作区 20 个本地变更的校验值。
- 基线：临时 Git 仓库的 3 个样例全部经 Windows 运行，普通 Studio 和既有自举门禁使用不同的事件结构。计划沿用设备设置文件、全量互斥锁与已有门禁回执，用定向测试和小仓库验证，不启动本项目全量。进行中。
- 04:39 PST。完成设备偏好、两种计划生成入口、旧命令自动分流、Studio 门禁和独立回归的接入。命令行、设置页、离线与在线 RFC 识别共用相同约定。含用例名、旧计划与已确认验收项保持身份。候选提交、命令、门禁事件、工作树与共享锁均保留约束。合并检查单独绑定合并提交。
- 验证期间发现，原本给所有门禁传额外参数会影响旧调用方，改成按异步任务隔离门禁来源，原接口保持不变。新增高级分组后补齐了路由样例和中英文分组检查。第一轮体量检查净增 415 行。把位置注册表的默认值统一生成，设置页直接读取注册表，设置跳转走查共用一个构造函数。原有 73 个位置及 229 个术语 ID 逐项不变，当前 74 个位置逐字段等于 Python 注册表。新增测试后体量暂为净减 80 行。
- 在独立本地 Studio 页面中切换和刷新开关，项目脚本跟随使用 Windows 或 WSL2。三个样例实跑了旧计划、新门禁、关闭加速、普通门禁和合并检查。新旧门禁得到真实 G1 回执，临时工作树均清理。模拟 WSL 不可用时原生并行完成。Ubuntu 中原生并行固定开启，Windows 的关闭值无效。另加一个故意仅在 Linux 失败的用例，Windows 同名用例通过，整体仍失败。证据位于公共 Git 目录 `vibebaton-regression/default-20261219/`。继续核验相关模块。
- 04:49 PST。Windows 相关 21 模块 277 例，276 通过，1 例创建符号链接因 WinError 1314 跳过，无重试。前端定向 11 文件 289 例通过，类型检查、构建、P16 位置走查脚本 5 例、位置注册表及经验索引校验通过。前端主包 gzip 783.79 kB，构建保留既有大包提示。基于 `22741370` 的代码量检查净减 68 行（生产 −264，测试 +196，按仓库脚本范围）。待用提交做 WSL 定向核验和主线交接。未重跑本项目全量。
- 首次 WSL 定向核验发现测试模拟 Windows 时改了全局 `sys.platform`，标准库导入报 `msvcrt` 和 `enum_certificates` 错误。`107ddd2a` 将替换限定在被测模块，Windows 两模块 18 例通过。WSL2 复核 144 例，143 通过，1 个 Windows 环境变量专项跳过。两端跳过的用例均在另一端实际通过。已整理 TEST-012，索引生成、校验、检索和 `test_search_lessons` 9 例通过。
- 旧版自举用独立的审核登记。新增断言复现了全量直接进入 WSL2、读取开关 0 次的问题。`ae415fb2` 让旧自举全量也先校验登记、排队，再按设备选择平台。显式诊断和指定模块保留原行为。小仓库 3 例实跑，关闭时全在 Windows 通过，开启时 WSL2 及 Windows 各跑 2 个模块，含 1 个补验，最终 3 例通过，临时工作树已移除。Windows 相关 4 模块 46 例通过，补充诊断和分组用例后两模块 19 例通过。最终 WSL2 13 模块 145 例，144 通过，仍只跳过上述 Windows 专项。各轮有重叠。体量检查最终净减 48 行（生产 −264，测试 +216）。
- 05:00 PST。`9148fa65`、`107ddd2a`、`ae415fb2` 已从 `codex/default-wsl-regression` 快进合入本地 `main`，合入前后主工作区原有 20 项的状态和文件校验值一致。主工作区按本地现有源码通过类型检查并构建，旧前端备份在上述证据目录的 `main-dist-before/`。新包包含设置文案和接口，启动器确认无需重建。本机读到 Windows 默认开启、可关闭。没有修改个人偏好，没有重启旧工作树的 Studio，也没有推送。
- 已自测，待用户验收。在新版 Studio 的「设置 → 偏好设置 → 高级」切换并刷新，下一次全量遵从设备设置。只对使用新版项目入口的调用生效。外部自行调用 `pytest` 或 `unittest discover` 仍由其自行控制。仓库预检 284 模块，WSL2 初排 280，Windows 初排 4，正式运行按需补验。本轮未启动项目全量，实际耗时留到下次里程碑审核。验证见 `windows-scope-21.log`、`linux-scope-3/`、`bootstrap-*.txt`、`studio-*.txt`、`web-final-scope.log`、`advanced-on.jpg` 和 `advanced-off.jpg`。回退可按 `ae415fb2`、`107ddd2a`、`9148fa65` 逆序撤销代码，重新构建前端。

<a id="20261219-050817-agents-regression"></a>

## 20261219-050817-agents-regression  AI 全量回归统一使用项目加速工具

- 2026-12-19 05:08 PST。用户要求在项目协作入口明确全量加速规则。原文只禁止并行再开一轮，容易被理解为可以单独用其他命令跑全量。
- `42b15ff4` 在 `AGENTS.md` 开头及验证段明确要求所有 AI 使用 `scripts/run_wsl_regression.py`，区分里程碑门禁与独立回归，禁止直接用测试框架或枚举模块绕过。用户开关、工具自动回退、已登记的旧计划及定向测试保持原行为。只改项目指引，外部进程仍可自行执行命令。
- 核对 `prompts/l1_planner.md` 和门禁识别函数，已确认里程碑与旧全量命令获识别，独立回归不能用作门禁，两条定向示例均不排全量队列。在干净的 `42b15ff4` 运行 `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --check`，预检识别 284 个模块，初排 WSL2 280 个、Windows 4 个。没有运行全量。已自测，待用户验收。回退可撤销 `42b15ff4`。

<a id="20261219-072813-regression-policy"></a>

## 20261219-072813-regression-policy  全量回归入口与门禁回执

- 2026-12-19 PST。用户要求在计划、执行、发现测试和签收四处落实统一入口，保留定向测试和 Windows 用户选择，不使用操作系统级限制。在 `codex/regression-policy` 独立工作树从 `b2a2b602` 开始，使用项目已有工具和隔离小仓库，按约定不运行本项目全量。
- 复现时 `pytest tests`、`unittest discover -s tests` 和显式列完 284 个模块都未被登记为全量，模拟仅有成功文字、没有回归报告的结果也被判通过。修正后根据命令范围识别，登记时保留已确认的验收项。完整清单统一调度，定向命令仍留在本机。正式全量由宿主直接启动执行器，并在签收前核对本次门禁、提交、模块清单、平台与逐例证据。设备选择和预检回退均入报告。
- 阶段验证。含 3 个模块的隔离 Git 仓库在加速开启和关闭时通过 Studio 封存候选检查，生成有效 G1。定向验证覆盖成功文字无回执、回执内容被修改、错误命令、任务节点尝试全量。复用历史计划夹具覆盖定向与全量识别，合并两个仅白名单有差异的样例，逐字段比较确认均可还原。继续验证兼容性。
- 07:49 PST 完成。代码提交 `78ef4efa`。Studio 计划、任务验证、门禁和恢复路径共用命令分类与回执校验。保留已绑定验收项的原命令，宿主直接调统一执行器。Windows 主动关闭时走本机并行，启用但 WSL2 预检不可用时记录回退，Linux 走本机并行。未改用户设置。经验库 TEST-013 已生成索引并校验。
- Windows 定向分批验证去重后 17 个模块、217 个用例通过。WSL2 定向 14 个模块、192 个用例，183 通过、9 个 Windows 专项跳过，相关模块已在 Windows 通过。`scripts/check_regression_discovery.py` 在 Windows、Linux 分别验证 21 个命令场景。相对 `b2a2b602` 体量检查通过。合并后的历史计划样例可逐字段还原原先两个版本。
- 隔离小仓库实测新旧门禁、集成检查、显式枚举、pytest、unittest、Windows 开关和 Linux 本机执行。替换 `cases.json` 后恢复签收被拒绝。主项目只做清单预检与定向测试，未运行项目全量，未测全量加速比。证据在公共 Git 目录的 `vibebaton-regression/policy-20261219/`，含 `coverage.json`、`windows-*.log`、`linux-one/`、`studio-*.txt`。
- 边界与回退。无法保留语义的全量组合命令会拒绝。未引入操作系统限制，外部自定义加载器或拆分定向执行仍可自行跑用例，不能凭输出替代正式全量回执。既有 Studio 进程未重启。后续从更新后的版本启动生效。如需回退本轮代码，在干净分支上反向应用 `78ef4efa`。已自测，待用户验收。

<a id="20261219-075824-studio-startup"></a>

## 20261219-075824-studio-startup  桌面启动本地版本校验

- 2026-12-19 PST。按用户要求修复桌面启动误认旧服务，校验本地源码、构建资源、启动进程，以及全量回归开关和四层防护，在高级设置显示本次启动校验结果。由宿主在 `codex/studio-startup-checks` 独立工作树基于 `f9e38cc2` 修复，不操作现有运行，不自动拉取或切换分支。保留主区 20 项已有改动。
- 复现。模拟新进程退出 1、同一端口返回其他服务的 HTTP 200，旧启动器仍返回 0。旧构建判断对同时间戳的源码替换、入口引用丢失均返回无需构建。专用端口 17832 的旧进程与桌面快捷方式使用的 7860 分开。
- 先按输入与完整构建产物摘要判断是否需要重建，缺少记录、资源改动或缺损即触发构建，构建期间输入变化则拒绝签发记录。启动时将本机安装目录优先，并避开旧字节码。启动器与子进程独立核对源码和前端，健康响应须匹配本次实例、运行目录、版本与设备偏好，远程认证仍要求桌面登录。外部占用、旧实例响应或新进程退出均不发登录链接。
- 高级设置展示启动时版本、内容标识、计划生成、执行调度、测试发现和回执签收的检查结果。与现有计划、调度、发现、回执逻辑复用，检查不跑全量、不占用排队锁或模型额度。手动直接启动的服务没有本次桌面校验记录时显示未验证。设备开关仍只决定后端选择。
- 定向验证。Python 两组去重共 11 个模块、161 例通过，前端 60 例、类型检查、正式前端构建、位置注册表校验通过，Vite 保留原有大包提示。首次断连测试成功后，后台模型扫描的 CLI 占用临时目录导致清理失败。仅此测试关闭每日扫描后复跑，34 例通过且退出正常。隔离真机启动在关闭加速时通过并显示四层，重新开启后接口与持久化数据正确。正式快捷方式和桌面验证待主区集成后进行。相关回执在公共 Git 目录的 `vibebaton-regression/studio-launch-20261219/`。
- 08:11 PST，代码 `ec83c10f` 合入本地 main。通过桌面原有 `VibeBaton Studio.lnk` 启动，父进程 109048、服务 29668、端口 7860。首次自动重建用了 3.80 秒，Edge 已连接。桌面登录后在高级设置核对 `ec83c10f`、运行标识 `cd5d5138008cad49`、开关开启、四层自检通过。返回的首页、脚本、样式文件与本地构建逐字节一致，未登录健康检查保持 401。收尾提交后再次启动的记录单独保存在同一证据目录 `desktop-warm.json`，以其中时间、版本和进程号为准。
- 作用范围是桌面快捷方式当次启动的本机工作树，包含未提交源码，不拉取远端。启动检查不替代真实里程碑回归，未运行本项目全量，未处理其他端口服务或已有后台任务。主区 20 项既有改动校验值不变。回退可在干净分支反向应用 `ec83c10f` 后重建前端，原构建备份在 `main-dist-before/`。已自测，待用户验收。

<a id="20261219-120000-p33-launch"></a>

## 20261219-120000-p33-launch  立项 Phase 33：无人值守模式与速赢批删减

- 2026-12-19 PST。用户批准立项，**暂不发车**。基线为本地 `main` 的 `80c9639e`（已含 Phase 32 与收口），回退标签为 `pre-rfc-p33-20261219`。Phase 32 的 RFC 归档到 `docs/RFC_STUDIO_WORKBENCH_P32.md`，`.baton/00_RFC.md` 启用 Phase 33 v1.0。三方会审决议原定的 Phase 33–36 顺延为 34–37，决议正文保留原编号，在文首加编号对照；`UPCOMING_PHASES_PLAN.md` 第 9 节改为 Phase 34。
- 来源：2026-12-19 三轮双方会审（Fable 5.2 Medium、GPT-6.3 Astra Xhigh，分别经过独立评审和交叉审核），审的是每期代码量硬约束、「限制代码净增」开关、无人值守模式；之后按 GPT-6.3 Astra Max 的复核，用 33 次历史运行回测整期上限的推荐算法。草稿从 v0.1 改到 v0.5，经两轮双方复核，结论都是「小改后可立项」，已逐项改完。草稿历史在分支 `docs/rfc-unattended-draft`。
- 用户拍板的要点：
  - 新项目默认打开；不带标记的运行保持旧路径；关闭开关等于保持现状。
  - 自动处理由引擎负责，Studio 助手不代点确认卡；修改里程碑计划默认停下；人工重试计入整期返工，但不触发确认；门禁归因到的测试路径可以自动扩进修改范围，合入前清单标出。
  - 整期上限：首次运行不设停车线，只按项目大小分档提醒。之后用加权 P90（半衰期 3 次）推荐，满 12 次时各项分别去掉最大值和最小值，不超过中位数的 2 倍；提醒线约为 1.2B，停车线为 2B。
  - 新增「新建项目」入口。
  - 体量：选 A，用原样摘取的约 300 行样本替换 `p14_p17.json`；`--max-net-total 0`，`--max-net-production 200`，首屏包体积必须严格下降。
  - 「限制代码净增」开关、「换更强模型前确认」放到后续期。
- 校验：`check_rfc_readiness` 得分 100，无警告，识别出 5 条门禁命令，包括 `run_wsl_regression.py --milestone`。按 AGENTS.md 检索经验库，已把 ENG-001/004/005/006、TEST-002/005/006/009、RFC-001、UI-001/003 写进约束和验收。未改代码，未发车，未推送。

<a id="20261219-125510-p33-canvas-model"></a>
## 20261219-125510-p33-canvas-model  Studio 画布模型改派后卡片仍显示原默认值

- 2026-12-19 UTC-08:00，用户要求改派后同步画布。实际运行 cfc096 在工作区中已保存五项 Opus，节点说明已更新，任务卡片仍显示 Codex。原因是手工选择仅供节点标记，卡片正文从其他来源取值。
- 独立分支 codex/p33-canvas-model-label 基于 6c65379a。工作台把同一份手工指定传给图构建和提示。已有调用保留实际模型，尚未执行的任务、任务审核、里程碑审核及修复使用各自指定，清空后回落。没有改服务端、运行状态或门禁。另通过本次运行配置核对并登记七项已固定的 Astra High Fast，防止画布只读到执行角色默认档。
- 修复前定向复现，修复后 5 个模块 182 项及类型检查通过。按原工作区七个本机前端改动独立构建，未修版与在线资源同名。修复版已构建，7860 返回新入口和一致的 JS 文件，入口原件在本机 .git/p33/evidence/canvas-before。用户已停止桌面操作，未确认用户窗口刷新后的实际呈现。仍待用户验收。若回退可恢复旧入口与原资源，源码用该独立提交回退。未改 Phase 33 签收候选。

<a id="20261219-213110-studio-opencode-live"></a>
## 20261219-213110-studio-opencode-live  OpenCode CLI 实时输出为空

- 2026-12-19 UTC-08:00。用户在 Phase 33 的 M4-T04 看到空白。事件 1228 的原始日志持续增长，服务读完第一批 257,759 字节仍返回 0 个可读字符。OpenCode 使用嵌套的 part，原读者只识别其他工具和顶层通用文本。
- 独立 Studio 分支基于 0dce70eb。live_output.render_line 增加公开正文、工具名和状态、后台等待数量、结构化错误名。可读视图不追加推理、工具输入输出和后台任务标题，保留原始视图和读取位置。没有改派发、计费或任务判定。
- 新增解析及 HTTP 分块回归，修复前均复现。test_live_output 与 test_live_output_api 无重试共 67 项，65 通过、2 跳过、0 失败。真实 937,966 字节日志四段回放均保持相同读取位置，从 0 个可读字符变成 1,827 个，包含 59 条工具状态和 1 次后台等待。证据在 .git/p33/evidence 的 opencode-live-red.log、opencode-live-green.log 和 live-1228-replay.json。
- 未重启提供 7860 的服务，独立自测完成，待合入、加载和用户验收。回退可单独撤销本提交。

<a id="20261219-215855-regression-progress"></a>
## 20261219-215855-regression-progress  并行回归进度按首轮结果递增

- 2026-12-19 UTC-08:00。Studio 的 Windows 输出把派发序号当成完成进度。先派发的模块耗时长时，肉眼能看到 15/15 后面还有 14/15、2/15。
- scripts/run_tests_parallel.py 在接收结果时按已给出首轮结果的模块数编号。各执行器独立计数，复查与单独复核运行保留原标识，不增加模块数。并发、调度、断言、失败处理、度量及回执不变。
- tests/test_run_tests_parallel.py 固定让第二个任务先返回，旧版复现 2/2 后 1/2，修复后为 1/2 后 2/2。覆盖失败后复查不多算。并行执行器 27 项通过。三个模块并行实跑共 41 项通过，实际依次显示 1/3、2/3、3/3。见 .git/p33/evidence 下的 progress-repro.log、progress-green.log 和 progress-demo.log。
- 尚未更新在途门禁的代码或更改历史记录。目标为采用新脚本的后续运行。回退可撤销本提交。待用户验收。

<a id="20261219-222155-live-cli-transport"></a>
## 20261219-222155-live-cli-transport  Studio 内置 CLI 过程事件与助手最终答复

- 2026-12-19 UTC-08:00。M4 事件 1266 的 Fable 5.2 Medium 评审运行 410 秒。运行配置只取最终 JSON。M5 之前单独把运行配置改成流式输出，未改用户配置、权限、模型或用量口径。7860 的实时接口在调用 1282、1288 中分别观察到 Opus Medium 和 High 的可读正文与工具行，1322 也读到 Codex 输出。旧后端对调用 1284 已经收到的 27 次 OpenCode 工具调用显示 0 行。独立分支回放后续同次日志能显示 73 次。
- 在 cli_runner.py 请求实时事件时按标准可执行文件及参数切换输出。兼容旧 JSON 模板、绝对路径和分隔符。未订阅过程事件的调用及自定义包装程序保持原参数。cli_output.py 识别 Gemini 分段消息、末次工具后的终态和总用量。live_output.py 展示公开文本与调用，过滤输入和工具返回。前端区分未收到输出和已收到事件但还没有可显示正文。助手原有 OpenCode、DSH 通道之外接入 Claude、Codex、Gemini 与 AGY，操作卡只接受最终答复。
- 复现证据见 .git/p33/evidence/live-cli-before.log、assistant-live-before.log 和 studio-live-before.log。首版误显示畸形消息，且预览和最终答复不同时可能漏掉确认卡，均已修正并补测。11 个定向模块 327 项，325 通过、2 跳过，包含评审错误处理、用量、流式界面及操作卡。前端 40 项通过，类型检查通过。见 live-cli-final.log、studio-live-after.log、studio-live-ts.log、studio-live-sample-*.json 和 live-replay-*.json。
- 回归覆盖注册表 9 个 CLI 的命令，含本机未安装的 Qwen、Aider 和 Copilot。未对所有模型发起真实付费请求。无实时输出协议的 HTTP 施工通道、旧运行及已删除的日志不追溯。新后端在 Phase 33 完成后加载。回退可独立撤销此提交。已自测，待用户验收。

<a id="20261219-222400-p33-opencode-worker"></a>
## 20261219-222400-p33-opencode-worker  OpenCode Go 执行命令预检与启动一致

- 2026-12-19 UTC-08:00。M4-T04 事件 1218 触发模型已分配、执行授权校验不通过。此前运行分支改用等价实参继续。此次修复默认模板，便于下次直接发车。
- 仅识别 OpenCode run 的唯一 --model 或 -m 参数，确认 {opencode_model} 同时携带模型与强度。保留速度校验、只读限制和评审权限边界，参数分隔符之后、包装命令、重复选择器和 plan 模式均不放行。
- 旧代码对随项目提供的配置误报不可执行，见 .git/p33/evidence/opencode-worker-before.log。修复后的 test_repair_routing、test_allocation、test_live_cli_modes 和 test_repair_review_calls 共 230 项通过，见 opencode-worker-after.log。没有启动外部付费调用。独立提交可单独撤回，已自测，待用户验收。

<a id="20261219-223642-p33-gate-live"></a>
## 20261219-223642-p33-gate-live  Studio 对运行中的旧版门禁按完成顺序显示进度

- 2026-12-19 UTC-08:00。用户要求立即生效。旧版种子在并行结果中输出分配位置。新执行器已由 8dd8443a 改为完成序号，给 7860 的门禁读取接口增加兼容处理。
- gates.py 和 web_server.py 只在 Studio 的显示副本中按平台与总数给首轮模块结果计数。保留截断前的进度，跳过 recheck、solo 和普通输出。磁盘日志、结果回执、助手原始读取、并发和失败处理均不变。
- tests/test_gate_live_log.py 先复现截断后读到错误编号。定向验证共 36 项通过。22:36 以独立构建替换 7860 界面服务，进程 89416 → 78152，运行进程 116136 持续运行，四层校验通过。接口重读事件 1332 的 Windows 输出为 1 至 15，1343 在进行中为 1 至 14，WSL2 尾部连续至 295。前端 SHA256 前缀 102c4a359fcfa716。见 .git/p33/evidence/retro-gates-after.log、studio-gate-deployed.json、ui-78152.json。
- 只核验了实际服务返回值和前端渲染测试，未操作用户桌面。回退可撤销本提交，保留新执行器。已自测，待用户验收。

<a id="20261219-232735-p33-claude-notices"></a>
## 20261219-232735-p33-claude-notices  Claude 审核通知与最终判定分离

- 2026-12-19 23:27 PST。Phase 33 的 M5 首审产生 340 条流式事件。任务通知中的 `summary` 与判定同名，解析器把整份日志交给评审校验。格式重交又因 H2 未关联问题而停下。
- `src/vibebaton/cli_output.py` 只识别 Claude 的两种系统任务通知。保留最终结果、传输错误及计费校验，出现额外判定字段仍按混合来源处理。任务和里程碑模板写清关联要求，不影响任何必查项或驳回条件。
- 新增用例在修改前复现。修改后 7 个模块 277 项中 276 通过、1 跳过。回放事件 1376 对应的原日志，最终判定 `MINOR_FIX` 和原文摘要一致，输入、输出、缓存计数逐一相同。证据见本机 `.git/p33/evidence/M5-1380/real-replay-product.json`、`notice-tests.log`。执行器已用同类修复补签 1387，仍然驳回，未抹去问题。
- Studio 7860 已读到 Fable 5.2 Medium 的真实执行文本和工具状态。事件 1400 执行时，原始顺序 2、1、5、4、9，API 按 1 到 97 连续显示。证据见 `studio-Fable-live-1374.json`、`studio-gate-live-1400.json`。未接管用户窗口。
- 已自测，待用户验收。集成前可将本独立分支的本条提交单独撤回，前一提交为 `e09ec36f`。

<a id="20261219-234100-p33-final"></a>
## 20261219-234100-p33-final  Phase 33 五项里程碑终审与 Studio 修复集成

- 2026-12-19 23:41 PST。用户授权完成并合入本地 main，不推送。起点 `6c65379a`，运行 `run-20261219-103219-e4d274bfad524efbb7a1f4f5cecfc096`。M5 两次自动修复后由宿主一次交回 `fd301946`，修复旧项目开关显示、保存未来推荐值和标异常时的比较。Fable 5.2 Medium 通过，1424 正式签收 `eea53270`。
- [终审报告与 33 条回放](docs/design/P33_FINAL_REVIEW_20261219.md) 包含 AC01–AC20、回执位置、变异范围及未能从旧数据复原的内容。签收轮全量 4,493 通过、7 跳过，前端 3,276 通过。未在主工作区重跑。未按四小时完成。M1 累计三轮自动修复，M3 共 18 次驳回，本次 M4/M5 已按累计规则执行。
- `a77c0c5b` 在阶段签收后合入独立的画布、实时输出、门禁编号和通知解析提交。唯一冲突为 `messages.ts`，保留 Phase 33 新结构，补入中英两条接收事件提示。集成后 13 个定向模块共 251 项，249 通过、2 跳过，0 失败，前端 427 通过，类型、构建、位置表和经验索引通过。证据在 `.git/p33/evidence/final-eea53270/joined-*.log`。
- 正式运行已完成，待主工作区快进和用户验收。合入前按工作区原件散列备份，保持现有未提交改动和未跟踪文件。回退参照报告及备份标签。统一修复窗口在本次合入后独立施工。

<a id="20261220-033808-wsl-targets"></a>
## 20261220-033808-wsl-targets  全项目定向验证共用 WSL2 加速策略

- 2026-12-20 03:38 PST。用户明确要求将定向测试纳入加速开关，换会话或 AI 也能生效，替代此前定向固定本机的规则。独立 codex/wsl-targeted-default 从本地 main 7da84ec0 起步。原工作区和正在验收的统一修复窗口不动。
- 根因是 run_tests_parallel.py 仅把全量导入分流器，regression_discovery.py 放行定向，重复请求也没有统一归属。此前 T03 的 183 例两边均通过，同文件 Windows 1782.243 秒、WSL2 38.024 秒，T08 原候选 390cad1f 按用户要求暂停 Windows 后，完整 7 模块走 WSL2，正式事件 95 用时 16.061 秒、82 通过。证据在公共 Git 目录 recovery/evidence 下。
- 立项范围和验收见 docs/design/WSL_TARGETED_DEFAULT_20261220.md。承诺保留筛选、未提交代码、平台补验、人工关闭、全量入口和门禁凭据。预置现有 Web 依赖，未新增依赖。本机 Windows 和 WSL2 默认解释器都没有 pytest，WSL2 无 Node。待自举与独立验收，回退至集成前提交。

<a id="20261220-050000-studio-delivery-authorization"></a>
## 20261220-050000-studio-delivery-authorization  用户确认合并范围与仅此一次的代码量预算

- 2026-12-20 04:54 PST 明确授权所有验收完成后，把统一修复窗口、全项目 WSL2 加速和审核误判修复一并合入本地 main，更新 7860 的 Studio，保留全部未提交内容，不推送。首次单独合入因自动审批要求明确授权而未执行。预演记录显示 20 个本地文件，提交前再备份、校验，并验证重叠文件可逆。
- 加速运行 `run-20261220-034122-04dce18de7cc431fb2f9f9b24e93b57a` 的 6 项均已通过，第一次正式验收的 5 项门禁通过。独立审核发现备份目录误拒和重复校验、体量超额。第一次返工在独立副本修复过滤后按权限停在预算问题上，未接收为通过，保留原始现场。按用户 04:58 PST 决定，将本次共用上限 1,000 行写入 `docs/design/WSL_TARGETED_DEFAULT_20261220.md`，原始运行的立项副本保持不变。未改预算脚本、默认值或后续项目规则。
- 审核重试修复 `726c5adb` 在独立分支保留，复现记录在 Git 公共目录 `wsl-targets/evidence/owner/api-retry-red.log`。只允许已识别的 Claude 传输、同会话、完整结构、唯一最终成功结果消除重试通知。其他错误继续阻断。真实 144 条记录在本地离线核对，正文与计量相同，WSL2 三模块 33 项通过。参见 `cli-retry-replay.json` 与 `api-retry-verified.log`，尚未部署。
- 本次修订在独立集成分支上，主工作区基线 `7da84ec0`。下一步保留已通过的六项，按接管路径修复、交还、复审，再做合并验收。
<a id="20261219-111241-studio-recovery-plan"></a>
## 20261219-111241-studio-recovery-plan  Studio 统一修复窗口独立提案

- 2026-12-19 PST。用户要求将一键排障作为独立方案并评估排期。已写入 [Studio 统一修复窗口](docs/design/STUDIO_UNIFIED_RECOVERY_PROPOSAL_20261219.md)，建议 Phase 33 合入后、Phase 34 开工前独立交付。
- 依据为 050aff 的无失败子任务情形、cfc096 的材料容量和接管记录。核对前后端扩权校验、交还归属和 Phase 34 M1–M5 依赖，检查 6 个相对链接。仅文档，未改正式排期、运行配置或程序，未运行测试。
- 状态为独立草案待评审。分支 codex/studio-recovery-proposal，基线 6c65379a。采纳后在 Phase 33 合入版本复核现场及预算，再决定是否立项。未采纳可保留本分支归档。

<a id="20261219-111354-studio-recovery-order"></a>
## 20261219-111354-studio-recovery-order  确认统一修复窗口的交付顺序

- 2026-12-19 PST。用户确认初稿 3530e09 的首选排期。已更新独立方案和后续计划第 9 节之前的交接事项，取消延至 Phase 34 M4 的备选。
- 待 Phase 33 签收并合入 main 后，从该版本独立立项、实施和验收，完成后再开启 Phase 34。当前为排期确认，尚未开始实现。检查计划链接和两处顺序一致性，不涉及当前运行及正式期次编号。

<a id="20261219-111920-studio-ux"></a>
## 20261219-111920-studio-ux  Studio 易用性问题与改进时点

- 2026-12-19 PST。用户要求在 Phase 33 期间记录类似多失败入口的设计问题。按 6c65379a 和本次运行核实[首批七项](docs/design/STUDIO_USABILITY_FINDINGS_20261219.md)。每项给出现场、方案、插入点、验收与回退。
- 已对照界面、服务端和已有测试，检查 27 个相对链接及七项必备内容。静态核对，尚未做各项交互复现或产品改动。候选建议待评审，原施工范围和排期不变。基于 8474777 的独立文档分支。

<a id="20261219-112050-studio-recovery-count"></a>
## 20261219-112050-studio-recovery-count  人工交还后的累计派修次数

- 2026-12-19 PST。已从 cfc096 的真实交还事件核实周期重置现象，给[第八项](docs/design/STUDIO_USABILITY_FINDINGS_20261219.md)补充跨周期计数、验收、回退。宿主专用派发保护已通过真实事件回放、重复记录、第 0 轮和跨里程碑测试，尚未作为正式产品功能发布。检查全部相对链接，基于 95ecae7。

<a id="20261219-112905-studio-ux-acceptance"></a>
## 20261219-112905-studio-ux-acceptance  首批七项易用性问题的交付和回退检查

- 2026-12-19 PST。按用户要求给[首批七项](docs/design/STUDIO_USABILITY_FINDINGS_20261219.md)补齐执行顺序、具体界面、定向测试入口、可量化放行标准与回退顺序。第八项独立保留。
- 核对 7 行映射、全部所列测试文件名与链接。尚未实施代码，未执行拟定的功能验收。草案待评审，基于 e760846。

<a id="20261219-113354-studio-pause"></a>
## 20261219-113354-studio-pause  Studio 暂停派发期间的审核可见性

- 2026-12-19 PST。根据用户反馈，核对运行 cfc096 事件 244–248、本机子进程和暂停横幅，补充[第九项](docs/design/STUDIO_USABILITY_FINDINGS_20261219.md)及其插入位置、验收和回退方法。
- 已检查 30 个相对链接和九项必备内容。此处仅核对运行和现有源码，未改变界面或派发逻辑。方案待评审，基于 a367f54。

<a id="20261220-000013-recovery-launch"></a>
## 20261220-000013-recovery-launch  Phase 33 合入后单独交付统一修复窗口

- 2026-12-20 00:00 PST。已核对 main 7da84ec0、独立 codex/studio-recovery 745b8ee6 和用户确认的交付顺序。Phase 33 终审及 7860 已完成。Studio 在服务端回读过 Fable 的实际预览，门禁 Windows 1–15、WSL 1–295 保持连续，原日志未改。未操作用户桌面。
- 回放依据为 050aff 六项已过后候选现场被测试库污染，另有测试失败。cfc096 的材料超限和多周期返工需产品级约束。此次合并计划中的三步到一次独立里程碑验收，先并行实现再联调。旧 RFC 已归档。保留原诊断、受权重试、交还、人工审批及签收。Phase 34 不启动。
- 已构建基线。公共 Git 目录 recovery/evidence/baseline.json 记录生产 160332、测试 202967、同步主包 gzip9 684689 字节，依赖锁一致。门禁与回放按 RFC AC01–AC10，待自举、验收、签收。回退基线 7da84ec0，未推送。

<a id="20261220-041635-recovery-evidence"></a>
## 20261220-041635-recovery-evidence  统一修复窗口的五道门禁与宿主实测

2026-12-20 04:16（UTC−8）。统一修复窗口在 `codex/studio-recovery` 自举，运行 `run-20261220-000423-106f14255759452d82a6444e939c4630`，基线 `745b8ee6`。用户确认停止耗时 Windows 定向，优先 WSL2，随后要求设置覆盖定向与全量。

- 8 项实现任务均通过。T08 已完成代码的 `390cad1f` 封存后暂停，7 模块在同一份代码上用 WSL2 验证，82 例全过，用时 16.061 秒。宿主仅给本次私有执行器加入校验候选、分支、锁和授权后接续的适配，没有把一次性逻辑交付到产品。`.git/recovery/evidence/T08-handoff` 存放原始日志与候选。T03 同内容 6 模块 183 例，Windows 1782.243 秒，WSL2 含准备和清理 38.024 秒，约 46.9 倍。不能外推为整期加速。
- 第一次修复仅适配 `tests/test_guided_api.py` 对新双语字典格式的源码断言。第二次统一 CSS 字体变量和零用例匹配里的字符转义。两次均由 OpenCode Go DeepSeek V4.1 Flash Max 执行。03:39:33 本机设置文件记录为关闭，来源未查实。此前已启动的检查不随偏好改变。按用户指示仅打开 Python 加速，封存并退出复验中未完成的 Windows 进程树，在原候选恢复。未把中断记录计作通过。
- 正式门禁候选 `dc215a8e` 的事件 139–143 全过。Python 303 模块，WSL2 299 模块，Windows 专项及补验 15 模块。共 4524 例，4517 通过，7 跳过，门禁 372.65 秒。`.git/vibebaton-regression/wsl-runs/dc215a8ec959-96997623dd2a40b29c1f28fffd282c92/report.json` 的 SHA256 为 `176c7a5fb7255aa051c5a87e2bfe55d2d5a602f04d64427af8b77b5ac3fac120`。前端 203 文件 3323 例全过，类型、构建、位置注册表通过。Windows 冲突解析用例还验证目录联接，该模块耗时 273.3 秒。保留该平台验证。
- 宿主用空浏览器资料、临时仓、真实 Studio 接口和打包页面发现英文界面关键说明仍是中文，诊断恰好在两次读取之间完成时 GET 还会返回 400。Opus 5.5 High 分别核对必要性，见 `.git/recovery/evidence/AC01-dynamic-language-opus55-high.json`、`AC04-read-race-opus55-high.json`。独立提交 `46bd4619` 只对系统说明本地化，保留原始证据。按已有样式共用设置字典，4685 个导出叶值（含 420 函数取样）及顺序均相同。恢复方案和诊断结果改用同一个事件列表，不改提交时的权限复核。
- 宿主补丁单独验证。WSL2 反例原报 400，修复后返回等待，旧计划依然被拒。4 模块 64 例通过。界面相关 101 例、类型和构建通过。最新中英文实际走查均只受理一次，1 次诊断、1 次重试、1 次模拟派发，GET 未再返回 400。模型和启动进程用替身，真实运行事件到达前只显示等待。记录在 `.git/recovery/evidence/final-195eb1f3` 下的 `race-before.log`、`race-after.log`、`zh-1797768816056` 和 `en-1797768845631`。净行数 −22。独立提交不冒用正式门禁签收。
- 目前在隔离分支 `codex/recovery-locale`，尚未合入主分支。下一步按独立审核结论处置。两次自动返工用完，后续仅由宿主按 Opus 确认的阻塞项接管。原始运行和主工作区修改均保留。现场回退可切回 `dc215a8e`，部署前版本 `7da84ec0`。

<a id="20261220-045200-recovery-signoff"></a>
## 20261220-045200-recovery-signoff  统一修复窗口独立审核与正式签收

- 2026-12-20 04:52 PST。按 Phase 33 后独立交付的授权，运行 `run-20261220-000423-106f14255759452d82a6444e939c4630` 获正式终审事件 192，工作分支 `codex/studio-recovery` 签收 `cd693d89c7f5f713f7004ca11c42a5b5f082b5be`。未启动 Phase 34，未推送。原运行及 8/8 项首次交付均保留。此前记录 `20261220-041635-recovery-evidence` 由宿主补回，未改变正式签收的源文件。
- 两轮普通返工后引擎停止派修。Fable 提出的 B001 / B002 经 Opus 5.5 High 核实，宿主接管修复。`7db5a715` 对齐复现副本的共享目录与复制文件，结束后清理，复现必须有失败回执。英文界面发出的诊断使用英文，保留原始证据。接管首次交还因两份日志不归任务所有被拒，改为交还 10 个归属明确的文件。事件 157 交还 `73b46444`，重跑任务为零。WSL2 定向 4 模块 64 例和前端 102 例通过。中、英文实测均一次请求、一次诊断、一次重试、一次模拟派发，核对诊断提示的用语。脱离用户环境的浏览器与 HTTP 为真实执行，诊断和派发使用测试替身。
- AC01–AC08 覆盖入口、回执、授权、重复受理、已通过任务保留、复现和交还、050aff 同型隔离重放、跨周期返工上限。AC09 用产品代码重放 cfc096 的 2,285,891 个字符和本次 3,912,942 个字符，分别 252 和 318 片。逐字节还原一致，缺片、篡改和没有读取凭证均阻断。AC10 净减 20 行（生产 −95，测试 +75），同步 JS gzip9 从 684,689 到 682,345 字节。程序可记录的 12 次模型调用计价合计 50.190912 美元，另 2 次无计价。此数不含独立外部复核，不代表订阅实扣。
- 事件 172–176 五道门禁均通过。全量 WSL2 299 模块、Windows 必需与补测 15 模块，去重 303 模块 4,525 例（4,518 通过、7 跳过、0 失败），339.95 秒。前端 203 文件 3,326 例通过，类型、构建和位置注册表通过。回执 SHA256 `1397a4629219e0fc32aa0607df9c869e2a737bfe3a4a4429b3c45cf63dee53b0`。事件 179 的审核因已恢复的 CLI 重试信号未被接收，仅按原候选再审，未重跑门禁。Fable 5.2 Medium 事件 186 正常结束，187–189 独立审核通过。后续另行修复重试信号判定。
- 证据在公共 Git 目录 `recovery/evidence/final-195eb1f3/` 的 `receipt-final.json`、`approval.json`、`measurement.json`、`ac09-production-replay.json`、`en-1797769858830` 和 `zh-1797769840637`。现场回退见本次 RFC，保留已受理操作与工作区。合入前基线 `7da84ec0`。已自测，待用户验收。

<a id="20261220-052200-studio-wsl-signoff"></a>
## 20261220-052200-studio-wsl-signoff  统一修复窗口、Python 加速与审核重试判定联合签收

- 2026-12-20 05:22 PST。按用户授权合入本地 main 并更新 7860，保留主工作区全部 20 份改动。自动审批曾拒绝仅合入统一修复窗口，随后用户明确同意三项一起交付。原始指纹保留在公共 Git 目录的 `recovery/main-origin.json`。不推送，不启动 Phase 34。
- 加速自举 `run-20261220-034122-04dce18de7cc431fb2f9f9b24e93b57a` 的 6 项任务完成。第一次审核指出主工作区旧种子备份误入快照，以及预算与校验重复。一次派修后预算阻塞，宿主经 Opus 5.5 High 核实后接管，保留已完成工作。仅过滤根目录约定的旧种子备份，增加反例。逐次执行的核验共用 `regression_proof.checked_attempts`。事件 154 交还 `d75de2b9`，没有重跑已通过的任务。原始交接材料未改，独立复核另附用户批准的预算修订和校验值，见 `c8662e94`。
- 事件 169–173 五道门禁通过。正式 WSL2 297 模块，Windows 必须项及补测 15 模块，去重后 301 模块 4,529 例（4,522 通过、7 跳过、0 失败），329.15 秒。报告 SHA256 `68d23d9fdb3f2c7d688d2d60531a6f850d1e45f510e43ea5009bb20a24ac0ff8`。前端 3,285 例通过，类型、构建与位置注册表通过。Fable 5.2 Medium 事件 176–179 独立审核通过，事件 182 正式签收 `360b8d9b`。有记录的 12 次调用计价 24.562928 美元，另有 3 次无计价，未计外部复核，非订阅实扣金额。
- 统一修复窗口签收 `cd693d89`，详见 [本次验收](#20261220-045200-recovery-signoff)。`6d40e269` 处理明确识别的 Claude 命令流。只有符合格式的重试通知和同会话唯一的成功终态同时存在时才可继续解析结果，真实错误仍然阻断。原始 144 条事件回放的答复和用量一致，WSL2 定向 33 例通过。保留历史失败记录。
- 联合提交 `d614859d` 的 Git 文件树 `6bd6c4f98ede7ac722211210ae0d64ddafeafafe` 与隔离预验 `675e1f2c` 完全一致。合并设置文案和门禁显示时，以核验状态决定通过与失败，增加退出码 0 但回执失败的反例。中英文 4,685 项输出一致，覆盖 420 个函数。前端定向 8 文件 340 例、类型、构建与位置注册表通过。隔离浏览器中英文开关、关闭后重载、恢复开启和统一修复窗口操作通过。诊断和派发采用测试替身。
- 以 `7da84ec0` 为基线运行 `python scripts/size_budget.py --base 7da84ec0 --max-net-total 1000`。生产 +302 行，测试 +693 行，合计 +995 行。无新增超长生产文件。同步 JS gzip9 从 684,689 降为 682,639 字节。保留所有测试、原体量工具和项目默认净增上限 0。原 Phase 33 RFC 逐字节归档，识别复制文件的 `git diff --check --find-copies-harder` 通过。
- 隔离模拟 Studio 原命令，T03 的 183 例、T08 原 82 例逐项一致，T08 另有一项诊断快照回归通过。两组均全走 WSL2，含准备清理约 37.4 和 20.8 秒。篡改开关、模块、候选、票据均被拒绝。实际验证未提交文件、并发复用失败、输入变化、预检失败和用户关闭。单个 unittest 的通过、失败和补测均按选择执行。两端均未安装 pytest，已测分流与缺失回退，未实跑 pytest CLI。两次正式全量分别归属各自签收节点，联合版只跑定向。
- 证据在公共 Git 目录 `wsl-targets/evidence/integration/` 下的 `receipt-final.json`、`approval.json`、`cases-compared.json`、`measurement.json`、`locale-parity.json`、`zh-1797772273391`、`en-1797772298661` 和 `owner/`（位于 integration 同级）。已自测，待用户验收。合入前核对 20 份指纹并反向还原两处重叠，保留 `preflight-<提交>-*/` 备份与运行回执。部署和实测另存本地证据。若需回退，先等已受理工作结束，保留配置、回执与未提交文件，再切回 `7da84ec0`。

<a id="20261220-093000-pre-p34-security-glossary"></a>
## 20261220-093000-pre-p34-security-glossary  前置修补期：SAFE-002 恢复写入桌面限制、UI-003 晨报游标工作区核验与术语库按需读取

- 2026-12-20 09:30 PST。基线 `62e280e9`，分支 `feat/pre-p34-security-glossary`，隔离工作树 `D:\Projects\VibeBaton-wt-pre-p34`。Phase 34a 开工前的独立前置交付；原统一修复窗口 RFC 已归档至 `docs/RFC_STUDIO_UNIFIED_RECOVERY.md` 并登记 `docs/RFC_HISTORY.md`。
- 自举运行 `run-20261220-083103-165fa5458dc3474a8c7580ec33278942` 首次通过 5/7 任务（`91935cd2` M1-T1、`35412d60` M1-T2、`64dce7c7` M1-T3、`bde9ddf2` M1-T6、`8c0877ca` M1-T5）。因 `M1-T4` 重试触发引擎边界 bug（`cycle 244` 打开时 `repair_state.pending = None`，拒绝 `repair_paths_digest` 审批），由宿主接管完成 `M1-T4`（命令面板异步术语检索）、4 处测试适配及重复夹具去重（`searchGlossaryBilingual`、`OfflineGuide.css` 与 `web/src/testSupport/reactDom.ts` 的 `stubTestDom`），提交 `864c468c`。
- **改动摘要**：
  - `SAFE-002`：`web_server.py` 将 `_run_recovery` 拆分为 `_get_run_recovery` / `_post_run_recovery`，仅 POST 加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`（远端返回 `403 LOCAL_DESKTOP_ONLY` 且先丢弃请求体，GET 保持只读）。
  - `UI-003`：`_post_briefing_seen` 在 `config_lock` 内校验可选 `expected_workspace`（不匹配返回 `409 WORKSPACE_CHANGED`，非法类型返回 `400`，缺省兼容）；`client.ts` 的 `markBriefingSeen` 与 `recordBriefingLeave` 携带工作区身份（**行为变化**：启动极短窗口内 `currentWorkspace` 未知时，离开上报会静默跳过而非盲发空对象）。
  - 术语正文按需读取：`web/glossaryIndexPlugin.ts` 提供轻量同步索引，六个分类文件经动态 `import()` 拆为 6 个按需 chunk（共 229 条正文），`SYNC_JS_GZIP9` 由 `682,639` 降至 **`565,201` 字节**（净降 `117,438` 字节，`≤ 590,000`）。
- **验证与审查**：
  - `python -B -X utf8 scripts/size_budget.py --base 62e280e9 --max-net-total 300` 通过：生产 `160,634 → 160,759`（`+125`），测试 `203,660 → 203,818`（`+158`），合计 **`+283`**；`web_server.py` 净增约 8 行，无新增超 1,500 行生产文件。
  - 前端：`typecheck` 零错误，`vitest run` `203/203` 文件、`3,343/3,343` 用例通过，`build -- --configLoader runner` 成功，`gen_studio_locations.py --check` 通过。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref feat/pre-p34-security-glossary`（提交 `864c468c`）通过，304 模块（WSL2 300 + Windows 15），4,544 例（4,537 通过，7 跳过，0 失败），257.945s；报告 `.git/vibebaton-regression/wsl-runs/864c468c0ba5-296b5f18895b/report.json`，SHA256 `54c871b3ba980f8b38a0e1d6082c45e19474a6e6f20442ee59801a17c9bc13cd`。
  - 独立只读审查：Claude Fable 5.2（Medium）结论 **`PASS_WITH_NOTES`**，AC01–AC05 全部通过，无阻塞问题，确认 `+283` 无冗余、`stubTestDom` 未削弱断言。非阻塞建议（409 后刷新工作区身份、远端恢复按钮提示等）留待 Phase 34a/34c 顺带收口。

<a id="20261220-114200-phase34a-notify-inbox"></a>
## 20261220-114200-phase34a-notify-inbox  Phase 34a：通知、定位与收件箱晨报合一

- 2026-12-20 11:42 PST。基线 `4aaf3f5f`，分支 `feat/phase34a-notify-inbox`，隔离工作树 `D:\Projects\VibeBaton-wt-p34a`。原前置修补 RFC 已归档至 `docs/RFC_PRE_P34_SECURITY_GLOSSARY.md` 并登记 `docs/RFC_HISTORY.md`。
- **施工路径**：
  - 自举运行 `run-20261220-093324-020a254c7c674fb19fc3e7880795b7ca` 一次通过 `M1-T1`（`c8181e98`）、`M1-T3`（`8d5c0616`）、`M1-T4`（`03eab71c`）；`M1-T2` 完成后因 worker 内重复跑 Windows 重型测试超时，经宿主润色并 WSL2 复验 12 模块 377/377（润色后 3 模块 60/60）后经官方交还 `store.return_handoff_run`（`c356c399`）并验证通过。
  - `M1-T6`（`56aefd79`）代码与门禁已通过，但在微观审校分片时命中引擎 Windows 缺陷：`review_parts.py` 用 `tempfile.mkdtemp` 创建 `review-*` 目录，Windows ACL 仅授 `SYSTEM`/`Administrators`/`OWNER RIGHTS`，导致 `codex_sub` 的 `--sandbox read-only` 无法读取 `manifest.json`（已记待后续引擎独立修复）。随后宿主在隔离分支接管完成 `M1-T5`（`1b2ab849`）、`M2-T1`（`50ab59fc`）、`M2-T2/T3`（`fde2f03e`）、`M2-T4`（`d1301b4b`，删除 `OvernightBriefingDialog.{tsx,css,test.ts}`，净减 1,282 行）、`M2-T5`（`400e6afa`）、类型修复（`0a7c9c66`）及审查阻塞修复（`2b997c47`）。
- **改动摘要与行为变化**：
  - 失败通知即时落库（`human_attention_required`），外部投递后置至 `_after_run_failed` 诊断 / `auto_apply` 之后（抽出 `attention_delivery.py`，`engine.py` 仅净增 `+7` 行）；`deep_link` 仅用于外发载荷不写入事件快照以保持 `test_unattended_baseline.py` 兼容；**行为变化**：`attention_delivery.py` 在诊断失败或无诊断时保留原始 `event.action_hint`，有诊断时拼接建议。
  - 零依赖安静时段：`notifier.py` 新增 `resolve_timezone`（优先 `ZoneInfo`，`UTC`/`GMT`/固定偏移，Windows 无 `tzdata` 时经 `winreg` 读取系统 `TZI`），`PUT /api/notifications/settings`（`_LOCAL_DESKTOP_ONLY_HANDLERS` + `config_lock` 内 `expected_workspace` 核验）拒绝非法时区返回 `400`；`attentionAlerts.ts` 同口径只静默 `ready_for_final_gate` / `long_cooldown`，无补发定时器。
  - `#03` 手机签收展示真实项目、运行、`base_ref` 与候选短 SHA，携带 `reviewed_merge_sha`，`409` 刷新不重试，目标不明禁用批准；`#05` `hashRoute.ts` 不再写入本机路径，四个入口统一走 `DecisionLocator`（`App.tsx` 直接缓存 `/api/inbox-briefing` 的 `workspace_key`），过期零替代按钮；`#09` 暂停态展示 `in_flight_review`。
  - 新增只读 `GET /api/inbox-briefing`（注册在 `/api/inbox` 与 `/api/briefing` 前，`web_server.py` 仅净增 `+28` 行），消除 `App.tsx` 5 秒双轮询，`BriefingRunBlock.tsx` 迁入 `BatonApiClient`（签收页 `<ApprovalActivity>` 已透传 `client`）；`OvernightBriefingDialog` 三件套并入 `DecisionInbox`「离开期间」分区并删净。
- **验证与独立审查**：
  - `python -B -X utf8 scripts/size_budget.py --base 4aaf3f5f --max-net-total 1000` 通过：生产 `160,759 → 161,360`（`+601`），测试 `203,818 → 203,669`（`-149`），合计 **`+452`**（低于 `+500` 目标与 `+1,000` 上限）；`engine.py` `+7`、`web_server.py` `+28`，无新增超 1,500 行生产文件。
  - 前端：`typecheck` 零错误，`vitest` `205/205` 文件、`3,378/3,378` 用例通过（203 文件 + 修复 1 行后 `App.test.ts` 与 `AssistantRoot.test.ts` 61/61），`build -- --configLoader runner` 成功，`gen_studio_locations.py --check` 通过，`SYNC_JS_GZIP9=568,749` 字节（`≤ 595,000`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref feat/phase34a-notify-inbox`（提交 `2b997c47`）通过，307 模块（WSL2 303 + Windows 15），4,554 例（4,547 通过，7 跳过，0 失败），345.731s；报告 `.git/vibebaton-regression/wsl-runs/2b997c47050b-81cfed19bf83/report.json`，SHA256 `98cacd1d43c787b66f7f6c91e9487fe2745f3f7164285832d0a5ec9766c3b9ca`。Windows 原生 CPython 另已实测 11 条 `quiet_hours_cases.json` 夹具全过。
  - Claude Fable 5.2（Medium）首轮审查提出 4 项阻塞（签收页缺 `client`、`workspace_key` 依赖未刷新的 store、旧弹窗断言迁移不全、Windows 缺 `tzdata` 致 `ZoneInfo` 失效），全部修复后复审结论 **`PASS_WITH_NOTES`**（无阻塞）。非阻塞备注（`App.test.ts` 补 `snapkey` 路由断言、`BriefingRunBlock.test.ts` 精确断言、`_WinRegistryTz` 秋季回拨 1 小时边界、前端 `UTC+08:00` 解析、以及 `review_parts.py` Windows ACL 修复）留待后续收口。

<a id="20261220-121500-phase34b-run-queries-chat"></a>
## 20261220-121500-phase34b-run-queries-chat  Phase 34b：共享只读查询层、运行级深读与运行级对话

- 2026-12-20 12:15 PST。基线 `6ad89fd8`，分支 `feat/phase34b-run-queries-chat`，隔离工作树 `D:\Projects\VibeBaton-wt-p34b`。原 Phase 34a RFC 已归档至 `docs/RFC_STUDIO_WORKBENCH_P34A.md` 并登记 `docs/RFC_HISTORY.md`。
- **改动摘要与行为变化**：
  - **M1（`98b8e533`）**：抽取共享严格只读模块 `src/vibebaton/run_queries.py`（428 行，`ReadOnlyRunStore` 不回收执行锁、不推进游标），将 `assistant_tools_run.py` 瘦身至 **1,750 行**（净减 74 行）、`web_server.py` 减至 **8,029 行**（净减 14 行，`_HandoffReadStore` 改继承 `ReadOnlyRunStore` 且复用 `read_rfc_snapshot`）；扩展 `get_inbox_and_briefing` 增加四态分诊（`waiting_decision` / `waiting_recovery` / `ready_for_signoff` / `auto_waiting`、`needs_human`、同运行全部待决策、`blocked`、`diagnosis_matches_round`，且将锁已死的 `RUNNING`/`PLANNING` 归入 `waiting_recovery`）；新增只读 `get_run_facts`（汇总 `evidence.derive_evidence`、配额冷却、`handoff.inspect_handoff`、`diagnosis.node_models` 与剥离 `plan_id` 的只读 `recovery_preview`）。实测修复 `_collect_evidence` 读取 `table.get("criteria", [])` 与真实字段的缺陷。
  - **M2（`0b63b546` + `560a1818` + `11317c44`）**：拔除 `App.tsx` 的 `MutationObserver` + CSS 选择器 DOM 爬虫，改为 `GuidedWorkbench.tsx` 受控回调 `onSelectedTaskChange(runId, taskId)`（修复 Fable 审查阻断项 **B1**：经 `#/lab` 往返同一运行保留选中任务，且按 `selectedTask.runId === selectedRun.runId` 防错配）；顺带收口 Phase 34a 备注在 `App.test.ts` 补 `snapkey` 进入哈希路由的断言。`assistant.py` 保持 **1,485 行**（`< 1,500`），会话作用域收口至 `(repo_root, workspace_generation, run_id)`（同运行切任务、跨 `tool_tier` 连续，非工具档剥离 `tool_calls`/`role="tool"`，两档均标注 `current_view.task_id`）；聊天日志写入可选 `run_id`（仅取校验过的 `selected`，兼容无 `run_id` 旧日志与导出）；新增 3 套中英文对称、英文纯 ASCII 的只读配方（仅在 `!temporary && run` 时展示，点击预填不自动发送）；仅对非默认内置预设追加「先给结论」（不动默认提示词及自定义文本契约）。同步更新 `tests/assistant_fixtures.py` 与 `tests/test_assistant_directory.py` 的预取 `current_view` 夹具断言。
- **验证与独立审查**：
  - `python -B -X utf8 scripts/size_budget.py --base 6ad89fd8 --max-net-total 1000` 通过：生产 `161,360 → 161,746`（`+386`），测试 `203,669 → 204,158`（`+489`），合计 **`+875`**（`≤ +1,000`）；`engine.py` `+0`，`web_server.py` `-14`，`assistant_tools_run.py` `-74`，`assistant.py` `1,485 < 1,500`，无新增超 1,500 行生产文件。
  - 前端：`typecheck` 零错误，`vitest run` `205/205` 文件、`3,380/3,380` 用例通过，`build -- --configLoader runner` 成功，`gen_studio_locations.py --check` 通过，`SYNC_JS_GZIP9=568,876` 字节（`≤ 595,000`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref feat/phase34b-run-queries-chat`（提交 `11317c44`）通过，309 模块（WSL2 305 + Windows 15），4,560 例（4,553 通过，7 跳过，0 失败），285.745s；报告 `.git/vibebaton-regression/wsl-runs/11317c440d4b-9f81ea89e38c/report.json`，SHA256 `320b522f70746b697a08b5c65aa6d190550a6b427b56ea5c82ce3bd756d356a6`。
  - Claude Fable 5.2（Medium）首轮审查提出 1 项阻断（B1：Lab 往返清空选中任务与缺运行 ID 对齐保护），全部修复并顺带收口 N1/N4/N5/N6/N7 后复审结论 **`PASS_WITH_NOTES`**（无阻塞）。

<a id="20261220-124200-phase34c-controlled-cards"></a>
## 20261220-124200-phase34c-controlled-cards  Phase 34c：受控决策卡、受控恢复卡与桌面安全收口

- 2026-12-20 12:42 PST。基线 `2327a242`，分支 `feat/phase34c-controlled-cards`，隔离工作树 `D:\Projects\VibeBaton-wt-p34c`。原 Phase 34b RFC 已归档至 `docs/RFC_STUDIO_WORKBENCH_P34B.md` 并登记 `docs/RFC_HISTORY.md`。
- **改动摘要与行为变化**：
  - **M1（`65270137`）**：在 `web_server.py` 提取假设 `server._launch_lock` + `server.config_lock` 已持有的无 handler 锁内助手 `_return_handoff_for_server`、`_retry_failed_for_server` 与 `_resolve_decision_locked`（严拒 `READY_FOR_FINAL_GATE` / `/finalize`）；在 `web_recovery.py` 提取 `_execute_server` 与 `execute_recovery_locked`（零重入锁）；移除 `assistant_actions.{confirm_card,refresh_card,dismiss_card}` 及 `web_assistant.post_card_{confirm,refresh,dismiss}` 全部 6 处 `local_desktop: bool = True` 默认值，强制调用方显式传参。
  - **M2（`55012ccc` + `2291e3ea` + `3be981f0` + `b7ce2204`）**：在 `assistant_actions_run.py` 注册 `resolve_decision`（`local_desktop_only=True`，`lock_mode="all"`，严拒 `READY_FOR_FINAL_GATE` 与 `/finalize` 批准/回退）与 `execute_recovery`（`local_desktop_only=True`，严格复用 `web_recovery` `{plan_id, expected_workspace}` 语义，不接受 `failure_round` 或换模型字段）；在工具描述中明确区分 `resume_run`（简单暂停续跑）与 `execute_recovery`（执行核验后的统一恢复方案）。修复 Fable 审查阻断项 **B1**（`_open_decision_row` 统一从 `store.get_decision_state(run_id)` 读取当前 `policy_version`，去掉易误触发过期的 `run["status"]`）、**N1**（`_retry_failed_for_server` 补 `READINESS_UNAVAILABLE` 包装）、**N2**（`execute_recovery_locked` 在启动 `blocked` 时返回 `409`）。按 `test_assistant_injection.py` 静态围栏要求让人工路由 `_post_run_recovery` 与 `_post_run_resolve` 共用 `web_server.py` 的 `_execute_recovery_locked` / `_resolve_decision_locked`（新增 `reraise_conflicts=True` 保留 `DecisionConflictError` 完整当前状态响应体），并将预览文案 `open (v...)` 改为 `pending (v...)`。核实 `RecoveryDialog.tsx` 为前端唯一 `executeRecovery` 调用点，远端模式已隐藏 POST 执行按钮并展示桌面跳转提示。同步 `test_assistant_cards_api.py`、`test_assistant_actions_parity.py`、`test_assistant_conversation_modes.py` 与 `test_assistant_remote_boundary.py`，新增 `tests/test_assistant_controlled_cards.py`。
- **验证与独立审查**：
  - `python -B -X utf8 scripts/size_budget.py --base 2327a242 --max-net-total 1000` 通过：生产 `161,746 → 162,086`（`+340`），测试 `204,158 → 204,430`（`+272`），合计 **`+612`**（`≤ +1,000`）；`engine.py` `+0`，`web_server.py` `+130`（`≤ +200`），`assistant.py` `1,485 < 1,500`，无新增超 1,500 行生产文件。
  - 前端（`web/src` 零改动）：`typecheck` 零错误，`vitest run` `205/205` 文件、`3,380/3,380` 用例通过，`build -- --configLoader runner` 成功，`gen_studio_locations.py --check` 通过，`SYNC_JS_GZIP9=568,876` 字节（`≤ 595,000`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref feat/phase34c-controlled-cards`（提交 `b7ce2204`）通过，310 模块（WSL2 306 + Windows 15），4,563 例（4,556 通过，7 跳过，0 失败），268.075s；报告 `.git/vibebaton-regression/wsl-runs/b7ce2204ad61-9424f085f747/report.json`，SHA256 `63e61e8bfab221278b00a0a853c31a7fb348eea89f5dde88c7209ef236b9b2af`。
  - Claude Fable 5.2（Medium）首轮审查提出 1 项阻断（B1：`resolve_decision` 绑定开启时而非当前 `policy_version`），全部修复后复审结论 **`PASS_WITH_NOTES`**（无阻塞）。
<a id="20261220-180000-fix-review-parts-win-acl"></a>
## 20261220-180000-fix-review-parts-win-acl  修复引擎 Windows `review_parts.py` ACL 缺陷

- 2026-12-20 18:00 PST。基线 `cc76f495`，分支 `fix/review-parts-windows-acl`，隔离工作树 `D:\Projects\VibeBaton-wt-win-acl`。
- **根因**：Windows 上 Python 3.12+ 的 `tempfile.mkdtemp(prefix="review-", dir=root.resolve())` 会调用 `os.mkdir(path, 0o700)` 创建受保护 DACL，剥离父目录继承的 NTFS ACE（包括 `CodexSandboxUsers`），导致只读沙箱审校子进程读取 `manifest.json` 时报 `Permission denied`。
- **改法**：
  - `src/vibebaton/review_parts.py`：新增 `_create_review_dir(root: Path) -> Path`，在 Windows（`os.name == "nt"`）上用 `secrets.token_hex(8)` + `Path.mkdir(exist_ok=False)`（最多 16 次重试）原子创建 `review-<16位十六进制>` 子目录以继承运行目录既有 NTFS ACL（不调用 `icacls /grant`，不弱化权限，零外部依赖）；POSIX 继续使用 `tempfile.mkdtemp`。
  - `tests/test_review_parts.py`：新增 `@unittest.skipUnless(os.name == "nt", "Windows NTFS ACL check")` 用例 `test_windows_review_dir_inherits_parent_acl`，以 `Path.mkdir` 建立带继承 ACE 的临时父目录，通过 `icacls` 验证 `ReviewParts.create()` 创建的子目录保留 `(I)` 继承 ACE 且 `verify()` 通过。
  - `docs/ENGINEERING_LESSONS.md`：新增 `WIN-015` 并重建核对 `docs/ENGINEERING_LESSONS_INDEX.json`（共 80 条）。
- **验证**：
  - `python scripts/search_lessons.py --build` / `--check` 通过（80 条）。
  - 定向 WSL2 + Windows 补验（`run_tests_parallel.py test_review_parts test_repair_review test_stdlib_only test_search_lessons`）：98/98 通过（Report SHA256 `dc6d695a641e2332775a82af91c0734fd964573eb87a4105a625867ab89f0a5f`）。
  - Windows 原生 CPython（`python -B -X utf8 -m unittest tests.test_review_parts -v`）：6/6 通过，`test_windows_review_dir_inherits_parent_acl` 实跑 `ok`。
  - `size_budget.py --base cc76f495`：生产 `+20`（`162,086 → 162,106`）、测试 `+30`（`204,430 → 204,460`）、合计 `+50`；`web_server.py` 与 `engine.py` 均为 `+0`，无新增超 1,500 行生产文件。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref fix/review-parts-windows-acl`（提交 `ac26ade3`）通过，310 模块（WSL2 306 + Windows 16），4,564 例（4,557 通过，7 跳过，0 失败），149.348s；Windows 专项含 `test_review_parts.py` 6/6；报告 `.git/vibebaton-regression/wsl-runs/ac26ade3a65a-981b989566ce/report.json`，SHA256 `a43040e244879ea24a9ce57a5813fee5fc310b5139888f8636ad1f184c403609`。
<a id="20261221-055000-fix-agy-readonly-review"></a>
## 20261221-055000-fix-agy-readonly-review  修复 `agy_sub` 只读审查模式拒绝 shell 命令导致空响应

- 2026-12-21 05:50 PST。基线 `20447633`，分支 `fix/agy-readonly-review-no-shell`，隔离工作树 `D:\Projects\VibeBaton-wt-agy-review`。
- **根因**：`panel_isolation.py:50` 为 `agy` 只读审查传入 `--mode plan --sandbox`（不含 `--dangerously-skip-permissions`），无头执行进入 `request-review` 权限模式，放行 `read_file` 但拒绝 `run_command`/`Bash`（即使只读 `git status`/`git diff`），并以 `denied_actions`、空 `response` 结束（退出码 0），被引擎判为 `review_unavailable (cli_error)`。
- **改法**：
  - `prompts/repair_v1_task_review.md` 与 `prompts/repair_v1_milestone_review.md`：保留 `--mode plan --sandbox` 只读隔离不变，在 `Do not edit code or assign IDs.` 后明确补充 `Do not run shell or terminal commands; inspect the supplied diff, gate receipts, and repository files with read-only file tools only.`。
  - `tests/test_repair_milestone_template.py`：新增 `test_review_templates_forbid_shell_commands`，锁定两份模板均禁止终端命令并要求只用只读文件工具。
  - `docs/ENGINEERING_LESSONS.md`：新增 `CLI-006` 并重建核对 `docs/ENGINEERING_LESSONS_INDEX.json`（共 81 条）。
- **验证**：
  - 真实 `agy --model gemini-4-neon --effort high --mode plan --sandbox --output-format json` 探针实测（21.4s）：`status: "SUCCESS"`，无 `denied_actions`，直接读取文件核验并返回完整合法审查 JSON（`verdict: "PASS"`）。
  - `python scripts/search_lessons.py --build` / `--check` 通过（81 条）。
  - **附带修复失效回归基线（`fa9c0236`）**：发现 `scripts/wsl_trial.py`、`scripts/wsl_trial_guest.py` 与 `tests/test_panel_report.py` 硬编码的不可达历史提交 `15c6833` 已在 `2026-12-21 05:44:36` 被自动 `git gc` 清理，已统一替换为 `main` 上永久可达的 `[panel]` 父提交 `2ee37453`（`49ef7907~1`），并让 `report_baseline()` 捕获缺失异常返回 `(None, None)`、`wsl_trial_guest.py` 引用 `options['baseline']`。
  - 定向 WSL2 回归（`test_panel_report` / `test_repair_milestone_template` / `test_repair_review` / `test_panel_isolation` / `test_search_lessons`）：5/5 模块 `109/109` 通过（SHA256 `ee5508cf2583e0a23e48045f6b70b1af059065bd05e74460214b9fffc7734bca`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref fix/agy-readonly-review-no-shell`（提交 `fa9c0236`）通过，310 模块（WSL2 306 + Windows 16），4,565 例（4,558 通过，7 跳过，0 失败），152.557s；报告 `.git/vibebaton-regression/wsl-runs/fa9c0236b2ab-48f5285bfa9f/report.json`，SHA256 `617f6c300c5f3dff606c53c867260350255c321fa19a714fd82f0cd5673cafa7`。
<a id="20261221-061800-claude-local-review-parts"></a>
## 20261221-061800-claude-local-review-parts  扩展 `review_parts.py` 支持 `claude_sub` 本地只读分片

- 2026-12-21 06:18 PST。基线 `ac4b7bef`，分支 `fix/claude-local-review-parts`，隔离工作树 `D:\Projects\VibeBaton-wt-claude-parts`。
- **背景**：M1 大审（`milestone_reviewer` = `claude_sub:fable@medium`）因审核材料超出单次上限切入本地只读分片，`review_parts.local_lineup()` 此前仅放行 `codex`（`--sandbox read-only`），导致 Claude 席位被拦并报「缺少支持本地只读分片的审核席位 (manual split)」。
- **改法**：
  - `src/vibebaton/review_parts.py`：`local_lineup()` 新增放行 `claude` CLI（`claude / claude.exe / claude.cmd / claude.ps1` + `-p` 或 `--print` + `prompt_via == "stdin"` + `read_only_cli_flags(exe) == ["--permission-mode", "plan"]`）。
  - `tests/test_review_parts.py`：扩展 `test_transport_is_checked_for_every_seat`，覆盖合法 `claude -p` 放行，以及缺 `-p/--print`、非 `stdin`、`type="http"` 拒绝。
- **验证**：
  - 真实 `claude -p --model fable --effort low --permission-mode plan` 跨工作树探针实测：12s 直接读取 `.baton/runs/` 文件并精确算出 `SHA256(b'review:' + raw)`（`MATCH=True`）。
  - 定向 WSL2 + Windows 补验（`test_review_parts` / `test_repair_review` / `test_panel_isolation` / `test_stdlib_only`）：4 模块 **99/99 通过**（SHA256 `f914c9217cf5bb4d453445986a8fc143cc0589eb2b4c8d2ca986bd15894678e7`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref fix/claude-local-review-parts`（提交 `7f34de02`）通过，310 模块（WSL2 306 + Windows 16），4,565 例（4,558 通过，7 跳过，0 失败），151.930s；报告 `.git/vibebaton-regression/wsl-runs/7f34de02e2d2-add5fbcf1573/report.json`，SHA256 `9277798de98c6a04304dcd6c87f68611c9918f28f19e1000ee90f0175ad5f3d3`。
## 20261221-060506-m1-acl-output

- 2026-12-21，baton/e90b05/ms-m1，基线 2d318461。M1 回执 67226e23 的 Windows ACL 用例报错，原始日志目录拒绝访问，单例在本机原先通过，无法确认原异常类型。
- 在 UTF-8 模式用 GBK 子进程输出复现 UnicodeDecodeError。tests/test_review_parts.py 直接检查 icacls 字节标记，保留命令退出码、父子目录继承及文件校验，增加本地化输出正反例。未改生产权限。可单独撤销该测试差异。
- Windows ReviewPartsTests 4/4 通过。WSL2 预检拒绝访问，整个模块在 SplitDispatchTests 初始化 asyncio.socketpair 时卡住，诊断栈停在 socket.accept，3 例未完成。位置映射、前端类型、3401 项测试及构建通过。
- 受阻。修复会话缺少 Studio 门禁上下文，--milestone 找不到 D:\Projects\evidence\run-id.txt。待引擎对修复提交重跑登记门禁，若仍失败核查 Windows run-0.log。
## 20261221-070017-m2-escape

- 2026-12-21，baton/e90b05/ms-m2，基线 0bfdec38。M2 AC03 修复。DiagnosisDefaults 原用例与新增按钮焦点用例均复现一次 Escape 误关设置。
- Modal、MemoryDrawer、GuidedTourOverlay 将 React 事件传给 handleOverlayEscape，使 stopPropagation 同时阻止 React 父层处理。DiagnosisDefaults.test.ts 验证第二次独立按键才关闭设置，期间无配置写入。回退可撤销这四个文件的本轮差异。
- 位置映射、类型检查、前端 211 文件 3432 项测试、构建通过。保留 App.test.ts 的 act 警告及构建分块提示。未做真实浏览器走查。
- 待登记门禁重跑。修复进程缺少 Studio 门禁上下文，--milestone 走 bootstrap 时找不到 D:\Projects\evidence\run-id.txt，Python 全量未启动。由引擎在审核节点重跑。
<a id="20261221-075000-step2-ui-p0-p1a-closeout"></a>
## 20261221-075000-step2-ui-p0-p1a-closeout  Step 2：`UI-P0` 精简底座 + `UI-P1a` 深链协议收口交付

- 2026-12-21 07:50 PST。基线 `main@acbb6d14`，分支 `feat/ui-p0-p1a-closeout`，隔离工作树 `D:\Projects\VibeBaton-wt-uip0-closeout`。原 Phase 34c `.baton/00_RFC.md` 已归档至 `docs/RFC_STUDIO_WORKBENCH_P34C.md` 并登记 `docs/RFC_HISTORY.md`；Step 2 终版 RFC 写入 `.baton/00_RFC.md`。
- **执行来源**：自举运行 `run-20261221-054209-7aaded2472ed42e6ac60cbcccfe90b05` 完成 **M1**（`5d7eb64e`）与 **M2**（`ae4d9f5b`）并经 `claude_sub:fable@medium` 大审签收通过；M3 阶段因并发暂停触发 `T3.1a`/`T3.1b` `unregistered_task_checkout`，宿主完整抢救并整合 `T3.2`（`23a2193a`）、`T3.1a`（DeepSeek 6 文件：`DecisionInbox`/`InstallConfirmPopover`）、`T3.1b`（Claude Opus 5.5 4 文件：`AssistantToolbar`），并补齐 `T3.2` 微审修补（`Preferences.tsx` 键盘过渡起点、`ui.css` 分段外观对齐、`projectCache.test.ts` / `palette.test.ts` / `movedControlsInventory.test.ts` / `RunLimitsStudio.test.ts` / `AssistantRoot.test.ts` 断言适配、`Popover.tsx` 与 `InstallConfirmPopover.tsx` SSR/轻量 DOM 守卫）及 `T3.3` 测试去重（`guidedLoop` / `workbenchReadiness` / `workbenchRoute` 复用 `testSupport/reactDom.ts`）。`SignoffDiffViewer` 按计划排除，未触碰主工作区原有 17 个文件。
- **验证与终审**：
  - `python scripts/gen_studio_locations.py --check`：通过。
  - 前端：`typecheck` 0 错误；`vitest run` `212/212` 文件、`3,434/3,434` 用例全绿（去重后 `40/40` 全绿）；`build -- --configLoader runner` 成功。
  - `python -B -X utf8 scripts/size_budget.py --base acbb6d14 --max-net-production 350 --max-net-total 2000 --max-bundle-gzip 597319`（2026-12-21 用户拍板方案一）：**通过**——生产 `162,110 → 162,447`（**`+337`**）、测试 `204,472 → 206,064`（**`+1,592`**）、合计 **`+1,929`**，首屏主包 gzip **`570,764`** 字节（≤ `597,319`）。
  - 独立全量 Python 回归：`scripts/run_wsl_regression.py --standalone --ref feat/ui-p0-p1a-closeout`（提交 `96e5349e`）通过，310 模块（WSL2 306 + Windows 16），4,566 例（4,559 通过，7 跳过，0 失败），149.079s；报告 `.git/vibebaton-regression/wsl-runs/96e5349e7975-ff623db2ffdb/report.json`，SHA256 `3397a30b59a06d4fb45fcf9d40e433f05789a558febd81f2dcd5cd1ddcdef998`。
  - Claude Fable 5.2（Medium）只读终审（`4e486901..96e5349e`）：**`PASS_WITH_NOTES`**（无阻断项）；非阻断备注：1) 右侧停靠面板下 `context`/`quota` 锚点改为视口夹取而非面板内右对齐，建议目视确认；2) `DecisionInbox` 打开时用快捷键开非模态 exclusive 层的低风险回焦边角；3) `DecisionInbox` 外点白名单未含 portal 到 body 的助手弹层；4) 退出动画 `assistant-tools-out` 与 `lastPopup` 双态已简化为瞬时关闭。

<a id="20261221-172600-phase35a-closeout"></a>
## Phase 35a 收官交付：渠道窗口隔离、身份归一下沉、TOML 锁内收敛与终态供应商卡片页

- **日期**：2026-12-21
- **分支 / 提交**：`feat/phase35a`（基线 `7102d5f0` → `08ce57c2`；因主工作区有另一会话 32 个未提交文件且重叠 `model_catalog.py` 与 `test_opencode_api.py`，暂推送至远端 `origin/feat/phase35a`，未覆盖主工作区）
- **交付内容**：
  - **引擎顺手修复**：`7102d5f0`（`rfc_checker.py` 支持中文/全角序号标题）、`589295b7`（`repair_scope.py` 剥离单个完整包裹的 markdown JSON 代码块）。
  - **AC01 渠道上下文窗口隔离**（`T1.1` + `T1.3` + Opus 5.5 B001–B003 修复）：`model_catalog.py` 按渠道写 `provider_context_windows` 并独立拷贝，`dsh_profiles.py:468,484` 剔除内置假值 `1_000_000`，`assistant.py` / `web_assistant.py` 与前端 `client.ts` / `AssistantSettings` / `AssistantToolbar` / `OpenCodeApiSettings` 优先按当前渠道读取（`opencode_http`），保留用户手改窗口与标记；更新 `test_opencode_api.py:515` 断言。
  - **AC02 预留①下沉**（`T1.1`）：`_split_identity`、`_model_and_effort`、`canonical_model_key` 下沉至 `model_catalog.py`（复用 `_EFFORT_IDS`），`panel_cross_review.py` 完整 re-export。
  - **AC03 TOML 锁内收敛**（`T1.2` + Opus 5.5 B001–B003 修复）：`_edit_repo_toml_locked` 收敛 3+1=4 处 TOML 写点（caller-holds-lock，升级路径补重载并区分写后重载失败，保留 400/409/500 原响应语义，`web_server.py` 净增 `-4` 行）。
  - **AC05 终态供应商卡片页**（`T2.1` Gemini 4 Neon High + `T2.2` DeepSeek V4.1 Flash Fast Max）：`ProviderTools.tsx` / `ProviderTools.css` 基于 `UI-P0` 基元升级（`settings-pill`、干净态 `0` 主按钮、`SAFE-001` 只写掩码、不建 `providerQuota.ts`），修复 `SettingsCentre` / `GuidedSetupStep` 的 `providersOnly` 跳过目录拉取缺陷；补齐 4 个测试文件（`+175` 净行）。
- **门禁与预算（`08ce57c2`）**：
  - `python scripts/gen_studio_locations.py --check`：PASS
  - `npm.cmd --prefix web run typecheck`：PASS（0 错误）
  - `npm.cmd --prefix web test`：PASS（全部测试文件通过）
  - `npm.cmd --prefix web run build -- --configLoader runner`：PASS（首屏主包 gzip `573,780` 字节 ≤ `599,302`）
  - `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --ref feat/phase35a-m1`：313 模块（WSL2 309 + Windows 16），**4,569 passed / 7 skipped / 0 failed**，`153.843s`，SHA256 `292dff9c911beb3a737b7adb268137d0080ffc8e317dc0ba701866b40d38176a`
  - `size_budget.py --base 7102d5f0 --max-net-production 950 --max-net-total 2200 --max-bundle-gzip 599302 --file-growth src/vibebaton/web_server.py=0 --file-growth src/vibebaton/engine.py=50`：PASS（生产 `+911`，测试 `+969`，合计 `+1,880`；按用户授权的推荐预算执行）
- **终审（Claude Opus 5.5 高只读，`7102d5f0..08ce57c2`）**：**`PASS_WITH_NOTES`**，零阻断问题。5 条非阻断备注（留待 `Phase 35b` 酌情跟进）：(1) DSH 卡片内渠道名显示 `DeepSeek Harness · OpenCode Go`（`presets.ts` 正式渠道名）；(2) `ProviderTools` 改用 `Segmented`/`Button` 同步影响引导向导，旧样式 `.guided-setup__filters` / `.guided-setup__chip` 可在后续清理；(3) `repair_scope.py` 代码块 JSON 剥离为顺手引擎修复，`_set_toml_role_keys` 仅剩测试引用；(4) `deepseek_http` 仅读自身渠道/顶层窗口符合隔离；(5) `web_server.py:2505` 等处单行压缩风格可后续整理。

<a id="20261221-182800-phase35b-closeout"></a>
## Phase 35b 收官交付：统一 `<ModelPicker />`、9 处桌面选择器替换与 `#06` 完整换型影响预览

- **日期**：2026-12-21
- **分支 / 提交**：`feat/phase35b`（基线 `feat/phase35a@5a5d7838` → `cca2b525`；因主工作区有另一会话 32 个未提交文件且重叠 `model_catalog.py`，推送至远端 `origin/feat/phase35b`，未覆盖主工作区）
- **交付内容**：
  - **AC04 `#06` 服务端**（`8a7190ae`，GPT-6.3 Astra Medium）：新建 `src/vibebaton/model_upgrades.py`（`web_server.py` 净增 `-2` 行），升级指纹含槽位/effort/speed；`POST /api/models/upgrades` 覆盖 `run_only`/`project_role`/`project_fallback`/`device_scene` 四域预览并带 `slot_id`/`original_fingerprint`/`workspace_generation`；带 `expected_workspace` 失配返回 409 零写入（旧接口保留 400），支持幂等重试与单槽 `applied`/`pending`/`failed`；`updateSceneMode` 增可选 `expected_workspace`（409）。
  - **AC06 统一 `<ModelPicker />`**（`d3ba6999` + Neon 修复，Claude Opus 5.5 Medium）：基于 `UI-P0` `Popover`，含搜索/渠道分组/渠道隔离窗口/`+fast`/预警/键盘导航/`Escape` 回焦/外部点击关闭与多实例互斥，以及三方预留② `getOptionDisabledReason`。
  - **AC07 9 处桌面选择器迁移**（`6bfb2cb`、`8e3e2ad`、`ebb6c21d`、`9c1ece8`，DeepSeek V4.1 Flash Fast Max）：迁移 `ProjectDefaults`、`AssistantSettings`、`SceneModeSettings`、`DiagnosisDefaults`、`L0ModelSwitcher`、`NodeModelEditor`、`FailureRecoverySection`、`AssistantToolbar`、`GuidedLaunchBar`（角色+专家）；清理 `GuidedSetupStep.css` 孤儿 `.guided-setup__filters`/`.guided-setup__chip`。
  - **AC08 `#06` 前端与防静默落盘**（`ebb6c21d` + Astra/Neon 终审修复）：逐槽展示作用域/`slot.id`/新旧规格，持久化槽位默认不勾选，空选禁用替换按钮，`project_role` 不覆盖 `run_only` 阵容，非 legacy 路径消除 `device_scene` 双写，修复 `GuidedBrainstormStep.tsx` 静默落盘。
- **门禁与预算**：
  - `gen_studio_locations.py --check` / `typecheck`：PASS（0 错误）
  - `npm.cmd --prefix web test`：213/213 文件、**3,471/3,471 用例通过**（212 文件在 `task-3300` + `ModelPicker.test.ts` 6/6 在 `task-3312`）
  - `npm.cmd --prefix web run build -- --configLoader runner`：PASS（首屏主包 gzip `578,018` 字节 ≤ `602,469`）
  - `size_budget.py --base 5a5d7838 --max-net-production 900 --max-net-total 2000 --max-bundle-gzip 602469 --file-growth src/vibebaton/web_server.py=0 --file-growth src/vibebaton/engine.py=50`：PASS（生产 `+874` / 测试 `+1,040` / 合计 `+1,914` / `web_server.py` `-2`）
  - `run_wsl_regression.py --standalone --ref feat/phase35b`（`ebb6c21d`，后续仅改前端文件）：313 模块，**4,572 passed / 7 skipped / 0 failed**，`164.633s`，SHA256 `d4ec0ef79f5581cd743e95164f9e694b4188784914227ca10f03e87136ea51bb`
- **双异族终审**：GPT-6.3 Astra XHigh（3 项真实 AC08 缺陷 + 1 项旧测试）与 Gemini 4 Neon High（2 项真实 AC06/AC08 缺陷）**全部修复并复验通过**；Claude Fable 5.2 遇 5h 限流（11:00 PT 恢复）。非阻断备注（后续酌情跟进）：`SceneModeSettings`/`DiagnosisDefaults` 分组头使用显示名、预览请求带 `expected_workspace`、`GuidedSetupStep.tsx:1849` `.guided-setup__role-grid` 样式与 `guided-launch-bar__upgrade-*` 样式补齐。

## 20261221-132128-m2-launch-remediation

2026-12-21 13:21 PT，`baton/b8d016/ms-m2`，按 UI-P2 M2 反馈修复。工作树起点 `82042e63`，未提交。

- 复现前端全量 5 项失败。GuidedWorkbench 自动打开配置时避让深链和当前浮层，窄屏安全区与固定动作栏归入工作台布局。ActionDock 保留发车按钮类名，Modal 在缺少 showModal 的环境同步 open 属性。更新预算和工具分组深链断言，补充发车按钮身份与弹窗关闭回归。
- 首次预算生产 +702、合计 +2830。SceneModeOffer 共用目标列和选择按钮，复用运行限制类型、测试 DOM，紧凑整理发车测试夹具。基准 `9abfa819` 复验生产 +647、测试 +1143、合计 +1790，主包 gzip 581583 字节。
- 位置生成检查、类型检查、定向 70 项、全量 219 文件 3563 项、构建、体量、禁建文件及三项受保护文件检查通过。Vite 提示大分块。Edge 和 Chrome 无头启动失败或超时，内置浏览器宿主不可用，375px 实机及双语主题走查待补。
- 受阻。当前进程无 Studio 审核上下文，`run_wsl_regression.py --milestone` 拒绝当前自举目录，未执行 Python 全量。由引擎在登记节点复跑并核验回执。待用户验收。回退参考为本轮相对起点的工作树差异。

<a id="20261221-134100-step4-ui-p2-closeout"></a>
## 20261221-134100-step4-ui-p2-closeout  Step 4（UI-P2）：蓝图发车面外壳定型收官交付

- 2026-12-21 13:41 PT。基线 `main@7365a9d7`（含链接工作树 `shared_dirs` 修复），分支 `feat/step4-ui-p2`，隔离工作树 `D:\Projects\VibeBaton-wt-uip2`。原 Phase 35a CLI 配额 RFC 已归档至 `docs/RFC_PHASE35A_CLI_QUOTA.md` 并登记 `docs/RFC_HISTORY.md`。
- **执行来源**：自举运行 `run-20261221-111206-190fd06291104162a564cf1524b8d016` 完成 **M1**（8/8 任务 + 9/9 门禁 + Claude Opus 5.5 High 大审一次通过）与 **M2**（8/8 任务 + 自愈修复 + 9/9 门禁全绿，含 `run_wsl_regression.py --milestone`）。
- **双异族 L0 终审与 B1–B5 闭环**：
  - Claude Fable 5.2 Medium 只读终审：`PASS_WITH_NOTES`（零阻断，AC01–AC06 与 Non-Goals 核验通过）。
  - Codex GPT-6.3 Astra XHigh 只读终审发现 5 项真实交互/状态阻断（B1 手动改阵容绕过冷却、B2 非运行态冷却时钟停止无法自恢复、B3 发车超时错误被确认弹窗遮挡、B4 首次使用阻塞未进统一 `launchReadiness`、B5 `ActionDock` 原因弹层未响应外部点击互斥），宿主全部定点修复并补齐回归单测（同步更新 `GuidedWorkbench.phase31.test.tsx` 两处旧原生 `disabled` 断言为 `aria-disabled="true"`）。
- **门禁与预算**：
  - `gen_studio_locations.py --check` / `typecheck`：PASS（0 错误）
  - `npm.cmd --prefix web test`：219/219 文件、**3,565/3,565 用例通过**
  - `npm.cmd --prefix web run build -- --configLoader runner`：PASS（首屏主包 gzip `581,956` 字节 ≤ `612,927`，较基线 `583,740` 净降）
  - `size_budget.py --base 7365a9d7 --max-net-production 720 --max-net-total 1900 --max-bundle-gzip 612927`：PASS（生产 `+667` / 测试 `+1,135` / 合计 `+1,802`）
  - `run_wsl_regression.py --standalone --ref feat/step4-ui-p2`（`6c215e23`，后续仅改前端 8 个文件）：315 模块（WSL2 311 + Windows 16），**4,608 passed / 7 skipped / 0 failed**，`151.794s`，SHA256 `bae29674c5a76ab8bbdb6f2227f88aae4c436971829a036de00b91547c7a047f`

## 20261221-144217-p35-m1-remediation

2026-12-21 14:42 PST，baton/dc0dde/ms-m1，基于 ba350774 修复 M1 审核的 9 个失败及 AC01–02 接线缺口。引擎保留未启用费用锁的 CLI 事件序列和无人值守基线。网页快照明确记录布尔值，修订沿用父运行选择。配置解析和发车预检使用 billing_kind，角色接口返回已开启的项目锁。补齐快照断言、模拟服务锁、CLI 与配置回归。前端兼容缺省 roles，双语分组清单加入 launchPolicy。
前端首次 1 项失败及 37 个未处理异常，修复后 222 文件 3622 项通过，类型、构建、位置索引、差异和体量检查通过（生产 +659，总 +1476，gzip 587265 字节）。Windows 下 6 项纯策略测试通过，隔离直接调用核对 CLI 事件、角色接口和计费覆盖通过。未做真实发车。
受阻，待审核节点复验。WSL 预检 E_ACCESSDENIED，Windows 定向入口公共 Git 目录拒写 WinError 5。单例 HTTP 回环 WinError 10013，asyncio socketpair 卡在 accept，已终止本轮挂起复现。全量 --milestone 缺少活动审核上下文。未改基线或签收回执，需引擎重跑登记门禁。回退范围为本轮工作树差异。

## 20261221-154100-p35-m2-remediation

2026-12-21 15:41 PST，baton/4d11c4/ms-m2，基于 38dfd680 修复 M2 生产 +1018、总 +2305 超限。providerQuota 统一兼容旧记录，QuotaStatus 和 QuotaPopover 去掉中间转换，ProjectPricing 复用渠道排序及状态格式，合并重复布局与测试准备。新增无效字段兼容和两渠道先后到期断言。
原参数六道门禁本地通过。定向 41 项，前端全量 225 文件 3638 项，类型、位置索引、构建通过。构建有大分块提示。相对 b6c30572 生产 +942、测试 +1245、总 +2187，首屏 gzip 588702 字节。未做真实浏览器验收。已自测，待审核节点复验和用户验收。回退参考为上述基点对应七个前端文件的本轮差异。

## 20261221-154824-p35-m2-contract

2026-12-21 15:48 PST，baton/4d11c4/ms-m2，基于 2adfb329 修复 M2-T05。providerQuota.ts 恢复两个 ProviderQuotaEntry 入参契约，QuotaStatus 兼容旧记录，QuotaPopover 仅映射渠道字段。旧记录测试移到适配层。两条新类型断言修复前均报 TS2344，修复后通过。
六条登记命令本地通过。定向 42 项，全量前端 225 文件 3639 项，类型、位置索引、构建通过，构建仍有大分块提示。相对 b6c30572 生产 +950，总 +2199，预算脚本主包 gzip 588844 字节。未做浏览器验收。回退参考为上述基点的五个前端文件差异。
AC06 受阻。当前 M2 仅登记 G1–G6，修复工作树无 Studio 审核上下文。engine_review.py 核验冻结命令，未执行未登记的 Python 全量。宿主需在 M2 保留六条命令并追加 G7 `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`，对新候选重新审核并核验回执。RFC 不变，待复审和用户验收。

<a id="20261221-162200-step5-phase35-closeout"></a>
## 20261221-162200-step5-phase35-closeout  Step 5（Phase 35）：多渠道备用、三域配额与费用锁收官交付

- 2026-12-21 16:22 PT。基线 `main@b6c30572`，分支 `feat/step5-phase35`，隔离工作树 `D:\Projects\VibeBaton-wt-p35`。原 Step 4（UI-P2）RFC 已归档至 `docs/RFC_STEP4_UI_P2.md` 并登记 `docs/RFC_HISTORY.md`。
- **交付内容**：
  - **M1（费用锁与预留钩子④）**：新增纯函数模块 `src/vibebaton/dispatch_policy.py` 与 `PolicySettings.subscription_only`；`_invoke_role` 收敛通用 `candidate_predicate` 过滤谓词（预留钩子④）；`POST /api/runs` 与 `/api/runs/start` 均冻结 `subscription_only` 并校验角色/备用链/评审团成员；`UI-P2` 确认弹窗 `policySlot` 接入「仅用已确认套餐」开关（含 B001–B005 闭环修复）。
  - **M2（三域配额收敛）**：首建三域隔离 `web/src/lib/providerQuota.ts`（严格区分 `account_quota` / `channel_cooldown` / `assistant_local`），收敛 `QuotaStatus.tsx`、`QuotaPopover.tsx` 与 `ProjectPricing.tsx`（`Sheet` 补齐 `nested` 子浮层支持）。
  - **M3（`<ModelPicker />` 排序建议）**：新增 `web/src/components/ui/modelPickerSort.ts`，支持就绪/冷却/套餐锁智能排序与提示，接通引导发车、节点改模、设置中心与助手入口。
- **双异族 L0 终审与 B1–B5 闭环**：
  - Claude Fable 5.2 Medium（AC01–AC05 全通、零代码阻断）+ Codex GPT-6.3 Astra XHigh（发现 B1 自动诊断绕过 `subscription_only`、B2 `QuotaPopover` 余额耗尽误依赖本地台账、B3 `modelPickerSort` 忽略 `billingKinds`、B4 三处入口漏传 `quotas`、B5 动态体量预算同步），连同 Fable 指出的 `readyProviders` 缺省噪音提示与 `ProjectPricing` 英文标签已全部修复并复验通过。
- **门禁与预算**：
  - `gen_studio_locations.py --check` / `typecheck`：PASS（0 错误）
  - `npm.cmd --prefix web test`：227/227 文件、**3,658/3,658 用例通过**
  - `npm.cmd --prefix web run build -- --configLoader runner`：PASS（首屏主包 gzip `590,429` 字节 ≤ `620,056`，较基线 `590,530` 净降）
  - `size_budget.py --base b6c30572 --max-net-production 1300 --max-net-total 3250 --max-bundle-gzip 620056 --file-growth src/vibebaton/web_server.py=120 --file-growth src/vibebaton/engine.py=150`：PASS（生产 `+1,237` / 测试 `+1,866` / 合计 `+3,103`）
  - `run_wsl_regression.py --standalone --ref feat/step5-phase35`：合入前对最终提交复跑全绿。

<a id="20261221-1915-step6-phase36-review-separation"></a>
## 2026-12-21 Step 6（Phase 36 `review_separation` 异构审核职责分离）自举交付、双模型 L0 终审与 B1–B9 收口

**目的**：按 `docs/design/TRI_REVIEW_DECISIONS_20261218.md` 第三节与第五/六节交付 Step 6（Phase 36 `review_separation`）：纯函数策略契约与三档口径（`relaxed`/`default`/`strict` 含窄反向守卫与激活快照冻结）、API 预检与 409 同节点硬拦、引擎 7 类写入源追踪与 5 锁单次豁免状态机、以及蓝图/节点编辑器/Lab/签收页/战报全链路 UI 与双语标注。

**改动要点**：
- **M1（纯函数契约、配置与接口预检）**：新增 `src/vibebaton/review_separation.py`（激活快照、`evaluate_reviewer`/`evaluate_writer`、`find_unsatisfiable`、`make_candidate_predicate`、`trace_upstream_writers`、`build_graph_validate_payload`、`build_preview_payload`、`replay`、`DispatchGuard`、`projected_reviews`）；`PolicySettings.review_separation` 默认 `relaxed`、`baton.example.toml` 显式 `default`；`model_catalog.canonical_model_key` 大小写归一；`workflow_recommend.py` 推荐阵容（含 `lean`）预检收敛；`web_server.py` 接入 `PUT /api/runs/{id}/node-models` 409 自审硬拦、`POST /api/runs/{id}/node-models/preview`、`POST /api/runs/review-preview`、`POST /api/graph/validate` 显式 `include_review_separation` 附加字段与 `GET /api/config/roles` `policies.review_separation`。
- **M2（引擎强制执行与 5 锁单次豁免）**：`engine.py` 经 `candidate_predicate` 接入职责分离与窄反向守卫，追踪 7 类写入源，429 等待冷却不切同模备用，无解走 `_ReviewerUnavailable` 转 `WAITING_HUMAN`；`db.py` 新增 `run_review_separation` 与 `review_waivers` 表，实现 5 条铁律单次豁免、原子消费、`review_separation_waived` 审计与 `unattended_audit.audit_review_separation` 事后复核。
- **M3（三端画布 UI、双语、签收页与战报）**：`LaunchPolicySlot` 三档 `Segmented` 切换/老项目提示/一键收敛、`NodeModelEditor` 接入 `getOptionDisabledReason` 与预览冲突提示、`useLabState`/`GraphEditor` 显式评估与离线「未评估」、`GuidedSignOffPanel` 与 `report.py` 双语豁免标注。
- **双模型 L0 只读终审收口**：
  - Claude Fable 5.2 Medium：0 阻塞项，AC01–AC05 全部核对通过。
  - Codex GPT-6.3 Astra XHigh：检出 B1–B9 并全部修复（B1 CLI/MCP/返修子运行统一冻结分离快照；B2 写者账本移至 `invoke_with_receipt` 之后避免 429 未改文件污染；B3 `PUT /node-models` 任一字段变化均检查同节点自审；B4 前端 `RunDecision`/`GuidedDecisionModal` 接通四项分离决策动作；B5 允许任务因分离冲突暂停时仅改派 `review_model`；B6 `waive_once` 强制显式 `decision_id`；B7 `projected_reviews` 里程碑投影写入标为 `integrated=True` 与推荐器对齐；B8 更新 4 处旧快照测试与 `studio_locations.py` parent；B9 按授权调整动态体量预算，`web_server.py` 与 `engine.py` 均保持 `<= 200` 行硬限）。

**验证**：
- `python scripts/gen_studio_locations.py --check`、`npm.cmd --prefix web run typecheck`、`npm.cmd --prefix web test`、`npm.cmd --prefix web run build -- --configLoader runner` 全绿；
- `python -B -X utf8 scripts/size_budget.py --base 692453e3 --max-net-production 2400 --max-net-total 5600 --max-bundle-gzip 625506 --file-growth src/vibebaton/web_server.py=200 --file-growth src/vibebaton/engine.py=200` 通过（生产 `+2,227`，测试 `+2,887`，合计 `+5,114`，首屏主包 gzip `595,759` 字节，`web_server.py` 与 `engine.py` 均 `<= 200`）；
- `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --ref feat/step6-phase36` 全量回归见合入验收回执。

<a id="20261221-204018-model-picker-groups"></a>
## 2026-12-21 模型选择器分组标题重做，助手里能看清渠道

**目的**：用户反馈助手模型下拉的分类不清楚。原标题与模型 ID 同字号、同灰色、同缩进，滚动后还会消失。

**改动**：`ModelPicker.tsx/.css` 的分组标题改为正文色加粗、滚动时吸顶，组间加分隔线；新增可选字段 `groupDetail`，在标题右侧以次要色显示，放不下时截断，悬停看全文。`AssistantToolbar.tsx` 把数据去向（CLI 工具名或 API 域名）从组名拆到 `groupDetail`，搜索仍能按它匹配。`AssistantRoot.test.ts` 的一条断言随结构更新。

**决策原因**：样式改在共用组件，不在助手里单独覆盖，因此设置页和节点编辑器的同款下拉一起变化。数据去向保留而不删，因为它说明内容发到哪里。列表由 grid 改为块级，因为网格项的吸顶范围只有自己那一行。

**验证**：前端全量 228 个文件、3,702 条用例通过，`tsc --noEmit` 0 错误。用示例数据渲染 ModelPicker 并做无头 Chrome 截图，确认深浅主题、滚动吸顶、键盘上移不被标题遮挡和长名称截断。未在运行中的 Studio 里用真实模型列表验证，未跑 Python 回归（无 Python 改动）。

**审核与提交**：用户在可交互示例（真实组件、新旧版本切换）里审核通过。代码提交 `e76383c3`。
## 20261221-205500-step6-5-engine-hardening

- **日期**：2026-12-21
- **分支 / 基线**：`feat/step6-5-engine-hardening`（基线 `main@19d8718a`）
- **交付范围（Step 6.5 M1 + M2）**：
  - **M1-2a（并发 `WAITING_HUMAN` 兄弟任务恢复）**：`db.py` 增加 `has_task_waiting_decision()` 并在 V1 `try_dispatch_task()` 拦截 `WAITING_HUMAN` 新派发；`engine.py` 在 `_dispatch_provider` 阻止排队写手在 `WAITING_HUMAN` 下启动，允许自身无待决事项且过白名单的兄弟任务封存候选并停放恢复（含无审核任务、`publish_candidate` 合并复检中途停放、以及有审核任务返工门禁失败 `heal_revision` 恢复），不放宽全局 `settling`，保留用户暂停、停止请求与真实 `unregistered_task_checkout` 拦截。
  - **M1-2b（里程碑分支起点与交付链校验）**：`db.py:update_milestone()` 禁止 V1 裸写 `PASSED`；`engine.py` 在创建下一里程碑分支前通过 `git_ops.read_merge_facts(..., allow_descendant=True)` 核验上一里程碑 `milestone_passed.result_sha` 为运行分支 `baton/runs/<id>` 祖先，偏离时停机保留现场并指引 `return_handoff_run` 或另开运行（严禁从 `base_ref` 分叉）。
  - **M1-4c（`round0_repair` 标签边界）**：以真实 `NodeState` 补齐第 0 轮 `round0_repair` 与 `rr.repair_trigger` 提前进 `run_scoped_repair` 的边界回归测试。
  - **M2-1（`ReviewParts` 首尾随机标记 `read_receipt` 协议）**：每个分片首尾行注入随机 `VB-START-*` / `VB-END-*` 标记（仅存于分片文件，不进 manifest/提示词/日志，且 `out/*.json` / `out/*.provider.json` 落盘前自动脱敏，分片审核禁写 `live/*.log`），转义 `\n` 后插真实换行并逐字节校验还原；顶层 `read_receipt` 数组按序核对，同时保留格式错误时的 `correction=1` 自动补正；`panel_read_only_provider` 下沉至 `panel_isolation.py`，`local_lineup()` 按改写后只读命令支持 Codex / Claude (`--permission-mode plan`) / `agy` (`--mode plan --sandbox`)。
  - **M2-1 真机实测证据（工作目录外 8 分片 `ReviewParts.verify()`）**：
    - `claude -p --permission-mode plan --model claude-opus-5-6`：独立临时目录外 8 分片，`status=ok, rc=0`，完整有序回传 16 个首尾随机标记，`ReviewParts.verify()` 通过。
    - `agy --mode plan --sandbox --model gemini-4-neon --effort high --input-format stream-json --output-format stream-json`：独立临时目录外 8 分片，`status=ok, rc=0`，完整有序回传 16 个首尾随机标记，`ReviewParts.verify()` 通过。
  - **M2-2（测试夹具瘦身）**：合并 `tests/fixtures/unattended/{disabled,missing,fallback}.json` 为公共基线 + 补丁（逐字节一致还原）；清理 `web/src/data/presets/__tests__/before-migration.json`（1,225 行）并在 `web/src/data/presets.test.ts` 补独立规范化 SHA-256 冻结摘要；去重 `test_repair_review.py` / `test_repair_verdicts.py` 重复夹具。
  - **M2-3（`scripts/clean_worktrees.py`）**：只读优先盘点，校验真实 `review_repair_state` 表、多工作树所属状态库、`HEAD`/`index`/`logs/HEAD` 及工作树文件修改时间、`--min-age-hours` 参数合法性；`--apply` 执行前重审，以仅新建方式写 `refs/vibebaton-archive/<YYYYMMDD>/<slug>-<hash>-<head>` 并校验 SHA 后调用 `git_ops.remove_worktree(..., branch_name=None, force=False)`；未登记空壳拒绝重解析点根并仅拆 `web/node_modules` junction 后逐级 `rmdir`；脏工作树永不自动删除。
- **双模型 L0 终审收口**：Claude Opus 5.6 High（B1–B7）与 Codex GPT-6.3 Astra XHigh（B1–B9）全部阻塞项已一次性修复并补齐回归测试。

## 20261221-223000-step7-ui-p1b

- **日期**：2026-12-21
- **分支 / 基线**：`feat/step7-uip1b`（自举运行 `run-20261221-210539-4e7baca094294633b52411f6d6507198`，基线 `main@8fefbdee`）
- **交付范围（Step 7 `UI-P1b`：44px 顶栏、命令面板去重与设置轻量收口）**：
  - **M1**：新建 `web/src/components/ui/OverflowMenu.tsx`（基于 `ui/Menu`，展开时禁用触发器 `Tooltip` 避免吞掉首次 Escape，视口变宽隐藏触发器时自动关闭并转移焦点，选中前同步卸载并回焦解决始终挂载 Modal 焦点丢失）；`HeaderBar` 收敛为 44px 单行与 28px 无框图标按钮；`CommandPalette` 移除与设置重复的 6 个偏好开关；`GlossaryDrawer` 改为 `React.lazy()` 按需加载。
  - **M2**：设置中心维持全部 6 个 `SETTINGS_SECTIONS` 分区并加「本机与连接 / 当前项目与数据」两级视觉组头与 `aria-current="page"`，全 6 分区干净态 0 主按钮（含 `AssistantSettings.tsx` 按当前模式有效字段与自动回填判定 `dirty`），运行中显示非阻塞提示；`ScopeBadge.tsx` 升级为 `16px` 图标 + `Tooltip` + `.sr-only` + `data-scope`；44 份前端测试本地 `mount` 模板收拢至 `web/src/testSupport/reactDom.ts`。
- **双模型 L0 终审收口**：Claude Opus 5.6 High（B1）与 Codex GPT-6.3 Astra XHigh（B1–B4）全部阻塞项已修复并重跑全量五联门禁与体量预算（生产 `<= 0`、合计 `<= 0`、主包 gzip `<= 590 KB`）。

## 20261222-001600-step8-ui-p3

- **日期**：2026-12-22
- **分支 / 基线**：`feat/step8-uip3`（自举运行 `run-20261221-224513-8d2fcede5ebe45df97b9ceeb684c6d17`，基线 `main@a5f423cc`）
- **交付范围（Step 8 `UI-P3` + Phase 36 非阻塞 4a/4b）**：
  - **M1**：`BatonEdge` 接入 `useReducedMotion()` 门控 `<animateMotion>` 与运行态守卫，限制并发流动粒子数（上限 6 条），施工画布四态视觉派生态（暂停态中性色虚线）。
  - **M2**：新建 `web/src/components/ui/InspectorPanel.tsx`（44px 头、380px 默认可拖拽 320–480px、双击复位记忆、CSS 容器查询 `< 900px` 退化为底部 Sheet），收编 `ContextDrawer` 与 `NodeDetailDrawer` 及施工/签收两处调用；退役 `GuidedDecisionModal` 死包装、去重 `GuidedFailedBanner`、4 处 `cooldownProviderSet` 收敛至 `providerQuota.ts`；落地 Phase 36 4a（`NodeModelEditor` 首开预拉 preview、失活清空防旧草稿污染、`reviewSeparation.ts` 双语原因码）与 4b（`web_server.py` `_preview_node_models` 强制对象型 `expected_workspace` 校验 `path + generation`、`client.ts` 收紧类型）。
  - **M3**：`BottomDock` 主行动（按钮按操作态 `key` 隔离防跨状态误触）与按事件 ID 未读跟随；按需懒加载 `GuidedSignOffPanel` / `FailureDiagnosisDialog` 等压低主包 gzip 至 `<= 560 KB`。
- **双模型 L0 终审收口**：Claude Opus 5.6 High 0 阻塞 `PASS`；Codex GPT-6.3 Astra XHigh B1–B3 全部修复并重跑全量五联门禁与硬体量预算（生产 `<= 0`、合计 `<= 0`、主包 gzip `<= 560 KB`）。

## 20261222-014000-step9-ui-p4

- **日期**：2026-12-22
- **分支 / 基线**：`feat/step9-uip4`（自举运行 `run-20261222-002256-1e41d5621cb14033ae7a5a05bc035953`，基线 `main@97e138ee`）
- **交付范围（Step 9 `UI-P4`：签收面三段式骨架、批注草稿恢复、移动端 Diff 竞态与报告去补丁）**：
  - **M1**：`GuidedSignOffPanel` 重构为「结论（Verdict）→ 证据（Evidence）→ 变更（Changes）」三段骨架，长战报/交付成果/原始记录收进模态 `InspectorPanel`，展示 `review_separation_waived` 豁免明细；合并文件打开/定位操作至 `SignOffFileActions.tsx`；`signoffAnnotations.ts` 落地未保存编辑恢复缓冲区（工作区 `v2` 隔离、损坏/过期自清、存储失败内存保底、100 条上限合并截断），提交修订前拦截未保存草稿并提供显式放弃入口防静默丢失；修复 `MobileWorkbench.tsx` 延迟 Diff 竞态（按 `runId` / `signOffVisible` / `head_sha` / `base_sha` + 路径序号 + 响应身份校验过滤迟到响应）。
  - **M2**：`src/vibebaton/report.py` 原生接受预加载 `events` / `milestones` / `tasks` / `artifacts` 行参数（空列表不回退查库），移除 `web_server.py:134-188` 运行时 monkey-patch；按需懒加载 `CanvasWorkspace`（`@xyflow/react` 独立分包），首屏主包 gzip 压至 `485,036 B`（`< 500 KB`）。
- **双模型 L0 终审收口**：Claude Opus 5.6 High 0 阻塞 `PASS`；Codex GPT-6.3 Astra XHigh B1（未保存编辑跨工作区 `v1` 键隔离）、B2（提交修订防静默丢失未保存编辑）、B3（移动端同路径重展/切态/响应身份校验）与 N3 全部修复并补齐单测，全量 232 文件 / 3,848 前端测试、4,780 Python 独立回归与硬体量预算（生产 `-4`、合计 `-4`、gzip `485,036 B <= 510 KB`）全部通过。

## 20261222-024700-step9-5-markdown

- **日期**：2026-12-22
- **分支 / 基线**：`feat/step9-5-markdown`（自举运行 `run-20261222-014201-8f876a502fe04737bc79de0b1721a01b`，基线 `main@9fe4099f`）
- **交付范围（Step 9.5：Markdown 解析器换库 `marked`）**：
  - 删除自研 `web/src/components/ui/markdown/blocks.ts`（694 行）与 `inline.ts`（651 行），引入 `marked`（`18.4.4`）并在 `web/src/components/ui/markdown/parser.ts` 实现零 `dangerouslySetInnerHTML` 词法适配层，完整保留 `render.tsx` React 渲染、KaTeX 公式与货币区分、5 种 GFM 提示块、安全链接白名单（`http:`/`https:`/`mailto:`）、表格对齐元数据与流式尾部修复。
  - `AssistantPanel.tsx` 懒加载 `MemoryDrawer` 并补齐 chunk 失败回退组件与焦点归还，保持首屏主包 `< 500 KB`（`498,480 B`）。
- **双模型 L0 终审收口**：全部修复 Claude Opus 5.6 High（B1 列表/引用内 `[标签]:` 禁被 `def` 吞掉、B2 `alignListChildren` 同级异型标记及时终止消除平方级耗时、B3 `MemoryDrawer` 加载失败防白屏）与 Codex GPT-6.3 Astra XHigh（B1–B5 + N1 流式表格正则防回溯 + N3 `>  [!NOTE]` 前导空格兼容），补齐回归测试；全量 233 文件 / 3,865 前端测试、4,780 Python 独立回归与硬体量预算（生产 `-819`、合计 `-628`、主包 `498,480 B < 500 KB`）全部通过。

## 20261222-040900-step10-assistant2

- **日期**：2026-12-22
- **分支 / 基线**：`feat/step10-assistant2`（自举运行 `run-20261222-024748-b5e5cbf8479e4adcb17e602bba7bf677`，基线 `main@28673365`）
- **交付范围（Step 10：Studio 助手第二批）**：
  - **M1**：新增纯只读模块 `src/vibebaton/assistant_takeover.py` 与 `get_takeover_brief` 工具（脱敏结构化 JSON + 中英文交接单 Markdown）；`assistant_tools_repo.py` 新增 `get_project_conventions` 只读约定扫描（有界、防符号链接越界、BOM 兼容、支持 ≥3 反引号围栏）；`assistant_actions_run.py` 新增 `suggest_signoff_annotation` 确认卡动作（严格校验 `READY_FOR_FINAL_GATE` 并按真实 diff 重建规范 `quote`，纯只读预览不触发执行锁回收）。
  - **M2**：`signoffAnnotations.ts` 导出 `stageAssistantSignoffEdit`（v2 工作区隔离 + `vibebaton:signoff-draft-updated` 同步），解耦 `signOffLineage.ts` 使 `signoffAnnotations` 独立分包（首屏主包降至 `497,509 B`）；`EmptyStage` / `panelCopy` 接入交接单与项目约定双语配方；新增 `blueprintCarryIn.ts` 非破坏性追加带入蓝图草稿。
- **双模型 L0 终审收口**：Claude Opus 5.6 High 0 阻塞 `PASS`；Codex GPT-6.3 Astra XHigh B1（`case_export.py` 补齐 HTTP Basic 与 DB 连接串凭据脱敏）、B2（`db.py:get_run(..., recover_stale=False)` 保证预览纯只读）、B3（禁用期间收到建议缓存失效并在恢复后重放）、B4（自动打开建议前重置旧 `anchor.current`）及 N2–N4 全部修复；全量 234 文件 / 3,877 前端测试、4,792 Python 独立回归与体量预算（生产 `+393 <= 400`、合计 `+798 <= 800`、主包 `497,509 B < 500 KB`）全部通过。

## 20261222-041600-step12-ui-p5c

- **日期**：2026-12-22
- **分支 / 基线**：`feat/step12-uip5c`（基线 `main@6dc804c9`；Step 11 `UI-P5A` 按决议默认跳过）
- **交付范围（Step 12 `UI-P5C`：契约安全收口、旧 CSS 清理、经验库归档与全矩阵终验）**：
  - 全仓扫描并清理 6 份样式表中的旧 CSS 规则与重复定义（`GuidedSignOffPanel.css`、`DecisionInbox.css`、`DiagnosisDefaults.css`、`LeftSidebar.css` 含重复折叠箭头规则与孤儿动画 `baton-live-pulse`、`RightInspector.css`、`BottomDock.css`，生产 CSS 净删 `111` 行）；双模型 L0 终审发现 `.bottom-dock__pass` / `.bottom-dock__fail` 由 `BottomDock.tsx:690,719` 动态拼接使用，已立即恢复并补齐 `BottomDock.test.ts` 样式契约测试。确认 `CommandPalette` 6 个重复偏好开关已在 Step 7 删净，`groups.switches` 仍服务于 `switch.assistant` 予以保留。
  - 在 `docs/ENGINEERING_LESSONS.md` 归档 Step 6.5–10 关键工程经验（`ENGINE-001`、`UI-014`、`DATA-004`），运行 `python scripts/search_lessons.py --build` / `--check` 与 `test_search_lessons` 校验通过。
  - 完成 `scripts/clean_worktrees.py` 只读盘点（`eligible_worktrees=43`、`eligible_shells=0`、`dirty_worktrees=33`、`kept_worktrees=49`）。
  - 执行最终全量五联门禁（位置注册表、`tsc --noEmit`、全量前端 vitest 含明暗/中英/动效/多分辨率矩阵契约、`vite build`、独立 Python 全量回归）与 `size_budget.py --max-net-production 0 --max-net-total 0 --max-bundle-gzip 500000` 及双模型 L0 只读终审。

## 20261222-111524-ui-review-settings

- **日期**：2026-12-22
- **分支 / 基线**：`feat/settings-redesign`（叠在 `feat/ui-review-demo` 上，基线 `main@d00d4e1e`，31 个提交，最后一个代码提交 `5384263f`，文档 `7d205364`）
- **目的**：按全项目 UI 审查结论改界面，并按「易用、优雅、美观」重做设置。先做可交互示例给用户逐条审核，45 条全部通过后才合入。
- **改动**：
  - **审批与合并**：多件待决逐件批准，命令行与 MCP 必须指明编号；手机合并核对所确认的提交号；运行链接打开对应的运行；断线有提示；失败写明原因。
  - **施工与验收**：画布自动对准进行中的任务；施工中和暂停在验收时可回看蓝图；批准按钮固定在底部；同一件事统一叫法。
  - **设置**：重排为九页（常规、外观、配置、助手、个性化、工作流、通知、远程控制、系统）；保存统一走 `settingsDrafts.tsx`，离开前提醒；可搜索设置项；旧地址由 `studio_locations.py` 的 `MOVED_ADDRESSES` 跳转。新增启动时打开的项目、可移动的数据目录（`studio_storage.py`）、字体、自定义指令、七种回复风格与真实预览、按模型统计的助手用量、自绘的时间与时区选择。
  - **助手**：按钮移到顶栏；面板可拖动，位置保存在本机，双击标题栏复位。
  - **统一细节**：全部下拉与折叠共用 `--arrow` 一种箭头（`ui/Chevron.tsx`，有测试禁止页面自画）；代码块圆角底框并着色；删除 87 条无人使用的界面文案。
  - **文档**：README、教程、AGENTS 改用新页名；经验库新增 `UI-015`、`UI-016`。`demo/ui-review/` 审核页随本次保留，供以后的界面改动使用。
- **决策原因**：
  - Codex GPT-6.3 Astra xhigh 建议缩小范围分批合入；用户决定保留全部功能并放宽净增预算，评审列出的 18 条问题已逐条修复。
  - 助手只从已配置的供应商里选模型，密钥只在「配置」页填，避免同一把密钥有多个入口。
  - 数据目录采用复制而非移动，重启后生效，原目录保留，便于退回。
  - 自定义人设的预览要请求真实模型，因此先提示可能产生费用，确认后才发送。
- **验证**：
  - 已验证：前端 3,939 条、Python 独立全量 4,812 条（跳过 7 条，提交 `7d205364`）通过，类型检查与位置注册表校验通过；45 条在审核页里逐条定位并操作；中英文共 32 个页面无缺字、无脚本错误；首屏主包 gzip `507,907 B`（上限 510,000 B）。
  - 未验证：移动数据目录后的真实重启、真实模型生成的人设预览、真手机与触屏拖动、读屏软件、Safari、Firefox。
- **体量**：生产 `+2,134`、测试 `+478`、合计 `+2,612`（`size_budget.py` 不计 `demo/`）。超出默认预算 0，由用户放宽，未给具体上限。
- **遗留**：关闭远程访问后，Studio 在重启前仍监听 `0.0.0.0`（审查条目 B1）；B3–B8 未处理。

## 20261222-112358-remote-off-refuses-lan

- **日期**：2026-12-22
- **分支 / 基线**：`fix/remote-off-refuses-lan`（基线 `main@4e2780c5`，代码提交 `873a5245`）
- **目的**：修 UI 审查条目 B1。复现时发现比原描述严重：关闭远程访问会同时停用配对认证，而监听地址在重启前仍是 `0.0.0.0`。同一局域网的设备只要把 `Host` 写成 `127.0.0.1`，不用配对就能读写项目接口。
- **改动**：
  - `src/vibebaton/web_server.py`：新增 `_from_network_while_off()`。远程访问关闭时，连接来源不是本机的请求一律 `403 Remote access is off`，网页、读写接口和 `OPTIONS` 都包括在内；已打开的运行实时推送在约 1 秒内断开。
  - `tests/test_web_auth.py`：新增两条测试，在旧代码上均失败。
- **决策原因**：
  - 按请求判断，关闭后立即生效，不必重启，也不会中断正在进行的工作。放弃「运行中重新绑定到 127.0.0.1」：Windows 使用独占端口，重新绑定可能失败，会让 Studio 整个不可用。
  - 只看真实连接来源，不看 `X-Forwarded-For`。试过一并拒绝转发请求，会破坏现有约定（关闭时用户仍可用自己搭在本机的反向代理），已撤回。
  - `VIBEBATON_ALLOW_REMOTE=1` 是用户明确放开网络的方式，行为不变。
- **验证**：
  - 已验证：在隔离实例上用本机的真实网络地址访问，关闭后读、写、网页全部 403，本机访问正常，重新打开后仍要求配对；Python 独立全量 4,814 条通过（跳过 7 条）。
  - 未验证：用另一台真实设备访问。
- **遗留**：端口在重启前仍处于监听状态，扫描端口能看到，但不提供任何内容。

## 20261222-113534-backend-audit-b3-b8

- **日期**：2026-12-22
- **分支 / 基线**：`fix/backend-audit-b3-b8`（基线 `main@5a13f877`，代码提交 `fc3ab360`、`b055cdd2`）
- **目的**：核实 UI 审查剩余的后端条目 B3–B8，按严重程度修复。B3–B7 在最新代码上均属实。
- **改动**（按严重程度）：
  - **B3 慢客户端占住全局锁**：`web_server.py` 新增 `_receive_json_body()`，请求体在拿 `_launch_lock` 之前读完并缓存。以前一台断网的手机可让发车、暂停、审批等写操作最多卡 30 秒。
  - **B4 推送整份历史**：运行推送的快照和增量只带最近 200 条事件（`STREAM_EVENT_LIMIT`，与前端 `LIVE_EVENT_LIMIT` 相同）。统计仍按全部事件计算，`GET /api/runs/<id>` 仍返回完整历史。
  - **B6 手机实时输出停住**：`MobileWorkbench.tsx` 改用桌面的分段读取，超过 256 KB 继续更新；没有可跟随的任务时，不再每 3 秒发一次必定失败的请求。
  - **B5 静态文件不压缩**：对接受 gzip 的客户端压缩文本文件，结果缓存在内存。
  - **B7 文档过时**：`AGENTS.md` 不再另记进度，只指向 LOG-INDEX；中英 README 改用统一的全量命令，修正「自动升级」的 RFC 链接。中文 README 的设置页名上次合入时漏改，一并补上。
  - **前端测试遗留**（上次 UI 合入引入）：助手关闭时的焦点查找在测试环境里报未处理错误，使 `vitest` 退出码为 1；箭头检查不认 CRLF。两处已修。
- **决策原因**：
  - B8（`web_server.py` 约 8,400 行、`engine._execute_task` 过长）不单独重构：它不影响行为，大规模搬移风险高于收益，按审查建议随后续改动分块拆。
  - B4 只裁推送，不裁普通接口，避免影响依赖完整历史的调用方。
- **验证**：
  - 已验证：新增 `tests/test_web_responsiveness.py` 三条测试，在旧代码上均失败；Python 独立全量 4,817 条通过（跳过 7 条，提交 `fc3ab360`，其后只改了两个前端文件）；前端 3,940 条通过且退出码为 0。
  - 新旧代码实测（3,000 条事件的运行）：推送一次 1,358 KB → 92 KB；主脚本传输 1,566 KB → 509 KB；有设备卡住时暂停运行，6 秒超时 → 0.03 秒。
  - 未验证：真实手机与真实弱网。

## 20261222-113923-assistant-proposal-format

- **日期**：2026-12-22
- **分支 / 基线**：`fix/assistant-proposal-format`（基线 `main@5a13f877`，代码提交 `340031f1`，已并入 `main@6bfb81dd`）
- **目的**：修复助手回答末尾出现「有一条动作提议格式不对，已忽略」。只影响不带工具的通道（CLI 档和只读页面档）；这些通道没有参数 schema，被拒后也不会重试。
- **根因**（用真实的 `claude_sub/claude-opus-5-6@high` 复现）：
  - 反问用户时必须用 `q_1`、`opt_1` 编号和固定字段，提示词却只写了 `{"questions":[...]}`，模型只能猜，复现时因 `question` 字段被拒。
  - 动作只列了参数名，没有可选值；也没有告诉模型项目里有哪些角色，模型猜了不存在的 `reviewer`。
  - 临时对话不允许保存记忆，模型事先不知道；被拒后仍提示「格式不对」。
- **改动**：
  - `assistant_questions.py`、`assistant_tools_actions.py`：提示词给出完整的提问示例和限制，参数附带可选值或类型（直接取自动作 schema）；审批关卡的 schema 补上可选值。
  - `assistant_tools_run.py`：Studio 目录增加角色名及其模型，临时对话增加一条说明。
  - `assistant.py`、`assistant_action_fence.py`：格式正确但当前不能执行的动作，改为提示「有一项操作现在不能执行，没有生成确认卡」。没通过校验或不能执行的动作和提问会记一条带原因的警告，用启动器打开 Studio 时写入 `studio.log`。
- **决策原因**：
  - 校验规则不放宽。问题在于规则没有告诉模型，放宽校验会让两种通道的行为不一致。
  - 角色名放在用户消息的数据段，不放系统提示，因为它来自项目配置。
- **验证**：
  - 已验证：新增 3 条测试并加强 1 条，在旧代码上均失败；助手与审批策略相关的 70 个模块共 707 条通过。真实模型：Claude 8 个问题、Gemini（`agy_sub/gemini-helium@high`）3 个问题，没有动作被丢弃。
  - 同步更新了逐字固定的系统提示和按提示词大小标定的压缩阈值测试，断言不变。
  - 并入最新 main 后，Python 独立全量共 4,820 条，通过 4,813 条、跳过 7 条（报告 `f15c48261740-742b3ec6e607`）。
  - 未验证：Studio 页面上的实际显示。

## 20261223-070407-ui-distinct-surfaces

- **日期**：2026-12-23
- **分支 / 基线**：`feat/ui-distinct`（基线 `main@b521e87f`，代码提交 `214bb284`，示例提交 `39a19d37`）
- **目的**：用户认为界面过于简洁、很多地方区分度不够，整体显得乱，要一套更优雅、有差异的方案。逐条审核 15 项，全部通过。
- **改动**：
  - **底色分四层**（`index.css`，深浅两套）：左栏、画布、面板、卡片依次变亮，新增 `--rail`。实验室左栏、设置页导航和底栏一并采用。
  - **颜色只有一个意思**：铜色表示「棒已交出」（通过的任务、走过的连线和阶段），黄色表示等人决定，蓝色进行中，红色失败。没开始的任务卡是虚线空框。
  - **标题和数字分级**：新增 28px 的 `--fs-figure`；运行总览先看「已完成 x / y」和进度条，验收页结论先读到。
  - **画布状态修正**（`liveRunGraph.ts`）：
    - 正在跑门禁的任务漏了 `GATE_CHECKING`，原来显示得像没开始。
    - 评审卡照搬里程碑状态，任务还在跑就显示「运行中」并计时；L0 验收卡照搬整个运行的状态。现在没轮到时都显示没开始，失败只标在真正失败的卡上。
  - **蓝图与实验室**：对话气泡分色，开工准备少套一层框，施工中回看蓝图接力线不断；实验室播放时只有通过的节点是铜条，小地图跟着变色，图例文字同步。
  - `demo/ui-review`：清单和示例数据换成本轮的 15 条。
- **决策原因**：
  - 之前几轮按「去框、去色、统一灰阶」做，层级和状态的差别被一起去掉了。这次只在该分清的地方加差别，不用渐变和装饰卡片。
  - 评审卡按「任务是否全部通过」判断，不改引擎。引擎一开工就把里程碑标成 `RUNNING` 是调度需要，改它影响面大。
  - 里程碑失败但没有任务失败、或运行失败而找不到失败的卡片时，仍把红色留在评审卡或 L0 上，避免整张图看不出问题。
  - 放宽两条样式约束（`tokensContract.test.ts`）：允许 `--fs-figure`，允许验收页使用 `--status-waiting`。
  - 净增超出「净增不超过 0」的预算，用户已放行。
- **验证**：
  - 已验证：前端 3,949 条通过，类型检查通过；新增的状态测试在旧代码上失败。首屏主脚本 gzip 508,994 → 508,940 字节。深浅两色逐屏看过施工、待决、失败、验收、启动、设置、蓝图对话和实验室。
  - Python 独立全量共 4,820 条，通过 4,813 条、跳过 7 条（报告 `39a19d37f087-9f8a2a0d9655`）。`size_budget.py` 只有净增一项超预算：产品代码 +244 行，测试 +53 行。
  - 未验证：英文界面、真实手机；暂停时的 L0 卡片只有测试覆盖。
- **遗留**：
  - 实验室预设里的卡片间距太近，连线上的「通过」「失败」仍会压到卡片边。
  - `deriveLiveRoleStates`（88 行）只有测试在用，未删。

## 20261223-075142-small-defects

- **日期**：2026-12-23
- **分支 / 基线**：`fix/small-defects`（基线 `main@db786cd3`，代码提交 `b7ca9b75`、`eecdf05a`）
- **目的**：盘点未完成事项后，用户要求先修小缺陷。三处界面改动经用户在审核页逐条看过，全部通过后合入。
- **改动**：
  - **切换项目误用旧项目**（`GuidedSetupStep.tsx`）：手输的路径还没打开时，继续、接受推荐、手动配置、开启版本记录、应用工作树预置和自动前进全部先停用，并写明当前仍是哪个项目；「打开」变成主按钮，「恢复默认」改叫「取消切换」。旧版在扫描期间改路径，扫描一结束就自动进入旧项目的下一步。
  - **新人运行失败没有诊断**（`diagnosis.py`）：选模型时把这次运行发车时的阵容排在最后作为候选。新项目用示例配置时，配置里的角色可能一个都不可用。
  - **发车前看不到起点**：新增只读接口 `GET /api/workspace/launch-base`（`git_ops.launch_base`），确认弹窗写明基准分支和提交号，以及不包含的提交和未提交改动；基准分支不存在时提示。改版运行写「上一轮运行的成果」。
  - **里程碑修复重复跑全量**（`engine.py`）：提示词由「跑门禁」改为只复现失败、跑相关测试，完整门禁由引擎执行。
  - **零碎**：`plan_role_normalized` 补中英文标题；8 套实验室预设的列距统一为 340；删除只有测试在用的 `deriveLiveRoleStates`。
- **决策原因**：
  - 诊断候选只追加、不改原有顺序，现有用户选到的模型不变。
  - 关闭配置抽屉后，发车栏仍可用：它写的是真实的当前项目，只有抽屉里的操作会让人误以为已切换。
  - 起点只展示、不拦截，发车时仍由服务端校验。弹窗每次打开都重新读取；打开期间基准分支有新提交时不会刷新。
  - 预设列距取 340，与施工画布的 `LIVE_COLUMN_GAP` 一致；已保存的自定义画布不受影响。
- **验证**：
  - 已验证：项目切换、失败诊断、起点接口和修复提示词的新测试在旧代码上均失败；前端 3,954 条通过；Python 独立全量 4,822 条，通过 4,815 条、跳过 7 条（报告 `b7ca9b750d5e-e055926dace5`，其后只改了前端和示例）。在隔离示例里用鼠标键盘走通填路径、取消、打开，看过发车弹窗中英文。首屏主包 gzip `508,908 B`（上限 510,000 B）。
  - 未验证：真实模型的失败诊断；修复提示词在真实运行里能省多少时间；手机显示。
- **体量**：生产 `+8`、测试 `+95`、合计 `+103`，超出净增 0 的预算，用户已放行。
- **遗留**：恢复或重试同一次运行时，`plan_role_normalized` 会重复记一条。

## 20261223-085203-docs-post-v130

- **日期**：2026-12-23
- **分支 / 基线**：`docs/post-v130`（基线 `main@da291564`，提交 `f187db82`）
- **目的**：v1.3.0 之后合入了五百多个提交，更新日志、README、路线图都没有写，RFC 索引也有缺漏。草稿经用户在审阅页看过后通过。
- **改动**：
  - `CHANGELOG.md`：新增 `Unreleased` 一节，按新增、变化、修复、安全四类写 2026-12-13 至 2026-12-23 的内容。
  - `README.md`、`README.zh-CN.md`：新增「无人值守与整期上限」「评审职责分离与费用锁」，其余新能力写进原有段落；测试数更新为 8,776（前端 3,954、Python 4,822）；接口表补 4 行。
  - `docs/assets/`：施工页、验收页、手机端三张截图重拍，数据是把 `demo/ui-review` 的演示项目译成英文，未调用模型。
  - `docs/ROADMAP.md`：新增 Stage 8，标明尚未发布版本。
  - `docs/`：从 Git 历史取回并归档 Step 2、Step 6–10 的七份 RFC，登记到 `RFC_HISTORY.md`；更正 `UPCOMING_PHASES_PLAN.md` 里的「未立项」等旧状态；决议第五节注明 Step 0–12 已完成；教程的 CLI 驱动数改为 9。
- **决策原因**：
  - 原有功能说明不删，新内容融入原段落，避免读者找不到旧能力。
  - 归档的 RFC 只改相对链接，正文保持当时原样。
  - 关闭远程访问后端口仍对局域网开放的旧问题照实写进更新日志的安全一节，用户审过。
  - 版本号、标签和 GitHub Release 都没动，等用户决定。
- **验证**：
  - 已验证：发布文档、版本一致性、桌面启动与经验检索四个测试模块 40 条通过；八份文档的本地链接都有效；命令参数、接口、默认值、助手操作数对照代码核过；中文 README 目视看过排版，其余几份用脚本查过图片、横向溢出和残留星号。
  - 未验证：GitHub 页面上的最终显示。
- **遗留**：时间线图 `docs/assets/timeline-*.svg` 仍到 v1.3.0，发版时再加。

## 20261223-092839-v140-release

- **日期**：2026-12-23
- **分支 / 基线**：`release/v1.4.0`（基线 `main@1645954b`，提交 `3db1c59e`、`a6714a77`）
- **目的**：发布 v1.4.0，收录 v1.3.0 之后的全部改动。用户审过发布草稿后同意发布。
- **改动**：
  - 版本号 1.3.0 → 1.4.0：`pyproject.toml`、`src/vibebaton/__init__.py`、`web/package.json`、`web/package-lock.json` 和两份版本测试。
  - `CHANGELOG.md` 的 `Unreleased` 改为 `[v1.4.0] - 2026-12-23`，开头加升级说明；`docs/ROADMAP.md` Stage 8 标为已发布。
  - 中英文 README 版本表加一行；`docs/assets/timeline-*.svg` 加入 v1.3.0 节点，末端改为 v1.4.0。
  - GitHub 发布说明用中英文写，升级注意事项放在最前，不另存进仓库。
- **决策原因**：
  - 用次版本号：新功能多，且一次运行有多件待决时 `baton resolve` 必须指明编号，脚本可能要改。
  - 安全提示照实写进发布说明。用 v1.3.0 实测：监听 `0.0.0.0` 时关闭远程访问，局域网请求不用配对就返回 200；v1.4.0 返回 `403 Remote access is off`。
- **验证**：
  - 已验证：Python 独立全量 4,822 条，通过 4,815 条、跳过 7 条（报告 `3db1c59ec9ba-dc1981853ce7`，其后只改了更新日志的措辞）；前端 3,954 条、类型检查和构建通过；首屏主包 gzip `508,917 B`；打包后在干净环境安装，`--version`、`init`、`presets`、`doctor` 正常；v1.3.0 建的项目和状态库能直接打开，配置文件不变，新策略保持关闭。
  - 未验证：真实的 Python 3.11 环境（只查了语法兼容）、macOS。
- **过程记录**：改了 `package-lock.json` 的工作树要先接上匹配的 `web/node_modules`，否则全量入口会直接拒绝运行。

## 20261223-200415-review-separation-launch

- **日期**：2026-12-23
- **分支 / 基线**：`fix/review-separation-cli`（基线 `main@6d0163d1`，提交 `dfe3317b`、`523f3aa3`、`b83c883f`、`bb8ddea0`、`d39b83e7`）
- **目的**：Step 7–10 的 6 次自举都设了 `review_separation = "default"`，规则却一次也没启用，也没有任何提示。通过的 9 个里程碑里，8 个由最后写代码的模型自己评审。用户要求修复，再彻底自查一遍。
- **原因**：`engine.create_run` 用内置型号表判断规则能否启用，表里没有 `claude-opus-5-6` 和 `gpt-6.3-astra`。两者被当成身份不明，剩下的评审模型不足两个，规则自动停用。Studio 用的是已同步的目录，不受影响。
- **改动**：
  - **发车**（`engine.py`、`cli.py`、`mcp_server.py`、`review_separation.py`）：命令行和 MCP 改用本机已同步的型号目录，只计入已就绪的渠道。规则启用不了时，终端和 MCP 回复写明原因，并列出没有计入的模型。
  - **战报**（`report.py`）：选了规则但没启用的运行，多一节说明原因。
  - **返修**（`engine.py`、`web_server.py`）：档位沿用父运行选的，不看项目现在的设置。已启用的照旧沿用；选了规则但当时没能启用的，按现在的目录和就绪状态重新判断；选不限制的，子运行也不限制。
- **决策原因**：
  - 就绪渠道取发车检查的结果，没登录的评审不算数。剩下不足两个评审型号时，规则停用并提示。够两个时照常启用，恰好缺席的是里程碑评审时，仍要跑到里程碑才停，这次没有处理。
  - 运行中的派发和修复不改，代码与 v1.4.0 相同。`523f3aa3` 至 `bb8ddea0` 曾改过「评审限流时谁来接手」，每轮复查都找出新漏洞，最重的一种会让运行失败且重试无效。规范 AC03 写的是等待冷却、不换同型号备用，没说有别的合规评审空着时怎么办。v1.4.0 一律等，让规则生效也用不着改它，所以在 `d39b83e7` 全部撤回，要不要换人由用户另定。
- **影响**：用了新型号的阵容从命令行或 MCP 发车后，规则会真的拦人。
  - 首选评审限流时不再马上换人。知道恢复时间且不超过 `max_quota_sleep_sec`（默认 6 小时）就等到恢复，超过就马上停下等人。不知道恢复时间时等 4 次，第 5 次还限流就停，按默认间隔约 80 分钟。本机 60 次历史运行里有 2 次碰到评审限流。
  - 里程碑最后由首选评审写入时，只剩备用能评审。备用崩溃、登录过期或格式连续两次不对，也会停下。
  - 停下后批准即可重新评审，登录过期的先登录。限流还没过的，先把首选评审换成另一个合规模型再批准，只补备用没有用。
- **验证**：
  - 已验证：7 个新测试在旧代码上都失败；逐处撤掉改动共 18 处，测试都能发现。按本机阵容，用替身模型程序从命令行实际发车：v1.4.0 由 Opus 5.6 评审自己写的代码，修复后改由 GPT-6.3 Astra 评审。32 个离线场景里，命令行发车与 v1.4.0 规则生效时结果一致，包括限流、崩溃、登录过期、欠费和中途被杀。独立复查另用 152 组场景对比新旧命令行发车，没有一组变成失败，结果不同的都是在等限流恢复，或按规则停下等人。Python 独立全量 4,829 条，通过 4,822 条、跳过 7 条（报告 `d39b83e75431-ae46d1b1af51`，其后只改文档）。
  - 未验证：真实模型的限流文字和恢复时间、macOS、Python 3.11。没有改前端，没有重跑前端测试。
- **体量**：生产 `+63`、测试 `+222`、合计 `+285`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：自查另外发现的问题没有改，清单另存本机，待排期。合入后要更新 `.bootstrap-runner`，自举才会用上这次修复。

## 20261223-231544-run-recovery

- **日期**：2026-12-23
- **分支 / 基线**：`claude/brave-tereshkova-728a47`（基线 `main@6d0163d1`，代码提交 `521ec348`；收尾时并入 `main@5d6d39fd`，合并提交 `40592ce8`）
- **目的**：当天的全项目自查里，有五条属于同一类问题：出过一次小状况，整条运行就再也推不动。本轮只修这五条。
- **改动**：
  - **服务商余额耗尽**（`db.py`、`quota_parser.py`）：欠费标记会拦住调用，原来又只有调用成功才能清掉它，充值后也恢复不了。现在人工批准或引擎启动时放行一次，仍欠费会重新记录。「exceeded your current quota」带有重试秒数时按冷却处理。
  - **首次施工被打断**（`engine.py`、`repair_recovery.py`）：暂停或引擎退出时，给没结束的调用补上结束记录。再继续时换一个新目录重做，旧目录里的半截草稿保留。
  - **修复没有结果**（`db.py`、`engine_review.py`）：评审打回后的修复遇到模型报错、卡住或限流，当场按「已计次、失败」结账。门禁修复和结果不明的修复，在人工重试或接管交还时结账，再开新一轮。已经并入里程碑分支的修复不重修，只补跑门禁和评审。
  - **修复或评审途中暂停**（`engine_repair.py`、`engine_review.py`、`unattended_meter.py`）：里程碑修复返回后先并入再停；任务修复和任务评审回到同一轮接着做；门禁失败后的补修中途暂停也能接上。
  - **评审途中引擎被杀**（`db.py`、`engine.py`）：确认旧进程已退出后，把没有结果的评审记为中断，对同一提交重新发起；重试和交还也能替换它。
- **决策原因**：
  - 欠费标记不按时间自动解除，只在有人批准或引擎启动时放行一次，避免反复派给欠费的服务商。
  - 在 Windows 上实测，引擎被杀后模型进程仍活着，还可能往旧目录写文件，所以重做一律换新目录。
  - 引擎退出时结果不明的修复，仍按 Phase 32 的规则不自动重做：「继续」会停下，点重试或交还才往下走。
  - 普通模式的里程碑事件内容不变（有测试固定），恢复时改为兼容两种记录。
  - 里程碑自动返工累计最多两次、之后转人工接管的规则没动，模型报错也算一次。
- **验证**：
  - 新增 `tests/test_run_recovery.py` 15 条，在 v1.4.0 源码上全部失败，在新代码上全部通过。
  - 用真实的 `baton` 进程加替身模型程序演练，环境里没有任何真实模型程序：普通模式 92 个场景、无人值守 65 个场景，走的是「出状况 → 恢复 → 跑完」。五条的场景先在 v1.4.0 上复现过卡死，在新代码上都能走到等待验收。其中 27 个场景先用 v1.4.0 把运行卡死，再换新代码点一次重试或交还，也都跑完了。没走到终点的 8 个都停在「返工满两次」的旧规则上，普通模式下随后接管交还能跑完。并入 `main` 后，在评审职责分离已启用的配置下又跑了 97 个场景，只有 3 个停在同一条规则上，其余都走到等待验收。
  - 并入 `main` 后，Python 独立全量 4,844 条，通过 4,837 条、跳过 7 条（报告 `40592ce8d627-7aa139fb06f3`，其后只改日志）。再与 `fix/rework-rules@3ae8d816` 临时合并，相关 69 个模块 1,289 条通过。
  - 未验证：真实服务商的欠费与充值、真实模型的修复和评审；Linux 与 macOS 上的进程演练（测试在 WSL 里跑过）；界面只核对了代码。
- **体量**：生产 `+73`、测试 `+348`、合计 `+421`，超出净增 0 的预算，待用户放行。`engine_repair.py`、`engine_review.py` 都是 1,500 行，正好到上限。
- **遗留**：
  - 暂停或引擎退出正好落在任务自己的门禁运行期间时，「继续」会失败一次，再点重试能接着跑，但这次写好的内容要重写。引擎死在里程碑修复之后的门禁里也要点一次重试，内容会保留。
  - 能修的席位都在长时间限流时，普通模式仍直接判失败，是否改成停下等人待用户决定。评审要求修订计划后遇到这种情况，普通模式在限流解除后重试已能恢复；无人值守批准后仍走不下去，和这项决定一起改。
  - 无人值守下返工满两次后，批准会弹回同一条待办，也不能接管。这是原有问题，本轮没改。

## 20261224-024611-limited-repairs

- **日期**：2026-12-24
- **分支 / 基线**：`claude/brave-tereshkova-728a47`（基线 `53b4147b`，代码提交 `138cdb65`）
- **目的**：有人值守的运行在返修时，如果能修的模型都在限流，且等待超过 `max_quota_sleep_sec`（默认 6 小时），原来直接判失败，也不说明是限流。用户决定改成停下等人，限流过后批准就接着修。
- **改动**：
  - **停下等人**（`engine.py`、`engine_repair.py`）：任务返修、里程碑返修、门禁修复、修订计划后的修改和延期项整合，遇到能修的模型都没有额度时，开一条一般待办。普通模式和无人值守用同一种待办，逐个写明模型、是限流还是余额用完、预计恢复时间。
  - **批准后接着修**：回到同一轮返修，不多计次数。限流没过就批准会再次停下，不调用模型。
  - **写到一半撞上限流**（`engine.py`、`db.py`）：原来以「可能有未核实的修改」判失败。现在也停下等人，批准后从上一个完成的版本重新返修，未写完的修改留在原目录。里程碑的这次中断不占自动返工的两次上限。
  - **修订计划**（`engine.py`）：查找修订批准时只认当前绑定的那条，后来的额度待办不再挡住它。无人值守批准限流后走不下去的问题随之解决。
  - **补上一条的缺口**（`db.py`、`engine.py`）：重试保留了已并入的里程碑修复，但门禁重跑又失败时，原来仍会卡住。现在在那次提交上继续返修，并把失败的门禁输出交给模型。
- **决策原因**：
  - 余额用完按同样方式处理。首次施工、评审和无人值守原来就把限流和余额用完都当成等人，返修单独判失败没有道理。
  - 登录过期没有动：普通模式返修时仍判失败，无人值守等人。
  - 写到一半的修改不接着用。Phase 32 的规则是未核实的输出不转给下一次调用。
  - 「驳回」沿用现有做法，运行暂停，再继续时重新询问；限流已过的里程碑会直接接着修。「中止」只出现在评审职责分离的待办里，对额度待办返回 400，不改变运行。
  - 没有改前端。待办文字由服务端给出，界面原样显示。
- **验证**：
  - 新增 `tests/test_limited_repairs.py`，加上 `test_repair_routing.py`、`test_run_recovery.py` 里的新用例，在改动前的代码上全部失败，在新代码上全部通过。另有 3 条旧测试固定了「普通模式直接失败」，按用户决定改成等人。
  - 真实 `baton` 进程加替身模型：限流相关 172 个场景，覆盖普通、无人值守、启用评审职责分离三种配置，返修停下等人之后，批准都能接着修到等待验收；提前批准没有多花模型调用。A1–A5 的 126 个恢复场景重跑，只有 6 个停在「返工满两次」的旧规则上，与上一条一致。
  - 用浏览器看过待办列表和决定面板，文字完整，选项只有批准和驳回。
  - Python 独立全量 4,848 条，通过 4,841 条、跳过 7 条（报告 `138cdb652292-b6a9de953e4c`，其后只改日志）。与 `fix/rework-rules@675f0b9e`、`claude/unruffled-burnell-8880e4@3d562898`、`claude/serene-babbage-b114a2@c7e88994` 临时合在一起，相关 73 个模块 1,337 条通过。
  - 未验证：真实服务商的限流文字和恢复时间、真实模型；没有改前端，没有跑前端测试。
- **体量**：本轮生产 `+83`、测试 `+180`、合计 `+263`；整个分支合计 `+684`，超出净增 0 的预算，待用户放行。`engine_repair.py` 由 1,500 行降到 1,497 行，`engine_review.py` 没有改。
- **遗留**：
  - 首次施工写到一半撞上限流，两种模式仍直接判失败，重试可以恢复。
  - 任务停在额度待办上时不能更换模型，里程碑可以。以前失败后重试时能换。要补需要改服务端两处和前端一处判断。
  - 任务的范围复核停下等人，批准后即使评审通过，也会以 `Stale or unverified scope policy` 失败。v1.4.0 就有，本轮没改。
  - 限流只有一两秒时，核对目录期间就已恢复，也会停下问一次。

## 20261224-062000-quota-wait-recovery

- **日期**：2026-12-24
- **分支 / 基线**：`fix/quota-wait-recovery`（基线 `claude/brave-tereshkova-728a47@5f0ea9a9`，提交 `9e952567`）
- **目的**：复查上一条时发现，里程碑失败后点「修复并继续」，如果修到一半模型都没有额度，运行会停下等人，但批准后走不下去：没写内容的那次批准后直接失败，写到一半的还会记下一条没有目标的重试，之后重试和交还都报错。v1.4.0 在这里直接判失败，重试和交还也都救不回来。
- **改动**：
  - `milestone_recovery.py`：额度用完时停在这个里程碑上等人，写明限流的模型和恢复时间，并清掉隔离目录。目录由这次受理建立，里面只多了模型没写完的内容。批准后按普通重试重新返修，要再确认一次修改范围。
  - `db.py`：没有任务也没有里程碑的批准，不再写重试记录。
- **验证**：
  - 已验证：新测试在旧代码上失败。返修、恢复、交还和无人值守相关的 57 个模块 1,169 条通过。和其余待合入分支合在一起跑的 Python 独立全量 4,879 条，通过 4,872 条、跳过 7 条（提交 `0f7da154`，报告 `0f7da154e59c-63ff1ef56b8f`）。
  - 未验证：真实服务商的限流文字、真实模型。
- **体量**：生产 `+11`、测试 `+31`、合计 `+42`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：
  - 写到一半撞上限流后先点「驳回」再继续，运行会先失败一次，再重试才接着走。
  - 限流待办的文字只有中文。
## 20261223-211231-mcp-utf8-and-real-cost

- **日期**：2026-12-23
- **分支 / 基线**：`claude/serene-babbage-b114a2`（基线 `main@6d0163d1`，提交 `68ba338b`、`62ea8833`、`9b9e7dd2`、`1a860836`，已并入 `main@5d6d39fd`），待用户确认后合入
- **目的**：修自查条目 G1、C1、C2。`baton mcp` 在中文 Windows 上基本用不了，本机的 Antigravity 就是这样接入的；近一半调用没有记下费用，费用上限看不到这些花费。
- **原因**：
  - MCP 进程按系统编码（GBK）收发，协议要求 UTF-8。
  - OpenCode 和 agy 报的输入 token 不含缓存部分，引擎却当成已包含。缓存多于输入时数字自相矛盾，费用直接放弃计算。Gemini 在行情表里的名字带 `gemini/` 前缀，查价时认不出来。
  - Claude 每次都报了金额，引擎没有读，只按单价表估算。单价表没有 1 小时缓存写入的价格（输入价的 2 倍），Opus 5.6 又不在表里。
- **改动**：
  - `mcp_server.py`：启动时把标准输入输出设为 UTF-8。收到无效字节回解析错误，不成对的代理字符按 JSON 转义发出，服务不再因此退出。
  - `cli_output.py`、`pricing.py`、`cli_runner.py`：OpenCode 的缓存读写、agy 的缓存读计入输入；查价认得 `gemini/` 前缀，已有的行情缓存不用重新同步；Claude 用自报的 `total_cost_usd`，单价表只补缺。
- **决策原因**：
  - 口径以实物为准。agy 真实日志里，每一步的 `input_tokens` 加 `cache_read_tokens` 才等于不断变长的上下文；OpenCode 2.6.7 的代码里，`input` 只取未缓存部分。
  - 用户自己填的单价仍排在 Claude 自报金额前面。那是明确的设置，不能悄悄失效。
  - 命令行遇到不认识的型号会猜价格，这时仍按单价表算。新版用 `costBasis` 标明是牌价、公司价目表还是不认识，以它为准；旧版没有这个字段，只看型号名是不是 Claude。
  - 金额为 0 要分两种：请求被拒绝，确实没有花费，照记 0；中途崩溃时命令行写的是全 0 的固定记录，不管之前花了多少，仍算未上报。后一种是独立复查发现的，改在 `1a860836`。
  - 没有往内置表补 Opus 5.6：自报金额已经够用，行情表收录后会自动查到。
  - 旧记录不回填：原始输出没有保留，库里也分不出缓存写入。42 次旧运行里有 6 次的战报合计会多出 0.2 到 0.8 美元，因为其中的 Gemini 调用现在查得到单价。
- **影响**：
  - 设了费用上限的项目会更早停下。Claude 的金额约为原来的 1.5 倍；Opus 5.6、OpenCode、Gemini 从没有金额变成实际金额。
  - 无人值守的推荐费用线按历史记录算，旧记录偏低，头几次运行可能很快提醒或停下。例如 Step 7 的自举只记到 0.29 美元，实际 48.15 美元；如果它是项目里唯一完成的运行，推荐的停车线只有 2 美元。
  - 本机没有项目设费用上限，主项目也没开无人值守，合入后只是显示的金额和输入 token 变大。
- **验证**：
  - 已验证：新测试在旧代码上都失败。按 README 模板启动真实的 `baton mcp`，在本机运行数据的副本上查询 14 次：旧代码 0 次正常（7 次回复不是 UTF-8，7 次服务退出），新代码 14 次正常；中文说明写入后读回一致。12 月 19 日以来 285 次真实调用逐条回放，旧代码的结果与库里记录全部一致；新代码有金额的 159 → 285 次，合计 322.87 → 556.79 美元，OpenCode 输入 540 万 → 1.23 亿 token。Claude 的金额取自它自己的会话合计，抽查 6 次，与当时输出的 `total_cost_usd` 完全相同。Python 独立全量 4,832 条，通过 4,825 条、跳过 7 条（报告 `1a860836fec3-65a0c7c29d72`，其后只改文档）。此前并入 `main` 后的那次全量里，`test_gate_process_cleanup` 有一个等待进程退出的用例首跑失败、复核通过，最终这次没有出现。
  - 未验证：Antigravity 里的实际调用；按要求没有启动真实的模型程序；macOS。4 次较早的 Claude 调用找不到自报金额，按单价表计，约少 1.2 美元。没有改前端，没有重跑前端测试。
- **体量**：生产 `+26`、测试 `+76`、合计 `+102`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：助手面板里 Claude 新型号仍没有费用，它走另一条估算路径。Claude 的 token 数不含子代理（命令行的 `usage` 就不含），金额已包含。合入后要重启 Antigravity 里的 MCP 服务，并更新 `.bootstrap-runner`。
## 20261223-230021-rework-rules

- **日期**：2026-12-23
- **分支 / 基线**：`fix/rework-rules`（基线 `main@5d6d39fd`，提交 `433241c0`、`853a4323`）
- **目的**：改两条返工规则。自查时列为待用户决定的事项，用户选了「按建议办」。
- **改动**：
  - **返修提档**（`repair_routing.py`）：写进配置或发车时确认过的型号，返修时可以提高思考强度、接手，也可以当备用，不再要求服务商自己的清单里列出它。强度仍要由命令行声明。实际受益的是 `claude_sub` 上比内置表新的型号。
  - **返工计数**（`unattended_limits.py`、`unattended_meter.py`、`unattended.py`）：里程碑的第一次返修计入返工次数，范围挂账仍不计。新发车的运行记计量版本 2；已经发出的运行保持版本 1，按旧算法计。
- **决策原因**：
  - Claude Code 没有可读的型号清单，`claude-opus-5-6` 因此不能提档。关键任务第二次被打回，或第一次就判重大返工，运行直接以 `unknown_effort` 失败；批量任务返修时，备用 Opus 5.6 也被跳过。返修席位只来自用户配置和发车确认，不会混进系统自己挑的型号，那道检查在这里没有必要。这条取代 P32 第 3 节的 `provider_listed` 条件和 AC26。系统自己推荐型号时仍按 P31 的规则。
  - 里程碑没有「首次执行」，第一次普通写入就是返修。P33 第 5 节的「首次执行不计」只适用于任务；人工重试后的首次写入照旧计 1 次。
  - 计数变大，会让 v1.4.0 发出、还没合入的运行突然超过停车线，而 Studio 里看不到出路，所以用 P33 留好的计量版本区分新旧。
- **影响**：
  - 命令行和 MCP 发车时，任务自己的检查一直不过也会提档，从 medium 起最多多跑 3 次更高强度。内置表里的型号原来就这样。
  - 专家接手时会用主选专家，不再因为型号新而落到备用，里程碑评审可能随之换人。里程碑评审至少要配一个与主选专家不同的模型。
  - 返工停车线的最低值仍是 6。历史返工很少的项目，6 个里程碑各返修一次就会停下等人，在 Studio 调高上限即可继续。
  - v1.4.0 打不开新版发车的无人值守运行。
- **验证**：
  - 已验证：新增和改过预期的测试在旧代码上都失败。用替身模型程序实跑：第二次打回、重大返工、里程碑两次打回、批量任务换备用，v1.4.0 都以失败结束，现在都能跑完。v1.4.0 发出的无人值守运行用新版打开后返工数不变，能批准合入；新版发出的按新算法计。Python 独立全量 4,831 条，通过 4,824 条、跳过 7 条（报告 `853a4323b5d8-42713e8386f6`，其后只改文档）。
  - 未验证：真实的 Claude 收到它不支持的强度时会怎样、macOS、Python 3.11。没有改前端，没有重跑前端测试。
- **体量**：生产 `+3`、测试 `+31`、合计 `+34`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：从没打开过 Studio 的电脑没有同步过的型号目录，新型号仍不能提档。

## 20261224-015500-rework-metering-mark

- **日期**：2026-12-24
- **分支 / 基线**：`fix/rework-rules`（接在 `3ae8d816` 之后，提交 `7cf479e2`、`a849aae4`）
- **目的**：修正 `20261223-230021-rework-rules`。合入前的独立审查发现，那次改动让 v1.4.0 读不了新版发的无人值守运行，而且不只是那一次运行打不开，Studio 的整个运行列表和收件箱都会报错，不符合 P33「旧版本能读历史运行」的回退约定。
- **改动**（`db.py`、`unattended_meter.py`、`unattended.py`）：计量快照恢复原来的写法，新算法的标记改记在运行创建事件里，旧版会忽略多出的字段。子运行沿用父运行的标记，所以 v1.4.0 发出的运行和它的子运行仍按旧算法计。
- **更正上一条**：
  - 「v1.4.0 打不开新版发车的无人值守运行」不再成立。旧版打开时按旧算法计数。
  - 「现在都能跑完」说的是从命令行和 MCP 发车。从 Studio 发车时，第二次打回和重大返工要先打开「本次返修允许同型号提高推理强度」，默认关着时仍会失败，和 v1.4.0 一样。批量任务换备用不受影响。
  - 合入前发出的运行，返修能用的强度在开工时就定了，合入后仍按旧规则。第二次打回失败后，第一次重试就要手工选更高强度，或者重新发车。
- **验证**：
  - 已验证：改过的测试在旧代码上失败，在新代码上通过。用新代码创建无人值守运行，再用真正的 v1.4.0 服务端打开，运行列表、最新运行、收件箱和这次运行的页面都正常返回，改之前前三个返回 500。Python 独立全量 4,831 条，通过 4,824 条、跳过 7 条（报告 `a849aae46f76-654d70b1b329`，其后只改文档）。
  - 未验证：真实模型、macOS、Python 3.11。没有改前端。
- **体量**：本次生产 `+6`、测试 `+12`。整个分支生产 `+9`、测试 `+43`、合计 `+52`，超出净增 0 的预算，合入前由用户决定是否放行。
## 20261223-221250-blocked-review-and-replan

- **日期**：2026-12-23
- **分支 / 基线**：`claude/unruffled-burnell-8880e4`（基线 `main@6d0163d1`，提交 `03fabef0`、`cfcbb5b5`，已并入 `main@5d6d39fd`），待用户确认后合入
- **目的**：修自查条目 A6、A7、A8。从验收页退回蓝图修改再启动，子运行必定失败；里程碑没有合规评审模型时，桌面和命令行都没有能用的选项，「改派其他评审模型」点了又回到原处。这次直接施工，没有用自举：任务要求全程用替身模型，界面又要先给用户看示例。
- **原因**：
  - 退回蓝图时，子运行的规范是父运行原文加整份修订蓝图。两份的验收条件都从 AC-1 编号，计划里的引用找不到唯一一条。
  - 这类决策只接受改派、单次豁免、重做、中止。桌面对里程碑只显示「批准」「驳回」，服务端都拒绝；命令行不认这四个选项，不带编号的 `approve` 显示成功，运行后又停在原处。
  - 改派没有传新模型的参数，只是让评审重新排队，选出来的还是原来那个。
- **改动**：
  - **退回蓝图**（`web_server.py`）：意见里带修订蓝图时，子运行只用这一份。只写意见的仍附在原规范后面。
  - **改派**（`db.py`、`review_separation.py`、`web_server.py`）：`POST /api/runs/<id>/resolve` 新增 `review_model`。没选、不能评审这段代码、本机用不了，或不符合「仅用已确认套餐」的，都拒绝并说明。通过后，新模型和决策结果在同一事务里写入。
  - **开工前就停下的情形**（`engine.py`）：只配一个评审模型时，计划检查会先停下。以前这条决策不写是哪个里程碑，改派和重做都会弹回来。现在写明节点；还没有代码可审，所以不提供单次豁免。自查清单没有列出这种情形。
  - **界面**（`GuidedDecisionModal.tsx`、`GuidedWorkbench.tsx`、`MobileWorkbench.tsx`）：桌面和手机用同一份表单，按接口返回的选项显示。选「改派」后先选模型，不能评审的停用并写明原因。
  - **命令行**（`cli.py`）：`baton status` 和前台 `baton run` 结束时写明为什么停下、怎么回复。`baton resolve` 支持这四个选项和 `--review-model`。
  - **单次豁免只认人**（`db.py`、`cli.py`）：调用方要写明是人作答。Studio 会写，命令行要有人在终端输入 yes，MCP 不写，所以不能豁免。以前 MCP 服务端不核对 `decision` 的取值，直接传 `waive_once` 也能通过。`mcp_server.py` 没有改。
- **决策原因**：
  - 新模型写进节点的评审模型，和在「节点模型」里手工改派一样，之后的评审继续用它，不另建机制。
  - 命令行不带编号的 `approve` 遇到这类决策直接拒绝，免得显示成功却没有解决。备用评审崩溃、登录过期或限流的，停下的原因不同，`approve` 照常可用，已实测崩溃这一种。
  - 「重做」保留：换过模型后有用。提示里写明评审模型没有变化时，通常会再次停在这里。
  - `strict` 档里，能写代码的模型都评审过时，换评审没有用，选项里不含改派。
- **验证**：
  - 已验证：新测试在旧代码上都失败。Python 独立全量 4,835 条，通过 4,828 条、跳过 7 条（报告 `d32dc95cfe70-c7602d3a12b2`，其后只改文档）。前端 3,959 条、类型检查和构建通过，首屏主包 gzip `509,397 B`（上限 510,000 B）。在真实服务端、引擎和 Git 上用替身模型，从浏览器走通：桌面改派、单次豁免和中止，开工前停下后重做再改派，手机宽度改派，以及从发车、退回蓝图、改写到子运行进入验收的全程。英文界面看过桌面的两种停下情形。与 `claude/serene-babbage-b114a2` 和正在修 A1–A5 的会话当时未提交的改动试合并，没有冲突，相关测试 219 条通过。
  - 未验证：真实模型、真实手机、macOS。
- **体量**：生产 `+236`、测试 `+263`、合计 `+499`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：
  - MCP 要不要加这四个选项另定。现在 MCP 不带编号的 `approve` 仍会显示成功，随后又停在原处。
  - 助手只会批准或驳回，遇到这类决策会被拒绝，并提示要由人选择。
  - 选「中止」后，页面仍提示「修复并继续」，里程碑显示运行中（自查 A18）。开工前停下时，底栏和通知仍是英文原文。
  - 几个里程碑都只有同一个评审模型时，会逐个里程碑各问一次。
  - 前端全量测试在机器忙时会以退出码 1 结束，用例全部通过。`main` 上同样能复现：设置页的搜索索引异步加载，测试环境先收掉了。
  - README 的命令行和接口说明待用户确认后补。合入后要更新 `.bootstrap-runner`，自举才会用上这次修复。

## 20261224-010630-replan-draft-and-review-list

- **日期**：2026-12-24
- **分支 / 基线**：`claude/unruffled-burnell-8880e4`（接在 `4c3044e7` 之后，提交 `0ecd3ed2`、`ff37aed5`），待用户确认后合入
- **目的**：合入前的独立审查在 `20261223-221250-blocked-review-and-replan` 上查出两条必须修的问题和三条小问题。前两条先复现、写出失败的测试，再修。
- **原因**：
  - 退回蓝图时，会话里只要有草稿就沿用。手机上的「要求修改」和验收页的逐行批注只写进说明，不经过草稿。上一次改成「有修订蓝图就只用它」之后，这些要求会从下一份规范里消失，也没有提示。v1.4.0 遇到这种情况是明确失败，所以这是上一次改动带来的退步。
  - 「改派」列出了所有就绪的模型。引擎评审前还要检查命令能不能以只读方式启动，OpenCode 这类渠道过不了，选了又会停下。
- **改动**：
  - **退回蓝图**（`web_server.py`）：草稿按真正跑过的规范重建。修订蓝图代表它之前的全部内容，之后只写在意见里的要求接在后面，逐行批注一并保留。直接改原方案的蓝图没有经过模型改写，随它提交的意见也留着。
  - 保留的意见放进 `text` 代码块，里面的标题、编号、命令不算规范自己的条件，和逐行批注的做法一致。
  - 只在运行第一次离开验收或施工、内容又确实不同时才换草稿。重复的请求不会盖掉用户刚写的新蓝图。
  - **可评审的模型**（`review_separation.py`、`web_server.py`、`cli.py`）：页面清单、命令行清单和提交时的校验用同一个判断，即引擎评审前的检查加上「仅用已确认套餐」。「节点模型」里的评审清单是同一份，也随之变短。
  - **说明**：选「中止」写明之后不能再继续。v1.4.0 在开工前停下的决策没有写节点，`baton status` 改为提示先选重做，之后才能改派。
- **决策原因**：
  - 哪段是附言，用父运行的规范原文分辨，不靠标记文字，因为意见里可以写出一样的标记。
  - 由模型改写的蓝图，不再附上当时的意见：模型已经写进去，用户也看过。再附一遍，换主意时新旧要求会互相矛盾。
- **验证**：
  - 已验证：新测试在旧代码上都失败。Python 独立全量 4,837 条，通过 4,830 条、跳过 7 条（报告 `ff37aed51444-787a4d505d13`，其后只改文档）。前端 3,959 条、类型检查和构建通过，首屏主包 gzip `509,409 B`（上限 510,000 B）。在真实服务端、引擎和 Git 上用替身模型，从浏览器走通：手机页面提修改，桌面退回蓝图，草稿末尾有这条要求；发送并启动后，子运行的规范里带着它，走到验收；直接改原方案再启动的，下一次退回时意见也还在。可评审清单由测试里的真实 HTTP 服务端和命令行验证。与 A1–A5、G1/C1/C2 两个分支的最终版本合在一起，15 个相关模块 316 条通过。示例配置里 30 个可选模型过滤后剩 27 个，开着「仅用已确认套餐」时剩 21 个。
  - 未验证：真实模型改写蓝图时会不会原样保留这些要求（它们会交给模型，用户启动前也看得到）；真实手机、macOS。
- **体量**：本次生产 `+71`、测试 `+69`、合计 `+140`。整个分支生产 `+307`、测试 `+332`、合计 `+639`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：
  - 意见里写「**Tests**」「## 验收」这类小标题再加编号，子运行仍会报编号重复而失败。放进代码块就能解决，但意见里的编号条件从此不算验收条件，要另行决定。
  - 选「中止」后，页面仍显示「修复并继续」，点了一定失败（自查 A18）。

## 20261224-004000-remote-launch-and-settings-roles

- **日期**：2026-12-24
- **分支 / 基线**：`feat/settings-roles-in-studio`（叠在 `claude/unruffled-burnell-8880e4` 上，提交 `dea32431` 至 `4cdafc79`，已并入它的 `3d562898`），待用户看过示例后合入
- **目的**：做两件用户已拍板的事。一是已配对的手机默认不能发起施工；二是设置里改过的角色，从 Studio 发车时真的用上。有界面改动，直接施工，没有用自举。
- **改动**：
  - **手机发车开关**（`web_auth.py`、`web_server.py`、`RemoteAccessSettings.tsx`）：设置 → 远程控制新增「允许手机发起施工」，默认关闭，做法与「允许手机端批准合并」相同。关闭时，已配对设备发起施工、带修订蓝图再启动都返回 403，弹窗写明去哪里打开。
  - **附言里的命令**（`engine.py`）：小项目的精简流程直接执行规范里的验收命令。子运行只认父运行的规范原文，或替换它的修订蓝图，「要求修改」的附言写什么都不带来命令。按原文比对，不找标记，因为附言可以仿造标记。
  - **设置里改过的角色**（`workflow_recommend.py`、`web_server.py`、`GuidedBrainstormStep.tsx`）：角色设置和模板历次出厂值都不同，就算用户改过。工具就绪时，每次推荐都把它盖在阵容上，各种规模都一样，也盖过上次发车留下的阵容。只有这次在发车页手动改过的阵容不受影响。没改过的角色照旧推荐。保存设置或重新打开页面后，发车页会重新核对。
  - **评审冲突提示**（`web_server.py`）：评审模型自己配的备用能接手时，发车页不再提示冲突。
  - **第二次退回蓝图**（`web_server.py`）：Windows 上草稿里会混进「Requested changes」等拼接用的文字，已修。
- **决策原因**：
  - 需求里的验收命令会在电脑上运行，能发起施工就等于能运行命令，所以单独设开关，不并进「开启远程访问认证」。
  - 判断「改没改过」沿用专家小组成员的做法：和出厂值比对，不另存标记，旧项目不用迁移。特意选成出厂值的，会当作没改过。
  - 第一版把设置里的型号写进第一步的阵容，审查发现它会跟着「上次的阵容」带到别的项目，改回默认也不恢复，所以改成只在推荐时盖上去，不存。
  - 自动阵容每次从第一步的阵容重算，不再沿用上次推荐的结果。在发车页升级型号会写回设置，不会因此丢失。
  - 写代码和评审选了同一个模型时尊重用户的选择，由备用评审接手，提示也跟着改准，否则每次发车都误报。
- **影响**：
  - 升级后，已配对的手机和平板不能再发起施工，要在电脑上打开开关。查看进度、处理待办、写修改意见不受影响。
  - 在设置里改过角色的项目，升级后第一次发车的阵容会和上次不同。这些角色上次在发车页临时换过的型号，不再带到下一次，要长期用就在设置里改。对话里自动选的架构模型也改用设置里的。
  - 手机仍可以用文字提修改意见，模型会照着改代码、跑测试；中型以上项目由规划模型决定检查命令，它也会读到附言。
- **验证**：
  - 已验证：新测试在旧代码上都失败。Python 独立全量 4,849 条，通过 4,842 条、跳过 7 条（报告 `f8d9f0cc18f0-7770aa482a07`，其后只改文档）。前端 3,962 条、类型检查和构建通过，首屏主包 gzip `509,879 B`（上限 510,000 B）。
  - 用真实服务端、引擎和 Git，模型用替身，从浏览器走通：设置里选了 Opus 5.6，v1.4.0 实际调用的是 GPT-6.2 Sol，现在规划和写代码都用 Opus 5.6，里程碑评审自动换成备用的 GPT-6.3 Astra；改回默认、只写型号不写思考强度、停在发车页打开设置改完再回来，都按新设置来；记住的阵容里没有设置里选的型号，切到另一个项目用的是那个项目自己的推荐（由独立审查者在真实页面里走过）。
  - 用真实进程重放手机附言带命令的几种写法，包括换行方式不同、分两次发，都没有执行；正常的退回蓝图照常可用。
  - 独立审查三个方向，每条发现另有一人反驳核实，属实的都已处理，在 `5d4f52de` 上复核通过。
  - 未验证：真实模型、真实手机、macOS。
- **体量**：生产 `+135`、测试 `+271`、合计 `+406`（不含所叠的分支），超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：
  - 自己加进 `baton.toml` 的角色（不是内置的六个）发车时仍按推荐，设置里改了也不用。
  - 小项目的说明「编码执行使用更快速、经济的模型」在设置里选了更强的型号时不完全准确，紧跟着的一句会说明例外。
  - 升级前就停在蓝图页、而且阵容来自「上次发车」的，这一次仍用原来的阵容，开始新会话后才按设置来。
  - README 的手机发车开关和设置说明待用户确认后补。合入后要重新构建网页、重启 Studio，并更新 `.bootstrap-runner`。

## 20261224-061500-remote-launch-and-settings-roles-recheck

- **日期**：2026-12-24
- **分支 / 基线**：`feat/settings-roles-in-studio`（接在 `5561879d` 之后，提交 `15416bae`、`15f89a5a`、`7ab57403`），待用户看过示例后合入
- **目的**：合入前请独立审查者复查上一条的代码，修掉查出的问题。
- **改动**：
  - **附言**（`rfc_checker.py`、`web_server.py`、`GuidedWorkbench.tsx`）：附言逐行写成引用，放在规范末尾单独一节，读规范的地方都不会把它当成命令、验收条件或限制。引擎里按父运行原文比对的做法已删掉。会话里存着的修改要求和逐行批注，启动时同样按附言处理，带不进另一份蓝图。不能发起施工的设备，也不能替电脑备好一次启动。
  - **退回蓝图**（`web_server.py`）：附言改从父运行的事件里读，不再从规范文字里拆。逐行批注保留；「直接修改原方案」不再显示更早粘贴的内容；上一次运行的规范已被清理时，用本次运行自己的。
  - **设置里的型号不外传**（`web_server.py`、`GuidedBrainstormStep.tsx`）：推荐时记下设置换掉了哪些角色，存「上次的阵容」时还原，因此让位的评审也一起还原。返修不再改写「上次的阵容」。
  - **这一次选定的阵容**（`GuidedBrainstormStep.tsx`、`labLineupBridge.ts`）：从实验室带来的阵容、一键调整的评审、接受的型号升级，刷新页面或看过设置后都保留。
  - **恢复默认**（`ProjectDefaults.tsx`、`web_server.py`）：设置里改过的角色展开后有「恢复默认」，按模板原文写回，重新跟着推荐走。
  - **登录工具后**（`GuidedWorkbench.tsx`）：在发车页登录工具并检查完，会重新推荐阵容。
  - **评审清单**（`review_separation.py`、`web_server.py`）：按配置里的工具名判断，链接指向别的文件名也认得。引擎会拒绝的备用评审，发车页不再算作能接手。
- **决策原因**：
  - 逐行引用最难仿造。先后试过比对父运行原文、放进代码块，都被找到例外；引用之后，附言里写什么标题、编号、代码块，读出来都只是引用。
  - 改过又选回同样的型号，仍算改过。模板里的 `opus` 会随目录指向更新的型号，按含义比较会把用户特意选的新型号当成默认，所以另给「恢复默认」。
- **更正上一条**：「附言写什么都不带来命令」「在发车页升级型号会写回设置，不会丢失」「按原文比对」当时都有例外或已改，以本条为准。
- **影响**：已配对的设备仍能改蓝图草稿，启动以电脑上的确认为准。在发车页接受的型号升级，和手动改的角色一样会记进「上次的阵容」。
- **验证**：
  - 已验证：新测试在旧代码上都失败。前端 3,972 条、类型检查和构建通过，首屏主包 gzip `509,910 B`（上限 510,000 B）。和其余待合入分支合在一起跑的 Python 独立全量 4,879 条，通过 4,872 条、跳过 7 条（提交 `0f7da154`，报告 `0f7da154e59c-63ff1ef56b8f`）。
  - 真实服务端、引擎和 Git，模型用替身：重放手机附言带命令的多种写法，命令都没有执行，正常退回蓝图照常走到验收。随机生成 19 万组规范和附言，命令、验收条件、限制和流程都与没有附言时相同。
  - 真实浏览器：上一轮查出的「型号带到别的项目」「实验室阵容丢失」等情形逐个重放，结果符合预期；点「恢复默认」并保存后，发车页回到推荐的型号。没改过设置的项目，同样的点击和 v1.4.0 对照 39 次，阵容、说明和启动结果都一致；改过设置的项目随机走 6 轮，卡片上显示的就是启动的。
  - 未完成：合入前最后一轮独立复查因用量到上限中途停止，审查者没有交回结论。他们留下的实验由宿主逐个核实，据此改出 `7ab57403`，这个提交没有再请别人复核。
  - 未验证：真实模型、真实手机、macOS。
- **体量**：生产 `+146`、测试 `+417`、合计 `+563`（含上一条的 `+406`，不含所叠的分支），超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：
  - 发车页那句「设置中改过的角色，工具可用时用设置里的模型」不逐个核对。在发车页又改过同一个角色时，这句话仍在。
  - 特意选成模板出厂值的角色仍按推荐，旧模板的出厂值也算在内。
## 20261224-053000-dsh-local-channels

- **日期**：2026-12-24
- **分支 / 基线**：`fix/dsh-local-channels`（基线 `main@5d6d39fd`，提交 `553a6c7a`）
- **目的**：在 DeepSeek Harness 里用 DeepSeek 账号登录，或者本机有 `~/.dsh/profiles` 时，用它写代码的运行一开工就失败，报 `Worker outside current execution authority`；让它评审则一律跳过，运行停下等人。只装了 DeepSeek Harness 的新用户按推荐阵容发车就会碰到。v1.4.0 已有这个问题，合入前复查时发现。
- **原因**：读取配置时，会把命令里自带的配置文件换成按本机渠道生成的一份。引擎检查命令时只认自带的两份，把生成的当成不能指定模型的命令。
- **改动**（`dsh_profiles.py`、`allocation.py`、`cli_runner.py`）：生成的配置文件和自带的一样，从 `VIBEBATON_MODEL` 读取型号和思考强度，写代码和评审的两处检查都认它。DeepSeek 官方渠道不支持的强度照旧拒绝。
- **决策原因**：按所在目录辨认，只信 VibeBaton 自己生成的文件。用户手写的配置文件不一定读这个变量，仍按原规则处理。
- **验证**：
  - 已验证：新测试在旧代码上失败。用真实服务端、引擎和 Git，模型程序用替身，DeepSeek 账号、空的本机配置加密钥、OpenCode Go 三种渠道各跑一次写代码和一次评审：v1.4.0 六次都没有调用到 DeepSeek Harness，现在六次都走到等待验收。Python 独立全量 4,829 条，通过 4,822 条、跳过 7 条（报告 `553a6c7a5524-e7f3010128a0`，其后只改日志）。
  - 未验证：真实的 DeepSeek Harness 和模型调用、macOS。
- **体量**：生产 `+11`、测试 `+15`、合计 `+26`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：本机的 OpenCode Go 配置里没有列出推荐的型号时，运行仍会失败。OpenCode 目前不能评审，推荐阵容却会把它放进评审席，只装了 OpenCode 的用户停在评审，待排期。

## 20261224-072500-five-branches-merged

- **日期**：2026-12-24
- **分支 / 基线**：`main`（基线 `5d6d39fd`，合并后 `6543c508`，没有推送）
- **目的**：用户决定合入，把自查后修好的五个分支依次合到本地 `main`。
- **合入内容**（各一个合并提交，细节见各自的记录）：
  - `af4dcd33` `fix/quota-wait-recovery`，含 `claude/brave-tereshkova-728a47`：出一次小状况后运行推不动的五种情形；返修时能修的模型都没有额度，改成停下等人。净增 `+726`。
  - `ac2c5890` `claude/serene-babbage-b114a2`：`baton mcp` 收发中文；漏记和估错的调用费用。净增 `+102`。
  - `03720f79` `fix/rework-rules`：写进配置的新型号返修时可以提高思考强度；里程碑第一次返修计入返工。净增 `+52`。
  - `365b3476` `feat/settings-roles-in-studio`，含 `claude/unruffled-burnell-8880e4`：手机发车开关；设置里改过的角色发车时真正用上；退回蓝图；没有合规评审时可以改派。净增 `+1,202`。
  - `6543c508` `fix/dsh-local-channels`：DeepSeek Harness 用账号登录或本机有配置时，写代码和评审不再被拒绝。净增 `+26`。
- **决策原因**：
  - 只合到本地。最后一轮独立复查因用量到上限没有做完，推送和发布 v1.4.1 之前补上，重点看 `7ab57403` 和 `9e952567`。
  - 净增合计 `+2,108` 行（生产 `+666`、测试 `+1,442`），超出净增 0 的预算，用户已放行。
- **升级后的变化**（写发布说明时要用）：
  - Studio 和接入 MCP 的工具都要重启，旧进程仍按旧代码运行。
  - 手机和平板默认不能发起施工，要在「设置 → 远程控制」里打开。
  - 设置里改过的角色，从 Studio 发车时直接用，第一次发车的阵容可能和上次不同。
  - 费用记得比以前全，显示的金额会变大，费用上限和无人值守的费用线会更早碰到。升级前暂停的无人值守运行，继续后的调用也按新口径计。推荐的费用线按旧记录算，头几次运行会偏低。
  - 新发车的无人值守运行会更早碰到返工线，费用线和返工线可能先后各停一次，在 Studio 调高上限就能继续。
- **验证**：
  - 已验证：合并没有冲突，结果和合入前试合并、测过的内容一致。在 `6543c508` 上重跑 Python 独立全量 4,879 条，通过 4,872 条、跳过 7 条（报告 `6543c508e99e-8b48866af08e`）。其中「真实运行导出」一条因为隔离目录里没有数据而跳过，另用本机数据的快照单独跑过，通过。
  - 已验证：前端 3,972 条跑了四遍，条条通过。第一遍 vitest 另外报了一个未处理的错误，退出码为 1，后三遍没有出现。原因是设置页后台加载搜索索引，测试收尾后才返回；代码是 12 月 22 日加的，这次合入没有碰。
  - 已验证：把本机 15 个目录里的 52 次历史运行复制出来，用 v1.4.0 和合并后的代码各读一遍，状态、待办、用量和返工数一致，只有一次例外（见遗留第一条）。战报里另有两种预期中的变化：Gemini 能查到单价，写明评审职责分离没有执行。
  - 未验证：真实模型、真实手机、macOS。
- **遗留**：
  - 引擎中途退出的那次调用，现在会在下次打开时补记结束。战报和接力时间线把中间空等的时间也算成模型用时，本机一次停在 12 月 21 日的运行显示成 70 小时。只影响显示，费用和上限不受影响。v1.4.0 的无人值守运行就有，合入后有人值守的也会出现。和上面那个偶发的测试错误一起，另开分支修。
  - 被中途结束的 Claude 调用没有自报金额，单价表里又查不到型号的，费用仍是空的。旧战报里现在能查到单价的调用，补算的金额偏低，也不计入上限。
  - 评审职责分离选「严格」时，任务还没开工就因为没有合规评审而停下，选「重做」会多计 1 次返工。

## 20261224-073300-after-merge-checks

- **日期**：2026-12-24
- **分支 / 基线**：`fix/after-merge-checks`（基线 `main@ff611688`，提交 `fab01e08`、`4d2cfd1d`）
- **目的**：修五个分支合入后，验证时发现的两个小问题。
- **改动**：
  - **中断调用的用时**（`report.py`、`evidence.py`）：引擎中途退出的调用，要等下次有人打开运行才补记结束。战报和任务用时不再把中间空等的时间算进去；接力时间线标成「未记录结束时间」，别的调用不再被挤成一条细线。
  - **设置页的搜索索引**（`SettingsCentre.overlay.tsx`）：索引加载完之前设置已经关掉的，不再更新页面。用户看不出变化，只是前端测试不会再偶尔以未处理的错误结束。自举的门禁会跑前端测试，碰上就会误判失败。
- **决策原因**：中断调用的用时记作 0，没有估一个数。引擎什么时候退出没有记录，估出来的数字会被当成实测。
- **验证**：
  - 已验证：新测试在旧代码上失败。本机那次停在 12 月 21 日的运行，模型用时从 253,199 秒回到 858.9 秒，和 v1.4.0 一致。用真实服务端和浏览器看过接力时间线，改动前后各一次。
  - 已验证：用临时测试让索引晚到 0.4 秒，旧代码报 `window is not defined`，新代码不报。前端 3,972 条、类型检查和构建通过，首屏主包 gzip `509,925 B`（上限 510,000 B）。
  - 已验证：Python 独立全量 4,880 条，通过 4,873 条、跳过 7 条（报告 `4d2cfd1d59db-f942bc8a0a60`，其后只改日志）。
  - 已验证：真实 `baton` 进程加替身模型，在合并后的代码上重跑恢复演练。先用 v1.4.0 卡住、再换新代码的 27 个场景，全部走到等待验收。无人值守加评审职责分离的 45 个中断和限流场景，44 个走到等待验收，剩下 1 个停在「自动返工最多两次」的旧规则上，合并前的分支结果相同。
  - 未验证：macOS。
- **体量**：生产 `+7`、测试 `+15`、合计 `+22`，超出净增 0 的预算，合入前由用户决定是否放行。
- **遗留**：命令面板用同样的写法加载索引（`App.tsx`），没有改。首屏体积只剩 75 B，也还没见过它出错。

## 20261225-065500-last-review-before-v141

- **日期**：2026-12-25
- **分支 / 基线**：`fix/lr-final`（基线 `main@03004a50`，代码提交至 `865a3dc4`，共 53 个代码提交，尚未合入 `main`）
- **目的**：v1.4.1 发版前两轮独立复查的修复汇总与最后 3 项必修收口。
- **改动**：
  - **构建与检查产物的忽略文件不再让任务失败**（`9d7b6e14`，`git_ops.py` 等）：v1.4.0 起，模型或检查命令留下被 `.gitignore` 忽略的文件（如 `dist/`、`coverage/`）或未忽略的运行缓存，任务和里程碑就以 `Candidate changed in HEAD, index or worktree` 失败；现已放行被忽略产物，改写已跟踪文件或新建未忽略普通文件仍按 RFC P32 判失败并列出文件名。
  - **决策、中断恢复与人工接管**（`fix/lr-decide` 及 `8169bee6`、`cd6e479f`、`d4092eeb`、`645d08f4`、`80a5ea75`、`59c44a90`）：评审重新登录后的二次异常不再终止运行；被人工驳回的计划变更不会被策略或旧批准越过，获批的计划变更遇到限流或崩溃也不丢失；运行失败时一并置失败在跑的里程碑；引擎退出前最后一刻收到答复的运行转为已暂停可继续；暂停运行还有未答复待办时桌面页直接显示问题且横幅写明先处理待办（`61318f01`）；接管目录里有用户文件时予以保留，引擎自身失败准备不动该目录，人工再接管才切回；升级前或重试前已在接管目录提交但未交还（或误点重试失败）的改动，基准取台账候选提交，之后点「交还并继续」仍能认出并收进。
  - **评审职责分离与合并恢复**（`fix/lr-review` 及 `8b7d6222`、`59c44a90`）：返修过且与并行任务共改同一文件的任务可合并复审；「修复并继续」背后的模型计入作者、不再自审，无改动的调用不计作者，Claude 短名（如 `opus`）不评审同系列代码；无合规修复模型时写明先换修复模型再重做；暂停、重试或进程被杀后补记或补做已登记合并，里程碑最终合并或返修合并的残留目录被手工删掉后会自动清理或恢复目录，不再报 `WinError 267`。
  - **发车阵容、修改要求与远程设备**（`fix/lr-teams`、`fix/lr-words` 及 `ecb44c5c`、`be421c90`、`5053b0b1`、`865a3dc4`）：写代码角色排除纯 HTTP 渠道，旧模板项目支持恢复默认，DeepSeek Harness 自带凭据渠道可正常写入；对话中项目变大后刷新、工具掉线重扫再登录、设置里改过单个角色时都能正确保持或更新阵容；修订采用实验室阵容时保留父运行的规模与流程；旧运行退回时不覆盖正在写的下一份计划（`kept_draft`）；无发车权限的平板可直接提文字修改意见（无人值守需先确认上限时给出中文说明），旧版页面被拒退回不再锁死运行；v1.4.0 退回编辑器漏写进草稿的意见升级后启动仍带上，而在对话框里被用户改掉或删掉的单行代码批注不再以原话拼回子运行规范末尾；角色设置说明拆出首屏以守住主包体积上限。
- **验证**：
  - 已验证：最后 3 条修复均先编写失败测试复现，修复后通过；3 条原始复现场景（接管目录提交后误点重试再交还、合并中断删残留目录的 `gone` 全部 5 个场景、无头浏览器真实页面 `notes2.mjs` 对话改掉行批注与保留行批注正反两路）全部走到 `READY_FOR_FINAL_GATE`。
  - 已验证：在 `865a3dc4` 上执行 Python 独立全量回归 `4,906` 条，通过 `4,899` 条、按惯例跳过 `7` 条（报告 `.git/vibebaton-regression/wsl-runs/865a3dc41734-29ac40557451/report.json`，其后只改日志）。
  - 已验证：前端全量 Vitest `244` 个文件 `3,985` 条全部通过，`tsc --noEmit` 通过，生产构建通过，首屏主包 gzip `509,980 B`（上限 `510,000 B`）。
  - 已验证：本轮改动相关的模拟场景组 `gone`（5/5）、`e4`（3/3）、`r5`（44/44，含 v1.4.0 跨版本恢复）、`e7` 与 `sl`（12 个接管保留场景全部符合预期）；此前在 `6fe7d6de` 上已重放约 180 个模拟场景、24 个跨分支场景及 52 次历史运行读取对比。
  - 未验证：真实模型程序、真实手机、macOS；最终提交上未把全部 180 个模拟场景重新跑满一轮（只跑了与最后改动相关的组）；平板提修改意见在真实浏览器里只测了示例页与单元测试，未连接真平板实点；实验室阵容用于修订时保持原规模未单独补单元测试。
- **体量**：与 `main@03004a50` 相比，生产代码 `+387` 行、测试代码 `+893` 行（不含日志），合计 `+1,280` 行，无单文件超 1,500 行或大文件净增超 200 行；超出净增 0 行的默认预算，停下请用户看示例并决定是否放行合入。
- **遗留**：本轮终审确认暂不阻断发版的轻微/边角项（如工具未登录打开 Studio 后只点顶部小刷新按钮不重编阵容、保留计划弹窗文案对比、里程碑返修合并后落盘前报错的 `wrong_internal_merge` 等）已登记到本机自查清单，待 v1.4.1 发版后与 B1（Gemini 大材料分片评审）一起排期。

## 20261225-075800-v141-release

- **日期**：2026-12-25
- **分支 / 基线**：`release/v1.4.1`（基线 `main@cb4f9b74`，提交 `834c723e`）
- **目的**：用户放行代码净增并确认合入 `fix/lr-final`、修改中英文 README 及推送后，准备 v1.4.1 版本与发布文档并合入 `main` 推送。
- **改动**：
  - 版本号 `1.4.0` → `1.4.1`：`pyproject.toml`、`src/vibebaton/__init__.py`、`web/package.json`、`web/package-lock.json` 以及 `test_release_collateral.py`、`test_version_consistency.py`。
  - `CHANGELOG.md` 新增 `[v1.4.1] - 2026-12-25`（置顶说明 `v1.4.0` 构建忽略产物必败的修复与升级注意事项）；`docs/ROADMAP.md` 标明 `v1.4.1` 发布。
  - 中英文 README 按用户确认的 6 处更新（测试徽章 `8,891` 项：前端 `3,985` + Python `4,906`、设置角色与恢复默认、评审职责分离与改派、长限流等待、手机发车独立开关、版本演进与版本表）；`docs/assets/timeline-*.svg` 更新至 14 个版本标签。
- **验证**：
  - 已验证：`test_release_collateral`、`test_version_consistency`、`test_desktop_app` 共 31 条通过；代码基线已在 `865a3dc4` 通过 Python 独立全量 `4,906` 条（`4,899` 通过、`7` 跳过）与前端全量 `3,985` 条。
  - 未验证：GitHub 页面上的最终渲染效果、macOS。

## 20261226-051228-audit-limits

- 2026-12-26 05:12 UTC，在独立工作树 `VibeBaton-wt-audit-1226`、分支 `codex/audit-1226` 对 `main@1464fe07` 做持续缺陷审查。宿主修复已复现的运行异常，保留主工作区与其他 Studio 实例。各批次使用本地提交作回退点，不合入、不推送、不发版。
- `68c6f897` 修复 `report.py` 普通运行的分钟上限比较。三次用时 13.008、20.08 和 26.912 秒，旧版显示满 1 分钟却不停车。按回执十进制秒相加，显示时才舍入。同测 0.13 分钟与 7.8 秒相等、7.7999 秒不提前停车。
- Windows 单例先失败。修后 WSL2 定向 5 模块 104 项通过，回执 `b5a4ef5bff9d-8646b62572bf`。证据目录为工作树同级的 `VibeBaton-audit-evidence-1226`。状态为已自测，待用户验收。后续交叉复查待办、草稿、接管与合并恢复。

## 20261226-051407-audit-decisions-drafts

- 2026-12-26 05:14–05:24 UTC，继续在 `codex/audit-1226` 修复已复现的日常运行异常。
- `09c9a20d` 在还有其他待办时保留所有问题，提示用户先处理其他待办。中止时记录完成时间、结清正在运行的里程碑。Windows 替身模型运行中，旧版两条待办有一条永远无法处理，修后能逐项处理、中止、幂等重放并显式重试。脚本见证据目录的 `02-abort-engine.py`。
- `354652bb` 让 V1 接管预览与交还一致。改写基线提交后不再显示可交还，旧协议的 amend 规则保留。两条 WSL2 用例先失败（`dbbaf6d231c2-8c77a31f7ec5`）。首次成组运行时另一个测试文件有改动，工具拒绝签收。另建固定提交工作树重跑，4 模块 118 项通过（`354652bb0a34-38e59f6f1bf7`）。
- `98479c96` 在跨会话返修时标记被占用的蓝图草稿，原始输入与旧标题或整份规范相同也能恢复。重放老发车请求时，已有不同请求键的会话保持不动。回环 HTTP 测试见 `03-hidden.log`、`03-same.log`、`03-replay.log`。早期 WSL2 复现期间工作树变化，再次独立复测及成组测试通过。
- `522beb74` 仅在真正的蓝图分隔符处转义，逐条核对用户在对话里保留的批注，模型复述不能把用户删改的原话放回子运行。原版改一条会丢掉其余四条，句内标记会被多加空格。WSL2 3 模块 89 项（`6700af9a5a8d-81d952db8ad8`）、前端 3 文件 362 项、额外 243 组保留/删除/修改组合（`04-subsets.py`）通过。
- 已自测，待用户验收。待完成本轮交叉复核、界面实测和集成验证。以上提交仅在本地独立分支。

## 20261226-052547-audit-integration

- 2026-12-26 05:25–05:30 UTC，在独立分支 `codex/audit-1226` 逐项复核子工作树提交，再在固定提交上组合验证。各提交是本地回退参考。
- `02e19bc8` 修复 Git 合并成功、数据库尚未写入时的恢复。先从原周期的已登记合并和工作树核实，再重开重试周期。Windows 临时 Git 仓库复现与反例见证据目录 `recovery/`。旧提交改写、无关后继提交仍不可交付。
- `6bd29b88` 让并行冷却任务在同级待办出现时让出运行锁。替身执行原来等满 10 秒仍超时，修后约半秒返回待办，处理后可进最终验收。旧协议对照与恢复见 `scheduler/parallel_cooldown_resume.log`。`9c2b0bdc` 恢复被拒的登录请求，继续核实预算与未完成写入的同类情况。
- `42b665ff` 把蓝图推荐、上次阵容、绑定建议和整理需求请求绑定加载时的工作区，切换后旧请求返回 409。临时双工作区验证见 `drafts/workspace.py`。WSL2 在冻结工作树 `42b665ff` 上跑 9 模块 264 项通过（`42b665ff14bd-d77cf759f108`）。前端成组发现 1 个旧替身没有 withRunWorkspace，`f5fe0061` 补齐并验证恢复的服务绑定当前工作区，3 文件 326 项全过。
- `3fe2c886` 按节点类型和编号记录合入前清单。PlanDAG 接受同名任务和里程碑，原清单把 0.75 美元和 1.25 美元算在同一条重试上，还会漏掉后面的审计。失败单例 `d76789a43a06-560a6dc259e5`，修后 WSL2 定向 3 模块 47 项通过（`7d5fe0276dd6-275a0789c9e3`）。
- 以上已自测，待用户验收。整批仍在审查，待处理体量预算、界面操作验收与独立全量。未启动真实模型或更动已加载的 Studio。

## 20261226-053447-audit-handoff-session

- 2026-12-26 05:34–05:42 UTC，持续对抗审查，独立分支 `codex/audit-1226`，各项均保留本地提交，未推送。证据目录为同级 `VibeBaton-audit-evidence-1226`。
- `0fcff1d2` 根据同一轮自动合并回执识别接管起点，人工后继提交仍归接管人。`0e6a5899` 在 V1 调度前恢复被拒绝的登录、未完成写入或无人值守返工预算待办，避免新一轮门禁变绿就跳过确认。旧周期和已处理的问题不会被复活。10 模块 242 项通过（WSL2 `0e6a5899f6c0-c74053b09dda`）。`069d1530` 避免停止后按旧路径清掉身份已换、已切分支或 detached 的工作树。5 模块 130 项通过（WSL2 `069d15303106-24a5fcd22b31`），Windows 临时 Git 5 组实测见 `10-stop-integrated.log`。按 P23 仍清理所属运行确认放弃的接管目录，含未提交修改。待核对界面有无充分提示。
- `13ad7bea` 旧发车重放不得改动未取得请求键的新草稿，空白会话和同键仍可恢复。Windows 前后对照 `09-key-red.log`、`09-key-green.log`，WSL2 单例 2 项通过（`1493ca32b005-81b261d8e365`）。`d8e5d9f7` 的“重新开始”仅清空确认的当前蓝图，保留阵容、待恢复草稿和重写关系。修前普通 PUT 被拒，页面已清空却反复提示保存，见 `browser/red-03`。
- `a7e4a576` 重置时比较页面所见草稿与服务端当前内容，确保同一工作区内旧页不能删除新输入。4 种并发内容变化修前返回 200 丢失、修后 409 且新稿完整（`10-stale-red.log`、`10-stale-green.log`）。WSL2 3 模块 167 项通过（`2703c1656271-63b8cfd36122`），前端 5 文件 407 项及类型检查通过，错误文案随后改用现有中英文提示，该组件 68 项再过。临时回环服务、独立 Chrome 配置和模型替身实测取消、重置、刷新、再次输入发送及旧页面冲突，见 `browser/fresh-01`、`browser/fixed-pipe` 和 `browser/fixed-stale`。375 像素宽打开的是移动运行监控页，没有蓝图重启入口，改在 640 像素触屏和 1280 像素桌面验证。
- `a11d5fdf` 修正 Windows 非交互 Git 继承宿主输入管道造成的阻塞。Node 启动 Python 并持续读 stdin 时，普通与字节查询修前均等到主动关闭管道才返回，修后 0.05 秒内返回，显式传入路径的 git add 保留。证据 `git-stdio.mjs`、`11-git-*.log`。原管道方式的两次 Chrome 流程通过，WSL2 7 模块和 Windows 1 模块合计 108 项通过（`da569199174b-bcea4d4b562b`）。
- 以上已自测，待用户验收。未启动真实模型、未重启在用服务，整批体量与全量测试留待后续核对。

## 20261226-054247-audit-lessons

- 2026-12-26 05:42 UTC，在 `codex/audit-1226` 对经验库查重后增加 GIT-005、WIN-016、DATA-005，出处和复现记录见 `20261226-053447-audit-handoff-session`。
- `python scripts/search_lessons.py --build`、`--check` 均为 90 条，按编号读回 3 条，Git 标准输入和继承管道检索首条命中 WIN-016。经验正文与生成的索引一同维护，上一提交 `a11d5fdf` 未包含这批文档。
- 已自测，待用户验收。阶段性体量净增 466 行，主包 gzip 510111 字节，两个预算尚未通过，单文件上限已恢复。

## 20261226-055446-audit-reviews-billing

- 2026-12-26 05:43–05:54 UTC，在隔离分支 codex/audit-1226 继续授权内的缺陷修复，所有证据相对 D:\Projects\VibeBaton-audit-evidence-1226。以下提交可按后进先出单独回退，未合并、发布或启动真实模型。
- 3d51ea2d 保留 09c9a20d 对不相干待办的保护。严格审查选择终止时，核实同里程碑同任务等待状态后暂存其他审查卡的 ID，不代替用户作决定。重试时重新核对原候选提交。临时 Git 见 recovery/mixed.log、dual2.log、strictactual-final.log 的 5 种组合与 strictnegative.log 的 9 种反例。单独里程碑审查的重试另有卡住问题，后续单列修复。
- 1d392326 面板按实际付费受限或限流原因选择候补，优先用可用模型，保留冷却时长。12 个定向用例和 scheduler/panel_combined.log 的缓存复读核对通过，4 次、91 秒、2.50 美元。0db349d6 按发送文本与重复次数匹配蓝图批注，排除代码块和行内标题，回读转义文本不改重试原文。临时 HTTP 8 轮和 384 种组合见 drafts/notes8d.py、notes_matrix.py。
- 6319af09 按原调用 ID 排除已作废的里程碑写入。返修上限为 2 时误停，修复后 1 次返修、5 次调用、121 秒、3.10 美元，正常进入最终门禁。见 scheduler/phase_void_wrong_stop.log、phase_void_fixed.log 和 phase_void_chain.log。合并后 15 模块 342 项通过，WSL2 回执 6319af095887-5c8ccdcc730f，12-panel-reviews-6319af09.txt。
- 2eab2eab 在停止并重写前中英文明确提醒将丢失接管目录中未提交的编辑。保留 P23 已确认放弃时清理自有目录的规则以及 069d1530 的归属保护。修前 2 个界面测试失败，浏览器见 browser/stop-red2。修后 197 项通过，Chrome 临时服务中文桌面及英文 640 像素触屏点开并取消，见 browser/stop-zh、browser/stop-en。
- 以上已自测，待用户验收。全量检查只覆盖下条所列固定版本。

## 20261226-055458-audit-first-full

- 2026-12-26 05:46–05:54 UTC。核查回执与在跑进程后在干净的 2eab2eab364febb70199e7c3a16717d364725388 先用 python -I -B -X utf8 scripts/run_wsl_regression.py --standalone --check 预检，再按同一命令去掉 --check 运行。独立验收不替代里程碑签收。
- Python 341 模块，WSL2 337 模块、Windows 16 模块含补验，共 4925 项，4918 通过，7 跳过（真实运行导出 1 项、模型档位资料 4 项、Docker 2 项），333.577 秒。公共 Git 目录 vibebaton-regression/wsl-runs/2eab2eab364f-2ec44e09d6f1/report.json，SHA256 78dc4911c67d452a24c790613e19924ab595910b19bd0111f09ae71253b64ab8。前端 244 文件 3986 项全部通过。输出在 D:\Projects\VibeBaton-audit-evidence-1226\14-standalone-2eab2eab.txt 和 14-frontend-2eab2eab.txt。
- 后续增量 adcbd40e 复用会话并发测试准备，补充重置期间的迟到回应，WSL2 52 项通过（77c465fd2238-144c41790b69）。8f009fd8 复用蓝图返修摘要、数据读取和动效设置，外部 drafts/guided-diff.cjs 对照 6720 种草稿、336 种工作台、100 种动效、12 种 JSON 输入。0a2de8af 复用额度判断与离线数据准备，保留 137 个测试名，WSL2 8 模块 188 项通过（0a2de8af9fa9-9fd7e5c01537）。前端 5 文件 378 项、类型检查和构建通过，见 15-guided-integrated.txt 等。
- 已自测，待用户验收。增量未包含在上述全量。0a2de8af 的单文件上限及主包 gzip 509930 字节通过，生产 +188、测试 +332，合计 +520 超出零净增预算。继续查找改动范围内可以共享的重复实现。

## 20261226-060111-audit-retry-usage

- 2026-12-26 05:55–06:01 UTC，隔离分支 codex/audit-1226 延续授权内的并行排错。此条及下一条证据相对 D:\Projects\VibeBaton-audit-evidence-1226，按下列提交可逐项回退。
- 068918c0 严格审查因无法分离角色而中止后，首次重试曾报 pending_milestone_review，后续可能另起一轮。现在核验原提交、请求与原绑定，重新打开关联旧决定的卡片，不代替人工批准，不重置次数。见 recovery/strictms-6319-red.log、ms-red.log、ms-final.log、msmatrix-final.log 的 6 种组合，含工作区脏、分支变化、预算和再次中止。a78ae91e 共享接管检查和夹具，12 项通过，recovery/dedupCompare.log 核对 118 个测试名、667 处检查及 41 处 patch。
- eac1794b 原始回执证明根本未启动时，报表剔除已退回的调用。真实收费、零费用、不明费用、身份不匹配或缺少确证的回执仍计入。修前 WSL2 090b9a648b4c-bd5f9c3eb2d5 两项失败，修后 19 项通过，scheduler/startup_telemetry_fixed.log、telemetry_proof.log、diagnosis_telemetry_precision.log 核对新旧格式、总耗时和费用。外部探针起初混用精度，已分开核对。首次集成定向命令含两个不存在的模块，入口拒绝，改为核对过的模块名。b647b3ce 上 10 模块 257 项通过（b647b3ce7765-eeb30b2dda3e，16-milestone-billing-checked.txt）。
- e4613d14 等槽期间遇到其他请求已登记的欠费，未实际派发的返修请求曾报 Stale repair dispatch 并重复记账。现在重新选候补且保留首次尝试。WSL2 78f48561acca-8322f08595cd 修前失败，修后 13 项通过。scheduler/queued_repair_control.log 和 queued_scene_fixed.log 核对有无候补、旧版及 V1，未派发不重复计数。已自测，待用户验收。

## 20261226-060149-audit-resume-dialog

- 2026-12-26 05:55–06:01 UTC，codex/audit-1226 隔离分支，外部证据位置同上条。b647b3ce 互锁工作台暂停横幅、底栏和总览。原来同时点两个入口会发两次。前端 167 项通过（16-guided-lock.txt），构建通过（17-lock-build.txt）。真实 Chrome 在临时仓库和替身进程下，中文浅色点横幅、英文深色点总览，核对两个按钮等待中都禁用、完成后只记录一次恢复。截图和状态见 browser/resume-01、resume-02。此版本收到的请求尚未带工作区身份，另行修复。
- 688f3239 Web、助手和 MCP 手动继续仅消费 PAUSED，控制事件和状态同一事务写入。引擎和统一恢复仍可接续中断运行。修前双请求可触发两次拉起，第二次若失败会把第一条运行改回暂停。临时 HTTP 单服务、双服务各两种结果，见 17-resume-red.log 和 17-resume-green.log，修后均为一次拉起、200 与 409 RUN_BUSY、状态 RUNNING。替身仅证明启动请求次数。WSL2 两项失败（33464b01413c-e51b9efc38d3）后 4 项通过（636f974ad090-1daa3d170c91），含真实启动失败分支的模拟和立即重试。e4613d14 定向 12 模块 259 项通过（e4613d14514b-805bc78da3a1，17-control-repair-e4613d14.txt）。
- 4a1d6a47 重试事务提交后、发车前退出，恢复窗口即使过了原有 30 秒等待期仍永久等待。将 run_resumed 纳入现有接续判断，修前失败 375b6144b907-8584bc9db0f5，修后 3 项通过 e75f962317e8-8f0aa39823c8。17-gap-check.log 验证写暂停和继续事件失败时事务回滚、进程或锁存活、已有进展、新的暂停、过期方案、不重复重置任务等 8 组。已自测，待用户验收，未在用户运行中操作。

## 20261226-061145-audit-quota-handoff

- 2026-12-26 06:01–06:11 UTC，codex/audit-1226 独立工作树。本批证据相对 D:\Projects\VibeBaton-audit-evidence-1226。按所列本地提交可逐项逆序回退。
- b1956ca1 修复同渠道旧成功或限流回执冲掉新欠费限制。保留启动与人工解除、顺序重试，按请求看见的欠费次数判断是否还是同一次。WSL2 先失败 51335cbf82b7-f317d2213d52，修后 b3ed00f6b79f-a39abaa683a1 的 14 项及补验 3 项通过。scheduler/concurrent_quota_fixed.log、legacy_quota_race_control.log 包含并发、跨型号、显式放行后再次耗尽。包含恢复窗口的 10 模块 257 项通过（18-quota-recovery-b1956ca1.txt，b1956ca1f3e0-3f9f15b92093）。
- eda46f41 结算等待释放名额后复查暂停、欠费及冷却，防止用最后一个名额误派已不可用的渠道。WSL2 a7ae64971bab-ee66e5a05c8a 失败，417e999a7c2a-1beb454b5e6e 的 14 项通过，scheduler/settle_quota_matrix.log 8 种有无候补、初始状态和等待期间信号的组合通过。
- ae23365a 旧阵容请求可用过期或类型错误的编号覆盖已有选择。创建专用请求拒绝同时指定旧编号，已删编号拒绝写入，改名按当前名称显示，超过存量上限移出时只断开失效链接。19-lineup-red.log、19-malformed-red.log、19-lineup-final.log，WSL2 两项失败 f0b2d967fe08-74585e9ef666 后 6 项通过 54237dc0ae75-8aeaa6a54cb1。19-read-compare.log 中 8640 组无失效引用的正常及异常数据与修改前一致。
- a9d77019 仅批准一次修改的返修文件，人工交还时误入普通交付范围，导致删除也被接受。按最新执行周期的首次交付核验授权，累计增量仍用于评审影响。仅取第一轮输入和笼统沿用历史交付均有反例，显式重新实现可产生新文件，仅复审不能扩大授权。见 recovery/r8-red.log、r8natural.log、r8-suite-final.log、r8natural_matrix-final.log、r8rerun-final.log、r8verify_unwritten-final.log、r8legacy-final.log 和 r8matrix_check.log，8 个 WSL2 单例和 36 项临时仓库检查。合并后 11 模块 416 项通过（a9d77019b401-da0a872da21b，19-lineup-handoff-a9d77019.txt）。
- 已自测，待用户验收。以上均为测试仓库与本地替身，不测真实扣费。

## 20261226-061238-audit-bound-control

- 2026-12-26 06:04–06:12 UTC，codex/audit-1226。临时证据相对 D:\Projects\VibeBaton-audit-evidence-1226。主工作区 HEAD 仍为 1464fe07，原有本机配置与未跟踪文档保留。
- cb94d4f8 统一按已核实的工作区读取和控制桌面、移动端历史运行及待办，收件箱归档也使用其来源。同一运行编号的 A、B 两个临时项目，在 A 页面点击继续、请求处理前切到 B。修前未带来源，B 被恢复（browser/rotate-red、rotate-over-red）。修后 409，两边均 PAUSED、无额外拉起（rotate-01、rotate-02）。251145a9 共享历史事件读取和归档流程，13 个前端文件 660 项通过，见 19-app-integration.txt。
- 3659f773 弥补同次恢复会话时等待来源确认导致跟随被固定的问题。已选历史运行固定不变，自动跟随新运行仍生效。App 挂载另核对手机首次查询失败后重试、显式链接与切换、审批备注保留。5 文件 248 项、类型检查与构建通过（20-follow-front.txt、20-follow-ts.txt、20-follow-build.txt）。Chrome 桌面和 640 像素触屏正常继续时记录一次 run_resumed，初次截图早于慢启动响应，补等实际 200（browser/resume-overview-20b、resume-banner-20b，启动计数包含准备运行的一次拉起）。跨工作区两种入口复测 409，见 browser/rotate-banner-20、rotate-overview-20。
- 2e40d482 战报曾把硬性欠费也写成 429 自动冷却。保留既有统计窗口，单列账户额度耗尽，合并中英文表格共同逻辑。WSL2 修前 272273be255c-cba95dcfbf0a 失败，修后 4 项通过 629133b6cd02-cbf0c267b408。20-report-compare.py 对照 20736 组不含硬性欠费事件的双语主体，未涉附加部分使用相同替身，输出逐字节相同。758e80c3 复用审批拒绝准备和双线程同步，recovery/r9-before.json、r9-final.json 前后 1382 个检查、参数及调用记录一致。合并后 11 模块 153 项通过（758e80c36624-ad7a4613daed，20-reports-decisions-758e80c3.txt）。
- 已自测，待用户验收。参考上述提交逐项逆序回退。首屏主包 gzip 509935 字节，单文件预算通过，生产 +85、测试 +478 合计 +563 行，零净增仍未通过。新一轮全量尚未执行。

## 20261226-062403-audit-recovery-meter

- 2026-12-26 06:12–06:24 UTC，多子 Agent 持续审查。工作树 D:\Projects\VibeBaton-wt-audit-1226，分支 codex/audit-1226，外置证据目录 D:\Projects\VibeBaton-audit-evidence-1226。未发起真实模型或对外操作。交还组后续排查被平台中止，该部分已停，未取未完成改动。
- be28a0dc、fc907fe3、f55a4454 修复恢复框折叠丢失备注和同一时刻可能发出三条操作。保留第一次操作的执行权，失败后可编辑原备注，确认绑定诊断编号，相同内容复用请求编号，修改后另发。对应 drafts/recovery-fold.config.mjs、recovery-double.config.mjs、diagnosis-note.config.mjs、diagnosis-stale.config.mjs，红转绿并由下述全量复核。切换模型的复用尝试令 gzip 超限，已放弃。另有自动跟随刷新丢稿待查。
- e2b08494、67a67157 在已启用计量时保留取消或本地读文件失败前 CLI 明确报告的用量，保留原失败分类。WSL2 966193b31ca8-ef0eb566b844 复现，4a26259c644d-3c71953d8f52 暴露助手取消时不应解析，限定计量后 4397ce0f67ef-06fe6a827192 22 项通过。读文件失败 7a2973f98baa-3b7a99dbe02c 红，f623bed54c13-9b56d997a5db 13 项通过。Windows 见 scheduler/cancel_cli_matrix.log、cli_read_output_matrix.log，涵盖零费用、未知、截断与未启动。
- f07bad68 项目历史计量漏读 milestone_fix_round_voided。撤回返工次数，保留真实费用与耗时。WSL2 493da8e55a3d-e1cf027a5dcb 失败，a6f08d1fe4ad-816201bf6537 的 8 项通过。scheduler/history_void_real_before.log 及 after 对照先写后限流场景，下一轮推荐警戒值和上限从 5/8 改为 4/6。
- a982034d 让仍为 RUNNING 的里程碑在总运行暂停或停止后停止增长。计时回归 783dcf236db7-34f8c4f76f80 失败、99aed72754a4-f13b1d479c65 通过，timeline/pause-red.log、pause-green.log 和 matrix-final.log 复核暂停后 1 小时及 1 天和 144 组事件。既有通过事件优先。选模型计时和导出时长待查。
- 076fe693 修改 ProjectLineups 和 web_server，在同一次保存中核对上次选择时间。先复现过期切换返回 200 和撤销覆盖新自定义阵容，WSL2 c53f07afb9b9-8ee62eafeae0 失败、46bf31caac8e-6a1679eaee66 3 项通过。前端 21-lineup-undo-red.txt，检查更新请求体后 21-lineup-toggle-verified.txt 的 177 项通过。Chrome 临时服务实操 browser/lineup-22a 正常撤销并刷新，lineup-22b 英文触控保留新自定义阵容，lineup-22c 旧切换 409，页面只显示“失败”，待改善。
- 独立全量 e2b08494，21-standalone-e2b08494.txt、公共 Git 目录 vibebaton-regression/wsl-runs/e2b08494b192-4ed71500d961/report.json，341 模块 4929 项通过、7 跳过（1 条真实运行、4 条模型数据、2 条 Docker）。该提交前端全量 3973/3987，3 个文件失败，见 21-frontend-e2b08494.txt。87f4ead6 使页面、面板和助手夹具遵守服务端来源标识和切换订阅，保留原断言，新增只有路径时不读运行也不显示主操作的检查。定向 127 项和 24 项通过，见 21-workspace-contract-1.txt、22-workspace-negative.txt。
- a982034d 冻结快照前端全量 244 文件 3994 项全过，类型和生产构建通过。WSL2 六个集成模块 307 项通过，a982034d3c8d-e6fd74f8a85b。见 22-frontend-a982034d.txt、22-typecheck-a982034d.txt、22-build-a982034d.txt、22-integration-a982034d.txt。体量检查 22-size-a982034d.txt 的主包 509977 字节，生产 +134 测试 +755 共 +889，未达到零净增。已自测，待用户验收。独立全量不含 e2b08494 之后的提交，非门禁签收。可在隔离分支按提交逆序回退，未合入主线。

## 20261226-064317-audit-shared-lineups

- 2026-12-26 06:24–06:43 UTC，多子 Agent 持续审查。隔离分支 codex/audit-1226，以下外置证据均相对 D:\Projects\VibeBaton-audit-evidence-1226。除临时库和模拟响应外，实际操作均为临时 Studio 服务和独立 Chrome 配置，不涉及真实运行、模型或用户设置。
- 8eab84fc 战报和案例导出排除选模型事件，等待人工或暂停时按记录截止点计时，保留新建待启动案例按导出时刻计算。timeline/node-selection-red.log、node-selection-green.log、export-matrix.log 复核开工前、运行中、暂停 1 小时以及 144 组新旧数据。WSL2 784f68d7ad5c-3ac604fb1b94 失败，ea519ed379c3-51c86f3c8eaa 通过。一次 Windows 补验结束时临时目录消失，8eab84fcd524-a17860d0f873 缺度量，判失败。私有临时目录重跑同提交同命令，8eab84fcd524-b10986e8ce24 共 72 项通过、1 项缺真实运行跳过（23-timeline-8eab84fc*.txt）。目录消失原因未确认。
- b6e9dcbe 收到旧阵容冲突后丢弃过期缓存及在途读取，重新读取并提示，不重放操作。改正测试中删除后复用同一编号导致的 React 警告。23-lineup-refresh-red.txt 显示原读取次数为零，23-lineup-refresh-green.txt 的 64 项通过，类型与构建通过。Chrome 旧包 browser/lineup-23red 未刷新，lineup-23zh、lineup-23en 按 409、重读、人工再点、200 验证。主包一度 510066 字节。ab7539c3 仅让初始设置共用供应商文案，其余随设置或搜索加载。23-copy-compare.txt 两种语言各 251 条完全一致，23-settings-copy.txt 的 238 项与类型检查通过，23-size-2.txt 首屏 502438 字节。browser/settings-23zh、settings-23en 确认首次只取入口 JS，打开设置后才取其他文案且可切换与关闭。
- 1904f95d 原先旧页可删除、同名覆盖新版甚至覆盖别处刚建立的同名项。对已见版本使用编号和 updated_at，创建用 create_only，兼容不带版本的旧请求。同一时刻保存仍推进版本。WSL2 0494016adc3e-c77195ae6608 三处断言失败，3b8ba6efe5e2-ad9f21460487 七项通过。24-lineup-guard-front.txt 的 185 项、类型及构建通过。browser/edit-23red-* 三例均误写。首轮删除复测中，首次加载回包比模拟编辑更晚，点击实际已带新版本，见 edit-24time-delete。触屏时初次读取次数也不固定。改为观察在途请求结束，保持原始版本、409、数据不变与再确认断言，edit-24settled-* 中英桌面/触屏六次均通过，撤销还原最新版。
- 42309ee9 相同设备上多个 Studio 进程可同时读旧值再分别替换整份 JSON。增加与文件同目录的空锁文件，写入时对读取、比较和替换全程加锁。纯 GET 不创建目录或锁文件。24-lineup-concurrent.py 最初将无编号的上次选择当成具名项，修正夹具后 24-lineup-two-process-before.log 四组失败，after 全过。24-lineup-lock-release.log 另验中途退出与替换失败，24-native-try-lock.log 验 Windows 句柄恢复。WSL2 2e645829028a-2a64f0922c25，112 项通过（24-profiles-lock.txt）。
- 96e2dc58、ed4275e3 临时读不到同一运行或恢复计划时保留进阶草稿，禁用操作，重新核验诊断与交还范围。跨工作区或迟到响应不得刷新别的运行。9387af00 重试旧消息或选择建议答复时保留另写的新稿，发送中主动清空也视作编辑。见 drafts/failed-recheck.config.mjs、failed-back.config.mjs、transient-plan.config.mjs、txDraftMatrix.config.mjs。Chrome 实操 browser/recovery-25a 截图确认折叠后尺寸检查不能判定可见性，改查原生展开状态和备注，两次模拟 503 同编号、主操作禁用、未再拉起，见 recovery-25b。另发现普通服务错误被误报成供应商不可用，待修。
- b8a58068、568b24af、58d50c25 拒绝迟到列表和同事件号下更新时间更早的快照，选中行及模型平均耗时跟随最新进度；暂停和等待人工的门禁停止外推，终态停止轮询且保留回执。timeline/store-race-*.log、ui-times-after.log、gate-final-green.log、gates-real.log、late-snapshot-*.log、same-event-green.log。临时库同末事件的旧等待响应未再覆盖 SUPERSEDED。24-front-b8a58068.txt 8 文件 336 项通过。
- 当前主包与行数另记。每个提交均可逐项逆序回退，未合入或推送。上述分项已自测，待用户验收。

## 20261226-064720-audit-quota-regression

- 2026-12-26 06:47 UTC。codex/audit-1226，持续对抗审查与修复，证据在 D:\Projects\VibeBaton-audit-evidence-1226。未调用真实供应商。
- 8715a7f4 在等候并发名额时复核可用的评审备选，避免错过已恢复的候选。否决了会重复计费主模型的做法。WSL2 8dc91fc887dc-88eb350c27b6、69c00536bcd7-24aa7029811f、a4ba98843c28-b3a622dca2df 复现，3110ea60fa52-a820d769c644 17 项通过。scheduler/quota_order_baseline.log 与 quota_final_quotaSequencesGreen.log 对照 10 组顺序与 3 类异常，quota_final_quotaBusyLive.log 中只执行备选，等待从 1.28 秒降至约 65 毫秒。
- 0b307f3e 修正备选转入冷却时丢失已计费失败回执或误报无配置，按调用和产物关联。WSL2 724c57fa7b75-4f0f2dcf67fc 失败，835397ee36ef-1bad2e3daf9d 7 项通过。scheduler/quota_simulated_masks_before.log 及修复后矩阵覆盖 32768 组冷却交替，保住 4855 组 429 回执。零调用、未配置和真实消耗分别核对，见 quota_receipt_loss_after.log、quota_billing_receipt_final.log。
- 干净提交 58d50c25 的独立全量 python -I -B -X utf8 scripts/run_wsl_regression.py --standalone，WSL2 337 模块、Windows 16 模块，合计 341 模块，4940 项通过、7 项因缺少真实状态库、工具数据及 Docker 条件跳过。报告 58d50c25fda5-4af11e35b3a0/report.json，SHA256 7695283d2de87f81f94d2123f8daa422579824c582f53843f0cefb6796cb435f。25-frontend-58d50c25.txt 的 244 文件 4013 项通过，保留原 SVG animateMotion 的 React 测试警告，25-ts-58d50c25.txt 与 25-build-58d50c25.txt 通过。
- 25-size-58d50c25.txt 主包 gzip 502986 字节，生产 +286、测试 +1143，合计 +1429 超出零增长预算。回归通过不代表体量验收通过。下一轮继续查找可合并的重复准备代码，保留断言。各修复可按提交逆序回退，未合入、推送、部署或签收门禁。已自测，待用户验收。

## 20261226-065525-audit-user-input

- 2026-12-26 06:55 UTC。codex/audit-1226 主持持续对抗审查，证据在 D:\Projects\VibeBaton-audit-evidence-1226。浏览器均为临时 Chrome、测试工作区、模拟模型和守护进程，服务异常由测试夹具送达。
- 0e8c06d6 将换模型和交还接手的通用错误改为先核对运行状态，保留服务端明确错误和 400 输入提示，补充工作区变化与限额说明。browser/recovery-25b 的 503 曾误报服务商不可用。26-errors-copy-red.txt 3 项失败，26-errors-green.txt 46 项通过。browser/recovery-26zh、recovery-26en 复核中英文两次 503、原备注、同一请求编号及未派发新任务。
- 71d41c53 在首次或必要的接手状态读取失败时提供只读刷新，禁用过期提交，保留草稿。当前有效状态下的焦点检查失败仍静默。26-recovery-read-red.txt 与 browser/read-26-red 复现无提示无入口。26-recovery-read-green.txt 的 274 项、26-read-typecheck.txt 与构建通过。browser/read-26-zh、read-26-en 验证 503 后手动读取 200，提交数仍为零，再折叠和展开，重试失败后仍留稿。
- 2467eff6 在明确选择的服务商缺失或不可用时禁止调强度隐式改用其他服务商。2d907f7d 使旧文件读取在更新输入、再拖入、工作区变化、只读、切模式、离开与启动确认时失效。drafts/missingPickerProof.config.mjs、dropLaunch.config.mjs 复现，pickerRecheck.config.mjs、dropFinal.config.mjs、rfcDropMatrix.config.mjs 复核。26-drafts-2d907f7d.txt 四文件 175 项通过。browser/drop-27a、drop-27en 用真实 Chrome 的 File 拖放事件控制读取顺序，核对手写内容、后拖的文件、焦点、切回聊天及刷新后会话；未使用系统文件管理器拖拽。
- 8e5054eb 保存成功只清除未变化的名称和已复用名称对应的撤销项。27-lineup-save-red.txt 两项失败，27-lineup-save-green.txt 的 58 项、类型检查与构建通过。browser/slow-27-red 复现保存 Noon 后清空 Noon-Next 且无法撤销删除 Morning。slow-27-zh 桌面和 slow-27-touch 英文触屏复核保留输入，撤销后从真实测试服务读回两个名称。27-size-pre.txt 主包 gzip 503266 字节，合计净增 1707 行，未满足零增长预算。
- 可按上述提交逆序回退。已自测，待用户验收，尚未合入、推送或部署。

## 20261226-065635-audit-pause-and-progress

- 2026-12-26 06:56 UTC。codex/audit-1226。证据沿用 D:\Projects\VibeBaton-audit-evidence-1226，模型与计费均由测试替身模拟。
- e3a1cc73 与 4202f2ea 修复普通计量会审把前次失败当作本次结果，以及手动暂停时重做已完成席位。显式失败重试后重开会审，暂停恢复只复用当前尝试中成员、备选、渲染请求和报告字节相符的成功报告。旧回执保留原限额兼容逻辑。WSL2 5853a7d76a17-0c2a53a6645d、f8d3b20f8db1-e54fe74fc9b4 失败，bf59a51aa869-aa9b86741621、eef53f308aaf-3f324304e230 通过。scheduler/panel_retry_stalled_after、panel_manual_parallel_after、panel_limit_stale_after、panel_resume_compat 的脚本和日志覆盖模型及报告变化、旧回执、并行取消、脱敏导出与重启金额。
- 9fa1ca1a、fc390899 让战报分节复用同批读取数据，补 SUPERSEDED 中文状态，旧记录仅在未写明里程碑时按任务归属。不同表之间仍可能有新提交。timeline/progress-writer.log、progress-matrix.log 复核两进程写入和 36 组快照。legacy-stages-red.log 与 green 对照，3/5 秒改为与导出一致的 9/4 秒。legacy-matrix.log 对比 288 组，导出结构与脱敏不变。26-panels-fc390899.txt 对应 WSL2 8 模块与 Windows 1 模块，208 项通过、1 项缺真实运行库跳过。
- 89b1b86a 在同角色、供应商、模型有多路活动时添加可选 active_calls，按实际在途数递增用时。timeline/parallel-red.log、parallel-green.log 显示 25 秒改为 35 秒，均值 17.5 秒、占比 77.8%，与新快照一致。parallel-reconnect.log、parallel-archive.log 复核旧数据单路、断流、暂停、归档和脱敏导出。
- b373908f 在失败落库的原事务内保留先提交的暂停，按最终状态通知及启动诊断。WSL2 4c21092a85d8-d45b548468a1 失败，7b16a6cfd4d2-8b5754074e76 和 7b16a6cfd4d2-e3ed841aa6e3 通过。scheduler/pause_late_write_after.log、pause_terminal_first_after.log 检查先暂停和先失败两种顺序。panel_paused_diagnosis_paid_before.log 与 after 四组检查，暂停后额外诊断归零。27-pause-b373908f.txt 记录 WSL2 六模块 298 项通过。
- 本轮分项已自测，待用户验收，可按上述提交逆序回退。独立检查发现 main 已前进至 05f3d6cf，27-merge-tree-b373908f.txt 预演发现四个前端文件和经验索引冲突，后续单独核对兼容性。主工作区有本地配置和交接文件，未动。
## 20261225-100030-ui-libraries

- **日期**：2026-12-25
- **分支 / 基线**：`feat/ui-libraries`（基线 `main@1464fe07`，工作树 `.claude/worktrees/ui-libraries`，未提交，等用户看过审核页再决定）
- **目的**：用户看过 10 个 React 组件库的可交互示例后逐项选定，要求全部接进 Studio，原先判断用不上的也找地方用上。
- **改动**（新增 10 个前端依赖，全部只进懒加载分包）：
  - **提示与弹层**：消息提示换成 sonner（撤销、重试、告警样式、悬停暂停），分包加载不到时退回朴素列表。命令面板补搜索匹配和翻页键。自研弹层补齐定位，搜索时搜索框不再跳动，点外面或触发按钮滚走时收起。导入弹窗和 RFC 文本框补拖入高亮、类型提示和多文件说明。
  - **设置**：模型单价表用 TanStack Table 排序，5,000 多行定高连续滚动，去掉翻页。助手用量用 react-day-picker 选日期范围，`/api/assistant/usage` 支持 `since`、`until`。角色的主用和备用用 dnd-kit 拖动排序，发车确认里的备用顺序也能拖，`PUT /api/config/roles/<角色>` 支持 `fallback` 和 `expected`。时区选择换成 Base UI。
  - **页面**：手机配对码用 input-otp，配对限流的回应多了 `code_rejected`。运行总览和助手用量的数字用 NumberFlow。教程用 embla 左右翻页。代码着色换成 highlight.js。签收页差异标出行内改动。
- **决策原因**：
  - 首屏主包离上限只剩 20 B，所以库只能懒加载，并把设置页文案从首屏拆出来（`settings/providerCopy.ts`，省约 7.6 KB）。分包加载不到时，功能退回静态内容或朴素控件，不消失。
  - 命令面板、弹层、拖入文件、行内差异和长列表按用户的选择自研，没有装 cmdk、floating-ui、react-dropzone。
  - 备用顺序接口只许重排文件里已有的目标，多一个少一个都拒绝。否则页面拿着旧列表保存，会抹掉手工加进 `baton.toml` 的备用。改主用时带上改动所依据的主用，文件里已换成别的就拒绝，理由相同。
  - 拖动只换位置，不按模型目录改写强度。换到备用位置的主用去掉模型名前的服务商，因为备用的模型名原样传给命令行。
  - 角色和上限是草稿，保存失败的提示不带「重试」，因为草稿可能已经又改过。立即生效的几项才带。
  - Base UI 单独成一块（`ZonePicker.tsx`），不想要时可以整块去掉。
- **审查**：7 位独立审查者提出 50 条，要紧的 16 条全部改掉，例如成功提示挡住「批准并合并」的点击、恢复默认抹掉刚拖到首位的备用、中文输入法打不进配对码。之后做了三轮真实浏览器复验，前两轮又找出 26 条，也已改完。第三轮只剩 2 条轻微的，改完后重放过原来的复现步骤。
- **验证**：
  - 已验证：前端全量 4,092 条通过，`tsc --noEmit` 和生产构建通过，首屏主包 gzip `502,303 B`（v1.4.1 为 `509,976 B`，上限 `510,000 B`）。
  - 已验证：Python 独立全量 4,916 条，通过 4,909 条、按惯例跳过 7 条。在内容相同的临时副本上跑，报告 `64a8d12d419b-83a7ad7c86f0`。
  - 已验证：每项都在无头 Chrome 里用真实鼠标、键盘、触摸和剪贴板操作过，看过明暗主题、中英文和 390 到 1440 宽。拖动顺序另跑过随机操作脚本和 6,000 组后端随机换序，写出的 `baton.toml` 与界面一致。
  - 已验证：审核页 13 条都能自动定位并圈出改动，旧版一侧是 v1.4.1。
  - 未验证：真机 iPhone 和安卓、Safari、Firefox、真实读屏软件、真实的 Windows 高对比度主题。手机键盘和中文输入法用 Chrome 的接口模拟。
- **体量**：生产代码 `+1,716`、测试 `+1,871`、合计 `+3,587`，超出净增 0 的预算，停下请用户决定是否放行。没有新的超过 1,500 行的生产文件。
- **遗留**：
  - 合入后要先在 `web` 里运行 `npm ci` 再构建，否则缺依赖。
  - 审查时看到的原有问题，没有动：在弹窗或设置里选字拖到窗外松手会关掉窗口；断网时配对页的错误是英文；蓝图页 RFC 文本框以外拖入文件会被浏览器打开；已配对的手机再扫新码，`?pair=` 留在地址栏，退出后又自动登录；打开模型选择时看不到当前选中的模型；安装工具时连按两次 Esc 会关掉整个设置；手机工作台的数字没有接滚动。

## 20261225-223000-ui-libraries-review

- **日期**：2026-12-25
- **分支 / 基线**：`feat/ui-libraries`（基线 `main@1464fe07`，工作树 `.claude/worktrees/ui-libraries`，未提交，等用户复看）
- **目的**：用户在审核页逐条看过 13 项，通过 6 条，要改 7 条。查清每条的原因后改好，再给一版审核页。
- **原因与改动**：
  - **数字不滚、教程瞬间跳到位**（第 6、10、11 条）：同一个原因。用户的 Edge 随 Windows 登录自启，过早读到动画设置，此后一直向所有网页报告「减少动效」，而 Windows 的动画是开着的，全新配置的 Edge 报告正常。`/api/health` 在本机直连时增加 `system_animates`，直接问 Windows（`studio_startup.system_animates`，启动画面也用它）。「跟随系统」时以它为准，浏览器一旦报告设置有变化，就改回听浏览器的。dnd-kit 这类库自己去问浏览器，所以动效开着时由 `lib/motion.ts` 替浏览器回答。
  - **拖动时上下跳**（第 7 条）：两个原因。一是上面的误报让 dnd-kit 关掉了滑动，让位的行每次一帧跳 28 像素。二是松手后主用换了，列表上方多出「恢复默认」一行（32 像素）。「恢复默认」现在放在「使用顺序」标题右侧，「有新型号」提示移到列表下面，重新查询时不再先清空。窄窗口里字段行数随服务商变化，松手时用滚动补回来。发车确认里的「施工起点」重新读取时保留原来的内容，不再少几行又补回来（39 像素）。
  - **教程**（第 11 条）：首尾相接循环。停 30 秒自动翻到下一张，当前圆点显示进度。鼠标在卡片上移动、键盘焦点在里面、窗口在后台时停住，手指碰过卡片就不再自动翻，右下角可以暂停，切页签后仍记得。
  - **提示叠放**（第 1 条）：通知设置的所有开关共用一个提示编号，后一条顶掉前一条。改为每个设置一条，第二行写设置名，再切先前的开关时另起一条排到最前。成功提示和「正在保存」平时不接鼠标，鼠标停稳 0.08 秒才展开并停住，这时能拖走，点击也不会落到下面看不见的开关上。停在被盖住的控件上不展开。
  - **单价表**（第 5 条）：「操作」列原来按三个按钮留宽，表头又靠左。列宽收到两个按钮，表头靠右。「恢复官方价」移到「编辑」左边，编辑中不显示，所以每一行的「编辑」都在同一条线上。「单价已保存」放进同步那一行，保存失败的说明移到表格下面，都不再把表格往下推。原来失败后原地再点一次「保存」，会点到上一行的「恢复官方价」。
  - **今天按钮**（第 6 条）：日历底部加「今天」。没有选开始日期时选中今天并留着日历，已选开始日期时补成从那天到今天。日历开着时触发按钮的文字先不变，用量卡片也保持高度，否则日历会跟着移动。
  - **重复报错**（第 4 条）：导入校验有具体原因时不再加通用的那一句。配方链接损坏时只有英文的解码报错，粘贴和直接打开两处都补了中英文说明。
  - **顺带修的原有问题**：直接打开通知设置时，如果页面先于健康检查的应答加载，会拿到占位数据并且不再重读，之后每次保存都报「工作区已在别处切换」。9 处样式和 2 个类名只看浏览器的减少动效，选「始终开启」也不动，它们与全局规则重复，直接删掉。思考强度的 `xhigh` 显示为「超高」。教程第 2 张里的按钮名改成实际的「核对并启动」。从弹窗、抽屉或设置里按下、拖到外面松手，不再关掉窗口，8 处同样写法的都改了（上一条「遗留」里的第一项，拖提示和教程卡片时正好会碰到）。保存角色后的提示改成角色的显示名称。
- **决策原因**：
  - 不用「忽略浏览器的减少动效」来解决：真正关掉动画的人需要它。后端的值只在本机直连时给，手机和其他电脑仍听自己的浏览器。
  - 改写 `window.matchMedia` 只对「减少动效」这一条、只在动效开着时生效。dnd-kit 没有别的开关，逐个库绕过更零碎。
  - 自动翻页用当前圆点上的样式动画计时，不另设定时器：暂停、继续、弹窗关上时停止都由样式完成，看到的进度就是实际的时间。
  - 30 秒的依据：三张卡中文 214–355 字、英文 118–143 词，按常见阅读速度约 26–43 秒。
  - 教程不用 `:hover` 判断停住：点开教程时卡片常常正好出现在鼠标下面，进度会一直停在 0。
- **审查**：三轮独立复核，前两轮各 5 位、最后一轮 2 位，都包括真实 Edge 里的操作。第一轮找出 40 条（去重后约 25 条），最要紧的是教程「鼠标放上去就停住」因为样式优先级不够从未生效。第二轮确认前一轮的都已解决，又找出 20 条，例如拖走最后一条提示会关掉设置窗口。第三轮没有要紧的，剩下几处小问题和缺的用例也已补上。34 处修复逐个做过撤销试验，撤掉后对应的用例都会失败。
- **验证**：
  - 已验证：前端全量 4,106 条通过，`tsc --noEmit` 和生产构建通过，首屏主包 gzip `502,508 B`（上限 `510,000 B`）。
  - 已验证：Python 独立全量 4,916 条，通过 4,909 条、按惯例跳过 7 条。在内容相同的临时副本上跑，报告 `7cfdcc1a1863-cab95c4d77b7`。
  - 已验证：在真实 Edge 里模拟用户的情况（浏览器报告减少、Windows 动画开着）逐帧测过。施工推进一步，数字有 122 帧动画，设成「减少」为 0 帧。教程的方向键、按钮、圆点和各种拖动都连续移动 0.8 到 1.3 秒。自动翻页会从第 3 张回到第 1 张。
  - 已验证：设置和发车确认里拖动顺序，窗口高 620、700、760、900 都逐帧记录过，列表位置和滚动位置没有变化。
  - 已验证：单价表在 1440、1100、390 宽和中英文下，「操作」与「编辑」的文字右边缘相同，编辑中、改价后、排序后也相同。
  - 已验证：拖动时让位的行原来每次一帧跳 28 像素，现在分 31 帧滑过，单帧最多 2.7 像素。审核页 13 条都能自动定位，对照图全部重截。
  - 未验证：用户自己那个 Edge 里的实际效果。真机手机、Safari、Firefox、真实读屏软件仍没测过。
- **体量**：这一轮生产代码 `+133`、测试 `+344`。整个分支与 `main@1464fe07` 相比生产 `+1,849`、测试 `+2,215`、合计 `+4,064`，超出净增 0 的预算，仍需用户放行。
- **遗留**：上一条的第一项已修，其余不变。新看到的原有问题：手机宽度下，单价抽屉底部的「关闭」被助手圆钮盖住，右上角的关闭按钮可用；同步官方价失败时，说明仍会把表格往下推 29 像素；配方链接能读出但图不合法时，部分说明仍是英文。审核页重新开了一轮，7 条待复看，6 条标为上次已通过。

## 20261225-224812-ui-libraries-approved

- **日期**：2026-12-25
- **分支 / 基线**：`feat/ui-libraries`（基线 `main@1464fe07`，工作树 `.claude/worktrees/ui-libraries`，用户放行净增后合入本地 `main`，未推送）
- **目的**：用户复看审核页，13 条全部通过，并放行代码净增、决定合入本地 `main`。合入前检查时发现一个升级问题，一并补上。
- **改动**：
  - **启动器**（`studio_launcher._run_web_build`、`studio_build.web_packages_match`）：`node_modules` 和 `package-lock.json` 对不上时，先运行 `npm ci` 再构建。原来只在完全没有 `node_modules` 时安装。这一批新增了依赖，已经装过旧依赖的用户升级后双击快捷方式，会直接构建失败。依赖目录是联接时不安装，那是别的工作树的目录，`npm ci` 会把它清空。
  - **README**：中英文「设置」一条各补一句，写明可以拖动调换主用和备用模型、按日期看助手用量、给单价排序和修改。
  - **经验库**：新增 `WIN-016`（新增前端依赖要演练旧依赖升级）、`TEST-015`（断言不要直接比较假页面的元素）、`UI-017`（浏览器会误报减少动效）、`UI-018`（靠样式实现的行为要在真实浏览器里验证）。
- **决策原因**：比对两份锁文件的内容，不比修改时间。切换分支会改动时间，按时间判断会白白重装，没有网络时还会因此启动失败。只有其他系统需要的可选包，npm 本来就不装，比对时跳过。
- **验证**：
  - 已验证：真实升级演练。临时目录里放新代码和 v1.4.1 的旧依赖，走启动器自己的构建流程，自动安装并构建成功，共 38 秒，再次启动不重装。撤掉修复时新用例会失败。
  - 已验证：前端全量 4,106 条通过。Python 独立全量 4,917 条，通过 4,910 条、按惯例跳过 7 条。在代码相同的临时副本上跑，报告 `f97a10688467-ff7fcf2b08be`。之后只改了 README、经验库和施工记录，读取它们的三组测试另外跑过，38 条通过。
  - 未验证：在主工作区里实际双击启动，合入后才能做。
- **体量**：整个分支与 `main@1464fe07` 相比生产 `+1,863`、测试 `+2,245`、合计 `+4,108`，超出净增 0 的预算，用户已放行。
- **遗留**：`20261225-100030-ui-libraries` 里「合入后要先在 `web` 里运行 `npm ci`」不再需要。其余与上一条相同。

## 20261226-070100-audit-ui-compat

- 2026-12-26 07:01 UTC。D:\Projects\VibeBaton-wt-audit-1226-ui，codex/audit-1226-ui，从 86ee62cf 分出，在此引入本地主线 05f3d6cf。保留原审查分支，未修改主工作区、主线或已有任务。回退参照两个父提交。
- 27-ui-preview.txt 记录五处冲突。App 保留来源工作区绑定、统一收件箱快照及逐条撤销提示。GuidedWorkbench 的依赖同时跟随发车客户端和备选顺序。RfcStep 只展示当前文件操作的多文件提示，迟到结果不能覆盖。providerCopy.ts 两边文案一致，保留主线带中英类型校验的实现。
- 两边分别新增 WIN-016。主线保留前端依赖升级条目，审查分支的 Git 管道条目改用 WIN-017。原日志 20261226-0542 时段的 WIN-016 指改号前的 Git 条目。正文合并后运行 search_lessons.py --build 和 --check，94 条通过并按新旧编号回读。未手改索引。
- 独立 web/node_modules 离线安装 176 个依赖。27-ui-ts.txt 与 27-ui-build.txt 通过。首轮 27-ui-targeted.txt 和 27-ui-targeted-identity.txt 各 357 项通过、1 项失败，归档用例沿用老接口，组合执行还继承了前一用例的项目标识。单例通过后固定测试来源，补查两条归档及其撤销、失败重试均绑定源工作区。27-ui-archive-workspace.txt 18 项通过。相对 05f3d6cf 的暂存差异检查通过，相对 86ee62cf 报告主线已含的 ProjectDefaultsModal.test.ts 行尾空白，文件与 05f3d6cf 完全相同，保留原状。
- 正在复验组合后的浏览器行为、体量和完整回归，尚未提交至主线、推送或部署。

## 20261226-071455-audit-integration

- 2026-12-26 07:14 UTC。持续审查授权，codex/audit-1226-ui。证据根目录 D:\Projects\VibeBaton-audit-evidence-1226，Python 回执在公共 Git 目录 vibebaton-regression/wsl-runs 下。以下均为隔离验证。
- f0b5a64a 的 27-precheck 与 27-standalone 通过。统一入口 --standalone 共 341 模块，WSL2 337、Windows 16，4,959 通过、7 跳过，涉及实际运行库、工具数据和 Docker。回执 f0b5a64a6583-c57bd750d223/report.json，SHA256 72ec4a8e0fb999f8448a1f76c85e6af20077ee400a7e077448da313aa9f98293。27-frontend 全部 249 文件、4,151 项通过，BatonEdge 保留 animateMotion 大小写警告。27-verify-ts 与 27-ui-build 通过。27-size 首包 gzip 503,389 字节，生产与测试合计 +1,739 行，零增量预算未通过。本次基线未覆盖以下新提交。
- c910934e 修复项目切换后撤销原项目归档返回 409 时仍让用户重试的问题。28-archive-switch 红 1 项，绿 40 项。浏览器初次点击被遮挡，改为定位收件箱对应按钮。browser/undo-27-switch 复现英文和无效重试，undo-28zh、undo-28en 验证中英文均指引返回原项目，两边同名运行仍归档。undo-28-normal 验证当前项目能撤销，另一项目不受影响。
- eb0ed3ea 修复暂停后归档、恢复累计多算时间。保存变更前时间，只在尾部归档事件能对上当前时间时回溯。旧事件缺少原时间时只能依据可见业务事件估计。timeline/archive-clock-before、after 复现 3,660 秒和 86,460 秒，修后均为 60 秒。archive-tests、archive-gate、archive-live、archive-ui 覆盖两轮归档、旧事件、继续运行及时间线，前端相关 87 项通过。
- 28-archive-http-acad4ef9.txt 记录跨模块验证，WSL2 4 模块、Windows 1 模块，141 通过、1 跳过（隔离工作树无真实运行库）。可逐项按提交回退。已自测，待用户验收。无真实模型调用、启动任务、主线合入或部署。

## 20261226-071507-audit-drafts-signals

- 2026-12-26 07:15 UTC。继续在 codex/audit-1226-ui 审查，证据根目录同 20261226-071455-audit-integration。各项按下列独立提交回退。
- 911b0e36、acad4ef9 在浏览历史时保留正在等回复的蓝图，隐藏期间推迟重载模型。drafts/histChatProof 和 histAlt 复现输入丢失或重复请求，histFinal、visibleVersions 共 16 项通过。28-ui-acad4ef9 首轮 214 通过、1 项仍匹配旧的挂载条件。b4db3769 改为同时检查保留条件与隐藏属性，28-ui-inventory 全部 215 项通过。browser/hist-28a 和 hist-28-early 复验回复前后返回、刷新和焦点，均只有一个编辑器，无实际发车。drop-28merged 复验拖放。
- c655f4b5 让未存字段随 App 保留，按工作区与客户端区分，后续编辑或清空仅替换对应字段。drafts/appResizeProof 与浏览器分别复现排队、保存返回 503 时缩放后失去恢复入口。初次验图脚本固定宽度，改为校验实际视口。browser/resize-29-red-pending、resize-29-red-fail 旧版失败，resize-29-pending、resize-29-fail 新版按 1280→470→1280 切换，均未自动回写，手动恢复后刷新仍在。发送在途时切换移动页的重复发送另案继续查。
- d09a65ef、2bb1bf0f 按项目、运行和当前版本约束战报加载、切换语言与复制回执。缺少剪贴板时显示原文，取消旧加载后不再卡住。timeline/report-interactions、report-locale、report-copy、report-lang-races、report-race-tests 记录前后对照，末轮 265 项通过。82c93930 修复配对链接复制失败仍显示成功及上一条延迟回执污染新条目。28-clipboard-red 和 late-red 各失败 1 项，green 10 项通过，共享准备逻辑后 shared 81 项通过。使用模拟接口，不涉及实际配对。
- 402fba59、082b8527 让按量 HTTP 和 CLI 仅使用服务诊断识别额度与恢复时间。复现普通输出、用量数值误触发限额或误切备用。WSL2 回执分别从 7f5ef5f1a893-b25f02a618b0 到 e7adc63ae3a4-d5f41a5d812d（14 通过），从 b236892b20dc-ed119dcb9490 到 9ba2c6942a4e-510f4421d1eb（18 通过）。scheduler/http_panel_false_quota_after、http_metered_signal_matrix、cli_secondary_* 使用本地合成输入与假进程，4,374 个旧策略对照一致。
- 082b8527 上 29-cli 五模块 113 项通过，29-ui 六文件 144 项通过，29-ts 和 29-build 通过。29-size 对照 05f3d6cf，首包 gzip 503,792 字节，生产 +452、测试 +1,685，合计 +2,137 行，仍超预算。后续继续核对复用空间和相关问题。已自测，待用户验收，未推送或部署。

## 20261226-072742-audit-visible-archive

- 2026-12-26 07:27 UTC。codex/audit-1226-ui 持续查错。证据根目录 D:\Projects\VibeBaton-audit-evidence-1226。回退可按下列本地提交逐项处理，未变更用户工作区、生产实例和账户。
- 8b3b7fbc 比较已采纳的运行快照，明确的 archived_at=null 优先于历史行，只有缺字段时回退。移动页归档后撤掉继续、重试、验收和确认，禁用决策，仍可读资料。timeline/archive-state-tests-red.log 10 项失败，archive-state-final-green.log 326 项通过。archive-store-* 核对真实临时库延迟快照与重复归档。browser/mob-30-red 复现时间线已归档却仍可点击恢复。mob-30-zh 和 mob-30-en-phone 各验证 375 像素两轮归档/撤销与刷新。mob-30-en 首次使用 640 像素，项目移动上限为 639，该次为桌面布局，未计入移动验证。30-web-arch-d096eae0.txt 通过 290 项。
- 49572f66 让归档、换运行或切工作区后清掉停止确认，禁止继续提交。timeline/archive-stop-tests-red.log 4 项失败，green 224 通过。browser/stop-30-red 和 stop-30-red-640 显示归档后继续保留旧确认，撤销后仍在。stop-31-zh 和 stop-31-en 在 1,280 和 640 像素点击或触摸，归档后停止入口数为 0，撤销后须重新打开确认，临时运行保持暂停。仅使用测试桩模拟启动。
- 85fbfcbe、8992f797 按工作区路径、代次与运行划分归档请求，复用 isShownRun，允许其他运行归档且防止切回来重复提交。旧操作的成功仍刷新待办，迟到消息不会出现在其他运行。timeline/archive-late-tests-red.log 4 项失败，final-green 242 项通过。
- 4f497f88 修正按量 CLI 退出码零但有明确服务错误的分类。后续合成对照发现旧版误采纳普通输出和过早 stderr 的 6 个例子，321cc878 拆开使用信号来源，保留原有 stderr 尾部范围和明确服务错误。scheduler/cli_auth_*.py 合成输入对照，无外部调用。d096eae0 共用会审准备，87 个用例 ID 保留，另断言失败后累计耗时。首个 30-cli 错列不存在的 test_cli_runner 模块，未启动测试。更正为实际的 test_cli_runner_stream_json 和 test_unattended_dispatch，30-cli-selected-d096eae0.txt 记录 WSL2 96 通过。31-cli-321cc878.txt 三模块 57 通过。已自测，待用户验收。

## 20261226-072802-audit-resize-copy

- 2026-12-26 07:28 UTC。codex/audit-1226-ui。证据位置同 20261226-072742-audit-visible-archive。按下列本地提交可分别回退。
- 98a951bd 让接手目录、分支名、验收战报和命令只展示相应内容最后一次复制的结果。失败时提示手动复制，旧报告的成功回执不能影响新报告。31-copy-red.txt 确认 3 项失败，首轮 31-copy-green.txt 通过 198 项，但遗漏暂存命令的旧调用，另有 2 项报错。改正并加缺少剪贴板断言后 31-copy-green2.txt 通过 215 项，31-copy-ts.txt 通过。临时浏览器夹具初次 esbuild 缺少 virtual:glossary-index，改用项目原 Vite 插件生成数据。browser/copy-30-zh-a、copy-30-en-a、copy-31a、copy-31-en 在 Chrome 实操示例战报、示例链接、接手路径与分支，核对拒绝、缺失、切换对象和延迟成功。未读写系统剪贴板或真实设备。
- 4d1a46a8 保留从蓝图提交到回复写完期间的同一编辑器，切移动页时隐藏且停用桌面交互，推迟隐藏时的模型、推荐刷新。drafts/resizeDuplicate 和 pending* 的模拟覆盖双提交、语言、设置、历史和空闲对照。浏览器 resize-chat-30-wait、30-early 在请求到服务端前缩小，输入先清空却未发出聊天。30-sent-wait、30-sent-early 等请求发出后缩小，已发内容回填。resize-chat-32-slow 刻意延迟首个草稿保存 1.35 秒，另外五组 32-early、32-sent-early、32-sent-wait、32-next-early、32-next-wait 均走相同的 1280→470→1280 路径。六组均检查恰好一条聊天请求、两条会话消息、移动页焦点与刷新，四组已发内容保持空白，另两组完整保留补写的 35 字符。仅临时服务和模拟模型，发车数为 0。
- 集成至 8992f797，32-ui-archive-resize 共 7 文件 412 项通过，32-build-archive-resize、32-typecheck-8992f797、相对 05f3d6cf 的 git diff --check 通过。32-size-8992f797 为首包 gzip 504,282 字节，生产 +524、测试 +1,974，净增 +2,498 行，零增长预算未通过。旧工作区归档迟到消息和已过期操作只在组件中测过，草稿提示出现后点建议、重试时消失的问题继续查。已自测，待用户验收，未合入主线、推送或部署。

## 20261226-074655-audit-return-export

- 2026-12-26 07:46 UTC。继续在隔离分支 codex/audit-1226-ui 对抗审查。证据在 D:\Projects\VibeBaton-audit-evidence-1226，以下提交可单独回退。
- d5bfb918 让已选的历史 FAILED 和 READY_FOR_FINAL_GATE 从隐藏回到可见时各补读一次，延迟响应只给原选择。timeline/archive-front-valid 首轮曾写反模拟时间，纠正后旧版 4 项失败，修复后 5 项及 8 项稳定性对照通过，archive-front-tests-green 264 项通过。browser/pinned-33-red 旧页面回前台没有补读，pinned-33-zh 实测归档和恢复各一次 GET。第一份英文样本直接写就绪状态被 V1 校验拒绝，第二份创建冲突的活跃运行也被拒。先将旧运行置为失败，完成新运行，再用项目测试夹具 settle 手动提交临时交付样本，pinned-33-en-older 通过。该项只验证历史页刷新，未实际批准或合入。
- ec531380 只在发送后确实自动清空时额外保存空串，建议答复或重试的元数据不再删除未恢复输入。drafts/recoveryPaths、inflightRecovery、pendingFinal、recoverOnReply 的 11、16、26、32 项通过。browser/suggest-33-red-a 和 b 直接从服务端创建会话，没有浏览器首轮保存的建议快照。改为从浏览器正常发送第一条，red-c 和 d 均复现点击建议后恢复入口消失。suggest-33-zh、en 的保存排队和 503 两组都能手动恢复并刷新，resize-chat-33-repeat 与 next 验证正常自动清空和补写。33-build 与 33-frontend-ec531380 通过，前端 250 文件 4,205 项通过，BatonEdge 仍有 animateMotion 大小写提示。
- 912f229c 共用案例和配方导出的剪贴板处理。切换选项、更改配方或后一次点击会让旧的复制结果和备用选择失效。34-export-red 3 项失败，34-export-green 7 文件 70 项及 34-export-ts 通过。browser/export-34-red-* 的 6 种错误在 green-* 中全部消失。旧写入拒绝后选择复制由 1 次降至 0 次。fallback-case 和 fallback-recipe 验证当前内容备用选择、焦点与失败反馈。使用合成数据、本地静态组件、模拟剪贴板与选择命令。已自测，待用户验收。

## 20261226-074719-audit-review-stop

- 2026-12-26 07:47 UTC。codex/audit-1226-ui，证据目录同 20261226-074655-audit-return-export。61b58543 对无执行锁、停止请求 had_executor=0 的在忙任务逐项核对。仅 V1 未被替换的当前候选、待复审状态、匹配批准与申请且之后无角色调用时允许结束等待。完成事务再次核验，明确未派发的复审回到 PENDING，保留实际失败清单。其他忙碌任务仍等待。回退参考 61b58543。
- 复审排队前后暂停、旧执行器退出及还有待办等场景下，旧版无法完成停止，首次修复还会把未派发任务误加进失败清单。定向回执 9d4eef659fc0-ea4d494e08c1、a37a876a70b2-955470b1a5b5 先红，f956306ac4fd-b3bbab88e24c 共 14 项通过。scheduler/queued_review_stop_green.log、queued_review_guards_green.log、queued_review_failure_context_green.log 共 12 组临时库、31 项竞争/证据、4 组临时 Git 与停止重放对照。未对真实任务发起操作。
- 独立全量前确认 61b58543 干净，无同提交在跑任务。34-precheck 与 34-standalone-61b58543.txt 记录项目入口 --standalone。共 341 模块，WSL2 337、Windows 16，4,970 通过，7 跳过（无真实运行库 1、工具数据 4、Docker 2），耗时 320.897 秒。公共 Git 目录 vibebaton-regression/wsl-runs/61b58543a071-c092173c52fc/report.json，SHA256 1bd4b36d1c0bf51efcf52fc2960c4b68b923d45e664ab766c17e5f8646985b48。该回执仅覆盖此提交，未作里程碑门禁签收。
- 同一提交的 34-build-61b58543 通过，34-size-61b58543 的首包 gzip 504,444 字节，生产 +547、测试 +2,211，净增 +2,758，超零增长预算。各项已自测，待用户验收。未推送、部署或合入主线。

## 20261226-074830-audit-mobile-retry

- 2026-12-26 07:48 UTC。codex/audit-1226-ui，证据同 20261226-074655-audit-return-export，以下本地提交各自可回退。
- 92c0b5d9 只在确认清空当前对话并成功后移除对应的本地待恢复字段。保留已经更改、已换工作区与服务端留存的草稿。drafts/restartRecovery、restartGuard、restartBorders 的 7、11、8 个场景通过。browser/reset-35-red-a、b 复现后端清空后仍有恢复入口，reset-35-zh、en 核对取消保留、确认清空并重新挂载后不能复原。首轮 conflict 点击后等不到取消按钮，补查按钮可用、模型选择器加载和实际点击。conflict-b 和 conflict-en 的并发修改均保留另一窗口输入、原会话和本地候选，未强制覆盖。
- 13db7a4b 移动端在重试、打回、同步验收及后台验收完成后刷新当前运行，保留选中状态，操作成功但详情读取失败时提供单独刷新。timeline/mobile-actions-tests-red.log 7 项失败，green 95 通过。mobile-pinned、mobile-final、mobile-lineage、mobile-refresh 都用模拟响应。browser/retry-35-red 首轮临时库直接从 FAILED 切 RUNNING 被状态机退回 409，改为临时路由调用真实 retry_failed_run。red-actual 只提交不读取，red-other-actual 旧响应清空其他运行备注。green 成功 1 POST 和 1 GET，green-other 保留另一运行的备注，green-fail 刻意让首次详情 503 后点刷新，总共 1 POST 和 2 GET。未启动实际模型或合并。
- 35-build-13db7a4b、35-web-13db7a4b（六文件 372 项）和对照 05f3d6cf 的 git diff --check 通过。移动验收仍只在本地测试替身上验证。已自测，待用户验收。

## 20261226-075611-audit-model-finalize

- 2026-12-26 07:56 UTC，隔离分支 codex/audit-1226-ui。证据位于 D:\Projects\VibeBaton-audit-evidence-1226，下面的本地提交可逐项反向撤销。未动主树、外部模型、在跑任务和真实合并。
- 7fecb62d 和 6f09b33e。被第一笔保存挡住的后续选择随写入完成，失败后把用户选择和文本分别保留在当前标签页。恢复按钮明示具体字段，按差异提交，清空对话不丢仍待保存的模型。drafts/rapidModelResize 原 9 组有 7 组失败，modelFailure 等补验含自动选择。临时浏览器 browser/model-36-red-a、red-early 实际只写一次并停在 low，red-503 没有手动恢复入口。green、green-early 两次写入，刷新后仍 high。green-503、green-503-last 及 green-503-edit 分别模拟第一笔失败、第二笔失败、第二笔和编辑同时在途，确认前保留原值，手动恢复后只加一次写入，文本和模型均可重读。仅测临时测试库和离线模型目录。
- d50d1c11。工作区或候选失效、其他操作进行中时，隐藏过期的移动合并确认并阻止重复动作。timeline/mobile-confirm-*、mobile-busy-* 先失败后通过。browser/signoff-36-red 用延迟读取模拟后台正在验收，旧框常驻且打回可用。中文 green、英文 green-en 都关闭旧框并禁用合并和打回，保留已填备注。实际未提交合并或打回。
- 集成至 457b4ab3 后，36-web-457b4ab3 的 7 文件 399 项、36-ts-457b4ab3、36-build-457b4ab3 通过，构建仍有大分块提示。阶段总行数预算尚未通过。已自测，待用户验收。

## 20261226-075622-audit-wait-reap

- 2026-12-26 07:56 UTC，分支、证据路径与回退方法同 20261226-075611-audit-model-finalize。仅调整 db.py 及 test_approval_policy_decisions.py。
- fbf0cf4f。在临时库拒绝 M1 签收，调整审批策略，批准 M2 的任务可能误签 M1 或被已拒的 M1 挡住。仅当同一运行、里程碑和具名签收卡有完整的已消费记录时忽略旧等待。WSL2 7cc399b1dcd3-87d82b46c07d 复现，dc59994a19fe-42323d525bd0 通过。36-stale_signoff_effects_assertions-457b4ab3.txt 的任务级和运行级入口均无误签，旧格式和真实待签仍被保护，恢复面板提示手动继续。
- 457b4ab3。最后一个答复到达后，原执行者退出且未释放锁，运行仍显示等待人工却没有卡片。回收死锁持有进程的记录时，核实曾有答复并且没有待办、待答任务、里程碑、签收、停止或限额暂停，再转可手动继续的 PAUSED。未自动发车。红例 92018660cea6-7dc079c19112、cff6070cec88-ac5ecdc0a134，绿例 c8d5ad26ac0f-9472bc848c2e。36-dead_owner_native_green-457b4ab3.txt 实测 8 组 Windows 临时子进程，含晚到回执、时间相同、拒绝、暂停、遗留待答和重复继续。另见 scheduler/dead_owner_meter_green.log 及 dead_owner_old_signoff_green.log。手写 WAITING_HUMAN 但只留历史答复、完全没有等待依据的库遵循普通释放语义。
- WSL2 9 模块 108 项通过，36-wait-457b4ab3.txt，回执 457b4ab3219a-7b50c206ac98/report.json。git diff --check 通过。未操作生产库。已自测，待用户验收。

## 20261226-080943-audit-project-answer

- 2026-12-26 08:09 UTC，codex/audit-1226-ui，证据 D:\Projects\VibeBaton-audit-evidence-1226，各本地提交可分别回退。
- 1ecc404f。带有相同运行记录的项目副本切换时，旧项目已答复的卡片或迟到回执会隐藏另一个项目的同编号待办。切换运行或客户端时移除旧卡片，核对当前列表后再暂隐，同运行刷新保留备注。timeline/mobile-decision-tests-red.log 的 4 项失败已修复，mobile-decision-tests-green-final.log 的 162 项通过。mobile-decision-app-red-2、green 是真实组件、离线双项目模拟，另有卡片 14 组、备注和选择 6 组。
- 5a3e775b。回复元数据请求失败后再改模型，合并补丁会把显式修改误判成回显。仅分开这两类写入，保留普通连续编辑的合并。drafts/mergedModel 与 mergedModelSuite 模拟显式选择、改回自动、正常写入顺序和无编辑对照。3 个回归由红转绿，hook 定向 10 项，独立应用挂载 8 组。
- ec442818、483c8e6a 复用已修改文件内的编辑、保存、切工作区、流事件、移动验收、门禁和里程碑测试准备，合计净减 143 行。重复变量名在首次定向测试发现，已更正。timeline/timeline-compact-compare.log 检查前后 130 个同名用例和 367 处断言，移动竞态等独立补验通过。另两个文件承接 28、23 和 1 项定向测试。合入后 WSL2 战报相关 4 模块共 44 项通过，37-report-483c8e6a.txt，回执 483c8e6a242c-f82dd4639a61。前端整套结果见后续战报记录。已自测，待用户验收。

## 20261226-081002-audit-report-language

- 2026-12-26 08:10 UTC。授权、证据位置和回退同 20261226-080943-audit-project-answer。仅处理显示、复制反馈及战报读取，不更改报告数据。
- 83f4888a。验收页和概览弹窗换语言后，加载中和失败后都还能复制旧文。37-report-red.txt 的 3 项失败在 37-report-green.txt 的 283 项中通过。采用当前运行和语言的正文，复用 useTextCopy，旧回执失效，读取失败后不再提供旧内容。browser/language-37-{detail,modal}-red 使用隔离剪贴板各收到两次旧文。green 组无写入，概览可重开。success 组各写入一次新文，guided-copy、modal-copy 另验拒绝、缺失和延迟回执。
- 6da86990。中文页面直达战报缺 lang，服务端默认返回英文。browser/language-37-link-red 读取旧链接和中文对照命中。37-link-red.txt 的 3 个失败中首改只通过 1 个，原因是工作台仍使用默认客户端。改用验收页已绑定项目的客户端，内嵌读取和直达链接项目与语言一致，验收清单关联的父运行按新语言生成链接。保留原有自定义地址与英语默认。37-link-green-b.txt 14 文件 846 项，类型检查和构建通过。最新构建 browser/language-37-scoped-zh、en 均向临时服务读取对应工作区和语言。
- 6da86990 独立验证树前端全套 251 文件 4245 项全通过，37-frontend-6da86990.txt，原有 BatonEdge 动画标签大小写提示仍在。git diff --check 通过。37-size-6da86990.txt 对比 05f3d6cf，主包 gzip 505018 字节，生产 +651、测试 +2463、总计 +3114 超出零净增预算，未改限制。浏览器仅验证离线组件和临时库，未触及真实剪贴板、生产任务或外部服务。已自测，待用户验收。

## 20261226-082801-audit-mobile-evidence

- 2026-12-26 08:28 UTC，持续审查分支 codex/audit-1226-ui。证据均在 D:\Projects\VibeBaton-audit-evidence-1226，代码和测试按下列本地提交分别回退。
- ef73dee2。移动审批结束后，若旧回执先到，验收区仍用上次门禁结果。时间线组的 mobile-gates-tests-red.log（timeline 目录）有 6 项失败。根据审批结束事件刷新一次，避免流式通知重复查询或慢请求覆盖。mobile-gates-tests-final.log 106 项通过，另验 2 条模拟操作和 7 组交错，类型检查和 38-gate-build-ef73dee2.txt 构建通过。
- 浏览器夹具使用临时 SQLite 和实际 _record_final_gate_receipts，审批结果为模拟，没有合并项目。browser/gates-38-native-fail、success 均复现错误。native-green-fail 中文、native-green-success 英文各读取两次审批与两次证据，能分辨历史与最新结果。native-green-slow 慢读未覆盖新结果。native-green-offline 读失败能移除旧结果，仍缺少清晰提示和单独重试，留待下一轮。
- 5ee1134e。复用现有 testSupport/reactDom，收拢 App 测试窗口、可见性事件与清理逻辑。38-app-before.json、after.json 各 19 项，38-app-compare.txt 校验名称和 91 个断言表达式及顺序一致，38-app-ts.txt 通过，净减 174 行。已自测，待用户验收。

## 20261226-082815-audit-approval-launch

- 2026-12-26 08:28 UTC。范围与证据目录见 20261226-082801-audit-mobile-evidence。WSL2 记录位于公共 Git 目录 vibebaton-regression 下。
- 62a14ac6。CLI、MCP 和 Studio 的旧批准可重复启动，部分路径还会覆盖暂停，或把其他待办当成已批准。scheduler 下 resolve_legacy_combos_before、prelaunch_mix_before、cross_entry_replay_before 和回执 77d9a73e7388-8db845d4ee14 复现。修复后以同一写事务核实决策、执行锁及启动事件，保留 CLI 已答复后显式 --resume 的行为。子分支 bd391e17 的 27 项通过（04598abaeb60-484469b633e7）。
- 宿主追加里程碑前一轮已启动的情形。原逻辑测试 17e7b69ef38f-f68fad2f6fdf 通过，仅套上述补丁后 d302deb7e217-4dc1ff069a89 实际启动 0 次。把普通恢复与里程碑恢复登记都纳入事件判断，旧决定不能替代新的恢复。13 模块 123 项通过，38-approval-scope.txt、58a625203482-039cdb1d0e2c/report.json，SHA256 8b4db21f340bd5a7553096e0d956202f1420ecec26397f61b57c212de95fca9f。Windows 38-admit-* 共 60 组临时库交错测试，有效启动仅一次。
- 9dd38b71。共用离线启动和计划调用夹具，scheduler/approval_dedup_guard.log 校验用例名 102/102、断言 398→399，WSL2 定向 26 项通过（b28f211186b4-147c875cdb6c）。不使用真实模型或守护进程。已自测，待用户验收。

## 20261226-083350-audit-recovery-overlap

- 2026-12-26 08:33 UTC。分支与证据目录见 20261226-082801-audit-mobile-evidence。回退按下列本地提交逆序操作。运行与派发均为临时库和隔离测试。
- a8a1e64c。旧恢复请求在另一进程暂停、继续后可能抢先启动，或在别人已经启动后误报自己受理成功。39-recovery-overlap-red-b.txt 5 组中 2 组失败，WSL2 e7cb52059085-5e2327a6c8cf 复现 200。web_recovery、milestone_recovery 从原写事务传回事件 ID，启动要匹配并取得 PID，再写派发记录。39-recovery-overlap-green.txt 正常与提醒照常启动，暂停、后来继续、他人先启动均返回 409，原请求不启动。未变更公开响应字段。
- 05b1a74d。Studio 和 MCP 手动继续按本次登记的 run_resumed 事件执行。允许旧库未建决策的等待任务重新进入引擎，启动失败先落盘再保留原异常。b959ed7ac77d-78ad0e3697b6 8 个交错场景失败，608234170ae8-ac1cb93c038e 定向 25 项通过，scheduler/resume_launch_interleaved_green.log 有 27 组，legacy_manual_resume2.log 核对旧任务重建待办，manual_recovery_overlay.log 核对两类恢复事件不混用。
- 组合检查 39-recovery-green.txt 实际失败。ce12646c0d5c-dc08915301a5 的 7 模块 145 通过、1 失败，自动复核三次均为 test_exhausted_daemon_and_approval_cannot_restart，额度已耗尽且无待办时旧 MCP 批准抛出冲突。另用 39-archive-answer-red.txt 查到无编号的归档答复 6 组改写状态，其中一组写完再报错。44611b37aaec-d9fe873ce555 的两条强化回归均失败。
- 100ab39e。record_human_decision 同一事务拒绝归档写入，额度暂停且没有待办时保留暂停，不生成答复，CLI 显示当前状态。39-archive-answer-green.txt 8 组均保持归档状态，解除后原待办只批准一次。1b44f1d8c753-fae399f81f92 的额度、归档、重放和恢复四项通过。
- 0a96139d。0441f62e6de2-15578e1dc9bd 中同步替身在返回 PID 前等另一连接获取写锁，造成自等待。改为后台 Future 领锁，校验旧锁已退出、新令牌确实获锁和归还，保留失败传播。cca7a81b1c16-d9de36e1cb10 通过，scheduler/manual_popen_handoff.log 用离线 Python 子进程补验三入口。未派发实际项目。663c2e38 独立全量已启动，结果后记。已自测，待用户验收。

## 20261226-083505-audit-desktop-evidence

- 2026-12-26 08:35 UTC。分支与证据根目录同 20261226-082801-audit-mobile-evidence。下列前端为隔离组件和工作台挂载，证据在 timeline 子目录。各本地提交可分别回退。
- 17f4bf67。验收成功但详情晚到、门禁失败仍停在 READY_FOR_FINAL_GATE 时会显示旧检查。完成后按成功状态或新增失败门禁刷新，单独重试读取会保留勾选。A→B→A 清旧完成卡，跨项目同编号不混用。回归证据 desktop-gates-tests-red、desktop-late-tests-red-2、desktop-aba-tests-red、desktop-scope-final、desktop-aba-tsc，237 项组件通过。叠加宿主页面 9 项，真实工作台模拟同编号项目切换 2 项通过。战报摘要另有缓存问题，approval-report-host-red.log 的 5 项待修。
- 663c2e38。归档运行显示只读仍可确认验收依据，临时库普通、归档、恢复各写一条。移除归档页写入回调，服务端在写事务重查归档和被替换状态，保留查看命令与方案。desktop-archive-endpoint-red-paused、green 验证新增数变为 1/0/1。desktop-archive-api-red、green 的 guest 日志覆盖读计划期间另一实例归档，WSL2 6 项通过，拒绝时 409 RUN_STALE。desktop-archive-panel-green 237 项与类型检查通过，PAUSED 和待验收两状态挂载 4 组通过。已自测，待用户验收。

## 20261226-084919-audit-action-handoff

- 2026-12-26 08:49 UTC。持续审查分支 codex/audit-1226-ui。证据 D:\Projects\VibeBaton-audit-evidence-1226，下列各本地提交可单独查看，关联改动逆序回退。仅临时 Git、SQLite、离线模拟和项目测试。
- 0c101648。三入口等待旧执行者返回时，新的人为暂停可能被旧请求覆盖。02b823721aef-8459510f8e2b 三处复现，记录请求起点，在同一写事务核实新的主动暂停。cd773c0de0f3-a2403b896694 18 项通过，scheduler/engine_draining_matrix.log 27 组真实执行与交锁，包括旧库无事件、同时间戳和仅有角色结算。旧请求被拒后新请求可继续。
- 663c2e38 独立全量失败，39-precheck-663c2e38.txt、39-standalone-663c2e38.txt。341 模块，WSL2 337、Windows 16，4988 通过、7 跳过、1 失败，329.043 秒。公共 Git 目录 vibebaton-regression/wsl-runs/663c2e3876f2-53927eec3f60/report.json，SHA256 a2a82ff9cc64b4dac5a62bfb75f3508c1199f39285fe443a7382ef3cfa001cd2。MCP 已在人工继续后写入引擎启动回执，旧测试只读取最后一条。2c2d680e 保留启动前的人工记录与内容断言，增加严格顺序、PID、引擎来源和干预总数。40-receipts-scope.txt 8 个 WSL2 模块 91 项通过，dbc2e7498af5-e01bc9545399。
- 7b324769。旧 /retry 与交还接口同样会在其他窗口已暂停或接管后启动。40-legacy-overlap-red-b.txt 18 组有 12 组失败，c42397e975e8-295e58944df3 两个回归均返回 200。首版外部夹具少 finally，补好后再取上述结果。RetriedTasks 暂存原事务中的 run_resumed 编号，交还、普通重试和新契约的重试共用登记和启动核验，保留已有载荷与回放。40-legacy-overlap-green.txt 18 组通过，含插入新待办、其他进程先启动、新执行锁、启动异常和重复交还。40-legacy-scope.txt 9 模块 182 项通过，90dcb2c2508d-16c4fcd648ea。
- 8d75219e。旧请求未带编号，等待时改问新问题可误答。067dab0404f2-753fb9dd6693 7 项失败。CLI、MCP 选定运行库后，Studio 收完请求体排队前保存位置，写入时检查当前目标内新问题、回答及自动批准，编号明确或已有幂等结果仍走原路径。95f2a905597e-fef3d056fea5 定向 32 项，scheduler/approval_target_race_green_v2.log、web_queue_race_green.log、queue_edges.log 分别 40、16、14 组通过。跨项目、路径相同但代次变化和其他任务的对照也已核实。41-precheck-8d75219e.txt 确认干净快照后已开始第二次独立全量，待汇总。以上已自测，待用户验收。

## 20261226-085004-audit-report-evidence

- 2026-12-26 08:50 UTC。证据和回退见 20261226-084919-audit-action-handoff。3aa7b9eb 修复移动端证据不可读时没有反馈。39-mobile-error-red.txt 与 browser/gates-39-error-red 复现。读取失败显示提示，只重读证据。39-mobile-scope.txt 5 文件 178 项和 39-build-mobile.txt 构建通过。browser/gates-39-recover-zh 和 en 实际点击各增加一次读取，未多发合并、审批或差异请求。gates-39-slow、normal 均将旧记录标为历史。
- ba712c40 修复验收成功或外部完成后慢读期间仍显示旧门禁结论。绘制前按运行、状态和本次检查清旧结果，保留勾选。timeline/receipt-slow-component-red、green 为 4 项失败至 239 项通过，receipt-slow-host-report-green.log 为 6 组模拟，含 A→B→A。类型检查通过。
- fd44682b。验收页中战报只在切换运行或语言时获取。旧构建 browser/gates-40-report-red 显示审批和证据各读两次，战报只读一次。gates-40-stale-zh 截图同时显示改动已合并和战报等待验收。39-report-approval-red.txt 3 项失败。改为跟随已核验的状态或新增失败检查更新，忽略旧读。40-report-approval-green.txt 6 文件 391 项、40-report-tsc.txt、40-report-approval-build.txt 均通过。timeline/report-captured-host-green.log 5 组通过。
- 临时库写入实际门禁记录，模拟审批完成，读取项目实际生成的中英文战报。browser/gates-40-zh、fail-en、late-zh、offline-en 均为审批、证据、战报各两次，分别看到已完成、待验收、慢回应未覆盖、503 后旧文不可打开。没有真实项目合并。3759b5f1 独立验证树前端整套 251 文件 4287 项通过，40-frontend-3759b5f1.txt。后续 b8294955 未在该次前端整套内。已自测，待用户验收。

## 20261226-085011-audit-draft-reset

- 2026-12-26 08:50 UTC。证据与回退同 20261226-084919-audit-action-handoff。草稿组补验在 drafts 子目录，只操作模拟页面与临时会话。
- 9e055c8c、57625722。手动修改、清空、父运行快照和新回复可能在保存队列中互相覆盖。按原编辑来源保留可恢复字段，普通直接编辑与恢复时共用取稿规则，沿用原服务端补丁。初测两组各 6、5 个失败，前者 7 个新增回归，后者 6 个。依次验证阶段性保存、显式空值、缺失字段和最新正文，seedAll.config.mjs 完整 App 组合 42 项、类型检查通过。
- 69dc0126。用户确认新建会话后，在等待旧保存或重置响应期间切成手机布局，会多出旧的恢复候选，甚至未发出重置。fullResize.config.mjs 10 项有 4 项失败。点击即保留发起页面至结果确认，按字段、工作区和原候选清理，保留后来改动。fullResize2、fullRestartGuard、fullResetSave2 共 10、8、9 项通过，resetBusyOnly 反向对照仍复现等待旧保存的问题。无实际后台业务请求。
- b8294955。恢复时只重新打开已保存的编辑器，不改另一窗口刚写入的正文。先试把空值作为候选会覆盖新稿，已弃用。replanBlankProtected2、replanBlankRetry2、seedAll 共 13、9、42 项通过，定向 52 项与类型检查通过。equalAmbiguous.py 以真实保存和加载确认，旧版的回复后自动带入和新版手动清空可留下相同数据。若只剩磁盘记录，无法还原用户当时的选择，保留既有读取规则。本次只在本地仍有明确编辑意图时区分。已自测，待用户验收。

## 20261226-085035-audit-archive-protection

- 2026-12-26 08:50 UTC。证据和回退同 20261226-084919-audit-action-handoff。归档只读保留原状态与待办，恢复后的操作仍需用户主动发起。证据在 timeline 子目录。
- 882661e0。PAUSED 状态带归档标记时仍显示任务和里程碑模型可编辑，也接收修改。读取和组件按归档状态刷新，写入事务再次核对。archive-model-store-red、green 的普通、归档、恢复新增事件从 2/2/2 变为 2/0/2。archive-model-api-green-guest 定向 6 项、组件 233、类型检查和 model-scope-second 同编号跨项目测试通过。
- 3759b5f1。已归档失败运行的恢复按钮仍能在解除归档后自动打开窗口。恢复入口服从已有禁用状态，归档清理打开意图。recovery-archive-red、reopen-red、green 的 3 组与组件 246 项、类型检查通过。保留失败详情和稍后操作。
- c5b1ecb5。旧签收页可将已归档运行写为异常样本，影响整条修订链。outlier 在已有写事务中拒绝为归档目标新增标记，保留读取已存在的回执。archive-outlier-api-red-guest、chain-red-guest 复现，首次检查发现解除归档仍是原暂停状态，已显式核实并另行继续。archive-outlier-api-green-2-guest 定向 2 项通过，根运行与修订子运行均不新增事件。已自测，待用户验收。

## 20261226-090014-audit-session-carry

- 2026-12-26 09:00 UTC，隔离分支 codex/audit-1226-ui。点清空并重新开始后，旧会话的带稿标记同时留在服务端和前端。先在 a14f15520c10-da0bfb66916c 复现存档残留，再用 Chrome 复现只修服务端时同页无法带入、刷新后可带入。c4a79806 只清当前会话标记，2268b110 同步清组件标记。遇到保存失败，标记随同一工作区待恢复的输入一起恢复，不单独弹出，重复带入不会覆盖手改内容。
- WSL2 两模块 65 项通过，fe150c2a3da1-5c0d08aa97e8。38ae45e5 前端五文件 299 项通过，类型检查、构建通过，仍有大块提示。外部证据目录 VibeBaton-audit-evidence-1226，41-session-reset、41-web-carry-38ae45e5、41-build-38ae45e5、browser/carry-41-*。中英 Chrome 同页、刷新、保存 503 后恢复、手改、回执晚到合计六组通过。测试夹具最初假设恢复前一定是聊天模式，且缩窄前一定已发送写入，改为定位恢复按钮并实测 PUT 发出后再缩窄。已保存内容不再提示恢复，未请求模型。
- 已自测，待用户验收。未改用户项目状态。回退依次撤销 2268b110、c4a79806。

## 20261226-090018-audit-db-open

- 2026-12-26 09:00 UTC。8d75219e 干净快照按项目入口 --standalone 运行成功，341 个模块，WSL2 337、Windows 16。4,998 通过，7 跳过，耗时 322.710 秒。公共 Git 目录 vibebaton-regression/wsl-runs/8d75219e1ed6-f2e07d0cb6d1/report.json，SHA256 932651242aa05a1712b0c13ec8d3888e28d46fde6872e2400402ae085651288c。此前失败的人工干预记录已覆盖。此回执不含后续提交，不作里程碑签收。
- 随后双连接复现，CLI/MCP 打开库时可阻塞于初始化的写事务。旧命令排队后会以新待办为准。38ae45e5 用同一个连接在初始化等待前记录当前运行的事件号，重试沿用第一次读取，显式编号及普通读取保持原路径。子分支六项先红后绿，另有 25 组临时对照。集成后 WSL2 五模块 143 项通过，38ae45e5d603-135d1ab17455。外部证据 41-standalone-8d75219e、41-integrated-38ae45e5、scheduler/schema_overlay.log。
- 体量检查仍失败，05f3d6cf 至 38ae45e5 生产 +940、测试 +3,235，合计 +4,175，见 41-size-38ae45e5。未调整预算。已自测，待用户验收，未合入主线或加载到运行服务。回退可撤销 38ae45e5。

## 20261226-090915-audit-model-locale

- 2026-12-26 09:09 UTC，宿主持续审查。77ff6627 修复 RfcStep 刷新目录后把手选的渠道和思考强度换成另一项。手选失效时保留原值并禁用开始，可重新选择其他就绪项，或等原渠道恢复。未手选时沿用原预算推荐。用隔离 Chrome 和本地替身拦截整理请求，旧页面实测把手选 API high 改为 CLI xhigh。修复后五组通过，覆盖消失、未就绪、恢复、空列表及自动选。前两次定位用例误触首屏切换、插入已有完整文档，改为等模型就绪后替换全文。证据 browser/format-42-removed-red3、format-42-green-*。
- 651e524d 修复首次战报读取中切语言要等旧请求完成，旧失败吞掉新读取。三项组件和两项浏览器先红，后验证旧成功、旧失败、先后两种返回顺序、当前错误重试均通过，复制仅命中当前语言。证据 browser/first-report-42-* 与 42-report-first-red。中英文临时页面只使用测试剪贴板。
- 42-report-format 四文件 129 项、类型检查、42-build-6d89b103 构建通过，保留已有大包提示。已自测，待用户验收。可分别撤销相应提交，未部署、未访问真实模型。

## 20261226-090924-audit-diagnosis-cancel

- 2026-12-26 09:09 UTC。f2d530f4 让诊断受理、跳过和预占复用归档校验，保留已派发的结果与结算。追问在归档、额度通过后写已生成的提示词。曾验证先记调用再落盘会因写入失败多记一次，改由同一事务保证错误回滚。HTTP 临时环境归档后诊断与追问 409，选模型期间归档不再开始，受理后失效按 diagnosis_stale 收尾。五项先红后绿，集成 8 模块 178 项通过。证据 timeline/archive-diagnosis-*、archive-prompt-failure-* 及 f2d530f47ada-4e00f27b4154。
- 6d89b103 修复执行器取消后锁已释放但运行和任务仍挂在进行中。等子任务清理后按同一执行令牌复用异常退出恢复路径，保留暂停、待办、终态及停止意图。规划与两次取消先在 421dbaa60b9a-1290635ca696 失败，集成双取消单例 6d89b103d22f-34d6fda082e7 通过，5 模块 196 项通过，6d89b103d22f-d945fa82708b。临时仓库模拟普通和无人值守运行从暂停人工继续至 READY_FOR_FINAL_GATE。证据 scheduler/cancel_details_barrier.log、cancel_terminal_actual.log、engine_cancel_resume.log。
- 普通未标记运行中断后旧计量保留一次调用，无完成回执，见 scheduler/legacy_cancellation.log。本轮遵循 P33 既有计量边界，未对旧运行启用新规则。带标记的 HTTP 取消窗口另查。已自测，待用户验收。回退按影响分别撤销上述提交，无真实进程干预。

## 20261226-092841-audit-rfc-original

- 2026-12-26 09:28 UTC，持续审查。f0cc6a70 同一轮聊天与粘贴往返保留整理预览、原稿和在途请求，隐藏时移除控件，重置或换父运行清理。2c272a52 用正文、工作区、语言、验收命令使旧剪贴板失败回执及手动复制内容过期。06328bc3 在进入恢复确认时终止先前文件读取的回填，取消不复活它。
- 真实 Chrome 运行打包页面，HTTP 使用临时项目、模型及剪贴板替身。browser/undo-43-red 复现采用后切聊天再回编辑器无法找回原文。undo-43-switch、carry、during 三组确认恢复后的编辑器和存档均与原文一致。hint-43-red 复现验收命令晚到后仍显示旧提示词，review-43-pending、shown 均丢弃旧内容，下一次手动复制能看到新命令。undo-drop-43-red2 复现取消恢复后慢文件覆盖手改。review-43-after、dialog 均保持手稿，后续主动导入成功。首次测试脚本重名变量已修正。
- 前端独立全量 8e88867d 251 文件、4,323 项通过，含前两处。后续 43-catalog-green 六文件、245 项及类型检查、43-build-9d64fb45 构建通过，仍有大包提示。窄屏卸载下的原稿保留另查。已自测，待用户验收。回退按相反顺序撤销相关提交。

## 20261226-092846-audit-effort-options

- 2026-12-26 09:28 UTC。原 L0 思考强度从 high+fast 只能改成普通 xhigh，速度选项丢失。8d1d3c6b 复用目录上的渠道能力，仅在原选择已有且该模型渠道仍支持时列出同速度选项，保留普通档位可选。9d64fb45 在首读和设置刷新时等待思考强度目录读完，避免把内置临时档位写进新配置。目录失败后仍沿用已有的可用选项。
- 43-fast-red 两项失败及两项对照，43-effort-format-tests 六文件 168 项通过。browser/effort-43-red 实测原先只可存 xhigh，修后 fast、normal、unsupported 三组检查会话持久化和刷新。effort-43-pending-red 复现新目录只提供 high 和 xhigh 时仍可存 low。43-catalog-red 三条失败，修复后六文件 245 项通过，review-43-fast 证实等待期间不能保存旧档、收到有效目录后可保存 xhigh+fast。未使用真实模型额度。
- 已自测，待用户验收。回退点分别为 8d1d3c6b 与 9d64fb45 的父提交，未加载到实际服务。

## 20261226-092913-audit-diagnosis-turn

- 2026-12-26 09:29 UTC。8e88867d 按来源、报告和轮次处理追问，避免历史读取与发送回执重叠时重复显示、清空或串入新报告。临时 Chrome 两次发送相同提问，中文与英文实测历史先到或延后均只呈现两问两答，重开无重新提交。最初临时事件用错了动作字段 type，改为实际的 kind 后复验，证据 browser/diagnosis-chat-43-trial、delay。18ae3b03 按字节分隔 JSONL 记录，保留 Unicode 分隔符，遇损坏行仍读其他记录并避免重用轮次。子工作树 4 条先红，25 项通过，见 timeline/chat-boundary-*、chat-half-*。
- 8f063cc1 在受理事务内校验状态、失败轮次并分配诊断序号，防止自动和人工同时占用一个报告。子分支 6 条先红后绿，24 轮并发对照通过。宿主集成复查又发现两处。无可用模型时跳过路径也写 recovery_accepted，16047e964761-9ac1c2d03cd9 先红，58d8a12d 仅让 STARTED 使用恢复受理，跳过原因独立保留。手选模型及等待进入手动诊断时仍可能复用后一次失败，89017fe96bda-e71ae96ebcfc 两项失败，4cdaf25f 提前绑定失败轮次，变化返回 DIAGNOSIS_STALE。
- WSL2 4 模块 136 项及 5 模块 142 项通过，964cfabdfc03-d4955155191f、46009f9b77af-2323085b9128。回退 8f063cc1 前需先撤销 4cdaf25f，回退诊断受理接口时同步核对 58d8a12d。已自测，待用户验收。未向实际运行提交任何追问。

## 20261226-092929-audit-http-delivery

- 2026-12-26 09:29 UTC。72c63a90 修复极大费率或整数溢出时在 JSON 写入无穷值或抛错。6d73bca7 与 2eaf3e26 覆盖带计量标记的 HTTP 传输已返回、等待协程尚未读取时发生外部取消或本身超时，复用协议解析器，仅带回有效数字，保留取消或超时结论。不等待迟到结果、不发第二次请求、普通运行维持原路径。
- WSL2 计量/定价/诊断 9 模块 281 项通过，6d73bca73475-0fbf99c97aff。后补超时竞争 6 处先红，7336c6cd137a-0b4f85797b32 11 项通过。scheduler/price_edge_green.log、provider_overflow_green.log、cancel_http_*、timeout_delivered_green.log、timeout_error_controls.log 均采用本地替身，覆盖已报零、未知、未送达、三类协议、JSON 严格序列化。可依次撤销 2eaf3e26、6d73bca7、72c63a90。
- 已自测，待用户验收。快照 18ae3b03 在独立验证树启动 --standalone，证据目录 18ae3b03a2fe-2d9e4f5f6faa，结果待补。体量 44-size-18ae3b03 仍超限，较 05f3d6cf 合计 +5,021，生产 +1,162、测试 +3,859，未调整预算。

## 20261226-093741-audit-viewport

- 2026-12-26 09:37 UTC。独立树 codex/audit-1226-ui。18ae3b03 的 --standalone 在 325.629 秒内跑完 341 个模块。WSL2 主跑 337 个，Windows 专项和补验 16 个。合并 5,021 通过、7 跳过，两个平台均无失败、波动或漏跑。跳过涉及隔离树没有真实运行库、模型目录数据及未启用 Docker。回执 18ae3b03a2fe-2d9e4f5f6faa/report.json，SHA256 b66841fcbd7ddcf0f6a62fc45c273679e618dc15823e47887b2ff7705509b048。独立全量不签收里程碑，也不含后续提交。
- 3ea19518 沿用蓝图编辑器生命周期，将整理中的请求、预览和已采用前原稿留到用户返回宽屏。隐藏时暂停新检查，同一草稿的推荐只发一次，显式重试或更换来源可重发。保留编辑器不会占用发车忙状态，无新增存储字段。
- 临时 Chrome 实测 1280→470→1280。修前丢失恢复入口，修后三种时序均恢复原文并写回临时会话，每次恰好一次替身整理，见 browser/resize-format-44-{red,adopt,preview,during}。前端 7 文件 422 项通过，typecheck 和 build 通过，有原有分包体积提示。首批 4 文件 279 项，其余按实际 .test.ts 文件名补验 143 项，见 44-target*、44-build*、44-typecheck*。
- 已自测，待用户验收。仅隔离构建与临时服务，可撤销 3ea19518。

## 20261226-093800-audit-replay-queue

- 2026-12-26 09:38 UTC。018ecc20 让新式待办的幂等回执在内部保存原决策号，CLI 重发 redo/abort 时不再读取已经为空或已被替换的第一张卡。启动事务只接受原卡，缺身份的旧回执只能重放已有结果。外部响应形状不变。三项先红，WSL2 子树 21 项通过。见 scheduler/keyed_redo_green.log、keyed_replay_controls.log。普通无编号批准与旧库无卡仍在复核。
- 9844801e 修复包含 18 条门禁回执的 225,154 字节合法诊断被预览上限截断而不能追问。仅完整读取结果文件时使用 2 MiB，拒绝截断和有明确归属冲突的结果，保留仅有匹配 target 的旧记录。timeline/saved-diagnosis-*、diagnosis-result-* 覆盖上限和超出一字节等场景。两项合并后 WSL2 8 模块 196 项通过，9844801e8d16-6fb02736734a。
- 7180d16c 在追问等待前一轮结束后，核对新取事实的运行状态、失败轮次和报告归属。Windows 双线程临时仓库实测，运行重试后正在执行或再次失败，修前第二问均调用模型替身，修后均以 diagnosis_stale 返回。第一问正常结算，未重试时两问按序保存。见 44-queued-chat-{red,green}.txt。WSL2 单例 ee88440a0c58-15763a69f06d 先红，修后 3 模块 134 项通过，e83089c21e9e-c0cb03a2e235。
- 已自测，待用户验收。未发送真实审批、运行或模型请求。可按 7180d16c、9844801e、018ecc20 逆序撤销。

## 20261226-093922-audit-lessons

- 2026-12-26 09:39 UTC。先检索 HTTP-008、ENG-005、ENG-011、DATA-005、UI-013，已有条目未覆盖已交付费用和异步中断的交错、原审批身份绑定或重试前后两次 FAILED。按对应复现记录新增 HTTP-009、ENG-012、ENG-013。
- docs/ENGINEERING_LESSONS.md 为正文。依次执行 python scripts/search_lessons.py --build、--check，自动生成并核对 97 条，按 ID 回读三条，失败轮次检索首条命中 ENG-013。WSL2 test_search_lessons 9 项通过，5da74a1cb827-55529c049450。已自测，待用户验收。若撤销正文需重建索引。

## 20261226-095121-audit-blueprint-revisit

- 2026-12-26 09:51 UTC。ffdbac18 让临时查看其他运行与窄屏切换共用蓝图编辑器保留条件。Chrome 历史页往返修前丢失原稿，修后已采用、未采用和等待回复都可恢复原文。后两种额外切窄屏再回宽屏，历史选择与焦点不变。证据 browser/history-format-45-{red2,adopt,preview,during}。初次夹具误设空白会话，未出现入口开关，已换成含对话的场景。
- 45-frontend-ffdbac18 仅 liveRunPanelInventory 的原变量名匹配失败。bd57a1e0 在同一断言内同步名称，保留启动栏、挂载和隐藏条件。相关 42 项通过，固定该提交重跑前端全量 251 文件 4,335 项通过，83.44 秒，见 45-frontend-bd57a1e0。
- a844bb47 助手“带入蓝图”与编辑框共用输入条件。重置中、发车待恢复、工作区切换时不再写入并误报成功。助手按钮与蓝图联动先有 5 组误写，组件 17 组通过。父层切换成功和失败分别核对后续输入归属，见 drafts/assistantPanelClick*、switchPanel*。集成 45-target-integration-44139fa0 共 8 文件 255 项通过。
- 已自测，待用户验收。均为隔离界面或组件验证，未影响在用 Studio。按需逆序撤销 a844bb47、bd57a1e0、ffdbac18。

## 20261226-095136-audit-diagnosis-refresh

- 2026-12-26 09:51 UTC。e3c44894 在自动诊断读取 RFC 语言前捕获失败轮次。413c8c5289f0-d268b1555c51 复现旧请求抢占重试后的自动诊断。修后无论仍在运行或已再次失败，旧请求不计入新轮次，新故障仍能单独诊断一次。WSL2 4 模块 202 项通过，89c671fca841-dcb924b99653。
- 2c19331f 让“重新诊断”在已受理后的首次重读期间保持禁用。两种冲突各补一次 GET，读取失败可手动刷新，旧报告保留阅读。Chrome 模拟延迟，修前连点两次触发两次 POST，修后受理、读取失败、过期和进行中均只 POST 一次。见 browser/diag-start-45-red、diag-held-45-{accepted,offline,stale-settled,running}。初次脚本等待禁用控件变为可用才点击而超时，复测改用鼠标坐标并等展开按钮可见。
- 44139fa0 依据可用建议的目标选择摘要任务。先复现建议 T1、摘要 T0，随后 Chrome 中文超时与英文扩展范围均在摘要和确认时显示 T1、2 次、34 分 47 秒及对应退出码。只取消确认，未调用重试。见 timeline/diagnosis-target-*、browser/diag-target-45-{red,timeout,scope}。无建议或无效时保留原先首个失败任务。45-start-tsc、45-start-build 和 45-target-build 通过，有既有大分包提示。8 文件 255 项集成通过。
- 已自测，待用户验收。未调用真实服务商。逆序撤销 44139fa0、2c19331f、e3c44894。

## 20261226-095154-audit-implicit-approvals

- 2026-12-26 09:51 UTC。8e552ba4 为带幂等键的 CLI、MCP 无编号审批接入现有回执。新待办由原事务核对决策，旧库没有卡片时记录准确的作答事件。已答回放跳过新的探测，事务内再次核对，避免顺带答掉下一张卡。原有无键调用与手动暂停继续保持独立。
- 子树 39fbb1b79cb0-276cefb1199b 首次五组跨入口失败。b9307fcc72f3-894218c6919e 又发现新旧同键交接缺事件字段，修后 e908a218b71c-b5dbeeeb3031 共 42 项通过。scheduler/implicit_cross_3aee4d47.log 有 8 个起点、66 次回放，另见 implicit_key_races_green.log、implicit_old_controls.log。
- b8f9cef3e2eb-84c59f99f32f 曾在两张卡并发时失败。原测试固定让 A 启动，即使 B 才是最后一张，按 P10、P32 仅最后清空待办者能启动。555f7884 按 should_start_daemon 取实际最后一张，先验证另一张绝不启动，仍要求并发两份相同 PID 和仅一次启动。强制 A、B 两种顺序均通过，见 scheduler/scope_approval_order_{base,baseline_test_only,green}.log。
- WSL2 宿主 9 模块 146 项通过，8e552ba44a97-19b69a395b70。仅用临时库和启动替身，已自测，待用户验收。若回退 018ecc20 前的语义，同步撤销 8e552ba4 和 555f7884。

## 20261226-101104-audit-queued-resume

- 2026-12-26 10:11 UTC。3e7bb2f0、5526188c 修正等待执行器释放期间的人工继续。状态同为暂停时，若已有更新的拒绝、修改请求、暂停或另一份人工继续，旧请求不再消费当前暂停。引擎记账不拦截，用户重新发起仍可继续。覆盖 CLI、MCP、Web。
- WSL2 修前 1c86f77fedb7-36cc2d58ca0b 8 例失败，修后 c16269a4bd25-94cadc37da88 共 15 项通过。又在 622f64562f31-6d9699d934c3 复现两处重复继续，bdeb8ac5cd1f-e8347a25ea93 共 17 项通过。宿主 ecaa31a601ca-35cda6133991、ef5eb4af8ee1-e83e9bde1c39 分别通过 6 模块 80 项、4 模块 38 项。
- 临时 SQLite 双连接、线程和本地 HTTP 验证同时间戳 18 例，历史决定 24 例，交错取消和重复继续 21 例。普通和计量运行的计划调用均由 2 次降为 1 次。见 D:\Projects\VibeBaton-audit-evidence-1226\scheduler 下 resume_reject_threads_*、resume_reject_history_green、queued_resume_repeat_green、resume_cancel_engine_*。仅用启动和模型替身。已自测，待用户验收。回退按上述提交逆序。

## 20261226-101149-audit-epoch-read

- 2026-12-26 10:11 UTC。d7b8d0f8 在 db.failure_snapshot 中一次读取运行、任务、里程碑、事件和节点记录，释放 SQLite 连接后才读文件和组装结果。修前从另一个连接在读取任务、里程碑时分别重试再失败，能看到旧轮次拼上两个诊断和新轮次的次数。修后当前请求只见旧轮，下一次读取只见新轮。WSL2 679bca731d4c-be5d12f3a0d3 修前失败，70f2b20f7da8-e90b6aafdb7b 268 项通过。
- 首版回收失效执行器时一直持有写锁，46-snapshot-locks-{red,green}.txt 记录发现和复测。改为先提交回收再开读事务，同步写入可完成，只读库仍不回收。另见 46-diagnosis-snapshot-{red,final}.txt、44-queued-chat-snapshot.txt。最终 WSL2 52564e94530a-423b56965a0d 共 13 模块 312 项通过。
- ecaa31a6 区分没有调用、未上报耗时和实测 0 秒。V1 临时库未计量退出和中英文界面修前均显示 0 秒，修后摘要、弹窗和详情一致，混合记录保留 5.1 秒及未记录，正数低于 0.1 秒按毫秒显示。首个浏览器脚本误读路径列表，限定调用条目后复测。证据 timeline/diagnosis-exited-*、browser/diag-duration-45-red 和 diag-duration-45-call-{unknown,mixed,zero}。已自测，待用户验收。数据库格式未变，可分别撤回两项提交。

## 20261226-101150-audit-locked-blueprint

- 2026-12-26 10:11 UTC。ef5eb4af 修复待确认启动和重置时仍能通过清单、示例、建议和重试改变内容。正常等待回复时仍可起草下一条。修前两例失败，组合源码复测 15 项通过。见 drafts/lockedActual*、resetScenario*、lockedModels*。
- 4aadcb62 切换语言后只替换一次已知的清单开头，保留其余原文、空格、制表符和换行。手工输入与模板完全相同的前缀仍按模板处理。drafts/localeItems2* 覆盖 17 项与 70 种组合。首个 Chrome 脚本刷新重置了语言，改用实际切换控件后，中文浅色、英文深色及切回均通过，见 browser/blueprint-lang-46b-zh-light、-en-dark。已自测，待用户验收。仅模拟回复，无真实模型或发车。可按提交撤回。

## 20261226-101234-audit-receipt-order

- 2026-12-26 10:12 UTC。f7d44b74 让整组验证和最终回执按命令事件次序取值，保留未完整执行及全部历史。原先较早的通过会盖住较晚的失败或环境错误。WSL2 修前 2 项 3 处失败，修后 27 项通过，手动与后台路径另见 timeline/gate-timeline-*、gate-order-*-guest.log。
- 8a3d93c0 在普通检查退出码为 0 时也识别明确的失败标记、zero_tests 和带终端颜色的零测试输出。兼容缺少结果标记的旧普通回执，未放松整组验收。修前 3 例失败，修后 34 项、16 组补验及 4 组页面对照通过。见 timeline/gate-zero-*。
- 29a39f80 让签收摘要和证据表复用同一判断。Chrome 在 8a3d93c0 重现 B 失败和 A 通过使用同一命令时要求误列完成，见 browser/gate-matrix-46-red。新构建中不同目标仍有失败，同一目标重跑通过，最终失败、环境错误、零测试和再次通过均一致。见 browser/gate-matrix-47-{mixed,same}、47b-{failed,zero,environment,fixed}。第一次把含本地状态的目录当成候选，被现有检查拒绝，改用同一临时仓库交付提交的干净工作树。7 文件 491 项、类型检查与 9 组对照通过，见 timeline/signoff-gate-* 和 gate-summary-control-*。47-build-db90d686 通过，有既有大分包提示。
- 已自测，待用户验收。仅使用临时仓库、本地服务和合成回执，不改变批准条件，未点击批准。回退可按对应提交分别撤销。

## 20261226-101235-audit-retry-pause

- 2026-12-26 10:12 UTC。db90d686 只在内部携带原事务的重试事件号。自动继续前核对是否又暂停、拒绝、要求修改、已继续、已恢复执行器、又重试或已离开暂停状态，防止第二轮自动调用。无关记账仍正常重试。事件和 API 回执未变。WSL2 081ea0df23a6-1df5f7bbf995 3 例失败，2ac68cdfa06d-d764a71526a8 共 18 项通过，宿主 db90d686ecc3-30c3b1eb5c54 9 模块 258 项通过。scheduler/auto_resume_pause_controls.log 覆盖同时间戳 20 组，其中 8 组新的显式继续仅补调一次，auto_retry_admission_error.log 记录待办与异常对照。最初模拟限额事件字段不全，补齐后复核。已自测，待用户验收，可单独撤回 db90d686。
- 较早的干净提交 8a3d93c0 已完成独立全量，不含后续 29a39f80 和 db90d686。Python 341 模块，WSL2 337、Windows 16，5,034 项通过、7 项跳过，共 330.918 秒。两侧均无失败、波动或未派发模块，回执 8a3d93c0f578-486501732d49。前端 251 文件 4,360 项通过，类型检查及构建通过，有既有大分包提示。见 D:\Projects\VibeBaton-audit-evidence-1226 下 46-*-8a3d93c0.txt。
- 体量检查未通过。与 05f3d6cf 相比生产 +1,383 行，测试 +4,464 行，共 +5,847 行，预算为 0。保留预算和回归断言。独立全量不代替里程碑签收。本轮没有合入主线、发布或调用真实模型。

## 20261226-102449-audit-late-approvals

- 2026-12-26 10:24 UTC。6c4c1315 在 CLI、MCP 无编号答复中传递并在同一事务内核对指定审批版本。旧入口不传版本仍按原逻辑处理，历史幂等回执仍可重放。02729ed30ed4-3d7ebf29aae5 修前两处失败，3c2ac2986184-be6aba97d004 共 23 项通过，宿主 6c4c13152fb9-49b3d6490179 8 模块 83 项通过。另见 scheduler/approval_policy_{implicit,wait,edge,replays}_green.log 共 47 组。
- ab03b10c 复用原本用于重开问题的判定。任务被拒绝且仍在等待原轮复审、预算或未完成写入的决定时，缺少待办的单项批准不得让任务绕过重开。原先可能丢失复审候选或在错误的目录施工。保留新的明确继续、重新询问、拒绝和修改、正常旧等待及已成功答复的回放。111f5e552f4b-6a50b44fd5ae 3 红，8d85cddc7de9-a5a7ea36e728 共 22 项通过。scheduler/rejected_login_entries_green.log、rejected_cycle_after.log、declined_scope.log 共 22 组对照通过。
- 全部使用临时 Git、SQLite 和离线替身。首次证据脚本未关闭备份连接，Windows 拒绝移除临时目录，自动审批拒绝手动清理，合成数据保留在仓外 scheduler/tmpyg1zz046。后续脚本改为显式关闭并通过。已自测，待用户验收。可按上述提交逆序撤回。

## 20261226-102450-audit-diagnosis-thread

- 2026-12-26 10:24 UTC。27b9bd25 在手动诊断和恢复共用的派发边界处理线程创建失败。同一诊断号写一次失败事件并沿用 interrupted，保留 HTTP 错误，避免没有工作线程却显示运行中直至 4 小时超时。
- 47-diagnosis-admission-red2.txt 记录本机临时 HTTP 服务中两个入口各两种异常，修前下一次手动诊断均返回 409。首次探针缺少 locale 得到 400，按契约补齐后复现。WSL2 0ba73bca67fa-4b8bfca7a23d 复现，657d28aa8588-d48d733b1258 三模块 97 项通过。47-diagnosis-admission-green.txt 四种异常均为一条开始和一条中断，未启动模型或执行器，手动重试 202 并由替身完成。恢复界面按已有规则建议人工处理。已自测，待用户验收。可撤回该提交。

## 20261226-102623-audit-signoff-refresh

- 2026-12-26 10:26 UTC。103f66b2 按来源、运行和语言保留翻译，遇到同组进行中的请求，等回复后只补缺少的原文。a3e5b8b8 仅展示当前请求对象的通俗说明，旧请求无论完成或失败均不能改写新内容。分别先红 5 项及 2 项，随后 5 文件 397 项、400 项通过，见 timeline/signoff-trans-*、signoff-plain-*。
- Chrome 桌面设置实际切换中英文并控制本地回复次序。browser/signoff-lang-47-red* 复现切回丢译文、迟到翻译和旧解释覆盖。47-late、latefail、plain、plainfail 各自通过。首次切回时，设置存储路径异步加载使点击位置变化，改为等页面稳定，47b-switch-zh 和 47b-switch-en 均通过。均使用模拟翻译。
- c42e02c5 让摘要和文件数使用完整任务事件与实时路径的并集。Git 差异另用实际比较结果。原先 202 条事件中能漏掉全部早期文件。6 文件 446 项、8 组数据通过，见 timeline/signoff-files-*、signoff-kpi-*。browser/long-files-48 在两次变更中间插入 201 条进度，Chrome 摘要与顶部都显示 3 个不同路径，早期记录和 Git 改动可见。
- 独立观察留给后续。组件不卸载、同 run-42 切换来源，Beta 读取中时计数和文件区正确，但证据表暂留 Alpha.ts。timeline/signoff-files-source-audit.log 记录 3 绿 1 红。真实工作区通常重挂载，真实界面是否可达未核实。按用户停审要求未扩到 EvidenceMatrix。以上修复已自测，待用户验收。撤销翻译相关提交需先撤 a3e5b8b8。

## 20261226-102624-audit-start-receipts

- 2026-12-26 10:26 UTC。c4db59a2 在准备启动的保存失败后只读回查。明确未保存时可以继续编辑，同一准备记录或已派发超时只准同一请求重放。无法核对时保留草稿并提供重新核对。初版提前关确认框让末次保存期间可以编辑，已保持原有锁定到保存完成。宿主合成源码 18 项和 64 项通过。
- cedc7598 拦截编辑正文与保存请求不符、其他窗口的新启动标记及未完成保存回执中出现的冲突。保留复制、换行和首尾空白兼容及旧对话重放。合成源码 71 项、drafts/conflictPaths 11 组通过。未给服务端新增条件写，最后一次回查后另一窗口再写入仍可能冲突。
- 本地 Chrome 的首轮脚本未进入草稿准备页，第二轮夹具未确认阵容，补齐准备动作和测试阵容后复测。browser/launch-prepare-48a-{test,saved,unreadable,timeout} 覆盖未落盘、已落盘丢回执、读失败再核对、启动响应不明。确认刷新后分别只会发新稿或重放原编号。browser/launch-dual-48 模拟第二窗口写入不同正文，保留 B，显示冲突，页面 0 次写入、0 次启动。所有启动 POST 都被本地替身截获。已自测，待用户验收。回退先撤 cedc7598 再撤 c4db59a2。

## 20261226-102704-audit-stop

- 2026-12-26 10:27 UTC。用户要求收完在修项即停，交由其他 AI 接手。三路在修任务已停止，独立工作树干净，全部已完成修复都汇入 D:\Projects\VibeBaton-wt-audit-1226-ui 的 codex/audit-1226-ui。最后一个代码提交 cedc7598。主工作区 main 为 05f3d6cf，未动原有 .baton/baton.toml、交接文件和 research_notes。未发布、推送或重启实际服务，未发起自举施工或消耗真实模型额度。
- 收尾验证使用独立干净快照 c42e02c5，WSL2 12 模块 242 项通过，无失败、波动或未派发，回执 c42e02c50118-d70b7582dc69。其后 cedc7598 只改前端，9 文件 618 项通过，类型检查、构建、git diff --check 和工程经验索引 97 条核对通过。有既有大分包提示。见 D:\Projects\VibeBaton-audit-evidence-1226 下 48-close-python-c42e02c5.txt、48-{frontend,tsc,build}-cedc7598.txt 及 browser。最近独立全量为 8a3d93c0，后续修复只做定向验证；无里程碑签收。
- 48-size-cedc7598.txt 未通过。相对 05f3d6cf，生产净增 1,535 行，测试净增 4,766 行，共 6,301 行，预算 0。未改阈值。接手先核对当前分支和日志，再复核上两条记录中的跨来源显示和多窗口写入边界。保留主工作区与旧分支。代码可从实际提交按依赖逆序撤回。已自测，待用户验收。

## 20261226-111800-audit-round2-fixes-and-full-regression

- 2026-12-26 11:18 UTC。接手 `codex/audit-1226-ui` 持续对抗性审查与修复（全部在互斥独立工作树复现、修复、验证后由宿主复核集成，未触碰主工作区 `main=05f3d6cf`，未推送/部署/启真实模型）。
- 优先遗留与用户批复方案落地：
  - `b30a5d07`：核实主应用切换工作区通常因 `liveSnapshot` 置空重挂载，但在同 `runId` 切换 `evidenceLoader` 的组件复用边界下 `EvidenceMatrix.tsx` 缺少 `loader` 归属校验导致旧文件短暂残留；仅改 `EvidenceMatrix.tsx`（+6/-6），补齐 pending/失败/迟到回执/同源刷新回归。
  - `bd587ff5` + `4f964457` + `c14c0f6b`：在真实 HTTP 服务稳定复现 3 类双窗口 TOCTOU 并发覆盖/错发后，经用户批准落地服务端单调版本号 `revision` + `PUT /api/guided/session` `expected_revision` 乐观锁 CAS（`409 SESSION_CONFLICT` 保留本地正文、不覆盖服务端、不自动发车）与单次原子冻结（`web_server.py` 仅净增 +10 行）；并由全量回归顺带抓出并修复 `useGuidedSession.ts` 准备阶段明确 `403 REMOTE_LAUNCH_DISABLED` 被 `checkLaunchSave` 吞掉的问题（`4f964457`）及 5 处 `session_revision` 测试契约（`c14c0f6b`）。
  - `2b521f69`：按用户批准的体量预算选项 A，收口 `web/src/testSupport/` 公共测试辅助与诊断/签收夹具（36 个测试文件净减 -204 行，零生产改动，11 核心文件 709→709 零删断言，33 文件 1,490 项全绿）。
- 新发现真实缺陷修复（三波独立对抗审查）：
  - `985cfd75` + `c14c0f6b`：`db.py` 抽取 `_check_separation_choice` 补齐 `_consume_decision_in_conn` 对评审职责分离（`ERROR_UNSATISFIABLE`）的守卫，并在 `cli.py` 将所有评审分离单卡路由至 `resolve_decision`，封堵 MCP `baton_resolve`、HTTP 传统 `/resolve` 与 CLI `--decision reject` 绕过强制选择的漏洞。
  - `43802ed2`：`GET /api/briefing?run_id=...` 前后端补齐 `expected_workspace` 绑定（`web_server.py` + `web/src/api/client.ts`），防止跨项目同名 `run_id` 切换工作区后串读另一项目的 `scope_deferrals`。
  - `7f643752`：`_rollback_lineage` 在 SQLite `BEGIN IMMEDIATE` 写事务内复核 `archived_at IS NULL`，阻止跨进程并发归档后仍回退 Git 基准分支并将已归档运行改回 `PAUSED`。
  - `3560e2ba`：将 `_put_opencode_settings` 与 `_post_workspace_stash_restore` 加入 `_LOCAL_DESKTOP_ONLY_HANDLERS`，封堵配对远端设备覆盖/清空宿主 `OPENCODE_API_KEY` 或恢复/删除本地 `git stash` 的安全漏洞。
  - `448b24a8`：`git_ops.py` 为 Windows 大小写不敏感文件系统引入平台感知 `_preset_key`/`_preset_keys` 并在 `restore_modified_preset_files` 同步清理索引大小写变体，防止 `copy_files` 敏感本地配置被静默提交/误删及 `shared_dirs` 联接被误报逃逸。
- 整体验证回执：
  - Python 双平台独立全量（`448b24a8`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：341 模块（337 WSL2 + 17 Windows，含 `test_worktree_presets.py` Windows 14 项），**5,052 passed, 0 failed, 7 skipped**（341.7s），回执 `448b24a81ec8-bee2cf387d29`，`report.json` SHA256 `4fe5d265de09a58beeff42d24de57a20923b39453562d0eb5118ecd039e2102d`。
  - 前端全量（`4f964457`，其后 `c14c0f6b`/`448b24a8` 无前端改动）：**251/251 文件、4,402/4,402 项通过**，`tsc --noEmit` 0 错误，`npm run build` 成功（9.58s）。
  - 工程经验索引 `python scripts/search_lessons.py --check` 97 条通过；体量单项红线（`web_server.py`、`engine.py` ≤ 200 行，无新增超 1,500 行生产文件）全绿，总净增因 60+ 项缺陷加固仍超出默认 0 行预算（已获用户批复按专项口径推进）。全部改动仅在隔离分支 `codex/audit-1226-ui`，已自测，待用户验收。

## 20261226-114100-audit-wave4-5-fixes-and-full-regression

- 2026-12-26 11:41 UTC。第四、五波只读对抗审查及独立工作树修复全部复核集成至 `codex/audit-1226-ui`（最新代码提交 `9366c4ff`，未触碰主工作区 `main=05f3d6cf`）：
  - `d09b79dd`：`model_catalog.py` 加固 `_read_catalog_entries` / `_read_catalog_cache`，拒绝布尔时间戳、防字符串 `providers` 被按字符拆分、对非法 `rank` 与任意反序列化异常安全降级为空缓存，确保损坏缓存不再导致读取与 `sync_model_catalog(force=True)` 永久崩溃无法自愈（2 模块 46 项通过）。
  - `bf8015f1`：`mcp_server.py` 抽取共享 `_resolve_allowed_preset_path` 与 `_load_graph_path`，让 `baton_validate_graph` 与 `baton_list_presets` 一致执行仓库/预设目录边界校验、相对路径按 `default_repo` 解析及符号链接/重解析点拦截（4 模块 80 项通过）。
  - `9366c4ff`：`cli.py` 在 `cmd_resolve` 的 `PAUSED` 恢复与 `record_human_decision` 入口捕获 `RunTerminalError`/`ActiveRunError`（同时严格保留 `WAITING_HUMAN` 执行器锁 `ActiveRunError` 与精确路径审批 `ValueError` 原有契约），并修复 `baton status --run-id <不存在ID>` 静默返回 0 / `--json` 输出非 JSON 文本的问题（12 模块 218 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`9366c4ff`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：342 模块（338 WSL2 + 17 Windows），**5,063 passed, 0 failed, 7 skipped**（340.1s），回执 `9366c4ff9145-fb4b2300fb1f`，`report.json` SHA256 `f460f1f6899bfa0441630bcf418e5cc49b39a56622b65d34cc5706f0c593d89a`。
  - 前端全量自 `4f964457` 后无前端文件改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）。已自测，待用户验收。

## 20261226-115600-audit-wave6-responses-sse-and-full-regression

- 2026-12-26 11:56 UTC。第六波只读对抗审查在配置/TOML 写回、`http_provider`、`cli_runner`、设置中心与工作流实验室未发现实锤缺陷，确认并修复 1 项协议级真实缺陷：
  - `8c517e7f`：`openai_responses.py` 在 `read_responses_stream` 显式处理 `response.failed`（提取嵌套 `response.error`）与平铺 `error` 事件，抛出 `TransportError`/`ContextTooLongError`（避免吞错导致截断正文误判完成或阻塞助手自动压缩），并将 `response.incomplete` 的 `max_output_tokens` 映射为 `"length"`；同步在非流式 `read_responses_completion` 与 `parse_responses_completion_for_http` 补齐 `status == "failed"` 拒绝校验（7 模块 230 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`8c517e7f`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：343 模块（339 WSL2 + 17 Windows），**5,073 passed, 0 failed, 7 skipped**（336.6s），回执 `8c517e7f430d-4a89ab5b98f1`，`report.json` SHA256 `f2e3ecc60b3fe58e25c2f2947dbce8011edeb6232d8ce5f25c6ed245b71e3a87`。
  - 前端全量自 `4f964457` 后无前端改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）。已自测，待用户验收。

## 20261226-121400-audit-wave7-panel-planlint-and-full-regression

- 2026-12-26 12:14 UTC。第七波边缘模块只读对抗审查（`pricing`、`panel_ranking`、`panel_isolation`、`promote_seed`、`run_wsl_regression` 均未发现实锤缺陷），确认并修复 2 项真实缺陷：
  - `141da949`：`plan_lint.py` 将 `_paths_overlap` 中的 `PureWindowsPath(...).as_posix()` 规范化提前至相等判断与 glob 匹配之前（生产代码 +7/-7 零净增），修复反斜杠、尾斜杠、`./` 前缀等等价路径及等价 glob 漏报 `parallel_overlap` 的问题（6 模块 43 项通过）。
  - `195030a8`：`panel.py` 将按最新 `failure_retried` 截断 `current = events[retry + 1:]` 的逻辑提升到 `if tracked:` 之前（生产代码净减 -3 行），修复开启 `cross_review` 的会诊失败重试后永久重放旧 `ok=False` 记录导致 0 次调用死循环的问题，同时完整保留无重试同轮续跑的断点复用（14 模块 275 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`195030a8`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：343 模块（339 WSL2 + 17 Windows），**5,078 passed, 0 failed, 7 skipped**（342.9s），回执 `195030a88007-4fdd74b716b4`，`report.json` SHA256 `49e4ecad4c3617da1d077b08433dd45af42fec96bccfd083669140249dc5072b`。
  - 前端全量自 `4f964457` 后无前端改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）。已自测，待用户验收。

## 20261226-124300-audit-wave8-security-engine-gates-and-full-regression

- 2026-12-26 12:43 UTC。第八波三路深水区对抗审查（前端深层运行时 C 路确认 0 个高价值缺陷），在远端安全与引擎/门禁/Git 并发方向确认并修复 6 项真实缺陷（全部在互斥独立工作树先复现再修复并由宿主复核集成）：
  - `d08f78c0`（`web_server.py` 仅净增 +10 行）：三处远端安全加固——`/api/runs/stream` 每次唤醒前通过 `_stream_access_revoked()` 重检会话吊销/过期、明文 LAN 开关及反代关闭远端状态并立即断流；`_transport_allowed()` 移除对客户端可控 `Host` 头的 Tailscale 信任，封堵明文 LAN 伪造 `Host: *.ts.net`/`100.64.x.x` 绕过；`_effective_client_ip()` 改取多头拼接后最右端合法 IP，封堵本地反代场景轮换 XFF 绕过配对限速（3 模块 148 项通过）。
  - `9528c284`：`gates.py` `_drain_gate_stream` 改用有界 `deque` 保留尾部 `MAX_CAPTURE_BYTES` 并剥离截断边界的 UTF-8 前导续字节，防止超长输出截断 `VB-REGRESSION <sha256>` 误拒里程碑全量回归并保留尾部错误摘要（8 模块含 Windows 补验共 105 项通过）。
  - `d806945a`：`engine.py` `_merge_with_conflict_resolution` 与 `git_ops.py` `merge_branch_with_resolver` 接入线程安全取消信号与在途协程跟踪，暂停/取消时立即向冲突解决与门禁协程注入 `CancelledError` 并等清理完成后中止合并，阻止长期占锁卡死与越权推进目标分支（7 模块 66 项通过）。
  - `5e6798ea`：`engine_review.py` 按三类分支生命周期（合入落库后清理、持久化引用中保留、无引用失败时回收）清理 `refs/heads/baton/recheck/<sha>` 临时分支，保持 `engine_review.py` 在 1,499 行上限内（34 个 `test_repair*` 模块 745 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`5e6798ea`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：343 模块（339 WSL2 + 17 Windows，含 Windows `test_gates` 15 项与 `test_conflict_resolver_engine` 7 项），**5,089 passed, 0 failed, 7 skipped**（342.9s），回执 `5e6798ead8b2-e1afa10b8a34`，`report.json` SHA256 `6bc20df479bdc79813aee3d66b4646239f6d48bf4e901ef1eacc3330aa2968e6`。
  - 前端全量自 `4f964457` 后无前端改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）；全部单文件体量红线通过。已自测，待用户验收。

## 20261226-130300-audit-wave9-assistant-shutdown-hotreload-cooldown-and-full-regression

- 2026-12-26 13:03 UTC。第九波两路对抗审查确认并修复 5 项真实缺陷（全部在互斥独立工作树先复现再修复并由宿主复核集成）：
  - `949473a6`：`assistant_telemetry.py` 与 `web_assistant.py` 统一将账本读路径（`summarize_provider_usage`、`summarize_usage`）纳入 `_usage_lock`，并为 `UsageLedger.append()` 轮转 `replace` 增加 Windows `PermissionError(winerror 5/32)` 短退避重试与安全降级追加（WSL2 4 模块 35 项 + Windows 7 项全绿）。
  - `c0dff3b3`：`assistant_memory.py` 与 `assistant_export.py` 隔离损坏的 `.jsonl` 单行/单文件，支持损坏 `memory.json` 下 `clear()` / `add_item()`（含 `save_memory` 卡片确认）一键自愈，`build_export` 按需读取并降级避免无关损坏阻断导出（12 模块 127 项全绿）。
  - `f1ac6ab3`：`config.py` `HotReloadConfig.reload()` 捕获 `(KeyError, TypeError, AttributeError)`，运行中编辑产生缺键/类型错误的 `baton.toml` 时保留旧配置并按 `_failed_mtime_ns` 去重告警而非打崩引擎（`+1/-1` 零净增，6 模块 68 项全绿）。
  - `ba4c5c9c`（`web_server.py` 仅净增 +9 行）：活跃后台终审批准期间阻止断开自动退出（`_should_auto_exit_on_disconnect`）与 Studio 重启（`_post_studio_restart` 返回 `409 RUN_BUSY`），并在 `VibeBatonWebServer.shutdown()` 调用 `join_background_approvals(timeout=30.0)` 防止强杀跳过 stash 恢复与锁清理（4 模块 148 项全绿）。
  - `bfcc0126`（`engine.py` 仅净增 +7 行）：`_reassigned_ready_node_model` 与 `_dispatch_provider` 支持冷却睡眠期间热切换至同 provider 其他模型在冷却到期唤醒后立即生效，保留跨 provider 立即唤醒与 `review_call` 既有契约（6 模块 237 项全绿）。
- 整体验证回执：
  - Python 双平台独立全量（`bfcc0126`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：344 模块（340 WSL2 + 17 Windows），**5,106 passed, 0 failed, 7 skipped**（349.7s），回执 `bfcc01262a45-8d720c510144`，`report.json` SHA256 `1e7190d139159e3193a4a99d3df593aec43592b82ddc28fa64259180e5326dca`。
  - 前端全量自 `4f964457` 后无前端改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）；全部单文件体量红线通过（`web_server.py` +147 ≤ 200，`engine.py` +112 ≤ 200）。已自测，待用户验收。

## 20261226-131800-audit-wave10-report-gate-verdict-and-full-regression

- 2026-12-26 13:18 UTC。第十波深角只读对抗审查（`signoff_diff`、`briefing_cursors`、`web_server` 请求体与静态资源、`evidence`、`diagnosis` 均未发现实锤缺陷），确认并修复 1 项逻辑一致性缺陷：
  - `743f3cf2`：`evidence.py` 提取共享权威判定 `gate_receipt_passed(payload)`（含旧版无 `passed` 字段回执兼容），`report.py` 的 `derive_briefing` 与 `_scope_deferral_details` 改为调用该函数，不再把 `exit_code == 0` 但触发零测试、缺回归证明或带 `environment_error` 的失败门禁误判为通过或绑定为范围缺口销账凭证（11 模块 101 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`743f3cf2`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：344 模块（340 WSL2 + 17 Windows），**5,108 passed, 0 failed, 7 skipped**（349.0s），回执 `743f3cf26f33-ba9551f4bb55`，`report.json` SHA256 `268887fc74ca0d0fc0e947dd347447dee64d81eb8b51fb500caa6e599e5cee46`。
  - 前端全量自 `4f964457` 后无前端改动（251/251 文件、4,402/4,402 项通过，`typecheck` 0 错，`build` 通过）；全部单文件体量红线通过。已自测，待用户验收。

## 20261226-140300-audit-wave11-deep-fixes-and-full-regression

- 2026-12-26 14:03 UTC。第十一波三路深水区对抗审查（交叉验证排除 `append_policy_baseline` 有意设计契约）共确认并修复 7 项真实缺陷（全部在互斥独立工作树先复现再修复并由宿主复核集成）：
  - `bc3efd90`：`web/src/App.tsx` 为 `openRunLink` 与落点调度补齐 `authRequired` 守卫（未登录保留深链接 hash、不弹错不超时，登录后自动落点）；`web/src/components/inspector/GraphEditor.tsx` 为 `DoctorControl.runDoctor` 补齐 `requestSeqRef` 失效守卫，丢弃配置变更或卸载后迟到的探测结果/超时（4 文件 60 项通过 + 前端全量 251/251、4,406 项、`typecheck` 与 `build` 全绿）。
  - `7411c4b2`：`assistant_transport.py` `_CONTEXT_MARKERS` 补齐 Anthropic `"exceed context limit"` 及其常见变体，恢复上下文超限自动压缩重试（4 模块 73 项通过）。
  - `456a09b0`：`quota_parser.py` 拒绝 Go 零值及历史 ISO 时间戳（兼容 Windows `timestamp()` 异常），校验 `parsed > now`，并在 Codex `rate_limits` 存在已耗尽 `secondary` 周额度窗口时优先采用其未来 `resets_at`，阻止无限冷却死循环（5 模块 155 项 + Windows 补验通过）。
  - `fe08c6b4`：`cli_runner.py` 取消 `classify_failure` 对 `(review_startup or meter_cli)` 的限制（改为 `exit_code != 0 or bool(parsed.error)`），默认模式下 `exit_code == 0` 的结构化限流/欠费/鉴权错误不再被降级跳过分类，同时保持正常正文含错误关键词不被误判（5 模块 171 项通过）。
  - `eca70f8b`：`milestone_recovery.py` 新增 `_require_running_control(conn, run_id)` 并在 `run_pending()` 与 `_return()` 写事务内统一复核 `RUNNING`、未归档与无停止请求，防止并发暂停/停止/归档被覆盖回 `RUNNING`（5 模块 106 项通过）。
  - `d68e7a17`：`db.py` `interrupt_retry_for_takeover()` 改写 `failure_retried` 时同步将紧随的配对 `run_resumed` 改写为 `run_resume_interrupted`，消除撤回重试产生的幽灵 `run_control` 人工干预计数（10 模块 243 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`d68e7a17`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：344 模块（340 WSL2 + 17 Windows），**5,118 passed, 0 failed, 7 skipped**（352.8s），回执 `d68e7a17a5f7-edb2593bd2ce`，`report.json` SHA256 `c6e6e605205d2e8c1dd76ff4f472329445af9c1412b1dfb4479aaf9fed84ebe3`。
  - 前端全量（`bc3efd90`，其后无前端改动）：**251/251 文件、4,406/4,406 项通过**，`tsc --noEmit` 0 错，`vite build` 成功（9.10s）；全部单文件体量红线通过。已自测，待用户验收。

## 20261226-142300-audit-wave12-settings-diagnosis-rfc-restart-open-and-full-regression

- 2026-12-26 14:23 UTC。第十二波三路深水区对抗审查共确认并修复 6 项真实缺陷（全部在互斥独立工作树先复现再修复并由宿主复核集成）：
  - `502ecb3a`：`CredentialSettings.tsx` 为密钥探测补齐 per-key 代次与卸载守卫（清除/替换后丢弃旧探测结果）；`AssistantSettings.tsx` 拆分 `savingCount`/`probing` 并补齐 `writeSeqRef`/`probeSeqRef`，防止保存栏提前解锁探测、旧模型探测失败污染新模型或乱序写响应覆盖（27 个设置测试文件 256 项 + 前端全量 251/251、4,409 项、`typecheck` 与 `build` 全绿）。
  - `8dddcba9`：`rfc_checker.py` `_parse_document` 新增 ATX 标题层级追踪，避免 `## Constraints` / `## Acceptance Criteria` 下常见 `###` 子标题截断父章节导致误报缺章或漏提验证命令（6 模块 174 项通过）。
  - `aab72396`：`dispatch_policy.py` `is_confirmed_subscription_provider` 兼容 `ProviderConfig` dataclass 消除 `subscription_only=True` 诊断 `AttributeError` 必崩；`diagnosis.py` 与 `web_diagnosis.py` 接入 `run_subscription_only` 并在显式 `requested` 分支强制校验纯订阅锁，封堵按量 HTTP 绕过（9 模块 197 项通过）。
  - `ee10a6fe`（`web_server.py` 仅净增 +9 行）：`_post_studio_restart` 改为锁内原子 check-and-set 幂等返回 `202`（防并发双启动器互杀/写坏构建），并在拉起异常时回滚 `_restart_requested = False` 恢复 `--exit-on-disconnect`（4 模块 151 项通过）。
  - `429c4e69`：`cli.py` `baton open` 改为直连 loopback（禁代理、禁 3xx 重定向）核验 `/api/health` 身份并校验 `1 <= port <= 65535`，阻止把未绑端口的桌面管理员登录码发往任意本地端口，且 `remote_auth=False` 时不再多余签发登录码（5 模块 73 项通过）。
- 整体验证回执：
  - Python 双平台独立全量（`429c4e69`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：344 模块（340 WSL2 + 17 Windows），**5,131 passed, 0 failed, 7 skipped**（353.6s），回执 `429c4e691411-78d401006e08`，`report.json` SHA256 `00a979813293ccde1ab84259849473ea07e5c5653263debf97bf1b860d147107`。
  - 前端全量（`502ecb3a`，其后无前端改动）：**251/251 文件、4,409/4,409 项通过**，`tsc --noEmit` 0 错，`vite build` 成功（9.55s）；全部单文件体量红线通过（`web_server.py` +156 ≤ 200，`engine.py` +112 ≤ 200，`engine_review.py` 1,499 ≤ 1,500）。已自测，待用户验收。

## 20261226-144800-audit-1226-main-delivery

- 2026-12-26 14:48 UTC。经用户授权推进本地合入、清理本轮临时子工作树并整理交付说明：
  - 安全清理本轮创建的 34 个 `VibeBaton-wt-r2-*` 临时子工作树及 34 个 `audit/r2-*` 分支（先断开 `web/node_modules` junction，未触碰其他会话遗留工作树与证据目录）。
  - 在隔离工作树 `D:\Projects\VibeBaton-wt-audit-1226-ui` 中将最新 `main`（`5386f67d`，含签收长列表折叠与扫码锁保持 7 个提交）合入 `codex/audit-1226-ui`（合并提交 `17e5dcf8`，后端零冲突，5 个前端文件小冲突全部精确化解）。
  - 合并后整体验证全绿：
    - Python 双平台独立全量（`17e5dcf8`，`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`）：344 模块（340 WSL2 + 17 Windows），**5,131 passed, 0 failed, 7 skipped**（351.8s），回执 `17e5dcf84d2a-514f421ca73f`，`report.json` SHA256 `4b4a631c676fbbb708a00f8ab5c7167814f98ae87c3711e6d86f8df5020acae4`。
    - 前端全量（`17e5dcf8`）：**251/251 文件全绿**，`tsc --noEmit` 0 错，`npm run build` 成功（9.49s）。
  - 为合并前 `main`（`5386f67d`）打本地回退标签 `pre-audit-1226-merge`，随后在 `D:\Projects\VibeBaton` 执行 `git merge --ff-only codex/audit-1226-ui` 本地快进合入 `main`，完整保留主工作区 `.baton/baton.toml` 修改与未跟踪文档；未推送远端，未重启运行中服务。
## 20261226-024432-signoff-fold

- **日期**：2026-12-26
- **分支 / 基线**：`feat/signoff-fold`（基线 `main@05f3d6cf`，代码 `7ebe245d`，审核页 `9d0c4187`），用户看过示例后同意合入本地 `main`，未推送。
- **目的**：用户反馈验收页的「运行级回执」和「改动的文件」有时很长，希望平时收起，需要时再展开。
- **改动**：
  - **运行级回执、运行级改动文件**（`EvidenceMatrix.tsx`）：有内容时默认收起，标题写明条数。仍未通过的检查在标题旁显示红色「N 条未通过」。没有内容时照旧直接写「无」。
  - **改动的文件**（`GuidedSignOffPanel.tsx`）：默认收起，标题写明文件数。未解决的评审问题和差异读取失败的提示移到折叠区外面。评审问题原来由 `SignoffDiffViewer` 自己显示，现在统一由页面显示，组件里的那份和 `repair` 参数删掉。
  - **自动展开**：底部「有运行级门禁未通过」跳转时展开回执；链接定位到改动的文件时展开；页面自己恢复未保存的批注或显示助手建议的批注时，通过新参数 `onEditShown` 展开。
- **决策原因**：
  - 用原生 `details`，和同页「技术细节与修订历史」写法一致，键盘和读屏不用另做。
  - 有失败时不默认展开，只在标题上标红：失败的回执可能夹在很多条里，默认展开又回到原来的长页面。
  - 失败条数只看每条检查的最新结果，修好的旧失败不算，和底部操作栏的判断一致。
  - 不记住展开状态，换一次运行就回到收起。
- **验证**：
  - 已验证：前端全量 4,105 条通过，`tsc --noEmit` 和生产构建通过，首屏主包 gzip `502,956 B`（上限 `510,000 B`）。
  - 已验证：真实 Chrome 里试过默认收起、底部跳转后展开并取得焦点、写了一半的批注刷新后仍在且自动展开。
  - 未验证：链接定位到「改动的文件」只有单元测试覆盖，没在浏览器里试。Python 全量没跑，产品的 Python 代码没有改动。
- **体量**：生产 `+49`、测试 `-7`、合计 `+42`，超出净增 0 的预算。
- **遗留**：`codex/audit-1226-ui` 也改了 `EvidenceMatrix.tsx` 和 `GuidedSignOffPanel.tsx`，合入时可能要处理冲突。

## 20261226-024300-lock-after-second-scan

- **日期**：2026-12-26
- **分支 / 基线**：`claude/great-northcutt-c31f82`（基线 `main@05f3d6cf`，工作树 `.claude/worktrees/unruffled-burnell-8880e4`，合入前跟上了 `main@ce65ddf8`，用户确认后合入本地 `main`，未推送）
- **目的**：修好 `20261225-100030-ui-libraries`「遗留」里的一项：手机已经登录，又扫了一次新的配对码，之后点「锁定退出」会马上自动登录，等于没有退出。v1.4.1 就有。
- **原因**：配对链接带 `?pair=配对码`，只有登录页打开时才取走。已登录时登录页不出现，没用过的码一直留在地址栏，切换运行时还会带进之后的每一条历史。退出后登录页出现，读到这个码就自动登录了。
- **改动**：
  - `App.tsx`：确认已登录后清掉地址里的 `pair`，之后地址每次变化都再查一次。
  - `RemoteLoginView.tsx`：登录页只用打开时地址里的码登录。之后返回到带码的旧地址，只清掉，不提交。
  - `api/client.ts`：原来只取 `?desktop=` 的函数改成也能取 `pair`（`takeLoginCodeFromUrl`），删掉登录页里重复的一份。其他参数和 `#` 路由原样保留。
  - 用例：`App.test.ts` 新增两例，用真实的登录页和手机工作台走「扫码 → 返回 → 锁定退出 → 返回」，分已登录和未登录。`RemoteAccessSettings.test.ts` 里只测登录页的「strips ?pair=」由它取代，原来检查的内容都还有用例覆盖。
- **决策原因**：
  - 不在点「锁定退出」时才清：切换过运行后，前面的历史里也有码，返回再刷新又会登录。
  - 不在页面一打开就清：服务端 1.5 秒内没有应答时，页面还不知道有没有登录，这时要靠刷新重新读到这个码。未登录时扫码自动登录的行为不变。
  - 地址每次变化都查：网络慢时，登录状态还没核实完就点了「设置」，历史里会留下一条带码的地址，返回后再锁定又会登录。这是在真实浏览器里走查时发现的。
  - 不让服务端在退出时作废没用过的码：否则退出后再扫桌面上的同一个码就登录不了，刚给另一台手机生成的码也会一起失效。
- **验证**：
  - 已验证：新用例在原来的代码上失败，提示又提交了 `WXYZ-6789-ABCD`，修好后通过。把改动逐处撤掉，用例也都会失败。
  - 已验证：前端全量 4,107 条通过（分三片并行跑），`tsc --noEmit` 和生产构建通过，首屏主包 gzip `502,540 B`（上限 `510,000 B`）。
  - 已验证：真实后端加无头 Chrome，390 宽、触摸操作。登录、再扫码、切换两次运行、锁定后停在登录页，刷新、返回、前进都不再提交配对码，再扫同一个码仍能登录。旧版同样操作会重新登录。慢网络下的两种顺序和「服务端没及时应答，刷新后登录」也走过。
  - 已验证：跟上 `main@ce65ddf8`（验收页折叠）后重跑，前端全量 4,106 条、`tsc --noEmit` 和生产构建通过，首屏主包 gzip `502,552 B`。两批改动没有改到同样的代码。
  - 未验证：真机 iPhone 和安卓、Safari、Firefox。没有改后端，没有跑 Python 测试。
- **体量**：生产代码 `-7`、测试 `+2`、合计 `-5`。
- **遗留**：
  - 浏览器自己的历史记录里会留着扫码打开的完整链接，网页删不掉。退出后主动点开它等于重新扫码：码没用过、不到 5 分钟、桌面也没有生成新码时，仍会登录。
  - 看到的另一个原有问题，没有动：手机断网时点「锁定退出」没有真的退出，页面也不说明，网络恢复后打开还是登录状态。

## 20261226-072300-assistant-chips

- **日期**：2026-12-26
- **分支 / 基线**：`feat/assistant-chips`（基线 `main@3f31191d`，代码 `ae89b003`），用户看过新旧对照示例后同意合入本地 `main`，未推送。
- **目的**：用户反馈助手空白页上下两组推荐词太多。选中运行时有 7～8 条，内容重复，而且基本不看运行状态。
- **改动**：
  - `EmptyStage.tsx`：两组合成一组，固定 3 条，按运行状态选内容。里程碑被退回时，第一条仍直接问退回原因。
  - `panelCopy.ts`：文案改成「短句＋完整提问」。按钮显示短句，点击后填进输入框的是完整提问，不直接发送。
  - `AssistantPanel.test.ts`：原来两组推荐词的用例换成按状态核对的用例，中英文都查。
- **决策原因**：
  - 「等待验收」问「能合并吗？」，「已完成」问「合入了吗？」：已完成表示验收已经批准，再问能否合并就晚了。
  - 不做折叠和「更多」按钮：重复内容还在，只是多一次点击。
  - 不用模型预测下一条消息：用 100 条真实开发对话做了两轮离线回放，目标命中 25%，单组最好 10%；补上工具结果和更长的上下文后是 6%～7%，没有提升。
  - 没有对应内容的状态（如「已被接替」）和没选运行时用同一组。选中运行后不再显示「梳理项目约定」。
- **验证**：
  - 已验证：前端全量 4,409 条通过，`tsc --noEmit` 和生产构建通过，首屏主包 gzip `509,607 B`（上限 `510,000 B`，只剩 393 B）。
  - 已验证：用真实助手面板做的示例，在浏览器里核对了 9 种状态的中英文、点击填入、深色和 375 宽。
  - 未验证：没有在真实运行上逐个状态走一遍。没有改 Python 代码，没有跑 Python 测试。
- **体量**：生产 `+54`、测试 `-7`、合计 `+47`，超出净增 0 的预算，用户合入时已知。


## 20261226-180800-opt-wave13-perf-chunks-db-api-ux

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@41e67f3e`，代码提交 `b12352d6`..`870a2c64`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **工程经验库（`b12352d6`）**：向 `docs/ENGINEERING_LESSONS.md` 补充 6 条经查重脱敏的审查经验（`DATA-006`、`SAFE-003`、`WIN-018`、`ENG-014`、`DATA-007`、`UI-019`），重建 `docs/ENGINEERING_LESSONS_INDEX.json`（97 → 103 条）。
  - **签收页交互（`2362ba10`）**：修复 `GuidedSignOffPanel.tsx` 修改意见输入框在中文输入法组合态按 `Escape` 误关闭，并把 `discardEpoch` 透传至 `SignoffDiffViewer.tsx` 使弃稿同步关闭未提交批注框。
  - **前端主包拆包（`5477a75a`）**：在 `web/vite.config.ts` 中通过无环分层 `manualChunks` 将主入口 `index-*.js` 从 1,575.29 kB（gzip 513.15 kB）降至 **433.08 kB（gzip 139.56 kB，-72.5%）**，消除所有 `> 500 kB` 构建告警，保持懒加载 vendor 不进 `modulepreload`。
  - **轮询与列表 API 性能（`b2b8d5f4`）**：`report.py` 新增 `run_elapsed_sec` 并在 `derive_inbox` 中单次预取 `(milestones, tasks, events)`、`derive_briefing` 接受预计算 `inbox`；`web_server.py`（净增 0 行）复用预计算结果，`GET /api/runs` 对终态与运行中任务 `get_events` 降为 0 次，`GET /api/inbox-briefing` 消除二次 `derive_inbox`。
  - **SQLite 复合索引与查询计划（`870a2c64`）**：`db.py` 幂等新增 `idx_events_run_kind(run_id, kind, id)` 与 `idx_runs_repo_created(repo_path, created_at)`，并将 `list_runs`/`get_active_run`/`get_events_after` 按 `self.workspace is None` 分支拆写，消除 `SCAN runs` 与 `USE TEMP B-TREE`；新增 `tests/test_db_indexes.py`。
- **验证**：
  - `python scripts/search_lessons.py --check`：103 条全部通过。
  - 前端全量：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,412/4,412 用例通过。
  - Python 双平台独立全量（`870a2c64`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（345 模块：341 WSL2 + 17 Windows，5,138 passed / 0 failed / 7 skipped，回执 `870a2c64ac02-d9b43cd4b7e6`）。
  - 体量检查：生产代码净增 +70 行（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件），新增回归测试 +395 行。


## 20261226-182600-opt-wave14-pricing-git-n1-render-clock-ux

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@d46a3f2a`，代码提交 `5362a0ca`..`cbc77539`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **价格表缓存（`5362a0ca`）**：`pricing.py` 为自定义价表与官方缓存增加基于 `(normcase(abspath), mtime_ns, size, ino)` 的线程安全缓存，写入时主动失效并返回独立副本，消除单次遥测请求内重复磁盘读取与全表 `Decimal` 解析。
  - **Git 批量化与中文冲突修复（`03062143`）**：`git_ops.py` 新增分批 `ls-files --stage -z` / `ls-tree -z HEAD` 检查，将 20 文件提交的符号链接检查由 80 次子进程降至 ≤2 次；修复 `restore_stashed_changes` 缺失 `-z` 导致非 ASCII 冲突路径被八进制转义；新增 `tests/test_git_ops_batch.py`。
  - **后端 N+1 与签收 Diff 优化（`d223ba5d`）**：`derive_inbox` 改为直调 `_compute_run_attention` 并与 `derive_briefing` 共享 `events_by_run`；`db.py` 新增 `list_repair_states` 与 `get_run_progress_counts` 消除 `_rank`/`_repair_section`/`_get_runs` N+1 查询；`signoff_diff.py` 合并 `cat-file --batch-check` 与 `git diff --raw --numstat -z`（`web_server.py` 净增仅 1 行）。
  - **前端相机与 IME 修复（`6b625517`）**：`CanvasWorkspaceCamera.tsx` 清空选中时重置 `checked.current`，修复取消选中再重选屏幕外节点不自动居中；为 `GuidedSetupStep.tsx` 路径输入框与 `ModelPicker.tsx` 搜索框补齐中文输入法组合态 `onKeyDown` 保护。
  - **前端渲染与时钟优化（`cec2c09f`、`d0a3ea01`、`cbc77539`）**：`TermHost.tsx` 合并单次提交内的批量注册刷新并跳过无关重渲染；`BottomDock.tsx` 记忆化 200 行时间线与门禁推导；`GuidedLiveCanvas.tsx` 去除冗余 `useNodesState` 双渲染；`App.tsx` 修复远端登录后未加载已忽略提醒、跳过相同 5s 轮询重渲染并移除根级 1s `useLiveClock`（改为模块级共享单定时器由叶组件按需订阅）。
- **验证**：
  - Python 双平台独立全量（`d0a3ea01`，后续 `cbc77539` 仅改前端两文件）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（346 模块：342 WSL2 + 17 Windows，5,155 passed / 0 failed / 7 skipped，回执 `d0a3ea01021b-49364ad39345`）。
  - 前端全量（`cbc77539`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,421/4,421 用例通过。
  - 体量检查：单文件红线全部通过（`web_server.py` 净增 +1、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-183700-opt-wave15-assistant-sec-markdown-settings

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@d4bdfe69`，代码提交 `93db94ad`..`ef3fc3d9`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **助手账本与交接单性能（`93db94ad`）**：`assistant_telemetry.py` 为 `UsageLedger.total_cost()` 增加有界（64 项）stat 键 LRU 缓存并在 `append()` 后即时失效，消除每轮对话全量扫描 10 MiB JSONL；`assistant_takeover.py` 将 `_literal_secret_patterns(None)` 提到 `build_takeover_brief()` 外层单次编译，消除数百次重复读 `credentials.json`。
  - **工作区敏感子目录隔离与通知容错（`461bd553`）**：`assistant_actions_workspace.py` 在 `_switch_rejection()` 中补充拒绝切入 `~/.vibebaton` 等专用敏感目录的子目录（同时兼容测试共享临时父目录布局）；`web_notifications.py` 捕获 `resolve_webhook_url` 在凭据损坏时抛出的 `ValueError`，避免 `GET/PUT /api/notifications/settings` 返回 HTTP 500。
  - **流式 Markdown 与助手面板性能（`162505eb`）**：`streaming.ts` 新增 `sameDefinitions()` 并在引用定义未变化时复用 `prev.definitions` 引用，恢复 `memo(RenderBlock)` 真正跳过已完成块重渲染；`AssistantRoot.tsx` 在面板关闭时跳过 `MutationObserver` 强制布局测量，开启时通过 `requestAnimationFrame` 合并测量。
  - **设置页冒号模型与远程配置竞态（`ef3fc3d9`）**：`ProjectDefaults.tsx` 改用首个 `:` 拆分 `role_defaults`，保留含冒号的默认模型 ID（如 `openrouter:deepseek/deepseek-r1:free`）；`RemoteAccessSettings.tsx` 增加 `mountedRef` 与 `configSeqRef` 防止迟到的 `loadConfig()` 覆盖更新的 `patchConfig()` 状态。
- **验证**：
  - 前端全量（`ef3fc3d9`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,425/4,425 用例通过。
  - Python 双平台独立全量（`ef3fc3d9`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（346 模块：342 WSL2 + 17 Windows，5,160 passed / 0 failed / 7 skipped，回执 `ef3fc3d91a65-ed114da8cd26`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-184900-opt-wave16-preset-sec-storage-catalog-guided

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@9174c68d`，代码提交 `b5c45e97`..`7d6ad98a`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **工作树预设隔离逃逸修复（`b5c45e97`）**：`git_ops.py:restore_modified_preset_files` 将父目录链符号链接/联接检查移至删除 `dst` 之前并遇链接即中止，防止经父目录链接误删工作树外部文件；新增 `test_worktree_presets.py` 攻防回归。
  - **设置与存储并发安全及缓存（`f1ac44e9`）**：`studio_settings.py` 新增 `RLock` 保护的 `update_settings_document()` 与失败时 `.tmp` 清理；`studio_storage.py` 为 `data_dir()` 增加 stat 缓存、`expand()` 单次取值，`move_data_dir()` 改用 `os.path.lexists` 与唯一临时文件；新增 `tests/test_studio_settings.py`。
  - **模型目录 OpenCode 缓存（`1170d82a`）**：`opencode_api.py` 新增单次解析双桶的 `load_cached_models_pair()`，`model_catalog.py` 将 OpenCode 合并结果纳入有界 stat 键缓存并保留测试 monkeypatch 兼容与返回副本隔离。
  - **向导核心性能与稳定性（`050880e0`、`30450cf0`、`7d6ad98a`）**：`GuidedSetupStep.tsx` 通过 ref 持有初始阵容/语言避免完成配置或切换中英文时重跑 7 接口加载与 CLI 扫描；`GuidedWorkbench.tsx` 为 `stopAndReplan` 与 `onLaunched` 补齐 `mounted.current` 卸载守卫；`GuidedSignOffPanel.tsx` 改用并发操作计数防止多运行重叠时提前解除 busy 锁；`GuidedBrainstormStep.tsx` 补齐 `keyCode === 229` 输入法保护。
- **验证**：
  - 前端全量（`7d6ad98a`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,429/4,429 用例通过。
  - Python 双平台独立全量（`7d6ad98a`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，5,166 passed / 0 failed / 7 skipped，回执 `7d6ad98a19a5-551d626e5e86`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-190900-opt-wave17-gates-cli-eng-context-overlay-perf

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@83764816`，代码提交 `d11f804a`..`ae7de89a`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **门禁日志、CLI 与引擎冷却优化（`d11f804a`、`ae7de89a`）**：`gates.py:read_gate_live_log` 截断尾部时剥离最多 3 字节前导 UTF-8 续字节，避免 Windows 回退 GBK 导致整段乱码；`cli.py:cmd_resolve` 捕获 `_await_executor_exit` 的 `ActiveRunError` 优雅返回退出码 1（保留精确路径审批的 `ValueError` 契约）；`engine.py:_wait_provider_cooldown` 将首次 `wake_check()` 移出循环外消除背靠背双倍事件扫描（`engine.py` 净增 0 行）。
  - **`ContextDrawer` 跨运行竞态修复（`e195facb`）**：`usePolicyApply` 与 `useDrawerApprovalPolicy` 按 `runId` 隔离 `busy`/`savingRunId` 与 `await` 后状态写回，防止切换运行后旧保存回包覆盖新草稿或抢焦。
  - **晨报聚焦与浮层栈焦点修复（`5dcc5749`）**：`DecisionInbox.tsx` 用 `pendingSectionRef` 延迟到弹窗挂载后滚动聚焦晨报；`overlay.ts` 引入单调 `registerSeq` 防止被替换的独占浮层子层在微任务中误抢回焦点。
  - **前端渲染与定时器优化（`d06ebe87`、`4804b306`）**：`CommandPalette.tsx` 记忆化 `paletteMatches` 避免方向键/悬停重跑双语术语全文检索；`Toaster.tsx` 卸载清理 `rest` 定时器并跳过无吐司时的全局 `pointermove` 查询与 `mouseout` 派发；`MobileWorkbench.tsx` 记忆化 60 行日志尾部切分与近期事件格式化。
- **验证**：
  - 前端全量（`4804b306`，后续 `ae7de89a` 仅改 `cli.py`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,437/4,437 用例通过。
  - Python 双平台独立全量（`ae7de89a`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，5,169 passed / 0 failed / 7 skipped，回执 `ae7de89a6519-81699711527f`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-191600-opt-wave18-dsh-opencode-gate-lessons

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@b80d06b7`，代码提交 `bcc45ae2`..`3429836e`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **`dsh_profiles` 缓存与自定义路径修复（`bcc45ae2`）**：将 `_DISCOVERY_CACHE` 查询前置到 `read_dsh_credential_records()` 之前实现命中零读盘；统一透传 `dsh_home` 修复 `VIBEBATON_DSH_CREDENTIALS` 自定义文件名失效；缓存键纳入 `has_profiles_dir` 与凭据路径避免新建空 `profiles/` 目录命中旧缓存。
  - **OpenCode Go 请求头与 HTTP/缓存容错（`fb6a92f9`）**：`http_provider.py` 对 OpenCode Go 路径补齐必需的 `x-opencode-session` 请求头；`opencode_api.py` 为 `_http_get()` 补充 `with exc:` 关闭 `HTTPError` 句柄、捕获 `http.client.HTTPException` 转为 `OpenCodeApiError(502)` 触发回退，并为 `_write_disk_cache()` 增加失败时 `.tmp` 清理。
  - **`GateActivity` 1s 时钟记忆化（`5424340d`）**：记忆化 `runningGate`、`receiptHistory`、`ReceiptRow` 与 `LiveGateView` 日志摘要，消除每秒时钟跳动触发的重复 `JSON.parse` 与全量正则扫描。
  - **工程经验库更新（`3429836e`）**：沉淀 13–17 波 4 条经验（`SAFE-004`、`WIN-019`、`DATA-008`、`UI-020`），重建 `docs/ENGINEERING_LESSONS_INDEX.json`（103 → 107 条）。
- **验证**：
  - `python scripts/search_lessons.py --check`：107 条全部通过。
  - 前端全量（`3429836e`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,438/4,438 用例通过。
  - Python 双平台独立全量（`3429836e`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，5,176 passed / 0 failed / 7 skipped，回执 `3429836e3e71-f87699840c22`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-193200-opt-wave19-git-speed-stream-db-auth-css

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@aa1554f1`，代码提交 `beacf6d5`..`0a739d66`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git 子进程削减与提速（`beacf6d5`）**：`git_ops.py` 与 `evidence.py` 落地 4 项零行为变更提速（`_preset_meta_path` 纯 Python `.git` 解析快路径、`_repair_dirty` 无顶层 `.baton` 时跳过忽略扫描、`_check_sealed_candidate_checkout` 合并 `rev-parse` 并消除 `check_gate_candidate` 重复 `repair_checkout`、`read_merge_facts` 合并 `git show`/`for-each-ref`），实测 `test_conflict_resolver_engine` git 子进程从 3,257 降至 2,408（-26.1%），Windows 耗时从 148.6s 降至 114.7s（-22.8%），全量双平台回归从 351.8s 降至 304.3s（-47.5s）。
  - **SSE 单连接探针与 DB 热路径批量化（`775cde3c`）**：`db.py` 新增单连接 `get_stream_probe()`（SSE 空闲心跳 5 连接降为 1 连接）、批量 `get_decision_states()`、`get_last_activity_ts()` 与走 `idx_events_run_kind` 索引的 `get_events_by_kinds()`；`report.py` 与 `web_server.py`（净增 0 行）接入后消除 `/api/runs`、`/live-output`、`/gate-logs` 剩余 N+1 与全表事件扫描。
  - **认证重检密钥补齐（`866407b8`）**：`workflow_recommend.py:rescan_auth_decision` 对无 `auth_check_cmd` 的已就绪驱动（如 `dsh_deepseek`/`dsh_opencode`）补齐 `credentials.provider_keys_ready()` 校验，避免缺 key 误放行审批。
  - **CSS 合成层动画（`0a739d66`）**：`assistantMetrics.css` 压缩条微光动画改为 GPU 合成层 `transform: translateX(...)`。
- **验证**：
  - 前端全量（`0a739d66`）：`tsc --noEmit` 0 错误、`vite build --configLoader runner` 0 告警、Vitest 251/251 文件 4,438/4,438 用例通过。
  - Python 双平台独立全量（`0a739d66`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，5,186 passed / 0 failed / 7 skipped，耗时 304.3s，回执 `0a739d66633f-a66a95167836`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-194500-opt-wave20-git-speed2-db-snapshot-utf8-catalog

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@5a0bcd2b`，代码提交 `aa33e805`..`3c9bd817`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git 子进程第二轮削减（`aa33e805`）**：`git_ops.py` 合并 `_repair_dirty` 两次 `ls-files` 为单次 `ls-files -v --cached --others --exclude-standard -z`，并精简 `_list_changed_files`、`commit_worktree_changes`、`merge_branch_into` 与 `check_candidate_ref` 的冗余子进程；`test_conflict_resolver_engine` git 子进程再降 221 次（两波累计 3,257 → 2,187，-32.9%），Windows 耗时降至 103.7s（累计 -44.9s），双平台全量回归突破 5 分钟大关至 **284.0s**（累计提速 67.8s / -19.3%）。
  - **单连接原子快照与索引路由（`f0bca643`）**：`db.py` 新增单连接原子读 `get_run_snapshot_data()`（`/api/runs/<id>` 与 SSE 推送由 6 连接降至 1 原子连接）及批量 `get_last_activity_timestamps()`；`web_unattended.py` 祖先事件与 `web_server.py`（净减 2 行）中 `/relay-timeline`、`/artifact`、`/panel-trace` 全部切换为 `get_events_by_kinds()` 走 `idx_events_run_kind` 索引。
  - **证据多字节 UTF-8 截断与仓库 4 MiB 读限（`9aa4b796`）**：`evidence.py:_read_bounded(strict=True)` 先判 `truncated` 再解码，修复超限中文审核产物被误报为 `"missing"`；`assistant_tools_repo.py` 为 `read_text_file_page` 与 `_search_repo_code` 增加 4 MiB 文本大小上限避免大文件撑爆内存。
  - **模型目录自定义 DSH 凭据缓存修复（`3c9bd817`）**：`model_catalog.py` 改为调用 `dsh_profiles_revision()` 并将 `_credentials_file_path()` 纳入 `dsh_home_key`，修复 `VIBEBATON_DSH_CREDENTIALS` 指向自定义文件名时的缓存陈旧问题。
- **验证**：
  - Python 双平台独立全量（`3c9bd817`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，5,198 passed / 0 failed / 7 skipped，耗时 **284.0s**，回执 `3c9bd817ebc6-b998feae357c`）。
  - 体量检查：单文件红线全部通过（`web_server.py` 净减 -2、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-195400-opt-wave21-diagnosis-unattended-sweep-closeout

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@acebf9fd`，代码提交 `90a56efc`..`92cd8238`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **失败任务诊断尾读修复（`90a56efc`）**：`diagnosis.py:_last_outputs` 读取失败任务输出文件时补齐 `tail=True`，修复 >200 KB 任务日志误读中段而非末尾失败输出的问题；补充 `tests/test_failure_diagnosis.py` 回归。
  - **无人值守历史查询去 N+1（`92cd8238`）**：`unattended.py:project_history` 将写事务内的逐运行事件查询替换为单次 `JOIN`（经 `EXPLAIN QUERY PLAN` 验证命中 `idx_runs_repo_created` + `idx_events_run_kind`），将 `1 + N` 查询降至 `2` 次。
  - **第 22 波全仓剩余模块收尾审计**：独立只读审计覆盖全部剩余 `src/vibebaton/*.py` 及 `web/src/components/inspector/`、`SignoffDiffViewer.tsx`，确认 0 项高/中危缺陷、安全隔离或性能瓶颈，遵循「不为制造成果而强行认定问题」原则自然收口。
- **验证**：
  - Python 双平台独立全量（`92cd8238`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（347 模块：343 WSL2 + 17 Windows，**5,200 passed / 0 failed / 7 skipped**，耗时 285.2s，回执 `92cd82383893-4dbe7a941990`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-170300-opt-wave23-24-git-speed3-wal-win32-atomic-fe

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@6e6613f1`，代码提交 `4fa6d9f1`..`2ae75e0f`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git 子进程第 3 轮削减（`4fa6d9f1`、`d2333e6f`）**：`git_ops.py` 增加 `_check_ref_format` LRU、单次 `for-each-ref` 合并 `read_merge_facts`、干净树跳过 `_repair_dirty` `git diff`、不可变祖先缓存 `_VERIFIED_ANCESTRY`、合并 `_check_sealed_candidate_checkout` `rev-parse`、移除死代码 `_git_symlink_entry_escapes` 并加固 Windows 只读删除重试；`test_conflict_resolver_engine` Windows 耗时由 103.7s 降至 **77.7s**（累计较第 18 波提速 70.9s），双平台全量回归降至 **240.5s**（累计较第 18 波提速 **111.3s / -31.6%**）。
  - **SQLite WAL 与建表快速路径（`7a1023be`、`d2333e6f`）**：修复 `db.py:_connect()` PRAGMA 异常泄漏连接，WAL 模式下启用 `PRAGMA synchronous = NORMAL`，并以 `PRAGMA user_version = 1` 跳过热启动重复 DDL（保留 `request is not None` 路径兼容重试注入）。
  - **修复与证据去重及 Windows 路径大小写归一（`c29dda61`、`ee2a0738`）**：合并 `engine_repair.py:validate_candidate` 与 `evidence.py` 中背靠背密封候选检查；归一化 `engine_repair.py`、`review_repair.py`、`panel.py` 与 `cli_registry.py` 的 Windows 路径大小写。
  - **Windows 启动器、门禁 URI、进程树清理与 HTTP 套接字泄漏修复（`4432b22b`、`640cf7ee`）**：修复 `studio_launcher.py` Win64 `ctypes.wintypes` 句柄截断与 `ERROR_ACCESS_DENIED` 存活误判，移除 `DETACHED_PROCESS` 与死代码 `_SPLASH_HTML`；修复 `gates.py` `file://` URI 解码；为 `cli_runner.py:kill_process_tree` 限制 `taskkill` 超时；修复 `credential_verify` / `notifier` / `model_catalog` / `pricing` 4 处 `HTTPError` 未关闭套接字泄漏并清理 `pty_quota_probe.py` 死常量。
  - **Windows 原子替换重试统一与 Web UTF-8 拾取器修复（`5c17725d`、`8f3b1457`、`2ae75e0f`）**：新增 `src/vibebaton/_atomic_fs.py`（`atomic_replace` / `atomic_unlink` / `suppress_unlink`）并接入 15 个后端模块与 `tests/test_atomic_fs.py`；修复 `web_server.py` PowerShell UTF-8 目录拾取器、`_request_changes` 临时 RFC 泄漏与 `WinError 5/32` 替换重试（经 `Path.replace` 保留测试桩契约，同时保留 `web_auth._REPLACE_RETRY_SEC` 契约）。
  - **前端无障碍、死文案清理与 Vitest 提速（`57491dc9`）**：为 `ProviderTools` `<Popover>` 补齐 `aria-label`，清理 13 个零引用死 i18n key，`palette.test.ts` 用假时钟替代 600ms 真实等待，`data/glossary.ts` 增加 `resetGlossaryCacheForTest()` 使 `GlossaryDrawer.test.ts` 由 1,712ms 降至 196ms。
- **验证**：
  - 前端全量（`57491dc9`，后续提交未改前端）：`tsc --noEmit` 0 错误、`vitest run` 251/251 文件 **4,439/4,439 passed**、`vite build` 0 警告。
  - Python 双平台独立全量（`2ae75e0f`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（348 模块，344 WSL2 + 17 Windows，**5,231 passed / 0 failed / 7 skipped**，耗时 **240.5s**，回执 `2ae75e0fd257-16118b24d0c4`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +18、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-171100-opt-wave25-git-speed4-repair-dedup-fe-render-vitest

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@f40d41df`，代码提交 `b7ee717b`..`73e041c1`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git 子进程第 4 轮削减（`73e041c1`）**：`git_ops.py` 加固 `_resolve_dot_git_fast`（排除 `GIT_OBJECT_DIRECTORY`/`GIT_ALTERNATE_OBJECT_DIRECTORIES`），新增有界 LRU `_VERIFIED_COMMITS` 与无缓存实时读盘 fast-path（严格保留 `refs/heads/<40-hex>` 本地分支优先级），加速 `_check_sealed_candidate_checkout` / `repair_checkout` / `check_candidate_ref`，新增不可变 `HEAD` 树软链缓存 `_HEAD_TREE_SYMLINKS`，并在 `_inspect_worktree_presets`、`create_worktree`（条件 `worktree prune`）与 `_audit_base`（`base == HEAD` 短路）中去除冗余子进程；新增 `tests/test_git_ops.py`。
  - **门禁校验去重（`a105c354`）**：`engine_repair.py:validate_candidate` 与 `evidence.py:record_gate_receipts` 复用刚通过的隔离工作树校验摘要（保留直接调用路径完整校验与非法摘要拦截）。
  - **前端渲染定时器隔离与记忆化（`b7ee717b`、`bc611d16`）**：`GuidedWorkbench.tsx` 稳定 `selectRelay` 与 dock 回调引用并将运行中门禁 1 秒时钟下沉至 `BottomDock.tsx` 局部 `DockLiveGate`（`BottomDock` 包裹 `React.memo`）；`GuidedSignOffPanel.tsx` 与 `GateActivity.tsx` 将 1 秒时钟下沉至 `LiveGate` 并记忆化派生摘要；`GuidedBrainstormStep.tsx` 以 5s/45s 两次 `setTimeout` 替代 1 秒 `setInterval`，外提场景过滤并包裹 `BrainstormTurn` 为 `React.memo`。
  - **Vitest 并行度与假时钟提速（`a604edf8`）**：拆分 `launchShell.build.test.ts` 与 3 份 `GuidedWorkbench.phase31.*.test.tsx`，替换 `guidedLoop.test.ts` 900ms 真实等待为假时钟（100% 保留全部用例与断言）；前端全量 Vitest 降至 **24.96s**。
- **验证**：
  - 前端全量（`a105c354`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 254/254 文件 **4,441/4,441 passed**（**24.96s**）、`vite build` 8.62s 0 警告。
  - Python 双平台独立全量（`73e041c1`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（349 模块，345 WSL2 + 17 Windows，**5,236 passed / 0 failed / 7 skipped**，总耗时降至 **212.5s**，累计较第 18 波提速 **139.3s / -39.6%**；Windows `test_conflict_resolver_engine` 降至 **59.5s**，累计提速 **60.0%**；回执 `73e041c12ba9-f450aebc0d14`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-172600-opt-wave26-cli-wake-handoff-assistant-clocks

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@379d75b2`，代码提交 `fcade670`..`9f32ad0d`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **CLI 子进程即时唤醒与评审调用提速（`bb0582a0`、`9f32ad0d`）**：`cli_runner.py:run_provider_cli` 将无条件 `asyncio.sleep(0.1)` 替换为 `asyncio.wait({finished}, timeout=wait_sec)`，消除每次 CLI 调用的 100ms 尾延迟，并同步更新 Windows 取消竞态用例 `test_gate_process_cleanup.py` 拦截点；`test_repair_review_calls.py` 改为内存伪进程管道与浮点冷却时长（保留真实 OS 进程用例），耗时从 33.7s 降至 **11.97s**（提速 2.8x）。
  - **交接与评审事件热路径优化（`d0985d54`）**：`handoff.py` 消除 `inspect_handoff` 重复 `_branch_exists`、复用 `_linked_worktrees` 返回的 `HEAD` 并移除 `cleanup_takeover_worktrees` 冗余二次 `_assert_clean`；`engine_review.py:_review_history`（保持 1,499 行红线内）切换至 `get_events_by_kinds()` 走索引；`test_failure_diagnosis_web.py` 为 `_ServerCase` 启用 `poll_interval=0.01` 与 `open_loopback_request`。
  - **后台门禁与引导会话测试提速（`9fd9a7f3`）**：`web_server.py:_hold_verified_ref`（净增 +1 行）支持可选 `lock_timeout_ms` 参数，使 `test_final_gate_background.py` 耗时由 24.9s 降至 **10.6s**（保留真实 SQLite/ref 锁竞态语义）；`test_guided_session_api.py:settle()` 改为单次 `git fast-import` 削减 236 次 Git 子进程。
  - **前端助手流式渲染隔离、过期时钟停转与超时异常修复（`fcade670`、`192c6036`）**：`AssistantPanel.tsx` 将 30ms `useSteadyReveal` 与 1s 计时下沉至 `<ActiveAnswerItem>`/`<TailReply>`，并以单次 `setTimeout` 的 `useQuotaCoolingDown` 替代每秒轮询；修复 `AssistantToolbar.tsx` 缺失依赖数组导致的 `keydown` 监听抖动与 `AssistantRoot.tsx` `MutationObserver` 过滤；修复 `ProjectPricing.tsx` 与 `RemoteAccessSettings.tsx` 过期后 `useLiveClock` 仍持续空转；修复 `GraphEditor.tsx:probeDoctorRole` 超时后延迟拒绝触发未捕获 Promise 拒绝。
- **验证**：
  - 前端全量（`192c6036`，后续提交仅改 Python 测试）：`tsc --noEmit` 0 错误、`vitest run` 254/254 文件 **4,447/4,447 passed**（29.18s）、`vite build` 8.73s 0 警告。
  - Python 双平台独立全量（`9f32ad0d`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（349 模块，345 WSL2 + 17 Windows，**5,236 passed / 0 failed / 7 skipped**，总耗时降至 **204.2s**，累计较第 18 波提速 **147.6s / -42.0%**；回执 `9f32ad0d51c3-f6fa204bee57`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +1、`engine.py` +0、`engine_review.py` 1,499 行）。


## 20261226-173500-opt-wave27-git-speed5-engine-snapshot-test-lessons

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@9f20fdc7`，代码提交 `e0e7724e`..`2975bb9e`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git 子进程第 5 轮削减（`2975bb9e`）**：`git_ops.py` 为 7 处 `worktree list --porcelain -z` 调用点新增纯 Python 实时快路径 `_list_worktree_records_fast`（遇裸仓、`reftable`、packed ref、可清理/损坏 `gitdir`、符号链接或环境覆盖自动回退），`writer_snapshot` 接入 `_read_head_live` 快速路径（冷回退亦合并为单次 `rev-parse`），并消除 `restore_candidate_checkout` 与空脏树 `commit_repair_changes` 的重复校验；补充 `tests/test_git_ops.py` 双向一致性测试。
  - **引擎快照复用与评审工作区合并探针（`8dad22c4`）**：`engine.py`（净增 +4 行）消除任务执行前后重复 `writer_snapshot` 与冗余 `resolve_ref_sha`；`engine_review.py:_review_workspace`（总行数 1,500，守住红线）合并 `HEAD^{tree}` 与 `--symbolic-full-name HEAD` 为单次 `rev-parse` 并在树不匹配时提前快速失败。
  - **慢测加速（`e0e7724e`）**：`test_unattended_meter.py` 在 POSIX 单线程下采用 `fork` 多进程上下文使该模块从 16.83s 降至 **4.91s（-70.8%）**；`test_web_server.py` 与 `test_benchmark_harness.py` 缩短空闲轮询与超时注入等待（140/140 用例断言 100% 保留，零生产改动）。
  - **Waves 19–26 工程经验入库（`dc43ba6a`）**：新增 6 条不重复工程经验（`GIT-006`、`DATA-009`、`DATA-010`、`WIN-020`、`UI-021`、`ENG-015`），经验库增至 **113 条**，完成 `search_lessons.py --build` / `--check` 与 `test_search_lessons` 9/9 校验。
- **验证**：
  - Python 双平台独立全量（`2975bb9e`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（349 模块，345 WSL2 + 17 Windows，**5,238 passed / 0 failed / 7 skipped**，总耗时降至 **200.8s**，累计较第 18 波提速 **151.0s / -42.9%**；回执 `2975bb9e21c9-adc99cce9313`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +4、`engine_review.py` 1,500 行）。


## 20261226-174700-opt-wave28-security-diag-mcp-presets-fe-races

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@3029c09b`，代码提交 `bc27efcf`..`b1bbaf22` 及兼容修正），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **诊断聊天符号链接逃逸与沙箱 wheel 资源修复（`c227c079`）**：`diagnosis.py:read_chat` 拒绝 `diagnosis/`、`<diagnosis_id>/` 与 `chat.jsonl` 上的符号链接/联接/重解析点并限制读取上限为 4 MiB（截断尾行安全丢弃）；`sandbox.py:_runtime_archive` 改用 `RESOURCE_ROOT.resolve()` 修复 wheel 安装打包缺失 `baton.example.toml`、`prompts/` 与 `presets/`。
  - **MCP 服务安全加固（`92197c2d`）**：`mcp_server.py` 在 `serve_stdio` 与 `baton_validate_graph` 捕获深层嵌套 JSON 引发的 `RecursionError` 返回 `-32700`；`baton_logs` 校验并封顶 `limit`（拒绝 `bool`、非整数与 `< 1`，上限 500，阻断 `limit=-1` 整表转储）；`baton_list_presets` 单遍加载配对校验结果消除同名 ID 覆盖与并发删除 `KeyError`；`_spawn_detached_daemon` 跟踪并回收已退出子进程句柄。
  - **预设目录中间符号链接绕过与大小上限修复（`bd3896b6`）**：`presets.py:_validate_preset_in_directory` 改为沿未解析相对路径逐段检查符号链接/联接/重解析点，并增加 `_load_graph` 2 MiB 文件上限。
  - **前端异步竞态、拖拽卡死与无障碍修复（`bc27efcf`、`b1bbaf22`）**：`GuidedSetupStep.tsx` 为 `refreshRolesConfig`/`refreshWorktreePresets`/`applyWorkspace`/`initGit` 与 30s 目录重拉补齐 `workspaceEpoch` 与卸载守卫；`GuidedBrainstormStep.tsx` 补齐 `aria-busy` 与组件卸载守卫（保留 `onLastUsedSaved` 父级通知）；`GuidedLaunchBar.tsx` 统一使用 `quotaNowSec`；`SplitHandle.tsx` 绑定 `onLostPointerCapture` 防止失焦卡死拖拽态；`focusTrap.ts` 过滤 `<fieldset disabled>`、`<input type="hidden">`、`[hidden]`/`[inert]` 及负 `tabIndex`。
- **验证**：
  - Python 双平台独立全量（`bd3896b6`，后续提交仅改前端）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（350 模块，346 WSL2 + 17 Windows，**5,248 passed / 0 failed / 7 skipped**，总耗时首次跌破 200 秒至 **196.4s**，累计较第 18 波提速 **155.4s / -44.2%**；Windows 冲突引擎降至 **56.6s / -61.9%**；回执 `bd3896b61798-15b04472262a`）。
  - 前端全量：`tsc --noEmit` 0 错误、`vitest run` 256/256 文件 **4,456/4,456 passed**、`vite build` 8.72s 0 警告。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-175600-opt-wave29-brainstorm-sec-studio-trans-fe-modals

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@73034fcd`，代码提交 `b2ca40f4`..`ea95713c`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **头脑风暴符号链接逃逸与大文件读取封顶（`b2ca40f4`）**：`brainstorm.py:project_context` 校验 `README*` 拒绝符号链接/Windows 重解析点及仓外路径，阻断通过符号链接向出站提示词泄漏本地文件；`_read_head` 封顶 64 KiB、`_detected_commands` 对 `package.json`/`pyproject.toml` 封顶 2 MiB（文件总行数 1,495，守住红线）。
  - **Studio 存储迁移与构建摘要加固（`2008568c`）**：`studio_storage.py:move_data_dir` 持有 `_SETTINGS_LOCK`、跳过 `.tmp`/`.lock` 瞬态/锁文件并以 `tempfile.mkdtemp` 惰性创建唯一 `backup-*` 目录避免同秒覆盖；`studio_build.py` 补齐 `p.is_file()`、容错非 dict `packages` 并将构建印章临时文件放至 `web/dist` 同卷。
  - **翻译缓存与动态 DSH 渠道提示修复（`4655cd9d`）**：`translation.py` 改用 `WeakValueDictionary` 回收锁对象、修正部分批次失败时的 `"partial"` 状态并对 `_write_cache` `OSError` 容错；`workflow_recommend.py:provider_hints` 改用 `provider_required_keys(name)` 覆盖动态发现的 DSH 渠道缺失密钥提示。
  - **前端弹窗/无障碍/闭包泄漏修复（`bdf4d1a6`、`ea95713c`）**：`ModelPicker.tsx` 以 `useCallback` 稳定 `dismiss` 消除模块级 `activeDismiss` 闭包泄漏；`CommandPalette.tsx` 守卫 `row.offsetHeight > 0` 防止 `PageDown`/`PageUp` 除零产生 `NaN` 索引；`ActionDock.tsx` 令 `Enter`/`Space` 对称切换原因气泡；`GlossaryDrawer.tsx` 搜索框非空时按 `Escape` 仅清空搜索而非误关抽屉；`GuidedDecisionModal.tsx` 切换运行 ID 时清空旧评审模型列表；`QuickStartModal.tsx` 补齐 `tablist` 方向键/Home/End 漫游焦点与 `tabpanel` 无障碍关联。
- **验证**：
  - Python 双平台独立全量（`bdf4d1a6`，后续提交仅改前端）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（350 模块，346 WSL2 + 17 Windows，**5,255 passed / 0 failed / 7 skipped**，耗时 **197.1s**，回执 `bdf4d1a697f8-9fa9958a7cd9`）。
  - 前端全量（`ea95713c`）：`tsc --noEmit` 0 错误、`vitest run` 256/256 文件 **4,462/4,462 passed**（**23.42s**）、`vite build` 8.45s 0 警告。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`brainstorm.py` 1,495 行）。


## 20261226-180700-opt-wave30-2min-regression-config-notifier

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@c55a7024`，代码提交 `a79ea5ec`..`fe7ec21d`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **WSL2 并发对齐与冷启动调度优化（`a79ea5ec`）**：`scripts/wsl_trial.py` 将 WSL2 默认并发对齐 Linux 上限 `DEFAULT_WSL_JOBS = min(14, os.cpu_count() or 14)`（保留显式 `-j`/`--heavy-jobs` 覆盖）；`scripts/run_tests_parallel.py` 扩展 `COLD_PRIORITY` 为独立优先层，确保 `test_unattended_dispatch`、`test_run_recovery` 等最慢模块在 `t=0` 启动。
  - **Windows 长尾冲突测试均衡拆分与崩溃诊断加固（`fe7ec21d`）**：将 Windows 唯一 56.6s 长尾模块 `tests/test_conflict_resolver_engine.py` 按实测耗时均衡拆分为 `test_conflict_resolver_engine.py`（2 个重流水线用例，32.8s）与 `test_conflict_resolver_merge.py`（5 个用例，26.9s，共享 `tests/_conflict_resolver_support.py`，100% 保留全部 7 个用例与断言），并双双登记入 `scripts/run_wsl_regression.py` `supplemental` 与 `HEAVY`；同时加固 `run_native` 在缺少 JSONL 指标时输出 `run-0.log` 尾部诊断。
  - **配置解析与通知重定向加固（`a76043f6`）**：`config.py` 对 `[providers]`/`[roles]` 非 mapping 项抛出清晰 `ValueError` 并拷贝 `OPENCODE_HTTP_PROVIDER` 避免共享全局单例；`notifier.py` 为 `_post_webhook` 增加仅允许 `http`/`https` 协议的 `_WebhookRedirectHandler`（保留 `urlopen` 测试桩兼容），并修正 Windows 缺少 PowerShell 时的跳过提示为 `"skipped: powershell unavailable"`。
- **验证**：
  - Python 双平台独立全量（`fe7ec21d`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（351 模块，347 WSL2 + 18 Windows，**5,262 passed / 0 failed / 7 skipped**，总耗时骤降至 **132.2s（2 分 12 秒）**，累计较第 18 波 351.8s 提速 **219.6s / -62.4% / 2.66x**；Windows 关键路径由 148.6s 降至 **32.8s / -77.9%**；回执 `fe7ec21db6a3-246e88e72c81`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-181800-opt-wave31-assistant-security-termlens-deadcss

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@7c235842`，代码提交 `c48bd268`..`b295f5de`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **助手记忆/档案密钥拦截与纵深脱敏（`b295f5de`）**：`web_assistant_memory.py:patch_memory` 与 `web_assistant_profile.py:put_profile` 补齐 `_has_suspected_secret` 拦截（返回 `400 SECRET_DETECTED`），`assistant.py:answer` 对拼入系统提示词的 `memory_section`/`persona_section` 补充 `case_export._replace_secrets` 纵深脱敏；`assistant_profile.py:_single_avatar_grapheme` 限制长度 `<= 64`；`assistant_memory.py` 校验条目字段并捕获 `RecursionError`；`web_assistant.py:summarize_usage` 捕获 Windows 异常时间戳 `OSError`/`OverflowError`。
  - **助手工具 `.baton` 符号链接逃逸与扫描预算修复（`4a5089a6`）**：`assistant_tools_run.py:_validated_task_worktree` 检查 `.baton` 符号链接/联接并校验 `worktrees_resolved` 留在仓库内；`assistant_tools_repo.py:_search_repo_code` 改为惰性遍历并增加 2,000 文件 / 32 MiB 扫描预算；`_get_git_diff` 空允许文件回退改用 `--no-patch` 避免泄漏排除路径名。
  - **助手动作卡片终态状态机修复（`c48bd268`）**：`assistant_actions.py:refresh_card` 拒绝刷新 `executed`/`failed`/`dismissed` 终态卡片（返回 `409 CARD_NOT_REFRESHABLE`），阻断重铸 `pending` 与误写 `stale` 日志。
  - **前端术语卡片焦点与零引用死代码/死 CSS 清理（`bd1fa76c`、`dc9c784b`、`90b4c491`）**：`TermLensRoot.tsx` 点击「知道了」后在 `overlay.ts` 清理微任务之后恢复回退焦点；清理零引用导出 `CardFooter` 与 12 处零引用死 CSS 选择器（净删 117 行，保留 `DiagnosisDefaults.css` 375px 契约规则）。
- **验证**：
  - 前端全量（`90b4c491`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 256/256 文件 **4,463/4,463 passed**、`vite build` 8.88s 0 警告。
  - Python 双平台独立全量（`b295f5de`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（351 模块，347 WSL2 + 18 Windows，**5,273 passed / 0 failed / 7 skipped**，总耗时首次跌破 2 分钟至 **119.4s**，累计较第 18 波提速 **232.4s / -66.1% / 2.95x**；回执 `b295f5de2ff8-a22d3230ed39`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-182900-opt-wave32-108s-regression-panel-unattended

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@d875f051`，代码提交 `19249017`..`6e57c1d2`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **WSL2 20 路并发与长尾拆分（`19249017`、`698cd3c2`）**：`scripts/wsl_trial.py` 将 WSL2 默认并发提升至已支持的 `min(20, os.cpu_count() or 14)` 上限，`scripts/run_tests_parallel.py` 将 `test_repair_distribution` / `test_web_fullstack` 加入 `COLD_PRIORITY` 顶层；将 WSL2 两大长尾模块 `test_run_recovery.py`（67.3s）与 `test_unattended_dispatch.py`（73.7s）均衡拆分为 4 个并行模块（123/123 用例与断言 100% 保留）。
  - **Windows 补验精简与冲突引擎拆分（`1f4ff39e`）**：将 3 个跨平台模块中的 Windows 专属用例抽离至 `test_worktree_presets_windows.py`（6.9s）、`test_run_tests_parallel_windows.py`（0.8s）、`test_assistant_actions_workspace_windows.py`（3.4s），避免 Windows 重复跑 54 个已在 WSL2 通过的跨平台用例；拆分 `test_conflict_resolver_gate.py` 并行运行，Windows 关键路径降至 **27.7s**（累计较第 18 波 148.6s 提速 **81.4% / 5.36x**）。
  - **评审面板与无人值守边界修复（`6e57c1d2`）**：`panel.py:run_panel_phase` 专家 `gather` 循环改为重新抛出非 `Exception` 的 `BaseException`（`CancelledError`/`KeyboardInterrupt`/`SystemExit`），不再误吞为失败专家结果；`web_unattended.py:outlier` 增加跨工作区归属检查（返回 400 而非 `KeyError` 500）与 `lineup: null` 判空。
- **验证**：
  - Python 双平台独立全量（`6e57c1d2`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（357 模块，353 WSL2 + 19 Windows，**5,276 passed / 0 failed / 7 skipped**，总耗时降至 **108.0s（1 分 48 秒）**，累计较第 18 波 351.8s 提速 **243.8s / -69.3% / 3.26x**；回执 `6e57c1d2a5b6-4800c2ba7670`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-183700-opt-wave33-http-ssrf-dsh-conpty-lessons

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@c55591df`，代码提交 `e1297612`..`f9a41d00`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **HTTP 重定向防密钥外泄与异常容错（`e1297612`）**：`credential_verify.py` 与 `model_catalog.py` 改用 `add_unredirected_header` 阻断 30x 重定向转发 API Key，并在 `credential_verify.py` / `http_provider.py` 接入 `_SafeRedirectHandler` 拦截非 `http`/`https` 重定向（保留 `urlopen` 测试桩兼容），补充捕获 `http.client.HTTPException` / `ValueError` 与畸形 `auth_error_regex` 的 `re.error`。
  - **OpenCode SSRF 防护与配额解析 `RecursionError` 消除（`8643597a`）**：`opencode_api.py` 在 `OpenCodeModel.from_dict`/`_parse_model_entry`/`resolve_opencode_target` 校验 `base_url` 须为 `https` 且满足 `is_opencode_url`（不合法回退 `_default_base_url`），`_http_get` 捕获 `RecursionError` 并走 `_SafeRedirectHandler`，`fetch_models` 持 `_CACHE_LOCK` 消除磁盘缓存写竞态；`quota_parser.py` 将 `_walk_dicts` 改为显式栈迭代并为 `service_diagnostics` 增加 64 层深度上限。
  - **DSH 覆盖层转义、原子写与密文剥离加固（`b692263d`）**：`dsh_profiles.py` 改用 `json.dumps` 序列化 `!!js` 模型字面量阻断 `\'` 逃逸、改用 `atomic_replace` 原子写覆盖层、在任意缩进剥离 `apiKey`/`api_key` 及鉴权头，并将 `_DISCOVERY_CACHE` 封顶为 32 条 LRU。
  - **Windows ConPTY 清理防死锁（`aa63f17c`）**：`pty_quota_probe.py` 在 `_ConPtySession.close()` 与 `_open_windows_conpty` 中改为先关闭管道句柄再调 `ClosePseudoConsole`，最后关闭进程句柄。
  - **Waves 28–32 工程经验入库（`f9a41d00`）**：新增 5 条全新工程经验（`SAFE-005`、`SAFE-006`、`DATA-011`、`ENG-016`、`TEST-016`，经验库增至 **118 条**），通过 `search_lessons.py --build`/`--check` 与 `test_search_lessons` 9/9 校验。
- **验证**：
  - Python 双平台独立全量（`f9a41d00`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（357 模块，353 WSL2 + 19 Windows，**5,286 passed / 0 failed / 7 skipped**，耗时 **108.2s**，回执 `f9a41d00a8c1-ec870499e31a`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-184500-opt-wave34-win-which-race-recursion-signoff-mobile

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@e01d2006`，代码提交 `74a98c85`..`5394262f`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Windows `_which_without_curdir` 并发 `os.environ` 竞态与 `output_file` 边界修复（`7f65d057`）**：`cli_runner.py` 移除 Windows 下临时改写 `os.environ["NoDefaultCurrentDirectoryInExePath"]` 引发并发 `KeyError` 500 的写法，改为纯只读遍历清洗后的 `PATH` 与 `PATHEXT`；`read_output` 拒绝符号链接/重解析点并按 `MAX_CAPTURE_BYTES` 截断安全处理多字节 UTF-8 尾部。
  - **JSON 深层嵌套 `RecursionError` 与价格 URL 空白清洗（`5394262f`）**：`web_server.py`（`_setup_lineup`/`_json_object`，净增 0 行）、`evidence.py`（`summarize_output_text`/`_payload`/`_task_dependencies`）与 `scripts/search_lessons.py`（`load_index`）补齐 `RecursionError` 捕获，阻断深层嵌套 JSON 字符串触发 500 或污染引导会话；`pricing.py:_fetch_pricing` 在打开前规范化 `url.strip()`。
  - **前端签收轮询竞态、移动端模型选择与远程登录 IME 修复（`74a98c85`、`80817dc0`）**：`GuidedSignOffPanel.tsx` 为后台审批轮询增加单调 `reqSeq` 序号守卫并在终态立即置 `stopped = true`，同时在切换 `runId` 与打开修订时重置 `unsavedEditsBlock`；`MobileWorkbench.tsx` 改用函数式更新修复切换失败运行时旧 `retryModel` 闭包阻断自动选默认模型并补齐无障碍标签与 `aria-expanded`；`RemoteLoginView.tsx` 补齐 `busyRef` 同步防重入与 IME 组合态抑制提前提交。
- **验证**：
  - 前端全量（`80817dc0`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 256/256 文件 **4,469/4,469 passed**（25.17s）、`vite build` 8.80s 0 警告。
  - Python 双平台独立全量（`5394262f`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（357 模块，353 WSL2 + 20 Windows，**5,291 passed / 0 failed / 7 skipped**，耗时 **108.7s**，回执 `5394262fd2d2-541f81ac14f5`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-185700-opt-wave35-git-gpg-engine-lifecycle-app-i18n

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@ade5e865`，代码提交 `c65a6bd5`..`696e21ce`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Git GPG 签名隔离、stash 恢复与损坏联接加固（`c65a6bd5`）**：`git_ops.py:_integrate_commits` 压缩提交补齐 `-c user.name=VibeBaton -c user.email=vibebaton@localhost -c commit.gpgsign=false`；`create_backup_tag` 补齐 `-c tag.gpgSign=false`；`_restore_exact_bytes` 对 `PermissionError`/`OSError` 容错并重试去只读，保证已应用 stash 始终清理；`restore_stashed_changes` 放宽至 64 位 SHA-256；`remove_worktree` 对损坏 Windows 联接 `resolve()` 捕获 `OSError`。
  - **引擎分支回滚、负尝试数防护与取消排空（`696e21ce`）**：`engine.py`（净增 +10 行）新增 `_create_fresh_takeover` 在 `create_takeover_worktree` 失败时 CAS 回滚新建分支避免重试永久卡死；`_ProviderAuthExpired` 夹紧 `attempts=max(0, attempt - 1)`；`_execute_locked` 在取消子任务后先有界等待其完成清理再释放运行锁。
  - **前端登出容错、锁屏快捷键隔离与无障碍/i18n 防御（`9b870def`、`9266df13`）**：`App.tsx` 捕获 `signOutRemote` 失败并弹错、锁屏/移动端禁用全局快捷键且锁屏时关闭浮层；`GraphEditor.tsx:EditableField` 消除嵌套 `<label>` 改为 `<div>` + `htmlFor`/`useId()`；`i18n/runLimits.ts` 防御缺失 `usage`/非有限数值 `TypeError`；`i18n/liveEvents.ts` 与 `presets.ts` 拦截超界 `reset_at` 的 `NaN:NaN` 渲染并为全部字典查表补齐 `Object.hasOwn` 防止原型链键名碰撞。
- **验证**：
  - 前端全量（`9266df13`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,479/4,479 passed**（24.75s）、`vite build` 9.22s 0 警告。
  - Python 双平台独立全量（`696e21ce`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（357 模块，353 WSL2 + 20 Windows，**5,299 passed / 0 failed / 7 skipped**，耗时再刷新低至 **107.4s**，累计较第 18 波提速 **244.4s / -69.5%**；回执 `696e21ce1ebf-ba1e52c53faa`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +10、无超 1,500 行新文件）。


## 20261226-190400-opt-wave36-http-redirect-json-recursion-sweep

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@44ada61a`，代码提交 `a92d846d`..`38330837`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **全仓 HTTP 重定向与套接字清理收口（`a92d846d`）**：`studio_launcher.py` 为 `/api/health` 探针补齐 `_NoRedirectHandler`；`model_catalog.py`、`opencode_api.py`、`pricing.py` 在 `_SafeRedirectHandler.redirect_request` 拒绝非法重定向前显式关闭 `fp` 消除套接字泄漏，并修正 `model_catalog.py:971` 回退使用 `urllib.request.urlopen`。
  - **全仓剩余 `json.loads` / `raw_decode` `RecursionError` 收口（`38330837`）**：在 `cli.py`、`schemas.py`、`web_auth.py`、`brainstorm.py`、`diagnosis.py`、`review_parts.py`、`engine_repair.py`、`studio_settings.py`、`studio_storage.py`、`translation.py`、`studio_build.py`、`gates.py`、`cli_registry.py` 共 13 个模块 19 处解析边界补齐 `RecursionError` 捕获（**生产代码净增 0 行**，`brainstorm.py` 保持 1,495 行），彻底收口深层嵌套 JSON 击穿风险；同步确认前端全仓 XSS / `innerHTML` / `window.open` / `target="_blank"` 100% 干净。
- **验证**：
  - Python 双平台独立全量（`38330837`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（357 模块，353 WSL2 + 20 Windows，**5,305 passed / 0 failed / 7 skipped**，耗时 **106.3s**，回执 `38330837ee48-65d989ccbb79`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`brainstorm.py` 1,495 行）。


## 20261226-190900-opt-wave37-92s-regression-20s-vitest

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@d3fe61af`，代码提交 `8c706e4f`..`dd7ed2e9`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Python 双平台全量回归突破 95 秒（`8c706e4f`）**：`scripts/run_tests_parallel.py` 补齐 `COLD_PRIORITY` 涵盖全部 25 个 `>=10s` 与拆分慢模块（消除 `test_run_recovery_milestones` 15.5s 独自尾跑），并将 `test_conflict_resolver_merge.py` 按自然边界拆分为 `test_conflict_resolver_merge.py`（2 个全流水线用例，22.3s）与 `test_conflict_resolver_merge_direct.py`（3 个直接合并用例，8.9s，100% 保留全部用例与断言），同步登记入 `scripts/run_wsl_regression.py` Windows `supplemental` 与 `HEAVY`。
  - **前端全量 Vitest 提速至 20s（`dd7ed2e9`）**：`web/vitest.config.cts` 启用 `pool: 'threads'` 并通过 `poolMatchGlobs` 将仅有的 2 个修改环境变量文件（`AssistantSettings.test.ts`、`launchShell.build.test.ts`）隔离至 `forks`。
- **验证**：
  - Python 双平台独立全量（`8c706e4f`，后续提交仅改 `web/vitest.config.cts`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,305 passed / 0 failed / 7 skipped**，总耗时骤降至 **92.1s（1 分 32 秒）**，累计较第 18 波 351.8s 提速 **259.7s / -73.8% / 3.82x**；Windows 关键路径降至 **22.3s / -85.0% / 6.66x**；回执 `8c706e4f7278-a3b138bf5794`）。
  - 前端全量（`dd7ed2e9`）：连续 2 轮 `vitest run` 零抖动通过（257/257 文件 **4,479/4,479 passed**，**20.02s / 21.62s**）、`tsc --noEmit` 0 错误、`vite build` 0 警告。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-191900-opt-wave38-pkg-scripts-lessons4

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@9d36ce61`，代码提交 `247d14af`..`c45f9549`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Wheel 打包修复与 SPDX 许可证迁移（`247d14af`、`c45f9549`）**：新增 `scripts/_build.py`（`BuildPy` 保持 `src/vibebaton/` 零第三方静态导入红线）并通过 `pyproject.toml` `[tool.setuptools.cmdclass]` 排除 `vibebaton._assets` 中的根目录 `conftest.py`（37 个数据文件完整保留）；迁移 `license = "MIT"` + `license-files = ["LICENSE"]` 消除 2027-02 废弃 `SetuptoolsDeprecationWarning`；`scripts/clean_worktrees.py` 补齐 `state_json` `TypeError`/`AttributeError`/`RecursionError` 容错；`scripts/launch-studio.ps1` 修复盘符根目录末尾反斜杠引号转义。
  - **Waves 33–36 工程经验入库（`d62a9870`）**：新增 4 条不重复工程经验（`HTTP-010`、`WIN-021`、`GIT-007`、`SAFE-007`，经验库增至 **122 条**），通过 `search_lessons.py --build`/`--check` 与 `test_search_lessons` 9/9 校验。
- **验证**：
  - Python 双平台独立全量（`c45f9549`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,306 passed / 0 failed / 7 skipped**，耗时 **92.7s**，回执 `c45f95498092-61407548626f`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-192500-opt-wave39-fe-storage-hold-web-api-guards

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@96a34877`，代码提交 `44c2792c`..`5b43ad51`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **前端受限存储容错与设置页观察器清理（`44c2792c`）**：`web/src/engine/attentionAlerts.ts` 将 `window.localStorage` 从默认参数表达式移入 `try/catch`，修复隐私/受限存储环境下的挂载期未捕获 `SecurityError`；`web/src/components/settings/SettingsCentre.tsx` 在 `holdInView` 中引入模块级 `stopHold`，在二次跳转或 `SettingsContent` 卸载时取消旧的 `ResizeObserver`/`MutationObserver`/滚动监听与 6 秒定时器，并补齐 `typeof MutationObserver === 'undefined'` 兜底。
  - **WebServer 写接口工作区、结构与远程权限加固（`5b43ad51`）**：`src/vibebaton/web_server.py`（净增 +6 行）补齐 5 处防护：`_put_guided_session` 对 `workflow`/`team` 做 `isinstance(..., dict)` 校验（`workflow: null` 返回 400 而非 500）；`_put_config_limits` 统一走 `_config_request` 校验并剥离 `expected_workspace`；`_post_brainstorm_confirm` 在 `config_lock` 内通过 `_blueprint_workspace(payload)` 绑定工作区；`_post_cli_registry_scan` 对远程请求传入 `repo_path` 返回 `403 LOCAL_DESKTOP_ONLY`；`_LOCAL_DESKTOP_ONLY_HANDLERS` 补齐 `_put_anthropic_workspace` 与 `_put_studio_settings`。
- **验证**：
  - 前端全量（`44c2792c`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,482/4,482 passed**（20.60s）、`vite build` 9.62s 0 警告。
  - Python 双平台独立全量（`5b43ad51`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,310 passed / 0 failed / 7 skipped**，耗时 **93.3s**，回执 `5b43ad515bd6-3a49c79b8c70`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +6、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-193800-opt-wave40-sse-revocation-db-indexes-fe-settings

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@1fc358f6`，代码提交 `9ab4e8de`..`4a246074`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **助手 SSE 远端撤销实时中断与查询鉴权顺序修复（`9ab4e8de`）**：`web_assistant.py:post_chat` 的 `emit()` 每次发帧前检查 `_stream_access_revoked()`，远端会话被吊销或关闭远端访问时立即停止生成并关闭连接；`get_usage` 对超长 `days`（如 4301 位数字）前置长度校验返回 400 而非 500；`web_server.py:_dispatch`（净增 0 行）将 `_expected_workspace_query` 后置到路由匹配及 `_LOCAL_DESKTOP_ONLY_HANDLERS`/`_remote_auth_required` 之后，避免未认证请求先报 400。
  - **SQLite 查询计划优化、写锁消除与跨工作区隔离（`4a246074`）**：`db.py` 升级 `_SCHEMA_USER_VERSION` 至 2，新增 3 个部分索引（`idx_milestones_running`、`idx_events_run_activity`、`idx_runs_parent`）；修复 `_init_schema` 快路径因遗漏 `merge_intent` 排除与未按 `self.workspace` 限定 `phase_receipts` 导致只读打开永久加 `BEGIN IMMEDIATE` 写锁；多 `kind` 事件查询统一走 `_query_events_by_kinds` `UNION ALL` 命中 `idx_events_run_kind`（实测 45.8x 提速）；`get_last_activity_ts`/`get_last_activity_timestamps` 命中覆盖索引（实测 239x 提速）；`get_events_after`/`get_run_progress_counts` 传 `run_ids` 时补齐 `self.workspace` 隔离；`_run_repair_states` 消除循环 N+1 查询；补齐 `tests/test_db_indexes.py` `EXPLAIN QUERY PLAN` 回归断言。
  - **前端设置页 5 处切工作区竞态、焦点与计数修复（`b631ca8c`）**：`WorktreePresetsSettings.tsx` 切换 `client`/工作区时重置 `seeded` 与草稿并核验 `writeProjectCache` 返回值；`Notifications.tsx` 与 `SceneModeSettings.tsx` 切工作区清空旧态并按序列号拦截过期在途保存/测试回写；`settingsDrafts.tsx:SettingsSaveBar` 在表单阻塞离开时聚焦「留下」按钮而非禁用的保存按钮，恢复 `Escape` 关闭提示；`ProviderTools.tsx` 已连接数计入仅自定义提供方就绪场景。
- **验证**：
  - 前端全量（`b631ca8c`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,487/4,487 passed**、`vite build` 8.77s 0 警告。
  - Python 双平台独立全量（`4a246074`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,317 passed / 0 failed / 7 skipped**，耗时 **93.8s**，回执 `4a2460743be0-ad40c7b42b5e`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-194800-opt-wave41-cli-boundaries-fe-drawers

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@53ea46b9`，代码提交 `f7a7060a`..`0a63300f`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **CLI 错误边界与非 UTF-8 控制台加固（`0a63300f`）**：`src/vibebaton/cli.py`（1,489 行，守住 1,500 行红线）补齐 7 处防御：提取 `_load_store_or_report` 捕获 `(OSError, ValueError, KeyError, sqlite3.Error)` 覆盖 `doctor`/`daemon`/`status`/`resolve`/`report`/`export-case` 并在 `cmd_run` 补 `KeyError`；`cmd_resolve` 显式拦截不存在运行与 `READY_FOR_FINAL_GATE` 返回退出码 1（同时保留 `record_human_decision` 精确路径批准的 `ValueError` 契约）；`cmd_doctor --role` 捕获未知角色 `KeyError`；`run_notify_test` 显式 `--config` 缺失不再静默回落默认配置且拦截损坏配置；`cmd_ui` 校验端口 `0..65535` 并捕获 `(ValueError, OSError, OverflowError)`；`cmd_init`/`cmd_report`/`cmd_export_case`/`cmd_sandbox` 补齐路径写入 `OSError` 退出码 1；抽取 `_reconfigure_stdio()` 在 `main()`（非 `mcp`）及 `cmd_status`/`cmd_report`/`_print_open_decisions` 统一生效。新增 `tests/test_cli_error_boundaries.py`（21 条用例）。
  - **前端引导抽屉与弹窗异步隔离（`f7a7060a`）**：`RecoveryDialog.tsx` 在 `client` 置空时递增 `sequence` 并清空旧 `plan`/`notice`，刷新按钮在执行中禁用；`ContextDrawer.tsx:useOverviewEvents` 在全量 `getRun` 失败时回落至窗口内事件，避免延期项与计划检查永久卡死；`ContextDrawer.tsx:RunDecisionPanel` 按 `draftKey` 隔离提交态、错误提示与草稿清理；`FailureDiagnosisDialog.tsx` 按 `client` 隔离可选模型列表与当前选中模型。
- **验证**：
  - 前端全量（`f7a7060a`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,492/4,492 passed**、`vite build` 8.80s 0 警告。
  - Python 双平台独立全量（`0a63300f`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,327 passed / 0 failed / 7 skipped**，耗时再刷新低至 **91.7s（1 分 31 秒）**，累计较第 18 波提速 **260.1s / -73.9%**；回执 `0a63300ffa02-88bfb7ac8e35`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`cli.py` 1,489 行）。


## 20261226-195800-opt-wave42-report-asst-launchbar-vitest

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@cf38017d`，代码提交 `b11c4b96`..`d7480249`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **助手记忆时间戳规范化与卡片取消幂等（`b11c4b96`）**：`assistant_memory.py:_timestamp` 捕获非法 ISO 字符串、将无时区与非 UTC 偏移时间统一转为 UTC `Z` 避免 `TypeError`/`ValueError` 500 与排序错乱；`assistant_actions.py:dismiss_card` 仅在卡片真正从 `pending -> dismissed` 时调用 `sessions.note_card_outcome`，消除重放与竞态重复写入 `_prompt_history`。
  - **在途评审配对、发车栏替换竞态与 Vitest `test.projects` 迁移（`d7480249`）**：`report.py:derive_in_flight_review` 为缺失 `call_id` 的旧事件补齐 `(actor, role, task_id, milestone_id)` FIFO 配对并识别引擎全部 `_REVIEW_PURPOSES`；`GuidedLaunchBar.tsx` 在 `runReplace` 的 `finally` 改用 `if (active())` 防止旧替换解开新替换锁，工作区/弹窗关闭时递增 `replaceEpoch`，并在 `updateSceneMode` 返回后校验工作区一致再回调 `onSceneModeUpdated`；`web/vitest.config.cts` 将废弃的 `poolMatchGlobs` 迁移为 `test.projects`（`threads` + `forks`），彻底消除 Vitest 3.2.7 弃用警告且保留只读 `node_modules` 兼容。
- **验证**：
  - 前端全量（`d7480249`）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,495/4,495 passed**（零 `DEPRECATED` 警告）、`vite build` 0 警告。
  - Python 双平台独立全量（`d7480249`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,331 passed / 0 failed / 7 skipped**，回执 `d7480249b797-a6fbc8d922d0`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-200300-opt-wave43-repair-path-reviewparts-asst-drag

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@12620143`，代码提交 `a4265bd8`..`c6b0a4e7`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Windows 修复授权路径归一与分片审核截断守卫（`a4265bd8`，0 净增生产行）**：`engine_repair.py:399`（`_launch_repair_authorization`）将裸字符串比较改为 `_engine.rr._same_workspace_path(...)`，修复 Windows 盘符大小写、斜杠方向或 `\\?\` 扩展前缀差异导致静默撤销全部修复授权与升档权限；`review_parts.py:60`（`_sections`）将 `text[cursor]` 改为切片 `text[cursor:cursor + 1]`，截断/不匹配 `artifacts` 统一抛 `SplitError` 而非未捕获 `IndexError`。
  - **助手浮窗拖拽清理（`c6b0a4e7`）**：`web/src/components/assistant/AssistantRoot.tsx` 对齐 `finishResize` 补齐 `finishMove`、`window.blur` 监听及 `useLayoutEffect([open, outlet, finishMove])` 清理，修复拖拽中途按 `Escape`/`Ctrl+/` 关闭或窗口失焦后 `moving` 引用残留导致触控永久无法拖动、桌面首次拖动失效并误写旧位置。
- **验证**：
  - 前端全量（`c6b0a4e7`）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,497/4,497 passed**、`vite build` 0 警告。
  - Python 双平台独立全量（`c6b0a4e7`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,333 passed / 0 failed / 7 skipped**，耗时 **95.4s**，回执 `c6b0a4e78368-0e05ebaac189`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`engine_repair.py` +0）。


## 20261226-201100-opt-wave44-handoff-workflow-planlint

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@ddb53d50`，代码提交 `9a3bf9c0`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **工作流推荐、接管事务与计划重叠修复（`9a3bf9c0`）**：
    - `workflow_recommend.py`：`rescan_auth_decision` 与 `build_readiness_snapshot` 改用 `cli_registry._driver_provider_ids(driver)` 匹配动态发现的 DSH 提供方（不再绕过 `scan_result`/`dsh_refs` 回落到子进程探测）；`chosen_role_specs` 先将 `ready` 物化为 `set` 避免消耗单次迭代器。
    - `handoff.py`：向 `inspect_handoff` 透传可选 `_conn`，使 `prepare_takeover_worktree(..., _conn=conn)` 在未提交写事务内也能读取刚写入的 `handoff_worktree_prepared` 事件与正确 `baseline_sha`；`release_takeover` 在分离 `HEAD` 前先校验 `git_dir` 非空，且 `_OWNER_MARKER` 缺失时仍落盘 `_RELEASED_MARKER`。
    - `plan_lint.py`：`_paths_overlap` 在一侧为目录前缀、另一侧为目录内通配符（如 `src/foo/` 与 `src/foo/*.py`）时正确返回重叠。
- **验证**：
  - Python 双平台独立全量（`9a3bf9c0`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 21 Windows，**5,338 passed / 0 failed / 7 skipped**，耗时 **92.9s**，回执 `9a3bf9c0ffd0-81903979ca0f`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-202100-opt-wave45-asst-rfc-winicon-lessons5

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@210258c8`，代码提交 `1943e3f9`..`6d266a41`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **全仓剩余后端模块收口 5 项修复（`6d266a41`）**：
    - `assistant_profile.py`：新增 `_comparable_path()` 归一化 Windows `\\?\` / `\\?\UNC\` 扩展路径与 `normcase`，堵住 `profile_path_available()` 工作区与敏感路径冲突绕过。
    - `assistant_transport.py`：`_read_stream()` 累计已读字节并以 `response.readline(remaining + 1)` 强制执行 `_MAX_RESPONSE_BYTES`（16 MiB）上限，消除无界内存风险。
    - `assistant_telemetry.py`：`CostTotal.add()` 拒绝非有限值并校验加法结果 `math.isfinite`，防止 `1e308 + 1e308 = inf` 污染缓存并击穿严格 JSON 序列化。
    - `rfc_checker.py`：`extract_boundary_sections` 改用 `_atx_heading_level(line)`，修复制表符缩进标题层级算为 0 导致的章节吞并/截断。
    - `windows_icon.py`：引入 `_state_lock`，将 `_close_stop_event()` 与 `release_icons()` 移至 `_run_loop` `finally`，`stop()` 超时后不再并发关闭仍在使用的句柄或销毁 `HICON`。
  - **第 37–44 波 5 条新工程经验入库（`1943e3f9`）**：新增 `ENG-017`、`WIN-022`、`UI-022`、`SAFE-008`、`DATA-012`（经验库增至 **127 条**），通过 `search_lessons.py --build`/`--check` 与 `test_search_lessons` 9/9 校验。
- **验证**：
  - Python 双平台独立全量（`6d266a41`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 22 Windows，**5,343 passed / 0 failed / 7 skipped**，耗时 **96.9s**，回执 `6d266a417825-41b74f97c0c6`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-202400-opt-wave46-scripts-overlap-90s-regression

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@4977f720`，代码提交 `536ee636`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **回归脚本 3 项缺陷修复（`536ee636`）**：
    - `scripts/run_tests_parallel.py` & `scripts/run_wsl_regression.py`：`parse_options()` 区分显式与默认 `-j`/`--heavy-jobs`，委托至 WSL2 全量时不再将 Windows 默认 `-j 8 --heavy-jobs 4` 误传给 WSL2。
    - `scripts/wsl_trial.py`：写入 13+ MB packfile 与读取 stdout 时捕获 `BrokenPipeError`/`OSError` 与 `JSONDecodeError`，确保早期退出时正常回落并展示 `guest.err` 诊断。
    - `scripts/wsl_trial_guest.py`：3 处 `os.killpg()` 捕获 `ProcessLookupError`，避免子进程组刚退出时在清理阶段丢弃已通过的测试结果。
  - **双平台并发重叠执行（`536ee636`）**：`scripts/run_wsl_regression.py:dual_report` 将 8 个静态已知 Windows 模块（4 个 `NATIVE` + 4 个 `conflict_resolver`）以 `-j 4 --heavy-jobs 2` 与 WSL2 并发执行，WSL2 完成后仅补跑动态跳过的 14 个模块并按现有批合并结构合入 `report.json` 与哈希清单；`MAX_WSL_JOBS` 提升至 24（同步更新 `regression_proof.py` 与测试）。
- **验证**：
  - Python 双平台独立全量（`536ee636`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 22 Windows，**5,348 passed / 0 failed / 7 skipped**，耗时再刷新低至 **90.8s**，累计较第 18 波 351.8s 提速 **261.0s / -74.2% / 3.88x**；回执 `536ee636e752-e6783c977856`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-205100-opt-wave47-cross-module-lifecycle-api-contracts

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@b5ada7b3`，代码提交 `e3252060`..`49cf68a6`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **跨模块状态机与恢复链 3 项修复（`49cf68a6`）**：
    - `web_recovery.py`：`_plan()` 将 `milestone_recovery.STARTED` 守卫前置至 `info["can_return"]` 之前，防止 `milestone_recovery._repair` 验后失败的 AI 提交被误判为可交还的就绪人工交接。
    - `milestone_recovery.py` & `db.py`：新增 `DEFERRED = "milestone_recovery_deferred"` 事件并在 `_RepairersLimited` 与 `_ProviderAuthExpired` 退出接管后发射，消除驳回 `unfinished_write` 或批准 `auth_expired` 恢复时触发 `milestone_recovery_conflict`；`_fail_running_milestones()` 同步将无待决事项、无 `merge_intent`、无 `review_wait` 的孤立 `WAITING_HUMAN` 里程碑收口为 `FAILED`。
    - `engine.py`（+12 行）：`return_handoff_run` 后 `cleanup_takeover_worktrees` 失败时，若最新 `failure_retried` 为 `mode == "handoff"`，改暂停运行并发提醒（保留已提交交接成果）而非把运行标成 `FAILED` 留下 `PENDING` 里程碑。
  - **前后端 API 契约 2 项修复（`e3252060`）**：
    - `web/src/components/guided/MobileWorkbench.tsx`：`submitFinalize` 对 `'revise'` 同步绑定 `targetInfo.workspace`，且无人值守运行先请求 `previewUnattended({ parent_run_id, expected_workspace })` 并附带 `unattended: { confirmation }`，修复手机端无人值守修订必报 `409 UNATTENDED_PREVIEW_CHANGED`。
    - `web_server.py`（净增 0 行）& `web_assistant.py`：`GET /api/assistant/chat/:session_id/telemetry` 透传并校验 `expected_workspace`，失配返回 `409 WORKSPACE_CHANGED`、非法 JSON 返回 `400`。
- **验证**：
  - 前端全量（`e3252060`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,499/4,499 passed**、`vite build` 9.29s 0 警告。
  - Python 双平台独立全量（`49cf68a6`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 22 Windows，**5,354 passed / 0 failed / 7 skipped**，回执 `49cf68a6936e-bef73d7e3145`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +12、无超 1,500 行新文件）。
## 20261226-190607-studio-ux-01

- 2026-12-26 19:06 PST。在独立工作树 `VibeBaton-wt-ux-1226`、分支 `ux/studio-1226` 从 `44ada61a` 开始。用户授权直接探索并持续实施体验和流畅度优化，保留原有能力。主工作区与其他运行独立。
- 本轮先处理签收变更浏览、批注定位和稀疏分组。范围及验证见 [RFC](docs/RFC_STUDIO_UX_01.md)。本地证据目录 `D:\Projects\VibeBaton-ux-evidence-1226` 的 `base-diff.json` 是合成样本、Chrome 无头浏览器、生产模式 React 的隔离组件实测。2,000 文件加 20,000 行样本开合另一文件中位 170.2 ms，10,000 文件与 10,000 任务一对一分组中位 1,589.4 ms。前者包含布局，后者只计函数。
- 状态为进行中。已核对启动配置、独立分支、经验库、计划图与 RFC，接下来执行自举、验收门禁和浏览器复测。保留最初基线与本地提交，未合入、推送或重启。

### 20261226-193821-studio-ux-nav

- 2026-12-26 19:38 PST。自举 `run-20261226-190635-815e6a167f454093bfc9724aa656b13f` 由 `136076a7` 生成 `9ac9820e`，候选 `e40fb193` 与结果树一致。宿主用 `ux/studio-combined-1226` 整理本轮各项交付，保持 main、其他会话和全局配置不变。
- 新增签收变更按路径定位、批注跳行，任务分组按关联索引，保持其他文件表格不重绘。运行、基线和结果变更会重置搜索。涉及 SignoffDiffViewer、GuidedSignOffPanel、signoffAnnotations、SignOffFileActions、文案、样式和回归。最初里程碑评审客户端两次无法读取清单（Windows 沙箱服务不可用），在原候选上改用独立 Sonnet 5.6 重新评审通过。未豁免、未执行用户签收或合入主分支。
- 六项门禁通过。位置表、类型检查、257 个前端文件 4,490 项、生产构建、生产净减 3 行且含测试持平。WSL2 353 模块和 Windows 20 模块合计运行 5,306 项，跳过 7 项，报告目录 `e40fb193694d-e2c1c5130414405ea094825716ed3d8f`，报告 SHA256 已与回执核对。前端测试存在现有模拟环境的 animateMotion 大小写提示。
- 同一 Chrome 隔离组件基线与结果见证据目录 `base-diff.json`、`nav1-diff.json`。10,000 个文件一一对应 10,000 个任务，纯分组中位从 1,589.4 ms 到 4.4 ms。已展开 20,000 行时切换其他文件从 170.2 ms 到 18.9 ms。新版本首次打开整个大文件仍需 1,359.9 ms，后续继续处理。
- 同一提交内容的生产构建、临时工作区与 Chrome 实点见 `nav1-studio-nav.json`。46 文件下验证中英深浅、回车和输入法、特殊路径、40 个命中列 20 项、二进制、延迟读取 1,600 行、任务重复归属、点击批注回到第 310 行、折叠和刷新后恢复未保存文本。375px 实际使用独立移动工作台，已在该页面检查验收信息。关闭临时页有未读完请求导致 Windows 10053，浏览器无脚本错误。自举处于 READY_FOR_FINAL_GATE，已自测，待用户验收。回退可从 `136076a7` 对照该阶段单独提交。

## 20261226-194048-studio-ux-live

- 2026-12-26 19:40 PST。用户授权的持续体验改进。以 `136076a7` 为共同起点，独立工作树及各轮候选规范均与主工作区隔离。
- `ux/studio-live-1226`，RFC 02 `7f854780`，自举 `run-20261226-191257-82bde49e724a4bc7b17784f3fc36bf1d`。两次执行器受 Windows 沙箱服务故障阻塞。宿主在引擎接手树提交 `58ff11bd`、`ca39812f` 和 `260f3f82`，经项目本地交还和续跑流程验证，初次无桌面会话 HTTP 请求被拒绝且未修改状态。交接改为索引并复用回执，实时事件仅在同一运行且逐字段相等时共享。过期快照、窗口和所有权规则保留。
- 39 个事件的读取探针从 8,170 次失败至满足 585 上限，WSL2 单例通过。对旧版生成 3,000 组合成历史逐项对比通过。400 任务 HTTP 中位 708.47 ms 至约 64 ms，响应均为 1,356,475 字节。时间线复用用例先失败后通过，旧时间格式化测试要求重复计算 1 次，已收紧为 0 次并验证切换语言。Chrome 同一 200 行窗口追加事件从 15.3 ms 至 2.4 ms，仅改任务从 14.1 ms 至 0.7 ms。双语实测保留翻看位置、展开状态、未读数和键盘返回最新项。证据见 `handoff-equivalence.log`、`base-handoffs.json`、`next-handoffs.json`、`timeline-*.log`、`base-dock.json`、`live2-dock.json` 和 `live2-45-studio-live.json`。状态为自举复核中。
- `ux/studio-nav-1226`，RFC 03 `1454b7c8`，自举 `run-20261226-193028-42a9e2e115cb415fbe9b7e535756d718`。按当前工作区的施工和验收快照接入任务搜索。原版 Ctrl+K 搜索 T00042 无命中。独立里程碑评审指定本机可用的 Sonnet 5.6，避免已知运行故障。
- `ux/studio-updates-1226`，RFC 04 `303e615b`，自举 `run-20261226-194047-5ba866ea4b2f413dab0a7d03f6a7fb9a`。生产构建下对 80 任务的已截断窗口追加 3 条纯进度，旧版重复读取 3 次完整历史和 3 次交接，前者由失败恢复摘要触发。证据见 `live2-80-profile.json`。两项均在施工，待门禁、交互和集成复测。各期可从上述独立分支起点回退，未改用户现场或推送。

## 20261226-195536-studio-ux-review

- 2026-12-26 19:55 PST。对照 02 与 03 的独立评审、结果树和里程碑回执后，分别以 `1a6fb525`、`2f4f6a4e` 整合到本地 `ux/studio-combined-1226`。两次运行均停在 READY_FOR_FINAL_GATE，保持用户签收权，主工作区与用户的服务不变。
- 02 候选 `260f3f82`，结果 `1cd6185d`。门禁通过，前端 4,480 项，Python 5,307 项（跳过 7 项），生产 -53 行、含测试 -1 行。报告 `260f3f82543d-380bebb41cd6449fbaf732228ba1e4f0`。整合后用同组数据复测 20 至 1,250 个任务，五档交接结果 SHA256 逐档与旧版一致。最大档 8,752 个事件生成 3,750 条交接，由约 5,559 ms 至独立版 55.7 ms、整合复测 79.5 ms。400 个任务 HTTP 复测 66.54 ms，见 `combined2-handoffs.json`。
- 03 候选 `5786272a`，结果 `9301e62c`。门禁通过，前端 4,506 项，Python 5,306 项（跳过 7 项），生产持平、含测试 -7 行。报告 `5786272aed28-b7c2d3886c694f56a8ae769ef073dec2`。两轮均核对位置表、类型、构建和体量，以及 WSL2 353 模块、Windows 20 模块的报告哈希。Chrome 实点两种语言、施工与验收的 Ctrl+K、标题和任务 ID、鼠标及键盘选择、输入法、退出和工作区隔离，见 `jump3-palette-results.json`。选择后详情正常，远端节点没有随之进入视野，深链接也能复现，手动定位有效。
- 05 在独立树 `ux/studio-canvas-1226` 从 `d49a32b5` 发车，`run-20261226-194641-124056ead35547d5aca3840d1eefe07a`。核验真实 React Flow 尺寸、远端定位及平移保持，并优化交接连线匹配。旧版 400 条边读取 80,200 次记录编号，见 `base-edges.json`、`baseline-camera-link62.json`、`jump3-camera-search62.json`。
- 06 在独立树 `ux/studio-diff-1226` 从 `67f24c88` 发车，`run-20261226-195036-9b6e244fd81e46d484844bdf618e8daa`。检查两万行变更首屏、读完、跨块批注与长行滚动。隔离原型发现直接限制布局会裁掉屏外长行，已把完整行保留列为验收条件。04 至 06 均在进行。02 与 03 已自测，待用户验收。要单独回退时可对照原合并父提交和各自结果树。

## 20261226-200659-studio-ux-canvas

- 2026-12-26 20:06 PST。本地 `ux/studio-combined-1226` 合入 05 的实际结果树 `e9990ddd`，合并提交 `31a0810a`。等同评审候选 `7dbd25e4` 和 Chrome 试验构建 `e391d2ea`。自举处于 READY_FOR_FINAL_GATE。位置表、类型、4,481 项前端、构建、预算（生产和合计各 -1）、双平台 5,306 项（跳过 7 项）通过。报告 `7dbd25e42c5b-a79376d45b7e4360bd0ced8a8a88f417` 与回执 SHA256 一致。
- 05 为只读画布保留 React Flow 真实尺寸，仍按原规则定位等待、失败、活动节点；连线索引保留首条编号和严格 true 语义。Chrome 62 个任务，深链接、列表和 Ctrl+K 均将远端 T00042 移至可见范围。手动平移后推送进度，位移保持不变。点击定位回当前任务，显式减弱动效也验证。最初夹具同时写了末任务通过事件和运行中状态，画布依据通过事件定位到评审，已另建活动任务夹具复测。证据 `canvas5-camera-link62.json`、`canvas5-camera-list62.json`、`bundle5-camera-search62.json`。400 条边读取编号 80,200 → 400 次，1 万条边匹配 582.9 → 8.2 ms，见 `canvas5-edges.json`。本项已自测待用户验收，可根据本期合并提交回退。
- 04 首次里程碑前端失败 26 项，含 App 首项懒加载超时及其后续错误、EvidenceMatrix 对旧调用形式的断言。引擎正在复审修复。Chrome 80 个任务上逐条推送三次进度，额外完整历史和交接从各 3 次减至 0。混合角色、门禁回执、任务变更、单次写入 205 条记录时均重取交接。分开写入会在多次推送间保留窗口，已另用原子批量写入验证缺口。详见 `updates4-80-updates.json`、`live2-80-updates.json`。
- 06 试验构建含两万行与单个超长行的样本，Chrome 显示首批约 45 ms，全量到齐约 965 ms。已试查找、复制、窄屏和批注。原生查找触发额外排版，预热分块耗时长，关闭优化会使首开产生数十个长任务，暂不采用。见 `pl6-heavy.json`、`pl6-native-find.json`，待验证正式候选。
- 07 基线和分支 `e9990ddd`、`ux/studio-relay-1226`，规范 `2d418fbf`，自举 `run-20261226-200446-ab1f8f57cb144a749824af07fe99b186`。300 个任务推进纯进度时，同内容重绘中位 34.3 ms，检查传给 React Flow 的最终元素复用与选择、测量、状态和等候标记的更新。见 `canvas5-relay.json` 和 `live2-300-studio-live.json`。04、06、07 在进行中。

## 20261226-202158-studio-ux-updates

- 2026-12-26 20:21 PST。04 施工按需请求的结果 `e6f7965a` 与评审候选 `cba993bf` 同树。通过位置表、类型检查、257 个文件 4,480 项前端、生产构建、预算（生产 -1、含测试 -9）、双平台 5,306 项（跳过 7 项），已核对报告 `cba993bf7968-6d09890e4a644f228a9f279fb481a9ef` 哈希。自举停在 READY_FOR_FINAL_GATE。
- 宿主逐项核对任务 `a034437e` 的原范围和引擎修复。修复比任务多了两份测试文件。保留 EvidenceMatrix 对新调用方式的检查及 GuidedWorkbench 实际调用的客户端、运行号验证。App.test 的设置页预加载与这次行为无关，合并到本地 `f6739158` 时排除其 3 行，保持原先懒加载。整合分支 App、EvidenceMatrix、GuidedWorkbench 共 245 项通过，详见 `combined4-app.log`。原里程碑回执仅对应候选，最终分支另测。04 已自测，待用户验收，回退参考 `52f5dd62`。
- 06 初次评审要求修复全角和制表符的宽度，以及逆向跨段选择时取消后的焦点。用 Chrome 复现中部中文行预留 7,174 px、实际 12,147 px，以及先选 5200 后 Shift 选 3300 再重开时取消的焦点丢失。`5cc762cf` 实测中文、制表符、截断行三类离屏前后宽度稳定，焦点回到 3300。两万行校验覆盖整段复制、长行、批注、草稿和两种主题。调整浏览器脚本使用复用组件的 role=radio 仍核对四向键和两种视图。临时项目清理曾有 WinError 32，已等待请求线程退出后再清理并检查子进程退出码。见 `diff62-extremes.json`、`diff62-heavy.json`、`diff62-studio-nav.json`。04 与 06 的正式整合另测。
- 07 早期候选 `6fc6164a` 在 300 个任务下推进纯进度渲染中位 5.7 ms。另测发现空交接编号会误亮无映射的面板边，旧版未出现。保留 `edgeguard5-edges.json`、`edgeguard7-edges.json` 对比，本项须修复后整合。
- 08 在 `ux/studio-events-1226` 从 `5eabb8e4` 发车，`run-20261226-201133-5c5ce3076c0346f692b4103b36c8e548`。时间线 200 条在中文常规高度约 39 屏，增加当前列表双向查找。09 在 `ux/studio-snapshot-1226` 从 `87803c64` 发车，`run-20261226-202149-b41d71c12cac45d082a724b087b6d06e`。30,006 条合成事件的默认 GET 和总览两次各 13,697,987 字节。保留默认与完整历史读取，验证只按需减小展示传输。见 `bundle5-zh-find-before.json`、`before9-snapshot.json`。06 至 09 在进行中，未改主工作区或发布。

## 20261226-204005-studio-ux-review

- 2026-12-26 20:40 PST，宿主在 `ux/studio-combined-1226` 本地合入 06 的结果 `760429f3`，与复审候选 `68cd4ac8` 同树，合并提交 `4b2979bf`。复审已还原无关的三处证据面板文案，改为复用变更原因徽标的测试准备。位置表、类型、257 文件 4,499 项前端、构建、预算（生产 -67、总量 0）和双平台 5,306 项（跳过 7 项）通过，已核对 `68cd4ac85fc2-9d2d091d7c1147ccbc61c208c5c375d5` 报告哈希。自举处于 READY_FOR_FINAL_GATE，本地已自测待用户验收，回退参考 `db5e5f91`。
- Chrome 生产构建、临时 Git 项目，打开 20,000 行的延迟文件。3 轮首次显示中位 2,114 → 294 ms，全部到齐 2,147 → 1,529 ms。修复宽度和反向焦点的构建三轮加载均无 50 ms 以上长任务。中文浅色与英文深色都能在加载中输入、恢复草稿、到达第 19,998 行批注、折叠取消。见 `nav1-20000-speed.json`、`diff62-20000-speed.json`、`diff62-20000-large.json`。复审后仅改无关区文案还原和测试辅助，最终合并构建另验。10 从该结果出发准备文件内定位，独立规范 `68e10a59`。
- 07 复审发现异步加载厂商显示名后仍复用旧名，停在 WAITING_HUMAN，未批准扩大至三个额外文件。Chrome 对同一自定义渠道注册前后及下一次快照重绘检查，`canvas5-provider.json` 正常，`relay72-provider.json` 仍为旧名，选错类型也会高亮。另有 `relay72-edges.json` 空 id 错误显示。07 候选不合入。11 在独立 `ux/studio-relay-live-1226` 从 07 的原始规范与干净代码重新自举，仅限原六个文件，规范 `69da5c77`，`run-20261226-203848-924c436d2b1443d99d57753097365994`。
- 08 中英文查找命中、回车前后跳转、组合输入、原文展开、下一个新事件保持位置等通过。底栏缩到 120 px 时，中文原文顶部位于列表第 44 px，列表仅 38 px 高。有待修正。另有接近底部查找后手动回到底部不恢复跟随，正在自举修复。详见 `events8-zh-find.json`、`events8-en-find.json`、`events82-dock-sizes.json`。
- 09 浏览器三万条历史的两次运行读取约 27.4 MB → 96.7 KB，保留早期未补范围和计划体检失败。连续开页后耗时反升，跟踪出 3 次进入有 13 次简报读取，另有交接、模型面板取全量。见 `early9-snapshot.json`、`snapshot91-history.json`、`snap-trace1-trace.jsonl`。首次前端全量有 5 项 landingRender 使用旧的精确查询地址，正在处理。13 在 `ux/studio-timings-1226` 从规范 `3c5d40d5` 发车，`run-20261226-203350-482d2dd92b464807872bc587001c1a76`，检查人工计数跳过自动载荷与调用估时的后缀扫描。基线 `perf0-profile.json`。用户要求加速，三名子代理分头核对简报、历史查询、助手消息重放，与宿主分开验证。未改主工作区、真实运行、设置或发布。

## 20261226-210130-studio-ux-snapshots

- 2026-12-26 21:01 PST，按持续优化授权在独立工作树自举。09 本地合入 `972e75e8`，结果 `5fad4430` 与候选 `bf77ce40` 同树。默认完整 GET 不变，工作台只传最近 200 条和完整统计，总览只取四类必要事件。四个深链接测试桩适配新增的精确查询参数，保留项目身份检查。前端 4,523 项、Python 5,308 项（跳过 7 项）、类型、构建、位置和体量（生产 0、合计 -3）通过。已核对报告 `bf77ce40c679-a2539504f74c493b8b9f24b8d2ff11fe`。30,006 条事件的两份响应体由 27,395,974 降到 96,747 字节。三次真实 Chrome 打开耗时波动较大，尚不能得出首屏提速结论，转查收件箱与模型面板取数。
- 13，规范 `3c5d40d5`，`run-20261226-203350-482d2dd92b464807872bc587001c1a76`。本地合入 `c870f115`，结果 `a4179b16` 与候选 `c7c8eca0` 同树。自动事件先按角色过滤，计时估算从后向前合并查找。前端 4,521 项、Python 5,310 项（跳过 7 项）、类型、构建、位置和体量（均 0）通过，报告 `c7c8eca0cd53-78153396cde54653aa80428ece55f2a9`。3,000 组历史计时摘要一致，1,200 个缺回执样本约 2,412 → 50 ms。对照位于相邻证据目录 `VibeBaton-ux-evidence-1226` 的 `base13-timing-replay.json`、`candidate13-timing-replay.json`。09 与 13 均为 READY_FOR_FINAL_GATE，已自测，待用户验收。回退参考各本地合并的第一父提交。
- 08 门禁曾在 `landingRender.test.ts` 首例超时后连带失败，未放宽时限。原样单例复测通过。宿主接手 `633e32bf` 后复现最小高度下长原文定位偏移，单例 `handoff8-min-red.log` 中期望 scrollTop 343、实得 300。定位改用实际文本位置。进一步用中英、深浅和三种宽度复现回底按钮遮挡、大小写转换后偏移，见 `dock-compact-red84.json`，修复待复验。
- 10 `run-20261226-204115-e82d46606d5c484f9f23288d2c39e4ce` 从 `68e10a59` 开始，首次里程碑前端测试中应用及大文件用例超时，保留原验收标准排查。14 `run-20261226-204620-305660e873654ab199249313142a933d` 从 `97fed769` 核对收件箱、交接和模型面板取数。15 `run-20261226-205257-340b79676fd04706867d0923697f0320` 从 `eca61de1` 优化旧对话回放和长蓝图编辑。11、14、15 仍在自举，未修改真实设置、发布或签收终审。

## 20261226-213152-studio-ux-interactions

- 2026-12-26 21:31 PST，按持续优化授权在 ux/studio-combined-1226 本地整合。以下五轮自举到 READY_FOR_FINAL_GATE，已复核 6 项里程碑回执与独立报告哈希。每次 Python 均为 WSL2 353 模块和 Windows 20 模块，跳过 7。证据保存在相邻的 VibeBaton-ux-evidence-1226 下。未代签、未推送，回退参考各合并的第一父提交。
- 08 宿主修复 4dbce13d 后交还引擎复核，结果 e68f281e，合并 8f6adea3。前端 4525，Python 5307。handoff8-min-final.log、dock-compact-rerun85.json 和 dock-compact-edge85.json 跑过 12+36 个中英、深浅、窄宽、高度组合，修复了回底遮挡与 İ 小写后偏移。Chrome 另测 120px 最小高度、原文展开定位、输入法与未读。初版脚本把未读当下一项，改为按具体控件重测。
- 14 候选 b534f39c，结果 d67004fc，合并 91ec019a。前端 4530，Python 5310。history-kinds-combined14a.json 对照 1500 组混合历史及 15 组损坏行，响应摘要相同，交接与节点模型读取行数分别由 30019 降至 15、60038 降至 4。inbox-compare-combined14a.json 的简报与收件箱 135 组一致，普通历史解码 30001 降至 0。
- 11 候选 07d7efa4，结果 c09a99a1，合并 3d75589b。前端 4489，Python 5306。沿用 07 文档，未采用其被否决实现。relay11-provider.json 检查模型显示名和类别变化后的选中态。relay11-edges.json 一万边 582.9 → 13.2 ms，relay11-relay.json 三百任务纯进度 34.3 → 9.1 ms。
- 10 候选 7d7cd4b2，结果 40fae61a。前端 4503，Python 5306。合并 f695b5d1 保留生产改动，剔除维修阶段追加的 App 设置预载和大文件测试超时调整，使用 9654f2a6 的原测试，combined-10-original-tests.log 三模块 150 项通过。studio-code-find-edge10.json 在两万行排版中回车到末行标记 8.4–9.2 ms。375px 桌面窄容器中的两例末行尾部匹配文字横向被裁，批注按钮也需横滚，继续修复。独立移动页能完整展开及收起，尚无同等查找框。
- 15 候选 e7bcd156，结果 a4ee3f05，合并 1d412433。前端 4536，Python 5307。生产 React 配合测试 DOM，assistant-perf-{baseline,candidate15}.json 中百条历史关闭动画时首挂 340.92 → 21.15 ms，堆增量 26.73 → 1.66 MB，512 组帧输出与正文一致，重开不重复播放。blueprint-input-{baseline,candidate15}.json 的 90 次编辑中约 106670 字节文档同步提交中位数 28.55 → 0.83 ms，预览延后至 52.71 ms，保存约 412 ms。文本、预览、落盘请求与校验摘要一致。计时不含真实浏览器布局或网络。整合相对 44ada61a 生产 -168，含测试 -32。

## 20261226-213539-studio-ux-open

- 2026-12-26 21:35 PST。按用户持续优化与修复打开项目卡顿的指示，在 ux/studio-ready-1226 集成。29ae604e 保留主线 4875b044 的离线降级与 09 客户端隔离，针对 ContextDrawer、landingRender 与 runStore 共 113 项、类型检查通过。a56bd9e3 合入 4c9ed4eb，冲突处保留 d7480249 按调用和旧事件配对的评审显示逻辑，只新增 derive_inbox 跳过普通执行历史。相对 4875b044 生产 -158，含测试 -18。ready14-merge.log 中 WSL2 定向 7 模块 103 项通过，history-kinds-ready14b.json、inbox-compare-ready14b.json 与旧结果一致。
- 18 用户原 Edge 标签页在 D:\Projects\VibeBaton-wt-ux-ready-1226 顶部已就绪，正文一直检查，前后间隔超过十分钟。setup-flow-original.json 在临时项目和真实 API 复现。独立 PUT 相同路径推进版本 2 → 3，下一次保存蓝图带 2 触发 409。自举 run-20261226-211428-d8323cc35e25437a80f22666148b3c67 从 c78fd931 开始。候选 65ee4478 与临时测试提交 0f965f3f 同树。统一同源保存队列，跳过同值写入，真实冲突保留并显示重读。setup-verify-pre18-br.json 隔离 Chrome 通过 10 组，含初次使用、切换、草稿、真冲突、慢请求和临时失败后手动关闭抽屉重试。前端 4508，Python 双平台 5361 跳过 7，报告 65ee44782929-d0d4853591f443b7b96c4114ee941f25 校验一致，工作流独立评审进行中。
- 21:25 PST 为恢复用户正在使用的 7860，从实际启动根 D:\Projects\VibeBaton 的忽略目录 web/dist 临时加载经过验证的 18 前端。只增加 24 个带哈希文件并原子切换 index，所有旧资源保留，本机 HTTP 逐项核对。备份和清单位于 D:\Projects\VibeBaton-ux-evidence-1226\local-setup-0f965f3f 下的 index.html.original、deployment.json。回退前比对入口与清单，若仍是该版本可原子恢复原入口。没有改主线跟踪文件、构建校验记录、配置或重启服务，原主线重建可能覆盖这次临时加载。确认原页无输入和进行中操作后，只刷新该标签。21:28 已看到目标需求及 RFC 编辑区，项目路径相符，revision=3、active_stage=blueprint，无草稿、无启动。未替用户编辑、发车或验收。
- 16 结果 a38c787d 的候选 8cdc0c98 经 4554 前端和 5366 双平台 Python 测试（跳过 7）。fresh16-briefing-refresh.log 复核内容相同或仅计时变化不再重读简报。fresh16-overview-refresh.log 提示独立边界未通过，查询期间本地窗口滚动后离线仍计 2 个旧延期，当前窗口应为 0。暂不单独集成该结果。18 在 PUT 临时失败时自动工具抽屉遮挡重试，按 Esc 后重试会多写一次相同内容。另在工具检查上观察到同键 4 次探测，非默认角色时推荐会造成会话自冲突。均继续处理。
- 20 自举 run-20261226-213129-7847b18b8c3a447e96271685b414828b 从 98436252 修复工具并发扫描。21 自举 run-20261226-213518-7629fd84e186482b94786f7907ae7107 从 1280fed3 修复推荐来源写入、恢复修订与真正并发的冲突。鉴于 agy_sub 在 18 冷却并回落，后续本轮单次工作流直接取其已配置的 Claude 评审备选，保留独立里程碑评审与所有门禁。无主线提交、发布或代签。


## 20261226-214800-opt-wave48-studio-hotpath-perf-vitest-overlap

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@4875b044`，代码提交 `24ca3c33`..`6d50c57f`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Studio 后端热接口批查与解析优化（`6d50c57f`）**：
    - `interventions.py`：`count_human_interventions` 先按 `actor in _HUMAN_ACTORS` 过滤再排序和解析 JSON，实测 **17.90ms → 0.25ms（71.6x）**。
    - `db.py` & `report.py`：新增 `get_briefing_batch_data` 与 `get_battle_report_data` 单 SQLite 连接批查，`derive_inbox`（**135.8ms → 29.6ms / 4.6x**）、`derive_briefing`（**196.5ms → 63.5ms / 3.1x**，并跳过非荷载事件的 `json.loads`）与 `generate_battle_report`（单连接，保留 `_get_run_report` 调用签名）全面消除 N+1 建连。
    - `presets.py` & `web_server.py`：`_load_graph` 新增线程安全 `(path, mtime_ns, size)` 缓存（深拷贝防污染，保留符号链接/重解析点校验），`_get_presets` 单次加载消除双重读盘（**18.6ms → 5.6ms / 3.3x**）；`_get_runs` 合并为单连接 `get_runs_list_data`（**8.3ms → 2.6ms / 3.2x**，并消除每个等待运行额外建连）。
  - **Vitest 线程池收敛与双平台单批并发重叠（`24ca3c33`）**：`web/vitest.config.cts` 在顶层添加 `poolOptions: { threads: { maxThreads: 10 }, forks: { minForks: 1, maxForks: FORKS_TESTS.length } }`，消除 25 个空转 Node 子进程及全部 `MaxListenersExceededWarning`；`scripts/run_wsl_regression.py` 将 14 个 WSL2 必跳过模块连同 4 个冲突解析模块纳入 `STATIC_OVERLAP_MODULES` 与 WSL2（`DEFAULT_WSL_JOBS = 20`）单批并发执行，消除串行 `batch-1`。
- **验证**：
  - 前端全量（`24ca3c33`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,499/4,499 passed**（零 `MaxListenersExceededWarning` 与零 `DEPRECATED` 警告）、`vite build` 8.93s 0 警告。
  - Python 双平台独立全量（`6d50c57f`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 22 Windows 单批，**5,357 passed / 0 failed / 7 skipped**，回执 `6d50c57fef78-7324e04da6bf`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +19、`engine.py` +0、`test_stdlib_only` 通过）。

## 20261226-220501-studio-ux-sync

- 2026-12-26 22:05 PST。按用户持续提升体验与流畅度、优先解决新项目卡在检查页的要求，在独立分支 ux/studio-ready-1226 整合，不改变主工作区、工作流签收或全局模型配置。下列独立复测资料保存在 D:\Projects\VibeBaton-ux-evidence-1226，工作流记录在各阶段独立 .baton。上条日志曾写 18 评审中，现已通过。18 合并 6b24f8f8，候选 65ee4478、结果 1fb09b76。保留工作台原测试和真正写冲突的新增断言。合并首次体量多 10 行，复用安装与加载准备时漏改 onReady 引用，ready18-integration.log、ready18-types.log 留有失败记录，修正后 ready18-green.log 312 项通过、ready18-types-green.log 类型通过，当时累计净减 1 行。
- 16 的离线回退由 23（run-20261226-213747-37a49f278ec745f296e89dee2eeaa21e，09d74216 → 10a621b1 → ad27edb6）补齐。16 与 23 分别合并 a44d699a、4bec3c27。23 的前端 4554 项，双平台 Python 5366 项通过、跳过 7，回执与参审树核对通过。fresh23-overview-refresh.log、fresh23-briefing-refresh.log 包含真实浏览器回放，查询中滚过旧事件再离线按当前窗口计 0，等值刷新和纯计时没有额外请求。
- 主工作区 21:49 另行构建替换了 18 的临时资源，原 7860 进程随后已不在，未从其他目录代为启动。原项目进入蓝图的已存状态保留。主线此时为 9674a72b。独立工作树 ux/studio-sync48-1226 合流时解决 interventions、report 与收件箱测试冲突，保留人工候选先筛后排、主线同一事务内批读、活跃无冷却不取历史。运行阅读位置沿用原验证，同一运行已追平时不补整段历史。WSL2 定向 11 模块 189 项通过，sync48-target.log，报告 9356b8f136af-820dc673a9ea。相对 9674a72b 生产净减 198，测试净增 149，合计净减 49。合流 68b45f5c，ready 快进到同一提交。
- SQL 复测 inbox-sql-base.json、inbox-sql-sync48a.json，3 万进度下，主线首次或已读会取 30001 行，合流后 0。零游标 60002 降到 30001，单运行已追平且工作区还有一条时 30002 降到 1。真正有未读时保留完整上下文。合流前后 412 项响应完全一致。旧 inbox-compare.py 在内存方法模拟的两个待办不再经过批量读取，在 waiting/first 失败。另用 inbox-compare-batch.py 对齐同一组模拟输入，135 组与原基线一致，真实决策表由前述 SQL 脚本另验。history-kinds-sync48old.json 包含 1500 组历史，timing-replay 3000 组计时结果一致，sync48run-snapshot.log 区分完整、近期和总览。
- ready48-web.log 为独立启动包构建，Node 依赖与锁一致。按真实输入登记 .studio-build 并校验。launch-probe.py 首次只识别 /assets/，漏掉 ./assets/，扩充路径匹配后 launch-probe-ready48b.json 通过。临时用户目录、全新中文 Git 工作区、独立回环端口，调用实际 launch_studio 及子进程，核对启动证明、首页和 11 个资源，仅关闭自己启动的子进程。未测试真实账号、可见启动窗或业务发车。setup-verify-ready48.json 隔离 Chrome 10 组通过。folder-entry-ready48.json 三次到可编辑 466/482/444 ms，同路径浏览成功只写一次。新包入口 D:\Projects\VibeBaton-wt-ux-ready-1226\VibeBaton-Studio.bat。启动程序根由启动入口决定，打开项目路径本身不会替换前端或服务。
- 20 结果 2569fa00f，候选 ec0d04b4，4499 项前端、5365 项双平台 Python 通过，跳过 7。setup-cache-race-cold20a.json 的 14 项通过。cli20-audit-formal20.json 另验 19 种并发和 6856 个输入，8 处无效配置或报错差异。模拟探测路径改变时见 3 组旧扫描误写暖缓存，暂缓整合直到补验。21 的 70aea2f6 候选通过 11 组页面交互和 48 项来源校验，recommend-order-early21.json 中旧请求先完成的一例会阻碍更新来源，需跟进。24（run-20261226-214524-95ee65bb5010457eafee4bf8228be549）的 1d51ef44 候选通过 11 组 Git 实测，folder-entry-early24.json 三次 300/316/309 ms。以上候选数据不代表现包。
- 19（run-20261226-214246-b7c7630fc8fa43cc9508c4bed3e8414e）继续处理失败重试与工具抽屉重复写。25（run-20261226-215002-a74dab11edcc494987cca88f0fda2bc6）处理可选预置的等待和手填配置保护。两期正等待订阅恢复，备用执行者报告沙箱无法启动、没有写入。21 和 24 的独立评审首选失败，备用缺少有效证据。21 仅对原候选换到已有订阅角色重新请求评审，仍遇调用失败，保留完整门禁、原候选和审查材料，未把命令退出成功当作通过。26 预检通过，未发车。后续按各期结果复验并核对整体回归。回退参考合流前 4bec3c27、18 合并前 ea2bb5d8，未改主线。已自测，待用户验收。

## 20261226-220100-opt-wave49-remote-auth-lock-pair-toctou-77s

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@9674a72b`，代码提交 `7d507050`..`b6aff5dd`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **远端失权自动锁屏与助手工作区竞态修复（`7d507050`）**：`web/src/api/client.ts` 新增 `subscribeAuthLost`（跨 `withRunWorkspace` 共享）在 `401 AUTH_REQUIRED` / `403 PLAINTEXT_LAN_DISABLED` 时触发通知；`web/src/App.tsx` 将 `reloadSession` 收敛为单飞，接入 `subscribeAuthLost`、`onStreamError` 与 `signOutRemote` 的跨标签 `localStorage`/`storage` 同步，使被吊销、禁用或同设备他标签登出的远端页面即时锁回 `RemoteLoginView`；`assistantStore.ts:setCurrentWorkspace` 递增 `workspaceRead` 并结清 `pendingWorkspaceVerification`，避免切工作区后迟到响应把新工作区置为 `failed`/`offline`。
  - **配对码 TOCTOU 锁保护与用法时间 UTC 归一（`b6aff5dd`）**：`web_auth.py` 新增 `RemoteAuthDisabledError` 并在 `_lock` 内复核 `_enabled`（`create_pairing_code` 抛错、`exchange_pairing_code` 拒绝兑换），`web_server.py`（+3 行）在 `_post_remote_auth_pair` 映射为 `409 REMOTE_AUTH_DISABLED`；`web_assistant.py:summarize_usage` 改用 `assistant_telemetry._ledger_row_time` 统一按 UTC 解析无时区时间戳，消除本地时区偏移。
- **验证**：
  - 前端全量（`7d507050`，后续提交仅改 Python）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,504/4,504 passed**（28.34s，零警告）、`vite build` 8.62s 0 警告。
  - Python 双平台独立全量（`b6aff5dd`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（358 模块，354 WSL2 + 22 Windows 单批，**5,360 passed / 0 failed / 7 skipped**，总耗时首破 80 秒达 **77.9s（1 分 17 秒）**，累计较第 18 波 351.8s 提速 **273.9s / -77.9% / 4.51x**；回执 `b6aff5dd1293-8a85d604e7fa`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +3、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-221500-opt-wave50-win-cwd-hijack-git-timeout-launcher

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@95e9007e`，代码提交 `f3dd37ff`..`740c2ef2`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **Windows CWD 可执行文件劫持全仓封堵与 Git 超时（`740c2ef2`）**：
    - `git_ops.py` 新增 `resolve_git_executable()`（Windows 下走无当前目录的 `_which_without_curdir("git")`）接入 `git_ops`、`web_server`、`assistant_takeover`、`assistant_tools_repo`、`assistant_tools_run`；为 `_run_git`/`_run_git_bytes` 补 300s 超时与 `_check_ref_format` 补 `GIT_TIMEOUT_SEC` 超时并转为 `GitError`。
    - `model_catalog.py` 与 `gates.py` 在 Windows 下默认 `which` 改走 `_which_without_curdir`；`cli_runner.py`、`credentials.py`、`cli_registry.py` 在 Windows 下裸名未解析时直接抛 `FileNotFoundError` 不再回退裸名。
    - `cli_runner.py` 新增 `windows_system_binary()` 通过 `SystemRoot` 定位 `taskkill.exe`、`powershell.exe`、`explorer.exe`，接入 `cli_runner`、`assistant_cli`、`notifier`、`web_server`（`web_server.py` 净增仅 +2 行）；新增 `tests/test_win_cwd_hijack_hardening.py`（15 条专项用例）。
  - **Studio 启动器与回归脚本子进程加固（`f3dd37ff`）**：`studio_launcher.py` 移除 `_run_web_build` 的 `shutil.which` 回退、改用 `cwd=str(web_dir)` 消除 Windows `.cmd` `&` 元字符风险并补 `stdin=DEVNULL` 与 600s/300s 超时、`powershell.exe` 走 `SystemRoot`、`launch_studio` 捕获 `BaseException` 先 `terminate()`+`wait(5)` 再 `kill()`+`wait(2)`；`scripts/wsl_trial*.py` 通过 `SystemRoot\System32\wsl.exe` 定位 `wsl.exe`；`scripts/run_tests_parallel.py` 与 `run_wsl_regression.py` 捕获 `BaseException` 终止分离的 Windows 子进程。
  - **前端全仓健壮性与 CSS 变量横扫**：390 个生产文件（`JSON.parse`、`localStorage`/`sessionStorage`、`new RegExp`、192 个 CSS 自定义属性）确认 0 缺陷。
- **验证**：
  - Python 双平台独立全量（`740c2ef2`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,381 passed / 0 failed / 7 skipped**，耗时 **85.7s**，回执 `740c2ef240e2-69902e00d184`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +2、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-222100-opt-wave51-lessons5-132-full-audit-closeout

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@30f79f84`，代码提交 `85141bd1`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **第 45–50 波 5 条新工程经验入库（`85141bd1`）**：新增 `ENG-018`（跨模块恢复状态机守卫顺序与 `DEFERRED` 降级）、`WIN-023`（Windows CWD 可执行文件劫持防护与 SystemRoot 解析）、`TEST-017`（高核数 Windows Vitest 进程池上限与双平台并发重叠）、`SAFE-009`（远端失权全标签即时锁屏与配对码锁内复核）、`DATA-013`（Studio 读热路径单连接批查与解析前预过滤），经验库增至 **132 条**，通过 `search_lessons.py --build`/`--check` 与 `test_search_lessons` 9/9 校验。
  - **全仓收尾核验（0 缺陷）**：前端剩余 `web/src/lib/`、`web/src/data/`、`web/src/types/`、`web/src/main.tsx` 审计确认 0 缺陷；`gen_studio_locations.py --check`、`install.ps1 -DryRun`、`pyproject.toml`/`scripts/_build.py`/`launch-studio.ps1`/`launch_studio.pyw`/`size_budget.py` 与 12 个随包脚本静态依赖核验全部通过。
- **验证**：
  - Python 双平台独立全量（`85141bd1`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,381 passed / 0 failed / 7 skipped**，耗时 **78.0s**，回执 `85141bd10e8f-cc53e55d72f8`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、无超 1,500 行新文件）。

## 20261226-223301-studio-entry-release

- 2026-12-26 22:33 PST。用户要求持续优化并行处理，优先消除打开新项目的等待。ux/studio-ready-1226 依次合入主线 95e9007e、30f79f84 和文档 2582b077，对应 17745b82、8594283a、33144c59。保持跨窗口工作区切换、防止旧会话覆盖及 Windows 启动器与 Git 检查。未向 main 合并或推送。需要回退本轮合流可在独立工作树从 effacb42 重建。此处和下文未注明路径的观察、截图、临时实验均在 D:\Projects\VibeBaton-ux-evidence-1226。
- sync49-front.log 前端 579 项、sync49-types.log 类型检查、sync49-py.log WSL2 定向 105 项通过。ready49-web.log 构建登记，setup-verify-ready49.json 真实 Chrome 与隔离项目 10 组通过。launch-probe-ready49.json、launch-probe-ready50.json 两次从独立版调用实际启动器，临时本机 Git 项目、独立端口和配置，启动身份、首页、11 项资源及同一构建摘要 8bfc8e53 均核对。launch-profile-ready50native.json 记录后一次静默服务启动的另一份实测，7.32 秒，到服务就绪为止，未计可见窗口。工作区中选择其他文件夹不会切换运行程序根。保留用户服务与全局设置。
- 8594283a 为合流后的代码版本，sync50-fe.log 前端 257 文件 4589 项通过。统一独立全量入口 --standalone 见 sync50-alone.log，WSL2 与 Windows 合计 5396 项，5389 通过、7 跳过，耗时 77.249 秒。跳过为真实运行库、4 项 effort 条件及 2 项 Docker。报告 .git/vibebaton-regression/wsl-runs/8594283a26f8-61110c613534/report.json，SHA256 ef407dde6b70937992ba1d5dbc7f21e6afa4916434e74973ef567abc11ebec6f。最初本地核对误以为所有 not_executed 都为空，按工具结果区分 skipped 后核对报告与 11 个附属文件，未改回执或重跑替代。仅用于整合验证，不替代里程碑签收。位置生成检查通过。33144c59 只合并经验与日志，经验索引核对 132 条，相对 2582b077 生产 −198、测试 +149、合计 −49。
- 19 号首次执行器中断，保留 hold19-initial.patch 仅用于临时独立检查。临时构建的 322 项定向、setup-interactions-held19.json 13 组和 setup-verify-held19.json 10 组通过。首次类型检查因取档未含 tests/fixtures 失败，补齐同版本输入后的 hold19-types-all-inputs.log 通过。净增 5 行、晚到保存可关闭手开面板，以及首次资料失败的恢复均需再核对，未并入正式版。19、25 由运行器按额度等待。21 的备用评审未产出可用结论，已在该节点选原独立评审提供方，21 与 24 待重试原评审，不变更验收要求。
- 子代理隔离实测确认初始工作区资料失败后两种重试失效、手输路径会被迟到的响应覆盖、模型目录乱序会倒退及“检查最新模型”未发请求。wait-lab-note19、wait-lab-note31 为临时对照，合计 57 组含同名 A→B→A 和两版重复场景。scan-lineup-guided-run1.json 保留原版失败证据。31 号等独立树已备好规范。早写需求、缩小首屏读取等试验仅在临时目录推进，未代替自举、评审或用户验收。

## 20261226-225155-studio-entry-races

- 2026-12-26 22:51 PST。沿用用户持续优化并派子代理的授权，当前交付工作树 D:\Projects\VibeBaton-wt-ux-ready-1226 为 16ff69d0，正式代码仍是 8594283a。以下实验与对照仅在 D:\Projects\VibeBaton-ux-evidence-1226，实际浏览器与回环测试服务，临时 Git 项目、隔离配置，工具与模型均为替身。未发业务消息、未碰主工作区和全局运行设置。回退仅需停用临时副本，不向现包发布。
- 子代理依据 8594283a 复现从已有 A 选、浏览或新建 B，A 旧面板在 B 已加载后直接写目标路径，没有版本号。若 B 会话版本 0 的回包被暂扣，B 首写 409。若 B 已推进到版本 2，初次输入 409。已有蓝图也会遇到同值路径推进。path-entry-red3.json 的 19 组有 11 组冲突。path-entry-flight1.json 让按路径与代次重挂的 B 工作台自己确认路径，19 组零冲突，各一次扫描。首次推荐与工具未就绪继续操作的旧版异常见 path-entry-red5.json、red6.json。初版 503 重试按钮被面板挡住，后续 path-entry-check6.json 共 12 组，含 7 组保存失败再点重试。保留旧宿主和独立表单能力。正式修复已登记在独立规范 32 的 aa0c8736，待施工。
- 宿主 early-goal.mjs 将项目资料或扫描响应暂扣。初版焦点判断混淆主动点击重试与被动失焦，切换脚本也误把检查中禁用的 Enter 当成已成功选中。复测时保留检查中的禁用断言，待操作可用后明确确认。试验版还发现手填未确认目录显示可进入、进入阶段失败被面板遮挡、点进入后晚到冲突丢失本地恢复入口，分别见 early-goal-p2、dc1ext 报告。draftfinal.py 组合路径归属、检查失败可恢复、待确认路径提示与慢检查先写草稿的隔离样例。early-goal-df1.json 36 组通过，含 33 组慢检查可编辑，测到可输入中位 1161 ms，覆盖中英、640 宽、中文输入事件、草稿立即与提交冲突、明确恢复、首次同意、旧方案保护、回包暂扣、离开再返回同名项目和拒绝自动发送。df1-types.log 和 df1-build.log 通过。强制重载时临时服务器记录客户端已断开连接，页面没有脚本异常。试验版增加代码，不能按现行体量直接交付。后续要对正式自举结果复测。
- 模型目录 33 号规范 9093a8a4、Windows 本地端口 34 号 95a24281、工具扫描单请求资料 36 号 c74bdfab 已分别登记。launch-options-ports-v50old.json 与 v50new 同机临时端口，双次空端口中位从约 809 ms 减到 0.60 ms，健康检查不采用绑定探测。scan-snapshot-t3.json 与 scan-snapshot-proof22.json 证明共用一次读取可让 32 份模拟 DSH 配置的文件状态查询由 2208 降到 32，且中途配置或注册表改变时能保持同一响应一致。没有更改跨请求缓存或时间戳识别。19 和 25 由引擎等待额度恢复，21 和 24 保持待复核。独立试验、已备规范和已整合交付三者分开记录。

## 20261226-223700-opt-wave52-nosniff-flakes-git-template-77s

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@2582b077`，代码提交 `21982fd5`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **补齐 `X-Content-Type-Options: nosniff` 安全头与 `serve_forever` 透传（`21982fd5`）**：`src/vibebaton/web_server.py`（净增 +1 行）在 `_CanvasRequestHandler.send_response()` 统一发送 `X-Content-Type-Options: nosniff` 覆盖所有静态资源、API 与 `OPTIONS` 响应，并为 `VibeBatonWebServer.serve_forever()` 支持可选 `poll_interval`。
  - **消除 3 处实测历史抖动**：`test_assistant_telemetry.py` 轮转等待从 `0.15s` 放宽至 `2.0s`（消除 48 轮中 8 次 / 16.7% 抖动）；`test_cli_error_boundaries.py` 补齐 `poll_interval=0.01` 与 `thread.join(timeout=5)`；`test_credentials.py` 放宽并发负载下的上限至 `2.0s`。
  - **100% 覆盖无损测试提速**：移除 `_unattended_dispatch_support.py:bulk_worker` 冗余 `sleep(0.1)`；补齐其余 4 个 HTTP 测试模块 `poll_interval=0.01`；在 `lineage_fixtures.py`、`test_repair_scope.py`、`test_repair_milestones.py`、`test_milestone_recovery.py` 引入进程内模板 `.git` 缓存（15 个定向模块减少 **7,189 次** Git 子进程调用 / -17.7%，累计节省 31.4s CPU）。
  - **实机验证**：完成 Wheel 打包 + 干净 venv 无依赖 6 项 CLI 冒烟（100% 通过），以及隔离实例 7,500 事件 HTTP 安全与延迟实测（`GET /api/briefing` 1.57ms、`presets` 5.46ms、`runs/<id>` 6.61ms、`runs` 6.73ms、`report` 6.89ms）。
- **验证**：
  - Python 双平台独立全量（`21982fd5`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,381 passed / 0 failed / 7 skipped**，耗时再刷新低至 **77.4s（1 分 17 秒）**，累计较第 18 波 351.8s 提速 **274.4s / -78.0% / 4.55x**；回执 `21982fd5ed94-613fabee9d7e`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +1、`engine.py` +0、无超 1,500 行新文件）。


## 20261226-225300-opt-wave53-git-repair-commit-perf-75s

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@f6d932b7`，代码提交 `a7aabaf1`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **生产 `git_ops` 修复提交热路径 8 项无损子进程削减（`a7aabaf1`）**：`src/vibebaton/git_ops.py` 在完整保留全部跨变更 TOCTOU `write-tree` / `_repair_dirty` 守卫的前提下，消除自反 `merge-base`/`rev-list`/`diff(T, T)`、合并提交后校验为单次 `rev-parse HEAD^{commit} HEAD^ HEAD^{tree}` 并记录已验证提交/祖先、复用不可变树 `_verified_files` 与 `_tree_paths`、`not names` 跳过 `ls-tree`，以及 `_repair_whitelist` 直接走 `_inspect_worktree_presets` + `_scan_worktree_link_escapes`；标准单文件未暂存修复提交 Git 子进程由约 **39 次降至 18 次（-54%）**，并新增 `test_commit_repair_changes_eliminates_redundant_git_subprocesses` 回归断言。
  - **全仓文档核验（0 缺陷）**：8 份核心文档共 211 处本地链接/锚点以及全部 CLI 命令、脚本参数、API 与配置文件引用核验 0 失效。
- **验证**：
  - Python 双平台独立全量（`a7aabaf1`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,382 passed / 0 failed / 7 skipped**，耗时再刷新低至 **75.0s（1 分 15 秒）**，累计较第 18 波 351.8s 提速 **276.8s / -78.7% / 4.69x**；回执 `a7aabaf17066-3e3998861be1`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`engine_repair.py` +0）。

## 20261226-231004-studio-entry-trace

- 2026-12-26 23:10 PST。按用户的持续优化授权，在 ux/studio-ready-1226 合流 0df81682 至 820a77c1。上游对 test_inbox_briefing_api 的 7 处改动均为缩短 serve_forever 轮询，核对原文后在共用 _serving 保留一次。主工作区、运行实例、远端和最终签收均未改动。整合前 86c9d64f 可供对照。
- 实际代码与测试。WSL2 定向 test_inbox_briefing_api、test_repair_git、test_web_server、test_studio_launcher、test_guided_session_api 共 208 通过，回执 3f02370443e4-6f17e7bbf99a。位置索引和体量通过，相对 0df81682 生产 -198 行、测试 +149 行、合计 -49 行。沿用上轮无改动的前端构建。独立全量最近一次覆盖 8594283a。
- 证据保存在 D:/Projects/VibeBaton-ux-evidence-1226。launch-probe-ready53.json 使用临时 Git、用户目录和空闲端口启动 ready 程序，到服务就绪 5609 ms，首页和 11 个资源全部匹配，只结束本轮子进程。folder-entry-ready53a.json 用 Chrome 在就绪服务打开临时项目 572 ms 出现编辑区，5 次切换小仓库中位 500 ms。未计真实账号、真实长期仓库和用户桌面窗口启动。
- 对照实验。folder-entry-ready53b.json、folder-entry-merge24a.json 以同一构建和 3000 模型、8 个模拟服务商各 25 ms 进行 5 次切换，编辑区中位 921→659 ms，5 次均进入一次且草稿相同。后者只归档合并树 b67d2267（820a77c1 与待审 1d51ef44），未写入 ready。单键仍触发 3004 次查找和 4576566 次匹配。37 在独立工作树准备按需读取默认值并预热工具，参见 guided-defaults-warm-reviewed.json。
- 隔离样例。目标目录只由新会话带版本保存，按路径保存单独控制抽屉，解决重试被遮挡。path-entry-dftog-v2、df2rep、df2round 共 34 例通过。early-goal-df2full.json 等待检查时可先写目标，36 例通过，33 个慢检查样本首次可输入中位 1142 ms。recommend-lineup-stale-r2-*.json 的 21 例 89 项验证中，21 早期候选仍有 17 项偏差，仅比较开始和保存时的阵容仍有 4 项，加入实际计算阵容后为 0 项。样例未替代正式施工或评审。
- 后续继续验证首次读取失败、强制复查失败后重扫、检查慢时的真实可操作性。19 和 25 等待引擎记录的额度恢复，21 和 24 等待按原候选重试评审。未替用户签收。

## 20261226-230900-opt-wave54-sealed-candidate-review-perf-74s

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@0df81682`，代码提交 `e6b61825`），按用户持续优化授权完成自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **封存候选与评审工作区 5 处冗余 Git 子进程消除（`e6b61825`）**：`git_ops.py` 在 `restore_candidate_checkout` 已存在目录上免除重复 `check_sealed_candidate`、`_candidate_checkout_owned` 支持 `tree_by_sha` 跳过冗余 `rev-parse`、新增 `_read_verified_head_tree_fast` 为 `_review_workspace` 提供纯 Python 快速路径；`engine_review.py`（严守 **1,500 行**，0 净增）消除 `_review_milestone_candidate` 首轮重复核验、`_resume_v1_task` 与 `_run_v1_review` 紧邻重复核验，以及 `_retired_gate_checkout` 双重检查；`evidence.py` / `repair_material.py` / `engine_repair.py`（+2 净增）通过 `_verified_source` 复用已核验签出摘要（空命令路径完整保留 `switch_before_index` TOCTOU 守卫）。
- **验证**：
  - Python 双平台独立全量（`e6b61825`，本波无前端改动）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,382 passed / 0 failed / 7 skipped**，耗时再刷新低至 **74.4s（1 分 14 秒）**，累计较第 18 波 351.8s 提速 **277.4s / -78.9% / 4.73x**；回执 `e6b618257b30-023081c6bfd8`）。
  - 体量检查：单文件红线全部通过（`web_server.py` +0、`engine.py` +0、`engine_review.py` 1,500 行、`test_stdlib_only` 通过）。


## 20261226-231500-opt-wave55-lessons2-134-studio-smoke-20of20

- **日期**：2026-12-26
- **分支 / 基线**：`opt/continuous-1226`（基线 `main@610e27e5`，代码提交 `c24d07f8`），按用户 7 小时连续优化授权完成最终收官自测、合入 `main`、同步 `dev` 并推送。
- **改动**：
  - **第 52–54 波 2 条工程经验入库（`c24d07f8`）**：新增 `GIT-008`（生产修复提交与封存候选路径零风险 Git 子进程去重，守住跨变更 TOCTOU 边界）与 `TEST-018`（高并发回归测试防抖与进程内 Git 模板目录缓存），经验库增至 **134 条**，通过 `search_lessons.py --build`/`--check` 与 `test_search_lessons` 9/9 校验。
  - **隔离实例实机安全复验 20/20（100% 通过）**：确认 `GET /` 与 `GET /api/health` 均返回 `X-Frame-Options: DENY`、`Content-Security-Policy: frame-ancestors 'none'` 与 `X-Content-Type-Options: nosniff`，静态路径遍历均返 `403`、`gzip` 正常，远端配对/登录/未鉴权 `401 AUTH_REQUIRED`/桌面专属 `403 LOCAL_DESKTOP_ONLY`/吊销 `401`/禁用 `409 REMOTE_AUTH_DISABLED` 全链路通过。
- **验证**：
  - 契约与体量：`gen_studio_locations.py --check`、`search_lessons.py --check`（134 条）、`size_budget.py` 全部通过。
  - 前端全量（`c24d07f8`）：`tsc --noEmit` 0 错误、`vitest run` 257/257 文件 **4,504/4,504 passed**（零警告）、`vite build` 0 警告。
  - Python 双平台独立全量（`c24d07f8`）：`python -I -B -X utf8 scripts/run_wsl_regression.py --standalone` 通过（359 模块，355 WSL2 + 22 Windows，**5,382 passed / 0 failed / 7 skipped**，耗时 **75.3s**，回执 `c24d07f89740-de62d0940a3a`）。

## 20261226-234135-studio-entry-waits

- 2026-12-26 23:41 PST，按持续优化授权在 ux/studio-ready-1226 合入主线第 54 和 55 波至 dcb7b8bc。仅在独立工作树与 D:\Projects\VibeBaton-ux-evidence-1226 验证，不写用户活动项目或替换其服务。回退参考上一整合点 8f6da2a9。
- WSL2 定向回归通过 296 项（sync55-py.log），位置与 134 条经验索引检查通过。相对 daddda1c 生产 −198 行、测试 +149 行，合计 −49 行。统一入口 --standalone 执行 359 模块，WSL2 355、Windows 22（有重叠），5390 项通过、7 项因环境跳过（真实数据库 1、effort 4、Docker 2）。sync55-full.log 与 dcb7b8bc3629-f74030cc1441 报告核对 11 份附件，报告 SHA256 783d4d647658ee07703e2ea7311eab2876c0daabdfa8a5dd2320b1a8f5a19429。启动器隔离启动 6153 ms，核对 11 个资源（launch-probe-ready55.json）。
- 以下均为隔离实验，未进入 dcb7b8bc。重查时替换挂起的请求、只采纳最后一轮返回，slow-states-contract1.json 原样例通过 3 项、失败 6 项，调整后 slow-states-refresh-v1-check.json 9 项通过，前端定向通过 312 项。将重试按钮放在原状态栏避免推移输入区。第一次 22 例有一项预期和 RFC_STUDIO_WORKBENCH_P31 第 78 行不符，保留 wait-access-proof1.json 记录。可选阵容请求失败保持不覆盖、不冒出首用提示，必要会话、目录、注册表和扫描各加故障覆盖。wait-access-header1.json 共 25 项通过，可量草稿的 15 项位移 0 px，定向 347+28 项、类型、构建、early-goal-header55.json 36 项和 wait-refresh55.log 9 项通过。
- 真实 HTTP 持有多个响应后，单次可恢复，6 条会话请求不返回时后续读取被占满，连续扫描也会阻塞。见 wait-http-loop1.json、loop6 与 loop7scan 同组记录。下一步仅替换失效的读取，保留用户输入和在途写入。另试过提前启动引导页，首次可见 930→485 ms，但总计 5329→5344 ms 且 4 种导入异常表现倒退，不采纳（first-window 系列）。为刷新目录和场景读取各准备独立自举规范 cd3ed178、c07eac82，尚未发车。当前独立评审及执行因额度等待，未跳过审查或签收。

## 20261226-235536-studio-entry-recovery

- 2026-12-26 23:55 PST，继续用户授权的项目打开与蓝图体验优化。ux/studio-ready-1226 的 92f8c935 保持干净，实际 web 构建无须更新。只在 D:\Projects\VibeBaton-ux-evidence-1226 下搭临时项目、浏览器和回环服务，未替换 7860 主线实例。以下样例不当作正式产品门禁。
- 在上组样例上引入每次检查独立的 AbortSignal。第一版原 568 项中 567 项通过，发车检查多了一个参数。专测证实发车前等 4 秒也会误出普通重试入口。第二版单独处理发车检查与用户检查，仅替换过期读取，前端原 568 项、专测 2 项、类型和打包均通过（abort-v2-*.log、launch-ab-v1.log、launch-ab-v2.log）。
- entry-safety-cancel2.json 按同一 index.html 哈希汇总 109 个浏览器场景。切换项目 19+12+3、提前写目标 36、等待与重试 25、旧检查返回时序 9、本机 HTTP 5。普通切换仅一次扫描，用户确实要求补查工具的两例还各有一次 force=true。会话、阵容、注册表、目录和扫描分别挂住 6 或 7 个响应，31 次旧读均释放，5 例均在放行旧响应前恢复，最后按重查到可编辑为 250 至 285 ms，每组仅一次成功进入蓝图。阻塞的是发送阶段，不代表所有磁盘和配置等待都可以中断。脚本 wait-aborted.py、entry-safety.py 与各自 JSON 可复核。
- slow-lock-full-original.json 和 slow-lock-full-narrow.json 含 17 种阻滞与写保护，包括两个服务、6 个相同修订并发保存恰为 1 成 5 冲突，旧代均不能写。同一 320 ms 注入下，将路径解析移出锁表、在写锁内生成 409 快照再出锁发送，B 会话读从 331 降至 12 ms，3750591 字节真实 TCP 慢响应不再拖住五类请求。准备 RFC 44，工作树 ux/studio-session-response-1226 提交 b18f518d，已检查 seed 和 doctor。暂不增加多读锁或改变配置串行保护。34 组额外真实 Git 读分支对照均匹配候选 1d51ef44（folder-git-special-early24.json）。
- 小窗深色键盘焦点与目录错误分别复现。Edge 150% 时路径报错原本远在首屏之外，实验版改在目录旁，纵向 390 CSS px 或长消息用最小滚动补齐，7 组正确保持焦点和输入。见 slow-view-*。助手子页分包减少首屏 27005 B，但 145 个样本未表现出可靠的输入提速，整块延后会使首次助手打开变慢，不作为优先改动（first-paint-combined.json）。下一步恢复额度等待中的自举，按回执验证。
