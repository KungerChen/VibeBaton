import { createContext, useEffect, useMemo, useState, type Dispatch } from 'react';
import type { BatonApiClient, CrossReviewSnapshot, RfcCheckHint } from '../../api/client';
import type { RfcReadinessResult } from '../../types/graph';
import {
  crossReviewConfirmationReducer, initialCrossReviewConfirmation,
  type CrossReviewConfirmationAction, type CrossReviewConfirmationState,
} from '../guided/crossReview';

interface CrossReviewLaunchState {
  confirmation: CrossReviewConfirmationState;
  /** Keep the server's offer available if the user dismisses its dialog. */
  updatedPlan: CrossReviewSnapshot | null;
}

export const initialCrossReviewLaunch: CrossReviewLaunchState = {
  confirmation: initialCrossReviewConfirmation, updatedPlan: null,
};

export function crossReviewLaunchReducer(state: CrossReviewLaunchState, action: CrossReviewConfirmationAction): CrossReviewLaunchState {
  const confirmation = crossReviewConfirmationReducer(state.confirmation, action);
  let updatedPlan = state.updatedPlan;
  if (action.type === 'serverPlanChanged') updatedPlan = action.snapshot;
  if (action.type === 'lineupChanged' || action.type === 'modeChanged' || action.type === 'ineligible') updatedPlan = null;
  return confirmation === state.confirmation && updatedPlan === state.updatedPlan ? state : { confirmation, updatedPlan };
}

export function needsCrossReviewConfirmation({ confirmation, updatedPlan }: CrossReviewLaunchState): boolean {
  return confirmation.status === 'confirming' || (updatedPlan !== null && !confirmation.enabled);
}

/** Shared by the workbench's start adapter and the launch card nested in Blueprint. */
export const CrossReviewLaunchContext = createContext<(CrossReviewLaunchState & {
  dispatch: Dispatch<CrossReviewConfirmationAction>;
  pendingSnapshot: CrossReviewSnapshot | null;
}) | null>(null);

export type SkipDecision =
  | { kind: 'advance' }
  | { kind: 'confirm'; missingSections: readonly string[] };

export function decideRfcSkip({ missing_sections }: Pick<RfcReadinessResult, 'missing_sections'>): SkipDecision {
  return missing_sections.length > 0
    ? { kind: 'confirm', missingSections: missing_sections }
    : { kind: 'advance' };
}

type HintsClient = Pick<BatonApiClient, 'getRfcCheckHints'>;
type CheckHints = readonly RfcCheckHint[] | null;

/** The panel supplies the action bar's visibility after the paste editor commits. */
export function useRfcCheckHints(client: HintsClient, path: string | null, panel: HTMLElement | null): CheckHints {
  const requests = useMemo(() => new Map<string, Promise<CheckHints>>(), [client]);
  const [result, setResult] = useState<{ client: HintsClient; path: string; hints: CheckHints }>();

  useEffect(() => {
    if (!path || !panel || typeof client.getRfcCheckHints !== 'function') return;
    let active = true;
    const load = () => {
      const cached = requests.get(path);
      // The paste editor owns readiness and mounts this element when its actions are available.
      if (!cached && !panel.querySelector?.('.rfc-step__draft-tools')) return;
      observer?.disconnect();
      const request = cached ?? client.getRfcCheckHints().then(({ commands }) => commands, () => null);
      requests.set(path, request);
      void request.then((hints) => {
        if (active) setResult({ client, path, hints });
      });
    };
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(load);
    observer?.observe(panel, { childList: true, subtree: true });
    load();
    return () => {
      active = false;
      observer?.disconnect();
    };
  }, [client, panel, path, requests]);

  return panel && result?.client === client && result.path === path ? result.hints : null;
}

export function carryRfcDraft(text: string): { text: string; token: string } {
  // A compact, deterministic FNV-1a token lets the session recognize the same draft after reload.
  let hash = 0xcbf29ce484222325n;
  for (const byte of new TextEncoder().encode(text)) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(byte)) * 0x100000001b3n);
  }
  return { text, token: `rfc:${hash.toString(16).padStart(16, '0')}` };
}
