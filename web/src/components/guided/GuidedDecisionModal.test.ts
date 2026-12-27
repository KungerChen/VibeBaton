import { act, Children, createElement, isValidElement } from 'react';
import type { ComponentProps, ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError, type ApprovalPolicySnapshot, type OpenDecision } from '../../api/client';
import { collectElements, elements, mount as mountDom, unmountAll } from '../../testSupport/reactDom';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { ModelPicker, type ModelPickerProps } from '../ui/ModelPicker';
import {
  buildResolvePayload,
  cleanHumanPrompt,
  optionsFromEvent,
  toResolveRunRequest,
  useGuidedDecisionContent,
  type GuidedDecisionModalProps,
  type GuidedDecisionOption,
  type GuidedResolvePayload,
} from './GuidedDecisionModal';
import { waitingDecision } from './GuidedWorkbench';

const OPTIONS: GuidedDecisionOption[] = [
  {
    id: 'approve',
    label_en: 'Ship it',
    label_zh: '发布',
    hint_en: 'Merge the change.',
    hint_zh: '合并这次改动。',
  },
  {
    id: 'reject',
    label_en: 'Send it back',
    label_zh: '退回',
    hint_en: 'Ask the team for changes.',
    hint_zh: '请阵容继续修改。',
  },
];

const OPEN_DECISION: OpenDecision = {
  decision_id: 'decision-1',
  decision_kind: 'task_scope_amendment',
  milestone_id: 'M1',
  task_id: 'M2-T10',
  candidate_sha: 'a'.repeat(40),
};

const AUTH_OPEN_DECISION: OpenDecision = {
  ...OPEN_DECISION,
  decision_kind: 'general',
  reason: 'auth_expired',
  provider: 'claude_sub',
  login_cmd: 'claude auth login',
  api_key_env: null,
};

const ENV_OPEN_DECISION: OpenDecision = {
  ...OPEN_DECISION,
  decision_kind: 'general',
  reason: 'gate_environment_error',
  command: 'npm test',
  environment_error: 'FileNotFoundError: missing shell',
};

const STEP_BY_STEP_POLICY: ApprovalPolicySnapshot = {
  version: 4,
  preset: 'step_by_step',
  gates: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'],
};

const EXEMPT_POLICY: ApprovalPolicySnapshot = {
  version: 5,
  preset: 'smart_guard',
  gates: ['milestone_amendment', 'final_merge'],
};

let view: ReactNode;
let mounted: Awaited<ReturnType<typeof mountDom>> | undefined;

function Probe(props: GuidedDecisionModalProps): null {
  view = useGuidedDecisionContent(props);
  return null;
}

afterEach(() => {
  unmountAll();
  mounted = undefined;
  vi.unstubAllGlobals();
});

async function mount(props: GuidedDecisionModalProps): Promise<void> {
  const element = createElement(I18nProvider, { children: createElement(Probe, props) });
  if (mounted) await mounted.render(element);
  else mounted = await mountDom(element);
}

function findNode(predicate: (node: ReactElement<Record<string, unknown>>) => boolean): ReactElement<Record<string, unknown>> {
  const found = elements(view).find(predicate);
  assert(found, 'Expected the form to render a matching node');
  return found;
}

function markup(): string {
  return renderToStaticMarkup(createElement(I18nProvider, { children: view }));
}

function decisionProps(overrides: Partial<GuidedDecisionModalProps> = {}): GuidedDecisionModalProps {
  return {
    open: true,
    runId: 'run-42',
    taskId: 'M2-T10',
    question: 'The RFC needs your call on this task.',
    options: OPTIONS,
    onResolved: vi.fn(),
    locale: 'en',
    ...overrides,
  };
}

function sameKindCheckbox(): ReactElement<Record<string, unknown>> | undefined {
  return elements(view).find((node) => node.type === 'input' && node.props.type === 'checkbox');
}

async function chooseOption(value: string): Promise<void> {
  const option = elements(view).find((node) => node.type === 'input' && node.props.value === value);
  assert(option, `Expected the ${value} radio`);
  await act(async () => {
    (option.props as ComponentProps<'input'>).onChange!({} as never);
  });
}

async function toggleSameKind(checked = true): Promise<void> {
  const checkbox = sameKindCheckbox();
  assert(checkbox, 'Expected the same-kind checkbox');
  await act(async () => {
    (checkbox.props as ComponentProps<'input'>).onChange!({ currentTarget: { checked } } as never);
  });
}

async function submitDecision(): Promise<void> {
  const form = elements(view).find((node) => node.type === 'form');
  assert(form, 'Expected the decision form');
  const onSubmit = (form.props as ComponentProps<'form'>).onSubmit;
  assert(onSubmit, 'Expected the decision form submit handler');
  await act(async () => {
    onSubmit({ preventDefault() {} } as never);
  });
}

