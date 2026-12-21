import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { QuestionCard, type QuestionCardProps } from './QuestionCard';
import { ASSISTANT_STRINGS } from './strings';
import type { QuestionView } from './types';

const workspace = { path: '/project', generation: 2 };
const copy = ASSISTANT_STRINGS.en.question;

const single: QuestionView = {
  groupId: 'group-1', workspacePath: workspace.path, workspaceGeneration: workspace.generation, status: 'pending',
  questions: [{ id: 'q_1', prompt: 'Which database?', allowCustom: true, options: [
    { id: 'opt_1', label: 'SQLite', recommended: true, description: 'One file' }, { id: 'opt_2', label: 'Postgres' },
  ] }],
};

const group: QuestionView = {
  ...single,
  questions: [
    single.questions[0],
    { id: 'q_2', prompt: 'Add tests?', allowCustom: false, options: [{ id: 'opt_1', label: 'Yes' }, { id: 'opt_2', label: 'No' }] },
    { id: 'q_3', prompt: 'Name it', allowCustom: true, options: [{ id: 'opt_1', label: 'core' }, { id: 'opt_2', label: 'main' }] },
  ],
};

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

function mount(props: Partial<QuestionCardProps> & { question: QuestionView }) {
  const { doc } = stubTestDom(() => ({ render() {}, unmount() {} }), { stubGlobal: vi.stubGlobal });
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const onSubmit = vi.fn();
  root = createRoot(container as unknown as HTMLElement);
  const render = (next: Partial<QuestionCardProps> = {}) => act(() => root!.render(createElement(QuestionCard, {
    locale: 'en', currentWorkspace: workspace, onSubmit, ...props, ...next,
  })));
  render();
  const find = (attribute: string, value?: string) => collectElements(container, (element) =>
    attribute in element.attributes && (value === undefined || element.attributes[attribute] === value));
  return { doc, container, onSubmit, render, find };
}

function click(element: TestElement) {
  act(() => (propsOf(element).onClick as () => void)());
}

function type(input: TestElement, value: string) {
  act(() => (propsOf(input).onChange as (event: unknown) => void)({ target: { value } }));
}

function key(element: TestElement, name: string, extra: Record<string, unknown> = {}, handler = 'onKeyDown') {
  const event = { key: name, target: element, defaultPrevented: false, altKey: false, ctrlKey: false, metaKey: false,
    keyCode: 0, nativeEvent: { isComposing: false }, preventDefault: vi.fn(), ...extra };
  act(() => (propsOf(element)[handler] as (event: unknown) => void)(event));
  return event;
}

function card(container: TestElement) {
  return collectElements(container, (element) => element.attributes['data-question-card'] === 'true')[0];
}

test('a single question hides the stepper and sends the clicked option at once', () => {
  const { container, onSubmit, find } = mount({ question: single });

  expect(find('data-question-step')).toHaveLength(0);
  expect(find('data-question-dot')).toHaveLength(0);
  expect(find('data-question-submit')).toHaveLength(0);
  expect(container.textContent).toContain(copy.recommended);
  expect(container.textContent).toContain('One file');

  click(find('data-question-option', 'opt_2')[0]);
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(onSubmit).toHaveBeenCalledWith([{ questionId: 'q_1', optionId: 'opt_2' }]);
  expect(find('data-question-option', 'opt_2')[0].attributes['aria-pressed']).toBe('true');
});

test('a single question sends custom text on Enter, but not while an IME is composing', () => {
  const { onSubmit, find } = mount({ question: single });
  const [input] = find('data-question-custom');
  const [send] = find('data-question-send');
  expect(send.attributes['aria-label']).toBe(ASSISTANT_STRINGS.en.send);
  expect(propsOf(send).disabled).toBe(true);

  type(input, '  DuckDB ');
  expect(propsOf(find('data-question-send')[0]).disabled).toBe(false);
  key(input, 'Enter', { nativeEvent: { isComposing: true } });
  key(input, 'Enter', { keyCode: 229 });
  expect(onSubmit).not.toHaveBeenCalled();

  const enter = key(input, 'Enter');
  expect(enter.preventDefault).toHaveBeenCalled();
  expect(onSubmit).toHaveBeenCalledWith([{ questionId: 'q_1', custom: '  DuckDB ' }]);
});

