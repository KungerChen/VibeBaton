# VibeBaton Studio Workbench, Phase 20: 里程碑级失败可诊断

- **状态**：已立项生效。2026-12-09 用户授权离开期间按推荐值推进，文末三项全部取推荐值 A。Phase 19 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P19.md](../docs/RFC_STUDIO_WORKBENCH_P19.md)。草稿经两轮对抗复核（诊断侧、引擎侧各一份；合计阻断 7 处、应修 11 处、小问题 9 处，全部改入）。2026-12-09 用户离开 10 小时，授权按推荐值持续优化，思路参考一篇关于 AI 协作的文章：先观察反复出现的失败模式，从根上修；用代码检查和实证代替文字规则。
- **来源**：本仓库 22 次运行的事件记录（`.baton/state.sqlite`）。
- **代码事实**：按 2026-12-09 的 `main`（`da0ccf6`）核对。行号会漂移，以符号名为准。

### 动机

失败诊断（P12）上线后共触发 7 次，**6 次结论是 undetermined**，没有建议动作：

| 运行 | 失败方式 | 诊断与人工处理 |
|---|---|---|
| `run-20261206-165800-e4dcb6` M3 | 任务全部通过；里程碑每次「驳回 → 修复 r1 → 驳回 → 修复 r2 → 第 3 次驳回」后失败（`max_review_rejects = 2`） | 连续 5 次 undetermined。人工 5 次带 note 重试，但 **note 只进任务提示词，进不了里程碑修复轮** |
| P19 `…626c9a` m2 | 评审驳回后，修复执行者卡住：`Milestone remediation CLI failed (stalled): root agent idle; waiting for 1 background task(s) to finish` | undetermined。诊断原话：事实里没有里程碑评审意见和 `milestone_fix_error` 事件 |
| `run-20261207-063637-9e16dc` | 任务级失败 | deterministic，给出可执行建议 |

唯一给出结论的那次是**任务级**失败。6 次 undetermined 全是**里程碑级**失败：没有失败任务，失败发生在评审或修复轮。

根因有三处：

1. `diagnosis.failure_facts`：失败任务带执行记录、门禁回执、报错与输出尾部；失败里程碑只带 `gate_receipts`。评审结论（`milestones.review_json`，含 `blocking_issues`）、驳回事件、修复轮结果和修复执行者输出都不在事实里。`failure_signals` 也只看任务和门禁超时。
2. 重试的 note 只经 `task_overlay` 进入**任务**提示词。里程碑修复轮（`_apply_milestone_fix`）收不到。
3. 运行摘要只写 `Milestone m2 failed.`，失败横幅看不出是评审没过、门禁没过还是修复卡住。

这一期补齐这三处，让里程碑级失败的诊断与任务级一样有据可依，并让诊断的建议能真正送达下一轮修复。

## Goals

1. 失败里程碑的诊断事实包含：最新评审结论（含阻塞问题）、本次重试之后的驳回事件、每一轮修复的结果、最后一轮修复执行者的输出尾部。
2. 确定性信号能区分「评审驳回」与「修复卡住或超时」。
3. 里程碑级失败的重试 note 能进入该里程碑重试后的第一轮修复；Studio 在诊断给出带 note 的 `retry` 时能一键带 note 重试。
4. 运行摘要写明里程碑失败的直接原因。
5. 用两次真实失败（e4dcb6 M3、P19 m2）的事件形态做夹具，断言以上各项。这些夹具就是本期的实证。

## Constraints

### 口径：当前 epoch

本 RFC 里所有「当前」，都指该运行**最近一次 `failure_retried` 之后**的事件，与 `failure_facts` 现有的 `_epoch_start_id` 口径一致。没有重试过的运行，就是全部事件。

### 诊断事实（`diagnosis.failure_facts`）

