import { act } from 'react';
import { afterEach, assert, beforeEach, expect, test, vi } from 'vitest';
import { ApiError, type BatonApiClient, type ModelCatalogEntry, type RolesConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { RoleConfig } from '../../types/graph';
import type { OrderListProps } from '../ui/OrderList';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { ProjectDefaults, type ProjectDefaultsProps } from './ProjectDefaults';
import { SettingsDraftsProvider, type SettingsForm } from './settingsDrafts';

// The drag library needs a real page. The list is played by its props here.
vi.mock('../ui/OrderList', () => ({ default: (props: OrderListProps) => <ol data-order={props} /> }));

const ROLE = 'milestone_reviewer';
const WORKSPACE = { path: '/repo', generation: 3 };
const SAVED: RoleConfig = { provider: 'claude_sub', model: 'opus@high', fallback: ['codex_sub:gpt@xhigh', 'gemini_sub:pro'] };

beforeEach(() => { vi.stubGlobal('PointerEvent', class {}); });
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

function entry(id: string, label: string, provider: string, efforts: string[]): ModelCatalogEntry {
  return {
    id, label, family: 'x', providers: [provider], status: 'latest', cost_tier: 'standard', rank: 1, efforts,
    default_effort: 'medium', provider_efforts: { [provider]: efforts },
  };
}

async function mountDefaults({ role = SAVED, locale = 'en' }: { role?: RoleConfig; locale?: Locale } = {}) {
  let file: RoleConfig = structuredClone(role);
  const config = (): RolesConfigResponse => ({
    config_path: '/repo/.baton/baton.toml', workspace: WORKSPACE, budget_profile: 'balanced', model_catalog: [],
    providers: Object.fromEntries(['claude_sub', 'codex_sub', 'gemini_sub', 'empty_http'].map((name) => [name, { max_concurrency: 1, command: [] }])),
    roles: { [ROLE]: structuredClone(file) }, role_defaults: { [ROLE]: 'claude_sub:opus@high' },
  });
  const targets = ({ provider, model, fallback }: RoleConfig) => [`${provider}:${model}`, ...fallback];
  /** Answers like the server: a new order may only rearrange what the file has. */
  const updateRole = vi.fn(async (_role: string, { fallback, expected = file, ...primary }: Parameters<BatonApiClient['updateRole']>[1]) => {
    const next = { ...file, ...primary, ...(fallback && { fallback }) };
    if ((fallback && targets(next).sort().join() !== targets(file).sort().join())
      || expected.provider !== file.provider || expected.model !== file.model) {
      throw new ApiError(409, 'The models have changed', { code: 'ROLE_CHANGED' });
    }
    file = next;
    return structuredClone(file);
  });
  const getRolesConfig = vi.fn(async () => config());
  const client = {
    getRolesConfig, updateRole,
    getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {}, models: [
      entry('opus', 'Opus', 'claude_sub', ['low', 'high']), entry('gpt', 'GPT', 'codex_sub', ['low', 'high', 'xhigh']), entry('pro', 'Pro', 'gemini_sub', []),
    ] })),
  } as unknown as ProjectDefaultsProps['client'];
  const forms = new Map<string, SettingsForm>();
  const onToast = vi.fn();
  const onSaved = vi.fn();
  const element = (defaultsVersion?: number) => (
    <I18nProvider><SettingsDraftsProvider value={{ forms, changed() {} }}>
      <ProjectDefaults locale={locale} client={client} onToast={onToast} onSaved={onSaved} defaultsVersion={defaultsVersion} />
    </SettingsDraftsProvider></I18nProvider>
  );
  const { container, render } = await mount(element(),
    { locale, setup: ({ win }) => { Object.assign(win, { matchMedia: () => ({ matches: false }) }); vi.stubGlobal('localStorage', win.localStorage); } },
  );
  await act(async () => {});
  const click = (button: TestElement | undefined) => act(async () => { assert(button); (propsOf(button).onClick as () => void)(); });
  const lists = () => container.findAll('ol', (list) => 'data-order' in propsOf(list)).map((list) => propsOf(list)['data-order'] as OrderListProps);
  const page = {
    container, updateRole, getRolesConfig, onToast, onSaved, lists, click,
    list: () => lists()[0],
    toggle: () => click(container.find('button', (button) => button.className === 'settings-role__toggle')),
    move: (from: number, to: number) => act(async () => { page.list().onChange([], from, to); }),
    field: (name: string) => container.find('select', (select) => propsOf(select).name === name),
    choose: (name: string, value: string) => act(async () => {
      (propsOf(page.field(name)!).onChange as (event: object) => void)({ currentTarget: { value } });
    }),
    summary: () => container.find('span', (span) => span.getAttribute('data-role-summary') === ROLE)?.textContent,
    restore: () => container.find('button', (button) => button.getAttribute('data-role-restore') === ROLE),
    form: () => [...forms.values()][0] as SettingsForm | undefined,
    save: async () => { let ok = false; await act(async () => { ok = await page.form()!.save(); }); return ok; },
    sent: () => updateRole.mock.calls.map(([, { expected: _basis, ...body }]) => body),
    edit: (next: RoleConfig) => { file = next; },
    /** The page reads the file again, as after another setting was saved. */
    reread: () => render(element(1)),
    file: () => file,
  };
  return page;
}

