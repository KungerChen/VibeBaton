# VibeBaton Studio Workbench, Phase 29: 外网访问认证与手机端最小闭环

- **状态**：已立项生效（2026-12-12，用户已授权按推荐方案全程自主推进）。Phase 28 的 RFC 已归档为 [docs/RFC_STUDIO_WORKBENCH_P28.md](../docs/RFC_STUDIO_WORKBENCH_P28.md)。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 第 1.3 节第 4 条与第 7 节。
- **代码事实**：按 `main`（`0bc8fdf`）核对。实现与审查以符号名为准。
- **施工方式**：不自举。由宿主会话完成 M1–M3 实现、全量验证与移动端走查。

## 动机

目前 Studio 默认仅绑定回环地址 `127.0.0.1` 且不设访问认证；当 `--host` 绑定非回环地址时直接抛错拒绝启动，除非设置 `VIBEBATON_ALLOW_REMOTE=1` 裸跑（任何能连上该端口的终端均可读写项目、凭据与运行）。开发者离开电脑时，无法在手机浏览器（配合 Tailscale、Cloudflare Tunnel 或明确确认后的局域网地址）安全地查看运行进度、放行阻塞决策、换模型重试失败任务或把关终审签收。同时现有界面在 `< 640px` 手机窄屏下仍展示三栏与 React Flow 节点画布，操作密度高且缺乏单列移动闭环视图。

## Goals

1. **纯标准库远程会话认证底座与二维码配对（[web_auth.py](../src/vibebaton/web_auth.py) & [qr_svg.py](../src/vibebaton/qr_svg.py)）**：在不破坏本地回环桌面对 `127.0.0.1` 零认证直连体验的前提下，为远程访客提供一次性配对码交换 `HttpOnly; SameSite=Strict` 会话 Cookie 的安全登录机制，桌面端设置页一键生成标准 SVG 配对二维码与候选访问地址并支持随时吊销全部已配对设备。
2. **明确的非回环启动、传输安全与远端权限边界（[web_server.py](../src/vibebaton/web_server.py)）**：启用 `remote_auth.enabled` 后允许安全绑定非回环 `--host` 并对一切非本机回环直连请求强制鉴权；默认只放行回环隧道 HTTPS（可信本地反代 `X-Forwarded-Proto: https`）与 Tailscale 网段（`100.64.0.0/10` / `.ts.net`），局域网明文 HTTP 默认关闭且需桌面设置显式勾选风险后方可读放行；远端批准终审合入 `allow_remote_finalize` 默认关闭。
3. **桌面配对管理与手机登录页（[RemoteAccessSettings.tsx](../web/src/components/settings/RemoteAccessSettings.tsx) & [RemoteLoginView.tsx](../web/src/components/guided/RemoteLoginView.tsx)）**：桌面端「数据与本机设置」提供远程访问、明文局域网风险、允许手机终审合入三项开关、配对二维码弹窗与设备列表/吊销；手机访问 `/api/*` 返回 `401 AUTH_REQUIRED` 时先加载登录页，支持扫码 `?pair=` 自动兑换（立即从地址栏擦除参数）或手动输入配对码，保留既有独立 Demo 模式不误触发。
4. **`< 640px` 手机端最小闭环视图（[MobileWorkbench.tsx](../web/src/components/guided/MobileWorkbench.tsx)）**：在窄屏视口下折叠桌面三栏与画布，呈现高信噪比单列四卡片视图（当前运行状态与配额倒计时头、置顶待办收件箱与失败换模型重试、Phase 26 实时输出尾部与关键时间线、门禁矩阵与按风险排序的单列折叠 Diff 终审签收卡），并在上游特性数据缺失时优雅降级。

## Constraints

本期所有认证、传输校验、远端权限隔离与移动端界面均遵守以下硬约束与边界条件，绝不削弱既有回环安全防线，也不改动既有契约测试断言。

### 1. 纯标准库 QR 码与远程会话管理器（[qr_svg.py](../src/vibebaton/qr_svg.py)、[web_auth.py](../src/vibebaton/web_auth.py)）

