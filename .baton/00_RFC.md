# VibeBaton Studio Workbench, Phase 29.1: 桌面会话（远程访问开启后凭本机凭证认桌面）

- **状态**：已完成（2026-12-13 终审通过并合入本地 `main`，未推送，原因见 LOG `20261213-042112-p29-1-final-review`）。立项于 2026-12-12，用户批准方案并要求用 VibeBaton 自举运行施工。施工中自行拍板、待用户复核的决策列在文末。Phase 29 的 RFC 归档为 [docs/RFC_STUDIO_WORKBENCH_P29.md](../docs/RFC_STUDIO_WORKBENCH_P29.md)；本文原是它末尾的「补充规范：桌面会话」一节，这里整理成独立规范，规则没有变。
- **来源**：`docs/UPCOMING_PHASES_PLAN.md` 1.1 第 10 条第一项；2026-12-12 助手接口安全修复的独立审查。
- **代码事实**：按 `main`（`dc91765`）核对。实现与审查以符号名为准。
- **施工方式**：自举。由 VibeBaton 运行完成规划、实现、门禁与评审；宿主会话（Fable 5.2 High）做终审。发车后运行期间不往 `main` 提交。
- **本期改写了 Phase 29 的一条保证**：原先「已开启外网后桌面仍保持零登录」，改为下文「必须保证」第 5 条的范围。用户已批准。

## 动机

Phase 29 靠三个条件认本机桌面：对端地址是回环、`Host` 是回环主机名、没有转发标记头。后两个由发请求的一方填写。只要本机上有东西把外面的流量转到 Studio 的端口，对端地址就是回环：不加转发头的反向代理（nginx 的默认配置）三个条件全满足；按原始 TCP 转发的隧道（frp 或 ngrok 的 TCP 模式、`ssh -R`、Windows 端口转发），对方把 `Host` 写成 `127.0.0.1` 也全满足。被当成桌面的请求不用登录，还能配对新设备、改凭据、批准终审。

## Goals

1. **远程访问开启后，桌面身份凭本机才能拿到的会话，不再凭网络位置**：没有桌面会话的请求一律不算桌面，不论对端地址、`Host` 和请求头是什么。
2. **远程访问关闭时一切不变**。
3. **桌面用户不被锁在外面**：打开开关的浏览器无感；从启动器和 `baton open` 打开的窗口直接进入工作台；别的本机浏览器在登录页看到明确的做法。
4. **手机配对与远端会话的行为不变**（除下文写明的吊销规则）。

## Constraints

本期只改远程访问的认证判断、启动器打开窗口的地址和对应的界面说明。不改引擎调度，不改表结构，不动 Phase 29 的其他行为。`src/vibebaton/` 只用 Python 标准库。

### 1. 会话、判断与接口（`src/vibebaton/web_auth.py`、`src/vibebaton/web_server.py`）

1. **远程访问关闭时，一切按 Phase 29 的现状不变**。`_is_trusted_local_request()` 的判断、`VIBEBATON_ALLOW_REMOTE` 的行为、既有测试都不动。
2. **远程访问开启时，桌面身份只认桌面会话**。把现在的三个条件改名为 `_is_loopback_direct()`。`_is_trusted_local_request()` 变为：`_is_loopback_direct()` 为真，并且（远程访问关闭，或请求带着一个有效的、类型为桌面的会话 Cookie）。所有现有的调用点（免登录、桌面专属接口、远端终审与回退的限制、健康检查与会话接口里的 `is_remote`、助手卡片）都通过这个函数判断，不各自改。
3. **桌面会话**与手机会话存在同一份 `remote_auth.json` 里，用同一个 Cookie（`vb_remote_session`），多一个字段 `kind`：`"desktop"` 或 `"remote"`（旧文件里没有这个字段的都算 `"remote"`）。桌面会话的编号以 `dsk-` 开头，默认标签为 `This computer`。它只在 `_is_loopback_direct()` 为真的请求上算桌面；出现在别的请求上时只算一个已登录的远端会话。有效期和手机会话相同。
4. **传输检查**：`_transport_allowed()` 对 `_is_loopback_direct()` 为真的请求放行（否则本机浏览器在登录前连登录页都拿不到）。经转发、`Host` 不是回环的请求仍按原规则判断。
5. **兑换接口** `POST /api/remote-auth/desktop-login`，请求体 `{"code": "…", "device_label": "…"}`（标签可省）：
   - 只接受 `_is_loopback_direct()` 为真的请求，否则 `403 LOCAL_DESKTOP_ONLY`。它不需要已登录，与 `login` 一样列在免登录的处理函数里。
   - 口令对不上、文件不存在或已过期：`401 INVALID_DESKTOP_CODE`。失败计数与限流沿用配对码的规则（同一来源连续失败 3 次起指数退避，`429 AUTH_RATE_LIMITED`）。
   - 成功：删除口令文件（一次性），签发桌面会话，`Set-Cookie`，返回 `{"authenticated": true, "session": {…, "kind": "desktop"}}`。
   - 远程访问关闭时调用：照常兑换并签发（会话留着，开关打开后立即可用）。
