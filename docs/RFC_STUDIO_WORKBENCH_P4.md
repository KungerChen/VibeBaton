> Archived 2026-11-29: this was the active RFC (`.baton/00_RFC.md`) for Studio Workbench Phase 4, delivered in full; superseded by the Phase 5 RFC. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 4: Tokens, Settings Centre and Term Lens

## Goals

Make the one workbench calm to read and to configure: five type sizes, three weights and status colours that each mean one thing, on the workbench and in the Lab; one settings centre where every control that saves something says where it saves; and a Term Lens that explains words on any page without breaking buttons, the canvas or narrow panels.

1. **Type tokens**: five sizes and three weights, defined once and used everywhere.
   - Sizes: 20 px (stage titles and key numbers such as elapsed time, cost and progress), 15 px (panel and section titles), 13 px (body), 12 px (secondary text and metadata), 11 px (badges only). Weights: 400, 500 and 600.
   - Every font size and font weight in `web/src`, in style sheets and in component code, comes from these tokens. Nothing is smaller than 11 px. Today the style sheets hold about thirty different sizes, some below 11 px, and five weights.
   - Section titles use the 15 px size in the strong text colour, not small grey capitals. The monospace font is used only for identifiers: run IDs, SHAs, paths and commands. Numbers shown in columns use tabular figures and align right.
2. **Status colours that mean one thing**:
   - Blue: in progress. Green: passed, and only where a receipt backs it. Amber: waiting for a person. Red: failed, or a destructive action. Grey: idle or superseded.
   - Status tokens are separate from every other colour token. Tiers L0 to L3, node types, difficulty labels and the ready state of a preset no longer use a status colour; a tier is shown by its label and icon, with at most one 3 px side bar in a non-status colour.
   - Primary buttons and the selected state use the neutral strong ink, not a status colour, so blue keeps its single meaning.
   - Each stage of the workbench shows one primary button at a time.
   - Status is never shown by colour alone: every status mark also carries text or an icon.
3. **Settings centre**: one overlay, opened from the top bar and addressed as `#/settings/<section>`, replaces the scattered controls. Every control that saves something carries a scope label that states where the value is stored.
   - Personal preferences, labelled "This device only": theme, language, sounds and volume, motion, the typewriter effect, the Term Lens switch and "Reset the words I know".
   - Notifications: browser permission, alert sound, and a test of the channels configured in `baton.toml`, which is sent through the existing notifier and reports the result per channel.
   - Providers: the scan, install and sign-in of coding tools and the doctor check. This is the same component as the readiness wizard in a second form; when something blocks a launch, the reason links to this section and closing it returns to the unchanged draft. API keys are shown only as "set" or "not set" by environment variable name; the Studio does not store keys.
   - Project configuration, labelled "Project default": the budget profile, role defaults, saved lineups and API pricing. It absorbs the "Project defaults" dialog and the pricing dialog; the old entries open this section.
   - Data: imported cases, resetting the guided session, and version and connection information.
   - The launch card keeps only this-run choices, each labelled "This run only". The budget is shown there as the inherited project value with a link to the settings centre.
   - The top bar keeps the workspace switcher, the readiness capsule, the inbox, the Term Lens switch, the Lab entry and one settings button. The theme, language and sound controls leave the top bar.
   - At most one overlay is open at a time: opening the settings centre, a term popover, the battle report or the run history closes the one that was open.
4. **Term Lens**: a two-state switch, off or on.
   - Off: no marks on the page. The glossary search in the top bar still finds terms in both languages and by alias.
   - On: only terms the user has not marked as known are marked, and each term is marked once per screen, with at most eight marks per screen; when there are more, terms of the current stage come first. A term stops being marked only after the user chooses "Got it" in its popover. "Reset the words I know" brings all marks back. A new user starts with the switch on; the choice is remembered once the user changes it. One keyboard shortcut, shown in the switch's tooltip, toggles it.
   - Static interface copy binds terms explicitly with a `Term` component and a term ID; no pattern matching runs over it.
   - Dynamic text written by models (task summaries, decision questions, sign-off summaries) is matched only inside containers marked as a term scope, only for glossary entries flagged `autoMatch`, with word boundaries for Latin terms and, for Chinese, only reviewed aliases of at least three characters.
   - Never marked: the text of buttons, links, inputs and tabs; logs, code, paths, SHAs and the RFC editor; anything inside a canvas node. A control that needs an explanation gets a separate help mark next to it, and node types and ports are explained in the context drawer.
   - A mark is a focusable inline element with a dotted underline and no colour of its own. One popover serves the whole page: it is positioned against the viewport, flips at the edges, mounts in the nearest term host (the page, or the dialog that contains the mark) and is never inside the canvas transform layer. One delegated listener handles all marks; a mark holds no state.
   - Pointer: resting on a mark for about 350 ms shows the one-line meaning; a click opens the plain and precise explanations, related terms and "Got it". Touch: a tap opens it. Keyboard: focus shows the one-line meaning, Enter opens it, Escape closes it and returns focus to the mark. An element taken over by `Term` has no native `title`.
