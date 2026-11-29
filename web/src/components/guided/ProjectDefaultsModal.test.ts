import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import type { BudgetProfile, RoleConfig, RolesConfigResponse } from '../../types/graph';
import { ProjectDefaultsModal } from './ProjectDefaultsModal';

class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(public nodeType: number, public nodeName: string, public ownerDocument: TestDocument) {}
  appendChild(node: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.push(node);
    node.parentNode = this;
    return node;
  }
  removeChild(node: TestNode) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(this.childNodes.indexOf(before), 0, node);
    node.parentNode = this;
    return node;
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get textContent(): string {
    return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join('');
  }
  set textContent(value: string) {
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) {
      this.appendChild(this.ownerDocument.createTextNode(value));
    }
  }
  addEventListener() {}
  removeEventListener() {}
}

class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  open = false;
  constructor(tag: string, document: TestDocument) {
    super(1, tag.toUpperCase(), document);
    this.tagName = this.nodeName;
  }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  closest(selector: string): TestElement | null {
    if (selector === '[hidden]') {
      let cur: TestNode | null = this;
      while (cur instanceof TestElement) {
        if ('hidden' in cur.attributes) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    return null;
  }
  get options(): TestElement[] {
    return this.childNodes.flatMap((child) =>
      child instanceof TestElement ? (child.tagName === 'OPTION' ? [child] : child.options) : [],
    );
  }
  focus() { this.ownerDocument.activeElement = this; }
}

class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) {
    const node = new TestNode(3, '#text', this);
    node.nodeValue = value;
    return node;
  }
  addEventListener() {}
  removeEventListener() {}
}

function propsOf(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

function collectElements(node: TestNode, predicate: (el: TestElement) => boolean): TestElement[] {
  const found: TestElement[] = [];
  if (node instanceof TestElement && predicate(node)) found.push(node);
  for (const child of node.childNodes) {
    found.push(...collectElements(child, predicate));
  }
  return found;
}

function findAncestor(node: TestNode, predicate: (el: TestElement) => boolean): TestElement | null {
  let cur = node.parentNode;
  while (cur) {
    if (cur instanceof TestElement && predicate(cur)) return cur;
    cur = cur.parentNode;
  }
  return null;
}

function resolveControlLabelText(control: TestElement, rootNode: TestElement): string {
  const parts: string[] = [];
  const ariaLabel = control.attributes['aria-label'] ?? (propsOf(control)['aria-label'] as string | undefined);
  if (ariaLabel) parts.push(ariaLabel);

  const labelledBy = control.attributes['aria-labelledby'] ?? (propsOf(control)['aria-labelledby'] as string | undefined);
  if (labelledBy) {
    for (const id of labelledBy.split(/\s+/)) {
      const target = collectElements(rootNode, (el) => el.attributes.id === id)[0];
      if (target) parts.push(target.textContent);
    }
  }

  const wrappingLabel = findAncestor(control, (el) => el.tagName === 'LABEL');
  if (wrappingLabel) parts.push(wrappingLabel.textContent);

  const id = control.attributes.id ?? (propsOf(control).id as string | undefined);
  if (id) {
    for (const label of collectElements(rootNode, (el) => el.tagName === 'LABEL' && (el.attributes.for === id || propsOf(el).htmlFor === id))) {
      parts.push(label.textContent);
    }
  }

  const fieldset = findAncestor(control, (el) => el.tagName === 'FIELDSET');
  if (fieldset) {
    const legend = collectElements(fieldset, (el) => el.tagName === 'LEGEND')[0];
    if (legend) parts.push(legend.textContent);
  }

  return parts.join(' ').trim();
}

function buildRolesConfig(budget: BudgetProfile = 'balanced'): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    budget_profile: budget,
    providers: {
      claude_sub: { max_concurrency: 2, command: ['claude'] },
      codex_sub: { max_concurrency: 2, command: ['codex'] },
    },
    roles: {
      tactical_planner: { provider: 'claude_sub', model: 'sonnet@high', fallback: [] },
      critical_executor: { provider: 'codex_sub', model: 'gpt-6.2-sol@high', fallback: [] },
    },
    model_catalog: [
      { provider: 'claude_sub', model: 'sonnet@high', efforts: ['medium', 'high'], cost_tier: 'standard', ready: true, detail: '' },
      { provider: 'codex_sub', model: 'gpt-6.2-sol@high', efforts: ['medium', 'high', 'max'], cost_tier: 'flagship', ready: true, detail: '' },
    ],
  };
}