6. **吊销**：`POST /api/remote-auth/revoke` 不带 `session_id` 时只吊销手机会话（`kind` 为 `remote`）并作废未用的配对码；带 `session_id` 时可以吊销任何一个会话，但发请求的这个桌面会话自己不能被吊销，返回 `409 CANNOT_REVOKE_CURRENT_SESSION`。`GET /api/remote-auth/config` 的 `sessions` 每项带 `kind`，并用 `current: true` 标出发请求的那个会话。
7. **关闭远程访问**之后回到第 1 条。已有的桌面会话留在文件里，不删。

打开开关时签发桌面会话：`PUT /api/remote-auth/config` 把 `enabled` 从假改成真、并且这次请求当时算桌面（开关还没开，按第 1 条判断）时，服务端在同一个响应里签发桌面会话并 `Set-Cookie`。开开关的浏览器之后无感。

### 2. 启动器（`src/vibebaton/cli.py`、`src/vibebaton/web_auth.py`）

- 新增 `web_auth.issue_desktop_code(credentials_path)`：生成一个一次性口令，把它的 SHA-256 和 120 秒后的过期时间写进凭据目录下的 `desktop_login.json`（权限 `0o600`，覆盖旧文件），返回口令明文。
- `baton ui` 在远程访问已开启、且要自动打开窗口时，先调它，再打开 `<地址>/?desktop=<口令>`；远程访问关闭时照旧打开不带参数的地址。用了 `--no-open` 时不生成口令，打印一行提示：远程访问已开启，在本机运行 `baton open` 打开 Studio。
- 新增子命令 `baton open`，参数 `--port`（默认 7860）和 `--app`。它生成口令并用与 `baton ui` 相同的方式（`desktop_app.launch_studio_window`）打开 `http://127.0.0.1:<port>/?desktop=<口令>`。用于 Studio 已经在跑、要在本机另开一个浏览器的情况。能写凭据目录就说明是本机的同一个用户。
- 主工作区里 `cmd_ui` 附近有别的会话尚未提交的改动。对 `cmd_ui` 的修改要压到最小：打开的地址放到一个辅助函数里算，`cmd_ui` 里只改传给 `launch_studio_window` 的那个参数，不重排、不改格式。
- 新增的进程启动必须带 `creationflags` 或 `**options`（`tests/test_no_console_window.py`）；打开窗口复用 `launch_studio_window`，不另起进程。测试里不打开真实的浏览器，注入打开函数。

### 3. 前端（`web/src/`）

- `client.ts`：`init()` 开头检查地址里的 `?desktop=`（查询串和哈希里的都算）。有就立即从地址栏抹掉，再调兑换接口，然后继续原来的流程；兑换失败时照常往下走，由登录页说明。新增 `desktopLogin(code)`。
- `RemoteLoginView.tsx`：页面是从回环主机名打开的（`127.0.0.1`、`localhost`、`[::1]`）时，在配对码输入框上方多一段「在这台电脑上使用」：说明从 VibeBaton Studio 的启动器重新打开，或在终端运行 `baton open`；口令兑换失败时在这里说明口令已失效。从别的主机名打开时不显示这一段。
- `RemoteAccessSettings.tsx`：设备列表里桌面会话显示「这台电脑」的标记，当前会话不提供吊销按钮；「全部吊销」的说明改为只吊销手机；开关的说明里加一句：开启后，这台电脑上的其他浏览器要从启动器重新打开。
- 文案放在 `messages.ts` 的 `guided.remoteAccess` 里，遵守 Phase 29 规范里的界面约束：英文纯 ASCII、中文含汉字、不用 `--status-passed*` 与 `--status-waiting*`、不用原始十六进制颜色、不用 emoji、不改 `guided.m3` 的顶层键。

