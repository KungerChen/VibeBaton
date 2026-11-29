> Archived 2026-11-29: this was the active RFC (`.baton/00_RFC.md`) for Studio Workbench Phase 3, delivered in full; superseded by the Phase 4 RFC. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 3: Lab Isolation, Evidence Binding and Old Shell Removal

## Goals

Finish the move to one workbench: the old Pro three-column view becomes the Lab, a simulation and recipe tool that cannot touch a real run or the project; every view has an address; acceptance criteria can be bound to gate commands by a model proposal that a person confirms; rollback, pending decisions and relay timing each get one surface built from recorded facts; and the old two-mode shell is deleted last, after all four release journeys pass.

1. **Confirmed criterion bindings** (from `docs/SPEC_EVIDENCE_BINDING_AND_CLI_PANEL.md`, part 1): a link between an acceptance criterion and gate commands becomes a recorded fact that a person confirmed.
   - Before launch, a model reads the numbered acceptance criteria of the RFC and its verification commands and proposes, per criterion, the commands that check it. The launch confirmation shows this table expanded by default; the user can change the commands of a row, clear a row ("no binding, checked by a person") or launch as it is. Launching with the table shown is the confirmation. A failed or unavailable proposal leaves the table empty and never blocks the launch.
   - The confirmed bindings travel with the launch request and are recorded in the `guided_launch_selection` event of the run. A binding may only name a verification command of the RFC or a gate command of the plan; the server rejects any other command.
   - In the full flow the planner may also propose bindings in the plan (`PlanDAG.criterion_bindings`, optional). A proposal is never confirmed by the model: it is shown as "model proposal, awaiting confirmation" and counts for nothing until the user confirms it, which records a `criterion_binding_confirmed` event.
   - A binding applies to a matrix row only when both the criterion number and the criterion text it was confirmed for equal the row. This also settles the child-revision snapshot that carries two sets of criteria with the same numbers.
   - Evidence order per row: a confirmed binding first (all bound commands have a latest receipt with exit code 0: passed; any latest receipt is not 0: failed; a bound command without a receipt: "bound, not run", neutral, not counted as passed); without a confirmed binding the literal-citation rule of Phase 2 applies unchanged.
   - Rework from the matrix: the user ticks rows that are not passed and starts a revision; the numbers and texts of the ticked rows are pre-filled into the change note of the existing request-changes path.
   - Changed-file lookup: every changed file shown in the matrix opens the task that recorded the change; changed files that no criterion cites are listed next to the matrix as run-level changed files.
   - Honest run summary: the summary the engine writes when a run reaches the final gate no longer says that the milestones passed mechanical gates when the run recorded no gate receipt. Such a run says that no mechanical gate ran. The banner and the battle report show the same statement as the matrix, in both languages; the summary of a run recorded before this phase is shown as it was written.
2. **Addresses for every view**: hash routes make refresh, back, forward and deep links work.
   - `#/blueprint`, `#/run/<run_id>/build`, `#/run/<run_id>/signoff` and `#/lab`. Opening a run route views that run with "follow the latest run" off. A route whose stage the run has not reached is replaced by the stage the run is in; an unknown run ID shows a plain message with a way back.
   - Existing `#recipe=` share links keep working and open the Lab.
   - Routes only choose what is viewed. The server-confirmed session stage and its enum are unchanged.
3. **The Lab**: the Pro three-column view moves into the Lab, reached from a secondary "Lab" entry at the right of the top bar. The `Guided | Pro` toggle is gone.
   - The Lab keeps canvas editing, the seven node types, the eight Recipe Plaza presets, simulation scenarios, case replay, import, export, sharing and graph validation, and always shows one line: "Lab - simulation, nothing here changes your project". It works offline and in demo mode without a project folder, Git or credentials.
   - The Lab holds simulated data only. It shows no live run: the live-run entry of the left sidebar and `LiveRunPanel` leave the Lab, since Phase 2 made every one of their fields reachable in the workbench. Exporting a redacted case of a real run moves to the run overview of the workbench.
   - The live relay graph and the Lab canvas are two separate hosts with separate state. Opening the Lab, picking a preset, selecting or editing a node, or replaying a case never changes the run store's stream, the viewed run or follow-latest.
   - The Lab sends no request that writes project configuration. Role defaults and the budget profile, today written from the Lab's node editor and sidebar, are edited in one "Project defaults" dialog of the workbench, where each control is labelled "Project default"; the budget link of the launch card opens it. The dialog is the same form the Phase 4 settings centre will host.
   - One bridge leaves the Lab: "Launch with this lineup". It carries only fields that `_start_run` consumes (role lineup and mode) to the launch card as a this-run-only choice, and never the canvas topology.
