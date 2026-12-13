# VibeBaton Studio Workbench, Phase 31: 默认模型机制（推荐随目录走、首次确认、新型号提醒）

- **状态**：已立项（2026-12-13，按自动推进授权采用全部 10 条推荐取舍立项，待用户复核）。前两版草稿经 Fable 5.2 Medium 对照代码复核两轮，共修正 6 项。Phase 30 的规范归档为 `docs/RFC_STUDIO_WORKBENCH_P30.md`。回退标签 `pre-rfc-p31-20261213`。
- **来源**：用户 2026-12-13 提出的方案（首次按推荐确认默认模型；已配置的模型有更新型号时在启用工作流前提醒；打开 Studio 或运行前扫描模型），以及宿主会话的评估与修正。用户已同意立项、先出规范。
- **代码事实**：原草稿按 `main`（`ebff2d5`）核对，立项时 `main` 已推进至 `b52527d`（含 Phase 30「新手上路」与 `579d0c6`）。实现与审查以符号名为准，Phase 30 对 `model_catalog.py`、`scene_mode.py`、`GuidedSetupStep.tsx` 等处已有改动，需基于当前 `main` 实现。
- **施工方式**：使用 VibeBaton 自举运行完成施工（按用户 2026-12-13 要求），由宿主会话负责立项、盯控、异常修复、终审与合入。
- **期次编号**：本期占用 Phase 31；原预留给「Studio 助手第一批」的期次顺延为 Phase 32 建议。

## 动机

每出一个新型号（这次是 GPT-6.3 Astra），产品就要改一轮代码。原因是「推荐谁」这一层写死了具体型号：

- `model_catalog.TIER_RECOMMENDATIONS`：各角色的推荐表。引导流程的推荐阵容（`recommend_role_assignment`、前端的 `recommendRoleSpec`）和头脑风暴模型的自动选择（`brainstorm.auto_select_l0_model`）都读它。
- `scene_mode.SCENE_DEFAULTS`：场景模式默认表。
- `presets/*.baton.json`（8 个预设，工作流实验室的画布模板）与前端演示模式用的 `web/src/data/presets/*.ts`。
- `panel.SHIPPED_DEFAULT_MEMBERS`、`baton.example.toml`。
- 前端离线兜底的 `BUILTIN_MODEL_CATALOG`（`GuidedSetupStep.tsx`）；`crossReview.ts` 的 `BUNDLED_MODEL_IDS` 与后端的 `panel_cross_review._BUNDLED_IDS`。
- 几十处钉住这些型号的测试。

而「有什么模型、多少钱」已经是实时的：模型目录每天同步，并实时读 Codex 等工具自己的模型清单，`_rank_catalog` 已经把更高版本排在前面；「模型单价」每天同步，`gpt-6.3-astra` 的价格已在缓存里；Arena 榜单每天同步。

另外两个缺口：

- 第一次使用时，引导第一步在就绪后自动进入下一步（`autoContinue`），算出来的推荐阵容没有征得用户同意就被存成「上次使用的阵容」。
- 用户已保存的配置里的型号过时了，产品不会告诉他。

## Goals

1. **版本升级零维护**：同一产品线出了更高版本、并且用户的提供方确实提供它时，推荐、场景默认表、预设自动解析到它，不需要改代码和测试。
2. **首次使用要确认**：第一次用时展示推荐阵容，用户同意才生效；不同意就自己配好模型再运行。已有配置的用户不受打扰。
3. **新型号提醒**：用户要启动工作流时，如果这次要用的模型在同一产品线、同一提供方有更高版本可用，提醒并让他选择是否更换。
4. **用户已保存的型号只有在他同意后才会被本期的逻辑改动**。
5. **扫描不拖慢界面和发车**。

## Constraints

本期不改引擎调度，不改 SQLite 表结构，不改 `baton.toml` 的写法。`src/vibebaton/` 只用 Python 标准库。

### 1. 产品线与后继型号（`src/vibebaton/model_catalog.py`，纯函数）

