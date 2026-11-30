> Archived 2026-11-30: this was the active RFC (`.baton/00_RFC.md`) for Studio Workbench Phase 6, delivered in full; superseded by the Phase 7 RFC. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 6: Overnight Briefing

## Goals

When a user comes back to the Studio after a night or a meeting, one view answers "what happened since I left" exactly, for every recent run, without a model writing a summary. The briefing is derived from recorded events and the inbox only. It points to places; it approves nothing and changes no run.

1. **A recorded moment of leaving**:
   - The Studio records when the user leaves: when the page is hidden or closed, the server stores a reading cursor for the current workspace, which is the time and the ID of the newest recorded event at that moment.
   - The cursor also moves when the user chooses "Mark as read" in the briefing, for one run or for all of them. It never moves backwards and never moves for any other reason.
   - The cursor is kept in a user-level file next to the dismissed-alerts file, per workspace. It is not written to the project, to the database or to the run's events: reading never changes a run's history.
   - If the page closes without the leave being recorded, the cursor stays at the earlier moment and the briefing simply covers more; it always states the moment it counts from.
2. **An exact digest per run**, computed on the server from all recorded events after the cursor, however many there are:
   - Which runs are covered: the same recent-runs window the inbox uses, and only runs that have at least one event after the cursor.
   - Per run: the run ID, its recorded status now, the number of events and the time of the first and last one.
   - Counts by fixed groups: run status changes (completed, failed, paused, resumed), milestones passed and rejected, tasks passed, failed and escalated, gate receipts with exit code 0 and with a non-zero exit code, decisions resolved by a person, and "other events" for every kind not named here, so nothing is dropped silently.
   - Notable events listed one by one in time order, at most twenty per run, with the exact total stated when there are more: run failed, run completed, run paused, milestone rejected, task failed, task escalated, a failed gate receipt.
   - What is waiting now for that run, taken from the inbox, with the same target the inbox opens.
3. **The briefing view in the Studio**:
   - One dialog titled "Since you left", opened from the inbox and from a new command in the `Ctrl+K` palette. It follows the rule of at most one overlay at a time. It never opens by itself.
   - When the digest holds a notable event or a waiting item, the inbox button carries a "since you left" mark with text, not colour alone.
   - The heading states the moment the briefing counts from, as a date and time. With no cursor recorded yet, the view says that no earlier visit is recorded and shows no digest.
   - Each run is one block: status, counts, notable events, waiting items. Runs with a failure or a waiting item come first, then the rest by latest event. A run block opens the run at Build or Sign-Off by the same rule the inbox uses; a waiting item opens where the inbox opens it.
   - Event names use the existing bilingual event labels. Status colours follow the Phase 4 tokens: green only for a gate receipt whose exit code is 0, red for failures, amber for waiting, each with text.
   - "Mark as read" on a run block and "Mark all as read" in the heading move the cursor and remove what was read from the view.
   - With no server connected, there is no briefing entry.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- No change to the SQLite schema, the PlanDAG schema, the guided session file format, the stage enum or the format of `baton.toml`. The briefing only reads the database. Existing CLI commands, MCP tools and databases keep working.
- The backend additions are exactly: one read endpoint for the digest, one write endpoint for the cursor, the pure function that derives the digest, and the cursor file. The cursor endpoint takes no event ID from the browser; the server reads the newest event ID itself.
- The digest is deterministic: the same events and the same cursor give the same digest. No model call, no generated sentence, no estimate. Every number is a count of recorded events, and every listed event exists in the database.
- Honest displays stay: a count of zero is shown as zero; an event kind the briefing does not know is counted under "other events"; cost is not shown in the briefing; a run with no gate receipts shows no green.
- The briefing contains no control that starts, pauses, resumes, aborts, merges or reverts a run or answers a decision. Decisions are still submitted at their gate or at Sign-Off.
- The cursor file is user-level state: it holds workspace paths, run IDs, event IDs and times only. It is written atomically, bounded in size, and a missing or unreadable file is treated as "no cursor", not as an error.
- The timeline keeps its latest-200 window; exactness comes from the server-side digest, not from loading more events into the page.
- The inbox keeps its behaviour and its window; `derive_inbox` output stays compatible.
- The palette keeps its rules: the new command only opens the briefing; the palette directory still makes no client call.
- Type sizes, weights and colours come from the Phase 4 tokens; no briefing text is auto-matched by the Term Lens outside a term scope.
- The `LiveRunPanel` inventory test, `movedControlsInventory.test.ts`, `oldShellRemoval.test.ts`, `guidedLoop.test.ts`, the Term Lens tests and the palette tests keep passing.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; briefing copy uses plain words.
- Do not change `web/package-lock.json`.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- Later work, each with its own RFC: the hard-limit circuit breaker and the full panel-consultation trace.
- A model-written summary, a "what to do next" suggestion, or any ranking by guessed importance.
- Cost, token or duration deltas in the briefing; cost forecasts.
- Sending the briefing by email, webhook or desktop notification; a scheduled morning report; a `baton` CLI command or MCP tool for the briefing.
- Loading events beyond the latest 200 into the timeline, an event search, and paging through history.
- Syncing the cursor between machines or user accounts; a cursor per browser.
- Opening the briefing automatically, and any always-on panel.
- Runs outside the inbox's recent-runs window; workspaces other than the current one.
- Changing how the inbox, the attention alerts or the dismissed-alerts list work.

