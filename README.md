<div align="center">

**English** | [简体中文](README.zh-CN.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton (baton) local multi-model coding orchestrator: RFC spec to PlanDAG to isolated worktree agents to mechanical gates and AI review to human sign-off." width="1280" />
</picture>

**VibeBaton (`baton`) is a local orchestrator for multi-model AI coding workflows.**  
You write the spec (an RFC). VibeBaton compiles it into a dependency graph (`PlanDAG`), runs each task in its own Git worktree, enforces path whitelists and deterministic test gates before any AI review, and merges into `main` only after you sign off.

[![Version](https://img.shields.io/github/v/tag/KungerChen/VibeBaton?sort=semver&label=version&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/tags)
[![Tests: 8,891 (3,985 UI + 4,906 Py)](https://img.shields.io/badge/tests-8%2C891%20%283%2C985%20UI%20%2B%204%2C906%20Py%29-0e7490?style=flat-square)](#release-history--development)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ stdlib core](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · macOS · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20macOS%20%C2%B7%20Docker-475569?style=flat-square)](#quickstart)

[Quickstart](#quickstart) · [How It Works](#how-it-works) · [Studio Workbench](#studio-workbench) · [Configuration](#configuration--cli-reference) · [Security](#security--operational-scope) · [Releases](#release-history--development)

</div>

## Quickstart

Requires **Python 3.11+** (zero runtime package dependencies: `dependencies = []`), **Git**, and **Node.js 20+** to build the Studio frontend from source.

1. **Install `baton` and build the Studio UI**
   ```sh
   git clone https://github.com/KungerChen/VibeBaton.git
   cd VibeBaton
   ```
   - **Windows** ([`scripts/install.ps1`](scripts/install.ps1) creates `.venv` and installs into it):
     ```powershell
     .\scripts\install.ps1
     .\.venv\Scripts\Activate.ps1
     ```
   - **Linux / macOS**:
     ```sh
     python -m pip install -e .
     ```
   - **Frontend bundle** (`web/dist`, all platforms):
     ```sh
     npm --prefix web ci && npm --prefix web run build
     ```

2. **Launch Studio** (serves on `127.0.0.1` only)
   ```sh
   baton ui --app
   ```
   The readiness capsule at the top lets you pick your project folder, turn on Git if needed, and scan, install, or sign in to the coding CLIs on this machine. On Windows you can also double-click [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat), or create a Desktop shortcut once with `.\scripts\launch-studio.ps1 -CreateShortcut`.

   No API keys yet? Open **Workflow Lab** (`#/lab`) in the top bar to simulate `happy_path`, `gate_retry`, and `escalate` offline, or replay bundled run cases.

3. **Or run unattended from the CLI** (in your project: a Git repo with at least one commit)
   ```sh
   baton init --repo .      # writes .baton/ config and a starter RFC
   baton doctor --repo .    # checks Git, Python, and local coding CLIs
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status --repo .
   baton report --repo . --run-id <id>
   ```
   Edit `.baton/00_RFC.md` and the providers in `.baton/baton.toml` (see [baton.example.toml](baton.example.toml)) before `baton run`.

> [!NOTE]
> When orchestrating an untrusted repository, generate isolated container configuration first with `baton sandbox init --repo .` — see [docs/SECURITY.md](docs/SECURITY.md).

## How It Works

Each run compiles `.baton/00_RFC.md` into a DAG of milestones and tasks. Tasks run concurrently, each in its own Git worktree under a path guard. Deterministic build, lint, and test commands run before any AI reviewer is called. Finished work waits on `baton/runs/<id>` until you approve the merge into `main`.

```mermaid
flowchart TB
    RFC["RFC<br/>L0 · you"] --> Plan["PlanDAG<br/>L1 planner"]
    RFC -.-> Panel["00_PANEL · optional<br/>3 specialists + synthesizer"] -.-> Plan
    Plan --> WT["One Git worktree per task<br/>L2 / L3 workers · allowed_paths guard"]
    WT --> Gate{{"Mechanical gates<br/>verify_cmd · gate_commands"}}
    Gate -- "fail: self-heal, step-up, retry" --> WT
    Gate -- pass --> Rev{{"AI review<br/>task · milestone"}}
    Rev -- "blocking issue: rework" --> WT
    Rev -- approved --> Run["Squash-merge into baton/runs/id<br/>Auto-Conflict-Resolver on conflict"]
    Run --> Sign{{"READY_FOR_FINAL_GATE<br/>human sign-off"}}
    Sign -- approve --> Main["main"]
    Sign -. "request changes: revision run" .-> RFC
```

| Tier | Role | Responsibility |
| :--- | :--- | :--- |
| `L0` | Human operator + host architect | Owns the RFC and the final merge sign-off. |
| `L1` | Planner and milestone reviewer | Compiles the `PlanDAG` and audits each milestone's outcome. |
| `L2` | Senior implementer and task reviewer | Builds complex modules and micro-reviews individual tasks. |
| `L3` | Parallel workers | Implement routine modules and tests concurrently. |

What goes wrong when several agents share one repository, and what VibeBaton does about it:

| Multi-Agent Risk | VibeBaton Mechanism |
| :--- | :--- |
| **Agents overwrite each other's files** | Every task gets its own `.baton/worktrees/task-*` checkout. After each turn, edits outside `allowed_paths` are detected and reverted automatically. |
| **AI review spent on code that does not build** | With `machine_gate_before_ai_review`, deterministic test and lint commands run first; a non-zero exit sends the task back for repair and no AI reviewer is called. |
| **Rate limits (`429`) stall the run, or spend drifts** | A recoverable `window_cooldown` is told apart from `billing_exhausted`. With no fallback ready, the run sleeps until the parsed `reset_at` (capped by `policies.max_quota_sleep_sec`). Optional hard limits cap calls, minutes, and reported USD cost. |
| **Parallel branches conflict on merge** | Squash merges happen in isolated `_merge_*` worktrees. On conflict, the Auto-Conflict-Resolver runs and the mechanical gates are re-verified before the commit. |
| **Nobody can tell what the run is doing or costing** | Readable CLI call logs stream live (`live-output`), structured telemetry arrives over SSE, runs export as sanitized `.baton-case.json` archives, and cost is tracked from per-provider CLI JSON/JSONL usage and 3-tier HTTP USD pricing. |

## Studio Workbench

<img src="docs/assets/studio-overview.png" alt="VibeBaton Studio Build view: Blueprint, Build and Sign-Off on the left, two tasks running on the task map, and task details with live output on the right." width="100%" />

<p align="center"><em>Build stage (<code>#/run/&lt;id&gt;/build</code>): copper marks stages and links already handed on, blue is running, dashed is still to come. Task details, handoffs and live output are on the right. Captured with demo data; no model was called.</em></p>

### Guided Mode (`1 Blueprint` · `2 Build` · `3 Sign-Off`)

**1 · Blueprint** (`#/blueprint`) — turn an idea into a launch-ready spec.

- Draft requirements in a chat, or paste an existing RFC.
- Open an existing project, or use **New project** to create an empty one with Git and a default configuration.
- Verify repository readiness and credentials through the **Universal CLI Registry** (**9 coding-CLI drivers**: `claude`, `codex`, `dsh`, `gemini`, `opencode`, `aider`, `qwen`, `copilot`, `agy`).
- Confirm the recommended team the first time. Recommendations follow the live model catalog; when a newer model in the same line appears, launch offers it and saved settings stay as they are. Roles you change in **Settings → Workflow** launch with the models you picked; **Restore default** there returns a role to the recommendation.
- Optionally run a read-only, 3-perspective `00_PANEL` consultation first (`baton run --mode panel`, producing `master_spec.md` and `trace.json`).
- Assign models in the 6-cell domain × tier **Task Routing** table, and bind RFC acceptance criteria to verification commands.
- Optionally pause right after planning (`pause_after_plan`) to inspect or override per-node models before execution starts.
- Check the team, limits and **start commit** before launch: which branch and commit the run starts from, and which commits and uncommitted changes it leaves out.

**2 · Build** (`#/run/<id>/build`) — watch the run and steer it.

- Open task and milestone drawers and handoff edges to see prompts, changed files, and receipts.
- Follow sanitized CLI output live, in the drawers and in the **Terminal** dock.
- Override the model of any pending or cooling-down task or milestone, and monitor hard run limits.
- Answer decisions one by one in the **Decision Inbox**, which shows how many downstream tasks each one blocks (`decision_blocking`). It also holds the deterministic **Since you left** briefing, computed from events after your last session cursor.
- Recover a failed or stopped run with **Repair and continue**, and archive runs you no longer need.

**3 · Sign-Off** (`#/run/<id>/signoff`) — review the result and decide whether it lands.

- The page runs **Verdict → Evidence → Changes**: the judgment first, then what supports it.
- Check the **Evidence Matrix** against the RFC acceptance criteria and gate receipts. An unattended run also lists **What happened during the run**.
- Read the **Code changes (Diff)** viewer, sorted by 5 risk tiers; inline multi-line annotations are passed verbatim into revision runs, and unsaved ones can be recovered.
- Approve the merge in the background and watch live gate progress.
- Use the **Lineage Time Machine**: `revert_revision`, `abandon_all`, and a post-merge `undo` that restores the base commit recorded at approval while that merge is still at the branch head. A `baton-backup/<run_id>` tag stays as a manual anchor.

<table><tr>
  <td width="72%" valign="top"><img src="docs/assets/studio-signoff.png" alt="VibeBaton desktop Sign-Off view: the Verdict section lists what is complete and what still needs checking, with tasks, changed files, spend and human interventions, above Request changes and Approve buttons." width="100%" /><br /><sub><strong>Desktop Sign-Off:</strong> The verdict first, then evidence and code changes; the approval bar stays at the bottom and says how many files it merges.</sub></td>
  <td width="28%" valign="top"><img src="docs/assets/studio-mobile.png" alt="VibeBaton Mobile Workbench: run status, target branch and candidate commit, and each gate result." width="100%" /><br /><sub><strong>Mobile Workbench (&lt; 640px):</strong> Progress, merge target, candidate commit and gate results in one column.</sub></td>
</tr></table>

### Unattended Mode & Phase Limits

With **Unattended mode** on, a run normally asks twice: before launch and before merge. In between, the engine retries temporary failures within what you authorized, and when needed adds related tests to a task's scope or extends a gate that timed out. Anything that changes the goal, spends more or widens permissions still stops and waits for you.

- **Phase limits**: calls, model minutes, reported cost and rework attempts each have a warn line and a pause line, recommended from this project's own runs. The first run of a project only warns. A run that reaches a pause line does not resume by itself.
- **Defaults**: on for projects created with **New project**; existing projects are unchanged. Edit it in **Settings → Workflow**, or per launch.

### Review Separation & Cost Lock

- **Review separation** (`[policies] review_separation`): `default` requires a milestone reviewer other than the model whose code was integrated last; `strict` excludes every model that wrote code in scope; `relaxed` allows any reviewer. It is checked at launch and when you change a node's model, then enforced by the engine. It needs two different review models and one executor that are ready; a launch from the command line or MCP says so when the rule cannot apply. When no eligible model is left, the run waits for you: give the review to another model, allow it once, redo the step or stop. You can answer in Studio, on the phone, or with `baton resolve` (`--decision reassign_reviewer --review-model provider:model`). The battle report records one-time waivers.
- **Subscription-only mode** (`[policies] subscription_only`): the run uses only providers confirmed to be subscriptions, and never switches to a pay-as-you-go API when one hits its limit.

### Failure Recovery & Quota Scheduling

- **Repair and continue**: One place to recover a failed or stopped run. It says where the run stopped, what is kept and what comes next; once you confirm, the server executes the plan once and redoes only the affected work. Switching models and manual takeover are under **Advanced options**.

- **[Focused review repair](docs/RFC_STUDIO_WORKBENCH_P32.md)** tracks unresolved findings across rounds, limits changes to approved paths and requires a fresh review of the repaired candidate. At launch you can let the same model use a higher reasoning effort for repairs in this run. This option defaults to off. Already authorized specialist takeovers and fallback models remain available.
- **Read-only failure diagnosis**: When a run fails, an isolated diagnosis runs (preferring a ready model other than the one that just failed), a wide read-only dialog takes follow-up questions, and one concrete next step is highlighted: plain retry, note-guided retry, `allowed_paths` expansion, or a longer gate timeout. A retry can also use a different model once (`retry_model`).
- **Takeover worktree (`takeover-<milestone>`)**: When a run fails after planning, VibeBaton checks out the failing milestone branch so you can fix it and `git commit` locally, then click **Hand back & continue**. Uncommitted edits are protected with `409 WORKTREE_DIRTY`.
- **Quota and environment handling**:
  - Auth checks before launch and mid-run fall back across configured providers, or park the run in `WAITING_HUMAN` without consuming task attempts.
  - On a rate limit (`window_cooldown`) with no fallback ready, the run sleeps until `reset_at` (up to `policies.max_quota_sleep_sec`) and wakes immediately if you switch the node's model. When the limit lasts longer, the run waits for you and names the limited models; approve once it is over and the work goes on.
  - `billing_exhausted` escalates straight to you.
  - A gate command that cannot start is recorded as `environment_error` in the Evidence Matrix, not as a test failure.

### Approval Policy

Choose how often a run stops to ask you: `step_by_step`, `smart_guard`, `final_gate_only`, or custom gates. Set the project default in **Settings → Workflow** (`#/settings/workflow`), override it per launch in **Blueprint**, or switch mid-run in **Build**. An eligible decision can be authorized once for the rest of the run, covering later decisions of the same kind. Merges into `main` always require explicit human approval, and a milestone's deferred scope items link back to the gate receipts of the milestone that closes them.

### Remote Pairing & Mobile Workbench

1. Enable **Settings → Remote control** (`#/settings/remote`).
2. Start Studio on a non-loopback interface with `baton ui --host 0.0.0.0`, or reverse-proxy HTTPS / Tailscale to `127.0.0.1`.
3. On the phone, scan the QR code (an inline SVG generated with the standard library only) and enter the 12-character one-time code.

- **Authentication**: With remote access off, this computer needs no login and every other device is refused. With it on, this computer needs a desktop session too: the browser that turned it on gets one, and `baton open` opens further windows. Remote clients exchange the one-time code for an `HttpOnly; SameSite=Strict` cookie; the server stores only its SHA-256 hash and rate-limits attempts per IP.
- **Transport**: HTTPS tunnels and Tailscale (`100.64.0.0/10`, `.ts.net`) are allowed by default. Plaintext LAN HTTP requires an explicit opt-in on the desktop.
- **Permissions**: Credentials, CLI installation and login, and workspace switching are `LOCAL_DESKTOP_ONLY`. Remote merge approval and rollback (`REMOTE_FINALIZE_DISABLED`) and starting runs (`REMOTE_LAUNCH_DISABLED`) stay off unless enabled on the desktop. Starting runs has its own switch because the acceptance commands of a spec run on this computer; text in a change request is never run as a command.
- **Layout**: Viewports narrower than `640px` get a single-column, 4-card mobile view.

### Studio Assistant, Glossary & Workflow Lab

- **Studio Assistant (`Ctrl+/`)**: Opens from the top bar in a panel you can drag anywhere. It answers questions about the project and its runs from workspace records, over a verified HTTP endpoint or a read-only CLI. It can propose 15 allowlisted operations, including answering open decisions and running **Repair and continue**; each needs a server-generated confirmation card and is checked against workspace and engine-state boundaries. When something is unclear it asks back with options. It can also write a takeover brief for a stopped run, collect project conventions and carry them into the Blueprint, and suggest sign-off annotations. Long conversations can be compacted by hand or automatically. The quota panel in its toolbar shows the 5-hour and weekly windows of subscription CLIs, or local usage when a tool reports none. Project memory and redacted chat exports live under `<repo>/.baton/assistant/` (`memory.json`, `logs/*.jsonl`, gitignored); the persona, custom instructions and the usage totals per model are kept on this computer and cover every project.
- **Tech Glossary, Term Lens & Command Palette**: 220+ bilingual `EN | 中文` engineering and VibeBaton terms, searchable from the Glossary drawer or the **Ctrl+K** palette, with optional inline **Term Lens** highlights (`Alt+T`). Studio routes are declared once in `src/vibebaton/studio_locations.py`.
- **Settings (`#/settings`)**: Nine searchable pages: General, Appearance, Providers, Assistant, Personalization, Workflow, Notifications, Remote control and System. The data folder, the project opened at startup, fonts, custom instructions and reply styles are set here. Drag a role's primary and fallback models to reorder them, see the assistant's usage for any range of dates, and sort or edit model prices.
- **Workflow Lab (`#/lab`)**: Previews 8 built-in presets, validates custom node topologies offline, exports and imports `#recipe=` links, and runs the **Case Replay Player** over sanitized `.baton-case.json` archives (`baton export-case`).

<details>
<summary>Earlier recordings (<code>v1.0.4</code> interface): Case Replay, Liquid Theme Reveal &amp; 4-Layer Redaction</summary>

These GIFs were recorded on the `v1.0.4` Workflow Lab shell; the features remain, the surrounding layout has changed since.

<table><tr>
  <td width="33%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS Case Replay showing Stage 1 tutorial baton particles, gate retries, and synchronized trace." width="100%" /><br /><sub><strong>Case Replay (16 FPS):</strong> <code>.baton-case.json</code> replay with gate retries.</sub></td>
  <td width="33%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS Liquid Theme Reveal across dark and light Workbench themes." width="100%" /><br /><sub><strong>Liquid Theme (16 FPS):</strong> Synchronized light/dark theme transition.</sub></td>
  <td width="33%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS Export Run Case 4-layer redaction checklist." width="100%" /><br /><sub><strong>4-Layer Redaction (16 FPS):</strong> Strips keys, host paths, emails/private IPs, and raw diffs/traces prior to export.</sub></td>
</tr></table>

</details>

## Configuration & CLI Reference

<details>
<summary>Worktree Presets (<code>[worktree]</code>)</summary>

Share large dependency directories (for example `web/node_modules`) with every task worktree through NTFS junctions or symlinks, and copy untracked config templates (for example `.env`) into them. Edit in `.baton/baton.toml` or **Settings → Workflow**:
```toml
[worktree]
shared_dirs = ["web/node_modules"]
copy_files = [".env"]
```
Copied files that the task left unmodified are removed automatically before the task commits. Task runs put the worktree's `src/` first on `PYTHONPATH`, ahead of an editable install in the host `.venv`.

</details>
<details>
<summary>HTTP &amp; CLI Providers (OpenAI-Compatible, Native Anthropic &amp; Fast Speed Tier)</summary>

Configure OpenAI-compatible `/v1/chat/completions` endpoints, or the native Anthropic `api.anthropic.com` `/v1/messages` API (supporting `output_config.effort`, `x-api-key`, OAuth `Bearer`, and streaming SSE), in `.baton/baton.toml`:
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
With only an official DeepSeek key, use `dsh_deepseek` (through DeepSeek Harness); bulk tasks use `opencode_cli` by default. Both are configured in [baton.example.toml](baton.example.toml).

CLI tools whose command template includes `{speed}` (configured in [baton.example.toml](baton.example.toml) for Codex) accept the Studio **Fast** switch (`model@effort+fast`).

</details>
<details>
<summary>3-Tier Pricing, Overnight Alerts, Container Sandbox &amp; Antigravity MCP</summary>

- **API Pricing**: Resolves rates in `custom > official_cache > builtin` order (`baton pricing sync --repo .`, `baton pricing show --repo .`) and aggregates CLI JSON/JSONL + HTTP telemetry.
- **Notifications**: Configure `[notifications]` in `.baton/baton.toml` for Feishu, WeCom, DingTalk, Slack, Discord, generic webhooks, Windows Toast, and terminal bell (`baton notify-test --repo .`). Failure alerts wait for the automatic diagnosis and include its advice. **Do not disturb** hours hold back only what is not urgent; decisions and failures that need you are still sent.
- **Container Sandbox**: `baton sandbox init --repo .` generates Compose and DevContainer setups that mount `/workspace` only, drop Linux capabilities, enforce `no-new-privileges`, and run non-root (`sandbox/docker-compose.yml`).
- **MCP Server**: `baton mcp --repo <path>` exposes 9 tools (`baton_health`, `baton_start`, `baton_status`, `baton_logs`, `baton_resolve`, `baton_control`, `baton_final_package`, `baton_list_presets`, `baton_validate_graph`); a config template is in [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json).

</details>
<details>
<summary>Studio HTTP API Used by the Features Above</summary>

| Endpoint | Purpose |
| :--- | :--- |
| `GET/PUT /api/scene-mode` | Read or save the 6-cell domain × tier Task Routing table. |
| `GET /api/runs/{id}/live-output` | Stream sanitized CLI output for a running task or milestone. |
| `GET/PUT /api/runs/{id}/node-models` | Read or override per-node models (pending or cooling-down nodes). |
| `GET /api/inbox-briefing` | The Decision Inbox and the **Since you left** briefing, computed from events after the session cursor. |
| `GET/POST /api/runs/{id}/recovery` | Read the recovery plan, or execute it once (**Repair and continue**). |
| `PUT /api/config/unattended` · `PUT /api/config/review-separation` | Save the project defaults for unattended mode and review separation. |
| `GET /api/workspace/launch-base` | The start commit of the next launch and how many uncommitted changes it leaves out. |
| `GET /api/runs/{id}/diff` | The risk-sorted Sign-Off diff. |
| `GET /api/runs/{id}/approval` | Progress of a background merge approval (started with `background: true`, answered with `202`). |
| `POST /api/runs/{id}/retry` | Retry a failed run, optionally with a one-shot `retry_model`. |
| `GET/POST /api/runs/{id}/handoff` | Inspect a takeover worktree and hand it back (`409 WORKTREE_DIRTY` on uncommitted edits). |
| `GET/PUT /api/workspace/worktree-presets` | Read or save the `[worktree]` presets. |

</details>

## Security & Operational Scope

- **Direct local billing & credentials**: CLI tools and HTTP endpoints authenticate with your own local accounts and API keys, with no third-party proxy in between. Studio masks credential values in snapshots and responses.
- **Path guard is not a sandbox**: The worktree path guard audits edits after each turn and reverts out-of-scope ones; it does not confine host processes at the kernel level. Run host-mode workflows on trusted repositories, and use `baton sandbox init` for untrusted code.
- **Best fit**: Multi-file feature implementation, refactoring, and test expansion in projects that have explicit build, lint, or test commands.
- **Explicit main-branch boundary**: A run merges its milestones into `baton/runs/<id>` (`READY_FOR_FINAL_GATE`) and modifies `main` only upon explicit sign-off. Legacy runs without a recorded `start_sha` continue using `[daemon] dev_branch`.

## Release History & Development

Releases **`v0.2.0` through `v1.2.0`** and Studio Workbench Phases 1–23 were built by self-hosting: VibeBaton ran on its own repository. Phases 24–29 were built with a host-architect workflow instead, and **`v1.3.0`** ships Phases 1–29 together. Self-hosting remains a product capability (`baton promote-seed --dest <dir>`). Most of **`v1.4.0`** was again built by self-hosting. **`v1.4.1`** fixes what a review of the whole project found right after it. See the [CHANGELOG](CHANGELOG.md) for details.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="Fourteen tagged releases from v0.1-seed stdlib core on Nov 21 through v1.4.1 unattended mode and run recovery on Dec 25, 2026." width="1280" />
</picture>

<details>
<summary>All 14 Tagged Releases (<code>v0.1-seed</code> → <code>v1.4.1</code>)</summary>

| Tag | Date | Highlights |
| :--- | :--- | :--- |
| [`v0.1-seed`](https://github.com/KungerChen/VibeBaton/tree/v0.1-seed) | 2026-11-21 | Zero-dependency Python 3.11+ stdlib core, SQLite WAL state machine, MCP server, and `baton promote-seed`. |
| [`v0.2.0`](https://github.com/KungerChen/VibeBaton/tree/v0.2.0) | 2026-11-21 | Node-graph engine (`graph_schema.py`, `graph_engine.py`, 4 presets) built in 107m (`3/3` milestones, `9/9` tasks, `63` tests). |
| [`v0.3.0`](https://github.com/KungerChen/VibeBaton/tree/v0.3.0) | 2026-11-21 | Stdlib HTTP/SSE server and React 19 Studio (`141` UI + `106` Python = `247` tests). |
| [`v0.9.0-beta`](https://github.com/KungerChen/VibeBaton/tree/v0.9.0-beta) | 2026-11-22 | Recipe Plaza, Smart Allocation, Launch Gate, Live Sync, bilingual Battle Reports, and `benchmarks/`. |
| [`v1.0.0`](https://github.com/KungerChen/VibeBaton/tree/v1.0.0) | 2026-11-22 | Native HTTP providers, token/USD billing, Auto-Conflict-Resolver, `sandbox init`, and [`scripts/install.ps1`](scripts/install.ps1). |
| [`v1.0.1`](https://github.com/KungerChen/VibeBaton/tree/v1.0.1) | 2026-11-22 | Resizable split panes, 1s live clocks, 7-step Spotlight Tour, and Mermaid/SVG architecture guides. |
| [`v1.0.2`](https://github.com/KungerChen/VibeBaton/tree/v1.0.2) | 2026-11-22 | Overnight webhook/Toast alerts and 6-state Studio `AttentionBanner`. |
| [`v1.0.3`](https://github.com/KungerChen/VibeBaton/tree/v1.0.3) | 2026-11-22 | 3-tier API pricing (`custom > official_cache > builtin`), CLI JSON/JSONL usage billing, and unified DSH branding. |
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-23 | `baton export-case`, 4-layer redaction `.baton-case.json` bundles, and Universal Case Replay Player. |
| [`v1.1.0`](https://github.com/KungerChen/VibeBaton/tree/v1.1.0) | 2026-11-24 | Multi-Specialist `00_PANEL` consultation mode, `trace.json`, and `specialist_panel` preset. |
| [`v1.2.0`](https://github.com/KungerChen/VibeBaton/tree/v1.2.0) | 2026-11-24 | Guided Mode workbench loop, Universal CLI Registry, and 220+ term bilingual Glossary. |
| [`v1.3.0`](https://github.com/KungerChen/VibeBaton/tree/v1.3.0) | 2026-12-12 | Studio Workbench Phases 1–29: Studio Assistant, risk-sorted Diff & annotations, node overrides, live output & blocking counts, `[worktree]` presets, quota sleep-until-reset, and QR mobile sign-off. |
| [`v1.4.0`](https://github.com/KungerChen/VibeBaton/tree/v1.4.0) | 2026-12-23 | Unattended mode with phase limits, Repair and continue, review separation and subscription-only mode, teams that follow the model catalog, nine-page Settings, and three-part Sign-Off. |
| [`v1.4.1`](https://github.com/KungerChen/VibeBaton/tree/v1.4.1) | 2026-12-25 | Fixes for ignored build outputs and runs that got stuck, review separation on every way to launch, models chosen in Settings, complete call costs, and a switch for starting runs from a phone. |

</details>

### Running the Tests

```sh
python -I -B -X utf8 scripts/run_wsl_regression.py --standalone
npm --prefix web ci && npm --prefix web test
```

The first command runs the whole Python suite on the committed `HEAD`. On Windows it uses WSL2 when available (about 3 minutes) and otherwise falls back to native workers (about 9 minutes with `git.exe` excluded from Defender); on Linux it takes about 4 minutes. While working on a change, run only the modules it touches, for example `python scripts/run_tests_parallel.py test_gates`. A module that fails under parallel load is rechecked on its own automatically and reported as flaky if it then passes.

[Tags](https://github.com/KungerChen/VibeBaton/tags) · [GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [CHANGELOG](CHANGELOG.md) · [v1.0 Launch Notes](docs/RELEASE_NOTES_v1.0.md) · [Tutorial](docs/TUTORIAL.md) · [Roadmap](docs/ROADMAP.md) · [Security](docs/SECURITY.md) · [MIT License](LICENSE)