- 新增纯标准库模块 `src/vibebaton/qr_svg.py`，实现 ISO/IEC 18004 Byte Mode 版本 1–10、L 级容错确定性矩阵生成与 `<svg>` 矢量输出（`encode_qr_matrix`、`encode_qr_svg`），不引入任何第三方二维码或图像库。
- 新增纯标准库模块 `src/vibebaton/web_auth.py`：
  - 将每台设备的远程配置与会话哈希存入凭据同级目录 `remote_auth.json`（`resolve_remote_auth_path(credentials_path)`，文件权限 `0o600`），**仅存储 32 字节随机会话令牌的 SHA-256 摘要，绝不落盘明文令牌**。
  - 配对码为 12 位去歧义大写字母数字（`XXXX-XXXX-XXXX`），仅存内存并在 `300s` 后或首次成功兑换后立即作废；兑换接口按 `_effective_client_ip()` 实施指数级失败限流（连续失败 `>= 3` 次后触发 `2^(n-3)` 秒冷却，上限 `300s`，返回 `429 AUTH_RATE_LIMITED` 与 `Retry-After`）。
  - 会话 Cookie 名为 `vb_remote_session`，属性含 `HttpOnly; SameSite=Strict; Path=/`，在 HTTPS 请求下附加 `Secure`。

### 2. 请求来源、传输安全与权限边界（[web_server.py](../src/vibebaton/web_server.py)）

- **回环免鉴权判定**：仅当 TCP 客户端 IP 属于回环地址（`127.0.0.1` / `::1`）、`Host` 头主机名为回环地址、**且请求头不包含 `X-Forwarded-For` 与 `X-Forwarded-Host` 时**，`_is_trusted_local_request()` 才为 `True`。经由本机反代或隧道转发的请求一律视为远端访问。
- **`VIBEBATON_ALLOW_REMOTE` 与启动守卫**：非回环绑定 `--host` 时，若 `remote_auth.enabled=True` 则安全放行并打印认证已启用提示；若 `remote_auth.enabled=False`，仍维持既有 `VIBEBATON_ALLOW_REMOTE=1` 显式放行与 `ValueError("Refusing to listen on non-loopback host ... VIBEBATON_ALLOW_REMOTE=1")` 拒绝契约，确保既有安全测试零修改通过。
- **反欺骗传输检查**：仅当 TCP 直连来源为回环地址时才采信 `X-Forwarded-Proto: https` 与 `X-Forwarded-For`；来自非回环网卡客户端伪造 `X-Forwarded-Proto: https` 必须按明文判定。默认放行 HTTPS 隧道与 Tailscale 网段（`100.64.0.0/10`、`fd7a:115c:a1e0::/48`、`.ts.net`）；普通私网/局域网明文 HTTP 在 `allow_plaintext_lan=False` 时一律返回 `403 PLAINTEXT_LAN_DISABLED`。
- **只读与高危权限分级**：
  - 未认证远端请求访问 `GET /api/health` 返回 `401` `{"status": "auth_required", "auth_required": True, "authenticated": False, "transport_allowed": ...}`（不泄露工作区路径、角色或配额）；其余受保护 `/api/*` 与 `/api/runs/stream` 返回 `401 AUTH_REQUIRED`（或明文禁止时 `403 PLAINTEXT_LAN_DISABLED`）。静态资源 `GET` 保持放行以便手机加载登录界面。
  - 仅桌面端直连可访问以下接口（远端一律 `403 LOCAL_DESKTOP_ONLY`）：`GET/PUT /api/remote-auth/config`、`POST /api/remote-auth/pair`、`POST /api/remote-auth/revoke`、`PUT /api/credentials`、`POST /api/cli-registry/install`、`POST /api/cli-registry/login`、`POST /api/workspace/pick`、`POST /api/workspace/open`。
  - **远端终审合入开关（`allow_remote_finalize`，默认 `False`）**：为 `False` 时，远端会话发起 `POST /api/runs/{id}/finalize`（`action == "approve"`）或 `POST /api/runs/{id}/rollback` 返回 `403 REMOTE_FINALIZE_DISABLED`；放行 `revise`（要求修改）、决策 `resolve`、暂停/恢复 `control` 与换模型重试 `retry`。

### 3. 前端双语文本、安全交互与移动闭环（`web/src/`）

- [client.ts](../web/src/api/client.ts) `init()` 遇到 `/api/health` 返回 `401` 且 `auth_required === true` 时保持 `'local'` 模式并置 `authRequired = true`，避免误落入离线 `'demo'` 模式；[App.tsx](../web/src/App.tsx) 在 `authRequired` 时拦截并渲染 `<RemoteLoginView>`，不提前挂载工作台或请求运行/收件箱/简报接口。
- 手机扫码打开 `?pair=<code>` 后，`RemoteLoginView` 立即用 `history.replaceState` 抹去 URL 中的 `?pair=` 并兑换 Cookie，登录成功后重新 `init()` 进入工作台。
- `< 640px`（`useMobileViewport(639)`，在测试与服务端环境安全默认返回 `false`）激活 `<MobileWorkbench>`，覆盖 4 张核心卡片并遵守全部样式与 i18n 契约（EN 纯 ASCII、ZH 含汉字、禁用 `--status-passed*`/`--status-waiting*`、禁用未映射字体与原始十六进制颜色、禁用 emoji、`opencode` 字样与改动 `guided.m3` 20 个顶层键）；避免修改主工作区脏文件区域，仅在 `messages.ts` `guided.remoteAccess` 与 `DATA_SECTION` 追加扩展。

