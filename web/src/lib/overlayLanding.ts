import type { Route } from './hashRoute';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from './locationLanding';

export const LANDING_IDS = [
  'overlay.glossary',
  'overlay.glossary.term',
  'overlay.briefing',
  'overlay.memory',
  'overlay.inbox',
] as const;

type OverlayLandingId = typeof LANDING_IDS[number];
type OverlayOpenResult = Exclude<LandingResult, 'done'> | void;

export interface OverlayLandingOpeners {
  openGlossary(termId?: string): void;
  openBriefing(): void;
  openAssistantMemory(): OverlayOpenResult;
  openInbox(): 'pending' | void;
}

const OVERLAY_ROOTS: Record<OverlayLandingId, string> = {
  'overlay.glossary': 'dialog.glossary-drawer[open]',
  'overlay.glossary.term': 'dialog.glossary-drawer[open]',
  'overlay.briefing': 'dialog[data-briefing-dialog="true"][open]',
  'overlay.memory': 'dialog[data-assistant-memory-drawer="true"][open]',
  'overlay.inbox': '[data-decision-inbox-popover="true"]',
};

const glossaryTermRequests = new Set<(term: string) => void>();

/** Let the glossary re-select a term whose initialTermId prop has stayed the same. */
export function subscribeGlossaryTermRequests(request: (term: string) => void): () => void {
  glossaryTermRequests.add(request);
  return () => { glossaryTermRequests.delete(request); };
}

/** Register the five global overlay landings; return the unregister function for the owning effect. */
export function registerOverlayLandings({ openGlossary, openBriefing, openAssistantMemory, openInbox }: OverlayLandingOpeners): () => void {
  const openers: Record<OverlayLandingId, (term?: string) => OverlayOpenResult> = {
    'overlay.glossary': () => openGlossary(),
    'overlay.glossary.term': (term) => {
      openGlossary(term);
      if (term) glossaryTermRequests.forEach((request) => request(term));
    },
    'overlay.briefing': () => openBriefing(),
    'overlay.memory': () => openAssistantMemory(),
    'overlay.inbox': () => openInbox(),
  };

  let briefingRetry: ReturnType<typeof setTimeout> | undefined;
  const unregister = LANDING_IDS.map((id) => {
    const opened = new WeakSet<Route>();
    // The App owns these openers. Invoke them once per route while React opens the dialog.
    const openOnce = id !== 'overlay.memory' && id !== 'overlay.inbox';
    return registerLanding(id, ({ route, params, reason }) => {
      const term = id === 'overlay.glossary.term' ? params.term : undefined;
      if (!opened.has(route)) {
        const result = openers[id](term);
        if (result === 'unavailable') reason('needs_local');
        if (result) return result;
        if (openOnce) opened.add(route);
      }

      const root = typeof document === 'undefined' ? null : document.querySelector?.(OVERLAY_ROOTS[id]);
      if (!root) {
        // The existing briefing dialog does not publish a commit notification.
        if (id === 'overlay.briefing' && briefingRetry === undefined) {
          briefingRetry = setTimeout(() => {
            briefingRetry = undefined;
            notifyLandingData();
          }, 50);
        }
        return 'pending';
      }
      if (term && root.getAttribute('data-glossary-term') !== term) return 'pending';

      opened.delete(route);
      if (id === 'overlay.briefing') {
        clearTimeout(briefingRetry);
        briefingRetry = undefined;
      }
      highlightElement(root);
      return 'done';
    });
  });
  queueMicrotask(notifyLandingData);
  return () => {
    for (const stop of unregister) stop();
    clearTimeout(briefingRetry);
  };
}
