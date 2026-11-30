> Archived 2026-11-30: this was the active RFC (`.baton/00_RFC.md`) for Studio Workbench Phase 7, delivered in full; superseded by the Phase 8 RFC. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 7: Hard-Limit Circuit Breaker

## Goals

Let a user set hard limits on what a run may use, so an unattended run cannot keep working past them. When a limit is reached, the run pauses the same way the Pause button pauses it, says which limit, and waits for a person. Limits apply only to quantities that are recorded exactly; nothing is estimated or forecast.

1. **Three limits, each on a recorded quantity**:
   - Model invocations: the number of `role_invoked` events.
   - Model working time: the sum of `duration_sec` reported by `role_completed` events. This is time models spent working, not time on the clock: time paused, waiting for a person or cooling down does not count.
   - Reported cost: the same cost total the Build stage already shows, which adds up only the invocations that reported a cost.
   - Each limit is optional. With no limit set, which is the default, a run behaves exactly as it does today.
2. **Limits are a project default**:
   - They live in an optional `[limits]` table in `baton.toml`: `max_invocations`, `max_model_minutes` and `max_reported_cost_usd`. A missing table, a missing key or a value of 0 means no limit.
   - The limits in force are read when a run starts and each time it is resumed, and are recorded in an event at that moment, so every display shows the limits the run is actually held to. A change to the project default takes effect at the next start or resume.
   - There is no per-run override at launch.
3. **The breaker in the engine**:
   - Before each model invocation is dispatched, the engine compares the recorded usage with the limits in force. The check runs in the engine, so it holds for runs started from the Studio, the CLI and the MCP tools alike.
   - When a limit is reached, the engine does not dispatch the invocation, sets the run to the existing paused state, records one `limit_reached` event with the limit's name, its value and the measured usage, and raises one attention item through the existing notifier.
   - The pause goes through the existing pause path: what a person's Pause does to invocations already running is what the breaker does.
   - The invocation limit is never exceeded. The time and cost limits can be exceeded by what the invocations already running report, because those two quantities are only known when an invocation completes; the event records the measured value as it is.
   - The breaker never fails, aborts, merges or reverts a run, and never resumes one.
4. **Resuming after a limit**:
   - Only a person resumes. A resume after a limit pause grants one more allowance of the same size: usage is then counted from that resume. The baseline is derived from recorded events, so the count is the same for every reader.
   - If the project default was changed in the meantime, the new value is the allowance granted.
   - If the limit that paused the run has since been removed, the resume simply continues without it.
5. **Honest displays in the Studio**:
   - Settings centre, project configuration: a "Run limits" group with the three fields, labelled "Project default", saved to `baton.toml`.
   - Launch card: the limits shown as inherited project values with a link to the settings centre, next to the budget; no control to change them for one run.
   - Build stage: usage against each limit in force, for example "37 of 50 invocations". Next to the cost limit, the number of invocations that reported no cost is always shown, and the limit is described as a limit on reported cost.
   - When a limit pauses a run: the run page and the inbox name the limit, its value and the measured usage, in amber with text, as an item waiting for a person. The resume control states the allowance it grants, for example "Resume and allow 50 more invocations".
   - The overnight briefing lists a limit pause among its notable events.
   - With no limit set, no usage-against-limit line is shown and nothing suggests a limit exists.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- No change to the SQLite schema, the PlanDAG schema, the guided session file format or the stage enum. A limit pause uses the existing paused status; the only new records are two event kinds, one for the limits in force and one for a limit reached.
- `baton.toml` gains only the optional `[limits]` table. Every existing configuration file stays valid and gives today's behaviour. Negative or non-numeric values are rejected when the configuration is loaded, with a message that names the key.
- Usage is computed by one pure function from recorded events, and the engine, the API and the Studio all use it. The same events and limits always give the same result. No model call, no estimate, no pricing-table guess for an invocation that reported no cost.
- The breaker only adds a pause. It does not change the order of work, the pause and resume paths, the stop-for-replan path, cooldown handling, self-heal and review limits, or the per-invocation stall and hard timeouts.
- A run paused by a person and a run paused by a limit stay distinguishable from recorded events alone.
- Existing CLI commands and MCP tools keep their names, arguments and output shape; a limit pause appears to them as a paused run.
- Honest displays stay: cost that was not reported is shown as not reported and is never counted towards the limit; green appears only with a receipt whose exit code is 0; a limit pause is amber, not red, and is never shown as a failure.
- The Studio changes project limits only in the settings centre under "Project default". The Lab writes nothing to the project.
- The briefing stays deterministic and the palette still makes no client call and holds no command that changes a run.
- Type sizes, weights and colours come from the Phase 4 tokens. The listed inventory and scan tests of earlier phases keep passing.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; limit copy uses plain words.
- Do not change `web/package-lock.json`.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- Later work with its own RFC: the full panel-consultation trace.
- Per-run limits chosen at launch, and limits per task, milestone, role or model.
- A limit on wall-clock time or a deadline such as "stop at 7 am"; a limit on tokens.
- Cost forecasts, warnings before a limit is reached, and estimating the cost of invocations that reported none.
- Automatic resume, automatic abort or failure at a limit, and escalating to a cheaper model at a limit.
- Interrupting an invocation in a way the Pause button does not.
- Changing the budget profile, the allocation of models, or the cooldown behaviour.
- New CLI commands or MCP tools for limits.

