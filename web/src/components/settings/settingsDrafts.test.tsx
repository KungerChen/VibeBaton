import { act, useState } from 'react';
import { afterEach, assert, beforeEach, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import type { SettingsSection } from '../../lib/hashRoute';
import * as hashRoute from '../../lib/hashRoute';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { SettingsDraftsProvider, SettingsSaveBar, useSettingsDrafts, useSettingsForm } from './settingsDrafts';

const copy = MESSAGES.en.settings.saveBar;
let guard: hashRoute.LeaveGuard | null = null;

beforeEach(() => { vi.spyOn(hashRoute, 'setLeaveGuard').mockImplementation((next) => { guard = next; }); });
afterEach(() => { unmountAll(); guard = null; vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function Field({ save, inline, blocked }: { save(value: string): Promise<boolean>; inline?: boolean; blocked?: boolean }) {
  const [saved, setSaved] = useState('old');
  const [value, setValue] = useState('old');
  const shared = useSettingsForm({
    dirty: value !== saved, inline, blocked,
    save: async () => { const ok = await save(value); if (ok) setSaved(value); return ok; },
    discard: () => setValue(saved),
  });
  return <><input value={value} onChange={(event) => setValue(event.target.value)} />{!shared && <button type="button">own save</button>}</>;
}

function Page({ section = 'workflow', ...field }: { section?: SettingsSection } & Parameters<typeof Field>[0]) {
  const state = useSettingsDrafts(section);
  return <><SettingsDraftsProvider value={state.drafts}><Field {...field} /></SettingsDraftsProvider><SettingsSaveBar state={state} /></>;
}

async function open(field: Parameters<typeof Field>[0]) {
  const { container } = await mount(<I18nProvider><Page {...field} /></I18nProvider>);
  const input = () => collectElements(container, (el) => el.tagName === 'INPUT')[0];
  const button = (label: string) => {
    const match = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
    assert(match, `Missing ${label}`);
    return match;
  };
  const type = (value: string) => act(async () => { (propsOf(input()).onChange as (e: object) => void)({ target: { value } }); });
  const click = (el: TestElement) => act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); });
  const leave = async (next: hashRoute.Route) => {
    const proceed = vi.fn();
    let held: boolean | undefined;
    await act(async () => { held = guard?.(next, proceed); });
    return { held: held ?? false, proceed };
  };
  const bar = () => collectElements(container, (el) => el.hasAttribute('data-settings-savebar'))[0]?.getAttribute('data-settings-savebar');
  return { container, input, button, type, click, leave, bar };
}

test('typing brings up the one save bar; saving clears it and lets the user leave', async () => {
  const save = vi.fn(async () => true);
  const { type, bar, click, button, leave, container } = await open({ save });
  expect(container.textContent).not.toContain('own save');
  expect(bar()).toBeUndefined();
  expect((await leave({ view: 'blueprint' })).held).toBe(false);
  await type('new');
  expect(bar()).toBe('dirty');
  await click(button(copy.save));
  expect(save).toHaveBeenCalledExactlyOnceWith('new');
  expect(bar()).toBeUndefined();
  expect(guard).toBeNull();
});

test('leaving with unsaved edits is held until the user saves, drops or stays', async () => {
  const save = vi.fn(async () => true);
  const { type, bar, click, button, leave, input } = await open({ save });
  await type('new');
  // Landing on another group of the same page loses nothing.
  expect((await leave({ view: 'settings', section: 'workflow' })).held).toBe(false);

  const first = await leave({ view: 'settings', section: 'data' });
  expect(first.held).toBe(true);
  expect(bar()).toBe('leaving');
  await click(button(copy.stay));
  expect(bar()).toBe('dirty');
  expect(propsOf(input()).value).toBe('new');
  expect(first.proceed).not.toHaveBeenCalled();

  const second = await leave({ view: 'blueprint' });
  await click(button(copy.saveAndLeave));
  expect(save).toHaveBeenCalledOnce();
  expect(second.proceed).toHaveBeenCalledOnce();

  await type('newer');
  const third = await leave({ view: 'blueprint' });
  await click(button(copy.discardAndLeave));
  expect(save).toHaveBeenCalledOnce();
  expect(third.proceed).toHaveBeenCalledOnce();
  expect(propsOf(input()).value).toBe('new');
});

test('a failed save keeps the user on the page with what they typed', async () => {
  const { type, bar, click, button, leave, input } = await open({ save: async () => false });
  await type('new');
  const { proceed } = await leave({ view: 'blueprint' });
  await click(button(copy.saveAndLeave));
  expect(proceed).not.toHaveBeenCalled();
  expect(bar()).toBe('leaving');
  expect(propsOf(input()).value).toBe('new');
});

test('a field with its own Save only asks when leaving; a wrong value cannot be saved', async () => {
  const inline = await open({ save: async () => true, inline: true });
  await inline.type('half a key');
  expect(inline.bar()).toBeUndefined();
  expect((await inline.leave({ view: 'blueprint' })).held).toBe(true);
  expect(inline.bar()).toBe('leaving');
  unmountAll();

  const wrong = await open({ save: async () => true, blocked: true });
  await wrong.type('99999999');
  expect(wrong.button(copy.save).hasAttribute('disabled')).toBe(true);
  expect(wrong.container.textContent).toContain(copy.blocked);
});

test('when leaving with a blocked form, focus lands on Stay so Escape dismisses the leave prompt', async () => {
  const wrong = await open({ save: async () => true, blocked: true });
  await wrong.type('99999999');
  const { held } = await wrong.leave({ view: 'blueprint' });
  expect(held).toBe(true);
  expect(wrong.bar()).toBe('leaving');

  const stayBtn = wrong.button(copy.stay);
  expect(wrong.container.ownerDocument.activeElement).toBe(stayBtn);

  const esc = new Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(esc, 'key', { value: 'Escape' });
  await act(async () => {
    wrong.container.ownerDocument.activeElement?.dispatchEvent(esc);
  });
  expect(wrong.bar()).toBe('dirty');
});
