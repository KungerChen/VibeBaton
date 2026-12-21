import { act, createElement, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { CliDriver } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { Button } from '../ui/button';
import { InstallConfirmPopover, type InstallConfirmPopoverProps } from './InstallConfirmPopover';

vi.mock('../ui/button', () => ({
  Button: vi.fn(({ children, variant, primary = variant === 'default', size: _size, ...props }: ComponentProps<typeof Button>) =>
    createElement('button', { ...props, 'data-primary': primary ? 'true' : undefined }, children)),
}));

const driver: CliDriver = {
  id: 'dsh',
  name: 'DSH',
  tier: 'official',
  binary: 'dsh',
  summary_en: 'DSH runs headless sessions.',
  summary_zh: 'DSH 运行无头会话。',
  prereq: ['node'],
  install_cmd: ['npm', 'install', '-g', '@deepseek-ai/dsh'],
  login_cmd: ['dsh'],
  official_url: 'https://www.npmjs.com/package/@deepseek-ai/dsh',
  command_template: ['dsh', '--patch', 'dsh-headless-opencode-go.patch.yml'],
  version_cmd: ['dsh', '--version'],
  provider_ids: ['dsh_opencode'],
  env_keys: ['OPENCODE_API_KEY'],
  auth_check_cmd: null,
};

const command = 'npm install -g @deepseek-ai/dsh';

function baseProps(overrides: Partial<InstallConfirmPopoverProps> = {}): InstallConfirmPopoverProps {
  return {
    title: MESSAGES.en.guided.m3.installConfirm.title,
    description: MESSAGES.en.guided.m3.installConfirm.description,
    command: driver.install_cmd,
    open: true,
    busy: false,
    onConfirm: vi.fn(),
    onCancel: vi.fn(),
    ...overrides,
  };
}

type KeyEventStub = { key?: string; target?: TestNode; preventDefault?: () => void; stopPropagation?: () => void };
type Listener = (event: KeyEventStub) => void;

interface FakeDocument {
  documentElement: { lang: string };
  title: string;
  body: TestNode;
  createElement(tag: string): TestNode;
  createElementNS(namespace: string, tag: string): TestNode;
  createTextNode(text: string): TestNode;
  addEventListener(type: string, listener: Listener, options?: boolean | AddEventListenerOptions): void;
  removeEventListener(type: string, listener: Listener, options?: boolean | EventListenerOptions): void;
}

class TestNode {
  readonly nodeType: number;
  readonly children: TestNode[] = [];
  readonly style: Record<string, string | number> = {};
  readonly attrs = new Map<string, string>();
  parentNode: TestNode | null = null;
  private classValue = '';

  constructor(
    readonly tagName: string,
    readonly ownerDocument: FakeDocument,
    public textContent = '',
  ) {
    this.nodeType = tagName === '#text' ? 3 : 1;
  }

  get className() {
    return this.classValue;
  }

  set className(value: string) {
    this.classValue = value;
    this.attrs.set('class', value);
  }

  get nodeValue() {
    return this.textContent;
  }

  set nodeValue(value: string) {
    this.textContent = value;
  }

  get text(): string {
    return this.textContent + this.children.map((child) => child.text).join('');
  }

  get isConnected(): boolean {
    return this.parentNode !== null;
  }

  addEventListener() {}

  removeEventListener() {}

  closest(selector: string): TestNode | null {
    const classes = selector.split(',').map((part) => part.trim()).filter((part) => part.startsWith('.'));
    let node: TestNode | null = this;
    while (node) {
      if (classes.some((part) => node?.className.split(/\s+/).includes(part.slice(1)))) return node;
      node = node.parentNode;
    }
    return null;
  }

  getBoundingClientRect() {
    return { top: 100, left: 100, right: 160, bottom: 120, width: 60, height: 20 };
  }

  setAttribute(name: string, value: string) {
    this.attrs.set(name, String(value));
    if (name === 'class') this.classValue = String(value);
  }

  removeAttribute(name: string) {
    this.attrs.delete(name);
    if (name === 'class') this.classValue = '';
  }

  getAttribute(name: string): string | null {
    return this.attrs.get(name) ?? null;
  }

  appendChild(child: TestNode) {
    this.insertBefore(child, null);
  }

  insertBefore(child: TestNode, sibling: TestNode | null) {
    const index = sibling ? this.children.indexOf(sibling) : this.children.length;
    this.children.splice(index, 0, child);
    child.parentNode = this;
  }

  removeChild(child: TestNode) {
    this.children.splice(this.children.indexOf(child), 1);
    child.parentNode = null;
  }

  contains(node: TestNode): boolean {
    return node === this || this.children.some((child) => child.contains(node));
  }

  find(tag: string, predicate?: (node: TestNode) => boolean): TestNode | undefined {
    if (this.tagName === tag && (!predicate || predicate(this))) return this;
    for (const child of this.children) {
      const match = child.find(tag, predicate);
      if (match) return match;
    }
    return undefined;
  }
}

let root: Root | undefined;

async function mount(
  locale: 'en' | 'zh',
  props: InstallConfirmPopoverProps,
): Promise<{
  container: TestNode;
  body: TestNode;
  captured: Set<string>;
  dispatch(type: string, event: KeyEventStub): void;
}> {
  const listeners = new Map<string, Set<Listener>>();
  const captured = new Set<string>();
  const documentObj: FakeDocument = {
    documentElement: { lang: '' },
    title: '',
    body: null as unknown as TestNode,
    createElement: (tag) => new TestNode(tag, documentObj),
    createElementNS: (_namespace, tag) => new TestNode(tag, documentObj),
    createTextNode: (text) => new TestNode('#text', documentObj, text),
    addEventListener(type, listener, options) {
      const bucket = listeners.get(type) ?? new Set<Listener>();
      bucket.add(listener);
      listeners.set(type, bucket);
      if (options === true || (typeof options === 'object' && options.capture)) captured.add(type);
    },
    removeEventListener(type, listener) {
      listeners.get(type)?.delete(listener);
    },
  };
  documentObj.body = new TestNode('BODY', documentObj);

  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', {
    innerWidth: 1024,
    innerHeight: 768,
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: { getItem: () => locale },
    addEventListener() {},
    removeEventListener() {},
  });
  vi.stubGlobal('document', documentObj);

  const container = new TestNode('DIV', documentObj);
  const renderer = createRoot(container as unknown as HTMLElement);
  root = renderer;
  await act(async () => {
    renderer.render(createElement(I18nProvider, {
      children: createElement(InstallConfirmPopover, props),
    }));
  });

  return {
    container,
    body: documentObj.body,
    captured,
    dispatch(type, event) {
      const bucket = listeners.get(type);
      if (!bucket?.size) throw new Error(`Missing ${type} listener`);
      for (const listener of bucket) listener(event);
    },
  };
}

