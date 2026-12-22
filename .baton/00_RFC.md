# Step 9.5 — Markdown Parser Swap to `marked`

## 1. Background & Goal
Per `docs/design/TRI_REVIEW_DECISIONS_20261218.md` §6 #13 (pre-approved by user), replace the hand-rolled 1,255-line Markdown block & inline parser (`web/src/components/ui/markdown/blocks.ts` + `web/src/components/ui/markdown/inline.ts`) with the mature `marked` library (already installed in `web/package.json` & `web/package-lock.json`), while keeping our safe React renderer (`render.tsx`, zero `dangerouslySetInnerHTML`), KaTeX math support, `TermScope`, GFM alerts, streaming cache, and all public exports unchanged.

## 2. Deletion List & Hard Size Budget
- **Delete**:
  - `web/src/components/ui/markdown/blocks.ts` (-643 lines)
  - `web/src/components/ui/markdown/inline.ts` (-612 lines)
- **Add**:
  - `web/src/components/ui/markdown/parser.ts` (thin `marked.lexer` adapter + math/GFM-alert/safe-URL/table-meta mapping, target ≤ 380 lines)
- **Hard Budget (`size_budget.py --base 9fe4099f`)**:
  - Net production lines: `<= -500`
  - Net total lines (production + test): `<= -500`
  - Main bundle chunk gzip: `<= 500,000` bytes (`< 500 KB`)
  - No new production file > 1,500 lines; `web_server.py` and `engine.py` untouched (0 net lines).

## 3. Acceptance Criteria
- **AC01 (Delete hand-rolled parsers & wire `marked`)**:
  - `web/src/components/ui/markdown/blocks.ts` and `web/src/components/ui/markdown/inline.ts` are deleted.
  - `web/src/components/ui/markdown/parser.ts` uses `marked` (`Marked` / `marked.lexer` with GFM enabled) to implement `parseMarkdownDocument`, `parseMarkdownBlocks`, `hasBlockMarkdown`, `tokenizeInlineMarkdown`, `stripInlineMarkdown`, and `isSafeHref` / table metadata (`getTableMetadata` if used by `render.tsx`).
  - `MarkdownView.tsx`, `render.tsx`, `streaming.ts`, and `parse.test.ts` import from `./parser` (or `../MarkdownView`). Public exports of `MarkdownView.tsx` (`MarkdownView`, `MarkdownInline`, `hasBlockMarkdown`, `parseMarkdownBlocks`, `stripInlineMarkdown`, `tokenizeInlineMarkdown`, `AlertKind`, `InlineToken`, `MarkdownBlock`, `TableAlign`) remain identical.
- **AC02 (Full feature & XSS parity)**:
  - Zero `dangerouslySetInnerHTML` in Markdown rendering (React elements via `render.tsx` only; KaTeX `math.tsx` remains unchanged).
  - Preserves: variable-length & tilde code fences, GFM tables (escaped pipes, code-span pipes, math pipes, explicit alignment metadata, `<br/>` in cells, escaped `<script>`), nested/ordered/paren/task lists and list continuity across code blocks, recursive blockquotes and all 5 GFM alert callouts (`NOTE`, `TIP`, `IMPORTANT`, `WARNING`, `CAUTION`), display math (`$$...$$`, `\[...\]`) & inline math (`$...$`, `\(...\)`) without misparsing currency (`$0.12`), reference link definitions, safe URL filtering (`http:`/`https:`/`mailto:` only; `javascript:` and local paths like `D:/repo/src/cli.py:190` stay plain text), `MarkdownView` memoization (normalizing line endings at start of parse), and `repairStreamingTail` + `StreamingParseCache`.
  - All existing Markdown & Studio tests pass (`parse.test.ts`, `MarkdownView.test.ts`, `MarkdownAuto.test.ts`, `termLens.test.ts`, and full `vitest` suite).
- **AC03 (Four-way frontend gate + budget + Python milestone gate)**:
  - `python scripts/gen_studio_locations.py --check` passes.
  - `npm.cmd --prefix web run typecheck` passes.
  - `npm.cmd --prefix web test -- --run` passes (0 failures).
  - `npm.cmd --prefix web run build -- --configLoader runner` passes.
  - `python scripts/size_budget.py --base 9fe4099f --max-net-production -500 --max-net-total -500 --max-bundle-gzip 500000` passes.
  - `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone` passes.
- **AC04 (Preservation boundaries)**:
  - No changes to `liquid-theme` / water sound, Lab `tour/*` / `QuickStart`, 6 `SETTINGS_SECTIONS`, `ScopeBadge.tsx`, `--status-*` tokens, or `.bootstrap-runner`.

## 4. Verification Commands
- `python scripts/gen_studio_locations.py --check`
- `npm.cmd --prefix web run typecheck`
- `npm.cmd --prefix web test -- --run`
- `npm.cmd --prefix web run build -- --configLoader runner`
- `python scripts/size_budget.py --base 9fe4099f --max-net-production -500 --max-net-total -500 --max-bundle-gzip 500000`
- `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`
