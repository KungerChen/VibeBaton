/** First-use guard on the auto-team switch in Saved lineups (Phase 31, M3-T04). */
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import {
  BatonApiClient, emptySceneTable, type LastUsedLineup, type LineupProfilesResponse, type SceneModeResponse,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { ProjectLineups } from './ProjectLineups';

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

function sceneModeOff(): SceneModeResponse {
  const table = emptySceneTable();
  return {
    state: 'off',
    customized: false,
    eligible: false,
    usable_models: 0,
    families: 0,
    min_models: 4,
    min_families: 2,
    recommended: { table, sources: {}, ranking_as_of: null },
    table,
    adjustments: [],
    options: [],
  };
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function mount({ locale = 'en', lastUsed = null }: {
  locale?: Locale;
  lastUsed?: LastUsedLineup | null;
} = {}) {
  const fetch = vi.fn<typeof globalThis.fetch>(async (url) => {
    throw new Error('Unexpected request ' + url);
  });
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  const getLineupProfiles = vi.fn<BatonApiClient['getLineupProfiles']>(
    async (): Promise<LineupProfilesResponse> => ({ profiles: [], last_used: lastUsed }),
  );
  const saveLastUsedLineup = vi.fn<BatonApiClient['saveLastUsedLineup']>(async (payload) => ({
    profiles: [],
    last_used: {
      roles: payload.roles,
      model_overrides: payload.model_overrides ?? {},
      profile_id: payload.profile_id ?? null,
      profile_name: payload.profile_name ?? null,
      ...(payload.panelists?.length ? { panelists: payload.panelists } : {}),
      panel_auto_team: payload.panel_auto_team,
      updated_at: 2,
    },
  }));
  const getRolesConfig = vi.fn<BatonApiClient['getRolesConfig']>(async () => {
    throw new Error('The empty lineup path must not read roles to seed last used.');
  });
  const getSceneMode = vi.fn<BatonApiClient['getSceneMode']>(async () => sceneModeOff());
  Object.assign(client, { getLineupProfiles, saveLastUsedLineup, getRolesConfig, getSceneMode });
  const onSaved = vi.fn();

  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    ...document.defaultView,
    localStorage: { getItem: () => locale, setItem() {}, removeItem() {} },
  });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => {
    root!.render(createElement(
      I18nProvider,
      null,
      createElement(ProjectLineups, { client, draft: null, onSaved }),
    ));
  });
  await flush();
  return { container, onSaved, saveLastUsedLineup, getRolesConfig, fetch };
}

function autoTeamSwitch(container: TestElement, locale: Locale): TestElement {
  const label = MESSAGES[locale].settings.layout.autoTeam;
  const [control] = collectElements(container, (el) => el.attributes.role === 'switch'
    && propsOf(el)['aria-label'] === label);
  assert(control, 'auto-team switch not found');
  return control;
}

async function click(el: TestElement) {
  await act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
}

test.each([
  { name: 'no last used lineup (en)', locale: 'en' as const, lastUsed: null },
  { name: 'no last used lineup (zh)', locale: 'zh' as const, lastUsed: null },
  {
    name: 'a last used lineup without roles',
    locale: 'en' as const,
    lastUsed: { roles: {}, model_overrides: {}, profile_id: null, profile_name: null, updated_at: 1 } satisfies LastUsedLineup,
  },
])('$name keeps auto-team unavailable and never seeds a lineup', async ({ locale, lastUsed }) => {
  const { container, onSaved, saveLastUsedLineup, getRolesConfig, fetch } = await mount({ locale, lastUsed });
  const copy = MESSAGES[locale];
  const control = autoTeamSwitch(container, locale);

  expect(propsOf(control).disabled).toBe(true);
  expect(control.attributes['aria-checked']).toBe('true');
  expect(container.textContent).toContain(copy.guided.m3.lineup.firstUse.autoTeamHint);
  expect(container.textContent).not.toContain(copy.settings.layout.autoTeamHelp);

  await click(control);
  await flush();
  // Calling the handler directly models a click that got past the disabled attribute.
  await act(async () => {
    (propsOf(control).onClick as () => void)();
  });
  await flush();

  expect(saveLastUsedLineup).not.toHaveBeenCalled();
  expect(getRolesConfig).not.toHaveBeenCalled();
  expect(onSaved).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
});

test('an existing last used lineup keeps the switch and saves only that lineup', async () => {
  const lastUsed: LastUsedLineup = {
    roles: { brainstorm_and_final_gate: 'codex_sub', critical_executor: 'codex_sub' },
    model_overrides: { critical_executor: 'codex_sub:gpt-6.2-astra@high' },
    profile_id: 'saved-team',
    profile_name: 'Saved team',
    panelists: [{ id: 'ux_copy', perspective: 'UX', provider: 'codex_sub', model: 'gpt-6.2-sol@low' }],
    panel_auto_team: false,
    updated_at: 1,
  };
  const { container, onSaved, saveLastUsedLineup, getRolesConfig, fetch } = await mount({ lastUsed });
  const control = autoTeamSwitch(container, 'en');

  expect(propsOf(control).disabled).not.toBe(true);
  expect(control.attributes['aria-checked']).toBe('false');
  expect(container.textContent).toContain(MESSAGES.en.settings.layout.autoTeamHelp);
  expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.autoTeamHint);

  await click(control);
  await flush();

  expect(saveLastUsedLineup).toHaveBeenCalledTimes(1);
  expect(saveLastUsedLineup).toHaveBeenCalledWith({
    roles: lastUsed.roles,
    model_overrides: lastUsed.model_overrides,
    profile_id: 'saved-team',
    profile_name: 'Saved team',
    panelists: lastUsed.panelists,
    panel_auto_team: true,
  });
  expect(getRolesConfig).not.toHaveBeenCalled();
  expect(onSaved).toHaveBeenCalledTimes(1);
  expect(control.attributes['aria-checked']).toBe('true');
  expect(fetch).not.toHaveBeenCalled();
});