- 只扩展 `status == FAILED` 的里程碑条目，其余里程碑条目形状不变。
- 新增四个字段：
  - `latest_review`：取该里程碑行的 `review_json`，解析后保留 `verdict`、`summary`、`blocking_issues`、`fix_round` 四个键，另加布尔值 `current_epoch`：当前 epoch 中该里程碑有 `milestone_rejected` 时为真（`review_json` 只在评审驳回或通过时写入，可能是上一个 epoch 的旧评审）。
    - 截断：`summary` 先截到 1000 字；再从头依次保留 `blocking_issues` 的条目，直到再加一条会让 `json.dumps(latest_review, ensure_ascii=False)` 超过 4000 字为止；条目本身不截断。
    - 没有 `review_json` 或解析失败时为 `null`。
  - `last_fix_artifact_key`：当前 epoch 中 `milestone_id` 等于该里程碑、且 `task_id` 为空的最后一条 `role_invoked` 的 `payload.artifact_key`；只有它以 `milestone_<id>_fix_r` 开头（`<id>` 保持原始大小写，与 `engine._apply_milestone_fix` 一致）时才填，否则为 `null`。
  - `review_rejections`：当前 epoch 中，该里程碑的 `milestone_rejected` 事件，按时间顺序，最多保留最后 3 条。每条为 `{"event_id", "actor", "message"}`，`message` 截断到 2000 字。
  - `fix_rounds`：当前 epoch 中，该里程碑的修复轮（零号轮写的是 `scope_deferred_fix_started`，不是 `milestone_fix_round`，所以天然不计入）。
    - 以 `milestone_fix_round` 事件为一轮的起点，`round` 取起点的 `payload.round`。
    - 一轮的结果，取起点之后、下一个起点之前的第一条 `milestone_fix_applied` / `milestone_fix_error` / `milestone_fix_round_voided`，`outcome` 分别为 `applied` / `error` / `voided`；都没有时为 `unknown`。`milestone_fix_round_voided` 只有 `payload.round` 等于起点的 round 时才算该轮结果。
    - `actor` 与 `message` 取结果事件的值，`message` 截断到 500 字；没有结果事件时两者都为 `null`。
    - 注意：`milestone_fix_error` 没有 payload，所以只能按「起点到下一个起点」的区间归属，不能按 `payload.round` 分组。
- 进模型前照旧经过 `_prompt_facts` 的路径改写，新字段一并改写。

### 输出尾部（`_last_outputs`）

- 对每个失败里程碑，读取其 `last_fix_artifact_key`（见上），非空且通过 `is_worktree_id` 时读 `out/<artifact_key>.json`。不按文件名扫描目录。
- 局限（本期接受）：同名 key 跨 epoch 会复用（重试后的 r1 仍叫 `milestone_<id>_fix_r1`），本次调用若没有写出输出文件，读到的可能是上一个 epoch 的文件。
- 尾部 3000 字，读取与改写方式同任务输出（`_read_bounded` 加 scrubber）。输出字典的键为 `milestone:<id>`。`is_worktree_id` 只校验 artifact key，不校验这个输出键。
- 路径改写：新增 `_milestone_worktree_paths(store, run_id, worktree_root)`，对每个 FAILED 里程碑返回 `str(Path(worktree_root) / run_id[-6:] / f"_ms_{id.lower()}")`，`worktree_root` 为空时返回空列表。在 `_finish` 和 `run_diagnosis_chat` 两处，把结果追加到 `_task_worktree_paths` 的结果之后。说明：带子路径的 `<root>/<run6>/_ms_m2/src/x.py` 已经由现有根目录规则改写，本项只为不带尾斜杠的裸路径；P19 的改写规则本身不改。

### 确定性信号（`failure_signals`）

- 新增两个键：
  - `milestone_review_rejected`：`review_rejections` 非空的失败里程碑 id 列表，按里程碑顺序。
  - `remediation_stalled`：`fix_rounds` 最后一轮 `outcome == "error"`，且其 `message` 匹配正则 `^Milestone .+ CLI failed \((stalled|timeout)\):` 的失败里程碑 id 列表。
- 已有键的含义与取值不变。

### 提示词（`build_diagnosis_prompt`）

- 在 category 说明之后加三行英文规则：
  - A failed milestone whose last repair round stalled or timed out is usually transient: recommend `retry`.
  - A failed milestone rejected by review whose last repair round did not stall or time out: use `latest_review.blocking_issues` to decide whether the fixes fit the RFC. If they do, recommend `retry` and put the issues the next repair round must fix first in `note`, quoting the review, within the note limit; the category may be deterministic. If the scope or plan must change, recommend `stop_and_replan`.
  - For a milestone-level failure (no failed tasks), omit `task_id` in `recommended_action`.（否则 `validate_recommended_action` 会以 `unknown_task` 拒绝整条建议。）
