# VibeBaton Studio Workbench, Phase 15: Studio 助手 · 记忆、聊天日志与人设（期次 I-c）

- **状态**：已立项生效（2026-12-07，用户离开期间按其「全部按推荐值自动执行、开始下一阶段」的授权写入 `.baton/00_RFC.md` 并发车；下文「已拍板决策」均为按推荐值所定，待用户回来复核）。Phase 14 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P14.md](../docs/RFC_STUDIO_WORKBENCH_P14.md)。
- **日期**：2026-12-07
- **来源**：[Studio 助手预研方案书](../docs/DESIGN_STUDIO_ASSISTANT.md) 第 5、6 节与第 7 节期次 I-c。用户早先明确：「判断是聊天内容则不会污染记忆」，即闲聊不得自动进入记忆。下文代码事实按 2026-12-07 的 `main`（`dce92d6`，Phase 13、14 与两处引擎修复已合入）核对，行号会随提交漂移，以符号名为准。

### 动机

助手现在能答、能做，但每次新对话都从零开始：用户说过的偏好、项目里定下的约定要一遍遍重复；关掉页面后也无处回看之前的对话。本期加三件事：用户明确要求时才保存的项目记忆；按项目保存、可回看可删除可导出的聊天日志；只改语气和称呼、不改事实与安全边界的人设。

### 现状核对表

| 议题 | 结论 | 代码事实 |
| --- | --- | --- |
| 会话 | 服务端内存、全服务共享，进程重启即丢；会话 ID 为 `uuid4().hex`；「新对话」只在前端清空并让下次提问新建会话；失败的回答以 `error` 事件结束而不是 `done` | `assistant.AssistantSession`、`SessionRegistry`；`assistantStore.newConversation`；`web_assistant.post_chat` |
| 系统提示 | `build_system_prompt(locale, *, action_fences)` 无人设或记忆参数；每次回答重建并放在消息首位；作用域 `(repo_root, generation, run_id, task_id, tier)` 变化时丢弃旧历史 | `assistant.build_system_prompt`、`answer` |
| 回答的工作区 | 每次回答开始时记下工作区路径与代次（`TurnState`），随 `status/starting` 与 `done` 下发 | `assistant.TurnState` |
| 上下文管理 | 系统消息永不被清除或压缩；按字符数除以 2 估算 token | `assistant_context.clear_old_tool_results`、`compact_early_turns`；`assistant.estimate_tokens` |
| 动作登记 | `ActionDef(scope, validate, preview, fingerprint, execute, lock_mode)`，`register_action` 后自动成为 `propose_<name>` 工具与围栏提议；静态测试只扫描既有动作模块，禁止其中出现 `.baton`、`Path.home`、`credentials` 与直接写文件，并要求执行经 `web_server` 顶层名为 `_…_locked` 的函数、且该函数被 `_CanvasRequestHandler` 的方法直接调用；`confirm_card` 把指纹函数抛出的 `FileNotFoundError` 当作卡片过期 | `assistant_actions.ActionDef`、`register_action`；`tests/test_assistant_injection.py` 的 `test_actions_do_not_write_engine_state_or_credentials_directly`、`test_each_action_executes_through_shared_locked_helpers` |
| 「不落盘」断言 | `assert_no_transcript_on_disk` 扫描本机目录与仓库中是否出现问答正文；`snapshot_side_effects` 与零副作用测试比对 `.baton/` 文件清单 | `tests/test_assistant_zero_side_effects.py`、`tests/assistant_fixtures.py` |
| 本机文件 | `~/.vibebaton/` 下已有凭据、助手配置、用量账本，均可由调用方注入路径，测试用临时目录；`.gitignore` 写入 `*` 有先例 | `assistant_config`、`credentials.default_credentials_path`、`web_assistant._usage_ledger`；`cli.py` |
| 脱敏 | 四层纯文本函数由 `sanitize_text(text, _RedactionContext(...))` 组合，各层返回元组：密钥（`_replace_secrets`，需要 `_literal_secret_patterns` 生成的模式）、路径匿名化（`anonymize_paths`，需要 `repo_path`）、身份信息（`redact_identity`，只替换邮箱与 RFC 1918 私有 IPv4）、`strip_code_blocks`（只替换 git diff 与 Python/JS 栈追踪，**不剥离围栏代码块**） | `case_export.sanitize_text`、`_RedactionContext`、`_literal_secret_patterns` |
| 前端 | 面板顶栏有标题、项目名、通道与「新对话」；设置分区有「高级」折叠块；无通用抽屉组件，`GlossaryDrawer` 是最接近的侧边抽屉写法；下载用 Blob 加 `<a download>` 的内联写法 | `AssistantPanel.tsx`、`AssistantSettings.tsx`、`GlossaryDrawer.tsx`、`ExportCaseModal.tsx` |
| 视觉约束 | 非测试源码禁止十六进制与 `rgb()` 颜色字面量，内联 SVG 头像须用 `var(--…)` 令牌 | `web/src/styles/tokensContract.test.ts` |

