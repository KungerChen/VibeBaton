import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import { MESSAGES, type Locale } from '../i18n/messages';
import { HeaderBar } from './HeaderBar';
import { paletteShortcutLabel } from './palette/shortcut';
import { Button } from './ui/button';
import { OverflowMenu } from './ui/OverflowMenu';
import { Tooltip } from './ui/Tooltip';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const css = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8');

vi.mock('./ui/button', () => ({
  Button: vi.fn(({ children, variant: _variant, size: _size, ...props }: ComponentProps<typeof Button>) =>
    createElement('button', props, children)),
}));
vi.mock('./ui/OverflowMenu', () => ({
  OverflowMenu: vi.fn((_props: ComponentProps<typeof OverflowMenu>) => createElement('i', { 'data-overflow-trigger': 'true' })),
}));
vi.mock('./ui/Tooltip', () => ({
  Tooltip: vi.fn(({ children }: ComponentProps<typeof Tooltip>) => children),
}));

type HeaderBarTestProps = {
  mode?: 'local' | 'demo';
  inLab?: boolean;
  replayActive?: boolean;
  inbox?: ComponentProps<typeof HeaderBar>['inbox'];
  assistant?: ComponentProps<typeof HeaderBar>['assistant'];
  onOpenLab?: () => void;
  onBackToWorkbench?: () => void;
  onOpenSettings?: () => void;
  onOpenGlossary?: () => void;
  onOpenPalette?: () => void;
  onOpenGuide?: () => void;
};

function render(locale: Locale, props: HeaderBarTestProps = {}) {
  vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
  const headerProps: ComponentProps<typeof HeaderBar> & HeaderBarTestProps = {
    mode: props.mode ?? 'local',
    graphName: 'Starter',
    ...props,
  };
  const html = renderToStaticMarkup(createElement(I18nProvider, {
    children: createElement(HeaderBar, headerProps),
  }));
  return { html };
}

function buttonProps(label: string) {
  return vi.mocked(Button).mock.calls.map(([props]) => props)
    .find((props) => (props['aria-label'] ?? props.children) === label);
}

const menuItems = () => vi.mocked(OverflowMenu).mock.lastCall![0].items;

