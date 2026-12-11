# VibeBaton Studio Workbench, Phase 22: 场景模式——按任务领域分配执行与审核模型

- **状态**：已完成。自举运行 `run-request-706a41b7…7c5fbf` 的 M1 通过，M2 每次机械门禁均通过但连续三次被里程碑评审退回触发熔断；2026-12-10 在分支 `p22-manual-finish` 上收尾 M2 热加载一致性并完成 M3、M4，经独立子代理盲审 `PASS`、全量回归与 `7865` 隔离浏览器复测通过后合入 `main`（`a63357d`），随后更新中英文 `README`（`3013e0a`）并按用户决定采纳 Gemini 文案顾问的两条建议（中文定名「任务分工」、分工表执行列在前，`7114d8b`）。原状态行：已立项生效。Phase 21 的 RFC 归档为 [RFC_STUDIO_WORKBENCH_P21.md](RFC_STUDIO_WORKBENCH_P21.md)。2026-12-09 用户提出需求并给定六组默认模型，离开前授权按推荐值自定；Phase 21 于 2026-12-10 合入后立项。文末列出期间自行拍板的决策，等用户复核。初稿经两轮对抗复核：第一轮后端、前端各一份（阻断 10 处，应修 19 处，小问题 18 处），第二轮核对一致性（阻断 2 处，应修 7 处，小问题 13 处），已全部改入。
- **来源**：用户 2026-12-09 的需求（原话见文末「需求原文」）。
- **代码事实**：按 2026-12-09 的 `main`（`9c28345`）核对，Phase 21 合入后又按 2026-12-10 的 `main`（`f2a8a7e`）复核：本文引用的引擎、设置、排名和前端文件在这期间没有变化，`web_server.py` 的几个落点按符号名重新核过。行号会漂移，以符号名为准。

### 评审口径

本期动到任务派发的并发路径：供应方槽位、冷却、多个目标依次尝试。Phase 21 的教训是，并发边界如果不先划线，修复会越补越多。所以「Constraints」里有一节「必须保证与只需接受」，把两类情形分开列了出来。里程碑评审请以那一节和验收标准为准：

- 违反「必须保证」的任何一条、验收标准没有满足、或者真实的功能错误，是阻断项。
- 「只需接受」里列出的情形不是缺陷。
- 两张清单都没有提到的并发交错，只要不违反 Goal 7（没开场景模式时不变）和 Goal 2（场景目标失败后一定落回阵容），就不算阻断项，请写进建议。

### 动机

现在一次运行里，每个角色只有一个模型：

- Guided 发车时阵容的 `model_overrides` 覆盖全部角色，`_resolve_task_worker_model` 的第一个分支（`role_name in overrides`）直接返回阵容里的模型。所以后端、前端、文案任务都由同一个执行模型做，由同一个模型审。
- 各家模型在不同领域的差距是实测存在的。本机 Arena 缓存（2026-12-08、12-09 的榜）：
  - 网页开发榜（`webdev/overall`）：Claude Fable 5.2 第 1，Claude Opus 5.5 第 2，GPT-6.2 Astra 第 4，Gemini 4 Neon 第 6。
  - 文字写作榜（`text/creative_writing`）：Gemini 4 Carbon 第 1，Claude Opus 5.5 第 2，Gemini 4 Neon 第 4，GPT-6.2 Astra 第 73。
- 用户给定了一张按「领域 × 级别」分工的默认表，并要求：
  - 每个场景模型不可用时都落回阵容；
  - 可用模型够多时弹一次提醒，由系统按排名推荐分工，用户选「开启」才生效。

## Goals

1. 开启场景模式的运行里，每个计划任务有一个**领域**：`backend`、`frontend` 或 `copy`。规划模型标注；没标时用确定性规则推断。领域与级别（核心、批量）组成六个**场景**。
2. 这些运行里，任务的执行模型和逐任务审核模型取自**场景表**。场景模型用不了时（供应方冷却中、撞限额、登录失效、调用出错）不等冷却，立即改用下一个备用，最后落回阵容；落到阵容之后的等待规则与现在相同。
3. 中、大项目的核心任务增加一次逐任务审核。评审结论本身不会让任务失败，也不会开人工决策：它只能让执行者带着意见重做，重做次数用完就照常合入，交给里程碑评审把关。
4. 系统给出推荐分工：内置默认表里的模型可用就用，缺的按 Arena 榜补。可用模型达到门槛、用户还没表态时，Studio 弹一次提醒；用户选「开启」才生效。
5. 用户可以在设置里开关场景模式、逐格调整、恢复推荐。
6. 看得见：任务卡和任务列表显示领域，`task_allocated` 事件带场景。
7. 没开场景模式的运行，行为、事件、响应和发给模型的提示都与现在一致。现有测试一个都不改。

## Constraints

### 术语

- **领域**（domain）：`backend`、`frontend`、`copy`。`backend` 兼作通用：脚本、配置、非界面测试等都归它。
- **级别**（level）：`core`、`bulk`。由**这一次尝试的执行角色**决定：`critical_executor` 为 `core`，`bulk_worker` 为 `bulk`，其他角色没有场景，按阵容执行。
- **场景**（scene）：`<domain>_<level>`，共六个：`backend_core`、`backend_bulk`、`frontend_core`、`frontend_bulk`、`copy_core`、`copy_bulk`。
- **槽位**（slot）：`review`、`execute`。
- **目标串**（spec）：`provider:model@effort`，可带 `+fast`；模型不收档位时是 `provider:model`。与阵容 `model_overrides` 的值同一格式。
- **场景表**（table）：

  ```json
  {"frontend_core": {"review": ["claude_sub:claude-fable-5-2@high"],
                     "execute": ["claude_sub:claude-opus-5-5@high", "agy_sub:claude-opus-5-5@high"]}}
  ```

  每个槽位是一个目标串列表：第一个是首选，后面的是备用，按顺序尝试；列表为空表示这个槽位直接用阵容。完整的表有六个场景、每个场景两个槽位。
- **阵容**：运行的 `model_overrides`（Guided 发车时覆盖全部角色）加上各角色在 `baton.toml` 里的 `fallback`。本期不改它的任何行为。
- **场景运行**：发车时带了场景表的运行（见「发车」）。下文的新逻辑只对场景运行生效。

### 新模块 `src/vibebaton/scene_mode.py`

只做计算：不读时钟，不访问网络，自己不读写文件（唯一的例外是快照里没有目录时调 `model_catalog.ensure_resolved`，它会读一次随包的预设文件）。包含下面「领域识别」「默认表与推荐」「校验与规范化」三节的全部函数和常量。

### 领域识别

**`TaskSpec` 新增字段** `domain: str | None = None`（`schemas.py`），放在现有最后一个字段 `pinned` 之后（有测试按位置构造 `TaskSpec`）：

- `from_dict`：`data.get("domain")` 是字符串，且 `strip().lower()` 后是三个领域之一，就取这个值；其他情况（缺失、类型不对、别的字符串）一律为 `None`，不报错。
- `to_dict`：`domain` 为 `None` 时**不输出这个键**。这样不带领域的计划序列化结果与现在逐字节相同。
- 计划文件、`spec_json` 都通过 `to_dict` 写出，不需要别的改动。

**规划提示**：`prompts/l1_planner.md` 不改；引擎 `_ensure_plan` 里现有的那段提示文字也不改（`tests/test_engine_lean_flow.py` 和 `tests/test_engine_project_size.py` 逐字断言了它）。只在场景运行里，往提示中追加一段，位置在 `_SMALL_PROJECT_PLAN_RULES` 那一项之后、`# Master RFC` 之前。新增模块级常量 `_SCENE_PLAN_RULES`：

```text
## Task domains
- Also set every task's `domain` to one of "backend", "frontend", "copy". Use "frontend" for UI components, styles, client-side state and their tests; "copy" for work whose main output is text for people to read (documentation, README, UI strings and i18n message files, prompt templates); "backend" for everything else (server code, CLI, scripts, configuration, data, non-UI tests). When a task mixes kinds, choose the one most of its `allowed_paths` belong to.

```

常量以两个换行结尾，与 `_SMALL_PROJECT_PLAN_RULES` 的写法一致。

**`classify_path(path: str) -> str`**：