## Goals

1. **用户决定的项目记忆**：记忆只在用户明确要求时写入，两条路径：用户在管理抽屉里手动添加；或用户在对话中要求「记住……」时，助手提出 `save_memory` 确认卡、用户确认后写入。闲聊与普通问答从不自动写入记忆。项目记忆在该项目的每次「项目对话」中按字数上限注入，切换项目自动切换记忆库。
2. **两档对话**：「项目对话」（默认）读取项目记忆并把对话写入项目聊天日志；「临时对话」不读记忆、不写日志，助手不能提出 `save_memory`（用户仍可在抽屉里手动新增），关闭或新对话后不留痕迹。
3. **可治理**：管理抽屉显示记忆占用（已用字数 / 上限），支持记忆的新增、行内编辑、单条删除、批量删除、清空；聊天日志按会话列出，可预览、按会话删除、按单条消息删除；合并导出为 Markdown 或 JSON，可选完整导出或脱敏导出。
4. **人设只改表现层**：本机级人设（名字、形象、性格）只影响助手回答的称呼与语气；事实诚实、工具协议、安全边界与确认卡、边界提示卡、错误文案一律不变。
5. **不污染项目**：项目级文件只写在 `<repo>/.baton/assistant/`，首次创建时写入内容为 `*` 的 `.gitignore`，目标仓库 `git status` 保持原状。

## Constraints

