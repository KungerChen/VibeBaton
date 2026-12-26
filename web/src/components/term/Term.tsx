import { useId, useLayoutEffect, useRef, useSyncExternalStore, type ReactNode } from 'react';
import { GLOSSARY_INDEX_BY_ID } from '../../data/glossary';
import { isInsideForbiddenZone } from './matcher';
import { useTermRegistry } from './TermHost';
import { useUnknownTerm } from './termStore';

type Props = { id: string; children?: ReactNode; explicit?: boolean };

function Anchor({ id, children, explicit = true }: Props) {
  const registry = useTermRegistry();
  const key = useId();
  const ref = useRef<HTMLSpanElement>(null);
  const approved = useSyncExternalStore(registry.subscribe, () => registry.approved(key), () => false);
  useLayoutEffect(() => {
    const element = ref.current;
    if (element && !isInsideForbiddenZone(element)) return registry.register({ key, termId: id, explicit, element });
  }, [registry, key, id, explicit]);
  return <span ref={ref} {...(approved && {
    className: 'term-mark', 'data-term-id': id, tabIndex: 0, role: 'button', 'aria-haspopup': 'dialog' as const,
  })}>{children}</span>;
}

export function Term({ id, children, explicit }: Props) {
  const enabled = useUnknownTerm(id);
  if (!enabled || GLOSSARY_INDEX_BY_ID[id]?.id !== id) return <>{children}</>;
  return <Anchor id={id} explicit={explicit}>{children}</Anchor>;
}
