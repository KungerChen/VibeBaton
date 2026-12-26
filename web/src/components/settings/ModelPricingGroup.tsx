import { lazy, useEffect, useRef, useState, useTransition, type RefObject } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { highlightElement, notifyLandingData, registerLanding } from '../../lib/locationLanding';
import { Button } from '../ui/button';
import { PageErrorBoundary } from '../ui/PageErrorBoundary';
import { landingElementId, SettingsRow } from './SettingsLayout';

const ProjectPricing = lazy(() => import('./ProjectPricing').then(({ ProjectPricing }) => ({ default: ProjectPricing })));

const pricingLocation = 'settings.data.pricing';
const pricingId = landingElementId(pricingLocation);

export function ModelPricingGroup({ client, pricingWrite }: {
  client: BatonApiClient; pricingWrite: RefObject<Promise<void> | null>;
}) {
  const { locale, messages } = useI18n();
  const { layout } = messages.settings;
  const [open, setOpen] = useState(false);
  // The page stays as it is until the table has loaded; the dialog and a landing on it then come in one step.
  const [loading, startLoading] = useTransition();
  const show = () => startLoading(() => setOpen(true));
  const slot = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const unregister = registerLanding(pricingLocation, () => {
      if (!open) {
        show();
        return 'pending';
      }
      // When the table cannot be loaded, the message that says so is what there is to see.
      const target = document.getElementById(pricingId) ?? slot.current?.querySelector?.<HTMLElement>('.page-error');
      if (!target) return 'pending';
      highlightElement(target);
      return 'done';
    });
    queueMicrotask(notifyLandingData);
    return unregister;
  }, [open]);
  return <>
    <SettingsRow label={layout.pricing} description={layout.pricingHelp}>
      <Button size="sm" variant="outline" data-open-pricing aria-busy={loading} onClick={show}>
        {loading ? layout.loading : layout.pricingOpen}
      </Button>
    </SettingsRow>
    <div ref={slot} className="contents">
      {open && <PageErrorBoundary locale={locale}>
        <ProjectPricing id={pricingId} nested client={client} pendingChange={pricingWrite} onClose={() => setOpen(false)} />
      </PageErrorBoundary>}
    </div>
  </>;
}