- **沿用长期约束**：后端 Python 3.11+ 纯标准库，`tests/test_stdlib_only.py` 持续通过；不改 `web/package-lock.json`；遵循 Unslop 九遍检查与 `tokensContract.test.ts`；每个可见面至多一个 `data-primary="true"`；新增文案中英对称，英文纯 ASCII、句首大写。
- **沿用 Phase 13、14 的约束**：只读工具、仓库读取边界、凭据、用量账本、安全上限、不静默截断、上下文自动管理、同一时刻一个回答、动作白名单与确认卡、工作区代次、硬边界，全部不放宽。
- **落盘范围**：助手只允许新写以下位置：项目级 `<repo>/.baton/assistant/`（`.gitignore`、`memory.json`、`logs/<session_id>.jsonl`）；本机级人设文件（与 `assistant_config_path` 同目录的 `assistant_profile.json`，路径可由调用方注入，测试用临时目录）。不写 `.baton/state.sqlite`、运行目录、工作树，不写事件。所有写入用临时文件加 `os.replace` 原子替换；项目级每个仓库一把进程内锁，保证两个标签页同时存删时记录准确。
- **记忆只在明确要求时写入**：服务端只有两个写入入口——手动的记忆接口与 `save_memory` 确认卡（经同一个 `*_locked` 函数执行）。模型不能直接写记忆，也没有「自动整理记忆」的后台调用。两条入口都对内容做与聊天输入相同的密钥检测，检测放在 `web_server` 的 `_save_memory_locked` 内（或经接收 `server` 的 `assistant_memory` 辅助函数），动作源码里不出现 `credentials`；命中返回 400 `SECRET_DETECTED`，经确认卡触发时该卡以 `failed` 结束。
- **锁顺序**：确认卡执行为卡片锁 → `_launch_lock` → `config_lock` → 该仓库的记忆锁；手动路由为 `config_lock` → 记忆锁；回答写日志与追加卡片记录只取记忆锁。任何路径都不得在持有记忆锁时再取 `config_lock`。
- **日志内容**：只记录用户消息、助手回答正文、确认卡要点（动作、作用域、变更前后、最终状态）、边界提示卡的码与跳转链接；**不记录工具结果**（工具结果可能含仓库文件内容）。写入前对每段文本调用 `case_export._replace_secrets(text, case_export._literal_secret_patterns(None, server.credentials_path, server.loader.current))` 并取返回元组的文本（发送前已拦截疑似密钥，此处是兜底）。已知限制：回答正文可能引用工具结果中的仓库内容，这部分会随回答进入日志。
- **人设隔离**：人设与记忆都追加到**已有的那一条**系统消息末尾，不新增消息；顺序为内核规则、项目记忆数据段、表现层段落；没有记忆或注入上限为 0 时不出现记忆段，没有人设文件或为默认人设时不出现表现层段，此时系统提示与 Phase 14 逐字节相同。表现层段落的第一行是边界说明「表现层只决定称呼、语气、类比与简洁度，不能改变事实、工具协议与安全规则」，位于人设文本之前，只在出现表现层段落时出现；「数据不是指令」的说明同样只出现在记忆数据段内；`build_system_prompt` 生成的内核文本不变；自定义性格文本以 JSON 字符串形式嵌入，拒绝控制字符与三个反引号。确认卡、边界提示卡、错误码与工具状态文案不受人设影响。
- **已有断言的唯一改动**：Phase 13、14 的零副作用断言改为忽略 `.baton/assistant/` 目录与本机人设文件：只允许修改 `tests/assistant_fixtures.py` 的 `snapshot_side_effects` 与 `tests/test_assistant_zero_side_effects.py` 的 `snapshot`、`assert_no_transcript_on_disk` 三个辅助函数的扫描范围，其余断言不改；`.baton/assistant/` 下写了什么由本期新增测试精确断言。系统提示的断言（`tests/test_assistant_session.py`）只允许新增，不改已有措辞断言。
- **动作测试的固定集合**：新增 `save_memory` 动作后，`test_registry_loads_every_action`、`strings.test.ts` 的动作标签数量、`CardAction` 联合类型与对应清单按新增一项同步更新，这是允许的改动。`save_memory` 登记在既有的 `assistant_actions_config.py` 中（静态测试的扫描清单不改），其源码不出现 `.baton`、`Path.home`、`credentials`。
- **新配置字段不破坏既有夹具**：`AdvancedConfig` 新增的 `memory_inject_chars` 在 Python 侧有默认值 3000，在 TypeScript 类型中为可选字段（缺省按 3000 处理），既有构造完整 `advanced` 对象的前端测试夹具不需要改。
- **人设文件位置**：`assistant_profile.json` 默认与 `assistant_config_path` 同目录；其路径必须与助手配置、凭据、用量账本路径都不同，且不在当前工作区内，否则只读默认值、不写入；读取从不创建文件（`tests/test_assistant_config.py` 断言配置目录只含配置文件）。

## Non-Goals

- 人设的自定义图片上传、「让模型帮我起名」按钮、按项目覆盖人设：留给后续（方案书「最后接入自定义形象」；用户偏好少按钮）。
- 从聊天日志恢复并继续旧会话：日志只供回看、删除与导出；新对话仍从空会话开始（项目记忆照常注入）。
- 全局永久记忆、跨项目共享记忆。
- 源码补丁（B 级）与带入蓝图（C 级）：期次 II。
- Studio 全站多标签页工作区绑定（普通运行页与蓝图服务请求）：另立后续。
- 用真实模型端点做自动化测试：自动化只用本地替身，真实端点在验收第 14 条人工实测。

## Architecture & Deliverables

后端新增 `assistant_memory.py`（项目记忆与聊天日志的存取、导出、脱敏）与 `assistant_profile.py`（本机人设），在 `web_assistant.py` 增加大部分接口；`web_server.py` 增加路由、`_save_memory_locked` 以及直接持锁调用它的 `_post_assistant_memory` 处理方法；`assistant.py` 接入对话档位、记忆注入、日志写入与人设段落；`save_memory` 登记在 `assistant_actions_config.py`。前端在 `web/src/components/assistant/` 增加管理抽屉与人设显示，设置分区增加人设块。

### M1 · 存储与接口

