# 项目协作入口

- 现状、运行方式与结构：[README.md](README.md)。
- 现行规范：[.baton/00_RFC.md](.baton/00_RFC.md)，Studio Workbench Phase 29「外网访问认证与手机端最小闭环」：新增纯标准库 [qr_svg.py](src/vibebaton/qr_svg.py)（ISO QR 版本 1–10 SVG 输出）与 [web_auth.py](src/vibebaton/web_auth.py)（`remote_auth.json` SHA-256 会话哈希、12 位一次性配对码与指数防爆破限流、`HttpOnly; SameSite=Strict` Cookie 鉴权与设备吊销），扩展 [web_server.py](src/vibebaton/web_server.py) 回环免登录判定、传输加密校验（Tailscale/HTTPS 默认放行、局域网明文需显式勾选风险）与 `LOCAL_DESKTOP_ONLY`/`REMOTE_FINALIZE_DISABLED` 权限守卫，以及桌面扫码配对设置、手机登录页与 `< 640px` 单列四卡片 [MobileWorkbench.tsx](web/src/components/guided/MobileWorkbench.tsx)。验收以 RFC 中「Verification & Acceptance Criteria」为准。
- 整体设计：[Studio 总体方案书](docs/STUDIO_MASTER_PLAN.md)（后续各期的蓝本）、[路线图](docs/ROADMAP.md)、[Guided Lineage 契约](docs/guided2/lineage_contract.md)。
- 历史各期 RFC 与简介：[docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- 施工记录：先查 [LOG-INDEX.md](LOG-INDEX.md)，再按 ID 查 [LOG.md](LOG.md)。
- 代码位置：Python 实现在 `src/vibebaton/`，回归测试在 `tests/`，Studio 前端在 `web/`。

## 施工方式

- 从 Phase 24 起，本项目自己的开发不再用 VibeBaton 自举（用户 2026-12-11 决定）。由宿主会话定计划、派子代理施工并做终审，流程与模型分工见 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 8.2。自举能力和 `promote-seed` 作为产品功能保留。
- 每期在独立分支和工作树里施工，不在主工作区直接改；主工作区里可能有别的会话未提交的文件，不替它提交，也不覆盖。

## 验证

- 在仓库根目录跑 Python 前，让 `PYTHONPATH` 优先指向当前工作树的 `src`。PowerShell：`$env:PYTHONPATH = Join-Path (Get-Location) 'src'`。
- 全量回归优先用 `python scripts/run_tests_parallel.py`：每个测试模块单独开进程并行跑，它自己会把 `src` 放到 `PYTHONPATH` 最前。产品里的里程碑门禁也用这条命令。
  - 耗时取决于进程启动有多快。本机 2026-12-11 实测 212 个模块约 9 分钟（Windows Defender 已把 `git.exe` 列为排除进程）；没有排除项、用旧脚本时是 36 到 38 分钟。
  - 失败的模块立即重跑一次，通过的记为 FLAKY、不算失败。连续失败两次就不再启动新模块，等在跑的结束后单独再跑一次：仍失败则提前结束并列出 `NOT RUN`，通过则记为 FLAKY 并继续。要完整的失败清单时加 `--keep-going`。
  - 只在干净的工作树里跑全量（先给它挂上 `web/node_modules` 联接）。主工作区里有别的会话未提交的改动和本机配置，测试结果不代表已提交的代码；2026-12-11 一条读本机 `.baton/baton.toml` 的测试曾因此失控占满内存（已修，见 LOG `20261211-192111-scene-test-hermetic`）。
- 串行全量：`python -m unittest discover -s tests`（约 28 分钟）。
- 前端构建：在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，用 `npm run build -- --configLoader runner`，避免默认配置加载器向链接目标写临时文件。
