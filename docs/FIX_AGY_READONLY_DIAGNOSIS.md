# 修复说明：失败诊断与专家会诊中 `agy` 只读模式读文件被拒与静默假成功

- **日期**：2026-12-07
- **背景**：Phase 14（`run-20261206-165800-e4dcb6`）期间自动失败诊断执行 5 次（`diagnosis_1`–`diagnosis_5`，均使用 `agy_sub:gemini-4-carbon@medium`），结果全部落成 `undetermined`（无法判断），`report.md` 为 `agy` 返回的原始 JSON 信封或开场白。

---

## 1. 根因总结

1. **`agy_sub` 长 prompt 退化为读取工作树外部文件，触发无交互权限拒绝**
   - `agy_sub` 默认配置为 `-p "{prompt}"` + `prompt_via = "arg"`。
   - 只读隔离调用（失败诊断与专家会诊）通过 `_panel_read_only_command` 剥离 `--dangerously-skip-permissions` 并插入 `--mode plan --sandbox`，但仍保留了 `prompt_via = "arg"`。
   - `cli_runner.format_command_template` 在 `len(prompt) > 20_000` 时会将 `{prompt}` 替换为 `"Read and follow the complete instructions in <prompt_file>."`；而 5 次诊断的 prompt 长度均超过 36 KB，`<prompt_file>` 位于 `.baton/runs/<id>/prompts/`，在隔离工作树 `cwd` 之外。
   - `agy --mode plan --sandbox` 在无交互模式下允许 `read_file` 读取 `cwd` 内的文件，但会自动拒绝读取 `cwd` 之外的文件（`denied_actions: [{"action": "read_file", "display_name": "ReadFile"}]`）。

2. **`agy` 返回退出码 0 导致错误被吞成 `undetermined`**
   - 权限被拒时 `agy` 仍以退出码 `0` 退出，`status` 为 `"SUCCESS"`、`response` 为 `""`。
   - 原 `_parse_agy_output` 在 `response` 为空时会回退返回整段 `stdout`（即 JSON 信封本身），`run_provider_cli` 仅凭 `exit_code == 0` 判为 `status = "ok"`。
   - `diagnosis.py` 见到非空 `narrative`（实为 JSON 信封），未判 `invalid_output`，直接按 `missing_json` 保存并记为 `completed` + `undetermined`。

---

## 2. 修改明细

### 2.1 [src/vibebaton/engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)

- 导入 `PureWindowsPath`（第 21 行）。
- 新增 `_panel_read_only_provider(provider: ProviderConfig, flags: list[str]) -> ProviderConfig`（第 194–217 行）：
  - 先调用 `_panel_read_only_command(provider.command, flags)`，保持只读参数（如 `agy` 的 `--mode plan --sandbox`）位于命令起始位置（满足既有位置断言）。
  - 当识别为 `agy`（可执行文件名为 `agy` 或 `flags[:2] == ["--mode", "plan"]`）时：
    - 剔除 `-p`、`--print`、`--prompt`、`--input-format`、`--output-format` 及其参数值（兼容 `--flag val` 与 `--flag=val`，并在 `--` 处停止解析）；
    - 追加 `--input-format stream-json --output-format stream-json`；
    - 返回 `replace(provider, command=cleaned, prompt_via="stdin")`。
  - 其他 CLI（`codex_sub`、`claude_sub`、`dsh_opencode`、`gemini_sub`）保持只改 `command`、不改 `prompt_via`。
- 在专家会诊调度 `_invoke_panel_provider` 中将 `replace(active, command=_panel_read_only_command(...))` 替换为 `_panel_read_only_provider(active, read_only_flags)`（第 1604 行）。

### 2.2 [src/vibebaton/diagnosis.py](file:///d:/Projects/VibeBaton/src/vibebaton/diagnosis.py)

- 在 `_invoke_metered` 中（第 980–983 行），将原来的 `_panel_read_only_command` 改写替换为调用 `engine._panel_read_only_provider(provider, read_only_cli_flags(provider))`，使失败诊断的 `agy` 调用同步切换到 `stream-json` + `stdin`，彻底消除 20 KB 参数退化路径。

### 2.3 [src/vibebaton/cli_runner.py](file:///d:/Projects/VibeBaton/src/vibebaton/cli_runner.py)

- `ParsedCLIOutput`（第 52–60 行）：新增 `error: str | None = None` 字段（带默认值以保持已有断言兼容）。
- 新增 `_is_agy_stream_json_input(command, provider_name)` 与 `_encode_stdin_prompt(command, provider_name, prompt)`（第 298–315 行）：
  - 当目标为 `agy` 且命令包含 `--input-format stream-json`（或 `--input-format=stream-json`）时，将纯文本 prompt 封装为 NDJSON 行 `{"event": "user", "message": {"content": prompt}}\n`。
  - 若 `prompt` 本身已经是 `{"event": "user", "message": {...}}` 格式的 JSON（如 `rfc_format.py`、`assistant_cli.py` 预先封装的调用），仅确保末尾换行而不做二次封装。
