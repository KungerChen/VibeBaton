import { useEffect, useState } from 'react';

export const MOBILE_VIEWPORT_MAX_PX = 639;

/** True only inside narrow browser viewports (< 640px); defaults false in Node/SSR/desktop mocks. */
export function useMobileViewport(maxWidth = MOBILE_VIEWPORT_MAX_PX): boolean {
  const [mobile, setMobile] = useState(() => (
    typeof window !== 'undefined'
    && typeof window.innerWidth === 'number'
    && window.innerWidth > 0
    && window.innerWidth <= maxWidth
  ));

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.innerWidth !== 'number') return;
    const update = () => {
      if (typeof window.innerWidth === 'number' && window.innerWidth > 0) {
        setMobile(window.innerWidth <= maxWidth);
      }
    };
    update();
    window.addEventListener?.('resize', update);
    return () => window.removeEventListener?.('resize', update);
  }, [maxWidth]);

  return mobile;
}