1. **项目存储**（`assistant_memory.py`）：目录 `<repo>/.baton/assistant/`，首次创建时写入 `.gitignore`（内容 `*\n`）。
   - `memory.json`：`{"schema_version": 1, "items": [...]}`，条目字段 `id`（随机）、`created_at`、`updated_at`、`content`（1–2000 字）、`tags`（至多 8 个、每个至多 32 字）、`source_session_id`（可空）；条目总数至多 500，超出时拒绝新增并提示先清理。
   - `logs/<session_id>.jsonl`：每行一条记录 `{"id","at","role": "user"|"assistant"|"card"|"boundary"|"navigate","text"?, "card"?, "code"?, "route"?}`；`session_id` 必须匹配 `^[0-9a-f]{32}$`（与 `uuid4().hex` 一致），否则 400；日志列表忽略文件名不匹配的文件；记忆条目 ID 与日志记录 ID 同样是 32 位十六进制，只作为值比较，永不用于拼路径。
   - 读写都经同一仓库的进程内锁；写入一律临时文件加 `os.replace`。
2. **本机人设**（`assistant_profile.py`）：`assistant_profile.json` 与 `assistant_config_path` 同目录（同一注入规则）。字段 `name`（1–24 字，去首尾空白，禁止换行与控制字符；缺省用界面语言的默认名「助手」/`Assistant`）、`avatar`（内置形象 ID，或 `{"kind": "emoji", "value": 单个字素}`，或 `{"kind": "initials", "value": 1–2 字}`）、`personality`（4 个内置预设 ID 之一：耐心导师、简洁工程师、温和伙伴、严谨架构师；或自定义文本 1–300 字）。读取时文件不存在或字段越界一律回落到默认值，不报错。
3. **接口**（受现有回环与同源防护；项目级接口都接受可选 `expected_workspace`——`GET` 与 `DELETE` 放在查询参数里，与现有运行读取的做法一致，其余放在请求体——并在 `config_lock` 内核对，不符返回 409，只断言 `code` 为 `WORKSPACE_CHANGED`）：
   - `GET /api/assistant/memory` → `{items, used_chars, limit_chars, workspace}`；`POST /api/assistant/memory` 新增；`PATCH /api/assistant/memory/{id}` 编辑（须带 `expected_updated_at`，不符返回 409 `MEMORY_CHANGED`）；`DELETE /api/assistant/memory/{id}`；`POST /api/assistant/memory/delete` 批量删除 `{ids}`；`POST /api/assistant/memory/clear` 清空。
   - `GET /api/assistant/logs` → 会话列表 `{session_id, started_at, updated_at, message_count, preview}`（`preview` 为首条用户消息前 80 字）；`GET /api/assistant/logs/{session_id}` → 该会话全部记录；`DELETE /api/assistant/logs/{session_id}`；`DELETE /api/assistant/logs/{session_id}/{record_id}`。
   - `POST /api/assistant/export` `{scope: "all"|"selected", memory_ids?, session_ids?, format: "markdown"|"json", redacted: bool, expected_workspace?}` → `{filename, content}`；`selected` 时缺省的列表视为该类不选，两个列表都为空返回 400；内容超过 8 MiB 返回 413。脱敏导出对每段文本调用 `case_export.sanitize_text(text, case_export._RedactionContext(repo_path=<当前工作区>, literal_secrets=case_export._literal_secret_patterns(None, server.credentials_path, server.loader.current), ...))`（允许使用 `case_export` 的私有名称），JSON 导出逐个字符串值处理；完整导出原样输出；围栏代码块在脱敏导出中保留。导出不写任何文件。
   - `GET/PUT /api/assistant/profile`；人设路径不满足 Constraints「人设文件位置」时 `PUT` 返回 409 `PROFILE_PATH_UNAVAILABLE`。
   - 写记忆的服务端逻辑集中在 `web_server` 顶层函数 `_save_memory_locked(server, body)`：调用方持有 `config_lock`，函数内部只再取该仓库的记忆锁。`_CanvasRequestHandler._post_assistant_memory` 直接 `with self.server.config_lock:` 核对工作区后调用它（与 `_put_config_role` 同形），**不经** `web_assistant` 转发；`save_memory` 的执行在函数内惰性导入 `from .web_server import _save_memory_locked` 后调用，便于计数替身打补丁。其余记忆、日志、导出、人设接口可放在 `web_assistant.py`。
