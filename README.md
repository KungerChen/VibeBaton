<div align="center">

**English** | [简体中文](README.zh-CN.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton (baton) local multi-model coding orchestrator: RFC spec to PlanDAG to isolated worktree agents to mechanical gates and AI review to human sign-off." width="1280" />
</picture>

**VibeBaton (`baton`) is a local orchestrator for multi-model AI coding workflows.**  
Compile an RFC into a dependency graph (`PlanDAG`), isolate parallel coding tasks in Git worktrees, enforce path whitelists and deterministic test gates before AI review, and merge into `main` only after human sign-off.

[![Release](https://img.shields.io/github/v/release/KungerChen/VibeBaton?display_name=tag&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/releases)
[![Tests: 5,868 (2,792 UI + 3,076 Py)](https://img.shields.io/badge/tests-5%2C868%20%282%2C792%20UI%20%2B%203%2C076%20Py%29-0e7490?style=flat-square)](#release-history--development)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ stdlib core](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · macOS · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20macOS%20%C2%B7%20Docker-475569?style=flat-square)](#quickstart)

[Quickstart](#quickstart) · [Architecture](#architecture) · [Studio Workbench](#studio-workbench) · [Configuration](#configuration--cli-reference) · [Security](#security--operational-scope)

</div>

## Quickstart

Requires **Python 3.11+** (zero runtime package dependencies: `dependencies = []`), **Git**, and **Node.js 20+** when building the Studio frontend from source.

1. **Install `baton` and build the Studio UI**
   - **Windows** ([`scripts/install.ps1`](scripts/install.ps1)):
     ```powershell
     .\scripts\install.ps1
     .\.venv\Scripts\Activate.ps1
     ```
   - **Linux / macOS**:
     ```sh
     python -m pip install -e .
     ```
   - **Frontend bundle** (`web/dist`):
     ```sh
     npm --prefix web ci && npm --prefix web run build
     ```

2. **Initialize workspace and launch Studio (`127.0.0.1`)**
   ```sh
   baton init --repo . && baton doctor --repo .
   baton ui --app
   ```
   On Windows you can also double-click [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat), or create a Desktop shortcut once with `.\scripts\launch-studio.ps1 -CreateShortcut`. For a key-free preview, open **Workflow Lab** (`#/lab`) in the top bar to simulate `happy_path`, `gate_retry`, and `escalate` offline or replay bundled run cases.

3. **Launch unattended CLI execution** (in a committed Git repo with configured providers)
   ```sh
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status && baton report --repo . --run-id <id>
   ```

> [!NOTE]
> When orchestrating an untrusted repository, generate isolated container configuration first with `baton sandbox init --repo .` — see [docs/SECURITY.md](docs/SECURITY.md).

## Architecture

Each run compiles `.baton/00_RFC.md` into a milestone and task DAG, executes tasks concurrently in per-task Git worktrees under strict path guards, runs deterministic build/lint/test commands prior to AI review, and parks completed work on `baton/runs/<id>` until explicit approval merges it into `main`.

```mermaid
flowchart LR
    L0["L0 Human · RFC"] --> P{"Optional 00_PANEL<br/>(3 Specialists + Synthesizer)"}
    P --> L1["L1 Planner · PlanDAG"]
    L1 --> WT["Isolated Task Worktrees<br/>(allowed_paths Guard)"]
    WT --> Gate["Mechanical Gates<br/>(verify_cmd & gate_commands)"]
    Gate -->|Fail| Repair["Self-Heal / Step-Up / Retry"]
    Repair -.-> WT
    Gate -->|Pass| Rev["Task & Milestone Review<br/>(Blocking-Only Rework)"]
    Rev -->|Approved| Merge["Squash to baton/runs/id<br/>(Auto-Conflict-Resolver)"]
    Merge --> SignOff["READY_FOR_FINAL_GATE<br/>Human Sign-Off -> main"]
```

- **Role tiers**: `L0` (human operator + host architect) owns the RFC and final merge sign-off; `L1` plans the `PlanDAG` and audits milestone outcomes; `L2` handles complex modules and task micro-review; `L3` runs parallel routine implementation and test tasks.

| Multi-Agent Risk | VibeBaton Mechanism |
| :--- | :--- |
| **Concurrent file clobbering** | Per-task `.baton/worktrees/task-*` checkouts with post-turn `allowed_paths` audit and automatic revert of out-of-scope edits. |
| **AI review on uncompilable code** | `machine_gate_before_ai_review` executes deterministic test and lint commands before dispatching AI reviewers; exit `!= 0` keeps review out of the loop. |
| **Rate-limit stalls (`429`) & spend drift** | Separates recoverable `window_cooldown` (parsing `reset_at` to sleep up to `policies.max_quota_sleep_sec` when no fallback is ready) from `billing_exhausted`, alongside optional hard limits on calls, minutes, and reported USD cost. |
| **Parallel branch merge conflicts** | Isolates squash merges inside `_merge_*` worktrees; on conflict, invokes Auto-Conflict-Resolver and re-verifies mechanical gates before committing. |
| **Opaque execution state** | Streams readable CLI call logs (`live-output`), emits structured SSE telemetry, exports sanitized `.baton-case.json` archives, and tracks per-provider CLI JSON/JSONL and 3-tier HTTP USD billing. |

## Studio Workbench

<img src="docs/assets/studio-overview.png" alt="VibeBaton v1.3.0 Studio Build view showing Blueprint/Build/Sign-Off navigation, live PlanDAG graph, and task detail drawer with streaming CLI output." width="100%" />

<p align="center"><em><code>v1.3.0</code> Build stage (<code>#/run/&lt;id&gt;/build</code>): 3-stage navigation, top readiness capsule, interactive task DAG, live streaming output drawer, and bottom event strip.</em></p>

### Guided Mode (`1 Blueprint` · `2 Build` · `3 Sign-Off`)

- **Blueprint (`#/blueprint`)**: Draft requirements interactively or paste an existing RFC, verify repository readiness and credentials via the **Universal CLI Registry** (**9 coding-CLI drivers**: `claude`, `codex`, `dsh`, `gemini`, `opencode`, `aider`, `qwen`, `copilot`, `agy`), optionally enable a 3-perspective read-only `00_PANEL` consultation (`baton run --mode panel`, producing `master_spec.md` and `trace.json`), assign the 6-cell domain × tier **Task Routing** table (`GET/PUT /api/scene-mode`), bind RFC acceptance criteria to verification commands, and optionally pause right after planning (`pause_after_plan`) to inspect or override per-node models before execution starts.
- **Build (`#/run/<id>/build`)**: Inspect task/milestone drawers and handoff edges, stream sanitized CLI logs (`GET /api/runs/{id}/live-output`) in drawers and the **Terminal** dock, override pending or cooling-down task/milestone models (`GET/PUT /api/runs/{id}/node-models`), monitor hard run limits, triage blocked downstream tasks in the **Decision Inbox** (`decision_blocking`), and review deterministic **Since you left** briefings (`GET /api/briefing`) computed from events after your last session cursor.
- **Sign-Off (`#/run/<id>/signoff`)**: Inspect the 5-tier risk-sorted **Code changes (Diff)** viewer (`GET /api/runs/{id}/diff`) with inline multi-line review annotations passed verbatim into revision runs, verify the **Evidence Matrix**, approve merges asynchronously with live gate progress (`background: true`, `202` + `GET /api/runs/{id}/approval`), or use the **Lineage Time Machine** (`revert_revision`, `abandon_all`, and post-merge `undo` which restores the base commit recorded at approval while that merge remains at the branch head, alongside the `baton-backup/<run_id>` manual anchor).

<table><tr>
  <td width="72%" valign="top"><img src="docs/assets/studio-signoff.png" alt="VibeBaton v1.3.0 desktop Sign-Off view showing risk-sorted unified diff, task attribution badge, and Finalize controls." width="100%" /><br /><sub><strong>Desktop Sign-Off:</strong> Risk-sorted diff viewer, task attribution badge, mechanical gate summary, and merge approval.</sub></td>
  <td width="28%" valign="top"><img src="docs/assets/studio-mobile.png" alt="VibeBaton v1.3.0 single-column Mobile Workbench at 390px showing live progress, gate badges, and expanded single-column diff." width="100%" /><br /><sub><strong>Mobile Workbench (&lt; 640px):</strong> Single-column progress tail, gate pills, and expandable code diff.</sub></td>
</tr></table>

### Failure Recovery & Quota Scheduling

- **Read-only Failure Diagnosis**: On failure, runs an isolated diagnosis (preferring a different ready model), opens a wide read-only follow-up Q&A dialog, and highlights one concrete next step — plain retry, note-guided retry, `allowed_paths` expansion, or gate timeout extension (`POST /api/runs/{id}/retry` also supports one-shot `retry_model`).
- **Takeover Worktree (`takeover-<milestone>`)**: When a run stops after planning, checks out the failing milestone branch so you can fix and `git commit` locally, then **Hand back & continue** (`GET/POST /api/runs/{id}/handoff`, guarding dirty edits with `409 WORKTREE_DIRTY`).
- **Quota & Environment Handling**: Pre-launch and mid-run auth checks fall back across configured providers or park in `WAITING_HUMAN` without consuming task attempts. Rate-limit `window_cooldown` waits sleep until `reset_at` (up to `policies.max_quota_sleep_sec`, waking immediately if you switch node models); `billing_exhausted` escalates straight to human action; gate startup failures record `environment_error` cleanly in the Evidence Matrix.

### Approval Policy

Configure project defaults (`step_by_step`, `smart_guard`, `final_gate_only`, or custom gates) in **Settings → Project** (`#/settings/project`), override per launch in **Blueprint**, or switch policies mid-run in **Build**. Eligible decisions support in-run authorization for the same kind, while merges into `main` remain explicitly human-approved and milestone scope deferrals link back to their closing milestone gate receipts.

### Remote Pairing & Mobile Workbench

Enable **Settings → This device → Remote & Mobile Access** and start Studio on non-loopback interfaces with `baton ui --host 0.0.0.0` (or reverse-proxy HTTPS / Tailscale to `127.0.0.1`). Local loopback keeps zero-auth access; remote clients authenticate via a pure-stdlib inline QR SVG + 12-character one-time code exchanging an `HttpOnly; SameSite=Strict` cookie (SHA-256 stored, IP rate-limited). HTTPS tunnels and Tailscale (`100.64.0.0/10`, `.ts.net`) are allowed by default while plaintext LAN HTTP requires explicit opt-in; credentials, CLI installation/login, and workspace switching remain `LOCAL_DESKTOP_ONLY`, and remote merge approval/rollback stay guarded (`REMOTE_FINALIZE_DISABLED`) unless enabled on Desktop. Narrow viewports (`< 640px`) render a single-column 4-card mobile view.

### Studio Assistant, Glossary & Workflow Lab

- **Studio Assistant (`Ctrl+/`)**: Answers project/run questions via verified HTTP or read-only CLI channels using workspace records; proposes 13 allowlisted operations via server-generated confirmation cards enforced with workspace and engine-state boundaries; stores project memory and redacted chat exports under `<repo>/.baton/assistant/` (`memory.json`, `logs/*.jsonl`, gitignored) and device persona locally.
- **Tech Glossary, Term Lens & Command Palette**: Includes 220+ bilingual `EN | 中文` engineering/VibeBaton terms searchable from the Glossary drawer or **Ctrl+K** navigation palette, optional **Term Lens** (`Alt+T`) inline highlights, and typed route definitions (`src/vibebaton/studio_locations.py`).
- **Workflow Lab (`#/lab`)**: Previews 8 built-in presets, validates custom node topologies offline, exports/imports `#recipe=` links, and runs the **Case Replay Player** over sanitized `.baton-case.json` archives (`baton export-case`).

<details>
<summary>Stage 1–4.8 Case Replay, Liquid Theme Reveal &amp; 4-Layer Redaction GIFs</summary>

<table><tr>
  <td width="33%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS Case Replay showing Stage 1 tutorial baton particles, gate retries, and synchronized trace." width="100%" /><br /><sub><strong>Case Replay (16 FPS):</strong> <code>.baton-case.json</code> replay with gate retries.</sub></td>
  <td width="33%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS Liquid Theme Reveal across dark and light Workbench themes." width="100%" /><br /><sub><strong>Liquid Theme (16 FPS):</strong> Synchronized light/dark theme transition.</sub></td>
  <td width="33%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS Export Run Case 4-layer redaction checklist." width="100%" /><br /><sub><strong>4-Layer Redaction (16 FPS):</strong> Strips keys, host paths, emails/private IPs, and raw diffs/traces prior to export.</sub></td>
</tr></table>

</details>

## Configuration & CLI Reference

<details>
<summary>Worktree Presets (<code>[worktree]</code>)</summary>

Share large dependency directories (for example `web/node_modules`) via NTFS junctions/symlinks and copy untracked config templates (for example `.env`) cleanly into isolated task worktrees — editable in `.baton/baton.toml` or **Settings → Project** (`GET/PUT /api/workspace/worktree-presets`):
```toml
[worktree]
shared_dirs = ["web/node_modules"]
copy_files = [".env"]
```
Unmodified copied files tracked by metadata are automatically removed prior to task commits, and task runs prepend the worktree `src/` path to `PYTHONPATH` ahead of editable host `.venv` installs.

</details>
<details>
<summary>HTTP &amp; CLI Providers (OpenAI-Compatible, Native Anthropic &amp; Fast Speed Tier)</summary>

Configure OpenAI-compatible `/v1/chat/completions` endpoints or native Anthropic `api.anthropic.com` `/v1/messages` (supporting `output_config.effort`, `x-api-key`, OAuth `Bearer`, and streaming SSE) in `.baton/baton.toml`:
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
CLI tools whose command template includes `{speed}` (configured in [baton.example.toml](baton.example.toml) for Codex) accept the Studio **Fast** switch (`model@effort+fast`).

</details>
<details>
<summary>3-Tier Pricing, Overnight Alerts, Container Sandbox &amp; Antigravity MCP</summary>

- **API Pricing**: Resolves rates in `custom > official_cache > builtin` order (`baton pricing sync --repo .`, `baton pricing show --repo .`) and aggregates CLI JSON/JSONL + HTTP telemetry.
- **Notifications**: Configure `[notifications]` in `.baton/baton.toml` for Feishu, WeCom, DingTalk, Slack, Discord, generic webhooks, Windows Toast, and terminal bell (`baton notify-test --repo .`).
- **Container Sandbox**: `baton sandbox init --repo .` generates Compose and DevContainer setups mounting `/workspace` only, dropping Linux capabilities, enforcing `no-new-privileges`, and running non-root (`sandbox/docker-compose.yml`).
- **MCP Server**: `baton mcp --repo <path>` exposes 9 tools (`baton_health`, `baton_start`, `baton_status`, `baton_logs`, `baton_resolve`, `baton_control`, `baton_final_package`, `baton_list_presets`, `baton_validate_graph`) configured in [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json).

</details>

## Security & Operational Scope

- **Direct local billing & credentials**: CLI tools and HTTP endpoints authenticate with your local accounts and API keys without third-party proxy fees; Studio masks credential values across snapshots and responses.
- **Worktree path guard vs container isolation**: Post-turn Git worktree path enforcement catches out-of-scope edits rather than sandboxing host processes at the kernel level; run host-mode workflows on trusted repositories and use `baton sandbox init` for untrusted code.
- **Best fit**: Designed for multi-file feature implementation, refactoring, and test expansion with explicit build, lint, or test commands.
- **Explicit main-branch boundary**: Runs isolate milestone merges on `baton/runs/<id>` (`READY_FOR_FINAL_GATE`) and modify `main` only upon explicit sign-off. Legacy runs without a recorded `start_sha` continue using `[daemon] dev_branch`.

## Release History & Development

Releases **`v0.2.0` through `v1.2.0`** (Phases 1–23) were built by self-hosting on VibeBaton's own repository; from **`v1.3.0`** (Phases 24–29) onward, repository development runs via the host-architect workflow while preserving `baton promote-seed --dest <dir>` as a product capability.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="Twelve tagged releases from v0.1-seed stdlib core on Nov 21 through v1.3.0 three-stage Studio workbench and mobile sign-off on Dec 12, 2026." width="1280" />
</picture>

<details>
<summary>All 12 Tagged Releases (<code>v0.1-seed</code> → <code>v1.3.0</code>)</summary>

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
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-22 | `baton export-case`, 4-layer redaction `.baton-case.json` bundles, and Universal Case Replay Player. |
| [`v1.1.0`](https://github.com/KungerChen/VibeBaton/tree/v1.1.0) | 2026-11-23 | Multi-Specialist `00_PANEL` consultation mode, `trace.json`, and `specialist_panel` preset. |
| [`v1.2.0`](https://github.com/KungerChen/VibeBaton/tree/v1.2.0) | 2026-11-24 | Guided Mode workbench loop, Universal CLI Registry, and 220+ term bilingual Glossary. |
| [`v1.3.0`](https://github.com/KungerChen/VibeBaton/tree/v1.3.0) | 2026-12-12 | Studio Workbench Phases 1–29: Studio Assistant, risk-sorted Diff & annotations, node overrides, live output & blocking counts, `[worktree]` presets, quota sleep-until-reset, and QR mobile sign-off. |

</details>

```sh
python scripts/run_tests_parallel.py
npm --prefix web ci && npm --prefix web test
```

`scripts/run_tests_parallel.py` executes each `tests/test_*.py` module in an isolated worker process (14 parallel workers by default; ~4 min on Linux or ~9 min on Windows with `git.exe` excluded from Defender vs ~28 min serially) and isolates flaky concurrent runs via automatic single-process recheck.

[GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [CHANGELOG](CHANGELOG.md) · [v1.0 Launch Notes](docs/RELEASE_NOTES_v1.0.md) · [Tutorial](docs/TUTORIAL.md) · [Roadmap](docs/ROADMAP.md) · [Security](docs/SECURITY.md) · [MIT License](LICENSE)