### 4. 必须保证与只需接受

**必须保证（Concurrency & Boundaries — 违反任一条为阻断项）**：

1. 未登录或已吊销 Cookie 的非回环请求绝对无法读取 `/api/runs`、`/api/runs/stream`、`/api/inbox`、`/api/workspace/*`、`/api/credentials` 或任意修改项目/运行状态的接口；`remote_auth.json` 内无明文令牌或配对码。
2. 桌面回环端在未开启外网或已开启外网后均保持零登录弹窗、无缝向后兼容，且 `VIBEBATON_ALLOW_REMOTE` 原有拒绝/警告单测不修改断言直接通过。
3. 伪造 `X-Forwarded-For` / `X-Forwarded-Proto: https` / 非回环 `Host` 头绝无法绕过本机直连判断或明文局域网限制。
4. Desktop Settings 明确展示明文 HTTP 局域网嗅探风险，且「允许手机端批准终审合入」默认关闭，关闭状态下远端调 `finalize(action="approve")` 返回 `403 REMOTE_FINALIZE_DISABLED`。
5. `src/vibebaton/` 仅使用 Python 标准库（通过 `test_stdlib_only.py`）；前端 `typecheck`、`vitest`（含 `i18n.test.ts`、`tokensContract.test.ts`、`landing.test.ts`、`movedControlsInventory.test.ts`）零回归失败。

**只需接受（不算缺陷）**：

1. 配对二维码编码内容为本机生成的访问链接 `http(s)://<所选地址>/?pair=<CODE>`；真实外网穿透隧道（Tailscale / Cloudflare Tunnel）的外部进程安装与启动由开发者在操作系统侧运行。
2. 手机窄屏闭环聚焦状态、决策/失败处理、实时进度尾与风险排序 Diff 签收，不包含完整 React Flow 节点图拖拽编辑与逐行批注行选器（需要时随时切回桌面工作台）。

## Milestones

### M1: 认证底座、纯标准库 QR 码与服务权限守卫（后端与契约）

- **范围**：新增 `src/vibebaton/qr_svg.py`、`src/vibebaton/web_auth.py`、`tests/test_web_auth.py`；修改 `src/vibebaton/web_server.py`、`docs/guided2/session_contract.md`。
- **交付**：ISO QR SVG 生成、一次性配对码与指数防爆破限流、Cookie 会话鉴权与吊销、回环反欺骗与传输加密判定、`LOCAL_DESKTOP_ONLY` 与 `REMOTE_FINALIZE_DISABLED` 权限守卫及 HTTP/SSE 集成测试。
- **验证**：
  - `python -m unittest tests.test_web_auth tests.test_wave1_web_domain_security tests.test_web_server tests.test_stdlib_only`

### M2: 桌面配对设置与手机扫码登录闭环

- **范围**：修改 `web/src/types/graph.ts`、`web/src/api/client.ts`、`web/src/i18n/messages.ts`、`web/src/App.tsx`、`web/src/components/settings/DataSection.tsx`；新增 `RemoteAccessSettings.tsx`/`.css`、`RemoteLoginView.tsx`/`.css`、`RemoteAccessSettings.test.ts`。
- **交付**：`/api/health` 401 识别、桌面设置远程访问管理（三开关、候选地址、二维码弹窗、已配对设备与一键吊销）、扫码 `?pair=` 自动兑换与手动配对码登录页。
- **验证**：
  - `npm --prefix web run typecheck`
  - `npm --prefix web test -- RemoteAccessSettings App`

### M3: `< 640px` 手机单列四卡片闭环与全量走查验收

