import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { ConfirmCard, type ConfirmCardProps } from './ConfirmCard';
import { PANEL_COPY } from './panelCopy';
import { ASSISTANT_STRINGS } from './strings';
import type { CardStatus, CardView } from './types';

vi.mock('../ui/button', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../ui/button')>();
  return { ...actual, Button: vi.fn(actual.Button) };
});

const baseCard: CardView = {
  cardId: 'preview-1',
  action: 'set_budget_profile',
  scope: 'project',
  rows: [{ label: 'Budget profile', before: 'balanced', after: 'eco' }],
  notes: ['Applies to new runs.'],
  workspacePath: '~/fixture',
  workspaceGeneration: 3,
  afterRepoRead: false,
  relaxing: false,
  status: 'pending',
};

function memoryCardView(locale: Locale): CardView {
  const copy = ASSISTANT_STRINGS[locale].receipt;
  const content = 'Remember the release checklist.\nUse English for commit messages.';
  const limit = 100;
  return {
    ...baseCard,
    action: 'save_memory',
    rows: [
      { label: copy.memoryContent, before: '', after: content },
      { label: copy.memoryUsage, before: `10 / ${limit}`, after: `${10 + Array.from(content).length} / ${limit}` },
    ],
    notes: [],
  };
}

type Overrides = Partial<Omit<ConfirmCardProps, 'card' | 'language'>>;

function renderCard(locale: Locale, overrides: Overrides = {}, view: CardView = baseCard) {
  vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
  vi.mocked(Button).mockClear();
  const props: ConfirmCardProps = {
    card: view,
    currentWorkspace: { path: view.workspacePath, generation: view.workspaceGeneration },
    generating: false,
    isPrimary: false,
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
    onRefresh: vi.fn(),
    language: locale,
    ...overrides,
  };
  const html = renderToStaticMarkup(createElement(I18nProvider, { children: createElement(ConfirmCard, props) }));
  return { html, props };
}

function buttonProps(label: string): ComponentProps<typeof Button> | undefined {
  return vi.mocked(Button).mock.calls.map(([props]) => props).find((props) => props.children === label);
}

afterEach(() => {
  vi.mocked(Button).mockClear();
  vi.unstubAllGlobals();
});

