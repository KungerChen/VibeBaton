# 项目协作入口

- 现状、运行方式与结构：[README.md](README.md)。
- 现行规范：[.baton/00_RFC.md](.baton/00_RFC.md)，Studio Workbench Phase 23「失败面板人工接手交还与换模型重试」：运行在规划后失败时自动检出里程碑接手目录，人工修改并提交后可在失败面板一键「交还并继续」（从剩余待办、自动门禁与里程碑评审恢复并跑完后续里程碑，保护未提交改动）；失败面板同时支持单次「换模型重试」。验收以 RFC 中「Verification & Acceptance Criteria」为准。
- 整体设计：[Studio 总体方案书](docs/STUDIO_MASTER_PLAN.md)（后续各期的蓝本）、[路线图](docs/ROADMAP.md)、[Guided Lineage 契约](docs/guided2/lineage_contract.md)。
- 历史各期 RFC 与简介：[docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- 施工记录：先查 [LOG-INDEX.md](LOG-INDEX.md)，再按 ID 查 [LOG.md](LOG.md)。
- 代码位置：Python 实现在 `src/vibebaton/`，回归测试在 `tests/`，Studio 前端在 `web/`。

## 验证

- 在仓库根目录跑 Python 前，让 `PYTHONPATH` 优先指向当前工作树的 `src`。PowerShell：`$env:PYTHONPATH = Join-Path (Get-Location) 'src'`。
- 全量回归优先用 `python scripts/run_tests_parallel.py`：每个测试模块单独开进程并行跑，它自己会把 `src` 放到 `PYTHONPATH` 最前。自举运行的 RFC 写里程碑门禁时也用这条命令。
  - 耗时取决于进程启动有多快。本机 2026-12-11 实测 212 个模块约 9 分钟（Windows Defender 已把 `git.exe` 列为排除进程）；没有排除项、用旧脚本时是 36 到 38 分钟。
  - 失败的模块立即重跑一次，通过的记为 FLAKY、不算失败。连续失败两次就不再启动新模块，等在跑的结束后单独再跑一次：仍失败则提前结束并列出 `NOT RUN`，通过则记为 FLAKY 并继续。要完整的失败清单时加 `--keep-going`。
  - 只在干净的工作树里跑全量（先给它挂上 `web/node_modules` 联接）。主工作区带着本机的 `.baton/baton.toml`，`tests/test_scene_mode_engine.py` 读到它会失败并失控占用内存。
- 串行全量：`python -m unittest discover -s tests`（约 28 分钟）。
- 前端构建：在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，用 `npm run build -- --configLoader runner`，避免默认配置加载器向链接目标写临时文件。