1. **`model_line(model_id) -> tuple[str, str] | None`**：返回（家族，产品线）。
   - 家族用现有的 `_FAMILY_ID_PATTERNS` 判定，判不出来返回 `None`。
   - 先用现有的 `_SNAPSHOT_PATTERN` 去掉型号末尾的日期快照，再按 `-` 拆开。
   - 去掉 `_model_version` 会当成版本号的那一段连续片段。形如 `o3` 的片段保留字母 `o`。版本号也在去掉快照之后的型号上取。
   - 其余片段按原顺序用 `-` 连起来就是产品线。
   - 例：`gpt-6.3-astra` 与 `gpt-6.2-astra` 是 `("openai", "gpt-astra")`；`gpt-6.2-sol` 是 `("openai", "gpt-sol")`；`gpt-6.2-astra-mini` 是 `("openai", "gpt-astra-mini")`；`claude-opus-5-5` 与它带日期的快照都是 `("claude", "claude-opus")`；`gemini-4-carbon` 是 `("gemini", "gemini-carbon")`；`deepseek-v4.1-flash` 是 `("deepseek", "deepseek-flash")`；`o3` 是 `("openai", "o")`，`o4-mini` 是 `("openai", "o-mini")`。
2. **`successor_of(provider, model_id, models) -> ModelCatalogEntry | None`**：返回同时满足下列条件的目录条目里版本最高的一个，没有则 `None`。
   - 与 `model_id` 同一产品线，且两者的版本（`_model_version`）都不为空。
   - `provider` 在它的 `providers` 里。
   - 可用：`status` 是 `latest`，或是 `synced` 且通过 `scene_mode._is_usable_entry` 现在的判定（把这个判定挪到 `model_catalog`，两边共用）。
   - 版本严格高于 `model_id` 的版本。带日期快照的同版本不算后继。
3. **不找后继的情况**：`claude_sub` 的别名（`opus`、`sonnet`、`haiku`、`fable`，它们由 Claude Code 自己解析到最新）；`model_line` 返回 `None`；版本为空的型号。用户配置里不在目录中的型号（自定义模型）也不找。随产品发布的默认值不受「必须在目录中」限制：代表型号被目录淘汰后，仍按它的产品线找后继。
4. **目录条目增加 `provider_listed: list[str]`**：在 `_catalog_snapshot` 里填入，表示哪些提供方自己的清单里确认有这个型号。
   - 命令行工具：`cli_models` 里有该提供方的键、且清单含这个型号（`codex_sub`、`agy_sub`、`gemini_sub`）。
   - 厂商接口探测（`vendor_models`）：按家族映射到接口提供方，openai → `openai_http`，gemini → `gemini_http`，deepseek → `dsh_deepseek`；anthropic 不映射。
   - 内置的 `latest` 条目：对它列出的每个提供方都算。
   - `claude_sub` 与 `dsh_opencode` 没有可读的清单，同步来的新型号对它们永远不算。
   后继的 `availability` 据此取值：提供方在 `provider_listed` 里为 `provider_list`，否则为 `feed`（只在公开行情里出现）。
5. **`latest_in_line(provider, model_id, models) -> str`**：有 `availability` 为 `provider_list` 的后继就返回它的 ID，否则返回 `model_id`。只在公开行情里出现的后继不被默认值自动采用。
6. **强度与速度**：换到后继时，规格串经 `normalize_spec` 处理：原强度合法就保留，否则取最接近的合法值；速度档按 `normalize_spec` 现有规则处理。

### 2. 随产品发布的默认值按产品线解析

代码和预设文件里现有的具体型号保留不动，含义变为「这条产品线的代表」。在下面这些出口处，用 `latest_in_line` 对着调用方传入的目录解析：