- **范围**：新增 `web/src/components/guided/MobileWorkbench.tsx`/`.css`、`web/src/components/guided/MobileWorkbench.test.ts`；集成至 `web/src/App.tsx`；补齐日志与文档收尾。
- **交付**：单列四卡片移动工作台（状态与配额倒计时/启停、待办收件箱阻塞数与换模型重试、Phase 26 实时输出尾与时间线、门禁矩阵与风险排序折叠单列 Diff 签收），全量门禁与 `:7879` 隔离实跑走查。
- **验证**：
  - `npm --prefix web run typecheck`、`npm --prefix web test`、`npm --prefix web run build -- --configLoader runner`
  - `python scripts/run_tests_parallel.py --keep-going`

## Verification & Acceptance Criteria

1. **安全与鉴权完整核验**：`test_web_auth.py` 与 `test_wave1_web_domain_security.py` 全部通过（覆盖非回环启动守卫、Cookie 校验与吊销、`429` 限流、反反代头欺骗、`PLAINTEXT_LAN_DISABLED`、`LOCAL_DESKTOP_ONLY`、`REMOTE_FINALIZE_DISABLED`、SSE 鉴权）。
2. **手机端登录与四卡片闭环单测通过**：覆盖 `?pair=` 自动配对、四张移动卡片 EN/ZH 渲染、审批放行、失败切换模型重试、实时输出展示、门禁矩阵、按风险排序的单列文件 Diff 展开，以及 `allow_remote_finalize` 开关控制。
3. **隔离端口真机/浏览器端到端走查**：在 `:7879` 临时实例上以 `390x844` 手机视口完成「未登录拦截 `401` → 一次性配对码登录 → 手机端四卡片查看状态/配额/进度/折叠 Diff → 验证 `allow_remote_finalize` 权限切换」与桌面端 `#/settings/data` 二维码生成走查，控制台零报错。
4. **全量门禁零失败**：

