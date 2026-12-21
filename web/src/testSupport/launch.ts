import { act, createElement, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { onTestFinished, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import type { LaunchReadinessInput } from '../components/guided/launchReadiness';
import { stubTestDom, type TestNode } from './reactDom';

export const LAUNCH_NOW_SEC = 1_800_000_000;

export function launchInput(overrides: Partial<LaunchReadinessInput> = {}): LaunchReadinessInput {
  return {
    readiness: { state: 'ready', reasons: [] }, failed: false, checking: false,
    nowSec: LAUNCH_NOW_SEC, requiredProviders: ['codex_sub'], ...overrides,
  };
}

/** 每个用例创建一次，重复 render 保留组件状态。跨 portal 查找从 doc.body 开始。 */
export function launchDom() {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  onTestFinished(async () => {
    try {
      await act(async () => root.unmount());
    } finally {
      vi.unstubAllGlobals();
    }
  });
  const render = (children: ReactNode) => act(async () => {
    root.render(createElement(I18nProvider, { children }));
  });
  return { doc, render };
}

export function dispatch(target: TestNode, event: Event) {
  return act(async () => { target.dispatchEvent(event); await Promise.resolve(); });
}