test('a single question sends custom text from the send button', () => {
  const { onSubmit, find } = mount({ question: single });
  type(find('data-question-custom')[0], 'DuckDB');
  click(find('data-question-send')[0]);
  expect(onSubmit).toHaveBeenCalledWith([{ questionId: 'q_1', custom: 'DuckDB' }]);
});

test('several questions step forward to the next unanswered one and send all answers together', () => {
  const { container, onSubmit, find } = mount({ question: group });
  const count = () => find('data-question-count')[0].textContent;
  const submit = () => find('data-question-submit')[0];

  expect(count()).toBe('1 / 3');
  expect(find('data-question-dot')).toHaveLength(3);
  expect(propsOf(find('data-question-step', 'previous')[0]).disabled).toBe(true);
  expect(propsOf(submit()).disabled).toBe(true);
  expect(submit().textContent).toBe('Submit answers (0/3)');

  click(find('data-question-option', 'opt_1')[0]);
  expect(onSubmit).not.toHaveBeenCalled();
  expect(count()).toBe('2 / 3');
  expect(container.textContent).toContain('Add tests?');
  expect(find('data-question-custom')).toHaveLength(0);

  // Skip ahead, answer the last question, then the card returns to the one left.
  click(find('data-question-step', 'next')[0]);
  expect(count()).toBe('3 / 3');
  click(find('data-question-option', 'opt_2')[0]);
  expect(count()).toBe('2 / 3');
  expect(find('data-question-dot').map((dot) => dot.attributes['data-answered'])).toEqual(['true', undefined, 'true']);
  expect(find('data-question-dot').map((dot) => dot.attributes['data-current'])).toEqual([undefined, 'true', undefined]);

  click(find('data-question-option', 'opt_2')[0]);
  expect(count()).toBe('2 / 3');
  expect(submit().textContent).toBe('Submit answers (3/3)');
  expect(propsOf(submit()).disabled).toBe(false);
  expect(onSubmit).not.toHaveBeenCalled();

  // Revisit the first question and change the answer before sending.
  click(find('data-question-step', 'previous')[0]);
  expect(count()).toBe('1 / 3');
  expect(find('data-question-option', 'opt_1')[0].attributes['aria-pressed']).toBe('true');
  click(find('data-question-option', 'opt_2')[0]);
  click(submit());
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(onSubmit).toHaveBeenCalledWith([
    { questionId: 'q_1', optionId: 'opt_2' },
    { questionId: 'q_2', optionId: 'opt_2' },
    { questionId: 'q_3', optionId: 'opt_2' },
  ]);
});

test('custom text answers a grouped question, keeps its draft and advances on Enter', () => {
  const { onSubmit, find } = mount({ question: group });
  const [input] = find('data-question-custom');
  const count = () => find('data-question-count')[0].textContent;

  type(input, 'DuckDB');
  expect(find('data-question-dot')[0].attributes['data-answered']).toBe('true');
  expect(count()).toBe('1 / 3');
  key(input, 'Enter', { nativeEvent: { isComposing: true } });
  expect(count()).toBe('1 / 3');
  key(input, 'Enter');
  expect(count()).toBe('2 / 3');

  click(find('data-question-option', 'opt_1')[0]);
  click(find('data-question-option', 'opt_1')[0]);
  click(find('data-question-step', 'previous')[0]);
  click(find('data-question-step', 'previous')[0]);
  expect(propsOf(find('data-question-custom')[0]).value).toBe('DuckDB');

  // Clearing the text withdraws the custom answer.
  type(find('data-question-custom')[0], '  ');
  expect(find('data-question-dot')[0].attributes['data-answered']).toBeUndefined();
  expect(propsOf(find('data-question-submit')[0]).disabled).toBe(true);
  type(find('data-question-custom')[0], 'DuckDB');
  click(find('data-question-submit')[0]);
  expect(onSubmit).toHaveBeenCalledWith([
    { questionId: 'q_1', custom: 'DuckDB' },
    { questionId: 'q_2', optionId: 'opt_1' },
    { questionId: 'q_3', optionId: 'opt_1' },
  ]);
});