1. 转小写，`\` 换成 `/`，按 `/` 切成段。扩展名取最后一段里最后一个 `.` 之后的部分；最后一段没有 `.` 就没有扩展名。
2. 扩展名属于 `{md, mdx, txt, rst}`，或任意一段等于 `docs`、`i18n`、`locales`、`locale`、`l10n` 之一：`copy`。
3. 否则，扩展名属于 `{tsx, jsx, vue, svelte, css, scss, less, html}`，或任意一段等于 `web`、`frontend`：`frontend`。
4. 否则 `backend`。

按上面顺序判断，所以 `web/src/i18n/messages.ts` 是 `copy`，`web/src/api/client.ts` 是 `frontend`，`web/**` 是 `frontend`，`**/*.md` 是 `copy`，`tests/test_x.py` 是 `backend`。

**`majority_domain(paths: Sequence[str]) -> str | None`**：对每个路径调 `classify_path`，取出现次数最多的领域；次数相同时按 `backend`、`frontend`、`copy` 的顺序取靠前的；`paths` 为空返回 `None`。

**`paths_in_text(text: str) -> list[str]`**：取出所有单行反引号片段（一对反引号之间，内部不含反引号和换行），保留同时满足下面三条的：

- 整个片段只由 `A-Z a-z 0-9 _ . * / \ -` 组成；
- 含有 `/` 或 `\`；
- 以「`.` 加 1 到 5 个字母或数字」结尾。

例如反引号里的 `web/src/api/client.ts` 保留；`README.md`（没有斜杠）、`GET /api/runs/{id}`（有空格和花括号）、`store.get_events`（没有斜杠）都不保留。

**`infer_domain(task: TaskSpec) -> tuple[str, str]`**，返回（领域，来源），按顺序取第一个成立的：

1. `task.domain` 非空：`(task.domain, "planner")`。
2. `task.allowed_paths` 非空：`(majority_domain(task.allowed_paths), "paths")`。
3. `paths_in_text(task.description)` 非空：`(majority_domain(这些路径), "text")`。这一条主要服务小项目的精简流程：那里没有规划调用，唯一的任务没有 `allowed_paths`，`description` 里带着整份 RFC。
4. 否则 `("backend", "default")`。

**`scene_for(domain: str, role_name: str) -> str | None`**：`critical_executor` 返回 `f"{domain}_core"`，`bulk_worker` 返回 `f"{domain}_bulk"`，其他角色返回 `None`。

### 默认表与推荐

**内置默认表** `SCENE_DEFAULTS`，每格是（目录模型 ID，思考档位）。模型是用户给定的，不换：

| 场景 | `review` | `execute` |
|---|---|---|
| `backend_core` | `gpt-6.2-astra`，`xhigh` | `gpt-6.2-sol`，`high+fast` |
| `backend_bulk` | `gpt-6.2-sol`，`max` | `deepseek-v4.1-flash`，`max` |
| `frontend_core` | `claude-fable-5-2`，`high` | `claude-opus-5-5`，`high` |
| `frontend_bulk` | `claude-fable-5-2`，`medium` | `claude-opus-5-5`，`medium` |
| `copy_core` | `gemini-4-carbon`，`medium` | `gemini-4-neon`，`medium` |
| `copy_bulk` | `gemini-4-neon`，`high` | `gemini-4-hydrogen`，`high` |

**目录**：下面各函数用到的目录都是 `snapshot.catalog`；它为 `None` 时用 `model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)`。

**可用目标**：`usable_targets(snapshot) -> list[tuple[str, ModelCatalogEntry]]`。

- 供应方取 `workflow_recommend._ready_providers(snapshot)`，保持它返回的顺序。
- 对每个就绪供应方、每个目录条目：供应方在条目的 `providers` 里，且 `status == "latest"`，就是一个可用目标。口径与 `panel.build_auto_panel_settings` 的候选一致。

**`recommend_scene_table(snapshot, ranking) -> dict`**，返回 `{"table", "sources", "ranking_as_of"}`。`sources` 的结构是 `{<scene>: {"review": <来源>, "execute": <来源>}}`，六个场景都有。按六个场景、每个场景先 `review` 后 `execute` 的顺序，逐格计算：

1. **默认**：在目录里按 ID 找到默认模型的条目，取它的 `providers` 中已就绪的那些，保持条目里的顺序。
   - 至少有一个时：首选是第一个就绪供应方；其余就绪供应方里类型为 `cli` 的（`ProviderReadiness.kind == "cli"`）依次作为备用，`http` 类型的不自动加入（避免订阅用尽后不知不觉改走按量计费的接口）。
   - 每个目标串都经过 `model_catalog.normalize_spec(provider, model, effort, 目录)`，用它返回的 `spec`。供应方不支持的档位或 `+fast` 由它纠正。
   - 来源记为 `"default"`。
2. **按排名补位**（默认模型没有任何就绪供应方时）：
   - 候选是可用目标里 `cost_tier` 符合这个槽位的那些：

     | 级别 | 槽位 | 允许的 `cost_tier` |
     |---|---|---|
     | `core` | `review` | `flagship` |
     | `core` | `execute` | `flagship`、`standard` |
     | `bulk` | `review` | `flagship`、`standard` |
     | `bulk` | `execute` | `standard`、`eco` |

   - 排序键：`(这个领域榜单上的名次，没有名次的排最后；供应方在就绪列表里的序号；条目的 rank；条目的 id)`。名次用 `panel_ranking.model_rank(ranking, SCENE_BOARDS[domain], entry)`。
   - `SCENE_BOARDS = {"backend": "Agentic Code", "frontend": "Visual & Structure", "copy": "UX & Copy"}`。
   - 算 `execute` 时，如果同一场景的 `review` 已经选了某个模型，而候选里还有别的模型，就跳过那个模型（同一场景里尽量不让一个模型自己审自己）。
   - 选中排序第一的目标。档位取 `entry.get("provider_defaults", {}).get(provider) or entry["default_effort"]`，再经 `legal_default_effort(…, allowed_efforts(entry, provider))`。目标串用 `model_catalog.join_spec(provider, entry["id"], effort)` 拼（档位为空时不带 `@`）。备用的规则同上：同一模型的其他就绪 `cli` 供应方。
   - 选中的模型在榜单上有名次时来源记为 `"ranking"`，否则记为 `"catalog"`。
3. **没有候选**：这一格为空列表，来源记为 `"none"`。运行时这个槽位直接用阵容。

同一格里重复的目标串只保留第一个。`ranking_as_of`：只要有一格的来源是 `"ranking"`，取 `ranking["as_of"]`；否则为 `None`。

**`scene_offer(snapshot) -> dict`**，返回 `{"eligible", "usable_models", "families"}`：

- `usable_models` 是可用目标里不同模型 ID 的个数，`families` 是不同 `family` 的个数。
- `eligible = usable_models >= SCENE_MIN_MODELS and families >= SCENE_MIN_FAMILIES`，两个常量分别是 4 和 2。只有一家模型时各领域会选到同一批模型，开启没有意义，所以要求至少两家。

**`target_options(snapshot) -> list[dict]`**：给界面做下拉选项用。每个可用目标一项，顺序同 `usable_targets`：

```json
{"provider": "claude_sub", "model": "claude-opus-5-5", "label": "Claude Opus 5.5", "family": "claude",
 "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": "medium"}
```

`efforts` 是 `allowed_efforts(entry, provider)`；`default_effort` 的算法同上面第 2 步的档位（`efforts` 为空时是 `""`）。

### 后端领域的榜单

`panel_ranking.py`：

- 新增 `EXTRA_BOARDS: dict[str, tuple[str, str]] = {"Agentic Code": ("agent_task_outcome", "code")}`。`PERSPECTIVE_BOARDS` 不动，专家小组不受影响。
- `sync_panel_ranking` 新增关键字参数 `boards: Mapping[str, tuple[str, str]] | None = None`，为 `None` 时用 `PERSPECTIVE_BOARDS`。函数体里原来用 `PERSPECTIVE_BOARDS` 的两处改用这个参数。不传参数时行为不变，`tests/test_panel_ranking.py`、`tests/test_wave2_bulk_t3.py` 不用改。
- 新增 `resolve_scene_ranking_cache_path(catalog_cache_path=None) -> Path`：与排名缓存同目录，文件名 `scene_ranking_cache.json`。
- `start_daily_sync` 的循环里，在原有调用之后再调一次 `sync_panel_ranking(cache_path=<场景缓存路径>, boards=EXTRA_BOARDS, …)`，`fetcher` 的传法与原调用相同。场景缓存路径是 `Path(cache_path).with_name("scene_ranking_cache.json")`。
- 新增 `read_scene_ranking(catalog_cache_path=None) -> dict | None`：分别用 `read_panel_ranking` 读两个缓存文件，把 `boards` 合并（同名时取场景缓存的），`as_of` 取两者较大的；两个都读不到时返回 `None`。
- 任何一步读不到排名都只是没有名次，推荐照常进行（来源为 `"catalog"`）。

### 校验与规范化

**`validate_scene_table(raw: object) -> dict`**：返回补全后的表（六个场景、每个两个槽位，缺的补空列表），下列情况抛 `ValueError`：

- 不是 dict；有六个场景之外的键；场景的值不是 dict；有 `review`、`execute` 之外的键；
- 槽位不是字符串列表，或去重后多于 4 个；
- 某个目标串（去掉首尾空白后）不含 `:`，或 `:` 前后有一边为空，或带 `@` 但 `@` 后为空。

目标串按去掉首尾空白后的值保存；同一槽位里重复的只保留第一个（先去重，再数个数）。

**`normalize_scene_table(table, snapshot) -> tuple[dict, list[dict]]`**，对一张已通过校验的表：

- 目标串的供应方不在就绪供应方里：删掉，记 `{"scene", "slot", "before", "after": "", "reason": "provider_not_ready"}`。
- 其余的经 `model_catalog.normalize_spec_string(spec, 目录)`；`changed` 为真时换成它的 `spec`，记 `{"scene", "slot", "before", "after", "reason": <它的 reason>}`。
- 纠正之后同一槽位里出现重复的，只保留第一个。
- 返回规范化后的表和这些记录。

### 设置的存储与接口

场景模式的开关和用户改过的表存在**这台设备上这个用户**的 `~/.vibebaton/studio_settings.json` 里，键是 `scene_mode`，与 `anthropic_workspace_id` 一样有自己的读写函数。推荐分工和是否达到门槛则按当前工作区的配置和就绪情况现算，随工作区变化。

`studio_settings.py` 新增（对 `scene_mode` 模块的导入写在函数内部，保持这个模块顶层没有重依赖）：

- `load_scene_mode(credentials_path) -> dict`，返回 `{"state": "unset" | "on" | "off", "table": dict | None}`。
  - 文件里没有 `scene_mode`、或它不是 dict、或 `state` 不是 `"on"`/`"off"`：返回 `{"state": "unset", "table": None}`。
  - `table` 用 `validate_scene_table` 检查，不通过时当作 `None`。
- `save_scene_mode(credentials_path, state, table=None) -> dict`：`state` 必须是 `"on"` 或 `"off"`，`table` 必须是 `None` 或能通过 `validate_scene_table`，否则抛 `ValueError`。`table=None` 表示不保存表（跟随推荐）。写入方式与现有函数相同：`_write(credentials_path, {**_document(credentials_path), "scene_mode": {...}})`。返回值同 `load_scene_mode`。

HTTP（凭据路径都用 `self.server.credentials_path`）：

- `GET /api/scene-mode`，处理函数 `_get_scene_mode`。响应：

  ```json
  {"state": "unset", "customized": false,
   "eligible": true, "usable_models": 13, "families": 4, "min_models": 4, "min_families": 2,
   "recommended": {"table": {}, "sources": {}, "ranking_as_of": "2026-12-09"},
   "table": {}, "adjustments": [], "options": []}
  ```

  - 就绪快照用 `self._readiness()`，排名用 `panel_ranking.read_scene_ranking(<目录缓存路径>)`。
  - `customized`：保存了 `table`（非 `None`）。
  - `table` 是下一次发车会用的表：保存了表时是 `normalize_scene_table(保存的表, snapshot)` 的结果，`adjustments` 是它的记录；没保存时就是推荐表，`adjustments` 为空。
  - `options` 是 `target_options(snapshot)`。
  - 就绪检查失败时沿用 `_readiness` 抛出的 `READINESS_UNAVAILABLE`。
- `PUT /api/scene-mode`，处理函数 `_put_scene_mode`。请求体 `{"state": "on" | "off", "table"?: object | null}`。
  - 处理顺序：先调 `self._readiness()`（失败就直接报错，什么都不保存）；再校验请求体；再保存；最后用同一份快照组出与 GET 相同结构的响应。
  - 没有 `table` 键：处理函数先 `load_scene_mode` 取出已保存的表，原样再存回去。`table` 为 `null`：清掉保存的表，之后跟随推荐。
  - `ValueError` 返回 400，`OSError` 返回 500，与 `_put_studio_settings` 相同。
- 两个路由登记在 `ROUTES` 里 `/api/studio-settings` 旁边。

### 发车

`POST /api/runs/start` 新增可选字段 `scenes`（一张场景表）。`_start_run` 里：

- 有 `scenes` 而没有 `lineup` 时返回 400：`scenes requires a lineup`，与 `lean_flow` 的规则相同。
- `validate_scene_table` 抛 `ValueError` 时返回 400（`_BadRequest`）。
- 在 `_preflight` 通过之后，另调一次 `self._readiness()` 取快照，用它调 `normalize_scene_table`。目标串被删或被纠正都不算错误，发车照常。带 `scenes` 的发车因此多一次就绪检查（有扫描缓存时很快；用户把缓存时长设为 0 时会多扫描一次），本期接受，不改 `_preflight` 的签名。
- 规范化后至少有一个非空槽位时，写入 `selection["scenes"] = {"version": 1, "table": <规范化后的表>}`；全空时不写这个键。
- `selection` 照旧随 `guided_launch_selection` 事件保存，所以场景表是这次运行的快照，运行中不变。
- 服务端发车时**不读**设置里的场景模式：客户端发了什么就用什么，与阵容一致。
- 请求不带 `scenes` 时，这一段代码不执行，响应和事件与现在相同。

修订（`_request_changes`）：新增 `_run_scenes(self, run) -> dict | None`，写法照 `_custom_panelists`：读这次运行最近一条 `guided_launch_selection` 事件里的 `scenes`，是 dict 就返回，否则返回 `None`。`_request_changes` 在组 `selection` 时，父运行有 `scenes` 就原样带到子运行，写在 `lean_flow` 那一行旁边。`_run_selection` 的返回值不改。

命令行、MCP 和 Pro 模式的发车没有 `guided_launch_selection`，不支持场景模式。

### 引擎

**读取场景表**：新增 `_run_scene_table(self, run_id) -> dict | None`。取 `self._guided_launch_selection(run_id).get("scenes")`；它是 dict、`table` 能通过 `validate_scene_table` 时返回补全后的表，其余情况返回 `None`。返回 `None` 的运行不走下面任何一条新逻辑。

**计划阶段**（`_ensure_plan`）。从已有计划文件恢复的分支不变。其余路径里，场景表不为 `None` 时：

- 规划流程的提示里追加 `_SCENE_PLAN_RULES`（见「领域识别」）。
- 在计划对象建好之后、写计划文件之前（精简流程是 `_lean_flow_plan` 之后；规划流程是 `PlanDAG.from_dict` 和 `_lean_small_plan` 之后）：
  - 对每个任务调 `infer_domain`，把领域写回 `task.domain`；
  - 写一条事件 `scene_domains_resolved`，actor 为 `engine`，message 为 `f"Task domains: {b} backend, {f} frontend, {c} copy"`，payload 为 `{"tasks": {<task_id>: {"domain", "source"}}}`。

从已有计划文件恢复时不再推断，也不再写这条事件：领域已经在计划文件里。

**`_dispatch_provider` 新增关键字参数** `skip_on_cooldown: bool = False`，返回类型改为 `CLIResult | None`。它为真时，拿到供应方槽位之后、进入现有的冷却等待循环之前，如果 `self.store.get_provider_cooldown(active_provider.name) > 0`，直接返回 `None`：不等待，不写任何事件，不记 `role_invoked`。默认值下行为不变。（三家订阅通道的并发都是 1，并行的同领域任务会排在同一个槽位上；第一个撞限额后，排在后面的要靠这一条才不会进去干等。）

**`_invoke_role` 新增参数** `preferred: Sequence[str] = ()`，放在现有最后一个参数 `fallback_on_error` 之后。为空时函数行为与现在完全相同。不为空时，在现有循环之前依次尝试：

```python
for spec in preferred:
    if spec.partition(":")[0] not in cfg.providers:
        <写 scene_fallback，target=spec，reason="provider_missing">
        continue                      # resolve_role 遇到不认识的供应方前缀不会报错，必须先查
    target_role, target_provider = cfg.resolve_role(role_name, model_overrides={role_name: spec})
    if (target_provider.name, target_role.model) == (provider.name, role.model):
        break                         # 这个目标就是阵容目标：不再尝试它和它后面的备用，交给原有流程
    target = f"{target_provider.name}:{target_role.model}"
    if self.store.get_provider_cooldown(target_provider.name) > 0:
        <写 scene_fallback，reason="cooldown">
        continue                      # 冷却中：不等，换下一个
    res = await self._dispatch_provider(run_id, cfg, role_name, target_provider, target_role.model,
                                        full_prompt, workdir, artifact_key, record_role=True,
                                        task_id=task_id, milestone_id=milestone_id, skip_on_cooldown=True)
    if res is None:
        <写 scene_fallback，reason="cooldown">
        continue                      # 排队期间供应方进入了冷却
    if res.status == "ok":
        self.store.reset_provider_backoff(target_provider.name, only_if_expired=True)
        return res, target
    if res.status == "rate_limited":
        wait_sec = self.store.trigger_provider_cooldown(
            target_provider.name, backoff_schedule=target_provider.cooldown_backoff_sec,
            reason=(res.stderr or res.stdout)[:240], explicit_wait_sec=res.retry_after_sec)
        <写 quota_rate_limited：actor=target_provider.name，
         message=f"{target_provider.name} hit rate limit; cooldown {wait_sec:.1f}s"，
         payload={"wait_sec": wait_sec, "model": target_role.model}>
    <写 scene_fallback，reason=res.status>
                                      # 任何失败都换下一个；全部试过后进入原有流程
