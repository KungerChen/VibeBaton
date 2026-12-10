# 项目协作入口

- 现状、运行方式与结构：[README.md](README.md)。
- 现行规范：[.baton/00_RFC.md](.baton/00_RFC.md)。Studio Workbench Phase 21（终审在后台跑，看得见进度）已于 2026-12-10 手工收尾合入（ded0758），归档见 [RFC_STUDIO_WORKBENCH_P21.md](docs/RFC_STUDIO_WORKBENCH_P21.md)；下一期立项后替换本条。验收以 RFC 中「Verification & Acceptance Criteria」为准。
- 整体设计：[Studio 总体方案书](docs/STUDIO_MASTER_PLAN.md)（后续各期的蓝本）、[路线图](docs/ROADMAP.md)、[Guided Lineage 契约](docs/guided2/lineage_contract.md)。
- 历史各期 RFC 与简介：[docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- 施工记录：先查 [LOG-INDEX.md](LOG-INDEX.md)，再按 ID 查 [LOG.md](LOG.md)。
- 代码位置：Python 实现在 `src/vibebaton/`，回归测试在 `tests/`，Studio 前端在 `web/`。

## 验证

- 在仓库根目录跑 Python 前，让 `PYTHONPATH` 优先指向当前工作树的 `src`。PowerShell：`$env:PYTHONPATH = Join-Path (Get-Location) 'src'`。
- 全量回归优先用 `python scripts/run_tests_parallel.py`：每个测试模块单独开进程并行跑，约 4 分钟；它自己会把 `src` 放到 `PYTHONPATH` 最前；失败的模块会单独重跑一次，重跑通过的记为 FLAKY、不算失败。自举运行的 RFC 写里程碑门禁时也用这条命令。
- 串行全量：`python -m unittest discover -s tests`（约 28 分钟）。
- 前端构建：在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，用 `npm run build -- --configLoader runner`，避免默认配置加载器向链接目标写临时文件。
