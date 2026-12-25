# Changelog

All notable changes to VibeBaton are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Releases are listed oldest first so the project's self-hosting history reads top to bottom.

## [v0.1-seed] - 2026-11-21

The zero-dependency seed: a single Python 3.11+ standard-library package that can orchestrate
its own next version.

### Added

- Pure-stdlib core with a SQLite WAL state machine, Windows process-tree stall detection, and
  subscription-aware `429` cooldown/resume scheduling.
- Git worktree isolation for concurrent tasks, a physical path-whitelist guard, and deterministic
  mechanical gates (lint / typecheck / unit test) that run before expensive AI review.
- `baton doctor` readiness probing and `baton report` Build-in-Public battle reports.
- Zero-dependency MCP stdio server for Antigravity control-plane tools.
- `baton promote-seed` dual-copy self-hosting: export an immutable runner so VibeBaton can safely
  build its own next release without mutating the engine that is running.

## [v0.2.0] - 2026-11-21

First four-tier self-bootstrap: VibeBaton built this release with its own seed runner in 107
minutes, completing 3/3 milestones and 9/9 tasks.

### Added

- Declarative node-graph engine (`graph_schema.py`, `graph_engine.py`) with seven atomic node
  types: `planner_node`, `router_node`, `worker_node`, `gate_node`, `reviewer_node`, `merge_node`,
  and `human_gate_node`, plus bounded-loop validation and `max_loops` circuit breakers.
- Three deterministic mock scenarios for offline rehearsal: `happy_path`, `gate_retry`, and
  `escalate`.
- `presets.py` with four official `.baton.json` workflow presets, the `baton presets` and
  `baton graph` CLI commands, and two additional MCP tools (nine total).
- Test suite expanded from 6 to 63 tests, still with zero third-party runtime dependencies.

### Changed

- Backported three-point `merge-base` concurrency isolation, milestone-level `MINOR_FIX`
  auto-repair, and Windows `/dev/null` -> `NUL` gate compatibility into the main engine.

## [v0.3.0] - 2026-11-21

Codename `canvas` (published as `v0.3.0-canvas`): VibeBaton gained a visual studio without
adding a Python dependency.

### Added

- Zero-dependency local backend (`baton ui`) built on `ThreadingHTTPServer` and Server-Sent
  Events, bound to `127.0.0.1` by default, with a REST API, TOML config hot-write, and static
  hosting for the Studio frontend.
- React 19 + TypeScript + React Flow Studio with drag-and-drop canvases, a node property
  inspector, `.baton.json` import/export, live `baton.toml` reloads, and an offline
  `localSimulator.ts` playground.
- Three-color Baton Flow particles, a 60x replay of the real Stage 1 self-bootstrap, and
  zero-backend `#recipe=` URL sharing.
- Complete `EN | 中文` interface with localized event logs and battle reports, plus a
  Quick Start guide.
- Liquid Theme Reveal and synchronized Web Audio effects, with responsive mobile layout.
- 141 frontend and 106 backend tests covering the studio and server.

## [v0.9.0-beta] - 2026-11-22

Pre-1.0 feature-complete public beta integrating Recipe Plaza, Smart Allocation, Launch Gate, Live Sync, Bilingual Reports, and Benchmarks after v0.3.0.

The ecosystem beta: approachable recipes, smart allocation, and reproducible benchmarks.

### Added

- **Recipe Plaza** with seven scenario presets, including same-family (`claude_only_3tier`,
  `codex_only_3tier`, `deepseek_bulk_factory`), `bulk_batch`, `small_project`, and `audit`
  workflows, plus automatic "ready on this machine" highlighting from `baton doctor`.
- **Unified Smart Allocation**: `eco` / `balanced` / `max_quality` budget profiles, a constrained
  model catalog, zero-cost runtime step-ups (`@low -> @max -> flagship`), and per-node pinning.
- **Preflight and Brainstorm Gate**: a three-step launch wizard covering local CLI / API key
  readiness, a 5-second doctor probe, structured brainstorming with a `safe_for_overnight` score,
  and a pre-launch division-of-labor and guardrail summary.
- **Live Run Canvas Sync**, stage timing (`01_PLAN` and M1-M4), per-model runtime telemetry,
  historical run switching, and expandable task audit / gate / whitelist details.
- Complete bilingual battle reports (`EN | 中文`) and the standalone beginner guide
  `docs/TUTORIAL.md`.
