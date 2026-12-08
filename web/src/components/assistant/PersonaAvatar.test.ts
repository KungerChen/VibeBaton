import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import { PersonaAvatar } from './PersonaAvatar';
import { BUILTIN_AVATARS, type AssistantAvatar } from './types';

describe('PersonaAvatar', () => {
  test('gives each built-in avatar distinct, token-colored SVG art and an accessible name', () => {
    const art = BUILTIN_AVATARS.map((avatar) => {
      const markup = renderToStaticMarkup(createElement(PersonaAvatar, { avatar, name: 'Mira' }));
      expect(markup).toContain('role="img" aria-label="Mira"');
      const svg = markup.match(/<svg\b.*?<\/svg>/)?.[0] ?? '';
      expect(svg).toContain('aria-hidden="true"');
      expect(svg).toContain('stroke="var(--selected-fg)"');
      expect(svg).not.toMatch(/#[\da-f]{3,8}\b|\brgba?\(/i);
      for (const [, value] of svg.matchAll(/\b(?:fill|stroke)="([^"]+)"/g)) {
        expect(value).toMatch(/^(?:none|var\(--[\w-]+\))$/);
      }
      return svg;
    });
    expect(new Set(art).size).toBe(BUILTIN_AVATARS.length);
    expect(BUILTIN_AVATARS).toEqual(['default', 'robot', 'spark', 'compass', 'book', 'baton', 'vivi']);
  });

  test.each([
    { kind: 'emoji', value: '👩🏽‍💻' },
    { kind: 'initials', value: '米拉' },
  ] satisfies AssistantAvatar[])('renders a $kind badge as text inside the named avatar', (avatar) => {
    const markup = renderToStaticMarkup(createElement(PersonaAvatar, { avatar, name: '米拉助手', size: 40 }));
    expect(markup).toContain('role="img" aria-label="米拉助手"');
    expect(markup).toContain('width:40px;height:40px');
    expect(markup).toContain(`<span aria-hidden="true">${avatar.value}</span>`);
    expect(markup).not.toContain('<svg');
  });
});
