import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { BoundaryCard } from './BoundaryCard';
import { ASSISTANT_STRINGS } from './strings';
import type { BoundaryView } from './types';

test.each<[Locale, BoundaryView, string]>([
  ['en', {
    code: 'BOUNDARY_FINAL_MERGE',
    title: 'Merging to main requires final sign-off',
    reason: 'Changes to main require the final merge gate.',
    alternative: 'Review the changes and approve the merge in Sign-off.',
    entryRoute: { view: 'run', runId: 'run/one two', stage: 'signoff' },
  }, '#/run/run%2Fone%20two/signoff?ws=abc'],
  ['zh', {
    code: 'BOUNDARY_CREDENTIALS',
    title: '凭据受保护',
    reason: '本机凭据和环境变量中的密钥属于私密数据。',
    alternative: '在设置的模型服务商页面管理凭据。',
    entryRoute: { view: 'settings', section: 'providers' },
  }, '#/settings/providers'],
])('renders the fixed %s boundary copy and a native link in the tab order', (locale, boundary, href) => {
  const workspace = { workspace_key: 'abc', path: '/project', generation: 1 };
  const html = renderToStaticMarkup(createElement(BoundaryCard, {
    boundary, locale, sourceWorkspace: workspace, verifiedWorkspace: workspace,
  }));
  const copy = ASSISTANT_STRINGS[locale];

  expect(html).toContain(`data-boundary-code="${boundary.code}"`);
  expect(html).toContain(`>${boundary.title}</h3>`);
  expect(html).toContain(`<dt>${copy.boundaryReason}</dt><dd>${boundary.reason}</dd>`);
  expect(html).toContain(`<dt>${copy.boundaryAlternative}</dt><dd>${boundary.alternative}</dd>`);
  const link = html.match(/<a\b[^>]*>[^<]*<\/a>/)?.[0];
  expect(link).toContain(`href="${href}">${copy.boundaryOpenEntry}</a>`);
  expect(link).not.toMatch(/tabindex|role=/i);
  expect(html).not.toContain('data-primary');
});