- Public reproducible three-arm benchmark harness under `benchmarks/` with a hidden evaluation
  runner covering pass rate, high-tier call share, and stage latency.

## [v1.0.0] - 2026-11-22

Production release: native HTTP providers, automatic conflict resolution, OS-level container
isolation, and turnkey Windows installation.

### Added

- **Native OpenAI-compatible HTTP provider** (`type = "http"`) built on `urllib.request`, with no
  external CLI or runtime dependency. Works with OpenAI, DeepSeek API, OpenCode Go, and local
  vLLM / Ollama endpoints; resolves keys from environment variables or the local credential
  store, honors custom headers, and feeds HTTP `429` / `Retry-After` responses into the existing
  SQLite cooldown scheduler.
- **Exact Token & USD billing**: per-provider `model_pricing` tables record
  `prompt_tokens`, `completion_tokens`, `cached_tokens`, and `cost_usd` for every role call.
  Billing flows into run telemetry, bilingual battle reports, and the Studio live-run panel
  without changing legacy report bytes when exact billing is absent.
- **Auto-Conflict-Resolver**: concurrent worktree squash-merge conflicts are detected inside an
  isolated `_merge_*` worktree, dispatched to a specialist resolver role, and accepted only when
  zero conflict markers remain and mechanical gates pass. Exhausted retries escalate cleanly to
  `WAITING_HUMAN` instead of crashing the run.
- **Container sandbox**: `baton sandbox init --repo . [--force]` generates a Dockerfile,
  Docker Compose service, Dev Container definition, `.dockerignore`, runtime archive, and
  credentials placeholder. The templates run as non-root `baton`, drop all capabilities, enable
  `no-new-privileges`, use a read-only root filesystem with scoped `tmpfs`, mount only the target
  repository, and never mount `~/.ssh`.
- **Windows one-click installer** (`scripts/install.ps1`) with `-DryRun` and `-RepoPath`
  parameters; it validates Python 3.11+ and Git, optionally checks Node/npm for the Studio build,
  and verifies `baton --version` and `baton doctor --help`.
- **Studio cost and conflict panels**: exact USD badges and token breakdowns in the live-run
  panel, plus localized `merge_conflict_detected` / `merge_conflict_resolved` /
  `merge_conflict_failed` events in pure English and `EN | 中文`.
- Release collateral: `docs/RELEASE_NOTES_v1.0.md`, refreshed `README.md`, and this changelog.

### Changed

- `ProviderConfig` accepts optional `base_url`, `api_key_env`, `headers`, and `model_pricing`
  fields when `type = "http"`; existing `type = "cli"` providers are untouched.
- `[policies]` gains optional `auto_resolve_merge_conflicts` (default `true`) and
  `max_conflict_resolve_attempts` (default `1`); `roles.conflict_resolver` is optional and falls
  back to the existing critical-executor / micro-orchestrator roles.
- Version reporting is now `1.0.0` across Python and frontend manifests.
- **Fully backward compatible**: existing CLI commands, presets, `baton.toml` files, nine MCP
  tools, and legacy battle-report output continue to work unchanged, with zero new Python runtime
  dependencies.

### Fixed

- Interrupted squash merges left over from a crashed daemon are now detected and recovered in
  their isolated integration worktree instead of blocking subsequent runs.
- Container scaffolds now build from a self-contained runtime archive, so `baton` starts inside
  an unrelated target repository instead of relying on the host module path.

### Security

- `docs/SECURITY.md` documents the container trust boundary, hardening controls, and the rule
  that the path-whitelist guard remains a post-hoc Git audit rather than a kernel sandbox.

## [v1.0.1] - 2026-11-22

### Added

- Resize both Studio side panes with the mouse or keyboard. The Studio remembers their widths.
- Live telemetry includes server time and timing anchors for stages, model calls, and tasks.
- The bilingual Studio spotlight tour opens from Quick Start or Tutorial. It has seven steps when
  a local run is available and six in the standalone demo.
- The Tutorial tab includes three theme-aware SVG diagrams covering the relay, guided launch,
  and worktree safeguards. The beginner guide also illustrates the relay and worktree safeguards
  with Mermaid diagrams. [Beginner tutorial](docs/TUTORIAL.md)

### Changed

- The live-run inspector uses expandable task cards to show gate, review, and whitelist details.
- Active clocks on the canvas, live-run card, and inspector update once a second. Historical runs
  display their recorded durations.