describe('buildResolvePayload', () => {
  test('builds the resolver payload and trims the note', () => {
    expect(buildResolvePayload('run-1', 'M1-T2', 'approve', '  Keep the friendly tone  ')).toEqual({
      runId: 'run-1',
      taskId: 'M1-T2',
      choice: 'approve',
      note: 'Keep the friendly tone',
    });
  });

  test('defaults an omitted note to an empty string', () => {
    expect(buildResolvePayload('run-1', 'M1-T2', 'reject')).toEqual({
      runId: 'run-1',
      taskId: 'M1-T2',
      choice: 'reject',
      note: '',
    });
  });

  test('adds typed decision guards and a fresh idempotency key', () => {
    const first = buildResolvePayload('run-1', 'M1-T2', 'approve', '  Reviewed  ', {
      decisionId: 'decision-1',
      expectedPolicyVersion: 3,
      autoApproveSameKind: true,
      source: 'policy_apply',
    });
    expect(first).toMatchObject({
      runId: 'run-1',
      taskId: 'M1-T2',
      choice: 'approve',
      note: 'Reviewed',
      decisionId: 'decision-1',
      expectedPolicyVersion: 3,
      autoApproveSameKind: true,
      source: 'policy_apply',
    });
    expect(first.idempotencyKey).toMatch(/^decision-/);

    const second = buildResolvePayload('run-1', 'M1-T2', 'approve', '', {
      decisionId: 'decision-1',
      expectedPolicyVersion: 3,
    });
    expect(second.idempotencyKey).not.toBe(first.idempotencyKey);
    expect(second.autoApproveSameKind).toBe(false);
    expect(second.source).toBeUndefined();
  });
});

describe('toResolveRunRequest', () => {
  test('builds the policy-aware resolveRun body', () => {
    expect(toResolveRunRequest({
      runId: 'run-1',
      taskId: 'M1-T2',
      choice: 'approve',
      note: 'Reviewed',
      decisionId: 'decision-1',
      expectedPolicyVersion: 3,
      idempotencyKey: 'decision-key',
      autoApproveSameKind: true,
      source: 'policy_apply',
    })).toEqual({
      decision: 'approve',
      note: 'Reviewed',
      decision_id: 'decision-1',
      expected_policy_version: 3,
      idempotency_key: 'decision-key',
      auto_approve_same_kind: true,
      source: 'policy_apply',
    });
  });

  test('leaves legacy submissions on the task endpoint', () => {
    expect(toResolveRunRequest({ runId: 'run-1', taskId: 'M1-T2', choice: 'reject', note: '' }))
      .toEqual({ decision: 'reject', note: '' });
  });
});

describe('optionsFromEvent', () => {
  test('falls back to approve and reject when the event carries no options', () => {
    const events = [
      undefined,
      null,
      {},
      { kind: 'human_attention_required', message: 'Human decision required' },
      { payload: { category: 'waiting_human', title: 'Human decision required' } },
      { payload_json: '{"category":"waiting_human"}' },
      { payload_json: '{not json' },
    ];
    for (const event of events) {
      expect(optionsFromEvent(event).map(({ id }) => id)).toEqual(['approve', 'reject']);
    }
  });

  test('maps bilingual options from event rows and decoded or JSON payloads', () => {
    expect(optionsFromEvent({ options: OPTIONS })).toEqual(OPTIONS);
    expect(optionsFromEvent({ payload: { category: 'waiting_human', options: OPTIONS } })).toEqual(OPTIONS);
    expect(optionsFromEvent({
      kind: 'human_attention_required',
      payload_json: JSON.stringify({ category: 'waiting_human', options: OPTIONS }),
    })).toEqual(OPTIONS);
  });

  test('drops choices the /resolve endpoint would reject, falling back to defaults when none remain', () => {
    expect(optionsFromEvent({
      options: [
        { id: 'retry', label_en: 'Retry' },
        { id: 'reject', label_en: 'Send it back' },
        { id: 'skip', label_en: 'Skip' },
      ],
    }).map(({ id }) => id)).toEqual(['reject']);
    expect(optionsFromEvent({ options: [{ id: 'retry', label_en: 'Retry' }] }).map(({ id }) => id))
      .toEqual(['approve', 'reject']);
  });

  test('skips malformed entries and fills missing translations', () => {
    expect(optionsFromEvent({
      options: [
        { id: '', label_en: 'Blank' },
        { id: ' approve ', label_en: ' Ship it ', hint_en: ' Merge. ' },
      ],
    })).toEqual([
      {
        id: 'approve',
        label_en: 'Ship it',
        label_zh: 'Ship it',
        hint_en: 'Merge.',
        hint_zh: 'Merge.',
      },
    ]);
  });
});

