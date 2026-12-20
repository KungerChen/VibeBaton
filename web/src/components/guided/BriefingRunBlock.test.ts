import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import type { InboxItem } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { BriefingRunBlock, type BriefingRunBlockProps } from './BriefingRunBlock';

const since = { event_id: 1, at: 1764460800 };
const digest: BriefingRunBlockProps['run'] = {
  run_id: 'run-plan-check',
  status: 'RUNNING',
  since,
  event_count: 1,
  first_event_id: 2,
  last_event_id: 2,
  first_event_at: since.at + 1,
  last_event_at: since.at + 1,
  counts: {
    run_completed: 0,
    run_failed: 0,
    run_paused: 0,
    run_resumed: 0,
    milestones_passed: 0,
    milestones_rejected: 0,
    tasks_passed: 0,
    tasks_failed: 0,
    tasks_escalated: 0,
    gate_passed: 0,
    gate_failed: 0,
    decisions_resolved: 0,
    other: 0,
  },
  notable_total: 0,
  notable: [],
  waiting: [],
  has_failure: false,
  has_waiting: false,
  target: { stage: 'build' },
};

function render(locale: Locale, warningCount?: number) {
  const counts = warningCount === undefined ? digest.counts : { ...digest.counts, plan_lint_warnings: warningCount };
  return renderToStaticMarkup(createElement(BriefingRunBlock, {
    run: { ...digest, counts }, locale, cursorEventId: since.event_id,
    onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
  }));
}

function waitingItem(overrides: Partial<InboxItem> = {}): InboxItem {
  return {
    id: 'run-plan-check|waiting_human|M1|T2', run_id: digest.run_id, kind: 'waiting_human', severity: 'warning',
    title: 'Human decision required', message: 'The sign-in expired.', target: { stage: 'build', milestone_id: 'M1', task_id: 'T2' },
    created_at: since.at, ...overrides,
  };
}

function renderWaiting(locale: Locale, item: InboxItem) {
  return renderToStaticMarkup(createElement(BriefingRunBlock, {
    run: { ...digest, waiting: [item], has_waiting: true }, locale, cursorEventId: since.event_id,
    onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
  }));
}

describe('BriefingRunBlock plan check count', () => {
  const marker = 'data-briefing-count="plan_lint_warnings"';

  describe.each([
    ['en', 'Plan check warnings'],
    ['zh', '计划体检警告'],
  ] as const)('%s', (locale, label) => {
    test.each([2, 0])('shows %i warnings with a localized label and a plain count', (count) => {
      expect(render(locale, count)).toContain(`${marker}><dt>${label}</dt><dd>${count}</dd>`);
    });

    test('omits the row for a pre-Phase 11 response without the count', () => {
      expect(render(locale)).not.toContain(marker);
    });
  });
});

describe('BriefingRunBlock gate receipts', () => {
  function renderNotable(locale: Locale, environmentError?: string) {
    const reason = environmentError ?? 'FileNotFoundError: missing shell';
    const event = {
      event_id: 7,
      type: 'gate_failed' as const,
      kind: 'gate_receipt',
      created_at: since.at + 2,
      milestone_id: 'M1',
      task_id: 'T1',
      message: 'Gate `npm test` -> FAIL (exit=127)',
      exit_code: 127,
      ...(environmentError ? { environment_error: reason } : {}),
    };
    return renderToStaticMarkup(createElement(BriefingRunBlock, {
      run: { ...digest, notable_total: 1, notable: [event] }, locale, cursorEventId: since.event_id,
      onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
    }));
  }

  test.each([
    ['en', 'Could not run: FileNotFoundError: missing shell'],
    ['zh', '无法运行：FileNotFoundError: missing shell'],
  ] as const)('names why a gate could not start instead of repeating its 127 exit (%s)', (locale, couldNotRun) => {
    const html = renderNotable(locale, 'FileNotFoundError: missing shell');
    expect(html).toContain('data-gate-environment-error="true"');
    expect(html).toContain(couldNotRun);
    expect(html).not.toContain(MESSAGES[locale].guided.briefing.exitCode(127));
    expect(html).not.toContain('FAIL (exit=127)');
  });

  test.each([
    ['en', 'Exit code 127'],
    ['zh', '退出码 127'],
  ] as const)('keeps the exit code and failure text of a normal command failure (%s)', (locale, exitCode) => {
    const html = renderNotable(locale);
    expect(html).not.toContain('data-gate-environment-error');
    expect(html).toContain(exitCode);
    expect(html).toContain('FAIL (exit=127)');
  });
});

describe('BriefingRunBlock auth-expired waiting', () => {
  test.each([
    ['en', 'Claude Code login has expired: run <code>claude auth login</code> in a terminal, then continue'],
    ['zh', 'Claude Code 登录已失效：请在终端运行 <code>claude auth login</code> 后点击「继续」'],
  ] as const)('shows the sign-in notice in %s', (locale, notice) => {
    const html = renderWaiting(locale, waitingItem({
      reason: 'auth_expired', provider: 'claude_sub', login_cmd: 'claude auth login', api_key_env: null,
    }));
    expect(html).toContain('data-auth-expired="true"');
    expect(html).toContain(notice);
  });

  test.each([
    ['en', 'my_custom_cli login has expired: sign in again, then continue'],
    ['zh', 'my_custom_cli 登录已失效：请重新登录后点击「继续」'],
  ] as const)('falls back to a generic sign-in notice without a command (%s)', (locale, notice) => {
    const html = renderWaiting(locale, waitingItem({
      reason: 'auth_expired', provider: 'my_custom_cli', login_cmd: null, api_key_env: null,
    }));
    expect(html).toContain('data-auth-expired="true"');
    expect(html).toContain(notice);
  });

  test('keeps an ordinary waiting item on its message', () => {
    const html = renderWaiting('en', waitingItem());
    expect(html).not.toContain('data-auth-expired');
    expect(html).toContain('The sign-in expired.');
  });
});

