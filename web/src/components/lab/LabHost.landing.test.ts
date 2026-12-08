import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { parseHash } from '../../lib/hashRoute';
import { dispatchLanding, notifyLandingData, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { LANDING_IDS, registerLabLandings, type LabLandingState } from './LabHost';

const env = { local: true, onLab: true };
const navigate = vi.fn();
const note = vi.fn();
let unregister: (() => void) | undefined;

function createLabState(overrides: Partial<LabLandingState> = {}): LabLandingState {
  return {
    guideOpen: false,
    setGuideOpen: vi.fn(),
    transferModal: null,
    setTransferModal: vi.fn(),
    tourState: { open: false, stepIndex: 0, steps: [] },
    onStartTour: vi.fn(),
    ...overrides,
  };
}

type FakeDialog = {
  open: boolean;
  attributes: Map<string, string>;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
  scrollIntoView(): void;
  closest(): FakeDialog | null;
};

function fakeDialog(open = true): FakeDialog {
  const attributes = new Map<string, string>();
  const dialog: FakeDialog = {
    open,
    attributes,
    setAttribute(name, value) { attributes.set(name, value); },
    removeAttribute(name) { attributes.delete(name); },
    scrollIntoView() {},
    closest: () => dialog,
  };
  return dialog;
}

function stubDialog(provider: () => FakeDialog | null) {
  vi.stubGlobal('document', { querySelector: () => provider() });
}

function dispatchLab(hash: string, lab: LabLandingState) {
  const route = parseHash(hash);
  unregister = registerLabLandings(() => lab);
  dispatchLanding(route, env);
  return route;
}

beforeEach(() => {
  vi.useFakeTimers();
  setLandingNavigator(navigate);
  setLandingNotifier(note);
});

afterEach(() => {
  dispatchLanding({ view: 'none' }, env);
  unregister?.();
  unregister = undefined;
  setLandingNavigator();
  setLandingNotifier();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test('landing ids cover exactly the routable lab sub-locations', () => {
  const expected = STUDIO_LOCATIONS
    .filter(({ id, route, kind }) => id.startsWith('lab.') && route !== null && kind !== 'page')
    .map(({ id }) => id);
  expect(expected).toEqual(['lab.guide', 'lab.import', 'lab.export', 'lab.tour']);
  expect([...LANDING_IDS]).toEqual(expected);
});

test.each([
  ['lab.guide', '#/lab?dialog=guide', 'setGuideOpen', true],
  ['lab.import', '#/lab?dialog=import', 'setTransferModal', 'import'],
  ['lab.export', '#/lab?dialog=export', 'setTransferModal', 'export-recipe'],
  ['lab.tour', '#/lab?overlay=tour', 'onStartTour', undefined],
] as const)('%s invokes exactly one lab state function', (id, hash, action, expectedArg) => {
  const lab = createLabState();
  const route = dispatchLab(hash, lab);

  expect(route.location).toBe(id);
  expect(lab[action]).toHaveBeenCalledTimes(1);
  if (expectedArg === undefined) {
    expect(lab[action]).toHaveBeenCalledWith();
  } else {
    expect(lab[action]).toHaveBeenCalledWith(expectedArg);
  }
  const invoked = [lab.setGuideOpen, lab.setTransferModal, lab.onStartTour]
    .filter((candidate) => (candidate as unknown as { mock: { calls: unknown[] } }).mock.calls.length > 0);
  expect(invoked).toHaveLength(1);

  // The dialog root is not rendered yet, so the handler keeps the landing pending.
  vi.advanceTimersByTime(10_000);
  expect(note).toHaveBeenCalledWith({ route, locationId: id, reason: 'timeout' });
});

test('an already-open target still receives its action exactly once and is highlighted', () => {
  const lab = createLabState({ guideOpen: true });
  const dialog = fakeDialog();
  stubDialog(() => dialog);

  const route = dispatchLab('#/lab?dialog=guide', lab);

  expect(route.location).toBe('lab.guide');
  expect(lab.setGuideOpen).toHaveBeenCalledExactlyOnceWith(true);
  expect(dialog.attributes.get('data-location-highlight')).toBe('true');
  expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'lab' }, { replace: true, state: undefined });
});

test('a notification before the dialog commits does not issue the action twice', () => {
  const lab = createLabState();
  let dialog: FakeDialog | null = null;
  stubDialog(() => dialog);

  const route = dispatchLab('#/lab?overlay=tour', lab);

  expect(route.location).toBe('lab.tour');
  expect(lab.onStartTour).toHaveBeenCalledExactlyOnceWith();

  notifyLandingData();
  expect(lab.onStartTour).toHaveBeenCalledTimes(1);
  expect(navigate).not.toHaveBeenCalled();

  dialog = fakeDialog();
  notifyLandingData();
  expect(lab.onStartTour).toHaveBeenCalledTimes(1);
  expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'lab' }, { replace: true, state: undefined });
});

test('remounting the registration during the same request does not issue the action twice', () => {
  const lab = createLabState();
  stubDialog(() => null);

  const first = registerLabLandings(() => lab);
  dispatchLanding(parseHash('#/lab?dialog=import'), env);
  first();
  unregister = registerLabLandings(() => lab);
  notifyLandingData();

  expect(lab.setTransferModal).toHaveBeenCalledTimes(1);
  expect(navigate).not.toHaveBeenCalled();
});

test('a closed guide body does not settle the landing before the dialog opens', () => {
  const lab = createLabState();
  const dialog = fakeDialog(false);
  stubDialog(() => dialog);

  dispatchLab('#/lab?dialog=guide', lab);

  expect(lab.setGuideOpen).toHaveBeenCalledExactlyOnceWith(true);
  expect(dialog.attributes.has('data-location-highlight')).toBe(false);
  expect(navigate).not.toHaveBeenCalled();
});