```

- 限额那几行照抄现有循环里的写法，只是把 `active_provider`、`active_model` 换成这里的目标；不带现有循环里的重试计数和 `following_auth_failure`。
- 用 `resolve_role` 解析目标串，是为了与阵容覆盖走同一套规则（包括 `claude_sub` 的模型名映射）。
- `scene_fallback` 事件：actor 为 `role_name`，带 `task_id`、`milestone_id`，message 为 `f"{target} unavailable ({reason}); trying the next target for {role_name}"`，payload 为 `{"role": role_name, "target": target, "reason": reason}`。`reason` 是 `provider_missing`、`cooldown`，或调用返回的状态（`rate_limited`、`auth_failed`、`error`、`timeout` 等）。
- 首选和备用都试过（或遇到 `break`）之后，进入现有流程：按阵容解析的角色目标，加上角色自己的 `fallback`，等待冷却的次数等一切照旧。**「落回阵容」就是这段原有代码**，本期不改它。
- 执行类调用也一样：场景模型出任何错都先落回阵容，阵容也失败时才按现有规则处理（写 `task_exec_error`、升级或失败）。
- 供应方并发槽位满时照常排队（`_provider_slot`），不算不可用。

**`_run_review` 新增两个关键字参数**：`preferred: Sequence[str] = ()` 和 `max_rate_limit_waits: int | None = None`。前者原样传给 `_invoke_role`；后者不为 `None` 时传给 `_invoke_role` 的同名参数，为 `None` 时不传（用它的默认值）。

把 `_run_review` 里那句 `"Reviewer returned malformed JSON"` 提成模块级常量 `_MALFORMED_REVIEW_PREFIX`，原处改为 `f"{_MALFORMED_REVIEW_PREFIX}: {exc}"`，生成的文字不变。

**`_execute_task`**：函数开头取一次 `table = self._run_scene_table(run_id)`。`table` 为 `None` 时下面全部不发生。否则 `domain = spec.domain or "backend"`。（这个函数里 `spec` 是任务的 `TaskSpec`；下面用 `target_spec` 指场景表里的一个目标串。）每次尝试里：

- `scene_id = scene_for(domain, current_role) if table is not None else None`。`scene_id` 为 `None` 时这次尝试按阵容执行，不带场景。下面「执行」各条都以 `scene_id` 不为 `None` 为前提。
- **执行**：
  - `exec_specs = table[scene_id]["execute"]`。
  - `_resolve_task_worker_model` 照常调用，签名和内部逻辑不改。把它返回的 `(provider, model)` 另存为 `lineup_target`（没有场景时也存，值就是原来的目标）。
  - 现有的 `dispatch_overrides` 那几行（角色不在 `overrides` 里、且目标不等于角色默认值时，把目标写进 `dispatch_overrides`）改为用 `lineup_target` 比较和取值，不用 `spec.assigned_model`。否则场景目标会被写成阵容目标，真正的阵容就丢了。没有场景时 `lineup_target` 等于原来的目标，这几行的结果不变。
  - 在 `exec_specs` 里找第一个供应方前缀在 `cfg.providers` 里的 `target_spec`，用 `cfg.resolve_role(current_role, model_overrides={current_role: target_spec})` 解析出供应方和模型，赋给 `provider`、`model`（现有代码后面用这两个变量组 `worker_target`、`spec.assigned_model` 和 `task_allocated` 的 payload）；`reason` 改为 `f"Scene {scene_id}: {target_spec}; the lineup is the fallback."`；`pin_honored` 为 `False`。找不到这样的 `target_spec` 时这三个值都不变。
  - `task_allocated` 的 message 格式不变（`Allocated {id} to {provider:model}`，前端按这个格式解析）；payload 在原有键之外加 `scene`、`domain`。
  - 调 `_invoke_role` 时 `model_overrides` 是上面的 `dispatch_overrides`，另传 `preferred=exec_specs`。
  - `schedule_step_up` 在 `scene_id` 不为 `None` 时直接返回 `False`：场景分工与阵容覆盖一样算明确指定，不做自动升档。（Guided 发车的运行里角色都在 `overrides` 中，它本来就返回 `False`；这条规则管的是角色不在 `overrides` 里的情形。）
- **原有的逐任务审核**（`reviewer_role` 非空的分支）：只加一处，`partial(self._run_review, …)` 多传 `preferred=(table[scene_id]["review"] if table is not None and scene_id is not None else ())`。评审结论的处理、驳回计数、升级、范围修订等全部不动。
- **升级**：批量任务升级后 `current_role` 变成 `spec.escalate_role`。它是 `critical_executor` 时，`scene_id` 自然变成同一领域的 `core`，执行和审核都改用核心那一行。这是上面规则的结果，不需要另写代码。

**新增的核心任务审核**。在原有的 `if reviewer_role:` 分支之后加一个 `elif` 分支，同时满足下面各条时进入：

- `table` 不为 `None`，这次尝试的 `scene_id` 以 `_core` 结尾；
- `spec.reviewer_role is None`（规划规则第 7 条要求核心任务如此）；
- 运行不是小项目：`self._guided_project_size(run_id) != "small"`（没有记录规模、返回 `None` 时按非小项目处理）；
- `"micro_orchestrator" in cfg.roles`；
- `table[scene_id]["review"]` 非空。槽位为空就不加这次审核，与没开场景模式时一样由里程碑评审把关。

走到这里时机械门禁没有失败（门禁失败且没有评审者时，现有代码已在前面返回失败；任务没有 `verify_cmd` 时门禁没有运行）。分支内：

```python
self.store.update_task(run_id, spec.id, status=TaskStatus.REVIEWING)
diff_text = get_diff_against(worktree_dir, base_ref=milestone_branch)
try:
    verdict = await self._run_review(
        run_id=run_id, reviewer_role="micro_orchestrator", target_id=spec.id,
        context_title=f"Task {spec.id}: {spec.title}", acceptance_criteria=spec.acceptance_criteria,
        diff_text=diff_text, workdir=worktree_dir, artifact_key=f"{spec.id}_scene_review_{attempt}",
        overrides=overrides, task_id=spec.id, milestone_id=milestone_id, allowed_paths=allowed_paths,
        preferred=table[scene_id]["review"], max_rate_limit_waits=0,
    )
except (_ProviderQuotaExhausted, _ReviewerUnavailable):
    <写 task_scene_review_unresolved，reason="reviewer_unavailable">       # 然后照常合入
else:
    self.store.update_task(run_id, spec.id, last_review_json=verdict.to_dict())
    malformed = verdict.summary.startswith(_MALFORMED_REVIEW_PREFIX)
    if verdict.verdict == VerdictKind.PASS:
        <写 task_review_passed，actor=verdict.reviewer，message 同原有分支>   # 然后照常合入
    elif (verdict.verdict in (VerdictKind.MINOR_FIX, VerdictKind.MAJOR_REWORK) and not malformed
          and review_reject_count < max_rejects):
        review_reject_count += 1
        self_heal_count = 0                                               # 重做这一轮有完整的自愈次数
        <持久化 review_reject_count；写 task_review_rejected，actor 和 message 同原有分支>
        feedback_context = <与原有驳回分支相同的文字：Reviewer requested … Address every blocking_issue + 结论 JSON>
        continue                                                          # 同一个执行者带着意见重做
    else:
        <写 task_scene_review_unresolved>                                  # 然后照常合入