## [v1.0.2] - 2026-11-22

### Added

- **Human attention notifications**: a new optional `[notifications]` config table plus a
  pure-stdlib `AttentionNotifier`. It delivers alerts to Feishu (`feishu`), WeCom (`wecom`),
  DingTalk (`dingtalk`), Slack (`slack`), Discord (`discord`), or any generic (`generic`) webhook,
  raises a Windows toast, and rings the terminal bell.
- Structured `human_attention_required` events and `telemetry.attention` coverage across six
  attention states: `waiting_human`, `ready_for_final_gate`, `failed`, `paused`, `long_cooldown`,
  and `test`.
- `baton notify-test` sends a test attention event and prints one row per notification channel,
  with webhook URLs masked in the output.

### Changed

- The Web Studio now shows an `AttentionBanner` for live attention events, with browser
  notification, tab flash, and an audio chime, localized with full `EN | 中文` parity.

## [v1.0.3] - 2026-11-22

### Added

- **3-tier pricing engine**: built-in USD rates, a 24h official price feed cache, and custom
  per-model overrides, resolved in `custom` > `official_cache` > `builtin` order.
  `baton pricing sync` refreshes the official cache, `baton pricing show` prints the resolved
  catalog, and `/api/pricing`, `/api/pricing/sync`, and `/api/pricing/custom` serve the Studio.
- **All-CLI JSON / JSONL usage and cost collection**: Claude, Codex, DSH / OpenCode, and other
  provider CLIs now report `prompt_tokens`, `completion_tokens`, `cached_tokens`, and `cost_usd`
  parsed from JSON or JSONL output, matching native HTTP providers in telemetry and battle
  reports.
- **Studio API Pricing modal**: inspect resolved rates and their source, trigger an official
  price sync, and edit or reset custom per-million-token rates with full `EN | 中文` parity.

### Changed

- DSH branding is unified across CLI output, Studio labels, battle reports, and documentation.

## [v1.0.4] - 2026-11-23

### Added

- Export sanitized `.baton-case.json` bundles from recorded runs with `baton export-case` or
  `GET /api/runs/{id}/case-export`. Each bundle includes the replay graph, trace, run metrics,
  and redaction report.
- The Studio transfer dialogs preview recipe and case imports, save or share recipes, and show
  the redaction checklist before a case is shared.

### Changed

- The universal Case Replay Player plays imported and exported run cases alongside the built-in
  Stage 1 tutorial.
- Quick Start and the beginner tutorial explain what Recipes and Run Cases contain and how to
  replay a shared case. [Beginner tutorial](docs/TUTORIAL.md)

## [v1.1.0] - 2026-11-24

### Added

- **Multi-Specialist Panel Mode**: a new `[panel]` section in `baton.toml`, parsed into
  `PanelSettings`, configures the specialists, synthesizer, and limits for a panel run.
- **`00_PANEL` engine phase**: specialists analyze the task in parallel in a read-only phase, and
  a Synthesizer merges their findings into one plan before the regular workflow continues.
- Start a panel run with `baton run --mode panel` or with `mode: "panel"` on the REST run API.
- Panel runs are recorded in telemetry, battle reports, and `.baton-case.json` case exports,
  including each specialist's tokens and cost.
- The built-in `specialist_panel` preset ships Python and TypeScript specialist lineups.
- The Web Studio adds a panel UI to configure specialists and follow each specialist and the
  synthesis live, with full `EN | 中文` parity.

### Changed

- **Cost-balanced tier defaults**: `hydrogen` models are now classified in the `eco` cost tier,
  and `sonnet`, `neon`, and `sol` models in the `standard` tier.

## [v1.2.0] - 2026-11-24

### Added

- **Universal CLI Registry**: `presets/cli_registry.json` describes 8 coding-CLI drivers (`claude`,
  `codex`, `dsh`, `gemini`, `opencode`, `aider`, `qwen`, `copilot`). The Studio scans which CLIs
  are installed and usable, and only installs a CLI or starts its login flow after you authorize
  it. Each scan returns a recommended lineup for your installed CLIs.
