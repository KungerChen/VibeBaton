import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type PtyQuotaProbeSettings, type RegressionSettings } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { RegressionSetting } from './RegressionSetting';

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

const PTY_DEFAULTS: PtyQuotaProbeSettings = { enabled: false, auto_probe: false, interval_minutes: 15 };

async function mount(settings: RegressionSettings, failSave = false, locale: Locale = 'en',
  pty: PtyQuotaProbeSettings = PTY_DEFAULTS) {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc, HTMLIFrameElement: class {}, localStorage: { getItem: () => locale },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const ptyPuts: Partial<PtyQuotaProbeSettings>[] = [];
  const client = new BatonApiClient('', (async (url: string, init?: RequestInit) => {
    if (url === '/api/studio-settings/pty-quota') {
      if (init?.method === 'PUT') {
        const patch = JSON.parse(String(init.body)) as Partial<PtyQuotaProbeSettings>;
        ptyPuts.push(patch);
        pty = { ...pty, ...patch };
      }
      return Response.json(pty);
    }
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
  return { toggle, save, click, onToast, container, ptyPuts };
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
  expect(collectElements(container, (el) => el.getAttribute('role') === 'switch'
    && el.getAttribute('aria-label') === copy.label)).toHaveLength(1);
  expect(toggle.getAttribute('aria-label')).toBe(copy.label);
  const helpId = toggle.getAttribute('aria-describedby');
  const help = collectElements(container, (el) => el.getAttribute('id') === helpId)[0];
  expect(help?.textContent).toBe(`${copy.windows} ${copy.next}`);
  expect(container.textContent).toContain(copy.protections);
  expect(container.textContent).toContain('Startup checks passed');
});

const ptySwitch = (container: TestElement, key: string) =>
  collectElements(container, (el) => el.getAttribute('data-pty-quota') === key)[0];
const intervalInput = (container: TestElement) =>
  collectElements(container, (el) => el.tagName.toLowerCase() === 'input')[0];
const press = (el: TestElement) => act(async () => {
  el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
});

test.each(['en', 'zh'] as const)('PTY probe master switch is off by default and hides its sub-options in %s', async (locale) => {
  const copy = MESSAGES[locale].settings.ptyQuota;
  const { container } = await mount(windows, false, locale);
  const master = ptySwitch(container, 'enabled');
  expect(master.getAttribute('aria-checked')).toBe('false');
  expect(container.textContent).toContain(copy.label);
  expect(ptySwitch(container, 'auto')).toBeUndefined();
  expect(container.textContent).not.toContain(copy.interval);
  expect(MESSAGES.zh.settings.ptyQuota).toMatchObject({ label: '启动 CLI 终端额度探测', auto: '自动探测', interval: '探测间隔', minutes: '分钟' });
});

test('turning the PTY probe on reveals auto probe (off) and a 15 minute interval on one line', async () => {
  const { container, ptyPuts } = await mount(windows);
  await press(ptySwitch(container, 'enabled'));
  expect(ptyPuts).toEqual([{ enabled: true }]);
  expect(ptySwitch(container, 'enabled').getAttribute('aria-checked')).toBe('true');
  expect(ptySwitch(container, 'auto').getAttribute('aria-checked')).toBe('false');
  const input = intervalInput(container);
  expect(propsOf(input).value).toBe('15');
  expect(input.getAttribute('min')).toBe('1');
  expect(input.getAttribute('max')).toBe('1440');
  const wrap = ptySwitch(container, 'interval');
  expect(wrap.className.split(' ')).toEqual(expect.arrayContaining(['flex-nowrap', 'whitespace-nowrap']));
  expect(wrap.textContent).toContain('min');
  expect(collectElements(container, (el) => el.tagName.toLowerCase() === 'a')).toHaveLength(0);
  expect(collectElements(container, (el) => /underline/.test(el.className ?? ''))).toHaveLength(0);
  await press(ptySwitch(container, 'auto'));
  expect(ptyPuts.at(-1)).toEqual({ auto_probe: true });
  expect(ptySwitch(container, 'auto').getAttribute('aria-checked')).toBe('true');
});

test('the interval waits for Save and an out-of-range value cannot be saved', async () => {
  const copy = MESSAGES.en.settings.ptyQuota;
  const { container, ptyPuts } = await mount(windows, false, 'en', { enabled: true, auto_probe: false, interval_minutes: 15 });
  const type = (value: string) => act(async () => {
    (propsOf(intervalInput(container)).onChange as (event: unknown) => void)({ target: { value } });
  });
  const submit = () => act(async () => {
    (propsOf(ptySwitch(container, 'interval')).onSubmit as (event: object) => void)({ preventDefault() {} });
  });
  expect(ptySwitch(container, 'save')).toBeUndefined();
  for (const bad of ['0', '5000', '', '2.5']) {
    await type(bad);
    expect(intervalInput(container).getAttribute('aria-invalid')).toBe('true');
    expect(container.textContent).toContain(copy.invalid);
    expect(ptySwitch(container, 'save').hasAttribute('disabled')).toBe(true);
    await submit();
  }
  expect(ptyPuts).toEqual([]);
  await type('120');
  // A switch saves alone and keeps what is being typed.
  await press(ptySwitch(container, 'auto'));
  expect(ptyPuts).toEqual([{ auto_probe: true }]);
  expect(propsOf(intervalInput(container)).value).toBe('120');
  await submit();
  expect(ptyPuts.at(-1)).toEqual({ interval_minutes: 120 });
  expect(ptySwitch(container, 'save')).toBeUndefined();
});