describe('GuidedDecisionModal', () => {
  test('a blocked milestone review goes only to a chosen model that did not write the code', async () => {
    const decision: OpenDecision = {
      ...OPEN_DECISION, task_id: null, decision_kind: 'general', reason: 'review_separation_unsatisfiable', purpose: 'review_retry',
      options: ['reassign_reviewer', 'waive_once', 'redo', 'abort'], blocked_reviewers: ['claude-opus-5-6'],
    };
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => undefined);
    const offer = (provider: string, model: string) => (
      { provider, model, label: model, family: '', efforts: ['medium', 'high'], default_effort: 'high' });
    await mount(decisionProps({
      taskId: '', question: '当前没有符合职责分离要求的模型。', options: optionsFromEvent(decision), openDecisions: [decision],
      resolver, loadReviewModels: async () => [offer('claude_sub', 'claude-opus-5-6'), offer('codex_sub', 'gpt-6.3-astra')],
    }));
    expect(markup()).toContain(MESSAGES.en.guided.decision.separationNotice);
    expect(markup()).not.toMatch(/当前没有|What this approval allows/);
    const submit = () => findNode((node) => node.type === Button && node.props.type === 'submit');
    await chooseOption('redo');
    expect(submit().props.disabled).toBe(false);
    await chooseOption('reassign_reviewer');
    expect(submit().props.disabled).toBe(true);
    const picker = findNode((node) => node.type === ModelPicker).props as unknown as ModelPickerProps;
    expect(picker.options.map((option) => [option.id, Boolean(picker.getOptionDisabledReason?.(option))]))
      .toEqual([['claude_sub:claude-opus-5-6', true], ['codex_sub:gpt-6.3-astra', false]]);
    await act(async () => { picker.onChange('codex_sub:gpt-6.3-astra'); });
    await submitDecision();
    expect(toResolveRunRequest(resolver.mock.calls[0][0])).toMatchObject({
      decision: 'reassign_reviewer', decision_id: 'decision-1', review_model: 'codex_sub:gpt-6.3-astra@high',
    });
  });

  test('switching runs clears previously loaded reviewers before loading the new run models', async () => {
    const decisionFor = (id: string): OpenDecision => ({
      ...OPEN_DECISION,
      decision_id: id,
      task_id: null,
      decision_kind: 'general',
      reason: 'review_separation_unsatisfiable',
      purpose: 'review_retry',
      options: ['reassign_reviewer', 'redo', 'abort'],
      blocked_reviewers: [],
    });
    const offer = (provider: string, model: string) => ({
      provider,
      model,
      label: model,
      family: '',
      efforts: ['high'],
      default_effort: 'high',
    });

    const firstDecision = decisionFor('decision-run-1');
    await mount(decisionProps({
      runId: 'run-1',
      taskId: '',
      options: optionsFromEvent(firstDecision),
      openDecisions: [firstDecision],
      loadReviewModels: async () => [offer('codex_sub', 'run-1-reviewer')],
    }));
    await chooseOption('reassign_reviewer');
    let picker = findNode((node) => node.type === ModelPicker).props as unknown as ModelPickerProps;
    expect(picker.options.map((option) => option.id)).toEqual(['codex_sub:run-1-reviewer']);

    let resolveRun2!: (options: ReturnType<typeof offer>[]) => void;
    const secondDecision = decisionFor('decision-run-2');
    await mount(decisionProps({
      runId: 'run-2',
      taskId: '',
      options: optionsFromEvent(secondDecision),
      openDecisions: [secondDecision],
      loadReviewModels: () => new Promise((resolve) => { resolveRun2 = resolve; }),
    }));
    await chooseOption('reassign_reviewer');
    picker = findNode((node) => node.type === ModelPicker).props as unknown as ModelPickerProps;
    expect(picker.options).toEqual([]);

    await act(async () => {
      resolveRun2([offer('claude_sub', 'run-2-reviewer')]);
      await Promise.resolve();
    });
    picker = findNode((node) => node.type === ModelPicker).props as unknown as ModelPickerProps;
    expect(picker.options.map((option) => option.id)).toEqual(['claude_sub:run-2-reviewer']);
  });

  test('a milestone that no model may fix names the way out', async () => {
    const decision: OpenDecision = {
      ...OPEN_DECISION, task_id: null, decision_kind: 'general', reason: 'review_separation_unsatisfiable',
      options: ['redo', 'abort'], blocked_reviewers: [],
    };
    await mount(decisionProps({ taskId: '', options: optionsFromEvent(decision), openDecisions: [decision] }));
    expect(markup()).toContain(MESSAGES.en.guided.decision.fixBlockedNotice);
  });

  test('renders highlighted question text and radio choice cards', async () => {
    await mount({
      open: true,
      runId: 'run-1',
      taskId: 'M2-T10',
      question: 'The RFC needs your call on this task.',
      options: OPTIONS,
      onResolved: vi.fn(),
      locale: 'en',
    });

    const copy = MESSAGES.en.guided.decision;
    const html = markup();
    expect(html).toContain(copy.noteLabel);
    expect(html).toContain(copy.submit);
    expect(html).toContain('role="radiogroup"');
    expect(html).toContain('type="radio"');
    const { doc, unmount } = await mountDom(view);
    try {
      const marks = collectElements(doc.body, (el) => el.className === 'term-mark');
      expect(marks.map((el) => [el.getAttribute('data-term-id'), el.textContent])).toEqual([['rfc', 'RFC']]);
    } finally {
      unmount();
    }
    expect(html).toContain(OPTIONS[0].label_en);
    expect(html).toContain(OPTIONS[0].hint_en);
    const submitButton = elements(view).find((node) => node.type === Button && node.props.type === 'submit');
    expect(submitButton?.props.disabled).toBe(true);
  });

  test('names the consequence of the selected option on the submit button', async () => {
    const copy = MESSAGES.en.guided.decision;
    const submitText = () => {
      const button = findNode((node) => node.type === Button && node.props.type === 'submit');
      return button.props.children;
    };
    await mount(decisionProps({ submitLabel: 'Reply to task M2-T10' }));
    expect(submitText()).toBe('Reply to task M2-T10');

    await chooseOption('approve');
    expect(submitText()).toBe(copy.submitApprove);

    await chooseOption('reject');
    expect(submitText()).toBe(copy.submitReject);
  });

  test('shows the blocker before the reviewer summary', async () => {
    await mount(decisionProps({
      context: { kind: 'general', summary: 'Reviewer summary text.' },
    }));
    const copy = MESSAGES.en.guided.decision;
    const html = markup();
    expect(html).not.toContain('guided-decision__intro');
    expect(html.indexOf(copy.blockerLabel)).toBeGreaterThan(-1);
    expect(html.indexOf(copy.progressLabel)).toBeGreaterThan(html.indexOf(copy.blockerLabel));
    expect(html.indexOf('guided-decision__summary')).toBeGreaterThan(html.indexOf('guided-decision__question'));
  });

  test('shows only the default approve/reject cards when no options are supplied', async () => {
    await mount({
      open: true,
      runId: 'run-1',
      taskId: 'M2-T10',
      question: 'The RFC needs your call on this task.',
      options: [],
      onResolved: vi.fn(),
      locale: 'en',
    });

    const html = markup();
    expect(html).toContain('Approve');
    expect(html).toContain('Reject');
    expect(html).not.toContain('Retry');
  });

  test('submits exactly one resolve payload and reports resolution once', async () => {
    let release!: () => void;
    const resolver = vi.fn(() => new Promise<unknown>((resolve) => {
      release = () => resolve({ ok: true });
    }));
    const onResolved = vi.fn();
    await mount({
      open: true,
      runId: 'run-42',
      taskId: 'M2-T10',
      question: 'The RFC needs your call on this task.',
      options: OPTIONS,
      onResolved,
      locale: 'en',
      resolver,
    });

    const approve = findNode((node) => node.type === 'input' && node.props.value === 'approve');
    const onChoice = (approve.props as ComponentProps<'input'>).onChange;
    assert(onChoice, 'Expected the approve radio change handler');
    await act(async () => {
      onChoice({} as never);
    });

    const textarea = findNode((node) => node.type === Textarea);
    const onNote = (textarea.props as ComponentProps<typeof Textarea>).onChange;
    assert(onNote, 'Expected the note change handler');
    await act(async () => {
      onNote({ currentTarget: { value: 'Keep the friendly tone' } } as never);
    });

    const form = findNode((node) => node.type === 'form');
    const onSubmit = (form.props as ComponentProps<'form'>).onSubmit;
    assert(onSubmit, 'Expected the decision form submit handler');
    const submitEvent = { preventDefault: vi.fn() } as never;

    await act(async () => {
      onSubmit(submitEvent);
    });
    expect(resolver).toHaveBeenCalledTimes(1);
    expect(resolver).toHaveBeenCalledWith({
      runId: 'run-42',
      taskId: 'M2-T10',
      choice: 'approve',
      note: 'Keep the friendly tone',
    });
    expect(onResolved).not.toHaveBeenCalled();

    await act(async () => {
      onSubmit(submitEvent);
    });
    expect(resolver).toHaveBeenCalledTimes(1);

    await act(async () => {
      release();
      await Promise.resolve();
    });
    expect(onResolved).toHaveBeenCalledTimes(1);
  });

  test('strips legacy machine prompt prefixes and renders structured Chinese context for PLAN_AMENDMENT', async () => {
    const rawPrompt = "Task(s) ['M1-T05'] in milestone M1 require human decision.\n"
      + 'M1-T05: 任务白名单仅允许新增 ooxml_*.json。完成计划要求的工作簿级覆盖需要授权修改测试适配器。';
    expect(cleanHumanPrompt(rawPrompt, 'M1-T05')).toBe(
      '任务白名单仅允许新增 ooxml_*.json。完成计划要求的工作簿级覆盖需要授权修改测试适配器。',
    );
    expect(cleanHumanPrompt('Milestone M1 reviewer requested PLAN_AMENDMENT: 调整里程碑边界')).toBe('调整里程碑边界');

    const decision = waitingDecision({
      run: { id: 'run-1', status: 'WAITING_HUMAN', human_prompt: rawPrompt },
      milestones: [{ id: 'M1', title: '存储契约与并发队列底座', status: 'RUNNING' }],
      tasks: [{
        id: 'M1-T05',
        milestone_id: 'M1',
        title: 'OOXML 编解码用例批量编写',
        status: 'WAITING_HUMAN',
        last_error: '任务白名单仅允许新增 ooxml_*.json。完成计划要求的工作簿级覆盖需要授权修改测试适配器。',
        spec_json: JSON.stringify({ allowed_paths: ['tests/cases/ooxml/ooxml_*.json'] }),
        last_review_json: JSON.stringify({
          verdict: 'PLAN_AMENDMENT',
          summary: '新增 14 个 ooxml_ 用例且 Ooxml suite 18/18 通过，超出现有 JSON 用例接口。',
          blocking_issues: [{
            file: 'DeskPilot.ps1',
            message: 'JSON 用例无法注入异构表头。',
            suggested_fix: '纳入 SelfTest Harness 或留待集成任务覆盖。',
          }],
        }),
      }],
      events: [
        { id: 1, task_id: 'M1-T05', kind: 'gate_receipt', payload_json: JSON.stringify({ passed: true }) },
        { id: 2, task_id: 'M1-T05', kind: 'plan_amendment_requested', message: '任务白名单仅允许新增 ooxml_*.json。' },
        { id: 3, task_id: 'M1-T05', kind: 'human_attention_required', message: rawPrompt, payload_json: JSON.stringify({ category: 'waiting_human' }) },
      ],
      quotas: [],
    });

    assert(decision, 'Expected waitingDecision to extract M1-T05');
    expect(decision.question).not.toContain("Task(s) ['M1-T05']");
    expect(decision.context).toMatchObject({
      kind: 'plan_amendment',
      taskTitle: 'OOXML 编解码用例批量编写',
      milestoneLabel: 'M1 · 存储契约与并发队列底座',
      gateStatus: 'passed',
      allowedPaths: ['tests/cases/ooxml/ooxml_*.json'],
    });

    await mount({
      open: true,
      runId: 'run-1',
      taskId: decision.taskId,
      question: decision.question,
      options: decision.options,
      context: decision.context,
      onResolved: vi.fn(),
      locale: 'zh',
    });
    const html = markup();
    expect(html).toContain('OOXML 编解码用例批量编写');
    expect(html).toContain('门禁已通过');
    expect(html).toContain('范围限制：任务需求超出允许修改的文件范围');
    expect(html).toContain('按当前白名单放行');
    expect(html).toContain('tests/cases/ooxml/ooxml_*.json');
    expect(html).not.toContain("Task(s) [&#x27;M1-T05&#x27;]");
  });

  test.each([
    ['en', AUTH_OPEN_DECISION, 'Claude Code login has expired: run <code>claude auth login</code> in a terminal, then continue'],
    ['zh', { ...AUTH_OPEN_DECISION, provider: 'anthropic_http', login_cmd: null, api_key_env: 'ANTHROPIC_API_KEY' },
      'Anthropic API 登录已失效：请检查 ANTHROPIC_API_KEY，再选「批准」'],
    ['en', { ...AUTH_OPEN_DECISION, provider: 'my_custom_cli', login_cmd: null, api_key_env: null },
      'my_custom_cli login has expired: sign in again, then continue'],
    ['zh', { ...AUTH_OPEN_DECISION, provider: 'my_custom_cli', login_cmd: null, api_key_env: null },
      'my_custom_cli 登录已失效：请重新登录，再选「批准」'],
  ] as const)('shows the sign-in notice of an auth-expired decision (%s)', async (locale, decision, notice) => {
    await mount(decisionProps({
      locale,
      openDecisions: [decision],
      approvalPolicy: STEP_BY_STEP_POLICY,
    }));
    const html = markup();
    expect(html).toContain('data-auth-expired="true"');
    expect(html).toContain(notice);
  });

  test.each([
    ['en', 'The gate command npm test could not start (FileNotFoundError: missing shell). Fix the cause, then continue.'],
    ['zh', '门禁命令 npm test 启动失败（FileNotFoundError: missing shell），请排除故障，再选「批准」。'],
  ] as const)('shows the gate environment error notice (%s)', async (locale, notice) => {
    await mount(decisionProps({
      locale,
      openDecisions: [ENV_OPEN_DECISION],
      approvalPolicy: STEP_BY_STEP_POLICY,
    }));
    const html = markup();
    expect(html).toContain('data-gate-environment-error="true"');
    expect(html).toContain(notice);
    expect(html).not.toContain('data-auth-expired');
  });

  test.each([
    ['en', 'Holds up 3 tasks in this milestone, plus 2 later milestones with 7 tasks.'],
    ['zh', '阻塞本里程碑 3 个任务，后续还有 2 个里程碑、7 个任务等待执行'],
  ] as const)('says how much work the task decision holds up, from the snapshot count of its own decision (%s)', async (locale, sentence) => {
    const decisionBlocking = {
      'decision-1': { in_milestone: 3, later_milestones: 2, later_tasks: 7 },
      'decision-2': { in_milestone: 9, later_milestones: 9, later_tasks: 9 },
    };
    await mount(decisionProps({ locale, openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY, decisionBlocking }));
    const html = markup();
    expect(html).toContain(`<p class="guided-decision__blocked" data-field="blocked">${sentence}</p>`);
    expect(html.match(/data-field="blocked"/g)).toHaveLength(1);
    // It reads before the choices, and the form still offers them.
    expect(html.indexOf('data-field="blocked"')).toBeLessThan(html.indexOf('role="radiogroup"'));
    expect(html.match(/type="radio"/g)).toHaveLength(2);
  });

  test.each([
    ['all three counts are zero', { 'decision-1': { in_milestone: 0, later_milestones: 0, later_tasks: 0 } }],
    ['the snapshot counts other decisions only', { 'decision-2': { in_milestone: 3, later_milestones: 2, later_tasks: 7 } }],
    ['the snapshot has no counts', undefined],
  ])('shows no blocked sentence when %s', async (_case, decisionBlocking) => {
    await mount(decisionProps({ openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY, decisionBlocking }));
    const html = markup();
    expect(html).not.toContain('data-field="blocked"');
    expect(html.match(/type="radio"/g)).toHaveLength(2);
  });

  test('a legacy decision without an open record shows no blocked sentence', async () => {
    await mount(decisionProps({ decisionBlocking: { 'decision-1': { in_milestone: 3, later_milestones: 2, later_tasks: 7 } } }));
    expect(markup()).not.toContain('data-field="blocked"');
  });

  test('leaves a decision without a reason on its ordinary copy', async () => {
    await mount(decisionProps({ openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY }));
    expect(markup()).not.toContain('data-auth-expired');
  });

  test('keeps the decision open and says still not signed in when the provider is not ready', async () => {
    let fail!: (reason: unknown) => void;
    const resolver = vi.fn((_payload: GuidedResolvePayload) => new Promise<unknown>((_resolve, reject) => {
      fail = reject;
    }));
    const onResolved = vi.fn();
    await mount(decisionProps({
      openDecisions: [AUTH_OPEN_DECISION],
      approvalPolicy: STEP_BY_STEP_POLICY,
      resolver,
      onResolved,
    }));
    await chooseOption('approve');
    await submitDecision();
    expect(resolver).toHaveBeenCalledOnce();

    await act(async () => {
      fail(new ApiError(409, 'Provider is still not ready', {
        code: 'PROVIDER_STILL_NOT_READY', provider: 'claude_sub', reason: 'not_authenticated',
        login_cmd: 'claude auth login', api_key_env: null,
      }));
      await Promise.resolve();
    });

    expect(markup()).toContain(MESSAGES.en.guided.decision.authExpired.stillNotReady);
    expect(onResolved).not.toHaveBeenCalled();
    expect(findNode((node) => node.type === Button && node.props.type === 'submit').props.disabled).toBe(false);
  });
});