- 更新 `_parse_agy_output(events, file_text, stdout)`（第 318–378 行）：
  - 同时兼容 `--output-format json`（顶层对象）与 `--output-format stream-json`（`event == "result"` 且 `result` 为字典的最后一条结果事件）。
  - 优先从最终结果载荷中的 `usage` 字段提取 `input_tokens` / `output_tokens` / `cache_read_tokens`，避免将 `stream-json` 中间 `step_update` 事件的用量重复累加。
  - 若识别到结构化 `agy` 结果信封（含 `response` / `status` / `denied_actions`）且 `response` 为空，返回空文本（`text or file_text or ""`），**不再**回退为原始 `stdout` JSON 信封。
  - 当 `status` 为 `"ERROR"` 时记录 `error`；当 `denied_actions` 非空且 `response` 为空时，提取被拒动作名并设置 `error = "agy denied actions: ..."`。
- 更新 `run_provider_cli`：
  - `send_prompt()` 通过 `_encode_stdin_prompt(cmd, provider.name, prompt)` 写入 `stdin`（第 796–798 行），落盘的 `prompt_file` 仍保留原始可读文本。
  - 解析输出后，若 `status == "ok"` 且 `parsed.error` 非空，将 `status` 改为 `"error"` 并把 `parsed.error` 附加到 `stderr_text`（第 877–880 行）。

### 2.4 回归测试

- [tests/test_cli_usage_billing.py](file:///d:/Projects/VibeBaton/tests/test_cli_usage_billing.py#L228-L333)：
  - `test_agy_stream_json_parsing_encoding_and_denied_actions`：验证 `stream-json` 解析与仅取最终 `usage`、`denied_actions` + 空响应返回空文本与 `error`、`stream-json` `ERROR` 状态处理，以及 `_encode_stdin_prompt` 的普通编码与防双重编码。
  - `test_run_provider_cli_treats_agy_denied_actions_as_error`（位于 `TestCLIBilling`）：验证子进程返回 `exit=0` 但带 `denied_actions` + 空 `response` 时，`run_provider_cli` 返回 `status="error"` 且 `stderr` 含被拒动作名。
- [tests/test_failure_diagnosis.py](file:///d:/Projects/VibeBaton/tests/test_failure_diagnosis.py#L80-L87)、[#L394-L406](file:///d:/Projects/VibeBaton/tests/test_failure_diagnosis.py#L394-L406)、[#L471-L475](file:///d:/Projects/VibeBaton/tests/test_failure_diagnosis.py#L471-L475)：
  - `FakeDiagnostician` 记录 `prompt_via`；验证诊断期 `agy_sub` 使用 `prompt_via == "stdin"`、`--mode plan --sandbox`、`--input-format stream-json`、`--output-format stream-json`，移除 `-p` / `{prompt}` / `--dangerously-skip-permissions`；验证 `status="error"` 走 `failure_diagnosis_failed(reason="provider_error")`，不会产生 `undetermined`。
- [tests/test_panel_isolation.py](file:///d:/Projects/VibeBaton/tests/test_panel_isolation.py#L231-L266)：
  - `test_panel_read_only_provider_rewrites_agy_to_stream_json_stdin_only`：验证 `_panel_read_only_provider` 仅将 `agy` 切为 `stream-json` + `stdin`，`codex_sub` 与 `gemini_sub` 的 `prompt_via` 等行为保持不变。

---

## 3. 验证记录

1. **定向单元测试**：`tests.test_cli_usage_billing`（20 tests）、`tests.test_failure_diagnosis`、`tests.test_panel_isolation`、`tests.test_rfc_format_api`、`tests.test_assistant_cli`、`tests.test_panel_cross_review_engine`、`tests.test_stdlib_only` 全部通过。
2. **真实 `agy` 只读隔离工作树实测**：在 `prepare_isolated_worktree` 创建的隔离只读工作树中，用 `_panel_read_only_provider` 改写后的 `agy_sub`（`gemini-4-hydrogen@low`）通过 `run_provider_cli` 发送 >25 KB prompt 读取工作树内 `LICENSE`：
   - 结果：`STATUS: ok`、`EXIT: 0`、`DIRTY: False`、`TOKENS: 27471 201 23156`、`TEXT: 'MIT License\n'`、`STDERR: ''`。
3. **全量并行回归**：`python scripts/run_tests_parallel.py` 通过（`168 modules, 0 failed, 0 flaky`，`Ran 2168 tests in 313.611s`，`OK (skipped=9)`）。
