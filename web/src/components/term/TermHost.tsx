import { createContext, useContext, useEffect, useLayoutEffect, useState, type ComponentProps, type ReactNode } from 'react';
import { allocateMarks, type Candidate } from './allocate';
import { getKnownTermIds, isTermLensOn } from './termStore';

type Registration = Omit<Candidate, 'order'> & { element: HTMLElement };

function isHiddenElement(element: HTMLElement): boolean {
  if (element.closest?.('[hidden]')) return true;
  const dialog = element.closest?.('dialog') as HTMLDialogElement | null;
  return Boolean(dialog && !dialog.open && dialog.getAttribute?.('open') === null);
}

class TermRegistry {
  private entries = new Map<string, Registration>();
  private listeners = new Set<() => void>();
  private winners: ReadonlySet<string> = new Set();

  constructor(private stageTerms: readonly string[] = []) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  approved(key: string) { return this.winners.has(key); }

  register(entry: Registration) {
    this.entries.set(entry.key, entry);
    this.refresh();
    return () => {
      this.entries.delete(entry.key);
      this.refresh();
    };
  }

  refresh(stageTerms = this.stageTerms) {
    this.stageTerms = stageTerms;
    const visible = [...this.entries.values()].filter((entry) => !isHiddenElement(entry.element));
    const ordered = visible.sort((a, b) => {
      const position = a.element.compareDocumentPosition?.(b.element) ?? 0;
      if (position & 1) return 0;
      return (position & 4) ? -1 : (position & 2) ? 1 : 0;
    });
    const next = allocateMarks({
      candidates: ordered.map((entry, order) => ({ ...entry, order })),
      lensOn: isTermLensOn(), knownTermIds: getKnownTermIds(), stageTerms,
    });
    if (next.size === this.winners.size && [...next].every((key) => this.winners.has(key))) return;
    this.winners = next;
    this.listeners.forEach((notify) => notify());
  }
}

export const pageTermRegistry = new TermRegistry();
const HostContext = createContext(pageTermRegistry);
export function useTermRegistry() { return useContext(HostContext); }

type HostProps = { stageTerms?: readonly string[]; children?: ReactNode };

export function TermHostProvider({ stageTerms, children }: HostProps) {
  const [registry] = useState(() => new TermRegistry(stageTerms));
  // A parent's commit can reorder existing anchors without remounting them.
  useLayoutEffect(() => { registry.refresh(stageTerms ?? []); });
  useEffect(() => {
    if (typeof MutationObserver === 'undefined' || typeof document === 'undefined' || !document.documentElement) return;
    const observer = new MutationObserver(() => registry.refresh());
    observer.observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ['hidden', 'open'] });
    return () => observer.disconnect();
  }, [registry]);
  return <HostContext.Provider value={registry}>{children}</HostContext.Provider>;
}

export function TermHost({ stageTerms, children, ...props }: HostProps & ComponentProps<'div'>) {
  return <div {...props} data-term-host="true">
    <TermHostProvider stageTerms={stageTerms}>{children}</TermHostProvider>
  </div>;
}
