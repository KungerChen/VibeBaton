import { act, createElement } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestNode } from '../../testSupport/reactDom';
import { RunOverviewPanel } from '../guided/ContextDrawer';
import { BattleReportModal, useBattleReport } from './BattleReportModal';

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

function button(container: TestNode, label: string) {
  return propsOf(collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === label)[0]);
}

test.each([['next', '/a', 'success'], ['original', '/b', 'failure']])(
  'a late %s report in %s cannot affect a replacement view (%s)', async (id, path, result) => {
    let finish!: () => void;
    const first = new Promise<string>((resolve, reject) => {
      finish = () => result === 'success' ? resolve('Old report') : reject(new Error('Old failure'));
    });
    const getRunReport = vi.fn().mockReturnValueOnce(first).mockResolvedValue('New report');
    const client = { getRunReport, getPricing: vi.fn(), syncPricing: vi.fn(), saveCustomPricing: vi.fn() };
    const onToast = vi.fn();
    const panel = (id: string, repo_path: string) => {
      const snapshot = { run: { id, repo_path, status: 'COMPLETED' }, tasks: [], milestones: [], events: [], quotas: [] };
      return createElement(RunOverviewPanel, { snapshot, view: buildLiveRunGraph(snapshot, 'en'), client, onToast, locale: 'en' });
    };
    const { container, render } = await mount(panel('original', '/a'));
    const open = () => button(container, MESSAGES.en.guided.signOff.battleReport);
    await act(async () => { (open().onClick as () => void)(); });
    await render(panel(id, path));
    expect(open().disabled).toBe(false);
    await act(async () => { (open().onClick as () => void)(); });
    await act(async () => finish());
    expect(container.textContent).toContain('New report');
    expect(container.textContent).not.toContain('Old report');
    expect(onToast).not.toHaveBeenCalled();
  },
);

test('closing during a language reload lets the user open the report again', async () => {
  let state!: ReturnType<typeof useBattleReport>;
  let finish!: (value: string) => void;
  const client = { getRunReport: vi.fn().mockResolvedValueOnce('English')
    .mockReturnValueOnce(new Promise<string>(resolve => { finish = resolve; })).mockResolvedValue('New') };
  const onToast = vi.fn();
  function Probe({ lang }: { lang: 'en' | 'zh' }) { state = useBattleReport(client, lang, onToast); return null; }
  const { render } = await mount(createElement(Probe, { lang: 'en' }));
  await act(async () => state.show('sample'));
  await render(createElement(Probe, { lang: 'zh' }));
  await act(async () => state.close());
  await act(async () => finish('Old'));
  expect(state.loading).toBe(false);
  await act(async () => state.show('sample'));
  expect(state.report?.markdown).toBe('New');
});

test.each(['missing', 'denied', 'available'])('copy feedback with a %s clipboard', async (state) => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  if (state === 'denied') writeText.mockRejectedValue(new Error('Denied'));
  vi.stubGlobal('navigator', state === 'missing' ? {} : { clipboard: { writeText } });
  const onToast = vi.fn();
  const report = { runId: 'sample', lang: 'en' as const, markdown: '# Sample report' };
  const { container } = await mount(createElement(BattleReportModal, { report, onToast, locale: 'en', onClose: vi.fn() }), {
    setup: ({ win }) => { Object.assign(win, { setTimeout, clearTimeout }); },
  });
  await act(async () => { (button(container, MESSAGES.en.inspector.reportCopy).onClick as () => void)(); });
  if (state === 'available') {
    expect(writeText).toHaveBeenCalledWith(report.markdown);
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.toasts.reportCopied, 'ok');
  } else {
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.guided.pasteRfc.draftActions.clipboardUnavailable, 'err');
    expect(container.textContent).toContain(report.markdown);
    expect(container.textContent).not.toContain(MESSAGES.en.inspector.copiedInline);
  }
});