```bash
python scripts/run_tests_parallel.py --keep-going
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

## 合入后复核（2026-12-12，助手会审时对照 `main` `13c951d`）

本节是实现合入之后补记的核对结果，不改变上面的验收标准。

1. **桌面专属清单的实际范围比上文第 2 节写的更宽，这部分没有问题**。实现里的 `_LOCAL_DESKTOP_ONLY_HANDLERS` 还包含工作区浏览、切换和初始化 Git（`_post_workspace_browse`、`_post_workspace_select`、`_post_workspace_init_git`）。上文把凭据接口写成 `PUT /api/credentials`，实际路由是 `POST /api/credentials`，实现拦的是 `_post_credentials`，是对的。
2. **远端终审与回退的两个入口都已拦住**。`POST /api/runs/{id}/finalize` 的 `approve` 和 `rollback` 两种动作，以及 `POST /api/runs/{id}/rollback`，在 `allow_remote_finalize` 关闭时都返回 `403 REMOTE_FINALIZE_DISABLED`。
3. **助手的接口原先没有纳入桌面专属，已修**（2026-12-12，提交 `765b6e7`、`8ad0bd1`）。修之前用测试实际复现：已配对的远端会话调 `PUT /api/assistant/config` 返回 200 并写入配置；转发来的请求确认 `switch_workspace` 的助手卡片后工作区被切走。现在的规则是对上文第 2 节桌面专属清单的补充：
   - `PUT /api/assistant/config`、`POST /api/assistant/probe` 远端一律 `403 LOCAL_DESKTOP_ONLY`；读取配置不受限。
   - 助手卡片的确认、刷新、取消三个接口按动作判断：`switch_workspace` 和 `init_git`（对应的网页接口是桌面专属）远端一律 `403 LOCAL_DESKTOP_ONLY`，卡片保持原样，桌面端仍可处理；其他卡片远端照常。
   - 带 `Forwarded` 或 `X-Real-IP` 的请求也算经过转发，不再当作本机直连。
   - 拒绝桌面专属接口之前先收下不超过 64 KiB 的请求体。原先边收边拒，在 Windows 上部分连接会被重置，客户端看到的是网络错误而不是 403。
   - 测试在 `tests/test_assistant_remote_boundary.py`。审查时另外发现的几条远端可达路径没有在这次修改里处理，记在 `docs/UPCOMING_PHASES_PLAN.md` 1.1 第 10 条。

## 补充规范：桌面会话（2026-12-12 用户批准立项）

本节改写上文「必须保证」第 2 条里「已开启外网后桌面仍保持零登录」的部分，其余不变。用户在 2026-12-12 批准了这一改动。

### 为什么

上文靠三个条件认本机桌面：对端地址是回环、`Host` 是回环主机名、没有转发标记头。后两个由发请求的一方填写。只要本机上有东西把外面的流量转到 Studio 的端口，对端地址就是回环：不加转发头的反向代理（nginx 的默认配置）三个条件全满足；按原始 TCP 转发的隧道（frp 或 ngrok 的 TCP 模式、`ssh -R`、Windows 端口转发），对方把 `Host` 写成 `127.0.0.1` 也全满足。被当成桌面的请求不用登录，还能配对新设备、改凭据、批准终审。

### 规则

1. **远程访问关闭时，一切按上文不变**。`_is_trusted_local_request()` 的判断、`VIBEBATON_ALLOW_REMOTE` 的行为、既有测试都不动。
2. **远程访问开启时，桌面身份只认桌面会话**。把现在的三个条件改名为 `_is_loopback_direct()`。`_is_trusted_local_request()` 变为：`_is_loopback_direct()` 为真，并且（远程访问关闭，或请求带着一个有效的、类型为桌面的会话 Cookie）。所有现有的调用点（免登录、桌面专属接口、远端终审与回退的限制、健康检查与会话接口里的 `is_remote`、助手卡片）都通过这个函数判断，不各自改。
3. **桌面会话**与手机会话存在同一份 `remote_auth.json` 里，用同一个 Cookie（`vb_remote_session`），多一个字段 `kind`：`"desktop"` 或 `"remote"`（旧文件里没有这个字段的都算 `"remote"`）。桌面会话的编号以 `dsk-` 开头，默认标签为 `This computer`。它只在 `_is_loopback_direct()` 为真的请求上算桌面；出现在别的请求上时只算一个已登录的远端会话。有效期和手机会话相同。
4. **传输检查**：`_transport_allowed()` 对 `_is_loopback_direct()` 为真的请求放行（否则本机浏览器在登录前连登录页都拿不到）。经转发、`Host` 不是回环的请求仍按原规则判断。
5. **拿到桌面会话的三条路**：
   - **打开开关时**：`PUT /api/remote-auth/config` 把 `enabled` 从假改成真、并且这次请求当时算桌面（开关还没开，按第 1 条判断）时，服务端在同一个响应里签发桌面会话并 `Set-Cookie`。开开关的浏览器之后无感。
   - **从启动器打开**：新增 `web_auth.issue_desktop_code(credentials_path)`，生成一个一次性口令，把它的 SHA-256 和 120 秒后的过期时间写进凭据目录下的 `desktop_login.json`（权限 `0o600`，覆盖旧文件），返回口令明文。`baton ui` 在远程访问已开启、且要自动打开窗口时，先调它，再打开 `<地址>/?desktop=<口令>`；远程访问关闭时照旧打开不带参数的地址。用了 `--no-open` 时不生成口令，打印一行提示：远程访问已开启，在本机运行 `baton open` 打开 Studio。
   - **`baton open`**：新增子命令，参数 `--port`（默认 7860）和 `--app`。它生成口令并用与 `baton ui` 相同的方式打开 `http://127.0.0.1:<port>/?desktop=<口令>`。用于 Studio 已经在跑、要在本机另开一个浏览器的情况。能写凭据目录就说明是本机的同一个用户。
6. **兑换接口** `POST /api/remote-auth/desktop-login`，请求体 `{"code": "…", "device_label": "…"}`（标签可省）：
   - 只接受 `_is_loopback_direct()` 为真的请求，否则 `403 LOCAL_DESKTOP_ONLY`。它不需要已登录，与 `login` 一样列在免登录的处理函数里。
   - 口令对不上、文件不存在或已过期：`401 INVALID_DESKTOP_CODE`。失败计数与限流沿用配对码的规则（同一来源连续失败 3 次起指数退避，`429 AUTH_RATE_LIMITED`）。
   - 成功：删除口令文件（一次性），签发桌面会话，`Set-Cookie`，返回 `{"authenticated": true, "session": {…, "kind": "desktop"}}`。
   - 远程访问关闭时调用：照常兑换并签发（会话留着，开关打开后立即可用）。
