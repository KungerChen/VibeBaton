import { expect, test } from 'vitest';
import { LANDING_MODULES } from './landingModules';
import { STUDIO_LOCATIONS } from './locations.gen';

test('every routable sub-location has a page landing', () => {
  const expected = new Set(STUDIO_LOCATIONS
    .filter(({ route, kind }) => route !== null && kind !== 'page')
    .map(({ id }) => id));
  const declared = new Set(LANDING_MODULES.flatMap<string>(({ LANDING_IDS }) => LANDING_IDS));
  const missing = [...expected].filter((id) => !declared.has(id));
  const unexpected = [...declared].filter((id) => !expected.has(id));
  const details = [
    ...missing.map((id) => `Missing landing: ${id}`),
    ...unexpected.map((id) => `Unexpected landing: ${id}`),
  ];
  expect(details.length, details.join('\n')).toBe(0);
});
