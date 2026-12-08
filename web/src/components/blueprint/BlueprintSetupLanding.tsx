import { useEffect, useRef, type ReactNode } from 'react';
import { highlightElement, notifyLandingData, registerLanding } from '../../lib/locationLanding';

export const LANDING_IDS = ['blueprint.setup'] as const;

export function BlueprintSetupLanding({ children }: { children: ReactNode }) {
  const wizardRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const wizard = wizardRef.current;
    const panel = wizard?.closest?.<HTMLElement>('.guided-workbench__setup');
    const workbench = panel?.closest('.guided-workbench');
    if (!wizard || !panel || !workbench) return;

    let opening = false;
    const unregister = registerLanding(LANDING_IDS[0], () => {
      if (panel.hidden) {
        // The readiness button owns the existing workbench wizard toggle.
        const opener = workbench.querySelector<HTMLButtonElement>('.readiness-capsule__pill[aria-expanded="false"]');
        if (opener && !opening) {
          opening = true;
          opener.click();
        }
        return 'pending';
      }
      opening = false;
      highlightElement(wizard);
      return 'done';
    });

    const observer = typeof MutationObserver === 'undefined' ? undefined : new MutationObserver(() => {
      opening = false;
      notifyLandingData();
    });
    observer?.observe(panel, { attributes: true, attributeFilter: ['hidden'] });
    // Retry after the wizard's registration and the rest of this commit's effects.
    queueMicrotask(notifyLandingData);
    return () => {
      observer?.disconnect();
      unregister();
    };
  }, []);

  return <div className="guided-setup" ref={wizardRef}>{children}</div>;
}