async function openRole(options?: Parameters<typeof mountDefaults>[0]) {
  const page = await mountDefaults(options);
  await page.toggle();
  await vi.waitFor(async () => {
    await act(async () => {});
    expect(page.lists()).toHaveLength(1);
  });
  return page;
}

test('an opened role lists its primary and then its fallbacks, as its fields name them', async () => {
  const page = await openRole();
  expect(page.list()).toMatchObject({
    label: 'L1 Milestone Reviewer Order of use', ranks: ['Primary', 'Fallback'],
    items: ['Claude Code · Opus · High', 'OpenAI Codex · GPT · XHigh', 'Gemini CLI · Pro'],
  });
  await page.choose('effort', 'low');
  expect(page.list().items[0]).toBe('Claude Code · Opus · Low');
  expect(page.summary()).toBe('Claude Code · Opus · Low');
  await page.toggle();
  expect(page.lists()).toEqual([]);
});

test('a role without fallbacks has nothing to order', async () => {
  const page = await mountDefaults({ role: { ...SAVED, fallback: [] } });
  await page.toggle();
  expect(page.container.textContent).not.toContain('Order of use');
});

test('a fallback dragged to the top fills the fields and is saved with the rest of the page', async () => {
  const page = await openRole();
  expect(page.form()).toBeUndefined();
  await page.move(2, 0);
  expect(page.list().items).toEqual(['Gemini CLI · Pro', 'Claude Code · Opus · High', 'OpenAI Codex · GPT · XHigh']);
  expect(propsOf(page.field('provider')!).value).toBe('gemini_sub');
  expect(page.summary()).toBe('Gemini CLI · Pro');
  expect(page.updateRole).not.toHaveBeenCalled();

  expect(await page.save()).toBe(true);
  expect(page.updateRole).toHaveBeenCalledExactlyOnceWith(
    ROLE, { provider: 'gemini_sub', model: 'pro', fallback: ['claude_sub:opus@high', 'codex_sub:gpt@xhigh'] }, WORKSPACE,
  );
  expect(page.onToast).toHaveBeenCalledExactlyOnceWith('Saved', 'ok', { detail: 'L1 Milestone Reviewer' });
  expect(page.onSaved).toHaveBeenCalledOnce();
  expect(page.form()).toBeUndefined();
});

test('a list that another primary moves stays where it is on the screen', async () => {
  const page = await openRole();
  // As in a narrow window, where the fields above take another line for some providers.
  const box = page.container.find('ol', (list) => 'data-order' in propsOf(list))!.parentNode as TestElement;
  const pane = { scrollTop: 300 };
  Object.assign(box, {
    closest: (selector: string) => selector === '.settings-content' ? pane : null,
    getBoundingClientRect: () => ({ top: (page.summary()!.startsWith('Gemini') ? 160 : 94) - (pane.scrollTop - 300) }),
  });
  await page.move(2, 0);
  expect([pane.scrollTop, box.getBoundingClientRect().top]).toEqual([366, 94]);
  // What appears with it is beside the title.
  expect(page.restore()!.parentNode === box.childNodes[0]).toBe(true);
  await page.move(1, 0);
  expect([pane.scrollTop, box.getBoundingClientRect().top]).toEqual([300, 94]);
});

