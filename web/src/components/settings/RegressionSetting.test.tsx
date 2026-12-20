import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type RegressionSettings } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, TestDocument } from '../../testSupport/reactDom';
import { RegressionSetting } from './RegressionSetting';

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mount(settings: RegressionSettings, failSave = false, locale: Locale = 'en') {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc, HTMLIFrameElement: class {}, localStorage: { getItem: () => locale },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const client = new BatonApiClient('', (async (url: string, init?: RequestInit) => {
    expect(url).toBe('/api/studio-settings/regression');
    if (init?.method === 'PUT') {
      if (failSave) return Response.json({ error: 'write failed' }, { status: 500 });
      settings = { ...settings, ...JSON.parse(String(init.body)) };
    }
    return Response.json(settings);
  }) as typeof fetch);
  client.mode = 'local';
  const save = vi.spyOn(client, 'setRegressionAcceleration');
  const onToast = vi.fn();
  const mounted = createRoot(container as unknown as HTMLElement);
  root = mounted;
  await act(async () => {
    mounted.render(<I18nProvider><RegressionSetting client={client} onToast={onToast} /></I18nProvider>);
  });
  const toggle = collectElements(container, (el) => el.getAttribute('role') === 'switch')[0];
  const click = () => act(async () => {
    toggle.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  return { toggle, save, click, onToast, container };
}

const windows = { platform: 'windows', enabled: true, can_disable: true } as const;
const runtime = { revision: 'f9e38cc2', fingerprint: '1cf98ba67033', protections: ['plan', 'dispatch', 'discovery', 'receipt'] };

test('the startup check stays verified when acceleration is switched off', async () => {
  const { container, click } = await mount({ ...windows, runtime });
  expect(container.textContent).toContain(runtime.revision);
  expect(container.textContent).toContain(runtime.fingerprint);
  expect(container.textContent).toContain('Planning, dispatch, test discovery and receipt verification');
  await click();
  expect(container.textContent).toContain('Startup checks passed');
});

test.each([undefined, { ...runtime, fingerprint: '' }, { ...runtime, protections: ['plan', 'dispatch', 'discovery', 'plan'] }])(
  'missing or incomplete checks never claim success (%#)', async (result) => {
    const { container } = await mount({ ...windows, runtime: result });
    expect(container.textContent).toContain('Unverified');
    expect(container.textContent).not.toContain('Startup checks passed');
  });

test('Windows can disable and re-enable the device preference', async () => {
  const { toggle, click, save } = await mount(windows);
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  await click();
  expect(save).toHaveBeenCalledWith(false);
  expect(toggle.getAttribute('aria-checked')).toBe('false');
  await click();
  expect(save).toHaveBeenLastCalledWith(true);
  expect(toggle.getAttribute('aria-checked')).toBe('true');
});

test('an unsuccessful write keeps the last saved value visible', async () => {
  const { toggle, click, onToast } = await mount(windows, true);
  await click();
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  expect(onToast).toHaveBeenCalledWith(expect.any(String), 'err');
});

test('Linux is enabled and read-only', async () => {
  const { toggle, save, click, container } = await mount({ platform: 'linux', enabled: true, can_disable: false });
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  expect(toggle.getAttribute('disabled')).not.toBeNull();
  expect(container.textContent).toContain(MESSAGES.en.settings.regression.linux);
  await click();
  expect(save).not.toHaveBeenCalled();
});

test.each(['en', 'zh'] as const)('explains full and targeted commands, platforms and next-run timing in %s', async (locale) => {
  const copy = MESSAGES[locale].settings.regression;
  const { container } = await mount(windows, false, locale);
  expect(container.textContent).toContain(copy.windows);
  expect(container.textContent).toContain(copy.next);
  const description = `${copy.windows} ${copy.next}`;
  const expected = locale === 'en' ? [
    /full and targeted/i, /Windows-required.*Linux-skipped supplemental/i,
    /WSL2 preflight is unavailable.*reason.*before testing/i, /Commands stay unchanged/i,
    /actual test platform.*fallback reason/i, /already in progress are not switched/i,
  ] : [
    /全量和定向/, /Windows 必须项.*Linux 跳过项的补测/, /WSL2 预检不可用时.*测试前说明原因/,
    /命令保持不变/, /实际测试平台.*回退原因/, /正在运行的测试不会被切换/,
  ];
  for (const pattern of expected) expect(description).toMatch(pattern);
  expect(copy.linux).toMatch(locale === 'en' ? /cannot be turned off/i : /无法关闭/);
});

test.each(['en', 'zh'] as const)('off state names full and targeted Windows runs in %s', async (locale) => {
  const copy = MESSAGES[locale].settings.regression;
  const { toggle, container } = await mount({ ...windows, enabled: false }, false, locale);
  expect(toggle.getAttribute('aria-checked')).toBe('false');
  expect(container.textContent).toContain(copy.off);
  expect(container.textContent).toContain(copy.next);
  expect(container.textContent).not.toContain(copy.windows);
  expect(copy.off).toMatch(locale === 'en' ? /full and targeted/i : /全量和定向/);
});

test('keeps one accessible switch wired to its description and all four protections', async () => {
  const copy = MESSAGES.en.settings.regression;
  const { container, toggle } = await mount({ ...windows, runtime });
  expect(collectElements(container, (el) => el.getAttribute('role') === 'switch')).toHaveLength(1);
  expect(toggle.getAttribute('aria-label')).toBe(copy.label);
  const helpId = toggle.getAttribute('aria-describedby');
  const help = collectElements(container, (el) => el.getAttribute('id') === helpId)[0];
  expect(help?.textContent).toBe(`${copy.windows} ${copy.next}`);
  expect(container.textContent).toContain(copy.protections);
  expect(container.textContent).toContain('Startup checks passed');
});