5. **Release walkthroughs**: the workbench, the settings centre and the Term Lens are walked through with the keyboard only, with touch input, and on a narrow screen, in both themes and both languages.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- No change to the SQLite schema, the PlanDAG schema, the guided session file format, the stage enum or the format of `baton.toml`. The only backend addition is one endpoint that sends a notification test through the existing notifier. Existing CLI commands, MCP tools and databases keep working.
- No feature is removed. Every control that exists before this phase is reachable afterwards, in the workbench, the Lab or the settings centre; an inventory test lists the moved controls and asserts their new place. The `LiveRunPanel` inventory test, `oldShellRemoval.test.ts` and `guidedLoop.test.ts` keep passing.
- Personal preferences stay in browser storage under their existing keys, so nobody's saved theme, language or sound setting is lost. Words marked as known are stored on this device only.
- No per-run budget override: the budget is a project default, and the launch card only displays it.
- The Studio never stores, displays or transmits an API key value.
- Honest displays stay: green appears only with a receipt whose exit code is 0; an empty gate list is neutral; unreported cost shows "not reported"; an unrecorded handoff stays "unknown".
- The Term Lens never runs a pattern over the whole page, never changes what a click on a control does, and never makes a model call. The glossary gains only the optional `autoMatch` flag and reviewed aliases; existing entries and IDs stay valid.
- The Lab still writes nothing to the project and does not touch the run store; project configuration is changed only in the settings centre, under the "Project default" label.
- Restyling changes appearance only: no control changes its behaviour, target or label meaning in the token milestones.
- Every tool, model and effort shown goes through `model_catalog.normalize_spec`.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; workbench and settings copy uses plain words.
- Do not change `web/package-lock.json`; the popover, the overlay and the matcher are written with what the project already depends on.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- Later work, each with its own RFC: the `Ctrl+K` palette, the overnight briefing, the hard-limit circuit breaker, and the full panel-consultation trace.
- Per-run budget overrides, cost forecasts, and an always-on L0 copilot.
- Entering, editing or saving API keys or webhook addresses in the Studio; editing `[notifications]` from the Studio.
- A third Term Lens level, hold-a-key peeking, guessing which words a user knows, and syncing known words between devices.
- New glossary entries beyond the aliases and flags the matcher needs; translating the glossary into more languages.
- A redesign of layout, spacing or the canvas beyond what the tokens change; new themes; a user-chosen font size.
- Reading events beyond the latest 200 in the timeline, and a stored reading cursor.
- Letting the engine execute canvas topology, and showing real runs in the Lab.

## Architecture & Deliverables

- **Milestone 1 - Type and colour tokens**:
  - `web/src/index.css`: the five size tokens, three weight tokens, five status colour tokens with their soft variants for both themes, and the neutral primary and selected tokens.
  - Every style sheet and component under `web/src` moves to the tokens; `nodes/BatonNode.tsx` and the preset and difficulty labels stop using status colours for tiers; each stage keeps one primary button.
  - `vitest`: a source scan that finds no literal font size or weight outside the token definitions, no size below 11 px, no status colour used by a tier, node type or difficulty class, and one primary button per stage; contrast of each status colour on its background in both themes.
- **Milestone 2 - Settings centre**:
  - `web/src/components/settings/` (new): the overlay with its five sections and scope labels; the `#/settings/<section>` route in `web/src/lib/hashRoute.ts`; the providers section shares its component with `GuidedSetupStep.tsx`; `ProjectDefaultsModal.tsx` and `PricingModal.tsx` become sections; `HeaderBar.tsx` loses the theme, language and sound controls and gains the settings button.
  - `src/vibebaton/web_server.py`: `POST /api/notifications/test`, which calls the existing notifier and returns one result per configured channel without returning any address or secret.
  - `tests/` and `vitest`: the notification test with no channel, a passing and a failing channel; every moved control found in its section with its scope label; a blocked launch linking to the providers section and returning to the same draft; one overlay at a time; saved preferences read from their existing keys.