4. **Lineage time machine** in Sign-Off, replacing the three rollback buttons:
   - The lineage rail shows the parent and child revisions of the viewed run. The user selects a target, compares it with the current revision (the two RFC snapshots and the recorded SHAs), sees what is kept, what is dropped and which branch moves, and confirms once.
   - Only the three rollbacks the contract supports are selectable: the direct previous revision (`revert_revision`), the original base (`abandon_all`) and undoing an approved merge while it is still the base head (`undo`). Any other revision is shown, not selectable, with the reason in plain words.
   - A read-only endpoint returns the RFC snapshot of a run.
5. **Decision inbox**: one list in the top bar for everything that waits for a person in this workspace: a human decision, a run ready for sign-off, a failed run, a paused run and a long cooldown.
   - Each item names its run by short ID and its target, and opens that run at the place where the action is taken. The inbox points; it does not approve, reject or merge.
   - A new item raises the badge by one and never takes focus, opens a panel or changes the viewed run. The workbench banner is replaced by the inbox; browser notifications and sounds stay.
6. **Relay swimlanes**: a fourth dock tab with one lane per model and time on the horizontal axis.
   - Each bar is one recorded role call, from its `role_invoked` event to its `role_completed` event. A call without a recorded end is drawn open-ended and labelled as such. Nothing is drawn from the plan layout.
   - The lanes are derived on the server from all events of the run, not from the latest 200.
7. **Old shell removal, last step**: after the four journeys of `docs/STUDIO_MASTER_PLAN.md` section 10 pass in a browser and each of the three rollback paths has been run through the time machine, delete `studioMode`, `liveViewActive`, the three rollback buttons, `LiveRunPanel` and the code that became unreachable.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- No change to the SQLite schema, the guided session file format or the stage enum. `PlanDAG` in `schemas.py` gains exactly one optional field, `criterion_bindings`, as the confirmed SPEC specifies; a plan file without it parses as before. Every other new fact is a run event in the existing `events` table or a field of an existing event payload, derived on read. Existing CLI commands, `baton.toml`, MCP tools and existing databases keep working; a run recorded before this phase opens without errors and shows missing evidence as missing.
- A binding is never inferred and never confirmed by a model. The parser stores every planner proposal as unconfirmed whatever the model wrote. No similarity matching and no model call happen when evidence is read. A row shows passed only with receipts whose exit code is 0; "bound, not run", changed files and proposals never count as passed.
- The engine does not consume workflow graphs or presets. The Lab bridge carries a lineup, never a topology.
- The Lab writes nothing to the project: no request from it changes `baton.toml` or any file in the repository, and it does not read or change the run store.
- Honest displays stay: no receipt means no pass; an empty gate list never shows "checks passed"; unreported cost shows "not reported"; an unrecorded handoff or call end stays "unknown"; a view limited to the latest 200 events says so.
- The time machine only projects the rollback contract in `docs/guided2/lineage_contract.md`. No new rollback mode and no rollback to a middle revision. The server keeps re-checking every rollback.
- Artifact and snapshot reads are path-safe: addressed by run ID or a recorded key, never by a client-supplied path, and size-bounded.
- Every tool, model and effort shown or sent goes through `model_catalog.normalize_spec`; the binding proposal call uses the L0 model through the existing provider path.
- Deletion comes last: `studioMode`, `liveViewActive` and the three rollback buttons stay in the code until the milestone that deletes them, and that milestone starts only after the journeys pass.
- Every `LiveRunPanel` field of the Phase 2 inventory test stays reachable in the workbench; the inventory test is kept and still passes after `LiveRunPanel` is deleted.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; workbench copy uses plain words.
- Do not change `web/package-lock.json`; hash routing is written by hand and the swimlanes use plain elements or `@xyflow/react`, which the project already depends on.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- Phase 4: typography and status-colour tokens, the settings centre beyond the "Project defaults" dialog, and the Term Lens.
- Later work: the `Ctrl+K` palette, the overnight briefing, the hard-limit circuit breaker, and the full panel-consultation trace.
- Stable criterion IDs stored in the RFC text, bindings to anything other than gate commands, and carrying bindings from a parent run to its child revision (a revision confirms its own at launch).
- Proposing or confirming bindings from the CLI or MCP tools.
- Rollback to a middle revision, a live base-SHA drift check before approval, and a file-level preview of what a rollback discards.
- Reading events beyond the latest 200 in the timeline, a stored reading cursor, and "since you left" summaries.
- Approving, rejecting or merging from the inbox.
- Showing real runs in the Lab, and letting the engine execute canvas topology.
- Per-run budget overrides, cost forecasts, and an always-on L0 copilot.
- The specialist panel auto-team switch (part 2 of the same SPEC), which is delivered separately.

