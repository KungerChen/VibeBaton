import { Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import type { WorkspaceReadiness } from './GuidedSetupStep';
import { launchReadiness, type LaunchReadinessResult, type LaunchReadinessState } from './launchReadiness';
import { ReadinessCapsule, readinessReasonTexts, type ReadinessCapsuleProps } from './ReadinessCapsule';

function props(overrides: Partial<ReadinessCapsuleProps> = {}): ReadinessCapsuleProps {
  return {
    locale: 'en', readiness: { state: 'ready', reasons: [] }, failed: false, checking: false,
    workspacePath: 'D:\\Projects\\demo', expanded: false, onToggle: vi.fn(), onRefresh: vi.fn(), ...overrides,
  };
}

function elements(node: ReactNode): ReactElement<Record<string, unknown>>[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)] : []);
}

function visibleText(html: string): string {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

const COOLDOWN_QUOTA = {
  provider: 'codex_sub', displayName: 'OpenAI Codex', kind: 'cooldown' as const,
  targetSec: LAUNCH_NOW_SEC + 60, remainingSec: 60, summary: '',
};

const STATES: [LaunchReadinessState, LaunchReadinessResult, string][] = [
  ['ready', { state: 'ready', pendingCount: 0, items: [] }, 'lucide-circle-check'],
  ['partial', { state: 'partial', pendingCount: 1, items: [{ code: 'tools_unavailable', providers: ['claude_sub'] }] },
    'lucide-triangle-alert'],
  ['blocked', { state: 'blocked', pendingCount: 1, items: [{ code: 'no_git' }] }, 'lucide-circle-x'],
  ['cooldown', { state: 'cooldown', pendingCount: 1, items: [{ code: 'cooldown', quota: COOLDOWN_QUOTA }] },
    'lucide-triangle-alert'],
  ['checking', { state: 'checking', pendingCount: 0, items: [] }, 'lucide-loader-circle'],
];

const READY_INPUT = {
  readiness: { state: 'ready' as const, reasons: [] }, failed: false, checking: false,
  nowSec: LAUNCH_NOW_SEC, requiredProviders: ['codex_sub'],
};

describe('ReadinessCapsule', () => {
  test.each(STATES)('shows the %s state in words with its icon; the pill counts setup issues only when there are some (EN and ZH)',
    (state, launchResult, icon) => {
      for (const locale of ['en', 'zh'] as const) {
        const html = renderToStaticMarkup(createElement(ReadinessCapsule, props({ locale, launchResult })));
        const copy = MESSAGES[locale].guided.m3.readiness;
        expect(html).toContain(`data-state="${state}"`);
        expect(html).toContain(`data-pending-count="${launchResult.pendingCount}"`);
        const issues = MESSAGES[locale].guided.workbench.issueCount.replace('{count}', String(launchResult.pendingCount));
        expect(html).toContain(`<span class="readiness-capsule__label">${launchResult.pendingCount ? issues : copy[state]}</span>`);
        if (!launchResult.pendingCount) expect(visibleText(html)).not.toContain(issues);
        // The state's own words stay in the tooltip when the count takes their place.
        else expect(/title="([^"]*)"/.exec(html)?.[1]).toContain(copy[state]);
        expect(html).toContain(icon);
      }
    });

  test('renders the supplied unified result directly instead of recalculating from legacy fields', () => {
    const launchResult: LaunchReadinessResult = {
      state: 'cooldown',
      pendingCount: 2,
      items: [
        { code: 'launch_blocked', message: 'busy' },
        {
          code: 'cooldown',
          quota: {
            provider: 'openai_http', displayName: 'OpenAI API', kind: 'billing_exhausted',
            targetSec: null, remainingSec: 0, summary: 'insufficient_quota',
          },
        },
      ],
    };
    for (const locale of ['en', 'zh'] as const) {
      const html = renderToStaticMarkup(createElement(ReadinessCapsule, props({
        locale, launchResult,
        readiness: { state: 'blocked', reasons: [{ code: 'no_git' }, { code: 'no_team' }] },
        failed: true, checking: false,
        quotas: [{ provider: 'other', cooldown_until: LAUNCH_NOW_SEC + 120 }], nowSec: LAUNCH_NOW_SEC,
      })));
      const copy = MESSAGES[locale].guided.m3.readiness;
      const quotaCopy = MESSAGES[locale].guided.quota;
      expect(html).toContain('data-state="cooldown"');
      expect(html).toContain('data-pending-count="2"');
      expect(html).not.toContain('data-failed="true"');
      expect(visibleText(html)).toContain(copy.launchBlocked.replace('{reason}', 'busy'));
      expect(visibleText(html)).toContain(quotaCopy.pillBilling('OpenAI API'));
      expect(visibleText(html)).not.toContain(copy.noGit);
      expect(html).toContain('data-provider="openai_http"');
      expect(html).not.toContain('data-provider="other"');
    }
  });

  test('writes structured reasons in plain words, naming tools by their display names', () => {
    const copy = MESSAGES.en.guided.m3.readiness;
    expect(readinessReasonTexts({ state: 'blocked', reasons: [{ code: 'no_git' }, { code: 'no_commits' }, { code: 'no_team' }] },
      false, 'en')).toEqual([copy.noGit, copy.noCommits, copy.noTeam]);
    const partial: WorkspaceReadiness = { state: 'partial', reasons: [{ code: 'tools_unavailable', providers: ['claude_sub', 'codex_sub'] }] };
    expect(readinessReasonTexts(partial, false, 'en')).toEqual(['Not ready: Claude Code, OpenAI Codex']);
    expect(readinessReasonTexts(partial, false, 'zh')).toEqual(['未就绪：Claude Code、OpenAI Codex']);
    expect(readinessReasonTexts({ state: 'ready', reasons: [] }, false, 'en')).toEqual([]);
    for (const locale of ['en', 'zh'] as const) {
      const html = renderToStaticMarkup(createElement(ReadinessCapsule, props({ locale, launchResult: launchReadiness({
        readiness: partial, failed: false, checking: false, nowSec: LAUNCH_NOW_SEC, requiredProviders: [],
      }) })));
      const expected = MESSAGES[locale].guided.m3.readiness.toolsUnavailable
        .replace('{tools}', locale === 'zh' ? 'Claude Code、OpenAI Codex' : 'Claude Code, OpenAI Codex');
      expect(visibleText(html)).toContain(expected);
      expect(html).not.toContain('claude_sub');
    }
  });

  test('check failure from the unified result stays blocked and failed', () => {
    const launchResult: LaunchReadinessResult = { state: 'blocked', pendingCount: 1, items: [{ code: 'check_failed' }] };
    for (const locale of ['en', 'zh'] as const) {
      const html = renderToStaticMarkup(createElement(ReadinessCapsule, props({
        locale, launchResult, readiness: { state: 'ready', reasons: [] }, failed: false,
      })));
      expect(html).toContain('data-state="blocked"');
      expect(html).toContain('data-failed="true"');
      expect(visibleText(html)).toContain(MESSAGES[locale].guided.m3.readiness.checkFailed);
    }
    const legacyHtml = renderToStaticMarkup(createElement(ReadinessCapsule,
      props({ readiness: { state: 'ready', reasons: [] }, failed: true })));
    expect(legacyHtml).toContain('data-state="blocked"');
    expect(legacyHtml).toContain('data-failed="true"');
    expect(visibleText(legacyHtml)).toContain(MESSAGES.en.guided.m3.readiness.checkFailed);
  });

  test('ready hides quota badges and active cooldown boundaries come from the unified result', () => {
    const quotas = [{ provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 1 }];
    const active = launchReadiness({ ...READY_INPUT, quotas });
    expect(active.state).toBe('cooldown');
    const activeHtml = renderToStaticMarkup(createElement(ReadinessCapsule, props({
      launchResult: active, quotas, nowSec: LAUNCH_NOW_SEC,
    })));
    expect(activeHtml).toContain('data-state="cooldown"');
    expect(activeHtml).toContain('data-pending-count="1"');
    expect(activeHtml).toContain('readiness-capsule__quota-pill');
    expect(activeHtml).toContain('data-provider="codex_sub"');

    const expired = launchReadiness({ ...READY_INPUT, quotas, nowSec: LAUNCH_NOW_SEC + 1 });
    expect(expired).toEqual({ state: 'ready', pendingCount: 0, items: [] });
    const expiredHtml = renderToStaticMarkup(createElement(ReadinessCapsule, props({
      launchResult: expired, quotas, nowSec: LAUNCH_NOW_SEC + 1,
    })));
    expect(expiredHtml).toContain('data-state="ready"');
    expect(expiredHtml).toContain('data-pending-count="0"');
    expect(expiredHtml).not.toContain('readiness-capsule__quota-pill');
    expect(expiredHtml).not.toContain('data-field="provider-quotas"');

    const unrelated = launchReadiness({
      ...READY_INPUT, nowSec: LAUNCH_NOW_SEC,
      quotas: [{ provider: 'other', cooldown_until: LAUNCH_NOW_SEC + 120 }],
    });
    expect(unrelated.state).toBe('ready');
    const unrelatedHtml = renderToStaticMarkup(createElement(ReadinessCapsule, props({
      launchResult: unrelated, quotas: [{ provider: 'other', cooldown_until: LAUNCH_NOW_SEC + 120 }],
      nowSec: LAUNCH_NOW_SEC,
    })));
    expect(unrelatedHtml).toContain('data-state="ready"');
    expect(unrelatedHtml).not.toContain('readiness-capsule__quota-pill');
  });

  test('legacy callers still resolve through launchReadiness for cooldown and its expiry boundary', () => {
    const quotas = [{ provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60 }];
    const activeHtml = renderToStaticMarkup(createElement(ReadinessCapsule, props({ quotas, nowSec: LAUNCH_NOW_SEC })));
    expect(activeHtml).toContain('data-state="cooldown"');
    expect(activeHtml).toContain('data-pending-count="1"');
    expect(activeHtml).toContain('data-provider="codex_sub"');

    const expiredHtml = renderToStaticMarkup(createElement(ReadinessCapsule,
      props({ quotas, nowSec: LAUNCH_NOW_SEC + 60 })));
    expect(expiredHtml).toContain('data-state="ready"');
    expect(expiredHtml).toContain('data-pending-count="0"');
    expect(expiredHtml).not.toContain('readiness-capsule__quota-pill');
  });

  test('says it is still checking until a verdict exists, and always names the folder', () => {
    const locales: Locale[] = ['en', 'zh'];
    for (const locale of locales) {
      const html = renderToStaticMarkup(createElement(ReadinessCapsule, props({ locale, readiness: null, checking: true })));
      expect(html).toContain('data-state="checking"');
      expect(html).toContain('data-pending-count="0"');
      expect(visibleText(html)).toContain(MESSAGES[locale].guided.m3.readiness.checking);
      // The pill shows the folder name; the full path is in its tooltip.
      expect(visibleText(html)).toMatch(/ demo$/);
      expect(visibleText(html)).not.toContain('Projects');
      expect(/title="([^"]*)"/.exec(html)?.[1]).toContain('D:\\Projects\\demo');
    }
  });

  test('the pill opens and closes the wizard, and a separate button checks again', () => {
    const onToggle = vi.fn();
    const onRefresh = vi.fn();
    const tree = elements(ReadinessCapsule(props({ onToggle, onRefresh, expanded: true })));
    const pill = tree.find((node) => node.props.className === 'readiness-capsule__pill');
    const refresh = tree.find((node) => node.props.className === 'readiness-capsule__refresh');
    expect(pill?.props['aria-expanded']).toBe(true);
    expect(refresh?.props['aria-label']).toBe(MESSAGES.en.guided.m3.readiness.refresh);
    (pill?.props.onClick as () => void)();
    (refresh?.props.onClick as () => void)();
    expect(onToggle).toHaveBeenCalledOnce();
    expect(onRefresh).toHaveBeenCalledOnce();
    const checking = elements(ReadinessCapsule(props({ checking: true })))
      .find((node) => node.props.className === 'readiness-capsule__refresh');
    expect(checking?.props.disabled).toBe(true);
    const resultChecking = elements(ReadinessCapsule(props({
      checking: false, launchResult: { state: 'checking', pendingCount: 0, items: [] },
    }))).find((node) => node.props.className === 'readiness-capsule__refresh');
    expect(resultChecking?.props.disabled).toBe(true);
  });
});