afterEach(() => {
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe('HeaderBar route & Lab controls', () => {
  test('puts the inbox first in the workbench controls and leaves it out of Lab', () => {
    const inbox = createElement('span', { 'data-test': 'decision-inbox' }, 'Inbox');
    const { html } = render('en', { inbox, onOpenSettings: vi.fn() });
    expect(html).toContain('class="header-bar__right" data-tour-id="header-controls"><span data-test="decision-inbox">');
    expect(render('en', { inbox, inLab: true }).html).not.toContain('data-test="decision-inbox"');
  });

  test('keeps the assistant button in the top bar, in the workbench and in Lab', () => {
    const assistant = createElement('span', { 'data-test': 'assistant' });
    for (const inLab of [false, true]) expect(render('en', { assistant, inLab }).html, String(inLab)).toContain('data-test="assistant"');
  });

  test('orders glossary, term lens, palette, settings and overflow, with each trigger attribute once', () => {
    const { html } = render('en', { onOpenGlossary: vi.fn(), onOpenPalette: vi.fn(), onOpenLab: vi.fn(), onOpenSettings: vi.fn() });
    const positions = [`aria-label="${MESSAGES.en.glossary.open}"`, 'data-term-lens-toggle', 'data-palette-trigger',
      'data-settings-trigger', 'data-overflow-trigger'].map((marker) => html.indexOf(marker));
    expect(positions).not.toContain(-1);
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
    for (const name of ['data-tour-id', 'data-term-lens-toggle', 'data-palette-trigger', 'data-settings-trigger']) {
      expect(html.split(`${name}=`), name).toHaveLength(2);
    }
    expect(html).toMatch(/role="switch" aria-checked="(true|false)" data-term-lens-toggle="true"[^>]*aria-keyshortcuts="Alt\+T"/);
    expect(html).toMatch(/data-palette-trigger="true"[^>]*aria-haspopup="dialog" aria-keyshortcuts="Control\+K Meta\+K"/);
  });

  test.each([false, true])('renders 28px icon buttons with matching names and tooltips (inLab: %s)', (inLab) => {
    const { settings, palette, glossary, header } = MESSAGES.zh;
    render('zh', { inLab, onOpenGuide: vi.fn(), onOpenGlossary: vi.fn(), onOpenPalette: vi.fn(), onOpenLab: vi.fn(),
      onOpenSettings: vi.fn(), onBackToWorkbench: vi.fn() });
    const names = [...(inLab ? [header.guideButton, glossary.open] : [glossary.open, header.lab]),
      settings.lens, palette.open, settings.title];
    const icons = vi.mocked(Button).mock.calls.map(([props]) => props).filter((props) => props['aria-label']);
    expect(icons.map((props) => props['aria-label'])).toEqual(names);
    for (const props of icons) expect([props.size, props.variant]).toEqual(['icon-sm', 'ghost']);
    expect(vi.mocked(Tooltip).mock.calls.map(([props]) => props.content)).toEqual(names.map((name) =>
      name === settings.lens ? `${name} (Alt+T)` : name === palette.open ? `${name} (${paletteShortcutLabel()})` : name));
    // sm 与 icon-sm 同为 h-7（28px）。
    if (inLab) expect(buttonProps(header.backToWorkbench)?.size).toBe('sm');
  });

  test('offers only the secondary entries in the overflow menu', () => {
    const [onOpenGuide, onOpenGlossary, onOpenLab] = [vi.fn(), vi.fn(), vi.fn()];
    const props = { onOpenGuide, onOpenGlossary, onOpenLab, onOpenPalette: vi.fn(), onOpenSettings: vi.fn() };
    render('en', props);
    expect(vi.mocked(OverflowMenu).mock.lastCall![0].label).toBe(MESSAGES.en.header.more);
    expect(menuItems().map(({ label }) => label)).toEqual([MESSAGES.en.glossary.open, MESSAGES.en.header.lab]);
    menuItems().forEach((item) => item.onSelect());
    render('en', { ...props, inLab: true });
    expect(menuItems().map(({ label }) => label)).toEqual([MESSAGES.en.header.guideButton, MESSAGES.en.glossary.open]);
    menuItems()[0].onSelect();
    for (const callback of [onOpenGuide, onOpenGlossary, onOpenLab]) expect(callback).toHaveBeenCalledOnce();
  });

  test('keeps one 44px row and swaps the secondary buttons for the overflow trigger by container width', () => {
    const header = css('./HeaderBar.css');
    expect(header).toMatch(/^\.header-bar \{[^}]*flex-wrap: nowrap;[^}]*height: 44px;/m);
    expect(header).not.toContain('flex-wrap: wrap');
    const [wide, narrow] = header.split('@container header-bar (max-width: 62rem)');
    expect(wide).toMatch(/:has\(> \.header-bar__more\) \{\s*display: none;/);
    expect(narrow).toMatch(/:has\(> \.header-bar__secondary\) \{\s*display: none;/);
    expect(narrow).toMatch(/:has\(> \.header-bar__more\) \{\s*display: inline-flex;/);
    for (const path of ['../index.css', './lab/LabHost.css', './assistant/AssistantRoot.css']) {
      expect(css(path), path).toContain('44px');
      expect(css(path), path).not.toContain('54px');
    }
  });

  test('shows the replay badge while a Lab case is active', () => {
    for (const locale of ['en', 'zh'] as const) {
      const badge = MESSAGES[locale].header.modeReplay;
      expect(render(locale, { inLab: true, replayActive: true }).html).toContain(badge);
      expect(render(locale, { inLab: true, replayActive: false }).html).not.toContain(badge);
    }
  });

  test('when !inLab and onOpenLab is passed, renders Workflow Lab as a ghost button before settings', () => {
    expect(MESSAGES.en.header.lab).toBe('Workflow Lab');
    expect(MESSAGES.zh.header.lab).toBe('工作流实验室');

    for (const locale of ['en', 'zh'] as const) {
      vi.mocked(Button).mockClear();
      const onOpenLab = vi.fn();
      const { html } = render(locale, {
        mode: 'local',
        inLab: false,
        onOpenLab,
        onOpenSettings: vi.fn(),
      });
      const labLabel = MESSAGES[locale].header.lab;
      const entry = buttonProps(labLabel);
      expect(entry?.variant).toBe('ghost');
      expect(html).toContain(`aria-label="${labLabel}"`);

      const rightStart = html.indexOf('class="header-bar__right"');
      expect(rightStart).toBeGreaterThan(-1);
      const rightHtml = html.slice(rightStart);
      expect(rightHtml.indexOf(labLabel)).toBeLessThan(rightHtml.indexOf('data-settings-trigger'));
      entry?.onClick?.({} as never);
      expect(onOpenLab).toHaveBeenCalledOnce();
    }
  });

  test('when inLab is true and onBackToWorkbench is passed, renders Back to workbench and hides Lab entry', () => {
    expect(MESSAGES.en.header.backToWorkbench).toBe('Back to workbench');
    expect(MESSAGES.zh.header.backToWorkbench).toBe('返回工作台');

    for (const locale of ['en', 'zh'] as const) {
      vi.mocked(Button).mockClear();
      const onBackToWorkbench = vi.fn();
      const { html } = render(locale, {
        mode: 'local',
        inLab: true,
        onOpenLab: vi.fn(),
        onBackToWorkbench,
      });
      const backLabel = MESSAGES[locale].header.backToWorkbench;
      expect(html).toContain(backLabel);
      expect(html).not.toContain(MESSAGES[locale].header.lab);
      buttonProps(backLabel)?.onClick?.({} as never);
      expect(onBackToWorkbench).toHaveBeenCalledOnce();
    }
  });

  test.each(['en', 'zh'] as const)('opens settings from the workbench and Lab in %s', (locale) => {
    for (const inLab of [false, true]) {
      vi.mocked(Button).mockClear();
      const onOpenSettings = vi.fn();
      const { html } = render(locale, { inLab, onOpenSettings });
      expect(html.match(/data-settings-trigger/g)).toHaveLength(1);
      expect(html).toContain('data-term-lens-toggle');
      expect(html).not.toContain(MESSAGES[locale].header.projectDefaults);
      vi.mocked(Button).mock.calls.find(([props]) => props.className === 'header-bar__settings-btn')?.[0].onClick?.({} as never);
      expect(onOpenSettings).toHaveBeenCalledOnce();
    }
  });
});