## Architecture & Deliverables

- **Milestone 1 - Confirmed criterion bindings**:
  - `src/vibebaton/schemas.py`: `CriterionBinding` (`criterion_id`, `criterion_index`, `criterion_text`, `gate_commands`, `source`, `confirmed`) and the optional `PlanDAG.criterion_bindings`; the planner prompt asks for proposals and the parser forces them to unconfirmed.
  - `src/vibebaton/web_server.py`: `POST /api/guided/propose-bindings` (RFC text in, proposed rows out); `POST /api/runs/start` accepts optional `criterion_bindings`, validates their commands and records them in `guided_launch_selection`; `POST /api/runs/{run_id}/criterion-bindings/confirm` records `criterion_binding_confirmed` and is refused for a superseded run.
  - `src/vibebaton/evidence.py`: `derive_evidence` applies the order of Goal 1, returns for each row its binding, its source and the new "bound, not run" state, maps each changed file to the tasks that recorded it, and lists run-level changed files.
  - `src/vibebaton/engine.py`: the final-gate run summary states that no mechanical gate ran when the run has no `gate_receipt` event; `web/src/i18n/liveEvents.ts` localizes the new wording and still recognizes the old one.
  - `web/src/components/guided/GuidedLaunchBar.tsx`: the binding table in the launch confirmation; `EvidenceMatrix.tsx`: bound rows, proposals with a confirm control, row ticks with "Request changes for the ticked criteria", and file lookup; typed calls in `web/src/api/client.ts`.
  - `tests/` and `vitest`: a confirmed binding passing, failing and not run; a proposal that counts for nothing until confirmed; a binding whose text no longer matches; an unknown command rejected; a plan file without the field; a failed proposal that does not block launch; the pre-filled change note; a run from before this phase; the run summary with and without gate receipts.
- **Milestone 2 - Routes and the Lab**:
  - `web/src/lib/` (new): a small hash router with the four routes and the `#recipe=` exception; `web/src/App.tsx` and `GuidedWorkbench.tsx` read the route and write it when the stage or the viewed run changes.
  - `web/src/components/lab/` (new host): the three-column view with its own canvas state, the permanent Lab line, no run store access and no live-run pieces; the top bar gets the "Lab" entry and loses the mode toggle.
  - The "Project defaults" dialog in the workbench with role defaults and the budget profile; `inspector/GraphEditor.tsx` and the Lab sidebar stop calling `updateRole` and `setBudgetProfile`; case export of a real run in the run overview; the "Launch with this lineup" bridge.
  - `vitest`: route parsing and fallbacks; back and forward; Lab actions leave the run store untouched; a scan that the Lab host calls no writing client method; the bridge carries a lineup and no topology; the `LiveRunPanel` inventory still passes.
- **Milestone 3 - Lineage time machine**:
  - `src/vibebaton/web_server.py`: `GET /api/runs/{run_id}/rfc`, read-only and size-bounded.
  - `web/src/components/guided/`: the time machine in `GuidedSignOffPanel.tsx` built on `LineageSummary.tsx`: target selection, comparison, the kept-and-dropped preview and one confirmation that calls the existing rollback endpoint with the mode the target implies.
  - `tests/` and `vitest`: the snapshot route (present, missing, unknown run); each target maps to exactly one mode; middle revisions are not selectable and say why; the preview names the branch and both SHAs; a stale target is refused.
- **Milestone 4 - Decision inbox and relay swimlanes**:
  - `src/vibebaton/web_server.py`: `GET /api/inbox` (items derived from run rows and `human_attention_required` events of runs that are not superseded) and `GET /api/runs/{run_id}/relay-timeline` (role calls with start, end or "open", model and role, derived in `evidence.py` from all events).
  - `web/src/components/guided/`: the inbox in the top bar with its badge, replacing the workbench banner; the "Relay" tab of `BottomDock.tsx`.
  - `tests/` and `vitest`: every item kind, an item disappearing when its run moves on, the badge not changing the viewed run, an item opening the named run and target; lanes per model, an open-ended call, a run with more than 200 events.