1. `recommend_role_assignment` 返回的 `model`。
2. `aligned_tier_recommendations`：一条推荐列了多个提供方时，各提供方的解析结果可能不同。按原来的提供方顺序，相邻且结果相同的提供方合并成一条，其余拆成相邻的多条，提供方的先后顺序不变。`GET /api/models/catalog` 的 `tier_recommendations` 因此是解析后的结果，前端的 `recommendRoleSpec` 不用改。
3. `brainstorm.auto_select_l0_model` 读 `TIER_RECOMMENDATIONS["L0"]` 的那一步。
4. `scene_mode.recommend_scene_table` 取 `SCENE_DEFAULTS` 的那一步，对每个候选提供方分别解析；候选提供方是就绪的提供方里，提供代表型号或它的后继的那些。「评审与执行尽量不同型号」的比较用首选提供方的解析结果。
5. 预设：`presets.load_preset` 增加可选参数 `models`，给了目录就解析节点里的型号（别名和目录里没有的写法原样保留）。只有 `GET /api/presets` 与 `GET /api/presets/{id}` 在加载画布内容时传入实时目录。发车不经过预设，`baton graph`、MCP 的 `baton_validate_graph`、`POST /api/graph/simulate` 不传，行为不变。
6. `TIER_RECOMMENDATIONS` 的 `note_en`、`note_zh` 不再写版本号（例如「GPT Astra」）。
7. `panel_cross_review._model_and_effort` 与前端 `crossReview.ts` 的 `modelAndEffort`：内置型号白名单只用于识别「型号后面跟着强度」的旧写法。两边都改为：传入的目录里有这个型号时按整体识别，不拆。两边的结果必须一致。后端有两处调用：发车时生成确认快照（`web_server.py` 里调 `build_confirmation_snapshot` 的那一处）和会审执行时配对（`panel.py` 里调 `canonical_model_key` 的那一处），两处都传 `get_model_catalog()["models"]`。
8. `panel.SHIPPED_DEFAULT_MEMBERS` 不解析：它只用来和示例配置逐项比较，判断会审阵容是否被改过。
9. 只用内置目录（`BUNDLED_MODELS`）时，以上所有出口的结果与现在逐字相同。

### 3. 首次使用

1. **判定在前端做，不加后端字段**：`getLineupProfiles()` 返回的 `last_used` 为 `null`、并且本次会话里还没有接受过推荐，即为第一次用。读取失败按「不是第一次」处理。设置页「已保存的阵容」里的自动组队开关（`ProjectLineups.tsx` 的 `toggleAutoTeam`）现在会在 `last_used` 为空时顺手写入一份阵容；改为 `last_used` 为空时这个开关不可用，并提示先在引导里确认阵容。
2. **引导第一步**（`GuidedSetupStep.tsx`）：第一次用、并且当前阵容没有被手工改过（`customized` 不为真）时：
   - 不自动进入下一步（`autoContinue` 不生效）。
   - 原来的阵容说明换成一张推荐卡，逐角色列出推荐的工具、型号、思考强度。
   - 主按钮「使用推荐阵容」：先保存 `last_used` 并等它成功，再进入下一步，同时在会话里记下「已接受」。保存失败时留在原地并提示，可以重试。现有的 `handleConfirmLineup` 不等待保存结果，这条路径要改成等待。
   - 次按钮「我自己配置」：进入下一步但不写 `last_used`，发车栏的阵容编辑区展开。
3. **发车的门**：第一次用、并且阵容没有被手工改过时，开始按钮不可用，并说明原因和出路（回上一步接受推荐，或在这里改阵容）。用户在发车栏改过任何一个角色后（现有的 `changeLineup` 会把 `customized` 置真），门打开。门只加在 `GuidedBrainstormStep.tsx` 计算 `launchable` 的条件里；存在待重放的发车请求（`pendingLaunch`）时不拦。
4. 不新增「设备默认阵容」这个存储：新会话本来就用 `last_used` 预填，接受推荐即写入它。

### 4. 新型号提醒

1. **查询接口** `POST /api/models/upgrades`，请求体 `{"lineup": {"roles", "model_overrides"}, "panelists"?: [...], "scenes"?: {...}}`，三个字段就是发车请求里的同名字段。服务端检查：
   - 阵容里每个角色的型号；会审专家的型号；提交的场景表里的每一项。
   - 当前项目 `baton.toml` 里各角色的 `fallback`（项目用的不是 TOML 配置或仍是示例配置时跳过）。
   返回 `{"upgrades": [...], "refreshing": bool}`。每项含：
   - `fingerprint`：`model-upgrade:<provider>:<from_model>-><to_model>`。
   - `provider`、`from_model`、`to_model`、两者的显示名、`availability`。
   - `price_from`、`price_to`：经 `pricing.resolve_model_pricing`，取不到为 `null`。
   - `slots`：用到它的每个位置，含类型（角色、会审专家、场景格、项目配置的备用）、标识、原规格串和换后的规格串（强度、速度在这里体现）。