### 4. 契约文档

`docs/guided2/session_contract.md` 同步上面的接口、字段和判断规则，并写明：远程访问没有开启时，自己用隧道或代理把端口暴露出去没有任何保护。

### 5. 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. 远程访问开启时，没有桌面会话的请求一律不算桌面，不论对端地址、`Host` 和请求头是什么：不带 Cookie、对端回环、`Host: 127.0.0.1` 的请求访问受保护接口得到 `401 AUTH_REQUIRED`，访问桌面专属接口得到 `403 LOCAL_DESKTOP_ONLY`。
2. 远程访问关闭时行为与本期之前完全相同；涉及这种状态的既有测试不改就通过。
3. 桌面口令只能用一次、120 秒过期，文件里只有它的摘要；`remote_auth.json` 里仍然没有任何明文令牌。
4. 兑换接口不接受带转发标记头或 `Host` 不是回环的请求。
5. 桌面用户不会被锁在外面：打开开关的浏览器不用重新登录；`baton ui` 和 `baton open` 打开的窗口直接进入工作台；发请求的桌面会话不能被自己吊销，「全部吊销」不动桌面会话。
6. 手机配对、登录、吊销、终审开关的行为不变（除了吊销规则写明的两处）。
7. `src/vibebaton/` 只用标准库。

**只需接受（不算缺陷）**：

1. 开启远程访问之后，本机上别的浏览器、清过 Cookie 的浏览器，要从启动器或 `baton open` 重新打开一次。
2. 桌面会话 30 天过期，过期后同样重新打开一次。
3. 本机上以同一用户身份运行的程序可以读到口令文件和凭据，不在防护范围内。
4. 远程访问关闭、却自己把端口转发出去的情况，本期不提供保护。
5. 原始 TCP 转发背后的客户端可以伪造 `X-Forwarded-Proto: https` 来绕过「明文局域网」这一项检查；它仍然需要登录。
6. 涉及「开启远程访问后桌面免登录」的既有测试（`tests/test_web_auth.py`、`tests/test_assistant_remote_boundary.py` 里开启之后仍以桌面身份发请求的用例）要随之修改，改成带上开开关时拿到的 Cookie。这是本期有意的变更。

## Milestones

### M1: 桌面会话、判断与接口（后端）

- **范围**：修改 `src/vibebaton/web_auth.py`、`src/vibebaton/web_server.py`、`docs/guided2/session_contract.md`；新增 `tests/test_desktop_session.py`；按「只需接受」第 6 条修改 `tests/test_web_auth.py`、`tests/test_assistant_remote_boundary.py` 里受影响的用例。
- **交付**：会话类型与签发；口令的签发与兑换；`_is_loopback_direct()` 与新的 `_is_trusted_local_request()`；传输检查；打开开关时签发；兑换接口；吊销规则；配置快照里的 `kind` 与 `current`。
- **验证**：`python scripts/run_tests_parallel.py test_desktop_session test_web_auth test_assistant_remote_boundary test_wave1_web_domain_security test_web_server test_stdlib_only test_no_console_window test_assistant_cards_api`

### M2: 启动器与 `baton open`

- **范围**：修改 `src/vibebaton/cli.py`；在 `tests/test_desktop_session.py` 或新的测试文件里补用例。
- **交付**：`baton ui` 在两种状态下打开的地址与 `--no-open` 的提示；`baton open` 子命令。
- **验证**：`python scripts/run_tests_parallel.py test_desktop_session test_desktop_app test_no_console_window test_stdlib_only test_cli_run_lineage`

### M3: 登录页、设置页与口令兑换（前端）

