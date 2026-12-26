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

test.each(['close', 'back', 'hide'])('cancel a language reload via %s without blocking later requests', async (action) => {
  let state!: ReturnType<typeof useBattleReport>;
  let finish!: (value: string) => void;
  const client = { getRunReport: vi.fn().mockResolvedValueOnce('English')
    .mockReturnValueOnce(new Promise<string>(resolve => { finish = resolve; })).mockResolvedValue('New') };
  const onToast = vi.fn();
  function Probe({ lang, visible }: { lang: 'en' | 'zh'; visible?: boolean }) {
    state = useBattleReport(client, lang, onToast, visible);
    return null;
  }
  const { render } = await mount(createElement(Probe, { lang: 'en' }));
  await act(async () => state.show('sample'));
  await render(createElement(Probe, { lang: 'zh' }));
  expect(state.loading).toBe(true);
  if (action === 'close') await act(async () => state.close());
  else await render(createElement(Probe, { lang: action === 'back' ? 'en' : 'zh', visible: action !== 'hide' }));
  expect(state.loading).toBe(false);
  await act(async () => finish('Old'));
  expect(state.loading).toBe(false);
  expect(state.report?.markdown).toBe(action === 'close' ? undefined : 'English');
  if (action === 'hide') await render(createElement(Probe, { lang: 'zh' }));
  else await act(async () => state.show('sample'));
  expect(state.report?.markdown).toBe('New');
});

test.each(['success', 'failure', 'late failure'])('switch locale without waiting for the first report (%s)', async result => {
  let state!: ReturnType<typeof useBattleReport>;
  let finish!: () => void;
  let current!: (text: string) => void;
  const getRunReport = vi.fn().mockReturnValueOnce(new Promise<string>((resolve, reject) => {
    finish = () => result === 'success' ? resolve('English') : reject(Error('obsolete'));
  })).mockReturnValueOnce(new Promise<string>(resolve => { current = resolve; }));
  const onToast = vi.fn();
  function Probe({ lang }: { lang: 'en' | 'zh' }) {
    state = useBattleReport({ getRunReport }, lang, (...args) => onToast(...args));
    return null;
  }
  const { render } = await mount(createElement(Probe, { lang: 'en' }));
  await act(async () => { void state.show('sample'); });
  await render(createElement(Probe, { lang: 'zh' }));
  expect(state.loading).toBe(true);
  expect(getRunReport.mock.calls).toEqual([['sample', 'en'], ['sample', 'zh']]);
  if (result !== 'late failure') await act(async () => finish());
  await render(createElement(Probe, { lang: 'zh' }));
  expect(state.loading).toBe(true);
  expect(state.report).toBeNull();
  await act(async () => current('中文'));
  if (result === 'late failure') await act(async () => finish());
  expect(onToast).not.toHaveBeenCalled();
  expect(getRunReport).toHaveBeenCalledTimes(2);
  expect(state.loading).toBe(false);
  expect(state.report?.markdown).toBe('中文');
});

test('the previous report cannot be copied during a language change, and a failed reload can be retried', async () => {
  let fail!: () => void;
  const client = { getRunReport: vi.fn().mockResolvedValueOnce('English')
    .mockReturnValueOnce(new Promise<string>((_, reject) => { fail = () => reject(Error('offline')); })).mockResolvedValue('中文') };
  const onToast = vi.fn();
  let state!: ReturnType<typeof useBattleReport>;
  function Probe({ locale }: { locale: 'en' | 'zh' }) {
    state = useBattleReport(client, locale, onToast);
    return state.report && createElement(BattleReportModal, { report: state.report, locale, onToast, onClose: state.close });
  }
  const { container, render } = await mount(createElement(Probe, { locale: 'en' }));
  await act(async () => state.show('sample'));
  await render(createElement(Probe, { locale: 'zh' }));
  expect(container.textContent).toContain(MESSAGES.zh.guided.signOff.battleReportLoading);
  expect(container.textContent).not.toContain('English');
  expect(container.textContent).not.toContain(MESSAGES.zh.inspector.reportCopy);
  await act(async () => fail());
  expect(onToast).toHaveBeenCalledWith('offline', 'err');
  expect(state.report).toBeNull();
  await act(async () => state.show('sample'));
  expect(container.textContent).toContain('中文');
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

test.each(['success', 'failure', 'already copied'])('changing report language resets old copy feedback (%s)', async (result) => {
  let finish!: () => void;
  const writeText = () => new Promise<void>((resolve, reject) => {
    finish = () => result === 'failure' ? reject(new Error('Denied')) : resolve();
  });
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  const onToast = vi.fn();
  const modal = (lang: 'en' | 'zh') => createElement(BattleReportModal, {
    report: { runId: 'sample', lang, markdown: '# ' + lang }, locale: lang, onToast, onClose: vi.fn(),
  });
  const { container, render } = await mount(modal('en'), {
    setup: ({ win }) => { Object.assign(win, { setTimeout, clearTimeout }); },
  });
  const click = (label: string) => act(async () => { (button(container, label).onClick as () => void)(); });
  if (result === 'already copied') await click(MESSAGES.en.inspector.reportRaw);
  await click(MESSAGES.en.inspector.reportCopy);
  if (result === 'already copied') await act(async () => finish());
  await render(modal('zh'));
  if (result !== 'already copied') await act(async () => finish());
  expect(onToast).toHaveBeenCalledTimes(result === 'already copied' ? 1 : 0);
  expect(container.textContent).not.toContain(MESSAGES.zh.inspector.copiedInline);
  expect(container.textContent.includes('# zh')).toBe(result === 'already copied');
});
