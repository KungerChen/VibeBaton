import { describe, expect, test } from 'vitest';
import labHostSource from '../lab/LabHost.tsx?raw';
import { canOpenModalDialog } from './Modal';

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