- 小节标题 `## Last execution output of each failed task (tail)` 改为 `## Last execution output of each failed task or milestone repair (tail)`。

### 重试 note 进入修复轮

- **记录失败里程碑**：`db.StateStore.retry_failed_run` 在同一事务内、执行重置之前，按 `idx` 顺序查出状态为 FAILED 的里程碑 id，写进 `failure_retried` 载荷的 `milestone_ids` 键（列表）。这个键与 `task_ids` 并列放在载荷的基础字典里，纯重试（没有任何选项）也写。任务失败时里程碑同样是 FAILED，所以任务级重试的 `milestone_ids` 一般也不为空。只在载荷里加键，不新增表或事件。
- **读取**：在 `diagnosis.py` 新增 `milestone_retry_note(events, milestone_id) -> str`，与 `task_overlay` 并列：
  - 取最近一次 `failure_retried`。只有它的 `note` 非空、`milestone_id` 在其 `milestone_ids` 中、且载荷 `task_ids == []`（即里程碑级失败的重试）时，才返回完整小节；否则返回空串。
  - 小节格式写死为 `"## Retry Note\n" + 署名行 + "\n\n" + note.strip() + "\n\n"`，署名行由 `_note_attribution` 生成。
- **注入**：`_apply_milestone_fix` 的提示词在 `deferral_section` 之后、`## Blocking Feedback` 之前插入这一节。
  - 只在该里程碑重试后的第一个非零修复轮注入：当前 epoch 中，该里程碑还没有任何结果不为 `voided` 的 `milestone_fix_round`（`outcome == "unknown"` 的轮次也算已用）。
  - 被作废（`voided`）的轮次不算已用。零号轮不注入。
  - 引擎计算 epoch 时直接调用 `diagnosis._epoch_start_id`（引擎已 `from . import diagnosis`）。
- **两种形态都要测**（复用 `tests/test_engine_lean_flow.py` 的 `setUp`、`launch`；它的 `invoke` 评审固定返回 PASS、修复只返回 `ok`，需在 `invoke` 里增加可配置的评审结论队列和修复结果状态，例如 `self.reviews`、`self.fix_status`，默认行为不变）：
  - P19 形态：重试后引擎直接用旧驳回意见进入 r1，r1 的提示词含 note；
  - e4dcb6 形态：重试后先重新跑门禁和评审，评审再次驳回后才进 r1，r1 含 note，r2 不含；
  - `task_ids` 非空的重试：修复轮不加这一节。

### Studio：带 note 重试的入口

- `web/src/components/guided/failureDiagnosis.ts` 的 `primaryFailureAction`：在 `deterministic` 分支，当 `recommended_action?.kind === 'retry'` 且 `note` 经 `trim()` 后非空时，把 `retry_with_note` 加进 `secondary`（排在 `retry` 之后）。只影响没有 `retry_with_scope` 的两条返回：有会话时为 `['retry', 'retry_with_note', 'view_diagnosis', 'later']`，无会话时为 `['retry', 'retry_with_note', 'later']`。其余分支不变。
- 现有确认流程（`FailureDiagnosisSummary.tsx`）已经用诊断 note 预填，并且在未改动时把 `note_source` 记为 `diagnosis`（`retryRequestFor`），本期不改组件。
- 测试：在 `failureDiagnosis.test.ts` 加用例，覆盖 deterministic + retry + note 出现该入口、note 为空时不出现。

### 自动应用的重复保护

- `diagnosis.auto_apply_plan` 的 `repeat_after_auto_apply` 现在只用「失败任务 ∩ 上次重试的 `task_ids`」判断。里程碑级失败时两边都是空集，这层保护永远不会触发。
- 补一条：最近一次 `failure_retried` 的 `source == "auto_apply"`、`task_ids == []`，且当前失败里程碑与它的 `milestone_ids` 有交集时，返回 `repeat_after_auto_apply`。
- 自动应用的其余规则不变（`retry` 仍要求 `transient`）。

### 运行摘要

