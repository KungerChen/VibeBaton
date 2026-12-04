import { describe, expect, test } from 'vitest';
import type { L0ModelOption, RfcFormatResult } from '../../../api/client';
import { checkRfcReadiness } from '../../../api/offlineRfc';
import { shouldShowDraftActions } from './rfcDraftTools';
import {
  createRfcFormatState,
  downloadFilename,
  formatReducer,
  pickDefaultFormatModel,
} from './rfcFormatState';

function dropdownOption(model: string, details: Pick<L0ModelOption, 'cost_tier' | 'ready'> = {}): L0ModelOption {
  return { provider: 'codex_sub', model, effort: 'high', spec: `codex_sub:${model}@high`, label: model, ...details };
}

describe('pickDefaultFormatModel', () => {
  const flagship = dropdownOption('flagship', { cost_tier: 'flagship' });
  const firstEco = dropdownOption('z-eco', { cost_tier: 'eco', ready: true });
  const firstStandard = dropdownOption('z-standard', { cost_tier: 'standard', ready: true });
  const options = [
    flagship,
    dropdownOption('unavailable-eco', { cost_tier: 'eco', ready: false }),
    dropdownOption('unavailable-standard', { cost_tier: 'standard', ready: false }),
    firstStandard,
    firstEco,
    dropdownOption('a-eco', { cost_tier: 'eco' }),
    dropdownOption('a-standard', { cost_tier: 'standard' }),
  ];

  test.each([
    { profile: 'eco', first: firstEco, second: firstStandard },
    { profile: 'balanced', first: firstStandard, second: firstEco },
    { profile: 'max_quality', first: firstStandard, second: firstEco },
  ] as const)('$profile picks the first ready dropdown option in each preferred tier', ({ profile, first, second }) => {
    const firstTierUnavailable = options.map((option) => (
      option.cost_tier === first.cost_tier ? { ...option, ready: false } : option
    ));
    const flagshipTierOnly = firstTierUnavailable.filter((option) => option.cost_tier !== second.cost_tier);

    const choice = pickDefaultFormatModel(options, profile);
    expect(choice.model).toBe(first);
    expect(choice.reason).toBeNull();
    expect(pickDefaultFormatModel(firstTierUnavailable, profile).model).toBe(second);
    expect(pickDefaultFormatModel(flagshipTierOnly, profile).model).toBe(flagship);
  });

  test('returns the same reason for empty and entirely unavailable dropdowns', () => {
    const unavailable = options.map((option) => ({ ...option, ready: false }));
    const expected = { model: null, reason: 'no_ready_model' };
    expect(pickDefaultFormatModel([], 'balanced')).toEqual(expected);
    expect(pickDefaultFormatModel(unavailable, 'eco')).toEqual(expected);
  });

  test('uses catalog tiers by model ID while keeping the order and spec from the L0 response', () => {
    const first = dropdownOption('unclassified');
    const second = dropdownOption('classified');
    const catalogTiers = new Map<string, L0ModelOption['cost_tier']>([['classified', 'eco']]);
    const models = [first, second].map((option) => ({
      ...option,
      cost_tier: catalogTiers.get(option.model),
    }));

    expect(pickDefaultFormatModel(models, 'balanced').model).toBe(models[0]);
    expect(pickDefaultFormatModel(models, 'eco').model).toBe(models[1]);
  });
});

const WORKSPACE = 'workspace-a';
const ORIGINAL = [
  '## Goals',
  'Make the project setup steps reproducible for contributors.  ',
  '## Constraints',
  'Keep the existing package manager and verify with npm test.',
  '',
].join('\r\n');
const FORMATTED = ORIGINAL + [
  '',
  '## Verification & Acceptance Criteria',
  '1. The test suite passes.',
  '',
  '```bash',
  'npm test',
  '```',
  '',
].join('\r\n');
const RESULT: RfcFormatResult = {
  rfc_markdown: FORMATTED,
  readiness: checkRfcReadiness(FORMATTED),
  responding_model: 'codex_sub:gpt-6.2-sol@high',
};

function startFormatting() {
  return formatReducer(createRfcFormatState(WORKSPACE, ORIGINAL), {
    type: 'start', workspaceId: WORKSPACE, originalSnapshot: ORIGINAL,
  });
}