test('a new fallback order leaves the primary out, and drags in a row are sent once', async () => {
  const page = await openRole({ role: { ...SAVED, fallback: ['codex_sub:a', 'codex_sub:b', 'codex_sub:c'] } });
  await page.move(3, 1);
  await page.move(3, 2);
  await page.save();
  expect(page.sent()).toEqual([{ fallback: ['codex_sub:c', 'codex_sub:b', 'codex_sub:a'] }]);
});

test('dragging a row back or discarding leaves nothing to save', async () => {
  const page = await openRole();
  await page.move(2, 1);
  expect(page.form()).toBeDefined();
  await page.move(1, 2);
  expect(page.form()).toBeUndefined();
  await page.move(1, 0);
  await act(async () => { page.form()!.discard(); });
  expect(page.list().items[0]).toBe('Claude Code · Opus · High');
  expect(page.form()).toBeUndefined();
  expect(page.updateRole).not.toHaveBeenCalled();
});

test('changes to the fields and to the order are sent in the sequence they were made', async () => {
  const page = await openRole();
  await page.choose('effort', 'low');
  await page.move(1, 0);
  await page.choose('effort', 'high');
  expect(page.list().items).toEqual(['OpenAI Codex · GPT · High', 'Claude Code · Opus · Low', 'Gemini CLI · Pro']);
  expect(await page.save()).toBe(true);
  expect(page.sent()).toEqual([
    { model: 'opus@low' },
    { provider: 'codex_sub', model: 'gpt@xhigh', fallback: ['claude_sub:opus@low', 'gemini_sub:pro'] },
    { model: 'gpt@high' },
  ]);
  expect(page.file()).toEqual({ provider: 'codex_sub', model: 'gpt@high', fallback: ['claude_sub:opus@low', 'gemini_sub:pro'] });
  expect(page.onToast).toHaveBeenCalledOnce();
});

test('what was saved before a failure is not sent again', async () => {
  const page = await openRole();
  await page.choose('effort', 'low');
  await page.move(2, 1);
  const answer = page.updateRole.getMockImplementation()!;
  page.updateRole.mockImplementationOnce(answer).mockRejectedValueOnce(new Error('offline'));
  expect(await page.save()).toBe(false);
  expect(page.onToast).toHaveBeenLastCalledWith('offline', 'err');
  expect(page.list().items).toEqual(['Claude Code · Opus · Low', 'Gemini CLI · Pro', 'OpenAI Codex · GPT · XHigh']);
  page.updateRole.mockClear();
  expect(await page.save()).toBe(true);
  expect(page.sent()).toEqual([{ fallback: ['gemini_sub:pro', 'codex_sub:gpt@xhigh'] }]);
});

test.each([
  ['en', 'The models of this role in baton.toml have changed. They were read again; make the change once more.'],
  ['zh', 'baton.toml 中该角色的模型已变更，已重新读取，需重新设置'],
] as const)('an order made from an outdated file is dropped and the file is read again (%s)', async (locale, message) => {
  const page = await openRole({ locale });
  await page.move(2, 1);
  page.edit({ ...SAVED, fallback: ['gemini_sub:pro'] });
  expect(await page.save()).toBe(false);
  expect(page.onToast).toHaveBeenCalledExactlyOnceWith(message, 'err');
  await vi.waitFor(async () => {
    await act(async () => {});
    expect(page.list().items).toHaveLength(2);
  });
  expect(page.form()).toBeUndefined();
});