- **Milestone 5 - Release journeys and old shell removal**:
  - Browser walkthroughs of journeys 1 to 4 and of the three rollback paths through the time machine.
  - Then delete `web/src/lib/studioMode.ts`, the `liveViewActive` flag and its callers, the three rollback buttons, `LiveRunPanel.tsx` and code left unreachable; bring README and tutorial facts up to date.
  - `vitest`: a source scan that the deleted symbols are gone; `guidedLoop.test.ts` and the inventory test still pass.

## Verification & Acceptance Criteria

1. The launch confirmation shows one row per numbered acceptance criterion with the proposed commands, expanded by default; rows can be changed or cleared; a failed proposal leaves the table empty and the launch still works; the launched run's `guided_launch_selection` event holds exactly the bindings shown at launch.
2. A binding that names a command which is neither a verification command of the RFC nor a gate command of the plan is rejected; a planner proposal is stored unconfirmed whatever the model wrote and shows as "model proposal, awaiting confirmation" until the user confirms it.
3. In Sign-Off, a row with a confirmed binding shows passed only when every bound command's latest receipt has exit code 0, failed when any is not 0, and "bound, not run" when a bound command has no receipt; a row without a confirmed binding behaves as in Phase 2; a run recorded before this phase opens and shows no binding and no new pass.
4. Ticking rows that are not passed and starting a revision opens the change note with the numbers and texts of exactly those rows; each changed file in the matrix opens the task that recorded it, and uncited changed files are listed as run-level changed files.
5. Refresh, back and forward keep the user on the same view for `#/blueprint`, `#/run/<run_id>/build`, `#/run/<run_id>/signoff` and `#/lab`; a deep link to an older run views that run without following the latest; an unknown run ID shows a message and a way back; a `#recipe=` link opens the Lab with the recipe.
6. With a run in Build, opening the Lab, picking a preset, editing a node and replaying a case leaves the run store's stream, viewed run and follow-latest unchanged, and returning shows the same run with current progress; the Lab draft is still there on the next visit.
7. After the Lab actions of criterion 6, `git status --short` in the project shows no change made by the Lab and `baton.toml` is byte-identical; the Lab opens offline from a share link; role defaults and the budget profile can still be changed in the "Project defaults" dialog, labelled "Project default".
8. "Launch with this lineup" arrives at the launch card with that lineup marked for this run only, and the launch request contains no canvas topology.
9. The time machine offers exactly the supported targets for the viewed run, shows for the selected one the branch, the SHA it moves from and to and the revisions dropped, and performs each of the three rollbacks with a single confirmation; a middle revision is not selectable and says why; `GET /api/runs/{run_id}/rfc` returns the snapshot of that run only.
10. While run A is viewed and run B asks for a decision, the view stays on A and the inbox badge rises by one; the item names run B and its target and opens B at the decision; the inbox itself has no approve, reject or merge control.
11. The "Relay" dock tab shows one lane per model with one bar per recorded role call; a call without a recorded end is open-ended and labelled; a run with more than 200 events shows its earliest calls.
12. All four journeys of `docs/STUDIO_MASTER_PLAN.md` section 10 pass in a browser inside one shell, and each of the three rollback paths is run through the time machine and checked against the repository.
13. After criterion 12, `studioMode`, `liveViewActive`, the three rollback buttons and `LiveRunPanel` no longer exist in `web/src`, and every field of the `LiveRunPanel` inventory test is still reachable in the workbench.
14. A run that recorded no gate receipt reaches the final gate with a summary that says no mechanical gate ran, in the banner and in the battle report, in EN and in 中文; a run with receipts keeps a summary that says its gates passed.
15. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart; the model CLIs may be stand-ins, including the one that answers the binding proposal, so no paid model run is needed to accept this phase.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Each phase gets its own RFC, drafted from `docs/STUDIO_MASTER_PLAN.md` sections 9 and 10, after the previous phase is accepted. Before a new RFC replaces this file, archive this one under `docs/`.

| Phase | Deliverables | Release gate | Must be settled first |
| --- | --- | --- | --- |
| 4 - Tokens, settings centre and Term Lens | Five type sizes, three weights and exclusive status colours on both sides; one settings centre with "project default" and "this run only" scopes, absorbing the "Project defaults" dialog; Term Lens with explicit bindings, a controlled matcher and a single viewport popover | Keyboard, touch and narrow-screen walkthroughs; no font size below 11 px in the code | Default Term Lens state for new users; colour of primary and selected controls; verify master plan assumption 8 |
| Later | `Ctrl+K` navigation palette, then the overnight briefing, hard-limit circuit breaker, and the full panel-consultation trace | Each has its own precondition in master plan section 8.3 | Reading cursor and history backfill for events (assumption 6); a verified metering source for the circuit breaker |

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
