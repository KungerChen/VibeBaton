import { act, createElement, type ComponentProps } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { CliDriver } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, unmountAll, type TestElement } from '../../testSupport/reactDom';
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

async function mountPopover(locale: 'en' | 'zh', props: InstallConfirmPopoverProps) {
  const captured = new Set<string>();
  const { doc, container } = await mount(
    createElement(I18nProvider, { children: createElement(InstallConfirmPopover, props) }),
    {
      locale,
      setup: ({ doc }) => {
        const addEventListener = doc.addEventListener.bind(doc);
        doc.addEventListener = (type, listener, options) => {
          if (options === true || (typeof options === 'object' && options.capture)) captured.add(type);
          addEventListener(type, listener, options);
        };
      },
    },
  );
  const find = (tag: string, predicate: (node: TestElement) => boolean = () => true) =>
    collectElements(doc.body, (node) => node.tagName === tag.toUpperCase() && predicate(node))[0];
  return {
    doc,
    container,
    find,
    text: () => doc.body.textContent,
    captured,
    dispatch(type: string, init: Record<string, unknown> = {}) {
      const { target = doc.body, ...eventInit } = init;
      (target as TestElement).dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), eventInit));
    },
  };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.mocked(Button).mockClear();
});

describe('InstallConfirmPopover', () => {
  test.each(['en', 'zh'] as const)('renders the exact registry command and localized copy in %s', async (locale) => {
    const copy = MESSAGES[locale].guided.m3.installConfirm;
    const harness = await mountPopover(locale, baseProps({ title: copy.title, description: copy.description }));
    const dialog = harness.find('div', (node) => node.getAttribute('role') === 'dialog');

    expect(dialog).toBeDefined();
    expect(dialog?.getAttribute('role')).toBe('dialog');
    expect(dialog?.getAttribute('data-confirm-open')).toBe('true');
    expect(dialog?.getAttribute('aria-labelledby')).toBeTruthy();
    expect(dialog?.getAttribute('aria-describedby')).toBeTruthy();
    expect(harness.text()).toContain(copy.title);
    expect(harness.text()).toContain(copy.description);
    expect(harness.text()).toContain(copy.command);
    expect(harness.text()).toContain(copy.confirm);
    expect(harness.text()).toContain(copy.cancel);
    expect(harness.find('code')?.textContent).toBe(command);
  });

  test('shows the title, description and command the caller supplies', async () => {
    const setup = MESSAGES.zh.guided.setup;
    const harness = await mountPopover('zh', baseProps({
      title: setup.installPrereq('Node.js'), description: setup.prereqInstallNote,
      command: ['winget', 'install', '--id', 'OpenJS.NodeJS.LTS'],
    }));
    const title = harness.find('h2', (node) => node.className === 'guided-install-confirm__title');
    expect(title).toBeDefined();
    expect(title?.textContent).toBe('安装 Node.js');
    expect(harness.text()).toContain(setup.prereqInstallNote);
    expect(harness.find('code')?.textContent).toBe('winget install --id OpenJS.NodeJS.LTS');
    expect(harness.text()).not.toContain(MESSAGES.zh.guided.m3.installConfirm.title);
    expect(harness.text()).not.toContain(MESSAGES.zh.guided.m3.installConfirm.description);
  });

  test('renders nothing and exposes no action while closed', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mountPopover('en', baseProps({ open: false, onConfirm, onCancel }));

    expect(harness.doc.body.childNodes).toEqual([harness.container]);
    expect(harness.container.childNodes).toHaveLength(0);
    expect(vi.mocked(Button)).not.toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  test('opening the confirmation starts nothing', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mountPopover('en', baseProps({ onConfirm, onCancel }));

    expect(harness.find('div', (node) => node.getAttribute('role') === 'dialog')).toBeDefined();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  test('runs only after Confirm is clicked and never after Cancel', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const copy = MESSAGES.en.guided.m3.installConfirm;
    await mountPopover('en', baseProps({ onConfirm, onCancel }));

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
    const harness = await mountPopover('en', baseProps({ error: 'EACCES <denied>' }));
    const copy = MESSAGES.en.guided.m3.installConfirm;
    const alert = harness.find('p', (node) => node.getAttribute('role') === 'alert');

    expect(alert).toBeDefined();
    expect(harness.text()).toContain(copy.failed);
    expect(alert?.textContent).toContain('EACCES <denied>');
    expect(harness.find('denied')).toBeUndefined();
  });

  test('shows progress, marks the dialog busy, and disables confirmation while installing', async () => {
    const copy = MESSAGES.zh.guided.m3.installConfirm;
    const harness = await mountPopover('zh', baseProps({ busy: true }));
    const dialog = harness.find('div', (node) => node.getAttribute('role') === 'dialog');

    expect(dialog?.getAttribute('aria-busy')).toBe('true');
    expect(harness.text()).toContain(copy.installing);
    const buttons = vi.mocked(Button).mock.calls.map(([props]) => props);
    const confirm = buttons.find((props) => props.disabled === true);
    expect(confirm?.children).toBe(copy.installing);
  });

  test('Escape and outside clicks cancel, while clicks inside the popover do not', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const harness = await mountPopover('en', baseProps({ onConfirm, onCancel }));

    act(() => {
      harness.dispatch('keydown', { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() });
    });
    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).not.toHaveBeenCalled();

    const title = harness.find('h2');
    expect(title).toBeDefined();
    act(() => {
      harness.dispatch('pointerdown', { target: title });
    });
    expect(onCancel).toHaveBeenCalledOnce();

    act(() => {
      harness.dispatch('pointerdown', { target: harness.doc.body });
    });
    expect(onCancel).toHaveBeenCalledTimes(2);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  test('Escape is caught before an enclosing dialog and does not reach it', async () => {
    const onCancel = vi.fn();
    const harness = await mountPopover('en', baseProps({ onCancel }));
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
