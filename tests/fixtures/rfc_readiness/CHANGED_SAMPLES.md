# M1-T1 就绪判定交接

## 20261203-181326-m1-t1-rfc-readiness

2026-12-03 18:13 PST，工作分支 `baton/b2b3ff/m1-t1`，对照基线 `4d1b9bd`。本轮覆盖 Python 和 TypeScript 的就绪判定、验收命令提取及共享测试。验收围栏内的可执行命令与围栏外的待填槽位共同决定就绪。命令名称检测仍用于计算分数，新的就绪提示在计分后追加。

[cases.json](cases.json) 首项 `en-ready-fenced-command` 是已完成的五章示例，期望 100 分、就绪，并提取 `python -m unittest discover -s tests`。中文空模板逐字取自现行 RFC。英文空模板沿用 RFC 指定的五章标题与英文前缀，逐项翻译中文占位文案。

两端交付相同的警告文本。

- `Unfilled placeholder slots found outside fenced code blocks.`
- `Put full verification commands in a fenced code block in the acceptance section.`

## Python 旧样例

以下是 `tests/test_rfc_checker.py` 中原输入从就绪变为未就绪的样例，按改动前的测试名记录。

- `test_full_rfc_with_commands_is_safe_for_overnight`
- `test_ambiguity_warnings_each_lower_the_score_by_five`，基线及 `marker TBD`、`marker TODO`、`marker etc.`、`marker maybe`、`question in heading`、`short goal`、`unnumbered acceptance`
- `test_detects_each_supported_command_family`，`pytest -q`、`python -m unittest discover`、`unittest discover`、`vitest run`、`npm test`、`npm t`、`npm run lint`、`npx vitest run`（`npx` 和 `vitest` 两个子项）、`cargo test --all`、`go test ./...`、`make test`、`mvn verify`、`gradle test`、`dotnet test`
- `test_detects_npm_test_after_workspace_options`，`npm --workspace web test`、`npm --workspace=web test`、`npm -w web test`、`npm --workspace web run test`
- `test_deduplicates_repeated_commands`
- `test_nested_fence_does_not_end_an_acceptance_section_early`
- `test_sections_accept_case_bold_and_localized_labels`
- `test_chinese_headings_are_detected`，`验收` 和 `验收标准` 两个子项
- `test_numbered_master_rfc_headings_are_detected`
- `test_verification_command_in_constraints_counts_for_readiness`
- `test_numbered_text_in_a_code_block_does_not_count_as_acceptance`
- `test_same_input_is_deterministic_and_returns_fresh_lists`
- `test_goal_command_counts_when_acceptance_is_a_todo`
- `test_commands_named_only_in_prose_or_outside_runnable_blocks_are_not_taken`，`prose`、`block under constraints`、`python block`、`text block`、`console transcript`、`unclosed fence`

`test_score_below_seventy_is_unsafe_even_with_sections_and_a_command` 改用命令围栏，继续验证 65 分时未就绪。

## TypeScript 旧样例

以下是 `web/src/api/offlineRfc.test.ts` 中原输入从就绪变为未就绪的样例。

- `scores a complete with python -m unittest RFC like Python`
- `deducts five points for one warning`，索引 0–6，分别为 TBD、TODO、etc.、maybe、标题问号、目标过短、验收未编号
- `floors penalties at zero and applies the inclusive overnight threshold`，原 70 分样例。测试改用命令围栏，继续验证 65 分和 70 分的阈值行为。
- `detects and normalizes %s`，`python3.11 -m unittest discover`、`unittest discover`、`pytest -q && pytest -q`、`vitest run`、`npm test`、`npm t`、`npm run lint`、`npm --workspace web test`、`npm --workspace=web test`、`npm -w web test`、`npm --workspace web run test`、`npx vitest run`、`cargo test --all`、`go test ./...`、`make test`、`./mvnw verify`、`./gradlew test`、`dotnet test`
- `recognizes mixed-case bold headings`
- `recognizes numbered headings`
- `recognizes Chinese headings and applies the short-goal warning`
- `recognizes a command in constraints and respects Unicode word boundaries`
- `keeps shorter fences and their headings inside an outer code block`，第二个样例，嵌套 Markdown 围栏位于验收章
- `ignores numbered lines inside fenced code when scoring acceptance`

以下原本未就绪的样例补充了缺命令提示断言。`missing acceptance even with a verification command elsewhere`、`complete sections without a verification command`、`skips JSON output in a "%s" code fence` 的三个子项、`treats Python JSON with non-finite values as output in a plain fence`、`keeps shorter fences and their headings inside an outer code block` 的第一个样例。

## 白名单外的回归

`tests/test_wave2_bulk_t1.py` 的基线为 15 项通过。本轮 13 项通过，以下两条原样例从就绪变为未就绪，原警告断言需适配。两条测试都可在验收段放入独立的 `pytest -q` 围栏，保留对模糊词作用域的检查。

- `RFCAmbiguityFenceTests.test_ambiguity_markers_inside_a_fence_are_ignored`
- `RFCAmbiguityFenceTests.test_ambiguity_outside_a_fence_still_warns`

`tests/test_guided_session_api.py` 复用的 `TestGuidedSessionApi.RFC` 从就绪变为未就绪。用基线检查器复跑 36 项全部通过。本轮出现 5 个失败和 3 个错误，涉及以下用例。依赖对话自动推荐或扫描的就绪样例可复用 `LEAN_RFC`。其中 `test_recommendation_reports_the_flow_the_launch_will_use` 的正文命令分支需要按未就绪草稿校验，对话响应没有 `recommendation`。

- `test_changes_during_readiness_scan_invalidate_the_old_response` 的 `reset=False` 和 `reset=True`
- `test_online_draft_recommendation_and_failure_survive_restart`
- `test_readiness_failure_preserves_a_completed_online_turn`
- `test_session_remains_accessible_during_readiness_scan`
- `test_recommendation_estimates_size_and_starts_from_the_setup_team`
- `test_recommendation_reports_the_flow_the_launch_will_use`
- `test_small_team_keeps_the_l0_model_the_user_picked`

## 验证结果

- `python -m unittest discover -s tests -p "test_rfc_*.py"`，使用当前工作树的 `src`，34 项通过。
- `npm.cmd --prefix web test -- --configLoader runner src/api/offlineRfc.test.ts src/api/offlineRfc.parity.test.ts`，58 项通过。PowerShell 通过 `npm.cmd` 启动，配置加载使用 runner 以适配只读的依赖链接。
- `npm.cmd --prefix web run typecheck` 通过。额外对照 34 份输入的完整就绪响应及命令列表，包括 LF 和 CRLF，结果一致。
- Studio 客户端、启动向导和引导流程的 113 项相关测试通过。
- `test_guided_api.py` 的 99 项通过。现行 RFC 仍为 100 分、就绪，提取到 4 条命令。

已自测，待用户验收。M1-T6 可引用本记录，并跟进上述白名单外的回归。基线 `4d1b9bd` 可用于核对和回退本轮差异。