test('arrow keys switch questions and move between options, but leave the text field alone', () => {
  const { container, doc, find } = mount({ question: group });
  const section = card(container);
  const count = () => find('data-question-count')[0].textContent;

  key(section, 'ArrowRight', { target: section });
  expect(count()).toBe('2 / 3');
  key(section, 'ArrowLeft', { target: section });
  expect(count()).toBe('1 / 3');
  key(section, 'ArrowLeft', { target: section });
  expect(count()).toBe('1 / 3');
  key(section, 'ArrowRight', { target: section, altKey: true });
  expect(count()).toBe('1 / 3');
  key(section, 'ArrowRight', { target: find('data-question-custom')[0] });
  expect(count()).toBe('1 / 3');

  const [first, second] = find('data-question-option');
  key(section, 'ArrowDown', { target: first });
  expect(doc.activeElement).toBe(second);
  key(section, 'ArrowUp', { target: first });
  expect(doc.activeElement).toBe(second);
  key(section, 'ArrowUp', { target: second });
  expect(doc.activeElement).toBe(first);
});

test('restores answers after a failed send and locks while sending, answered or elsewhere', () => {
  const answers = [{ questionId: 'q_1', custom: 'DuckDB' }, { questionId: 'q_2', optionId: 'opt_2' },
    { questionId: 'q_3', optionId: 'opt_1' }] as const;
  const { container, onSubmit, find, render } = mount({ question: { ...group, answers } });
  expect(find('data-question-dot').every((dot) => dot.attributes['data-answered'] === 'true')).toBe(true);
  expect(propsOf(find('data-question-custom')[0]).value).toBe('DuckDB');
  expect(propsOf(find('data-question-submit')[0]).disabled).toBe(false);

  render({ disabled: true });
  expect(propsOf(find('data-question-submit')[0]).disabled).toBe(true);
  expect(find('data-question-option').every((option) => propsOf(option).disabled)).toBe(true);

  render({ disabled: false, question: { ...group, answers, status: 'submitting' } });
  expect(container.textContent).toContain(copy.submitting);
  expect(find('data-question-submit')).toHaveLength(0);
  click(find('data-question-option', 'opt_1')[0]);
  expect(onSubmit).not.toHaveBeenCalled();
  // Reviewing the sent answers is still allowed.
  click(find('data-question-step', 'next')[0]);
  expect(find('data-question-count')[0].textContent).toBe('2 / 3');

  render({ question: { ...group, answers, status: 'answered' } });
  expect(container.textContent).toContain(copy.answered);

  render({ question: { ...group, answers }, currentWorkspace: { path: '/other', generation: 1 } });
  expect(container.textContent).toContain(copy.fromProject.replace('{project}', 'project'));
  expect(propsOf(find('data-question-submit')[0]).disabled).toBe(true);
});

test('stays inside narrow panels and uses no waiting-status colours', async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
  const css = readFileSync(new URL('./QuestionCard.css', import.meta.url), 'utf8');

  expect(css).not.toMatch(/--warning|--status-waiting/);
  expect(css).not.toMatch(/overflow-x\s*:|white-space\s*:\s*nowrap|min-width\s*:\s*(?!0[;\s])[\d.]+/);
  for (const selector of ['.assistant-question-card {', '.assistant-question-card__option {', '.assistant-question-card__input {']) {
    const body = css.slice(css.indexOf(selector)).split('}')[0];
    expect(body, selector).toContain('min-width: 0');
  }
  expect(css.slice(css.indexOf('.assistant-question-card {')).split('}')[0]).toContain('overflow-wrap: anywhere');
  expect(css.slice(css.indexOf('.assistant-question-card__stepper {')).split('}')[0]).toContain('min-width: 0');
  expect(css.slice(css.indexOf('.assistant-question-card__footer {')).split('}')[0]).toContain('flex-wrap: wrap');
});