describe('GuidedDecisionModal policy awareness', () => {
  test.each([
    ['task_scope_amendment', true],
    ['milestone_amendment', true],
    ['milestone_signoff', true],
    ['merge_conflict', false],
    ['general', false],
  ] as const)('shows the same-kind checkbox only for policy gate kinds (%s)', async (kind, visible) => {
    await mount(decisionProps({
      openDecisions: [{ ...OPEN_DECISION, decision_kind: kind }],
      approvalPolicy: STEP_BY_STEP_POLICY,
    }));

    const checkbox = sameKindCheckbox();
    expect(Boolean(checkbox)).toBe(visible);
    expect(markup().includes(MESSAGES.en.approvalPolicy.autoApproveSameKind)).toBe(visible);
    if (checkbox) expect(checkbox.props.checked).toBe(false);
  });

  test('submits the typed decision with policy version, idempotency key and same-kind opt-in', async () => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    const onResolved = vi.fn();
    await mount(decisionProps({
      openDecisions: [OPEN_DECISION],
      approvalPolicy: STEP_BY_STEP_POLICY,
      resolver,
      onResolved,
    }));

    await chooseOption('approve');
    await toggleSameKind(true);
    await submitDecision();
    await act(async () => { await Promise.resolve(); });

    expect(resolver).toHaveBeenCalledTimes(1);
    const payload = resolver.mock.calls[0][0];
    expect(payload).toMatchObject({
      runId: 'run-42',
      taskId: 'M2-T10',
      choice: 'approve',
      note: '',
      decisionId: 'decision-1',
      expectedPolicyVersion: 4,
      autoApproveSameKind: true,
    });
    expect(payload.idempotencyKey).toMatch(/^decision-/);
    expect(payload.source).toBeUndefined();
    expect(onResolved).toHaveBeenCalledTimes(1);
  });

  test('handles a 409 by refreshing state, showing the conflict and never submitting twice', async () => {
    let fail!: (reason: unknown) => void;
    const resolver = vi.fn((_payload: GuidedResolvePayload) => new Promise<unknown>((_resolve, reject) => {
      fail = reject;
    }));
    const onConflict = vi.fn();
    const onResolved = vi.fn();
    const props = decisionProps({
      openDecisions: [OPEN_DECISION],
      approvalPolicy: STEP_BY_STEP_POLICY,
      resolver,
      onConflict,
      onResolved,
    });
    await mount(props);

    await chooseOption('approve');
    await toggleSameKind();
    await submitDecision();
    expect(resolver).toHaveBeenCalledTimes(1);

    await act(async () => {
      fail(new ApiError(409, 'The decision changed', { code: 'RUN_STATE_CONFLICT', policy_version: 5 }));
      await Promise.resolve();
    });

    const submitButton = findNode((node) => node.type === Button && node.props.type === 'submit');
    expect(submitButton.props.disabled).toBe(true);
    expect(sameKindCheckbox()?.props.checked).toBe(false);
    expect(markup()).toContain(MESSAGES.en.approvalPolicy.decisionChanged);
    await submitDecision();
    await mount({ ...props, approvalPolicy: EXEMPT_POLICY });

    expect(resolver).toHaveBeenCalledTimes(1);
    expect(onConflict).toHaveBeenCalledTimes(1);
    expect(onResolved).not.toHaveBeenCalled();
    expect(markup()).toContain(MESSAGES.en.approvalPolicy.decisionChanged);
    expect(markup()).toContain(MESSAGES.en.approvalPolicy.applyPolicyAndContinue(1));
  });

  test('swaps the only primary button to apply the exempting policy and submits source policy_apply', async () => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({
      openDecisions: [
        OPEN_DECISION,
        { ...OPEN_DECISION, decision_id: 'decision-2', decision_kind: 'milestone_signoff', task_id: null },
        { ...OPEN_DECISION, decision_id: 'decision-3', decision_kind: 'merge_conflict', task_id: 'M2-T11' },
      ],
      approvalPolicy: EXEMPT_POLICY,
      newlyExemptDecisionIds: ['decision-1', 'decision-2', 'decision-3', 'already-closed'],
      resolver,
    }));

    const copy = MESSAGES.en.approvalPolicy;
    const html = markup();
    expect(html).toMatch(new RegExp(`<button[^>]*data-primary="true"[^>]*>${copy.applyPolicyAndContinue(2)}</button>`));
    expect(html).toContain(copy.effects.task_scope_amendment);
    expect(html).toContain(copy.effects.milestone_signoff);
    expect(html).toContain(MESSAGES.en.guided.decision.exemptLead(5));
    expect(html).not.toContain('type="radio"');
    expect(html).not.toContain(copy.autoApproveSameKind);
    expect(html.match(/data-primary="true"/g)).toHaveLength(1);

    await submitDecision();
    await act(async () => { await Promise.resolve(); });

    const requests = resolver.mock.calls.map(([payload]) => toResolveRunRequest(payload));
    expect(requests).toEqual(['decision-1', 'decision-2'].map((id) => ({
      decision: 'approve',
      note: '',
      decision_id: id,
      expected_policy_version: 5,
      idempotency_key: expect.any(String),
      auto_approve_same_kind: false,
      source: 'policy_apply',
    })));
    expect(requests[0].idempotency_key).not.toBe(requests[1].idempotency_key);
  });

  test('starts unchecked when a new decision replaces the previous one on the same task', async () => {
    const props = decisionProps({ openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY });
    await mount(props);
    await chooseOption('approve');
    await toggleSameKind();
    expect(sameKindCheckbox()?.props.checked).toBe(true);

    await mount({ ...props, openDecisions: [{ ...OPEN_DECISION, decision_id: 'replacement' }] });

    expect(sameKindCheckbox()?.props.checked).toBe(false);
    expect(findNode((node) => node.type === Button && node.props.type === 'submit').props.disabled).toBe(true);
  });

  test('posts the guarded body and fetches the latest run when the default resolver receives a 409', async () => {
    const replacement = { ...OPEN_DECISION, decision_id: 'replacement' };
    const fetchRun = vi.fn<typeof fetch>(async (url) => {
      if (url === '/api/health') return Response.json({ status: 'ok' });
      if (url === '/api/runs/run-42/resolve') {
        return Response.json({ code: 'RUN_STATE_CONFLICT', error: 'Decision closed' }, { status: 409 });
      }
      if (url === '/api/runs/run-42') {
        return Response.json({ approval_policy: EXEMPT_POLICY, open_decisions: [replacement] });
      }
      throw new Error(`Unexpected request to ${url}`);
    });
    vi.stubGlobal('fetch', fetchRun);

    const onResolved = vi.fn();
    await mount(decisionProps({
      openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY, onResolved,
    }));
    await chooseOption('approve');
    await toggleSameKind();
    await submitDecision();

    const requests = fetchRun.mock.calls.filter(([url]) => url !== '/api/health');
    expect(requests.map(([url, init]) => [url, init?.method])).toEqual([
      ['/api/runs/run-42/resolve', 'POST'],
      ['/api/runs/run-42', 'GET'],
    ]);
    expect(JSON.parse(String(requests[0][1]?.body))).toEqual({
      decision: 'approve',
      note: '',
      decision_id: 'decision-1',
      expected_policy_version: 4,
      idempotency_key: expect.stringMatching(/^decision-/),
      auto_approve_same_kind: true,
    });
    expect(markup()).toContain(MESSAGES.en.approvalPolicy.decisionChanged);
    expect(findNode((node) => node.type === Button && node.props.type === 'submit').props.disabled).toBe(true);
    expect(onResolved).not.toHaveBeenCalled();
  });

  test('reuses the key for an unchanged retry and generates a key for a different choice', async () => {
    const resolver = vi.fn<NonNullable<GuidedDecisionModalProps['resolver']>>()
      .mockRejectedValue(new Error('Connection closed'));
    await mount(decisionProps({ openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY, resolver }));
    await chooseOption('approve');
    await toggleSameKind();
    await submitDecision();
    await submitDecision();
    await chooseOption('reject');
    await submitDecision();

    const [first, retry, reject] = resolver.mock.calls.map(([payload]) => payload);
    expect(retry).toEqual(first);
    expect(reject).toMatchObject({ choice: 'reject', autoApproveSameKind: false });
    expect(reject.idempotencyKey).not.toBe(first.idempotencyKey);
  });

  test('keeps at most one primary button across normal, secondary and exempt states', async () => {
    const cases: Array<{ props: Partial<GuidedDecisionModalProps>; expected: number }> = [
      { props: { openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY }, expected: 1 },
      { props: { openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY, primary: false }, expected: 0 },
      {
        props: {
          openDecisions: [OPEN_DECISION],
          approvalPolicy: EXEMPT_POLICY,
          newlyExemptDecisionIds: [OPEN_DECISION.decision_id],
        },
        expected: 1,
      },
      {
        props: {
          openDecisions: [{ ...OPEN_DECISION, decision_kind: 'merge_conflict' }],
          approvalPolicy: STEP_BY_STEP_POLICY,
        },
        expected: 1,
      },
    ];

    for (const { props, expected } of cases) {
      await mount(decisionProps(props));
      expect(markup().match(/data-primary="true"/g) ?? []).toHaveLength(expected);
      unmountAll();
      mounted = undefined;
    }
  });
});

