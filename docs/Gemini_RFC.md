# VibeBaton Studio Workbench, Phase 9: Pasted-RFC Recovery & Panel Cross-Review

## Goals

Give users who paste an incomplete draft into the Blueprint fast lane four non-destructive recovery actions, and give the Specialist Panel an opt-in two-round parallel cross-review mode (`Cross-review` / `交叉复核`) with explicit upfront consent and structured trace recording.

1. **Pasted-RFC recovery bar (`!safe_for_overnight`)**:
   - Whenever the Blueprint paste lane holds an empty box or a checked document whose `safe_for_overnight` flag is `false`, a compact recovery bar renders directly beneath `RfcWarnings` (or beneath the empty field).
   - **Continue in chat (`Continue in chat` / `带草稿转入对话`)**: Switching from the paste lane to the chat when the paste field is non-empty carries the pasted text into the brainstorm session as the opening draft context instead of dropping the user into a blank input box.
   - **Non-destructive template insertion (`Insert RFC template` / `Add missing sections`)**: When the paste field is empty, `Insert RFC template` (`填入标准模板`) inserts the five required RFC headings with explicit fill-in markers (`[Fill in: ...]` in `en`, `【这里填：……】` in `zh`). When the paste field already contains text, the action reads `Add missing sections` (`补齐缺失章节`) and appends only the headings absent from `readiness.missing_sections` (plus a shell verification fence when `detected_commands` is empty) to the end of the existing text, never overwriting user prose. `check_rfc_readiness` flags any remaining `[Fill in:` or `【这里填` marker as a warning so an unfilled template never reports `safe_for_overnight: true`.
   - **Workspace-grounded formatting prompt (`Copy formatting prompt` / `复制整理提示词`)**: One click copies a complete prompt to the clipboard combining the five-section VibeBaton RFC rubric, deterministic candidate check commands read from repository manifest files (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`, `Makefile`, and `.baton/baton.toml`, without executing shell commands), a strict rule forbidding invented requirements or fabricated commands, and the user's current pasted draft appended verbatim.
   - **Controlled model rewrite with undo (`Format as RFC` / `整理为标准 RFC`)**: Selecting `Format as RFC` expands an inline model selector populated strictly from the user's ready models (`GET /api/guided/l0-models` cross-referenced with the model catalog). Its default selection chooses the highest-ranked ready `standard` cost-tier model, falling back to `eco` and then `flagship`. Submitting sends the draft to `POST /api/rfc/format`, which reorganizes stated facts into the five RFC headings, grounds verification commands in repository-detected candidates, leaves unstated requirements marked with `[Fill in: ...]` / `【这里填：……】` rather than inventing scope, updates the paste editor, and retains an in-memory `Restore original` (`恢复原稿`) action until the user launches or resets the session.
2. **Two-round parallel panel cross-review (`Cross-review` / `交叉复核`)**:
   - **Eligibility**: Offered on the Blueprint launch card only while `mode === 'panel'` and the active specialist lineup contains at least two distinct canonical model IDs (`>= 2` distinct models). When fewer than two distinct models are selected or ready, the control is disabled with a plain reason.
   - **Upfront inline consent**: Turning `Cross-review` on does not activate it immediately. Instead, an inline consent strip expands directly below the switch stating the exact consultation invocation count (`7` calls across `3` distinct models, or `6` calls across `2` distinct models, compared with `4` calls in a standard panel, plus run-limit accounting) alongside `Enable cross-review` (`确认开启`) and `Cancel` (`取消`). Only confirming sets `cross_review: true` for this run.
   - **Round 1 blind audit + Round 2 parallel cross-review**: Round 1 runs unchanged as concurrent blind read-only specialist audits producing stable proposal identifiers (`<member_id>-F/R/Q<n>`). When `cross_review` is enabled, Round 2 runs one concurrent read-only pass before synthesis:
     - With three distinct models, each specialist audits the Round 1 proposals of the other two specialists against repository code (`3` concurrent calls).
     - With two distinct models, the two distinct models exchange and audit only the other model's Round 1 report(s) (`2` concurrent calls); no model ever audits its own Round 1 report, and no third serial relay pass runs.
     - Each Round 2 report outputs structured items keyed to existing Round 1 proposal identifiers with stance `endorse` or `challenge` (requiring at least one cited repository path check), plus optional cross-perspective `supplement` bullets.
   - **Synthesis and Consultation Trace (`trace.json`)**: The synthesizer receives Round 1 proposals together with validated Round 2 peer reviews in its single synthesis call. `<run_dir>/panel/trace.json` stays backward-compatible with Phase 8 readers while recording `cross_review: true`, `<run_dir>/panel/<member_id>_cross.md` artifacts, one `panel_cross_review_completed` event per Round 2 reviewer, and a `peer_reviews` list on each proposal (`reviewer_id`, `stance`, `text`, `citations`). Unknown target proposal IDs or self-reviews are isolated as invalid and never attached as endorsements or challenges. The Studio node drawer renders peer challenges and endorsements beneath each proposal and surfaces challenged proposals first.

## Constraints

- Keep the Python core on the standard library only (Python 3.11+); `tests/test_stdlib_only.py` stays green.
- Do not modify `.baton/00_RFC.md` until the user explicitly promotes this draft; do not change the SQLite schema, `schemas.py` `PlanDAG` structure, the guided session file schema, the stage enum, or `web/package-lock.json`.
- Every `provider:model@effort` combination selected for `Format as RFC` or `Cross-review` passes through `model_catalog.normalize_spec`.
- Candidate verification commands for `Copy formatting prompt` and `POST /api/rfc/format` are extracted deterministically by reading repository files bounded inside `repo_path` (`is_relative_to` check, no symlink escape, no subprocess execution).
- Round 2 cross-review remains strictly read-only (`cwd=repo_path`, no write tools). If a Round 2 reviewer fails or returns unstructured text, the panel logs the failure or fallback and still proceeds to synthesis with Round 1 reports; only zero Round 1 successes or a synthesizer failure raises `PanelPhaseError`. Resume reuses saved Round 1, Round 2, `trace.json`, and `master_spec.md` artifacts without repeating calls.
- **Unslop UI and Studio token rules (`heydamir/unslop`, CC BY 4.0)**:
  - **Quiet chrome & single primary action**: The four pasted-RFC recovery actions render as a flat single-row secondary/ghost action bar separated from `RfcWarnings` by a `1px solid var(--border)` hairline (`8px` radius). Never render four bordered cards (no card-in-card nesting) and never add a second `data-primary="true"` button on the screen.
  - **Inline consent over modal interruption**: The `Cross-review` token warning uses an inline consent strip (`--secondary` surface with a `2px` `--status-waiting` left rule), never a full-screen backdrop modal on switch toggle and never `--status-failed` red (reserved for errors and destructive actions) or `--status-passed` green (reserved strictly for exit-code-0 gate receipts).
  - **Zero AI clichés or decorative motion**: No emoji or sparkle glyphs on any button, heading, badge, or warning; no gradients or pulsing/shimmer animations while formatting an RFC (use the static elapsed-time status line and `var(--dur-press)` / `var(--ease)` color/border transitions only).
  - **Typography, grid, and bilingual copy**: Use only the five type-size tokens (`--fs-stage` to `--fs-badge`), weights `400/500/600`, `tabular-nums` on readiness scores and invocation counts, and `4px` grid spacing (`2px` below `8px`). English UI strings use ASCII sentence case; Chinese and English avoid anthropomorphic phrasing ("help me", "AI partner") and keep strict key parity in `web/src/i18n/messages.ts`.
- One verifiable goal per round; each round appends a `LOG.md` entry and a `LOG-INDEX.md` line.

## Non-Goals

- Serial three-pass ring relays (`A -> B -> C` across three sequential rounds), free-form multi-turn agent debates, or letting a model cross-review its own Round 1 report.
- Overwriting non-empty user text when inserting a template, or allowing `Format as RFC` to invent unstated product requirements or unverified shell commands so a vague draft artificially passes `safe_for_overnight`.
- Blocking backdrop modals triggered by toggling workflow switches prior to the inline launch confirmation.
- Changing Arena ranking boards, specialist perspectives, synthesizer precedence rules, or pre-launch dollar cost forecasts (permanently dropped in `docs/STUDIO_MASTER_PLAN.md` section 8.4).
- New CLI subcommands or MCP tools beyond supporting `cross_review` in the panel run configuration and launch payload.

## Architecture & Deliverables

- **Milestone 1 - Fill-in marker guard, repo command hints & RFC formatting API**:
  - `src/vibebaton/rfc_checker.py`: detect unfilled `[Fill in:` and `【这里填` markers as readiness warnings (`safe_for_overnight: false`); deterministic helper `detect_repo_check_commands(repo_path)` reading bounded manifest files; section-append helper for missing headings and prompt builder for external formatting.
  - `src/vibebaton/web_server.py`: `GET /api/rfc/check-hints` (or included in `POST /api/rfc/check`) returning detected repository check commands, and `POST /api/rfc/format` accepting `{ markdown, model_spec }`, validating `model_spec` via `normalize_spec` against ready providers, invoking the selected model with the anti-fabrication rubric, and returning `{ rfc_markdown, readiness, responding_model }`.
  - `tests/`: readiness rejection of `[Fill in:` / `【这里填` markers; bounded manifest command detection without shell execution; default cost-effective model ranking (`standard` > `eco` > `flagship`); `POST /api/rfc/format` contract, normalization guard, and preservation of unstated items as fill-in markers.
- **Milestone 2 - Blueprint fast-lane recovery bar & chat carry-over (Unslop compliant)**:
  - `web/src/components/inspector/wizard/RfcStep.tsx` and `web/src/components/guided/GuidedBrainstormStep.tsx`: flat recovery action bar (`Insert RFC template` / `Add missing sections`, `Copy formatting prompt`, `Format as RFC` with inline ready-model dropdown and `Restore original`, and `Continue in chat` carrying pasted Markdown into the brainstorm session); bilingual copy in `web/src/i18n/messages.ts`.
  - `vitest`: empty vs non-empty template insertion never losing user text; clipboard prompt containing current draft and repo command hints; default model selection (`standard` > `eco` > `flagship`), rewrite apply + one-click undo; chat carry-over; `tokensContract` assertions verifying zero emojis, single `data-primary`, `4px` spacing grid, and no nested cards.
- **Milestone 3 - Two-round parallel cross-review engine & trace extension**:
  - `src/vibebaton/panel.py`, `src/vibebaton/config.py`, `prompts/panel_cross_review.md`, and `prompts/panel_synthesizer.md`: `cross_review: bool = False` in panel plan/settings; deterministic reviewer pairing for 3 distinct models (`3` calls) and 2 distinct models (`2` calls, zero self-review); deterministic parser for `endorse` / `challenge` / `supplement` items with repository path check; `panel_cross_review_completed` event, `<member_id>_cross.md` artifacts, `peer_reviews` in `trace.json`, and resume reuse.
  - `tests/`: 3-model and 2-model pairing (asserting zero self-review and `6` vs `7` total panel calls); unknown proposal ID and self-ID rejection; graceful degradation when a Round 2 reviewer fails; backward compatibility of `trace.json`, `case_export.py`, and `report.py`; resume idempotency.
- **Milestone 4 - Studio Cross-review inline consent, node drawer & release walkthrough**:
  - `web/src/components/guided/GuidedLaunchBar.tsx` and `PanelTraceSection.tsx`: `Cross-review` switch gated on `>= 2` distinct models in the active panel; inline consent strip showing exact call counts (`6` or `7` vs `4`) and requiring explicit confirmation before enabling; peer challenges and endorsements in specialist and synthesizer drawers with zero green tokens; walkthrough in a throwaway repo (`1280x860` keyboard-only and `375x812` touch, light/dark, `EN`/`中文`) plus README, tutorial, and glossary updates.

## Verification & Acceptance Criteria

1. An RFC containing `[Fill in:` or `【这里填` outside fenced code blocks records a readiness warning and sets `safe_for_overnight` to `false`.
2. When the Blueprint paste field is empty, `Insert RFC template` populates the five standard headings with localized fill-in markers; when the paste field is non-empty and `safe_for_overnight` is `false`, `Add missing sections` appends only the missing sections (and a verification fence when commands are absent) without modifying or deleting existing user text.
3. Clicking `Continue in chat` while the paste field holds text switches to the chat view and carries the pasted text into the brainstorm session rather than presenting a blank composer.
4. Clicking `Copy formatting prompt` writes a complete prompt to the clipboard containing the five-section RFC rubric, repository-detected check commands (when present), the anti-fabrication rule, and the user's current draft text.
5. Expanding `Format as RFC` lists only ready models from the user's configured providers and defaults deterministically to the highest-ranked ready `standard` tier model, falling back to `eco` and then `flagship`.
6. Submitting `Format as RFC` calls `POST /api/rfc/format` with a `normalize_spec`-validated model, updates the paste editor and readiness score, preserves a one-click `Restore original` action that restores the exact prior text, and rejects unready or malformed model specs with `400`.
7. `detect_repo_check_commands` reads repository manifests strictly inside `repo_path` without executing subprocesses or following symlinks outside the repository.
8. On the Blueprint launch card, `Cross-review` is enabled only when `mode === 'panel'` and the active specialist lineup has at least two distinct canonical model IDs; otherwise it is disabled with a plain explanation.
9. Toggling `Cross-review` on does not flip the setting until the user clicks `Enable cross-review` inside the inline consent strip (which states `7` calls for 3 distinct models or `6` calls for 2 distinct models, versus `4` calls without cross-review); clicking `Cancel` or pressing `Escape` leaves `Cross-review` off.
10. A panel run with `cross_review: false` makes the exact same model invocations and produces the exact same artifacts and events as Phase 8.
11. A panel run with `cross_review: true` and 3 distinct models runs 3 concurrent Round 1 calls, 3 concurrent Round 2 cross-review calls (each reviewing the other two specialists), and 1 synthesizer call (`7` total); with 2 distinct models it runs Round 1, 2 concurrent Round 2 calls where each distinct model reviews only the other model's Round 1 report(s), and 1 synthesizer call (`6` total, zero self-reviews).
12. Validated Round 2 `endorse` and `challenge` items (with single-pass repository path existence checks) are attached to their target Round 1 proposals under `peer_reviews` in `<run_dir>/panel/trace.json`; unknown proposal IDs, self-targeted IDs, or unstructured Round 2 outputs never fail the run and never appear as valid endorsements or challenges.
13. Resuming a paused or interrupted `cross_review` panel run reuses completed Round 1, Round 2, `trace.json`, and `master_spec.md` artifacts without repeating completed invocations.
14. Opening a specialist or synthesizer node in the Studio drawer for a `cross_review` run displays Round 2 peer challenges and endorsements labelled by reviewer, surfaces challenged proposals alongside disagreements, and uses zero green colour tokens.
15. All new UI surfaces pass Unslop and Phase 4 token checks: zero emojis or decorative gradients, no nested bordered cards in the paste lane, no backdrop modal on switch toggle, at most one `data-primary="true"` button per screen, `4px` spacing grid, five-size typography scale, and `EN | 中文` message parity with ASCII-only English copy.
16. With the keyboard only at `1280x860`, and with touch input at `375x812`, a user recovers a low-readiness pasted draft, confirms `Cross-review` via the inline consent strip, and inspects a Round 2 peer challenge in the node drawer in both themes and both languages with zero horizontal overflow.
17. `.baton/00_RFC.md` (until explicitly promoted), SQLite tables, `schemas.py`, the guided session schema, the stage enum, and `web/package-lock.json` remain unchanged; earlier inventory and token contract tests stay green.
18. All Python tests and all Studio tests pass, the type check is clean, and the production build succeeds.

```bash
python -m unittest discover -s tests
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
```

## Roadmap After This RFC (information only)

This section is not part of the scope above. Planners and executors must not plan, build, or verify anything listed here. Before promoting this file to `.baton/00_RFC.md`, obtain explicit user confirmation.