describe('ProjectDefaultsModal', () => {
  let root: Root | undefined;
  let container: TestElement;

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
  });

  async function mountModal({
    open = true,
    locale = 'en' as Locale,
    config = buildRolesConfig(),
  } = {}) {
    const document = new TestDocument();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document,
      HTMLIFrameElement: class HTMLIFrameElement {},
      localStorage: { getItem: () => locale },
    });

    const getRolesConfig = vi.fn(async () => structuredClone(config));
    const setBudgetProfile = vi.fn(async (profile: BudgetProfile) => ({
      budget_profile: profile,
      model_catalog: structuredClone(config.model_catalog),
    }));
    const updateRole = vi.fn(async (role: string, payload: { provider?: string; model: string }): Promise<RoleConfig> => ({
      provider: payload.provider ?? config.roles[role]?.provider ?? 'codex_sub',
      model: payload.model,
      fallback: [],
    }));

    const client = {
      getRolesConfig,
      setBudgetProfile,
      updateRole,
    } as unknown as Pick<BatonApiClient, 'getRolesConfig' | 'setBudgetProfile' | 'updateRole'>;

    const onClose = vi.fn();
    const onSaved = vi.fn();
    const onToast = vi.fn();

    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(
        createElement(I18nProvider, {
          children: createElement(ProjectDefaultsModal, {
            open,
            onClose,
            client: client as BatonApiClient,
            onSaved,
            onToast,
          }),
        }),
      );
    });

    return { client, getRolesConfig, setBudgetProfile, updateRole, onClose, onSaved, onToast };
  }

  test('loads roles config on open and renders budget choices and role rows', async () => {
    const { getRolesConfig } = await mountModal();
    expect(getRolesConfig).toHaveBeenCalledOnce();

    const text = container.textContent;
    expect(text).toContain(MESSAGES.en.projectDefaults.title);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.eco.label);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.balanced.label);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.max_quality.label);

    expect(
      text.includes('tactical_planner') || text.includes(translateRole('tactical_planner', 'en')),
    ).toBe(true);
    expect(
      text.includes('critical_executor') || text.includes(translateRole('critical_executor', 'en')),
    ).toBe(true);
  });

  test.each(['en', 'zh'] as const)('labels every interactive form control with projectDefaults.scope in %s', async (locale) => {
    await mountModal({ locale });
    const scope = MESSAGES[locale].projectDefaults.scope;
    const controls = collectElements(
      container,
      (el) => el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA',
    );
    expect(controls.length).toBeGreaterThanOrEqual(3);

    for (const control of controls) {
      const labelText = resolveControlLabelText(control, container);
      expect(
        labelText,
        `Control <${control.tagName.toLowerCase()}> missing scope "${scope}" in label "${labelText}"`,
      ).toContain(scope);
    }
  });

  test('changing budget profile calls client.setBudgetProfile and invokes onSaved', async () => {
    const { setBudgetProfile, onSaved } = await mountModal();

    const maxQualityRadio = collectElements(
      container,
      (el) => el.tagName === 'INPUT' && (el.attributes.value === 'max_quality' || propsOf(el).value === 'max_quality'),
    )[0];

    const budgetSelect = collectElements(
      container,
      (el) => el.tagName === 'SELECT' && el.options.some((opt) => (opt.attributes.value ?? propsOf(opt).value) === 'max_quality'),
    )[0];

    const maxQualityBtn = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent.includes(MESSAGES.en.budgetProfile.options.max_quality.label),
    )[0];

    if (maxQualityRadio) {
      const onChange = propsOf(maxQualityRadio).onChange as ((event: unknown) => void) | undefined;
      assert(onChange, 'Expected onChange on max_quality radio');
      await act(async () => {
        onChange({ currentTarget: { value: 'max_quality', checked: true }, target: { value: 'max_quality', checked: true } });
      });
    } else if (budgetSelect) {
      const onChange = propsOf(budgetSelect).onChange as ((event: unknown) => void) | undefined;
      assert(onChange, 'Expected onChange on budget select');
      await act(async () => {
        onChange({ currentTarget: { value: 'max_quality' }, target: { value: 'max_quality' } });
      });
    } else {
      assert(maxQualityBtn, 'Expected a budget control for max_quality');
      const onClick = propsOf(maxQualityBtn).onClick as (() => void) | undefined;
      assert(onClick, 'Expected onClick on max_quality button');
      await act(async () => { onClick(); });
    }

    expect(setBudgetProfile).toHaveBeenCalledWith('max_quality');
    expect(onSaved).toHaveBeenCalled();
  });

  test('saving a role row calls client.updateRole(role, { provider, model }) and invokes onSaved + onToast', async () => {
    const { updateRole, onSaved, onToast } = await mountModal();

    const saveButtons = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent.trim() === MESSAGES.en.projectDefaults.save,
    );
    expect(saveButtons.length).toBeGreaterThanOrEqual(2);

    const roleSaveBtn = saveButtons.find((btn) => {
      const row = findAncestor(
        btn,
        (el) => el.textContent.includes('critical_executor') || el.textContent.includes(translateRole('critical_executor', 'en')),
      );
      return Boolean(row && !row.textContent.includes(translateRole('tactical_planner', 'en')));
    }) ?? saveButtons[1];

    const rowContainer = findAncestor(
      roleSaveBtn,
      (el) => el.tagName === 'FORM' || el.tagName === 'TR' || el.tagName === 'DIV' || el.tagName === 'SECTION',
    );
    assert(rowContainer, 'Expected a row container around the role save button');

    const controlsInRow = collectElements(
      rowContainer,
      (el) => el.tagName === 'INPUT' || el.tagName === 'SELECT',
    );
    const modelControl = controlsInRow.find((el) => {
      const val = String(propsOf(el).value ?? el.value ?? '');
      const name = String(el.attributes.name ?? propsOf(el).name ?? '');
      return val.includes('gpt-6.2-sol') || name.toLowerCase().includes('model');
    });

    if (modelControl) {
      const onChange = propsOf(modelControl).onChange as ((event: unknown) => void) | undefined;
      if (onChange) {
        await act(async () => {
          onChange({ currentTarget: { value: 'gpt-6.2-sol@max' }, target: { value: 'gpt-6.2-sol@max' } });
        });
      }
    }

    const saveOnClick = propsOf(roleSaveBtn).onClick as (() => void) | undefined;
    const enclosingForm = findAncestor(roleSaveBtn, (el) => el.tagName === 'FORM');
    const formOnSubmit = enclosingForm ? (propsOf(enclosingForm).onSubmit as ((event: unknown) => void) | undefined) : undefined;

    await act(async () => {
      if (saveOnClick) {
        saveOnClick();
      } else if (formOnSubmit) {
        formOnSubmit({ preventDefault() {}, currentTarget: enclosingForm });
      } else {
        throw new Error('Expected either button onClick or form onSubmit on role save');
      }
    });

    expect(updateRole).toHaveBeenCalledWith('critical_executor', {
      provider: 'codex_sub',
      model: modelControl ? 'gpt-6.2-sol@max' : 'gpt-6.2-sol@high',
    });
    expect(onSaved).toHaveBeenCalled();
    expect(onToast).toHaveBeenCalled();
  });
});
