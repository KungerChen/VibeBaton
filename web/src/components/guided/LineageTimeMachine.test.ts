import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { mount, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { LineageSummaryProps } from './LineageSummary';
import type { RollbackPreview, TimeMachineTarget } from './lineageTargets';
import {
  LineageTimeMachine,
  type LineageTimeMachineProps,
  type RfcSide,
} from './LineageTimeMachine';

const SHA_BASE = 'a'.repeat(40);
const SHA_R1 = 'b'.repeat(40);
const SHA_R2 = 'c'.repeat(40);
const SHA_R3 = 'd'.repeat(40);
const SHA_MERGED = 'e'.repeat(40);

const copy = MESSAGES.en.guided.timeMachine;
const rollbackCopy = MESSAGES.en.guided.m3.rollback;

function visibleText(html: string): string {
  return html
    .replace(/<[^>]*>/g, ' ')
    .replace(/&#x27;|&apos;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/\s+/g, ' ');
}

function baseSummary(overrides: Partial<LineageSummaryProps> = {}): LineageSummaryProps {
  return {
    runId: 'r3',
    status: 'READY_FOR_FINAL_GATE',
    lineage: {
      parent_run_id: 'r2',
      base_ref: 'main',
      start_sha: SHA_R2,
      result_sha: SHA_R3,
    },
    rootStartSha: SHA_BASE,
    currentBaseSha: SHA_BASE,
    ...overrides,
  };
}

const THREE_LEVEL_TARGETS: TimeMachineTarget[] = [
  {
    key: 'base',
    kind: 'original_base',
    runId: null,
    toSha: SHA_BASE,
    mode: 'abandon_all',
    selectable: true,
    reason: null,
  },
  {
    key: 'run:r1',
    kind: 'middle',
    runId: 'r1',
    toSha: SHA_R1,
    mode: null,
    selectable: false,
    reason: 'middle',
  },
  {
    key: 'run:r2',
    kind: 'previous_revision',
    runId: 'r2',
    toSha: SHA_R2,
    mode: 'revert_revision',
    selectable: true,
    reason: null,
  },
  {
    key: 'run:r3',
    kind: 'current',
    runId: 'r3',
    toSha: SHA_R3,
    mode: null,
    selectable: false,
    reason: 'current',
  },
];

const TWO_LEVEL_TARGETS: TimeMachineTarget[] = [
  {
    key: 'base',
    kind: 'original_base',
    runId: null,
    toSha: SHA_BASE,
    mode: 'abandon_all',
    selectable: true,
    reason: null,
  },
  {
    key: 'run:r1',
    kind: 'previous_revision',
    runId: 'r1',
    toSha: SHA_R1,
    mode: 'revert_revision',
    selectable: true,
    reason: null,
  },
  {
    key: 'run:r2',
    kind: 'current',
    runId: 'r2',
    toSha: SHA_R2,
    mode: null,
    selectable: false,
    reason: 'current',
  },
];

function baseProps(overrides: Partial<LineageTimeMachineProps> = {}): LineageTimeMachineProps {
  return {
    locale: 'en',
    summary: baseSummary(),
    targets: THREE_LEVEL_TARGETS,
    selectedKey: null,
    onSelect: vi.fn(),
    preview: null,
    rfc: null,
    busy: false,
    canConfirm: false,
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
    ...overrides,
  };
}

function renderHtml(overrides: Partial<LineageTimeMachineProps> = {}): string {
  return renderToStaticMarkup(createElement(LineageTimeMachine, baseProps(overrides)));
}

const click = (target: TestElement) => act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

describe('LineageTimeMachine', () => {
  test('renders LineageSummary at top plus an <ol> rail with disabled buttons and visible inline reasons', async () => {
    const html = renderHtml();
    const summaryStart = html.indexOf('guided-lineage-summary');
    const summaryEnd = html.indexOf('</section>', summaryStart);
    const railOlStart = html.indexOf('<ol', summaryEnd);

    expect(summaryStart).toBeGreaterThan(-1);
    expect(summaryEnd).toBeGreaterThan(summaryStart);
    expect(railOlStart).toBeGreaterThan(summaryEnd);

    // Reasons must appear in visible text, not hidden inside title attributes alone.
    const text = visibleText(html);
    expect(text).toContain(copy.reasons.middle);
    expect(text).toContain(copy.reasons.current);

    const view = await mount(createElement(LineageTimeMachine, baseProps()));
    const rail = view.container.find(
      'ol',
      (el) => !(el.getAttribute('class') ?? '').includes('guided-lineage-summary__chain'),
    );
    expect(rail).toBeDefined();

    const buttons = rail!.findAll('button');
    expect(buttons).toHaveLength(4);
    const disabledButtons = buttons.filter((b) => b.disabled || b.hasAttribute('disabled'));
    const enabledButtons = buttons.filter((b) => !b.disabled && !b.hasAttribute('disabled'));
    expect(disabledButtons).toHaveLength(2);
    expect(enabledButtons).toHaveLength(2);
    expect(rail!.textContent).toContain(copy.reasons.middle);
    expect(rail!.textContent).toContain(copy.reasons.current);
  });

  test('clicking a selectable target (data-target="run:r1") invokes onSelect(target)', async () => {
    const onSelect = vi.fn();
    const r1Target = TWO_LEVEL_TARGETS.find((t) => t.key === 'run:r1')!;
    const props = baseProps({
      summary: baseSummary({
        runId: 'r2',
        lineage: {
          parent_run_id: 'r1',
          base_ref: 'main',
          start_sha: SHA_R1,
          result_sha: SHA_R2,
        },
      }),
      targets: TWO_LEVEL_TARGETS,
      onSelect,
    });

    const view = await mount(createElement(LineageTimeMachine, props));
    const targetEl = view.container.find('*', (el) => el.getAttribute('data-target') === 'run:r1');
    expect(targetEl).toBeDefined();
    const clickable = targetEl!.tagName === 'BUTTON' ? targetEl! : targetEl!.find('button') ?? targetEl!;
    await click(clickable);
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith(r1Target);
  });

  test('renders preview details, full SHAs in title attributes, and single confirm + cancel buttons', async () => {
    const preview: RollbackPreview = {
      mode: 'revert_revision',
      branch: 'baton/runs/r2',
      fromSha: SHA_R2,
      toSha: SHA_R1,
      dropped: ['r2'],
      kept: ['r1'],
      rfcCompareRunId: 'r1',
    };
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const props = baseProps({
      summary: baseSummary({
        runId: 'r2',
        lineage: {
          parent_run_id: 'r1',
          base_ref: 'main',
          start_sha: SHA_R1,
          result_sha: SHA_R2,
        },
      }),
      targets: TWO_LEVEL_TARGETS,
      selectedKey: 'run:r1',
      preview,
      rfc: {
        current: { state: 'ready', text: '# V2' },
        target: { state: 'ready', text: '# V1' },
      },
      canConfirm: true,
      onConfirm,
      onCancel,
    });

    const html = renderHtml(props);
    const text = visibleText(html);
    expect(text).toContain('baton/runs/r2');
    expect(html).toContain(`title="${SHA_R2}"`);
    expect(html).toContain(`title="${SHA_R1}"`);
    expect(text).toContain(copy.dropped);
    expect(text).toContain('r2');
    expect(text).toContain(copy.kept);
    expect(text).toContain('r1');

    const view = await mount(createElement(LineageTimeMachine, props));
    const group = view.container.find('*', (el) => el.getAttribute('role') === 'group' && el.getAttribute('aria-label') === rollbackCopy.confirm);
    expect(group).toBeDefined();

    const groupButtons = group!.findAll('button');
    const confirmButtons = groupButtons.filter((b) => b.textContent.includes(rollbackCopy.confirm));
    const cancelButtons = groupButtons.filter((b) => b.textContent.includes(rollbackCopy.cancel));
    expect(confirmButtons).toHaveLength(1);
    expect(cancelButtons).toHaveLength(1);

    await click(confirmButtons[0]);
    expect(onConfirm).toHaveBeenCalledTimes(1);

    await click(cancelButtons[0]);
    expect(onCancel).toHaveBeenCalledTimes(1);

    await view.render(createElement(LineageTimeMachine, { ...props, canConfirm: false }));
    const disabledGroup = view.container.find('*', (el) => el.getAttribute('role') === 'group' && el.getAttribute('aria-label') === rollbackCopy.confirm);
    const disabledConfirm = disabledGroup!.findAll('button').find((b) => b.textContent.includes(rollbackCopy.confirm));
    expect(disabledConfirm?.disabled || disabledConfirm?.hasAttribute('disabled')).toBe(true);
  });

  test('renders RFC two-column comparison states for abandon_all, undo, missing, truncated, differing, and identical snapshots', () => {
    const abandonPreview: RollbackPreview = {
      mode: 'abandon_all',
      branch: 'baton/runs/r2',
      fromSha: SHA_R2,
      toSha: SHA_BASE,
      dropped: ['r1', 'r2'],
      kept: [],
      rfcCompareRunId: null,
    };

    const abandonNullHtml = renderHtml({
      selectedKey: 'base',
      preview: abandonPreview,
      rfc: null,
    });
    expect(visibleText(abandonNullHtml)).toContain(copy.rfcNoneForBase);

    const noneSide: RfcSide = { state: 'none' };
    const abandonNoneHtml = renderHtml({
      selectedKey: 'base',
      preview: abandonPreview,
      rfc: { current: noneSide, target: noneSide },
    });
    expect(visibleText(abandonNoneHtml)).toContain(copy.rfcNoneForBase);

    const undoPreview: RollbackPreview = {
      mode: 'undo',
      branch: 'main',
      fromSha: SHA_MERGED,
      toSha: SHA_BASE,
      dropped: [],
      kept: ['r2'],
      rfcCompareRunId: null,
    };
    const undoHtml = renderHtml({
      selectedKey: 'pre_merge',
      preview: undoPreview,
      rfc: null,
      serverChecksHead: true,
    });
    expect(visibleText(undoHtml)).toContain(copy.rfcSameRevision);

    const revertPreview: RollbackPreview = {
      mode: 'revert_revision',
      branch: 'baton/runs/r2',
      fromSha: SHA_R2,
      toSha: SHA_R1,
      dropped: ['r2'],
      kept: ['r1'],
      rfcCompareRunId: 'r1',
    };

    const missingHtml = renderHtml({
      selectedKey: 'run:r1',
      preview: revertPreview,
      rfc: {
        current: { state: 'ready', text: '# V2' },
        target: { state: 'missing' },
      },
    });
    expect(visibleText(missingHtml)).toContain(copy.rfcMissing);

    const truncatedHtml = renderHtml({
      selectedKey: 'run:r1',
      preview: revertPreview,
      rfc: {
        current: { state: 'ready', text: '# V2', truncated: true },
        target: { state: 'ready', text: '# V1' },
      },
    });
    expect(visibleText(truncatedHtml)).toContain(copy.rfcTruncated);

    const differingHtml = renderHtml({
      selectedKey: 'run:r1',
      preview: revertPreview,
      rfc: {
        current: { state: 'ready', text: '# V2\nAdded line' },
        target: { state: 'ready', text: '# V1\nOld line' },
      },
    });
    const differingText = visibleText(differingHtml);
    expect(differingText).toContain(copy.currentRfc);
    expect(differingText).toContain(copy.targetRfc);
    expect(differingText).toContain(copy.onlyInCurrent);
    expect(differingText).toContain(copy.onlyInTarget);
    expect(differingText).toContain('# V2');
    expect(differingText).toContain('Added line');
    expect(differingText).toContain('# V1');
    expect(differingText).toContain('Old line');

    const identicalHtml = renderHtml({
      selectedKey: 'run:r1',
      preview: revertPreview,
      rfc: {
        current: { state: 'ready', text: '# Same\nShared line' },
        target: { state: 'ready', text: '# Same\nShared line' },
      },
    });
    const identicalText = visibleText(identicalHtml);
    expect(identicalText).toContain(copy.rfcIdentical);
    expect(identicalText).not.toContain(copy.onlyInCurrent);
    expect(identicalText).not.toContain(copy.onlyInTarget);
  });
});