2. **不再提醒**：`studio_settings.json` 增加键 `dismissed_model_upgrades`（指纹列表，最多 200 条，超出时去掉最旧的）。接口 `POST /api/models/upgrades/dismiss`，请求体 `{"fingerprints": [...]}`。查询接口不返回已关掉的项。指纹含目标型号，所以再出更高版本时会重新提醒。不复用 `dismissed_alerts.json`：它上限 50 条、与运行提醒共用，会被挤掉。
3. **换项目配置的接口** `POST /api/config/role-models`，请求体 `{"fingerprints": [...], "expected_workspace": {...}}`。在 `config_lock` 内一次读写 `baton.toml`：把各角色的主型号与 `fallback` 里，提供方和型号与所选指纹完全相同的项换成后继（规格串经 `normalize_spec`）。沿用现有按文本定点替换、保留注释的写法（`_set_toml_table_literals`）；`fallback` 写成行内数组的整体替换。写前写后各用 `tomllib` 解析一遍，结构除这些型号外必须相同，否则不写并返回错误；`fallback` 写成 `[[roles.x.fallback]]` 表数组的配置因此会返回错误、不写。项目不是 TOML 配置或仍是示例配置时返回 `{"changed": [], "skipped": "..."}`，不创建文件。
4. **发车确认卡**（`GuidedLaunchBar.tsx` 的 `launchConfirmation`）：
   - 打开确认卡时调查询接口。存在待重放的发车请求（`guided_pending_launch`）时不查询、不显示。
   - 有结果就显示一块「有更新的型号」，每项一行：原型号 → 新型号；强度有变化时写出；价格写「价格不变」、前后价格或「暂无价格」；`availability` 为 `feed` 的标注「未经本机验证」。
   - 四个动作，都不是主按钮：「全部更换」「逐个选择」「这次不换」「不再提醒」。
   - 「这次不换」只在本次打开 Studio 期间有效（内存里记指纹）。
5. **更换的执行顺序与失败处理**：
   - 第一步：选中的项里有项目配置的备用时，调上面的接口。失败就停下并提示，其余都不动。
   - 第二步：选中的项里有场景格、并且场景表是用户保存过的（自定义的）时，用现有的 `PUT /api/scene-mode` 保存换好的场景表，请求里带上当前的 `state`。失败就停下并提示。场景表不是自定义的时不调这个接口，只换会话里的状态，否则它会被存成自定义。
   - 第三步：替换当前会话的阵容、会审专家和场景表状态。会审专家有变化时派发现有的 `lineupChanged`，让交叉评审的确认重新来过。`customized` 保持原值。确认卡按新的请求重算。
   - 三处各自独立生效，不做跨文件回滚。停在某一步时，已成功的保留；再次打开确认卡时，查询结果只剩还没换的项。
   - 阵容来自某份已命名的保存阵容时，更换后它与那份不再相同，按现有逻辑不再显示为那份阵容。已保存的那份不改。
6. **「角色与模型」里的被动提示**（`ProjectDefaults.tsx`）：某个角色的主型号有后继时，在该行显示「有新型号：X」，点击只把下拉框选到它，仍由用户保存。
7. **无人值守的发车不提醒也不改型号**：`baton run`、MCP 的 `baton_start`、直接调接口照常运行。每次创建运行时，只读目录缓存检查这次实际使用的型号和项目配置的备用，有没被关掉的后继就写一条 `model_upgrade_available` 事件（Studio 发车也写）。`baton doctor` 的输出增加一段，列出项目配置里各角色主型号与备用的后继。

### 5. 扫描

1. 目录缓存增加 `local_refreshed_at`：本机探测（`refresh_local_catalog`，以及完整同步里的探测）最近一次完成的时间。它不是缓存的必需键，旧缓存没有它时视为从未探测。
2. `POST /api/models/catalog/sync` 增加 `background: true`：立即返回 `{"ok": true, "started": bool}`。
   - 公开行情过期时做完整同步。
   - 否则，`local_refreshed_at` 比 `cli_scan_cache_minutes`（默认 10 分钟，可以是 0）更旧时只做本机探测。
   - 都不满足，或设置了 `VIBEBATON_DISABLE_MODEL_SYNC=1` 时，`started` 为假。
   - 不带 `background` 时行为与现在相同。
