> Archived 2026-11-30: this was the active RFC (`.baton/00_RFC.md`) for Studio Workbench Phase 5, delivered in full; superseded by the Phase 6 RFC. Kept unchanged below this line.

# VibeBaton Studio Workbench, Phase 5: Ctrl+K Navigation Palette

## Goals

Give the finished workbench one keyboard entry that reaches any place, any personal switch and any glossary term in a few keystrokes. The palette only navigates, flips switches that already exist, and looks up terms. It uses no AI, sends no request and changes no run.

1. **One palette, opened the same way everywhere**:
   - `Ctrl+K` (`Cmd+K` on macOS) opens it on the workbench, in the Lab and over the settings centre, including while the focus is in a text field. Pressing the shortcut again, or Escape, closes it and returns the focus to where it was.
   - The top bar gains one palette button that shows the shortcut, so pointer and touch users can open it too. At narrow widths the button shows its icon only.
   - The shortcut does nothing while text is being composed with an input method, and nothing while a dialog that asks for a confirmation or a decision is open.
   - The palette follows the existing rule of at most one overlay at a time: opening it closes a term popover, the inbox list or the glossary; opening one of those closes the palette.
2. **Navigation commands**, each shown only when its target exists:
   - Blueprint; Build and Sign-Off of the run that is being followed; the Lab; "Back to the workbench" when in the Lab.
   - The five settings sections: preferences, notifications, providers, project configuration and data.
   - The four tabs of the bottom dock (timeline, terminal, gates, relay), on a run page.
   - The glossary.
   - Each run in the recent-runs list, shown with its run ID and recorded status, opening at the stage the run history opens it at today.
   - Each item waiting in the inbox, shown with its run ID and kind, opening the same place the inbox opens.
3. **Switch commands**, each showing its current value and acting on the same stored value as the control in the settings centre:
   - Term Lens on or off (with its existing `Alt+T` shown beside it), light or dark theme, English or Chinese, sounds on or off, motion as the system asks or reduced, the typewriter effect on or off.
   - These are all "This device only" preferences. The palette changes nothing that is stored in the project.
4. **Term lookup**:
   - Once something is typed, glossary terms are searched with the existing glossary search, in both languages and by alias. A result shows the term and its one-line meaning; choosing it opens the glossary on that entry.
   - Terms are found whether the Term Lens is on or off, and whether or not the user has marked them as known.
5. **Finding and choosing**:
   - Matching is plain and predictable: case-insensitive, on the command label in both languages and on a short reviewed keyword list per command. A label that starts with the typed text ranks before one that only contains it; otherwise the fixed order holds. No usage tracking, no learned order.
   - With nothing typed, the palette lists waiting inbox items first, then navigation, then switches. Results are grouped under plain headings; at most eight terms and eight runs are listed at a time.
   - Arrow keys move the selection, Enter runs it, a click or tap runs it. Running a command closes the palette. When nothing matches, the palette says so and offers nothing else.
   - The palette is a labelled dialog with a combobox and a listbox; the selection is announced to assistive technology, and the focus never leaves the palette while it is open.

## Constraints

- No backend change of any kind: no Python file changes, no new endpoint, no change to the SQLite schema, the PlanDAG schema, the guided session file format, the stage enum or `baton.toml`. `tests/test_stdlib_only.py` stays green.
- The palette makes no network request and no model call. It reads only what the Studio has already loaded: the current route, the followed run, the recent-runs list, the inbox items, the glossary and the device preferences.
- The palette contains no command that starts, pauses, resumes, aborts, merges or reverts a run, answers a decision, launches from the Blueprint, saves project configuration, sends a notification, resets the guided session or deletes anything. A source scan enforces this.
- All commands come from one registry. A command exists only if the same place or switch is reachable without the palette; the palette adds no capability.
- Honest displays stay: a run is shown with its recorded status only; the palette shows no status colour without the text beside it, and never shows green for a run without a receipt-backed pass.
- Switch commands write the existing browser storage keys through the existing stores, so the settings centre and the palette can never disagree.
- The only new keyboard shortcut is `Ctrl+K` / `Cmd+K`. `Alt+T` and every existing key behaviour keep working, including Escape in dialogs, the Term Lens popover and the glossary search.
- Type sizes, weights and colours come from the Phase 4 tokens; `tokensContract.test.ts` keeps passing. No text of a palette command is marked by the Term Lens.
- The Lab still writes nothing to the project and does not touch the run store.
- The `LiveRunPanel` inventory test, `movedControlsInventory.test.ts`, `oldShellRemoval.test.ts`, `guidedLoop.test.ts` and the Term Lens tests keep passing.
- Keep `EN | 中文` key parity in `web/src/i18n/messages.ts`; EN copy stays ASCII; command labels use plain words.
- Do not change `web/package-lock.json`; the palette is written with what the project already depends on.
- One verifiable goal per round; each round appends a LOG entry and an index line.

## Non-Goals

- Later work, each with its own RFC: the overnight briefing, the hard-limit circuit breaker, and the full panel-consultation trace.
- Any AI in the palette: natural-language commands, model-written answers, suggestions.
- Commands that act on a run or on project data, as listed in the constraints; confirmation flows inside the palette.
- User-defined shortcuts, a shortcut per command, a shortcut cheat sheet, and command chaining.
- Fuzzy or typo-tolerant matching, ranking by frequency or recency of use, and a search history.
- Searching file contents, logs, events, the RFC text, tasks or model output; listing runs beyond the recent-runs list the Studio already holds.
- Lab playback and recipe commands; editing the canvas from the palette.
- New glossary entries; a third language.