## Architecture & Deliverables

- **Milestone 1 - Cursor and digest on the server**:
  - `src/vibebaton/report.py`: `derive_briefing(store, cursor, ...)`, a pure function next to `derive_inbox` that returns the digest described in Goal 2.
  - `src/vibebaton/web_server.py`: the cursor file helpers beside the dismissed-alerts helpers; `GET /api/briefing`, which returns the cursor moment and the digest; `POST /api/briefing/seen`, which records a leave or a "mark as read" for all runs or one run.
  - `src/vibebaton/db.py`: at most one read-only query helper for events after an ID; no schema change.
  - `tests/`: exact counts for a run with more than 200 events after the cursor, compared with a direct count; every named group; unknown kinds under "other events"; the twenty-event cap with the true total; runs without new events left out; no cursor; a cursor that never moves backwards; "mark as read" for one run leaving the others; a corrupt cursor file; the file never containing more than the listed fields; no event written by either endpoint.
- **Milestone 2 - Briefing view**:
  - `web/src/api/client.ts`: the two calls; `web/src/components/guided/` (new files): the briefing dialog and its run block; `DecisionInbox.tsx`: the entry and the mark; `web/src/components/palette/`: one navigation command; `web/src/App.tsx`: recording a leave on `visibilitychange` to hidden and on `pagehide`, with a request that survives the page closing.
  - `vitest`: the heading states the cursor moment; the empty and no-cursor states; ordering of run blocks; counts and notable events rendered from a fixture digest; a run block and a waiting item open the same routes as the inbox; "mark as read" calls and their effect; the mark on the inbox button; one overlay at a time; no briefing entry without a server; no run-changing control in the briefing files; the leave is recorded once per hide.
- **Milestone 3 - Release walkthrough and documents**:
  - A browser walkthrough in a throwaway repository with a run of more than 200 events after the cursor, by keyboard only and at 375 px with touch emulation, in both themes and both languages; fixes for what it finds; README and tutorial facts brought up to date; `docs/STUDIO_MASTER_PLAN.md` assumption 6 marked with what was found.

## Verification & Acceptance Criteria

1. Hiding or closing the Studio page records the cursor for the current workspace on the server; reopening the Studio shows "Since you left" counting from that moment, stated as a date and time.
2. For a run with more than 200 recorded events after the cursor, every count in the digest equals a direct count of those events in the database, and the event total and first and last times are exact.
3. Every event after the cursor is counted in exactly one group; a kind the briefing does not name is counted under "other events".
4. Notable events are listed in time order, at most twenty per run, and the true total is stated when there are more; every listed event exists in the database.
5. The briefing covers only runs in the inbox's recent-runs window that have an event after the cursor; waiting items shown for a run are the inbox's items for that run and open the same place.
6. With no cursor recorded, the briefing says so and shows no digest; a missing or unreadable cursor file gives the same result and no error.
7. "Mark as read" on one run removes that run's digest and leaves the others; "Mark all as read" empties the briefing; the cursor never moves backwards.
8. Neither endpoint writes an event or changes a run; the cursor file sits beside the dismissed-alerts file, holds only workspace paths, run IDs, event IDs and times, and nothing is written to the project or the database.
9. The briefing opens only from the inbox and from the palette command, never by itself; opening it closes any other overlay; with no server connected, there is no briefing entry.
10. The inbox button shows the "since you left" mark, with text, exactly when the digest holds a notable event or a waiting item.
11. Run blocks with a failure or a waiting item come first; a run block opens Build or Sign-Off by the inbox's rule; green appears only on a gate receipt whose exit code is 0, and no cost is shown.
12. The briefing files contain no control that starts, pauses, resumes, aborts, merges or reverts a run or answers a decision, and the digest contains no model-written text.
13. The inbox, the timeline's latest-200 window, the palette, the Term Lens and the settings centre behave as before; the listed inventory and scan tests still pass.
14. With the keyboard only, and at 375 px with touch input, a user opens the briefing, reads a run block, opens a waiting item and marks a run as read, in both themes and both languages, without horizontal scrolling of the page.
15. No change to the SQLite schema, `schemas.py` or `web/package-lock.json`.
16. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart; the model CLIs may be stand-ins, and the run with more than 200 events may be produced by a stand-in, so no paid model run is needed to accept this phase. Recording a leave when the page closes is checked in a Chromium browser; a check in the desktop shell or another browser is reported separately if it is done.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Each item gets its own RFC, drafted from `docs/STUDIO_MASTER_PLAN.md` section 8.3, after the previous one is accepted. Before a new RFC replaces this file, archive this one under `docs/`.

| Order | Deliverable | Release gate | Must be settled first |
| --- | --- | --- | --- |
| 1 | Hard-limit circuit breaker: pause at a limit on duration, rounds or reported cost | A run pauses at each limit and says which one | A verified metering source and the engine's actual stop behaviour |
| 2 | Full panel-consultation trace: structured proposals, sources and what was adopted | The trace shows only recorded items | The backend records the consultation in a structured form |

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
