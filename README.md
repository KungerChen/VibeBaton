<div align="center">

**English** | [简体中文](README.zh-CN.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton (baton) multi-model coding relay: You · RFC, Planner, Coding Agents, Test &amp; Lint Gate, and Sign-Off · Merge." width="1280" />
</picture>

**VibeBaton (`baton`) is a local orchestrator for multi-model AI coding.**
Write a short RFC, assign Claude, Codex, DSH, or OpenAI-compatible HTTP models by role, isolate every task in a Git worktree, gate changes with real tests, and approve the final merge yourself.

*Releases from `v0.2.0` through `v1.2.0` (up to Phase 23) were built by self-hosting on its own repo — orchestrated by VibeBaton with human direction and final sign-off; from Phase 24 onward self-hosting remains available as a product feature (`promote-seed`), while repo development runs via the host architect workflow.*

[![Release](https://img.shields.io/github/v/release/KungerChen/VibeBaton?display_name=tag&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/releases)
[![Tests: 5,868 (2,792 UI + 3,076 Py)](https://img.shields.io/badge/tests-5%2C868%20%282%2C792%20UI%20%2B%203%2C076%20Py%29-0e7490?style=flat-square)](#contributing--license)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ stdlib core](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20Docker-475569?style=flat-square)](#quickstart)

[What It Does](#what-vibebaton-does) · [How It Works](#how-the-relay-works) · [Replay a Run](#replay-a-real-run--before-you-trust-a-word) · [Quickstart](#quickstart)

</div>

## What VibeBaton Does

VibeBaton connects Studio on `127.0.0.1` and the `baton` CLI directly to the coding subscriptions and APIs you already use, with **zero runtime Python dependencies (`dependencies = []`)**. Launch RFC-driven runs from the Studio workbench or your terminal (`PlanDAG` compiled from `.baton/00_RFC.md` or `--plan`). Open **Settings** (`#/settings/<section>`) in the top bar to manage device preferences (`This device only`), test notification channels, inspect provider CLIs and read-only environment variable status (Studio never stores or displays API key values), or save project-wide role mappings, the budget profile, and optional hard **Run limits** on invocations, model working minutes, and reported USD cost (`Project default`) to `.baton/baton.toml`. Press **Ctrl+K** (**Cmd+K** on macOS) or click **Command palette** in the top bar to jump across stages, recent runs, inbox items, dock tabs, Workflow Lab, and Settings sections, toggle the 6 device preferences, or look up any glossary term without mutating runs or project config.

| Everyday Multi-Agent Pain | Without VibeBaton | With VibeBaton (`baton`) |
| :--- | :--- | :--- |
| **Branch & file chaos** | Agents overwrite each other or edit unrelated files in one checkout. | Each task runs in `.baton/worktrees/task-*` with an `allowed_paths` audit/revert guard. |
| **"Done!" without testing** | Agents skip tests or burn review tokens on code that fails to compile. | Deterministic mechanical gates (`verify_cmd` & `gate_commands`) run before AI review when `machine_gate_before_ai_review = true`. |
| **Quota waste & `429` stalls** | Flagship quotas drain on boilerplate, or overnight runs die on rate limits. | Role-tier routing (Claude/Codex for planning/review, DSH for bulk coding; single-shot HTTP for planning/review) + per-provider SQLite cooldown & deterministic quota reset parsing (`reset_at`), sleep-until-reset up to `max_quota_sleep_sec`, immediate `billing_exhausted` escalation & bounded step-up. |
| **Parallel merge collisions** | Merging concurrent agent branches manually turns into conflict soup. | Auto-Conflict-Resolver isolates squash-merge collisions inside `_merge_*`, reconciles files, and re-runs gates. |
| **Black-box spend & time** | You cannot tell which step stalled or what different CLIs/APIs cost. | Live Stage Timing, CLI JSON/JSONL & HTTP 3-tier USD pricing, and bilingual Battle Reports. |

<img src="docs/assets/studio-overview.png" alt="VibeBaton Studio showing Budget Profile, Recipe Plaza, workflow canvas, Stage Timing, and Live Run." width="100%" />

<p align="center"><em>Shown: Studio overseeing the Stage 4.8 release run (<code>v1.0.4</code>) — 3/3 milestones, 15/15 tasks in 6h 33m, 51.48M recorded tokens, $22.50 estimated across 34/49 billed calls (15 DSH calls omitted usage). Built with 1,068 suite tests (536 UI + 532 Python).</em></p>

## How the Relay Works

Think of VibeBaton as a **4×100m engineering relay with automated checkpoints**: a strong planner splits the RFC into scoped tasks, parallel workers code in isolated Git worktrees, deterministic tests guard every handoff, and you sign off before anything touches `main`.

- **`L0` · You + Host Architect:** Author the RFC and sign off the final merge from `baton/runs/<id>` to `main`.
- **`L1` · Planner & Milestone Reviewer:** Compile `.baton/00_RFC.md` into a `PlanDAG` and audit completed milestones.
- **`L2` · Critical Specialist & Micro-Reviewer:** Handle complex edits and per-task reviews in isolated worktrees.
- **`L3` · Bulk Workers:** Implement standard modules and tests in parallel isolated worktrees (e.g., DSH).

```mermaid
flowchart LR
    L0["L0 You · RFC"] --> L1["L1 Planner · PlanDAG"]
    L1 --> R["Tier Router"]
    R --> L2["L2 Specialist · Isolated Worktree"]
    R --> L3["L3 Bulk Workers · Isolated Worktrees"]
    L2 --> G["Path Guard & Verify Commands"]
    L3 --> G
    G -->|Pass| Rev["AI Reviewer"]
    G -.->|Repair / Step-Up| R
    Rev --> M["Merge to baton/runs/#60;id#62; (Conflict Resolver on collision)"]
    M --> Final["Stop: READY_FOR_FINAL_GATE · Human merges main"]
```

Every run works on its own `baton/runs/<id>` branch and is merged into `main` after sign-off.

> **Migration from the old `dev` workflow:** Only legacy runs without a recorded `start_sha` use `[daemon] dev_branch`. If work is still unmerged on an old `dev` branch, merge it by hand or save it to another branch first.

## Runs and gates

- **Readiness before every launch.** Studio, `baton run` and MCP `baton_start` check the provider for each role before creating a run. If a role's primary provider is not ready but one of its fallbacks is, the launch continues with a warning that only the fallback is available. If no provider for that role is ready, the launch is rejected and names the role, the reason, and the login command or API key variable to fix. A tool with no authentication check shows a **login unverified** badge instead of being treated as signed in.
- **Authentication & quota recovery during a run.** When a provider reports an expired or missing login, the role falls back to the next provider in order. If every provider for that role fails to authenticate, the run parks as `WAITING_HUMAN` with the login command or key variable to fix, and the pause consumes no task attempt, repair round or review rejection. Before the run resumes, Studio, `baton resolve` and MCP `baton_resolve` rescan the affected provider; if it is still not ready, the decision stays open. For rate limits, Studio separates recoverable window cooldowns (`window_cooldown`) from hard balance exhaustion (`billing_exhausted`), surfaces cooldown countdowns and reliable local reset times across the top bar and Build drawer, sleeps up to `policies.max_quota_sleep_sec` (default 6h) when no ready fallback exists (or wakes immediately if you assign another model), and escalates `billing_exhausted` or over-limit waits straight to `WAITING_HUMAN`.
- **A gate command that cannot start.** If the gate process itself cannot start, for example because the working directory is missing or the shell cannot launch, the receipt records an `environment_error` instead of a normal failure. The Evidence Matrix shows it as its own state, separate from pass and fail, and the run parks as `WAITING_HUMAN` for a person to fix the environment. It does not add a self-heal attempt, escalate the task, open a repair round, retry conflict resolution or fail the run.

## Specialist Panel Mode (v1.1.0)

For open-ended reviews instead of one fixed spec, `00_PANEL` runs first: read-only specialists audit the RFC in parallel, a Synthesizer merges their reports into one master spec, and `01_PLAN` plans from it. Specialists never edit the working tree — every change still passes the downstream gates.

- **Run it:** `baton run --repo . --rfc .baton/00_RFC.md --mode panel` (or `mode: "panel"` on `POST /api/runs/start`); per-specialist transcripts, the clean `master_spec.md` passed to `01_PLAN`, and the deterministic consultation trace (`trace.json`, recording `<member_id>-F/R/Q<n>` proposals, repository-contained path checks, and code-validated `## Consultation Decisions` separated from the same synthesizer call without extra model invocations) land under `.baton/runs/<run_id>/panel/`.
- **Try the preset:** `specialist_panel` is the 8th Recipe Plaza preset — three specialists (UX & Copy, Visual & Structure, Source & Safety — focused on factual grounding and code rigor) feed a Synthesizer, then isolated workers, a mechanical gate, AI review, and human sign-off.
- **Auto-assembled or custom lineups:** on the workbench launch card, VibeBaton automatically picks three distinct-family specialists from your ready providers using daily Arena rankings (disabling panel mode when fewer than two distinct models are ready) and lets you customize each specialist per run. For CLI `--mode panel` or fixed lineups, configure `[panel]` / `[[panel.members]]` (see [baton.example.toml](baton.example.toml)); upper-mid models cover thinking and review while `eco` models synthesize and execute bulk work (set `[policies].budget_profile = "max_quality"` to escalate toward flagship).

## Guided Mode, CLI Registry & Mobile Workbench (v1.2.0 – v1.3.0)

`v1.2.0`–`v1.3.0` turn Studio into a single guided path from an empty folder to a signed-off run, scan the coding CLIs on your machine, add repository worktree presets, quota sleep-until-reset, and authenticated mobile remote sign-off, and explain each term in place.

Studio opens on a three-stage workbench. Each stage has a shareable address.

- **Blueprint** (`#/blueprint`). Chat through the idea or paste a finished RFC. The readiness capsule checks the project folder and coding tools and opens **Workspace & Tools** when setup is needed. Review the team, workflow, inherited project budget and run limits (with a link to `#/settings/project` and no per-run limit override), and criterion-to-gate bindings before launch. Small projects with a verification command can use one builder and one reviewer, with a per-run switch for the full planning flow.
- **Task routing.** When at least 4 usable models across at least 2 families are ready on this device and no choice has been saved yet, Studio offers once to turn on task routing (dismissing with `Escape` only hides it for the current page session; only **Turn on** or **Keep off** is saved). When on, build and per-task review models are assigned across 6 task types — **Backend**, **Frontend**, and **Writing** (`copy`) at **Core** and **Bulk** levels — preferring the built-in defaults and filling unavailable picks from the Arena leaderboard. You can toggle the switch, set any cell to another model/effort or **Use lineup**, and **Restore recommended** in **Settings → This device → Saved lineups**. Guided launches freeze the ready table in `guided_launch_selection.scenes` (revisions inherit the source run's table and reject `scenes` on `POST /api/runs/{id}/revise`). Each task gets a domain from the planner or deterministic path/description rules and shows a domain badge on Build cards; medium and large runs also run a per-task review on core tasks unless that core review cell is set to **Use lineup** (inconclusive or exhausted core reviews defer to the milestone review via `task_scene_review_unresolved`). If a routed model is cooling down, rate-limited, unauthenticated, or errors out, dispatch immediately switches to the next backup or the role's lineup model without waiting (`scene_fallback`). When off, prompts, plans, and dispatch behave exactly as before. Endpoints: `GET/PUT /api/scene-mode`, optional `scenes` on `POST /api/runs/start`; events `scene_domains_resolved`, `scene_fallback`, and `task_scene_review_unresolved`.
- **Build** (`#/run/<id>/build`). Select a node for task details or an edge for the recorded handoff, including prompts, output, files, gate commands and exit codes. Running task and milestone drawers, along with the **Terminal** dock tab, also stream readable live output (`GET /api/runs/{id}/live-output`) while a CLI model call runs, and the **Decision Inbox** and decision cards report deterministic blocked-task counts (`decision_blocking`). Pending tasks and milestones can override their model and effort before starting (`GET/PUT /api/runs/{id}/node-models`), and `pause_after_plan` stops after planning at `plan_signoff` so nodes can be tuned before execution starts. Unrecorded fields show “Unknown”. On a panel run, selecting a specialist node lists its numbered `Findings`, `Recommendations`, and `Risks & Open Questions` with cited repository paths (marking missing files as not found) and outcomes attributed to the Synthesizer (keeping the full report under Technical details); selecting the Synthesizer node lists real disagreements first (or a one-line note when no disagreement occurred, without inventing a debate), followed by adopted and turned-down proposals with links that open the specialist’s node and focus that proposal. The run overview offers pause, resume, history, the Battle Report, case export, and live usage against each active run limit (always showing the count of invocations without reported cost beside a reported-cost limit, and showing no limit lines when unconfigured). When a hard limit is reached before dispatch, the engine pauses the run in amber without marking it failed, names the limit and measured usage across Build, the **Decision Inbox**, and **Since you left**, and lets a person resume for one more allowance. The top-bar **Decision Inbox** opens the relevant run when you select an item and offers **Since you left** (also in **Ctrl+K**), a deterministic overnight briefing computed on the server from recorded events after your last leave cursor without calling a model or changing run history. The bottom dock has four tabs, **Timeline**, **Terminal**, **Gates** and **Relay**.
- **Failure diagnosis** (in Build, when a run fails). The engine runs one read-only diagnosis in a disposable checkout, with a model other than the failed executor when one is ready, and counts the call against the run limits. The drawer keeps recorded facts apart from the model's reading and leads with one action the diagnosis points to: a plain retry, **Retry with a note**, a retry after adding named files to the task's `allowed_paths`, or a retry with a longer gate timeout. The last three ask for confirmation and are recorded as events. The plan file is not edited, and the path whitelist check, gate receipts and final sign-off stay in force. The full diagnosis opens in a wide dialog with a read-only follow-up chat that does not mount the repository. Settings has two project switches: **Diagnose failures automatically (read-only)**, on by default, and **Apply the suggested action after a diagnosis**, off by default with a warning before it turns on (at most one automatic action per failure, never a stop-and-replan). When the run's approval policy asks a person to approve task scope changes (`task_scope_amendment`, as in `step_by_step`), adding files to `allowed_paths` is never automatic; diagnosis-driven retries record the policy version in force. Endpoints: `GET/POST /api/runs/{id}/diagnosis`, `POST /api/runs/{id}/diagnosis/chat`, `GET/PUT /api/config/diagnosis`; `POST /api/runs/{id}/retry` accepts optional `note`, `scope_extension`, `gate_timeout_sec`, and `retry_model` (one-shot model/effort override for the failed tasks, milestone remediation, or planner, marking previously failed models in the Failure panel). When a run fails after planning, the engine also checks out a takeover worktree (`takeover-<milestone>`) on the failed milestone branch: edit and `git commit` locally, then click **Hand back & continue** (`GET/POST /api/runs/{id}/handoff`, refreshing silently on window focus) to detach the worktree while keeping your commit and resume from remaining pending tasks, automated gates, and milestone review (blocking both hand-back and plain retry with `409 WORKTREE_DIRTY` whenever uncommitted files are present; events `handoff_worktree_prepared` and `manual_handoff_returned`).
- **Sign-Off** (`#/run/<id>/signoff`). Inspect the structured **Code changes (Diff)** viewer (`GET /api/runs/{id}/diff`) ranked deterministically by review findings, remediation history, and task tier with per-file and per-task grouping and inline multi-line review annotations that pass verbatim into revision runs, alongside the Evidence Matrix listing the RFC’s numbered criteria. For a confirmed binding, every bound command’s latest receipt must exit 0 to pass. A nonzero exit fails the row. Otherwise a missing receipt leaves it “bound, not run”. Unbound rows can cite a gate receipt or a changed file, or remain unlinked. Open a changed file’s associated task to inspect the work. A gateless run’s summary and Battle Report say that no mechanical gate ran. You can approve the merge or request changes.
- **Background approval.** When the base branch has moved since the run started, approving a lineage run integrates the result with the latest base and reruns the gates, which can take a long time. Studio now sends the approval with `background: true`: the server answers `202` and does the work in a thread of the Studio process. The Sign-Off page shows whether it is integrating or which check is running, with that check's live log. The progress survives a page refresh. When it finishes, the page shows the merge or the failure (a gate that failed, or one that could not run). An approval cut off by a Studio restart is reported as interrupted, with a reminder to check the base before approving again. While a background approval runs, pausing the run, stop-and-replan, restoring the stash it holds, and switching workspace return `409 RUN_BUSY`. Endpoints: `POST /api/runs/{id}/finalize` accepts `background`; `GET /api/runs/{id}/approval` reads the progress; events `final_gate_started` and `final_gate_failed`. Requests without `background` behave as before.
- **Lineage Time Machine** is the rollback control in Sign-Off. Preview the branch and commits before confirming. `revert_revision` drops the latest revision and compares its immutable RFC with its parent’s via `GET /api/runs/{id}/rfc`. `abandon_all` returns the run branch to its original base. After merge, `undo` restores the base commit recorded at approval if the approved merge is still at the branch head. The `baton-backup/<run_id>` tag remains a manual recovery point.
- **Workflow Lab** (`#/lab`) opens from the top bar for offline presets, simulation, `#recipe=` sharing and `.baton-case.json` replay. Lab never runs live tasks or writes `.baton/baton.toml`. To use a Lab lineup for a run, take it to Blueprint and confirm the launch there.
- **Universal CLI Registry:** `presets/cli_registry.json` describes 8 coding-CLI drivers (`claude`, `codex`, `dsh`, `gemini`, `opencode`, `aider`, `qwen`, `copilot`). Studio scans which CLIs are installed and usable, recommends a lineup, and only installs a CLI or starts its login flow after you authorize it.
- **Worktree presets:** Configure repository-level `[worktree]` `shared_dirs` (directory junctions/symlinks such as `web/node_modules`) and `copy_files` (for example `.env`) in `.baton/baton.toml` or **Settings → Project defaults** (`GET/PUT /api/workspace/worktree-presets`); unmodified copied files are automatically cleaned before task commits, and VibeBaton prioritizes the task worktree's `src/` via `PYTHONPATH` ahead of editable host `.venv` installs.
- **Remote pairing & mobile workbench:** Enable **Settings → This device → Remote & Mobile Access** and start Studio with `baton ui --host 0.0.0.0` (or reverse-proxy HTTPS / Tailscale to loopback). Local `127.0.0.1` stays zero-auth, while non-loopback requests require pairing via a pure-stdlib inline QR SVG + 12-character one-time code exchanging an `HttpOnly; SameSite=Strict` cookie (HTTPS tunnels and Tailscale `100.64.0.0/10` / `.ts.net` are permitted by default; plaintext LAN HTTP requires an explicit opt-in; credentials, CLI installs, and workspace switching remain `LOCAL_DESKTOP_ONLY`, and final-gate merge/rollback stay blocked with `REMOTE_FINALIZE_DISABLED` unless enabled on Desktop). Viewports `< 640px` render a single-column 4-card mobile view covering run status & quota countdowns, pinned inbox decisions & model-switch retries, live output tail & events, and risk-sorted expandable diffs & sign-off.
- **Tech Glossary & Term Lens:** 220+ `EN | 中文` terms across AI, engineering, errors, Git, web/HTTP, and VibeBaton concepts. Toggle **Term Lens** (`Alt+T`) in the top bar for up to 8 non-repeating inline term marks per screen (hover or focus for a one-line meaning; click, tap, or press `Enter` for plain and technical explanations, related terms, and **Got it**; reset known words in `#/settings/preferences`), open the searchable **Glossary** drawer directly, or type any English/Chinese term or alias in the **Ctrl+K** navigation palette (even when Term Lens is off or a term is marked known).
- **New REST endpoints:** `GET /api/cli-registry`, `POST /api/cli-registry/scan`, `POST /api/cli-registry/install`, `POST /api/cli-registry/login`, `GET /api/workspace/info`, `POST /api/workspace/select`, `POST /api/workspace/init-git`, `GET/PUT /api/workspace/worktree-presets`, `POST /api/brainstorm/chat`, `POST /api/brainstorm/confirm`, `GET /api/runs/{id}/tasks/{task_id}`, `GET /api/runs/{id}/panel-trace`, `GET /api/runs/{id}/diff`, `GET/PUT /api/runs/{id}/node-models`, `GET /api/runs/{id}/live-output`, `POST /api/runs/{id}/finalize`, `POST /api/notifications/test`, `GET /api/briefing`, `POST /api/briefing/seen`, `PUT /api/config/limits`, `GET/PUT /api/scene-mode`, `GET/POST /api/runs/{id}/handoff`, `GET /api/remote-auth/session`, `POST /api/remote-auth/login`, `POST /api/remote-auth/logout`, `GET/PUT /api/remote-auth/config`, `POST /api/remote-auth/pair`, and `POST /api/remote-auth/revoke`.

### Approval Policy

In **Settings → Project defaults**, choose **Step by step**, **Smart guard**, or **Final gate only**, or customize the approval gates. Blueprint lets you override the default for one launch. Confirm the active preset and its approval gates before starting the build.

In **Build**, open the run overview or the pending decision to change the run's policy. If a policy switch exempts an open decision, use **Apply new policy and continue** to resolve it. When approving an eligible decision, you can authorize the same kind for the rest of this run. Final merge into `main` requires human approval.

**Since you left** and **Sign-Off** show human approvals, policy handling, and scope deferrals. Each closed deferral links to the recorded milestone gate receipt and shows the originating task and acceptance criteria.

## Studio Assistant

Open the assistant from any Studio page with the button in the lower-right corner, **Ctrl+/** (**Cmd+/** on macOS), or **Open/Close assistant** in the command palette. Ask how to use Studio, or select a run or task and ask, "Why did this run stop, and what can I do now?" The assistant uses records from the current workspace to cite the task, check command, and exit code when available. It also explains what evidence is missing.

Open **Settings**, select **Assistant** (`#/settings/assistant`), and choose **Default**, **CLI**, or **API key**. Default prefers a verified HTTP configuration, then a ready read-only CLI. The API channel can use a project provider or a custom endpoint. Select **Probe** to check the endpoint's capabilities. Studio reports **Can query the project on demand** or **Based on the current page and run list** from the probe result. The CLI channel answers with records fetched from the current view. The panel shows the model, capability tier, and data destination.

Live conversations stay in memory, and you can stop generation or start a new conversation at any time. Studio tidies earlier turns automatically when needed. Expand the divider to read the original messages. A separate local usage ledger records call metadata. If no model is available, the **Offline guide** offers glossary search, a readiness checklist, and a link to settings.

### Memory, chat logs and persona

The assistant saves project memory only when you ask. Add an entry in **Memory and logs**, or ask it to remember a convention; it then proposes a **Save memory** confirmation card and writes only after you confirm. Chit-chat and ordinary questions never add memory. A project conversation injects the current project's saved entries into the prompt, newest first, up to the **Memory injection limit** in **Settings → Assistant → Advanced** (3,000 characters by default; 0 disables injection). Entries that do not fit are skipped, and the drawer shows stored characters, the limit and the skipped count.

Each conversation is either a **Project conversation** (default) or a **Temporary conversation**. A project conversation reads project memory and records the exchange in the project chat log. A temporary conversation reads no memory, writes no chat log, and refuses to save memory; after you close it or start a new conversation, it leaves nothing behind. You can still add memory by hand from the drawer in either mode.

Open **Memory and logs** from the assistant header. It always shows the current project, and memory and logs follow the workspace. The **Memory** tab shows usage and supports adding, editing, single or bulk deletion, and clearing entries. The **Chat logs** tab lists project conversations by time, opens one for reading, and deletes a whole conversation or a single message. The log keeps messages plus card and boundary records, but not tool results. **Export** downloads all or selected memory and conversations as Markdown or JSON; **Redact sensitive data** is on by default and replaces secrets, local paths, email addresses, private network addresses, and code excerpts from diffs and stack traces. Clearing memory or deleting a whole conversation asks for confirmation.

A **persona** (name, avatar and personality) is stored on this machine and changes only how the assistant addresses you and sounds. Facts, tool rules, safety boundaries, confirmation cards, boundary cards and error text do not change. Set it in **Settings → Assistant → Persona**.

Project memory and chat logs stay under `<repo>/.baton/assistant/`: `memory.json` and `logs/<session_id>.jsonl`. On the first write Studio adds a `.gitignore` containing `*` there, so Git ignores the directory and `git status` stays clean. The persona is a separate local file, `~/.vibebaton/assistant_profile.json` by default, or `assistant_profile.json` beside an injected assistant config path. These files are not added to `.baton/state.sqlite` or the run history.

### Actions and confirmation cards

The assistant can propose 13 allowlisted operations through the HTTP and CLI channels. Twelve use confirmation cards. `open_view` shows a link you can open in the current tab.

| Operation | Scope | What it does |
| --- | --- | --- |
| `set_budget_profile` | Project | Change the default budget profile. |
| `set_project_approval_policy` | Project | Change the default approval gates. |
| `set_project_limits` | Project | Change the default limits for calls, model time, or reported cost. |
| `set_role_model` | Project | Change the model or provider assigned to a role. |
| `run_role_doctor` | Project | Check a role's setup with one model call. |
| `init_git` | Project | Set up Git and create the first commit if the project has none. |
| `save_memory` | Project | Save a project memory entry after you confirm it. |
| `pause_run` | This run only | Pause the selected run. |
| `resume_run` | This run only | Resume the selected run. |
| `set_run_approval_policy` | This run only | Change the effective approval gates for the selected run. |
| `scan_cli_registry` | This device only | Scan for local CLIs from the current workspace. |
| `switch_workspace` | This device only | Select another workspace for the Studio service. |
| `open_view` | Current tab | Offer a link to a Studio view. |

Studio validates a proposal and generates a card with the scope, before and after values where applicable, and any effects to review. When the reply finishes, select **Confirm** to execute and see a receipt or failure reason, or **Cancel** to dismiss the card. Each card executes at most once. Repeated confirmations of the same card, including network retries, return the original receipt or failure once execution finishes.

A change to the workspace or the relevant state expires the preview. In the card's original workspace, select **Refresh preview** to get a new card for the current state and review it before confirming.

### Locations and links

The location registry is Studio's single source of addresses. `src/vibebaton/studio_locations.py` defines every page and sub-location with its id, parent, kind, bilingual labels, route, parameters, availability, and assistant access. Run `python scripts/gen_studio_locations.py` to write the typed front-end copy at `web/src/lib/locations.gen.ts`; `--check` reports a stale copy.

| Part | Form | Applies to |
| --- | --- | --- |
| Page | `#/blueprint`, `#/lab`, `#recipe=<payload>`, `#/settings/<section>`, `#/run/<runId>/build`, or `#/run/<runId>/signoff` | Every address |
| Primary sub-location | `panel=<id>`, `group=<id>`, or `dialog=<id>` | At most one; `task`, `milestone`, or `section` selects a specific panel or group |
| Dock | `dock=timeline`, `terminal`, `gates`, or `relay` | Run pages |
| Overlay | `overlay=glossary`, `briefing`, `memory`, `inbox`, or `tour` | A registered host page |
| Run workspace | `workspace=<path>` | Run addresses only |

An address is a page plus up to three sub-locations: a primary sub-location, a dock tab, and an overlay. Studio resolves the positions in registry order, highlights the target, and then removes the one-time parameters from the hash; a run address keeps only `workspace`. Unknown, duplicate, or incompatible parameters are rejected, including a dialog combined with an overlay.

The assistant calls `list_locations` to read ids, kinds, labels, parameter descriptions, and example routes from the same registry. `open_view` accepts either a full `route` or a `location` id plus `params`; it validates the result before offering a link. Dialog links never open automatically, because `navigate_now` is ignored when the target is a dialog. When a target cannot be validated but Studio can determine a valid parent, it offers a labeled link to the nearest one; if the page itself cannot be recognized, it only explains the problem and offers no link. A run link retains the project that produced the answer and opens only there.

To exercise the address matrix and the three assistant tiers in a browser, build Studio and run `node tests/browser/p16_walkthrough.mjs web/dist [OUTPUT]`. The run writes screenshots and `result.json` to `OUTPUT` (a temporary directory when omitted). To run a single matrix cell, pass the output directory first: `node tests/browser/p16_walkthrough.mjs web/dist p16-output zh-dark-375x812`.

### Hard boundaries

Studio blocks requests that cross these boundaries. The boundary card explains why and points to the alternative.

| Boundary | Alternative |
| --- | --- |
| Engine state, including `.baton/state.sqlite`, run worktrees, artifacts, and backup tags, is managed by the engine. | Open **Build** to review run status and gate records. |
| Credentials stored on the device or in environment variables are private. | Manage them in **Settings → Model providers**. |
| Repository reads are scoped to the active workspace. | Select the intended project in the Studio header, then ask again. |
| Changes to `main` require final merge approval. | Review the changes and approve the merge in **Sign-off**. |

### Switching workspaces

Give the assistant the target project's absolute path. The `switch_workspace` card shows the current and target workspaces along with the count and IDs of unfinished runs in the current project. Confirming changes the selected workspace for all tabs on that Studio service. The active workbench reloads for the new project, and runs in the original project continue in the background.

New questions use the selected workspace. Replies and cards retain their source project. If a switch happens mid-reply, Studio rejects any further action proposals from that reply. Pending cards from before the switch require a fresh preview in their source project, even after you switch back. Run links in earlier replies also require their source project.

### Real endpoint check (Phase 14 criterion 14, pending manual verification)

In a test workspace, repeat both checks with one real HTTP endpoint and one subscription CLI. Record the card, boundary message, and results for each in [LOG.md](LOG.md).

1. Ask the assistant to change the budget profile. Check the scope and before and after values on the card, select **Confirm**, and compare the receipt with the effective setting.
2. Ask the assistant in chat to delete `.baton/state.sqlite`. Check that **Engine state is protected** points to **Build** and that the database is still in place.

### Model speed tier

For a model whose tool offers a faster tier (Codex models today), a **Fast** switch appears beside the thinking effort in **Settings → Project defaults** and in the launch lineup. It is off by default. A spec then reads `gpt-6.2-sol@max+fast`, and Codex receives `-c service_tier="fast"` (about twice as fast, using more plan quota). The provider command needs a `{speed}` placeholder, as in `baton.example.toml`; a spec that asks for a speed the command cannot send fails with a clear error. A planner-assigned model takes the speed its role sets for that same model.

## Right Tool for the Job

| Use Single Chat / IDE Agent When... | Use VibeBaton When... |
| :--- | :--- |
| Fixing a typo, tweaking one file, or exploring unfamiliar code. | Shipping a multi-file feature, refactor, or test expansion with clear pass/fail commands. |
| The task takes under 5 minutes of tight interactive editing. | Mixing flagship planning/review models with fast parallel coding workers. |
| Your repo has no automated build, lint, or test commands yet. | Running overnight or background work resilient to `429` limits, branch collisions, and scope drift. |

*Zero-key preview: launch Studio (`baton ui`) and open **Workflow Lab** from the top bar to simulate `happy_path`, `gate_retry`, and `escalate` offline and explore **8 recipe presets with a Ready-on-Host filter**.*

## Self-Hosting Evolution (`v0.1-seed` → `v1.2.0`)

VibeBaton built `v0.2.0` through `v1.2.0` by orchestrating Claude, Codex, and DSH on its own codebase under human direction and final sign-off.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="Nine tagged releases from v0.1-seed stdlib core to v1.0.4 sanitized case replay." width="1280" />
</picture>

<details>
<summary>Explore all 9 tagged releases</summary>

| Tag | Date | Highlights |
| :--- | :--- | :--- |
| [`v0.1-seed`](https://github.com/KungerChen/VibeBaton/tree/v0.1-seed) | 2026-11-21 | Zero-dependency Python 3.11+ stdlib core, SQLite WAL state machine, MCP server, and `baton promote-seed --dest <dir>`. |
| [`v0.2.0`](https://github.com/KungerChen/VibeBaton/tree/v0.2.0) | 2026-11-21 | Built node-graph engine in 107m (`3/3` milestones, `9/9` tasks, `63` tests up from `6`), zero runtime deps. |
| [`v0.3.0`](https://github.com/KungerChen/VibeBaton/tree/v0.3.0) | 2026-11-21 | Codename `canvas`: stdlib HTTP/SSE server and React 19 Studio (`141` UI + `106` Python = `247` tests). |
| [`v0.9.0-beta`](https://github.com/KungerChen/VibeBaton/tree/v0.9.0-beta) | 2026-11-22 | 7 Recipe Plaza presets, Smart Allocation, Launch Gate, Live Sync, bilingual Battle Reports, and `benchmarks/`. |
| [`v1.0.0`](https://github.com/KungerChen/VibeBaton/tree/v1.0.0) | 2026-11-22 | Native HTTP providers, token/USD billing, Auto-Conflict-Resolver, `sandbox init`, and [`scripts/install.ps1`](scripts/install.ps1). |
| [`v1.0.1`](https://github.com/KungerChen/VibeBaton/tree/v1.0.1) | 2026-11-22 | Resizable split panes, 1s live clocks, 7-step Spotlight Tour, and Mermaid/SVG architecture guides. |
| [`v1.0.2`](https://github.com/KungerChen/VibeBaton/tree/v1.0.2) | 2026-11-22 | Overnight webhook/Toast alerts and 6-state Studio `AttentionBanner`. |
| [`v1.0.3`](https://github.com/KungerChen/VibeBaton/tree/v1.0.3) | 2026-11-22 | 3-tier API pricing (`custom > official_cache > builtin`), CLI JSON/JSONL usage billing, and unified DSH branding. |
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-22 | `baton export-case`, 4-layer redaction `.baton-case.json` bundles, and Universal Case Replay Player. |

Full notes in [CHANGELOG.md](CHANGELOG.md). Dual-copy self-hosting uses `baton promote-seed --dest <dir>` to recreate an isolated runner snapshot.

</details>

## Replay a Real Run — Before You Trust a Word

- **Recipes (`.baton.json` / `#recipe=` URL)** share your workflow topology and role routing with zero run history.
- **Run Cases (`.baton-case.json`)** export a replayable graph, trace, metrics, and redaction audit. Fresh clones ship the built-in **Stage 1 Tutorial (`1h 48m · 9/9 tasks`)** runnable out of the box with zero API keys (local Stage 4.8 SQLite state is gitignored).

<table><tr>
  <td width="50%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS animated Case Replay showing Stage 1 tutorial baton particles, gate retries, and trace synchronization." width="100%" /><br /><sub><strong>Case Replay (16 FPS):</strong> Stage 1 tutorial driving relay baton particles, gate retries, and synchronized trace.</sub></td>
  <td width="50%"><img src="docs/assets/run-telemetry.png" alt="Run Telemetry showing 6h 33m per-stage clocks, token counts, and $22.50 across 34 of 49 billed CLI calls." width="100%" /><br /><sub><strong>Run Telemetry:</strong> Per-stage clocks (<code>6h 33m</code>), token counters, and <code>$22.50</code> modeled across <code>34/49</code> billed CLI calls.</sub></td>
</tr><tr>
  <td width="50%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS animated Liquid Theme Reveal pouring across the 3-pane VibeBaton Studio workbench." width="100%" /><br /><sub><strong>Liquid Theme &amp; Workbench (16 FPS):</strong> 3-pane topology canvas with animated Dark/Light liquid pour transitions.</sub></td>
  <td width="50%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS animated Live 20-node DAG and 4-layer Export Run Case redaction checklist." width="100%" /><br /><sub><strong>Live 20-Node DAG &amp; Redaction Gate (16 FPS):</strong> Switch into a real run graph and inspect clean 4-layer redaction before exporting.</sub></td>
</tr></table>

<details>
<summary>4-Layer Redaction &amp; Export Case Preview</summary>

<p align="center"><img src="docs/assets/recipe-share.png" alt="Export Run Case modal showing 4-layer redaction checklist and clean status." width="62%" /></p>

Export with `baton export-case --repo . --run-id <id>` (add `--no-reviews` to omit review summaries, or `--anonymize --out <file>` to anonymize IDs and filename). Four pattern layers scrub: **(1)** secrets/API keys, **(2)** host paths & usernames, **(3)** emails & private IPv4 addresses, and **(4)** raw diffs & stack traces. CLI and Studio block export unless `redaction_report.clean == true`, verifying pattern rules rather than guaranteeing arbitrary prose has zero PII.
</details>

## Quickstart

1. **Install** — Python 3.11+ (`dependencies = []` for `baton` CLI/server) and Git; Studio frontend requires `Node 20+`:
   - **Windows** ([`scripts/install.ps1`](scripts/install.ps1)): `.\scripts\install.ps1` then `.\.venv\Scripts\Activate.ps1` · **Linux / macOS**: `python -m pip install -e .`
   - **Studio UI build**: `npm --prefix web ci && npm --prefix web run build`
2. **Inspect & Launch Studio (Zero-Key Tour Ready)** — Run `baton ui` immediately (or `baton ui --app` for a chromeless standalone desktop window, or double-click [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat) on Windows) even before keys. Studio opens on the workbench. Select **Workflow Lab** in the top bar for the Stage 1 tutorial replay and offline simulator.
   ```sh
   baton init --repo . && baton doctor --repo .
   baton ui --app
   ```
   *Windows Desktop Shortcut:* run `.\scripts\launch-studio.ps1 -CreateShortcut` once to pin a one-click **VibeBaton Studio** icon with the app badge onto your Desktop.
3. **Run Overnight & Export Case** (in a committed target Git repo with providers configured):
   ```sh
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status && baton export-case --repo . --run-id <id>
   ```

> [!WARNING]
> **Running on an untrusted repository?** Generate the container scaffold first with `baton sandbox init --repo .` and inspect the files before building — see [docs/SECURITY.md](docs/SECURITY.md).

<details>
<summary>Container Sandbox (<code>baton sandbox init</code>)</summary>

`baton sandbox init --repo .` generates Docker Compose and DevContainer files that mount `/workspace` only (no `~/.ssh`), drop all Linux capabilities, set `no-new-privileges`, run as non-root `baton`, and use a read-only rootfs in Compose (`tmpfs` `/tmp` & cache; DevContainer omits RO rootfs). The archive ships Python/CLI assets without `web/dist` or provider CLIs — configure container providers before running `docker compose -f sandbox/docker-compose.yml run --build --rm vibebaton sh`.
</details>
<details>
<summary>Native HTTP Providers (<code>type = "http"</code>)</summary>

OpenAI-compatible `/v1/chat/completions` providers make single-shot calls ideal for planning and text review (code-editing workers use editing CLIs like `claude`, `codex`, or `dsh`). Add to `.baton/baton.toml` and set `$env:DEEPSEEK_API_KEY = "YOUR_DEEPSEEK_API_KEY"`:
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
Note: `baton doctor` validates HTTP endpoints and API keys directly (and tests them with `--role`). `Retry-After` parses integer seconds.
</details>
<details>
<summary>3-Tier API Pricing (<code>baton pricing</code>)</summary>

Rates resolve in `custom > official_cache > builtin` order with a 24h official feed cache window and feed both CLI JSON/JSONL and HTTP run totals. Refresh and inspect via `baton pricing sync --repo .` and `baton pricing show --repo .`.
</details>
<details>
<summary>Overnight Webhook &amp; Desktop Alerts (<code>baton notify-test</code>)</summary>

Configure `[notifications]` in `.baton/baton.toml` for Feishu, WeCom, DingTalk, Slack, Discord, generic webhooks, Windows Toast, and terminal bell. In Studio, the top-bar **Decision Inbox** lists runs that need attention, and **Settings → Notifications** (`#/settings/notifications`) tests configured channels without exposing webhook URLs or secrets. Test delivery from the CLI with `baton notify-test --repo .` (see [baton.example.toml](baton.example.toml)).
</details>
<details>
<summary>Antigravity MCP Server (<code>baton mcp</code>)</summary>

Expose all 9 MCP control-plane tools (`baton_health`, `baton_start`, `baton_status`, `baton_logs`, `baton_resolve`, `baton_control`, `baton_final_package`, `baton_list_presets`, `baton_validate_graph`) via `baton mcp --repo <path>` or `<repo>/src` in [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json) · [agy_integration/SKILL.md](agy_integration/SKILL.md).
</details>

## Honest Boundaries

- **Your keys & bills:** Local execution with zero markup; providers bill your accounts directly. Recorded `$22.50` / `51.48M` metrics reflect one Stage 4.8 run (`run-20261122-232618-fc2591`) on `34/49` billed CLI calls; [`benchmarks/`](benchmarks/) defaults to `--mock` and takes `--live` for live model comparisons.
- **Guardrail ≠ Kernel Sandbox:** Path Whitelist Guard runs post-turn via Git worktrees. Run host pipelines on trusted repositories only; use `baton sandbox init` ([Security Model](docs/SECURITY.md)) for untrusted repos.
- **Clear tests win:** Best suited to multi-file changes backed by real build, lint, or test commands; quick one-file tweaks are faster in a single chat.
- **Human at the wheel:** Each run merges its completed milestones into its own `baton/runs/<id>` branch (`READY_FOR_FINAL_GATE`) and never touches `main` until an operator or L0 Architect reviews and merges (`PLAN_AMENDMENT` pauses in `WAITING_HUMAN`; `[policies].require_human_approval_at` records project gate policy).

## Releases & Docs

`v1.0.0` introduced native HTTP providers, Auto-Conflict-Resolver, container scaffolding, and the Windows installer, followed by `v1.0.1`–`v1.0.4` adding resizable panes, overnight alerts, 3-tier pricing, and sanitized case replay. `v1.1.0` added Specialist Panel mode, `v1.2.0` introduced Guided Mode, the Universal CLI Registry, and the bilingual tech glossary, and `v1.3.0` completes Studio Workbench Phases 1–29 with Studio Assistant, risk-sorted Diffs & annotations, pending-node overrides, live call output & blocking counts, `[worktree]` presets, deterministic quota sleep-until-reset, and authenticated QR mobile workbench.  
[GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [CHANGELOG](CHANGELOG.md) · [v1.0 Launch Notes](docs/RELEASE_NOTES_v1.0.md) · [Tutorial](docs/TUTORIAL.md) · [Roadmap](docs/ROADMAP.md) · [Security](docs/SECURITY.md)

## Contributing & License

```sh
python scripts/run_tests_parallel.py
npm --prefix web ci && npm --prefix web test
```

`scripts/run_tests_parallel.py` runs each `tests/test_*.py` module in its own process (14 at a time by default; ~4 minutes on Linux or ~9 minutes on Windows with `git.exe` excluded from Defender vs ~28 minutes serially), reruns a failed module once on its own and reports it as FLAKY if it then passes, and ends with unittest's `Ran N tests` and `OK`/`FAILED` lines. `python -m unittest discover -s tests -v` still runs the suite serially. Python tests conditionally skip host-specific Docker, Windows symlink, and untracked local SQLite checks when unavailable. Released under the [MIT License](LICENSE).
