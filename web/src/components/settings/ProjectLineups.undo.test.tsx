import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, emptySceneTable, type LineupProfilesResponse, type SavedLineupProfile, type SceneModeResponse,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { ProjectLineups } from './ProjectLineups';

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

const copy = MESSAGES.en;
const alpha: SavedLineupProfile = {
  id: 'p1', name: 'Alpha', roles: { critical_executor: 'codex_sub' }, model_overrides: { critical_executor: 'codex_sub:gpt-6.3-astra' },
  panelists: [{ id: 'ux', perspective: 'UX', provider: 'codex_sub', model: 'gpt-6.3-astra' }], updated_at: 1,
};
const beta: SavedLineupProfile = { id: 'p2', name: 'Beta', roles: { bulk_worker: 'opencode_cli' }, model_overrides: {}, updated_at: 1 };

/** Keeps profiles the way the server does: deleting unlinks last_used, saving a new name gives a new id. */
async function mount(draft: Pick<SavedLineupProfile, 'roles' | 'model_overrides'> | null = null) {
  let store: LineupProfilesResponse = {
    profiles: [alpha, beta],
    last_used: { roles: alpha.roles, model_overrides: alpha.model_overrides, profile_id: 'p1', profile_name: 'Alpha', updated_at: 1 },
  };
  const client = new BatonApiClient('', vi.fn());
  client.mode = 'local';
  const table = emptySceneTable();
  Object.assign(client, {
    getLineupProfiles: async () => store,
    getSceneMode: async () => ({ state: 'off', table, options: [], adjustments: [] }) as unknown as SceneModeResponse,
    deleteLineupProfile: vi.fn(async (id: string) => {
      const last = store.last_used!;
      store = {
        profiles: store.profiles.filter((item) => item.id !== id),
        last_used: last.profile_id === id ? { ...last, profile_id: null, profile_name: null } : last,
      };
      return store;
    }),
    saveLineupProfile: vi.fn(async ({ create_only, ...payload }: Omit<SavedLineupProfile, 'id' | 'updated_at'> & { create_only?: boolean }) => {
      if (create_only && store.profiles.some((item) => item.name === payload.name)) throw new ApiError(409, 'taken', { code: 'LINEUP_NAME_TAKEN' });
      const profile = { ...payload, id: 'p-new', updated_at: 2 };
      store = { ...store, profiles: [profile, ...store.profiles] };
      return { profile, ...store };
    }),
    saveLastUsedLineup: vi.fn(async (payload: object) => {
      store = { ...store, last_used: { ...store.last_used!, ...payload } };
      return store;
    }),
  });
  const { container, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  root = mounted as unknown as Root;
  await act(async () => { root!.render(createElement(I18nProvider, null, createElement(ProjectLineups, { client, draft }))); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const button = (text: string) => collectElements(container, (el) => el.tagName === 'BUTTON'
    && (el.attributes['aria-label'] === text || el.textContent === text))[0];
  const click = (text: string) => act(async () => { (propsOf(button(text)).onClick as () => void)(); });
  return { client, container, button, click, store: () => store, createElsewhere: (profile: SavedLineupProfile) => { store = { ...store, profiles: [...store.profiles, profile] }; } };
}

test('deleting a lineup leaves an undo in its place that restores everything, including the last-used link', async () => {
  const { client, container, click, button, store } = await mount();
  await click(copy.guided.setup.deleteProfileAria('Alpha'));
  expect(client.deleteLineupProfile).toHaveBeenCalledExactlyOnceWith('p1', alpha.updated_at);
  expect(container.textContent).toContain(copy.settings.layout.lineupDeleted('Alpha'));
  expect(container.textContent.indexOf('Alpha')).toBeLessThan(container.textContent.indexOf('Beta'));

  await click(copy.settings.layout.undo);
  expect(client.saveLineupProfile).toHaveBeenCalledExactlyOnceWith({
    name: 'Alpha', roles: alpha.roles, model_overrides: alpha.model_overrides, panelists: alpha.panelists, create_only: true,
  });
  expect(store().last_used).toMatchObject({ profile_id: 'p-new', profile_name: 'Alpha' });
  expect(button(copy.settings.layout.undo)).toBeUndefined();
  expect(button(copy.guided.setup.deleteProfileAria('Alpha'))).toBeDefined();
});

test('two deletions can both be undone, and undoing one that was not last used leaves that link alone', async () => {
  const { client, container, click, store } = await mount();
  await click(copy.guided.setup.deleteProfileAria('Beta'));
  await click(copy.settings.layout.undo);
  expect(client.saveLastUsedLineup).not.toHaveBeenCalled();
  expect(store().last_used?.profile_id).toBe('p1');
  await click(copy.guided.setup.deleteProfileAria('Alpha'));
  await click(copy.guided.setup.deleteProfileAria('Beta'));
  expect(collectElements(container, (el) => el.hasAttribute('data-lineup-undo'))).toHaveLength(2);
});

test.each(['Gamma', 'ALPHA'])('saving %s keeps newer input and unrelated undo actions', async (label) => {
  const { container, click, store } = await mount({ roles: alpha.roles, model_overrides: {} });
  await click(copy.guided.setup.deleteProfileAria('Alpha'));
  await click(copy.guided.setup.deleteProfileAria('Beta'));
  const input = collectElements(container, el => el.attributes.placeholder === copy.guided.setup.saveProfilePlaceholder)[0];
  const form = collectElements(container, el => el.tagName === 'FORM' && el.textContent.includes(copy.settings.saveCurrent))[0];
  const type = (value: string) => (propsOf(input).onChange as Function)({ target: { value } });
  await act(async () => type(label));
  await act(async () => {
    (propsOf(form).onSubmit as Function)({ preventDefault() {} });
    if (label === 'Gamma') type('Next team');
  });
  expect(store().profiles.map(p => p.name)).toEqual([label]);
  expect(propsOf(input).value).toBe(label === 'Gamma' ? 'Next team' : '');
  const undo = collectElements(container, el => el.hasAttribute('data-lineup-undo'));
  expect(undo.map(el => el.attributes['data-lineup-undo'])).toEqual(label === 'Gamma' ? ['p1', 'p2'] : ['p2']);
});

test('undo never replaces a lineup of the same name made in another window', async () => {
  const { container, click, button, store, createElsewhere } = await mount();
  await click(copy.guided.setup.deleteProfileAria('Alpha'));
  createElsewhere({ ...beta, id: 'p-other', name: 'Alpha' });
  await click(copy.settings.layout.undo);
  expect(store().profiles.find((item) => item.name === 'Alpha')).toMatchObject({ id: 'p-other', roles: beta.roles });
  expect(container.textContent).toContain(copy.settings.layout.lineupNameTaken);
  expect(button(copy.settings.layout.undo)).toBeDefined();
});

test('undo restores the profile without linking a more recent custom lineup to it', async () => {
  const { client, click, store } = await mount();
  await click(copy.guided.setup.deleteProfileAria('Alpha'));
  const custom = { ...store().last_used!, roles: beta.roles, model_overrides: {}, updated_at: 3 };
  store().last_used = custom;
  await click(copy.settings.layout.undo);
  expect(store().profiles[0].name).toBe('Alpha');
  expect(store().last_used).toEqual(custom);
  expect(client.saveLastUsedLineup).not.toHaveBeenCalled();
});

test('a stale auto-team click refreshes the other window’s selection and waits for a new click', async () => {
  const { client, click, button, container, store } = await mount();
  const newer = { ...store().last_used!, roles: beta.roles, updated_at: 4, panel_auto_team: false };
  const read = vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ ...store(), last_used: newer });
  vi.mocked(client.saveLastUsedLineup).mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'LINEUP_PROFILE_STALE' }));
  const toggle = copy.settings.layout.autoTeam;
  await click(toggle);
  expect(read).toHaveBeenCalledTimes(1);
  expect(client.saveLastUsedLineup).toHaveBeenCalledTimes(1);
  expect(container.textContent).toContain('The lineup changed');
  expect(button(toggle).attributes['aria-checked']).toBe('false');
  await click(toggle);
  expect(client.saveLastUsedLineup).toHaveBeenLastCalledWith({ ...newer, panel_auto_team: true });
  expect(container.textContent).not.toContain('The lineup changed');
});

test('a failed conflict refresh offers a read retry without resubmitting the switch', async () => {
  const { client, click, button } = await mount();
  vi.spyOn(client, 'getLineupProfiles').mockRejectedValueOnce(new Error('offline'));
  vi.mocked(client.saveLastUsedLineup).mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'LINEUP_PROFILE_STALE' }));
  const { autoTeam, retry } = copy.settings.layout;
  await click(autoTeam);
  expect(button(autoTeam)).toBeUndefined();
  await click(retry);
  expect(button(autoTeam)).toBeDefined();
  expect(client.saveLastUsedLineup).toHaveBeenCalledTimes(1);
});