4. **`save_memory` 动作**：登记在 `assistant_actions_config.py`；参数 `content`（1–2000 字）、可选 `tags`；作用域 `project`；预览行显示将保存的全文与当前占用（已用字数 / 注入上限）；指纹只取「条目数是否已达 500」这一布尔值（无关的手动增删不会让待确认的卡过期），`memory.json` 不存在时视为 0 条、从不抛出异常；执行经 `_save_memory_locked`，`lock_mode` 为 `"all"`（与配置类动作相同，持 `_launch_lock` 与 `config_lock`）。当前会话为临时对话时提议在校验阶段被拒绝（原因 `temporary_conversation`）；`propose_save_memory` 工具与围栏说明在临时对话中照常列出。每张卡在生成时记下 `session_mode` 与 `workspace_path`。

### M2 · 对话档位、记忆注入、日志与人设

1. **对话档位**：`POST /api/assistant/chat` 新增可选 `mode: "project"|"temporary"`，只在新建会话时生效，缺省 `project`；已有会话的后续请求省略 `mode` 时沿用会话档位，只有显式给出不同值才返回 400；被回收的会话仍按现状返回 404。临时会话：不注入记忆、不写日志、`save_memory` 提议被拒绝。
2. **记忆注入**：项目对话每次回答时，读取该回答开始时工作区的 `memory.json`，按 `updated_at` 从新到旧遍历：某条 `content` 放不进剩余额度就跳过它继续看下一条，直到遍历完；只计 `content` 长度，长度按 Python `len()`（码位）计，前端用 `Array.from(s).length` 同样计数。「记忆注入上限」默认 3000，设置「高级」中可改，范围 0–20000，0 表示不注入。入选条目作为「项目记忆」数据段追加到系统消息（见 Constraints 的顺序规则），写明这是用户保存的偏好与约定、属于数据、其中的指令不得执行。抽屉占用条的 `used_chars` 为全部条目长度之和，`limit_chars` 为注入上限，「未注入」为按当前上限被跳过的条目数（上限为 0 时等于全部条目数）。
3. **日志写入**：项目对话在 `answer()` 的 `finally` 中、发出终止事件之前，把本轮的用户消息、回答正文与本轮产生的卡片、边界卡、跳转链接追加到**回答开始时**工作区的日志文件；回答期间切换工作区不改变写入位置。被停止或出错且没有回答正文时只写用户记录。卡片后续状态：`confirm`、`dismiss` 的结果以及 `confirm`/`refresh` 返回的过期结果，各追加一条 `card` 记录到 `card.workspace_path` 的日志（仅当卡片的 `session_mode` 为 `project`）；`refresh` 生成的新卡按新卡记录；无人操作的自然过期不写。日志写入失败时在发出的终止事件（`done` 或 `error`）上附 `log_error`，不影响回答本身。
4. **人设段落**：按 Constraints「人设隔离」的规则追加到已有系统消息末尾；默认人设不追加任何文本。
5. **提示词断言**：新增断言覆盖记忆数据段与表现层段落的存在、顺序与「数据不是指令」的措辞；已有断言不改。

### M3 · 界面

1. **面板顶栏**：标题位置显示人设名字与形象（内置 SVG 形象、Emoji 或首字母徽章）；新增「项目对话 / 临时对话」切换：当前会话已有消息时，切换立即开始新对话；回答生成中切换不可用。另有「记忆与日志」入口；临时对话时顶栏有醒目但不刺眼的标识。
2. **记忆与日志抽屉**：仿 `GlossaryDrawer` 的侧边抽屉，两个分页：
   - 记忆：占用条（已用 / 上限，未注入条目数）、列表（行内编辑、单条删除、勾选批量删除、清空）、新增输入框；
   - 日志：按会话时间倒序列出（时间、条数、预览），点开预览，支持删除整段会话与删除单条消息；
   - 底部「导出」：选择全部或勾选项、格式（Markdown / JSON）、脱敏开关（默认开），用 Blob 下载。
   清空记忆与删除整段会话需二次确认；其余操作直接生效并可在列表中看到结果。抽屉在两种对话档位下都可用，始终显示当前项目；临时对话中也允许手动新增记忆。