- 只改 `engine` 中 `summary = f"Milestone {milestone.id} failed."` 这一处。判定时用 `self.store.get_events(run_id, limit=-1)`，只看该里程碑在当前 epoch 的事件。在 `milestone_fix_error`、`milestone_rejected`、`milestone_gate_failed` 中取**最后一条**：
  - `milestone_fix_error`，且 message 匹配上文正则：
    - 状态为 stalled：`Milestone {id} failed: repair round {r} stalled.`
    - 状态为 timeout：`Milestone {id} failed: repair round {r} timed out.`
  - `milestone_fix_error`，其他状态：`Milestone {id} failed: repair round {r} failed ({status}).`。`status` 取 message 括号内的值，取不到时写 `error`。
  - `milestone_rejected`：`Milestone {id} failed: the review rejected it after {n} repair round(s).`，`n` 为当前 epoch 中该里程碑结果不为 `voided` 的修复轮数。
  - `milestone_gate_failed`：`Milestone {id} failed: milestone gates failed.`
  - 其他（包括任务失败，这是目前最常见的情况）：保持 `Milestone {id} failed.`
  - `{r}` 取所在修复轮的 round。
- `_emit_attention` 用同一句 summary。
- DAG 死锁摘要（`_execute_milestone` 里的 `No runnable tasks remaining`）不改。
- 前端与 `report._localized_summary` 都不加映射，中文界面照旧显示英文摘要。

### 既有测试的允许改动

- `tests/test_failure_diagnosis.py::test_signals_for_a_pinned_out_of_scope_test`：期望 dict 补上两个新键，值为 `[]`。
- `tests/test_failure_diagnosis_web.py::test_overview_keys_match_the_studio_contract`：signals 的键集合补上 `milestone_review_rejected`、`remediation_stalled`；同步在 `web/src/api/diagnosis.ts` 的 signals 类型里加两个可选字段 `milestone_review_rejected?: string[]`、`remediation_stalled?: string[]`。
- `tests/test_failure_actions.py` 中断言 `failure_retried` 载荷整体相等的两处（含 `test_an_empty_body_is_the_plain_retry`），以及 `tests/test_p12_policy_handoff.py` 中 `plain.payloads("failure_retried")` 的一处：期望值补上 `"milestone_ids": [...]`（按夹具中 FAILED 的里程碑，一般为 `["M1"]`）。
- 现有测试中出现的 `Milestone X failed.` 都是夹具自己写入的字符串，不需要也不允许修改。
- 其余断言不改。

### 沿用长期约束

- 诊断仍为只读；不新增 action kind；不改诊断目标模型的选择逻辑；不改 P19 的路径改写规则。
- 助手工具 `get_failure_diagnosis` 原样返回 `failure_facts`，不经过路径改写。新字段与现有任务字段一样带绝对路径，这不是本期引入的问题，本期不改。

## Non-Goals

- 不改里程碑评审本身（评审标准、驳回上限）。
- 不处理执行者卡住的根因（agy 等后台任务），本期只让诊断看得见它。
- 不做补丁自动复用（P19 决定「本期只保存」）。
- 不改诊断面板布局；`primaryFailureAction` 的 secondary 列表只增加上文这一例。
- 不处理诊断报告输出中的绝对路径链接（P19 复测记下的小问题）。

## Architecture & Deliverables

### M1 · 里程碑失败的事实、输出与信号

- `src/vibebaton/diagnosis.py`：`failure_facts`、`_last_outputs`、`failure_signals`、`build_diagnosis_prompt`，以及向 `worktree_paths` 补入 `_ms_<id>` 路径的调用点。
- `tests/test_failure_diagnosis.py`、`tests/test_failure_diagnosis_web.py`、`web/src/api/diagnosis.ts`：按上文「允许改动」更新。
- 新增 `tests/test_diagnosis_milestone_facts.py`，两组夹具：
  - **e4dcb6 形态**：任务全部 PASSED；M3 为 FAILED，`review_json` 含两条 `blocking_issues`；当前 epoch 的事件为 rejected → round 1 → applied → rejected → round 2 → applied → rejected。驳回的 message 用正常评审摘要，不用旧的 `Reviewer CLI error` 格式。epoch 之前另放一组驳回与修复轮，用来验证不被计入。
  - **P19 形态**：任务全部 PASSED；m2 为 rejected → round 1 → `milestone_fix_error`（`Milestone remediation CLI failed (stalled): root agent idle; waiting for 1 background task(s) to finish`）；`role_invoked` 的 artifact key 为 `milestone_m2_fix_r1`，对应 `out/milestone_m2_fix_r1.json` 的内容中含 `<worktree_root>/<run6>/_ms_m2/src/x.py` 与裸的 `<worktree_root>/<run6>/_ms_m2`。另放一份残留的 `out/milestone_m2_fix_r2.json`，用来验证它不被读取。

