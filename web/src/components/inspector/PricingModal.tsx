import { useRef } from 'react';
import type { BatonApiClient } from '../../api/client';
import { ProjectPricing } from '../settings/ProjectPricing';

export interface PricingModalProps {
  open: boolean;
  onClose(): void;
  client: Pick<BatonApiClient, 'getPricing' | 'syncPricing' | 'saveCustomPricing'>;
}

export function PricingModal({ open, client, onClose }: PricingModalProps) {
  const pendingChange = useRef<Promise<void> | null>(null);
  return open ? <ProjectPricing client={client} onClose={onClose} pendingChange={pendingChange} /> : null;
}