- **范围**：修改 `web/src/api/client.ts`、`web/src/components/guided/RemoteLoginView.tsx`、`web/src/components/settings/RemoteAccessSettings.tsx`、`web/src/i18n/messages.ts`（只动 `guided.remoteAccess`），以及各自的测试文件（只新增用例）。
- **交付**：`?desktop=` 的抹除与兑换；登录页的「在这台电脑上使用」；设备列表的桌面标记、当前会话不可吊销、「全部吊销」的说明；开关说明里新增的一句。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`

## Verification & Acceptance Criteria

1. 后端新增 `tests/test_desktop_session.py`，覆盖：开关打开时签发并 `Set-Cookie`；开启后不带 Cookie 的回环请求按「必须保证」第 1 条被拒；带桌面 Cookie 的回环请求可以访问桌面专属接口；同一个 Cookie 加上转发标记头后只算远端会话；口令兑换成功一次、第二次失败、过期失败、文件权限与内容；兑换接口对转发请求返回 403；限流；吊销的三种情况；旧格式的会话文件；关闭远程访问后的行为；`baton ui` 在两种状态下打开的地址、`--no-open` 的提示；`baton open` 打开的地址。
2. 前端测试覆盖：`?desktop=` 被抹掉并兑换；兑换失败时进入登录页并显示说明；登录页在回环主机名下显示「在这台电脑上使用」，在别的主机名下不显示；设备列表的桌面标记、当前会话没有吊销按钮。
3. 浏览器走查（终审时由宿主做）：在临时端口的实例上打开远程访问，确认当前窗口不掉线；另开一个不带 Cookie 的窗口看到登录页和「在这台电脑上使用」；用口令地址打开直接进入工作台且地址栏里没有口令；手机配对流程照常。

全量门禁：

```bash
python scripts/run_tests_parallel.py --keep-going
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

Python 全量在干净的工作树里跑。

## 施工中自行拍板的决策（待用户复核）

规范没有写到、或与规范字面有出入的地方，宿主会话按推荐值定了下来。实现与测试都已按这些决定落地，契约文档 `docs/guided2/session_contract.md` 已同步。

1. **正确的桌面口令不受退避限制**。规范写「失败计数与限流沿用配对码的规则」。照字面做，本机转发背后的人只要持续提交错码，就能让 `baton ui` 打开的窗口一直进不去。改为先验口令：正确且未过期的口令总是成功，错误口令照常计数和限流。口令有 192 位随机数。
2. **桌面会话不能退出登录**。`POST /api/remote-auth/logout` 对桌面会话返回 `409 CANNOT_REVOKE_CURRENT_SESSION`，按「必须保证」第 5 条的字面执行。手机照常退出。
3. **同一浏览器再次获得桌面会话时替换旧会话**（兑换口令、打开开关两条路径都是）。否则每次从启动器打开都多一条，30 天内攒出几十条。前端不再上传设备名，默认名是 `This computer`，界面只显示本地化的标记。
4. **写盘失败的处理分两类**。必须成功的写入（开关、签发、吊销、兑换）全有或全无：失败时内存和磁盘都不变，返回 500，重试得到本该有的结果。顺带的维护写入（刷新最后访问时间、清理过期会话）失败不报错、不改变请求结果。
5. **凭据文件存在但读不出或不是对象时，Studio 拒绝启动**并说明恢复办法，不再按「远程访问关闭」启动。按关闭启动等于悄悄降级，下一次写盘还会清掉已配对的设备。文件里个别记录损坏仍然只跳过那一条。
6. **分块请求体没有 `Content-Length` 时返回 `411 LENGTH_REQUIRED`**。原先被读成空内容，定向吊销会变成全部吊销。改的是所有接口共用的读取函数；`_post_run_retry` 绕过了共用函数，行为没变。
7. **令牌没命中且凭据文件有变化时重读一次会话**，只增不删、不改开关。用于同一台机器上多个 Studio 共用凭据目录的情况。多个实例互相覆盖写入是 Phase 29 就有的行为，记为已知限制。
8. **绑定到具体的局域网地址（不是 `0.0.0.0`）时不提供桌面入口**：不生成口令，提示改用 `--host 0.0.0.0`。这种绑定下 `baton open` 连不上，Phase 29 时它也不算桌面。
9. **`baton open` 先探测端口**：没有 Studio 在监听时报错并以 1 退出，不生成口令也不开浏览器；写不了口令文件时以 2 退出。
10. **访问日志按参数名脱敏** `desktop` 和 `pair` 两个一次性口令。
11. **运行的修复轮给 `tests/test_assistant_cards_api.py` 的 6 条既有用例打桩避开 Git 进程**，另补一条覆盖 Git 路径的用例。这超出了本期范围。保留的原因是这个模块在高负载下原本就偶发超时，还原后里程碑门禁通不过；超时与本期改动是否有关没有单独验证。
12. **没有做的**：手机窄屏布局里对桌面会话隐藏「退出登录」（那里拿不到会话类型，经本机反向代理且窄屏才会碰到）；并发兑换同一口令时落败的请求计入失败次数；口令文件锁被别的句柄占住时，这一次兑换要等约 9 秒才返回 500。