7. **吊销**：`POST /api/remote-auth/revoke` 不带 `session_id` 时只吊销手机会话（`kind` 为 `remote`）并作废未用的配对码；带 `session_id` 时可以吊销任何一个会话，但发请求的这个桌面会话自己不能被吊销，返回 `409 CANNOT_REVOKE_CURRENT_SESSION`。`GET /api/remote-auth/config` 的 `sessions` 每项带 `kind`，并用 `current: true` 标出发请求的那个会话。
8. **关闭远程访问**之后回到第 1 条。已有的桌面会话留在文件里，不删。
9. **前端**：
   - `client.ts`：`init()` 开头检查地址里的 `?desktop=`（查询串和哈希里的都算）。有就立即从地址栏抹掉，再调兑换接口，然后继续原来的流程；兑换失败时照常往下走，由登录页说明。新增 `desktopLogin(code)`。
   - `RemoteLoginView.tsx`：页面是从回环主机名打开的（`127.0.0.1`、`localhost`、`[::1]`）时，在配对码输入框上方多一段「在这台电脑上使用」：说明从 VibeBaton Studio 的启动器重新打开，或在终端运行 `baton open`；口令兑换失败时在这里说明口令已失效。从别的主机名打开时不显示这一段。
   - `RemoteAccessSettings.tsx`：设备列表里桌面会话显示「这台电脑」的标记，当前会话不提供吊销按钮；「全部吊销」的说明改为只吊销手机；开关的说明里加一句：开启后，这台电脑上的其他浏览器要从启动器重新打开。
   - 文案放在 `messages.ts` 的 `guided.remoteAccess` 里，遵守上文第 3 节的全部界面约束。
10. **契约文档**：`docs/guided2/session_contract.md` 同步上面的接口、字段和判断规则，并写明：远程访问没有开启时，自己用隧道或代理把端口暴露出去没有任何保护。

### 必须保证

1. 远程访问开启时，没有桌面会话的请求一律不算桌面，不论对端地址、`Host` 和请求头是什么：不带 Cookie、对端回环、`Host: 127.0.0.1` 的请求访问受保护接口得到 `401 AUTH_REQUIRED`，访问桌面专属接口得到 `403 LOCAL_DESKTOP_ONLY`。
2. 远程访问关闭时行为与本节之前完全相同；涉及这种状态的既有测试不改就通过。
3. 桌面口令只能用一次、120 秒过期，文件里只有它的摘要；`remote_auth.json` 里仍然没有任何明文令牌。
4. 兑换接口不接受带转发标记头或 `Host` 不是回环的请求。
5. 桌面用户不会被锁在外面：打开开关的浏览器不用重新登录；`baton ui` 和 `baton open` 打开的窗口直接进入工作台；发请求的桌面会话不能被自己吊销，「全部吊销」不动桌面会话。
6. 手机配对、登录、吊销、终审开关的行为不变（除了第 7 条写明的两处）。
7. `src/vibebaton/` 只用标准库。

### 只需接受

1. 开启远程访问之后，本机上别的浏览器、清过 Cookie 的浏览器，要从启动器或 `baton open` 重新打开一次。
2. 桌面会话 30 天过期，过期后同样重新打开一次。
3. 本机上以同一用户身份运行的程序可以读到口令文件和凭据，不在防护范围内。
4. 远程访问关闭、却自己把端口转发出去的情况，本节不提供保护。
5. 原始 TCP 转发背后的客户端可以伪造 `X-Forwarded-Proto: https` 来绕过「明文局域网」这一项检查；它仍然需要登录。
6. 涉及「开启远程访问后桌面免登录」的既有测试（`tests/test_web_auth.py`、`tests/test_assistant_remote_boundary.py` 里开启之后仍以桌面身份发请求的用例）要随之修改，改成带上开开关时拿到的 Cookie。这是本节有意的变更。

### 验收

1. 后端新增 `tests/test_desktop_session.py`，覆盖：开关打开时签发并 `Set-Cookie`；开启后不带 Cookie 的回环请求按「必须保证」第 1 条被拒；带桌面 Cookie 的回环请求可以访问桌面专属接口；同一个 Cookie 加上转发标记头后只算远端会话；口令兑换成功一次、第二次失败、过期失败、文件权限与内容；兑换接口对转发请求返回 403；限流；吊销的三种情况；旧格式的会话文件；关闭远程访问后的行为；`baton ui` 在两种状态下打开的地址、`--no-open` 的提示；`baton open` 打开的地址。
2. 前端测试覆盖：`?desktop=` 被抹掉并兑换；兑换失败时进入登录页并显示说明；登录页在回环主机名下显示「在这台电脑上使用」，在别的主机名下不显示；设备列表的桌面标记、当前会话没有吊销按钮。
3. `python scripts/run_tests_parallel.py --keep-going`、`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner` 全部通过。
4. 浏览器走查：在临时端口的实例上打开远程访问，确认当前窗口不掉线；另开一个不带 Cookie 的窗口看到登录页和「在这台电脑上使用」；用口令地址打开直接进入工作台且地址栏里没有口令；手机配对流程照常。