3. **同一时间只跑一个刷新**：每日同步线程、前台同步、强制扫描工具时附带的本机探测、新的后台刷新，四个入口共用一把新的锁。
   - 这把锁只在四个入口的最外层拿，`sync_model_catalog` 内部调 `refresh_local_catalog` 时不再拿。它不能是读目录用的 `_CACHE_LOCK`：`get_model_catalog` 每次读目录都拿那把锁，探测期间占着会让发车等待。
   - 已有刷新在跑时：后台请求返回 `started: false`；强制扫描工具附带的那次本机探测直接跳过；每日同步线程和前台同步等它结束。
   - `refresh_local_catalog` 写回前在 `_CACHE_LOCK` 内重读缓存，不覆盖刚写入的行情数据。
   - `GET /api/models/catalog` 的 `cache` 增加 `refreshing: bool`。
4. Studio 页面加载时调一次后台刷新。打开发车确认卡时再调一次；查询接口在有刷新进行时返回 `refreshing: true`，确认卡随后轮询目录接口的 `refreshing`，变为假后重新查询一次，这次重新查询不再触发刷新。
5. 发车流程不等待任何探测或网络请求。

### 6. 权限

查询、不再提醒、换项目配置三个新接口与现有的角色配置写入（`PUT /api/config/roles/{role}`）、目录同步接口同样对待：不列入 `_LOCAL_DESKTOP_ONLY_HANDLERS`。不再提醒的接口在 `config_lock` 内读写 `studio_settings.json`，与现有的场景模式保存一致。

### 7. 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. 本期的升级逻辑只通过三条路改用户保存的型号：换项目配置的接口、发车确认卡里保存场景表、用户自己在「角色与模型」里保存。并且只改用户选中的那些项。推荐解析（Constraints 第 2 节）从不改写任何已保存的内容。`last_used` 仍由现有的发车路径在发车成功后写入。
2. 后继只在同一产品线、同一提供方、更高版本、可用的条目里找。不跨产品线，不为别名找后继，不为用户配置里的自定义模型找后继。
3. 只用内置目录时，推荐、头脑风暴模型的自动选择、场景默认表、预设的结果与本期之前逐字相同；钉住这些结果的既有测试不改就通过。
4. 目录里有同一产品线的更高版本、就绪的提供方自己的清单里有它时，上述出口解析到它。只在公开行情里出现的后继不被自动采用。
5. 本期新增的任何逻辑都不让发车等待探测或网络请求；刷新同一时间只有一个。
6. 无人值守的发车不弹提醒，不改变所用的型号。
7. 第一次用且阵容没被手工改过时，Studio 界面不能发车，引导第一步不自动进入下一步；接受推荐并保存成功后一定能发车；`last_used` 不为空的用户看不到推荐卡；待重放的发车请求不被门拦住。
8. 被「不再提醒」关掉的后继不再出现；之后出现的更高版本会重新提醒。
9. 换型号后的规格串都是 `normalize_spec` 的输出，不产生该提供方不接受的强度。
10. 换项目配置时，`baton.toml` 除被换的型号外，解析后的结构不变；任何一步失败都不留下写了一半的文件。
11. `src/vibebaton/` 只用标准库。界面文案英文纯 ASCII、中文含汉字、不用 emoji；样式不用原始颜色值，不用 `--status-passed*` 与 `--status-waiting*`；发车确认卡仍然只有一个主按钮；不改 `guided.m3` 的顶层键。

**只需接受（不算缺陷）**：

1. 厂商推出一条全新的产品线时，它的档位靠 `_classify_remote_model` 的关键词判断，判不准需要人工补。预览版（`-preview`）自成一条线，不会成为正式版的后继。本期解决的是同一产品线的版本升级。
2. `claude_sub` 与 `dsh_opencode` 没有可读的模型清单：推荐里它们的型号不会自动跟上新版本，提醒里会给出并标注「未经本机验证」。接口类提供方只有配了密钥且探测成功时才有清单。
3. `baton init` 仍然原样复制 `baton.example.toml`，里面的型号不随目录变。用命令行新建的项目从示例里的型号起步，`baton doctor` 会列出可升级的型号。
4. 首次使用的门只在 Studio 界面上拦。直接调接口或用命令行发车不受它约束。
5. 前端离线兜底用的内置目录不知道更新的型号。
6. 榜单不改变各角色推荐的顺序：角色推荐仍是人工维护的产品线顺序，榜单照旧只用于会审专家和场景模式的补位。
7. 命令行工具的探测仍是串行的，一次完整刷新最坏要一分多钟，但它在后台。
8. 提醒只检查这次发车要用的型号和项目配置的备用。已保存但这次没用到的阵容不检查，也不会被更换改写。
9. 更换涉及的三处存储各自独立生效，没有跨文件的事务。
10. 换项目配置的接口只支持 `fallback` 写成行内数组的 `baton.toml`（示例配置就是这种写法）。写成表数组的返回错误，需要用户自己改。
11. 远程会话（手机）也能调三个新接口，与现在它能改角色配置一致。