describe('GuidedDecisionModal plan_signoff', () => {
  test.each(['en', 'zh'] as const)('uses its own title, choices and button text, without the same-kind opt-in (%s)', async (locale) => {
    const plan = MESSAGES[locale].guided.decision.planSignoff;
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({
      locale,
      openDecisions: [{ ...OPEN_DECISION, decision_kind: 'plan_signoff' }],
      approvalPolicy: STEP_BY_STEP_POLICY,
      resolver,
    }));

    const html = markup();
    expect(html).toContain('data-decision-kind="plan_signoff"');
    for (const text of [plan.title, plan.approve, plan.approveHint, plan.reject, plan.rejectHint]) expect(html).toContain(text);
    for (const text of [OPTIONS[0].label_en, OPTIONS[0].label_zh, MESSAGES[locale].approvalPolicy.autoApproveSameKind]) {
      expect(html).not.toContain(text);
    }
    expect(sameKindCheckbox()).toBeUndefined();

    const submitText = () => findNode((node) => node.type === Button).props.children;
    await chooseOption('approve');
    expect(submitText()).toBe(plan.approve);
    await chooseOption('reject');
    expect(submitText()).toBe(plan.reject);
    await submitDecision();
    expect(resolver).toHaveBeenCalledOnce();
    expect(resolver.mock.calls[0][0]).toMatchObject({ choice: 'reject', decisionId: 'decision-1', autoApproveSameKind: false });
  });
});

