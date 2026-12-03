> Archived 2026-12-03: archived copy of the completed Studio Workbench Phase 8 RFC (`.baton/00_RFC.md`), delivered and accepted in full; `.baton/00_RFC.md` remains untouched until the next RFC is promoted. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 8: Panel Consultation Trace

## Goals

Let a user see where the panel's master spec came from: what each specialist proposed, what each proposal cited, and which proposals the synthesizer adopted or turned down, and why. Today a panel run keeps only a 600-character preview of each report in its events and free-form Markdown files that the Studio cannot read; nothing records what was adopted. This phase makes the consultation a structured record on disk and shows it in the node drawer. The record holds only what the models wrote and what code can check; nothing is inferred when it is displayed.

1. **Proposals with stable identifiers**:
   - A specialist report keeps its three headings (Findings, Recommendations, Risks & Open Questions). The engine parses each bullet into a proposal with a stable identifier built from the member, the heading and the position, for example `ux_copy-R2`, and the file paths the bullet cites.
   - The parse is deterministic and uses no model. A report that does not follow the structure is kept as full text and marked as not structured; it is never repaired or re-asked.
   - Each cited path is checked once, when the report is recorded, against the repository: it is recorded as found or not found. Line numbers are kept as written and are not checked.
2. **Decisions from the synthesizer**:
   - The synthesizer receives the reports with the identifiers attached, and after the master spec it returns a list of decisions. Each decision has a topic, the decision taken, the proposals it adopts, the proposals it turns down with a reason for each, and which rule decided it (verified code truth and security, simplicity, UX refinement, or a project arbitration rule).
   - The list comes from the same synthesizer call that writes the master spec. This phase adds no model invocation to a panel run.
   - The engine separates the list from the master spec. `master_spec.md` and the text handed to the planner keep the form they have today.
3. **Validation and one record on disk**:
   - The engine checks the decision list with code: it must parse, and every proposal it names must exist. A reference to a proposal that does not exist is recorded as invalid and is never shown as adopted.
   - The result is written once to `<run_dir>/panel/trace.json`, and one event records that it was written, with the number of proposals, decisions and disagreements, and whether the decision list was valid.
   - A missing or malformed decision list does not fail the run: the master spec is used as it is today, and the record says that no valid decision list was returned.
   - A resumed run reuses the saved record together with the saved master spec; the consultation is not repeated.
4. **The trace in the node drawer**:
   - Specialist node: the specialist's proposals under their three headings, each with its cited paths (a path that was not found is marked as such) and its outcome: adopted in a decision, turned down in a decision with the reason, or not referenced by the synthesizer. The full report text is available under "Technical details".
   - Synthesizer node: the decisions. Decisions where at least one proposal was turned down are disagreements and come first, each showing the two sides, the proposals and specialists behind them, the rule applied and the reason. The other decisions follow as a plain list.
   - With no disagreement recorded, the drawer says so in one line and shows no debate layout.
   - Every outcome is labelled as stated by the synthesizer. The Studio does not judge whether a decision was right.
   - A failed specialist shows its recorded error and no proposals.
5. **Honest fallbacks**:
   - A run made before this phase, or one whose record is missing, shows what it shows today plus one line saying that no structured consultation record exists for it. Nothing is rebuilt from the old previews.
   - A report that is not structured shows its full text and the note that it could not be split into proposals.
   - A run without a panel shows nothing about consultation.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- No change to the SQLite schema, the PlanDAG schema, the guided session file format or the stage enum. The only new records are one file per panel run and one event kind.
- The three existing panel events keep their names and payload keys; `<run_dir>/panel/<member_id>.md` and `master_spec.md` keep their paths and meaning. The run report, the case export and the telemetry that read them keep working unchanged.
- The panel's failure policy is unchanged: a failed specialist is skipped; the run fails only when no specialist succeeds or the synthesizer fails. Nothing about the trace can fail, pause or delay a run.
- No extra model invocation, no second pass to repair output, no model call when the trace is read or displayed.
- The trace is produced by one pure function from the report texts, the decision list and the path check results; the same inputs always give the same record. The API and the Studio show that record and derive nothing else.
- The API serves the trace and the report texts by run identifier only. A client never names a file path, and text is returned with the same size bound the artifact route uses.
- Specialists stay read-only. The changed prompts ask for no secrets, credentials or personal data, as today.
- Custom prompt files keep working: a project that points `prompt_file` or `synthesizer_prompt_file` at its own template gets the fallbacks above when the output does not carry the structure.
- Honest displays stay: adopted and turned down are the synthesizer's statements and are labelled so; a path that was not found is shown as not found; green appears only with a receipt whose exit code is 0, so no outcome in the trace is green.
- The briefing stays deterministic, the palette still makes no client call, and run limits behave as in Phase 7.
- Type sizes, weights and colours come from the Phase 4 tokens. The listed inventory and scan tests of earlier phases keep passing.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; trace copy uses plain words.
- Do not change `web/package-lock.json`.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- More than one round of consultation, specialists answering each other, or a debate generated for display.
- Changing who sits on the panel, the perspectives, auto-team selection, the Arena ranking or the precedence the synthesizer applies.
- Judging by code or by another model whether a decision was right, and checking cited line numbers or quoted code.
- Linking decisions to plan tasks, acceptance criteria or gate receipts.
- Editing, overriding or re-running a decision from the Studio.
- Adding the trace to the run report, the case export, the briefing, the inbox or the palette.
- Counting panel calls as invocations for the Phase 7 run limits, or checking limits before a panel call.
- A trace for the brainstorm conversation or for milestone reviews.
- New CLI commands or MCP tools.

