import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { CliDriver, CliScanEntry, CliScanStatus, ModelCatalogEntry } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement, type TestNode } from '../../testSupport/reactDom';
import type { CredentialStatus } from '../../types/graph';
import { GuidedDriverRow } from '../guided/GuidedSetupStep';
import { SETTINGS_COPY } from './copy';
import { ProviderTools, type ProviderToolsProps } from './ProviderTools';

function driver(id: string, name: string, providerIds: string[] = [id], envKeys: string[] = []): CliDriver {
  return {
    id, name, tier: 'official', binary: id, summary_en: '', summary_zh: '', prereq: [],
    install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [],
    provider_ids: providerIds, env_keys: envKeys, auth_check_cmd: null,
  };
}

function entry(id: string, status: CliScanStatus, authVerified?: boolean): CliScanEntry {
  return {
    id, status, binary_path: null, version: null, prereq_missing: [], reason_en: '', reason_zh: '',
    ...(authVerified === undefined ? {} : { auth_verified: authVerified }),
  };
}

function catalogModel(id: string, providers: string[], rank: number, extra: Partial<ModelCatalogEntry> = {}): ModelCatalogEntry {
  return { id, label: id, family: 'x', providers, status: 'latest', cost_tier: 'standard', rank,
    efforts: ['low', 'medium', 'high'], default_effort: 'high', ...extra };
}

function card(html: string, id: string): string {
  const start = html.indexOf(`data-provider-card="${id}"`);
  expect(start).toBeGreaterThanOrEqual(0);
  const end = html.indexOf('data-provider-card="', start + 1);
  return html.slice(start, end < 0 ? undefined : end);
}

function render(locale: Locale, rows: { driver: CliDriver; entry: CliScanEntry }[], extra: Partial<ProviderToolsProps> = {}): string {
  return renderToStaticMarkup(createElement(ProviderTools, {
    locale, showDrivers: true, readyCount: rows.filter((row) => row.entry.status === 'ready').length,
    total: rows.length, isBusy: false, scanning: false,
    onScan: () => {}, onCollapse: () => {}, providersOnly: true, driverFilter: 'all', setDriverFilter: () => {},
    envKeys: [], present: null, ...extra,
    children: rows.map(({ driver: row, entry: scan }) => createElement(GuidedDriverRow, {
      key: row.id, locale, driver: row, entry: scan, busy: false, login: null, onInstall: () => {}, onLogin: () => {},
    })),
  }));
}

function byAttr(root: TestNode, attr: string, value: string): TestElement {
  const found = collectElements(root, (el) => el.getAttribute(attr) === value)[0];
  expect(found, `Missing ${attr}=${value}`).toBeDefined();
  return found;
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountProviderTools(extra: Partial<ProviderToolsProps>) {
  const { doc, container } = await mount(
    createElement(I18nProvider, null, createElement(ProviderTools, {
      locale: 'en', showDrivers: true, readyCount: 0, total: 0, isBusy: false, scanning: false,
      onScan: () => {}, onCollapse: () => {}, providersOnly: true, driverFilter: 'all', setDriverFilter: () => {},
      envKeys: [], present: null, children: null, ...extra,
    })),
    { locale: 'en' },
  );
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  return { doc, container };
}

describe('ProviderTools login verification badge', () => {
  test('marks ready tools whose sign-in was not verified, including older scans without the field', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready') },
      { driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true) },
      { driver: driver('gemini', 'Gemini CLI'), entry: entry('gemini', 'ready', false) },
      { driver: driver('dsh', 'DeepSeek Harness'), entry: entry('dsh', 'installed_unauthenticated', false) },
    ], { providersOnly: false });
    const label = MESSAGES.en.guided.setup.loginUnverified;
    expect(html.match(new RegExp(label, 'g'))).toHaveLength(2);
    expect(html).toContain(`Claude Code: ${label}`);
    expect(html).toContain(`Gemini CLI: ${label}`);
    expect(html).not.toContain(`Codex: ${label}`);
    expect(html).not.toContain(`DeepSeek Harness: ${label}`);
    expect(html).toContain('data-state="unknown"');
  });

  test('uses the Chinese badge copy', () => {
    const html = render('zh', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready') },
    ], { providersOnly: false });
    expect(html).toContain(`Claude Code：${MESSAGES.zh.guided.setup.loginUnverified}`);
    expect(html).not.toContain(MESSAGES.en.guided.setup.loginUnverified);
  });

  test('a ready tool that still needs a key gets no unverified-login badge; an empty key list changes nothing', () => {
    const html = render('en', [
      { driver: driver('dsh', 'DeepSeek Harness'), entry: { ...entry('dsh', 'ready'), keys_needed: ['DEEPSEEK_API_KEY'] } },
      { driver: driver('claude', 'Claude Code'), entry: { ...entry('claude', 'ready'), keys_needed: [] } },
    ], { providersOnly: false });
    const label = MESSAGES.en.guided.setup.loginUnverified;
    expect(html).not.toContain(`DeepSeek Harness: ${label}`);
    expect(html).toContain(`Claude Code: ${label}`);
    expect(html).toContain(MESSAGES.en.guided.setup.keysMissing);
  });

  test('shows no badge when every ready tool is verified', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready', true) },
      { driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true) },
    ]);
    expect(html).not.toContain(MESSAGES.en.guided.setup.loginUnverified);
    expect(html).not.toContain('role="status"');
  });

  test('renders optional check latest models button without adding a status region', () => {
    const html = renderToStaticMarkup(createElement(ProviderTools, {
      locale: 'en', showDrivers: true, readyCount: 1, total: 1, isBusy: false, scanning: false,
      onScan: () => {}, onSyncModels: () => {}, syncingModels: false, onCollapse: () => {},
      providersOnly: true, driverFilter: 'all', setDriverFilter: () => {}, envKeys: [], present: null,
      children: createElement(GuidedDriverRow, {
        locale: 'en', driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true),
        busy: false, login: null, onInstall: () => {}, onLogin: () => {},
      }),
    }));
    expect(html).toContain(MESSAGES.en.guided.setup.syncModels);
    expect(html).not.toContain('role="status"');
  });
});