describe('GuidedDecisionModal approval purposes (AC29)', () => {
  const DIGEST = 'd'.repeat(64);
  const PATHS: OpenDecision = {
    ...OPEN_DECISION,
    decision_kind: 'task_scope_amendment',
    purpose: 'repair_paths',
    cycle: 1,
    candidate_id: 'cand-1',
    repair_paths_digest: DIGEST,
    repair_paths: {
      baseline: {
        candidate: {
          node: { run_id: 'run-42', node_kind: 'task', target_id: 'M2-T10' }, cycle: 1, candidate_id: 'cand-1',
          base_sha: 'b'.repeat(40), candidate_sha: 'a'.repeat(40), tree_sha: 'c'.repeat(40), repair_contract: 1,
        },
        round: 1,
      },
      missing: [
        { issue_id: 'B002', operation: 'rename', path: 'src/old.ts', reason: 'Move the parser' },
        { issue_id: 'B002', operation: 'rename', path: 'src/new.ts', reason: 'Move the parser' },
        { issue_id: 'B003', operation: 'create', path: 'tests/<script>x</script>.ts', reason: '[link](javascript:alert(1)) **bold**' },
      ],
    },
  };

  test.each([
    ['review_retry', 'general'], ['review_auth', 'general'], ['scope_amendment', 'task_scope_amendment'],
    ['repair_paths', 'task_scope_amendment'], ['merge_conflict', 'merge_conflict'], ['milestone_signoff', 'milestone_signoff'],
    ['plan_signoff', 'plan_signoff'],
  ] as const)('states what a %s approval continues, in both locales', async (purpose, kind) => {
    for (const locale of ['en', 'zh'] as const) {
      await mount(decisionProps({ locale, openDecisions: [{ ...PATHS, purpose, decision_kind: kind }], approvalPolicy: STEP_BY_STEP_POLICY }));
      const block = findNode((node) => node.props['data-field'] === 'purpose');
      expect(block.props['data-purpose']).toBe(purpose);
      expect(markup()).toMatch(locale === 'zh' ? /本次批准的用途/ : /What this approval allows/);
      expect(markup().includes('data-field="repair-paths"')).toBe(purpose === 'repair_paths');
    }
  });

  test('a decision without a purpose keeps the ordinary card', async () => {
    await mount(decisionProps({ openDecisions: [OPEN_DECISION], approvalPolicy: STEP_BY_STEP_POLICY }));
    expect(markup()).not.toContain('data-field="purpose"');
  });

  test('lists every requested path as text and echoes the digest only on approve', async () => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({ openDecisions: [PATHS], approvalPolicy: STEP_BY_STEP_POLICY, resolver }));
    const html = markup();
    expect(html.match(/data-operation="rename"/g)).toHaveLength(2);
    expect(html).toContain('src/old.ts');
    expect(html).toContain('src/new.ts');
    // Paths and reasons from the server are plain text: no element, no link, no markdown.
    expect(html).toContain('tests/&lt;script&gt;x&lt;/script&gt;.ts');
    expect(html).toContain('[link](javascript:alert(1)) **bold**');
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('href=');
    // Exact grants are never approved for the same kind in bulk.
    expect(sameKindCheckbox()).toBeUndefined();

    await chooseOption('approve');
    await submitDecision();
    const requests = resolver.mock.calls.map(([payload]) => toResolveRunRequest(payload));
    expect(requests[0]).toMatchObject({ decision: 'approve', decision_id: 'decision-1', repair_paths_digest: DIGEST, auto_approve_same_kind: false });
  });

  test('a reject never carries the digest', async () => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({ openDecisions: [PATHS], approvalPolicy: STEP_BY_STEP_POLICY, resolver }));
    await chooseOption('reject');
    await submitDecision();
    expect(toResolveRunRequest(resolver.mock.calls[0][0])).not.toHaveProperty('repair_paths_digest');
  });

  test.each([
    ['no digest', { repair_paths_digest: undefined }],
    ['no file list', { repair_paths: undefined }],
    ['an empty file list', { repair_paths: { ...PATHS.repair_paths!, missing: [] } }],
  ])('without confirmation data (%s) only reject stays possible', async (_label, patch) => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({ openDecisions: [{ ...PATHS, ...patch }], approvalPolicy: STEP_BY_STEP_POLICY, resolver }));
    expect(markup()).toContain('data-field="repair-paths-missing"');
    await chooseOption('approve');
    const submit = findNode((node) => node.type === Button && node.props.type === 'submit');
    expect(submit.props.disabled).toBe(true);
    await submitDecision();
    expect(resolver).not.toHaveBeenCalled();
    await chooseOption('reject');
    await submitDecision();
    expect(resolver.mock.calls.map(([payload]) => payload.choice)).toEqual(['reject']);
  });

  test('applying an exempting policy skips exact path grants', async () => {
    const resolver = vi.fn(async (_payload: GuidedResolvePayload) => ({ ok: true }));
    await mount(decisionProps({
      openDecisions: [PATHS, { ...OPEN_DECISION, decision_id: 'decision-2', task_id: 'M2-T11' }],
      approvalPolicy: EXEMPT_POLICY,
      resolver,
    }));
    // The focused grant is not exempt, so the person answers it directly.
    expect(markup()).toContain('type="radio"');
    expect(markup()).not.toContain(MESSAGES.en.approvalPolicy.applyPolicyAndContinue(1));
    await mount(decisionProps({
      taskId: 'M2-T11',
      openDecisions: [PATHS, { ...OPEN_DECISION, decision_id: 'decision-2', task_id: 'M2-T11' }],
      approvalPolicy: EXEMPT_POLICY,
      resolver,
    }));
    await submitDecision();
    expect(resolver.mock.calls.map(([payload]) => payload.decisionId)).toEqual(['decision-2']);
  });
});
