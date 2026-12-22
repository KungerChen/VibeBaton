import { useEffect, useState, type RefObject } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { highlightElement, notifyLandingData, registerLanding } from '../../lib/locationLanding';
import { Button } from '../ui/button';
import { ProjectPricing } from './ProjectPricing';
import { landingElementId, SettingsGroup, SettingsRow } from './SettingsLayout';

const pricingLocation = 'settings.data.pricing';
const pricingId = landingElementId(pricingLocation);

export function ModelPricingGroup({ client, pricingWrite }: {
  client: BatonApiClient; pricingWrite: RefObject<Promise<void> | null>;
}) {
  const { layout } = useI18n().messages.settings;
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const unregister = registerLanding(pricingLocation, () => {
      if (!open) {
        setOpen(true);
        return 'pending';
      }
      const dialog = document.getElementById(pricingId);
      if (!dialog) return 'pending';
      highlightElement(dialog);
      return 'done';
    });
    queueMicrotask(notifyLandingData);
    return unregister;
  }, [open]);
  return <SettingsGroup title={layout.costEstimates} scope="device">
    <SettingsRow label={layout.pricing} description={layout.pricingHelp}>
      <Button size="sm" variant="outline" data-open-pricing onClick={() => setOpen(true)}>{layout.pricingOpen}</Button>
    </SettingsRow>
    {open && <ProjectPricing id={pricingId} nested client={client} pendingChange={pricingWrite} onClose={() => setOpen(false)} />}
  </SettingsGroup>;
}
