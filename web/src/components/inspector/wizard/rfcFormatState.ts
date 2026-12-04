import type { L0ModelOption, ModelCatalogEntry, RfcFormatResult } from '../../../api/client';
import type { Locale } from '../../../i18n/messages';
import type { BudgetProfile } from '../../../types/graph';

type FormatModelChoice =
  | { model: L0ModelOption; reason: null }
  | { model: null; reason: 'no_ready_model' };

/** Use the catalog tier and the L0 dropdown order. An unclassified model uses the standard tier. */
export function pickDefaultFormatModel(
  models: readonly L0ModelOption[],
  budgetProfile: BudgetProfile,
): FormatModelChoice {
  const tiers: ModelCatalogEntry['cost_tier'][] = budgetProfile === 'eco'
    ? ['eco', 'standard', 'flagship']
    : ['standard', 'eco', 'flagship'];
  for (const tier of tiers) {
    const model = models.find((option) => (option.cost_tier ?? 'standard') === tier && option.ready !== false);
    if (model) return { model, reason: null };
  }
  return { model: null, reason: 'no_ready_model' };
}

type FormatRequestState =
  | { status: 'idle' }
  | { status: 'formatting'; elapsedSeconds: number; originalSnapshot: string }
  | { status: 'failed'; error: string };

export interface RfcFormatState {
  workspaceId: string | null;
  editorText: string;
  request: FormatRequestState;
  /** Keep this state at the editor level so the preview survives when the action bar hides. */
  preview: { result: RfcFormatResult; originalSnapshot: string } | null;
  /** Restore uses the editor text captured at adoption, including edits made during formatting. */
  adoption: { originalSnapshot: string; previewText: string } | null;
  needsConfirm: boolean;
}

export type RfcFormatAction =
  | { type: 'start'; workspaceId: string; originalSnapshot: string }
  | { type: 'tick'; elapsedSeconds: number }
  | { type: 'succeed'; workspaceId: string; result: RfcFormatResult }
  | { type: 'fail'; workspaceId: string; error: string }
  | { type: 'adopt' }
  | { type: 'restore' }
  | { type: 'confirmRestore' }
  | { type: 'cancelRestore' }
  | { type: 'editorChanged'; text: string }
  | { type: 'workspaceChanged'; newId: string | null };

export function createRfcFormatState(workspaceId: string | null, editorText = ''): RfcFormatState {
  return {
    workspaceId,
    editorText,
    request: { status: 'idle' },
    preview: null,
    adoption: null,
    needsConfirm: false,
  };
}

/** On workspace changes the caller aborts the old request and stops dispatching its callbacks. */
export function formatReducer(state: RfcFormatState, action: RfcFormatAction): RfcFormatState {
  switch (action.type) {
    case 'start':
      if (state.workspaceId !== action.workspaceId || state.request.status === 'formatting') return state;
      return {
        ...state,
        editorText: action.originalSnapshot,
        request: { status: 'formatting', elapsedSeconds: 0, originalSnapshot: action.originalSnapshot },
      };
    case 'tick':
      if (state.request.status !== 'formatting') return state;
      return { ...state, request: { ...state.request, elapsedSeconds: action.elapsedSeconds } };
    case 'succeed':
    case 'fail':
      if (state.workspaceId !== action.workspaceId || state.request.status !== 'formatting') return state;
      if (action.type === 'fail') return { ...state, request: { status: 'failed', error: action.error } };
      return {
        ...state,
        request: { status: 'idle' },
        preview: { result: action.result, originalSnapshot: state.request.originalSnapshot },
      };
    case 'adopt': {
      const previewText = state.preview?.result.rfc_markdown;
      if (previewText === undefined || previewText === state.editorText) return state;
      return {
        ...state,
        editorText: previewText,
        adoption: { originalSnapshot: state.editorText, previewText },
        needsConfirm: false,
      };
    }
    case 'restore':
    case 'confirmRestore': {
      const { adoption } = state;
      if (!adoption || (action.type === 'confirmRestore' && !state.needsConfirm)) return state;
      if (action.type === 'restore' && state.editorText !== adoption.previewText) {
        return { ...state, needsConfirm: true };
      }
      return { ...state, editorText: adoption.originalSnapshot, adoption: null, needsConfirm: false };
    }
    case 'cancelRestore':
      return { ...state, needsConfirm: false };
    case 'editorChanged':
      return { ...state, editorText: action.text };
    case 'workspaceChanged':
      return state.workspaceId === action.newId ? state : createRfcFormatState(action.newId);
  }
}

export function downloadFilename(locale: Locale): string {
  return locale === 'zh' ? '整理后的 RFC.md' : 'formatted-rfc.md';
}