describe('formatReducer', () => {
  test('ignores a different workspace response, even while the new workspace is formatting', () => {
    const ready = formatReducer(startFormatting(), { type: 'succeed', workspaceId: WORKSPACE, result: RESULT });
    const adopted = formatReducer(ready, { type: 'adopt' });
    const generating = formatReducer(adopted, { type: 'start', workspaceId: WORKSPACE, originalSnapshot: FORMATTED });
    const switched = formatReducer(generating, { type: 'workspaceChanged', newId: 'workspace-b' });
    expect(switched).toEqual(createRfcFormatState('workspace-b'));
    const newDraft = '# A different workspace\n';
    const current = formatReducer(switched, { type: 'start', workspaceId: 'workspace-b', originalSnapshot: newDraft });

    expect(formatReducer(current, { type: 'succeed', workspaceId: WORKSPACE, result: RESULT })).toBe(current);
    expect(formatReducer(current, { type: 'fail', workspaceId: WORKSPACE, error: 'Old error' })).toBe(current);
    expect(current.editorText).toBe(newDraft);
  });

  test('keeps in-flight edits through success and restores the exact text that adoption replaced', () => {
    const editedDraft = ORIGINAL + '\r\nKeep this new note.  \r\n';
    const edited = formatReducer(startFormatting(), { type: 'editorChanged', text: editedDraft });
    const waiting = formatReducer(edited, { type: 'tick', elapsedSeconds: 7 });
    expect(waiting.request).toEqual({ status: 'formatting', elapsedSeconds: 7, originalSnapshot: ORIGINAL });

    const ready = formatReducer(waiting, { type: 'succeed', workspaceId: WORKSPACE, result: RESULT });
    expect(ready.editorText).toBe(editedDraft);
    expect(ready.preview).toEqual({ result: RESULT, originalSnapshot: ORIGINAL });

    const adopted = formatReducer(ready, { type: 'adopt' });
    expect(adopted.editorText).toBe(FORMATTED);
    expect(adopted.adoption).toEqual({ originalSnapshot: editedDraft, previewText: FORMATTED });
    expect(formatReducer(adopted, { type: 'adopt' })).toBe(adopted);
    const restored = formatReducer(adopted, { type: 'restore' });
    expect(restored).toMatchObject({ editorText: editedDraft, needsConfirm: false, adoption: null });
  });

  test('asks before replacing post-adoption edits and preserves them when restore is cancelled', () => {
    const ready = formatReducer(startFormatting(), { type: 'succeed', workspaceId: WORKSPACE, result: RESULT });
    const adopted = formatReducer(ready, { type: 'adopt' });
    const manuallyEdited = `${FORMATTED}\r\nNew edit.  \r\n`;
    const edited = formatReducer(adopted, { type: 'editorChanged', text: manuallyEdited });

    const confirmation = formatReducer(edited, { type: 'restore' });
    expect(confirmation).toMatchObject({ editorText: manuallyEdited, needsConfirm: true });
    const cancelled = formatReducer(confirmation, { type: 'cancelRestore' });
    expect(cancelled).toEqual(edited);
    expect(formatReducer(cancelled, { type: 'confirmRestore' })).toBe(cancelled);

    const promptedAgain = formatReducer(cancelled, { type: 'restore' });
    const restored = formatReducer(promptedAgain, { type: 'confirmRestore' });
    expect(restored).toMatchObject({ editorText: ORIGINAL, needsConfirm: false, adoption: null });
  });

  test('keeps the preview and the adopted draft snapshot when readiness hides the action bar', () => {
    const ready = formatReducer(startFormatting(), { type: 'succeed', workspaceId: WORKSPACE, result: RESULT });
    const actionBar = { checking: false, checkFailed: false, draftEmpty: false };
    expect(shouldShowDraftActions({
      ...actionBar, safeForOvernight: checkRfcReadiness(ready.editorText).safe_for_overnight,
    })).toBe(true);

    const adopted = formatReducer(ready, { type: 'adopt' });
    expect(RESULT.readiness.safe_for_overnight).toBe(true);
    expect(shouldShowDraftActions({
      ...actionBar, safeForOvernight: checkRfcReadiness(adopted.editorText).safe_for_overnight,
    })).toBe(false);
    expect(adopted.preview?.result.rfc_markdown).toBe(FORMATTED);
    expect(adopted.preview?.originalSnapshot).toBe(ORIGINAL);
    expect(adopted.adoption?.originalSnapshot).toBe(ORIGINAL);

    const restored = formatReducer(adopted, { type: 'restore' });
    expect(restored.editorText).toBe(ORIGINAL);
    expect(restored.preview).toBe(ready.preview);
  });

  test('keeps the editor, earlier preview and restore snapshot if a new request fails', () => {
    const ready = formatReducer(startFormatting(), { type: 'succeed', workspaceId: WORKSPACE, result: RESULT });
    const adopted = formatReducer(ready, { type: 'adopt' });
    const retry = formatReducer(adopted, { type: 'start', workspaceId: WORKSPACE, originalSnapshot: FORMATTED });
    const failed = formatReducer(retry, { type: 'fail', workspaceId: WORKSPACE, error: 'model_not_ready' });

    expect(failed).toEqual({ ...adopted, request: { status: 'failed', error: 'model_not_ready' } });
    expect(formatReducer(failed, { type: 'tick', elapsedSeconds: 3 })).toBe(failed);
  });
});

test('uses a localized Markdown download filename', () => {
  expect(downloadFilename('en')).toBe('formatted-rfc.md');
  expect(downloadFilename('zh')).toBe('整理后的 RFC.md');
});