- **Guided Mode**: a 4-step closed loop in the Web Studio — you direct, AI builds, with no CS background needed:
  1. **Workspace**: pick a project folder and turn on Git version history if needed.
  2. **Blueprint**: chat about your idea until VibeBaton produces a Blueprint Card, then confirm it.
  3. **Build**: follow the task map on the canvas, open a node detail drawer for each task, and answer
     decisions in the app instead of the terminal.
  4. **Sign-Off**: Approve & Merge, Request Changes, or Roll Back (available after approval). Rollback undoes this run's approved
     merge while it is still the base-branch head, restoring the base commit recorded at approval;
     the `baton-backup/<run_id>` tag (created at run start, re-verified at approval) is kept as a
     manual recovery anchor.
- **Bilingual glossary**: 220+ `EN | 中文` terms across AI, engineering, errors, Git, web/HTTP, and
  VibeBaton concepts, shown as inline term hints and in a searchable glossary drawer.
- New REST endpoints:
  - `GET /api/cli-registry`, `POST /api/cli-registry/scan`, `POST /api/cli-registry/install`,
    `POST /api/cli-registry/login`
  - `GET /api/workspace/info`, `POST /api/workspace/select`, `POST /api/workspace/init-git`
  - `POST /api/brainstorm/chat`, `POST /api/brainstorm/confirm`
  - `GET /api/runs/{id}/tasks/{task_id}`, `POST /api/runs/{id}/finalize`

### Fixed

- `dsh` is no longer reported as unusable when its local profile works without an API key in the
  environment: a clean version check is now enough.

## [v1.3.0] - 2026-12-12

### Added

- **Three-Stage Studio Workbench & Location Registry**: consolidated the web interface into three
  shareable stages (`#/blueprint`, `#/run/<id>/build`, `#/run/<id>/signoff`), an isolated
  `#/lab` Workflow Lab, the unified `#/settings/<section>` centre, a `Ctrl+K` Command Palette,
  toggleable `Alt+T` Term Lens hints, and a typed `studio_locations.py` registry.
- **Approval Policies, Plan Lint, Run Limits & Overnight Briefing**: added project and per-run
  approval policies (`step_by_step`, `smart_guard`, `final_gate_only`) with milestone deferral
  tracking, deterministic Plan Lint diagnostics, hard call/minute/reported-USD run limits,
  deterministic **Since you left** overnight briefings (`GET /api/briefing`), and
  `count_human_interventions`.
- **Studio Assistant (I-a & I-b)**: added workspace-scoped Q&A over HTTP and read-only CLI channels,
  13 allowlisted actions backed by server-generated confirmation cards and hard boundaries, local
  project memory and redacted chat-log export under `<repo>/.baton/assistant/`, and per-device
  persona settings.
- **Task Routing, Failure Recovery & Pending Node Overrides**: added 6-cell (`Backend`/`Frontend`/
  `Writing` × `Core`/`Bulk`) domain routing (`GET/PUT /api/scene-mode`), pre-run node model/effort
  overrides (`GET/PUT /api/runs/{id}/node-models`) with `pause_after_plan`, read-only Failure
  Diagnosis with follow-up chat, takeover worktrees (`takeover-<milestone>`,
  `GET/POST /api/runs/{id}/handoff`), and one-shot `retry_model`.
- **Live Output, Blocking Scope, Background Sign-Off & Risk-Sorted Diff**: streamed readable CLI
  call logs (`GET /api/runs/{id}/live-output`) into task/milestone drawers and the Terminal dock,
  surfaced deterministic DAG blocked-task counts (`decision_blocking`), added background final-gate
  integration (`202` + `GET /api/runs/{id}/approval`), and delivered a 5-tier risk-sorted Sign-Off
  Diff viewer (`GET /api/runs/{id}/diff`) whose inline multi-line annotations pass verbatim into
  revision runs.
- **Universal `[worktree]` Presets**: added repository-configurable `shared_dirs` (junction/symlink)
  and metadata-tracked `copy_files` (`GET/PUT /api/workspace/worktree-presets`) with clean
  pre-commit removal and `PYTHONPATH` source priority.
- **Quota Reset Parsing & Sleep-Until-Reset**: added pure-stdlib `quota_parser.py` to separate
  recoverable `window_cooldown` waits (with deterministic `reset_at`) from `billing_exhausted`,
  honored `policies.max_quota_sleep_sec` for zero-intervention overnight sleep/wake (or instant
  wake-up on node model switch), and surfaced live countdowns in Studio.
