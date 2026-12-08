import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import { MESSAGES, type Locale } from '../i18n/messages';
import { HeaderBar } from './HeaderBar';
import { Button } from './ui/button';

vi.mock('./ui/button', () => ({
  Button: vi.fn(({ children, variant: _variant, size: _size, ...props }: ComponentProps<typeof Button>) =>
    createElement('button', props, children)),
}));

type HeaderBarTestProps = {
  mode?: 'local' | 'demo';
  inLab?: boolean;
  replayActive?: boolean;
  inbox?: ComponentProps<typeof HeaderBar>['inbox'];
  onOpenLab?: () => void;
  onBackToWorkbench?: () => void;
  onOpenSettings?: () => void;
  onOpenGlossary?: () => void;
  onOpenPalette?: () => void;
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
  return vi.mocked(Button).mock.calls.map(([props]) => props).find((props) => props.children === label);
}

afterEach(() => {
  vi.mocked(Button).mockClear();
  vi.unstubAllGlobals();
});

describe('HeaderBar route & Lab controls', () => {
  test('puts the inbox first in the workbench controls and leaves it out of Lab', () => {
    const inbox = createElement('span', { 'data-test': 'decision-inbox' }, 'Inbox');
    const { html } = render('en', { inbox, onOpenSettings: vi.fn() });
    expect(html).toContain('class="header-bar__right" data-tour-id="header-controls"><span data-test="decision-inbox">');
    expect(render('en', { inbox, inLab: true }).html).not.toContain('data-test="decision-inbox"');
  });

  test('groups the term lens with the glossary, before the divider and the command palette', () => {
    const { html } = render('en', { onOpenGlossary: vi.fn(), onOpenPalette: vi.fn(), onOpenSettings: vi.fn() });
    const right = html.slice(html.indexOf('class="header-bar__right"'));
    const glossary = right.indexOf('header-bar__glossary-btn');
    const lens = right.indexOf('data-term-lens-toggle');
    const divider = right.indexOf('header-bar__divider', lens);
    const palette = right.indexOf('data-palette-trigger');
    expect(glossary).toBeGreaterThan(-1);
    expect(lens).toBeGreaterThan(glossary);
    expect(divider).toBeGreaterThan(lens);
    expect(palette).toBeGreaterThan(divider);
    expect(right.slice(glossary, lens)).not.toContain('header-bar__divider');
  });

  test('shows the replay badge while a Lab case is active', () => {
    for (const locale of ['en', 'zh'] as const) {
      const badge = MESSAGES[locale].header.modeReplay;
      expect(render(locale, { inLab: true, replayActive: true }).html).toContain(badge);
      expect(render(locale, { inLab: true, replayActive: false }).html).not.toContain(badge);
    }
  });

  test('when !inLab and onOpenLab is passed, renders Workflow Lab as the last ghost button in .header-bar__right', () => {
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
      expect(html).toContain(labLabel);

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
