import { act, Children, createElement, isValidElement } from 'react';
import type { ComponentProps, ReactElement, ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements } from '../../testSupport/reactDom';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { Modal } from '../ui/Modal';
import {
  buildResolvePayload,
  cleanHumanPrompt,
  GuidedDecisionModal,
  optionsFromEvent,
  type GuidedDecisionModalProps,
  type GuidedDecisionOption,
} from './GuidedDecisionModal';
import { waitingDecision } from './GuidedWorkbench';

vi.mock('../ui/Modal', () => ({ Modal: vi.fn(() => null) }));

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
    hint_zh: '请团队继续修改。',
  },
];

function elements(node: ReactNode): ReactElement<Record<string, unknown>>[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)]
    : []);
}

function createTestRoot(): Root {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {} });
  const container = { nodeType: 1, tagName: 'DIV', ownerDocument: null, addEventListener() {} };
  return createRoot(container as unknown as HTMLElement);
}

let root: Root | undefined;

afterEach(() => {
  try {
    act(() => root?.unmount());
  } finally {
    root = undefined;
    vi.unstubAllGlobals();
    vi.mocked(Modal).mockClear();
  }
});

async function mount(props: GuidedDecisionModalProps): Promise<void> {
  root = createTestRoot();
  await act(async () => {
    root!.render(createElement(I18nProvider, { children: createElement(GuidedDecisionModal, props) }));
  });
}

function modalContent(): ReactNode {
  return vi.mocked(Modal).mock.lastCall?.[0].children;
}

function findNode(predicate: (node: ReactElement<Record<string, unknown>>) => boolean): ReactElement<Record<string, unknown>> {
  const found = elements(modalContent()).find(predicate);
  assert(found, 'Expected the modal to render a matching node');
  return found;
}

function markup(): string {
  return renderToStaticMarkup(createElement(I18nProvider, { children: modalContent() }));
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
    expect(vi.mocked(Modal).mock.lastCall?.[0].title).toBe(copy.title);
    expect(html).toContain(copy.intro);
    expect(html).toContain(copy.noteLabel);
    expect(html).toContain(copy.submit);
    expect(html).toContain('role="radiogroup"');
    expect(html).toContain('type="radio"');
    const doc = new TestDocument();
    const questionRoot = createRoot(doc.body as unknown as HTMLElement);
    try {
      await act(async () => { questionRoot.render(modalContent()); });
      const marks = collectElements(doc.body, (el) => el.className === 'term-mark');
      expect(marks.map((el) => [el.getAttribute('data-term-id'), el.textContent])).toEqual([['rfc', 'RFC']]);
    } finally {
      act(() => questionRoot.unmount());
    }
    expect(html).toContain(OPTIONS[0].label_en);
    expect(html).toContain(OPTIONS[0].hint_en);
    const submitButton = elements(modalContent()).find((node) => node.type === Button && node.props.type === 'submit');
    expect(submitButton?.props.disabled).toBe(true);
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
    expect(html).toContain('自动自测已通过');
    expect(html).toContain('范围限制：任务要求超出了本任务允许修改的文件范围');
    expect(html).toContain('按当前文件范围继续放行');
    expect(html).toContain('tests/cases/ooxml/ooxml_*.json');
    expect(html).not.toContain("Task(s) [&#x27;M1-T05&#x27;]");
  });
});