- **Milestone 3 - Term Lens**:
  - `web/src/data/glossary/`: the optional `autoMatch` flag and reviewed aliases; `web/src/components/term/` (new): `Term`, the term scope and term host markers, the controlled matcher, the single popover and the delegated listener; the known-words store; the switch in the top bar and in settings. `GlossaryTerm.tsx` and `findFirstOccurrences` are replaced and removed.
  - `vitest`: off shows no marks; a known word is not marked and comes back after reset; one mark per term per screen and the cap of eight; the matcher ignores unflagged terms, short Chinese words and text outside a scope; no mark inside a button, link, input, tab, log, code block or canvas node; the popover flips at each viewport edge and mounts in a dialog's host; pointer, touch and keyboard behaviour; no `title` on a `Term` element.
- **Milestone 4 - Release walkthroughs**:
  - Browser walkthroughs with the keyboard only, with touch emulation and at a width of 375 px, in light and dark themes and in both languages, covering the three stages, the settings centre, the Lab and the Term Lens; fixes for what they find; README and tutorial facts brought up to date.

## Verification & Acceptance Criteria

1. Every font size in `web/src` is one of the five tokens and every font weight is 400, 500 or 600; no rendered text is smaller than 11 px on the workbench, in the Lab or in the settings centre.
2. Blue, green, amber, red and grey each appear only for their one status; a tier, a node type, a difficulty label and a ready preset use no status colour; a primary button and a selected item use the neutral ink; every status mark has text or an icon beside its colour.
3. Each of Blueprint, Build and Sign-Off shows exactly one primary button at a time, and green never appears on a result without a gate receipt whose exit code is 0.
4. The settings centre opens from the top bar and from `#/settings/<section>`, survives a refresh on that address, and holds every control named in Goal 3; each control that saves something shows "This device only" or "Project default" and saves where the label says.
5. The theme, language and sound settings a user saved before this phase are still in effect after it; the "Project defaults" and pricing entries open the matching settings section.
6. When a launch is blocked by a missing tool or sign-in, the reason opens the providers section, and closing it returns to the same Blueprint draft with nothing lost; the launch card shows the budget as the inherited project value with a link to settings and offers no way to change it for one run.
7. The notification test reports one result per configured channel, reports "no channel configured" when there is none, and never shows an address or a key; no settings section shows or accepts an API key value.
8. With the Term Lens off, no term is marked and the glossary search still works; a new user starts with it on; switching it changes the page at once and is remembered; the shortcut toggles it.
9. With the Term Lens on, each unknown term is marked once per screen and no screen has more than eight marks; choosing "Got it" removes that term's marks everywhere and "Reset the words I know" brings them back.
10. No mark appears inside a button, link, input, tab, log, code block, path, SHA, the RFC editor or a canvas node, and clicking any control does what it did before; model-written text is marked only inside a term scope and only for flagged terms.
11. The popover is fully visible at every edge of the viewport and inside a dialog, keeps a readable size at any canvas zoom, shows the one-line meaning on hover and focus, opens on click, tap and Enter, and closes on Escape with focus back on the mark.
12. With the keyboard only, a user can go from Blueprint to a launch, answer a decision, reach Sign-Off, open the settings centre and read a term, with visible focus at each step.
13. At a width of 375 px and with touch input, the three stages, the settings centre and a term popover are usable without horizontal scrolling of the page, in both themes and both languages.
14. Every control listed in the moved-controls inventory test is reachable in its new place, and the `LiveRunPanel` inventory, the old-shell scan and the guided loop test still pass.
15. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart; the model CLIs may be stand-ins, so no paid model run is needed to accept this phase. Touch and narrow-screen checks use browser emulation; a check on a physical touch device is reported separately if it is done.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Each item gets its own RFC, drafted from `docs/STUDIO_MASTER_PLAN.md` section 8.3, after the previous one is accepted. Before a new RFC replaces this file, archive this one under `docs/`.

| Order | Deliverable | Release gate | Must be settled first |
| --- | --- | --- | --- |
| 1 | `Ctrl+K` navigation palette: navigation, switches and term lookup, no AI | Keyboard walkthrough of the most used commands | A list of the commands worth including, taken from the finished workbench |
| 2 | Overnight briefing: a view derived from the inbox and recorded events, no model-written summary | "Since you left" is exact for runs with more than 200 events | Reading cursor per run and history backfill for events (master plan assumption 6) |
| 3 | Hard-limit circuit breaker: pause at a limit on duration, rounds or reported cost | A run pauses at each limit and says which one | A verified metering source and the engine's actual stop behaviour |
| 4 | Full panel-consultation trace: structured proposals, sources and what was adopted | The trace shows only recorded items | The backend records the consultation in a structured form |

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