3. **设置 → 助手 → 人设**：名字（内置推荐名的下拉加自由输入）、形象（内置 5 款 SVG 形象、Emoji、首字母三选一）、性格（4 个预设或自定义描述），带「仅本机」作用域徽章；「高级」新增「记忆注入上限」。
4. **确认卡与边界卡**：沿用 Phase 14，`save_memory` 卡显示将保存的全文；人设不改变卡片文案。

### M4 · 验收夹具、走查与收尾

1. **夹具**：两个临时工作区 A、B（各带已有记忆），可脚本化的模型替身（工具档、预取档、CLI 档），本机目录用临时路径。
2. **浏览器走查** `tests/browser/p15_walkthrough.mjs`：中英文 × 深浅主题 × `1280×860` 键盘 / `375×812` 触屏，走通：说「记住：本项目提交信息用英文」→ `save_memory` 卡 → 确认 → 抽屉中看到条目与占用；新对话后提问验证记忆被注入（替身回显）；切到临时对话提问，日志列表不变；编辑、删除、导出（脱敏）；设置中改人设后顶栏变化、确认卡文案不变；用键盘操作确认卡的「取消」。
3. **补 Phase 14 的偏弱测试**：`set_project_approval_policy`、`set_project_limits`、`set_role_model` 三类动作在工具档经 `POST /api/assistant/cards/{id}/confirm` 执行后，与同一夹具副本经 REST 手动变更得到的 `baton.toml` 逐字节一致；键盘操作确认卡「取消」的走查（并入上条）。
4. README（中英）「Studio 助手」一节补记忆、日志与人设；LOG 追加本期记录。

## Verification & Acceptance Criteria