describe('ProviderTools card status', () => {
  const copy = MESSAGES.en.settings.providerCards;
  const statusOf = (html: string, id: string) => card(html, id).match(/data-provider-status="(\w+)">.*?<\/svg>([^<]*)</)?.slice(1);

  test('each card leads with one status and says what is missing; the rest waits in the details', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code', ['claude_sub']), entry: entry('claude', 'ready', true) },
      { driver: driver('codex', 'Codex', ['codex_sub']), entry: entry('codex', 'ready') },
      { driver: driver('gemini', 'Gemini CLI', ['gemini_sub']), entry: entry('gemini', 'installed_unauthenticated') },
      { driver: driver('qwen', 'Qwen'), entry: entry('qwen', 'missing') },
      { driver: driver('dsh', 'DeepSeek Harness', ['dsh_deepseek'], ['DEEPSEEK_API_KEY']),
        entry: { ...entry('dsh', 'ready'), keys_needed: ['DEEPSEEK_API_KEY'] } },
    ], { doctorRole: vi.fn(), doctorProviders: ['codex_sub'] });
    expect(statusOf(html, 'claude')).toEqual(['ok', copy.statusUsable]);
    expect(statusOf(html, 'codex')).toEqual(['unknown', copy.statusUnverified]);
    expect(card(html, 'codex')).toContain(copy.hintUnverified);
    expect(statusOf(html, 'gemini')).toEqual(['todo', copy.statusNeedsLogin]);
    expect(statusOf(html, 'qwen')).toEqual(['todo', copy.statusMissing]);
    expect(statusOf(html, 'dsh')).toEqual(['todo', copy.statusKeyMissing]);
    expect(html).not.toContain(MESSAGES.en.guided.setup.loginUnverified);
    for (const id of ['claude', 'codex', 'gemini', 'qwen', 'dsh']) {
      const html_ = card(html, id);
      expect(html_.indexOf('data-provider-readiness')).toBeGreaterThan(html_.indexOf('<details'));
    }
    // A missing key is the next step, so its row stays outside the details.
    const dsh = card(html, 'dsh');
    expect(dsh.indexOf('data-provider-key="DEEPSEEK_API_KEY"')).toBeLessThan(dsh.indexOf('<details'));
  });

  test('an API key makes a missing tool usable only when its HTTP provider is configured', () => {
    const rows = [{ driver: driver('codex', 'Codex', ['codex_sub'], ['OPENAI_API_KEY']), entry: entry('codex', 'missing') }];
    const present = ['OPENAI_API_KEY'];
    expect(statusOf(render('en', rows, { present }), 'codex')).toEqual(['todo', copy.statusMissing]);
    expect(statusOf(render('en', rows, { present, configuredProviders: ['openai_http'] }), 'codex'))
      .toEqual(['ok', copy.statusViaApi]);
  });

  test('a check updates the same status instead of adding another', async () => {
    const doctorRole = vi.fn().mockResolvedValueOnce({ ok: false }).mockResolvedValueOnce({ ok: true });
    const { container } = await mountProviderTools({
      readyCount: 1, total: 1, doctorProviders: ['codex_sub'], doctorRole,
      children: createElement(GuidedDriverRow, {
        locale: 'en', driver: driver('codex', 'Codex', ['codex_sub']), entry: entry('codex', 'ready'),
        busy: false, login: null, onInstall: () => {}, onLogin: () => {},
      }),
    });
    const statuses = () => collectElements(container, (el) => el.hasAttribute('data-provider-status')).map((el) => el.textContent);
    const check = () => act(async () => {
      (propsOf(byAttr(container, 'data-provider-doctor', 'codex_sub')).onClick as () => void)();
    });
    expect(statuses()).toEqual([copy.statusUnverified]);
    await check();
    expect(statuses()).toEqual([copy.statusFailed]);
    expect(container.textContent).toContain(copy.hintFailed);
    await check();
    expect(statuses()).toEqual([copy.statusUsable]);
    expect(byAttr(container, 'data-provider-health', 'set').textContent).toBe(copy.healthVerified);
  });
});

