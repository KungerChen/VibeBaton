# Step 10 — Assistant Batch 2 (Takeover Brief, Sign-off Annotation Drafts, Project Convention Recipes)

## 1. Background & Goal
Per `docs/design/TRI_REVIEW_DECISIONS_20261218.md` §5 (Step 10), deliver the second batch of Studio Assistant capabilities on top of the Phase 33–36 + Step 9 (`UI-P4`) foundation:
1. **Takeover Brief (人工接手交接单)** — structured, read-only handoff summary for `FAILED` / `PAUSED` / `WAITING_HUMAN` / `HALTED` runs.
2. **Sign-off Selection Annotation Drafts (签收页选区建议批注草稿)** — confirmed assistant suggestion writes directly into `signoffAnnotations.ts` draft recovery buffer without ever auto-submitting a revision.
3. **Project Convention On-Demand Recipes & Blueprint Carry-in (项目约定按需配方与带入蓝图)** — read-only tool scanning project convention files + on-demand recipe prompt + non-destructive carry-in into the Guided Blueprint draft.

## 2. Architecture & Size Budget
- **New pure modules (avoid bloating `web_server.py`, `engine.py`, `assistant_tools_run.py`)**:
  - `src/vibebaton/assistant_takeover.py` (pure helper building sanitized Takeover Brief JSON + Markdown from `StateStore` & Git metadata)
  - Minimal wiring in `src/vibebaton/assistant_tools_run.py` (`<= 25` net lines), `src/vibebaton/assistant_tools_repo.py` (`get_project_conventions`), `src/vibebaton/assistant_actions_run.py` (`suggest_signoff_annotation`)
  - Frontend wiring in `web/src/components/guided/signoffAnnotations.ts`, `web/src/components/assistant/panelCopy.ts`, `EmptyStage.tsx`, `ConfirmCard.tsx`, `AssistantPanel.tsx` / `assistantStore.ts`, `GuidedBrainstormStep.tsx`
- **Hard Budget (`size_budget.py --base 28673365`)**:
  - Net production lines: `<= 400`
  - Net total lines (production + test): `<= 800`
  - `web_server.py`: `<= 30` net lines; `engine.py`: `0` net lines; no new production file > 1,500 lines
  - Main bundle chunk gzip: `<= 500,000` bytes (`< 500 KB`) — keep new assistant UI lean or lazy-loaded so the main chunk never crosses 500 KB!

## 3. Acceptance Criteria
- **AC01 (Takeover Brief read-only tool & recipe)**:
  - `src/vibebaton/assistant_takeover.py` provides `build_takeover_brief(store, repo_root, run_id, locale)` returning structured JSON (`run_id`, `status`, `branch`, `head_sha`, `current_milestone`, `failed_tasks`, `failed_gates`, `open_decisions`, `changed_files`, `safe_next_steps`, `markdown`). Strictly read-only, secret-redacted (never leaks tokens/credentials), handles missing runs cleanly with an error dict.
  - Registered as read-only tool `get_takeover_brief` in `assistant_tools_run.py` (≤ 25 net lines in that file).
  - `EmptyStage.tsx` / `panelCopy.ts` exposes a bilingual Takeover Brief recipe chip when a run is in `FAILED` / `PAUSED` / `WAITING_HUMAN` / `HALTED`.
  - Unit tests cover active/failed/paused/missing runs and secret redaction.
- **AC02 (Sign-off annotation draft card → `signoffAnnotations.ts`)**:
  - `assistant_actions_run.py` registers `suggest_signoff_annotation` action: validates `run_id` (must exist & be `READY_FOR_FINAL_GATE`), `path`, `side` (`"new" | "old"`), `start` (>= 1), `end` (>= start), `text` (non-empty, ≤ 2,000 chars), `quote` (string); preview shows target file/line/text without mutating any run state; execute verifies run is still `READY_FOR_FINAL_GATE` and returns `{ ok: True, run_id, head_sha, draft: { id: None, path, side, start, end, text, quote } }` (never submits revision or writes repo files).
  - `web/src/components/guided/signoffAnnotations.ts` exports `stageAssistantSignoffEdit(scope, edit)` which writes into the workspace-scoped `v2` `EDITS_PREFIX` buffer (refusing cross-workspace unscoped writes when `!scope.workspace`) and dispatches a `vibebaton:signoff-draft-updated` window event; `useSignoffAnnotations` listens for that event for matching `(workspace, runId, headSha)` and refreshes its in-memory `heldEdits` so an open Sign-off panel immediately sees the draft.
  - `assistantStore.ts` / `ConfirmCard.tsx` handles confirmed `suggest_signoff_annotation` receipts by calling `stageAssistantSignoffEdit` with the active workspace scope and showing a concise receipt summary (file + line range).
  - Unit tests cover backend validation/preview/execute and frontend `stageAssistantSignoffEdit` + live hook sync + workspace isolation.
- **AC03 (Project conventions read-only tool, recipe & blueprint carry-in)**:
  - `src/vibebaton/assistant_tools_repo.py` registers read-only tool `get_project_conventions`: scans existing repo convention files (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `.baton/conventions.md`) up to bounded byte/line caps, redacts secrets, and returns `{ files: [{ path, headings, excerpt }], summary }`.
  - `panelCopy.ts` / `EmptyStage.tsx` exposes a bilingual "Check project conventions" (`梳理项目约定`) recipe prompt.
  - Frontend provides a clean non-destructive carry-in event/bridge (`vibebaton:blueprint-carry-in`) so clicking "Carry into blueprint" (`带入蓝图`) on an assistant reply appends the selected text into `GuidedBrainstormStep`'s draft input (never silently overwriting existing user text; separated by a blank line if non-empty).
  - Unit tests cover `get_project_conventions` (present/missing/bounded files) and blueprint carry-in append behavior.
- **AC04 (Full gates, budget & preservation)**:
  - `python scripts/gen_studio_locations.py --check` passes.
  - `npm.cmd --prefix web run typecheck` passes.
  - `npm.cmd --prefix web test -- --run` passes.
  - `npm.cmd --prefix web run build -- --configLoader runner` passes.
  - `python scripts/size_budget.py --base 28673365 --max-net-production 400 --max-net-total 800 --max-bundle-gzip 500000` passes.
  - `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone` passes.
  - Preservation boundaries intact: `liquid-theme` / water sound, Lab `tour/*` / `QuickStart`, 6 `SETTINGS_SECTIONS`, `ScopeBadge.tsx`, `--status-*` tokens, `.bootstrap-runner`.

## 4. Verification Commands
- `python scripts/gen_studio_locations.py --check`
- `npm.cmd --prefix web run typecheck`
- `npm.cmd --prefix web test -- --run`
- `npm.cmd --prefix web run build -- --configLoader runner`
- `python scripts/size_budget.py --base 28673365 --max-net-production 400 --max-net-total 800 --max-bundle-gzip 500000`
- `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`