- **Remote Access Auth & Mobile Workbench**: added pure-stdlib ISO QR SVG encoding (`qr_svg.py`),
  SHA-256 cookie sessions (`web_auth.py`), 12-character one-time pairing codes with exponential IP
  rate limiting, Tailscale/HTTPS tunnel enforcement (with explicit plaintext LAN opt-in),
  `LOCAL_DESKTOP_ONLY` and `REMOTE_FINALIZE_DISABLED` guards, Desktop pairing settings, and a
  `< 640px` single-column 4-card `MobileWorkbench`.

### Fixed

- Preserved Windows `cmd.exe` forward-slash executable paths, quoting/redirection semantics,
  Python 3.11 import compatibility, and CP936 console fallback in `gates.py`.
- Routed `api.anthropic.com` requests through native `/v1/messages` with `output_config.effort`,
  filtered false-positive streaming `rate_limit_event` lines with 16 MiB UTF-8 tail buffering for
  Claude/AGY/DSH, and overlaid live Codex & `/models` catalog discovery.

## [v1.4.0] - 2026-12-23

Unattended runs with phase limits, one recovery window for failed runs, review separation, and a
redesigned Studio.

**Upgrading from `v1.3.0`**: existing projects keep their configuration, and the new policies stay
off: unattended mode is disabled and review separation is `relaxed` until you change them. Scripts that call
`baton resolve` or the MCP `baton_resolve` tool must name the decision when several are open.

### Added

- **Unattended Mode**: with the switch on, a run normally asks twice, before launch and before
  merge. In between the engine retries temporary failures, adds related tests to a task's scope or
  extends a gate that timed out, within what you authorized. Each phase has warn and pause limits
  for calls, model minutes, reported USD and rework, recommended from the project's own history;
  the first run of a project only warns. Sign-Off lists everything that happened during the run.
  On by default only for projects created with the new **New project** button.
- **Focused Review Repair**: unresolved findings are tracked across rounds, repairs are limited to
  approved paths, and a repaired candidate is always reviewed again. After repeated rejections the
  repair can move to an authorized specialist.
- **Repair and Continue**: one recovery window for failed and stopped runs, whichever page it is
  opened from (`GET/POST /api/runs/{id}/recovery`). The server prepares the plan, runs it once, and
  redoes only the affected work.
- **Review Separation** (`[policies] review_separation`): `relaxed`, `default` (the milestone
  reviewer differs from the last model whose code was integrated) or `strict` (no model that wrote
  code in scope reviews it). Checked at launch and when a node's model is changed, enforced by the
  engine, with one-time waivers recorded in the battle report.
- **Subscription-Only Mode**: per launch or per project, a run uses only providers confirmed to be
  subscriptions and never falls back to a pay-as-you-go API.
- **Default Model Resolution**: recommended teams follow the live model catalog instead of fixed
  model names. The first recommended team needs your confirmation, and newer models in the same
  product line are offered at launch without changing saved settings by themselves.
- **Onboarding with DeepSeek Harness**: new `dsh_deepseek` provider for a DeepSeek API key alone,
  inline key editing in the first step, and download links or one-click install for missing
  prerequisites.
- **OpenCode**: native `opencode_cli` provider with live output, plus OpenCode status, models
  and usage in Settings.
- **Quota Panel** in the assistant toolbar: 5-hour and weekly windows for subscription CLIs where
  the tool reports them, with local usage as fallback. An experimental terminal probe for Claude
  and Codex is off by default.
- **Studio Assistant, second and third round**: run-level conversations that survive task switches,
  clarifying questions with options, cards for open decisions and for Repair and Continue, a
  read-only takeover brief, project-convention scanning with carry-in to the Blueprint, sign-off
  annotation suggestions, manual and automatic context compaction, and usage per model. 15
  allowlisted actions in total.
- **Notifications**: failure alerts wait for the automatic diagnosis and include its advice, links
  open the exact decision, and **Do not disturb** hours hold back what is not urgent.
- **Desktop Session**: with remote access on, this computer needs a desktop session as well, and
  desktop-only permissions follow it; `baton open` opens a window with a one-time login.
- **Settings Redesign**: nine pages (General, Appearance, Providers, Assistant, Personalization,
  Workflow, Notifications, Remote control, System) with search, a single save bar and a warning
  before unsaved edits are lost. New: default project, movable data folder, fonts, custom
  instructions and reply styles. Old addresses redirect.
- **Sign-Off in three parts** (Verdict, Evidence, Changes) with recoverable unsaved annotations.
- **Launch confirmation** names the start commit, commits found only on the current branch, and
  uncommitted changes that are left out.