## Milestones

### M1: 产品线、后继与默认值解析（后端纯逻辑）

- **范围**：修改 `src/vibebaton/model_catalog.py`、`scene_mode.py`、`presets.py`、`brainstorm.py`、`panel_cross_review.py`、`panel.py`、`web_server.py`（本里程碑只改生成确认快照的那一处调用）；新增 `tests/test_model_lines.py`；在 `tests/` 下新增一份固定的目录样本（内置目录加上若干更高版本的 `synced` 条目，部分带 `provider_listed`）供本期各测试共用。
- **交付**：Constraints 第 1 节；第 2 节第 1 到 4、6、7（后端一侧）、8、9 条，以及第 5 条里 `presets.py` 的参数。
- **验证**：`python scripts/run_tests_parallel.py test_model_lines test_model_catalog test_effort_invariants test_scene_mode test_presets test_workflow_recommend test_workflow_recommend_tiers test_panel_auto_team test_panel_cross_review test_brainstorm_hardening test_stdlib_only`

### M2: 接口、存储与无人值守（后端）

- **范围**：修改 `src/vibebaton/web_server.py`（含一次改多个角色主型号与备用的写入函数，与现有的 TOML 编辑函数放在一起）、`model_catalog.py`、`studio_settings.py`、`cli.py`、`engine.py`（只加写事件的一处）、`docs/guided2/session_contract.md`；新增 `tests/test_model_upgrades_api.py`。
- **交付**：第 2 节第 5 条里两个接口传入目录；第 4 节第 1 到 3、7 条；第 5 节第 1 到 3 条；第 6 节；契约文档。
- **验证**：`python scripts/run_tests_parallel.py test_model_upgrades_api test_model_lines test_model_catalog test_presets test_guided_api test_web_server test_sandbox_cli test_stdlib_only test_no_console_window`

### M3: 推荐卡、发车门与提醒（前端）

- **范围**：修改 `web/src/api/client.ts`、`web/src/components/guided/GuidedSetupStep.tsx`、`GuidedWorkbench.tsx`、`GuidedBrainstormStep.tsx`、`GuidedLaunchBar.tsx`、`crossReview.ts`、`web/src/components/settings/ProjectDefaults.tsx`、`ProjectLineups.tsx`、`web/src/App.tsx`（只加页面加载时的后台刷新）、`web/src/i18n/messages.ts`，以及各自的测试文件。既有用例只在它断言的行为被本期明确改变时才改（`crossReview` 的识别规则、第一次用时不自动进入下一步、接受推荐时等待保存、`last_used` 为空时自动组队开关不可用）。
- **交付**：第 3 节；第 4 节第 4 到 6 条；第 5 节第 4 条；第 2 节第 7 条的前端一侧。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`

## Verification & Acceptance Criteria

1. `tests/test_model_lines.py` 覆盖：Constraints 第 1 节列出的每个例子；跨产品线不算后继；别名、判不出家族、版本为空的型号没有后继；日期快照不算后继；提供方不提供时没有后继；`synced` 条目低于下限时不算；`provider_list` 与 `feed` 的区分；`latest_in_line` 不采用 `feed` 后继；代表型号被目录淘汰后默认值仍能解析；换后的规格串是 `normalize_spec` 的输出。
2. 同一组断言分别对内置目录和固定样本跑：对内置目录，各出口与现在逐字相同；对固定样本，解析到更高版本，多提供方的推荐按结果拆开。`panel_cross_review` 与 `crossReview.ts` 对同一批输入给出相同结果。
3. `tests/test_model_upgrades_api.py` 覆盖：查询结果的各字段与 `slots`；项目是示例配置或非 TOML 时跳过备用；不再提醒之后不返回、出现更高版本后重新返回、超过 200 条时去掉最旧的；换项目配置只改选中的项、主型号与备用都能换、注释保留、写入失败时文件不变、表数组写法返回错误且不写、非 TOML 与示例配置返回 `skipped` 且不建文件；刷新的四个入口不并发、探测期间读目录不被挡住、强制扫描在已有刷新时跳过附带探测、不带 `background` 时行为不变、关闭同步时 `started` 为假、目录接口的 `refreshing` 随刷新起止变化；各种发车方式都写事件但不改型号，被关掉的后继不写。
4. 前端测试覆盖：`last_used` 为空且未手工改过时显示推荐卡、不自动进入下一步、开始按钮不可用；接受时等保存成功才进入下一步，保存失败留在原地，成功后门是开的；选「我自己配置」后改一个角色门就打开；有待重放请求时门不拦；阵容读取失败时不显示推荐卡；`last_used` 为空时自动组队开关不可用。确认卡里的提醒块、四个动作、`feed` 的标注、价格三种显示；有待重放请求时不查询；更换按三步顺序执行，某一步失败时停下且之后的不执行；场景表不是自定义的时不调保存接口；会审专家变化时派发 `lineupChanged`；「这次不换」在同一页面内不再出现；轮询到刷新结束后只重新查询一次；「角色与模型」里的提示只改下拉框不保存；确认卡仍只有一个主按钮。
5. 浏览器走查（终审时由宿主做，临时端口、隔离的用户目录）：全新的用户目录下看到推荐卡并接受后能发车；选「我自己配置」后不改阵容不能发车，改一个角色后能发车；用固定样本目录让已保存的型号出现后继，走完四个动作，并核对 `baton.toml` 的备用确实被换掉；中英文界面各看一遍。

全量门禁：

```bash
python scripts/run_tests_parallel.py --keep-going
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