## Architecture & Deliverables

- **Milestone 1 - Palette shell, navigation and switches**:
  - `web/src/components/palette/` (new): the command registry (id, group, label key, keywords, a pure "available" test and a "run" action that receives navigation and preference handlers), the matcher, and the palette dialog with its combobox and listbox.
  - `web/src/App.tsx`: the `Ctrl+K` / `Cmd+K` listener beside the existing `Alt+T` one, and the handlers the registry needs; `web/src/components/HeaderBar.tsx`: the palette button; `web/src/lib/overlay.ts` is used as is for the one-overlay rule.
  - Commands in this milestone: Blueprint, Build, Sign-Off, Lab, back to the workbench, the five settings sections, the four dock tabs, the glossary, and the six switches.
  - `vitest`: every command has a label in both languages and a unique id; availability per route and per mode; the matcher's order; open, toggle and close by keyboard with the focus restored; no opening during composition or over a confirmation dialog; one overlay at a time; a switch command and its settings control read and write the same key; a source scan that finds no client call and no forbidden action in the palette directory.
- **Milestone 2 - Runs, inbox items and term lookup**:
  - The registry gains the dynamic groups: recent runs, waiting inbox items and glossary terms, built from data passed in from `App.tsx` and from `searchGlossary`; `web/src/components/guided/GlossaryDrawer.tsx` is opened on the chosen entry through its existing `initialTermId`.
  - `vitest`: a run command opens the same route as the run history; an inbox command opens the same route as the inbox; with no server, no run or inbox command exists; term results in both languages and by alias, capped at eight, independent of the Term Lens switch and of known words; choosing a term opens the glossary on that entry; the empty state.
- **Milestone 3 - Release walkthrough and documents**:
  - A keyboard-only browser walkthrough of the most used commands, a touch and 375 px check of the palette, in both themes and both languages; fixes for what they find; README and tutorial facts brought up to date.

## Verification & Acceptance Criteria

1. `Ctrl+K` (or `Cmd+K`) opens the palette on the workbench, in the Lab and over the settings centre, also when the focus is in a text field; the same shortcut and Escape close it, and the focus returns to the element that had it.
2. The palette button in the top bar opens the same palette and shows the shortcut; on a 375 px wide screen the palette and the top bar cause no horizontal scrolling of the page.
3. The shortcut does nothing during input-method composition and while a confirmation or decision dialog is open; opening the palette closes any other open overlay, and opening another overlay closes the palette.
4. From the palette a user can reach Blueprint, Build and Sign-Off of the followed run, the Lab and back, each of the five settings sections, each of the four dock tabs and the glossary; a command whose target does not exist is not listed.
5. Each run in the recent-runs list and each waiting inbox item is listed with its run ID and its recorded status or kind, and opens the same place as the run history or the inbox does; with no server connected, no run or inbox command is listed.
6. Each of the six switch commands shows its current value, changes it at once, and the settings centre shows the same value afterwards; a value changed in the settings centre is the one the palette shows.
7. Typing finds glossary terms in English, in Chinese and by alias, with the one-line meaning shown; choosing a term opens the glossary on that entry; this works with the Term Lens off and for words marked as known.
8. Typed text is matched case-insensitively against labels in both languages and the keyword list; a label starting with the text ranks first; with nothing typed, waiting inbox items come first; when nothing matches, the palette says so.
9. Arrow keys, Enter, click and tap work as described; running a command closes the palette; the focus stays inside the palette while it is open, and the selected item is exposed to assistive technology.
10. The palette directory contains no client call, and the registry contains no command that starts, pauses, resumes, aborts, merges or reverts a run, answers a decision, launches, saves project configuration, sends a notification, resets the session or deletes anything.
11. `Alt+T`, Escape in dialogs, the Term Lens popover and the glossary search behave as before; no palette text carries a Term Lens mark; the token contract test passes with the palette included.
12. With the keyboard only, a user opens the palette, goes to a run's Sign-Off, switches the theme, opens the notifications section and looks up a term, with visible focus at each step.
13. No file under `src/` or `tests/` changes, and `web/package-lock.json` is unchanged.
14. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

Browser walkthroughs run against the real server and daemon in a throwaway repository with its user-level state kept apart; the model CLIs may be stand-ins, so no paid model run is needed to accept this phase. The shortcut is checked in a Chromium browser, where the page must take `Ctrl+K` before the browser does; a check in another browser is reported separately if it is done. Touch and narrow-screen checks use browser emulation.

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build or verify anything listed here. Each item gets its own RFC, drafted from `docs/STUDIO_MASTER_PLAN.md` section 8.3, after the previous one is accepted. Before a new RFC replaces this file, archive this one under `docs/`.

| Order | Deliverable | Release gate | Must be settled first |
| --- | --- | --- | --- |
| 1 | Overnight briefing: a view derived from the inbox and recorded events, no model-written summary | "Since you left" is exact for runs with more than 200 events | Reading cursor per run and history backfill for events (master plan assumption 6) |
| 2 | Hard-limit circuit breaker: pause at a limit on duration, rounds or reported cost | A run pauses at each limit and says which one | A verified metering source and the engine's actual stop behaviour |
| 3 | Full panel-consultation trace: structured proposals, sources and what was adopted | The trace shows only recorded items | The backend records the consultation in a structured form |

Dropped for good (master plan section 8.4): pre-launch cost forecasts and an always-on L0 copilot.