## Architecture & Deliverables

- **Milestone 1 - Metering and the breaker**:
  - `src/vibebaton/config.py`: the optional `[limits]` table with validation.
  - `src/vibebaton/report.py`: the pure usage function (invocations, model working time, reported cost and the number of invocations without a reported cost, counted from the baseline) and the limit-pause attention item, so the inbox and the briefing carry it.
  - `src/vibebaton/engine.py`: recording the limits in force at start and resume, the check before dispatch in the role invocation path, and the pause with its `limit_reached` event.
  - `tests/`: no limits gives unchanged behaviour; each limit pauses at the right point and names itself; the invocation limit is never exceeded; time and cost are counted only from completed invocations and unreported cost is not counted; the baseline after a resume; a changed and a removed limit at resume; a person's pause stays distinct from a limit pause; the breaker never fails or resumes a run; invalid configuration values; the usage function agreeing with the telemetry totals.
- **Milestone 2 - Limits in the Studio**:
  - `src/vibebaton/web_server.py`: reading and saving the project limits beside the existing budget configuration route, and usage with the limits in force in the run snapshot.
  - `web/src/components/settings/`: the "Run limits" group; `web/src/components/guided/`: the inherited values on the launch card, usage against limits on the Build stage, the limit-pause notice and the resume label; the briefing and the inbox show the new item.
  - `tests/` and `vitest`: saving and reading limits; the scope label; no per-run control on the launch card; usage lines only when a limit is in force; the unreported-invocation count beside the cost limit; the notice naming limit, value and usage; the resume label stating the allowance; amber with text and no failure styling; the briefing listing a limit pause.
- **Milestone 3 - Release walkthrough and documents**:
  - A browser walkthrough in a throwaway repository with stand-in model CLIs that report durations and costs: one run paused by each limit, resumed once, by keyboard only and at 375 px with touch emulation, in both themes and both languages; fixes for what it finds; README, tutorial and the example `baton.toml` brought up to date; `docs/STUDIO_MASTER_PLAN.md` section 8.3 marked with what was verified about metering and stopping.

## Verification & Acceptance Criteria

1. With no `[limits]` table, or with every value 0, a run dispatches, pauses, resumes and finishes exactly as before this phase, and records no limit event.
2. With `max_invocations` set to N, the run pauses before invocation N+1 is dispatched, and the number of `role_invoked` events since the baseline never exceeds N.
3. With `max_model_minutes` set, the run pauses at the first check where the summed `duration_sec` of completed invocations since the baseline has reached the limit; time spent paused, waiting for a person or cooling down is not counted.
4. With `max_reported_cost_usd` set, the run pauses at the first check where the reported cost since the baseline has reached the limit; an invocation that reported no cost adds nothing, and the cost counted equals the total the Build stage shows.
5. A limit pause records one `limit_reached` event with the limit's name, its value and the measured usage, sets the existing paused status, raises one attention item, and never marks the run failed, aborted or completed.
6. A run paused by a limit and a run paused by a person are told apart from recorded events alone, and each is shown as what it is.
7. After a limit pause, only a person's resume continues the run; the resume grants one more allowance counted from that resume, and the run pauses again when that allowance is used.
8. Limits are read at start and at each resume and recorded in an event; a changed project default applies from the next resume, and a removed limit no longer pauses the run.
9. The breaker holds for a run started from the Studio and for one started from the CLI, with the same events recorded.
10. Invalid limit values are rejected when the configuration is loaded, naming the key; every configuration file that was valid before this phase is still valid.
11. The settings centre shows the three limits under "Project default", saves them to `baton.toml` and reads them back; the launch card shows them as inherited values with a link to settings and offers no way to change them for one run.
12. On the Build stage, usage against each limit in force is shown and equals the usage function's result; beside the cost limit the number of invocations without a reported cost is shown; with no limit in force, no such line appears.
13. When a limit pauses a run, the run page and the inbox name the limit, its value and the measured usage in amber with text, the resume control states the allowance it grants, and the briefing lists the pause among notable events.
14. The usage function is deterministic, makes no model call and estimates nothing; the engine, the API and the Studio show the same numbers for the same run.
15. With the keyboard only, and at 375 px with touch input, a user sets a limit, sees a run pause at it, reads which limit it was and resumes, in both themes and both languages.
16. No change to the SQLite schema, `schemas.py`, the stage enum or `web/package-lock.json`; the inventory and scan tests of earlier phases still pass.
17. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart. The model CLIs are stand-ins that report fixed durations and costs, so no paid model run is needed to accept this phase; a run with real model CLIs is reported separately if it is done.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Each item gets its own RFC, drafted from `docs/STUDIO_MASTER_PLAN.md` section 8.3, after the previous one is accepted. Before a new RFC replaces this file, archive this one under `docs/`.

| Order | Deliverable | Release gate | Must be settled first |
| --- | --- | --- | --- |
| 1 | Full panel-consultation trace: structured proposals, sources and what was adopted | The trace shows only recorded items | The backend records the consultation in a structured form |

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