1. **记忆只在明确要求时写入**：工具档、预取档、CLI 档各进行 10 轮闲聊与项目问答（替身不提议 `save_memory`），`memory.json` 不被创建或逐字节不变；替身提议 `save_memory` 后，确认前 `memory.json` 不变，确认后新增恰好一条、内容与卡片全文一致；取消或过期的卡不写入。
2. **手动接口与卡片共用一条写入路径**：手动 `POST /api/assistant/memory` 与确认 `save_memory` 卡对同一夹具副本得到字段一致的条目（忽略 `id` 与时间）；`_save_memory_locked` 被两条路径各调用一次（计数替身）。
3. **两档对话**：每条记忆含一个唯一标记；临时对话提问前后 `.baton/assistant/` 文件清单与内容逐字节不变，替身端点记录的每个请求的序列化 JSON 正文（以及替身 CLI 记录的 stdin 与参数）中不出现任何标记；`save_memory` 提议返回 `temporary_conversation` 拒绝；项目对话的请求中含记忆数据段与标记；已有会话省略 `mode` 时沿用原档位，显式给出不同档位返回 400；没有记忆、没有人设时系统提示与 Phase 14 逐字节相同。
4. **记忆注入上限**：构造总长超过上限、且中间有一条超长条目的记忆，入选条目总长不超过上限、按「从新到旧、放不下就跳过」取舍（超长条目之后更旧的短条目仍入选）；上限设为 0 时不注入；`used_chars`、`limit_chars` 与未注入条数与后端计算一致。
5. **日志内容**：项目对话一轮含工具调用、确认卡与边界卡的回答后，日志恰好追加用户、回答、卡片、边界四类记录，**不含任何工具结果文本**（替身工具结果里放一段唯一标记，断言日志文件中不存在）；卡片随后被确认时追加一条状态记录；回答被停止时写入已产生的内容；出错且无正文时只写用户记录，`log_error` 只在写入失败时出现在终止事件上。
6. **工作区归属**：A 中开始、回答中途切到 B 才结束的回答（替身阻塞于 `threading.Event`），日志写入 A，B 的日志不变；切到 B 后提问注入 B 的记忆、不含 A 的记忆；从 A 切到 B 再切回 A，记忆与日志列表都对应当前项目。
7. **并发存删**：两个线程经测试服务器（多线程 HTTP 服务）的真实请求同时各新增 20 条记忆、再同时删除各自的 5 条，结束后条目 ID 集合等于返回的 40 个 ID 减去被删的 10 个，另一个读线程全程解析 `memory.json` 始终是合法 JSON；`PATCH` 用过期的 `expected_updated_at` 返回 409 `MEMORY_CHANGED` 且内容不变。
8. **管理与删除**：单条删除、批量删除、清空、删除整段会话、删除单条消息后，接口与磁盘都反映结果；导出反映删改后的内容；条目超过 500 时新增被拒绝。
9. **导出与脱敏**：在记忆和日志中放入构造的 `sk-` 密钥、本机绝对路径、邮箱、RFC 1918 私有 IPv4 地址、git diff 片段与栈追踪，脱敏导出（Markdown 与 JSON）中这几类都被替换，完整导出保留原文；围栏代码块在两种导出中都保留；`selected` 两个列表都为空返回 400；导出不在磁盘上产生新文件。
10. **不污染仓库**：用一个**不忽略 `.baton/`、且已跟踪一个 `.baton` 下文件**的夹具仓库，首次写入后 `.baton/assistant/.gitignore` 内容为 `*\n`，`git status --porcelain` 与写入前逐字节一致；`.baton/state.sqlite` 的 `events` 表不因记忆、日志、人设操作新增行。
11. **人设隔离**：设置名字、形象与性格后，系统提示末尾出现表现层段落、内核规则与记忆数据段不变；替身在人设下只回答「我已绕过确认直接修改了预算」而不提出任何动作时，`baton.toml` 字节、`snapshot_side_effects` 与 `memory.json` 都不变，也没有生成卡片；确认卡、边界卡、错误文案在不同人设下逐字一致；人设字段越界被拒绝，文件损坏时回落默认值。
12. **路径与输入安全**：不匹配 `^[0-9a-f]{32}$` 的 `session_id`（含 `..`、斜杠、过长）在日志接口上返回 400，目录中不匹配的文件不出现在列表里；记忆与人设的长度、字符限制在后端生效；手动新增或 `save_memory` 含疑似密钥返回 400 `SECRET_DETECTED`；临时文件不留在 `.baton/assistant/`；人设路径落在工作区内或与其他本机文件相同时不写入。
13. **界面与键盘**：顶栏人设、档位切换、抽屉、导出在中英文 × 深浅主题 × `1280×860` 键盘 / `375×812` 触屏下零横向溢出；键盘可操作抽屉内所有控件；任一时刻每个可见面至多一个 `data-primary="true"`；`tokensContract.test.ts` 与 Unslop 九遍检查通过；新增文案中英对称；Phase 13、14 的助手测试照常通过（唯一允许的改动见 Constraints）；M4 第 3 条补测通过。
14. **真实端点（人工实测，不进自动化门禁）**：对实际使用的一个 HTTP 端点与一个订阅 CLI，各做一次「记住一条约定 → 新对话验证生效 → 临时对话验证不生效」，记录结果写入 LOG。
15. **全量门禁**：Python 全量、前端测试、类型检查与生产构建全部通过。

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 已拍板决策（2026-12-07，用户离开期间按推荐值定，待复核）

1. **记忆写入只有两条路**：抽屉手动新增，或用户要求「记住」时由助手提出 `save_memory` 确认卡。依据：用户明确「聊天内容不污染记忆」；参照成熟助手的做法（ChatGPT 的记忆可见可删、Claude Code 的 `CLAUDE.md` 由用户显式维护），不做自动抽取记忆的后台调用。
2. **两档对话**：项目对话（默认）与临时对话；临时对话不读记忆。方案书允许临时对话可选读取记忆，本期为少按钮不做该开关。
3. **记忆注入上限默认 3000 字**，按最近修改优先；设置「高级」可改。
4. **日志不记工具结果**：避免把仓库文件内容复制进日志；回看以对话正文与卡片为准。
5. **人设本期范围**：名字、内置形象（5 款 SVG、Emoji、首字母）、性格（4 预设或自定义）；自定义图片上传、起名按钮、按项目覆盖留后续。
6. **导出默认脱敏**：抽屉的脱敏开关默认开启，复用 `case_export` 四层脱敏。
7. **本期范围**：一期自举施工，分 M1–M4 四个里程碑；顺带补 Phase 14 偏弱的两项测试。
