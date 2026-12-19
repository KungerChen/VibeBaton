import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type RegressionSettings } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { collectElements, TestDocument } from '../../testSupport/reactDom';
import { RegressionSetting } from './RegressionSetting';

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mount(settings: RegressionSettings, failSave = false) {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc, HTMLIFrameElement: class {}, localStorage: { getItem: () => 'en' },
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
  const { toggle, save, click } = await mount({ platform: 'linux', enabled: true, can_disable: false });
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  expect(toggle.getAttribute('disabled')).not.toBeNull();
  await click();
  expect(save).not.toHaveBeenCalled();
});
