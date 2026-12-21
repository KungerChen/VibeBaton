// 原生 close 补偿浏览器绕过 cancel 的关闭，拒绝时原框重新置顶。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { hasActiveOverlay } from '../../lib/overlay';
import { stubTestDom } from '../../testSupport/reactDom';
import { describe, expect, test, vi } from 'vitest';
import labHostSource from '../lab/LabHost.tsx?raw';
import { Modal, canOpenModalDialog } from './Modal';

type FakeDialog = Pick<HTMLDialogElement, 'open'> & Partial<Pick<HTMLDialogElement, 'closest'>>;

function fakeDialog(overrides: { open?: boolean; hiddenAncestor?: boolean; withoutClosest?: boolean } = {}): FakeDialog {
  return {
    open: overrides.open ?? false,
    ...(overrides.withoutClosest
      ? {}
      : { closest: (selector: string) => (selector === '[hidden]' && overrides.hiddenAncestor ? ({} as Element) : null) }),
  };
}

describe('canOpenModalDialog', () => {
  test('allows showModal only when open, not already open, and not inside [hidden]', () => {
    expect(canOpenModalDialog(true, fakeDialog())).toBe(true);
    expect(canOpenModalDialog(true, fakeDialog({ withoutClosest: true }))).toBe(true);
    expect(canOpenModalDialog(true, fakeDialog({ hiddenAncestor: true }))).toBe(false);
    expect(canOpenModalDialog(true, fakeDialog({ open: true }))).toBe(false);
    expect(canOpenModalDialog(false, fakeDialog())).toBe(false);
    expect(canOpenModalDialog(true, null)).toBe(false);
  });
});

describe('LabHost overlay gating', () => {
  test('gates Lab modals and tour behind active so hidden Lab never opens a modal over the workbench', () => {
    expect(labHostSource).toMatch(/<QuickStartModal\b[\s\S]*?open=\{active\s*&&/);
    expect(labHostSource).toMatch(/<ImportTransferModal\b[\s\S]*?open=\{active\s*&&/);
    expect(labHostSource).toMatch(/<ExportRecipeModal\b[\s\S]*?open=\{active\s*&&/);
    expect(labHostSource).toMatch(/\{active\s*&&[\s\S]*?<GuidedTourOverlay\b/);
  });
});

test.each([false, true])('原生 close 与栈同步，允许关闭为 %s', async (allow) => {
  const { root, container } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const close = vi.fn(() => allow);
  try {
    await act(async () => root.render(createElement(Modal, { open: true, title: 'Test', children: null, onClose: close })));
    const dialog = container.querySelectorAll('dialog')[0];
    expect(dialog.open).toBe(true);
    dialog.close();
    dialog.dispatchEvent(new Event('close'));
    expect(close).toHaveBeenCalledOnce();
    expect(hasActiveOverlay()).toBe(!allow);
    expect(dialog.open).toBe(!allow);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('keeps the open attribute in sync without native showModal', async () => {
  const { root, container } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const render = (open: boolean) => act(async () => root.render(
    createElement(Modal, { open, title: 'Test', children: null, onClose: vi.fn() })));
  try {
    await render(false);
    const dialog = container.querySelectorAll('dialog')[0];
    Object.defineProperty(dialog, 'showModal', { value: undefined });
    await render(true);
    expect(dialog.getAttribute('open')).toBe('');
    await render(false);
    expect(dialog.getAttribute('open')).toBeNull();
    expect(hasActiveOverlay()).toBe(false);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
