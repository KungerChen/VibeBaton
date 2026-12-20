import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { loadGlossary } from '../../data/glossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { TestDocument, collectElements, propsOf, type TestNode } from '../../testSupport/reactDom';
import { OfflineGuide, providerReadinessLabel, searchGuideGlossary } from './OfflineGuide';
import type { AssistantProviderReadiness } from './types';

const entries = await loadGlossary();

const READINESS: AssistantProviderReadiness[] = [
  { provider_id: 'claude_sub', kind: 'cli', provider_ready: true, credential_ready: true },
  { provider_id: 'codex_sub', kind: 'cli', provider_ready: true, credential_ready: false },
  { provider_id: 'agy_sub', kind: 'cli', provider_ready: false, credential_ready: false },
  { provider_id: 'openai_http', kind: 'http', provider_ready: false, credential_ready: false },
  { provider_id: 'gemini_http', kind: 'http', provider_ready: true, credential_ready: false },
];

function markup(locale: Locale, readiness = READINESS) {
  return renderToStaticMarkup(createElement(OfflineGuide, { locale, readiness }));
}

function countByClass(container: TestNode, className: string): number {
  return collectElements(container, (element) => element.className.split(/\s+/).includes(className)).length;
}

async function mount(locale: Locale, readiness = READINESS) {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', document.defaultView);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);

  await act(async () => {
    root.render(createElement(OfflineGuide, { locale, readiness }));
  });

  const input = collectElements(container, (element) => element.tagName === 'INPUT')[0]!;
  const type = (value: string) => act(async () => {
    (propsOf(input).onChange as (event: { currentTarget: { value: string } }) => void)(
      { currentTarget: { value } },
    );
  });

  return { container, root, input, type };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('searchGuideGlossary', () => {
  test('returns the whole glossary for an empty query and nothing for a miss', () => {
    expect(searchGuideGlossary(entries, '', 'en')).toEqual([...entries]);
    expect(searchGuideGlossary(entries, '   ', 'zh')).toEqual([...entries]);
    expect(searchGuideGlossary(entries, 'no-such-term-anywhere', 'en')).toEqual([]);
  });

  test('matches terms and definitions in both languages without duplicates', () => {
    const english = searchGuideGlossary(entries, 'repository', 'en');
    expect(english[0]?.id).toBe('repository');
    expect(searchGuideGlossary(entries, 'repository', 'zh').map(({ id }) => id)).toContain('repository');

    const chinese = searchGuideGlossary(entries, '时光机', 'zh');
    expect(chinese.map(({ id }) => id)).toContain('repository');
    expect(searchGuideGlossary(entries, '时光机', 'en').map(({ id }) => id)).toContain('repository');
    expect(new Set(chinese.map(({ id }) => id)).size).toBe(chinese.length);
  });

  test('matches a Chinese alias while the interface is in English', () => {
    expect(searchGuideGlossary(entries, '里程碑', 'en').map(({ id }) => id)).toContain('milestone');
  });
});

describe('providerReadinessLabel', () => {
  test('distinguishes a missing tool, a missing sign-in, and a ready provider', () => {
    expect(providerReadinessLabel(READINESS[0], 'en')).toBe('Ready');
    expect(providerReadinessLabel(READINESS[1], 'en')).toBe('Sign-in needed');
    expect(providerReadinessLabel(READINESS[2], 'en')).toBe('Not installed');

    expect(providerReadinessLabel(READINESS[0], 'zh')).toBe('已就绪');
    expect(providerReadinessLabel(READINESS[1], 'zh')).toBe('需要登录');
    expect(providerReadinessLabel(READINESS[2], 'zh')).toBe('未安装');
  });

  test('tells HTTP providers to check the endpoint or set an API key', () => {
    expect(providerReadinessLabel(READINESS[3], 'en')).toBe('Check endpoint settings');
    expect(providerReadinessLabel(READINESS[4], 'en')).toBe('API key needed');
    expect(providerReadinessLabel(READINESS[4], 'zh')).toBe('需要设置 API 密钥');
    expect(providerReadinessLabel(READINESS[3], 'zh')).toBe('检查端点配置');
    expect(providerReadinessLabel({
      provider_id: 'openai_http',
      kind: 'http',
      provider_ready: true,
      credential_ready: true,
    }, 'en')).toBe('Ready');
  });
});

describe('OfflineGuide', () => {
  test('renders the glossary, readiness checklist, and settings entry without a chat input', () => {
    const html = markup('en');
    expect(html).toContain('Offline guide');
    expect(html).toContain('Search Studio terms');
    expect(html).toContain('Readiness checklist');
    expect(html).toContain('href="#/settings/assistant"');
    expect(html).toContain('Set up the assistant');
    expect(html).toContain('Claude Code');
    expect(html).toContain('Sign-in needed');
    expect(html).toContain('Not installed');
    expect(html).toContain('Check endpoint settings');
    expect(html).toContain('API key needed');
    expect(html).toContain('brief you would hand');
    expect(html).not.toContain('<textarea');
  });

  test('explains why it is shown and puts readiness and setup before the glossary', () => {
    const html = markup('en');
    const intro = html.indexOf('The assistant cannot answer right now.');
    const readiness = html.indexOf('Readiness checklist');
    const settings = html.indexOf('href="#/settings/assistant"');
    const glossary = html.indexOf('offline-guide__glossary');
    expect(html.indexOf('Offline guide')).toBeLessThan(intro);
    expect(intro).toBeGreaterThan(-1);
    expect(intro).toBeLessThan(readiness);
    expect(readiness).toBeLessThan(settings);
    expect(settings).toBeLessThan(glossary);
    expect(markup('zh')).toContain('助手当前不可用。');
  });

  test('uses the Chinese labels, definitions, and settings entry', () => {
    const html = markup('zh');
    expect(html).toContain('离线向导');
    expect(html).toContain('搜索 Studio 术语');
    expect(html).toContain('就绪清单');
    expect(html).toContain('配置助手');
    expect(html).toContain('已就绪');
    expect(html).toContain('需要登录');
    expect(html).toContain('未安装');
    expect(html).toContain('检查端点配置');
    expect(html).toContain('需要设置 API 密钥');
    expect(html).toContain('任务书');
    expect(html).not.toContain('<textarea');
  });

  test('filters results and shows the localized definition', async () => {
    const { container, root, type } = await mount('zh');
    try {
      await type('时光机');
      expect(container.textContent).toContain('Repository');
      expect(container.textContent).toContain('自带时光机');
      expect(container.textContent).not.toContain('没有匹配的术语');
      expect(countByClass(container, 'offline-guide__result')).toBeGreaterThan(0);
    } finally {
      act(() => root.unmount());
    }
  });

  test('reports when no term matches and renders no result rows', async () => {
    const { container, root, type } = await mount('en');
    try {
      await type('no-such-term-anywhere');
      expect(container.textContent).toContain('No matching terms');
      expect(countByClass(container, 'offline-guide__result')).toBe(0);
    } finally {
      act(() => root.unmount());
    }
  });

  test('shows the empty readiness state when the snapshot has no providers', () => {
    const html = markup('en', []);
    expect(html).toContain('No coding tool is ready');
    expect(html).not.toContain('data-ready="true"');
  });

  test('shows the loading notice and keeps the rest of the guide while the glossary is not loaded', async () => {
    vi.resetModules();
    const { OfflineGuide: FreshGuide } = await import('./OfflineGuide');
    const html = renderToStaticMarkup(createElement(FreshGuide, { locale: 'zh', readiness: READINESS }));
    expect(html).toContain(MESSAGES.zh.glossary.loading);
    expect(html).toContain('离线向导');
    expect(html).toContain('就绪清单');
    expect(html).toContain('Claude Code');
    expect(html).toContain('href="#/settings/assistant"');
    expect(html).not.toContain('offline-guide__results');
  });

  test('shows the failure notice with a working retry button and keeps the rest of the guide', async () => {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.resetModules();
    let attempts = 0;
    vi.doMock('../../data/glossary', async () => {
      const actual = await vi.importActual<typeof import('../../data/glossary')>('../../data/glossary');
      return {
        ...actual,
        loadGlossary: () => {
          attempts += 1;
          return attempts === 1 ? Promise.reject(new Error('offline')) : Promise.resolve(entries);
        },
      };
    });
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      const { OfflineGuide: FreshGuide } = await import('./OfflineGuide');
      await act(async () => {
        root.render(createElement(FreshGuide, { locale: 'en', readiness: READINESS }));
      });
      await act(async () => {});
      expect(container.textContent).toContain(MESSAGES.en.glossary.loadFailed);
      expect(container.textContent).toContain('Readiness checklist');
      expect(container.textContent).toContain('Claude Code');
      expect(countByClass(container, 'offline-guide__result')).toBe(0);
      const retry = collectElements(
        container,
        (element) => element.tagName === 'BUTTON' && element.textContent === MESSAGES.en.glossary.retry,
      )[0];
      expect(retry).toBeDefined();
      await act(async () => {
        (propsOf(retry!).onClick as () => void)();
      });
      expect(attempts).toBe(2);
      expect(container.textContent).not.toContain(MESSAGES.en.glossary.loadFailed);
      expect(container.textContent).toContain('RFC');
      expect(countByClass(container, 'offline-guide__result')).toBeGreaterThan(0);
    } finally {
      act(() => root.unmount());
      vi.doUnmock('../../data/glossary');
      vi.resetModules();
    }
  });
});