## Architecture & Deliverables

- **Milestone 1 - The structured record**:
  - `src/vibebaton/panel.py`: the proposal parser, identifiers attached to the reports the synthesizer reads, separation of the decision list from the master spec, validation, the pure function that builds the record, writing `trace.json` and its event.
  - `prompts/panel_specialist.md` and `prompts/panel_synthesizer.md`: the specialist format stated strictly enough to parse; the decision list after the master spec.
  - `src/vibebaton/engine.py`: reuse of the saved record on resume, only if the existing reuse path needs it.
  - `tests/`: parsing of well-formed and malformed reports; identifier stability; path found and not found; a valid decision list; unknown proposal references; a missing and a malformed list leaving the run and the master spec unaffected; the planner input unchanged in form; determinism of the record; the existing panel, report, case-export and telemetry tests unchanged and passing; resume reusing the record.
- **Milestone 2 - The trace in the Studio**:
  - `src/vibebaton/web_server.py`: one read route for a run's consultation record and report texts.
  - `web/src/components/guided/`: the specialist and synthesizer views in the node drawer, with the fallbacks.
  - `tests/` and `vitest`: the route returning the record, bounded text and nothing for a path the client names; proposals with outcomes; disagreements first; the one-line note when there is no disagreement; the synthesizer label on every outcome; a not-found path marked; a failed specialist; an old run and an unstructured report shown with their notes; no green in the trace.
- **Milestone 3 - Release walkthrough and documents**:
  - A browser walkthrough in a throwaway repository with stand-in model CLIs that return fixed reports and decisions: one run with a disagreement, one without, one with a malformed decision list and one made before this phase, by keyboard only and at 375 px with touch emulation, in both themes and both languages; fixes for what it finds; README, tutorial and glossary brought up to date; `docs/STUDIO_MASTER_PLAN.md` section 8.3 marked with what was verified about the record.

## Verification & Acceptance Criteria

1. A specialist report in the required structure is split into proposals with stable identifiers and their cited paths; the same report always gives the same identifiers.
2. A report that does not follow the structure is recorded as not structured with its full text, and the run continues.
3. Each cited path is recorded as found or not found in the repository at the time of the consultation.
4. A valid decision list is recorded with, for each decision, its topic, the decision, the adopted proposals, the proposals turned down with reasons, and the rule applied.
5. A decision that names a proposal that does not exist is recorded as invalid for that reference and is never shown as adopting it.
6. A missing or malformed decision list leaves the run, `master_spec.md` and the planner input as they are today, and the record states that no valid decision list was returned.
7. A panel run makes the same number of model invocations as before this phase.
8. The record is written once per consultation to `<run_dir>/panel/trace.json` with one event; a resumed run reuses it and does not consult again.
9. The three existing panel events, the per-member report files, the run report, the case export and the telemetry are unchanged for the same run.
10. The read route returns the record and bounded report texts for a run identifier, and gives no way for a client to name a file path.
11. The specialist node lists its proposals with cited paths and each proposal's outcome (adopted, turned down with the reason, or not referenced), labelled as stated by the synthesizer.
12. The synthesizer node lists disagreements first with both sides, their specialists, the rule and the reason; with no disagreement it says so in one line and shows no debate layout.
13. A run without a record, a failed specialist and an unstructured report are each shown as what they are, with nothing rebuilt or guessed.
14. The record is deterministic for the same inputs, and reading or displaying it makes no model call.
15. With the keyboard only, and at 375 px with touch input, a user opens the synthesizer node, reads a disagreement, and follows it to the proposal of each specialist involved, in both themes and both languages.
16. No change to the SQLite schema, `schemas.py`, the stage enum or `web/package-lock.json`; the inventory and scan tests of earlier phases still pass.
17. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart. The model CLIs are stand-ins that return fixed reports and decision lists, so no paid model run is needed to accept this phase. How often real models return a valid decision list is not part of acceptance; a run with real model CLIs is reported separately if it is done.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Before a new RFC replaces this file, archive this one under `docs/`.

This RFC is the last item of `docs/STUDIO_MASTER_PLAN.md` section 8.3. After it is accepted, the master plan has no further deliverable; later work needs a new plan agreed with the user before any RFC is drafted.

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
