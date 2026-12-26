import { act, createElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { assert, expect, vi } from 'vitest';
import { MESSAGES } from '../i18n/messages';
import { Button } from '../components/ui/button';
import {
  useGuidedSignOffView, type GuidedSignOffPanelProps, type SignOffLineage, type SignOffSummary,
} from '../components/guided/GuidedSignOffPanel';
import { elements, mount as mountDom, type MountOptions } from './reactDom';

export const SIGN_OFF_SHAS = { A: 'a'.repeat(40), B: 'b'.repeat(40), C: 'c'.repeat(40), M: 'd'.repeat(40), LATER: 'e'.repeat(40) } as const;
export const SIGN_OFF_EN = MESSAGES.en.guided;
export const APPROVE_MAIN = SIGN_OFF_EN.signOff.approveInto('main');

export const makeSignOffSummary = (overrides: Partial<SignOffSummary> = {}): SignOffSummary => ({
  testsPassed: 12, testsTotal: 12, changedFiles: ['src/example.ts'], reportUrl: '/api/runs/run-42/report', ...overrides,
});

export const makeSignOffLineage = (overrides: Partial<SignOffLineage> = {}): SignOffLineage => ({
  status: 'READY_FOR_FINAL_GATE',
  lineage: { parent_run_id: 'run-parent', base_ref: 'main', start_sha: SIGN_OFF_SHAS.B, result_sha: SIGN_OFF_SHAS.C },
  rootStartSha: SIGN_OFF_SHAS.A, currentBaseSha: SIGN_OFF_SHAS.A, mergedSha: null, preMergeSha: null, ...overrides,
});

export function defaultSignOffProps(
  base: Partial<GuidedSignOffPanelProps>,
  overrides: Partial<GuidedSignOffPanelProps> = {},
): GuidedSignOffPanelProps {
  const lineage = overrides.lineage ?? base.lineage ?? makeSignOffLineage();
  const summary = overrides.summary ?? base.summary ?? makeSignOffSummary();
  return {
    runId: 'run-42', runStatus: 'READY_FOR_FINAL_GATE', summary, locale: 'en', lineage,
    onFinalized: vi.fn(), lineageLoader: vi.fn(async () => lineage), ...base, ...overrides,
  };
}

export function createSignOffHarness(
  makeProps: (overrides?: Partial<GuidedSignOffPanelProps>) => GuidedSignOffPanelProps,
  extraButtons?: (view: ReactNode) => ReactElement<Record<string, unknown>>[],
) {
  let currentView: ReactNode = null;
  let currentProps!: GuidedSignOffPanelProps;
  async function mountPanel(
    overrides: Partial<GuidedSignOffPanelProps> = {},
    options: { setup?: MountOptions['setup']; transformView?: (view: ReactNode) => ReactNode } = {},
  ) {
    currentProps = makeProps(overrides);
    function Probe() {
      const rendered = useGuidedSignOffView(currentProps);
      currentView = options.transformView ? options.transformView(rendered) : rendered;
      return null;
    }
    const { render } = await mountDom(createElement(Probe), { setup: options.setup });
    return async (next: Partial<GuidedSignOffPanelProps>) => {
      currentProps = { ...currentProps, ...next };
      await render(createElement(Probe));
    };
  }
  const findButton = (label: string) =>
    (extraButtons ? [...elements(currentView), ...extraButtons(currentView)] : elements(currentView))
      .find((node) => node.type === Button && node.props.children === label);
  const button = (label: string) => { const node = findButton(label); assert(node, `Expected button: ${label}`); return node; };
  async function click(label: string) {
    const node = button(label);
    expect(node.props.disabled).not.toBe(true);
    await act(async () => { (node.props.onClick as () => void)(); });
  }
  return {
    get view() { return currentView; }, get props() { return currentProps; },
    mountPanel, findButton, button, click, html: () => renderToStaticMarkup(currentView),
  };
}