test('an order survives a change in the file: a new order gives way to it, a removed fallback refuses it', async () => {
  const page = await openRole();
  await page.choose('effort', 'low');
  await page.move(2, 0);
  const order = ['Gemini CLI · Pro', 'Claude Code · Opus · Low', 'OpenAI Codex · GPT · XHigh'];
  // Another window saved the fallbacks the other way round.
  page.edit({ ...SAVED, fallback: ['gemini_sub:pro', 'codex_sub:gpt@xhigh'] });
  expect(await page.save()).toBe(true);
  expect(page.list().items).toEqual(order);
  expect(page.file()).toEqual({ provider: 'gemini_sub', model: 'pro', fallback: ['claude_sub:opus@low', 'codex_sub:gpt@xhigh'] });

  await page.choose('provider', 'codex_sub');
  await page.move(2, 1);
  page.edit({ ...page.file(), fallback: ['codex_sub:gpt@xhigh'] });
  expect(await page.save()).toBe(false);
  expect(page.onToast).toHaveBeenLastCalledWith(expect.stringContaining('have changed'), 'err');
  await vi.waitFor(async () => {
    await act(async () => {});
    expect(page.list().items).toHaveLength(2);
  });
});

test('an order still fits when the server wrote the primary with another effort', async () => {
  const page = await openRole();
  await page.choose('effort', 'low');
  await page.move(2, 1);
  const answer = page.updateRole.getMockImplementation()!;
  page.updateRole.mockImplementationOnce((role, body) => answer(role, { ...body, model: 'opus@medium' }));
  expect(await page.save()).toBe(true);
  expect(page.file()).toEqual({ provider: 'claude_sub', model: 'opus@medium', fallback: ['gemini_sub:pro', 'codex_sub:gpt@xhigh'] });
});

test.each([false, true])('a change to the primary is refused once the file has another one (read again before: %s)', async (reread) => {
  const page = await openRole();
  await page.choose('effort', 'low');
  const swapped = { provider: 'gemini_sub', model: 'pro', fallback: ['codex_sub:gpt@xhigh', 'claude_sub:opus@high'] };
  page.edit(swapped);
  if (reread) await page.reread();
  expect(await page.save()).toBe(false);
  expect(page.onToast).toHaveBeenLastCalledWith(expect.stringContaining('have changed'), 'err');
  expect(page.file()).toEqual(swapped);
});

test('restoring the default replaces the saved primary, also when a fallback was dragged above it', async () => {
  const page = await openRole({ role: { ...SAVED, model: 'opus@low' } });
  await page.move(1, 0);
  await page.click(page.restore());
  expect(page.list().items).toEqual(['Claude Code · Opus · High', 'OpenAI Codex · GPT · XHigh', 'Gemini CLI · Pro']);
  await page.save();
  expect(page.file()).toEqual(SAVED);
});

test('restoring the default brings it back up instead of overwriting the fallback on top', async () => {
  const page = await openRole();
  expect(page.restore()).toBeUndefined();
  await page.move(1, 0);
  await page.click(page.restore());
  expect(page.list().items).toEqual(['Claude Code · Opus · High', 'OpenAI Codex · GPT · XHigh', 'Gemini CLI · Pro']);
  expect(page.form()).toBeUndefined();
  // Not in the list any more: then it is typed in, as before.
  await page.choose('effort', 'low');
  await page.click(page.restore());
  expect(page.list().items[0]).toBe('Claude Code · Opus · High');
});

test('the rows cannot be dragged while the primary has no model, or where the browser has no pointer events', async () => {
  const page = await openRole();
  await page.choose('provider', 'empty_http');
  expect(page.lists()).toEqual([]);
  expect(page.container.find('ol')?.textContent).toContain('FallbackOpenAI Codex · GPT · XHigh');
  expect(page.form()?.blocked).toBe(true);
  unmountAll();

  vi.stubGlobal('PointerEvent', undefined);
  const plain = await mountDefaults();
  await plain.toggle();
  expect(plain.lists()).toEqual([]);
  const fixed = plain.container.find('ol');
  expect(fixed?.getAttribute('aria-label')).toBe('L1 Milestone Reviewer Order of use');
  expect(fixed?.findAll('li').map((row) => row.textContent)).toEqual([
    'PrimaryClaude Code · Opus · High', 'FallbackOpenAI Codex · GPT · XHigh', 'FallbackGemini CLI · Pro',
  ]);
});