afterEach(() => {
  try {
    if (root) act(() => root?.unmount());
  } finally {
    root = undefined;
    vi.mocked(Button).mockClear();
    vi.unstubAllGlobals();
  }
});

describe('InstallConfirmPopover', () => {
  test.each(['en', 'zh'] as const)('renders the exact registry command and localized copy in %s', async (locale) => {
    const copy = MESSAGES[locale].guided.m3.installConfirm;
    const harness = await mount(locale, baseProps({ title: copy.title, description: copy.description }));
    const dialog = harness.body.find('div', (node) => node.getAttribute('role') === 'dialog');

    expect(dialog).toBeDefined();
    expect(dialog?.getAttribute('role')).toBe('dialog');
    expect(dialog?.getAttribute('data-confirm-open')).toBe('true');
    expect(dialog?.getAttribute('aria-labelledby')).toBeTruthy();
    expect(dialog?.getAttribute('aria-describedby')).toBeTruthy();
    expect(harness.body.text).toContain(copy.title);
    expect(harness.body.text).toContain(copy.description);
    expect(harness.body.text).toContain(copy.command);
    expect(harness.body.text).toContain(copy.confirm);
    expect(harness.body.text).toContain(copy.cancel);
    expect(harness.body.find('code')?.textContent).toBe(command);
  });

  test('shows the title, description and command the caller supplies', async () => {
    const setup = MESSAGES.zh.guided.setup;
    const harness = await mount('zh', baseProps({
      title: setup.installPrereq('Node.js'), description: setup.prereqInstallNote,
      command: ['winget', 'install', '--id', 'OpenJS.NodeJS.LTS'],
    }));
    const title = harness.body.find('h2', (node) => node.className === 'guided-install-confirm__title');
    expect(title).toBeDefined();
    expect(title?.textContent).toBe('安装 Node.js');
    expect(harness.body.text).toContain(setup.prereqInstallNote);
    expect(harness.body.find('code')?.textContent).toBe('winget install --id OpenJS.NodeJS.LTS');
    expect(harness.body.text).not.toContain(MESSAGES.zh.guided.m3.installConfirm.title);
    expect(harness.body.text).not.toContain(MESSAGES.zh.guided.m3.installConfirm.description);
  });

  test('renders nothing and exposes no action while closed', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mount('en', baseProps({ open: false, onConfirm, onCancel }));

    expect(harness.body.children).toHaveLength(0);
    expect(harness.container.children).toHaveLength(0);
    expect(vi.mocked(Button)).not.toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  test('opening the confirmation starts nothing', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mount('en', baseProps({ onConfirm, onCancel }));

    expect(harness.body.find('div', (node) => node.getAttribute('role') === 'dialog')).toBeDefined();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  test('runs only after Confirm is clicked and never after Cancel', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const copy = MESSAGES.en.guided.m3.installConfirm;
    await mount('en', baseProps({ onConfirm, onCancel }));

    const buttons = vi.mocked(Button).mock.calls.map(([props]) => props);
    const confirm = buttons.find((props) => props.children === copy.confirm);
    const cancel = buttons.find((props) => props.children === copy.cancel);
    expect(confirm).toBeDefined();
    expect(cancel).toBeDefined();

    confirm?.onClick?.({} as never);
    expect(onConfirm).toHaveBeenCalledOnce();
    expect(onCancel).not.toHaveBeenCalled();

    cancel?.onClick?.({} as never);
    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  test('shows a parent-supplied failure as text without turning it into markup', async () => {
    const harness = await mount('en', baseProps({ error: 'EACCES <denied>' }));
    const copy = MESSAGES.en.guided.m3.installConfirm;
    const alert = harness.body.find('p', (node) => node.getAttribute('role') === 'alert');

    expect(alert).toBeDefined();
    expect(harness.body.text).toContain(copy.failed);
    expect(alert?.text).toContain('EACCES <denied>');
    expect(harness.body.find('denied')).toBeUndefined();
  });

  test('shows progress, marks the dialog busy, and disables confirmation while installing', async () => {
    const copy = MESSAGES.zh.guided.m3.installConfirm;
    const harness = await mount('zh', baseProps({ busy: true }));
    const dialog = harness.body.find('div', (node) => node.getAttribute('role') === 'dialog');

    expect(dialog?.getAttribute('aria-busy')).toBe('true');
    expect(harness.body.text).toContain(copy.installing);
    const buttons = vi.mocked(Button).mock.calls.map(([props]) => props);
    const confirm = buttons.find((props) => props.disabled === true);
    expect(confirm?.children).toBe(copy.installing);
  });

  test('Escape and outside clicks cancel, while clicks inside the popover do not', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mount('en', baseProps({ onConfirm, onCancel }));

    act(() => {
      harness.dispatch('keydown', { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() });
    });
    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).not.toHaveBeenCalled();

    const title = harness.body.find('h2');
    expect(title).toBeDefined();
    act(() => {
      harness.dispatch('pointerdown', { target: title });
    });
    expect(onCancel).toHaveBeenCalledOnce();

    act(() => {
      harness.dispatch('pointerdown', { target: new TestNode('DIV', harness.container.ownerDocument) });
    });
    expect(onCancel).toHaveBeenCalledTimes(2);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  test('Escape is caught before an enclosing dialog and does not reach it', async () => {
    const onCancel = vi.fn();
    const harness = await mount('en', baseProps({ onCancel }));
    const preventDefault = vi.fn();
    const stopPropagation = vi.fn();

    expect(harness.captured.has('keydown')).toBe(true);
    act(() => {
      harness.dispatch('keydown', { key: 'Enter', preventDefault, stopPropagation });
    });
    expect(preventDefault).not.toHaveBeenCalled();
    expect(stopPropagation).not.toHaveBeenCalled();

    act(() => {
      harness.dispatch('keydown', { key: 'Escape', preventDefault, stopPropagation });
    });
    expect(onCancel).toHaveBeenCalledOnce();
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(stopPropagation).toHaveBeenCalledOnce();
  });

  test('caps the panel width to the viewport without self-positioning', async () => {
    // The frontend dependencies omit @types/node, so type only the Node API used here.
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./InstallConfirmPopover.css', import.meta.url), 'utf8');
    expect(css).toContain('width: min(24rem, calc(100vw - 2rem));');
    expect(css).not.toMatch(/\.guided-install-confirm__panel\s*\{[^}]*position:\s*absolute/);
    expect(css).not.toMatch(/\.guided-install-confirm__panel\s*\{[^}]*z-index:/);
    expect(css).not.toContain('@media (max-width: 40rem)');
  });
});
