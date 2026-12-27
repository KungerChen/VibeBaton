import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import * as glossaryModule from '../../data/glossary';
import {
  GLOSSARY_CATEGORIES,
  loadGlossary,
  resetGlossaryCacheForTest,
  type GlossaryCategory,
  type GlossaryEntry,
} from '../../data/glossary';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { filterGlossary, GlossaryDrawer, nextRelated } from './GlossaryDrawer';

const GLOSSARY = await loadGlossary();
const GLOSSARY_BY_ID: Readonly<Record<string, GlossaryEntry | undefined>> = Object.fromEntries(
  GLOSSARY.map((entry) => [entry.id, entry]),
);
const GLOSSARY_BY_CATEGORY = Object.fromEntries(
  GLOSSARY_CATEGORIES.map((category) => [
    category,
    GLOSSARY.filter((entry) => entry.category === category),
  ]),
) as Record<GlossaryCategory, GlossaryEntry[]>;
const LOCALES = ['en', 'zh'] as const;

let root: Root | undefined;

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('filterGlossary', () => {
  test('returns the whole glossary for an empty query in either locale', () => {
    for (const locale of LOCALES) {
      expect(filterGlossary(GLOSSARY, '', 'all', locale)).toEqual([...GLOSSARY]);
      expect(filterGlossary(GLOSSARY, '   ', 'all', locale)).toEqual([...GLOSSARY]);
    }
  });

  test('keeps matching terms first and drops entries without a match', () => {
    const matches = filterGlossary(GLOSSARY, 'repository', 'all', 'en');
    expect(matches[0]?.id).toBe('repository');
    expect(matches.length).toBeGreaterThan(0);
    expect(matches.length).toBeLessThan(GLOSSARY.length);
    expect(filterGlossary(GLOSSARY, 'zzz-no-such-term', 'all', 'en')).toEqual([]);
  });

  test('searches the one-liners of the active locale only', () => {
    expect(filterGlossary(GLOSSARY, '时光机', 'all', 'zh').map(({ id }) => id)).toContain('repository');
    expect(filterGlossary(GLOSSARY, '时光机', 'all', 'en')).toEqual([]);
  });

  test('restricts the results to every category in both locales', () => {
    for (const locale of LOCALES) {
      for (const category of GLOSSARY_CATEGORIES) {
        const matches = filterGlossary(GLOSSARY, '', category, locale);
        expect(matches).toEqual([...GLOSSARY_BY_CATEGORY[category]]);
        expect(matches.every((entry) => entry.category === category)).toBe(true);
      }
    }
  });

  test('combines the query and category filters', () => {
    const target = GLOSSARY_BY_CATEGORY.git[0];
    for (const locale of LOCALES) {
      const matches = filterGlossary(GLOSSARY, target.term, 'git', locale);
      expect(matches.some(({ id }) => id === target.id)).toBe(true);
      expect(matches.every(({ category }) => category === 'git')).toBe(true);
    }
  });
});