```

- 这次审核以 `micro_orchestrator` 角色执行（用它的提示词）；首选和备用来自场景表，都不可用时落回阵容里 `micro_orchestrator` 的模型。
- 落到阵容之后：阵容目标撞限额时不再重试（`max_rate_limit_waits=0`），直接算没有评审者。但阵容目标所在的供应方如果已经在冷却中，现有代码会先等这一次冷却结束再调用；本期不改这一点（见「已知限制」）。
- **评审结论本身不会让任务失败，也不会开人工决策**：通过就合入；`MINOR_FIX`、`MAJOR_REWORK` 让同一个执行者重做，最多 `max_rejects` 轮；其余情况写 `task_scene_review_unresolved` 后照常合入，由里程碑评审把关（与现在核心任务的把关方式相同）。
  - 原因：现有的驳回流程里，核心任务不能再升级，一次 `MAJOR_REWORK` 或超过上限的 `MINOR_FIX` 会直接把任务判为失败。给原本没有逐任务审核的核心任务加审，不能让评审结论变成新的失败方式。
  - **重做的那一轮按现有规则执行**：执行、白名单检查、门禁、自愈都照旧。重做把门禁改坏、自愈次数用完仍不过时，任务会按现有规则失败。这是加审带来的剩余风险，本期接受；重做开始时把 `self_heal_count` 清零就是为了把它压低。
- `task_scene_review_unresolved` 的 `reason`，按下表从上到下取第一个成立的：

  | 情形 | `reason` |
  |---|---|
  | 没有评审者能运行，包括登录失效（`_ProviderAuthExpired` 是 `_ProviderQuotaExhausted` 的子类，这里有意一并接住，不开登录决策） | `reviewer_unavailable` |
  | 评审输出不是合法 JSON（不让执行者为此重做） | `malformed_review` |
  | 评审者返回 `PLAN_AMENDMENT` | `plan_amendment` |
  | 重做轮数用完后仍是 `MINOR_FIX` 或 `MAJOR_REWORK` | `rejects_exhausted` |

- 事件的 actor 为评审者（没有评审者时为 `engine`），带 `task_id`、`milestone_id`，message 为 `f"Scene review left open ({reason}); the milestone review decides"`，payload 为 `{"reason", "verdict", "summary", "review_reject_count"}`；没有评审结论时 `verdict`、`summary` 为 `null`。

**不改的调用**：规划、里程碑评审、里程碑修复轮、冲突解决、终审、专家小组，都只用阵容。里程碑级的调用横跨多个领域，用通用的阵容更合适。

### 「落回阵容」的对应关系

| 场景槽位 | 以哪个角色执行 | 都不可用时用阵容里的 |
|---|---|---|
| `*_core.execute` | `critical_executor` | `critical_executor` 的模型及其 `fallback` |
| `*_bulk.execute` | `bulk_worker` | `bulk_worker` 的模型及其 `fallback` |
| `*_bulk.review` | 任务的 `reviewer_role`（默认 `micro_orchestrator`） | 该角色的模型及其 `fallback` |
| `*_core.review`（新增的核心任务审核） | `micro_orchestrator` | `micro_orchestrator` 的模型及其 `fallback` |

两种少见的情形里，`*_core.review` 不走新增的那个分支，而是走原有的逐任务审核流程（以任务自己的 `reviewer_role` 执行，评审结论按现有规则处理，可以让任务失败）：批量任务升级到 `critical_executor` 之后仍需审核时；规划模型给核心任务写了 `reviewer_role` 时。

阵容本身沿用现有做法：系统按就绪情况推荐（`recommend_workflow`），或者用户手动改过的那一份。本期不另设一套。

### 必须保证与只需接受

**必须保证**（任何交错下都成立）：

1. 没有场景表的运行不走任何新逻辑：调用次数、事件、提示文字与现在相同。
2. 场景目标只有两种结局：某一个成功并返回；或者全部试过（或遇到与阵容相同的目标）之后进入原有的阵容流程。不会停在一个失败的场景目标上，也不会跳过阵容流程。
3. 场景目标不等待冷却：发起前查到冷却就跳过；排队拿到槽位后查到冷却就不发起（`skip_on_cooldown`）。
4. 新增的核心任务审核里，评审结论和评审者不可用都不会把任务置为失败，也不会开人工决策。
5. 场景表在一次运行里不变：只从这次运行的 `guided_launch_selection` 事件读取。
6. `task_allocated` 的 message 格式不变；它的 payload 里的 `provider`、`model` 与 message 里的目标一致。
7. 保存场景模式不丢 `studio_settings.json` 里的其他键，写入沿用现有的原子写法。

**只需接受**（不要求防住；出现时结果仍然正确，只是多花一次调用或晚一步生效）：

1. 多个并行任务同时查到「供应方没有在冷却」，各自发起调用。其中一个撞限额后，已经发出的其他调用照常进行，可能各自再撞一次限额、各写一条 `scene_fallback`。不要求跨任务去重。
2. 拿到槽位、查过冷却之后，到调用真正发出之前的那一瞬间，供应方进入冷却：这次调用照常发出。
3. 引擎在场景审核结束与任务合入之间重启：这个任务会再执行一次、再审核一次，然后合入。不要求恰好一次。
4. 场景目标与阵容目标在同一个供应方上：场景目标触发的冷却由阵容那一步按现有规则等完。
5. 失败的场景目标没有记忆：登录失效、调用出错不产生冷却，后面的任务还会先试它一次。
6. 发车时的就绪快照与运行中的实际可用情况不一致：运行中靠落回机制处理，不回头改场景表。
7. 两个 Studio 窗口同时改设置：后保存的整张表覆盖先保存的，不合并，不做版本检查。`GET` 与 `PUT` 同时到达时，`GET` 可能返回保存前的状态。
8. App 里连续几次读取：只保证最后采用的是最新一次读取的结果；提醒可能因此晚一次读取才出现。
9. 修订和停止重规划沿用父运行的场景表，不看当前设置。

### Studio

**与未提交改动的避让**：`main` 工作区里另有一项工作的未提交改动，涉及 `GuidedBrainstormStep.tsx` 和 `GuidedLaunchBar.tsx` 的第 2 行（`../../lib/motion` 的 import）与 `prefersReducedMotion` 函数，以及 `messages.ts` 里的 `SETTINGS_EN`、`SETTINGS_ZH`。本期在这三个文件里：

- 不改动第 1、2 行，新增的 import 放在 import 块的末尾；
- 不碰 `prefersReducedMotion`；
- 新增文案全部放在 `guided.m3.lineup.sceneMode.*`（`GUIDED_M3_EN`、`GUIDED_M3_ZH` 的 `lineup` 之下），不动 `SETTINGS_*`。不能在 `guided.m3` 下新开顶层分组：`i18n.test.ts` 把它的顶层键钉死了。

**客户端**（`web/src/api/client.ts`）：

- 类型 `SceneDomain = 'backend' | 'frontend' | 'copy'`、`SceneId`（六个场景）、`SceneSlots = { review: string[]; execute: string[] }`、`SceneTable = Record<SceneId, SceneSlots>`、`SceneTargetOption`（字段同 `options` 的一项）、`SceneModeResponse`（字段同 GET 响应）。
- `getSceneMode(): Promise<SceneModeResponse>`、`updateSceneMode(body: { state: 'on' | 'off'; table?: SceneTable | null }): Promise<SceneModeResponse>`。
- demo 模式下两者都不发请求，返回完整的 `SceneModeResponse`：`state: 'off'`、`customized: false`、`eligible: false`、两个计数为 0、两个门槛为 4 和 2、`recommended` 和 `table` 都是六个场景槽位全空的表、`sources` 为空对象、`ranking_as_of: null`、`adjustments: []`、`options: []`。
- `GuidedLaunchRunRequest` 是联合类型：带 `lineup` 的那一支加可选的 `scenes?: SceneTable`，另一支写 `scenes?: never`。`startRun` 本来就整体转发请求体，不需要新代码。

**读取与状态**（`web/src/App.tsx` 的 `AppContent`）。场景模式的状态放在 App，因为提醒要知道设置、命令面板等浮层是否开着，Workbench 不知道这些：

- 状态 `sceneMode: SceneModeResponse | null`，初值 `null`。
- 只在 `mode === 'local'` 且 `typeof client.getSceneMode === 'function'` 时读。`mode` 初值是 `null`，客户端初始化完成后才变成 `local`，所以读取的 effect 依赖里要有 `mode`。
- 依赖：`client`、`mode`、`defaultsVersion`、`providersVersion`、`workspaceChangeCount`。也就是：进入本地模式时读一次；设置里保存过东西、离开设置（现有代码此时会同时递增 `defaultsVersion` 和 `providersVersion`）、切换了工作区之后重读。
- 重读期间和失败时保留上一次成功读到的值；只有从未成功读到过时才是 `null`。这样场景模式已开启时，一次偶发的读取失败不会让下一次发车悄悄不带场景表。
- 读取失败时静默处理：不提示、不重试、不弹窗。用假 `fetch`、对未知路径抛错的现有 App 测试因此不受影响。
- 过期的响应要丢掉：给每次读取编号，只采用编号最大的那次的结果，写法照本文件里 `refreshInbox` 的 `inboxRequests`。
- 往下传：给 `GuidedWorkbench` 传新的可选属性 `sceneTable={sceneMode?.state === 'on' ? sceneMode.table : null}`。`GuidedWorkbench` 自己**不**读场景模式（`draftActionsFlow.test.ts` 用真客户端挂载它，并断言没有发出任何请求）。

**提醒**（新文件 `web/src/components/guided/SceneModeOffer.tsx`，由 `App.tsx` 渲染在 `OvernightBriefingDialog` 旁边）。`App.tsx` 从这个文件的路径直接 import 它，不经过 `./components/guided` 的桶文件（`App.test.ts` 把桶文件 mock 成只有三个导出）。

- 何时打开。App 里两个布尔状态：`sceneOfferOpen`（初值 `false`）和 `sceneOfferHidden`（本次页面会话里收起过，初值 `false`）。**每次读取成功完成后判断一次**，下面各条全部成立就把 `sceneOfferOpen` 置为真；不成立就什么都不做，等下一次读取完成再判断：
  - 这次读到的 `state === 'unset'` 且 `eligible === true`；
  - `sceneOfferHidden` 为假；
  - 当前不在实验室（`!inLab`）、不在打开运行链接的过程中（`!openingRunLink`）、没有待完成的落点（`!landingRequested`）；
  - 设置没有打开（`route.view !== 'settings'`），命令面板、术语表、晨报对话框都没有打开（`!paletteOpen`、`!glossaryState.open`、`!briefingOpen`）；
  - 此刻没有别的互斥浮层，也没有打开着的确认框：`lib/overlay.ts` 新导出的 `hasActiveOverlay()` 为假（返回模块里的 `active !== null`），且 `isPaletteBlocked(document.body)` 为假（`components/palette/shortcut.ts` 现有的函数）。`Modal` 一挂载就会把当前的互斥浮层关掉，所以要先确认没有别的浮层开着，否则会把用户正在用的收件箱、抽屉或确认框顶掉。
- 渲染条件：`mode === 'local'`、`sceneOfferOpen` 为真、且 `sceneMode` 的 `state === 'unset'`。
- 用户离开设置时会触发一次重读，所以「读取完成时设置开着」的情形，在设置关闭后的那次读取完成时会再判断一次。
- 属性：

  ```ts
  interface SceneModeOfferProps {
    locale: Locale;
    sceneMode: SceneModeResponse;
    onChoose: (state: 'on' | 'off') => Promise<void>;  // App 调 client.updateSceneMode，用返回值更新 sceneMode，并把 sceneOfferOpen 置假；失败时 reject
    onHide: () => void;                                // App 把 sceneOfferOpen 置假、sceneOfferHidden 置真
  }
  ```

- 用共用的 `Modal`（`web/src/components/ui/Modal.tsx`），挂载期间 `open` 恒为真。
- 内容，放在一个带 `data-scene-offer` 和 `data-confirm-open="true"` 的容器里（后者让 Ctrl+K 不会在它上面打开命令面板）：
  - 标题；
  - 说明段落，带 `usable_models` 和 `families` 两个数，`tabIndex={-1}`；
  - 推荐分工表：语义化的 `<table>`，表头三列（场景、审核、执行），六行，每行带 `data-scene="<scene_id>"`。每格显示首选目标的模型名和档位（档位取目标串 `@` 之后的原文，含 `+fast`），下面一行小字显示供应方 ID。模型名取 `options` 里同一 `provider`、`model` 那一项的 `label`，找不到时显示模型 ID。空的格显示「沿用阵容」；
  - 一句后备说明；
  - `recommended.ranking_as_of` 非空时，一句按榜补位的说明，带日期；
  - 一句去处说明，位置名用现有文案键拼出：`settings.title`、`settings.data`、`setup.savedProfilesTitle`。
- 两个按钮：`data-action="scene-on"` 调 `onChoose('on')`，`data-action="scene-off"` 调 `onChoose('off')`。都用 `variant="outline"`（`variant="default"` 会被当成主按钮）。
- **只有这两个按钮会写设置。** 用 Esc、点遮罩、点关闭按钮关掉，或者被别的浮层顶掉（`Modal` 的 `onClose`），都只调 `onHide`：这次页面会话里不再显示，什么都不保存，下次打开 Studio 还会问。
- 保存进行中：两个按钮禁用，`onClose` 不起作用。保存失败：对话框不关，在按钮上方显示一行错误（`role="alert"`，`data-scene-offer-error`），按钮恢复可用。保存成功后对话框消失。
- 焦点：
  - 要还回去的元素在**首次渲染时**记下（`useState(() => document.activeElement)`），不能放在 `useEffect` 里：`Modal` 的 `showModal()` 会把焦点移到关闭按钮，等到 effect 里再记就记错了。
  - 对话框显示后把焦点移到说明段落（不放在任何按钮上，避免用户正在打字时误触）：在自己的 `useEffect` 里用 `queueMicrotask` 调段落的 `focus()`，这样排在 `Modal` 的 `showModal()` 之后。
  - 对话框消失后，在 `queueMicrotask` 里把焦点还给记下的元素（它还在文档里时）。

**发车**（`GuidedWorkbench.tsx`、`GuidedBrainstormStep.tsx`、`GuidedLaunchBar.tsx`）：

- `GuidedWorkbench` 新增可选属性 `sceneTable?: SceneTable | null`，原样传给 `GuidedBrainstormStep` 的同名新属性。
- `launchRequest` 增加一个可选的末位参数 `scenes: SceneTable | null = null`。它非空、且至少有一个槽位非空时，请求里带 `scenes`；否则请求体与现在逐键相同。`LaunchRequest` 类型加 `scenes?: SceneTable`。
- 修订发车（`revisionLaunch` 为真）时不传 `scenes`：子运行在服务端沿用父运行的场景表。
- `GuidedLaunchBar` 新增可选属性 `sceneModeOn?: boolean`，由 `GuidedBrainstormStep` 按**实际要发的请求**给出：`request.scenes !== undefined`（包括重放 `pendingLaunch` 的情形）。为真时：
  - 在阵容表下方显示一行场景模式说明；
  - 发车确认卡的 `<dl>` 里也加一项同样的说明（确认卡列出的阵容在场景模式下只是后备）。
  - 不传或为假时不渲染任何新元素。
- 说明那一行末尾带一个文字按钮「调整」（`data-action="scene-adjust"`），点了打开设置的「本机数据」分区。回调是新的可选属性 `onOpenSceneSettings?: () => void`，从 App（`() => openSettings('data')`）经 `GuidedWorkbench`、`GuidedBrainstormStep` 传到 `GuidedLaunchBar`；没有传时不渲染这个按钮。确认卡里不放按钮。
- `GuidedLaunchBar` 仍不包含 `saveLineupProfile`、`deleteLineupProfile`（`movedControlsInventory.test.ts` 的要求）。

**设置**（新文件 `web/src/components/settings/SceneModeSettings.tsx`，由 `ProjectLineups` 渲染在 `SettingsGroup id="settings-lineups"` 内、专家小组自动组队开关之后）：

- 放在已有的分组里，不新建可寻址的分组：位置注册表（`studio_locations.py`、`locations.gen.ts`、`LANDING_IDS`）及其测试都不用改。
- 属性：`{ client: BatonApiClient; onSaved?: () => void; describedBy?: string }`。`ProjectLineups` 把自己的 `onSaved` 和本组范围说明的元素 ID 传进来。
- 挂载时调 `client.getSceneMode()`。读取或保存失败时，自己渲染一行 `<p className="settings-placeholder" role="alert">`，文字用 `settings.failed`，与 `ProjectLineups` 现有的失败提示相同。
- 一个开关（`data-scene-mode-switch`）：`unset` 和 `off` 显示为关。切换时调 `updateSceneMode({ state })`。
- **每次保存成功后调 `onSaved?.()`。** 这条回调链已经通到 App 的 `setDefaultsVersion`，App 因此重读场景模式，下一次发车用的就是新状态。
- 下面的表、说明和按钮只在 `state === 'on'` 时渲染。
- 分工表：六行两列（审核、执行），每格两个下拉框，选项只来自响应里的 `options`，不读目录、不扫描：
  - 模型下拉：第一项「沿用阵容」（值为空串），其后每个 `options` 项一项，值为 `provider:model`，文字为「模型名（供应方 ID）」。当前值取这个槽位第一个目标串的 `provider:model`（用 `parseRoleSpec(spec, '')` 拆）；它不在选项里时，补一个以原值为文字的选项。
  - 档位下拉：选项是所选项的 `efforts`。选了「沿用阵容」或 `efforts` 为空时禁用。
  - 换模型时档位取所选项的 `default_effort`；目标串用 `formatRoleSpec(provider, model, effort)` 拼（档位为空时不带 `@`）。
  - 改动一格时，这个槽位保存为只含一个目标串的列表（备用和 `+fast` 不保留）；选「沿用阵容」保存为空列表。以**上一次响应的 `table`** 为底替换这一格，整张表通过 `updateSceneMode({ state: 'on', table })` 保存。
  - 保存进行中，开关、全部下拉和按钮都禁用。
  - 每个下拉有自己的 `aria-label`（由场景名、槽位名、字段名组成），并带 `aria-describedby={describedBy}`。
- 表下方：
  - 一行后备说明，角色名用 `translateRole(role, locale)`；再一行 `coreReviewNote`（核心任务的审核设为「沿用阵容」时不做逐任务审核）；
  - `adjustments` 非空时逐条列出，分两种措辞：`after` 为空串的是「现在不可用，改用阵容」；其余的是「已从 before 改为 after」；
  - 「恢复推荐分工」按钮（`data-action="scene-restore"`，`variant="outline"`：这个设置分区里不能出现主按钮）：调 `updateSceneMode({ state: 'on', table: null })`。只在 `customized` 为真时可用。
- 布局用 `SettingsRow`（`stacked`）和现有的工具类，不新增样式文件。

**任务上的领域标记**：

- 新文件 `web/src/engine/taskDomain.ts`，导出 `taskDomain(task: Record<string, unknown>): SceneDomain | null`：先看 `task.domain`，没有再解析 `task.spec_json`（字符串）里的 `domain`；只接受三个合法领域，其余返回 `null`。它不放在 `components/guided/` 下（`labIsolation.test.ts` 禁止任务卡所在的实验室代码引入那个目录）。
- `web/src/engine/liveRunGraph.ts`：`taskDomain(task)` 不为 `null` 时给节点 `config` 加 `domain`；为 `null` 时不加这个键（现有的精确断言因此不变）。
- 同一文件：收到 `task_scene_review_unresolved` 事件时，这个任务已有审核记录的话，把它的 `state` 置为 `rejected`（现在只有 `task_review_passed`、`task_review_rejected` 会结束「审核中」，不处理的话任务卡会一直显示审核进行中）。
- `web/src/engine/flowAdapter.ts`：`editableConfig` 的白名单加 `domain`。
- `web/src/components/nodes/BatonNode.tsx`：`BatonNodeData` 加 `domain?: SceneDomain`；有值时在模型标签那一行用 `NodeStatusBadge variant="secondary"` 显示领域名。那一行以及它外层内容区的渲染条件都要把 `domain` 算进去，否则还没分配模型的任务不显示。
- `web/src/components/guided/ContextDrawer.tsx`：任务列表那一行（现在是「状态 · 层级 · 角色」）末尾加上领域名。
- 只显示领域，不显示级别：级别已经由角色和层级表达。

**文案与事件**：

- 新增文案放在 `guided.m3.lineup.sceneMode.*`，中英文都要有。遵守 `i18n.test.ts` 的规则：英文只用 ASCII（不用箭头、间隔号）；中文每条都含汉字，函数型文案在参数是任意值时结果也要含汉字；不用居高临下的措辞。
- 文案如下。已按约定请文案顾问（经 agy 的 Gemini 4 Neon High）过了一遍，逐条对照功能核实后采纳；采纳与未采纳的清单记在 LOG 里。中文名沿用用户起的「场景模式」；英文叫 Task routing，`copy` 领域的英文标签用 Writing（顾问指出 Scene 在开发者语境里容易想到别的东西，Copy 容易被看成「复制」）。

  | 键（`guided.m3.lineup.sceneMode.` 之下） | 中文 | English |
  |---|---|---|
  | `domains.backend` / `.frontend` / `.copy` | 后端 / 前端 / 文案 | Backend / Frontend / Writing |
  | `scenes.<scene_id>`（六项，静态） | 后端核心、后端批量、前端核心、前端批量、文案核心、文案批量 | Backend core, Backend bulk, Frontend core, Frontend bulk, Writing core, Writing bulk |
  | `slots.review` / `.execute` | 审核 / 执行 | Review / Build |
  | `sceneColumn` | 场景 | Task type |
  | `useLineup` | 沿用阵容 | Lineup default |
  | `offer.title` | 开启场景模式？ | Turn on task routing? |
  | `offer.intro(models, families)` | 检测到 {models} 个可用模型（来自 {families} 家）。开启后，执行和逐任务审核将按任务类型分给下表模型。 | Found {models} usable models across {families} families. When on, build and per-task review route to the models below by task type. |
  | `offer.fallback` | 场景模型不可用时，自动改用阵容里对应角色的模型。 | When a routed model is unavailable, the lineup model for that role takes over. |
  | `offer.ranking(date)` | 部分推荐位已按 {date} 的 Arena 榜单自动补位。 | Some picks were filled using the {date} Arena leaderboard. |
  | `offer.where(settings, section, group)` | 之后可在「{settings} > {section} > {group}」中随时开关或调整。 | Change or toggle this anytime in {settings} > {section} > {group}. |
  | `offer.turnOn` / `offer.keepOff` | 开启 / 保持关闭 | Turn on / Keep off |
  | `offer.saveFailed` | 没有保存成功，请再试一次。 | Could not save. Please try again. |
  | `launchLine` | 场景模式已开启：执行和逐任务审核按任务类型分配，不可用时切回阵容。 | Task routing on: build and per-task review route by task type, with lineup fallback. |
  | `launchAdjust` | 调整 | Adjust |
  | `settings.switchLabel` | 场景模式 | Task routing |
  | `settings.switchDescription` | 按任务类型分配执行和逐任务审核模型，不可用时改用阵容。 | Route build and per-task review by task type. Falls back to the lineup when unavailable. |
  | `settings.model` / `settings.effort` | 模型 / 思考档位 | Model / Effort |
  | `settings.cellLabel(scene, slot, field)` | {scene}的{slot}{field} | {scene}, {slot}, {field} |
  | `settings.fallbackNote(core, bulk, review)` | 沿用阵容或模型不可用时由阵容接管：核心执行用「{core}」，批量执行用「{bulk}」，审核用「{review}」。 | Unassigned or unavailable slots use the lineup: {core} for core build, {bulk} for bulk build, {review} for review. |
  | `settings.coreReviewNote` | 核心任务的审核设为「沿用阵容」时不做逐任务审核，由里程碑评审把关。 | A core review slot left on the lineup default gets no per-task review; the milestone review covers it. |
  | `settings.dropped(scene, slot, target)` | {scene}（{slot}）：{target} 暂不可用，已改用阵容。 | {scene} ({slot}): {target} is unavailable; using lineup. |
  | `settings.adjusted(scene, slot, before, after)` | {scene}（{slot}）：{before} 已调整为 {after}（原设置不受支持）。 | {scene} ({slot}): {before} changed to {after} (the saved setting is not supported). |
  | `settings.restore` | 恢复推荐分工 | Reset to recommended |

- `web/src/i18n/liveEvents.ts` 给三个新事件加名称和摘要：

  | 事件 | 名称（中 / 英） | 摘要（中 / 英） |
  |---|---|---|
  | `scene_domains_resolved` | 任务领域已确定 / Task Domains Set | 已识别各任务所属领域，用于匹配场景模型 / Classified each task's domain for task routing |
  | `scene_fallback` | 场景模型改用后备 / Routed Model Fallback | 场景模型不可用，已改用后备模型 / Routed model unavailable; switched to a fallback model |
  | `task_scene_review_unresolved` | 场景审核转交评审 / Per-task Review Deferred | 逐任务审核未得出结论，已转交里程碑评审把关 / Per-task review was inconclusive; deferred to milestone review |

- 新增样式（提醒对话框需要时写在 `SceneModeOffer.css`）遵守 `tokensContract.test.ts`：颜色、字号、字重只用令牌；`--fs-badge` 只能用在选择器名含 badge、pill、tag、status 等字样的规则里；不用 `--status-passed`、`--status-waiting`；间距在 4px 网格上；`components/guided` 下的源码和测试里都不用表情符号。

### 既有测试

- 不改任何现有的 Python 测试和前端测试，只新增测试（在现有测试文件里追加用例算新增）。能做到这一点靠的是：
  - `TaskSpec.to_dict` 在没有领域时不输出新键，新字段放在最后；
  - 规划提示只在场景运行里多一段；
  - `sync_panel_ranking` 不传 `boards` 时行为不变；
  - 发车请求、`_dispatch_provider`、`_invoke_role`、`_run_review` 的新参数都是可选的，默认值下走原路径；
  - 设置里不新建分组，文案不新开顶层分组；
  - 前端的新属性都是可选的；场景模式只在 App 里、本地模式下读取，读取失败时静默。
- 如果实现时发现某个现有测试必须改才能通过，先停下来在任务结果里说明是哪个测试、为什么，不要直接改。

### 已知限制（本期接受）

- `claude_sub`、`codex_sub`、`agy_sub` 的并发上限都是 1（`dsh_opencode` 是 4）。按默认表，前端的执行和审核都在 `claude_sub` 上，文案都在 `agy_sub` 上，所以这两类批量任务实际是串行的，也更容易撞订阅限额。撞限额时按上面的规则立即改用备用或阵容。
- 默认表里多数场景的审核和执行是同一家的模型。里程碑评审和终审仍由阵容决定，可以是另一家。
- 小项目精简流程的领域靠 RFC 正文里的文件路径推断，正文不写路径时归为 `backend`。
- 在设置里改动一格会丢掉这一格的备用通道和 `+fast`；「恢复推荐分工」可以找回。
- 预算档（`eco`、`max_quality`）只调整阵容，不调整场景表。
- 场景审核未决而合入的任务，在读端仍按最后一次评审显示：交接视图（`evidence._review`）显示最后一次驳回，任务详情的 `review_verdict` 显示最后一次结论。任务状态是 `PASSED`，事件里有 `task_scene_review_unresolved` 说明原因。
- 修订发车沿用父运行的场景表，但发车栏不显示场景模式那一行（请求里没有 `scenes`）。
- 画布上还没开始的任务，沿用同角色上一次调用的模型作为预告（现有行为）。场景运行里同一角色在不同领域用不同模型，这个预告可能不准；任务开始后以 `task_allocated` 为准。
- 场景首选恰好等于阵容目标时，这个槽位的备用不会被尝试（直接走阵容的流程）。
- 新增的核心任务审核会让执行者重做，而重做的那一轮按现有规则执行：把门禁改坏且自愈不了时，任务会失败。评审结论本身不会。
- 落到阵容之后的冷却等待不变。场景目标与阵容目标在同一个供应方上时，场景目标刚触发的冷却要由阵容那一步等完；新增的核心任务审核也是如此。
- 失败的场景目标没有记忆：登录失效、调用出错不产生冷却，同一领域的每个任务、每次尝试都会先试它一次再落回，每次都记一次调用并计入运行的调用次数上限。
- 修订和停止重规划沿用父运行的场景表；之后在设置里关掉场景模式，对它们不起作用。
- 在设置里改过任何一格之后，保存的是整张表：其余各格停留在当时的值（包括按榜补位的结果），不再随推荐变化，直到点「恢复推荐分工」。

### 沿用长期约束

- 终审仍由人签收，不新增自动批准。
- `scene_domains_resolved`、`scene_fallback` 的 actor 是 `engine` 或角色名，`task_scene_review_unresolved` 的 actor 是评审者或 `engine`，都不计入人工介入次数（`count_human_interventions` 的规则不改）。
- 不新增 `RunStatus`、`TaskStatus`。
- 新增的网络请求只有一条 Arena 榜单（公开数据接口，查询参数与现有请求相同，不带任何用户或项目信息），并受 `VIBEBATON_DISABLE_MODEL_SYNC=1` 控制。

## Non-Goals

- 不按历史通过率自动调整分工。本期只在事件里记下场景，为以后攒数据。
- 不做预算档与场景表的联动。
- 不改规划、里程碑评审、里程碑修复、终审、专家小组的模型选择。
- 不做可配置的路径规则，不做按项目保存的场景表。
- 命令行、MCP、Pro 模式的发车不支持场景模式。
- 不改助手的工具与动作。
- 不改 `.baton/baton.toml`，不改任何角色的 `fallback`，不改 `prompts/` 下的文件。

## Architecture & Deliverables

### M1 · 领域、场景表与推荐（纯函数层）

- `src/vibebaton/schemas.py`：`TaskSpec.domain`，`from_dict`、`to_dict`。
- `src/vibebaton/scene_mode.py`（新）：常量 `DOMAINS`、`SCENE_IDS`、`SCENE_DEFAULTS`、`SCENE_BOARDS`、`SCENE_MIN_MODELS`、`SCENE_MIN_FAMILIES`；函数 `classify_path`、`majority_domain`、`paths_in_text`、`infer_domain`、`scene_for`、`usable_targets`、`recommend_scene_table`、`scene_offer`、`target_options`、`validate_scene_table`、`normalize_scene_table`。
- `src/vibebaton/panel_ranking.py`：`EXTRA_BOARDS`、`sync_panel_ranking` 的 `boards` 参数、`resolve_scene_ranking_cache_path`、`read_scene_ranking`、`start_daily_sync` 里多一次同步。
- 测试（新文件）：`tests/test_scene_mode.py`、`tests/test_scene_ranking.py`。
  - 就绪快照用 `ReadinessSnapshot(providers=(ProviderReadiness(...), ...), catalog=...)` 直接构造。
  - 目录用 `tests/test_effort_invariants.py` 的 `fixture_catalog()`（带各工具报告的档位清单，默认表里的档位在其中都合法）；需要「没有工具数据」时用同一文件的 `no_data_catalog()`。
  - 排名用手写的 `{"as_of": ..., "boards": {...}}`，键用 `panel_ranking.normalize_model_name(...)` 生成。
  - 这两个夹具目录里 `latest` 的模型都有档位。「不收档位的模型」那一例要在目录副本里手工把某个条目在其供应方上的 `provider_efforts` 改成空列表。
  - 排名同步的假服务端照 `tests/test_panel_ranking.py` 的 `FakeArena` 另写一份，不从那个文件导入。

### M2 · 引擎路由

- `src/vibebaton/engine.py`：`_SCENE_PLAN_RULES`、`_MALFORMED_REVIEW_PREFIX`、`_run_scene_table`、`_ensure_plan` 里的提示追加和定领域、`_dispatch_provider` 的 `skip_on_cooldown`、`_invoke_role` 的 `preferred`、`_run_review` 的两个新参数、`_execute_task` 的执行路由、审核路由和新增的核心任务审核。
- `docs/guided2/session_contract.md`：补上三个新事件，以及 `task_allocated` 新增的两个 payload 键。
- 这个里程碑只改引擎。场景表靠测试直接写事件放进运行里，不依赖 M3 的接口。
- 测试（新文件）：
  - `tests/test_scene_mode_engine.py`：继承 `tests/test_engine_poll_and_cleanup.py` 的 `EngineHarness`。
    - 重写 `write_config`，定义多个供应方和六个角色。
    - 建运行时传覆盖六个角色的 `model_overrides`（与 Guided 发车一致），场景表通过直接写一条 `guided_launch_selection` 事件放进运行里；需要中等规模时在这条事件的 `lineup` 里写 `"size": "medium"`。
    - 用 `self.cli` 的调用参数（`args[0].name`、`kwargs["model"]`、`kwargs["extra_env"]["VIBEBATON_ROLE"]`）断言谁执行、谁审核。`self.cli` 默认返回空文本，会被当成 `MINOR_FIX`；评审用例要按角色返回合法的结论 JSON。
    - 这个夹具没有 patch `get_diff_against`，审核分支会在非仓库目录跑真的 git：审核用例里把 `vibebaton.engine.get_diff_against` patch 掉。
    - 不关心里程碑评审的用例把 `_run_milestone_gate_and_review` patch 成直接通过。
    - 供应方冷却用 `store.trigger_provider_cooldown` 构造。任何用例都不应该真的睡眠：用 `quota_cooldown_wait` 事件不存在来证明。为此，凡是会落到阵容的用例，场景目标和阵容目标要放在**不同的供应方**上（同一供应方时，场景目标触发的冷却会让阵容那一步按现有规则等待）。
    - `schedule_step_up` 和 `dispatch_overrides` 两条规则只在角色不在 `model_overrides` 里时才看得出区别：验收 8 最后两例的运行不给执行角色传覆盖，其余用例都传全。
    - 计划阶段的用例（验收 12）更适合照 `tests/test_engine_lean_flow.py` 的 `launch(**selection)` 写法。

### M3 · 设置存储、接口与发车

- `src/vibebaton/studio_settings.py`：`load_scene_mode`、`save_scene_mode`。
- `src/vibebaton/web_server.py`：`GET`/`PUT /api/scene-mode`、`_start_run` 的 `scenes`、`_run_scenes`、`_request_changes` 的沿用。
- `docs/guided2/session_contract.md`：补上发车请求的 `scenes`、`guided_launch_selection.scenes` 和两个新接口。
- 测试（新文件）：
  - `tests/test_scene_mode_api.py`：继承 `GuidedApiTestCase`，覆盖两个接口、发车和修订。请求要包在 `all_ready_host()` 里（它把配置里的供应方全部当作就绪）。「供应方未就绪」的用例因此不能靠它造出来，二选一：目标串用一个配置里没有的供应方前缀（它不在就绪供应方里，会被记为 `provider_not_ready`）；或者照 `all_ready_host` 另写一个上下文，用 `tests/readiness_fixtures.py` 的 `make_readiness_snapshot(cfg, not_ready={…})`，并且阵容不要用到那个供应方，否则会先被发车预检拒绝。修订用例用 `tests/lineage_fixtures.py`。
  - `tests/test_scene_mode_settings.py`：`load_scene_mode`、`save_scene_mode`。

### M4 · Studio：提醒、设置、发车与领域标记

- `web/src/api/client.ts`：类型、`getSceneMode`、`updateSceneMode`、`scenes` 字段。
- `web/src/App.tsx`：读取、状态、提醒的打开条件与挂载、给 `GuidedWorkbench` 传 `sceneTable`。
- `web/src/lib/overlay.ts`：导出 `hasActiveOverlay()`。
- `web/src/components/guided/SceneModeOffer.tsx`（新），需要时加 `SceneModeOffer.css`。
- `web/src/components/guided/GuidedWorkbench.tsx`：`sceneTable` 属性，往下传。
- `web/src/components/guided/GuidedBrainstormStep.tsx`：`sceneTable` 属性、`launchRequest` 的 `scenes`、给 `GuidedLaunchBar` 传 `sceneModeOn`。
- `web/src/components/guided/GuidedLaunchBar.tsx`：`sceneModeOn` 的两处说明。
- `web/src/components/settings/SceneModeSettings.tsx`（新）、`ProjectLineups.tsx`（挂载并传属性）。
- `web/src/engine/taskDomain.ts`（新）、`web/src/engine/liveRunGraph.ts`、`web/src/engine/flowAdapter.ts`、`web/src/components/nodes/BatonNode.tsx`、`web/src/components/guided/ContextDrawer.tsx`：领域标记。
- `web/src/i18n/messages.ts`、`web/src/i18n/liveEvents.ts`：文案。
- 测试：
  - 新文件：`SceneModeOffer.test.ts`（照 `CrossReviewConfirmModal.test.ts` 的写法，用仓库自带的假 DOM）、`SceneModeSettings.test.ts`、`web/src/engine/taskDomain.test.ts`、`web/src/components/nodes/BatonNode.test.ts`（只测领域标记）、`web/src/App.sceneMode.test.ts`（App 层的读取、显示条件和 `sceneTable` 下传；挂 App 的写法照 `OvernightBriefingDialog.test.ts`）。
  - 在现有测试文件里追加用例：`client.test.ts`、`GuidedBrainstormStep.test.ts`、`GuidedLaunchBar.test.ts`、`liveRunGraph.test.ts`、`flowAdapter.test.ts`、`ContextDrawer.test.ts`、`liveEvents.test.ts`。

## Verification & Acceptance Criteria

1. **领域识别**（`tests/test_scene_mode.py`）：
   - `classify_path`：`web/src/i18n/messages.ts` 为 `copy`；`web/src/api/client.ts`、`web/**`、`src/app/Button.tsx` 为 `frontend`；`docs/guide/intro.html`、`**/*.md` 为 `copy`；`src/vibebaton/engine.py`、`tests/test_x.py`、`Makefile` 为 `backend`；`WEB\Src\A.TSX` 为 `frontend`。
   - `majority_domain`：两个前端路径加一个文案路径为 `frontend`；一个后端加一个前端为 `backend`（平局取靠前的）；空列表为 `None`。
   - `paths_in_text`：只取出符合三条规则的片段，上文举的四个例子逐一断言。
   - `infer_domain` 的四种来源各一例：带 `domain` 的任务为 `planner`；只有 `allowed_paths` 的为 `paths`；两者都没有、`description` 里有路径的为 `text`；都没有的为 `("backend", "default")`。
2. **`TaskSpec`**：
   - `domain` 为 `" Frontend "` 时解析成 `frontend`；为 `"front-end"`、`3`、缺失时解析成 `None`，不抛异常。
   - 没有领域的任务，`to_dict()` 里没有 `domain` 键；有领域的任务往返后相等（`TaskSpec.from_dict(task.to_dict()) == task`）。
3. **推荐**：
   - 目录用 `fixture_catalog()`，`codex_sub`、`dsh_opencode`、`claude_sub`、`agy_sub` 都就绪时：12 个首选与默认表一致（模型、供应方、档位），来源全是 `default`；`frontend_core.execute` 为 `["claude_sub:claude-opus-5-5@high", "agy_sub:claude-opus-5-5@high"]`，`frontend_bulk.execute` 的两个目标串档位都是 `medium`；`backend_core.execute` 的首选是 `codex_sub:gpt-6.2-sol@high+fast`；`ranking_as_of` 为 `None`。
   - 目录用 `no_data_catalog()`（各工具没有报告档位）时，`backend_core.review` 的首选是 `codex_sub:gpt-6.2-astra@high`：不合法的默认档位被纠正。
   - `agy_sub` 不就绪、排名里 `UX & Copy` 榜上 Opus 5.5 第 2、Fable 5.2 第 6、Sonnet 5.5 第 27 时：`copy_core.review` 选 Opus 5.5，`copy_core.execute` 选 Fable 5.2（跳过已用于审核的模型），`copy_bulk.execute` 选 Sonnet 5.5（`standard`），这几格来源为 `ranking`，`ranking_as_of` 等于排名的 `as_of`。
   - 同一情形不给排名（`None`）时，这几格仍有结果，来源为 `catalog`。
   - 只有 `eco`、`standard` 模型就绪时，`*_core.review` 为空列表，来源为 `none`。
   - `http` 供应方不会被自动加为备用。
   - 不收档位的模型补位时，目标串不带 `@`，并且能通过 `validate_scene_table`。
   - `target_options` 每项的 `efforts`、`default_effort` 与目录一致。
4. **提醒门槛**：4 个模型、2 家时 `eligible` 为真；3 个模型，或 4 个模型同属 1 家时为假；`usable_models`、`families` 的数与构造的快照一致。
5. **校验与规范化**：
   - `validate_scene_table`：缺的场景和槽位被补成空列表；未知场景、未知槽位、槽位不是列表、目标串缺 `:`、一个槽位 5 个目标串，各自抛 `ValueError`；首尾空白被去掉；重复的目标串只留一个。
   - `normalize_scene_table`：供应方未就绪的目标串被删并记录 `provider_not_ready`；档位不合法的被改成合法档位并记录；纠正后重复的只留一个。
6. **榜单**（`tests/test_scene_ranking.py`）：
   - `sync_panel_ranking(boards=EXTRA_BOARDS, cache_path=<场景缓存>)` 只请求 `agent_task_outcome`/`code`，结果写进场景缓存。
   - `read_scene_ranking` 把两个缓存的榜单合并；只有一个缓存时返回那一个的内容；两个都没有时返回 `None`。
   - `tests/test_panel_ranking.py`、`tests/test_wave2_bulk_t3.py` 原样通过。
7. **执行路由**（`tests/test_scene_mode_engine.py`，下同）：场景运行里一个 `frontend`、`routine`、由 `bulk_worker` 执行的任务：
   - 执行调用的供应方和模型是 `frontend_bulk.execute` 的首选；
   - `task_allocated` 的 message 仍是 `Allocated <id> to <provider:model>`，payload 里 `scene == "frontend_bulk"`、`domain == "frontend"`；
   - 一个 `backend`、`critical` 的任务用 `backend_core.execute`。
8. **落回阵容**：
   - 首选的供应方在冷却中：没有对它发起调用，没有 `quota_cooldown_wait` 事件，写了 `scene_fallback`（`reason == "cooldown"`），改用备用。
   - 首选返回 `rate_limited`：这个供应方进入冷却，写了 `quota_rate_limited` 和 `scene_fallback`（`reason == "rate_limited"`），紧接着调用备用，中间没有等待。
   - `_dispatch_provider(..., skip_on_cooldown=True)` 在供应方冷却中时返回 `None`，不写事件；默认参数下行为与现在相同。
   - 首选和备用都不可用：由阵容里该角色的模型执行，返回的 actor 是阵容的目标。
   - 首选返回 `auth_failed`：改用下一个，写 `scene_fallback`（`reason == "auth_failed"`）。
   - 执行调用的首选返回 `error`：写 `scene_fallback`（`reason == "error"`），由阵容的模型接着执行并成功，任务通过，没有 `task_exec_error`。
   - 目标串的供应方不在配置里：不调用，写 `scene_fallback`（`reason == "provider_missing"`）；`task_allocated` 里的目标是下一个可用的目标串或阵容目标。
   - 场景表是 `[阵容目标, 备用]` 时：备用没有被调用，阵容目标只按原有流程调用一次。
   - 执行角色不在 `model_overrides` 里的场景运行，场景首选返回 `error`：接着执行的是这个角色在配置里的默认模型（证明场景目标没有被写成阵容目标）。
   - 同样的运行里门禁反复失败：没有 `task_step_up` 事件。
9. **审核路由**：场景运行里批量任务的逐任务审核，以 `micro_orchestrator` 角色调用，供应方和模型是 `<domain>_bulk.review` 的首选；首选返回错误时改用阵容里 `micro_orchestrator` 的模型。
10. **新增的核心任务审核**（中等规模的场景运行，核心任务 `reviewer_role` 为空）：
    - 评审通过：多出一次以 `micro_orchestrator` 角色、`<domain>_core.review` 首选模型进行的调用，产物键是 `<task>_scene_review_1`，写 `task_review_passed`，任务合入。
    - 评审一直返回 `MINOR_FIX`（`max_review_rejects` 为 2）：执行者共运行 3 次，评审 3 次，前两次写 `task_review_rejected`，第三次写 `task_scene_review_unresolved`（`reason == "rejects_exhausted"`），任务状态为 `PASSED` 并合入，没有 `task_escalated`。
    - 评审返回 `MAJOR_REWORK`：同样重做而不是失败。
    - 评审返回 `PLAN_AMENDMENT`：立即写 `task_scene_review_unresolved`（`reason == "plan_amendment"`），任务合入，没有开决策，运行没有进入 `WAITING_HUMAN`。
    - 评审输出不是合法 JSON：写 `task_scene_review_unresolved`（`reason == "malformed_review"`），执行者只运行 1 次，任务合入。
    - 评审者全部不可用（场景目标和阵容目标在不同的供应方上，都返回 `rate_limited`）：没有冷却等待，阵容目标只被调用一次，写 `task_scene_review_unresolved`（`reason == "reviewer_unavailable"`），任务合入。
    - 被驳回后重做的那一轮开始时，自愈计数从 0 算起。
    - 小项目的场景运行、`<domain>_core.review` 为空的场景运行：核心任务没有逐任务审核调用。
11. **升级**：`frontend` 批量任务在门禁反复失败后升级到 `critical_executor`，下一次执行用 `frontend_core.execute` 的首选。
12. **计划阶段**：
    - 场景运行、规划流程：发给规划模型的提示里有 `_SCENE_PLAN_RULES`；`scene_domains_resolved` 的 payload 给出每个任务的领域和来源；计划文件和任务的 `spec_json` 里都有 `domain`。
    - 场景运行、精简流程：RFC 正文里的路径以前端为主时，唯一的任务领域为 `frontend`，来源为 `text`，执行用 `frontend_core.execute`。
    - 从已有计划文件恢复时不再写 `scene_domains_resolved`。
13. **没开场景模式时不变**：
    - 没有 `scenes` 的运行：规划提示与现在逐字相同；`_invoke_role` 收到的 `preferred` 为空；没有 `scene_domains_resolved`、`scene_fallback`、`task_scene_review_unresolved`；`task_allocated` 的 payload 键与现在相同；核心任务没有逐任务审核；计划文件里没有 `domain`（规划模型没有输出它时）。
    - 现有引擎测试原样通过，包括 `tests/test_allocation.py`、`tests/test_reviewer_fallback.py`、`tests/test_auth_failed.py`、`tests/test_e2e_pipeline.py`、`tests/test_engine_lean_flow.py`、`tests/test_engine_project_size.py`。
14. **设置与接口**（`tests/test_scene_mode_settings.py`、`tests/test_scene_mode_api.py`）：
    - 没有保存过时 `GET` 返回 `state == "unset"`、`customized` 为假，`table` 等于 `recommended.table`，`options` 非空。
    - `PUT {"state": "on"}` 后 `GET` 返回 `on`；再 `PUT` 一张表后 `customized` 为真；之后 `PUT {"state": "off"}`（不带 `table`）不会丢掉保存的表；`PUT {"state": "on", "table": null}` 后 `customized` 为假。
    - `PUT` 的 `state` 不合法或表结构不合法时返回 400，文件不变。
    - 设置文件里已有的其他键（`cli_scan_cache_minutes`、`anthropic_workspace_id`）在保存场景模式后保持不变。
    - 保存的表里有未就绪供应方的目标串时，`GET` 的 `table` 里没有它，`adjustments` 里有对应记录。
15. **发车与修订**：
    - 带 `scenes` 和 `lineup` 发车：`guided_launch_selection` 事件的 payload 里有 `scenes.version == 1` 和规范化后的表。
    - 带 `scenes` 不带 `lineup`、或 `scenes` 结构不合法：返回 400，没有创建运行。
    - `scenes` 里的目标串供应方未就绪：发车成功，保存的表里没有它。
    - `scenes` 规范化后全空：`guided_launch_selection` 里没有 `scenes` 键。
    - 不带 `scenes` 发车：`guided_launch_selection` 的 payload 键与现在相同。
    - 对带 `scenes` 的运行请求修改：子运行的 `guided_launch_selection` 带着同一张表。
16. **Studio**：
    - App：本地模式下读一次场景模式；读到 `unset` 且 `eligible` 时显示提醒；`on`、`off`、`eligible` 为假、读取失败、demo 模式下都不显示。
    - App：读取完成时设置开着，或有别的互斥浮层、确认框开着：不显示，也不会把那个浮层关掉；设置关闭后重读完成，提醒出现。
    - App：已经读到 `on` 之后，一次读取失败不改变传给 `GuidedWorkbench` 的 `sceneTable`；先发出的读取后返回时，它的结果被丢弃。
    - 提醒：点「开启」触发 `onChoose('on')`，点「保持关闭」触发 `onChoose('off')`；按 Esc 只触发 `onHide`，不触发 `onChoose`，之后本次页面会话里不再出现；保存进行中按钮禁用；`onChoose` 失败时对话框保留并显示错误；容器带 `data-confirm-open="true"`；初始焦点不在任何按钮上。
    - `state` 为 `on` 时，`GuidedWorkbench` 收到的 `sceneTable` 等于读到的 `table`，发车请求带同一张表；其他状态下请求体里没有 `scenes` 键；修订发车不带 `scenes`。
    - `GuidedLaunchBar` 在 `sceneModeOn` 为真时渲染说明，确认卡里也有；不传时渲染结果与现在相同。传了 `onOpenSceneSettings` 时说明旁有「调整」按钮，点击会调用它。
    - 设置里：开关切换发出对应的 `PUT`，成功后 `onSaved` 被调用；改一格后发出的表里这一格是单元素列表、其他格与上一次响应相同；选「沿用阵容」后这一格是空列表、档位下拉禁用；当前值不在 `options` 里时仍能显示；「恢复推荐分工」发 `{state: 'on', table: null}`，并且只在 `customized` 为真时可用；`adjustments` 的两种情况各有对应文字；`state` 不是 `on` 时不渲染表。
    - `taskDomain`：`spec_json` 里 `domain` 为 `frontend` 时返回 `frontend`；非法值、缺失、`spec_json` 不是合法 JSON 时返回 `null`。
    - 带领域的任务：节点 `config.domain` 有值，任务卡（包括还没有模型的）和任务列表显示领域名；不带领域的任务，节点 `config` 的键与现在相同。
    - `task_scene_review_unresolved` 之后，任务卡上的审核状态不再是进行中。
    - 三个新事件在时间线上有中英文名称。
    - `i18n.test.ts`、`tokensContract.test.ts`、`movedControlsInventory.test.ts`、`landing.test.ts`、`locations.test.ts`、`labIsolation.test.ts`、`draftActionsFlow.test.ts`、`App.test.ts` 原样通过。
17. 全量门禁通过：

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

18. **人工复测**（不作为门禁，合入后做）：
    - 打开 Studio，出现一次提醒，表里是默认分工；点「开启」后刷新，不再出现。
    - 在临时克隆上用一份同时含后端、前端、文案任务的小 RFC 发一次中等规模的运行：任务卡上有领域标记；事件里各任务的 `task_allocated` 场景与预期一致；核心任务各有一次场景审核。
    - 在设置里改一格、恢复推荐、关掉场景模式，回到 Guided 页不刷新直接发车，各自生效。

## 已自行拍板的决策（待用户复核）

用户离开前授权按推荐值自定。下面每一项都取了 A。

1. **核心任务的审核怎么落地**
   - **A（已取）**：中、大项目里核心任务加一次逐任务审核，用场景表的核心审核模型；评审结论不终结任务（见「新增的核心任务审核」）。用户在上一轮已同意加审；「不终结」是核对代码后补上的，因为现有驳回流程会让核心任务直接失败。剩余风险：被驳回后重做的那一轮仍按现有规则执行，重做把门禁改坏且自愈不了时任务会失败。
   - B：不加步骤，里程碑里任务同属一个领域时用该领域的核心审核做里程碑评审。零新增调用，但混合领域的里程碑用不到。
2. **推荐分工怎么算**
   - **A（已取）**：用户给的默认表优先，表里的模型不可用时才按 Arena 榜补位。
   - B：完全按榜单排。本机数据下，智能体编码榜上 Claude 与 Gemini 都排在 GPT 前面，结果会与用户给的后端分工相反，而且三个领域会挤在同一家的订阅上。
3. **提醒的门槛**
   - **A（已取）**：至少 4 个可用模型，且来自至少 2 家。
   - B：只看模型个数。只有一家时各领域会选到同一批模型，开启没有效果。
4. **不点按钮就关掉提醒算什么**
   - **A（已取）**：只算这次收起，什么都不保存，下次打开 Studio 再问。只有点了「开启」或「保持关闭」才记录。对话框会被别的浮层顶掉，也可能在用户打字时弹出，把这些都记成「不开启」会让人没看见就永久错过。
   - B：算「保持关闭」，以后不再问。
5. **场景模型出问题时等不等**
   - **A（已取）**：冷却中、撞限额、登录失效或调用出错，都不等，立即换备用或阵容；落到阵容之后的等待规则不变。
   - B：与阵容一样先等几轮冷却（最长约 80 分钟）再换。那样「落回阵容」实际很少发生。
6. **设置放在哪**
   - **A（已取）**：放进「设置 → 本机数据 → 已保存的阵容」这个已有分组，按设备保存。
   - B：在「项目」下新建分组。要同时改位置注册表、落点清单和六处相关测试，而开关和表并不随项目保存。
7. **任务钉选的优先级**
   - **A（已取）**：保持现状。Guided 运行里阵容本来就压过钉选，场景表放在阵容这一层。上一轮方案里写的「钉选高于场景表」与现有行为不符，这里更正。
   - B：让钉选压过场景表。要改 `_resolve_task_worker_model` 的分支顺序，影响没开场景模式的运行。
8. **本机的后备阵容**
   - **A（已取）**：不动。继续用用户在 Studio 里设的六个角色；`.baton/baton.toml` 不改。
   - B：给 `critical_executor`、`micro_orchestrator`、`milestone_reviewer` 补上跨供应方的 `fallback`。有用，但那是用户本机的配置，而且改动会热加载进正在跑的运行，留给用户决定。
9. **领域标注的提示加在哪**
   - **A（已取）**：只在场景运行里往规划提示追加一段。没开场景模式的运行，发给模型的提示一个字都不变。
   - B：写进 `prompts/l1_planner.md`，对所有运行生效。没开场景模式的计划里也会多出领域，与「没开时不变」的目标不符。
10. **叫什么名字**
    - **A（已取）**：中文沿用用户起的「场景模式」，英文叫 Task routing。
    - B：文案顾问建议中文也改叫「任务分工」，理由是「场景模式」容易被理解成在几套全局方案之间切换。名字是用户起的，留给用户定；要改只动文案，不动代码里的标识符。
11. **分工表的列顺序**
    - **A（已取）**：审核在前、执行在后，与用户给的表一致。
    - B：文案顾问建议按实际先后把执行放在前面，说两列容易看反。

## 需求原文

> 是否增加一个场景识别功能，工作流模型根据运行场景进行智能分，默认设置如下（用户可自定义）：后端核心：审核 GPT-6.2 Astra Xhigh，执行 GPT-6.2 Sol High；后端批量：审核 GPT-6.2 Sol Max，执行 DeepSeek V4.1 Flash Max；前端核心：审核 Claude Fable5.2 High，执行 Claude Opus5.5 High；前端批量：审核 Claude Fable5.2 Medium，执行 Claude Opus5.5 Medium；文案核心：审核 Gemini 4 Carbon Medium，执行 Gemini 4 Neon Medium；文案批量：审核 Gemini 4 Neon High，执行 Gemini 4 Hydrogen High。你可以根据实际情况进行调整，但是模型按照这个来。

> 按推荐写草稿。但是所有模型都要有落回阵容，阵容由你推荐。我的初想法是只要检测用户有一定数量的可用模型就弹出提醒用户是否开启场景模式，系统根据排名自动识别推荐模型分工。用户选是就开启。