- Runs can be archived and restored.

### Changed

- `baton resolve` and the MCP `baton_resolve` tool require `--decision-id` / a decision ID when a
  run has more than one open decision.
- `baton.example.toml` now uses `opencode_cli` for `bulk_worker`, with `dsh_opencode` as the first
  fallback, and sets `review_separation = "default"`. Existing configurations are not modified and
  keep `relaxed`.
- The **Since you left** briefing moved into the Decision Inbox.
- The Command Palette no longer repeats six switches that Settings already has.
- Markdown is parsed by `marked`; raw HTML in the source is still escaped.
- Milestone repair prompts ask for the affected tests only; the engine runs the full gates.
- Surfaces, states and headings are easier to tell apart: four background layers, copper only for
  work already handed on, yellow for decisions waiting for you.
- On Windows the full Python regression runs in WSL2 when available (about 3 minutes).

### Fixed

- Typing another project path without opening it no longer lets setup continue with the old one.
- Failure diagnosis works on a new project whose configured roles are not set up, using the team
  the run was launched with.
- A gate that ran zero tests or exited 0 without passing is no longer shown as passed.
- Review and final-gate cards on the canvas no longer mirror the state of the milestone or run
  before their turn.
- A slow or disconnected client no longer blocks launches, pauses and approvals for up to 30
  seconds. Live updates carry the latest 200 events instead of the whole history, and static files
  are compressed.
- The assistant's questions and proposals are no longer rejected as malformed on tool-less channels.

### Security

- Turning remote access off now refuses other computers at once. Until this fix, pairing was
  disabled together with the switch while the port stayed open on the local network until restart.
- Assistant configuration, connection tests and cards that switch workspaces or initialize Git are
  limited to the desktop, as are recovery actions.

## [v1.4.1] - 2026-12-25

Fixes from a review of the whole project right after `v1.4.0`: ignored build outputs that failed
tasks, runs that got stuck after an interruption, review separation on every way to launch, models
chosen in Settings, complete call costs, and a separate switch for starting runs from a phone.

> **Important if you use `v1.4.0` on projects with a build or test step:** `v1.4.0` failed any task
> or milestone whose model or check command left files ignored by `.gitignore` (`dist/`,
> `coverage/`) or runtime caches (`__pycache__`), stopping with `Candidate changed in HEAD, index
> or worktree` on every retry (`v1.3.0` did not have this bug). `v1.4.1` fixes this. Check commands
> that modify tracked files (such as lockfiles) or create unignored files still fail as required by
> the verification contract, and the error now names the files and suggests adding generated
> outputs to `.gitignore`.

**Upgrading from `v1.4.0`**

- Restart Studio and every tool that has the MCP server open; running processes keep the old code.
  If you set an MCP client to a Windows code page as a workaround, switch it back to UTF-8.
- Paired phones and tablets can no longer start runs by default. If you need it, turn on **Allow
  starting runs from mobile** under **Settings → Remote control**. Paired devices without that
  permission can still ask for changes in words (starting a revision) without replacing the
  blueprint.
- Roles you changed in **Settings → Workflow** are now used directly when Studio starts a run, so
  the first team may differ from the one you launched last. A choice whose provider cannot do that
  role's work (such as an API-key-only provider on a code-writing role) falls back to the
  recommendation.
- Costs are recorded more completely: reported amounts and OpenCode/Antigravity input tokens are
  higher (the Assistant panel now shows their costs too), so cost limits and unattended cost lines
  are reached sooner. Cost lines that unattended mode recommends from older runs are too low at
  first; raise them at launch.
- Review separation now applies to command-line and MCP launches too (`default` in the example
  configuration). Only ready providers count; when there are not enough, launch explains why and
  turns the rule off.
- In new unattended runs, a milestone's first repair counts as rework, so rework lines are reached
  sooner.
- Do not take a run executed by `v1.4.1` back to `v1.4.0`: runs stopped mid-write for quota, or
  with a repaired task merged with parallel work, cannot be continued by `v1.4.0`.

### Added

- **Allow starting runs from mobile** (**Settings → Remote control**), off by default.
- When no model is allowed to do a review, you can settle it in Studio, on the phone, and on the
  command line: give it to another model, allow it once, redo the step, or stop (`baton resolve
  --decision reassign_reviewer --review-model provider:model[@effort]`; `POST /api/runs/<id>/resolve`
  requires `review_model` when reassigning, and `baton resolve --decision approve` exits with code
  `1` on a review-separation stop). One-time waivers (`waive_once`) require terminal confirmation
  from a person and are rejected over MCP. `baton status` and foreground `baton run` print open
  human questions (`--json` output is unchanged).