Python 全量在干净的工作树里跑。立项时 `main` 上已有两处不属于本期的失败（`npm run typecheck` 的 9 个错误，`test_guided_api.test_change_labels_match_the_studio_copy`），本期以「不新增失败」验收；它们若在施工前被修掉，则以全部通过验收。

## 立项时确认的取舍（按自动推进授权采用推荐值，待用户复核）

按自动推进授权采用以下 10 条推荐值立项，待用户复核；如有调整可随时改。

1. **「第一次用」的判定**：这台电脑没有「上次使用的阵容」。只要发过一次车或接受过一次推荐，就不再出现推荐卡。连带的一处改动：设置页的自动组队开关在还没有「上次使用的阵容」时不可用，因为它现在会顺手写入一份阵容。
2. **不新增「设备默认阵容」**：接受推荐就写入「上次使用的阵容」，新会话本来就用它预填。代价是它会随每次发车更新。另一种做法是单独存一份不随发车变化的默认阵容，多一处存储和一套优先级规则。
3. **「我自己配置」的含义**：进入下一步，在发车栏里逐个角色改；至少改过一个角色才能发车。
4. **推荐只自动跟上「提供方自己清单里有」的新型号**。Codex、Antigravity、Gemini 命令行有清单，会自动跟上；各家接口在配了密钥且探测成功时也有。Claude 订阅和经 dsh 调用的 DeepSeek 没有清单，推荐里它们的型号不会自动变，要等提醒或人工改。这样做是为了不向新用户推荐一个他的订阅还用不了的型号。
5. **榜单不改变角色推荐的顺序**：现在的角色推荐来自人工维护的顺序表，不是实时榜单。本期只让这张表按产品线跟上最新版本。要让榜单参与角色推荐的排序，建议另立一期。
6. **首次使用的门只在界面上拦**，命令行和接口不拦。
7. **「这次不换」的有效期是本次打开 Studio**，下次打开会再提醒；想彻底不提醒就点「不再提醒」。
8. **更换的范围**：这次发车要用的角色型号、会审专家、场景表，加上项目配置里的备用模型。其他已保存的阵容不动。三处存储各自生效，不做跨文件回滚。
9. **`baton init` 和示例配置不动**。
10. **换预设里的 GPT-6.2 不再单独做**。核对后发现预设只是工作流实验室的画布模板，发车并不经过它；本期合入后，画布上看到的预设型号会自动显示为同一产品线的最新型号，预设文件里的字面型号保持原样。另外，你之前说的「GPT-6.2 Sol Max 换成 GPT-6.3 Astra High」是跨产品线的调整，不会自动发生；如果要把随产品发布的推荐里 Sol 那一档改成 Astra，那是改推荐表本身，请单独告诉我。