### M2 · 重试 note 进入修复轮、带 note 重试入口、重复保护与运行摘要

- `src/vibebaton/db.py`：`retry_failed_run` 的载荷加 `milestone_ids`；`tests/test_failure_actions.py`、`tests/test_p12_policy_handoff.py` 按「允许改动」更新。
- `src/vibebaton/diagnosis.py`：`milestone_retry_note`、`auto_apply_plan` 的里程碑级重复保护。
- `src/vibebaton/engine.py`：`_apply_milestone_fix` 注入 note；里程碑失败摘要。
- `web/src/components/guided/failureDiagnosis.ts` 及其测试：deterministic 分支的 `retry_with_note` 入口。
- 测试：note 注入三种情况（见上）；`milestone_ids` 写入；重复保护；摘要五种句式各一例；前端入口两例。

## Verification & Acceptance Criteria

1. 用 e4dcb6 形态夹具调用 `failure_facts`，M3 条目应满足：
   - `latest_review.blocking_issues` 有 2 条；
   - `review_rejections` 有 3 条（每条 ≤ 2000 字）；
   - `fix_rounds` 为 round 1、2，`outcome` 都是 `applied`；
   - epoch 之前的事件不出现；
   - `failure_signals` 中 `milestone_review_rejected == ["M3"]`，`remediation_stalled == []`。
2. 用 P19 形态夹具：
   - m2 条目有 1 条驳回、1 轮 `outcome == "error"`；`remediation_stalled == ["m2"]` 且 `milestone_review_rejected == ["m2"]`；`last_fix_artifact_key == "milestone_m2_fix_r1"`；
   - `_last_outputs` 含 `milestone:m2`，内容来自 r1 而不是残留的 r2；
   - `_ms_m2/src/x.py` 被改写为 `src/x.py`，裸的 `_ms_m2` 路径也不再以绝对路径出现。
3. 诊断提示词包含三条新规则，`Run facts` 中能找到 `blocking_issues` 原文片段。
4. 重试事务把重置前为 FAILED 的里程碑写进 `milestone_ids`。
5. note 注入：P19 形态 r1 含 `## Retry Note` 与 note；e4dcb6 形态重新评审后 r1 含、r2 不含；`task_ids` 非空的重试，修复轮不含。
6. 里程碑级的自动应用重试再次失败后，`auto_apply_plan` 返回 `repeat_after_auto_apply`。
7. 摘要五种句式（stalled、timeout、其他错误、评审驳回、门禁失败）各一例按上文生成，无证据时保持原句。
8. 前端：deterministic + `retry` + 非空 note 时 secondary 含 `retry_with_note`；note 为空时不含。
9. 全量门禁通过：

```bash
python scripts/run_tests_parallel.py
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

10. **人工复测（不作为门禁，合入后做）**：在临时克隆上制造一次里程碑级失败（例如里程碑门禁命令必定失败），确认诊断不再是 undetermined，运行摘要写明原因。

## 待拍板（附推荐；2026-12-09 已定，全部取推荐值 A）

1. **证据范围**
   - **A（推荐）**：`review_json` 的结论与阻塞问题、本 epoch 的驳回事件、修复轮结果、最后一轮修复的输出尾部。够用，量可控。
   - B：再加历次评审的完整产物文件。信息更全，但提示词变长。
2. **诊断的 note 是否进入修复轮**
   - **A（推荐）**：进入，且只用一次；Studio 在 deterministic + note 时提供带 note 重试的入口。否则诊断写得再准，下一轮修复也看不到。
   - B：不进入，只给人看。
3. **失败摘要**
   - **A（推荐）**：后端摘要直接写原因，前端不加映射。
   - B：摘要不变，在前端失败横幅里另拼原因。