describe('GlossaryDrawer', () => {
  test('lists the terms only while it is open', () => {
    const draw = (open: boolean) => renderToStaticMarkup(createElement(GlossaryDrawer, { open, locale: 'en', onClose: () => {} }));
    const results = (html: string) => html.match(/class="glossary-drawer__result"/g)?.length ?? 0;
    expect(results(draw(false))).toBe(0);
    expect(results(draw(true))).toBe(GLOSSARY.length);
  });

  test('shows the loading message before the glossary text is loaded', () => {
    resetGlossaryCacheForTest();
    for (const locale of LOCALES) {
      const html = renderToStaticMarkup(createElement(GlossaryDrawer, { open: true, locale, onClose: () => {} }));
      expect(html).toContain(MESSAGES[locale].glossary.loading);
      expect(html).not.toContain('glossary-drawer__result"');
    }
  });

  test('shows the failure message and loads the glossary again from the retry button', async () => {
    resetGlossaryCacheForTest();
    const load = vi.spyOn(glossaryModule, 'loadGlossary').mockRejectedValueOnce(new Error('offline'));

    const { doc, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    root = mounted as unknown as Root;

    const view = (open: boolean) => createElement(GlossaryDrawer, { open, locale: 'en', onClose: () => {} });
    await act(async () => {
      root!.render(view(true));
    });

    expect(load).toHaveBeenCalledOnce();
    expect(doc.body.textContent).toContain(MESSAGES.en.glossary.loadFailed);
    const retry = collectElements(doc.body, (el) =>
      el.tagName === 'BUTTON' && el.textContent.trim() === MESSAGES.en.glossary.retry,
    )[0];
    expect(retry).toBeDefined();

    await act(async () => {
      retry!.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    });
    await act(async () => {
      await load.mock.results[1].value;
    });
    expect(load).toHaveBeenCalledTimes(2);
    expect(doc.body.textContent).not.toContain(MESSAGES.en.glossary.loading);
    expect(doc.body.textContent).toContain(GLOSSARY[0].term);
    expect(collectElements(doc.body, (el) =>
      (el.attributes.class ?? '').split(/\s+/).includes('glossary-drawer__result'),
    )).toHaveLength(GLOSSARY.length);

    await act(async () => {
      root!.render(view(false));
    });
    await act(async () => {
      root!.render(view(true));
    });
    expect(load).toHaveBeenCalledTimes(2);
    expect(doc.body.textContent).not.toContain(MESSAGES.en.glossary.loading);
    expect(doc.body.textContent).toContain(GLOSSARY[0].term);
  });

  test('Escape in a non-empty search box clears the query without closing the drawer, and a second Escape closes it', async () => {
    const onClose = vi.fn();
    const { doc, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    root = mounted as unknown as Root;

    await act(async () => {
      root!.render(createElement(GlossaryDrawer, { open: true, locale: 'en', onClose }));
    });
    const dialog = collectElements(doc.body, (el) => el.tagName === 'DIALOG')[0];
    const search = collectElements(doc.body, (el) =>
      el.tagName === 'INPUT' && (el as unknown as HTMLInputElement).type === 'search',
    )[0];
    expect(dialog).toBeDefined();
    expect(search).toBeDefined();

    await act(async () => {
      (propsOf(search!).onChange as (event: { currentTarget: { value: string } }) => void)({
        currentTarget: { value: 'repository' },
      });
    });
    expect(search!.value).toBe('repository');

    const onKeyDown = propsOf(dialog!).onKeyDown as (event: {
      key: string;
      target: unknown;
      preventDefault: () => void;
      stopPropagation: () => void;
      nativeEvent: Event;
    }) => void;

    const firstPrevent = vi.fn();
    const firstStop = vi.fn();
    const firstNative = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await act(async () => {
      onKeyDown({
        key: 'Escape',
        target: search,
        preventDefault: firstPrevent,
        stopPropagation: firstStop,
        nativeEvent: firstNative,
      });
    });
    expect(firstPrevent).toHaveBeenCalledOnce();
    expect(firstStop).toHaveBeenCalledOnce();
    expect(search!.value).toBe('');
    expect(onClose).not.toHaveBeenCalled();

    const secondNative = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await act(async () => {
      onKeyDown({
        key: 'Escape',
        target: search,
        preventDefault: vi.fn(),
        stopPropagation: vi.fn(),
        nativeEvent: secondNative,
      });
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('nextRelated', () => {
  test('returns the first related entry that exists, without repeating the current term', () => {
    for (const entry of GLOSSARY) {
      const expected = entry.related.find((relatedId) => GLOSSARY_BY_ID[relatedId]) ?? null;
      expect(nextRelated(GLOSSARY, entry.id)).toBe(expected);
      expect(nextRelated(GLOSSARY, entry.id)).not.toBe(entry.id);
    }
  });

  test('resolves a related chip target to a renderable term', () => {
    const next = nextRelated(GLOSSARY, 'rfc');
    expect(next).not.toBeNull();
    const target = GLOSSARY_BY_ID[next as string];
    expect(target).toBeDefined();
    expect(target?.term).not.toBe('');
    expect(GLOSSARY_BY_ID.rfc?.related).toContain(next);
  });

  test('returns null for ids that are not in the glossary', () => {
    expect(nextRelated(GLOSSARY, 'no-such-term')).toBeNull();
    expect(nextRelated(GLOSSARY, '')).toBeNull();
  });
});