describe('ProviderTools provider cards', () => {
  test('shows isolated CLI/HTTP readiness, health and settings-pill states', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code', ['claude_sub']), entry: entry('claude', 'ready', true) },
      { driver: driver('codex', 'Codex', ['codex_sub']), entry: entry('codex', 'ready', false) },
      { driver: driver('qwen', 'Qwen'), entry: entry('qwen', 'missing') },
    ], {
      present: ['ANTHROPIC_API_KEY'],
      configuredProviders: ['anthropic_http', 'openai_http'],
    });
    const copy = MESSAGES.en.settings.providerCards;
    const claude = card(html, 'claude');
    expect(claude).toContain('data-provider-ready="true"');
    expect(claude).toContain(`data-provider-readiness="cli" data-state="set">${copy.cliReady}<`);
    expect(claude).toContain(`data-provider-readiness="http" data-state="set">${copy.httpReady}<`);
    expect(claude).toContain(`data-provider-health="set" data-state="set">${copy.healthVerified}<`);
    expect(claude).toContain(`data-provider-key="ANTHROPIC_API_KEY" data-state="set">${MESSAGES.en.settings.set}<`);
    const codex = card(html, 'codex');
    expect(codex).toContain(`data-provider-readiness="http" data-state="unset">${copy.httpUnset}<`);
    expect(codex).toContain(`data-provider-health="unknown" data-state="unknown">${copy.healthUnchecked}<`);
    const qwen = card(html, 'qwen');
    expect(qwen).toContain(`data-provider-readiness="cli" data-state="unset">${copy.cliNeedsSetup}<`);
    expect(qwen).toContain(`data-provider-health="unset" data-state="unset">${copy.healthOffline}<`);
    expect(html).not.toMatch(/<span(?![^>]*class="settings-pill")[^>]*data-(?:provider-(?:readiness|health|key)|channel-(?:models|window))=/);
    expect(html).not.toContain('data-primary="true"');
  });

  test('isolates per-channel model counts and context windows, falling back to context_window', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code', ['claude_sub']), entry: entry('claude', 'ready', true) },
      { driver: driver('gemini', 'Gemini CLI', ['gemini_sub']), entry: entry('gemini', 'missing') },
    ], {
      configuredProviders: ['gemini_http'],
      catalogModels: [
        catalogModel('shared-model', ['claude_sub', 'anthropic_http'], 1, {
          context_window: 128_000, provider_context_windows: { claude_sub: 200_000, anthropic_http: 1_000_000 },
        }),
        catalogModel('fallback-model', ['claude_sub'], 2, { context_window: 400_000 }),
      ],
    });
    const claude = card(html, 'claude');
    expect(claude).toContain('data-provider-channel="claude_sub" data-channel-transport="cli"');
    expect(claude).toContain('data-state="set" data-channel-models="claude_sub">2 models<');
    expect(claude).toContain('data-state="set" data-channel-window="claude_sub">Context 200K-400K<');
    expect(claude).toContain('data-provider-channel="anthropic_http" data-channel-transport="http"');
    expect(claude).toContain('data-state="set" data-channel-models="anthropic_http">1 model<');
    expect(claude).toContain('data-state="set" data-channel-window="anthropic_http">Context 1M<');
    const gemini = card(html, 'gemini');
    expect(gemini).toContain('data-state="unset" data-channel-models="gemini_sub">0 models<');
    expect(gemini).toContain('data-state="unknown" data-channel-window="gemini_sub">Window unknown<');
    expect(gemini).not.toContain('data-channel-models-trigger="gemini_sub"');
    expect(html).not.toMatch(/<span(?![^>]*class="settings-pill")[^>]*data-channel-(?:models|window)=/);
  });

  test('keeps the clean providers page free of primary buttons and English copy pure', () => {
    const html = render('en', []);
    expect(html).toContain('data-provider-cards="true"');
    expect(html).not.toContain('data-provider-card=');
    expect(html).not.toContain('data-primary');
    const copy = MESSAGES.en.settings.providerCards;
    const texts = [copy.modelsCount(1), copy.modelsCount(2), copy.contextSummary('1M'), copy.modelsPopoverTitle('Claude Code')].join(' ');
    expect(texts).toMatch(/^[\x00-\x7f]*$/);
    expect(texts).not.toMatch(/opencode/i);
    expect(copy.modelsCount(1)).toBe('1 model');
  });

  test('a card takes its own keys, write-only, and a saved key shows up as a mask', async () => {
    const stored: CredentialStatus = { provider_key: 'ANTHROPIC_API_KEY', configured: true, source: 'local_file', masked: '****6655' };
    const client = {
      listCredentials: vi.fn(async () => [stored]),
      saveCredentials: vi.fn(async () => [{ ...stored, masked: '****7788' }]),
    };
    const credentials = { client, onToast: vi.fn(), onSaved: vi.fn() };
    const { container } = await mountProviderTools({
      readyCount: 1, total: 1, present: [], credentials,
      children: createElement(GuidedDriverRow, {
        locale: 'en', driver: driver('claude', 'Claude Code', ['claude_sub'], ['ANTHROPIC_API_KEY']),
        entry: entry('claude', 'ready', true), busy: false, login: null, onInstall: () => {}, onLogin: () => {},
      }),
    });
    const card = byAttr(container, 'data-provider-card', 'claude');
    expect(card.textContent).toContain('****6655');
    await act(async () => { (propsOf(byAttr(card, 'data-credential-edit', 'ANTHROPIC_API_KEY')).onClick as () => void)(); });
    const input = byAttr(card, 'data-credential-input', 'ANTHROPIC_API_KEY');
    expect(propsOf(input)).toMatchObject({ type: 'password', autoComplete: 'off', value: '' });
    await act(async () => { (propsOf(input).onChange as (event: object) => void)({ currentTarget: { value: 'sk-live-secret' } }); });
    expect(container.textContent).not.toContain('sk-live-secret');
    const form = collectElements(card, (el) => el.tagName === 'FORM')[0];
    await act(async () => { (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }); });
    expect(card.textContent).toContain('****7788');
    expect(credentials.onSaved).toHaveBeenCalled();
    // One place per key: nothing else on the page edits it.
    expect(collectElements(container, (el) => el.getAttribute('data-credential-edit') === 'ANTHROPIC_API_KEY')).toHaveLength(1);
  });

  test('keys that cannot be read say so and can be tried again', async () => {
    const client = { listCredentials: vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue([]), saveCredentials: vi.fn() };
    const { container } = await mountProviderTools({ readyCount: 0, total: 0, present: [], credentials: { client, onToast: vi.fn(), onSaved: vi.fn() }, children: null });
    expect(container.textContent).toContain(SETTINGS_COPY.en.providers.keysFailed);
    const retry = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.layout.retry)[0];
    await act(async () => { (propsOf(retry).onClick as () => void)(); });
    expect(client.listCredentials).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain(SETTINGS_COPY.en.providers.keysFailed);
  });

  test('channel models popover exposes an accessible dialog label', async () => {
    const { doc, container } = await mountProviderTools({
      readyCount: 1, total: 1,
      catalogModels: [catalogModel('claude-sonnet', ['claude_sub'], 1, { context_window: 200_000 })],
      children: createElement(GuidedDriverRow, {
        locale: 'en', driver: driver('claude', 'Claude Code', ['claude_sub']), entry: entry('claude', 'ready', true),
        busy: false, login: null, onInstall: () => {}, onLogin: () => {},
      }),
    });
    await act(async () => {
      (propsOf(byAttr(container, 'data-channel-models-trigger', 'claude_sub')).onClick as () => void)();
    });
    const popover = byAttr(doc.body, 'data-channel-models-popover', 'claude_sub');
    expect(popover.getAttribute('role')).toBe('dialog');
    expect(popover.getAttribute('aria-label')).toBe(MESSAGES.en.settings.providerCards.modelsPopoverTitle('Claude Code'));
  });

  test('counts a ready custom provider in the Connected heading even when 0 built-in providers are connected', () => {
    const html = render('en', [], {
      custom: { ready: true, card: createElement('div', { 'data-custom-card': 'true' }, 'Custom') },
    });
    expect(html).toContain(`<h3>${SETTINGS_COPY.en.providers.connected} (1)</h3>`);
  });
});
