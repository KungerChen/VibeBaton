import { act, createElement, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { APPROVAL_GATES, APPROVAL_PRESETS, type ApprovalGate } from '../../policy/approvalPolicy';
import { collectElements, propsOf, resolveControlLabelText, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { ApprovalPolicyPicker, type ApprovalPolicyPickerProps } from './ApprovalPolicyPicker';

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function renderPicker(scope: ApprovalPolicyPickerProps['scope'], locale: Locale, disabled = false) {
  const document = new TestDocument();
  const window = Object.assign(new EventTarget(), {
    document, HTMLIFrameElement: class {}, localStorage: { getItem: () => locale },
  });
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', window);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  const onChange = vi.fn<(gates: ApprovalGate[]) => void>();

  function ControlledPicker() {
    const [gates, setGates] = useState<readonly ApprovalGate[]>(APPROVAL_PRESETS.smart_guard);
    return createElement(ApprovalPolicyPicker, {
      gates, scope, disabled,
      onChange(next) {
        onChange(next);
        setGates(next);
      },
    });
  }

  await act(async () => root!.render(createElement(I18nProvider, { children: createElement(ControlledPicker) })));
  const all = (predicate: (element: TestElement) => boolean) => collectElements(container, predicate);
  const radios = all((element) => element.tagName === 'INPUT' && propsOf(element).type === 'radio');
  const gates = all((element) => element.tagName === 'INPUT' && propsOf(element).type === 'checkbox');
  const current = () => all((element) => element.attributes.role === 'status')[0].textContent;
  return { all, container, radios, gates, current, onChange };
}

test('renders three presets and an expandable group of four named gates with final merge locked on', async () => {
  const { all, container, radios, gates, current } = await renderPicker('project', 'en');
  const copy = MESSAGES.en.approvalPolicy;
  const group = all((element) => element.attributes.role === 'radiogroup')[0];
  expect(resolveControlLabelText(group, container)).toBe(copy.projectTitle);
  expect(radios.map((input) => propsOf(input).value)).toEqual(Object.keys(APPROVAL_PRESETS));
  expect(new Set(radios.map((input) => propsOf(input).name)).size).toBe(1);
  expect(radios.filter((input) => input.checked).map((input) => propsOf(input).value)).toEqual(['smart_guard']);
  expect(container.textContent).toContain(copy.recommended);
  expect(current()).toContain(copy.presets.smart_guard);

  const [details] = all((element) => element.tagName === 'DETAILS');
  expect(details.open).toBe(false);
  const summary = all((element) => element.tagName === 'SUMMARY')[0];
  expect(summary.parentNode).toBe(details);
  expect(summary.textContent).toContain(copy.gateCount(2, 4));
  expect(gates.map((input) => propsOf(input).value)).toEqual([...APPROVAL_GATES]);
  expect(gates.every((input) => details.contains(input))).toBe(true);
  for (const [index, gate] of gates.entries()) {
    expect(resolveControlLabelText(gate, container)).toContain(copy.kindLabels[APPROVAL_GATES[index]]);
  }
  expect(gates.filter((input) => propsOf(input).disabled)).toEqual([gates[3]]);
  expect(gates[3].checked).toBe(true);
  expect(propsOf(gates[3]).onChange).toBeUndefined();
  expect(all((element) => element.hasAttribute('data-primary'))).toEqual([]);
});

test('emits canonical gates and derives custom and named presets from the current selection', async () => {
  const { radios, gates, current, onChange } = await renderPicker('run', 'en');
  const copy = MESSAGES.en.approvalPolicy;
  const stepByStep = radios[0];
  const taskScope = gates[0];
  const finalGateOnly = radios[2];

  await act(async () => (propsOf(stepByStep).onChange as () => void)());
  expect(onChange).toHaveBeenLastCalledWith([...APPROVAL_GATES]);
  expect(current()).toContain(copy.presets.step_by_step);

  async function setTaskScope(checked: boolean) {
    await act(async () => {
      (propsOf(taskScope).onChange as (event: { currentTarget: { checked: boolean } }) => void)({
        currentTarget: { checked },
      });
    });
  }

  await setTaskScope(false);
  expect(onChange).toHaveBeenLastCalledWith(['milestone_amendment', 'milestone_signoff', 'final_merge']);
  expect(current()).toContain(copy.presets.custom);
  expect(radios.some((input) => input.checked)).toBe(false);
  expect(gates[3].checked).toBe(true);

  await setTaskScope(true);
  expect(onChange).toHaveBeenLastCalledWith([...APPROVAL_GATES]);
  expect(current()).toContain(copy.presets.step_by_step);

  await act(async () => (propsOf(finalGateOnly).onChange as () => void)());
  expect(onChange).toHaveBeenLastCalledWith(['final_merge']);
  expect(gates.map((input) => input.checked)).toEqual([false, false, false, true]);
  expect(current()).toContain(copy.presets.final_gate_only);
});

test('keeps the gate summary available when the run picker is disabled and localized', async () => {
  const { all, container, gates, onChange } = await renderPicker('run', 'zh', true);
  const copy = MESSAGES.zh.approvalPolicy;
  const groups = all((element) => element.tagName === 'FIELDSET');
  expect(groups).toHaveLength(2);
  expect(groups.every((group) => propsOf(group).disabled === true)).toBe(true);
  expect(resolveControlLabelText(groups[0], container)).toBe(copy.runTitle);
  expect(container.textContent).toContain(copy.presets.smart_guard);
  expect(container.textContent).toContain(copy.required);
  expect(gates[3].checked).toBe(true);

  const [summary] = all((element) => element.tagName === 'SUMMARY');
  assert(summary);
  expect(summary.textContent).toContain(copy.gates);
  expect(onChange).not.toHaveBeenCalled();
});