- **Restore default** for each role in **Settings → Workflow**, including projects created from
  older configuration templates.
- `POST /api/runs/<id>/request-changes` accepts an optional `lineup` so a revision can run a team
  chosen in the Workflow Lab while keeping the parent run's size and flow.

### Changed

- Studio launches use the models chosen for a role in Settings; changing that role on the launch
  card applies to that launch only. Blueprint chat uses the model set for **Brainstorm & Sign-Off**,
  accepting a newer model on a project role counts as your own choice, and Lab teams, suggested
  reviewers, and accepted upgrades survive budget changes.
- Revisions started from the blueprint execute only the revised blueprint instead of appending the
  earlier request text; line annotations on code lines still travel with it unless changed or
  removed in the chat box. Sending a run back rebuilds the draft from the spec the run actually
  used, and revisions no longer overwrite the last-used team.
- Sending an older run back while you are drafting the next plan sets the new plan aside with a
  notice on the page and restores it when you start a new session.
- When every model that may repair is rate limited or out of balance for longer than
  `max_quota_sleep_sec`, an attended run waits for you and names the models instead of failing
  (note: this prompt text is currently in Chinese, and scripts polling for `FAILED` will see
  `WAITING_HUMAN`). Approve once the limit is over and the repair goes on. Billing-exhausted
  providers are tried once again at launch or after each approval, and Google `exceeded your
  current quota` errors with a retry delay are treated as window cooldowns.
- A model in your configuration that is newer than the built-in table may use more reasoning effort
  on rework, take over a repair, and act as a backup. Repairs that end in a model error count
  toward the two automatic repair attempts.
- Only models that actually modified files count as writers; the model behind **Repair and
  continue** no longer reviews its own milestone; Claude short names (such as `opus`) cannot review
  code written by any model in that family; node reviewer lists no longer offer OpenCode.
- Older battle reports note when review separation was inactive and include Gemini call costs;
  interrupted calls show that no end time was recorded.

### Fixed

- Ignored build and test outputs (`.gitignore` entries such as `dist/`, `coverage/`) and runtime
  caches (`__pycache__`) left behind by a model or check command no longer fail tasks or milestones
  with `Candidate changed in HEAD, index or worktree`.
- Review separation was silently off for runs launched from the command line or the MCP server when
  the team used models newer than the built-in table.
- Runs no longer get stuck after a provider once ran out of balance, an interrupted first write
  (which now restarts in a `-retry-N` worktree while keeping the earlier folder), a repair that
  ended without a result (including repairs that failed in `v1.4.0` from a crash or rate limit), a
  pause during a repair, review, or merge, an answer arriving as the engine is exiting, or an
  engine crash during a review or milestone merge (even when leftover worktree folders were deleted
  by hand).
- Repaired tasks that share files with parallel tasks merge and re-review cleanly; files a person
  saved in a takeover folder are preserved, and a manual commit in a takeover folder remains
  returnable after an accidental click on **Retry**.
- Sending a run back to the blueprint started a child run that failed at once with `Ambiguous RFC
  criterion` when acceptance criteria were numbered; revisions waiting in the RFC editor across an
  upgrade from `v1.4.0` keep their requested changes at launch, and a refused send-back from an
  older tablet page no longer locks the run.
- On a paused run with an open question, the desktop page shows the question and options and the
  banner says to answer it first.
- `baton mcp` garbled Chinese text or exited on Windows with a Chinese code page.
- Many calls had no recorded cost: the amount Claude reports was ignored, cached tokens of OpenCode
  and Antigravity were counted wrongly, and Gemini models had no price.
- DeepSeek Harness could neither write nor review once signed in with a DeepSeek account or when
  local channel profiles existed on the computer.
- After a crash, the time until the run was opened again no longer counts as model time in the
  battle report and the relay timeline.

### Security

- Commands and acceptance items written in a change request are never executed. In `v1.4.0`,
  commands in a request sent from a paired phone ran on the computer as acceptance commands of the
  next run; edit the spec itself to add checks.
- Starting a run lets a device run commands on this computer through the acceptance commands of the
  spec, so paired devices need a separate permission (**Allow starting runs from mobile**) for it.