describe('BriefingRunBlock gate environment waiting', () => {
  test.each([
    ['en', 'The gate command npm test could not start (PermissionError: shell denied). Fix the cause, then continue.'],
    ['zh', '门禁命令 npm test 启动失败（PermissionError: shell denied），请排除故障后点击「继续」。'],
  ] as const)('shows the command and launch error to resolve (%s)', (locale, notice) => {
    const html = renderWaiting(locale, waitingItem({
      message: 'Raw gate notice',
      reason: 'gate_environment_error',
      command: 'npm test',
      environment_error: 'PermissionError: shell denied',
    }));

    expect(html).toContain('data-gate-environment-error="true"');
    expect(html).toContain(notice);
    expect(html).not.toContain('Raw gate notice');
  });
});

describe('BriefingRunBlock human interventions', () => {
  const interventions = {
    total: 4,
    by_category: {
      decision: 3,
      failure_action: 1,
      run_control: 0,
      outcome: 0,
      policy: 0,
      scope_extension: 0,
    },
    required_signoffs: 1,
  };

  function renderInterventions(
    locale: Locale,
    humanInterventions?: NonNullable<BriefingRunBlockProps['run']['human_interventions']>,
    humanApprovals?: number,
  ) {
    return renderToStaticMarkup(createElement(BriefingRunBlock, {
      run: {
        ...digest,
        ...(humanInterventions ? { human_interventions: humanInterventions } : {}),
        ...(humanApprovals !== undefined ? { human_approvals: humanApprovals } : {}),
      },
      locale, cursorEventId: since.event_id,
      onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
    }));
  }

  test('shows the total with only the non-zero categories and the exclusion note', () => {
    const html = renderInterventions('en', interventions);
    expect(html).toContain('Human interventions');
    expect(html).toContain('Human interventions 4 (decisions 3 · failure actions 1)');
    expect(html).toContain('Excludes files edited or Git commands run outside Studio');
    expect(html).not.toContain('run control');
    expect(html).not.toContain('rework or rollbacks');
    expect(html).not.toContain('policy changes');
    expect(html).not.toContain('scope extensions');
  });

  test('shows zero without a category breakdown', () => {
    const html = renderInterventions('en', {
      total: 0,
      by_category: {
        decision: 0, failure_action: 0, run_control: 0, outcome: 0, policy: 0, scope_extension: 0,
      },
      required_signoffs: 0,
    });
    const line = html.split('data-briefing-human-interventions="0">')[1]?.split('</p>')[0];
    expect(line).toBe('Human interventions 0 (fully unattended) · Excludes files edited or Git commands run outside Studio');
  });

  test('puts the interventions line ahead of the event and approval counts', () => {
    const html = renderInterventions('en', interventions, 2);
    expect(html.indexOf('data-briefing-human-interventions')).toBeGreaterThan(-1);
    expect(html.indexOf('data-briefing-human-interventions')).toBeLessThan(html.indexOf('data-briefing-count='));
    expect(html.indexOf('data-briefing-human-interventions')).toBeLessThan(html.indexOf('data-policy-count="human_approvals"'));
  });

  test('omits the line for a response without human_interventions and keeps approval activity', () => {
    const html = renderInterventions('en', undefined, 2);
    expect(html).not.toContain('Human interventions');
    expect(html).toContain('data-policy-count="human_approvals"');
    expect(html).toContain('<dt>Human approval</dt><dd>2</dd>');
  });

  test('localizes the label in zh', () => {
    const html = renderInterventions('zh', interventions);
    expect(html).toContain('人工介入');
    expect(html).toContain('不含在 Studio 外手动改文件或操作 Git');
    expect(html).not.toContain('Human interventions');
    expect(html).toContain('人工介入 4 次（决策 3 · 失败处置 1） · 不含在 Studio 外手动改文件或操作 Git');
  });

  test('renders null or NaN timestamps safely and keeps all 13 counts plus notable overflow', () => {
    const html = renderToStaticMarkup(createElement(BriefingRunBlock, {
      run: {
        ...digest,
        first_event_at: Number.NaN,
        last_event_at: null as unknown as number,
        notable_total: 4,
        notable: [{
          event_id: 1, type: 'task_failed', kind: 'task_failed',
          created_at: Number.NaN, milestone_id: 'M1', task_id: 'T1', message: 'ok', exit_code: null,
        }],
      },
      locale: 'en', cursorEventId: since.event_id,
      onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
    }));
    expect(html).toContain('data-briefing-run="run-plan-check"');
    expect(html.match(/data-briefing-count="/g)?.length).toBeGreaterThanOrEqual(13);
    expect(html).toContain('3');
  });
});