describe('ConfirmCard', () => {
  test.each([['en', 'Unlimited'], ['zh', '不限']] as const)(
    'shows zero project limits as %s unlimited values in both directions and in receipts', (locale, unlimited) => {
      const copy = ASSISTANT_STRINGS[locale].receipt;
      const limits = { max_invocations: 12, max_model_minutes: 45.5, max_reported_cost_usd: 5 };
      const labels = [copy.maxInvocations, copy.maxModelMinutes, copy.maxReportedCost];
      for (const clearing of [true, false]) {
        const rows = Object.values(limits).map((value, index) => ({
          label: labels[index], before: clearing ? value : 0, after: clearing ? 0 : value,
        }));
        const card: CardView = { ...baseCard, action: 'set_project_limits', rows, notes: [] };
        const { html: pending } = renderCard(locale, {}, card);
        const { html: executed } = renderCard(locale, {}, { ...card, status: 'executed', receipt: { limits: clearing
          ? { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 0 } : limits } });
        rows.forEach(({ label, before, after }) => {
          expect(pending).toContain(`<th scope="row">${label}</th><td>${before || unlimited}</td><td>${after || unlimited}</td>`);
          expect(executed).toContain(`<dt>${label}</dt><dd>${after || unlimited}</dd>`);
        });
      }
    },
  );

  test('renders the action title, project scope, change table and notes while pending', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html, props } = renderCard('zh');

    expect(html).toContain('data-card-status="pending"');
    expect(html).toContain(`>${copy.actionLabels[baseCard.action]}</h3>`);
    expect(html).toContain('settings-scope-badge');
    expect(html).toContain('data-scope="project"');
    expect(html).toContain(MESSAGES.zh.settings.projectDefault);
    expect(html).toContain(`<th scope="col">${copy.change}</th>`);
    expect(html).toContain(`<th scope="col">${copy.before}</th>`);
    expect(html).toContain(`<th scope="col">${copy.after}</th>`);
    expect(html).toContain('<th scope="row">Budget profile</th>');
    expect(html).toContain('<td>balanced</td>');
    expect(html).toContain('<td>eco</td>');
    expect(html).toContain(baseCard.notes[0]);
    expect(html).not.toContain(copy.afterRepoReadHint);
    expect(buttonProps(PANEL_COPY.zh.execute)?.disabled).toBe(false);
    expect(buttonProps(copy.cancel)?.disabled).toBe(false);
    expect(props.onConfirm).not.toHaveBeenCalled();
  });

  test('takes the title and controls from the requested language', () => {
    const copy = ASSISTANT_STRINGS.en;
    const { html } = renderCard('en');

    expect(html).toContain(`>${copy.actionLabels[baseCard.action]}</h3>`);
    expect(html).toContain(MESSAGES.en.settings.projectDefault);
    expect(buttonProps(PANEL_COPY.en.execute)).toBeDefined();
    expect(buttonProps(copy.cancel)).toBeDefined();
  });

  test('uses the run-only text for run scope and the shared badge for device scope', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const run = renderCard('zh', {}, { ...baseCard, scope: 'run' });
    expect(run.html).toContain('data-scope="run"');
    expect(run.html).toContain(copy.thisRunOnly);
    expect(run.html).not.toContain('settings-scope-badge');

    const device = renderCard('zh', {}, { ...baseCard, scope: 'device' });
    expect(device.html).toContain('settings-scope-badge');
    expect(device.html).toContain('data-scope="device"');
    expect(device.html).toContain(MESSAGES.zh.settings.device);
  });

  test('marks the confirm control primary only when asked', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const plain = renderCard('zh');
    expect(plain.html).not.toContain('data-primary');
    expect(buttonProps(PANEL_COPY.zh.execute)?.primary).toBe(false);

    const primary = renderCard('zh', { isPrimary: true });
    expect(primary.html.match(/data-primary="true"/g)).toHaveLength(1);
    expect(buttonProps(PANEL_COPY.zh.execute)?.primary).toBe(true);
    expect(buttonProps(copy.cancel)?.primary).toBeUndefined();
  });

  test('keeps at most one primary control in every status', () => {
    const statuses: CardStatus[] = ['pending', 'executing', 'executed', 'failed', 'dismissed', 'stale'];
    for (const status of statuses) {
      const { html } = renderCard('zh', { isPrimary: true }, { ...baseCard, status });
      expect((html.match(/data-primary="true"/g) ?? []).length).toBeLessThanOrEqual(1);
    }
  });

  test('disables pending controls while generating', () => {
    const copy = ASSISTANT_STRINGS.zh;
    renderCard('zh');
    expect(buttonProps(PANEL_COPY.zh.execute)?.disabled).toBe(false);
    expect(buttonProps(copy.cancel)?.disabled).toBe(false);

    renderCard('zh', { generating: true });
    expect(buttonProps(PANEL_COPY.zh.execute)?.disabled).toBe(true);
    expect(buttonProps(copy.cancel)?.disabled).toBe(true);
  });

  test('forwards confirm and cancel from the pending controls', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    renderCard('zh', { onConfirm, onCancel });

    buttonProps(PANEL_COPY.zh.execute)?.onClick?.({} as never);
    buttonProps(copy.cancel)?.onClick?.({} as never);

    expect(onConfirm).toHaveBeenCalledOnce();
    expect(onCancel).toHaveBeenCalledOnce();
  });

  test.each(['en', 'zh'] as const)('shows the full memory text and usage preview for save_memory in %s', (locale) => {
    const copy = ASSISTANT_STRINGS[locale];
    const card = memoryCardView(locale);
    const content = card.rows[0].after as string;
    const { html } = renderCard(locale, {}, card);

    expect(html).toContain('data-card-status="pending"');
    expect(html).toContain(`>${copy.actionLabels.save_memory}</h3>`);
    expect(html).toContain(`<th scope="row">${copy.receipt.memoryContent}</th>`);
    expect(html).toContain(`<td class="assistant-confirm-card__memory-text">${content}</td>`);
    expect(html).toContain(`<th scope="row">${copy.receipt.memoryUsage}</th>`);
    expect(html).toContain(`<td>${card.rows[1].before}</td><td>${card.rows[1].after}</td>`);
    expect(buttonProps(PANEL_COPY[locale].execute)?.disabled).toBe(false);
    expect(buttonProps(copy.cancel)?.disabled).toBe(false);
  });

  test('cancels the pending memory card from the keyboard', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const onCancel = vi.fn();
    const onConfirm = vi.fn();
    const { html } = renderCard('zh', { onCancel, onConfirm }, memoryCardView('zh'));

    expect(html).toMatch(new RegExp(`<button type="button"[^>]*>${copy.cancel}</button>`));
    const cancel = buttonProps(copy.cancel);
    expect(cancel?.disabled).toBe(false);
    // A native button turns Enter and Space into this same click handler.
    cancel?.onClick?.({} as never);
    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  test('shows progress and disables both controls while executing', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html } = renderCard('zh', {}, { ...baseCard, status: 'executing' });

    expect(html).toContain('data-card-status="executing"');
    expect(html).toContain(copy.executing);
    expect(buttonProps(PANEL_COPY.zh.execute)?.disabled).toBe(true);
    expect(buttonProps(copy.cancel)?.disabled).toBe(true);
  });

  test('shows the receipt summary after execution without controls', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html } = renderCard('zh', {}, {
      ...baseCard,
      status: 'executed',
      receipt: {
        budget_profile: 'eco', model_catalog: [{ model: 'catalog-from-config-response' }],
        config_path: '/fixture/baton.toml',
      },
    });

    expect(html).toContain('data-card-status="executed"');
    expect(html).toContain(copy.executed);
    expect(html).toContain('<dt>预算档位</dt>');
    expect(html).toContain('<dd>eco</dd>');
    expect(html).not.toContain('model_catalog');
    expect(html).not.toContain('catalog-from-config-response');
    expect(html).not.toContain('/fixture/baton.toml');
    expect(html).not.toContain('<button');
  });

  test.each(['en', 'zh'] as const)('shows effective project settings from typed REST receipts in %s', (locale) => {
    const fixtures: Array<[CardView['action'], CardView['receipt'], Array<[string, string]>]> = [
      ['set_project_approval_policy', { policies: {
        approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' }, unrelated: 'private',
      } }, [
        [locale === 'zh' ? '生效审批关卡' : 'Effective approval gates', 'milestone_amendment, final_merge'],
      ]],
      ['set_project_limits', { limits: { max_invocations: 0, max_model_minutes: 30, max_reported_cost_usd: 1.5, unrelated: 800 } }, [
        [locale === 'zh' ? '调用上限' : 'Max invocations', locale === 'zh' ? '不限' : 'Unlimited'],
        [locale === 'zh' ? '模型时长上限（分钟）' : 'Max model minutes', '30'],
        [locale === 'zh' ? '报告费用上限（USD）' : 'Max reported cost (USD)', '1.5'],
      ]],
      ['set_role_model', { role_name: 'L0', role: { provider: 'fixture', model: 'model+fast', fallback: [{ provider: 'private' }] } }, [
        [locale === 'zh' ? '角色' : 'Role', 'L0'],
        [locale === 'zh' ? '服务商' : 'Provider', 'fixture'],
        [locale === 'zh' ? '模型' : 'Model', 'model+fast'],
      ]],
    ];
    for (const [action, receipt, fields] of fixtures) {
      const { html } = renderCard(locale, {}, { ...baseCard, action, status: 'executed', rows: [],
        receipt: { ...receipt, config_path: '/fixture/baton.toml' } });
      for (const [label, value] of fields) expect(html).toContain(`<dt>${label}</dt><dd>${value}</dd>`);
      expect(html).not.toMatch(/private|unrelated|800|baton\.toml/);
    }
  });

  test.each([['en', 'File', 'Lines'], ['zh', '文件', '行范围']] as const)('shows where a sign-off note draft went in %s', (locale, file, lines) => {
    const card: CardView = { ...baseCard, action: 'suggest_signoff_annotation', status: 'executed' };
    for (const [end, range] of [[12, '12'], [18, '12-18']] as const) {
      const { html } = renderCard(locale, {}, { ...card, receipt: { run_id: 'run-1', draft: { path: 'src/app.ts', start: 12, end, text: 'Secret' } } });
      expect(html).toContain(`<dt>${file}</dt><dd>src/app.ts</dd></div><div><dt>${lines}</dt><dd>${range}</dd>`);
      expect(html).not.toMatch(/run-1|Secret/);
    }
    const { html } = renderCard(locale, {}, { ...card, status: 'failed', reason: 'DRAFT_NOT_SAVED' });
    expect(html).toContain(ASSISTANT_STRINGS[locale].errors.DRAFT_NOT_SAVED);
  });

  test('distinguishes an unsuccessful role probe from a failed confirmation', () => {
    const { html } = renderCard('en', {}, {
      ...baseCard, action: 'run_role_doctor', rows: [], status: 'executed',
      receipt: { ok: false, detail: 'Model did not respond', provider: 'fixture' },
    });

    expect(html).toContain('data-card-status="executed"');
    expect(html).toContain('<dd>Check failed</dd>');
    expect(html).toContain('<dd>Model did not respond</dd>');
  });

  test('reports the count of scanned CLI tools without rendering their install paths', () => {
    const { html } = renderCard('en', {}, {
      ...baseCard, action: 'scan_cli_registry', rows: [], status: 'executed',
      receipt: { scan: { drivers: [{ id: 'first', binary_path: '/fixture/cli' }, { id: 'second' }] }, lineup: {} },
    });

    expect(html).toContain('<dt>Tools checked</dt><dd>2</dd>');
    expect(html).not.toContain('/fixture/cli');
  });

  test('shows the failure reason without controls', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html } = renderCard('zh', {}, { ...baseCard, status: 'failed', reason: 'invalid_profile' });

    expect(html).toContain('data-card-status="failed"');
    expect(html).toContain(copy.failed);
    expect(html).toContain('invalid_profile');
    expect(html).not.toContain('<button');
  });

  test.each([
    ['en', 'SECRET_DETECTED'],
    ['en', 'Remove the suspected secret before saving the memory item'],
    ['zh', 'SECRET_DETECTED'],
    ['zh', 'Remove the suspected secret before saving the memory item'],
  ] as const)('shows the SECRET_DETECTED copy when a memory save fails in %s with %s', (locale, reason) => {
    const copy = ASSISTANT_STRINGS[locale];
    const { html } = renderCard(locale, {}, {
      ...memoryCardView(locale),
      status: 'failed',
      reason,
    });

    expect(html).toContain('data-card-status="failed"');
    expect(html).toContain(copy.failed);
    expect(html).toContain(copy.errors.SECRET_DETECTED);
    expect(html).not.toContain(reason);
    expect(html).not.toContain('<button');
  });

  test('shows the cancelled state without controls', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html } = renderCard('zh', {}, { ...baseCard, status: 'dismissed' });

    expect(html).toContain('data-card-status="dismissed"');
    expect(html).toContain(copy.dismissed);
    expect(html).not.toContain('<button');
  });

  test('offers only refresh when the stale preview belongs to the current workspace', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const onRefresh = vi.fn();
    const stale = { ...baseCard, status: 'stale' as const };
    const { html } = renderCard('zh', {
      onRefresh,
      currentWorkspace: { path: stale.workspacePath, generation: stale.workspaceGeneration + 7 },
    }, stale);

    expect(html).toContain('data-card-status="stale"');
    expect(html).toContain(copy.stale);
    expect(buttonProps(PANEL_COPY.zh.execute)).toBeUndefined();
    expect(buttonProps(copy.cancel)).toBeUndefined();
    expect(html).not.toContain('data-primary');
    expect(html).not.toContain(copy.workspaceSwitchedHint.replace('{project}', stale.workspacePath));

    const refresh = buttonProps(copy.refreshPreview);
    expect(refresh?.disabled).toBe(false);
    refresh?.onClick?.({} as never);
    expect(onRefresh).toHaveBeenCalledOnce();
  });

  test('disables refresh while generating', () => {
    const copy = ASSISTANT_STRINGS.zh;
    renderCard('zh', { generating: true }, { ...baseCard, status: 'stale' });

    expect(buttonProps(copy.refreshPreview)?.disabled).toBe(true);
    expect(buttonProps(PANEL_COPY.zh.execute)).toBeUndefined();
  });

  test('withholds controls and names the project when the stale preview belongs elsewhere', () => {
    const copy = ASSISTANT_STRINGS.zh;
    const stale = { ...baseCard, status: 'stale' as const, workspacePath: '~/cost$$' };
    const { html } = renderCard('zh', {
      currentWorkspace: { path: '~/other', generation: 4 },
    }, stale);

    expect(html).toContain('data-card-status="stale"');
    expect(html).not.toContain('<button');
    expect(buttonProps(copy.refreshPreview)).toBeUndefined();
    expect(html).toContain(copy.workspaceSwitchedHint.replace('{project}', () => stale.workspacePath));
    expect(html).toContain('~/cost$$');
  });

  test.each<[boolean, boolean, boolean]>([
    [true, true, true],
    [true, false, false],
    [false, true, false],
    [false, false, false],
  ])('shows the relaxing hint only after a repository read (afterRepoRead=%s, relaxing=%s)', (afterRepoRead, relaxing, shown) => {
    const copy = ASSISTANT_STRINGS.zh;
    const { html } = renderCard('zh', {}, { ...baseCard, afterRepoRead, relaxing });

    if (shown) {
      expect(html).toContain(copy.afterRepoReadHint);
    } else {
      expect(html).not.toContain(copy.afterRepoReadHint);
    }
  });

  test('keeps the change table inside the card with wrapping rows', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./ConfirmCard.css', import.meta.url), 'utf8');
    const tableCss = css.slice(css.indexOf('.assistant-confirm-card__table'));

    expect(tableCss).toContain('table-layout: fixed');
    expect(tableCss).toContain('overflow-wrap: anywhere');
    expect(css).not.toMatch(/overflow-x\s*:/);
  });

  test('shares the attachment card surface with the other assistant cards', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./ConfirmCard.css', import.meta.url), 'utf8');
    const card = css.slice(css.indexOf('.assistant-confirm-card {')).split('}')[0];

    expect(card).toContain('border-radius: var(--radius-lg)');
    expect(card).toContain('background: var(--card)');
    expect(css).not.toMatch(/--warning|--status-waiting/);
    const { html } = renderCard('en', {}, { ...baseCard, rows: [
      { label: 'Budget profile', before: 'balanced', after: 'eco' }, { label: 'Limit', before: '1', after: '2' },
    ] });
    expect(html.match(/<th scope="row"/g) ?? []).toHaveLength(2);
  });
});

test.each(['en', 'zh'] as const)('explains in %s that the action only works on the computer running Studio', (locale) => {
  const { html } = renderCard(locale, {}, { ...baseCard, status: 'failed', reason: 'LOCAL_DESKTOP_ONLY' });

  expect(html).toContain(ASSISTANT_STRINGS[locale].localDesktopOnly);
  expect(html).not.toContain('LOCAL_DESKTOP_ONLY');
  expect(html).not.toContain('<button');
});
