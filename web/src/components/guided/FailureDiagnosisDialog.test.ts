import { act, createElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { RunDiagnosisEntry, RunDiagnosisResponse } from '../../api/diagnosis';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { diagnosisEntry, diagnosisFacts, diagnosisResponse } from '../../testSupport/diagnosisFixtures';
import { elements, mount, unmountAll } from '../../testSupport/reactDom';
import { Modal } from '../ui/Modal';
import { FailureDiagnosisDialog, type FailureDiagnosisDialogProps } from './FailureDiagnosisDialog';
import { L0ModelSwitcher } from './L0ModelSwitcher';

const REPORT = [
  '## Root cause',
  '',
  'The test `test_roles_keys` pins the keys.',
  '',
  '- First point',
  '- Second point',
  '',
  '| File | Line |',
  '| --- | --- |',
  '| tests/test_web_server.py | 645 |',
  '',
  '```python',
  'self.assertEqual(set(body), KEYS)',
  '```',
].join('\n');

const facts = () => diagnosisFacts({
  run: { created_at: 1764864000, finished_at: null },
  task: {
    allowed_paths: [],
    executions: [{ model: 'codex_sub:gpt-6.2-sol@max', duration_sec: 1043.5, cost_usd: null }],
    gate_receipts: [{ exit_code: 1, duration_sec: 31 }, { exit_code: 124, duration_sec: 1800, output_tail: 'Ran 40 tests' }],
  },
  extra: { milestones: [], tasks: [], failure_epoch: 2 },
});

const entry = (extra: Partial<RunDiagnosisEntry> = {}) => diagnosisEntry({ trigger: 'manual', ...extra });

const data = (current: RunDiagnosisEntry | null, extra: Partial<RunDiagnosisResponse> = {}) => diagnosisResponse(current, {
  facts: facts(),
  signals: { timed_out: true, exec_error: false, out_of_scope_tests: [], repeated_gate_failure: false },
  report_markdown: REPORT,
  chat: [
    { role: 'user', content: 'Is **this** the cause?' },
    { role: 'assistant', content: '### Yes\n\n- The `KEYS` set is pinned.', model: 'agy_sub:gemini-4-carbon@medium' },
  ],
  ...extra,
});

function props(extra: Partial<FailureDiagnosisDialogProps> = {}): FailureDiagnosisDialogProps {
  return {
    title: MESSAGES.en.guided.m3.diagnosis.dialog.title('abc123'), locale: 'en', data: data(entry()), load: 'ready',
    diagnosing: false, sending: false, error: null, returnFocusTo: { current: null },
    onRediagnose: vi.fn(), onSend: vi.fn(async () => true), onClose: vi.fn(), ...extra,
  };
}

function render(extra: Partial<FailureDiagnosisDialogProps> = {}) {
  return renderToStaticMarkup(createElement(FailureDiagnosisDialog, props(extra)));
}

function section(html: string, name: string): string {
  // The model switcher is a section of its own, so a section runs up to the next named one.
  return new RegExp(`data-section="${name}"[\\s\\S]*?(?=data-section="|$)`).exec(html)?.[0] ?? '';
}

describe('diagnosis dialog', () => {
  test('a call without a duration is distinct from a zero-duration call in the list and total', () => {
    const pack = facts();
    pack.failed_tasks[0].executions = [null, 0, 0.016].map((duration_sec, i) => ({
      model: `test:model${i}`, duration_sec, cost_usd: null,
    }));
    const html = section(render({ data: data(null, { facts: pack }) }), 'facts');
    expect(html).toContain('16ms + Not recorded');
    expect(html).toContain('test:model0 · Not recorded ·');
    expect(html).toContain('test:model1 · 0s ·');
    expect(html).toContain('test:model2 · 16ms ·');
  });

  test('is a wide modal with three sections in both locales', () => {
    for (const locale of ['en', 'zh'] as const satisfies readonly Locale[]) {
      const copy = MESSAGES[locale].guided.m3.diagnosis.dialog;
      const html = render({ locale, title: copy.title('abc123') });
      expect(html).toContain('modal__panel--wide');
      for (const text of [copy.title('abc123'), copy.factsTitle, copy.analysisTitle, copy.chatTitle, copy.readOnly]) {
        expect(html, locale).toContain(text);
      }
    }
  });

  test('facts come from the fact pack and stay out of the model section', () => {
    const html = render();
    const factsHtml = section(html, 'facts');
    const analysis = section(html, 'analysis');
    expect(factsHtml).toContain('M1-T02');
    expect(factsHtml).toContain('data-field="attempts">3<');
    expect(factsHtml).toContain('data-field="exit-codes">1, 124<');
    expect(factsHtml).toContain(MESSAGES.en.guided.m3.diagnosis.facts.anyPath);
    expect(factsHtml).toContain('Ran 40 tests');
    expect(factsHtml).toContain(new Date(1764864000 * 1000).toLocaleString('en-US'));
    expect(analysis).not.toContain('M1-T02');
    expect(analysis).not.toContain('Ran 40 tests');
    const copy = MESSAGES.en.guided.m3.diagnosis;
    expect(analysis).toContain(`${copy.caveat} · ${copy.analysisBy('agy_sub:gemini-4-carbon@medium')}`);
    expect(analysis).toContain(copy.dialog.avoidsFailedModel);
    expect(render({ data: data(entry({ heterogeneous: false })) })).toContain(copy.dialog.sameAsFailedModel);
  });

  test('renders the report and assistant replies as Markdown and user messages as plain text', () => {
    const html = render();
    const analysis = section(html, 'analysis');
    expect(analysis).toContain('<h2>Root cause</h2>');
    expect(analysis).toContain('<code>test_roles_keys</code>');
    expect(analysis).toMatch(/<ul><li>First point<\/li><li>Second point<\/li><\/ul>/);
    expect(analysis).toContain('<table class="markdown-view__table">');
    expect(analysis.replace(/<span data-code="\w+">([\s\S]*?)<\/span>/g, '$1')).toContain('<pre><code>self.assertEqual(set(body), KEYS)</code></pre>');
    for (const raw of ['## ', '| File', '```', '`test_roles_keys`']) expect(analysis).not.toContain(raw);
    const chat = section(html, 'chat');
    expect(chat).toContain('<h3>Yes</h3>');
    expect(chat).toContain('<code>KEYS</code>');
    expect(chat).toContain('Is **this** the cause?');
    expect(chat).not.toContain('<strong>this</strong>');
  });

  test('Send is the only primary button in every state', () => {
    const states: [string, Partial<FailureDiagnosisDialogProps>, number][] = [
      ['completed', {}, 1],
      ['sending', { sending: true }, 1],
      ['loading', { data: null, load: 'loading' }, 0],
      ['load error', { data: null, load: 'error' }, 0],
      ['running', { data: data(entry({ status: 'running', category: null })), diagnosing: true }, 0],
      ['failed', { data: data(entry({ status: 'failed', category: null, reason: 'provider_error' })) }, 0],
      ['superseded', { data: data(entry({ superseded: true })) }, 0],
      ['no diagnosis', { data: data(null) }, 0],
    ];
    for (const [name, extra, count] of states) {
      const html = render(extra);
      expect((html.match(/data-primary="true"/g) ?? []).length, name).toBe(count);
      if (count) expect(html, name).toMatch(/<button type="submit" data-primary="true"/);
    }
    // No action that changes the run is offered here.
    const html = render({ data: data(entry({ category: 'deterministic', recommended_action: {
      kind: 'retry_with_scope', task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'] } })) });
    for (const label of [MESSAGES.en.guided.m3.failed.retry, MESSAGES.en.guided.m3.diagnosis.retryWithScope(1)]) {
      expect(html).not.toContain(label);
    }
    expect(render({ data: data(entry({ superseded: true })) })).toContain(MESSAGES.en.guided.m3.diagnosis.superseded);
  });
});

describe('mounted diagnosis dialog', () => {
  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  async function mountDialog(extra: Partial<FailureDiagnosisDialogProps>) {
    let view: ReactNode = null;
    const full = props(extra);
    function Probe() { view = FailureDiagnosisDialog(full); return null; }
    const { unmount, render } = await mount(createElement(Probe));
    return { full, tree: () => elements(view), unmount, refresh: () => render(createElement(Probe)) };
  }

  test('loads the models, re-diagnoses with the chosen one, sends a question and gives focus back on close', async () => {
    const focus = vi.fn();
    const models = { models: [{ provider: 'two', model: 'second', effort: 'high', spec: 'two:second@high', label: 'Second' }],
      auto_selected: 'two:second@high' };
    const client = { getL0Models: vi.fn(async () => models) };
    const view = await mountDialog({ client, returnFocusTo: { current: { focus } as unknown as HTMLElement } });
    const switcher = view.tree().find((node) => node.type === L0ModelSwitcher);
    assert(switcher);
    expect(switcher.props).toMatchObject({ models: models.models, autoSelected: 'agy_sub:gemini-4-carbon@medium',
      label: MESSAGES.en.guided.m3.diagnosis.dialog.modelChoice, loading: false });
    await act(async () => { (switcher.props.onChange as (spec: string) => void)('two:second@high'); });
    const rediagnose = view.tree().find((node) => node.props.children === MESSAGES.en.guided.m3.diagnosis.dialog.rediagnose);
    assert(rediagnose);
    await act(async () => { (rediagnose.props.onClick as () => void)(); });
    expect(view.full.onRediagnose).toHaveBeenCalledWith('two:second@high');

    const input = view.tree().find((node) => node.type === 'textarea');
    assert(input);
    await act(async () => { (input.props.onChange as (event: unknown) => void)({ currentTarget: { value: ' Why? ' } }); });
    const form = view.tree().find((node) => node.type === 'form');
    assert(form);
    await act(async () => { (form.props.onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(view.full.onSend).toHaveBeenCalledWith('Why?');
    expect(view.tree().find((node) => node.type === 'textarea')?.props.value).toBe('');

    // Esc and the close button both go through the modal's onClose.
    expect(view.tree().find((node) => node.type === Modal)?.props.onClose).toBe(view.full.onClose);
    view.unmount();
    await Promise.resolve();
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  test('an unfinished question remains bound to its report when the diagnosis changes', async () => {
    const view = await mountDialog({});
    const input = () => view.tree().find(node => node.type === 'textarea')!.props;
    await act(async () => { (input().onChange as (event: unknown) => void)({ currentTarget: { value: 'Why?' } }); });
    view.full.data = data(entry());
    await view.refresh();
    expect(input().value).toBe('Why?');
    view.full.data = data(entry({ diagnosis_id: 'd2' }));
    await view.refresh();
    expect(input().value).toBe('');
    expect(view.full.onSend).not.toHaveBeenCalled();
  });

  test('a running diagnosis blocks another one', async () => {
    const view = await mountDialog({ diagnosing: true, data: data(entry({ status: 'running', category: null })) });
    const rediagnose = view.tree().find((node) => node.props.children === MESSAGES.en.guided.m3.diagnosis.dialog.rediagnose);
    expect(rediagnose?.props.disabled).toBe(true);
    expect(view.tree().some((node) => node.type === 'form')).toBe(false);
  });

  test('a failed refresh keeps the previous report read-only and labels the read action', async () => {
    const view = await mountDialog({ startStatus: 'loadFailed', load: 'error' });
    const refresh = view.tree().find(node => node.props.children === MESSAGES.en.guided.relay.failureRecovery.refresh);
    assert(refresh);
    expect(refresh.props.disabled).toBe(false);
    expect(view.tree().some(node => node.type === 'form')).toBe(false);
    expect(view.tree().some(node => node.props.children === MESSAGES.en.guided.m3.diagnosis.loadFailed)).toBe(true);
    await act(async () => { (refresh.props.onClick as () => void)(); });
    expect(view.full.onRediagnose).toHaveBeenCalledOnce();
  });

  test('switching client clears prior workspace models and selected model immediately', async () => {
    const modelsA = {
      models: [{ provider: 'wsA', model: 'alpha', effort: 'high', spec: 'wsA:alpha@high', label: 'Alpha' }],
      auto_selected: 'wsA:alpha@high',
    };
    const modelsB = {
      models: [{ provider: 'wsB', model: 'beta', effort: 'medium', spec: 'wsB:beta@medium', label: 'Beta' }],
      auto_selected: 'wsB:beta@medium',
    };
    let resolveB!: (result: typeof modelsB) => void;
    const clientA = { getL0Models: vi.fn(async () => modelsA) };
    const clientB = { getL0Models: vi.fn(() => new Promise<typeof modelsB>((resolve) => { resolveB = resolve; })) };
    const view = await mountDialog({ client: clientA });

    const switcher = () => {
      const node = view.tree().find((el) => el.type === L0ModelSwitcher);
      assert(node);
      return node;
    };
    expect(switcher().props.models).toEqual(modelsA.models);
    await act(async () => { (switcher().props.onChange as (spec: string) => void)('wsA:alpha@high'); });
    expect(switcher().props.selected).toBe('wsA:alpha@high');

    // Switch to clientB while clientB's getL0Models is still pending:
    // clientA's models and selection must not leak or be submitted for clientB.
    view.full.client = clientB;
    await view.refresh();
    expect(switcher().props.models).toEqual([]);
    expect(switcher().props.selected).toBeNull();
    const rediagnose = view.tree().find((node) => node.props.children === MESSAGES.en.guided.m3.diagnosis.dialog.rediagnose);
    assert(rediagnose);
    await act(async () => { (rediagnose.props.onClick as () => void)(); });
    expect(view.full.onRediagnose).toHaveBeenLastCalledWith(null);

    await act(async () => { resolveB(modelsB); });
    expect(switcher().props.models).toEqual(modelsB.models);
    expect(switcher().props.selected).toBeNull();
  });
});
